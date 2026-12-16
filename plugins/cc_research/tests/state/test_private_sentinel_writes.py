"""Research sentinel writers never write through a file or symlink planted at the predictable sentinel name.

The writers persist state in ``${TMPDIR}/<name>-${CSID}``. ``TMPDIR`` may be the machine-wide ``/tmp``, so another local
user can plant a symlink at that name before the skill runs; a plain ``Path.write_text`` would follow it and overwrite
the link target. Each writer now goes through ``_sentinel_io.write_private_text``: the planted entry is removed and a
fresh owner-only file is created in its place.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from _research_marks import skip_no_symlink

_BIN = Path(__file__).resolve().parents[2] / "bin"
_CSID = "l84sess"
# The PATH lookup, never a bare "bash": native Windows resolves that through System32 first and starts the WSL launcher.
_BASH = shutil.which("bash")


@pytest.fixture
def planted(tmp_path: Path) -> tuple[Path, Path]:
    """Return ``(sentinel_dir, victim)``: a temp dir and a file inside it that a followed symlink would overwrite."""
    victim = tmp_path / "victim.txt"
    victim.write_text("untouched\n", encoding="utf-8")
    return tmp_path, victim


@skip_no_symlink
@pytest.mark.parametrize(
    ("script", "args", "sentinel_name", "expected"),
    [
        pytest.param(
            "check_output_within_root.py",
            ["--parse-out", "plan.md", "--sentinel", "research-l84"],
            f"research-l84-{_CSID}",
            "program.md\n",
            id="check-output-within-root",
        ),
        pytest.param(
            "parse_kaggle_args.py",
            ['titanic --keep "x"'],
            f"kaggle-keep-items-{_CSID}",
            "x\n",
            id="parse-kaggle-args",
        ),
    ],
)
def test_replaces_planted_symlink(
    planted: tuple[Path, Path], script: str, args: list[str], sentinel_name: str, expected: str
) -> None:
    """A symlink planted at the sentinel name is replaced by a private regular file; its target stays untouched.

    Before the fix the writer followed the link and overwrote ``victim.txt`` with the sentinel value. Each script runs
    as a real subprocess because the sentinel write at process level is the contract; the file must also be owner-only.
    """
    tmp, victim = planted
    sentinel = tmp / sentinel_name
    sentinel.symlink_to(victim)
    env = {**os.environ, "TMPDIR": str(tmp), "CSID": _CSID}

    proc = subprocess.run(
        [sys.executable, str(_BIN / script), *args], cwd=tmp, env=env, capture_output=True, text=True, timeout=30
    )

    assert proc.returncode == 0, proc.stderr
    assert victim.read_text(encoding="utf-8") == "untouched\n"
    assert not sentinel.is_symlink()
    assert sentinel.read_text(encoding="utf-8") == expected
    assert sys.platform == "win32" or stat.S_IMODE(sentinel.stat().st_mode) == 0o600


def _plan_sentinel_lines() -> str:
    """Return the lines of the plan skill's argument block that call the writer for the two argument sentinels."""
    lines = (_BIN.parent / "skills/plan/SKILL.md").read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if "write_sentinel.py" in line and "research-plan-" in line)


def _run_plan_sentinel_lines(cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the plan skill's argument-sentinel lines in Bash; the writer reports in UTF-8 on every OS."""
    assert _BASH is not None
    return subprocess.run(
        [_BASH, "-c", _plan_sentinel_lines()],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


def _plant(kind: str, sentinel: Path) -> None:
    """Create the leftover ``kind`` at ``sentinel`` that a plain shell redirect cannot replace safely."""
    if kind == "read-only-file":
        sentinel.write_text("old.md\n", encoding="utf-8")
        sentinel.chmod(0o400)
    elif kind == "fifo":
        os.mkfifo(sentinel)
    else:
        sentinel.mkdir()


@pytest.mark.skipif(sys.platform == "win32" or _BASH is None, reason="needs POSIX permissions and bash")
@pytest.mark.parametrize("kind", ["read-only-file", "fifo"])
def test_plan_argument_sentinels_replace_leftover_instead_of_reusing_it(tmp_path: Path, kind: str) -> None:
    """A read-only leftover or a FIFO at the sentinel name is replaced, so the new invocation never reloads old.md.

    A shell redirect fails on the read-only file (the stale value survives) and blocks on the FIFO; the writer removes
    the entry and creates a fresh private file holding this invocation's value.
    """
    _plant(kind, tmp_path / f"research-plan-out-arg-{_CSID}")
    env = {**os.environ, "TMPDIR": str(tmp_path), "CSID": _CSID, "PLUGIN_ROOT": str(_BIN.parent)}
    env |= {"FILE_ARG": "train.py", "OUT_ARG": ""}

    proc = _run_plan_sentinel_lines(tmp_path, env)

    assert proc.returncode == 0, proc.stderr
    assert (tmp_path / f"research-plan-out-arg-{_CSID}").read_text(encoding="utf-8") == "\n"
    assert (tmp_path / f"research-plan-file-arg-{_CSID}").read_text(encoding="utf-8") == "train.py\n"


@pytest.mark.skipif(_BASH is None, reason="bash is not on PATH")
def test_plan_argument_block_stops_when_sentinel_name_is_a_directory(tmp_path: Path) -> None:
    """A directory at the sentinel name stops the block with the writer's message; no value is published over it."""
    (tmp_path / f"research-plan-file-arg-{_CSID}").mkdir()
    env = {**os.environ, "TMPDIR": tmp_path.as_posix(), "CSID": _CSID, "PLUGIN_ROOT": _BIN.parent.as_posix()}
    env |= {"FILE_ARG": "train.py", "OUT_ARG": ""}

    proc = _run_plan_sentinel_lines(tmp_path, env)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "! BLOCKED — cannot write sentinel" in proc.stderr
    assert not (tmp_path / f"research-plan-out-arg-{_CSID}").exists()
