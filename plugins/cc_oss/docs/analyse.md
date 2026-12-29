# OSS — /oss:analyse

[📖 OSS README](../README.md)

Reference for `/oss:analyse`, the command I would start a maintainer day with: it triages issues, PRs and discussions, scores repository vitality and traces fix lineage. It only reads and reports, so it is a safe first thing to try.

| At a glance |  |
| -- | -- |
| Covers | Issue, PR and discussion triage, repository vitality, fix lineage |
| Related | [/oss:review](review.md) · [agents reference](agents.md) · [troubleshooting](troubleshooting.md) |

______________________________________________________________________

<a id="-skills-reference"></a>

## 🔧 Skills reference

<a id="oss-analyse"></a>

### /oss:analyse

| Item | Detail |
| -- | -- |
| Use when | You need a structured summary of a GitHub issue, PR or discussion, a repository vitality scorecard, or release fix lineage |
| Invocation | `/oss:analyse 123`, `/oss:analyse vitality`, `/oss:analyse ecosystem`, `/oss:analyse evolution` or `/oss:analyse path/to/report.md` |
| Produces | A report under `.reports/analyse/` and a plain-text `Next:` list of suggested commands |

Safety and fetching rules:

- Issue/discussion reproduction requires the parent to show the exact snippet and command, then obtain approval.
  - The snippet is scanned first and runs through the PR-code guard (disposable copy, sandbox, cleared environment).
  - Running without a sandbox is the user's explicit choice.
- PR analysis always refreshes general conversation, review bodies and inline comments.
- Discussion fetching merges both pagination levels with 200-comment/200-total-reply caps and explicitly reports incomplete evidence.

Analyse GitHub threads + repo vitality + release evolution. Accepts issue/PR number, keyword `vitality`, keyword `ecosystem`, keyword `evolution`, or path to saved report file.

**Execution architecture** — animated diagram of fans, joins and gates.

![/oss:analyse execution architecture: fans, joins and gates (animated)](../assets/images/analyse-arch.svg)

**Purpose:** Structured actionable summary of any GitHub thread, or broad view of open work. No need to read every comment yourself.

- The run ends with the report and a plain-text `Next:` list of suggested commands (for a PR: `/oss:review`, `/oss:resolve`, a reply draft); it never asks a follow-up question.
- Every thread report header carries a bare `Link:` URL (issue, PR or discussion), so the delivered header table is clickable.

**Auto-invokes when:**

- User gives GitHub issue/PR number (`#N`) or `github.com` URL + asks analyze/summarize/triage.
- User asks "is this repo healthy" or vitality stats.
- User asks which release introduced the features that later releases fixed, or for a fix-lineage / feature burn-up chart.

**Invocation:**

```text
/oss:analyse 123                # issue, PR, or discussion by number
/oss:analyse vitality           # repo vitality: 9-axis health scorecard, duplicate clustering, raw data JSONL
/oss:analyse vitality --quick   # fast daily scorecard: core scoring only, skips codex + adversarial passes
/oss:analyse ecosystem          # dependency health, upstream compatibility
/oss:analyse evolution          # feature × fix lineage across releases of this repo (asks for the release scope)
/oss:analyse evolution owner/repo v1.0.0->v2.0.0   # another repo, explicit range
/oss:analyse path/to/report.md  # re-analyse a saved report
```

**Flags:**

| Flag | Effect |
| -- | -- |
| `--reply` | Draft a contributor-facing response after analysis (routed through `oss:shepherd` for voice consistency). For a PR it can be posted as one GitHub review with inline comments after you approve it. |
| `--quick` | Vitality only: fast daily scorecard — skips Codex independent review + adversarial rework loop, reduces to 4 spawns. Full (reviewed) mode = default; confidence is lower in quick mode |
| `--full` | Evolution only: rebuild the scan store from scratch; keeps the clone, your `overrides.csv` and saved LLM verdicts |
| `--break-lock` | Evolution only: remove a store lock the run cannot prove stale (another host, or native Windows), after you confirm |
| `--adjudicate` | Evolution only: let an LLM decide fix rows whose evidence is ambiguous; off by default until the Phase 0 evaluation shows it helps |
| `--bug-labels "<a,b>"` | Evolution only: replace the default bug label set (`bug`, `type: bug`, `kind/bug`, `type/bug`) for the open-bugs line |
| `--tag-prefix "<p>"` | Evolution only: scan one package of a monorepo whose tags carry a prefix (`pkg-v1.2.0` → `pkg-v`); the package gets its own store and report |
| `--keep "<items>"` | Append quoted string to compaction contract's `preserve:` line — items survive auto-compact mid-run (advanced; long multi-agent sessions) |

