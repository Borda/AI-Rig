"""Pin grouped close-out to the current fence and the receipt's reconciliation state."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _oss_shell_plugin import render_shell
from _text_io import bash_blocks, bash_path, write_lf

_PLUGIN = Path(__file__).resolve().parents[2]
_PHASE = _PLUGIN / "skills" / "resolve" / "modes" / "dispatch-phase3.md"
_SIGNATURE = "closeout-status-bound-to-current-fence"


@pytest.fixture
def _installed_claude_plugins() -> None:
    """Use checkout helpers and keep the shared installer from copying plugins into a Claude home."""


@pytest.fixture
def replay_runner(tmp_path: Path) -> Path:
    """Run the shipped Python entry point with only Git's repository lookup doubled."""
    runner = tmp_path / "run_replay.py"
    write_lf(
        runner,
        "import subprocess\n"
        "import sys\n"
        "from pathlib import Path\n"
        "from unittest.mock import patch\n"
        "sys.stdout.reconfigure(newline='\\n')\n"
        "script = Path(sys.argv[1])\n"
        "assert script.name == 'resolve_group_replay.py' and sys.argv[2] == '--close-out'\n"
        "sys.path.insert(0, str(script.parent))\n"
        "import resolve_group_replay as replay\n"
        "def run_git(argv, **options):\n"
        '    """Answer the repository lookup without launching a Git process."""\n'
        "    assert argv == ['/fake/git', '--literal-pathspecs', 'rev-parse', '--show-toplevel'], argv\n"
        "    return subprocess.CompletedProcess(argv, 0, Path.cwd().as_posix().encode('utf-8'), b'')\n"
        "with patch.object(replay, 'find_on_path', return_value='/fake/git'), "
        "patch.object(replay, 'run_bounded', run_git):\n"
        "    sys.exit(replay.main(sys.argv[2:]))\n",
    )
    return runner


def _run_fence(block: str, scratch: Path, runner: Path) -> tuple[int, str, str]:
    """Execute a shipped Bash block with a checkout root and a Git-free Python runner."""
    python = shlex.quote(Path(sys.executable).as_posix())
    shim = shlex.quote(runner.as_posix())
    boundary = (
        'python() { case "${2:-}" in */write_sentinel.py) shift; '
        + python
        + ' -I "$@"; return;; esac; [ "$1" = -I ] || return 2; shift; '
        + f'{python} -I {shim} "$@"; }}\ngit() {{ exit 93; }}\n'
    )
    result = subprocess.run(
        [shutil.which("bash") or "bash", "--noprofile", "--norc", "-s"],
        input=render_shell(boundary + block, _PLUGIN, "oss").encode("utf-8"),
        cwd=scratch,
        env={
            **os.environ,
            "BASH_ENV": "",
            "CLAUDE_CODE_SESSION_ID": "closeout-test",
            "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
            "PYTHONIOENCODING": "utf-8",
            "TMPDIR": bash_path(scratch),
        },
        capture_output=True,
        check=False,
        timeout=30,
    )
    return result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")


@pytest.fixture
def group_run(tmp_path: Path) -> Path:
    """Record a prior fence and its validated group, with no input for a new group."""
    impl = tmp_path / "run"
    impl.mkdir()
    write_lf(tmp_path / "resolve-impl-dir-closeout-test", f"{impl.as_posix()}\n")
    write_lf(tmp_path / "resolve-pr-number-closeout-test", "n/a\n")
    write_lf(tmp_path / "resolve-pr-ref-closeout-test", "n/a (local report)\n")
    write_lf(impl / "group-commit-attempt.txt", "prior-attempt\n")
    write_lf(impl / "group-replay-fence-prior-attempt.json", json.dumps(["docs", ["17"], False]))
    write_lf(impl / "group-commit-now.txt.done", "docs 17\n")
    write_lf(impl / "group-ids.txt", "17\n")
    write_lf(impl / "item-tasks.tsv", "17\tt17\n")
    return impl


@pytest.fixture
def group_fences() -> tuple[str, str]:
    """Find the grouped commit and close-out blocks in the shipped mode."""
    blocks = bash_blocks(_PHASE.read_text(encoding="utf-8"))
    [index] = [i for i, block in enumerate(blocks) if '_GROUP_NOW="$IMPL_DIR/group-commit-now.txt"' in block]
    return blocks[index], blocks[index + 1]


@pytest.mark.parametrize(
    ("state", "expected_lines"),
    [
        pytest.param("settled", ("TaskUpdate target: item=17 task=t17",), id="current-settled"),
        pytest.param(
            "pending",
            (
                "! BLOCKED — group commit created, pending edits not replayed; not flipping the remaining tasks",
                "TaskUpdate target: item=17 task=t17",
            ),
            id="current-pending",
        ),
    ],
)
def test_closeout_distinguishes_settled_and_pending_receipts(
    group_run: Path, group_fences: tuple[str, str], replay_runner: Path, state: str, expected_lines: tuple[str, ...]
) -> None:
    """Report the current receipt's state even when the status file still says failed."""
    write_lf(group_run / "group-replay-receipt-docs.txt", f"commit {'a' * 40} target {'b' * 40} {state}\n17\n")
    write_lf(group_run / "group-commit-status.txt", "failed\n")
    _, closeout = group_fences

    code, stdout, stderr = _run_fence(closeout, group_run.parent, replay_runner)

    assert code == 0, f"{_SIGNATURE}: {stdout}{stderr}"
    assert tuple(stdout.splitlines()) == expected_lines, _SIGNATURE


def test_closeout_rejects_previous_receipt_after_new_fence_blocks(
    group_run: Path, group_fences: tuple[str, str], replay_runner: Path
) -> None:
    """Report an early fence failure without re-emitting a settled group's targets."""
    write_lf(group_run / "group-replay-receipt-docs.txt", f"commit {'a' * 40} target {'b' * 40} settled\n17\n")
    write_lf(group_run / "group-commit-status.txt", "ok\n")
    commit, closeout = group_fences

    code, stdout, stderr = _run_fence(commit, group_run.parent, replay_runner)
    assert code == 1, f"{_SIGNATURE}: {stdout}{stderr}"
    assert "group-commit-now.txt missing" in stdout, f"{_SIGNATURE}: {stdout}{stderr}"
    code, stdout, stderr = _run_fence(closeout, group_run.parent, replay_runner)

    assert code == 1, f"{_SIGNATURE}: {stdout}{stderr}"
    assert stdout.splitlines() == ["! BLOCKED — group commit failed; not flipping tasks for this group's items"], (
        _SIGNATURE
    )
