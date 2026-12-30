"""Verify that a drafted contributor reply becomes one GitHub review with its findings on the right diff lines."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import _fence_harness
import pytest
from _fence_harness import REVIEW_MODES, SESSION, FenceHarness, fence_containing, needs_shell_tools

_SCRIPT = Path(__file__).resolve().parents[2] / "bin/build_review_payload.py"
_POSTING = REVIEW_MODES.parents[1] / "_shared/reply-review-posting.md"
_ANALYSE = REVIEW_MODES.parents[1] / "analyse/modes/reply.md"
_THREAD = _ANALYSE.with_name("thread.md")
_ZSH = shutil.which("zsh")
_HEAD = "a" * 40
_OTHER = "b" * 40
_TABLE = "| Importance | Confidence | File | Line | Comment |\n|---|---|---|---|---|\n"
#: A draft that builds as it is, for cases that append something unreadable to it.
_READABLE = f"Nice.\n\n{_TABLE}| high | 0.9 | src/app.py | 10 | Guard it. |\n"
#: ``src/app.py`` shows new-side lines 10-13 and 40-41; ``gone.py`` is deleted.
_DIFF = """\
diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -10,3 +10,4 @@ def run():
 first
-second
+++ b/decoy.py
+third
 fourth
@@ -38 +40,2 @@
-old
+new
+newer
\\ No newline at end of file
diff --git a/gone.py b/gone.py
--- a/gone.py
+++ /dev/null
@@ -1,2 +0,0 @@
-one
-two
"""


def _build(
    tmp_path: Path, draft: str, *extra: str, reviewed: str = _HEAD, diff: str = _DIFF, report: str = ""
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run the script on ``draft`` and return its result with the payload path."""
    report = report or f"---\nCommit SHA:  {reviewed}\n---\n"
    files = {"reply.md": draft, "pr.diff": diff, "report.md": report}
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8", newline="\n")
    out = tmp_path / "review.json"
    command = [sys.executable, "-I", str(_SCRIPT), "--head", _HEAD, "--out", str(out)]
    command += ["--reply", str(tmp_path / "reply.md"), "--diff", str(tmp_path / "pr.diff")]
    command += ["--report", str(tmp_path / "report.md"), *extra]
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False), out


def _payload(tmp_path: Path, draft: str, *extra: str, **inputs: str) -> dict:
    """Build a payload that must succeed and return it."""
    result, out = _build(tmp_path, draft, *extra, **inputs)
    assert result.returncode == 0, result.stderr
    return json.loads(out.read_text(encoding="utf-8"))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param("10", {"line": 10}, id="context-line"),
        pytest.param("L41", {"line": 41}, id="last-added-line"),
        pytest.param("11-13", {"line": 13, "start_line": 11, "start_side": "RIGHT"}, id="range-in-one-hunk"),
    ],
)
def test_finding_on_a_diff_line_becomes_an_inline_comment(tmp_path: Path, line: str, expected: dict) -> None:
    """A finding inside a hunk is placed on its line and leaves the review body."""
    payload = _payload(
        tmp_path, f"@dev nice split.\n\n{_TABLE}| high | 0.9 | `src/app.py` | {line} | Guard `a \\| b`. |\n"
    )
    assert payload["comments"] == [{"path": "src/app.py", "side": "RIGHT", "body": "Guard `a | b`.", **expected}]
    assert (payload["event"], payload["commit_id"], payload["body"]) == ("COMMENT", _HEAD, "@dev nice split.")


@pytest.mark.integration
@pytest.mark.parametrize(
    ("file", "line"),
    [
        pytest.param("src/app.py", "14", id="after-the-hunk"),
        pytest.param("src/app.py", "13-40", id="range-across-hunks"),
        pytest.param("src/app.py", "13-11", id="reversed-range"),
        pytest.param("src/app.py", "10, 12", id="line-list"),
        pytest.param("decoy.py", "10", id="added-text-that-looks-like-a-file-header"),
        pytest.param("gone.py", "1", id="deleted-file"),
        pytest.param("src/other.py", "10", id="file-outside-the-diff"),
    ],
)
def test_finding_outside_the_diff_stays_in_the_body(tmp_path: Path, file: str, line: str) -> None:
    """One location outside the diff makes GitHub reject the whole review, so such a finding is listed instead."""
    payload = _payload(tmp_path, f"Nice split.\n\n{_TABLE}| low | 0.7 | `{file}` | {line} | Rename this. |\n")
    assert payload["comments"] == []
    assert f"- `{file}:{line}`: Rename this." in payload["body"]
    assert "Importance" not in payload["body"]


@pytest.mark.integration
def test_finding_without_line_names_only_its_file(tmp_path: Path) -> None:
    """A located item with no diff line still reaches the contributor, without an invented line number."""
    payload = _payload(tmp_path, f"Nice.\n\n{_TABLE}| low | 0.9 | src/other.py | - | Split this file. |\n")
    assert "- `src/other.py`: Split this file." in payload["body"].splitlines()


