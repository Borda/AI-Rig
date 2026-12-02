"""Pin the frozen-head check at terminal rejection publication."""

from __future__ import annotations

from pathlib import Path

import find_review_report as frr
import pytest
from _verdict_publication import Publication, judged

_HEAD = "a" * 40
_SESSION = "terminal-reject-test"


@pytest.mark.parametrize(
    ("gate_head", "released"),
    [
        pytest.param(_HEAD, True, id="frozen-head"),
        pytest.param(f"{_HEAD[:-1]}b", False, id="stale-head"),
        pytest.param("", False, id="blank-head"),
    ],
)
def test_terminal_rejection_releases_only_at_frozen_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gate_head: str, released: bool
) -> None:
    """Publish a terminal rejection only when its gate names the allocation's exact frozen head."""
    report_dir = tmp_path / ".reports" / "review" / "pr-7" / "run-001"
    report_dir.mkdir(parents=True)
    report = Publication(
        f"REVIEW_V1_REJECT_SCOPE @{gate_head}", "REJECT", "complete", [judged("Parent", "REJECT")], lineup=None
    ).write(report_dir)
    (report_dir / "head-sha.txt").write_text(f"{_HEAD}\n", encoding="utf-8")
    pending = report_dir / "review-publication.pending"
    pending.touch()

    run = tmp_path / "allocation"
    run.mkdir()
    (run / "report-dir.txt").write_text(f"{report_dir.as_posix()}\n", encoding="utf-8")
    (run / "head-sha.txt").write_text(f"{_HEAD}\n", encoding="utf-8")
    (run / "review-mode.txt").write_text("fresh\n", encoding="utf-8")
    (tmp_path / f"oss-review-run-dir-{_SESSION}").write_text(f"{run.as_posix()}\n", encoding="utf-8")
    monkeypatch.setenv("CSID", _SESSION)
    monkeypatch.setenv("TMPDIR", str(tmp_path))

    status = frr.main(["--report", str(report), "--publish-rejection"])

    assert status == (0 if released else 1), "terminal-reject-binds-frozen-head: unexpected publisher exit status"
    assert pending.is_file() is not released, "terminal-reject-binds-frozen-head: unexpected pending marker state"
    published = report_dir / "review-publication.published"
    assert published.is_file() is released, "terminal-reject-binds-frozen-head: unexpected published marker state"
