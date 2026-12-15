<!-- oss:resolve Steps 5-7 — executed via: cat $_OSS_RESOLVE/modes/conflict-resolution.md; execute -->

<!-- fragment — no <workflow> wrapper; executed inline by SKILL.md -->

<!-- Input: PR branch checked out (Step 4 complete), $MERGE_BASE, $HEAD_REF, $BASE_REF, $BASE_REPO_OWNER -->

<!-- Output: conflicts resolved or NO_CONFLICTS_FOUND=true set -->

> **Three dispatch points, not one pass** (`run-coordination.md` §Run structure). Step 5 runs in Run 1 right after Step 4, in the turn that spawned `INTEL_AGENT` — it needs only the checked-out branch. Steps 6–7a run in Run 2, after the Step 3d answers: Step 6 in the fan's first response, the 7a spawn in the same response as the Phase 1 early-wave spawns (never before the Step 3d picker — the findings table is a single stream with no agent beside it). Step 7b is collected at the Step 7b join, whenever the envelope lands, before C1 and Phase 2. Execute each part when its point is reached; never run all three back to back.

## Step 5: Conflict detection

> Run 1, beside the intel agent.

```bash
# MERGE_HEAD sentinel — git status --porcelain does not expose in-progress merge reliably
MERGE_HEAD_FILE="$(git rev-parse --git-dir)/MERGE_HEAD" # timeout: 3000
test -f "$MERGE_HEAD_FILE" && echo "MERGING" || echo "clean"
```

**Case A — MERGING** (`MERGE_HEAD` present — prior `git merge` left markers): work with existing markers, but first check the target branch has not moved since that merge started:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
# fresh shell (Check 43): reload the base Step 4 persisted unless the caller bound it
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
[ -n "${BASE_REF:-}" ] || { IFS= read -r BASE_REF < "${TMPDIR:-/tmp}/resolve-base-ref-${CSID}" 2>/dev/null || BASE_REF=""; }
[ -n "$BASE_REF" ] || { echo "! BLOCKED — Step 5: BASE_REF unresolved — cannot judge the in-progress merge"; exit 1; }
git fetch origin "$BASE_REF" || echo "⚠ fetch origin/$BASE_REF failed — cannot tell whether the target moved"  # timeout: 6000
# a merge of anything but the target branch is not this run's merge: committing it would land foreign changes under the PR
git merge-base --is-ancestor MERGE_HEAD "origin/$BASE_REF" 2>/dev/null \
    || { echo "! BLOCKED — The in-progress merge is not a merge of origin/$BASE_REF — abort it (git merge --abort) or finish it yourself, then re-run /oss:resolve"; exit 1; }  # timeout: 3000
[ "$(git rev-parse MERGE_HEAD)" = "$(git rev-parse "origin/$BASE_REF" 2>/dev/null)" ] \
    || echo "⚠ origin/$BASE_REF moved since this merge started — finish it, then re-run /oss:resolve to merge the newer target"  # timeout: 3000
_BEFORE=$(git rev-parse --verify HEAD) && _BASE_HEAD=$(git rev-parse --verify MERGE_HEAD) \
    && printf 'base %s %s\n' "$_BEFORE" "$_BASE_HEAD" >> "${TMPDIR:-/tmp}/resolve-remote-imports-${CSID}" \
    || { echo "! BLOCKED — could not record the base being merged for the final remote comparison"; exit 1; }
IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" 2>/dev/null || IMPL_DIR=""
[ -z "$IMPL_DIR" ] || jq -bcn --arg before "$_BEFORE" --arg after "$_BASE_HEAD" '{before: $before, after: $after}' |
    python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$IMPL_DIR" --decision remote-import-base --step step-5 --value-stdin || { echo "! BLOCKED — run record refused the write (reason above); the remote-imports sentinel stays the live state"; exit 1; }  # timeout: 5000
