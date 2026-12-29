"""The launch gate: the user's answer to the exact question, read from the host's own record.

This is discipline against a model lapse, not a security boundary: a command built to forge a transcript, or to call a
provider CLI directly, is not stopped by it.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .model import JobsError

HEADER = "jobs-run"
OPTIONS = ("Approve", "Decline")
#: What the two options say under their labels, so that neither can contradict the question above them.
DESCRIPTIONS = ("Rent and run exactly what the question shows", "Rent nothing")
#: The option between them in a question that names a total for the agent session, and what it says.
SESSION_OPTION = "Approve agent session"
SESSION_DESCRIPTION = "Also start later jobs without asking, within the session limits the question shows"
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}")


class NeverAsked(JobsError):
    """The question was never put to the user, so there is no answer an earlier approval could contradict."""


def choices(session: bool) -> tuple[tuple[str, str], ...]:
    """Return the labels and descriptions a question offers, in order; the last one refuses.

    Examples:
        >>> [label for label, _ in choices(False)], [label for label, _ in choices(True)]
        (['Approve', 'Decline'], ['Approve', 'Approve agent session', 'Decline'])
    """
    first, last = zip(OPTIONS, DESCRIPTIONS)
    return (first, (SESSION_OPTION, SESSION_DESCRIPTION), last) if session else (first, last)


def in_codex(environ: Mapping[str, str]) -> bool:
    """Return whether this call runs in a Codex thread; a Claude session id wins when both hosts left one.

    Examples:
        >>> in_codex({"CODEX_THREAD_ID": "t"}), in_codex({"CODEX_THREAD_ID": "t", "CLAUDE_CODE_SESSION_ID": "s"})
        (True, False)
    """
    return bool(environ.get("CODEX_THREAD_ID")) and not environ.get("CLAUDE_CODE_SESSION_ID")


def _codex_reader() -> Any:
    """Load the Codex record reader beside the package; isolated mode keeps that directory off ``sys.path``."""
    name = "jobs_runner_codex_approval"
    module = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / "codex_approval.py")
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        sys.modules[name] = module  # registered before exec so dataclasses can resolve annotations
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


#: Stands in for a line that cannot be decoded and may hold a newer answer.
_UNREAD: dict[str, Any] = {"unread": True}


def _records(path: Path) -> list[dict[str, Any]]:
    records = []
    for raw in path.read_bytes().splitlines():
        try:
            record = json.loads(raw)
        except (ValueError, RecursionError):
            if b"tool_result" in raw or b"AskUserQuestion" in raw:
                records.append(_UNREAD)
            continue
        if isinstance(record, dict) and record.get("isSidechain") is not True:
            records.append(record)
    return records


def _blocks(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [item for item in content if isinstance(item, dict)] if isinstance(content, list) else []


def _asks(call_input: Any, text: str) -> bool:
    """Return whether a question call put exactly these words to the user."""
    if not isinstance(call_input, dict):
        return False
    return any(isinstance(item, dict) and item.get("question") == text for item in call_input.get("questions") or [])


def _fits(call_input: Any, text: str, session: bool = False) -> bool:
    """Return whether a question call asked exactly this, with the fixed header and options and no filled answer."""
    if not isinstance(call_input, dict) or call_input.get("answers"):
        return False
    found = False
    for item in call_input.get("questions") or []:
        if not isinstance(item, dict) or item.get("question") != text:
            continue
        options = [option for option in item.get("options") or [] if isinstance(option, dict)]
        shown = [(option.get("label"), option.get("description"), option.get("preview")) for option in options]
        fixed = [(label, note, None) for label, note in choices(session)]
        if item.get("header") != HEADER or shown != fixed or item.get("multiSelect") is True:
            return False
        found = True
    return found


def _claude_answer(records: list[dict[str, Any]], text: str, session: bool = False) -> str | None:
    """Return the newest answer the main conversation gave to exactly this question."""
    return _claude_answered(records, text, session)[0]


def _claude_answered(records: list[dict[str, Any]], text: str, session: bool) -> tuple[str | None, int]:
    """Return the newest answer to exactly this question and its place in the transcript, -1 without one."""
    asked: set[str] = set()
    #: Asked with the same words but another header or options: such a call can refuse, never approve.
    loose: set[str] = set()
    answer, at = None, -1
    approvals = [label for label, _ in choices(session)[:-1]]
    for place, record in enumerate(records):
        if record is _UNREAD and answer in approvals:
            # What it holds is unknown, so the approval before it no longer stands.
            answer = None
        for block in _blocks(record):
            if record.get("type") == "assistant" and block.get("name") == "AskUserQuestion":
                if _asks(block.get("input"), text):
                    answer = None
                if _fits(block.get("input"), text, session):
                    asked.add(str(block.get("id")))
                elif _asks(block.get("input"), text):
                    loose.add(str(block.get("id")))
            elif record.get("type") == "user" and str(block.get("tool_use_id")) in asked | loose:
                result = record.get("toolUseResult")
                answers = result.get("answers") if isinstance(result, dict) else None
                answered = isinstance(answers, dict) and block.get("is_error") is not True
                given = answers.get(text) if answered else None
                if str(block.get("tool_use_id")) in asked or given not in approvals:
                    answer, at = given, place
    return answer, at


def _was_asked(records: list[dict[str, Any]], text: str) -> bool:
    """Say whether the main conversation put these words to the user, with whatever options."""
    return any(
        record.get("type") == "assistant" and block.get("name") == "AskUserQuestion" and _asks(block.get("input"), text)
        for record in records
        for block in _blocks(record)
    )


def _host_note(environ: Mapping[str, str]) -> str:
    """Say which host's record was read when both hosts left an id."""
    if not environ.get("CODEX_THREAD_ID"):
        return ""
    return " Both CODEX_THREAD_ID and CLAUDE_CODE_SESSION_ID are set, so the Claude transcript was read."


