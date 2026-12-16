---
name: retro
description: 'Post-run retrospective: reads .experiments/ JSONL, computes Wilcoxon significance, detects dead iterations, flags suspicious jumps, generates next-hypothesis queue for --hypothesis flag.'
argument-hint: '[<run-id>] [--compare <run-id-2>] [--threshold <delta>] [--alpha <significance>]'
effort: medium
allowed-tools: Read, Write, Bash, Glob, Agent, TaskCreate, TaskUpdate, AskUserQuestion
disable-model-invocation: true
---

<objective>

Post-run retrospective analysis. After `/research:run` completes, reads `.experiments/state/<run-id>/experiments.jsonl`, computes statistical significance, detects dead iterations, flags suspicious metric jumps, generates learning summary with next-hypothesis queue.

NOT for: running experiments (use `/research:run`); designing experiments (use `/research:plan`); validating methodology (use `/research:judge`); verifying paper implementation (use `/research:verify`); comparing runs from different programs/goals — `--compare` valid only for same-program, same-metric runs. Read-only — never modifies code, commits, or experiment state.

</objective>

<workflow>

## Agent Resolution

**Agent resolution**: load and follow the protocol below. Contains: foundry check + fallback table. `research:scientist` in same plugin — no fallback needed if research plugin installed.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# loads: unsupported-flag-protocol.md
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared --emit agent-resolution.md --emit unsupported-flag-protocol.md || exit 1  # timeout: 5000 — cold resolve; every later site reads the research-shared sentinel instead of re-running python
```

## Retro Mode (Steps T1–T7)

**Defaults**: `--threshold 0.001`, `--alpha 0.05`.

**Unsupported flag check**: follow the protocol loaded in the Agent Resolution block. Supported flags for this skill: `--compare`, `--threshold`, `--alpha`.

**Task tracking**: create tasks for T1–T7 at start, all in the same response as the first real tool call. Every later `TaskUpdate` rides with the next real tool call — never a bookkeeping-only turn; the one standalone call is a `completed` right before a long report.

### Step T1: Locate and load run data

**Input resolution** (priority order):

1. Explicit `<run-id>` arg → read `.experiments/state/<run-id>/`
2. No arg → scan `.experiments/state/`, pick latest dir where `state.json` has `status: completed` or `status: goal-achieved`
3. None found → stop with error:
   ```text
   No completed run found. Run /research:run first, or provide: /research:retro <run-id>
   ```

Automatic selection ranks completed and goal-achieved runs by timezone-aware `completed_at`, falling back to the `state.json` modification time when the stamp is missing or invalid. The greatest run ID in lexical order wins ties. Adding notes to a run directory never changes its rank.

**Newer-in-progress check** (only when path 2 used — no explicit run-id given): after selecting completed run, scan `.experiments/state/` for any dir with `status: running` and `started_at` newer than the selected completion time (use each `state.json` mtime when its timestamp is absent or invalid). If found, surface warning but don't stop — user may intentionally retro prior completed run:

```text
⚠ Newer in-progress run found: <newer-run-id> (status: running, started <ISO timestamp>). Retro will analyse <selected-run-id> instead. Use /research:retro <run-id> to override.
```

**Load files** from `.experiments/state/<run-id>/`:

- `state.json`: extract `goal`, `best_metric`, `config` (incl. `metric.direction`), `iteration` count, `best_commit`. Compute `baseline_metric` from iteration 0 in `experiments.jsonl`.
- `experiments.jsonl`: full iteration history — validate each line parses as JSON. If last line truncated, the T1 setup block below warns and drops it from the **sanitized copy `$RUN_DIR/experiments-clean.jsonl`** — produced mechanically once `$RUN_DIR` exists (never via the Write tool, never under `.experiments/state/`), path persisted to `retro-jsonl-path-${CSID}`. All downstream steps (T2 retro_analyze.py, T3 dead-iter scan, T5 scientist) must read sanitized copy — never raw file — so every step sees same iteration set. If JSONL untruncated, sanitized copy byte-identical to raw file.
- `diary.md`: if present, read for qualitative context in T5.

If `--compare <run-id-2>` present: load second run identically from `.experiments/state/<run-id-2>/` — including its own sanitized copy `$RUN_DIR/experiments-clean-2.jsonl` (same truncation rule, produced by the T1 setup block, path in `retro-jsonl2-path-${CSID}`); the compare step reads that copy, never the raw file. If not found, stop: `"Compare target not found: .experiments/state/<run-id-2>/. Check run ID and retry."`

**T1 setup** — one block: assign `RUN_ID_ARG` from `$ARGUMENTS` (first positional non-flag token, empty if absent), resolve `$RUN_ID` (input resolution above), pre-compute and persist `$RUN_DIR` for T3:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# retro has no boolean flag; --flags must be non-empty, so a placeholder name. --keep-state: no eval; --inlined: retro keeps no compaction contract, so it clears none
python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py" --flags retro --value-flags compare,threshold,alpha --keep-state retro --inlined -- "$ARGUMENTS" >/dev/null || exit 1  # timeout: 5000 — unchecked failure would analyse an earlier retro's arguments
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/retro-clean-args-${CSID}" 2>/dev/null || CLEAN_ARGS=""
IFS= read -r VALUE_ALPHA < "${TMPDIR:-/tmp}/retro-alpha-${CSID}" 2>/dev/null || VALUE_ALPHA=""
IFS= read -r VALUE_COMPARE < "${TMPDIR:-/tmp}/retro-compare-${CSID}" 2>/dev/null || VALUE_COMPARE=""
RUN_ID_ARG=$(echo "$CLEAN_ARGS" | awk '{for (i=1; i<=NF; i++) if ($i !~ /^--/) { print $i; exit }}')
RUN_ID_ARG="${RUN_ID_ARG:-}"
printf '%s\n' "$RUN_ID_ARG" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/retro-run-id-${CSID}" - || exit $?  # persist for T3 (vars lost between Bash calls); stdin: a user token starting with - is never an option
printf '%s\n' "${VALUE_ALPHA:-0.05}" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/retro-alpha-${CSID}" - || exit $?
RUN_ID="$RUN_ID_ARG"
[ -n "$RUN_ID" ] || RUN_ID=$(python -I "$PLUGIN_ROOT/bin/find_run_id.py" .experiments/state 2>/dev/null);  # loads: find_run_id.py
# find_run_id.py stderr suppressed; empty case surfaced to avoid double-slash path
[ -z "$RUN_ID" ] && { echo "! Failed to resolve run ID — no completed run found or bin/find_run_id.py unavailable; check research plugin install."; exit 1; }
printf '%s\n' "$RUN_ID" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/retro-run-id-resolved-${CSID}" - || exit $?  # replaces a stale value: T2 must pair this run's ledger with this run's state
RUN_DIR=$(python -I "$PLUGIN_ROOT/bin/make_run_dir.py" "retro" ".experiments" 2>/dev/null);  # timeout: 5000
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — retro T1: make_run_dir.py returned empty; check research plugin install"; exit 1; }
mkdir -p "$RUN_DIR/scripts"  # timeout: 3000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/retro-run-dir-${CSID}" "$RUN_DIR" || exit $?  # T3 + fallback path reload from temp file
RAW_JSONL=".experiments/state/$RUN_ID/experiments.jsonl"
[ -f "$RAW_JSONL" ] || { echo "! BLOCKED — retro T1: $RAW_JSONL not found; run-id '$RUN_ID' has no iteration history"; exit 1; }
# sanitized copy after RUN_DIR exists; truncated last line dropped (head -n -1 absent on macOS).
# Match retro_analyze.py's byte ceiling before decoding. Validate retained bytes before the text writer sees them.
set -o pipefail
sanitize_history() {
  python -I -c '
import json, sys
limit = 64 * 1024 * 1024
with open(sys.argv[1], "rb") as stream:
    data = stream.read(limit + 1)
if len(data) > limit:
    sys.exit("! BLOCKED — retro T1: ledger exceeds 64 MiB")
start = data.rfind(b"\n", 0, len(data) - 1) + 1
try:
    json.loads(data[start:].decode("utf-8"))
except (UnicodeDecodeError, json.JSONDecodeError):
    print(f"retro: {sys.argv[1]} last line truncated — dropped from sanitized copy", file=sys.stderr)
    data = data[:start]
try:
    data.decode("utf-8")
except UnicodeDecodeError:
    sys.exit("! BLOCKED — retro T1: invalid UTF-8 in ledger")
sys.stdout.buffer.write(data)
' "$1" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$2" -
}
sanitize_history "$RAW_JSONL" "$RUN_DIR/experiments-clean.jsonl" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/retro-jsonl-path-${CSID}" "$RUN_DIR/experiments-clean.jsonl" || exit $?
printf '%s\n' "$VALUE_COMPARE" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/retro-compare-id-${CSID}" - || exit $?  # empty = no --compare; replaces a prior retro's value
if [ -n "$VALUE_COMPARE" ]; then
  RAW2=".experiments/state/$VALUE_COMPARE/experiments.jsonl"
  [ -f "$RAW2" ] || { echo "Compare target not found: .experiments/state/$VALUE_COMPARE/. Check run ID and retry."; exit 1; }
  sanitize_history "$RAW2" "$RUN_DIR/experiments-clean-2.jsonl" || exit $?
  python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/retro-jsonl2-path-${CSID}" "$RUN_DIR/experiments-clean-2.jsonl" || exit $?
fi
echo "RUN_ID=$RUN_ID RUN_DIR=$RUN_DIR"
```

