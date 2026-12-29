"""Exercise review recipes against failed snapshots and mismatched source identities."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from _oss_shell_plugin import render_shell
from _review_repo_builder import init_repo
from _skill_source import read_skill_source
from _text_io import bash_path, native_path

_REVIEW = Path(__file__).resolve().parents[2] / "skills/review"
_PLUGIN = _REVIEW.parents[1]
_BASH = shutil.which("bash")
_ZSH = shutil.which("zsh")
_skip_no_bash = pytest.mark.skipif(_BASH is None, reason="Review recipes require Bash")
_SHA = "a" * 40
_CONTRACT_PATH = Path(".temp/state/skill-contract.md")
_WRITER = _PLUGIN / "bin/write_skill_contract.py"
_CANONICAL_WRITER = _PLUGIN.parent / "cc_foundry/bin/write_skill_contract.py"
if _CANONICAL_WRITER.is_file():
    _WRITER = _CANONICAL_WRITER
_DELIVERY_MARKER = "# delivery checkpoint before worktree exit or on resume"


def _can_link_directory() -> bool:
    """Detect whether this host permits creating directory symlinks."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        try:
            (root / "link").symlink_to(root, target_is_directory=True)
        except OSError:
            return False
        return True


def _block(relative: str, marker: str) -> str:
    """Extract a fenced recipe by a unique line marker."""
    blocks: list[str] = []
    active: list[str] | None = None
    for line in read_skill_source(_REVIEW / relative).splitlines():
        if line == "```bash":
            active = []
        elif line == "```" and active is not None:
            blocks.append("\n".join(active))
            active = None
        elif active is not None:
            active.append(line)
    return next(block for block in blocks if marker in block)


def _checkpoint(relative: str, marker: str) -> str:
    """Use the canonical shared writer while testing the plugin's shipped checkpoint fences."""
    return _block(relative, marker).replace('"$PLUGIN_ROOT/bin/write_skill_contract.py"', f'"{_WRITER.as_posix()}"')


def _run(tmp_path: Path, script: str, shell: str | None = _BASH, **values: str) -> subprocess.CompletedProcess[str]:
    """Execute a shipped recipe with isolated sentinel storage and external command doubles.

    The recipe runs from a script file kept outside ``tmp_path``: Git Bash on Windows cuts a ``-c`` argument near 8191
    characters, which truncates the longest recipes mid-statement.
    """
    with tempfile.TemporaryDirectory() as scripts:
        file = Path(scripts) / "recipe.sh"
        file.write_text(render_shell(script, _PLUGIN, "oss"), encoding="utf-8", newline="\n")
        return subprocess.run(
            [shell, bash_path(file)],
            cwd=tmp_path,
            env=os.environ
            | {
                "HOME": bash_path(tmp_path),
                "USERPROFILE": str(tmp_path),
                "XDG_CONFIG_HOME": bash_path(tmp_path / "xdg"),
                "CODEX_HOME": bash_path(tmp_path / ".codex"),
                "CLAUDE_CONFIG_DIR": bash_path(tmp_path / ".claude"),
                "TMPDIR": bash_path(tmp_path),
                "CLAUDE_CODE_SESSION_ID": "safety",
                "CSID": "safety",
                **values,
            },
            capture_output=True,
            encoding="utf-8",
            check=False,
        )


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    """Provide the frozen metadata and flags shared by the executable recipes."""
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "pr-meta.json").write_text(
        json.dumps(
            {
                "number": 7,
                "headRefOid": _SHA,
                "baseRefOid": "b" * 40,
                "baseRefName": "main",
                "body": "Closes #40",
                "url": "https://github.com/owner/project/pull/7",
                "title": "A change",
                "labels": [],
                "reviews": [],
            }
        ),
        encoding="utf-8",
        newline="\n",
    )
    (snap / "files.txt").write_text("package/a.py\n", encoding="utf-8", newline="\n")
    (tmp_path / "oss-review-pr-tag-safety").write_text("7\n", encoding="utf-8", newline="\n")
    (tmp_path / "oss-review-flags-safety").write_text("DIRECT_PATH_MODE=false\n", encoding="utf-8", newline="\n")
    (tmp_path / "oss-review-snap-dir-safety").write_text(bash_path(snap) + "\n", encoding="utf-8", newline="\n")
    (tmp_path / "oss-review-pr-labels-safety").write_text("\n", encoding="utf-8", newline="\n")
    return snap


@_skip_no_bash
@pytest.mark.integration
@pytest.mark.parametrize(
    ("reviewed", "match"),
    [pytest.param(_SHA, "true", id="same-head"), pytest.param("c" * 64, "false", id="moved-head")],
)
def test_saved_report_compares_the_recorded_header_commit(
    snapshot: Path, tmp_path: Path, reviewed: str, match: str
) -> None:
    """A saved report without its optional SHA sidecar still identifies the revision actually reviewed."""
    report = tmp_path / ".reports/review/pr-7/run-001/review-report.md"
    report.parent.mkdir(parents=True)
    report.write_text(
        f"---\nTitle: Review\nPR: #7\nCommit SHA:  {reviewed}\nGate: PASS\nOutcome: APPROVE\nSummary: Ready.\n---\n",
        encoding="utf-8",
        newline="\n",
    )
    result = _run(tmp_path, _block("modes/preflight.md", 'echo "SHA_MATCH=true"'))
    assert result.returncode == 0, result.stderr
    assert f"PRIOR_SHA={reviewed} HEAD_SHA={_SHA}" in result.stdout
    assert f"SHA_MATCH={match}" in result.stdout


@_skip_no_bash
@pytest.mark.parametrize("destination", ["pr-comments.json", "conversation-review-bodies.json"])
def test_comment_publication_failure_keeps_coverage(snapshot: Path, tmp_path: Path, destination: str) -> None:
    """A failed conversation write must still disclose a missing review source."""
    (snapshot / destination).mkdir()
    stub = """gh() {
    case "$*" in */reviews*) return 1 ;; *) echo '[{"id": 1}]' ;; esac
}
"""
    result = _run(tmp_path, stub + _block("modes/preflight.md", "for _SOURCE in review-bodies"))
    assert result.returncode != 0
    assert result.stdout.endswith("review-bodies unavailable: paginated fetch failed or returned invalid data\n")


@_skip_no_bash
@pytest.mark.parametrize(
    ("failed", "expected"),
    [
        pytest.param("", [], id="all-sources-complete"),
        pytest.param("review-bodies", ["review-bodies"], id="missing-review-bodies"),
        pytest.param("inline-comments", ["inline-comments"], id="missing-inline-comments"),
        pytest.param("general-comments", ["general-comments"], id="missing-general-comments"),
    ],
)
def test_fresh_conversation_collects_all_pages_or_names_the_missing_source(
    snapshot: Path, tmp_path: Path, failed: str, expected: list[str]
) -> None:
    """Keep both pages from each endpoint and disclose failures even after a partial response."""
    stub = """
gh() {
  case "$*" in
    'api --hostname github.com repos/owner/project/pulls/7/reviews --paginate') source=review-bodies ;;
    'api --hostname github.com repos/owner/project/pulls/7/comments --paginate') source=inline-comments ;;
    'api --hostname github.com repos/owner/project/issues/7/comments --paginate') source=general-comments ;;
    *) return 99 ;;
  esac
  printf '[{"id":1},{"id":2}]\\n'
  [ "$source" != "$FAILED_CONVERSATION" ] || return 1
  printf '[{"id":3,"user":{"login":"review-author"}}]\\n'
}
"""
    script = stub + _block("modes/preflight.md", "for _SOURCE in review-bodies")
    result = _run(tmp_path, script, FAILED_CONVERSATION=failed)
    assert result.returncode == 0, result.stdout + result.stderr
    coverage = (snapshot / "conversation-coverage.txt").read_text(encoding="utf-8").splitlines()
    assert [line.split()[0] for line in coverage] == expected
    data = {
        path.stem.removeprefix("conversation-"): json.loads(raw) if (raw := path.read_text(encoding="utf-8")) else None
        for path in snapshot.glob("conversation-*.json")
    }
    rows = [{"id": 1}, {"id": 2}, {"id": 3, "user": {"login": "review-author"}}]
    assert data == {
        source: None if source == failed else rows
        for source in ("review-bodies", "inline-comments", "general-comments")
    }
    claim_input = snapshot / "pr-comments.json"
    authors = (
        [item.get("author", {}).get("login") for item in json.loads(claim_input.read_text())["comments"]]
        if claim_input.exists()
        else []
    )
    assert authors == ([] if failed == "general-comments" else [None, None, "review-author"])


