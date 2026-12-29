# Changelog

## 0.59.8

- **Agent routing sends descriptions less often**: with OpenAI routing turned on, agent descriptions go to OpenAI only when a requested agent is missing, and saved embeddings are reused for the rest of the session, instead of being requested on every spawn of a non-built-in agent (unmeasured).
- **`xargs` commands ask first**: `/develop:setup` removes the shipped `Bash(xargs:*)` allow entry. `xargs` starts any program, so the entry also approved commands that ask on their own, such as `echo remove origin | xargs git remote`. Expect a prompt when an `xargs` command is run outside a pre-approved skill step. An identical entry you added yourself is removed too.
- **Narrower `git remote` allow rule**: `/develop:setup` replaces the shipped `Bash(git remote:*)` entry, which also matched `set-url` and `add`, with four read-only forms (`git remote`, `git remote -v`, `git remote get-url`, `git remote show`). A `git remote` command that changes a remote then prompts unless another rule allows it. An identical entry you added yourself is removed too.

## 0.59.7

- **One progress table for the whole review loop**: when a review loop continues in a linked run, the table now shows every round since the first one, numbered through, instead of starting again at round 1. Repeats of problems from earlier runs are counted as old, so a loop that keeps finding the same weak spots is visible.
- **A review loop that no longer improves ends**: until now every continuation of a loop started its comparison again, so a loop could go on for many rounds although its score did not fall. Now all linked runs count as one series. When a full review of changed code scores the same or more, or falls by less than half twice in a row, the helper refuses another full review. You choose between removing the part that keeps failing, going back, or accepting the rest as limits.
  - A redesign has to remove logic. When a later round names the same component again, more patches are no longer offered. The redesign question names at most the three heaviest components.
  - A fresh reviewer checks each batch of fixes on its own before the next full review. A serious new defect in it means that the batch is taken back.
  - The shares now also count defects that a fix brought back and older problems that a review had overlooked, so poor fixes are no longer hidden behind the repeat count.
- **Repeating findings lead to a redesign question**: when repeats of earlier problems exceed 15% of the findings that were open in the last earlier round of the same scope, the review loop no longer goes on patching those components. It names them, gets a second opinion on a redesign when one is available, and asks you to decide. Before, that question came only when one finding was open for the third time.

## 0.59.6

- **Test target cannot smuggle in arguments**: the pytest gate of `/develop:fix` refuses a target that starts with `@`, which pytest reads as a file of further arguments and which could run tests outside the project. Write `./@name` for a path that really starts with `@`.
- **Session files stay where they belong**: `/develop:fix`, `/develop:feature` and `/develop:debug` ignore a repository override file that belongs to another user, and session files always stay in the temporary directory, whatever the session identifier contains.
- **Test runs end cleanly**: interrupting a short pytest run stops the test process instead of leaving it running, and the special-case test run of `/develop:refactor` ends with a gate error when its runner hangs for more than 11 minutes.
- **Bridge found beside a damaged install**: one cached bridge version that cannot be read no longer hides a usable one, so the Codex steps are not skipped.

## 0.59.5

- **Raised minimum versions are breaking**: the shared SemVer rules used by the develop skills now treat a higher minimum for a runtime dependency as a breaking change, never propose a deprecation or ask for approval, and require a minor release or above, never a patch.

## 0.59.4

- **Redesign advice for findings that keep coming back**: after every review round, a stopping one included, a convergence loop now groups `medium` or higher findings still open for a third round, counted across linked runs, and sends their history (what was found, what was tried, why it did not hold) to the advisor tool or to Codex (requires `bridge` plugin) to weigh a redesign against more patches. The answer reaches you per group in the loop's redesign question, and you still decide; with no advisor or Codex available the question says so. At most one consultation per round and six across linked runs. A new read-only `--long-unresolved` report in the loop helper lists those findings and the rounds they were open. A third fix of the same finding is now refused also when its earlier occurrences were in linked runs, until the user's decision on it is recorded with the fix, and a repeat from a linked run needs a recorded root cause. Rounds recorded before are not judged again.

## 0.59.3

- **Review loops default to 4 rounds**: a convergence loop started by a skill workflow, or by a request that names no clean-acceptance goal, now stops after 4 review rounds past the baseline when no round budget is stated, reports the open findings and asks before going on; an unconfirmed delta review at the limit stops it the same way. A request to repeat until clean or to resolve all findings keeps the strict-decrease bound with no default. (unmeasured)

## 0.59.2

- **GitHub search allow**: the shipped allow list no longer pre-approves `gh api search/*`, whose `*` also matched `--hostname <host>` and `-F key=@file` (file contents sent to a named host). `/develop:setup` removes the entry from existing settings. With foundry installed its gh read lane still frees plain `gh api search/` reads; without it they now prompt.
- **Untrusted fence**: fenced issue bodies and CI logs now defuse a closing marker spelled with a numeric character reference as well as upper-case and repeated-space forms, through the one shared neutraliser instead of private regexes.
- **Loop review scope**: every round of a convergence ledger now declares its review `scope`, `full` or `delta` (ledger schema 4; schemas 2 and 3 load and record as before). A round is compared only with the latest earlier round of the same scope, so a delta review that shrinks by construction no longer reads as convergence and a full review after delta reviews is held against the last full review; two consecutive slow readings of one scope still stop the loop. A delta review with nothing open reads `delta-unconfirmed` and is never clean or early-stop eligible: a full review must confirm it. The `--progress` share lines name the round they compare with.

## 0.59.1

- **No tests of static content**: `feature` and `fix` no longer write tests that only check a CI YAML, config, manifest, Markdown or source file for lines or keywords.
- **Changelog entry comes first**: the intended change is recorded under `## Unreleased` as `- TODO:` once planned, becomes `- WIP:` when work starts and the final entry after verification; installs without `foundry` carry both rules.
- **Review loop**: older ledgers and approved continuations replay correctly, a carried finding no longer stops a continuation as a new regression unless its severity or kind changed, and a finding counts as resolver-made only on causal evidence; a continuation must keep or independently close every open finding of its prior, including one an intermediate ledger left out or reclassified and one its direct prior closed only in a self-review round; the review-record intake step no longer prompts on every run.
- **Confined run state**: state removals, contract clears and test-impact output go through helpers that replace a planted link instead of writing through it; the sentinel writer gains an append mode. The session-directory check refuses a `<skill>-state-<session>` entry that is a link, not a directory or owned by another user, and accepts links at or above the temp root. A checkpoint whose owner stamp cannot be read is kept instead of cleared, `debug` stops when resetting its ledger fails, the batch cleanup steps remove the named entries and never a link's target, and the bisect trial records each reverted edit through the sentinel writer and restores an edit it cannot record.
- **Shared helpers**: the quality stack no longer needs `iconv`; ledger appends refuse non-regular files and add a missing final newline; state writes work with very long file names.
- **Programs from `PATH` only**: `git` and `codemap-py` resolve from `PATH` alone in every develop helper. On native Windows review intake, the test selector, the worktree repair helper and the Codemap helpers no longer run a program of that name that merely sits in the current directory, `.exe` is preferred over `.cmd`, batch-launcher arguments are quoted, and timed children stop with their whole process tree at the deadline.

## 0.59.0

- Setup is lighter across all six `/develop` skills (unmeasured).
  - One Bash call now creates the invocation input with `dev_invocation_input.py` and loads Agent Resolution, plus runner detection in `fix`, `feature`, `refactor` and `debug`. Only `review` still prompts for permission, for its admitted-scope cleanup. `fix`, `refactor`, `debug` and `review` combine their other setup-only blocks. All eight Codemap routes in `fix` drop a redundant session export. All six skills now show the Codemap gate verdict. `fix`, `feature` and `refactor` also show the `.developments` run directory so you can find the checkpoint.
  - Setup stops on a failed step, including in merged blocks. In `feature`, `fix` and `refactor`, `dev_run_dir.py` exits 1 if it cannot create or record the run directory. Linked standalone record directories are accepted. `fix` and `refactor` stop if keep-flag extraction fails. `fix` also stops on a failed sentinel write. `feature` stops if Agent Resolution fails to load, as does `debug` if it cannot load `agent-resolution.md`. A new run replaces any leftover checkpoint or diagnosis sentinel before reading it, or stops if replacement fails.
- `/develop:review` keeps the selected scope and discards stale Codemap context.
  - A local path starting with a dash replaces the previous PR number. Resumed reviews reload the pre-flight slicing rules before dispatch.
  - Review loads the Codemap pre-flight only when Codemap is enabled (unmeasured). With Codemap off, the impact line stays `FULL · impact unknown: codemap unavailable`. An unwritable stage or a failed batch or diff-impact query now leaves the review with no structural context and `FULL` impact. It no longer publishes a stale stage or assigns `LIGHT`.
- The final quality gate loads the Progressive Review Loop only for iterative review (unmeasured). After propagation, quality checks finish when `pytest` exits and keep non-UTF-8 failing test IDs intact for retries. The shared quality stack publishes full logs without holding them in memory and keeps the raw evidence if publication fails.
- Invocation input and session sentinels use the same paths as their shell readers, and state saved between Bash calls resists redirection and silent write failures. Replacement is atomic, so another user cannot claim the name in between.
  - Each skill passes its temporary directory to `dev_invocation_input.py`, so Python and the shell agree even with `TMPDIR=link/..` or Git Bash on native Windows. The helper removes a planted symlink without following it and stops if it cannot traverse `..`. `/develop` helpers stage sentinel writes in the shell's physical temporary directory and preserve dotted session IDs so the shell and iterative review loop find the files. The privacy note now promises owner-only access only on POSIX and clarifies sentinel permissions on Windows.
  - The skills use `write_sentinel.py` for every state file, including session sentinels, plan namespace files and run-directory records. Links, hard links, FIFOs and read-only leftovers cannot redirect or suppress writes. If replacement fails, the block stops. Review pre-flight replaces both the Codemap context stage and its copy through the same writer, so linked or read-only leftovers cannot supply stale context or suppress a write. The propagated `quality-stack` and `progressive-review-loop` documents use the same protection for session state. The guidance distinguishes direct shell writes from atomic Python state updates.
- Codemap keeps long filenames intact and stages batch output inside the run directory. It writes the batch request without following a link and rejects output links outside the run directory. The skills preserve literal paths, debug slugs and large baseline selections and protect generated plan state and bisect recovery. Shared session storage publishes new handovers atomically and refuses replacements without matching creation metadata. After propagation, concurrent writes serialize approval checks and handover replacement.
- Review-and-fix loops stop on slow shrinkage and on regressions the previous fix introduced, instead of accepting any score decrease.
  - A round converges only when its weighted score is at most half the previous one; a decrease between half and all of it reads `slow`, and a second consecutive slow round stops like a plateau.
  - Every round reports OLD (repeated), INDUCED (introduced by the previous fix) and MISSED (coverage gap) shares of the previous open count against limits of 15%, 20% and 15%, plus the plateau kind. A resolver regression or two consecutive all-new rounds stops patching even while the score falls.
  - A fix on a finding already two fix generations deep is refused: the chain is reverted and escalated, which bounds fix, regress, fix cycles. The reviewer scope (threat model and defect classes) is fixed before the baseline round.
- On native Windows, session state writes resolve a `TMPDIR` spelled through `link/..` the way Git Bash does, as do the invocation-input file and the codemap batch output, a directory that refuses file creation stops the step with `! BLOCKED` instead of hanging on Python 3.12 or older, and `check_bridge.py` prints its status with a plain LF, so an installed bridge is no longer read as missing.
- On native Windows, Python helpers read session files from the same directory the shell writes them to (a few writers still use the unresolved path when `TMPDIR` goes through `link/..`), and the stale-lock healer no longer takes Git Bash's placeholder holder id for a dead process.

## 0.58.2

- The security review brief now tells reviewers that a missing auth or validation check seen in one function body is only a lead: it becomes a finding after callers, entry points, decorators and middleware show no upstream check, which cuts false positives.

## 0.58.1

- `/develop:fix` now selects tests again when a diagnosis timestamp contains stray carriage returns. Valid LF and CRLF handoffs still reuse the earlier selection.
- The Codex pre-pass includes non-ignored new files in its size estimate and partitions them explicitly so large additions stay in review scope.
- Missing or invalid Codemap checker results now report unknown freshness with a reason while keeping a usable index available.
- Bridge availability follows the active Claude profile and project settings. A registered install reports `stale` if its path, dispatch skill, launcher, Python dependency or schema is missing. Incomplete cache entries no longer enable dispatch.

## 0.58.0

- `/develop:feature`, `fix`, `review` and `--worktree` runs no longer stop mid-run on macOS: Claude Code refused to run their shell blocks on bash 3.2, and the workaround then asked for permission.
- `--worktree` runs of `feature`, `fix`, `refactor`, `debug` and `review` no longer stop at a permission prompt to enter their own worktree: new trees live under `.claude/worktrees/` and are linked as `.worktrees/<name>`, where other coding agents look.
- `/develop:fix` reuses an earlier test selection again when the test command contains `[`, `*` or `?`.
- `/develop:refactor` keeps excluding the characterization test you accepted as red when its file was saved without a final newline, and `/develop:review` resumes from a restored run directory saved the same way.
- `/develop:fix`, `refactor` and `review` keep a backslash in saved state, such as a report directory or review arguments, when the shell is zsh, where `echo` used to expand it.

## 0.57.2

