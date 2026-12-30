<!-- loads: vitality-report.md -->

<workflow>

Task rules for this mode:

- **Task hygiene**: follow `agent-resolution.md` §Task hygiene loaded by SKILL.md.
- **Zero bookkeeping-only turns**: every `TaskCreate`/`TaskUpdate` below rides in the response that carries the next real tool call (one phase's `completed` with the next phase's first call), without additional timing exceptions.
- **Task tracking**: TaskCreate tasks for each major phase before starting, all in one response: "Step 1 Data Fetch", "Step 2 Axis Scoring (3 parallel)", "Step 3 Assemble Scores", "Step 4 Report", "Step 5 Codex Review", "Step 6 Adversarial Rework Loop", "Step 7 Terminal Output"; mark each in_progress/completed as you go.
- **In `--quick` mode** (QUICK_MODE=true): omit the "Step 5 Codex Review" and "Step 6 Adversarial Rework Loop" tasks — they are skipped.

## Step 1 — Data Fetch

**Task tracking**: mark "Step 1 Data Fetch" in_progress before spawning.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload GH_OWNER/GH_REPO (Check 41, set by analyse/SKILL.md)
IFS= read -r GH_OWNER < "${TMPDIR:-/tmp}/analyse-gh-owner-${CSID}" 2>/dev/null || GH_OWNER=""
IFS= read -r GH_REPO < "${TMPDIR:-/tmp}/analyse-gh-repo-${CSID}" 2>/dev/null || GH_REPO=""
mkdir -p .reports/analyse/vitality  # timeout: 5000
TODAY=$(TZ=UTC date +%Y-%m-%d)  # timeout: 5000
RUN_TS=$(TZ=UTC date +%Y-%m-%dT%H-%M-%SZ)  # timeout: 5000
DATA_FILE=".reports/analyse/vitality/raw-data-${GH_OWNER}-${GH_REPO}-${TODAY}.jsonl"
PARTIAL_A=".reports/analyse/vitality/partial-A-${GH_OWNER}-${GH_REPO}-${RUN_TS}.json"
PARTIAL_B=".reports/analyse/vitality/partial-B-${GH_OWNER}-${GH_REPO}-${RUN_TS}.json"
PARTIAL_C=".reports/analyse/vitality/partial-C-${GH_OWNER}-${GH_REPO}-${RUN_TS}.json"
SCORES_FILE=".reports/analyse/vitality/scores-${GH_OWNER}-${GH_REPO}-${RUN_TS}.json"
# persist (Check 41)
printf '%s\n' "$GH_OWNER" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-gh-owner-${CSID}" - || exit $?
printf '%s\n' "$GH_REPO" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-gh-repo-${CSID}" - || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-data-file-${CSID}" -- "$DATA_FILE" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-partial-a-${CSID}" -- "$PARTIAL_A" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-partial-b-${CSID}" -- "$PARTIAL_B" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-partial-c-${CSID}" -- "$PARTIAL_C" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-scores-file-${CSID}" -- "$SCORES_FILE" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-run-ts-${CSID}" -- "$RUN_TS" || exit $?
```

**Spawn**:

> **Agent budget** — follow `agent-resolution.md` §Agent budget loaded by SKILL.md.

> `Agent(subagent_type="oss:gh-scraper", name="gh-scraper", description="Fetch repo vitality data", prompt="Fetch raw GitHub vitality data using the caller's session sentinels.")`

In the spawn response write `<WATCH_DIR>/agent-watch-fetch.tsv` (`gh-scraper<TAB>$DATA_FILE<TAB>1800`, path expanded), end the turn, and resume on the completion notification (SKILL.md §Health monitoring — no polling). Verify `$DATA_FILE` exists and non-empty. The envelope's coverage fields come from `bin/assemble_vitality_data.py`, not the agent's judgement:

- `status: "done"` → proceed.
- `status: "partial"` → proceed, but name every `missing_required` dataset in the report's data-gaps note and terminal summary, and carry the envelope `confidence` (≤0.70) as a cap on overall confidence — never treat it as done.
- `status: "error"` → stop Step 2; surface the envelope `error`.

TaskUpdate "Step 1 Data Fetch" completed, riding with the next step's first call.

## Step 2 — Parallel Axis Scoring

**Task tracking**: mark "Step 2 Axis Scoring (3 parallel)" in_progress.

Spawn all 3 `oss:repo-warden` agents simultaneously in single response:

> `Agent(subagent_type="oss:repo-warden", name="repo-warden-A", description="Score axes 1, 2, 5, 6", prompt="AXIS_GROUP=A")`
>
> `Agent(subagent_type="oss:repo-warden", name="repo-warden-B", description="Score axes 4, 7, 8", prompt="AXIS_GROUP=B")`
>
> `Agent(subagent_type="oss:repo-warden", name="repo-warden-C", description="Score axes 3, 9", prompt="AXIS_GROUP=C")`

**Health monitoring** — SKILL.md §Health monitoring.

- In this spawn response write `<WATCH_DIR>/agent-watch-score.tsv` with one row per agent (`repo-warden-A<TAB>$PARTIAL_A<TAB>1800`, same for B and C, paths expanded).
- Follow SKILL.md §Health monitoring for the wait discipline.
- At each completion notification, parse the returned envelope before checking for a partial file or running the SKILL.md watch block:
  1. `status: "declined"` → surface `declined` and its `reason`, including a Step 1 missing-sentinel failure; no partial file is expected, so do not label it `timed_out`. Stop before Step 3 assembly and report the affected group and input to repair.
  2. Otherwise run the watch block: `timed_out`, or a notification without its partial file → read the tail of any partial output; surface with ⏱ now.

Collect all 3 agents' results on their notifications. Verify all 3 partial files exist: `$PARTIAL_A`, `$PARTIAL_B`, `$PARTIAL_C`.

TaskUpdate "Step 2 Axis Scoring (3 parallel)" completed.

## Step 3 — Assemble Scores

**Task tracking**: mark "Step 3 Assemble Scores" in_progress.

Read all 3 partial files using Read tool. Merge into unified `$SCORES_FILE`:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _OSS_SHARED < "${TMPDIR:-/tmp}/analyse-oss-shared-${CSID}" 2>/dev/null || _OSS_SHARED=""
[ -z "$_OSS_SHARED" ] && _OSS_SHARED="plugins/cc_oss/skills/_shared"
SCORING_FILE="$_OSS_SHARED/vitality-scoring.md"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-scoring-file-${CSID}" -- "$SCORING_FILE" || exit $?;  # persist (Check 41)
```

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload vars (Check 41)
IFS= read -r PARTIAL_A < "${TMPDIR:-/tmp}/vitality-partial-a-${CSID}" 2>/dev/null || PARTIAL_A=""
IFS= read -r PARTIAL_B < "${TMPDIR:-/tmp}/vitality-partial-b-${CSID}" 2>/dev/null || PARTIAL_B=""
IFS= read -r PARTIAL_C < "${TMPDIR:-/tmp}/vitality-partial-c-${CSID}" 2>/dev/null || PARTIAL_C=""
IFS= read -r SCORING_FILE < "${TMPDIR:-/tmp}/vitality-scoring-file-${CSID}" 2>/dev/null || SCORING_FILE=""
IFS= read -r SCORES_FILE < "${TMPDIR:-/tmp}/vitality-scores-file-${CSID}" 2>/dev/null || SCORES_FILE=""
python -I "$PLUGIN_ROOT/bin/assemble_vitality_scores.py" \
    "$PARTIAL_A" "$PARTIAL_B" "$PARTIAL_C" "$SCORING_FILE" "$SCORES_FILE"  # timeout: 15000