@_skip_no_bash
@pytest.mark.parametrize("failure", ["diff", "names", "head", "empty-diff", "empty-names", "moved-head"])
def test_snapshot_read_failure_blocks(snapshot: Path, tmp_path: Path, failure: str) -> None:
    """A failed external read cannot become an empty successful snapshot."""
    stub = """
gh() {
  case "$*" in
    *'pr view'*) printf '%s' "$META" ;;
    *'pr diff'*--name-only*) [ "$FAILURE" != names ] || return 1; [ "$FAILURE" != empty-names ] || return 0; echo package/a.py ;;
    *'pr diff'*) [ "$FAILURE" != diff ] || return 1; [ "$FAILURE" != empty-diff ] || return 0; echo 'diff --git a/package/a.py b/package/a.py' ;;
    *) return 91 ;;
  esac
}
git() {
  [ "$FAILURE" != head ] || return 1
  case "$1" in remote) return 0 ;; diff) [ "$FAILURE" != diff ] || return 1 ;; esac
  printf '%s\\n' "$HEAD_SHA"
}
"""
    result = _run(
        tmp_path,
        stub + _block("SKILL.md", "SNAP_DIR=$(mktemp -d"),
        FAILURE=failure,
        META=(snapshot / "pr-meta.json").read_text(),
        HEAD_SHA={"moved-head": "c" * 40}.get(failure, _SHA),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "! BLOCKED" in result.stdout


@_skip_no_bash
def test_python_churn_excludes_docs_and_counts_blank_lines(snapshot: Path, tmp_path: Path) -> None:
    """Scope churn measures Python hunks including blank additions and removals."""
    (tmp_path / "oss-review-changed-files-safety").write_text(
        "package/a.py\nREADME.md\n", encoding="utf-8", newline="\n"
    )
    (snapshot / "pr.diff").write_text(
        "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-old\n+new\n"
        "diff --git a/package/a.py b/package/a.py\n--- a/package/a.py\n+++ b/package/a.py\n@@ -1 +1,2 @@\n-x\n+y\n+\n",
        encoding="utf-8",
        newline="\n",
    )
    result = _run(tmp_path, "python() { echo FIX; }\n" + _block("SKILL.md", "PY_LOC_DELTA="))
    assert "py_loc=3," in result.stdout


@_skip_no_bash
def test_flat_package_init_is_api_surface(snapshot: Path, tmp_path: Path) -> None:
    """Flat package exports count as API additions while test package initializers do not."""
    (snapshot / "pr.diff").write_text(
        "diff --git a/pkg/__init__.py b/pkg/__init__.py\n+++ b/pkg/__init__.py\n@@ -0,0 +1 @@\n+from .a import A\n"
        "diff --git a/tests/__init__.py b/tests/__init__.py\n+++ b/tests/__init__.py\n@@ -0,0 +1 @@\n+from .b import B\n",
        encoding="utf-8",
        newline="\n",
    )
    result = _run(tmp_path, "python() { echo FEATURE; }\n" + _block("SKILL.md", "PY_LOC_DELTA="))
    assert "new_api=1)" in result.stdout


# a stand-in ``python`` still runs the shipped sentinel writer, so fenced state writes land in the scratch TMPDIR
_SENTINEL_WRITER = Path(__file__).resolve().parents[2] / "bin" / "write_sentinel.py"
_WRITER_CASE = (
    'case "$2" in */write_sentinel.py) shift 2; command python -I "'
    + _SENTINEL_WRITER.as_posix()
    + '" "$@"; return;; esac; '
)


@_skip_no_bash
def test_report_allocation_failure_stops_before_publishing(snapshot: Path, tmp_path: Path) -> None:
    """A failed run allocator cannot publish a blank report-dir sentinel or continue loading prompts."""
    result = _run(tmp_path, "python() { " + _WRITER_CASE + "return 1; }\n" + _block("SKILL.md", "next_run_dir.py"))
    assert result.returncode == 1
    assert "! BLOCKED" in result.stdout
    assert not (tmp_path / "oss-review-report-dir-safety").exists()


@_skip_no_bash
@pytest.mark.parametrize(
    "header",
    [
        pytest.param("| Importance | Confidence | File | Line | Comment |\n", id="plain-header"),
        pytest.param("| **Importance** | **Confidence** | **File** | **Line** | **Comment** |\n", id="bold-header"),
    ],
)
def test_reply_gate_reads_frozen_output_path(tmp_path: Path, header: str) -> None:
    """Validate the settled reply attempt and promote it to the path frozen before dispatch."""
    init_repo(tmp_path)
    reply = tmp_path / ".temp" / "reply with spaces.md"
    reply.parent.mkdir()
    attempt = reply.with_name(f"attempt-2--{reply.name}")
    stale_reply = f"Earlier reply\n{header}"
    reply.write_text(stale_reply, encoding="utf-8", newline="\n")
    (tmp_path / "oss-review-reply-out-safety").write_text(bash_path(reply) + "\n", encoding="utf-8", newline="\n")
    watch = reply.with_name(f"{reply.name}.watch")
    watch.mkdir()
    (watch / "agent-watch-reply-attempt-2.tsv").write_text(
        f"shepherd-reply\t{attempt.as_posix()}\t1800\n", encoding="utf-8", newline="\n"
    )
    gate = _block("modes/reply.md", "PART2_PRESENT=")

    attempt.write_text("Current reply missing the table\n", encoding="utf-8", newline="\n")
    result = _run(tmp_path, gate, ROLE_ATTEMPT="2")
    assert result.returncode == 0, result.stderr
    assert "PART2_PRESENT=false" in result.stdout
    assert reply.read_text(encoding="utf-8") == stale_reply

    current_reply = f"Current reply\n{header}"
    attempt.write_text(current_reply, encoding="utf-8", newline="\n")
    result = _run(tmp_path, gate, ROLE_ATTEMPT="2")
    assert result.returncode == 0, result.stderr
    assert "PART2_PRESENT=true" in result.stdout
    assert reply.read_text(encoding="utf-8") == current_reply


@_skip_no_bash
@pytest.mark.parametrize(
    ("body", "nodes", "expected"),
    [
        pytest.param("Closes #40", [{"number": 8, "state": "OPEN"}], "false", id="open-competitor"),
        pytest.param("Closes #40", [{"number": 8, "state": "CLOSED"}], "false", id="unmerged-competitor"),
        pytest.param("Closes #40", [{"number": 7, "state": "MERGED"}], "false", id="self"),
        pytest.param(
            "Closes #40",
            [{"number": 7, "state": "MERGED", "url": "https://github.com/owner/upstream/pull/7"}],
            "true",
            id="same-number-other-repository",
        ),
        pytest.param(
            "Closes #40",
            [{"number": 8, "state": "OPEN"}, {"number": 9, "state": "MERGED"}],
            "true",
            id="later-merged-closer",
        ),
        pytest.param("refs #40", [{"number": 9, "state": "MERGED"}], "false", id="reference-is-not-solution"),
    ],
)
def test_duplicate_gate_requires_a_merged_other_solution(
    snapshot: Path, tmp_path: Path, body: str, nodes: list[dict], expected: str
) -> None:
    """Only another merged closer supplies linked comparison evidence for a solving issue."""
    meta = json.loads((snapshot / "pr-meta.json").read_text())
    meta["body"] = body
    meta["url"] = "https://github.com/owner/project/pull/7"
    (snapshot / "pr-meta.json").write_text(json.dumps(meta), encoding="utf-8", newline="\n")
    issue_url = "https://github.com/owner/project/issues/40"
    closers = [{"url": f"https://github.com/owner/project/pull/{node['number']}", **node} for node in nodes]
    issue = {"url": issue_url, "state": "CLOSED", "closedByPullRequestsReferences": {"nodes": closers}}
    stub = """
gh() {
  case "$*" in
    *'api graphql'*) printf '%s' "$CLOSERS" ;;
    *'--json state'*) echo CLOSED ;;
    *closedByPullRequestsReferences*) echo 8 ;;
    *) return 93 ;;
  esac
}
git() { return 0; }
"""
    result = _run(
        tmp_path,
        stub + _block("modes/acceptance-gate.md", "DUPLICATE_HIT=false"),
        CLOSERS=json.dumps({"data": {"repository": {"issue": issue}}}),
    )
    assert result.returncode == 0, result.stderr
    assert f"duplicate={expected}" in result.stdout
    assert (issue_url in result.stdout) == (expected == "true")
    assert (closers[-1]["url"] in result.stdout) == (expected == "true")


@_skip_no_bash
def test_revert_scan_preserves_spaces_and_globs(snapshot: Path, tmp_path: Path) -> None:
    """Changed paths reach git log as literal arguments rather than expanded shell words."""
    (tmp_path / "oss-review-changed-files-safety").write_text(
        "pkg/a b.py\npkg/[draft].py\n", encoding="utf-8", newline="\n"
    )
    (snapshot / "files.txt").write_text("pkg/a b.py\npkg/[draft].py\n", encoding="utf-8", newline="\n")
    script = 'gh() { echo OPEN; }\ngit() { printf "%s\\n" "$@" > "$TMPDIR/git-args"; }\n'
    result = _run(tmp_path, script + _block("modes/acceptance-gate.md", "DUPLICATE_HIT=false"))
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "git-args").read_text().splitlines()[-2:] == ["pkg/a b.py", "pkg/[draft].py"]


_LEGACY_REPORT = "---\nTitle: Review\nPR: #7\nGate: PASS\nOutcome: APPROVE\nSummary: Ready\n---\n"


@_skip_no_bash
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("Please APPROVE this plan\n", "false", id="ordinary-mention"),
        pytest.param("Outcome: APPROVE\n", "", id="outcome-header-only"),
        pytest.param("Gate: REVIEW_V1_BLOCK\n", "", id="gate-header-only"),
        pytest.param(_LEGACY_REPORT, "true", id="valid-archived-pass"),
        pytest.param(
            _LEGACY_REPORT.replace("Gate: PASS", "Gate: REJECT_SCOPE @abcdef1").replace(
                "Outcome: APPROVE", "Outcome: N/A"
            ),
            "true",
            id="valid-archived-rejection",
        ),
    ],
)
def test_direct_report_requires_header(tmp_path: Path, content: str, expected: str) -> None:
    """An approval word in ordinary prose is insufficient to select direct-report mode."""
    report = tmp_path / "report.md"
    report.write_text(content, encoding="utf-8", newline="\n")
    text = _block("SKILL.md", "DIRECT_PATH_MODE=false\nif [[")
    script = text[text.index("DIRECT_PATH_MODE=false\nif [[") :]
    result = _run(tmp_path, script + '\nprintf "%s" "$DIRECT_PATH_MODE"', CLEAN_ARGS=bash_path(report))
    assert result.returncode == (0 if expected else 1), result.stdout + result.stderr
    assert result.stdout.endswith(expected), result.stderr


@_skip_no_bash
def test_blind_solve_reuses_frozen_snapshot(snapshot: Path, tmp_path: Path) -> None:
    """Gathering the blind prompt reuses metadata and names without further PR reads."""
    (tmp_path / "oss-review-run-dir-safety").write_text(bash_path(tmp_path) + "\n", encoding="utf-8", newline="\n")
    meta = json.loads((snapshot / "pr-meta.json").read_text())
    meta.update(title="Add feature", body="Feature description")
    (snapshot / "pr-meta.json").write_text(json.dumps(meta), encoding="utf-8", newline="\n")
    result = _run(
        tmp_path, "gh() { echo unexpected-pr-read >&2; return 1; }\n" + _block("modes/blind-solve.md", "BASE_REF=")
    )
    content = (tmp_path / "blind-solve-input.md").read_text()
    assert "unexpected-pr-read" not in result.stderr
    assert "Add feature\n\nFeature description" in content
    assert "package/a.py" in content
    assert "BASE_REF=main" in content


