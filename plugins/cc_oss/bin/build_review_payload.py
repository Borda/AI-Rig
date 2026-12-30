#!/usr/bin/env python
"""Turn a drafted contributor reply into one GitHub pull request review with inline comments.

Purpose: Let ``--reply`` of ``/oss:review`` and ``/oss:analyse`` place each finding on its own line of the diff instead
of in one table. GitHub rejects a whole review when a single comment points at a line outside the diff, so every
location is checked first.
Scope: Read the draft, the PR diff and the reviewed commit, and write one JSON file; never contact GitHub. The event is
always ``COMMENT``, so posting it neither approves the PR nor requests changes. A finding becomes an inline comment
only when its line (or its whole range, within one hunk) is on the new side of the diff and the PR head is still the
reviewed commit. Every other finding stays in the review body as a list item, so none is lost. Every findings table of
the draft is read, however its header is spelled and whatever stands between its rows.
Usage: ``python build_review_payload.py --reply DRAFT [--diff DIFF] --head SHA (--report REPORT | --reviewed SHA)
--out FILE [--no-inline]``.
Outputs: The payload file, then ``INLINE=<n>``, ``IN_BODY=<n>`` and, when no inline comment is possible,
``INLINE_OFF=<reason>``. A reviewed commit that is unknown or no longer the PR head is reported for a draft without
findings too, because its summary is then attached to a commit nobody read. Text below the first findings table and a
``Confidence`` section of the drafting agent are never posted; ``NOT_POSTED_LINES=<n>`` counts their lines.
Failure: Exit 1 with a reason and no payload, an earlier one at ``--out`` included, when an input is unreadable, the
draft has no summary text, its summary holds a table, or a table row below the first findings header cannot be read as a
finding. Invalid CLI arguments exit 2. Used by:
``skills/review/modes/reply.md``, ``skills/analyse/modes/reply.md`` and ``skills/_shared/reply-review-posting.md``.

Examples:
    python build_review_payload.py --reply reply.md --diff pr.diff --head abc --report report.md --out review.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

#: Column names of the draft's findings table, compared without case and emphasis.
_COLUMNS = ("importance", "confidence", "file", "line", "comment")
#: Section labels that the draft format prescribes, without case and punctuation. They organise the draft and mean
#: nothing to a contributor. Any other line that starts with these words is text and is posted.
_PART_LABELS = frozenset({"part 1", "part 1 reply summary", "part 2", "part 2 inline suggestions"})
#: Start of the drafting agent's own score. Prose such as "Confidence intervals look right" does not match.
_CONFIDENCE = re.compile(r"^(?:#+\s*)?[*_]*Confidence[*_]*\s*(?:[:(\u2013\u2014\d-].*)?$", re.IGNORECASE)
_LINE_CELL = re.compile(r"^L?([1-9][0-9]*)(?:\s*[-\u2013]\s*L?([1-9][0-9]*))?$")
_HUNK = re.compile(r"^@@ -[0-9]+(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@")
_REPORT_SHA = re.compile(r"Commit SHA:\s*`?([0-9a-f]{40})`?")


@dataclass(frozen=True)
class Finding:
    """One row of the draft's findings table."""

    file: str
    line: str
    comment: str


def _read_text(path: Path, errors: str = "strict") -> str:
    """Read a UTF-8 file without turning a bare carriage return into a line end, as text mode would."""
    return path.read_bytes().decode("utf-8", errors)


def _is_part_label(line: str) -> bool:
    """Tell whether a line is nothing but a section label of the draft format."""
    return re.sub(r"[\W_]+", " ", line).strip().casefold() in _PART_LABELS


def _header_cells(line: str) -> tuple[str, ...]:
    """Return a table line's cells without case, emphasis and outer pipes; one cell for a line that is no table."""
    return tuple(cell.strip(" \t*_`").casefold() for cell in line.strip().strip("|").split("|"))


def _is_rule(line: str) -> bool:
    """Tell whether a line is the ``|---|---|`` rule below a table header."""
    return "|" in line and "-" in line and not line.strip("|:- \t")


def _is_row(line: str, above: str) -> bool:
    """Tell whether a stripped line belongs to a table, given the line above it.

    The end of a row broken over two lines counts, and so does a full row without outer pipes inside a table.
    """
    return line.startswith("|") or line.endswith("|") or (line.count("|") >= len(_COLUMNS) - 1 and "|" in above)


def _read_row(row: str) -> Finding:
    """Read one table row as a finding, or raise ``ValueError`` when it has no comment."""
    # Only the last column may hold a pipe, so everything after the fourth cell belongs to the comment.
    cells = re.split(r"(?<!\\)\|", row.removeprefix("|"), maxsplit=4)
    comment = cells[4].strip().removesuffix("|").strip() if len(cells) == len(_COLUMNS) else ""
    if not comment:
        raise ValueError(f"unreadable findings row: {row[:120]}")
    file, line = (cell.strip().strip("`").strip() for cell in cells[2:4])
    return Finding(file, line, comment.replace("\\|", "|"))


