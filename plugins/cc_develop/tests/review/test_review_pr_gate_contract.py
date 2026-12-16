"""Pin develop:review's PR#/filename gate and the severity checklist develop now ships itself.

The gate used to test the raw argument text in shell (``TOKEN="$ARGUMENTS"`` plus ``[[ =~ ]]``) before flag parsing: a
quote or newline in the text broke the block, ``42 --full`` missed PR mode, and oss availability came from a cache glob
that also matched orphaned versions. It now reads the ``dev-review-pr-number`` sentinel ``dev_parse_args.py`` classifies
(``tests/parsing/test_dev_parse_args.py::TestReviewPrNumberSentinel``) and checks oss through the install record.
It ends the Flag parsing block, so these tests run that whole block against a saved invocation file.
The severity checklist used to be read out of the oss plugin; develop now ships its own copy under ``templates/``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from _develop_shell_redirects import fenced_shell_blocks

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "skills/review/SKILL.md"
_CHECKLIST = _PLUGIN / "skills/review/templates/review-checklist.md"
_BASH = shutil.which("bash")
_CSID = "pr-gate-test"
_skip_no_bash = pytest.mark.skipif(_BASH is None, reason="bash unavailable")


def _skill_text() -> str:
    """Return the review skill text."""
    return _SKILL.read_text(encoding="utf-8")


def _blocks_text() -> list[str]:
    """Return every fenced shell block of the skill as one text each."""
    return ["\n".join(block.lines) for block in fenced_shell_blocks(_skill_text())]


def _gate_block() -> str:
    """Return the Flag parsing bash block, which ends with the gate that reads the classified PR-number sentinel."""
    return next(block for block in _blocks_text() if "dev-review-pr-number-" in block and "OSS_AVAILABLE=" in block)


def _write_registry(home: Path, plugins: dict[str, list[dict[str, str]]]) -> None:
    """Write a Claude Code plugin registry under a temp home."""
    registry = home / ".claude" / "plugins" / "installed_plugins.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(json.dumps({"plugins": plugins}), encoding="utf-8")


def _write_review_skill(install: Path) -> None:
    """Create a minimal ``skills/review/SKILL.md`` under an oss install directory."""
    skill = install / "skills" / "review" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: review\n---\n", encoding="utf-8")


def _oss_entry(install: Path) -> dict[str, list[dict[str, str]]]:
    """Return a registry mapping that records oss as installed at ``install``."""
    return {"oss@borda-ai-rig": [{"installedAt": "2026-10-01T00:00:00Z", "installPath": install.as_posix()}]}


def _run_gate(tmp_path: Path, arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the Flag parsing block on a saved invocation file, with a temp sentinel dir and the temp home's registry."""
    (tmp_path / f"dev-review-arguments-{_CSID}.txt").write_text(arguments, encoding="utf-8", newline="\n")
    home = tmp_path / "home"
    env = {
        **os.environ,
        "HOME": home.as_posix(),
        "USERPROFILE": str(home),
        "TMPDIR": tmp_path.as_posix(),
        "CLAUDE_CODE_SESSION_ID": _CSID,
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
        "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", ""),
    }
    return subprocess.run([_BASH, "-c", _gate_block()], capture_output=True, encoding="utf-8", env=env, check=False)


def _gate_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    """Return the output lines the gate printed, after the flag summary line the parsing half ends with."""
    lines = result.stdout.splitlines()
    summary = next(index for index, line in enumerate(lines) if line.startswith("REVIEW_ARGS="))
    return lines[summary + 1 :]


def _plant_orphaned_cache(tmp_path: Path) -> None:
    """Leave only an old version dir in the cache and an empty install record."""
    orphan = tmp_path / "home" / ".claude" / "plugins" / "cache" / "borda-ai-rig" / "oss" / "0.1.0"
    _write_review_skill(orphan)
    _write_registry(tmp_path / "home", {})


def _plant_install_without_review_skill(tmp_path: Path) -> None:
    """Record an oss install whose directory exists but ships no review skill."""
    install = tmp_path / "cache" / "oss" / "1.0.0"
    install.mkdir(parents=True)
    _write_registry(tmp_path / "home", _oss_entry(install))


@_skip_no_bash
class TestPrGateExecution:
    """The gate block, run in bash against a temp sentinel dir and a temp registry, reads only the install record."""

    @pytest.mark.parametrize("arguments", [pytest.param("", id="diff"), pytest.param("src/x.py", id="path")])
    def test_local_target_skips_the_oss_question(self, tmp_path: Path, arguments: str) -> None:
        """An empty sentinel (path, directory or diff review) prints ``skip`` and never probes oss.

        This is the common path; it must not print the PR-detected line or touch the registry.
        """
        _write_registry(tmp_path / "home", {})
        result = _run_gate(tmp_path, arguments)
        assert (result.returncode, _gate_lines(result)) == (0, ["OSS_AVAILABLE=skip PR_NUMBER="])

    @pytest.mark.parametrize("arguments", [pytest.param("42", id="bare"), pytest.param("42 --full", id="beside-flag")])
    def test_installed_oss_offers_the_pr_review(self, tmp_path: Path, arguments: str) -> None:
        """A PR number with oss recorded as installed, review skill on disk, offers ``/oss:review``.

        The number counts with a develop flag beside it, because the parser classifies the flag-stripped target.
        """
        install = tmp_path / "cache" / "oss" / "1.0.0"
        _write_review_skill(install)
        _write_registry(tmp_path / "home", _oss_entry(install))
        result = _run_gate(tmp_path, arguments)
        assert _gate_lines(result) == [
            "PR number detected — checking oss plugin availability",
            "OSS_AVAILABLE=true PR_NUMBER=42",
        ]

    @pytest.mark.parametrize(
        "plant",
        [
            pytest.param(_plant_orphaned_cache, id="orphaned-cache-without-install-record"),
            pytest.param(_plant_install_without_review_skill, id="install-record-without-review-skill"),
        ],
    )
    def test_oss_without_a_usable_install_reports_unavailable(
        self, tmp_path: Path, plant: Callable[[Path], None]
    ) -> None:
        """Only an install record that points at a review skill counts; a leftover cache version dir does not.

        The retired cache glob matched any version dir, including orphaned ones Claude Code no longer dispatches to, and
        a recorded path lacking ``skills/review/SKILL.md`` cannot serve ``/oss:review``.
        """
        plant(tmp_path)
        result = _run_gate(tmp_path, "42")
        assert _gate_lines(result)[-1] == "OSS_AVAILABLE=false PR_NUMBER=42"


