# Changelog

## 0.94.8

- **`/foundry:humanizer` reports more single tells**: one title-case heading, curly quote, vague attribution or stock phrase such as `serves as` or `Moreover,` was ignored in an otherwise clean passage, and it now also edits a single claim credited to unnamed "experts" or "observers". Two or more flagged patterns in one sentence are reported too. A listed word used in its literal sense, and title case or curly quotes used throughout a document, are left alone.
- **`/foundry:calibrate --local` loads all files of the tested plugin**: mode files, and the reference files of `research:data-steward` (requires `research` plugin), were refused when tested from a source checkout, so the target ran without that guidance. It also binds instructions with the checkout's own binder, so changes to it are what gets tested.
- **`/foundry:calibrate` tests the vitality agents on saved data**: `oss:repo-warden` and `oss:gh-scraper` (require `oss` plugin) no longer decline their test questions for missing session files.
- **`/foundry:calibrate` covers more skills**: `plugins` and `skills` runs now also test `/research:kaggle`, `/codemap-py:debrief-coding`, `/foundry:distill prune`, `/bridge:advise`, `/bridge:implement`, `/bridge:review`, `/bridge:result`, `/colab-session:run`, `/colab-session:status`, `/jobs-runner:run` and `/jobs-runner:cleanup` (each requires its plugin). They were missing by oversight. The tests use saved output, so nothing is rented, uploaded or sent to Codex by the tested skill. Skills left out are listed with the reason.
- **`foundry:creator` can review a draft without an outline**: it checks the format rules only and says what it did not review, instead of printing that the outline is missing and reviewing anyway. It leaves out style advice you did not ask for, and names the reason for every `critical` rating.
- **`foundry:doc-scribe` rates findings by consequence**: a missing docstring or a wrong example is `medium` unless it breaks a workflow, loses data or creates a security risk. A true but brief description is no longer a finding when docs are checked against the code.
- **`/foundry:distill prune` compares memories with your whole `CLAUDE.md`**: with two or more projects it read only the first 40 lines and could miss a duplicate.

## 0.94.7

- **Approvals survive a compaction**: after a compaction, automatic or typed as `/compact`, a pending push or `gh` approval and an `/oss:resolve` (requires `oss` plugin) run approval stay valid until they are used or expire, so you are not asked for them again. A new start, a resume and `/clear` still remove the session's pending approvals. A push or `gh` approval now works only in the session you gave it in: a fork of that session has to ask you again.
- **A failing guard blocks the command**: when the push guard or the GitHub write guard crashes or times out, the Bash or Monitor call is now blocked instead of running unchecked. This needs Claude Code 2.1.295 or later; without Node.js the guards still do not run.
- **`xargs` commands ask first**: `/foundry:setup` removes the shipped `Bash(xargs:*)` allow entry. `xargs` starts any program, so the entry also approved commands that ask on their own, such as `echo remove origin | xargs git remote`. Expect a prompt when an `xargs` command is run outside a pre-approved skill step. An identical entry you added yourself is removed too.
- **Fewer questions about read-only commands**: `commit-guard` no longer asks when a review reads part of a file from git with a `sed` pattern range, such as `sed -n '/^## A/,/^## B/p' <(git show main:CHANGELOG.md)`, or when `comm`, `nl`, `pgrep` or `which` is used with an option beside a git read or the word `git`. A `sed` script that runs a command or writes a file still asks, and a push inside such a command is still blocked.
- **Narrower `git remote` allow rule**: `/foundry:setup` replaces the shipped `Bash(git remote:*)` entry, which also matched `set-url` and `add`, with four read-only forms (`git remote`, `git remote -v`, `git remote get-url`, `git remote show`), and removes the unused `Skill(calibrate)` entry. An identical entry you added yourself is removed too. Setting up an older version of another plugin puts the broad entry back; update that plugin and set it up again.
- **Two sessions no longer erase each other's parked items**: `/foundry:session park` and `drop` do not write when the list changed after they read it. They redo the change on the new list, and after a third refusal they say that the item was not parked or is still parked. `list` shows parked items as plain bullets.
- **`/foundry:investigate` reads its own flags and the current hook logs**: its own flags such as `--fast` are no longer reported as unknown, and the log search now covers the project's hook error log and `~/.claude/logs/`, ignoring case. The final report step now finds the run directory, so it includes the Codex and `foundry:challenger` review findings.
- **`/foundry:audit` runs the full check list of the scope you name**: one table now lists the checks of each scope and adds those that scoped runs were missing; the `agents` and `plugins` scopes now include the roster boundary check.
  - The commands printed after `--consolidate` and `--upgrade` now work: one `/foundry:manage update … --local` line per file to change, hand edits listed apart, and `/foundry:calibrate <agent> --full`. `--upgrade` now compares an agent before and after a change on the same calibration problems.
  - `--efficiency` agents have a deadline, so a stalled one is reported.
  - Fewer false findings: files under `node_modules` are skipped, and repeated question calls no longer count against the four-question cap.
  - `Fix ALL` can ask every open decision, four questions per call, without a limit on the number of calls.
  - The report no longer says that `/foundry:setup` copies the fixed configuration to `~/.claude/`; plugin changes arrive with a plugin update.
- **`/foundry:calibrate rules` asks before it starts**: it now shows the same confirmation as the other category runs.
- **`/foundry:distill` eager runs**: `memory` and `external` now say that `--eager` is ignored there, `prune --eager` no longer starts analysis agents whose results it did not use, and a project whose scores never arrive is listed as not analysed.
- **`/foundry:manage` handoffs**: `foundry:sw-engineer` now accepts the new agent or skill file that `create` asks it to scaffold, the skill scaffold says that `disable-model-invocation` also blocks `Skill()` calls so such a follow-up is printed for you to run, and a trivial update, rename or delete no longer suggests routing calibration.
- **`/foundry:brainstorm breakdown` leaves the tree file unchanged** after its first question; the spec records your choice.
- **Agent routing sends descriptions less often**: with OpenAI routing turned on, agent descriptions go to OpenAI only when a requested agent is missing, and saved embeddings are reused for the rest of the session, instead of being requested on every spawn of a non-built-in agent (unmeasured). An agent added during the session is still found at once.
- **Agent advice corrected**: `foundry:linting-expert` no longer rewrites `== None` or `== True` to `is` without checking the value; NumPy and SQL comparisons stay, a pandas null check becomes `.isna()`, and the finding is `low` or `medium` unless the code shows a wrong result. Other agents:
  - `foundry:sw-engineer` flags long parameter lists at the project limits (more than 7 required or 12 in total, or 3 or more positionals of one type) instead of from 4 parameters.
  - `foundry:sw-engineer`, `foundry:solution-architect` and `foundry:qa-specialist` now name the reviewed module in their Codemap query (requires `codemap-py` plugin), and `foundry:qa-specialist` and `foundry:perf-optimizer` also the test fixtures.
  - `foundry:qa-specialist` no longer sends dead-code questions to agents that do not handle them.
- **`/foundry:humanizer` keeps pull request body structure**: it no longer reports or changes headings, lists, tables, code or the footer of a pull request body, only the wording.
- **Permissions guide matches what ships**: `permissions-guide.md` lists the whole deny list and the narrow `find` and `sed` entries, and names real settings (`autoCompactEnabled`, `autoCompactWindow` and `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` instead of `autoCompactThreshold`, which does not exist), current `teammateMode` values and current model names. The global instructions drop the same setting.
- **Long-output warning starts at about 30 KB**: the size check on `.reports/` and `.temp/` Markdown now counts 3 bytes per token, so it warns from about 30 KB instead of 40 KB. Token estimates of the code-block extraction scan rise the same way.
- **Fewer hook starts after tool calls**: the lint and long-output hooks now start only after `Write` and `Edit` instead of after every tool call (unmeasured).

## 0.94.6

- **Advisor stays available after its turn-off date**: Claude Code retires the advisor tool from January 5, 2027. `/foundry:setup` now adds `CLAUDE_CODE_ENABLE_DEPRECATED_ADVISOR=1` to the `env` of your settings, so the review loop can still ask it for a redesign opinion. A value you set yourself is kept. It needs Claude Code 2.1.353 or later and a restart.
- **`/foundry:audit` can run its command-rebind check again beside the secret guard**: with `jobs-runner` or `colab-session` installed, the check was refused as printing every environment variable, although it only searches plugin files.

## 0.94.5

- **One progress table for the whole review loop**: when a review loop continues in a linked run, the table now shows every round since the first one, numbered through, instead of starting again at round 1. Repeats of problems from earlier runs are counted as old, so a loop that keeps finding the same weak spots is visible.
  - After every recorded round the reply has to show that table. If it is missing or incomplete, the turn continues once per round so that it is printed, also after a compaction or an interrupted turn.
- **A review loop that no longer improves ends**: until now every continuation of a loop started its comparison again, so a loop could go on for many rounds although its score did not fall. Now all linked runs count as one series. When a full review of changed code scores the same or more, or falls by less than half twice in a row, the helper refuses another full review. You choose between removing the part that keeps failing, going back, or accepting the rest as limits.
  - A redesign has to remove logic. When a later round names the same component again, more patches are no longer offered. The redesign question names at most the three heaviest components.
  - A fresh reviewer checks each batch of fixes on its own before the next full review. A serious new defect in it means that the batch is taken back.
  - The shares now also count defects that a fix brought back and older problems that a review had overlooked, so poor fixes are no longer hidden behind the repeat count.
- **Repeating findings lead to a redesign question**: when repeats of earlier problems exceed 15% of the findings that were open in the last earlier round of the same scope, the review loop no longer goes on patching those components. It names them, gets a second opinion on a redesign when one is available, and asks you to decide. Before, that question came only when one finding was open for the third time.

## 0.94.4

- **Audit checks no longer pass on files they cannot read**: the `/foundry:audit` checkers now name such a file and fail instead of counting it as clean, invalid UTF-8 no longer crashes three of them, and `check_spawn_prompt_vars.py --scan-dir` stays inside the given directory and also accepts a single plugin or `.claude`.
- **Force-push block holds on a slow machine**: the command guards no longer rescan the remaining words at every nested wrapper such as `find -exec find -exec …`, so such a command is far less likely to run out of the inspection budget and be answered with a permission question instead of the block.
- **Timing report on Windows**: the session profile reads its log as UTF-8 there, so a non-English character no longer stops it or shows up garbled.
- **Same result on a busy machine**: the efficiency, gap and cost-comparison reports now give `git` 30 seconds instead of 5 to 10, and the choice between two equally ranked cached plugin versions no longer depends on directory order.
- **Orphaned-script check reads each page once**: `check_orphaned_bin.py` reads every Markdown file once for all scripts instead of once per script; its findings are unchanged.
- **Rules against flaky tests**: the Python testing rules now say how to keep a test independent of order, date and machine load, and how to write a refusal test that can fail. The code rules ask for a time limit on every child process, an explicit text encoding, and a fixed order wherever the first hit decides.
- **Two audits in one second stay apart**: `/foundry:audit` and `/foundry:distill` runs that start in the same second now get separate run folders instead of ending with an error, and the executables scan of `/foundry:distill` stops when no run folder can be made instead of making one of its own.
- **Audit and distill wait for a slow disk**: `/foundry:audit` and `/foundry:distill` give their local `git` calls 30 seconds, so a busy machine no longer loses the churn signal or the memory directory, and `/foundry:distill` stops with a clear message when copying a file on macOS takes longer than that.
- **Bridge found beside a damaged install**: one cached bridge version that cannot be read no longer hides a usable one, so the Codex steps are not skipped.

## 0.94.3

- **Codex calibration and audit briefs**: `/foundry:calibrate` Codex scoring no longer runs as an adversarial review, so its scores are not directly comparable with earlier runs. The low-confidence audit's Codex brief no longer states the prior confidence score or its deductions. Calibration rows now record `codex_scorer`, so earlier review-scored runs are not read as a trend against new ones.
- **Neutral hypothesis briefs**: `/foundry:investigate` asks Codex to test the top hypothesis as a claim that may hold or fail.

## 0.94.2

- **Rented-job results are kept**: the session-end sweep now also skips `.temp/jobs-runner/`, where `jobs-runner` saves result files that only another paid run could produce again.
- **Redesign advice for findings that keep coming back**: after every review round, a stopping one included, a convergence loop now groups `medium` or higher findings still open for a third round, counted across linked runs, and sends their history (what was found, what was tried, why it did not hold) to the advisor tool or to Codex (requires `bridge` plugin) to weigh a redesign against more patches. The answer reaches you per group in the loop's redesign question, and you still decide; with no advisor or Codex available the question says so. At most one consultation per round and six across linked runs. A new read-only `--long-unresolved` report in the loop helper lists those findings and the rounds they were open. A third fix of the same finding is now refused also when its earlier occurrences were in linked runs, until the user's decision on it is recorded with the fix, and a repeat from a linked run needs a recorded root cause. Rounds recorded before are not judged again.

## 0.94.1

- **Audit reads plugin detail pages**: the README drift check now also scans a plugin's `docs/*.md` pages for `bin/` script references that no longer exist, so a slimmed README that links its detail pages cannot hide stale references there. Check 41 (LLM-first formatting) skips those user-documentation pages, like it already skipped READMEs. Check 24 (skill sequence compatibility) now also checks the workflow chains written on those pages and in the root guides, so a renamed skill in a moved sequence is flagged instead of passing silently.

## 0.94.0

- **Session-end expiry stays inside Foundry's own folders**: the 30-day sweep now acts only in an artifact root that carries a `.foundry-owned` marker, which Foundry adds once the root holds its own run layout (timestamped run folders, `pr-<N>` review folders, or `bridge`, `colab`, `gh`, `codemap` folders). Other content under `.cache`, `.temp`, `.experiments` or `.developments`, such as model weights or another tool's results, and `.plans/blueprint` are no longer deleted; delete the marker to stop expiry in a root. Existing run folders in marked roots expire as before.
- **See what the session-end sweep removes**: each sweep now logs, per artifact root, how many files and folders it removed to `~/.claude/logs/sweep.jsonl`. `FOUNDRY_SWEEP=paths` also lists the removed paths, `FOUNDRY_SWEEP=dry-run` lists what would expire while deleting nothing and adding no marker, and `FOUNDRY_SWEEP=off` silences the record.
- **No maintainer-only rule on user machines**: the `.claude/**` editing rule (plan-mode gate, post-edit checklist, cleanup-hook notes) is no longer part of the shipped rules, so `/foundry:setup` stops linking it into `~/.claude/rules/` and it no longer loads when you edit your own `.claude/` files in other projects. It stays as this repository's own project rule, and the global instructions no longer point at it. Existing links to it are removed by the next `/foundry:setup`.

## 0.93.0

- **Routing calibration tests the fallback agent**: `/foundry:calibrate routing` now lists `general-purpose` in the roster the selectors see and generates two fallback answers (one where no specialist fits, one lookalike that tempts a specialist pick). Scoring separates a missed specialist (fallback picked where a specialist applied) and over-routing (specialist picked for a fallback task) from specialist-vs-specialist confusion, and the report and `result.jsonl` carry `specialist_miss_rate` and `over_route_rate`. Routing rows from earlier runs lack both fields, counted a missed specialist as an ordinary wrong pick and had one fallback problem instead of two, so `routing_accuracy` before and after this change is not comparable. At the fast size of 5 problems only 3 specialist answers remain, so some coverage goals are recorded as unmet.
- **Spend guards for spawned agents**: a new `agent-spend-guard.js` hook denies an `Agent()` spawn that names no `subagent_type`, so web lookups and other quick jobs stop falling back to a general-purpose agent on the session model (105 such spawns in 30 days, 44 of them on Opus). Each spawned agent also gets a tool-call budget counted atomically per agent: one warning at 320 calls, then every tool except `Write` and `SendMessage` is denied after 400 calls, a typed spawn included, so the agent saves its result, reports and ends; 20 calls later those are denied too and the hook asks Claude Code to end that agent's turn (`continue: false`, documented to stop only the subagent; not yet observed live, so the denial stays as the fallback). `FOUNDRY_AGENT_CALL_CAP` changes the cap and `0` turns it off. The main conversation is never counted. (unmeasured)
- **Review loops default to 4 rounds**: a convergence loop started by a skill workflow, or by a request that names no clean-acceptance goal, now stops after 4 review rounds past the baseline when no round budget is stated, reports the open findings and asks before going on; an unconfirmed delta review at the limit stops it the same way. A request to repeat until clean or to resolve all findings keeps the strict-decrease bound with no default. Every plugin's copy of the loop rule carries it. (unmeasured)
- **Advisor calls state a reason**: the global instructions require one `Advisor reason:` line before each advisor call, on a multi-step task one call before the approach and one before done (a short task needs none), and no second call on an unchanged decision. (unmeasured)

## 0.92.2

- **Untrusted fence**: the failure report from `mine_transcript_failures.py` now defuses every spelling of the closing marker (upper case, repeated spaces, numeric character references), not only the exact lowercase form; `untrusted_wrap.py` exposes the one shared neutraliser (`neutralise_closers`, with a `keep_separator=False` form) that develop, research and colab-session now copy, and its command-line mode now writes UTF-8 to stdout and stderr on every platform.
- **GitHub allow rules**: the shipped allow list no longer pre-approves `gh api repos/*`, `gh api graphql:*` or `gh api search/*`. A settings allow applies before the write guard and the gh read lane, and those globs also matched writes, `--hostname <host>` and `-F key=@file` (file contents sent to a named host); the read lane still frees the plain `gh api` reads they covered. `/foundry:setup` removes the three entries from existing settings.
- **Loop review scope**: every round of a convergence ledger now declares its review `scope`, `full` or `delta` (ledger schema 4; schemas 2 and 3 load and record as before). A round is compared only with the latest earlier round of the same scope, so a delta review that shrinks by construction no longer reads as convergence and a full review after delta reviews is held against the last full review; two consecutive slow readings of one scope still stop the loop. A delta review with nothing open reads `delta-unconfirmed` and is never clean or early-stop eligible: a full review must confirm it. The `--progress` share lines name the round they compare with.

## 0.92.1

- **Dependency checks** recognize Python negation and known settings for `autoflake`, `docformatter` and `phmdoctest`. Index overrides, unknown sources and unresolved requirements files still block automatic installation.
- **Safer setup and state helpers**: setup backs up the live policy's bytes instead of its link, so a later cache purge cannot empty the backup; a Codex quota stop survives parallel audit probes; reverting a rule snapshot keeps hard links and handles non-UTF-8 text; ledger appends refuse FIFOs and other non-regular files and add a missing final newline; state writes work with very long file names.
- **Confined run state**: end-of-skill contract clears, the audit preflight, `calibrate`, the investigate ledger, audit efficiency warnings and sentinel writes go through helpers that replace a planted link instead of writing through it; the sentinel writer gains an append mode. The session-directory check refuses a `<skill>-state-<session>` entry that is a link, not a directory or owned by another user, and accepts links at or above the temp root. A checkpoint whose owner stamp cannot be read is kept instead of cleared, a stamp holding only a valid session ID lets its own session clear it, and ledger appends refuse foreign-owned or multiply linked files. A failed checkpoint write keeps the previous owner stamp, a checkpoint with an unreadable or invalid stamp is kept by every guarded writer, and a lone `-h` is the only argument that prints help.
- **Local calibration**: `calibrate --local` runs source agent and skill files with the helpers, mode files and documents of the same checkout, not the installed copies.
- **Audit, preflight and session checks**: accented and non-Latin test paths reach the Windows `codemap-py.cmd` launcher for fixture queries; the dead-fragment check handles very deep trees; the capability A/B step rejects an empty decision file; the handover sweep reads metadata only from closed frontmatter; the quality stack no longer needs `iconv`; the compaction contract documents the command that clears a finished skill's checkpoint.
- **Programs from `PATH` only**: `git`, `uv`, `pip-audit`, `pre-commit` and the Codemap CLI resolve from `PATH` alone in every foundry helper. On native Windows the untrusted-code guard, the worktree repair helper and the other helpers no longer run a program of that name that merely sits in the current directory, `.exe` is preferred over `.cmd`, a missing program is reported instead of run by a bare name, batch-launcher arguments are quoted, and timed children stop with their whole process tree at the deadline. A new pre-commit check, `check_program_launch.py`, flags bare program launches, `shutil.which` and unbounded timed children in plugin helpers.
- **Codemap contract load**: the shared Codemap contract is delivered through the plugin-root renderer, so the bootstrap token in the provider's executable block never reaches the shell raw.
- **Perf optimizer checkpoint**: `perf-optimizer` stops before editing when it cannot snapshot the working tree, instead of falling back to `HEAD` and discarding the user's uncommitted edits on a regression revert. Setup's `CLAUDE.md` copy steps keep their pre-approved entries.
- **Review loop**: older ledgers and approved continuations replay correctly, a carried finding no longer stops a continuation as a new regression unless its severity or kind changed, and a finding counts as resolver-made only on causal evidence; a continuation must keep or independently close every open finding of its prior, including one an intermediate ledger left out or reclassified and one its direct prior closed only in a self-review round.
- **Changelog entry comes first**: the intended change is recorded under `## Unreleased` as `- TODO:` once planned, becomes `- WIP:` when work starts and the final entry after verification, so delegated or interrupted work no longer ships without one.
- **No tests of static content**: implementation tasks and the engineering and QA agents no longer write or request tests that only check a CI YAML, config, manifest, Markdown or source file for lines or keywords; tests cover runtime behaviour.
- **Deprecated APIs flagged**: the engineering agent no longer adds a deprecated API silently; when no current alternative exists it flags the use and asks you to approve it before keeping it.
- **Bridge availability**: `check_bridge.py` reports the Bridge plugin as missing when its shared program-lookup helper is absent from the install, instead of finding the install usable and failing at the first dispatch.

## 0.92.0

- Cross-OS coding and test rules name four ways code that passes on macOS and Linux fails on Windows: a per-OS branch with a different contract, a long script passed as an argument, asserted OS error text and path spelling; a failure on one OS is now fixed for every use of the same construct.
- `/foundry:distill` resumes with its mode and flags and preserves original snapshots across retries and path aliases. On macOS, snapshots and reverts keep explicit file ACLs.
  - `prune`, `memory`, `external` and `executables` skip the default steps. The default run writes its compaction contract after the git scan and task and lesson reads, saving one turn (unmeasured). The gap-analysis checkpoint also follows the task and lesson reads. `external` and `memory` use the tested cross-platform `bin/distill_snapshot.py` for snapshots and diffs without `cp` or `diff`. `memory` also uses it to revert. `external` stops for review and never reverts. Exporting `TMPDIR` lets native Windows Python find the run-directory sentinel.
  - `snapshot.json` beside `pre/` records numbered backups with `sha256` hashes. Delta and revert use only this run’s recorded targets. A lost record blocks the operation. Unreadable, never-created or replaced targets report `! NOT VERIFIED` and exit 1 instead of showing an empty or unchanged diff. Repeated snapshots recheck each recorded target’s identity. Aliases such as `./rule.md` and `rule.md` count as one target. Aliases and failed snapshots preserve the original contents and access. A hard-linked replacement gets its own original backup.
  - Snapshots refuse `..` before copying and reject dangling links anywhere in a target path. Delta and revert never write through planted symlinks or hard links. Backups are created with mode `0600` in `pre/` (mode `0700`) and removed on failure.
- `/foundry:setup` never overwrites unlisted user files, protects user policies, publishes fresh advisor choices and combines decision-free Bash runs for fewer tool calls while retaining every abort guard (unmeasured). The side-by-side policy copy never activates or replaces a missing or linked live policy.
  - `~/.claude/CLAUDE.md` is created only if still absent at write time. A file or dangling link saved during the purge question goes to the keep/replace question. Setup preserves changed status lines and policy links, skips FIFO comparisons and protects private backups.
  - Each rule and `TEAM_PROTOCOL.md` replacement uses a fresh scan immediately before the write. Setup skips conflicts that appeared after the conflict question.
  - Setup backs up an edited `~/.claude/CLAUDE.src.md` before replacing the side-by-side copy without following links to the live `CLAUDE.md`. It reads the full source before copying `CLAUDE.md`, keeps the active policy if the shipped copy fails and stops before the final report if `CLAUDE.src.md` is missing.
- `/foundry:session` serializes handover overwrites and rechecks approval under a lock at write time. Handover expiry removes only the exact version it read.
  - If another session saved a handover under the same slug, `dump` names it in the overwrite question and replaces only the approved handover. `session_store.py put --create-only` and `--replace-created STAMP` make the check atomic. Guarded replacement requires the creation stamp, and `dump` checks SHA-256 alongside the timestamp.
  - Creation survives interrupted cleanup. Each session stages its own dump and a separate `LATEST` pointer per slug, so parallel dumps never publish another session’s slug.
  - `list` reads handovers with Windows line endings. Expiry preserves malformed records and ambiguous handovers. `drop` rereads parked items after disambiguation, timestamps the audit line after removal and reports clock failures.
- `/foundry:audit` bounds memory use, handles large bodies and deep or linked inventories, and reports incomplete scans and bridge failures.
  - The adversarial, low-confidence remediation and fix steps share the tested Codex availability probe `codex_run_status.py`. LF status files on every OS keep a trailing carriage return out of `available` on native Windows. `CODEX_STATUS` explains skipped bridge passes. The probe replaces the status file without writing through it. Check 7 rejects symlinked status files. An empty `--state-dir` is rejected before `codex-status` can land in the working directory. The probe handles malformed quota records and reads the quota marker after probing so a stop recorded during the probe wins. If the status file cannot be rewritten after a recorded stop, the probe exits 1 instead of reporting `CODEX_AVAILABLE=true`.
  - Only Check 30e reports heredoc Python, removing the duplicate from Check 23a. Checks 19, 20, 28, 32a and 32b use `bin/` helpers with unchanged findings (unmeasured). The low-confidence remediation step and upgrade A/B test load only when they run (unmeasured).
  - `/foundry:audit` Check 28 and `/foundry:manage` `add-perm` report inventory helper failures. Audit helpers list regular files and symlinked modes, avoid symlinked roots and manifest directories, and report unreadable files and directories. Check 28 reports invalid manifest `skills` declarations on stderr instead of silently scanning defaults. `plugin_layout.py --files` retains both default skill trees for every Claude plugin, even with an unreadable manifest, and prints only manifest names that match the plugin naming pattern. `plugin_layout.py --files` skips `*.md` FIFOs and skills paths with symlinked intermediate directories. It fails on unreadable listed files and on a plugins path that is a file or dangling link.
  - `check_dead_fragments.py` reports uninspectable roots, ignores FIFOs as modes and never declares a fragment dead if a consumer was unreadable. Checks 32a and 32b again exit 1 for dead fragments. `agent_frontmatter.py` again shows duplicate `model:` lines and lists agents even when the root is itself an agents directory.
