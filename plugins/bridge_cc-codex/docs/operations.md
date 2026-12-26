# Operations and troubleshooting

This document covers local setup, routine invocation, detached-job lifecycle, and the failure signals emitted by `bridge_CC-Codex`. The normalized plugin identifier is `bridge`. Most failures here are common and have a known fix, so if a call stops, look up its signal below before changing anything.

| At a glance |  |
| -- | -- |
| Use when | Setting up the bridge, running calls, or a command fails or a state looks wrong |
| Default setup | Safe inspection, configuration, and one closed repair when the operator approves the exact plan |
| Separate human-approved gates | Provider-owned authentication, fresh-session activation, and live inference |
| Related | [Security](security.md), [Development](development.md) |

## Prerequisites

| Direction | Requirement |
| -- | -- |
| Claude Code to Codex | Make `codex` available on `PATH` and authenticate it for the requested model. |
| Codex to Claude Code | Make `claude` available on `PATH` and authenticate it for the requested model. |
| Both directions | A `python` executable on `PATH` that reports Python 3.10 or newer. |
| Workspace | The selected workspace must permit creation of `.temp/bridge/`. |

Workspace selection:

- The selected workspace does not need to be a Git repository.
- The bridge uses Codex's supported `--skip-git-repo-check` option when needed; that option only permits execution outside Git and never chooses or widens the workspace.
- The caller and host remain responsible for selecting and trusting the intended directory.
- The deterministic setup CLI uses its trusted host-selected workspace.
- The installed MCP backend starts unbound and requires native user-confirmed binding separately.

> [!IMPORTANT]
>
> The loaded current host must already have the Bridge plugin, trust, authentication, and fresh session needed to invoke setup. Current-host bootstrap is external and human-owned.

From either host, invoke the canonical setup lifecycle:

```text
/bridge:setup action=all target=peer scope=auto live=prompt
$bridge:setup action=all target=peer scope=auto live=prompt
```

Plain setup uses `action=all target=peer scope=auto live=prompt`.

- It first runs credential-free inspection and displays every proposed operation, exact native argv, resolved target/scope, external capability, credential behavior, filesystem and host effects, rollback evidence, retry policy, and safe denial outcome.
- Safe configuration or repair runs only after one expiring, one-use approval bound to the action, workspace, plan, and observed state, then re-inspects host inventory before reporting whether the configuration is visible or a fresh session is required.
- Authentication and live verification are separately planned actions with distinct digests; the operator runs authentication in their own terminal outside model-captured tool streams, while live verification permits one paid provider call through the setup executor.
- After each approved operator command, end the turn and wait for the user to report completion before checking or advancing.
- A denial, changed digest, replay, failed probe, or failed operation stops without a hidden retry.

An `approval-expired` result allows one fresh plan and approval per stage (configuration, authentication, and live verification), never reuse of the expired digest or its approval.

1. For live verification, rerun the stage's precondition plan first and stop if configuration or authentication is missing.
2. Re-plan the same action once and write a new operations file.
3. Repeat the stage's approval question with the new approval reference and file path, disclosing the 300-second deadline measured from plan issuance, not approval.
4. A second expiry stops that stage.

```text
/bridge:setup action=check target=peer scope=auto live=skip
$bridge:setup action=check target=peer scope=auto live=skip
```

Use `action=check` for inspection only. The setup result is defined by `schemas/setup-result.schema.json` and reports the strongest evidence reached:

- `static`

- `host-authenticated`

- `session-ready`

- `workspace-ready`

- `live-verified`

- Static readiness, authentication, session/workspace binding, and inference are separate claims.

  - `remaining` follows inventory and login evidence even for read-only checks and skipped live calls.
  - Skip an empty configuration approval and follow any manual repair guidance.

- Compare the 24 hexadecimal characters after `Approval reference` in `limits` to the operations file.

  - This display reference comes from SHA-256 of the entire signed digest.
  - Keep the full exact `approval_digest` with that operation and use it in the operator command.
  - A reference alone cannot authorize execution.

- `live=skip` remains `inference-unverified`; `live=required` is non-ready when approval or verification fails.

- A successful setup-CLI live probe is point-in-time evidence and remains partial until the host skill has applicable loaded-session/workspace evidence.

- The deterministic planner records only credential-free state and operation fingerprints; it never stores provider tokens, API keys, browser/device codes, account secrets, or raw login output.

  - It does create one random per-user HMAC key solely to authenticate approval payloads.

