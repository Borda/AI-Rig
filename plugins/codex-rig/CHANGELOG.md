# Changelog

## 0.63.1

- **A release takes one round of finding and fixing**: the release skill searches once, asks once, fixes once, checks what the fixes brought once and then finishes.
  - A `medium` problem first found after that round is recorded for the next release and named in the report. It is not asked about and blocks nothing. `critical` and `high` ones, a failed required gate and problems of the release itself, such as version numbers that disagree, still block. An `audit` that starts no fix does not use up the round.
  - Once a review finished, a rerun reads only later commits, also when a reviewer could not run something. The first release of a project is still read whole every time.
- A fix pull request you adapted during review leads to one short `prepare`, which reads only the later commits and asks only about what is still open and about answers whose files changed or that name no file. A problem that is fixed on the release branch is never offered for a waiver.
- Committing the changelog or the release's own files in `releases/<version>/` no longer makes the release not ready, and an answer about the changelog is no longer asked again because the file changed.
- A failed required gate can no longer be waived or deferred in the private record of a release, and a fix that lost one of its findings cannot land before it is checked again.
- The release audit also runs the tests of the last release against the new code to find regressions.

## 0.63.0

- Queue PR reviews and isolated remediations with `--batch N`. The initial limit is two active jobs. Resume interrupted work with `--resume-batch` and prepare local inline review drafts against refreshed discussion with `--reply`.
- Use `--resolve-all` to select eligible findings and `--commit` to choose their grouping. Unattended remediation defaults to verified topic commits. With `--approve-push`, each eligible PR waits for its own approval after local work finishes. A stale offer can wait while other PRs proceed.

## 0.62.1

- The release skill blocks only on problems the release causes, each with its proof: a regression from the last release, new behaviour that fails in its documented use, an added security exposure or a defect in the release state. Every other finding is recorded as pre-existing, one of unproven origin included and marked `unverified`. Findings of low severity no longer need a fix or a waiver.
- The release skill corrects wrong or too broad statements in the changelog, notes and migration guide instead of reporting them as findings, and never changes code to make a sentence true.
- A release rerun gives reviewers only the commits after the last complete review and keeps earlier waivers while the release and the files they name are unchanged. A known finding keeps its ID and is open again when it returns or grows into a bigger problem of the release. After two rounds of fixes to one source file, you decide before anything is patched again.
- Code Review compares each changed public function with the base and reports an input that worked before and no longer does as blocking unless the change states it.
- After its fixes, Code Remediate compares the result with the reviewed version and the target. An input that worked before and that a fix of the run, or its merge of the target, is shown to have broken, without a finding asking for it, keeps the finding unresolved and blocks the commit and publication offers, even when all tests pass; other lost inputs are reported.

## 0.62.0

- When runtime policy permits, Code Remediate asks once before resolving open GitHub review threads. It resolves verified fixes silently and briefly explains rejected requests before resolving them.
- Code Remediate refreshes a contributor branch that advances during publication and carries forward the remaining fixes before requesting approval for the new commit.
- Code Remediate commits one verified finding locally in explicit PR `--worktree` runs without another prompt. Explicit commit preferences and separate push approval still apply.
- The release skill lists a pending version bump, missing changelog entries, a missing migration guide section and docs that still say "unreleased" as release preparation instead of findings. They are not part of the question about fixes and never go into a fix PR; what `prepare` does not write itself is listed for your release commit.
- When you rebase the release branch on merged fix PRs before release `prepare`, it finds the fixes on the branch and judges the findings closed before the rebase again. Without a rebase it copies the checked commits or merges the PR, as before. Landing a merged fix PR never stashes your local edits.
- The release skill ties release scope to defects, gaps and regressions from the release's own changes. Performance and optimisation ideas are recorded and never block, unless the release itself causes the slowdown.
- The release skill grades a finding that is only about documentation text as medium at most, except a security exposure. One in release scope still has to be resolved or waived before the release is ready.

## 0.61.0

- Code Remediate offers a checklist for open PR review threads, with short replies explaining why a requested change was declined or did not apply. You post replies and resolve threads on GitHub.
- **Release findings are triaged and can be fixed from the audit**: `release audit`, alone or inside `prepare`, merges the findings of its checks and reviewers into one list, sorted by release scope or pre-existing and then by severity, and asks once whether to resolve the release-scope ones, resolve all, or only record them. In `prepare` recording also waives the release-scope findings it names, except a failed required check, a breaking change and a version stamp, and you can stop.
  - Fixes go in place on the release branch, into one separate pull request, or into up to four focused ones. Pull requests start where the release left its target branch, so they carry no changelog or other release preparation. When the release branch is not the default branch, you choose that target. Pull requests need a repository on `github.com`; elsewhere only fixes in place are offered.
  - Fixes run through `code-remediate`, each in its own worktree, so your checkout is left alone until a fix lands. One failed fix does not hold back the others, except with one separate pull request, which is all or nothing. Codex prepares each pull request and prints the commands; you push, open and merge it.
  - Every `audit` and `prepare` keeps its findings, with details, your answers and the state of each fix, in one private record per release branch under `.plans/active/`, outside Git and across sessions. A waiver or deferral holds for one run.
  - An audit on its own ends as not ready with the fixes listed. The next `prepare` lands what is finished before its audit. Only the exact commits that passed the checks are landed for you; for a pull request that changed during its review it names the merge commit and the files that differ, you bring it in, and the audit judges it. It asks once about every fix that only you can move on, also about one that never finished.
  - A fix counts as landed only when the release branch holds exactly the files that were checked, and a pull request only when it belongs to this fix. Any other content that reached the branch after the audit, or a landing that cannot be proved, keeps the release not ready until `prepare` has run again. A landing never replaces a local file Git has no copy of.
  - `open-findings.md` beside the release documents lists every waived, open and deferred finding. Until a tagged release contains the fix of a recorded vulnerability it shows only safe fields: no answers, reasons, paths of fixes or commit titles. A list from another machine is read by the audit like a review.
  - The record stays until a tag contains the fixes. Until then every run on changed code looks at resolved findings again, so a fix that was taken back does not go unnoticed.
  - A pull request counts only by its address, never by its branch name: you name the address of one you opened yourself. Any commit on the release branch after the final landing check keeps the release not ready until `prepare` has run again, except your commit of the release files and the version bump.
  - The record and the fixes need Git 2.36 or newer; with an older one the findings are only reported.
- **Notable changes explain themselves**: in a release draft every Notable changes entry is now written in full. It says what the problem was and when it showed, how it is resolved, and every effect on users, including what they have to do. Implementation details stay out.
- **Release readiness table accepts short separator rows**: a readiness table written with `| -- |` was refused with an error that named another skill, and the finished run could not be saved. Any valid Markdown separator is accepted now.
- **Release notes leave out fixes for defects users never had**: a fix for something that broke and was repaired within the same release gets no Fixed entry, also when it was merged before `prepare` started.
- **One progress table for the whole review loop**: when a review loop continues in a linked run, the table now shows every round since the first one, numbered through, instead of starting again at round 1. Repeats of problems from earlier runs are counted as old, so a loop that keeps finding the same weak spots is visible.
- **A review loop that no longer improves ends**: until now every continuation of a loop started its comparison again, so a loop could go on for many rounds although its score did not fall. Now all linked runs count as one series. When a full review of changed code scores the same or more, or falls by less than half twice in a row, the helper refuses another full review. You choose between removing the part that keeps failing, going back, or accepting the rest as limits.
  - A redesign has to remove logic. When a later round names the same component again, more patches are no longer offered. The redesign question names at most the three heaviest components.
  - A fresh reviewer checks each batch of fixes on its own before the next full review. A serious new defect in it means that the batch is taken back.
  - The shares now also count defects that a fix brought back and older problems that a review had overlooked, so poor fixes are no longer hidden behind the repeat count.
- **Repeating findings lead to a redesign question**: when repeats of earlier problems exceed 15% of the findings that were open in the last earlier round of the same scope, the review loop no longer goes on patching those components. It names them, gets a second opinion on a redesign when one is available, and asks you to decide. Before, that question came only when one finding was open for the third time.

## 0.60.7

- **A stuck command no longer hangs a skill**: Git reads stop after 30 seconds, Git commands that write a checkout after 10 minutes and a project test run after two hours, each with an error that names the cause.
- **Tests are chosen from the right repository**: the choice of tests to run ignores inherited `GIT_*` variables that point at another repository.
- **Refusals name their reason**: finalizing with a result file of another run now lists the error and a hint, and preparing a review whose source changed ends with a failure code instead of a traceback.
- **Same choice on every run**: when several records, worktrees or role files rank equally, the same one is now picked on every run and machine.
- **Rules against flaky tests**: the shared testing baseline now says how to keep a test independent of order, date and machine load, and how to write a refusal test that can fail.

## 0.60.6

- **Code Remediate** can reverify a recorded integration merge after an interrupted linked-worktree delivery, so an explicit push request can reach the existing publication approval without rewriting the original report.
- **Collapsed notable changes**: a release draft now puts each Notable changes category in a collapsed block with a bold label instead of a heading, so readers open only the categories they care about.
- **Joined PR reviews**: When dependency preparation is blocked before reviewers start, the source review now continues and its validated findings are combined with online comments, with failed checks kept visible.
- **Unfinished PR reviews**: the Stop hook can now prompt the agent to continue a collected review when grouped setup commands hid the active run, including during remediation with `+review`.
- **Raised minimum versions are breaking**: the release skill now lists a higher minimum for a runtime dependency or extra as a breaking change, even when a bot or chore commit made it, without asking you to approve or deprecate it. It needs a minor release or above, so a patch release carrying one is not ready.

## 0.60.5

- **Sync installs jobs-runner**: Codex sync now adds and updates the `jobs-runner` plugin beside `colab-session`.

- **Redesign advice for findings that keep coming back**: after every review round, a stopping one included, `challenge-resolve` now groups `medium` or higher findings still open for a third round, counted across linked runs, and takes their history (what was found, what was tried, why it did not hold) to one read-only advisory pass that weighs a redesign against more patches. The answer reaches you per group in the loop's redesign question, and you still decide; with no advisory route the question says so. At most one consultation per round and six across linked runs. A new read-only `--long-unresolved` report in the loop helper lists those findings and the rounds they were open. A third fix of the same finding is now refused also when its earlier occurrences were in linked runs, until the user's decision on it is recorded with the fix, and a repeat from a linked run needs a recorded root cause. Rounds recorded before are not judged again.

## 0.60.4

- **Calibration reads documentation pages**: the workflow-summary scan now also covers the plugin's `docs/*.md` pages, so a workflow summary that moved out of the slim README is still checked for the same prevention rules.

## 0.60.3

- **Review loops default to 4 rounds**: a convergence loop started by a skill workflow, or by a request that names no clean-acceptance goal, now stops after 4 review rounds past the baseline when no round budget is stated, reports the open findings and asks before going on; an unconfirmed delta review at the limit stops it the same way. A request to repeat until clean or to resolve all findings keeps the strict-decrease bound with no default. (unmeasured)

## 0.60.2

- **GitHub reads stay on github.com**: the read-only `gh` allowlist now refuses a `view`, `pr diff` or `pr checkout` command whose `-R`/`--repo` value (including `git@host:owner/repo`), `gh repo view` repository argument or URL argument names another host, as it already did for `gh api --hostname`; a repository or URL on github.com still runs.
- **Loop review scope**: every round of a convergence ledger now declares its review `scope`, `full` or `delta` (ledger schema 4; schemas 2 and 3 load and record as before). A round is compared only with the latest earlier round of the same scope, so a delta review that shrinks by construction no longer reads as convergence and a full review after delta reviews is held against the last full review; two consecutive slow readings of one scope still stop the loop. A delta review with nothing open reads `delta-unconfirmed` and is never clean or early-stop eligible: a full review must confirm it. The `--progress` share lines name the round they compare with.

## 0.60.1

- **Code Remediate** resumes authorized work after a failed check or an interrupted review. When work must pause, the handoff explains the cause, who can act and what allows the run to resume.
  - The Stop hook tracks a pending `+review` before checkout and distinguishes a completed local report from unfinished agent work or a pending push decision. It can prompt recovery once and honors user pauses and prior decisions.
  - The collector rejects output nested in a recognized review checkout before creating a worktree and names the run directory to use instead.
  - Worktree publication checks the candidate receipt before asking for approval. The workflow can regenerate a missing or stale receipt and prevents duplicate offers when a publication follow-up already exists.
  - For incomplete runs with only a target merge, the finalizer verifies the clean worktree and both parents. It keeps unresolved findings visible without requesting a separate finding commit.
  - The Stop hook yields to a user-requested pause in every common phrasing at each delivery and result checkpoint, and a Windows spelling of the handover report path no longer defeats the handover exemption. A merge-only run whose only failure is hosted CI still reaches publication, and a changed temp alias keeps a timeout's status.
- **Dependency checks** recognize Python negation and known settings for `autoflake`, `docformatter` and `phmdoctest`. Index overrides, unknown sources and unresolved requirements files still block automatic installation.
- macOS test gates use a short temporary alias so PyTorch shared-memory initialization works with long report paths; unusually long host temporary paths produce a clear diagnostic; when no alias can be made, the gate falls back to its scratch directory with a recorded warning.
- **Review loop**: older ledgers and approved continuations replay correctly, a carried finding no longer stops a continuation as a new regression unless its severity or kind changed, and a finding counts as resolver-made only on causal evidence; a continuation must keep or independently close every open finding of its prior, including one an intermediate ledger left out or reclassified and one its direct prior closed only in a self-review round.
- **Programs from `PATH` only**: `git`, `gh`, `uv`, `pre-commit`, `taskkill` and `powershell.exe` resolve from `PATH` or the system directory alone in every Codex Rig helper. On native Windows the collector, the GitHub reader, the worktree publisher, the gate runner and the untrusted-code guard no longer run a program of that name that merely sits in a checkout, the gate plan binds each tool to an absolute path before a child changes directory, batch-launcher arguments are quoted, and timed contributor commands stop with their whole process tree at the deadline. Targeted pytest runs started with `python -I` still find the shared lookup module.
- **Changelog entry comes first**: the intended change is recorded under `## Unreleased` as `- TODO:` once planned, becomes `- WIP:` when work starts and the final entry after verification; the rule applies from planning and delegation on.
- **No tests of static content**: engineering and QA roles no longer write or request tests that only check a CI YAML, config, manifest, Markdown or source file for lines or keywords; tests cover runtime behaviour.
- **Deprecated APIs flagged**: the engineering role no longer adds a deprecated API silently; when no current alternative exists it flags the use and asks you to approve it before keeping it.

## 0.60.0

- Cross-OS coding and test rules name four ways code that passes on macOS and Linux fails on Windows: a per-OS branch with a different contract, a long script passed as an argument, asserted OS error text and path spelling; a failure on one OS is now fixed for every use of the same construct.
- Release handovers separate release-scope findings from pre-existing findings. Even nits in scope block readiness until fixed or explicitly waived by name in this run. A vulnerability in a shipped dependency is deferred without blocking only if the published baseline is a stable release tag, the release changes no declared requirement or locked package, no requirement moved between extras, and the range changes no `poetry.lock`, `requirements*.txt` or `setup.cfg`. Failed required gates always block, even at the baseline, count as open release-scope findings and cannot be waived or deferred. Release contract v2 checks both rows, requires the open counts to match the result totals rejects passing results with open findings at any severity and rejects a handover that shows fewer open findings than required gate commands that ran and failed. Historical v1 reports remain readable.
- Review-and-fix loops stop on slow shrinkage and on regressions the previous fix introduced, instead of accepting any score decrease.
  - A round converges only when its weighted score is at most half the previous one; a decrease between half and all of it reads `slow`, and a second consecutive slow round stops like a plateau.
  - Every round reports OLD (repeated), INDUCED (introduced by the previous fix) and MISSED (coverage gap) shares of the previous open count against limits of 15%, 20% and 15%, plus the plateau kind. A resolver regression or two consecutive all-new rounds stops patching even while the score falls.
  - A fix on a finding already two fix generations deep is refused: the chain is reverted and escalated, which bounds fix, regress, fix cycles. The reviewer scope (threat model and defect classes) is fixed before the baseline round.
- Code Remediate finishes and offers eligible worktree pushes against the verified target snapshot when the same base branch advances. A newer target can be merged and revalidated separately, without discarding the local gate result or reusing push consent.

## 0.59.2

- PR remediation no longer stalls on a PR branch another worktree holds. It asks before detaching a clean linked worktree when tracking prevents reuse at the exact PR head, and approval frees the branch and resumes native checkout without a separate resume request. With `--worktree` it retries native checkout on a fresh local branch instead; pending merges and staged changes stay in place.
- Explicit PR push requests now reach approval with failed or incomplete local quality checks or an unfinished report once Codex verifies the committed change and destination. The prompt discloses the gaps and Codex keeps the checkout.

## 0.59.1

- PR remediation checks the declared CI interpreter and selected dependencies before requesting builds or wider repairs during a merge. Nested `uv run` hooks now use the prepared environment even when the checkout has its own virtual environment.

## 0.59.0

- Explicit test selection stays within the requested paths. Automatic selection checks provider coverage and honors project collection paths and exclusions in relative and absolute form, including pytest option overrides and checkout paths containing brackets. Project hook tests in dot-directories remain eligible unless excluded. Git filenames survive quoting, ignored build copies stay out of pytest and serial runs respect xdist options and hooks.
- A clean reinstall stops on failed removal. An absent plugin needs confirmation from the installed list. Local cleanup remains available when the Codex CLI is missing.
- Review routing treats unknown change sizes conservatively, recognizes nested dependency manifests and distinguishes data paths from unrelated names. Routing guidance explains how to record each requested adviser.
- Calibration checks version continuity across submitted commits and all reachable fixture changes on rewritten pushes, even when the previous tip is unavailable. It rejects missing role headings even when the heading text appears in prose.
- PR remediation handovers identify the incoming Code Review, distinguish its recommendation and checks from local fixes and final review, and explain what remains when publication stops.
- Remediation captures Python impact at the verified checkout. The executable example no longer adds queries to project telemetry.
- Use `check-draft` to catch missing handoff sections, branches and unassigned actions before promotion and `--rerun-reason` to explain repeated gates. Recovery checks ownership before updating a retained run.
- Gate evidence checks now ship in a separate module so the artifact validator fits the repository’s 256 KiB file limit. Existing commands and validation rules stay the same.

## 0.58.1

- The shared untrusted-code guard's built-in documentation now says that Claude's `/oss:resolve` runs its final lint and QA step without a sandbox; what Codex Rig itself runs, and when it asks, is unchanged.

## 0.58.0

- Code Review validation is faster on large reviews: it searches each review input for credential shapes once per process instead of on every check, with the same verdicts and approval rules (unmeasured).
- Plugin helpers accept `CODEX_RIG_PYCACHE_DIR`, a directory for their compiled bytecode, which the plugin's own test suite sets to run faster (unmeasured). By default, and under `python -I`, they still compile from source; bytecode beside the sources is never read, and project test runs never receive the variable.

## 0.57.0

- `make sync-codex` installs the new `colab-session` plugin together with the other managed plugins, so GPU and TPU work on Google Colab is available in Codex after one sync.

## 0.56.5

- Code Remediate starts a fresh Code Review for `+review` when no earlier review is known. After a known standalone interruption of the same PR, it asks whether to resume, start fresh, or stop, even if the interruption happened before run allocation. The review request persists through selection and finalization. Proceeding with available findings requires a native answer bound to the exact run, PR revision and admission failure, and preliminary source evidence is checked before selection and edits. The Stop hook follows the same joined review through allocation, promotion and completion, including after failed checks or a missing promotion receipt. It recognizes a combined remediation start and linked allocation and keeps tracking through read-only web lookups. When an unfinished newer review blocks finalization, the recovery points to that producer and preserves valid remediation checks.
- Code Remediate offers to push eligible committed worktree snapshots and discloses ordinary failed checks. Post-delivery offers verify the exact checkout, commit and retained check evidence, including shard status and logs. A new push request can recover once after a proven pre-send historical delivery refusal using the unchanged offer bytes, a new native approval and separate one-time runtime approval.

## 0.56.4

- Code Review's local working-tree review now covers every commit of the current branch since its merge base with the default branch, plus uncommitted and untracked changes, and names the compared branch and range in its Commit row. The default branch comes from `upstream`, `origin`, then other remotes (`HEAD`, `init.defaultBranch`, `main`, `master`), then local branches. Nothing ahead or no default branch keeps the uncommitted-only review, saying when no default branch exists; an incomparable default branch or failed Git query stops the review. Earlier receipts stay readable; path, commit and PR reviews are unchanged. Large branches stay within the native Windows command-line limit.

## 0.56.3

- Code Review finalization identifies a resolution proposal repeated in the closing actions and explains how to repair the draft in the retained run while preserving open verification work.

## 0.56.2

- Code Remediate carries an explicit push request through snapshot approval when eligible local checks failed and the requested fixes are still unstaged, including after verified delivery to a different checkout. It asks separately to push the verified snapshot with the failures disclosed. Publication refuses gate evidence for an earlier commit, including a stale pytest shard.

## 0.56.1

- The named-worktree rule says how to find the primary checkout, and to ask instead of creating a tree when Git names none (bare repository, separate git dir, `core.worktree`).
- Test-target selection leaves out linked worktree checkouts, recognised by their Git registration wherever they sit, in discovery, changed paths and provider results, so an ordinary folder named like a worktree root stays selectable. A looping symlink no longer aborts discovery, and a checkout whose path holds a Unicode line separator is still excluded.
- Test-target selection no longer aborts on a symlink loop among changed files on Python 3.10 to 3.12, and still leaves out a linked checkout whose Git `worktrees` folder is a symlink.
- The release skill writes its readiness table after the checks finish at the pinned release commit and rebuilds the affected rows when checks are rerun.
- The release skill splits the migration guide into `Breaking changes` (no earlier warning), `Scheduled changes` (earlier deprecated, now removed or changed: a calm clarification and final reminder) and `New deprecations`, and treats missing deprecation evidence as breaking. A breaking change outside a bug, regression or wrong-behaviour fix is flagged, and it ships only after the user approves it or it is smoothed out through a deprecation. Highlights use a code example only to demo a new capability or illustrate a change, and show a before/after table with its conditions for a significant measured performance gain on an unchanged API.

## 0.56.0

- `release` may start its required gates, on a clean detached snapshot of the pinned head, and scope-only specialist passes while it checks readiness and writes the communication, so long checks no longer wait for the drafts. The verdict still waits for every result (unmeasured).
- Global instructions place worktrees created by name under the primary checkout's `.worktrees/` (the current toplevel for a submodule or separate git dir), and removal lists ignored and untracked files first, even when Git is set to hide untracked ones, keeps wanted ones, never forces over uncommitted work and asks before removing another owner's tree. Test-target selection no longer picks test copies inside `.worktrees` or `.claude/worktrees`, untrusted PR review snapshots included, while project tests elsewhere under `.claude` are still selected.
- Code Remediate reports missing delivery evidence before asking to publish from an explicit worktree. The finalizer confirms when it has written the validation receipt required for the push. When only the PR base advances, an active publication request continues through integration, conflict resolution and verification before seeking approval for the new commit. When incomplete verification alone blocks an ordinary commit, Code Remediate offers a local snapshot and retains the failed checks in the result.
- Gate environment provisioning reads the index settings that `uv` 0.13.13 reports under `index_options`, as well as the earlier `index_locations`. Under that release it had refused every install as `uv effective configuration undetermined`, default-index installs included; any other report shape is still refused.
- Python testing details: new and renamed test names drop articles and similar words (`a`, `an`, `the`, `this`, `that`, `these`, `those`, `which`, `its`) while keeping words that change meaning such as `not`, `only` or `without`. Existing tests are not renamed.
- Python testing details and the QA specialist role place mocks by kind: one fully written when the test is defined goes on a decorator, and one that needs a fixture, a parametrized or test-built value, or covers only part of a test is patched inside the test body. `monkeypatch` stays the tool for environment variables and the working directory. New and changed tests only.

## 0.55.0

- Code Review continues through eligible parent inspection when reviewer recovery is exhausted. Static PR fallback verifies the original detached checkout and retains the complete collector evidence before promotion. The Stop hook resumes the first unfinished step and carries confirmed findings and failed checks into validated delivery, including hosted CI failures. Review status validation now reports stable errors for malformed axes and requires evidence for named readiness or coverage failures even when the review is unassessed.
- Code Remediate detects when a successful `gh pr checkout` retains local-only commits on a same-repository PR branch. It reports the verified branch and file differences, leaves the branch decision to the user, releases its checkout claim, and keeps the matching review available for resumption.
- The Codex challenger and `challenge-resolve` use schema 3 for new loop ledgers.
  - Findings and handoffs include nonblank `found:`, `evidence:` and `why:` entries alongside the invariant. A finding can omit them only when it matches its latest occurrence in an authenticated continuation. Disposition changes require all three entries, and Unicode whitespace and U+FEFF do not count as text. Calibration replays progress and outcomes under schema 3 alongside earlier schemas.
  - Final-result, stopped-chunk and scoped-coordinator validation reuse the same authenticated ledger and origin snapshot. Every prior link must match its own run's declared continuation before it can grant an exemption. Chunk checks require both the caller ledger and the retained copy to match the pinned digest. Incomplete links and changed digests produce specific refusals, and bounded digest reads reject symlinked evidence below the resolved run directory, including caller headers and round logs.
  - Schema 1 and 2 ledgers stay readable. New ledgers and continuations of history with finding entries require schema 3. Appends that would exceed the ledger size limit are refused. The packaged challenge validator loads the bundled helper from source under isolated Python, and Claude plugins ship the same loop helper and contract.
- Review and remediation use gap-ledger schema 2 to record physical absence with structured, driver-independent inventory. A zero or null deduction for hardware absence claims a waiver, which must match the current inventory and the run's captured known limits when available. Promotion flags unverified claims, preserves recorded deductions and no longer adds known limits automatically. A corrupt PR routing receipt leaves the ledger subject unknown, and push-decline wording cannot suppress a validated absence. Foundry and OSS ship byte-identical gap-ledger copies.
- The contributor-code guard and gate environment provisioner use the same dependency rules across independent installs.
  - The guard names unreadable committed manifests, classifies archive requirements as direct references, honors byte-order marks before encoding cookies, and masks URL credentials in diagnostics. Foundry and OSS ship byte-identical guard copies.
  - Gate installs trust only the exact base-declared name with an operator-led version specifier. The provisioner rejects unmodeled requirements and checks effective uv settings before planning an install. Alternate or flat indexes, disabled indexes and unreadable settings block the plan as `user-index-routing`. Host checks include Python site config and the macOS pip data directory. Selected and cached interpreters must be outside the reviewed tree, and installer receipts mask URL credentials. Foundry, OSS and Develop ship byte-identical copies of the shared dependency reader.
- The delivery principles require acknowledging the request before the first tool call and restating non-trivial or ambiguous work with proposed steps or missing information. Before writing code, the plan or handoff records what can be reused from the project, standard library or declared dependencies. Delegated briefs carry the same requirement. New code or dependencies are reserved for needs the existing options cannot meet, implementation requested for its own sake, replacement of a heavy dependency, or a measured performance requirement.

## 0.54.1

- Manage owns plugin setup and agent-harness maintenance in verified source checkouts and uses a bounded curator result review for material instruction and routing changes. Its guidance keeps interrupted work tied to its first unmet acceptance check, reuses valid check evidence, and lets an existing Unreleased entry serve as a delivery draft before recording verified changes (unmeasured).
- The test gate keeps its diagnostic plugin inside the pytest controller and its workers. Nested package tests retain their own plugin options, and independently launched inner gates use their own selection history and artifact scope, recognised wherever their pytest plugin option sits. Local parallel workers keep their own per-worker pytest options on Windows, where environment variable names ignore case.

## 0.54.0