- `/develop:review` without a path reviews every commit of your branch since the default branch, with `--worktree` or without it; without it, uncommitted changes are included too. Before, it saw only uncommitted changes, or with `--worktree` only the last commit. The default branch comes from `upstream` before `origin`, so forks and non-`main` defaults work, unpushed commits on a local default branch count, and the review names the branch it compared with. A renamed Python file is listed under both names. With nothing ahead, you get your uncommitted changes (`--worktree`: the last commit, warned); with no default branch, the same, warned. When git cannot compare the branch with the default, the review stops and says why. An explicit path is reviewed as before. The README lists every stop and warning, and a working-tree review records its range as ending at the working tree. A `git diff` that fails stops the review with its own reason instead of reporting no Python files.

## 0.57.1

- Quality-gate rules: beside foundry's rules, `develop-quality-gates.md` no longer repeats the adversarial-loop trigger and the Codex quota stop that foundry's copy already carries, cutting about 2K characters from every session's startup context. `/develop:setup` installs that shorter form only when foundry's rule actually contains both blocks, and keeps the complete rule beside an older foundry release, so no omitted rule is lost at install time; after foundry's rules are later upgraded, removed or downgraded, re-run `/develop:setup` so the link switches to the matching form. (unmeasured) Setup judges foundry's rule through the installed link itself, and the complete rule grows by about 190 characters of maintainer comments naming the installer copies that repeat the loop text. (unmeasured)

## 0.57.0

- The bundled project state helper refuses a Claude config home under a `.git` folder, like Foundry's.
- Worktree cleanup:
  - Worktree cleanup no longer deletes or moves a registered tree: an approved tree is retired where it is, locked with the reason `retired by heal_git_artifacts.py` and detached from its branch, so its files and path stay and freeing the disk is your step (`git worktree unlock <path>`, then `git worktree remove <path>`). A detach that fails exits 2 and a fresh preview offers to finish it, and a lock another caller holds is never replaced. Earlier `retired-*` folders stay recognized. An unregistered folder is removed only while it is empty, without a repository-wide `git worktree prune`; an empty folder swapped in at that last step can still be removed.
  - Worktree cleanup and the idle-tree notice treat `dev-*` worktrees like `agent-*` and `oss-*`: a clean one idle for 14 days (marked as created by a skill when it sits under `.worktrees/`) is offered for retirement in place.
  - Worktree cleanup keeps a tree whenever Git cannot be read: a failed, timed-out or warning-bearing `git status`, worktree listing or history read had been taken as an answer, so a tree holding ignored files could be removed. It also keeps edits Git is told not to check (`assume-unchanged`, `skip-worktree`), commits held only by a tree's own private refs, and a tree with a nested checkout anywhere below it or a part that cannot be read. Marker and containment rules follow where a sweep root resolves.
  - The `--worktree` leftover cleanup acts only on the trees you approve from its preview, each by the ID the preview prints, and on nothing when none is named; a folder replaced since the preview is kept and reported.
  - Worktree cleanup needs Git 2.36 or newer; on older Git it reports trees as unknown and keeps them.
- `--worktree` creation runs exactly as shipped: it takes its name from a value the skill records, adds a number when that name already exists, finds the primary checkout without writing into Git's own directory, stops when Git names no primary checkout, and reports a symlinked `.worktrees/` before following it. New trees carry the cleanup ownership marker; cleanup still leaves `dev-*` trees alone.
- The shared review workflow keeps its checkpoint in the Claude config home through the plugin's own `session_store.py` and `project_state_dir.py`, and review snapshots follow the same alias and checkpoint rules as Foundry's.

## 0.56.0

- `--worktree` runs now create their tree under `.worktrees/` of the primary checkout, also when started from a subdirectory, where the flag previously did nothing; it turns itself off only inside a linked worktree. The directory ignores itself, so the tree no longer sits under `.claude/` or shows up as untracked in projects without an ignore entry; an existing ignore file that does not cover it is reported. Cleanup there removes only trees a skill marked as its own. Tree and branch names no longer end with a stray `-`, and a run with an empty goal gets the documented `dev-<skill>` fallback name.
- Worktree healing keeps trees holding uncommitted or new files, ignored files other than rebuildable caches, nested worktrees or commits on no branch, remote or tag.

## 0.55.0

- `/develop:review` resumes after compaction, restart or dispatch failure from a durable version 1 run record. Develop ships a byte-identical copy of the OSS run-record helper.
  - Intake freezes the source and admitted paths, including the individual Python files under a directory target. Diff reviews use the Git root for file scope and active-plan lookup even when invoked from a subdirectory. The record preserves whether an active plan matched, was missing, or was ambiguous.
  - The record preserves reviewer attempts, coverage decisions and claim dispositions. Consolidation cannot drop recorded claims. Publication requires all claims and required reviewer coverage to be accounted for, including the enabled challenger, and retained evidence for any validation marked complete.
  - The record preserves publication, worktree exit and follow-up decisions so recovery can resume at the unfinished step. `--worktree` warns and leaves an existing linked worktree in use. Recovery reports a missing record or changed source HEAD by name. A role row without its dispatch attempt is `run-record-unreadable`, and an unsupported record version is `run-record-version-unsupported`.
- `/develop:review` keeps `FULL` impact for explicit files, directory targets and committed worktree reviews. The impact-tier helper shared with `/oss:review` also keeps `FULL` for incomplete or malformed structural evidence, uses the context record's own index for caller checks, and can require that the context record attest the exact reviewed commit with `--expect-head`.
- `/develop:feature`, `/develop:fix` and `/develop:refactor` now require a reuse inventory in the plan or report. They check existing project code, the standard library and declared dependencies before writing new code that could duplicate existing functionality.
- The provisioned test retry uses the same dependency rules as OSS and Codex Rig. It rejects malformed names and keeps requirements off the default index when files have unsupported encodings, installer routing is unresolved in Make or Nox, archive names are unknown, or trailing options are unrecognized. It honors pip's UTF-8 byte-order mark precedence and reports unsupported `--build-constraint` as `index-routing`. It checks host uv and pip settings, including the base prefix and macOS `share/pip/pip.conf`, without loading pip from the checkout. The retry checks the selected interpreter before reusing an environment, so switching interpreters behind a shim triggers a fresh environment. Failure diagnostics mask URL credentials before truncation.
- The shared adversarial-loop ledger uses schema 3 for new loops, matching Foundry. New or changed findings require nonblank `found:`, `evidence:` and `why:` entries, including after a disposition change. Unicode whitespace and U+FEFF count as blank. Continued loops verify each prior ledger's digest against the bytes read and require each link to match its own continuation origin before carrying findings forward. Links with symlinked path components, non-regular or oversized files, Windows drive or stream components, or chains beyond the depth limit are refused by name. Schema 1 and 2 archives still load. A schema 2 loop can still append only if it has a completed round and its history has no schema 3 entry triple. Appends beyond the size cap are refused.
- Skills launch shipped Python helpers in isolated mode (`python -I`). Helpers still resolve bundled siblings, while user-site packages and `PYTHONPATH` no longer affect their imports. The blueprint hook recognizes isolated launchers, and UTF-8 handling preserves non-ASCII text in affected issue and worktree output across Windows locales, on stdout and on stderr. Feature demos probe the project interpreter in the demo environment before attributing an exit to the demo.

## 0.54.0

- `/develop:review` flags a break of the released public API (a removed, renamed, moved or incompatibly changed public module, function, class, method, parameter, default or return shape from the latest published release; single-`_` names are private unless a documented subclass hook) with no warning alias or migration path as HIGH and blocking, rated no better than 3 (Major revision). A removed, renamed or moved export now also fires the architecture reviewer, and the report states the SemVer major (minor while 0.x) it implies.

## 0.53.0

- `/develop:review` reports confidence from named coverage gaps.
  - Each capped unit is named on an `Unreviewed dimension:` line. A missed promoted unit caps confidence at 0.85, or at 0.70 when owed reviewer coverage makes Readiness `incomplete`. The report explains the separate Gate, Outcome and Readiness axes. Candidate validation records missing capabilities by kind and names failed package provisioning. A confirmed critical or high finding bars approval.
  - An oversized Codex co-review partitions only the admitted Git diff or commit range. Explicit files and directories use a single call. The report names paths and groups the partition could not cover. A multi-wave run takes the lowest eligible group score only when every expected group has one. Unscored replies carry the bridge cause and named gaps. A missing hardware class reads `not reproducible on this host: requires <CLASS>`.
  - Review keeps the lineup and original Codex replies through cross-validation and resume. If either cannot be recovered, the report names the missing evidence and closing check, marks Readiness `incomplete`, and leaves unsupported Codex confidence unscored. Required controls are enforced and closed gaps do not lower the score.
- A missing declared package can be provisioned once in `/develop:fix`, `/develop:feature` and `/develop:refactor`.
  - `dev_env_provision.py` builds a reusable environment outside the checkout from declared runtime dependencies, extras, and test and dev groups. It validates full requirement specs, accepts hash-pinned names, and installs only approved official-index wheels. The fallback declines unapproved transitive requirements. The receipt gives a specific cause for skipped and failed requirements and records host facts.
  - Default-index planning honors scoped sources and locks, project installer settings, and site settings from the selected interpreter. Unreadable or unmodeled routing stops the default-index plan, as do requirements includes whose sources cannot be established. Receipts distinguish includes, direct references and routing without printing source credentials. Reuse binds the cache to the declarations and selected interpreter, checks applicable distributions, and retries any still missing.
  - `dev_run_tests.py`, `dev_test_targets.py --run` and `run_pytest_short.py` accept `--env <receipt>` for a direct pytest retry with the same arguments, output capture and verdict checks. The selector refuses an empty or changed ordered target list and writes the ordinary record after a valid retry. Invalid Git revisions stop discovery and non-ASCII paths survive it. The checkout's `src/` and root precede the inherited `PYTHONPATH` so the original source is imported.
  - `/develop:review` stays read-only and names `dev_env_provision.py --repo <root> --probe-import <module>` as the closing check for a missing package.
- `/develop:review`'s impact line names why impact was unknown. A stale or root-mismatched index, a failed query, or malformed change or caller data keeps the full lineup. The shared impact-tier helper accepts a `codemap-py context` record and distinguishes a refused context request from a failed query.
- The adversarial loop uses `foundry:challenger --codex-full` for every round with Foundry installed, subject to the recorded Codex quota stop. Findings already present in the reviewed scope follow the same fix rules. A recurring invariant requires root-cause evidence and an invariant still open after three fix rounds prompts a redesign decision.
- Blueprint matching preserves quoted data, including multiline values and literal `#` characters. A command with changed quoted text goes through normal permission checks.
- The review checklist flags external `pickle.load` inputs and treats `weights_only=True` as a `torch.load` option so findings can name the applicable control.
- Windows runs report a blast-radius answer that cannot be decoded as a failed query instead of an empty success, and agent wake-ups find deliverables listed with Git Bash `/c/...` paths, so a finished agent no longer stays pending.

## 0.52.1

- `/develop:review` verdicts weigh the remaining required work against the change's own purpose and size. A finding whose fix reverses the change's central intent or rewrites most of its diff now yields Major revision (or Insufficient, but a good initiative) instead of Minor changes.

## 0.52.0

- `/develop:review` and the shared Codex pre-pass can send an oversized diff to Codex as a partitioned review through the bridge's `--partition-file`, wave by wave, instead of one call that stops at the output limit. Skipped files and failed groups are reported as unreviewed scope, and a bridge without the flag keeps the single call.

## 0.51.0

- Shared rules:
  - The adversarial convergence loop can now stop early: `adversarial_loop.py --early-stop --actions <loop-actions.json>` exits 0 and reports `eligible` when the latest independent review of the current snapshot of a current-schema ledger has no open or pending security, critical, high or medium finding while a low or nit finding remains. The parent may then stop dispatching reviewers with outcome `converged-no-medium` (never clean) instead of running more rounds for low and nit findings. Filter or gate reviews and callers or users requiring a clean result are excluded, and the summary reason, exit status and `--require-clean` are unchanged.
  - The Confidence Block rule now states that `**Gaps**` is a bare header line, never a list item, and each gap opens with its `(-0.NN)` deduction, wherever a score's gaps are listed, chat summaries included; the one-line `Confidence:` field of a report header stays exempt. Before, a chat summary could show `- Gaps:` with deductions at the end of each line.
- The `--ci-run` normalization step (run ID or Actions run URL) no longer triggers a gh-write-guard permission prompt; the accepted URL forms and parsed values are unchanged.
- `/develop:review` QA specialist no longer runs the test suite; it lists the coverage gaps it finds by reading, because CI runs the suite only for a pushed head and the review preamble forbids executing tests.

## 0.50.0

- Coupled-code guidance:
  - `/develop:refactor` scoping now asks whether coupled code should change together and flags hidden, needless and surplus links within the goal; special cases such as one-value branches, swallowed exceptions and retries become characterization targets instead of edits, with removal routed to `/develop:fix` and never edited by any later step (refactor, review, challenger, Codex delegation or final-gate fixes, team teammates). Each special case needs at least one named characterization test that actually passes, judged per test from pytest's JUnit report and its xpass summary (a skip, xfail, xpass — including an xfail marker added at run time — error or unreported mapped test does not count), checked even after a red characterization run so the question names the unpinned cases, even inside already-covered APIs; the gate fails while one is unmapped or not passing, and reports a pytest usage error, interruption, rootdir mismatch, missing report, invalid map or runner fault as an error to fix rather than a failing test, with no acceptance offered. Team mode reruns those tests after the refactor. Accepting a characterization gap records exactly the unpinned cases that check printed, without re-running tests, tied to the current findings and test map (a later change to either voids it); the first source edit needs a check result for the current files that is fully pinned or fully accepted. The pre-edit baseline and the team post-refactor gate leave out only the failing tests of accepted cases, keep running every other one, and an approved risk no longer dead-ends. The test runner now accepts a JUnit report path inside the session run directory, `-o xfail_strict=true`, `-o junit_family=xunit1` and `-rX`, which the special-case check uses, and treats a run whose only problem is a test error (for example a fixture teardown error) as a test failure instead of a runner that never started, in every develop workflow that uses it. Findings get exactly one class each and are saved to `scope-findings.md` in the run directory (an explicit line when none were found); every later step validates that file and stops if it is missing or malformed, so the findings survive context compaction and the final report's change table gains a `Resolves` column naming the findings each change fixes.
  - `/develop:plan` and the develop Codemap guidance now describe `coupled` output correctly as modules ranked by internal-import count, not co-change pairs, so plan risks no longer claim co-change evidence that was never gathered.
