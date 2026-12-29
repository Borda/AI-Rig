"""The approval check against the session transcript."""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any

from .constants import _SESSION_ID, ANSWER_ONCE, ANSWER_SESSION, QUESTION_HEADER, QUESTION_OPTIONS, EntryState
from .constants import in_codex as _in_codex
from .context import Ctx, _require_run, _require_supported
from .errors import Refused
from .host import Host
from .limits import Room, room, with_shares
from .records import Entry, StateFile, _write_text
from .registry import _own_records, _save_if_current
from .scope import (
    Request,
    Scope,
    _asked_request,
    _named_request,
    _newest_request,
    _question_path,
    _request_lines,
    _require_recorded,
    _secret_like,
    _show_units,
    _shown_repo,
    render_question,
)
from .text import _field_text, visible_name

#: Answers that approve; any other one is a no.
_APPROVALS = (ANSWER_ONCE, ANSWER_SESSION)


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


def check_transcript(host: Host, text: str) -> str:
    """Require the newest main-conversation answer to exactly this question to be ``Approve once`` or ``Approve
    session``.

    The record read is the host's own: the Claude Code session transcript, or in a Codex thread its rollout.

    Returns:
        The approving answer; a Codex ``Approve`` is ``Approve once``, since Codex has no session approval.

    Raises:
        Refused: With ``APPROVAL=missing|invalid|declined|no-session|no-transcript`` and the reason.
    """
    if _in_codex(host.environ):
        answer = _codex_reader().read_answer(host.environ, host.home, text)
        if answer.state.value != "approved":
            raise Refused(answer.reason, f"APPROVAL={answer.state.value}")
        return ANSWER_ONCE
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
    if answer not in _APPROVALS:
        raise Refused(f"the user answered {answer!r}", "APPROVAL=declined")
    if newest.doubtful:
        raise Refused(
            "a later line of the session transcript cannot be read and may hold a newer answer", "APPROVAL=invalid"
        )
    return answer


def _answers(calls: Sequence[_Call]) -> dict[str, tuple[int, str]]:
    """Return the newest answer that counts to each question, with its line in the transcript, the oldest first.

    A no counts in any form. An approval counts only for a question of the exact form, and only while no later line that
    cannot be read may hold a newer answer.
    """
    found: dict[str, tuple[int, str]] = {}
    for call in sorted(calls, key=lambda call: call.answer_order):
        for item in _questions(call):
            text = str(item.get("question"))
            answer = (call.answers or {}).get(text)
            unfit = call.doubtful or _call_problem(call, item) is not None
            if answer is not None and not (unfit and answer in _APPROVALS):
                found.pop(text, None)
                found[text] = (call.answer_order, answer)
    return found


def _declined_at(answers: Mapping[str, tuple[int, str]], scope: Scope) -> int:
    """Return the line of the user's no when that is the newest answer about this run of this checkout, else -1."""
    about = [
        answer
        for text, answer in answers.items()
        if (named := _named_request(text)) and named["run"] == scope.run and _shown_repo(scope) in text
    ]
    order, value = about[-1] if about else (-1, ANSWER_ONCE)
    return -1 if value in _APPROVALS else order


def _fits_grant(grant: Request, ask: Request) -> bool:
    """Return whether a later request asks for nothing the granting request did not show.

    The same run unless the granting question named every run (repository and hardware match already); limits no larger;
    the same or a narrower upload (an upload of uncommitted changes needs a grant that showed it, includes must already
    be in the grant). A grant that showed one commit covers that commit only; one that showed committed files covers any
    commit. Program scope entries and names that look secret must be among those the granting question showed or
    counted. Commands may differ: that is what a session grant is for.
    """
    g, a = grant.scope, ask.scope
    gl, al = g.limits, a.limits
    return (
        (a.run == g.run or grant.shown.all_runs)
        and (gl.max_units is None or (al.max_units is not None and al.max_units <= gl.max_units))
        and al.max_runtime_minutes <= gl.max_runtime_minutes
        and (gl.keep_runtime or not al.keep_runtime)
        and set(a.includes) <= set(g.includes)
        and set(a.patterns) <= set(g.patterns)
        and set(_secret_like((*a.paths, *a.patterns))) <= set(_secret_like((*g.paths, *g.patterns)))
        and a.byte_cap <= g.byte_cap
        and (grant.shown.worktree or not ask.shown.worktree)
        and grant.shown.commit in (None, ask.shown.commit)
    )


def _has_share(record: Entry, grant: Request, request: Request) -> bool:
    """Return whether an allocation record holds the share a request takes from a session approval."""
    return (grant.digest, request.digest) in [(share.grant, share.request) for share in record.shares]


def _covered(ctx: Ctx, request: Request, record: Entry) -> Request | None:
    """Return the request with the session approvals it counts in, or None when no ``Approve agent session`` covers it.

    Codex has no session approval. The question the user answered must match a request file of this checkout, written no
    later than ``request``, byte for byte. A no about this run name ends every older approval for it. The newest one for
    every run name says that all later runs stay within its limits, so the request counts in that one too when an older
    one covers it. An approval the held ``record`` already has this request's share of goes on.
    """
    if _in_codex(ctx.host.environ):
        return None
    try:
        answers = _answers(_calls(_transcript(ctx.host)))
    except Refused:
        return None
    earlier = [
        (grant, order)
        for text, (order, value) in answers.items()
        if value == ANSWER_SESSION
        and (grant := _asked_request(ctx, text)) is not None
        and grant.created_at <= request.created_at
        and (grant.scope.repo, grant.scope.hw) == (request.scope.repo, request.scope.hw)
    ]
    earlier.sort(key=lambda item: (_has_share(record, item[0], request), item[0].created_at, item[0].digest))
    declined = _declined_at(answers, request.scope)
    cap = cover = None
    for grant, order in earlier:
        if grant.shown.all_runs:
            cap = grant
        if order > declined and _fits_grant(grant, request):
            cover = grant
    if cover is None:
        return None
    return dataclasses.replace(request, approvals=(cover,) if cap in (None, cover) else (cap, cover))


