---
name: judge
description: Research-supervisor review of program.md — validates experimental methodology (hypothesis clarity, measurement validity, control adequacy, scope, strategy fit), emits APPROVED / NEEDS-REVISION / BLOCKED verdict before expensive run loop.
argument-hint: '[<program.md>] [--skip-validation] [--keep "<items>"]'
effort: medium
allowed-tools: Read, Write, Bash, Glob, Agent, Skill, TaskCreate, TaskUpdate, AskUserQuestion
disable-model-invocation: true
---

<objective>

Research-supervisor review of `program.md` — validates experimental methodology, emits APPROVED / NEEDS-REVISION / BLOCKED verdict before expensive run loop. Review writes only its own run dir and report; J4 executes the program's metric/guard commands only after explicit approval, through the declared compute route, with snapshots of Git-visible dirty paths and prior experiment state and drift reporting.

NOT for: running experiments (use `/research:run`); designing hypotheses (use `research:scientist` agent); config quality (`/foundry:audit` (requires `foundry` plugin)). </objective>

<compaction>

- Key boundary: end of J3 — methodology and scientific review agents complete, output files written; before J4 validation and J6 verdict.
- Preserve: RUN_DIR (TMPDIR key), PROGRAM_PATH (TMPDIR key), methodology.md path, scientific-review.md path, SKIP_VALIDATION flag, BRANCH, J3 transcript RUN_DIR, PROGRAM_PATH, PROGRAM_SHA256 and SPAWN_ARCHITECT, per-dimension timeouts and file and envelope ratings and Goodhart values.
- Clear at J1 start (stale prior run) and at end of J6 after terminal summary printed.

</compaction>

<workflow>

<!-- Agent resolution: see _RESEARCH_SHARED/agent-resolution.md -->

## Agent Resolution

**Agent resolution**: load and follow the protocol below. Agent this skill dispatches: `research:scientist` (same plugin — always present while this skill runs, so no fallback row).

```bash
# loads: compaction-contract.md
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared --emit agent-resolution.md || exit 1  # timeout: 5000 — cold resolve; every later site reads the research-shared sentinel refreshed at J1 or by sweep
```

## Judge Mode (Steps J1–J6)

**Task tracking**: create tasks for J1, J2, J3, J4, J5a, J5b, J6 at start, all in the same response as the first real tool call. Every later `TaskUpdate` rides with the next real tool call — never a bookkeeping-only turn; the one standalone call is a `completed` right before a long report. (J5a = Codex adversarial review; J5b = resolve rating source.)

## Step J1: Locate and parse program.md

