<!-- Team mode include: loaded by research:run when --team flag is set -->

<!-- Implements one mode extension: Team Mode (--team flag, Phases A–D) -->

<!-- Triggered from Step R5 of Default Mode when --team is active -->

## Team Mode (`--team`)

**When to trigger**: goal spans multiple optimization axes (e.g., "improve training speed" = model architecture + data pipeline + compute efficiency), OR user passes `--team`.

**Architecture**: two-phase pipeline — parallel hypothesis generation (read-only, no code changes) then sequential implementation on live codebase ordered minimal→largest change scope. No cross-axis conflicts: no worktrees, no cherry-picking; each implementation step sees cumulative state of all prior kept changes.

**Team Mode directory layout**:

- `<RUN_DIR>` (`.experiments/<run-id>/`, the directory R1 created — holds the R0 `hypotheses.jsonl` queue too) — hypothesis artifacts: `hypotheses-<axis-slug>.jsonl`, `hypothesis-analyst-<axis-slug>.md`, `team-queue.jsonl`, `team-results.jsonl`
- `.experiments/state/<run-id>/` — standard iteration artifacts: `ideation-<i>.md`, `diary.md`, `experiments.jsonl`

**Workflow:**

### Phase A: Parallel Hypothesis Generation (read-only)

1. Lead completes Steps R1–R4 (config, preconditions, baseline) solo.

2. Lead identifies 2–3 distinct optimization axes from goal + codebase analysis. Example for "reduce training time": model architecture · data pipeline · compute efficiency.

3. Lead resolves the run output directory — R1's, never a new one (a fresh directory would orphan the R0 `hypotheses.jsonl` queue that Phase B merges):

   ```bash
   export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
   IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
   [ -n "$_RUN_ID" ] || { echo "! BLOCKED — team Phase A: research run-id sentinel missing (R1 not run)"; exit 1; }
   echo "RUN_DIR=.experiments/${_RUN_ID}"
   ```

   Use the printed `RUN_DIR` value in Phases B, C, D — do not re-derive it. Never re-assign it from `make_run_dir.py`.

   Write `phase: "A"` to `state.json` immediately — enables Phase A resume:

   ```json
   {"team_mode": {"phase": "A", "run_dir": "<RUN_DIR>"}}
   ```