git diff --name-only --diff-filter=U  # timeout: 3000
```

The last line lists the conflicted files Step 7a needs. Skip to Step 7a.

**Case B — not MERGING**:

Pull latest state, both branches, before merging — the source (PR) branch **and** the target branch:

```bash
# fresh shell (Check 43): reload refs Step 4 persisted unless the caller bound them; also re-run from Step 9.0
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
[ -n "${BASE_REF:-}" ] || { IFS= read -r BASE_REF < "${TMPDIR:-/tmp}/resolve-base-ref-${CSID}" 2>/dev/null || BASE_REF=""; }
[ -n "${HEAD_REF:-}" ] || { IFS= read -r HEAD_REF < "${TMPDIR:-/tmp}/resolve-head-ref-${CSID}" 2>/dev/null || HEAD_REF=""; }
[ -n "${FORK_REMOTE:-}" ] || { IFS= read -r FORK_REMOTE < "${TMPDIR:-/tmp}/resolve-fork-remote-${CSID}" 2>/dev/null || FORK_REMOTE=""; }
[ -n "$BASE_REF" ] && [ -n "$HEAD_REF" ] || { echo "! BLOCKED — Step 5: BASE_REF/HEAD_REF unresolved — refusing to merge an unknown target"; exit 1; }
# 1. update source branch (ff-only; non-ff = force-pushed, use local)
[ -n "${REMOTE_HEAD_REF:-}" ] || { IFS= read -r REMOTE_HEAD_REF < "${TMPDIR:-/tmp}/resolve-remote-head-ref-${CSID}" 2>/dev/null || REMOTE_HEAD_REF=""; }
[ -n "$REMOTE_HEAD_REF" ] || { echo "! BLOCKED — remote PR head unresolved"; exit 1; }
_IMPORTS="${TMPDIR:-/tmp}/resolve-remote-imports-${CSID}"
_BEFORE=$(git rev-parse --verify HEAD) || exit 1
# An unmatched pull-start leaves the final comparison unverified if this call is interrupted.
printf 'pull-start %s %s\n' "$_BEFORE" "$_BEFORE" >> "$_IMPORTS" || exit 1
git pull "${FORK_REMOTE:-origin}" "$REMOTE_HEAD_REF" --ff-only 2>/dev/null \
    || echo "⚠ PR branch not fast-forwardable — proceeding with local state"  # timeout: 6000
_AFTER=$(git rev-parse --verify HEAD) || exit 1
printf 'pull-end %s %s\n' "$_BEFORE" "$_AFTER" >> "$_IMPORTS" || exit 1
# 2. update target branch — remote-tracking ref (required), then the local branch (ff-only, best effort)
git fetch origin "$BASE_REF" || { echo "! BLOCKED — fetch origin/$BASE_REF failed — cannot guarantee base is current; check network/auth and retry"; exit 1; }  # timeout: 6000
if git show-ref --verify --quiet "refs/heads/$BASE_REF"; then
    git fetch . "origin/$BASE_REF:$BASE_REF" 2>/dev/null \
        || echo "⚠ local $BASE_REF not updated (diverged, or checked out in another worktree) — merging origin/$BASE_REF, which is current"
