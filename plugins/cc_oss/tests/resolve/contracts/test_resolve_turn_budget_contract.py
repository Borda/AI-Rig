"""Run the two one-call checks of the resolve skill: the agent deadline report and the repository state snapshot.

They replace ad-hoc git and polling calls, each of which costs a full-context turn. The Step 6 block is parsed only.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _oss_shell_plugin import render_shell
from _resolve_source import read_resolve_source
from _text_io import bash_block_after, bash_path

_RESOLVE = Path(__file__).resolve().parents[3] / "skills/resolve"
_PLUGIN = _RESOLVE.parents[1]
_BASH = shutil.which("bash")
_skip_no_bash = pytest.mark.skipif(_BASH is None, reason="resolve blocks are Bash")


def _raw(relative: str) -> str:
    """Read one resolve skill file verbatim, for extracting fenced blocks that must keep their newlines."""
    return read_resolve_source(_RESOLVE / relative)


def _read(relative: str) -> str:
    """Read one resolve skill file with whitespace collapsed, so assertions never depend on where prose wraps."""
    return " ".join(_raw(relative).split())


def _run_block(block: str, cwd: Path, tmp_path: Path, session: str) -> subprocess.CompletedProcess[str]:
    """Run a shipped Bash block in the environment a resolve block sees: session id, plugin root, scratch TMPDIR."""
    env = os.environ | {
        "CLAUDE_CODE_SESSION_ID": session,
        "CLAUDE_PLUGIN_ROOT": str(_PLUGIN),
        "TMPDIR": str(tmp_path),
        "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
    }
    return subprocess.run(
        [_BASH, "-c", render_shell(block, Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "oss")],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class TestNoPolling:
    """The block that reports agent deadlines instead of polling."""

    @_skip_no_bash
    def test_watch_block_reports_batches(self, tmp_path: Path) -> None:
        """The documented check block reads IMPL_DIR from its sentinel and prints one JSON report.

        One intel batch with an unmet deadline and no envelope must come back as ``awaiting-envelope``.
        """
        session = "resolve-watch-block"
        impl_dir = tmp_path / "impl"
        impl_dir.mkdir()
        (impl_dir / "agent-watch-intel.tsv").write_text("intel\t-\t300\n", encoding="utf-8", newline="\n")
        sentinel = tmp_path / f"resolve-impl-dir-{session}"
        sentinel.write_text(f"{bash_path(impl_dir)}\n", encoding="utf-8", newline="\n")
        block = bash_block_after(_raw("SKILL.md"), "## Agent wait discipline")
        result = _run_block(block, tmp_path, tmp_path, session)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["agents"][0]["status"] == "awaiting-envelope"


class TestStateChecks:
    """The single-snapshot state check and the Step 6 block that reloads its refs."""

    @pytest.mark.skipif(_BASH is None or shutil.which("git") is None, reason="needs Bash and git")
    def test_state_check_block_prints_one_snapshot(self, tmp_path: Path) -> None:
        """The documented one-call state check returns the snapshot JSON resolve reads instead of separate git calls.

        Run against a fresh repository on ``main``; the snapshot's ``branch`` field is what later steps consume.
        """
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        block = bash_block_after(_raw("SKILL.md"), "## State checks — one call")
        result = _run_block(block, repo, tmp_path, "resolve-state-check")
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["branch"] == "main"

    def test_rule_keeps_writes_and_guard_fences(self) -> None:
        """The snapshot replaces ad-hoc reads only; guard fences and git writes keep their own commands.

        Replacing a write or a guard fence with the read-only snapshot would drop a safety check or a mutation.
        """
        skill = _read("SKILL.md")
        rule = skill[skill.index("## State checks — one call") : skill.index("## Step 1")]
        assert "Writes (`add`, `commit`, `push`, `merge`) are never replaced." in rule
        assert "The guard fences inside steps keep their own git commands" in rule

    def test_step_6_context_is_one_call_with_reloaded_refs(self) -> None:
        """Steps 6a and 6b share one call that reloads its refs, instead of two calls reading unbound variables.

        Each Bash call is a fresh shell, so the single block must read both ref sentinels itself.
        """
        conflicts = _read("modes/conflict-resolution.md")
        step6 = conflicts[conflicts.index("## Step 6") : conflicts.index("## Step 7")]
        assert step6.count("```bash") == 1
        assert "resolve-base-ref-${CSID}" in step6
        assert "resolve-head-ref-${CSID}" in step6
