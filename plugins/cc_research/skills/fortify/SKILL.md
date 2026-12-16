---
name: fortify
description: Systematic ablation study runner. After research:run finds improvements, fortify identifies component candidates from git diff + diary, creates isolated git worktrees per ablation (main repo never modified), runs metric+guard in each worktree, ranks component importance, and optionally generates reviewer Q&A calibrated to a target venue.
argument-hint: '[<run-id>|<program.md>] [--venue <CVPR|NeurIPS|ICML|workshop>] [--max-ablations <N>] [--runs <N>] [--skip-run] [--keep "<items>"]'
effort: high
allowed-tools: Read, Write, Bash, Agent, TaskCreate, TaskUpdate, AskUserQuestion
disable-model-invocation: true
---

<objective>

Ablation study runner — after `/research:run` finds improvements, fortify identifies which components contributed, generates ablation variants (remove one component at a time), runs each in **isolated git worktrees** (main repo never modified), ranks component importance, optionally generates reviewer Q&A calibrated to venue.

NOT for: initial optimization loop (use `/research:run`); methodology validation (use `/research:judge`); paper-vs-code consistency (use `/research:verify`); hypothesis generation (use `research:scientist` directly). Fortify runs ablation studies on completed runs only.

</objective>

<constants>

```yaml
MAX_ABLATION_CANDIDATES:  8 (ceiling — scientist produces 3–8; --max-ablations caps further)
METRIC_TIMEOUT_MS:        config.metric_timeout_sec × 1000 (same effective metric limit as plan/judge/run; outer tool budget adds cleanup time)
GUARD_TIMEOUT_MS:         360000
GIT_OP_TIMEOUT_MS:        15000
METRIC_RUNS_DEFAULT:      3 (metric runs per variant; --runs <N> overrides, 1–10; 1 = no σ, threshold_pct = noise floor alone)
SANITY_DIVERGENCE_PCT:    2.0 (full-variant mean vs best_metric tolerance, widened to 2σ_full; beyond it fortify aborts)
NOISE_FLOOR_PCT:          2.0 (% of |full mean|; an ablation counts as an effect only beyond max(noise floor, 2σΔ))
IMPORTANCE_CLASS_CRITICAL: 50.0 (% of full metric lost)
IMPORTANCE_CLASS_SIGNIFICANT: 10.0
IMPORTANCE_HARMFUL_PCT:   -5.0 (importance_pct below this and beyond noise, |importance_pct| > threshold_pct = Potentially Harmful; [-5.0, -threshold_pct) = NEUTRAL)
FORTIFY_DIR_BASE:         .experiments
STATE_DIR_BASE:           .experiments/state
METRIC_CMD_SOURCE:        state.json .config.metric_cmd (campaign's real metric — no fail-open default; env METRIC_CMD overrides)
GUARD_CMD_SOURCE:         state.json .config.guard_cmd (campaign's real guard — no fail-open default; env GUARD_CMD overrides)
```

</constants>

**Environment overrides** — set these before invoking the skill to override per-variant defaults:

- `METRIC_CMD` — command run inside each variant worktree to measure the ablation metric (override; default sourced from source-run `state.json` `.config.metric_cmd`)
- `GUARD_CMD` — command run inside each variant worktree to detect regressions (override; default sourced from source-run `state.json` `.config.guard_cmd`)
- `STATE_DIR_BASE` — base directory for source-run state lookups (default: `.experiments/state`)
- `FORTIFY_DIR_BASE` — base directory for per-run fortify artifacts (default: `.experiments`)
- `SANITY_DIVERGENCE_PCT` / `NOISE_FLOOR_PCT` — full-variant reproduction tolerance and ablation noise floor, in percent (defaults above)

The constants block defaults above are YAML-only — bash blocks read environment variables (with `${VAR:-default}` fallback) and never source values directly from YAML.

<compaction>

- Key boundaries: end of F2 — ablation candidates identified by scientist; end of F4 — all ablation variant worktrees completed.
- Preserve at F2: FORTIFY_DIR (TMPDIR key), RUN_ID (TMPDIR key), ablation-candidates.jsonl path, best_metric from source run.
- Preserve at F4: FORTIFY_DIR, RUN_ID, results.jsonl and metric-runs.jsonl paths, fortify-runs (TMPDIR key) — ready for F5 importance ranking.
- 4d inner loop is resume-safe too: the run count per variant comes from `metric-runs.jsonl`, never memory, so a compaction mid-variant resumes at the next run.
- F4 loop is resume-safe: 4a-init's resume guard skips variants already terminal (non-timeout) in results.jsonl, so a mid-loop compaction resumes at the first pending variant — never re-runs a completed ablation; a timed-out variant still retries.
- Clear at F1 start (stale prior run) and at start of F8 terminal summary.
- Failed contract write → boundary block exits non-zero before the compaction gate: never compact on it; fix the path the helper names, re-run that block.

</compaction>

<workflow>

<!-- Agent resolution: see _RESEARCH_SHARED/agent-resolution.md -->

<!-- ../../assets/images/fortify-arch.svg diagrams the runs, gates and parallel fan-out. Documentation only, never loaded — update it in the same commit as any change to step order, gate placement, or agent fan-out. -->

## Agent Resolution

**Agent resolution**: load and follow the protocol below. Agent this skill dispatches: `research:scientist` (same plugin — always present while this skill runs, so no fallback row). The same block extracts `--keep` / `--venue` (F1 and F6 read the sentinels) and prints the unsupported-flag protocol used by the F1 flag check.

```bash
# loads: compaction-contract.md
# loads: unsupported-flag-protocol.md
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared --emit agent-resolution.md --emit unsupported-flag-protocol.md || exit 1  # timeout: 5000 — cold resolve; every later site reads the research-shared sentinel instead of re-running python
python -I "$PLUGIN_ROOT/bin/extract-keep-flag.py" fortify "$ARGUMENTS" --venue-choices CVPR,NeurIPS,ICML,workshop || exit $?  # timeout: 5000 — keep-items + venue sentinels; empty venue → F6 skip rule; exit 2 on an invalid venue
```

## CRITICAL: Worktree-based isolation

**Do NOT use `git checkout -b <branch>` for ablations** — dirties main working tree, corrupts concurrent tool calls. Each ablation gets own git worktree under `$FORTIFY_DIR/worktrees/<variant>`, created from `best_commit`. Main working tree NEVER modified. Cleanup checks each freshly created tree and sweeps only the run's variant root.

## Fortify Mode (Steps F1–F8)

**Task tracking**: create tasks for F1, F2, F3, F4, F5, F6, F7, F8 at start, all in the same response as the first real tool call. Every later `TaskUpdate` rides with the next real tool call — never a bookkeeping-only turn; the one standalone call is a `completed` right before a long report.

## Step F1: Locate source run, parse flags, and validate judge approval

Extract flags: `--venue <VENUE>`, `--max-ablations <N>`, `--runs <N>`, `--skip-run`, `--keep "<items>"`.

**Unsupported flag check**: follow the protocol printed by the Agent Resolution block above (it also extracted `--keep` / `--venue`). Supported flags for this skill: `--venue`, `--max-ablations`, `--runs`, `--skip-run`, `--keep`.

Automatic selection ranks completed and goal-achieved runs by timezone-aware `completed_at`, falling back to the `state.json` modification time when the stamp is missing or invalid. The greatest run ID in lexical order wins ties. Adding notes to a run directory never changes its rank.

**Input resolution** (priority order):

1. Before source-run lookup, any positional input that is not a run-id or a `program.md` path → out of scope. Print only this line, then stop:
   ```text
   fortify: out of scope — expects a completed /research:run campaign (run-id or program.md). Route: /research:run → /research:judge → /research:fortify
   ```
   Never review, correct, summarise or comment on the out-of-scope input's content. Return zero findings and no edits or incidental review.
2. Explicit `<run-id>` argument → read `$STATE_DIR_BASE/<run-id>/state.json`; require `status: completed` or `status: goal-achieved`
3. Explicit `<program.md>` argument → scan `$STATE_DIR_BASE/*/state.json` for matching `program_file`, pick latest with `status: completed` or `status: goal-achieved`
4. No argument → scan `$STATE_DIR_BASE/`, pick latest with `status: completed` or `status: goal-achieved`
5. None found → stop:
   ```text
   fortify: No completed run found. Run /research:run first.
   ```

> `METRIC_CMD`/`GUARD_CMD` are NOT defaulted — sourced from source-run `state.json` after `$RUN_ID` resolves (block below). No fail-open default: `git diff --stat HEAD` always exits 0, so a defaulted guard would be a no-op that never catches ablation regressions.

**One block** initializes the base directories (constants YAML is not auto-exported; environment overrides honored), assigns `$RUN_ID` from input resolution above, sources `metric_cmd`/`guard_cmd` from the campaign — env override first, then source-run `state.json` `.config`, fail closed if neither present — scans for the judge verdict, gates on it and pre-computes the run directory. Judge skill writes it to `.reports/research/judge-<branch>-<date>.md`; the scan looks for the APPROVED verdict line (exit 1 = BLOCKED), then an explicit bash gate stops anything but APPROVED before the run directory exists — prose alone never halts execution:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"
FORTIFY_DIR_BASE="${FORTIFY_DIR_BASE:-.experiments}"
# probe first: jq missing would empty METRIC_CMD/GUARD_CMD below → misreported as `.config missing`
command -v jq >/dev/null 2>&1 || { echo "! MISSING — jq not on PATH; fortify reads state.json with jq. Install jq, then re-run /research:fortify."; exit 1; }
# --keep-state: no eval; prefix fortify-args so the raw --venue value never overwrites the validated fortify-venue sentinel; --inlined: fortify's first block already cleared
python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py" --flags skip-run --value-flags venue,max-ablations,runs --keep-state fortify-args --inlined -- "$ARGUMENTS" >/dev/null;  # timeout: 5000
IFS= read -r VALUE_RUNS < "${TMPDIR:-/tmp}/fortify-args-runs-${CSID}" 2>/dev/null || VALUE_RUNS=""
IFS= read -r VALUE_MAX_ABLATIONS < "${TMPDIR:-/tmp}/fortify-args-max-ablations-${CSID}" 2>/dev/null || VALUE_MAX_ABLATIONS=""
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/fortify-args-clean-args-${CSID}" 2>/dev/null || CLEAN_ARGS=""
FORTIFY_RUNS="${VALUE_RUNS:-3}"  # METRIC_RUNS_DEFAULT
case "$FORTIFY_RUNS" in ''|*[!0-9]*) echo "! BLOCKED — --runs '$FORTIFY_RUNS' is not an integer 1-10"; exit 1;; esac
[ "$FORTIFY_RUNS" -ge 1 ] && [ "$FORTIFY_RUNS" -le 10 ] || { echo "! BLOCKED — --runs $FORTIFY_RUNS outside 1-10"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-runs-${CSID}" "$FORTIFY_RUNS" || exit $?;  # for 4d-record + post-loop rank (Check 41)
# degenerate --max-ablations: non-numeric treated same as <=1 (avoids bash arithmetic error on e.g. "abc")
if [ -n "$VALUE_MAX_ABLATIONS" ]; then
  case "$VALUE_MAX_ABLATIONS" in
    *[!0-9]*) echo "⚠ --max-ablations $VALUE_MAX_ABLATIONS leaves no components to ablate beyond the full baseline — importance-ranking table (F7) will be empty. Did you mean a higher value?" ;;
    *) [ "$VALUE_MAX_ABLATIONS" -le 1 ] && echo "⚠ --max-ablations $VALUE_MAX_ABLATIONS leaves no components to ablate beyond the full baseline — importance-ranking table (F7) will be empty. Did you mean a higher value?" ;;
  esac
