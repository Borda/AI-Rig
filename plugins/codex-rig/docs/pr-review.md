# Codex Rig — PR review to remediation

[📖 Codex Rig README](../README.md)

The review-to-remediation flow for a pull request: sequence, handoffs and final status counts. It's a good first workflow to try on a PR you already know well, so you can judge the findings against your own read.

## 🗺️ PR review-to-remediation

### Queue several PRs

Give one skill a list of PRs from the same configured repository. Put the numbers or canonical PR URLs first and the flags after them.

```text
$codex-rig:code-review 31 32 44 --reply --batch 2 --unattended
$codex-rig:code-remediate 31 32 44 +review --worktree --resolve-all --batch 2 --unattended --approve-push
$codex-rig:code-remediate 31 +review --worktree --resolve-all --commit by-topic
$codex-rig:code-remediate --resume-batch <batch-id>
```

- `--batch N` limits active PRs. The initial pilot runs up to two, with fewer when the host must reserve reviewer capacity or cannot isolate workers. Duplicate targets run once. A freed slot goes to the next independent PR. Shared head branches and stacked PRs can wait for an earlier push.
- `--unattended` parks jobs that need a choice and continues independent work. The host can still require an immediate approval. Resume with the same skill and the returned batch ID in the original checkout. Leave targets and flags off the resume request.
- `--prior-review resume|fresh|ask` chooses how to handle a matching standalone review. Unattended runs reuse valid evidence and refresh stale inputs. A joined review stays with its remediation and never drafts a reply.
- Standalone `--reply` prepares a local review draft. A finding with one verified changed line gets an inline comment. Other findings go in the body. Review the draft yourself before posting. Codex does not send new GitHub reviews.
- Batched and unattended remediation require `--worktree`. `--resolve-all` selects eligible findings and suggestions in one pass. Without it, scope can still require a decision.
- `--commit` accepts `all-at-once`, `by-topic`, `per-finding`, `ask` or `leave-unstaged`. Unattended runs group verified fixes by topic within each PR. Separate commits require independent files and changes. Missing authority or incomplete verification keeps finding edits local.
- `--approve-push` queues a separate approval for each eligible worktree tip once local jobs drain. It conflicts with `ask` and `leave-unstaged`. Each push still needs your approval for the exact commit and destination plus one-time runtime approval. Unattended runs without this flag finish locally.

The [queue protocol](../shared/pr-queue.md) describes the saved checkpoints and recovery steps. The ordinary single-PR defaults below apply outside these options.

### Code Review

| At a glance |  |
| -- | -- |
| Invocation | `$codex-rig:code-review #123` |
| Produces | `.reports/codex/code-review/pr-<number>/run-<NNN>/` |
| Verdict scale | Source ratings 1 to 5, never averaged |

Reviews assess material improvement claims against revision-bound tests or measurements:

- Supplied evidence is distinguished from independent reproduction.
- Unresolved shared-hardware noise is treated as inconclusive rather than proof of a gain or regression.

**Execution architecture** — animated diagram of fans, joins and gates.

![$codex-rig:code-review execution architecture: fans, joins and gates (animated)](../assets/images/code-review-arch.svg)

#### Entry and intake

- Reviews and PR remediations that share a Git common directory wait their turn before writing evidence or preparing worktrees.
  - A queued run keeps one cancellable acquisition open and reports changes to the blocking claim.
  - Separate repositories can review concurrently.
  - Reviewing a fork’s source in its verified detached worktree requires no contributor-execution approval.
  - The execution safeguards apply when a command loads or runs contributed code.
  - Worktree-bound gates keep coverage data and pytest, Ruff and mypy caches with the gate logs.
- **Entry and resume:** When a standalone review finds matching retained work, choose **Resume last** or **Start fresh** before another run is allocated, including across sessions.
  - PRs retain their canonical URL at allocation.
  - Local reviews match the checkout, revision and selected files.
  - With no prior match it starts immediately.
  - Resume continues the remaining checks and delivers the standard gate and findings tables.
  - Explicit resume continues supported historical manifest schemas 3–9; schema-2 manifest runs rerun Code Review.
  - Completed reuse reruns validation and returns the full summary table and findings with its recorded revision and limits.
  - An explicit re-review or request to check new feedback collects the current GitHub discussion even at the same commit, then delivers the standard review tables.