### Step T2: Statistical significance analysis

Run the Wilcoxon signed-rank test via the bundled bin/ script — pure Python with scipy.stats. One block runs T2, the `--compare` second run (it skips itself in-shell when none was given, never with `exit`, so T3 still runs) and T3's dead-iteration/jump scanner: no decision sits between them. Set the Bash `timeout` to 160000 (3 × 30000 + 11 × 5000 ms plus 15000 ms for setup and writes). Every `exit 1` is a hard stop — the orchestrator must treat non-zero as stopping before T4:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/retro-run-id-resolved-${CSID}" 2>/dev/null || RUN_ID=""  # re-hydrate RUN_ID from T1 (Check 41: fresh shell)
IFS= read -r ALPHA < "${TMPDIR:-/tmp}/retro-alpha-${CSID}" 2>/dev/null || ALPHA="0.05"
# helper exit 1 = state unreadable: stop; only a readable state without the field may fall back to `higher`
METRIC_DIRECTION=$(python -I "$PLUGIN_ROOT/bin/read_state_field.py" ".experiments/state/$RUN_ID/state.json" "config.metric.direction" --default "") || { echo "! BLOCKED — retro T2: cannot read .experiments/state/$RUN_ID/state.json — metric direction unknown"; exit 1; }  # loads: read_state_field.py
# runs before config persistence wrote `config: {}` — say so; a silent `higher` runs the wrong one-sided test on loss/latency
[ -n "$METRIC_DIRECTION" ] || { echo "⚠ state.json records no config.metric.direction (run predates config persistence) — assuming higher; wrong for a lower-is-better metric"; METRIC_DIRECTION=higher; }
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/retro-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
IFS= read -r RETRO_JSONL < "${TMPDIR:-/tmp}/retro-jsonl-path-${CSID}" 2>/dev/null || RETRO_JSONL="$RUN_DIR/experiments-clean.jsonl"  # re-hydrate sanitized path from T1 (Check 41: fresh shell)
# no raw-jsonl fallback: T2/T3/T5 must share one iteration set
[ -f "$RETRO_JSONL" ] || { echo "! BLOCKED — retro T2: sanitized copy '$RETRO_JSONL' missing — run the T1 setup block first"; exit 1; }
RETRO_RESULT=$(python -I "$PLUGIN_ROOT/bin/retro_analyze.py" --jsonl "$RETRO_JSONL" --baseline "baseline" --alpha "$ALPHA" --direction "$METRIC_DIRECTION")  # timeout: 30000
RETRO_EXIT=$?
printf '%s\n' "$RETRO_RESULT" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/retro-result-${CSID}" - || exit $?
[ "$RETRO_EXIT" -eq 2 ] && { echo "retro: Input error (exit 2) — run-id '$RUN_ID' missing, malformed, no baseline record, or invalid --alpha value (input: $RETRO_JSONL); no baseline record → that run never finished R4 baseline"; exit 1; }
# effect size: script does not return rank-biserial r directly. Exit 1 = "not significant" or a crash; only a crash leaves no result, so this step fails
EFFECT_R=$(echo "$RETRO_RESULT" | python -I "$PLUGIN_ROOT/bin/compute_effect_size.py") || { echo "! BLOCKED — retro T2: no usable result for run '$RUN_ID' (retro_analyze.py exit $RETRO_EXIT)"; exit 1; }  # timeout: 5000
echo "retro_result: $RETRO_RESULT"
echo "effect_r: $EFFECT_R"
IFS= read -r CMP_ID < "${TMPDIR:-/tmp}/retro-compare-id-${CSID}" 2>/dev/null || CMP_ID=""
if [ -n "$CMP_ID" ]; then
  IFS= read -r RETRO_JSONL2 < "${TMPDIR:-/tmp}/retro-jsonl2-path-${CSID}" 2>/dev/null || RETRO_JSONL2=""
  [ -f "$RETRO_JSONL2" ] || { echo "! BLOCKED — retro T2: sanitized compare copy '$RETRO_JSONL2' missing — run the T1 setup block first"; exit 1; }
  [ -n "$RUN_ID" ] || { echo "! BLOCKED — retro T2: resolved run-id sentinel missing — run the T1 setup block first"; exit 1; }
  # same program = same file, same goal and same recorded content hash: program.md at one path is rewritten for the next campaign
  python -I -c '
