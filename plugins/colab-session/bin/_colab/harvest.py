"""Harvesting job results: download, validation and the lease a delivered result is consumed under."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from .constants import LOG_CAP, SIZE_CAP, Fail
from .context import Ctx, _require_run
from .errors import InfraFailure, Refused, UsageError
from .lockfile import LockRecord, _drop_job_lease
from .records import Outstanding, StateFile, _record, fingerprint
from .remote import _download, _job_paths


@dataclass(frozen=True)
class JobResult:
    """A harvested job with its execution snapshot, artifacts, outcomes and environment fingerprint.

    ``lease`` is the lease that recorded the job's cell when the result was harvested, None when none was left; it is
    removed by its token only after the consuming write recorded the job's outcome.
    """

    job_id: str
    snapshot: str
    path: Path
    logs: Path
    runs: tuple[tuple[int, bool], ...]
    env: dict[str, str]
    lease: LockRecord | None = None
    #: ``(run number, seconds)`` of every run the approved runtime cut short; 0 seconds: it was never started.
    cut: tuple[tuple[int, int], ...] = ()

    def ok(self) -> bool:
        """Return whether every run exited 0 within its limit."""
        return all(code == 0 and not timed_out for code, timed_out in self.runs)

    def lines(self) -> list[str]:
        """Return the result lines a caller reads."""
        failed = sum(1 for code, _timed_out in self.runs if code != 0)
        timed_out = sum(1 for _code, flag in self.runs if flag)
        return [
            f"RESULT={self.path}",
            f"JOB={self.job_id}",
            f"LOGS={self.logs}",
            f"RUNS={len(self.runs)}",
            f"FAILED={failed}",
            f"TIMED_OUT={timed_out}",
            f"FINGERPRINT={json.dumps(self.env, sort_keys=True, separators=(',', ':'))}",
            *(_cut_line(index, seconds) for index, seconds in self.cut),
            *([_TIMEOUT_WARNING] if timed_out else []),
        ]


#: Printed with a result holding a killed run: repeating the command unchanged repeats the kill (measured: two
#: unchanged retries of one job ended in the same kill).
_TIMEOUT_WARNING = (
    "WARN=a run timed out and was killed; the same command with the same timeout times out again: "
    "raise the timeout or shrink the work"
)


def _cut_line(index: int, seconds: int) -> str:
    """Name one run the approved runtime minutes cut, so a budget limit never reads as the command's own."""
    if seconds == 0:
        return f"WARN=run {index} was not started: the approved runtime minutes were used up"
    return f"WARN=run {index} was limited to {seconds} s by the approved runtime minutes"


def log_names(repeats: int) -> list[str]:
    """Return the runner's per-run output file names, numbered from 1.

    Examples:
        >>> log_names(2)
        ['run1.out', 'run1.err', 'run2.out', 'run2.err']
    """
    return [f"run{index}.{stream}" for index in range(1, repeats + 1) for stream in ("out", "err")]


@dataclass(frozen=True)
class _Parsed:
    """The fields of a validated job result the helper acts on."""

    runs: tuple[tuple[int, bool], ...]
    env: dict[str, str]
    cut: tuple[tuple[int, int], ...] = ()


def _read_artifact_json(handle: BinaryIO, label: str) -> Any:
    """Decode a downloaded JSON record with a bounded read of the open file."""
    data = handle.read(SIZE_CAP + 1)
    if len(data) > SIZE_CAP:
        raise UsageError(f"{label} exceeds {SIZE_CAP} bytes", "ERROR=unreadable")
    try:
        return json.loads(data.decode("utf-8"))
    except ValueError as error:
        raise UsageError(f"cannot read {label}: {error}", "ERROR=unreadable") from error