@pytest.mark.integration
@pytest.mark.parametrize(
    "between",
    [
        pytest.param("\n", id="blank-line"),
        pytest.param(f"\n{_TABLE}", id="second-table"),
        pytest.param("\n" + _TABLE.lower(), id="lower-case-header"),
        pytest.param("\n" + _TABLE.replace(" Importance ", " **Importance** "), id="bold-header"),
        pytest.param("\nPraise:\n\n", id="text-line"),
    ],
)
def test_rows_after_gap_are_still_findings(tmp_path: Path, between: str) -> None:
    """A draft that splits its table keeps every finding, and no header is mistaken for one."""
    first = "| high | 0.9 | src/app.py | 10 | Guard it. |\n"
    draft = f"Nice.\n\n{_TABLE}{first}{between}| praise | 0.9 | src/app.py | 11 | Good name. |\n"
    payload = _payload(tmp_path, draft)
    assert [comment["body"] for comment in payload["comments"]] == ["Guard it.", "Good name."]
    assert payload["body"] == "Nice."


@pytest.mark.integration
@pytest.mark.parametrize(
    "header",
    [
        pytest.param("| importance | confidence | file | line | comment |", id="lower-case"),
        pytest.param("| **Importance** | **Confidence** | **File** | **Line** | **Comment** |", id="bold"),
        pytest.param("Importance | Confidence | File | Line | Comment", id="no-outer-pipes"),
    ],
)
def test_header_spelling_never_posts_raw_table(tmp_path: Path, header: str) -> None:
    """The table is a draft format, so its header is recognised in every spelling Markdown renders the same."""
    row = "| high | 0.9 | src/app.py | 10 | Guard it. |\n"
    payload = _payload(tmp_path, f"Nice.\n\n{header}\n|---|---|---|---|---|\n{row}")
    assert (payload["body"], len(payload["comments"])) == ("Nice.", 1)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("extra", "inputs", "reason", "intro"),
    [
        pytest.param(
            [],
            {"reviewed": _OTHER},
            "the PR head moved since the review",
            f"Notes by location (written for commit {_OTHER}; line numbers may be out of date):",
            id="head-moved",
        ),
        pytest.param(
            [],
            {"reviewed": "unavailable"},
            "the reviewed commit is unknown",
            "Notes by location (line numbers may be out of date):",
            id="unknown-commit",
        ),
        pytest.param([], {"diff": ""}, "the PR diff is unavailable", "Notes by location:", id="no-diff"),
        pytest.param(["--no-inline"], {}, "requested", "Notes by location:", id="requested"),
    ],
)
def test_no_inline_comment_when_line_numbers_cannot_be_trusted(
    tmp_path: Path, extra: list[str], inputs: dict[str, str], reason: str, intro: str
) -> None:
    """Line numbers from another commit would land on the wrong code, so every finding goes to the body."""
    result, out = _build(
        tmp_path, f"Nice.\n\n{_TABLE}| high | 0.9 | `src/app.py` | 10 | Guard it. |\n", *extra, **inputs
    )
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert result.stdout.splitlines() == ["INLINE=0", "IN_BODY=1", f"INLINE_OFF={reason}"]
    assert payload["comments"] == []
    assert payload["body"].splitlines()[2:] == [intro, "", "- `src/app.py:10`: Guard it."]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("extra", "inputs", "notice"),
    [
        pytest.param([], {}, [], id="reviewed-head"),
        pytest.param([], {"reviewed": _OTHER}, ["INLINE_OFF=the PR head moved since the review"], id="head-moved"),
        pytest.param(
            [], {"reviewed": "unavailable"}, ["INLINE_OFF=the reviewed commit is unknown"], id="unknown-commit"
        ),
        pytest.param([], {"diff": ""}, [], id="no-diff"),
        pytest.param(["--no-inline"], {}, [], id="requested"),
    ],
)
def test_approving_reply_reports_commit_nobody_read(
    tmp_path: Path, extra: list[str], inputs: dict[str, str], notice: list[str]
) -> None:
    """Praise without findings lands on the PR head too, so the user learns when another commit was read.

    A missing diff or a requested plain review moves nothing in such a reply, so neither is reported.
    """
    result, _ = _build(tmp_path, "LGTM, thanks @dev.\n", *extra, **inputs)
    assert result.stdout.splitlines() == ["INLINE=0", "IN_BODY=0", *notice]


