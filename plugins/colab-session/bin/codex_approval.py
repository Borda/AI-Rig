"""Read the user's Colab approval from a local Codex rollout.

Purpose: Bind a billable Colab step to the user's answer to the exact rendered question. Scope: Read only the newest
matching rollout under the Codex home. Only questions asked with     ``request_user_input_async`` are supported. A tool
output acknowledges display and carries no answer. Usage: Call ``read_answer(environ, home, question)`` with the calling
thread's environment, the user's home     directory, and the unchanged question rendered for the current Colab request.
Outputs: A frozen ``CodexAnswer`` gives a state and a plain sentence without echoing transcript contents. Failure:
Missing, unreadable, malformed, or inapplicable evidence cannot grant approval. Spawned threads     identified by
opening session metadata cannot grant approval either. Used by: The Codex approval path for the Colab session helper's
gated operations.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from stat import S_ISREG
from typing import Any, BinaryIO

_THREAD_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
_QUESTION_TOOL = "request_user_input_async"
_REPLY_OPEN = "<send_user_message_question_reply>"
_REPLY_CLOSE = "</send_user_message_question_reply>"
#: How much of a question the Codex terminal repeats beside its answer, in UTF-8 bytes (read in Codex 0.180.0).
_ECHO_BYTES = 512
#: How a line of the rollout begins, with the kind of its record and, for an item of the conversation, of that item.
_KIND = re.compile(rb'\s*\{"timestamp":"[^"]*",(?:"ordinal":\d+,)?"type":"(\w+)"(?:,"payload":\{"type":"(\w+)")?')
#: Items of the conversation that hold neither an answer of the user nor a question.
_NO_ANSWER = (
    b"reasoning",
    b"function_call_output",
    b"custom_tool_call",
    b"custom_tool_call_output",
    b"web_search_call",
)
#: Stands for the index of a question in a reply that names only its call.
_WHOLE_CALL = -1


class CodexState(str, Enum):
    """Possible outcomes of reading the approval evidence."""

    APPROVED = "approved"
    APPROVED_SESSION = "approved-session"
    DECLINED = "declined"
    MISSING = "missing"
    INVALID = "invalid"
    NO_SESSION = "no-session"
    NO_TRANSCRIPT = "no-transcript"


@dataclass(frozen=True)
class CodexAnswer:
    """An approval outcome and its user-facing explanation."""

    state: CodexState
    reason: str
    #: Whether the question was put to the user at all; tells a missing answer from a question never asked.
    asked: bool = False
    #: Where in the thread's record the answer stands, to tell which of two questions was answered last.
    line: int = -1


@dataclass
class _Asked:
    """A matching question's position, options, and reply status."""

    line: int
    standard_options: bool
    answered: bool = False
    answer: str = ""


def _newest_rollout(sessions: Path, thread_id: str) -> Path | None:
    """Select the newest matching regular file by modification time."""
    candidates = ((path.stat(), path) for path in sessions.glob(f"**/rollout-*{thread_id}*.jsonl"))
    newest = max(((info.st_mtime_ns, path) for info, path in candidates if S_ISREG(info.st_mode)), default=None)
    return newest[1] if newest is not None else None


def _decode(raw: object) -> Any:
    """Decode a JSON string or line, returning None for malformed data."""
    if not isinstance(raw, (str, bytes)):
        return None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None


def _may_answer(raw: bytes) -> bool:
    """Say whether a line that cannot be decoded may hold a user's answer or a question.

    One that shows neither may have been cut before it: only a record of a kind that holds none is passed over.
    """
    if not raw.strip():
        return False
    if _REPLY_OPEN.strip("<>").encode() in raw or _QUESTION_TOOL.encode() in raw:
        return True
    kind = _KIND.match(raw)
    return kind is None or (kind[1] == b"response_item" and kind[2] not in _NO_ANSWER)


def _spawned(record: dict[str, Any]) -> bool:
    """Recognize the recorded source of a spawned Codex thread."""
    payload = record.get("payload")
    if record.get("type") != "session_meta" or not isinstance(payload, dict):
        return False
    source = payload.get("source")
    subagent = source.get("subagent") if isinstance(source, dict) else None
    return isinstance(subagent, dict) and isinstance(subagent.get("thread_spawn"), dict)


