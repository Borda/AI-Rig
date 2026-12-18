#!/usr/bin/env python3
"""Persist the audit run's Codex bridge status and print whether a bridge pass may be dispatched.

Purpose:
    Replace the four-line status probe that the audit's adversarial, low-confidence remediation and fix modes each
    carried, so every dispatch site gets the same verdict from one tested implementation.
Scope:
    Runs the sibling ``check_bridge.py --status`` probe, writes the answer to ``<state-dir>/codex-status``, lets the
    run's quota marker override it, and reads the file back. The state directory is the audit session's
    ``${TMPDIR:-/tmp}/audit-state-${CSID}``; the caller derives it, because only the shell knows ``$PPID``.
Usage:
    ``codex_run_status.py --state-dir <dir>`` prints ``CODEX_AVAILABLE=true`` when the status is ``available`` and
    ``CODEX_AVAILABLE=false`` otherwise, then ``CODEX_STATUS=<status>`` so a skip can be logged with its reason.
Outputs:
    Two stdout lines. ``<state-dir>/codex-status`` holds the status as one LF-terminated line: ``available``,
    ``disabled``, ``stale``, ``absent`` or ``codex-blocked:quota``. The file is replaced, never written through: an
    entry planted at that predictable name, a symlink or a hard link, is removed first (``_sentinel_io``).
Failure:
    A failed or slow probe, or one printing anything but a known status line, counts as ``absent``. The quota marker
    is read after the probe returns, so a stop recorded by another audit participant while the probe ran still wins.
    An empty ``--state-dir`` is a usage error (exit 2), never the working directory. A missing state
    directory writes nothing, creates no directory and prints ``CODEX_AVAILABLE=false`` with one stderr line. A status
    that cannot be saved prints ``CODEX_AVAILABLE=false`` and exits 1, so neither the verdict nor a later read of the
    old file can let a bridge call through a quota stop. Every other outcome exits 0; exit 2 is an argparse usage error.
Used by:
    ``skills/audit/modes/adversarial.md`` (Phase B), ``modes/lowconf-remediation.md`` (Step 5b pass C) and
    ``modes/fix.md`` (Step 9). ``skills/audit/templates/checks-setup.md`` Check 7 keeps its own probe on purpose: it
    reports install health and must not honour a run's quota marker.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

# ``python -I`` drops the script directory, so the sibling import below needs it put back explicitly.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command, run_bounded  # noqa: E402
from _sentinel_io import sentinel_dir, write_private_text  # noqa: E402
from session_store import _mutation_lock  # noqa: E402

#: Sibling probe that reports the installed and enabled state of the bridge plugin.
_PROBE_SCRIPT = Path(__file__).resolve().parent / "check_bridge.py"
#: Seconds the probe may run; kept below the call site's 5000 ms tool budget so a hung probe still ends in a verdict.
_PROBE_TIMEOUT_SECONDS = 4.0
#: Status written when the probe fails, times out or cannot start.
_STATUS_ABSENT = "absent"
#: Only this status lets a bridge pass run.
_STATUS_AVAILABLE = "available"
#: Every status ``check_bridge.py --status`` can print; anything else is treated as ``absent``.
_PROBE_STATUSES = frozenset({_STATUS_AVAILABLE, "disabled", "stale", _STATUS_ABSENT})
#: Status that the run's quota marker forces for the rest of the run.
_STATUS_QUOTA = "codex-blocked:quota"
#: File in the run directory whose non-empty content records a bridge quota stop.
_QUOTA_MARKER = "codex-blocked.txt"
#: Bound the path after Bash-style NUL removal, and read at most this much at once.
_MAX_LINE_BYTES = 65536


def probe_status(probe: Path = _PROBE_SCRIPT, timeout: float = _PROBE_TIMEOUT_SECONDS) -> str:
    """Return the status the bridge probe reports, or ``absent`` when it cannot answer.

    Only a probe that exits 0 and whose first line is a known, newline-terminated status counts, so partial output from
    a failed run never reaches the sentinel. CRLF from a native-Windows child is folded to LF first.

    Args:
        probe: Path of the ``check_bridge.py`` script to run.
        timeout: Seconds to wait for the probe.

    Returns:
        One of ``available``, ``disabled``, ``stale`` or ``absent``.

    Examples:
        >>> probe_status(Path("/nonexistent/check_bridge.py"), timeout=1.0)
        'absent'
    """
    absent = _STATUS_ABSENT
    try:
        result = run_bounded(
            program_command(sys.executable, ["-I", str(probe), "--status"]),
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return absent
    if result.returncode != 0:
        return absent
    status, newline, _rest = result.stdout.decode("utf-8", errors="replace").replace("\r\n", "\n").partition("\n")
    return status if newline and status in _PROBE_STATUSES else absent


def first_line(path: Path) -> str | None:
    """Return the first newline-terminated line of ``path`` without its newline, the way ``IFS= read -r`` does.

    A final line with no newline is rejected, because ``read`` reports that case as a failure and the shell chains
    built on it then take their fallback branch.

    Args:
        path: File to read.

    Returns:
        The line, or ``None`` when the file is unreadable, no regular file, or holds no newline-terminated line.
    """
    try:
        if not path.is_file():  # a FIFO would block the open
            return None
        with path.open("rb") as handle:
            raw = bytearray()
            while chunk := handle.readline(_MAX_LINE_BYTES):
                raw.extend(chunk.replace(b"\0", b""))
                if len(raw) > _MAX_LINE_BYTES:
                    return None
                if raw.endswith(b"\n"):
                    return os.fsdecode(bytes(raw[:-1]))
    except (OSError, UnicodeDecodeError):
        return None
    return None


def quota_stopped(state_dir: Path) -> bool:
    """Report whether the run directory named by the session's ``run-dir`` sentinel holds a non-empty quota marker.

    A session whose run directory was never recorded reports ``False``, so an earlier run's marker cannot be inherited.

    Args:
        state_dir: The audit session's state directory.

    Returns:
        ``True`` when ``<run-dir>/codex-blocked.txt`` exists and is not empty.
    """
    run_dir = first_line(state_dir / "run-dir")
    if not run_dir:
        return False
    try:
        return (Path(run_dir) / _QUOTA_MARKER).stat().st_size > 0
    except (OSError, ValueError):
        return False


def _state_dir(raw: str) -> Path:
    """Parse ``--state-dir``, refusing an empty value that ``Path`` would turn into the working directory.

    Raises:
        argparse.ArgumentTypeError: The value is empty.

    Examples:
        >>> _state_dir("scratch/audit-state-x").name
        'audit-state-x'
    """
    if not raw:
        raise argparse.ArgumentTypeError("must name the audit state directory, not an empty string")
    return Path(raw)


def main(argv: list[str] | None = None) -> int:
    """Persist the probe result, apply the quota stop, and print the one-line availability verdict.

    The quota stop holds for the whole run: ``SKILL.md`` §Bridge quota stop writes the marker once, and every later
    probe in the run reads it back and reports ``codex-blocked:quota``, so no later site dispatches the bridge.

    Args:
        argv: Command-line arguments; defaults to ``sys.argv[1:]``.

    Returns:
        ``0`` for every probe outcome, ``1`` when the status cannot be saved. Argparse exits 2 on a usage error.
    """
    parser = argparse.ArgumentParser(
        prog="codex_run_status.py",
        description="Persist the audit run's Codex bridge status and print CODEX_AVAILABLE=true|false.",
    )
    parser.add_argument(
        "--state-dir",
        required=True,
        type=_state_dir,
        help="audit session state directory (${TMPDIR:-/tmp}/audit-state-${CSID}); holds run-dir and codex-status",
    )
    args = parser.parse_args(argv)
    code, status = 0, _STATUS_ABSENT
    try:
        state_dir = sentinel_dir(args.state_dir)
        exists = state_dir.is_dir()
    except OSError:
        exists = False
    if not exists:
        print(f"codex_run_status: state directory missing: {args.state_dir}", file=sys.stderr)
    else:
        status = probe_status()
        try:
            # Serialize the decision and publication so no delayed probe overwrites a peer's quota verdict.
            with _mutation_lock(state_dir):
                if quota_stopped(state_dir):  # read after the probe: a stop recorded while it ran still overrides it
                    status = _STATUS_QUOTA
                status_path = state_dir / "codex-status"
                write_private_text(status_path, f"{status}\n")
                # The marker writer runs independently of the probes and can stop the run during publication.
                if status != _STATUS_QUOTA and quota_stopped(state_dir):
                    status = _STATUS_QUOTA
                    write_private_text(status_path, f"{status}\n")
        except (OSError, ValueError) as error:
            print(f"codex_run_status: cannot save the status in {state_dir}: {error}", file=sys.stderr)
            if status == _STATUS_AVAILABLE:
                status = "status-write-failed"
            code = 1
    available = code == 0 and status == _STATUS_AVAILABLE
    print(f"CODEX_AVAILABLE={'true' if available else 'false'}")
    print(f"CODEX_STATUS={status}")
    return code


if __name__ == "__main__":
    sys.exit(main())
