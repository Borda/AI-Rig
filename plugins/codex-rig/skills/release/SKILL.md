---
name: release
description: Draft release notes, changelogs, contributor credits, migration guides, and summaries from traced unreleased changes; assess SemVer readiness without publishing.
---

> Before asking, read [User Questions](../../shared/codex-user-questions.md).

# Release

> Task-size routing follows [Proportional Execution](../../shared/native-skill-contract.md#proportional-execution); this skill's specialized lifecycle and acceptance checks remain authoritative.

Prepare substantial, source-grounded release communication and SemVer readiness evidence. Never tag, publish, upload, or force-push. Release documents serve users; the final workflow report serves maintainers and does not replace the release draft.

## Input Schema

```json
{
  "mode": "optional notes|prepare|audit|demo; default notes",
  "range": "optional base..head or base->head; not a target version",
  "target_version": "optional SemVer version",
  "changelog": "optional boolean; --changelog updates the existing changelog without pruning history",
  "summary": "optional boolean; --summary writes a standalone executive summary",
  "migration": "optional boolean; --migration writes standalone upgrade guidance",
  "append": "optional boolean; --append reconciles an existing draft with newly landed changes",
  "done_when": "release blockers, warnings, and required artifacts are explicit"
}
```

## Workflow

<!-- policy-sibling: skills/assess/SKILL.md (Workflow: GitHub read permissions), skills/code-remediate/references/intake.md (GitHub read permissions), skills/code-review/references/source-and-scope.md (GitHub read permissions); intentional divergence: release uses the reader, assess permits reader or collector evidence, and review/remediation use the collector with their own PR preflight and recovery rules. -->

For allowed GitHub reads, run the direct reader under current effective network and filesystem grants or request runtime approval for the complete owning command when required capability is unavailable. No separate workflow consent is needed. Apply [GitHub Read Execution](../../shared/native-skill-contract.md#github-read-execution); an explicit runtime denial or non-overridable restriction stops the attempt.

When runtime permissions show network access enabled and the helper's required paths writable, omit `sandbox_permissions` and `justification` on the direct helper call; give no approval brief. Apply GitHub Read Execution even when the active profile name is omitted. A missing label or failed lookup does not mean disabled access; do not run `codex execpolicy list` to detect a profile. Preserve explicit destination restrictions and check report, `.git`, and checkout paths separately where applicable.

### 01: Create run directory

Run `create_run.py --skill release` per `../../shared/helper-cli-contract.md`.

### 02: Determine mode, range, and target version

Select the release mode from the direct request. Local-only notes and checks remain local.

- Default `notes`: write `DRAFT.md`; optional `--changelog`, `--summary`, `--migration`, `--append` map to the boolean fields above.
- `prepare <version>`: readiness audit plus `DRAFT.md`, `CHANGELOG.md`, `SUMMARY.md`, `MIGRATION.md` in the established release directory (otherwise `releases/<version>/`); update the canonical changelog without replacing its history. A feature demo is optional and must be executed before inclusion.
- `audit [version]`: evidence and readiness verdict only; no product or release-document edits. Infer an omitted version only from verified project metadata.
- `demo [range]`: write and execute a release demonstration using the project environment; a plan alone is incomplete. Never required for non-feature releases.

Normalize `base->head` to `base..head`; retain both literal input and resolved commit IDs. Reject unknown flags, ambiguous ranges, symmetric `...` ranges, or incompatible mode/flag combinations before writing release docs. `--append` applies to notes only; other artifact flags apply to notes only. Reject `prepare --changelog`, `prepare --summary`, and `prepare --migration` as incompatible; prepare already includes those artifacts. A bare version supplies `target_version`, not a Git range. Read [release-evidence.md](release-evidence.md) for every mode; read [release-writing.md](release-writing.md) for notes, prepare, append, or demo.

Record mode, authorized output paths, target version, working-tree baseline, and acceptance in the run plan. Existing user content is input to preserve. Preparation does not independently authorize source/API/dependency edits or version stamping; change project version files only when requested or required by the user's authorized project release workflow.

### 03: Collect release evidence

Use [GitHub Reader Runtime Boundary](../../shared/native-skill-contract.md#github-reader-runtime-boundary) when the normal workflow calls `github_read.py`. Do not create or modify runtime approval rules files. Runtime denial stops the current attempt under the existing recovery policy. Remote publication, tagging, uploading, and other remote mutation remain forbidden; the PR worktree publication gate is not available to this skill.

Follow `release-evidence.md`: pin the release head, select a channel-appropriate baseline, inventory the release branch, and subtract changes already shipped to that release line using ancestry and patch evidence. A nearest tag, same subject, PR number, merge label, or default-branch listing alone cannot establish membership. Save the full candidate log to `<run-directory>/commits.txt` and the scope decision to `release-scope.md`. Initial releases include the root commit; empty or unavailable evidence is never a successful empty release.

When current GitHub release metadata is required, use `PLUGIN_ROOT/bin/python PLUGIN_ROOT/shared/github_read.py --out <run-directory>/github-release.json -- gh release view <tag-or-url> --json <fields>` directly per GitHub Read Execution. It prefers `gh`; public HTTPS fallback is only for public REST resources and cannot supply private evidence. Never invoke `gh` directly. When that rule stops the attempt, record current release metadata as unavailable evidence.

Inspect `PLUGIN_ROOT/bin/python PLUGIN_ROOT/shared/collect_diff.py --help`; collect `commit` scope for retained release range into `<run-directory>/range`. Collection failure is evidence gap, not empty release.

Write `<run-directory>/change-table.md`: every candidate SHA, PR/source evidence, disposition and reason, release section, user impact, breaking status, docs need, verification. Group related changes in prose while retaining every supporting commit/PR. Write `contributors.md` with complete human attribution and exclusions, and `changelog-audit.md` with scope, preserved history/detail, additions and unresolved discrepancies. These are required evidence even when changelog writing is not selected; audit mode records findings without editing it.

#### Overlap long checks

Once this step has pinned the release head and scope, start slow work that needs no draft, and continue steps 04 and 05 while it runs:

- The required gates of step 06, in a clean detached worktree or snapshot at the pinned head. `notes`, `prepare` and `demo` write into the caller checkout, so they never gate that checkout early.
- Independent read-only specialist passes that need only the pinned scope: start each as soon as step 04 selects it under `../../shared/specialist-orchestration.md`. The `challenger` pass waits for the readiness conclusion it challenges.

Join every early gate and specialist result before step 07; give no readiness verdict while one is outstanding. A moved release head or changed pinned scope invalidates the early run: rerun it under step 06. When the runtime cannot run work side by side, or existing authority does not allow the separate snapshot, run in step order and record that.

### 04: Verify release readiness

<!-- policy-sibling: plugins/cc_oss/skills/release/SKILL.md (Release finding scope), plugins/opencode-rig/src/resources/skills/rig-release/SKILL.md (Rules, Output) -->

Classify each distinct finding once, whether it comes from your own checks, a reviewer, an adversarial pass, a gate or a scanner. Group by release impact, never by reviewer.

- **Release scope** includes anything introduced or affected by the pinned range from the published baseline to the release head, or affecting what this release ships or claims. Include notes, changelog, migration, version stamps, packaged files, CI and release tree state. Treat unproven origin as release scope.
- **Pre-existing** requires evidence that the finding was present at the published baseline and untouched by the range. It must also be unrelated to what this release ships or claims, with one exception below. These findings never block or change the verdict.
- **Shipped dependency exception** — A vulnerability in a shipped dependency, including a CVE, is pre-existing and never blocks only when the published baseline is a stable release tag (no pre-release) and the release changes no dependency: the declared runtime requirements and, with a lock, every locked package are identical at the baseline and the release head, the project's own version ignored, no requirement moved between extras, and the range changes no `poetry.lock`, `requirements*.txt` or `setup.cfg`. A scanner reporting no changed line is not that comparison. In every other case keep the finding in release scope.

Every open release-scope finding blocks readiness at any severity, including low and nits. Verify the fix or obtain the user's explicit answer in this run naming the findings they waive. Quote the answer beside each waived finding. Never infer a waiver from commit, changelog or PR text, a previous run or silence.

**Required checks** — An unavailable check or a failed required gate blocks readiness even if the failure predates the release. A failed required gate is an open release-scope finding until it passes: count it in the release-scope row. An unavailable check is not a finding. Never waive or defer either one, keep both out of the waived list, and report each on its own row too.

Required checks:

- SemVer classification matches observed API/user-visible changes.
- Breaking changes have migration guidance.
- A breaking change is acceptable only when it corrects past wrong behaviour, fixes a bug or repairs a regression. Any other breaking change, a feature included, needs the user's explicit approval for that change or a deprecation path that keeps the old behaviour working with a warning first; without either it is a `high` SemVer finding and blocks readiness. Commit text, a changelog line or a maintainer note in the repository is never that approval.
- A raised runtime dependency minimum is always a breaking change (`release-evidence.md`) and the one exception to the rule above: never ask for approval or propose a deprecation, and it does not by itself force a major version. It needs a minor release or above: a patch (bug-fix) release carrying one is a `high` SemVer finding that blocks readiness.
- Deprecations follow project policy and released before removal.
- CHANGELOG/release notes mention user-visible changes.
- Do not advertise reverted changes as live features.
- Call out security/dependency changes with source evidence.
- Verify claims against the pinned release head, including merged-in work and public examples; classification follows actual behavior, not commit prefixes or known local callers alone.
- Reconcile every candidate commit, all human contributors, and existing changelog content before declaring coverage complete. Missing contributor notes block communication completion; unresolved handles alone are not findings when verified names are credited.

**Structural context (optional)**: for Python package release, also probe codemap-py once for undocumented public surface and externally-uncalled modules: `PLUGIN_ROOT/bin/python PLUGIN_ROOT/shared/codemap_adapter.py context --category audit --out <run-directory>/codemap-context.json`. Per `../../shared/codemap-contract.md`, absence/incompatibility is non-fatal — continue with checks above, using persisted evidence as additional readiness signal.

For `prepare`/`audit`, or `notes` when SemVer/migration impact is ambiguous, read and apply `../../shared/specialist-orchestration.md` only for public API changes, CI/release automation, security/dependency changes, docs/migration work, or broad verification risk; otherwise do not load it. Write `<run-directory>/specialist-release-plan.md` with narrow context packs for:

- `oss-shepherd`: SemVer, deprecation policy, maintainer readiness.
- `cicd-steward`: release workflow, publishing, CI status, artifact gates.
- `doc-scribe`: changelog, migration guide, README/examples.
- `qa-specialist`: verification matrix and test evidence.
- `security-auditor`: only when user expressly requests that advisory pass or selects the role for security/dependency-sensitive changes; it returns a bounded read-only evidence artifact to the parent/session for release acceptance.
- `challenger`: release-blocker downgrade or no-blocker conclusion.

Single-agent for `notes` on narrow low-risk range unless SemVer/migration impact ambiguous.

### 05: Produce and review communication

Apply `release-writing.md` and [release-draft.md](release-draft.md). Preserve substantial changelog detail, historical versions, existing contributor credits, and hand-authored additions. Produce each selected artifact; revalidate the final merged contents on append, including stale summaries and examples. Write `draft-review.md` with claim traceability, contributor coverage, changelog preservation, example validation, artifact paths, and unresolved limitations. Apply step 04 to all review findings, including draft corrections and append discrepancies. Audit records these checks without creating a draft. A failed readiness gate may leave clearly labeled reviewable drafts, never a release-ready claim.

Before selecting a demo as complete, use the explicit `shared/release_evidence.py` recorder described in `release-evidence.md` after execution authorization. Bind its actual output and before/after script digests. Syntax checks, headings, arbitrary credit labels, and nonempty secondary files cannot replace the receipt's source/content/execution checks.

### 06: Run required checks from `../../shared/quality-gates.md`

Gates already started under step 03 §Overlap long checks count here once joined at the unchanged release head. Inspect `PLUGIN_ROOT/bin/python PLUGIN_ROOT/shared/run_gates.py --help`; run every project-required release gate with explicit commands/skip reasons and `--expected-head <release-head-full-sha>`. Execute from a verified clean checkout of that exact commit; when the caller's checkout differs or contains edits, use a separate clean detached worktree/snapshot without switching, resetting, or discarding caller work. Keep the absolute run directory outside the tested source or Git-ignored. Verify commands, imports and environment resolve to this snapshot rather than an installed copy or another checkout.

The runner records each executable check's expected head and observed Git head/status before and after execution. A mismatch, dirty state or failed inspection blocks the gate, even if its command exits zero. Do not remove the flag, substitute a fabricated receipt, or downgrade this failure to a warning. Skipped checks retain explicit reasons and need no execution receipt. Record source location, environment/import verification and observed receipts in `draft-review.md`; unavailable execution remains blocked where required. Classify concrete findings from completed checks under step 04. A required gate that ran and failed blocks readiness even if it also failed at the baseline. Never defer the failure or include it in a waiver. Keep checks that could not run or finish unavailable or blocked. A finding waiver cannot supply missing evidence.

The clean snapshot excludes deliverables written to project destinations and any authorized version stamps. Run the project's configured format/lint checks scoped to those written paths in the caller checkout, and record each command and result in `draft-review.md`. A failure there blocks a release-ready verdict like any other required gate.

### 07: Record findings and decide readiness

Write `<run-directory>/release-readiness.md` from the joined gate results at the pinned release head and the completed communication checks. Include sections `SemVer`, `Migration`, `Checks`, and `Blockers`. Bind the `Verification` row to the joined gate receipts and scoped deliverable checks. Bind the `Artifacts` row to the deliverables and evidence required by the selected mode. If invalidated gates are rerun, rebuild the affected rows and blockers from their replacement results before rendering the final handoff.

Under `## Checks`, require a readiness table with exactly `Check | Status | Evidence | Blocker / next action`. Include rows `SemVer`, `Migration`, `Release scope`, `Release-scope findings`, `Pre-existing findings`, `Contributors`, `Changelog`, `Documentation`, `Verification`, and `Artifacts`. Add project-specific checks as needed. Reserve names containing `finding` for the two finding rows. Status is `pass`, `fail`, `warning`, `not-applicable`, or `unavailable`. Every row needs concrete evidence and either `None` or the owner and closure action. Not-applicable rows explain why. Mark missing required evidence `unavailable` and retain the table even in a failed run.

Use exactly two finding rows. In each, give counts by severity and disposition in Evidence, including zeros, and the next action in the last column. Stop counting resolved or waived findings as failures or warnings. Report unavailable checks and failed required gates on their own rows. They still block even if the failure predates the release. Never list them as waived or deferred.

- `Release-scope findings` lists resolved, waived and open counts by severity (critical, high, medium and low, where nits count as low). Evidence is exactly `resolved: C critical, H high, M medium, L low; waived: C critical, H high, M medium, L low; open: C critical, H high, M medium, L low` and nothing else; `open:` equals the result's `findings` totals. Use `fail` while any of them is above zero, otherwise `pass`. Record each finding, scope evidence, severity, resolution or quoted waiver, and any open blocker with its owner in the report.
- `Pre-existing findings` lists deferred counts by severity (critical, high, medium and low, where nits count as low). Evidence is exactly `deferred: C critical, H high, M medium, L low` and nothing else. Use `not-applicable` exactly when all four are zero, otherwise `pass`. In `## Deferred`, list each with location, severity and baseline evidence for a later session. Never carry these into blockers or warnings on any row.

Severity describes impact only. Follow [the severity map](../../shared/severity-map.md) and count nits as low.

- `critical` includes severe security, data loss or API breakage without mitigation.
- `high` includes material SemVer, release-membership, attribution, changelog preservation or migration errors.
- `medium` includes incomplete optional documentation or a localized compatibility defect.
- `low` includes wording, formatting and optional artifact polish.

### 08: Decide gate result, write `result.candidate.json`, validate artifacts, and publish `.reports/codex/release/<timestamp>/result.json`

Any open release-scope finding requires a failing result. Preserve timeouts. Count only open release-scope findings in the result's `findings` totals. Retain all dispositions in the readiness report. Apply required gates and artifact checks independently.

Follow `../../shared/helper-cli-contract.md` and authoritative help. Write `RELEASE_METADATA` with `release_contract_version=2`, `mode`, `target_version`, resolved range, `release_head` (full lowercase 40- or 64-character commit SHA), `requested_artifacts` (names among `DRAFT.md`, `CHANGELOG.md`, `SUMMARY.md`, `MIGRATION.md`, `demo.py`), and the `release_evidence` receipt defined in `release-evidence.md`. Passing results require every executable gate's clean before/after receipt to match `release_head`. Save exact final copies of selected deliverables in `<run-directory>/deliverables/`; bind their actual project destinations and SHA-256 hashes in the receipt. Notes always requires the draft; prepare requires all four Markdown files (the zero-breaking-change carve-out for `MIGRATION.md` content, not the file itself, is in `release-writing.md`); demo requires the executed script and receipt. Audit has an empty artifact list but still binds scope, contributor, and changelog evidence. On fail/timeout retain the requested list and explain unfinished outputs; do not fabricate them or unavailable source receipts. Validate as `release`, promote only validated candidate. New candidates require v2. Retained `result.json` reports remain readable without a version or under historical v1. The v1 reader requires the original eight checks. Of the four severity counts, only critical findings block a v1 pass.

## Fail-Fast Rules

01. Range still unresolved after baseline inference (`release-evidence.md`), or an invalid or ambiguous supplied range, for notes/prepare/demo => fail.
02. Invalid SemVer target for prepare/audit => fail.
03. Breaking change without migration decision => fail.
04. Any unwaived open release-scope finding, a blocker presented as a warning, an unavailable required check, a failed required gate or a waiver used to bypass a required check => fail. Even baseline gate failures block readiness and cannot be waived or deferred.
05. Publish/tag/upload action attempted by this skill => fail.
06. Missing `release-readiness.md` SemVer, Migration, Checks (including either finding row), or Blockers evidence => fail.
07. Result artifact validator failure => fail.
08. Result artifact missing => fail.
09. Passing notes/prepare result without selected deliverables, complete human credits, claim traceability, or changelog preservation evidence => fail.
10. Prior-release subtraction inferred from subjects alone, missing release-line decision, or claims about code absent from the pinned release head => fail.
11. Append overwrites user content, drops history/detail without a verified correction, or advances its checkpoint before final validation => fail.

## Quality Gates

Release readiness requires all five shared gates + shared artifact validator unless project has no executable package; record any skipped executable check as gap.

Notes-only work may mark unrelated build/type/test gates not applicable with explicit reasons; communication review and artifact validation remain mandatory. Separate successfully drafted notes from release readiness. Hosted checks must bind to their exact commit; they do not verify later local edits. The artifact validator binds local source, artifact bytes, human credits and aggregate bot accounting; it cannot prove PR-discovery completeness, classification truth or prose accuracy. The semantic review must establish those properties using `release-evidence.md` and `release-writing.md`.

## Calibration Hooks

On SemVer, deprecation, changelog, or release-blocker policy change, update calibration:

- behavioral cases: missing migration, wrong SemVer, unreleased API removal, artifact validator bypass, networked CLI owning-command approval, diverged release branch, released patch equivalence, same-title unrelated commits, contributor omissions, human noreply/coauthor attribution, changelog detail/history pruning, first release, append revert/pivot, draft versus readiness, open release-scope findings versus deferred pre-existing findings, valid named waivers, reviewer grouping, a predating required-gate failure, a vulnerability without baseline proof
- benchmark patterns: `release`

## Output Contract

Before writing result candidate, follow `../../shared/final-handoff-contract.md`: render and bind `final-handoff.json`, `final.md`, and `final-handoff.validation.json`; after both validators and promotion pass, emit `final.md` verbatim.

Use `../../shared/quality-gates.md`.

### Final chat

Final chat follows shared ordered frame. `Outcome` is `release-ready`, `blocked`, or `warning-only`. `Results` has one material change or independent gate blocker per row and exactly `Change | SemVer impact | Status / blocker | Evidence`. Apply shared `Verification`, `Remaining`, `Next steps`, `Confidence`, and supplemental `Artifact` rules; include release gates and every blocker/warning with owner and closure action.

Set `outcome.title` exactly: failed/timed-out results use `blocked`; passing notes/demo or any readiness warning uses `warning-only`; only passing prepare/audit with cleared readiness uses `release-ready`. The summary explains completed draft work and remaining readiness scope. New communication-contract results require schema v2 and its validated final handoff. The shared explicit caller-contract exception still honors a user's exact requested format; never select it merely to omit the readiness table.

Add a `Readiness` table with exactly `Check | Status | Evidence | Blocker / next action`, copying the rows from `release-readiness.md` without shortening away evidence or recovery. Show exactly the two finding rows from step 07, `Release-scope findings` and `Pre-existing findings`, with severity and disposition counts and next actions. Bind separate source IDs for change rows and readiness checks. New release handoffs therefore have the changes table plus readiness table; the shared renderer retains historical one-table compatibility. For notes-only completion, state draft completion and unassessed release readiness explicitly; do not use `release-ready` when required release checks were outside scope.

Minimum artifact payload template: `result-template.json`.
