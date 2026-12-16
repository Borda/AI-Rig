"""Exercise state transfers in the shipped Bash recipes with real sentinel writes."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _develop_shell_plugin import render_shell
from _develop_shell_redirects import fenced_shell_blocks, read_text
from _develop_symlinks import requires_symlinks

_PLUGIN = Path(__file__).resolve().parents[2]
_BASH = shutil.which("bash")
_requires_bash = pytest.mark.skipif(_BASH is None, reason="recipes require Bash")


def _lines(document: str, marker: str) -> list[str]:
    """Select a recipe by a line in its fenced body."""
    blocks = fenced_shell_blocks(read_text(_PLUGIN / "skills" / document))
    return list(next(block.lines for block in blocks if any(marker in line for line in block.lines)))


def _run(tmp_path: Path, lines: list[str], prefix: str = "") -> subprocess.CompletedProcess[bytes]:
    """Run a recipe with private state and closed standard input."""
    env = {
        **os.environ,
        "TEST_PYTHON": sys.executable,
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
        "PLUGIN_ROOT": _PLUGIN.as_posix(),
        "CLAUDE_CODE_SESSION_ID": "transfer",
        "TMPDIR": tmp_path.as_posix(),
        "DEV_DIR": tmp_path.as_posix(),
    }
    script = "\n".join(['python() { command "$TEST_PYTHON" "$@"; }', prefix, *lines])
    script = render_shell(script, _PLUGIN, "develop")
    return subprocess.run([_BASH, "-c", script], cwd=tmp_path, env=env, input=b"", capture_output=True, timeout=30)


@_requires_bash
@pytest.mark.parametrize("target", ["-foo.py", "-"])
def test_review_persists_literal_target(tmp_path: Path, target: str) -> None:
    """Option-like review paths survive the question response unchanged."""
    (tmp_path / target).touch()
    lines = _lines("review/SKILL.md", "Q2_PATH=")
    result = _run(tmp_path, [line.replace("<Q2 path>", target) for line in lines])
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "dev-review-clean-args-transfer").read_bytes() == f"{target}\n".encode()


@_requires_bash
@pytest.mark.parametrize("slug", ["-crash", "-h"])
def test_debug_replaces_stale_slug_with_literal_value(tmp_path: Path, slug: str) -> None:
    """A leading punctuation token can generate a slug that resembles a writer option."""
    symptom = f"!!! {slug[1:]}\n".encode()
    (tmp_path / "dev-debug-arguments-transfer.txt").write_bytes(symptom)
    (tmp_path / "dev-debug-clean-args-transfer").write_bytes(symptom)
    saved = tmp_path / "dev-debug-slug-transfer"
    saved.write_bytes(b"stale\n")
    result = _run(tmp_path, _lines("debug/SKILL.md", "SLUG=$(echo"))
    assert result.returncode == 0, result.stderr
    assert saved.read_bytes() == f"{slug}\n".encode()


@_requires_bash
def test_plan_extraction_preserves_dash_filename(tmp_path: Path) -> None:
    """A single dash denotes a real plan file even with empty stdin."""
    (tmp_path / "-").write_bytes(b"plan")
    result = _run(tmp_path, _lines("_shared/preflight-helpers.md", "parse-skill-flags.py"), "ARGUMENT_BLOB=--plan=-")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "dev-plan-file-transfer").read_bytes() == b"-\n"


@_requires_bash
@pytest.mark.parametrize("skill", ["feature", "fix", "refactor"])
def test_revised_option_like_plan_refreshes_digest(tmp_path: Path, skill: str) -> None:
    """The literal plan name must survive both preflight and the caller's revision check."""
    plan = tmp_path / "-h"
    plan.write_bytes(b"plan")
    result = _run(tmp_path, _lines("_shared/preflight-helpers.md", "parse-skill-flags.py"), "ARGUMENT_BLOB=--plan=-h")
    assert result.returncode == 0, result.stderr
    plan.write_bytes(b"revised")
    result = _run(tmp_path, _lines(f"{skill}/SKILL.md", "revised plan missing"))
    assert result.returncode == 0, result.stderr
    digest = hashlib.sha256(plan.read_bytes()).hexdigest()
    assert (tmp_path / "dev-plan-sha-transfer").read_bytes() == f"{digest}  -h\n".encode()


@_requires_bash
@requires_symlinks
def test_inline_plan_replaces_link_before_recording_hash(tmp_path: Path) -> None:
    """A generated plan crosses the same private state boundary as a supplied plan."""
    plan = tmp_path / "generated plan.md"
    plan.write_bytes(b"plan")
    saved = tmp_path / "dev-plan-file-transfer"
    saved.symlink_to(plan)
    lines = _lines("_shared/plan-inline.md", "plan_hash.py")
    result = _run(tmp_path, lines, 'PLAN_FILE="generated plan.md"')
    assert result.returncode == 0, result.stderr
    assert (plan.read_bytes(), saved.read_bytes(), saved.is_symlink()) == (b"plan", b"generated plan.md\n", False)
    digest = hashlib.sha256(plan.read_bytes()).hexdigest()
    assert (tmp_path / "dev-plan-sha-transfer").read_bytes() == f"{digest}  generated plan.md\n".encode()