Ordinary `make sync-*` does not invoke setup. It calls only the direct static doctor with explicit read-only semantics, bounded timeout, and structured output.

> [!NOTE]
>
> Sync does not invoke a model, pass an approval token, authenticate, configure, repair, restart a host, claim an active session/workspace, or make a provider call. A direct doctor result proves only the named machine/static probes.

## Foreground calls

Claude Code skills use `/bridge:implement`, `/bridge:advise`, and `/bridge:review`. Codex skills use `$bridge:implement`, `$bridge:advise`, and `$bridge:review`. Each call requires a concrete task and supports explicit `--model`, `--effort`, and `--timeout-seconds` values.

- Omitted budgets default to 600 seconds for `implement`, 120 seconds for `advise`, and 300 seconds for `review`; the hard cutoff is 1.2 times the soft budget.
- Reverse implementations accept at most 700 seconds; reverse advice and review accept at most 350 seconds so their optional second attempt, per-attempt termination and drain overhead, and the response margin remain inside the 900-second host deadline.

For Claude foreground Bash, reserve:

- `2 × (1.2 × --timeout-seconds + 9 seconds)` for `advise`/`review`
- `1.2 × --timeout-seconds + 9 seconds` for `implement`
- plus at least 20 seconds margin

Synchronous skill/subagent callers use at most 230 seconds for advice/review or 470 seconds for implementation, with Bash `timeout` 595 seconds, never background Bash.

The margin covers the bridge's own steps. On a busy machine they wait longer only while the call has time left, so the end of the call stays the same:

- The `git status` before a write peer may take up to 30 seconds; time past 8 seconds is taken from the reserve between the soft budget and the hard cutoff, never from the soft budget.
- The `git status` after a failed write peer and the lock on `health.jsonl` may take up to 30 seconds while the call has time left, otherwise 10 and 2 seconds.
- The output of a finished peer is read for up to 60 seconds while it keeps arriving, or 10 seconds without any, and never past the peer's hard cutoff, except for a 2 second minimum.

Budget rules:

- Report an incompatible explicit budget rather than silently replacing it.
- Other callers may use background Bash when the foreground cap cannot fit the call or independent work can continue.

> [!IMPORTANT]
>
> Write-capable Claude-to-Codex dispatch requires the user's approval of the exact task, absolute workspace, and network mode; a direct `/bridge:implement` invocation supplies it.

- An orchestrator may cite an existing recorded user decision covering the task set, its absolute launch directory, and network mode (`none` unless named).
- A subagent without that approval returns `blocked`.

Task text transport:

- Task text from external sources requires `--untrusted-task` (reverse MCP: `untrusted_task=true`), including PR comments, issue bodies, web pages, scratch files and caller-supplied task files. The transport fences it as data only.
- Pass unauthored or shell-sensitive text with `--task-file`, always on native Windows, including through `bin/python.cmd`.
- Pass caller-supplied files unchanged and never delete them.
- For text moved from `--task`:
  1. Use `bridge_task_path.py` to select a host-temporary path outside the workspace.
  2. Create it with Write rather than a shell heredoc, echo or printf.
  3. Clean up only that scratch file after return as best effort.

For direct local diagnostics or automation, the Claude-facing supervisor accepts the following shape:

```bash
python "${CLAUDE_PLUGIN_ROOT}/bin/bridge_call.py" advise --task "Summarize the current diff without editing files."
python "${CLAUDE_PLUGIN_ROOT}/bin/bridge_call.py" review --task "Review the current diff for regressions and missing tests."
python "${CLAUDE_PLUGIN_ROOT}/bin/bridge_call.py" implement --task "Run the focused test and fix the smallest verified defect." --timeout-seconds 600
```

The Codex-facing MCP tools are the supported reverse entry point; do not invoke `claude --print` directly from a sandboxed Codex model turn.

- Implement is write-capable under the host's normal permission mode.
- Advice is read-only.
- Review is routed through a read-only general Codex execution with an explicit adversarial-review prompt rather than Codex's native review subcommand.

On native Windows PowerShell, use the same `python` launcher after confirming it reports Python 3.10 or newer; use the installed plugin-root variable with backslash or slash separators.

## Detached jobs

Only Claude Code-to-Codex `implement` supports detached execution. Start it with `--background`; the command returns a job identifier. Inspect or stop that identifier with:

```bash
python "${CLAUDE_PLUGIN_ROOT}/bin/bridge_call.py" status --job-id JOB_ID
python "${CLAUDE_PLUGIN_ROOT}/bin/bridge_call.py" result --job-id JOB_ID
python "${CLAUDE_PLUGIN_ROOT}/bin/bridge_call.py" cancel --job-id JOB_ID
```

Use the same workspace for lifecycle commands. While a job is running, do not edit paths named by its task.

- `status` reports lifecycle metadata.
- `result` returns the completed envelope.
- `cancel` writes a durable, identity-checked cancellation marker for the live supervisor and returns `cancel_requested`.

Check `status` or `result` for the final `cancelled` state — once per reason to look (a wake-up, a user request), never in a `sleep`, `ScheduleWakeup`, `ListAgents`, or `Monitor` loop; any state other than `queued`, `running` or `cancel_requested` ends the wait, and the job's hard cutoff is its deadline.

The supervisor, never the lifecycle caller, terminates its verified child process tree and records the observed worktree delta when available.

A job is reported as `stalled` instead of `running` or `queued` in two cases, so a supervisor killed without writing its final record cannot keep a caller polling forever:

- A recorded `running` job whose supervisor process no longer exists.
- A `queued` record older than two minutes that no supervisor ever claimed.

On POSIX, a recorded supervisor PID that `ps` shows owned by another user, or started after the supervisor recorded its own start, belongs to a later process that reused the PID and also counts as gone. Where `ps` gives no answer, and on Windows, plain PID existence decides.

A supervisor that fails with an internal error before producing an envelope records the terminal `failed` state with its error text. Treat `stalled` and `failed` as terminal:

- Cancellation is refused for a stalled job because no supervisor remains to consume the marker.
- You should inspect the job record, the bounded transcript, and the worktree before re-dispatching, because a killed write-capable child may have landed partial edits.

On Windows, `stalled` may never appear after supervisor PID reuse. Retain the launch budget and dispatch time (`--timeout-seconds`, default 600 seconds for `implement` when omitted).

1. Stop waiting at `--timeout-seconds` × 1.2 + 9 seconds termination/drain + 120 seconds startup grace, measured from dispatch.
2. Read `/bridge:result`.
3. Report incomplete work if no result exists; that deadline does not prove the child stopped or release ownership of paths it may still be editing.

Retention is automatic and runs at most once per call without failing it:

- Completed job artifacts under `.temp/bridge` older than 30 days or beyond the newest 200 completed jobs are removed, never following symlinks and never touching a queued or running job or the transcripts it references.
- `health.jsonl` rotates at 5 MiB and keeps one previous generation, `health.jsonl.1`.

> [!WARNING]
>
> A supervisor that dies abruptly cannot enforce the hard cutoff and may leave its peer running, so after `stalled` edit the workspace only once the peer is confirmed terminated (a terminal peer status or a confirmed cancellation); an elapsed cutoff never releases ownership.

Finalization freezes the bounded capture under its lock; a failed drain returns a non-retrying blocked drain failure rather than timeout or cancellation unless output-limit was already observed, and late unseen bytes are not reclassified as output-limit.

## Common failures

