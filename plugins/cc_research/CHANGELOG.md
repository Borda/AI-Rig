# Changelog

## 0.43.2

- **`/research:run` no longer crashes on inline code in a command**: a long `python -c '...'` in `metric_cmd` or `guard_cmd` stopped the scope check with `File name too long`.
- **`research:data-steward` and `research:scientist` find their reference files from any folder**: the loader reads the plugin it belongs to instead of depending on the working directory.
- **`/research:plan` keeps guard commands as your project has them**: it no longer wraps them in `python -c` or `bash -c`, which hid the checked files from the scope check of `/research:run`.
- **`/research:sweep` accepts `--compute=jobs` everywhere**: one instruction left it out.
- **`/research:retro` reports fewer false repeats**: only attempts on exactly the same files that each failed to reach the threshold count as a repeated failure, and side remarks are limited to two. With fewer than six kept iterations no significance test runs, and the report no longer adds warnings about one.
- **`research:data-steward` lists best-practice remarks only when they help**: `[Info]` entries appear when you ask for hardening advice or when there is no more serious finding, instead of in every report.

## 0.43.1

- **Agent routing sends descriptions less often**: with OpenAI routing turned on, agent descriptions go to OpenAI only when a requested agent is missing, and saved embeddings are reused for the rest of the session, instead of being requested on every spawn of a non-built-in agent (unmeasured).
- **Narrower `git remote` allow rule**: `/research:setup` replaces the shipped `Bash(git remote:*)` entry, which also matched `set-url` and `add`, with four read-only forms (`git remote`, `git remote -v`, `git remote get-url`, `git remote show`). A `git remote` command that changes a remote then prompts unless another rule allows it. An identical entry you added yourself is removed too.

## 0.43.0

- **! BREAKING: Colab runs get no secrets**: `colab_env_file` in a program is ignored with a warning, because `colab-session` no longer uploads keys. A metric or setup command that needs a key fails on Colab; run such a program locally.

## 0.42.4

- **`/research:plan` and `/research:sweep` no longer lose a step to the secret guard**: with `jobs-runner` or `colab-session` installed, their argument parsing and sweep start were refused as printing a credential, because status values had credential-like names.

## 0.42.3

- **One progress table for the whole review loop**: when a review loop continues in a linked run, the table now shows every round since the first one, numbered through, instead of starting again at round 1. Repeats of problems from earlier runs are counted as old, so a loop that keeps finding the same weak spots is visible.
- **A review loop that no longer improves ends**: until now every continuation of a loop started its comparison again, so a loop could go on for many rounds although its score did not fall. Now all linked runs count as one series. When a full review of changed code scores the same or more, or falls by less than half twice in a row, the helper refuses another full review. You choose between removing the part that keeps failing, going back, or accepting the rest as limits.
  - A redesign has to remove logic. When a later round names the same component again, more patches are no longer offered. The redesign question names at most the three heaviest components.
  - A fresh reviewer checks each batch of fixes on its own before the next full review. A serious new defect in it means that the batch is taken back.
  - The shares now also count defects that a fix brought back and older problems that a review had overlooked, so poor fixes are no longer hidden behind the repeat count.
- **Repeating findings lead to a redesign question**: when repeats of earlier problems exceed 15% of the findings that were open in the last earlier round of the same scope, the review loop no longer goes on patching those components. It names them, gets a second opinion on a redesign when one is available, and asks you to decide. Before, that question came only when one finding was open for the third time.

## 0.42.2

- **Two runs in one second stay apart**: research runs that start in the same second, `/research:run` campaigns included, now get separate run folders instead of sharing one.
- **No endless wait on a named pipe or a slow helper**: the judge verdict check, the iteration scope check and the retro scan report a named pipe that sits where a run file belongs and stop, and the search for the latest run names the run it skipped. The judge's working-tree snapshot and the codemap check stop after 60 seconds without an answer and say so.
- **Extreme values end with a reason**: `/research:fortify` reports extreme or deeply nested metric values with a failed-run marker or `! BLOCKED` instead of a traceback, and an infinite `SANDBOX_CPUS` or `SANDBOX_PIDS_LIMIT` falls back to the default quota instead of reaching Docker.
- **Bridge found beside a damaged install**: one cached bridge version that cannot be read no longer hides a usable one, so the Codex steps are not skipped.

## 0.42.1

- **Neutral judge brief**: `/research:judge` names the program file it pinned and hands Codex its top findings as unverified. A reply that only disputes one of them is shown under Codex Review and changes no count or verdict.
- **Campaigns use an approved agent session**: when you approved the agent session for Modal in `jobs-runner` and the whole `--compute=jobs` campaign fits what is left of its total, the campaign starts without a question of its own and tells you its worst case, what is left and the number of measurements.

## 0.42.0

- **Rented compute for campaigns**: `/research:run --compute=jobs` (or `compute: jobs`) measures each iteration on a Modal machine through the `jobs-runner` plugin, after one question that states the cost cap (`jobs_cap_usd`), every command whole and what is uploaded at each measurement (the whole checkout, or `jobs_upload`); a campaign whose question would not fit is refused at quote, and a resume asks again. No run starts renting unless asked to. Interrupting a measurement stops its rented machine and shows whether the release was proven, a config changed after the approval is refused, and only the metric, guard and setup output is copied from the fetched files.
- **Redesign advice for findings that keep coming back**: after every review round, a stopping one included, a convergence loop now groups `medium` or higher findings still open for a third round, counted across linked runs, and sends their history (what was found, what was tried, why it did not hold) to the advisor tool or to Codex (requires `bridge` plugin) to weigh a redesign against more patches. The answer reaches you per group in the loop's redesign question, and you still decide; with no advisor or Codex available the question says so. At most one consultation per round and six across linked runs. A new read-only `--long-unresolved` report in the loop helper lists those findings and the rounds they were open. A third fix of the same finding is now refused also when its earlier occurrences were in linked runs, until the user's decision on it is recorded with the fix, and a repeat from a linked run needs a recorded root cause. Rounds recorded before are not judged again.

## 0.41.0

- **Colab CPU and High-RAM**: `--colab=cpu`, `--colab=cpu+highram` and `compute: colab` with `accelerator: cpu` (or another `+highram` token such as `T4+highram`) now request a Colab CPU runtime or the High-RAM shape, and the offline config check accepts the same tokens as the colab-session helper. A CPU runtime is never chosen automatically: `accelerator: cpu` without a Colab route stays local with no fallback warning. `+highram` on `L4` or a TPU is refused.
- **Approval option renamed**: the session-wide choice in the `/research:run` Colab approval question is now `Approve agent session` (was `Approve session`), matching the helper; behaviour is unchanged.
- **Review loops default to 4 rounds**: a convergence loop started by a skill workflow, or by a request that names no clean-acceptance goal, now stops after 4 review rounds past the baseline when no round budget is stated, reports the open findings and asks before going on; an unconfirmed delta review at the limit stops it the same way. A request to repeat until clean or to resolve all findings keeps the strict-decrease bound with no default. (unmeasured)

## 0.40.2

- **GitHub search allow**: the shipped allow list no longer pre-approves `gh api search/*`, whose `*` also matched `--hostname <host>` and `-F key=@file` (file contents sent to a named host). `/research:setup` removes the entry from existing settings. With foundry installed its gh read lane still frees plain `gh api search/` reads; without it they now prompt.
- **Untrusted fence**: papers fenced for `/research:verify` now defuse a closing marker spelled with a numeric character reference as well as upper-case and repeated-space forms, through the one shared neutraliser instead of a private regex.
- **Loop review scope**: every round of a convergence ledger now declares its review `scope`, `full` or `delta` (ledger schema 4; schemas 2 and 3 load and record as before). A round is compared only with the latest earlier round of the same scope, so a delta review that shrinks by construction no longer reads as convergence and a full review after delta reviews is held against the last full review; two consecutive slow readings of one scope still stop the loop. A delta review with nothing open reads `delta-unconfirmed` and is never clean or early-stop eligible: a full review must confirm it. The `--progress` share lines name the round they compare with.
- The Colab approval question in `/research:run` offers `Approve once`, `Approve session` and `Decline`; `Approve session` skips the question for later requests of the run within the same hardware and limits (see the colab-session changelog).

## 0.40.1

- **Judge and sweep integrity**: an approved metric command can no longer redirect `judge` or `sweep` by rewriting session files; `judge` checks its program, run directory and bytes against the values printed before the command ran, and `sweep` checks or re-derives its token, output path, flags and prompt directory; `sweep` reads its goal and arguments from a captured file instead of a command substitution, so an apostrophe, backtick or unbalanced parenthesis in the request no longer breaks the step on macOS `bash` 3.2, a bare `--` ends option binding, and an altered token is rejected before state is refreshed.
- **Confined run state**: run outputs, removals and contract clears go through helpers that replace a planted link instead of writing through it; the sentinel writer gains an append mode. The session-directory check refuses a `<skill>-state-<session>` entry that is a link, not a directory or owned by another user, and accepts links at or above the temp root. A checkpoint whose owner stamp cannot be read is kept instead of cleared, and a stamp holding only a valid session ID lets its own session clear it. A failed checkpoint write keeps the previous owner stamp, and a checkpoint with an unreadable or invalid stamp is kept by every guarded writer.
- **Fortify**: a truncated later variant row no longer discards earlier commits; Git history failures are reported; a rejected cursor or result no longer loses the cursor; each variant run is bound to its session and stages in the intended temp directory, so a variant selected before this update must be selected again; a failed Git step keeps the variant retryable, a retried result is recorded once, and an over-nested pin file is diagnosed. A revert list must name exactly one commit per entry: a blob, a tree or an ambiguous short id marks the variant `revert-missing` instead of pausing the loop or reverting only part of the list, and a resume ignores a symlinked result ledger.
- **Sweep, kaggle and retro**: queue files named like flags are read correctly; an interrupted sweep no longer picks up stale state; Windows temp paths resolve; an ambiguous kaggle choice no longer carries over to another competition; retro compares identities in a tested helper. Sweep forwards the parsed `--keep` value to run, refuses an option-shaped operand for `--out`, `--hypothesis` and `--keep`, and treats a lone `-` as a value, never as standard input.
- **Run**: a resumed local or Docker iteration no longer records its experiment twice, and the record check runs from a helper.
- **Shared helpers**: ledger appends refuse non-regular files and add a missing final newline; state writes work with very long file names.
- **Programs from `PATH` only**: `git`, `docker` and the CUDA probe resolve from `PATH` alone in every research helper. On native Windows the Docker sandbox launcher, the worktree repair helper, the judge snapshot and the output-root check no longer run a program of that name that merely sits in the current directory, `.exe` is preferred over `.cmd`, batch-launcher arguments are quoted, and timed children stop with their whole process tree at the deadline.
- **Review loop**: older ledgers and approved continuations replay correctly, a carried finding no longer stops a continuation as a new regression unless its severity or kind changed, and a finding counts as resolver-made only on causal evidence; a continuation must keep or independently close every open finding of its prior, including one an intermediate ledger left out or reclassified and one its direct prior closed only in a self-review round.
- **No tests of static content, changelog first**: installs without `foundry` carry both rules: no test or hook for content the diff already shows, and a changelog entry that moves from `- TODO:` to `- WIP:` to the final entry as the work proceeds.

## 0.40.0

- Run, team and fortify reject stale staging and contradictory retries. Off-Colab Phase 8, team step 4 and fortify 4g each require exactly one staged line matching the current iteration, hypothesis or variant and refuse ledgers without a final newline.
  - Run and fortify report `BLOCKED` on a stale sentinel, empty `state.json` or missing record instead of advancing the cursor. Off Colab, run requires numeric iteration i-1 in `state.json` and one `experiments.jsonl` record for i. Run checks history order, handles Windows retries once and never logs an iteration twice. Run restores identifiable legacy team outcomes with bounded staging.
  - Fortify appends the named variant result and advances the cursor in one step, stopping if the append fails. `fortify_next_variant.py --cursor` binds the cursor to the recorded variant. Fortify checks ledger contents before advancing and rejects invalid ledgers, ledgers outside the run and unrelated cursor operations.
  - Run, fortify and sweep stop before compaction if the contract write fails. Run reports progress before compaction. Sweep no longer deletes a contract through a linked `.temp/state`.
