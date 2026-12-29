---
name: run
description: Sustained metric-improvement loop with atomic commits, auto-rollback, and experiment logging. Iterates with specialist agents, commits atomically, auto-rolls back on regression. Accepts a program.md file path. Supports --resume, --team, --colab, --codex, --researcher, --architect, --journal, --hypothesis.
argument-hint: <program.md> [clarification] [--resume <program.md>] [--team] [--compute=local|colab|docker|jobs] [--colab[=<hardware>]] [--codex] [--researcher] [--architect] [--journal] [--hypothesis <path>] [--scientist] [--codemap] [--no-codemap] [--keep "<items>"]
effort: xhigh
allowed-tools: Read, Write, Edit, Bash, Grep, Glob, Agent, TaskCreate, TaskUpdate, AskUserQuestion, Skill
disable-model-invocation: true
---

<objective>

Sustained metric-improvement loop — reads `program.md`, iterates specialist ideation agents, commits atomically, auto-rolls back on regression. For long-running automated improvement campaigns.

NOT for: methodology validation before run (use `/research:judge`); hypothesis generation (use `research:scientist` agent); one-off feature work (use `/develop:feature`); no `program.md` yet / starting from a bare goal (use `/research:sweep`).

Accept a metric-improvement campaign on a `program.md`, including a dry-run/walkthrough of that campaign (trace only; execute nothing). A bare goal → redirect to `/research:sweep` to build and judge the program first. Any other request → print `! UNSUPPORTED — /research:run cannot do this request`, name the redirect, stop. Never perform the out-of-scope task after the redirect — no "direct answer" section, no partial findings.

</objective>

<constants>

Campaign mode only:

```yaml
MAX_ITERATIONS:             50 (hard cap); DEFAULT 20 when max_iterations unset in program.md; program.md may raise up to 50; values above 50 clamped to 50 with a warning
MAX_CODEX_RUNS:             10 (cost ceiling for --codex Phase 2c — disable Codex once exceeded)
STUCK_THRESHOLD:            5 consecutive discards → escalation
GUARD_REWORK_MAX:           2 attempts before revert
VERIFY_TIMEOUT_SEC:         120 (local), 300 (Colab: remote limit per metric run; metric_repeats × it ≤ 480)
COLAB_TIMEOUT_MS:           600000 (Bash timeout of every colab_call.py call but state bookkeeping)
SUMMARY_INTERVAL:           10 iterations
DIMINISHING_RETURNS_WINDOW: 5 iterations < 0.5% each → warn user and suggest stopping
STATE_DIR:                  .experiments/state/<run-id>/  (timestamped dir per run — foundry artifact-lifecycle rule, requires foundry plugin)
METRIC_REPEATS_DEFAULT:     1 (metric runs per measurement; ## Config metric_repeats 1–10 overrides; 1 = single sample, keep any measured gain)
MIN_DELTA_PCT:              0.1 (% of |best_metric|; ## Config min_delta_pct overrides — smallest gain kept when metric_repeats > 1, and the tiny-gain-on-large-change discard threshold)
```

**Repeated measurement** (`metric_repeats` > 1 — opt-in, each iteration's metric cost × `metric_repeats`): R4 and Phase 5 run `metric_cmd` that many times into `STATE_DIR/metric-runs.jsonl` rows `{iteration, metric, exit}` — local/Docker: each run its own Bash call under its own `VERIFY_TIMEOUT_MS`, staged one row at a time; Colab: one job runs them all, its rows staged in run order in one `.rec` and appended once. A restart marker `{"iteration": N, "restart": true}` (resume re-measure) starts N's blocks over. `bin/run_metric_stats.py status` is the cursor and `decide` is Phase 7's verdict — keep only a gain beyond `max(min_delta_pct, 2σΔ)`, the noise model `/research:fortify` ranks ablations with. Recorded metric = mean of the runs; scalar `metric` fields keep their meaning for every reader.

<!-- Note: STATE_DIR (.experiments/state/) holds per-iteration artifacts (diary, experiments.jsonl).
     Hypothesis pipeline outputs (hypotheses.jsonl, checkpoint.jsonl, journal.md) go to .experiments/<run-id>/ (RUN_DIR).
     These are two separate directories by design — see protocol.md for layout. -->

**Agent strategy mapping** (`agent_strategy` in config → ideation agent to spawn):

| `agent_strategy` | Specialist agent | When to use |
| -- | -- | -- |
| `auto` | heuristic | Default — infer from metric_cmd keywords |
| `perf` | `foundry:perf-optimizer` | latency, throughput, memory, GPU utilization |
| `code` | `foundry:sw-engineer` | coverage, complexity, lines, coupling |
| `ml` | `research:scientist` proposes, `foundry:sw-engineer` implements (Phase 2) | accuracy, loss, F1, AUC, BLEU |
| `arch` | `foundry:solution-architect` proposes, `foundry:sw-engineer` implements (Phase 2) | coupling, cohesion, modularity metrics |

**Auto-inference keyword heuristics** (when `agent_strategy: auto` or omitted; checked against `## Goal` text AND metric command):

**Precedence order** (first match wins; ML keywords beat test-framework keywords). ML-specific compound terms (not bare tokens) required — prevents over-triggering on `eval`/`train`/`val` as common words:

- contains `accuracy`, `loss` (paired with `train_loss`/`val_loss`/`eval_loss`), `f1_score`, `auc_roc`, `auroc`, `train_step`, `val_acc`, `eval_loss`, `epoch`, `gradient`, `tensor`, `overfit`, `generaliz`, `regulariz`, `validation`, `dropout`, `weight_decay`, `lr_schedule`, `cross_val`, `precision`, `recall`, OR explicit `--scientist` flag → `ml` → `research:scientist`
- contains `time`, `latency`, `bench`, `throughput`, `memory` → `perf` → `foundry:perf-optimizer`
- contains `pytest`, `coverage`, `complexity` → `code` → `foundry:sw-engineer`
- no keyword match → `perf` (default fallback) — rationale: perf-optimizer profiles before changing and is the least assumption-laden generic improver; code/ml metrics are reliably keyword-detectable, so an unmatched goal is most often timing-shaped. **WARN**: print `⚠ No keyword match — defaulting to 'perf' strategy. If this is an ML task, set agent_strategy: ml in program.md.` Log resolved agent + reason in state.json `strategy_resolution`.

Bare tokens `eval`, `train`, `val` (without compound suffix) do NOT trigger `ml` routing — too common in non-ML contexts (test eval scripts, training-environment configs, validator command names).

**Stuck escalation sequence** (at STUCK_THRESHOLD consecutive discards):

1. Switch agent type. Rotation by current strategy:

   | Current strategy | Next strategy | Escalation agent |
   | -- | -- | -- |
   | `code` | `ml` | `research:scientist` |
   | `ml` | `perf` | `foundry:perf-optimizer` |
   | `perf` | `code` | `foundry:sw-engineer` |
   | `arch` | `code` | `foundry:sw-engineer` (fallback `general-purpose` if sw-engineer unavailable) |
   | `auto` | infer from resolved strategy | follow rotation row for whichever concrete strategy `auto` heuristics resolved to at Step R3 (e.g. `auto` → resolved `ml` → next `perf` → `foundry:perf-optimizer`) |

2. Spawn 2 agents parallel, competing strategies, **propose only** — both share one working tree, so neither edits project files. Each writes full analysis + one proposed change to `.experiments/state/<run-id>/stuck-escalation-<i>-<strategy>.md`, returns ONLY compact JSON envelope. Use this spawn prompt verbatim (substitute `<run-id>`, `<i>`, and strategy; drop the Colab compute line off Colab):

   ```text
   <your-strategy> stuck-escalation proposal — iteration <i> after STUCK_THRESHOLD consecutive discards.
   Read `.experiments/state/<run-id>/state.json` for goal, best_metric, baseline, config.
   Read `.experiments/state/<run-id>/experiments.jsonl` for full iteration history.
   Read `.experiments/state/<run-id>/diary.md` for qualitative context (what was tried, why reverted).
   Read `.experiments/state/<run-id>/context-<i>.md` for current iteration's context block.
   Continue from the last completed iteration (do NOT restart from iteration 0).
   Propose only: do NOT edit, create, or delete project files and do NOT run git — the lead applies and measures each proposal.
   Colab compute: the lead measures every change on Colab — never call colab_call.py, never request Colab, never return needs_colab_approval.
   Rented compute (`compute: jobs`): the lead measures every change — never call jobs_call.py or jobs-runner.
   Write your full analysis and ONE proposed atomic change (files, exact edits) to `.experiments/state/<run-id>/stuck-escalation-<i>-<your-strategy>.md`.
   Return ONLY: {"strategy":"<your-strategy>","description":"...","files_modified":[],"proposed_changes":"<one-line description>","confidence":0.N,"file":".experiments/state/<run-id>/stuck-escalation-<i>-<your-strategy>.md"}
   ```

   Consolidation: lead applies proposals one at a time, higher `confidence` first — each is its own iteration: Phase 0 (its context lines build a `context-<i>.md` this path never reads), then the Phase 2b apply prompt (`modes/compute-docker.md` §Phase 2b, escalation file in place of `ideation-<i>.md`), then Phases 3–8. Phase 7 keeps or reverts each on measured delta + guard. Escalation iterations count toward `max_iterations`.

3. Single stuck outcome, every mode (solo, `--codex`, `--team`): any escalation iteration kept → reset discard count, continue loop on switched strategy. Both discarded → end R5, set `state.json` `stop_reason = "stuck"`, and proceed to R6 for the results report, `status = completed`, and contract clear; report progress and surface the stop reason to user — no blind looping. Keep the existing terminal status so completed-run readers discover this run. `--codex` effort boost (`modes/codex-copilot.md`) applies inside escalation iterations only, never replaces this stop.

</constants>

<compaction>

- Key boundary: end of each Phase 8 in R5 iteration loop — staged records appended by the flush block and `state.json` updated. Overwrite each iteration; contract always reflects latest in-progress state. Long metric-improvement loops are the primary auto-compact risk.
- Preserve at each boundary: RUN_ID (TMPDIR key), STATE_DIR path, program.md path, current iteration#, best metric, best-commit SHA, experiments.jsonl path.
- Clear at R1 start (stale prior run) and at R6 wrap-up, before optional R7.
- Repeated measurement (`metric_repeats` > 1) is resume-safe between runs: `metric-runs.jsonl` is the cursor, so `run_metric_stats.py status` names the next run after a compaction. A Colab block is appended whole, so it is never partial.
- Colab in flight: `modes/colab-setup.md` §Approval writes a contract before each approval question, Phase 8 one after each iteration; both `next` fields check `state pending get` first, so a pending iteration is finished, and its runtime released, before new ideation.

</compaction>

<workflow>

<!-- Agent resolution: see _RESEARCH_SHARED/agent-resolution.md -->

<!-- ../../assets/images/run-arch.svg diagrams the runs, gates and parallel fan-out. Documentation only, never loaded — update it in the same commit as any change to step order, gate placement, or agent fan-out. -->

## Agent Resolution

**Agent resolution**: load and follow the protocol below. Contains: foundry check + fallback table. If foundry not installed: use table to substitute each `foundry:X` with `general-purpose`. Agents this skill uses: `foundry:sw-engineer`, `foundry:linting-expert`, `foundry:perf-optimizer`, `foundry:solution-architect`, `research:scientist`.

```bash
# loads: compaction-contract.md
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared --emit agent-resolution.md || exit 1  # timeout: 5000 — cold resolve; every later site reads the research-shared sentinel instead of re-running python
# installed plugin root; source-tree path only when CLAUDE_PLUGIN_ROOT unset
CLAUDE_SKILL_DIR="$PLUGIN_ROOT/skills/run"
printf '%s\n' "$CLAUDE_SKILL_DIR" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-skill-dir-${CSID}" - || exit $?
```

## Default Mode (Steps R1–R7)

**Task tracking**: create tasks R0–R7 at start, all in the same response as the first real tool call. Every later `TaskUpdate` rides with the next real tool call — never a bookkeeping-only turn; the one standalone call is a `completed` right before a long report. Per-iteration R5 subject updates ride with that iteration's next real call. If none of `--researcher`/`--architect`/`--hypothesis`, `TaskUpdate` R0 status `deleted` (no `skipped` status exists). If `--codex` active, create task `R5b: Codex co-pilot (iter ?/max)` status `pending`.

### Step R0: Hypothesis pre-phase (`--researcher` / `--architect` / `--hypothesis`)

**Executes after R2 passes** — section sits first so task names stay stable, but R0 needs R1's `RUN_DIR` (`.experiments/<run-id>`) and must not spawn oracles before R2's clean-git and `--journal` checks fail fast. Resume Mode never spawns oracles (pipeline step 1 reuses the on-disk queue).

If none of `--researcher`/`--architect`/`--hypothesis`, skip R0 (after R2, go to R3).

`--hypothesis <path>` without oracle flags → pipeline steps 1–4 on that file as the queue, no oracle spawn. Queue file is read-only — never written or rewritten.

**Flag combination note**: every oracle self-annotates feasibility (`feasible`/`blocker`/`codebase_mapping` are part of the oracle schema — no separate annotation spawn). `--researcher` alone, `--architect` alone, both together — all valid; both together adds architectural hypotheses alongside research ones.

Follow `modes/hypothesis-pipeline.md`:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CLAUDE_SKILL_DIR < "${TMPDIR:-/tmp}/research-run-skill-dir-${CSID}" 2>/dev/null || CLAUDE_SKILL_DIR=""
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — R0: research run-id sentinel missing (R1 not run)"; exit 1; }
echo "RUN_DIR=.experiments/${RUN_ID}"
cat "$CLAUDE_SKILL_DIR/modes/hypothesis-pipeline.md"  # timeout: 5000
```

**Per-iteration hypothesis selection** (when R0 built `RESEARCH_QUEUE` — any of `--researcher`/`--architect`/`--hypothesis` — inside R5 loop): pop next from `RESEARCH_QUEUE`. Append to Phase 2 prompt: "Focus this iteration on testing this hypothesis: `<hypothesis text>`." Queue exhausted → normal ideation, no focus line.

**Per-iteration journal hook** (inside R5, after Phase 7): if `--journal` active, stage one entry for `<RUN_DIR>/journal.md` after EVERY iteration — regardless of outcome: Write the entry alone to `<RUN_DIR>/journal.md.rec` with the Write tool; Phase 8's flush block appends it (never Read-and-rewrite `journal.md`). Entry format: `protocol.md` (companion file, same skill dir). Journals record kept and reverted iterations so ideation agent learns failed approaches.

> loads: protocol.md

**Per-iteration checkpoint write** (after Phase 7): if this iteration popped a `RESEARCH_QUEUE` entry (any R0 flag), stage one line for `<RUN_DIR>/checkpoint.jsonl`:

- Line shape per schema in `protocol.md` (companion file, same skill dir): `{iteration, hypothesis_id, metric_before, metric_after, status: "passed"|"rolled_back"}`.
- Write that single line to `<RUN_DIR>/checkpoint.jsonl.rec` with the Write tool; Phase 8's flush block appends it.

Runs started before the rename keep a legacy `checkpoint.json` (same JSONL lines); `--resume` reads it when `checkpoint.jsonl` is absent, and new lines go to `checkpoint.jsonl`.

### Step R1: Load / build config

**`--resume` flag detection**: if `--resume` in args, extract optional program.md path. Jump to `## Resume Mode`. Rest of R1 and R4 skipped; Resume Mode re-runs R2 and R3 itself, then continues the R5 loop.

**`--hypothesis <path>` parsing**: if `--hypothesis` in args, extract path token following it. Verify file exists: `[ -f "$HYPOTHESIS_PATH" ]`. If not found: print `! --hypothesis <path>: file not found` and stop. If found: set `hypothesis_override = true`. The file is a JSONL hypothesis queue (the format `/research:retro` and `/research:sweep` emit) — R0 builds `RESEARCH_QUEUE` from it via `modes/hypothesis-pipeline.md` steps 1–4 (feasibility backfill, sort, checkpoint skip), no oracle spawn; R5 pops one entry per iteration. Never prepend the whole file to a prompt.

**Auto-detect**: first non-flag arg ends in `.md` → parse as program file. Otherwise → print `! UNSUPPORTED — /research:run requires a program.md; use /research:sweep for a bare goal` and stop before building config. `program_file` must resolve to an existing file; missing → print `! BLOCKED — program file not found` and stop.

**Clarification prompt** (`.md` file only): after extracting `.md` path, inspect next token (before `--` flags):

- Absent or starts with `--` → `clarification_prompt = null`
- Quoted string (starts/ends with `"`) → extract as `clarification_prompt`, strip quotes
- Bare unquoted token (no `--`, no `"`) → accept as `clarification_prompt`; print: `ℹ clarification set to "<token>" (tip: quote multi-word hints — e.g. "/research:run program.md \"focus on sort\" --codex")`

After clarification extraction, remaining non-flag tokens (not starting `--`) are unrecognized. For each, print:

```markdown
⚠ Unrecognized argument "<token>" — ignored.
  Known positional args: <program.md path> [clarification]
  Known flags: --resume <program.md>, --team, --compute=local|colab|docker|jobs, --colab[=HW], --codex, --researcher, --architect, --journal, --hypothesis <path>, --scientist, --codemap, --no-codemap, --keep "<items>"
  If you meant to override the algo, edit the ## Config block in your program.md (algo: sort) and update ## Metric to match.
  If you meant to set a clarification hint, pass it as a quoted string: "/research:run program.md \"sort improvements\" --codex"
```

**`--keep` extraction + unsupported flag check** — one block: parse `--keep`, then load and follow the unsupported-flag protocol. Supported flags for this skill: `--resume`, `--team`, `--compute`, `--colab`, `--codex`, `--researcher`, `--architect`, `--journal`, `--hypothesis`, `--scientist`, `--codemap`, `--no-codemap`, `--keep`.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# Sweep isolates the keep option before forwarding paths that may contain flag-like text.
_SWEEP_TOKEN='<active-sweep-token>'
case "$_SWEEP_TOKEN" in '<'*) _SWEEP_TOKEN="";; esac
IFS= read -r _ACTIVE_SWEEP < "${TMPDIR:-/tmp}/sweep-active-token-${CSID}" 2>/dev/null || _ACTIVE_SWEEP=""
_KEEP_ARGS="$ARGUMENTS"; _INL=""
if [ -n "$_SWEEP_TOKEN" ] && [ "$_SWEEP_TOKEN" = "$_ACTIVE_SWEEP" ]; then
    [ -s "${TMPDIR:-/tmp}/sweep-run-args-${CSID}" ] || { echo "! BLOCKED — sweep run arguments missing"; exit 1; }
    IFS= read -r _KEEP_ARGS < "${TMPDIR:-/tmp}/sweep-run-keep-${CSID}" || { echo "! BLOCKED — sweep keep option missing"; exit 1; }
    _INL=--inlined
