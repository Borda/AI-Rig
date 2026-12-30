---
name: sweep
description: End-to-end pipeline with J4 per-command execution approval — auto-configure program.md (accept defaults), run judge+refine loop (up to 3 iterations), then run the campaign. Single command from goal to result.
argument-hint: '"<goal>" [--team] [--compute=local|colab|docker|jobs] [--colab[=<hardware>]] [--codex] [--researcher] [--architect] [--journal] [--hypothesis <path>] [--skip-validation] [--out <path>] [--keep "<items>"]'
allowed-tools: Read, Write, Edit, Bash, Grep, Glob, Agent, Skill, TaskCreate, TaskUpdate, AskUserQuestion
effort: medium
disable-model-invocation: true
---

<objective>

End-to-end research pipeline: auto-plan → judge gate with J4 per-command execution approval → run. Single command from goal to result. Accepts goal string, passes all run/colab/team flags.

NOT for: interactive planning (use `/research:plan`); methodology review only (use `/research:judge`); running already-approved plan (use `/research:run`).

</objective>

<compaction>

- Key boundaries: end of S2 — program.md written and confirmed; end of S3 — judge+refinement verdict settled.
- Preserve through S5 in the conversation summary before J4 and before every compaction: original sweep arguments, GOAL, S2 program path, the entry transcript's `SWEEP_RUN_ID` and S1's `SWEEP_ARGUMENTS_SHA256`. Never reconstruct them from session files, a contract or command output after J4. Missing evidence or disagreement → stop with `! BLOCKED — sweep invocation cannot be verified`.
- Mid-loop refresh: after each S3 fix-apply the contract is rewritten with refine-iter/no-fixes-iter/last-verdict (placed after fixes so the "fixes applied" claim is true) — a mid-loop compaction resumes at the current iteration instead of restarting REFINE_ITER=0.
- Preserve at S3: judge verdict, JUDGE_REPORT path, program-path, GOAL.
- Clear at sweep entry (stale prior run) and every terminal exit, including stops before S5.
- Failed contract write (`write_skill_contract: …`) → boundary block exits non-zero before the compaction gate: never compact on it; fix the path the helper names, re-run that block.

</compaction>

<workflow>

Before every terminal exit (completion, abort, blocked, unresolved stop, load/validation/tool failure, or a stop inside an inlined skill), execute the S5 exit cleanup block below before printing the final reply. This applies to every stop instruction in S1–S5 and the loaded plan, judge and run steps. Pausing for an answer or compaction is not a terminal exit: keep the active sweep state until it resumes or terminates.

Before executing any loaded judge or run block or writing a sweep compaction contract, substitute this invocation's printed `SWEEP_RUN_ID` for `<active-sweep-token>`. Every sweep contract's preserve field must include `sweep-token=<active-sweep-token>` with that literal value substituted, so a resumed sweep retains its invocation identity. Never derive that trusted substitution from a pre-existing sentinel; standalone judge/run leave the placeholder unset. The sentinel is only the equality check against the active invocation's token.

## Agent Resolution

<!-- Agent resolution: see _RESEARCH_SHARED/agent-resolution.md -->

**Agent resolution**: load and follow the protocol below. Contains: foundry check + fallback table. Foundry not installed → substitute each `foundry:X` with `general-purpose` per table. The one entry block first clears stale sweep state and mints this invocation's sweep token, then resolves the protocol:

```bash
# loads: compaction-contract.md
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# sweep entry reset — stale state must not mark a new invocation as inlined; the entry keep helper clears a stale contract and refuses a linked state directory
_RESET_STATUS=0
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/sweep-out-path-${CSID}" || _RESET_STATUS=$?  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/sweep-run-args-${CSID}" || _RESET_STATUS=$?  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/sweep-run-keep-${CSID}" || _RESET_STATUS=$?  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" || _RESET_STATUS=$?  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/extract-keep-flag.py" sweep "" >/dev/null || exit $?  # timeout: 5000 — clear the previous contract before the overwrite question
TMPDIR="${TMPDIR:-/tmp}"
if [ -x /usr/bin/cygpath ]; then TMPDIR=$(python -I "$PLUGIN_ROOT/bin/sweep_keep_path.py" --shell-temp "$TMPDIR") || exit $?; fi
export TMPDIR
[ "$_RESET_STATUS" -eq 0 ] || exit "$_RESET_STATUS"
SWEEP_RUN_ID=$(python -I "$PLUGIN_ROOT/bin/make_run_dir.py" sweep .experiments) || exit 1  # timeout: 5000
# judge and run trust this token to recognise the sweep: without it they would replace its contract and ignore its arguments
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/sweep-active-token-${CSID}" "$SWEEP_RUN_ID" || { echo "! BLOCKED — cannot store the sweep token"; exit 1; }
echo "SWEEP_RUN_ID=$SWEEP_RUN_ID"
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared --emit agent-resolution.md || exit 1  # timeout: 5000 — cold resolve; every later site (including the judge/run steps this skill runs inline) reads the research-shared sentinel
```

Sweep delegates to plan (S2), judge (S3), run (S5) — see each skill's Agent Resolution for fallback handling.

## Steps S1–S5

Each Bash call is a fresh shell, so no variable survives the Agent Resolution block: every later block that loads a skill file re-resolves `PLUGIN_ROOT` itself.

**Task tracking** — one task per stage, never a bookkeeping-only turn: measured sweeps spent up to 5 of ~15 turns on task calls alone. The cost was the standalone turns, not the task count, so stage-level progress stays visible.