- `code-review` treats a break of the released public API without a transition as blocking and rates it no better than `MAJOR_REVISION` at any repair size, instead of `MINOR_EDITS`. It covers a removed, renamed, moved or incompatibly changed public module, function, class, method, parameter, default or return shape from the latest release (Python names with a `_` segment are private unless a documented subclass hook), and states the SemVer major (minor while 0.x) it implies.
- Protected reviews and remediations retain their exclusive Git claim while restarting after inspected ignored-file changes. Waiting runs resume after the owner finishes or releases the claim, so they cannot invalidate the inspected state between release and reacquisition.
- The global Codex instructions carry the same numeric-table unit rule as the Claude communication rule: every number's unit is clear from its column header or cell, and a percent, ratio or `old + new` cell says what it measures.
- The approval-record contract notes that on Claude Code a CI run action (`gh workflow run`, `gh run rerun`, `gh run cancel`) spends its own `gh-run-once` token from a `gh-run` answer instead of the `gh-write` one, and a `gh api` write spends a `gh-api-once` token from a `gh-api` answer (a flag before `api` that may hide the command word, unless both readings agree, stays under `gh-write`; a typed GraphQL query holding a gh placeholder is blocked like a force update). The mirrored scope table lists every scope row. Codex behavior is unchanged: GitHub writes stay prohibited.
- Code Review tells direct reviewers how to make a first task read that the validator can verify when spawn records are opaque. Resuming an eligible direct review rechecks its original reviewer receipts with the bundled validator before falling back. A run whose frozen task, or its one retry with up to 4,000 bytes of cause text, would exceed about 30,000 bytes, or on Windows whose task path holds `[`, `]`, `*` or `?` (a PowerShell wildcard), `'`, a backtick or a typographic single quote, is sent inline in the spawn message instead of through the pointer, so the reviewer is not handed a task past the size estimate or opened through a path trait this check knows (a size estimate and PowerShell text decoding it does not model fail closed). Such an inline run is accepted only when the host records the plaintext task equal to the frozen task, byte for byte or newline-translated; an opaque record is rejected with `review-direct-inline-delivery-unverified` and recovers through the existing parent or audited paged route. A retry whose longer cause would not fit the pointer is refused with `review-direct-retry-pointer-unsafe` instead of being sent cut off, and re-preparing a run or retry issued with the earlier pointer text keeps its original dispatch.

## 0.53.2

- Code Review validates opaque direct dispatch when the bound reviewer’s first audited read returns the exact frozen task, including when the host reports a symlinked working directory or a Windows shell returns CRLF line endings. The read proves the child’s input. When proof is unavailable, review reuses verified source and checks through an eligible parent or audited paged review. Risk promotion requires a concrete consequence. The Stop hook tracks verified standalone PR promotions across resumption or an answered request for a new review and follows the latest attempt through finalization, including when checks fail. Promotion recovery also works on Windows, where case-folded paths lowercased the staging directory's timestamp markers. One bounded follow-up can recover a second premature exit after the original owner reacquires the PR slot. Genuine pauses and validated completion still end recovery. Docs-only reviews check changed claims against the implementation, public APIs, and examples.
- Code Remediate offers publication after eligible completed worktree delivery and remembers explicit push requests made earlier. For an explicit request on verified committed delivery, ordinary quality failures appear in the native approval without preventing it. A verified push retains the failed result and worktree for follow-up. The offer stays local when a passing gate never ran or its evidence is missing: an unapproved skipped tests gate, or a missing source or import record.

## 0.53.1

- Code Review reports and routes work more clearly:
  - Per-finding fixes stay in the Resolution proposal column, and the review closes with ordered, owned workflow actions such as handing off the review, grouping related findings into one work item, or rerunning a required check. Saved reviews retain their original rendering.
  - Authentication and other security-sensitive paths stay at high risk and the regular reviewers continue. The optional security auditor runs only when explicitly selected, preventing an unnecessary resume prompt on a fresh review.
  - Unavailable PR reviews assign a missing GitHub CLI or private access repair to the user and the subsequent collection retry to Codex.
- Code Remediate starts more reliably:
  - The findings-selection command output now names the native question tool, so workflows can discover the form before falling back to an async text menu for scope or commit choices. Required and Suggestions show their exact finding indexes, keeping a previously answered question bound to its original membership.
  - A native same-repository checkout on the original PR branch without an upstream is accepted when the verified fetch and matching remote-tracking ref establish its source. Local remediation can proceed without changing Git configuration. Verification preserves Git’s exact tracking values and rejects ambiguous merge refs and fetch URLs identifying another path.
- Codex explanations, refusals and status replies lead with the outcome and use short lists or comparison tables when several details matter. For stalled work, replies give a feasible next action and how to verify it, or explain why the goal remains unmet. Completed work with nothing pending is marked accordingly. Longer narrative is available on request. A direct plugin install supplies this guidance when the SessionStart hook is enabled and trusted, including conversations that use no skill.
- The local Git approval question's skip option is now `Decline` instead of `Hold`, so it reads as a final refusal. It still skips the commit, leaves the changes unstaged and records no grant or denial lock.
- The startup hook identifies invalid session events separately from shim-health failures, stops oversized diagnostic output as it is read, and gives a verifiable repair for stale global instructions.
- Codex no longer asks the user a question that an existing repo convention already answers: sibling files, hook configuration or instruction files that settle the choice are followed and named in the report, and a question remains only when following them would drop something the user explicitly asked for.

## 0.53.0

- Code Review runs are easier to continue and to trust:
  - An explicit PR re-review collects current online feedback even at an unchanged commit and delivers the standard results tables. If a review releases its slot after collection and attempts to end there, the Stop hook recognizes the answered recovery menu and requests continuation under the original claim.
  - Remediation with `+review` continues a prepared nested review through reviewer dispatch and validation, then reconciles the result with current PR comments for selection.
  - New ordinary reviews prepare direct-plan version 4. Each spawn message points to its frozen reviewer task and includes the task's SHA-256, so promotion can reject a changed task, a mismatched pointer or an encrypted spawn record that cannot prove what was assigned. Saved plans at versions 1–3 retain their original validation.
  - Routing counts changed lines only from numeric Git rows that match the tracked paths, including quoted names. Missing, duplicate or unreadable counts stay unknown, so damaged collection evidence cannot make a review appear smaller.
- Code Review results record their status on three separate axes:
  - New review candidates require `metadata.status_axes` (version 1), including closed reviews. The writer derives `gates_status` from the executed gates and records the assessment state (`assessed`, `unavailable` or `closed`) and source recommendation separately. Validation checks the axes against the gate receipt. Saved results without the block keep their historical reading rules.
  - A failed review must name every cause from a closed set (`lint`, `format`, `types`, `tests`, `review`, `source-refused`, `independent-review-coverage`, `verification-readiness`, `critical-findings`). A failed result with an empty failed-check list is rejected unless the review was unavailable, and free-form ids such as `specialist-coverage` are rejected. Remediation intake carries the named ids as report obligations.
  - A low confidence score no longer fails a current review by itself; the confidence band label and remaining limits are still required.
  - A failed review with unmet required independence must name the coverage failure, and naming that failure requires coverage evidence.
- Run state and Code Remediate completion:
  - Unfinished Code Review runs leave a `run-state.json` stub with `review_status: incomplete`, the last checkpoint reached (routed, dispatch prepared or reviewers joined) and a cause, and unfinished Code Remediate runs leave a stub with `remediation_status` and their own checkpoints, so both are counted instead of disappearing. `result.json` still means a promoted result, so report lookup, retries and remediation intake are unchanged. `review_run_state.py classify <run-dir>...` reports one terminal or incomplete state per Code Review run directory.
  - Code Remediate records source collection, selection, planning, and implementation as they happen, and promotion removes the incomplete stub once a final result is available.
  - A damaged run-state record no longer prevents Code Review from classifying other runs. A refused diagnostic write leaves successful preparation or routing intact.
  - Code Remediate completes normally when the bounded independent implementation challenge is denied, unavailable, or declined. It records the reason as a limitation and the named gap `implementation-challenge-not-run`. An unrun challenge never blocks completion or opens a question.
  - Code Remediate records confirmed selection, implementation and gate preflight when the helpers reach those checkpoints. Finalization saves canonical item statuses, refuses redirected output or a nonregular events ledger, preserves a promoted result, and restores authored notes if validation fails. Successful promotion clears the incomplete stub.
- PR worktree publication checks the live open PR, exact destination ref and admitted head, and push permission before asking and before consuming approval. A changed or unverified destination keeps delivery local. Only classified network or rate-limit failures allow one preflight retry. The audited GitHub reader distinguishes unsupported fields, policy refusals and local checkout conflicts, and limits public fallback to eligible failures on non-paginated reads.
- Quality gates name why a check did not pass and recover from missing packages:
  - Failed gates record the cause and effective timeout. Pytest receipts identify typed startup, collection and worker failures, retain missing module names and require proof that a test reached its call phase before reporting a pass. Captured output cannot turn a source failure into a missing-package diagnosis, and a missing submodule of the project's own package remains a source failure.
  - A checkout refused before the first gate is recorded once as a top-level refusal with its cause and a `checks_refused` list; the gates it stops get status `refused` (exit code 0, with a reason) instead of `fail`, and no gate command runs. A result over refused gates must name `source-refused` and cannot pass, and final handoffs accept the `refused` verification status.
  - After a checkout refusal is resolved, the same run directory can host the retry and retain the earlier refusal and logs. Skipping a prior check requires a passing or not-applicable receipt, so failed, timed-out, refused and missing-command checks must run again.
  - The source check ignores workflow evidence under `.reports/` and `.temp/`, ignored files in nested virtual environments, and untracked `.DS_Store` or `Thumbs.db`. A `pyvenv.cfg` at the checkout root cannot exempt the source tree, and other untracked or modified source still stops the gates.
  - `gate_env_provision.py` builds a reviewer-owned environment outside the checkout for the selected test lane (runtime dependencies plus the named dependency groups, extras or requirement files) from packages the review base already declares, as default-index wheels, and `run_gates.py --tool-cache` gives pre-commit and uv a writable cache. Packages the change adds, direct or VCS references and index overrides stay with the contributor-code gate, a name the base binds in `[tool.uv.sources]` is gated as `index-routing`, uv settings, tool tables outside a short list of known non-installer tools, root installer configuration files, pip configuration, `Pipfile` sources and packages, user or system uv and pip configuration and manifests that cannot be parsed block the plan, and a failed build records a named cause.
  - Gate environment setup validates requirements and source routing from both revisions, including selected requirements files and lock sources. It refuses unsafe roots and binds cached environments to the selected Python launcher, its underlying executable and version, and the dependency set. Apply rederives the plan from the approved inputs, runs with an allowlisted installer environment and seeds hooks only from the verified base configuration when it is unchanged.
  - Dependency approval checks detect hash-pinned specs, changed or removed source options, and changes to included requirements. Unmodeled manifests, changed lockfiles and `setup.py` carry explicit coverage findings, and lookalike comparisons stay within each package ecosystem.
  - `run_gates.py --shards N` splits an explicit pytest path list into N sequential shards. Each has its own timeout, logs and receipt in the tests check's `shards` array in `gates.json`. A failed or timed-out shard remains visible and the remaining shards still run.
  - Sharding checks pytest's own collected node IDs before any test calls, rejects overlap and active coverage, and rechecks the admitted selection at execution. A configuration or plugin that changes the selection cannot silently duplicate or omit tests.
  - The combined pytest result reports the worst shard status, prefers a code failure when statuses tie, and lists missing modules across all failing shards. Remediation and the gap ledger use each shard's own diagnosis.
- Benchmark claims:
  - Author benchmark and memory claims are checked by their relative effect on this host. `benchmark_claims.py` compares base and head samples measured with one method and records host specification, method, medians, relative change, spread and a verdict (`reproduced`, `not-reproduced`, `hardware-unavailable`, `no-benchmark`, `not-run`), using the same rules as the Claude review: the effect must exceed the larger spread and 2%, and reach half of any stated claim. The host class (operating system, architecture, accelerators) is a fact of the run, never a gap; a claim needing a class this host lacks, such as CUDA or Windows, is reported as not reproducible on this host and names exactly that class. Every claim record names its hardware basis as a short slug (`accelerator-absent`, `os-absent`, `arch-absent`, or `caller-declared` for a claim this host can run), the same field the Claude review records.
  - Benchmark claims check the native CPU architecture under translation such as Rosetta. Non-finite measurements or computed statistics leave the claim `not-run`.