| Signal | Meaning | Operator action |
| -- | -- | -- |
| `blocked` | The request was rejected or a required CLI, authentication, permission, model, or input contract was unavailable. | Read `blockers`, run static diagnosis, and resolve the host prerequisite or narrow the request. |
| `blocked` with `output-limit` incident | An ordinary raw or compacted record exceeded 256 KiB, a prefix-proven command-output record exceeded its temporary 8 MiB raw ceiling, or retained stdout/stderr exceeded 256 KiB, including during final flush; this classification wins over timeout or cancellation. | Use the bounded-work steps below; no automatic retry occurs. |
| `blocked` with `quota-exhausted` incident | The peer provider is out of credits, over its usage limit, or out of subscription. The bridge made one attempt and does not retry. | Add credits or upgrade the plan, or continue without the peer; the call is not repeatable until the account recovers. No automatic fallback to another provider occurs. |
| `blocked` with `rate-limited` incident | The peer provider rate-limited the call (`retry after` appears in the verdict only when the provider stated it). | Wait for the reset; the caller may retry once. |
| `blocked` with `capacity` incident | The selected peer model reported it was at capacity. | Choose another model; the stop is transient and not an account problem. |
| `timeout` | The hard cutoff elapsed before a valid result returned. | Read the transcript and workspace state; narrow the task or increase the explicit budget. Do not assume no edits occurred. |
| `refused` with `recursion-depth` | The trusted call chain already contains a peer dispatch. | Start a fresh outer call rather than attempting another cross-host hop. |
| `effort_substituted` | The requested effort was valid but unsupported by the target capability declaration. | Review the recorded requested and applied levels; repeat only with an intentional supported choice. |
| Missing command or changed flags | A host CLI is absent or no longer matches `rules/cli-baseline.json`. | Install or upgrade the host CLI, or use a bridge version that supports it; never edit the baseline at runtime. |
| `bootstrap-required` | The current host cannot prove the loaded Bridge skill, trust, authentication, or fresh session needed to invoke setup. | Complete the external host bootstrap and start a fresh session; setup cannot repair its own invocation surface. |
| `configuration-needed` or `repairable` | Installation or enablement remains unverified. | Approve only a listed operation. If none exists, follow `manual_next_action` and inspect again. |
| `authentication-needed` or `auth-flow-launched` | The peer provider login is separate from Bridge configuration and may require a browser or device flow. | Approve the no-capture provider flow; only a separate redacted status probe can establish `host-authenticated`. |
| `fresh-session-required` | A host restart or newly loaded MCP/plugin surface is needed. | Restart the relevant host manually and invoke setup again; setup never terminates or restarts a host. |
| `trust-required` | The host requires an operator trust decision before loading the plugin or MCP server. | Complete the host trust prompt outside setup, then use a fresh session. |
| `binding_status=unbound` or wrong project | The loaded MCP server has no current binding to the intended project. | Call `bridge_bind_workspace` with the known absolute folder as untrusted `proposed_workspace`; require exact canonical native confirmation, then retain the new `binding_id`. Unbound alone does not mean stale installation. |
| Auto-review rejects `bridge_bind_workspace` | The host reviewer judged the call against its active `auto_review` policy and transcript. The shipped consent block names only the three executable tools, and `session_effective` stays `unverified` by design, so `bridge_consent.py check` cannot show what the reviewer sees. | Report the rejection reason, get the user's explicit approval in the current turn, then retry the bind once, alone. A second rejection stops the route. Change policy only through your host's supported configuration and start a fresh session so it reloads. Never switch approval modes or weaken sandbox settings. |
| Missing or stale `binding_id` | The executable call does not match current user-confirmed project authority. | Read `bridge_status` and use its current ID only after verifying the intended project; rebinding invalidates older IDs. |

## Output-limit recovery

Prompts derive the capture warning from `MAX_CHILD_OUTPUT_BYTES`:

- Codex is told command text counts against the cap and must stay short without inline scripts, source code or data lists.
- Claude is told to keep final JSON compact within the same cap, and read-only verbs are told files cannot be written.

Record ceilings:

- Ordinary raw records and all compacted records remain bounded to 256 KiB.
- A parsed prefix that proves `item.completed` and `command_execution` before the opening `aggregated_output` string allows a temporary raw buffer of at most 8 MiB; type fields after that string cannot establish this exception.
- On completion (or final flush), the entire record must validate and compact within 256 KiB, and its non-output fields must also fit 256 KiB.
- Malformed, unknown, agent-message, unproven, and larger records stay terminal.
- This bounds the pending byte buffer, with additional bounded parsing/compaction allocations; it does not promise an 8 MiB total process heap.

Capture compaction:

- Capture replaces Codex started `command` with `command_bytes` and `command_sha256`; completed commands keep at most the first 4 KiB of UTF-8 without splitting a character, adding size/digest only when truncated.
- Completed `aggregated_output` remains size/digest only; malformed lines and stderr remain unchanged.
- These reductions do not remove the capture ceiling.

Output-limit recovery steps:

1. Read `blockers` and the bounded `transcript_path`. When `incident` is present, open the JSON file at that workspace-relative path and inspect its `fault` member.
   - `confidence_null_reason` names the same stop as `output-limit` without opening the incident; every envelope carries one closed-set code whenever `confidence` is `null` (`rules/envelope.md` §Confidence).
   - Optional Codex-only `partial_output` in the envelope and incident is an unverified fragment of the last complete agent message, bounded to 4 KiB of UTF-8; it is absent for Claude and when no message was seen.
   - Label it unverified and use it only to scope the split follow-up, never as findings or a verdict: status stays `blocked`, fault stays `output-limit`, and the fragment supplies no findings. Separate harness warnings can still appear.
   - Treat the call as incomplete even if the transcript contains useful work.
   - For `implement`, inspect `workspace_delta`, changed files, and relevant tests before another request; the delta is advisory and an empty or unavailable-Git delta does not prove that no edits landed.