- Load the deferred task tools (`ToolSearch(query="select:TaskCreate,TaskUpdate", max_results=2)`) in the same response as the Agent Resolution block.
- Create tasks for S1–S5 at start, all in the same response as the first S1 call. Steps the inlined plan, judge and run skills track keep their own task lines.
- Every later `TaskUpdate` rides with the next real tool call. A stop before S5 (abort, blocked, unresolved stop) closes the finished stages and marks the remaining ones `deleted` in the response that prints the stop message — one response, not one per task. The only standalone call is the final `completed` right before the R6 summary.
- **Independent calls share one response — never across a question**: the S1 keep-flag and unsupported-flag-protocol blocks together, after the existing-program.md guard is answered (the `--out` validation runs before the guard, as the guard needs its path); S2 codebase-scan Reads/Greps together.

### Step S1: Parse arguments

**Existing program.md guard** — sweep creates new program.md; one already exists at output path (default: `program.md` at project root, or `--out <path>` if provided) → invoke `AskUserQuestion` immediately — never silently overwrite, never hard-stop without recovery:

- question: "program.md already exists at `<output path>` — how to proceed?"
- (a) label: `Overwrite and re-sweep` — description: overwrite existing program.md, run plan+judge+run pipeline from scratch
- (b) label: `Abort — use existing program` — description: stop sweep; use `/research:run <program.md>` to execute the existing program

On (a): proceed to flag extraction below. On (b): print follow-up hint and stop. Check AFTER extracting `--out` flag so correct output path known before checking. (Single overwrite gate — S2 P-P3 bypassed for sweep since decision already made here.)

Extract `<goal>` — first positional argument (quoted or unquoted string describing optimization target).

Extract flags:

- `--colab[=HW]` — passed to plan (Config.compute) and run; if `=HW` present, it becomes the program's `accelerator`; bare `--colab` means `T4`. Run `colab_call.py hardware` to list supported names.
- `--compute=local|colab|docker|jobs` — passed through
- `--team` — passed through to run
- `--codex` — passed through to run
- `--researcher` — passed through to run; combine with `--architect` for dual-agent SOTA + architectural hypothesis pipeline; controls run's R0 hypothesis pass only, never sets `agent_strategy`
- `--architect` — passed through to run; enables architectural hypothesis pass via `foundry:solution-architect`; controls R0 only, never sets `agent_strategy`
- `--journal` — passed through to run when present; preserves per-iteration journal entries (requires `--researcher` or `--architect` — enforced by run R2)
- `--hypothesis <path>` — passed through to run when present; preloads hypothesis queue from the given file
- `--skip-validation` — passed to judge step (S3)
- `--out <path>` — optional: write program.md here instead of project root. **`.md` output target determined solely by `--out` (or default project-root `program.md`)** — never infer output path by scanning `<goal>` text for `.md` substrings; goal string is prose describing optimization target, not path argument.
- `--keep "<items>"` — compaction contract keep-items; appended to `preserve:` field at each boundary

> The entry reset created a private argument file. Run the following capture once, as a separate top-level command. If the invocation contains a line consisting solely of `SWEEP_ARGUMENTS`, replace both delimiters with a word absent from the invocation. Keep the delimiter quoted and the closing line flush left. Stop on failure.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/sweep-arguments-${CLAUDE_CODE_SESSION_ID:-$PPID}" - <<'SWEEP_ARGUMENTS'
$ARGUMENTS
SWEEP_ARGUMENTS
```

Record the validation block's printed `SWEEP_ARGUMENTS_SHA256` in the transcript. Substitute it for every `<sweep-arguments-sha256>` below, including on resume. Never recompute that value from session files after a project command.

**`--out` validation**: run unconditionally, even without `--out`, before the existing-program overwrite guard or any further extraction or program write. The helper persists default `program.md` too, so every active sweep protects its compaction contract during the inlined judge:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" output || exit 1  # timeout: 5000 — traversal + project-root guard; persists for S2/S3 contract writes (Check 41: fresh shell)
```

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# Keep the native temp fallback shared by all fresh contract writers. Only the judge flag needs Git Bash's /tmp.
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" keep '<sweep-arguments-sha256>' || exit $?  # timeout: 5000 — parses --keep, entry already cleared the stale contract, persists for S2/S3
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" judge '<sweep-arguments-sha256>' >/dev/null || exit $?  # timeout: 5000 — persists judge-skip-validation for S3 (anchored token: a goal quoting the flag stays false); --inlined keeps sweep's contract; judge-keep-items/clean-args also written, never read here
```

**Unsupported flag check**: load and follow the protocol below. Supported flags for this skill: `--team`, `--compute`, `--colab`, `--codex`, `--researcher`, `--architect`, `--journal`, `--hypothesis`, `--skip-validation`, `--out`, `--keep`.

```bash
# loads: unsupported-flag-protocol.md
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RESEARCH_SHARED < "${TMPDIR:-/tmp}/research-shared-${CSID}" 2>/dev/null || _RESEARCH_SHARED=""  # warm read (Check 41)
cat "$_RESEARCH_SHARED/unsupported-flag-protocol.md"
```

If `<goal>` missing or empty, stop:

```text
⚠ sweep requires a goal prompt.
Usage: /research:sweep "goal description" [--flags]
```

If extracted `<goal>` starts with `--`, treat as flag misparse — stop with `! Misparse: goal starts with '--'. Did you forget to quote the goal or omit it? Usage: /research:sweep "goal description" [--flags]`

### Step S2: Non-interactive plan

First, load plan mode step definitions below — only the **P-P1 through P-P3** range (P-P0, P-P4, agent resolution and notes are not used by sweep) — then execute steps **P-P1, P-P2, P-P2b and P-P3** with overrides (P-P0 skipped — `<goal>` always text string).

**Out-path handoff** — P-P0 (skipped) is the only writer of the sentinel P-P2b reads for its overwrite check; without it P-P2b tests `program.md` even when `--out` redirects the write. The block below loads the range, then writes that sentinel from the S1 `--out` value, so a failed load never leaves it behind:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/plan/SKILL.md" --between '### Step P-P1:' '### Step P-P4:' || exit $?
IFS= read -r _OUT < "${TMPDIR:-/tmp}/sweep-out-path-${CSID}" 2>/dev/null || _OUT=""
printf '%s\n' "$_OUT" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/research-plan-out-arg-${CSID}" - || exit $?;  # empty = P-P2b default program.md, same as P-P0
```