@_requires_bash
def test_refactor_streams_large_baseline_selection(tmp_path: Path) -> None:
    """A selection beyond common command-line limits reaches the filter input intact."""
    selection = {"tests": [f"tests/{'module/' * 6}test_source_{index}.py" for index in range(3000)]}
    (tmp_path / "selection").write_bytes(json.dumps(selection).encode() + b"\n")
    lines = _lines("refactor/SKILL.md", "baseline-selection.json")
    start = next(i for i, line in enumerate(lines) if "baseline selection failed" in line)
    end = next(i for i, line in enumerate(lines) if "baseline-filter" in line)
    prefix = """
python() {
    case "$2" in
        */dev_test_targets.py) cat selection ;;
        *) [ "${#4}" -lt 32768 ] || return 7; command "$TEST_PYTHON" "$@" ;;
    esac
}
"""
    result = _run(tmp_path, lines[start:end], prefix)
    assert result.returncode == 0, result.stderr
    assert json.loads((tmp_path / "baseline-selection.json").read_bytes()) == selection


@_requires_bash
@pytest.mark.parametrize("marker", ["run_prefix()", "git apply --check"])
def test_interrupted_ledger_write_keeps_outstanding_edits(tmp_path: Path, marker: str) -> None:
    """Interrupt the writer after unlinking its destination during trial restoration or manual recovery."""
    ledger = tmp_path / "removed"
    ledger.write_bytes(b"4\n3\n")
    staged = tmp_path / "removed.next"
    staged.write_bytes(b"stale")
    (tmp_path / "dev-batch-patch-batch-3-transfer.diff").touch()
    lines = _lines("_shared/batch-bisect.md", marker)
    start = next(i for i, line in enumerate(lines) if 'while [ -s "$_REVERTED"' in line)
    end = lines.index(lines[start].split("while")[0] + "done", start)
    prefix = """
_REVERTED=removed
CSID=transfer
BATCH_ID=batch
git() { return 0; }
python() { command "$TEST_PYTHON" -c 'import os, sys; os.unlink(sys.argv[1])' "$3"; return 1; }
restore_edits() {
"""
    result = _run(tmp_path, [*lines[start : end + 1], "}", "restore_edits"], prefix)
    assert result.returncode != 0
    assert not staged.exists()
    assert ledger.read_bytes() == b"4\n3\n"


@pytest.fixture
def physical_state(tmp_path: Path) -> Path:
    """Provide a state directory reachable through a link followed by a parent segment."""
    state = tmp_path / "physical" / "state"
    state.mkdir(parents=True)
    child = state.parent / "child"
    child.mkdir()
    (tmp_path / "link").symlink_to(child, target_is_directory=True)
    return state


@_requires_bash
@requires_symlinks
@pytest.mark.integration
def test_setup_stages_backup_stamp_in_physical_temp_directory(tmp_path: Path, physical_state: Path) -> None:
    """Keep the saved timestamp and the backup in sync despite a missing lexical staging directory."""
    (tmp_path / ".claude").mkdir()
    prefix = 'export HOME="$PWD" TMPDIR="$PWD/link/../state"'
    result = _run(tmp_path, _lines("setup/SKILL.md", "SETUP_BAK_TS=$(date"), prefix)
    assert result.returncode == 0, result.stderr
    stamp = (physical_state / "develop-setup-bak-ts-transfer").read_text(encoding="utf-8").strip()
    assert stamp
    assert (tmp_path / ".claude" / f"settings.json.bak-develop-{stamp}").read_bytes() == b"{}\n"


@_requires_bash
@requires_symlinks
@pytest.mark.integration
def test_runner_stages_commands_in_physical_temp_directory(tmp_path: Path, physical_state: Path) -> None:
    """Runner blocks must agree on the physical directory across separate shells."""
    (tmp_path / "tox.ini").touch()
    prefix = 'export TMPDIR="$PWD/link/../state"'
    detect = _run(tmp_path, _lines("_shared/runner-detection.md", 'TEST_CMD="tox -q"'), prefix)
    assert detect.returncode == 0, detect.stderr
    unwrap = _run(tmp_path, _lines("_shared/runner-detection.md", 'PYTEST_CMD="python -m pytest"'), prefix)
    assert unwrap.returncode == 0, unwrap.stderr
    assert (physical_state / "dev-test-cmd-transfer").read_bytes() == b"tox -q\n"
    assert (physical_state / "dev-pytest-cmd-transfer").read_bytes() == b"python -m pytest\n"


@_requires_bash
@requires_symlinks
@pytest.mark.integration
def test_diagnosis_clears_stale_command_in_physical_temp_directory(tmp_path: Path, physical_state: Path) -> None:
    """Relative temp paths must use the working directory even when CDPATH offers another match."""
    stale = physical_state / "dev-fix-reused-pytest-cmd-transfer"
    stale.write_bytes(b"stale\n")
    (tmp_path / "other" / "link").mkdir(parents=True)
    (tmp_path / "other" / "state").mkdir()
    prefix = 'export TMPDIR="link/../state" CDPATH="$PWD/other"'
    result = _run(tmp_path, _lines("fix/SKILL.md", 'REUSED_PYTEST_CMD=""'), prefix)
    assert result.returncode == 0, result.stderr
    assert stale.read_bytes() == b"\n"


def test_writer_inventory_explains_platform_access_controls() -> None:
    """Maintainers need to know which permissions protect a shell sentinel."""
    lines = read_text(_PLUGIN / "DEVELOPMENT.md").splitlines()
    row = next(line for line in lines if line.startswith("| `write_sentinel.py`"))
    assert "0600 on POSIX" in row
    assert "Windows" in row
    assert "inherits the directory ACL" in row
    assert "no private ACL" in row


def test_inventory_distinguishes_atomic_run_sentinels_from_shell_writer() -> None:
    """Direct maintainers to the separate atomic path used by run directory persistence."""
    lines = read_text(_PLUGIN / "DEVELOPMENT.md").splitlines()
    row = next(line for line in lines if line.startswith("| `write_sentinel.py`"))
    assert "dev_run_dir.write_sentinel" in row
    assert "write_atomic" in row
