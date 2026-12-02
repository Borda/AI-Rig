#!/usr/bin/env python
"""Report what oss:resolve did with each review finding back to the review that raised it.

``oss:resolve`` consumes a review report from ``.reports/review/pr-<N>/run-<NNN>/``. When it finishes, this script
appends one JSON line per selected item that carries a review ``finding_id`` to ``resolution.jsonl`` in that same
review directory. The next ``oss:review`` of the PR reads the file, so it can confirm earlier fixes at the new head and
avoid re-reporting findings resolve already rejected with evidence.

Each record: ``finding_id``; the finding's ``title``, ``section``, ``file`` and ``line`` (so a later review can match
on location and claim, since a reworded title mints a different id); ``item_id``; ``shared_with_github`` (true when
the finding was folded into a GitHub item, so the verdict covers the combined item, not the finding alone);
``verdict`` (``fixed``, ``self-resolved``, ``rejected``, ``skipped`` or ``pending``); ``sha`` (short commit hash when
one carries the item, else ``""``); ``why`` (the challenge or skip reason); and ``run`` (the resolve run directory
name, so re-running this script for the same run appends nothing new).

``fixed`` and ``self-resolved`` need implementation evidence, not only a challenge that accepted the item: a Phase 2
commit, a Codex-direct item record, or a ``[resolve No.<id>]`` commit after ``--base-sha``. Grouped mode requires
landed item evidence from replay on the current branch. An item left unapplied is reported ``pending``.
A ``rejected`` verdict records that resolve's challenger affirmatively refuted the finding.
Unavailable evidence stays ``unverified``; later fixes stay
``already-fixed``. The next review re-checks them
at the new head.

Inputs are the run's own durable records, never retyped by the orchestrator: ``action-items.jsonl``,
``selected-items.txt``, ``challenge-log.txt``, ``skipped-items.txt``, ``phase2-commits.jsonl``,
``c1-item-summary.tsv`` and ``merge-result.json`` in ``$IMPL_DIR``, plus the review's ``findings.jsonl`` (or resolve's
parsed ``report-findings.jsonl`` for an older report) for titles and locations.

consumers: plugins/cc_oss/skills/resolve/SKILL.md (Step 11); read back by plugins/cc_oss/skills/review/SKILL.md
(existing-report guard)

Usage:
    python "${CLAUDE_PLUGIN_ROOT}/bin/append_resolution.py" --impl-dir "$IMPL_DIR" \\
        --review-dir "$(dirname "$REPORT_FILE")" --base-sha "$BASE_SHA"

Exit codes:
    0 — appended (or nothing to append)
    1 — unreadable inputs or a missing review directory
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Final

# Make trusted bin siblings available when the entry point runs under python -I.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from resolve_group_replay import ABSORBED_RECORD, CommitReceipt, ReplayError  # noqa: E402

#: challenge-log ``resolution=`` value → verdict reported back to the review.
VERDICT_BY_RESOLUTION: Final = {
    "as-suggested": "fixed",
    "codex-direct": "fixed",
    "self-resolved": "self-resolved",
    "rejected": "rejected",
    "unverified": "unverified",
    "already-fixed": "already-fixed",
}
#: challenge-log.txt producer format (dispatch-prelude.md append block): fixed key order, free text only in the
#: last four fields — anchoring on the known keys keeps a reviewer's quoted ``x=1`` from splitting a field.
_LOG_LINE_RE: Final = re.compile(
    r"^id=(?P<id>\d+) resolution=(?P<resolution>\S+) evidence=(?P<evidence>\S+) suggestion=(?P<suggestion>\S+)"
    r" finding=(?P<finding>.*?) evidence_why=(?P<evidence_why>.*?) suggestion_why=(?P<suggestion_why>.*?)"
    r" detail=(?P<detail>.*)$"
)


def parse_challenge_log(text: str) -> dict[int, dict[str, str]]:
    """Return the last challenge-log record per item id (later lines win, matching how resolve appends).

    >>> line = ("id=3 resolution=rejected evidence=REJECT suggestion=— finding=a=1"
    ...         " evidence_why=gone now suggestion_why=— detail=x")
    >>> parse_challenge_log(line)[3]["evidence_why"]
    'gone now'
    """
    records: dict[int, dict[str, str]] = {}
    for line in text.splitlines():
        match = _LOG_LINE_RE.match(line.strip())
        if match:
            records[int(match["id"])] = {key: value.strip() for key, value in match.groupdict().items()}
    return records


def parse_skipped(text: str) -> dict[int, str]:
    """Return skip reasons per item id from the tab-separated ``skipped-items.txt``."""
    skipped: dict[int, str] = {}
    for line in text.splitlines():
        item_id, _, reason = line.partition("\t")
        if item_id.strip().isdigit():
            skipped[int(item_id)] = reason.strip()
    return skipped


def commit_for(item_id: int, cwd: Path, base_sha: str = "") -> str:
    """Return the short hash of the newest commit tagged ``[resolve No.<id>]``, or ``""`` when none carries it.

    Item ids restart at 1 every resolve run, so the search is limited to commits after ``base_sha`` (the run's starting
    head) whenever it is known; otherwise a commit from an earlier run on the same branch would match.
    """
    if base_sha.startswith("-"):
        return ""
    rev_range = [f"{base_sha}..HEAD"] if base_sha else []
    try:
        out = subprocess.run(  # noqa: S603 - argv list, no shell
            ["git", "log", "-1", "--format=%h", "--fixed-strings", f"--grep=[resolve No.{item_id}]", *rev_range],  # noqa: S607 - git resolved via PATH on purpose
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def _read_jsonl(path: Path) -> list[dict]:
    """Read one JSON object per non-blank line; a missing file reads as empty."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def implemented_ids(impl_dir: Path) -> set[int]:
    """Return item ids this run actually implemented: Phase 2 commits plus Codex-direct items, minus unmerged ones."""
    done = {int(row["item_id"]) for row in _read_jsonl(impl_dir / "phase2-commits.jsonl") if row.get("sha")}
    c1_path = impl_dir / "c1-item-summary.tsv"
    if c1_path.exists():
        done |= set(parse_skipped(c1_path.read_text(encoding="utf-8")))
    result_path = impl_dir / "merge-result.json"
    if result_path.exists():
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if result.get("conflict"):
            done -= {int(result["conflict"]["item_id"]), *map(int, result.get("remaining") or [])}
    return done