```

Extract variables from `$SCORES_FILE` for use in Steps 4–7:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload SCORES_FILE (Check 41)
IFS= read -r SCORES_FILE < "${TMPDIR:-/tmp}/vitality-scores-file-${CSID}" 2>/dev/null || SCORES_FILE=""
python -I "$PLUGIN_ROOT/bin/extract_vitality_vars.py" --keep-state vitality-vars "$SCORES_FILE" || exit $?  # timeout: 5000
IFS= read -r ANALYSIS_NOW < "${TMPDIR:-/tmp}/vitality-vars-analysis-now-${CSID}" 2>/dev/null || ANALYSIS_NOW=""
IFS= read -r OVERALL_CONFIDENCE < "${TMPDIR:-/tmp}/vitality-vars-overall-confidence-${CSID}" 2>/dev/null || OVERALL_CONFIDENCE=""
IFS= read -r HEALTH_SCORE_PCT < "${TMPDIR:-/tmp}/vitality-vars-health-score-pct-${CSID}" 2>/dev/null || HEALTH_SCORE_PCT=""
IFS= read -r AXIS3_202_PENDING < "${TMPDIR:-/tmp}/vitality-vars-axis3-202-pending-${CSID}" 2>/dev/null || AXIS3_202_PENDING=""
IFS= read -r TOTAL_PASSES < "${TMPDIR:-/tmp}/vitality-vars-total-passes-${CSID}" 2>/dev/null || TOTAL_PASSES=""
IFS= read -r CONFIDENCE_HISTORY < "${TMPDIR:-/tmp}/vitality-vars-confidence-history-${CSID}" 2>/dev/null || CONFIDENCE_HISTORY=""
IFS= read -r AXIS1_SCORE < "${TMPDIR:-/tmp}/vitality-vars-axis1-score-${CSID}" 2>/dev/null || AXIS1_SCORE=""
IFS= read -r AXIS1_CONF < "${TMPDIR:-/tmp}/vitality-vars-axis1-conf-${CSID}" 2>/dev/null || AXIS1_CONF=""
IFS= read -r AXIS1_STATUS < "${TMPDIR:-/tmp}/vitality-vars-axis1-status-${CSID}" 2>/dev/null || AXIS1_STATUS=""
IFS= read -r AXIS1_SIGNAL < "${TMPDIR:-/tmp}/vitality-vars-axis1-signal-${CSID}" 2>/dev/null || AXIS1_SIGNAL=""
IFS= read -r WEIGHT_1 < "${TMPDIR:-/tmp}/vitality-vars-weight-1-${CSID}" 2>/dev/null || WEIGHT_1=""
IFS= read -r AXIS2_SCORE < "${TMPDIR:-/tmp}/vitality-vars-axis2-score-${CSID}" 2>/dev/null || AXIS2_SCORE=""
IFS= read -r AXIS2_CONF < "${TMPDIR:-/tmp}/vitality-vars-axis2-conf-${CSID}" 2>/dev/null || AXIS2_CONF=""
IFS= read -r AXIS2_STATUS < "${TMPDIR:-/tmp}/vitality-vars-axis2-status-${CSID}" 2>/dev/null || AXIS2_STATUS=""
IFS= read -r AXIS2_SIGNAL < "${TMPDIR:-/tmp}/vitality-vars-axis2-signal-${CSID}" 2>/dev/null || AXIS2_SIGNAL=""
IFS= read -r WEIGHT_2 < "${TMPDIR:-/tmp}/vitality-vars-weight-2-${CSID}" 2>/dev/null || WEIGHT_2=""
IFS= read -r AXIS3_SCORE < "${TMPDIR:-/tmp}/vitality-vars-axis3-score-${CSID}" 2>/dev/null || AXIS3_SCORE=""
IFS= read -r AXIS3_CONF < "${TMPDIR:-/tmp}/vitality-vars-axis3-conf-${CSID}" 2>/dev/null || AXIS3_CONF=""
IFS= read -r AXIS3_STATUS < "${TMPDIR:-/tmp}/vitality-vars-axis3-status-${CSID}" 2>/dev/null || AXIS3_STATUS=""
IFS= read -r AXIS3_SIGNAL < "${TMPDIR:-/tmp}/vitality-vars-axis3-signal-${CSID}" 2>/dev/null || AXIS3_SIGNAL=""
IFS= read -r WEIGHT_3 < "${TMPDIR:-/tmp}/vitality-vars-weight-3-${CSID}" 2>/dev/null || WEIGHT_3=""
IFS= read -r AXIS4_SCORE < "${TMPDIR:-/tmp}/vitality-vars-axis4-score-${CSID}" 2>/dev/null || AXIS4_SCORE=""
IFS= read -r AXIS4_CONF < "${TMPDIR:-/tmp}/vitality-vars-axis4-conf-${CSID}" 2>/dev/null || AXIS4_CONF=""
IFS= read -r AXIS4_STATUS < "${TMPDIR:-/tmp}/vitality-vars-axis4-status-${CSID}" 2>/dev/null || AXIS4_STATUS=""
IFS= read -r AXIS4_SIGNAL < "${TMPDIR:-/tmp}/vitality-vars-axis4-signal-${CSID}" 2>/dev/null || AXIS4_SIGNAL=""
IFS= read -r WEIGHT_4 < "${TMPDIR:-/tmp}/vitality-vars-weight-4-${CSID}" 2>/dev/null || WEIGHT_4=""
IFS= read -r AXIS5_SCORE < "${TMPDIR:-/tmp}/vitality-vars-axis5-score-${CSID}" 2>/dev/null || AXIS5_SCORE=""
IFS= read -r AXIS5_CONF < "${TMPDIR:-/tmp}/vitality-vars-axis5-conf-${CSID}" 2>/dev/null || AXIS5_CONF=""
IFS= read -r AXIS5_STATUS < "${TMPDIR:-/tmp}/vitality-vars-axis5-status-${CSID}" 2>/dev/null || AXIS5_STATUS=""
IFS= read -r AXIS5_SIGNAL < "${TMPDIR:-/tmp}/vitality-vars-axis5-signal-${CSID}" 2>/dev/null || AXIS5_SIGNAL=""
IFS= read -r WEIGHT_5 < "${TMPDIR:-/tmp}/vitality-vars-weight-5-${CSID}" 2>/dev/null || WEIGHT_5=""
IFS= read -r AXIS6_SCORE < "${TMPDIR:-/tmp}/vitality-vars-axis6-score-${CSID}" 2>/dev/null || AXIS6_SCORE=""
IFS= read -r AXIS6_CONF < "${TMPDIR:-/tmp}/vitality-vars-axis6-conf-${CSID}" 2>/dev/null || AXIS6_CONF=""
IFS= read -r AXIS6_STATUS < "${TMPDIR:-/tmp}/vitality-vars-axis6-status-${CSID}" 2>/dev/null || AXIS6_STATUS=""
IFS= read -r AXIS6_SIGNAL < "${TMPDIR:-/tmp}/vitality-vars-axis6-signal-${CSID}" 2>/dev/null || AXIS6_SIGNAL=""
IFS= read -r WEIGHT_6 < "${TMPDIR:-/tmp}/vitality-vars-weight-6-${CSID}" 2>/dev/null || WEIGHT_6=""
IFS= read -r AXIS7_SCORE < "${TMPDIR:-/tmp}/vitality-vars-axis7-score-${CSID}" 2>/dev/null || AXIS7_SCORE=""
IFS= read -r AXIS7_CONF < "${TMPDIR:-/tmp}/vitality-vars-axis7-conf-${CSID}" 2>/dev/null || AXIS7_CONF=""
IFS= read -r AXIS7_STATUS < "${TMPDIR:-/tmp}/vitality-vars-axis7-status-${CSID}" 2>/dev/null || AXIS7_STATUS=""
IFS= read -r AXIS7_SIGNAL < "${TMPDIR:-/tmp}/vitality-vars-axis7-signal-${CSID}" 2>/dev/null || AXIS7_SIGNAL=""
IFS= read -r WEIGHT_7 < "${TMPDIR:-/tmp}/vitality-vars-weight-7-${CSID}" 2>/dev/null || WEIGHT_7=""
IFS= read -r AXIS8_SCORE < "${TMPDIR:-/tmp}/vitality-vars-axis8-score-${CSID}" 2>/dev/null || AXIS8_SCORE=""
IFS= read -r AXIS8_CONF < "${TMPDIR:-/tmp}/vitality-vars-axis8-conf-${CSID}" 2>/dev/null || AXIS8_CONF=""
IFS= read -r AXIS8_STATUS < "${TMPDIR:-/tmp}/vitality-vars-axis8-status-${CSID}" 2>/dev/null || AXIS8_STATUS=""
IFS= read -r AXIS8_SIGNAL < "${TMPDIR:-/tmp}/vitality-vars-axis8-signal-${CSID}" 2>/dev/null || AXIS8_SIGNAL=""
IFS= read -r WEIGHT_8 < "${TMPDIR:-/tmp}/vitality-vars-weight-8-${CSID}" 2>/dev/null || WEIGHT_8=""
IFS= read -r AXIS9_SCORE < "${TMPDIR:-/tmp}/vitality-vars-axis9-score-${CSID}" 2>/dev/null || AXIS9_SCORE=""
IFS= read -r AXIS9_CONF < "${TMPDIR:-/tmp}/vitality-vars-axis9-conf-${CSID}" 2>/dev/null || AXIS9_CONF=""
IFS= read -r AXIS9_STATUS < "${TMPDIR:-/tmp}/vitality-vars-axis9-status-${CSID}" 2>/dev/null || AXIS9_STATUS=""
IFS= read -r AXIS9_SIGNAL < "${TMPDIR:-/tmp}/vitality-vars-axis9-signal-${CSID}" 2>/dev/null || AXIS9_SIGNAL=""
IFS= read -r WEIGHT_9 < "${TMPDIR:-/tmp}/vitality-vars-weight-9-${CSID}" 2>/dev/null || WEIGHT_9=""
HEALTH_DISPLAY="${HEALTH_SCORE_PCT}%"
[ "$HEALTH_SCORE_PCT" != "-1" ] || HEALTH_DISPLAY="--"
echo "[vitality] scorer complete: health=${HEALTH_DISPLAY} conf=${OVERALL_CONFIDENCE} passes=${TOTAL_PASSES}"
```

