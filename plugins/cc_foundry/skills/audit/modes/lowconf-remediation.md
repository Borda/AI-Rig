<!-- file: lowconf-remediation.md — consumers: modes/steps-4-5-7.md (Step 5b) -->

For each slug where `Score` < **0.80**, run three passes in two waves: A first; B and C in parallel once A's `<slug>-rerun.md` exists, since both read it. Slugs still run in parallel with each other.

**Fan-out ceiling**: when MORE THAN 8 slugs score \<0.80, do NOT run per-slug passes (4 spawns × N is unbounded) — instead spawn ONE consolidated **foundry:curator** re-run covering all low-confidence slugs (batched prompt listing every slug + its `Gaps:` block, one combined `<RUN_DIR>/lowconf-batch-rerun.md`) plus one Codex pass over same batch when available; run pass B (docs check) only for slugs whose gaps explicitly cite schema/docs uncertainty. Systematically low confidence signals a rubric or curator problem, not N independent file problems — remediate once, not N×4 times.

**Batch consumer**: after the batch re-run exists:

- Use it as the input for the single batch Codex pass, sent with this brief (it carries no gap text, so its size does not grow with the slug count): "Review the findings in `<RUN_DIR>/lowconf-batch-rerun.md`. Challenge each finding: real? severity correct? missed issues? Read each source file it names." Save its compact findings/status to `<RUN_DIR>/codex-recheck-lowconf-batch.md`.
- Selected per-slug docs checks read their source's section in that batch report.
- After those passes return or time out, spawn one **batch mini-consolidator** to merge `<RUN_DIR>/lowconf-batch-rerun.md`, `codex-recheck-lowconf-batch.md` and the selected `docs-recheck-<slug>.md` files.
- It writes `<RUN_DIR>/lowconf-batch-remediation.md` for the `aggregate.md` remediation section and stages net-new Step 5 rows to `<RUN_DIR>/summary.jsonl.lowconf-batch.rec`.
- Do not spawn per-slug mini-consolidators on the batch route.
- The shared append call below consumes that staging file after the batch mini-consolidator returns.

**Health monitoring** (CLAUDE.md §6): SKILL.md Step 3 deadline protocol — in each wave's spawn response Write that wave's watch file — `$RUN_DIR/agent-watch-lowconf-a.tsv`, then `$RUN_DIR/agent-watch-lowconf-b.tsv` (one row per spawned pass, its output file, `600`; C is a `Skill()` call, no row); on each notification run the Step 3 `agent_watch.py` block once. Notification without output → mark `timed_out` now, surface with ⏱ in final report; never a waiting tool.

**A — Double-reasoning pass** (curator re-run with gaps called out):

Spawn **foundry:curator** with the prior report and its `Gaps:` block:

> "Re-audit `<original-source-file>` targeting these specific gaps from the prior pass: `<Gaps block content>`. Address each gap explicitly — do not repeat prior findings verbatim; focus on what was uncertain. Write updated findings to `<RUN_DIR>/<slug>-rerun.md`. End your full findings file with a `## Confidence` block per quality-gates.md format (Score, Gaps, Refinements). Return ONLY: `{\"status\":\"done\",\"file\":\"<path>\",\"findings\":N,\"confidence\":0.N,\"summary\":\"...\"}`"

**B — Docs consultation** (verify findings against current Claude Code schema):

Spawn **foundry:web-explorer**:

> "Fetch current Claude Code docs for `[agent|skill|hook]` schema — navigate from `https://code.claude.com/docs/en/` to the `[sub-agents|skills|hooks]` page. Verify that findings about frontmatter fields or documented behavior in `<RUN_DIR>/<slug>-rerun.md` are accurate against current docs. List any corrections. Write to `<RUN_DIR>/docs-recheck-<slug>.md`. End your full findings file with a `## Confidence` block per quality-gates.md format (Score, Gaps, Refinements). Return ONLY: `{\"status\":\"done\",\"file\":\"<path>\",\"corrections\":N,\"confidence\":0.N,\"summary\":\"<one-line>\"}`"