def _git_succeeds(cwd: Path, *args: str) -> bool:
    """Check a read-only Git predicate without using unchecked output."""
    proc = subprocess.run(  # noqa: S603 - argv list, no shell
        ["git", *args],  # noqa: S607 - git resolved via PATH on purpose
        cwd=cwd,
        capture_output=True,
        check=False,
        timeout=15,
    )
    return proc.returncode == 0


def _absorbed_commits(impl_dir: Path, cwd: Path, receipts: dict[str, CommitReceipt]) -> dict[int, str]:
    """Confirm fully absorbed items only when the replay's proven paths still match HEAD."""
    landed = set()
    for fence in impl_dir.glob("group-replay-fence-*.json"):
        _, items, fully_landed = json.loads(fence.read_text(encoding="utf-8"))
        if fully_landed is True:
            landed.update(items)
    paths: dict[str, dict[str, set[str]]] = {}
    for row in _read_jsonl(impl_dir / ABSORBED_RECORD):
        item, path, group = row["item"], row["path"], row["group"]
        if item not in landed:
            continue
        carriers = paths.setdefault(item, {}).setdefault(path, set())
        receipt = receipts.get(group)
        if receipt and _git_succeeds(
            cwd, "--literal-pathspecs", "diff", "--quiet", "--ignore-submodules=none", receipt.head, "HEAD", "--", path
        ):
            carriers.add(receipt.head)
    confirmed = {}
    for item, carriers_by_path in paths.items():
        if all(carriers_by_path.values()):
            single_commit = set.intersection(*carriers_by_path.values())
            confirmed[int(item)] = min(single_commit, default="")[:12]
    return confirmed