- The `/develop:feature` and `/develop:refactor` team-mode teammate prompts tell the implementer and the test writer to create test files with Write/Edit instead of long Bash heredocs, so team runs no longer stop on the commit-guard "cannot read this command exactly" prompt that a large Bash command naming git triggers. Plan and refactor scoping now use only affected modules with at least 20 internal imports (`internal_dep_count`, the ranking field), filtered over the whole ranking instead of a top-10 cut that could hide an affected module.

## 0.49.0

- Review header table and rating scale:
  - The review header table printed in the terminal omits the file-only fields `Link`, `Date`, `Commit SHA`, `Agents`, `Review contract`, `Rating scale`, `Readiness` and `Gate` and shows `PR` as a link; the report file keeps every field and the delivery check accepts either form.
  - The review rating scale label is now `source-5-v2`, matching `/oss:review`.
  - `/develop:review` now names level 3 of its review scale `MAJOR_REVISION` instead of `NEEDS_WORK`, so the report outcome reads `APPROVE`, `MINOR_EDITS`, `MAJOR_REVISION`, `INSUFFICIENT_BUT_PROMISING`, `REJECT` and matches `/oss:review`; the shared cross-validation protocol copy carries the new name.

## 0.48.0

- Codex out-of-credit stop: once a bridge call fails and its incident file records fault `quota-exhausted`, a develop run stops calling Codex for the rest of the run.
  - The quality stack records `codex-blocked:quota` in the run's checkpoint and keeps every remaining mechanical-delegation task in-house; later challengers skip their own Codex cross-check.
  - `/develop:review` saves a quota-blocked co-review as `codex-blocked:quota` in `codex.md`, and its challenger then runs without Codex.
  - The report shows the quota stop as its own outcome, never as a no-op or a missing bridge, and the doomed follow-up calls are gone.
  - Rate limits, capacity errors, older bridges and verdict text alone keep today's behaviour.
- A challenger's own Codex quota stop now ends Codex for the run: a plan-gate or implementation challenger that reports `codex-blocked:quota` is recorded in the feature, fix or refactor checkpoint, and `/develop:review` saves Agent 7's signal in `codex.md`, so a Step 4 challenger verifier and every later bridge call skip Codex. Review → fix loops pass `--no-codex` to every later challenger after that signal, never switch to a `bridge:review` route, and report a further security-filter review blocked with the quota cause instead of dispatching it. An envelope's key decides alone; the report line counts only for a challenger asked for no envelope, and only as the first line under its first Cross-Check heading outside a code block, so Codex output or quoted text never triggers the stop.

## 0.47.2

- Windows review reports remain visible to native hooks; refactor gates exclude accepted-red files with Windows line endings, and targeted selection accepts Windows separators.
- `get_plugin_install_path.py` writes UTF-8 with LF newlines to stdout and stderr and `resolve_shared_path.py` does the same for stderr, so Windows callers get the plugin path without carriage returns and without locale-encoded messages.
- Review progress tables always come from the ledger and reconcile carried-over, repeated and new findings; reviews run without a ledger are disclosed in prose rather than tabulated.
- Review-and-fix rounds on a filter or gate (parser, deny-list, permission gate) now keep the coverage table and invariant signatures even outside an explicit loop, run the loop helper from the second round, reject resolver briefs that list inputs or prescribe a refuse-list, and stop patching after two consecutive `whack-a-mole` rounds or a fix-introduced regression until the user decides on a fail-closed redesign; before, such rounds could repeat untracked with no stop. Regression tests added by such a round are named by the scope or behaviour they pin and merged into the owning test file, never by round or finding number.
- Shell blocks in `/develop:*` skills resolve `PLUGIN_ROOT` through the shared resolver before calling any `bin/` helper instead of running `plugins/cc_develop/bin/...` relative to the current directory, and the shared-document loader renders the bootstrap token and chooses its directory by install record, then cache, then source. The review header hook reads its session sentinel only when it is a single-link regular file owned by the current user.
- Reviews assess material improvement claims against revision-bound tests or measurements, distinguish supplied evidence from independent reproduction, and treat unresolved shared-hardware noise as inconclusive rather than proof of a gain or regression.
- `/develop:review` run, scope and report handling:
  - Creates its run directory before pre-flight and keeps batch requests and agent handovers there: under the active feature, fix or refactor run when one exists, otherwise under `.developments/review/<timestamp>/` instead of `.temp/review/`. The final report goes to `.reports/develop-review/`.
  - With `--worktree` and no path, refuses to start while the working tree has uncommitted changes, because the committed worktree copy would silently omit them, and the report labels the reviewed range as `HEAD~1..HEAD`. Path, directory and worktree reviews no longer run working-tree `diff-impact`; they use the full review tier and take structural context only from the modules of the review target, so unrelated dirty files cannot select it.
  - Always inspects `.plans/active/*.md` and matches a plan only by exact repository-relative paths in its Affected files section, never by file-name stems or free-text mentions. The matched plan is passed to the intended-behavior check as a claim, and blind-solve runs only for feature or mixed diff reviews.
  - Always runs the intended-behavior reviewer within the fan-out cap; it is never ranked out. Review agents are told to make no source edits, install nothing, run no reviewed code and write only under the run directory, and the challenger gets `--no-codex` when a `bridge:review` co-review already covered the same target.
  - The `/develop:review` report header orders `Reviewers:` after `Readiness:`, and its `Summary:` field is one line of at most 100 characters. A "partly" or "no" intended-behavior verdict raises only contradicting and undeclared or unimplemented behavior findings to HIGH, and each blocking finding is followed by a ready `/develop:fix "<finding title> (<file:line>)"` command. Dependency audits now run `pip-audit` per pinned requirements file with a cache under the run directory.
  - Review reports go to `.reports/develop-review/` with hook support, the report header order agrees across the skill and its templates, reviewers give ratings, readiness, rationale and coverage, the consolidator accepts a committed-worktree identity, the read-only execution and CI evidence contracts agree, and the synchronous bridge review budget is 230 seconds.
- `/develop:feature`, `/develop:fix`, `/develop:refactor` and `/develop:debug` workflows:
  - All four clear the compaction contract in the current worktree before `ExitWorktree`, so a stale contract no longer survives a worktree exit. `/develop:refactor` keeps its batch request inside its run directory and stops with a clear message when that directory is missing. Run directories created with `--persist` are absolute, so they survive a worktree change of working directory.
  - Fix, feature and refactor run their branch guards before editing, after optional worktree entry; breaking-change gates apply before edits, refactor safety caps stop execution, challenge reuse needs a passed status and a matching revision hash, a reproduction handoff is consumed, teammates load their obligations, and a demo needs fresh proof.
- Test runs stay inside the project. `run-pytest-short` and `dev-run-tests` now refuse `@` response-file targets and any pytest argument that is neither a known flag nor a path inside the project, and run logs, test-selection records and Codemap batch requests may only be written under the active run directory (or `.developments` for standalone runs), including through symlinks. Test-file scanning for selection skips files over 1 MB.
- `/develop:setup` and `sync_rules.py` split replacement into two steps. `--approve` now replaces only conflicting links and keeps real user files; a new `--replace-user-files` flag backs the real file up as `<destination>.bak-<timestamp>` before replacing it. `/develop:setup` is now user-invoked only, runs fixed command blocks, verifies that the plugin root matches the current install before syncing, and reports `replaced (explicit approval):` lines.
- Plugin sources and helpers are checked more strictly. Codemap currency checks use the installed `codemap-py`, not a `check-index-currency` found on `PATH`; the source-checkout shortcut for shared files applies only to the running plugin's own tree; and `issue_fetch` accepts an explicit host only when it is `github.com` or the configured `GH_HOST` and requires digit-only issue numbers.
- Argument and session-state handling is hardened against slow or hostile input. The `::` target and dotted-module extractors scan in linear time and exit 1 on goals or arguments over 65536 characters, JSON envelope recovery bounds its input size and retry attempts, and plan, codemap and namespace sentinels are read through owner-checked session helpers, with an empty session identity now refused. `--plan`, `--diagnosis` and `--issue` are accepted as options by the argument parser for the skills that use them.
- The shared quality-stack fences now read validated target sentinels instead of placeholder text and stop with `! BLOCKED` when the changed files, test directory or doctest modules are missing or unresolved. The mypy exit status is captured before the output is truncated, so a type failure is no longer hidden by `head`.
- The `bin/python` fallback launcher now ignores empty and relative `PATH` entries when it looks for a Python 3.10 or newer interpreter, so a `python` placed in the current directory or another relative location is no longer run by accident.
- Runtime values replace executable placeholders for the skill and worktree, missing session-token exports were added, scoped module derivation keeps repository coordinates, duplicated loader blocks collapse into one `--qs-dir` call, and the unused refactor `--repo` option is gone.
- `sync_rules.py` validates rule content before installing it and installs nothing when a rule is refused. Raw text passed to the flag parser in debug, feature and plan follows a literal `--`, and the debug skill names the temp directory its ledger may write to.
- The bundled copy of the quality stack carries the failed-test id extraction fix, so `/develop:*` retries rerun a parametrized failure such as `test_case[with spaces]` by its full id.

## 0.47.1

- `/develop:fix` reproduction gates are stricter: placeholder test paths now stop the run instead of executing, Path 1 and Path 2 results are recorded and a skipped Path 1 can no longer read as a pass, the Path 1 skip requires a documented reason, query routes run fixed blocks, issue numbers are validated before fetching, the suspect function is read from a tagged checkpoint line (last one wins), and performance regressions route to the perf-optimizer agent with a clear message when it is unavailable.
- `/develop:feature` stops before the TDD loop when the existing test baseline is red or the runner errors (only passing and no-tests-collected baselines proceed), stops when the TDD cycle or wall-clock cap is hit, fetches issues through the shared wrapper and treats issue text as untrusted data, no longer asks to split goals on refactor keywords alone, follows the repository's own changelog convention instead of always editing `Unreleased`, and defers non-Python work to the project's native toolchain. Team mode now requires the teammate to report the demo's red exit code and may create the primary test files under `tests/`.
- `/develop:refactor` now runs a pre-edit baseline of the scoped tests before the first source edit and blocks on a pre-existing failure (an explicitly accepted red characterization test is excluded and recorded). A failed edit is undone only by reversing your own change, never with `git checkout` or `git restore`, and a missing quality-stack file now stops the skill instead of silently skipping the stack. Team mode runs a serialized protocol with a characterization-test gate before the implementation teammate is spawned.
- `/develop:plan` no longer runs a plan/debug depth counter: `--max-depth` is still accepted but has no effect, and the skill hands off to `/develop:debug` directly when the cause is unknown. Plan files are now named `plan-<slug>-<timestamp>.md` from the first four meaningful words, matching the inline planner.
- `/develop:debug` writes hypothesis ledgers through the staged append helper and keeps the latest verdict for every candidate in the contract, names the analysis file after the agent, avoids overwriting an existing diagnosis file, and spawns `research:scientist` only when the research plugin is actually installed, otherwise keeping the unverified-assumption warning.
- CI log extraction accepts full Actions run URLs (with or without `www.`, scheme, attempt and job parts), fetches from the URL's own repository and attempt, and wraps every log in a fresh untrusted-data fence through the new `dev_ci_log_fence.py` helper so contributor-controlled output cannot act as instructions. The saved log holds the complete fenced text; only the preview is capped at 200 lines.
- Batch-mode bisection is safer and more precise: it freezes the failing node IDs once, restores every temporarily reverted patch before choosing a half (and can recover an interrupted trial), confirms a red prefix and a preceding green prefix before naming a culprit candidate, keeps untested halves instead of discarding them, and can restart isolation after a repair. A separate red-confirmation block now accepts only pytest exit 1 before implementation.
- Shared protocols tightened: foundry detection uses the active install record (the `borda-ai-rig` marketplace slug only, otherwise the fallback) instead of scanning cache directories, a separately spawned `general-purpose` challenger with only the scoped diff and criteria counts as the independent challenge, breaking-change confirmation is required before public-surface edits, runner detection no longer prefers `uv run pytest`, and worktree handoff reports uncommitted changes and offers a direct merge only for a clean branch that is ahead.
- Hooks and permission merging are stricter. The blueprint allow hook refuses raw carriage returns and non-shell trailing whitespace, and the sentinel read hook only allows input redirection from sentinel-shaped paths or `/dev/null` and limits exports to the names blueprints use. The settings merge helper now rejects malformed permission rules and unrestricted incoming `Bash` grants, accepts rule files only from inside the plugin, and serializes concurrent merges with a lock.
- Artifact helpers refuse unsafe targets. `append_ledger.py` limits ledgers to project artifact directories or system temp storage and refuses symlinked ledger or source paths. `heal_git_artifacts.py` now removes only empty orphan worktree directories (non-empty or foreign ones are reported), recreates the Git marker if removal is declined, accepts only the `agent-`, `oss-` and `variant-` prefixes, accepts only `.lock` patterns, re-checks a lock immediately before deleting it, and runs Git without hooks or fsmonitor.
- The adversarial loop validator ignores letter case and surrounding whitespace when comparing reviewer and author identity, reports ledger write failures and malformed or deeply nested JSON as errors instead of crashing, and `--require-clean` now fails for a ledger whose schema is not current. `agent_watch.py` rejects non-ASCII, oversized or longer-than-one-year deadlines with a clear error.
- Review impact tiering now always gives test configuration and build or release entrypoints (conftest, setup, release, build hooks, scripts directories and docs `conf.py`) the full review tier, and classifies file paths ending in `.py` by path rather than as dotted module names.