TaskUpdate "Step 3 Assemble Scores" completed.

## Step 4 — Report Generation

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload GH_OWNER/GH_REPO (Check 41) — empty pair names an unfindable report
IFS= read -r GH_OWNER < "${TMPDIR:-/tmp}/vitality-gh-owner-${CSID}" 2>/dev/null || GH_OWNER=""
IFS= read -r GH_REPO < "${TMPDIR:-/tmp}/vitality-gh-repo-${CSID}" 2>/dev/null || GH_REPO=""
# --quick: reload from Step1 flag parse (Check 41) — skips Steps 5+6 (codex review, adversarial loop)
IFS= read -r QUICK_MODE < "${TMPDIR:-/tmp}/analyse-quick-mode-${CSID}" 2>/dev/null || QUICK_MODE="false"
python -I "$PLUGIN_ROOT/bin/build_vitality_paths.py" --owner "$GH_OWNER" --repo "$GH_REPO" --quick "$QUICK_MODE"  # timeout: 75000
```

> `--quick` note: in quick mode the single-pass scorecard is un-reviewed — confidence carries a −0.10 review Gap (Confidence anchor below) and the report's Adversarial Review section records "skipped (--quick)". Rerun without `--quick` for a merge/release-grade assessment.

Resolve template path (installed cache first, source tree fallback):

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload _OSS_ANALYSE (Check 41; cold-resolved once by parent analyse/SKILL.md)
IFS= read -r _OSS_ANALYSE < "${TMPDIR:-/tmp}/analyse-oss-analyse-${CSID}" 2>/dev/null || _OSS_ANALYSE=""
[ -z "$_OSS_ANALYSE" ] && _OSS_ANALYSE="plugins/cc_oss/skills/analyse"
REPORT_TPL="$_OSS_ANALYSE/templates/vitality-report.md"
```

