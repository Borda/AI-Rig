"""The approval check against the session transcript."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .constants import _SESSION_ID, ANSWER_ONCE, ANSWER_SESSION, QUESTION_HEADER, QUESTION_OPTIONS
from .constants import in_codex as _in_codex
from .context import Ctx, _require_run, _require_supported
from .errors import Refused
from .host import Host
from .limits import spend
from .records import StateFile, _read_json, _write_text
from .scope import (
    Request,
    _newest_request,
    _question_path,
    _request_lines,
    _request_numbers,
    _require_recorded,
    _secret_like,
    render_question,
)
from .text import _field_text


@dataclass
class _Call:
    """One main-conversation ``AskUserQuestion`` call and the answer recorded for it."""

    order: int
    input: Any
    wire: Any
    answers: dict[str, Any] | None = None
    error: bool = False
    answer_order: int = -1
    #: A later line that cannot be read may hold a newer answer, so this one approves nothing.
    doubtful: bool = False


def _transcript(host: Host) -> Path:
    """Locate this session's transcript under the Claude config home."""
    session = host.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    if not _SESSION_ID.fullmatch(session):
        raise Refused(
            "no usable CLAUDE_CODE_SESSION_ID; a non-interactive run cannot be approved", "APPROVAL=no-session"
        )
    config = Path(host.environ.get("CLAUDE_CONFIG_DIR") or host.home / ".claude")
    found = sorted((config / "projects").glob(f"*/{session}.jsonl"), key=lambda path: (path.stat().st_mtime_ns, path))
    if not found:
        raise Refused("this session's transcript was not found", "APPROVAL=no-transcript")
    return found[-1]


def _json_line(raw: bytes) -> dict[str, Any] | None:
    """Parse one transcript line, or None when it is no JSON object."""
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


#: What the host writes in every line that holds a question or an answer; one of them surviving in a damaged line is
#: enough. The call id comes before the block type in lines of some host versions. A line cut before its first mark is
#: not recognized.
_ANSWER_MARKS = (b"tool_use_id", b"tool_result", b"toolUseResult", b"AskUserQuestion")


def _may_answer(raw: bytes) -> bool:
    """Say whether a line that cannot be read may hold a user's answer or a question.

    Examples:
        >>> _may_answer(b'{"type":"user","message":{"content":[{"type":"tool_result","tool')
        True
        >>> _may_answer(b'{"type":"assistant","message":{"content":[{"type":"text","te')
        False
    """
    return any(mark in raw for mark in _ANSWER_MARKS)