Flag parsing, shared by analyse, review, and resolve:

- The shared parser recognizes flag names case-insensitively across whitespace separators.
- Quoted text stays data, and a standalone `--` ends flag detection.
- Helper callers must put a literal `--` before the raw argument blob.
- Contract cleanup refuses linked or out-of-project state directories before deleting anything.

**What it does:**

- **Thread number:** fetches issue/PR, reads all comments, classifies thread type (bug report, feature request, question, duplicate, stale), produces a structured summary: what asked, current state, action needed from you, and — with `--reply` — a draft response.
  - With a codemap index, symbols/modules named in the thread are existence-checked; identifiers that no longer resolve flag the issue as referencing stale code (with a likely rename target when codemap suggests one).
  - PR mode leads with a **vitality** verdict — is the PR's intent still aligned with the current codebase and worth pushing forward — built for long-stale PRs where the base drifted.
    - `bin/pr_drift.py` measures last-push age, commits the base gained, and which touched files changed or vanished on base since the merge base.
    - The verdict is `ALIVE`, `REVIVE-MINOR`, `REVIVE-MAJOR` (push forward only with named rework), `SUPERSEDED`, `OBSOLETE` or `UNCLEAR`, each citing its evidence.
    - A fresh, undrifted PR gets a one-line `ALIVE`.
    - `SUPERSEDED` and `OBSOLETE` verdicts offer a close-with-thanks reply instead of review.
  - PR mode with `--reply` turns the draft into one GitHub review, as [`/oss:review --reply`](review.md) does.
    - Each finding about a line in the diff becomes an inline comment there; every other finding is listed in the review text.
    - The report header names the commit it was written for. If the PR has new commits since, or a saved report names no commit, every finding is listed in the review text. The approval question says so, also for a reply without findings.
    - Findings another reviewer already posted inline are left out and named in the terminal summary.
    - A draft whose findings cannot all be read is written once more. If that fails too, nothing is posted and you get the reason and the draft path.
    - You see the full text and approve it once. If you decline, nothing is posted and the draft stays in its run's own folder under `.reports/analyse/thread/`.
    - The review only comments: it never approves, closes or requests changes.
  - For an issue or a discussion, `--reply` writes a draft for you to post yourself.
  - PR mode reads review bodies and inline code comments, expands findings a bot collapsed into a `<details>` block, and merges the same finding when it recurs across review rounds.
  - The duplicate search works in steps:
    1. It reads a 400-character body snippet of every candidate, so a duplicate call rests on the reported failure rather than title words.
    2. It then fetches the full thread of up to 3 candidates to confirm each: the potential duplicates first, then numbers cited in the thread, then the closest related candidates in the same component, which are promoted when their body or comments show the same failure or root cause.
    3. An unconfirmed one is marked `(snippet only)` with "verify, then close".
  - Choosing the canonical:
    - The canonical is the item a maintainer named, else the strongest failure match, the analysed item included.
    - Candidates whose fetched bodies or comments establish the same root cause are an equal match, and closer symptom wording never makes one stronger.
    - At an equal match a candidate that itself defers to another issue loses; when two or more potential duplicates are all unconfirmed, no canonical is named until the fetch confirms one.
  - Listing:
    - Once the canonical is determined and two or more potential duplicates remain, only the canonical (or the next-ranked candidate by the same order when the canonical is the analysed item) stays under Potential Duplicates.
      - Every other one, including a candidate whose fetched comments defer to another report, moves under Related as itself a duplicate of the canonical, with an action to close against it and `(snippet only)` where applicable.
    - When the canonical is undetermined, every potential duplicate stays listed.
    - A number cited in the thread but absent from the search results is listed as related and unverified until its fetched body shows the same failure.
- **`vitality`:** pulls open issues + PRs and scores the repo across 9 axes (Axes 1–8 plus Axis 9 Trajectory).
  - It clusters duplicates and flags threads stale beyond the project threshold.
  - It gives a prioritised triage list with a weighted Health Score % (🟢 ≥ 70%, 🟡 40–69.9%, 🔴 < 40%) and one Top Risk axis.
  - All raw API data is saved to a JSONL file beside the report.
  - When the bridge reports a Codex quota stop, the run makes no further Codex review call.
  - The adversarial rework passes continue with the challenger alone, and the report says Codex was blocked by quota rather than timed out.
  - The same holds when the challenger reports that its own Codex cross-check stopped on quota: later passes skip both the Codex review and the challenger's cross-check.
  - With a codemap index the report gains an Open-PR Overlap note (pairwise changed-file overlap plus per-PR notes for PRs touching a high-coupling module) and a Structural Constraints block (highest-blast-radius modules, collision/degraded/stale index signals).
  - Every codemap signal is optional — no index or plugin absent → GitHub-only behavior, gap flagged inline, never blocks.