fi  # timeout: 3000
# 3. merge — no-commit to inspect conflicts before finalizing
_BASE_HEAD=$(git rev-parse --verify "refs/remotes/origin/$BASE_REF^{commit}") || exit 1
printf 'base %s %s\n' "$_AFTER" "$_BASE_HEAD" >> "$_IMPORTS" || exit 1
git merge "$_BASE_HEAD" --no-commit --no-ff -m "Merge remote-tracking branch 'origin/$BASE_REF' into $HEAD_REF"; _MERGE_RC=$?  # timeout: 6000
# rc!=0 with no MERGE_HEAD = merge refused (dirty tree, unrelated histories), not "no conflicts"; rc 0 with no MERGE_HEAD = already up to date
if [ -f "$(git rev-parse --git-dir)/MERGE_HEAD" ]; then echo "MERGE_STATE=in-progress"
elif [ "$_MERGE_RC" = 0 ]; then echo "MERGE_STATE=up-to-date"
else echo "! BLOCKED — git merge origin/$BASE_REF refused (rc=$_MERGE_RC) and left no merge in progress — fix the cause printed above, then re-run"; exit 1; fi
# 4. conflicted files, same call — merge exits 1 on conflict, this line still runs
git diff --name-only --diff-filter=U  # timeout: 3000
```

The merge always uses the freshly fetched `origin/$BASE_REF`, never the local `$BASE_REF`, so a stale or diverged local target branch never leaks into the PR. The local update keeps the maintainer's own target branch in step with what was merged; `git fetch .` is fast-forward only and never touches a branch that is checked out, so it cannot rewrite local work.

The block's last line lists the conflicted files — no second call.

### 5a: Create per-conflict tasks

For each conflicted file, create task **before touching any file** — every file's `TaskCreate` in **one response**, riding with the next real tool call:

```text
TaskCreate(
  subject="Resolve conflict: <filepath> — PR #<number>",
  description="Merge conflict in <filepath> from merging origin/<BASE_REF> into <HEAD_REF>. Must be completed before action-item implementation begins.",
  activeForm="Resolving conflict: <filepath>"
)
```

Store returned task ID alongside each file path as `conflict_task_id`. Print conflict task table:

```markdown
### Merge Conflicts — PR #<number>

| File | Task | Status |
|------|------|--------|
| src/foo.py | #<task_id> | pending |
| config.yaml | #<task_id> | pending |
```

Write the file→task map in one Write tool call to `$IMPL_DIR/conflict-tasks.tsv` (`<filepath>\t<task_id>` per row): the task ids are orchestrator-held and a compaction in the Run 2 fan would otherwise lose them.

> **Invariant**: all conflict tasks `completed` before C1 and Phase 2 (Phase 1's early wave runs first). Upfront creation keeps each conflict scoped, independently reversible.

No conflicted files → `MERGE_STATE=in-progress`: complete the merge here; `MERGE_STATE=up-to-date`: nothing to commit, skip the commit:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" 2>/dev/null || IMPL_DIR=""
IFS= read -r BASE_REF < "${TMPDIR:-/tmp}/resolve-base-ref-${CSID}" 2>/dev/null || BASE_REF=""
IFS= read -r PR_HEAD_OID < "${TMPDIR:-/tmp}/resolve-pr-head-oid-${CSID}" 2>/dev/null || PR_HEAD_OID=""
export RESOLVE_APPROVED_HOOKS=""
if [ -n "$IMPL_DIR" ] && [ -f "$IMPL_DIR/approved-hooks.txt" ]; then
    python -I "$PLUGIN_ROOT/bin/resolve_commit_hooks.py" --refresh-approval --base "origin/$BASE_REF" --head "$PR_HEAD_OID" --approved-file "$IMPL_DIR/approved-hooks.txt" --decision-file "$IMPL_DIR/hooks-decision.txt" || { : > "$IMPL_DIR/approved-hooks.txt"; printf 'stale\n' > "$IMPL_DIR/hooks-decision.txt"; echo "⚠ hook approval refresh failed — hooks stay disabled for the rest of this run"; }  # timeout: 30000
    RESOLVE_APPROVED_HOOKS=""; IFS= read -r RESOLVE_APPROVED_HOOKS < "$IMPL_DIR/approved-hooks.txt" || [ -n "$RESOLVE_APPROVED_HOOKS" ] || RESOLVE_APPROVED_HOOKS=""
    _HOOKS=approved; [ -s "$IMPL_DIR/approved-hooks.txt" ] || _HOOKS=disabled
    jq -bcn --arg v "$_HOOKS" '$v' | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$IMPL_DIR" --decision hooks --step step-5 --value-stdin || { echo "! BLOCKED — run record refused the write (reason above); approved-hooks.txt stays the live state"; exit 1; }  # timeout: 5000
fi
python -I "$PLUGIN_ROOT/bin/resolve_commit_hooks.py" --commit-merge # timeout: 600000
```