import sys
sys.path.insert(0, sys.argv[1])
from read_state_field import _load_state_dict
sys.stdout.reconfigure(encoding="utf-8", newline="\n")
states = []
for path in sys.argv[2:]:
    state, reason = _load_state_dict(path)
    if state is None:
        print(f"! BLOCKED — retro T2: cannot read {path}: {reason}")
        sys.exit(1)
    states.append(state)
for field in ("program_file", "goal", "program_sha256"):
    first, second = (state.get(field) for state in states)
    if any(value is not None and not isinstance(value, str) for value in (first, second)) or first != second:
        print(f"! BLOCKED — Cannot compare runs of different programs ({field}): {first!r} vs {second!r}")
        sys.exit(1)
    if not first:
        print(f"⚠ neither run records {field} — program identity unverified")
' "$PLUGIN_ROOT/bin" ".experiments/state/$RUN_ID/state.json" ".experiments/state/$CMP_ID/state.json" || exit 1  # timeout: 5000
  METRIC1=$(python -I "$PLUGIN_ROOT/bin/read_state_field.py" ".experiments/state/$RUN_ID/state.json" "config.metric_cmd" --default "") || { echo "! BLOCKED — retro T2: cannot read .experiments/state/$RUN_ID/state.json"; exit 1; }  # timeout: 5000
  METRIC2=$(python -I "$PLUGIN_ROOT/bin/read_state_field.py" ".experiments/state/$CMP_ID/state.json" "config.metric_cmd" --default "") || { echo "! BLOCKED — retro T2: cannot read .experiments/state/$CMP_ID/state.json"; exit 1; }  # timeout: 5000
  [ "$METRIC1" = "$METRIC2" ] || { echo "! BLOCKED — Cannot compare runs with different metrics: $METRIC1 vs $METRIC2"; exit 1; }
  [ -n "$METRIC1" ] || echo "⚠ neither run records config.metric_cmd — metric equality unverified"
  DIRECTION2=$(python -I "$PLUGIN_ROOT/bin/read_state_field.py" ".experiments/state/$CMP_ID/state.json" "config.metric.direction" --default "") || { echo "! BLOCKED — retro T2: cannot read .experiments/state/$CMP_ID/state.json"; exit 1; }  # timeout: 5000
  [ -n "$DIRECTION2" ] || { echo "⚠ compare run records no config.metric.direction (predates config persistence) — assuming higher"; DIRECTION2=higher; }
  [ "$DIRECTION2" = "$METRIC_DIRECTION" ] || { echo "! BLOCKED — Cannot compare runs with different metric directions: $METRIC_DIRECTION vs $DIRECTION2"; exit 1; }  # same metric command, opposite goal = a different campaign
  RETRO_RESULT2=$(python -I "$PLUGIN_ROOT/bin/retro_analyze.py" --jsonl "$RETRO_JSONL2" --baseline "baseline" --alpha "$ALPHA" --direction "$DIRECTION2")  # timeout: 30000
  RETRO_EXIT2=$?
  [ "$RETRO_EXIT2" -eq 2 ] && { echo "retro: Input error (exit 2) — compare run '$CMP_ID' malformed or no baseline record (input: $RETRO_JSONL2)"; exit 1; }
  EFFECT_R2=$(echo "$RETRO_RESULT2" | python -I "$PLUGIN_ROOT/bin/compute_effect_size.py") || { echo "! BLOCKED — retro T2: no usable result for run '$CMP_ID' (retro_analyze.py exit $RETRO_EXIT2)"; exit 1; }  # timeout: 5000
  echo "retro_result_compare: $RETRO_RESULT2"
  echo "effect_r_compare: $EFFECT_R2"