fi
python -I "$PLUGIN_ROOT/bin/extract-keep-flag.py" research-run "$_KEEP_ARGS" $_INL || exit $?  # timeout: 5000 — parses --keep, clears a stale contract (not when --inlined), persists for Phase 8
# loads: unsupported-flag-protocol.md
IFS= read -r _RESEARCH_SHARED < "${TMPDIR:-/tmp}/research-shared-${CSID}" 2>/dev/null || _RESEARCH_SHARED=""  # warm read (Check 41)
cat "$_RESEARCH_SHARED/unsupported-flag-protocol.md"
```

**Codemap auto-detection** — structural blast-radius context for modules the experiment edits; on by default when codemap installed + index found. `--no-codemap` opts out; `--codemap` is strict (fail if unavailable).

```bash
# timeout: 5000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# writes true/false to research-run-codemap-enabled-${CSID}; strict mode exits 1 (already printed ! BLOCKED) if unavailable
_SWEEP_TOKEN='<active-sweep-token>'
case "$_SWEEP_TOKEN" in '<'*) _SWEEP_TOKEN="";; esac
IFS= read -r _ACTIVE_SWEEP < "${TMPDIR:-/tmp}/sweep-active-token-${CSID}" 2>/dev/null || _ACTIVE_SWEEP=""
_RUN_ARGS="$ARGUMENTS"
if [ -n "$_SWEEP_TOKEN" ] && [ "$_SWEEP_TOKEN" = "$_ACTIVE_SWEEP" ]; then
    IFS= read -r _RUN_ARGS < "${TMPDIR:-/tmp}/sweep-run-args-${CSID}" || { echo "! BLOCKED — sweep run arguments missing"; exit 1; }
fi
CODEMAP_RAW=$(python -I "$PLUGIN_ROOT/bin/codemap-flag.py" research-run "$_RUN_ARGS") || exit 1
```

> loads: codemap-gates.md

When `CODEMAP_RAW` ≠ `off`:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RESEARCH_SHARED < "${TMPDIR:-/tmp}/research-shared-${CSID}" 2>/dev/null || _RESEARCH_SHARED=""  # warm read (Check 41)
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --emit codemap-gates.md
```

Follow Gate A and Gate B.

**If argument is a `.md` file** — read and parse with these rules:

1. Find each `## <Section>` heading (case-insensitive).
2. Extract first fenced code block following that heading.
3. Parse block as `key: value` lines; multi-value = indented `  - value` items. Paths with spaces: wrap in double quotes.
4. Missing required fields (`command` under `## Metric`/`## Guard`) → stop with error.
5. `agent_strategy: auto` (or omitted) → apply keyword heuristics from `<constants>` to `## Goal` text and metric command.
6. `target` under `## Metric`: `direction: higher` → stop when kept `best_metric` ≥ target; `direction: lower` → stop when kept `best_metric` ≤ target. If `target` omitted, run until `max_iterations`. `direction` omitted → `higher`, print `⚠ ## Metric has no direction — assuming higher`. Any value other than exact `higher` or `lower` → warn once and default to `higher` before serializing configuration.
7. Recognized keys: `## Metric` `command`, `direction`, `target`; `## Guard` `command`; `## Config` `max_iterations`, `agent_strategy`, `scope_files`, `compute`, `colab_hw`, `sandbox_network`, `metric_repeats`, `min_delta_pct`, `metric_timeout_sec`, and the Colab keys `accelerator`, `colab_auto`, `colab_wait_minutes`, `colab_setup`, `colab_setup_timeout_sec`, `colab_keep_runtime`, `colab_max_units`, `colab_max_runtime_minutes`, and the rented-compute keys `jobs_cap_usd`, `jobs_gpu`, `jobs_setup`, `jobs_setup_timeout_sec`, `jobs_image`, `jobs_upload` (`modes/jobs-setup.md`) — persisted in `config` (template defaults). Preserve supplied values as JSON data, including unrecognized values of recognized keys, for the R2 Config check, except `metric_repeats` as specified in step 9. If the program sets `colab_setup_mode`, ignore it and print once: `⚠ colab_setup_mode is retired — setup runs after every sync`. If it sets `colab_env_file`, ignore it and print once: `⚠ colab_env_file is retired — Colab runs get no secrets; a command that needs a key fails there`. Other unrecognized keys/headings → warn once, ignore. `metric_timeout_sec` absent → `null`, and R2's init block applies 120 local/Docker or 300 Colab by the resolved route. Apply `VERIFY_TIMEOUT_SEC` when set and persist the effective limit in `config.metric_timeout_sec`.
8. `## Notes` and `# Program:` title never parsed — human-only. (`# Campaign:` accepted as alias.)
9. `metric_repeats` (integer 1–10, default `METRIC_REPEATS_DEFAULT`) and `min_delta_pct` (number ≥ 0, default `MIN_DELTA_PCT`): invalid value → print `⚠ metric_repeats '<value>' invalid (1–10) — using 1` / `⚠ min_delta_pct '<value>' invalid (≥ 0) — using 0.1` and use the default. For `metric_repeats`, write the effective integer to `config.metric_repeats` before R2: a valid parsed integer from 1 to 10, or `METRIC_REPEATS_DEFAULT` when absent or invalid. Strings, booleans and floats are invalid. R2 admission, the Colab request and metric statistics all read this field. `metric_repeats` > 1 turns on repeated measurement (R4, Phase 5, Phase 7 — see `<constants>`).

**`--colab[=HW]` parsing** (typed inputs only; R2 check 5 resolves the route): `--colab`, `--colab=<value>` and `--compute=colab` set `flags.compute_requested = "colab"`. Set `flags.colab` to `""` for bare `--colab`, to the typed hardware value for `--colab=<value>`, or to `null` when no `--colab` was typed. `--compute=local|docker|jobs` sets `flags.compute_requested = <value>`. Print `! BLOCKED — --colab= requires a hardware name` and stop on an explicit empty `--colab=`. Bare `--colab` requests `T4`. Run `colab_call.py hardware` to list supported names. R2's helper resolves the spelling and refuses unknown hardware.

`colab_hw` in `## Config` → `config.colab_hw`, a hardware preference for Colab runs; `--colab=HW` and an `accelerator` naming a type win over it.

