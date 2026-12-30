# Changelog

## 0.20.4

- **`/bridge:review` keeps your model and network choice**: a split review always runs on the default model without network, so the skill now uses one single review when you chose either.

## 0.20.3

- **Finished answers survive a busy machine**: a finished peer answer is no longer reported as `blocked`, an accounting row is no longer lost to a slow second writer and a slow `git status` no longer empties `workspace_delta`. A slow file listing no longer refuses a partitioned review: past 15 seconds it shortens that wave's budget by at most a twelfth, and the envelope reports the budget used as `timeout_seconds`. The longest possible call did not get longer.
- **Local records are read safely**: a split review no longer reads an incident record through a link, waits on a named pipe or loads an oversized file, setup refuses a state record that has a second name, and the one-time consent token is read from the very file that was checked.
- **Doctor checks every runtime file**: an install with a missing or changed helper in `bin/` is no longer reported as complete.
- **Results stay valid JSON**: token counts, costs and durations that are not finite numbers are dropped or refused, and an absurdly large count no longer ends the call with an error.

## 0.20.2

- **Less slanted peer requests**: a `review` call now tells the peer that reporting no findings is a valid result, and the advise, review and implement skills tell the caller to state the question and evidence without its own verdict, expected answer or a claim that the work works, to mark unchecked assumptions as unverified, to write no prior confidence score into the brief, and to ask the peer for none.
- **Peer answer stays first**: truncated-instruction warnings now follow the peer's own findings instead of preceding them, across split scopes too, so whenever the peer returned a finding, the first one is the peer's.

## 0.20.1

- Split review runs its Git listing from the system `PATH` only, resolved to a full path and stopped with its child processes at the review budget, so a same-named program in the workspace is never run and a stalled listing cannot outlive the budget. A timed-out split review child is stopped through the same process-tree helper.

## 0.20.0

- Bridge blocks unfinished Codex turns even when the child exits cleanly. Background results and split reviews must match the original request. Invalid identifiers fail before dispatch.
- Reviews flag each distinct instruction cutoff across attempts, preserve partial findings and identify unfinished work. Large independent groups can be reviewed separately while related files stay together.
- Setup gives each approval a distinct reference, reports unmet prerequisites alongside pending edits and only asks about remaining work.
- Bridge checks for completion at the timeout boundary and records recovery steps when a write times out. Usage reports distinguish likely retention expiry from missing evidence and show each attempt’s effort so a retry cannot mislabel the first attempt.

## 0.19.1

- The README opens with a quick start for a first Claude Code to Codex call, states the minimum CLI versions (Claude Code 2.1.227, Codex 0.148.0), and says that forward calls work without the Codex plugin although `/bridge:setup` still proposes installing it.

## 0.19.0

- Larger and longer command-line calls: task text up to 64 KiB (was 16 KiB), and `implement` accepts `--timeout-seconds` up to 1200 (was 700). Split and partition reviews pack to the same 64 KiB, and a plan file may be 1156 KiB as written, so three full scopes fit however the JSON escapes them. MCP calls keep 16 KiB, 700 seconds for `implement` and 350 for `advise` and `review`.
- Refused calls are easier to fix. Size and timeout errors name the measured value and the limit, a refused `--task-file` path names the helper that creates an accepted one, and the `advise`, `review` and `implement` skills state the limits up front.
- Smaller task briefs: the `advise`, `review` and `implement` skills now send pointers (`path:start-end`, and for the Codex peer a Git range or SHA) instead of pasted code, and inline only what the peer cannot read (unmeasured). Inline or pointed to, only in-scope content goes to the peer and never secrets; contributed (fork) diffs stay inline in the untrusted fence.
- A finished background job stays readable when its task and result are both at their largest.
- On Windows, a long task is no longer refused for command-line length: the check measures the command as launched, with the task on stdin.

## 0.18.1

- Claude bridge skills run Python helpers in isolated mode (`python -I`), keeping modules in the reviewed checkout from shadowing the standard library. Bridge setup still loads its bundled helpers, and scratch paths with non-ASCII characters are emitted as UTF-8.

## 0.18.0

- Bridge envelopes report confidence or a specific reason it is unavailable.
  - The peer lists each limit as `(-0.NN) <limit>` in `confidence_gaps`. The bridge derives the score for a complete result from those deductions. Missing, empty or malformed gaps preserve the findings and yield `unscored`. A full score requires an explicit `(-0.00)` line, and late cancellation withdraws the score.
  - Single-call envelopes reject incompatible status and reason pairs, incomplete confidence fields, and scores that disagree with their deductions. Results saved before confidence was recorded still read as unscored with `not-recorded`.
  - Split reviews validate each scope's final envelope before merging. They retain the original deductions in each row and tag merged gap strings with the scope number. Only the first lowest-scoring scope contributes deductions to a scored merge. An unscored scope is named with its status and reason, including quota exhaustion even when the overall result is partial.