else
  echo "retro: no --compare — second run skipped"
fi
IFS= read -r THRESHOLD < "${TMPDIR:-/tmp}/retro-threshold-${CSID}" 2>/dev/null || THRESHOLD=""
# one call reports both missing values; `|| … &&` precedence subtle, trailing `[ -z ] && {…}` leaves exit 1 even when value present
python -I "$PLUGIN_ROOT/bin/require-vars.py" "$RUN_DIR" "retro T3: RUN_DIR missing — T1 must run first" "$RUN_ID" "retro T3: RUN_ID missing — T1 must run first" || exit 1
if [ -n "$THRESHOLD" ]; then
  python -I "$PLUGIN_ROOT/bin/retro_scan.py" --jsonl "$RETRO_JSONL" --out-dir "$RUN_DIR" --direction "$METRIC_DIRECTION" --threshold "$THRESHOLD" || exit 1  # timeout: 30000
else
  python -I "$PLUGIN_ROOT/bin/retro_scan.py" --jsonl "$RETRO_JSONL" --out-dir "$RUN_DIR" --direction "$METRIC_DIRECTION" || exit 1  # timeout: 30000
fi
```

**Contract** — script reads JSONL, extracts metric values for ALL iterations with `status == "kept"`, runs one-sided **one-sample** Wilcoxon signed-rank test of "kept iterations vs single baseline metric" (`status == "baseline"`). Not a paired test — run records one baseline metric, no per-iteration matched baseline; baseline scalar compared against each kept value. Prints single line of JSON to stdout:

- `{"significant": bool, "p_value": float, "statistic": float, "n": int}` on success
- `{"significant": false, "p_value": null, "statistic": null, "n": <N>, "reason": "<msg>"}` when `N < 6` or scipy missing
- `{"error": "<msg>"}` on input error (exit 2 — missing file, malformed JSON, a row that is not an object, no baseline record)

Exit codes: `0` = significant · `1` = not significant (or insufficient data) · `2` = input error.

**Direction handling** — script branches on `--direction`:

- `higher` → `alternative = "greater"` (improvement = candidate > baseline)
- `lower` → `alternative = "less"` (improvement = candidate < baseline — for loss, latency, error)

Read `direction` from `state.json` config (or infer from goal text), pass via `$METRIC_DIRECTION`.

**Effect size** — script does not return rank-biserial `r` directly; the T2 block computes it via the bundled `compute_effect_size.py` and prints both `retro_result` JSON and `effect_r`.

**If `--compare`**: the same block invokes the script a second time on the second run's sanitized copy `experiments-clean-2.jsonl` (T1 builds it with the same truncation rule as the first run's copy — never the raw file, so both runs are tested on complete iteration sets); downstream report renders second row. Before that it requires both runs to record the same `program_file`, `goal`, `program_sha256`, `config.metric_cmd` and `config.metric.direction`; a difference, or a value only one run records, stops with `! BLOCKED — Cannot compare runs …`, and a value neither records only warns as unverified (a missing direction is the visible `higher` assumption, so it is compared as `higher`).

Write the combined results (parsed JSON plus computed `r`) to `$RUN_DIR/stats-results.json` via Write tool.

### Step T3: Dead iteration detection

**Definition**: dead iteration window = 3+ consecutive iterations (any status) where `abs(delta) < threshold` (default `--threshold 0.001`) or `delta: null` (no measurement). `delta: null` counts as a dead iteration for window detection and is excluded from T4 jump statistics.

**Scale check** (after loading baseline_metric in T1): if `baseline_metric > 100 * threshold`, print:

```text
! Threshold advisory: baseline_metric=[value] is >100x the default threshold (0.001).
  For this metric scale, consider: --threshold [baseline_metric * 0.0001:.4f]
  Proceeding with --threshold [threshold] — override with: /research:retro <run-id> --threshold <value>