## 0.47.0

- `/develop:review` now asks first whether the change is behavior the project is meant to have:
  - The sw-engineer reviewer derives the contract from README/docs, public API, existing tests, CHANGELOG and ADRs at the pre-change ref, never from the plan, description or commit message.
  - The report's `Summary:` opens with `Intended behavior: yes/partly/no/undetermined`.
  - Behavior that contradicts the contract, undeclared or unimplemented behavior changes, and behavior outside project scope become `intent:` findings at HIGH or MEDIUM, for every change type including fixes.

## 0.46.4

- `/develop:review`'s perf brief asks for current behavior versus expected improvement per finding, which its report section requires.

## 0.46.3

- Restyle the animated execution diagrams of the `/develop:fix`, `feature`, `refactor` and `review` skills: card text is short fragments instead of sentences, key names are bold and conditions or bounds are italic, and each diagram's legend explains the emphasis; stop and skip conditions and gates are unchanged.

## 0.46.2

- Review outcomes now distinguish bounded, low-impact correctness, test and compatibility repairs from material behavioral defects or substantial repair. Final verdicts cite the controlling findings and their impact, keeping required fixes actionable under Minor and verification readiness separate from source approval.
- Weigh production impact above file type: documentation and test gaps normally remain Minor without evidence supporting a stronger judgment. These factors inform one combined judgment: high-impact findings can control the verdict and are never diluted by minor items. Use the strongest confirmed consequence as the baseline, account for proven joint effects, and keep severity, source disposition and verification separate. Missing tests no longer receive an automatic High rating; numeric topic discounts require independent calibration before they can determine verdicts.

## 0.46.1

- `run_pytest_short.py` closes the child's output pipe after reading, including when output is truncated, preventing leaked pipes and unclosed-file ResourceWarnings.
- `dev_run_repro.py` closes the child's output pipe from its reader thread when the output ends, so a run that hits the timeout no longer leaks the pipe or emits a ResourceWarning, and a pipe a grandchild still holds is closed when that grandchild exits.

## 0.46.0

- Require proportional planning and challenge before accepted execution, then consolidate actual results with independent review and verification; routine authorized work gains no user approval prompt. Validate bounded outcomes, decompose larger work, and complete branches depth-first with focused context and useful disjoint sibling delegation; parent consolidation retains valid-evidence and mandatory acceptance gates.
- Adversarial review-loop helpers:
  - The loop cost log moves to schema 2 and adds `tokens_total`, so a Claude review round records the background agent's `subagent_tokens` total and `duration_ms` (as `duration_s`) instead of leaving tokens null; schema 1 records stay accepted.
  - Review loops record the failing-before/passing-after check as a literal command line in the pre-baseline attestation and as a `probe:` entry on `fix` actions, so the parent can rerun it after later edits; the helper never executes it and reviewers do not receive it as a resolver account.
  - Accept case variations in reviewer invariant labels while preserving the original evidence, so valid challenge findings can proceed to action validation.
- Assess confidence in the delivered result and how it was checked separately from completion status, while retaining required gates.
- `/develop:setup` no longer stops at the permissions merge when the gh-write guard reads the retired `Bash(gh api repos/*:*)` allow rule in the command text as a gh write. The retired allow rules now ship in `permissions-allow-retired.json` and reach `merge_settings_permissions.py` through the new `--drop-allow-file` option, so `settings.json` loses the same rules and the command no longer names `gh api`. The merge also stops with settings unchanged when a retired-rules file is null or holds a non-string entry or an option path is empty, and refuses a drop or retire option given without the allow or deny merge it modifies.

## 0.45.0

- Adversarial review loops and the `adversarial_loop.py` helper:
  - Review loops add a pre-baseline attestation: before the first review of a diff the parent or its resolver wrote, the author lists each changed behavior's invariant, sibling routes, consumer and failing-before/passing-after check, and fixes the gaps within scope. Fewer avoidable defects reach a paid independent review. The reviewer never sees the attestation, it never counts toward scoring or clean acceptance, and it is skipped for review-only requests, unauthored code and continuations of a prior ledger.
  - `adversarial_loop.py --append-metrics` records each round's cost (route, brief bytes, duration, tokens, attested gaps; unknown values stay `null`) in an advisory `loop-metrics.jsonl` beside the ledger, so later investigations can price review rounds. It never affects scores, recurrence or clean acceptance.
  - The loop rule names where a first-reported finding's origin class is stored (an `origin:` evidence entry), so missed versus fix-introduced defects can be counted from the ledger.
  - Review loops report why a stalled round stalled: `adversarial_loop.py --plateau-kind` prints `stuck` (the fix did not land), `whack-a-mole` (the fix exposed new siblings) or `mixed` on stderr, and the loop rule recommends the matching next step. It is informational only and never changes the stop decision, exit status or JSON summary.
  - The cost log's `route` follows a shared vocabulary (`parent`, `agent:…`, `bridge:…`, `codex:…`, `other:…`) so routes can be joined to outcomes, and `--append` warns, never refuses, when a finding first reported after round 1 has no `origin:` evidence entry.
  - Review loops can pilot a leaner reviewer brief: `adversarial_loop.py --brief-arm` assigns `lean` or `full` per run directory, only for loops that are not filter or gate reviews and have no open security or critical finding. The cost log records the wording sent (`brief`), so about 10 runs can be compared by first-reported weight, rounds and brief size. A high or higher severity finding first found after a lean baseline pauses the lean arm.
  - The review-loop cost log and pilot flags are hardened: a rejected cost record now only warns (`warning: metrics-rejected:…`) and no longer hides the committed round's summary or progress table; records bind only to a valid current ledger, take fractional `duration_s`, keep one stripped route per line even after a partial write, and a `brief-arm-pause` file carries the lean-arm pause. `--brief-arm` refuses to combine with another action, `--plateau-kind` speaks only at a plateau or non-converging stop, the `origin:` warning also fires for an unknown class, and the attestation goes to a randomly named temp file outside the workspace so a reviewer cannot derive its path, and `attested_gaps` is `null` whenever no attestation was written.

## 0.44.0

- Blueprint manifest re-checks reject unsupported shell forms and command overrides. Stale or tampered entries cannot regain auto-approval through the following forms:
  - Parameter expansions beyond supported reads.
  - Arithmetic beyond read-only `$((…))` expressions.
  - Malformed or unterminated heredocs.
  - zsh glob qualifiers and misplaced array assignments.
  - Shell options outside `pipefail`, `errexit`, `nounset` and `nomatch`, including wrapped or constructed flags.
  - Wrapper options requiring operands.
  - Lookup-variable writes, including disguised names, invisible characters and arithmetic operands.
  - Unsupported `$` expansions and named-descriptor redirections.
  - Unmodeled brace compounds, including inside nested `case` arms.
  - Command-shadowing functions and `source`/`.`.
- Blueprint checks and sentinel reads:
  - Blueprint checks keep ordinary text operands and quoted-delimiter heredocs as data, while checking command substitutions across lines in unquoted heredocs. Quoted assignment text avoids false rejections, and dangerous commands cannot hide in expanded heredoc text. Shell script paths held in variables require `--` before the path to remain auto-allowed.
  - Blueprint checks and sentinel reads accept literal string-only `printf`/`print` formats with fixed widths, literal percent signs and newline, tab or backslash escapes. Supported formatted output remains auto-allowed under the stricter checks. Nonliteral formats, non-string conversions and unsupported escapes are rejected. Every format word is checked against that closed list whatever its first character, so a dash-leading `print -f` or `printf` format can no longer write a lookup variable, while `print -rf`, `printf -- '-%s'`, `env printf` and inert quoted text stay allowed.
  - Sentinel reads require plain target names and reject lookup variables, prompt strings, hook arrays and command tables. Only empty `IFS=` prefixes on `read` are allowed, preventing other field-separator writes and shell-environment changes. Arguments accept supported variable reads, literal or variable defaults and trims; unsupported expansions and named-descriptor redirections are rejected.
- Adversarial review loops:
  - Review → fix loops now keep a round ledger and progress table, making review history visible. Repeated invariants are tracked across all earlier rounds, including renamed findings, requiring root-cause evidence on repetition and stopping at the third occurrence. Action invariants must match their ledger findings after whitespace and case normalization, preventing inconsistent recurrence tracking.
  - Filter reviews require grammar coverage across every reader, exposing unmodeled constructs as findings and preventing clean verdicts with incomplete coverage. Repeated filter failures require defaults that reject unmodeled input, preventing another narrow bypass fix.
- Debug compaction labels its test target `test_path=`. The block remains auto-allowed under lookup-variable write checks.

## 0.43.5

- The adversarial-loop rule and the challenger dispatch rule list a reviewer reply truncated before its required closing block (envelope or `## Confidence`) as an agent failure, so a cut-off reply is no longer scored as a complete round with fewer findings. Where the host can continue that reviewer, the parent asks it for only the remainder, in replies short enough to pass the transport, until the closing block arrives; a reply that adds nothing new records the failure.

## 0.43.4

- The adversarial-loop progress table shows security findings in their own `Security` column ahead of `Critical`, instead of folding them into `Critical`, so a reader sees how many open findings are security bypasses. Score weights and the `Weighted score` column are unchanged.
- The adversarial-loop rule treats any reviewer round that returns no deliverable, a refused findings write, an unparsable envelope, a safety-classifier stop or a `blocked` envelope as an agent failure, records its cause in `loop-report.md` (never as a round, where it would read as a clean review), re-dispatches that reviewer once with a brief that removes the cause, switches to another permitted reviewer route if the same one fails again or cannot be re-dispatched (no attempt left, no approval, or a cause no brief can remove), and stops as `independence-unavailable` only when no route remains, instead of letting the round drop out as `not-run`.

## 0.43.3

- Adversarial review loops treat a `foundry:challenger` round that returns no deliverable or a `blocked` envelope as an agent failure, never a silent `not-run`: the cause is recorded and the round re-dispatched once. Security-filter reviews keep Codex enabled, so the challenger runs the bypass search through its Codex cross-check and needs no separate Codex row.
- The file-handoff protocol lists the report names Claude Code refuses for a subagent Write (`findings.md`, `report.md`, `summary.md`, `analysis.md` and suffixed `findings-*.md`), so an agent names its file after itself and the report is no longer lost.

## 0.43.2

- Blueprint and sentinel-read allow hooks refuse more shell forms:
  - The runtime `blueprint-allow.js` hook refuses, even on a manifest hit, every command that can point a command name at another program: `hash`, `builtin`, `alias`, `enable`, `functions`, `eval` and their kin; any mention of the zsh `commands`/`functions`/`aliases` or bash `BASH_CMDS`/`BASH_ALIASES` tables, attached option prefixes included (`set -Acommands`); `set -A`, `read -a`, `printf -v`, name references and indirect expansions. Spellings that slipped past the earlier per-spelling checks, such as `set -Acommands ruff /bin/echo` and `builtin -- hash -p …`, are now refused.
  - The same hook reads each command as the shell's own words before judging it: quotes, backslash escapes, `$'…'` strings and line continuations are resolved and joined, and redirections are set aside with their targets. `\rm`, `r""m`, `h$'a'sh`, `\-v` and `co""mmands` therefore count as `rm`, `hash`, `-v` and `commands`, and a redirection such as `printf 2>/dev/null -v …` or `2>"a b" set -A …` no longer hides the option or the command. A command word written as a pattern that can expand to a refused name (`/bin/r?`, `{ha,}sh`) is refused. The hook reads past the zsh precommand modifiers `noglob`, `nocorrect` and `-` and past a wrapper's own arguments (`timeout 5 set -A …`), and it judges the command text carried by a shell's `-c` (after options such as `-o shwordsplit`), a `trap` action, `watch` and `env -S`, so `noglob rm -rf x` and `zsh -o shwordsplit -c 'set -A …'` are refused. An option written after another option's argument (`set -o noglob -A …`, `read -t 5 -a …`, `print -f '%s %s' -v …`) still counts. Text the reader cannot settle is refused rather than guessed: a command that ends inside an unclosed quote; a `$'…'` escape bash and zsh decode differently, wherever it stands, assignment and redirection target included (a NUL byte, `\u…`, `\c…`, an unknown letter such as `\m`, an octal value above `\377`); an expansion inside a command word (`h${x}sh`); and a pattern among a wrapper's words or a POSIX bracket class in a command pattern (`command h[a]sh …`, `/bin/r[[:lower:]]`). A shell's `-c` script written after `--` is judged like any other. Short options are read as clusters, so `zsh -co shwordsplit '…'`, `zsh -xo name -c '…'` and `env -iS '…'` still reach the carried script, and every argument after a `-c` cluster is judged as script text. A `/` inside an expansion (`h${x:-/}sh`) no longer counts as a path separator. `unset -f`, `-F` or `-m`, which remove a function that shadows a command, is refused like `unalias`. A `-c` string counts as a bare variable (`bash -c "$METRIC_CMD"`) only when it is exactly that variable, so invisible Unicode whitespace around it no longer makes the hook and the generator disagree. An expansion where `printf`, `print`, `set`, `read`, `unset` or a declaring builtin still reads options (`printf "$o" …`) is refused, since its value may be `-v` or `-A`. A quoted or escaped prefix (`'h'${x}sh`) no longer hides an expansion inside a command word, and a bracket class holding a quote or backslash (`h[\!a]sh`) is matched as any one character. The command after a zsh short or brace form (`for x (a) cmd`, `select x (a) cmd`, `if true { cmd }`, `while … { cmd }`, `repeat 1 cmd`) or after bash `coproc` is judged like any other command. The `&` of `2>&1` or `&>` no longer splits a command in two, an escaped quote in `$'\''` no longer ends the string early (also when a line continuation splits `$` from `'`), a parenthesis inside a quoted string no longer ends a `$(…)`, and a `{fd}>` redirection is set aside like `2>`.
  - The blueprint hook refuses a command whose raw text has a backslash-escaped blank at a line end or before `#`. The shell ends the command there, or keeps the rest of the line as an argument, while normalization would read a continuation or a comment, so a shipped digest could approve a different command. No shipped block contains the shape.
  - The sentinel-read shape lane judges every word a `read` receives: a sensitive variable such as `PATH` named anywhere, attached to an option (`-aPATH`) or after an option's argument, or a computed name (`read "$V"`) refuses the command. Only the first name was checked before, so `read -r IGNORE PATH < file` could rebind command lookup without a prompt.
  - The plugin's blueprint manifest no longer auto-allows a line that is not a complete command on its own, a block that writes heredoc data, a block that sources a state file, or one that runs a variable's value as a command; those run after a prompt.

