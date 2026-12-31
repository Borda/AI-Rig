"""Verify inline feedback against retained unified patches without contacting GitHub."""

import json
from pathlib import Path

import pytest
from _modules import load_module

DRAFT = load_module("pr_review_draft", Path(__file__).resolve().parents[3] / "shared/pr_review_draft.py")
PATCH = b"""diff --git a/lib.py b/lib.py
--- a/lib.py
+++ b/lib.py
@@ -2,2 +2,3 @@
 common
-old
+new
+extra
@@ -12 +13 @@
-end
+last
"""


def finding(location: str, title: str = "Missing guard") -> dict:
    """Supply a consolidated finding with private evidence."""
    return dict(
        id=title,
        title=title,
        summary="Handle empty input.",
        required_change="Check the length.",
        evidence=[location, "private scan output"],
    )


@pytest.fixture
def run(tmp_path: Path) -> Path:
    """Create the retained diff, head and discussion snapshot."""
    (tmp_path / "diff.patch").write_bytes(PATCH)
    (tmp_path / "pr.json").write_text(json.dumps({"headRefOid": "a" * 40, "state": "OPEN"}), encoding="utf-8")
    (tmp_path / "online-review-summary.json").write_bytes(b'{"review_threads_status":"available"}')
    (tmp_path / "review-threads.json").write_bytes(b"[]")
    (tmp_path / "comments.json").write_bytes(b"[]")
    (tmp_path / "reviews.json").write_bytes(b"[]")
    return tmp_path


def draft(run: Path, *items: dict) -> dict:
    """Build from assessed findings without operational diagnostics."""
    return DRAFT.build_draft(run, {"metadata": {"reviewed_commit_sha": "a" * 40, "review_findings": items}}, run)


def test_draft_maps_changed_lines_and_keeps_private_evidence_local(run):
    """Distinguish old/new coordinates, context and ambiguous evidence."""
    result = draft(
        run,
        finding("lib.py:3"),
        finding("lib.py:12 LEFT", "Old check"),
        finding("lib.py:2", "Context"),
        finding("lib.py:13", "Last check"),
    )
    assert result["event"] == "COMMENT"
    assert result["commit_id"] == "a" * 40
    assert [(c["line"], c["side"]) for c in result["comments"]] == [(3, "RIGHT"), (12, "LEFT"), (13, "RIGHT")]
    assert "Context" in result["body"]
    assert "Missing guard" not in result["body"]
    assert "private scan" not in json.dumps(result)


def test_repeat_and_distinct_same_line_feedback(run):
    """Suppress only equivalent existing text and preserve another concern at the same anchor."""
    first = finding("lib.py:4")
    comment = draft(run, first)["comments"][0]
    thread = dict(path="lib.py", line=4, diffSide="RIGHT", comments={"nodes": [{"body": comment["body"]}]})
    fresh = run / "fresh"
    fresh.mkdir()
    for name in ("online-review-summary.json", "reviews.json", "comments.json"):
        (fresh / name).write_bytes((run / name).read_bytes())
    (fresh / "review-threads.json").write_text(json.dumps([thread]), encoding="utf-8")
    assert (
        DRAFT.build_draft(run, {"metadata": {"reviewed_commit_sha": "a" * 40, "review_findings": [first]}}, fresh)[
            "status"
        ]
        == "no-reply"
    )
    (run / "review-threads.json").write_text(json.dumps([thread]), encoding="utf-8")
    assert draft(run, first)["status"] == "no-reply"
    assert draft(run)["status"] == "no-reply"
    assert len(draft(run, first, finding("lib.py:4", "Different"))["comments"]) == 1


def test_unavailable_discussions_hold_and_moved_head_refuses(run):
    """Never claim fresh draft evidence for a different source or unknown discussion inventory."""
    (run / "online-review-summary.json").write_bytes(b'{"review_threads_status":"unavailable"}')
    assert draft(run, finding("lib.py:3"))["status"] == "held"
    (run / "pr.json").write_text(json.dumps({"headRefOid": "b" * 40, "state": "OPEN"}), encoding="utf-8")
    with pytest.raises(ValueError, match="stale"):
        draft(run, finding("lib.py:3"))