**Structural signals (optional, codemap)** — populate the template's `### Structural Constraints` block from index-wide data:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload _OSS_ANALYSE (Check 41)
IFS= read -r _OSS_ANALYSE < "${TMPDIR:-/tmp}/analyse-oss-analyse-${CSID}" 2>/dev/null || _OSS_ANALYSE=""
[ -z "$_OSS_ANALYSE" ] && _OSS_ANALYSE="plugins/cc_oss/skills/analyse"
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_ANALYSE/modes/codemap-signals.md"  # timeout: 5000
```

Run its **Detect** block (loaded above), then **Signal B** (open-PR conflict/duplicate candidates) and **Signal C** (Structural Constraints).

- Signal B fetches changed-file lists for open PRs (bounded by `PR_FILES_CAP`), does pairwise file overlap, and — when `CM_ENABLED=true` — lists per PR the high-coupling modules it touches (per-module `coupled` ranking, never a PR pair); surface `PRSET_CANDIDATES` direct pairs and those rows in report.
- Signal C uses parsed `central[]` / `collision_count` / `degraded` / `stale` to fill template's `### Structural Constraints` bullets.
- `CM_ENABLED=false`:
  - Signal B still runs direct file-overlap layer (no codemap needed);
  - Signal C fills Structural Constraints block with single "structural index unavailable" bullet — never leave empty, never block.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
