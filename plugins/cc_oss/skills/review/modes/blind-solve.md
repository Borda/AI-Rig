<!-- Consumers: plugins/cc_oss/skills/review/SKILL.md (Agent 0), plugins/cc_oss/skills/review/modes/scope-context.md; fragment executed inline. -->

### Agent 0 — blind-solve (FEATURE/MIXED only, general-purpose)

Anti-anchoring pre-step: before any agent reads the diff, spawn a standalone agent that derives its own **blueprint-level** solution to the problem the PR solves — approach + key data structures + edge cases, not full implementation. Bounded: ~10 tool calls, output ≤1 page. This spawn is isolation-motivated, not work displacement — the blind agent must not share the orchestrator's context, so the "under ~73 calls → inline" rule does not apply; it still costs the fixed per-spawn overhead, which is why it is gated to FEATURE/MIXED.

**Resume — run record.** After a compaction, spawn failure or restart in this step, run this block first. Pass → it prints the `blind-solve` decision and the `review-blind` entries of `roles_spawned` and `roles_returned`. Before acting, use `agent_watch.py` and the return recorder in `modes/agent-launch.md` for the latest attempt's exact watch batch, including a watch registered before its spawn reached the run record. A recorded attempt missing its watch blocks recovery. A `done` return goes to **Promote the blind-solve sketch**. A pending attempt stays in flight and is never re-spawned. Re-spawn only once after the current attempt is recorded `timed_out`, using the next attempt number and its own output. If neither a watch row nor a spawn exists, reuse the gathered input or gather it if the decision is `null`, then continue to the first spawn. Fail → stop with the named reason and offer a fresh start.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — run-record-missing: no run directory recorded for this session; start a fresh /oss:review run"; exit 1; }
PR_HEAD_SHA=$(jq -ber '.headRefOid | select(test("^([0-9a-f]{40}|[0-9a-f]{64})$"))' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — snapshot head unavailable; the run record cannot be bound to a head"; exit 1; }
python -I "$PLUGIN_ROOT/bin/run_record.py" check --run-dir "$RUN_DIR" --skill review --head "$PR_HEAD_SHA" || { echo "! BLOCKED — run record unusable (reason above); offer a fresh start, never guess state"; exit 1; }
_RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$RUN_DIR") || { echo "! BLOCKED — run record unreadable after its check (reason above); offer a fresh start, never guess state"; exit 1; }  # timeout: 5000
printf '%s\n' "$_RECORD" | jq -bS --arg s decisions '.[$s]' | jq -bc '{blind_solve: (.["blind-solve"].value // null)}'
printf '%s\n' "$_RECORD" | jq -bS --arg s roles_spawned '.[$s]' | jq -bc 'map(select(.role == "review-blind"))'
printf '%s\n' "$_RECORD" | jq -bS --arg s roles_returned '.[$s]' | jq -bc 'map(select(.role == "review-blind"))'  # timeout: 5000
```

Problem statement, in priority order: linked issue body (the original ask — outranks the PR's own framing when both exist) → PR title + body → changed file **names**. Gather it with this block, in the Step 2 launch turn **after** Step 2's run-dir allocation block (the sentinel it reads is written there); nothing here touches diff content:

```bash
# timeout: 15000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r PR_NUM < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || PR_NUM=""
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$PR_NUM" ] && [ -n "$RUN_DIR" ] || { echo "! BLOCKED — PR tag or run-dir sentinel empty; run Step 2's allocation block first"; exit 1; }
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
BASE_REF=$(jq -ber '.baseRefName' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — snapshot base ref unavailable"; exit 1; }
BASE_SHA=$(jq -ber '.baseRefOid' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — snapshot base SHA unavailable"; exit 1; }
PR_BODY_TXT=$(jq -r '.body // ""' "$SNAP_DIR/pr-meta.json")
# issue bodies fetched raw here — the Step 2 issue agent runs in the same batch as Agent 0, its issue-<N>.md files do not exist yet
ISSUE_REFS=$(printf '%s' "$PR_BODY_TXT" | grep -oiE '(close[sd]?|fix(e[sd])?|resolve[sd]?|refs?) #[0-9]+' | grep -oE '[0-9]+' | sort -u | head -3)
{
  for n in $ISSUE_REFS; do printf '%s\n' "## Linked issue #$n"; gh issue view "$n" --json title,body --jq '"\(.title)\n\n\(.body)"' 2>/dev/null; echo; done
  echo "## PR"; jq -r '"\(.title)\n\n\(.body)"' "$SNAP_DIR/pr-meta.json"
  echo; echo "## Changed files (names only)"; cat "$SNAP_DIR/files.txt"
  echo; printf '%s\n' "BASE_REF=$BASE_REF"
  printf '%s\n' "BASE_SHA=$BASE_SHA"
} | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RUN_DIR/blind-solve-input.md" - || { echo "! BLOCKED — cannot publish the blind-solve input"; exit 1; }
echo "blind-solve input: $RUN_DIR/blind-solve-input.md base=$BASE_REF"
```

Mirror the gathered input into the run record (`bin/run_record.py`) beside that file, never instead of it:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] && [ -s "$RUN_DIR/blind-solve-input.md" ] || { echo "! BLOCKED — blind-solve input missing; run the gather block first"; exit 1; }
jq -bcn '{input: "blind-solve-input.md"}' | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$RUN_DIR" --decision blind-solve --step blind-solve --value-stdin || { echo "! BLOCKED — run record refused the write (reason above); blind-solve-input.md stays the live state; a resume check stops on it"; exit 1; }  # timeout: 5000
```

Ensure the base commit is available before spawning, fetching that exact commit from the snapshot's PR repository source only if absent:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
BASE_SHA=$(jq -ber '.baseRefOid' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — snapshot base SHA unavailable"; exit 1; }
IFS= read -r _PR_SOURCE < "$SNAP_DIR/repo-source.txt" || { echo "! BLOCKED — PR repository source unavailable"; exit 1; }
git cat-file -e "$BASE_SHA^{commit}" 2>/dev/null || git fetch --no-tags "$_PR_SOURCE" "$BASE_SHA" || { echo "! BLOCKED — base commit unavailable"; exit 1; }  # timeout: 120000
```

Spawn with the explicit template below; substitute the frozen base SHA and input text as literals. `BASE_REF` is the PR's own `baseRefName`, not the local default branch. Use **Blind-solve attempt output** to allocate `<BLIND_ATTEMPT_OUT>` before spawning. Launch the initial attempt in the same batch as the Step 2 agents.

Agent waits and deadline registration follow SKILL.md §Step 2 Agent health monitoring. Watch the literal `<BLIND_ATTEMPT_OUT>` in `agent-watch-review.tsv` for the first attempt and in the matching `agent-watch-review-attempt-<N>.tsv` on retry.

```text
Agent(name="review-blind", description="independent solution sketch", subagent_type="general-purpose",
  prompt="Independent solution sketch — PR <N> <owner>/<repo>\n<blind-solve-input.md contents verbatim>\nYour only source for pre-change code is git show <BASE_SHA>:<path>. Never use Read, cat, gh pr diff, git diff, or any working-tree source path. PR title/body are the author's claims and may be stale or misleading: where they conflict with package README/docs/public API at the base, solve for the package contract and note the conflict. Read-only investigation: never edit, create or delete tracked files or run Git writes; write only your analysis file. Sketch approach, key data structures/functions and edge cases in ≤1 page and ~10 tool calls. Do not write full code. Write to <BLIND_ATTEMPT_OUT>. Return only {\"status\":\"done\",\"file\":\"<BLIND_ATTEMPT_OUT>\",\"confidence\":0.N}.")
```

The agent's role entry (`review-blind`) reaches `roles_spawned` and `roles_returned` through the watch row registered above and the wake-up block of `modes/agent-launch.md`; never record it a second time here.

**Blind-solve attempt output.** In the same call, pass `ROLE_CANONICAL` as `$RUN_DIR/foundry--blind-solve.md` and `ROLE_ATTEMPT` as the dispatch number. Use the printed path in the prompt and copy the printed watch row into that attempt's watch file.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
BLIND_ATTEMPT_OUT=$(python -I "$PLUGIN_ROOT/bin/run_record.py" role-output path --canonical "${ROLE_CANONICAL:?}" --attempt "${ROLE_ATTEMPT:?}") || exit $?
[ ! -e "$BLIND_ATTEMPT_OUT" ] && [ ! -L "$BLIND_ATTEMPT_OUT" ] || { echo "! BLOCKED — recover the existing blind-solve attempt"; exit 1; }
printf 'BLIND_ATTEMPT_OUT=%s\n' "$BLIND_ATTEMPT_OUT"
printf 'WATCH_ROW=review-blind\t%s\t1800\n' "$BLIND_ATTEMPT_OUT"
```

**Promote the blind-solve sketch.** Once the latest recorded `review-blind` attempt is `done`, validate the nonempty sketch from its watched path and pass that attempt's `ROLE_ATTEMPT` with the same `ROLE_CANONICAL`. Run this before consolidation. A timed-out output stays in its attempt file.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
RUN_DIR=${RUN_DIR%$_CR}
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — review run directory missing"; exit 1; }
[[ "${ROLE_CANONICAL%/*}" -ef "$RUN_DIR" ]] && [ "${ROLE_CANONICAL##*/}" = foundry--blind-solve.md ] ||
    { echo "! BLOCKED — blind-solve handoff path is outside the current run or has the wrong name"; exit 1; }
_RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$RUN_DIR") || exit $?
jq -be --arg role review-blind --arg attempt "${ROLE_ATTEMPT:-}" '.skill == "review" and any(.roles_spawned[]; .role == $role and (.attempt | tostring) == $attempt) and any(.roles_returned[]; .role == $role and (.attempt | tostring) == $attempt and (.status == "returned" or .status == "done"))' <<< "$_RECORD" >/dev/null ||
    { echo "! BLOCKED — blind-solve attempt is not the current successful return"; exit 1; }
# Promotion writes the supplied handoff path and uses the normal Bash permission flow.
python -I "$PLUGIN_ROOT/bin/run_record.py" role-output promote --canonical "$RUN_DIR/foundry--blind-solve.md" --attempt "$ROLE_ATTEMPT" || exit $?
```