4. Spawn 2–3 hypothesis agents in parallel (reasoning agents at `opus` per CLAUDE.md §Agent Teams). **No worktrees** — read-only analysis only. Each agent gets one axis + matching specialist type (same `agent_strategy` mapping from SKILL.md constants).

   **Axis-slug rule — the lead owns it, the agent never derives it.** For each axis the lead computes `<axis-slug>` from the axis name by: lowercasing, replacing every run of characters outside `[a-z0-9]` with a single `-`, then trimming leading and trailing `-`. Example: axis `Data Loading & Aug` → `data-loading-aug`.

   The lead then **substitutes the resulting literal paths into that agent's prompt before constructing the `Agent()` call**: the template below must reach the agent with `<RUN_DIR>` and `<axis-slug>` already replaced by concrete text (e.g. `.experiments/run-team-2026-05-13T10-00-00Z/hypotheses-data-loading-aug.jsonl`). Unsubstituted placeholder reaches agent as literal text: agent writes to wrongly-named path, liveness check below reports false ⏱ on agent that in fact succeeded. The lead **records the exact filename pair it put in each prompt** (jsonl path, md path) and checks those recorded paths — never a slug re-derived after the fact.

   Each hypothesis agent's spawn prompt. The first line needs `~/.claude/TEAM_PROTOCOL.md` (installed by `/foundry:setup`): the lead checks `[ -f "$HOME/.claude/TEAM_PROTOCOL.md" ]` once and omits that line when the file is absent — an unreadable protocol file must not fail the agent:

   ```markdown
   Read ~/.claude/TEAM_PROTOCOL.md and use AgentSpeak v2.
   You are a hypothesis analyst. Your axis: <axis description>.
   Agent type: <agent type>.
   READ-ONLY: do NOT modify source files. You may only write to your designated output files.

   Analyze the codebase through the lens of your axis. Generate 3–5 concrete, implementable hypotheses.

   Baseline metric: <metric_cmd key> = <baseline>. Direction: <higher|lower>.
   Scope files: <scope_files>.
   Run clarification: <clarification_prompt>  ← omit this line entirely if clarification_prompt is null
   Colab compute: the lead measures every change on Colab — never call colab_call.py, never request Colab, never return needs_colab_approval.  ← omit entirely if colab_hw null
   Rented compute (`compute: jobs`): the lead measures every change — never call jobs_call.py or jobs-runner.
   Program constraints: read <program_file> — especially ## Notes, ## Config.

   For each hypothesis, produce a JSON object with ALL these fields:
   - hypothesis: concrete description of the change
   - rationale: why this should improve the metric
   - confidence: float 0–1
   - expected_delta: expected metric change (e.g. "+1–3% val_loss")
   - priority: int (1 = highest within this axis)
   - source: "team"
   - axis: "<axis name>"
   - agent_type: "<your agent type>"
   - change_scope: "small" | "medium" | "large"
   - feasible: true | false
   - blocker: null | "<blocker description if feasible=false>"
   - codebase_mapping: "<files, classes, or functions to change>"

   change_scope guide:
   - small: 1–2 files, localized change (parameter tweak, single-function edit)
   - medium: 3–5 files, cross-cutting but bounded (module refactor, data path change)
   - large: 6+ files or architectural restructuring

   Write all hypotheses as JSONL (one JSON object per line) to `<RUN_DIR>/hypotheses-<axis-slug>.jsonl` — use the path exactly as given, do not rename it.
   Write your full analysis, reasoning, and Confidence block to `<RUN_DIR>/hypothesis-analyst-<axis-slug>.md` using the Write tool.
   Return ONLY: {"status":"done","axis":"<axis>","count":N,"file":"<jsonl path>","confidence":0.N}
   Task tracking: do NOT call TaskCreate or TaskUpdate — lead owns all task state.
   ```

