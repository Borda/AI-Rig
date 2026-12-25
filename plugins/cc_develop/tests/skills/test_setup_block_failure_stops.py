"""Run develop's merged setup blocks with one helper failing and prove the block stops on that failure.

Several setup commands that once ended their own block now share a block with later commands, and a later command's exit
status hides an earlier failure unless the earlier line carries its own ``|| exit``. Each case swaps one helper for a
shell function that fails with a known status, then checks the block ends with that status and never reaches the command
it used to be isolated from. A control run without the failing helper shows the block is runnable here, so the failure
is attributable to the stub.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _develop_shell_plugin import render_shell
from _develop_text import bash_blocks

_PLUGIN = Path(__file__).resolve().parents[2]
_CSID = "setup-stop"
_BASH = shutil.which("bash")
_requires_bash = pytest.mark.skipif(_BASH is None, reason="documented shell recipes require bash")


def _block(skill: str, marker: str) -> str:
    """Return the one fenced bash block of ``skill`` whose text holds ``marker``."""
    text = (_PLUGIN / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
    matches = [block for block in bash_blocks(text) if marker in block]
    assert len(matches) == 1, f"{skill}: {len(matches)} blocks hold {marker!r}"
    return matches[0]


def _failing_helper(script: str, status: int, first_argument: str = "") -> str:
    """Return a ``python`` shell function that fails one ``bin/`` helper and logs each call to it.

    Every call to ``script`` appends its first argument to ``calls.log`` in the sentinel directory, so a test can tell
    which later calls the block still made. The call returns ``status`` without running when ``first_argument`` is empty
    or matches; any other call reaches the real interpreter.
    """
    fails = f'[ "${{3:-}}" = {first_argument} ]' if first_argument else "true"
    return (
        "python() {\n"
        f'  if [ "$1" = -I ] && [[ "${{2:-}}" == */{script} ]]; then\n'
        '    printf \'%s\\n\' "${3:-}" >> "${TMPDIR}/calls.log"\n'
        f"    if {fails}; then return {status}; fi\n"
        "  fi\n"
        '  command python "$@"\n'
        "}\n"
    )


def _run(
    block: str, tmp_path: Path, *, arguments: str | None = None, skill: str = ""
) -> subprocess.CompletedProcess[str]:
    """Run ``block`` from ``tmp_path`` with a private sentinel directory and, when given, a saved invocation file."""
    if arguments is not None:
        (tmp_path / f"dev-{skill}-arguments-{_CSID}.txt").write_text(arguments, encoding="utf-8", newline="\n")
    env = {
        **os.environ,
        "TMPDIR": tmp_path.as_posix(),
        "HOME": tmp_path.as_posix(),
        "CLAUDE_CODE_SESSION_ID": _CSID,
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
        "PYTHONIOENCODING": "utf-8",
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ.get("PATH", ""))),
    }
    return subprocess.run(
        [_BASH or "bash", "-c", render_shell(block, _PLUGIN, "develop")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


def _calls(tmp_path: Path) -> list[str]:
    """Return the first arguments of every logged call to the failing helper, in order."""
    log = tmp_path / "calls.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _team_mode_written(tmp_path: Path) -> bool:
    """Report whether ``dev_parse_args.py`` ran, the last command of a flag-parsing block, and wrote its sentinel."""
    return any(path.name.startswith("dev-team-mode-") for path in tmp_path.iterdir())


@pytest.mark.parametrize("skill", ["fix", "refactor"])
@_requires_bash
def test_flag_parsing_block_completes_without_failing_helper(skill: str, tmp_path: Path) -> None:
    """Control: with every helper real, the merged flag-parsing block exits 0 and reaches ``dev_parse_args.py``."""
    result = _run(_block(skill, "/bin/extract-keep-flag.py"), tmp_path, arguments="tidy the module", skill=skill)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _team_mode_written(tmp_path)


@pytest.mark.parametrize(
    ("skill", "helper", "status"),
    [
        pytest.param("fix", "dev_run_dir.py", 3, id="fix-run-dir"),
        pytest.param("fix", "extract-keep-flag.py", 2, id="fix-keep-flag"),
        pytest.param("refactor", "extract-keep-flag.py", 2, id="refactor-keep-flag"),
    ],
)
@_requires_bash
def test_flag_parsing_block_stops_on_failing_earlier_helper(
    skill: str, helper: str, status: int, tmp_path: Path
) -> None:
    """A helper failing mid-block ends the block with its status before ``dev_parse_args.py`` writes any sentinel."""
    block = _failing_helper(helper, status) + _block(skill, "/bin/extract-keep-flag.py")

    result = _run(block, tmp_path, arguments="tidy the module", skill=skill)

    assert result.returncode == status, (result.stdout, result.stderr)
    assert not _team_mode_written(tmp_path)


@pytest.mark.parametrize("skill", ["feature", "fix", "refactor"])
@_requires_bash
def test_run_directory_block_completes_when_it_can_be_created(skill: str, tmp_path: Path) -> None:
    """Control: the block holding ``dev_run_dir.py --persist`` reaches ``dev_parse_args.py`` with the real helper."""
    result = _run(_block(skill, 'dev_run_dir.py" --persist'), tmp_path, arguments="tidy the module", skill=skill)

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _team_mode_written(tmp_path)


@pytest.mark.parametrize("skill", ["feature", "fix", "refactor"])
@_requires_bash
def test_run_directory_failure_stops_block(skill: str, tmp_path: Path) -> None:
    """A ``.developments`` that is a regular file fails the real helper; the block ends before flag parsing.

    Continuing would leave an earlier session's ``dev-<skill>-dev-dir`` sentinel as this run's checkpoint destination.
    """
    (tmp_path / ".developments").write_text("not a directory\n", encoding="utf-8")
    earlier = tmp_path / f"dev-{skill}-dev-dir-{_CSID}"
    earlier.write_text("/earlier/run\n", encoding="utf-8")

    result = _run(_block(skill, 'dev_run_dir.py" --persist'), tmp_path, arguments="tidy the module", skill=skill)

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "! BLOCKED — cannot create run directory" in result.stdout
    assert not _team_mode_written(tmp_path)


@pytest.mark.parametrize("sentinel", ["dev-fix-diag-file", "dev-fix-gate-p1", "dev-fix-test-path"])
@_requires_bash
def test_fix_setup_stops_when_a_sentinel_write_fails(sentinel: str, tmp_path: Path) -> None:
    """A sentinel the block cannot write stops it, so an earlier run's diagnosis or gate is never reused.

    A directory at the sentinel path is an entry the writer cannot replace, on every OS and for every user, root
    included.
    """
    (tmp_path / f"{sentinel}-{_CSID}").mkdir()

    result = _run(_block("fix", "/bin/extract-keep-flag.py"), tmp_path, arguments="tidy the module", skill="fix")

    assert result.returncode != 0, (result.stdout, result.stderr)
    assert not _team_mode_written(tmp_path)


@pytest.mark.parametrize("skill", ["debug", "feature", "fix", "refactor"])
@_requires_bash
def test_agent_resolution_stops_when_required_load_fails(skill: str, tmp_path: Path) -> None:
    """A failed ``agent-resolution.md`` load ends the block; the later ``runner-detection.md`` load never runs."""
    block = _failing_helper("dev_load_shared.py", 5, "agent-resolution.md") + _block(
        skill, 'dev_load_shared.py" agent-resolution.md'
    )

    result = _run(block, tmp_path)

    assert result.returncode == 5, (result.stdout, result.stderr)
    assert _calls(tmp_path) == ["agent-resolution.md"]


@_requires_bash
def test_debug_mode_selection_stops_when_mode_sentinel_unwritable(tmp_path: Path) -> None:
    """A mode sentinel that cannot be written fails the block instead of printing a slug for a half-set-up run.

    A directory at the sentinel path is an entry the writer cannot replace, on every OS and for every user, root
    included.
    """
    block = _block("debug", 'write_sentinel.py" "${TMPDIR:-/tmp}/dev-debug-mode-${CSID}" "$DEBUG_MODE"')
    (tmp_path / f"dev-debug-mode-{_CSID}").mkdir()

    result = _run(block, tmp_path, arguments="login fails intermittently", skill="debug")

    assert result.returncode != 0, (result.stdout, result.stderr)
    assert "SLUG=" not in result.stdout


@_requires_bash
def test_debug_mode_selection_replaces_planted_symlink(tmp_path: Path) -> None:
    """A symlink planted at the mode sentinel is replaced, so the file it points at keeps its content."""
    victim = tmp_path / "victim.txt"
    victim.write_text("precious\n", encoding="utf-8")
    sentinel = tmp_path / f"dev-debug-mode-{_CSID}"
    sentinel.symlink_to(victim)

    result = _run(
        _block("debug", 'write_sentinel.py" "${TMPDIR:-/tmp}/dev-debug-mode-${CSID}" "$DEBUG_MODE"'),
        tmp_path,
        arguments="login fails intermittently",
        skill="debug",
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (victim.read_text(encoding="utf-8"), sentinel.is_symlink(), sentinel.read_text(encoding="utf-8")) == (
        "precious\n",
        False,
        "symptom\n",
    )


@_requires_bash
def test_debug_mode_selection_replaces_hard_linked_sentinel(tmp_path: Path) -> None:
    """A hard link at the mode sentinel is replaced, so writing the mode never truncates the other name."""
    victim = tmp_path / "victim.txt"
    victim.write_text("precious\n", encoding="utf-8")
    sentinel = tmp_path / f"dev-debug-mode-{_CSID}"
    os.link(victim, sentinel)

    result = _run(
        _block("debug", 'write_sentinel.py" "${TMPDIR:-/tmp}/dev-debug-mode-${CSID}" "$DEBUG_MODE"'),
        tmp_path,
        arguments="login fails intermittently",
        skill="debug",
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert (victim.read_text(encoding="utf-8"), sentinel.read_text(encoding="utf-8")) == ("precious\n", "symptom\n")


@_requires_bash
def test_debug_mode_selection_prints_slug_when_every_write_succeeds(tmp_path: Path) -> None:
    """Control: with a writable sentinel directory the block records ``symptom`` mode and prints the slug."""
    result = _run(
        _block("debug", 'write_sentinel.py" "${TMPDIR:-/tmp}/dev-debug-mode-${CSID}" "$DEBUG_MODE"'),
        tmp_path,
        arguments="login fails intermittently",
        skill="debug",
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "SLUG=" in result.stdout
    assert (tmp_path / f"dev-debug-mode-{_CSID}").read_text(encoding="utf-8").strip() == "symptom"


@_requires_bash
def test_debug_missing_slug_recovery_names_block_writing_slug(tmp_path: Path) -> None:
    """The BLOCKED text for a missing slug sentinel points at a block that still exists and writes that sentinel."""
    result = _run(_block("debug", "dev-debug-slug sentinel missing"), tmp_path)

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "re-run the Mode selection block" in result.stdout
    assert "dev-debug-slug-${CSID}" in _block(
        "debug", 'write_sentinel.py" "${TMPDIR:-/tmp}/dev-debug-mode-${CSID}" "$DEBUG_MODE"'
    )
