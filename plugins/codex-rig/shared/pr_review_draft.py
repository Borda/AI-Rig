"""Build local contributor feedback from the evidence of a completed standalone PR review.

## Purpose

Produce one COMMENT preview at the reviewed revision with changed-line anchors when unambiguous.

## Scope

Reads the approved producer's patch and discussion snapshot only. No credentials, subprocesses, network, comment send,
change request, approval or resolution of existing threads.

## Usage

Call build_draft(run, result, discussion) after authenticating the assessed report via find-review-report.

## Outputs

Returns a JSON-compatible draft or explicit no-reply or held state for the coordinator to retain.

## Failure

Changed source identity or invalid inputs raise an error. Ambiguous source locations fall back to the body, while
unavailable thread coverage holds the draft for inspection.

## Used by

The shared PR queue invokes this only for an explicitly requested standalone review draft.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.pycache_prefix = (not sys.flags.ignore_environment and os.environ.get("CODEX_RIG_PYCACHE_DIR")) or str(
    Path(__file__).resolve()
)
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from collect_diff import diff_sections  # noqa: E402

Anchor = tuple[str, int, str]


def _changed_lines(patch: bytes) -> set[Anchor]:
    """Track left and right LF coordinates independently across unified hunks."""
    changed = set()
    for path, body in diff_sections(patch).items():
        old = new = 0
        active = False
        for line in body.split(b"\n"):
            if line.startswith(b"diff --git "):
                active = False
            header = re.match(rb"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if header:
                old, new = map(int, header.groups())
                active = True
            elif active and line.startswith(b"-"):
                changed.add((path, old, "LEFT"))
                old += 1
            elif active and line.startswith(b"+"):
                changed.add((path, new, "RIGHT"))
                new += 1
            elif active and line.startswith(b" "):
                old += 1
                new += 1
    return changed


def _anchor(evidence: list[str], changed: set[Anchor]) -> Anchor | None:
    """Require one exact path and line reference.

    Default to the reviewed right side.
    """
    anchors = set()
    for item in evidence:
        match = re.fullmatch(r"(.+?)(?::|#L)([1-9][0-9]*)(?: (LEFT|RIGHT))?", item.strip().strip(chr(96)))
        if match:
            anchors.add((match[1], int(match[2]), match[3] or "RIGHT"))
    if len(anchors) == 1 and anchors <= changed:
        return anchors.pop()
    return None


def _normalized(body: str) -> str:
    """Compare rendered messages without spacing differences."""
    return " ".join(body.split())


def build_draft(run: Path, result: dict[str, Any], discussion: Path) -> dict[str, Any]:
    """Map consolidated findings to a local preview while preserving distinct same-line issues."""
    metadata = result["metadata"]
    pr = json.loads((run / "pr.json").read_bytes())
    if pr["state"] != "OPEN" or pr["headRefOid"] != metadata["reviewed_commit_sha"]:
        raise ValueError("stale PR review")
    summary = json.loads((discussion / "online-review-summary.json").read_bytes())
    held = (
        summary["review_threads_status"] != "available"
        or summary.get("limited_data")
        or bool(metadata.get("operational_blockers"))
    )
    changed = _changed_lines((run / "diff.patch").read_bytes())
    known = set()
    for thread in json.loads((discussion / "review-threads.json").read_bytes()):
        location = (thread["path"], thread["line"], thread["diffSide"])
        for message in thread["comments"]["nodes"]:
            known.add((location, _normalized(message["body"])))
    bodies = {
        _normalized(review.get("body") or "")
        for filename in ("comments.json", "reviews.json")
        for review in json.loads((discussion / filename).read_bytes())
    }
    # Fresh evidence can move feedback from a summary to an inline location.
    # Check posted bodies against every finding before choosing its placement.
    items = []
    for finding in metadata["review_findings"]:
        text = f"**{finding['title']}**\n\n{finding['summary']}\n\n{finding['required_change']}"
        items.append((_normalized(text), text, finding["evidence"]))
    messages = dict.fromkeys(key for key, _, _ in items)
    # Each prior draft can contain a different ordered subset. Match against the
    # original inventory before removing individual replies, and require the whole
    # message to be accounted for so quoted fragments still trigger inspection.
    covered = set()
    for body in bodies:
        if body in messages:
            covered.add(body)
            continue
        # A shorter recommendation may prefix a longer one. Keep each possible
        # paragraph boundary until an exact ordered match reaches the end.
        message = body + " "
        prefixes: dict[int, tuple[str, ...]] = {0: ()}
        for key in messages:
            paragraph = key + " "
            for start, matched in tuple(prefixes.items()):
                if message.startswith(paragraph, start):
                    prefixes[start + len(paragraph)] = (*matched, key)
        covered.update(prefixes.get(len(message), ()))
    comments = []
    paragraphs = {}
    for key, text, evidence in items:
        if key in covered or key in paragraphs:
            continue
        anchor = _anchor(evidence, changed)
        if anchor and (anchor, key) in known:
            continue
        if any(key in body for body in bodies):
            held = True
        if anchor:
            path, line, side = anchor
            comments.append(dict(path=path, line=line, side=side, body=text))
            known.add((anchor, key))
        else:
            paragraphs[key] = text
    status = "held" if held else ("draft" if comments or paragraphs else "no-reply")
    return dict(
        schema_version=1,
        status=status,
        event="COMMENT",
        commit_id=pr["headRefOid"],
        body="\n\n".join(paragraphs.values()),
        comments=comments,
    )