@pytest.mark.integration
@pytest.mark.parametrize(
    "report",
    [
        pytest.param(f"---\nCommit SHA:  unavailable\n---\n\nCommit SHA: {_HEAD}\n", id="quoted-below-header"),
        pytest.param(f"# Review\n\nCommit SHA: {_HEAD}\n", id="no-header"),
        pytest.param(f"---\nTitle: x\n\nCommit SHA: {_HEAD}\n", id="unclosed-header"),
        pytest.param(f"---\nCommit SHA: {_HEAD}\nCommit SHA: {_OTHER}\n---\n", id="two-commits"),
        pytest.param(f"---\nCommit SHA: {_HEAD[:12]}\n---\n", id="abbreviated"),
        pytest.param(f"---\nCommit SHA: {_HEAD} or later\n---\n", id="text-after-commit"),
    ],
)
def test_reviewed_commit_comes_only_from_report_header(tmp_path: Path, report: str) -> None:
    """A report quotes text of third parties, so a commit named below its header proves nothing."""
    result, _ = _build(tmp_path, _READABLE, report=report)
    assert "INLINE_OFF=the reviewed commit is unknown" in result.stdout.splitlines()


@pytest.mark.integration
@pytest.mark.parametrize("mark", [pytest.param("\u2028", id="line-separator"), pytest.param("\r", id="lone-return")])
def test_only_newline_ends_draft_row(tmp_path: Path, mark: str) -> None:
    """Log text quoted in a comment stays in that comment and never becomes a finding on another line."""
    log = f"Logged x{mark}WARN|worker|src/app.py|11|timeout"
    payload = _payload(tmp_path, f"Nice.\n\n{_TABLE}| high | 0.9 | src/app.py | 10 | {log} |\n")
    assert [(comment["line"], comment["body"]) for comment in payload["comments"]] == [(10, log)]


@pytest.mark.integration
def test_windows_line_endings_give_same_review(tmp_path: Path) -> None:
    """A draft written with CRLF posts the same text as one written with LF."""
    draft = f"## Part 1\n\nNice.\n\nThanks.\n\n{_TABLE}| high | 0.9 | src/app.py | 10 | Guard it. |\n"
    assert _payload(tmp_path, draft.replace("\n", "\r\n")) == _payload(tmp_path, draft)


@pytest.mark.integration
def test_lone_return_in_diff_keeps_line_count(tmp_path: Path) -> None:
    """A changed line holding a bare carriage return is one line, so later hunks stay with their own file."""
    diff = (
        "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1,3 @@\n-a\n+b\rc\n+d\n+++ b/decoy.py\n"
        "@@ -10 +12,2 @@\n-x\n+y\n+z\n"
    )
    payload = _payload(tmp_path, f"Nice.\n\n{_TABLE}| high | 0.9 | src/app.py | 12 | Guard it. |\n", diff=diff)
    assert [comment["line"] for comment in payload["comments"]] == [12]


@pytest.mark.integration
def test_draft_labels_and_trailing_notes_are_not_posted(tmp_path: Path) -> None:
    """Section labels and text after the table are for the maintainer, and the skipped text is counted."""
    draft = (
        "## Part 1 — Reply summary\n\nNice split.\n\n---\n\n**Part 2 — Inline suggestions**\n\n"
        f"{_TABLE}| high | 0.9 | `src/app.py` | 10 | Guard it. |\n\n## Confidence\n**Score**: 0.9\n"
    )
    result, out = _build(tmp_path, draft)
    assert json.loads(out.read_text(encoding="utf-8"))["body"] == "Nice split."
    assert result.stdout.splitlines() == ["INLINE=1", "IN_BODY=0", "NOT_POSTED_LINES=2"]


@pytest.mark.integration
@pytest.mark.parametrize(
    "heading",
    [
        pytest.param("## Confidence", id="heading"),
        pytest.param("**Confidence**", id="bold"),
        pytest.param("**Confidence:** 0.6", id="bold-with-score"),
        pytest.param("### confidence: 0.6", id="lower-case-with-score"),
    ],
)
def test_confidence_section_is_not_posted_without_table(tmp_path: Path, heading: str) -> None:
    """An approving reply has no table to end it, so the drafting agent's own score ends the summary instead."""
    draft = f"LGTM, thanks.\n\n---\n\n{heading}\n\n**Score**: 0.6\n\n- (-0.40) CI not read\n"
    result, out = _build(tmp_path, draft)
    assert json.loads(out.read_text(encoding="utf-8"))["body"] == "LGTM, thanks."
    assert result.stdout.splitlines() == ["INLINE=0", "IN_BODY=0", "NOT_POSTED_LINES=3"]


@pytest.mark.integration
def test_findings_below_confidence_section_are_posted(tmp_path: Path) -> None:
    """A misplaced score is skipped and counted, while the table under it still counts as findings."""
    row = "| high | 0.9 | src/app.py | 10 | Guard it. |\n"
    result, out = _build(tmp_path, f"Nice.\n\n## Confidence\n\n**Score**: 0.6\n\n{_TABLE}{row}")
    assert json.loads(out.read_text(encoding="utf-8"))["body"] == "Nice."
    assert result.stdout.splitlines() == ["INLINE=1", "IN_BODY=0", "NOT_POSTED_LINES=2"]