mkdir -p .reports/analyse/vitality  # timeout: 5000
# reload _OSS_ANALYSE/REPORT_TPL (Check 41)
IFS= read -r _OSS_ANALYSE < "${TMPDIR:-/tmp}/analyse-oss-analyse-${CSID}" 2>/dev/null || _OSS_ANALYSE=""
[ -z "$_OSS_ANALYSE" ] && _OSS_ANALYSE="plugins/cc_oss/skills/analyse"
REPORT_TPL="$_OSS_ANALYSE/templates/vitality-report.md"
cat "$REPORT_TPL"  # timeout: 5000
```

Full report structure (loaded above). Write `$REPORT_FILE` using that structure as scaffold — substitute every `{VARIABLE}` placeholder. Values come from three places, none of them interchangeable:

- `REPORT_FILE`, `REPORT_TIMESTAMP`, `SKILL_VERSION`, `REPORT_COMMIT`, `CODEX_AVAILABLE`, `REPORT_AGENTS_YAML` — read off `build_vitality_paths.py` stdout in Step 4 as `KEY=value` lines. `REPORT_AGENTS_YAML` is the block between `REPORT_AGENTS_YAML<<END` and the closing `END`, inserted verbatim. These are **not** shell variables; `$SKILL_VERSION` expands to nothing.
- `GH_OWNER`, `GH_REPO` — shell variables, re-read from sentinels at the top of Step 4.
- `TOTAL_PASSES`, `CONFIDENCE_HISTORY` — filled from the Step 6 loop as prose.

The header line `**Skill:** oss:analyse v{SKILL_VERSION} · **Commit:** {REPORT_COMMIT} · **Generated:** {REPORT_TIMESTAMP}` is gated by `hooks/enforce-analyse-header.js` and ships to the user — a blank value fails the gate. Do not print full analysis to terminal.

## Step 5 — Codex Independent Repo Review · Step 6 — Adversarial Rework Loop

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r QUICK_MODE < "${TMPDIR:-/tmp}/analyse-quick-mode-${CSID}" 2>/dev/null || QUICK_MODE="false"
```

**When `$QUICK_MODE` = `true`**: skip both steps entirely — do NOT read either mode file below. Set the report's Independent Codex Review section to "skipped (--quick)" and replace the `## Adversarial Review` placeholder with "skipped (--quick) — single-pass scorecard, un-reviewed; rerun without --quick for a reviewed assessment". Proceed directly to Step 7.

**Otherwise**:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload _OSS_ANALYSE (Check 41)
IFS= read -r _OSS_ANALYSE < "${TMPDIR:-/tmp}/analyse-oss-analyse-${CSID}" 2>/dev/null || _OSS_ANALYSE=""
[ -z "$_OSS_ANALYSE" ] && _OSS_ANALYSE="plugins/cc_oss/skills/analyse"
# per-repo + per-run dir: a date-only dir let a same-day or other-repo run reuse stale iter verdicts/.done sentinels
IFS= read -r GH_OWNER < "${TMPDIR:-/tmp}/vitality-gh-owner-${CSID}" 2>/dev/null || GH_OWNER=""
IFS= read -r GH_REPO < "${TMPDIR:-/tmp}/vitality-gh-repo-${CSID}" 2>/dev/null || GH_REPO=""
IFS= read -r RUN_TS < "${TMPDIR:-/tmp}/vitality-run-ts-${CSID}" 2>/dev/null || RUN_TS=""
[ -n "$GH_OWNER" ] && [ -n "$GH_REPO" ] && [ -n "$RUN_TS" ] || { echo "! BLOCKED — vitality owner/repo/run-ts sentinels missing; cannot key REVIEW_DIR (rerun Step 1)"; exit 1; }
REVIEW_DIR=".reports/analyse/vitality/${GH_OWNER}-${GH_REPO}/${RUN_TS}-review"
REWORK_ITER=0
REWORK_MAX=2
CODEX_STATUS=$(python -I "$PLUGIN_ROOT/bin/check_bridge.py" --status 2>/dev/null || echo "absent")  # timeout: 5000
_CR=$'\r'; CODEX_STATUS=${CODEX_STATUS%$_CR}  # native Windows Python ends the line with CR, which command substitution keeps
[ "$CODEX_STATUS" = "available" ] && CODEX_AVAILABLE=1 || CODEX_AVAILABLE=0
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-review-dir-${CSID}" -- "$REVIEW_DIR" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-rework-iter-${CSID}" -- "$REWORK_ITER" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-rework-max-${CSID}" -- "$REWORK_MAX" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/vitality-codex-available-${CSID}" -- "$CODEX_AVAILABLE" || exit $?
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_ANALYSE/modes/vitality-codex-review.md"  # timeout: 5000
```

Execute its steps (Step 5), then:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload _OSS_ANALYSE (Check 41)
IFS= read -r _OSS_ANALYSE < "${TMPDIR:-/tmp}/analyse-oss-analyse-${CSID}" 2>/dev/null || _OSS_ANALYSE=""
[ -z "$_OSS_ANALYSE" ] && _OSS_ANALYSE="plugins/cc_oss/skills/analyse"
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_ANALYSE/modes/vitality-adversarial-rework.md"  # timeout: 5000
```