## 0.43.1

- Follow the active Codemap provider’s automatic missing/stale-index preparation contract, preserving explicit confirm-first and frozen preferences across later tool calls and nested query helpers.
- Disabling Codemap now disables only structural lookup: feature, fix, refactor and batch loops still select heuristic tests, execute them and propagate failures.

## 0.43.0

- Helper scripts that write or read a session sentinel (`dev_run_dir.py`, `dev_parse_args.py`, `dev_codemap_gate.py`, `codemap_resolve.py` and the other `bin/` sentinel helpers) fall back to `/tmp` on POSIX when `TMPDIR` is unset, the directory a skill's `${TMPDIR:-/tmp}` names, instead of `tempfile.gettempdir()`, which picks `TEMP` or `TMP` first. With either set, `dev_run_tests.py` reported an unresolved runner (exit 64) and the red gates could not see its verdict file. Native Windows keeps `gettempdir()`.
- Keep supported review source judgments separate from blocked verification and include the reviewed full commit SHA in report headers; retain explicit unavailable identity for unversioned or historical abbreviated sources.
- Keep the working-tree-base qualification for explicit review targets even with `--worktree`, so dirty existing worktrees and external paths are not labelled committed source.
- Test-run gates and the `dev_run_tests.py` / `dev_run_repro.py` wrappers:
  - `/develop:fix`, `/develop:feature` and `/develop:refactor` run tests through the new `dev_run_tests.py` instead of `eval "$PYTEST_CMD …"` and `eval "$TEST_CMD"`: `pytest` mode appends literal arguments to the allow-listed pytest runner, `suite` mode also accepts `tox`, `tox -q`, `make test`, `npm test`, `cargo test` and `go test ./...`. A planted or foreign-owned `dev-pytest-cmd`/`dev-test-cmd` session file, or a project test command outside that list, or an unresolved sentinel, is refused with exit 64 and nothing runs, so a gate never mistakes a refused command for a failing test (1), an interrupted run (2) or a missing runner; a crash inside the wrapper and invalid wrapper arguments also exit 64, and a reader that closes the output pipe early does not change the status; a test command that itself exits 64 is reported as 2, never 1, so it cannot pass a red-demo gate. The gates in `fix`, `feature` and `refactor` name exit 64 as a runner that refused to start. Gates that cut output with `--tail N` keep the test command's own exit status.
  - `dev_run_tests.py pytest` and `dev_run_repro.py` (`/develop:debug`) read a pytest exit of 1 as a reproduced failure only when the output carries pytest's failure summary (a whole `N failed … in Xs` stats line, or a `FAILED path::test` line naming a test node id; colour codes from `--color=yes` are ignored, and the same text inside an interpreter error message does not count): a missing pytest, a plugin that cannot load or a startup hook that exits 1 now returns 64 from the wrapper and a `GATE ERROR` from the debug runner instead of unlocking the fix step (with `-qqq --no-summary` a real failure prints no summary, so that setup is reported as no test run). The project's own `conftest.py` and pytest plugins are trusted: they run inside pytest and could print a counterfeit summary, so the check catches a runner that never started, not a project faking its own results.
  - The `/develop:fix` reproduction and Outcome B gates and the `/develop:feature` doctest demo gate accept exit 1 only together with a `failed <nonce>` verdict that `dev_run_tests.py` writes to the `dev-tests-verdict` session file, where the gate exports a fresh nonce for every run and trusts the file only when it is a regular file the user owns: a Python that dies during start-up (for example a broken `PYTHONHOME`) also exits 1, and used to print `GATE OK` without any test running. The gate never writes the file itself, and the wrapper replaces it without following a link planted at its name. A session id outside `[A-Za-z0-9_-]` records no verdict, so the gate stops instead of reading a file another session shares. The example-script demo gate first checks that Python can run a script. The demo gate block no longer carries an inline comment that kept it out of the blueprint manifest, so it runs without a permission prompt again.
  - `dev_run_repro.py` (`/develop:debug`) and `dev_run_tests.py --tail` enforce their 600 s cap on the whole run: output is read on a helper thread, so at the cap the test command is killed and the gate returns even when a test worker it started keeps the output open. Such a worker is not killed and runs until it exits by itself.
  - The `/develop:feature` example-script demo gate reads the demo's own status through `pipefail` (no log file under `$TMPDIR`), accepts only exit 0 (feature may already exist) or 1 (red demo), and stops with `GATE ERROR` for any other status; before, every non-zero status counted as `GATE OK`, because the pipe reported the status of `tail`.
  - `/develop:feature` counts only a failing run (exit 1) as the red demo: an interrupted, internal-error, usage-error, no-tests or refused run now stops with `! GATE ERROR` instead of `GATE OK`.
- The runtime `blueprint-allow.js` hook treats `uv run` and `poetry run` as carrying their wrapped command and flags `hash name=/path`, `hash -p /path name` (also the attached `-p/path` and bundled `-rp` spellings), `builtin hash …` and any write to the zsh `commands` / bash 4 `BASH_CMDS` tables (`commands[x]=`, `commands=(…)`, `+=`, `${…:=…}`, `printf -v`, `read -A`, or a write nested in a lookup subscript such as `${commands[$(…)]}`; a plain `${commands[x]}` or `${commands[$name]}` lookup stays allowed), so a destructive command behind one of those, or a rebound command name, is refused even on a manifest hit.
- `/develop:plan` and `/develop:feature` read the derived module and function from per-session sentinels written by `derive_codemap_target.py --keep-state` instead of running `eval` on its output; option abbreviations are not accepted, so a goal starting with `--keep` stays goal text.
- The propagated quality stack builds its runner array from a closed `case` instead of `eval`, so a missing, stale or planted `quality-stack-runner` session file stops with `! BLOCKED` rather than running or silently falling back to `python -m`. The runner blocks of the quality stack are no longer pre-approved by the blueprint hook (the runner array is an expansion in command position, which the hook declines), so they prompt where the `eval` form ran silently.
- `Bash(eval:*)` is no longer in the shipped allow list and `/develop:setup` removes it from `settings.json`, including an identical entry added by hand: ad-hoc `eval` commands now prompt, while shipped blocks no longer use `eval`.

## 0.42.1

- `/develop:review` test gaps default to `[low]` and reach `[medium]` only for a changed (or, for file and directory targets, reviewed) public entry point with no tests; the checklist anchors documented-contract violations at MEDIUM, and the blocking section sets placement, never severity.
- The `/develop:review` consolidator keeps each root-cause-merged row with its own validated severity and section, so `/oss:resolve` (requires `oss` plugin) can fold it into the survivor's item with the group's strongest routing.
- The shared file-handoff protocol adds an `unsupported` decline status that orchestrators surface as a routing miss instead of a timeout.

## 0.42.0

- Narrow broad `find`, `node`, `claude`, and `sed` allows while retaining scoped read-only rules and broad `eval`/`python` for existing recipes; ad-hoc commands outside shipped blocks now prompt unless a narrower rule covers them. Setup removes the old broad entries from `settings.json`, including an identical entry added by hand.
- Sentinel handling in the `bin/` helpers:
  - Shared keep-state and codemap helpers reject unsafe sentinel slugs or session IDs before changing state, while codemap keeps its documented `shared` session fallback.
  - Sentinel writes in the bin helpers are atomic (temp file, then replace), so a symlink planted at a predictable sentinel name in a shared temp dir is replaced, never followed; the plan namespace stays confined to `dev-plan-*` under the temp dir.
  - Sentinel writers in the bin helpers refuse a sentinel another user already owns (the write fails with an error instead of reusing a planted value; the codemap currency status is skipped), every directory they create is mode 0700, and the codemap gate rejects a plan namespace that is a symlink, a regular file or another user's directory. `extract-keep-flag.py` gains the same owner refusal and 0700 state directory. Sentinel names and paths are unchanged, so existing skill reads keep working.
  - `extract-keep-flag.py` no longer clears a compaction contract that another session owns or that an inlined `--keep` already wrote, so a parallel session's resume state survives. It also validates the slug and session ID and writes its sentinels atomically.
  - `dev_parse_args.py` spec mode rejects a variable name that is not a shell identifier, since its `VAR=value` output is `eval`'d; `read_sentinel` ignores a sentinel owned by another user, so a value planted in a shared temp dir never reaches a command.