def _matching_questions(
    arguments: dict[str, Any], question: str, line: int, options: tuple[str, ...]
) -> dict[int, _Asked]:
    """Keep every matching title at its original index, noting whether it offered exactly the expected options.

    An ask with changed, missing or malformed options still counts as the newest ask: its reply must be able to replace
    an older approval.
    """
    return {
        index: _Asked(line, item.get("options") == list(options))
        for index, item in enumerate(arguments["questions"])
        if isinstance(item, dict) and item.get("title") == question
    }


def _echoes(question: str) -> tuple[str, str]:
    """Return the two ways Codex repeats a question beside its answer: whole, or as its terminal shortens it.

    The terminal keeps the first 512 bytes, never half a character, and writes each line break as a space. The words
    alone prove nothing: the reply's call ID has to name a call that asked the whole question.

    Examples:
        >>> _echoes("Approve?" + chr(10) + "Job 1")[1], len(_echoes("x" * 600)[1])
        ('Approve? Job 1', 512)
    """
    start = question.encode("utf-8", "replace")[:_ECHO_BYTES].decode("utf-8", "ignore")
    return question, start.replace("\n", " ").replace("\r", " ")


def _envelope(item: dict[str, Any]) -> list[Any] | None:
    """Return the replies of a whole user message, or None for one that begins like a reply and cannot be read."""
    if item.get("type") != "message" or item.get("role") != "user":
        return []
    content = item.get("content")
    if not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict):
        return []
    block = content[0]
    text = block.get("text")
    if block.get("type") != "input_text" or not isinstance(text, str):
        return []
    text = text.strip()
    if not text.startswith(_REPLY_OPEN):
        return []
    replies = _decode(text[len(_REPLY_OPEN) : -len(_REPLY_CLOSE)]) if text.endswith(_REPLY_CLOSE) else None
    # Codex takes one answer without the list around it too.
    replies = [replies] if isinstance(replies, dict) else replies
    return replies if isinstance(replies, list) else None


def _user_replies(replies: list[Any], question: str) -> Iterator[tuple[str, int, str]]:
    """Yield the replies that repeat this question, with their call bindings."""
    for reply in replies:
        if not isinstance(reply, dict) or reply.get("question") not in _echoes(question):
            continue
        answer = reply.get("answer")
        named = reply.get("questionItemId")
        binding = _decode(named)
        # An id of a call alone can be a number too, which decodes.
        if isinstance(answer, str) and isinstance(named, str) and not isinstance(binding, list):
            yield named, _WHOLE_CALL, answer
        if not isinstance(answer, str) or not isinstance(binding, list) or len(binding) != 3:
            continue
        tool, call_id, index = binding
        if tool == _QUESTION_TOOL and isinstance(call_id, str) and type(index) is int:
            yield call_id, index, answer


