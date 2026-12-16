"""Pin the partial skill-file loads sweep runs instead of ``cat``-ing whole owner files.

Sweep inlines plan steps P-P1..P-P3, the judge steps J1-J6 and the run steps R0-R7 by running ``render_plugin_root.py``
with a line selector over each owner's SKILL.md. The selectors are anchored on headings, not line numbers, so they
survive edits above the anchor. These tests run the exact command text found in sweep/SKILL.md through the real helper
against the real owner files and check three properties: every step sweep names is still loaded, nothing sweep executes
sits in the dropped part, and a renamed anchor fails the load with empty stdout, which sweep's stop line treats as a
failed load. The helper is the contract, so it is run as a subprocess and never mocked.
"""

from __future__ import annotations

import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from render_plugin_root import render_document

_SKILLS = Path(__file__).resolve().parents[2] / "skills"
_HELPER = Path(__file__).resolve().parents[2] / "bin" / "render_plugin_root.py"
_SWEEP = _SKILLS / "sweep" / "SKILL.md"
_STEP_HEADING = re.compile(r"^#{2,3} Step (\S+?):")
_CONSTANT_KEY = re.compile(r"^([A-Z][A-Z_]+):")
_STEP_REFERENCE = re.compile(r"\b(?:J[1-6][ab]?|R[0-7])\b")
_SENTINEL_WRITE = re.compile(r'>\s*"\$\{TMPDIR')
_JUDGE_HEAD_MARKERS = ("name: judge", "<objective>", "## Agent Resolution")
_LOAD_COMMAND_PREFIX = 4  # python -I <helper> <owner file>, then the selector arguments


def _owner(skill: str) -> Path:
    """Return the owner SKILL.md path of ``skill``."""
    return _SKILLS / skill / "SKILL.md"


def _selector(skill: str) -> list[str]:
    """Return the selector arguments of sweep's load command for ``skill``, parsed from the shipped command line."""
    owner_ref = f'"$PLUGIN_ROOT/skills/{skill}/SKILL.md"'
    lines = _SWEEP.read_text(encoding="utf-8").splitlines()
    commands = [line for line in lines if "render_plugin_root.py" in line and owner_ref in line]
    assert len(commands) == 1, f"sweep must hold exactly one helper load of {skill}/SKILL.md, found {len(commands)}"
    arguments = shlex.split(commands[0].split(" || exit", 1)[0])
    assert arguments[:2] == ["python", "-I"]
    assert arguments[3] == f"$PLUGIN_ROOT/skills/{skill}/SKILL.md"
    selector = arguments[_LOAD_COMMAND_PREFIX:]
    assert selector[0] in {"--between", "--from", "--after"}
    return selector


