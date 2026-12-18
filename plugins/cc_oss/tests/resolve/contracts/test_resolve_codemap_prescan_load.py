"""The codemap pre-scan sections load only for a codemap run, and the prelude and Phase 1 still point at them.

``codemap-prescan.md`` holds Phase 1's Structural prep and the prelude's pre-loop blast-radius scan. A run without
codemap must never load it (that is the saving), a run with codemap must always load it (the scan needs it even under
``--no-challenge``), and Structural prep must stay a Phase 1 only step fired in the challenge spawn turn.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _fence_harness import HEAD, FenceHarness, bash_fences, fence_containing, init_record, needs_shell_tools

_RESOLVE = Path(__file__).resolve().parents[3] / "skills/resolve"
_MODES = _RESOLVE / "modes"
_PRESCAN = _MODES / "codemap-prescan.md"
_CLOSEOUT = _MODES / "dispatch-closeout.md"
_RENDER_STUB = "import sys\nprint('rendered ' + sys.argv[1].rsplit('/', 1)[-1])\n"


def _load_fence() -> str:
    """Return the Step 8 fence that renders the prelude and the phase 1 file."""
    return fence_containing(_CLOSEOUT, 'modes/dispatch-prelude.md"')


def _run_load(tmp_path: Path, *, codemap: str | None, no_challenge: str) -> tuple[int, list[str]]:
    """Run the load fence with the given sentinels; return its exit code and the file names it rendered."""
    harness = FenceHarness(tmp_path)
    harness.stub("render_plugin_root.py", _RENDER_STUB)
    harness.sentinel("resolve-oss-resolve", "/stub/skills/resolve")
    harness.sentinel("resolve-no-challenge", no_challenge)
    if codemap is not None:
        harness.sentinel("resolve-codemap-enabled", codemap)
    done = harness.run(_load_fence(), cwd=tmp_path)
    rendered = [line.removeprefix("rendered ") for line in done.stdout.splitlines() if line.startswith("rendered ")]
    return done.returncode, rendered


@needs_shell_tools
@pytest.mark.parametrize(
    ("codemap", "no_challenge", "expected"),
    [
        pytest.param(
            "true", "false", ["dispatch-prelude.md", "dispatch-phase1.md", "codemap-prescan.md"], id="codemap"
        ),
        pytest.param("true", "true", ["dispatch-prelude.md", "codemap-prescan.md"], id="codemap-no-challenge"),
        pytest.param("false", "false", ["dispatch-prelude.md", "dispatch-phase1.md"], id="no-codemap"),
        pytest.param("false", "true", ["dispatch-prelude.md"], id="no-codemap-no-challenge"),
        pytest.param(None, "false", ["dispatch-prelude.md", "dispatch-phase1.md"], id="codemap-sentinel-missing"),
    ],
)
def test_load_renders_prescan_only_for_a_codemap_run(
    tmp_path: Path, codemap: str | None, no_challenge: str, expected: list[str]
) -> None:
    """The prescan file follows ``CODEMAP_ENABLED`` alone, and a disabled run still exits 0 so it reads as loaded."""
    code, rendered = _run_load(tmp_path, codemap=codemap, no_challenge=no_challenge)
    assert (code, rendered) == (0, expected)


@needs_shell_tools
@pytest.mark.parametrize(
    ("missing", "no_challenge"),
    [
        pytest.param("dispatch-prelude.md", "true", id="prelude"),
        pytest.param("dispatch-phase1.md", "false", id="phase1"),
        pytest.param("codemap-prescan.md", "false", id="prescan"),
    ],
)
def test_failed_required_load_fails_block(tmp_path: Path, missing: str, no_challenge: str) -> None:
    """A required file that does not render ends the block non-zero, whatever the later loads do."""
    harness = FenceHarness(tmp_path)
    failing = (
        f"import sys\nname = sys.argv[1].rsplit('/', 1)[-1]\nprint('rendered ' + name)\nsys.exit(name == {missing!r})\n"
    )
    harness.stub("render_plugin_root.py", failing)
    harness.sentinel("resolve-oss-resolve", "/stub/skills/resolve")
    harness.sentinel("resolve-no-challenge", no_challenge)
    harness.sentinel("resolve-codemap-enabled", "true")

    done = harness.run(_load_fence(), cwd=tmp_path)

    assert done.returncode == 1, done.stdout


@needs_shell_tools
@pytest.mark.parametrize(
    ("enabled", "render_status", "expected_status", "expected_load"),
    [
        pytest.param("true", 0, 0, True, id="reload-before-spawn"),
        pytest.param("false", 1, 0, False, id="disabled"),
        pytest.param("true", 1, 1, True, id="failed-reload-stops-spawn"),
    ],
)
def test_phase_one_resume_restores_structural_prep(
    tmp_path: Path, enabled: str, render_status: int, expected_status: int, expected_load: bool
) -> None:
    """Run 2 can resume directly in Phase 1 without repeating the initial closeout load."""
    harness = FenceHarness(tmp_path)
    run = tmp_path / "run"
    init_record(run, "resolve")
    (run / "pr-head-pin.txt").write_text(HEAD + "\n", encoding="utf-8", newline="\n")
    harness.sentinel("resolve-impl-dir", run)
    harness.sentinel("resolve-codemap-enabled", enabled)
    harness.stub("render_plugin_root.py", _RENDER_STUB + f"sys.exit({render_status})\n")
    fence = fence_containing(_MODES / "dispatch-phase1.md", 'run_record.py" resume')

    checked = harness.run(fence, cwd=tmp_path)
    assert checked.returncode == 0, checked.stderr
    assert "rendered codemap-prescan.md" not in checked.stdout.splitlines()

    reload_mode = fence_containing(_MODES / "dispatch-phase1.md", 'modes/codemap-prescan.md"')
    done = harness.run(reload_mode, cwd=tmp_path)
    assert done.returncode == expected_status, (done.stdout, done.stderr)
    assert ("rendered codemap-prescan.md" in done.stdout.splitlines()) is expected_load


def test_load_is_declared_in_the_closeout_header() -> None:
    """The closeout file names the prescan file in its ``loads`` marker, so it is never an orphan mode file."""
    lines = _CLOSEOUT.read_text(encoding="utf-8").splitlines()
    marker = next(line for line in lines if line.startswith("> loads:"))
    assert "codemap-prescan.md" in marker


def test_prescan_sections_keep_their_own_codemap_guard() -> None:
    """Each moved fence still exits or skips unless ``CODEMAP_ENABLED`` is ``true``, so a stray load changes nothing."""
    fences = bash_fences(_PRESCAN)
    assert len(fences) == 2
    structural, preloop = fences
    assert '[ "$CODEMAP_ENABLED" = "true" ] || exit 0' in structural
    assert 'if [ "$CODEMAP_ENABLED" = "true" ] && command -v codemap-py' in preloop


def test_structural_prep_stays_a_phase_one_step() -> None:
    """The section says it is skipped under ``--no-challenge``, and Phase 1 keeps the same-turn instruction."""
    prescan = _PRESCAN.read_text(encoding="utf-8").splitlines()
    heading = next(line for line in prescan if line.startswith("## Structural prep"))
    assert "skipped when `--no-challenge`" in heading
    phase1 = (_MODES / "dispatch-phase1.md").read_text(encoding="utf-8").splitlines()
    pointer = next(line for line in phase1 if line.startswith("**Structural prep"))
    assert "same turn" in pointer
    assert "`codemap-prescan.md` §Structural prep" in pointer
    assert not any("codemap-py query" in line for line in phase1)


def test_prelude_keeps_the_caller_context_instruction() -> None:
    """The prelude still tells the orchestrator to take each item's ``ITEM_CALLERS`` from the printed scan line."""
    prelude = (_MODES / "dispatch-prelude.md").read_text(encoding="utf-8").splitlines()
    assert any("ITEM_CALLERS" in line and "← callers:" in line for line in prelude)


def test_centrality_artifacts_are_still_named_in_resolve_text() -> None:
    """Both centrality artifacts stay named beside their producing call, which the observability baseline pins."""
    prescan = _PRESCAN.read_text(encoding="utf-8")
    assert "$IMPL_DIR/codemap-maps.json" in prescan
    assert "$IMPL_DIR/codemap-maps.stamp" in prescan
