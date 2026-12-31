---
name: release
description: Draft release notes, changelogs, contributor credits, migration guides, and summaries from traced unreleased changes; assess SemVer readiness without publishing.
---

> Before asking, read [User Questions](../../shared/codex-user-questions.md).

# Release

> Task-size routing follows [Proportional Execution](../../shared/native-skill-contract.md#proportional-execution); this skill's specialized lifecycle and acceptance checks remain authoritative.

Prepare substantial, source-grounded release communication and SemVer readiness evidence. Never tag, publish, upload, push, force-push, or open or merge a pull request. Release documents serve users; the final workflow report serves maintainers and does not replace the release draft.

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
- `audit [version]`: evidence, readiness verdict and the step 04 triage question. It writes its run directory and the private findings record, and after a resolve answer it creates local fix branches and worktrees. It never lands a fix, moves the release branch, waives a finding, stamps a version or writes a release document. Infer an omitted version only from verified project metadata; the record gets `version=next` then.
- `demo [range]`: write and execute a release demonstration using the project environment; a plan alone is incomplete. Never required for non-feature releases.

Normalize `base->head` to `base..head`; retain both literal input and resolved commit IDs. Reject unknown flags, ambiguous ranges, symmetric `...` ranges, or incompatible mode/flag combinations before writing release docs. `--append` applies to notes only; other artifact flags apply to notes only. Reject `prepare --changelog`, `prepare --summary`, and `prepare --migration` as incompatible; prepare already includes those artifacts. A bare version supplies `target_version`, not a Git range. Read [release-evidence.md](release-evidence.md) for every mode; read [release-writing.md](release-writing.md) for notes, prepare, append, or demo.

Record mode, authorized output paths, target version, working-tree baseline, and acceptance in the run plan. Existing user content is input to preserve. Preparation does not independently authorize source/API/dependency edits or version stamping; change project version files only when requested or required by the user's authorized project release workflow. The one route to source fixes is the step 04 triage of `audit` and `prepare`: `code-remediate` makes the fixes the user selects, each in its own worktree, and only `prepare` lands them.

### 03: Collect release evidence

Use [GitHub Reader Runtime Boundary](../../shared/native-skill-contract.md#github-reader-runtime-boundary) when the normal workflow calls `github_read.py`. Do not create or modify runtime approval rules files. Runtime denial stops the current attempt under the existing recovery policy. Remote publication, tagging, uploading, and other remote mutation remain forbidden; the PR worktree publication gate is not available to this skill, triage fixes included.

**Findings record** — In `audit` and `prepare` read [release-findings.md](release-findings.md) before pinning the head and follow [Earlier fixes](release-findings.md#earlier-fixes): it takes up the findings and fixes of earlier runs, then records the pinned head, which stays the audited end for the rest of the run. Its script `release_fix_plan.py` holds every finding and prints the next step of every fix. An `audit` or `prepare` that goes on after a compaction or an interruption, at whatever step, reads that file again and starts with [what it says about resuming](release-findings.md#resume). When `git status` names an unfinished rebase, stop and ask the user to finish it. Any other detached checkout, or an explicit range whose head is not the tip of the checked-out branch, has no release branch to fix: follow [Run without a record](release-findings.md#run-without-a-record).

Follow `release-evidence.md`: pin the release head, select a channel-appropriate baseline, inventory the release branch, and subtract changes already shipped to that release line using ancestry and patch evidence. A nearest tag, same subject, PR number, merge label, or default-branch listing alone cannot establish membership. Save the full candidate log to `<run-directory>/commits.txt` and the scope decision to `release-scope.md`. Initial releases include the root commit; empty or unavailable evidence is never a successful empty release.

When current GitHub release metadata is required, use `PLUGIN_ROOT/bin/python PLUGIN_ROOT/shared/github_read.py --out <run-directory>/github-release.json -- gh release view <tag-or-url> --json <fields>` directly per GitHub Read Execution. It prefers `gh`; public HTTPS fallback is only for public REST resources and cannot supply private evidence. Never invoke `gh` directly. When that rule stops the attempt, record current release metadata as unavailable evidence.

Inspect `PLUGIN_ROOT/bin/python PLUGIN_ROOT/shared/collect_diff.py --help`; collect `commit` scope for retained release range into `<run-directory>/range`. Collection failure is evidence gap, not empty release.

Write `<run-directory>/change-table.md`: every candidate SHA, PR/source evidence, disposition and reason, release section, user impact, breaking status, docs need, verification. Group related changes in prose while retaining every supporting commit/PR. Write `contributors.md` with complete human attribution and exclusions, and `changelog-audit.md` with scope, preserved history/detail, additions and unresolved discrepancies. These are required evidence even when changelog writing is not selected; audit mode records findings without editing it.

#### Overlap long checks

Once this step has pinned the release head and scope, start slow work that needs no draft, and continue steps 04 and 05 while it runs (`prepare` continues step 04 up to its triage, `audit` step 05 up to the same triage):

- The required gates of step 06, in a clean detached worktree or snapshot at the pinned head. `notes`, `prepare` and `demo` write into the caller checkout, so they never gate that checkout early.
- Independent read-only specialist passes that need only the pinned scope: start each as soon as step 04 selects it under `../../shared/specialist-orchestration.md`. The `challenger` pass waits for the readiness conclusion it challenges; in `audit` and `prepare` that is the consolidated finding list.

Join every early gate and specialist result before step 07, and in `audit` and `prepare` before the step 04 triage, so one question covers every finding; give no readiness verdict while one is outstanding. A moved release head or changed pinned scope invalidates the early run: rerun it under step 06. When landed fixes moved the head, the [join](release-findings.md#join) says what to repeat. When the runtime cannot run work side by side, or existing authority does not allow the separate snapshot, run one item after another in step order and record that, with one exception: in `prepare` the step 06 source gates and the selected specialist passes still run before the triage, while the caller checkout holds no draft.

### 04: Verify release readiness

<!-- policy-sibling: plugins/cc_oss/skills/release/SKILL.md (Release finding scope), plugins/opencode-rig/src/resources/skills/rig-release/SKILL.md (Rules, Output) -->

Classify each distinct finding once, whether it comes from your own checks, a reviewer, an adversarial pass, a gate or a scanner. Group by release impact, never by reviewer.

- **Release scope** is a problem this release causes, shown by evidence its row names: a regression (worked at the published baseline, worse at the release head, proved by a run at both refs or by the range's own diff), new behaviour of this release that fails in its documented or ordinary use, a security exposure the range adds, or a defect in the state of the release itself: a required gate, packaged files, version declarations that disagree, a removal that became due with this release, an already-released commit listed again, an open issue about a problem this release causes, the release tree. What was equally true of the last release is pre-existing, except a failed required gate and a defect in the state of the release itself.
- **Pre-existing** is every other defect: the same at the published baseline, or of unproven origin. When the origin is unclear, compare baseline and head once, by a run or by the cited code at both refs. Still unclear, or no comparison possible: record it as pre-existing, its evidence opening with `unverified:`. These findings keep their severity and never block or change the verdict. A reviewer's word on the origin is a lead, never the proof.
- **Performance and optimisation exception** — An idea to make working code faster or lighter on resources is pre-existing and never blocks, also on code the range changed, whoever reports it and without baseline evidence: record it as an optimisation and defer it unless the user chooses to fix it. Not covered: behaviour that existed at the baseline and that the range makes slower or heavier, shown by a measurement or by the changed code, which is a regression in release scope; a failed required gate.
- **Shipped dependency** — A vulnerability in a shipped dependency, including a CVE, is release scope only when the range changed what the release declares and the vulnerable package is one it added or moved. It is pre-existing when the release changes no dependency, when only `uv.lock` changed, which an installation of the published package never reads, and, with evidence `unverified:`, when the origin is unproven. A scanner reporting no changed line proves nothing by itself.
- **Release text, corrected, never a finding** covers a wrong, missing, unsourced or too broad statement in a text of this release: changelog section, release notes, migration guide, summary, and the README, docs pages and docstrings the range changed, or that an intended change of the range made outdated. Whoever reports it, give it no ID, severity or question, and no effect on the outcome. Step 05 corrects what `prepare` writes, and the report gives one line, `Release texts corrected: <n>`; anything else is a preparation item with location and the wording to use. Narrow a claim that is too broad and class the defect behind it on its own: a sentence never moves an old defect into release scope, and code is never changed to make a sentence true. Not covered: a documented promise that code of the range breaks (the code is the finding; never rewrite the docs to match it), text that is wrong because a version or a commit in the range is, a security exposure, an already-released commit listed again.
- **Preparation item, not a finding** covers work only this release needs that is not done yet: the version bump to the target while all declarations agree with each other (name the agreed version beside the target), missing changelog entries, this release's section of the project's own migration or upgrade guide, docs that still call shipped work unreleased or name the last released version as the current one, and a feature missing from the product docs. Whoever reports it, give it no ID or severity, do not save it, count it or ask about it, and never put it into a fix package, branch or pull request, which would publish part of the release early. `prepare` writes the changelog and the release documents in step 05; everything else is the user's, in the release commit, and no mode edits it unless the request names it. List the items under `## Release preparation` in the readiness report with location and owner. They never change the status of a readiness row or the outcome. A recorded finding that is only such an item or a release text becomes `resolved` with the reason `release preparation`.
  - Still a finding: version declarations that disagree, and a required gate that fails because of the gap.

An open release-scope finding of `critical`, `high` or `medium` severity blocks readiness. Verify the fix or obtain the user's explicit answer naming the findings they waive, given in this run or still printed by `show` as `ANSWERED=<ID>`; a `medium` one can also be deferred by **One round per release**. Quote the answer beside each waived finding. Never infer a waiver from commit, changelog or PR text or silence. Save a `low` release-scope finding, nits included, as `deferred` with the reason `low, not blocking` and count it in `deferred:` of the release-scope row: it blocks nothing and is never asked about.

**One round per release** — A release gets one search, one triage question, one set of fixes and one check of what the fixes brought; then it finishes. A release is everything since the last published one, so another version number starts no second round. The round ends when `triage` is noted (`none` when nothing was asked; an `audit` ends it only when it started a fix) and stays over in every run on this branch until the next release is published, by a tag or by `close --reason`; `pin` marks those `ROUND=closing`. What any source first finds after it:

- `medium`: `save` defers it by itself and prints `LATE=<ID>`, which `pin` and `show` repeat. Never ask about it; it blocks nothing. Count it in `deferred:` of the release-scope row and name its ID in the report and in the final chat, for the next release. When the user picks it by ID, save it `open` with the literal answer, in this run or, once it is closed, in the next one between `begin` and the triage; from then on it counts like any other.
- `critical` and `high`: open, asked about and blocking like any other. So is a failed required gate of any severity: its row carries `"gate": true`, and `save` then refuses every waiver and deferral.
- A defect in the state of the release itself (version declarations that disagree, wrong packaged files, an already-released commit listed again, foreign changes in the release tree): `high` at least, whenever it is found, because the next release cannot take it over.
- A finding of the round that is still open stays open; this rule never takes one out.

Never start another search, fix set or review wave because the last one found something. Without a record apply the same rule by hand and within this run only, from the triage answer in `findings.md`; `notes` and `demo` have no triage and no round.

**Two fix rounds, then a decision** — For a source file a `SETTLE=` line names, or a defect a fix of this release caused, start no further patch without the user's decision. Leave out one that `save` deferred as `LATE=`. Ask once per file or cause, right before the triage question, and leave those findings out of its resolve choices:

- `Revert the change`, recommended in a patch release: a resolve answer for those IDs. Its package takes out the change of this release that caused the finding, with its later fixes and their tests; step 05 drops the changelog entry once the revert landed, never before.
- `One more fix`: a resolve answer for those IDs, with an ordinary package.
- `Next release`: save `deferred` with the quoted answer.
- `State the limit`, only in `prepare`: save `waived` with the quoted answer, and name the limit in the release texts.

A failed required gate is offered neither of the last two. No answer leaves the finding open and unpatched.

**A rerun reads what is new** — `REVIEW=delta` or `REVIEW=none` from `pin` names the commits after the last complete review. Specialist and adversarial passes read only those; scope accounting, gates and release texts keep the whole range. A release-scope finding first seen now on code unchanged since then is marked `missed earlier` and falls under **One round per release**. When every planned pass read its part and its findings are saved, run `reviewed`: a pass that only could not run something has read it. Otherwise never run it: those commits stay due, and the report names what nobody read. A first release has no baseline commit: skip it, and every run reads the whole release.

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
- For each public function, class, command or option the range changes, compare its behaviour at the published baseline and at the release head on ordinary and documented inputs. Do this first: a regression the release causes is what this audit exists to find. Reading alone misses some, so also run the test tree of the published baseline once against the source of the release head, both from `git worktree add --detach` in scratch directories under the run directory, because an archive can leave the tests out, and removed afterwards, with the project's test command and without network tests; confirm that the import resolves to the scratch copy. A test that passes at the baseline and fails at the head is proof at both refs, unless the range announces the change or the test uses a private name. No baseline, no tests, not runnable or over 10 minutes: record `Last release's tests: not run (<reason>)`, which blocks nothing. Report every sibling of one cause in one finding.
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

#### Consolidate findings

In every mode, merge the findings of all sources into one row per root cause with ID, class, severity, finding, location, every source, scope evidence and disposition.

- **`audit` and `prepare`**: [save](release-findings.md#findings) every row in the record before the triage question, whatever will be answered; the script gives the IDs. Add the recorded findings as [Earlier fixes](release-findings.md#earlier-fixes) says. Render `<run-directory>/findings.md` with `table --out`.
- **`notes` and `demo`**: write `<run-directory>/findings.md` yourself, with `R<n>` for release scope and `P<n>` for pre-existing, from 1.
- An ID never hints at the finding and stays when the class changes. A waiver from an earlier run counts only while `show` prints it as `ANSWERED=`.

**Pure docs findings** — A defect whose cause and fix sit only in text and that no rule above takes out, such as an old error in a docs page, is pre-existing and saved as `medium` at most, whatever grade a source, the severity map or an earlier run gave it. Not capped: a security exposure and a failed required gate.

Keep the highest severity any source gave and the strictest obligation. Only a failed required gate command keeps its own row, linked to the row of its cause: the validator counts one open finding per failed gate command, and an approval or waiver of the cause never covers the gate. The evidence, not the source, decides the class. Sort by class, release scope first, then by severity.

#### Triage in `audit` and `prepare`

`notes` and `demo` never ask: they report the list and name `audit` or `prepare` as the route to fixes. `prepare` asks before step 05, `audit` after steps 05 and 06.

1. `prepare` settles breaking-change approvals first under the rule above; an approval saves that finding as `resolved` with the quoted answer as its reason. A later `CHECK=` line for it asks whether the approved change is still the same: then save it again with that quote, without a new question. `audit` leaves them open and names `prepare` for them.
2. Leave out findings whose fix is under way, `low` release-scope findings and pre-existing ones: give the count of the latter by severity, name the `critical` and `high` ones, and point to the table. Preparation items and release texts are no findings and never appear here.
3. No release-scope finding left: ask nothing, note `triage=none` and record the rest.
4. With a record, run `checkout --end <pinned head>` and, unless the request is local-only, `targets --end <pinned head>`. A failure removes no choice of this question: name each `! BLOCKED` reason of `checkout` in it with what the user has to clear before the fix can land, and keep a `targets` failure for the location question.
5. Save the question and its IDs with `note`, or in `findings.md` without a record, show the rendered table once and ask one decision through User Questions, naming the finding IDs each choice covers.

| Choice | `audit` | `prepare` |
| -- | -- | -- |
| `Resolve release scope`: recommend it while a release-scope finding is open | Fix those and defer the pre-existing ones | The same |
| `Resolve all` | Fix the pre-existing ones too | The same |
| `Record only` (`audit`), `Record all and continue` (`prepare`) | Waive nothing: release-scope findings stay open and `prepare` asks again; defer the pre-existing ones | Waive every release-scope finding named in the question, except a failed required gate, a breaking change and disagreeing version declarations, and defer the pre-existing ones |
| `Leave open`: offered and recommended only when no resolve choice is left and a release-scope finding is open | Not offered | Waive nothing and write the documents: release-scope findings stay open, so the release is not ready; defer the pre-existing ones |
| `Stop` | Not offered | End the run with a failing result, the release-scope findings open and the pre-existing ones deferred |

Omit a resolve choice that covers nothing or repeats another. With only pre-existing findings to resolve, recommend `Record all and continue` in `prepare` and `Record only` in `audit`: they never block. A recorded no-commit instruction or a run without a record leaves no resolve choice. Both resolve choices state that they also authorize landing the verified fixes on the release branch, by this or a later `prepare`.

The question also names what no fix run can close, with its owner and proof:

| Finding | Owner | Proof |
| -- | -- | -- |
| Code, docs, CI or dependency file | A fix package | The cited behaviour is gone at the final release head |
| A failed required gate caused by a file | The package or step that owns the file | Open until the same workflow and event pass on the final release head, whoever fixed it |
| A failed required gate that needs only a rerun or that no package owns, version declarations that disagree, a release file no step writes, a review verdict without findings, a withheld vulnerability whose details are not on this machine | `your action` | The user; it stays open, or waived where a waiver is allowed |

Because the question names the IDs, `Record all and continue` is the explicit waiver; quote it beside each finding. It never covers a failed required gate, an unavailable check, approval of a breaking change or version declarations that disagree: those stay open until they are corrected. Only an answer that names the ID waives one of the last two; nothing waives the first two. While a version bump is pending, the summary and the first next step say that the package still builds as the old version and must not be tagged before the bump. Silence waives nothing and starts no fix; when no answer can be obtained, note `triage=unanswered` and continue with the release-scope findings open and the pre-existing ones deferred.

Before acting on the answer save it literally with `note`, and with `save` the new state, answer and reason of every finding it waives or defers; without a record write both into `findings.md`. Reuse it in a resumed run. Ask this once per run. A `critical` or `high` release-scope finding first seen later stays open until it is fixed or waived by name; a `medium` one is deferred under **One round per release**, and so is a pre-existing one.

After the answer:

- **Resolve**: follow [release-findings.md](release-findings.md) from [Build packages](release-findings.md#build-packages): it groups the fixes, asks where they go (in place, one separate PR or focused PRs) and runs them. `audit` then ends as it says.
- **`Stop`**: skip all drafting and the release gate. Of step 05 write only `draft-review.md`, with every section it could not cover marked `not performed: stopped at triage`, then run steps 07 and 08, the open findings record included.
- **Any answer but `Stop`, or no question, in `prepare`**: with a record, run the [release gate](release-findings.md#release-gate) before step 05, and after a resolve answer the [question about critical findings](release-findings.md#critical-findings-before-drafting).

### 05: Produce and review communication

Apply `release-writing.md` and [release-draft.md](release-draft.md). Preserve substantial changelog detail, historical versions, existing contributor credits, and hand-authored additions. Produce each selected artifact; revalidate the final merged contents on append, including stale summaries and examples. Write `draft-review.md` with the sections `Claims` (traceability), `Contributors` (coverage), `Changelog preservation`, `Examples` (validation), `Deliverables` (artifact paths) and `Limits`; a failing result needs them too. Apply step 04 to all review findings, including draft corrections and append discrepancies. Audit records these checks without creating a draft. A failed readiness gate may leave clearly labeled reviewable drafts, never a release-ready claim.

Before selecting a demo as complete, use the explicit `shared/release_evidence.py` recorder described in `release-evidence.md` after execution authorization. Bind its actual output and before/after script digests. Syntax checks, headings, arbitrary credit labels, and nonempty secondary files cannot replace the receipt's source/content/execution checks.

### 06: Run required checks from `../../shared/quality-gates.md`

Gates already started under step 03 §Overlap long checks count here once joined at the unchanged release head. Inspect `PLUGIN_ROOT/bin/python PLUGIN_ROOT/shared/run_gates.py --help`; run every project-required release gate with explicit commands/skip reasons and `--expected-head <release-head-full-sha>`. Execute from a verified clean checkout of that exact commit; when the caller's checkout differs or contains edits, use a separate clean detached worktree/snapshot without switching, resetting, or discarding caller work. Keep the absolute run directory outside the tested source or Git-ignored. Verify commands, imports and environment resolve to this snapshot rather than an installed copy or another checkout.

The runner records each executable check's expected head and observed Git head/status before and after execution. A mismatch, dirty state or failed inspection blocks the gate, even if its command exits zero. Do not remove the flag, substitute a fabricated receipt, or downgrade this failure to a warning. Skipped checks retain explicit reasons and need no execution receipt. Record source location, environment/import verification and observed receipts in `draft-review.md`; unavailable execution remains blocked where required. Classify concrete findings from completed checks under step 04. A required gate that ran and failed blocks readiness even if it also failed at the baseline. Never defer the failure or include it in a waiver. Keep checks that could not run or finish unavailable or blocked. A finding waiver cannot supply missing evidence.

The clean snapshot excludes deliverables written to project destinations and any authorized version stamps. Run the project's configured format/lint checks scoped to those written paths in the caller checkout, and record each command and result in `draft-review.md`. A failure there blocks a release-ready verdict like any other required gate.

### 07: Record findings and decide readiness

Write `<run-directory>/release-readiness.md` from the joined gate results at the pinned release head and the completed communication checks. Include sections `SemVer`, `Migration`, `Checks`, and `Blockers`. Bind the `Verification` row to the joined gate receipts and scoped deliverable checks. Bind the `Artifacts` row to the deliverables and evidence required by the selected mode. An `audit` with a fix outstanding reports it as [End of an audit](release-findings.md#end-of-an-audit) says. In `prepare`, first write and check the [open findings record](release-writing.md#open-findings-record), so the counts include a failure of its checks, and, with a record and unless `Stop` ended the triage, repeat the [release gate's last check](release-findings.md#release-gate); when it adds `RERUN=`, write and check the open findings record again. If invalidated gates are rerun, rebuild the affected rows and blockers from their replacement results before rendering the final handoff.

Under `## Checks`, require a readiness table with exactly `Check | Status | Evidence | Blocker / next action`. Include rows `SemVer`, `Migration`, `Release scope`, `Release-scope findings`, `Pre-existing findings`, `Contributors`, `Changelog`, `Documentation`, `Verification`, and `Artifacts`. Add project-specific checks as needed. Reserve names containing `finding` for the two finding rows. Status is `pass`, `fail`, `warning`, `not-applicable`, or `unavailable`. Every row needs concrete evidence and either `None` or the owner and closure action. Not-applicable rows explain why. Mark missing required evidence `unavailable` and retain the table even in a failed run.

Use exactly two finding rows. In each, give counts by severity and disposition in Evidence, including zeros, and the next action in the last column. Stop counting resolved or waived findings as failures or warnings. Report unavailable checks and failed required gates on their own rows. They still block even if the failure predates the release. Never list them as waived or deferred.

- `Release-scope findings` lists resolved, waived, deferred and open counts by severity (critical, high, medium and low, where nits count as low). Evidence is exactly `resolved: C critical, H high, M medium, L low; waived: C critical, H high, M medium, L low; deferred: C critical, H high, M medium, L low; open: C critical, H high, M medium, L low` and nothing else; `deferred:` holds the `low` ones, the `medium` ones found after the fix round and those the user deferred by name, and `open:` equals the result's `findings` totals. Use `fail` while any of them is above zero, otherwise `pass`. Record each finding, scope evidence, severity, resolution or quoted waiver, and any open blocker with its owner in the report.
- `Pre-existing findings` lists deferred counts by severity (critical, high, medium and low, where nits count as low). Evidence is exactly `deferred: C critical, H high, M medium, L low` and nothing else. Use `not-applicable` exactly when all four are zero, otherwise `pass`. In `## Deferred`, list each with location, severity and scope evidence for a later session. List one fixed in this run as resolved in the report and do not count it as deferred. One that is `open` in the record, because its chosen fix has not landed, stays `open` in the report and the open findings record; this row has no other count, so include it in `deferred:` and name the fix in the last column. Never carry these into blockers or warnings on any row; an outstanding fix fails an audit because the release head will move, not because of its finding.

Severity describes impact only. Follow [the severity map](../../shared/severity-map.md) and count nits as low.

- `critical` includes severe security, data loss or API breakage without mitigation.
- `high` includes material SemVer and release-membership errors, and a migration path that does not work in the code.
- `medium` includes an old error in a docs page outside the texts of this release, or a localized compatibility defect. A wrong text of this release is no finding (step 04).
- `low` includes wording, formatting and optional artifact polish.

### 08: Decide gate result, write `result.candidate.json`, validate artifacts, and publish `.reports/codex/release/<timestamp>/result.json`

Any open release-scope finding requires a failing result. So does a `RERUN=` line or an unproved landing at the release gate, which no waiver clears. Preserve timeouts. Count only open release-scope findings in the result's `findings` totals. Retain all dispositions in the readiness report. Apply required gates and artifact checks independently.

Follow `../../shared/helper-cli-contract.md` and authoritative help. Write `RELEASE_METADATA` with `release_contract_version=2`, `mode`, `target_version`, resolved range, `release_head` (full lowercase 40- or 64-character commit SHA), `requested_artifacts` (names among `DRAFT.md`, `CHANGELOG.md`, `SUMMARY.md`, `MIGRATION.md`, `demo.py`), and the `release_evidence` receipt defined in `release-evidence.md`. Passing results require every executable gate's clean before/after receipt to match `release_head`. Save exact final copies of selected deliverables in `<run-directory>/deliverables/`; bind their actual project destinations and SHA-256 hashes in the receipt. Notes always requires the draft; prepare requires all four Markdown files (the zero-breaking-change carve-out for `MIGRATION.md` content, not the file itself, is in `release-writing.md`); demo requires the executed script and receipt. Audit has an empty artifact list but still binds scope, contributor, and changelog evidence. On fail/timeout retain the requested list and explain unfinished outputs; do not fabricate them or unavailable source receipts. In `audit` and `prepare` with a record [close the run](release-findings.md#report) before rendering the final handoff. Validate as `release`, promote only validated candidate. New candidates require v2. Retained `result.json` reports remain readable without a version or under historical v1. The v1 reader requires the original eight checks. Of the four severity counts, only critical findings block a v1 pass.

## Fail-Fast Rules

01. Range still unresolved after baseline inference (`release-evidence.md`), or an invalid or ambiguous supplied range, for notes/prepare/demo => fail.
02. Invalid SemVer target for prepare/audit => fail.
03. Breaking change without migration decision => fail.
04. Any unwaived open release-scope finding, a blocker presented as a warning, an unavailable required check, a failed required gate or a waiver used to bypass a required check => fail. Even baseline gate failures block readiness and cannot be waived or deferred.
05. Publish/tag/upload/push action, or opening or merging a pull request, attempted by this skill => fail. An `audit` that lands a fix or offers a waiver => fail.
06. Missing `release-readiness.md` SemVer, Migration, Checks (including either finding row), or Blockers evidence => fail.
07. Result artifact validator failure => fail.
08. Result artifact missing => fail.
09. Passing notes/prepare result without selected deliverables, complete human credits, claim traceability, or changelog preservation evidence => fail.
10. Prior-release subtraction inferred from subjects alone, missing release-line decision, or claims about code absent from the pinned release head => fail.
11. Append overwrites user content, drops history/detail without a verified correction, or advances its checkpoint before final validation => fail.
12. A finding counted as resolved without proof on the release head (for a release-preparation file, on the final checked deliverable; for a fix that `RERUN=` left unaudited, on the printed `HEAD_SHA=`), a pull request taken as merged on the user's word or a matching branch name (the answer `It is on the branch` only hands content to the audit that follows), an unverified fix landed after the pin, a merge at the release gate that brings unaudited files or commits, except commits that change no file in the end, a recorded fix ignored, a fix whose `NEXT` is `ask` passed over at the release gate without a question, a landing that could not be proved at the release gate, or content on the release branch after the audit that differs from the verified fixes, release files apart => fail.

## Quality Gates

Release readiness requires all five shared gates + shared artifact validator unless project has no executable package; record any skipped executable check as gap.

Notes-only work may mark unrelated build/type/test gates not applicable with explicit reasons; communication review and artifact validation remain mandatory. Separate successfully drafted notes from release readiness. Hosted checks must bind to their exact commit; they do not verify later local edits. The artifact validator binds local source, artifact bytes, human credits and aggregate bot accounting; it cannot prove PR-discovery completeness, classification truth or prose accuracy. The semantic review must establish those properties using `release-evidence.md` and `release-writing.md`.

## Calibration Hooks

On SemVer, deprecation, changelog, or release-blocker policy change, update calibration:

- behavioral cases: missing migration, wrong SemVer, unreleased API removal, artifact validator bypass, networked CLI owning-command approval, diverged release branch, released patch equivalence, same-title unrelated commits, contributor omissions, human noreply/coauthor attribution, changelog detail/history pruning, first release, append revert/pivot, draft versus readiness, open release-scope findings versus deferred pre-existing findings, valid named waivers, a `medium` finding first seen after the fix round, a pull request changed in review, reviewer grouping, a predating required-gate failure, a vulnerability without baseline proof, the triage question of `audit` and `prepare`, fixes started by an audit, an audit that lands or waives, a recorded fix of an earlier run, fix routes, a disproved finding closed without a commit, a foreign pull request with the same branch name, a pull request nobody has opened at the release gate, a merge that brings unaudited commits, unaudited commits after a join, a failed fix package, an unpatched vulnerability in public text
- benchmark patterns: `release`

## Output Contract

Before writing result candidate, follow `../../shared/final-handoff-contract.md`: render and bind `final-handoff.json`, `final.md`, and `final-handoff.validation.json`; after both validators and promotion pass, emit `final.md` verbatim.

Use `../../shared/quality-gates.md`.

### Final chat

Final chat follows shared ordered frame. `Outcome` is `release-ready`, `blocked`, or `warning-only`. `Results` has one material change or independent gate blocker per row and exactly `Change | SemVer impact | Status / blocker | Evidence`. Apply shared `Verification`, `Remaining`, `Next steps`, `Confidence`, and supplemental `Artifact` rules; include release gates and every blocker/warning with owner and closure action. After `audit` and `prepare`, `Next steps` also names every item under `## Release preparation` that is still to do, with its location, as work before the tag, and every `LATE=` finding with ID, severity and location, for the next release.

Set `outcome.title` exactly: failed/timed-out results use `blocked`; passing notes/demo or any readiness warning uses `warning-only`; only passing prepare/audit with cleared readiness uses `release-ready`. The summary explains completed draft work and remaining readiness scope. New communication-contract results require schema v2 and its validated final handoff. The shared explicit caller-contract exception still honors a user's exact requested format; never select it merely to omit the readiness table.

Add a `Readiness` table with exactly `Check | Status | Evidence | Blocker / next action`, copying the rows from `release-readiness.md` without shortening away evidence or recovery. Show exactly the two finding rows from step 07, `Release-scope findings` and `Pre-existing findings`, with severity and disposition counts and next actions. Bind separate source IDs for change rows and readiness checks. New release handoffs therefore have the changes table plus readiness table; the shared renderer retains historical one-table compatibility. For notes-only completion, state draft completion and unassessed release readiness explicitly; do not use `release-ready` when required release checks were outside scope.

Minimum artifact payload template: `result-template.json`.