@pytest.mark.integration
@pytest.mark.parametrize(
    "sentence",
    [
        "Part 1 of the split reads well.",
        "Part 2 still needs a test.",
        "**Part 1** of the split reads well.",
        "Part 2: still needs a test.",
        "Part 2: still needs a test",
        "**Part 1 crashes on empty input.**",
        "### Part 1 of the split drops errors",
        "Confidence intervals look right.",
    ],
)
def test_sentence_that_resembles_label_is_posted(tmp_path: Path, sentence: str) -> None:
    """Only draft labels are dropped, never a sentence that starts with the same words."""
    assert _payload(tmp_path, f"Nice.\n\n{sentence}\n")["body"] == f"Nice.\n\n{sentence}"


@pytest.mark.integration
@pytest.mark.parametrize(
    "label",
    [
        pytest.param("## Part 1 — Reply summary", id="heading"),
        pytest.param("**Part 1 — Reply summary**", id="bold"),
        pytest.param("**Part 1** — Reply summary", id="bold-number"),
        pytest.param("Part 1: Reply summary", id="colon"),
        pytest.param("Part 1", id="number-only"),
    ],
)
def test_section_label_is_not_posted(tmp_path: Path, label: str) -> None:
    """Labels organise the draft and mean nothing to a contributor."""
    assert _payload(tmp_path, f"{label}\n\nNice split.\n")["body"] == "Nice split."


@pytest.mark.integration
def test_approving_reply_without_findings_is_a_plain_review(tmp_path: Path) -> None:
    """A reply with no located finding still posts its summary."""
    payload = _payload(tmp_path, "LGTM, thanks @dev.\n")
    assert (payload["body"], payload["comments"]) == ("LGTM, thanks @dev.", [])


@pytest.mark.integration
@pytest.mark.parametrize(
    ("draft", "message"),
    [
        pytest.param(_TABLE + "| high | 0.9 | a.py | 1 | Fix. |\n", "no summary text", id="no-summary"),
        pytest.param("Nice.\n\n" + _TABLE, "no rows", id="empty-table"),
        pytest.param("Nice.\n\n| Importance | File | Comment |\n", "unexpected columns", id="other-columns"),
        pytest.param("Nice.\n\n" + _TABLE + "| high | a.py | 1 |\n", "unreadable findings row", id="short-row"),
        pytest.param(_READABLE + "\nNotes:\n\n| low | b.py |\n", "unreadable findings row", id="short-row-after-gap"),
        pytest.param(_READABLE + "because of x. |\n", "unreadable findings row", id="wrapped-row"),
        pytest.param(
            _READABLE + "\n| Gap | Why | Cost | Owner | Note |\n|---|---|---|---|---|\n| a | b | c | d | e |\n",
            "other columns",
            id="other-table-below",
        ),
        pytest.param("Nice.\n\n| File | Note |\n|---|---|\n| a.py | Fix. |\n", "holds a table", id="table-in-summary"),
        pytest.param("## Confidence\n\n**Score**: 0.6\n", "no summary text", id="only-confidence"),
    ],
)
def test_unusable_draft_writes_no_payload(tmp_path: Path, draft: str, message: str) -> None:
    """A draft that would lose a finding is refused, and no payload from an earlier build is left to post."""
    (tmp_path / "review.json").write_text('{"body": "earlier"}\n', encoding="utf-8")
    result, out = _build(tmp_path, draft)
    assert result.returncode == 1
    assert message in result.stderr
    assert not out.exists()


def test_refusal_stays_utf8_on_legacy_code_page(tmp_path: Path) -> None:
    """The reason reaches its reader as UTF-8 where a pipe would take a code page, as on Windows."""
    reply = tmp_path / "reply.md"
    reply.write_text("## Confidence\n", encoding="utf-8")
    command = [sys.executable, str(_SCRIPT), "--reply", str(reply), "--head", _HEAD, "--reviewed", _HEAD]
    command += ["--out", str(tmp_path / "review.json")]

    result = subprocess.run(command, capture_output=True, check=False, env={**os.environ, "PYTHONIOENCODING": "cp1252"})

    assert "BLOCKED — review payload not built" in result.stderr.decode("utf-8")


_GH = """#!/usr/bin/env bash
case "$1 $2" in
    "pr diff") [ -z "$GH_NO_DIFF" ] || exit 1; cat "$GH_DIFF" ;;
    "pr view") if [ "${*: -1}" = .headRefOid ]; then echo "$GH_HEAD"; exit; fi
        printf '{"headRefOid":"%s","url":"https://github.com/o/r/pull/17"}\\n' "$GH_HEAD" ;;
    *) echo "unexpected gh call: $*" >&2; exit 9 ;;
esac
"""