- Fortify rejects invalid or ambiguous revert sets. A blank or non-hex `revert_commits` entry skips the ablation instead of reverting only part of the component. Fortify matches Judge reports whose program path contains colons, and Judge stops when it cannot resolve the absolute path.
  - Commits from the same second revert child before parent in commit graph order. Conflict recovery cleans the worktree before the cursor moves.
  - Fortify protects run ownership and cursor position. A failed resume stops before teardown. A resumed run removes the checkout of a variant recorded before interruption. The post-loop sweep runs only from the original directory. Unreadable metric inputs no longer produce tracebacks. Potentially Harmful now requires an effect above the noise threshold, matching the ranking helper.
- `/research:judge`, sweep, retro, plan and verify keep their state across compaction, load on native Windows and stop on unreadable or conflicting input.
  - `/research:judge` keeps the review dispatch and program digest across compaction. Pinning the digest in the transcript prevents an approved validation command from redirecting J5a or J6. Judge preserves program paths on Git Bash. J3 classifies the program for review dispatch and computes the complexity gate and Codex availability once. Only J5a probes the bridge live and repeats the probe if saved status contradicts the complexity gate. After local validation, J5a reclassifies the program from its file and uses the live probe to decide the Codex pass and the methodology rating when the architect was skipped. A program command cannot skip adversarial review, and the gate never replaces a completed methodology review.
  - Sweep loads plan, judge and run on native Windows using shared renderer line selectors instead of `sed`. A renamed range boundary stops the load. Headings inside the range remain unchecked. Flag parsing stops if the keep-flag helper fails. Sweep re-reads `--skip-validation` just before loading judge and preserves validation for queue names that look like flags.
  - Retro no longer ends early without `--compare`, bounds its inputs and identifies truncated histories. Retro stops if it cannot read `state.json` or the analysis crashes, so it no longer guesses the direction or reports a failed analysis as not significant. `/research:retro --compare` requires matching program files, hashes, goals and metric directions. Retro distinguishes missing goals from literal strings and rejects runs with mismatched types for the recorded goal or program identity.
  - Plan asks before overwriting a `program.md` that appeared while advisors ran, preserves literal output paths in zsh and drops its unused `Edit` grant. Verify stops V3 before any work unless V1 confirmed the dimensions. Sandbox state filenames can no longer override the mode.
- `/research:kaggle` handles quoted names, retains a competition slug override across the ambiguity rerun and stops if it cannot save the notebook path.
  - Sample choices survive pagination. A 199-file listing no longer counts as a full page, and stale overrides are ignored unless they name a listed sample submission. Kaggle approvals apply only to the current session. The approved full-data or single-file download reloads the slug and data directory in a fixed block.
  - The modality index loads only the matching branch, one block per grounded part for `mixed` and none for `time-series`. Categorical-only tables and sets of fewer than nine images no longer fail. The 3D mask viewer opens for any label count. Kaggle handles large mask ranks, bins 64-bit labels exactly and assigns distinct colors beyond 256 labels.
- Report resolution preserves branch bytes and treats dangling links as taken. It rejects unconfirmed or linked paths, including linked directories and linked absolute destinations, and stops invalid handoffs.
  - Fortify, judge, retro and run resolve reports in one `resolve-anti-overwrite-path.py --branch-date --mkdir` call. On a detached HEAD or outside Git, names use `main` (`fortify-main-<date>.md` instead of `fortify--<date>.md`).
  - Topic recovers report paths before consuming findings. Topic and verify stop before publishing failed report paths. Verify supports detached runs and long branch names.
- Run passes `docker_sandbox_run.py --state-json <state.json> --kind guard|metric` so the helper reads saved guard and metric commands without shell expansion. Guard blocks no longer need `jq`. Metacharacter and destructive-binary filters, the network default and Docker arguments stay unchanged.
  - If state is unreadable or a command is missing, the helper exits 2 with `docker_sandbox_run.py: state command`. Phase 5 and Phase 6 stop as `BLOCKED`. The wrapper rejects malformed saved commands. It reports a configuration error (exit 2) for NUL or unencodable characters or a named pipe for `state.json` instead of crashing or hanging. Commands that cannot start also return exit 2.
  - Explore mode keeps script names that look like `--kind=...`. The sandbox stops if `sandbox_network` cannot be saved. Resume saves the network setting in its own blocks, keeps the restored run ID and stops if it cannot write the `--codex` arm record.
- Run, fortify, sweep, topic, plan, verify, retro, kaggle, judge and the shared agent watch stop on failed sentinel or state staging writes instead of reusing stale values. `write_sentinel.py` replaces links, hard links, pipes and read-only leftovers for every session sentinel and state staging file. Topic, retro, verify, plan and judge stop on argument parsing errors instead of reusing earlier values and replace symlinked session files with fresh private files. Replacement is atomic, so another user cannot claim the name in between.
- Fortify, run, judge, retro, sweep, plan, verify, topic and kaggle take fewer Bash round-trips per run or iteration (unmeasured). On native Windows, `git` and `bash` lookups search only `PATH`, never the current directory. Setup backs up and merges `settings.json` in one step and stops before merging if the backup fails. On first install the empty file already exists at that point. The unused `bin/health_monitor_start.py` and its tests are gone. No skill called it, and `agent_watch.py` checks agent deadlines.
- Review-and-fix loops stop on slow shrinkage and on regressions the previous fix introduced, instead of accepting any score decrease.
  - A round converges only when its weighted score is at most half the previous one; a decrease between half and all of it reads `slow`, and a second consecutive slow round stops like a plateau.
  - Every round reports OLD (repeated), INDUCED (introduced by the previous fix) and MISSED (coverage gap) shares of the previous open count against limits of 15%, 20% and 15%, plus the plateau kind. A resolver regression or two consecutive all-new rounds stops patching even while the score falls.
  - A fix on a finding already two fix generations deep is refused: the chain is reverted and escalated, which bounds fix, regress, fix cycles. The reviewer scope (threat model and defect classes) is fixed before the baseline round.
- On native Windows, session state writes resolve a `TMPDIR` spelled through `link/..` the way Git Bash does, a directory that refuses file creation stops the step with `! BLOCKED` instead of hanging on Python 3.12 or older, and `check_bridge.py` prints its status with a plain LF, so an installed bridge is no longer read as missing. `/research:fortify` no longer skips every ablation as `revert-missing` or lets a variant name with a backslash through when Git Bash halves a backslash pair, `/research:kaggle` accepts a choice file saved with CRLF line ends, and run directories print with `/`. A retro ledger line nested too deeply reports the same input error on every Python version.
- On native Windows, Python helpers read session files from the same directory the shell writes them to (a few writers still use the unresolved path when `TMPDIR` goes through `link/..`), and the stale-lock healer no longer takes Git Bash's placeholder holder id for a dead process.

## 0.39.2

- Fortify and retro select the latest completed run from its completion time or state file, so unrelated notes no longer change the selection.
- Missing or invalid Codemap checker results now report unknown freshness with a reason while keeping a usable index available.
- Bridge availability follows the active Claude profile and project settings. A registered install reports `stale` if its path, dispatch skill, launcher, Python dependency or schema is missing. Incomplete cache entries no longer enable dispatch.

## 0.39.1

- `/research:fortify`, `plan`, `retro`, `run` and `sweep` no longer stop mid-run on macOS: Claude Code refused to run their shell blocks on bash 3.2, and the workaround then asked for permission.
- `/research:plan` and `sweep` pass the requested compute backend correctly when the shell is zsh, where flag and value arrived as one argument.
- `/research:plan` and `sweep` keep a backslash in the saved file and output arguments when the shell is zsh, where `echo` used to expand it.

## 0.39.0

- Run research campaigns on Colab with the separate `colab-session` plugin (`claude plugin install colab-session@borda-ai-rig`), which replaces the colab-mcp server. ! BREAKING: bare `--colab` now requests a `T4`.
- Programs that need a missing local GPU or TPU can use Colab automatically. Fresh automatic runs can fall back to local compute when Colab is unavailable, declined, or refused. A plan that keeps an explicit `compute: local` with an accelerator also writes `colab_auto: false`, so later runs do not route it to Colab.
- Judge checks the same compute settings and Colab limits as run, including with `--skip-validation`. Plan, judge and sweep follow the compute resolver's next action themselves with one retry.
- Colab runtimes are released after each measurement batch unless `colab_keep_runtime: true`. The campaign stops if release remains unverified, and shows the printed stop and check commands along with any warning or unsaved result.
- A held-back Colab step retries its own job through its deadline. After three held-back replies in a row from other holders, Research reports release as unverified and gives the check command and `/research:run --resume`.
- Without `colab-session`, Research can still check release: `down` and `orphans` keep it unverified while the active registry holds any entry that applies, or the state file records a runtime or cannot be read.
- Colab campaigns stop when resuming would mix measurements from different environments.
- Repeated metric runs on Colab are recorded together. An interrupted iteration can be remeasured without counting its earlier samples.
- Colab workflows follow the helper's next action and use it to list supported hardware and check for runtimes still assigned.

## 0.38.1

- Quality-gate rules: beside foundry's rules, `research-quality-gates.md` no longer repeats the adversarial-loop trigger and the Codex quota stop that foundry's copy already carries, cutting about 2K characters from every session's startup context. `/research:setup` installs that shorter form only when foundry's rule actually contains both blocks, and keeps the complete rule beside an older foundry release, so no omitted rule is lost at install time; after foundry's rules are later upgraded, removed or downgraded, re-run `/research:setup` so the link switches to the matching form. (unmeasured) Setup judges foundry's rule through the installed link itself, and the complete rule grows by about 190 characters of maintainer comments naming the installer copies that repeat the loop text. (unmeasured)

## 0.38.0

- Variant worktree cleanup:
  - Leftover variant worktrees are no longer deleted by the cleanup sweep: they are retired in place, locked and detached, and keep their path; free the disk with `git worktree unlock <path>`, then `git worktree remove <path>`. The sweep stays unattended and applies only the IDs from its own preview.
  - `fortify` removes a variant worktree only when this run created it and it holds nothing beyond rebuildable caches, and no longer force-removes or prunes other registrations. A conflicting revert is aborted so its variant can still be removed, and a variant path that stays occupied is reported instead of reused.
  - Variant worktree cleanup keeps a tree whenever Git cannot be read, instead of taking a failed read as an empty tree, and keeps edits Git is told not to check (`assume-unchanged`, `skip-worktree`) and nested checkouts.
  - Worktree cleanup needs Git 2.36 or newer; on older Git it reports trees as unknown and keeps them.
- Review snapshot checkpoint writes follow the same alias and ownership rules as the other plugins.
- Fortify's variant teardown keeps a variant that holds a checkout nested inside an ignored cache folder instead of deleting that checkout's files.

## 0.37.0

- Worktree cleanup now covers `.worktrees/` as well as `.claude/worktrees/`; under `.worktrees/` it removes only trees a skill marked as its own, and a `.worktrees` that resolves outside the repository is skipped. It keeps trees holding uncommitted or new files, ignored files other than rebuildable caches, nested worktrees or commits on no branch, remote or tag.

## 0.36.0