- Agent and subagent prompts use shared helpers in place of copied blocks (unmeasured).
  - `/foundry:calibrate` pipeline subagents check only the source path the orchestrator resolves with `resolve_agent_file.py`, removing a repeated 45-line search from every pipeline prompt. `/foundry:audit --upgrade --local` passes each capability proposal’s resolved source path so A/B runs complete and stamps calibrations with the current problem-set version from `/foundry:calibrate`. In installed mode, `/foundry:calibrate` skips source lookup for `communication`.
  - Agents use one `codemap_preflight.py` pre-flight in place of six copied blocks, and `solution-architect` and `qa-specialist` load their reference files in one call. `--skip` and `SKIP_QUERIES` skip only queries settled by supplied answers. Each entry names one query for one target (`central` or `<query>=<target>`), preserving independent queries and exact targets. A flag that disagrees with its environment variable is a usage error.
  - Codemap reuses verified central answers and reruns queries for targets containing delimiters. Audit and performance workflows preserve path bytes and rerun queries they cannot represent. Pre-flight reports unusable indexes, timeouts and signal exits, names every failed query on stderr and returns the last query’s exit status. It exits 1 if changed-module discovery fails instead of reporting no changes. An untargeted run without a comparison commit reports the omission and exits 1.
  - Pre-flight looks up `codemap-py` and `git` only on `PATH`, so a checkout’s `codemap-py.exe` never runs on native Windows. It refuses arguments `cmd.exe` would interpret as syntax and stops timed-out Windows batch trees. After propagation, centrality checks reject mixed cache builds and avoid waiting on pipes. Cache builds and reuse reject redirected map directories.
- For skill state files, `write_sentinel.py` replaces planted links, hard links, FIFOs and read-only leftovers or stops the step, preventing truncation of another file or reuse of stale state. Replacement is atomic, so another user cannot claim the name in between.
  - The guard covers `audit`, `brainstorm`, `calibrate`, `distill`, `investigate`, `session`, `setup`, `profile` and the shared quality stack. `/foundry:brainstorm` stops if it cannot write its checkpoint.
  - `/foundry:profile` records a parseable `--top-n` and reports a run as incomplete if the completion record cannot be written. A failed append marks the cost section partial. A missing report at cost append marks the run partial. `foundry:perf-optimizer` uses the guard for checkpoint, candidate, GPU log and GPU PID records. Rollback compares hashes without a scratch file.
- Agents should see fewer approval prompts for lint and Codex-activity commands (unmeasured).
  - The lint rule calls for bare `pre-commit` with one `$(git …)` file list or literal paths from a separate changed-file call. A path-qualified launcher, `uv run`, `uvx`, `pipx run` or a second `$(git …)` prompts every time. The commit rules require the Codex-activity block verbatim. The Bash rules forbid retrying a denied `rm -rf` with reordered flags or another command.
  - Permission shipping checks one source document. `/foundry:manage` `add-permission` updates the shipped allow list before the project rule.
- Skills load only the parts they use and make fewer Bash calls (unmeasured).
  - `/foundry:manage` loads only the selected `create` or permission sub-mode, `/foundry:brainstorm` loads live-viewer setup only when chosen, and `manage`, `create`, `profile` and `session` use fewer Bash calls per run.
  - The quality stack loads the Progressive Review Loop from `progressive-review-loop.md` only for iterative review. Quality checks finish with the tool and retry the exact failing IDs.
- `/foundry:create` reports `ffmpeg` as missing if it cannot start. The `bin/` authoring guide retains documented compatibility shims.
- Review-and-fix loops stop on slow shrinkage and on regressions the previous fix introduced, instead of accepting any score decrease.
  - A round converges only when its weighted score is at most half the previous one; a decrease between half and all of it reads `slow`, and a second consecutive slow round stops like a plateau.
  - Every round reports OLD (repeated), INDUCED (introduced by the previous fix) and MISSED (coverage gap) shares of the previous open count against limits of 15%, 20% and 15%, plus the plateau kind. A resolver regression or two consecutive all-new rounds stops patching even while the score falls.
  - A fix on a finding already two fix generations deep is refused: the chain is reverted and escalated, which bounds fix, regress, fix cycles. The reviewer scope (threat model and defect classes) is fixed before the baseline round. The `/foundry:audit` fix loop and the review gates in `/foundry:distill executables` stop on the same shared loop stops.
- Changed-module discovery refuses Git arguments that a Windows batch launcher would run as commands.
- The commit rule is again injected in full on the first commit-creating git call; it had grown past the injection size limit, so only a summary and a file pointer arrived.
- On native Windows, session state writes resolve a `TMPDIR` spelled through `link/..` the way Git Bash does, a directory that refuses file creation stops the step with `! BLOCKED` instead of hanging on Python 3.12 or older, and `check_bridge.py` prints its status with a plain LF, so an installed bridge is no longer read as missing. A `distill` snapshot refuses a listed link whose target runs through a missing directory before `..` instead of backing up an unrelated file.
- On native Windows, Python helpers read session files from the same directory the shell writes them to (a few writers still use the unresolved path when `TMPDIR` goes through `link/..`), and the stale-lock healer no longer takes Git Bash's placeholder holder id for a dead process.

## 0.91.4

- Skill modes loaded with `--local` from the plugin source tree load again while another install is the active one, instead of stopping with `document does not belong to the selected plugin install`.
- `/foundry:calibrate` instructions now agree with the mode files on the plugin-missing log line, which pipeline template each mode loads, one curator per resolved destination when applying, and routing scoring in Phase 4.

## 0.91.3

- The untrusted-content rule now requires stripping BiDi controls, zero-width and other control characters from titles, subjects, paths and branch names copied from ingested content into human-read output, so display-spoofed text no longer reaches reports. New `bin/untrusted_wrap.py` does both deterministically: `line` sanitises one-line metadata, `strip FILE` cleans a saved report in place, `wrap` fences multi-line content with a random token and neutralises closing-marker lookalikes regardless of case, spacing or numeric character references. `line` and `wrap` write UTF-8 with LF line endings on every system, Windows included.

## 0.91.2

- A release pull request body built from an `/oss:release` draft now carries **one** AI Rig footer: its `Drafted by /oss:release` line counts as the footer, so the `Built with AI help` note is no longer added under it.

## 0.91.1

- Automatic session restore now caps the full framed handover at 8,000 UTF-16 units and keeps the goal, next step and full recall command accessible.
- Bridge availability follows the active Claude profile and project settings. A registered install reports `stale` if its path, dispatch skill, launcher, Python dependency or schema is missing. Incomplete cache entries no longer enable dispatch.
- The Codex pre-pass includes non-ignored new files in its size estimate and partitions them explicitly so large additions stay in review scope.

## 0.91.0

- Skills, the perf-optimizer agent and rule recipes no longer stop mid-run on macOS: Claude Code refused to run their shell blocks on bash 3.2, and the workaround then asked for permission. The commit and GitHub write guards and the pre-approval list now read `NAME[index]=value` as an assignment, so blocks that fill arrays that way run without a question, and the Codex co-author check now handles a repository path containing `'`.
- Untrusted-content rule: `/oss:resolve`'s final lint and QA step is now a stated exception that runs fork-PR code without the sandbox and without asking, unless the run used `--sandbox` or the user declined PR code.
- Worktrees created by name now live under `.claude/worktrees/` of the primary checkout, so Claude Code enters them without asking for permission, and each is linked as `.worktrees/<name>` where other coding agents look; a link whose tree is gone is removed on the next run. Real trees already in `.worktrees/` stay covered by cleanup and still prompt on entry until moved with `git worktree move`.
- An agent-team teammate is no longer woken over and over while a task it will not take stays pending: the idle check now sends a teammate to pending tasks again only after that list changes, and skips tasks that are blocked or owned by someone else.

## 0.90.3

- Research's Colab commands (`colab_call.py`) run without a permission prompt, while billing and uploads still need the `colab-run` approval, and `/foundry:audit` no longer reports Research's use of the `colab-session` plugin as a cross-plugin violation.
- The session-end cleanup no longer deletes `colab-session` run files under `.temp/colab/` after 30 days. Without them a run could lose track of a runtime that was still billing.

## 0.90.2

- Status line context bar shows the share of the model's full context window again. Claude Code 2.1.336 started computing its percentage fields against the auto-compact window, so a 1M model with a 400k window read 54% at 217k tokens instead of 22%. Running agents also stay listed when the auto-compact window is used up, which no longer counts as a cleared session.

## 0.90.1

- Cost and context reports now handle `advisor` calls: `/foundry:profile` counts advisor spend, which it left out entirely, and the cost report names it on its own line; a cold or rewritten cache and the Haiku price band are judged per request, not on the sum of both passes around the advisor; Claude Fable 5.2 is priced at its own list rate instead of the dearer 5.1 rate; context size on such a call is no longer read as double, which could be reported as a compaction that never happened or push the compaction hint early.
- Quality-gate rule: the policy markers under the adversarial-loop trigger and the Codex quota stop now name the installer copies in develop, oss and research that repeat those lines, so editing either block leads the author to the setup check that withholds the shorter sibling rule, and a sibling plugin installed beside foundry no longer repeats both blocks. This adds about 190 characters of comments to the always-loaded rule. (unmeasured)

## 0.90.0

- Worktree cleanup:
  - Worktree cleanup no longer deletes or moves a registered tree: an approved tree is retired where it is, locked with the reason `retired by heal_git_artifacts.py` and detached from its branch, so its files and path stay and freeing the disk is your step (`git worktree unlock <path>`, then `git worktree remove <path>`). A detach that fails exits 2 and a fresh preview offers to finish it, and a lock another caller holds is never replaced. Earlier `retired-*` folders stay recognized. An unregistered folder is removed only while it is empty, without a repository-wide `git worktree prune`; an empty folder swapped in at that last step can still be removed.
  - Worktree cleanup and the idle-tree notice treat `dev-*` worktrees like `agent-*` and `oss-*`: a clean one idle for 14 days (marked as created by a skill when it sits under `.worktrees/`) is offered for retirement in place.
  - Applying cleanup takes `--apply --only ID` with the ID the preview prints for each tree, no longer a bare `--apply` or a directory name, and a folder replaced since the preview is kept and reported.
  - Worktree cleanup keeps a tree whenever Git cannot be read: a failed, timed-out or warning-bearing `git status`, worktree listing or history read had been taken as an answer, so a tree holding ignored files could be removed. It also keeps edits Git is told not to check (`assume-unchanged`, `skip-worktree`), commits held only by a tree's own private refs, and a tree with a nested checkout anywhere below it or a part that cannot be read. Marker and containment rules follow where a sweep root resolves.
  - Cleanup also keeps commits named by either side of a tree's history log, files that merely share a cache directory's name, trees behind a symlinked entry, and unmarked trees under any folder inside `.worktrees/`, including when `--root` is typed in another letter case; paths holding line breaks are read correctly. A tree's age counts index and `HEAD` activity as well as folder time, read-only sweeps take no Git lock, and a used review snapshot holding only its verified compaction checkpoint can still be retired.
  - `/foundry:distill` extraction removes its worktree after transplant only when the tree holds nothing beyond the transplanted patch; otherwise it keeps the tree and lists it with the reason.
  - Worktree cleanup and session status need Git 2.36 or newer; on older Git they report trees as unknown and cleanup keeps them.
- Session hooks and session end:
  - Session hooks keep project state inside the checkout and away from its Git administration data: when `.claude` links outside the checkout or into that data, when its `state` folder is itself a link, when `.claude` or `state` is a nested repository or submodule, or when the nearest `.git` marker file cannot be resolved, the compaction snapshot, state expiry and `/clear` handover restore are skipped with a message on stderr. A `.claude` link to a plain folder inside the same checkout and the logs under your home folder work as before, expiry never deletes a file Git tracks, and a handover that cannot be marked consumed now says so. The check compares paths, so four routes stay open: a repository redirected only through environment variables such as `GIT_DIR` with no `.git` marker, a bind mount that shows Git data under another name, a project folder that itself sits under a bind mount or a differently cased folder named `.git`, and another process swapping a parent folder between the check and the write.
  - Session hooks and the state helpers refuse a Claude config home under a folder named `.git` in any letter case, and expiry inside a checkout keeps a file Git has indexed even when its spelling differs. Expiry asks Git only for possible temporary names, so a very large index no longer overflows the listing and stops expiry, and a failed listing still deletes nothing. The Python state helper compares UNC server and share names without regard to case, like the JavaScript one.
  - Ending a session no longer removes or prunes any worktree. 30-day artifact expiry removes only the files it listed and then empty folders, and never another Git checkout or anything inside or around one; the checkout running the session still expires its own old artifacts. Starting or resuming a session names the managed `agent-*` and `oss-*` trees left idle for two hours or more, only ones Git still registers and under `.worktrees/` only skill-marked ones; its suggested preview runs from the primary checkout, and cleaning one up needs your approval. Retired trees are left out of that report unless their branch is still checked out.
- `/foundry:session status` counts ignored files and edits Git is told not to check that cleanup would keep, history-log commits on attached and detached checkouts, and worktrees nested inside a linked one, and no longer counts a registered worktree as an untracked or ignored folder. Work is safe on disk only when Git, `.plans/active/`, `.plans/closed/` or `.notes/` holds a record that survives session end, so a link into expiring storage does not count. A failed or overdue read, a symlinked or unsearchable plans folder and a replaced checkout read as unknown, a bare repository entry is skipped, and a bare clone compares against its local remote branches. The check writes nothing before its verdict, the shared task rule no longer asks for tasks first, and the advice given with a No names a step the verdict accepts. Commits held only by a checkout's private refs are listed, and an unreadable nested-checkout inventory or note reads as unknown.
- The worktree rule names how to find the primary checkout, and says to ask instead of creating a tree when Git names none (bare repository, separate git dir, `core.worktree`).
- Project state moved out of the checkout: handovers, parked items, compaction breadcrumbs, review checkpoints and hook error logs now live under the Claude config home, one folder per checkout path, so a moved or renamed checkout starts empty. Hooks no longer read, write or expire anything under a checkout's `.claude/state`: when old state exists the first session prints its path once and nothing is migrated. Skills save through the new `session_store.py` helper, and expiry removes only abandoned hook temporaries older than 30 days. A session started at the home folder, or a symlinked config home, works the same way for hooks and skills.
- Session status:
  - Counts unstaged submodule edits even when the submodule is configured with `ignore=all`.
  - Reads an unreadable note target, a dangling notes link or a note that disappears mid-read as unknown, and a stalled reflog keeps the already computed remote comparison and dirty count.
  - Reads a clean attached checkout on a reftable repository instead of reporting unknown, and keeps completed counts and later checkouts when a reflog read stalls.
  - Marks a worktree registration redirected to another checkout unknown and reports sibling checkouts independently.
  - Runs Git without trace variables so the status step writes nothing; the plugin's own tool log still records that the command ran.
- Review snapshots: idle detached snapshots stay eligible for in-place retirement when their placement is a directory alias, and a refreshed checkpoint keeps an otherwise old snapshot from being retired. Delivery rewrites the checkpoint in the restored checkout after leaving the snapshot and keeps a valid checkpoint owned by another session.

## 0.89.0

- New `/foundry:session status` mode (aliases `summary`, `recap`) answers in plain English what the session is for, what was accomplished and discovered, what is still pending, and whether it is safe to close, without writing files, changing tasks or parking items. Plain `/foundry:session` now runs it instead of asking which mode you want, and each trigger phrase maps to one mode.
  - It counts work held only locally across every worktree, not only the first 40 shown: stash entries, branches, uncommitted or new files even when `status.showUntrackedFiles=no` hides them, and commits on no branch, remote or tag, including ones a detached tree has since moved away from, while an untouched review snapshot is not counted. A repository without a remote can close with a plain Yes. Unreadable state, an unlistable `.plans` included, reads as unknown, and unknown-owner changes or compacted history never give a plain Yes. Session-start task triage stays read-only when you ask where the session stands.
  - `sweep` reads the task list without changing it, and a mistyped mode offers the closest spellings.
- Worktrees created by name now belong under `.worktrees/` of the primary checkout, also when started from a linked worktree, instead of beside the repository or under `.claude/`, with a removal rule; session-end and manual cleanup cover both `.worktrees/` and the host's `.claude/worktrees/`.
  - Under the shared `.worktrees/`, cleanup removes only trees a skill marked as its own, and a `.worktrees` that resolves outside the repository is skipped while the other location is still swept.
  - Both sweeps keep a tree holding uncommitted or new files, ignored files other than rebuildable caches, a nested worktree, or a commit made there on no branch, remote or tag; an untouched review snapshot stays reclaimable. The session-end sweep judges each root by where it resolves and no longer force-removes.
- Python testing rule: new and renamed test names drop articles and similar words (`a`, `an`, `the`, `this`, `that`, `these`, `those`, `which`, `its`) while keeping words that change meaning such as `not`, `only` or `without`, so names are shorter and scan faster. Existing tests are not renamed.
- Python testing rules and the `qa-specialist` agent place mocks by kind: one fully written when the test is defined goes on a decorator, and one that needs a fixture, a parametrized or test-built value, or covers only part of a test is patched inside the test body. `monkeypatch` stays the tool for environment variables and the working directory. New and changed tests only.

## 0.88.0

- Git and GitHub approval guards use the same approval store and classify push, force, dry-run and GitHub write actions consistently. The self-grant guard also protects the new store from direct execution.
  - One-off pushes bind the approved branch, HEAD and configured remote. Version-2 tokens record the remote named in the approval, and version-1 tokens still use the remote shown in their approving question. A missing push command, missing remote or conflicting remote names prevent approval.
  - Each approved question keeps its own single-use pending slot. `Hold` revokes only that question's pending slot, and a full scope refuses another approval without discarding any pending token.
  - The guards read `[[ ... ]]` as one conditional across `&&`, `||`, newlines and parentheses, still inspect command substitutions and subsequent commands. They fail closed on a test left open or unbalanced at the end of a command, on `#` or a heredoc operator inside a test, and on a lone `)`, a `#` or any quote or backslash in arithmetic. They read `((` and a glued `(` inside a test as groups of the test.
- The contributor-code guard and environment provisioners share requirements-file parsing, package-name normalization, trust verdicts and environment discovery. A byte-order mark takes precedence over an encoding declaration, unsupported encodings and unmodeled trailing options are reported as unparsed input, and bare archive filenames stay outside index-name trust. Unreadable committed manifests are reported with their paths, Git diagnostics retain the original failure if absence cannot be confirmed, and findings redact URL credentials before shortening the evidence.
- Foundry skills and rules run shipped Python helpers in isolated mode (`python -I`). Python ignores user import settings and loads sibling modules from the shipped plugin, so helper imports stay independent of the calling environment. Helpers that exchange structured output normalize both output streams to UTF-8 and LF, so non-ASCII diagnostics survive Windows code pages.
- Claude sessions, `foundry:sw-engineer` and `bridge:implement` delegates inventory existing project code, the standard library and declared dependencies before writing code. New code or dependencies remain an option when nothing fits, the implementation itself is the goal, an existing heavy dependency can be removed or measurements justify a performance exception. Delegated briefs carry the inventory so Codex and OpenCode apply the same rule.
- Adversarial loop ledgers move to schema 3 and require `found:`, `evidence:` and `why:` for new findings and after a disposition change. Whitespace-only entries, including U+FEFF, are refused. Unchanged findings can carry forward only through a prior ledger whose path and digest match the recorded continuation origin. Each link is checked against its own origin, and the helper validates the same bytes it hashes, refusing invalid ledgers, cycles, symlinks, unsafe paths and oversized files or chains. Historical schemas 1 and 2 remain readable. An in-progress schema-2 loop without the new entry fields can still append, and new loops require schema 3. Both LF and CRLF round logs load.
- Gap-ledger schema 2 requires driver-independent physical inventory from a closed set of probe kinds for hardware absences, with schema 1 retained as readable history. Automatic known-limit registration requires opt-in, the first observation keeps its deduction, and rollup verifies open waivers against the live registry so an archive cannot revive a revoked waiver. Rollup uses validated run identity to count duplicate artifacts once across roots, rejects symlinked identity files, recognizes later completed resolve runs for the same repository and PR across roots, and refuses outputs that alias protected inputs.
- Blueprint auto-allow recognizes `python -I` in the generator, census and owning-plugin check. Run-record and contributor-code helpers require explicit registration with scoped effects, including a disposable copy for approved contributor-code execution. The generator admits a quoted Python code heredoc only when it is the sole heredoc and the opening command feeds it to Python. Blocks with data heredocs stay outside auto-allow, so edits to data comments cannot match an approved blueprint.
- The skill Bash audit checks command-name rebinds through shell wrappers and their options, while keeping ordinary option-shaped arguments out of its wrapper detection.

## 0.87.0

- The Python code rule defines the public API that deprecation, SemVer and review break checks cover: no `_`-prefixed segment in the path, and documented, in `__all__` or re-exported by the package `__init__`. A documented subclass API (protected single-`_` hooks) is committed to subclass authors only. Other underscore names, `__x`, imported-only names, tests and scripts may change at any time, and an undocumented unexported name without `_` is flagged to be underscored or documented.
- Tables with numerical results now state their units: each number's unit is clear from its column header or, for a column mixing units, from the cell, and a percent, ratio or `old + new` cell says what it measures, so a bare `Score`, `Time` or `Delta` header is no longer acceptable in a reply.
- CI run actions now ask their own `gh-run` approval question instead of `gh-write`. `gh workflow run`, `gh run rerun` and `gh run cancel` start, repeat or stop CI compute and post no text, so their question names the workflow or run, the ref and every input (no body line) and reads "Run this action on owner/repo?". `Approve` records a separate single-use token, `claude-gh-run-approval.json`, with the same 15-minute, eight-slot, transcript-proof and session-cleanup rules. Neither token covers the other's commands: a `gh-write` token no longer lets a run action through, and `gh workflow enable|disable` and `gh run delete` stay under `gh-write`. A question under the wrong header records nothing and says which one to ask.
- `gh api` writes now ask their own `gh-api` approval question instead of `gh-write`. A method other than GET, `-f`/`-F` fields without an explicit GET, `--input` or a GraphQL mutation can spend CI compute, move refs or post text, so the question names the method and endpoint and shows every field and body file before it asks. `Approve` records a separate single-use token, `claude-gh-api-approval.json`, with the same 15-minute, eight-slot, transcript-proof and session-cleanup rules, and a `gh api` call that only reads (a GET, a GraphQL query) stays free. This moves the `gh api` routes that dispatch, rerun or cancel CI runs out of `gh-write`. A spelling that hides the command word behind an unknown flag keeps its `gh-write` question as before, and a force update stays blocked with no approval.
- A `gh api graphql` query given with `-F`/`--field` that holds a gh placeholder (`{owner}`, `{repo}`, `{branch}`, `:owner`, `:repo`, `:branch`) is no longer treated as a free read or cleared by the gh read auto-allow, because gh expands the placeholder before it sends and a branch named like an operation could turn a shown query into a mutation. Because a branch name may hold quotes or braces, the force check cannot judge the sent document, so such a query is blocked like a force update with no approval path and the message names the typed-variable form. Variables such as `-F owner='{owner}'` and a raw `-f query=` stay free. The force and placeholder checks also apply when the endpoint is spelled `/graphql`, `GraphQL`, `api/graphql`, a full URL, with an encoded letter, a dot segment (`./graphql`, `x/../graphql`) or as a lone `{repo}` placeholder, not only as the bare word `graphql`; a REST path that merely contains the word (`repos/o/graphql/issues`) is still judged as REST, so its writes keep asking `gh-api`.
- An approved gh command whose file operand is a named pipe or device is refused at approval and at spend: its bytes change at every read, so the digest could not bind what the user saw. A file swapped for a pipe while it is hashed no longer hangs the hook (the read is non-blocking and checks the opened file), so the guard cannot time out and let the command through. The digest now also binds a `-F` field whose key holds `@` (`-F 'k[a@b]=@file'`) and an attached short-option file (`gh gist edit <id> -a<path>`). A word right after a prose option such as `--body` or `--title` (`--body /dev/null`) is text and no longer refused, but only when no earlier option could have taken that option as its own value and the word is not option-shaped; a boolean `--comment`, the short letters `-d` and `-m`, or an option that swallows `-b` as its value do not exempt the word after them, and a path joined or attached to an option right after a prose option (`--comment --body-file=<path>`) is still bound by the digest, even after a `--` that a value option may have taken as its value (`--template '--' --input=<path>`), so a release asset or review body file in those positions still has to be a regular file whose bytes are bound. Regular files and directories bind as before. Known limit, documented rather than fixed: the digest is taken when the guard checks and `gh` opens the file later, so a swap in that gap is not caught. An approved command that names a source checkout is refused because its Git contents cannot be bound: `--source` for any command, and the short `-s` for a `repo` command other than `repo sync` (which names a remote repository), whatever the `repo` subcommand is called (`create` or its alias `new`); a pull-request `merge -s` (squash) stays approvable.
- `commit-guard` and `gh-write-guard` no longer ask about two read-only commands. `sed -n 440,455p <(git show REV:file)` and the other output-only forms (`-n`, `-s`, `-E`, `-r`, `-z` and their two-dash long spellings, or a cluster of those letters) with a literal line-range print, delete, quit or line-number script (`440,455p`, `$p`, `$=`) or a plain `s/text/text/` substitution run without a prompt. `-e`, `-f`, `-i`, a one-dash word such as `-silent`, a script holding `e` or `w` and an unquoted script still ask, and the script is now judged even when sed has no option (`sed '1e git push' <(git status)` asks). `gh run watch $run_id` reads `watch` as gh's own subcommand, so a polling loop passes, while `watch git push`, `foo gh run watch git push` and `gh run view watch git push` still ask.