- **Intake:** `$codex-rig:code-review #123` collects contributor intent from PR title/body, comments/reviews, target-branch evidence, exact local PR head, and locally derived diff before producing a structured review artifact.
  - Collection starts in an atomically allocated run named with a timestamp, PR number and random suffix; local review runs include a portable branch slug and digest instead.
  - Same-target runs retain separate random suffixes; after authoritative `pr.json` succeeds it is promoted to `.reports/codex/code-review/pr-<number>/run-<NNN>/`, and that printed path owns every later artifact.
- **Close advice:** after collection it may emit an evidence-backed terminal `close` decision for one of `FALSE_GOAL`, `BREAKING_CONDUCT`, `WRONG_SCOPE`, `WRONG_PROVENANCE`, `DUPLICATE`, `UNADDRESSED_REVERT`, `SPAM`, or `ARCHITECTURE_VIOLATION`.
  - The results table recommends **Reject** for every reason, with the reason code and reviewed commit.
  - A confirmed duplicate also gets a maintainer action linking the earlier work and explaining what it covers; the rationale states any material difference.
  - Only an unavailable review reports **Merge decision | Not made**.
  - Ambiguous evidence always continues to detailed review, and the decision never closes, comments on, merges, or otherwise mutates GitHub.

#### Checkout, routing and execution

- **Checkout:** review creates a detached worktree at the exact PR head and leaves the invoking branch, index, and tracked files untouched.
  - After a completed PR review, the workflow removes the clean worktree it created and keeps the report for later remediation.
  - A small repository-local Git ref records the fingerprints of the validated evidence so later intake can verify it after the worktree is gone.
  - A paused review, a reused worktree or a worktree with local files stays available at its recorded path.
  - Local working-tree/path reviews use an isolated mirror of changed source.
  - Worktrees separate caller edits but do not enforce immutability.
