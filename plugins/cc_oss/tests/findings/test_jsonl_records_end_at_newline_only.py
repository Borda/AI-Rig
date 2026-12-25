"""One JSON record per line means one per newline character, whatever Unicode line separators its text holds.

The writers keep non-ASCII text as it is, so a review comment with U+2028, U+2029 or U+0085 puts that character raw into
a record. ``str.splitlines`` treats all three as line ends and cuts the record in two.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import append_resolution
import build_merge_plan
import fetch_alert_context
import fill_gaps_scope
import pytest

_READERS = [
    pytest.param(lambda path: build_merge_plan._read_jsonl(str(path)), id="merge-plan"),
    pytest.param(append_resolution._read_jsonl, id="resolution"),
    pytest.param(lambda path: [fetch_alert_context.read_item(path, item) for item in ("1", "2")], id="alert-context"),
    pytest.param(lambda path: fill_gaps_scope._parse_prior_findings(path.read_bytes()), id="fill-gaps"),
]
_SEPARATORS = [
    pytest.param("\u2028", id="line-separator"),
    pytest.param("\u2029", id="paragraph-separator"),
    pytest.param("\x85", id="next-line"),
]


@pytest.mark.parametrize("separator", _SEPARATORS)
@pytest.mark.parametrize("read", _READERS)
def test_unicode_separator_stays_inside_its_record(
    read: Callable[[Path], list[dict]], separator: str, tmp_path: Path
) -> None:
    """Both records come back whole, with the separator still in the text."""
    records = [{"id": 1, "summary": f"before{separator}after"}, {"id": 2, "summary": "plain"}]
    path = tmp_path / "records.jsonl"
    text = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records)
    path.write_text(text, encoding="utf-8", newline="\n")
    assert read(path) == records


@pytest.mark.parametrize("read", _READERS)
def test_windows_line_ends_and_blank_lines_still_read(read: Callable[[Path], list[dict]], tmp_path: Path) -> None:
    """A file saved with CRLF line ends and blank lines between the records reads as before."""
    path = tmp_path / "records.jsonl"
    path.write_bytes(b'{"id": 1}\r\n\r\n{"id": 2}\r\n')
    assert read(path) == [{"id": 1}, {"id": 2}]


@pytest.mark.parametrize("separator", _SEPARATORS)
def test_earlier_outcome_with_separator_is_recognised(
    separator: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A second report run reads the ledger it wrote and appends nothing twice."""
    impl, review = tmp_path / "impl", tmp_path / "review"
    impl.mkdir()
    review.mkdir()
    item = {"id": 1, "finding_id": "critical-1", "summary": f"before{separator}after"}
    (impl / "action-items.jsonl").write_text(json.dumps(item) + "\n", encoding="utf-8")
    (impl / "selected-items.txt").write_text("1\n", encoding="utf-8")
    (impl / "skipped-items.txt").write_text("1\tout of scope\n", encoding="utf-8")
    argv = ["--impl-dir", str(impl), "--review-dir", str(review), "--repo", str(tmp_path)]

    assert append_resolution.main(argv) == 0
    first = (review / "resolution.jsonl").read_bytes()
    assert separator in first.decode("utf-8")
    assert append_resolution.main(argv) == 0

    assert (review / "resolution.jsonl").read_bytes() == first
    assert "+0 record(s)" in capsys.readouterr().out