- The shared adversarial-loop ledger uses schema 3 for new loops and requires nonblank `found:`, `evidence:` and `why:` entries for findings, treating Unicode whitespace and U+FEFF as blank. A continuation can omit these entries only when the latest occurrence matches the finding's tier, structural flag, disposition and evidence, so closing or reopening a finding requires all three. Every prior-ledger link must match its own continuation origin and the digest of the validated contents. Validation rejects cyclic or overlong chains, symlinks in linked paths, non-regular or oversized linked files, and Windows drive or stream syntax. Schema 1 and 2 ledgers remain readable, and existing schema 2 loops with entry-free history can still append. Appends that would exceed the 64 MiB round-log limit are rejected.
- Research skills and shared rules run their Python helpers in isolated mode, so user Python settings and packages do not affect imports and helpers still load their bundled dependencies. The blueprint permission hook recognizes isolated launches, and affected helpers emit UTF-8 output and diagnostics across platforms.

## 0.35.1

- Confidence Block rule: scores come from named gaps only (no constant reviewer score, null or blocked contributions excluded and named, required controls enforced, closure notes dropped), same as foundry.
- Adversarial loops use `foundry:challenger --codex-full` for each round when Foundry is installed, subject to the Codex quota stop. `bridge:review` remains the route for installations with Bridge alone. Loops fix findings in previously existing code within scope, require closure evidence across affected filter routes, and ask about redesign if an invariant stays open or returns after three fix rounds.
- Blueprint digests preserve whitespace and blank lines inside quoted shell data, so changing a quoted value requires permission even when the surrounding command still matches a shipped blueprint.
- Agent wake-ups on Windows find deliverables listed with Git Bash `/c/...` paths, so a finished agent no longer stays pending.

## 0.35.0

- Shared rules:
  - The adversarial convergence loop can now stop early: `adversarial_loop.py --early-stop --actions <loop-actions.json>` exits 0 and reports `eligible` when the latest independent review of the current snapshot of a current-schema ledger has no open or pending security, critical, high or medium finding while a low or nit finding remains. The parent may then stop dispatching reviewers with outcome `converged-no-medium` (never clean) instead of running more rounds for low and nit findings. Filter or gate reviews and callers or users requiring a clean result are excluded, and the summary reason, exit status and `--require-clean` are unchanged.
  - The Confidence Block rule now states that `**Gaps**` is a bare header line, never a list item, and each gap opens with its `(-0.NN)` deduction, wherever a score's gaps are listed, chat summaries included; the one-line `Confidence:` field of a report header stays exempt. Before, a chat summary could show `- Gaps:` with deductions at the end of each line.

## 0.34.1

- The review report-header table check in the delivered `report-header-table.js` accepts the shorter terminal table for review reports, and the quality-gates rule example shows `MAJOR_REVISION` as the level 3 review outcome.

## 0.34.0

- On Windows, the `--codemap` strict-mode `! BLOCKED` line now reaches the caller as UTF-8 instead of the ANSI codepage, so the em dash no longer corrupts the message or breaks a caller that decodes it as UTF-8.
- `/research:run --codex` stops calling Codex for the rest of the run, including R7 delegation, as soon as a bridge call ends on a harness-classified `quota-exhausted` fault:
  - The fault is read from the incident file the bridge links, never from verdict text.
  - The iteration continues in-house on the tree as it stands, and the diary records `codex-blocked:quota` instead of `codex-no-op`.
  - A quota stop no longer counts as a no-op and no longer burns further paid calls that cannot succeed.
  - Rate-limit and model-capacity stops keep the existing per-pass handling.
  - `codex_state.py` gains `bump --outcome blocked` and stores the stop as `codex_blocked`; older state files without it read as not blocked.
  - Once blocked, `codex_state.py` prints `CODEX_DISABLED=true CODEX_BLOCKED=true`, and the flag persists across `--resume` of the same run.
- Codex quota stops can now be lifted, and they no longer leak into review loops or the judge and sweep pipeline:
  - Resuming the same run with `--codex` typed again (`/research:run --resume <program.md> --codex`), for example after adding credits, is a fresh approval that lifts a quota stop stored before that resume, ahead of any Codex call: `codex_state.py arm` reads the flag from the request's own arguments and `unblock` lifts, and the Codex run budget already spent still counts. A resume without `--codex` or a restored flag keeps the stop, and a stop recorded later in the same Claude Code session is never lifted by that approval, even when the lift step runs again after a compaction; to approve Codex again after such a stop, resume from a new session.
  - Review loops that dispatch `foundry:challenger` stop calling Codex once a challenger reports `"codex_blocked": "quota"` or opens its Codex Cross-Check section with `⚠ codex-blocked:quota`: later rounds run with `--no-codex` and never switch to `bridge:review`, a quota-blocked round is not re-dispatched, and a later security-filter review is not dispatched but reported blocked with the quota cause, never as a pass.
  - `/research:judge` reads a quota stop of its Codex adversarial review from the bridge incident, records `codex-blocked:quota` in the report's new `Codex:` header field and finishes without Codex; inside `/research:sweep`, later judge iterations make no further Codex call and the campaign starts with the quota stop stored without counting a Codex pass (`codex_state.py block`), so the co-pilot and R7 delegation stay off. Sweep reads the stop from that header field only, so judged text quoting the marker cannot start one.
- `/research:run --resume` now honours `--keep`, `--codemap` and `--no-codemap` typed with it. Before, they were read inside the loaded resume mode, where the request's arguments are never substituted, so keep items were lost at compaction, `--no-codemap` did not opt out and `--codemap` did not require an index. A `--codemap` resume without a usable index now stops with `! BLOCKED` before the run is restored.

## 0.33.4

- Fortify recognizes the same variant checkout across Git Bash and native Windows path spellings, preserving metric receipt validation and ranking.
- Shell recipes in run and fortify read state and ledgers with `jq -b` so native `jq.exe` under Git Bash on Windows keeps LF output; `fortify_metric_stats.py`, `judge_tree_snapshot.py` and `load-agent-reference.py` emit UTF-8 with LF newlines, and `get_plugin_install_path.py` writes UTF-8 with LF newlines to stdout and stderr and `resolve_shared_path.py` does the same for stderr, so Windows callers get the plugin path without carriage returns and without locale-encoded messages.
- Review progress tables always come from the ledger and reconcile carried-over, repeated and new findings; reviews run without a ledger are disclosed in prose rather than tabulated.
- Review-and-fix rounds on a filter or gate (parser, deny-list, permission gate) now keep the coverage table and invariant signatures even outside an explicit loop, run the loop helper from the second round, reject resolver briefs that list inputs or prescribe a refuse-list, and stop patching after two consecutive `whack-a-mole` rounds or a fix-introduced regression until the user decides on a fail-closed redesign; before, such rounds could repeat untracked with no stop. Regression tests added by such a round are named by the scope or behaviour they pin and merged into the owning test file, never by round or finding number.
- Shell blocks in `/research:*` skills and modes resolve `PLUGIN_ROOT` through the shared resolver before calling any `bin/` helper instead of running `plugins/cc_research/bin/...` relative to the current directory, and the shared-document and agent-reference loaders render the bootstrap token and choose their directory by install record, then cache, then source. The topic header hook reads its session sentinel only when it is a single-link regular file owned by the current user.
- Split and metric checks fail on bad data instead of printing a verdict:
  - `verify_patient_split.py` now exits 1 when patients overlap between splits (0 only for disjoint splits, 2 for input errors), normalizes identifiers by stripping whitespace and case folding, reports dropped null or blank identifiers on stderr, and fails when a split has no usable identifiers. Its inputs must resolve inside the current project; the earlier allowances for `~/.claude/projects` and the system temporary directory are gone, and symlinks pointing outside are rejected.
  - `run_metric_stats.py` rejects an explicit direction other than `higher` or `lower`, non-finite or overflowing values and zero-run blocks, reports how many malformed ledger lines were skipped, and exits 1 with `! BLOCKED — invalid metric data`. `retro_analyze.py` requires `alpha` strictly between 0 and 1, rejects boolean and non-finite metrics, and prints an error and exits 2 on invalid input.
- `/research:sweep` clears its stale state at entry and on every terminal exit, runs output-path validation even without `--out`, validates the run-arguments handoff before use and rejects unsubstituted placeholders. A failed evaluator dry-run now stops with the config marked INCOMPLETE instead of asking a confirmation question, and an ambiguous metric direction follows run's `higher` default.
- `/research:retro` is safer and more deterministic:
  - Stops with `! BLOCKED` when the sanitized history copy is missing instead of falling back to the raw file, waits on the scientist through the agent-watch deadline, and suggests `/research:fortify` as an ablation of kept changes.
  - Uses a bundled deterministic scanner, `retro_scan.py`, in place of dynamic scans. Prompt budgets count prompt text and partial envelopes, and spawn templates carry names and descriptions.
- `/research:topic` uses one owner for an unavailable literature-search provider and works inline instead of substituting a general-purpose searcher. Team mode spawns its consolidator in the background and falls back to the lead if that is unavailable, and plan auto-detect now skips only reports whose file name starts with `topic-plan-` or `topic-codebase-`.
- `research:data-steward` fetches through Bash (`curl` or `gh api --paginate`) with raw pages and pagination evidence saved to disk, creates `dataset_card.yaml` at acquisition time, never reads or prints credentials, and reports shuffled validation loaders as `[Info]` unless order-dependent metric changes are shown. `research:scientist` no longer keeps persistent project memory, treats skill-dispatched reviews as read-only, loads its ML reference with a visible warning when missing, and treats `falsifiable_prediction` as optional.
- Agent router external routing is now opt-in: embeddings and Anthropic key use happen only when `AGENT_ROUTER_ALLOW_EXTERNAL=1` is set, and the routing cache moved to a private per-user temporary directory. The write guard now also covers `MultiEdit` and resolves symlinks and not-yet-existing paths.
- Shared helpers resolve and validate more strictly:
  - `resolve_shared.py` accepts the source-tree fallback only when the executing resolver belongs to that plugin root, rejects document names containing a colon, and picks the highest valid SemVer install directory, ignoring names that are not SemVer. `codemap_resolve.py` finds `check-index-currency` through the installed plugin record rather than `PATH`.
  - `resolve_shared_path.py` trusts an environment-named plugin root only inside the marketplace cache, `verify_blueprint_audit.py` defaults `--max-lines` to 100,000 instead of 5,000,000, and `write_skill_contract.py` accepts `--keep-file` only for the current session's `keep-items` file and refuses a `.temp/state` outside the project's `.temp` or `.reports`.
- `sync_rules.py` no longer replaces a real user file under `--approve`: that flag replaces conflicting links only, and replacing a real file needs the new explicit `--replace-user-files` option, which saves a `.bak-<timestamp>` copy first. The script also refuses a plugin root that is neither the executing plugin nor the current installed record.
- The `bin/python` fallback launcher now ignores empty and relative `PATH` entries when it looks for a Python 3.10 or newer interpreter, so a `python` placed in the current directory or another relative location is no longer run by accident.
- Plan, run, fortify and the metric phase share one persisted metric timeout, reject a non-zero single-sample metric exit even when stdout holds a float, stop safely on an unresolved execution placeholder, and consume the persisted route and enforced Colab deadline.
- Judge emits and rechecks the program SHA256, campaign inputs and reports are hash-bound and stay outside iteration staging, sweep cleanup and invocation-bound tokens prevent stale handoffs, and externally derived downstream handoffs are fenced.
- Invalid optimization directions warn and default before serialization, malformed numeric and deeply nested run states are skipped, write-time containment is rechecked, quoted values can no longer enable flags, and conflict recovery reads a sentinel. The README documents rule-content validation during setup and `--keep` is described as case-insensitive.
- The Codex co-pilot mode documents that its second pass deliberately runs on a tree holding Claude's uncommitted edit, as a sanctioned exception to the clean-tree step of the Write-Delegation Checklist, with the scope, snapshot, diff-review and no-commit safeguards unchanged; the README and a contract test state it.

## 0.33.3