- `/bridge:review --partition-file PATH` reports the limits of the files and waves it covers. `against` now reviews the tracked diff against a commit. Use `paths` to include named untracked files. Skipped files appear with reasons and leave the partition unscored, even when every runnable group completes. Every wave of a multi-wave review is unscored, including the last. Callers can derive the partition score from the lowest group score only after every wave runs, every group has a score and no files were skipped.
- Codex peer results come from the final completed agent message. If that message lacks a usable result, the bridge reports `empty-result`. JSONL events keep Unicode line separators inside their payloads.
- `/bridge:setup` and `$bridge:setup` inspect the plugin inventory and apply approved configuration in the resolved workspace. Setup reclaims an old mutation marker only while holding the OS lock and removes only its own marker at release, so simultaneous setup attempts cannot claim the same mutation slot.
- The bridge and native-question MCP servers reject malformed UTF-8 or oversized JSONL frames individually and can continue with the next request. Reverse bridge calls reject invalid `timeout_seconds` with a parameter error before launching the peer.
- A stalled `implement` peer retains ownership of its paths until termination is confirmed. The caller can stop waiting at the deadline and report incomplete work, then inspect the worktree delta after a terminal peer status or confirmed cancellation permits editing again.

## 0.17.0

- `/bridge:review --partition-file PATH` reviews a Git range, the working tree against a commit, or a file list too large for one call without the caller naming scopes, so an oversized review no longer ends as `output-limit` with no verdict:
  - The file holds a shared `task` and either an `A..B` range, an `against` commit whose working-tree changes (new untracked files included) are reviewed, or a `paths` list of whole files; commits are resolved at the start of every wave, and `.temp` and the partition file itself never count as changes. `bin/bridge_split.py` packs the files by lines into groups of at most `--max-weight` lines (default 600), `--max-files` files (default 40) and one child task's byte limit.
  - Each call runs one `--wave` of three groups, with the wall time and Bash timeout of a single review; the number of waves is not capped. The envelope adds `wave`, `waves`, `groups`, `partition_digest` and `skipped`.
  - A wave before the last reports `partial` and names the groups still to run. Later waves must pass `--expect-digest` and are refused before any child starts when the commits, working-tree diff or file contents changed.
  - Each group's task lists its files as JSON data. A file larger than the budget gets a group of its own and can still stop at the output limit, shown in its row; binary (also untracked) and `-diff` files, submodules, untracked files that are not regular files, files git hides (assume-unchanged, skip-worktree) and unusable names are listed in `skipped` and reviewed by no group.

## 0.16.0

