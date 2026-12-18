"""Resume Codemap supplements whose queries previously went unanswered."""

import json
from pathlib import Path

import codemap_batch
import pytest
from _codemap_launcher import install_launcher


@pytest.mark.parametrize("first_answers", [0, 1])
def test_resume_preserves_unanswered_queries_after_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first_answers: int
) -> None:
    """A completed retry records missing answers once, unlike an interrupted append."""
    snapshot, context, stage = tmp_path / "snapshot", tmp_path / "context", tmp_path / "stage"
    head = "a" * 40
    snapshot.write_text(json.dumps({"headRefOid": head}), encoding="utf-8")
    record = {
        "schema": "codemap-py.structural-context",
        "status": "available",
        "head": head,
        "expected_head": head,
        "root": ".",
        "index": {"path": "index.json"},
        "diff_impact": {"changed_modules": [{"module": "done"}, {"module": "pending"}]},
    }
    context.write_text(json.dumps(record), encoding="utf-8")
    launcher = tmp_path / "bin"
    script = tmp_path / "answer.py"
    install_launcher(launcher, script)
    monkeypatch.setenv("PATH", str(launcher))
    # Leave the last module short, including on the one-item retries.
    script.write_text(
        "import json, sys\n"
        "queries = json.load(sys.stdin)\n"
        f"count = {2 + first_answers} if len(queries) == 4 else 0\n"
        "print(json.dumps({'batch': [{'result': 1}] * count}))\n",
        encoding="utf-8",
    )
    initial = codemap_batch.supplement("qa", context, snapshot, stage)
    first = "1" if first_answers else "unanswered: mock-rdeps"
    assert initial == f"### QA queries: done\n1\n1\n\n### QA queries: pending\n{first}\nunanswered: uncovered\n\n"
    stage.write_text(initial, encoding="utf-8")
    resumed = codemap_batch.supplement("qa", context, snapshot, stage)
    assert resumed == ""
    stage.write_text(initial + resumed, encoding="utf-8")
    assert codemap_batch.supplement("qa", context, snapshot, stage) == ""
    assert stage.read_text(encoding="utf-8").count("### QA queries: pending") == 1