- **Local branch scope:** a working-tree review covers every commit of the current branch since its merge base with the default branch, plus staged, unstaged and untracked changes, with or without a separate worktree.
  - The default branch is the first found among remotes `upstream`, `origin` and the rest by name (each one's `HEAD`, then `init.defaultBranch`, `main`, `master`), then local branches of those names.
  - The review names the compared branch and range in its Commit row.
  - With nothing ahead it reviews uncommitted changes as before; with no default branch it does the same and says so.
  - A default branch that shares no history with `HEAD`, or a Git query that cannot answer, stops the review with the reason.
  - Path reviews still compare `HEAD`.
- **Routing:**
  - It prefers independent QA/challenge passes for broad or high-risk diffs and conditionally triggers CI, docs, data, performance, research, or web evidence.
  - Security-sensitive paths raise the review tier.
  - Architecture and security advisory passes require explicit user selection.
  - Assessed reviews of changed production Python require `sw-engineer` as primary source reviewer.
  - A documented parent-serial substitute may continue review but is not independent.
  - An expressly user-required independent pass remains unmet and withholds completion unless explicitly waived.
  - Waivers never cover source identity, evidence integrity, truthful checks or artifact gates.
- **Execution:** new native runs use `skills/code-review/review_prepare.py` to freeze source identity, role cards, `review-briefs.json` and path assignments.
  - They then dispatch one direct task per routed specialist, whose spawn message is a short, digest-bound pointer to the frozen task file.
  - The specialist reads assigned source with ordinary read-only tools.
  - The generated pointer tells the child how to make its first read available for validation.
    - For opaque spawn recording of a pointer dispatch, direct validation binds the delivery to the child's audited first read of the complete frozen task, including Windows line endings.
    - The read proves what the child received.
    - Any additional directives in the opaque spawn message remain unverified.
    - A run whose task, or longest possible retry, the pointer could not deliver whole is issued inline instead and is accepted only when the host records the spawn message as the plaintext frozen task; an opaque record of an inline run cannot show the task's content and is rejected.
    - When resuming a direct run stopped by an older validator, reassemble the original reviewer receipts with the bundled helper before choosing a fallback.
    - If proof remains unavailable, use parent inspection for eligible local reviews or the audited paged route for independent coverage.
    - Keep valid source and checks when recovering a rejected wave.
    - Risk promotion above the mechanical tier cites a concrete consequence separately from specialist triggers.
  - `review_prepare.py` owns generated `specialists/<role>-context.md` files, and `review_batches.py` prepares batch inputs for paged or explicitly batched review.
  - Instruction-bounded review does not prove enforced isolation.
- **Parallelism:** at most four child slots are allocated at once; all roles join before assembly or a dependent wave.

#### Verdicts and checks

- **Verdicts:** source ratings are never averaged into the final verdict. The ratings are:

  | Rating | Meaning |
  | -- | -- |
  | 1 | Approve |
  | 2 | Minor changes |
  | 3 | Major revision |
  | 4 | Insufficient, but a good initiative |
  | 5 | Block |

  - A retained unverified concern does not automatically suppress a defensible source judgment: publish the qualified judgment with its rationale, blocked verification and open follow-up; reserve no source judgment for genuinely undecidable source assessment.
  - Minor changes includes bounded correctness and test fixes; Major revision requires finding-linked material impact or substantial repair scope.
  - Reconcile the final recommendation with remaining findings rather than escalating every correctness issue.
  - Documentation-only corrections and missing or additional tests normally remain Minor unless concrete material consequences or a substantially incomplete required deliverable justify more; missing tests alone do not establish a production bug.
  - These factors inform one combined judgment: high-impact findings can control the verdict and are never diluted by minor items.
  - Use the strongest confirmed consequence as the baseline, account for proven joint effects, and keep severity, source disposition and verification separate.
  - Missing tests no longer receive an automatic High rating; numeric topic discounts require independent calibration before they can determine verdicts.

- **Checks:** project checks run from the recorded review worktree.

  - When declared packages are missing, Code Review can unpack matching wheels into a run-local overlay and run the selected tests over the existing project environment; non-default index, direct-reference and newly added dependencies are never fetched and become findings or explicit gaps.
  - Code Review reads hosted checks at collection and once more at consolidation to catch completions and reruns on the reviewed revision.
  - Pending and failed checks stay visible in the finished review.
  - It records the tested revision, configuration, job link and conclusion for completed CI tests.
  - Run only the coverage CI missed or the different configuration the review needs.

- **Maintainer decision needed:** when project policy determines whether a verified change needs rework, the reviewer shows:

  - the standard PR Snapshot;
  - the affected callers;
  - a recommended choice and the consequences of each answer.

  Independent checks continue. The final snapshot reflects the ruling and remaining verification.

- **Coverage gaps:** review coverage and confidence gaps remain explicit limitations, not recursive findings or automatic remediation tasks. Additional review beyond authorized scope needs one decision naming:

  - the question;
  - the expected evidence;
  - the stop condition.

- **Concurrent collection:** target and PR refs are resolved to advertised commit IDs and fetched without shared `FETCH_HEAD` writes.

  - Each review verifies its own detached worktree.
  - Another task moving the invoking checkout is recorded as a before/after HEAD observation and does not invalidate that isolated source.
  - Historical receipts remain readable.

#### Completion, delivery and recovery

- **Completion:** `shared/find-review-report.py --complete-run <run-directory>` reruns both artifact validators against a promoted schema-v3 result and emits only digest-bound final text.
  - A notes-only run is `matching-review-incomplete`, not missing evidence; an older verdict is never silently selected.
  - Schema-2 results remain readable as unverified archives.
- **Long checks:** shared quality gates allow two hours per gate by default, with explicit timeout overrides preserved.
  - Keep progressing tests running beyond 15 minutes.
  - An actual remaining interrupted-check decision uses **Continue** or **Skip** through an eligible native Codex question control; skipped required proof stays incomplete.
  - Missed ordering recovers automatically in the retained review: disclose the lapse, complete useful analysis and normal validation, and never claim retroactive blindness.
  - A historical ordering lapse alone does not prevent completion.
- **Delivery:** Code Review checks the authored handoff against its review evidence and identifies missing fields or repeated resolution proposals for repair in the same run before releasing its checkout claim.
  - Every review handoff uses its standard tables, including clean and preliminary incomplete reviews.
  - Interrupted-check and missed-ordering recovery retains the snapshot and checkpoint tables without implying report validation or promotion.
  - The findings table carries each resolution proposal, and the closing bullets give workflow actions such as handing off the review, starting remediation, or verifying an outstanding check.
  - A bullet can combine related findings into one work item.
  - Only Code Remediate invoked with `+review` can receive the completed review directly as a waiting caller.
- **Recovery:** when native reviewer controls are unavailable, Code Review has an explicitly approved experimental [isolated local reviewer wave](../skills/code-review/local-reviewer-wave.md) that requires a compatible Codex CLI and separate paid-execution approval.
  - Exhausting the single replacement stops that reviewer route; incomplete coverage proceeds through permitted parent fallback before a recovery question, including broad and high-risk reviews.
  - Recovery from failed reviewers follows permitted fallback before any terminal handoff; see the [Code Review skill](../skills/code-review/SKILL.md) for the full sequence.
  - Challenge responses using `resolved` can receive one automatic, no-tools reviewer correction to `verified-fixed` or `rejected` when all other response fields and the original inspection evidence are valid.
    - Recovery checks complete source coverage and bindings before starting the correction, including responses from older preparation.
    - The correction reuses authenticated source inspection, preserves other response content and the original receipt, and rechecks source freshness; ambiguous or malformed evidence remains unaccepted.
    - Ordinary historical response readers retain their existing compatibility.
  - An eligible static PR fallback uses `review_prepare.py prepare-parent-fallback` to verify the retained worktree and transfer the collector's evidence to the next review allocation. The parent then inspects every required axis, carries confirmed findings and failed checks into the report, and completes the normal validators and delivery.
- **Stop hook:** the bundled Stop hook requests a diagnostic continuation when review or remediation started without its completion check.
  - The diagnostic recognizes linked PR remediation using the invoking checkout’s default report directory.
  - It can follow a combined remediation start and linked-worktree allocation across completed read-only web lookups.
  - When joined reviewers and failed gate evidence are already retained, it directs the workflow to finish review validation with those checks and resume intake.
  - A standalone PR review gets one final follow-up when all of these hold:
    - the host records the first recovery prompt;
    - the same owner reacquires the same PR slot;
    - that review is still unfinished.
  - When reviewer recovery is exhausted, the diagnostic directs eligible parent inspection to resume at its first unmet checkpoint and carry confirmed findings and failed checks through normal report validation.
  - When a peer owns the same checkout slot, its inspection hold is reported once when the state changes.
  - The review keeps its acquisition active through the peer's release.
  - A standalone review that has completed its report still owes cleanup and release of its own slot before delivery.
  - Before a run exists, the continuation ends on any of these, as it does once a run is bound:
    - a final plain-text question;
    - a user message after the slot was granted;
    - a slot helper error.
  - Slot receipts are read by their fields, and an escaped trailing newline is accepted.
  - It recognizes successful review completion with optional `--codex-home` and `--parent-thread-id` context arguments.
  - Run creation and promotion remain tracked when followed by literal report lookup or Git status/HEAD reads in the same command batch; finalization still requires a separate successful command.
  - Completed file edits, including review artifact writes, keep unfinished work active; failed, declined or pending edits preserve the pause.
  - Tool discovery does not count as a pending question.
  - A matching native **Continue** or review-entry answer restores the diagnostic.
  - In remediation, recognized scope and commit-grouping answers also allow it to continue.
  - A remediation status that says findings await selection can trigger one continuation to finish the inventory and deliver the missing scope question. The documented incomplete handoff, or a scope question or menu anywhere in the message, still ends the turn.
  - A delivered scope question stays pending.
  - Pending questions and unsupported receipts preserve the pause.
  - Assistant prose containing pause words can also suppress continuation, so this advisory cannot enforce completion against model-controlled text.
  - It reads no review source and runs no commands.
  - After installing an update, review and trust the changed hook through Codex `/hooks`; see the [Codex hooks reference](https://learn.chatgpt.com/docs/hooks).

### Code Remediate

| At a glance |  |
| -- | -- |
| Invocation | `$codex-rig:code-remediate #123`, optionally `#123 +review` or `--worktree` |
| Checkout | `gh pr checkout <canonical PR URL>` in the invoking checkout by default |
| Publication | Optional PR worktree publication gate, one **Approve** |

**Execution architecture** — animated diagram of fans, joins and gates.

![$codex-rig:code-remediate execution architecture: fans, joins and gates (animated)](../assets/images/code-remediate-arch.svg)

#### Handover and questions

- If the bounded independent implementation challenge is denied, unavailable or declined, Code Remediate records the reason as a limitation and the named confidence gap `implementation-challenge-not-run`. An unrun challenge never blocks completion or opens a question. The run completes once the selected fixes and required checks are done.
- After its fixes, Code Remediate compares the result with the reviewed version and the target. A lost input blocks the commit and publication offers only when the input worked right before an edit of the run and failed right after it, and no finding asked for the change. What the pull request or the target had already lost before the merge is reported and blocks nothing. Limits of this comparison:
  - A run that only merges the target and fixes nothing makes no comparison.
  - Any finding that asks for the changed result excuses it, also one that was not selected.
- A PR handover covers:
  - the Code Review input and revision;
  - its recommendation and checks, separated from remediation results;
  - an explanation of the final diff review.
- A bare PR uses online intake. Use `+review` to request a joined review. When publication stops, the handover states what stayed local and who needs to act next.
- PR review updates start with `Review PR` and remediation updates with `Remediate PR`, followed by the base repository, PR number and title. The selection overview and each new standalone question carry that subject so you can identify the PR before choosing findings.

#### Entry and checkout

- **Entry:** `$codex-rig:code-remediate #123` collects current online PR items and verifies the local PR checkout.
  - `#123 +review` also finds the newest matching assessed review.
  - For either PR route, the collector overlaps the review-thread request with verified checkout.
  - Substantial review evidence can be prepared by a read-only worker while the parent integrates the fetched target into the attached PR branch.
  - Scope selection follows verified integration and final triage.
  - When scope is omitted, remediation reconciles the available sources and presents the selection menu before waiting for your choice.
  - After selection, it completes the commit preference and proceeds into the work plan and fixes.
  - Runs stored in the Git directory use parent-owned or sequential execution.
  - An already-included target needs no merge, and the local target branch stays at its existing revision.
  - `review` uses the latest assessed review recorded in this session.
- **Missing report:** when `+report`, report aliases or an explicit path request existing evidence and no eligible completed report exists, Codex asks for an existing report or explicit permission to use available findings, or you can stop.
  - Only an explicit `+review` lets remediation start or resume Code Review.
  - With no matching prior attempt, Codex starts a fresh review and validates its result before presenting findings.
  - After a known matching standalone interruption, it asks whether to resume the review, start fresh, or stop.
  - To continue without a completed joined review, answer the [scoped waiver question](../skills/code-remediate/references/missing-review-decision.md#bound-waiver).
- **Checkout:** remediation runs `gh pr checkout <canonical PR URL>` in the invoking checkout by default.
  - With `--worktree`, if another checkout holds the PR branch, the collector retries once with `gh pr checkout --branch` in its new worktree.
  - It verifies the fetched PR head and upstream, leaves the existing checkout untouched and keeps publication aimed at the original PR.
  - For default delivery, if the PR branch already belongs to another clean worktree, remediation first verifies its tracking, reuses that checkout, refreshes a behind branch by fast-forward, and verifies the current PR head there.
  - If tracking prevents reuse at the exact PR head, remediation asks before detaching an eligible clean linked checkout.
  - Approval leaves it at the same commit and retries native checkout in the requested destination.
  - Denial leaves both checkouts untouched.
  - For example, `$codex-rig:code-remediate #123 --worktree` runs the same checkout inside a linked worktree and keeps the attached PR branch and edits there until publication.
  - For a worktree created by this run, one **Approve** publishes the verified commit, including any local target merge, and removes the clean worktree after remote readback.
  - Declining keeps the checkout and shows the command for pushing later.
  - `shared/remediation_branch.py prepare` writes the receipt before PR edits.
  - When native checkout leaves the original same-repository PR branch without an upstream or tracking its base, the verifier can confirm the named PR-head ref at the reviewed commit and preserve the existing Git configuration.
  - Remote updates remain human-owned, except the [PR worktree publication gate](../shared/native-skill-contract.md#pr-worktree-publication-gate) and the separate [review thread gate](../shared/native-skill-contract.md#code-remediate-review-thread-gate).

#### Protected runs and integrity

- Protected reviews and remediations can resume automatically when the only integrity change is a proven upstream fast-forward of the recorded target branch and no worktree has it checked out. The parent preserves the failed interval, rechecks the PR checkout and selected work, refreshes affected base-dependent results and reruns the interrupted operation. See [verified target-branch fast-forward](../shared/native-skill-contract.md#restart-after-a-verified-target-branch-fast-forward).
- After an ignored-file integrity stop in a protected execution, the parent retains the failed interval.
  - Once you confirm inspection of the affected files and shared Git state, the verifier rechecks that observation under the original exclusive claim and reactivates a held claim in place before starting a new interval.
  - A detached review that predates checkout slots can claim a free slot after inspection and resume its review handoff.
  - A metadata-only touch of the same empty uv environment lock can be verified without pausing the queue.
  - Private report output in a detached review can release the shared slot after verification and writer shutdown, including large newly generated directories with proven confinement.
  - Remediation reruns the gate and resumes its selected commit and handoff steps.
  - See [inspected restart](../shared/native-skill-contract.md#restart-after-inspected-integrity-drift).
- Remediation compares every public function it changed with the reviewed version and the target, even when all tests pass; [Handover and questions](#handover-and-questions) says when a lost input blocks.
- On the protected contributor route, targeted PR regression tests run with Python bytecode disabled and both the pytest cache and raw coverage data in the remediation run directory.
  - Full gates also keep these outputs with their logs.
  - Protected pytest runs reuse the project’s last-failed selection and keep configured coverage file reports and JUnit XML with the run evidence.
  - The integrity check still runs after each test command, including an expected failure.
  - After verified in-place delivery, an interrupted run can finish its local report even if the PR has since closed.
  - A linked-worktree continuation rechecks retained ownership and publication evidence before finalizing its report.

#### Target, selection and fixes

- **Target snapshot.** Remediation integrates one verified base commit and finishes against it even when the same base branch advances. Eligible worktree deliveries can publish the exact committed fixes with current PR and base-history checks. Integrating a newer target and revalidating it is a separate follow-up.
- **Existing merge conflicts:** Code Review reports the observed conflict and continues its detached review.
  - When you invoke Code Remediate, it offers the applicable finish/abort/defer choices.
  - Resolving files without a required merge commit is partial recovery: the workflow completes and verifies the task-owned merge before finding edits.
- **Questions:**
  - Ask scope first (All, Required, Suggestions, or custom), then commit grouping only for multiple selected actionable items. One selected item defaults to one commit group.
  - An explicit committing choice authorizes the current plan without a separate standing-approval prompt; it does not grant approval for future commits.
- **Buckets:** selected findings form coherent specialist/domain buckets of at most five items; independent buckets run in isolated worktrees concurrently by default.
  - Each bucket uses targeted tests for its assigned modules and directly affected tests.
  - The parent runs the configured full suite after consolidating all buckets.
  - During protected contributor verification, children pause their writes and the parent runs each protected check with a separate integrity snapshot for every draft, including external siblings.
  - Editing resumes after all snapshots verify.
- **Merge checks** use the Python runtime and dependencies declared for the hook or its matching CI job. If the merge and target fail in the same dependency, remediation checks the environment before proposing a wider fix. A resolver error for an optional extra alone does not justify building downloaded code.

#### Closeout and publication

- **Closeout:** PR remediation opens with the linked PR number, its title when available, and the actual push status.
  - A successful push requires verified remote readback.
  - The one-line outcome names the PR or local scope, initial problem, and verified final state.
  - When all selected work closes and applicable local checks pass, the handoff reports local completion and lists material gaps such as unavailable hardware or hosted verification.
  - A failed local gate or missing live check required for closure keeps remediation incomplete.
  - Missing declared Python dependencies trigger the project's declared environment preparation before an environment-blocked outcome.
  - Final status counts derive from item rows, and failed quality gates remain visible in a valid failed result.
  - Remediation results mark each item `Selected: Yes`, `No`, or `Closed`.
- **Destination:** remediation uses the original invoking checkout as default final destination; `--worktree` selects the linked checkout as the final destination.
  - The handoff identifies the checkout, branch and actual tracking destination.
  - GitHub permissions determine whether you can publish to the contributor’s branch.
  - See [worktree lifecycle](../shared/native-skill-contract.md#worktree-lifecycle).
- **Local snapshot:** if incomplete verification is the only remaining commit blocker, Codex offers to save the task-owned changes locally with the observed test or review limits. An affirmative choice authorizes the snapshot. The failed or timed-out result is retained.
- **Open review threads.** After delivery, Codex asks once whether to resolve eligible threads on GitHub. It shows the threads and any proposed replies. With approval, Codex resolves verified fixes silently. For rejected or inapplicable suggestions, it posts a short reason first. Unpublished fixes and threads with new replies stay open. Each write requires runtime review. If your policy prohibits writes, Codex explains the restriction and leaves the threads open.
- **Publication:** after a remediation run in a worktree (`--worktree` or an existing PR worktree) that made a commit, Codex shows the handover and then asks to push; you can also ask to push in your own words, during remediation or afterward.
  - If the requested fixes are still unstaged and only eligible local quality checks failed, Codex resumes the commit checkpoint and asks for a local snapshot if commit consent is still needed.
  - After verified delivery, an eligible run-created worktree snapshot also reaches a separate push decision that discloses ordinary failed checks.
  - The snapshot stays in its worktree for continued verification.
  - When only hosted CI needs the published revision and all applicable local checks passed, the finding stays open and the verified commit can still be offered for publication.
  - From the verified checkout, including an existing worktree, Codex shows the exact commit, repository and PR branch and asks **Approve** or **Deny** through the [PR worktree publication gate](../shared/native-skill-contract.md#pr-worktree-publication-gate).
  - A new push request after a proven pre-send historical-delivery refusal can open a fresh approval after local verification.
  - An initial ordinary explicit-worktree offer requires the finalizer’s candidate-validation receipt before Codex asks.
  - After **Approve**, Codex obtains the one-time runtime approval, runs the push and verifies the remote branch.
  - If only the base fast-forwards, Codex integrates it and rechecks the delivery.
  - A changed commit gets its own approval.
  - If a capability blocks execution, Codex explains what is missing, shows the exact command and offers to run it once the gate permits.
  - When you ask to push a verified PR commit, Codex discloses failed or incomplete checks and asks for approval even if the report is unfinished.
    - This works in the primary checkout and linked worktrees.
    - Unverified commits, unsafe destinations and open critical or security findings still block publication.
    - The workflow retains the failed result and worktree.
    - Automatic offers require eligible completed delivery.
  - After a verified transfer, Codex checks the attached destination against the original promoted handoff and branch receipt before resuming the commit decision. Publication with failed checks requires source evidence for the exact offered commit, including each pytest shard.

Remediation preserves complete local filename inventories even above the ordinary collector output cap; large ignored environments and report trees do not require cleanup.

Gate `--project-env` also binds nested uv project commands to the selected environment. Use a disposable environment whenever synchronization must preserve the invoking environment.

### When things stop

| Situation | Review action | Human input needed |
| -- | -- | -- |
| Public API changed; CI or CLA fails | Continue inspection; report compatibility or merge issues | None for reading |
| Child controls unproven; local reviewer wave fails repeatedly | Stop that launcher; use native text-only or parent review | None for available authorized route |
| A probe might execute unsafe code | Pause probe; continue inspection | Safe execution conditions and approval if required |
| Required source or identity unavailable | Pause dependent assessment | Supply verified source/evidence |
| Explicitly required independence unavailable | Finish available inspection; withhold full completion | Restore independent route or revise requirement |
| Requested action exceeds authorization | Pause that action; preserve unaffected work | Specific approval or human-owned action where delegation is prohibited |

When a workflow pauses, its report names:

- the stopped action and scope;
- the concrete cause and governing rule;
- the safe work that continues;
- the next step and responsible actor;
- the exact resume condition.

If PR collection fails, the result reports `PR Review Availability: unavailable` with source findings `not assessed`; process failure is never turned into a PR finding.

See also: [Codex Rig — roles and routing](roles-and-routing.md) · [Codex Rig — quality gates and artifacts](quality-gates.md) · [Codex Rig — network access and command preapproval](approvals-and-network.md) · [Codex Rig — operations](operations.md) · [Codex Rig — design notes and package reference](reference.md)
