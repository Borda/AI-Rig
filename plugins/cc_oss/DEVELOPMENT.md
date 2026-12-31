# oss — Development Reference

Technical detail for contributors, maintainers and agents. The user-facing guide is [README.md](README.md), and the reference pages under [docs/](docs/) hold usage, flags, agents, configuration and troubleshooting. This file keeps only what those pages leave out. Plugin authoring rules live in `plugins/CLAUDE.md`.

## Contents

- [Where the user-facing detail lives](#where-the-user-facing-detail-lives)
- [Behaviour notes (plugin-wide)](#behaviour-notes-plugin-wide)
- [Planning and delegation contract](#planning-and-delegation-contract)
- [Report templates and contributor credits](#report-templates-and-contributor-credits)
- [oss:review internals](#ossreview-internals)
- [oss:resolve internals](#ossresolve-internals)
- [oss:release internals](#ossrelease-internals)
- [oss:setup internals](#osssetup-internals)
- [Agent internals](#agent-internals)
- [Hooks, permissions and configuration internals](#hooks-permissions-and-configuration-internals)
- [Bin helper inventory](#bin-helper-inventory)
- [Audit log](#audit-log)
- [Evidence, validation and contribution notes](#evidence-validation-and-contribution-notes)
- [Review worktree and report-gate details](#review-worktree-and-report-gate-details)

## Where the user-facing detail lives

Anything a user needs to run oss is on a docs page. Edit it there, never here.

| Topic | Page |
| -- | -- |
| `/oss:analyse`: thread triage, duplicate search, vitality scoring, evolution, codemap signals | [docs/analyse.md](docs/analyse.md) |
| `/oss:review`: pipeline, acceptance gate (8 reject grounds, block table), flags, impact depth, dependency overlay | [docs/review.md](docs/review.md) |
| `/oss:resolve`: intake, phases, selection gate, dispatch, tests, push, guard rails, flags | [docs/resolve.md](docs/resolve.md) |
| `/oss:release`: modes, finding scope, waived changes, `--append`, publication safety | [docs/release.md](docs/release.md) |
| `/oss:setup`, permissions, hooks summary, audit log summary, PR-code guard, helper groups | [docs/configuration.md](docs/configuration.md) |
| Agent cards: `gh-scraper`, `repo-warden`, `oss:shepherd`, `oss:cicd-steward` | [docs/agents.md](docs/agents.md) |
| Symptoms and fixes | [docs/troubleshooting.md](docs/troubleshooting.md) |

## Behaviour notes (plugin-wide)

Code review reports include the full reviewed PR commit SHA and distinguish source judgment from verification readiness; historical abbreviated identities remain explicitly unavailable as full SHAs.

### Challenge loops

Independent challenge loops show the cumulative old/new table once per newly validated challenge, in the reply that ends that turn. Pending reviews and unrelated status updates do not repeat it; final handoffs retain their canonical Results table. Each open finding needs a recorded fix, escalation, or justified deferral; chat table timing has no machine-readable delivery receipt.

Adversarial workflow reviews include unchanged downstream consumers and the next ordinary user action, checking whether local success establishes the promised outcome and recording untested handoffs.

- Each round:
  - challenges and collects findings;
  - reports the cumulative old/new table;
  - resolves feasible authorized findings;
  - escalates unfixable `security`/`critical`/`high` findings.
- Rounds then repeat until clean, plateau/non-convergence or an eligible early stop (only low and nit findings open; outcome `converged-no-medium`, never clean), subject to authority, evidence, recurrence, stricter caller budgets and the default 4-round budget (not applied to an until-clean or resolve-all request).
- The table is `Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score`; open and fixed-pending-verification signatures split into old and new, while verified-fixed and rejected findings stay excluded.
- Security and critical have separate columns; score weights remain `20/10/6/4/2/1`.
- Empty rounds print no progress table.
- A 1,500-output-token reviewer target is hard only when the runtime supports it; findings are never dropped to meet it.
- Before the baseline review of a diff the parent or its resolver wrote, the author records an attestation (invariant, sibling routes, consumer, failing-before/passing-after check) and fixes the gaps it exposes; the reviewer never sees it and it never counts toward scoring.
- Each round's cost lands in an advisory `loop-metrics.jsonl`.
- Codemap: later query blocks reload saved gate choices and pass a stale-data freeze to nested query helpers and retries.

### Codemap reuse

Review prompts require fresh, successful, matching answers before skipping duplicate structural retrieval, retain each batch child's metadata, and distinguish static test/mock links from measured coverage. Source and test-quality review remains required.

Review and resolve test selection reload the owning invocation’s Codemap choice. Disabling structural lookup retains heuristic test plans and required verification; standalone helper calls retain ordinary provider defaults.

Resolve's evidence recheck resolves Git Bash verifier paths before native Windows file checks, preserving the recorded pointer. Conversion failures block without rewriting the item ledger; missing evidence or a changed source head disables confirmation.

Resolve's caller-context pre-loop groups selected items by canonical module: one live `rdeps` query per module, or none for a fresh cached answer, including an empty caller list.

- Reuse requires non-empty string Git identity and affirmative child completeness; `query_complete` takes precedence over legacy `exhaustive`, and missing metadata triggers a live query.
- Subsequent structural preparation reuses the file-to-module map only while index identity, file stamp, and requested files match.
- Cache stamps include the canonical index path; old path-free stamps safely miss instead of reusing another project's answer.
- Native Windows query output uses LF-safe scalar boundaries so CRLF cannot corrupt IDs, module names, or mapping reuse.
- Codemap source inspection remains legitimate when implementation details—not the already-answered structural fact—are needed.

## Planning and delegation contract

- Small implementation uses a concise plan, brief parent self-challenge (not independent), acceptance within existing authority, useful bounded execution ownership or indivisible parent execution, and consolidation with independent result challenge and relevant verification.
- Medium/large work retains independent plan challenge before acceptance.
- Approval prompts only for actual missing authority or protected decisions; reuse accepted parent plans and establish core acceptance before optional expansion.
- Validate a coherent bounded outcome or split it into smaller outcomes, then complete the active branch depth-first using a compact task map and context limited to the active piece, dependencies, and interfaces.
- Complete required leaf challenge and verification before dependent work; dependency-ready siblings with agreed stable interfaces and disjoint owners may proceed.
- Unknown causes or design choices first become bounded investigation or decision prerequisites; parent consolidation retains required gates.
- This replaces broadly open workstreams and far-ahead detail to reduce context, coordination, and rework; that benefit is expected, not measured.

## Report templates and contributor credits

Release drafts, remediation, review, and vitality reports use short descriptive fields with writing guidance in separate notes; finished output replaces those fields and omits template instructions.

Bound metadata variables, verdicts, and score formulas retain their existing formats.

- Paginated commit-associated PR discovery covers maintenance branches independently of the default-branch list; failed association reads remain coverage gaps.
- Individual contribution/profile steps apply only to humans; bots share one automated-contributions line in both inline and delegated release flows.

## oss:review internals

The pipeline, acceptance gate, flags, impact depth and dependency overlay are described on [docs/review.md](docs/review.md). Notes the page does not carry:

- **Overlay routing is read from the whole base branch.**
  - A package name from the PR body or code never qualifies for the overlay.
  - The review searches every base-branch file for index settings first.
  - A hit it has not parsed, such as `UV_INDEX_URL` set only in a CI workflow or a Dockerfile, counts as undetermined routing, so the name keeps the gap `non-default index dependency <name>`.
  - Index routing also comes from your `uv`/pip configuration files, which are read even when the environment has no pip.
  - Any `UV_*` environment variable outside a short allowed set keeps the gap too.
- **Existing-report guard:** right after the PR snapshot in Step 0 — before codemap gates, worktree entry, or CI checks — `/oss:review` checks whether a report for this PR is already on disk.
  - If one exists it asks rather than re-reviewing: reuse it, re-run the full review, or draft a reply from it.
  - Each run records its reviewed head commit beside the report (`head-sha.txt`), so the question states whether the existing report covers the current head or predates it.

## oss:resolve internals

The run's phases, selection gate, dispatch choices, tests, push handling and guard rails are on [docs/resolve.md](docs/resolve.md). Notes the page does not carry:

### Gates and report intake

- GitHub-side intelligence expands findings a bot collapsed into a `<details>` block and merges the same finding when it recurs across review rounds, before the report-side dedup runs.
- **Merge rules beyond the user-facing summary.**
  - Each pending GitHub item takes at most one finding; further findings become their own items.
  - A GitHub item never inherits the verifier's verdict, because the verifier checked the review's claim, not the comment's.
  - Re-running the merge changes nothing.
- **PR metadata:** resolved PR metadata persists through checkout, and a report without a PR uses the discovered default base through QA; unknown ancestry blocks the QA handoff.
  - A local report writes an explicit `n/a (local report)` commit reference.
  - Each commit route rejects a missing or stale reference before recording attribution.

### How it works

- `bin/fetch_pr_intel.py` records the author's association with each item; the Haiku classifier was calibrated against Opus.
- **Ordering around conflict resolution.**
  - The findings table and item-selection question run as a single stream with no agent beside them (a conflict agent running there once made the required table fail to land).
  - The merge is committed and collected before the Codex route and implementation start.
  - Resolution still waits for the intelligence subagent, because deciding whose intent wins a conflict uses the contribution motivation that subagent synthesizes from the review thread.
- **Bridge items.**
  - Medium- and high-effort single-file items use `bridge:implement`, and Git-derived changed paths must match each reply before per-item records.
  - An explicit `bridge:implement` override uses the same Skill route; other explicit agents use the specialist phases.
  - Dirty or non-medium bridge items use the change-to-specialist table.
- **Challenge phase.**
  - The confirmation is dropped first, and the full check runs, when the PR head differs from the head the review recorded or the verifier's file is gone.
  - An item still uncertain after one retry is put to the agent type that raised it, once, before any default applies; that answer counts only when it cites the code.
- **Resolution ledger.**
  - `fixed` needs an implementation record, not just an accepted challenge.
  - A later `/oss:review` of the PR passes `resolution.jsonl` to its reviewers: confirm earlier fixes at the new head, re-check rejected findings there, and list any rejected finding left out of the new report.
  - Each entry carries the finding title, location, commit and reason.
- **Grouping tiebreaks.** A **file-ownership** tiebreak (rank: `linting-expert < doc-scribe < qa-specialist < perf-optimizer < sw-engineer < solution-architect`) reassigns every item touching a contested file to its single highest-ranked owner.
  - The soft **import-coupling** merge uses codemap forward `deps` — a module's own imports, so recall isn't truncated by the caller-list cap.
  - The codemap maps are built once, concurrently with the read-only challenge phase, so grouping adds ~0 wall-clock.
- **One pass for any selection.**
  - Phase 1 splits each challenge domain into chunks of at most 12 items, one challenger per chunk.
  - A single file with more than 12 items is itself cut into ordered chunks of at most 12, which run concurrently because the challenge only reads.
- The Step 8 prelude rejects an omitted commit choice; a soft codemap blast-radius check flags callers of changed modules before Phase 2 dispatch.

### Bridge implementation route

- The bridge implementation route reads the bridge's structured response object and checks its reported files against Git-derived changes.
- It accepts `DONE` only when `remaining` and `blockers` are empty.
- For a Codex-direct `each` commit, the helper must succeed and add the Codex coauthor before the per-item record is written.
- A selected item remains `in_progress` until its own applied work is proven; another item's bulk commit cannot close it.

### Item selection

- Options carry labels and one-line descriptions with no preview.
- The two-call notice, closed-items hint, long-run notice and exact "Long wait? `/compact` now" hint remain in the question text. Bash/tool output does not satisfy delivery of the printed table.
- Type records origin and kind; `status` records pending, resolved, or addressed.
  - Closed rows remain visible but cannot absorb new report findings or enter bulk selection.
  - Deduplication keeps a repeated pending occurrence open and binds its status, location, and URL to the same occurrence.
- Report mode uses this same selection and commit-mode gate before checkout or implementation.
  - Resolved/addressed IDs can be explicitly typed in the bulk menu, even when every row is closed; that branch asks the normal commit, grouping, and dispatch decisions without closed-item checkboxes.
  - Legacy `[done]` and `[info]` rows remain excluded.
- To pick items yourself, leave the bulk page unanswered and tick them. The bulk page's own text says so on every call with item checkboxes, and in a two-call flow a bulk choice on the first call ends selection there.
- The tool allows four questions per call.
  - Count-dependent layouts combine up to three item-checkbox questions with bulk, commit, grouping, and dispatch questions where slots allow.
  - Items are split as evenly as possible so every checkbox question holds two or three items — four pending items become 2 + 2, seven become 3 + 2 + 2 — because the question tool rejects a question with a single option; closed-only and large lists have no item checkboxes.
  - With no pending or resolved/addressed items, only PR push intent is asked, when applicable.
- Choosing "type your own labels" means typing `<id>=<topic>` pairs right there; resolve no longer asks for labels after implementation.
- Topic-group commits get a Conventional Commits subject:
  - a single-item group keeps that item's own subject (`test(predict): …`);
  - a multi-item group uses the items' shared type and scope, with `(+N more)` and an item list in the body;
  - the topic label is used only when the items share no type, and it is never prepended to a typed subject.

### Tests, turns and confirmations

- The ordinary count-based layout asks at most 3 times at the gate, plus the one push confirmation. Typed grouping labels may need their own question.
- When the branch has no upstream tracking, resolve does not push to an explicit refspec itself, because no approval covers that spelling, and hands you the exact command instead.
- Dispatch granularity shares a call with the commit-mode question in every band, and only the preview choice adds a confirmation pause after the selection gate.

### Reuse of review codemap answers

Resolve after `/review` on the same PR: the blast-radius check reuses per-module codemap answers review already computed, with no re-query — review's persisted pre-flight batch is split into freshness-stamped per-module artifacts.

- Freshness is fail-closed on three conditions, all of which must hold:
  - `prefix.git_sha` matches the current index `git_sha`;
  - `prefix.scanned_at` is not older than the index's (a rebuilt index invalidates every artifact);
  - `prefix.index_stamp` still equals the index file's `<size>:<mtime_ns>`.
- That stamp is what makes the rule hold without trusting index-declared metadata — an `--incremental` re-scan, a restored backup, or a manual edit can leave `git_sha` and `scanned_at` untouched, and the first two checks alone would not see it.
- An artifact written before the stamp field existed carries none and is re-queried rather than trusted.
- Verdict reasons from `codemap_cache.py read`: `fresh` · `git_sha_mismatch` · `index_rebuilt` · `index_stamp_mismatch` · `content_hash_mismatch`.
- Reuse is measured as `reuse_ratio` (fraction of persisted answers actually reused).
- No review artifact or codemap plugin absent → every module cache miss, scan queries live — no behaviour change.

### Flag combinations

> Fixed: `--no-challenge` and `--agent <name>` were previously dropped when combined with a PR number or `report` — the leftover token routed the whole invocation to comment-dispatch mode and discarded the PR number. Both now work in every mode.

## oss:release internals

Modes, flags, finding scope, waived changes, `--append` and publication safety are described on [docs/release.md](docs/release.md). Notes the page does not carry:

- Verification limits that affect no classification remain listed as `(-0.00)` gaps.

### `--append`

- Results integrate into candidate copies of every existing artifact via Read + Edit tool (no parsing script).
  - Root-level `SUMMARY.md`/`MIGRATION.md` merge the same way when their flags are set, guarded by a mechanical byte-count collapse guard against an accidental whole-file wipe that fails closed (exit 1) when it is not armed.
- The provenance store is `.temp/release-state-v2/<branch-key>/provenance.jsonl`, recording which commit's diff-content wrote which exact bullet, keyed on `git patch-id --stable` rather than raw commit sha.
- The provenance store is append-only: each cycle stages its schema-1 records in a `.rec` file and `bin/append_ledger.py` appends them, never rewriting earlier lines.
  - A historical `provenance.json` array from earlier versions is still read by the revert lookup but never written or published.
- Every successful `notes` publication sets the marker to its completed range endpoint; an explicit range may end before current `HEAD`.
- Setup retains a portable scratch slug and derives the persistent key from the exact raw branch ref and its full SHA-256.

### Waived changes

- Delegated total and Breaking counts must be present, nonnegative, integral, and agree with their ledger entries.
- Python truth checks require the claim's exact module path and find module-level binding candidates, including alias imports and literal CLI flags; public export or entrypoint confirmation is separate, while unknown path, class method, unmatched, or unsupported forms remain inconclusive until source review.
- A valid ❌ Removed claim stays when the old name existed at `$LAST_TAG` and is absent at `HEAD`, including after an append merge.
- An append merge reloads the exact changelog path, independently checks claims in every existing DRAFT.md, changelog, SUMMARY.md, and MIGRATION.md even when its output flag was absent, and aborts on unresolved stale claims.

### Notes publication

Plain `notes` and `notes --append` freeze both range endpoints at Gather.

A valid saved marker must lie within the completed plain range; append starts at that marker and ends at frozen HEAD.

- The marker helper and publisher:
  - require the frozen range start;
  - check it against the live saved marker or selected release tag;
  - use the unique HEAD root when neither exists;
  - recheck that baseline before marker replacement.
- The skill checks whether the draft actually covers the interval.
- An ambiguous root history requires an explicit selected base.
- Both modes edit candidate copies of DRAFT.md, the resolved changelog, provenance, and the completed-range marker; selected plain date-stamped summary/migration outputs or append SUMMARY.md/MIGRATION.md also enter the candidate.
- A per-branch journal resumes an interrupted multi-file promotion.
  - The stage retains exact original bytes, and every inventoried live path must still match its staged preimage or completed candidate, including paths with no planned edit.
  - Unknown live edits block recovery instead of being overwritten, including an edit to an already promoted file before or after marker replacement.
- The final cross-artifact truth gate may correct a stale claim in DRAFT.md's Summary or standalone SUMMARY.md when source evidence supports it; Summary prose has no patch-id provenance anchor.
- On POSIX, publication syncs staged candidates and originals before the journal, then syncs each live replacement before proceeding; the journal is removed only after all live bytes and directories are synced.
  - A sync error stops further promotion; an error syncing the final journal removal may leave the journal absent in the live view or restored after a crash.
  - Recovery recognizes a fully sealed live inventory and removes a restored journal without rolling back those completed notes, while unknown live edits still block recovery.
- Filesystem and hardware implementations may provide weaker persistence guarantees than these calls request.

## oss:setup internals

Rule links, the quality-gates variant switch, uninstall behaviour and the conflict policy are on [docs/configuration.md](docs/configuration.md#oss-setup). Notes the page does not carry:

- The quality-gates rule requires the local `_full/adversarial-loop.md` procedure for independent review/fix cycles, including first-pass coverage, invariant and sibling-route closure checks, and separate carried/new finding weight.
- Confidence describes the correctness of the delivered result and how it was produced and checked within scope. Report completion separately; a high score does not pass an unmet gate.
- Missing reviewer coverage, provenance limits, unavailable checks, and confidence gaps remain evidence limits rather than source findings or automatic extra-review requests; an out-of-scope pass needs one explicit user decision with its gap, expected output and stop condition.

## Agent internals

Roles, models, inputs, outputs and NOT-for lists are on [docs/agents.md](docs/agents.md). The scoring detail below is not on that page.

### gh-scraper

**Model:** `haiku` (mechanical data collection — every fetch, the assembly and the coverage check are `bin/` scripts it runs verbatim; Haiku 5.5 on the Anthropic API)

**What gh-scraper does:**

- Runs all GitHub API fetch calls parallel (Group 1), then Group 2 on the repository's real default branch. Group 2 reads:
  - README, CONTRIBUTING and SECURITY (root, `.github/` or `docs/`), any extension; `docs/` is read from its own listing under its real name, `Docs/` included, so a file kept only there is never mistaken for absent;
  - the changelog's dated headings;
  - every workflow file;
  - CODEOWNERS (`.github/`, root or `docs/`);
  - the branch's protection flag and its CI runs.
- Scopes its lists to what scoring reads:
  - closed issues and closed PRs since the 30-day cutoff (a truncated list then means more in-window items, flagged as lower bounds; GitHub search returns at most 1000 issues, so a full list of 1000 counts as truncated);
  - one page of 100 completed CI runs of the default branch;
  - the repository's `archived` flag beside its description.
  - The CI pass rate counts the newest 20 push, schedule, manual-dispatch and merge-queue runs that executed, so pending, skipped, neutral and cancelled runs never shrink the sample; pull-request runs (a fork's work in progress), PR-comment bots and GitHub's own Dependabot or Copilot runs never enter it.
- Assembles `raw-data-{owner}-{repo}-{date}.jsonl` with `assemble_vitality_data.py` for reproducibility + scorer consumption.
  - One record per dataset, truncation flags, `"403"` for unreadable security alerts, `202_pending` for contributor stats GitHub is still computing; no retry.
  - Dependabot config is read from `.github/dependabot.yml` or `.yaml`; the branch protection record is admin-only, so its absence is expected (`optional_absent`) and never lowers confidence.
- Checks the file against the expected dataset list: a missing required dataset returns `status: "partial"` with `missing_required` and a confidence capped at 0.70 instead of reporting done.

### repo-warden

**Model:** `haiku` (copies extractor-computed band, score and confidence, then writes the signal and notes; Haiku 5.5 on the Anthropic API)

**What repo-warden does:**

- Scores assigned axis group (A: Axes 1,2,5,6 / B: Axes 4,7,8 / C: Axes 3,9) from DATA_FILE.
- Extracts its group's metrics with `vitality_extract.py` (counts, dates, presence flags, derived ratios, bot filtering, and a met / unmet / indeterminate state per checkpoint).
  - The extractor also computes every axis's band (worst band wins when several hold), in-band score and confidence from listed degraders, which repo-warden copies — so two scorer models on the same data report the same numbers.
  - It never opens the multi-megabyte JSONL directly, whose long lines a file viewer truncates.
- Checkpoint axes score strictly: an unconfirmable checkpoint counts as unmet and its upper bound goes in the notes; a listed degrader for that cause replaces the −0.05 per indeterminate checkpoint, never both — never credit from a file name or a midpoint.
- Band-only axes: a value on a shared boundary belongs to the better band (every 🟢 clause inclusive, every 🔴 condition strict, the Axis 2 backport's release age ≤180 days included), compared on unrounded metrics; 🟢 scores 10, 🔴/🟡 the band anchor plus one per 🟢 clause held.
- Axis 9 (Trajectory) scores its sub-signal mean, capped at the band maximum in 🟡/🔴 (🟡 6, 🔴 3) like every other axis.
- CI test steps count runners in a test shape only:
  - tox test envs (`py311`, `ci-py311`, `py311-django42`, `py`, `ci`, `tests` — after any tox flags with or without a value such as `-c tox.ini`, or named by a `toxenv`/`TOXENV` assignment such as a matrix entry), a tox 4 factor filter (`tox -f py311`), tox `-m test`;
  - nox test sessions or tags after any nox flags (`nox -p 3.11 -s tests`, `nox -t tests`), `hatch test` / `hatch run test`;
  - `npm`/`yarn`/`pnpm [flags] [run] test` (`pnpm -r test`), `npm t`, `python -m unittest` and `make test`;
  - never an env carrying a lint (linter, linters, linting), docs, typing, typecheck, mypy, type, fmt, format, style, build, publish, release, upload, fuzz, pre-commit or report factor (`py311-lint`, `lint-py311`, `py-lint`, `ci-lint`, `py3-pre-commit`, `py311-coverage-report`, `testpypi-upload`).
- Security scans include zizmor, osv-scanner, gitleaks, trufflehog, pip-audit, `dependency-review-action` and `scorecard-action`.
- The workflow registry is read as one page of 100 entries, flagged partial when GitHub reports more.
- The CI pass rate samples the default branch's push, schedule, workflow_dispatch and merge_group runs only.
- A changelog entry counts by calendar day (365 days old still meets the checkpoint), and an undated version heading (`## Version 26.10.0`) is dated by the release of that version.
- The Axis 2 ⛔ abandonment override needs an archived repository or a statement that the repository itself is discontinued:
  - "this project is no longer maintained" or "not actively maintained" (subjects project, repo, repository, library, fork), "we are no longer maintaining this project", or the repository's own name as the sentence subject ("Bleach is deprecated");
  - a README banner line recognized by its content whatever its markup — the status alone or with a redirect to one replacement, such as `⚠️ Deprecated`, `# DEPRECATED`, `<h1>DEPRECATED</h1>` or `**DEPRECATED** use bar`, or the status beside the README title such as `# foo (DEPRECATED)`;
  - a description such as "Deprecated in favor of bar" or "Unmaintained fork of foo".
- It never fires on:
  - a bare keyword;
  - a statement about something else ("the 1.x branch is no longer maintained", "this module is deprecated", "**Deprecated:** Python 3.8 support was dropped");
  - a redirect naming the deprecated feature ("Deprecated: use --new-flag instead of --old-flag", "see below for removed flags");
  - a status followed by another sentence, a status qualifying a noun ("_Deprecated_ options"), a list bullet, a table row, a bare section heading such as `## Deprecated` or the line the 500-byte README cut ends.
- Axis 8 without Dependabot alert access (non-admin token): partial score from config signals, labelled 🟡 at best and capped at the 🟡 maximum 6, confidence 0.4 — so the unverified path never out-scores a verified one.
- Axis 3 fallback when contributor stats are unavailable: bus factor = distinct non-bot `commits_50` authors capped at 3, fixed confidence 0.5, computed by the extractor.
- Writes `partial-{group}-{owner}-{repo}-{ts}.json` consumed by vitality Step 3 assembly.

### oss:cicd-steward

- Missing logs or repository context that affect no primary finding stay listed as `(-0.00)` confidence gaps.

## Hooks, permissions and configuration internals

Model and cost guidance, authentication, the permission manifests, the git/gh permission stance and the hook summary are on [docs/configuration.md](docs/configuration.md).

### Permissions

- `/oss:setup` removes the allow rules in `.claude-plugin/permissions-allow-retired.json` through `--drop-allow-file`, keeping the rule text out of the command line. The setup summary counts removals from this complete retirement set.
- No shipped allow entry matches `uv pip install`, `uv run --with`, `pip install` or `pip download`. A test checks every plugin's allow list against the review overlay's commands.

### Hooks

The hook summary in [docs/configuration.md](docs/configuration.md) lists each hook; this table adds the exact behaviour.

| Hook | Event | Behaviour |
| -- | -- | -- |
| `agent-router.js` | `PreToolUse` (`Agent`) | Reroutes `Agent()` calls when the requested agent is not installed: exact match → semantic match → `general-purpose`. |
| `sentinel-read-allow.js` | (decision module, no longer registered as a hook of its own; called by `allow-dispatch.js` in rank order) | Auto-allows the pre-canned TMPDIR sentinel-read and `$(date +FMT)` idioms inside read-only commands, so skill bash blocks stop raising "Contains expansion" prompts. More below. |
| `blueprint-allow.js` | (decision module, no longer registered as a hook of its own; called by `allow-dispatch.js` in rank order) | Byte-identical copy of the cc_foundry canonical (propagated via `propagate_shared.py`). More below. |
| `allow-dispatch.js` | `PreToolUse` (`Bash`) | Byte-identical copy of the cc_foundry canonical (propagated via `propagate_shared.py`); the only registered Bash auto-allow hook. More below. |
| `audit-close.js` | `PostToolUse`, `PostToolUseFailure` (`Bash`), `SessionStart`, `SessionEnd` | Byte-identical copy of the cc_foundry canonical (propagated via `propagate_shared.py`). More below. |
| `lib/audit-log.js` | (shared module, not a hook) | Byte-identical copy of the cc_foundry canonical (propagated via `propagate_shared.py`). More below. |
| `write-guard.js` | `PreToolUse` (`Edit`, `Write`, `NotebookEdit`) | Byte-identical copy of the cc_foundry canonical (propagated via `propagate_shared.py`); grants nothing — forces a confirmation on writes to untracked files in the protected set (`CLAUDE.md`/`AGENTS.md`, `.claude/settings*.json`, `.pre-commit-config.yaml`, `pyproject.toml`). More below. |
| `stale-plugin-check.js` | `SessionStart` | Byte-identical copy of the cc_foundry canonical (propagated via `propagate_shared.py`). More below. |
| `enforce-review-header.js` | `PreToolUse` (`AskUserQuestion`), `PostToolUse` (`AskUserQuestion`), `Stop` | Blocks only the owning workflow follow-up until its report exists and the follow-up call's first question text is a short plain summary (report path, `Title`, `Outcome`/`Verdict`; at most 1,500 characters, no table). More below. |
| `enforce-analyse-header.js` | `PreToolUse` (`AskUserQuestion`), `PostToolUse` (`AskUserQuestion`), `Stop` | Blocks only the owning workflow follow-up until its report exists and the follow-up call's first question text is a short plain summary (report path, `Title`, `Outcome`/`Verdict`; at most 1,500 characters, no table). More below. |
| `enforce-resolve-table.js` | `PreToolUse` (`AskUserQuestion`) | Blocks the resolve bulk picker until Q1 lists every pending id as a plain item line, or top items, exact pending counts by type and the complete `action-items-table.md` file past the 1,500-character question budget. More below. |
| `report-header-table.js` | Shared local module | Shared local module: matches workflow-specific questions and current report headers; at question time checks only the call's first question text for the report path and the `Title` and `Outcome`/`Verdict` values within 1,500 characters; at Stop only the final reply after the turn's last tool call counts for the full header table. |

Details for the longer rows:

- **`sentinel-read-allow.js`**
  - Everything else falls through to normal checks.
  - Whole-line `# …` comments inside a block are skipped rather than blocking it, and `..` is matched as a path component so ellipsis and version ranges are not mistaken for traversal.
- **`blueprint-allow.js`**
  - Normalizes the command, hashes it, and exact-matches it against this plugin's committed `blueprint-manifest.json`, so verbatim bash shipped in its own skills runs without a prompt.
  - Any deviation from the blueprint text misses and falls through to a normal prompt.
- **`allow-dispatch.js`**
  - Calls `blueprint-allow.js` then `sentinel-read-allow.js` as libraries, emits the first allow, and appends one audit record naming the effective verdict and both modules' own verdicts.
  - Exits 0 on every path: an allow-only hook that crashes grants nothing and the call falls back to normal permission handling.
- **`audit-close.js`**
  - Appends one record observing that a Bash call completed, and one per session boundary.
  - Writes nothing to stdout on any event.
  - Every installed plugin writes its own rows with nothing coordinating them.
- **`lib/audit-log.js`**
  - The shared record writer behind the two hooks above.
  - Append-only — no lock, marker, state directory or deletion path — and never throws, so a logging failure cannot change a permission decision.
  - `RIG_AUDIT=0` disables writing only.
- **`write-guard.js`**
  - A tracked protected file never asks, since every write to it is diffable and revertible.
  - A protected file the session created asks once on creation, then passes for that session.
  - Source, tests, `.github/**`, `CHANGELOG.md` and lockfiles are deliberately unprotected.
  - Everything else is silent passthrough.
- **`stale-plugin-check.js`**
  - When this session still runs a replaced oss version (the loaded root carries `.orphaned_at` or is no longer the installed path), shows the user a warning naming oss with its loaded and installed versions and the restart step (`exit, then claude --resume <session_id>`).
  - Tells the model not to run oss workflows on the stale copy until the user chooses, through `AskUserQuestion`, to restart or continue — once per session and version: after that ask, a compact/clear warning drops it (a first detection at compact/clear still asks).
  - Silent when current or outside the plugin cache; never blocks.
- **`enforce-review-header.js`**
  - Option descriptions and previews never supply that summary, and a reply-text table before the call does not count.
  - Diagnostic/recovery questions remain available; unreadable delivery evidence is not success.
  - On Stop: keeps a turn going once per report when its final reply (the text after the turn's last tool call) lacks the full header table; a shown follow-up does not satisfy it.
- **`enforce-analyse-header.js`**
  - Option descriptions and previews never supply that summary, and a reply-text table before the call does not count.
  - Diagnostic/recovery questions remain available; unreadable delivery evidence is not success.
  - On Stop: keeps a turn going once per report when its final reply (the text after the turn's last tool call) lacks the full header table; a shown follow-up does not satisfy it.
- **`enforce-resolve-table.js`**
  - Closed items are named by count.
  - Options carry labels and one-line descriptions with no preview by default; identical optional previews are denied and distinct plain comparisons stay within 2000 characters / 12 rendered lines (wrapping at 86 characters), with no table or HTML.
  - The skill saves the full headed table before the call and prints it once as the last text of the reply message that issues the picker, without an answer-time or denied-retry reprint.
  - Other questions pass; missing or malformed items files fail open; the hook never reads the transcript.

## Bin helper inventory

### 75 listed deterministic helpers

These helpers are installed workflow support and maintainer surfaces, not additional slash-command skills. The skills own the orchestration; the helpers handle bounded parsing, evidence collection, path resolution, scoring, and artifact preparation.

#### Analysis, signals, and structural context

| Helper | Purpose |
| -- | -- |
| `assemble_vitality_data.py` | Merge the vitality fetch groups into one JSONL file and report missing datasets. |
| `assemble_vitality_scores.py` | Merge three vitality-axis partials into one health score. |
| `build_analyse_paths.py` | Derive the `/oss:analyse` report path or GitHub cache path for a thread. |
| `build_triage_batch.py` | Build a codemap query batch from triaged identifiers. |
| `build_vitality_paths.py` | Derive the vitality report path and the provenance metadata written into its header. |
| `check_agent.py` | Probe whether a plugin agent is installed. |
| `check_bridge.py` | Report whether the Claude-Codex bridge plugin is installed and enabled (`true`/`false`, or `--status` for `available`, `disabled`, `absent`). |
| `check_oss_pr_signals.py` | Collect read-only OSS signals from a pull-request diff; secret matches print `path:line: kind` only, never the value, and a `--latest-tag` starting with `-` exits 1. |
| `gh_batch_query.py` | Batch per-item GitHub lookups into a few GraphQL requests. More below. |
| `fetch_pr_intel.py` | Fetch a PR's conversation comments, reviews, inline comments (with resolved-thread flag), commits and linked issues into one deduplicated `pr-intel-raw.jsonl`; `/oss:resolve` Step 3b reads it instead of running the fetch commands through a model. |
| `build_review_payload.py` | Turn the `--reply` draft of `/oss:review` or `/oss:analyse` (PR) into one GitHub review: findings on diff lines become inline comments while the PR head is the commit the report names, the rest a list in the review body. |
| `classify_breaking.py` | Label changed public symbols as Breaking or internal. |
| `classify_pr_scope.py` | Classify a pull request as CHORE, FIX, REFACTOR, FEATURE, or MIXED. |
| `codemap_batch.py` | Run the per-module codemap supplement queries of `/oss:review`. More below. |
| `codemap_cache.py` | Materialize review-to-resolve codemap pre-flight cache artifacts. |
| `detect_codemap.py` | Detect codemap availability, index presence, and currency. |
| `detect_thread_type.py` | Detect GitHub thread type and report drift. |
| `extract_changed_symbols.py` | Extract changed public Python symbols from a diff range (`a..b`, `a...b` or one revision); a range Git cannot read exits 1 with the reason. |
| `extract_diff_impact_qnames.py` | Extract qualified names from codemap diff-impact JSON. |
| `extract_vitality_vars.py` | Emit shell assignments from vitality-score JSON; `--keep-state <prefix>` writes each value to a per-session sentinel instead, so the skill needs no `eval`. |
| `fetch_gh_data_group1.py` | Fetch independent GitHub datasets for vitality scoring. |
| `fetch_gh_data_group2.py` | Fetch dependent repository and workflow content for vitality scoring. |
| `parse_analyse_args.py` | Classify the `/oss:analyse` argument and resolve the vitality repository. |
| `resolve_centrality.py` | Convert codemap centrality output into a worktree resolver map. |
| `search_downstream_consumers.py` | Find GitHub repositories importing changed symbols. |
| `vitality_extract.py` | Extract the per-axis metrics one vitality scoring group needs from the JSONL file. |

Details for the longer rows:

- **`gh_batch_query.py`**
  - `commit-prs` maps a Git range to its merged PRs (resumable with `--offset-file`; `--exclude-file` drops commits already shipped off-branch).
  - `pr-files` lists the changed files of several PRs.
- **`codemap_batch.py`**
  - `supplement qa|docs` checks that the structural-context record belongs to the reviewed head, sends one `codemap-py` batch against that record's index (retrying each unanswered query alone under `--timeout 5`) and prints the text for the caller to append, for the modules the stage does not yet hold a complete section of, so a resume after a cut append recovers exactly the lost modules.
  - `build` only prints the request JSON and runs no query.
  - `render --fallback` reruns each unanswered query as its own `codemap-py` call that drops `--index` and `--root`, so it answers from the index of the checkout it runs in.
  - Neither has the head, index or root checks: use them only where that checkout is the code being described.

#### Review, resolve, and argument helpers

| Helper | Purpose |
| -- | -- |
| `agent_watch.py` | Report each spawned resolve agent's deliverable and deadline in one call, so nothing polls. |
| `build_merge_plan.py` | Assemble Phase 3's cherry-pick plan from Phase 2's per-group commit ledger. |
| `check_base_fresh.py` | Re-fetch the target branch and report whether the PR branch still contains its newest commit, so resolve re-merges before QA and surfaces drift before the push. |
| `next_run_dir.py` | Atomically allocate the next `pr-<N>/run-<NNN>` review report directory and print its path; exits 1 when contested on every retry. |
| `review_impact_tier.py` | Read `codemap-py query diff-impact` JSON from stdin and print `FULL` or `LIGHT` with a reason; unknown impact always yields `FULL`. |
| `review_reject_gate.py` | Check the two files of a confirmed `/oss:review` reject (one canonical `REJECT_*` ground, a regular non-empty evidence file) and print the `acceptance-gate` decision value for `run_record.py set`; refuses with a one-line `! BLOCKED` reason and writes nothing. |
| `commit_action_item.py` | Stage and commit one resolve action item or group with its built or supplied message. |
| `commit_all_items.py` | Create a bulk commit summarizing resolved review items. |
| `commit_lint_fixes.py` | Stage tracked lint changes and create the lint-fix commit. |
| `derive_fork_remote.py` | Ensure the contributor's fork remote exists, then report the pending push scope. More below. |
| `fetch_alert_context.py` | Write a review item and its linked CodeQL alert, fenced as untrusted data, into a no-network Codex brief. |
| `fill_gaps_scope.py` | Check a `/oss:review --fill-gaps` selection (its carried records and rows must pass the publication gate, producer row rules included), plan the run, verify the carried records survived, and tell `/oss:resolve` triage which targeted rerun is admissible. |
| `find_review_report.py` | Enforce the `/oss:review` reject gate before `/oss:resolve` starts fixing a PR; `/oss:review` also runs it on its own publication. Rejections name the broken rule; `--assess` grades every gap as critical or degraded and reports whether the PR head moved, for resolve's intake triage. |
| `git_state_snapshot.py` | Print branch, HEAD, upstream, base merge-base, status lists, remotes and worktrees as one JSON. |
| `heal_git_artifacts.py` | Reclaim stale resolve locks and leftover git worktrees; unregistered dirs only with `--include-orphans`, symlinks never followed, `*` prefix rejected. |
| `append_resolution.py` | Report what resolve did with each review finding back to the review's `resolution.jsonl`. |
| `merge_action_items.py` | Fold review findings into resolve's action items without renumbering; inherit review detail for duplicates. More below. |
| `filter_action_items.py` | Print the `action-items.jsonl` records named in a Write-tool id file as compact JSON (resolve's per-item detail blocks); replaces two `jq` pipelines. |
| `merge_settings_permissions.py` | Merge the plugin's shipped allow and deny rules into `~/.claude/settings.json` in one atomic write (`/oss:setup`). |
| `merge_specialist_batch.py` | Cherry-pick specialist worktree commits in priority order. |
| `mint_finding_ids.py` | Give each review finding a stable id (section slug plus file and title hash) that survives line drift. |
| `parse-resolve-args.py` | Parse `/oss:resolve` arguments into shell assignments. |
| `parse-skill-flags.py` | Parse shared skill flags into shell assignments; `--keep-state <prefix>` also writes per-session sentinels and clears a stale contract, so skills read values without `eval`. |
| `parse_audit_json.py` | Summarize `pip-audit` JSON as dependency and vulnerability counts, split new, pre-existing and unclassified with `--introduced` or the audit's report context (pre-existing needs that context's baseline proof), listing requirements pip-audit skipped; `shipped_extra_groups` and `shipped_requirements` read the shipped dependency set from `pyproject.toml` for the release scan. |
| `resolve_commit_hooks.py` | Inspect and fingerprint repository hooks for resolve commits. More below. |
| `resolve_pr_refs.py` | Resolve the default branch and the PR's head/base/fork metadata before checkout; branch names that git would read as an option are rejected. `--local-base` is the no-PR path (report mode, comment dispatch) that publishes only the default branch as the QA diff base. |
| `resolve_preflight.py` | Verify tools, authentication, remote state, and native temporary preflight output before resolve. |
| `resolve_test_plan.py` | Pick targeted tests for a change (codemap test-impact, else path heuristics) and the repo's full-suite command. |
| `resolve_shared_path.py` | Resolve a plugin's shared directory portably (own, or the active `codemap-py` install); the cwd source-tree fallback is used only inside that plugin's own source repository, elsewhere it exits 1. |

Details for the longer rows:

- **`derive_fork_remote.py`**
  - A remote is accepted only when every address it pushes to is the PR head's repository; HTTPS and SSH forms are equal, and a refusal names both repositories.
  - Remote and ref names are validated.
  - `--fork-repo` names a fork whose repository name differs from origin's, and `--cross-repo true` marks a PR from a fork.
- **`merge_action_items.py`**
  - Root-cause-merged `merged_into` rows add no item: the survivor lists `merged_finding_ids`, appends each row's text and keeps the group's highest severity and strongest report routing.
  - GitHub items at any group location match the survivor.
  - Unresolved targets keep their own items with `⚠` stderr warnings relayed to the user; summary JSON includes `folded` and `fold_orphans`.
  - `--accept-degraded` admits a report the user chose to proceed with at intake triage, only when it has no critical gap.
  - `--report-file` + `--impl-dir` pick the findings file (beside the report, else the parsed copy with ids minted).
  - `--persist-findings` records its path.
  - `--intake-accepted` implies `--accept-degraded` for the accepted report.
- **`resolve_commit_hooks.py`**
  - `--decide` checks the local Git setup.
  - `--commit-merge --run-dir DIR --record-step STEP` validates the run before changing an existing approval or stale decision, refreshes it, records `hooks` and commits the merge.
  - Approved hooks see the enforced digest as `RESOLVE_APPROVED_HOOKS`.
  - With a pending question and no approval or stale marker, it commits with hooks disabled without refreshing or recording a decision.

#### Release, installation, and path helpers

| Helper | Purpose |
| -- | -- |
| `extract_contributors.py` | List unique contributors in a Git range; `--include-bots` supports aggregated release credits; `--exclude-file` leaves out commits already shipped off-branch. |
| `get_plugin_install_path.py` | Resolve the active plugin path from Claude's registry. |
| `parse_release_envelopes.py` | Validate the changelog-audit and contributors agent envelopes for `/oss:release`. |
| `release_append_marker.py` | Persist and resolve the release `--append` baseline. |
| `release_append_publish.py` | Stage, seal, publish, and recover checked plain and `--append` notes artifacts. |
| `release_fix_plan.py` | Keep the private record of a release branch for `/oss:release audit` and `prepare`: findings, answers, run header and fixes, with the one next step of each fix. More below. |
| `_release_findings.py` | Imported by `release_fix_plan.py`: the findings list and run header of that record, and their Markdown tables. |
| `release_head_drift.py` | Warn, without stopping the run, when live `HEAD` is no longer the end commit of the range a release audit pinned (release `audit` and `prepare`); a `--timeout` that is not a finite number of seconds above zero exits 2. |
| `release_setup.py` | Resolve shared setup values for release modes, including `SHIPPED_ELSEWHERE_TAGS` (newer stable tags cut off HEAD's ancestry); the sentinel directory is private (`0700`) and the helper exits 1 when it is a symlink or owned by another user. |
| `release_shipped_elsewhere.py` | Find release-range commits an off-branch release tag (a maintenance branch's newer patch release) already shipped. More below. |
| `resolve_changelog_file.py` | Resolve the repository changelog path for release notes, prepare and audit (root, `docs/`, first one-level `CHANGELOG*`, else `CHANGELOG.md`); `--write-sentinel` stores it for later steps. |
| `run_audit_checks.py` | Gather raw readiness evidence for release audit. |
| `setup_release_dir.py` | Create a release directory and protect existing artifacts. |
| `symbol_exists_at_ref.py` | Check a name is bound at module level in a file at a git ref (release truth check). |
| `sync_rules.py` | Install namespaced rule symlinks into `~/.claude/rules/`. |
| `verify_blueprint_audit.py` | Verify and prune the auto-allow audit log. |
| `append_ledger.py` | Append staged `.rec` records (or `--from` files) to a growing ledger without rewriting it. |
| `adversarial_loop.py` | Record and validate review → fix loop rounds: append a round (and, with `--append-metrics`, its advisory cost record), print the progress table, require root cause on a repeated finding and stop at its third occurrence. |
| `compaction_boundary.py` | Print the compaction Boundary step from the plugin's contract, then run the optional foundry compaction gate. |
| `write_skill_contract.py` | Write the compaction-boundary contract the PreCompact hook appends verbatim; `--keep-sentinel <name>` appends the user's `--keep` text from the session sentinel. |
| `_sentinel_io.py` | Private module, never run directly: the resolve, analyse, release and codemap helpers create their session sentinels through it — fresh, owner-only (`0600`), never through a planted file or symlink. |
| `_path_executable.py` | Private module, never run directly: the Codemap launch sites (`codemap_batch.py`, `detect_codemap.py`, `resolve_test_plan.py`, `review_impact_tier.py`) find `codemap-py` through it, so a same-named file in the reviewed checkout never runs unless `PATH` names that directory. More below. |
| `write_sentinel.py` | Replace one session sentinel or run-state file for a skill block (`python -I "$PLUGIN_ROOT/bin/write_sentinel.py" PATH [VALUE \| -]`). More below. |

Details for the longer rows:

- **`_path_executable.py`**
  - `codemap_batch.py` and `review_impact_tier.py` also start `codemap-py` through `_path_executable.py`: a Windows `.cmd` launcher gets every argument quoted (refused when quoting cannot keep it literal).
  - `resolve_test_plan.py` passes its argument list directly and starts a `.cmd` launcher only for a module name made of Python identifiers.
  - `detect_codemap.py` only looks the launcher up and runs the currency probe under the Python interpreter.
- **`write_sentinel.py`**
  - Removes the old entry (including a link or FIFO) when permitted, exclusively creates a fresh file (`0600` on POSIX), and writes `VALUE` plus a line feed, standard input with `-`, or nothing (a reset).
  - Native Windows ignores POSIX ownership bits and may refuse to remove a read-only file.
  - Exits 1 with `! BLOCKED — cannot write sentinel …` when the entry cannot be replaced, 2 on a bad command line.
  - Tests: `tests/common/test_write_sentinel.py`.
- **`release_fix_plan.py`** and **`_release_findings.py`**
  - One record per release branch, `.plans/active/release-fixes-<branch>-<hash>/` in the primary checkout, outside Git: `findings.json`, `run.json`, the audited head, the landing reports and one numbered directory per set of fixes.
  - Findings: IDs are never reused and rows never removed. `table --public` renders `open-findings.md`; until a tag contains the fix of a recorded vulnerability it prints only safe fields. The list is output only: `pin` reserves its IDs and prints `OTHER_LIST=` when no record of this branch wrote it as it stands. A resolution is bound to the head it was judged at; at another head `pin` and `show` print `CHECK=` until the audit saves it again, and the record stays until a tag holds the fixes.
  - Plan: one owner per finding and file, no release-preparation file, one worktree and branch per package.
  - Fixes: `verify` accepts only the checked commit and keeps it under a private ref (`refs/release-fixes/`). Only verified commits get a landing command. Equal content proves a landing, never a commit or a pull request; everything the script cannot prove is `ask`, and `answer here` or `answer later` ends the question for that run.
  - Run position: `begin`, `pin`, `landed` and `close` move `RUN=phase` through `begun`, `pinned`, `proved` and `closed`; the next step of every fix follows from it.
  - `show` prints the one next step of each fix (`NEXT=`) and whether the release gate may pass (`GATE=`). `landed` proves that the release head holds the verified files and names what nobody audited.
  - Repeated audits: an answered finding keeps its answer (`ANSWERED=`) while the release and the cited files are unchanged and the finding got no worse. `reviewed` stores the head a review finished on, and `REVIEW=` then asks for a full review, only the changes since, or none. `SETTLE=` names a file that already took two landed sets of fixes, so that the user decides instead of a third automatic fix.
  - One round per release: `note triage=…` ends it, `round.txt` keeps the published baseline it belongs to for later runs (`ROUND=closing`); an `audit` ends it only when it started a fix. From then on `save` defers a `medium` release finding it sees for the first time (`LATE=`, field `late`, cleared when the user picks it). A failed required gate (field `gate`) takes no waiver and no deferral. `close --reason` publishes a release without a tag and ends its round. The round is kept per release branch. The run's own release files never make `landed` print `RERUN=`.
  - Needs Git 2.36 or newer. Never commits, merges, pushes or opens a pull request.
  - Codex Rig ships the same two files.
- **`release_shipped_elsewhere.py`**
  - `shipped` = patch-equivalent via `git cherry` with no release-side revert, `review` = same PR number or release-side revert only.
  - Writes a TSV for `--exclude-file`; exit 2 on any git failure.

## Audit log

The audit-log overview, `verify` and `prune` commands and the draft-standard link are on [docs/configuration.md](docs/configuration.md). Notes the page does not carry:

- Each session writes `s-<key>.jsonl` in `~/.claude/logs/audit/`, the key being a hash of the session id; a shared `_no-session.jsonl` takes calls that arrive without one.
- Note the limit honestly: `task-log.js` already writes the first 200 characters of every Bash command into `timings.jsonl` under the same `tool_use_id`, so the guarantee is about this file rather than about the log directory.
- That text is masked first (env assignments, credential-named values and flags, URL credentials, Bearer values, well-known token prefixes), and `task-log.js` tightens the log directory to `0700` and log files to `0600`.
- Read the classifications as observations rather than proof: a call with a decision row and no completion row is reported as `completion-unobserved` when the session later ended and `in-flight-or-hard-kill` when it did not, and neither distinguishes a refusal at the prompt from a deny rule elsewhere or a closer that died.
- Equally, that a tool ran never establishes that a human approved it.

Deliberate deviations from the draft's field vocabulary:

- `outcome` adds `pending`, because a decision that has not executed yet has no outcome in the draft's vocabulary.
- `trust_level` is `plugin`/`unknown` rather than the draft's `L0`–`L4`, because what is observed is which component proposed an allow, not an authentication level.
- `agent_id` is `<plugin>/<hook>` rather than a URI.
- `session_id` is the host's id verbatim rather than a UUID.
- `parent_record_id` and `prev_hash` are always null, because this log is not chained — lineage is derived on read instead.

## Evidence, validation and contribution notes

Editing `oss` skills or agents → update the README summary tables or the `docs/` page that owns the topic before commit. Rule in `plugins/CLAUDE.md` §README Sync: changed trigger, scope, NOT-for, or hook behaviour → update the description. Added/removed agent/skill → update the table. Unsynced change = incomplete.

- Evidence and real-case acceptance: cite inspected sources or recorded proof for factual, causal, and completion claims; label inference explicitly.
- Keep a representative real case with actual inputs, components, and environment as the acceptance oracle before and after TDD, retaining command, source/environment identity, output, and before/after evidence.
- If real execution is unavailable, leave that check unmet; mocks are supplementary polishing only.
- Never weaken tests or change user-authorized behavior to get green.
- `/oss:resolve` preserves unavailable evidence as an open obligation and later fixes as already fixed.
- New REVIEW_V1\_\* gates block older resolver versions safely; archived five-rating reports keep their historical interpretation.
- Review intake requires the complete current contract whenever its header carries contract, scale or readiness markers; marker-free archives retain their original interpretation.
- Resolve intake: proceeding with the valid parts is offered only when no gap is critical and the report records no rejection.
- Resolve intake: a critical gap is a lost, unbacked or unmergeable finding, stale evidence, an ambiguous verdict, or a blocked/missing QA review under a claimed-complete report.
- Resolve carries the validated candidate and a derived evidence pointer through merging, reuses applicable parent checks after source/contract freshness checks, and keeps independent critical verification distinct.
- Evidenced later fixes complete their selected tasks without a new implementation commit; unverified items remain durable pending obligations.
- Late terminal conflicts use the existing evidenced rejection publisher and reviewed SHA.

C1 bridge briefs retain the exact parent candidate and evidence pointer through the task-file boundary. A single pre-C1 batch freshness check and source/contract/environment applicability checks permit proof reuse; report-mode challenge instructions use the same proof rules and always assess the proposed repair.

Phase 1 freshness follows the source each wave reads: early challengers use the pinned PR revision even after a clean merge, while late challengers use checkout HEAD after the merge and any C1 commits. Both routes reuse existing batch checks and retain stale evidence pointers for investigation.

## Review worktree and report-gate details

- Review `--worktree` never asks about other worktrees up front. Only if creating its own worktree still fails after one retry does it report leaked worktrees it could reclaim (clean, 14 days or older, `agent-*`/`oss-*`/`dev-*`, including ones git no longer has registered) and ask before deleting any. Trees with uncommitted work are kept at any age.
- Existing sentinel expiry remains unchanged for the review and analyse report gates; it is not a completion receipt.