**C — Codex adversarial pass** (requires `bridge@borda-ai-rig`):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/codex_run_status.py" --state-dir "${TMPDIR:-/tmp}/audit-state-${CSID}"  # timeout: 5000
```

If `CODEX_AVAILABLE=true`, resolve every placeholder in the following review brief, render `<Gap texts>` as the `Gaps:` entries with every `(-0.NN)` deduction and score removed (the deductions reveal the prior score and would anchor the peer), then pass that entire rendered brief to `Skill(skill="bridge:review", args="...")`; apply SKILL.md §Bridge quota stop to its result, which turns this pass off for every remaining slug:

> "Review the findings for `<original-source-file>`. Open gaps from the prior pass: `<Gap texts>`. Challenge each finding: real? severity correct? missed issues? Read source file + the findings in prior report `<RUN_DIR>/<slug>-rerun.md`."

`bridge:review` runs read-only and writes no audit file: the orchestrator Writes the returned compact envelope's findings and status to `<RUN_DIR>/codex-recheck-<slug>.md` with the Write tool, retaining its artifact link for supporting detail; a non-`complete` bridge status is a coverage gap, so the mini-consolidator sees the unreviewed scope. Never assume the compact reply contains full Markdown or a Confidence block.

If `CODEX_AVAILABLE=false`: log `[Step 5b] bridge@borda-ai-rig is <status> — adversarial pass skipped.`, with `<status>` the printed `CODEX_STATUS=` value (a failed call with no such line: `unknown`). Include note in final report `## Confidence` section.

**After all three passes complete** for a slug on the per-slug route:

- Spawn **foundry:curator** mini-consolidator to merge `<slug>-rerun.md`, `docs-recheck-<slug>.md`, `codex-recheck-<slug>.md`, write `<RUN_DIR>/lowconf-<slug>-remediation.md` with reconciled findings (promoted corrections, confirmed findings, refuted findings) for the `### Low-Confidence Remediation — <slug>` section of `aggregate.md`.
- Net-new findings (absent from `summary.jsonl` by `file` + `line` + `one_line`) go to `<RUN_DIR>/summary.jsonl.<slug>.rec` — Write tool, one JSON line per finding in the Step 5 schema; the mini-consolidator never rewrites `summary.jsonl` itself.
- Parallel slugs each stage their own `.rec` and never write shared `aggregate.md`.

**After every slug's mini-consolidator has returned** (or timed out), append all staged findings in one call — `append_ledger.py` sweeps every `summary.jsonl.<slug>.rec` in name order, terminates each line, and deletes the staged files; nothing staged is a no-op:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RUN_DIR < "${TMPDIR:-/tmp}/audit-state-${CSID}/run-dir" 2>/dev/null || _RUN_DIR=""
[ -n "$_RUN_DIR" ] || { echo "! BLOCKED — audit run-dir sentinel missing; staged summary.jsonl.*.rec left in place"; exit 1; }
python -I "$PLUGIN_ROOT/bin/append_ledger.py" "$_RUN_DIR/summary.jsonl" --run-root "$_RUN_DIR"  # timeout: 5000
```

The same append boundary applies after the batch mini-consolidator. Then run this fixed append block once to add the completed `lowconf-*-remediation.md` sections (including `lowconf-batch-remediation.md`) to `aggregate.md`, preserving its existing findings and Confidence block without an orchestrator Read/Write round trip. The source remediation files remain available; record missing/timed-out passes as gaps.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _RUN_DIR < "${TMPDIR:-/tmp}/audit-state-${CSID}/run-dir" 2>/dev/null || _RUN_DIR=""
[ -n "$_RUN_DIR" ] || { echo "! BLOCKED — audit run-dir sentinel missing; remediation files left in place"; exit 1; }
python -I "$PLUGIN_ROOT/bin/append_ledger.py" "$_RUN_DIR/aggregate.md" --run-root "$_RUN_DIR" --from "$_RUN_DIR"/lowconf-*-remediation.md  # timeout: 5000
```