def _read_rollout(rollout: BinaryIO, question: str, options: tuple[str, ...]) -> CodexAnswer:
    """Track replies to prior matching questions and reject an approval superseded by a pending ask."""
    calls: dict[str, dict[int, _Asked]] = {}
    questions: list[_Asked] = []
    repeated_ids: set[str] = set()
    latest: tuple[str, _Asked, str] | None = None
    at = -1
    unread = False
    approvals = options[:-1]
    for line, raw in enumerate(rollout):
        record = _decode(raw)
        if not isinstance(record, dict):
            # A cut-short line that carries a reply or a question may hold a newer answer than the one read so far.
            unread = unread or _may_answer(raw)
            continue
        if _spawned(record):
            return CodexAnswer(CodexState.NO_SESSION, "A spawned Codex thread cannot approve Colab use.")
        item = record.get("payload")
        if record.get("type") != "response_item" or not isinstance(item, dict):
            continue
        if item.get("type") == "function_call" and item.get("name") == _QUESTION_TOOL:
            call_id = item.get("call_id")
            arguments = _decode(item.get("arguments"))
            if not isinstance(call_id, str) or not call_id or not isinstance(arguments, dict):
                continue
            if not isinstance(arguments.get("questions"), list):
                continue
            # A reused call ID cannot distinguish which call the user answered.
            if call_id in calls:
                repeated_ids.add(call_id)
            matches = _matching_questions(arguments, question, line, options)
            calls[call_id] = matches
            # Keep pending questions even when a later call reuses their ID.
            questions.extend(matches.values())
            continue
        replies = _envelope(item)
        # One that cannot be read may hold a no, like a line that was cut short.
        unread = unread or replies is None
        for call_id, index, answer in _user_replies(replies or [], question):
            matching = calls.get(call_id, {})
            found = [matching[index]] if index in matching else []
            if index == _WHOLE_CALL and answer not in approvals:
                # An older client names only the call: enough to hear a no to all it asked, not to approve.
                found = list(matching.values())
            for asked in found if call_id not in repeated_ids else ():
                # Two different answers to one question approve nothing, whichever was written last.
                if asked.answered and asked.answer != answer:
                    answer = ""
                asked.answered = True
                asked.answer = answer
                latest, at = (call_id, asked, answer), line
                unread = False

    if unread and latest is not None and latest[2] in approvals:
        return CodexAnswer(CodexState.INVALID, "A later line of the Codex transcript cannot be read.", True, at)
    if latest is None or latest[0] in repeated_ids:
        return CodexAnswer(CodexState.MISSING, "The Codex transcript has no matching user answer.", bool(questions))
    _, asked, answer = latest
    if not asked.standard_options:
        why = f"The recorded question options differ from {_named(options)}."
        return CodexAnswer(CodexState.INVALID, why, True, at)
    if answer == options[-1]:
        return CodexAnswer(CodexState.DECLINED, "The user declined the request.", True, at)
    if answer not in approvals:
        return CodexAnswer(CodexState.INVALID, f"The recorded answer differs from {_named(options)}.", True, at)
    # An unanswered ask of the same words in the same call stands as late as any other, so it blocks the approval too.
    if any(other is not asked and other.line >= asked.line and not other.answered for other in questions):
        return CodexAnswer(CodexState.MISSING, "A newer matching question has no user answer yet.", True, at)
    # Two asks of the same words in one reply: any answer but an approval to the other one refuses, whatever the order.
    twins = [other.answer for other in questions if other is not asked and other.line >= asked.line and other.answered]
    if any(other not in approvals for other in twins):
        why = "A matching question at the same or a newer position was not approved."
        return CodexAnswer(CodexState.DECLINED, why, True, at)
    # The narrower of two approvals is the one that both gave.
    if all(given != "Approve" for given in [answer, *twins]):
        why = "The user approved the question for the agent session."
        return CodexAnswer(CodexState.APPROVED_SESSION, why, True, at)
    return CodexAnswer(CodexState.APPROVED, "The user approved the exact question.", True, at)


def _named(options: tuple[str, ...]) -> str:
    """Join the option labels for a sentence.

    Examples:
        >>> _named(("Approve", "Decline")), _named(("Approve", "Approve agent session", "Decline"))
        ('Approve and Decline', 'Approve, Approve agent session and Decline')
    """
    return f"{', '.join(options[:-1])} and {options[-1]}"


def read_answer(
    environ: Mapping[str, str], home: Path, question: str, options: tuple[str, ...] = ("Approve", "Decline")
) -> CodexAnswer:
    """Return the Codex thread's evidence for the exact question, asked with exactly these options.

    The last option refuses. ``Approve`` approves what the question shows; any other option in between approves it for
    the agent session and is reported as ``APPROVED_SESSION``.
    """
    thread_id = environ.get("CODEX_THREAD_ID")
    if not isinstance(thread_id, str) or not _THREAD_ID.fullmatch(thread_id):
        return CodexAnswer(CodexState.NO_SESSION, "There is no usable Codex thread ID.")
    if not isinstance(question, str):
        return CodexAnswer(CodexState.MISSING, "The Colab question is missing or malformed.")
    try:
        codex_home = Path(environ.get("CODEX_HOME") or home / ".codex")
        path = _newest_rollout(codex_home / "sessions", thread_id)
        if path is not None:
            with path.open("rb") as rollout:
                return _read_rollout(rollout, question, options)
    except (OSError, ValueError, TypeError, RecursionError):
        return CodexAnswer(CodexState.NO_TRANSCRIPT, "The Codex transcript could not be read.")
    return CodexAnswer(CodexState.NO_TRANSCRIPT, "No matching Codex transcript was found.")