def test_top_level_duplicate_is_suppressed(run):
    """Check prior conversation outside formal reviews even when the head has not moved."""
    item = finding("lib.py:2")
    body = draft(run, item)["body"]
    assert body
    (run / "comments.json").write_text(json.dumps([{"body": body}]), encoding="utf-8")
    assert draft(run, item)["status"] == "no-reply"


@pytest.mark.parametrize(
    "filename", [pytest.param("comments.json", id="conversation"), pytest.param("reviews.json", id="review")]
)
def test_posted_composite_body_leaves_only_new_inline_feedback(run, filename):
    """Suppress a posted draft even when one finding also appears separately."""
    first = finding("lib.py:2")
    second = finding("lib.py:2", "Empty result")
    inline = finding("lib.py:3", "Changed line")
    body = draft(run, first, second)["body"]
    single = draft(run, first)["body"]
    assert body == single + "\n\n" + draft(run, second)["body"]
    (run / filename).write_text(json.dumps([{"body": body}]), encoding="utf-8")
    repeated = draft(run, first, second)
    assert (repeated["status"], repeated["body"]) == ("no-reply", "")
    (run / filename).write_text(json.dumps([{"body": body}, {"body": single}]), encoding="utf-8")
    mixed = draft(run, first, second, inline)
    assert (mixed["status"], mixed["body"]) == ("draft", "")
    assert mixed["comments"] == draft(run, inline)["comments"]
    (run / "online-review-summary.json").write_bytes(b'{"review_threads_status":"unavailable"}')
    assert draft(run, first, second)["status"] == "held"


def test_partial_body_match_stays_held(run):
    """Require inspection when a posted review only quotes some of the draft."""
    first = finding("lib.py:2")
    second = finding("lib.py:2", "Empty result")
    body = draft(run, first, second)["body"]
    quote = "Earlier note: " + draft(run, first)["body"]
    (run / "reviews.json").write_text(json.dumps([{"body": quote}]), encoding="utf-8")
    result = draft(run, first, second)
    assert (result["status"], result["body"]) == ("held", body)


def test_repeated_draft_between_individual_replies(run):
    """Recognize a posted subset even when its first paragraph was also posted later."""
    first, second, third, fourth = (finding("lib.py:2", title) for title in ("First", "Second", "Third", "Fourth"))
    first_body = draft(run, first)["body"]
    second_body = draft(run, second)["body"]
    (run / "comments.json").write_text(json.dumps([{"body": first_body}]), encoding="utf-8")
    combined = draft(run, first, second, third)["body"]
    assert combined == second_body + "\n\n" + draft(run, third)["body"]
    (run / "reviews.json").write_text(json.dumps([{"body": combined}, {"body": second_body}]), encoding="utf-8")
    repeated = draft(run, first, second, third)
    assert (repeated["status"], repeated["body"]) == ("no-reply", "")
    assert draft(run, first, second, third, fourth) == draft(run, fourth)


def test_posted_body_with_shared_prefix_and_emphasis(run):
    """A shorter previous recommendation must not consume part of a longer one."""
    first = finding("lib.py:2")
    expanded = dict(first, id="expanded", required_change=first["required_change"] + " **Reject negative values too.**")
    other = finding("lib.py:2", "Unexpected default")
    (run / "comments.json").write_text(json.dumps([{"body": draft(run, first)["body"]}]), encoding="utf-8")
    combined = draft(run, first, expanded, other)
    assert combined["status"] == "draft"
    (run / "reviews.json").write_text(json.dumps([{"body": combined["body"]}]), encoding="utf-8")
    assert draft(run, first, expanded, other)["status"] == "no-reply"


def test_posted_body_covers_new_inline_anchors(run):
    """Improved locations do not make an already posted recommendation new again."""
    body = draft(run, finding("lib.py:2", "A"), finding("lib.py:2", "B"))["body"]
    posted = run / "reviews.json"
    posted.write_text(json.dumps([{"body": body}]), encoding="utf-8")
    refreshed = [finding("lib.py:3", "A"), finding("lib.py:4", "B")]
    assert draft(run, *refreshed)["status"] == "no-reply"
    new = finding("lib.py:13", "C")
    assert draft(run, *refreshed, new) == draft(run, new)
    posted.write_text(json.dumps([{"body": "Earlier note: " + body}]), encoding="utf-8")
    assert draft(run, *refreshed)["status"] == "held"