def _read_summary(lines: list[str]) -> str:
    """Return the text above the findings without section labels, or raise ``ValueError`` when it cannot be posted."""
    if any("|" in line and _header_cells(line)[0] == _COLUMNS[0] for line in lines):
        raise ValueError("the findings table has unexpected columns")
    if any(_is_rule(line) for line in lines):
        raise ValueError("the summary holds a table that is no findings table")
    summary = "\n".join(line for line in lines if not _is_part_label(line)).strip()
    # A horizontal rule left between the summary and the next section separates nothing once that section is gone.
    summary = re.sub(r"(?:(?:^|\n)\s*(?:---+|\*\*\*+)\s*)+$", "", summary).strip()
    if not summary:
        raise ValueError("the draft has no summary text")
    return summary


def _read_findings(lines: list[str]) -> tuple[list[Finding], int]:
    """Read every findings table from the first header on, and count the text lines that are no table.

    A row that cannot be read raises ``ValueError``: skipping it would drop a finding without notice.
    """
    findings: list[Finding] = []
    other = 0
    for index, line in enumerate(lines):
        row = line.strip()
        if not row or not row.strip("|:- \t") or _header_cells(row) == _COLUMNS:
            continue
        if not _is_row(row, lines[index - 1]):
            other += 1
            continue
        if any(_is_rule(below) for below in lines[index + 1 : index + 2]):
            raise ValueError(f"a table below the findings has other columns: {row[:120]}")
        findings.append(_read_row(row))
    if lines and not findings:
        raise ValueError("the findings table has no rows")
    return findings, other


def parse_draft(text: str) -> tuple[str, list[Finding], int]:
    """Split a draft into its summary, its findings and the number of text lines that are not posted.

    Args:
        text: Full text of the drafted reply.

    Returns:
        The summary without section labels, the findings of every table in draft order, and the count of non-blank
        lines left out: a ``Confidence`` section and any text below the first findings table.

    Raises:
        ValueError: The draft has no summary, its summary holds a table, or a findings table has no or an unreadable
            row.

    Examples:
        >>> parse_draft("Nice fix.\\n")
        ('Nice fix.', [], 0)
        >>> parse_draft("Nice fix.\\n\\n## Confidence\\n**Score**: 0.9\\n")
        ('Nice fix.', [], 2)
    """
    # str.splitlines() would also split at characters inside a comment, such as U+2028 in quoted log text.
    lines = text.replace("\r\n", "\n").split("\n")
    table = next((i for i, line in enumerate(lines) if _header_cells(line) == _COLUMNS), len(lines))
    stop = next((i for i, line in enumerate(lines[:table]) if _CONFIDENCE.match(line.strip())), table)
    summary = _read_summary(lines[:stop])
    findings, other = _read_findings(lines[table:])
    return summary, findings, other + sum(1 for line in lines[stop:table] if line.strip())


def report_commit(report: str) -> str | None:
    """Return the full commit that a report's header names, or None when it names none.

    Only the ``---`` block that opens the report counts: the text below it may quote such a line from a third party.

    Args:
        report: Full text of the saved report.

    Returns:
        The 40-character commit, or None when the header is missing, unclosed, or does not name exactly one.

    Examples:
        >>> report_commit("---\\nCommit SHA:  " + "a" * 40 + "\\n---\\n") == "a" * 40
        True
        >>> report_commit("---\\nCommit SHA:  unavailable\\n---\\nCommit SHA: " + "a" * 40) is None
        True
    """
    lines = [line.strip() for line in report.split("\n")]
    if lines[0] != "---" or "---" not in lines[1:]:
        return None
    header = lines[1 : lines.index("---", 1)]
    commits = [match.group(1) for match in map(_REPORT_SHA.fullmatch, header) if match]
    return commits[0] if len(commits) == 1 else None


def commentable_hunks(diff: str) -> dict[str, list[range]]:
    """Map each file to the new-side line ranges that its diff hunks show.

    Args:
        diff: Unified diff of the pull request.

    Returns:
        One range per hunk with new-side lines, keyed by the file's path in the PR head. Deleted files are absent.

    Examples:
        >>> commentable_hunks("--- a/x.py\\n+++ b/x.py\\n@@ -1 +4,2 @@\\n-a\\n+b\\n+c\\n")
        {'x.py': [range(4, 6)]}
    """
    hunks: dict[str, list[range]] = {}
    path = ""
    old_left = new_left = 0
    for line in diff.split("\n"):
        # The counts say which lines are file content, so an added line reading "++ b/other" is no file header.
        if old_left > 0 or new_left > 0:
            old_left -= line[:1] not in ("+", "\\")
            new_left -= line[:1] not in ("-", "\\")
            continue
        if line.startswith("+++ "):
            target = line[4:].rstrip("\r").rstrip("\t")
            path = target[2:] if target.startswith("b/") else ""
        elif match := _HUNK.match(line):
            old_left = int(match.group(1) or 1)
            new_left = int(match.group(3) or 1)
            first = int(match.group(2))
            if path and new_left:
                hunks.setdefault(path, []).append(range(first, first + new_left))
    return hunks