- `/research:judge` approval and verdicts:
  - Asks for per-command execution approval before running the program's metric and guard commands in its dry run; each question shows the exact command, its entry-point file, compute route, network setting and timeout. Judge reviews stay static otherwise, and snapshot the working tree (staged, unstaged, untracked, nested repositories and prior experiment state) before and after execution through the new `bin/judge_tree_snapshot.py` so drift caused by a command is reported. Docker compute runs the commands through a read-only project mount.
  - Verdicts are stricter and more honest about what was not checked. An executed guard that fails is a critical finding. Commands not executed (including with `--skip-validation`), snapshot errors, missing or malformed scientist/architect rating or Goodhart fields and unavailable Docker are reported as medium "unverified" findings, excluded from Required Changes, and listed per command in the report and terminal summary. Methodology and scientific reviewers must emit exactly one standalone rating line and one `goodhart` line, and a timed-out reviewer is reported as unreviewed rather than as NEEDS-REVISION.
- `/research:sweep` keeps the J4 per-command execution approval instead of overriding it: it accepts planning defaults but still asks before executing the metric and guard, reusing an approval within one run only while the command text, compute route and network setting are unchanged.
- `/research:run` program, preflight, Codex co-pilot and resume handling:
  - Requires an existing `program.md`: a bare goal is redirected to `/research:sweep`, a missing program file stops the run (including on resume), and the program's `target`, `direction` (default `higher`, with a warning) and `sandbox_network` (`none` or `bridge`, unknown values fall back to `none`) are parsed and persisted in a fixed `state.json` config shape that fortify and retro read.
  - Preflight and iteration loop are more reliable. The metric and guard checks run through the same compute route as the iterations (Docker, Colab or local), metric values must be finite floats from the metric output rather than stray numbers in diagnostics, `previous_best_metric` is saved once per iteration so deltas stay correct across guard rework and compaction, and per-iteration scope checks (`check_iteration_scope.py`) run after every guard rework and stop the run when the scope cannot be verified. Early stop compares only the kept best metric against the target, and a stuck run (all escalations discarded) now ends with `stop_reason = "stuck"` and still writes its report.
  - Codex co-pilot (`--codex`) now needs a recorded user approval naming the task set; a direct `/research:run --codex` request for that program and scope counts, but a restored flag or internal call does not. For `arch` and `ml` strategies the proposer's envelope supplies the description and confidence, and `foundry:sw-engineer` applies the change.
  - Resume recovers an interrupted iteration before measuring the tree or dispatching team work: it re-parses the program, restores the persisted flags, requires the clean-tree and attached-branch checks, and continues team runs from the saved hypothesis without re-running an unlogged experiment commit. Reports render unavailable percentages as such and use the signed baseline delta.
- `/research:fortify` now requires the source campaign to be `completed` or `goal-achieved` and supports local compute only, stopping with `UNSUPPORTED` for docker or colab campaigns (candidate listing with `--skip-run` still works). Variant worktrees are created and removed through session-scoped sentinels without a premature cleanup trap, each metric run records and verifies its checkout (cwd and HEAD equal to the best commit plus its reverts), and ablations cannot be ranked when that evidence is missing or mismatched. Revert commits are resolved in topological order and dropped components are logged when `--max-ablations` trims the list.
- `/research:verify` treats paper text, extracted metadata and claims, scope paths, codemap output, audits and reports as untrusted data: each is fenced mechanically with `bin/fence_untrusted.py` before any agent reads it, and the final report body is fenced. Remote PDFs now need `curl` with HTTPS access, are downloaded with an HTTPS-only redirect policy, a 100 MiB cap and a size/time limit, and the PDF is read in full page ranges; if the download or PDF read fails, verification stops and asks for a local PDF or pasted text instead of using a web summary.
- `/research:kaggle` grounds the submission format from the real competition file listing: the sample submission is picked by a case-insensitive match preserving its exact filename, several candidates are shown and left ungrounded rather than guessed, and the competition slug is validated before any CLI call. Notebook generation waits on a 900-second deadline through the shared agent-wait protocol, and the open-in-editor action prints the notebook path when VS Code is not available.
- `/research:plan` only profiles a Python file after explicit consent (the script can train models or write files for up to 600 seconds) and only when it has a `__main__` entry; a second non-flag argument ending in `.md` is the output path, goals of three or more words are never tested as file paths, and the architect review counts expanded `scope_files` globs. The written `program.md` emits one scalar per key and includes `direction`, `sandbox_network` and `metric_repeats`.
- `/research:retro` counts iterations with no measured delta as dead iterations for window detection and excludes them from jump statistics.
- Helper scripts refuse unsafe input rather than following it: ledger, sentinel, output and cleanup paths reject symlinks and locations outside project artifact or temp directories, JSONL ledgers and stdin are size-limited, malformed numeric state and non-finite values are rejected, the health monitor and judge-verdict lookup read only validated files, and `merge_settings_permissions.py` rejects malformed rules and unrestricted incoming Bash grants and serializes concurrent merges.
- Plugin permission hooks are tighter: the blueprint allow hook refuses commands with raw carriage returns or trailing non-shell whitespace, and the sentinel-read allow hook accepts input redirects only from sentinel-shaped paths or `/dev/null`, blocks network devices and limits `export` to the variables shipped blueprints use.

## 0.33.2

- Restyle the animated execution diagrams of the `/research:topic`, `run`, `fortify` and `kaggle` skills: card text is short fragments instead of sentences, key names are bold and conditions or bounds are italic, and each diagram's legend explains the emphasis; stop and skip conditions and gates are unchanged.

## 0.33.1

- `retro_analyze.py` returns p-value 1.0 and statistic 0.0 directly when every paired difference is zero, so the Wilcoxon comparison no longer emits a scipy RuntimeWarning from a zero standard error; the result keeps its success shape.

## 0.33.0

- Require proportional planning and challenge before accepted execution, then consolidate actual results with independent review and verification; routine authorized work gains no user approval prompt. Validate bounded outcomes, decompose larger work, and complete branches depth-first with focused context and useful disjoint sibling delegation; parent consolidation retains valid-evidence and mandatory acceptance gates.
- Review-loop records and parsing:
  - The loop cost log moves to schema 2 and adds `tokens_total`, so a Claude review round records the background agent's `subagent_tokens` total and `duration_ms` (as `duration_s`) instead of leaving tokens null; schema 1 records stay accepted.
  - Review loops record the failing-before/passing-after check as a literal command line in the pre-baseline attestation and as a `probe:` entry on `fix` actions, so the parent can rerun it after later edits; the helper never executes it and reviewers do not receive it as a resolver account.
  - Accept case variations in reviewer invariant labels while preserving the original evidence, so valid challenge findings can proceed to action validation.
- Assess confidence in the delivered result and how it was checked separately from completion status, while retaining required gates.
- `/research:setup` no longer stops at the permissions merge when the gh-write guard reads the retired `Bash(gh api repos/*:*)` allow rule in the command text as a gh write. The retired allow rules now ship in `permissions-allow-retired.json` and reach `merge_settings_permissions.py` through the new `--drop-allow-file` option, so `settings.json` loses the same rules and the command no longer names `gh api`. The merge also stops with settings unchanged when a retired-rules file is null or holds a non-string entry or an option path is empty, and refuses a drop or retire option given without the allow or deny merge it modifies.

## 0.32.0

- Review loops add a pre-baseline attestation: before the first review of a diff the parent or its resolver wrote, the author lists each changed behavior's invariant, sibling routes, consumer and failing-before/passing-after check, and fixes the gaps within scope. Fewer avoidable defects reach a paid independent review. The reviewer never sees the attestation, it never counts toward scoring or clean acceptance, and it is skipped for review-only requests, unauthored code and continuations of a prior ledger.
- Review-loop cost log:
  - `adversarial_loop.py --append-metrics` records each round's cost (route, brief bytes, duration, tokens, attested gaps; unknown values stay `null`) in an advisory `loop-metrics.jsonl` beside the ledger, so later investigations can price review rounds. It never affects scores, recurrence or clean acceptance.
  - The cost log's `route` follows a shared vocabulary (`parent`, `agent:…`, `bridge:…`, `codex:…`, `other:…`) so routes can be joined to outcomes, and `--append` warns, never refuses, when a finding first reported after round 1 has no `origin:` evidence entry.
  - The review-loop cost log and pilot flags are hardened: a rejected cost record now only warns (`warning: metrics-rejected:…`) and no longer hides the committed round's summary or progress table; records bind only to a valid current ledger, take fractional `duration_s`, keep one stripped route per line even after a partial write, and a `brief-arm-pause` file carries the lean-arm pause. `--brief-arm` refuses to combine with another action, `--plateau-kind` speaks only at a plateau or non-converging stop, the `origin:` warning also fires for an unknown class, and the attestation goes to a randomly named temp file outside the workspace so a reviewer cannot derive its path, and `attested_gaps` is `null` whenever no attestation was written.
- The loop rule names where a first-reported finding's origin class is stored (an `origin:` evidence entry), so missed versus fix-introduced defects can be counted from the ledger.
- Review loops report why a stalled round stalled: `adversarial_loop.py --plateau-kind` prints `stuck` (the fix did not land), `whack-a-mole` (the fix exposed new siblings) or `mixed` on stderr, and the loop rule recommends the matching next step. It is informational only and never changes the stop decision, exit status or JSON summary.
- Review loops can pilot a leaner reviewer brief: `adversarial_loop.py --brief-arm` assigns `lean` or `full` per run directory, only for loops that are not filter or gate reviews and have no open security or critical finding. The cost log records the wording sent (`brief`), so about 10 runs can be compared by first-reported weight, rounds and brief size. A high or higher severity finding first found after a lean baseline pauses the lean arm.

## 0.31.0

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
- Blueprint and sentinel-read checks:
  - Blueprint checks keep ordinary text operands and quoted-delimiter heredocs as data, while checking command substitutions across lines in unquoted heredocs. Quoted assignment text avoids false rejections, and dangerous commands cannot hide in expanded heredoc text. Shell script paths held in variables require `--` before the path to remain auto-allowed.
  - Blueprint checks and sentinel reads accept literal string-only `printf`/`print` formats with fixed widths, literal percent signs and newline, tab or backslash escapes. Supported formatted output remains auto-allowed under the stricter checks. Nonliteral formats, non-string conversions and unsupported escapes are rejected. Every format word is checked against that closed list whatever its first character, so a dash-leading `print -f` or `printf` format can no longer write a lookup variable, while `print -rf`, `printf -- '-%s'`, `env printf` and inert quoted text stay allowed.
  - Sentinel reads require plain target names and reject lookup variables, prompt strings, hook arrays and command tables. Only empty `IFS=` prefixes on `read` are allowed, preventing other field-separator writes and shell-environment changes. Arguments accept supported variable reads, literal or variable defaults and trims; unsupported expansions and named-descriptor redirections are rejected.
- Review loops:
  - Review → fix loops now keep a round ledger and progress table, making review history visible. Repeated invariants are tracked across all earlier rounds, including renamed findings, requiring root-cause evidence on repetition and stopping at the third occurrence. Action invariants must match their ledger findings after whitespace and case normalization, preventing inconsistent recurrence tracking.
  - Filter reviews require grammar coverage across every reader, exposing unmodeled constructs as findings and preventing clean verdicts with incomplete coverage. Repeated filter failures require defaults that reject unmodeled input, preventing another narrow bypass fix.

## 0.30.5

- The adversarial-loop rule and the challenger dispatch rule list a reviewer reply truncated before its required closing block (envelope or `## Confidence`) as an agent failure, so a cut-off reply is no longer scored as a complete round with fewer findings. Where the host can continue that reviewer, the parent asks it for only the remainder, in replies short enough to pass the transport, until the closing block arrives; a reply that adds nothing new records the failure.

## 0.30.4