Load prints nothing or exits non-zero → resolution failed or plan step headings renamed; stop with `! sweep: cannot load plan/SKILL.md P-P1–P-P3 — research plugin path unresolved.` Never improvise P-P1–P-P3.

**Gates overridden in sweep** — the inlined plan steps ask these questions; sweep accepts planning defaults and S1 owns the single overwrite decision. J4 execution approval is not overridden:

- **J4 execution approval**: ask separately for metric and guard execution unless explicitly skipped. Within one sweep run, reuse approval across refine iterations only while command text, compute route and network setting are byte-identical; any change asks again. Script changes also require renewed approval per judge J4. Never reuse approval from another sweep or standalone judge invocation.

- **P-P1 scope guard**: goal not an optimization goal → stop with `! sweep: goal does not look like an optimization goal (expects "Reduce X" / "Increase Y"). Rephrase and re-run.` — no question. Stop is terminal: print that line plus at most one redirect line naming the better-fit skill or agent, then end the reply — never answer, review, or list findings for the off-domain request inline, not even labelled "for reference" or "not sweep output".

- **P-P2 dry-run failure**: save the full error and proposed corrections in the config artifact, mark it **INCOMPLETE**, print `! sweep: evaluator dry-run failed — config INCOMPLETE; run /research:plan interactively to repair.` with the artifact path, and stop — no question; do NOT proceed to P-P2b, P-P3 or S3. This replaces P-P2's failure-confirmation question, never waives the failed dry-run.

- **P-P2b overwrite and advisor questions**: treat `OUTPUT_EXISTS` as false. An advisor `ok: false` → print `sweep: advisor note → <headline>` with the suggestions path and continue to P-P3; the S3 judge gate checks the written program.

