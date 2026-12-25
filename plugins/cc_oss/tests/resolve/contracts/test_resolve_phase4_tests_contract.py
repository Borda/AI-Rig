"""Guard Phase 4: targeted tests inside the resolve fix loops, the full suite only at the Step 9 gate.

Measured resolve runs spent ~10 minutes per full-suite run, several times per run, because every implementation and QA
agent ran the whole suite after each fix. These tests run the gate blocks and pin the rule that a fix reruns the suite.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _fence_harness import init_record
from _text_io import bash_path

_RESOLVE = Path(__file__).resolve().parents[3] / "skills/resolve"
_BASH = shutil.which("bash")


def _read(relative: str) -> str:
    """Read one resolve skill file with whitespace collapsed, so assertions never depend on where prose wraps."""
    return " ".join((_RESOLVE / relative).read_text(encoding="utf-8").split())


class TestFullSuiteGate:
    """Pin the full-suite gate that runs the repo command and reruns after fixes."""

    def test_runs_repo_command_and_reruns_after_fixes(self) -> None:
        """The gate runs the repository's own command in the background, and reruns it after any fix, within the cap.

        A fix verified only by targeted tests can break something elsewhere, so a green full suite is the last evidence.
        """
        gate = _read("modes/lint-qa-gate.md")
        section = gate[gate.index("**Full suite — once after the QA loop is clean") :]
        assert "full-command --script" in section
        assert "run_in_background: true" in section
        assert "**rerun the full suite**" in section
        assert "the gate-loop verification for a full-suite failure is always a full-suite rerun" in section
        assert "never the verification" in section
        assert "A green full-suite run must be the last test evidence before Step 10." in section
        assert "the full suite is not repeated" not in section
        full_suite_step = section.splitlines()[0]
        skip_condition = "For `DOCS_ONLY=true`, run **Record the suite skip** to check eligibility."
        assert skip_condition in full_suite_step
        assert "When the skip is unavailable, resolve the repository's own command" in full_suite_step

    @pytest.mark.skipif(_BASH is None, reason="the gate block is Bash")
    def test_run_block_records_exit_code(self, tmp_path: Path) -> None:
        """The run block keeps the log and the exit code on disk, so a failing suite is never mistaken for a pass.

        A stub ``full-suite.sh`` prints a marker and exits 3; the shipped block runs it through the PR-code guard under
        a run-scoped approval, exits 0 itself and persists the exit code beside the log for the later gate-loop step.
        The resolver prologue is dropped: it validates an installed plugin root, which a temporary directory is not.
        """
        gate = (_RESOLVE / "modes/lint-qa-gate.md").read_text(encoding="utf-8")
        marker = gate.index('bash -- "$IMPL_DIR/full-suite.sh"')
        start = gate.rindex("```bash", 0, marker) + len("```bash\n")
        block = "\n".join(
            line for line in gate[start : gate.index("```", start)].splitlines() if "resolve_plugin_root.py" not in line
        )
        session = "resolve-full-suite"
        impl_dir = tmp_path / "impl"
        init_record(impl_dir, "resolve")
        (impl_dir / "full-suite.sh").write_text("echo suite-ran\nexit 3\n", encoding="utf-8", newline="\n")
        sentinel = tmp_path / f"resolve-impl-dir-{session}"
        sentinel.write_text(f"{bash_path(impl_dir)}\n", encoding="utf-8", newline="\n")
        plugin_root = _RESOLVE.parents[1]
        git_env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t"}
        git_env |= {"GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull}
        env = os.environ | git_env | {"CLAUDE_CODE_SESSION_ID": session, "TMPDIR": str(tmp_path)}
        env |= {
            "PLUGIN_ROOT": str(plugin_root),
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        }
        repo = tmp_path / "repo"
        repo.mkdir()
        for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "base"]):
            subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True)
        (repo / "a.txt").write_text("x\n", encoding="utf-8")
        for args in (["add", "-A"], ["commit", "-q", "-m", "head"]):
            subprocess.run(["git", "-C", str(repo), *args], env=env, check=True, capture_output=True)
        bind = [
            sys.executable, str(plugin_root / "bin/untrusted_code_guard.py"), "record", "--repo", str(repo),
            "--head", "HEAD", "--base", "HEAD~1", "--scope", "run", "--tier", "env-only", "--decision", "unsandboxed",
            "--out", str(impl_dir / "code-approval.txt"),
        ]  # fmt: skip
        subprocess.run(bind, env=env, check=True, capture_output=True)
        result = subprocess.run([_BASH, "-c", block], cwd=repo, env=env, capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr
        assert (impl_dir / "full-suite.rc").read_text(encoding="utf-8").strip() == "3"
        assert "suite-ran" in result.stdout

    @pytest.mark.skipif(_BASH is None, reason="the gate block is Bash")
    @pytest.mark.parametrize(
        ("sentinel", "direct"),
        [
            pytest.param("false", True, id="same-repo"),
            pytest.param("true", False, id="fork"),
            pytest.param("", False, id="emptied"),
            pytest.param(None, False, id="missing"),
            pytest.param("maybe", False, id="unexpected"),
        ],
    )
    def test_sentinel_decides_direct_run_or_guard(self, tmp_path: Path, sentinel: str | None, direct: bool) -> None:
        """Only the recorded same-repo answer runs the full suite directly; anything else reaches the guard.

        With no approval file the guard refuses and prints an ``untrusted-guard:`` line, so a fork whose answer is
        emptied, missing or unexpected can never run its suite bare.
        """
        gate = (_RESOLVE / "modes/lint-qa-gate.md").read_text(encoding="utf-8")
        marker = gate.index('bash -- "$IMPL_DIR/full-suite.sh"')
        start = gate.rindex("```bash", 0, marker) + len("```bash\n")
        block = "\n".join(
            line for line in gate[start : gate.index("```", start)].splitlines() if "resolve_plugin_root.py" not in line
        )
        session = "resolve-full-suite-branch"
        impl_dir = tmp_path / "impl"
        init_record(impl_dir, "resolve")
        (impl_dir / "full-suite.sh").write_text("echo suite-ran\nexit 3\n", encoding="utf-8", newline="\n")
        (tmp_path / f"resolve-impl-dir-{session}").write_text(
            f"{bash_path(impl_dir)}\n", encoding="utf-8", newline="\n"
        )
        if sentinel is not None:
            (tmp_path / f"resolve-is-cross-repo-{session}").write_text(f"{sentinel}\n", encoding="utf-8", newline="\n")
        env = os.environ | {"CLAUDE_CODE_SESSION_ID": session, "TMPDIR": str(tmp_path)}
        env |= {
            "PLUGIN_ROOT": str(_RESOLVE.parents[1]),
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
        }
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, capture_output=True)
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "--allow-empty", "-m", "base"],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        result = subprocess.run([_BASH, "-c", block], cwd=repo, env=env, capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr
        assert ("suite-ran" in result.stdout) is direct
        assert ("untrusted-guard:" in result.stdout) is (not direct)