def grouped_commits(impl_dir: Path, cwd: Path) -> dict[int, str]:
    """Return only grouped items proven by replay and reachable from this checkout's HEAD."""
    receipts = {}
    for path in sorted(impl_dir.glob("group-replay-receipt-*.txt")):
        receipt = CommitReceipt.read(path)
        if not receipt.proof_pending and _git_succeeds(cwd, "merge-base", "--is-ancestor", receipt.head, "HEAD"):
            receipts[path.stem.removeprefix("group-replay-receipt-")] = receipt
    confirmed = _absorbed_commits(impl_dir, cwd, receipts)
    confirmed.update({int(item): receipt.head[:12] for receipt in receipts.values() for item in receipt.items})
    return confirmed


def _verdict(entry: dict[str, str], implemented: bool, sha: str, *, grouped: bool) -> tuple[str, str]:
    """Combine the challenge verdict with implementation evidence into the reported ``(verdict, why)``."""
    verdict = VERDICT_BY_RESOLUTION.get(entry.get("resolution", ""), "")
    if verdict in ("rejected", "unverified", "already-fixed"):
        return verdict, entry.get("evidence_why", "")
    why = entry.get("suggestion_why", "")
    if verdict in ("fixed", "self-resolved") and not (implemented or sha):
        missing = "no landed group receipt for this item" if grouped else "no implementation record for this item"
        return "pending", f"accepted at challenge; {missing}"
    if not verdict:
        verdict = "fixed" if (implemented or sha) else "pending"
    return verdict, why


def _finding_records(item: dict, by_finding: dict[str, dict], outcome: dict) -> list[dict]:
    """Attach each survivor or folded finding's claim and location to the item's common resolution outcome.

    Examples:
        >>> item = {"finding_id": "root", "merged_finding_ids": ["symptom"], "summary": "Missing cleanup"}
        >>> findings = {"symptom": {"title": "Capacity leak", "file": "worker.py", "line": 12}}
        >>> records = _finding_records(item, findings, {"verdict": "fixed"})
        >>> [(row["finding_id"], row["file"], row.get("folded_into"), row["verdict"]) for row in records]
        [('root', '', None, 'fixed'), ('symptom', 'worker.py', 'root', 'fixed')]
    """
    records = []
    for finding_id in [item["finding_id"], *(item.get("merged_finding_ids") or [])]:
        finding = by_finding.get(str(finding_id), {})
        record = {
            "finding_id": finding_id,
            "title": finding.get("title") or item.get("summary", ""),
            "section": finding.get("section", ""),
            "file": finding.get("file") or item.get("file", ""),
            "line": finding.get("line") or item.get("line", ""),
            **outcome,
        }
        if finding_id != item["finding_id"]:
            record["folded_into"] = item["finding_id"]
        records.append(record)
    return records