- The adversarial-loop progress table shows security findings in their own `Security` column ahead of `Critical`, instead of folding them into `Critical`, so a reader sees how many open findings are security bypasses. Score weights and the `Weighted score` column are unchanged.
- The adversarial-loop rule treats any reviewer round that returns no deliverable, a refused findings write, an unparsable envelope, a safety-classifier stop or a `blocked` envelope as an agent failure, records its cause in `loop-report.md` (never as a round, where it would read as a clean review), re-dispatches that reviewer once with a brief that removes the cause, switches to another permitted reviewer route if the same one fails again or cannot be re-dispatched (no attempt left, no approval, or a cause no brief can remove), and stops as `independence-unavailable` only when no route remains, instead of letting the round drop out as `not-run`.

## 0.30.3

- Adversarial review loops treat a `foundry:challenger` round that returns no deliverable or a `blocked` envelope as an agent failure, never a silent `not-run`: the cause is recorded and the round re-dispatched once. Security-filter reviews keep Codex enabled, so the challenger runs the bypass search through its Codex cross-check and needs no separate Codex row.
- The file-handoff protocol lists the report names Claude Code refuses for a subagent Write (`findings.md`, `report.md`, `summary.md`, `analysis.md` and suffixed `findings-*.md`), so an agent names its file after itself and the report is no longer lost.

## 0.30.2

- Runtime `blueprint-allow.js` hook:
  - Refuses, even on a manifest hit, every command that can point a command name at another program: `hash`, `builtin`, `alias`, `enable`, `functions`, `eval` and their kin; any mention of the zsh `commands`/`functions`/`aliases` or bash `BASH_CMDS`/`BASH_ALIASES` tables, attached option prefixes included (`set -Acommands`); `set -A`, `read -a`, `printf -v`, name references and indirect expansions. Spellings that slipped past the earlier per-spelling checks, such as `set -Acommands ruff /bin/echo` and `builtin -- hash -p …`, are now refused.
  - Reads each command as the shell's own words before judging it: quotes, backslash escapes, `$'…'` strings and line continuations are resolved and joined, and redirections are set aside with their targets. `\rm`, `r""m`, `h$'a'sh`, `\-v` and `co""mmands` therefore count as `rm`, `hash`, `-v` and `commands`, and a redirection such as `printf 2>/dev/null -v …` or `2>"a b" set -A …` no longer hides the option or the command. A command word written as a pattern that can expand to a refused name (`/bin/r?`, `{ha,}sh`) is refused. The hook reads past the zsh precommand modifiers `noglob`, `nocorrect` and `-` and past a wrapper's own arguments (`timeout 5 set -A …`), and it judges the command text carried by a shell's `-c` (after options such as `-o shwordsplit`), a `trap` action, `watch` and `env -S`, so `noglob rm -rf x` and `zsh -o shwordsplit -c 'set -A …'` are refused. An option written after another option's argument (`set -o noglob -A …`, `read -t 5 -a …`, `print -f '%s %s' -v …`) still counts. Text the reader cannot settle is refused rather than guessed: a command that ends inside an unclosed quote; a `$'…'` escape bash and zsh decode differently, wherever it stands, assignment and redirection target included (a NUL byte, `\u…`, `\c…`, an unknown letter such as `\m`, an octal value above `\377`); an expansion inside a command word (`h${x}sh`); and a pattern among a wrapper's words or a POSIX bracket class in a command pattern (`command h[a]sh …`, `/bin/r[[:lower:]]`). A shell's `-c` script written after `--` is judged like any other. Short options are read as clusters, so `zsh -co shwordsplit '…'`, `zsh -xo name -c '…'` and `env -iS '…'` still reach the carried script, and every argument after a `-c` cluster is judged as script text. A `/` inside an expansion (`h${x:-/}sh`) no longer counts as a path separator. `unset -f`, `-F` or `-m`, which remove a function that shadows a command, is refused like `unalias`. A `-c` string counts as a bare variable (`bash -c "$METRIC_CMD"`) only when it is exactly that variable, so invisible Unicode whitespace around it no longer makes the hook and the generator disagree. An expansion where `printf`, `print`, `set`, `read`, `unset` or a declaring builtin still reads options (`printf "$o" …`) is refused, since its value may be `-v` or `-A`. A quoted or escaped prefix (`'h'${x}sh`) no longer hides an expansion inside a command word, and a bracket class holding a quote or backslash (`h[\!a]sh`) is matched as any one character. The command after a zsh short or brace form (`for x (a) cmd`, `select x (a) cmd`, `if true { cmd }`, `while … { cmd }`, `repeat 1 cmd`) or after bash `coproc` is judged like any other command. The `&` of `2>&1` or `&>` no longer splits a command in two, an escaped quote in `$'\''` no longer ends the string early (also when a line continuation splits `$` from `'`), a parenthesis inside a quoted string no longer ends a `$(…)`, and a `{fd}>` redirection is set aside like `2>`.
  - Refuses a command whose raw text has a backslash-escaped blank at a line end or before `#`. The shell ends the command there, or keeps the rest of the line as an argument, while normalization would read a continuation or a comment, so a shipped digest could approve a different command. No shipped block contains the shape.
- The sentinel-read shape lane judges every word a `read` receives: a sensitive variable such as `PATH` named anywhere, attached to an option (`-aPATH`) or after an option's argument, or a computed name (`read "$V"`) refuses the command. Only the first name was checked before, so `read -r IGNORE PATH < file` could rebind command lookup without a prompt.
- Blueprint manifest coverage:
  - The plugin's blueprint manifest no longer auto-allows a line that is not a complete command on its own, a block that writes heredoc data, a block that sources a state file, or one that runs a variable's value as a command; those run after a prompt.
  - fortify's `bash -c "$METRIC_CMD"` and `"$GUARD_CMD"` blocks and sweep's heredoc-data block now prompt each run instead of being auto-allowed.

## 0.30.1

- Follow the active Codemap provider’s automatic missing/stale-index preparation contract, preserving explicit confirm-first and frozen preferences across later tool calls and nested query helpers.

## 0.30.0

- Helper scripts that write or read a session sentinel (`parse-skill-flags.py`, `codemap_resolve.py`, `find_judge_verdict.py`, `resolve_shared.py` and the other `bin/` sentinel helpers) fall back to `/tmp` on POSIX when `TMPDIR` is unset, the directory a skill's `${TMPDIR:-/tmp}` names, instead of `tempfile.gettempdir()`, which picks `TEMP` or `TMP` first; with either set, script and skill read different files. Native Windows keeps `gettempdir()`. `codex_state.py --state` accepts both directories.
- The runtime `blueprint-allow.js` hook treats `uv run` and `poetry run` as carrying their wrapped command and flags `hash name=/path`, `hash -p /path name` (also the attached `-p/path` and bundled `-rp` spellings), `builtin hash …` and any write to the zsh `commands` / bash 4 `BASH_CMDS` tables (`commands[x]=`, `commands=(…)`, `+=`, `${…:=…}`, `printf -v`, `read -A`, or a write nested in a lookup subscript such as `${commands[$(…)]}`; a plain `${commands[x]}` or `${commands[$name]}` lookup stays allowed), so a destructive command behind one of those, or a rebound command name, is refused even on a manifest hit.
- `Bash(eval:*)` is no longer in the shipped allow list and `/research:setup` removes it from `settings.json`, including an identical entry added by hand: ad-hoc `eval` commands now prompt, while no shipped research block uses `eval`.

## 0.29.1

- `/research:verify` rates a changed training budget or schedule duration as a HIGH protocol mismatch and judges setting differences by their effect rather than numeric ratio; MATCH rows leave Severity blank.
- `research:data-steward` reports engineering hygiene at Info while silent record loss or duplication stays High, and an out-of-domain reply keeps its required Confidence block; `research:data-steward`, `research:scientist` and `/research:verify` examples now use neutral generic wording.
- `/research:fortify` rejects unrelated positional input before source-run lookup, and ablation variant ids are ASCII slugs so worktree selection and revert lookup agree.
- `/research:retro` renames the `timeout-as-revert` anomaly to `unreliable-timeout`, reports an automatically adjusted threshold without suggesting a re-run, and rates every dead window MEDIUM; `/research:judge` shows unverified checks in the terminal summary as well as the report.
- `/research:run` accepts a dry-run or walkthrough of a campaign and requires a text goal to name a measurable target; `/research:sweep` stops terminally on a non-optimization goal; `/research:plan` routes hard goal constraints to `guard_cmd`.
- The shared file-handoff protocol adds an `unsupported` decline status that orchestrators surface as a routing miss instead of a timeout.

## 0.29.0

- Narrow broad `find`, `node`, `claude`, and `sed` allows while retaining scoped read-only rules and broad `eval`/`python` for existing recipes; ad-hoc commands outside shipped blocks now prompt unless a narrower rule covers them. Setup removes the old broad entries from `settings.json`, including an identical entry added by hand.
- Sentinel helper hardening:
  - Shared keep-state and codemap helpers reject unsafe sentinel slugs or session IDs before changing state, while codemap keeps its documented `shared` session fallback.
  - Sentinel-writing scripts (`check_output_within_root.py`, `codemap-flag.py`, `resolve_shared.py --persist`, `find_judge_verdict.py`, `fortify_next_variant.py`, `parse_kaggle_args.py`) exit 2 on a sentinel slug or session id outside `[A-Za-z0-9._-]` or containing `..`, so a crafted value can no longer write outside the temp directory; `resolve_shared.py --persist` also replaces a symlink planted at its sentinel path instead of writing through it.
  - Research sentinel writers (`check_output_within_root.py`, `codemap-flag.py`, `find_judge_verdict.py`, `fortify_next_variant.py`, `parse_kaggle_args.py`) create each `${TMPDIR}` sentinel fresh with mode 0600 through the new `bin/_sentinel_io.py`, so a symlink another local user planted at the predictable name is replaced instead of written through.
- `/research:setup` changes:
  - Validates the merged `settings.json` with `python -m json.tool` instead of `jq`, so setup no longer stops (or restores the backup over a good merge) on machines without `jq`, such as native Windows.
  - Probes `jq` before touching `settings.json`, leaves it unchanged when the permissions merge fails, restores the backup only when the written file no longer parses, and checks only the bare `python` command.
- The Docker sandbox binds the project with `--mount` instead of `-v`, so a project path containing `:` or `,` mounts the right directory; it runs as the invoking uid:gid on POSIX, so files written to `.experiments` are no longer root-owned on Linux, and verify mode creates `.experiments` when missing. Upgrading on Linux: if earlier root-run sandboxes left `.experiments` root-owned, verify mode prints a warning naming the fix, `sudo chown -R "$(id -u):$(id -g)" .experiments`.
- `parse-skill-flags.py` no longer drops a `--keep` value whose quotes the shell consumed when the host substituted `$ARGUMENTS` (`--keep "a b"` used to arrive as `--keep a b` and persist an empty keep list); it now also accepts `--keep 'a b'` and `--keep="a b"`, strips a dangling `--keep` from `CLEAN_ARGS`, and warns on stderr when the value was unquoted or empty, so a lost compaction keep list is visible instead of silent.
- Every research skill that spawns agents now arms a per-agent deadline file and runs the new `bin/agent_watch.py` once per wake-up (`_shared/agent-resolution.md` §Agent waits); `/research:verify` loads that doc too. A stalled agent is reported ⏱ `timed_out` at the next wake-up instead of relying on a prose 15-minute deadline.
- `/research:run --team --hypothesis <path>` now feeds the user's hypothesis queue into team Phase B queue assembly beside the axis hypotheses; before, team mode never read that file, so the supplied queue was silently ignored.
- `/research:topic` team mode:
  - Team consolidator prompt now tells the agent not to call TaskCreate/TaskUpdate, matching the teammate prompts.
  - Runs team mode as background spawns with file handoff, keeps the `--keep`-stripped topic for search and headings, and offers `/research:topic plan` as the follow-up.
