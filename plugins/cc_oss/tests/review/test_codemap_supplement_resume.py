"""Exercise Codemap recovery after the base context was copied."""

import json
import shutil
from pathlib import Path

import pytest
from _fence_harness import (
    HEAD,
    OTHER_HEAD,
    PLUGIN,
    REVIEW_MODES,
    SESSION,
    FenceHarness,
    fence_containing,
    init_record,
    needs_shell_tools,
    record,
)


@needs_shell_tools
@pytest.mark.parametrize(
    ("family", "heading"),
    [pytest.param("qa", "QA", id="qa-lineup"), pytest.param("docs", "Docs", id="documentation-lineup")],
)
def test_resume_copies_required_supplement_before_recording(tmp_path: Path, family: str, heading: str) -> None:
    """Follow the shipped recovery order with an initial copy and a missing lineup supplement."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    run = tmp_path / "run"
    init_record(run, "review")
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "pr-meta.json").write_text(json.dumps({"headRefOid": HEAD}), encoding="utf-8")
    harness.sentinel("oss-review-run-dir", run)
    harness.sentinel("oss-review-snap-dir", snap)
    harness.sentinel("oss-review-pr-tag", "pr")
    harness.sentinel("review-codemap-enabled", "true")
    harness.sentinel("oss-review-codemap-available-pr", "true")
    stage = tmp_path / "staged-context.md"
    stage.write_text("## Structural Context\n", encoding="utf-8", newline="\n")
    harness.sentinel("oss-review-codemap-context-stage-pr", stage)
    index = tmp_path / "index"
    (harness.tmpdir / f"oss-review-codemap-structural-pr-{SESSION}.json").write_text(
        json.dumps(
            {
                "schema": "codemap-py.structural-context",
                "status": "available",
                "head": HEAD,
                "expected_head": HEAD,
                "index": {"path": (index / "project.json").as_posix(), "dir": index.as_posix()},
                "root": tmp_path.as_posix(),
                "diff_impact": {"changed_modules": [{"module": "pkg.feature"}]},
            }
        ),
        encoding="utf-8",
    )
    shutil.copy2(PLUGIN / "bin" / "codemap_batch.py", harness.root / "bin")
    mode = REVIEW_MODES / "codemap-context.md"
    copy = fence_containing(REVIEW_MODES / "agent-launch.md", 'cp "$CODEMAP_CONTEXT_STAGE"')
    resume = fence_containing(mode, 'run_record.py" check')
    supplement = fence_containing(mode, f'codemap_batch.py" build {family} ')
    checkpoint = fence_containing(mode, "--decision codemap-context")
    copied = run / "codemap-context.md"
    marker = f"### {heading} queries: pkg.feature"

    assert harness.run(copy).returncode == 0
    assert marker not in copied.read_text(encoding="utf-8")
    interrupted = harness.run(resume)
    assert interrupted.returncode == 0, interrupted.stdout + interrupted.stderr
    assert interrupted.stdout.splitlines()[-1:] in ([], ["OK"])
    policy = next(line for line in mode.read_text(encoding="utf-8").splitlines() if "Nothing printed" in line)
    assert "final lineup" in policy
    assert "missing" in policy
    assert policy.index("supplement blocks") < policy.index("copy block") < policy.index("record block")

    batch = 'codemap-py() { printf \'%s\\n\' \'{"batch":[{"result":{"ok":true}},{"result":{"ok":true}}]}\'; }\n'
    assert harness.run(batch + supplement).returncode == 0
    supplemented = stage.read_bytes()
    assert harness.run(batch + supplement).returncode == 0
    assert stage.read_bytes() == supplemented
    assert harness.run(copy).returncode == 0
    assert marker in copied.read_text(encoding="utf-8")
    assert harness.run(checkpoint).returncode == 0
    assert record(run)["decisions"]["codemap-context"]["value"][f"supplement_{family}"] is True

    (snap / "pr-meta.json").write_text(json.dumps({"headRefOid": OTHER_HEAD}), encoding="utf-8")
    refusal = harness.run(resume)
    assert refusal.returncode != 0
    assert "run-record-stale-head" in refusal.stdout + refusal.stderr