def _blocks(record: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return the content blocks of a transcript message."""
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [item for item in content if isinstance(item, dict)] if isinstance(content, list) else []


def _collect(record: Mapping[str, Any], calls: dict[str, _Call], order: int) -> None:
    """Record question calls from an assistant line and answers from a user line."""
    kind = record.get("type")
    wire = record.get("wireToolInputs") if isinstance(record.get("wireToolInputs"), dict) else {}
    for block in _blocks(record):
        if kind == "assistant" and block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion":
            calls[str(block.get("id"))] = _Call(order, block.get("input"), wire.get(block.get("id")))
        elif kind == "user" and block.get("type") == "tool_result" and str(block.get("tool_use_id")) in calls:
            call = calls[str(block.get("tool_use_id"))]
            result = record.get("toolUseResult")
            answers = result.get("answers") if isinstance(result, dict) else None
            call.answers = answers if isinstance(answers, dict) else {}
            call.error = block.get("is_error") is True
            call.answer_order = order


def _calls(path: Path) -> list[_Call]:
    """Read every main-conversation question call and its answer; sidechain lines never count.

    An answer before a line that cannot be read and may hold a newer one is marked doubtful.
    """
    calls: dict[str, _Call] = {}
    unread = -1
    try:
        with path.open("rb") as handle:
            for order, raw in enumerate(handle):
                record = _json_line(raw)
                if record is None:
                    unread = order if _may_answer(raw) else unread
                elif record.get("isSidechain") is not True:
                    _collect(record, calls, order)
    except OSError as error:
        raise Refused(f"the session transcript is unreadable: {error}", "APPROVAL=no-transcript") from error
    for call in calls.values():
        call.doubtful = call.answer_order < unread
    return list(calls.values())


def _questions(call: _Call) -> list[Mapping[str, Any]]:
    """Return the question objects of one call's input."""
    items = call.input.get("questions") if isinstance(call.input, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _asked(call: _Call, text: str) -> Mapping[str, Any] | None:
    """Return the question object with exactly this text, if the call asked it."""
    return next((item for item in _questions(call) if item.get("question") == text), None)


def _prefilled(value: Any) -> bool:
    """Return whether a recorded tool input carries answers the model filled in."""
    answers = value.get("answers") if isinstance(value, dict) else None
    return bool(answers)


def _call_problem(call: _Call, question: Mapping[str, Any]) -> str | None:
    """Name what makes an answered call unfit as an approval, or None when it fits."""
    labels = [item.get("label") for item in question.get("options") or [] if isinstance(item, dict)]
    checks = (
        (question.get("header") != QUESTION_HEADER, f"the question header is not {QUESTION_HEADER}"),
        (
            labels != list(QUESTION_OPTIONS),
            "the options are not exactly Approve once, Approve agent session and Decline",
        ),
        (question.get("multiSelect") is True, "the question allowed several answers"),
        (_prefilled(call.input) or _prefilled(call.wire), "the question carried a pre-filled answer"),
        (call.error, "the answer was recorded as an error"),
    )
    return next((message for failed, message in checks if failed), None)


def _first_difference(expected: str, actual: str) -> int:
    """Return the first offset where two texts differ."""
    for index, (left, right) in enumerate(zip(expected, actual)):
        if left != right:
            return index
    return min(len(expected), len(actual))


def _missing_reason(calls: Sequence[_Call], text: str) -> str:
    """Explain why no answered call matches, with the first differing offset for a changed text."""
    if any(_asked(call, text) is not None for call in calls):
        return "the question was asked but has no answer yet"
    near = [
        (call.order, item.get("question"))
        for call in calls
        for item in _questions(call)
        if item.get("header") == QUESTION_HEADER and isinstance(item.get("question"), str)
    ]
    if not near:
        return f"no {QUESTION_HEADER} question was asked in this session"
    asked = max(near)[1]
    return (
        f"the newest {QUESTION_HEADER} question differs from the current one at offset {_first_difference(text, asked)}"
    )


def _codex_reader() -> Any:
    """Load the Codex record reader beside this file; isolated mode keeps this directory off ``sys.path``."""
    name = "colab_session_codex_approval"
    module = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / "codex_approval.py")
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        sys.modules[name] = module  # registered before exec so dataclasses can resolve annotations
        spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def check_transcript(host: Host, text: str) -> None:
    """Require the newest main-conversation answer to exactly this question to be ``Approve once`` or ``Approve
    session``.

    The record read is the host's own: the Claude Code session transcript, or in a Codex thread its rollout.

    Raises:
        Refused: With ``APPROVAL=missing|invalid|declined|no-session|no-transcript`` and the reason.
    """
    if _in_codex(host.environ):
        answer = _codex_reader().read_answer(host.environ, host.home, text)
        if answer.state.value != "approved":
            raise Refused(answer.reason, f"APPROVAL={answer.state.value}")
        return
    calls = _calls(_transcript(host))
    answered = [call for call in calls if call.answers is not None and _asked(call, text) is not None]
    if not answered:
        raise Refused(_missing_reason(calls, text), "APPROVAL=missing")
    newest = max(answered, key=lambda call: call.answer_order)
    problem = _call_problem(newest, _asked(newest, text) or {})
    if problem is not None:
        raise Refused(problem, "APPROVAL=invalid")
    answer = (newest.answers or {}).get(text)
    if answer is None:
        raise Refused("the transcript records no answer for this question", "APPROVAL=invalid")
    if answer not in (ANSWER_ONCE, ANSWER_SESSION):
        raise Refused(f"the user answered {answer!r}", "APPROVAL=declined")
    if newest.doubtful:
        raise Refused(
            "a later line of the session transcript cannot be read and may hold a newer answer", "APPROVAL=invalid"
        )


def _session_texts(calls: Sequence[_Call]) -> set[str]:
    """Return the question texts whose newest well-formed answer is ``Approve agent session``; a later answer revokes,
    and so does a later line that cannot be read and may hold one."""
    newest: dict[str, tuple[int, str]] = {}
    for call in calls:
        if call.answers is None:
            continue
        for item in _questions(call):
            text = item.get("question")
            answer = call.answers.get(text) if isinstance(text, str) else None
            if answer is None or call.doubtful or _call_problem(call, item) is not None:
                continue
            if text not in newest or call.answer_order > newest[text][0]:
                newest[text] = (call.answer_order, answer)
    return {text for text, (_, answer) in newest.items() if answer == ANSWER_SESSION}


def _fits_grant(grant: Request, ask: Request) -> bool:
    """Return whether a later request asks for nothing the granting request did not show.

    Same run, repository and hardware; limits no larger; the same or a narrower upload (an upload of uncommitted changes
    needs a grant that showed it, includes and the env file must already be in the grant). Program scope entries, names
    that look secret and env keys too short to redact must be among those the granting question showed or counted.
    Commands may differ: that is what a session grant is for.
    """
    g, a = grant.scope, ask.scope
    gl, al = g.limits, a.limits
    return (
        (a.run, a.repo, a.hw) == (g.run, g.repo, g.hw)
        and (gl.max_units is None or (al.max_units is not None and al.max_units <= gl.max_units))
        and al.max_runtime_minutes <= gl.max_runtime_minutes
        and (gl.keep_runtime or not al.keep_runtime)
        and (a.env_file is None or a.env_file == g.env_file)
        and set(a.short_env_keys) <= set(g.short_env_keys)
        and set(a.includes) <= set(g.includes)
        and set(a.patterns) <= set(g.patterns)
        and set(_secret_like((*a.paths, *a.patterns))) <= set(_secret_like((*g.paths, *g.patterns)))
        and a.byte_cap <= g.byte_cap
        and (grant.shown.worktree or not ask.shown.worktree)
    )


def _within_total(ctx: Ctx, state: StateFile, grant: Request, ask: Request) -> bool:
    """Return whether the run's spend before ``ask`` plus ``ask``'s own limits stays inside the grant's limits.

    The grant caps the run's total, not each request: what earlier requests of this run used counts, and ``ask`` may
    only spend what is left. Unreadable allocation time counts as spent, as it does for every other limit.
    """
    used = spend(ctx, state, ctx.host.clock())
    if used.runtime_unknown:
        return False
    before_ms = used.run_runtime_ms - used.runtime_ms
    if before_ms + ask.scope.limits.max_runtime_minutes * 60_000 > grant.scope.limits.max_runtime_minutes * 60_000:
        return False
    cap = grant.scope.limits.max_units
    if cap is None:
        return True
    before_units = used.run_units - (used.units or Decimal(0))
    return before_units + Decimal(str(ask.scope.limits.max_units)) <= Decimal(str(cap))


def session_covers(ctx: Ctx, state: StateFile, request: Request) -> bool:
    """Return whether an earlier ``Approve agent session`` of this run covers ``request``; Codex has no session grant.

    The grant is read from the session transcript like every approval: the question the user answered must match a
    request file of this run, written no later than ``request``, byte for byte.
    """
    if _in_codex(ctx.host.environ):
        return False
    try:
        texts = _session_texts(_calls(_transcript(ctx.host)))
    except Refused:
        return False
    if not texts:
        return False
    run_dir = ctx.run_dir(request.scope.run)
    for number in sorted((n for n in _request_numbers(run_dir) if n < request.number), reverse=True):
        try:
            grant = Request.from_json(_read_json(run_dir / f"request-{number}.json"), f"request-{number}.json")
            granted = render_question(grant) in texts
        except Refused:
            continue
        if granted and _fits_grant(grant, request) and _within_total(ctx, state, grant, request):
            return True
    return False


def covered_lines(ctx: Ctx, state: StateFile, request: Request) -> list[str]:
    """Return ``APPROVAL=session`` when an earlier ``Approve agent session`` covers the request, so no question is
    asked."""
    return ["APPROVAL=session"] if session_covers(ctx, state, request) else []


def _gate(ctx: Ctx, state: StateFile) -> Request:
    """Require a supported machine, no campaign stop and the user's approval of the newest request."""
    _require_supported(ctx.host)
    if state.block.stop is not None:
        reason = _field_text(state.block.stop.reason)
        raise Refused(f"the campaign stopped: {reason}", f"STOPPED={reason}")
    found = _newest_request(ctx, _require_run(state))
    if found is None:
        raise Refused("no approval request exists; run request first", "APPROVAL=missing")
    request, file_number = found
    if request.scope.repo != ctx.root.as_posix():
        raise Refused("the request names another repository", "APPROVAL=changed", *_request_lines(ctx, request))
    _require_recorded(state, request, file_number)
    question = render_question(request)
    try:
        check_transcript(ctx.host, question)
    except Refused as error:
        if "APPROVAL=missing" in error.lines and session_covers(ctx, state, request):
            return request
        if "APPROVAL=missing" in error.lines or "APPROVAL=invalid" in error.lines:
            # The next question must use the same text the gate checks, including after an upgrade.
            _write_text(_question_path(ctx, request), question)
        raise Refused(error.message, *error.lines, *_request_lines(ctx, request)) from error
    return request
