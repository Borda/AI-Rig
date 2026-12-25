#!/usr/bin/env python
"""Acquire the branch mutex for a resolve run.

Purpose: Prevent overlapping resolves from editing the same branch across worktrees. Scope: Hold the common acquisition
guard from the stale-lock sweep through publication of the complete claim. Keep a live lock in place when its own
session resumes. Usage: python -I resolve_branch_mutex.py -- LOCK CLAIM BRANCH The caller supplies the branch lock path,
a private file containing the parent PID, timestamp and session ID, and the branch name for diagnostics. Run from the
checkout root. Outputs: Publish or refresh LOCK and print the healer's findings and any re-entry notice. The caller
removes the temporary claim on exit if it still exists. Failure: Exit nonzero on contention, failed sweep or failed
publication. Used by: The concurrency guard in skills/resolve/modes/dispatch-prelude.md.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path

#: Sibling import: bin/ is not a package, and ``python -I`` leaves the script directory off the import path.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import run_bounded  # noqa: E402

#: Seconds allowed for the sweep. The healer makes two Git calls of up to 30 seconds and must report them itself.
_SWEEP_TIMEOUT = 90


def _sweep_problem() -> str:
    """Run the stale-lock sweep, print what it found and return why it cannot be trusted, or an empty string."""
    healer = Path(__file__).with_name("heal_git_artifacts.py")
    command = [sys.executable, "-I", str(healer), "locks", "--pattern", "oss-resolve-*.lock", "--apply"]
    try:
        done = run_bounded(command, timeout=_SWEEP_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"did not finish ({exc})"
    print(done.stdout.decode("utf-8", errors="replace"), end="")
    print(done.stderr.decode("utf-8", errors="replace"), end="", file=sys.stderr)
    return f"failed (exit {done.returncode})" if done.returncode else ""


def main(argv: list[str] | None = None) -> int:
    """Sweep stale locks and claim the branch without waiting for another sweep.

    Examples:
        No doctest — takes filesystem locks. Covered by pytest.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lock", type=Path)
    parser.add_argument("claim", type=Path)
    parser.add_argument("branch")
    args = parser.parse_args(argv)
    lock, claim, branch = args.lock, args.claim, args.branch
    # Healer sweeps every branch. Serialize sweep through publication across worktrees, even if old parent exits.
    with (lock.parent / "oss-resolve.acquire").open("a+b") as guard:
        try:
            if os.name == "nt":
                import msvcrt

                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            print(f"! BLOCKED — cannot reserve branch mutex sweep ({exc}); retry acquisition")
            return 1
        problem = _sweep_problem()
        if problem:
            print(f"! BLOCKED — stale-lock sweep {problem}; retry acquisition")
            return 1
        if lock.is_file() and not lock.is_symlink():
            with lock.open("rb") as held:
                holder = held.readline(4096).split()
            pid, _, session = claim.read_bytes().split()
            # same session = this orchestrator's own earlier run (BLOCKED exit, retry, resume):
            # one session never runs two resolves at once, so its PID being alive proves nothing
            if len(holder) != 3 or holder[2] != session:
                print(f"! BLOCKED — another oss:resolve is active on branch '{branch}' (lock: {lock}) — aborting.")
                print(
                    "  Healer kept it: the lock is under the age cap and the holder may still be active. "
                    "Wait, or delete it if you know that run died."
                )
                return 1
            if holder[0] == pid:
                os.utime(lock)
            else:
                # Transfer liveness to resumed parent without opening an unlocked interval.
                os.replace(claim, lock)
            print(f"→ lock on '{branch}' was left by this session's earlier run — re-acquiring")
        else:
            # Link a complete record exclusively so a concurrent claimant can neither replace it nor see a partial PID.
            try:
                os.link(claim, lock)
            except OSError as exc:
                print(f"! BLOCKED — cannot claim branch mutex on '{branch}' ({exc})")
                return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.exit(main())