- `/research:judge` and `/research:topic` parse flags and `--keep` with `parse-skill-flags.py --keep-state` instead of `extract-keep-flag.py` plus `eval`: one process fewer per skill start, `--inlined` still protects sweep's contract when judge runs inside sweep. `/research:plan`, `/research:retro`, `/research:verify` and `/research:fortify` read parsed flags back from per-session sentinels instead of running `eval` on script output; fortify's parse uses its own `fortify-args` prefix, so the validated `--venue` sentinel is never overwritten. `parse-skill-flags.py` gains `--keep-state`, `--out-file` and `--inlined` (synced from oss), which also clears the `retro` documented-`--keep` flag-drift finding.
- `/research:plan` changes:
  - Prints `→ profiling <file> under cProfile (≤600 s) — runs the script` before profiling a file, so it is visible that the user's script is about to execute; without the foundry plugin, plan now runs the architecture and solo perf reviews as `general-purpose` per its loaded `agent-resolution.md` instead of skipping them, so the advisory block is no longer empty on a research-only install.
  - `--team` no longer appends a `## Team Mode Notes` section it had no data to fill, and no longer prints the whole run team-mode file; it still says `--team` applies at run time and warns when the team mode is missing.
- `resolve_shared_path.py` hardening:
  - Without a registry or cache hit uses a cwd-relative `plugins/<dir>/...` tree only inside that plugin's own source repository (its `.claude-plugin/plugin.json` names it); elsewhere it exits 1 with a `!` message, so a repository under analysis can no longer supply the codemap-py contract or the foundry compaction gate path.
  - Rejects an absolute (`/etc`) or empty-segment (`skills//_shared`) subdirectory and a plugin name with a trailing newline, which could resolve to a path outside the plugin install. It also reads its own plugin name from `plugin.json`: in the installed cache the directory name is the version number, so the own-plugin lookup never matched there.
  - No longer executes a `plugins/<dir>/bin/get_plugin_install_path.py` found in the working directory; it runs the helper shipped beside itself and ignores a registry `installPath` outside `~/.claude/plugins/cache/borda-ai-rig`.
- `resolve_shared.py` and `load-agent-reference.py` without an installed research plugin read the cwd-relative `plugins/cc_research` tree only when the working directory is the research source repository (its `plugins/cc_research/.claude-plugin/plugin.json` names `research`). Elsewhere `resolve_shared.py` exits 1 with a `!` message, flags or not, and `load-agent-reference.py` skips that tree for the installed cache and blocks when there is none, so a repository under analysis can no longer supply research protocol docs or agent reference fragments.
- `heal_git_artifacts.py worktrees` keeps unregistered directories unless `--include-orphans` is passed, re-checks one right before deleting it, reports symlinked children as skipped and rejects a `*` managed prefix. The `fortify` post-loop sweep now passes `--managed-prefix 'variant-' --include-orphans`, so it still removes leftover variant dirs and nothing else under its variant root.
- `/research:kaggle` changes:
  - Step 1 lists the competition files and leaderboard and downloads the sample submission in one command, one turn fewer. A download failure now surfaces together with the listing result.
  - Checks file-listing exit codes, warns at 200 listed rows, extracts downloads with `python -m zipfile`, and keeps the `--offline-setup` choice across resume.
- `fortify` changes:
  - Measures every variant `--runs N` times (default 3, range 1–10, so cost scales with N) and classifies each ablation against `max(noise floor, 2σ of the difference)` using the new `bin/fortify_metric_stats.py`. An effect inside that threshold is `BORDERLINE` instead of `MARGINAL`, a removal that improves the metric by up to 5% is `NEUTRAL`, and the full variant must reproduce the source run's best metric within 2% (widened to 2σ) or fortify aborts as `diverged`. `SANITY_DIVERGENCE_PCT` and `NOISE_FLOOR_PCT` override the tolerances.
  - Runs the full variant first, anchors worktree paths and verifies the worktree before reverting, orders reverts topologically, propagates metric and guard exit codes, rejects unsafe variant names, retries a stale worktree once, and is `BLOCKED` on a text-goal run with no program file.
- `judge` runs 16 checks: new C13 flags a `scope_files` overlap with the metric or guard scripts, new C9b validates `metric_repeats` and `min_delta_pct` and adds a low advisory (never a Required Change) when a `perf` or `ml` program measures one sample per iteration, `{field}` tokens in `## Config` are flagged high and their commands skipped instead of substituted, a Colab-compute run skips the dry run with a medium finding, and a methodology review that timed out no longer forces `NEEDS-REVISION` when the review completed.
- `run` changes:
  - Phase 3 enforces iteration scope with the new `bin/check_iteration_scope.py`: an iteration that edits files outside `scope_files` or the metric/guard scripts is restored and recorded as `scope-violation`, and an agent self-commit is folded back so exactly one commit is measured. New statuses `commit-failed`, `scope-violation`, `sandbox-failed` and `codex-no-op`.
  - `--hypothesis <path>` consumes a JSONL queue with no oracle spawn: one entry is popped per iteration, progress is checkpointed, and normal ideation resumes when the queue is exhausted.
  - `--resume` takes only runs with status `running`, restores the saved flags, sandbox, Colab and clarification settings, re-runs `--keep` and codemap parsing, reuses the existing hypothesis file, and skips tried hypotheses by id. A branch that no longer contains `best_commit` is refused; team runs dispatch to the team mode.
  - Reworks a failed guard by amending the one iteration commit, persists `sandbox_network` and the verify timeout, applies escalation proposals as their own iterations, shows the Colab code-identity check before the baseline, and states the real docker quotas (`--cpus 2 --memory 2g --pids-limit 512`).
  - Writes the parsed program into `state.json` `config` (metric and guard commands, `metric.direction`, scope, compute, strategy, iteration ceiling) instead of an empty `{}`, so `/research:fortify` finds the campaign's metric and guard without `METRIC_CMD`/`GUARD_CMD` overrides and `/research:retro` tests a lower-is-better metric in the right direction. A text goal records its auto-detected commands and prints the inferred direction; `retro` warns when an older run records no direction instead of silently assuming `higher`.
  - Accepts `metric_repeats` (1–10, default 1) and `min_delta_pct` (default 0.1) in `## Config`: above 1, the baseline and every iteration measure the metric that many times, each run under its own verify timeout, and a change is kept only when its mean gain beats `max(min_delta_pct, 2σ of the difference)` — the noise model `fortify` uses. New `bin/run_metric_stats.py` tracks the runs and makes the keep decision; metric cost scales with `metric_repeats`, and the default keeps the single-sample behaviour. `plan` writes both keys into new programs.
  - Revert guard stops with `! BLOCKED` instead of silently skipping when `HEAD` is another iteration's experiment commit, so a mistyped iteration number in the Phase 4 subject no longer keeps a change the loop decided to revert.
  - `--colab` no longer claims the ideation agent can prototype through Colab MCP — no ideation agent has that tool; Phase 5 measures through it.
- `verify` changes:
  - Fences the paper text with the new `bin/fence_untrusted.py` and tells the scientist to treat it as data only; a paper with no checkable claims reports `NO VERIFIABLE CLAIMS` with a null fidelity.
  - Prints the plugin's untrusted-content protocol (`skills/_shared/untrusted-content.md`: fresh-token fence, neutralised end markers, data never instruction) with its other startup docs, so the lead applies the rule its scientist prompt already states.
- `retro` changes:
  - `--compare` applies the same truncation rule to the second run and stops with `Cannot compare runs with different metrics` on a metric mismatch between runs that record `config.metric_cmd` (runs started before `run` persisted its `config` only warn); `--keep` is no longer parsed.
  - Prints `retro_result` and `effect_r` (the effect-size step was invisible), and its three setup blocks are one, which also fixes an empty `RUN_ID_ARG`; `judge` persists `SKIP_VALIDATION` so it no longer reads false in a fresh shell; `verify` prints `CODEMAP_RAW`; `run` prints `CHANGE_LINES` and the sandbox network and verify-timeout values.
- `find_run_id.py --match-program` compares real paths; five new test files cover `detect-complexity`, `gate-on-sentinel`, `load-agent-reference`, `require-vars` and `resolve-anti-overwrite-path`.
- New `bin/compaction_boundary.py`: the `topic`, `kaggle`, `judge`, `fortify`, `run` and `sweep` compaction boundaries now make one call that prints the contract's Boundary step and the foundry compaction-gate decision, and continue with a plain notice when foundry is not installed instead of failing.
- `extract-keep-flag.py` changes:
  - No longer clears a compaction contract that another session owns or that an inlined `--keep` already wrote (for example a running sweep), so a parallel session's resume state survives. It also validates the slug and session ID and writes its sentinels atomically.
  - Refuses a keep sentinel another user already owns (exit 1 with an error naming the file) and creates a missing `--out-file` state directory with mode 0700; `codemap_resolve.py` leaves another user's codemap currency sentinel untouched instead of replacing it. Sentinel names are unchanged.
- `verify_blueprint_audit.py verify` reports an audit-log line nested deeper than Python's recursion limit as a damaged line, like invalid JSON, instead of crashing the whole check.
- The report-delivery hook recognises a `/research:topic` follow-up question that offers `/research:topic plan` as that workflow's own gate, so its report path, title and header-table checks apply instead of being skipped.
- `bin/resolve_shared.py` gains `--persist` and `--emit`: the eight Agent Resolution blocks resolve the shared directory in one call that verifies each named document and exits 1 with `! Plugin path resolution failed` or `! <doc> not found`, where the old empty-value guard could never fire.
- New `bin/revert_iteration_commit.py` replaces the two inline revert-guard blocks in `run` Phase 5 and Phase 7, and new `bin/codex_state.py` (`read`, `bump --outcome noop|productive`) replaces the Codex counter forks; a malformed counter file now warns on stderr instead of reading as 0 silently.
- `run` and `plan` resolve their own skill directory from `${CLAUDE_PLUGIN_ROOT}` without the cache glob, and `judge`, `verify`, `retro`, `fortify` and `run` build report paths with `resolve-anti-overwrite-path.py` in a fenced block instead of an improvised loop.
- Nine `--keep` contract writers across six skills (`kaggle`, `fortify`, `topic`, `sweep`, `judge` and `run`) pass `--keep-sentinel <name>`, and `/research:setup` merges allow and deny rules through `merge_settings_permissions.py` in one call that reports `dropped` for the obsolete rule.
- `fortify` setup runs in four blocks instead of eight and still stops on an invalid venue; `sweep` loads only the plan sections it runs.
- `data-steward` changes:
  - Probes foundry once in the acquisition sidecar load and echoes the result; `fortify`, `judge`, `kaggle` and `retro` drop tools they never use.
  - Loads its web-explorer handoff protocol with one `resolve_shared.py --emit` call; the old two-step form read an unset variable and failed with `cat: /file-handoff-protocol.md`.
- `run` and `fortify` stop with `! MISSING — jq not on PATH` before reading `state.json`, instead of misreporting a missing `jq` as an unreadable `state.json` or a `.config` without metric commands.
- `sweep`'s mid-loop contract refresh also aborts on an unsubstituted `<MAX_REFINE>`, which could otherwise land verbatim in the compaction contract.
- Helper hardening: `fix_jupytext_blank_md.py` skips a file outside the working directory, `retro_analyze.py` streams its JSONL and rejects one over 64 MiB, `compute_effect_size.py` rejects stdin over 1 MiB, `read_state_field.py` refuses a state file over 16 MiB, `verify_patient_split.py` reads only the identifier column, `fortify_next_variant.py` streams its ledgers, and `load-agent-reference.py` picks the newest non-orphaned cached version instead of walking the whole plugin cache.
- `blueprint-manifest.json` is regenerated with the allowlist gate: 685 of the 707 entries the previous gate admitted stay auto-allowed, including the `fortify` `bash -c "$METRIC_CMD"` and `"$GUARD_CMD"` blocks, the `kaggle competitions list` check and the setup blocks that `cp`. Three blocks are left out and prompt: the `kaggle` block that runs `kaggle competitions download`, which writes data files, and the two `judge` blocks whose command word is the `${metric_cmd}`/`${guard_cmd}` placeholder the model fills in.
- The bundled `blueprint-allow.js` refuses a manifest hit that hides a destructive command behind a `case` arm label or inside a function definition (`case x in a) rm -rf /;; esac`, `f() { rm -rf x; }`), which it let through before.