## 0.86.1

- A pull request body without the AI Rig footer note is now blocked before it is published. `gh pr create|new|edit` whose `--body-file` or `--body` body does not end with the note is stopped with the note to append, before your `gh-write` approval is spent, so a body drafted after `/compact` dropped the rule no longer goes out with the host's `Generated with Claude Code` line. The body is read the way gh reads its flags, so a title shaped like a flag cannot hide it. An empty body file or a body path that is no regular file is blocked too. `--fill`, `--template`, stdin, a body file the hook cannot open by its literal path and `gh api` pull request writes are not checked; `AI_RIG_FOOTER=off` still opts out; comments, issue bodies, reviews and title-only edits are unaffected.
- Pull request bodies Claude drafts are now structured for scanning: a one-sentence summary, then short bullet sections with sub-lists for detail instead of paragraphs over three lines, code spans or fenced blocks for commands and paths, and tables for per-row facts.
- The skip option on the `git-approve`, `git-push`, `git-push-run` and `gh-write` approval questions is now `Decline` instead of `Hold`, so it reads as a final refusal rather than a pause. It still skips the operation and cancels only a pending approval for the same question in the same session; a stale `Hold` answer is no longer recognized and writes nothing.
- `commit-guard` and `gh-write-guard` no longer ask about `chmod +x path/to/gh` (or `git`), `chown` and `chgrp`: they join the data programs whose options never carry code, so making a stubbed `gh` or `git` script executable runs without an "unmodeled executable" prompt, while a `git`/`gh` call inside their arguments is still read. `pre-commit run` with its file, hook and output options (`--files $(git diff --name-only)`, `--all-files`, `--show-diff-on-failure`) is cleared the same way, so linting changed files no longer prompts; any option outside that list still asks.
- Claude no longer asks the user a question that an existing repo convention already answers. Before producing a committed artifact of a type the repo already has (notebook, fixture, generated doc), it opens one or two existing examples and checks what they commit. When a pre-commit hook rejects the result and a convention explains the rejection (for example other notebooks are committed with empty outputs), it follows the convention, says so in the report and commits, instead of stopping to ask whether to strip, shrink or reconfigure. A question is kept for the case where following the convention would drop something the user explicitly asked for.

## 0.86.0

- Git and GitHub approvals keep each decision tied to its own operation.
  - Each approved question keeps its own single-use token. Re-approving the same question in the same session replaces its token, and `Hold` cancels only that question's pending token. When eight tokens are pending in a scope, a new approval is refused without discarding any of them. SessionStart and `/clear` remove only that session's tokens and spent claims under the reservation, leaving a busy reservation and its records alone.
  - One-off pushes bind the approved branch, HEAD and configured remote, including the remote Git would select for a push without an explicit destination. A run approval covers the exact push form shown and verifies descent from the approved PR head without replacement objects or grafts. The push guard checks both scopes under one reservation and a replay of the same call reuses its claim, so it cannot spend both tokens. Dry runs preserve approvals. Force flags and leading `+` refspecs are blocked, including refspecs following `--repo`.
  - The `gh-write` rule folds replies, resolutions and comments into one aliased GraphQL mutation where possible. Requests that need separate commands use one question per command in batches of up to four, and each approval covers only that command and the files it showed.
  - File-backed `gh` approvals also bind option-shaped operands and resolve symlinked paths in the order the command opens them. Ambiguous Windows paths and a `gh repo create --source` checkout cannot be bound by a token.
  - The `gh api graphql` guard recognizes inline queries with comments, fragments and strings without mistaking those for operations or force inputs. Mutations and subscriptions are gated, and opaque query text or ref-update bodies and non-false force inputs on writes are blocked even with approval.
  - A push approved with `Approve` is no longer refused with "the session transcript holds no Approve answer" when Claude Code has already replayed the answered call into the transcript. The approval proof reads the call only from the assistant line and the answer only from the user line, so the newer `api-request-blob` copy of the `tool_result` (no answers, no timestamp) cannot shadow the real answer; this also restores the `wireToolInputs` pre-fill check.
  - The self-grant guard checks output redirections even on read commands and protects named approval records, token slots, spent claims, reservations, writer temp files and transcripts. It recognizes brace and glob destinations and writes into `.git` while permitting copies out of it. Literal `case` patterns can mention protected names without blocking a path test. If record inspection cannot load, guarded tools stop until the plugin is repaired.
  - The commit rule's Codex-activity check documents the admitted `sqlite3 -safe -readonly` form with a literal database path. Inlining `git log` through shell substitution or using a variable database path still asks for approval when the guard sees Git text.
- The pull request body footer note now reads `Built with AI help from AI Rig`. The format and the `AI_RIG_FOOTER` opt-out are unchanged.
- The untrusted-code guard checks the dependency sources that can change what the PR installs.
  - The untrusted-code guard's approval subcommand is now `record`, with `bind` kept as an alias that writes the same approval file, because a worktree-isolated session refused every command carrying the bare word `bind`.
  - The guard's dependency check no longer lets a plain version spec in a later manifest hide a direct URL, VCS or path reference to the same package: the reference is reported unless the base branch declares it too, and the same holds inside one manifest: a later plain spec of a name no longer hides an earlier direct reference, and a second distinct direct reference for a name is compared on its own. Dependency approval checks also read hash-pinned requirements and detect index routing across pip option spellings: uv settings outside a short non-routing list, any `[tool.<name>]` table outside a short list of known non-installer tools, a root `pdm.toml`, `pixi.toml` or `poetry.toml`, `uv.toml`, `pip.conf` and `pip.ini` (underscore or hyphen option names) and `Pipfile` sources or package entries with a file, git, path or index all count, a name bound by `[tool.uv.sources]` stays name-scoped, and a manifest the guard cannot parse is reported as unparsed.
  - The guard reads logical requirements lines, including per-requirement options and pip's attached and unambiguous abbreviated forms. Changed includes and routing values are reported even when the option name stays the same, and ambiguous options, changed lockfiles and `setup.py` receive explicit coverage findings. Explicit uv indexes leave unbound names eligible for the default index, and lookalike package comparisons stay within each ecosystem.
- `/foundry:profile` separates cost causes and measures before and after.
  - Each run writes `report.md` under a fresh `.reports/profile/<UTC-timestamp>-<suffix>/` directory, so simultaneous runs keep their own evidence. Flag parsing preserves quoted and dash-leading values and offers to abort or ignore unsupported flags.
  - Cost output reports cache rebuilds by cause (compaction, model switch, idle past the cache lifetime or other) with each cause's cache-write dollars and share of main-loop spend. Undated usage remains visible in totals and makes those totals ineligible as paired evidence. The subagent table calls later writes `later writes`.
  - The clock report clips intervals at both window edges, counts overlapping activity once per session and shows gaps without recorded activity as unattributed. Subagent-visibility and background-join deductions apply only to windows with agent spawns.
  - `--pair-label LABEL --pair-side before|after` records each side in `.notes/profile/pairs.jsonl` and reports wall time, observed compute time, tokens and dollars independently, including why a metric is unmeasured. Each analyzer checks equal session counts and ordered, disjoint observations. Window pairs need distinct reports with equal-length intervals, and session pairs need distinct, fully observed sessions.
  - `profile_pair.py check-claims` checks only the named section, refuses a missing heading, and requires an inline `(unmeasured)` or a `(measured: <label>)` backed by a comparable pair that shows a decrease in each quantity claimed. Paired totals cannot substantiate claims about percentiles.
- Confidence and candidate validation follow named gaps:
  - Scores come from named gaps only: a constant never stands in for a reviewer or check without its own score, a null, failed or blocked contribution is excluded from every minimum, median or aggregate and named once, a required control is enforced instead of recorded as a token `(-0.01)` deduction, and a closure note is dropped instead of listed at `(-0.00)`. The always-loaded stub restates the rule in one sentence.
  - An `UNVERIFIED` candidate records its missing capability as `hardware`, `package`, `approval` or `external`, and a `package` candidate stays unverified only with the failed provisioning step named. A role the lineup promoted but could not slot counts as a missing reviewer, and a confirmed critical or high finding is a required source change, so a review never approves beside it.
  - A multi-wave Codex pre-pass carries a score only after reconciling every expected group's score and deductions across the waves. Missing groups and skipped paths remain named coverage gaps, and the lowest-scoring group's deductions determine the aggregate.
- Gap ledger for review, resolve and remediate runs, shared by Claude and Codex:
  - `gap_ledger.py` validates and appends a run's `gaps.jsonl` (schema version 1: stable gap id, class, owner, what closes it, evidence, the reviewed subject, and the run's harness, plugin version and review route) and carries an identical-head rerun's open gaps forward as `carried_from` events instead of re-deriving them. The carry-forward step rechecks known limits against the current repository registry. The contract lives in `skills/_shared/gap-ledger.md`.
  - A canonical id table covers every gap either harness emits, with a `gap_ledger.py lookup <id>` query, so one gap seen by both harnesses has one id. A bounded independent implementation challenge that was denied, unavailable or declined is recorded as `implementation-challenge-not-run`.
  - Hardware gaps use a device-specific inventory assertion to interpret zero and subset counts. A single GPU can establish a multi-GPU limit. Software reports about visibility, drivers or package builds keep their own deductions, while an independently stated physical absence can still be recorded as hardware.
  - A waiver requires a direct statement of physical absence and an eligible summary, checked against the recorded repository, gap ID, OS and architecture. The first observation keeps its deduction. Later eligible observations can use a matching registry entry. Appending and carrying validate the observation against the run's registry snapshot, and a prior waiver whose match disappears must be recorded fresh. Only gaps still open in the prior run are carried. Abandoned registration locks can be recovered.
  - `gap_rollup.py` counts by repository, pull request (or head) and gap ID, groups results by harness, plugin version and route, and includes unfinished runs by kind and checkpoint. Checkout roots include managed Git report directories, and registry discovery uses the requested roots. Invalid ledgers are named and excluded from counts, malformed lines get their own line-numbered diagnostics, and unverified known-limit claims count as gaps.
- `foundry:challenger --codex-full` runs Opus and Codex each over the whole assigned scope and merges the two:
  - Codex reviews the scope as a partitioned review across every wave. A failed group gets one narrower retry, an older bridge without partitioned review falls back to sequential split calls disclosed in the report, and skipped files are reviewed by Opus and disclosed as a Codex coverage gap. Opus reads every scope file whole and names any it did not as an Opus coverage gap. Neither engine reads the other's findings before its own are final.
  - Findings merge by violated invariant, not by line; a Codex-only finding must be reproduced against the source before it counts, an Opus-only finding stays, and each finding carries `Source: opus`, `codex` or `both` with the counts in the report and the envelope (`engines`).
  - The adversarial loop uses the dual-engine route in every round, subject to the Codex quota stop, and fixes findings in previously existing code within scope. Filter fixes must account for every deciding reader and grammar class, show closure at the consumer and a sibling route where one exists, and obtain acceptance for newly refused ordinary inputs.
  - A finding still open, or returned under the same invariant, after three fix rounds now asks the user whether to redesign that section, with the shared cause the fixes missed and one alternative design with its cost, instead of offering a fourth instance fix as the only option.
- Blueprint digests preserve whitespace and blank lines inside quoted data, so changing that data requires permission even if the command looks identical after ordinary whitespace cleanup. The generator admits only modeled interpreter and wrapper forms, including supported literal read-only `curl` options and scoped helpers, and sends unmodeled forms through normal permission checks. Every recognized mutating helper in a block must have its own registered bound.
- Shared-file propagation checks all POSIX execute bits so owner, group or other permission drift is detected. Applying propagation refuses a missing canonical file before copying anything.
- Shared rules require a valid final page before accepting paginated API results, so a failed or invalid page cannot leave partial results looking complete. The Python rule forbids untrusted pickle deserialization and requires `weights_only=True` for external PyTorch checkpoints. Cleanup targets aged loop runs by their `result.jsonl`, aged review runs at their documented directory depths, and old plan, cache and temp files without recursively removing those containers.
- Agent wake-ups on Windows find deliverables listed with Git Bash `/c/...` paths, so a finished agent no longer stays pending.

## 0.85.0

- The shared cross-validation protocol now weighs a review verdict against the PR's own purpose and size: a required resolution that reverses the PR's central change or rewrites most of its diff is a direction conflict, never Minor changes.
- `/foundry:profile` cost figures now count only calls inside the `--since` window: a session that began before the window contributes its in-window spend instead of its whole cost, so the window total, session ranking and per-command rollup no longer overstate recent spend (a measured 24h window read $534 before and $422 after). `--session-id` still reports the whole session and now says so with its start and end time. The section also gains a dollars-by-token-class table (input, output, cache read, 5-minute and 1-hour cache write, main loop against subagents) and a table of subagent 5-minute cache writes by agent type, split into each agent's first-call prefix and later rewrites.
- The pre-run scan of contributed code now says when a flagged line is unchanged from the base branch: in a file the pull request edits, the reason for a hit on a line it kept carries "on a line unchanged from the base branch", so a maintainer can tell an existing setting from a new one. The verdict is unchanged, because an edit elsewhere in the file can still change what a kept line does. `--env` now also refuses every variable name the scan reports as a secret read.

## 0.84.0

- The commit, push and GitHub write questions now offer `Hold` where they offered `Deny`, and describe it alike: skip this commit, push or write and leave the changes, the branch or GitHub as they are:
  - The approval hook treats `Hold` as it treated `Deny`: it records nothing and removes a pending push or gh-write token.
  - The hook now requires the option set `Approve` / `Hold`. After the update, run `/foundry:setup` and start a new session: rule text loaded from an older release still offers `Deny`, and the hook now reports any answer to such a question as not recorded, still removing a pending push or gh write token, instead of staying silent.
- The commit, push and GitHub write questions now list their facts first and end with the question itself as the last line, so the decision is the last thing read. Question text for other prompts follows the same order.
- The pull request body footer, `Drafted with AI help from AI Rig`, is now an italic note with the AI Rig link in bold, placed under a `---` line so it reads as a footer. A body that already ends with another footer set off by a horizontal rule gets the note under that footer with no second rule, and a body that is not Markdown keeps the plain line.
- The shared Codex pre-pass can send an oversized diff as a partitioned review through the bridge's `--partition-file`, wave by wave, instead of one call that stops at the output limit. Skipped files and failed groups are reported as unreviewed scope, and a bridge without the flag keeps the single call.

## 0.83.0

- Shared rules:
  - The adversarial convergence loop can now stop early: `adversarial_loop.py --early-stop --actions <loop-actions.json>` exits 0 and reports `eligible` when the latest independent review of the current snapshot of a current-schema ledger has no open or pending security, critical, high or medium finding while a low or nit finding remains. The parent may then stop dispatching reviewers with outcome `converged-no-medium` (never clean) instead of running more rounds for low and nit findings. Filter or gate reviews and callers or users requiring a clean result are excluded, and the summary reason, exit status and `--require-clean` are unchanged.
  - The Confidence Block rule now states that `**Gaps**` is a bare header line, never a list item, and each gap opens with its `(-0.NN)` deduction, wherever a score's gaps are listed, chat summaries included; the one-line `Confidence:` field of a report header stays exempt. The always-loaded rule stub carries the same one-line shape. Before, a chat summary could show `- Gaps:` with deductions at the end of each line.
- `/foundry:calibrate`:
  - `/foundry:calibrate` standard-pipeline Claude scorers now score up to 3 problems per scorer agent instead of one agent per problem, so a pipeline pays a scorer's startup context once per chunk (a fast run with 4 problems spawns 2 scorers instead of 4). Each problem is still scored only from its own ground truth and response files and writes its own `score-<problem>-claude.json`; a problem missing or invalid after its multi-problem chunk finishes is re-scored once alone. The Phase 3c merge also ignores a Codex score file that fails the same check and keeps the Claude score alone. `SCORER_BATCH` in the Phase 3a template is 3 and a maintainer sets `1` to restore one scorer per problem. A check on 13 saved cases found batches of 3 and of 5 within single-vs-single scoring noise (only 5 cases carried signal), so 3 is a conservative cap and nothing above 5 was tested. `result.jsonl` and the ledger record `scorer_batch`. Weak-probe scorers, Codex scoring, routing selectors and rules-mode scorers stay one per problem.
  - `/foundry:calibrate` Phase 1c now downgrades a high or extreme problem that the weak solver fully solves (difficulty `medium`, `probe: downgraded`) instead of regenerating it once and probing again. A regenerated problem could take another problem's id, fall back on the first probe's result, or lose its probe annotations when the validator rerun rebuilt `problems.json`, which undercounted `probe_downgraded`, left too-easy problems at `high` and inflated `recall_high`. Phase 1c now reruns no validator and writes no new problem file. A run may keep fewer hard problems than before, since a solved problem is relabelled rather than rewritten harder, and the SKILL.md comparability note now marks standard-pipeline rows without `scorer_batch` as older than this change and the strict precision gate. A missing or invalid weak score, or a re-probe that quotes a shipped file again, leaves the problem unprobed with the gap `weak probe unscored: <problem_id>`.
  - `/foundry:calibrate` Claude scorers now read the `per-role` precision gate the same way however the pipeline renders the line: the scorer prompt shows exactly `per-role` or `none`, without the "(empty = none)" note that made some scorers apply the gate loosely. On saved evolution cases the strict reading marks every item of a role false when the response names an extra candidate in that role, so scores for per-role domains such as `/oss:analyse` evolution can be lower than in earlier runs.
- `/foundry:profile --session-id` now lists the 25 costliest subagents with their agent type, model, effort level, API calls, tool calls, cache-read and cost, folds the rest into one overflow row, and flags agents above 60 tool calls, chained continuations (spawn names ending `-link<k>`) and spawns named `challenge-*`. A phase table over all agents keeps challenge retries (`challenge-<domain>-retry-<id>` names) separate, so the share of a run spent on retries, chains and long agents is visible before any cost change is chosen. Flags follow the spawn name, never its free-text description, and a pipe or line break in a sidecar name or description no longer breaks the table. The per-agent tool-call count includes every tool block of a message that Claude Code writes as several rows.
- Pull request bodies Claude drafts now end with `🐰 Drafted with AI help from [AI Rig](https://github.com/Borda/AI-Rig), the open-source agent setup I use. If it saved you time, a ⭐ helps others find it.` instead of the host's default `Generated with Claude Code` line, and the `public-github` rule states that a host attribution reminder never overrides it. Before, a PR opened from a session that carried the host reminder shipped the Claude Code footer and needed a manual edit. Comments, issue bodies and review replies stay footer-free. Setting `AI_RIG_FOOTER=off` in the `env` block of Claude Code settings drops the footer; `/foundry:setup` merges a new `Bash(printenv AI_RIG_FOOTER)` allow entry so the check does not prompt.
- `commit-guard` and `gh-write-guard` read options of an unlisted program by a positive model, ask for any `cmd`, `powershell` or `pwsh` argument that names git or gh (carets, backticks, `%NAME%` and chained switches such as `cmd /s/cgit` are read away first), judge an attached option value of an unlisted program (`ssh -oProxyCommand=git …`), and drop a table program's exemption only when the same command writes a file under its name and then runs it (`ln -s sh cat; cat -c …`), so `git diff > diff; git status` and `touch date && git add date` stay quiet. A short table of data programs (`ls -r`, `cp -r`, `stat -c`, `jq -e` and kin), `sqlite3` run with `-safe` and rtk with its own flags stay quiet when a git call sits in an argument (`sqlite3 -safe -readonly db "select $(git log -1 --format=%ct)"`, `rtk ls -r "$(git rev-parse --show-toplevel)"`, `cd "$(git rev-parse --show-toplevel)"`, `for f in $(git ls-files)`), where such commands asked about "a code option of an unmodeled executable" before. Any other option, Windows switch or run-time word on an unlisted program that names git or gh in its arguments still asks, now including `+cmd`, `cmd /c`, `ssh -o ProxyCommand=…`, `flock -c`, `tar --to-command` and `sqlite3` without `-safe`; ordinary commands such as `pytest -q $(git diff --name-only)` or `curl -s "…$(git …)"` ask as well.
- `untrusted_code_guard.py` no longer reports `pip install` words in a Python comment, a docstring or a string written straight into `raise`, `print`, `warn` or a logging call (`raise ImportError("pip install x")`) as a package-install finding, so a scan of such a PR is clean and skips the PR-code question; the same words in any other string, a call that runs the install, and every other finding still ask. Each cause in `risk.reasons` now reads as one plain sentence ("it calls a network download tool such as curl or wget").
- The always-loaded `claude-config` rule gains a "Shipped Skill Blocks — Run As Written" section: an agent runs a skill's fenced Bash block as its own call exactly as shipped and no longer copies fence text into a script file, loops over it or retypes it, which missed the blueprint auto-allow and made `commit-guard` ask about a generated script; it may deviate only for a clear, major advantage and says what changed and why. The commit-message rule now fits a length limit by choosing and rephrasing the most impactful changes first, never ending a subject, bullet or approval summary with `...` or `(+N more)`.

## 0.82.0

- Checks approved for an exact commit:
  - Checks approved for an exact commit stop if files change, are deleted or new files appear before execution.
  - Checks approved for an exact commit also stop when a file's executable bit or symlink type changes, matching how Git judges it. The untrusted-code rule now states that resolve stays in the sandbox and only review runs the exact scanned commit without one.
  - Checks approved for an exact commit accept a checkout Git calls clean after line-ending or text conversion (`core.autocrlf`, `eol`, `text`), and sandboxed resolve runs no longer stop on CRLF copies of dependency files. Files routed through a clean or smudge filter (LFS style) are still judged on their raw bytes and refused.
- Claude credits Codex without a question. Codex calls made by this conversation, including its subagents' calls, are judged by whether Codex shaped the commit. With no such call since the last commit, a Codex thread or bridge record from another session adds the credit. A timed-out call no longer prompts you about attribution.
- `/oss:resolve` skips the fork PR code question when review and its own scan both found the same commit clean and the host has a sandbox; its tests then run in the sandbox. The report identifies the commit and how the tests ran.

## 0.81.2

