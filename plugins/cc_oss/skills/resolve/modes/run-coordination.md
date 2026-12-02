<!-- file: run-coordination.md — consumers: SKILL.md -->

<!-- fragment — execute inline at the matching workflow step -->

<!-- consumer: /oss:resolve -->

## Run structure — text order is not execution order

Two blocking user gates cut this workflow into three **runs**; an explicit "don't push" at Step 3d removes the second gate, leaving two. Within a run, work that shares no data dependency is dispatched in the same response turn so it overlaps instead of queueing. Sections below stay in step-number order for reading, except the Step 7b join coordination placed after Step 3d; the run marker on each heading says when it actually executes.

| Run | Executes | Ends at |
| -- | -- | -- |
| 1 | Step 1 · 2 · 3a · 3b ‖ **Step 4 + Step 5** · 3c · gate | Step 3d selection gate |
| 2 | Step 3e · 6 · **Step 7a ‖ Step 8 Phase 1 early wave** · 7b join · C1 · Phase 1 late wave · rest of 8 · 9 | Step 10 push confirmation (skipped on an explicit Step 3d "don't push") |
| 3 | Step 10 push · 11 · 12 | workflow end |

**Run 2 is unattended on the normal path.** Step 3d collects every decision a later step needs and can predict up front with the same information — item scope, commit mode, grouping strategy and typed labels, dispatch width, push intent, the post-PR action, and in `pr` and `pr+report` modes the PR-code and repository-hook approvals (`exec-approval.md`) — and persists each to a sentinel or `$IMPL_DIR` file. Later steps never re-ask a Step 3d decision, with one exception: a PR-code approval the guard later refuses as stale (the base merge or later work touched a dependency manifest, or added a high finding) is asked once more at the commit the refusal was about, and a second refusal at the same commit is a reported gap, not another question. Push authorization is the one decision that cannot move: its required scope (diff stat, commit count, last subject) exists only after implementation, so Step 10 asks it with that scope unless the user explicitly chose "don't push" at Step 3d. Otherwise Run 2 asks only for error recovery (an unresolved item status, a challenge that timed out twice, a lost typed-labels file) or for the group preview the user explicitly chose at Step 3d.

Two overlaps, each riding work that shares no data dependency with its partner:

- **Step 4 + Step 5 beside the Step 3b intel agent.** Checkout and the `--no-commit` merge need only `PR_NUMBER`, never any intelligence output, so they run in the same turn that spawns `INTEL_AGENT` instead of waiting for its envelope.
- **Step 7a beside the Step 8 Phase 1 challenge, after the gate.** Conflict resolution does not depend on which items get selected, and the challenge only reads, so both fire in one response once Step 3d has answered. While files conflict, Phase 1 reads every file from the pinned PR head (`git show <PR head oid>:<file>`), never the half-merged disk copy — one consistent snapshot whenever 7b commits (`dispatch-phase1.md`).

**Finding collection is one stream.** Everything up to the Step 3d picker (intel, merge findings, table) runs with no conflict agent in flight, so no agent notification or tool output interleaves with the `AskUserQuestion` call that `enforce-resolve-table.js` checks. Conflict agents once ran beside that call and the required table failed to land often enough to cost the picker a retry; the overlap moved behind the gate, where the user is not waiting on a table.

Two dependencies bound the Run 2 fan. **Step 6a consumes the contribution motivation that `INTEL_AGENT` synthesizes** (`pr-intelligence.md`: PR body is stated intent, thread is the authoritative record) — its envelope is long in by Run 2, and a git-log-only lens is never a fallback. **C1 and Phase 2 need a committed merge and a clean tree**, so they wait for the Step 7b join; items C1 may take (`medium` effort with the bridge available) are held out of the early challenge wave and challenged late only if C1 hands them back.

Degenerate cases, all reducing to the old serial order with no special handling: `report` mode with no PR# skips Steps 4–7 entirely; zero conflicted files means Step 5 commits the merge itself, Step 7a spawns nothing and Phase 1 runs alone; `--no-challenge` or zero selected items leaves Step 7a alone in the fan; `--worktree` enters the worktree inside Step 4, so an `INTEL_AGENT` spawned moments earlier keeps writing to the absolute `IMPL_DIR` it was handed.

## Agent wait discipline — no polling, per-agent deadlines

<!-- policy-sibling: plugins/cc_develop/skills/_shared/agent-resolution.md (§Agent waits — no polling), plugins/cc_research/skills/_shared/agent-resolution.md (§Agent waits — no polling) — same agent_watch.py no-polling wait contract -->

Every spawned agent (intel, conflict, Phase 1 challenge, Phase 2 specialists, Step 9 QA/lint) runs in the background. Waiting on one is **never** a tool call:

- **Never** call `ScheduleWakeup`, `ListAgents`, or a `Monitor` loop to wait for a spawned agent — and no `sleep`, no poll loop, no no-op call, no "waiting" turn. Spawn, end the turn, resume on the completion notification (`rules/task-lifecycle.md` §After spawning).
- **Arm a deadline per agent.** In the same response as each spawn batch, write `$IMPL_DIR/agent-watch-<batch>.tsv` with the Write tool — one row per agent, `<name>\t<deliverable path, or - for an envelope-only agent>\t<deadline seconds>`. The file's write time is the spawn time, so no clock value is ever typed. Batch names and deadlines: `intel` 300 · `conflict` 900 · `challenge` 300 · `challenge-retry` 300 · `impl` 900 (rewrite per wave) · `impl-<group_tag>.link<k>` 900 (one file per chain link k≥2, never a rewrite; the spawn-base block also writes one, deadline 0 and any k, for a recorded link with no watch row — never launched, so it reads `timed_out` at once) · `qa` 900. Same response: run the **roles spawned** block (§Run record below), which records every row's agent in the run record.
- **Check once per wake-up.** Match the notification to its dispatch batch and attempt, then persist its envelope to that dispatch's path when the step calls for one. Run the block below once, then run **roles returned** with the notification's exact batch and attempt before consuming any output. If the notification arrived without the required deliverable or envelope, also set `WATCH_ROLE` to the notified watch-row name in the recorder call → ⏱ `timed_out` now, never wait for it further. For each role use only its latest recorded attempt: `returned` → consume it · `timed_out` → ⏱ now and take the step's documented fallback · current rows still open with no notification → end the turn.
- Never ask the user whether to keep waiting, and never leave a stalled agent for the user to notice — a run the user returns to must already show every ⏱.
- A ⏱ only informs. It never answers, skips, or defaults a user question: every gate the step defines still fires on the timed-out path.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" 2>/dev/null || IMPL_DIR=""
[ -n "$IMPL_DIR" ] || { echo "! BLOCKED — IMPL_DIR sentinel missing; cannot check agent deadlines"; exit 1; }
python -I "$PLUGIN_ROOT/bin/agent_watch.py" --state-dir "$IMPL_DIR"  # timeout: 5000
```

## Run record — roles and resume

The run record (`$IMPL_DIR/run-record.json`, `bin/run_record.py`) is the durable copy of what the watch files and notifications say; each `set` rides beside its watch-file or sentinel write, never instead of it. A role id is the agent's watch-row name; `roles_spawned` and `roles_returned` are keyed by role and dispatch attempt: a fresh attempt clears the previous return; replay changes nothing. First dispatch of each name is attempt 1 (unsuffixed batch). On a same-name retry, retain the earlier watch file and suffix the new batch with `.attempt-N`, where N is the preceding dispatch attempt plus one. Group chain links and single-item agents with new names start at 1. Never mix attempt numbers in one watch batch.

At the start of each recorder Bash call, set `WATCH_BATCH` to the exact batch from the spawn or notification (for example `conflict.attempt-2`), and `WATCH_ATTEMPT` to its numeric attempt (for example `2`). Pass these in the same call as the fence. The recorder requires rows from that batch and attempt even when other watch files survive. If a batch is lost, stop before acting on its output.

**Roles spawned** — run in each spawn response, after the batch's watch file is written:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" 2>/dev/null || IMPL_DIR=""
[ -n "$IMPL_DIR" ] || { echo "! BLOCKED — IMPL_DIR sentinel missing; cannot record spawned agents"; exit 1; }
# Roles spawned recorder — replay dispatch attempts in order.
_WATCH=$(python -I "$PLUGIN_ROOT/bin/agent_watch.py" --state-dir "$IMPL_DIR") || { echo "! BLOCKED — cannot read agent watch rows"; exit 1; }
_ATTEMPTS=$(jq -bce --arg batch "${WATCH_BATCH:-}" --arg attempt "${WATCH_ATTEMPT:-}" '
    [.agents[] | select(.deliverable != "" and (.name | test("^[A-Za-z0-9][A-Za-z0-9._:/-]*$"))) | .attempt = ([.batch | capture("[.]attempt-(?<n>[1-9][0-9]*)$").n | tonumber] | first // 1)]
    | select(any(.[]; .batch == $batch and (.attempt | tostring) == $attempt))' <<< "$_WATCH") || { printf '! BLOCKED — expected watch batch %s attempt %s has no rows\n' "${WATCH_BATCH:-}" "${WATCH_ATTEMPT:-}"; exit 1; }
_SPAWNS=$(jq -bc 'group_by(.attempt)[] | unique_by(.name) | map({role: .name, status: "spawned", attempt})' <<< "$_ATTEMPTS") || exit $?
while IFS= read -r _SPAWN && [ -n "$_SPAWN" ]; do
    printf '%s\n' "$_SPAWN" | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$IMPL_DIR" --section roles_spawned --value-stdin || { echo "! BLOCKED — cannot record watched role attempts"; exit 1; }
done <<< "$_SPAWNS"  # timeout: 30000
```