@_skip_no_bash
@pytest.mark.parametrize(
    ("bucket", "exit_code"),
    [pytest.param("pending", "8", id="pending-status"), pytest.param("fail", "1", id="failed-status")],
)
def test_snapshot_accepts_status_exit_with_valid_checks(
    snapshot: Path, tmp_path: Path, bucket: str, exit_code: str
) -> None:
    """A valid checks response is retained when the CLI exits with the reported check status."""
    stub = """
gh() {
  case "$*" in
    *'--jq .headRefOid'*) echo "$HEAD_SHA" ;;
    *'pr view'*) cat "$META_FILE" ;;
    *'pr diff'*--name-only*) echo package/a.py ;;
    *'pr diff'*) echo 'diff --git a/package/a.py b/package/a.py' ;;
    *'pr checks'*) printf '%s' "$CHECKS"; return "$CHECK_EXIT" ;;
    *) return 91 ;;
  esac
}
git() { printf '%s\\n' "$HEAD_SHA"; }
"""
    result = _run(
        tmp_path,
        stub + _block("SKILL.md", "SNAP_DIR=$(mktemp -d") + "\n" + _block("modes/ci-status.md", "for _CHECK_SET"),
        META_FILE=bash_path(snapshot / "pr-meta.json"),
        CHECKS=json.dumps([{"name": "test", "bucket": bucket}]),
        CHECK_EXIT=exit_code,
        HEAD_SHA=_SHA,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    [taken] = tmp_path.glob("oss-review-snap-7-safety-*")
    assert json.loads((taken / "checks.json").read_text())[0]["bucket"] == bucket


_CI_STUB = """
gh() {
  case "$*" in
    'pr view https://github.com/owner/project/pull/7 --json headRefOid'*)
      if [ -f "$TMPDIR/read-head" ]; then echo "$LAST_HEAD"; else echo "$FIRST_HEAD"; touch "$TMPDIR/read-head"; fi ;;
    'pr checks https://github.com/owner/project/pull/7 --required'*) echo "$REQUIRED" ;;
    'pr checks https://github.com/owner/project/pull/7 --json'*) echo "$CHECKS"; return 8 ;;
    *) return 90 ;;
  esac
}
"""
_HELD_FAILURE = "gate held from earlier same-head observation: failing — unit"
#: Step 0 outcomes: the checks GitHub reports and the head read after collecting them (a moved head is unavailable).
_INITIAL_CI = {
    "failing": ([{"name": "unit", "bucket": "fail"}], _SHA),
    "passing": ([{"name": "unit", "bucket": "pass"}], _SHA),
    "unavailable": ([{"name": "unit", "bucket": "fail"}], "b" * 40),
}


def _observe_ci(
    tmp_path: Path, prefix: str, checks: object, required: object, last_head: str
) -> subprocess.CompletedProcess[str]:
    """Run the shipped CI observation after ``prefix`` against a GitHub double reporting the given checks."""
    (tmp_path / "read-head").unlink(missing_ok=True)
    return _run(
        tmp_path,
        _CI_STUB + prefix + "\n" + _block("modes/ci-status.md", "for _CHECK_SET in checks checks-required"),
        FIRST_HEAD=_SHA,
        LAST_HEAD=last_head,
        CHECKS=json.dumps(checks),
        REQUIRED=json.dumps(required),
    )


def _grant_initial_ci(tmp_path: Path) -> None:
    """Leave the initial-observation grant unconsumed, as the preflight snapshot block writes it."""
    (tmp_path / "oss-review-ci-initial-safety").write_text("granted\n", encoding="utf-8", newline="\n")


def _point_ci_at_snapshot(snapshot: Path, tmp_path: Path) -> None:
    """Point the CI observation into the snapshot directory and grant it, as the preflight snapshot block does."""
    (tmp_path / "oss-review-ci-dir-safety").write_text(bash_path(snapshot) + "\n", encoding="utf-8", newline="\n")
    _grant_initial_ci(tmp_path)


def _observe_initial_ci(
    snapshot: Path, tmp_path: Path, outcome: str, *, writable: bool = True
) -> subprocess.CompletedProcess[str]:
    """Run the Step 0 observation into the snapshot directory, as the preflight snapshot block points it."""
    _point_ci_at_snapshot(snapshot, tmp_path)
    checks, last_head = _INITIAL_CI[outcome]
    result = _observe_ci(tmp_path, "", checks, [], last_head)
    assert (result.returncode == 0) is writable, result.stdout + result.stderr
    return result


@_skip_no_bash
@pytest.mark.parametrize(
    ("checks", "required", "last_head", "status", "gate"),
    [
        pytest.param([{"name": "unit", "bucket": "pass"}], [], _SHA, "passing (1/1)", "PASS", id="rerun-green"),
        pytest.param([{"name": "unit", "bucket": "pending"}], [], _SHA, "pending", "PASS", id="rerun-running"),
        pytest.param([{"name": "unit", "bucket": "fail"}], [], _SHA, "failing", "BLOCK", id="still-red"),
        pytest.param([{"name": "unit", "bucket": "pass"}], [], "b" * 40, "unavailable", "BLOCK", id="head-changed"),
        pytest.param([], [], _SHA, "no checks reported", "PASS", id="no-checks"),
        pytest.param({}, [], _SHA, "unavailable", "BLOCK", id="malformed-full-valid-required"),
        pytest.param([], {}, _SHA, "unavailable", "BLOCK", id="malformed-required-valid-full"),
        pytest.param(
            [{"name": "optional", "bucket": "fail"}, {"name": "required", "bucket": "pass"}],
            [{"name": "required", "bucket": "pass"}],
            _SHA,
            "failing",
            "PASS",
            id="only-optional-failure",
        ),
        pytest.param(
            [{"name": "unit", "bucket": "fail"}],
            [{"name": "unit", "bucket": "pass"}],
            _SHA,
            "unavailable",
            "BLOCK",
            id="rerun-during-refresh",
        ),
    ],
)
def test_consolidation_refreshes_ci(
    snapshot: Path, tmp_path: Path, checks: object, required: object, last_head: str, status: str, gate: str
) -> None:
    """A readable rerun supersedes the initial failure, while an unreadable refresh keeps it blocking."""
    _observe_initial_ci(snapshot, tmp_path, "failing")
    result = _observe_ci(tmp_path, _block("modes/post-agent.md", "BRANCH=$(git branch"), checks, required, last_head)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"CI_STATUS={status}" in result.stdout
    assert f"CI_GATE={gate}" in result.stdout
    assert (_HELD_FAILURE in result.stdout) == (status == "unavailable")
    assert json.loads((snapshot / "checks.json").read_text()) == [{"name": "unit", "bucket": "fail"}]


@_skip_no_bash
@pytest.mark.parametrize(
    ("initial", "refresh", "gate", "held"),
    [
        pytest.param("failing", "head-changed", "BLOCK", _HELD_FAILURE, id="failure-then-moved-head"),
        pytest.param("failing", "snapshot-lost", "BLOCK", "missing", id="failure-then-lost-snapshot"),
        pytest.param("passing", "head-changed", "PASS", "", id="green-then-moved-head"),
        pytest.param("passing", "snapshot-lost", "BLOCK", "missing", id="green-then-lost-snapshot"),
        pytest.param("unavailable", "head-changed", "BLOCK", "missing", id="unavailable-then-moved-head"),
        pytest.param("unavailable", "snapshot-lost", "BLOCK", "missing", id="unavailable-then-lost-snapshot"),
    ],
)
def test_unavailable_refresh_holds_only_a_complete_same_head_observation(
    snapshot: Path, tmp_path: Path, initial: str, refresh: str, gate: str, held: str
) -> None:
    """An unreadable refresh holds a gate only when its earlier observation matches the snapshot."""
    _observe_initial_ci(snapshot, tmp_path, initial)
    if refresh == "snapshot-lost":
        (tmp_path / "oss-review-snap-dir-safety").unlink()
        prefix, reason = "", "unavailable (check snapshot unavailable)"
    else:
        prefix, reason = _block("modes/post-agent.md", "BRANCH=$(git branch"), "unavailable (PR head changed)"
    result = _observe_ci(tmp_path, prefix, [{"name": "unit", "bucket": "pass"}], [], "b" * 40)
    assert result.returncode == 0, result.stdout + result.stderr
    held_note = _MISSING_RECORD if held == "missing" else held
    status = " · ".join(filter(None, (reason, held_note)))
    assert f"CI_STATUS={status}\nCI_GATE={gate}\n" in result.stdout


@_skip_no_bash
@pytest.mark.parametrize(
    ("head", "expected"),
    [
        pytest.param("a" * 40, "CI_STATUS=failing — unit\nCI_GATE=BLOCK\n", id="sha1-head"),
        pytest.param("c" * 64, "CI_STATUS=failing — unit\nCI_GATE=BLOCK\n", id="sha256-head"),
        pytest.param(
            "a" * 12, "CI_STATUS=unavailable (check snapshot unavailable)\nCI_GATE=PASS\n", id="abbreviated-head"
        ),
    ],
)
def test_ci_observation_accepts_the_full_head_ids_resolve_accepts(
    snapshot: Path, tmp_path: Path, head: str, expected: str
) -> None:
    """The CI observation binds a full SHA-1 or SHA-256 head, the ids resolve's push check takes, never a prefix."""
    meta = json.loads((snapshot / "pr-meta.json").read_text(encoding="utf-8"))
    (snapshot / "pr-meta.json").write_text(json.dumps(meta | {"headRefOid": head}), encoding="utf-8", newline="\n")
    _point_ci_at_snapshot(snapshot, tmp_path)
    result = _run(
        tmp_path,
        _CI_STUB + _block("modes/ci-status.md", "for _CHECK_SET in checks checks-required"),
        FIRST_HEAD=head,
        LAST_HEAD=head,
        CHECKS=json.dumps([{"name": "unit", "bucket": "fail"}]),
        REQUIRED="[]",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert expected in result.stdout


_MISSING_RECORD = "gate held: no complete gate record from the earlier observation"


@_skip_no_bash
@pytest.mark.parametrize(
    ("name", "last_head"),
    [
        pytest.param("checks", _SHA, id="publish-all"),
        pytest.param("checks-required", _SHA, id="publish-required"),
        pytest.param("checks", "b" * 40, id="invalidate-all"),
        pytest.param("checks-required", "b" * 40, id="invalidate-required"),
    ],
)
def test_failed_observation_overrides_prior_pass(snapshot: Path, tmp_path: Path, name: str, last_head: str) -> None:
    """A failed write still invalidates the sibling and records the block before returning failure."""
    _observe_initial_ci(snapshot, tmp_path, "passing")
    # A moved head skips collection, so only invalidation can fail in those cases.
    prefix = 'FIRST_HEAD="$LAST_HEAD"'
    target = snapshot / f"{name}.json"
    target.unlink()
    target.mkdir()
    result = _observe_ci(tmp_path, prefix, [], [], last_head)
    assert result.returncode != 0
    assert result.stdout.endswith(" · observation not written\nCI_GATE=BLOCK\n")
    record = (tmp_path / "oss-review-ci-gate-safety").read_text(encoding="utf-8")
    assert record.startswith("CI_GATE=BLOCK\nCI_STATUS=unavailable")
    assert "observation not written" in record
    assert f"CI_HEAD={_SHA}\n" in record
    sibling = "checks-required" if name == "checks" else "checks"
    assert json.loads((snapshot / f"{sibling}.json").read_bytes()) is None


@_skip_no_bash
def test_failed_final_write_keeps_earlier_block_source(snapshot: Path, tmp_path: Path) -> None:
    """Holding an earlier failure keeps its original head, status and observation path on disk."""
    _observe_initial_ci(snapshot, tmp_path, "failing")
    record = tmp_path / "oss-review-ci-gate-safety"
    initial = record.read_bytes()
    (snapshot / "ci-final" / "checks.json").mkdir(parents=True)
    result = _observe_ci(tmp_path, _block("modes/post-agent.md", "BRANCH=$(git branch"), [], [], _SHA)
    assert result.returncode != 0
    assert f"{_HELD_FAILURE} · observation not written\nCI_GATE=BLOCK\n" in result.stdout
    assert record.read_bytes() == initial


@_skip_no_bash
def test_failed_empty_observation_and_gate_writes_report_both(snapshot: Path, tmp_path: Path) -> None:
    """Fail the empty-array replacement separately from the initial publication and gate write."""
    _point_ci_at_snapshot(snapshot, tmp_path)
    (tmp_path / "oss-review-ci-gate-safety").mkdir()
    prefix = """
gh() {
    if [ "$2" = view ]; then echo "$FIRST_HEAD"; else echo 'no checks reported on branch' >&2; return 1; fi
}
python() {
    case "$3:$4" in */checks.json:'[]') return 1 ;; esac
    command python "$@"
}
"""
    result = _observe_ci(tmp_path, prefix, [], [], _SHA)
    assert result.returncode != 0
    assert result.stdout.endswith(" · observation not written · gate record not written\nCI_GATE=BLOCK\n")
    assert json.loads((snapshot / "checks.json").read_bytes()) is None


@_skip_no_bash
@pytest.mark.parametrize("initial", ["failing", "passing"])
@pytest.mark.parametrize(
    "still_unwritable",
    [pytest.param(True, id="record-path-still-unwritable"), pytest.param(False, id="record-path-left-empty")],
)
def test_unwritten_gate_record_is_reported_and_blocks_an_unavailable_refresh(
    snapshot: Path, tmp_path: Path, initial: str, still_unwritable: bool
) -> None:
    """A gate record that cannot be written is named at once, and a later unreadable refresh never reports PASS."""
    record = tmp_path / "oss-review-ci-gate-safety"
    record.mkdir()  # a directory in its place makes the write fail without root-dependent permissions
    observed = _observe_initial_ci(snapshot, tmp_path, initial, writable=False)
    gate = "BLOCK" if initial == "failing" else "PASS"
    assert observed.returncode != 0
    assert f" · gate record not written\nCI_GATE={gate}\n" in observed.stdout
    if not still_unwritable:
        record.rmdir()
    result = _observe_ci(
        tmp_path,
        _block("modes/post-agent.md", "BRANCH=$(git branch"),
        [{"name": "unit", "bucket": "pass"}],
        [],
        "b" * 40,
    )
    assert (result.returncode != 0) is still_unwritable, result.stdout + result.stderr
    unwritten = " · gate record not written" if still_unwritable else ""
    expected = f"CI_STATUS=unavailable (PR head changed) · {_MISSING_RECORD}{unwritten}\nCI_GATE=BLOCK\n"
    assert expected in result.stdout


@_skip_no_bash
def test_unavailable_observation_that_cannot_record_blocks_without_a_separate_destination(
    snapshot: Path, tmp_path: Path
) -> None:
    """An unreadable observation whose own record write fails blocks, even when it still points at the snapshot."""
    (tmp_path / "oss-review-ci-gate-safety").mkdir()
    _observe_initial_ci(snapshot, tmp_path, "failing", writable=False)
    result = _observe_ci(tmp_path, "", [{"name": "unit", "bucket": "pass"}], [], "b" * 40)
    assert result.returncode != 0, result.stdout + result.stderr
    expected = f"CI_STATUS=unavailable (PR head changed) · {_MISSING_RECORD} · gate record not written\nCI_GATE=BLOCK\n"
    assert expected in result.stdout


@_skip_no_bash
@pytest.mark.parametrize("initial", ["failing", "passing"])
@pytest.mark.parametrize(
    "route",
    [
        pytest.param("final-block-not-run", id="final-block-not-run"),
        pytest.param("destination-switch-lost", id="destination-switch-lost"),
        pytest.param("grant-left-unconsumed", id="grant-left-unconsumed-and-destination-switch-lost"),
    ],
)
def test_lost_gate_record_blocks_a_final_observation_left_on_the_snapshot(
    snapshot: Path, tmp_path: Path, initial: str, route: str
) -> None:
    """A lost gate record blocks an unreadable final observation even when it still writes into the snapshot.

    A failed Step 5 destination switch leaves the CI sentinel where Step 0 put it, so only the initial-observation
    grant, consumed by Step 0 and withdrawn again by the Step 5 block, tells the final observation from the first.
    """
    _observe_initial_ci(snapshot, tmp_path, initial)
    (tmp_path / "oss-review-ci-gate-safety").unlink()
    prefix = ""
    if route != "final-block-not-run":
        restore = f'printf "%s\\n" "{bash_path(snapshot)}" > "$TMPDIR/oss-review-ci-dir-safety"'
        prefix = _block("modes/post-agent.md", "BRANCH=$(git branch") + "\n" + restore
    if route == "grant-left-unconsumed":
        _grant_initial_ci(tmp_path)
    result = _observe_ci(tmp_path, prefix, [{"name": "unit", "bucket": "pass"}], [], "b" * 40)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"CI_STATUS=unavailable (PR head changed) · {_MISSING_RECORD}\nCI_GATE=BLOCK\n" in result.stdout


@_skip_no_bash
@pytest.mark.parametrize(
    "grant", [pytest.param(None, id="grant-missing"), pytest.param("consumed\n", id="grant-already-consumed")]
)
@pytest.mark.parametrize(
    ("last_head", "expected"),
    [
        pytest.param(
            "b" * 40, f"CI_STATUS=unavailable (PR head changed) · {_MISSING_RECORD}\nCI_GATE=BLOCK\n", id="unavailable"
        ),
        pytest.param(_SHA, "CI_STATUS=passing (1/1)\nCI_GATE=PASS\n", id="readable"),
    ],
)
def test_observation_without_an_unconsumed_grant_cannot_pass_unread(
    snapshot: Path, tmp_path: Path, grant: str | None, last_head: str, expected: str
) -> None:
    """Without preflight's unconsumed grant an unreadable observation blocks, while a readable one sets its own gate."""
    (tmp_path / "oss-review-ci-dir-safety").write_text(bash_path(snapshot) + "\n", encoding="utf-8", newline="\n")
    if grant is not None:
        (tmp_path / "oss-review-ci-initial-safety").write_text(grant, encoding="utf-8", newline="\n")
    result = _observe_ci(tmp_path, "", [{"name": "unit", "bucket": "pass"}], [], last_head)
    assert result.returncode == 0, result.stdout + result.stderr
    assert expected in result.stdout


_SNAPSHOT_CI_STUB = """
gh() {
  case "$*" in
    *'--jq .headRefOid'*) echo "$CI_HEAD" ;;
    *'pr view'*) cat "$META_FILE" ;;
    *'pr diff'*--name-only*) echo package/a.py ;;
    *'pr diff'*) echo 'diff --git a/package/a.py b/package/a.py' ;;
    *'pr checks'*--required*) echo '[]' ;;
    *'pr checks'*) echo '[{"name":"unit","bucket":"fail"}]' ;;
    *) return 91 ;;
  esac
}
git() { printf '%s\\n' "$HEAD_SHA"; }
"""


@_skip_no_bash
@pytest.mark.parametrize(
    ("head", "ci_head", "expected"),
    [
        pytest.param(
            _SHA, "b" * 40, "CI_STATUS=unavailable (PR head changed)\nCI_GATE=PASS\n", id="sha1-ci-unavailable"
        ),
        pytest.param(
            "c" * 64, "b" * 40, "CI_STATUS=unavailable (PR head changed)\nCI_GATE=PASS\n", id="sha256-ci-unavailable"
        ),
        pytest.param("c" * 64, "c" * 64, "CI_STATUS=failing — unit\nCI_GATE=BLOCK\n", id="sha256-ci-failing"),
    ],
)
def test_snapshot_block_starts_the_initial_ci_observation(
    snapshot: Path, tmp_path: Path, head: str, ci_head: str, expected: str
) -> None:
    """The preflight snapshot takes a full SHA-1 or SHA-256 head and lets its first CI observation start unrecorded.

    An unreadable initial observation has no earlier failure to keep, so it passes and says why CI is unavailable.
    """
    meta = json.loads((snapshot / "pr-meta.json").read_text(encoding="utf-8"))
    (snapshot / "pr-meta.json").write_text(json.dumps(meta | {"headRefOid": head}), encoding="utf-8", newline="\n")
    result = _run(
        tmp_path,
        _SNAPSHOT_CI_STUB
        + _block("SKILL.md", "SNAP_DIR=$(mktemp -d")
        + "\n"
        + _block("modes/ci-status.md", "for _CHECK_SET"),
        META_FILE=bash_path(snapshot / "pr-meta.json"),
        HEAD_SHA=head,
        CI_HEAD=ci_head,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert expected in result.stdout


@_skip_no_bash
@pytest.mark.parametrize(
    "partial",
    [
        pytest.param("", id="empty"),
        pytest.param("CI_GATE=BL", id="cut-inside-gate"),
        pytest.param("CI_GATE=BLOCK", id="block-without-line-end"),
        pytest.param("CI_GATE=PASS", id="pass-without-line-end"),
    ],
)
def test_partial_gate_record_blocks_an_unavailable_refresh(snapshot: Path, tmp_path: Path, partial: str) -> None:
    """A gate record cut short by a failed write reads as missing, so it can never turn into PASS."""
    _observe_initial_ci(snapshot, tmp_path, "failing")
    (tmp_path / "oss-review-ci-gate-safety").write_text(partial, encoding="utf-8", newline="\n")
    result = _observe_ci(
        tmp_path,
        _block("modes/post-agent.md", "BRANCH=$(git branch"),
        [{"name": "unit", "bucket": "pass"}],
        [],
        "b" * 40,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"CI_STATUS=unavailable (PR head changed) · {_MISSING_RECORD}\nCI_GATE=BLOCK\n" in result.stdout


@_skip_no_bash
def test_direct_path_consolidation_skips_ci(tmp_path: Path) -> None:
    """A saved report needs neither a network read nor a PR snapshot to consolidate."""
    (tmp_path / "oss-review-pr-tag-safety").write_text("review-report.md\n", encoding="utf-8", newline="\n")
    script = (
        _block("modes/post-agent.md", "BRANCH=$(git branch") + "\n" + _block("modes/ci-status.md", "for _CHECK_SET")
    )
    result = _run(tmp_path, 'gh() { touch "$TMPDIR/unexpected-read"; return 1; }\n' + script)
    assert result.returncode == 0, result.stderr
    assert "CI_STATUS=not applicable\nCI_GATE=PASS" in result.stdout
    assert not (tmp_path / "unexpected-read").exists()


@_skip_no_bash
def test_revert_history_failure_is_visible(snapshot: Path, tmp_path: Path) -> None:
    """An unreadable history cannot masquerade as no reverted change."""
    script = "gh() { return 1; }\ngit() { echo history-unavailable >&2; return 1; }\n"
    result = _run(tmp_path, script + _block("modes/acceptance-gate.md", "DUPLICATE_HIT=false"))
    assert result.returncode == 1
    assert "revert history read failed" in result.stdout
    assert "history-unavailable" in result.stderr


@_skip_no_bash
def test_usage_search_failure_is_unknown(snapshot: Path, tmp_path: Path) -> None:
    """A failed search of a flat package export reports unknown usage rather than no usage."""
    (snapshot / "pr.diff").write_text(
        "diff --git a/pkg/__init__.py b/pkg/__init__.py\n@@ -0,0 +1 @@\n+from .a import PublicName\n",
        encoding="utf-8",
        newline="\n",
    )
    result = _run(tmp_path, "gh() { echo HTTP-429 >&2; return 1; }\n" + _block("SKILL.md", "CHANGED_EXPORTS="))
    assert "Usage search failed for PublicName — downstream usage unknown" in result.stdout
    assert "HTTP-429" in result.stderr


@_skip_no_bash
def test_reply_spawn_recovers_report_path_from_flags(tmp_path: Path) -> None:
    """Direct-report reply mode computes its path from persisted inputs in a fresh shell."""
    report = tmp_path / "report.md"
    report.write_text("PR: #7\n", encoding="utf-8", newline="\n")
    (tmp_path / "oss-review-pr-tag-safety").write_text(bash_path(report) + "\n", encoding="utf-8", newline="\n")
    (tmp_path / "oss-review-flags-safety").write_text(
        f"REVIEW_FILE={bash_path(report)}\n", encoding="utf-8", newline="\n"
    )
    script = "python() { " + _WRITER_CASE + '[ -f "$2" ] || return 1; echo 7; }\n'
    result = _run(tmp_path, script + _block("modes/reply.md", "REPLY_OUT="))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "/output-reply-7-" in (tmp_path / "oss-review-reply-out-safety").read_text()


@_skip_no_bash
def test_run_directory_creation_failure_does_not_publish_sentinel(snapshot: Path, tmp_path: Path) -> None:
    """An unwritable run location blocks before exposing a nonexistent handoff directory."""
    original = tmp_path / "invoking"
    original.mkdir()
    (tmp_path / "oss-review-flags-safety").write_text("WT_ENABLED=true\n", encoding="utf-8", newline="\n")
    (tmp_path / "oss-review-orig-root-safety").write_text(bash_path(original) + "\n", encoding="utf-8", newline="\n")
    deny_original = 'mkdir() { case "$2" in */invoking/.temp/review) return 1 ;; esac; command mkdir "$@"; }\n'
    result = _run(tmp_path, deny_original + _block("modes/agent-launch.md", "next_run_dir.py"))
    assert result.returncode == 1
    assert "run directory allocation failed:" in result.stdout
    assert "/invoking/.temp/review/" in result.stdout
    assert not (tmp_path / "oss-review-run-dir-safety").exists()
    assert not (tmp_path / ".temp").exists()


@_skip_no_bash
def test_head_change_during_diff_collection_blocks(snapshot: Path, tmp_path: Path) -> None:
    """The post-diff remote-head check rejects content collected across a contributor push."""
    stub = """
gh() {
  case "$*" in
    *'pr view'*) cat "$META_FILE" ;;
    *'pr diff'*--name-only*) echo new-head-only.py ;;
    *'pr diff'*) echo 'diff --git a/new-head-only.py b/new-head-only.py' ;;
    *'pr checks'*) echo '[]' ;;
    *) return 91 ;;
  esac
}
git() { case "$1" in ls-remote) printf '%040d\\trefs/pull/7/head\\n' 1 ;; *) echo "$HEAD_SHA" ;; esac; }
"""
    result = _run(
        tmp_path,
        stub + _block("SKILL.md", "SNAP_DIR=$(mktemp -d"),
        META_FILE=bash_path(snapshot / "pr-meta.json"),
        HEAD_SHA=_SHA,
    )
    assert result.returncode == 1
    assert "head moved while collecting diff and files" in result.stdout


@_skip_no_bash
@pytest.mark.parametrize(
    ("tree_sha", "dirty", "strict", "expected"),
    [
        pytest.param("b" * 40, "", "false", "force-off", id="base-checkout"),
        pytest.param(_SHA, " M package/a.py", "false", "force-off", id="dirty-head"),
        pytest.param(_SHA, "", "false", "arguments", id="clean-head"),
        pytest.param("b" * 40, "", "true", "BLOCKED", id="strict-base-checkout"),
    ],
)
def test_codemap_requires_clean_frozen_head(
    snapshot: Path, tmp_path: Path, tree_sha: str, dirty: str, strict: str, expected: str
) -> None:
    """A local structural index cannot be attributed to a different or modified PR checkout."""
    (tmp_path / "oss-review-codemap-safety").write_text(strict + "\n", encoding="utf-8", newline="\n")
    stub = """
git() { case "$*" in 'rev-parse HEAD') echo "$TREE_SHA" ;; 'status --porcelain') printf '%s' "$DIRTY" ;; *) return 92 ;; esac; }
python() { printf '%s\\n' "$@"; }
"""
    block = _block("SKILL.md", "_DETECT_CODEMAP=").split("IFS= read -r CODEMAP_ENABLED", 1)[0]
    result = _run(tmp_path, stub + block, TREE_SHA=tree_sha, DIRTY=dirty)
    assert expected in result.stdout, result.stderr


@_skip_no_bash
def test_worktree_is_detached_at_snapshot_head(snapshot: Path, tmp_path: Path) -> None:
    """The optional worktree starts at the PR object rather than the invoking HEAD."""
    (tmp_path / "oss-review-flags-safety").write_text(
        "DIRECT_PATH_MODE=false\nWT_ENABLED=true\n", encoding="utf-8", newline="\n"
    )
    stub = """
git() {
  printf '%s\\n' "$*" >> "$TMPDIR/git-calls"
  case "$*" in
    'rev-parse --show-toplevel') printf '%s\\n' "$PROJECT_ROOT" ;;
    'rev-parse --path-format=absolute --git-'*) printf '%s\\n' "$PROJECT_ROOT/.git" ;;
    'worktree add --detach '*) return 0 ;;
    *) return 92 ;;
  esac
}
"""
    result = _run(tmp_path, stub + _block("SKILL.md", "git worktree add --detach"), PROJECT_ROOT=tmp_path.as_posix())
    assert result.returncode == 0, result.stdout + result.stderr
    calls = (tmp_path / "git-calls").read_text().splitlines()
    assert next(call for call in calls if call.startswith("worktree add --detach ")).endswith(" " + _SHA)
    worktree = native_path((tmp_path / "oss-review-wt-safety").read_text().strip())
    assert worktree.parent == tmp_path / ".claude/worktrees"
    assert (tmp_path / ".claude/worktrees/.gitignore").read_bytes() == b"*\n"
    assert worktree.name.startswith(f"oss-review-7-{_SHA[:8]}-")


def _git(repository: Path, *args: str) -> str:
    """Run local fixture Git without inheriting user configuration or reaching a remote service."""
    result = subprocess.run(
        ["git", "-c", "protocol.allow=never", "-c", "protocol.file.allow=always", *args],
        cwd=repository,
        env=os.environ | {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


@pytest.fixture
def local_pr(snapshot: Path, tmp_path: Path) -> tuple[Path, Path, str, str]:
    """Create separate base and fork remotes with a real PR ref and a base checkout."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "--initial-branch=main")
    _git(seed, "config", "user.name", "Fixture")
    _git(seed, "config", "user.email", "fixture@example.invalid")
    (seed / "module.py").write_text("value = 'base'\n", encoding="utf-8", newline="\n")
    _git(seed, "add", "module.py")
    _git(seed, "commit", "-m", "Base")
    base = _git(seed, "rev-parse", "HEAD")
    (seed / "module.py").write_text("value = 'reviewed'\n", encoding="utf-8", newline="\n")
    _git(seed, "commit", "-am", "Reviewed change")
    head = _git(seed, "rev-parse", "HEAD")
    remote = tmp_path / "remotes/owner/project.git"
    remote.parent.mkdir(parents=True)
    _git(tmp_path, "clone", "--bare", str(seed), str(remote))
    _git(remote, "update-ref", "refs/pull/7/head", head)
    _git(remote, "update-ref", "refs/heads/main", base)
    fork = tmp_path / "fork.git"
    _git(tmp_path, "init", "--bare", str(fork))
    checkout = tmp_path / "work dir"
    _git(tmp_path, "clone", str(remote), str(checkout))
    _git(checkout, "config", "core.autocrlf", "false")
    _git(checkout, "remote", "set-url", "origin", fork.as_posix())
    _git(checkout, "remote", "add", "upstream", remote.as_posix())
    _git(checkout, "config", "protocol.allow", "never")
    _git(checkout, "config", "protocol.file.allow", "always")
    meta = json.loads((snapshot / "pr-meta.json").read_text())
    meta.update(headRefOid=head, baseRefOid=base)
    (snapshot / "pr-meta.json").write_text(json.dumps(meta), encoding="utf-8", newline="\n")
    return checkout, remote, base, head


@_skip_no_bash
@pytest.mark.parametrize(
    ("layout", "diff_mode"),
    [
        pytest.param("fork", "normal", id="fork-origin"),
        pytest.param("base", "406", id="406-fallback"),
        pytest.param("url", "406", id="repository-url-fallback"),
    ],
)
def test_snapshot_reads_the_pr_repository(
    local_pr: tuple[Path, Path, str, str], snapshot: Path, tmp_path: Path, layout: str, diff_mode: str
) -> None:
    """Fetch and recheck the base repository even when origin is a fork or no named remote matches."""
    checkout, remote, base, head = local_pr
    setup = {
        "fork": ":",
        "base": 'git remote set-url origin "$PR_REMOTE"; git remote remove upstream',
        "url": 'git remote remove upstream; git config "url.$PR_REMOTE.insteadOf" https://github.com/owner/project.git',
    }[layout]
    stub = """
cd "$CHECKOUT" || exit 1
git() { printf '%s\\n' "$*" >> "$TMPDIR/git-calls"; command git "$@"; }
gh() {
  case "$*" in
    'pr view '*) cat "$META_FILE" ;;
    'pr diff '*--name-only*) echo module.py ;;
    'pr diff '*) [ "$DIFF_MODE" != 406 ] || { echo HTTP-406 >&2; return 1; }; git diff "$BASE_SHA...$HEAD_SHA" ;;
    'pr checks '*) echo '[]' ;;
    *) return 91 ;;
  esac
}
"""
    result = _run(
        tmp_path,
        stub + setup + "\n" + _block("SKILL.md", "SNAP_DIR=$(mktemp -d"),
        CHECKOUT=bash_path(checkout),
        META_FILE=bash_path(snapshot / "pr-meta.json"),
        PR_REMOTE=bash_path(remote),
        BASE_SHA=base,
        HEAD_SHA=head,
        DIFF_MODE=diff_mode,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    collected = native_path((tmp_path / "oss-review-snap-dir-safety").read_text().strip())
    assert (collected / "files.txt").read_text().splitlines() == ["module.py"]
    assert (collected / "pr.diff").read_text() == _git(checkout, "diff", f"{base}...{head}") + "\n"
    source = {"fork": "upstream", "base": "origin", "url": "https://github.com/owner/project.git"}[layout]
    calls = (tmp_path / "git-calls").read_text().splitlines()
    assert f"fetch --no-tags {source} refs/pull/7/head" in calls
    assert f"ls-remote {source} refs/pull/7/head" in calls
    assert (f"fetch --no-tags {source} {base}" in calls) == (diff_mode == "406")
    assert ("PR diff via local git (gh diff unavailable)" in result.stdout) == (diff_mode == "406")


@_skip_no_bash
@pytest.mark.parametrize(
    ("direct", "expected"),
    [pytest.param("true", 0, id="direct-report"), pytest.param("false", 1, id="pr-missing-snapshot")],
)
def test_direct_report_skips_ci_snapshot_reads(tmp_path: Path, direct: str, expected: int) -> None:
    """A snapshot is mandatory in PR mode and is never read when replying from a report."""
    (tmp_path / "oss-review-flags-safety").write_text(f"DIRECT_PATH_MODE={direct}\n", encoding="utf-8", newline="\n")
    (tmp_path / "oss-review-pr-tag-safety").write_text("7\n", encoding="utf-8", newline="\n")
    result = _run(tmp_path, "jq() { echo unexpected-ci-read >&2; return 99; }\n" + _block("SKILL.md", "PR_LABELS=$(jq"))
    assert result.returncode == expected, result.stdout + result.stderr
    assert ("! BLOCKED" in result.stdout) == (expected != 0)
    assert "unexpected-ci-read" not in result.stderr


@_skip_no_bash
@pytest.mark.parametrize(
    "anchor",
    [
        pytest.param("DIRECT_PATH_MODE=false\nif [[", id="explicit-report-path"),
        pytest.param("A separate request to show", id="reuse-bound-report"),
        pytest.param("later lines win when the sentinel is read", id="draft-from-bound-report"),
    ],
)
def test_preflight_refuses_pending_reports_on_reuse_routes(tmp_path: Path, anchor: str) -> None:
    """Every direct or previously bound report is checked for publication state before reuse."""
    report = tmp_path / "review-report.md"
    report.write_text("Outcome: APPROVE\n", encoding="utf-8")
    (tmp_path / "review-publication.pending").touch()
    (tmp_path / "oss-review-prior-report-safety").write_text(f"{report.name}\n", encoding="utf-8", newline="\n")

    result = _run(tmp_path, _block("modes/preflight.md", anchor), ARGUMENTS=report.name)

    assert result.returncode == 1, result.stderr
    assert "review publication has not passed the parent gates" in result.stdout


@_skip_no_bash
@pytest.mark.parametrize(
    ("mode", "marker"),
    [
        pytest.param("preflight", "DIRECT_PATH_MODE=false\nif [[", id="direct-mode"),
        pytest.param("preflight", 'echo "REPLY_MODE=true"', id="reply-mode"),
        pytest.param("scope-detection", "OTHER_CODE_FILES=", id="scope"),
    ],
)
def test_review_stops_on_refused_flag_append(tmp_path: Path, mode: str, marker: str) -> None:
    """A refused append must stop the block before it can advertise unrecorded routing flags."""
    report = tmp_path / "report.md"
    report.write_bytes(b"report\n")
    (tmp_path / "oss-review-prior-report-safety").write_bytes(f"{bash_path(report)}\n".encode())
    (tmp_path / "oss-review-changed-files-safety").write_bytes(b"package/module.py\n")
    (tmp_path / "oss-review-pr-tag-safety").write_bytes(b"7\n")
    prefix = (
        'python() { case "$2" in */find_review_report.py) return 0 ;; esac; '
        '[ "$3" != --append ] || return 7; command python "$@"; }\n'
    )
    done = _run(tmp_path, prefix + _block(f"modes/{mode}.md", marker), ARGUMENTS="7")
    assert done.returncode == 7, done.stdout + done.stderr
    assert "REVIEW_FILE=" not in done.stdout


@_skip_no_bash
def test_flag_parse_clears_prior_snapshot(tmp_path: Path) -> None:
    """Starting a report reply removes a crashed PR run's snapshot, CI directory and held CI gate."""
    report = tmp_path / "report.md"
    report.write_text(_LEGACY_REPORT, encoding="utf-8", newline="\n")
    sentinels = [tmp_path / f"oss-review-{name}-safety" for name in ("snap-dir", "ci-dir", "ci-gate")]
    for sentinel in sentinels:
        sentinel.write_text("old-pr\n", encoding="utf-8", newline="\n")
    shared = (
        'python() { case "$2" in */resolve_shared_path.py) printf "%s\\n" "$SHARED_DIR";; '
        '*) command python "$@";; esac; }\n'
    )
    result = _run(
        tmp_path,
        shared + _block("SKILL.md", "DIRECT_PATH_MODE=false\nif [["),
        ARGUMENTS=f"{bash_path(report)} --reply",
        CLAUDE_PLUGIN_ROOT=bash_path(_REVIEW.parents[1]),
        SHARED_DIR=bash_path(_PLUGIN / "skills/_shared"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert [sentinel.name for sentinel in sentinels if sentinel.exists()] == []


@_skip_no_bash
@pytest.mark.parametrize(
    ("shell", "body", "repo"),
    [
        pytest.param(_BASH, "Closes #40, fixes #41", "project", id="bash-two-issues"),
        pytest.param(
            _ZSH,
            "Closes #40, fixes #41",
            "project",
            id="zsh-two-issues",
            marks=pytest.mark.skipif(_ZSH is None, reason="zsh is not installed"),
        ),
        pytest.param(_BASH, "Closes #41", "2048", id="numeric-repository"),
        pytest.param(_BASH, "Closes #41", "true", id="boolean-repository"),
    ],
)
def test_duplicate_query_preserves_issue_numbers_and_string_names(
    snapshot: Path, tmp_path: Path, shell: str, body: str, repo: str
) -> None:
    """Each solving issue is queried separately with string repository coordinates and an integer issue."""
    meta = json.loads((snapshot / "pr-meta.json").read_text())
    owner = {"project": "owner", "2048": "2048", "true": "2048"}[repo]
    meta.update(body=body, url=f"https://github.com/{owner}/{repo}/pull/7")
    (snapshot / "pr-meta.json").write_text(json.dumps(meta), encoding="utf-8", newline="\n")
    stub = """
gh() {
  _ISSUE=""
  while [ "$#" -gt 0 ]; do
    case "$1:$2" in
      -F:owner=2048|-F:repo=2048|-F:repo=true) echo typed-repository-name >&2; return 91 ;;
      -F:number=*) _ISSUE="${2#number=}" ;;
    esac
    shift
  done
  case "$_ISSUE" in
    40) printf '%s' '{"data":{"repository":{"issue":{"state":"OPEN","closedByPullRequestsReferences":{"nodes":[]}}}}}' ;;
    41) printf '%s' '{"data":{"repository":{"issue":{"state":"CLOSED","url":"https://github.com/owner/project/issues/41","closedByPullRequestsReferences":{"nodes":[{"number":9,"state":"MERGED","url":"https://github.com/owner/project/pull/9"}]}}}}}' ;;
    *) echo invalid-issue-number >&2; return 92 ;;
  esac
}
git() { return 0; }
"""
    result = _run(tmp_path, stub + _block("modes/acceptance-gate.md", "DUPLICATE_HIT=false"), shell=shell)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "duplicate=true" in result.stdout
    assert "Duplicate check unavailable" not in result.stdout
    assert result.stderr == ""


@_skip_no_bash
@pytest.mark.parametrize(
    ("available", "fetch_exit", "expected"),
    [
        pytest.param(True, "0", 0, id="base-present"),
        pytest.param(False, "0", 0, id="base-fetched"),
        pytest.param(False, "1", 1, id="base-unavailable"),
    ],
)
def test_blind_solve_fetches_base_only_when_missing(
    snapshot: Path, tmp_path: Path, available: bool, fetch_exit: str, expected: int
) -> None:
    """The executable blind preflight fetches an absent base from the frozen PR source."""
    (snapshot / "repo-source.txt").write_text("upstream\n", encoding="utf-8", newline="\n")
    stub = """
git() {
  printf '%s\\n' "$*" >> "$TMPDIR/base-calls"
  case "$1" in cat-file) [ "$AVAILABLE" = true ] ;; fetch) [ "$3" = upstream ] && return "$FETCH_EXIT" ;; *) return 92 ;; esac
}
"""
    result = _run(
        tmp_path,
        stub + _block("modes/blind-solve.md", "git cat-file -e"),
        AVAILABLE=str(available).lower(),
        FETCH_EXIT=fetch_exit,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert ("base commit unavailable" in result.stdout) == (expected != 0)
    calls = (tmp_path / "base-calls").read_text().splitlines()
    assert (
        calls
        == [f"cat-file -e {'b' * 40}^{{commit}}"]
        + {True: [], False: [f"fetch --no-tags upstream {'b' * 40}"]}[available]
    )


@_skip_no_bash
def test_codemap_forced_off_is_a_successful_skip(snapshot: Path, tmp_path: Path) -> None:
    """An invoking base checkout disables codemap without making the shell tool fail."""
    (tmp_path / "review-codemap-forced-off-safety").write_text("true\n", encoding="utf-8", newline="\n")
    stub = "git() { echo base-checkout; }\npython() { return 0; }\n"
    result = _run(tmp_path, stub + _block("SKILL.md", "_DETECT_CODEMAP="))
    assert result.returncode == 0, result.stdout + result.stderr


@_skip_no_bash
@pytest.mark.parametrize(
    "shell",
    [
        pytest.param(_BASH, id="bash"),
        pytest.param(_ZSH, id="zsh", marks=pytest.mark.skipif(_ZSH is None, reason="zsh is not installed")),
    ],
)
def test_real_worktree_is_clean_detached_and_discoverable(
    local_pr: tuple[Path, Path, str, str], tmp_path: Path, shell: str
) -> None:
    """The shipped recipe creates an actual detached PR checkout under the healer's default root."""
    checkout, _, base, head = local_pr
    (tmp_path / "oss-review-flags-safety").write_text(
        "DIRECT_PATH_MODE=false\nWT_ENABLED=true\n", encoding="utf-8", newline="\n"
    )
    result = _run(
        tmp_path,
        'cd "$CHECKOUT" || exit 1\n' + _block("SKILL.md", "git worktree add --detach"),
        shell=shell,
        CHECKOUT=bash_path(checkout),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    worktree = native_path((tmp_path / "oss-review-wt-safety").read_text().strip())
    assert worktree in list((checkout / ".claude/worktrees").glob("oss-*/"))
    assert "⚠" not in result.stdout, "healthy run: ignored tree, ownership marker written, shared link made"
    assert (checkout / ".worktrees" / worktree.name).resolve() == worktree.resolve()
    assert (Path(_git(worktree, "rev-parse", "--absolute-git-dir").strip()) / "ai-rig-managed").is_file()
    assert _git(worktree, "rev-parse", "HEAD") == head
    assert _git(worktree, "status", "--porcelain") == ""
    assert f"HEAD {head}\ndetached\n" in _git(checkout, "worktree", "list", "--porcelain") + "\n"
    assert _git(checkout, "rev-parse", "HEAD") == base


@_skip_no_bash
@pytest.mark.integration
@pytest.mark.skipif(not _can_link_directory(), reason="host cannot create directory symlinks")
def test_snapshot_creation_uses_shared_placement_alias(local_pr: tuple[Path, Path, str, str], tmp_path: Path) -> None:
    """The shipped scope recipe places and marks a snapshot through an in-repository alias."""
    checkout, _, _, head = local_pr
    placement = checkout / "trees"
    placement.mkdir()
    (checkout / ".claude").mkdir(exist_ok=True)
    (checkout / ".claude/worktrees").symlink_to(placement, target_is_directory=True)

    result = _snapshot_from(checkout, tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    worktree = native_path((tmp_path / "oss-review-wt-safety").read_text(encoding="utf-8").strip())
    assert worktree.resolve().parent == placement.resolve()
    assert _git(worktree, "rev-parse", "HEAD") == head
    admin = native_path(_git(worktree, "rev-parse", "--absolute-git-dir"))
    assert (admin / "ai-rig-managed").is_file()


@_skip_no_bash
def test_linked_checkout_snapshot_uses_primary_checkout(local_pr: tuple[Path, Path, str, str], tmp_path: Path) -> None:
    """A review launched inside a linked checkout snapshots under the primary checkout's ``.claude/worktrees``.

    A snapshot nested in the linked checkout would sit outside both sweep roots and inside a tree that can itself be
    swept. The recorded report root stays the invoking checkout, so deliverables land where the user ran the review.
    """
    checkout, _, base, head = local_pr
    linked = tmp_path / "linked"
    _git(checkout, "worktree", "add", "-q", "--detach", str(linked), base)

    result = _snapshot_from(linked, tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr
    worktree = native_path((tmp_path / "oss-review-wt-safety").read_text().strip())
    assert worktree.parent.resolve() == (checkout / ".claude/worktrees").resolve()
    assert not (linked / ".claude/worktrees").exists()
    assert native_path((tmp_path / "oss-review-orig-root-safety").read_text().strip()).resolve() == linked.resolve()
    assert (native_path(_git(worktree, "rev-parse", "--absolute-git-dir")) / "ai-rig-managed").is_file()
    assert _git(worktree, "rev-parse", "HEAD") == head


def test_review_exit_instructions_preserve_snapshot_files() -> None:
    """The shared review exit instructions leave the snapshot and its compaction checkpoint in place."""
    lines = (_PLUGIN / "skills/_shared/worktree-isolation.md").read_text(encoding="utf-8").splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("## §review"))
    end = next(index for index, line in enumerate(lines[start + 1 :], start + 1) if line.startswith("## "))
    section = lines[start + 1 : end]
    deletion = re.compile(r"\b(?:remove|delete|unlink|clear|rm)\b[^.;\n]*\b(?:snapshot|contract|checkpoint)\b", re.I)

    destructive = [
        line for line in section if deletion.search(line) or "--clear-owned" in line or 'action="remove"' in line
    ]
    assert destructive == []
    assert any('ExitWorktree(action="keep")' in line for line in section)
    preservation = "Leave every file in the snapshot in place, including the compaction contract"
    assert any(preservation in line for line in section)


def test_legacy_snapshot_exit_leaves_checkpoint_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The former cleanup command cannot unlink either snapshot checkpoint artifact."""
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    _git(checkout, "init")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "safety")
    writer = [sys.executable, "-I", str(_WRITER)]
    subprocess.run([*writer, "oss:review", "reply", "run", "preserve", "next"], cwd=checkout, check=True, timeout=60)
    contract = checkout / _CONTRACT_PATH
    owner = contract.with_suffix(".owner")
    contents = (contract.read_bytes(), owner.read_bytes())

    subprocess.run([*writer, "--clear-owned", "oss:review", "run"], cwd=checkout, check=True, timeout=60)

    assert (contract.read_bytes(), owner.read_bytes()) == contents


@pytest.mark.skipif(not _can_link_directory(), reason="host cannot create directory symlinks")
@pytest.mark.parametrize(
    "placement",
    [
        pytest.param(".claude/worktrees", id="current-root"),
        pytest.param(".worktrees", id="earlier-root"),
    ],
)
def test_snapshot_checkpoint_refuses_redirect_within_snapshot(tmp_path: Path, placement: str) -> None:
    """A snapshot checkpoint never enters a different directory through a checkout-owned link."""
    checkout = tmp_path / placement / "oss-review-7-example"
    reports = checkout / ".reports"
    reports.mkdir(parents=True)
    (checkout / ".temp").symlink_to(reports, target_is_directory=True)

    result = subprocess.run(
        [sys.executable, "-I", str(_WRITER), "oss:review", "reply", "run", "preserve", "next"],
        cwd=checkout,
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 1, result.stderr
    assert b"unsafe parent .temp" in result.stderr
    assert not list(reports.iterdir())


@_skip_no_bash
@pytest.mark.parametrize("newline", [pytest.param(b"\n", id="lf"), pytest.param(b"\r\n", id="crlf")])
def test_exit_checkpoint_requires_resolve_contract_as_well_as_liveness(tmp_path: Path, newline: bytes) -> None:
    """A resolve liveness entry by itself leaves review responsible for the delivery checkpoint."""
    worktree = tmp_path / ".worktrees/oss-review-x"
    worktree.mkdir(parents=True)
    (tmp_path / "oss-review-wt-safety").write_bytes(bash_path(worktree).encode() + newline)
    (tmp_path / "oss-review-pr-tag-safety").write_bytes(b"7" + newline)
    (tmp_path / "oss-resolve-active-safety").write_bytes(b"7" + newline)
    (tmp_path / "oss-review-run-dir-safety").write_bytes(b"review-run" + newline)
    checkpoint = _checkpoint("modes/post-agent.md", _DELIVERY_MARKER)

    deferred = _run(tmp_path, 'cd "$WORKTREE" || exit 1\n' + checkpoint, WORKTREE=bash_path(worktree))
    assert deferred.returncode == 3, deferred.stdout + deferred.stderr
    assert not (worktree / _CONTRACT_PATH).exists()
    assert not (tmp_path / _CONTRACT_PATH).exists()

    result = _run(tmp_path, checkpoint)

    assert result.returncode == 0, result.stdout + result.stderr
    contract = (tmp_path / _CONTRACT_PATH).read_text(encoding="utf-8")
    assert "- skill: oss:review · phase: delivery (after worktree exit)" in contract
    assert "- run-dir: review-run" in contract
    gate = _run(tmp_path, _block("modes/post-agent.md", "Step 7a gate skipped"))
    assert gate.returncode == 0, gate.stderr
    assert "Step 7a gate skipped" in gate.stdout


@_skip_no_bash
def test_followup_refresh_keeps_checkpoint_readable_with_crlf_sentinels(tmp_path: Path) -> None:
    """The follow-up refresh accepts CRLF inputs without invalidating the delivery checkpoint."""
    (tmp_path / "oss-review-pr-tag-safety").write_bytes(b"7\r\n")
    (tmp_path / "oss-review-run-dir-safety").write_bytes(b"review-run\r\n")
    report_dir = tmp_path / "review report"
    (tmp_path / "oss-review-report-dir-safety").write_bytes(bash_path(report_dir).encode() + b"\r\n")
    delivered = _run(tmp_path, _checkpoint("modes/post-agent.md", _DELIVERY_MARKER))
    assert delivered.returncode == 0, delivered.stdout + delivered.stderr

    refreshed = _run(tmp_path, _checkpoint("modes/post-agent.md", "# compaction boundary 3"))

    assert refreshed.returncode == 0, refreshed.stdout + refreshed.stderr
    verified = _run(tmp_path, 'python -I "$WRITER" --has-owned "oss:review" review-run', WRITER=bash_path(_WRITER))
    assert verified.returncode == 0, verified.stderr
    lines = (tmp_path / _CONTRACT_PATH).read_text(encoding="utf-8").splitlines()
    preserve = next(line for line in lines if line.startswith("- preserve: final-report="))
    report_path, pr = preserve.removeprefix("- preserve: final-report=").rsplit(", pr=", 1)
    assert native_path(report_path) == report_dir / "review-report.md"
    assert pr == "7"


@_skip_no_bash
def test_exit_checkpoint_preserves_active_resolve_contract(tmp_path: Path) -> None:
    """The no-reply path skips follow-up and preserves the same PR's active resolve contract."""
    for stem, value in (
        ("oss-review-pr-tag", "7"),
        ("oss-resolve-active", "7"),
        ("resolve-impl-dir", "run"),
        ("oss-review-flags", "REPLY_MODE=false"),
    ):
        (tmp_path / f"{stem}-safety").write_text(value + "\n", encoding="utf-8", newline="\n")
    result = _run(
        tmp_path,
        'python -I "$WRITER" "oss:resolve" applying run preserve next',
        WRITER=bash_path(_WRITER),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    contract = tmp_path / _CONTRACT_PATH
    owner = contract.with_suffix(".owner")
    contents = (contract.read_bytes(), owner.read_bytes())
    checkpoint = _checkpoint("modes/post-agent.md", _DELIVERY_MARKER)

    result = _run(tmp_path, checkpoint)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (contract.read_bytes(), owner.read_bytes()) == contents


@_skip_no_bash
def test_review_delivery_preserves_foreign_session_checkpoint(tmp_path: Path) -> None:
    """Delivery, follow-up refresh and completion leave a different session's valid checkpoint intact."""
    (tmp_path / "oss-review-pr-tag-safety").write_bytes(b"7\n")
    (tmp_path / "oss-review-run-dir-safety").write_bytes(b"review-run\n")
    written = _run(
        tmp_path,
        'python -I "$WRITER" "oss:resolve" applying run preserve next',
        WRITER=bash_path(_WRITER),
        CLAUDE_CODE_SESSION_ID="incumbent",
    )
    assert written.returncode == 0, written.stdout + written.stderr
    contract = tmp_path / _CONTRACT_PATH
    owner = contract.with_suffix(".owner")
    contents = (contract.read_bytes(), owner.read_bytes())

    delivered = _run(tmp_path, _checkpoint("modes/post-agent.md", _DELIVERY_MARKER))
    assert delivered.returncode == 0, delivered.stdout + delivered.stderr
    assert (contract.read_bytes(), owner.read_bytes()) == contents

    refreshed = _run(tmp_path, _checkpoint("modes/post-agent.md", "# compaction boundary 3"))
    assert refreshed.returncode == 0, refreshed.stdout + refreshed.stderr
    assert (contract.read_bytes(), owner.read_bytes()) == contents

    completed = _run(tmp_path, _checkpoint("modes/post-agent.md", "never clear a contract it owns"))
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert (contract.read_bytes(), owner.read_bytes()) == contents


@_skip_no_bash
@pytest.mark.integration
def test_detached_exit_keeps_checkpoint_readable_in_both_checkouts(
    local_pr: tuple[Path, Path, str, str], tmp_path: Path
) -> None:
    """Stage delivery in the invoking subdirectory before exit and retain the original snapshot checkpoint."""
    checkout, _, base, head = local_pr
    invoking = tmp_path / "invoking checkout"
    _git(checkout, "worktree", "add", "-q", "--detach", str(invoking), base)
    subdirectory = invoking / "subdirectory"
    subdirectory.mkdir()
    (tmp_path / "review-skill-dir-safety").write_text(bash_path(_REVIEW) + "\n", encoding="utf-8", newline="\n")

    created = _snapshot_from(subdirectory, tmp_path)
    assert created.returncode == 0, created.stdout + created.stderr
    worktree_path = (tmp_path / "oss-review-wt-safety").read_text(encoding="utf-8").strip()
    worktree = native_path(worktree_path)
    assert worktree.parent.resolve() == (checkout / ".claude/worktrees").resolve()
    assert _git(worktree, "rev-parse", "HEAD") == head

    allocation = 'cd "$WORKTREE" || exit 1\ndate() { printf "2026-01-02T03-04-05Z\\n"; }\n' + _block(
        "modes/agent-launch.md", "next_run_dir.py"
    )
    launched = _run(tmp_path, allocation, WORKTREE=worktree_path)
    assert launched.returncode == 0, launched.stdout + launched.stderr
    handoff = _run(
        tmp_path,
        'IFS= read -r RUN_DIR < "$TMPDIR/oss-review-run-dir-safety" || exit 1\n'
        'printf "finding\\n" > "$RUN_DIR/agent.md"',
    )
    assert handoff.returncode == 0, handoff.stderr

    assert _git(worktree, "status", "--porcelain", "--untracked-files=normal", "--ignored=matching") == ""
    run_dir = native_path((tmp_path / "oss-review-run-dir-safety").read_text(encoding="utf-8").strip())
    assert run_dir.is_absolute()
    assert run_dir.parent.resolve() == (invoking / ".temp/review").resolve()
    assert (run_dir / "agent.md").read_text(encoding="utf-8") == "finding\n"
    report_dir = native_path((run_dir / "report-dir.txt").read_text(encoding="utf-8").strip())
    assert report_dir.parent.resolve() == (invoking / ".reports/review/pr-7").resolve()

    # The checkpoints run in the snapshot; after exit the follow-up starts from the original subdirectory.
    (report_dir / "findings.jsonl").write_text('{"codex_eligible":false}\n', encoding="utf-8", newline="\n")
    checkpoints = (
        'set -e\ncd "$WORKTREE"\n'
        + _checkpoint("modes/agent-launch.md", "# boundary1:")
        + '\n[ "$PWD" = "$WORKTREE" ]\n'
        + _checkpoint("modes/post-agent.md", "# boundary2:")
    )
    checkpointed = _run(tmp_path, checkpoints, WORKTREE=bash_path(worktree))
    assert checkpointed.returncode == 0, checkpointed.stdout + checkpointed.stderr
    contract = worktree / ".temp/state/skill-contract.md"
    contract_lines = contract.read_text(encoding="utf-8").splitlines()
    assert any(
        native_path(line.removeprefix("- run-dir: ")).resolve() == run_dir.resolve()
        for line in contract_lines
        if line.startswith("- run-dir: ")
    )
    owner = contract.with_suffix(".owner")
    contents = (contract.read_bytes(), owner.read_bytes())
    delivery = _checkpoint("modes/post-agent.md", _DELIVERY_MARKER)
    snapshot_subdir = worktree / "navigated"
    snapshot_subdir.mkdir()
    prepared = _run(tmp_path, 'cd "$WORKTREE" || exit 1\n' + delivery, WORKTREE=bash_path(snapshot_subdir))
    assert prepared.returncode == 0, prepared.stdout + prepared.stderr
    assert (contract.read_bytes(), owner.read_bytes()) == contents
    session = invoking / "subdirectory" / _CONTRACT_PATH
    text = session.read_text(encoding="utf-8")
    assert "- skill: oss:review" in text
    preserve = next(line for line in text.splitlines() if line.startswith("- preserve: final-report="))
    report_path = preserve.removeprefix("- preserve: final-report=").rsplit(", pr=", 1)[0]
    assert native_path(report_path) == report_dir / "review-report.md"
    assert "Step 8" in text
    assert "Step 7a" in text
    (tmp_path / "oss-review-invoking-cwd-safety").write_bytes((bash_path(snapshot_subdir) + "\n").encode())
    refused = _run(tmp_path, 'cd "$WORKTREE" || exit 1\n' + delivery, WORKTREE=bash_path(worktree))
    assert refused.returncode == 3, refused.stdout + refused.stderr
    assert "Delivery checkpoint deferred" in refused.stdout
    assert not (snapshot_subdir / _CONTRACT_PATH).exists()
    assert (contract.read_bytes(), owner.read_bytes()) == contents
    reply_cleanup = _checkpoint("modes/post-agent.md", "never clear a contract it owns")
    replied = _run(tmp_path, 'cd "$ORIGINAL_CWD" || exit 1\n' + reply_cleanup, ORIGINAL_CWD=bash_path(subdirectory))
    assert replied.returncode == 0, replied.stdout + replied.stderr
    assert not session.exists()

    (tmp_path / "oss-review-wt-safety").unlink()
    (tmp_path / "oss-review-orig-root-safety").unlink()
    (tmp_path / "oss-review-flags-safety").write_text("WT_ENABLED=false\n", encoding="utf-8", newline="\n")
    restore = _block("modes/post-agent.md", "original report-dir record unavailable")
    followup = _block("modes/post-agent.md", "# compaction boundary 3")
    freeze_reply = _block("modes/reply.md", "REPLY_OUT=")
    cleanup = _block("modes/post-agent.md", "never clear a contract it owns")
    followup_script = "\n".join(("set -e", 'cd "$ORIGINAL_CWD"', restore, followup, freeze_reply, cleanup))
    closed = _run(tmp_path, followup_script, ORIGINAL_CWD=bash_path(subdirectory))
    assert closed.returncode == 0, closed.stdout + closed.stderr
    assert not session.exists()
    restored_flags = (tmp_path / "oss-review-flags-safety").read_text(encoding="utf-8").splitlines()
    assert [flag for flag in restored_flags if flag.startswith("WT_ENABLED=")][-1:] == ["WT_ENABLED=true"]
    reply_path = native_path((tmp_path / "oss-review-reply-out-safety").read_text(encoding="utf-8").strip())
    assert reply_path.parent.parent.resolve() == (invoking / ".temp").resolve()

    relaunched = _run(tmp_path, allocation, WORKTREE=worktree_path)
    assert relaunched.returncode == 0, relaunched.stdout + relaunched.stderr
    second_run = native_path((tmp_path / "oss-review-run-dir-safety").read_text(encoding="utf-8").strip())
    assert second_run.parent.resolve() == run_dir.parent.resolve()
    assert second_run.resolve() != run_dir.resolve()


@_skip_no_bash
def test_linked_checkout_snapshot_without_verifiable_primary_blocks(
    local_pr: tuple[Path, Path, str, str], tmp_path: Path
) -> None:
    """With a separate git directory Git names no primary checkout, so no snapshot is created anywhere."""
    checkout, _, base, _ = local_pr
    _git(checkout, "init", "--separate-git-dir", str(tmp_path / "metadata"))
    linked = tmp_path / "linked"
    _git(checkout, "worktree", "add", "-q", "--detach", str(linked), base)

    result = _snapshot_from(linked, tmp_path)

    assert result.returncode != 0
    assert "! BLOCKED — primary checkout unavailable" in result.stdout
    assert list(tmp_path.rglob(".claude/worktrees")) == []


def _snapshot_from(directory: Path, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run the shipped snapshot block from ``directory`` with the ``--worktree`` gate open."""
    (tmp_path / "oss-review-flags-safety").write_text(
        "DIRECT_PATH_MODE=false\nWT_ENABLED=true\n", encoding="utf-8", newline="\n"
    )
    script = 'cd "$CHECKOUT" || exit 1\n' + _block("SKILL.md", "git worktree add --detach")
    return _run(tmp_path, script, CHECKOUT=bash_path(directory))


@_skip_no_bash
@pytest.mark.parametrize("batch", ["review", "verify", "consolidate", "reply"])
def test_wakeup_joins_a_batch_without_earlier_watch_files(tmp_path: Path, batch: str) -> None:
    """Each batch's persisted watch rows are sufficient to join its completed output."""
    (tmp_path / "oss-review-run-dir-safety").write_text(bash_path(tmp_path) + "\n", encoding="utf-8", newline="\n")
    result_path = tmp_path / "completed.md"
    result_path.write_text("evidence\n", encoding="utf-8")
    watch = tmp_path / f"agent-watch-{batch}.tsv"
    watch.write_text(f"worker\t{bash_path(result_path)}\t1800\n", encoding="utf-8", newline="\n")
    result = _run(tmp_path, _block("modes/agent-launch.md", 'agent_watch.py" --state-dir'))
    assert result.returncode == 0, result.stdout + result.stderr
    assert [(row["batch"], row["status"]) for row in json.loads(result.stdout)["agents"]] == [(batch, "done")]
