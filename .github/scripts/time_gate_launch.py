"""Time the PowerShell launch that gates use on Windows.

Temporary diagnostic: gates launch PowerShell with a filtered environment, and Windows gate tests take 40-85 s. Remove
this script, `spawn_log/` and the workflow step once the cause is confirmed or ruled out.

First compare a bare launch across environments. Then run one slow gate test with a spawn log, which shows where it
waits if the bare launch is fast.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parents[1]
SLOW_TEST = (
    "plugins/codex-rig/tests/review/gate/test_macos_worktree_sandbox.py"
    "::test_public_gate_respects_requested_sandbox[ordinary-free-form-command]"
)
#: Seconds for the traced run: above pytest's own 120 s limit per test, below the 10 minutes of the workflow step.
SLOW_TEST_TIMEOUT_SECONDS = 300


def time_launches() -> None:
    """Print how long one gate command takes under each candidate environment."""
    sys.path.insert(0, str(ROOT / "plugins/codex-rig/shared"))
    from run_gates import command_argv, gate_environment

    full, filtered = dict(os.environ), gate_environment()
    names = {name.upper(): name for name in full}
    cases = {"full": full, "filtered": filtered}
    for extra in ("PSMODULEANALYSISCACHEPATH", "PSMODULEPATH"):
        print(extra, "set on runner:", extra in names)
        if extra in names:
            cases[f"filtered+{extra}"] = {**filtered, names[extra]: full[names[extra]]}
    for label, environment in cases.items():
        for attempt in (1, 2):
            with tempfile.TemporaryDirectory() as directory:
                started = time.monotonic()
                code = subprocess.run(  # noqa: S603 - the gate's own argv for a fixed command
                    command_argv("echo ran > marker"),
                    cwd=directory,
                    env=environment,
                    capture_output=True,
                    check=False,
                    timeout=180,
                ).returncode
                print(f"{label} #{attempt}: {time.monotonic() - started:.1f}s exit={code}", flush=True)


def trace_slow_test() -> int:
    """Run the slow gate test with the spawn log on, print the log and return the exit code of pytest.

    The repository's timeout runner stops the whole process tree of a hanging run; the exit code is then 124.
    """
    with tempfile.TemporaryDirectory() as directory:
        log = Path(directory) / "spawn.log"
        environment = {**os.environ, "SPAWNLOG": str(log), "PYTHONPATH": str(SCRIPTS / "spawn_log")}
        limit = ["--timeout-seconds", str(SLOW_TEST_TIMEOUT_SECONDS), "--label", "slow gate test", "--"]
        command = ["uv", "run", "--only-group", "test", "pytest", "-q", "--durations=3", SLOW_TEST]
        # `-I` keeps PYTHONPATH, and with it the spawn log, out of the runner; the command still inherits both.
        code = subprocess.run(  # noqa: S603 - fixed argv
            [sys.executable, "-I", str(ROOT / "scripts" / "run_with_timeout.py"), *limit, *command],
            cwd=ROOT,
            env=environment,
            check=False,
        ).returncode
        if log.is_file():
            print(log.read_text(encoding="utf-8", errors="replace"))
    return code


def main() -> int:
    """Run both measurements."""
    time_launches()
    return trace_slow_test()


if __name__ == "__main__":
    raise SystemExit(main())