**Roles returned** — run beside each watch check. Records the latest settled dispatch per name. The exact notified role's open rows settle as `timed_out` when `WATCH_ROLE` is supplied for missing output. An envelope-only agent (`-` deliverable) with a valid envelope is recorded by the step that persists it:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" 2>/dev/null || IMPL_DIR=""
[ -n "$IMPL_DIR" ] || { echo "! BLOCKED — IMPL_DIR sentinel missing; cannot record returned agents"; exit 1; }
# Roles returned recorder — latest settled dispatch in agent-watch rows
_RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$IMPL_DIR") || exit $?
_WATCH=$(python -I "$PLUGIN_ROOT/bin/agent_watch.py" --state-dir "$IMPL_DIR") || { echo "! BLOCKED — cannot read agent watch rows"; exit 1; }
_ATTEMPTS=$(jq -bce --arg batch "${WATCH_BATCH:-}" --arg attempt "${WATCH_ATTEMPT:-}" --arg role "${WATCH_ROLE:-}" '
    [.agents[] | select(.deliverable != "" and (.name | test("^[A-Za-z0-9][A-Za-z0-9._:/-]*$"))) | .attempt = ([.batch | capture("[.]attempt-(?<n>[1-9][0-9]*)$").n | tonumber] | first // 1)]
    | select(any(.[]; .batch == $batch and (.attempt | tostring) == $attempt and ($role == "" or .name == $role)))
    | map(if .batch == $batch and (.attempt | tostring) == $attempt and .name == $role and (.status == "pending" or .status == "awaiting-envelope") then .status = "timed_out" else (.) end)' <<< "$_WATCH") || { printf '! BLOCKED — expected watch batch %s attempt %s has no rows for the requested role\n' "${WATCH_BATCH:-}" "${WATCH_ATTEMPT:-}"; exit 1; }
_RETURNS=$(printf '%s\n' "$_ATTEMPTS" "$_RECORD" | jq -bsc '.[1].roles_returned as $saved | [.[0] | group_by(.name)[] | max_by(.attempt).attempt as $attempt | map(select(.attempt == $attempt)) | select(all(.[]; .status == "done" or .status == "timed_out")) | .[0].name as $role | select(all($saved[]; .role != $role or .attempt != $attempt)) | {role: $role, attempt: $attempt, status: (if all(.[]; .status == "done") then "returned" else "timed_out" end)}]') || exit $?
[ "$_RETURNS" = '[]' ] || printf '%s\n' "$_RETURNS" | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$IMPL_DIR" --section roles_returned --value-stdin || { echo "! BLOCKED — cannot record watched role attempts"; exit 1; }  # timeout: 30000
```

**Resume** — on entry after a compaction, spawn failure or restart, run this first and read state from it instead of inferring it from report text, branch names, fences or conversation. Check refused → stop with the named reason (`run-record-missing`, `run-record-unreadable`, `run-record-version-unsupported`, `run-record-stale-head`, `run-record-wrong-skill`) and offer a fresh start, never guess. A role under `roles_spawned` with no `roles_returned` row is not a reason to spawn it again: run the deadline check above (`agent_watch.py`) and re-spawn only a role it reports `timed_out`, once; a row still open is in flight, never spawn it again:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" 2>/dev/null || IMPL_DIR=""
[ -n "$IMPL_DIR" ] || { echo "! BLOCKED — IMPL_DIR sentinel missing; no run to resume"; exit 1; }
_PIN_SHA=""
if [ -e "$IMPL_DIR/pr-head-pin.txt" ] || [ -L "$IMPL_DIR/pr-head-pin.txt" ]; then
    IFS= read -r _PIN_SHA < "$IMPL_DIR/pr-head-pin.txt" && [ -n "$_PIN_SHA" ] || { echo "! BLOCKED — Step 4 head pin unreadable"; exit 1; }
fi
python -I "$PLUGIN_ROOT/bin/run_record.py" check --run-dir "$IMPL_DIR" --skill resolve --head "$_PIN_SHA" || { echo "! BLOCKED — run record unusable (reason above); offer a fresh start, never guess state"; exit 1; }
_RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$IMPL_DIR") || { echo "! BLOCKED — run record unreadable after its check (reason above); offer a fresh start, never guess state"; exit 1; }  # timeout: 5000
_CHECKOUT_HEAD=$(printf '%s\n' "$_RECORD" | jq -br '.decisions["checkout-head"].value // (if .decisions | has("pr-ref") then .frozen_head else empty end)') || { echo "! BLOCKED — checkout decision unreadable"; exit 1; }
[ -z "$_CHECKOUT_HEAD" ] || [ "$_PIN_SHA" = "$_CHECKOUT_HEAD" ] || { echo "! BLOCKED — Step 4 head pin missing or inconsistent with the run record"; exit 1; }
printf '%s\n' "$_RECORD" | jq -bS --arg s scope '.[$s]'
printf '%s\n' "$_RECORD" | jq -bS --arg s roles_spawned '.[$s]' | jq -c 'map("\(.role)=\(.status)")'
printf '%s\n' "$_RECORD" | jq -bS --arg s roles_returned '.[$s]' | jq -c 'map("\(.role)=\(.status)")'
printf '%s\n' "$_RECORD" | jq -bS --arg s decisions '.[$s]' | jq -c 'map_values(.value)'  # timeout: 5000
```