fi
_ARG1=$(echo "$CLEAN_ARGS" | awk '{print $1}')
if [ -n "$_ARG1" ] && [ "${_ARG1#-}" = "$_ARG1" ] && [ ! -f "$_ARG1" ] && [ -d "$STATE_DIR_BASE/$_ARG1" ]; then
  RUN_ID="$_ARG1"
elif [ -n "$_ARG1" ] && [ -f "$_ARG1" ]; then
  # program.md path  <!-- loads: find_run_id.py -->
  RUN_ID=$(python -I "$PLUGIN_ROOT/bin/find_run_id.py" "$STATE_DIR_BASE" --match-program "$_ARG1" 2>/dev/null)
else
  RUN_ID=$(python -I "$PLUGIN_ROOT/bin/find_run_id.py" "$STATE_DIR_BASE" 2>/dev/null)
fi
[ -z "$RUN_ID" ] && { echo "fortify: No completed run found. Run /research:run first."; exit 1; }
printf '%s\n' "$RUN_ID" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-run-id-${CSID}" - || exit $?;  # for later blocks (Check 41)
STATE_JSON="$STATE_DIR_BASE/$RUN_ID/state.json"
_SOURCE_STATUS=$(jq -b -r '.status // empty' "$STATE_JSON" 2>/dev/null)
case "$_SOURCE_STATUS" in completed|goal-achieved) ;; *) echo "fortify: run $RUN_ID status '${_SOURCE_STATUS:-missing}' — fortify needs a completed or goal-achieved campaign. Finish it with /research:run first."; exit 1;; esac
_COMPUTE=$(jq -b -r '.config.compute // "local"' "$STATE_JSON" 2>/dev/null)
IFS= read -r _SKIP_RUN < "${TMPDIR:-/tmp}/fortify-args-skip-run-${CSID}" 2>/dev/null || _SKIP_RUN=false
[ "$_COMPUTE" = local ] || [ "$_SKIP_RUN" = true ] || { echo "! UNSUPPORTED — fortify supports local compute only (the source campaign used compute=$_COMPUTE)"; exit 1; }
[ -n "$METRIC_CMD" ] || METRIC_CMD=$(jq -b -r '.config.metric_cmd // empty' "$STATE_JSON" 2>/dev/null)
[ -n "$GUARD_CMD" ] || GUARD_CMD=$(jq -b -r '.config.guard_cmd // empty' "$STATE_JSON" 2>/dev/null)
if [ -z "$METRIC_CMD" ] || [ -z "$GUARD_CMD" ]; then
  echo "fortify: BLOCKED — $STATE_JSON .config missing metric_cmd/guard_cmd; ablation needs the campaign's real metric and guard commands."
  echo "Re-run /research:run to regenerate state.json, or set METRIC_CMD/GUARD_CMD in the environment."
  exit 1
fi
# value + LF through stdin (a command may start with `-`) — 4d/4e reload via `read -r VAR<f||VAR=""`; no trailing newline → read fails → || wipes value → false BLOCK
printf '%s\n' "$METRIC_CMD" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-metric-cmd-${CSID}" - || exit $?;  # for 4d (Check 41)
printf '%s\n' "$GUARD_CMD" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-guard-cmd-${CSID}" - || exit $?;  # for 4e (Check 41)
python -I "$PLUGIN_ROOT/bin/find_judge_verdict.py" --state-dir-base "${STATE_DIR_BASE:-.experiments/state}" --run-id "$RUN_ID" || exit 1  # timeout: 5000 — writes program-file + judge-verdict sentinels; exit 1 = BLOCKED
# REJECTED default = fail closed; gate appends actual verdict itself, message never interpolates it; one line, a multi-line quote would drop this block's per-command manifest entries
_GATE_MSG="fortify: BLOCKED — no APPROVED judge verdict found for this program; stopping before implementation (F1–F7). Ablation studies require an approved baseline. Run: /research:judge <program.md>"
python -I "$PLUGIN_ROOT/bin/gate-on-sentinel.py" "${TMPDIR:-/tmp}/fortify-judge-verdict-${CSID}" APPROVED REJECTED "$_GATE_MSG" || exit 1
FORTIFY_DIR=$(python -I "$PLUGIN_ROOT/bin/make_run_dir.py" "fortify" ".experiments" 2>/dev/null)  # timeout: 5000
[ -z "$FORTIFY_DIR" ] && { echo "! make_run_dir.py failed — ensure research plugin installed"; exit 1; }
mkdir -p "$FORTIFY_DIR"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-dir-${CSID}" "$FORTIFY_DIR" || exit $?;  # for F2/F4-loop/F6; make_run_dir non-idempotent (Check 41)
WORKTREE_BASE="$FORTIFY_DIR/worktrees"
mkdir -p "$WORKTREE_BASE"
echo "FORTIFY_DIR=$FORTIFY_DIR"  # prose paths ($FORTIFY_DIR/diff.txt …) substitute this printed value
```

The gate enforces `JUDGE_VERDICT == "APPROVED"`. The program cross-match above guarantees the verdict was issued for the current experiment — fortify cannot ablate against a different program's verdict.

> Note: do NOT infer from `methodology.md` alone — `methodology_rating: sound` is one input to verdict, not verdict itself. Only `## Verdict` line in judge output file is authoritative.

Read from `state.json`: `goal`, `best_metric`, `best_commit`, `config` (including `metric_cmd`, `guard_cmd`, `compute`), `program_file`.

Also read `baseline_commit` — iteration 0 commit from `experiments.jsonl` (first line, `status: "baseline"`, field `"commit"`).

## Step F2: Identify ablation candidates via scientist

Gather two inputs for scientist:

1. **Git diff**: run `git diff <baseline_commit>...<best_commit> --stat` (summary) and full `git diff <baseline_commit>...<best_commit>`. If full diff exceeds ~200 lines, write to `$FORTIFY_DIR/diff.txt` via Write tool; otherwise inline in prompt.
2. **Experiment history**: paths to `experiments.jsonl` and `diary.md` from source run directory.

<!-- policy-sibling: plugins/cc_research/skills/judge/SKILL.md, plugins/cc_research/skills/verify/SKILL.md, plugins/cc_research/skills/plan/SKILL.md, plugins/cc_research/skills/topic/SKILL.md, plugins/cc_research/skills/retro/SKILL.md, plugins/cc_research/skills/topic/modes/plan.md, plugins/cc_research/skills/topic/modes/team.md — Agent-budget spawn-envelope rule restated in each; keep in sync (plugins/CLAUDE.md §Policy Duplication Marker). -->

> **Agent budget** — every spawn prompt must require an envelope even on exhaustion — `partial: true` plus what was finished.

Spawn `research:scientist` via `Agent(subagent_type="research:scientist", name="analyze-ablation", description="Analyze the ablation evidence", prompt="...")` with the post-hoc timeout of the Spawn note below (15-min deadline; `agent-resolution.md` §Agent waits — no polling).

Before building the prompt, substitute all bash variables into a single concrete string — never pass literal `<FORTIFY_DIR>` or `<path>` placeholders to the agent:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"  # default (Check 41)
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/fortify-run-id-${CSID}" 2>/dev/null || RUN_ID=""  # reload (Check 41)
IFS= read -r FORTIFY_DIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || FORTIFY_DIR=""  # reload (Check 41)
EXPERIMENTS_PATH="$STATE_DIR_BASE/$RUN_ID/experiments.jsonl"
DIARY_PATH="$STATE_DIR_BASE/$RUN_ID/diary.md"
F2_PROMPT="Act as an ML ablation study designer.

Read:
- git diff at ${FORTIFY_DIR}/diff.txt (or inline if small)
- experiments.jsonl at ${EXPERIMENTS_PATH} (filter for entries with status: 'kept')
- diary.md at ${DIARY_PATH} (if exists)

Identify 3-8 distinct logical components changed during this run.
A component = a logically independent change removable on its own.

For each component produce one JSON line to ${FORTIFY_DIR}/ablation-candidates.jsonl:
{
  \"component_id\": <int>,
  \"name\": \"<descriptive name, e.g. 'learning rate warmup'>\",
  \"description\": \"<what it does and why it was introduced>\",
  \"files\": [\"<file:line range>\"],
  \"revert_commits\": [\"<commit SHA>\"],
  \"expected_importance\": \"HIGH|MEDIUM|LOW\"
}