```

The scanner applies the advisory threshold only when `--threshold` was not supplied.

**Timeout detection**: when scanning reverted iterations, check `status` field. If `status == "timeout"`: classify as `unreliable-timeout` (see Notes). Else: flag any reverted iteration where `delta` is in correct improvement direction (metric moved toward goal) as "possible timeout — verify commit [sha]"; don't count delta as valid.

The scanner runs in the T2 block above, after the `--compare` branch; its `exit 1` stops before T4.

The bundled scanner writes `$RUN_DIR/dead-iters.json` and `$RUN_DIR/suspicious-jumps.json` together from the same sanitized history. The dead-window summary has this shape, plus the applied `threshold`; `type` is `dead-plateau` (every iteration in the window `kept`) or `dead-churn` (mixed statuses), and `total_dead` is the wasted-iteration count across all windows:

```json
{
  "windows": [{"start": 5, "end": 8, "count": 4, "type": "dead-churn"}],
  "total_dead": 4,
  "total_iterations": 20,
  "dead_pct": 20.0
}
```

Read the scanner outputs; never re-author a scan script or recompute their arithmetic with the model. Add the T3 timeout classifications and advisory to the report using the input rows and scanner diagnostic.

### Step T4: Suspicious jump detection

Use `$RUN_DIR/suspicious-jumps.json` from the T3 scanner. It reports `jumps`, `kept_samples` and a `reason` when fewer than six usable kept measurements exist. Severity per jump:

| Severity | Condition |
| -- | -- |
| HIGH | `abs(delta) > running_mean + 3 * running_std` |
| MEDIUM | `abs(delta) > running_mean + 2 * running_std` (and not HIGH) |

For each flagged jump, record:

- `iteration`, `delta`, `sigma` (how many std above mean), `commit` SHA, `files` changed (from experiments.jsonl `files` field)
- Label: `"suspicious — investigate"` — NEVER auto-label `"data leakage"` or imply causation
- Include corresponding `diary.md` entry for that iteration if present

**Minimum data**: require ≥6 kept iterations before flagging (need 5 for window + 1 to test). Fewer → skip suspicious-jump detection entirely, write `"⚠ Insufficient data for trend analysis (need ≥6 data points, have <N>)"` in Suspicious Metric Jumps section of report.

A zero reference standard deviation makes `sigma: null`; display this as `n/a (zero variance)` while retaining the threshold-based severity. Add corresponding diary context to the report without rewriting the scanner output.

### Step T5: Scientist learning summary

Pre-compute all file paths before spawning; substitute actual computed values for every `<RUN_DIR>`/`<path>` placeholder in prompt below before constructing Agent() call — unsubstituted placeholder reaches agent as literal text: output lands in wrongly-named directory, post-call check reports false timeout. Verify `$RUN_DIR/stats-results.json`, `$RUN_DIR/dead-iters.json`, `$RUN_DIR/suspicious-jumps.json` exist (T2–T4 must complete first).

Verify the sanitized copy at `$RETRO_JSONL` exists before spawning; if missing, print `! BLOCKED — retro T5: sanitized copy missing — run the T1 setup block first` and stop. Never read the raw JSONL as a fallback.

<!-- policy-sibling: plugins/cc_research/skills/judge/SKILL.md, plugins/cc_research/skills/fortify/SKILL.md, plugins/cc_research/skills/verify/SKILL.md, plugins/cc_research/skills/plan/SKILL.md, plugins/cc_research/skills/topic/SKILL.md, plugins/cc_research/skills/topic/modes/plan.md, plugins/cc_research/skills/topic/modes/team.md — Agent-budget spawn-envelope rule restated in each; keep in sync (plugins/CLAUDE.md §Policy Duplication Marker). -->

> **Agent budget** — every spawn prompt must require an envelope even on exhaustion — `partial: true` plus what was finished.

Spawn `research:scientist` via `Agent(subagent_type="research:scientist", name="analyze-run-history", description="Explain experiment outcomes and next hypotheses", prompt="...")`:

```markdown
Act as research retrospective analyst.

