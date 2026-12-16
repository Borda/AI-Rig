<!-- file: review-codemap-preflight.md — consumers: plugins/cc_develop/skills/review/SKILL.md -->

Extended scan for changed modules — runs v5 pre-flight queries per module, persists structured output to `$RUN_DIR/codemap-context.md`, and sets `codemap_available` flag for Step 3 agent spawns:

Use the dotted modules saved in `scope.target_modules` at admission. An unmappable target gets an empty list and file-read fallback. Path/directory and committed worktree reviews keep `FULL` because working-tree `diff-impact` measures a different target.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
set -o pipefail
if [ -z "${RUN_DIR:-}" ]; then IFS= read -r RUN_DIR 2>/dev/null < "${TMPDIR:-/tmp}/dev-review-run-dir-${CSID}" || [ -n "$RUN_DIR" ] || RUN_DIR=""; fi
python -I "$PLUGIN_ROOT/bin/run_record.py" check --run-dir "$RUN_DIR" --skill review || exit $?
SCOPE=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$RUN_DIR" --section scope) || exit $?
CODEMAP_CURRENCY=$(jq -ber '.codemap_currency' <<< "$SCOPE") || exit $?
if [ "$CODEMAP_CURRENCY" = "stale" ]; then export SCAN_NO_AUTOBUILD=1; fi
codemap_available=false
CODEMAP_ENABLED=$(jq -ber '.codemap_enabled | tostring' <<< "$SCOPE") || exit $?
REVIEW_ARGS=$(jq -ber '.target' <<< "$SCOPE") || exit $?
WORKTREE_ENABLED=$(jq -ber '.worktree | tostring' <<< "$SCOPE") || exit $?
IMPACT_LINE=$(jq -ber '.impact' <<< "$SCOPE") || exit $?
RANGE_BASE=$(jq -br '.range_base // "HEAD"' <<< "$SCOPE") || exit $?
RANGE_BASE=${RANGE_BASE%$_CR}
TARGET_MODULES=$(jq -ber '.target_modules | join(" ")' <<< "$SCOPE") || exit $?
if [ -n "$REVIEW_ARGS" ] || [ "$WORKTREE_ENABLED" = "true" ]; then
    IMPACT_LINE="FULL · impact unknown: review target is not the working-tree diff"
fi
if [ -z "$TARGET_MODULES" ]; then CODEMAP_ENABLED=false; echo "⚠ target modules unavailable — use file reads and FULL impact"; fi
CODEMAP_CONTEXT_STAGE=""
if [ "$CODEMAP_ENABLED" = "true" ]; then
    codemap_available=true
    CODEMAP_CONTEXT_STAGE="$RUN_DIR/codemap-context.stage.md"
    BATCH_REQ="$RUN_DIR/dev-review-codemap-batch.json-${CSID}"
    # a resumed run dir can hold an older stage: the writer replaces it, and a stage that cannot be replaced stops the block before any query
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CODEMAP_CONTEXT_STAGE" || exit $?
    # explicit target modules prevent unrelated dirty files from selecting structural context
    python -I "$PLUGIN_ROOT/bin/build_codemap_batch.py" "$BATCH_REQ" --modules "$TARGET_MODULES" || exit 1  # timeout: 5000
    BATCH_OK=false  # set true only inside the group, so a group that never ran cannot publish an empty stage as context
    {
        echo "## Structural Context (codemap-py)"
        echo
        echo "### Batched query results (one shared coverage block)"
        # stderr stays visible: a failed or timed-out batch is a reported gap, never headings that read as context
        codemap-py query --timeout 20 batch "$BATCH_REQ" && BATCH_OK=true
        if [ -z "$REVIEW_ARGS" ] && [ "$WORKTREE_ENABLED" != "true" ]; then
            echo
            echo "### Change-set blast radius (diff-impact)"
            # fn-level context batch can't give: fn-rdeps per symbol (line-range, methods), unioned test-impact, risk tiers
            if _DIFF_IMPACT_JSON=$(codemap-py query --timeout 15 diff-impact --base "$RANGE_BASE" 2>/dev/null); then
                printf '%s\n' "$_DIFF_IMPACT_JSON"
                IMPACT_LINE=$(printf '%s\n' "$_DIFF_IMPACT_JSON" | python -I "$PLUGIN_ROOT/bin/review_impact_tier.py" 2>/dev/null) || IMPACT_LINE="FULL · impact unknown: codemap unavailable"  # timeout: 300000 — batch + diff-impact + ≤12 tier fn-blast queries
            else
                echo "⚠ diff-impact query failed — change-set blast radius unknown; read the changed files" >&2
                codemap_available=false
                IMPACT_LINE="FULL · impact unknown: diff-impact query failed"
            fi
        fi
    } >> "$CODEMAP_CONTEXT_STAGE"
    if [ "$BATCH_OK" != true ]; then
        codemap_available=false
        IMPACT_LINE="FULL · impact unknown: codemap batch query failed"
        echo "⚠ codemap batch query failed — no structural context for the agents (file reads instead), impact FULL"
    fi
    if [ "$codemap_available" = false ]; then CODEMAP_CONTEXT_STAGE=""; fi