- **P-P2 compute route and device lack**: plan's accelerator rule and device-lack check apply with these changes: no question is asked (drop the `accelerator hint:` confirmation line), the resolver block below replaces plan's (it adds S1's flag), and device-lack evidence applies only when no S1 compute flag (`--colab`, `--compute`) was given and a keyword hint matched. For CUDA, check that the probe printed `LOCAL_ACCEL=none` and the failure output names the missing device. A TPU or XLA backend error meets plan's device-error criterion regardless of `LOCAL_ACCEL` and sets `accelerator` to `tpu`; an error specifically naming CUDA follows the CUDA rule. On either kind of device-lack evidence, write the accelerator for the missing family, apply plan's accelerator rule to `compute`, run the resolver block again and continue when it prints `COMPUTE=colab`. A local fallback keeps the dry-run failure, which stops as INCOMPLETE (the P-P2 dry-run failure bullet above).

> Include P-P2b analysis in S2 synthesis — P-P2b findings are scoped hypotheses needing consolidation into program.md written by P-P3; skipping P-P2b drops hypothesis context from generated program.

Compute resolves through `colab_call.py resolve-compute`: the CLI flag first, then the program `compute` other than the template default `local`, then the `accelerator` rule; `off`, declined and unavailable fall back to local with the one `WARNING=` line, and only an explicit flag or `compute: colab` makes Colab required. Sweep resolves at P-P2, before the evaluator dry-run, with S1's flag. <!-- policy-sibling: plugins/cc_research/skills/run/SKILL.md, plugins/cc_research/skills/plan/SKILL.md, plugins/cc_research/skills/judge/SKILL.md — resolver rule sentence restated verbatim in each; keep in sync, tests/skills/test_colab_compute_contract.py pins it (plugins/CLAUDE.md §Policy Duplication Marker). -->

Substitute only closed-set values, never raw program text: `COMPUTE_FLAG` with the S1 token verbatim (`--colab`, `--colab=HW` or `--compute=local|docker|colab|jobs`; empty when none was given), and `PROGRAM_COMPUTE`, `ACCELERATOR`, `PREFERRED_HW` and `COLAB_AUTO_KEY` with the proposed program values as in plan. Skip the block when `accelerator` is `none` and `compute` is not `colab` and S1 gave no Colab flag (`--colab`, `--colab=HW`, `--compute=colab`): the route is the flag's or the proposed `compute` (`local` when neither), with no probe and no warning, so the default path runs no substituted block. For these refused inputs, run S5 exit cleanup after printing:

- For `USAGE=error`, including unknown hardware or program values, print `! sweep: compute route refused — <the printed message>`.
- For `AVAILABLE=0` when Colab is required, print `! sweep: Colab required but unavailable — see the guidance above.`

> The resolver allocates and holds nothing, so never run `down` or a release step for it. For `NEXT=retry`, `NEXT=harvest-once` or a Bash timeout kill with no output, run the same resolver block once more before handling failure; a second such result, and every other `NEXT=`, is a resolver failure: apply this step's failure rules.

On an automatic route, if the resolver still fails with a transport error or timeout, print one `WARNING=` naming the failure and continue the local dry-run. For other unresolved routes, report the failure, skip the dry-run and run S5 exit cleanup.

On success, `COMPUTE=colab` → print `sweep: evaluator dry-run skipped (compute resolves to Colab)` and skip P-P2's dry-run; otherwise print any `WARNING=` line once and dry-run locally.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
COMPUTE_FLAG='<S1 flag or empty>'
PROGRAM_COMPUTE='<proposed compute, empty when omitted>'
ACCELERATOR='<proposed accelerator, none when unset>'
PREFERRED_HW='<proposed colab_hw or empty>'
COLAB_AUTO_KEY='<false when colab_auto is false, otherwise true>'
case "$COMPUTE_FLAG|$PROGRAM_COMPUTE|$ACCELERATOR|$PREFERRED_HW|$COLAB_AUTO_KEY" in *'<'*'>'*) echo "! BLOCKED — compute placeholders not substituted"; exit 1;; esac
case "$COMPUTE_FLAG" in ''|--colab|--colab=*|--compute=local|--compute=docker|--compute=colab|--compute=jobs) ;; *) echo "! BLOCKED — unsupported compute flag"; exit 1;; esac
case "$PROGRAM_COMPUTE" in ''|local|docker|colab|jobs) ;; *) echo "! BLOCKED — compute must be local, docker, colab or jobs"; exit 1;; esac
case "$ACCELERATOR" in ''|*[!A-Za-z0-9+]*) echo "! BLOCKED — accelerator must be none, gpu, tpu or a hardware name"; exit 1;; esac
case "$PREFERRED_HW" in *[!A-Za-z0-9+]*) echo "! BLOCKED — colab_hw must be a hardware name"; exit 1;; esac
set --; [ -n "$COMPUTE_FLAG" ] && set -- "$COMPUTE_FLAG"
[ -n "$PROGRAM_COMPUTE" ] && set -- "$@" --program-compute "$PROGRAM_COMPUTE"
python -I "$PLUGIN_ROOT/bin/colab_call.py" resolve-compute "$@" --accelerator "$ACCELERATOR" --colab-hw "$PREFERRED_HW" --colab-auto "$COLAB_AUTO_KEY"  # timeout: 180000 — availability probe runs one `colab usage` call, 60 s limit
```

**Mandatory P-P1 codebase scan** — sweep MUST execute P-P1 to derive `metric_cmd` and `guard_cmd` from codebase. Skipping P-P1 produces program.md with placeholder commands failing at run-time. P-P1 cannot complete (no detectable test runner, no benchmark scripts, no metric command candidates): mark program **INCOMPLETE**, do NOT proceed to S3 — print `! sweep: P-P1 codebase scan could not derive metric_cmd/guard_cmd from <project-root>. Program marked INCOMPLETE — manual configuration required. Run /research:plan "<goal>" interactively to configure.` and stop.

- **P-P2 (config presentation)**: Accept all auto-detected defaults without prompting. Print proposed config as informational block prefixed `sweep: auto-config →` — do NOT wait for confirmation.
- `--compute=local|docker|colab|jobs` → write the selected `compute` value into Config as an explicit choice under the P-P2 accelerator rule. For `--colab[=HW]`, write `compute: colab` and `accelerator: <HW>` from `HW=` (including `T4` for the bare flag) so Judge resolves the same hardware from the program.
- **scope_files**: derive from goal string — extract domain-relevant file patterns (e.g. goal mentioning "neural network" → `["*.py", "models/**", "train*.py"]`; goal mentioning "config" or "YAML" → `["*.yaml", "*.yml", "*.json"]`). Default `["**/*.py"]` only when goal gives no domain signals, and never when it would cover an evaluator script (a file named by the derived `metric_cmd`/`guard_cmd`): scope has no exclusion syntax and run's Phase 3 rejects any iteration touching an evaluator file, so narrow the patterns to directories that omit it (e.g. `src/**/*.py`). **Multiple keyword matches**: merge (union) all matched patterns. Always include derived `scope_files` in `sweep: auto-config →` printout — users can't correct silently wrong scope without seeing it.
- **agent_strategy**: set to value accepted by judge C9 (`auto` / `perf` / `code` / `ml` / `arch`). `--researcher`/`--architect`/`--team` control only run's R0 hypothesis passes and team dispatch — they never force a strategy (a non-ML goal with `--researcher` must not become `ml`; `arch` implementation is not a solution-architect task). Resolve from the goal and derived `metric_cmd` text, first match wins:
  - (1) goal/metric names coupling, cohesion or modularity → `"arch"`.
  - (2) else any other unambiguous run/SKILL.md keyword-heuristics class (`ml` / `perf` / `code`) → that value.
  - (3) else → `"auto"` (run infers from metric_cmd keywords).
  - Never write `"dual-agent: ..."`, `"team"`, `"researcher"`, or `"default"` — those values fail C9.
  - Record flag combination + dual-agent dispatch intent separately in `## Notes` (e.g. `dispatch: dual-agent (researcher primary + architect feasibility filter)`) so orchestration intent preserved without overriding validated `agent_strategy` field.
- **P-P3 (write program.md)**: Write to `<--out path>` if provided; else `program.md` at project root.
  - Immediately before the Write call, revalidate the resolved output path using `check_output_within_root.py "<resolved output path>" "<project-root>"` with literal paths substituted (`timeout: 5000`); stop on failure. S1 validation alone cannot cover a symlink changed during planning.
  - Output path exists: P-P3's own AskUserQuestion overwrite gate is bypassed for sweep — already resolved by the S1 guard (see Step S1) before S2 began. Write program.md directly; do not re-prompt.

Print on completion:

```text
sweep: plan → <output path> ✓
```

### Step S3: Judge + refinement loop