Read:
- experiments-clean.jsonl at <RETRO_JSONL path — the sanitized copy written by T1> (full iteration history); if missing, report ! BLOCKED and stop
- diary.md at <path> (if exists — for qualitative context)
- stats results at <RUN_DIR>/stats-results.json
- dead iteration summary at <RUN_DIR>/dead-iters.json
- suspicious jumps at <RUN_DIR>/suspicious-jumps.json

Produce a retrospective analysis covering:

1. **Strategy effectiveness**: which agent types (perf/code/ml/arch) had highest kept-rate and average delta? Rank them. Include per-agent iteration count, kept count, mean delta.
2. **Failure pattern analysis**: what approaches were repeatedly tried and reverted? Common failure modes? Group by pattern, not individual iteration.
3. **Diminishing returns**: at which iteration did improvement rate drop below 0.5% per iteration? Was the stopping point appropriate?
4. **Next hypotheses**: based on what worked and failed, generate 3–5 concrete next hypotheses. Write as hypotheses.jsonl-compatible file to <RUN_DIR>/hypotheses.jsonl — one JSON object per line, fields: hypothesis (str), rationale (str), confidence (float 0–1), expected_delta (str like "+2%"), priority (int 1=highest), source: "retro". Do NOT include feasible/blocker/codebase_mapping — feasibility annotation optional here; /research:run treats absent feasibility fields as feasible:true.
5. **Cross-run insights** (only if compare data present in stats-results.json): which run's strategy was more effective and why?

Write full retrospective to <RUN_DIR>/retrospective.md via Write tool.
Include ## Confidence block per quality-gates rules.
Return ONLY: {"status":"done","hypotheses":N,"file":"<RUN_DIR>/retrospective.md","confidence":0.N}
```

**Health monitoring note** (CLAUDE.md §6): research:scientist agent runs in background — spawn, then end turn; no filler call, no "waiting" line, no sleep. Arm and check its agent-watch deadline per `agent-resolution.md` §Agent waits — no polling. If completion notification arrives with no output file, treat as timed out.

**Post-call timeout check**: on completion notification, run the shared `agent-resolution.md` §Agent waits check before consuming the result, then verify:

- File `$RUN_DIR/retrospective.md` exists and has content → success
- File missing or empty → set `scientist_status = "timed_out"`, continue to T6; surface with ⏱ in report

Parse returned JSON envelope. Record `hypotheses` count and `confidence` for T6.

### Step T6: Write retro report

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
printf 'OUT='; python -I "$PLUGIN_ROOT/bin/resolve-anti-overwrite-path.py" .reports/research retro --branch-date --mkdir  # timeout: 5000 — counter suffix (-2, -3, …) when the file exists
```

Write full report to the printed `OUT` via Write tool.