#: Answers ``gh pr view <N> --json <fields>`` with the requested fields only, as the real command does.
_GH_FIELDS = """#!/usr/bin/env bash
jq -nc --arg fields "$5" '{headRefOid: "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", title: "Fix"} | with_entries(select(.key | IN($fields | split(",")[])))'
"""


@pytest.fixture
def posted_reply(tmp_path: Path) -> FenceHarness:
    """Prepare a promoted reply for PR 17 with one finding inside and one outside the diff."""
    harness = FenceHarness(tmp_path, crlf_jq=True)
    shutil.copy2(_SCRIPT, harness.root / "bin")
    harness.stub("render_plugin_root.py", "")
    gh = tmp_path / "shims" / "gh"
    gh.write_text(_GH, encoding="utf-8", newline="\n")
    gh.chmod(0o755)
    name = "output-reply-17-2030-07-12.md"
    run_dir = tmp_path / ".temp" / "reply-run-abc"
    run_dir.mkdir(parents=True)
    rows = "| high | 0.9 | `src/app.py` | 10 | Guard it. |\n| low | 0.7 | `src/app.py` | 99 | Rename it. |\n"
    for draft in (tmp_path / ".temp" / name, run_dir / f"attempt-1--{name}"):
        draft.write_text(f"Nice.\n\n{_TABLE}{rows}", encoding="utf-8", newline="\n")
    (tmp_path / "pr-17.diff").write_text(_DIFF, encoding="utf-8", newline="\n")
    report = tmp_path / "report" / "review-report.md"
    report.parent.mkdir()
    report.write_text(f"---\nCommit SHA:  {_HEAD}\n---\n", encoding="utf-8", newline="\n")
    harness.sentinel("oss-review-reply-out", run_dir / name)
    harness.sentinel("oss-review-report-dir", report.parent)
    harness.env.update(GH_DIFF=(tmp_path / "pr-17.diff").as_posix(), GH_HEAD=_HEAD, GH_NO_DIFF="")
    return harness


