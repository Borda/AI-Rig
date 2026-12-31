# OSS — /oss:release

[📖 OSS README](../README.md)

Reference for `/oss:release`, which prepares release notes, changelog, migration guide, readiness audit and demo notebook from the actual diff. It prepares artifacts, and `audit` and `prepare` can also fix the findings you choose; you decide when and what to publish.

| At a glance |  |
| -- | -- |
| Covers | Release notes, changelog, migration guide, readiness audit, demo notebook |
| Related | [/oss:analyse](analyse.md) · [troubleshooting](troubleshooting.md) |

## Skills reference

______________________________________________________________________

<a id="oss-release"></a>

### /oss:release

Release communication and readiness pipeline with four modes: notes, prepare, audit, and demo.

| Item | Detail |
| -- | -- |
| Use when | Preparing release artifacts or auditing readiness before a human tags or publishes |
| Invocation | `/oss:release notes`, `/oss:release prepare v2.1.0`, `/oss:release audit` or `/oss:release demo` |
| Produces | `releases/<version>/` artifacts for `prepare`; `.temp/` files for individual modes; for `audit` and `prepare` a private record of the findings under `.plans/`; fix branches when you have findings fixed |

**Execution architecture** — animated diagram of fans, joins and gates.

![/oss:release execution architecture: fans, joins and gates (animated)](../assets/images/release-arch.svg)

**Purpose:** Prepare release artifacts from a verified change range and audit readiness before a human tags or publishes the release.

**Invocation:**

```text
/oss:release notes v1.2->HEAD                       # release notes from range
/oss:release notes --changelog                      # notes + CHANGELOG.md entry
/oss:release notes --summary                        # notes + internal summary
/oss:release notes v1.2->v2.0 --migration           # notes + migration guide
/oss:release notes --changelog --summary --migration  # all four outputs
/oss:release notes --append                         # integrate newly-landed commits into existing artifacts
/oss:release prepare v2.1.0                         # full pipeline: audit → all artifacts
/oss:release audit                                  # readiness check, optional fixes on separate branches; does not tag or publish
/oss:release demo                                   # story-telling notebook for the release
/oss:release demo v1.2->v2.0                        # demo scoped to explicit range
```

**Range notation:** `v1->v2` (e.g. `v1.2->v2.0`). Omit range → defaults to `last-tag..HEAD`.

- When newer stable tags exist off the branch's ancestry (patch releases cut from a maintenance branch such as `release/latest`), commits they already shipped are detected by patch equivalence.
  - Those commits are left out of notes, counts, contributors and breaking-change checks.
  - Commits matched only by PR number are kept and flagged for verification.
- Pre-release tags (`rcN`, `devN`, `alphaN`, `betaN`) are excluded from tag detection automatically.

**PR discovery recovery:**

- It uses UTC-bounded search dates.
- Capped or failed recovery remains a visible Confidence Gap for `notes` and `prepare`.
- Associated PRs missing from the bounded list have their bodies fetched before classification.
- Promoted breaking changes require an inline waiver approval before downstream artifacts are written.

**Modes and flags:**

| Mode / Flag | What it produces |
| -- | -- |
| `notes` | Release notes (`DRAFT.md`, ending with a drafted-by line unless `AI_RIG_FOOTER=off`); add flags for extra outputs |
| `--changelog` | CHANGELOG.md entry (no shepherd review) |
| `--summary` | Internal summary saved to `.temp/` |
| `--migration` | Migration guide for breaking, deprecated and removed items, each with a before/after snippet, saved to `.temp/` (shepherd review) |
| `--append` | Rerun the pipeline scoped to newly-landed commits; integrate results into existing artifacts instead of a full regenerate |
| `prepare` | Full pipeline: audit → project `CHANGELOG.md` entry plus `HIGHLIGHTS.md`, `MIGRATION.md`, `SUMMARY.md`, `DRAFT.md` (ending with a drafted-by line), `demo.py` (closing drafted-by cell), `waived-changes.md` and `open-findings.md` under `releases/<version>/`. Asks once whether to record or resolve the findings of its audit. More below. |
| `audit` | Readiness checklist: tests green, changelog reviewed, version numbers agree, no uncommitted changes, docs still calling shipped work unreleased (listed for your release commit), doc proportionality for new features, upstream `/oss:review` verdict (coverage row; its findings are classed by scope), changelog scope check, a check that could not be run reported incomplete instead of passed, Codex adversarial pass (if `bridge` plugin installed). Asks once whether to fix or only record its findings. More below. |
| `demo` | Story-telling jupytext notebook (`demo.py`) highlighting the most significant contributions, following the repo-wide notebook standard in `skills/_shared/notebook-style.md`; ends with a drafted-by cell unless `AI_RIG_FOOTER=off` |