- rtk routing:
  - The rtk rewrite hook now routes only `git status` (not with `-b`/`--branch`, a machine-read branch header rtk rewrites, and not when a quote, backslash, `$` or `{` could hide that flag, as in `git status "-sb"`), the one verb whose rtk output kept every path in a measured comparison with the command the agent runs. `ls` (rtk cuts a listing by size and by build-directory names and prints no recall hash inside the sandbox, so the entries are lost there; several paths also lose their `dir:` headers), `grep` (the Bash tool's gitignore-aware shell function, which `rtk grep` does not match: it searched `node_modules` and rejected `-P`), `git log`, `git diff`, `git show`, `wc`, the measured `gh` list and view verbs, and the docker, kubectl, aws, cargo, next and tree verbs now run unchanged, so no output is cut or reshaped without a recovery hint.
  - The rtk allow mirrors shrink to `Bash(rtk git status:*)`, and every dropped mirror, `rtk ls` and `rtk recall` included, joins `permissions-allow-retired.json`, so `/foundry:setup` removes them from existing settings instead of leaving the stale auto-allows in place.
  - `commit-guard.js` and `gh-write-guard.js` now read what rtk executes: the string it hands to a shell like `sh -c` (`rtk run -c`, `rtk run|summary|err|test --shell <sh>` for a known shell, a lone command, brace, quote or backslash word given to `rtk run|summary|err|test`), an `rtk bypass|proxy` string that is a plain word list (rtk splits it on space, tab and newline, and a tab or newline inside quotes asks; a string with a comment, operator, `$`, backslash or `\v`-style character is read differently by rtk and a shell, so it asks), the words after `--`, any `rtk` behind `xargs`, `parallel` or `find -exec` (asks, since its subcommand and string can come from input the guard cannot see; the word `rtk` as an argument of a proven `grep` or `echo` is data and does not, but an option the guard does not model before it, as in `parallel -j4 grep -l rtk {}` or `xargs -S 1024 grep -l rtk`, still asks), an rtk runner behind a wrapper the parser does not model (`arch -arm64 rtk proxy …`, found by word scan like `sh` and `env`), and shell source piped or here-stringed into a shell that rtk launches (`printf … | rtk run sh`). A push or gh write behind those spellings is blocked or sent to the usual approval, a read behind them passes without a new prompt, `--shell` naming a program that is not a shell and any rtk option the guard does not model fail closed, and a program rtk runs with a code option (`rtk sh -c`, `rtk env sh -c`, `rtk bypass sh -c`) keeps the approval prompt it had before.
  - Check 10 of `/foundry:audit` reads the prefixes from the hook's current tables, defaults to the plugin's own hook, and reports only a routed prefix rtk lacks; it no longer prints a missing-prefix line for each rtk subcommand the hook deliberately leaves out, or skips with "hook not found" when run from a project without a local hook copy.

## 0.81.1

- `/foundry:distill`:
  - `/foundry:distill` prints its report in the reply before every question about what to apply, port, extract or prune, in all modes, including every stop of the `executables` review loop (a stop before the first review round too): `external` no longer asks what to port after showing only a table. Each report carries a summary, recommendations, the findings table (or list), the challenger or review verdict (or why none ran yet) and the open decisions, is printed in the same response right before the question, and the saved `.temp`/`.reports` copy is extra, never a replacement. Every question now repeats the counts, the top recommendation and the report path, so the decision stays readable when a host hides text printed before a question. Scope pickers, per-item approvals shown after their diff and a follow-up inside an already printed gate are the only named exceptions, and they too go through the question tool (item numbers are typed into its free-text answer) instead of a plain-text prompt. Each menu offers only options that apply to the candidates found, with `Skip` always present; in `external` that means Group A rows marked Adopt or Tweak that the challenger did not discard or flag as needing more information, the same set the apply step writes. Each mode keeps one list of open items that both its question report and its nothing-to-propose report show, so projects or scan units that timed out, unclassified memory files, contradictions and unresolved targets are no longer dropped from either. A run that finds nothing to propose prints the same report with empty parts stated and asks nothing: `executables` with no candidate, `memory` with no lesson or only already-covered or too-narrow clusters (flagged contradictions stay listed as open decisions), `prune` with nothing to drop or trim, and `external` with no candidate to port and no install recommendation.
  - `/foundry:distill` default mode still asks nothing: its report lists Summary, Recommendations, Findings table, Review verdict (`none — default mode runs no reviewer`) and Open decisions in the same order as the other modes, with any empty part stated as `none — <reason>`, and next steps such as `/foundry:manage create` are printed as commands to run; the shared Output Routing example no longer lists a distill follow-up question.
  - `/foundry:distill executables --eager` no longer offers five options in one question, which exceeds the four-option limit of the question tool: it asks `bin/ extraction`, `Prose only` or `Skip`, and only after `bin/ extraction` asks for the verdict threshold, which also offers `Skip`. Without `--eager` the question keeps its four options (`HIGH only`, `HIGH + MEDIUM`, `Prose only`, `Skip`).
- The `foundry:sw-engineer`, `foundry:qa-specialist` and `foundry:perf-optimizer` agents now write test, source and benchmark files with Write/Edit instead of long Bash heredocs, so their runs no longer stop on the commit-guard "cannot read this command exactly" prompt that a large Bash command naming git triggers.

## 0.81.0

- `/foundry:distill memory` also mines the current project's last 30 days of session transcripts for tool failures that never became a written lesson: new `mine_transcript_failures.py` groups errored tool results by tool and masked first error line and counts sessions and retry runs (consecutive same-signature failures), skipping user rejections. Signatures with a retry run or three sessions become proposal candidates; the report is wrapped as untrusted data, proposals cite the signature rather than the sample, and nothing is written without the existing confirmation step.
- Review header table and rating scale:
  - The report-header delivery check accepts a shorter terminal table for review reports: a header with `Gate` and `Outcome` may leave out `Link`, `Date`, `Commit SHA`, `Agents`, `Review contract`, `Rating scale`, `Readiness` and `Gate` and may show `PR` as `[#N](url)`; other reports still need every field.
  - The shared cross-validation protocol names level 3 of the review scale `MAJOR_REVISION` instead of `NEEDS_WORK`, so Claude review reports use one scale spelling across `/oss:review` and `/develop:review`.
- `commit-guard` no longer asks for confirmation on a read-only Bash call that names `git` beside an array assignment such as `A+=("$f")`: the elements of `name=(…)` and `name+=(…)` are now read as data words instead of an undecodable command word. A `$(…)` or backtick inside an element is still inspected for a push, a `;`, `&` or `|` inside the list stays unreadable, and a command word that expands at run time still asks. A search such as `grep -rn "gh pr checkout" dir` (also `egrep` and `fgrep`) no longer asks either: its flag cluster and pattern are data, while a code option (`-e`, `-c`) of any other unmodeled program, including `rg`, `ag` and `ack`, naming `gh` still asks.
- `foundry:challenger` now sends Codex one bounded review (at most 5 named files or symbols, one question, `--effort medium --timeout-seconds 230`, at most 3 short commands, at most 5 one-line findings) instead of a whole-diff review of every dimension: wide calls hit the 230 s synchronous cutoff and returned no findings in 38 of 60 logged bridge calls. A `timeout`, `output-limit` or classifier `blocked` result is reported as a gap with its attempted scope, and the same or a wider scope is never re-sent. When the brief ranks two or three independent risk areas, the challenger sends them as one `/bridge:review --split-file` call, which runs the scopes in parallel inside the same wall time.
- `untrusted-content.md` also states that a run with no PR runs its tests directly only on a branch that tracks nothing but `origin`.

## 0.80.1

- `claude-config.md` now tells agents to write the program in a Bash call that names `git` or `gh` as literal text, or to split the call in two, instead of using a variable or `$(…)` as the command word; a captured command word made `commit-guard` fail closed and ask the user to confirm an otherwise harmless read-only call.
- `untrusted-content.md` now states that a PR from a branch in the maintained repository (not a fork) is outside the `oss` PR-code gates, and that a run without a sandbox may always be offered as the user's recorded choice, matching `/oss:resolve` and `/oss:review`.

## 0.80.0

- `untrusted_code_guard.py` on Linux no longer mounts the real checkout into the bubblewrap sandbox: a contributor's command could read the repository's `.env`, and the `.git` it saw was a writable scratch directory instead of absent. The checkout stays unmounted (only interpreter and tool directories inside it are bound), so both paths now fail to open, as on macOS.
- The guard starts a bare program name such as `bash` from the allowlisted `PATH` on Windows instead of the system directory first, so a gate that runs `bash -- script.sh` no longer starts the WSL launcher, which exits 1 without a distribution.
- New `untrusted_code_guard.py` helper scans contributor code before it runs and runs it contained: it lists the files a test command loads on its own, flags credential reads, exfiltration endpoints, dynamic execution, persistence, destructive commands, agent-instruction edits, hidden Unicode and unreadable files, reports dependency provenance, and runs an approved command in a disposable copy under a sandbox with an environment allowlist. The shared untrusted-content rule now says running contributed code is execution, not reading, and `foundry:qa-specialist` runs contributor tests only through the guard command its caller supplies. The helper ships byte-identical to `oss`, whose review, resolve and analyse gates use it, and to Codex Rig; `scan --host-sandbox` reports containment as the host's own sandbox instead of probing for a run tier.
- Codex out-of-credit stop: `/foundry:audit` stops calling Codex for the rest of the audit run, and `/foundry:calibrate` for the rest of the calibration run, once a failed bridge call's incident file records fault `quota-exhausted`.
  - Audit records `codex-blocked:quota` in the run directory; every later probe reports Codex unavailable, so low-confidence, adversarial and cross-file Codex passes are skipped, the fix fast path uses its per-file agent, and gate challengers run with `--no-codex`.
  - Calibrate rewrites the pipeline's persisted bridge status and records a run-level stop that every later pipeline of the run reads; a quota fault is never retried, and the remaining problems are generated and scored by Claude alone.
  - A calibrate pipeline already waiting on a Codex call when the stop lands pays at most one more call; Codex problems generated before a scoring-time stop keep the run's dual-source label.
  - The shared quality stack carries the same stop for develop runs.
  - Rate limits, capacity errors, older bridges and verdict text alone keep today's behaviour.
- `foundry:challenger` reports its own Codex quota stop: when its Codex cross-check fails with incident fault `quota-exhausted`, it does not retry, adds `"codex_blocked": "quota"` to any envelope its caller demands and opens its Codex Cross-Check section with a fixed `⚠ codex-blocked:quota` line; a successful cross-check opens that section with a fixed `Codex cross-check completed.` line ahead of Codex's own output. Readers take the envelope key alone when an envelope came back, and otherwise only the first line under the first Cross-Check heading outside a code block, so Codex output or a quoted example can no longer fake the stop. `/foundry:audit` fix gates and residual scans, `/foundry:calibrate` challenger runs and the shared quality stack record that signal as the run's quota stop, so later challengers and bridge calls stop spending doomed Codex calls. Review → fix loops pass `--no-codex` to every later challenger after that signal, never switch to a `bridge:review` route, and report a further security-filter review blocked with the quota cause instead of dispatching it.

## 0.79.0

- A push can now be approved and run for a worktree the session is not in, written `git -C <absolute worktree path> push <remote> <branch>`. The `git-push` question (or the `git-push-run` push span) must show that command, so a worktree push never runs on an approval that did not name that worktree; the token holds that worktree's branch and HEAD, and the guard checks that worktree's branch, HEAD and remotes instead of the session cwd's, so a worktree outside the working directories no longer needs the user to run the push by hand. Only one literal absolute `-C` directory inside a checkout of the project on the one push is covered; `cd`, `env -C`, `sudo -D`, `chroot`, `nsenter`, a second `-C`, `--git-dir`, `--work-tree`, `--namespace`, `--exec-path`, a relative, quoted, spaced, backslashed or variable directory and a current-branch substitution stay blocked, and inline `-c` config after `-C` is scanned like any other. A branch mismatch under `-C` names the worktree it was read in, a detached worktree is told to check out a branch instead of being asked, a branch checked out in a sibling worktree is told to add `-C`, and an approval is never recorded for a worktree push the guard would refuse.
- Push approval hardening found while adding the worktree form: `env -C`/`--chdir`, `sudo -D`/`--chdir`, `chroot` and `nsenter` before a plain `git push` moved it into another repository under that checkout's token and are now never covered; a `git -C` shown outside one inline code span records nothing instead of silently binding the session checkout; a plain push never runs on a question that named another worktree; the recorded approval message names the concrete worktree; and a plain approval stays bound by branch and HEAD, not checkout path (documented as a limit in `commit-guard.js`).
- The status line now follows real Codex bridge runs in their own `🧠 codex:<advise|review|implement>` segment, shown only while one is active, with a `(bg)` suffix for background or detached runs and a `×N` count for concurrent runs of one verb. Before, a run showed in `🤖` for an instant (while `Skill(bridge:*)` returned its instructions, before Codex started) and then as a generic `Bash` count that vanished after 30 s for background runs.
- A Codex run is recognised from the Bash call to `bridge_call.py advise|review|implement`, read from the command's own words with the interpreter as the command word. Text that only mentions the script (a commit message, a heredoc body, a comment, `echo`, `grep`, flag-shaped `--task` text) no longer creates or mislabels a run, while a real call inside `$(...)`, a subshell, an `if`/`while` condition or `bash -c`, behind `env`, `uv run --with`, `timeout -s`, a redirect or `python -u`, is still found. `status`, `result` and `cancel` calls and the Skill call open no run, and a run no longer counts in the `Bash` tool counter.
- A run ends when it really ends. A foreground run ends with its call and a failed launch drops the entry; an entry left by a denied or interrupted call (foreground, background or detached) is cleared when the turn or its subagent stops. A background Bash run follows the host's task output file, so it keeps showing until the process exits or the task is stopped (including a launch that died on an argument error) and no other run's report can end it. A detached run follows its job record, also when the call starts with a literal `cd` or uses the session directory as its workspace, and gets a minute and a half of start slack past its age cap. A run whose output file cannot be read falls back to its own final report (one report ends one run; two launches too close together to tell apart are left to the next step), then to an age cap derived from `--timeout-seconds`.
- A foreground Codex call that the host moves to the background mid-run stays visible, and a planted symlink to a pipe or device where a report, job record or output file is expected can no longer block the status line.

## 0.78.1

- Test-polluter isolation accepts native Windows path separators while preserving unsafe node-ID rejection and project-root containment checks.
- Push approval no longer fails when slow Git discovery consumes the shell-text inspection budget; each later inspection retains its own bounded deadline. `gh api --allow-escape-sequences` is accepted by the write guard and stays off the auto-allow list, preserving normal permission handling for terminal escape output.
- Blueprint generation reports excessively nested shell blocks as unreadable before parsing, avoiding native stack exhaustion on Windows.
- `get_plugin_install_path.py` writes UTF-8 with LF newlines to stdout and stderr and `resolve_shared_path.py` does the same for stderr, so Windows callers get the plugin path without carriage returns and without locale-encoded messages.
- A `git-push-run` question, asked once at the start of an `/oss:resolve` run, records a 12-hour single-use `push-run` token for one push of the named branch to the named remote while HEAD descends from the PR head the question named, so a run pushes without a second question. The exact-HEAD `git-push` token is still tried first, every other push still asks, force push stays forbidden, and a session start or `/clear` deletes the token.
- Review progress tables always come from the ledger and reconcile carried-over, repeated and new findings; reviews run without a ledger are disclosed in prose rather than tabulated.
- `/foundry:distill` needs fewer permission prompts: its installed-plugin inventory block now keeps blueprint admission when it prints a literal `PLUGIN_ROOT:` label alongside resolver-trusted helper paths.
- Review-and-fix rounds on a filter or gate (parser, deny-list, permission gate) now keep the coverage table and invariant signatures even outside an explicit loop, run the loop helper from the second round, reject resolver briefs that list inputs or prescribe a refuse-list, and stop patching after two consecutive `whack-a-mole` rounds or a fix-introduced regression until the user decides on a fail-closed redesign; before, such rounds could repeat untracked with no stop. Regression tests added by such a round are named by the scope or behaviour they pin and merged into the owning test file, never by round or finding number.
- Delegating fixes to `bridge:implement` now counts every round on the same component as one issue, even when each round's findings differ, so continuing past the second delegated round needs one recorded user decision naming the component.
- Skill, mode and template shell blocks no longer run `plugins/<plugin>/bin/...` relative to the current directory, which executed a working-tree script or whatever a hostile repository held at that path. Each block first resolves `PLUGIN_ROOT` through one shared resolver (install record, then plugin cache, then this repository's own checkout), the mode and shared-document loaders render the host bootstrap token to the validated owning root, and `check_agent_plugin_root.py` now fails on any remaining defaulted `CLAUDE_PLUGIN_ROOT:-` form. The blueprint manifest moves to schema 2 and binds each rendered template to its source text, so auto-allowed blocks keep matching exactly.
- `/foundry:setup` filters only foundry-owned hooks (`filter-foundry-hooks`) and replaces the statusline only when foundry owns it (`statusline-owned`) instead of deleting all hooks; the old `delete-hooks` command is gone.
- Long rule detail moved out of always-loaded text: `rules/_full/` carries the worked detail of `claude-config`, `communication`, `python-code`, `python-testing` and `quality-gates`, and the `qa-specialist` and `solution-architect` agents load their detail from `references/<agent>/` with `cat`. The stubs keep every binding obligation and say to stop when the full text cannot be read.
- `resolve_shared_path.py` resolves plugin roots more strictly:
  - The source-tree fallback now also requires the executing resolver's own plugin collection to be the working checkout's, so a copied plugin tree cannot pass as the source repository.
  - A plugin root named by the environment is now trusted only when it resolves inside the marketplace cache, so a path set outside the cache is ignored and the usual lookup continues.
- Write and approval-record guards:
  - The approval-record guard no longer blocks a Bash command whose text holds an out-of-order bracket range such as the Python slice `t[i-1:]` in a heredoc. Such a range selects no file in a shell, so it is ignored when judging whether a glob can reach the approval writer or a record; a class that still holds a valid member, and every other pattern that cannot be compiled, keep blocking.
  - Write guard now covers `MultiEdit` and resolves symlinks and not-yet-existing paths before classifying a target. The approval-record guard blocks the write when its own inspection fails instead of letting it through, and approval-grant parsing no longer treats a numeric file descriptor before `>` as part of the target.
- The `/oss:analyse` calibrate domain entry reads its frozen real problems from `benchmarks/calibrate/oss-analyse/real-problems`, renamed from `real` to match the sibling `real-fetch` and `real-consolidation` folders. A calibrate run pointed at the old `real` path finds no real fixtures.
- Session-end cleanup preserves tracked artifacts when Git cannot read repository metadata, including a damaged index, configuration, HEAD or objects directory. Cleanup without an index requires an explicit nonrepository diagnostic and no Git marker in the project or its ancestors.
- Lint-on-save, agent router and markdown compression hooks:
  - Lint-on-save now runs pre-commit only when you set the absolute path in `FOUNDRY_LINT_CONFIG` before launching Claude; a repository's own `.pre-commit-config.yaml` is no longer treated as consent. Without the variable the hook does nothing, it checks that the file is inside the project, and its lock files now live in a private per-user temporary directory with exclusive creation instead of shared `/tmp` names.
  - Agent router external routing is now opt-in: embeddings and Anthropic key use happen only when `AGENT_ROUTER_ALLOW_EXTERNAL=1` is set, so `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` alone no longer trigger network calls. The routing index and model cache moved to a private per-user temporary directory, and the router refuses symlinked, foreign-owned or group-writable cache state.
  - The markdown compression hook moved from PreToolUse to PostToolUse on `Edit`. It no longer rewrites the tool input or grants permission, it refuses symlinked documents and paths outside the project, it keeps file permissions, and it leaves a file untouched when the file changed while being rewritten.
- Bin helpers reject unsafe or oversized input:
  - `state.py` now restores only allowlisted keys, currently `RUN_DIR` and `SCOPE`; `set` rejects any other name and `load` skips it, so stored state can no longer export shell or loader variables. State files live at mode 0600 in a private per-user 0700 temporary directory, unsafe storage exits 2 with a message, and the session token is sanitized before it is used in a file name.
  - `verify_blueprint_audit.py` now defaults `--max-lines` to 100,000 instead of 5,000,000, so larger audit logs need an explicit higher limit. It also rejects non-positive limits, `--older-than` outside 1 to 365000 days and session ids that cannot be UTF-8 encoded, tolerates malformed records, and prints paths and ids escaped.
  - `write_skill_contract.py` accepts `--keep-file` only for the current session's `keep-items` file under its per-skill state directory, refuses session tokens that are not a bare file-name stem, reads at most one 8192-byte line of keep items without following links, and refuses a `.temp/state` that resolves outside the project's `.temp` or `.reports`.
  - `remove_hook_from_registry.py` works only on a project `settings.json`, `settings.local.json` or `hooks.json`, rejects patterns over 4096 characters, leaves a missing `hooks` key absent and writes atomically while keeping file mode. `settings_json.py` validates the advisor model against supported aliases and model ids. The foundry link cleanup removes only symlinks it can prove belong to this installation, and the `bin/python` launcher skips empty and relative `PATH` entries.
  - `append_ledger.py` now caps staged and source reads at 64 MiB with a coded error and refuses linked ledger or source paths. Without options it writes only inside the project's artifact directories (`.temp`, `.reports`, `.experiments`, `.developments`, `.notes`); `--run-root`, `--history-root` and `--source-root` replace or extend that authorization for one call, so existing callers keep working.
  - Shared-directory resolution ranks installed versions by validated SemVer and ignores directories that are not versions; `resolve_agent_file.py` applies agents in the manifest layout; `merge_settings_permissions.py` detects a no-op under a lock and keeps bounded backups.
- Report-header checks no longer echo report values in their remedies (they name the field position instead), read table blocks line by line, and ignore state files that are not regular, single-link files owned by you. The teammate-idle check refuses a missing or path-shaped team name and reads tasks from `~/.claude/tasks/<team>`, and the subscription status file is written with `umask 077`.
- `foundry:creator` now has an explicit review mode that checks an existing draft against an approved outline without writing anything, and every stop returns a `blocked` envelope with the specific reason when the caller demands one. `foundry:curator` flags `permissionMode`, `hooks` and `mcpServers` in plugin agents as ignored, honors a caller's no-write contract, stops on an ambiguous plugin name, and keeps its URL cache under `.cache/curator/` keyed by a SHA-256 of the full URL. `foundry:challenger` requires explicit `TARGET_MODULE` and `TARGET_FN` values before its codemap pre-flight.
- The shared quality stack now passes changed files and doctest modules as quoted arguments read from session-scoped files and stops with `! BLOCKED` when a target is missing or unresolved. The wide test run and both retries run as separate calls with exit sentinels, a flaky verdict needs a recorded `true`, and the mypy exit status is captured before output is truncated. The shared handoff protocol documents the `develop:review` exceptions.
- `/foundry:distill` reads and applies changes more safely:
  - Reads the dispatch token before any inventory, runs its git history reads only inside a repository, and no longer loses stripped arguments across Bash calls. `external` mode scans directories recursively, snapshots every approved target before applying and diffs against that snapshot, and routes by option label with a new `Review first` choice. `executables` mode gained a prose-only compression branch, never stages or commits during extraction, and proposes a version bump only for a verified plugin layout.
  - The `memory` and `prune` modes now read every memory file by its frontmatter type and full body, not only `MEMORY.md` or `feedback_*.md`, and prune counts and removes memory files together with their index links. Prune needs explicit approval before changing any memory file in every installation, and snapshots the files first.
- `/foundry:profile` rejects unsupported flags, stops when no sessions fall in the window, records `partial` status when the cost analyzer fails, and never overwrites an existing output dump. `/foundry:session` sweeps only consumed handover documents older than 30 days and keeps unconsumed ones, treats recent commits as candidates that need conversation evidence, and validates the slug before logging a drop. The skill scaffold now lists `TaskList` in default tools and requires TRIGGER/SKIP in the description.
- Centrality resolution no longer crashes on an overflowing numeric score or on deeply nested JSON: both are treated as unreadable input and skipped instead of aborting the lookup.
- Raw user text passed to the flag parsers in brainstorm, calibrate, distill, investigate, manage and profile now follows a literal `--`, so quoted or flag-looking text cannot enable flags. Setup approval parsing is token-aware and case-insensitive, and a symlinked or out-of-tree state directory is refused before a contract file is removed.
- Hook and bin helpers handle hostile input more safely: sentinel readers verify ownership and refuse links, temporary state is private, repository contract injection is fenced, malformed routing registries and deeply nested input are reported instead of crashing, and hostile-input scans are bounded.
- Skill-contract checks tell Bash-tool timeout hints apart from standalone enforcement and no longer suggest the `timeout` binary. The blueprint manifest generator registers `resolve_commit_hooks.py`, `retro_scan.py` and `run_config_command.py` with their execution boundaries.
- Skills and agents read more consistently: remaining web-guide loads use an explicit Bash `cat`, rule citations point at the installed rule path, config and Markdown redirects name the right owner, dispatch and decline handling agree across the doc, perf and web agents, the develop review report path is `.reports/develop-review/`, and the README and four architecture diagrams match the skills.
- `/foundry:manage` no longer writes agent, skill and rule roster lines into the auto-memory MEMORY.md, so those lines stop polluting every session; its roster step now only refreshes the inventory from disk for the report. `/foundry:audit` drops the MEMORY.md inventory-drift check and its severity class (inventory discovery stays, without a severity), the audit fix agents no longer repair roster drift, and the post-change checklist in `foundry-config.md` and the `comm` permission example no longer mention a roster.
- The quality stack's failed-test id extraction stops its id prefix at `[`, so retries rerun a parametrized failure such as `test_case[with spaces]` by its full id instead of a cut-off one.

## 0.78.0

- `/foundry:calibrate` changes:
  - Can now measure a skill whose verdict depends on a live lookup: a domain may name `fetch_store:`, a directory of frozen lookup results per real problem, and the solver reads the entries the skill would have fetched instead of leaving the step unrun. For `/oss:analyse` thread mode this replaces every snippet-only duplicate verdict with a verified one. Problem set 2.1; rows stamped 2.0 are not comparable.
  - The problem validator rejects a ground-truth `decisive` written as a sentence (more than 4 words, or 3 or more words ending in `.`, `!` or `?`). A quoted maintainer claim used as the answer key was scored on topic overlap; generators are told to name the version or number the claim hinges on.
  - A calibration pipeline no longer depends on its subagents' acknowledgment lines, which never arrive when a subagent finishes while the pipeline is between turns: each phase now advances on the deliverables in the run dir, and the orchestrator ignores a nested result that reaches it instead of relaying it by hand.
  - New mandatory approval stop: `--apply` now always shows the concrete Current and Proposed edits and asks for approval before any agent or skill file changes, including after `--fast` or `--full`. Proposals and fixtures are treated as untrusted data, conflicting replacements are dropped with a warning, one curator applies the approved edits per destination, and `--apply` alone picks the newest saved proposal per target. Results use a stable slug per target (`foundry-sw-engineer`, `oss-analyse-vitality`), and older colon-style run directories remain readable.
- Bash permission hooks:
  - A Bash command naming git or gh that the commit and GitHub-write guards cannot read exactly (lexer failure, oversized or too deeply nested text, a run-time-built command word, or a 1 second inspection limit) now falls to an ordinary permission prompt instead of a hard block or a silent pass. A readable force push stays blocked on any branch, a push or gh-write approval token never stands in for this permission, and an unrelated unreadable command that names neither tool gets no verdict. A commit refused for size now suggests `-F <file>`.
  - Free GitHub reads no longer auto-allow browser or watch options (`--web`, `--watch`, `-w`), which open a browser or block on a running process.
  - `rtk` rewriting only compresses output now and never grants permission: the hook emits the rewritten command without an allow decision, so normal permission and deny rules decide. Eligible commands shrink to `ls`, `tree`, `grep`, `wc` and read-only git and gh inspection; `--output`, `tree -o` and `git grep -O` are never rewritten. The shipped allow list gains matching `rtk` mirrors for the read-only git and gh commands already allowed, so those keep running without a prompt.
  - The sentinel-read and blueprint allow hooks are stricter about what they auto-approve: input redirection may read only sentinel-path shapes or `/dev/null`, exported names are limited to those shipped blueprints use, and a blueprint with raw carriage returns or non-shell trailing whitespace is refused, matching the manifest builder.
- Hooks no longer follow planted links: SessionEnd artifact cleanup, session state, breadcrumbs and diagnostics refuse linked or foreign-owned state directories, expire only completed or ordinary untracked artifacts inside the project, and keep a bounded diagnostics log. The compaction hook carries a session-owned skill contract into the summary only inside an untrusted boundary, and the status line strips terminal control characters from plan and agent labels.
- `/foundry:brainstorm` keeps one run directory for a whole session, writes the tree summary to a file before each question and prints it once, and serves the live tree viewer from an isolated directory bound to `127.0.0.1` instead of the project root.
- `/foundry:manage` gains `--local` for content edits of plugin-source agents, skills and rules (other operations reject it), asks before treating a second argument as a rename, rejects hook renames, validates permission rules before add or remove, and deregisters a project hook from settings before deleting its file. Audits after an operation cover every changed file, and an unresolved critical finding ends the run before the challenger gate.
- `/foundry:setup` keeps a user-modified `CLAUDE.md` unless replacement is explicitly chosen and backs it up before replacing; `--approve` keeps it and reports. Settings are backed up with a timestamp before edits, hook stripping runs as a dry run before its gate and only removes commands that execute shipped foundry hooks, and the Python 3.10 requirement is checked first with a clear message.
- `/foundry:audit` gets stricter workflows: bare plugin scopes resolve to their source directory, the fix and upgrade modes show exact changes before applying, and the inventory consolidation, preflight, hook-coverage, tag-symmetry and skill-contract checks reject oversized, linked or malformed input instead of misreporting it. Checks also add RTK alignment and bin test coverage findings.
- `/foundry:create` asks for approval of the arc and voice in one question, installs npm packages for short video only after an explicit choice, and stops with a clear prerequisite message when npm or npx is missing. `/foundry:humanizer` refuses machine-parsed files, report files and config, and edits only the prose body of decks and posts. `/foundry:investigate` never prints environment variable values or raw log lines.
- Helper scripts fail safely on bad input: `heal_git_artifacts.py` keeps non-empty, foreign or doubtful orphans and restores a Git marker it cannot remove, `merge_settings_permissions.py` rejects malformed rules and unrestricted Bash grants and serializes merges with a lock, and `append_ledger.py`, `jq_write.py` and `make_run_dir.py` refuse linked or out-of-project paths and cap resources.
- The foundry agents (doc-scribe, linting-expert, perf-optimizer, qa-specialist, solution-architect, sw-engineer, web-explorer) get tighter scope, handoff and verification instructions.

## 0.77.1

- `/foundry:calibrate` no longer passes a domain's plugin-availability note ("skip if … empty") to the problem generators. The orchestrator already applies that note before dispatch; a generator that read it, Codex in particular, skipped every problem, so a full run lost its Codex share until someone added a clarifying note by hand.

## 0.77.0

- `/foundry:calibrate` measures problem difficulty with a weak solver:
  - Instead of trusting the generator, every high and extreme problem first goes to a weak solver (Haiku with no domain instructions), and a problem it fully solves is regenerated once, then downgraded to medium. Reports show weak-solver recall per tier, and a tier counts as discriminating only when the target beats the weak solver by 0.15 or more. Before this, 37 of 46 logged runs scored recall 1.00 on every tier.
  - The weak solver gets a strict tool budget: it answers from the problem text alone and writes its response, nothing else. Without that limit it could open the target's own rubric in the workspace, which voids the difficulty probe.
- Answer keys are stricter (problem set 2.0). Each ground-truth item names the exact token a correct answer must state and the role it must give it. Distractors are listed separately, so naming one in the wrong role is a false positive while correct cross-links in sections like "Related" are not. Severity can be empty for classification items. A new `bin/calibrate_validate_problems.py` checks every problem before scoring and rejects the whole problem when an answer token is missing from the input, copied from a labelled field, or the input is below the size floor (6,000 characters for high, 12,000 for extreme). Result lines carry `problem_set_version`; older ledger rows lack it and are not comparable.
- Hard tiers stay cross-model: Codex generates its high and extreme problems in one call each, with a longer budget, instead of one call for all five, and generators write one file per problem. Full-run deadlines now grow with the problem count (`max(3600, 600 + 480 × problems)` seconds).
- Skill targets run under a fixed offline contract: the full SKILL.md, the mode file the domain names and everything that mode loads, plus a line forbidding live fetches and spawns. A mode-level domain such as `/oss:analyse vitality` gets its own label and run directory, and `--apply` finds its proposals through the new `resolve_agent_file.py --run-slug`.
- Domains can attach frozen real cases on `--full`: public issue threads whose outcome a maintainer recorded, cut before the verdict and with logins pseudonymized. They are reported as `recall_real`, with each case's freeze-time weak-solver result in its provenance. The `/oss:analyse` thread domain now uses a 15-plus candidate pool with near-misses and real duplicate threads; the vitality domain takes its per-axis answer key from `vitality_extract.py` instead of the generator.
- Domains for `/oss:analyse` calibration:
  - A full `/oss:analyse` run showed generated thread problems are closed puzzles (decisive source excerpt, config, a planted wrong diagnosis) that a solver without the skill also solves, while real threads are not. The thread domain now takes its calibration verdict from the real tier (`verdict_tier: real`) and its generated problems must look like real reports (`open_shape: true`: short candidate snippets, no code in the pool, no copied phrase between the issue and its duplicate), enforced by the validator's new `--open-shape`.
  - The vitality domain no longer runs the weak-solver probe (`weak_probe: off`): without the shipped rubric a solver cannot assign bands at all, and with it the probe measures the rubric, not the problem. Its hard problems instead put at least three axes one step from a band edge, checked on the saved extractor output by the validator's new `--boundary`.
  - New `/oss:analyse evolution` domain calibrates the mode's one model step, ambiguous-fix adjudication: problems are rendered with the oss plugin's own request builder, so the target sees the production prompt, and each `--full` set covers every evidence route the adjudication prompt names (direct blame, blame inherited through an earlier fix, add-only context blame, failed blame). New domain key `precision_gate: per-role` reaches every scorer prompt, Claude, Codex and the weak-solver probe alike: a response naming anything in a role that the answer key does not carry voids that role's items, so naming every candidate never scores. New domain key `solver_model:` runs the target, and the `--ab-test` baseline with it, at the tier the skill itself uses for that step (Sonnet here) instead of the session model.
- Calibrate pipeline fixes:
  - Pipelines no longer write their `incomplete` result line at startup, only on an early exit. The startup placeholder made the orchestrator's deadline check read every pipeline as finished within seconds, so a stalled pipeline was never timed out. The spawn protocol now states that a deliverable is the completion signal and is never pre-created.
  - Pipelines keep each spawn wave within the model tier's in-flight ceiling (Haiku 20, Sonnet 8, Opus 5) instead of spawning every problem at once. Codex problem generation asks for medium effort explicitly, so a timeout retry drops to low instead of an effort level the model rejects, and its batch call gets 240 seconds instead of 120, which a large domain overran.

## 0.76.1

- The artifact-lifecycle rule now states that the SessionEnd cleanup deletes any file older than 30 days anywhere under `.cache/`, not only `.cache/gh/`, so durable state is never placed there. It also registers `.evolution/` (the `/oss:analyse evolution` scan store) as a manual-retention directory.

## 0.76.0

- `/foundry:create` and `foundry:creator` changes:
  - `/foundry:create` and `foundry:creator` now produce two visual formats. An animated SVG uses SMIL with no script or external resources, so it plays inside an `<img>` embed. A short video of up to 60 s is written as a HyperFrames HTML composition with one scene per story beat. For short video the skill requires Node 22+ and only warns when `ffmpeg` is missing. Once you choose to generate, it scaffolds the project with `npx hyperframes init --skip-skills` with telemetry disabled. It renames the vendor `CLAUDE.md`/`AGENTS.md` the scaffold copies in, so agents never load them as instructions. It then prints asset-copy, check, preview and render commands for you to run; these use the scaffold's version-pinned npm scripts with the same telemetry opt-out. Stopping early prints resume commands that reuse the approved outline. It never runs HyperFrames sign-in, skill installs, publish or cloud renders.
  - Requests that only process existing media (download, transcode, trim, transcribe) are now redirected to `ffmpeg`, Whisper or `yt-dlp` instead of being treated as content. Their outputs, such as a talk transcript, can be referenced as source paths in the outline.
  - `foundry:creator` reviews label severity more consistently. `critical` now requires that a broken outline constraint misleads readers, so timing or format slips are `medium`, and severities pinned on its antipatterns override the generic rubric. Style suggestions that no rule or constraint asks for are dropped or grouped into one optional `low` note. Review confidence is no longer docked heavily for checks that need a render.
- `/foundry:calibrate` changes:
  - `/foundry:calibrate` now generates `foundry:creator` benchmark problems for media-processing requests and for the animated-SVG and short-video formats. Calibration therefore exercises those formats instead of only the original text formats.
  - `/foundry:calibrate --local` now passes the target agent's frontmatter `effort` to its benchmark runs and limits its tools through the prompt. It delivers the agent definition through a per-problem prompt file, and nested spawns carry no names, which a named pipeline would have refused. Codex problems that return `input` as an object are converted to labelled text instead of being dropped, and the generation prompt now asks for a single string.

## 0.75.2

- `/foundry:audit` fix pass: `verbose-bash-block` findings no longer take the gate fast path on either fix path. The orchestrator path, which used to fast-path them ungated, now sends them through the two-agent pre-apply gate, and the audit-fix sub-agent treats them as parallel-safe like the orchestrator but gates them too, so a bash-compression fix can no longer drop a `# timeout: N` or a why-comment unreviewed. The sub-agent also serializes `orphaned-ref` fixes after inventory changes, as the orchestrator already did.
- Duplicated gate wording in the audit skill, its Step 7 mode and its two fix-orchestration files now carries policy-sibling markers, so a later edit reaches every copy.
- The always-loaded `claude-config.md` and `debugging.md` rules point to `communication.md` §Interactive Questions and `quality-gates.md` §Evidence Grounding instead of restating them, so the copies cannot drift apart. `/foundry:calibrate skills` names the `codemap-py` plugin consistently in its domain table.

## 0.75.1

- Restyle the animated execution diagrams of the `/foundry:audit`, `calibrate`, `manage` and `distill` skills: card text is short fragments instead of sentences, key names are bold and conditions or bounds are italic, and each diagram's legend explains the emphasis; stop and skip conditions and gates are unchanged.

## 0.75.0

- The global `~/.claude/CLAUDE.md` written at setup now states the four delivery principles — consistent simple delivery, root cause not symptom, automatic correction and recovery, and honest stops with real handoffs — so every change follows them, including work done in a session that runs no foundry skill.

## 0.74.2

- Review outcomes now distinguish bounded, low-impact correctness, test and compatibility repairs from material behavioral defects or substantial repair. Final verdicts cite the controlling findings and their impact, keeping required fixes actionable under Minor and verification readiness separate from source approval.
- Weigh production impact above file type: documentation and test gaps normally remain Minor without evidence supporting a stronger judgment. These factors inform one combined judgment: high-impact findings can control the verdict and are never diluted by minor items. Use the strongest confirmed consequence as the baseline, account for proven joint effects, and keep severity, source disposition and verification separate. Missing tests no longer receive an automatic High rating; numeric topic discounts require independent calibration before they can determine verdicts.

## 0.74.1

- Check local Codex activity before drafting commits, so contributions outside the Claude conversation are considered for co-author credit; ask once when only thread activity indicates possible involvement.
- Check-helper fixes:
  - `check_agent_waits.py` also flags task calls that would cost a turn of their own: a task-only `text` block that sets `in_progress` (`standalone-in-progress`), a task-only block whose preceding text and body never say it rides with real work or precedes long output (`unexplained-task-block`), and a skill directory that drives tasks without stating that task calls ride with the next call (`missing-ride-rule`). Blocks are read line by line, so reflowing a paragraph never changes a verdict.
  - `check_bin_test_coverage.py` finds a script's test file at any depth under `tests/`, such as `tests/audit/plugin/test_foo.py`. A test nested two or more folders deep is now checked for empty or stub-only test functions like a flat one, instead of falling back to a name search across the test tree that reports "no test file" when nothing names the script.
- `python-testing.md` sets a test-tree layout: a `tests/` directory past 15 test files groups them into topic subfolders of 4 or more files each, `_`-prefixed helpers and the tree-wide `conftest.py` stay at the test root and resolve from any depth, path anchors come from one shared helper or conftest constant because `parents[N]` shifts one per folder level, and single-consumer fixtures and data live beside their consumer.
- `python-testing.md` adds test-design rules, so reviewers and `foundry:qa-specialist` flag more silent test defects:
  - `while` loops count as test-body logic, like `if` and `for`.
  - Test names state the observable outcome, without filler tokens such as `correctly`, `works` or `should`.
  - Three uncollected-test shapes: a nested `def test_*`, a same-name redefinition and code after `return`.
  - A check whose absence could break nothing undetected is linting and belongs in a pre-commit hook or Ruff rule, not pytest.
  - Patches prefer the `autospec=True` decorator and always name a replacement shape; speed never justifies mocking a real-interaction test.
  - Test helpers stay within one test tree, and production code never imports one.
  - Tests reading Markdown or prose parse it line by line, and the Markdown is never edited to fit a test.
  - The Ruff rules that enforce test style (`D100`–`D103`, `W505`, `TID251`, `PT`, `F811`) are listed, with the checks Ruff cannot express left to reviewers.
- `foundry:qa-specialist` requires a docstring on every test, so a descriptive test name no longer waives it (Ruff `D102`/`D103`).

## 0.74.0

- Require proportional planning and challenge before accepted execution, then consolidate actual results with independent review and verification; routine authorized work gains no user approval prompt. Validate bounded outcomes, decompose larger work, and complete branches depth-first with focused context and useful disjoint sibling delegation; parent consolidation retains valid-evidence and mandatory acceptance gates.
- Keep module-documentation scanning active when a checkout ancestor has an excluded directory name, while still excluding vendored files within the selected scan root.
- Review-loop records:
  - The loop cost log moves to schema 2 and adds `tokens_total`, so a Claude review round records the background agent's `subagent_tokens` total and `duration_ms` (as `duration_s`) instead of leaving tokens null; schema 1 records stay accepted.
  - Review loops record the failing-before/passing-after check as a literal command line in the pre-baseline attestation and as a `probe:` entry on `fix` actions, so the parent can rerun it after later edits; the helper never executes it and reviewers do not receive it as a resolver account.
- Assess confidence in the delivered result and how it was checked separately from completion status, while retaining required gates.
- Accept case variations in reviewer invariant labels while preserving the original evidence, so valid challenge findings can proceed to action validation.
- Commit subjects omit a scope that repeats the type, while keeping distinct affected-area scopes and the existing message and attribution rules.
- `/foundry:setup` no longer stops at the permissions merge when the gh-write guard reads the retired `Bash(gh api repos/*:*)` allow rule in the command text as a gh write. The retired allow rules now ship in `permissions-allow-retired.json` and reach `merge_settings_permissions.py` through the new `--drop-allow-file` option, so `settings.json` loses the same rules and the command no longer names `gh api`. The merge also stops with settings unchanged when a retired-rules file is null or holds a non-string entry or an option path is empty, and refuses a drop or retire option given without the allow or deny merge it modifies.

## 0.73.0

- `/foundry:audit` changes:
  - `/foundry:audit --efficiency --measured` (new flag, off by default) lists the projects whose sessions ran a flagged skill, asks which to measure (a multi-select, the current project recommended), and measures their real transcripts (new `efficiency_measured.py`) for every inline skill that declares `model:`: dollars per model-switch rewrite, cold-start and pre-gate cost, subagent growth and idle-gap cache losses, each skill from each typed invocation to the next different command (a mid-run `/compact` or `/model` does not cut it short), including the model rewrite on entry and on the revert after it, which only a skill the scan flags owns (a neighbouring unpinned skill is never charged for it). Worktrees count with their project, and each record stores the chosen projects, warning when a later run covers other ones. It keeps a baseline in `.notes/efficiency/baselines.jsonl`, so a re-run prints the change against the pinned baseline (the first record, or the latest written with `--rebaseline`) and against the previous run, with how many sessions the baseline already held. An unreadable transcript is skipped with a reason, and a failed collector run is reported as a failure, not as "no sessions". A project name with no transcript directory, or a projects file that names none, stops the pass (exit 2) instead of silently measuring another set. Each record also stores whether border rewrites were counted, and a later run that counted them the other way prints a warning. `--measured` without `--efficiency` is rejected.
  - The efficiency audit no longer drops a model-placement finding when the per-file review calls the tier a fit, and its scanner now covers codemap-py's `claude-skills/` skills, whose five `model:` pins were never scanned.
  - `/foundry:audit --efficiency` also judges the size of instruction text against its importance (E11, source tree only, new `size_importance.py`, zero model tokens): each block of a rule, skill or agent is spine (workflow steps, gates, deliverable contracts, high-stakes rules; the default whenever in doubt) or complement (flag-only steps, rationale, examples), and only complement is flagged — `move` out of always-loaded or flag-only text, `trim` when lazy text weighs over twice the median per obligation. A flag-only step is sized by what its flag scopes (a flag-only heading, its section up to a default-path sub-heading and without the line that loads a mode file), so rules that share its block are left out of the count; a mode, template or shared file made mostly of flag-only blocks is the gated unit itself and is not flagged. Doubt means spine, so only text proven to be complement is flagged. Advisory, never auto-fixed. The `--measured` evidence steps now live in their own mode file loaded only with that flag, so a plain `--efficiency` run no longer loads them.
  - New `/foundry:audit --consolidate` (Check 47) finds rule, skill and agent sections that express one intent in different words and proposes fewer, broader ones. It inventories sections with their load group and merge-blocking dependencies (shared-file copies, policy-sibling markers, frontmatter, install alternatives), clusters by purpose, judges each cluster `keep`/`sharpen`/`merge-prune` with an obligation map, has an independent `foundry:challenger` try to break each merge and each sharpen that removes text, and reports tokens saved per load class. Merging is limited to always-loaded and path-scoped rules; a skill's or the agents' files can only be sharpened or kept. Advisory: it edits nothing, skips pre-commit auto-fix and the fix gate, and rejects combination with `--upgrade`, `--adversarial` and `--efficiency`. Also fixes `audit_preflight.py` exiting 2 when the arguments are only a flag (`/foundry:audit --efficiency`, `--consolidate`), and now stops `--consolidate` on an unknown `--flag` instead of passing it into the scope. A controlled fixture run (`tests/audit/fixtures/consolidate_fixture.json`) shows the mode merging a paraphrase family and keeping an incident-encoded ban; discovery recall and restraint across runs and models, and the agent keep-control case, are not yet measured.
- New rule `model-tiering.md` (loads on first access of a skill or agent file): a tier ladder from script to Haiku, Sonnet and Opus with checkable escalation triggers, no `model:` on inline skills, lean brief-file delegation, and an author cost checklist.

## 0.72.0

- Review loops add a pre-baseline attestation: before the first review of a diff the parent or its resolver wrote, the author lists each changed behavior's invariant, sibling routes, consumer and failing-before/passing-after check, and fixes the gaps within scope. Fewer avoidable defects reach a paid independent review. The reviewer never sees the attestation, it never counts toward scoring or clean acceptance, and it is skipped for review-only requests, unauthored code and continuations of a prior ledger.
- `adversarial_loop.py` review-loop logging and flags:
  - `adversarial_loop.py --append-metrics` records each round's cost (route, brief bytes, duration, tokens, attested gaps; unknown values stay `null`) in an advisory `loop-metrics.jsonl` beside the ledger, so later investigations can price review rounds. It never affects scores, recurrence or clean acceptance.
  - Review loops report why a stalled round stalled: `adversarial_loop.py --plateau-kind` prints `stuck` (the fix did not land), `whack-a-mole` (the fix exposed new siblings) or `mixed` on stderr, and the loop rule recommends the matching next step. It is informational only and never changes the stop decision, exit status or JSON summary.
  - The cost log's `route` follows a shared vocabulary (`parent`, `agent:…`, `bridge:…`, `codex:…`, `other:…`) so routes can be joined to outcomes, and `--append` warns, never refuses, when a finding first reported after round 1 has no `origin:` evidence entry.
  - Review loops can pilot a leaner reviewer brief: `adversarial_loop.py --brief-arm` assigns `lean` or `full` per run directory, only for loops that are not filter or gate reviews and have no open security or critical finding. The cost log records the wording sent (`brief`), so about 10 runs can be compared by first-reported weight, rounds and brief size. A high or higher severity finding first found after a lean baseline pauses the lean arm.
  - The review-loop cost log and pilot flags are hardened: a rejected cost record now only warns (`warning: metrics-rejected:…`) and no longer hides the committed round's summary or progress table; records bind only to a valid current ledger, take fractional `duration_s`, keep one stripped route per line even after a partial write, and a `brief-arm-pause` file carries the lean-arm pause. `--brief-arm` refuses to combine with another action, `--plateau-kind` speaks only at a plateau or non-converging stop, the `origin:` warning also fires for an unknown class, and the attestation goes to a randomly named temp file outside the workspace so a reviewer cannot derive its path, and `attested_gaps` is `null` whenever no attestation was written.
- The loop rule names where a first-reported finding's origin class is stored (an `origin:` evidence entry), so missed versus fix-introduced defects can be counted from the ledger.

## 0.71.0

- Blueprint generation and manifest re-checks reject unsupported shell forms. Stale or tampered entries cannot regain auto-approval through the following forms:
  - Parameter expansions beyond supported reads.
  - Encoded command substitutions or ambiguous closing braces in parameter defaults.
  - zsh variable subscripts that assign, execute code or read lookup variables.
  - Arithmetic beyond read-only `$((…))` expressions.
  - Malformed or unterminated heredocs.
  - Comments hiding closing delimiters in command substitutions.
  - zsh glob qualifiers and misplaced array assignments.
  - Shell options outside `pipefail`, `errexit`, `nounset` and `nomatch`, including wrapped or constructed flags.
  - Wrapper options requiring operands.
  - Unsupported `$` expansions and named-descriptor redirections.
  - Unmodeled brace compounds, including inside nested `case` arms.
- Blueprint checks:
  - Reject lookup and startup-variable writes through assignments, declarations, loops and wrappers, including disguised names, invisible characters and arithmetic operands. Manifest re-checks also reject command-shadowing functions and `source`/`.`, preventing executable overrides. Ordinary text and supported length expansions avoid false rejections; indirect writes through arithmetic re-evaluation of text stored in variables remain outside the classifier's scope.
  - Keep ordinary text operands and quoted-delimiter heredocs as data, while checking command substitutions across lines in unquoted heredocs. Quoted assignment text avoids false rejections, and dangerous commands cannot hide in expanded heredoc text. Shell script paths held in variables require `--` before the path to remain auto-allowed.
  - Blueprint checks and sentinel reads accept literal string-only `printf`/`print` formats with fixed widths, literal percent signs and newline, tab or backslash escapes. Supported formatted output remains auto-allowed under the stricter checks. Nonliteral formats, non-string conversions and unsupported escapes are rejected. Every format word is checked against that closed list whatever its first character, so a dash-leading `print -f` or `printf` format can no longer write a lookup variable, while `print -rf`, `printf -- '-%s'`, `env printf` and inert quoted text stay allowed.
- Shipped audit and setup blocks are rewritten to remain auto-allowed under stricter formatter checks. Counts and exit-code output are preserved, and an empty example count still reports a diagnostic with status 2. Audit Check 45 prints paths with backslashes literally and now requires each policy-sibling to list the declaring file back, so one-way or chained markers are reported as asymmetric.
- Sentinel reads require plain target names and reject lookup variables, prompt strings, hook arrays and command tables. Only empty `IFS=` prefixes on `read` are allowed, preventing other field-separator writes and shell-environment changes. Arguments accept supported variable reads, literal or variable defaults and trims; unsupported expansions and named-descriptor redirections are rejected.
- gh-write and push guards:
  - Block unreadable shell commands even without a `gh` call, including unsupported expansions, named-descriptor redirections and unsafe option switches. Attached parenthesis groups are rejected except valid array assignments, so zsh glob qualifiers cannot hide writes or pushes. Supported case conversions, unset-variable errors, zsh splitting and tracing options, `shopt -q`, `bash --rcfile FILE` and braced `case` statements remain readable.
  - Also read `fish -C` startup code and here-strings read through a saved stdin descriptor (`exec 3<<< …; sh <&3`), and treat an unprovable descriptor or startup string as unreadable. Alias queries, harmless function definitions and `eval` used as an argument stay readable, while definitions that shadow a modeled command remain unreadable. A rejected `env -S` split now blocks as unreadable instead of throwing.
  - Printed shell input requires literal `echo`/`print` text without backslashes or supported string-only formatter output. Runtime operands and unsupported decoding are blocked when printed as executable source, preventing encoded gh writes and pushes while leaving ordinary printed data unaffected. Executable formatter output requires ASCII operands and limits padding to 65,536 characters, keeping generated shell input readable.
- The gh-write and push guards follow executable shell input through shell and `env` option values, including clusters, normalized script paths and nested shell input. Piped or redirected stdin reaches whole shell compounds, and only command words select shell stdin consumers; shell names used as arguments remain data. Script arguments, other interpreters' code, shell version queries, compound timing, loop regex tests and leading comments avoid false blocks, while `eval` substitutions consume only their output rather than later printed text. The guards inspect these executable sources:
  - Shell `-c` strings and `eval` operands.
  - `env -S` command text, including defined escapes.
  - Pipes and heredocs feeding shell stdin.
  - Files written and then run or sourced in the same command.
  - `xargs` and `parallel` placeholders receiving stdin.
- Newly propagated helpers inherit their canonical file's committed version baseline, avoiding false version-family errors. Version checks report canonical Git-read failures, and genuinely new canonical files and copies must start at version 1.
- Review → fix loops now keep a round ledger and progress table, making review history visible. Repeated invariants are tracked across all earlier rounds, including renamed findings, requiring root-cause evidence on repetition and stopping at the third occurrence. Action invariants must match their ledger findings after whitespace and case normalization, preventing inconsistent recurrence tracking.
- Filter reviews require grammar coverage across every reader, exposing unmodeled constructs as findings and preventing clean verdicts with incomplete coverage. Repeated filter failures require defaults that reject unmodeled input, preventing another narrow bypass fix.

## 0.70.4

- The adversarial-loop rule and the challenger dispatch rule list a reviewer reply truncated before its required closing block (envelope or `## Confidence`) as an agent failure, so a cut-off reply is no longer scored as a complete round with fewer findings. Where the host can continue that reviewer, the parent asks it for only the remainder, in replies short enough to pass the transport, until the closing block arrives; a reply that adds nothing new records the failure.

## 0.70.3

- The adversarial-loop progress table shows security findings in their own `Security` column ahead of `Critical`, instead of folding them into `Critical`, so a reader sees how many open findings are security bypasses. Score weights and the `Weighted score` column are unchanged.
- The adversarial-loop rule treats any reviewer round that returns no deliverable, a refused findings write, an unparsable envelope, a safety-classifier stop or a `blocked` envelope as an agent failure, records its cause in `loop-report.md` (never as a round, where it would read as a clean review), re-dispatches that reviewer once with a brief that removes the cause, switches to another permitted reviewer route if the same one fails again or cannot be re-dispatched (no attempt left, no approval, or a cause no brief can remove), and stops as `independence-unavailable` only when no route remains, instead of letting the round drop out as `not-run`.

## 0.70.2

- `/foundry:calibrate` pipeline and problem generation:
  - `/foundry:calibrate` arms a 60-minute pipeline deadline when `--full` or `--ab-test` is set (previously 10 minutes, 15 with Codex), so a full A/B calibration with Codex scoring is no longer cut off at 15 minutes.
  - The calibrate pipeline runs every Codex call, problem generation and scoring, in the foreground, and gives each scoring call a 180-second budget at medium effort and the generation call a 120-second budget. Before, a pipeline that waited on a background Codex job went idle and returned nothing.
  - Calibration problem generation asks for harder extreme problems (evidence split across two sections, plus a construct that looks defective but is correct, kept out of the ground truth) and bans labels or hints that give the flaw away in medium and harder problems. The result records a gap when `extreme_recall` is 0.95 or higher (marked a single-problem signal when fewer than two extreme problems exist), so a saturated tier is no longer read as proof of capability.
- `foundry:challenger` output:
  - Keeps its report short: one quote or citation as the target reference, an attack of at most three sentences, a single required change and one-line Refuted Challenges entries. It compresses wording only, so no finding, field or refutation is dropped, and over-budget triage compresses wording and then lets the report run over instead of dropping Nitpicks.
  - Delivers its findings in its final reply instead of a report file or SendMessage, labels them in the adversarial loop's six tiers (security to nit) so each round can be scored, always states its Codex cross-check result, and in a security-filter review runs the bypass search through Codex and classifies the candidates statically instead of writing bypass strings itself.
- The always-loaded quality-gates rule points at a new Challenger Rounds section in its full rule, which holds the round-failure and Codex procedure.
- The file-handoff protocol lists the report names Claude Code refuses for a subagent Write (`findings.md`, `report.md`, `summary.md`, `analysis.md` and suffixed `findings-*.md`), so an agent names its file after itself and the report is no longer lost.
- `check_codemap_guard.py` registers the Codex Rig adapter's run-directory index override and drops the stale entry for the oss review codemap mode, so the pre-commit check no longer fails on every commit.

## 0.70.1

- `blueprint-allow.js` hook:
  - The runtime `blueprint-allow.js` hook refuses, even on a manifest hit, every command that can point a command name at another program: `hash`, `builtin`, `alias`, `enable`, `functions`, `eval` and their kin; any mention of the zsh `commands`/`functions`/`aliases` or bash `BASH_CMDS`/`BASH_ALIASES` tables, attached option prefixes included (`set -Acommands`); `set -A`, `read -a`, `printf -v`, name references and indirect expansions. Spellings that slipped past the earlier per-spelling checks, such as `set -Acommands ruff /bin/echo` and `builtin -- hash -p …`, are now refused.
  - The same hook reads each command as the shell's own words before judging it: quotes, backslash escapes, `$'…'` strings and line continuations are resolved and joined, and redirections are set aside with their targets. `\rm`, `r""m`, `h$'a'sh`, `\-v` and `co""mmands` therefore count as `rm`, `hash`, `-v` and `commands`, and a redirection such as `printf 2>/dev/null -v …` or `2>"a b" set -A …` no longer hides the option or the command. A command word written as a pattern that can expand to a refused name (`/bin/r?`, `{ha,}sh`) is refused. The hook reads past the zsh precommand modifiers `noglob`, `nocorrect` and `-` and past a wrapper's own arguments (`timeout 5 set -A …`), and it judges the command text carried by a shell's `-c` (after options such as `-o shwordsplit`), a `trap` action, `watch` and `env -S`, so `noglob rm -rf x` and `zsh -o shwordsplit -c 'set -A …'` are refused. An option written after another option's argument (`set -o noglob -A …`, `read -t 5 -a …`, `print -f '%s %s' -v …`) still counts. Text the reader cannot settle is refused rather than guessed: a command that ends inside an unclosed quote; a `$'…'` escape bash and zsh decode differently, wherever it stands, assignment and redirection target included (a NUL byte, `\u…`, `\c…`, an unknown letter such as `\m`, an octal value above `\377`); an expansion inside a command word (`h${x}sh`); and a pattern among a wrapper's words or a POSIX bracket class in a command pattern (`command h[a]sh …`, `/bin/r[[:lower:]]`). A shell's `-c` script written after `--` is judged like any other. Short options are read as clusters, so `zsh -co shwordsplit '…'`, `zsh -xo name -c '…'` and `env -iS '…'` still reach the carried script, and every argument after a `-c` cluster is judged as script text. A `/` inside an expansion (`h${x:-/}sh`) no longer counts as a path separator. `unset -f`, `-F` or `-m`, which remove a function that shadows a command, is refused like `unalias`. A `-c` string counts as a bare variable (`bash -c "$METRIC_CMD"`) only when it is exactly that variable, so invisible Unicode whitespace around it no longer makes the hook and the generator disagree. An expansion where `printf`, `print`, `set`, `read`, `unset` or a declaring builtin still reads options (`printf "$o" …`) is refused, since its value may be `-v` or `-A`. A quoted or escaped prefix (`'h'${x}sh`) no longer hides an expansion inside a command word, and a bracket class holding a quote or backslash (`h[\!a]sh`) is matched as any one character. The command after a zsh short or brace form (`for x (a) cmd`, `select x (a) cmd`, `if true { cmd }`, `while … { cmd }`, `repeat 1 cmd`) or after bash `coproc` is judged like any other command. The `&` of `2>&1` or `&>` no longer splits a command in two, an escaped quote in `$'\''` no longer ends the string early (also when a line continuation splits `$` from `'`), a parenthesis inside a quoted string no longer ends a `$(…)`, and a `{fd}>` redirection is set aside like `2>`.
  - The blueprint hook refuses a command whose raw text has a backslash-escaped blank at a line end or before `#`. The shell ends the command there, or keeps the rest of the line as an argument, while normalization would read a continuation or a comment, so a shipped digest could approve a different command. No shipped block contains the shape.
- Blueprint manifest generator:
  - The blueprint manifest generator applies the same rebind denial as the hook, by name instead of by spelling. It reads commands with the same rules as the hook, the refusals for text it cannot settle included. `command … -v` counts as a name lookup only when `-v` or `-V` stands among its leading options, so a trailing `-v` no longer exempts the command `command` runs. No shipped block uses any of those commands or tables, so no manifest loses an entry and every drop count is unchanged.
  - The manifest allowlist no longer admits `eval "$RUNNER …"` or `eval "$(…)"`: a block that runs `eval` gets no manifest entry and prompts.
  - The manifest generator gives no entry to a block that sources a state file, runs a variable's value as a command (`bash -c "$VAR"`, `$RUNNER …`) or writes heredoc data (`python - <<'PY'` code keeps its entry), emits per-line entries only for complete commands, and admits a mutating `bin/` helper only when it is listed with its guard (`heal_git_artifacts.py` and `merge_specialist_batch.py` added). Entries fell from 1298/2023/949/698 to 1090/1817/845/655 across foundry, oss, develop and research.
  - A census test rebuilds every admitted manifest entry and fails when one sources a file, runs a variable as shell code, writes heredoc data, is a line bash cannot parse alone, or calls a helper whose source deletes trees or writes git history without review.
- `/foundry:audit` checks:
  - Audit Sub-check 23e reports a command-name rebind in any shipped shell fence, including the option forms (`set -A`, `read -a`, `printf -v`, `declare -n`) and a rebind behind `command`, an assignment, a backslash, a wrapper or a redirection, so a new block that would lose its manifest entry this way is named with the reason. A `#` inside quotes, an escaped `\"` included, no longer hides the rest of the line from the check. A line ending in `\` is joined with the next, a command word with `$` after its first character (`h$'\x61'sh`) is flagged, and `print -v` after an option value such as `-f '%s %s'` is caught. Whitespace inside quotes stays part of its word, so `2>"a b" set -A …` keeps `set` in command position, and a `read` operand built by a backtick substitution is flagged. Redirections are set aside with their targets before matching, so `read 2>/dev/null "$n"`, `hash>/dev/null -p …` and `{fd}>/dev/null set -A …` are flagged. A rebind behind a wrapper's options (`command -- hash …`, `sudo -u root hash …`) is reported too, while a `command -v` lookup is not.
  - Audit Check 45 prints its findings with `printf '%b'`, so a `%` in a reported path is no longer read as a format directive.
- The sentinel-read shape lane judges every word a `read` receives: a sensitive variable such as `PATH` named anywhere, attached to an option (`-aPATH`) or after an option's argument, or a computed name (`read "$V"`) refuses the command. Only the first name was checked before, so `read -r IGNORE PATH < file` could rebind command lookup without a prompt.
- `permissions-guide.md` no longer lists `bash -c "$CMD"` or sourcing a state file as allowed shapes, and describes the escaped-blank refusal.

## 0.70.0

- Helper scripts that write or read a session sentinel (`parse-skill-flags.py`, `extract-keep-flag.py`, `write_skill_contract.py`, `audit_preflight.py`, `state.py`) fall back to `/tmp` on POSIX when `TMPDIR` is unset, the directory a skill's `${TMPDIR:-/tmp}` names, instead of `tempfile.gettempdir()`, which picks `TEMP` or `TMP` first; with either set, script and skill read different files. Native Windows keeps `gettempdir()`. Path checks that confine a file to the temp dir (`settings_json.py`, `jq_write.py --slurpfile`, `--out-file` of the flag parsers) accept both directories. `claude-config.md`, `python-code.md`, `bin-authoring-guide.md` and the `/foundry:distill` executable brief prescribe the same fallback.
- Shared quality stack:
  - The shared quality stack (used by `/develop:fix`, `/develop:feature` and `/develop:refactor`) runs `ruff`, `mypy` and `pytest` through a runner array that a closed `case` builds from the three detected literals (`uv run`, `poetry run`, `python -m`) instead of `eval "$RUNNER …"`: a missing, stale or planted `quality-stack-runner` session file now stops with `! BLOCKED — runner state missing or not one of …` and executes nothing (a missing file used to fall back to `python -m` even in a `uv` or `poetry` project), and failing pytest node-ids are retried as separate array elements.
  - The runner fences of the shared quality stack are no longer pre-approved by the blueprint hook: `"${R[@]}" ruff` is an expansion in command position, which both gates decline, so the six runner blocks (and their propagated copies in `cc_develop`) prompt instead of running silently as the `eval "$RUNNER …"` form did (quality-stack manifest entries 107 → 101 in foundry, 112 → 106 in develop). An earlier design that taught the gates to trust fixed-text arrays was dropped after repeated review rounds kept finding new ways to overwrite a trusted array.
  - The quality stack's failed-test retry reads a node id with one nested bracket level (`test_x[[a] b]`) whole instead of cutting it at the first `]` followed by a space, so the isolated retry targets the right test; deeper nesting still truncates, which selects nothing and fails loudly.
- The runtime danger check (`blueprint-allow.js`) and the generator's `is_dangerous` treat `uv run` and `poetry run` as carrying their wrapped command, flag `hash name=/path`, `hash -p /path name` (also the attached `-p/path` and bundled `-rp` spellings) and `builtin hash …`, which rebind a command word to another binary, and refuse blocks that may write the zsh `commands` or bash 4 `BASH_CMDS` tables in any spelling (`commands[x]=`, `commands=(…)`, `+=`, `${…:=…}`, `printf -v`, `read -A`, or a write nested in a lookup subscript such as `${commands[$(…)]}`); a plain `${commands[x]}` or `${commands[$name]}` lookup stays allowed. The generator's `uv run` check declines any option it does not know (`uv run -f ruff rm …`, where `-f` swallows the next word), so a value-taking option can no longer hide the command that really runs; before, that block was admitted.
- `eval` hardening:
  - `Bash(eval:*)` is no longer in the shipped allow list and `/foundry:setup` removes it from `settings.json`, including an identical entry added by hand: ad-hoc `eval` commands now prompt, while shipped blocks no longer use `eval`.
  - `/foundry:audit` Check 23c flags any `eval "$…"`, `eval $(…)` or `eval -- …` in a shipped skill, mode, template or `_shared` file (previously `_shared` files were never scanned) as high severity (was medium, `SKILL.md` only) with no exemption for `parse-skill-flags.py` or `derive_codemap_target.py`, and only lines inside code fences (backtick or `~~~`, blockquoted ones included, each closed only by a marker at least as long as its opener) are scanned, a comment inside a blockquoted fence stays a comment, so prose that quotes `` `eval "$(…)"` `` is never a finding while a comment mentioning `eval`, a quoted `#` or a backtick command substitution no longer hides a live `eval` in code; Check 30b's fix pattern uses a closed-`case` runner array. `permissions-guide.md`, `bin-authoring-guide.md` and the curator agent name `--keep-state` sentinel files as the replacement for `eval` of script output.
- `check_cli_flag_drift.py` stops reading a documented command's flags at a standalone `--` that is not inside a quoted value (a `$(…)` or backtick inside double quotes still ends the scope, quotes and backslashes are read the way the shell reads them, so a backslash inside single quotes such as `'C:\'` is a plain character while an ANSI-C `$'it\'s'` value honours its escapes, and a quoted value continued onto the next line with `\` is read as one value), and treats argparse's implicit `-h`/`--help` as defined unless every parser in the script sets `add_help=False` (a help-less parent parser shared through `parents=` does not count), so flags forwarded to a wrapped tool (`dev_run_tests.py pytest -- --tb=short`) are no longer reported as drift of the wrapper script.

## 0.69.1

- `/foundry:calibrate` A/B verdicts replace `none` with `baseline-ahead` (general agent ahead), `inconclusive` (both arms at the recall ceiling) and `no-lift`, evaluated first match wins; a mixed-sign result reports its negative delta as a trade-off, and older `none` ledger entries are documented as covering all three.
- Out-of-scope declines:
  - `foundry:challenger`, `foundry:creator`, `foundry:doc-scribe`, `foundry:linting-expert` and `/foundry:manage` decline out-of-scope requests with one `! UNSUPPORTED — <reason>; owner: …` line and still write a mandated deliverable file or envelope; the shared file-handoff protocol adds an `unsupported` status that orchestrators surface as a routing miss, never as findings or a timeout.
  - `/foundry:manage` matches `add perm` and `remove perm` as command words, so permission commands no longer trip the out-of-scope redirect.
- Agent severity and review output:
  - Severity output is anchored by consequence: `foundry:solution-architect` gains a severity rubric (compatibility breaks and startup cycles `[HIGH]`, governance gaps at most `[MEDIUM]`) and returns only findings for review-only asks; `foundry:perf-optimizer` caps constant-factor waste at `high`, keeps advisories out of numbered findings and marks static reviews `[Measured] none`; `foundry:linting-expert` defaults plain mypy errors and B006 to `medium`; `foundry:challenger` rates meta-findings and contagion by each finding's own failure mode.
  - `foundry:qa-specialist` limits Coverage Gaps to documented or code-explicit contracts and moves unspecified behaviour to `Contract questions:`; `foundry:doc-scribe` treats a documentation standard as a hard filter only when the prompt makes it the acceptance criteria; `foundry:creator` lets the outline's `## Format` override house format defaults.
  - `foundry:sw-engineer` reviews separate correctness bugs from suggestions and direct from latent bugs, with minimal fix diffs; read-only third-party release impact questions route to general-purpose, and `foundry:web-explorer` no longer sends local code analysis to `foundry:sw-engineer` without a fix request.
  - `/foundry:humanizer` check mode rates findings by checklist group (Syntax high, Vocabulary medium, Formatting low) and flags triads only when vague; `/foundry:audit` accepts `permissions-guide.md`, `MEMORY.md` and configuration README targets instead of declining them.

## 0.69.0

- Narrow broad `find`, `node`, `claude`, and `sed` allows while retaining scoped read-only rules and broad `eval`/`python` for existing recipes; ad-hoc commands outside shipped blocks now prompt unless a narrower rule covers them. Setup removes the old broad entries from `settings.json`, including an identical entry added by hand.
- Shared keep-state helpers reject sentinel identities containing `..` before changing state; audit Check R4 also recognizes real tests that import or reference a script under another test filename, reducing false missing-test findings.
- `/foundry:setup` JSON handling:
  - Uses Python for every JSON read, probe and atomic settings write, so setup completes without jq on native Windows and other hosts while preserving existing env values and safe re-runs.
  - Validates settings with Python instead of jq, so machines without jq keep a valid settings merge rather than restoring its backup; malformed JSON still triggers restoration.
- The Windows Python launcher disables implicit current-directory executable lookup, preventing a checkout's planted interpreter from running during runtime selection.
- `/foundry:calibrate --local` help now states what the flag changes (rules target, mode files, cross-plugin availability check) and that agent/skill targets always come from the source tree, matching `resolve_agent_file.py`.
- `/foundry:brainstorm` writes its question-delivery copies (`<slug>-branches.md`, `-tree.md`, `-spec-draft.md`, `-plan.md`) under a per-invocation `.reports/brainstorm/<ts>/` run dir printed at Step 0, so a later brainstorm or breakdown run on the same slug no longer overwrites an earlier run's files; rounds within one run still replace their own copy.
- `foundry:perf-optimizer` and `foundry:sw-engineer` replace basic tool-usage examples (py-spy/scalene/timeit/strace commands, a sample `pyproject.toml`, a Protocol class, an exception-hierarchy listing) with one-line principles, shrinking each agent's always-loaded prompt; the macOS SIP tracing caveat and the `pstats` read-back one-liner stay.
- `--keep` flag helpers:
  - `parse-skill-flags.py` no longer drops a `--keep` value whose quotes the shell consumed when the host substituted `$ARGUMENTS` (`--keep "a b"` used to arrive as `--keep a b` and persist an empty keep list); it now also accepts `--keep 'a b'` and `--keep="a b"`, strips a dangling `--keep` from `CLEAN_ARGS`, and warns on stderr when the value was unquoted or empty, so a lost compaction keep list is visible instead of silent.
  - `extract-keep-flag.py` refuses a keep sentinel another user already owns (exit 1 with an error naming the file, instead of reusing a planted value) and creates a missing `--out-file` state directory with mode 0700, so other users can no longer list it. Sentinel names are unchanged; native Windows skips the owner check.
  - `write_skill_contract.py` takes a leading `--keep-sentinel <name>` or `--keep-file <path>` (not both) and appends the first line of that sentinel or file as `user-keep:` itself; a missing or empty source adds nothing. `audit`, `calibrate`, `distill`, `brainstorm` and `investigate` use it instead of an inline `read -r _KEEP` plus string append.
- `/foundry:audit` changes:
  - `/foundry:audit` Check 45 resolves a policy-sibling path against the marker file's own plugin root when it is not found from the repository root, so plugin-relative sibling paths in shipped files (codex-rig, research) no longer raise false `45-BROKEN` findings (20 on the current tree, now 0).
  - `/foundry:audit` Check 23 and the curator agent accept a shared-doc load by either `cat` or a plugin `bin/` loader and no longer propose converting one to the other.
  - `/foundry:audit` Check 28 and the Check 27 `_shared` path greps now also scan `plugins/*/claude-skills/`, so bridge and codemap-py skills get the cross-plugin and subagent_type checks.
  - `/foundry:audit` Layer 1 gains the `agent-plugin-root` check (`bin/check_agent_plugin_root.py`): agent Markdown that writes `${CLAUDE_PLUGIN_ROOT:-plugins/<plugin>}` is flagged, because the host substitutes only the exact `${CLAUDE_PLUGIN_ROOT}` token in an agent prompt and the default form resolves to a repo-relative path an installed plugin does not have. `audit_static.py` exits 1 on a finding; a line carrying `plugin-root-check: allow` is exempt. The foundry agents now use the exact token. `audit_static.py --scan-dir <one plugin>` passes that plugin to `readme-drift`, `mode-dispatch` and `tag-symmetry` directly instead of reporting a findingless FAIL or skipping, and a checker that exits non-zero without findings is reported as an error with its stderr line.
  - `/foundry:audit --efficiency` now flags a `model:` field on any inline skill (one without `context: fork`) in every plugin, not only foundry; on this tree that covers 9 skills outside foundry: `cc_oss` `resolve`, `analyse`, `review` and `release`, and `codemap-py` `query-code`, `integration`, `debrief-coding`, `rename-refs` and `test-impact`.
  - `/foundry:audit`: the `/distill executables` follow-up option is gone from the gate, `--adversarial` Phase A spawns `foundry:challenger` (`--no-codex`) and Phase D reads `.py` files only, `--upgrade` accepts a change only on a capability A/B run with `--local` and a 0.05 noise floor, and `audit_preflight.py` stops with `BLOCKED` on an unsafe session id or a state directory owned by someone else. `/foundry:manage` prints the final `/foundry:audit` and `/foundry:calibrate` commands for the user to run, since both are `disable-model-invocation`.
  - The `/foundry:audit` skills checks moved from one `checks-skills.md` into `checks-skills-{gaps,bash,contract,crossplugin,deadfiles,duplication,sweep}.md`, which `checks-skills.md` now indexes. A `skills` scope run no longer loads the sweep file (Checks 35, 42, 43, 44; the `plugins` and `full` scopes still do), and the Check 27 and 30b self-exclusion greps cover every `checks-skills*.md` file.
  - `/foundry:audit --efficiency` run alone now writes the `aggregate.md` and `summary.jsonl` the audit gate reads, and `check_codemap_guard.py` tracks the split `oss` dispatch files. Agent `tools:` grants match what each file uses: `challenger` drops `WebFetch`/`WebSearch` and `web-explorer` drops `Glob`.
  - `/foundry:audit` without `--local` no longer claims to audit the installed plugin cache, which it never read. When the project's `.claude/` holds no agents or skills, the run records `⚠ UNSCANNED` for them and the report carries an `Unscanned Plugins` section instead of a clean result.
- `/foundry:brainstorm`, `/foundry:investigate`, `/foundry:distill` and `/foundry:calibrate` start with one `parse-skill-flags.py --keep-state` call instead of `extract-keep-flag.py` followed by an `eval` of `parse-skill-flags.py`: one process fewer per skill start and no `eval` of script output, with the same owner-safe stale-contract clear and keep sentinel. `/foundry:manage` and `/foundry:profile` drop `eval` too and read their flags from per-session sentinels. `parse-skill-flags.py` gains `--keep-state <prefix>`, `--out-file` and `--inlined` (synced from oss).
- `resolve_shared_path.py` fixes:
  - `resolve_shared_path.py`'s last-resort source-tree tier now uses a cwd-relative `plugins/<dir>/<subdir>` only when the working directory is that plugin's own source repository (`plugins/<dir>/.claude-plugin/plugin.json` names the requested plugin). Otherwise the tier is skipped and the CLI exits 1 with a `!` message naming the refused tree, so a repository under analysis can no longer supply the shared docs that foundry loads via `load_shared_doc.py` or a sibling plugin loads via its own copy.
  - `resolve_shared_path.py` no longer executes a `plugins/<dir>/bin/get_plugin_install_path.py` found in the working directory: with `CLAUDE_PLUGIN_ROOT` unset and no cached copy it runs the helper shipped beside itself, so a repository checked out for review cannot plant code that runs during path resolution. The registry lookup reads `<home>/.claude/plugins/installed_plugins.json` explicitly and ignores a recorded `installPath` outside `~/.claude/plugins/cache/borda-ai-rig`, falling back to the cache scan.
- `heal_git_artifacts.py worktrees` no longer deletes unregistered directories (orphans) by default: they are reported with a hint and removed only with the new `--include-orphans`, after a fresh re-check right before deletion (still unregistered, `git worktree list` answering, untouched since the sweep, no uncommitted work in its own `.git`). Symlinked children are reported as skipped instead of silently dropped from the report, and `--managed-prefix` rejects `*` (exit 2), so one sweep can no longer claim every child of a directory.
- `bin/plugin_layout.py` prints each plugin's manifest-declared skills and agents directories, and `--local` audits glob those instead of a fixed `*/skills/*/SKILL.md`, so a plugin that renames its skills directory (for example `claude-skills/`) is no longer silently skipped.
- Skills that run inline in the main session (`humanizer`, `investigate`, `profile`, `session`, `setup`) no longer set `model:`, which only applies with `context: fork`. The efficiency audit flags an inline skill that sets one, and `humanizer` leaves the haiku ceiling row and the isolation-spawn examples in the rules.
- `check_bash_persistence.py` no longer misses cross-block variable references (Checks 41 and 43), also scans `modes/` files, and an explicit `--scan-dir` with no match no longer falls back to the current directory.
- `/foundry:calibrate` accepts `claude-skills` targets, passes `model=` for `--local` targets, records `severity_assigned[]`, adds a pace gate and ledger, and persists `TIMESTAMP` in apply mode; interactive skills (`create`, `brainstorm`, `manage create`) are excluded from the skill domain table. `/foundry:create` splits its first question. `/foundry:brainstorm` reviews its Step 5 output through `foundry:challenger`, caps D2 at 4, and keeps `/develop:*` and `/foundry:manage` out of its B3 invocations. `/foundry:distill` external mode reviews before writing, and `--project` defaults to the current project only.
- `quality-stack.md` fixes:
  - `quality-stack.md` reads its shared directory from the `qs-shared-dir-${CSID}` sentinel and stops with `BLOCKED` when it is missing; it also recognises `uv.lock`, `poetry` and pre-commit setups, treats MYPY as advisory, and spawns the Cycle 1 agents directly. `perf-optimizer` checkpoints with `git stash create`; `sw-engineer` routes pre-commit work and `doc-scribe` carries a NOT-for clause; `solution-architect` and `creator` fall back to a `needs_decision` envelope; `challenger` gets the `Skill` tool and a security scope.
  - `quality-stack.md`: when doctests run as a separate pass (their collection failed, so they could not join the main run), a failing doctest now halts the quality stack with `GENUINE FAILURE`, and any other non-zero pytest exit except 5 halts with `CONFIG ERROR`. Before, that exit code was recorded and never read, so failing doctests were reported as `not-merged` and the run continued. Exit 5 (no doctests in the module) still passes.
- ! BREAKING: `resolve_skill_subdir.py` resolves the project-local tier only with `--local`, so `/foundry:manage create` no longer sees `.claude/skills` overrides.
- `bin/` helper changes:
  - Bin hardening: sentinel and state writes are atomic and link-safe (`extract-keep-flag.py` also takes `--inlined` and skips a contract owned by another session), `jq_write.py` exits 3 on an unlisted flag, `write_skill_contract.py` rejects a multi-line value, `find-polluter.py` exits 1 on a timeout or an option-shaped test id, `check_bridge.py` accepts only allow-listed marketplaces, `heal_git_artifacts.py` rejects a `--pattern` that is not a bare file-name glob and keeps a worktree with an unreadable status out of the removable tier, and `resolve_shared_path.py` rejects `SUBDIR` traversal and reads its own name from `plugin.json`. `purge_plugin_cache.py` deletes nothing when the registry is unusable, `resolve_agent_file.py` rejects path components, `compact_gate.py` rejects a wildcard session id, `symlink_with_guard.py` rejects a degenerate marker or a source link leaving the plugin root, `check_codemap_guard.py` reads its `MANIFEST` with `ast.literal_eval` instead of importing the file, and `verify_blueprint_audit.py` survives a deeply nested record.
  - `merge_settings_permissions.py` merges the shipped permissions in the order they were written (no re-sort) and writes through a symlinked `settings.json`. The blueprint allow manifest drops 18 mutating command idioms, so those blocks prompt again instead of auto-allowing.
  - `load_shared_doc.py --optional` prints a one-line warning and exits 0 when the plugin, subdir or file is missing, instead of `! BREAKING` and exit 1; the audit codex pre-pass and the Step 6 cross-validation load use it in place of an inline `[ -f ] || warn` block.
  - New `compaction_boundary.py` runs the compaction contract resolve and gate as one call, finds the contract relative to its own plugin so an installed plugin works from any directory, and times out its child processes; it is propagated to `develop` and `oss`.
  - New `codemap_changed_modules.py` lists the codemap modules touched by the current diff from `git diff -z`, so a path git quotes or one with a comma now resolves; `challenger`, `doc-scribe`, `perf-optimizer`, `qa-specialist`, `solution-architect` and `sw-engineer` call it instead of an inline pipeline.
  - `extract_code_blocks.py` now finds fences inside blockquotes: it strips the opener's quote depth from content and close lines and skips a block whose quote ends before the close, so blockquoted fences that were missed before are now found.
  - `jq_write.py` accepts `--slurpfile <name> <file>` (source confined to the working directory, `TMPDIR` or `~/.claude`) and writes `settings*.json` directly under `~/.claude`, so `/foundry:setup` no longer needs an unchecked `jq … > tmp && mv` write-back. `list_audit_files.py --paths-only -0` prints NUL-separated paths for `xargs -0`.
- `/foundry:manage` Step 4 (`create`, `rename`, `content-edit`, `delete`, `perm`) and `/foundry:calibrate` Step 6 (apply) moved into `modes/` files loaded on demand, so a run reads only the mode it uses. Duplicated rules in `manage`, `calibrate`, `distill`, `profile`, `investigate` and `brainstorm` are stated once.
- Blueprint manifest and hook danger checks:
  - `build_blueprint_manifest.py` admits an entry to `blueprint-manifest.json` only when every command it runs passes a fail-closed allowlist. An unknown command word (`ln`, `perl`, `strace`, an unlisted CLI) keeps the block out, so it prompts, while the reviewed shapes shipped skills rely on stay auto-allowed: read-only utilities, plugin `python` scripts, `python -c` with fixed code, `eval "$RUNNER …"` whose runner the same block reads from the skill's own sentinel or sets to a literal, sourcing or unlinking a session state file, `cp`, `tee`, `mv "$F" "$F.done"` consume-marker renames, `mv` (plain or `-f`) between two session state paths that name no variable except `TMPDIR`, `CSID` or one the block sets from its own state (so `.temp/$DEST` with an outside value still prompts), and wrappers whose wrapped command passes. On the same tree cc_foundry keeps 1292 of the 1336 entries the previous gate admitted. The blocks left out are the `perf-optimizer` `git restore` checkpoint revert, the `/foundry:setup` loop that `unlink`s and re-links files in `~/.claude/rules`, and documentation examples (`uv tool install`, `strace`, `uv pip`, placeholder `<script>.sh` blocks).
  - The blueprint hook's danger re-check (`blueprint-allow.js`) and the generator's `is_dangerous` now see a command hidden behind a `case` arm label or inside a function definition, so `case x in a) rm -rf /;; esac` and `f() { rm -rf x; }` are refused even on a manifest hit. Before, the label or the `f()` word was read as the command and the `rm` passed. New shared cross-language vectors pin both languages to the same verdicts.

## 0.68.3

- `batch-nudge.js` changes:
  - Runs on `PostToolBatch` instead of guessing parallelism from a 1.5 s gap between `PreToolUse` calls. The batch size is read directly, so a slow tool or a fast model turn no longer counts as a missed batch. The reminder is injected as `additionalContext` instead of `PostToolUse` exit 2 stderr, node starts once per batch instead of twice per tool call, and the reminder cites `foundry-claude-config.md §Turn Batching`, which exists, instead of a missing CLAUDE.md section. Verified on Claude Code 2.1.304; the docs give no minimum version, and a build without the event leaves the nudge inactive.
  - Keeps one streak per agent (`agent_id`). Subagents share the session id, so their single calls used to add up and nudge the wrong agent. A user turn resets only the main agent's streak. A subagent's file, `agent-<agent_id>.json` (so an id of `main` never touches the main agent's streak), is deleted on `SubagentStart` (spawn, resume, a teammate handling a new message) and on `SubagentStop`, so no streak carries into the agent's next turn and finished agents leave no file. A failed state write removes its temp file.
  - Counts a Bash call only when it is provably read-only, so `git add` → `commit` → `push` no longer draws a "batch these" reminder. Every character must be a letter, digit, space, tab or one of `_./=:@%,+-`. Quotes, escapes, braces, parentheses, `$` and globs let the shell rewrite words or run code after the check (`find . "-delete"`, `find . {-delete,-print}`, `git log -1 ${IFS}--output=x`, zsh `cat =(touch x)`), so such commands are not counted. Within that, `git` counts only for `log`/`status`/`diff`/`show`/`rev-parse`/`ls-files`/`blame` without `--output`, and `find` only without `-delete`/`-exec`/write actions. Strict on purpose: `2>/dev/null`, `git -C <path>`, pipes and `find -name '*.py'` are not counted.

## 0.68.2

- `write-guard.js` stops asking on every edit to a new file. A tracked file never asks now, `.claude/settings*.json` and `.pre-commit-config.yaml` included, and an untracked or gitignored file asks only for `CLAUDE.md`, `AGENTS.md`, `.claude/settings.json`, `.claude/settings.local.json`, `.pre-commit-config.yaml` and `pyproject.toml`. `.github/**` (scripts such as `.github/scripts/action_runner.py` as well as workflows), `CHANGELOG.md` and dependency lockfiles left the protected set: a new file there is untracked by nature, so each edit of work the user had just requested prompted again and protected nothing. A protected file that does not exist yet asks once on creation and is recorded per session; later writes to it in that session pass, while a file that already existed untracked keeps asking.

## 0.68.1

- `task-log.js` hardening:
  - Masks credentials before writing to `~/.claude/logs`: `NAME=value` env assignments (leading, after `export`/`env`/`&&`), credential-named assignments, `--token`/`--password` flags, JSON credential fields, URL credentials, `Bearer`/`Basic` values and well-known token prefixes (`ghp_`, `github_pat_`, `glpat-`, `npm_`, `sk-`, `xox*-`, `AKIA`, `eyJ` and others), in Bash commands, agent prompts, last assistant messages, Skill arguments and the generic tool summary. Control, zero-width and directional characters are stripped. Paths and `desc=`, `skill=`, `type=` values stay intact because `sessionEditedFiles` and `timing_analyzer.py` parse them.
  - Creates the log directory `0700` and log files `0600`, and tightens a pre-existing one (owned by the user, not a symlink) the same way.
- File-handoff protocol: a tool or permission denial that blocked part of a task returns `done_with_concerns` with the denied tool named in `summary`, never `done`; the denied call or a bypass of it is not re-run (restructuring to an already-allowed form is fine), and `error` is used when nothing completed.

## 0.68.0

- The compaction boundary gate no longer holds a skill run. When compacting would pay off, `compact_gate.py` now prints `advise`: the skill starts its next phase right away and shows the `/compact` hint at the next point where its turn ends anyway (after a spawn, or in the next question). The old hold-and-wait behaviour is opt-in through `FOUNDRY_COMPACT_GATE=stop`, which prints `stop`. A timed wait is not offered because a Claude Code turn cannot resume on a timer.
- The `/compact` hint is one fixed short line, `/compact keep: skill contract .temp/state/skill-contract.md`, in its own code block. The old line copied the contract's `next:` text and ran to about 1,400 characters; a terminal copy wrapped it, and Claude Code turned the paste into a pasted-text block that never ran as a command. The PreCompact and SessionStart hooks already carry the full contract, so the gate no longer echoes it after the decision line.

## 0.67.5

- Rules now require that a baseline claim ("pre-existing on HEAD") names its tree and runs with explicit paths; a new check is classified as behaviour (pytest) or bookkeeping (pre-commit hook); mutation checks run on a copy outside the repository; an option that widens a grant is read before it is marked recommended; commit messages name behaviour in plain words, never a skill's internal step label; reviewer briefs that run adversarial shell cases require case files written with a file-editing tool and fake `gh`/`git` binaries.
- `write-guard.js` no longer asks before writing a protected file that git already tracks (`CLAUDE.md`, `AGENTS.md`, `CHANGELOG.md`, `.github/**`, `pyproject.toml` and the rest): every such write is diffable and revertible, and the hook's ask could not be remembered, so each edit prompted again. Untracked, new and gitignored protected files, such as `.claude/settings.local.json`, still ask, and `.claude/settings*.json` and `.pre-commit-config.yaml` always ask because they take effect before any diff review.
- The global self-improvement loop folds a correction into the project-owned rule, skill or agent file that governs it instead of a lessons file; `.notes/lessons.md` stays a legacy input of `/foundry:distill`.

## 0.67.4

- Select fixed context-composition fixture sessions explicitly so rendering tests remain valid after the checkout ages beyond the default 24-hour usage window.
- Recognize literal dictionary-key version assignments in continuity checks, preserving existing schema baselines while rejecting skipped versions.
- Keep review coverage and confidence gaps as factual limitations; require a specific user decision for additional review and omit declined requests from findings and final actions.
- Make the `git-approve`, `git-push` and `gh-write` questions readable: the first line states the ask (commit, push or write target), one blank line follows, then short fact lines; what each answer does moves into the one-line option descriptions instead of repeating in the question body. The `Approve always` description names what the grant never covers (push, force, history rewrite, discarding work, deleting unique history, auth changes). The `git-push` and `gh-write` `Approve` descriptions keep the token terms (15-minute validity; `gh-write` also re-hashes the files the command reads). Branch, command span and grant-file requirements for the approval hook are unchanged.
- Cross-validation protocol: state that aggregate `readiness: complete` requires every assessment `readiness: complete` and an empty `open_concerns`; one blocked or incomplete assessment makes the aggregate blocked or incomplete, and a missing required role or a `null` candidate makes it `incomplete`, overriding `blocked`, also under a null aggregate outcome. Resolver intake already enforced this; the protocol now says it.

## 0.67.3

- State the adversarial-loop progress table in the always-loaded quality-gates rule: after each validated round, print exactly the `Iteration | Critical | High | Medium | Low | Nits | Weighted score` table with all rows kept and each cell as `old + new`. The format lived only in the lazily read full rule, and a live loop report replaced it with a reduced table.

## 0.67.2

- Add a no-restating rule to the question-text guidance: a question never repeats rows, items or findings that the last printed text already shows or that its own options carry.
- Clarify the version-one review publication in the cross-validation protocol: string-array evidence and limits, open concerns only for UNVERIFIED or pending candidates, no complete readiness beside an open candidate.

## 0.67.1

- Show reviewer roles without execution provenance and render ratings in square brackets, keeping provenance in evidence and limits. Update the shared protocol and Foundry README to match.
- Register Develop’s historical index-directory configuration note as documentation so the Codemap guard check accepts the changelog while retaining executable guard checks.

## 0.67.0

- Compaction boundaries:
  - Add a boundary gate that checks calls-ahead and current context against estimated rebuild cost, verifies the owned skill-contract digest, attempts to log each decision, and prints the contract only when compaction is warranted.
  - Extend skill-contract metadata with validated gate parameters and a session-scoped ownership stamp; save verified contracts at PreCompact and restore them after compaction.
  - Adopt explicit compaction boundaries in phased workflows, with a safe continuation fallback when Foundry is unavailable and phase-specific preservation of reports and state.
- Add Claude and Codex context-composition reports, including usage deduplication and compaction detection; harden transcript parsing and token bounds in the cost analyzer.
- Build edited-file context from session timings, including MultiEdit and NotebookEdit, instead of relying on a truncated transcript tail.
- Require follow-up questions to name the report path and key outcome fields within the text budget; move concise plans and decision context into question text while retaining full report headers for final replies.
- Clarify compaction authority, question formatting, and approval scope in Foundry rules and CLAUDE.src.md.

## 0.66.1

- Review-finding validation and ratings:
  - Require parent validation of review candidates at every severity before publishing actionable findings, retaining the source revision, contract, trigger, checks, counterevidence, environment, limits, and disposition.
  - Separate source judgment from verification readiness; distinguish confirmed, refuted, already-fixed, optional, unfinished, and unavailable concerns, and preserve unresolved obligations with an owner and closure condition.
  - Version the review ratings and finding records while preserving historical meanings and archive readers; reject incompatible current consumers and partial contract downgrades.
  - Carry validation identity and retained evidence through report merging, dispatch, remediation, and late-wave checks; reuse proof only while it still applies, and keep a rejected repair separate from refuting the underlying defect.
- Align Foundry shared protocols and README guidance with the cross-plugin review contract.

## 0.66.0

- Guard `gh` writes with `gh-write-guard.js`: exact writes require a user-approved single-use grant, and force updates remain denied even with a grant.
- Add approval provenance through `approval-guard.js` and grant records: standing approval applies only to plain local commits; pushes and GitHub writes consume one-use grants, with self-grant attempts rejected.
- Generalize the shell Git lexer for Bash and Zsh invocation differences, and use it when checking commit-guard push commands.
- Add an optional GitHub-read lane to allow dispatch and allow audit verification to accept two- or three-lane verdicts.

## 0.65.0

- Show report headers, plans, findings, trees, and queues once as option previews, moving oversized output to a named file and unknown-flag or blocker prompts into the question text.
- Make `foundry:sw-engineer` spawns choose worktree isolation at the call site; update distill execution clusters to transplant each worktree patch and keep management scaffolds in the caller's tree.

## 0.64.9

- Add `rule-inject.js` to load spawn and commit rules lazily after the first matching tool call, including failed calls and compacted sessions.
- Deny `git push --force-if-includes` and `git push --mirror` as explicit backstops, and update Foundry's commit permission guidance.
- Resolve the current Haiku model at runtime with a 24-hour cache and fallback; disable thinking, raise its token allowance, and report resolver failures instead of treating them as an empty result.
- Put compact and repeated-failure guidance in the actual follow-up question, and update the model-window and cache-write guidance.

## 0.64.8

- Ground completion claims in cited source evidence and a representative real case; retain the real-case check through investigation, implementation, and verification.

## 0.64.7

- Wait briefly for transcript flush before rejecting a just-printed report header; explain visible-text failures and permit one identical follow-up retry without printing the table again.

## 0.64.6

- Make audit and profile delivery hooks check the current report at both the follow-up question and turn end; keep diagnostic and recovery questions available when delivery evidence is missing.
- Standardize confidence gaps as per-gap deductions that sum to the reported shortfall, including in calibration prompts and report templates.

## 0.64.5

- Add POSIX and native-Windows `python` launchers that select an eligible Python 3.10+ runtime, preserve workload arguments and exit status, and leave a real `python` earlier on PATH in control.

## 0.64.4

- Add a SessionStart rule check that detects missing setup-created `foundry-<name>.md` links, names the rule files to load, and injects the commit rule so an incomplete setup does not silently omit commit policy.
- Route registered hooks through Node.js from PATH or supported fixed locations, then exit cleanly when no Node runtime is available.
- Require co-author trailers to replace host-default attribution, with Codex attribution when Codex shaped the work and Claude attribution when Claude shaped the diff.

## 0.64.3

- Continue independent review-and-fix cycles while the same-scope nonnegative integer score strictly decreases; stop on a plateau, increase, lost authority, or exhausted caller budget, with no arbitrary three-review cap.
- Clarify evidence and contract handling in Foundry quality gates and the audit workflow, and make the strict-decrease rule visible in the quality-gate example.

## 0.64.2

- Make audit and calibration histories append-only through `append_ledger.py`: stage audit findings in `.rec` files and append calibration's per-target result files with `--from`, preserving prior history and avoiding duplicate legacy migration.
- Run isolation-motivated agent spawns regardless of task size, while retaining the ordinary budget rules for other spawns.

## 0.64.1

- Correct the GitHub repository API permission pattern and migrate only the exact retired setup entry, so unrelated permission entries remain untouched.

## 0.64.0

- Replace agent-wait polling with per-agent deadlines armed at spawn and checked on each wake; mark a missed deadline or notification without output timed out immediately.

## 0.63.2

- Register propagation of the shared native-question MCP implementation from Codex Rig to Codemap and Bridge.

## 0.63.1

- Record approved setup conflicts using the `rules/foundry-<name>.md` filename that the next phase checks, so approvals are recognized during linking.
- Split long Foundry prose into Markdown lists and shorter paragraphs.

## 0.63.0

- Warn at SessionStart when the loaded Foundry plugin root is marked orphaned or differs from the installed path, and tell the user to restart without blocking the session.
- At SessionEnd, sweep only registered idle `agent-*` and `oss-*` worktrees; retain dirty trees, ignored run output, other prefixes, and orphan directories.
- Shorten report template fields while keeping authoring guidance outside the completed report.

## 0.62.1

- Add audit and distill architecture notes describing phase overlap and ownership, and align the skills with those documented boundaries.

## 0.62.0

- Add audit efficiency checks for removable setup, loader, contract-write, and bookkeeping work while preserving model-decision boundaries.
- Load shared task-hygiene guidance in workflows and gate parallel spawn width using model-specific ceilings.

## 0.61.0

- Add a Foundry notebook-authoring rule covering notebook narrative, cell boundaries, plotting, and shell usage; propagate the canonical shared style to the plugin.

## 0.60.0

- Persist shared quality-stack variables across Bash blocks so batch mode and shell-variable checks use the intended values.
- Probe xdist for wide runs while keeping diagnostic retries serial; check collection before folding doctests into pytest, classify doctest assertion failures as genuine, quote failed node IDs through eval, and explicitly report the degraded unmerged doctest path.

## 0.59.2

- Split oversized Foundry bin helpers into smaller functions with maintainer-facing `main()` docstrings, improving navigation without changing their command contracts.

## 0.59.1

- Cap batched agent spawns at the configured stall bound so a single batch cannot exceed the workflow's wait budget.

## 0.59.0

- Strengthen producer-to-consumer evidence checks and validate host-manifest agreement and changed shipped version or schema continuity against committed HEAD; reject skipped or downgraded values, removed tracked manifests, and ambiguous unsupported selections.

## 0.58.2

- Set model-specific spawn ceilings and use them to batch Foundry audit and adversarial waves.
- Harden Foundry path utilities against destination overwrite, command injection, and traversal; bound file sizes and make hook-registry matching literal rather than regex-based.

## 0.58.1

- Bound independent review to three rounds including baseline, show the cumulative table once after each validated round, and require a parent action record for every unresolved finding.

## 0.58.0

- Add reviewer attribution and current-tool activity to the status line and task log, and clarify scope and handoff rules for adversarial review cycles.

## 0.57.5

- Show the full cumulative old/new findings table after each validated review round, preserving previous rows and excluding verified-fixed and rejected findings.

## 0.57.4

- Tighten Foundry's Codemap consumer contract: reuse only matching fresh answers, check query completeness, cap supplementary queries, and keep direct source reads available when Codemap is absent or incomplete.

## 0.57.3

- Add the short and detailed native-question guides to Foundry's propagation manifest so independently installed Codex-facing plugins can ship synchronized copies.

## 0.57.2

- Gate audit and profile follow-ups on saved report evidence and current-turn delivery of the required summary or matching header table; keep diagnostic and recovery questions available.

## 0.57.1

- Add an idle-compaction contract explaining how long-open questions can expire prompt-cache benefits and what context to preserve before compaction.

## 0.57.0

- Resolve the active Codemap provider's shared gates and context at runtime instead of shipping stale copies; degrade to Foundry's fallback when the optional provider is absent.
- Set a 15-second timeout on SessionEnd task-log and audit-close hooks.

## 0.56.2

- Shorten Foundry agent, skill, rule, and reference prose.

## 0.56.1

- Update SessionEnd retention for PR-scoped numbered OSS review runs: expire individual runs after thirty days and remove empty PR parents while retaining legacy flat-run handling.

## 0.56.0

- Preload the task tools before use and clarify that task-list state is session-scoped, so an empty list does not prove no work is running.

## 0.55.5

- Extend Foundry audit and adversarial guidance to check producer-consumer handoffs and ordinary user actions, keeping evidence and authority gates active across the whole route.

## 0.55.4

- Add a canonical shared-procedure copy and propagation check so Foundry installs the same procedure content that its sibling consumers receive.

## 0.55.3

- Require each agent task to begin with a distinct delta-first name, description, and task-leading line; check duplicate slots and follow the live tool fields rather than stale examples.

## 0.55.2

- Make independent Fetch, Read, and Match verification explicit for every URL, including when another URL on the same domain was verified.

## 0.55.1

- Replace Foundry skill flag parsing based on Bash-only regex capture and ad hoc text matching with shared argument parsers that work under Zsh as well as Bash.

## 0.55.0

- Add severity-weighted independent review and remediation loops with an original default cap of three iterations. Use score ratios to continue or stop; stop on structural findings or repeated failure signatures, and block completion or commits while security or critical findings remain open.
- Replace synchronous or polling assumptions with background-spawn, end-turn, and completion-notification handling; preserve missing-output timeout reporting, update audit checks for the background contract.

## 0.54.2

- Extract repeated Foundry skill shell blocks into Python helpers while leaving judgment steps, agent prompts, and output templates in the skills.
- Fix install-state detection for Claude's nested installed-plugin registry shape, and let investigation contracts record tried and probed candidates for safe post-compaction resume.

## 0.54.1

- Align Foundry Codemap guidance with the provider-owned consumer contract, preserving the active plugin root and the missing-dependency fallback.

## 0.54.0

- Unify auto-allow decisions under ranked provenance and shape dispatch; append decision and completion audit records, and add canonical record hashing with verify/prune commands. Logs are not tamper-evident. Verification exits 1 for record-hash mismatch, while framing and schema findings remain warnings; unusable inputs exit 2.
- Use ASCII status labels for success, no-op propagation, and orphan warnings so Foundry CLI output works on legacy Windows consoles.

## 0.53.0

- Expand the Foundry Python rules for cross-platform executables and semantic test selection, while trimming duplicated repository-level guidance.

## 0.52.1

- Expand maintainer-facing contracts and executable examples for Foundry Python helpers, including bridge checks, resolver-site classification, cost analysis, and timing analysis.

## 0.52.0

- Add explicit denials for dangerous Git operations and Claude's permission-bypass flag to Foundry's plugin permission policy.
- Add an untrusted-content rule: fetched pages, thread bodies, and pull-request text remain data, even when they contain instruction-like text.

## 0.51.3

- Add severity/fix requirements and precision discipline across foundry agents (challenger, creator, curator, doc-scribe, solution-architect, sw-engineer, web-explorer) so every finding states severity, cites a named criterion, and speculative items are labelled rather than dropped
- Reconcile self-recheck-ban premise (CLAUDE.src.md, quality-gates.md, rules/debugging.md, rules/\_full/debugging.md) with named-trigger re-scans already required elsewhere (shepherd.md, challenger.md)
- Consolidate model tiering to the 5-family: foundry:linting-expert haiku to sonnet, synced across curator.md's tiering table and README

## 0.51.2

- debugging.md (+\_full): forbid dispatching foundry:challenger as subagent_type fork; challenger gets diff+symptom+spec only, no implementer reasoning trail
- Stop after the same failure signature twice rather than exhausting the iteration cap; keep approved plans read-only during implementation unless the user explicitly authorizes revision.

## 0.51.1

- Define spawn discipline in Foundry configuration: use work-displacement spawns only when expected work exceeds their overhead, while preserving isolation-motivated review and role spawns.

## 0.51.0

- Propagate Foundry-owned quality-stack and cross-validation guidance into consumer plugins as namespaced files, with shared-file checks preventing drift.

## 0.50.1

- Add a pre-commit guard against references to tracked, repository-private ignored documents, including path traversal and separator variants.
- Tighten Foundry's specialist references while preserving routing rules, commands, thresholds, and execution contracts.

## 0.50.0

- Replace Foundry's legacy Codex rescue integration with explicit bridge implement, advise, and review calls, including unavailable and disabled behavior.
- Resolve the active plugin registry's nested structure, distribute Foundry's availability detector to each independent consumer, and add an audit utility that compares local Bash transcripts with installed blueprint manifests.

## 0.49.2

- Document Foundry's consumer-owned `skills/_shared/codemap-context.md` as the host for the v2 integration body, retaining v1 sentinels and read-only integration audit. It ships without a managed block until integration applies it.

## 0.49.1

- Close sentinel-read auto-allow bypasses by rejecting unsafe shell functions, traversal, write redirection, and loader or lookup assignments; retain only validated read forms.

## 0.49.0

- Guard writes to protected repository files and provide a recovery tool for Git metadata artifacts damaged by hooks.

## 0.48.0

- Add `heal_git_artifacts.py` to safely recover stale skill locks and orphaned Git worktrees, and propagate its canonical Foundry implementation through the shared-file manifest.

## 0.47.0

- Add a blueprint manifest builder and auto-allow hook so exact, predeclared skill commands can run without repeated approval prompts.

## 0.46.2

- Restrict Foundry test skips to collection-time capability probes, and consolidate polluter-finder coverage under one canonical test module.

## 0.46.1

- Anchor Foundry Codemap context and query paths at the repository root, and provide canonical consumer guidance plus audit checks for declared provider routes and CLI flags.

## 0.46.0

- `foundry:session` becomes one inline skill with six modes — `dump`, `recall`, `list`, `park`, `sweep`, `drop`; `park`/`sweep`/`drop` are new, replacing the behavioural parking rule that only ever loaded on invocation and so never fired
- `hooks/carryover-restore.js` renamed `session-restore.js`; store path, injection banner and the oversized-doc pointer now read `/foundry:session recall <slug>`; `hooks.json` SessionStart command updated
- `rules/compaction.md` manual-sibling note, `rules/foundry-config.md` log table, and distill's slug-divergence guard no longer name removed skills or logs; `calibrate/modes/skills.md` had the same skill listed twice, bare and plugin-prefixed — the bare row is gone
- README rows, mode listings, hook description, skill-directory count and test table synced in both `plugins/cc_foundry/README.md` and `.claude/README.md`; version 0.45.0 to 0.46.0

## 0.45.0

- Add `/foundry:carryover` and restoration hooks to preserve selected work context across session handoffs.

## 0.44.0

- Extend `/foundry:profile` with cost analysis and classify hook and resolver activity alongside session timing.

## 0.43.0

- Add a batch-nudge hook and route mechanical, single-file audit fixes to a lower-cost implementation path under explicit gates.

## 0.42.2

- Compress duplicated bin-authoring gate wording across Foundry manage spawn prompts.
- Replace the estimated compaction break-even with measured session observations.
- Convert two Foundry audit/calibrate loader sites to the appropriate resolver calls; require Python variable documentation in `#:` comments where a docstring cannot bind.

## 0.42.1

- Add an agent-budget note to Foundry spawn sites: account for fixed spawn overhead, avoid work-displacement spawns below break-even, and require partial results when an agent exhausts its call budget.

## 0.42.0

- Extract Foundry's shared-document and mode loaders into Python bin helpers, replacing repeated resolve-then-cat blocks in skill bodies.
- Bound supplementary Codemap queries to three and stop enumeration after a complete result while preserving required source reads; budget spawns and require honest partial-output envelopes.

## 0.41.0

- Move subagent-type telemetry evidence and a worked failure example into `rules/_full/CLAUDE-full.md`, leaving the mandatory rule in the always-loaded stub.
- Require evidence before factual claims and explicit disclosure when verification is unavailable; move worked rule detail to on-demand `_full` files while retaining mandatory stubs.

## 0.40.1

- Move agent supplemental references into `references/`; re-key agent records so SubagentStop removes them, use separate worktree and non-worktree age limits, and strengthen audit Bash-correctness and efficiency checks.

## 0.40.0

- Install Foundry rules under namespaced `foundry-<name>.md` links and migrate legacy links during setup.
- Adopt a destination only when its target resolves within this Foundry install or its matching marketplace lineage; preserve links into other plugins, checkouts, or dotfiles as conflicts.

## 0.39.1

- Use named string enums for closed option sets and split compound pre-commit checks into individually selectable subchecks.

## 0.39.0

- Give each plugin its own shared-file resolver and remove Foundry-path reach-ins from consumer workflows, so installed siblings can operate independently.
- Add an orphaned-plugin-cache cleanup helper that reports by default and supports guarded explicit apply. Setup passes the displayed candidate count and aborts cleanup if that count changes.

## 0.38.4

- Preserve Foundry shell variables and sentinel newlines across separate Bash tool calls, preventing fresh-shell workflows from losing state.

## 0.38.3

- foundry:audit — enforce-audit-header.js; also adds the report.md Write step Step 11 was missing entirely (Path: field pointed at a file nothing ever created); gates on summary.jsonl instead of report.md since report.md is written after the gate fires
- foundry:profile — enforce-profile-header.js; parses REPORT_DIR out of the Step 1 KEY=VALUE state file

## 0.38.2

- Add audit Check 41d to detect legacy numeric phase headers and require the current letter-suffixed phase convention.

## 0.38.1

- Use a fresh, narrowly scoped agent for new independent follow-up tasks; resume only when accumulated reasoning is needed to continue the same task.

## 0.38.0

- Add audit Check 45 for dangling and asymmetric policy-sibling references.
- Add policy-reference graph tracing to curator evaluation criteria and the fix workflow.

## 0.37.4

- Give Foundry's review agents WebFetch and WebSearch so they can verify factual reviewer claims against authoritative sources.
- Require each YAML report-header table cell to stay on one physical line so wrapped values do not break the table.

## 0.37.3

- Require review workflows to print the report header before presenting a follow-up question; standardize outcome symbols and report formatting.

## 0.37.2

- Move Foundry's Codemap consumers to the provider's command surface and register Foundry as a host of the shared structural-context contract.

## 0.37.1

- Update Codemap references to the `codemap-py` name and stop propagating the Bash sentinel-read hook into its Python-only hook tree.

## 0.37.0

- Add a Bash pre-tool hook that auto-allows only validated read-only sentinel and timestamp command substitutions; unsafe shell forms continue through normal permission checks.
- Document the safe sentinel-read form and scope it to the active session and temporary directory.

## 0.36.1

- Render report `---` YAML headers as two-column Markdown tables in terminal (never raw YAML — wraps badly); add table template to foundry quality-gates; reword communication.md exemption
- Add foundry task-lifecycle "Fleet-view description: unique-first" note

## 0.36.0

- Scope temporary sentinels to the current Claude session to prevent collisions across sessions and projects; move skill contracts and logs to their intended writable locations.

## 0.35.6

- Move Foundry under `plugins/cc_foundry` and update repository references while preserving the `foundry:` command namespace.

## 0.35.5

- Extract plugin-table trimming into a tested `trim_plugin_tables.py` utility and document it in the Foundry README.

## 0.35.4

- Replace emoji confidence bars with distinct plain `fit` and `conf` scores, add runtime-state write/delete permissions, and put unique task labels before spawn boilerplate.
- Update the Foundry README rule table to match the confidence display.

## 0.35.3

- fixes headless block: sync.sh runs `claude --print /foundry:setup --approve`, where a Write-tool permission prompt on ~/.claude/settings.json cannot be approved and hangs; in-bash writeback needs no tool prompt

## 0.35.2

- Require code-touching agents to check declared dependency APIs before adding utilities and verify public symbols from the installed library rather than relying on memory.

## 0.35.1

- Add post-write artifact-compression feedback, task-log error breadcrumbs, option-local confidence bars, and soft output caps.
- Replace implicit skill loads with explicit Bash loads.

## 0.35.0

- Add a five-step confidence display before multiple-choice questions, with a marked leading option; omit the display when choices are matters of taste.

## 0.34.6

- Shorten Foundry agent, skill, rule, and shared Markdown prose.

## 0.34.5

- Require each commit-message claim to match the final diff before commit, so reverted or never-landed work is not described as part of the change.

## 0.34.4

- Limit Markdown normalization to Edit operations and write atomically; Read no longer rewrites files or redirects the user to normalized copies.

## 0.34.3

- Restrict the hook to push approval: force-push remains blocked, regular push needs a user-armed one-use token, and commits use the prompt authorization rule.

## 0.34.2

- CLAUDE.src.md: add Proportionality and Legible deviation to Core Principles; add diff-against-ask bullet to Verification Before Done

## 0.34.1

- Add a five-second timeout to the Foundry agent-router embedding request so a stalled connection cannot hang PreToolUse or SessionStart.

## 0.34.0

- Add `--help` handling to Foundry bin scripts and audit Check 42 for drift between documented skill flags and argparse definitions.

## 0.33.0

- Add /foundry:humanizer skill — strips AI-writing tells (clichés, triads, weasel-word attribution, formatting tics) from human-facing prose, grounded in Wikipedia's AI-writing-signs checklist
- Sync foundry README and root README skill table plus hook test-coverage counts
- Refresh worktree-agent activity on tool events and measure staleness from last activity so long-running active agents stay visible.

## 0.32.4

- Add a decision gate for when a design needs an ADR, require design branches to be resolved one at a time, and document a write-delegation checklist.

## 0.32.3

- Make the statusline tolerate a missing agents directory and merge Codex subagents into the agent count.

## 0.32.2

- foundry: calibrate now confirms via AskUserQuestion before large fan-outs — mode-category scopes (all/agents/skills/plugins) always confirm since exact spawn count isn't knowable until Step 2; narrow scopes confirm past a 50-spawn threshold; --apply alone no longer bypasses this gate, only --skip-gate does
- foundry: extract audit SKILL.md Steps 4/5/5b/7 into modes/steps-4-5-7.md (52KB to 37.8KB force-loaded on every invocation)
- foundry: extract sw-engineer.md packaging/API-stability guidance into packaging-patterns.md, mirroring the existing hook-authoring.md pattern

## 0.32.1

- Add context-cost discipline, cap low-confidence audit reruns through a consolidated batch, and cache manage schemas for 24 hours.

## 0.32.0

- Add explicit compaction checkpoints and preserve contracts to Foundry's phased workflows, with per-skill checkpoint data, optional keep-items, and cleanup on completion.

## 0.31.6

- Layer 2 (judgment by domain): audit Step 3 now groups all of a plugin's files into one holistic foundry:curator for plugin scope, so cross-file breaks (tool-grant mismatch, contract splits, dead dispatch) that per-file batching misses get caught.
- manage: /foundry:calibrate mandatory only on routing-surface (description/trigger) changes, not every content edit

## 0.31.5

- Remove Foundry's redundant preflight-helper load, prune repeated deterministic curator checks and unused color metadata, and correct README and hook paths.
- Add `state.py` set, load, and clear namespaces to persist small shell values across independent Bash calls.

## 0.31.4

- At SessionEnd, prune completed run directories and temporary artifacts older than 30 days while preserving incomplete runs with no result file.

## 0.31.3

- develop/review: REVIEW_ARGS empty -> always working-tree-diff; \_FOUNDRY_SHARED empty -> cross-validation always SKIPPED; develop/feature: TARGET_MODULE empty -> codemap rdeps skipped
- foundry/profile: SINCE/SESSION_ID/TOP_N + REPORT_DIR (timestamped, not re-derivable) now persisted/reloaded; foundry/session: MEMORY_DIR re-derived; foundry/setup: PLUGIN_ROOT reloaded in 2 blocks

## 0.31.2

- Wire blocking pre-commit checkers for README drift, mode dispatch, shared-file synchronization, and shell-variable persistence; fix false positives and restore the lessons-to-memory dispatch.

## 0.31.1

- Replace RTK command-prefix allowlisting with positive read-only checks for guarded commands; compound shell commands and unproven commands now pass to the normal permission matcher.
- Add GitHub API mutation deny entries as defense in depth.

## 0.31.0

- Remove distill's review mode and point roster-boundary analysis to the Foundry audit workflow.
- Add audit Check 34 for roster-boundary overlap and gaps, and prohibit subagents from mutating task state.

## 0.30.0

- Use the most common case as the default shape for test-data factories, prefer plain functions for pure factory data, and flag newly duplicated code blocks across files.
- Rename distill lessons mode to memory; process all projects by default, support an interactive project picker, and parallelize multi-project analysis and curator writes.

## 0.29.1

- foundry: solution-architect opusplan→opus (removes plan-mode overhead); audit batching capped at 10 batches

## 0.29.0

- `foundry:distill` prune mode: multi-project `--project` flag with interactive picker across all `~/.claude/projects/` slugs

## 0.28.0

- Centralize validated installed-root resolution, retain background agent tracking after dispatch, and introduce health-sentinel boilerplate plus an audit fix hierarchy.
- Extract brainstorm breakdown into a mode file and include required descriptions when the agent router rewrites rerouted tool input.

## 0.27.8

- Remove unused `when_to_use` frontmatter from Foundry skills and move trigger and skip behavior into their active descriptions.
- Add explicit blocked-stop directives to Foundry skills that disable model invocation.

## 0.27.7

- Replace manual path-containment checks in the Foundry helper with `Path.is_relative_to()` for explicit root membership.

## 0.27.6

- foundry curator + audit: curator.md step 7 in §Code Block Authoring adds bash compression as P3 flag — multi-line if/fi with single body → &&/|| one-liner, \_rc capture only when format string contains %d, ;-joined sequential single-assignment lines, WHY-only comment rule; audit/SKILL.md adds verbose-bash-block to PARALLEL_SAFE_CATEGORIES so compression fixes can run in parallel without cross-file reads

## 0.27.5

- Add source-grounding rules to Foundry agent cards: verify behavioral claims against source or tests instead of memory or inference.
- Register Codemap blast-radius calibration and identify it as the calibratable subtask of development workflows.
- Print report YAML metadata first and exempt it from decorative boxes; offer a challenger review after substantive manage changes, with explicit trivial-edit and mode exemptions.

## 0.27.4

- Update Foundry audit checks and agent guidance to use Codemap's expanded index and query surface.

## 0.27.3

- Register OSS analysis vitality as a target that Foundry calibration can evaluate.
- Keep session reasoning and file contents out of spawn prompts; omit human box headers and footers from machine-parsed replies.

## 0.27.2

- Remove redundant explanatory comments from Foundry shell and Python blocks while preserving executable behavior.

## 0.27.1

- foundry/curator.md: added when_to_use to valid skill frontmatter schema (resolves curator↔audit Check 31a contradiction)
- foundry/checks-skills.md: Check 31a changed from presence check to duplication check
- foundry/skill-scaffold.md: when_to_use: documented as optional field

## 0.27.0

- Add /foundry:profile: session clock-time analyzer; timing_analyzer.py (691 lines) + SKILL.md + 9 pytest tests; buckets local-tool/agent-spawn/skill/idle/main-loop-reasoning from ~/.claude/logs/\*.jsonl

## 0.26.0

- foundry: add C901 + PLR rules to linting-expert ruff config template; [tool.ruff.lint.mccabe] max-complexity=12 and [tool.ruff.lint.pylint] max-args=12/branches=12/statements=50/returns=6; PLR2004 in ignore (magic-value too noisy)
- foundry: add Complexity Thresholds section to python-code.md — table with CC≤12, required-args≤7 (style), total-args≤12 (PLR0913), branches≤12, stmts≤50, returns≤6; refactor-first noqa policy
- foundry: add Python Code Complexity section to quality-gates.md — plain-language enforcement rules, required-vs-kwargs arg distinction

## 0.25.3

- Skip `.temp/` linting before lock acquisition, place the recommended option second, and batch challenger/verification for grouped changes.

## 0.25.2

- Extract hook-registry removal into a guarded Foundry Python helper, and add source-evidence requirements to Foundry quality gates.

## 0.25.1

- foundry/skills/brainstorm/SKILL.md — AQQ ≤4 cap compliance: branch selection via free-text reply, tree ops as category-picker with follow-up AQQ per category
- plugins/CLAUDE.md — markdown annotation rule: > for prose comments in plugin .md files; # only inside code fences

## 0.25.0

- Define safe routing for multi-value script output through temporary files, and prohibit `eval` as a data transport mechanism.

## 0.24.3

- foundry statusline: fix 0% bar after /clear vs genuinely full context

## 0.24.2

- Add an audit check-numbering convention using letter suffixes beginning at `a`; add checks 29a/29b and update the check index and related references.

## 0.24.1

- Set Foundry commit guidance to use the `claude[bot]` GitHub noreply address for Claude co-author attribution.

## 0.24.0

- foundry-config.md: add abstraction-first stop rule — when change touches 3+ files with identical content, find shared abstraction before writing
- plugins/CLAUDE.md: add compression tier table + token-first length unit convention (tokens primary, lines secondary)

## 0.23.3

- Keep tables and fenced code outside blockquotes so terminal rendering and copy/paste preserve their structure.

## 0.23.2

- Require both an architectural and a visual-domain signal before applying the CV/ML documentation checklist, and make architecture discovery language aware.
- Persist brainstorm viewer state across Bash calls and prevent create outlines from overwriting existing files.

## 0.23.1

- Add architecture antipattern guidance for oversized or misused interfaces and expand QA checks for shell-injection risks in subprocess usage.

## 0.23.0

- Update Foundry rule references after the shared agent instructions were renumbered, keeping cross-references on the current section.

## 0.22.3

- Harden native-Windows path serialization and containment, reject POSIX absolute paths during run-directory validation, handle home-directory fallback, and prevent duplicate feature dispatch for the same brainstorm specification.

## 0.22.1

- Replace hard-coded `/tmp` paths in Foundry setup and initialization workflows with the platform temporary-directory fallback.

## 0.22.0

- foundry-config.md: curator vs sw-engineer dispatch rule for .claude/ config edits
- comment-dispatch.md: sentinel via compute_commit_sentinel.py; lint+QA gate simplified; fallback → foundry:sw-engineer

## 0.21.2

- Show top-level effort level and active skills in the status line, tracking both Skill calls and user slash commands and clearing completed activity.

## 0.21.1

- Show Claude and Codex agents in one statusline group, include the model effort when available, and simplify agent and tool count labels.

## 0.21.0

- Rename `/foundry:init` to `/foundry:setup` and update Foundry skill references.
- Collect non-auto-fixable audit decisions before changes begin, add high-churn and recency guidance to commit review, and introduce a JSON writer plus health-sentinel updates.

## 0.20.0

- Replace Foundry shell helpers with cross-platform Python executables and add Python helpers for Bash-persistence and spawn-prompt validation.
- Verify that `CLAUDE_PLUGIN_ROOT` resolves to the requested plugin before using a shared-path fallback.

## 0.19.2

- Automatically arm the commit sentinel after an explicit user commit request; retain workflow and confirmation authorization, the separate default-branch question, and an independent authorization signal for push.

## 0.19.1

- extract token-bloat blocks to foundry/skills/\_shared/: design-artifacts.md, pytest-config.md, pytorch-tracking.md

## 0.19.0

- Add a registry-aware helper that resolves the active Foundry install path, plus root-cause debugging guidance and audit checks for executable boundaries and security risks.

## 0.18.0

- Convert Foundry business-logic shell scripts to typed Python helpers, leaving only policy-permitted shell wrappers.

## 0.17.0

- Add `extract_code_blocks.py` and a bin-authoring guide for classifying fenced code and deciding when to extract scripts; use token estimates and explicit gate/score/verdict columns in audit Check 33.

## 0.15.2

- Refactor Foundry skills to delegate repeated mechanics to existing `bin/` helpers while keeping workflow decisions in Markdown.
- Lead execution failures, including partial failures, with a visible bold Markdown failure block.

## 0.15.1

- adversarial.md: Phase A-prime — unconstrained foundry:curator pass, parallel with challenger; catches structural/operational gaps (confirmed failure with no exit 1, undocumented implicit deps, non-happy-path silent failures); Phase C deduplicates against standard audit

## 0.15.0

- Make audit Check 17 and efficiency Check 33 group code blocks by functional purpose, using syntactic similarity as a secondary signal; keep efficiency tables out of the base audit path.

## 0.14.2

- Route Foundry creator's release-note work to the OSS release role and clarify cross-plugin feature references in Foundry management guidance.
- Remediate per-file audit confidence below 0.80 through reasoning, documentation, and available Codex cross-check passes; consolidate findings, recompute totals, and explicitly report unavailable Codex.

## 0.14.1

- Refresh stale skill links during setup and unlink managed destinations before relinking them.

## 0.14.0

- Add shared-path and audit-mode shell loaders to remove repeated skill preflights, and port the polluter finder to Python.
- Add audit Check 33 to identify similar code blocks and assess extraction opportunities by within-file purpose and syntax.

## 0.13.2

- Strengthen Foundry challenger findings with numbered, evidence-backed required changes; add calibration-only model-tier guidance and scaffold templates for skills and agents.

## 0.13.1

- Normalize YAML frontmatter quoting in Foundry distill and manage skills for consistent metadata parsing.
- Run calibration categories sequentially and pipeline spawns in batches of five, with task state reflecting actual execution.

## 0.13.0

- Define YAML report headers and terminal rendering in the shared quality-gates rule; simplify audit follow-up choices to fit the host limit.
- Add `Skill` to the permitted tools where audit and review workflows dispatch follow-up skills.

## 0.12.2

- Track Agent tool launches at PreToolUse and remove them at completion, so the statusline displays agents reliably even when SubagentStart is missed.

## 0.12.1

- Rank commit subject types by product significance.
- Ask whether to mark-and-continue, fix, or abort when retries establish a flaky test; do not continue silently.

## 0.12.0

- Use the least-certain subfinding when aggregating confidence, and narrow image and tensor documentation guidance to CV/ML projects.

## 0.11.2

- Fix 32 audit findings: XML tag escaping (creator, curator), ls-td→find (audit, brainstorm, calibrate, distill), investigate run dir → .temp/investigate/, health-monitor loop compressed, calibrate general-purpose→foundry:curator for .md edits, manage mode headers clarified, brainstorm/calibrate plugin dependency caveats, init Write-tool for settings bootstrap, doc-scribe comment relocation, challenger/solution-architect XML cleanup, qa-specialist emoji system made display-only aliases, manage jq note corrected

## 0.11.1

- Standardize commit subjects as `type(scope): detail` and limit deprecation checks to public APIs.

## 0.11.0

- Separate final reports from intermediate `.temp/` handovers and require final reports to include Source Files provenance.

## 0.10.5

- Add explicit trigger and skip boundaries to Foundry specialist agents and relevant skills.
- Define the breaking-change gate in the versioning rules and require explicit user acknowledgment before audit continues past each breaking finding.

## 0.10.4

- foundry:manage — plugin-prefixed invocations (/foundry:manage); jq replaces python3 for settings check; DIRECTIVE variable made explicit in content-edit mode
- foundry:investigate — symptom/signals/hypothesis captured in bash vars before Codex spawn; inline Confidence block example; shell var refs replace literal placeholders in prompts
- foundry:calibrate — graceful-exit protocol (safety-net result.jsonl on any crash/exit); CODEX_MODES variable fix; phase timeout hint injected into subagent prompts; Skill added to allowed-tools

## 0.10.3

- Shorten Foundry agent, skill, rule, and shared Markdown prose.

## 0.10.2

- Resolve the default branch dynamically and require its additional five-minute authorization sentinel alongside the ordinary fifteen-minute commit sentinel.

## 0.10.1

- Add Foundry audit checks for orphaned empty structural blocks and align curator formatting and completeness guidance.
- Give a delegated audit fixer ownership of its follow-up gate and skip the parent gate on that route to prevent double-gating.

## 0.10.0

- Ask for clarification when Foundry skills receive unsupported flags instead of silently ignoring them.

## 0.9.6

- Add audit checks for identical Bash blocks repeated across three or more files and for inline Python permission problems.

## 0.9.5

- Require challenger and curator approval of each audit fix before spawning its implementer; retain blocked findings and reasons in the fix summary.
- Add Check 31 to find tool calls in skill bodies that are missing from `allowed-tools` frontmatter.

## 0.9.4

- Reset statusline agent badges immediately on `/clear`; remove per-turn lock files and clean stale session directories without deleting live concurrent sessions.

## 0.9.3

- Clear per-branch commit authorization sentinels at session start and when `/clear` is submitted, so approval cannot leak across sessions.

## 0.9.2

- Correct agent frontmatter names to unprefixed local names, quote skill argument hints for valid YAML, and register OSS analysis and release calibration targets.

## 0.9.1

- Add explicit fallbacks for optional OSS and Research roles, allowing Foundry workflows to skip cleanly when a sibling plugin is unavailable.

## 0.9.0

- Require QA agents to inventory public APIs and engineers to plan before implementation.

## 0.8.2

- Require Foundry quality-gate workflows to invoke a selected follow-up skill in the same turn rather than merely narrating the intended action.

## 0.8.1

- Add a resilience rule that prevents a plugin's recovery mechanism from depending on the plugin it is meant to recover, and raise challenger and creator effort to xhigh.

## 0.8.0

- Move Foundry executable helpers into the plugin's `bin/` directory and consolidate audit/calibration argument syntax.
- Make memory pruning read-only by default and require an explicit memory-write decision.

## 0.7.1

- Add a Codex cross-check to challenger with a `--no-codex` opt-out, convergence reporting, and surfaced failures; register Research verification cases for calibration.

## 0.7.0

- audit: `adversarial` mode (alias: `challenge`) — foundry:challenger Phase A + Codex Phase B + curator consolidation

## 0.6.1

- Classify manage content edits as trivial or substantive before dispatch, and rename the CI guardian role to CI/CD steward throughout routing references.

## 0.6.0

- Rename `foundry:self-mentor` to `foundry:curator`, and add a creator agent plus `/create` workflow for scaffolding agent definitions.
- Add a short pre-seeding exchange to brainstorm before it creates formal branches.

## 0.5.0

- Add a read-only, red-team challenger that tests plans and code across assumptions, missing cases, security, architecture, and complexity, then must attempt to refute each finding.

## 0.4.0

- Add an external-resource mode to `/distill` that analyzes a plugin or skill from a URL or local path, compares it with the current setup, scores adoption candidates, and presents adopt, adapt, discuss, or skip choices.
- Check for lesson conflicts before writing and show the resulting diff for review; start a fast calibration benchmark when the target has no prior run.

## 0.3.0

- Deny sudo, SSH, world-writable permissions, and recursive force deletion in Foundry policy; add plugin audit checks for Bash correctness and dependency cycles.

## 0.2.1

- Add `foundry:linting-expert` to agent-resolution fallback tables and provide an unconstrained deep-plugin audit prompt.

## 0.2.0

- Add a live browser tree viewer with JSON sidecar updates to brainstorm; require an approved design before implementation and distinguish rejected from resolved branches.
- Add a screenshot of the brainstorm tree to the Foundry README.

## 0.1.4

- Add a PreToolUse commit guard with a short-lived authorization sentinel and wire its lifecycle into `/resolve`; clarify report confidence templates and shared-file failure handling.

## 0.1.3

- Make `/foundry:audit` converge through up to five fix and revalidation passes, report remaining findings when the cap is reached, and write per-pass cross-file validation results.

## 0.1.2

- Clarify Foundry audit orchestration, batching, and delegation thresholds, and repair namespaced references among its agents and skills.
- Make sibling plugins able to operate without Foundry by providing role-description fallbacks when optional agents are unavailable.

## 0.1.1

- Add GitHub read-only guidance and a deny policy; merge denials during setup and support `init --approve` for noninteractive recommended choices.
- Remove the misplaced standalone `stats-reader.js` script from the hooks directory.

## 0.1.0

- Establish `plugins/foundry/` as the canonical distribution for agents, skills, hooks, and rules, with `/foundry:init` merging settings and linking or copying configuration into the host environment.
- Move the team protocol, permissions guide, configuration, and shared rules into the plugin; replace former `.claude/` files with links and remove duplicate permission and status-line configuration.
- Namespace Foundry skill and agent dispatch references and repair broken setup links so the split plugin can resolve its own workflows and cross-plugin roles.