**Flag parsing** (first):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_SWEEP_TOKEN='<active-sweep-token>'
case "$_SWEEP_TOKEN" in '<'*) _SWEEP_TOKEN="";; esac
IFS= read -r _ACTIVE_SWEEP < "${TMPDIR:-/tmp}/sweep-active-token-${CSID}" 2>/dev/null || _ACTIVE_SWEEP=""
_INL=""; [ -n "$_SWEEP_TOKEN" ] && [ "$_SWEEP_TOKEN" = "$_ACTIVE_SWEEP" ] && _INL=--inlined
TMPDIR="${TMPDIR:-/tmp}"
if [ -x /usr/bin/cygpath ]; then TMPDIR=$(/usr/bin/cygpath -m "$TMPDIR") || exit $?; fi
export TMPDIR
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared >/dev/null || exit 1  # timeout: 5000 — a restart after J4 must discard any redirected prompt directory
python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py" --flags skip-validation --keep-state judge $_INL -- "$ARGUMENTS" >/dev/null || exit 1  # timeout: 5000 — unchecked failure would reuse an earlier judge's flags; no eval; judge-{skip-validation,clean-args,keep-items}-${CSID} (J3 note block reads skip-validation in a fresh shell), clears a stale contract (not when --inlined)
IFS= read -r SKIP_VALIDATION < "${TMPDIR:-/tmp}/judge-skip-validation-${CSID}" 2>/dev/null || SKIP_VALIDATION=false
IFS= read -r ARGUMENTS < "${TMPDIR:-/tmp}/judge-clean-args-${CSID}" 2>/dev/null || ARGUMENTS=""
echo "SKIP_VALIDATION=${SKIP_VALIDATION:-false}"
# loads: unsupported-flag-protocol.md
IFS= read -r _RESEARCH_SHARED < "${TMPDIR:-/tmp}/research-shared-${CSID}" 2>/dev/null || _RESEARCH_SHARED=""  # warm read (Check 41)
cat "$_RESEARCH_SHARED/unsupported-flag-protocol.md"
```

**Unsupported flag check**: the block above also prints the unsupported-flag protocol — load and follow it. Supported flags for this skill: `--skip-validation`, `--keep`.

**Input resolution** (priority order):

1. Explicit argument: `/research:judge path/to/plan.md`
2. Auto-detect: `program.md` at project root
3. Latest state: scan `.experiments/state/*/state.json` for most recent with `status: running` and non-null `program_file` field
4. If nothing found: stop with error:
   ```text
   No program.md found. Run /research:plan <goal> first, or provide a path: /research:judge <path.md>
   ```

**Schema gate** — before parsing, count matching `## <Section>` headings against the known schema set (`Goal`, `Metric`, `Guard`, `Config`, `Notes`). Zero matches = located file doesn't parse as program.md (e.g. input resolution located an unrelated document) — stop immediately with the same "nothing found" error shown in step 4 above; do NOT proceed to J2's C1–C13 checklist. Distinct from step 4 (file not locatable at all): this fires when a file IS located but content doesn't match expected schema.

> 1-2 matching headings is a partial match, not a gap here — deferred to J2's C1-C4 criticals (missing Goal / Metric.command / Metric.direction / Guard.command → BLOCKED). A non-program file is reported as a flawed program, by design, not treated as unparsable input.

**Persist program path** — once the schema gate passes, substitute the resolved program.md path into the block below. It aborts when the path is left unsubstituted or is not a file; J3 and J5a re-hydrate it (fresh shell per call):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
PROGRAM_FILE="<resolved program.md path>"
case "$PROGRAM_FILE" in *'<'*'>'*|"") echo "! BLOCKED — program path not substituted in J1"; exit 1;; esac
[ -f "$PROGRAM_FILE" ] || { echo "! BLOCKED — program file not found: $PROGRAM_FILE"; exit 1; }
printf '%s\n' "$PROGRAM_FILE" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/judge-program-file-${CSID}" - || exit $?  # J3 pre-spawn block reads it back
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/judge-compute-${CSID}.json" || exit $?  # reset: an earlier judge run in this session left a Config; J2 reads this empty file, then Writes the new Config over it
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/judge-compute-${CSID}.check" || exit $?  # reset: an empty verdict stops J4 until J2 writes a fresh one
echo "COMPUTE_INPUT=${TMPDIR:-/tmp}/judge-compute-${CSID}.json"  # J2 writes the parsed Config here
```

**Parsing** — find `## <Section>` headings in program.md, extract first fenced code block per section, parse as `key: value` lines, warn on unrecognized keys. `--skip-validation`, `colab_hw`, `accelerator` and the Colab keys (`colab_auto`, `colab_wait_minutes`, `colab_setup`, `colab_setup_timeout_sec`, `colab_env_file`, `colab_keep_runtime`, `colab_max_units`, `colab_max_runtime_minutes`) judge-specific, extracted independently.

**No placeholder substitution** — `metric_cmd` and `guard_cmd` are validated exactly as written: run executes them literally (R1 resolves no `{field_name}` tokens), so substituting here would approve a command run never executes. A `{field_name}` token naming a `## Config` field is flagged at J2. No `clarification_prompt` in judge.

Extract `<program_title>` from `# Program: <title>` line for reports (fallback `# Campaign: <title>` for legacy files).

## Step J2: Completeness audit

Check C1–C13 plus C2b, C6b and C9b (16 items total). Produce findings list with severity. Each finding has: `id`, `check`, `status` (pass/fail/warn), `severity`, `detail`. **Unverified-check rule**: a `warn` emitted only because a check could not be verified (C6 with filesystem unavailable and no non-existence signal word) is not a finding — keep it out of the findings list, the Completeness Audit table, the severity counts and Required Changes; record it in both J6 `Unverified checks:` fields (full report and terminal summary) instead.

**Config admission** — always run this check in J2, including with `--skip-validation`. Read the absolute path J1 printed as `COMPUTE_INPUT=` (J1 left it empty, and the Write tool refuses an existing file that was not read), then write the parsed program Config there with the Write tool, as `{"config":{...}}`, preserving supplied values as JSON data, including unrecognized text, and omitting absent keys. Run the fixed block once. Keep its diagnostics for C10/C11 and continue the audit on exit 1. Treat a missing verdict as a blocked audit.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
INPUT="${TMPDIR:-/tmp}/judge-compute-${CSID}.json"
CHECK="${INPUT%.json}.check"
CHECK_OUT=$(python -I "$PLUGIN_ROOT/bin/colab_call.py" check-config "$INPUT");  # timeout: 5000
CHECK_RC=$?
# A crash may leave empty or partial stdout. Only a successful check can admit compute.
if [ "$CHECK_RC" -ne 0 ]; then
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CHECK" || exit $?
    printf '%s\n' "$CHECK_OUT"
    exit "$CHECK_RC"
fi
printf '%s\n' "$CHECK_OUT" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CHECK" - || exit $?
printf '%s\n' "$CHECK_OUT"
exit "$CHECK_RC"
```

| ID | Check | Severity if failing | Description |
| -- | -- | -- | -- |
| C1 | `## Goal` present and non-empty | critical | Campaign cannot run without a goal |
| C2 | `## Metric` has `command` field | critical | No metric = no feedback loop |
| C3 | `## Metric` has `direction` field (higher/lower) | critical | Cannot decide keep/revert without direction |
| C4 | `## Guard` has `command` field | critical | Without guard, regressions go undetected. Note: a command field containing only `echo 0`, `true`, or `exit 0` is equivalent to no guard (always exits 0 regardless of test state) — flag as critical with detail "guard command is a no-op; add real regression detection". |
| C5 | `scope_files` present in `## Config` | high | Without scope, ideation agent modifies arbitrary files |
| C6 | Each `scope_files` path exists on disk (glob match) | high | Non-matching patterns = ideation agent has nothing to work with. If filesystem unavailable, flag `warn` unless path name signals non-existence (e.g., `nonexistent`, `placeholder`, `todo`, `legacy_v1`, `deprecated`, `old`, `removed`). |
| C7 | `target` set in `## Metric` | medium | Without target, campaign runs to max_iterations — may waste compute |
| C8 | `max_iterations` in bounds (1–50) | medium | Missing defaults to 20 (acceptable); >50 violates SKILL.md constants. Additionally: if value is within bounds but >20 AND combined with risk factors (C4 fails / guard empty, OR C6 fails / scope non-existent), add a separate `low` finding: "max_iterations=N is elevated; with no functioning guard/scope, runaway iterations amplify risk — consider reducing to ≤15 until guard/scope is fixed" |
| C9 | `agent_strategy` is valid (`auto`/`perf`/`code`/`ml`/`arch`) | medium | Invalid value silently falls back to `auto` |
| C9b | `## Config` `metric_repeats` (integer 1–10) and `min_delta_pct` (number ≥ 0) valid when present; advisory when `agent_strategy` is literally `perf` or `ml` and `metric_repeats` is absent or 1 | low | Invalid value: run warns and uses the default (1 / 0.1). Advisory detail: `"single-sample keep rule — run keeps any measured gain; a timing or stochastic metric needs metric_repeats ≥ 3 (metric cost × metric_repeats)"`. Repeats are an opt-in cost the user decides, so the advisory is listed under findings, never under Required Changes. |
| C10 | Config limits and Colab options | critical for `CONFIG_ERROR=`, low for `CONFIG_WARNING=` | Use J2's diagnostics for all keys outside C11. No applicable diagnostic means pass. A warning disables automatic Colab. |
| C11 | Compute admission for `compute`, `accelerator` and `colab_hw` | critical for `CONFIG_ERROR=` | Use J2's diagnostics for these three keys. No applicable diagnostic means pass. |
| C12 | `## Notes` section present | low | Notes optional but improve ideation quality |
| C13 | No `scope_files` entry covers an evaluator file — an existing *file* named by the `## Metric`/`## Guard` command (directories such as `tests/` are not evaluators) | high | run Phase 3 flags any iteration touching an evaluator file as `scope-violation`, so overlapping scope lets the agent edit the evaluator and wastes iterations; narrow `scope_files` to omit it. If the command names no resolvable file, `pass` |

**Scope adequacy sub-rule (C6b)** — after C6 passes, assess whether `scope_files` is *sufficient* for stated goal. If goal type implies known bottleneck locations outside declared scope, add `medium` finding:

- Test-speed goal + scope limited to `tests/` only → flag: "conftest.py, fixtures, and test infrastructure outside tests/ are common levers for test runtime; scope may be too narrow"
- Throughput/latency goal + scope limited to single-layer path (e.g., `src/serving/`) → flag: "serving bottlenecks often span middleware, connection pooling, or database layers outside declared scope"
- Any goal where the stated scope excludes a widely-known dependency class → emit medium finding with location `## Config / scope_files`, suggested broader pattern as fix

Distinct from C6 (path existence) — C6b fires even when path exists but is likely insufficient.

**Severity summary**: count findings per severity. Any critical finding = verdict cannot be APPROVED. **Enumeration rule**: check ALL items (C1–C13 plus C2b, C6b and C9b) before stopping — don't short-circuit after first critical issue. program.md can have multiple independent flaws across severity levels; Required Changes section must list all, not just verdict-determining one — except the C9b advisory (see its row).

**Placeholder token check (C2, C4 sub-rule)** — after confirming `command` present in `## Metric` (C2) and `## Guard` (C4), scan each command for `{...}` tokens. A token naming a `## Config` field = `high` finding: run executes commands literally and never substitutes it — inline the value in program.md. Other braces (shell `${VAR}`, brace expansion, awk/jq bodies) are not tokens.

**Goodhart's Law check (C2b)** — after confirming metric `command` present (C2 passes), assess whether command operationalizes stated `## Goal` or measures proxy. If metric could improve while actual goal NOT achieved, add `critical` finding:

- metric measures test pass rate but goal is latency reduction → critical: "metric is a correctness proxy, not a latency measure"
- metric measures lint error count but goal is bug density reduction → critical: "pylint score is a gameable proxy; agent can suppress warnings without improving actual quality"
- metric measures a format/style score but goal is functional improvement → critical: "metric does not operationalize the stated goal"

Goodhart findings are `critical` (not just methodology notes) — broken metric invalidates entire feedback loop, equivalent impact to C2 (missing command).

**Command feasibility**: J2 validates command fields statically (presence, format). Executability deferred to J4. If `$SKIP_VALIDATION` is `true`, J4 skipped, commands unverified — report as "validation skipped — commands unverified."

## Step J3: Methodology review

The J3 pre-spawn block pre-computes the run dir, program path, validation note and complexity gate, then prints the prompt templates — no decision sits between them, so they ride one call:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
RUN_DIR=$(python -I "$PLUGIN_ROOT/bin/make_run_dir.py" "judge" ".experiments" 2>/dev/null)  # timeout: 5000
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — make_run_dir.py returned empty; check research plugin install"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/judge-run-dir-${CSID}" "$RUN_DIR" || exit $?  # persist for J3 block (Check 41)
IFS= read -r PROGRAM_FILE < "${TMPDIR:-/tmp}/judge-program-file-${CSID}" 2>/dev/null || PROGRAM_FILE="";  # J1 persist block (fresh shell per call)
[ -n "$PROGRAM_FILE" ] || { echo "! BLOCKED — judge-program-file sentinel missing; run the J1 persist-program-path block first"; exit 1; }
PROGRAM_PATH=$(realpath "$PROGRAM_FILE") || { echo "! BLOCKED — cannot resolve absolute program path"; exit 1; }
printf '%s\n' "$PROGRAM_PATH" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/judge-program-path-${CSID}" - || exit $?  # persist for J3 gate and J5a gate (Check 41)
PROGRAM_SHA256=$(python -I "$PLUGIN_ROOT/bin/find_judge_verdict.py" --hash-program "$PROGRAM_PATH") || exit 1  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RUN_DIR/program.sha256" "$PROGRAM_SHA256" || exit $?
printf 'PROGRAM_PATH=%s RUN_DIR=%s PROGRAM_SHA256=%s\n' "$PROGRAM_PATH" "$RUN_DIR" "$PROGRAM_SHA256"  # values must reach the transcript: prose substitutes them into prompts and paths; J5a and J6 compare against this printed digest, which no J4 command can rewrite
IFS= read -r SKIP_VALIDATION < "${TMPDIR:-/tmp}/judge-skip-validation-${CSID}" 2>/dev/null || SKIP_VALIDATION="false"
if [ "${SKIP_VALIDATION:-false}" = "true" ]; then
    SKIP_VALIDATION_NOTE="Local validation skipped via --skip-validation — do NOT assess executability of metric_cmd/guard_cmd; note this limitation in your review."
else
    SKIP_VALIDATION_NOTE="Local validation will run after this review (J4)."
fi
echo "SKIP_VALIDATION_NOTE: $SKIP_VALIDATION_NOTE"
SPAWN_ARCHITECT=$(python -I "$PLUGIN_ROOT/bin/detect-complexity.py" "$PROGRAM_PATH")  # timeout: 5000
case "$SPAWN_ARCHITECT" in true|false) ;; *) SPAWN_ARCHITECT=true;; esac  # fail closed: any other output runs the full review
echo "SPAWN_ARCHITECT=$SPAWN_ARCHITECT"  # J4 runs program commands, which could rewrite a temp file; J5a recomputes only the Codex gate
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RUN_DIR/review-dispatch" "$SPAWN_ARCHITECT" || exit $?
IFS= read -r _RESEARCH_SHARED < "${TMPDIR:-/tmp}/research-shared-${CSID}" 2>/dev/null || _RESEARCH_SHARED="";  # warm read (Check 41)
cat "$_RESEARCH_SHARED/judge-j3-prompts.md"
```

**Complexity gate** (`SPAWN_ARCHITECT` above) — mirrors P-P2b; skips the architect for narrow single-scope experiments (saves a full opus pass). `SKIP_VALIDATION_NOTE` goes into the prompt. J5a recomputes the gate after J4; its value decides only the Codex pass.

**Spawn note**: follow `agent-resolution.md` §Agent waits — no polling for every J3 spawn, including its arm block, `agent-watch-<batch>.tsv` deadline write (900 seconds for this batch), end-turn status and check-on-notification protocol. On completion notification, check that agent's output file; if missing/empty mark it timed out (⏱). See J3 post-call checks below.

Dispatch — scientist dimension always; architect dimension only when the complexity gate fires. When BOTH dimensions are active, J3 is ONE merged spawn covering both (two opus spawns for a single-file review pay 2× ~120,851 tok fixed overhead for a workload far under the §Agent budget breakeven below); when only the scientist dimension is active, it's a single scientist spawn as before. Per-dimension output files and Confidence blocks are unchanged either way.

> Merge is competence-safe: J3_ARCH_PROMPT is a self-contained research-supervisor checklist (7 dimensions, explicit pass/fail criteria) — not a request for a second agent's own domain judgment. Independent Goodhart coverage still comes from J2 C2b, not from a second spawn.

When `SPAWN_ARCHITECT=false`: skip architect spawn; J5b precedence step 0 sets `methodology_rating="sound"` (scientist review still covers scientific rigor); record `architect: skipped (narrow scope)` in J6 summary.

<!-- policy-sibling: plugins/cc_research/skills/fortify/SKILL.md, plugins/cc_research/skills/verify/SKILL.md, plugins/cc_research/skills/plan/SKILL.md, plugins/cc_research/skills/topic/SKILL.md, plugins/cc_research/skills/retro/SKILL.md, plugins/cc_research/skills/topic/modes/plan.md, plugins/cc_research/skills/topic/modes/team.md — Agent-budget spawn-envelope rule restated in each; keep in sync (plugins/CLAUDE.md §Policy Duplication Marker). -->

> **Agent budget** — every spawn prompt must require an envelope even on exhaustion — `partial: true` plus what was finished.

Reviews are static: do not execute program commands or repository hooks; execution is reserved for J4 after user approval.

When `SPAWN_ARCHITECT=true`: spawn ONE merged reviewer via `Agent(subagent_type="research:scientist", name="review-protocol", description="Check experimental validity", prompt=<merged prompt>)` (opus) — build the merged prompt exactly per `judge-j3-prompts.md` §Merged spawn — envelope override (both templates with individual `Return ONLY:` lines stripped, joined by `---`, closed with the override's single array-envelope instruction). The single spawn executes BOTH templates in order, writes `${RUN_DIR}/methodology.md` AND `${RUN_DIR}/scientific-review.md`, each with its own Confidence block. Full prompt templates:

> `$J3_ARCH_PROMPT` template externalized — follow `judge-j3-prompts.md` § J3_ARCH_PROMPT, printed by the J3 pre-spawn block above (one load supplies both J3 templates).

> **Substitution requirement**: every `${RUN_DIR}` and `${PROGRAM_PATH}` token in template above MUST be replaced with concrete bash-expanded value (e.g. `.experiments/judge-2026-05-13T10-00-00Z`), taken from the J3 block's printed `PROGRAM_PATH=… RUN_DIR=…` line, before string passed to `Agent(...)`. Passing literal `${RUN_DIR}` to agent causes agent to write to directory named `${RUN_DIR}`.

When `SPAWN_ARCHITECT=true` — on the merged agent's completion notification, follow `agent-resolution.md` §Agent waits, then check `$RUN_DIR/methodology.md`: if missing or empty, set `methodology_rating = "timed_out"`; surface with ⏱ in report (J6 reports methodology as unreviewed, not NEEDS-REVISION, when the scientist review completed). Continue through J4 and J5 before J6.

On completion notification (merged or scientist-only), follow `agent-resolution.md` §Agent waits, then check `$RUN_DIR/scientific-review.md`: if missing or empty, set `scientific_rating = "timed_out"`; surface with ⏱ in Scientific Rigor section. Continue through J4 and J5 before J6.

Use `methodology_rating` resolved by J5b (file first, envelope fallback) for verdict computation in J6:

- `sound` → supports APPROVED
- `needs-refinement` → supports NEEDS-REVISION
- `fundamentally-flawed` → supports BLOCKED

When `SPAWN_ARCHITECT=false`: spawn `research:scientist` alone for scientific rigor. Construct `$J3_SCI_PROMPT` per the template. Spawn: `Agent(subagent_type="research:scientist", name="review-protocol", description="Check experimental validity", prompt=$J3_SCI_PROMPT)`. (When `SPAWN_ARCHITECT=true` the scientist dimension already ran inside the merged spawn above — do NOT spawn a second agent.)

> `$J3_SCI_PROMPT` template: `judge-j3-prompts.md` § J3_SCI_PROMPT (already printed by the J3 pre-spawn block).

Use `scientific_rating` as **advisory** in J6 report under **Scientific Rigor** — `needs-refinement` informs but doesn't change the verdict. Two exact-match exceptions: `fundamentally-flawed` elevates verdict to BLOCKED; `timed_out` (review never completed) holds verdict at NEEDS-REVISION.

**Source precedence** for `scientific_rating` and `methodology_rating` (file-parsed authoritative, envelope fallback for unparsable verdicts) applies only to dispatched dimensions. Use the J3 review outputs observed before J4.

Before compaction and before J4, preserve the original J3 transcript values `RUN_DIR`, `PROGRAM_PATH`, `PROGRAM_SHA256` and `SPAWN_ARCHITECT`, actual dispatch, timeouts, ratings and Goodhart values from both files and envelopes in the conversation summary, including when inlined in sweep. Verify the boundary output below against the transcript and actual dispatch before proceeding. In sweep keep its contract live. If evidence is missing or disagrees, or the program changes during review, stop and restart at J1, repeating J2 config admission and the full review before J4. After J4 never recover these values from mutable files or a newly loaded contract.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# boundary: after J3 agents complete, before J4 validation (compaction-contract.md)
_SWEEP_TOKEN='<active-sweep-token>'
case "$_SWEEP_TOKEN" in '<'*) _SWEEP_TOKEN="";; esac
IFS= read -r _ACTIVE_SWEEP < "${TMPDIR:-/tmp}/sweep-active-token-${CSID}" 2>/dev/null || _ACTIVE_SWEEP=""
IFS= read -r _RUN_DIR < "${TMPDIR:-/tmp}/judge-run-dir-${CSID}" 2>/dev/null || _RUN_DIR=""
IFS= read -r _PROG_PATH < "${TMPDIR:-/tmp}/judge-program-path-${CSID}" 2>/dev/null || _PROG_PATH=""
# Before J4 only, require the reviewed bytes to match the digest printed at dispatch.
[ -n "$_RUN_DIR" ] && [ -n "$_PROG_PATH" ] || exit 1
IFS= read -r PROGRAM_SHA256 < "$_RUN_DIR/program.sha256" || exit 1
_CURRENT_SHA256=$(python -I "$PLUGIN_ROOT/bin/find_judge_verdict.py" --hash-program "$_PROG_PATH") || exit 1  # timeout: 5000
[ "$PROGRAM_SHA256" = "$_CURRENT_SHA256" ] || { echo "! BLOCKED — program changed during J3; restart at J1 and repeat J2 admission before review"; exit 1; }
IFS= read -r SPAWN_ARCHITECT < "$_RUN_DIR/review-dispatch" || exit 1
case "$SPAWN_ARCHITECT" in true|false) ;; *) exit 1;; esac
printf 'PROGRAM_PATH=%s RUN_DIR=%s PROGRAM_SHA256=%s SPAWN_ARCHITECT=%s\n' "$_PROG_PATH" "$_RUN_DIR" "$PROGRAM_SHA256" "$SPAWN_ARCHITECT"
[ -n "$_SWEEP_TOKEN" ] && [ "$_SWEEP_TOKEN" = "$_ACTIVE_SWEEP" ] && { echo "judge boundary: skipped — inlined in sweep, whose contract stays live"; exit 0; }  # judge write would replace sweep's contract identity and keep-items
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel judge-keep-items "research:judge" "validation-verdict (after J3 review agents complete)" "${_RUN_DIR}" "PROGRAM_SHA256=${PROGRAM_SHA256}, SPAWN_ARCHITECT=${SPAWN_ARCHITECT}, run-dir=${_RUN_DIR}, program=${_PROG_PATH}, methodology=${_RUN_DIR}/methodology.md, scientific-review=${_RUN_DIR}/scientific-review.md" "J4 local validation → J5 Codex review → J6 verdict and report" -- calls_ahead=25 "drop=J3 review prompts and raw output except file and envelope ratings, Goodhart values and timeouts" || exit $?  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/compaction_boundary.py"  # timeout: 60000 — prints the Boundary step, then the foundry gate decision; follow it
```

## Step J4: Local validation

> Skip if `$SKIP_VALIDATION` is `true` (parsed in J1). Print: `→ Validation skipped (--skip-validation passed)` and continue to J5. Add a `medium` finding: "Executability unverified — metric_cmd and guard_cmd not tested (--skip-validation)." Disclose it in J6 findings, Dry-Run Results and terminal Validation; exclude this explicit skip from Required Changes. It does not by itself prevent APPROVED.

**Compute resolution** — once per judge run, before the approval request, unless `$SKIP_VALIDATION` is `true`.

Compute resolves through `colab_call.py resolve-compute`: the CLI flag first, then the program `compute` other than the template default `local`, then the `accelerator` rule; `off`, declined and unavailable fall back to local with the one `WARNING=` line, and only an explicit flag or `compute: colab` makes Colab required. Judge has no flag. It reads `compute`, `accelerator`, `colab_hw` and `colab_auto` from the program. <!-- policy-sibling: plugins/cc_research/skills/run/SKILL.md, plugins/cc_research/skills/plan/SKILL.md, plugins/cc_research/skills/sweep/SKILL.md — resolver rule sentence restated verbatim in each; keep in sync, tests/skills/test_colab_compute_contract.py pins it (plugins/CLAUDE.md §Policy Duplication Marker). -->

When J2 reported any `CONFIG_ERROR=`, show both commands as `not run (compute refused)` and continue to J5 with the critical audit findings. Otherwise run the fixed block for every configuration, including the default route. It reads J2's exact Config input and passes the same program arguments and defaults as run's R2 route block. A `CONFIG_WARNING=` disables automatic Colab in both blocks. <!-- policy-sibling: plugins/cc_research/skills/run/SKILL.md (route block) — both pass the four program settings as data to the resolver; tests/skills/test_colab_compute_contract.py compares the arguments. -->

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
command -v jq >/dev/null 2>&1 || { echo "! MISSING — jq not on PATH; install jq and retry"; exit 1; }
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/judge-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — judge: run-directory sentinel missing"; exit 1; }
INPUT="${TMPDIR:-/tmp}/judge-compute-${CSID}.json"
CHECK="${INPUT%.json}.check"
grep -Eq '^(CONFIG=ok$|CONFIG_WARNING=.+)' "$CHECK" || { echo "! BLOCKED — judge: J2 config verdict missing"; exit 1; }
grep -q '^CONFIG_ERROR=' "$CHECK" && { cat "$CHECK"; exit 1; }
jq -b -e '.config | type == "object"' "$INPUT" >/dev/null || { echo "! BLOCKED — judge: Config JSON unreadable"; exit 1; }
PROGRAM_COMPUTE=$(jq -b -r '.config.compute // "local"' "$INPUT") || exit 1
ACCELERATOR=$(jq -b -r '.config.accelerator // "none"' "$INPUT") || exit 1
PREFERRED_HW=$(jq -b -r '.config.colab_hw // empty' "$INPUT") || exit 1
COLAB_AUTO_KEY=$(jq -b -r 'if .config.colab_auto == false then "false" else "true" end' "$INPUT") || exit 1
if grep -q '^CONFIG_WARNING=' "$CHECK"; then COLAB_AUTO_KEY=false; fi
python -I "$PLUGIN_ROOT/bin/colab_call.py" resolve-compute --program-compute "$PROGRAM_COMPUTE" --accelerator "$ACCELERATOR" --colab-hw "$PREFERRED_HW" --colab-auto "$COLAB_AUTO_KEY"  # timeout: 180000 — availability probe runs one `colab usage` call, 60 s limit
```

On success, read `COMPUTE=`, `HW=`, `REQUIRED=`, `AUTO=` and any `WARNING=` (print it once for J6). Show `COLAB_HW_IGNORED=<hw> accelerator=<family>` when printed and use the resolved `HW=`. The resolver allocates and holds nothing, so never run `down` or a release step for it. For `NEXT=retry`, `NEXT=harvest-once` or a Bash timeout kill with no output, run the same resolver block once more before handling failure; a second such result, and every other `NEXT=`, is a resolver failure: apply this step's failure rules. For `USAGE=error` (including unknown hardware) or `AVAILABLE=0` for required Colab, relay the guidance, add a `critical` finding that run stops at R2, show both commands as `not run (compute refused)` and continue to J5.

On an automatic route, if the resolver still fails with a transport error or timeout, print one `WARNING=` naming the failure and continue the local dry-run. Use `local` for the execution approval and record the warning in J6. For other unresolved routes, relay any printed guidance, add a `medium` finding "Executability unverified — compute route unresolved (<first printed line>)", show both commands as `not run (compute unresolved)` and continue to J5.

> `COMPUTE=jobs` → skip: the commands run only on a rented machine, and judge never rents. Print `→ Validation skipped (compute is rented — commands run only in the jobs campaign)`, continue to J5, add a `medium` finding "Executability unverified — compute is rented; the first measurement is the first test".

> `COMPUTE=colab` → skip: the commands target the Colab runtime and cannot run here, so no local dry-run. Print `→ Validation skipped (compute resolves to Colab — commands run only on the Colab runtime)`, continue to J5, add a `medium` finding "Executability unverified — compute resolves to Colab; first Colab run is the first test". Medium (not `high`) keeps a remote-compute program APPROVED-able; Docker commands use the sandbox route below.

Execute each command once. **Non-blocking** — program failures become `critical` findings, not hard stops.

**Non-program failures** — snapshot errors, missing or malformed judge-side structured rating or `goodhart` fields, and an unavailable Docker binary or daemon (including wrapper exit 127) are `medium` unverified findings. Disclose the reason in findings, Dry-Run Results and the terminal block; exclude these non-program failures from Required Changes. They do not by themselves prevent APPROVED. Do not treat them as defects to repair in program.md. Keep wrapper metacharacter or destructive-token rejection, metric or guard failure (including missing program dependencies or timeout), and guard non-zero as `critical` program defects. Classify Docker unavailability from its diagnostic, not an exit code alone; a command's own exit 127 is still a program failure.

**Unexecuted commands** — when either command does not run for any reason, add a `medium` executability-unverified finding naming that command and show `not run (<reason>)` for it in the Dry-Run Results table and terminal `Validation:` line. Reasons include drift stop after guard, snapshot failure, user skip or abort, unresolved placeholders, unavailable Docker and wrapper rejection. Preserve any separate `critical` program finding for rejection. A command that ran but lacks side-effect evidence is `unverified (<reason>)`, retaining its exit/output evidence.

**Literal-command invariant** — `metric_cmd` and `guard_cmd` run exactly as written in program.md, as run will execute them. A `{field_name}` token naming a Config field was already flagged `high` at J2: skip executing that command.

**Execution approval** — before the first execution of each command in each judge run, print the resolved program path, both exact commands as inert text, the compute route, network setting and timeout. Read and display only the directly invoked entry-point file for a repository script before requesting approval with `AskUserQuestion` for each command: (a) execute the displayed command through the displayed route, (b) skip this command, or (c) abort validation. A standalone judge invocation always asks; never infer approval from auto-detection, a prior standalone judge run, or approval of the other command. Within one sweep run, reuse an explicit approval across refine iterations only while the command text, compute route and network setting are byte-identical. If a command, script, route or network setting changes, show it and ask again. Keep repository and PR-supplied hooks disabled; running any such hook requires separate explicit approval. Judge never commits. Approval does not grant unavailable host capabilities or relax sandbox restrictions. Skipping one command leaves the other eligible for its own approval; abort skips all remaining commands. Record the user's decision and continue to J5 after the eligible commands are handled.

**Timeout** — resolve `metric_timeout_sec` from the parsed program Config, default 120 local/Docker or 300 Colab. Substitute the resolved integer below before execution. Run this preparation before displaying the approval request; use the printed milliseconds as the metric's Bash tool `timeout: $VERIFY_TIMEOUT_MS` (not shell `timeout`); keep the guard's separate timeout. For Docker metrics use `timeout: $DOCKER_TOOL_TIMEOUT_MS`, which is `(VERIFY_TIMEOUT_SEC + 30) * 1000`, leaving cleanup time beyond the wrapper's cap. Substitute the printed seconds into the Docker backstop below; its fixed timeout marker is a floor, and the actual tool timeout must use the printed Docker value:

```bash
_PROGRAM_TIMEOUT='<resolved metric_timeout_sec>'
VERIFY_TIMEOUT_SEC="${VERIFY_TIMEOUT_SEC:-$_PROGRAM_TIMEOUT}"
case "$VERIFY_TIMEOUT_SEC" in ''|*[!0-9]*|0) echo "! BLOCKED — metric timeout must be resolved positive integer seconds"; exit 1;; esac
VERIFY_TIMEOUT_MS=$((VERIFY_TIMEOUT_SEC * 1000))
DOCKER_TOOL_TIMEOUT_MS=$(((VERIFY_TIMEOUT_SEC + 30) * 1000))
echo "VERIFY_TIMEOUT_SEC=$VERIFY_TIMEOUT_SEC VERIFY_TIMEOUT_MS=$VERIFY_TIMEOUT_MS DOCKER_TOOL_TIMEOUT_MS=$DOCKER_TOOL_TIMEOUT_MS"  # timeout: 5000
```

When `## Config` supplies `metric_timeout_sec`, use that positive integer instead of the 120-second fallback above, with ambient `VERIFY_TIMEOUT_SEC` taking precedence. The metric's approval display and actual executor must use this effective value, matching plan/run/fortify; guard timeout remains separate. A non-zero metric exit fails even when stdout contains a finite float.

Snapshot the working tree first — the commands are the program's own and may write files. After approval and immediately before execution, run this fixed `before` block once. It saves status, index object IDs/modes and content hashes for staged, unstaged and untracked dirty files, nested repository HEAD/status, and `.experiments/state/**` outside this run dir, excluding this judge run's artifacts; other ignored files are not checked. Files are hashed in chunks. An existing `dirty-before.json` is an error, never overwritten. A snapshot error means execute neither command: record the non-program failure and each command as not run, then continue to J5.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/judge-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — judge-run-dir sentinel missing; J3 run dir not persisted"; exit 1; }
python -I "$PLUGIN_ROOT/bin/judge_tree_snapshot.py" "$RUN_DIR" before || exit 1
# timeout: 10000
```

**Compute route** — `COMPUTE=docker` (resolved above) must use `docker_sandbox_run.py --mode verify`, exactly as run R2/Phase 5. Resolve network before approval as in `run/modes/phase5-metric.md`: honour ambient `SANDBOX_NETWORK` over parsed `sandbox_network`, default `none`; accept only the closed set `none|bridge`, mapping any unknown value to `none`. Substitute the approved command, resolved network and printed timeout seconds, quoting embedded single quotes as `'\''`. Preserve the command as one literal argument; never interpolate its contents as host shell code:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
COMMAND='<command>'
SANDBOX_NETWORK='<resolved sandbox_network>'
SECONDS_CAP='<VERIFY_TIMEOUT_SEC>'
case "$COMMAND|$SANDBOX_NETWORK|$SECONDS_CAP" in *'<'*'>'*|'') echo "! BLOCKED — Docker placeholders not substituted"; exit 1;; esac
SANDBOX_NETWORK="$SANDBOX_NETWORK" SANDBOX_TIMEOUT_SEC="$SECONDS_CAP" python -I "$PLUGIN_ROOT/bin/docker_sandbox_run.py" --mode verify "$COMMAND"  # timeout: 120000
```

Run that block once for the approved metric and once for the approved guard, each in its own call. The wrapper uses `python:3.11-slim` without project dependencies, a read-only project mount and writable `.experiments`, preserving the configured network isolation. Apply the failure classes above to wrapper rejection, unavailable Docker, missing dependencies or timeout; never fall back to host execution. Parse only the command's stdout as the metric, retaining stderr separately for diagnostics.

For `COMPUTE=local` or the automatic transport fallback above, fill both command lines below with the approved program text. Each aborts when the token survives unsubstituted — an empty guard would otherwise exit 0 and pass. Write embedded single quotes as `'\''`. The markers show the default; use the printed `VERIFY_TIMEOUT_MS` override as the actual tool timeout:

```bash
case '${metric_cmd}' in '${'*|'') echo "! BLOCKED — metric_cmd not substituted"; exit 1;; esac
${metric_cmd}  # timeout: 120000
```

For a metric that actually started, parse stdout for float. If found, record as `baseline_value`. If not found or non-zero exit: add critical finding: "Metric command failed or produced no numeric output". A later snapshot failure never cancels this critical finding. Never apply this program-failure rule to a command that did not run or to unavailable Docker.

```bash
case '${guard_cmd}' in '${'*|'') echo "! BLOCKED — guard_cmd not substituted"; exit 1;; esac
${guard_cmd}  # timeout: 120000
```

If the executed guard exits non-zero: add critical finding: "Guard command exited non-zero (exit <code>): \<first 3 lines of output>". A later snapshot failure never cancels this critical finding. Never treat unavailable Docker or a command that did not run as guard failure.

Drift check — after each executed command, including failure or timeout, run this fixed `after` block. Compare against the original baseline; never overwrite `dirty-before.json`. A status or content change adds a `medium` finding naming affected paths, even when Git's dirty status is unchanged. On metric drift, keep running the separately approved guard, then stop further command execution after the guard's drift check. A snapshot failure stops remaining commands and adds a `medium` non-program finding because side effects remain unverified; report each remaining command as not run. Preserve all files and report what changed; never restore or discard user content.

The block prints the `RUN_DIR=` it snapshots before the result. Compare it with the J3 transcript `RUN_DIR=`: the command just run can rewrite the run-directory sentinel. A different value means judge state was changed during J4 — run no further command, discard that snapshot result, and stop the judge run with `! BLOCKED — judge run directory changed during J4; rerun judge`. The J5a pin check enforces the same comparison by exit status for the value left after the last command.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/judge-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — judge-run-dir sentinel missing; J3 run dir not persisted"; exit 1; }
printf 'RUN_DIR=%s\n' "$RUN_DIR"  # J4 command may rewrite the sentinel: compare with J3 transcript
python -I "$PLUGIN_ROOT/bin/judge_tree_snapshot.py" "$RUN_DIR" after || exit 1
# timeout: 10000
```

Record validation results for J6 report.

**Note**: J4 uses the declared local or Docker route after approval. For other cross-machine workflows, pass `--skip-validation`.

## Step J5a: Codex adversarial review

**Complexity gate** — simple programs skip the Codex pass (J2 completeness, scientist review, and J4 dry-run still apply). Recompute the gate and probe the bridge here, never from a decision J3 saved: J4 ran the program's own commands, which can rewrite any session file, the program-path and run-directory sentinels and the run-directory digest included. After J4 finishes, run the reset below. Read the empty file printed as `PIN_INPUT`, then use the Write tool to fill it with a JSON object containing exactly the original J3 transcript strings `PROGRAM_PATH`, `PROGRAM_SHA256` and `RUN_DIR`. Never derive them from disk. Missing transcript evidence or failed reset or Write → stop and restart at J1.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
PIN_INPUT="${TMPDIR:-/tmp}/judge-transcript-${CSID}.json"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$PIN_INPUT" || exit $?  # timeout: 5000
printf 'PIN_INPUT=%s\n' "$PIN_INPUT"
```

Check the exact path, digest and run directory together before classification:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
PIN_INPUT="${TMPDIR:-/tmp}/judge-transcript-${CSID}.json"
[ -s "$PIN_INPUT" ] && [ ! -L "$PIN_INPUT" ] || { echo "! BLOCKED — J3 transcript missing in J5a"; exit 1; }
IFS= read -r PROGRAM_PATH < "${TMPDIR:-/tmp}/judge-program-path-${CSID}" 2>/dev/null || PROGRAM_PATH=""  # re-hydrate (Check 41: fresh shell)
[ -n "$PROGRAM_PATH" ] || { echo "! BLOCKED — judge-program-path sentinel missing; restart at J1"; exit 1; }
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/judge-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — judge-run-dir sentinel missing; restart at J1"; exit 1; }
CURRENT_SHA256=$(python -I "$PLUGIN_ROOT/bin/find_judge_verdict.py" --hash-program "$PROGRAM_PATH") || exit 1  # timeout: 5000
# values on stdin: Git Bash rewrites a POSIX path in argv before native Python sees it
printf '%s\n' "$PROGRAM_PATH" "$CURRENT_SHA256" "$RUN_DIR" | python -I "$PLUGIN_ROOT/bin/judge_transcript_pin.py" "$PIN_INPUT" || { echo "! BLOCKED — program path, run directory or bytes differ from the J3 pin; rerun judge on the current file"; exit 1; }  # timeout: 5000
J5A_COMPLEX=$(python -I "$PLUGIN_ROOT/bin/detect-complexity.py" "$PROGRAM_PATH")  # timeout: 5000 — same gate as J3; must stay identical, hence the shared script
case "$J5A_COMPLEX" in true|false) ;; *) J5A_COMPLEX=true;; esac  # fail closed: any other output runs the Codex pass
CODEX_STATUS=skipped  # only the Codex pass needs the probe
if [ "$J5A_COMPLEX" = true ]; then
  if [ "$(python -I "$PLUGIN_ROOT/bin/check_bridge.py" --status 2>/dev/null || echo absent)" = "available" ]; then CODEX_STATUS=available; else CODEX_STATUS=plugin-missing; fi
fi
echo "J5A_COMPLEX=$J5A_COMPLEX CODEX_STATUS=$CODEX_STATUS"
```

`J5A_COMPLEX` controls only the Codex pass. A transient classifier failure can make this differ from the actual J3 dispatch even for unchanged bytes.

`J5A_COMPLEX=false` → print `note: simple program (single scope file, single-phase strategy) — Codex adversarial pass skipped by complexity gate`, record `codex: skipped (complexity gate)` in J6 summary, continue to J5b. `J5A_COMPLEX=true` → proceed below, using `CODEX_STATUS` from the installed-and-enabled bridge probe (the `claude` CLI is not required).

**`CODEX_STATUS=available`**: invoke adversarial review on top 3 critical/high gaps from J2 and J3. Example (replace `<top finding N>` with actual findings, and `<PROGRAM_PATH>` with the J3 transcript value, written relative to the workspace root when the file lies inside it, absolute otherwise):

```text
Skill(skill="bridge:review", args="Read-only adversarial review of run program. Check these unverified findings about the program file <PROGRAM_PATH>, each of which may hold or fail: <top finding 1>, <top finding 2>, and <top finding 3>; do not apply fixes.")
```

Incorporate Codex findings into overall findings list with `source: "codex"`; a `critical` Codex finding counts as critical in the J6 verdict table.

A Codex reply that only says a listed finding does not hold is not a new finding: write it under `### Codex Review` as `disputed: <finding> — <reason>`; it changes no finding, count or verdict.

Codex stopped on a **harness-classified quota exhaustion** — all three hold: the `bridge:review` result `status` is `blocked` or `timeout`; its `incident` is non-null; the JSON file at that `incident` path (open it with Read) has `fault` equal to `quota-exhausted`. Then:

- record `codex-blocked:quota` in the J6 report's `Codex:` header field (the one field `/research:sweep` reads back) and summary, never as a Codex finding; no retry, no further `bridge:review` call in this run, no fallback to another provider;
- continue to J5b Claude-only, as for `plugin-missing`.

Not classified — verdict or `blockers` text never decides: `incident: null` (a peer model can author the same wording), an unreadable incident file, or any other `fault` (`rate-limited`, `capacity`, `blocked`, …) keeps today's handling.

**`CODEX_STATUS=plugin-missing`**: print one line and continue:

```text
note: bridge@borda-ai-rig not installed or disabled — skipping adversarial review (Claude-only judge)
```

## Step J5b: Resolve rating source

Use only the file verdicts, envelope fields and timeout states captured at J3 before J4. Ignore subsequent changes to the review files. If compaction lost this evidence, stop and restart at J1 and repeat J2 admission and review. For `methodology_rating`:

0. With J3 `SPAWN_ARCHITECT=false`, ignore `methodology.md` and any methodology envelope, set `methodology_rating="sound"` and `goodhart=false`, log `architect: skipped (narrow scope)` and stop methodology resolution here.
1. With J3 `SPAWN_ARCHITECT=true`, preserve a timeout. Otherwise use the parsable J3 `methodology.md` verdict first, even when J5a prints `J5A_COMPLEX=false`.
2. Fall back to the merged review envelope for an unparsable verdict.
3. Log source used: print `→ methodology_rating source: file | envelope`.

For `scientific_rating`:

1. If `$RUN_DIR/scientific-review.md` present AND parsable, use file-parsed value — authoritative.
2. Else use envelope value from the agent's returned JSON — fallback.
3. Log source used: print `→ scientific_rating source: file | envelope`.

Parse only exact standalone rating lines under `## Verdict`; missing, duplicate or unrecognized values are unparsable, never inferred from narrative. Preserve J3's `timed_out` for missing/empty output files; do not replace it with an envelope claiming completion. If neither a present file nor its fallback envelope yields a recognized rating, record `unrecognized` and a `medium` non-program unverified-review finding for J6; disclose that dimension as unreviewed, excluded from Required Changes.

Resolve each dimension's `goodhart` boolean with the same file-first, envelope-fallback precedence and log its source. Accept only an exact `goodhart: true` or `goodhart: false` line under `## Verdict` in the file, or a JSON boolean in its envelope; no prose keyword matching. A skipped methodology dimension has `goodhart=false`; a timed-out dimension has `goodhart=null` and is disclosed as unreviewed. Missing, duplicate or malformed Goodhart data in a completed review, with no valid envelope fallback, adds a `medium` non-program finding; set `goodhart=null`, never silently `false`, and disclose Goodhart as unreviewed in findings, Dry-Run Results and the terminal block. Exclude it from Required Changes. Resolved rating values and Goodhart fields feed directly into J6 verdict computation — no further source disambiguation in J6.

## Step J6: Verdict and report

<!-- Confidence score-bands are owned by rules/quality-gates.md (Confidence Block) — do not restate a numeric threshold here; the verdict table keys on severity and *_rating strings only. -->

**Verdict computation** (deterministic — design soundness, not outcome prediction):

Top-to-bottom; **first match wins**. BLOCKED takes precedence — stop at first match.

| Condition | Verdict |
| -- | -- |
| any critical (J2 audit, J4 validation, or J5a Codex) — exact `critical` severity match | BLOCKED |
| `methodology_rating == "fundamentally-flawed"` (exact string match, J3) | BLOCKED |
| `scientific_rating == "fundamentally-flawed"` (exact string match, J3) | BLOCKED |
| `scientific_rating == "timed_out"` (exact match — scientist review did not complete; adversarial review absent → APPROVED not safe) | NEEDS-REVISION |
| `scientific_rating == "unrecognized"` (exact match — scientist review completed but its rating cannot be read; re-running judge can resolve it, editing program.md cannot) | NEEDS-REVISION — state in the verdict line that the scientific rating is unreadable and that a judge re-run, not a program change, is the remedy |
| 0 critical AND (high > 0 OR `methodology_rating == "needs-refinement"`) | NEEDS-REVISION |
| 0 critical AND 0 high AND `methodology_rating` in {`sound`, `timed_out`, null, `unrecognized`} AND `scientific_rating` in {`sound`, `needs-refinement`} | APPROVED — report an `unrecognized` methodology rating as **unreviewed** with its non-program finding; when methodology was `timed_out` or null, report it as **unreviewed ⏱** in the verdict line and Methodology section. Missing structured fields alone do not require a program revision; a scientist review that never completed remains governed by the `timed_out` row above |
| Otherwise (including missing or unrecognized ratings not explicitly allowed above) | NEEDS-REVISION |

**Verdict matching rules**: all `*_rating` comparisons require exact string match. Reject partial/substring matches — e.g., `timed_out_partial` does NOT match `timed_out`; `flawed` does NOT match `fundamentally-flawed`. Use `==` equality only; never `=~`, `startswith`, or pattern matching.

**Goodhart consolidation rule**: before applying the verdict table, if either dimension's resolved `goodhart == true` AND J2 C2b did not already flag it `critical`, add a `critical` finding to the J2 list (source: "J3-Goodhart"). A `false` or null field never triggers promotion; mentioning Goodhart in prose never triggers promotion. Ratings still apply independently through the table.

**Write full report** (never overwrite — the helper appends a counter suffix when the file exists):

Before finalizing the verdict, take the program path and run directory only from the original J3 transcript `PROGRAM_PATH=` and `RUN_DIR=`; any value reloaded after J4 (sentinel, contract, run-dir file) must match them exactly, or stop as below. Re-run `find_judge_verdict.py --hash-program "$PROGRAM_PATH"` on that original path and compare its output with the `PROGRAM_SHA256=` value the J3 pre-spawn block printed (never `$RUN_DIR/program.sha256`, which J4's commands can rewrite). A mismatch or unreadable hash → stop with `! BLOCKED — program changed during judge; rerun judge on the current file`; never publish an approval for changed bytes. Emit the original digest in the report's **Program SHA256** metadata below.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
printf 'OUT='; python -I "$PLUGIN_ROOT/bin/resolve-anti-overwrite-path.py" .reports/research judge --branch-date --mkdir  # timeout: 5000
```

**Resolve `Agents:` field** before filling the template below, per the actual J3 dispatch preserved with `SPAWN_ARCHITECT`:

- `SPAWN_ARCHITECT=true` → use `research:scientist (J3, architect+scientist merged dimensions)`
- `SPAWN_ARCHITECT=false` → use `research:scientist (J3); architect: skipped (narrow scope)`

```markdown
---
Title:         Judge — [program_title]
Date:          [YYYY-MM-DD]
Scope:         [path to program.md]
Focus:         experimental protocol validation
Agents:        [resolved per J3 gate — see prose above]
Outcome:       APPROVED | NEEDS-REVISION | BLOCKED
Methodology:   sound | needs-refinement | fundamentally-flawed | timed-out (unreviewed) | unrecognized (unreviewed)
Findings:      [N] critical · [N] high · [N] medium · [N] low
Protocol gaps: [N]
Codex:         reviewed | skipped | codex-blocked:quota
Confidence:    [score] — [key gaps]
Next steps:    /research:run <path>  [APPROVED] | fix protocol, re-run /research:judge  [otherwise]
Path:          → .reports/research/judge-<branch>-<date>.md
---

## Judge Report: <program_title>

**Program**: <copy the absolute J3 PROGRAM_PATH verified in J6 verbatim after the label colon, including any colons in the path>
**Program SHA256**: <64 hexadecimal characters captured in J3 and verified unchanged in J6>
**Date**: <date>
**Verdict**: APPROVED | NEEDS-REVISION | BLOCKED

### Completeness Audit
| ID | Check | Status | Severity | Detail |
|----|-------|--------|----------|--------|

Unverified checks: <id> — <reason> | none

### Compute
Accelerator: <accelerator value | none>
Route: <local | docker | colab (<HW>)> — resolved by J4 (`REQUIRED=`/`AUTO=` shown), or `unresolved (<reason>)` | not resolved (--skip-validation)
Colab keys: <colab_* keys set in program.md with values | none>
Warning: <WARNING= line printed by the resolver | none>

### Methodology Review
**Rating**: sound | needs-refinement | fundamentally-flawed | timed-out | unrecognized (unreviewed)
Read full review: <RUN_DIR>/methodology.md

- Hypothesis clarity: <one-line finding>
- Measurement validity: <one-line finding>
- Control adequacy: <one-line finding>
- Experimental scope: <one-line finding>
- Protocol consistency: <one-line finding>
- Stopping criteria: <one-line finding>
- Reproducibility: <one-line finding>

**Protocol gaps** (specific improvements to program.md):
1. <gap>
2. <gap>

### Scientific Rigor (advisory)
**Rating**: sound | needs-refinement | fundamentally-flawed | timed-out | unrecognized (unreviewed)
Read full review: `<RUN_DIR>/scientific-review.md`

- Hypothesis falsifiability: <one-line finding>
- Goodhart's Law risk: <one-line finding>
- Missing baselines: <one-line finding>
- Reproducibility risks: <one-line finding>

### Dry-Run Results
| Command | Status | Output |
|---------|--------|--------|
| metric_cmd | pass/fail/not run (<reason>)/unverified (<reason>) | <baseline value or first error line; reason when not run or unverified> |
| guard_cmd | pass/fail/not run (<reason>)/unverified (<reason>) | exit 0 or exit N: <first error line; reason when not run or unverified> |

Non-program evidence: <snapshot failures, unavailable Docker, missing/malformed rating or goodhart fields with reasons, or none>
Review fields: <each dimension's rating and goodhart value/source; unreviewed with reason for unresolved fields>
Snapshot coverage: Git-visible dirty file contents and index, nested repository HEAD/status, and `.experiments/state/**` outside this run dir; other ignored files are not checked.

(Skipped — `--skip-validation`) [if applicable]

### Codex Review
<findings from Codex adversarial review, annotated with source: "codex">
disputed: <finding> — <reason> [one per reply that only disputes a listed finding; counted nowhere]
(Skipped — bridge plugin not installed or disabled) [if unavailable]
(Stopped — `codex-blocked:quota`: Codex out of credits, not retried; Claude-only review) [if quota-stopped]

### Required Changes
<ordered list of specific fixes for each non-pass program finding, critical first; include exact edits to program.md; omit the C9b repeat advisory, explicit validation-skip advisories and all non-program unverified findings from Required Changes>

### Supervisor Decision
[APPROVED] Experimental protocol is sound. Proceed: `/research:run <path>`
[NEEDS-REVISION] Refine the protocol (see Required Changes above), then re-submit: `/research:judge <path>`
[BLOCKED] Fundamental design flaw — the experiment as designed cannot produce valid results. Fix items 1-N before proceeding.

## Confidence
**Score**: 0.NN — [high|moderate|low]
**Gaps**:
- (-0.NN) [specific limitation]
```

**Terminal summary** (compact):

```text
---
Judge — <program_title>
Verdict:      APPROVED | NEEDS-REVISION | BLOCKED
Methodology:  sound | needs-refinement | fundamentally-flawed | timed-out (unreviewed) | unrecognized (unreviewed)
Scientific:   sound | needs-refinement | fundamentally-flawed | timed-out | unrecognized (unreviewed)  (advisory)
Review fields: <rating/goodhart value and source per dimension; unreviewed with reason for unresolved fields>
Findings:     <N> critical · <N> high · <N> medium · <N> low | Unverified checks: <id> — <reason> | none
Protocol gaps: <N>
Compute:      <local | docker | colab (<HW>) | unresolved | not resolved> · accelerator <value | none> · Colab keys <N set | none>
Validation:   metric=<value>|fail|not run (<reason>)|unverified (<reason>); guard=pass|fail|not run (<reason>)|unverified (<reason>); evidence=<non-program reasons or none>
Codex:        reviewed | skipped | codex-blocked:quota
→ saved to .reports/research/judge-<branch>-<date>.md
---
Next: /research:run <path>                         [APPROVED]
Next: fix protocol, re-run /research:judge <path>      [NEEDS-REVISION or BLOCKED]
```

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --clear || exit $?  # clear contract — judge verdict complete (compaction-contract.md §Lifecycle)  # timeout: 5000
```

</workflow>

<notes>

- Judge never edits code or commits; approved J4 commands may write files, so snapshot and report their side effects. Snapshots cover Git-visible dirty files and `.experiments/state/**` outside this run dir; other ignored files are not checked.
- `.experiments/judge-<timestamp>/` stores methodology agent's full output
- Validation uses the declared local or Docker route with per-command user approval — use `--skip-validation` for other cross-machine workflows
- Verdict deterministic (finding counts + methodology_rating); not inferred from prose
- Re-run judge after editing `program.md` to confirm fixes
- Judge run dirs don't write `result.jsonl` — exempt from automated 30-day TTL cleanup (per `.claude/rules/foundry-artifact-lifecycle.md` TTL policy, installed via `/foundry:setup` — requires `foundry` plugin; no `result.jsonl` = cleanup skipped); remove manually (`rm -rf .experiments/judge-*/`) <!-- policy-sibling: plugins/cc_research/skills/fortify/SKILL.md, plugins/cc_research/skills/plan/SKILL.md, plugins/cc_research/skills/retro/SKILL.md, plugins/cc_research/skills/verify/SKILL.md — TTL-exemption note (no result.jsonl → skip 30-day cleanup) restated in each; keep in sync (plugins/CLAUDE.md §Policy Duplication Marker). -->
- **Calibration scope**: J1 schema gate + J2 completeness audit (provisional J6 verdict) — synthetic `program.md` with N injected plan-quality issues; score recall of each injected issue at its J2 severity. J3–J5 excluded — need agent spawns, live git state and executable metric commands. See `/foundry:calibrate` (requires `foundry` plugin) skills mode domain table for path resolution.

</notes>