**`sandbox_network` persistence and run-id** — `## Config` `sandbox_network` (closed set `none` | `bridge`) is read by R2 and Phase 5 through a sentinel, since shell variables die between Bash calls. Run exactly one block matching the parsed value; key absent → `none`; any other value → print `⚠ sandbox_network '<value>' unknown — using none` and run the `none` block. The `SANDBOX_NETWORK` environment variable still overrides the sentinel. The same block generates `run-id` = `$(date -u +%Y-%m-%dT%H-%M-%SZ)` and assigns it immediately, creates the run and state directories and persists the id. `! BLOCKED` or a non-zero exit → stop the run: the network setting may already be stored if later setup failed. New runs only: a resume keeps its run-id and uses the network blocks in `modes/resume.md` step 2:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# fail closed: R2 and the Docker wrapper read this file, and a kept `bridge` would reopen outbound access
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-sandbox-network-${CSID}" none || { echo "! BLOCKED — cannot store sandbox_network=none"; exit 1; }
for _P in .experiments/state; do [ ! -L "$_P" ] || { echo "! BLOCKED — $_P is a link; an earlier sandboxed command may have left it"; exit 1; }; done
mkdir -p .experiments/state || exit 1
RUN_ID=$(date -u +%Y-%m-%dT%H-%M-%SZ)
# mkdir without -p claims the id: two runs started in one second must not share a directory
until mkdir ".experiments/state/${RUN_ID}" 2>/dev/null; do [ -d ".experiments/state/${RUN_ID}" ] || { echo "! BLOCKED — cannot create .experiments/state/${RUN_ID}"; exit 1; }; sleep 1; RUN_ID=$(date -u +%Y-%m-%dT%H-%M-%SZ); done
RUN_DIR=".experiments/${RUN_ID}"  # hypothesis pipeline + journal outputs (per <constants> note)
STATE_DIR=".experiments/state/${RUN_ID}"  # per-iteration artifacts (state.json, experiments.jsonl, diary.md)
mkdir -p "$RUN_DIR" || exit 1  # timeout: 5000 — both dirs exist before any Write to either
[ -f .experiments/.gitignore ] || python -I "$PLUGIN_ROOT/bin/write_sentinel.py" .experiments/.gitignore '*' || exit $?;  # self-ignore: run artifacts never dirty R2 check 1 or Phase 3 porcelain where project doesn't ignore .experiments/
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-id-${CSID}" "$RUN_ID" || exit $?;  # persist for Phase 8 contract write (Check 41: fresh shell)
```

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# fail closed: R2 and the Docker wrapper read this file, and a kept `bridge` would reopen outbound access
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-sandbox-network-${CSID}" bridge || { echo "! BLOCKED — cannot store sandbox_network=bridge"; exit 1; }
for _P in .experiments/state; do [ ! -L "$_P" ] || { echo "! BLOCKED — $_P is a link; an earlier sandboxed command may have left it"; exit 1; }; done
mkdir -p .experiments/state || exit 1
RUN_ID=$(date -u +%Y-%m-%dT%H-%M-%SZ)
# mkdir without -p claims the id: two runs started in one second must not share a directory
until mkdir ".experiments/state/${RUN_ID}" 2>/dev/null; do [ -d ".experiments/state/${RUN_ID}" ] || { echo "! BLOCKED — cannot create .experiments/state/${RUN_ID}"; exit 1; }; sleep 1; RUN_ID=$(date -u +%Y-%m-%dT%H-%M-%SZ); done
RUN_DIR=".experiments/${RUN_ID}"  # hypothesis pipeline + journal outputs (per <constants> note)
STATE_DIR=".experiments/state/${RUN_ID}"  # per-iteration artifacts (state.json, experiments.jsonl, diary.md)
mkdir -p "$RUN_DIR" || exit 1  # timeout: 5000 — both dirs exist before any Write to either
[ -f .experiments/.gitignore ] || python -I "$PLUGIN_ROOT/bin/write_sentinel.py" .experiments/.gitignore '*' || exit $?;  # self-ignore: run artifacts never dirty R2 check 1 or Phase 3 porcelain where project doesn't ignore .experiments/
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-id-${CSID}" "$RUN_ID" || exit $?;  # persist for Phase 8 contract write (Check 41: fresh shell)
```

Note: `STATE_DIR` (`.experiments/state/${RUN_ID}/`) is per-iteration artifact dir — distinct from `RUN_DIR`. Both coexist; see `<constants>` block.

Create run directory:

```text
.experiments/state/<run-id>/
  state.json         ← iteration count, best metric, status
  experiments.jsonl  ← one line per iteration
  diary.md           ← human-readable research diary (hypothesis → outcome → decision)
```

Convert `program_file` to absolute path: `realpath "$PROGRAM_FILE"` — Resume Mode matches on absolute path.

Before writing initial state, run `python -I "${CLAUDE_PLUGIN_ROOT}/bin/find_judge_verdict.py" --hash-program "<resolved absolute program_file>"` (`timeout: 5000`) and use its printed SHA256 as `program_sha256`. Stop on hash failure. Preserve this snapshot throughout active iterations and interrupted recovery; resume establishes a fresh snapshot only at its documented program re-parse boundary after recovery.

Write initial `state.json` (`program_file` = absolute path to the existing `.md` file):

```json
{
  "run_id": "<run-id>",
  "goal": "<goal>",
  "config": {
    "metric_cmd": "<## Metric command>",
    "guard_cmd": "<## Guard command>",
    "metric": {"direction": "higher", "target": null},
    "scope_files": [],
    "compute": "local",
    "metric_timeout_sec": null,
    "agent_strategy": "auto",
    "max_iterations": 20,
    "sandbox_network": "none",
    "metric_repeats": 1,
    "min_delta_pct": 0.1,
    "colab_hw": null,
    "accelerator": "none",
    "colab_auto": true,
    "colab_wait_minutes": 10,
    "colab_setup": null,
    "colab_setup_timeout_sec": 480,
    "colab_keep_runtime": false,
    "colab_max_units": null,
    "colab_max_runtime_minutes": 120
  },
  "program_file": "<absolute path to program.md>",
  "program_sha256": "<SHA256 captured before initialization>",
  "iteration": 0,
  "baseline_commit": null,
  "previous_best_metric": null,
  "stop_reason": null,
  "best_metric": null,
  "best_metric_sigma": null,
  "best_metric_runs": null,
  "best_commit": null,
  "status": "initializing",
  "started_at": "<ISO timestamp>",
  "clarification_prompt": null,
  "colab_hw": null,
  "sandbox_mode": "local",
  "flags": {"team": false, "compute": null, "compute_requested": null, "colab": null, "colab_auto": false, "codex": false, "researcher": false, "architect": false, "journal": false, "hypothesis": null, "scientist": false}
}
```