def _held_record(ctx: Ctx, state: StateFile) -> Entry:
    """Return the record of what the run holds, or of an attempt that may have left something; else a nameless one."""
    name = state.block.runtime.name if state.block.runtime is not None else None
    held = [entry for entry in _own_records(ctx, state, name)[0] if entry.ended_at is None]
    return max(held, key=lambda entry: entry.created_at, default=Entry("", EntryState.OPEN.value, [], "", math.inf, ""))


def _claim(ctx: Ctx, state: StateFile, request: Request, record: Entry) -> Request:
    """Take the request's share of its session approvals on what the run holds; without a holding, only look.

    A share already on record keeps its room until the release, so nothing another run does stops running work. Two runs
    can ask at the same moment, each holding only its own run lock, so the total is computed once more after the write:
    the call that writes second finds the other share and takes its own back. ``up`` does the same (``lost_room``). The
    share names the request only after that second look, so when this call dies before it, the next one looks again.
    """
    if _has_share(record, request.approvals[-1], request):
        return request
    now = ctx.host.clock()
    found = room(ctx, state, request, record, now)
    if found.fits and record.name:
        claimed = with_shares(ctx, state, request, record, now)
        unsettled = dataclasses.replace(
            claimed,
            shares=[
                dataclasses.replace(share, request="") if share.request == request.digest else share
                for share in claimed.shares
            ],
        )
        _save_if_current(ctx, record, unsettled)
        found = room(ctx, state, request, record, now)
        _save_if_current(ctx, unsettled, claimed if found.fits else record)
    if not found.fits:
        raise _no_room(ctx, request, found)
    return request


def _room_lines(found: Room) -> list[str]:
    """Say what the session approvals have left for a request that does not fit, or which record hides it."""
    if found.unread:
        paths = ", ".join(visible_name(f".temp/colab/{path}") for path in found.unread)
        why = "so what the session approval has left is unknown; Approve once works without it"
        return [f"WARN={paths} cannot be read, {why}, unless it is this run's own record or names no run"]
    minutes, units = max(0, found.left.runtime_ms) // 60_000, max(Decimal(0), found.left.units)
    if found.left.held_ms and not (minutes and units):
        return ["SESSION_LEFT=0 min; the runtimes still held take all of it"]
    if units.is_infinite():
        return [f"SESSION_LEFT={minutes} min"]
    return [f"SESSION_LEFT={minutes} min, {_show_units(float(units.quantize(Decimal('0.01'), ROUND_FLOOR)))} units"]


def covered_lines(ctx: Ctx, state: StateFile, request: Request) -> list[str]:
    """Return ``APPROVAL=session`` when an earlier ``Approve agent session`` covers the request, so no question is
    asked, or what is left of one that covers everything but the limits."""
    record = _held_record(ctx, state)
    covered = _covered(ctx, request, record)
    if covered is None:
        return []
    found = room(ctx, state, covered, record, ctx.host.clock())
    return ["APPROVAL=session"] if found.fits else _room_lines(found)


#: Why a request without room is refused, by the ``APPROVAL=`` value that chooses the next action.
_NO_ROOM = {
    "missing": "this question has no answer, and an earlier session approval has no room left for the request",
    "changed": "other runs used part of this session approval; run request again with limits that fit what is left",
    "invalid": "what other runs used of this session approval cannot be read; ask the same question again",
}


def _ask_lines(ctx: Ctx, request: Request) -> list[str]:
    """Write the question with the text the gate checks, also after an upgrade, and say how to ask it."""
    _write_text(_question_path(ctx, request), render_question(request))
    return _request_lines(ctx, request)


def _no_room(ctx: Ctx, request: Request, found: Room) -> Refused:
    """Build the refusal of a request that does not fit its session approvals."""
    answered = request.approvals[-1].digest == request.digest
    value = "missing" if not answered else "invalid" if found.unread else "changed"
    return Refused(_NO_ROOM[value], f"APPROVAL={value}", *_ask_lines(ctx, request), *_room_lines(found))


def lost_room(ctx: Ctx, state: StateFile, request: Request, record: Entry) -> Refused | None:
    """Return the refusal of a start that no longer fits now that its record is written, or None to go on."""
    if not request.approvals:
        return None
    found = room(ctx, state, request, record, record.created_at)
    return None if found.fits else _no_room(ctx, request, found)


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
    record = _held_record(ctx, state)
    try:
        answer = check_transcript(ctx.host, render_question(request))
    except Refused as error:
        covered = _covered(ctx, request, record) if "APPROVAL=missing" in error.lines else None
        if covered is not None:
            return _claim(ctx, state, covered, record)
        asks = {"APPROVAL=missing", "APPROVAL=invalid"}.intersection(error.lines)
        raise Refused(error.message, *error.lines, *(_ask_lines if asks else _request_lines)(ctx, request)) from error
    if answer == ANSWER_SESSION:
        return _claim(ctx, state, dataclasses.replace(request, approvals=(request,)), record)
    return request