class TestPrGateText:
    """Static properties of the gate block and where it sits in the skill."""

    def test_block_never_reads_raw_arguments_or_the_cache(self) -> None:
        """No argument text, shell regex test or cache glob reaches the gate, so a quote cannot break it."""
        block = _gate_block()
        assert ("$ARGUMENTS" in block, "[[" in block, "plugins/cache" in block) == (False, False, False)

    def test_reads_sentinel_after_parser_writes_it_and_before_worktree_isolation(self) -> None:
        """The sentinel exists only after the parser ran in the same block, and the gate must precede Step 1."""
        text = _skill_text()
        block = _gate_block()
        assert block.index("dev_parse_args.py") < block.index("dev-review-pr-number-") < block.index("OSS_AVAILABLE=")
        assert text.index("## Flag parsing") < text.index(block) < text.index("## Worktree isolation")


class TestPrGateAnswers:
    """The question answers route through the parsed values, not the raw arguments."""

    def test_oss_review_receives_the_bare_number(self) -> None:
        """``/oss:review`` gets the classified number, never the develop flags passed beside it."""
        assert 'Skill(skill="oss:review", args="<PR_NUMBER>")' in _skill_text()

    @_skip_no_bash
    @pytest.mark.integration
    @pytest.mark.parametrize("answer", ["--help", "-local", "-", "local files"])
    def test_local_path_replaces_pr_number(self, tmp_path: Path, answer: str) -> None:
        """A literal local path replaces the prior PR number even when it resembles a CLI option."""
        target = tmp_path / f"dev-review-clean-args-{_CSID}"
        target.write_bytes(b"42\n")
        (tmp_path / answer).mkdir()
        block = next(joined for joined in _blocks_text() if "Q2_PATH=" in joined)
        done = subprocess.run(
            [_BASH, "-c", block.replace("<Q2 path>", answer)],
            cwd=tmp_path,
            env={
                **os.environ,
                "TMPDIR": tmp_path.as_posix(),
                "CLAUDE_CODE_SESSION_ID": _CSID,
                "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
                "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", ""),
            },
            capture_output=True,
            timeout=30,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        assert target.read_bytes() == (answer + "\n").encode("utf-8")
        assert "dev-review-q2-path" not in _skill_text()

    def test_local_path_answer_replaces_clean_args(self) -> None:
        """The Q2 path lands in the sentinel Step 1 re-reads; the gate runs after Flag parsing, so no read-back."""
        text = _skill_text()
        command = (
            'python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-review-clean-args-${CSID}" '
            '- <<< "$Q2_PATH" || exit $?'
        )
        assert any(command in block.lines for block in fenced_shell_blocks(text))
        assert "dev-review-q2-path" not in text

    def test_missing_clean_args_never_falls_back_to_raw_arguments(self) -> None:
        """A missing sentinel reviews the diff instead of pasting the raw argument text into a shell variable."""
        assert 'REVIEW_ARGS="$ARGUMENTS"' not in _skill_text()


class TestVendoredChecklist:
    """Develop:review applies its own severity checklist; it never reads one out of the oss plugin."""

    def test_checklist_resolves_inside_develop(self) -> None:
        """The handoff block points ``REVIEW_CHECKLIST`` at develop's template, and no oss checklist path remains."""
        text = _skill_text()
        assert 'REVIEW_CHECKLIST="$_DIMENSION_BRIEFS/review-checklist.md"' in text
        assert ("/skills/review/checklist.md" in text, _CHECKLIST.is_file()) == (False, True)

    @pytest.mark.parametrize(
        "marker",
        [
            pytest.param("## CRITICAL Patterns (must block merge)", id="critical-anchors"),
            pytest.param("## HIGH Patterns", id="high-anchors"),
            pytest.param("## Consolidation Rules", id="consolidation-rules"),
            pytest.param("## Suppressions (DO NOT flag these)", id="suppressions"),
        ],
    )
    def test_checklist_keeps_the_sections_reviewers_apply(self, marker: str) -> None:
        """Agent 1 reads the severity anchors and suppressions; the consolidator applies the consolidation rules."""
        assert marker in _CHECKLIST.read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        "absent",
        [
            pytest.param("PR linked to issue", id="no-issue-linkage-pattern"),
            pytest.param("PR description diverges", id="no-pr-description-pattern"),
            pytest.param("review-section-taxonomy.md", id="no-oss-only-file-reference"),
        ],
    )
    def test_checklist_drops_what_a_local_review_cannot_honour(self, absent: str) -> None:
        """A local diff has no linked issue or PR description, and develop ships no section-taxonomy file."""
        assert absent not in _CHECKLIST.read_text(encoding="utf-8")