@needs_shell_tools
@pytest.mark.integration
@pytest.mark.parametrize(
    ("env", "inline"),
    [
        pytest.param({}, 1, id="reviewed-head"),
        pytest.param({"GH_HEAD": _OTHER}, 0, id="head-moved"),
        pytest.param({"GH_NO_DIFF": "1"}, 0, id="diff-unavailable"),
    ],
)
def test_reply_step_builds_review_from_live_pr(
    posted_reply: FenceHarness, tmp_path: Path, env: dict[str, str], inline: int
) -> None:
    """The shipped step writes the payload that the approval question names, without posting anything."""
    posted_reply.env.update(env)
    result = posted_reply.run(fence_containing(REVIEW_MODES / "reply.md", "gh pr diff"), cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PAYLOAD=.temp/output-reply-17-2030-07-12.review.json" in result.stdout.splitlines()
    assert "https://github.com/o/r/pull/17" in result.stdout.splitlines()
    payload = json.loads((tmp_path / ".temp/output-reply-17-2030-07-12.review.json").read_text(encoding="utf-8"))
    assert len(payload["comments"]) == inline
    assert "`src/app.py:99`: Rename it." in payload["body"]


@needs_shell_tools
@pytest.mark.integration
@pytest.mark.skipif(_ZSH is None, reason="zsh is unavailable")
def test_reply_step_finds_pr_number_under_zsh(
    posted_reply: FenceHarness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The macOS Bash tool can run zsh, which leaves Bash's match array empty."""
    monkeypatch.setattr(_fence_harness, "BASH", _ZSH)
    (tmp_path / "shims" / "gh").write_text(
        '#!/usr/bin/env bash\n[ "$3" = 17 ] || exit 9\n' + _GH.split("\n", 1)[1], encoding="utf-8", newline="\n"
    )
    result = posted_reply.run(fence_containing(REVIEW_MODES / "reply.md", "gh pr diff"), cwd=tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "INLINE=1" in result.stdout.splitlines()


@needs_shell_tools
@pytest.mark.integration
def test_reply_step_refuses_draft_of_other_run(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """The published name is shared by every run of the day, so a draft this run did not write is never built."""
    published = tmp_path / ".temp/output-reply-17-2030-07-12.md"
    earlier = f"Earlier.\n\n{_TABLE}| high | 0.9 | src/app.py | 10 | Old finding. |\n"
    published.write_text(earlier, encoding="utf-8", newline="\n")
    refused = posted_reply.run(fence_containing(REVIEW_MODES / "reply.md", "gh pr diff"), cwd=tmp_path)
    assert refused.returncode == 1
    assert "is not the draft of this run" in refused.stdout
    assert not published.with_name(f"{published.stem}.review.json").exists()
    assert published.read_text(encoding="utf-8") == earlier


@needs_shell_tools
@pytest.mark.integration
def test_refused_inline_review_is_rebuilt_without_comments(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """After GitHub refuses a location, the rebuilt review keeps every finding in its body."""
    built = posted_reply.run(fence_containing(REVIEW_MODES / "reply.md", "gh pr diff"), cwd=tmp_path)
    assert built.returncode == 0, built.stdout + built.stderr
    rebuilt = posted_reply.run(fence_containing(_POSTING, "--no-inline"), cwd=tmp_path)
    assert rebuilt.returncode == 0, rebuilt.stdout + rebuilt.stderr
    payload = json.loads((tmp_path / ".temp/output-reply-17-2030-07-12.review.json").read_text(encoding="utf-8"))
    assert (payload["comments"], payload["commit_id"]) == ([], _HEAD)
    assert all(text in payload["body"] for text in ("`src/app.py:10`: Guard it.", "`src/app.py:99`: Rename it."))


def _freeze(harness: FenceHarness, checkout: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run analyse's freeze step for PR 17 and return its result with the draft path it assigns."""
    for name, value in {
        "analyse-clean-args": "17",
        "analyse-today": "2030-07-12",
        "oss-detect-type": "pr",
        "analyse-direct-path-mode": "true",
        "analyse-reply-repo": "o/r",
        "analyse-oss-shared": _POSTING.parent,
        "analyse-report-file": checkout / "report/review-report.md",
    }.items():
        harness.sentinel(name, value)
    frozen = harness.run(fence_containing(_ANALYSE, "_HEAD_BEFORE="), cwd=checkout)
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    (path,) = [line.split(" OUTPUT_PATH=")[1] for line in frozen.stdout.splitlines() if " OUTPUT_PATH=" in line]
    (checkout / path).parent.mkdir(parents=True, exist_ok=True)
    return frozen, checkout / path


def _post(harness: FenceHarness, checkout: Path) -> subprocess.CompletedProcess[str]:
    """Run analyse's payload step."""
    return harness.run(fence_containing(_ANALYSE, "build_review_payload.py"), cwd=checkout)


def _offer_of_new_run(harness: FenceHarness, checkout: Path) -> str:
    """Start an analyse run whose draft leaves its finding in prose, and return the retry line it prints."""
    harness.sentinel("analyse-reply-target", "")
    _, draft = _freeze(harness, checkout)
    draft.write_text("Nice, but src/app.py:10 needs a guard.\n", encoding="utf-8", newline="\n")
    return _post(harness, checkout).stdout.splitlines()[-1]


@needs_shell_tools
@pytest.mark.integration
@pytest.mark.parametrize(
    ("later", "inline"),
    [pytest.param({}, 1, id="same-head"), pytest.param({"GH_HEAD": _OTHER}, 0, id="pushed-while-drafting")],
)
def test_analyse_pr_reply_uses_diff_frozen_before_draft(
    posted_reply: FenceHarness, tmp_path: Path, later: dict[str, str], inline: int
) -> None:
    """Analyse places comments by the diff its draft was written from, and only while that commit is still the head."""
    _, draft = _freeze(posted_reply, tmp_path)
    shutil.copy2(tmp_path / ".temp/output-reply-17-2030-07-12.md", draft)
    posted_reply.env.update(later)
    built = _post(posted_reply, tmp_path)
    assert built.returncode == 0, built.stdout + built.stderr
    payload = json.loads(draft.with_name(f"{draft.stem}.review.json").read_text(encoding="utf-8"))
    assert len(payload["comments"]) == inline
    assert "`src/app.py:99`: Rename it." in payload["body"]


@needs_shell_tools
@pytest.mark.integration
@pytest.mark.parametrize(
    ("report", "frozen", "live", "reason"),
    [
        pytest.param(
            f"---\nCommit SHA: {_HEAD}\n---\n", _OTHER, _OTHER, "the PR head moved since the review", id="older-report"
        ),
        pytest.param(
            f"---\nCommit SHA: {_HEAD}\n---\n", _OTHER, _HEAD, "the PR diff is unavailable", id="diff-of-other-commit"
        ),
        pytest.param("---\nType: PR\n---\n", _HEAD, _HEAD, "the reviewed commit is unknown", id="no-commit-recorded"),
        pytest.param(
            f"---\nCommit SHA: {_HEAD} or later\n---\n",
            _HEAD,
            _HEAD,
            "the reviewed commit is unknown",
            id="text-after-commit",
        ),
        pytest.param(
            f"---\nCommit SHA: unavailable\n---\n\nCommit SHA: {_HEAD}\n",
            _HEAD,
            _HEAD,
            "the reviewed commit is unknown",
            id="commit-quoted-in-thread-text",
        ),
        pytest.param(f"Commit SHA: {_HEAD}\n", _HEAD, _HEAD, "the reviewed commit is unknown", id="no-header"),
    ],
)
def test_analyse_places_comments_only_for_commit_of_report(
    posted_reply: FenceHarness, tmp_path: Path, report: str, frozen: str, live: str, reason: str
) -> None:
    """A saved report can be older than the PR head, so its findings go inline only on the commit it names."""
    (tmp_path / "report/review-report.md").write_text(report, encoding="utf-8", newline="\n")
    posted_reply.env["GH_HEAD"] = frozen
    _, draft = _freeze(posted_reply, tmp_path)
    shutil.copy2(tmp_path / ".temp/output-reply-17-2030-07-12.md", draft)
    posted_reply.env["GH_HEAD"] = live
    built = _post(posted_reply, tmp_path)
    assert built.returncode == 0, built.stdout + built.stderr
    assert {"INLINE=0", "IN_BODY=2", f"INLINE_OFF={reason}"} <= set(built.stdout.splitlines())


@needs_shell_tools
@pytest.mark.integration
def test_analyse_reads_commit_from_report_with_windows_line_endings(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """A report saved with CRLF still ties the reply to the commit in its header."""
    (tmp_path / "report/review-report.md").write_text(
        f"---\r\nCommit SHA:  {_HEAD}\r\n---\r\n", encoding="utf-8", newline=""
    )
    _, draft = _freeze(posted_reply, tmp_path)
    shutil.copy2(tmp_path / ".temp/output-reply-17-2030-07-12.md", draft)
    assert "INLINE=1" in _post(posted_reply, tmp_path).stdout.splitlines()


@needs_shell_tools
@pytest.mark.integration
def test_analyse_reads_head_commit_with_pr_metadata(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """The report can only name its commit when the PR fetch returns it beside the text it analyses."""
    (tmp_path / "shims/gh").write_text(_GH_FIELDS, encoding="utf-8", newline="\n")
    posted_reply.sentinel("analyse-clean-args", "17")
    fetched = posted_reply.run(fence_containing(_THREAD, "statusCheckRollup"), cwd=tmp_path)
    assert fetched.returncode == 0, fetched.stdout + fetched.stderr
    item = json.loads((posted_reply.tmpdir / f"analyse-item-{SESSION}").read_text(encoding="utf-8"))
    assert item == {"headRefOid": _HEAD, "title": "Fix"}


@needs_shell_tools
@pytest.mark.integration
def test_analyse_second_run_never_posts_draft_of_first(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """A new run the same day reads a new head, so an older or late draft must not stand in for its missing one."""
    for helper in ("parse-skill-flags.py", "parse_analyse_args.py"):
        posted_reply.stub(helper, "")
    posted_reply.stub("resolve_shared_path.py", f"print({_POSTING.parent.as_posix()!r})\n")
    _, first = _freeze(posted_reply, tmp_path)
    shutil.copy2(tmp_path / ".temp/output-reply-17-2030-07-12.md", first)
    started = posted_reply.run(fence_containing(_ANALYSE.parents[1] / "SKILL.md", "--keep-state analyse"), cwd=tmp_path)
    assert started.returncode == 0, started.stdout + started.stderr
    posted_reply.env["GH_HEAD"] = _OTHER
    _freeze(posted_reply, tmp_path)
    refused = _post(posted_reply, tmp_path)
    assert refused.returncode == 1, refused.stdout
    assert "reply draft missing" in refused.stdout
    assert first.read_text(encoding="utf-8").startswith("Nice.")


@needs_shell_tools
@pytest.mark.integration
def test_analyse_repeated_freeze_keeps_target_of_running_draft(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """After a compaction the step runs again: it names the same draft, its spawn and the commit it was read from."""
    _, draft = _freeze(posted_reply, tmp_path)
    row = f"shepherd-reply\t{draft.relative_to(tmp_path).as_posix()}\t1800"
    watch = posted_reply.tmpdir / f"oss-analyse-watch-{SESSION}" / "agent-watch-reply.tsv"
    watch.write_text(f"{row}\n", encoding="utf-8", newline="\n")
    posted_reply.env["GH_HEAD"] = _OTHER
    resumed, same = _freeze(posted_reply, tmp_path)
    assert same == draft
    assert {"RESUMED=true", row} <= set(resumed.stdout.splitlines())
    shutil.copy2(tmp_path / ".temp/output-reply-17-2030-07-12.md", draft)
    built = _post(posted_reply, tmp_path)
    assert "INLINE_OFF=the PR head moved since the review" in built.stdout.splitlines()


@needs_shell_tools
@pytest.mark.integration
def test_analyse_draft_without_table_gets_one_retry(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """Findings left in prose are never posted: the step asks for one more draft, then gives up and keeps both."""
    _, draft = _freeze(posted_reply, tmp_path)
    draft.write_text("Nice, but src/app.py:10 needs a guard.\n", encoding="utf-8", newline="\n")
    first = _post(posted_reply, tmp_path)
    retry = draft.with_name(f"{draft.stem}-2.md")
    assert first.stdout.splitlines() == ["PART2_PRESENT=false", f"RETRY_PATH={retry.relative_to(tmp_path).as_posix()}"]
    retry.write_text("Still prose about src/app.py:10.\n", encoding="utf-8", newline="\n")
    second = _post(posted_reply, tmp_path)
    assert second.stdout.splitlines() == ["PART2_PRESENT=false", "RETRY_PATH="]
    assert draft.read_text(encoding="utf-8").startswith("Nice, but")
    assert not list(draft.parent.glob("*.review.json"))


@needs_shell_tools
@pytest.mark.integration
@pytest.mark.parametrize(
    "text",
    [
        pytest.param("Nice, but src/app.py:10 needs a guard.\n", id="findings-in-prose"),
        pytest.param(f"Nice.\n\n{_TABLE}| high | src/app.py |\n", id="unreadable-row"),
    ],
)
def test_analyse_empty_retry_is_not_offered_again(posted_reply: FenceHarness, tmp_path: Path, text: str) -> None:
    """A second draft that never arrived was still the second draft, also when a compaction repeats the steps."""
    _, draft = _freeze(posted_reply, tmp_path)
    draft.write_text(text, encoding="utf-8", newline="\n")
    offered = _post(posted_reply, tmp_path).stdout.splitlines()[-1]
    assert offered == f"RETRY_PATH={draft.with_name(f'{draft.stem}-2.md').relative_to(tmp_path).as_posix()}"
    _freeze(posted_reply, tmp_path)
    assert _post(posted_reply, tmp_path).stdout.splitlines()[-1] == "RETRY_PATH="


@needs_shell_tools
@pytest.mark.integration
def test_analyse_next_run_gets_new_retry(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """The one retry belongs to a run, so an earlier run of the session does not use it up."""
    offers = {_offer_of_new_run(posted_reply, tmp_path), _offer_of_new_run(posted_reply, tmp_path)}
    assert len(offers - {"RETRY_PATH="}) == 2


@needs_shell_tools
@pytest.mark.integration
def test_analyse_posts_retry_after_refused_draft(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """A draft the builder refuses names its retry path, and the retry is then the draft that is built."""
    _, draft = _freeze(posted_reply, tmp_path)
    draft.write_text(f"Nice.\n\n{_TABLE}| high | src/app.py |\n", encoding="utf-8", newline="\n")
    refused = _post(posted_reply, tmp_path)
    retry = draft.with_name(f"{draft.stem}-2.md")
    assert refused.returncode == 1
    assert f"RETRY_PATH={retry.relative_to(tmp_path).as_posix()}" in refused.stdout.splitlines()
    shutil.copy2(tmp_path / ".temp/output-reply-17-2030-07-12.md", retry)
    built = _post(posted_reply, tmp_path)
    assert built.returncode == 0, built.stdout + built.stderr
    assert retry.with_name(f"{retry.stem}.review.json").is_file()


@needs_shell_tools
@pytest.mark.integration
def test_analyse_approval_without_findings_needs_no_table(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """A reply the lead marks as free of located findings is built from its summary alone."""
    _, draft = _freeze(posted_reply, tmp_path)
    draft.write_text("LGTM, thanks @dev.\n", encoding="utf-8", newline="\n")
    posted_reply.env["REPLY_NEEDS_PART2"] = "false"
    built = _post(posted_reply, tmp_path)
    assert built.returncode == 0, built.stdout + built.stderr
    payload = json.loads(draft.with_name(f"{draft.stem}.review.json").read_text(encoding="utf-8"))
    assert (payload["body"], payload["comments"]) == ("LGTM, thanks @dev.", [])


@needs_shell_tools
@pytest.mark.integration
def test_analyse_issue_reply_has_no_review_to_post(posted_reply: FenceHarness, tmp_path: Path) -> None:
    """An issue has no diff, so the posting step refuses instead of addressing a PR with the same number."""
    for name, value in {
        "analyse-clean-args": "17",
        "oss-detect-type": "issue",
        "analyse-direct-path-mode": "true",
        "analyse-reply-repo": "o/r",
        "analyse-oss-shared": _POSTING.parent,
    }.items():
        posted_reply.sentinel(name, value)
    prepared = posted_reply.run(fence_containing(_ANALYSE, "_HEAD_BEFORE="), cwd=tmp_path)
    assert prepared.returncode == 0, prepared.stdout + prepared.stderr
    refused = posted_reply.run(fence_containing(_ANALYSE, "build_review_payload.py"), cwd=tmp_path)
    assert refused.returncode == 1
    assert "no frozen PR target" in refused.stdout