def inline_comment(finding: Finding, hunks: dict[str, list[range]]) -> dict[str, object] | None:
    """Return the GitHub review comment for a finding, or None when its location is outside the diff.

    Args:
        finding: The finding to place.
        hunks: Commentable ranges from ``commentable_hunks``.

    Returns:
        A comment object for the reviews endpoint, or None.

    Examples:
        >>> inline_comment(Finding("x.py", "4-5", "Rename."), {"x.py": [range(4, 6)]})["start_line"]
        4
        >>> inline_comment(Finding("x.py", "9", "Rename."), {"x.py": [range(4, 6)]}) is None
        True
    """
    match = _LINE_CELL.match(finding.line)
    if not match:
        return None
    first = int(match.group(1))
    last = int(match.group(2) or first)
    if last < first or not any(first in hunk and last in hunk for hunk in hunks.get(finding.file, [])):
        return None
    comment: dict[str, object] = {"path": finding.file, "line": last, "side": "RIGHT", "body": finding.comment}
    if last > first:
        comment.update(start_line=first, start_side="RIGHT")
    return comment


def build_payload(
    summary: str, findings: list[Finding], hunks: dict[str, list[range]], head: str, reviewed: str | None
) -> dict[str, object]:
    """Assemble the request body for GitHub's "create a review" endpoint.

    Args:
        summary: Text that opens the review body.
        findings: All findings, in posting order.
        hunks: Commentable ranges; empty to keep every finding in the body.
        head: Commit the review is attached to.
        reviewed: Commit the findings were written against, or None when unknown.

    Returns:
        The payload, with every finding either in ``comments`` or listed in ``body``.
    """
    comments: list[dict[str, object]] = []
    listed: list[str] = []
    for finding in findings:
        comment = inline_comment(finding, hunks)
        if comment:
            comments.append(comment)
        else:
            location = f"{finding.file}:{finding.line}" if finding.line.strip("-\u2013\u2014 ") else finding.file
            listed.append(f"- `{location}`: {finding.comment}")
    body = summary
    if listed:
        origin = "" if reviewed == head else f" (written for commit {reviewed}; line numbers may be out of date)"
        if reviewed is None:
            origin = " (line numbers may be out of date)"
        intro = "A few more notes" if comments else "Notes by location"
        body += f"\n\n{intro}{origin}:\n\n" + "\n".join(listed)
    return {"commit_id": head, "event": "COMMENT", "body": body, "comments": comments}


def _why_no_inline(reviewed: str | None, head: str, *, requested: bool, has_diff: bool) -> str:
    """Name the reason why no finding may go on a diff line, or return an empty text when findings may."""
    if reviewed is None:
        return "the reviewed commit is unknown"
    if reviewed != head:
        return "the PR head moved since the review"
    if requested:
        return "requested"
    return "" if has_diff else "the PR diff is unavailable"


def main(argv: list[str] | None = None) -> int:
    """Write the review payload and print how many findings are inline.

    Args:
        argv: Command-line arguments, or None to read the process arguments.

    Returns:
        Zero after writing the payload, one when an input cannot be used.
    """
    for stream in (sys.stdout, sys.stderr):
        # A Windows pipe takes the console code page, and a reader that expects UTF-8 then gets nothing at all.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    parser = argparse.ArgumentParser(description="Build one GitHub PR review with inline comments from a reply draft.")
    parser.add_argument("--reply", type=Path, required=True, help="drafted contributor reply")
    parser.add_argument("--diff", type=Path, help="unified diff of the PR; empty or absent means unavailable")
    parser.add_argument("--head", required=True, help="current head commit of the PR")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--report", type=Path, help="review report naming the reviewed commit")
    source.add_argument("--reviewed", help="commit the draft's line numbers refer to; empty when unknown")
    parser.add_argument("--out", type=Path, required=True, help="payload file to write")
    parser.add_argument("--no-inline", action="store_true", help="keep every finding in the review body")
    args = parser.parse_args(argv)
    try:
        # A payload left by an earlier build must not look like the result of this one.
        args.out.unlink(missing_ok=True)
        summary, findings, not_posted = parse_draft(_read_text(args.reply))
        hunks = commentable_hunks(_read_text(args.diff, "replace")) if args.diff else {}
        reviewed = report_commit(_read_text(args.report, "replace")) if args.report else args.reviewed or None
    except (OSError, ValueError) as error:
        print(f"! BLOCKED — review payload not built: {error}", file=sys.stderr)
        return 1
    reason = _why_no_inline(reviewed, args.head, requested=args.no_inline, has_diff=bool(hunks))
    payload = build_payload(summary, findings, {} if reason else hunks, args.head, reviewed)
    try:
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        with args.out.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
    except OSError as error:
        print(f"! BLOCKED — review payload not written: {error}", file=sys.stderr)
        return 1
    inline = len(payload["comments"])  # type: ignore[arg-type]
    print(f"INLINE={inline}")
    print(f"IN_BODY={len(findings) - inline}")
    if reason and (findings or reviewed != args.head):
        print(f"INLINE_OFF={reason}")
    if not_posted:
        print(f"NOT_POSTED_LINES={not_posted}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