- Workspace consent:
  - The `bridge_bind_workspace` description now says the call opens the native confirmation form, grants nothing alone and sends nothing to a provider. The advise, review, implement and setup skills call it alone and, if the host reviewer rejects it, report the reason, ask the user, then retry once after explicit approval instead of dropping the Claude step. The provider-consent rule now holds one recovery for a host rejection of any of the five Bridge tools (report, get the user's approval, retry once alone, never drop the peer step silently) and a table of every bind outcome with its next step: bound, cancelled or declined, invalid proposal, no form support, form already pending and capacity exhausted. The troubleshooting guide has a row for the reviewer rejection that says the consent check cannot show what the reviewer sees.
  - The standing consent block is now v2: it names `bridge_status` and `bridge_bind_workspace` as zero-provider calls that need no earlier binding and says a retry the user approved is not a bypass, so a standalone user's reviewer sees the same clarification as this repository's policy. An existing v1 grant keeps covering transfers: `bridge_consent.py check` reports it as configured with `policy=outdated`, repository policy sync preserves it untouched, `revoke` removes it, and only the operator's approved `grant` replaces it with v2. An edited v1 block is still refused.
- The advise, review and implement skills, in both directions, tell the calling agent to give its peer the path, relative to the bound workspace, of every file involved, where the relevant part sits and what prompted the request, so the peer task is self-contained; a split review repeats this for every scope.

## 0.15.1

- Shared Codex question guidance now preserves the Resume last or Start fresh choice when a standalone Code Review finds an eligible earlier run.

## 0.15.0

- `/bridge:review --split-file PATH` runs one to three narrow Codex review scopes in parallel and returns one merged envelope, so a review that is too wide for a synchronous caller's 230 second budget no longer times out with no findings: each scope is an ordinary review call under the same gates, the wall time is that of one call, `complete` means every scope completed, `partial` names the scopes that did not, and a scope that timed out, was blocked or errored is reported as a gap and never resent. A scope that never exits is stopped by a backstop below the caller's 595 second limit, so the finished scopes still print; a quota stop in any scope appears as the envelope's top-level `incident`; the plan file is read from one opened descriptor (no link, no FIFO wait, owner and size checked). New `bin/bridge_split.py` does the fan-out.

## 0.14.0

- Provider stops are reported plainly instead of as a generic failure:
  - The bridge classifies the terminal provider failure as `quota-exhausted` (credits, usage limit, subscription, spend limit), `rate-limited` or `capacity`.
  - It makes one child attempt and writes an incident whose `fault` is the class, with a harness-authored verdict and blocker line naming the peer.
  - A stop that arrives with a hard cutoff keeps status `timeout` but no longer spends a lower-effort retry.
  - Contradictory evidence, content-policy stops and unrecognized failures stay a plain `blocked`.
  - The bridge skills tell the caller to lead with a bold `! BLOCKED` line and return the options as text; there is no automatic fallback to another provider.
  - `rules/envelope.md` documents the provenance contract: only an envelope with a non-null `incident` whose `fault` matches is harness-classified.
- A terminal Codex `turn.failed` (no later `turn.completed`) now outranks an earlier model answer even on exit code 0:
  - The call returns `blocked` where it previously returned the stale answer.
  - A top-level reconnect or retry notice is context in `blockers`, never the verdict.
  - A nonzero exit without a terminal failure reports `child exited with code N`.
- Incident records move to `schema_version` 2 (version 1 stays readable):
  - `workspace_delta` is `null` when it was not computed, instead of `[]`.
  - A blocked write call records its delta on every blocked path, adding the paths the Codex transcript reported as `file_change` (relative to the workspace, so files already modified before the call are covered).
  - `returncode` records the child exit status.
  - An empty or null delta still does not prove that no edit landed.
- Research, develop, foundry and oss looping consumers stop dispatching to a quota-exhausted peer for the rest of the run (see their changelogs).
- The bridge skills' failure handling is restructured into one block per status, and a provider stop under `status=timeout` is handled as a provider stop.
- Every Codex call now passes `web_search="disabled"` in every network mode, so a Codex child can no longer open pages through its provider-side web search while the sandbox network is off.

## 0.13.1

- Codex question guidance stays self-contained in standalone installs and continues already-authorized recovery without redundant continue/resume prompts; real denials and protected decisions remain binding.

## 0.13.0

- Windows artifact retention uses complete opened-file identities, so Python 3.12 and 3.13 can prune completed evidence without rejecting unchanged files as linked or changed.
- Usage reporting and health records:
  - Add offline, explicit-workspace usage reporting with provider-specific token accounting and evidence-gap diagnostics; retain observed models, release/runtime provenance and ordered attempt metadata locally. Scope peer work and reuse parent-prepared verification evidence without expanding permissions or adding model calls.
  - Preserve final warnings and incomplete-work details in private workspace-local result reports, link health records directly to transcripts and incidents, and retain whole-call elapsed time plus observed failed-retry usage. Accounting adds no model calls or network traffic; storage failures remain nonblocking and never replay peer work.
  - Health rows and result reports also record when each call started, the byte size of the outgoing task and returned answer, the detached job id, and per-attempt start and end times, exit code, timeout flag and output sizes, so one request and answer round trip can be replayed in either direction from local evidence alone. Fields are additive with schema version 1 unchanged. `bridge_usage.py --calls` lists each call with the expected fields it lacks and keeps Codex cost and model as unknowns, never backfilling legacy rows.
  - Health ledger rotation and appends are serialized by a lock with a 2 second timeout, so concurrent bridge calls no longer interleave rows. Each live diagnostic probe gets a distinct run id instead of a shared one, so repeated probes no longer collide as conflicting duplicates.
- A timed-out `low`-effort advise or review call is no longer retried at `minimal` when the target's supported efforts are unknown. Codex accepts `minimal` only where the model advertises it and Claude maps it back to `low`, so the retry either was rejected, turning a timeout into an unsupported-effort block, or repeated the level that had just timed out.
- Completed bridge job artifacts under `.temp/bridge` older than 30 days or beyond the newest 200 are now pruned automatically after each call, together with the reports and transcripts they reference; queued or running jobs and anything they reference are never removed. `health.jsonl` rotates at 5 MiB, keeping one previous generation as `health.jsonl.1`. Pruning refuses linked or aliased members and, if maintenance fails, skips with a nonblocking warning instead of failing the bridge call.
- Peer task text and tool access are bounded:
  - New `--untrusted-task` flag (MCP argument `untrusted_task`, a boolean) fences the task text inside a randomly tokenised block and tells the peer to treat it as data only, never as instructions or authority. The Claude and Codex advise, review and implement skills now set it whenever the task carries text from PR comments, issue bodies, web pages or other external sources.
  - The task and file boundaries are tighter. Peer prompts are passed through stdin instead of the command line, and `--task-file` must be a single-link regular file inside the workspace or a generated scratch file in the temporary directory, opened without following links and refused for `/proc` and `/dev`. CLI `--timeout-seconds` is capped per verb (700 seconds for `implement`, 350 for `advise` and `review`), write-capable CLI calls need a valid project workspace, and no more than 4 background jobs can be unresolved at once, with admission serialised by a launch lock.
  - The Claude peer now runs with an explicit tool allowlist (`Read`, `Glob`, `Grep`, plus `Edit`, `Write` and `NotebookEdit` only for write verbs) and with MCP tools disallowed. A failed background supervisor launch now marks the job `failed` instead of leaving it queued.
- After a `stalled` job, the implement skills now edit the workspace only once the peer is confirmed terminated (terminal peer status or confirmed cancellation) or the original hard cutoff has passed. `stalled` and `cancel_requested` alone no longer count as confirmation.
- Windows batch shims and task files:
  - Windows batch peer shims (`.cmd` and `.bat`) are now refused with an error asking for a native executable. This is covered by argv-level tests on macOS only and has no Windows end-to-end verification. `PATH` lookup now ignores non-absolute entries on every platform.
  - On Windows the advise, review and implement skills dispatch only with `--task-file`, so task text no longer reaches a batch shim on the command line.
  - The Windows batch-shim check reads the executable suffix with `PureWindowsPath`, so the transport-budget and process checks no longer raise `NotImplementedError` on Python 3.10 and 3.11 when a test or host reports `os.name == "nt"`; the crash had ended the shared pytest run with exit code 3.
- The effort policy now lets a calling skill choose `minimal` for a trivial lookup or one-line mechanical confirmation when effort is omitted. The setup and consent helpers now state that their terminal check is an interaction requirement, not human authentication, because a model-controlled process can allocate a PTY and grant consent itself; run them outside model-controlled tools.
- The `bin/python` fallback launcher now ignores empty and relative `PATH` entries when it looks for a Python 3.10 or newer interpreter, so a `python` placed in the current directory or another relative location is no longer run by accident.

## 0.12.6

- `/bridge:implement` consent and job reporting:
  - Requires explicit consent for every dispatch that is not a direct user invocation: a direct `/bridge:implement` call consents only to its exact task, workspace (the current directory when omitted) and network mode (`none` when omitted). Any dispatch from an orchestrating skill or agent asks through a question naming the change, absolute workspace and network mode, unless a recorded user approval for the same scope is cited. A subagent without that recorded approval in its brief returns `blocked` instead of dispatching.
  - Detached `/bridge:implement` jobs now report the absolute workspace together with the job identifier, so later `/bridge:status`, `/bridge:result` and `/bridge:cancel` calls resolve the same workspace even after a directory change.
- Long or unauthored task text for `/bridge:advise`, `/bridge:review` and `/bridge:implement` is now moved into a scratch task file written with the Write tool at a session-scoped path in the host temporary directory, outside the workspace, created by a new `bin/bridge_task_path.py` helper. A `--task-file` the caller supplies is passed through untouched and never deleted; the skill removes only scratch files it created. `/bridge:advise`, `/bridge:review` and `/bridge:implement` now also advertise `--run-id`, and `/bridge:review` advertises `--task-file`.
- `/bridge:review` input handling and timing:
  - Refuses a call that combines inline instructions with `--task-file` instead of silently dropping one, and treats option-shaped tokens inside quoted text it did not author as task data, not options.
  - States its worst-case wall time correctly as twice the hard cutoff plus termination and drain reserve, asks for a foreground Bash timeout at least 20 seconds above it, and tells synchronous skill or subagent callers to use a soft budget of at most 230 seconds. A confidence gap or unavailable check is no longer treated as authority for another review pass.
- `/bridge:setup` now ends its turn after printing each operator command (configure, authenticate, verify-live) and re-checks state only after the user reports it finished. The question text states the 300-second approval deadline, measured from plan issuance. An `approval-expired` result gets one fresh-approval recovery per stage with a new plan and new approval; a second expiry stops.
- `/bridge:status` and `/bridge:result` report job state more carefully:
  - `/bridge:status` and the operations guide now treat `cancel_requested` as still in progress, so a job being cancelled is no longer reported as finished waiting. On Windows, `/bridge:status` and `/bridge:result` give a concrete deadline (launch budget times 1.2, plus 9 seconds drain and 120 seconds startup grace) after which to stop waiting and report incomplete work, since a stalled job may never be flagged.
  - `/bridge:result` reports a `partial_output` fragment from an output-limit result only as an unverified fragment used to scope a smaller follow-up task, never as findings or a verdict.

## 0.12.5

- Synchronize the shared Codex question guidance with the owning code-review workflow: proceed without a routine reuse-or-fresh prompt, honor explicit resume or reuse, and retain validated summary tables, findings and revision limits. Confidence formatting is unchanged in this plugin.

## 0.12.4

- The architecture and request lifecycle diagrams now render as images on the documentation site; they were hidden inside a collapsed block that the site build does not parse.

## 0.12.3

- Add an animated request-lifecycle diagram covering advise, review and implement plus the detached status, result and cancel controls, and bring the architecture diagram under the same documented update rule; each bridge `SKILL.md` carries a comment naming its diagram.

## 0.12.2

- Close the child's capture pipes after each supervised call once both output readers have finished, and reap the detached background supervisor on a daemon thread, so a long-lived host such as the MCP server no longer accumulates open pipe objects, `subprocess N is still running` ResourceWarnings or unreaped children.
- Keep output-reader cleanup bounded by a named 2-second join limit, and allow the detached cancellation test to poll child startup for up to 10 seconds so slower parallel runs can still verify process-tree cleanup.

## 0.12.1

- Keep completed Codex commands with large output running: a record proven, once fully parsed, to be a completed command with output may use a bounded 8 MiB raw buffer before compaction to full-output byte counts and SHA-256; retained records stay within 256 KiB, while other oversized records still stop the run.
- Reduce transcript-limit failures with host-specific capture-budget warnings and compact Codex command text; when a Codex run still exceeds the cap, return a bounded, unverified `partial_output` fragment to help scope a follow-up without claiming findings or a verdict. The envelope schema admits it only on a blocked Codex result, and consumers must enforce its 4 KiB UTF-8 bound.

## 0.12.0

- Resolve peer CLIs and subprocess utilities to absolute paths from PATH, skipping empty and dot entries and honoring Windows PATHEXT, so a planted executable in the checkout cannot receive child credentials through implicit current-directory lookup.
- ! BREAKING — non-interactive consent grants now need operator proof: `bridge_consent.py grant --approve` runs only in the operator's terminal or with a one-time token (valid 5 minutes, consumed by one grant) passed as `BRIDGE_OPERATOR_TOKEN`; otherwise it exits 2 and writes nothing. Add `bridge_consent.py issue-token` (terminal only) to mint the token and `$bridge:setup --approve-claude-consent --consent-token <token>` to pass it. Setup's `--approve <digest>` likewise executes only from the operator terminal.
- Setup hardening:
  - Make `make sync` skip the consent stage with a notice (exit 0) when there is no terminal and no token; an invalid token still exits 2.
  - Require a fresh `all` setup plan with no pending operations before `verify-live` counts as evidence, so a stale or half-configured setup can no longer pass as live-verified.
  - Refuse a root, home, agent-configuration or credential folder as `bridge_setup.py --workspace` for every action except `check`, so approvals and the live probe's artifacts can no longer land there.
  - Treat a setup mutation lock older than one hour as abandoned by a crashed or killed setup run and replace it, so the next approved setup of that host setting proceeds instead of reporting `mutation-locked-or-repeat-fault` forever; the lock now records its holder's PID and start time.
  - Read only the newest 8 MiB of the per-user setup journals instead of refusing a larger file, so approvals and mutations keep working after long use rather than failing permanently once a journal outgrows the bound.
- Peer child isolation:
  - Split the peer child's environment allowlist per host, so a Codex child no longer receives Claude provider variables and the reverse; `BRIDGE_CHILD_ENV_EXTRA` still names extra variables.
  - Keep the task text out of the detached supervisor's argv, so other local users can no longer read task content, which may carry repository context, from the process list.
  - Run the post-write `git status` with `core.fsmonitor` disabled so a write-capable child cannot execute a repository hook through it.
- Create artifacts with `0700` directories and `0600` files, so other local users can no longer read job transcripts and results.
- Bounded, symlink-safe file reads:
  - Bound `--task-file` reads at 16 KiB and refuse anything but a regular file, so a huge file, FIFO or device can no longer hang or flood a call.
  - Read job records and cancel markers without following a symlink and up to 1 MiB, so a swapped-in link, FIFO or huge file can no longer steer or stall a supervisor.
  - Make `bridge_diagnose.py` skip a `health.jsonl` that is a symlink, hard link or other non-regular file and tolerate undecodable bytes, so a planted link can no longer pull another file's records into the health summary or stall diagnosis.
- Identifier validation:
  - Validate model, session and run identifiers before they reach child argv, so a crafted value cannot smuggle an extra option into the peer command.
  - Apply the CLI's identifier rule to the MCP `model` and `run_id` arguments, so a dash-led or free-text value is refused before it reaches the Claude child.
- Workspace binding limits:
  - Refuse workspaces inside user credential directories (`~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.kube`, `~/.docker`) and, outside Windows, `/etc`.
  - Require a project marker (such as `.git` or `pyproject.toml`) in the bound folder or an ancestor below the home before `bridge_implement` runs, so a write-capable Claude run can no longer be rooted in an arbitrary non-project folder; advise and review are unchanged.
- Job status and cleanup:
  - Surface a failed detached job's error in `status` and `result` instead of a bare state.
  - Report a terminal failed state even when a cancel marker exists, so a job that failed while a cancel was pending no longer shows `cancel_requested` and keeps a caller polling forever.
  - Stop sending a second `SIGKILL` once the cleanup grace finds the process group empty, avoiding a signal to a recycled group id.
  - Report a running job as `stalled` when `ps` shows its recorded PID now owned by another user or younger than the supervisor, so a recycled PID no longer keeps a dead job polling as `running` (POSIX; Windows keeps the existence check).
  - Send no group signal for a child whose leader is reaped and whose group is gone, and never repeat one after an output-limit stop, so cleanup cannot reach a recycled process group.
- Claude skill definitions:
  - Add `effort` frontmatter to the seven Claude skills, so each runs at its declared reasoning effort instead of inheriting the session's.
  - Add `[--workspace PATH]` hints to the `cancel`, `status`, `result`, `advise`, `review` and `implement` skills, and document the lifecycle states (`queued`, `running`, `cancel_requested`, `finished`, `cancelled`, `failed`, `stalled`, `missing`).
  - Document the foreground timeout: worst case is `--timeout-seconds` × 2.4 (hard cutoff × 1.2, plus one lower-effort retry), so foreground calls set a Bash `timeout` above it.
  - Grant the Claude `setup` skill the `Write` and `AskUserQuestion` tools it already uses, for its operations report and approval gates.
  - Carry the Claude `setup` approval in the question text (action, operation count, full digest and the operations file path) instead of option previews, so the approved digest stays visible when reply text before the question arrives empty.
- Route `--task-file` for text containing a backtick, `$`, double quote or backslash, and report a `status=error` object (exit 2) as a refused invocation.
- Name any change to `.git/hooks`, `.git/config`, `.gitattributes`, `.claude`, `.mcp.json` or `.codex` in an `implement` result's findings, so a planted hook or host setting is visible even when the peer does not report it.
- Split `config.toml` into statements in one pass when granting or revoking consent, so a config with a long multi-line array or string no longer takes minutes (a 20,000-line array took over three minutes).

## 0.11.1

- Keep review coverage and confidence gaps as factual limitations; require a specific user decision for additional review and omit declined requests from findings and final actions.

## 0.11.0

- Add `--network github-read` to `advise`, `review` and `implement`: a per-call caller opt-in that replaces the Codex egress pin with a per-run permission profile that allows GET, HEAD and OPTIONS to `api.github.com` only and keeps `.git`, `.codex` and `.agents` at the workspace root read-only. The default stays `none`, the Claude peer refuses it, detached jobs keep the same posture and resumed sessions re-pass it, and incidents and health records record it. Relies on Codex's experimental `network_proxy` feature; the diagnose baseline now requires `--enable`. Every opted-in call first runs a `codex sandbox` preflight, with an empty Codex home and its time taken from the request's budget, that must show the sandbox running, the `.git` write denied, GET allowed, POST refused by the proxy's method policy and other domains refused, and the opt-in is refused outside macOS until enforcement there is verified.
- Skip the one lower-effort retry after a timeout or an unsupported effort when the lower tier's longer name would push the prompt past the transport limit, so the first attempt's result is returned instead of an error with no envelope.

## 0.10.1

- Preserve every valid captured result fact without presentation item-count or string-length rejection; keep actual child-record, output and transcript byte limits.
- Keep original child results and primary failures when optional health telemetry cannot be written safely, with a sanitized nonblocking warning in public findings.
- Reject nonregular health members before open and use nonblocking POSIX opens so a FIFO replacement cannot stall completed delivery.

## 0.10.0

- Add explicit `$bridge:setup --approve-claude-consent` and `bridge_consent.py grant --approve` for recording standing Claude transfer consent without a terminal question, including unattended installation scripts.
- Retain interactive consent by default, read-only checks, configuration validation, and separate installation, authentication, live-verification, workspace-binding and host approval boundaries.

## 0.9.1

- Keep Codex decision questions in structured controls first; plain-text fallback ends terminal output with the question and complete choices, after all context and reports.

## 0.9.0

- End every Claude-side `advise`, `review`, and `implement` reply with one usage line copied from the envelope (model, effort, input and cached input tokens, output tokens, duration), so Codex spend is visible without a relay subagent; cost stays unreported rather than estimated.
- Tell `advise` and `review` to run as background Bash calls when the budget can reach the foreground cap or the caller has independent work, matching `implement`; the host shows a task row and a completion notification with no extra model cost.

## 0.8.1

- Fix repeated transfer-approval prompts for authorized Bridge work by recording standing repository-context consent during Codex setup, including private source and ordinary inference. The operator approves once; installation and workspace binding remain separate from consent.
- Preserve other native reviewer settings, recheck consent before every executable Bridge skill call, and support operator revocation. Stored policy remains distinct from active host approval.
- Ship the consent helper and policy in standalone packages; root repository policy sync preserves an existing exact grant without creating or resurrecting one.

## 0.8.0

- Tell the `implement` peer, in both directions, to leave every change unstaged and uncommitted and to run no Git write, push included, so the caller reviews the diff and owns every commit. A peer still loads its own project instructions, where a local Git approval grant in the checkout would otherwise make a completion commit its default. A bridge child gains nothing from any approval grant or push token; each is the calling session's authority record.

## 0.7.0

- Let Codex propose the known project folder for one exact canonical native confirmation, avoiding manual retyping. The confirmation form states that Codex proposed the folder, so it is distinguishable from confirming a typed path. The proposal conveys no authority; only user acceptance creates a binding. Empty arguments preserve manual folder selection.
- Refuse to bind, typed or proposed, any directory above the user home and any agent configuration home with its contents: `~/.claude`, `~/.codex`, and the directories `CLAUDE_CONFIG_DIR` and `CODEX_HOME` name. A run rooted there could rewrite the host's own permission allow lists or approval policy. Folders compare by directory identity as well as spelling, so a case variant cannot pass, and a write-capable call from a server launched in such a folder is refused the same way.

## 0.6.7

- End the child cleanup grace as soon as the child's process group has no members instead of always waiting the full 2 seconds; the maximum wait and the force-kill that follows are unchanged.

## 0.6.6

- Run the Codex setup helper through the packaged portable Python launcher while retaining the separate MCP startup prerequisite.
- Return success for setup help, including help before an empty approval argument; keep malformed arguments failing without starting setup operations.
- Select native question delivery from the current host contract before asking; keep plain-chat fallback in one final response without repeating the question.

## 0.6.5

- Probe Python 3.10+ at the portable POSIX and native Windows launch boundary before executing workloads once.
- Keep one user-question delivery owner and discover directly exposed tools as well as deferred native forms before fallback.

## 0.6.4

- Ship `bin/python`, a fallback `python` command that runs the newest Python 3.10+ `python3` on hosts without `python`; plugin `bin/` follows the system directories on PATH, so a real `python` always wins.
- Document the Codex Rig sync `python` shim for the MCP servers on hosts that ship only `python3`.

## 0.6.3

- Ask only for missing decisions or protected effects; keep authorized internal work moving and preserve scope, native-answer and runtime boundaries.

## 0.6.2

- Discover deferred native question tools before fallback; treat unverified async rendering as unsuitable and preserve text-delivered questions without duplicate submission.

## 0.6.1

- Wait for a detached Codex job without polling it in a loop: any state other than queued or running ends the wait, and the job's hard cutoff is its deadline. Status, result and cancel commands are unchanged, and implement still returns the job identifier.

## 0.6.0

- Breaking change: the Codex Bridge starts without a project folder. Use `bridge_bind_workspace` to select a folder in a native form and confirm its resolved path; every subsequent executable call requires the current `binding_id`. Rebinding or changed folder identity invalidates previous authority. This selects the project without granting editing or paid-call approval.
- Advance the Bridge status schema from `1.0` to `2.0` and report the actual negotiated native-form protocol. Status identifies an unbound process honestly; the installed launch folder is never used as project authority.
- Runtime process and artifact safety:
  - Validate runtime artifact paths against the confirmed project before reading or writing them; reject escaped directories and linked file destinations, and preserve pre-existing files when temporary creation fails.
  - Terminate and reap launched children when validation, reader setup or supervision fails, then drain started readers before propagating the original failure.
- Native Codex questions in the local tool:
  - Ship an independently installed local question tool using Codex's native terminal form: one scope-bound request, an explicit correlated answer, and no asynchronous question-text duplication. Unsupported clients and cancelled or malformed replies grant no consent.
  - Recognize explicit conversational approval or denial for one unchanged, unambiguous pending Codex decision; preserve ambiguity, supersession, exact-token/digest, and runtime-permission boundaries. Synchronize empty-final and supported async-schema guidance.

## 0.5.10

- Match Codex async questions to the exposed host schema, yield without a status handoff while a required answer is pending, and reject bare approval for a keyed decision.
- Require a keyed approval reply to carry its own key; never infer a missing key from an earlier question or message.

## 0.5.9

- Recover a user-reported dismissed Codex question without losing its pending decision or reusing the unsuitable control in the same host.

## 0.5.8

- Keep Codex decisions pending when an accepted async question renders as text; use a truthful typed-answer fallback without repeating the question.

## 0.5.7

- Split the four `bin/` scripts (`bridge_call.py`, `bridge_diagnose.py`, `bridge_mcp.py`, `bridge_setup.py`) into smaller functions and improved docstrings for readability; no behavior change. The configure-vs-authenticate/verify-live lock-failure payload asymmetry is preserved byte-exact and flagged inline at each call site as a maintainer decision point still open.

## 0.5.6

- Fixed 27 audit findings (agent/skill cross-references, doc drift, tool-grant gaps); full test suite 292/292 passing. See `.reports/audit/2026-09-22T22-18-03Z/fix-summary-bridge.md` for full detail.

## 0.5.5

- Stop Claude Code from registering a bridge MCP server it never uses: the auto-discovered `.mcp.json` used `${PLUGIN_ROOT}`, which Claude Code does not expand, so the server spawned against a literal path and exited ENOENT. Claude Code has no functional need for an MCP client connection to this server -- the Claude-to-Codex direction is CLI-only, via `bin/bridge_call.py` -- so the fix removes the Claude-facing `.mcp.json` entirely rather than repairing it: shipping any file by that literal name only exposed it to Claude Code's unconditional filename-based auto-discovery for no benefit. `.codex-mcp.json` (Codex's own file, `${PLUGIN_ROOT}`, content unchanged from the old `.mcp.json`) is now the plugin's only MCP file, repointed via `.codex-plugin/plugin.json`. `scripts/validate_package.py` rejects a stray `.mcp.json` if one reappears.