Execute its steps (Step 6) — each returns here to the next in sequence.

> loads: vitality-codex-review.md
>
> loads: vitality-adversarial-rework.md

## Step 7 — Terminal Summary Output

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload _OSS_SHARED (Check 41; set by parent analyse/SKILL.md)
IFS= read -r _OSS_SHARED < "${TMPDIR:-/tmp}/analyse-oss-shared-${CSID}" 2>/dev/null || _OSS_SHARED=""
cat "$_OSS_SHARED/terminal-summaries.md"  # timeout: 5000
```

Compact block format (loaded above). File absent → warn "run /foundry:setup — printing plain terminal output instead."

**Hook-enforced**: on `Stop`, `hooks/enforce-analyse-header.js` requires the matching full header table in the final reply after the answer once `$REPORT_FILE` exists; the write must therefore produce the report. Build the delivery block below, never print it earlier.

<!-- policy-sibling: plugins/cc_oss/skills/analyse/modes/thread.md (report write: same enforce-analyse-header.js Stop-check paragraph) -->

Build compact delivery block — not printed here; delivered once in the final reply after the answer per SKILL.md Step 6a (`REPLY_MODE=true` → final reply after Step 7's last tool call), opening with the report's `---` header as a `Field | Value` table. Then three sections: header, exec summary, simplified scorecard. Axis rows must appear in numeric order 1–9; never reorder by score, weight, or status:

```markdown
# Repo Vitality — {GH_OWNER}/{GH_REPO}
**Skill:** oss:analyse v{SKILL_VERSION} · **Commit:** {REPORT_COMMIT} · **Generated:** {REPORT_TIMESTAMP}
**Passes:** {TOTAL_PASSES}/5 · confidence: {OVERALL_CONFIDENCE} (history: {CONFIDENCE_HISTORY colons→commas})
```

_(Omit Passes line when TOTAL_PASSES=1 — no retry loop needed.)_

```markdown
---

## Executive Summary

{2–3 sentences: overall health verdict, single top strength, single top risk. Example: "Project is in healthy condition (72%) with strong CI/CD and responsive maintainers. Contributor bus factor of 1 is the primary risk — a single maintainer departure could stall development. Dependency update automation is absent, leaving security hygiene dependent on manual effort."}

**Health Score:** {XX}% {🟢/🟡/🔴} · {N} healthy · {N} warning · {N} critical · {N} unavailable (⚪)
When `HEALTH_SCORE_PCT=-1`, render `**Health Score:** -- ⚪ — every axis unavailable`; never append `%` or assign a health band.

_(Band by rule, the axis score bands applied to the printed percentage, rounded to one decimal: 🟢 ≥ 70% · 🟡 40–69.9% · 🔴 < 40%. When OVERALL_CONFIDENCE < 0.7 prefix this line with: `⚠ LOW CONFIDENCE ({OVERALL_CONFIDENCE:.2f}) — directional only`)_
**Aggregate:**   {XX}% (mean main + Codex) — omit line when CODEX_AVAILABLE=0 or Step 5 left no Codex score (timed out, or blocked by quota)
**Rework:**      {REWORK_ITER} iteration(s) — omit line when REWORK_ITER=0
**Top Risk:**    {Axis N name (conf X.XX) — most urgent finding, one line. Exactly one axis: worst band first (🔴 over 🟡), then higher axis weight, then lower score, then lower axis number; never a combined multi-axis risk. The report Summary names the same axis.}
→ {REPORT_FILE}

---

| # | Axis                 | Score | Status   | Key Signal |
|---|----------------------|-------|----------|------------|
| 1 | Responsiveness       | N.N   | 🟢/🟡/🔴 | median issue Xd, PR Xd; X% ≤7d |
| 2 | Maintenance activity | N.N   | 🟢/🟡/🔴 | last commit Xd, X commits/30d |
| 3 | Contributor health   | N.N   | 🟢/🟡/🔴 | bus factor N, retention X% |
| 4 | Issue & PR health    | N.N   | 🟢/🟡/🔴 | stale X%, close X, review cov X% |
| 5 | CI/CD & code quality | N.N   | 🟢/🟡/🔴 | N/5 checks, CI pass X% |
| 6 | Documentation        | N.N   | 🟢/🟡/🔴 | N/9 checkpoints |
| 7 | Governance           | N.N   | 🟢/🟡/🔴 | N/7 files, active maint X/Y |
| 8 | Security posture     | N.N   | 🟢/🟡/🔴 | dep-config: yes/no, alerts: N or 403 |
| 9 | Trajectory           | N.N   | 🟢/🟡/🔴 | pool ±N%, TTM Xd→Yd, P90 Zd, dep-bump X% |
|   | **Total Score**      | **XX%** | 🟢/🟡/🔴 | — |