- **`evolution`:** traces which features each fix repairs and which release introduced them.
  - It reads the changelog ("Added", "Changed", "Fixed" sections; conventional-commit fallback for releases without one).
  - It links entries to commits (SHA, PR, closing issue, then a low-confidence text match).
  - It blames the lines each fix changed (SZZ, source files only).
  - The result is a feature × fix association matrix with two views:
    - A soft view (each fix sums to 1, for release totals).
    - A binary view (one fix can repair several features; only blame, changelog-text, LLM or manual evidence counts as a link, while symbol, file and inherited overlap stay in the soft view).
  - The report shows a fix-flow Sankey and release heatmap coloured by origin age (previous release, 2–5 back, legacy), the most-fixed features, a burn-up of features, fixes and approximate open bugs, a same-cycle panel for bugs fixed before they shipped, and every fix it could not place (`unlinked`, `unattributable`, `timed_out`, `unadjudicated`, `unknown`).
  - All charts are inline SVG in one self-contained HTML file; no CDN, no script. A Markdown report with static SVGs sits beside it.
  - Results live in a durable store, `.evolution/<host>/<owner>/<repo>/`, outside every TTL sweep.
    - A rerun resumes an interrupted scan, adds new releases, and rescores from stored evidence without blaming again.
    - Correct any cell in `overrides.csv` (`fix_id,column_id,assert|deny,note`); corrections survive reruns and `--full`.
  - Scoring weights stay provisional until they are checked against hand-labelled fixes with `bin/evolution_eval.py`; the report says so while they are.
  - With `--adjudicate`, a model settles rows the scores leave ambiguous.
    - It names a feature only when blame backs it: a blamed commit in that feature's footprint, a link inherited through an earlier fix, or, for an add-only fix, a blamed context line; otherwise it answers unknown.
    - `bin/evolution_scan.py render-request` writes such a request from fix specs, for replaying one by hand.

**Sample vitality scorecard (terminal output):**

```text
# Repo Vitality — example/mylib
**Skill:** oss:analyse v0.7.0 · **Generated:** 2026-05-11T10-00-00Z

---

## Executive Summary

Project is in healthy condition (73%) with strong CI/CD and documentation.
Bus factor of 2 is the primary risk. Dependency update config absent.

**Health Score:** 73% 🟢 · 5 healthy · 4 warning · 0 critical · 0 unavailable (⚪)
**Top Risk:** Axis 3 Contributor health (conf 0.90) — bus factor = 2, one departure stalls merges

---

| # | Axis                 | Score  | Status | Key Signal                           |
|---|----------------------|--------|--------|--------------------------------------|
| 1 | Responsiveness       | 10.0   | 🟢     | median issue 1.2d, PR 0.8d; 94% ≤7d |
| 2 | Maintenance activity | 10.0   | 🟢     | last commit 3d, 18 commits/30d       |
| 3 | Contributor health   |  6.0   | 🟡     | bus factor 2, retention 67%          |
| 4 | Issue & PR health    |  5.0   | 🟡     | stale 18%, close 0.71, review 62%    |
| 5 | CI/CD & code quality | 10.0   | 🟢     | 5/5 checks, CI pass 95%              |
| 6 | Documentation        |  7.0   | 🟢     | 7/9 checkpoints                      |
| 7 | Governance           |  8.0   | 🟢     | 6/7 files, active maint 3/3          |
| 8 | Security posture     |  5.0   | 🟡     | dep-config: no, alerts: 403          |
| 9 | Trajectory           |  5.0   | 🟡     | pool -40%, TTM 2d->3d, P90 45d, dep 12% |
|   | **Total Score**      | **73%** |       |                                      |
```

**Output locations:**

- Thread analysis: `.reports/analyse/thread/`
- Vitality report: `.reports/analyse/vitality/`
- Ecosystem report: `.reports/analyse/ecosystem/`
- Evolution report: `.reports/analyse/evolution/<host>-<owner>-<repo>-<date>/` (`report.md`, `report.html`, SVGs); scan store: `.evolution/<host>/<owner>/<repo>/` (never auto-deleted)

> [!NOTE]
>
> GitHub API responses are cached in `.cache/gh/` by number and date (30-day TTL) — repeated calls on the same thread are fast.

See also: [OSS — /oss:review](review.md) · [OSS — /oss:resolve](resolve.md) · [OSS — /oss:release](release.md) · [OSS — agents reference](agents.md) · [OSS — setup and configuration](configuration.md) · [OSS — troubleshooting](troubleshooting.md)