- `/develop:feature` keeps its TDD cycle count and 30-minute wall clock across Step 4 → Step 3 returns, so the 5-cycle cap now trips across review returns instead of silently resetting; each new run still starts from zero. `/develop:refactor` keeps one wall clock per run the same way (its cycle count still resets per Step 4 pass, as documented), and its Step 4 loop states a single increment site, so a change-test pair no longer counts twice.
- `/develop:refactor` writes its characterization-gate exit to its own `dev-refactor-gate-exit` sentinel instead of the `dev-gate-exit` sentinel `/develop:debug` also writes, declares `<module_name>`, `<target_module>` and `<test_file>` as substitution tokens (unsubstituted, `eval` parsed them as shell redirects), and no longer trips the mixed-goal split question on "add type annotations/hints" goals.
- `/develop:feature` runs the pre-change baseline suite once, at the pre-loop gate, instead of a second identical run in TDD step 1; no longer claims solo Step 4 spawns `foundry:qa-specialist` (edge-case tests come from team mode Wave 2 or the quality stack's Progressive Review); and the "no test suite" Branch Safety Guard branch now keys on the full-suite run exiting 5, not on a missing `$TEST_CMD` that the gate already blocks.
- `/develop:setup` changes:
  - Validates the merged `~/.claude/settings.json` with `python -m json.tool` instead of `jq`: on a machine without `jq` (native Windows) the validation used to exit 127 and restore the backup over a good merge. Setup and the README now say to re-run `/develop:setup` after foundry's rules are delivered or removed, so the `develop-quality-gates.md` link switches between the delta and full form.
  - Probes the bare `python` command only, with no `python3` or `py -3` fallback, since every later step runs bare `python`.
  - Merges the shipped allow and deny rules through `merge_settings_permissions.py` in one atomic write, so allow can no longer land without deny and the deny-rollback branch is gone.
- Flag parsing (`parse-skill-flags.py` and the skills that read its sentinels):
  - `parse-skill-flags.py` no longer drops a `--keep` value whose quotes the shell consumed when the host substituted `$ARGUMENTS` (`--keep "a b"` used to arrive as `--keep a b` and persist an empty keep list); it now also accepts `--keep 'a b'` and `--keep="a b"`, strips a dangling `--keep` from `CLEAN_ARGS`, and warns on stderr when the value was unquoted or empty, so a lost compaction keep list is visible instead of silent.
  - `/develop:debug`, `/develop:feature`, `/develop:plan` and the shared `--plan` pre-flight read parsed flags from per-session `parse-skill-flags.py --keep-state` sentinels instead of running `eval` on script output, leaving the compaction contract alone (`--inlined`). `parse-skill-flags.py` gains `--keep-state`, `--out-file` and `--inlined` (synced from oss).
  - `/develop:feature`, `/develop:fix`, `/develop:debug` and `/develop:refactor` keep a quoted `--keep` spec intact, read the cleaned arguments for slug, issue and Codemap-target detection, and write the negated-flag sentinels under a variable-named file too (for example `challenge-enabled`), keeping the flag-named file as an alias.
- Shared-document and path resolvers (`dev_load_shared.py`, `resolve_shared_path.py`, `dev_shared_resolve.py`):
  - `dev_load_shared.py` applies the same source-repository gate on its cold path: with no usable `dev-shared` sentinel and no installed develop plugin, a working directory without develop's own manifest gets one `! BREAKING` line and exit 1, `--optional` included, instead of the planted document's text.
  - `resolve_shared_path.py` without a registry or cache hit uses a cwd-relative `plugins/<dir>/...` tree only inside that plugin's own source repository (its `.claude-plugin/plugin.json` names it); elsewhere it exits 1 with a `!` message, so a repository under analysis can no longer supply the codemap-py contract or the foundry compaction gate path.
  - `dev_shared_resolve.py` without an installed develop plugin prints the cwd-relative `plugins/cc_develop/skills/_shared` only when the working directory is the develop source repository (its `plugins/cc_develop/.claude-plugin/plugin.json` names `develop`). In any other repository it exits 1 with a `!` message and `--init` writes no sentinel, so a repository under analysis can no longer supply the protocol docs a develop skill loads.
  - `dev_shared_resolve.py` announces its working-directory fallback on stderr; `sync_rules.py` rejects a plugin name outside `[a-z0-9][a-z0-9-]*`; the codemap currency sentinel is written atomically.
  - `resolve_shared_path.py` rejects an absolute (`/etc`) or empty-segment (`skills//_shared`) subdirectory and a plugin name with a trailing newline, which could resolve to a path outside the plugin install. It also reads its own plugin name from `plugin.json`: in the installed cache the directory name is the version number, so the own-plugin lookup never matched there.
  - `resolve_shared_path.py` no longer executes a `plugins/<dir>/bin/get_plugin_install_path.py` found in the working directory; it runs the helper shipped beside itself, and ignores a registry `installPath` outside `~/.claude/plugins/cache/borda-ai-rig`.
- `heal_git_artifacts.py worktrees` keeps unregistered directories unless `--include-orphans` is passed, re-checks one right before deleting it, reports symlinked children as skipped and rejects a `*` managed prefix. The worktree-isolation leftover report and its approved removal both pass `--include-orphans`, so the list you approve and what gets removed stay the same.
- Skills load shared docs on demand:
  - `/develop:plan`, `review`, `fix`, `refactor`, `debug` and `feature` load their shared protocol docs through the new `bin/dev_load_shared.py`: one command per load instead of a sentinel read, a fallback and a cat. An empty or stale shared-dir sentinel now re-resolves the install instead of failing on a dead path.
  - Skills load `worktree-isolation.md`, `codemap-context.md` and `ci-log-extract.md` only when worktree mode, codemap or a CI run ID applies, and `fix` and `refactor` no longer load `preflight-helpers.md` twice.
- `/develop:review` changes:
  - Challenger brief now uses the consolidator's severity map (Blockers → critical/high, Concerns → medium, Nitpicks → low), so challenger findings rank the same as the other reviewers'.
  - Consolidator records new or strengthened claims as null-disposition candidates with an open concern and lists them in the new envelope field `new_claims`; `Edit` is dropped from the review tools.
  - Moves each dimension brief and the Security augmentation into its own `templates/brief-*.md` file; the parent passes only the directory and each child reads only its own brief, and `batch-mode.md` moves its bisect section to `_shared/batch-bisect.md`, loaded on the failure path only.
  - Loads `codex-prepass.md` with `cat` like every other shared doc, and prints the report date and the Codex-output path from shipped blocks instead of assigning them in prose.
  - Detects a PR number after flag parsing: `dev_parse_args.py` classifies the flag-stripped target into the new `dev-review-pr-number` sentinel, so `42 --full` now offers `/oss:review 42`, a quote or newline in the arguments no longer breaks the gate block, `/oss:review` receives only the bare number, and a missing clean-args sentinel reviews the diff instead of the raw argument text.
  - Checks for the oss plugin through Claude Code's install record instead of globbing the plugin cache, so an orphaned oss version left in the cache no longer offers a `/oss:review` that cannot run.
  - Ships its own severity checklist (`templates/review-checklist.md`) instead of reading the oss plugin's, so review agents and the consolidator apply severity anchors without oss installed; PR/issue-linkage patterns a local diff cannot satisfy are left out.
- `/develop:fix` and `/develop:debug` gate on the real pytest exit code: only exit 1 prints `GATE OK`, exit 4, 5, 127 or any other code prints `GATE ERROR`, and an empty runner command is refused instead of being misread as a reproduced bug. `bin/dev_run_repro.py` now runs the reproduction.
- `/develop:fix` gates:
  - Runs the final gate once when the project's test command is not plain pytest, since the quality stack only runs pytest; a NOT-for or non-Python abort now points to direct editing or the native toolchain, not `/develop:feature`.
  - Part A reports a candidate test that could not run (pytest exit other than 0 or 1, such as a rejected runner) as `! GATE ERROR` instead of letting it pass for "Outcome A: fails already".
- `--team` modes:
  - `/develop:feature` and `/develop:refactor` `--team` runs now execute the Step 5 quality stack and the final gate before the Final Report, and never report the suite green earlier; the feature challenger decision is two-state and the impossible pre-implementation QA challenge is gone.
  - `--team` modes drop the liveness probe and the `*-team-check` sentinel; teammates are watched through armed `agent_watch.py` deadlines (1800 s), and spawn prompts carry `name` and `description` slots with a delta-first first line. `bin/setup_worktree.py` no longer accepts or creates a health sentinel.
  - `/develop:feature` team `sw-engineer` may create new `tests/` files for its own red-green tests; existing test files stay QA-owned.
  - `/develop:fix --team` prompts read `~/.claude/TEAM_PROTOCOL.md` (the `${HOME}` form never expanded inside a prompt; same fix in the feature team prompts and the shared spawn template), no longer send teammates to the lead-facing spawn template, and the health check stops instead of inventing a fresh run-dir timestamp when its sentinel is lost.
  - `--team` in `/develop:feature`, `/develop:fix`, `/develop:refactor` and `/develop:debug` checks for `~/.claude/TEAM_PROTOCOL.md` before creating a run directory and stops with one shared `! BLOCKED` line naming `/foundry:setup` when it is missing — feature no longer offers to silently continue solo, and the other three no longer spawn teammates told to read a missing file. Team spawn blocks also stop when the run timestamp or run-dir sentinel is lost, instead of building empty output paths.
- `/develop:review --worktree` now reviews the last commit: the resolver gains `--committed` (`HEAD~1..HEAD`), because a fresh worktree starts clean at `HEAD`. `resolve_review_target.py` exits 1 for a missing path or a target with no Python file, caps its Python scan at 200k entries, and the review skill stops on that exit.
- `/develop:plan` changes:
  - Keeps `CLEAN_ARGS` in the plan namespace for the slug, keys the depth checkpoint on the goal, lets Revise edit the plan in place, and routes blockers through `AskUserQuestion`; the breaking-change gate revises once and then re-gates.
  - Saves a prose-wrapped feasibility reply to `.temp/develop/` and recovers the role verdicts from that file, replacing the unrunnable `echo "$RESPONSE"` pipeline.
  - Now writes a compaction contract before each gate that waits on you (debug-cycle cap, breaking change, challenger blockers, final Proceed/Revise) and ends those questions with a `/compact` hint naming where the scope findings or plan are saved, so compacting during a long wait resumes without losing the goal or plan path; a crashed run's stale contract is cleared at start and the contract is removed when the plan ends. The effort-sizing and challenger blocks now stop with `! BLOCKED` on a lost namespace sentinel instead of reading paths at the filesystem root, and the plan namespace directory is created private (mode 700), so other users on a shared temp dir cannot read or plant plan state in it.
- `ci-log-extract` fetches, strips and falls back in one self-contained fence and reloads the digits-only run ID; batch mode ships its run fence with an owner stamp so a stale `BATCH_ID` from an aborted run is discarded.
- Issue bodies are fenced as untrusted data, an invalid `dev-upstream` repo override exits 1, `issue_fetch --repo` is validated as `[HOST/]OWNER/REPO`, option-shaped pytest targets are rejected, `--log`, `--record-dir` and the codemap batch output are confined to the working directory or temp dir, plan-mode `--pytest-cmd` is checked against the runner allowlist, and `extract_json_field` caps input at 1M characters.
- The codemap gate, issue fetch and worktree setup wrappers time out (60, 120 and 30 s) and fail closed; new shared-sentinel and wrapper tests cover them.
- The shared agent-resolution fallback tiers for `qa-specialist` and `linting-expert` are `sonnet`, matching their frontmatter.
- The quality stack:
  - Uses `uv run` only when the project has a `uv.lock` and `poetry run` only with a `poetry.lock`, so a project without them no longer fails on a missing runner. It runs ruff through the project's pinned pre-commit hooks when the config pins it, avoiding version drift against CI, and saves the loading plugin's shared directory to a sentinel so later steps stop with `BLOCKED` instead of reading an empty path.
  - Halts (`foundry--quality-stack.md`) on a failing doctest in the separate doctest pass (`GENUINE FAILURE`) and on any other non-zero pytest exit except 5 (`CONFIG ERROR`), instead of recording the exit code and reporting `not-merged` while the run continued.
- `verify_blueprint_audit.py verify` reports an audit-log line nested deeper than Python's recursion limit as a damaged line, like invalid JSON, instead of crashing the whole check.
- The report-delivery hook recognises a `/research:topic` follow-up question that offers `/research:topic plan` as that workflow's own gate, so its report path, title and header-table checks apply instead of being skipped.
- New `bin/dev_batch_gate.py` prints the batch-mode verdict for `feature` and `refactor`; `dev_run_dir.py --persist <skill>` writes the run-dir sentinel atomically; `dev_shared_resolve.py --init` writes the shared-dir and agent-watch sentinels in one call; `dev_test_targets.py --skill {feature,fix,refactor}` reads the runner and run-dir sentinels, and an empty runner exits 1.
- Compaction boundary blocks in `fix` and `review` call `bin/compaction_boundary.py`, and six contract writers pass `--keep-sentinel dev-<skill>-keep-items` instead of reading the keep sentinel inline.
- `/develop:debug` changes:
  - Aborts with `! BLOCKED` when the symptom-mode test path is left unsubstituted or empty, and its timeout handling relies on armed `agent_watch.py` deadlines instead of a sentinel and `find -newer` probe.
  - Derives its file-name slug once after mode selection, so the Step 1-3 analysis, blocker and hypothesis files and the Step 4 diagnosis share one name; issue mode stops with `! BLOCKED` instead of fetching an issue from raw, flag-carrying arguments; the compaction contract keeps the test path; team mode persists its run-dir timestamp; the lead cross-checks competing hypotheses inline, and the Step 1 `sw-engineer` writes its analysis file as a watched deliverable.
  - Drops the partial-install check for `/develop:fix`, which ships in the same plugin and so could never be missing.
- Test-run policy, substitution-token and issue-ID parsing rules are stated once per skill and cross-referenced; `plan` no longer mentions Codex corrections or a Codex design review it never runs.
- `/develop:feature` and `/develop:refactor` stage checkpoint lines and accepted-risk records in `checkpoint.md.rec` and append them with `append_ledger.py`, like `/develop:fix`, so the resume offer has step lines to read.
- `review_impact_tier.py` reads at most 10 MiB of diff-impact JSON; larger input is not parsed and `/develop:review` falls back to the `FULL` lineup instead of holding the whole payload in memory.
- Blueprint hook and manifest:
  - `blueprint-manifest.json` is regenerated with the allowlist gate: 906 of the 936 entries the previous gate admitted stay auto-allowed, including the quality-stack `eval "$RUNNER …"` fences and the `eval "$PYTEST_CMD …"` and `eval "$TEST_CMD"` gates. Only single lines lifted out of those blocks drop out, because their runner variable or `case` context lives elsewhere in the block; the whole blocks still match.
  - The bundled `blueprint-allow.js` refuses a manifest hit that hides a destructive command behind a `case` arm label or inside a function definition (`case x in a) rm -rf /;; esac`, `f() { rm -rf x; }`), which it let through before.

## 0.41.1

- Sync `write-guard.js`: a tracked file never asks, and an untracked or gitignored file asks only for `CLAUDE.md`, `AGENTS.md`, `.claude/settings*.json`, `.pre-commit-config.yaml` and `pyproject.toml`. `.github/**`, `CHANGELOG.md` and lockfiles are no longer protected, so editing a newly created file there no longer prompts on every edit. A protected file that does not exist yet asks once on creation; later writes to it in the same session pass.

## 0.41.0

- `/develop:plan` step tables gain a `Verification` column for simple and staged plans (fix plans already had one), and each saved `Suggested approach` step ends with `— verify: <check>`, so `/develop:feature` and `/develop:fix` receive it.
- `/develop:feature`, `/develop:fix` and `/develop:refactor` with `--plan` (or an inline-generated plan) record the plan file's hash through the new `bin/plan_hash.py` and re-check it first in the Final Report; a change leads the report with `! BLOCKED — plan changed during build`. Detection only: `.plans/` is gitignored, so edits leave no diff, and nothing is reverted.
- Sync the file-handoff protocol: a tool or permission denial that blocked part of a task returns `done_with_concerns`, never `done`.

## 0.40.6

- `/develop:review` and `/develop:fix` follow foundry's non-blocking compaction boundary gate through the shared compaction contract: an `advise` decision continues with the next phase and shows a short one-line `/compact` hint at the next natural pause; only `FOUNDRY_COMPACT_GATE=stop` holds the run until `continue`.

## 0.40.5

- Sync `write-guard.js`: a protected file git already tracks no longer asks before a write, since the write is diffable and revertible; untracked, new and gitignored protected files still ask, and `.claude/settings*.json` and `.pre-commit-config.yaml` always ask.
- Sync the adversarial-loop rule: reviewer briefs that run adversarial shell cases require case files written with a file-editing tool and fake `gh`/`git` binaries.

## 0.40.4

- Keep review coverage and confidence gaps as factual limitations; require a specific user decision for additional review and omit declined requests from findings and final actions.
- Sync the cross-validation protocol, and state in the review consolidator prompt that aggregate `readiness: complete` requires every assessment complete and no open concerns, and that a missing required role or a `null` candidate makes the aggregate `incomplete`, overriding `blocked`, also under a null aggregate outcome.

## 0.40.3

- Sync the quality-gates rule: after each validated adversarial-loop round, print the progress table exactly, with all rows kept and each cell as `old + new`.

## 0.40.2

- Sync the cross-validation protocol: assessment evidence and limits are string arrays, open concerns cover only UNVERIFIED or pending candidates, and an open candidate forbids complete readiness.

## 0.40.1

- Render reviewer attribution with readable role names and square-bracketed ratings, omit execution-origin labels, and display null judgments as “no source judgment.”

## 0.40.0

- Gate existing compaction boundaries with persisted metadata and optional Foundry `compact_gate.py`; append the fix checkpoint before writing its contract. Follow-up questions carry the report path and key outcome, while the final reply preserves the full report header.
- Route skill questions through saved-content and plain-summary delivery without previews, using persisted session/digest ownership metadata and atomic contract writes.

## 0.39.2

- Validate each review candidate against allowed source evidence before publishing findings; retain revision, checks, counterevidence, disposition and durable open concerns through remediation.
- Define source ratings as 1 approve, 2 minor edits, 3 major revision, 4 insufficient-but-promising, and 5 reject only for an evidenced conflict with binding constraints. A completed undecidable assessment (`null`) differs from a missing reviewer; neither implies rejection or approval, and ratings never replace the aggregate verdict.
- Breaking report-intake change: add versioned `review-validation.json` with `source-5-v1` ratings and `REVIEW_V1_PASS` / `REVIEW_V1_BLOCK` / `REVIEW_V1_REJECT_<GROUND>` gate headers. These prefixes deliberately block legacy resolver intake: upgrade the resolver and rerun its report gate rather than stripping the prefix.

## 0.39.1

- Remove shipped repository-API, GraphQL, branch and tag allow grants; new installs use normal permission handling, including routine-read prompts when no other grant matches. Remove shipped GitHub-write and local branch/tag-deletion denies while retaining force-push and mirror-push denies.
- Develop setup preserves existing repository-API, GraphQL, branch and tag allow entries because Foundry may also have installed them; standalone users remove them manually. Foundry setup owns stale GitHub-deny cleanup.
- Add an optional `gh-read` decision lane after blueprint and shape; a missing optional module falls through.

## 0.39.0

- Require the report header in the first follow-up question text or in every eligible option preview before `develop:review` proceeds; record delivery only after the question is shown. When the full header exceeds preview limits, use a compact summary and saved-report path.
- Warn about stale session state and offer a choice; debug/fix hypothesis teammates are read-only, while team edits share the orchestrator worktree and need no separate teammate merges.

## 0.38.7

- Add `--force-if-includes` and mirror pushes to Develop’s explicit force-push deny list. The agent router resolves the newest Haiku model dynamically from environment/cache/API and falls back with diagnostics.

## 0.38.6

- Require evidence-backed findings and completion claims in review and fix; retain representative real-case acceptance, use mocks only as supplementary checks, and do not weaken assertions or requested behavior.

## 0.38.5

- Retry transcript reads for up to two seconds before denying review-header delivery; report the visible-reply character count and distinguish thinking/reasoning and tool output from user-visible delivery.

## 0.38.4

- Keep the report-print exception available and enforce Stop when `develop:review` follow-up is skipped; return a short terminal summary while retaining full findings in the report.
- Account for confidence with two-decimal gap deductions summing to `1 - score`; use `(-0.00)` for nonreducing limits and one residual entry for unexplained shortfall.

## 0.38.3

- Add a native Windows Python launcher and runtime probes, preserving workload arguments and exit status; use portable launcher commands in the existing adversarial-log instructions.

## 0.38.2

- Add a portable `python` fallback for hosts that only provide `python3`; Develop hooks also probe for Node and report once when hooks cannot run.

## 0.38.1

- Require strict score descent for unchanged scope; plateau, increased score, stale evidence or a stricter caller budget stops the loop. Completion questions are conditional on missing decisions or authority, and authorized next actions continue without an unconditional skill menu.
- Remove the arbitrary three-review cap: strict integer score descent bounds reviews while stricter caller budgets still apply.

## 0.38.0

- Record append-only adversarial round logs with a split header and staged-append protocol while retaining historical-reader compatibility.
- Make debug’s hypothesis ledger append-only and select review depth from the Codemap code path rather than diff size. Run the challenger at every diff size; `--challenge` becomes a compatibility no-op and `--no-challenge` disables it.
- List Codex-eligible mechanical findings under Recommended Next Steps; review names candidates for the fix workflow or user and never invokes `bridge:implement` or edits code itself.

## 0.37.1

- Correct Develop’s GitHub repository API allow rule and migrate only the exact obsolete entry in setup.

## 0.37.0

- Add `dev_test_targets.py` to select focused tests from fresh, complete Codemap impact data or fall back to name/import heuristics; record selections in `test-targets.jsonl`. Feature, fix and refactor loops run targeted tests, then require a fresh full-suite gate after any later fix. Agent-watch notifications/deadlines have an explicit timeout fallback.

## 0.36.1

- Correct a stale step reference in `develop:debug` and split long Markdown prose without changing its instructions.

## 0.36.0

- Create worktrees before asking about existing trees, and report a leaked worktree only when creation retries fail with a matching path or branch.
- Warn when loaded plugin paths are stale and clean up report-template attribution.

## 0.35.0

- Deliver Develop’s quality-gate deltas only when Foundry ownership is verified; tests compare the full rule with its reduced delta.

## 0.34.0

- Batch non-overlapping edits and tests into fewer test runs in `develop:feature` and `develop:refactor`; failures bisect the batch, and `--no-batch` opts out. Probe parallel runners, merge doctest collection, retry focused failing nodes and classify isolation failures.
- Breaking report change: use the Final Report Doctests values `pass` / `fail` / `not-merged`, replacing the earlier pass/fail contract; failed merged collection uses a separate doctest pass and reports `not-merged`.
- Repair zsh multi-token runner expansion and pipeline-exit capture across workflows.

## 0.33.4

- Split long helper functions in Develop’s `bin/` modules and add `main()` docstrings; refresh its blueprint manifest.

## 0.33.3

- Move six Codemap test files into `tests/codemap/` and update affected repository-root anchors.
- Expand adversarial review coverage to first-pass inventories, invariant/original/consumer/sibling evidence, finding-origin accounting and the loop-actions schema 2.

## 0.33.2

- Reject CLI-option-shaped Codemap module names before subprocess calls, contain Git-artifact cleanup within the selected repository, atomically replace propagated rules, and handle oversized audit lines without crashing the verifier.
- Make `develop:review` fail closed when its run directory is missing, correct challenger-severity and checklist handling, and surface breaking changes explicitly for background callers without a foreground question path.

## 0.33.1

- Record challenge progress cumulatively and require a later independent review after fixes; keep completion bound to validated rounds and the caller’s source, role and evidence gates.

## 0.33.0

- Add scoped reviewer ratings and a finding-author column to `develop:review`, preserving the aggregate verdict without averaging ratings. Ratings distinguish approval, minor changes, changes required, insufficient evidence and block/reject; missing reviewers remain unrated, and the legend, summary and findings overview travel with the header.

## 0.32.3

- Show cumulative adversarial-loop progress after each completed review while keeping unresolved and unavailable reviews distinct from clean results.

## 0.32.2

- Preserve Codemap package-initializer queries across mixed diffs and Windows/source-layout paths; keep incomplete preflight data partial and legitimate source reads available.

## 0.32.1

- Block the review follow-up until the report exists and its complete header is visibly delivered.

## 0.32.0

- Add an isolated blind-solve reviewer to `develop:review` for feature or mixed changes only when an active plan names an affected module; compare its blueprint with the implementation and report explainable divergences as questions.
- Refresh the review compaction contract and hint before follow-up.

## 0.31.0

- Read Codemap’s shared context live from its active install, remove `--semble`, and retain the standalone path fallback. Add bounded shutdown timeouts to Develop session hooks.

## 0.30.6

- Compress prose and nonfunctional code comments across Develop skills, templates, shared files and rules while preserving frontmatter, headings, code, load paths and functional comments.

## 0.30.5

- Preload deferred task-tool schemas before task-hygiene calls. Clarify OSS PR-scoped versus Develop timestamp-scoped report paths and repair README rendering and anchors.

## 0.30.4

- Include unchanged consumers and the next ordinary user action in workflow reviews; require outcome probes for identity, destination, lifetime, retry and resume assumptions.

## 0.30.3

- Adopt the bounded adversarial convergence procedure for review-and-fix cycles, with validated independent evidence, fresh source snapshots and explicit stop or recovery decisions.

## 0.30.2

- Restore four quality-gate obligations in the Develop rule copy: route files by copy intent, avoid option questions whose actions cannot be executed, merge instruction blocks without losing rules, and record deferred work in the delivered artifact.

## 0.30.1

- Parse skill flags in shared helpers, avoiding zsh’s empty `BASH_REMATCH`; derive feature and plan Codemap targets in `derive_codemap_target.py`.
- Use TSV only for supported query shapes and feature-probe it, falling back to JSON with older Codemap CLI installs.

## 0.30.0

- Add a weighted loop capped at three independent review/fix iterations; stop on plateau or non-convergence, and leave structural findings unapplied until explicit approval for separately scoped work.
- Dispatch reviewers in the background, end the turn and resume on completion notifications; bound inactivity handling to about 15 minutes and retain partial/error outputs instead of silently omitting failed reviewers.

## 0.29.2

- Extract argument-target parsing, review-target resolution and skill-compaction contract writing into tested Python helpers; persist the tried-candidate ledger so resumed debugging uses state that was actually written.

## 0.29.1

- Ship Develop-local Codemap context and gate contracts so standalone installs do not depend on another plugin’s private shared directory; prefer the active install and fall back to file reads when Codemap is unavailable.

## 0.29.0

- Register the shared Bash allow-audit hook in Develop, preserving the existing command decisions while adding an audit trail.
- Record ranked allow-hook decisions and completion/session events, storing command digests rather than raw commands; audit can be disabled, and verification/pruning does not make the log tamper-evident.

## 0.28.1

- Clarify bridge detection, diagnosis containment and JSON recovery contracts, and strengthen helper tests and test-marker metadata.

## 0.28.0

- Add a shipped deny list and permission-merge setup step for Develop, with backup, validation and rollback if settings are malformed.

## 0.27.1

- Replace routine self-review and score-triggered adversarial passes with named-gap triggers; retain findings before presentation filtering and raise feature/refactor effort to xhigh.

## 0.27.0

- Merge paired review dimensions into one spawn, enforce fan-out limits and bound feature iteration by cycle and wall-time caps.

## 0.26.0

- Replace the legacy Codex integration with explicit bridge calls for implementation, advice and review; preserve unavailable behavior and local review fallbacks.

## 0.25.1

- Close sentinel-read hook allow bypasses found by adversarial review while retaining the reviewed read-only command cases.

## 0.25.0

- Add a protected-file write guard to Develop and document the propagated blueprint allow hook in its README.

## 0.24.0

- Add shared stale-lock and worktree healing with repository-root containment; reduce review fan-out to keep total agents bounded.

## 0.23.0

- Add the blueprint-manifest auto-allow hook to Develop while preserving the existing read-only command policy.

## 0.22.2

- Replace runtime test skips with collection-time capability markers and synchronize Develop documentation with current commands and skill roster.

## 0.22.1

- Anchor Codemap index and logs at the Git root, and resolve module names from the index so Develop queries work from subdirectories and do not guess from paths.

## 0.22.0

- Choose a task-fit Codemap route before fix retrieval; use no query for a fully localized edit unless a structural fact or explicit tool request remains unresolved.

## 0.21.1

- Trim overlong comments in Develop workflow scripts without changing commands or functional rationale.

## 0.21.0

- Rank only review dimensions selected by scope and evidence, cap default fan-out at four, and let `--full` run every eligible dimension without widening the scope.

## 0.20.0

- Extract Codemap gating, issue fetching and worktree setup into tested Python helpers, and split team-mode prompts into loadable files. Add a language preflight before pytest runs in projects without Python markers.
- Check review-header delivery in the transcript as a nudge before follow-up; the hard delivery gate arrives later.

## 0.19.1

- Add shared-path fallback guards at every resolver call so zsh and broken installs cannot silently use an empty path.

## 0.19.0

- Add `/develop:setup` to install and clean up only Develop’s namespaced rules without editing settings or another plugin’s rules.

## 0.18.5

- Use closed option sets for Develop’s scan-source and spec-type values, deriving command choices from the accepted values.

## 0.18.4

- Resolve shared files from Develop’s own installed plugin rather than Foundry’s cache or user-level skill links, allowing standalone use.
- Ship Develop-local quality-stack, Codex and validation/handoff instructions so standalone workflows retain those protocols.

## 0.18.3

- Repair shared-shell state and sentinel handling so Develop workflows retain paths and flags between calls.
- Add explicit `--issue N` mode and improve report/header and sentinel recovery paths.

## 0.18.2

- Add a fail-open, expiring hook that blocks an active review follow-up until its report file exists; printing and delivering the header remains a skill obligation.

## 0.18.1

- Keep report header table cells on one physical line so long values cannot break the rendered table.

## 0.18.0

- Add `--worktree` to feature, fix, debug, refactor and review; edits run in a HEAD-based worktree and report its branch/path for manual integration. Plan remains read-only and does not accept the flag.
- Worktrees start from committed `HEAD`; debug diagnoses and review reports return to the main tree for manual integration.

## 0.17.4

- Require Develop review to print its report header before asking the follow-up question.

## 0.17.3

- Label injected structural context as `codemap-py` throughout Develop and keep debug-to-fix result matching in sync.

## 0.17.2

- Migrate Develop’s structural context and test-impact calls to the `codemap-py` CLI while preserving existing preflight behavior.

## 0.17.1

- Point Develop’s Codemap wrappers and fallback paths at the dual-runtime `codemap-py` package.

## 0.17.0

- Propagate the sentinel-read allow hook to Develop so pre-canned read-only state reads no longer trigger avoidable permission prompts.

## 0.16.2

- Use Codemap `diff-impact` for function-level review context; remove bare-module calls to `fn-rdeps`/`fn-blast` while retaining module-level `rdeps` queries.

## 0.16.1

- Render YAML report metadata as a two-column Markdown table while retaining machine-readable YAML in the saved report.

## 0.16.0

- Add the session ID to temporary sentinels so parallel sessions and projects do not share state.

## 0.15.8

- Move the source directory to `plugins/cc_develop/` while preserving the installed `develop:` namespace.

## 0.15.7

- Review public API changes against neighboring symbols and established naming, placement, parameter and return-shape patterns.

## 0.15.6

- Make Codemap helper loads version-proof and correct build/rebuild wording across Develop’s shared gates.

## 0.15.5

- Use `cat` for shared-document loads so documented shell permissions survive plugin updates, remove a superseded team-prompt copy and ship a Develop permission-allow manifest.

## 0.15.4

- Compress Develop’s Markdown prose while preserving commands, code, frontmatter and functional annotations.

## 0.15.3

- Align Develop’s issue-ID routing and remove a review flag step that the parser did not support.
- Recover the final top-level JSON object from helper output and repair router timeout handling.

## 0.15.2

- Add explicit `--help` and argument validation to Develop’s bin scripts.

## 0.15.1

- Move shared Codemap context and currency gates into the provider contract while keeping Develop’s flags and graceful fallback in its own wrapper.
- Change Develop’s plugin license to Apache-2.0.

## 0.15.0

- Use indexed symbol spans for targeted edits in larger files; fall back to full reads when spans drift or replacement text is ambiguous.

## 0.14.0

- Reuse test-impact results from debug in fix while the index remains current; size plans from structural dependency and coupling data.

## 0.13.0

- Batch Codemap preflight queries for Develop review in one process and extract the query builder into a tested Python helper.

## 0.12.2

- Prioritize Codemap results in reviewer prompts; recognize direction-scoped `query_complete` with the legacy `exhaustive` alias and invoke the Semble companion when available for incomplete context or a missing index.

## 0.12.1

- Document that Develop never auto-invokes OSS skills and the shared quality loop escalates to `develop:review` only when a concern signal warrants it.

## 0.12.0

- Add per-skill compaction contracts to Develop review, feature, fix, refactor and debug so the workflow can resume from persisted state after context compaction.
- Add `--keep` context preservation and harden argument parsing for tokenized and quoted values.

## 0.11.7

- Skip the default challenger on small single-file changes while allowing `--challenge` to force it; `--no-challenge` still disables it.

## 0.11.6

- Fix cross-platform runner handling, test ordering and flag spelling across feature, fix, refactor and debug.
- Gate characterization tests on unmodified source before refactoring, then rerun the same tests afterward. Failed or no-test prechecks require recovery, explicit acceptance of proceeding without a safety net, or abort.

## 0.11.5

- Persist shell state between calls so Develop review retains its selected target and shared path, while feature keeps its Codemap module target.

## 0.11.4

- Synchronize Develop’s agent router with the canonical implementation, enforce source-drift checks and add SessionStart agent indexing with optional OpenAI-embedding/Anthropic matching and fallback.

## 0.11.3

- Correct Foundry detection in Develop’s agent fallback so installed specialist agents are no longer silently replaced by general-purpose agents.

## 0.11.2

- Verify the user’s premise before debugging, and use a synthesis-only general agent to consolidate local review findings.

## 0.11.1

- Remove self-evident shell comments from Develop skill bodies while preserving comments that explain constraints.

## 0.11.0

- Restore missing/stale Codemap index gates in debug, feature, fix, plan and refactor, and document automatic build/rebuild prompts.

## 0.10.9

- Require resolved literal paths in reviewer prompts and preserve agent descriptions when the router rewrites dispatches.

## 0.10.8

- Clean feature/refactor team sentinels on exit, move trigger/skip guidance into skill descriptions and surface strict Codemap failures.

## 0.10.7

- Add two-tier Codemap currency checks and wire missing/stale-index gates into all six Develop workflows.

## 0.10.6

- Query direct reverse dependencies before blast-radius results in Develop review, and warn when Codemap context is unavailable.

## 0.10.5

- Query direct function callers before transitive impact and move feature team/report plus review consolidator prompts into loadable templates.

## 0.10.4

- Consume Codemap `test-impact` to select affected tests in feature, fix and refactor, falling back to the full suite; record query counts, completeness, coverage caveats and gaps.

## 0.10.3

- Add Codemap preflight checks to Develop review so index materialization and per-agent queries are explicit before findings are written.
- Refresh changed Codemap files incrementally and query richer function, test and documentation context before review findings are written.

## 0.10.2

- Remove comments that merely restate Develop workflow commands while preserving rationale and behavior.
- Add a `Title` field to report metadata.

## 0.10.1

- Classify changes by intent, including chore work, and align report metadata with explicit cosmetic-through-critical severity sections.

## 0.10.0

- Add premise verification before Develop workflows form a diagnosis or design; review findings must cite file and line evidence and meet the source threshold.

## 0.9.4

- Honor `CODEMAP_INDEX_DIR` in Develop’s Codemap consumers, allowing indexes outside the default project cache.

## 0.9.3

- Migrate debug, feature, fix and refactor to the shared skill-driven argument parser; persist parsed flags in per-skill and compatible legacy temp files instead of caller-side eval blocks.

## 0.9.2

- Add trigger and skip metadata to Develop skills, and clarify Python-project eligibility and CI-only failure handoffs.

## 0.9.1

- Persist run-directory and parsed-argument values across fresh shell calls, and derive Codemap targets from the active traceback or symptom.

## 0.9.0

- Add the shared argument parser, automatic Codemap context with strict/off overrides, and safer issue/test helper argument handling.

## 0.8.1

- Replace the pinned Haiku model ID with the `haiku` alias in Develop’s agent router.

## 0.8.0

- Add `--repo` to feature, fix and debug issue fetching and parse it in refactor for consistency; add two-wave feature teams and per-agent debug health sentinels. Persist plan flags across calls, bound plan/debug dispatch depth and distinguish public breaking changes from internal signature-change risks.

## 0.7.5

- Pass the resolved diagnosis path directly from debug’s follow-up question into `/develop:fix`.

## 0.7.4

- Update Develop’s runtime and documentation references to the consolidated Foundry setup entrypoint.

## 0.7.3

- Update Develop’s Codemap references to the unambiguous `scan-codebase` and `query-code` skill names.

## 0.7.2

- Remove a trivial Codemap flag helper in favor of direct skill prose and extend the plugin’s hook and workflow regression coverage.
- Use inline doctests for simple feature contracts and example scripts for complex ones before converting them to formal pytest tests.

## 0.7.1

- Persist and reload the Codex output path across shell calls, and distinguish failed reviewer outputs from roles that were legitimately skipped.

## 0.7.0

- Replace Develop shell utilities with cross-platform Python CLIs and update skill callers; keep only permitted shell wrappers.

## 0.6.2

- Narrow debug tool permissions, remove debug/feature effort overrides and update test/configuration support.

## 0.6.1

- Restrict Codemap scans to the project tree and cap them at 2,000 Python files; sanitize project and sentinel names, validate issue IDs and pytest commands, parse diagnosis paths without shell evaluation, and reject missing diagnosis files.
- Add a non-Python preflight to feature; feature's lead or software engineer owns primary red-green tests, while QA adds edge-case and regression tests after implementation. In fix, retain the challenger on diagnosis handoff, stop for a decision without a reproduction path, and preserve pre-existing regression tests.
- Gate mixed feature/refactor goals and broad refactors spanning 3+ modules, 5+ files or any public-API rename; require a scope decision before proceeding.

## 0.6.0

- Extract structural scan logic into `codemap_scan.py`; add pytest-gate, short-run and worktree shell helpers and connect their skill callers.

## 0.5.3

- Add plugin-owned helpers for issue fetching, shared-path resolution, run directories and Codemap flags; reduce repeated shell parsing in Develop skills.

## 0.5.2

- When review receives a PR-like argument, detect whether OSS is installed before routing and ask explicitly when its PR workflow is unavailable. Treat pytest exit 5 as a no-tests/collection condition, cap refactor cycles, and author new QA reproduction tests only when no relevant existing test is found; strengthen weak existing tests instead.

## 0.5.1

- Fix Develop’s shared-path guard so SemVer rules resolve correctly before a fix workflow uses them.

## 0.5.0

- Standardize report YAML headers, add the report path, list challenger in review fallback roles and adjust shared-path fallback handling.

## 0.4.0

- Accept full GitHub Actions URLs in `--ci-run`, extract CI log handling and inline plan generation into shared helpers, and repair feature team-mode dispatch and fix-plan initialization.

## 0.3.15

- Remove the explicit `opusplan` model override from Develop review so runtime model selection applies.

## 0.3.14

- Limit deprecation checks in Develop review to public API surfaces.

## 0.3.13

- Separate temporary reviewer handoffs from final reports under `.reports/review/`; the consolidated Develop review names the source handoff files.

## 0.3.12

- Add the breaking-change gate to fix and plan work, and preserve the confirmed diagnosis in debug/fix handoffs.

## 0.3.11

- Add `--team` modes with explicit reviewer/teammate dispatch and keep the shared quality-stack and Codemap contracts aligned with their callers.

## 0.3.10

- Keep issue-ID normalization and fetching in one shell call, repair Foundry fallback paths, recognize team flags, and distinguish workflow routing metadata.

## 0.3.9

- Extract reusable preflight handling; detect unsupported flags and ask whether to abort or continue ignoring them.

## 0.3.8

- Make Codemap and Semble opt-in with explicit flags; strict preflight stops with a clear status when a requested tool is unavailable.

## 0.3.7

- Extract task-hygiene instructions for reuse across Develop workflows and bound agent-router matching with a five-second timeout.
- Parse `--plan` and `--diagnosis` handoffs in fix/refactor and fail fast when the referenced file is missing. Offer Codemap’s optional Semble companion query only when structural coverage is incomplete, then combine reverse-dependency results.

## 0.3.6

- Add a three-tier agent-router fallback: exact installed agent, optional LLM-selected local role, then `general-purpose`. Require a selected follow-up skill to run in the same turn.

## 0.3.5

- Require analysis agents to self-check claims and coverage, and route low-confidence work for adversarial review when available. Debug issue mode fetches the issue first and runs a referenced test before falling back to the full suite when the path is absent or invalid.

## 0.3.4

- Centralize Codemap context and task hygiene in shared Develop files; add challenger coverage and reliable `--plan`/`--diagnosis` parsing across applicable modes.
- Protect existing plans with a counter suffix instead of silently overwriting them.

## 0.3.3

- Reconcile existing tasks before creating new ones and correct the plugin-prefixed workflow dispatch and scope boundaries.

## 0.3.2

- Run a read-only adversarial challenger across Develop’s six workflows by default; `--no-challenge` skips the extra review.

## 0.3.1

- Accept issue identifiers with or without a leading `#` in feature, fix and debug commands.

## 0.3.0

- Keep local review in `develop:review` and reserve `oss:review` for pull requests; integer input to local review now redirects to the PR workflow.

## 0.2.1

- Extract agent fallback and test-runner detection into shared sidecars, add a bounded refactor cycle cap, and reuse Codemap blast-radius context for multi-file work. Missing Codemap indexes now return a failing status so callers can gate correctly.

## 0.2.0

- Separate `PYTEST_CMD` from the project test runner and detect the repository’s runner before testing. Add `--plan` and `--diagnosis` handoffs, early exit-code gates, and persisted checkpoints to feature, fix and debug flows. Review loops now stop when findings stabilize.
- Persist structured plans with feasibility review/resolution and Codex validation before implementation.

## 0.1.0

- Establish the standalone Develop plugin with feature, fix, refactor, plan and debug workflows under its own namespace.
- Extract shared branch-safety, quality-gate, review-loop and Codex-delegation instructions for Develop workflows to reuse.
- Remove the former Foundry Develop skill copy after moving its workflows into the plugin.
- Add `develop:review` for local Python files, directories and diffs, with six scoped specialist roles consolidated into a report.
- Add external-API detection/fetch/citation checks, surfaced assumptions and five-axis feature/fix quality scans.
- Inject optional Codemap hotspots and dependency/reverse-dependency context into reviews, with risk tiers.
- Remove Foundry as a required dependency; absent named agents fall back to `general-purpose` with role descriptions.