fi
jq -bcn --arg available "$codemap_available" --arg stage "$CODEMAP_CONTEXT_STAGE" --arg impact "$IMPACT_LINE" '{codemap_available: ($available == "true"), codemap_stage: $stage, impact: $impact}' |
    python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$RUN_DIR" --section scope --value-stdin || exit $?
```

Codemap context propagation in Step 3:

- A failed batch or diff-impact query records `codemap_available=false`, an empty stage and FULL impact, and prints its `⚠` line. Report the missing structural context as a gap in the review.

- `codemap_available=true` → copy `$CODEMAP_CONTEXT_STAGE` to `$RUN_DIR/codemap-context.md` once in Step 2, reusing the directory created before pre-flight. Each dimension spawn prompt gets a literal block holding only ITS slice of the batch results (the whole block in every prompt re-bills every query result to consumers that never read it; results for skipped agents injected nowhere):

  - qa unit → `uncovered` + `mock-rdeps` entries
  - doc unit → `undocumented` + `xrefs --broken` entries
  - sw-engineer → `rdeps` + `central` + `diff-impact`

  Entries whose only consumer was skipped by classification aren't injected anywhere:

  ```text
  ## Structural Context (codemap-py, codemap_available=true)
  <this agent's slice of $RUN_DIR/codemap-context.md>

  Read this section first. The payload contains a `batch` array: each entry has `cmd`, `ok`, an ordinal `index`, and `result`. Each child's `result.index` describes its own scope and completeness; the outer `index` is only a conservative summary. Retain child metadata when slicing results for agents. For successful entries passing the reuse gate, skip only equivalent structural retrieval. A valid empty list is not a failed query; failed or unjoinable children remain explicit gaps. Source and test reads for specific findings remain required.

  > Reuse gate: reuse a supplied answer only for the same project, current index, target, query and flags; skip its duplicate pre-flight call. Require success and direction-complete metadata. For batch children require `ok: true` and inspect `result.index`; `ok: false` is a failure, never an empty answer. Missing metadata, `stale`, root mismatch, degraded or incomplete results need targeted fallback. Use legacy `exhaustive: true` only when `query_complete` is absent. A valid empty list settles that scoped query; truncation does not enumerate all matches. Necessary source-body reads, test-quality checks, dynamic behavior and required independent verification remain allowed.

  **Query choice inheritance**: the orchestrator supplies the invocation’s exact enabled/currency sentinel paths in this prompt. Before every fresh shell that queries Codemap or runs a querying helper, reload those files; disabled means no queries, stale means `export SCAN_NO_AUTOBUILD=1` before the command. Retain an inherited freeze. This also applies to fallback and impact/test-selection helpers. **Bounded call budget**: symbol not covered by the batch above → up to 3 additional `codemap-py query` calls this review pass. **Hard stop on `query_complete: true`** (legacy `exhaustive: true` only when `query_complete` is absent): a result passing the reuse gate is final for its direction — no follow-up Grep/Read/query to re-confirm it.

  Per-agent priority (skip redundant reads for symbols the listed query already covers):
  - qa-specialist (Agent 2): `uncovered` + `mock-rdeps` first
  - doc-scribe (Agent 4): `undocumented` + `xrefs --broken` first
  - sw-engineer (Agent 1): `rdeps` first (importers per changed module)
  - challenger (Agent 7): unchanged — always reads source directly
  ```

- `codemap_available=false` → omit block; agents proceed with current file-read behaviour.

> Per-agent consumption guidance kept in sync with `$_DEV_SHARED/codemap-context.md` §Review-pipeline injection — update both on change.

Tier annotation for Agent 1 (sw-engineer) only: label each module's `imported_by` count — **high risk** (>20), **moderate** (5–20), **low** (\<5). Agent 1 uses this to prioritize: high `imported_by` modules warrant deeper scrutiny on API compatibility, error handling, behavioural correctness — downstream callers outside diff otherwise invisible.
