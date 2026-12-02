"""Execute resolve fences that bind checkout, item selection and final reporting to the run record."""

import subprocess
from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import (
    HEAD,
    OTHER_HEAD,
    PLUGIN,
    RESOLVE_MODES,
    SESSION,
    FenceHarness,
    fence_containing,
    needs_shell_tools,
    record,
)

_LOCAL_GIT = f"git() {{ printf '%s\\n' '{OTHER_HEAD}'; }}\n"
_CHECKOUT_CLI = f"""
gh() {{ return 1; }}
git() {{
    case "$*" in
        'branch --show-current') echo feature ;;
        'rev-parse HEAD') echo {HEAD} ;;
        'remote -v') echo 'origin https://example.test/work/project (fetch)' ;;
    esac
}}
"""


@needs_shell_tools
class TestResolveRecordBoundaries:
    """Run the shipped fences against the real durable record."""

    @pytest.fixture(autouse=True)
    def setup(self, tmp_path: Path) -> None:
        """Create a fresh resolve record and private session sentinels."""
        self.repo = tmp_path
        self.harness = FenceHarness(tmp_path, crlf_jq=True)
        self.impl = tmp_path / "intelligence"
        self.impl.mkdir()
        rr.init_record(self.impl, skill="resolve", frozen_head=HEAD)
        self.harness.sentinel("resolve-impl-dir", self.impl)
        self.harness.sentinel("resolve-pr-number", "42")

    def fence(self, mode: str, marker: str, *, prefix: str = "") -> subprocess.CompletedProcess[str]:
        """Run the matching shipped shell block in a fresh session shell."""
        return self.harness.run(prefix + fence_containing(RESOLVE_MODES / f"{mode}.md", marker), cwd=self.repo)

    def checkout(self) -> subprocess.CompletedProcess[str]:
        """Drive the checkout fence without a remote or a checkout mutation."""
        self.harness.stub("resolve_pr_refs.py", "print('PR refs loaded')\n")
        self.harness.sentinel("resolve-head-ref", "feature")
        self.harness.sentinel("resolve-pr-head-oid", HEAD)
        self.harness.sentinel("resolve-local-sha", HEAD)
        self.harness.sentinel("resolve-is-cross-repo", "false")
        return self.fence("checkout", "resolve_pr_refs.py", prefix=_CHECKOUT_CLI)

    def sentinel(self, name: str) -> Path:
        """Return the path to a private session sentinel."""
        return self.harness.tmpdir / f"{name}-{SESSION}"

    def test_report_selection_uses_intake_head_before_checkout(self) -> None:
        """An empty checkout pin cannot substitute local HEAD for the PR head."""
        self.harness.sentinel("resolve-pr-head-oid", "")
        result = self.fence("item-selection", "--section scope", prefix=_LOCAL_GIT)
        assert result.returncode == 0, result.stdout + result.stderr
        assert record(self.impl)["scope"]["pr"] == "42"
        assert record(self.impl)["frozen_head"] == HEAD

    def test_report_boundary_restores_pr_from_recorded_scope(self) -> None:
        """Step 11 restores the recorded PR number after its sentinel is replaced."""
        self.harness.sentinel("resolve-pr-number", "99")
        self.harness.sentinel("resolve-oss-resolve", RESOLVE_MODES.parent)
        self.harness.stub("write_skill_contract.py", "")
        rr.set_section(self.impl, "scope", {"pr": "42"})
        result = self.fence("final-report", "boundary-final-report --step")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "PR_HANDOFF=PR #42 " in result.stdout
        assert self.sentinel("resolve-pr-number").read_text(encoding="utf-8") == "42\n"
        assert record(self.impl)["decisions"]["boundary-final-report"]["value"]["pr"] == "42"

    def test_final_report_reuses_recorded_stub_after_sentinel_loss(self) -> None:
        """A missing session run-dir sentinel cannot replace the report directory."""
        relative = ".reports/resolve/existing run"
        rr.set_section(self.impl, "scope", {"pr": "42", "run_dir": relative})
        rr.set_decision(self.impl, "push-status", "pushed", step="push")
        self.harness.sentinel("resolve-pr-number", "")
        self.harness.stub("gap_emit.py", "")
        helper = (PLUGIN / "bin" / "resolve_report_stub.py").read_text(encoding="utf-8")
        self.harness.stub("resolve_report_stub.py", helper)
        result = self.fence("final-report", "final report being written")
        assert result.returncode == 0, result.stdout + result.stderr
        assert f"RESOLVE_REPORT={relative}/resolve-report.md" in result.stdout
        assert self.sentinel("resolve-run-dir").read_text(encoding="utf-8") == f"{relative}\n"
        assert record(self.impl)["scope"]["run_dir"] == relative
        report = (self.repo / relative / "resolve-report.md").read_text(encoding="utf-8")
        assert "PR #42" in report
        assert "push status pushed" in report

    def test_checkout_pin_failure_leaves_checkpoint_unrecorded(self) -> None:
        """A failed pin write cannot advertise a completed checkout checkpoint."""
        (self.impl / "pr-head-pin.txt").mkdir()
        result = self.checkout()
        assert result.returncode != 0
        assert "head pin not written" in result.stdout
        assert "checkout-head" not in record(self.impl)["decisions"]

    def test_resume_accepts_a_verified_pin_before_the_checkout_decision(self) -> None:
        """An interruption after the pin write can resume against the frozen head."""
        pin = self.impl / "pr-head-pin.txt"
        pin.write_text(f"{HEAD}\n", encoding="utf-8", newline="\n")
        accepted = self.fence("item-selection", "answered: has")
        assert accepted.returncode == 0, accepted.stdout + accepted.stderr
        pin.write_text(f"{OTHER_HEAD}\n", encoding="utf-8", newline="\n")
        refused = self.fence("item-selection", "answered: has")
        assert refused.returncode != 0
        assert "run-record-stale-head" in refused.stderr

    @pytest.mark.parametrize("locator_exists", [True, False])
    def test_checkout_refuses_missing_run_record_before_resolving_refs(self, locator_exists: bool) -> None:
        """A checkout with no record to bind leaves the PR refs and checkout alone."""
        (self.impl / "run-record.json").unlink()
        self.harness.sentinel("resolve-impl-dir", self.impl if locator_exists else "")
        result = self.checkout()
        assert result.returncode != 0
        assert "! BLOCKED" in result.stdout
        assert "PR refs loaded" not in result.stdout
        assert not self.sentinel("resolve-pr-ref").exists()