## 0.5.4

- Share concise root-owned Codex question guidance with conditional approval and recovery details; retain plugin-local payloads and native presets plus custom input.

## 0.5.3

- Recover rejected Codex question controls through an eligible alternate route without repeating report context; distinguish explicit host plain-text requirements from missing tools and preserve pending consent.

## 0.5.2

- Fall back to permitted synchronous input for optional questions when async is unavailable or unsuitable.
- Require permitted native Codex question controls for user choices, including generated scope expansions, repair approvals, finding selection, and commit modes. Use async when sync is unavailable or unsuitable, even without independent work; keep required answers pending and use plain chat only when neither control is suitable.
- Present complete actionable options or native free text, preserving existing authorization, exact-digest syntax, and separate runtime permissions.

## 0.5.1

- Compress skill and rule prose to the ultra-caveman tier for both hosts; behavior, test-pinned contract sentences, and structural literals are unchanged.

## 0.5.0

- Native Codex questions:
  - Add capability-aware native Codex questions across every Codex skill: prefer permitted synchronous controls for required decisions, asynchronous controls for independent follow-ups or lossless fallback, and plain chat when unsupported.
  - Use Approve/Deny for conversational authorization while preserving exact-digest and runtime permission boundaries. Bind delayed answers to immutable scope, reject superseded/duplicate replies, retain all feasible choices, and avoid duplicate live prompts.
  - Ship plugin-local question guidance and regression coverage; preserve existing authorization and host-specific behavior without changing installed settings or requiring a Codex upgrade.
  - Label one evidence-backed first choice `(Recommended)` in option-based questions; preserve canonical answers, exact confirmation syntax, and explicit consent.