def _parse_result(handle: BinaryIO, outstanding: Outstanding) -> _Parsed:
    """Validate a downloaded result for exactly this job and return its runs and fingerprint."""
    raw = _record(_read_artifact_json(handle, "job result"), "job result")
    runs = raw.get("runs")
    if raw.get("job_id") != outstanding.job_id or raw.get("snapshot") != outstanding.snapshot:
        raise UsageError("the result belongs to another job or snapshot", "ERROR=result-mismatch")
    valid = isinstance(runs, list) and len(runs) == outstanding.repeats
    parsed, cut = [], []
    for item in runs if valid else []:
        code, flag = (item.get("exit"), item.get("timed_out")) if isinstance(item, dict) else (None, None)
        if not isinstance(code, int) or isinstance(code, bool) or not isinstance(flag, bool):
            valid = False
            break
        parsed.append((code, flag))
        limit = item.get("limit_s")
        if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
            cut.append((len(parsed), limit))
    if not valid:
        raise UsageError("the result does not hold exactly one entry per run", "ERROR=result-malformed")
    return _Parsed(tuple(parsed), fingerprint(raw.get("env")), tuple(cut))


class _LogsMissing(Exception):
    """A job's result exists but not every log file it names does, so the harvest is incomplete."""


def _abandon_job(ctx: Ctx, state: StateFile, outstanding: Outstanding) -> None:
    """Forget a job that provably ended without a result, so the next call submits it again.

    The job is cleared first and only then the lease that recorded its cell is removed, by that lease's token: a call
    cut short in between leaves a lease of a job no longer outstanding, which the next call drops once it sees the job
    ended (``lock._check_lock``).
    """
    state.save(clear_job=outstanding.job_id)
    _drop_job_lease(ctx, state, outstanding.job_id)


def _checked_result(ctx: Ctx, state: StateFile, handle: BinaryIO, outstanding: Outstanding) -> _Parsed:
    """Parse a downloaded result; a malformed one, or one for another job or snapshot, frees the job.

    No later harvest can turn such a file into this job's result, so the job and its lock are dropped and the failure is
    ``transport`` (exit 4): the next identical call submits the job anew instead of failing the same way forever.
    """
    try:
        return _parse_result(handle, outstanding)
    except (UsageError, Refused) as error:
        _abandon_job(ctx, state, outstanding)
        raise InfraFailure(
            Fail.TRANSPORT, f"{error.message}; the job was dropped, so the next call submits it again", *error.lines
        ) from error


def _logs_dir(ctx: Ctx, run: str, job_id: str) -> Path:
    """Return the local folder a job's result and logs are saved in."""
    return ctx.run_dir(run) / "logs" / job_id


def _result_saved(ctx: Ctx, state: StateFile, job_id: str) -> bool:
    """Return whether this job's result was downloaded and checked: it is published locally only then."""
    return (_logs_dir(ctx, _require_run(state), job_id) / "result.json").is_file()


def _harvest(ctx: Ctx, state: StateFile, outstanding: Outstanding) -> JobResult | None:
    """Finish downloading a job's result and logs, reusing files already published for its ID.

    A result without all of its ``run<k>.out`` and ``run<k>.err`` files is an incomplete harvest (``_LogsMissing``): the
    job stays outstanding and is not consumed. A log download that fails as transport raises that failure with the job
    kept the same way. The job's lease is left as it is: a call that delivers the result removes it only after the
    consuming write, and a release that only keeps the result saves it here.
    """
    run = _require_run(state)
    state.refresh()
    if outstanding.job_id in state.block.consumed:
        raise UsageError("this job's result was already consumed", "ERROR=consumed")
    _spec, result_remote, logs_remote = _job_paths(run, outstanding.job_id)
    local = _logs_dir(ctx, run, outstanding.job_id)
    with _download(ctx, state, result_remote, local / "result.json", reuse=True) as result:
        if result is None:
            return None
        parsed = _checked_result(ctx, state, result, outstanding)
    missing = []
    for name in log_names(outstanding.repeats):
        with _download(ctx, state, logs_remote / name, local / name, reuse=True, cap=LOG_CAP) as log:
            if log is None:
                missing.append(name)
    if missing:
        raise _LogsMissing(", ".join(missing))
    return JobResult(
        outstanding.job_id, outstanding.snapshot, local / "result.json", local, parsed.runs, parsed.env, cut=parsed.cut
    )