---
```

For ⚪ axes: show `--` in Score/Status columns; append below closing `---`:

```text
⚠ Axis {N} ({name}, wt {X}%) unavailable — score normalized over {M}/9 axes
```

If Axis 3 specifically ⚪: `⚠ Axis 3 (contributor health, wt 10%) unavailable — rerun in 5–10 min for full score`.

**Post-table validation (mandatory)**: after printing the scorecard, verify: (a) exactly 9 data rows appear with axis numbers 1–9, (b) no axis number repeated. Any duplicate or omission = immediately reprint the corrected full table before any other output. Never omit an axis row — even when data missing, show `--` in Score/Status.

Block must begin with `# Repo Vitality — {GH_OWNER}/{GH_REPO}` title and close with `---` on own line. Do not print full analysis to terminal. Full Conf/Weight columns and per-axis detail in report file only.

**Confidence anchor** (SKILL.md Step 6b): the response's `## Confidence` block assesses this scorecard.

- Start **Score** at `OVERALL_CONFIDENCE`, the mean per-axis `conf` that `bin/vitality_extract.py` derives from listed degraders only (`vitality-scoring.md` §Confidence — Listed Degraders Only), and carry `1.0 − OVERALL_CONFIDENCE` as one Gap naming the lowest-conf axes.
- Score = `OVERALL_CONFIDENCE` minus the deductions below, so the Gaps sum to `1.0 − Score`.

Deduct further only for a condition listed below; any other gap, including one that only *could* change a band, the Health Score or the Top Risk, is `(-0.00)`:

- a `partial` fetch envelope: cap Score at 0.70 (Step 1)
- each ⚪ axis: −0.05
- each extractor value disputed in Steps 5–6 that moves a band: −0.05
- Steps 5–6 not run in full mode: −0.10; a run whose contract excludes Steps 5–6 (no spawns allowed) records them as a `(-0.00)` Gap instead
- `--quick` (review skipped by design): −0.10

Every other gap stays `(-0.00)`: small samples, truncation, data inconsistencies, scoring-method limits (hand scoring, unre-derived clause logic), degrader interpretation and judgement labels. A Gap whose own text says the band stays is `(-0.00)` by definition.

</workflow>

<notes>

- **Parallel scoring**: Group A (Axes 1,2,5,6), Group B (Axes 4,7,8), Group C (Axes 3→9) run simultaneously. Each extracts its metrics from DATA_FILE independently via `bin/vitality_extract.py` (never the Read tool — one dataset per line, long lines truncate) — no shared state between scorer agents. Assembler merges after all 3 complete.
- **Rework loop**: max 2 iterations. Rework agents get MINIMAL context — only section content + raw data + the axis's group-file rubric + reviewer issue. No full report history passed. Prevents anchoring on prior flawed reasoning. Rework revises prose only: axis score, label and confidence stay as the extractor computed them (the SCORES_FILE Health Score is never recomputed after Step 3); a disputed value is noted and reported as an extractor/rubric issue.
- **Fresh adversarial agents each iteration**: spawn new Agent() each rework cycle — prior iteration's reviewer findings must NOT be in new reviewer's context. Independent assessment is the point.
- **Adversarial review mandatory in full mode** — Step 6 always runs; `foundry:challenger` always spawned; the complete repository, report path, nine-axis review criteria, output path, permission boundary, and return contract from `vitality-adversarial-rework.md` are passed to `bridge:review` when `CODEX_AVAILABLE=1`. Only skip path is `--quick` (QUICK_MODE=true), which bypasses Steps 5 and 6 for fast daily scorecard at lower confidence.
- **Parallel group discipline**: Group 2 data fetches in gh-scraper only after Group 1 resolves (needs root file list and default_branch); scoring Groups A/B/C have no such dependency — all read from DATA_FILE independently
- **Data reuse**: root-contents fetch shared by Axes 6 and 7; releases fetch shared by Axis 2 and security signals; contributor stats weeks[] shared by Axis 3 and sub-signal 9A — all written to DATA_FILE, each scorer reads what it needs
- **Caps and truncation detection**: `open_issues`, `open_prs`, `closed_prs` and `merged_prs_90d` request target+1 (e.g. `--limit 501` for 500 open issues), so a full response proves that more exist. Other capped lists request exactly the Cap in `vitality-data-schema.md`; a full response is read as truncated without proof.
  - Fixed-size samples `releases` (10), `commits_50` (50) and `ci_runs` (100) have no Cap: a full count is normal, never truncation.
  - Exception: `closed_issues` is a search capped at GitHub's 1000-result ceiling (`--limit 1000`), so 1000 returned is read as truncated without proof.
  - Exception: the `ci_workflows` registry page compares GitHub's `total_count` with the entries returned.
  - `assemble_vitality_data.py` sets `"partial": true` on the JSONL record.
  - `vitality_extract.py` applies only the truncation degraders the `vitality-scoring.md` Weights table lists (scorer copies `conf`); any other truncation goes in notes, never `conf`