def _run_load(skill: str, workdir: Path, source: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run sweep's load command for ``skill`` through the real helper, on its owner file or on ``source`` when given.

    The document is rendered first and written token-free into ``workdir``, so the helper slices it without needing an
    installed plugin to own it; the selector arguments are the ones sweep ships.
    """
    target = source or _owner(skill)
    rendered = workdir / f"{skill}-rendered.md"
    document = render_document(target.read_text(encoding="utf-8"), _SKILLS.parent)
    rendered.write_text(document, encoding="utf-8", newline="")
    return subprocess.run(
        [sys.executable, "-I", str(_HELPER), str(rendered), *_selector(skill)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def _load(skill: str, workdir: Path) -> str:
    """Return what sweep's load of ``skill`` prints, requiring the load to succeed."""
    done = _run_load(skill, workdir)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _step_labels(text: str) -> set[str]:
    """Return the ``<label>`` of every ``Step <label>:`` heading in ``text``."""
    return {match[1] for line in text.splitlines() if (match := _STEP_HEADING.match(line))}


def _constant_keys(text: str) -> set[str]:
    """Return the keys of the yaml block inside the ``<constants>`` element of ``text``."""
    constants = text.split("<constants>", 1)[1].split("</constants>", 1)[0]
    return {match[1] for line in constants.splitlines() if (match := _CONSTANT_KEY.match(line))}


class TestLoadedRange:
    """Sweep's helper loads keep exactly the steps sweep runs from each owner skill."""

    def test_plan_keeps_p1_to_p3_only(self, tmp_path: Path) -> None:
        """The plan load runs P-P1 through P-P3 (including P-P2b) and drops P-P0 and P-P4.

        Sweep needs the plan steps that write the program, not the preamble or the closing handoff, so the load is cut
        at the P-P1 and P-P4 headings.
        """
        assert _step_labels(_load("plan", tmp_path)) == {"P-P1", "P-P2", "P-P2b", "P-P3"}

    def test_judge_keeps_every_step_and_notes(self, tmp_path: Path) -> None:
        """The judge load keeps J1-J6 and the notes, and drops only the head of the file.

        Sweep runs the whole judge procedure, so everything from the judge-mode heading to the end of the file must
        survive; the dropped head holds only front matter, objective and agent resolution.
        """
        loaded = _load("judge", tmp_path)
        assert _step_labels(loaded) == {"J1", "J2", "J3", "J4", "J5a", "J5b", "J6"}
        assert "<notes>" in loaded
        assert "Verdict deterministic" in loaded
        assert not any(marker in loaded for marker in _JUDGE_HEAD_MARKERS)
        assert render_document(_owner("judge").read_text(encoding="utf-8"), _SKILLS.parent).endswith(loaded)

    def test_run_keeps_constants_agent_resolution_steps_notes(self, tmp_path: Path) -> None:
        """The run load keeps constants, Agent Resolution (its sentinel feeds every mode load), R0-R7, modes, notes.

        Dropping Agent Resolution would leave the run-skill-dir sentinel unset for the mode loads that follow, so only
        the objective block may fall away.
        """
        loaded = _load("run", tmp_path)
        assert _step_labels(loaded) == {f"R{n}" for n in range(8)}
        required = ("<constants>", "</constants>", "## Agent Resolution", "research-run-skill-dir")
        assert all(token in loaded for token in required)
        assert all(token in loaded for token in ("## Resume Mode", "## Mode: colab", "<notes>"))
        assert "<objective>" not in loaded
        assert render_document(_owner("run").read_text(encoding="utf-8"), _SKILLS.parent).endswith(loaded)

    def test_run_constants_defined_in_loaded_text(self, tmp_path: Path) -> None:
        """Each constant the run steps name resolves to a key of the ``<constants>`` block the load keeps.

        A constant referenced by an R-step but defined only in the dropped part would be undefined when sweep runs.
        """
        loaded = _load("run", tmp_path)
        owner_keys = _constant_keys(_owner("run").read_text(encoding="utf-8"))
        loaded_keys = _constant_keys(loaded)
        referenced = set(re.findall(r"\b[A-Z]{3,}(?:_[A-Z]+)+\b", loaded.split("</constants>", 1)[1])) & owner_keys
        assert loaded_keys == owner_keys
        assert referenced <= loaded_keys

    @pytest.mark.parametrize("skill", ["judge", "run"])
    def test_dropped_head_leaves_no_unset_state(self, skill: str, tmp_path: Path) -> None:
        """Nothing in the dropped head of judge/run writes state the kept steps read, unless sweep writes it itself.

        The head is skipped, so a sentinel it wrote or a ``--persist`` key it set would be missing at runtime unless
        sweep sets the same keys.
        """
        owner_text = render_document(_owner(skill).read_text(encoding="utf-8"), _SKILLS.parent)
        dropped = owner_text[: len(owner_text) - len(_load(skill, tmp_path))]
        persisted_by_head = set(re.findall(r"--persist (\S+)", dropped))
        persisted_by_sweep = set(re.findall(r"--persist (\S+)", _SWEEP.read_text(encoding="utf-8")))
        assert not _SENTINEL_WRITE.search(dropped)
        assert persisted_by_head <= persisted_by_sweep

    def test_every_named_step_is_loaded(self, tmp_path: Path) -> None:
        """Each J/R step label mentioned in sweep resolves to a heading in the matching loaded range.

        A step label that sweep cites but whose heading fell outside both loads would send the model to a step it never
        received.
        """
        mentioned = set(_STEP_REFERENCE.findall(_SWEEP.read_text(encoding="utf-8")))
        loaded = _step_labels(_load("judge", tmp_path)) | _step_labels(_load("run", tmp_path))
        assert mentioned
        assert mentioned <= loaded


class TestAnchorDrift:
    """A drifted anchor must fail the load with empty stdout, not shorten or over-extend it silently."""

    @pytest.mark.parametrize(
        ("skill", "anchor", "renamed"),
        [
            pytest.param("plan", "### Step P-P1:", "### Step P-P1 (renamed):", id="plan-start"),
            pytest.param("plan", "### Step P-P4:", "### Step P-P4 (renamed):", id="plan-end"),
            pytest.param("judge", "## Judge Mode", "## Judge Section", id="judge"),
            pytest.param("run", "</objective>", "</objective >", id="run"),
        ],
    )
    def test_renamed_anchor_fails_load(self, skill: str, anchor: str, renamed: str, tmp_path: Path) -> None:
        """A renamed anchor exits non-zero with empty stdout, which sweep's stop line treats as a failed load.

        Each owner is copied to a temporary file with its anchor edited, so the real owner file is never touched. A
        renamed end heading used to run the load to the end of the file; a partial or over-long load would run with the
        wrong steps, so the helper refuses it.
        """
        text = _owner(skill).read_text(encoding="utf-8")
        drifted = tmp_path / "SKILL.md"
        drifted.write_text(text.replace(anchor, renamed), encoding="utf-8")
        assert anchor in text
        done = _run_load(skill, tmp_path, drifted)
        assert done.returncode == 1
        assert done.stdout == ""
        assert "anchor not found" in done.stderr


class TestSweepInstructions:
    """Sweep's own prose carries the instructions the partial loads depend on."""

    def test_agent_resolution_runs_first(self) -> None:
        """Sweep tells the model to execute run's Agent Resolution block, whose sentinel the mode loads need.

        The run load keeps Agent Resolution but a model only runs it when sweep says so, before any mode load reads the
        ``research-run-skill-dir`` sentinel.
        """
        text = _SWEEP.read_text(encoding="utf-8")
        assert "Execute run's Agent Resolution block first" in text
        assert "research-run-skill-dir" in text

    @pytest.mark.parametrize(
        ("skill", "flag"),
        [
            pytest.param("plan", "--between", id="plan"),
            pytest.param("judge", "--from", id="judge"),
            pytest.param("run", "--after", id="run"),
        ],
    )
    def test_load_uses_helper_selector(self, skill: str, flag: str) -> None:
        """Each partial load cuts with the helper's own selector, so no load depends on ``sed``.

        Native Windows has no ``sed``; a pipe into it would leave the sweep load unusable there.
        """
        assert _selector(skill)[0] == flag
        assert not re.search(r"\|\s*sed\b", _SWEEP.read_text(encoding="utf-8"))

    @pytest.mark.parametrize("skill", ["plan", "judge", "run"])
    def test_stop_line_for_failed_load(self, skill: str) -> None:
        """Every partial load keeps a stop message for an empty or failed load.

        Without it a load that prints nothing, such as one hit by a renamed anchor, would be treated as success.
        """
        assert f"! sweep: cannot load {skill}/SKILL.md" in _SWEEP.read_text(encoding="utf-8")