def build_records(
    impl_dir: Path, run: str, cwd: Path, *, findings: Path | None = None, base_sha: str = "", commit_mode: str = "each"
) -> list[dict]:
    """Build resolution records for each selected review item and every finding folded into it."""
    items = {int(record["id"]): record for record in _read_jsonl(impl_dir / "action-items.jsonl")}
    by_finding = {str(f.get("id")): f for f in _read_jsonl(findings)} if findings else {}
    selected_path = impl_dir / "selected-items.txt"
    selected_text = selected_path.read_text(encoding="utf-8") if selected_path.exists() else ""
    selected = [int(tok) for tok in selected_text.split() if tok.isdigit()]
    log_path, skip_path = impl_dir / "challenge-log.txt", impl_dir / "skipped-items.txt"
    log = parse_challenge_log(log_path.read_text(encoding="utf-8")) if log_path.exists() else {}
    skipped = parse_skipped(skip_path.read_text(encoding="utf-8")) if skip_path.exists() else {}
    grouped = grouped_commits(impl_dir, cwd) if commit_mode == "grouped" else {}
    ordinary = commit_mode in {"each", "all", "stage"}
    implemented = implemented_ids(impl_dir) if ordinary else set(grouped)
    records = []
    for item_id in selected:
        item = items.get(item_id)
        if not item or not item.get("finding_id"):
            continue
        entry = log.get(item_id, {})
        closed = item_id in skipped or VERDICT_BY_RESOLUTION.get(entry.get("resolution", "")) in (
            "rejected",
            "unverified",
            "already-fixed",
        )
        sha = ""
        if not closed:
            sha = commit_for(item_id, cwd, base_sha) if ordinary else grouped.get(item_id, "")
        verdict, why = _verdict(entry, item_id in implemented, sha, grouped=commit_mode == "grouped")
        if item_id in skipped:
            verdict, why = "skipped", skipped[item_id]
        records.extend(
            _finding_records(
                item,
                by_finding,
                {
                    "item_id": item_id,
                    "shared_with_github": item.get("location") != "report",
                    "verdict": verdict,
                    "sha": sha,
                    "why": why,
                    "follow_up": entry.get("detail", "") if verdict == "unverified" else "",
                    "closure_evidence": entry.get("detail", "") if verdict == "already-fixed" else "",
                    "run": run,
                },
            )
        )
    return records


def main(argv: list[str] | None = None) -> int:
    """Append this resolve run's per-finding outcomes to the review directory's resolution ledger."""
    parser = argparse.ArgumentParser(description="Append oss:resolve outcomes to the review's resolution.jsonl.")
    parser.add_argument("--impl-dir", required=True, help="resolve $IMPL_DIR holding the run's records")
    purpose = parser.add_mutually_exclusive_group(required=True)
    purpose.add_argument("--review-dir", help="review report directory (.reports/review/pr-N/run-NNN)")
    purpose.add_argument("--grouped-ids", action="store_true", help="list confirmed grouped item ids without writing")
    parser.add_argument("--repo", default=".", help="git checkout holding the run's commits")
    parser.add_argument("--base-sha", default="", help="head when this resolve run started; scopes the commit lookup")
    parser.add_argument("--commit-mode", choices=("each", "grouped", "all", "stage", "unset"), default="each")
    args = parser.parse_args(argv)
    if args.base_sha.startswith("-"):
        print("! BLOCKED — --base-sha must not start with '-'", file=sys.stderr)
        return 1
    try:
        impl_dir, cwd = Path(args.impl_dir), Path(args.repo)
        if args.grouped_ids:
            for item in sorted(grouped_commits(impl_dir, cwd)):
                print(item)
            return 0
        review_dir = Path(args.review_dir)
        if not review_dir.is_dir():
            raise OSError(f"review directory {review_dir.as_posix()} not found")
        candidates = (review_dir / "findings.jsonl", impl_dir / "report-findings.jsonl")
        findings = next((p for p in candidates if p.is_file() and p.stat().st_size), None)
        records = build_records(
            impl_dir, impl_dir.name, cwd, findings=findings, base_sha=args.base_sha, commit_mode=args.commit_mode
        )
    except (OSError, ValueError, KeyError, TypeError, ReplayError, subprocess.TimeoutExpired) as exc:
        print(f"! BLOCKED — cannot read resolve records: {exc}", file=sys.stderr)
        return 1
    ledger = review_dir / "resolution.jsonl"
    done = set()
    if ledger.exists():
        for line in ledger.read_text(encoding="utf-8").splitlines():
            if line.strip():
                prior = json.loads(line)
                done.add((prior.get("run"), prior.get("finding_id")))
    fresh = [rec for rec in records if (rec["run"], rec["finding_id"]) not in done]
    if fresh:
        with ledger.open("a", encoding="utf-8", newline="\n") as handle:
            handle.writelines(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n" for rec in fresh)
    print(f"resolution.jsonl: +{len(fresh)} record(s) → {ledger.as_posix()}")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