2. For `advise` or `review`, divide the original scope into explicit, independently checkable packages by file, module, symbol, or question.
   - Name the covered paths and expected output in each request so no part of the original scope is silently dropped.
   - The follow-up brief must keep commands small with no inline scripts or data, passing small inputs as arguments, and ask for bounded output through focused searches or path-limited diffs.
   - For a Git range, the working-tree changes against a commit or a file list, `review --partition-file` does this division itself by lines and runs it in waves of three groups, with no cap on the waves; see the review skill.
3. Make fresh read-only calls for those packages and reconcile their results against the original scope.
   - If any package still blocks, report its uncovered scope; do not promote partial transcript text to a verdict.
   - For `implement`, request only verified remaining work as a separate bounded task after checking what already changed.
   - Never replay the whole write-capable task automatically.

## Artifact inspection

The bridge stores these under the selected workspace:

| Artifact | Path |
| -- | -- |
| Bounded transcripts | `.temp/bridge/raw-<timestamp>.txt` |
| Detached-job records | `.temp/bridge/jobs/<job-id>.json` |
| Durable cancellation markers | `.temp/bridge/jobs/<job-id>.cancel.json` |
| Health records | `.temp/bridge/health.jsonl` |
| Sanitized fault records | `.temp/bridge/incidents/<timestamp>-<fault>.json` |

Approved setup execution uses the platform user-state root under `bridge-setup/`:

- One owner-only HMAC key authenticates approval payloads.
- Per-target/scope locks prevent concurrent user-scoped mutation across workspaces.
- Regular non-symlink JSONL records enforce one-use approvals and recurrence.

These credential-free records contain only allowlisted identities, fingerprints, timestamps, classifications, outcomes, and rollback metadata; they never contain native output, authentication output, provider credentials, or raw native argv.

- Planning and checks do not create state.
- Setup retains this state by default so replay and repeated-fault evidence survives across workspaces; a journal larger than the bounded reader limit fails closed.

> [!WARNING]
>
> Cleanup is operator-owned: archive evidence first and remove the complete `bridge-setup` state only when no setup operation or unexpired approval remains, accepting that removal invalidates approvals and recurrence history.

Envelope and transcript evidence:

- The compact envelope's public fields carry decisions, blockers, and remaining work; its `transcript_path` points to transcript-only `details` and retained child output for additional evidence.
- Completed Codex command-output payloads are replaced by `aggregated_output_bytes` and `aggregated_output_sha256`, computed from the decoded output re-encoded as UTF-8; the digest supports equality checks against separately retained output but does not reconstruct it or add a raw archive.
- Compaction reduces Bridge capture bytes only and does not establish provider token savings.
- Details never hide required work, and `incident` is a workspace-relative path to a compact diagnostic file whose `fault` must be inspected after opening it.

Preserve incident and review evidence before applying local retention or cleanup.

## Configure repository-transfer consent once

After installation, use `$bridge:setup` from Codex and follow [provider consent](../rules/provider-consent.md). Plain setup checks the native user policy and asks the operator to run `bin/bridge_consent.py grant` in their terminal.

To explicitly consent without that question:

1. Run `bin/bridge_consent.py issue-token` in your terminal.
2. Invoke `$bridge:setup --approve-claude-consent --consent-token <token>` with `action=all|configure|repair`; the skill calls the grant helper with the token and checks its result.

Consent boundaries:

- The flag is invalid with read-only `check`, authentication, or live verification.
- Repeated setup reuses an exact configured grant.
- Use `check` for read-only status and `revoke` for operator-approved removal.
- No provider call occurs during this stage, and installation/binding alone grants nothing.
- A new host session may be needed for policy reload; project or managed policy remains authoritative.
- Python 3.10 needs an existing `tomli` for this optional policy stage.

An installation script can explicitly grant consent after installing the plugin, using its resolved installed root in place of `PLUGIN_ROOT`.

- Run from the operator's terminal it needs nothing more.
- Without a terminal it needs a one-time token the operator minted beforehand with `issue-token` in a terminal and exported as `BRIDGE_OPERATOR_TOKEN` (valid 5 minutes, consumed by one grant):

```bash
"PLUGIN_ROOT/bin/python" "PLUGIN_ROOT/bin/bridge_consent.py" issue-token
"PLUGIN_ROOT/bin/python" "PLUGIN_ROOT/bin/bridge_consent.py" grant --approve
"PLUGIN_ROOT/bin/python" "PLUGIN_ROOT/bin/bridge_consent.py" check
```

