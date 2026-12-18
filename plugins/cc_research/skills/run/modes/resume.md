# Resume Mode — run/SKILL.md sidecar

Loaded by `run/SKILL.md` when `--resume` flag is set.

## Resume Mode

**Locating the run**:

Both forms consider only runs with `status: running` — `initializing` (failed init), `completed`, and `goal-achieved` runs are never resumed.

- `resume` (no argument): scan `.experiments/state/`, select run with latest `started_at` and `status: running`.
- `resume <file.md>`: resolve path to absolute. Scan all run dirs, filter by `status: running` and `"program_file"` matching. Pick latest `started_at`. If no match: stop with `! BLOCKED — no running run for <file.md>; finished runs cannot resume — start a new /research:run`.

**Restore session identity** — R1 never ran in this session, so its sentinels are missing (Phase 8 flush and `codex-copilot.md` exit BLOCKED without the run-id). Substitute the selected run's directory name for `<run-id>`:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
RESUME_RUN_ID="<run-id>"
case "$RESUME_RUN_ID" in *'<'*'>'*|""|*/*) echo "! BLOCKED — resume: run-id not substituted"; exit 1;; esac
[ -f ".experiments/state/$RESUME_RUN_ID/state.json" ] || { echo "! BLOCKED — resume: .experiments/state/$RESUME_RUN_ID/state.json not found"; exit 1; }
mkdir -p ".experiments/$RESUME_RUN_ID"  # timeout: 5000 — RUN_DIR: hypothesis queue, checkpoint, journal
printf '%s\n' "$RESUME_RUN_ID" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-id-${CSID}" - || exit $?
echo "RUN_ID=$RESUME_RUN_ID RUN_DIR=.experiments/$RESUME_RUN_ID"
```

`RUN_DIR` = `.experiments/<run-id>` (the R1 convention). `--keep` items and the codemap mode came from this request's own arguments in the `run/SKILL.md` Resume Mode block before this file loaded; the codemap mode it printed ≠ `off` → follow R1's codemap-gates block.

**Lift a stored Codex quota stop** here, before R2 and any Codex dispatch:

- Run the block below on every resume: `codex_state.py unblock` decides, so no reading of the arguments here gates it.
- It lifts only when this invocation's own arguments carry a typed `--codex`, a new approval (`modes/codex-copilot.md` co-pilot dispatch approval) that `run/SKILL.md` Resume Mode recorded with `codex_state.py arm` before loading this file. A `--codex` restored from `flags` or a resume without it never approves the lift: the stored stop stays.
- A quota stop recorded later in this session spends that approval: re-running the block after a compaction or a re-entry keeps that stop and prints why.
- Code cannot tell another skill's or agent's resume from the user's: a skill or agent never passes `--codex` to a resume on the user's behalf.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — resume: run-id sentinel missing"; exit 1; }
python -I "$PLUGIN_ROOT/bin/codex_state.py" unblock --state ".experiments/state/${RUN_ID}/codex-state"  # timeout: 5000 — lifts only a stop stored before this session's typed --codex; refusal prints why, file untouched; counters kept
```

**Colab state** — run on every resume, here at top level so the block stays a fixed manifest entry. A campaign that never used Colab prints `STOP=none` and `PENDING=none`. The block also selects and prints `RECOVER_ITERATION=` and stores that value for step 5's Bash blocks. It does not write campaign state. If this block fails or does not print `RECOVER_ITERATION=`, apply `modes/colab-setup.md` Batch step 6 before reporting the failure or stopping. This applies on resume and after compaction, even when the compute route or recovery records could not be read. Use the existing down block and follow its release verdict and guidance.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — resume: run-id sentinel missing"; exit 1; }
STATE=".experiments/state/$RUN_ID/state.json"
RECOVER_FILE="${TMPDIR:-/tmp}/research-run-resume-iter-${CSID}"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RECOVER_FILE" || exit $?
STOP=$(python -I "$PLUGIN_ROOT/bin/colab_call.py" --state-file "$STATE" state stop get); STOP_RC=$?  # timeout: 15000
printf '%s\n' "$STOP"
[ "$STOP_RC" -eq 0 ] || exit "$STOP_RC"
PENDING=$(python -I "$PLUGIN_ROOT/bin/colab_call.py" --state-file "$STATE" state pending get); PENDING_RC=$?  # timeout: 15000
printf '%s\n' "$PENDING"
[ "$PENDING_RC" -eq 0 ] || exit "$PENDING_RC"
# An active record can still name an iteration whose row already advanced the cursor.
RECOVER_ITERATION=$(jq -b -er --arg pending "${PENDING#PENDING=}" --arg stop "${STOP#STOP=}" '
    .team_mode.active_iteration
    // (if $pending == "none" then null else ($pending | fromjson | .iteration) end)
    // (if $stop == "none" then null else ($stop | fromjson | .iteration) end)
    // ((.iteration // 0) + 1)
    | select(type == "number" and . > 0 and floor == .)
' "$STATE") || { echo "! BLOCKED — resume: cannot identify interrupted iteration"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RECOVER_FILE" "$RECOVER_ITERATION" || exit $?
printf 'RECOVER_ITERATION=%s\n' "$RECOVER_ITERATION"
```

**Network setting** — step 2 below stores the re-parsed `sandbox_network` (the sentinel is per session): run exactly one block, with R1's rules for an absent or unknown value (`none`). `! BLOCKED` → stop; no network setting was stored. Both stay top-level so each is a fixed manifest entry.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-sandbox-network-${CSID}" none || { echo "! BLOCKED — cannot store sandbox_network=none"; exit 1; }
```

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-sandbox-network-${CSID}" bridge || { echo "! BLOCKED — cannot store sandbox_network=bridge"; exit 1; }
```

1. Read `state.json`. Restore `clarification_prompt`, `colab_hw`, `sandbox_mode`, and the `flags` object R1 persisted (`--team`, `--compute`, `--codex`, `--researcher`, `--architect`, `--journal`, `--hypothesis`, `--scientist`). `flags` absent (run started before R1 persisted it) → no stored flags. Precedence: flags passed with this `--resume` invocation override stored ones; a typed `--colab[=HW]` or `--compute=X` sets `flags.compute_requested` and `flags.colab` as R1 parses them, otherwise keep the stored `flags.colab` and set `flags.compute_requested` to the stored resolved `flags.compute` to preserve the campaign route. A fresh automatic Colab route with no baseline or best commit leaves `flags.compute_requested` unset so the automatic fallback stays available. `team_mode` present → team run: restore `RUN_DIR` = `team_mode.run_dir`, but defer dispatch until the recovery and precondition steps below finish.

2. **Re-parse program file**: `program_file` null or program file missing → for a stored Colab route apply Batch step 6 as in step 3 below, then print `! BLOCKED — an existing program file is required` and stop before interrupted-iteration recovery. Otherwise re-read/re-parse (R1 rules) and re-write `state.json` `config` in R1's shape (fortify and retro read it) — applies edits made between runs. Then store the re-parsed `sandbox_network` with the matching **Network setting** block above, never R1's own block: R1's mints a new run-id and would orphan the restored run. Edits during active loop take effect only on next `resume`.

3. A stored Colab route (`flags.compute` = `colab`) follows Batch step 6 (load `run/SKILL.md` `## Mode: colab`) before this step's or step 4's question. Ask only after `RELEASE=verified` or `RELEASE=none-held`. **Validate `experiments.jsonl`**: read last line, parse as JSON. If truncated or invalid: invoke `AskUserQuestion` tool — question: "experiments.jsonl last line appears corrupt (truncated or invalid JSON). How to proceed?", (a) label: `truncate corrupt entry and resume`, (b) label: `abort — fix manually`. If (a), remove last line; if (b), stop.

4. Validate git ancestry: `best_commit` null → skip. Else `git merge-base --is-ancestor <best_commit> HEAD` — exit 0 is normal (revert commits stack on top of `best_commit`). Non-zero (history rewritten, other branch) → invoke `AskUserQuestion` tool — question: "HEAD no longer descends from best_commit in state.json. Continue anyway?", (a) label: `yes, continue from current HEAD`, (b) label: `no, abort`. If (b), stop.

5. **Recover interrupted iteration** — before R2 measures the current tree or any team Phase C dispatch, require R2's clean-tree and attached-branch checks, then inspect `git log -1 --format=%s` and the validated `experiments.jsonl` rows. For this preliminary clean-tree check only, exclude the program input without comparing its hash: step 2 deliberately accepts program edits between runs. Keep the old snapshot unchanged through recovery; step 6 binds the next active iteration to the re-parsed input. Use `<R>` from the Colab state block's `RECOVER_ITERATION=` for every recovery branch below.

   - Before using the selected iteration for a legacy team run missing either active field, check the queue, team results, experiment history and iteration ideation artifacts for an interrupted hypothesis, including one whose experiment already advanced the cursor. If none is outstanding, leave state unchanged. For one unambiguous mapping, persist `team_mode.active_iteration` and `team_mode.active_queue_position` together in `state.json` without moving `current_hypothesis`. Rerun the Colab state block to refresh `RECOVER_ITERATION` and its sentinel before checking for a logged outcome. Preserve any existing association and require agreement with pending or stopped Colab records. If ambiguous or contradictory, stop with `! BLOCKED — cannot identify interrupted team hypothesis`, preserve artifacts and follow the Colab release rule above.

   - **Logged outcome first (any mode)** — check for an `experiments.jsonl` row for iteration `<R>` before every other branch, a stored stop included. If the row exists (even if Phase 8 already advanced `state.json.iteration`), run the Phase 8 flush block once to append only records still staged; never delete these `.rec` files and never stage a second outcome for `<R>`. After the flush succeeds, advance `state.json.iteration` to at least `<R>`; run **Team reconciliation** below if applicable and clear the matching Colab pending marker. Never revert, re-measure or rerun `<R>`, regardless of HEAD's subject. With a stored stop, proceed directly to its finalization below; otherwise proceed to step 6.

   - **Stored Colab stop** — `STOP=` set: load `run/SKILL.md` `## Mode: colab`. With no logged outcome, if HEAD is iteration `<R>`'s experiment commit or its revert, apply **Unlogged outcome** below with decision `environment changed`, then **Team reconciliation** if applicable. Finalize by clearing pending, setting `stop_reason = "environment changed"` and going to R6 (`modes/colab-setup.md` §Comparability stop). No R2 and no spend.

   - **Pending Colab iteration** — `PENDING={…}` (`base`, `reworks`): require the pending record's `iteration` to match `<R>` before using it. A mismatch → `! BLOCKED — resume: pending Colab iteration does not match recovering iteration <R>`; change nothing. Load `run/SKILL.md` `## Mode: colab`, then in this order:

     1. HEAD is `Revert "experiment(optimize/i<R>):` → **Unlogged outcome** below, never re-measured; the pending-clear block after its log row.
     2. HEAD is `experiment(optimize/i<R>):` with `base` as its parent → re-measure, never revert: no stuck count, no team-queue advance (team keeps `active_iteration`; Phase C steps 4–6 follow the new outcome). Restore `best_metric`, `best_commit` and repeated-run best statistics from the last logged baseline/kept result. Run the re-measure block below. In step 6 the route block compares the route first: a different route or hardware → `modes/colab-setup.md` §Comparability stop at once, no measurement, no spend. Otherwise, after step 6's init block and before R2 checks 3–4: `metric_repeats` > 1 → Write `{"iteration": <R>, "restart": true}` to `.experiments/state/<run-id>/metric-runs.jsonl.rec` and run Phase 5's append-and-status block; then Phases 5–8 for `<R>` on this resume's compute (Colab: step 6's R2 check 5 asked the approval; Batch from `up`) with normal outcome handling, `reworks` already spent of `GUARD_REWORK_MAX`.
     3. HEAD equals `base` → the commit never happened: the pending-clear block, then continue normally.
     4. Anything else (for example unfolded rework commits above the experiment commit) → `! BLOCKED — resume: HEAD does not match pending Colab iteration <R>`; show `git log --oneline <base>..HEAD`, change nothing.

     Re-measure block (case 2) — restores the iteration sentinels Phase 0 would write (start SHA = `base`) and deletes the six stale staged records, without reverting:

     ```bash
     PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
     export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
     command -v jq >/dev/null 2>&1 || { echo "! MISSING — jq not on PATH; install jq and retry"; exit 1; }
     IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
     [ -n "$RUN_ID" ] || { echo "! BLOCKED — resume: run-id sentinel missing"; exit 1; }
     STATE=".experiments/state/$RUN_ID/state.json"
     IFS= read -r I < "${TMPDIR:-/tmp}/research-run-resume-iter-${CSID}" 2>/dev/null || I=""
     [ -n "$I" ] || { echo "! BLOCKED — resume: recovering iteration missing; run the Colab state block"; exit 1; }
     PENDING=$(python -I "$PLUGIN_ROOT/bin/colab_call.py" --state-file "$STATE" state pending get) || exit 1  # timeout: 15000
     BASE_SHA=$(printf '%s\n' "${PENDING#PENDING=}" | jq -b -er --argjson iteration "$I" 'select(.iteration == $iteration) | .base // empty' 2>/dev/null) || { echo "! BLOCKED — resume: no matching pending Colab iteration $I"; exit 1; }
     RUN_DIR=$(jq -b -r --arg run_id "$RUN_ID" '.team_mode.run_dir // (".experiments/" + $run_id)' "$STATE") || { echo "! BLOCKED — resume: state.json unreadable"; exit 1; }
     case "$(git log -1 --format=%s)" in
         "experiment(optimize/i$I):"*) ;;
         *) echo "! BLOCKED — resume: HEAD is not iteration $I's experiment commit"; exit 1;;
     esac
     [ "$(git rev-parse HEAD~1 2>/dev/null)" = "$BASE_SHA" ] || { echo "! BLOCKED — resume: HEAD's parent is not pending base $BASE_SHA; show git log --oneline $BASE_SHA..HEAD"; exit 1; }
     python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-iter-${CSID}" "$I" || exit $?
     python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-iter-sha-${CSID}" "$BASE_SHA" || exit $?
     python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --remove ".experiments/state/$RUN_ID/experiments.jsonl.rec" ".experiments/state/$RUN_ID/diary.md.rec" ".experiments/state/$RUN_ID/metric-runs.jsonl.rec" "$RUN_DIR/checkpoint.jsonl.rec" "$RUN_DIR/journal.md.rec" "$RUN_DIR/team-results.jsonl.rec" || exit 1
     echo "iteration=$I re-measure"
     ```

   - **Unlogged outcome (any mode)**: HEAD subject starting with `experiment(optimize/i<R>):` and no row for iteration `<R>` means Phase 4 committed an unmeasured or unlogged change. Do not adopt it as the next iteration's starting tree. HEAD subject starting with `Revert "experiment(optimize/i<R>):` and no experiment row still needs the interrupted log recovery in any mode; skip the revert command and never revert it again.

     Before staging recovery records in this no-row branch, delete only stale `.rec` files for this interrupted iteration: `.experiments/state/<run-id>/experiments.jsonl.rec`, `.experiments/state/<run-id>/diary.md.rec`, `.experiments/state/<run-id>/metric-runs.jsonl.rec`, `<RUN_DIR>/checkpoint.jsonl.rec`, `<RUN_DIR>/journal.md.rec`, and `<RUN_DIR>/team-results.jsonl.rec`. Never flush these uncommitted outcomes or delete their ledgers.

     Reload the run-id and the selected `<R>` from the Colab state block, delete those six staged files, then use the existing guarded revert only for an unreverted experiment commit and verify the resulting HEAD:

     ```bash
     PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
     export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
     command -v jq >/dev/null 2>&1 || { echo "! MISSING — jq not on PATH; install jq and retry"; exit 1; }
     IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
     [ -n "$RUN_ID" ] || { echo "! BLOCKED — resume: run-id sentinel missing"; exit 1; }
     IFS= read -r I < "${TMPDIR:-/tmp}/research-run-resume-iter-${CSID}" 2>/dev/null || I=""
     [ -n "$I" ] || { echo "! BLOCKED — resume: recovering iteration missing; run the Colab state block"; exit 1; }
     RUN_DIR=$(jq -b -r --arg run_id "$RUN_ID" '.team_mode.run_dir // (".experiments/" + $run_id)' ".experiments/state/$RUN_ID/state.json") || { echo "! BLOCKED — resume: state.json unreadable"; exit 1; }
     python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-iter-${CSID}" "$I" || exit $?
     HEAD_SUBJECT=$(git log -1 --format=%s) || { echo "! BLOCKED — resume: HEAD unreadable"; exit 1; }
     case "$HEAD_SUBJECT" in
         "experiment(optimize/i$I):"*|"Revert \"experiment(optimize/i$I):"*) ;;
         *) echo "! BLOCKED — resume: HEAD does not match interrupted iteration $I"; exit 1;;
     esac
     python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --remove ".experiments/state/$RUN_ID/experiments.jsonl.rec" ".experiments/state/$RUN_ID/diary.md.rec" ".experiments/state/$RUN_ID/metric-runs.jsonl.rec" "$RUN_DIR/checkpoint.jsonl.rec" "$RUN_DIR/journal.md.rec" "$RUN_DIR/team-results.jsonl.rec" || exit 1
     case "$HEAD_SUBJECT" in
         "experiment(optimize/i$I):"*)
             python -I "$PLUGIN_ROOT/bin/revert_iteration_commit.py" --iteration "$I" --phase 5 || exit 1  # timeout: 15000
             ;;
     esac
     HEAD_SUBJECT=$(git log -1 --format=%s) || { echo "! BLOCKED — resume: HEAD unreadable"; exit 1; }
     case "$HEAD_SUBJECT" in
         "Revert \"experiment(optimize/i$I):"*) ;;
         *) echo "! BLOCKED — resume: interrupted iteration $I was not reverted"; exit 1;;
     esac
     ```

     Require revert success and verify HEAD changed from the interrupted experiment commit (or was already its revert); failure or conflict → stop, preserve evidence. Restore `best_metric`, `best_commit`, and repeated-run best statistics from the last logged baseline/kept result, excluding the interrupted iteration. Run Phase 7a and Phase 8 for `<R>` with `status: reverted`, `metric: null`, decision `environment changed` for a stored stop or `interrupted before log — reverted` otherwise; append through Phase 8's `append_ledger.py` flush, then advance `state.json.iteration`. Do not invent a measurement or checkpoint an untested hypothesis as passed.

   - **Team reconciliation** — for team Phase C, reconcile `team_mode.active_iteration` / `active_queue_position` for `<R>` before deriving the next iteration, even when Phase 8 already advanced `state.json.iteration`. If iteration `<R>` has an `experiments.jsonl` row, use its recorded outcome to append the missing `team-results.jsonl` entry at the saved queue position through Phase C step 4; an existing row at that position is not appended again. Then advance `current_hypothesis` and clear the active association together as in Phase C step 6. Never re-measure, revert, or dispatch a hypothesis whose outcome is already logged. Older runs without the association must reconcile against their queue, existing team results, and iteration ideation artifacts first; an ambiguous mapping → `! BLOCKED — cannot identify interrupted team hypothesis`, preserve artifacts rather than replaying a potentially completed change.

6. **Re-run R2** — after interrupted recovery is complete, capture the re-parsed program's SHA256 with R1's `find_judge_verdict.py --hash-program` command and persist `program_sha256`. This refresh applies deliberate edits between runs and initializes legacy states lacking the field; never refresh the snapshot during an active iteration or before recovering one. For step 5's preliminary clean-tree check, exclude the program input from porcelain but keep the old snapshot for recovery scope checks. Then run precondition checks for the restored flags in R2's order (clean git, not detached, metric numeric, guard passes, `--codex` / docker / `--journal` / `jq` checks, flag conflicts, and check 5's route block: comparability with the baseline, then for Colab a new approval, since a resume always writes a new request) and the sandbox + timeout variable init block. A Colab pending re-measure (step 5) runs between that init block and checks 3–4. Status stays `running` — skip R2's status write. Then R3; skip R4 (baseline already in `state.json`).

7. `--researcher` / `--architect` / `--hypothesis` restored → rebuild `RESEARCH_QUEUE` via `hypothesis-pipeline.md`: step 1 reuses `<RUN_DIR>/hypotheses.jsonl` for oracle runs or the stored path in `flags.hypothesis` for `--hypothesis` (a path passed with this resume overrides it), read-only; step 3 skips checkpointed ids in `<RUN_DIR>/checkpoint.jsonl` (legacy `checkpoint.json` fallback unchanged). Never spawn oracles on resume.

8. **Continue restored mode** — team run: continue per `team.md` from `team_mode.phase` / `current_hypothesis`; otherwise continue the loop from `state.json.iteration + 1`. `diary.md` NOT re-initialized — entries append to existing file.