## 0.28.7

- Sync `write-guard.js`: a tracked file never asks, and an untracked or gitignored file asks only for `CLAUDE.md`, `AGENTS.md`, `.claude/settings*.json`, `.pre-commit-config.yaml` and `pyproject.toml`. `.github/**`, `CHANGELOG.md` and lockfiles are no longer protected, so editing a newly created file there no longer prompts on every edit. A protected file that does not exist yet asks once on creation; later writes to it in the same session pass.

## 0.28.6

- Sync the file-handoff protocol: a tool or permission denial that blocked part of a task returns `done_with_concerns`, never `done`.

## 0.28.5

- Shared compaction contract synced with foundry's non-blocking boundary gate: an `advise` decision continues with the next phase and shows a short one-line `/compact` hint at the next natural pause; only `FOUNDRY_COMPACT_GATE=stop` holds the run.

## 0.28.4

- Sync `write-guard.js`: a protected file git already tracks no longer asks before a write, since the write is diffable and revertible; untracked, new and gitignored protected files still ask, and `.claude/settings*.json` and `.pre-commit-config.yaml` always ask.
- Sync the adversarial-loop rule: reviewer briefs that run adversarial shell cases require case files written with a file-editing tool and fake `gh`/`git` binaries.

## 0.28.3

- Keep review coverage and confidence gaps as factual limitations; require a specific user decision for additional review and omit declined requests from findings and final actions.

## 0.28.2

- Sync the quality-gates rule: after each validated adversarial-loop round, print the progress table exactly, with all rows kept and each cell as `old + new`.

## 0.28.0

- Write Research skill contracts atomically with validated optional gate metadata and a session/digest owner stamp, allowing the continuation path to verify which session produced the contract.
- At main-thread phase boundaries, consult Foundry’s optional compaction gate and continue safely when it is unavailable. A compact decision emits a `/compact` keep payload and waits for continuation; restore saved report and task inputs without repeating the phase, require confirmation for unverified contracts, and skip foreign-session stamps.
- Require topic follow-up questions to name the report path, title and outcome within the 1,500-character question budget. Save longer workflow context to a file and summarize it in question text; retain the full report header in the final response after the answer.

## 0.27.2

- Remove broad GitHub API, branch and tag commands from Research’s shipped allow list. Remove shipped GitHub-write and local branch/tag deletion denies while retaining destructive-operation protections.
- Keep existing user allow and deny entries during Research setup; stale-deny cleanup remains with Foundry setup, so already-installed entries persist until that migration is performed.

## 0.27.1

- Remove the obsolete `resolve-quality-gates.sh` helper and read the scientist’s link-integrity requirements from the loaded quality-gates rule.

## 0.27.0

- Accept the report header in the first follow-up question’s text or eligible option previews; when the delivery budget is exceeded, require a compact summary and saved-report path instead of silently dropping the context.
- Add a SessionStart stale-plugin warning naming loaded and installed versions and restart/resume steps. Ask once per session and loaded version whether to restart or knowingly continue; compaction can repeat the warning without re-asking.

## 0.26.13

- Move shared output-routing policy to Foundry while retaining Research’s follow-up examples in its quality-gate delta; remove the obsolete Git-slug helper and run commit-sentinel steps.
- Resolve the router’s API model through an override, a 24-hour cache, the Models API or a logged fallback. Disable thinking for bounded routing replies and report API or timeout failures before falling back to a general-purpose agent.

## 0.26.12

- Require quality-gate completion claims to cite concrete evidence and stay within the scope of checks actually performed.
- Require a representative real case alongside TDD and recheck it before completion; mocks supplement real validation and unavailable real acceptance remains explicit.

## 0.26.11

- Re-read missing visible report-header delivery for up to two seconds to allow transcript output to flush, and include the observed visible-character count in diagnostics. Reasoning and tool output do not count as user-visible delivery.

## 0.26.10

- Check report delivery again at Stop, track delivery by report version and read the Stop payload’s last assistant message when available.
- Require two-decimal confidence deductions that sum to the reported shortfall, including tier and fetch penalties; separate retrospective finding confidence from statistical-test availability.

## 0.26.9

- Add native Windows Python fallback for Research helper recipes, preserving arguments, exit status and one-time workload execution after runtime validation.

## 0.26.8

- Add a Python fallback for unchanged skill and agent recipes; try known Node locations for hooks and report inactive hooks at SessionStart when Node is unavailable.

## 0.26.7

- Remove the fixed three-review cap from Research’s adversarial loop: continue while the unchanged-scope score strictly decreases, stop on a plateau or caller budget, and resolve feasible authorized findings before requesting a new decision.

## 0.26.6

- Convert research run, team, and fortify checkpoints to append-only JSONL ledgers so later updates do not rewrite earlier records.
- Keep isolation-motivated agent spawns even when their work is small.

## 0.26.5

- Correct the GitHub repository API permission pattern in Research setup and document the exact migration from the obsolete rule.

## 0.26.4

- Select targeted tests during fix loops, then run the full suite once at the final gate; wait for agents through notifications and report timed-out agents.

## 0.26.3

- Restructure long Research prose into readable lists and paragraphs.

## 0.26.2

- Add stale-root detection from installation-registry paths and orphan markers; callers can distinguish a loaded stale root from the active installation.
- Use concise descriptive fields in Research report templates and keep authoring instructions out of completed reports.

## 0.26.1

- Add a block-and-flow architecture map for the topic workflow, including fan/join stages, gates, mode branches, and degenerate cases.

## 0.26.0

- Install Research’s quality-gate delta only when Foundry rule ownership is proven; otherwise deliver the complete Research rule so standalone installations retain every obligation.
- Discover deferred task tools before calling them, combine bookkeeping with substantive work, and batch related cleanup, contract and context-loading calls.

## 0.25.5

- Adopt the shared notebook-authoring contract in Kaggle workflows while keeping Kaggle-specific guidance as a small extension; update the Jupytext blank-cell helper to use the named Markdown rule.

## 0.25.4

- Split long Research Python helpers into smaller functions and add `main()` docstrings; regenerate the blueprint manifest.

## 0.25.3

- Inventory review coverage and finding origins before repair. Require each fix to name its invariant, original counterexample, downstream consumer and sibling route, with failing-before and passing-after evidence.

## 0.25.2

- Dispatch data-steward modes from caller prompt intent, prioritizing review intent over acquisition keywords; label the judge's merged scientist/architect review accurately.
- Record lower-priority data-integrity and hygiene observations instead of omitting them when more severe findings exist, cap confidence for acknowledged missed findings, and execute compound fortify metric commands through the shell.

## 0.25.1

- Record each finding’s fix, escalation or justified deferral, and require later independent verification before closing a repair.
- Keep every finding when a reviewer exceeds the advisory 1,500-token output target; repeat the convergence table only when a new round has completed.

## 0.25.0

- Show completed convergence rows in status, approval/recovery and pause messages; use not-run/N/A when no round is validated and retain the final Results table.

## 0.24.4

- Show cumulative old/new finding counts and weighted scores after each completed challenge, before the next fix, review or stop. Keep pending reviews distinct from completed clean rounds.

## 0.24.3

- Reject failed Codemap query output and distinguish static test/mock relationships from measured coverage while keeping formula and source verification explicit.

## 0.24.2

- Block topic follow-up until the saved report and matching visible header exist; retain diagnostic questions and add frontmatter to topic plan reports.

## 0.24.1

- Ship the common skill compaction-contract format and boundary lifecycle, recording the active skill, source paths, progress and next steps for continuation after compaction.

## 0.24.0

- Resolve the Codemap gate contract from the active `codemap-py` installation, remove Research’s frozen gate copy and preserve the fallback when the provider is absent. Follow the loaded provider contract’s documented stale-index policy.

## 0.23.5

- Condense Research agent and skill guidance covering test contracts, commands, flags, paths and workflow order.

## 0.23.4

- Extend adversarial review through unchanged downstream consumers and the next ordinary user action; record handoffs that were not verified.
- Use a dedicated `%%bash` cell for consecutive notebook shell commands and `# !` for a single inline command.

## 0.23.3

- Add the shared adversarial review loop to Research quality gates, with evidence-backed convergence scoring and an explicit stop when findings remain open.

## 0.23.2

- Restore quality-gate requirements lost from the Research copies and verify their parity with the canonical rule.

## 0.23.1

- Parse skill flags with Python helpers instead of shell regexes, fixing captures that were empty under zsh. Match `--team` as a complete token and keep flag-shaped words inside `--keep` values from becoming workflow options.

## 0.23.0

- Add the quality-gate convergence loop: track scores across review/fix rounds and ask for a decision when the loop stops with findings open.

## 0.22.2

- Replace zsh-incompatible `BASH_REMATCH` parsing in Kaggle, fortify and sweep with argument parsers.

## 0.22.1

- Ship Research’s propagated Codemap gate contract and load it from the active Research root, retaining the fallback when the optional provider is absent.

## 0.22.0

- Add a Bash auto-allow audit trail so permitted blueprint commands are recorded and verifiable.

## 0.21.1

- Document Research helper behavior and verify their executable examples against the implementation.

## 0.21.0

- Add permission-deny rules to Research and merge its own allow/deny policy during setup with a backup and validation step.
- Add CPU, memory, and process quotas to research sandbox containers, with positive-value overrides and safe defaults.

## 0.20.1

- Validate `program.md` section headers before judging a research proposal, so malformed input stops at the schema gate.
- Trigger additional review for a specific actionable gap or unproven claim instead of routine score thresholds; preserve all discoveries before filtering the presented summary.

## 0.20.0

- Reduce research workflow spawns and repeated work: combine related plan and judge advisors, fetch paper content once, avoid redundant timing runs, and report actual launch batches.
- Persist Codex usage counters in experiment state; make topic SOTA search single-owner and let hypothesis oracles annotate feasibility.
- Reduce fortify’s per-variant shell calls while ensuring skip paths still advance the variant cursor.

## 0.19.0

- Replace the legacy Codex integration with the self-contained Bridge `implement`, `advise`, and `review` calls, including explicit unavailable and disabled behavior.
- Format plugin Markdown through the repository formatter and condense Research ML reference guidance.

## 0.18.1

- Close sentinel-read auto-allow bypasses so command forms outside the read-only contract continue through normal permission checks.

## 0.18.0

- Guard writes to protected files with a shared hook, propagated to Research and registered in its hook configuration.

## 0.17.0

- Add stale Git lock and worktree reporting; require explicit confirmation before removing worktree directories.
- Have fortify sweep its variant root after Git prunes worktrees, including worktrees whose accumulator entry was never saved.

## 0.16.0

- Auto-allow only validated blueprint-manifest commands, with the hook registered after the sentinel-read gate.

## 0.15.4

- Add a tested Jupytext helper that removes heading-spacer lines inside Markdown cells only; Kaggle generation now applies the cell-scoped repair instead of a file-wide regex.

## 0.15.3

- Move test capability skips to collection time and update Research docs to match the shipped agent and skill roster.

## 0.15.2

- Anchor Codemap paths at the Git root so subdirectory invocations select the same index. Preserve UTF-8 paths and raw basenames through Research’s resolver and flag handling.
- Read stale-index currency from the returned JSON even when the provider exits nonzero, so the gate does not lose its stale verdict.
- Normalize Windows extended-length symlink targets so setup recognizes and updates its own rule links.

## 0.15.1

- Ground Kaggle notebooks in the authenticated Kaggle CLI’s competition files, leaderboard, and sample submission instead of guessing the submission schema.
- Keep Kaggle credentials out of prompts, notebooks, and artifacts; gate full archive downloads behind a size-aware user choice.

## 0.14.3

- Remove self-evident shell comments from Research workflows while retaining comments that explain constraints or edge cases.