`config` holds the parsed program — never written as `{}`. Its shape is fixed by its readers, so keep it exactly: `/research:fortify` reads flat `metric_cmd`, `guard_cmd` and `compute`; `/research:retro` reads `metric_cmd` and the nested `metric.direction`. Keys absent from the program take the defaults shown (`max_iterations` clamped to 50; `compute` = the program's value until R2 check 5 writes the resolved route). `best_metric_sigma` and `best_metric_runs` stay `null` unless `metric_repeats` > 1. `state.json.colab` (added later by `colab_call.py`) belongs to the helper: never write, edit or drop it — edit other keys in place (Edit tool or `jq`), never re-Write the whole file from memory.

`flags` records the parsed CLI flags of this invocation (`compute_requested` and `colab` = typed route inputs, see `--colab[=HW]` parsing; `compute` = the resolved `local`|`colab`|`docker` and `colab_auto` = route chosen automatically, both written by R2 check 5; `hypothesis` = path or `null`); `--resume` restores them and flags passed with the resume override them. Top-level `colab_hw` = the resolved Colab hardware (R2 check 5), `null` off Colab. Re-write `flags` whenever R2 or R3 changes a value.

Note: status is `"initializing"` until all R2 precondition checks pass — resume treats `"initializing"` as failed-init, not active run. Update to `"running"` at end of R2 (after all checks pass).

### Step R2: Precondition checks

Run all checks before touching code. Fail fast with clear message. After Colab allocation, every stop or user question follows `modes/colab-setup.md` Batch step 6, including a failed metric or guard during R2. First validate `program_file` from the active state: it must name an existing file, including on resume; otherwise print `! BLOCKED — an existing program file is required; use /research:sweep to build one` and stop. **Order**: checks 1–2, 8 and 11, then check 5's route block, then checks 6–7 and 9–10 (7 and 9 read the resolved route), then check 5's Colab approval, then the sandbox/timeout init and `sandbox_mode` blocks below, then checks 3–4 (they need the compute route), then R0 when active, then R3.

01. **Clean git**: `git status --porcelain` → must be empty except run artifacts and the unchanged program input. If dirty: print dirty files and stop. Use `git status --porcelain -- . ':(exclude).experiments' ':(exclude).temp' ':(exclude).reports' ':(top,exclude,literal)<repo-relative program_file>'`, substituting the exact resolved program path. Before excluding the program, compare its current `find_judge_verdict.py --hash-program` result with `state.program_sha256`; mismatch → stop. Phase 3 applies the same snapshot exemption, so campaign inputs are never staged as experiment changes.
02. **Not detached HEAD**: `git rev-parse --abbrev-ref HEAD` → must not be `HEAD`. The preflight block below runs this check.
03. **Metric command numeric**: run `metric_cmd` once through the Phase 5 compute route (`modes/phase5-metric.md`: docker sandbox, Colab helper, rented job, or local) — same environment as iterations. Colab: checks 3–4 are one batch (`modes/colab-setup.md` §Batch) whose metric job runs all `metric_repeats` runs, each needing exit 0 and a finite float; on a fresh run that batch is R4's baseline. Docker image is `python:3.11-slim` without project deps (`modes/compute-docker.md`) — a metric needing them fails here, not at iteration 1. Handle the result in this order:
    - Docker wrapper exit 2 accompanied by its own `docker_sandbox_run.py: verify-mode command ...` rejection diagnostic → print `! UNSUPPORTED — Docker verify rejected the command; use a script entry point for shell pipelines`, show wrapper output and stop before parsing.
    - Other wrapper preparation errors → show the diagnostic and stop as `! BLOCKED`.
    - A container command's own exit 2 is a failed metric, even with a usable float; exit code alone does not identify a wrapper rejection.
    - Require exit 0, then parse stdout for a finite float. If non-zero or no finite float: show output and stop.
04. **Guard passes**: run `guard_cmd` once through the same route; for Docker, use the R2 guard block below. Must exit 0. If fails: show output and stop.
05. **Compute route** (every run, after checks 1–2, 8 and 11; the Colab approval after checks 6–7 and 9–10): Compute resolves through `colab_call.py resolve-compute`: the CLI flag first, then the program `compute` other than the template default `local`, then the `accelerator` rule; `off`, declined and unavailable fall back to local with the one `WARNING=` line, and only an explicit flag or `compute: colab` makes Colab required. <!-- policy-sibling: plugins/cc_research/skills/plan/SKILL.md, plugins/cc_research/skills/sweep/SKILL.md, plugins/cc_research/skills/judge/SKILL.md — resolver rule sentence restated verbatim in each; keep in sync (plugins/CLAUDE.md §Policy Duplication Marker). --> The route block below applies it (accelerator rule: need declared, no local CUDA device, Colab installed and signed in → Colab with `AUTO=1`) and writes the route to `flags.compute`, `config.compute`, `flags.colab_auto` and `colab_hw`. With a baseline it also compares the known route with the baseline fingerprint. Then:
    - Follow the final `NEXT=` per `modes/colab-setup.md`. Use one harvest retry for a Bash timeout kill with no output. For required Colab with `AVAILABLE=0`, print the guidance unchanged and stop. For `USAGE=error`, including unknown hardware, print the helper's message and stop.
    - `COLAB_HW_IGNORED=<hw> accelerator=<family>` → show the ignored preference and use the resolved `HW=`.
    - `FINGERPRINT=different` → the comparability stop (`modes/colab-setup.md`), with no measurement and no spend.
    - `WARNING=` with `COMPUTE=local` (automatic route off or unavailable) → print the resolver warning once and continue R2 on the stored local route.
    - `COMPUTE=jobs` → load `modes/jobs-setup.md`; run its §Approval once checks 6–7 and 9–10 pass, then checks 3–4 as one measurement there. Never substitute another route when it is refused or declined.
    - `COMPUTE=colab` → load `## Mode: colab` and run its §Approval once checks 6–7 and 9–10 pass. Automatic failures use the local fallback block there.
06. **`--codex` check**: distinguish the installed-and-enabled bridge target from absence. `claude` CLI not needed — run `python -I "${CLAUDE_PLUGIN_ROOT}/bin/check_bridge.py" --status` (`timeout: 5000`; reads plugin registry + settings). `absent` → print `⚠ bridge@borda-ai-rig not installed. Install it from the Borda AI Rig marketplace.` and **stop**. `stale` → print `⚠ Registered Bridge payload missing or incomplete. Repair the active install and reload plugins.` and **stop**. `disabled` → print `⚠ bridge@borda-ai-rig is disabled. Enable it and reload plugins.` and **stop**. `available` → continue.
07. **Docker check** (resolved route `docker`): run `docker ps` via Bash (`timeout: 5000`). If non-zero: print `⚠ Docker daemon not running. Start Docker Desktop and retry.` and **stop**.
08. **Flag conflict**: if `--colab` and `--compute=docker` both active: print `⚠ --colab and --compute=docker are mutually exclusive. Use one or the other.` and **stop**.
09. **`--colab` + `--codex` compatibility note** (non-blocking): if the resolved route is `colab` and `--codex` is active, print `ℹ --colab + --codex active: Codex Phase 2c will receive colab_hw context so generated code can target the right GPU (H100/T4 bf16 vs fp16). Phase 5 metric verification runs through the Colab helper as usual.` and continue. Pass `colab_hw` to Codex spawn prompt (Phase 2c — see `modes/codex-copilot.md`).
10. **`--journal` prerequisite**: verify `--researcher`/`--architect` also set. If neither: print `⚠ --journal requires --researcher or --architect — omit --journal or add a hypothesis pipeline flag.` and **stop**.
11. **`jq` on PATH**: run `command -v jq` via Bash (`timeout: 5000`). Empty → print `! MISSING — jq not on PATH; run reads state.json with jq (Phase 0 iteration counter, Phase 8 contract). Install jq and retry.` and **stop** — without it Phase 0 misreports the missing tool as `state.json unreadable`. The preflight block below runs this check.

**Preflight block** — checks 2 and 11 and the `--codex-delegation` warning in one call, run in the `1–2, 8 and 11` slot of the order above. A detached HEAD or a missing `jq` prints its stop line and exits 1; stop. The warning is non-blocking: `codex-delegation.md` ships inside this plugin's own `skills/_shared/`, so R7 needs no other plugin installed, and the block prints `CODEX_DELEGATION_AVAILABLE=true` or `false` and keeps the value in a sentinel for R7. Continue regardless of that value:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_BRANCH=$(git rev-parse --abbrev-ref HEAD) && [ -n "$_BRANCH" ] || { echo "! BLOCKED — branch lookup failed"; exit 1; }
[ "$_BRANCH" != HEAD ] || { echo "! BLOCKED — detached HEAD; check out a branch and retry"; exit 1; }  # timeout: 5000
command -v jq >/dev/null 2>&1 || { echo "! MISSING — jq not on PATH; run reads state.json with jq (Phase 0 iteration counter, Phase 8 contract). Install jq and retry."; exit 1; }  # timeout: 5000
IFS= read -r _RESEARCH_SHARED < "${TMPDIR:-/tmp}/research-shared-${CSID}" 2>/dev/null || _RESEARCH_SHARED=""  # warm read (Check 41)
[ -f "$_RESEARCH_SHARED/codex-delegation.md" ] || echo "⚠ codex-delegation.md not found under $_RESEARCH_SHARED — R7 Codex delegation will be skipped; reinstall the research plugin."
[ -f "$_RESEARCH_SHARED/codex-delegation.md" ] && _CODEX_DELEGATION=true || _CODEX_DELEGATION=false
echo "CODEX_DELEGATION_AVAILABLE=$_CODEX_DELEGATION"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-codex-delegation-${CSID}" "$_CODEX_DELEGATION" || exit $?;  # R7 runs after compactions: the value must not live only in context
```

**Route block** (check 5; Bash `timeout: 600000`) — run the same `colab_call.py check-config` admission check as judge before resolving compute. Print `CONFIG_ERROR=` lines and stop on exit 1. `CONFIG_WARNING=` lines explain which Colab settings need correction and disable automatic Colab. Pass the accelerator and preferred hardware separately. With a baseline, compare the route before allocating. <!-- policy-sibling: plugins/cc_research/skills/judge/SKILL.md — both pass the four program settings as data to the resolver; tests/skills/test_colab_compute_contract.py compares the arguments. -->

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — R2 route: research run-id sentinel missing"; exit 1; }
STATE=".experiments/state/$RUN_ID/state.json"
# sandboxed metric and guard commands can write this directory: never write through a link or pipe left there
for _P in .experiments/state ".experiments/state/$RUN_ID"; do [ ! -L "$_P" ] || { echo "! BLOCKED — R2 route: $_P is a link"; exit 1; }; done
for _P in "$STATE"; do [ ! -L "$_P" ] && { [ ! -e "$_P" ] || [ -f "$_P" ]; } || { echo "! BLOCKED — R2 route: $_P is a link or not a regular file"; exit 1; }; done
CHECK=$(python -I "$PLUGIN_ROOT/bin/colab_call.py" check-config "$STATE"); CHECK_RC=$?  # timeout: 5000
if [ "$CHECK" != 'CONFIG=ok' ]; then printf '%s\n' "$CHECK"; fi
[ "$CHECK_RC" -eq 0 ] || exit "$CHECK_RC"
REQUESTED=$(jq -b -r '.flags.compute_requested // empty' "$STATE") || { echo "! BLOCKED — R2 route: state.json unreadable"; exit 1; }
COLAB_FLAG=$(jq -b -r 'if .flags.colab == "" then "--colab" elif .flags.colab then "--colab=" + .flags.colab else empty end' "$STATE") || exit 1
PROGRAM_COMPUTE=$(jq -b -r '.config.compute // "local"' "$STATE")
PREFERRED_HW=$(jq -b -r '.config.colab_hw // empty' "$STATE")
ACCELERATOR=$(jq -b -r '.config.accelerator // "none"' "$STATE")
# not COLAB_AUTO: that name would overwrite a user's exported COLAB_AUTO=off before the helper reads it
COLAB_AUTO_KEY=$(jq -b -r 'if .config.colab_auto == false then "false" else "true" end' "$STATE")
if printf '%s\n' "$CHECK" | grep -q '^CONFIG_WARNING='; then COLAB_AUTO_KEY=false; fi
set -- --program-compute "$PROGRAM_COMPUTE" --accelerator "$ACCELERATOR" --colab-hw "$PREFERRED_HW" --colab-auto "$COLAB_AUTO_KEY"
if [ -n "$COLAB_FLAG" ]; then
    set -- "$@" "$COLAB_FLAG"
elif [ -n "$REQUESTED" ]; then
    set -- "$@" "--compute=$REQUESTED"
fi
ROUTE=$(python -I "$PLUGIN_ROOT/bin/colab_call.py" resolve-compute "$@"); ROUTE_RC=$?  # timeout: 600000
printf '%s\n' "$ROUTE"
[ "$ROUTE_RC" -eq 0 ] || exit "$ROUTE_RC"
COMPUTE=$(printf '%s\n' "$ROUTE" | sed -n 's/^COMPUTE=//p')
HW=$(printf '%s\n' "$ROUTE" | sed -n 's/^HW=//p')
AUTO=$(printf '%s\n' "$ROUTE" | sed -n 's/^AUTO=//p')
# staged beside state.json and renamed over it: a kill never leaves a truncated state holding the helper's records
_ROUTED=$(jq -b -e --arg compute "$COMPUTE" --arg hw "$HW" --arg auto "$AUTO" '.flags.compute = $compute | .config.compute = $compute | .flags.colab_auto = ($auto == "1") | .colab_hw = (if $compute == "colab" then $hw else null end)' "$STATE") || exit 1
printf '%s\n' "$_ROUTED" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$STATE.route" - || exit $?
python -I -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$STATE.route" "$STATE" || exit 1
[ -n "$(jq -b -r '.baseline_commit // .best_commit // empty' "$STATE")" ] || exit 0
STORED=$(python -I "$PLUGIN_ROOT/bin/colab_call.py" --state-file "$STATE" state fingerprint get) || exit 1
[ "$COMPUTE" = colab ] || [ "$STORED" != "FINGERPRINT=none" ] || exit 0
python -I "$PLUGIN_ROOT/bin/colab_call.py" --state-file "$STATE" state fingerprint check --compute "$COMPUTE" --accelerator "$HW"
```

**Initialize sandbox + timeout variables** (after check 5, before checks 3–4 — constants YAML block not auto-exported to bash; assign explicitly with `${VAR:-default}` to honour environment overrides):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _CFG_NET < "${TMPDIR:-/tmp}/research-run-sandbox-network-${CSID}" 2>/dev/null || _CFG_NET=""
_CFG_NET="${_CFG_NET:-none}"
SANDBOX_NETWORK="${SANDBOX_NETWORK:-$_CFG_NET}"  # env override > program.md Config sentinel (R1) > none
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — R2: research run-id sentinel missing"; exit 1; }
# sandboxed metric and guard commands can write this directory: never write through a link or pipe left there
for _P in .experiments/state ".experiments/state/$RUN_ID"; do [ ! -L "$_P" ] || { echo "! BLOCKED — R2: $_P is a link"; exit 1; }; done
for _P in ".experiments/state/$RUN_ID/state.json"; do [ ! -L "$_P" ] && { [ ! -e "$_P" ] || [ -f "$_P" ]; } || { echo "! BLOCKED — R2: $_P is a link or not a regular file"; exit 1; }; done
compute=$(jq -b -er '.flags.compute // .config.compute' ".experiments/state/${RUN_ID}/state.json") || { echo "! BLOCKED — R2: resolved compute route missing"; exit 1; }  # timeout: 5000
# Verify timeout — persisted program value, then 120s local/300s Colab; environment overrides
_METRIC_TIMEOUT=$(jq -b -r '.config.metric_timeout_sec // empty' ".experiments/state/${RUN_ID}/state.json") || exit 1  # timeout: 5000
_TIMEOUT_OVERRIDE="${VERIFY_TIMEOUT_SEC:-}"
case "$_TIMEOUT_OVERRIDE" in *[!0-9]*) echo "! BLOCKED — metric timeout override must be positive integer seconds"; exit 1;; esac
if [ -n "$_TIMEOUT_OVERRIDE" ]; then
    [ "$_TIMEOUT_OVERRIDE" -gt 0 ] || { echo "! BLOCKED — metric timeout override must be positive"; exit 1; }
    _TIMEOUT_OVERRIDE=$((10#$_TIMEOUT_OVERRIDE)); VERIFY_TIMEOUT_SEC="$_TIMEOUT_OVERRIDE"
fi
if [ "$compute" = "colab" ]; then
    GUARD_TIMEOUT_MS=$(( ${_TIMEOUT_OVERRIDE:-300} * 1000 ))
    _METRIC_TIMEOUT="${_METRIC_TIMEOUT:-300}"
    VERIFY_TIMEOUT_SEC="${VERIFY_TIMEOUT_SEC:-$_METRIC_TIMEOUT}"
else
    GUARD_TIMEOUT_MS=$(( ${_TIMEOUT_OVERRIDE:-120} * 1000 ))
    _METRIC_TIMEOUT="${_METRIC_TIMEOUT:-120}"
    VERIFY_TIMEOUT_SEC="${VERIFY_TIMEOUT_SEC:-$_METRIC_TIMEOUT}"
fi
case "$VERIFY_TIMEOUT_SEC" in ''|*[!0-9]*|0) echo "! BLOCKED — metric timeout must be positive integer seconds"; exit 1;; esac
VERIFY_TIMEOUT_SEC=$((10#$VERIFY_TIMEOUT_SEC))
[ "$VERIFY_TIMEOUT_SEC" -gt 0 ] || { echo "! BLOCKED — metric timeout must be positive"; exit 1; }
VERIFY_TIMEOUT_MS=$((VERIFY_TIMEOUT_SEC * 1000))
_TIMED=$(jq -b -e --argjson seconds "$VERIFY_TIMEOUT_SEC" '.config.metric_timeout_sec=$seconds' ".experiments/state/${RUN_ID}/state.json") || exit 1  # timeout: 5000
printf '%s\n' "$_TIMED" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" ".experiments/state/${RUN_ID}/state-timeout.json" - || exit $?
mv ".experiments/state/${RUN_ID}/state-timeout.json" ".experiments/state/${RUN_ID}/state.json" || exit 1
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-verify-timeout-ms-${CSID}" "$VERIFY_TIMEOUT_MS" || exit $?;  # shell vars die per Bash call; modes/ blocks reload this
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-guard-timeout-ms-${CSID}" "$GUARD_TIMEOUT_MS" || exit $?
echo "SANDBOX_NETWORK=$SANDBOX_NETWORK VERIFY_TIMEOUT_MS=$VERIFY_TIMEOUT_MS GUARD_TIMEOUT_MS=$GUARD_TIMEOUT_MS"
# Ideation agents follow agent-resolution.md §Agent waits: arm, record batch deadline, then check once per wake-up.
```

**Initialize `sandbox_mode`**:

- `compute: docker` (daemon check passed in step 7) → `sandbox_mode = "docker"`. Print: `sandbox: Docker daemon reachable — sandbox mode active`
- All other cases (`compute: local`, `compute: colab`, `compute: jobs`) → `sandbox_mode = "local"`

**R2 Docker guard check** (`sandbox_mode = "docker"` only, check 4 after check 3):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — R2 guard: run-id sentinel missing"; exit 1; }
IFS= read -r _CFG_NET < "${TMPDIR:-/tmp}/research-run-sandbox-network-${CSID}" 2>/dev/null || _CFG_NET=""
_CFG_NET="${_CFG_NET:-none}"
SANDBOX_NETWORK="${SANDBOX_NETWORK:-$_CFG_NET}" python -I "$PLUGIN_ROOT/bin/docker_sandbox_run.py" --mode verify --state-json ".experiments/state/$RUN_ID/state.json" --kind guard
```

Use Bash tool `timeout: $GUARD_TIMEOUT_MS` from R2's initialization output. The wrapper reads `config.guard_cmd` itself: an unreadable `state.json` or a missing or unusable command exits 2 with a `docker_sandbox_run.py: state command …` diagnostic.

**Update state.json status to `"running"`** — write only after ALL checks above pass. Resume treats `"initializing"` as failed-init and skips such runs.

### Step R3: Select ideation agent

Apply `agent_strategy` mapping from `<constants>`. If `auto`, apply keyword heuristics to `## Goal` text and `metric_cmd` (precedence per `<constants>`). Log selected agent to `state.json`.

### Step R4: Establish baseline (iteration 0)

Measure and record the baseline:

- Run `metric_cmd` and `guard_cmd` through the same compute route as Phases 5–6 (`modes/phase5-metric.md`) — a host baseline against sandboxed iterations measures the environment, not the change.
- Colab: no second job — record from R2's batch (its metric job ran every `metric_repeats` run on this HEAD; its job block already stored the baseline fingerprint). Batch lost to a compaction → run the batch again.
- Parse metric value.
- Create `experiments.jsonl` with the Write tool holding this baseline record as its only line — the file does not exist yet. Every later record goes through Phase 8's `.rec` staging and flush block; this file is never rewritten:

```json
{
  "iteration": 0,
  "commit": "<HEAD sha>",
  "metric": 0.0,
  "delta": 0.0,
  "delta_pct": 0.0,
  "baseline_delta_pct": 0.0,
  "guard": "pass",
  "status": "baseline",
  "description": "baseline",
  "agent": null,
  "confidence": null,
  "timestamp": "<ISO>",
  "files": []
}
```

Update `state.json`: `best_metric = <baseline>`, `best_commit = <HEAD sha>`, `baseline_commit = <HEAD sha>`.

**`metric_repeats` > 1** — measure the baseline that many times. Local/Docker: after each `metric_cmd` run (same route, its own call), Write one line `{"iteration":0,"metric":<float or null>,"exit":<code>}` to `.experiments/state/<run-id>/metric-runs.jsonl.rec` with the Write tool, then run the block below. Colab: Write all rows of R2's metric job in run order to that `.rec` in one Write, then run the block once. Its printed status decides the next step:

- `RUN_METRIC_NEXT_RUN=<k>` → run again.
- `RUN_METRIC_FAILED` → stop the run (an unmeasurable baseline cannot anchor Phase 7).
- `RUN_METRIC_DONE` → the baseline record's `metric` is the printed mean plus `"metric_sigma"` and `"metric_runs"` fields, and `state.json` gets `best_metric` = mean, `best_metric_sigma` = sigma (`null` for `n/a`), `best_metric_runs` = runs.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — R4: research run-id sentinel missing; metric-runs.jsonl.rec left in place"; exit 1; }
python -I "$PLUGIN_ROOT/bin/append_ledger.py" ".experiments/state/$RUN_ID/metric-runs.jsonl"  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/run_metric_stats.py" status ".experiments/state/$RUN_ID" --iteration 0  # timeout: 5000 — repeat count read from state.json config
```

Print: `Baseline: <metric_cmd key> = <value>`.

Write initial diary header to `.experiments/state/<run-id>/diary.md`:

```markdown
# Research Diary — [Goal]

**Run**: [Run ID]
**Started**: [Start timestamp]
**Baseline**: [Metric key] = [Baseline value]

---
```

Then proceed to R5.

### Step R5: Iteration loop

**`--team` mode**: If `--team` active, follow `modes/team.md` and execute Phases A–D in place of standard iteration loop below.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/run/modes/team.md"  # timeout: 5000
```

**`--team` + `--hypothesis` combination**: combinable. `--hypothesis` changes only R0's queue source — `modes/hypothesis-pipeline.md` steps 1–4 build `RESEARCH_QUEUE` from the file, no oracle spawn, file stays read-only. Team Phase A still runs its axis agents; Phase B merges every `RESEARCH_QUEUE` entry alongside the axis hypotheses with the same backfill as R0 oracle entries (team.md Phase B step 1).

For each iteration `i` from 1 to `max_iterations`:

**Phase overview** (all phases run per iteration):

| Phase | Name | Trigger / description |
| -- | -- | -- |
| 0 | Print header | Always — print `[→ Iter N/max · starting]`; TaskUpdate R5 subject with current iteration |
| 1 | Build context | Always — build compact context: git log, JSONL history, recent diff |
| 2 | Propose change | Always — spawn specialist agent: read code, research, investigate, generate hypothesis with optional sandbox scripts |
| 2a | Sandbox validate | `compute: docker` only — run agent's exploratory scripts in Docker sandbox (read-only mount) |
| 2b | Apply change | `compute: docker` only — agent applies validated proposal to real codebase via Write/Edit tools only; no Bash on codebase |
| 2c | Codex co-pilot | `--codex` only — required each iteration up to `MAX_CODEX_RUNS`; after cap reached, continue without Codex |
| 3 | Verify files | Always — assert HEAD unchanged, check `git status --porcelain`; skip to Phase 7a if no files changed (no-op) |
| 4 | Commit change | Always — stage modified files and commit before verifying metric |
| 5 | Verify metric | Always — run `metric_cmd` via `compute` mode (local/colab/docker); revert on timeout |
| 6 | Run guard | Always — run `guard_cmd` via `compute` mode; record pass or fail |
| 7 | Evaluate outcome | Always — keep, rework, or revert based on metric + guard result |
| 7a | Write diary | Always — stage one structured entry in `diary.md.rec` recording hypothesis, outcome, decision rationale |
| 8 | Write log | Always — append JSONL record, update `state.json`, print iteration summary, TaskUpdate R5 with result (record staged in `experiments.jsonl.rec`; the flush block appends it with every other staged record) |
| 9 | Progress checks | Always — summary every SUMMARY_INTERVAL, stuck detection, diminishing-returns warn, early-stop check |

**Command execution rules** (apply to ALL phases running external commands):

1. **Use Bash tool `timeout` parameter**: Never shell `timeout` wrapper. Pass `timeout: <ms>` on Bash tool call itself. (Compound commands are already barred globally — see `claude-config.md` §Directory Navigation Commands.)
2. **No inline multi-line Python**: Python logic >3 lines → write to `.experiments/state/<run-id>/scripts/script-<i>.py` via Write tool, execute with `python <path>` or `uv run python <path>`. Two triggers Claude Code always flags: (a) `=([0-9.]+)` inside `-c "..."` (false Zsh substitution); (b) multi-line `-c "..."` with `#`-prefixed comment lines. Writing to file sidesteps both.
3. **No Zsh constructs**: Never use `=()`, `<()`, `>()` in Bash commands — even inside quoted strings; Claude Code scans raw command text.
4. **Local exploratory scripts writing to real files** (scanning config combos, patching JSON, temp overrides): write to `.experiments/state/<run-id>/scripts/`, run locally with `python <path>`. Legitimately modify project files — NOT in Docker sandbox.
5. **Docker sandbox** (when available — see Phase 2a): Phases 4–6 route `metric_cmd`/`guard_cmd` through Docker when `compute: docker`. Phase 2a: read-only hypothesis scripts in sandbox. Scripts writing to project files always run locally.
6. **One change per iteration**: Never batch-loop over config variants/combos in single Bash/Python call. Each variant = one campaign iteration — loop/measure/compare is campaign framework's job, not ideation agent's.

#### Phase 0 — Print header

Print iteration header, update R5 task:

```text
[→ Iter N/max_iterations — best so far: <best_metric> (Δ<best record's baseline_delta_pct>% vs baseline)]
```

TaskUpdate R5 subject: `R5: Iteration N/max_iterations — running`

Derive the iteration number and start SHA once per iteration — every later block reloads them from these sentinels. The same block saves `state.json.previous_best_metric = best_metric` for this iteration and writes the Phase 1 context file, so Phase 1 needs no block of its own:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — Phase 0: research run-id sentinel missing; run R1 or --resume first"; exit 1; }
# state.json.iteration = last finished iteration until Phase 8 writes i → +1 holds through Phase 7
# sandboxed metric and guard commands can write this directory: never write through a link or pipe left there
for _P in .experiments/state ".experiments/state/$RUN_ID"; do [ ! -L "$_P" ] || { echo "! BLOCKED — Phase 0: $_P is a link"; exit 1; }; done
for _P in ".experiments/state/$RUN_ID/state.json" ".experiments/state/$RUN_ID/experiments.jsonl"; do [ ! -L "$_P" ] && { [ ! -e "$_P" ] || [ -f "$_P" ]; } || { echo "! BLOCKED — Phase 0: $_P is a link or not a regular file"; exit 1; }; done
# -e: an empty state.json makes plain jq print nothing and exit 0, which would restart the run at iteration 1
DONE_ITER=$(jq -b -e -r 'select(type == "object") | .iteration // 0' ".experiments/state/${RUN_ID}/state.json") || { echo "! BLOCKED — Phase 0: state.json unreadable or empty"; exit 1; }  # timeout: 5000
case "$DONE_ITER" in ''|*[!0-9]*) echo "! BLOCKED — Phase 0: state.json iteration is not a non-negative integer"; exit 1;; esac
I=$((DONE_ITER + 1))
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-iter-${CSID}" "$I" || exit $?
_ITER_SHA=$(git rev-parse HEAD) || exit 1
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-iter-sha-${CSID}" "$_ITER_SHA" || exit $?;  # Phase 3 asserts the agent left HEAD here
echo "iteration=$I"
# staged beside state.json and renamed over it: a kill never leaves a truncated state holding the helper's records
_STAGED=$(jq -b -e '.previous_best_metric = .best_metric' ".experiments/state/${RUN_ID}/state.json") || exit 1  # timeout: 5000
printf '%s\n' "$_STAGED" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" ".experiments/state/${RUN_ID}/state.json.p0" - || exit $?
python -I -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' ".experiments/state/${RUN_ID}/state.json.p0" ".experiments/state/${RUN_ID}/state.json" || exit 1
_RECENT=$(git log --oneline -10)  # timeout: 3000
# one writer for the whole file: a link planted in the run dir is replaced, never appended through
{
    printf '%s\n' "$_RECENT"
    tail -10 .experiments/state/${RUN_ID}/experiments.jsonl  # timeout: 5000
    # Fresh repos have <5 commits — fall back to full HEAD diff when shallow
    if [ "$(git rev-list HEAD --count 2>/dev/null)" -gt 5 ]; then
        git diff --stat HEAD~5 HEAD  # timeout: 3000
    else
        git diff --stat HEAD  # timeout: 3000
    fi
} | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" ".experiments/state/${RUN_ID}/context-${I}.md" - || exit $?
```

The block above saves `state.json.previous_best_metric = best_metric` for this iteration, before Phase 1. Reuse that saved reference across rework and mid-iteration compaction; do not replace it with a post-keep metric. Phase 8 reads it even after Phase 7 updates `best_metric`. Run the block once per iteration, at its start — never again after Phase 7.

#### Phase 1 — Build context

The Phase 0 block already wrote `context-<i>.md` (recent commits, experiment-log tail, diff stat) to a file — do NOT accumulate context inline in main context. Phase 1 only adds the sections below.

**Codemap structural context** (only if `CODEMAP_ENABLED=true` — re-read from `${TMPDIR:-/tmp}/research-run-codemap-enabled-${CSID}`). Cat once, first iteration only — the file is static and stays in context; re-cat only if it is no longer in context (e.g. after a compaction). Re-catting every iteration re-bills ~800 tok × N iterations for identical text:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
CODEMAP_SENTINEL_SLUG=research-run
IFS= read -r CODEMAP_ENABLED < "${TMPDIR:-/tmp}/${CODEMAP_SENTINEL_SLUG}-codemap-enabled-${CSID}" 2>/dev/null || CODEMAP_ENABLED="false"
IFS= read -r _RESEARCH_SHARED < "${TMPDIR:-/tmp}/research-shared-${CSID}" 2>/dev/null || _RESEARCH_SHARED=""  # warm read (Check 41)
if [ "$CODEMAP_ENABLED" = "true" ]; then cat "$_RESEARCH_SHARED/codemap-context.md"; fi
```

Execute its block. Leave `TARGET_MODULE`/`TARGET_FN` empty for the global `central` blast-radius baseline, or set `TARGET_MODULE` to the module the experiment edits (from `## Config`) for importer/coverage queries. Append output to `context-${I}.md` under a `## Structural Context (codemap-py)` heading so the Phase 2 ideation agent sees blast-radius before proposing edits.

Codemap output non-empty: also append the reuse gate from `codemap-context.md` above verbatim and this **codemap-first protocol** directly below it in `context-${I}.md` (own copy — self-contained, no cross-plugin reference), so the Phase 2 spawn prompt's "read `context-<i>.md`" instruction carries it to the ideation agent:

1. **Skill-first** — use the Structural Context above before any Grep/Glob/Read aimed at imports, callers, or test coverage for a symbol already listed there.
2. **Query choice** — include the exact caller enabled/currency sentinel paths; in every fresh query or helper shell reload them, skip when disabled, and export `SCAN_NO_AUTOBUILD=1` when stale without clearing an inherited freeze. **Bounded call budget** — symbol not listed → up to 3 additional `codemap-py query` calls this iteration.
3. **Hard stop on `query_complete: true`** (legacy `exhaustive: true` only when `query_complete` is absent) — a result passing the reuse gate is final for its direction, no follow-up Grep/Read/query to re-confirm it.

Codemap output empty: omit the reuse gate and this protocol — Phase 2 agent proceeds with normal file-read behaviour.

Prepend header block to `context-<i>.md`: goal, current metric vs baseline, delta trend (last 5 kept deltas), iteration number. Phase 2 ideation agent reads file directly — never echoed to main context.

If `--journal` active and `<RUN_DIR>/journal.md` has 1+ entries: append last 5 entries to `context-<i>.md` under `## Recent journal (avoid repeating reverted approaches)`. Ideation agent reads this — must not reproduce any approach marked `outcome: reverted`.

#### Phase 2 — Propose change

Spawn selected specialist agent with `name="improve-metric-<i>"`, `description="Apply the selected metric improvement"` and this prompt (adapt as needed). State a 15-turn working budget in the prompt; on exhaustion return `partial: true` and completed work. Do not pass `maxTurns` as an Agent() argument:

<!-- policy-sibling: plugins/cc_research/skills/run/modes/team.md §Phase C -->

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

**If `sandbox_mode = "local"`**: Read `context-<i>.md`, scope files, program constraints. Propose and implement ONE atomic change most likely to improve metric. Change must not break `<guard_cmd>`. Never run `git add`/`git commit` — the lead commits in Phase 4. Write full analysis (reasoning, alternatives considered, Confidence block) to `.experiments/state/<run-id>/ideation-<i>.md` via Write tool. Return ONLY JSON result line:
`{"description":"...","files_modified":[...],"scripts":[],"confidence":0.N}`

**If `sandbox_mode = "docker"`**: Read `context-<i>.md`, scope files, program constraints. Propose ONE atomic change most likely to improve metric. Write full analysis and proposed change description to `.experiments/state/<run-id>/ideation-<i>.md`. Optionally write read-only exploratory scripts (read/profile, do NOT write to project files) to `.experiments/state/<run-id>/scripts/explore-<i>-<slug>.py`. Do NOT modify source files yet — Phase 2b applies actual changes after sandbox validation. Return ONLY JSON result line:
`{"description":"...","files_modified":[],"scripts":["explore-<i>-<slug>.py"],"proposed_changes":"<description of the changes to apply in Phase 2b>","confidence":0.N}`
```

**`arch` and `ml` strategies**: `foundry:solution-architect` and `research:scientist` use the docker (propose-only) prompt variant whatever `sandbox_mode`; `foundry:sw-engineer` implements. For local compute, spawn the engineer with this inline apply prompt; do not load the Docker sidecar:

```text
Read the proposal in `.experiments/state/<run-id>/ideation-<i>.md` (read-only).
Apply exactly that change to source files. Do not propose an alternative.
Scope files (read and modify only these): <scope_files>
Never run `git add`/`git commit`.
Colab compute: the lead measures every change on Colab — never call colab_call.py, never request Colab, never return needs_colab_approval.  ← omit entirely if colab_hw null
Rented compute (`compute: jobs`): the lead measures every change — never call jobs_call.py or jobs-runner.
Write implementation notes to `.experiments/state/<run-id>/apply-<i>.md`.
Return ONLY: {"files_modified":[...]}
```

For Docker, run Phase 2a validation before Phase 2b implementation. Guard rework also goes to the implementing engineer.

Colab runs: ideation, apply, rework and escalation agents never call `colab_call.py` (`modes/colab-setup.md` §Rules) — every prompt they get carries the Colab compute line above; they propose GPU code without prototyping it on the runtime, and the lead measures the committed change in Phase 5.

**Agent selection with Colab compute**:

- if task rooted in a research paper (goal references paper, model architecture from literature, or `--researcher` flag set) → use `research:scientist` to propose and `foundry:sw-engineer` to implement;
- if task is general empirical experiment NOT rooted in a paper → use `foundry:sw-engineer` for experiment implementation (standard agent_strategy mapping still applies; `--colab` alone does not force `research:scientist`).

If Agent tool unavailable (nested subagent context), implement change inline, construct JSON result manually.

#### Phase 2a — Sandbox validate (`sandbox_mode = "docker"` only)

> loads: compute-docker.md
>
> Follow `modes/compute-docker.md` — full Phase 2a and 2b logic for docker sandbox. Skip entire file if `sandbox_mode = "local"`. Cat once, first iteration only — static content stays in context; re-cat only if no longer in context (e.g. after a compaction).

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/run/modes/compute-docker.md"  # timeout: 5000
```

#### Phase 2b — Apply change (`sandbox_mode = "docker"` only)

Skip if `sandbox_mode = "local"` — Phase 2 already applied the change. For `arch` and `ml`, spawn `foundry:sw-engineer` with the apply prompt in `compute-docker.md`; other strategies keep their selected specialist.

#### Phase 2c — Codex co-pilot (`--codex` only)

Follow `modes/codex-copilot.md` — contains full Phase 2c logic, cost-bounded gate, Codex dispatch prompt, outcome handling, and stuck escalation. Cat once, first `--codex` iteration only — static content stays in context; re-cat only if no longer in context (e.g. after a compaction).

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/run/modes/codex-copilot.md"  # timeout: 5000
```

#### Phase 3 — Verify files changed

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r ITER_START_SHA < "${TMPDIR:-/tmp}/research-run-iter-sha-${CSID}" 2>/dev/null || ITER_START_SHA=""
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$ITER_START_SHA" ] && [ -n "$RUN_ID" ] || { echo "! BLOCKED — Phase 3: iteration start SHA or run-id sentinel missing (run the Phase 0 block first)"; exit 1; }
[ "$(git rev-parse HEAD)" = "$ITER_START_SHA" ] || { echo "⚠ agent committed during Phase 2 — folding its commits back into the tree for the Phase 4 experiment commit"; git reset --soft "$ITER_START_SHA"; }  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/check_iteration_scope.py" --state-json ".experiments/state/${RUN_ID}/state.json"  # timeout: 15000 — porcelain change set vs scope_files + metric/guard script files; exit 3 = violation, 1 = unreadable
```

The JSON line's `changed` comes from `git status --porcelain` (tracked edits and created files — `git diff --stat` misses the latter), run artifacts excluded.

- Exit 0, `checked: true`, `changed` empty → no-op: `status: no-op`, skip to Phase 7a — Phase 8 writes the iteration's single record.
- Exit 0 with `checked: false` → print `! BLOCKED — scope unchecked; an existing program file is required` and stop, even if `changed` is empty.
- Exit 0, `checked: true`, `changed` non-empty → these paths are the change set Phase 4 stages.
- Exit 3 → scope violation (path outside `scope_files`, or a file named by `metric_cmd`/`guard_cmd`): run `git restore --staged --worktree -- <tracked changed paths>` to clear both the index and worktree, delete only `untracked` paths the agent reported in `files_modified` (never `git clean`; list any other), `status: scope-violation`, skip to Phase 7a.
- Exit 1 → stop the run — never commit an unchecked change set.

#### Phase 4 — Commit change

Colab compute: run the pending-set block (`modes/colab-setup.md` §Pending iteration) right before this commit.

Stage only the Phase 3 porcelain paths (never `git add -A`; never the agent's `files_modified` alone — it can omit created files). `<N>` is the `iteration=` value the Phase 0 block printed — the revert guard compares the subject against that sentinel and stops with `! BLOCKED` on any other number:

```bash
set -- '<Phase 3 porcelain paths>'
_ITER='<N>'; _DESCRIPTION='<description>'
case "$*|$_ITER|$_DESCRIPTION" in *'<'*'>'*) echo "! BLOCKED — substitute reviewed paths, iteration and description before committing"; exit 1;; esac
git add -- "$@"  # timeout: 3000
git commit -m "experiment(optimize/i${_ITER}): ${_DESCRIPTION}"  # timeout: 90000
```

If pre-commit hooks fail:

- Delegate to `foundry:linting-expert`: provide failing hook output and modified files; ask to fix. Max 2 attempts.
- If still failing after 2 attempts: `git restore --staged` + `git restore` the tracked Phase 3 paths and delete the Phase 3 `untracked` paths the agent reported (never `git clean`) — discard restricted to iteration scope; `status: hook-blocked`, skip to Phase 7a.

Commit fails for any other reason (no hook output — signing, identity, empty index): same cleanup, `status: commit-failed`, skip to Phase 7a. Never run Phases 5–7 on an uncommitted tree — the revert guard only recognises an `experiment(optimize/i<N>):` HEAD.

#### Phase 5 — Verify metric

> loads: phase5-metric.md # also loads: codex-copilot.md, colab-setup.md, compute-docker.md, hypothesis-pipeline.md, report.md, resume.md, team.md
>
> Follow `modes/phase5-metric.md` — metric verification logic for docker, local, and colab sandbox modes. Cat once, first iteration only — static content stays in context; re-cat only if no longer in context (e.g. after a compaction).

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/run/modes/phase5-metric.md"  # timeout: 5000
```

#### Phase 6 — Run guard

**If `sandbox_mode = "docker"`**: run `guard_cmd` through the same wrapper call as Phase 5 (`docker_sandbox_run.py --mode verify --state-json … --kind guard`, which reads `config.guard_cmd` itself: same image, mounts, caps, network and quotas `--cpus 2 --memory 2g --pids-limit 512`; a fresh container, not Phase 5's). Check exit code only — except a wrapper exit 2 whose diagnostic starts `docker_sandbox_run.py: state command`: that is an unreadable `state.json` or a missing or unusable command, not a guard failure — print `! BLOCKED — Phase 6: <diagnostic>`, skip rework and stop.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — Phase 6: run-id sentinel missing"; exit 1; }
IFS= read -r _CFG_NET < "${TMPDIR:-/tmp}/research-run-sandbox-network-${CSID}" 2>/dev/null || _CFG_NET=""
_CFG_NET="${_CFG_NET:-none}"
SANDBOX_NETWORK="${SANDBOX_NETWORK:-$_CFG_NET}" python -I "$PLUGIN_ROOT/bin/docker_sandbox_run.py" --mode verify --state-json ".experiments/state/$RUN_ID/state.json" --kind guard
```

Reload `research-run-guard-timeout-ms-${CSID}` from TMPDIR and use that printed value as Bash tool `timeout: $GUARD_TIMEOUT_MS`; stop if missing. The program's metric timeout does not change the guard budget.

**If `compute = colab`**: the guard job and release, `modes/colab-setup.md` §Batch steps 5–6.

**If `sandbox_mode = "local"`** (not Colab): run `guard_cmd` directly.

Record pass (exit 0) or fail (non-zero).

#### Phase 7 — Evaluate outcome

Top-to-bottom; **first match wins**.

| Condition | Action |
| -- | -- |
| metric improved AND guard fail | Rework: re-spawn the implementing agent with guard failure output (Colab: plus the Phase 2 Colab compute line). Max `GUARD_REWORK_MAX` (2) attempts. Run the rework scope gate below after EVERY attempt, before staging or amending. A passing attempt folds into the iteration commit — `git add -- <checked changed paths>` + `git commit --amend --no-edit` (one `experiment(optimize/i<N>)` commit per iteration, so one revert undoes every attempt) — then re-runs Phases 5–6 and re-enters this table: the kept metric is the post-rework one. If still failing after all rework attempts: revert (`git revert HEAD --no-edit`); diary status = `"reverted"`, decision = `"Guard failed after GUARD_REWORK_MAX rework attempts — reverted"`. |
| metric improved AND gain < `min_delta_pct` AND change > 50 lines | Refresh sentinel; discard: `git revert HEAD --no-edit`. (Line count computed via `CHANGE_LINES` — see note below table.) |
| metric improved AND guard pass | Keep commit. Update `state.json`: `best_metric`, `best_commit` (`metric_repeats` > 1: also `best_metric_sigma`, `best_metric_runs` from the decide line). "Improved" = `new_metric > best_metric` when `direction: higher`; `new_metric < best_metric` when `direction: lower`; with `metric_repeats` > 1, only when the decide block below prints `RUN_METRIC_IMPROVED=1`. |
| no improvement | Refresh sentinel; revert: `git revert HEAD --no-edit`. |

**Rework scope gate** — before spawning each rework, save the current experiment HEAD SHA; never use Phase 0's pre-experiment SHA here:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_REWORK_SHA=$(git rev-parse HEAD) || exit 1  # timeout: 3000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-run-rework-sha-${CSID}" "$_REWORK_SHA" || exit $?
```

After each rework returns, fold only its commits back to the saved experiment SHA and re-run the Phase 3 porcelain scope check before any amend:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — rework: research run-id sentinel missing"; exit 1; }
IFS= read -r REWORK_SHA < "${TMPDIR:-/tmp}/research-run-rework-sha-${CSID}" 2>/dev/null || REWORK_SHA=""
[ -n "$REWORK_SHA" ] || { echo "! BLOCKED — rework: experiment SHA sentinel missing"; exit 1; }
[ "$(git rev-parse HEAD)" = "$REWORK_SHA" ] || git reset --soft "$REWORK_SHA" || exit 1  # timeout: 3000
python -I "$PLUGIN_ROOT/bin/check_iteration_scope.py" --state-json ".experiments/state/${RUN_ID}/state.json"  # timeout: 15000
```

Exit 0 with `checked: true` → stage only the returned changed paths, run the pending-rework block (Colab only), then amend, then re-run Phases 5–6. Exit 3 → clean the rework's tracked changes with `git restore --staged --worktree -- <tracked changed paths>`, delete only agent-reported untracked paths as in Phase 3, then use the Phase 7 double-revert guard to revert the experiment commit; set `status: scope-violation` and skip to Phase 7a. Exit 1 or `checked: false` → stop without amending; never accept an unchecked rework.

**`metric_repeats` > 1 — decide before the table** (and again after every rework's re-measurement). `metric_repeats` = 1 skips this block: one sample against `best_metric`, as above.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
IFS= read -r I < "${TMPDIR:-/tmp}/research-run-iter-${CSID}" 2>/dev/null || I=""
[ -n "$RUN_ID" ] && [ -n "$I" ] || { echo "! BLOCKED — Phase 7: run-id or iteration sentinel missing (run the Phase 0 block first)"; exit 1; }
python -I "$PLUGIN_ROOT/bin/run_metric_stats.py" decide ".experiments/state/$RUN_ID" --iteration "$I"  # timeout: 5000 — gain must beat max(min_delta_pct, 2σΔ); best values come from state.json
```

`RUN_METRIC_IMPROVED=1` → "metric improved" holds and the iteration's metric is the printed `mean`; `=0` → "no improvement". A guard rework re-measures the amended commit with Phase 5's repeated runs (a fresh block of `metric_repeats` runs under the same iteration), then re-runs this block.

**Line count computation** (for "gain < `min_delta_pct` AND change > 50 lines" row): run before evaluating the condition:

```bash
DIFF_SUMMARY=$(git diff --stat HEAD~1..HEAD | tail -1)  # timeout: 3000
INSERTIONS=$(echo "$DIFF_SUMMARY" | grep -oE '[0-9]+ insertion' | grep -oE '[0-9]+' || echo 0)
DELETIONS=$(echo "$DIFF_SUMMARY" | grep -oE '[0-9]+ deletion' | grep -oE '[0-9]+' || echo 0)
CHANGE_LINES=$(( INSERTIONS + DELETIONS ))
echo "CHANGE_LINES=$CHANGE_LINES (insertions=$INSERTIONS deletions=$DELETIONS)"
```

`git revert HEAD --no-edit` — never `git reset --hard` (preserves history, not in deny list).

**Double-revert guard** (ADV-H19) — Phase 7 rework→revert can collide with a partial Phase 5 timeout revert performed in the same iteration. Always check before issuing the revert; `modes/phase5-metric.md` calls the same script for its timeout revert.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r I < "${TMPDIR:-/tmp}/research-run-iter-${CSID}" 2>/dev/null || I=""  # written by Phase 0
python -I "$PLUGIN_ROOT/bin/revert_iteration_commit.py" --iteration "$I" --phase 7  # timeout: 15000 — reverts HEAD only if its subject starts with `experiment(optimize/i${I}):` (revert subjects embed the original, so never a substring match); unset $I → ! BLOCKED, exit 1
```

The guard fires on `metric improved AND guard fail` (after `GUARD_REWORK_MAX` attempts exhausted), `no improvement`, and `gain < min_delta_pct AND change > 50 lines` paths — any path that issues a revert after Phase 5 may have already reverted. Rework amends the iteration commit (table above), so one revert covers every attempt. HEAD carrying another iteration's `experiment(optimize/i<M>):` subject is never skipped: the script prints `! BLOCKED`, reverts nothing and exits 1 — fix the subject, then re-run the guard.

#### Phase 7a — Write diary

After Phase 7 decision, stage one entry for `diary.md`: Write the entry alone to `.experiments/state/<run-id>/diary.md.rec` with the Write tool. Phase 8's flush block appends it — never Read-and-rewrite `diary.md`:

```markdown
## Iteration N — <ISO timestamp>

**Hypothesis**: <agent's description from Phase 2 JSON — the proposed change and expected improvement>

**Outcome**: <metric_key> = <value> (Δ<baseline_delta_pct>% vs baseline) — <kept|reverted|rework|no-op|hook-blocked|commit-failed|scope-violation|sandbox-failed|timeout>

**Decision**: <one sentence: why the outcome was accepted or rejected — e.g. "Metric improved 1.2% with guard passing" or "Reverted: metric regressed by 0.5%" or "Guard failed after 2 rework attempts">

---
```

For `no-op` iterations (no file changes):

```markdown
## Iteration N — <ISO timestamp>

**Hypothesis**: <description> — no files modified

**Outcome**: no-op

**Decision**: Skipped (no changes made)

---
```

#### Phase 8 — Write log

**Phase 8 flush block for logged outcomes** — when `modes/resume.md` step 5 calls for the Phase 8 flush block, run only this block in every compute mode, before any staging. Use the recovery iteration selected there, even when the cursor has already advanced. Require its logged row and empty only an identical surviving staged copy before flushing the remaining records. On failure stop before advancing or reconciling. On success return directly to step 5 for the state advance, team reconciliation and Colab cleanup as applicable.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
IFS= read -r I < "${TMPDIR:-/tmp}/research-run-resume-iter-${CSID}" 2>/dev/null || I=""
[ -n "$_RUN_ID" ] || { echo "! BLOCKED — research run-id sentinel missing; staged iteration records left in place"; exit 1; }
case "$I" in ''|0*|*[!0-9]*) echo "! BLOCKED — Phase 8: recovering iteration missing or malformed"; exit 1;; esac
python -I "$PLUGIN_ROOT/bin/run_iteration_record.py" ".experiments/state/$_RUN_ID/experiments.jsonl" "$I" --logged || { echo "! BLOCKED — Phase 8: inspect logged outcome and staging for iteration $I"; exit 1; }  # timeout: 5000
for _LEDGER in ".experiments/state/$_RUN_ID/experiments.jsonl" ".experiments/state/$_RUN_ID/diary.md" ".experiments/$_RUN_ID/checkpoint.jsonl" ".experiments/$_RUN_ID/journal.md"; do
    python -I "$PLUGIN_ROOT/bin/append_ledger.py" "$_LEDGER" || exit 1  # timeout: 5000
done
```

For a new or unlogged outcome, skip the recovery block above and continue here.

For `arch` and `ml`, take `description` and `confidence` from the proposer's Phase 2 envelope, not the implementing engineer's `files_modified` envelope.

Stage one JSONL record for `experiments.jsonl` (same schema as baseline record in Step R4, plus `ideation_source`; `metric_repeats` > 1: `metric` is the measured mean, plus `"metric_sigma"` and `"metric_runs"` from the decide line): Write that single line to `.experiments/state/<run-id>/experiments.jsonl.rec` with the Write tool:

```json
{
  "iteration": 1,
  "commit": "<sha of experiment commit or revert>",
  "metric": 0.0,
  "delta": 0.0,
  "delta_pct": 0.0,
  "baseline_delta_pct": 0.0,
  "guard": "pass|fail",
  "status": "kept|reverted|rework|no-op|hook-blocked|commit-failed|scope-violation|sandbox-failed|timeout|codex-no-op",
  "description": "<agent description>",
  "agent": "<agent type>",
  "confidence": 0.0,
  "timestamp": "<ISO>",
  "files": [],
  "ideation_source": "claude"
}
```

`ideation_source`: two values, no combined one — `"codex"` when Phase 2c (Codex) changed any path in the committed change set (even on top of Claude's edit), `"claude"` otherwise (`modes/codex-copilot.md` §Phase 2c).

**Delta fields**: read `previous_best_metric` saved in `state.json` by Phase 0; retain that same reference across guard rework. Field definitions and readers:

- `delta = metric - previous_best_metric` in raw metric units, signed without direction normalization (a lower-is-better improvement is negative).
- `delta_pct = 100 * delta / abs(previous_best_metric)` is the signed step percentage.
- `baseline_delta_pct = 100 * (metric - baseline_metric) / abs(baseline_metric)`, where `baseline_metric` is the iteration 0 metric, is the signed percentage versus baseline used in the diary and iteration summary.
- A zero denominator makes that percentage `null`; no usable measurement makes `metric` and all delta fields `null`, never a fabricated zero.
- Iteration 0 sets all deltas to zero by definition.
- Retro's raw step analysis reads `delta`; percentage displays use the explicitly named percentage field.
- For the R6 report, use `baseline_delta_pct` for each history row; best improvement is the best metric's baseline percentage with its sign reversed for `direction: lower`.

Route: Colab compute runs the next four steps in this order — flush block, pending-clear block, `state.json` update, contract block (the pending marker must clear after the flush and before the state advance). Off Colab (`compute` ≠ `colab`) skip all four: the single off-Colab block at the end of this phase flushes, advances `state.json` and writes the contract in one call.

Colab flush block — validate the iteration as below, then flush every staged record for this iteration's `experiments.jsonl`, `diary.md`, and, when their flags are active, `checkpoint.jsonl` and `journal.md`. `append_ledger.py` appends each staged `.rec`, supplies a trailing newline the Write tool may have omitted, and deletes the `.rec`. A ledger with nothing staged is a no-op.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
[ -n "$_RUN_ID" ] || { echo "! BLOCKED — research run-id sentinel missing; staged iteration records left in place"; exit 1; }
IFS= read -r I < "${TMPDIR:-/tmp}/research-run-iter-${CSID}" 2>/dev/null || I=""
case "$I" in ''|0*|*[!0-9]*) echo "! BLOCKED — Phase 8: iteration sentinel missing or malformed; staged iteration records left in place"; exit 1;; esac
python -I "$PLUGIN_ROOT/bin/run_iteration_record.py" ".experiments/state/$_RUN_ID/experiments.jsonl" "$I" || { echo "! BLOCKED — Phase 8: inspect experiment history and staging for iteration $I"; exit 1; }  # timeout: 5000
for _LEDGER in ".experiments/state/$_RUN_ID/experiments.jsonl" ".experiments/state/$_RUN_ID/diary.md" ".experiments/$_RUN_ID/checkpoint.jsonl" ".experiments/$_RUN_ID/journal.md"; do
    python -I "$PLUGIN_ROOT/bin/append_ledger.py" "$_LEDGER" || exit 1  # timeout: 5000
done
```

Colab compute: after this flush succeeds, run the pending-clear block (`modes/colab-setup.md` §Pending iteration). Success needs the record itself. If validation reports `missing staged result` or the flush printed `nothing staged` for `experiments.jsonl` and that ledger has no row for `i`, Write the record to `experiments.jsonl.rec` again and re-run the flush before clearing or advancing anything. Preserve conflicting staging and stop on other errors.

Update `state.json`: `iteration = i`, `status = running` (Colab route only, and only once the `experiments.jsonl` row for `i` exists; off Colab the off-Colab block below does it).

```bash
# compaction contract — overwritten each iteration, always latest state (compaction-contract.md §Lifecycle)
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
_STATE_JSON=".experiments/state/${_RUN_ID}/state.json"
_ITER=$(jq -b -r '.iteration // 0' "$_STATE_JSON" 2>/dev/null || echo "?")
_BEST=$(jq -b -r '.best_metric // "?"' "$_STATE_JSON" 2>/dev/null || echo "?")
_PROG=$(jq -b -r '.program_file // ""' "$_STATE_JSON" 2>/dev/null || echo "")
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel research-run-keep-items "research:run" "iteration-loop (after iter ${_ITER})" ".experiments/${_RUN_ID}" "state-json=${_STATE_JSON}, program=${_PROG}, iter=${_ITER}, best-metric=${_BEST}, cat-once-files=_shared/codemap-context.md + modes/compute-docker.md + modes/codex-copilot.md + modes/phase5-metric.md + modes/colab-setup.md (re-cat after compaction only)" "continue R5 from iter $(( _ITER + 1 )) or proceed to R6 when loop done; Colab compute: first \`state pending get\` (modes/resume.md Colab state block) — PENDING or STOP set → finish recovery in resume.md step 5 order on the standing approval, then down block before ideation" -- calls_ahead=30 "drop=iteration diff, metric and guard output, ideation prompts" || exit $?  # timeout: 5000
```

Off Colab (`compute` ≠ `colab`) — run this block instead of the flush block, the `state.json` update and the contract block above, before the summary and `TaskUpdate`. It flushes with the same loop, then advances `iteration` and `status` through a staged rename (a kill never leaves a truncated `state.json`; `state.json.colab` stays untouched), then writes the same contract. Before the first append it requires a `state.json` whose `iteration` is the number `i - 1`. Ledger iterations must increase strictly and never exceed `i`. Unless `experiments.jsonl` already ends with the record for `i` (a retry after a finished append: only an identical surviving staged copy is emptied, never logged twice), it requires exactly one staged line that parses as the record for `i`, after a ledger line that ends in a newline. A stale sentinel, an emptied state, or a lost, malformed or duplicate record never moves the cursor:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || _RUN_ID=""
[ -n "$_RUN_ID" ] || { echo "! BLOCKED — research run-id sentinel missing; staged iteration records left in place"; exit 1; }
IFS= read -r I < "${TMPDIR:-/tmp}/research-run-iter-${CSID}" 2>/dev/null || I=""
case "$I" in ''|0*|*[!0-9]*) echo "! BLOCKED — Phase 8: iteration sentinel missing or malformed; staged iteration records left in place"; exit 1;; esac
_STATE_JSON=".experiments/state/${_RUN_ID}/state.json"
# sandboxed metric and guard commands can write this directory: never write through a link or pipe left there
for _P in .experiments/state ".experiments/state/$_RUN_ID"; do [ ! -L "$_P" ] || { echo "! BLOCKED — Phase 8: $_P is a link"; exit 1; }; done
for _P in "$_STATE_JSON" ".experiments/state/$_RUN_ID/experiments.jsonl"; do [ ! -L "$_P" ] && { [ ! -e "$_P" ] || [ -f "$_P" ]; } || { echo "! BLOCKED — Phase 8: $_P is a link or not a regular file"; exit 1; }; done
# a number, never a default: a missing, null or false iteration proves nothing about the iteration before $I
jq -b -e -s --argjson i "$I" 'length == 1 and (.[0] | type == "object" and (.iteration | type == "number") and .iteration + 1 == $i)' "$_STATE_JSON" >/dev/null || { echo "! BLOCKED — Phase 8: state.json is unreadable, empty or not at the iteration before $I; staged iteration records left in place"; exit 1; }  # timeout: 5000
_LEDGER=".experiments/state/$_RUN_ID/experiments.jsonl"
# append_ledger.py exits 0 with nothing staged and appends every staged line: exactly one valid record, after a complete last line
[ ! -s "$_LEDGER" ] || [ "$(tail -c 1 "$_LEDGER" | wc -l)" -eq 1 ] || { echo "! BLOCKED — Phase 8: experiments.jsonl does not end with a newline; repair its last line, then re-run this block"; exit 1; }
# one outcome per iteration: a retry after a finished append empties the surviving staged copy, never logs $I twice
python -I "$PLUGIN_ROOT/bin/run_iteration_record.py" "$_LEDGER" "$I" || { echo "! BLOCKED — Phase 8: no one-line experiments.jsonl record for iteration $I or conflicting ledger data; inspect staging before retry"; exit 1; }  # timeout: 5000
for _LEDGER in ".experiments/state/$_RUN_ID/experiments.jsonl" ".experiments/state/$_RUN_ID/diary.md" ".experiments/$_RUN_ID/checkpoint.jsonl" ".experiments/$_RUN_ID/journal.md"; do
    python -I "$PLUGIN_ROOT/bin/append_ledger.py" "$_LEDGER" || exit 1  # timeout: 5000
    if [ "$_LEDGER" = ".experiments/state/$_RUN_ID/experiments.jsonl" ]; then
        tail -n 1 "$_LEDGER" | jq -b -e -s --argjson i "$I" 'length == 1 and .[0].iteration == $i' >/dev/null || { echo "! BLOCKED — Phase 8: iteration $I missing after flush"; exit 1; }  # timeout: 5000
    fi
done
_STAGED=$(jq -b -e --argjson i "$I" '.iteration = $i | .status = "running"' "$_STATE_JSON") || exit 1  # timeout: 5000
printf '%s\n' "$_STAGED" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_STATE_JSON.p8" - || exit $?
python -I -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$_STATE_JSON.p8" "$_STATE_JSON" || exit 1
_ITER=$(jq -b -r '.iteration // 0' "$_STATE_JSON" 2>/dev/null || echo "?")
_BEST=$(jq -b -r '.best_metric // "?"' "$_STATE_JSON" 2>/dev/null || echo "?")
_PROG=$(jq -b -r '.program_file // ""' "$_STATE_JSON" 2>/dev/null || echo "")
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel research-run-keep-items "research:run" "iteration-loop (after iter ${_ITER})" ".experiments/${_RUN_ID}" "state-json=${_STATE_JSON}, program=${_PROG}, iter=${_ITER}, best-metric=${_BEST}, cat-once-files=_shared/codemap-context.md + modes/compute-docker.md + modes/codex-copilot.md + modes/phase5-metric.md + modes/colab-setup.md (re-cat after compaction only)" "continue R5 from iter $(( _ITER + 1 )) or proceed to R6 when loop done" -- calls_ahead=30 "drop=iteration diff, metric and guard output, ideation prompts" || exit $?  # timeout: 5000
```

A failed contract write (either route) exits non-zero before the compaction gate, with the iteration already logged and `state.json` already advanced: do not compact, fix the path the helper names, then run only the contract block above. Never re-run the off-Colab block for that; it refuses an iteration `state.json` already counts.

On either route, emit success and update R5 only after the flush and state advance succeed.

Print iteration summary:

```text
[✓ Iter N/max — <kept|reverted|no-op|...> · metric=<value> (Δ<baseline_delta_pct>% vs baseline) · agent=<agent_type>]
```

TaskUpdate R5 subject: `R5: Iter N/max — last: <status>, best: <best_metric>`

After the summary and R5 update on either route, run the compaction gate:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/compaction_boundary.py"  # timeout: 60000 — prints the Boundary step, then the foundry gate decision; follow it
```

#### Phase 9 — Progress checks

- **Summary every SUMMARY_INTERVAL iterations**: print compact table (iteration, metric, delta, status) for last N iterations.
- **Stuck detection**: if last `STUCK_THRESHOLD` entries all have `status: reverted|no-op|hook-blocked|commit-failed|scope-violation|sandbox-failed|timeout|codex-no-op`, trigger escalation (see `<constants>`). Log escalation action.
- **Diminishing returns**: if last `DIMINISHING_RETURNS_WINDOW` kept entries each have `abs(delta_pct) < 0.5`, warn and suggest stopping. Undefined percentages (`null`) do not qualify. No auto-stop — user decides.
- **Early stop**: if `target` set, compare only the kept `best_metric` from `state.json`: `direction: higher` → `best_metric >= target`; `direction: lower` → `best_metric <= target`. A rejected measurement crossing target never qualifies. Mark `state.json` `status: goal-achieved` and proceed to R6.
- **Context compaction** (every SUMMARY_INTERVAL): write full iteration summary to `.experiments/state/<run-id>/progress-<i>.md`, discard verbose per-iteration details from working memory. Retain only: current metric, iteration count, JSONL path, `best_commit`. Full history recoverable from `experiments.jsonl` and `ideation-<i>.md`.

### Step R6: Results report

`--team`: if Phase D (`modes/team.md`) already wrote the report, skip the report path, write and `modes/report.md` below; run the `state.json` status update and the wrap-up. If R5 ended before Phase D (including a stuck stop), write the report here before the status update and wrap-up.

Pre-compute the report path before writing — branch is for report paths only; anti-overwrite appends a counter suffix (`-2.md`, `-3.md`, …) when the file exists:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
printf 'OUT='; python -I "$PLUGIN_ROOT/bin/resolve-anti-overwrite-path.py" .reports/research run --branch-date --mkdir  # timeout: 5000
```

Colab compute (`flags.compute`) → apply `modes/colab-setup.md` Batch step 6 before writing. Report the final `RELEASE=`, unproven candidates with their stop commands and how to check, per §Report.

Write full report to the printed `OUT` via Write tool. Do not print to terminal.

Follow `modes/report.md`:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CLAUDE_SKILL_DIR < "${TMPDIR:-/tmp}/research-run-skill-dir-${CSID}" 2>/dev/null || CLAUDE_SKILL_DIR=""
cat "$CLAUDE_SKILL_DIR/modes/report.md"  # timeout: 5000
```

`state.json`: preserve `status = goal-achieved` if already set; otherwise set `status = completed`. Preserve any `stop_reason`, including `stuck`. In this terminal update, record the UTC completion time in `completed_at` as an ISO 8601 timestamp ending in `Z`. Preserve the original value if repeating the finalization step.

**Wrap-up — always, before R7** (R7 may be skipped; this must not be):

Print next-step suggestions as plain text — do NOT call `AskUserQuestion`: both `/research:retro` and `/research:verify` ship `disable-model-invocation: true`, so neither is dispatchable this turn.

```text
Next: /research:retro <run-id>       — post-run retrospective analysis
```

Only when the program or goal names a paper, also print `Next: /research:verify <paper> — verify implementation matches paper claims`, substituting that paper.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --clear || exit $?  # clear contract — campaign complete (compaction-contract.md §Lifecycle)  # timeout: 5000
```

### Step R7: Codex delegation (optional)

Skip R7 if `CODEX_DELEGATION_AVAILABLE=false` (warning already printed at R2 — no further action needed). After a compaction that value may be gone from context: the block below prints it again from the R2 sentinel.

Skip R7 also when Phase 2c stored a Codex quota stop this run (`modes/codex-copilot.md` outcomes): run the block below and skip on `CODEX_BLOCKED=true`, printing `ℹ R7 skipped — Codex quota exhausted earlier in this run (codex-blocked:quota)`. No co-pilot state file (run without `--codex`) reads not blocked.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
IFS= read -r _CODEX_DELEGATION < "${TMPDIR:-/tmp}/research-run-codex-delegation-${CSID}" 2>/dev/null || _CODEX_DELEGATION="unknown"
echo "CODEX_DELEGATION_AVAILABLE=$_CODEX_DELEGATION"
python -I "$PLUGIN_ROOT/bin/codex_state.py" read --state ".experiments/state/${RUN_ID}/codex-state"  # timeout: 5000 — CODEX_BLOCKED=true → skip R7; missing file reads not blocked
```

Read `baseline_commit` from `state.json.baseline_commit` (R4); for older runs without it, use the `commit` of iteration 0 in `experiments.jsonl`. Missing both sources → report `! BLOCKED — baseline commit unavailable` and skip R7. Inspect applied changes (`git diff <baseline_commit>...<best_commit> --stat`), identify tasks Codex can complete (comments on non-obvious changes, docstrings for modified functions, test coverage).

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RESEARCH_SHARED < "${TMPDIR:-/tmp}/research-shared-${CSID}" 2>/dev/null || _RESEARCH_SHARED=""  # warm read (Check 41) — bash state lost between Bash() calls
cat "$_RESEARCH_SHARED/codex-delegation.md"  # timeout: 5000
```

Apply criteria loaded above.

A delegation call that ends on a harness-classified quota stop — `incident` non-null and that incident file's `fault` equal to `quota-exhausted`, never verdict text — ends R7:

1. First persist it with the block below (compaction or re-entry then skips at the R7 pre-check above).
2. Then dispatch no further delegation task this run.
3. List the remaining tasks as not delegated (`codex-blocked:quota`).

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
python -I "$PLUGIN_ROOT/bin/codex_state.py" bump --state ".experiments/state/${RUN_ID}/codex-state" --outcome blocked  # timeout: 5000 — creates the file when absent (no co-pilot this run); stores codex_blocked; prints CODEX_BLOCKED=true
```

## Resume Mode

> loads: resume.md
>
> Follow and execute `modes/resume.md`.

**Read this request's flags** first, on every resume: the host substitutes this request's own arguments here, never inside `modes/resume.md`, so this block records whether the user typed `--codex` (the lift block there reads that record), persists `--keep` items for Phase 8 and resolves `--codemap` / `--no-codemap`. It prints the codemap mode. If strict `--codemap` fails, the block lists Colab orphans before exiting 1. Show every orphan and candidate with its `stop=` command, and every pending intent with its check command. If the check fails or prints `REGISTRY_SKIPPED=`, show its output and report that release could not be verified. On success the block ends by printing `modes/resume.md`, so follow it from that output; a strict-`--codemap` failure exits before the print and nothing is loaded:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/codex_state.py" arm -- "$ARGUMENTS" || exit $?  # timeout: 5000 — typed --codex arms this session's lift record (create-only); none clears it
python -I "$PLUGIN_ROOT/bin/extract-keep-flag.py" research-run "$ARGUMENTS"  # timeout: 5000 — keep-items sentinel for Phase 8
python -I "$PLUGIN_ROOT/bin/codemap-flag.py" research-run "$ARGUMENTS" || {
    python -I "$PLUGIN_ROOT/bin/colab_call.py" orphans || echo "! Colab orphan check failed; release not verified"  # timeout: 600000
    exit 1
}
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/run/modes/resume.md"  # timeout: 5000
```

## Mode: colab

> loads: colab-setup.md
>
> Load for R2's Colab route and for recovering a stored Colab route. Follow `modes/colab-setup.md`. Cat once; re-cat only after a compaction.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/run/modes/colab-setup.md"  # timeout: 5000
```

</workflow>

<notes>

- **Commit before verify** — enables clean `git revert HEAD` if metric doesn't improve. Never verify before committing.
- **`git revert` over `git reset --hard`** — preserves experiment history, not in deny list.
- **Never `git add -A`** — always stage specific files returned by agent JSON.
- **Never `--no-verify`** — if pre-commit hook blocks, delegate to `foundry:linting-expert` and fix.
- **Guard ≠ Verify** — guard checks regressions (tests, lint); verify checks target metric. Both must pass to keep commit.
- **Single-sample keep rule by default** — `metric_repeats` 1 compares one Phase 5 sample with `best_metric` and keeps any measured gain:
  - right for a deterministic metric (coverage, line counts, fixed-seed eval);
  - wrong for timing, throughput or stochastic training, where noise alone produces "gains" and the `perf` fallback strategy lands. For those set `metric_repeats` ≥ 3: Phase 7 then keeps only gains beyond `max(min_delta_pct, 2σΔ)`, the noise model `/research:fortify` uses, at `metric_repeats`× metric cost.
  - Default stays 1 (fortify's own `--runs` defaults to 3) so deterministic campaigns and the Colab time budget pay nothing extra.
- **metric_cmd must exit 0 and print a finite float** — apply the same rule in R2, single-sample and repeated Phase 5 measurements, judge and fortify. A non-zero metric exit is a failed measurement even when stdout contains a number; distinguish Docker wrapper rejection using its diagnostic (R2 check 3). Piping metric output through grep/awk/tr is acceptable for local shell execution only when failures propagate (for example `set -o pipefail`). Docker verify accepts a single command without shell metacharacters; use a script entry point for parsing or pipelines.
- **Guard/metric scripts protected** — ideation agent must not modify files referenced in `guard_cmd`/`metric_cmd`; exclude them from `scope_files`. Enforced in Phase 3 and after every guard rework by `check_iteration_scope.py`; a missing program file stops the run. New test files may be created within `scope_files` for coverage-improvement campaigns.
- **JSONL over TSV** — richer structured fields, `jq`-parseable, no delimiter ambiguity; query with `jq -c 'select(.status == "kept")' experiments.jsonl`.
- **State persistence enables resume** — if loop crashes/times out, `resume` picks up exactly where it stopped.
- **Safety break**: hard cap = 50 iterations (values above 50 in program.md clamped to 50 with a warning); default 20 when max_iterations unset in program.md; skill never exceeds MAX_ITERATIONS.
- **Unbounded cross-skill chain**: `run` → `/research:retro` → `/research:run --hypothesis` / `/research:fortify` → re-run `/research:run` has no campaign-level iteration cap (unlike `sweep`'s `MAX_REFINE = 3` or `run`'s own `MAX_ITERATIONS`). Human-gated each hop — cannot spin autonomously. No counter by design — would need `retro` to write `.experiments/state/`, breaking its read-only invariant.
- **Explicit flags = hard requirements**: all flags (`--colab`, `--compute=docker`, `--codex`, `--researcher`, `--architect`) must be available at R2. If unavailable, stop — never silently degrade. Only the automatic `accelerator` route falls back: off, declined, unavailable, or refused by preflight on a fresh run, it runs locally with one warning naming `accelerator: none` and `--compute=local`.
- R7 Codex delegation needs no other plugin — `codex-delegation.md` ships in this plugin's own `skills/_shared/` and resolves via `bin/resolve_shared.py`. R7 is silently skipped only if that file is missing (broken install).
- **Dry-run / walkthrough requests** (trace steps, execute nothing): report only what the step contract decides. That means R1 parse results and printed warnings, R2 blocking checks with their stop messages, R3 resolved agent and reason, `state.json` fields, and the Phase 7 row matched by any outcome the request supplies. Trace only the steps the request names; never simulate phases or iterations it excludes. Advice outside the contract (measurement tuning, cost caps, environment drift, leftover state) → at most one trailing `Suggestions:` line, never in the findings list.
- **Confidence on traced outcomes** (walkthrough/report contexts only): parse, routing, precondition and Phase 7 outcomes follow deterministically from the step text. Deduct only for inputs the request leaves unknown, such as unrun command output or unread file contents. Exact warning wording that the skill does not fix is `(-0.00)`, not a gap.

</notes>