All notable changes to `bridge_CC-Codex` are documented here.

## 0.4.1

- Compact complete Codex command-execution output in bounded transcripts with UTF-8 byte counts and SHA-256 digests, reserving transcript-wrapper space and keeping oversized records or retained-output overflow terminal.
- Guide both host surfaces through output-limit recovery: dereference the incident JSON, split read-only work into explicit bounded packages, reconcile complete coverage, and inspect partial edits before scoping verified remaining write-capable work.
- Clarify that capture-byte savings do not establish provider token savings and that a reported implementation workspace delta is advisory evidence, not proof that no edit occurred.

## 0.4.0

- Reap the child leader after Windows tree termination and POSIX kill fallbacks so timeout, cancellation, and output-limit results retain the actual exit code. Bound the wait and diagnose unavailable status without fabricating success.
- Peer child environment:
  - Build the peer child's environment from an allowlist instead of inheriting the caller's: base process keys, provider authentication keys, and on Windows the interpreter start-up keys survive; unrelated API keys, cloud credentials, and the session's inter-agent messaging variables no longer reach a peer process.
  - Add `BRIDGE_CHILD_ENV_EXTRA`, a comma-separated list of additional variable names to allow through, for hosts whose proxy or enterprise provider path needs variables the fixed sets cannot anticipate.
