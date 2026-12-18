"""Exercise review and classification outcomes across skill publication failures."""

import json
import shutil
from pathlib import Path

import pytest
from _fence_harness import PLUGIN, SESSION, FenceHarness, fence_containing, needs_shell_tools


@needs_shell_tools
@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        pytest.param("resolve/modes/comment-dispatch.md", "COMMENT_QUOTA=codex-blocked:quota", id="comment"),
        pytest.param("analyse/modes/vitality-codex-review.md", "CODEX_QUOTA=codex-blocked:quota", id="vitality"),
        pytest.param("analyse/modes/vitality-adversarial-rework.md", "REWORK_VERDICT=timed_out", id="rework"),
    ],
)
def test_quota_write_failure_reports_review_outcome(tmp_path: Path, mode: str, expected: str) -> None:
    """A quota incident stays visible when its marker cannot be created."""
    harness = FenceHarness(tmp_path)
    harness.sentinel("resolve-impl-dir", tmp_path)
    harness.sentinel("vitality-review-dir", tmp_path)
    harness.sentinel("vitality-codex-available", "1")
    harness.stub("bridge_quota_check.py", 'print("quota-exhausted")')
    harness.stub("write_sentinel.py", "sys.exit(1)")
    fence = fence_containing(PLUGIN / "skills" / mode, "cannot record the Codex quota stop")
    result = harness.run(fence, cwd=tmp_path)
    assert result.returncode != 0
    assert "cannot record the Codex quota stop" in result.stdout
    assert "codex-blocked:quota" in result.stdout
    assert expected in result.stdout


@pytest.fixture
def classification(tmp_path: Path) -> tuple[FenceHarness, str, Path, Path]:
    """Prepare a batch query with the shipped classifier, writer and release fence."""
    harness = FenceHarness(tmp_path)
    shutil.copy2(PLUGIN / "bin/classify_breaking.py", harness.root / "bin")
    setup = harness.tmpdir / f"release-setup-{SESSION}"
    setup.mkdir()
    (setup / "BRANCH").write_bytes(b"main\n")
    (setup / "DATE").write_bytes(b"today\n")
    work = tmp_path / ".temp"
    work.mkdir()
    (work / "release-breaking-queries-main-today.json").write_bytes(b"[]")
    target = work / "release-breaking-main-today.json"
    pointer = harness.tmpdir / f"release-breaking-file-{SESSION}"
    harness.env["BATCH"] = '{"batch":[]}'
    stub = 'codemap-py() { echo "$BATCH"; return 1; }\n'
    fence = fence_containing(PLUGIN / "skills/release/modes/classify-truth-check.md", "classify_breaking.py")
    return harness, stub + fence, target, pointer


@needs_shell_tools
def test_invalid_batch_cannot_publish_error_object(tmp_path: Path, classification: tuple) -> None:
    """An rc-2 JSON error must never appear in the classification file."""
    harness, fence, target, pointer = classification
    harness.env["BATCH"] = "invalid"
    result = harness.run(fence, cwd=tmp_path)
    assert result.returncode != 0
    assert "classify_breaking.py rc=2" in result.stdout
    assert not target.exists()
    assert not pointer.exists()


@needs_shell_tools
def test_classification_write_failure_identifies_destination(tmp_path: Path, classification: tuple) -> None:
    """Refusing the destination reports a publication failure and leaves no pointer."""
    harness, fence, target, pointer = classification
    target.mkdir()
    result = harness.run(fence, cwd=tmp_path)
    assert result.returncode != 0
    assert f"cannot publish .temp/{target.name}" in result.stdout
    assert "classify_breaking.py rc=" not in result.stdout
    assert not pointer.exists()


@needs_shell_tools
def test_usable_batch_survives_query_error(tmp_path: Path, classification: tuple) -> None:
    """A nonzero batch status still allows a classification from usable data."""
    harness, fence, target, pointer = classification
    result = harness.run(fence, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert pointer.read_text(encoding="utf-8").strip() == f".temp/{target.name}"
    assert json.loads(target.read_bytes())["breaking"] == []
