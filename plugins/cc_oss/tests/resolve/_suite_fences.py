"""Share disposable Git checkouts for the shipped suite and commit fences."""

import atexit
import functools
import shutil
import subprocess
import tempfile
from pathlib import Path

import run_record as rr
from _fence_harness import PLUGIN, RESOLVE_MODES, FenceHarness, fence_containing, init_record, record


def write_clean_lint_result(impl: Path) -> None:
    """Set up a returned lint dispatch and its envelope for the shipped evidence fence."""
    role = {"role": "linting-expert", "attempt": 1}
    rr.set_section(impl, "roles_spawned", {**role, "status": "spawned"})
    rr.set_section(impl, "roles_returned", {**role, "status": "returned"})
    (impl / "qa-lint-result-1.json").write_text(
        '{"fixed":0,"remaining":0,"files":[]}\n', encoding="utf-8", newline="\n"
    )


def record_lint(case: "SuiteFences", scope: str, base: str, paths: list[str]) -> None:
    """Record the QA scope and the matching lint dispatch outcome."""
    rr.set_decision(case.impl, "qa-suite-base", base, step="dispatch-prelude")
    rr.set_decision(case.impl, "qa-suite-scope", {"scope": scope, "base": base}, step="lint-qa-gate")
    role = {"role": "linting-expert", "attempt": 1}
    rr.set_section(case.impl, "roles_spawned", {**role, "status": "spawned"})
    rr.set_section(case.impl, "roles_returned", {**role, "status": "returned"})
    rr.set_decision(
        case.impl, "qa-lint-result-1", {"fixed": len(paths), "remaining": 0, "files": paths}, step="lint-qa-gate"
    )
    rr.set_decision(case.impl, "qa-lint-paths-1", paths, step="lint-qa-gate")


@functools.cache
def _repo_template() -> Path:
    """Build once per process the clean checkout every case copies instead of spawning five Git processes."""
    holder = tempfile.TemporaryDirectory(prefix="suite-fences-")
    atexit.register(holder.cleanup)
    repo = Path(holder.name) / "repo"
    repo.mkdir()
    for args in (
        ("init", "-q", "-b", "feature"),
        ("config", "user.name", "Test"),
        ("config", "user.email", "test@example.com"),
        ("commit", "-q", "--allow-empty", "-m", "base"),
        ("update-ref", "refs/remotes/origin/main", "HEAD"),
    ):
        subprocess.check_output(["git", "-C", str(repo), *args])
    return repo


class SuiteFences:
    """Run the shipped fences and inspect their receipts in an isolated checkout."""

    def __init__(self, tmp_path: Path) -> None:
        """Create a clean checkout and a resolve record outside it."""
        self.repo = tmp_path / "repo"
        shutil.copytree(_repo_template(), self.repo)
        self.impl = tmp_path / "impl"
        init_record(self.impl, "resolve")
        self.harness = FenceHarness(tmp_path, crlf_jq=True)
        shutil.copy2(PLUGIN / "bin" / "commit_lint_fixes.py", self.harness.root / "bin")
        shutil.copy2(PLUGIN / "bin" / "resolve_commit_hooks.py", self.harness.root / "bin")
        shutil.copy2(PLUGIN / "bin" / "_sentinel_io.py", self.harness.root / "bin")
        (self.impl / "approved-hooks.txt").write_text("\n", encoding="utf-8", newline="\n")
        self.harness.sentinel("resolve-impl-dir", self.impl)
        self.harness.sentinel("resolve-base-ref", "main")
        self.harness.sentinel("resolve-is-cross-repo", "false")
        self.harness.stub("check_base_fresh.py", "")
        self.harness.stub("derive_fork_remote.py", "print('PUSH_SCOPE_READY')\n")

    def git(self, *args: str) -> str:
        """Run Git inside the disposable checkout."""
        return subprocess.check_output(["git", "-C", str(self.repo), *args]).decode("utf-8").strip()

    def put(self, name: str, content: str) -> None:
        """Write a file to the checkout with portable line endings."""
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")

    def mode(self, mode: str = "each") -> None:
        """Record a commit mode as the selection step does."""
        rr.set_decision(self.impl, "step-3d-answers", {"commit_mode": mode}, step="item-selection")

    def run(self, marker: str, mode: str = "lint-qa-gate") -> subprocess.CompletedProcess[str]:
        """Execute the named fence from its shipped Markdown."""
        return self.harness.run(fence_containing(RESOLVE_MODES / f"{mode}.md", marker), cwd=self.repo)

    def script(self, script: str) -> None:
        """Write the suite command script as the orchestrator does."""
        (self.impl / "full-suite.sh").write_text(script, encoding="utf-8", newline="\n")

    def receipt(self) -> dict:
        """Read the recorded full-suite result."""
        return record(self.impl)["decisions"]["full-suite-result"]["value"]