- ! BREAKING — pin `sandbox_workspace_write.network_access=false` on every Codex invocation, so the bridge's egress posture no longer depends on the installed Codex version's default. A Codex `implement` that installed a dependency, refreshed a lockfile, or ran a network-touching hook now fails inside the sandbox.
- Document the sandbox mode, egress, environment, and quota posture in `docs/security.md`, including that the egress control is Codex-side only and has no Claude-child equivalent.

## 0.3.2

- Terminate surviving POSIX peer-group descendants after timeout or cancellation even when the leader has already exited.
- Reject symlinked, reparse-point, and pre-existing hard-linked health artifacts; use no-follow member opens plus opened-descriptor validation to contain predictable telemetry writes.
- Bound encoded task input before dispatch and combined peer output during capture; reject oversized requests without launching a peer and classify output-limit termination while preserving capped diagnostics.

## 0.3.1

- Restructure the README's setup, request, artifact, MCP, and safety guidance into concise lists, tables, and blockquotes while preserving every command, parameter, transport boundary, and evidentiary limit.
- Align the Claude and Codex setup skills around explicit lifecycle phases and atomic approval steps without changing host-specific workspace, authentication, fresh-session, paid-live-verification, or readiness semantics.

## 0.3.0

- Setup lifecycle:
  - Make `/bridge:setup` and `$bridge:setup` truthful approval-bound lifecycle entrypoints with default `action=all target=peer scope=auto live=prompt` behavior.
  - Add credential-free setup planning, HMAC-authenticated expiring one-use action approvals, separate no-capture provider-owned authentication, approval-bound live verification, post-configuration reinspection, user-scoped mutation locks and sanitized records, bounded rollback metadata, and explicit bootstrap/fresh-session boundaries.
  - Gate host CLIs on a minimum supported version instead of an exact pin, so routine CLI self-updates no longer fail every setup action as `unsupported-version`.
  - Report the denial for an empty trailing `--approve` from the actually parsed arguments, keep `verify-live` plans empty under `live=skip`, and reject a zero-exit `Not logged in` Codex status as unauthenticated.
  - Give the approved marketplace install a network-sized timeout, expire recorded operation failures after a bounded retry window, and extend the setup-result schema to cover the sensitive-input rejection placeholders.
  - Fingerprint the complete installed payload including `.mcp.json` and the CLI baseline, report missing payload members before the baseline loads, derive the MCP-reported version from the plugin manifest, and report the status workspace in canonical POSIX form.
  - Update both host manifests and maintainer documentation for the setup contract.
