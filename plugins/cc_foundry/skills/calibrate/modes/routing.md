<!-- Step 1 in SKILL.md dispatches to this mode file. Steps here continue from Step 2. -->

<!-- loads: routing-pipeline-prompt.md -->

## Mode: routing

> **Codex integration: disabled.** Problem gen + scoring Claude-only. Routing tests orchestrator dispatch logic — scoring deterministic binary match (`selected == expected`). Codex lacks agent system internals context for realistic routing problems.

Routing accuracy test: measures how accurately `general-purpose` orchestrator picks correct `subagent_type` for synthetic task prompts. Not per-agent quality benchmark; included in `all`. Use explicit `routing` target to isolate.

Thresholds (from SKILL.md constants): `ROUTING_ACCURACY_THRESHOLD=0.90`, `ROUTING_HARD_THRESHOLD=0.80`.

### Step 2: Spawn routing pipeline subagent

Mark "Calibrate routing" in_progress. Load routing pipeline template via Bash (not Read tool — Bash grant is version-proof):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r LOCAL_MODE < "${TMPDIR:-/tmp}/calibrate-state-${CSID}/local-mode" 2>/dev/null || LOCAL_MODE="false"
if [ "$LOCAL_MODE" = "true" ]; then
    python -I "$PLUGIN_ROOT/bin/load_mode.py" calibrate templates routing-pipeline-prompt.md --local --fallback-source  # timeout: 5000
else
    python -I "$PLUGIN_ROOT/bin/load_mode.py" calibrate templates routing-pipeline-prompt.md --fallback-source  # timeout: 5000
fi
```

Substitute `<N>` (5 fast, 10 full), `<TIMESTAMP>`, `<MODE>`, and `<CHILD_BATCH>` with `1`. Spawn **single** `general-purpose` pipeline subagent with `model="sonnet"` within SKILL.md's session-wide spawn budget, using the substituted template — handles all phases internally. Proceed to Step 3.

Run dir: `.reports/calibrate/<TIMESTAMP>/routing/`

### Report format (Step 3 output)

When target is `routing`, replace standard combined report table with:

```markdown
## Routing Calibration — <date> — <MODE>

| Metric           | Value      | Status |
|------------------|------------|--------|
| Routing accuracy | N/M (XX%)  | ≥90% ✓ / 80–90% ~ / <80% ⚠ |
| Hard accuracy    | N/M (XX%)  | ≥80% ✓ / <80% ⚠ |
| Confusion errors | N          | 0 ✓ / >0 list pairs |
| Specialist misses | X/M (XX%) | 0 ✓ / >0 ⚠ fallback picked over a specialist |
| Over-routing     | X/G (XX%)  | 0 ✓ / >0 ⚠ specialist picked for a fallback task |
```

Flag routing accuracy < 0.90 or hard accuracy < 0.80 with ⚠. Misses and over-routing carry no verdict threshold; any non-zero count is flagged for description review. Print confused pair details from routing report's Confused Pairs section. Mark "Calibrate routing" completed.

Verdict `incomplete` (empty agent roster — pipeline Phase 1 hard stop): omit table, print `⚠ routing — no agent roster resolved; accuracy not measured`. Never substitute a number for an unmeasured run.

Verdict `incomplete` with gap `resolver unavailable`: omit table and print `⚠ routing — resolver unavailable; accuracy not measured`.

### Follow-up chain

Routing accuracy < 0.90 or hard accuracy < 0.80: update descriptions for confused pairs, then `/foundry:calibrate routing` to verify. Max 3 re-run cycles; still below threshold after third: surface persistent confusion pairs to user for manual review.

Proposals written to: `.reports/calibrate/<TIMESTAMP>/routing/benchmark-report.md` — Proposals section has targeted wording per confused pair.