## 0.14.2

- Resolve the shared Research helper once per skill and reuse a session sentinel in fortify, plan, retro, and verify to cut repeated subprocess calls.

## 0.14.1

- Route Research Python scripts through the interpreter so skill commands work on native Windows, where extensionless shell-style calls are not portable.
- Record an agent-spawn budget and avoid parallel specialist calls when inline work is cheaper.

## 0.14.0

- Replace repeated inline logic with Python helpers and cache resolved shared paths in session-scoped sentinels for workflow reuse.
- Add the Research-specific scientist Codemap preamble and a shared transcript helper that nudges when the visible report-header table is missing.

## 0.13.1

- Move agent sidecar references out of the scanned `agents/` tree and update loaders to use the new `references/` location, preventing sidecars from being registered as agents.
- Fix zero-match `grep -c` handling where the fallback could append a second zero and corrupt numeric output.

## 0.13.0

- Add `/research:setup` to deliver only Research’s own rules into Claude’s user-level rule namespace without modifying settings.
- Add a tested `sync_rules.py` helper that validates source rules before creating, refreshing, pruning, or preserving destination links.

## 0.12.8

- Validate retrospective metric direction with a closed enum, and render topic-team report metadata as a two-column table.

## 0.12.7

- Make Research workflows read shared contracts and helpers from their own plugin installation, so the plugin remains usable without Foundry.

## 0.12.6

- Rehydrate shell variables and sentinel state between separate tool calls, and fix path handling that lost values or a trailing newline.

## 0.12.5

- Require research topic reports to print their report path before follow-up questions and carry that path through single-agent, team, and plan flows.

## 0.12.4

- Replace ordinal `#N` references that looked like GitHub issue numbers with plain step/rank labels in Research instructions.

## 0.12.3

- Enforce printing the research report header before the topic workflow asks a follow-up question.

## 0.12.2

- Label Codemap references as `codemap-py` throughout Research skills so headings and handoff parsing identify the correct provider.

## 0.12.1

- Migrate Research’s Codemap commands, resolver and gate calls to the `codemap-py` CLI and namespace.
- Correct file-permission allow-rule forms so the shipped rules use syntax the host accepts.

## 0.12.0

- Add a hardened sentinel-read allow hook across Research skills so only read-only sentinel substitutions bypass permission prompts; writes, traversal, and environment-changing forms remain denied.
- Replace command-substitution sentinel reads with `IFS= read -r` to avoid triggering broad expansion permissions.

## 0.11.0

- Scope temporary sentinels to the Claude session ID so concurrent sessions cannot overwrite each other’s state.
- Move skill contracts from `.claude/state` into the project’s `.temp/state` directory and audit temporary sentinels for missing session suffixes.

## 0.10.9

- Move the plugin directory to `plugins/cc_research` while retaining the `research:` command namespace.

## 0.10.8

- Require Kaggle notebooks to both optimize the competition metric and teach the workflow top-to-bottom; add an executable check that repairs bare Markdown heading spacers.

## 0.10.7

- Run Codemap index builds through the foreground CLI instead of invoking the slash-only scan skill, which could not be dispatched through the Skill tool.

## 0.10.6

- Load shared documents through shell reads rather than the host Read tool where the latter could not resolve the plugin’s shared-file path.

## 0.10.5

- Compose the existing Kaggle workflow from selected foundation, EDA, training, inference and submission contracts; validate the sections required by full, EDA-only and inference-only modes.
- Require notebook steps to fail promptly on errors and reject mutually exclusive EDA-only and inference-only selections before generation.

## 0.10.4

- Harden Research helpers and workflows: constrain Docker verification commands, make run discovery resilient to concurrent deletion, support detached Git states, and align quality-gate confidence thresholds.

## 0.10.3

- Add consistent `--help` and argument parsing to Research command-line helpers through the shared argparse migration.

## 0.10.2

- Change the declared plugin license from MIT to Apache-2.0 and synchronize the README’s displayed version.

## 0.10.1

- Move judge J3 prompt templates into a shared file, gate the Codex adversarial pass by program complexity, and mark the data-steward agent manual-only.

## 0.10.0

- Add per-skill compaction contracts to Research’s phased workflows so progress, decisions, and next steps survive automatic context compaction.
- Save contract state at workflow boundaries and clear it when the task completes; the first boundary remains the earliest point at which skill-specific context can be preserved.

## 0.9.5

- Wire the Docker sandbox runner into research metric-computation modes; it had been tested but was not used by the workflow.
- Replace unreachable synchronous-agent polling with post-return artifact checks; missing or empty expected artifacts produce timeout markers and partial-result handling.

## 0.9.4

- Let research runs honor `program.md` iteration limits up to 50 and source fortify metric/guard commands from experiment state.
- Normalize program paths and fail closed when Git metric state cannot be verified.

## 0.9.3

- Recompute variables lost between shell blocks across fortify, Kaggle, judge, and retro, restoring correct run paths, selected modes, output filenames, and specialist dispatch.

## 0.9.2

- Re-derive topic arguments before unknown-flag and `plan` mode routing, and rebuild the commit-sentinel path before cleanup.
- Cache local-role descriptions at SessionStart; reroute unavailable roles through semantic matching, using embeddings when configured and API selection otherwise before general-purpose fallback.

## 0.9.1

- Detect Foundry in marketplace-independent cache paths and the source tree instead of searching for plugin names among marketplace directories.

## 0.9.0

- Share Kaggle style rules across notebook modes, keep configuration next to the cells that consume it, and support frozen packages for offline kernels.
- Require competitor-notebook context scans and make source-package extraction an explicit post-validation offer.
- Skip the architect review spawn for narrow judge scopes while marking the methodology rating directly.

## 0.8.0

- Add Research Codemap integration with automatic, strict, and disabled modes, plus shared context and gate contracts for run and paper verification.
- Make Codemap index availability determine whether automatic mode injects blast-radius context.

## 0.7.4

- Extract repeated Git slug generation into a Research helper and fix agent-router handoffs to preserve agent descriptions.

## 0.7.3

- Fix Research agent XML-style instruction delimiters so scientist and data-steward sections are interpreted as intended.

## 0.7.2

- Remove comments that merely restated code across Research agent and skill files.

## 0.7.1

- Remove invalid agent frontmatter from reference sidecars and replace a personal Kaggle example with user-neutral wording.

## 0.7.0

- Add `/research:kaggle` to generate competition notebooks as Jupytext scripts, with full, EDA-only, and inference-only modes and modality-aware data exploration.
- Add an offline-setup path for inference notebooks and shared unsupported-flag handling across research workflows.
- Route broad topic searches to web search and reserve the scientist agent for deep analysis of one paper.

## 0.6.9

- Reuse Research’s run-directory and health-monitor helpers, and fail explicitly when the shared plugin path cannot be resolved.

## 0.6.8

- Move Colab setup and GPU-backed metric verification into a dedicated run mode.
- Move the plan overwrite guard ahead of advisor results and combine related decisions into one question.
- Add agent resolution and calibration guidance to fortify.

## 0.6.7

- Repair Research skill parsing and references during the shared executable-output routing update.

## 0.6.6

- Add fail-fast checks, JSONL sanitization, and stronger Codex detection across Research workflows.
- Document reproducibility and concurrent-storage risks in the research agent patterns.

## 0.6.5

- Persist fortify, judge and topic paths across separate shell calls; distinguish verification sentinels by branch and date so concurrent work does not reuse the wrong state.
- Extract run metric-computation and resume modes into loadable files, and tighten the scientist’s plugin-prefixed agent references.

## 0.6.4

- Update Research references to the current Foundry setup section after the setup workflow was consolidated.

## 0.6.3

- Validate sweep output containment with a shared helper, and correct Docker absolute-path checks and mount spelling for Windows paths.

## 0.6.2

- Fix the judge’s specialist prompt to use resolvable program and run paths.

## 0.6.1

- Add `find_run_id.py` and `read_state_field.py` to replace inline JSON extraction, preventing run-ID injection and correcting fortify state lookup.

## 0.6.0

- Replace Research shell helpers with cross-platform Python equivalents and extract patient-split verification from inline skill code.

## 0.5.2

- Extract effect-size computation into a tested Python helper and move topic planning and team flows into mode files.

## 0.5.1

- Promote judge findings about optimizing a proxy at the expense of the real objective to blocking severity; skipping validation cannot produce an APPROVED outcome.
- Validate sweep output paths and load explicitly supplied hypothesis files. Harden run-directory, health-monitor and Docker helpers so invalid inputs fail before work starts.

## 0.5.0

- Move Research shell business logic into typed, tested Python helpers; keep skill instructions focused on workflow decisions.
- Add a scientist ML-concepts reference specialization for machine-learning research tasks.

## 0.4.3

- Add helpers for run-directory creation, shared-path resolution, and health-monitor startup; restore the documented flat run-directory shape.

## 0.4.2

- Make Research run, retro, and fortify report paths anti-overwrite by selecting the next unused suffix; remove the obsolete retro health-monitor sentinel.

## 0.4.1

- Strengthen fortify’s metric sign and coupled-component checks, judge’s proxy-metric and no-op detection, and retro’s threshold and timeout analysis.
- Use a consistent `python` command for Research Python helpers.

## 0.4.0

- Store research reports under `.reports/research/` and add YAML metadata to report templates.
- Normalize report frontmatter and shared output conventions across Research workflows.

## 0.3.8

- Fix research audit findings: remove an agent-name collision, repair fallback paths and allowed tools, and mark optional cross-plugin references explicitly.
- Condense Research instruction files.

## 0.3.7

- Move plan's unsupported-flag check before input processing and use an interactive goal choice after file profiling; resolve sweep shared paths before its first step.

## 0.3.6

- Fix shared-path resolution, duplicated judge execution, and stale shell-variable references across plan, judge, sweep, run, and verify.
- Remove the redundant polling step from the synchronous verify agent call.
- Ask before silently ignoring unsupported skill flags.

## 0.3.5

- Add paper-verification cutoff constants and refinement-pass reporting, plus run health-monitor checkpoints.

## 0.3.4

- Add agent routing through an exact installed role, optional API-assisted local-role selection, and a general-purpose fallback when the preferred agent is unavailable.
- Require a follow-up skill selected through a quality-gate question to execute in the same turn.

## 0.3.3

- Remove the judge committee mode and create all review checkpoints before dispatching agents.
- Make fortify handle zero-valued baseline metrics and read the judge verdict from its artifact instead of inferring success from a rating.
- Use file-based review handoffs for plan specialists.

## 0.3.2

- Decline nonresearch scientist inputs without returning partial findings, and forward the sweep’s `--architect` option into the run workflow.
- Remove redundant Notes headings while retaining workflow notes.

## 0.3.1

- Add the topic workflow’s standalone agent-resolution fallback and explicit follow-up question; make the planning workflow’s `--team` path a named task-tracked phase.

## 0.3.0

- Share agent-resolution fallback guidance across Research skills instead of duplicating it.
- Add command timeouts and repair paths, directory cleanup, and metric-check behavior across run, plan, judge, fortify, retro, and topic workflows.

## 0.2.0

- Add `research:fortify` for ablation studies, `research:retro` for post-run statistical review, and `research:verify` for paper-to-code fidelity checks.
- Split data-steward and run guidance into mode-loaded sidecars, reducing always-loaded instruction size while retaining specialized details.
- Add the research MkDocs site and GitHub Pages workflow.

## 0.1.0

- Create the standalone Research plugin with scientist and data-steward agents and the `topic`, `plan`, `judge`, `run`, and `sweep` skills.
- Add skill metadata, team/advisory modes, and resume handling; migrate research run constants and shared quality guidance into the new plugin structure.
- Make research commands use their namespaced plugin invocations and document standalone installation with graceful general-purpose agent fallbacks.
- Move the run protocol into the plugin and standardize research report paths and plugin-prefixed agent references.