Write your analysis to ${FORTIFY_DIR}/candidates-analysis.md.
Include ## Confidence block.
Return ONLY: {\"status\":\"done\",\"components\":N,\"file\":\"${FORTIFY_DIR}/ablation-candidates.jsonl\",\"confidence\":0.N}"
[ -n "$FORTIFY_DIR" ] || { echo "! BLOCKED — fortify-dir sentinel missing; run the F1 run-dir block first"; exit 1; }
echo "$F2_PROMPT"  # shell variables die with this call — the printed text is what Agent() receives
```

Pass the printed `$F2_PROMPT` text (fully expanded) as the `prompt=` argument to `Agent(...)`.

**Spawn note**: the F2 scientist runs in the background — spawn, then end the turn; no filler call, no "waiting" line, no sleep (CLAUDE.md §6). Timeout is handled post-hoc — on the completion notification, check `$FORTIFY_DIR/ablation-candidates.jsonl`; if missing or empty, stop with `"fortify: Scientist timed out. Check $FORTIFY_DIR/ for partial output."` and surface with ⏱.

Read `ablation-candidates.jsonl` after scientist completes. If `--max-ablations <M>` specified and component count + 1 (for full variant) exceeds M: sort by `expected_importance` (HIGH first, then MEDIUM, then LOW), keep top M-1 components plus always include `full` sanity-check variant. **Log dropped components**: list each dropped component by `component_id` and `expected_importance` in the Step F7 report's Skipped Variants section and the Step F8 terminal summary (text written before a tool call can arrive as an empty progress update) so users can verify the scientist's importance estimates before proceeding.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# boundary 1: F2 done, candidates ready (compaction-contract.md §Lifecycle)
IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/fortify-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
IFS= read -r _FORTIFY_DIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || _FORTIFY_DIR=""
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel fortify-keep-items "research:fortify" "ablation-execution (after F2 candidates identified)" "${_FORTIFY_DIR}" "run-id=${_RUN_ID}, fortify-dir=${_FORTIFY_DIR}, candidates=${_FORTIFY_DIR}/ablation-candidates.jsonl, variants=${_FORTIFY_DIR}/variants.jsonl" "F3 generate variants → F4 run worktrees sequentially" -- calls_ahead=80 "drop=git diff, scientist prompt and candidate analysis" || exit $?  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/compaction_boundary.py"  # timeout: 60000 — prints the Boundary step, then the foundry gate decision; follow it
```

**`--skip-run` early exit**: if `--skip-run` flag present, print candidate table (component_id, name, description, files, expected_importance) and exit. No ablation execution. Mark tasks F3, F4, F5, F6, F7 `deleted` via TaskUpdate (`skipped` is not a valid task status). Print all three lines (no `.reports/research/fortify-*.md` is written in `--skip-run` mode — only `ablation-candidates.jsonl` lives under `$FORTIFY_DIR`; surface `$FORTIFY_DIR` explicitly so the user can locate the candidate list):

```text
fortify: --skip-run — <N> candidates identified.
Candidates artifact: $FORTIFY_DIR/ablation-candidates.jsonl
Next: /research:fortify without --skip-run to execute ablations
```

Jump to F8 (skip-run variant).

## Step F3: Generate ablation variants

For each component from F2, one ablation variant: `no-<component-name>` (ASCII slug — lowercase letters, digits and hyphens only; translate any non-ASCII component label before writing `variant_name`). Keep the descriptive label in `component_removed`. ASCII identifiers keep jq's ASCII case conversion and the worktree helper's Python Unicode case conversion identical. Plus one `full` variant (sanity check — should reproduce `best_metric`), always **line 1**: 4a-init refuses any other first line, and no ablation runs until `full` completed within tolerance.

Write variant configs to `$FORTIFY_DIR/variants.jsonl` via Write tool — one JSON line per variant:

```json
{"variant_name": "full", "component_removed": null, "revert_commits": [], "revert_strategy": "none"}
{"variant_name": "no-<name>", "component_removed": "<name>", "revert_commits": ["<sha1>", "<sha2>"], "revert_strategy": "git-revert"}
```

## Step F4: Run ablation variants via worktrees

Run each variant **sequentially** — parallel worktrees would conflict.

**Before loop — store original working directory and initialize the cursor:**

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
ORIG_DIR=$(python -c 'import sys; from pathlib import Path; sys.stdout.buffer.write(Path.cwd().resolve().as_posix().encode("utf-8"))') || exit $?  # timeout: 3000
printf '%s\n' "$ORIG_DIR" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-orig-dir-${CSID}" - || exit $?;  # for 4f cleanup cd (Check 41)
IFS= read -r FORTIFY_DIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || FORTIFY_DIR="";  # reload (Check 41)
[ -n "$FORTIFY_DIR" ] || { echo "! BLOCKED — fortify-dir sentinel missing; cannot initialize the loop"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-variant-idx-${CSID}" 1 || exit $?;  # 1-based cursor — loop's only identity across fences (Check 41)

STATE_DIR_BASE="${STATE_DIR_BASE:-.experiments/state}"  # default (Check 41)
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/fortify-run-id-${CSID}" 2>/dev/null || RUN_ID="";  # reload (Check 41)
best_commit=$(jq -b -r '.best_commit // empty' "$STATE_DIR_BASE/$RUN_ID/state.json" 2>/dev/null)
printf '%s\n' "$best_commit" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-source-best-commit-${CSID}" - || exit $?;  # raw value (Check 41)

# F-04: must be concrete SHA — branch tip would advance + pollute history on later revert
if ! best_commit_sha=$(git rev-parse --verify "$best_commit^{commit}" 2>/dev/null); then
    echo "! BLOCKED — best_commit '$best_commit' does not resolve to a commit. Re-run source experiment or correct state.json."
    exit 1
fi
best_commit="$best_commit_sha"  # worktree add always sees a SHA → detached HEAD
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-best-commit-${CSID}" "$best_commit" || exit $?;  # for 4a worktree-add (Check 41)
```

**On interrupt** (user abort or unexpected error mid-loop): `cd "$ORIG_DIR"` in a separate call, then run the post-loop sweep below. Leave unrelated registrations alone.

**Loop control**: run 4a-init through 4g-advance once per line of `variants.jsonl`, in file order. The iteration cursor lives in the `fortify-variant-idx-${CSID}` sentinel (initialized to 1 above, advanced at 4g-advance — or by the resume guard on skip) — never in a shell variable, which would die between blocks. Stop the loop when 4a-init reports the cursor is past the last line.

Each Bash call costs a ~12 s round-trip, so 4a-init combines the cursor read and resume guard in one block. The remaining splits protect sequencing (4b and the 4f pair keep `cd` out of compound commands, and 4b-assert leads 4c call 1, where no `cd` rides along; 4c separates revert input from execution; 4d and 4e each hold a `timeout: 360000` and cannot share one call under the 600 s ceiling; 4g-advance is the tail of 4g's block, so it can only run after the on-disk record). Repeated metric runs add, per run, one 4d call plus a `.rec` Write and the 4d-record block — N runs cannot share one call for the same 600 s reason.

**4a-init. Read the current variant's spec by cursor and apply the resume guard** (run before 4a/4b/4c/4d/4e, which read the name it persists):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r FORTIFY_DIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || FORTIFY_DIR=""  # reload (Check 41)
python -I "$PLUGIN_ROOT/bin/fortify_next_variant.py" -- "$FORTIFY_DIR"  # timeout: 5000 — cursor + resume guard
```

`! BLOCKED` or `FORTIFY_LOOP_DONE=1` printed → do NOT run 4a–4g for this iteration; halt the loop and continue at the post-loop step. `! BLOCKED` covers the full-first gate too: line 1 not `full`, or — past line 1 — the `full` record not `completed` (`diverged`, `metric-failed`, absent). `FORTIFY_SKIP_VARIANT=1` printed → the cursor is already advanced: go straight back to 4a-init for the next variant; with `FORTIFY_STALE_WORKTREE=1` after it, an interrupted run recorded this variant but never cleaned it up → run both 4f blocks once first. `FORTIFY_STALE_WORKTREE=1` printed without a skip → an interrupted earlier attempt left this variant's path occupied: run both 4f blocks once, then 4a. 4f removes only a tree it can prove is this loop's own and holding no work; 4a stops when the path stays occupied → report it and run the post-loop sweep. A kept or retired checkout keeps its path, and a fresh Fortify run gets a fresh variant directory.

**4a. Create isolated worktree at best_commit:**

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _FDIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" || exit 1
IFS= read -r _VNAME < "${TMPDIR:-/tmp}/fortify-variant-name-${CSID}" || exit 1
IFS= read -r _BEST < "${TMPDIR:-/tmp}/fortify-best-commit-${CSID}" || exit 1
case "$_VNAME" in */*|*'\'*|*[[:cntrl:]]*|variant-) exit 1 ;; variant-*) ;; *) exit 1 ;; esac
[ -n "$_FDIR" ] && [ -n "$_BEST" ] || exit 1
_WT="$_FDIR/worktrees/$_VNAME"
[ ! -e "$_WT" ] && [ ! -L "$_WT" ] || { echo "! BLOCKED — variant path already occupied: $_WT"; exit 1; }
git worktree add --detach -- "$_WT" "$_BEST" || exit $?  # timeout: 15000
_ADMIN=$(git -C "$_WT" rev-parse --absolute-git-dir) || exit 1
_OWNED=$(git -C "$_WT" rev-parse --verify HEAD) || exit 1
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_ADMIN/fortify-owned-head" "$_OWNED" || exit $?
echo "FORTIFY_WORKTREE_READY=1"
```

Continue to 4b only after `FORTIFY_WORKTREE_READY=1`. Any other result → report the failure and continue at the post-loop sweep. The marker lives in the checkout's Git administrative directory, so an unrelated checkout that reuses the same path does not inherit teardown authority.

**No `trap` here — deliberate.** An EXIT trap would fire as soon as the creation call ends, before 4b enters the checkout. Run 4f after each variant and use the run-local sweep after the loop or an interruption.

**4b. Navigate into worktree** (two separate Bash calls — cd first, then command; CWD persists between calls):

```bash
# inline: `cd` stays first token; CSID inlined, same reason (Check 41)
cd "$(IFS= read -r _FDIR < "${TMPDIR:-/tmp}/fortify-dir-${CLAUDE_CODE_SESSION_ID:-$PPID}" && printf '%s' "$_FDIR")/worktrees/$(IFS= read -r _VNAME < "${TMPDIR:-/tmp}/fortify-variant-name-${CLAUDE_CODE_SESSION_ID:-$PPID}" && printf '%s' "$_VNAME")"  # timeout: 3000
```

**4b-assert. Confirm the `cd` actually landed inside a worktree** — the first lines of 4c Bash call 1, which runs in its own Bash call after 4b so CWD carries over.

> **Not merged into 4b — deliberate.** Folding the assertion into the `cd` call would put directory navigation and a command in one Bash call, which `claude-config.md` §Directory Navigation Commands forbids outright: a prefix allow-rule earned by the leading `cd` covers whatever rides behind the `&&`, and here what rides behind it is the gate protecting the main working tree from 4c's `git revert`. The assertion therefore leads 4c Bash call 1 — same cwd, no `cd` in that call, no extra round-trip.

`! BLOCKED` printed → do NOT run 4c/4d/4e. Nothing was created to clean up beyond the worktree itself: go to 4f, then record the variant at 4g with `status: "metric-failed"`, `metric: null`, so an unmeasured variant stays visible in the report. Call 1 empties the sorted-revert sentinel before asserting, so a stray Bash call 2 cannot replay the previous variant's SHAs. Without this assertion a failed `cd` leaves CWD at the repo root and 4c's `git revert` commits into the user's checked-out branch.

**4c. Apply revert (skip for `full` variant):**

For `full` variant: no changes — run Bash call 1 only (it asserts the worktree, then prints the full-variant skip), skip call 2 and go to 4d.

For `no-<component>` variant: revert component's commits.

The block orders the SHAs newest first (a walk of the commit graph puts every commit before its parents, whatever order the scientist wrote `revert_commits` in and even for commits made in the same second), which avoids revert conflicts. An entry that is not a commit id (blank, non-hex or not a string) makes the whole set unresolvable, so the variant is recorded `revert-missing` and skipped: a component is reverted entirely or not at all.

**Bash call 1 — assert the worktree, extract and order revert_commits via jq + `git rev-list`** (jq-based JSONL filter avoids per-iteration approval prompt):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r ORIG_DIR < "${TMPDIR:-/tmp}/fortify-orig-dir-${CSID}" 2>/dev/null || ORIG_DIR=""
IFS= read -r FORTIFY_DIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || FORTIFY_DIR="";  # reload (Check 41)
IFS= read -r VARIANT_NAME < "${TMPDIR:-/tmp}/fortify-variant-name-${CSID}" 2>/dev/null || VARIANT_NAME="";  # reload (Check 41)
# empty first: a BLOCKED assert, the full skip or a revert-missing skip must not leave the previous variant's SHAs for a stray Bash call 2
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-revert-sorted-${CSID}" || exit $?
[ -n "$ORIG_DIR" ] && [ -n "$FORTIFY_DIR" ] || { echo "! BLOCKED — orig-dir/fortify-dir sentinel missing; cannot read revert commits"; exit 1; }
# FORTIFY_DIR is relative to ORIG_DIR; the assert runs from the worktree, so anchor it first
case "$FORTIFY_DIR" in /*) ;; *) FORTIFY_DIR="$ORIG_DIR/$FORTIFY_DIR";; esac
# Compare directory identity: Git Bash and native tools can spell the same Windows path differently.
[ -n "$ORIG_DIR" ] && [ -n "$VARIANT_NAME" ] && [ . -ef "$FORTIFY_DIR/worktrees/$VARIANT_NAME" ] || { echo "! BLOCKED — not inside a variant worktree (4b cd failed); refusing to run revert/metric/guard against the main repo"; exit 1; }  # timeout: 3000
# full has nothing to revert; the assert above already covered its worktree
case "$VARIANT_NAME" in variant-full) echo "full variant — no revert; skip Bash call 2, run 4d"; exit 0;; esac
# mirror normalise_variant_name (spaces→hyphens, lowercase, strip `variant-`); non-string name never matches
# no backslash pairs: MSYS bash launched by a native process halves them, jq then fails to compile; `$` + non-hex test = end anchor
REVERT_COMMITS_RAW=$(jq -b -rs --arg vn "$VARIANT_NAME" 'def n: if type=="string" then gsub(" ";"-")|ascii_downcase|ltrimstr("variant-") else null end; ($vn|n) as $k | map(select($k != "" and (.variant_name|n)==$k)) | select(length==1) | .[0].revert_commits | select(type=="array" and all(.[]; type=="string" and test("^[0-9A-Fa-f]{4,64}$") and (test("[^0-9A-Fa-f]")|not))) | .[]' "$FORTIFY_DIR/variants.jsonl" 2>/dev/null) || REVERT_COMMITS_RAW=""  # timeout: 5000
# no shell loop — emit skip token so 4d/4e are genuinely bypassed
[ -z "$REVERT_COMMITS_RAW" ] && { echo "⚠ No revert_commits for $VARIANT_NAME — skipping"; echo '{"variant":"'$VARIANT_NAME'","status":"revert-missing"}' >> "$FORTIFY_DIR/results.jsonl"; echo "FORTIFY_SKIP_VARIANT=1"; exit 0; }
# resolve to full SHAs; one unresolvable SHA (a blank or non-hex entry included) fails the whole call → empty → skip, never a partial revert
REVERT_COMMITS_SORTED=$(printf '%s\n' "$REVERT_COMMITS_RAW" | git rev-list --topo-order --no-walk --stdin 2>/dev/null | tr '\n' ' ')
# --no-walk keeps input order on equal commit dates → take the same set from a real walk: children before parents
_PICKED=$(printf '%s' "$REVERT_COMMITS_SORTED" | tr ' ' '\n')
[ -z "$_PICKED" ] || REVERT_COMMITS_SORTED=$(printf '%s\n' "$_PICKED" | git rev-list --topo-order --stdin 2>/dev/null | grep -Fx "$_PICKED" | tr '\n' ' ')  # timeout: 15000
[ -z "$REVERT_COMMITS_SORTED" ] && { echo "⚠ revert_commits do not resolve for $VARIANT_NAME — skipping"; echo '{"variant":"'$VARIANT_NAME'","status":"revert-missing"}' >> "$FORTIFY_DIR/results.jsonl"; echo "FORTIFY_SKIP_VARIANT=1"; exit 0; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/fortify-revert-sorted-${CSID}" "$REVERT_COMMITS_SORTED" || exit $?;  # for git-revert (Check 41)
```

**Bash call 2 — apply revert** (separated so first-token allow-list matches `git`):

```bash
# inline, unquoted (multi-SHA word-split); `git` stays first token (Check 41)
git revert $(IFS= read -r _REVERT < "${TMPDIR:-/tmp}/fortify-revert-sorted-${CLAUDE_CODE_SESSION_ID:-$PPID}" && printf '%s' "$_REVERT") --no-edit  # timeout: 15000
_REVERT_EXIT=$?
_ADMIN=$(git rev-parse --absolute-git-dir) || exit 1
[ -f "$_ADMIN/fortify-owned-head" ] || exit 1
# A conflict left in the variant would keep 4f from removing it; only an owned variant tree is aborted.
[ "$_REVERT_EXIT" -eq 0 ] || { git revert --abort >/dev/null 2>&1; exit "$_REVERT_EXIT"; }
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
_OWNED=$(git rev-parse --verify HEAD) || exit 1
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_ADMIN/fortify-owned-head" "$_OWNED" || exit $?
```

`FORTIFY_SKIP_VARIANT=1` printed by the revert-setup block → jump to 4f (cleanup), skipping 4d/4e. The block already wrote this variant's `results.jsonl` line, so 4g has nothing to stage: after 4f run 4g's block (it finds that line in the ledger and only advances) to avoid repeating the variant.

If revert produces merge conflicts: jump to 4f (cleanup) first, then Write `{"variant":"<name>","status":"revert-conflict",...}` to `$FORTIFY_DIR/results.jsonl.rec` with the Write tool and run 4g's block (it appends the record and advances the cursor). Never 4g before 4f: an interruption between them would resume at the next variant and leave this checkout behind.

**4d. Run metric_cmd in worktree:**

Before measuring, check only that project scripts and modules executed by `metric_cmd` resolve inside the variant worktree, including any absolute code paths or internal directory changes that select code. Absolute data paths into the original repository are allowed and must never trigger this stop. Use a variant-relative command through the existing `METRIC_CMD` override when needed; if the executed project code cannot be established as belonging to the variant worktree, stop with `! BLOCKED — metric source checkout unverified`. Baseline equality alone cannot establish this. Every call below checks the variant's physical cwd and HEAD, saves a checkout snapshot before execution, and verifies HEAD again afterward; 4d-record binds that evidence to the numeric sample. Any `! BLOCKED` from 4d or 4d-record halts measurement and ranking; run 4f cleanup and report the blocker.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r ORIG_DIR < "${TMPDIR:-/tmp}/fortify-orig-dir-${CSID}" 2>/dev/null || ORIG_DIR=""
IFS= read -r _FDIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || _FDIR=""
IFS= read -r VARIANT_NAME < "${TMPDIR:-/tmp}/fortify-variant-name-${CSID}" 2>/dev/null || VARIANT_NAME=""
[ -n "$ORIG_DIR" ] && [ -n "$_FDIR" ] && [ -n "$VARIANT_NAME" ] || { echo "! BLOCKED — metric checkout sentinels missing"; exit 1; }
case "$_FDIR" in /*) ;; *) _FDIR="$ORIG_DIR/$_FDIR";; esac
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_FDIR/metric-checkout.json" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_FDIR/metric-checkout-verified.json" || exit $?
[ . -ef "$_FDIR/worktrees/$VARIANT_NAME" ] || { echo "! BLOCKED — metric cwd does not match variant checkout"; exit 1; }
# Native Python spelling keeps receipts consistent with native helpers, including under Git Bash.
_CHECKOUT_CWD=$(python -c 'import sys; from pathlib import Path; sys.stdout.buffer.write(Path.cwd().resolve().as_posix().encode("utf-8"))') || exit $?
_CHECKOUT_HEAD=$(git rev-parse --verify HEAD) || exit 1
IFS= read -r _BEST < "${TMPDIR:-/tmp}/fortify-best-commit-${CSID}" 2>/dev/null || _BEST=""
IFS= read -r _REVERTS < "${TMPDIR:-/tmp}/fortify-revert-sorted-${CSID}" 2>/dev/null || _REVERTS=""
case "$VARIANT_NAME" in variant-full) _REVERTS="";; *) [ -n "$_REVERTS" ] || { echo "! BLOCKED — variant checkout is not best_commit plus its reverts"; exit 1; };; esac
[ -n "$_BEST" ] && git merge-base --is-ancestor "$_BEST" HEAD && [ "$(git rev-list --count "$_BEST..HEAD")" -eq "$(printf '%s' "$_REVERTS" | wc -w)" ] || { echo "! BLOCKED — variant checkout is not best_commit plus its reverts"; exit 1; }
_RECEIPT=$(jq -b -cn --arg variant "$VARIANT_NAME" --arg cwd "$_CHECKOUT_CWD" --arg head "$_CHECKOUT_HEAD" '{variant:$variant,cwd:$cwd,head:$head}') || exit 1
printf '%s\n' "$_RECEIPT" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_FDIR/metric-checkout.json" - || exit $?
jq -b -c . "$_FDIR/metric-checkout.json" >> "$_FDIR/checkouts.jsonl" || exit 1
IFS= read -r METRIC_CMD < "${TMPDIR:-/tmp}/fortify-metric-cmd-${CSID}" 2>/dev/null || METRIC_CMD=""  # reload (Check 41)
[ -z "$METRIC_CMD" ] && { echo "fortify: BLOCKED — metric_cmd not initialized in F1"; exit 1; }
IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/fortify-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
_STATE_BASE="${STATE_DIR_BASE:-.experiments/state}"; case "$_STATE_BASE" in /*) ;; *) _STATE_BASE="$ORIG_DIR/$_STATE_BASE";; esac
python -I "$PLUGIN_ROOT/bin/run_config_command.py" --state-json "$_STATE_BASE/$_RUN_ID/state.json" --kind metric --command-override "$METRIC_CMD"; METRIC_EXIT=$?  # timeout: 360000 — use the persisted metric timeout plus cleanup allowance as the actual tool timeout
[ . -ef "$_CHECKOUT_CWD" ] && [ "$(git rev-parse --verify HEAD)" = "$_CHECKOUT_HEAD" ] || { echo "! BLOCKED — metric changed variant checkout"; exit 1; }
_VERIFIED=$(jq -b --argjson exit "$METRIC_EXIT" '. + {exit:$exit,verified:true}' "$_FDIR/metric-checkout.json") || exit 1
printf '%s\n' "$_VERIFIED" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_FDIR/metric-checkout-verified.json" - || exit $?
echo "METRIC_EXIT=$METRIC_EXIT"
exit "$METRIC_EXIT"  # a trailing assignment would make the block exit 0 and hide the status
```

Parse stdout for the numeric metric value. A non-zero exit (the block's status, echoed as `METRIC_EXIT`) or no numeric output — even a printed number after a non-zero exit — is a failed run: record it with `"metric":null`. Helper exit 124 or a 4d call killed by its Bash timeout is a timeout and records no run: write `status: "timeout"` at 4g after 4f (the resume guard retries it). The helper enforces `config.metric_timeout_sec` from the source run (legacy default 120 local/Docker or 300 Colab), with `VERIFY_TIMEOUT_SEC` taking precedence; display that limit before measuring and leave cleanup time in the outer tool budget.

**4d-record. Stage the run and decide the next step** — each variant's metric runs `fortify-runs` times (`--runs`, default 3) in the same worktree, so one number never decides an ablation. After every 4d call, Write exactly one line to `$FORTIFY_DIR/metric-runs.jsonl.rec` with the Write tool, then run the fixed block below (`append_ledger.py` appends it, `fortify_metric_stats.py` counts this variant's runs on the ledger — the ledger, never memory, is the inner-loop cursor):

```json
{"variant":"<variant-name sentinel value>","metric":0.0,"exit":0}
```

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r ORIG_DIR < "${TMPDIR:-/tmp}/fortify-orig-dir-${CSID}" 2>/dev/null || ORIG_DIR=""  # reload (Check 41)
IFS= read -r _FDIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || _FDIR=""
IFS= read -r VARIANT_NAME < "${TMPDIR:-/tmp}/fortify-variant-name-${CSID}" 2>/dev/null || VARIANT_NAME=""
IFS= read -r FORTIFY_RUNS < "${TMPDIR:-/tmp}/fortify-runs-${CSID}" 2>/dev/null || FORTIFY_RUNS=3
IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/fortify-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
[ -n "$ORIG_DIR" ] && [ -n "$_FDIR" ] && [ -n "$VARIANT_NAME" ] || { echo "! fortify: BLOCKED — orig-dir/fortify-dir/variant-name sentinel missing; metric-runs.jsonl.rec left in place"; exit 1; }
# CWD is the variant worktree (4b); relative run-dir and state paths resolve from ORIG_DIR
case "$_FDIR" in /*) ;; *) _FDIR="$ORIG_DIR/$_FDIR";; esac
_STATE_BASE="${STATE_DIR_BASE:-.experiments/state}"; case "$_STATE_BASE" in /*) ;; *) _STATE_BASE="$ORIG_DIR/$_STATE_BASE";; esac
_CHECKOUT_CWD=$(python -c 'import sys; from pathlib import Path; sys.stdout.buffer.write(Path.cwd().resolve().as_posix().encode("utf-8"))') || exit $?
_BOUND=$(jq -b -e -s --arg variant "$VARIANT_NAME" --arg cwd "$_CHECKOUT_CWD" --arg head "$(git rev-parse --verify HEAD)" '
  if length==2 and .[0].variant==$variant and .[1].variant==$variant and .[1].cwd==$cwd and .[1].head==$head and .[1].verified==true and .[0].exit==.[1].exit
  then .[0] + {checkout:.[1]} else error("metric checkout evidence missing or mismatched") end
' "$_FDIR/metric-runs.jsonl.rec" "$_FDIR/metric-checkout-verified.json") || { echo "! BLOCKED — metric checkout evidence missing or mismatched"; exit 1; }
printf '%s\n' "$_BOUND" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_FDIR/metric-run-bound.json" - || exit $?
_BOUND_ROW=$(jq -b -c . "$_FDIR/metric-run-bound.json") || exit 1
printf '%s\n' "$_BOUND_ROW" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_FDIR/metric-runs.jsonl.rec" - || exit $?
python -I "$PLUGIN_ROOT/bin/append_ledger.py" "$_FDIR/metric-runs.jsonl" || exit 1  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_FDIR/metric-checkout-verified.json" || exit $?
python -I "$PLUGIN_ROOT/bin/fortify_metric_stats.py" status "$_FDIR" --variant "$VARIANT_NAME" --runs "$FORTIFY_RUNS" --state-json "$_STATE_BASE/$_RUN_ID/state.json" --divergence-pct "${SANITY_DIVERGENCE_PCT:-2.0}"  # timeout: 5000 — full variant: divergence gate vs best_metric
```

Branch on the printed marker:

| Marker | Next |
| -- | -- |
| `FORTIFY_METRIC_NEXT_RUN=<k>` | run 4d again (same worktree) |
| `FORTIFY_METRIC_DONE=1 … mean=… sigma=…` | 4e; carry `mean`/`sigma` into the 4g record |
| `FORTIFY_METRIC_FAILED=1` | `status: "metric-failed"`; 4f, 4g (appends and advances) |
| `FORTIFY_FULL_DIVERGED=1` + `! BLOCKED` | full only: `status: "diverged"`; skip 4e; 4f, 4g, then halt the loop → post-loop step |

**4e. Run guard_cmd in worktree:**

Use an actual Bash tool timeout of at least 366000 milliseconds: the helper keeps the guard's 360-second execution cap and needs up to five seconds for termination cleanup. The existing marker below describes the guard execution cap.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r GUARD_CMD < "${TMPDIR:-/tmp}/fortify-guard-cmd-${CSID}" 2>/dev/null || GUARD_CMD=""  # reload (Check 41)
[ -z "$GUARD_CMD" ] && { echo "fortify: BLOCKED — guard_cmd not initialized in F1"; exit 1; }
IFS= read -r ORIG_DIR < "${TMPDIR:-/tmp}/fortify-orig-dir-${CSID}" 2>/dev/null || ORIG_DIR=""
IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/fortify-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
[ -n "$ORIG_DIR" ] && [ -n "$_RUN_ID" ] || { echo "! BLOCKED — guard state sentinels missing"; exit 1; }
_STATE_BASE="${STATE_DIR_BASE:-.experiments/state}"; case "$_STATE_BASE" in /*) ;; *) _STATE_BASE="$ORIG_DIR/$_STATE_BASE";; esac
python -I "$PLUGIN_ROOT/bin/run_config_command.py" --state-json "$_STATE_BASE/$_RUN_ID/state.json" --kind guard --command-override "$GUARD_CMD"; GUARD_EXIT=$?  # timeout: 360000 (state.json .config.guard_cmd)
echo "GUARD_EXIT=$GUARD_EXIT"
exit "$GUARD_EXIT"
```

> **Configured command execution** — `run_config_command.py` owns the execution boundary: it reads state commands itself, accepts the explicitly resolved variant override as data, and runs Bash in a child inheriting the worktree cwd. Command text never becomes the host shell's command word, and a command containing `cd` cannot relocate the parent. Bash must be available. POSIX timeout cleanup kills the command process group; native Windows cleanup kills only the direct child.

Record guard result: `"pass"` (exit 0) or `"fail"` (non-zero).

**4f. Cleanup worktree (INVARIANT — must execute even if 4c/4d/4e fail):**

```bash
# inline: `cd` stays first token; CSID inlined, same reason (Check 41)
# grep -m1 . fails on empty/missing sentinel → bogus path → cd errors; bare `cd ""` succeeds and stays inside the worktree 4f removes
cd "$(grep -m1 . "${TMPDIR:-/tmp}/fortify-orig-dir-${CLAUDE_CODE_SESSION_ID:-$PPID}" 2>/dev/null || echo /fortify-orig-dir-missing)"  # timeout: 3000
```

`cd` errors → do NOT run the remove call below (CWD still the variant worktree): print `! BLOCKED — fortify-orig-dir sentinel missing or empty; worktree left in place for manual cleanup`, halt the loop and report. 4g and the post-loop sweep need the same sentinel and refuse to run without it.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _FDIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" || exit 1
IFS= read -r _VNAME < "${TMPDIR:-/tmp}/fortify-variant-name-${CSID}" || exit 1
case "$_VNAME" in */*|*'\'*|*[[:cntrl:]]*|variant-) exit 1 ;; variant-*) ;; *) exit 1 ;; esac
[ -n "$_FDIR" ] || exit 1
_WT="$_FDIR/worktrees/$_VNAME"
_ROOT=$(git -C "$_WT" rev-parse --show-toplevel 2>/dev/null) || _ROOT=""
_ADMIN=$(git -C "$_WT" rev-parse --absolute-git-dir 2>/dev/null) || _ADMIN=""
if [ -L "$_WT" ] || [ ! "$_WT" -ef "$_ROOT" ] || [ -z "$_ADMIN" ] ||
    ! IFS= read -r _EXPECTED < "$_ADMIN/fortify-owned-head" ||
    ! _HEAD=$(git -C "$_WT" rev-parse --verify HEAD 2>/dev/null) || [ "$_HEAD" != "$_EXPECTED" ]; then
    echo "⚠ $_WT: kept — ownership or expected HEAD could not be verified"
    exit 0
fi
if _BRANCH=$(git -C "$_WT" symbolic-ref --quiet HEAD 2>&1) || [ "$?" -ne 1 ] || [ -n "$_BRANCH" ] ||
    ! _STATUS=$(git -C "$_WT" status --porcelain --ignored --untracked-files=normal --ignore-submodules=none 2>&1) ||
    ! _INDEX=$(git -C "$_WT" ls-files -v 2>&1); then
    echo "⚠ $_WT: kept — branch, changes, or unreadable Git state"
    exit 0
fi
# Metric and guard runs leave rebuildable caches; every other row is work. Same names as the cleanup helper.
if printf '%s\n' "$_STATUS" |
    grep -Evq '^$|^!! "?([^"]*/)?((__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.hypothesis|\.ipynb_checkpoints|\.cache|\.tox|\.nox|\.venv|venv|node_modules)/|\.DS_Store)"?$' ||
    [ "$?" -ne 1 ]; then
    echo "⚠ $_WT: kept — uncommitted, untracked or non-cache ignored files"
    exit 0
fi
if [ -n "$_INDEX" ]; then
    if printf '%s\n' "$_INDEX" | grep -qv '^H ' || [ "$?" -ne 1 ]; then
        echo "⚠ $_WT: kept — hidden index entries or unreadable index"
        exit 0
    fi
fi
# Protect commits that exist only in this checkout's private refs or reflog.
if ! _LOCAL_REFS=$(git -C "$_WT" for-each-ref --count=1 refs/bisect/ refs/worktree/ refs/rewritten/ 2>&1) ||
    [ -n "$_LOCAL_REFS" ] || ! _REFLOG=$(git -C "$_WT" reflog show --format=%H HEAD 2>&1) ||
    ! _HELD=$(printf '%s\n' "$_REFLOG" | git -C "$_WT" rev-list --max-count=1 --stdin --not HEAD 2>&1) || [ -n "$_HELD" ]; then
    echo "⚠ $_WT: kept — private or unreadable checkout history"
    exit 0
fi
# A checkout nested in an ignored cache folder reads as one ignored row; removal would delete its files.
if ! _NESTED=$(find "$_WT" -mindepth 2 -name .git -print -quit 2>/dev/null) || [ -n "$_NESTED" ]; then
    echo "⚠ $_WT: kept — nested checkout or unreadable tree"
    exit 0
fi
git worktree remove -- "$_WT" || echo "⚠ $_WT: kept — Git refused worktree removal"  # timeout: 15000
```

> Keep `cd` in its own call so its allow rule covers only navigation. Advance the cursor only after 4g writes the result. A kept checkout stays at its original path and the loop can advance to a different variant.

**4g. Record result** — stage one JSON line for `$FORTIFY_DIR/results.jsonl`: Write it alone to `$FORTIFY_DIR/results.jsonl.rec` with the Write tool, then run the fixed append block below. The line carries model-decided values (metric, guard, status), so an `echo`/`printf` with those values inline would differ every variant and never match a blueprint digest; staging the values in `.rec` keeps the bash text fixed, and `append_ledger.py` (allowed via `python`) appends it without rewriting earlier lines:

```json
{"variant":"<name>","component_removed":"<name or null>","metric":0.0,"sigma":0.0,"runs":3,"guard":"pass|fail","status":"completed|revert-conflict|metric-failed|diverged|timeout","timestamp":"<ISO>"}
```

`metric`/`sigma` = the `mean`/`sigma` printed by 4d-record's `FORTIFY_METRIC_DONE` line (`null` when not done; `sigma` `null` for one run). The per-run values stay in `metric-runs.jsonl`, which the post-loop `rank` step reads.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _FDIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || _FDIR=""
IFS= read -r ORIG_DIR < "${TMPDIR:-/tmp}/fortify-orig-dir-${CSID}" 2>/dev/null || ORIG_DIR=""
IFS= read -r _VNAME < "${TMPDIR:-/tmp}/fortify-variant-name-${CSID}" 2>/dev/null || _VNAME=""
[ -n "$_FDIR" ] && [ -n "$ORIG_DIR" ] && [ -n "$_VNAME" ] || { echo "! fortify: BLOCKED — orig-dir/fortify-dir/variant-name sentinel missing; results.jsonl.rec left in place"; exit 1; }
case "$_FDIR" in /*) ;; *) _FDIR="$ORIG_DIR/$_FDIR";; esac
# cursor and record agree: the cursor must still point at the variant this record names
_IDX_FILE="${TMPDIR:-/tmp}/fortify-variant-idx-${CSID}"
_IDX=1
if [ -e "$_IDX_FILE" ]; then IFS= read -r _IDX < "$_IDX_FILE" || exit 1; fi
case "$_IDX" in ''|0*|*[!0-9]*) echo "! BLOCKED — invalid variant cursor"; exit 1;; esac
python -I "$PLUGIN_ROOT/bin/fortify_next_variant.py" --cursor check -- "$_FDIR" || exit 1  # timeout: 5000
_REC="$_FDIR/results.jsonl.rec"; _LEDGER="$_FDIR/results.jsonl"
# append_ledger.py exits 0 with nothing staged and appends every staged line: one staged record, or a variant the ledger already finished
# a last ledger line without its newline would swallow the record into one malformed line
[ ! -s "$_LEDGER" ] || [ "$(tail -c 1 "$_LEDGER" | wc -l)" -eq 1 ] || { echo "! fortify: BLOCKED — results.jsonl does not end with a newline; repair its last line, then re-run this block; cursor not advanced"; exit 1; }
_EXPECTED=$(python -I -c '
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[4])
from append_ledger import MAX_INPUT_BYTES, _read_source, _validate_paths, terminated
ledger, record = map(Path, sys.argv[1:3])
try:
    _validate_paths(ledger, [], None, [], [])
except OSError as error:
    print(error, file=sys.stderr)
    sys.exit(2)
variant = sys.argv[3].removeprefix("variant-")
if any(ledger.parent.glob(ledger.name + ".*.rec")) or record.is_symlink() or ledger.is_symlink():
    sys.exit("unexpected result writer")
digest = hashlib.sha256()
result = {}
if ledger.exists():
    with ledger.open("rb") as history:
        for line in history:
            digest.update(line)
            row = json.loads(line.decode("utf-8"))
            if row.get("variant", "").removeprefix("variant-") == variant:
                result = row
allowed = {"completed", "revert-conflict", "metric-failed", "diverged"}
staged = record.is_file()
if staged:
    if result.get("status") == "revert-missing":
        sys.exit("staged result conflicts with recorded skip")
    data = _read_source(record, MAX_INPUT_BYTES)
    rows = data.splitlines()
    result = json.loads(rows[0].decode("utf-8")) if len(rows) == 1 else {}
    allowed.add("timeout")
    digest.update(terminated(data))
elif record.exists():
    sys.exit("invalid result file")
else:
    allowed.add("revert-missing")
if result.get("variant", "").removeprefix("variant-") != variant or result.get("status") not in allowed:
    sys.exit("mismatched result")
sys.stdout.write(("append:" if staged else "logged:") + digest.hexdigest())
' "$_LEDGER" "$_REC" "$_VNAME" "$PLUGIN_ROOT/bin") || {  # timeout: 5000
    [ "$?" -ne 2 ] || { echo "! fortify: BLOCKED — unauthorized result ledger; cursor not advanced"; exit 1; }
    echo "! fortify: BLOCKED — no one-line result with a valid status for $_VNAME in results.jsonl.rec; cursor not advanced"
    exit 1
}
case "$_EXPECTED" in
    append:*) python -I "$PLUGIN_ROOT/bin/append_ledger.py" "$_FDIR/results.jsonl" || exit 1 ;;  # timeout: 5000
    logged:*) ;;
    *) exit 1 ;;
esac
# Only advance the index validated before append, even if a resume selected another variant meanwhile.
python -I -c '
import hashlib, sys
from pathlib import Path
sys.stderr.reconfigure(encoding="utf-8", newline="\n")
sys.path.insert(0, sys.argv[1])
from append_ledger import _validate_paths
from fortify_next_variant import bind_cursor, normalise_variant_name, read_variant_name
ledger = Path(sys.argv[2]) / "results.jsonl"
digest = hashlib.sha256()
_validate_paths(ledger, [], None, [], [])
if not ledger.is_file():
    sys.exit("! BLOCKED — missing result ledger")
with ledger.open("rb") as stream:
    for chunk in iter(lambda: stream.read(65536), b""):
        digest.update(chunk)
if digest.hexdigest() != sys.argv[7]:
    sys.exit("! BLOCKED — result ledger differs from validated append")
directory, expected, index_file, name_file = sys.argv[2:6]
index = int(sys.argv[6])
cursor = Path(index_file)
current = int(cursor.read_text(encoding="utf-8")) if cursor.exists() else 1
selected = read_variant_name(Path(directory) / "variants.jsonl", index)
if current != index or not selected or normalise_variant_name(selected) != expected:
    sys.exit("! BLOCKED — variant selection changed after append")
sys.exit(bind_cursor(directory, index, Path(name_file), cursor, advance=True))
' "$PLUGIN_ROOT/bin" "$_FDIR" "$_VNAME" "$_IDX_FILE" "${TMPDIR:-/tmp}/fortify-variant-name-${CSID}" "$_IDX" "${_EXPECTED#*:}" || exit 1  # timeout: 5000
```

Deltas are not part of this record — the post-loop step writes them to the `results-deltas.jsonl` sidecar once the `full` baseline is known.

**4g-advance** — the last line of 4g's block moves the cursor to the next variant only after the append succeeded (`|| exit 1`), so cursor and record advance together. `fortify_next_variant.py --cursor check` first requires the cursor to still point at the variant the record names, and `bind_cursor` advances only the captured index after rechecking the original variant and cursor, so a cursor that moved while the variant ran never skips the variant it points at. `append_ledger.py` exits 0 when nothing is staged and appends every staged line, so the block first requires exactly one staged line, valid JSON naming this variant, after a `results.jsonl` line that ends in a newline; with nothing staged, a finished record for this variant already in the ledger (4c call 1 writes `revert-missing` there itself). The resulting ledger must match the validated history plus the staged row byte for byte. Conflicting staging after a recorded skip blocks advancement. A lost, empty, linked, foreign or multi-line record never advances. `no one-line result` printed → Write the record again and re-run this block once. Any other non-zero exit or `! BLOCKED`, or that one twice, leaves the cursor in place: halt the loop, report it and continue at the post-loop sweep, never re-run the variant. 4f ran before 4g on every path, so that sweep starts from the original directory. Only a clean exit returns to 4a-init.

**Full-first gate** — `full` is `variants.jsonl` line 1, so its 4g record exists before any ablation ran. A worktree holds tracked files only: gitignored inputs (data, venv, `.env`) are absent. Absolute paths in `metric_cmd` can still measure the main tree even when the baseline matches; 4d's source inspection and per-run checkout evidence are separate requirements. The `full` mean over its N runs must reproduce `best_metric` within `max(SANITY_DIVERGENCE_PCT, 2σ_full)` — the 2σ term (not σ/√N: `best_metric` is one draw) keeps a legitimately noisy metric from aborting. 4d-record decides it in code: `FORTIFY_FULL_DIVERGED=1` → record `diverged`. Any full status but `completed` → print `⚠ fortify: full variant <status> — worktree does not reproduce the source run`, halt the loop at once and continue at the post-loop step (its guard reports `full-variant-failed`); no ablation compute is spent on an unreproduced baseline. 4a-init enforces the same gate if the loop is resumed past line 1.

After all variants are processed (4a-init printed `FORTIFY_LOOP_DONE=1`) or the loop stops early, sweep only the run's variant root:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
rm -f "${TMPDIR:-/tmp}/fortify-variant-idx-${CSID}"
```

Sweep the variant root, then write the boundary-2 compaction contract in the same call.

> `--managed-prefix 'variant-'` matches every fortify variant dir (all named `variant-<slug>`) under `--root`, fortify's own variant directory. Never widen it to a shared root; `'*'` is rejected. `--include-orphans` keeps the unregistered-dir sweep this step exists for — without it those dirs are only reported. Variants holding uncommitted work are reported and kept; symlinks are never followed. The unattended sweep previews its own variants and applies only those candidate IDs. Eligible registered variants are locked and detached in place, and eligible empty orphans are removed. A retired checkout still occupies its path. To reclaim disk, review the files, run `git worktree unlock <path>`, then `git worktree remove <path>`. Legacy `retired-*` folders remain recognized. Print the sweep output verbatim whenever it retires or removes anything.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _FDIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || _FDIR=""
IFS= read -r ORIG_DIR < "${TMPDIR:-/tmp}/fortify-orig-dir-${CSID}" 2>/dev/null || ORIG_DIR=""
# run-dir and contract paths are relative: from inside a variant the sweep would miss every tree
[ -n "$ORIG_DIR" ] && [ . -ef "$ORIG_DIR" ] || { echo "! BLOCKED — not in the original project directory; run 4f's cd call, then this block again"; exit 1; }
if [ -n "$_FDIR" ]; then
    _SWEEP=(); _SWEEP[1]=worktrees; _SWEEP[2]=--root; _SWEEP[3]="$_FDIR/worktrees"; _SWEEP[4]=--managed-prefix; _SWEEP[5]='variant-'; _SWEEP[6]=--include-orphans; _SWEEP[7]=--min-age-days; _SWEEP[8]=1
    _STATUS=0
    _IDS=$(python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" "${_SWEEP[@]}" --fortify-identities) || _STATUS=$?
    if [ "$_STATUS" -eq 1 ] && [ -n "$_IDS" ]; then
        _ONLY=(); _N=1
        while IFS= read -r _ID; do
            _ONLY[_N]="--only=$_ID"; _N=$((_N+1))
        done <<< "$_IDS"
        python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" "${_SWEEP[@]}" --apply "${_ONLY[@]}"  # timeout: 30000
    fi
fi
# boundary 2: F4 all variants complete (compaction-contract.md §Lifecycle)
IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/fortify-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
IFS= read -r _FORTIFY_DIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || _FORTIFY_DIR=""
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel fortify-keep-items "research:fortify" "post-ablation (after F4 worktrees complete)" "${_FORTIFY_DIR}" "run-id=${_RUN_ID}, fortify-dir=${_FORTIFY_DIR}, results=${_FORTIFY_DIR}/results.jsonl, metric-runs=${_FORTIFY_DIR}/metric-runs.jsonl, deltas=${_FORTIFY_DIR}/results-deltas.jsonl (post-loop)" "F5 rank importance → F6 reviewer Q&A → F7 report" -- calls_ahead=12 "drop=per-variant worktree, metric and guard output" || exit $?  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/compaction_boundary.py"  # timeout: 60000 — prints the Boundary step, then the foundry gate decision; follow it
```

**Post-loop delta computation**:

**Guard — full variant must exist and be completed** (run FIRST, before the `results.jsonl` read below — a guard at F5 fires too late, values are already persisted by then). Check `results.jsonl` for a row with `variant == "full"`. If that row is absent (jq returns empty) OR present with `status != "completed"` (e.g. `metric-failed`, or `diverged` — the full mean did not reproduce `best_metric`; 4c never runs a revert for `full`, so `revert-missing` cannot occur):

```text
! fortify: full variant ended '<status>' (or: full variant row missing) — cannot compute ablation deltas without a baseline metric. Re-run the source campaign or investigate the full-variant failure before fortifying. For 'diverged': the worktree lacks gitignored inputs (data, venv, .env) or metric_cmd uses absolute paths into the main tree.
```

Mark F5, F6, F7 `deleted` via TaskUpdate (mirrors the `--skip-run` precedent at F2/F8); jump directly to the `full-variant-failed` terminal block in F8, carrying the error text and `$FORTIFY_DIR` path. Do NOT write an F7 report in this case — mirrors `--skip-run`'s behavior exactly, the per-variant record still lives in `$FORTIFY_DIR`.

If the guard passes, compute every delta in code — never by hand. The block reads the per-run values from `metric-runs.jsonl` (first N per variant), the statuses from `results.jsonl` and `direction` from the program file's `## Metric` block (default `higher`), and writes the one-shot sidecar `$FORTIFY_DIR/results-deltas.jsonl`, one line per completed `no-<component>` variant: `variant`, `runs`, `metric` (mean), `sigma`, `full_metric`, `full_sigma`, `delta_from_full`, `delta_pct` (signed, `ablated − full`; 0 when `full_metric == 0`), `importance_pct`, `sigma_delta_pct`, `threshold_pct`, `class`. `results.jsonl` is never rewritten, so every per-variant record stays exactly as 4g appended it. A `! BLOCKED` from `rank` means the same as the guard above.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _FDIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || _FDIR=""
IFS= read -r FORTIFY_RUNS < "${TMPDIR:-/tmp}/fortify-runs-${CSID}" 2>/dev/null || FORTIFY_RUNS=3
IFS= read -r PROGRAM_FILE < "${TMPDIR:-/tmp}/fortify-program-file-${CSID}" 2>/dev/null || PROGRAM_FILE=""
[ -n "$_FDIR" ] || { echo "! fortify: BLOCKED — FORTIFY_DIR sentinel missing; cannot rank ablations"; exit 1; }
_WORKTREE_ROOT=$(python -c 'import sys; from pathlib import Path; sys.stdout.buffer.write((Path(sys.argv[1]).resolve().as_posix()+"/worktrees/").encode("utf-8"))' "$_FDIR") || exit $?
jq -b -e -s --arg root "$_WORKTREE_ROOT" --slurpfile checkouts "$_FDIR/checkouts.jsonl" '
  length>0 and all(.[]; (.) as $run | .checkout.verified==true and .checkout.variant==.variant and .checkout.cwd==($root+.variant) and .checkout.exit==.exit and any($checkouts[]; .==($run.checkout|del(.exit,.verified))))
' "$_FDIR/metric-runs.jsonl" >/dev/null || { echo "! BLOCKED — metric checkout evidence missing or mismatched; cannot rank ablations"; exit 1; }
python -I "$PLUGIN_ROOT/bin/fortify_metric_stats.py" rank "$_FDIR" --runs "$FORTIFY_RUNS" --program-file "$PROGRAM_FILE" --noise-floor-pct "${NOISE_FLOOR_PCT:-2.0}"  # timeout: 5000
```

## Step F5: Rank component importance

For each `no-<component>` variant with `status: "completed"`, take `importance_pct`, `threshold_pct` and `class` from `results-deltas.jsonl` — `fortify_metric_stats.py rank` applied these rules over the means of N runs:

- `direction` from the `## Metric` block in `program_file` (`higher` or `lower`); absent → `higher`.

- **Sidecar fields**, never recomputed by hand: `importance_pct` is the direction-normalized signed delta of the run means in percent of `|full mean|` (positive = removal hurt the metric → component helpful), and `signed_delta_pct` in `importance-ranking.json` equals it; `sigma_delta_pct` is the standard error of the difference (sample σ, 0 for one run); `threshold_pct` is `max(NOISE_FLOOR_PCT, 2 * sigma_delta_pct)`; `class` is assigned from `importance_pct` against `threshold_pct`; `delta_pct` is the raw `ablated − full` change in percent.

- **BORDERLINE**: `|importance_pct| <= threshold_pct` — the effect is within run-to-run noise (its ±2σΔ interval spans zero). Never ranked as an effect; see Borderline below.

- Importance class (helpful components — `importance_pct > threshold_pct`):

  - **CRITICAL**: `importance_pct` > 50%
  - **SIGNIFICANT**: `importance_pct` 10–50%
  - **MARGINAL**: `importance_pct` < 10%

- **NEUTRAL**: `-5% <= importance_pct < -threshold_pct` — removal moved the metric beyond noise but within tolerance in the improving direction. Ranked after the helpful components, marked as such (empty when the threshold reaches 5%).

**Sign convention check** — after reading `importance_pct` for all variants, verify:

- For `direction == 'higher'`: all helpful components should have `importance_pct >= 0` (ablated metric < full)

- For `direction == 'lower'`: all helpful components should have `importance_pct >= 0` (ablated metric > full; removing component worsened metric)

- Any component where `importance_pct` has unexpected sign: flag explicitly in report as "sign anomaly — verify ablation ran correctly"

- **Potentially Harmful** (sidecar `class` `HARMFUL`): `importance_pct < -5%` and `|importance_pct| > threshold_pct` (percents, never a raw metric-unit delta) — removing component IMPROVED metric beyond noise. Within `threshold_pct` the class is BORDERLINE, whatever the size. Surface in dedicated `Potentially Harmful Components` report section; not ranked in main table.

**Borderline components** (class `BORDERLINE` — `importance_pct ± 2σΔ` spans zero, or the effect sits under the noise floor). Do NOT classify as MARGINAL. Instead:

- Add to a "Borderline Components" subsection in the F7 report, with `importance_pct` and `threshold_pct`
- Note: "within noise (|importance_pct| ≤ threshold_pct) — component may be neutral or harmful; more runs (`--runs`) required before including in model"
- Do not rank these in the main importance table; surface separately

**Coupling check** — before sorting, scan the ablation candidates (from `ablation-candidates.jsonl`) for notes on architectural dependencies. For any pair where one component explicitly requires the other (noted in `description` field or `candidates-analysis.md`):

- Mark both components in the ranking with `[COUPLED]` suffix
- Add a note: "Independent ablation unreliable — recommend joint ablation of [A + B]"
- Add to the "Skipped Variants" section: `joint-[A]-[B] — not run (joint ablation recommended)`
- Surface as a `! WARNING` in the F7 report before the ranking table

Sort by importance descending (helpful and NEUTRAL components; Potentially Harmful ones stay in their own section). Write to `$FORTIFY_DIR/importance-ranking.json` via Write tool — JSON array with fields: `rank`, `component`, `full_metric`, `ablated_metric`, `signed_delta_pct`, `importance_pct`, `threshold_pct`, `class` (`CRITICAL`/`SIGNIFICANT`/`MARGINAL`/`NEUTRAL`/`HARMFUL`).

**Sanity check**: the full-first gate already aborted on divergence, so reaching F5 means the `full` mean reproduced `best_metric`. Report 4d-record's `full-first gate: PASS — full mean X vs best_metric Y (gap ≤ tolerance)` line in the F7 Sanity Check section.

## Step F6: Reviewer Q&A (optional — `--venue` only)

Skip entirely if no `--venue` flag. Supported venues: `CVPR`, `NeurIPS`, `ICML`, `workshop`.

Spawn `research:scientist` via `Agent(subagent_type="research:scientist", name="analyze-ablation", description="Analyze the ablation evidence", prompt="...")`. **Spawn note**: runs in the background — spawn, then end the turn; no filler call, no "waiting" line, no sleep (CLAUDE.md §6). On the completion notification, check `$FORTIFY_DIR/reviewer-qa.md`; if missing or empty, treat as timed out and surface with ⏱.

Before building the prompt, substitute all bash variables into a single concrete string — never pass literal `<FORTIFY_DIR>`, `<path>`, or `<venue>` placeholders to the agent:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r VENUE < "${TMPDIR:-/tmp}/fortify-venue-${CSID}" 2>/dev/null || VENUE=""  # reload F1 --venue parse (Check 41)
[ -z "$VENUE" ] && { echo "fortify: F6 skipped — no --venue flag"; exit 0; }  # no default venue: an unset flag must skip, not silently review at workshop bar
IFS= read -r PROGRAM_FILE < "${TMPDIR:-/tmp}/fortify-program-file-${CSID}" 2>/dev/null || PROGRAM_FILE=""  # reload (Check 41)
IFS= read -r FORTIFY_DIR < "${TMPDIR:-/tmp}/fortify-dir-${CSID}" 2>/dev/null || FORTIFY_DIR=""  # reload (Check 41)
[ -z "$PROGRAM_FILE" ] && { echo "! fortify: BLOCKED — PROGRAM_FILE not set; re-invoke from F1"; exit 1; }  # absolute path resolved in F1
F6_PROMPT="Act as a peer reviewer for ${VENUE}.

Read:
- ablation results at ${FORTIFY_DIR}/results.jsonl
- per-variant deltas from the full baseline at ${FORTIFY_DIR}/results-deltas.jsonl
- importance ranking at ${FORTIFY_DIR}/importance-ranking.json
- original program.md at ${PROGRAM_FILE}

Generate:
1. 5-7 likely reviewer questions calibrated to ${VENUE} standards
   (CVPR/NeurIPS/ICML: expect thorough ablations, statistical significance, compute budget justification; workshop: lighter bar)
2. For each question: a data-backed answer referencing specific ablation results
3. A supplementary material draft section with the ablation table (LaTeX-ready)

Write to ${FORTIFY_DIR}/reviewer-qa.md.
Include ## Confidence block.
Return ONLY: {\"status\":\"done\",\"questions\":N,\"file\":\"${FORTIFY_DIR}/reviewer-qa.md\",\"confidence\":0.N}"
[ -n "$FORTIFY_DIR" ] || { echo "! BLOCKED — fortify-dir sentinel missing; run the F1 run-dir block first"; exit 1; }
echo "$F6_PROMPT"  # shell variables die with this call — the printed text is what Agent() receives
```

Pass the printed `$F6_PROMPT` text (fully expanded) as the `prompt=` argument to `Agent(...)`.

**Health monitoring**: same as F2 (15-min deadline, checked on the completion notification — no polling). On timeout: note `"Reviewer Q&A: timed out"` in report, continue to F7.

## Step F7: Write fortify report

Pre-compute the report path (anti-overwrite appends a counter suffix — `-2.md`, `-3.md`, … — when the file exists):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
printf 'OUT='; python -I "$PLUGIN_ROOT/bin/resolve-anti-overwrite-path.py" .reports/research fortify --branch-date --mkdir  # timeout: 5000
```

Write full report to the printed `OUT` via Write tool.

```markdown
---
Title:       Fortify — [goal]
Date:        [YYYY-MM-DD]
Scope:       [run-id] / [N] components identified / [N] runs per variant
Focus:       ablation study / component importance ranking
Agents:      research:scientist (F2, F6)
Outcome:     [N] critical · [N] significant · [N] marginal · [N] borderline components
Top:         [component-name] (importance: X.X% · CRITICAL|SIGNIFICANT|MARGINAL)
Confidence:  [score] — [key gaps]
Next steps:  simplify by removing marginal components, re-run /research:run
Path:        → .reports/research/fortify-<branch>-<date>.md
---

## Fortify Report: <goal>

**Source run**: <run-id>
**Date**: <date>
**Baseline commit**: <best_commit>
**Components identified**: <N>
**Ablations run**: <N completed> of <N+1 planned>

### Sanity Check (full variant)
Full metric: <mean> ± <σ> over <N> runs (expected from run: <best_metric>) — PASS (gap <g>% ≤ tolerance <t>%)

### Component Importance Ranking

| Rank | Component | Full Metric | Ablated Metric | Signed Δ | Importance | Class |
|------|-----------|-------------|----------------|----------|------------|-------|
| 1    | ...       | ...         | ...            | +X.X%    | X.X%       | CRITICAL |

### Potentially Harmful or Borderline Components

Components that either:
- Improved the metric beyond noise when removed (class `HARMFUL`: `importance_pct < -5%` and `|importance_pct| > threshold_pct`) — **Potentially Harmful**
- Sit within noise (`|importance_pct| ≤ threshold_pct`, the larger of the noise floor and 2σΔ) — **Borderline** (insufficient evidence of contribution)

| Component | Full Metric | Ablated Metric | Signed Δ | Status |
|-----------|-------------|----------------|----------|--------|
| ...       | ...         | ...            | -X.X%    | Potentially Harmful |
| ...       | ...         | mean ± σ       | ±X.X% ≤ thr | Borderline |

(Omit section entirely if no harmful or borderline components found.)

### Ablation Matrix

Metric (mean ± σ over N runs), Guard, Status from `results.jsonl`; Delta from Full = `delta_pct` from `results-deltas.jsonl` (`n/a` for variants absent there).

| Variant       | Metric | Guard | Status           | Delta from Full |
|---------------|--------|-------|------------------|-----------------|
| full          | ...    | pass  | completed        | baseline        |
| no-component1 | ...    | pass  | completed        | -X.X%           |
| no-component2 | ...    | n/a   | revert-conflict  | n/a             |

### Skipped Variants
<list any revert-conflict, metric-failed, or timeout variants with reason; include dropped components with component_id and expected_importance>

### Reviewer Q&A
<section from F6 if --venue was specified; otherwise omit this section entirely>

Full artifacts: <FORTIFY_DIR>/

## Confidence
**Score**: 0.NN — [high|moderate|low]
**Gaps**:
- (-0.NN) [specific limitation]
```

## Step F8: Terminal summary

```bash
rm -f .temp/state/skill-contract.md  # contract done (compaction-contract.md §Lifecycle)  # timeout: 5000
```

Print compact terminal summary:

```text
---
Fortify — <goal>
Source run:   <run-id>
Sanity:       full=<mean> ± <σ> (expected <best_metric>) — PASS
Components:   <N> identified · <N> ablations completed · <N> runs each
Top:          <component-name> (importance: X.X% · CRITICAL|SIGNIFICANT|MARGINAL)
Marginal:     <N> components < 10% each
Borderline:   <N> components within noise (more --runs needed)
Venue Q&A:    generated for <venue> | n/a
-> saved to .reports/research/fortify-<branch>-<date>.md
-> ablation artifacts: <FORTIFY_DIR>/
---
Next: simplify model by removing marginal components, re-run /research:run
```

If `--skip-run` used (early exit at F2): replace ablation lines with:

```text
---
Fortify — <goal> (--skip-run)
Source run:   <run-id>
Components:   <N> candidates identified — ablations not executed
-> candidates: <FORTIFY_DIR>/ablation-candidates.jsonl
-> analysis:   <FORTIFY_DIR>/candidates-analysis.md
---
Next: run /research:fortify without --skip-run to execute ablations
```

If `full` variant failed post-loop (outcome `full-variant-failed`, F5/F6/F7 skipped): replace ablation lines with:

```text
---
Fortify — <goal> (full-variant-failed)
Source run:   <run-id>
Error:        <full-variant error text — missing row or non-completed status>
-> ablation artifacts: <FORTIFY_DIR>/
---
Next: investigate the full-variant failure (check <FORTIFY_DIR>/results.jsonl), then re-run /research:fortify
```

</workflow>

<calibration>

Calibratable: F1–F3 sub-steps only — synthetic ablation plan with known component importance order; score whether fortify correctly ranks components and identifies reviewer questions. Full F4–F6 execution loop (worktree creation, metric runs, real guard scripts) excluded — requires live git state and metric commands.

See the domain table entry for `/research:fortify` for the full ground-truth checklist: `/foundry:calibrate` (requires `foundry` plugin), `modes/skills.md`.

</calibration>

<notes>

- **Worktree invariant** — run guarded cleanup even if a metric or guard fails. Report worktrees kept by the guard and scope the final sweep to this run.
- **Main repo never modified** — all ablation work in worktrees. Main working tree stays clean.
- **Sequential execution** — variants run one at a time. Parallel worktrees would require separate detached HEADs and complicate cleanup.
- **Repeated runs cost compute** — each variant's metric runs N times (`--runs`, default 3, 1–10), so a study costs about `(components + 1) × N` metric runs plus one guard run per variant. `--runs 1` restores single-run cost, but σ is unavailable and every classification rests on the noise floor alone.
- **Worktrees hold tracked files only** — gitignored inputs (data, venv, `.env`) are absent. The full-first gate aborts when `full` misses `best_metric`; it cannot detect a command measuring the main tree when the baseline matches. 4d requires source inspection and records each run's cwd/HEAD, and the post-loop checkout gate rejects missing or mismatched evidence before ranking.
- **Bash tool `timeout` parameter** — never shell `timeout` wrapper. Pass `timeout: <ms>` on Bash tool call.
- **Judge prerequisite** — fortify refuses without APPROVED judge verdict. Prevents ablation on unapproved methodologies.
- **`--skip-run` for planning** — generates candidate list without running ablations. Useful for reviewing what would be ablated before committing compute.
- **`--skip-run` scope**: flag skips ablation *execution* only — source run (`research:run`) must already be complete. Does not affect source run.
- **Fortify run directories** don't write `result.jsonl` — exempt from 30-day TTL cleanup (per `.claude/rules/foundry-artifact-lifecycle.md`, installed via `/foundry:setup` — requires `foundry` plugin: no `result.jsonl` = cleanup skipped); remove manually when done (`rm -rf .experiments/fortify-*/`) <!-- policy-sibling: plugins/cc_research/skills/judge/SKILL.md, plugins/cc_research/skills/plan/SKILL.md, plugins/cc_research/skills/retro/SKILL.md, plugins/cc_research/skills/verify/SKILL.md — TTL-exemption note (no result.jsonl → skip 30-day cleanup) restated in each; keep in sync (plugins/CLAUDE.md §Policy Duplication Marker). -->
- **Compute mode**: local execution only. F1 stops with `! UNSUPPORTED` when the source campaign's `config.compute` is not `local` (absent → `local`, matching run's default), except for `--skip-run` candidate listing, which also accepts docker/colab campaigns. `--compute` and `--colab` passthrough not implemented — contributions welcome. Until then, fortify runs `metric_cmd`/`guard_cmd` directly in each worktree on local machine.
- **Revert conflicts expected** — when commits interleave (component A's commit touches same lines as B's), revert may conflict. Recorded as `revert-conflict`, not treated as error.
- **One finding per root defect** — applies to every finding list fortify emits: F5 sign anomalies and coupling warnings, F7 Skipped Variants, dry-run reviews of an ablation plan or ranking. A consequence of a defect already reported (an affected report field or header, a downstream ranking or class shift, a variant made unreliable by it) is still recorded, inside the root finding's entry, never as its own row. A variant already marked `[COUPLED]` gets no further separate "not a clean ablation" finding — the coupling warning covers it. A limit on what could be checked ("unable to verify X") goes in Confidence **Gaps**, not the findings list.

</notes>