On native Windows use `bin/python.cmd` with host-shell quoting. `--approve` applies only to this helper's `grant` action; it records the same persistent transfer policy as interactive approval.

> [!NOTE]
>
> It does not approve installation/configuration operations, provider login, paid setup probes, or folder binding. Those stages can still require input, and actual host restrictions still apply. The setup planner's separate `--approve <digest>` keeps its existing exact-action meaning.

## Health telemetry

Health telemetry is optional.

- Nonregular health members are rejected before open; nonblocking POSIX opens prevent a FIFO replacement from stalling before descriptor validation.
- When its record cannot be written safely, the returned `findings` append a nonblocking health telemetry warning; the original status, verdict, decision fields, and incident remain available, and the child is not replayed.
- Required peer fields and string/list types are validated without presentation-length or item-count limits; the existing child-record, output-capture, and transcript byte budgets remain enforced.

## Offline usage audit

Run `python "$BRIDGE_PLUGIN_ROOT/bin/bridge_usage.py" --workspace /absolute/project` with the actual installed plugin root, or use the plugin's portable Python launcher. Repeat `--workspace` for each selected project.

- The command prints JSON and performs no network calls, provider calls, subprocess launches or writes.
- It reads only bounded local health records and directly linked evidence.
- Save output only to a private local destination; it can identify workspace locations.

The workspace's `retained_history_only` diagnostic counts `reports_retained`, `reports_unavailable` and the unavailable subset `reports_likely_expired`.

- A missing linked report is `report_likely_expired` after 30 days or 200 later deduplicated calls across the rotated and current ledgers, otherwise `missing_recent_report`.
- Ledger time and order approximate file modification times.
- An identity mismatch stays a separate diagnostic and disqualifies that report as a usage source.

What the report shows:

- It keeps requested and observed models separate, groups release cohorts independently, and exposes malformed, missing or unsafe evidence.
- Legacy records remain unattributed.
- Recorded `complete` is a peer outcome, not independent correctness; `partial` remains separate.
- Compare like tasks before drawing efficiency conclusions, and do not rank providers from sparse or unequal samples.

Usage counters:

- Raw usage counters are preserved.
- Codex input includes cached input; Claude input totals combine uncached input, cache creation and cache reads when all required fields exist.
- Cached input and reasoning output details are not added again to totals.
- Unknown usage or spend is explicit, not zero.
- Earlier interrupted attempts can have incomplete usage even when some counters exist; observed totals are lower bounds in that case.
- No prices or missing historical data are invented.

New local records:

- They include a cached plugin release and SHA-256 of the runtime file, plus ordered observations for executed attempts.
- Observed model names come only from provider metadata; absent identity stays unknown, and multiple reported models remain a set.
- A pre-dispatch refusal has no executed attempt.
- Public result fields retain final-attempt semantics; private attempt records support whole-call accounting.
- These records add no agent steps, model calls or external telemetry.

Recorded fields:

| Scope | Fields |
| -- | -- |
| Each row and result report | `started_at` (wall clock at call entry; `ts` is the end), `task_bytes` (outgoing task) and `response_bytes` (public envelope before accounting warnings), plus `job_id` for detached jobs. |
| Each executed attempt | The applied `effort`, `started_at`, `ended_at`, `returncode`, `timed_out`, `stdout_bytes` and `stderr_bytes`. |

One call is one round trip: request out, answer back, in either direction. Nested hops stay refused by the recursion guard, so no parent link exists.

Pass `--calls` to `bridge_usage.py` to list each deduplicated call with:

- `first_attempt_effort` from the first executed attempt, or null when unavailable. Compare only calls with the same known first effort and plugin version. A retry can lower the final effort.
- A `missing` list of expected fields it lacks.
- An `unknown` list for historical attempts without recorded first effort and values the provider never reports, such as Codex cost and the model name omitted from Codex CLI 0.167.1 JSON. Bridge trusts only provider metadata for observed model names.

A refusal has no attempt, so absent attempt and model fields are not gaps.

For work requiring executable verification:

- Prepare declared dependencies in the parent under existing authority and provide current test evidence and limitations to the peer.
- Keep a coherent fix and regression together; split genuinely separable work at acceptance boundaries.
- Existing capture ceilings and permission controls remain in force; bounded output and a smaller task are preferred to raising limits.