**Hook approval before every merge commit.** The merge can change hook inputs after the approval was recorded (a base-side `package.json` bump), and a digest that no longer matches refuses the commit and leaves the merge pending. So each merge-commit block (this one, Step 7b's, and both again when Step 9.0 re-merges) first runs `resolve_commit_hooks.py --refresh-approval` and prints one `hooks-refresh=` line:

- `pending` (hook question not answered yet) or `disabled` (hooks off): nothing changes; the merge commits with hooks disabled.
- `current`: the recorded digest still matches; the approved hooks run.
- `refreshed`: the helper's own `run` (`hooks-decision.txt` says `run`) is decided again on the merged tree and its new digest recorded; base-side edits never count, while any hook input the checked-out branch commits (PR commits pulled after the recorded head, this run's own commits) or that conflict resolution staged differently from both sides does.
- `stale`: every other approval whose hooks changed (a user's answer, a re-decision that now asks, a failed inspection or refresh) is set aside: `approved-hooks.txt` is emptied and `hooks-decision.txt` says `stale`. The merge and every later commit of this run go ahead with hooks disabled, no question is asked, and the final report's `Repository hooks` line says so. Unapproved hook bytes never run, and the merge is never left uncommitted for a stale approval.

Report clean merge (or already up to date). Steps 6–7 and the Step 7b join become no-ops — return to Run 1 (await the `INTEL_AGENT` envelope, then Step 3c).

! BLOCKED — More than 20 conflicted files → abort and stop:

```bash
git merge --abort
```

`AskUserQuestion` whose question text itself carries the count and every conflicted path the Step 5 block listed, one per line (`<N> files conflict — merge aborted:` then the paths) — never as reply text before the call: 5.5-family models may return reply text written before a tool call as an empty progress update. Options:

- (a) "Retry with base only — merge origin/$BASE_REF in batches (manual)" — re-attempt merge in chunks outside this workflow
- (b) "Open PR in browser for manual resolution" — `gh pr view <PR#> --web`
- (c) "Stop — merge aborted" — workflow complete; branch left on $SAVED_BRANCH

## Step 6: Distill conflict context

> Run 2, first response of the fan (SKILL.md Step 7b join) — after the Step 3d answers, long after `INTEL_AGENT` returned.

### 6a: Source-branch intent

Use Step 3b motivation as primary lens — the 2–3 sentence synthesis `INTEL_AGENT` wrote, where thread consensus outranks the PR body. This is the dependency that keeps Steps 6–7 out of the earlier overlap; never substitute a git-log-only reading of intent for it. Additionally, one call collects both 6a's source-branch intent and 6b's target-branch drift:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# fresh shell (Check 43) — reload refs Step 4 persisted; bare $BASE_REF/$HEAD_REF are unbound in a new Bash call
IFS= read -r BASE_REF < "${TMPDIR:-/tmp}/resolve-base-ref-${CSID}" 2>/dev/null || BASE_REF=""
IFS= read -r HEAD_REF < "${TMPDIR:-/tmp}/resolve-head-ref-${CSID}" 2>/dev/null || HEAD_REF=""
[ -n "$BASE_REF" ] && [ -n "$HEAD_REF" ] || { echo "! BLOCKED — Step 6: BASE_REF/HEAD_REF sentinels missing — cannot distill conflict context"; exit 1; }
MERGE_BASE=$(git merge-base "origin/$BASE_REF" "$HEAD_REF") # timeout: 3000
echo "## 6a: what HEAD_REF added"
git log "$MERGE_BASE..$HEAD_REF" --oneline --no-merges
git diff "$MERGE_BASE" "$HEAD_REF" --stat
echo "## 6b: target drift since merge-base"
git log "$MERGE_BASE..origin/$BASE_REF" --oneline --no-merges
SOURCE_LAST_TIME=$(git log "$HEAD_REF" -1 --format="%ci")
echo "## 6b: commits the contributor never saw"
git log "origin/$BASE_REF" --after="$SOURCE_LAST_TIME" --oneline  # timeout: 9000
```

6a one-sentence summary: which files/modules PR owns, what it changes.

### 6b: Target-branch drift (the "surprises")

From the same call's `## 6b` sections. One-sentence summary: independent base changes after contributor's last commit — preserve unconditionally

## Step 7: Resolve per conflicted file

### 7a: Spawn sw-engineer

Run the allocation fence before the spawn response, including when a later base sync restarts conflict resolution. Use the printed attempt, batch, agent name and envelope path together. An existing watch for the allocated attempt means dispatch may already have started. Stop and recover that dispatch before starting another.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" 2>/dev/null || IMPL_DIR=""
[ -n "$IMPL_DIR" ] || { echo "! BLOCKED — IMPL_DIR sentinel missing; cannot allocate a conflict resolver"; exit 1; }
_RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$IMPL_DIR") || { echo "! BLOCKED — cannot read conflict resolver dispatch history"; exit 1; }
_PREVIOUS=$(jq -bre 'select(.skill == "resolve") | [.roles_spawned[] | select(.role == "conflict-resolver") | .attempt] | first // 0' <<< "$_RECORD") || exit $?
[ "$_PREVIOUS" -eq 0 ] || jq -be --argjson attempt "$_PREVIOUS" 'any(.roles_returned[]; .role == "conflict-resolver" and .attempt == $attempt)' <<< "$_RECORD" >/dev/null || { echo "! BLOCKED — recover the current conflict resolver dispatch before allocating another"; exit 1; }
CONFLICT_ATTEMPT=$((_PREVIOUS + 1))
CONFLICT_BATCH=conflict; CONFLICT_AGENT=conflict-resolver; CONFLICT_ENVELOPE="$IMPL_DIR/conflict-envelope.json"
if [ "$CONFLICT_ATTEMPT" -gt 1 ]; then
    CONFLICT_BATCH="conflict.attempt-$CONFLICT_ATTEMPT"; CONFLICT_AGENT="conflict-resolver-attempt-$CONFLICT_ATTEMPT"
    CONFLICT_ENVELOPE="$IMPL_DIR/conflict-envelope.attempt-$CONFLICT_ATTEMPT.json"
fi
_NEW_WATCH="$IMPL_DIR/agent-watch-$CONFLICT_BATCH.tsv"
[ ! -e "$_NEW_WATCH" ] && [ ! -L "$_NEW_WATCH" ] && [ ! -e "$CONFLICT_ENVELOPE" ] && [ ! -L "$CONFLICT_ENVELOPE" ] || { echo "! BLOCKED — conflict resolver dispatch already has watch or envelope evidence; recover it first"; exit 1; }
if [ "$_PREVIOUS" -gt 0 ]; then
    _OLD_ENVELOPE="$IMPL_DIR/conflict-envelope.json"
    [ "$_PREVIOUS" -eq 1 ] || _OLD_ENVELOPE="$IMPL_DIR/conflict-envelope.attempt-$_PREVIOUS.json"
    if [ -e "$_OLD_ENVELOPE" ] || [ -L "$_OLD_ENVELOPE" ]; then
        [ -f "$_OLD_ENVELOPE" ] && [ ! -L "$_OLD_ENVELOPE" ] && [ ! -e "$_OLD_ENVELOPE.superseded" ] && [ ! -L "$_OLD_ENVELOPE.superseded" ] && mv "$_OLD_ENVELOPE" "$_OLD_ENVELOPE.superseded" || { echo "! BLOCKED — cannot retire the previous conflict envelope"; exit 1; }
    fi
fi
printf 'CONFLICT_ATTEMPT=%s\nCONFLICT_BATCH=%s\nCONFLICT_AGENT=%s\nCONFLICT_ENVELOPE=%s\n' "$CONFLICT_ATTEMPT" "$CONFLICT_BATCH" "$CONFLICT_AGENT" "$CONFLICT_ENVELOPE"  # timeout: 5000
```

Spawn `foundry:sw-engineer` (fill brackets from indicated steps):

```markdown
Agent(subagent_type="foundry:sw-engineer", name="<CONFLICT_AGENT>", description="Resolve merge conflicts", prompt="
You are resolving merge conflicts in a checked-out PR branch.

## Conflicted files
<list every file from Step 5 `git diff --name-only --diff-filter=U` output, one per line>

## Contribution motivation (whose intent wins)
<2–3 sentence motivation summary from Step 3b>

## Merge context
### What HEAD_REF added (merge-base log)
<git log $MERGE_BASE..$HEAD_REF --oneline --no-merges output from Step 6a>

### Files changed by this PR (diff stat)
<git diff $MERGE_BASE $HEAD_REF --stat output from Step 6a>

## Instructions
For each conflicted file:
1. Read tool: inspect full file, locate all conflict markers
2. Determine correct resolution using contribution motivation above as priority lens:
   - Contributor's new functionality takes priority for files PR owns (introduced or substantially rewrote)
   - Base's independent refactors and config updates always preserved
   - When both sides changed same logic, blend: keep PR's semantic change while incorporating base's structural update
3. Edit tool: apply targeted replacements removing all conflict markers, producing correct resolved content — do NOT rewrite whole file; minimal targeted replacements only
4. After resolving each file, stage it: git add -- <file>  (timeout: 3000)

Read-only for execution: run no tests and no PR code; this step runs before the PR-code decision is recorded.

Return ONLY a compact JSON envelope — no prose, no explanation:
{\"status\":\"done\",\"resolved\":N,\"staged\":N,\"confidence\":0.N}
")
```

> **Health monitoring** — see SKILL.md §Agent wait discipline. In the spawn response write `$IMPL_DIR/agent-watch-<CONFLICT_BATCH>.tsv` with the row `conflict-resolver<TAB><CONFLICT_ENVELOPE><TAB>900` (first dispatch uses `agent-watch-conflict.tsv`). In the same response run **Roles spawned** from `run-coordination.md` with `WATCH_BATCH` and `WATCH_ATTEMPT` set to the allocated values. On completion, match the notification's agent name to that attempt. Persist the JSON envelope verbatim to its allocated path with the Write tool, then run the watch check and **Roles returned** for that attempt. A superseded notification cannot settle the current attempt. Never poll, sleep or call `ScheduleWakeup`, `ListAgents` or a `Monitor` loop. A current row reported `timed_out` or a current notification without its envelope → ⏱ now, surface partial results and stop before C1 and Phase 2.

> **Turn placement**: spawn this agent in the same response as Phase 1's early-wave challenge spawns (`dispatch-phase1.md`), then end the turn; with no early wave it is the response's only spawn. Never spawn it before the Step 3d picker. The two batches finish independently; each notification is handled as it lands.

### 7b: Verify and complete merge

> The Step 7b join, once this agent's envelope is in hand — whether or not the challenge chunks have landed; C1 and Phase 2 wait for it, Phase 1 does not.

**Resume — run record.** After a compaction, spawn failure or restart at the join, run this block first and use the printed batch, attempt and envelope path for the recorded resolver. A `returned` row for that attempt → parse its printed envelope path. With only a spawn row, run the watch check and **Roles returned** with the printed batch and attempt before deciding. Check refused → stop with the named reason, offer a fresh start, never guess:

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
CONFLICT_ATTEMPT=$(jq -bre '[.roles_spawned[] | select(.role == "conflict-resolver") | .attempt] | first // 0' <<< "$_RECORD") || exit $?
if [ "$CONFLICT_ATTEMPT" -gt 0 ]; then
    CONFLICT_BATCH=conflict; CONFLICT_ENVELOPE="$IMPL_DIR/conflict-envelope.json"
    if [ "$CONFLICT_ATTEMPT" -gt 1 ]; then
        CONFLICT_BATCH="conflict.attempt-$CONFLICT_ATTEMPT"
        CONFLICT_ENVELOPE="$IMPL_DIR/conflict-envelope.attempt-$CONFLICT_ATTEMPT.json"
    fi
    printf 'CONFLICT_ATTEMPT=%s\nCONFLICT_BATCH=%s\nCONFLICT_ENVELOPE=%s\n' "$CONFLICT_ATTEMPT" "$CONFLICT_BATCH" "$CONFLICT_ENVELOPE"
fi
printf '%s\n' "$_RECORD" | jq -bS --arg s roles_spawned '.[$s]'  # timeout: 5000
printf '%s\n' "$_RECORD" | jq -bS --arg s roles_returned '.[$s]'  # timeout: 5000
```

Parse JSON from sw-engineer. Check `resolved == staged` — mismatch = file resolved but not staged → surface before proceeding.

Verify no conflict markers remain and all resolved files staged:

```bash
STILL_CONFLICTED=$(git diff --name-only --diff-filter=U 2>/dev/null)
[ -z "$STILL_CONFLICTED" ] || { echo "! BLOCKED — Unmerged files remain — resolve before continuing: $STILL_CONFLICTED"; exit 1; }  # timeout: 3000
# residual conflict markers in staged content? (--cached = index, not worktree)
git diff --cached --check 2>&1 | grep -qE 'conflict marker' && { echo "! BLOCKED — Conflict markers still present in staged files — re-inspect and re-stage"; exit 1; } || true  # timeout: 3000
# only conflicted files — avoid pulling in unrelated tracked changes
RESOLVED_FILES=$(git diff --cached --name-only 2>/dev/null)
[ -n "$RESOLVED_FILES" ] || { echo "! BLOCKED — No staged files found — sw-engineer may not have staged resolutions"; exit 1; }
```

Complete merge (editor-safe, produces proper 2-parent merge commit; the hook approval is refreshed first, exactly as in Step 5 above, because conflict resolution can stage hook inputs):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" 2>/dev/null || IMPL_DIR=""
IFS= read -r BASE_REF < "${TMPDIR:-/tmp}/resolve-base-ref-${CSID}" 2>/dev/null || BASE_REF=""
IFS= read -r PR_HEAD_OID < "${TMPDIR:-/tmp}/resolve-pr-head-oid-${CSID}" 2>/dev/null || PR_HEAD_OID=""
export RESOLVE_APPROVED_HOOKS=""
if [ -n "$IMPL_DIR" ] && [ -f "$IMPL_DIR/approved-hooks.txt" ]; then
    python -I "$PLUGIN_ROOT/bin/resolve_commit_hooks.py" --refresh-approval --base "origin/$BASE_REF" --head "$PR_HEAD_OID" --approved-file "$IMPL_DIR/approved-hooks.txt" --decision-file "$IMPL_DIR/hooks-decision.txt" || { : > "$IMPL_DIR/approved-hooks.txt"; printf 'stale\n' > "$IMPL_DIR/hooks-decision.txt"; echo "⚠ hook approval refresh failed — hooks stay disabled for the rest of this run"; }  # timeout: 30000
    RESOLVE_APPROVED_HOOKS=""; IFS= read -r RESOLVE_APPROVED_HOOKS < "$IMPL_DIR/approved-hooks.txt" || [ -n "$RESOLVE_APPROVED_HOOKS" ] || RESOLVE_APPROVED_HOOKS=""
    _HOOKS=approved; [ -s "$IMPL_DIR/approved-hooks.txt" ] || _HOOKS=disabled
    jq -bcn --arg v "$_HOOKS" '$v' | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$IMPL_DIR" --decision hooks --step step-7b --value-stdin || { echo "! BLOCKED — run record refused the write (reason above); approved-hooks.txt stays the live state"; exit 1; }  # timeout: 5000
fi
python -I "$PLUGIN_ROOT/bin/resolve_commit_hooks.py" --commit-merge # timeout: 600000
```

Print conflict report:

```markdown
### Conflict Resolution

| File | Strategy | Notes |
|------|----------|-------|
| src/foo.py | Blended | kept PR's new param, adopted base's renamed import |
| config.yaml | Target | unrelated config change from base, PR had no opinion |

**Result**: N files resolved. Merge commit created.
```

Mark all conflict tasks completed — in one response, riding with the merge commit call:

```text
for each (filepath, conflict_task_id) pair from Step 5a: TaskUpdate(task_id=\<conflict_task_id>, status="completed")  — all in one response, beside the merge commit call
```