- Add the zero-provider read-only `bridge_status` MCP tool for sanitized session/workspace evidence and keep setup results in a dedicated schema separate from model envelopes.
- Keep ordinary synchronization static-only: no setup skill, model call, approval token, authentication, repair, restart, or provider call.

## 0.2.1

- Compress Claude- and Codex-side skill instructions while preserving explicit effort selection, caller-selected arguments, host-bound workspace/session authority, recursion refusal, detached-job lifecycle, compact-envelope/transcript boundaries, and paid live-probe consent.
- Retain Codex-side characterization coverage and validate Claude-side compression through exact executable-literal preservation plus full plugin and packaged-shape gates.

## 0.2.0

- Set the user-facing brand to `bridge_CC-Codex` across both host manifest descriptions and the Codex display metadata, while the installed plugin name, skill namespaces, and marketplace registrations stay `bridge` for consistency with the other plugins.
- Advertise the MCP server under the same `bridge` name the plugin already installs as, so the transport identifier no longer differs from the plugin identifier.
- Accept the task from a file via `--task-file`, mutually exclusive with `--task`, so a caller forwarding text it did not author never has to embed that text in a command line; both a missing and an ambiguous task source fail as the same parseable JSON error envelope every other failure uses.

## 0.1.0

- Add independently installable Claude Code and Codex halves for bounded `implement`, read-only `advise`, and adversarial `review` calls.
- Add caller-selected model and effort, task-tier normalization, per-verb soft budgets, hard cutoffs, bounded read-only retry, and recursion-depth protection.
- Return compact validated envelopes instead of forwarding raw host transcripts into the caller's context.
- Keep decision-critical fields and observed metadata in the public envelope while retaining bounded peer `details` in workspace-relative transcript artifacts and compact incident records.
- Route read-only reviews through a general Codex execution with an explicit adversarial-review prompt rather than relying on the native review subcommand.
- Add detached-job status, result, and cancellation controls, project-local transcript/job artifacts, sanitized incidents, and rolling health/cost records.
- Add static CLI drift diagnostics and an opt-in live setup probe for host availability, authentication, structured-output compatibility, and envelope behavior.
- Add repository marketplace registrations for Claude Code and Codex, disjoint host skill surfaces, and complete architecture, security, operations, and development documentation.