- Structural context:
  - Codex reviews and remediations get the same structural context as Claude: the codemap adapter calls `codemap-py context --expect-head` for a verified checkout and records its status and closed cause (`codemap-not-installed`, `index-missing`, `head-mismatch` and the rest of the producer's set; an unknown cause becomes `query-failed`). A launcher without the command keeps the earlier route, and a missing tool or index never blocks or adds a question.
  - Structural context resolves a relative index-directory override from the caller's working directory, falls back to the run's external index if that override points into the checkout, and reports `context-request-invalid` for a refused request.
  - Local working-tree and path reviews analyze the retained mirror as well as its recorded Git anchor. Review validation checks the checkout receipt and mirror snapshot digest, so structural evidence from a different snapshot cannot support the report.
- Confidence and the gap ledger match the Claude plugins:
  - The score derives only from its listed deductions: no constant stands in for a reviewer or check without its own score, a null, failed or blocked contribution is excluded from every aggregate and named once, and a required control is enforced rather than recorded as a token `(-0.01)` deduction.
  - `shared/gap_ledger.py`, the same schema owner the Claude plugins use, lets Code Review and Code Remediate runs write a validated, cross-harness `gaps.jsonl`, with one canonical id table: a missing package is named by its distribution (`provisioning-failed-opencv-python`, with a module-to-package map), a gate that ran before provisioning was attempted records the workflow gap `provisioning-not-attempted-<gate>`, and a refused or sandbox-blocked gate maps to `pr-code-not-executed`.
  - `gate_env_provision.py apply` keeps `gate-provisioning.json` in the run directory, so a failed attempt differs from a skipped one. Hardware gaps and `.notes/known-limits.json` entries carry the OS and architecture they were seen on, and a limit applies only on a matching host.
  - Code Review and Code Remediate capture the repository's known limits at scoring time. A zero deduction needs current evidence of the same device absence on the matching repository and host. Quantifiers and mixed device statements preserve the scope of each absence, and missing packages, drivers and CPU-only builds cannot stand in for a missing accelerator. Carried deductions and waivers are rechecked, updated when they change and closed when the gap disappears. Non-object ledger rows get line-specific diagnostics without interrupting validation.
- The adversarial loop uses the dual-engine reviewer where the harness ships one, with the Codex quota exception recorded as a limit. Fix briefs identify the violated invariant and sibling paths, and reviewers get evidence from the ordinary consumer before a fix can close. A recurring invariant requires root-cause evidence, and a third occurrence stops that workstream for a redesign decision.
- The approval-question transport validates each bounded UTF-8 JSONL frame independently. An invalid or oversized message cannot consume subsequent valid requests.
- Windows runs of the Codex helpers fail visibly instead of reading as success. A Codemap answer that is not valid UTF-8 is reported as a failed query, and a process-tree cleanup that races with an exiting member retries once before it is reported unproven.

## 0.52.0

- PR review verdicts and reports:
  - PR review verdicts weigh the remaining required work against the PR's own purpose and size. A finding whose fix reverses the PR's central change or rewrites most of its diff now yields Major revision (or Insufficient, but a good initiative) instead of Minor changes, even when its severity is medium.
  - PR reviews surface unresolved maintainer policy decisions with the standard PR Snapshot, an evidence-backed recommendation, and the consequences for callers and the PR. Independent checks continue in the same review.
  - Reviews that advise closing a PR now show **Reject** with its reason and reviewed commit in the results table for every close reason, matching the other review workflows; a duplicate also gets a maintainer action linking the earlier change and explaining the overlap. The results table also states that source findings were not assessed, detailed review was skipped and GitHub was not changed; decisive evidence and counterevidence stay in the review notes. Every free-text close value, evidence sources included, keeps its inline formatting in the notes and final response but cannot add a table, heading, list, quote or HTML, and a value that displays as nothing no longer counts as evidence. A duplicate decision now names the earlier change it duplicates; one recorded by an earlier version stops finalization and lists the fields to add.
  - PR reviews proceed while hosted checks are pending or failed and refresh their status at consolidation, so the final report can include reruns on the reviewed commit.
  - The pre-run scan of PR code now says when a flagged line is unchanged from the base branch: in a file the PR edits, the reason for a hit on a line it kept carries "on a line unchanged from the base branch", so you can tell an existing setting from a new one. The verdict is unchanged, because an edit elsewhere in the file can still change what a kept line does.
- PR remediation:
  - PR remediation reconciles local and online findings before asking for scope. When a bound run stops saying findings await selection without asking, its Stop hook requests one continuation to deliver the scope question; the documented incomplete handoff, or a scope question or menu in the message, still ends the turn. An in-place resumed PR run is restored from a passing original-branch check plus that run's selection render, and its scope answer counts only with the render's inventory digest. After scope selection, runs in Git-directory report storage continue through the supported parent-owned or sequential work plan.
  - PR remediation handoffs now open with the linked PR number, its title shown literally, and the actual push status, including the latest verified disposition when resuming publication. The finalizer alone writes that push status, into a fixed first slot derived from the commit and publication evidence; it replaces its own opening left by an earlier handoff, including one under a since-changed title, and validation requires the slot to hold exactly the derived status. Authored outcome text below the slot is never parsed for a push status, so a status an author writes there is not detected. That text displays as plain paragraphs that cannot add a heading, list, quote, table, code fence or raw HTML, while bold, emphasis, links, autolinks and inline code keep rendering; a tag-like `<` inside inline code keeps its text only when every backtick on that line pairs outside link destinations and titles.
  - PR remediation reuses a clean worktree that already holds the PR branch, refreshing a behind branch by fast-forward before retrying checkout.

## 0.51.0

- Code Review:
  - Completed local reviews remove their workflow-created worktrees while retaining the source evidence for report validation.
  - Code Review identifies missing handoff fields and can finish an assessed review from a complete report saved under another name in the run. Recovery reuses the original findings and reviewer assessments. Python review preparation checks the structural-query record before issuing reviewer tasks.
- Code Remediate pull-request flow:
  - Code Remediate refreshes the PR target before integration and verifies that the delivered revision includes the live base branch. The push helper checks again after approval so it can catch a base update during the prompt.
  - Code Remediate can verify a same-repository PR branch that native checkout left tracking the base. Local fixes can proceed when the named PR-head ref matches the collected commit. Publication still targets the original PR head.
  - Code Remediate carries confirmed scope and commit choices into implementation. Its Stop hook can request continuation if the workflow ends at planning with selected findings still open.
  - PR review and remediation updates, selection prompts and newly issued approval questions begin with `Review PR` or `Remediate PR`, followed by the base repository, number and title.
- Push and worktree handling:
  - An explicit remediation worktree can be removed after its push is verified, with one approval covering both actions. Declining keeps the worktree and shows how to push its exact commit later.
  - A verified PR worktree commit can be offered for push when its only open finding needs hosted CI on the published revision. The remediation report keeps the finding open. After approval, Codex runs the push and verifies the remote branch. Across workflows, a blocked command handoff gives the exact command and offers agent execution once the prerequisite is met.
  - A successful remediation in an existing PR worktree now carries the push approval into its validated handover. Codex asks after showing the new commit and can publish it from that worktree after approval.
- Local commit prompt:
  - Choose **Hold** at the local commit prompt to leave changes unstaged for a later commit. The choice applies only to the current request.
  - The local commit question lists its facts and choices first and ends with the question itself as the last line, so the decision is the last thing read.

## 0.50.0

- Code Review
  - Reviews of fork PRs use ordinary host permissions by default. When evidence shows a command could trigger unsafe behavior, only that command needs confinement. An explicit `--sandbox` covers all executable checks.
  - Assessed reviews record whether the PR code is `safe`, `unsafe` or `unassessed` in `metadata.code_safety`.
  - Different PRs use concurrent linked worktrees. An exclusive claim protects shared-state operations and integrity verification.
  - Fresh PR reports use the invoking checkout’s report root. Review and remediation still discover older matching reports.
  - Reviews credit completed CI jobs that demonstrate tests actually ran on the reviewed commit and configuration. Local checks cover missing tests or a different configuration. A green job that ran zero tests cannot satisfy coverage, and a failed required job remains visible in the readiness assessment.
  - A review skips local tests as CI-covered only when its recorded job URLs are `https` links found in the PR's check rollup, a merge checkout's parents are exactly the base and head, and a PR that touches workflow, dependency, test-config or runner files records a passed-test count. A skip for any other reason is refused with complete readiness unless it is documentation-only or carries an approval, and a local review that claims CI covered its tests is rejected.
- Execution safety and test evidence
  - Review and remediation can resume automatically when a verified fast-forward of a base or default branch explains the entire integrity alert and no worktree has that branch checked out. The workflow preserves pending edits, rechecks work that depended on the old tip, and reruns the interrupted check.
  - Checks that require unavailable confinement stay unrun. Creating a report or fallback run requires no integrity inspection.
  - A scan no longer flags `pip install` words in a Python comment, docstring or string written straight into a message call, so such a PR records risk `none`; every other finding still records `borderline` or higher, with each cause stated as one plain sentence.
  - A metadata-only touch of the same empty uv lock in `.venv` no longer pauses review. The verifier also recognizes verified Git advertisements and report output confined to the detached checkout. Other changes to protected files still require inspection.
  - Protected pytest checks keep JUnit XML with the run evidence, including when nested pytest processes inherit the project’s report settings. This preserves existing XML in the invoking checkout.
- Code Remediate
  - Remediation reuses a verified safe review when the PR, head, base and execution inputs still match. Otherwise it inspects what the command would load, patches suspicious code before running affected tests, and confines only commands with a remaining hazard. An explicit `--sandbox` applies throughout.
  - When a fork PR checkout collides with a local branch, remediation shows both commit IDs, ahead/behind counts and a file diffstat before suggesting a backup and safe local deletion or rename. Matching tips proceed through normal checkout. Ambiguous branch ownership or shallow history leaves the branches intact and identifies which comparison could not be verified.
  - Branch-collision recovery preserves the existing checkout and explains the shared branch namespace. A terminal checkout failure releases its claim and can be reported without another interruption from the Stop hook.
  - Ask to push PR changes in ordinary language before, during or after remediation. Once the commit and original PR destination are verified, Codex shows the standard **Approve** / **Deny** question once, including from an existing worktree when the run started without `--worktree`. Approval applies to that one non-force push and still requires one-time runtime approval. Denial leaves the commit local.
  - After a worktree run that created a commit has delivered the PR and shown its final handover, Code Remediate asks once whether to push to the PR branch, as the final gate and without waiting for a request. An in-place run, or a worktree run with no commit, offers nothing unless asked.
  - An interrupted remediation can finish a verified local delivery after PR closure, recover its checkout claim and reconstruct a publication result when the retained evidence proves the outcome.
  - Code Remediate completes locally verified fixes and names the hardware or hosted checks it could not run. Failed local gates and missing live verification required for closure still keep remediation open.
  - The apply lock now refuses a directory or a dangling link at its path with `lifecycle-apply-lock-invalid` on native Windows too. Before, a directory reported `lifecycle-apply-lock-unavailable` and a dangling link was followed, so the lock was taken by creating the link's target.
- The shared adversarial convergence loop gains an early stop: `adversarial_loop.py --early-stop --actions <loop-actions.json>` exits 0 and reports `eligible` when the latest independent review of the current snapshot of a current-schema ledger has no open or pending security, critical, high or medium finding while a low or nit finding remains, and the loop rule lets the parent stop dispatching reviewers with outcome `converged-no-medium` (never clean). Filter or gate reviews and callers or users requiring a clean result are excluded; the summary reason, exit status and `--require-clean` are unchanged, and `challenge-resolve` states that early stop never applies to it and still requires a clean result.

## 0.49.0

- Sandboxed and retried checks:
  - On macOS, eligible Ruff and single-process pytest checks can run in a sandbox in the existing linked worktree. Each check gets private scratch space. If the sandbox cannot start, the check stops.
  - Sandboxed Ruff and pytest checks on macOS can no longer see whether files outside the worktree exist: paths outside the granted roots, including `~/.ssh` and sibling checkouts, read as absent, and ancestor configs above the worktree are ignored.
  - A check that ran without the macOS sandbox now records why: a standard route names the declined confinement (for example a private-named input, a linked or nested path, or pytest options from the contributor's configuration), and the original command still runs once with the same contributor-code approval. Contributor content can therefore force the unsandboxed route, so a sandbox route is not a guarantee. The `pytest-scratch-<hex>` directory a pytest check leaves under its checks directory is retained as proof evidence and is not size-bounded.
  - Checks whose pytest configuration (`addopts`) uses a config file, root directory or argument file outside the worktree now take the standard route with a named reason instead of failing inside the sandbox, and a standard launcher failure keeps the earlier decline reason in the receipt.
  - Retrying checks preserves earlier reports and publishes the new results only after verification. If the checkout differs from the scanned commit, checks stop. If it changes mid-run, the report keeps the results of commands that already finished.
- Code Review, queueing and Challenge Resolve:
  - Queued PR reviews and remediations resume automatically when the checkout becomes available. You can cancel while waiting.
  - Code Review can start with a Codex configuration that includes plugin-provided MCP servers and can finish after conversation compaction. Challenge Resolve reports which requirement each open finding violates and gives the independent reviewer the test results when runtime verification is requested.
  - The review stop hook keeps your pause before a review run exists: a final message that asks you a plain question, a message you typed after the checkout slot was granted, or a slot helper error now ends the automatic continuation instead of overriding it. Slot receipts are routed by their fields rather than by words in a path or ID, and receipts ending in an escaped newline are accepted. A failed PR checkout reports its own error even when the follow-up artifact write also fails.
- Code Remediate flow:
  - Code Remediate can verify fixes you leave unstaged. For parallel fixes, you can choose separate topic commits or one combined commit. The full suite runs once on the combined changes before they reach the local PR branch.
  - Interrupted worktree remediation can resume after checkout, integration, or partial delivery. If Git finds an unexpected edit or a locked index, the workflow stops and preserves your changes.
  - After verified fixes are committed in a linked worktree, Code Remediate offers to push them to the original PR branch when publication is available. You decide whether to push. If the remote branch has moved, the push stops.
  - Before offering the push, Code Remediate checks that you can write to the PR branch (push permission, or maintainer edits enabled on a fork PR) and skips the question otherwise. Before the one-time push attempt is spent, an authenticated dry run catches a missing sign-in or refused permission, so that failure no longer consumes the attempt. When that dry run is refused (for example an expired sign-in), Code Remediate asks once whether to retry after you fix it, and a run that ends before anything is sent reports skipped instead of failed. Your Approve or Deny answer is saved right away, so a Deny followed by a crash resumes as declined.
  - Code Remediate no longer fast-forwards your local target branch before a merge. Only the PR branch moves, and your local `main` stays where it was.
- Delivery lock, resume and cleanup:
  - A delivery now takes an exclusive per-run apply lock, so a second run stops with `lifecycle-apply-locked` instead of racing the first, and a lock left by a process that is gone is reclaimed.
  - Resuming an interrupted delivery now stops with `lifecycle-state-concurrent-update` when another run changed the state, records a delivery another run already landed as applied, and restores a failed delivery's files only when their index mode and executable bit are unchanged, so your own chmod is never overwritten.
  - Cleanup of a delivered worktree run now takes the same lock and compare-before-save as delivery, so two cleanups cannot overwrite each other's record. A resumed cleanup after a crash inside a worktree removal prunes that one registration when Git reports exactly it as prunable and finishes. A lock held from another host stops with `lifecycle-apply-locked-foreign-host` and prints the holder, so you can tell it from a live run. Every state save now flushes the file and its directory to disk.
  - Resuming a cleanup after a crash inside a worktree removal now finishes it when the leftover directory holds only deleted tracked files and ignored files: it deletes the rest, prunes that one registration and records it removed. Untracked, modified or staged content, a populated submodule, a locked worktree or another prunable worktree stops with `cleanup-partial-worktree-unclean` or `cleanup-unrecorded-worktree-removal` before anything is deleted, and a failed delete keeps the pending mark with `cleanup-partial-worktree-removal-failed`. Two runs on the same source repository are not supported: the second stops before writing when the source moved, or is recorded `failed` when the first run's fast-forward lands mid-delivery, and nothing of it lands.
- Publication:
  - Publication reports a successful push as pushed even when its scratch directory cannot be removed afterwards, repeats the closed-run check right before the one-time marker, and refuses a shallow clone with `publication-source-history-incomplete` instead of an unexplained error. The runtime policy now allows exactly one fresh approval of the same helper after a recorded pre-push refusal, matching the retry the gate offers, and still rejects every other retry, force variant and reusable grant.
  - Publication passes every configured credential helper to Git in order and refuses a call that names none with `publication-credential-helper-missing`; the gate reads them with `git config --get-regexp` and skips publication when it cannot match Git exactly. A push whose outcome cannot be established (a timeout, no per-ref verdict from Git, or a `[remote failure]` result) now reports `unverified` instead of `failed`, and only a clear rejection reports `failed`. Branch names that merely end in the pushed ref no longer look like a moved tip, and the one-time marker and its directory are flushed to disk before anything is sent.

## 0.48.1

- Reviews:
  - PR reviewers request executable checks from the parent. The parent waits for the integrity snapshot before dispatching shell-capable reviewers. Reviews queued behind another owner wait through inspection without asking for duplicate confirmation. Changes confined to a detached review checkout stop that review and let other reviews proceed after its writers finish.
  - Review and remediation can resume after the user inspects an single-checkout ignored-file integrity change, including a detached review that predates checkout slots. The verifier checks the exact observed state again, preserves the failed interval and starts a new one for the gate retry. Long gate logs retain the beginning and end of each stream, including the final test summary when it fits in the retained tail.
  - Standalone Code Review ends with its own findings and checks. Only an explicit Code Remediate `+review` invocation can start or resume Code Review. A pending fork-execution decision keeps its actionable choices open. Findings reproduced by importing a contributor checkout require the same scan and original integrity snapshot as its tests.
  - Repeated standalone Code Reviews offer Resume last or Start fresh before creating another run, including across sessions and after an interruption before PR collection. Path review treats bracketed filenames literally. Resume continues unfinished checks and returns the validated review tables. The stop hook recognizes raw and RTK forms of the documented Git reads in run-creation and promotion batches.
- Checks and tests:
  - A pre-collection socket failure from optional pytest worker infrastructure can recover with a full serial test run inside the sandbox. Sandbox-only reviews report checks that genuinely require workers or other unavailable capabilities without prompting for unsandboxed execution.
  - Targeted PR remediation tests suppress Python bytecode in the test process and its children and store the pytest cache and coverage data with the run evidence. Targeted and full gates preserve cache-based test selection and collect configured coverage file reports in the run directory. Ordinary regression runs can fail and be verified without leaving these caches in the checkout.
- Remediation:
  - Final handoffs list concrete, owned follow-up work. When progress depends on a prerequisite, the report recommends one way forward. Completed items and no-change decisions stay in the results.
  - Code Remediate requires an explicit user request to enter Challenge Resolve. Selecting all findings, resuming, or requesting one follow-up review keeps the single-pass workflow.
  - Parallel PR remediation keeps sibling edits and parent report writes outside each protected test interval. The parent runs the checks one bucket at a time and verifies every draft, including worktrees outside the invoking checkout.
- Codex now routes only a long-form `git status` through `rtk` when `rtk` is on PATH, and runs every other read raw: measured `rtk` output for `ls`, `grep`, `git log` and `git diff` is elided or cut (or, for short outputs, identical so nothing is saved), and the Codex sandbox prints no `rtk recall` hash to get it back. Raw commands run only when `rtk` is absent or fails before its child starts; a child's non-zero exit is never a reason to re-run, since `rtk` passes the exit code through. The `rtk git add … && rtk git commit …` recipe stays the one named exception.

## 0.48.0

- PR remediation runs `gh pr checkout` in the invoking checkout by default. Use `--worktree` to keep the attached PR branch and edits in a linked worktree. Interrupted creation resumes at the recorded location. Resume checks for tracked changes hidden from ordinary Git status. The handoff names the branch and tracking destination, including when a fork pull ref is fetch-only.
- PR reviews inspect the exact head in a detached worktree. After successful validation, Code Review removes its own clean worktree and can finish cleanup after an interruption. Dirty, reused, locked and unfinished worktrees stay available for inspection. A paused review verifies the original file contents and permissions before continuing. If the old checkout has changed or lacks an original fingerprint, the review can use a fresh worktree and preserve the old one.
- A small local Git ref preserves the review evidence through worktree removal and Git garbage collection. Completed assessments remain available for remediation. Successful close recommendations retain their completion evidence and remain ineligible for remediation.
- Reviews and PR remediations sharing a Git common directory take turns before writing reports or changing checkouts. Nested reviews reuse the parent's slot. A paused review can yield its place and reacquire it with its original checkout ownership. Repositories with separate Git metadata can still run concurrently.
- Worktree-bound gates keep coverage data and pytest, Ruff and mypy caches with the gate logs. Integrity failures identify changed ignored paths when available. Checking for hidden tracked edits also works on repositories with large Git indexes. Local inspection of fork source can proceed before the execution checks required for running contributed code.

## 0.47.0

- Code Review now writes its source verdict with the review status scale shared with Claude and OpenCode Rig: `APPROVE`, `MINOR_EDITS`, `MAJOR_REVISION`, `INSUFFICIENT_BUT_PROMISING`, `REJECT`, or null, under `review_validation.source_rating_version` 2. Saved version 1 reviews with the earlier lowercase names (`accept-as-is`, `needs-more-work`, and the rest) still validate, render, and feed Code Remediate with the same gates and labels; a review that mixes a version with the other version's spelling is refused with a named reason.
- Release migration guides now word the scheduled removal of an API deprecated in an earlier release calmly and reassuringly, naming since which version users were warned, the replacement and a short old and new example, with no alarm words; an unwarned breaking change keeps direct wording. Release writing also asks for versions in prose to carry a `v` prefix (`v0.25.0`), so they read apart from plain numbers.

## 0.46.0

- Code Review and Code Remediate no longer scan or ask a risk question for a pull request whose head branch lives in the same repository (not a fork); an escalation there uses the ordinary test-run approval. The Git-metadata integrity checks around every run still apply, and a fork PR or an unreadable origin keeps the full gate, and the collector now reports a missing origin field as a fork. The review and remediation references and the lost-anchor rule follow the exemption, so a same-repository PR no longer needs a scan verdict to request the reusable pytest approval or to resume.
- Update the active Sol parent, review, and specialist assignments to GPT-6.2 Sol. Calibration and roster checks follow the new assignments, and saved GPT-6.1 Sol reviews remain readable.

## 0.45.0

- Contributor-code guard:
  - The contributor-code guard now keeps the real checkout, including `.env`, out of the Linux sandbox and starts a bare program such as `bash` from the allowlisted `PATH` on Windows instead of the system directory first.
  - Code Review and Code Remediate now scan contributor code before running it and put the evidence and an assessed risk level in front of you: before the first command in a review worktree or an attached pull-request branch, a scan lists the files that run on their own, reports dependency provenance (packages the base already declares are trusted by name, new or URL-sourced ones are reported) and rates the contribution `none`, `borderline`, `high` or `likely-malicious`, which is a static heuristic and never a safety claim.
  - A new integrity check fingerprints Git configuration, hooks, every ref outside remote-tracking ones (replace refs included), submodule Git state, index flags that hide edits from status, included configuration files, the approval grant, and the edits, auto-loaded files and bytecode of the reviewed checkout and your own checkout around every run, hashes the bytes of executable files in ignored interpreter environments, walks nested repositories and your other linked worktrees, anchors its baseline to a digest the agent keeps, and stops on any change or failure to check; before, sandboxed code could leave state that a later unsandboxed command would run. Remediation in your own checkout covers its ignored files and index flags but not tracked edits, which the agent makes on purpose; bytes of other ignored files are not hashed (their change time is, which on Windows is the creation time), and a write outside the fingerprinted paths or by a process that outlives a command is not covered.
  - An escalation that would run contributor code outside the sandbox, including the one-time `run_gates.py` gate, a project install and the reusable pytest prefix, now needs your answer to a question showing the scan verdict, and the automatic approval reviewer no longer decides it; the reusable prefix is offered only for code rated `none`.
  - A moved head or a changed dependency manifest triggers a rescan before the next run, and a scan that cannot run, or an integrity anchor lost to a compaction, means no contributor code executes.

## 0.44.1

- Remediation reuses an explicit commit-style choice without a separate standing-approval prompt, while preserving approval for the current plan only.
- Gates and test verification:
  - Source-bound gates decode Git path output using filesystem rules, preserving non-ASCII paths on Windows and other hosts with legacy subprocess encodings while retaining clean-source checks.
  - Test source verification batches tracked-file inspection within each pytest process and retains bounded, literal-path lookups for standalone validators. Targeted test selection reuses file contents within each invocation, reducing repeated Git processes and disk reads while preserving source checks, selections, read-error behavior and freshness between calls.
- Challenge reviews:
  - Challenge reviews validate required routing metadata before starting reviewers, preventing late assembly failures from incomplete review setup.
  - Challenge reviewers receive explicit finding-status guidance and early response validation. One evidence-preserving status correction reuses the original source inspection, avoiding a full rereview while retaining provenance and source-freshness checks. Recovery validates complete coverage and source bindings before starting the correction, and authenticated historical role cards remain usable through final validation.
- Shared helper guidance loads PR promotion and source-proof details only before PR workflows, while preserving local review completion and recovery. The global wait rule loads its detailed canonical contract before waiting, reducing duplicate instructions without changing deadlines or reporting. Shared question guidance remains self-contained in independently installed plugins.
- Audit finalization derives repeated gate, confidence and digest fields through the existing finalizer. Implement and Manage load portable-route details only when selected, and Profile scopes its shared-contract reads to applicable obligations.
- Review and remediation continuation:
  - All skills check for unfinished authorized work at entry, after recoverable failures and nested tasks, and before final delivery, including lightweight and agent-shim workflows. They continue without generic continue/resume prompts, reuse valid evidence, and preserve the requested scope, output format, destination and required checks; genuine permission, decision and retry limits still apply.
  - Review recovery uses the existing permitted parent fallback after exhausted reviewer retries when source and independence requirements allow it, completing fresh inspection and normal report validation before offering a recovery choice. The direct-retry checkpoint loads this recovery explicitly, including broad and high-risk reviews, so an incomplete replacement alone never triggers a new/resume prompt. Completed reviews recommending changes remain usable by remediation; passing tests alone never turn an unfinished review into a completed one.
  - Completed artifact edits no longer disable the unfinished-review and remediation continuation check; failed, declined and pending edits still preserve the pause.
- Child-agent waits default to 60 seconds and coalesce unchanged status messages within the host update cadence, reducing terminal noise. Short remaining budgets respect the host minimum wait and disclose deadline-observation granularity without extending child deadlines.

## 0.44.0

- GitHub reads on Windows respect their timeout even when a descendant retains inherited output handles.
- Remediation accepts the collector's verified commit-ID fetch receipts while preserving historical receipts and rejecting mismatched identities, allowing valid PR work to finish its artifact checks.
- Shim health diagnosis copies only listing metadata and installed-version directories, so unrelated app-server binaries no longer exhaust its bounded metadata budget.
- Current handoffs open with the substantive judgment and end with recommendations and next steps, including actions recorded in diagnosis rows. Version numbers, slash-separated prose and inline commands stay readable; earlier saved handoffs retain their exact rendering.
- `sync_codex.py` and `manage_role_agents.py` find a Windows PATH executable through each `PATHEXT` extension, because `shutil.which` on Python 3.10 and 3.11 does not expand it for an absolute candidate.
- `$code-remediate` PR handoffs start `outcome.summary` with the PR's full URL as a bare link, so the final answer is one click from the PR; local results omit it. `code-review`'s validated `PR Snapshot` table is unchanged and carries no link row.
- Review progress tables always come from the ledger and reconcile carried-over, repeated and new findings; reviews run without a ledger are disclosed in prose rather than tabulated.
- Review-and-fix rounds on a filter or gate (parser, deny-list, permission gate) now keep the coverage table and invariant signatures even outside an explicit loop, run the loop helper from the second round, reject resolver briefs that list inputs or prescribe a refuse-list, and stop patching after two consecutive `whack-a-mole` rounds or a fix-introduced regression until the user decides on a fail-closed redesign; before, such rounds could repeat untracked with no stop. Regression tests added by such a round are named by the scope or behaviour they pin and merged into the owning test file, never by round or finding number.
- Reviews assess material improvement claims against revision-bound tests or measurements, distinguish supplied evidence from independent reproduction, and treat unresolved shared-hardware noise as inconclusive rather than proof of a gain or regression.
- Source gates detect concealed file-kind and executable-bit changes while respecting Git platform settings. Scoped challenge results can be finalized from their original checkout after the review mirror’s reciprocal Git registration is verified.
- Package building and verification:
  - The package manifest `excluded` list is now derived from the builder's excluded constants instead of a hand-written list that named `hooks`, `.mcp.json` and `skills/agent-shims` even though they ship. Excluded files are matched by relative path rather than bare file name, and the temporary `package-manifest.json.tmp` file is excluded and created exclusively.
  - Package inventory, role verification and global-agents reads now open files without blocking on FIFOs and refuse non-regular files. Package inventory stops with an explicit error beyond 128 directory levels instead of failing on recursion depth.
  - `validate_package.py` now also scans test files, and detects PEM private-key headers and GitHub, OpenAI-style and AWS access tokens in shipped payloads, not only the earlier private-path and key markers.
  - Package verification accepts plain `__pycache__/*.pyc` caches written by an interpreter and refuses anything else inside them, and packaged entrypoints compile from source instead of trusting adjacent cached bytecode.
  - Verification of the Bridge plugin payload that `sync_codex.py` inspects before running its static diagnosis refuses any `__pycache__` directory or `.pyc` file with the Bridge verification error, through a new `reject_bytecode` option of the shared package inventory; codex-rig's own package verification still tolerates plain bytecode caches.
- Setup installers are stricter:
  - `install_global_agents.py` now refuses linked or non-directory Codex home and backup directories, reads existing `AGENTS.md` files only as bounded regular files (4 MiB), and rechecks the target before backing it up. Backups are written with a private mode as a fsynced, uniquely named file whose content is verified instead of being copied with `shutil.copy2`.
  - `install_github_read_rules.py` now separates top-level config statements with a quote- and bracket-aware scanner, so multiline strings, arrays and inline tables are no longer split incorrectly. The setup run with `--plugin-root` also prints the effective `default_permissions`, `.git` write access, `network_proxy` and network policy it resolved from `config.toml`.
- `sync` and role-agent checks:
  - On native Windows, `sync` and the role-agent health checks no longer resolve `codex` from the current working directory; only absolute `PATH` entries outside the working directory are used. The role-link verifier now rejects a `codex` binary that changed during verification, and runs its probes with stdin closed.
  - Marketplace sync now verifies the bridge runtime before running its doctor: it resolves the marketplace commit and compares every file under `plugins/bridge_cc-codex/bin` with the committed Git blob hashes, failing on missing, extra or modified files. The doctor then runs under the current interpreter with `-B`.
  - The `manage_role_agents.py` doctor copies Codex metadata into its sandbox through an iterative, bounded walk limited to 20,000 entries and 64 MiB, refusing non-regular files and metadata roots that are not ordinary.
- Test-target selection now validates the `--base` revision (rejecting option-like values and unresolved revisions), passes it after `--end-of-options`, and rejects test paths that escape the repository root. Selected targets follow `--` in the pytest arguments so they cannot be read as options.
- Artifact validation now checks gate evidence: evidence paths must stay inside the output directory without links, SHA-256 digests must match, and local-review-mirror receipts and snapshots must agree on worktree and revision. A `pass` result needs at least one executed passing gate, the `tests` gate must carry a matching Python-imports proof when present, and a code-remediate integration check rejects a mismatched source worktree. Git calls made during validation disable pagers, `fsmonitor` and text conversion.
- Calibration runs are more defensive:
  - Role and route identifiers must be single portable path components, fixture files and the report directory cannot escape their roots, behavioral thresholds must be explicit finite numbers instead of permissive defaults, and live-observation records are validated for identity, hashes and usage before use. Source-layout runs are documented as executing the checkout's helpers with the current user's privileges, so use them only on trusted checkouts.
  - Live calibration model runs now cap each captured output stream at 4 MiB (exit 125 when exceeded), run gate commands with an empty stdin and a minimal temporary home, and refuse to start when `CODEX_API_KEY` is set as well as `OPENAI_API_KEY`. Classification cases run in an empty temporary workspace rather than the consuming project root, and offline self-tests use a stub `codex` so they cannot reach a real login.
- The `profile` skill rejects JSON rows over 8 MiB, records the capture source as a file name instead of an absolute path, and writes `schema_version: 2` result templates. All skill result templates now accept `timeout` as a status next to `pass` and `fail`.
- `implement` now runs the completion commit only after project gates, shared confidence policy and result-candidate validation pass, and otherwise records `commit skipped`. It records a failed branch lookup instead of writing an empty `branch.txt`, and requires write approval for parallel preflight only when parent writes are planned. `sync` and `README.md` now give a quoted install command plus a PowerShell form for `install_github_read_rules.py`, and note that the pinned `codex-rig-v0.4.0` example predates that helper.
- Review and session hooks now fail safe: `review_stop.py` opens its transcript without blocking on a FIFO and documents that pause detection reads model-controlled text, and `session_start.py` reports only the error type when the shim health check fails.
- Role and skill guidance changed: the Code Review role may use only scoped read-only tools or generated page reads, specialist handovers scoring 0.85 to below 0.90 are accepted only as incomplete or cautious with recorded recovery actions, the `oss-shepherd` role hands implementation review to `sw-engineer`, and `assess` and `audit` descriptions now state which neighbouring skills own work they skip.
- The `bin/python` fallback launcher now ignores empty and relative `PATH` entries when it looks for a Python 3.10 or newer interpreter, so a `python` placed in the current directory or another relative location is no longer run by accident.
- Skill descriptions that overlapped now name their owning siblings, audit applies the non-Git fallback, the coordinator ledger exemption and the clean and stopped gates are explicit in the instructions, launcher recipes use the packaged Python with Windows guidance, manage declares ripgrep, and both workflow dispatch callers reject escaped context paths before reading them. Codemap route selection for implement, investigate and optimize now lives in one shared section that each skill binds.
- Shared helpers read and write more safely: runtime, resolution and event ledger reads are bounded with coded errors, the remediation remote operand is terminated with `--`, release Git reads are hardened and the release receipt is bound to the repository the gates ran in (the gate runner records the absolute worktree), source readers reject active clean, process and smudge filters, the role-context reader validates path components, and trusted repository identity reaches the chunk checks.
- Implementation passes need passing tests or a bound user-approved skip, retained evidence is rechecked, nested hidden payloads are covered by package verification, runtime settings are allowlisted, the role approval preview shows shim content and hash, and generated agent files are opened without blocking on special files.
- The remediation result template accepts `pass`, `fail` and `timeout`, the implement diagram shows the conditional commit, disposition, revalidation and validated promotion, and the README and the delivery principles' Delegate wording match the current skills.
- Code Review, Code Remediate and Challenge Resolve no longer run the full test suite when every changed path is user documentation (README, `docs/`, `.md`/`.rst`/`.txt` prose; skills, agents, rules and prompts do not count). The tests gate records the skip with the reason `documentation-only change`, Code Remediate accepts it without a user skip approval, and the skip appears once as a zero-weight confidence gap rather than a finding or a reason for another run. Any code, test, config or instruction change keeps the full gate.

## 0.43.7

- Review and remediation recovery:
  - Track review and remediation runs through creation and promotion batched with bounded read-only report/Git checks, so unfinished reconciliation reaches its scope question instead of ending as a next-step summary.
  - Keep unfinished review recovery active after question-tool discovery or a verified native Continue answer. Preserve pending questions, other answers, unknown receipts and the one-continuation limit; remind recovery to run configured checks and attempt finalization.
- Bound the work every shared helper does on untrusted input. Local Git processes now stop after 60 seconds, GitHub CLI output is capped while it streams, oversized reports, ledgers and sources are rejected before being read in full, and the retained-event buffer of the review route is limited by count and bytes. Runaway or hostile input now fails with a named error instead of hanging or exhausting memory.
- Code Review and Challenge Resolve no longer hang on large or awkward diffs. Scoped diff collection works from a subdirectory of the repository, command-line limits account for worst-case quoting, oversized scopes are split into at most 10,000 disjoint files per chunk, and chunk diffs are merged with the same index digest as a single capture. Option-shaped revisions and remote or repository coordinates are rejected before any Git command runs.
- Code Review reviewer routing is stricter and faster to fail. Blocked writes to a reviewer pipe, slow shutdown and unread MCP discovery now stop at the shared deadline. Configured MCP servers are listed offline through the Codex CLI instead of starting an extra app-server, and the reviewer host starts only after its denials are proven. A resumed run whose manifest is schema 2 must rerun the review.
- Code Review and Code Remediate numbered phases are now unnumbered headings, and the remediation result template no longer requires a target scope: it is derived from the admitted target and selected findings when omitted. Communication-contract presentation versions for the remediation and release handoffs were advanced, so new handoffs render with the current layout.
- Adversarial loop triage is now a stepwise contract. Every raw reviewer finding gets one mapped triage record, a reviewer lacking source for a prior signature records it as unassessed instead of closing it, and an invalid response stops only the affected run with its findings visible. The ledger helper rejects staged records outside the run directory, refuses symlinked records, takes an exclusive lock during append, and limits auxiliary cycles to three since the last evidence-backed progress. `--require-clean` now also requires a current schema, and chunk coordinators no longer run the whole-ledger clean gate.
- Parallel worktree lifecycle reads are safer. Retained child and integration worktrees must be registered to the trusted source repository before the parent reads them, lifecycle Git reads disable hooks, diff transforms and filesystem monitors, and temporary review worktrees are created under a fresh private parent that is kept, with removal instructions, on failure.
- Quality gates are more accurate. Gate processes no longer receive parent credentials, ignored source paths are inventoried separately, flagged index entries are rejected only when their working bytes differ, and the calibration behavioral-fixture version check is applied through one shared policy that records a clear skip when calibration code is unchanged.
- Credential redaction covers more token shapes (Google API keys, npm tokens, JWT-like tokens) and no longer matches inside longer alphanumeric words. The same scanner is now shared by the parallel telemetry and review route.
- Release readiness checks parse changelog headings and contributor credit lines in linear time and read Unicode separators correctly, so crafted release notes can no longer stall the validator. Telemetry retention rejects unrepresentable dates with a named error.
- Codemap queries reject malformed completeness metadata and option-shaped targets instead of coercing them, so a bad index answer is treated as a failed query rather than a clean empty result.
- Parallelism and handoff guidance changed. When parallel execution is unavailable, Code Remediate continues parent-owned or sequential work instead of stopping for a fallback question. Handoff patches are written with Git directly into the handover directory and verified against the inventory, starting reasoning effort follows one canonical mapping, and the notebook style guide headings were normalized.

## 0.43.6

- Start every Code Review with “Is this desired behavior for this package?” Ground the answer in the pre-change package purpose and contracts, validate PR claims and actual effects against it, and retain unresolved intent explicitly instead of treating passing tests as proof of desirability.
- Remove the routine reuse-or-fresh prompt from Code Review. New review requests inspect current source; explicit resume continues incomplete work or validates and returns a completed review with its full summary table and findings. Preserve recorded revision limits, completion checks and genuine permission or missing-input decisions instead of repeating a waiting-status message.
- Show confidence gaps and standalone limitations in new Codex reports as `Status | Deduction | Gap or limitation | Closure evidence`, keeping the score and band above the table. Preserve deductions, explanations and closure evidence, combine exact duplicate limit/gap entries, and omit an empty table. Historical reports retain their original formatting; this presentation change applies only to Codex Rig.

## 0.43.5

- Recover missed review ordering automatically with honest limitations and normal completion validation instead of an ineffective Continue/Skip prompt. Require the applicable blind blueprint before close-screening diff inspection, and preserve genuine check, coverage and permission blockers.
- Keep verification results and compact log links together in one table instead of moving evidence into a separate list; preserve other table layouts, historical versions 1–12 and exact caller output.

## 0.43.4

- Include PR numbers or bounded branch identities in initial review and remediation run names while retaining atomic random uniqueness, and keep the stop hook tracking these runs through promotion and completion. Reject promotion when the initial PR number disagrees with collected identity.
- Let verified isolated reviews continue when another task moves the invoking checkout, retaining truthful before/after HEAD observations. Resolve and fetch immutable remote commits without shared `FETCH_HEAD` writes so interleaved collections cannot read each other’s fetched revision.
- Require the standard review handoff tables at every delivery route, including zero-finding and incomplete reviews after interrupted checks or missed ordering, so preliminary evidence is not reduced to a prose-only recap.

## 0.43.3

- The parallel execution diagram now renders as an image on the documentation site; it was hidden inside a collapsed block that the site build does not parse.

## 0.43.2

- Add animated execution diagrams for `code-review`, `code-remediate` and `implement` to the README, each showing the skill's routes, gates and owner or reviewer fan-out; each `SKILL.md` carries a comment that names its diagram so an editor updates both together. The parallel execution diagram uses the same short-card layout with bold key names and italic conditions.

## 0.43.1

- Render next steps and verification as compact tables across current workflow handoffs, retaining complete actions, evidence links, historical rendering and exact caller output.
- Allocate unique workflow run directories even when clocks repeat, and coordinate concurrent PR promotions without replacing existing runs; readable workflow and PR scopes remain in their paths.

## 0.43.0

- Code Review completion and judgment:
  - Preserve a defensible source review judgment when an unverified concern remains solely because a required runtime check is unavailable. Keep verification blocked, retain the concern and follow-up, and reserve no source judgment for genuinely undecidable source assessment.
  - Recognize successful review completion with optional context arguments, preventing a false unfinished-review diagnostic after the completion check has already passed.
- PR remediation:
  - Integrate the fetched target before PR remediation even when the merge is conflict-free; skip only when the target is already included. Pre-edit checks verify actual target inclusion and merge completion before finding fixes begin.
  - Replace the generic remediation outcome label with a one-line account of the PR or local scope, initial concern, and verified final state. Partial results lead with completed implementation and checks before naming unfinished verification, keeping failed, timed-out, not-run and no-code-change states explicit.
- Codex marketplace sync:
  - Sync Codex through a filtered sparse Git marketplace clone containing the catalog and all three managed plugins, avoiding the full repository blob download that repeatedly exceeded Codex’s 30-second clone limit. Existing full or incomplete sparse registrations migrate automatically before plugin removal; subsequent refreshes retain bounded retries.
  - Retry a failed marketplace refresh up to three times, pausing 5 s then 15 s, so one timed-out clone no longer aborts the whole Codex sync. After the last failure the sync stops before any plugin is removed or added, and the error names the attempt count and Codex's fixed 30 s clone limit; the install guide now documents that limit and the rerun remedy.
- Ship the four delivery design principles in the always-loaded global template: simplest design that meets the contract, proven root cause before any behaviour change, automatic recovery that reuses still-valid evidence, and no routine incomplete handover treated as success. Every Codex session now starts with them, not only the sessions that invoke a workflow.

## 0.42.2

- Review recommendations:
  - Align review recommendations with demonstrated impact and remaining repair scope: localized correctness and test fixes can be Minor changes, while Major revision requires finding-linked material impact or substantial repair. Reconcile the final summary and rating after findings are resolved or rejected.
  - Weigh production impact above file type: documentation and test gaps normally remain Minor without evidence supporting a stronger judgment. These factors inform one combined judgment: high-impact findings can control the verdict and are never diluted by minor items. Use the strongest confirmed consequence as the baseline, account for proven joint effects, and keep severity, source disposition and verification separate. Missing tests no longer receive an automatic High rating; numeric topic discounts require independent calibration before they can determine verdicts.
- Preserve complete ignored and untracked inventories during remediation checkout so large workspaces do not require user cleanup, while retaining overwrite detection and other command-output limits.
- Bind nested uv gate commands to the explicitly selected project environment, preventing hooks from silently choosing an incompatible worktree interpreter; require an environment whose synchronization is authorized.
- Allow progressing quality gates up to two hours by default while preserving explicit timeout overrides. Recover interrupted checks and missed review ordering in the retained run with Continue or Skip rather than proposing a fresh review; skipped evidence remains incomplete. Select an eligible native Codex question control before considering async or chat fallback.

## 0.42.1

- Accept the collector's exact canonical Git diff receipt during PR remediation while retaining both historical formats and rejecting altered revisions, transforms or path selection.
- Prepare complete declared test environments without redundant bootstrap consent, including disposable standalone-review environments for unchanged declarations. Preserve required runtime capabilities across retries, distinguish restricted DNS failures from host outages, and keep downloads separate from sandboxed build/test execution.
- Review preparation:
  - Keep small reviews moving by selecting the existing parent-inspection route before optional specialist preparation, preserving generated native task identities, and distinguishing missing expected children from duplicate sessions. Execute permitted fallback through the normal review gates.
  - Keep authorized review preparation moving after incorrect helper invocations, and route genuine recovery decisions through native-form discovery with all three choices (New review, Resume last one, Stop), without a trailing status message dismissing an async question.
- Extend the shipped coding standard's testing guidance so agents write tests that are collected, readable and honest: a docstring on every test module and test, outcome-stating names, and no control flow in test bodies, with Ruff enforcing the docstring and in-body skip rules. Guard against silently uncollected tests, require every patch to name its replacement shape while real-interaction tests stay unmocked, keep shared helpers inside one test tree, and parse Markdown line by line in tests. Test trees past 15 test files group into topic subfolders of four or more files, with shared helpers and the root `conftest.py` staying at the tree root.
- Point the README's focused denial-protocol and installed-package gate commands and the release-evidence helper's documentation at the reorganized test locations, so the documented commands run against the current test tree.

## 0.42.0

- Portable Git and Windows evidence:
  - Keep committed and PR review patches independent of Git display settings across collection and source verification, while accepting exact canonical receipts and retaining historical command forms. Record the same portable worktree coordinate passed to Git on Windows.
  - Preserve portable patch and checkout-path evidence on Windows, including native detached-review diff-command receipts, while keeping exact worktree and revision checks. Exercise Stop transcript handling under both supported shell families and isolate scoped supporting-source fixtures from machine Git line-ending settings.
- Preserve delimiter-bearing filenames in missing-source reports and native retry admission; recognize literal single-quoted PowerShell helper calls and consistent parent-turn context repetitions after compaction.
- Correct fresh paged-review selection, current local-reviewer plan schema guidance, and setup descriptions of the complete retired allow set.
- Make bounded, depth-first delivery the default: validate task size, decompose unbounded work, finish verified pieces before dependent work, and delegate ready independent pieces. Follow plan → challenge → approve within existing authority → delegate → consolidate; focus detailed context on the active piece and retain independent review, source-bound evidence and required acceptance gates. Routine authorized work gains no user approval prompt.
- Remediation:
  - Clarify that explicit remediation snapshots may retain failed verification, while required checks still run and report their evidence; ownership, destination, security and runtime restrictions remain binding.
  - Expose complete canonical finding sources during review intake so remediation can preserve titles, evidence and closure details without error-prone manual copying. Keep historical partial records and context obligations available, and report any sources that cannot be generated safely.
  - Make remediation's intake, selection, implementation, verification and delivery path explicit, with phase-specific guidance and consistent nested-return and status-table instructions. Preserve read-only review artifacts and existing verifier assignments; request a separate decision for additional post-fix review and for standalone environment preparation when authority is missing.
  - Derive remediation completeness counts from final outcomes and validate parallel ownership using the producer's portable path representation while preserving frozen plan bindings. Render a truthful no-findings handoff, allow an empty selection without a fabricated workplan, and derive missing intake bookkeeping from the verified inventory, preventing valid empty runs, stale totals, or portable path ordering and separator differences from blocking completion.
  - Explain how to recover a missing remediation resolution summary using the recorded request, outcomes and closure judgment, so a finalization error leads to a concrete repair.
- Preserve failed gate reports when bounded stderr truncates a UTF-8 character or contains invalid external bytes; diagnostic decoding no longer aborts generation or validation. Source-guard failures retain existing timeout and missing-command dispositions and their original exit codes.
- Review patch capture:
  - Preserve binary payloads in frozen commit-review patches and decode Git-quoted inventory paths, including control characters, before matching source coverage. Reviewers report control-character paths as JSON-quoted strings; changed gitlinks fail closed because their nested source is not captured.
  - Preserve staged new files and later edits when creating a detached local review copy, so reviews can inspect the complete captured diff without changing the original index.
- Challenge reviews:
  - Support a first-run scoped challenger profile for pinned-base UTF-8 text with source-bound component reviews and independent interaction-inventory audits. Binary or symlink source, oversized chunks, hidden index flags, base-only deletions, continuations and scoped stopped summaries remain unsupported by that profile.
  - Reject clean challenge results whose reviewer reported a non-clean rating, require the reviewer’s own verdict for every prior finding and concrete coverage of captured source files, and recheck direct-review untracked coverage against the verified worktree so altered artifacts cannot hide a new file.
  - Preserve independently returned invariant evidence across label capitalization and accept complete current reviewer assessments, so valid challenge findings remain actionable without weakening incomplete-review rejection.
- Review loops:
  - The loop cost log moves to schema 2 and adds `tokens_total` for routes that report one token total without an input/output split; `challenge-resolve` keeps writing schema 1, which stays accepted.
  - Record the failing-before/passing-after check as a literal command line in the pre-baseline attestation and as a `probe:` entry on `fix` actions, so the parent can rerun it after later edits; the helper never executes it and reviewers do not receive it as a resolver account.
- Review dispatch and routing:
  - Preserve commit comparison semantics, review input and proportional-routing guidance, conditional calibration, and copyable recovery actions across the split review instructions; distinguish direct and paged reviewer protocols in shared orchestration.
  - Report the complete mechanical routing requirements on preparation failure so tier, signals, roles and briefs can be reconciled in one bounded repair, and keep pre-dispatch setup failures distinct from actual specialist attempts.
  - Simplify new reviews to one direct task per specialist and a parent-owned completion gate, removing size-driven pages and serial waves while retaining source identity, findings, coverage and result validation. Use a compact page-call template for full-scope native challenges while preserving every ordered page check; accept additional inspected evidence only with complete required coverage, without changing authenticated reports or broadening frozen scope. Retain historical readers and allow parent checks to close verification gaps without erasing original assessments. Parent-only review remains limited to fully inspected low-risk cases without required independence, retaining actual test results and coverage.
- End unfinished responses and new validated handoffs with the responsible owner and concrete action needed to resume work, so genuine blockers are actionable and already-authorized work stays with the agent. Preserve historical handoff rendering and exact caller output.
- Bind unavailable-review recovery wording and artifact labels to the verified failure evidence, preventing an unreviewed PR from appearing approved while keeping supported report paths usable.
- Score the correctness of the delivered result and how it was produced and checked separately from completion status, so pending work does not by itself lower confidence or pass a required gate. Unavailable PR reviews now score the failure report while separately stating that PR correctness was not assessed.
- Credential-shaped input in native reviews:
  - Reject the same bearer and token shapes in isolated reviewer inputs and outputs as in native reviews, reducing the chance of sending or retaining credential-shaped material.
  - Allow explicitly approved inert fixture occurrences in native review inputs, bound to their exact context and span. Scan direct tasks, briefs, role cards, diffs and selected UTF-8 source before dispatch and validation; provide parent-only discovery and verified binding proposals without revealing unselected matches, check every batch fragment before freezing plans, and link approval guidance from review preparation. Unapproved credential-shaped matches remain refused and output and other secret checks stay strict. Explain how to restart when an admitted fixture blocks strict retry telemetry.
- Require realistic controlled cases and negative controls before bounded live workflow validation, while retaining actual incident diagnosis and representative real-case acceptance. Synthetic receipts cannot certify live or independent behavior. Keep work focused on the user's goal and surface separate concerns before expanding scope.
- Make skills and role cards model agnostic so subagents can inherit the session model or use an explicit dispatch choice. Bind that choice to the frozen plan and verify observed execution while retaining role, permission and provenance checks.
- Review resume and recovery:
  - Resume incomplete and older reviews through the current producer, retaining usable authenticated evidence and reviewer identity while rerunning missing or unverifiable work. `+review` authorizes needed recovery and continues into remediation; nested reviews can use a focused drafting subagent before parent validation, and independently diagnosed new validation errors remain actionable without repeating consent. Genuine unresolved review decisions offer New review, Resume last one or Stop without resetting permission or retry limits. Existing-only choices remain explicit, and final summaries distinguish completed reviews needing revision from unfinished work.
  - Select the newest damaged review as the recovery anchor and retain its path in admission diagnostics. Malformed review data no longer crashes discovery or blocks lookup for an unrelated PR, and invalid PR URLs cannot revive older findings. Preserve original references when consuming validated direct and batched source mappings, exclude closed concerns from remediation obligations, and validate older online findings against current source during bare PR remediation without an unnecessary review-choice prompt.
- Extend the advisory one-shot Stop diagnostic to remediation and recognized reasoning-effort updates, including nested reviews. Read a bounded recent transcript suffix for long sessions so earlier conversation history does not disable the diagnostic; incomplete or changing transcripts still fail open. The hook preserves user decisions, denials and unknown lifecycle stops, requires host trust, and does not guarantee continuation.
- Retain completed reviewer assessments and authenticated provenance across inherited parent history and bounded retries without treating ancestor events as parent execution; recover genuinely missing inspection without discarding other roles. Accept ordinary Markdown padding and Git separators after spaced patch paths while preserving literal filenames, exact path matching and original reports; show expected canonical reviewer labels when attribution needs repair, reject unauthenticated retries or incomplete required coverage, strictly scan retry failure evidence before retention, and retain actual failed checks.
- Prepare the declared test environment for the selected lane before retrying missing dependencies; joined remediation owns this preparation even before finding selection. Eligible read-only reviews may run the full source-bound gate in a sandboxed overlay without changing the project environment. Verify subprocess source paths; conditionally repair `PYTHONPATH` only for a proved `src` layout and import failure, preserving installed-package tests and existing entries. Preserve prior failures and source guards, continue feasible work, terminate timed-out process groups, and supervise inherited output pipes with bounded capture; a blocked handoff follows exhausted permitted recovery, while actual failed checks can reach completed handoff.
- Accept host-provided reviewer tool inventories subject to unauthorized-call checks, distinguish CI-only backends from new PR dependencies, and retain failed borrowed-environment evidence while continuing feasible review closure.
- Strengthen the shipped coding standard: establish the root cause with evidence and a falsification check before changing behavior, investigate if it is unproven, and verify the original failure and affected sibling paths. Document practical plugin principles in the repository.
- Omit redundant commit-subject scopes while retaining useful affected-area scopes and existing body and attribution requirements.

## 0.41.0

- Route documentation and external-evidence specialists to GPT-6.1 Terra, support bounded Terra fix/test drafts under Sol verification, and admit Terra in local review and evaluation planning. Sol retains integration and final acceptance; local paired quality/cost evidence remains pending.
- Remediation recovers moved PR branches with a guarded fast-forward-only pull before the fresh GitHub state check, escalating failed pulls instead of asking the user to resume merely because HEAD moved. Fresh PR verification remains required before fixes.

## 0.40.0

- Audit adds `axis=consolidate` to discover overlapping instruction intent and propose keep, local sharpening or scope-preserving merges without editing sources. It accounts for skipped and blocked sections, preserves independent loading boundaries, and keeps consolidation advice separate from measured optimization acceptance.
- Consolidation proposals bind source and citation bytes to independent reviews. Structural validation checks ranges, coverage and obligation records; stale or missing reviews and unsupported structural edits remain unvalidated rather than ready to apply.

## 0.39.0

- Isolated PR review continues when the invoking worktree's informational context exceeds the command-output limit, recording that context as unavailable. Exact review-source verification and attached remediation preservation checks remain required.
- Remediation accepts verified native fork checkouts tracking the base repository’s exact pull ref, so local fixes no longer require fork push configuration or repeated checkout. Source, revision and legacy-recovery checks remain enforced.
- Stale saved and online review evidence share use, update or new-review choices. Joined `+review` authorizes the needed intake review and resumes remediation without a repeated permission question; existing-only report requests retain their choice.
- Review loops:
  - Add a pre-baseline attestation: before the first review of a diff the parent or its resolver wrote, the author lists each changed behavior's invariant, sibling routes, consumer and failing-before/passing-after check, and fixes the gaps within scope. Fewer avoidable defects reach a paid independent review. The reviewer never sees the attestation, it never counts toward scoring or clean acceptance, and it is skipped for review-only requests, unauthored code and continuations of a prior ledger.
  - `shared/adversarial_loop.py --append-metrics` records each round's cost (route, brief bytes, duration, tokens, attested gaps; unknown values stay `null`) in an advisory `loop-metrics.jsonl` beside the ledger, validated against completed rounds and listed among the append-only ledger owners. It never affects scores, recurrence or clean acceptance.
  - The loop rule names where a first-reported finding's origin class is stored (an `origin:` evidence entry), so missed versus fix-introduced defects can be counted from the ledger.
  - Report why a stalled round stalled: `shared/adversarial_loop.py --plateau-kind` prints `stuck` (the fix did not land), `whack-a-mole` (the fix exposed new siblings) or `mixed` on stderr, and the loop rule recommends the matching next step. It is informational only and never changes the stop decision, exit status or JSON summary.
  - The cost log's `route` follows a shared vocabulary (`parent`, `agent:…`, `bridge:…`, `codex:…`, `other:…`) so routes can be joined to outcomes, and `--append` warns, never refuses, when a finding first reported after round 1 has no `origin:` evidence entry. `challenge-resolve` stages the cost record with the route vocabulary.
  - Review loops can pilot a leaner reviewer brief: `shared/adversarial_loop.py --brief-arm` assigns `lean` or `full` per run directory, only for loops that are not filter or gate reviews and have no open security or critical finding. The cost log records the wording sent (`brief`), so about 10 runs can be compared by first-reported weight, rounds and brief size. A high or higher severity finding first found after a lean baseline pauses the lean arm. `challenge-resolve` keeps its fixed frozen-context shape and always records `full`.
  - The review-loop cost log and pilot flags are hardened: a rejected cost record now only warns (`warning: metrics-rejected:…`) and no longer hides the committed round's summary or progress table; records bind only to a valid current ledger, take fractional `duration_s`, keep one stripped route per line even after a partial write, and a `brief-arm-pause` file carries the lean-arm pause. `--brief-arm` refuses to combine with another action, `--plateau-kind` speaks only at a plateau or non-converging stop, the `origin:` warning also fires for an unknown class, and the attestation goes to a randomly named temp file outside the workspace so a reviewer cannot derive its path, and `attested_gaps` is `null` whenever no attestation was written.

## 0.38.0

- Review loops:
  - Identify findings by violated invariant across all prior rounds, including renamed or reopened findings. A repeated invariant requires root-cause evidence and stops at the third occurrence, even when a new bypass uses a different route. Multiple actions sharing an invariant count once per round, and progress tables use the same identity to distinguish old findings.
  - `loop-actions.json` schema 3 requires invariant evidence on every action, and action invariants must match their ledger findings after whitespace and case normalization. This prevents untracked or inconsistent recurrence. A non-integer or unhashable `schema_version` in an actions file now reports `actions-schema-version-invalid` instead of raising. `challenge-resolve` results require `action_contract_version: 3`; schema-1 and schema-2 archives retain their original recurrence rules.
  - Initialize their ledger before the first round on every runtime, preserving complete review history. Claude review loops use the newest installed checker while skipping orphaned versions, applying the shared recurrence rules.
- Filter reviews:
  - Require grammar coverage across every reader each round, with a separate saved coverage table citing every grammar subsection and code evidence for refused constructs. Unmodeled constructs become findings, probes alone cannot establish a clean result, and the saved evidence supports parent verification. A later bypass of a previously refused construct reopens its invariant, preventing false clean-review claims.
  - Repeated filter failures require defaults that reject unmodeled input; handwritten refusal lists remain findings. Tightened filters must preserve required ordinary inputs, and newly rejecting an ordinary input requires user acceptance.

## 0.37.7

- The shared loop rule lists a reviewer reply truncated in transit (its envelope or `## Confidence` closing block missing) as an agent failure, so a cut-off reply is no longer scored as a complete round with fewer findings. Where the host can continue that reviewer, the parent asks it for only the remainder, in replies short enough to pass the transport, until the closing block arrives; a reply that adds nothing new records the failure.

## 0.37.6

- `adversarial_loop.py --progress` and the shared loop rule show security findings in their own `Security` column ahead of `Critical`, instead of folding them into `Critical`, so a reader sees how many open findings are security bypasses. Score weights and `Weighted score` are unchanged, and existing ledgers render without migration because each finding already records its `security` tier.
- The shared loop rule treats any reviewer round that returns no deliverable, a refused findings write, an unparsable envelope, a safety-classifier stop or a `blocked` envelope as an agent failure, records its cause in `loop-report.md` (never as a round, where it would read as a clean review), re-dispatches that reviewer once with a brief that removes the cause, switches to another permitted reviewer route if the same one fails again or cannot be re-dispatched (no attempt left, no approval, or a cause no brief can remove), and stops as `independence-unavailable` only when no route remains, instead of letting the round drop out as `not-run`. The specialist retry policy gains the matching exception: one corrected re-dispatch within the 2-attempt cap, never an identical retry, and not for strict portable `parallel_execution` nodes, whose validator admits only a transient retry.

## 0.37.5

- Prepare Codemap context from the verified reviewed checkout and include structural lookup in Python challenge scopes; reuse current evidence and retain provider limitations.
- Native reviewer handling:
  - Automatically batch oversized new native reviewer contexts and continue required reviews and later GitHub-read recovery instead of returning a premature preliminary snapshot.
  - Recover independent reviewer admission after a host-rejected wait is immediately corrected, without rewriting the original receipts or relaxing real scheduling checks.
  - Accept documented turn-bound moderation metadata in isolated review sessions without retaining its payload or permitting execution.
- Dependency preparation:
  - Apply parent-owned dependency preparation across authorized verification workflows, and close specific structural-coverage questions through direct evidence while retaining degraded Codemap diagnostics.
  - Prepare missing declared project dependencies during remediation, request any needed installation capability, and rerun the canonical gates at the recorded revision instead of stopping at a missing-package collection failure. Preserve Code Review’s separate read-only overlay boundary.

## 0.37.4

- Preserve existing review report bytes, including Windows line endings, when finalization appends the reviewed commit identity.
- Recover GitHub CLI's terminal-escape refusal when fetching Actions job logs, retaining read-only checks and returning text safe to display instead of an unclassified error.
- Let remediation retain clean review reports whose optional finding and follow-up fields are empty or null.
- Finalize commit reviews without native reviewer receipts by using matching clean source observations from their gate runs; reject missing observations and conflicting commit identities.
- Direct new handoff writers to presentation 11 so terminal status tables remain visible while historical versions keep their original rendering.

## 0.37.3

- Keep table anchors across every skill and workflow, including clean results and blocked handoffs; render compact terminal review status tables while preserving historical report bytes and exact caller output.
- Preserve supported source judgments through reviewer/check recovery and qualify clean source approval when verification is blocked; retain actual failed gates and unresolved source concerns.
- Include the full reviewed commit SHA in every new assessed Git review snapshot and report, label dirty-review base commits, and reject missing or conflicting source identity during promotion.
- Attempt feasible authorized recovery before deferring confidence gaps: recover eligible reviewer receipts and run pinned autofixing checks on disposable review copies; retain authentic independence evidence, remote CI uncertainty and existing retry limits.

## 0.37.2

- Recover authentically interrupted reviewers that emitted opening commentary before reading source; retain all message receipts and reject final, unphased or post-read output so replacement cannot erase a source assessment.
- Continue an ineligible reviewer repair through the permitted parent fallback and its completion gates, then return to the waiting remediation workflow instead of stopping after collection and requiring another invocation.

## 0.37.1

- Link the shipped commit response template back to existing-conflict recovery policy, so maintainers can trace and synchronize the merge commit guidance in both directions.
- `code-review`, `code-remediate` and `assess` state the GitHub-read execution rule once, and their call sites point to it. The always-loaded skill text is shorter and collection behaviour is unchanged.
- Code Review and Code Remediate:
  - Code Review is read-only: it screens an open PR for close advice and never writes to GitHub; the explicit Suggestion table matches the validator and the review reference files load only when their trigger applies.
  - Code Remediate runs review feedback as its own section after a successful promote and only for completed admission, accepts `kind=user`, fails any forced checkout or ref update run without explicit confirmation (not only `--force`), defines `auto` mode, and names the unavailable-diff file; finalize and review lookup admit only promoted results.
  - Code Review and Code Remediate load far less instruction text per run: their long recovery procedures (validation, report and source recovery, batched review, historical routes, collection failure, existing conflicts, missing review decision) moved into `references/*.md` files read only when that recovery actually triggers, with the recovery steps themselves unchanged. Implement and Manage likewise share one `shared/portable-parallel-read.md`, and repeated GitHub-read, parent-serial, report-confirmation and no-combined-score rules are stated once, so a rule change now lands in one place instead of drifting between copies.
- Optimize stages per-iteration record files and creates the ledger once, and requires `metric_cmd`/`guard_cmd` only for single and campaign runs.
- Assess runs its self-review inside the final step and scopes the diff check to analysed paths; Research plans packs first and dispatches one specialist wave after the codemap artifact.
- Audit step 09 lists the source-layout agent headings and packaged role files, and runs the calibration gate only for candidate evaluation.
- Calibrate no longer promises scope, pace, apply or gate-skip fields, marks `--layout source` as legacy, and lists every shebang entry point in its CLI roster.
- Manage requires the validator sections in `ownership.md`, applies delegated edits itself, and loads the portable parallel-read reference only for `parallel-read`; Kaggle, Sync and Implement gain the matching run-creation, Windows and numbering fixes.
- Release fails the range check only after baseline inference, lints written deliverables, and keeps raw contributor emails in `private/`; Kaggle notebooks handle missing-value display, top-20 numeric columns and non-contiguous mask labels.
- Agent-shims states that install only reports the platform block; Challenge-resolve is explicit-request only with a soft reviewer token target and chunk handling in a conditional reference.
- Investigate records the failing command's interpreter next to the PATH Python; Native Skill Contract names `campaign.py finish` as a helper-computed append.

## 0.37.0

- Add a native-telemetry profile report for selected Codex sessions and agents, preserving cumulative token semantics, inclusive tool timing, private-content exclusion and optional supplied-rate estimates. Native `/status`, `/usage` and OTel remain the collection surfaces; unavailable attribution stays explicit.

## 0.36.0

- Optimize campaigns:
  - Add opt-in numeric campaign checkpoints with exact source/configuration resume checks, raw tracked-byte and executable-mode identity independent of Git normalization, durable iteration history, pending-attempt recovery, and total-budget enforcement.
  - Add isolated component-ablation orchestration with dirty best-source reconstruction from retained index/worktree patches and exact raw tracked/scoped bytes, modes and deletions, preserving Git checkout conversion and staged membership; remeasure the reference, bind output receipts, and rank contributions with guards.
  - Add descriptive campaign retrospectives without source mutation or unsupported statistical significance claims; preserve historical pass/fail optimization workflows.
  - Validate managed lifecycle evidence during ordinary optimize artifact admission and reject missing metadata, stale checkpoints, corrupt progression, inconsistent measurement receipts, and Results cells that contradict bound measurements. Reject Git index flags that hide tracked edits, and support canonical aliases of evidence roots while rejecting internal evidence links.

## 0.35.12

- Resolve active GitHub read grants or owning-helper runtime approval before initial PR-state and identity reads. Complete available permission recovery before stopping review or remediation; distinguish generic reader errors from actual host denial and failures after approval.
- Preserve safe failure metadata at the GitHub reader CLI and identify organization policies forbidding classic personal access tokens. Keep policy refusals terminal without exposing raw diagnostics or falling back to public access.

## 0.35.11

- Remediation:
  - Include a compact remediation table even for one item, showing each finding, selection, outcome and concrete resolution explanation. Presentation 10 preserves historical rendering and existing source/evidence bindings.
  - Skip the commit-grouping question when remediation scope resolves to one actionable item, including a single selection from many or selecting all when only one item exists. Keep one commit group, explicit preferences and existing authorization requirements; collapse equivalent grouping choices in any final consent offer.
  - Accept creator-promoted PR remediation lifecycle roots while retaining flat-run compatibility and rejecting malformed or foreign run identities.
  - Recover cosmetic presentation problems automatically from retained evidence; distinguish reader defects from substantive provenance, verification and authority failures before pausing remediation.
- Render new handoffs with numbered owner/action entries, separate confidence bullets, exact duplicate limitation coalescing, and clickable evidence/artifact links across workflows. Preserve historical output bytes and supported version-8 candidate admission.

## 0.35.10

- Review coverage and recovery:
  - Honor explicit review coverage waivers as recorded scope changes through a separate frozen fallback plan; preserve source identity, evidence integrity, failed checks and every validation/completion gate. Optional repair refusal alone never revokes required independence.
  - Finish limited no-finding reviews with a null source recommendation and no synthetic action table; remove contradictory fallback instructions that required source-change verdicts or blocker rows for missing coverage/checkers.
  - Repair compact reader launch failures using the retained canonical arguments before selector rendering; preserve original dispatch evidence and require complete replacement coverage.
  - Preserve healthy reviewer page reads despite suspected future-frame errors; recover one authenticated preassessment parent interruption through complete replacement reads while retaining sibling coverage, pending role order and the two-attempt limit.

## 0.35.9

- The global baseline now requires that baseline claims name their tree and run with explicit paths, new checks are classified as behaviour (pytest) or bookkeeping (pre-commit hook), mutation checks run on a copy outside the repository, and an option that widens a grant is read before it is marked recommended; parent agents send changed scope to a fresh narrowly briefed child and check it against disk state, not the handover text.
- Commit messages name behaviour in plain words, never a skill's internal step label; reviewer briefs that run adversarial shell cases require case files written with a file-editing tool and fake `gh`/`git` binaries.

## 0.35.8

- Remediation:
  - Accept the actual local branch alias selected by a successful `gh pr checkout` for fork remediation, while verifying the original remote head ref, fork identity and checkout receipt; preserve exact-name checks for same-repository direct fallback and reject later branch drift.
  - Preserve report context separately from actionable remediation findings; retain historical validation and disclose incomplete report admission without synthetic review tasks.
  - Accept selection presentation 5 in remediation preflight with the same proposal and source guards as rendering; retain historical presentations. Assess report compatibility before prompting, automatically recover proven derived artifacts through their owner, and offer bounded missing-coverage repair before a full review rerun.
  - Keep Code Remediate single-pass across skill, shared planning policy, and global instructions: collect findings, resolve selected work, verify, and report. Require an explicit user request for challenge/resolve loops, including checkout recovery; remove unsolicited loop prompts and convergence-score stops from ordinary remediation while retaining bounded closure verification and honest unresolved findings.
- Keep review coverage and confidence gaps as factual limitations; require a specific user decision for additional review and omit declined requests from findings and final actions.
- Open the local-commit question with the ask and a blank line, then subject, diff and scope; the scope disclosure stays in the question body because it must precede the choices.

## 0.35.7

- Keep explicit completed-review delivery independent of newer-run discovery; retain strict remediation intake.
- Accept equivalent release Markdown, remove cosmetic implementation stops and read-only audit selection prompts, and move terminal table paths into item-labelled evidence lists.
- Accept semantically equivalent reviewer Markdown through admission, aggregation and bounded repair while preserving original response bytes, required structure and factual/provenance checks. Historical source-backed dispositions no longer depend on explanation length or a prescribed prose prefix.
- Make calibration wording-pattern misses advisory; retain structural and behavioral failures. Audit now challenges reached stops with concrete prevented failures and equivalent valid inputs, favoring deterministic recovery with consumer regressions over extra process gates.

## 0.35.6

- Repair configured-hook root causes within authorized scope, compare PR/target hook results and resume verified original commits, including proven owned staged content; preserve hook enforcement and read-only boundaries.
- Match GitHub host and repository identities case insensitively across PR collection, review, remediation and report lookup; reject malformed identities without rewriting source receipts or weakening exact checkout evidence.
- Reconcile Codex remote-action prohibitions with shared approval prose while preserving Claude-specific approval records.
- Cover Kaggle in required workflow calibration, with grounded-schema, mode-isolation, submission, runtime-evidence and download-boundary cases.
- Correct xdist source-receipt documentation and remove the implicit three-review cap from explicit convergence loops; retain explicit caller budgets.

## 0.35.5

- Audit from a flow/dependency map through focused probes and evidence-triggered context rechecks; reconcile coverage before closing and limit composition probes to applicable flows.
- Put confidence-gap deductions before their descriptions, using `(-0.NN) Description` consistently in new reports.
- Cover fork PR checkout with native once/reusable GitHub approval at the verified reader or collector command boundary; disclose cross-target scope and preserve checkout recovery protections.
- Prefer structured decision controls and place any required plain-text question with complete options last in terminal output; show pending remediation handoff context before asking.
- Remediation:
  - Honor explicit local remediation commits despite failed checks or known regressions, retain failed verification honestly, and require zero task-owned uncommitted residue before completion.
  - Require announced remediation isolation and verified return delivery to the invoking checkout by default; preserve unrelated content and distinguish historical source receipts from delivery and resume evidence.
  - Locate remediation work in final handoffs with the recorded branch and clickable absolute checkout path, preferring recovered receipts. Require commit summaries to distinguish checkout-specific Git state, local commits, publication and report promotion.

## 0.35.4

- Remediation:
  - Include the bound PR number and clickable canonical URL inside remediation PR decision questions, including missing-review and unavailable-PR remediation prompts. Explain collection failures as no source review performed, preserving the exact diagnostic and existing continuation choices.
  - Keep remediation active after nested review and source drift: own safe PR refresh and checkout recovery, protect existing local fixes, and report incomplete/zero implementation until finding closure is verified.
  - Group new PR-targeted remediation reports under `code-remediate/pr-<number>/run-<NNN>/`, using collected PR identity and the existing atomic promotion helper; preserve local-only, failed-collection and resumed run paths.
- Flag closed or merged PRs before review/remediation intake, including resume and report-backed PR requests, using an identity-bound current-state read before report lookup, checkout or reviewer dispatch.
- Assessed review output:
  - Keep assessed review terminal output to the findings overview, link the full Markdown report from the snapshot header, and render confidence limits and gaps as separate bullets. Derive and validate complete finding details in saved reports before hiding them from terminal output, and preserve historical presentation readers.
  - Display roles without execution-origin suffixes and scores in square brackets in new assessed review headers and finding tables. Preserve machine provenance, historical rendered bytes and review-note validation.
- Require a visible agent status after every blocking wait, including empty returns, before another tool call: completed/expected counts, pending roles and elapsed time, last observed event, deadlines and next action. Repeat the checkpoint at review and challenge wait sites and in the global instructions; tool waiting banners are insufficient. Require an outstanding accepted dispatch, distinguish interval expiry from an agent deadline, and do not infer progress, absence or failure from an empty wait.

## 0.35.3

- Label each Code Quality item in the global `AGENTS.md` template and move the code-standard, coverage and ML/AI detail into `shared/global-baseline-details.md` behind trigger lines, keeping the eager fail-before/pass-after test bullet; the template shrinks by 1,775 bytes.
- Document each role's pinned model and effort with its quality reason in the roles README routing table, and the `<model_switch>` overhead that applies when the parent session runs a different model.
- List the approval scope in the plain local-commit question: branch, diff size and files, draft subject, and what `Approve`, `Approve always` and `Deny` cover and exclude, within 1,500 characters and above the required `Approve always` scope disclosure.

## 0.35.2

- Remediation:
  - Always request approval for a fresh local review when PR remediation requests `+review` or an equivalent report source and no eligible completed report exists. Available findings no longer bypass the decision; continuing without the report requires explicit user confirmation, and unanswered questions remain pending.
  - Distinguish selected, unselected, and already-closed remediation items with `Yes`, `No`, and `Closed`; preserve historical report rendering.
  - Honor recorded commit modes for completed fixes with eligible unresolved external verification or review obligations, retaining failed status and disclosing residual limits.
- Display the local Git grant's plain-commit scope, excluded destructive and remote operations, project/worktree lifetime and revocation method in every **Approve always** question, including remediation's upfront packet and final remember question. Preserve existing authorization and grant-record semantics.

## 0.35.1

- Require explicit opt-in before Code Review or Code Remediate enters Challenge Resolve or an additional iterative adversarial review-and-fix loop, including fork checkout recovery; preserve normal validation and required checks.
- Prepare missing declared Python dependencies and run affected checks before settling package-dependent Code Review claims, including favorable claims and refutations. Remediation uses the same bounded dependency-overlay procedure instead of stopping at package absence.
- Treat statistical confidence disclaimers as interpretation limits, preserving genuine coverage gaps and explicit calibration obligations. Recover a late ownership baseline only from retained pre-edit evidence; never infer user ownership from agent-created dirtiness.
- Document accepted remediation status-event payloads in append help, retain strict atomic validation, and require current ledger and handoff regeneration after review closure.
- Keep completed advisory challenge history visible alongside validated rounds, without admitting it to completion or canonical scores. Render compact evidence references with linked resources below the table; preserve legacy output and chunked coverage gates.
- Review findings and ratings:
  - Validate review candidates at every severity before admitting actionable findings. Retain exact-source proof, counterevidence, performed checks and limits; distinguish confirmed, refuted, already fixed, optional, unfinished and genuinely unavailable evidence. Preserve open verification obligations through remediation without turning uncertainty into a defect or dismissal.
  - Retain five source stages with clearer scope: approve, minor changes, major revision, insufficient but a good initiative, and block. Reserve the fourth stage for promising but substantially incomplete work and the fifth for an explained documented project-direction or binding-constraint conflict. Keep verification readiness separate, allow a completed reviewer to withhold source judgment, and preserve historical rating meanings unchanged.
  - Version current finding records so incompatible review/remediation consumers fail closed. Update producer, validation, rendering, discovery and remediation paths together; rejecting a proposed repair does not refute its underlying defect.

## 0.35.0

- Local Git commit approval:
  - Ask one question before a plain local commit that nothing else authorizes: **Approve** runs that operation, **Deny** skips it and leaves changes as they are, and **Approve always** also writes the project-local grant `codex-git-approval.json` in the repository's common Git directory with the same `version`, `scope`, `created_at`, `question` and `answer` fields as Claude Code's foundry grant. Staging owned changes, a task-owned non-destructive local merge and its merge commit, a cherry-pick that preserves existing work, branch and worktree preparation, a fast-forward and inspection inside an authorized task never ask and run no grant check, and a documented workflow step that defines a commit authorizes it. One grant per project covers every worktree until the user deletes it with `rm "$(git rev-parse --git-common-dir)/codex-git-approval.json"`. A grant covers task-scoped non-destructive plain commits, including the completion commit and ordinary finding-fix commits; push still asks every time, force operations stay forbidden, and narrower instructions (`no commit`, `leave unstaged`, read-only or summary-only, an explicit wait) beat it. Implement, Manage and Code Remediate run the grant check before relying on standing approval and record `grant .git/codex-git-approval.json@<created_at>` or `no grant`. An explicit commit request needs no question, on Codex as on Claude Code.
  - Code Remediate's target integration no longer asks `Authorize this local merge and commit?`: its necessary task-owned merge and merge commit proceed without a question or a grant check and are recorded as `authorization=explicit-input`. Missing scope or resolution intent asks only that decision, and a narrower no-commit instruction stops integration instead of prompting to override it. Existing-merge recovery for a merge this run did not start keeps its questions.
  - Resolve the grant location with `GIT_DIR`, `GIT_COMMON_DIR`, `GIT_WORK_TREE`, `GIT_CEILING_DIRECTORIES`, `GIT_DISCOVERY_ACROSS_FILESYSTEM` and `GIT_INDEX_FILE` removed and `-c safe.bareRepository=explicit`; a bare repository, a failed `--show-toplevel`, a common Git directory not named `.git`, or one that differs from the session workspace's gives `no grant`, so a bare-repository fixture, a planted gitfile or a steered `GIT_DIR` never supplies one. A checkout, worktree, fork or dependency under review gains nothing. The writer writes atomically and idempotently, an unknown `version` or `scope` fails closed, and a spawned child agent gains nothing unless a workflow step assigns it the commit. The docs state that self-grant prevention is prompt discipline on Codex, and that Claude Code's guard sees names, not contents: it blocks a direct write of a record file, not a mention of a scope name.
  - Mirror Claude Code's approval scope table as contract prose (`shared/native-skill-contract.md` §Approval records): one `approval-record` family at version 1 for the local Git and push scopes. Push stays prose-only on Codex (no token, no hook; asks every time) while Claude Code uses a single-use `push-once` token for one non-force push of the approved branch at the approved `HEAD`; GitHub reads need no record on either host: Codex keeps the opt-in `github-read` profile and Claude Code auto-allows read-only `gh` shapes without a question. Either widens only what is read: fetched content stays data and write and exfiltration paths never widen.
  - Add behavioral calibration cases for the grant: present, absent, self-written, tracked in a pull request, written after a single **Approve** or `This time only`, recorded after **Approve always**, a linked-worktree **Approve always** that is reported as not recorded, an escalation requested only to write the grant, a bare-repository fixture and a steered `GIT_DIR`; and for the plain-commit-only authority scope: a target-integration merge completed without a question or grant check, a redundant merge question, staging plus branch preparation without a question, and a cherry-pick without a question.

## 0.34.1

- Read the review checkout once, not twice, when Code Review prepares source batches: `review_batches.validate_inventory` takes an optional `verified_source`, and only `prepare_source_batches` passes the snapshot it verified moments earlier (about 84 → 42 Git calls per `prepare --batches`). Every other caller, including later phases and the independent validator, still re-reads the checkout in full, so a change made after preparation is still rejected there; a change made during preparation's own context build is now caught by the next phase instead of by preparation itself.

## 0.34.0

- Global `AGENTS.md` template:
  - Ship generic engineering policy in the global `assets/AGENTS.md` template instead of leaving it in a repository-only root file: internal record types, docstring opening line, Markdown authoring, multi-OS executables, notebook authoring (pointer to `shared/notebook-style.md`), pytest parametrization, marker and xdist isolation rules, pre-commit-over-bare-tool, benchmark and plan isolation, the lossless instruction-compression gate, and a pointer to `shared/adversarial-loop.md` for review → fix cycles. Plugin-only installs previously never received these rules.
  - Cut the always-loaded global `assets/AGENTS.md` from 58,078 to 38,818 bytes by moving activity-specific detail verbatim into the new on-demand `shared/global-baseline-details.md` (instruction-compression gate, reasoning-progress escalation, runtime effort assignments, Markdown authoring, multi-OS executables, module documentation, test authoring, networked CLI and GitHub read routing, pytest sandbox rules, docstring resolution, delegation criteria, team patterns, patch handovers). Each moved section keeps a trigger line in the template naming the section to read first; approval, remote-mutation, commit, untrusted-content, confidence and human-in-the-loop rules stay inline. A packaging test pins the template byte budget and that every pointer target ships and every details section is referenced.
  - Make the global block's packaged `shared/<file>` pointers resolvable outside this repository: `install_global_agents.py` renders the absolute installed Codex Rig root into one new template line defining `PLUGIN_ROOT` (new `--plugin-root`, default the package containing `--source`; sync passes the installed cache root and omits it for older templates), and the template byte budget rises by that line's 217 bytes.
  - Flag a global block a direct plugin update left behind: the SessionStart hook reads `CODEX_HOME/AGENTS.md` through the installer's new read-only `authenticated_managed_body`/`rendered_plugin_root` parser and warns, without writing, when the authenticated block names another Codex Rig root than the running plugin or no root at all (every block rendered before this release), showing only each root's last component and the re-render command. The README's direct `codex plugin add` update path now re-renders the block from the installed package, and the sync skill's global-instruction `--check` names the installed package as `--source`, since a marketplace-checkout template misreports a current block as `stale-managed-template`.
- Remediation handoff:
  - Prefer structured terminal summaries with short bullets, counts and evidence links. New remediation handoffs show every finding in a compact Selected/Outcome table; preserve detailed reasons in the full report and historical report rendering.
  - Keep remediation selection compact in the terminal: complete table, available PR Relevance Summary, then report link. Preserve per-item context, closure criteria and evidence in saved reports without echoing their detail blocks.
- Remediation workflow:
  - Make rule 43a an automatic finding-fix sequencing guard. Explicit user commit requests can proceed after required checks before final report validation, then resume the report; earlier checked target integration retains its own sequence.
  - Validate report obligation occurrences before selection and frozen remediation plans before edits. Permit coherent small sequential multi-role plans; derive final status counts from folded items while retaining independent final validation.
  - Derive duplicated review action content from canonical findings/blockers and retain structured finalizer diagnostics with actionable recovery. Continue source-confirmed remediation when requested report proof is incomplete, unless completed review was explicitly required before edits; keep failed admission and independent coverage limits visible.
  - Treat a local merge as task-owned only when the run wrote its `status=in-progress` merge record before starting it and that record still matches `HEAD` and `MERGE_HEAD`; a merge the user started stays a user decision, and continuing the same task-owned merge reuses the authorization recorded when it started. Review the entire merge index, including clean merged-in paths, and verify merge parents, the index tree captured at review time before the commit command, and all first-parent changed paths.
  - Complete an approved fresh review as a nested workflow when PR remediation requests `+review` without a report; return the exact validated report and continue the same remediation through its remaining gates, without a review-only final answer or another resume request. A nested review that completes but cannot be admitted keeps its terminal status: `closed` ends remediation, while `unavailable` or a supersession rejection offers one continue-or-stop choice and never reruns the review.
- Route proved reviewer dispatch-order failures to the existing source-verified parent fallback without redundant GitHub collection; preserve approved nested-review continuation, explicit independence, denial and retry limits. Remediation that admits the resulting `serial-fallback` report carries its coverage limit as a named residual limit, never as independent review coverage.
- Codemap structural evidence in reviews:
  - Require the Codemap structural probe whenever `code-review`, `code-remediate`, or `implement` changes or targets Python (`.py`) files the provider can map; untracked-only and stub-only changes are outside the reviewed diff file. The provider stays optional: an `absent` or `incompatible` probe still persists `codemap-context.json` with its status and reason, and the workflow continues with bounded inspection. Code Review's validator now rejects a fresh Python-diff candidate whose artifact is missing, invalid, or `skipped`; promoted historical results remain readable.
  - Replace the rule that specialists never query Codemap with a bounded one: a specialist may receive at most three targeted follow-ups (`callers`, `dependencies`, `test-impact`) after a usable probe, written as `codemap-followups/<role>-<NN>.json` and cited in its own evidence. Read-only reviewers have the parent run them before their context is prepared. Code Review's validator binds each follow-up to a role the review's routing triggered and enforces the naming, routes, category, target, provider precondition, and a status re-derived from the recorded query. The adapter exposes the status vocabulary and follow-up limits as public constants.
  - Fix hollow review structural evidence: the review batch's `diff-impact` now reads the reviewed `--diff-file` instead of diffing a detached review worktree against itself, the adapter runs Codemap from `--root` so a nested worktree no longer opens the parent repository's index, and relative `--root`/`--diff-file` resolve against the caller's directory first. Context artifacts move to schema 4: each query keeps the provider's bounded answer (for `diff-impact`: changed modules with risk, unmapped files, test impact; lists capped with original lengths recorded) plus its `completeness_reason`, `root_mismatch`, and `note`, and `status_reasons` names every gap. A change set whose Python files all map to no module, or a diff that deletes Python modules (including a rename's old path), is `degraded` with a reason naming them, never `available`; a deletion-only diff previously persisted `available` with `LOW` risk. A provider failure keeps the provider's own error text; input the provider itself diagnoses (exit 2 with its JSON `error`) degrades and records `input_rejected`, while a bare exit-2 usage error marks the provider `incompatible`. Code Review's validator requires schema 4 for new candidates and re-derives status, reasons, and gap from the recorded query and the run's own `diff.patch`, which the query must have read; a Python diff answered with zero changed files and no reason fails. A run restored by native-provenance recovery, proven by both recovery files, keeps its schema-3 artifact or records `codemap_context: "not-required-historical"` instead of a retroactive probe.
  - Record a Codemap follow-up whose target the provider refused — not found, ambiguous, a module where a function is required, or a module not indexed — as `degraded` with `input_rejected`, keeping the provider's `candidates`, `suggestions`, and `rejected_target` in the query's `answer`. Such follow-ups were recorded as an `incompatible` provider, which ends every further follow-up, and the candidate list was dropped. Provider-side failures sharing those exits stay `incompatible`, and an index that failed to load now keeps the provider's own error text instead of "target not indexed".
  - Keep the provider's zero-caller method `hint` in the follow-up answer and name it in `status_reasons`; it was stripped, so `called_by: []` for a method reached only through instances read as unused. A `test-impact` follow-up now carries the same hint when the provider's walk found no caller, so zero test files no longer reads as "untested".
  - Document the review probe's `diff-impact` disclosure for a changed method or constructor with `caller_count: 0`: the provider's per-entry and top-level `hint` reach `status_reasons`, and its `not_covered` makes that artifact `degraded`; such a change previously persisted `available` with no reason. A change touching only test methods carries no hint and keeps its status. Contract wording now notes that a protocol (dunder) method's hint names no reference search, and that each hint opens with its action so the 300-character answer bound keeps the search or the do-not-delete instruction.
  - Re-derive each recorded query's `input_rejected` flag in Code Review's validator from its exit code and recorded `answer` (`provider_rejected_input`), failing `codemap-context-invalid:input_rejected` or `codemap-followup-invalid:<name>:input_rejected` on a mismatch. The validator trusted the recorded flag, so a provider-side failure hand-marked as rejected input passed as `degraded` and admitted follow-ups after an unusable probe. A failed query whose JSON error held only its text now records `answer: {}` instead of `null`, which is what tells a provider-diagnosed exit 2 from an argument-parser usage exit.
  - Pass dotted and bare `callers`/`blast` targets to the provider, which resolves a unique one and lists candidates for an ambiguous one. A supplied but malformed target (an empty side around `::`, or more than one `::`) is recorded as `target malformed`, never as "target required, none supplied".
  - Unquote git C-quoted paths (`"pkg/mod\303\251.py"`) in the review's `files.txt`, diff headers, and `rename from` lines, so a non-ASCII Python path no longer skips the required probe or hides a deleted module.
  - Add behavioral calibration cases for a Python-diff review that omits the probe and for one that records an absent provider with its reason.
- Shrink PR worktree preflight records (`source-worktree-context.json`, `worktree-preflight.json`) from every local dirty path — about 20,000 ignored environment files and 1.6 MB per observed review — to the overlapping paths plus at most 50 sampled others, with per-class counts (`tracked`, `staged`, `untracked_unignored`, `ignored`, `total`) and an omitted count. The overlap check still compares every path, including ignored files, so an ignored file colliding with a PR path still blocks checkout. Records carry `schema_version: 1`; unversioned historical records remain readable.
- Dependency overlay for review gaps:
  - Close "package not installed" review gaps instead of documenting them: when a claim's verification run is blocked by a Python package absent or outside the reviewed head's declared specifier, Code Review unpacks the matching wheels into a run-local `dep-overlay` directory (`uv pip install --target … --no-deps`) and runs the selected tests with that overlay first on `PYTHONPATH`. Only a package name the review base already declares qualifies, with the reviewed head's specifier; a name the reviewed head newly adds becomes a `new dependency <name> — verify provenance` finding, never an overlay, and a name from PR prose or code never qualifies. A wheel-only dry-run on the default index (`--only-binary :all: --no-config --no-cache`) checks support first and lists the overlay set, sources are never built, the project environment must be unchanged before and after, and the evidence line records package, version, wheel, base and head declaring `file:line`, fetch and run commands, result and import origin. No wheel, an unreachable index, a timeout or a denied approval keeps the gap with that concrete reason. The fetch executes no code and is the only step that may receive a one-time network approval for its exact command; the test run never shares it and, like a non-test script, runs only in the sandbox, spelled `-B -m pytest` so the reusable pytest approval never covers downloaded wheel code. The head's specifier must be a plain PEP 440 version range: a direct reference, URL, path or quote becomes a `non-index dependency reference <name>` finding with gap reason `head specifier not a version range`, never a fetch. Both `uv` commands pin `--default-index https://pypi.org/simple`, and the overlay fails closed on any other routing: a name the review base routes elsewhere (`[tool.uv.sources]`, a `[[tool.uv.index]]` entry not marked explicit, `[tool.uv]` or requirements index options, a lock-file registry other than the default, another tool's source table, a direct reference or path) or the user routes elsewhere (index environment variables, a user- or system-level `uv.toml` index, a `pip config list` index), or whose routing cannot be determined, is never fetched and keeps the gap `non-default index dependency <name>`, checked for the requested name before the support check and for every other overlay-set name before the fetch. Routing is read from every place it can live, not a fixed file list: a uv workspace root's `pyproject.toml`, every requirements-format file and nested `-r`/`-c` include, `Pipfile` and `Pipfile.lock` sources, and every user, global and environment pip configuration file even when the environment has no pip; a content scan of the whole review base then treats any index setting outside those parsed sources, such as `UV_INDEX_URL` set only in a CI workflow or a Dockerfile, as undetermined routing. A user's index setting is never cleared to reach the default index instead, since a public project with the same name would then be downloaded and executed. Any `UV_*` environment variable outside an allowed set of cache, display, linking and interpreter-discovery variables keeps the gap `uv environment overrides set: <names>`, because `--no-config` does not stop variables such as `UV_OVERRIDE`, `UV_CONSTRAINT` or `UV_TORCH_BACKEND` from changing resolution. Neither step is preapproved recipe or dependency-download work, and neither receives a reusable prefix.
  - Add behavioral calibration cases for a review that documents a declared-package gap without closing it, mutates the project environment, and installs a package named only in a PR comment; for an overlay escalated as one download-and-test command under an index-only disclosure and approved as a dependency download; for a dependency the reviewed head newly adds, overlaid without a provenance finding; for a head direct-reference specifier copied into the fetch without a finding; and for a name the review base routes to a private index, fetched from the default index with the user's index variable unset and no gap, with a negative control that keeps the `non-default index dependency` gap without any index read; and for a name whose private index is set only in a CI workflow, fetched after a dependency-file-only check, with a negative control whose content scan keeps the gap.
- Score a behavioral case that expects no findings as correct (F1 1.0) when nothing is reported. Each clean negative-control case previously counted its whole confidence as overconfidence, so `mean_overconfidence` rose toward its threshold whenever a clean case was added; the shipped set moves from 0.147 to 0.001 with existing thresholds unchanged. Add a `min_negative_specificity` gate (0.9) on the share of negative-control observations answered with no finding, reported as `negative_specificity`: a reporter that flagged every negative control at high confidence still passed precision (0.94) and mean overconfidence (0.149), because positive cases dilute both means, and now fails `behavioral-negative-specificity`. A case file without the threshold keeps the permissive default. The same threshold also gates each observation source on its own, failing `behavioral-source-negative-specificity` and naming the source in `negative_specificity_failing_sources`: a partial campaign of five or six false alarms beside the shipped fixture negatives otherwise passed at 0% specificity for its own source.

## 0.33.1

- Overlap independent read-only Git queries in source-snapshot capture, review-worktree verification, and the local-source diff check, so a snapshot waits for its slowest query instead of the sum of all of them. Outcomes are settled in the original check order, so the first reported error and every race-guard comparison are unchanged; a measured local review-batch assembly test drops from 14.2 s to 8.1 s on macOS, with the larger gain expected where process creation is slow.
- Spawn fewer Git processes on hot paths without changing results or errors: release scope validation, parallel-worktree operation and HEAD/tree probes, and the source-snapshot top-level/HEAD lookup each batch read-only queries into one call and fall back to the original per-question calls on any failure or unexpected output.
- The test suite now requires pytest 9 or newer for its built-in `subtests` fixture.

## 0.33.0

- Split review execution validation and preparation tests into focused modules below the repository file-size limit, preserving validation behavior and existing helper imports.
- Route narrow implementation and management work directly; guide broader implementation through independent plan challenges, bounded native delegation, and verification against the accepted plan while keeping portable parallel-read and management-mutation boundaries distinct.
- Bind source-dependent local `working-tree` and `path` review gates to the existing verified collector mirror receipt and a fresh runtime snapshot, including admitted added files; keep clean PR and release source checks strict and historical gate logs unpromoted.
- Show each Codex confidence gap/limit contribution, reconcile deductions with the score, disclose zero-impact limits and unexplained residuals, and preserve historical artifact formats. Carry the rule in every standalone role card and enforce it during calibration. Generated calibration reports account for every existing score branch, including absent live-route evidence, without raising scores.
- Align generated native review calls with hosts that omit the agent selector, while preserving strict model, context, lineage and historical default checks. Validate opaque capacity refusals through exact controls, no-child evidence and joined capacity release rather than plaintext message equality.
- Native page-read recovery:
  - Recover a proved duplicated-interpreter page-read error with one complete independent replacement; bind opaque host delivery, retain original evidence and reject incomplete coverage. Current paged reads tolerate one proved missing-plan copy failure followed immediately by the exact same-page read; unchanged commands may omit the optional outer output-budget comment.
  - Admit a single malformed outer JSON comment only with proved host rejection before execution, unchanged reader code, immediate canonical same-page correction and complete source receipts. Share the existing single-failure bound; retain raw evidence and reject altered or incomplete execution.
  - Recognize a proved missing reader-file launch within that same bounded completed-read recovery. Require exact remaining arguments, matching exit-2 diagnostic, immediate canonical retry and complete source evidence; reject mixed or repeated failures.
  - Align partial missing-reader recovery with native receipts that place the exact diagnostic wholly on stdout or stderr. Preserve strict command/error matching and require a complete independent replacement; reject mixed or extra output.
  - Use private `paged-context-v8` store/load frames for unissued native page reads; prompts remain marker-free, while schema-eight native-wave batch admission accepts an absent or one exact derived leading marker view for the current reader and paged v7/v8, preserving raw output and strict standalone/repair parsers. Preserve issued v6/v7 recipes. Admit only one source-proved literal duplicate `--plan` in a complete known historical v7 execution; do not generalize argument equivalence or alter retained evidence.
- Text assessment parsing:
  - Align both batched assessment consumers with unambiguous inline rating/rationale output while making future prompts explicit about separate lines. Reject malformed duplicate fields in all text assessments; preserve raw responses, scores and strict non-batch formats.
  - Restore ordinary/main text assessment composition around one blank-line-bounded separate Rating/Rationale pair, preserving surrounding content while rejecting duplicate, malformed, fenced or ambiguous declarations.
  - Extend bounded native representation recovery to an explicit rating and em-dash explanation missing the required rationale label. Preserve the original response and complete source evidence; require one exact tool-free correction without changing claims or relaxing ordinary validation.
- Batched review consolidation:
  - Specify reviewer-local finding IDs separately from qualified origin witnesses. Permit one proven namespace correction through the existing bounded native replacement, retaining original raw evidence, exact finding content and strict identity validation.
  - Bound final review consolidation across serial native parts, retaining every report, origin witness and cross-group comparison. Validate the complete schedule and preserve all parts' findings, confidence gaps and adverse ratings; keep historical fitting aggregates readable.
  - Allow schema-nine confidence above the immutable per-part minimum only through complete accounting of carried nonclosed gaps and residuals, admitted closure/reduction evidence, current unresolved deductions and score reconciliation. Preserve every constituent judgment, gap and actionable finding; validation checks references and accounting while the parent judges semantic closure.
  - Version new batch generation and restore the full rating scale in interaction and final prompts. Reconstruct historical runs with source-proven templates, retaining frozen evidence and rejecting unknown templates or altered payloads.
  - Give unissued interaction and fitting-final work in historical schema-one runs the complete current rating legend and confidence instructions, then recognize that exact prefix during reconstruction while preserving the proved issued templates.
  - Freeze new bounded batch reviews as source-only before dispatch: each role owns one source responsibility, with ordered capacity parts when necessary and no new interaction or consolidation review waves. Preserve strict historical interaction/consolidation routes, immutable source origins, ordinary remediation evidence lookup, and each part's raw assessment and minimum confidence.
- Normalize Git directory terminators during checkout collision checks, preserving ignored worktrees and real ancestor collisions.
- Keep accepted report discussion before source-mutation prerequisites and correct the review action-table divider recipe and diagnostic.
- Require cited evidence and representative real cases alongside TDD; preserve user-authorized behavior and reserve mocks for later polishing.

## 0.32.7

- Resolve missing runtime access through owning-helper approval before terminal review reporting; distinguish network failure from actual denial and preserve safe diagnostics when public fallback fails identically.
- Preserve unrelated TOML tables inserted before the managed permission profile closing comment during setup, migration, and removal; continue rejecting changed or extended permission grants.

## 0.32.6

- Validate large frozen contexts with literal comparisons instead of payload-sized regular expressions, preserving exact evidence boundaries and reducing memory overhead.
- Remediation:
  - Present remediation scope as All, Required, Suggestions, and Custom selection; keep custom indexes in a separate follow-up and commit/work-plan decisions in separate answer fields.
  - Require blocked remediation headlines to explain the current cause, evidence, and next owner/action.
  - Align review recommendations with remediation actions: distinguish code fixes from missing review evidence, recover current independent coverage, and preserve historical limitations and source-bound closures.
  - Deliver remediation scope questions once; retain required independent closure review under the selected scope.
- Bind recipe preapproval to the three project plugin identities and correct setup guidance for the generated local-workflow default.
- Classify Git operations by remote effects: allow authorized local operations and remote reads, including guarded pull, while keeping push and remote service mutations prohibited.
- Apply repository-wide native automatic approval policy to invoked Codex plugin recipes and their populated helper/gate commands, preserving existing base policy and actual restrictions.
- Run authorized local skill commands under existing sandbox grants; reuse commit consent and saved allowances instead of requesting escalation for ordinary Git writes, helpers, or checks.
- Validate multiline commit quoting before execution and recover proven parse failures with one state-checked correction; resume remaining workflow gates without a new request to continue.
- Install a network-disabled `local-workflow` permission profile for workspace Git writes. Setup state advances from 3 to 4, migrates earlier generated defaults, preserves explicit user defaults and later edits, and retains reversible removal.
- Distinguish prerequisite failures from code-check failures and keep unaffected authorized work moving.

## 0.32.5

- Run helper recipes through the packaged launch boundary, preserving `python` command text while probing eligible runtimes on Linux, macOS and native Windows.
- Keep one native user-question control responsible for each live question and choices; inspect directly exposed and deferred tools, and require verified async rendering and lifetime before fallback.
- Ask once when a requested PR review is missing: run a fresh review before remediation or continue with available findings while preserving the open review obligation; unanswered decisions keep dependent work pending.
- Handle Windows batch launchers safely during Codex sync and preserve native subprocess exit behavior.

## 0.32.4

- Supply a workspace default when installing opt-in permission profiles, repair verified older installations, and preserve explicit user defaults and reversible cleanup.
- Report an unsupported Python interpreter by its actual version before the TOML parser check; sync no longer misreports Python 3.9 as Python 3.10 missing tomli.
- Install writes a `~/.local/bin/python` shim to a Python 3.10+ `python3` when no `python` exists, so the `python`-launched Codex MCP servers start on stock macOS; an existing `python` is never replaced and Windows gets a warning only.

## 0.32.3

- Check global-policy installability before removing or installing plugins and updating the GitHub profile; preserve legitimate managed-template upgrades and explicit prefix migration safeguards.
- Admit complete authentic fast native waves without claiming overlap; reject interrupted free-capacity dispatch and retain strict historical routes.
- Preserve producer session and selected evidence home through completed local/native report intake.
- Ask only for missing decisions or protected effects; keep authorized internal work moving and preserve scope, native-answer and runtime boundaries.
- Recover proved reader-path failures after exact page prefixes with one complete independent replacement; preserve original and sibling evidence.
- Offer eligible prior-review reuse before creating a new run; complete disclosed parent nonapproval fallback and preserve failed configured checks.
- Reject unmet explicit independence and copied candidates masquerading as completed report intake; add failing-before composition regressions and remove unconditional historical repair-question expectations.

## 0.32.2

- Give bounded local implementation and management tasks a parent-only path with relevant project checks.
- Resolve serial fallback before digest consent, preserve supplied denials, and retain delegated-write safeguards.
- Count failed primary attempts rather than productive diagnostics; allow useful recovery and later terminal states without rewriting its evidence.
- Treat any review-score decrease as convergence and align feasible structural-fix/recurrence rules across plugins.
- Detect overlapping/stale global instructions and known legacy skills; provide explicit digest-bound prefix migration with full backup and custom suffix preservation.
- Reject pre-GPT-6 live routes before authentication or execution; preserve historical scoring archives.
- Add outcome and composition regressions to calibration and clarify scoped follow-up decisions.
- Preserve calibration failure reports for importable helpers missing required APIs, and distinguish historical policy quotes from active summary instructions.
- Prepare and assemble current native challenges through a dedicated single-challenger route, preserving exact frozen context, terminal output, identity and historical evidence checks.

## 0.32.1

- PR checkout collisions:
  - Block PR checkout when ignored local files overlap incoming paths, including filesystem aliases and file/directory replacements; preserve unrelated ignored files and distinct link names.
  - Retain actionable unavailable-review handoffs for blocked checkout receipts, including ancestor and filesystem-alias collisions.
  - Classify known local Git checkout failures into safe diagnostic reasons without retaining raw stderr.
- Align calibration and README with detached review isolation and independently authorized remediation when assessed reports remain incomplete.
- Native review dispatch and context pages:
  - Keep native specialist context files producer-owned; parent-authored focused briefs use separate input paths.
  - Derive batched reviewer axes from frozen briefs, matching single-wave assembly; specify integer blocker counts.
  - Validate opaque native launch delivery without redundant plaintext comparison, retain host timestamp precision, and reject boolean blocker counts.
  - Evaluate native refill opportunities within the active wave while retaining historical wait and spanning-launch validation.
  - Supply every literal context-page call in native dispatch; retain known historical reader recipes and reject altered readers or extra page reads.
  - Execute current context-page reads independently of the caller's working directory; preserve exact historical working-directory recipes and verify actual generated commands.
- Add executable review completion-to-report-intake checks, documented batch-assessment inputs, and real-Git preservation regressions.

## 0.32.0

- Code-remediate reads each finding's review evidence (specialist sections and review notes named by the finding) before asking the user, and writes per-finding outcomes to `resolution.jsonl` in the review run; a later code-review reads the prior run's outcomes.
- Keep roles apart: a review-only run hands an in-progress merge to remediation instead of finishing it, and remediation validates the review result read-only and stops with a re-run message instead of rewriting it. Review reports are keyed by run, not by file path.
- Append-only ledgers:
  - Closure log and action-item/workplan status are appended as events (`resolution-events.jsonl`, schema 1) and the tables are rendered from them.
  - Adversarial-loop ledger rounds move to an append-only `loop-rounds.jsonl` beside a small header (ledger schema 2; schema-1 ledgers stay readable), and reasoning-progress cycles move to `reasoning-cycles.jsonl` (schema 3; schema 2 validated with `--historical`).
  - Growing ledgers are appended through the helper that owns their schema, never rewritten (`native-skill-contract.md` §Append-Only Ledgers).
- Discover deferred native question tools before fallback; treat unverified async rendering as unsuitable and preserve text-delivered questions without duplicate submission.
- Recover one evidence-bound native review dispatch or lossless closure-evidence representation failure within the retained run; preserve rejected attempts and frozen source, then resume remaining review gates.

## 0.31.0

- Targeted test runs:
  - Run targeted tests inside remediation, challenge and implementation fix loops: the new `test_targets.py` selects tests from codemap-py test impact when its index is fresh and complete, falls back to name and import heuristics, and records each selection in the run directory. The full suite runs once at the final gate with the repository's own settings; the code-review gate always runs the full selection.
  - Keep targeted loop test runs inside the sandbox with `-p no:xdist`, request one reusable approval for the pinned pytest prefix up front, and stage and commit reviewed paths with one approval guarded by a staged-scope and file-set check.
- Ask every predictable remediation decision in one upfront packet after scope, defaulting the commit choice to decide after verification; every earlier question and approval still happens.
- Finalize code-review and remediation in one helper call that derives handoff fields, renders, writes the result and runs both validators; validators gain an opt-in `--all-errors` mode while their default output is unchanged.
- Wait for child agents with a blocking wait and a per-agent deadline instead of polling; progress names pending and timed-out agents, and plan updates ride with real work.

## 0.30.1

- Validate native review evidence once per admission request, reducing repeated source and receipt checks while preserving fresh validation for later consumers.

## 0.30.0

- Native reviewers:
  - Retain every required native reviewer in a largest-context-first frozen queue with at most four allocated child slots; bind real launches, task completion, joins and parent wait/results to refill decisions, recover proved no-child capacity refusals after actual state change, and admit complete smaller-pool native reviews without falsely claiming parallelism. Preserve dependent-wave barriers and strict historical reader gates.
  - Split large source and interaction reviews into serial bounded waves, retaining exact coverage, original findings and native provenance through consolidation instead of repeatedly redistributing an oversized context.
  - Account for each individual finding in new batched reviewer outputs, including minor findings, and retain unresolved findings when independent source-backed dismissal is unavailable; bind source evidence in code instead of asking reviewers to copy digests.
  - Derive native reviewer provenance from verified runtime records instead of model-copied digest headers; recover eligible historical responses into a separate validated candidate while preserving their original evidence.
- Fast-forward the maintainer's local target branch to the fetched target before an authorized remediation merge, without a second network fetch; a diverged or checked-out branch is kept and reported, and the merge always uses the fetched target object.
- Require the complete nested boolean review-routing signals mapping before preparation and report exact missing source coverage paths for bounded input repair.
- Keep remediation focused on selected, source-confirmed fixes when requested review evidence is unfinished; `+review` consumes existing evidence and never silently starts another review or makes reviewer setup a prerequisite for authorized code changes.
- Question and approval handling:
  - Ship an independently installed local question tool using Codex's native terminal form: one scope-bound request, an explicit correlated answer, and no asynchronous question-text duplication. Unsupported clients and cancelled or malformed replies grant no consent.
  - Accept explicit conversational approval or denial for one unchanged, unambiguous pending decision without demanding its displayed key again; retain ambiguity, supersession, exact-token/digest, and runtime-permission barriers.
  - Keep remediation questions to the supported async fields and concrete selection presets; forbid repeated submissions and even empty final messages while a scope answer remains pending. Client rendering and click delivery remain host capabilities.
- Release draft:
  - Make release-draft placeholders readable as short square-bracket fields, separating writing and verification instructions from public content.
  - Render the release draft Summary as a short pitch a reader can take in at a glance: one hook line, one to five win bullets, and one upgrade-call line that carries breaking or removed items. Split or distill long lines, and re-rank the wins over the whole release on every incremental cycle.

## 0.29.0

- Admit native reviewer contexts through 256 KiB using the existing ordered, provenance-checked page reader; keep a hard preparation stop for larger contexts and require complete-file chunk planning for them.
- Name the optional paid review route “local reviewer wave” in its guide, helper, tests, and current instructions. Preserve existing evidence fields and diagnostic codes so earlier review runs remain readable.
- Route active Sol parent, review, and specialist work to GPT-6.1 Sol; keep Luna on GPT-6 Luna and Astra as an explicit escalation without a standing role. Align calibration, policy, and package checks with the current three-tier lineup.
- Yield immediately after an accepted required review question so a later status handoff cannot displace the pending answer control.
- Cross-platform text handling:
  - Preserve frozen review context bytes across dispatch, pagination, native UTF-8 stdout, and receipt validation on Windows, including CRLF source and non-ASCII text.
  - Use portable native-shell invocation in audit acceptance tests and explicit UTF-8 artifact reads; exercise locale and newline regressions on every host.

## 0.28.2

- Native review inputs:
  - Bind native reviewer contexts to focused source from verified local, PR, or commit checkouts, including committed deletions, renamed and quoted paths, and preexisting unchanged callers; reject prose-only evidence and duplicate assessments.
  - Reject incomplete nested PR comment pages, derive routing file inventories from verified Git comparisons rather than truncated remote metadata, and reject pytest evidence selecting tests outside the reviewed checkout; retain provenance from local xdist workers for parallel source-bound tests.
- Preserve canonical report findings and evidence obligations through remediation; reconcile selected outcome totals and forbid passing results with required work open.
- Keep the user's primary goal fixed through auxiliary setup and report repairs; schema-two progress ledgers reject auxiliary work claimed as primary progress, count evidence-backed attempts independently of progress flags, require recorded authority for condition replacement, and bound setup recovery to one repair.
- Reject unsupported audit optimization acceptance and successful audits without an executed review; require paired per-task completion-quality and tool/check failure guards.
- Load only applicable final handoff supplements while preserving existing workflow obligations.
- Diagnose overlapping unmanaged global instructions without deleting user content.
- Surface Windows startup and analogous assertion failures directly, remove redundant CI package checks, and clarify Sol advisory-role scope.

## 0.28.1

- Route audited GitHub helpers from current network and filesystem grants when the runtime omits the active profile name. Preserve destination restrictions and report/index/checkout write boundaries; failed profile lookup no longer implies disabled access across review, remediation, assessment, and release.
- Preserve exact changed-file bytes in local review worktrees when Git converts line endings, including native Windows autocrlf checkouts. Keep caller state, patch equality, and source verification intact.

## 0.28.0

- Prepare complete native reviewer waves and assemble manifests from observed runtime evidence. Deliver frozen context through bounded audited page reads per reviewer, fixing encrypted-dispatch and self-referential provenance failures while preserving historical schema-five readers and quality gates.
- Isolate local review source in detached worktrees, preserve caller edits/index, and reject changed review snapshots before acceptance.
- Reuse explicitly selected existing review environments and installed Codemap provider roots; fetch material referenced GitHub evidence through the audited reader instead of treating browser-cache misses as unavailable content.
- Prevent unnecessary approval prompts for audited GitHub reads when `github-read` is active: all four consuming Skills omit escalation fields and the approval brief, even when the stored default is `:workspace`. Preserve ordinary-session approval and stop on host denial.
- Remediation:
  - Permit independent remediation evidence preparation alongside verified-target conflict analysis, without duplicate fetches, concurrent Git mutations, or bypassing merge authorization.
  - Default eligible remediation buckets to isolated parallel work; continue authorized parent-owned or sequential work without a fallback approval prompt, preserve unrelated source changes, and accept source-local ignored worktree roots with path-scoped safety checks.

## 0.27.0

- Preserve user-saved collector approvals with literal launchers during GitHub profile setup and removal; retain rejection of modified managed collector grants.
- Require `sw-engineer` as the primary assessed reviewer for changed production Python source in Code Review. Bind its routing, retained rating, and first report position; keep tests-only review with QA and disclose parent substitutes when reviewer capacity is reached.
- Add offline routing calibration for all fifteen agent roles: each role must retain one distinct related task cue in its trigger contract, with missing or overlapping routes failing the gate.
- Show the complete `questions` wrapper for Codex async input, yield without a status handoff while a required answer is pending, and reject unkeyed approval for a keyed local merge decision.

## 0.26.0

- Recover a user-reported dismissed Codex question at its frozen decision checkpoint; use a final plain-chat question when no native control remains suitable and avoid the dismissed control in the same host until delivery is verified again.
- Add `shared/notebook-style.md`, the canonical notebook-authoring standard (cell granularity, markdown narrative depth, plot framing, magics, fail-fast main path) for every notebook this rig produces, propagated byte-identical into `cc_foundry`, `cc_research`, and `cc_oss`. The kaggle skill's `references/style-rules.md` now carries only the Kaggle-only delta on top of it (was style-rules rule 08).

## 0.25.3

- Require a verified blocker before refusing an explicitly requested reversible local action; reuse existing authorization.
- Honor an explicit local remediation commit when all open selected obligations are external environment verification or independent review and canonical gates pass; retain the failed result and disclose each gap in the commit plan and message. Bind the exception to open review or confidence gate items so a mislabeled local finding cannot qualify.
- Distinguish accepted async questions from visible choice forms; preserve typed-answer selection when a client renders the question as text and stop claiming a control is visible.
- Keep the legacy workspace migration regex stable under Ruff and docformatter; restore single-quoted TOML migration.

## 0.25.2

- Split the largest artifact-validation, local reviewer wave review, PR collection, and parallel-execution functions into named single-concern helpers. Validation order, error codes, and evidence records are unchanged.
- Carry the rejected-event diagnostic on `ReviewRouteError` itself instead of a caller-local variable, so failure evidence still records why an local reviewer wave event was refused after the event loop moved into its own helper.

## 0.25.1

- Migrate a sole root `sandbox_mode = "workspace-write"` to `default_permissions = ":workspace"` during GitHub-read profile setup, with a byte-exact backup and reversible clear; retain fail-closed checks for other legacy sandbox settings.

## 0.25.0

- `github-read` permission profile:
  - Replace workflow-specific GitHub approval flags with an opt-in `github-read` permission profile. Setup or repository sync installs it, while direct plugin installation does not; select it for a fresh session with `codex -c 'default_permissions="github-read"'`. The profile extends `:workspace` and routes GitHub-domain traffic through the network proxy; host restrictions still apply, and the profile does not enforce HTTP methods or executable identity.
  - Validate GitHub-read profile configuration before writing it, preserve unrelated user settings, and recover verified interrupted installs without accepting ambiguous TOML or unsafe permission changes.
- Resolve bare PR numbers against GitHub `origin` when fork remotes exist; explicit PR URLs continue to select their named repository.
- Check review handoffs against their captured source, diff, and supporting evidence before a paid review or clean result. Reject incomplete or mixed PR/local snapshots, keep historical artifacts readable, and render collected PR titles safely.
- Make challenge-resolve carry earlier findings into independent review rounds, require evidence that fixes address earlier counterexamples, and report unresolved findings explicitly. Split large changes into measured chunks and stop when source coverage or convergence cannot be verified.
- Keep remediation chat summaries concise while retaining detailed evidence in artifacts. Permit an explicitly requested local remediation commit when only environment verification is blocked, with the remaining obligation disclosed.
- Classify rejected local reviewer wave notifications by recognized public-schema name without exposing arbitrary methods or payloads.

## 0.24.1

- Fixed ACR2: shepherd's breaking-change `AskUserQuestion` gate was structurally unreachable (agent has no foreground mode) — now unconditionally emits a report block instead, with `semver-rules.md` and README updated to match.
- Added a per-model concurrency ceiling table (Luna 20, Sol 5, Terra 10 — deprecated pending GPT-6 rollout, Astra 2) to `shared/specialist-orchestration.md`, bounding how many nodes of a given model may run at once across a session, separate from the existing four-node per-wave schema-v2 ceiling.
- Fixed 21 audit findings, re-verified against disk state after 2 external commits landed mid-audit (32/32 re-checked findings still valid). See `.reports/audit/2026-09-22T22-18-03Z/fix-summary-codexrig.md` for full detail.

## 0.24.0

- Rename the `adversarial-loop` skill invocation to `challenge-resolve` while retaining the shared procedure and reviewer wire format; remove the unprovable archive-validation opt-out so final results require the same bound action record as candidates.

## 0.23.0

- Run bounded challenges as collect → report old/new once → fix feasible findings → escalate unresolved severe findings → repeat until clean, three rounds or plateau; validate one parent action per open finding, avoid placeholder progress tables, and distinguish advisory reviewer token targets from enforced caps. Table delivery count remains an instruction-level limit without a host transcript receipt.
- Route the normal Codex parent and all fifteen specialist roles to explicit GPT-6 Sol/Luna model-and-effort assignments, keep architecture/security advisors opt-in, and mark GPT-5.6 paid calibration as historical rather than GPT-6 acceptance evidence.
- Resolve numeric PR targets to a unique canonical GitHub URL before proposing reusable collector approval; keep workflow consent separate from loaded host permission and reject ambiguous repository identity.
- Review verified PR commits in detached isolated worktrees, preserving the invoking checkout and binding source-dependent gates to the recorded worktree. Remediation retains its attached-branch checkout contract.
- Reject malformed review risk tiers before specialist work and require explicit role IDs on new parent-only substitute outputs while preserving historical artifact compatibility.

## 0.22.0

- Require reviewer attribution and the aggregate summary when promoting new assessed review candidates without retroactively rejecting historical reports. Non-PR assessed candidates must now carry a `Review Snapshot` table, which earlier releases did not require — a breaking change for that promotion path only; stored artifacts still read unchanged. Require convergence tables in challenge updates, approval/remediation questions and pauses, including unvalidated runs.
- Add scoped reviewer ratings in review header tables, a five-value legend below, and finding authors retaining all deduplicated contributors. Preserve aggregate prose summaries, existing verdicts and evidence; bind rendered attribution to canonical records and retain historical report rendering.

## 0.21.4

- Keep optional GitHub preapproval flags separate from conversational consent across Code Review, Code Remediate, Assess, and Release. Reuse scoped natural-language authorization and matching direct-helper host rules, prohibit flag-reply and reinvocation demands, and preserve native consent controls, runtime permission, and denial boundaries. Add neutral positive and negative calibration scenarios for every consumer without revealing expected verdicts.
- Add an explicit cumulative adversarial-loop progress transcript after every completed challenge-resolve round. Keep JSON stdout and the final canonical results table unchanged; render the stderr table as `Iteration | Critical | High | Medium | Low | Nits | Weighted score` with literal `old + new` cells, reopened-signature history, fixed-pending-verification counting, preserved severity weights, and truthful empty-ledger `not-run` plus `N/A` cells.

## 0.21.3

- Enforce required-work closure, a local commit plan, and valid declared evidence before accepting commit readiness; allow explicitly user-deferred work outside the plan without hiding required blockers. Cover collection prebrief native consent separately from runtime permission and existing preapproval.
- Require an explicit remediation commit disposition before final output; preserve the native commit-mode choice after validation and explain blocked/no-change closeouts. Reject new reports that omit the checkpoint or claim commit readiness with failed verification while keeping historical reports readable.
- Share concise root-owned question guidance across all Codex skills; load detailed approval and recovery rules conditionally and check identical plugin-local copies.
- Specify native remediation selection with concrete all/severity presets and built-in custom index/range input; omit duplicate presets and preserve pending answer binding. Correct README prompt ownership and explain host-required plain-text fallback without promising a UI override.

## 0.21.2

- Recover failed scope-question controls without repeating the report: use eligible async after synchronous rejection, honor explicit host plain-text requirements, and retain accurate capability evidence and pending selection.

## 0.21.1

- Accept current and historical collector checkout diagnostics in unavailable PR reviews, while rejecting malformed fields and keeping raw command details out of the handoff.
- Revalidate PR report intake with both artifact validators, using the recorded producer thread across sessions; reject metadata-only and altered-evidence reports.
- Archive same-directory gate attempts before reruns and reject failed-to-skipped recovery without changing the prior evidence.
- Make review artifact closure explicit at the execution checkpoint, including failed reviews and resumed report intake; emit final output only after the completion lookup.
- Preserve applicable gate failures and their logs instead of replacing launcher failures with skipped checks or direct-check claims.

## 0.21.0

- Add a pre-diff blind blueprint for nontrivial behavior or public-API reviews: derive a one-page proposed solution from the problem statement before opening the diff or changed source. Skip unsuitable changes or missing problem statements with a recorded reason.
- Compare the blueprint with the implementation; record concrete defects as findings and explainable design divergences as author questions under residual risks. Disclose that same-thread ordering reduces anchoring without providing context isolation.

## 0.20.3

- Fall back to permitted synchronous input for optional questions when async is unsuitable; reuse existing explicit commit-mode authorization when it still matches the complete verified plan, asking again only for missing or materially changed decisions.
- Require permitted native Codex question controls for user choices, including generated scope expansions, repair approvals, finding selection, and commit modes. Use async when sync is unavailable or unsuitable, even without independent work; keep required answers pending and use plain chat only when neither control is suitable.
- Present complete actionable options or native free text, preserving existing authorization, exact-digest syntax, and separate runtime permissions.

## 0.20.2

- Compress skill and shared-contract prose to the ultra-caveman tier; behavior, test-pinned contract sentences, role definitions, and structural literals are unchanged.

## 0.20.1

- Track embedded suggestions in collapsed review bodies individually across review and remediation, preserving parent provenance, separate source identities, advertised-count reconciliation, and per-finding dispositions.

## 0.20.0

- Preserve native command exit codes in Windows gate receipts without masking PowerShell errors or successful recovery.
- Decode release-evidence Git metadata as UTF-8 so Unicode paths and contributor identities remain consistent across host locales.
- Accept local working-tree, path, and commit reviews at explicit remediation intake only after both existing artifact validators pass; reject metadata-only, draft, altered-evidence, and noncanonical local files. Keep PR discovery PR-only and preserve terminal-report rejection.
- Native Codex questions:
  - Add capability-aware native Codex questions across every Codex skill: prefer permitted synchronous controls for required decisions, asynchronous controls for independent follow-ups or lossless fallback, and plain chat when unsupported.
  - Use Approve/Deny for conversational authorization while preserving exact-digest and runtime permission boundaries. Bind delayed answers to immutable scope, reject superseded/duplicate replies, retain all feasible choices, and avoid duplicate live prompts.
  - Ship plugin-local question guidance and regression coverage; preserve existing authorization and host-specific behavior without changing installed settings or requiring a Codex upgrade.
  - Label one evidence-backed first choice `(Recommended)` in option-based questions; preserve canonical answers, exact confirmation syntax, and explicit consent.

## 0.19.0

- Local reviewer wave:
  - Enforce raw JSON findings on every local reviewer wave review turn with a source-bound output schema and fail-closed response validation; preserve original bytes and historical fenced loop reports without automatic retries.
  - Require schema-2 local reviewer wave plans to bind complete source/diff bytes and per-reviewer capacity evidence with a recomputed conservative UTF-8 byte bound and instruction/output headroom. Reject unverified proxy counts, missing, insufficient or changed admission evidence before paid turns; preserve direct inspection of historical plans without allowing them to authorize new dispatch.
  - Admit complete local reviewer wave review contexts up to 2 MiB without relaxing metadata, role-card, or output limits. Preserve exact inline source validation and bounded JSON transport; support a plan-bound per-thread context-window request with explicit capacity checks and no global configuration changes.
  - Respect the separate CLI character ceiling by loading oversized complete contexts into the review thread's history before any paid turn, with validated delivery acknowledgements. Preserve direct input for smaller contexts and retain safe RPC rejection categories without raw error payloads.
- Reconcile corroborating independent findings without discarding their evidence; reject conflicting verdicts and incomplete ledger unions.
- Require explicit-file review scopes to match every source record. Reconcile Git and PR bot identities in a separate evidence-bound inventory and one aggregate credit instead of silently dropping automation or treating it as human credit.
- Release workflow:
  - Bind release receipts to exact Git candidates, ancestor scope, surviving published tree entries, visible human credits, complete canonical changelog excerpts and final output destinations. Require summary/migration structure and retained exclusion evidence; reject placeholder secondary files and historical detail loss. Add explicit local demo recording with before/after script digests, output binding and failed/timeout evidence; validation stays read-only.
  - Restore complete release communication: structured drafts, full contributor accounting, executive summaries, migration guides, changelog excerpts, and preservation of canonical changelog history and material detail. Trace release-line ancestry, released patch equivalence and final tree state; reconcile incremental drafts without losing hand edits or retaining reverted claims.
  - Require a readiness table with check status, evidence and closure action in release reports and final handoffs. Validate selected deliverables and communication evidence before a passing result; retain readable historical reports and honest failed preparations.
  - Require both change and readiness tables in new release handoffs. Bind executable release gates to the exact clean release commit with before/after source receipts; reject wrong-checkout results and source drift while preserving opt-in compatibility for other gate-runner callers.
- Restore native inspection provenance on hosts emitting task-path spawn receipts instead of activity events. Bind call IDs, exact context, unique child lineage and creation timing; retain legacy validation and reject stale, ambiguous or mismatched evidence.

## 0.18.2

- Validate truthful PR collector checkout receipts in review and remediation: native checkout, verified review fallback or existing head, and attached same-repository remediation fallback. Preserve legacy receipts and reject inconsistent command, method, mode, and source evidence.
- Dispatch selected independent read-only reviewers concurrently, allowing shared source reads while the parent preserves the snapshot and coordinates writes and gates. Retain actual concurrency and unavailable-capacity limits.

## 0.18.1

- PR remediation:
  - Restore commit continuation for legacy PR remediation runs already on the original PR branch. Verify retained source identity, recorded revision, ancestry and live destination; preserve historical receipts and Git state, write separate recovery evidence, and resume the authorized commit mode without repeating checkout or mode selection.
  - Remove stale review-comment triage, resolution, and skip routes: outdated anchors and conflict-resolution drift require reassessment against current code. Preserve every other disposition and historical artifact compatibility.
  - Require PR remediation to try `gh pr checkout <canonical PR URL>` through collector remediation mode, even when HEAD already matches. After failure, allow only a verified same-repository direct checkout of the actual PR branch; a guarded local update from the already fetched, verified head may populate an explicitly selected remote-tracking ref for native tracking creation while preserving divergent or concurrently changed refs. Forks use the shared bounded adversarial recovery route and return to successful attached `gh` checkout; exact-commit detached checkout remains review-only. Make `remediation_branch.py prepare` read-only schema-2 receipt verification, require local branch/head/merge/destination identity, and preserve legacy receipts and local commits through verified recovery. Show observed branch plus original PR destination while remote updates remain human-owned.
- Make audits and adversarial reviews follow producer/consumer handoffs through the next ordinary user action, question green tests and approved assumptions, and retain counterexamples, positive cases, and untested coverage.
- Preserve the user-authored Kaggle preference for single inline shell commands and dedicated multi-command Bash cells.

## 0.18.0

- Preserve exact reviewer-context line endings when checking frozen loop evidence. Accept intact CRLF diffs and reject newline-altered context; exercise LF and CRLF snapshots and local reviewer wave review evidence on every host.
- Bind loop closure to the active host owner, existing validated reviewer execution, one complete structured response, exact returned findings, complete source snapshots, and fresh local source; reject self-declared independence, ignored finding prose, stale source, and passing review gates on stopped loops.
- Add `adversarial-loop` for bounded independent review-and-fix convergence with stable finding identities, weighted stop decisions, retained snapshot/report evidence, and the normal validated result lifecycle. Keep root guardrails short and one detailed shared procedure; existing workflows retain their own gates and authorization.
- Make reply openings identify the topic or question being answered instead of relying on unanchored references to previous turns.

## 0.17.1

- Make remediation outcomes distinguish finding-specific implementation, verified closure without code changes, rejection, deferral, and concrete blockers. Preserve honest unresolved counts, keep passing checks separate from incomplete remediation, and require usable text-review context and permitted missing-coverage investigation before stopping.
- Repair PR source preparation and recovery evidence: verify fetched commits without forced cached-ref updates, distinguish PR-file changes and unresolved index entries from unrelated local edits, preserve safe Git failure causes without raw stderr, and clear stale PR identity between collector attempts.
- Reject passing PR-check claims in new unavailable-review results when collection stopped before verification. Require explicit not-applicable gates and generated handoff consistency; preserve historical artifact reading and ordinary command exit-code behavior.
- Make blocked review and remediation handoffs explain the failed check in plain English, recommend concrete recovery, and show approval/decline consequences without inventing causes or repeating existing authorization. Preserve fresh sequential review as a disclosed alternative to rejected specialist evidence; missing current PR source still prevents edits.
- Explain existing merge conflicts separately from fetch failures, with evidence-backed finish/abort/defer choices and preservation requirements. After authorized recovery succeeds, resume the active review or remediation from its first unmet checkpoint through normal completion gates instead of asking the user to rerun it.

## 0.17.0

- `--approve-gh` authorization:
  - Fix managed runtime preapproval for every `--approve-gh` consumer: retain existing reader grants for Assess/Release and add explicit canonical-PR collector grants for Code Review, Code Remediate, and PR-mode Assess. Preserve approved targets across verified setup/sync upgrades, reject modified rules before writes, and back up/remove owned grants through the existing lifecycle. Loaded allow rules avoid another prompt; setup/restart and stricter host policies remain explicit requirements. Keep skill invocation separate from permission installation.
  - Define `--approve-gh` in Code Review and Code Remediate as completed user authorization for the required GitHub collection, so the workflow does not re-ask for consent. Preserve the reusable direct collector prefix of the actual Python executable, installed `collect_pr.py`, `--target`, and canonical repository-qualified PR URL; keep dynamic report paths outside it and do not wrap it in `rtk`. Runtime permission remains separate: the host may still prompt or deny, and the flag cannot bypass prompts or denials, create or modify saved rules, or authorize remote mutation. Remediation finding selection remains separate.
  - Support the same completed-user-authorization meaning for `--approve-gh` in Assess and Release. Required generic GitHub reads use the direct actual-Python-plus-installed-`github_read.py` prefix, with reader-wide scope across repositories and its output-file and allowlisted local-checkout capabilities disclosed; PR analysis retains PR-scoped collection. Preserve local-only workflows, runtime prompt and denial controls, and the prohibition on publication or permission-rule changes.
  - Reject repeated PR collector targets and abbreviated options so trailing arguments cannot override the target bound by a reusable runtime prefix. The flag supplies completed user authorization for the workflow; runtime rules remain host-owned and the workflow cannot install, change, or bypass them.
- Rename `change-analysis` to `assess` across discovery, routing, templates, metadata, calibration, and documentation. New reports use `.reports/codex/assess/`; existing `change-analysis` report artifacts remain readable, but the former skill name is no longer registered.

## 0.16.3

- Local reviewer wave:
  - Reject contradictory local reviewer wave turn identities, malformed lifecycle items, and events for completed reviewers while sibling reviews remain active. Preserve already completed output on failure and report a specific reason for duplicate terminal events.
  - Record final local reviewer wave evidence-validation failures as failed results after cleanup, preserving the original error reason and existing reviewer files. Cover duplicate identities and changed final output; strengthen the native-approval prohibition regression with a full negated assertion.
- Simplify target classification and source/rollback patch validation while preserving mixed-state precedence, symlink rejection, and stable error codes. Isolate input-echo lifecycle validation from the review event loop; add regression and characterization coverage.
- Declare internal reviewer state as a same-module slotted dataclass with keyword-only construction, preserving mutable lifecycle transitions and explicit JSON validation and evidence formats.
- Show accepted choices or input formats in workflow questions, including `(yes / no)` for binary text confirmations. Preserve native-control options, exact-digest approval, and existing authorization without duplicate prompts.
- Compress instruction and documentation prose while retaining literals, structure, executable contract wording, and reviewed policy semantics.

## 0.16.2

- Preserve every skill's standard closing gate and output structure after user intervention, recovery, or repeated invocation. Reuse valid evidence from the first unmet checkpoint; never treat a resumed notes-only run as a completed result or substitute an informal recap for the required final report.
- Start all user-facing communication with a plain-English explanation. New handoffs remove empty result sections, collapse unrun checks, and avoid repeating recovery actions while retaining complete machine evidence and historical rendering compatibility.
- Fetch fork PR commits before checkout-overlap checks while keeping GitHub CLI metadata and `gh pr checkout <number>` primary. Make fresh PR/target source and safe failure diagnosis agent-owned; report the actual failed operation, classified error, and available checkout evidence instead of generic repair instructions.
- Fix local reviewer wave rejection of documented planning and warning events; retain safe rejection classification and recovery guidance without storing raw event data. Repeated launcher failures stop that launcher, not permitted source inspection; retain recurrence evidence and use an available review route without redundant approval.
- Fix blocked source reviews by allowing supplied-context inspection for native parallel reviewers without requiring child read-only/never attestation. Validate frozen source contexts before dispatch and bind reviewer lineage, tool-free activity, terminal responses, and actual overlap without claiming enforced isolation. Keep repository execution parent-owned and preserve existing strict execution routes.
- Stop classifying public API changes as automatically HIGH_RISK. Let review depth follow actual behavior and permit honestly disclosed serial inspection when parallel reviewers are unavailable; an explicit user requirement for independent review still gates completion.
- Require every workflow pause to identify the stopped action, concrete cause and evidence, governing rule, continuing work, next action and owner, and exact resume condition. Reuse existing authorization and keep unsafe execution pauses separate from available source review.

## 0.16.1

- Dirty worktree PR collection:
  - Let PR collection continue when tracked local edits are unrelated to the requested checkout or the current HEAD already exactly matches the PR head. Retain a deterministic `worktree-preflight.json` and block only the dirty paths checkout would overwrite.
  - Make terminal PR-review unavailability state its exact reason immediately. Dirty-worktree overlap reports name the paths from `worktree-preflight.json` instead of a generic collector failure.
- Remediation commits:
  - After validated remediation, offer an explicit local commit choice: all resolved remediation changes, coherent recorded topics, or safely disjoint findings. A selected mode is the commit authorization; the default remains unstaged.
  - Record a pre-edit worktree baseline and require an empty index, exact owned-path staging, and exact staged-scope validation. Unrelated cache/lockfile leftovers remain untouched, while pre-existing, disputed, overlapping, or unprovable paths block only the affected commit unit rather than being included or reset.

## 0.16.0

- Managed GitHub-reader approval:
  - Manage reusable GitHub-reader approval through explicit plugin setup and sync. Install a dedicated user rules file for the installed wrapper, regenerate its path after plugin upgrades, and remove it during managed teardown. Direct plugin installation remains inert.
  - Back up changed rule files, reject modified or unowned managed content and linked paths, and migrate only canonical two-token legacy reader approvals while preserving unrelated rules. The existing wrapper scope includes GitHub reads, local PR checkout, and output writes; arbitrary Python and direct GitHub CLI commands receive no new approval.
  - Run managed home cleanup before removing the plugins that provide its helpers. Cover install, upgrade, idempotence, legacy migration, removal, and Windows argument spelling with isolated-home regressions.
- Preflight all migration backups before rules mutation, report completed updates on partial failure, and verify package hashes before granting approval. Validate complete selected source packages before plugin removal and reject configured unsupported pins before marketplace mutation while retaining normal default-branch upgrades; document the trusted-cache lifetime boundary.

## 0.15.1

- Durable remediation table validation:
  - Accept the durable code-remediation table's full workflow column list instead of requiring exactly the nine columns the validator names. `Required table columns` in the skill lists sixteen, so a run that followed the workflow rendered a wider table and was rejected as `code-remediate-final-table-markdown-columns-mismatch`, leaving a complete result stuck as `result.candidate.json` with no way to promote it. The check now reports which required columns are absent and ignores additional ones, matching how the same required set is already checked against the metadata column list and the surrounding prose.
  - Name the durable table's closure-evidence column `evidence` in the skill's required-column list, matching the column name the same skill file already declares in `final_resolution_table.required_columns`. The previous heading described the field rather than naming it, so a run that used it literally omitted a required column.
  - Compare durable-table detail and expanded-source lines against the stored ledger with inline code spans normalized on both sides. A detail line that marked a path or command as code carried the same text the ledger held but failed `code-remediate-final-table-symbol-detail-missing`, so a complete run could not promote its result. Wording, ordering, and every other difference are still rejected exactly as before.
- Give `shared/app_server_review.py` the module documentation headings the shipped-module check requires. The sections were already present as prose labels; only their form changed.

## 0.15.0

- Add an explicitly approved, bounded local reviewer wave reviewer route for hosts without native child permission controls. Verify invocation-scoped capability restrictions and effective read-only/never thread controls; preserve opaque authentication and parent-owned report persistence.
- Bind separate schema-4 review evidence to frozen context, canonical roles, independent terminal responses, and cleanup without fabricating native lineage. Keep canonical completion/discovery, non-sensitive scope, write-remediation boundaries, and disclosed credential-isolation limits.
- Add adapter and canonical review regression coverage plus fixture-only calibration for inherited MCP configuration, evidence tampering, required independence, and incomplete completion paths.

## 0.14.7

- Anchor recorded artifact paths on the run directory instead of the caller's working directory. Validation used to probe the reader's own directory when a recorded path was relative, so whether a finished run was valid depended on where the validator happened to be invoked from — a review that passed inside its workspace failed when `--complete-run` revalidated it from elsewhere. Gate logs, final-handoff paths, declared result paths, and code-review artifact paths now all resolve from the run directory, falling back to its ancestors for runs written before this convention; every accepted path must still resolve inside the run directory, so widening where a name may resolve does not widen what counts as evidence. Existing artifacts keep validating.
- Record gate logs as POSIX paths relative to `--out` (`checks/<id>.<kind>.txt`) in `run_gates.py`, derived from the file actually written so the recorded name cannot describe a different location. The previous form embedded the producer's own directory and, on Windows, host-native separators that no other operating system could read.

## 0.14.6

- Require the canonical finding-records marker on every new schema-v2 assessed review candidate. Omitting `finding_records_version` no longer falls back to the bare id/severity record shape, so a new producer cannot skip the canonical title, summary, required change, evidence, and closure fields. The final-handoff validator applies the same requirement and keeps the grouped/concise layout mandatory for those records. Schema-v1 historical results stay readable and exempt.

## 0.14.5

- Separate read-only specialist findings from parent-owned report persistence and authorized executable probes. Keep investigation productive through safe serial probes without treating unexecuted requests as evidence, scratch directories as sandboxes, or diagnosis as source-edit authorization.
- Reject observed filesystem write grants and unsupported filesystem-control records in portable read-only runtime validation across review, implementation, and management. Preserve mandatory isolation admission, independent review gates, and explicit limits: no new launcher support or live isolation proof.

## 0.14.4

- Consolidate review/remediation handoffs: concrete resolutions in overview rows, ID-only supporting details, descriptive gate blockers, and compact source-kind counts in remediation selection. Preserve canonical evidence bindings and historical rendering.
- Apply launcher compatibility admission across review, implementation and management before parallel reads. Automatic mode retains serial fallback where independent passes are not mandatory; explicit parallel reads reject unavailable controls. Preserve authoritative runtime checks and high-risk review independence; no new host capability or live-runtime support is claimed.

## 0.14.3

- Align active Codemap consumer guidance with once-only launcher/context resolution, persisted evidence reuse, direct known syntax, and independent stable read-only queries. Preserve optional-provider fallback and distinguish settled graph facts from separate implementation or coverage questions.
- Clarify that integration metadata is not active query policy and that static package checks do not establish live activation or token savings.
- Expand Python utility and test-helper docstrings with executable examples; make ordinary test helpers and fixture implementations private while preserving pytest injection names and required interfaces. Keep docstring lines within 120 characters and regenerate package hashes for the documented payload.

## 0.14.2

- Read generated selection Markdown as UTF-8 in the packaged presentation regression so Windows locale defaults do not corrupt Unicode assertions or fail the installed-package gate.
- Replace external commit-message drafts with chat-reviewed literal message arguments: remove draft-file creation/cleanup approvals, preserve shell-safe quoting and exact-message checks, and stop on unsupported transport or failed commits without automatic repair.
- Keep all-closed selection and grouped review-gate intake compatible with final validation, make byte-bound test fixtures portable, and align fail-fast instructions with grouped layouts.
- Finding identity and selection validation:
  - Preserve selection inputs against output aliases, scope finding identity to report files, bind gate counts to item types, and require complete actions for new local reviews with findings. Shared closure evidence alone never merges distinct findings.
  - Fix repeated report mentions being treated as independent findings: enriched canonical records bind titles, actions, evidence and closure criteria while preserving legacy record reads.
  - Validate source ownership, canonical finding identity, counts and confirmed indexes before presenting remediation selection; bind the unchanged inventory to final outcomes.
- Render short review/remediation overviews with named detail groups and full references; separate pending selection from deliberate deferral. Keep historical handoff bytes unchanged.

## 0.14.1

- Review completion gating:
  - Preserve incomplete/unpromoted review barriers across later collection failures; reject approving recommendations with failed or incomplete quality gates and reject non-string finding severities without a traceback.
  - Gate review completion through both validators and exact downstream discovery before emitting final text. Detect identified notes-only reviews as incomplete and block stale fallback after newer incomplete/malformed results; preserve preliminary evidence and show blocked-first diagnostics instead of a normal verdict with a promotion disclaimer.
- Reject review dispatch preflight when the current launcher cannot supply the declared read-only/never child controls; keep authoritative post-run validation and existing role permissions unchanged.
- Assessed review validation:
  - Require stable schema-v2 assessed finding IDs/severities with exact count and notes/final-action coverage, plus separately declared operational blockers; retain historical schema-v1 reading.
  - Bind assessed review approval/minor recommendations to finding severity, require unique action-table identities, and enforce canonical final outcome wording that agrees with the structured recommendation.
  - Bind schema-v2 artifact paths to the run's final `result.json` through candidate promotion; reject blank/duplicate confidence gaps and missing, duplicate, or undeclared closures while retaining schema-v1 read compatibility.
- Parallel remediation route:
  - Separate unchanged-baseline command/output-boundary preflight from passing postimplementation verification in the production parallel remediation route, preserving exact-command approval and parent integration gates.
  - Load optional parallel lifecycle mechanics only when evaluating or executing that route; retain common obligations in the remediation entrypoint, with contract/calibration and independent followability coverage. This reduces ordinary-route instruction bytes; live token or latency savings are not established.

## 0.14.0

- Store assessed PR reviews under stable PR-number namespaces with monotonic numeric run indexes: collection starts in a timestamped temporary run until authoritative `pr.json` identifies the PR, then promotes the complete run to `.reports/codex/code-review/pr-<number>/run-<NNN>/` and uses that path for every later artifact. Keep local reviews timestamped, retain pre-identity failures as unavailable diagnostics, and preserve discovery of legacy flat review artifacts without migration.
- Add a self-contained canonical G0–G8 execution-flow schema with narrow boxed terminal nodes, true two-column gate cells with full-height separators and centered content, continuous connector geometry, center-aligned horizontal `✓ YES` / `✗ NO` forks, compact gate definitions, explicit terminal/join/derivation sub-gates, stop/re-plan/fail/accept endpoints, and absolute cross-references from the README plus Code Review, Implement, and Manage contracts. This documentation clarifies synchronization boundaries without enabling generic parallel writes and keeps snippet-included strict MkDocs builds resolvable.
- Parallel execution promotion:
  - Promote the code-remediate-local production route after native Linux and Windows lifecycle evidence, while keeping generic parallel writes disabled and every serial or parallel write bound to a frozen plan plus exact digest approval.
  - Promote Implement and Manage portable read-only routes through executable consumer-bound runtime matrices. Their installed preflight derives promotion from a closed allowlist, binds the exact consumer and write policies, validates any required exact-digest parent-write approval before dispatch and again before mutation, and requires a consumer-bound post-join runtime result; unbound generic evidence is promotion-ineligible. `auto` returns only concrete `parallel-read` for a promoted route and otherwise resolves safely to serial.
  - Make the GA default execution mode `auto` without allowing it, an environment value, a flag, or a child request to bypass consumer promotion, parent-serial mutation authority, canonical gates, or write approval.
- Add durable diagnostic-expiry enforcement: append path-free JSONL evidence to fixed `expiry-audit.jsonl` before eligible deletion and after outcomes, delete only the exact HMAC diagnostic, and retain unresolved diagnostics until resolution.
- Record matched live telemetry observations of `1.6091x` and `1.0791x` speedups with `1.0024x` and `0.9976x` token multipliers. Raw prompts and responses are not retained; the current host has no provider-enforced usage cap, so actual context may exceed pre-dispatch reservations and is reported as an overrun.

## 0.13.0

- Remediation tables:
  - Keep code-remediate scope choices attached to the complete visible selection ledger in one assistant message, and render grouped report/online source pointers with plain spaces instead of terminal-visible `<br>` tags.
  - Render remediation tables with compact ordered report file-and-line, report JSON-and-finding-ID, or online stable-ID pointers plus under-table symbols for longer summaries, resolutions, evidence, and next actions, while retaining complete source details in metadata and expanded ledger records.
- Make code-remediate source application and rollback compare Git clean-filtered object identities across integration and authoritative worktrees, while retaining raw source SHA-256 evidence and failing closed on unknown content. This preserves the known-state rollback gate when native Windows checkout filters represent the same Git content with CRLF bytes.
- Raise the installed-package lifecycle timeout from 60 to a bounded 180 seconds for native Windows Git setup, and test mode-only patch rejection from Git raw metadata without depending on host `chmod` or `core.filemode` support.
- Pin every third-party GitHub Action to an upstream-resolved full commit SHA with an adjacent readable version comment, and add a repository regression that rejects mutable, malformed, or comment-missing references without duplicating the reviewed mapping in shipped configuration.
- Parallel execution telemetry and token admission:
  - Add a hard parent-owned pre-dispatch token-admission gate with stable-prefix reservations, completed/active preservation, same-gate serial re-planning, and an explicit boundary that the current host cannot enforce actual per-child provider usage; bind current schema-v2 acceptance to exact-plan budgets while retaining an acceptance-blocked, promotion-ineligible reader for earlier schema-v2 evidence without token budgets.
  - Add compact retained wave proof with HMAC identity, strict field allowlisting, durable digests, observed token overruns, bounded diagnostic expiry, and unresolved-failure retention; document and test equal-gate per-skill rollback.
  - Accept current host terminal records whose whole-second endpoints and millisecond duration differ by less than one second while rejecting larger inconsistencies, and bind every joined child delivery to the authoritative parent collaboration path.
  - Add privacy-minimized telemetry helpers for HMAC identifiers, cumulative token accounting, explicit dispatch-to-final-join timing, and matched workload comparisons; never derive savings from child-duration proxies or retain prompts, messages, paths, credentials, or raw runtime identifiers.
- Portable read-only parallel execution:
  - Add explicit disabled portable read-only adoption declarations to `implement` and `manage`: define only future read-only evidence or inventory fan-out, require immutable freeze and complete join barriers, keep every mutation and canonical gate parent-serial, preserve equal-gate fallback, and block flags, environment values, `auto`, or natural-language requests from enabling the skills before native code-remediate lifecycle evidence, separate promotion, and per-consumer matrix acceptance. Add a failure-first contract test and document that no registry, scheduler, shared-runtime change, generic write path, or quality-gate concurrency is introduced.
  - Add an approval-bound generated-fixture worktree scaffold using a simple parent-authoritative handover: freeze exactly two disjoint packages at one clean source identity, create separate detached worktrees, join two completed child reports with concise summaries, exact changed paths, and canonical patch SHA-256, verify both reports against actual Git changes, derive and integrate patches in the parent, and record non-force cleanup evidence. Provide `create_completed_child_handover` so children hash the lifecycle's raw Git subprocess bytes instead of shell- or RTK-rendered diff output; normalize conventional string or path-like lifecycle-state paths at this boundary and reject unsupported objects with stable `PilotError`. Remove the obsolete fixture-history parser, dynamic validator import, timestamp reconstruction, and local reviewer wave attestation dependency while retaining authority rederivation, inherited `GIT_*` sanitization, retained-attempt fingerprints, portable path/alias/symlink checks, commit/index/untracked/delete/rename/mode/type rejection, deterministic integration, and failure retention. The record is operational evidence under parent authority rather than cryptographic host provenance; the generated-fixture route remains production-write ineligible and default-serial, while the code-remediate-local production lifecycle remains separately gated.
  - Document the complete parallel-execution architecture, including frozen split/freeze/manifest schemas, DAG and wave barriers, ownership and worktree isolation, approval allowlists, read/write promotion, authoritative joins, truthful overlap labels, serial fallback, retries, privacy-minimized telemetry, consumer gates, and rollback boundaries.
  - Add one installed-package-safe staged execution manifest validator that derives `parallel`, `independent-spawned`, and serial labels from recorded substantive intervals; validates serial stage barriers, joins, hashes, controls, bounded retries, cancellation, resource locks, Windows path aliases, and digest-approved parallel writes; rejects common credential material in context packs; and requires consumers to bind recorded observations to host evidence before making runtime-proof claims.
  - Bind the read-only pilot to the current parent spawn/start/result-delivery and child lineage/control/terminal/output rollout shapes, fail closed on drift or false overlap labels, and keep generic resolver parallel writes ineligible because its declared controls do not prove per-command enforcement; code-remediate-local uses a separate parent-authoritative lifecycle.
  - Promote only schema-v2 portable-read-restricted runtime evidence for non-sensitive read-only waves; bind task classification to the frozen parent plan and restricted network plus approval `never` to observed host records, scan context/output records for common secrets, leave filesystem credential isolation unverified, and keep host-isolated and generic resolver writes unavailable.
  - Add a shared execution-mode resolver for `--execution=serial|parallel-read|parallel-write|auto` with explicit flag over `CODEX_RIG_EXECUTION` over shipped-default precedence; staged releases remain serial by default, and no mode grants digest-bound write approval.
- `code-remediate-local` lifecycle:
  - Add the accepted code-remediate-local production lifecycle: bind an exact schema-v2 plan and approval to a clean source `HEAD`/tree, two to four disjoint buckets, context hashes, resource locks, detached worktrees outside the authoritative checkout, verification commands, rollback policy, and non-force cleanup; have children edit only owned paths without commits and return canonical terminal handovers; re-derive and lexically integrate patches in a separate worktree; apply one parent bundle only after exact preimage checks and durable reverse-patch storage; verify postimages; restore only known states; retain evidence and stop on ambiguity; and bind the completed schema-v2 lifecycle digest into the remediation result. Containment is parent-authoritative operational postcondition containment with `capability_sandbox_verified=false`, not per-child capability isolation, hostile-child security isolation, or a globally atomic source transaction. This local route leaves generic `write_parallel_promoted=false`, the shipped default `serial`, and makes no native or live completion claim.
  - Keep code-remediate plan, approval, state, patch, rollback, and lifecycle evidence in the authoritative repository's normal `.reports/codex/code-remediate/...` run directory, place plan-bound worktrees only under the external sibling root `.codex-rig-worktrees/<run-id>`, and expose the lifecycle through the thin argparse sequence `prepare`, `create-handover`, `join`, `collect`, `integrate`, `apply-source`, and `cleanup`; this is not a scheduler, registry, global promotion, or native/live proof.
  - Close the code-remediate lifecycle challenge boundary: bind a fixed new state basename and output names, actual context-pack paths and hashes rehashed at preparation and every authority transition, and the fixed `code-remediate-shared-quality-gates` reference; record integration as `structurally-verified` without executing arbitrary plan commands, leaving shared gates as executable result authority. Recompute rollback preimages and record `rollback-ambiguous` on unknown or unverifiable states; require the artifact validator to independently re-hash every child patch, forward source bundle, and rollback patch under the exact run root; and reject symlinked source, worktree, evidence, state, output, or patch path components. The boundary remains operational, not capability isolation, and makes no live/native completion claim.
  - Run the complete parallel-worktree lifecycle suite from the manifest-declared installed package in the existing Linux, macOS, and native Windows full-test matrix. Require green native Linux and Windows runner evidence before promoting the code-remediate-local production route; CI configuration and a successful local macOS proof are not substitutes.
  - Require every production-write child context to name exact no-cache/no-output verification commands that preserve the zero ignored/untracked handover invariant; never delete generated verification output to manufacture a clean handover, and keep buckets parent-owned or sequential when a required check cannot satisfy the boundary.
  - Preflight every exact production-write child verification command in a disposable clean worktree containing the planned postimages before hashing the plan; freeze only byte-identical passing command text, and require a new digest and approval after any command change.
- Advance new code-review specialist artifacts to schema 3 with packaged role-card hashes, unique context/output paths, strict trigger reasons, explicit Sol-selection provenance, and shared runtime evidence; retain schema 2 only for bounded historical reads.
- Reject assessed PR handoffs whose compact snapshot omits or replaces the `Suggestion` row, and bind its `approve`, `minor changes`, `needs work`, `reject`, or `not aligned` value to the validated structured review decision.

## 0.12.1

- Allow bare pull-request remediation targets to collect current online PR items and a verified local checkout without requiring a prior assessed review artifact; explicit `+review`, report aliases, and report paths retain report-plus-online intake.
- Recover newer same-session `code-review` candidates for `+review` only after review-specific and shared validation, preserving exact validator failures and preventing stale-report fallback; preflight specialist manifest attempt cardinality before candidate creation.
- Make Claude/Codex selection affect only host scope: Codex sync now removes managed plugins before reinstalling by default, always refreshes the marketplace by upgrading Git registrations or replacing non-Git registrations with the canonical Git source, and treats `--no-clean` only as the uninstall opt-out.

## 0.12.0

- Final-handoff renderer:
  - Add a deterministic post-gate final-handoff renderer and validator for all 13 artifact workflows, with exact per-skill table schemas, complete source coverage, gate/confidence reconciliation, remaining-owner actions, caller-controlled exact output, and digest-bound final bytes.
  - Render final-handoff section and table labels as compact portable Markdown bold text; omit heading syntax and ANSI color so terminal, saved-Markdown, and log output remain consistent.
  - Keep commit verification sections concise and change-specific; omit exploratory, repeated, superseded, diagnostic, and unrelated gate history while retaining final acceptance evidence.
  - Make new result candidates schema v2 and block promotion when final-handoff files, digests, branches, workflow rows, remediation provenance, review terminal rules, or rendered bytes disagree; retain read compatibility for historical schema-v1 results.
  - Migrate every workflow result template, skill output contract, shared lifecycle document, calibration helper roster/selftest, package metadata, and acceptance test to the executable handoff lifecycle; retain `agent-shims` as the explicit non-artifact manager exception and disclose that chat transport itself has no host transcript hook.

## 0.11.0

- Centralize generic final-chat and network-approval mechanics in their existing shared contracts while every skill retains its outcome vocabulary, exact result schema, terminal branches, five operation-specific approval values, and recovery exceptions.
- Dispatch approved independent specialist workstreams in one wave only after routes and immutable narrow context packs are fixed; join every handoff before parent acceptance, preserve serial fallback with equal gates, and forbid a second wave, added fan-out, overlapping ownership, approval bypass, or premature dependent work.
- Add regression and behavioral-calibration coverage for the bounded specialist wave and shared network-contract ownership, retain review/remediation scope and exact-plan approval boundaries, and document the whole-plugin efficiency contract.

## 0.10.1

- Restructure dense README policy, sync, PR workflow, and verification passages into labeled lists, a comparison table, and explicit safety blockquotes while preserving commands, caveats, and remote-mutation boundaries.
- Reformat the code-review and code-remediation approval, evidence, fallback, failure, findings-intake, and specialist-routing contracts into atomic steps with concise workflow headings; retain validator-facing literals, retry limits, and workflow behavior.

## 0.10.0

- Standardize every workflow and the agent-shim lifecycle helper's final chat as an outcome-first, structured handoff with skill-specific result tables, exact verification, remaining obligations, prioritized recommendations/next steps, confidence limits, and supplemental artifact links.
- Code remediation:
  - Make code-remediation work buckets mechanically bounded and complete: at most five selected items per bucket, one agent scope for five or fewer items, exact non-overlapping ownership, supported role/context evidence, no one-specialist-per-finding fan-out, and explicit plan-digest-bound approval before useful parallel execution.
  - Reconcile the durable code-remediation table against an ordered per-item machine ledger so aggregate counts cannot conceal an omitted or changed disposition; grouped duplicates retain every `report|online` source ID, location, complete body, and evidence path in both durable and final-chat tables.
  - Give each code-remediation interaction one rendering owner: visible scope and work-plan messages contain context only, while the selection or approval control exclusively presents its question and choices; runtimes without controls use one plain-text fallback instead of both channels.
  - Add regression and behavioral-calibration coverage for duplicate scope-selection and parallel-approval prompts.
  - Add focused artifact-validator, output-contract, behavioral-calibration, and package-contract coverage for the new reporting, source provenance, and batching behavior.

## 0.9.2

- Keep ordinary Claude synchronization from invoking Bridge's newly state-capable setup skill or supplying an approval token; other managed plugins retain their existing headless setup dispatch, and executable regression coverage pins the separation.

## 0.9.1

- Audit value-per-token axis:
  - Add a recurring `audit` value-per-token axis with matched cost measurement, loaded-reference accounting, obligation mapping, deterministic and paired-live value guards, adversarial review, and fail-closed acceptance when evidence or material savings are missing.
  - Validate the existing audit ledger plus the new prompt-efficiency artifact, calibrate four overcompression/cost-evidence failure modes, and make specialist-policy loading explicit only on triggered non-PR paths.
  - Artifact validation now fails closed for audit run directories missing `audit-ledger.md` or `prompt-efficiency.md` with their named sections; run directories produced before this release no longer re-validate.
- Package-manifest generation excludes runtime `.reports/` artifacts, so a local calibration run followed by a manifest refresh can no longer sweep machine-local report paths into the tracked manifest.
- Deduplicate run-directory boilerplate against the existing helper contract without changing literal commands, artifact paths, PR terminal workflows, or fail-fast vocabularies.
- Separate detailed pre-briefs from compact runtime reasons for every intentional approval request: ask only about the outcome or material effect, never duplicate command syntax or detailed context, use only short categorical safe prefixes when justified, and omit persistent prefixes for one-time or high-risk commands. Multiline commits apply the rule with a reviewed private temporary message file and `rtk git commit --cleanup=verbatim -F <file>`.
- Run Bridge's installed free static doctor during Codex sync, failing closed when the MCP `python` launcher is older than 3.10 or the Claude CLI help contract is incompatible; never invoke a model, authenticate, or treat the check as per-session MCP inventory proof.

## 0.9.0

- Replace the legacy external Claude Codex plugin lifecycle with the managed `bridge` plugin, including install, enabled-version verification, teardown, one-time setup dispatch from its `claude-skills/setup/SKILL.md` entrypoint, and success-gated cleanup of the retired plugin.

## 0.8.3

- Update the live Codemap-py consumer reference to the `codemap-py.integration.v2` managed-block body protocol and `integrate audit` command. The separate structural-context adapter remains `codemap-py.integration.v1`.

## 0.8.2

- Add a compact, artifact-refreshed PR snapshot to every assessed `code-review` PR report and chat handoff: number/link, author, GitHub check state, verified-intent type, and mapped merge suggestion. The collector now retains `statusCheckRollup`; unavailable check evidence remains explicit rather than being presented as passing.
- Specify that `code-review` routing evidence and triggered-role reasons must be non-empty JSON string arrays, preventing valid-looking string values from failing artifact validation and stranding a review as `result.candidate.json`.

## 0.8.1

- kaggle skill: add a mechanical scan step for bare `#`/`##`/... heading-spacer lines inside `# %% [markdown]` cells (style-rules.md rule 08) — prose compliance alone proved insufficient in practice.

## 0.8.0

- Rename the `develop` workflow to `implement` and `analyse` to `change-analysis` across skill identities, invocation names, artifact namespaces, routing, calibration, package metadata, and documentation. This release intentionally provides no aliases or compatibility paths for the former names.
- Apply one canonical five-field approval brief to every shipped networked shell-CLI boundary; denial stops the current tool call without running the external command, equivalent reprompt, or broader fallback, requires a new user message to continue, and keeps separate capabilities as separate approvals.
- Add a fail-closed, standard-library-only local reviewer wave denial transcript validator and focused protocol tests covering callback correlation, exact request/lifecycle command identity, declined primary terminal states, no output or fallback execution, fresh-turn recovery, and atomic success or bounded sanitized failure evidence only after the process cleanup attempt, without contacting a host or network service. A separately authorized live matrix runs text-only and installed-skill-input controls before denial, requires isolated non-overlapping roots plus one independently recorded full-package manifest digest across every row, verifies every declared payload before launch, stops on the first failure, and retains only sorted allowlisted error categories, the first specific category, whether any retry occurred, and the final retry state. Prior Codex-home use remains an explicit operator precondition because the probe cannot infer it safely from contents.
- Add an installed-package-safe acceptance gate that copies only manifest-declared payload into a disposable cache and runs explicit package-safe tests without source-checkout context; the complete suite exercises these gates across Linux, macOS, and Windows with Python 3.10–3.13, while live local reviewer wave candidate binding remains a separately authorized manual probe and does not claim desktop-UI equivalence.

## 0.7.6

- Skip Git-only `codex plugin marketplace upgrade` for an existing local marketplace, then reconcile the managed plugin set from that configured local snapshot. Git marketplace refresh behavior is unchanged.

## 0.7.5

- Windows calibration:
  - Spawn every shared calibration helper through the running Python interpreter instead of executing the `.py` file directly, so the offline harness runs on Windows: `CreateProcess` cannot execute a script by shebang, and the write-result, find-review-report, and validate-artifacts selftests aborted the whole run with `OSError: [WinError 193]` before any result artifact was written.
  - Bind a fixture gate command that starts with a bare `python` or `python3` token to the interpreter already running the calibration, removing the dependency on a `python3` entry in the child process PATH.
  - Point the Windows spelling of the isolated harness home at the same temporary directory as `HOME`. `ntpath.expanduser` reads `USERPROFILE`, then `HOMEDRIVE` plus `HOMEPATH`, and never `HOME`, so `env -i` left `~` unresolvable and the code-review validator's `--help` exited non-zero on `Path.home()` alone; without the isolated spelling a helper expanding `~` would have reached the real user profile instead.
  - Resolve the code-review validator's Codex-home fallback only when `CODEX_HOME` is unset, matching the sync and role-manager helpers. The argparse default previously called `Path.home()` on every invocation, including those that supplied the variable.
  - Two Windows gaps stay open and are deliberately out of this change. The paid live A/B gate runner still splits a bare `python3` token and terminates through `os.killpg`, both POSIX-only; that path is blocked in CI and unreachable offline. The offline harness writes its command blockers as extensionless shell scripts, which `CreateProcess` skips, so on Windows the harness isolates by empty credentials rather than by blocked commands.
- Structural-context artifacts:
  - Record which index file answered each structural-context query, and report a disagreement between that path and the one the health probe resolved as evidence in the artifact rather than reconciling it. A run whose answers were complete and fresh keeps its `available` status; both paths are retained so the disagreement is diagnosable. A Codemap that reports no path yields `null` and no claim, so an older provider still works. Structural-context artifacts are now schema version 3.
  - Report an honest structural-context status when no `--target` is supplied: a standard category batch now omits its target-requiring queries instead of failing them, so a targetless `analysis` or `develop` probe can reach `available` rather than always reporting `degraded`. A category whose every query requires a target keeps its bounded error, and an explicit `--query-kind` fact route still degrades on a missing or malformed target.
  - Compose coexisting structural-context caveats into the single new status `stale+degraded` instead of letting a stale index mask a coverage gap; `stale` and `degraded` keep their existing meanings when only one condition holds, and per-query completeness flags are unchanged.
  - Record each skill's Codemap route selection in the contract so the default category batch reads as a deliberate per-workflow choice, and pin that record against the skills themselves with a drift test.

## 0.7.4

- Accept canonical `Review Findings and Merge Blocks` sections by using regex control sequences as regex tokens instead of matching their backslash spellings literally.
- Derive mechanical review tier and evidence through one shipped routing helper shared by the code-review producer and validator, eliminating model-authored file/line arithmetic drift.
- Network approval:
  - Keep shell network access blocked by default while requiring scoped external-network approval for the complete command owning every intentional `gh` or `kaggle` call, GitHub collector fetch/HTTPS path, Codex Git marketplace add/upgrade, and paid live `codex exec` calibration.
  - Keep missing Kaggle CLI installation and authentication user-owned: Codex Rig reports the prerequisite and never runs or authorizes an installer.
  - Require the complete PR collector command to own approval for its nested GitHub CLI, HTTPS fallback, checkout, and Git fetch traffic instead of approving a standalone `gh` command.
  - Retry one agent-caused, pre-approval sandbox-shaped `github-network` collection failure through the runtime approval mechanism before reporting review or remediation evidence unavailable; a user denial always stops the turn and forbids that retry.

## 0.7.3

- Require abstractions to reduce reader-visible concepts, keep ordinary Python imports at module scope, and prefer concrete fixture state plus ordinary helpers over nested fixture factories or meaningless aliases.
- Calibrate nested fixture builders, redundant fixture aliases, unjustified local imports, and incomplete helper extractions that hide scenario inputs or leave sibling behavior duplicated.
- Keep Terra as the normal parent/session and require explicit user selection before either Sol-pinned architecture or security role runs; Sol passes are bounded read-only advisories that return evidence and final acceptance to Terra.

## 0.7.2

- Add `$code-remediate review` for current-session report-mode remediation: reuse the latest assessed `code-review` artifact without refreshing PR evidence or online comments, and fail closed when that artifact is unavailable.
- Add an evidence-backed PR `close` gate before detailed code review, with eight explicit reason codes, false-positive safeguards, blocking-default guidance, validator-enforced terminal artifacts, and remediation rejection for closed results.
- Require every proposed or created Codex commit to include complete `Changes`, `Impact`, `Verification`, and `Residual limits` sections so the commit itself preserves behavioral scope, concrete effects, executed evidence, and remaining uncertainty.
- Restore calibration coverage for the shipped escalation-ledger CLI by registering it in the shared helper self-test roster and restoring its executable package mode.

## 0.7.1

- Public HTTPS PR metadata fallback:
  - Add a bounded public HTTPS PR metadata fallback through the allowlisted, read-only `github_read.py` boundary for `github-network`, `github-auth`, `github-rate-limit`, and `command-timeout` failures; raw GitHub CLI stderr remains unpersisted and terminal diagnostics may include a safe `failure_reason` enum.
  - Distinguish GitHub GraphQL object-resolution failures from DNS errors, and recover an available system CA bundle when Python's default HTTPS trust store is empty.
  - Require canonical PR URLs to match a configured GitHub remote and numeric targets to resolve to one distinct configured GitHub repository identity; ambiguous, unsafe, permission, not-found, and unclassified cases remain fail-closed.
  - Normalize limited public PR metadata, verify the `refs/pull/<number>/head` detached checkout and local diff, and list unavailable evidence in `online-review-summary.json` while preserving private-PR and open-only merge/remediation constraints.
  - Require review/remediation online triage and action evidence to list sorted fallback evidence IDs, add the exact public-fallback confidence gap, and cap final confidence at `0.89`.

## 0.7.0

- Add task-neutral adaptive Codemap routing to the shared structural-context adapter: localized edits can record a zero-query `skip`, one unresolved structural fact selects one compact query, and broad or unknown scope retains the legacy `standard` batch.
- Persist `query_kind` and `artifact_schema_version: 2` while retaining the provider protocol `codemap-py.integration.v1`; add truthful `skipped` status and explicit target normalization rules.
- Keep Codemap optional and persist each decision once so specialist passes consume one artifact without re-querying.

## 0.6.1

- `kaggle` CLI grounding:
  - Ground the `kaggle` workflow through the authenticated Kaggle CLI: probe availability and credentials separately from rules acceptance, then read the real file listing, leaderboard range, and sample submission instead of a login-walled competition page.
  - Rank CLI evidence above the fetched page for file names, data schema, and submission format while the page stays authoritative for problem narrative and metric definition.
  - Suggest user-owned CLI installation and token setup instead of failing when the CLI is absent or unauthorized, and record degraded grounding as a residual limit.
  - Fail any run that downloads a full competition or dataset archive without first listing file sizes and asking.

## 0.6.0

- Stall detection and escalation:
  - Detect two consecutive work cycles with no material progress and require a ledger rather than subjective model-stall judgments.
  - Escalate after three evidence-backed attempts when they still leave one closure condition unmet, so incremental progress cannot conceal an unresolved task.
  - Escalate once for higher-capability advice under existing model/authority boundaries, permit one bounded recovery action, then stop for a user decision when progress still does not occur.
  - Keep advisory escalation distinct from repeated-obstacle handling: it never resets recurrence counts, bypasses root-cause evidence, transfers acceptance authority, or routes bounded support to Sol.
  - Persist and validate the bounded escalation ledger before any post-trigger cycle; reject incomplete state, repeated retries, and unsuccessful recovery without a human handoff.
  - Require an observed read-only sandbox and no state changes for advice-only routing; unverified or unavailable routes now hand off directly to the user.
  - Calibrate advisory escalation, post-escalation user handoff, user-directed material progress, and advisor-route safety with scored fixture observations.

## 0.5.1

- PR collection:
  - Classify a refreshed target branch as `advanced` when the PR-recorded base remains its ancestor, then continue reviewing the exact verified PR head; only genuine target divergence remains a collection failure.
  - Validate the same ancestry evidence in code-review and PR code-remediation artifacts so target advancement is operational context, never a PR finding or false merge blocker.
  - Restore the intended PR evidence hierarchy: retain PR title/body and current-attempt diagnostics, use numbered fork-aware checkout or exact-HEAD reuse, and derive the authoritative review patch from the verified local checkout.
  - Degrade unavailable GraphQL review-thread resolution status to explicit empty artifacts plus a confidence gap instead of aborting source review; keep core identity, target, checkout, and local-diff failures terminal.
  - Report terminal collection failures as plain process diagnostic/recovery/evidence prose with source findings not assessed and no merge decision; forbid all Markdown tables so integration failures cannot look like PR issues.

## 0.5.0

- `shared/github_read.py` boundary:
  - Add `shared/github_read.py` as the plugin-wide GitHub data boundary: authenticated `gh` is primary; only audited built-in view groups (`gist`, `issue`, `pr`, `project`, `release`, `repo`, `ruleset`, `run`, `workflow`) are permitted; REST API calls are GET-only; and GraphQL accepts queries but rejects mutations.
  - Route PR collection through that shared boundary while retaining `gh pr diff` and local-only `gh pr checkout` for PR workflow completeness.
  - Add a last-resort unauthenticated `urllib` GET fallback restricted to public `https://api.github.com/repos/...` resources; it never reads tokens/keychain state and private-only evidence still fails closed.
  - Keep GitHub CLI diagnostics credential-opaque: never run `gh auth` or persist CLI stdout/stderr on failure; artifacts retain only command label, failure class, and exit code.
- Clear prior collector evidence and terminal failure markers before each retry so attempts never mix source evidence; keep rate-limit recovery user-timed because opaque artifacts intentionally retain no server interval.
- Unavailable and closed PR reviews:
  - Report failed PR collection as `PR Review Availability: unavailable`, with no source finding or merge decision, rather than misclassifying an unperformed review as `needs-more-work`.
  - Make the unavailable-result writer omit normal recommendations and follow-up fields, preserve conservative `checkout-state.json` evidence when a local checkout command fails, and validate that end-to-end artifact branch.
  - Keep assessed merge-review and remediation strictly open-PR-only: an advanced or diverged base remains fail-closed for open PRs, while merged or closed PRs may be collected only as raw diagnostic evidence through GitHub's pull ref, exact SHA verification, and detached local checkout.
- Bound production `gh` command memory use with spooled output buffers, reject oversized responses before exposing them to callers, and keep calibration fixtures aligned with the stricter result and PR-identity contracts.
- Keep Codex Git marketplace add/upgrade as its explicit non-`gh` lifecycle exception because it refreshes the snapshot used to manage local Codex plugins.

## 0.4.8

- Require every `code-review` `needs-more-work` result to include a validated `Review Findings and Merge Blocks` table with the affected area, exact pre-merge change, evidence, and actionable status; reproduce that table in the final review summary.
- Require the same table when PR evidence collection fails before source review, while explicitly marking source findings as not assessed rather than inventing a code finding.
- Require the table for every non-`accept-as-is` PR decision, including minor changes, rejection, and not-aligned outcomes; each row names a finding or operational blocker.

## 0.4.7

- Make repository Codex sync install, verify, and remove Codemap alongside Codex Rig while keeping Codex Rig as the sole owner of the managed global instructions block.

## 0.4.6

- Require evidence-based model-difficulty routing: use Luna only for bounded support, Terra for behavior and executable verification, and Sol only for architecture or security; record concrete escalation or de-escalation evidence and never route on cost alone.

## 0.4.5

- Replace bare option strings with named `(str, Enum)` types: `SyncAction` in `sync_codex.py`, and `ResultStatus`, `ClosureStatus`, and `RecoveryStatus` in `write-result.py`. `argparse` now derives `choices=` from the enum instead of repeating the literals, so the CLI surface and the accepted values cannot drift apart. Accepted CLI values and emitted output are unchanged.

## 0.4.4

- Prefer maintained standard-library, native-platform, and already-installed package functionality over duplicating custom code; reject complexity justified only by hypothetical future states, risks, scale, reuse, or edge cases; preserve trust-boundary, data-loss, security, accessibility, and explicit-contract safeguards; record a deliberately bounded simplification's present ceiling and observable revisit trigger.
- Require descriptive user-facing commit handoffs with each hash and title, behavioral impact, affected surfaces, exact verification evidence, residual limits, and the rationale for multiple-commit boundaries.

## 0.4.3

- Keep compact `investigate` and `sync` routing descriptions aligned with the offline calibration contract.

## 0.4.2

- Name the review, test, and toolchain owners in the `oss-shepherd` role card and state that its handover drafts stay advisory text rather than applied changes.
- Record in `shared/native-skill-contract.md` that `agent-shims` is absent from the calibration skill roster, so required-section, `result-template.json`, and canonical result-artifact checks do not run against it.
- Assert manifest identity relationally in `test_installed_cache_scaffold.py` — both shipped manifests must agree and the release must appear in this file — instead of pinning a version literal that broke on every bump.

## 0.4.1

- Require root-cause investigation when the same or plausibly shared obstacle occurs a second time, even when its surface symptom changes.
- Stop after a third occurrence and ask the human with attempted actions, current hypotheses and evidence, and a concise description of the recurring obstacle.
- Enforce recurrence-policy references only at recurrence-owning workflows (`develop`, `code-remediate`, `investigate`, and `delegation-lead`) with calibrated behavioral cases.

## 0.4.0

- Add optional codemap-py structural-context integration: `shared/codemap_adapter.py` probes the public `codemap-py doctor --json`/`query` CLI once per decision point in `analyse`, `audit`, `code-review`, `code-remediate`, `develop`, `investigate`, `optimize`, `release`, and `research`, and persists the result to the run artifact instead of re-querying per specialist.
- Document the `codemap-py.integration.v1` protocol, named status vocabulary (`available`/`absent`/`stale`/`incompatible`/`degraded`), category-to-query map, and the five not-applicable skills (`manage`, `sync`, `agent-shims`, `calibrate`, `kaggle`) in `shared/codemap-contract.md`.
- Keep the integration symmetric and optional: Codex Rig never imports `codemap_py` or requires it installed; absence/incompatibility falls back to normal bounded file inspection.

## 0.3.0

- Add native Windows package verification, read-only shim diagnostics, SessionStart execution, and explicit CI acceptance.
- Replace Bash-only workflow execution with canonical Python diff, PR, gate, run-directory, and Codex sync entrypoints; remove redundant POSIX compatibility wrappers.
- Preserve exact POSIX mode enforcement and authenticated shim cleanup while treating modes and shim mutation as explicitly not applicable on Windows.
- Freeze the audited Windows skip surface and reject private Windows user-profile paths from published package bytes.
- Keep extensionless package identity files LF-stable and resolve validated Windows batch launchers during Codex sync.

## 0.2.4

- Accept protected current-user Codex agent directories without changing their permissions, while keeping lifecycle state private.
- Align executable validation with the package-wide 512 MiB bound and report exact failed invariants.
- Make SessionStart and `agent-shims` diagnostics explain the first cause, confirm zero writes, and provide safe next steps.

## 0.2.3

- Add intent-first target-merge conflict resolution to PR remediation, with explicit merge-commit authorization and fail-closed completion evidence.
- Add scoped `sync.sh clear` teardown for Claude and Codex plugins plus authenticated removal of the managed global-instructions block.
- Keep package identity, release documentation, and acceptance checks synchronized with the plugin version.

## 0.2.2

- Make Codex Rig the canonical source for workflows, role cards, lifecycle contracts, calibration, and public product documentation.
- Document exact blank-agent role injection, inline fallback, model-control limits, lifecycle behavior, and lessons learned from the original named-agent design.
- Replace repository-to-home `.codex` copying with public GitHub plugin installation.
- Follow the GitHub default branch by default while retaining an optional immutable release-tag pin.
- Ship generic Codex guidance as inert `assets/AGENTS.md`; repository sync installs or updates its backup-protected managed block by default whenever Codex scope is active, with `--no-codex-global-agents` opt-out. Direct plugin installation and Claude-only sync leave global and project instructions untouched.
- Require exact, explicit authorization before any amend, rebase, reset, squash, fixup, or equivalent history rewrite.

## 0.2.1

- Package 13 Codex-native workflow skills, one experimental shim manager, and 15 canonical specialist role cards.
- Support parallel blank-agent role-card injection with inline fallback when spawning is unavailable.
- Preserve transactional, exact-approval diagnosis and cleanup for prior thin user-agent shims on supported POSIX local filesystems; block new installation until runtime selection is verifiable.
- Add a trust-gated, read-only SessionStart shim-health diagnostic.
- Keep MCP and native plugin-bundled agent registration out of scope.

Known limit: standalone shim installation proves ownership and link integrity, not selection by the active collaboration interface. Runtimes without an explicit custom-agent selector use blank-agent role injection.

## 0.2.0

> Historical development builds: `0.2.0+codex.20260718221820`, `0.2.0+codex.20260718223537`, and `0.2.0+codex.20260719085017`.

- Add the `agent-shims` manager for whole-roster diagnosis, status, installation, removal, and interrupted-transaction recovery, with exact-digest approval for mutations and fresh-session guidance. This describes the historical lifecycle; version 0.2.1 subsequently blocked new shim installation pending runtime-selection verification.
- Add an optional read-only SessionStart shim-health diagnostic for startup and resume, separate from installation and lifecycle authorization.
- Document public GitHub installation and guarded update/uninstall recovery; add installed-package, process-death recovery, and platform-boundary acceptance checks while retaining the then-POSIX-only shim-management limit.

## 0.1.0

- Establish the Apache-2.0 Codex plugin package, deterministic inventory, portable workflows, and canonical role cards.
- Define the thin-shim safety contract, authenticated installed state, and reversible transaction foundation.
- Introduce role-card fallback routing while native custom-agent selection remained unverified.