**Spawn note**: hypothesis agents run in the background — issue the batch, then end the turn; no filler call, no "waiting" line, no sleep (CLAUDE.md §6). On completion notifications, check jsonl path **recorded for that agent at spawn time** (step 4's axis-slug rule) — not a freshly re-derived slug. Missing or empty → glob `<RUN_DIR>/hypotheses-*.jsonl` for a near-match first, since a mismatched name is a naming bug rather than a dead agent; still nothing → that agent timed out: read any partial output, surface with ⏱ in the Phase D report, never silently omit.

5. Collect compact JSON envelopes from all hypothesis agents. Do not read `.md` analysis files into lead context — inputs to Phase B queue assembly only.

   **`--researcher` / `--architect` / `--hypothesis` interaction**: if R0 pre-phase ran before Team Mode, its `RESEARCH_QUEUE` entries — oracle output in `<RUN_DIR>/hypotheses.jsonl`, or the user's `--hypothesis <path>` file, which is read-only and never copied into `<RUN_DIR>` — are included in Phase B queue assembly alongside axis hypotheses. R0 entries lacking `axis`/`agent_type`/`change_scope` backfilled: `axis: "cross-cutting"`, `agent_type` inferred from `source` field, `change_scope` inferred from `codebase_mapping` length (1–2 targets = small, 3–5 = medium, 6+ = large).

### Phase B: Queue Assembly + User Gate

1. Read all `<RUN_DIR>/hypotheses-*.jsonl` files, plus R0's `RESEARCH_QUEUE` when R0 ran (`<RUN_DIR>/hypotheses.jsonl` from oracles, or the `--hypothesis <path>` file — read only, never written).

2. Filter: exclude `feasible: false` (retain in file for audit).

3. Sort combined queue, then demote — the demotion runs last so the sort cannot undo it:

   - Validate `change_scope` before sorting: must be one of `{small, medium, large}`; other value → warn (`⚠ Unknown change_scope '<value>' on hypothesis '<hypothesis>' — defaulting to medium`) and set to `medium`.
   - Primary: `change_scope` ascending — `small` first, then `medium`, then `large`
   - Secondary: `expected_delta` descending within scope tier (parse delta string to extract numeric midpoint, e.g., "+1–3%" → 2.0; unparsable → treat as 0, sort to end of scope tier)
   - Tertiary (tiebreaker): `confidence` descending
   - Demotion (after the sort): move every `confidence < 0.7` entry to the queue end, keeping the sorted relative order within the demoted group

4. Assign sequential `queue_position` (1-indexed) in sorted order.

5. Build queue as formatted Markdown table and Write the full queue to `<RUN_DIR>/team-queue.md` first. Print it once as normal Markdown, outside code fences, as the last reply text before step 6's question call, never in an option preview. The question text carries a plain summary with the `Total:` counts, scope tiers, axis count, and `→ <RUN_DIR>/team-queue.md`, because pre-call text may arrive as an empty progress update. Never launch on an unseen queue — no gate call without the saved full table and its reply-text delivery:

   ```markdown
   | # | Hypothesis | Axis | Scope | Expected Delta | Conf. | Agent |
   | --- | --- | --- | --- | --- | --- | --- |
   | 1 | Cache embeddings in forward pass | data pipeline | small | +2-4% speed | 0.90 | foundry:perf-optimizer |
   | 2 | Fuse batch-norm + conv layers | model architecture | small | +1-2% speed | 0.85 | research:scientist |
   | ... | ... | ... | ... | ... | ... | ... |

   Total: N hypotheses (N small, N medium, N large) across N axes
   ```

Before user gate, update `state.json` `team_mode.phase` to `"B"` — lets resume re-offer the queue gate if interrupted:

```json
{"team_mode": {"phase": "B", "run_dir": "<RUN_DIR>"}}
```

6. Colab compute → verify release per `modes/colab-setup.md` Batch step 6 first. Ask only after `RELEASE=verified` or `RELEASE=none-held`. Present user gate via single-select `AskUserQuestion` after printing the saved queue table from step 5 as the last reply text before the call. The question text carries the plain summary (total hypotheses, scope counts, axes, and `→ <RUN_DIR>/team-queue.md`) plus "Proceed with implementation?", at most 6 plain lines (target 600 characters, hard cap 1,500), no table, pipe layout, or code fence. Options carry a label and one-line description, no previews; preserve order and keep the recommended option second:

   ```text
   Proceed with implementation?
     (a) Run all N hypotheses in order shown
     (b) Select specific hypotheses (enter numbers, e.g. "1,3,5-7")
     (c) Abort
   ```

   - (a) proceeds with full queue
   - (b) filters to selected entries, preserving sort order
   - (c) stops; write partial report noting hypotheses generated but not tested

7. Write final ordered queue to `<RUN_DIR>/team-queue.jsonl` (one JSON object per line, execution order). Merge into the existing `team_mode` object in `state.json` (keep `run_dir` — Phase C's results append and resume read it):

   ```text
   {
     "team_mode": {
       "axes": ["<axis-1>", "<axis-2>"],
       "run_dir": "<RUN_DIR>",
       "phase": "C",
       "queue_file": "<RUN_DIR>/team-queue.jsonl",
       "current_hypothesis": 0,
       "total_hypotheses": N
     }
   }
   ```

### Phase C: Sequential Implementation + Guard

For each hypothesis in `<RUN_DIR>/team-queue.jsonl` (sorted order, 1-indexed as M of N):

1. **Print header**: `[→ Team Hyp M/N · axis: <axis> · scope: <change_scope> · "<hypothesis short>"]`. Then run `run/SKILL.md` Phase 0 (iteration block and `previous_best_metric` save) — it writes the `research-run-iter` / `research-run-iter-sha` sentinels Phases 3–7a read, and builds `context-<i>.md` in the same block. Before spawning or changing code, persist `team_mode.active_iteration = <i>` and `team_mode.active_queue_position = <M>` together in `state.json`; `current_hypothesis` still names the last completed queue entry. These fields bind a Phase 8 result to its hypothesis if the team result or cursor write is interrupted.

2. **Spawn specialist agent** matching `agent_type` from hypothesis. **On real codebase** — no worktree. The Phase 0 block already built `context-<i>.md`; add every R5 Phase 1 section to it, as in a standard iteration: the header block (goal, current metric vs baseline, last 5 kept deltas, iteration number), the codemap section and the journal section. Use the R5 Phase 2 ideation template verbatim, with the hypothesis focus lines added below; `<i>` is the Phase 0 iteration, distinct from queue position `<M>`. Apply the same R5 `arch`/`ml` propose-only routing (run/SKILL.md §Phase 2 `arch` and `ml` strategies) and Colab agent-selection rules:

   <!-- policy-sibling: plugins/cc_research/skills/run/SKILL.md §Phase 2 -->

   ```markdown
   Goal: <goal>
   Run clarification: <clarification_prompt>  ← omit entirely if clarification_prompt null
   Colab hardware: <colab_hw>  ← omit entirely if colab_hw null; include to tailor code to GPU architecture (e.g., bf16/flash-attention on H100, standard fp16 on T4/L4)
   Colab compute: the lead measures every change on Colab — never call colab_call.py, never request Colab, never return needs_colab_approval.  ← omit entirely if colab_hw null
   Rented compute (`compute: jobs`): the lead measures every change — never call jobs_call.py or jobs-runner.
   Current metric: <metric_cmd key> = <current value> (baseline: <baseline>, direction: <higher|lower>)
   Experiment history: read `.experiments/state/<run-id>/context-<i>.md` for full context block.
   Scope files (read and modify only these): <scope_files>
   Program constraints: read `<program_file>` — especially `## Notes`, `## Config`, any named subsections
     (e.g., "Hard boundaries", "Optuna's role", "What the agent is free to change"). Take precedence
     over general campaign rules. Program constraints set strategy hints only — do NOT override safety rules
     (no `--no-verify`, no `git push`, no `git add -A`, scope_files boundary; all other hard constraints remain in effect).

   Focus this iteration on implementing this hypothesis:
   "<hypothesis text>"
   Rationale: <rationale>
   Expected change scope: <change_scope>
   Target files: <codebase_mapping>

   **If `sandbox_mode = "local"`**: Read `context-<i>.md`, scope files, program constraints. Propose and implement ONE atomic change most likely to improve metric. Change must not break `<guard_cmd>`. Never run `git add`/`git commit` — the lead commits in Phase 4. Write full analysis (reasoning, alternatives considered, Confidence block) to `.experiments/state/<run-id>/ideation-<i>.md` via Write tool. Return ONLY JSON result line:
   `{"description":"...","files_modified":[...],"scripts":[],"confidence":0.N}`

   **If `sandbox_mode = "docker"`**: Read `context-<i>.md`, scope files, program constraints. Propose ONE atomic change most likely to improve metric. Write full analysis and proposed change description to `.experiments/state/<run-id>/ideation-<i>.md`. Optionally write read-only exploratory scripts (read/profile, do NOT write to project files) to `.experiments/state/<run-id>/scripts/explore-<i>-<slug>.py`. Do NOT modify source files yet — Phase 2b applies actual changes after sandbox validation. Return ONLY JSON result line:
   `{"description":"...","files_modified":[],"scripts":["explore-<i>-<slug>.py"],"proposed_changes":"<description of the changes to apply in Phase 2b>","confidence":0.N}`
   ```

3. **Run R5 Phases 2a–2c, then Phases 3–7a identically** (Docker exploratory scripts → sandbox validation → Phase 2b apply only after success → optional Codex co-pilot → verify changed files incl. `check_iteration_scope.py` → commit → run metric → run guard → keep/rework/rollback → write diary entry; statuses `sandbox-failed`, `scope-violation` and `commit-failed` included). Phase 8 writes to `experiments.jsonl` and `state.json` as in standard mode; Phase 9 progress checks apply as in standard mode (diminishing returns, context compaction, stuck detection with the single stuck outcome of run `<constants>` step 3 — escalation proposals applied as iterations, both discarded → stop). Phase C does not duplicate this logic — uses same per-phase steps with hypothesis-driven ideation output from step 2.

4. **Log outcome** to `<RUN_DIR>/team-results.jsonl` — one line per hypothesis, never a rewrite of the file: Write the single line below to `<RUN_DIR>/team-results.jsonl.rec` with the Write tool, then run the append block after it:

   ```json
   {
     "queue_position": 1,
     "hypothesis": "<text>",
     "axis": "<axis>",
     "agent_type": "<agent>",
     "change_scope": "<scope>",
     "metric_before": 0.0,
     "metric_after": 0.0,
     "delta_pct": 0.0,
     "status": "kept|reverted|rework|no-op|hook-blocked|commit-failed|scope-violation|sandbox-failed|timeout|codex-no-op",
     "commit": "<sha or null>",
     "timestamp": "<ISO>"
   }
   ```

   ```bash
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
   export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
   IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
   _TEAM_DIR=$(python -I "$PLUGIN_ROOT/bin/read_state_field.py" ".experiments/state/$_RUN_ID/state.json" team_mode.run_dir 2>/dev/null)
   [ -n "$_TEAM_DIR" ] || { echo "! BLOCKED — team_mode.run_dir missing from state.json; team-results.jsonl.rec left in place"; exit 1; }
   # append_ledger.py exits 0 with nothing staged: step 6 must not advance past an unlogged hypothesis
   # only the active hypothesis's record: one line, valid JSON, the queue position state.json marks active
   _ACTIVE=$(jq -b -e '.team_mode.active_queue_position | numbers' ".experiments/state/$_RUN_ID/state.json" 2>/dev/null) || { echo "! BLOCKED — team_mode.active_queue_position missing from state.json; team-results.jsonl.rec left in place"; exit 1; }
   _LEDGER="$_TEAM_DIR/team-results.jsonl"; _REC="$_LEDGER.rec"
   [ -f "$_REC" ] && [ ! -L "$_REC" ] && python -I -c 'import json, sys; from pathlib import Path; sys.path.insert(
       0, sys.argv[4]
   ); from append_ledger import MAX_INPUT_BYTES, _read_source; sys.exit(0 if (
       not any(Path(sys.argv[1]).parent.glob("team-results.jsonl.*.rec"))
       and len(rows := _read_source(Path(sys.argv[2]), MAX_INPUT_BYTES).splitlines()) == 1
       and type(position := json.loads(rows[0].decode("utf-8")).get("queue_position")) is int
       and position == json.loads(sys.argv[3])
   ) else 1)' "$_LEDGER" "$_REC" "$_ACTIVE" "$PLUGIN_ROOT/bin" || { echo "! BLOCKED — no one-line team result for queue position $_ACTIVE or extra writer; inspect staging and re-run this block"; exit 1; }
   [ ! -s "$_TEAM_DIR/team-results.jsonl" ] || [ "$(tail -c 1 "$_LEDGER" | wc -l)" -eq 1 ] || { echo "! BLOCKED — team-results.jsonl does not end with a newline; repair its last line, then re-run this block"; exit 1; }
   python -I "$PLUGIN_ROOT/bin/append_ledger.py" "$_TEAM_DIR/team-results.jsonl"  # timeout: 5000
   ```

5. **If kept**: update running current metric value for next hypothesis. Each subsequent hypothesis sees cumulative state of all prior kept changes.

6. After the team result append succeeds, update `state.json` `team_mode.current_hypothesis = <M>` and remove `team_mode.active_iteration` / `team_mode.active_queue_position` in the same state write (enables resume). Never clear the active association before both experiment and team outcomes are logged.

7. `--codex`, `--colab`, `--journal` flags apply identically to standard R5. Colab compute: same pending bookkeeping, batch, release and comparability stop (`modes/colab-setup.md`); only the lead calls `colab_call.py`, never a Phase A or Phase C agent.

### Phase D: Consolidated Report

After all hypotheses processed (or user stops early with Ctrl-C / user abort):

1. Read `<RUN_DIR>/team-results.jsonl`. Colab compute → apply `modes/colab-setup.md` Batch step 6 and use its §Report wording for the final `RELEASE=` and unproven candidates.

2. Write the full report — this is the run's only report; R6 skips its own report write for `--team`. Resolve a collision-free path first, then Write the report to the printed `OUT` with the Write tool:

   ```bash
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
   printf 'OUT='; python -I "$PLUGIN_ROOT/bin/resolve-anti-overwrite-path.py" .reports/research run-team --branch-date --mkdir  # timeout: 5000
   ```

   ```markdown
   ---
   Title:       Team Run — <goal>
   Date:        <YYYY-MM-DD>
   Scope:       <program.md path> / <total> hypotheses queued
   Focus:       ML optimization run (team)
   Agents:      <agents actually dispatched>
   Outcome:     GOAL_ACHIEVED | IMPROVED | STALLED | DIVERGED
   Best:        <metric_key> = <final> (<total delta>% improvement)
   Confidence:  <score> — <key gaps>
   Next steps:  /research:retro | /research:fortify | /research:run --resume
   Path:        → <OUT>
   ---

   ## Team Run: <goal>

   **Run ID**: <run-id>
   **Date**: <date>
   **Axes**: <comma-separated list>
   **Hypotheses tested**: <kept> kept · <reverted> reverted · <other> other (of <total>)
   **Baseline**: <metric> = <baseline>
   **Final**: <metric> = <final> (<total delta>%)
   **Colab runtime**: <release status per §Report, then each command as the helper printed it: every `STOP_CMD=`, `stop=`, `check=` and `CHECK_CMD=` value, unproven candidates marked>  ← Colab compute only

   ### Per-Hypothesis Results

   | #  | Hypothesis            | Axis    | Scope  | Δ%     | Status   | Commit |
   |----|-----------------------|---------|--------|--------|----------|--------|
   | 1  | Cache embeddings …    | data    | small  | +2.1%  | kept     | abc123 |

   ### Per-Axis Summary

   | Axis               | Tested | Kept | Best Δ% | Cumulative Δ% |
   |--------------------|--------|------|---------|----------------|
   | data pipeline      | 3      | 2    | +2.1%   | +2.9%          |

   ### Summary
   [2–3 sentences on what strategies worked, cross-axis interactions observed]

   ### Recommended Follow-ups
   - [next action if metric goal not fully reached]
   ```

3. Print compact terminal summary:

   ```text
   ---
   Team Run — <goal>
   Hypotheses tested: <total>  Kept: <kept>  Reverted: <reverted>
   Axes:     <comma-separated list>
   Baseline: <metric_key> = <baseline>
   Final:    <metric_key> = <final> (<total delta>% improvement)
   Colab:    <release status and any unverified releases or unproven candidates with stop commands>  ← Colab compute only
   → saved to <OUT>
   ---
   ```

4. No teammates to shut down — hypothesis agents completed in Phase A; Phase C implementation agents are one-shot spawns.

**CLAUDE.md §6**: Phase A health monitoring described above (after step 4). Phase C implementation agents = standard single-iteration spawns — same timeouts as R5.

**Resume support**: `resume` mode reads `state.json.team_mode` to determine phase:

- `phase: "A"` — re-run Phase A from scratch (read-only, cheap to repeat)
- `phase: "B"` — rebuild the queue table, write `<RUN_DIR>/team-queue.md`, print it once as the last reply text before re-prompting Phase B's user gate; question text carries the plain counts and path, with no previews, under step 6's limits
- `phase: "C"` — first finish `resume.md` interrupted-iteration recovery and R2 checks, then resume from `current_hypothesis + 1` (completed entries already in `team-results.jsonl`); never run Phase 0 over an unlogged experiment commit
- `phase: "D"` — re-generate report