def _transcript(environ: Mapping[str, str], home: Path) -> Path:
    session = environ.get("CLAUDE_CODE_SESSION_ID") or ""
    if not _SESSION.fullmatch(session):
        raise JobsError("no usable session id; a non-interactive run cannot be approved", "APPROVAL=no-session")
    config = Path(environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    found = sorted((config / "projects").glob(f"*/{session}.jsonl"), key=lambda path: (path.stat().st_mtime_ns, path))
    if not found:
        raise JobsError("this session's transcript was not found." + _host_note(environ), "APPROVAL=no-transcript")
    return found[-1]


def answered_at(environ: Mapping[str, str], home: Path, text: str, session: bool = False) -> int:
    """Return the place in the host's record of the last answer to exactly this question, or -1 without one.

    Two questions of one agent session can be compared by it: the larger one was answered later.

    Raises:
        JobsError: The record cannot be read.
    """
    if in_codex(environ):
        labels = tuple(label for label, _ in choices(session))
        return _codex_reader().read_answer(environ, home, text, labels).line
    try:
        return _claude_answered(_records(_transcript(environ, home)), text, session)[1]
    except OSError as error:
        raise JobsError(f"the session transcript is unreadable: {error}", "APPROVAL=no-transcript") from error


def check(environ: Mapping[str, str], home: Path, text: str, session: bool = False) -> bool:
    """Require the newest answer to exactly this question to be an approval.

    ``session`` says that the question named a total for the agent session, so it was to be asked with the third option;
    asked with another set of options it approves nothing.

    Returns:
        Whether it was approved for the agent session, not for its own jobs alone.

    Raises:
        NeverAsked: With ``APPROVAL=missing``: the user has not seen this question.
        JobsError: With ``APPROVAL=missing|declined|no-session|no-transcript`` and the reason.
    """
    if in_codex(environ):
        labels = tuple(label for label, _ in choices(session))
        answer = _codex_reader().read_answer(environ, home, text, labels)
        if answer.state.value not in ("approved", "approved-session"):
            unseen = answer.state.value == "missing" and not answer.asked
            kind = NeverAsked if unseen else JobsError
            raise kind("Codex shows no approval of this exact question", f"APPROVAL={answer.state.value}")
        return answer.state.value == "approved-session"
    try:
        records = _records(_transcript(environ, home))
    except OSError as error:
        raise JobsError(f"the session transcript is unreadable: {error}", "APPROVAL=no-transcript") from error
    answer_text = _claude_answer(records, text, session)
    if answer_text == OPTIONS[0]:
        return False
    if session and answer_text == SESSION_OPTION:
        return True
    if answer_text == OPTIONS[1]:
        raise JobsError("the user declined this request", "APPROVAL=declined")
    # An answer in the user's own words, or a dismissed question, is no approval and no lack of a question either.
    raise (JobsError if _was_asked(records, text) else NeverAsked)(
        "no Approve of this exact question; ask from the main conversation with the printed text byte for byte, and "
        "with the options and descriptions the skill gives." + _host_note(environ),
        "APPROVAL=missing",
    )