Details for the longer modes:

- **`prepare`**
  - Starts by landing the fixes an earlier `audit` or `prepare` left ready, then audits the release with them in it.
  - After its audit, asks what to do with the findings: see [Resolving findings](#resolving-findings).
  - After the changelog, lists docs that still read as unreleased for you to update, wrong statements and lines it cannot settle included. It neither asks about them nor stops.
- **`audit`**
  - The Codex pass and the checks run beside change gathering and join before the verdict.
  - The changelog is reported on, never edited. On its own, `audit` writes nothing under `releases/`, lands no fix and waives no finding.
  - After its report, asks which findings to fix: see [Resolving findings](#resolving-findings).

**What each mode does:**

| Primitive | `notes` | `prepare` | `audit` | `demo` |
| -- | -- | -- | -- | -- |
| Read git log + PRs | full | diff | full | full |
| Classify changes | ✓ | ✓ | - | ✓ |
| Explore codebase | full | diff | full | diff |
| Shepherd voice review | ✓ | ✓ | - | - |
| DRAFT.md | write | write | - | - |
| CHANGELOG.md | `--changelog` | write | - | - |
| SUMMARY.md | `--summary` | write | - | - |
| MIGRATION.md | `--migration` | write¹ | - | - |
| HIGHLIGHTS.md | - | write | - | - |
| waived-changes.md | - | write | - | - |
| open-findings.md | - | write | - | - |
| Fixes for findings | - | when you choose to | on fix branches only, when you choose to | - |
| demo.py | - | write² | - | write² |
| Release mode (informational, never blocking) | - | ✓ | ✓ | - |
| Working tree | - | ✓ | ✓ | - |
| CI status | - | ✓ | ✓ | - |
| Open issues / PRs | - | ✓ | ✓ | - |
| Docs alignment | - | diff | full | - |
| Version consistency | - | ✓ | ✓ | - |
| CVEs | - | ✓ | ✓ | - |
| Upstream review verdict | - | ✓ | ✓ | - |
| Codex adversarial pass | - | ✓ | ✓ | - |

Flag mark = output produced only when flag passed. ¹ Full guide when breaking changes detected; single-line stub otherwise. ² Jupytext percent-format Python script with `# %%` code cells and `# %% [markdown]` narrative cells; self-contained with references to additional resources.

**Dependency CVEs.** Release audit and prepare automatically run an installed `pip-audit` against shipped dependencies.

- They check `PATH`, the current Python and user scripts directories, configured uv and pipx tool directories, `~/.local/bin` and the isolated Python package.
- Only a missing scanner prompts for installation.
- A failed scan remains visible in the report.

**Audit overlap.** `audit` and the first phase of `prepare` pin the release range, then start change gathering, the Codex adversarial waves and the readiness checks together.

- Even on an early stop, the verdict waits for every spawned agent to return or reach its deadline.
- Python deprecation markers, scheduled-symbol definitions and Codex source reads use the pinned end commit.
- The readiness checks identify checkout evidence and pinned range attribution separately.
- Both modes recheck HEAD after their last write and at early stops, and `prepare` carries a moved-HEAD warning into its final reply.
- A repository with no Git remote can finish with the GitHub checks marked not applicable.
- A known PR is matched by its repository URL and number.
- A review the audit cannot read leaves readiness incomplete.
- An unresolved removal version warns without blocking.
- Gather, changelog audit, Codex and draft review files belong to their invocation, and each draft review round writes its own findings.
- A stopped Codex pass is reported as incomplete, and a provider stop prevents further Codex calls in that run.
- `prepare` reuses accepted gather evidence and reruns the off-scope check if it rebuilds proposals for the changelog it will stamp.
  - Only verified prior shipment makes an off-scope row critical.

**Finding scope.** Every release finding is classed by its relation to this release, never by who found it (readiness check, scanner, upstream review, Codex pass or draft reviewer):

- **Release scope** covers problems this release causes, each with its proof: a regression (it worked in the last release and is worse now, shown by a run of both versions or by the changed line), new behaviour that fails in its documented or ordinary use, a security exposure the release adds, and defects in the state of the release itself, such as version numbers that disagree, uncommitted changes, a removal that became due with this release or an open issue about a problem it causes. What was just as true of the last release is not one of them; only a failing required CI run counts either way.
  - A finding whose origin nobody can prove does not count here. It is recorded as pre-existing and marked `unverified`.
  - Each `critical`, `high` or `medium` one must be resolved before the release is ready, unless you waive it by explicitly answering a question that names it; the report quotes your answer beside the finding. A `low` one is recorded, never blocks and is never asked about. The same holds for a `medium` one found after the fix round; see **One round per release** below.
  - This finding waiver is separate from the `waived-changes.md` ledger of excluded change claims.
- **Pre-existing** findings are all other defects: they behave the same in the last release, or their origin is unproven.
  - They never block, never change the verdict and never raise a question on their own, at any severity. All are kept in `open-findings.md`; the final reply names the `critical` and `high` ones, so you can open an issue or a PR for them after the release.
  - Performance and optimisation ideas count here too, also on code the release changed: they are recorded, never block, and are fixed only when you choose it. A slowdown that the release itself causes is a regression and stays in release scope.
  - A CVE in a shipped dependency blocks only when this release changed what the package declares and the vulnerable dependency is one it added or moved. When only `uv.lock` changed, it is recorded: installing your published package never reads that file. The same holds for a CVE whose origin is unproven.
- **Release texts** are corrected, not reported. A wrong, missing or too broad statement in the changelog, release notes, migration guide or summary is fixed by the step that writes the file, and the final reply gives one count. The same kind of problem in your README, docs or docstrings is listed under `Release preparation`. When a sentence promises too much, the sentence is narrowed; code is not changed to make it true.
- **Required gate**: a failing `push`, pull-request or merge-queue run on the release head (or one whose event cannot be read) keeps the release not ready until it is fixed.
  - The finding names the workflow, with its ID because two workflow files can share a name, and the event that failed. It closes only when a finished run of the same workflow and event passes on the final release head; another workflow passing does not count.
  - It is never offered for a waiver and never deferred, even when the failure predates the release, and it does not stop artifact writing.
  - A failing run of another event there, such as a scheduled or manual one, is a release-scope finding you can fix or waive when it passed for the last release; otherwise it is recorded.
  - The audit lists the head runs by commit; a head with no finished required run is a warning, not a block.
  - Failing CI runs on older commits are ordinary findings.
- Findings with the same root cause are merged into one, whoever reported them. The merged finding names every source and keeps the highest severity and the strictest rule: if one source is a failed required gate, the finding can only be fixed, even when you approved a breaking change behind it.
- Every finding gets a stable ID (`R1`, `R2`, … for release scope, `P1`, … for pre-existing), and severities are counted as critical, high, medium and low (a nit counts as low). An old error in documentation text is medium at most, whoever reported it, except a security exposure. A finding keeps its ID in every later run, also when its class changes, and no other finding gets that ID.
- **One round per release.** A release gets one search, one question about the findings, one set of fixes and one check of those fixes. Then it finishes, so later searches cannot keep it open.
  - What turns up afterwards, in a rerun, in a review of a fix PR or in the draft review, is recorded for the next release when it is `medium`: you are not asked, it blocks nothing, and the final reply lists it under `Found after the fix round`. Name its ID in the next run to have it fixed anyway.
  - `critical` and `high` ones still block and are asked about. Findings of the round that you left open stay open.
  - The round ends with your answer about the findings and counts for every later run on the same branch until you publish the release, also when you change its version number. An `audit` on its own counts only when it started a fix, so an early look at the branch costs you nothing. A new release branch starts with an empty record: findings put off on the old branch stay listed in its `releases/<version>/open-findings.md`.
  - A failed required CI run is never put off, whatever its severity. A problem of the release itself, such as version numbers that disagree, always counts as `high`.
- **Last release's tests.** The audit runs the test files of the last release against the new code. A test that passed then and fails now is a regression, unless the release announces the change or the test only uses a private name or a moved helper. When these tests cannot run, the report says so and nothing is blocked.
- `READY` means that every mandatory check completed and no release-scope finding of medium or higher severity is open. A finding whose fix is under way, or checked but not yet on the release branch, is still open.
- `audit` and `prepare` ask once about the findings of the audit, before anything of the release is written ([Resolving findings](#resolving-findings)). The question leaves out:
  - breaking changes you already approved: `prepare` asks for that approval first, an `audit` on its own never does;
  - findings whose fix is already under way, and files that need the two-round decision below, which is asked on its own;
  - `low` and pre-existing findings, which are only recorded.
- Work that belongs to making the release is not a finding: the version bump, changelog entries `prepare` has not written yet, this release's section of the migration or upgrade guide, release notes, and docs that still say "unreleased" or name the last version as the current one. It does not change the verdict and never goes into a fix PR, so no part of the release becomes public early. `audit` and `prepare` list it under `Release preparation`, except the section of your own guide: they do not look for a missing one, and `prepare` names the section in its next steps.
  - `prepare` writes the changelog and the files under `releases/<version>/`. The rest is yours, together with the version bump, in one release commit. `prepare` never edits your other docs; copy this release's section of your own migration guide from `releases/<version>/MIGRATION.md`.
  - A fix that an earlier version of the skill saved only for such release text gives no warning. Close its PR yourself; if it is still offered for a push or a merge, decline.
  - Version numbers that disagree with each other are still a finding. When all files agree on one version, the audit only shows it beside the target, so check that it is the one you expect.
- `notes` and `prepare` end with one closing question for every release-scope finding that is still open and that you have not answered yet (`Waive` or `Stop`; `Stop` keeps the written files).
- In between, only what stops a step asks: a critical off-scope changelog row, a fix that only you can move on, a `critical` finding whose fix did not land, and what the draft review finds: a false claim that could not be corrected, a breaking change nobody approved, or a raised dependency minimum in a patch release.
- **A rerun reads only what is new.** The first audit reads the whole release. After it completed, the next run gives the Codex pass only the commits that came later, and checks the open findings again. A rebase makes the next one read everything again. When Codex could not read a part of the release, was stopped or never ran, the report says so and the next run gives it the same commits again. A finding seen only now on code that an earlier audit already read is marked `missed earlier` and falls under **One round per release**.
- **Fixes stop after two rounds.** When two rounds of fixes for this release already changed a source file, or a fix caused a new defect, you decide before anything is patched again: revert the change that caused it (recommended for a patch release), state the limit, move it to the next release, or allow one more fix. For a fix you brought in by hand, the files of the checked version are counted. When the range starts at a squash release or at a tag on another branch, the count is an estimate: it can miss a round that put the released content back, one that landed before you corrected the start, or any round when that other release changed the same file, and it can include a round that you took back by hand before a squash release.
- A version not yet bumped is never asked about. `prepare` names the bump as your next step; make it before you tag.
- A check that could not run is reported incomplete and cannot be waived. The same holds when the release branch contains something the audit did not cover, release files apart: the release stays not ready until `prepare` has run again.
- Every final reply ends its findings with two rows, `Release scope` and `Pre-existing`, giving counts by severity, how many are resolved, waived, open or deferred, and the next action. A pre-existing finding fixed in the run counts as resolved. `deferred` means recorded for later; one whose fix is under way, failed or is not merged is open.
  - The upstream review and Codex rows in the readiness table report coverage only.
  - The audit lists each finding of a matching review report with its own ID, severity and class, re-checked at the pinned release head, instead of one row for the review's verdict; an unreadable findings file keeps the single verdict row.

<a id="resolving-findings"></a>

**Resolving findings.** When the audit is complete, you see one table of the findings that need an answer, with release scope first and the most severe on top. `audit` and `prepare` then ask what to do with them:

| Answer | Offered by | What happens |
| -- | -- | -- |
| `Record only` | `audit`; `prepare` when no finding can be fixed, or none can be waived | Nothing is fixed and nothing is waived. The next `prepare` asks about the open release-scope findings. |
| `Waive and record all` | `prepare` | Release-scope findings are waived with your answer quoted, except failed required CI runs, which stay open. Pre-existing ones are deferred, and `prepare` continues. |
| `Resolve release scope` | both | The release-scope findings are fixed; pre-existing ones are recorded for later. |
| `Resolve all` | both | Both classes are fixed. In an `audit` on its own, a breaking change without an acceptable cause is fixed only when you name its ID; `prepare` asks you to approve it or not. |
| `Stop` | `prepare` | Nothing of the release is written. Fixes that landed before the audit stay on the release branch, and the reply names them. Fix the findings yourself and run `prepare` again. |

You can also answer in your own words and name the finding IDs you want resolved or, in `prepare`, waived. An answer stays valid in later runs for the same release while the files the finding names are unchanged, a rebase included; after a change there, or when the finding turns out worse, the next run asks again. A finding that names no file, or a path that does not exist, is asked about in every run. An `audit` without a version belongs to the same release as long as it compares with the same published release, one that the audit found on another branch included. A resolve answer covers the local commits on the fix branches and, later, adding the checked fixes to the release branch. Only `prepare` does the second part.

Whatever you answer, the findings are kept in one private record per release branch, `.plans/active/release-fixes-<branch>-<hash>/` in the primary checkout of this clone. It holds every finding with its details, your answers and the state of each fix. It is outside Git and no cleanup removes it. The record stays until the release is tagged, even when every finding is resolved, because a fix can still be taken back and a fixed vulnerability is still unreleased. Once no finding is open, waived or deferred, the first run after the tag moves it to `.plans/closed/` and starts a new one. If your project releases without tags, say so in the run; the record is closed then under the same condition.

Beside that question, you choose where the fixes should land if you resolve any. That question names the findings to fix by ID and, when they fall into two or more groups of related fixes, what each pull request would hold, so you can compare the routes before you choose. You can also type another split. The routes are:

| Route | Where the work happens | What you do |
| -- | -- | -- |
| `In place` | On separate local branches cut from the release head. `prepare` adds them to the release branch as commits. | After an `audit`, run `prepare`. Push the release branch when it is done. |
| `One PR` | On one branch cut from the point where the release left the branch the pull request targets, without changelog or other release preparation. | Approve the push and the pull request, then merge it. |
| `Focused PRs` | The same, one pull request per listed group, at most four. Offered with two groups or more. | Approve and merge each one. |

After you merge a fix PR, the next `prepare` brings it into the release branch before its audit, in the way that fits where the PR went:

- **A PR into the release branch itself** is merged, with whatever else that branch gained.
- **A PR into another branch** is copied: only the checked fix commits are cherry-picked, so nothing else of that branch ships.
- **You prefer a rebase**, because your release goes out from the branch the PRs merge into: rebase the release branch yourself before you run `prepare`, and only while its commits are not pushed. `prepare` then finds the fixes on the branch and audits everything the branch holds. It never rebases by itself.

The pull-request routes are offered only when `gh` is signed in and the repository and its Git remote can be identified. The skill never guesses the target of the pull requests:

- If the release branch is the default branch, or only one branch fits, the options name it.
- Otherwise a third question lists the candidates: the default branch, the release branch itself when it is on the remote, and up to two branches the release was cut from more recently, such as a development branch. Each option shows where the release forked from that branch and how many release commits followed.
- When more branches are just as close, or a large repository has older branches that were not compared, the question says so. You can type any branch that exists on the remote.

A route needs a checkout it can finish in. The question names what is in the way, such as staged changes, an unfinished merge, or a bare repository without a main checkout. If staged changes, or uncommitted or ignored copies of a file to fix, stop the start, you can clear them and try again, or leave those findings open. Clearing them with a commit changes the release after its audit, so start the run again afterwards.

How the fixes are made:

- Up to four agents work in parallel, each in its own Git worktree, so they never touch your release checkout.
- The skill reviews and tests every fix before it commits it.
- A finding that turns out to be wrong or already fixed is closed with the evidence, without a commit.
- A push is asked for only when the path of the worktree has no spaces or other special characters. Otherwise you get the push and pull-request commands to run yourself, and you tell the skill the address of the pull request. It never looks for one by its branch name, because an old pull request can have the same name.

**After an `audit` on its own.** It starts the fixes and hands control back while the agents work. When they return, it checks and commits their work, opens the pull requests you approve, and ends with each fix, its state and the next command. While a release-scope finding is open, and so until its fix is on the release branch, the release is reported as not ready; a fix for a pre-existing finding does not hold it back. It leaves behind the record, the fix branches with their worktrees under `.claude/worktrees/`, and any open pull request.

What you do next, today or in a later session:

1. In place: run `/oss:release prepare <version>`. Pull request: merge it first, then run `prepare`.
2. `prepare` reads the record, lands the fixes that are ready and audits the release with them in it.
3. It does not ask again about a finding whose fix is still under way.

**While fixes are out in `prepare`:**

- It goes on with the changelog, highlights, migration guide and demo script.
- Running the demo, the summary, the release draft with its review, and the final report wait until the fixes are in.
- It asks once about every fix that only you can move on, each with its reason: a pull request to open or merge, one whose address it does not know, one that was closed or goes to another branch, files that block a landing, a GitHub it cannot read, a pull request that changed during its review, or a fix from an earlier session that never finished. No such fix is skipped silently.
  - `Check again`: you did something, or you name the address of the pull request. It checks the result itself and never merges a pull request.
  - `It is on the branch` (before the audit): you brought the content in yourself, and the audit judges it.
  - `Go on without them`: final for this run, also when you merge a moment later. The next `prepare` takes the fixes up again.
  - `Give up these fixes`: for a fix that never finished or a closed pull request. The findings are open again, and the work stays on disk.

**When the fixes land:**

- If the pull requests target another branch, only the fix is copied to the release branch, so nothing else from that branch enters the release. The exception is a rebase that you run yourself.
- If they target the release branch itself, the merge is brought in as it is. When it brings other files too and the audit is already done, `prepare` asks: the next run can land it before its audit, so nothing enters the release without one.
- Only the exact commits the skill checked are landed for you. If a pull request changed during its review, or its files changed on the release branch too, `prepare` names the pull request, its merge commit and the files that differ. It gives no Git command for content nobody checked: bring it in yourself, also with your own adaptations, and the next `prepare` audits it. That run is short: it reads only the later commits and asks only about what is still open and about answers whose files changed or that name no file.
- If you finish without merging, the findings stay open, and the release is not ready while a release-scope one is among them. Merge, then run `prepare` again: it lands the fix before its audit. Commit the release files of the last run first if you want to rebase.
- A fix counts as landed only when its files on the release branch are identical to the version the skill checked, or when an audit covered what you brought in. If only part of a fix is on the branch, the report says which part ships.
- A finding stays resolved only for the code it was judged on. Until the release is tagged, every later run whose code differs looks at it again, so a fix that was taken back is noticed.
- After `prepare` has asked about the fixes and checked the branch, nothing more lands in that run. Any commit on the release branch after that check that changes more than release files (the changelog, the documents and the demo in `releases/<version>/`, a `DRAFT.md` at the root), a late merge included, keeps the release not ready until `prepare` has run again, because its audit and release files describe the older state. Make your release commit after the run has ended; it needs no other `prepare` when it holds only the files `prepare` wrote, the version bump, the changes listed under `Release preparation` and this release's section of your own migration guide, with nothing else in it.
- A landing never replaces a local file that Git has no copy of; you are asked to move or commit it first.
- The final report and `open-findings.md` name the audited range, the fixes that landed after it, every later commit, and any file nobody audited, each on its own. A change that was added and fully reverted again between the audit and that check does not make the release not ready.
- The final check compares files and needs no GitHub. If the audited commit is no longer on the release branch, for example after an amend, the release is not ready, and `prepare` has to run again.
- Before a fix is pushed or lands, the tests of the last release run against it, and one independent review looks for what it broke; when no reviewer is available, the report says so. A defect found there is corrected once; when that is not possible, the fix is left out and its finding stays open.
- `prepare` re-checks the fixed findings, and the checks and artifacts the fixes touched. It does not repeat the full audit.
- A fix that fails, runs out of time or is not approved is never dropped silently. Its findings are open again, and the final report names the branch and worktree that hold the work.

If a session loses its context during a run, for example after `/compact`, repeat the command in the same checkout and on the same branch: it goes on where it stopped, keeps the answers you gave and does not start a fix twice. In a new session, a finished fix is picked up. About one whose agent never finished you are asked, because only you know whether another session still works on it.

What you cannot waive, and what the skill cannot fix:

- A check that could not run is never waivable.
- A failing required CI run on the release head is never waivable either. You can have its cause fixed, but it stays open until the same workflow has finished and passed on the new release head, so in-place fixes need a push and a CI run before the release is ready. One that only needs a rerun is yours.
- A wrong statement in the changelog section or release document that `prepare` writes is corrected by `prepare` itself, without a question.
- Uncommitted changes in your checkout, an open blocking issue, version numbers that disagree, a review verdict that lists no findings, or a problem in a changelog or release document that no run writes need you. The question marks them as your action.

Limits:

- The record and the fixes need Git 2.36 or newer and a checked-out commit that is on the release branch. Without them the audit and the release files still work, findings are only listed in the report and in `open-findings.md`, and no fix is offered.
- A detached checkout stops the command before it starts: check out the release branch first, or finish a rebase that is still running.
- The record belongs to one clone. Another clone or machine sees only `open-findings.md`. Its audit reads that file like a review: it checks each row against the code and records what still holds, with its own IDs. It cannot fix a finding whose details are withheld; you supply them or say that it is fixed.
- A fix whose files changed on the release branch in the meantime is not landed; its finding is judged again on the new code.
- If you reset the release branch to before a fix landed, the next audit judges its finding again, but the finished fix is not landed again by itself: choose again what to do, or merge its branch yourself.
- If you revert a fix and tag the release without running `prepare` in between, the fix counts as released. Run `prepare` before you tag.
- A finding closed by an edit you have not committed yet, such as a changelog line, stays closed when you discard that edit. Commit it with the release files.
- A review that rejects the release counts as one finding; its points are not listed one by one.
- When you remove the Git remote after a fix PR was recorded, the skill still reads that PR from GitHub.
- If the session loses its context while a question before the audit is open, the published version to compare with is not found again: run the command again.
- If the release branch moves while the audit runs, `In place` can still be offered; the start then refuses, nothing is changed, and the findings stay open.
- A file that changed only on the release branch cannot be fixed through a pull request to another branch; you are offered `In place` instead.

`releases/<version>/open-findings.md` keeps every waived, open and deferred finding with its ID, class, severity and state, because the audit report under `.reports/` is cleaned up after 30 days. The file is meant to be committed and may become public, so an unpatched vulnerability appears there without its details. Until a tagged release contains the fix, the file also leaves out your answers, reasons, the paths of fixes and commit titles, because any of them could point to it. Everything stays in the private record. The same holds for every other public text: branch names, commit messages, tests and comments in the fix, pull requests, the changelog and the release notes. A pull request still publishes the patch itself before the release, and the push question says so.

**Boundaries**

> [!IMPORTANT]
>
> The skill does not choose or write a package version, create a git tag, or upload to PyPI/another registry; perform those project-specific steps yourself after reviewing the artifacts.

- Version consistency is checked in every flow. `notes` also classifies public breaking changes when codemap evidence is available; delegated `prepare` and `audit` use their gather classification without a codemap pass.
- Each release invocation pins its published baseline, including the maintenance-line tag when applicable, for classification, migration examples and the final review.
  - Breaking changes require verified prior public behavior and evidence it stopped working.
  - Removal also requires published deprecation evidence.
  - An unresolved baseline leaves Before claims unverified and without snippets.
  - Skipping a needed Truth check lowers confidence.
- Shepherd review applies to release notes and migration guides; CHANGELOG entries and summaries are written directly.

**Breaking-change classification in `notes` mode** (codemap-gated):

- After the truth check, each diff-derived public symbol runs through `fn-rdeps --exclude-tests`. A caller outside the symbol's top-level package proposes a move to ⚠️ Breaking Changes, with external call sites as evidence.
- The proposal needs a separate baseline check and item approval before the category or migration guide changes. Symbols with only same-package callers keep their human label.
- Requires a codemap v3 index — no index skips the phase. Partial coverage (`query_complete:false`) is labeled possibly incomplete, never treated as exhaustive.

**CHANGELOG section ordering** (strict, enforced):

```text
Added → Breaking Changes → Changed → Deprecated → Removed → Fixed → 🔒 Security
```

**Deprecation tracking:**

- Uses `pyDeprecate` for the deprecation lifecycle.
- Migration guides include a before/after table with argument mapping for all renamed/removed parameters.

**Waived changes.** Every ⚠️ Breaking Changes / ❌ Removed / rename claim is checked against `$LAST_TAG` (the last published tag). A claim found to never have shipped under the claimed name is dropped from the public artifacts and logged instead — never silently discarded.

- Reclassified or removed Breaking claims, and codemap promotions from Added/Changed to Breaking, need item-by-item approval before artifacts are written.
- A valid ❌ Removed claim stays when the old name existed at `$LAST_TAG` and is absent at `HEAD`.
- Python truth checks need the claim's exact module path; unknown paths, class methods, unmatched or unsupported forms stay inconclusive until source review.
- Each invocation gets its own `.temp/release-waived-<branch>-<date>-<suffix>` ledger. `prepare` requires it and checks its claim count against the gather result before producing `releases/<version>/waived-changes.md`; other modes leave the ledger in `.temp/`.

**`--append`** assumes an earlier `notes` run already produced `DRAFT.md` (and `CHANGELOG.md`/`SUMMARY.md`/`MIGRATION.md` when their flags were used) and reruns the pipeline for only the commits landed since then, tracked by a per-branch marker under `.temp/release-state-v2/<branch-key>/`.

- Results merge (never overwrite) into every existing artifact: DRAFT.md's Summary/Spotlights/Migration-guide/Notable-changes/Contributors, plus root-level `SUMMARY.md`/`MIGRATION.md` when their flags are set.
  - The Notable changes in `DRAFT.md` are the full account. Each entry says what the problem was, how it is resolved and every effect on users, without implementation details.
  - Each Notable-changes category in `DRAFT.md` is a collapsed `<details>` block with a bold summary label, so readers open only what they need.
  - A collapse guard fails closed (exit 1) against an accidental whole-file wipe.
- Purely additive — except when a commit reverts or materially changes something a prior cycle wrote: that stale entry is struck or superseded, never left beside a contradicting new one. A genuine `git revert` is resolved deterministically from a per-branch, patch-id-keyed provenance store (survives rewords, rebases and cherry-picks); a pivot with no revert commit relies on semantic judgment.
- After merging, a re-validation pass re-runs the truth check, highlight ranking, migration-doc and docs validation against the final merged content.
- Routine `--append` adds increment bullets to DRAFT.md's Summary (and a paragraph to internal SUMMARY.md), re-folds the Summary to the top five wins with a one-line `New since last draft` pointer, and re-derives the release-wide upgrade-call line.
- With no marker and no legacy state, the default `$LAST_TAG..HEAD` range and a full overwrite establish a new baseline.
- An ambiguous legacy marker, provenance file, or journal stops `notes` and `--append` before writes.
- Migration needs an explicit decision and preserves the legacy bytes.

**Notes publication safety**

- Plain `notes` and `notes --append` freeze the checked-out branch, HEAD, range endpoints and local tag refs at gather. State is keyed by the exact raw branch ref and its SHA-256, so refs that once shared a slug have separate state. A tag change anywhere in the local repository requires a fresh gather.
- Edits go to candidate copies of DRAFT.md, the changelog, provenance and the range marker; the flow seals the candidate bytes and repeats the full truth gate on the sealed set before publishing. A source change before staging or publishing stops publication; one during promotion triggers rollback to the exact original bytes.
- A per-branch journal resumes an interrupted multi-file promotion. An unknown live edit blocks recovery instead of being overwritten.
- Publication across files is not atomic: interruption can leave partial files with a pending journal. The marker publishes last, so a successful retry cannot repeat the same Summary increment.
- On POSIX, staged candidates, originals and each live replacement are synced before the journal is removed. Native Windows has no portable directory sync, so recovery from a host crash there is not guaranteed; ordinary interruption recovery still applies.

**Output location:**

- `releases/<version>/` for `prepare` artifacts (the project `CHANGELOG.md` is updated at its discovered path and linked from the release directory).
- `.temp/` for individual modes and demo on non-release branches.
- Prepare checks the selected release paths before delegated changelog editing and rechecks them before publication; linked source artifacts and linked append markers stop before writes.

See also: [OSS — /oss:analyse](analyse.md) · [OSS — /oss:review](review.md) · [OSS — /oss:resolve](resolve.md) · [OSS — agents reference](agents.md) · [OSS — setup and configuration](configuration.md) · [OSS — troubleshooting](troubleshooting.md)