```markdown
---
Title:         Retro — [goal]
Date:          [YYYY-MM-DD]
Scope:         [run-id] / [total] iterations
Focus:         retrospective analysis of ML optimization run
Agents:        research:scientist (T5)
Outcome:       IMPROVED | STALLED | PLATEAU | DIVERGED
Significance:  p=[value] ([significant|not significant] at alpha=[alpha]; kept-only — selection-biased, see caveat below)
Hypotheses:    [N] next steps generated
Confidence:    [score] — [key gaps]
Next steps:    /research:run … --hypothesis | /research:fortify
Path:          → .reports/research/retro-<branch>-<date>.md
---

## Retrospective: <goal>

**Run**: <run-id>
**Date**: <date>
**Iterations**: <total> (<kept> kept, <reverted> reverted, <other> other)
**Baseline**: <metric_key> = <baseline>
**Best**: <metric_key> = <best> (<delta>% improvement)

### Statistical Significance

| Test | N | Statistic | p-value | Significant? | Effect size |
| --- | --- | --- | --- | --- | --- |
| Wilcoxon vs baseline (run-1) | N | ... | ... | YES/NO (alpha=<alpha>) | r=... (<small/medium/large>) |
| Wilcoxon vs baseline (run-2) | N | ... | ... | YES/NO | r=... |

(Row labels drop the `(run-1)`/`(run-2)` suffix — plain "Wilcoxon vs baseline" — when `--compare` is not used, since there is only one run. Second row only if `--compare` used; when it is, add a note below the table: "Each row tests that run's kept iterations against its own baseline independently — not a direct statistical comparison between run-1 and run-2's improvement magnitudes." If N < 6: replace table with descriptive stats table — mean, median, min, max, std — and note "Insufficient data for significance testing (N=<N>)".)

**Effect size interpretation**: |r| < 0.3 = small, 0.3–0.5 = medium, > 0.5 = large.

> **Independence caveat** — Wilcoxon assumes independent samples. Sequential optimization iterations are typically autocorrelated; p-value is indicative only, not formally valid. If `dead_pct > 30%` from the Dead Iterations section, escalate caveat to HIGH: "p-value unreliable — high autocorrelation from dead-plateau windows."

> **Selection-bias caveat** — this test compares only KEPT iterations against the baseline. `/research:run` keeps an iteration only when its metric beats the running best (which starts at the baseline), so every kept value is beyond the baseline in the improvement direction *by construction*: all signed ranks share one sign and the one-sided p-value is a function of N alone (N=6 → p≈0.016). A `YES` in this table therefore records that ≥6 iterations were kept, not that improvement was independently validated. Genuine validation needs held-out data or independent repeat measurements not used for the keep/revert decision.

### Dead Iterations

| Start | End | Count | Type | Severity | Notes | Action |
| --- | --- | --- | --- | --- | --- | --- |
| ... | ... | ... | dead-plateau / dead-churn | MEDIUM | ... | <dead-plateau: raise keep noise floor or retire strategy · dead-churn: stop repeating approach, switch agent/files> |

(Every dead window is MEDIUM regardless of `dead_pct`; the `dead_pct > 30%` escalation applies to the Independence caveat only, not to window severity.)

Total dead: <N> of <total> (<pct>% of compute)

(If no dead windows: "No dead iteration windows detected (threshold=<threshold>)")

### Suspicious Metric Jumps

| Iteration | Delta | Sigma | Severity | Commit | Files Changed |
| --- | --- | --- | --- | --- | --- |
| ... | ... | ... | HIGH/MEDIUM | <sha> | <files> |

(If none: "No suspicious jumps detected")
(If insufficient data: "Insufficient data for jump detection (N=<N>)")

### Anomalies

| Pattern | Iteration(s) | Severity | Evidence | Action |
| --- | --- | --- | --- | --- |
| kept-regression / reverted-improvement / unreliable-timeout / config-repetition / truncated-log / threshold-advisory | ... | HIGH/MEDIUM/LOW | <agent, files, status, delta, commit> | <one concrete next action> |

(One row per detected instance. Pattern name, severity and default action come from `<notes>` Named anomaly patterns. If none: "No named anomalies detected".)

### Strategy Effectiveness

| Strategy | Kept | Tried | Keep-rate | Avg Delta | Best Delta |
| --- | --- | --- | --- | --- | --- |
| ... | ... | ... | ...% | ... | ... |

(From scientist retrospective. If scientist timed out: "Scientist agent timed out — strategy analysis unavailable")

### Failure Patterns
<From scientist retrospective — grouped failure modes>

### Diminishing Returns
<Iteration where improvement rate dropped below 0.5% per iteration, or "not applicable">

### Suggested Next Hypotheses

| # | Hypothesis | Rationale | Expected Delta | Confidence |
| --- | --- | --- | --- | --- |
| 1 | ... | ... | ... | 0.N |

Full retrospective: <RUN_DIR>/retrospective.md
Next hypotheses queue: <RUN_DIR>/hypotheses.jsonl

## Confidence
**Score**: 0.NN — [high|moderate|low]
**Finding confidence** (dead windows, suspicious jumps, classification errors, pattern detection): [high|moderate|low] — independent of statistical test availability
**Statistical test** (Wilcoxon p-value): [available: p=X | unavailable: scipy not installed — descriptive stats only]
**Gaps**:
- (-0.NN) [degraded Finding confidence above, only when moderate/low — named with its cause; statistical-test unavailability, unrun scripts or absent scipy list as (-0.00) unless a specific finding depends on them]
- (-0.NN) [other specific limitations]
```

### Step T7: Terminal summary and follow-up gate

Print compact summary to terminal only — do NOT repeat full report:

