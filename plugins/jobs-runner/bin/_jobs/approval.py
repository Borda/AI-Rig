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
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}")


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


def _fits(call_input: Any, text: str) -> bool:
    """Return whether a question call asked exactly this, with the fixed header and options and no filled answer."""
    if not isinstance(call_input, dict) or call_input.get("answers"):
        return False
    found = False
    for item in call_input.get("questions") or []:
        if not isinstance(item, dict) or item.get("question") != text:
            continue
        options = [option for option in item.get("options") or [] if isinstance(option, dict)]
        shown = [(option.get("label"), option.get("description"), option.get("preview")) for option in options]
        fixed = [(label, note, None) for label, note in zip(OPTIONS, DESCRIPTIONS)]
        if item.get("header") != HEADER or shown != fixed or item.get("multiSelect") is True:
            return False
        found = True
    return found


def _claude_answer(records: list[dict[str, Any]], text: str) -> str | None:
    """Return the newest answer the main conversation gave to exactly this question."""
    asked: set[str] = set()
    #: Asked with the same words but another header or options: such a call can refuse, never approve.
    loose: set[str] = set()
    answer = None
    for record in records:
        if record is _UNREAD and answer == OPTIONS[0]:
            # What it holds is unknown, so the approval before it no longer stands.
            answer = None
        for block in _blocks(record):
            if record.get("type") == "assistant" and block.get("name") == "AskUserQuestion":
                if _asks(block.get("input"), text):
                    answer = None
                if _fits(block.get("input"), text):
                    asked.add(str(block.get("id")))
                elif _asks(block.get("input"), text):
                    loose.add(str(block.get("id")))
            elif record.get("type") == "user" and str(block.get("tool_use_id")) in asked | loose:
                result = record.get("toolUseResult")
                answers = result.get("answers") if isinstance(result, dict) else None
                answered = isinstance(answers, dict) and block.get("is_error") is not True
                given = answers.get(text) if answered else None
                if str(block.get("tool_use_id")) in asked or given != OPTIONS[0]:
                    answer = given
    return answer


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
    found = sorted((config / "projects").glob(f"*/{session}.jsonl"), key=lambda path: path.stat().st_mtime)
    if not found:
        raise JobsError("this session's transcript was not found." + _host_note(environ), "APPROVAL=no-transcript")
    return found[-1]


def check(environ: Mapping[str, str], home: Path, text: str) -> None:
    """Require the newest answer to exactly this question to be ``Approve``.

    Raises:
        JobsError: With ``APPROVAL=missing|declined|no-session|no-transcript`` and the reason.
    """
    if in_codex(environ):
        answer = _codex_reader().read_answer(environ, home, text)
        if answer.state.value != "approved":
            raise JobsError("Codex shows no approval of this exact question", f"APPROVAL={answer.state.value}")
        return
    try:
        answer_text = _claude_answer(_records(_transcript(environ, home)), text)
    except OSError as error:
        raise JobsError(f"the session transcript is unreadable: {error}", "APPROVAL=no-transcript") from error
    if answer_text == OPTIONS[0]:
        return
    if answer_text == OPTIONS[1]:
        raise JobsError("the user declined this request", "APPROVAL=declined")
    raise JobsError(
        "no Approve of this exact question; ask from the main conversation with the printed text byte for byte, and "
        "with the two option descriptions the skill gives." + _host_note(environ),
        "APPROVAL=missing",
    )