Load judge mode step definitions — the same call writes the boundary-1 compaction contract first — no decision sits between "program written" and "load judge", so they ride one turn. The load starts at the `## Judge Mode` heading and runs to the end of the file (J1–J6 and notes); the frontmatter, objective, compaction and Agent Resolution sections are not used — sweep's own Agent Resolution already wrote the `research-shared` sentinel:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# boundary 1: after S2 plan written (compaction-contract.md)
_SWEEP_TOKEN='<active-sweep-token>'
case "$_SWEEP_TOKEN" in ''|'<'*) echo "! BLOCKED — sweep token not substituted"; exit 1;; esac
_TOKEN_FILE="${TMPDIR:-/tmp}/sweep-active-token-${CSID}"
[ -f "$_TOKEN_FILE" ] && [ ! -L "$_TOKEN_FILE" ] && IFS= read -r _ACTIVE_SWEEP < "$_TOKEN_FILE" && [ "$_SWEEP_TOKEN" = "$_ACTIVE_SWEEP" ] || { echo "! BLOCKED — sweep token missing or changed since entry"; exit 1; }
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" keep '<sweep-arguments-sha256>' >/dev/null || { echo "! BLOCKED — cannot refresh sweep keep items"; exit 1; }  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" output '<sweep-arguments-sha256>' || { echo "! BLOCKED — cannot refresh sweep output path"; exit 1; }  # timeout: 5000
IFS= read -r _OUT < "${TMPDIR:-/tmp}/sweep-out-path-${CSID}" && [ -n "$_OUT" ] || { echo "! BLOCKED — sweep output path missing"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel sweep-keep-items "research:sweep" "judge-gate (after S2 plan written)" "n/a" "program-path=${_OUT}, sweep-token=${_SWEEP_TOKEN}" "S3 judge+refinement loop against ${_OUT}" -- calls_ahead=60 "drop=S1 probe output and S2 plan drafting" || exit $?  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/compaction_boundary.py"  # timeout: 60000 — prints the Boundary step, then the foundry gate decision; follow it
TMPDIR="${TMPDIR:-/tmp}"
if [ -x /usr/bin/cygpath ]; then TMPDIR=$(python -I "$PLUGIN_ROOT/bin/sweep_keep_path.py" --shell-temp "$TMPDIR") || exit $?; fi
export TMPDIR
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared >/dev/null || { echo "! BLOCKED — cannot resolve shared judge prompts"; exit 1; }  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" judge '<sweep-arguments-sha256>' >/dev/null || exit $?  # timeout: 5000 — re-derives judge-skip-validation from this invocation's flags: S2's project commands ran since S1 and could have changed it
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/judge/SKILL.md" --from '## Judge Mode' || exit $?
```

Load prints nothing / "No such file or directory" → resolution failed; stop with `! sweep: cannot load judge/SKILL.md — research plugin path unresolved.` A non-zero exit is the same failed load, unless `write_skill_contract:` names a failed contract write: fix that path and re-run the block. Never improvise J1–J6: the judge gate is the only check between an auto-generated program and the S5 campaign.

**Inlined judge under `cat`**: `$ARGUMENTS` is empty in the loaded blocks, and J1's `parse-skill-flags.py --keep-state judge` would clear sweep's compaction contract. Skip J1's **Flag parsing** and **Unsupported flag check** (S1 ran both): S3 refreshed the validation flag (`judge-skip-validation`, with `--inlined` so sweep's contract survives). Skip J6's final `write_skill_contract.py --clear` block on every iteration. Only sweep's exit cleanup clears the live sweep contract. J3's boundary block self-skips only when its substituted active token matches, so sweep's own contract stays live.

Use the S2 path from the transcript for every J1, Edit and S5 handoff. Each refresh checks the original capture against the S1 digest before using it. Each S3 contract refreshes keep items in the contract writer's native temp directory and the output path in the shell's temp directory, which can differ under Git Bash. A refresh or token failure is terminal.

Before **every** return to J1 after J4, including a retry without edits or a judge restart, run this block first. J3 loads its prompts before checking the validation note. Substitute the entry token and S1 digest. Stop on any nonzero exit.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# refresh before re-judge — J4 could redirect the next J3 prompt load or change the validation choice
_SWEEP_TOKEN='<active-sweep-token>'
case "$_SWEEP_TOKEN" in ''|'<'*) echo "! BLOCKED — sweep token not substituted"; exit 1;; esac
_TOKEN_FILE="${TMPDIR:-/tmp}/sweep-active-token-${CSID}"
[ -f "$_TOKEN_FILE" ] && [ ! -L "$_TOKEN_FILE" ] && IFS= read -r _ACTIVE_SWEEP < "$_TOKEN_FILE" && [ "$_SWEEP_TOKEN" = "$_ACTIVE_SWEEP" ] || { echo "! BLOCKED — sweep token missing or changed since entry"; exit 1; }
case "$_ACTIVE_SWEEP" in ''|*[!A-Za-z0-9._/-]*) echo "! BLOCKED — invalid sweep token before re-judge"; exit 1;; esac
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" judge '<sweep-arguments-sha256>' >/dev/null || { echo "! BLOCKED — cannot refresh sweep validation flags"; exit 1; }  # timeout: 5000
TMPDIR="${TMPDIR:-/tmp}"
if [ -x /usr/bin/cygpath ]; then TMPDIR=$(python -I "$PLUGIN_ROOT/bin/sweep_keep_path.py" --shell-temp "$TMPDIR") || exit $?; fi
export TMPDIR
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared >/dev/null || { echo "! BLOCKED — cannot resolve shared judge prompts"; exit 1; }  # timeout: 5000
```

Initialize `REFINE_ITER = 0`, `MAX_REFINE = 3`, `NO_FIXES_ITER = 0`.

Repeat up to `MAX_REFINE` times:

1. Increment `REFINE_ITER`. Run judge mode (J1–J6 from the `judge/SKILL.md` loaded above) against program file.

   - Pass `--skip-validation` if user provided it; else include validation (J4), preserving its per-command approval gate and the reuse rule above. On every refinement, compare J3's printed `SKIP_VALIDATION_NOTE` with the original S1 request before dispatch. If they differ, stop and rerun the S3 validation flag refresh with the original arguments before retrying J3.
   - Capture J6 verdict and judge report path (`JUDGE_REPORT`).
   - The `Codex:` header field of an earlier iteration's judge report reads `codex-blocked:quota` (J5a quota stop) → make no further `bridge:review` call in this sweep run: skip J5a's Codex pass and record `codex-blocked:quota` again in that field, so the latest `JUDGE_REPORT` still carries the stop; the refine loop continues Claude-only. Only that header field counts: the token anywhere else in a report (findings, quoted program text, Codex output) never starts a stop.

2. Print: `` sweep: judge iteration `REFINE_ITER`/`MAX_REFINE` → `VERDICT`  ``

3. **If `APPROVED`** — exit loop, outcome `approved`.

4. **If `BLOCKED`** — exit loop, outcome `blocked`. No fix attempt — BLOCKED = fundamental design flaw requiring human redesign.

5. **If `NEEDS-REVISION`**:

   - `REFINE_ITER < MAX_REFINE`:
     - Read `JUDGE_REPORT`. Extract `### Required Changes` section.

     - `### Required Changes` section absent: increment `NO_FIXES_ITER`. `NO_FIXES_ITER >= 2` (two consecutive judge runs returning NEEDS-REVISION without `### Required Changes` section): exit loop with outcome `judge-report-malformed` and print `! sweep: judge emitted NEEDS-REVISION but report contains no Required Changes section in 2 consecutive iterations — possible judge formatting issue. Inspect <JUDGE_REPORT>.` Invoke `AskUserQuestion` — (a) `proceed to run anyway` · (b) `abort`. On (a): proceed to S5. On (b): print follow-up hint and stop. Otherwise (NO_FIXES_ITER < 2): print `sweep: judge report missing Required Changes section — re-judging without edits (NO_FIXES_ITER=N)` and continue loop (re-judge with unchanged file).

     - Present: reset `NO_FIXES_ITER = 0`. Apply each fix to program file via Edit tool.

       - **Always re-read program file before each sequential Edit call; never assume file content stable between tool calls** — earlier Edits in batch may have shifted line offsets or modified surrounding context; stale `old_string` from judge report may no longer match.
       - Count applied fixes as `N_FIXES`; track failures as `N_FAILS`. Any Edit call fails (old_string not found or not unique): increment `N_FAILS`, continue remaining fixes.
       - After all fixes attempted: `N_FAILS > 0` → print `⚠ N_FAILS edit(s) failed — file may have changed since judge run; re-judging with partial fixes (N_FIXES applied)`. `N_FIXES == 0` AND `N_FAILS > 0` → print `! All edits failed — re-judging without changes (edit conflict; check program file manually)`.
       - Print: `sweep: applied N_FIXES fix(es) to <program path> — re-judging`

     - **Refresh compaction contract now** — fixes for this iteration applied, so contract can truthfully assert them. Substitute literal `REFINE_ITER`, `MAX_REFINE`, `NO_FIXES_ITER`, `VERDICT`, `JUDGE_REPORT` values tracked (fill-in template like judge-report tokens, not verbatim-run block — counters are prose loop state, not shell vars):

       ```bash
       # WHY: no post-fix refresh → compaction here resumes boundary-1 (pre-loop), re-judges from iter 1. Placed after fixes so "applied through iteration N" holds.
       PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
       export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
       case "<REFINE_ITER>|<MAX_REFINE>|<NO_FIXES_ITER>|<VERDICT>|<JUDGE_REPORT>" in *'<'*'>'*) echo "! BLOCKED — contract placeholders not substituted"; exit 1;; esac
       _SWEEP_TOKEN='<active-sweep-token>'
       case "$_SWEEP_TOKEN" in ''|'<'*) echo "! BLOCKED — sweep token not substituted"; exit 1;; esac
       _TOKEN_FILE="${TMPDIR:-/tmp}/sweep-active-token-${CSID}"
       [ -f "$_TOKEN_FILE" ] && [ ! -L "$_TOKEN_FILE" ] && IFS= read -r _ACTIVE_SWEEP < "$_TOKEN_FILE" && [ "$_SWEEP_TOKEN" = "$_ACTIVE_SWEEP" ] || { echo "! BLOCKED — sweep token missing or changed since entry"; exit 1; }
       python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" keep '<sweep-arguments-sha256>' >/dev/null || { echo "! BLOCKED — cannot refresh sweep keep items"; exit 1; }  # timeout: 5000
       python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" output '<sweep-arguments-sha256>' || { echo "! BLOCKED — cannot refresh sweep output path"; exit 1; }  # timeout: 5000
       IFS= read -r _OUT < "${TMPDIR:-/tmp}/sweep-out-path-${CSID}" && [ -n "$_OUT" ] || { echo "! BLOCKED — sweep output path missing"; exit 1; }
       python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel sweep-keep-items "research:sweep" "judge+refinement loop (S3, iteration <REFINE_ITER>/<MAX_REFINE> — fixes applied)" "n/a" "program-path=${_OUT}, sweep-token=${_SWEEP_TOKEN}, refine-iter=<REFINE_ITER>, no-fixes-iter=<NO_FIXES_ITER>, last-verdict=<VERDICT>, judge-report=<JUDGE_REPORT>" "re-judge ${_OUT} (it carries the fixes applied through iteration <REFINE_ITER>) → continue loop; do NOT reset REFINE_ITER. Exit on APPROVED/BLOCKED or REFINE_ITER==MAX_REFINE." -- calls_ahead=30 "drop=judge prompts and agent output" || exit $?  # timeout: 5000
       python -I "$PLUGIN_ROOT/bin/compaction_boundary.py"  # timeout: 60000 — prints the Boundary step, then the foundry gate decision; follow it
       ```

     - Continue next iteration (loop item 1 will re-judge).
   - `REFINE_ITER == MAX_REFINE` — exit loop, outcome `unresolved`.

> **Safety net**: loop edits modify `<program path>` in place; the S1 overwrite gate (P-P3's own gate is bypassed for sweep, see S2 P-P3 note) already secured user authorization before S2 wrote the file. Recover prior file from git if needed.

Substitute literal `VERDICT` and `JUDGE_REPORT` values tracked by the loop (fill-in template, same convention as the mid-loop block above — counters and verdict are prose loop state, never shell vars; `${_OUT}` stays shell-expanded):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# boundary 2: after S3 judge loop settles verdict (compaction-contract.md)
case "<VERDICT>|<JUDGE_REPORT>" in *'<'*'>'*) echo "! BLOCKED — contract placeholders not substituted"; exit 1;; esac
_SWEEP_TOKEN='<active-sweep-token>'
case "$_SWEEP_TOKEN" in ''|'<'*) echo "! BLOCKED — sweep token not substituted"; exit 1;; esac
_TOKEN_FILE="${TMPDIR:-/tmp}/sweep-active-token-${CSID}"
[ -f "$_TOKEN_FILE" ] && [ ! -L "$_TOKEN_FILE" ] && IFS= read -r _ACTIVE_SWEEP < "$_TOKEN_FILE" && [ "$_SWEEP_TOKEN" = "$_ACTIVE_SWEEP" ] || { echo "! BLOCKED — sweep token missing or changed since entry"; exit 1; }
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" keep '<sweep-arguments-sha256>' >/dev/null || { echo "! BLOCKED — cannot refresh sweep keep items"; exit 1; }  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" output '<sweep-arguments-sha256>' || { echo "! BLOCKED — cannot refresh sweep output path"; exit 1; }  # timeout: 5000
IFS= read -r _OUT < "${TMPDIR:-/tmp}/sweep-out-path-${CSID}" && [ -n "$_OUT" ] || { echo "! BLOCKED — sweep output path missing"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel sweep-keep-items "research:sweep" "run-gate (after S3 judge+refinement)" "n/a" "program-path=${_OUT}, sweep-token=${_SWEEP_TOKEN}, judge-verdict=<VERDICT>, judge-report=<JUDGE_REPORT>" "S4 gate on verdict → S5 run program if approved" -- calls_ahead=20 "drop=judge loop prompts, fixes and agent output" || exit $?  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/compaction_boundary.py"  # timeout: 60000 — prints the Boundary step, then the foundry gate decision; follow it
```

> A `<REFINE_ITER>`, `<MAX_REFINE>`, `<NO_FIXES_ITER>`, `<VERDICT>` or `<JUDGE_REPORT>` placeholder surviving into either contract block aborts it with `! BLOCKED` before anything is written — substitute and re-run the block; a missing contract means the verdict is unsettled, never `approved`.

### Step S4: Gate on loop outcome

| Outcome | Action |
| -- | -- |
| `approved` | Print `sweep: plan approved (REFINE_ITER/MAX_REFINE iteration(s)) ✓` → proceed to S5 |
| `blocked` | Print `sweep: judge → BLOCKED ✗`; show all critical findings from report; print follow-up hint; stop |
| `unresolved` | Print `sweep: judge unresolved after MAX_REFINE iterations ✗`; keep the full remaining Required Changes in `<last report path>`, then print that list once as the last reply text before calling `AskUserQuestion` — do NOT write options as plain text. The question text carries a plain summary (remaining-change count, headline, `→ <last report path>`, "Unresolved — how to proceed?"), at most 6 plain lines (target 600 characters, hard cap 1,500), no table, pipe layout, or code fence. Options have one-line descriptions and no previews; preserve order and keep the recommended option second: (a) label `proceed to run anyway` — run despite the listed changes; (b) label `fix manually then re-run` — stop for manual fixes; (c) label `abort` — stop the sweep. If `a`, proceed to S5; if `b` or `c`, print follow-up hint and stop |
| `judge-report-malformed` | S3 already invoked `AskUserQuestion` with (a) proceed / (b) abort and handled the answer — S4 is a no-op for this outcome (S3 already proceeded to S5 or stopped). |

Follow-up hint (blocked or unresolved):

```text
Fix the issues above in <program path>, then:
  /research:judge <program path>          ← re-validate
  /research:run <program path>            ← run when approved
  /research:sweep "revised goal" [flags]  ← re-sweep from scratch
```

### Step S5: Run

Load run mode step definitions. The load drops only the frontmatter and objective (everything through the `</objective>` line); constants, Agent Resolution, R0–R7, the mode sections and notes all stay. Execute run's Agent Resolution block first: it writes the `research-run-skill-dir` sentinel that every `modes/` load in the steps below reads:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/run/SKILL.md" --after '</objective>' || exit $?
```

Load fails → stop with `! sweep: cannot load run/SKILL.md — research plugin path unresolved.` Never improvise R1–R7: S5 executes and commits against the user's repo.

Run Default Mode (R1–R7 from the `run/SKILL.md` loaded above) passing program file from S2 as the first positional argument, plus all flags.

**Run-args handoff** — run's R1 flag blocks fall back to sweep's goal text if the active token differs. Substitute the entry token and the S1 digest. The helper uses the original validated output path and forwarded flags, including `--keep "<items>"` verbatim. It also forwards the parsed `--keep` option separately so R1 never reads keep items from a quoted path. This block checks the token and replaces any J4-written arguments before the first read. Run it before R1, including on resume, and stop on failure. Sweep's exit cleanup removes the handoff on completion or any earlier stop:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_SWEEP_TOKEN='<active-sweep-token>'
case "$_SWEEP_TOKEN" in ''|'<'*) echo "! BLOCKED — sweep token not substituted"; exit 1;; esac
_TOKEN_FILE="${TMPDIR:-/tmp}/sweep-active-token-${CSID}"
[ -f "$_TOKEN_FILE" ] && [ ! -L "$_TOKEN_FILE" ] && IFS= read -r _ACTIVE_SWEEP < "$_TOKEN_FILE" && [ "$_SWEEP_TOKEN" = "$_ACTIVE_SWEEP" ] || { echo "! BLOCKED — sweep token missing or changed since entry"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/sweep-run-args-${CSID}" || { echo "! BLOCKED — cannot reset the sweep run arguments"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/sweep-run-keep-${CSID}" || { echo "! BLOCKED — cannot reset the sweep keep option"; exit 1; }
python -I "$PLUGIN_ROOT/bin/sweep_judge_flags.py" --from-file "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" run '<sweep-arguments-sha256>' || { echo "! BLOCKED — cannot store the sweep run arguments"; exit 1; }
# Run's resolver can use native TEMP while R1 reads Git Bash's /tmp.
TMPDIR="${TMPDIR:-/tmp}"
if [ -x /usr/bin/cygpath ]; then TMPDIR=$(python -I "$PLUGIN_ROOT/bin/sweep_keep_path.py" --shell-temp "$TMPDIR") || exit $?; fi
export TMPDIR
python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared >/dev/null || { echo "! BLOCKED — cannot resolve shared run instructions"; exit 1; }  # timeout: 5000
```

> Forward same flags accepted at Step S1 (`--colab[=HW]`, `--compute`, `--team`, `--codex`, `--researcher`, `--architect`, `--journal`, `--hypothesis <path>`, `--keep "<items>"`).

> **Flag-forwarding invariant**: any of `--journal` / `--hypothesis` set at sweep entry MUST appear in S5 run invocation. Dropping them silently breaks resume continuity and hypothesis queue.

> **`--team` and interactivity**: `--team` passed → sweep semi-interactive — run mode Phase B presents user confirmation gate before Phase C. Gate cannot be bypassed from sweep context; sweep pauses and waits. Expected behavior.

**Quota stop carried into the run** — when the `Codex:` header field of the last `JUDGE_REPORT` reads `codex-blocked:quota` (that field only, as in S3; the token elsewhere in the report never counts), run this block once, right after run's R1 writes the run-id sentinel and before R2, so run's Phase 2c and R7 skip Codex on the stored stop (`modes/codex-copilot.md` quota gate). The forwarded `--codex` stays; the run report shows the co-pilot as off by the S3 quota stop, with no Codex pass run (`block` stores the stop without counting a pass):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_ID < "${TMPDIR:-/tmp}/research-run-id-${CSID}" 2>/dev/null || RUN_ID=""
[ -n "$RUN_ID" ] || { echo "! BLOCKED — sweep: run-id sentinel missing; run R1 first"; exit 1; }
python -I "$PLUGIN_ROOT/bin/codex_state.py" block --state ".experiments/state/${RUN_ID}/codex-state"  # timeout: 5000 — stores codex_blocked for the new run; codex_iter stays 0; prints CODEX_BLOCKED=true
```

On completion, standard R6 terminal summary printed. Also prepend:

```text
sweep: complete — plan → judge → run pipeline finished
sweep: Codex off — codex-blocked:quota in S3 judge; no Codex call ran after it  [only when S3 recorded it]
```

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# sweep exit cleanup — both handoffs must not leak into later standalone skills
_CLEANUP_STATUS=0
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --clear || _CLEANUP_STATUS=$?  # clear contract — sweep pipeline complete (compaction-contract.md §Lifecycle)  # timeout: 5000
_KEEP_PATH=$(python -I "$PLUGIN_ROOT/bin/sweep_keep_path.py") || _CLEANUP_STATUS=$?  # timeout: 5000 — resolve in the same native temp directory as the contract writer
if [ -n "$_KEEP_PATH" ]; then python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --remove "$_KEEP_PATH" || _CLEANUP_STATUS=$?; fi  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --remove "${TMPDIR:-/tmp}/sweep-arguments-${CSID}" "${TMPDIR:-/tmp}/sweep-out-path-${CSID}" "${TMPDIR:-/tmp}/sweep-run-args-${CSID}" "${TMPDIR:-/tmp}/sweep-run-keep-${CSID}" "${TMPDIR:-/tmp}/sweep-active-token-${CSID}" || exit $?  # handoff sentinels must not leak into a later direct run; a blocked path never stops the rest  # timeout: 5000
exit "$_CLEANUP_STATUS"
```

</workflow>

<notes>

- **Overwrite gate** (S1): output path exists → resolved once via S1's AskUserQuestion — P-P3's own overwrite gate is bypassed for sweep to avoid double-prompting; no silent `.bak` rename + overwrite. Pipeline exemption applies to non-interactive CI pipelines only, not user-initiated sweeps. Use git to recover prior file if needed.
- **`--journal` and `--hypothesis` forwarded when present**: both flags pass through to S5 verbatim; sweep never strips them. `--journal` requires `--researcher` or `--architect` (validated at run R2). `--hypothesis <path>` preloads hypothesis queue.
- **Interactivity**: J4 requires per-command execution approval unless validation is skipped; overwrite and unresolved-judge gates also remain. With `--team`, Team mode Phase B presents an additional user confirmation gate before Phase C — sweep pauses and waits. Expected; sweep cannot bypass Phase B gate. In automated/CI contexts where interaction impossible, avoid `--team` flag or pre-confirm via gate prompt manually; no `--auto` flag to suppress Phase B — by design (Phase B reviews potentially risky parallel agent decisions).
- **`--skip-validation`**: passes through to judge step (S3). Useful for cross-machine workflows where metric/guard commands run only on target machine.
- **Metric direction conventions** (S2 auto-config): `direction: lower` for loss/error/latency metrics (loss, error_rate, mse, mae, latency, time); `direction: higher` for quality metrics (accuracy, f1, precision, recall, auc, throughput). Goal string ambiguous → use run/SKILL.md R1's `## Metric` parsing default (`direction: higher`), note assumption in config comment.

</notes>