```text
---
Retro — <goal>
Run:           <run-id> (<total> iterations, <kept> kept)
Significance:  p=<value> (<significant|not significant> at alpha=<alpha>; kept-only, selection-biased — not independent validation)  [or: N=<N> insufficient]
Effect size:   r=<value> (<small|medium|large>)  [or: n/a]
Dead iters:    <N>/<total> (<pct>%)  [or: none]
Suspicious:    <N> jumps (<severity> — investigate: <sha1>, <sha2>)  [or: none]
Anomalies:     <N> (<n> HIGH — <pattern>@iter <i>, …)  [or: none]
Hypotheses:    <N> next steps generated
-> saved to .reports/research/retro-<branch>-<date>.md
---
Next: /research:run <program.md> --hypothesis <RUN_DIR>/hypotheses.jsonl    [only if scientist_status != "timed_out" AND <RUN_DIR>/hypotheses.jsonl exists]
     /research:fortify <run-id>    ← ablate kept changes
```

If `scientist_status == "timed_out"` or `<RUN_DIR>/hypotheses.jsonl` does not exist on disk, omit the `--hypothesis` Next line entirely and replace with: `Next: /research:fortify <run-id>    ← ablate kept changes; scientist analysis unavailable; no hypotheses queue generated`.

</workflow>

<notes>

- Retro read-only — never modifies code, commits, or writes to `.experiments/state/<run-id>/`
- `.experiments/retro-<timestamp>/` stores analysis scripts, intermediate JSON, scientist output, hypotheses.jsonl
- Retro run dirs don't write `result.jsonl` — exempt from automated 30-day TTL cleanup (per `.claude/rules/foundry-artifact-lifecycle.md`, installed via `/foundry:setup` — requires `foundry` plugin: no `result.jsonl` = cleanup skipped); remove manually when done (`rm -rf .experiments/retro-*/`) <!-- policy-sibling: plugins/cc_research/skills/fortify/SKILL.md, plugins/cc_research/skills/judge/SKILL.md, plugins/cc_research/skills/plan/SKILL.md, plugins/cc_research/skills/verify/SKILL.md — TTL-exemption note (no result.jsonl → skip 30-day cleanup) restated in each; keep in sync (plugins/CLAUDE.md §Policy Duplication Marker). -->
- `hypotheses.jsonl` uses `source: "retro"` — compatible with `--hypothesis` flag of `/research:run`; `"retro"` extends oracle schema (see `protocol.md`); feasibility fields omitted, treated as feasible:true by run
- `--compare` requires both runs use same program file, goal, program hash, metric command and metric direction; otherwise stop: `"Cannot compare runs of different programs (<field>): <value-1> vs <value-2>"`, `"Cannot compare runs with different metrics: <metric-1> vs <metric-2>"` or `"Cannot compare runs with different metric directions: <direction-1> vs <direction-2>"`
- Dead iteration threshold (`--threshold`) should match metric's noise floor — default 0.001 for normalized metrics; adjust for raw values (e.g. `--threshold 0.1` for loss in hundreds)
- Statistical tests assume metric values are independent samples — if iterations highly correlated (e.g. cumulative optimization), note limitation in report
- **Requires `scipy` in active Python environment** (`pip install scipy`) — `retro_analyze.py` runs Wilcoxon signed-rank test via `scipy.stats`. Without scipy, test skipped and `retro_analyze.py` returns `{"significant": false, "p_value": null, "reason": "scipy not installed"}`; report includes descriptive stats only (mean/median/min/max/std). Install: `pip install scipy` or `uv add scipy`.
- **Named anomaly patterns** (use consistently across reports; each instance is one row in the T6 Anomalies table with the severity and default action below):
  - `kept-regression` (HIGH): kept iteration where metric moved in wrong direction (negative delta for higher-is-better, positive delta for lower-is-better). Action: investigate why the keep gate passed; re-test reverting `<sha>` on top of the current best
  - `reverted-improvement` (MEDIUM): reverted iteration where metric moved in correct direction — reverted for non-metric reasons (performance, OOM, instability); flag as "improvement-when-reverted — consider revisiting with adjusted constraints". Action: check revert cause in diary/logs; revisit with adjusted constraints
  - `unreliable-timeout` (MEDIUM): reverted iteration with `status: "timeout"` — metric value unreliable; never count delta as valid improvement. Action: count as wasted; re-run with a raised timeout before trusting the delta
  - `config-repetition` (MEDIUM): same agent + same file(s) attempted 3+ times without crossing threshold — flag as "repeated-failure pattern". Action: retire that agent + file combination from the hypothesis queue
  - Run-integrity rows in the same table: `truncated-log` (HIGH) — T1 dropped a truncated last JSONL line; Action: recover or re-measure the dropped iteration before trusting `best_metric`. `threshold-advisory` (LOW) — T3 scale check fired; Action: if the default was automatically adjusted, report the applied threshold with no re-run; if the user supplied `--threshold`, retain it and suggest a re-run with the advisory value.
- **Findings vs observations**: a finding is a row in Dead Iterations, Suspicious Metric Jumps, or Anomalies. Any other remark (state/ledger iteration-count mismatch, keep-gate commentary, diminishing-returns notes) goes in one `Observations:` line under the Anomalies table, with no severity. Never add an ad-hoc findings table.

</notes>