- **Duplicate clustering**: flag DUPLICATE only when root = same problem (identical error/feature ask/root cause); flag RELATED when same component, distinct problems — do not conflate
- **Discussions API**: GraphQL `discussions(first:100)` sufficient for health snapshot; full pagination not needed
- **Stats 202**: contributor stats endpoint returns 202 while GitHub computes them — gh-scraper does not retry; an empty payload becomes a `202_pending` partial record; scorer Group C handles fallback from `commits_50`
- **403 on security APIs**: Dependabot and secret scanning require push access; 403 = expected; scorer Group B applies partial scoring for Axis 8; confidence 0.4; never ⚪ solely from Dependabot 403
- **Axis 1 response time**: responses by issue/PR author do not count — only first non-author comment/review contributes to response time computation
- **Code-review coverage (Axis 4)**: bot-submitted PRs (Dependabot, Renovate) excluded from both numerator and denominator — bot PRs cannot be "reviewed" in human sense and distort coverage rate
- **Star velocity**: advisory only — excluded from numeric score; page loop stops at 180d boundary via `$CUTOFF_180D`; if coverage < 30 days of stars when loop ends, mark 8B ⚪; partial data (≥30d coverage but \<180d) → note truncation and use available window for trend
- **Package registry 404**: skip sub-signal C silently — not all repos publish to PyPI/npm
- **Axis independence**: failure of one axis (API unavailable, access denied, computing) → ⚪ row in scorecard, continue with remaining axes; never block report on single axis failure
- **Codex independent review (Step 5)**: runs before adversarial review — codex assesses raw data independently, not main report; produces parallel scorecard and divergence notes; aggregate health score = mean(main, codex); when CODEX_AVAILABLE=0, note "codex unavailable — single-pass analysis only" in report section
- **bridge availability check**: `bin/check_bridge.py --status` — run before spawn; only `available` qualifies, `disabled`, `stale` and `absent` all mean no bridge, and never assume the bridge is present
- **Health Score footer row**: Score column shows weighted %; Weight column shows "100%"; Status/Key Signal/Risk left blank
- **Rework loop exit conditions**: exits when `$REWORK_VERDICT = "pass"` OR `$REWORK_ITER >= $REWORK_MAX`; always exits after 2 iterations max regardless of verdict
- **SCORES_FILE**: assembled in Step 3 by orchestrator from 3 partial files — not written by gh-scraper; gh-scraper prompt in Step 1 does NOT include SCORES_FILE
- **CI pass-rate denominator**: always `success / counted` over the newest 20 counted default-branch runs, as `vitality_extract.py` computes `ci_pass_rate_pct` (rubric checkpoint 5, `runs_sampled`).
  - Counted = completed runs of the default branch (fetched with `branch=<default>`) of a CI event — `push`, `schedule`, `workflow_dispatch`, `merge_group` — except `skipped` / `neutral` (executed no job) and `cancelled` (superseded).
  - Every other event stays out (pull-request events such as a fork PR from the fork's own `main`, `workflow_run` PR-comment bots, `dynamic` Dependabot/Copilot runs); pending runs never fetched (`status=completed`).
  - Failures, `action_required`, `timed_out` and unknown conclusions all count — never trim further to success/conclusive.
  - Report `action_required` runs as separate "workflow auth failures" note.
  - Inconsistent denominators break cross-repo Health Score comparison
- **Dependabot manifest_path classification**: before classifying alert as runtime user exposure, check `manifest_path` — `*_test.txt`, `**/test*.txt`, `**/dev*.txt`, `**/ci*.txt` = test/CI deps, not user-facing; GitHub `scope=runtime` field is unreliable for extras classification; actual runtime exposure = alert in file referenced by published extras_require; always split security finding: "N user-facing (extras/*.txt)" vs "M dev/CI-facing (*\_test.txt)"
- **CODEOWNERS activity verification**: compute CODEOWNERS active-maintainer count programmatically from commit-author data (`commits.json`/stats); never enumerate by name recognition; inactive = 0 commits in window; still counts as CODEOWNERS member but labelled "nominal"; correct list must include all commit authors who appear in CODEOWNERS, exclude those with 0 commits
- **Issue truncation framing**: when `open_issues.json` size == (`open_issues_count` − open PRs count), sample IS full population — state "all N open issues sampled"; reserve "N-cap window" framing for genuinely truncated samples only (response size == fetch limit); check: `sample_size = len(open_issues.json)`, `population = repo_meta.open_issues_count - open_prs_count`, if `sample_size >= population` → no truncation
- **Workflow count reconciliation**: when API `total_count` differs from count of YAML files in `.github/workflows/`, reconcile — API includes archived/disabled; filesystem is active only; report as "N active (M registered)" never a single ambiguous number; SAST/security claims must use filesystem count (active workflows only)
- **Bus factor confidence discounting**: when Axis 3 conf < 0.70 (e.g. stats 202 fallback), surface explicitly — add "X% of Health Score sits on low-confidence Axis 3" note. The Health Score keeps the axis at its full weight exactly as `assemble_vitality_scores.py` computes it into SCORES_FILE — confidence is reported beside the score, never folded into it or hand-adjusted
- **TTFR primary metric**: headline responsiveness metric is % of issues/PRs with zero response (silence rate); TTFR secondary — characterises responded sub-sample only; always append "(responded only, N=X)" to TTFR figure; in scorecard row show silence rate first, TTFR second; for non-responded issues TTFR = ∞, not omitted
- **Commit denominator discipline**: always use non-bot count as denominator for per-author concentration (bus factor, contributor share); phrase as "X% of non-bot commits"; never "X% of last N commits" when bots inflate N; applies to: Axis 3 bus factor, committer counts, all contributor-share metrics
- **Skill version in Health Score**: record `SKILL_VERSION` in report header; when comparing Health Scores across two reports, warn if skill versions differ — axis weights may have changed; format: "Health Score 57.7% (v0.7.1)" not bare "57.7%"; never compare bare scores across runs with different skill versions

</notes>
