<!-- file: codemap-context.md — consumers: review/SKILL.md -->

<!-- oss:review Step 1 — executed via: > loads: modes/codemap-context.md; gated on CODEMAP_ENABLED=true -->

<!-- fragment — no <workflow> wrapper; executed inline by SKILL.md Step 1 -->

<!-- Input: CHANGED_FILES, CLEAN_ARGS, CICD_ONLY_MODE, DOCS_ONLY_MODE, DOCS_CICD_MODE (reload guards default false — missing sentinel never causes a false skip, only extra queries); Codemap enabled/currency are reloaded from review-owned sentinels below -->

<!-- Output: codemap_available, $CODEMAP_CONTEXT_STAGE; persists both to TMPDIR for Step 2 -->

### Structural context + review pre-flight (codemap-py — only if `CODEMAP_ENABLED=true`)

**Skip entire section if `CODEMAP_ENABLED=false`** — sets `codemap_available=false` for downstream agent prompts; agents fall back to file reads.

**Change-set impact at the reviewed head.** `codemap-py context` (codemap-py `structural-context-contract.md`) builds or reuses a per-head index under `${TMPDIR:-/tmp}/codemap-context`, outside every checkout, refuses a root not at the snapshot head (`--expect-head`), and writes one record with a closed-set `status`/`cause`. The impact tier comes from that record (`review_impact_tier.py --context-record`); an `unavailable` record names its cause in `Impact:`, and its text-search fallback goes into the staged context as low-confidence evidence only. Step 2 copies the record to `$RUN_DIR/codemap-structural-context.json`. Launcher exit 127 → `codemap-interpreter-unsupported`; only a launcher without the `context` command (usage exit 2, `unknown command 'context'`) keeps the earlier `diff-impact` query on this checkout's index when its full `HEAD` matches the snapshot head (otherwise `head-mismatch`); a request the command refused (usage exit 2, `invalid_context_request`) → `context-request-invalid`; any other missing record (unwritten `--out`, crash) → `query-failed`; neither ever queries this checkout's index. A freeze the caller inherited (`SCAN_NO_AUTOBUILD=1`) also forbids building the per-head index; the stale-currency freeze covers only this checkout's index.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
codemap_available=false
IFS= read -r CODEMAP_ENABLED  2>/dev/null < "${TMPDIR:-/tmp}/review-codemap-enabled-${CSID}" || CODEMAP_ENABLED="false"
IFS= read -r CODEMAP_CURRENCY  2>/dev/null < "${TMPDIR:-/tmp}/review-codemap-currency-${CSID}" || CODEMAP_CURRENCY="no_index"
# caller's own freeze binds the per-head context index too; the stale-derived export below covers only this checkout's index
_INHERITED_FREEZE="${SCAN_NO_AUTOBUILD:-0}"
if [ "$CODEMAP_CURRENCY" = "stale" ]; then export SCAN_NO_AUTOBUILD=1; fi
# $RUN_DIR made in Step2; stage to TMPDIR, copied later
CODEMAP_CONTEXT_STAGE="${TMPDIR:-/tmp}/oss-review-codemap-context-${CLEAN_ARGS}-${CSID}.md"
# reload mode flags (scope-detection.md pattern) — gates test/docs sub-batteries behind consuming agent; missing sentinel → all flags false, run everything
[ -f "${TMPDIR:-/tmp}/oss-review-mode-flags-${CLEAN_ARGS}-${CSID}" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in PR_TYPE) PR_TYPE=$_SV ;; DOCS_TYPING_MODE) DOCS_TYPING_MODE=$_SV ;; TESTS_CI_MODE) TESTS_CI_MODE=$_SV ;; CICD_ONLY_MODE) CICD_ONLY_MODE=$_SV ;; DOCS_ONLY_MODE) DOCS_ONLY_MODE=$_SV ;; DOCS_CICD_MODE) DOCS_CICD_MODE=$_SV ;; esac; done < "${TMPDIR:-/tmp}/oss-review-mode-flags-${CLEAN_ARGS}-${CSID}"
CICD_ONLY_MODE="${CICD_ONLY_MODE:-false}"; DOCS_ONLY_MODE="${DOCS_ONLY_MODE:-false}"; DOCS_CICD_MODE="${DOCS_CICD_MODE:-false}"
if [ "$CODEMAP_ENABLED" = "true" ] && command -v codemap-py >/dev/null 2>&1; then
    codemap_available=true
    {
        echo "## Structural Context (codemap-py)"
        echo
        echo "### Global blast-radius baseline"
        codemap-py query --timeout 5 --no-heal central --top 5 2>/dev/null
        echo
        echo "### Change-set blast radius (diff-impact)"
        # PR diff not in local git objects — feed the Step-0 snapshot (no re-fetch); captured (not streamed) so fn-rdeps/fn-blast loop below reuses its qname derivation
        IFS= read -r _SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || _SNAP_DIR=""
        # PR context requires the committed Python source at the snapshot head; Step 2 copies the staged record to $RUN_DIR
        _CONTEXT_JSON="${TMPDIR:-/tmp}/oss-review-codemap-structural-${CLEAN_ARGS}-${CSID}.json"
        _CONTEXT_ERR="${TMPDIR:-/tmp}/oss-review-codemap-structural-${CLEAN_ARGS}-${CSID}.err"
        : > "$_CONTEXT_JSON"
        _PR_HEAD_SHA=$(jq -br '.headRefOid // empty' "$_SNAP_DIR/pr-meta.json" 2>/dev/null)
        SCAN_NO_AUTOBUILD="$_INHERITED_FREEZE" codemap-py context --root "$(git rev-parse --show-toplevel)" --diff-file "$_SNAP_DIR/pr.diff" --expect-head "$_PR_HEAD_SHA" --index-dir "${TMPDIR:-/tmp}/codemap-context" --timeout 60 --out "$_CONTEXT_JSON" >/dev/null 2>"$_CONTEXT_ERR";  # timeout: 450000 — whole battery: context build+query ≤2×60 s + fn-rdeps/fn-blast loop + ≤12 tier fn-blast queries
        _CONTEXT_RC=$?
        # review depth from code path, not diff size — overrides Step 1's fail-safe FULL default; stdout to sentinel, not stage. Unavailable record, error answer, stale/root-mismatch index → FULL with that cause named; text-search fallback is evidence only, never the tier
        if [ -s "$_CONTEXT_JSON" ]; then
            _DIFF_IMPACT_JSON=$(jq -c '.diff_impact // empty' "$_CONTEXT_JSON" 2>/dev/null)
            printf '%s\n' "$_DIFF_IMPACT_JSON"
            jq -c '{context: .status, cause, detail, index: .index.action, degraded_reasons}' "$_CONTEXT_JSON" 2>/dev/null
            jq -e '.fallback != null' "$_CONTEXT_JSON" >/dev/null 2>&1 && echo "#### Text-search fallback (method: text-search, confidence: low — candidate files, not resolved edges; zero hits = unknown, never no impact)" && jq -c '.fallback | {modules: [(.modules // [])[] | {path, importer_files, importer_truncated}], symbols: [(.symbols // [])[] | {name, path, reference_files, reference_truncated}], not_covered}' "$_CONTEXT_JSON" 2>/dev/null
            python -I "$PLUGIN_ROOT/bin/review_impact_tier.py" --context-record "$_CONTEXT_JSON" --expect-head "$_PR_HEAD_SHA" > "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS}-${CSID}" 2>/dev/null
        elif [ "$_CONTEXT_RC" = 127 ]; then
            _DIFF_IMPACT_JSON=""
            python -I "$PLUGIN_ROOT/bin/review_impact_tier.py" --unknown codemap-interpreter-unsupported > "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS}-${CSID}"
        elif [ "$_CONTEXT_RC" = 2 ] && grep -q -e "unknown command 'context'" -e "invalid choice: 'context'" "$_CONTEXT_ERR" 2>/dev/null; then
            # The older provider cannot verify the source revision for us.
            if [ -n "$_PR_HEAD_SHA" ] && _CHECKOUT_HEAD=$(git rev-parse --verify HEAD 2>/dev/null) && [ "$_CHECKOUT_HEAD" = "$_PR_HEAD_SHA" ]; then
                if _DIFF_IMPACT_JSON=$(codemap-py query --timeout 15 --no-heal diff-impact --diff-file "$_SNAP_DIR/pr.diff" 2>/dev/null); then
                    printf '%s\n' "$_DIFF_IMPACT_JSON"
                    printf '%s\n' "$_DIFF_IMPACT_JSON" | python -I "$PLUGIN_ROOT/bin/review_impact_tier.py" > "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS}-${CSID}" 2>/dev/null
                else
                    _DIFF_IMPACT_JSON=""
                    python -I "$PLUGIN_ROOT/bin/review_impact_tier.py" --unknown query-failed > "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS}-${CSID}"
                fi
            else
                _DIFF_IMPACT_JSON=""
                python -I "$PLUGIN_ROOT/bin/review_impact_tier.py" --unknown head-mismatch > "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS}-${CSID}"
            fi
        elif [ "$_CONTEXT_RC" = 2 ] && grep -q -e '"invalid_context_request"' "$_CONTEXT_ERR" 2>/dev/null; then
            _DIFF_IMPACT_JSON=""
            python -I "$PLUGIN_ROOT/bin/review_impact_tier.py" --unknown context-request-invalid > "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS}-${CSID}"
        else
            # provider has `context` but wrote no record (unwritten --out, crash): name it; this checkout's index is not the reviewed head's
            _DIFF_IMPACT_JSON=""
            python -I "$PLUGIN_ROOT/bin/review_impact_tier.py" --unknown query-failed > "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS}-${CSID}"
        fi
        echo
        echo "### Changed-function callers (fn-rdeps/fn-blast)"
        # The context record supplies both the query targets and the index that verified their head.
        if jq -be --arg head "$_PR_HEAD_SHA" '
            .schema == "codemap-py.structural-context"
            and ($head | test("^([0-9a-f]{40}|[0-9a-f]{64})$"))
            and .head == $head and .expected_head == $head
            and (.status == "available" or .status == "degraded")
            and (.index.path | type == "string" and length > 0)
            and (.root | type == "string" and length > 0)
        ' "$_CONTEXT_JSON" >/dev/null 2>&1; then
            _REVIEWED_INDEX=$(jq -br '.index.path' "$_CONTEXT_JSON")
            _REVIEWED_INDEX_DIR=$(jq -br '.index.dir // empty' "$_CONTEXT_JSON")
            _REVIEWED_ROOT=$(jq -br '.root' "$_CONTEXT_JSON")
            query_reviewed_index() {
                if _ANSWER=$(CODEMAP_INDEX_DIR="$_REVIEWED_INDEX_DIR" codemap-py query --index "$_REVIEWED_INDEX" --root "$_REVIEWED_ROOT" --no-heal "$@" 2>/dev/null) &&
                    printf '%s\n' "$_ANSWER" | jq -e 'type == "object" and (has("error") | not) and (.index.stale | not) and (.index.root_mismatch | not)' >/dev/null 2>&1; then
                    printf '%s\n' "$_ANSWER"
                else
                    printf '%s evidence unavailable: reviewed index stale or query failed (%s)\n' "$3" "$4"
                fi
            }
            printf '%s\n' "$_DIFF_IMPACT_JSON" | python -I "$PLUGIN_ROOT/bin/extract_diff_impact_qnames.py" --cap 12 2>/dev/null | while IFS= read -r qn; do
                case "$qn" in -*) continue ;; *::*) ;; *) continue ;; esac
                echo "#### $qn"
                _FN_RDEPS_OUT=$(query_reviewed_index --timeout 5 fn-rdeps "$qn")
                printf '%s\n' "$_FN_RDEPS_OUT"
                if printf '%s\n' "$_FN_RDEPS_OUT" | jq -e '.count | numbers | . > 0' >/dev/null 2>&1; then
                    query_reviewed_index --timeout 8 fn-blast "$qn"
                fi
                echo
            done
            _REVIEWED_MODS=$(printf '%s\n' "$_DIFF_IMPACT_JSON" | jq -br '.changed_modules[]? | .module | strings | select(length > 0)' 2>/dev/null)
            _MOD_TOTAL=$(printf '%s\n' "$_REVIEWED_MODS" | grep -c .)
            [ "$_MOD_TOTAL" -gt 10 ] && echo "⚠ module battery capped at 10 of $_MOD_TOTAL changed modules"
            printf '%s\n' "$_REVIEWED_MODS" | head -10 | while IFS= read -r mod; do
                case "$mod" in ""|-*) continue ;; esac
                echo "### Module: $mod"
                query_reviewed_index --timeout 5 rdeps "$mod"
                echo
            done
        elif [ ! -s "$_CONTEXT_JSON" ]; then
            echo "caller evidence unavailable: no structural-context record"
        else
            echo "caller evidence unavailable: checkout not at reviewed head"
        fi
        # mock-rdeps/uncovered/xrefs/undocumented moved to the post-ranking supplement below — 57% of query volume, consumed only by qa-specialist/doc-scribe; run only when the final lineup spawns them
    } > "$CODEMAP_CONTEXT_STAGE"
elif [ "$CODEMAP_ENABLED" = "true" ]; then
    # enabled but no binary: name that cause instead of keeping the generic `codemap unavailable` default
    python -I "$PLUGIN_ROOT/bin/review_impact_tier.py" --unknown codemap-not-installed > "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS}-${CSID}"
fi
echo "$codemap_available"      > "${TMPDIR:-/tmp}/oss-review-codemap-available-${CLEAN_ARGS}-${CSID}"
echo "$CODEMAP_CONTEXT_STAGE"  > "${TMPDIR:-/tmp}/oss-review-codemap-context-stage-${CLEAN_ARGS}-${CSID}"
```

## Dimension-gated supplement — Step 2, AFTER lineup ranking, BEFORE the `$RUN_DIR` copy

These query families feed exactly one dimension each; under default `FANOUT_MAX` cap that dimension is often not spawned — running them for every PR was 57% of query volume with no benchmarked win. Gate on **final ranked lineup**, not PR mode flags:

- `foundry:qa-specialist` in the final lineup → run the qa block
- documentation dimension in the final lineup (merged lint+docs unit led by `foundry:linting-expert`, or standalone `foundry:doc-scribe`) → run the docs block
- neither → skip both; the staged context is already complete

The batch and its per-query fallbacks always use `--no-heal`. Stale answers are staged as unavailable.

qa block (mock coverage v4.1 + test gaps v4.2):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CODEMAP_CURRENCY  2>/dev/null < "${TMPDIR:-/tmp}/review-codemap-currency-${CSID}" || CODEMAP_CURRENCY="no_index"
if [ "$CODEMAP_CURRENCY" = "stale" ]; then export SCAN_NO_AUTOBUILD=1; fi
IFS= read -r CODEMAP_ENABLED  2>/dev/null < "${TMPDIR:-/tmp}/review-codemap-enabled-${CSID}" || CODEMAP_ENABLED="false"
[ "$CODEMAP_ENABLED" = "true" ] || exit 0
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || CLEAN_ARGS=""
IFS= read -r CODEMAP_CONTEXT_STAGE < "${TMPDIR:-/tmp}/oss-review-codemap-context-stage-${CLEAN_ARGS}-${CSID}" 2>/dev/null || CODEMAP_CONTEXT_STAGE=""
[ -n "$CODEMAP_CONTEXT_STAGE" ] && [ -f "$CODEMAP_CONTEXT_STAGE" ] || exit 0
IFS= read -r _SNAP_DIR 2>/dev/null < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" || _SNAP_DIR=""
_PR_HEAD_SHA=""
[ -n "$_SNAP_DIR" ] && _PR_HEAD_SHA=$(jq -br '.headRefOid // empty' "$_SNAP_DIR/pr-meta.json" 2>/dev/null)
_CONTEXT_JSON="${TMPDIR:-/tmp}/oss-review-codemap-structural-${CLEAN_ARGS}-${CSID}.json"
if ! jq -be --arg head "$_PR_HEAD_SHA" '
    .schema == "codemap-py.structural-context"
    and ($head | test("^([0-9a-f]{40}|[0-9a-f]{64})$"))
    and .head == $head and .expected_head == $head
    and (.status == "available" or .status == "degraded")
    and (.index.path | type == "string" and length > 0)
    and (.root | type == "string" and length > 0)
    and (.diff_impact.changed_modules | type == "array")
' "$_CONTEXT_JSON" >/dev/null 2>&1; then
    grep -Fxq "QA/docs evidence unavailable: checkout not at reviewed head" "$CODEMAP_CONTEXT_STAGE" ||
        printf '%s\n' "QA/docs evidence unavailable: checkout not at reviewed head" >> "$CODEMAP_CONTEXT_STAGE"
    exit 0
fi
_REVIEWED_INDEX=$(jq -br '.index.path' "$_CONTEXT_JSON") || exit 1
_REVIEWED_INDEX_DIR=$(jq -br '.index.dir // empty' "$_CONTEXT_JSON") || exit 1
_REVIEWED_ROOT=$(jq -br '.root' "$_CONTEXT_JSON") || exit 1
_MODS="${TMPDIR:-/tmp}/oss-review-changed-mods-${CLEAN_ARGS}-${CSID}"
jq -br '[.diff_impact.changed_modules[] | .module | strings | select(length > 0)][:10][]' "$_CONTEXT_JSON" > "$_MODS" || exit 1
[ -s "$_MODS" ] || exit 0
grep -q '^### QA queries: ' "$CODEMAP_CONTEXT_STAGE" && exit 0
_REQUEST=$(python -I "$PLUGIN_ROOT/bin/codemap_batch.py" build qa "$_MODS") || exit 1
_N=$(wc -l < "$_MODS")
query_supplement_index() {
    CODEMAP_INDEX_DIR="$_REVIEWED_INDEX_DIR" codemap-py query --index "$_REVIEWED_INDEX" --root "$_REVIEWED_ROOT" --no-heal --timeout "$1" batch - 2>/dev/null
}
_BATCH=$(printf '%s\n' "$_REQUEST" | query_supplement_index "$((_N * 10))")
# Retry unanswered positions with the same explicit index; keep an empty result slot if the retry fails.
printf '%s\n' "$_BATCH" | jq -bRcs --argjson requests "$_REQUEST" '
    (try (fromjson | .batch | arrays) catch [] // []) as $batch
    | $requests | to_entries[] | {answer: $batch[.key], request: [.value]}
' | while IFS= read -r _ITEM; do
    if ! printf '%s\n' "$_ITEM" | jq -bce '.answer | select(.result != null)'; then
        printf '%s\n' "$_ITEM" | jq -bc .request | query_supplement_index 5 | jq -bce '.batch[0] | objects' || printf '{}\n'
    fi
done | jq -bcs '{batch: .}' | python -I "$PLUGIN_ROOT/bin/codemap_batch.py" render qa "$_MODS" >> "$CODEMAP_CONTEXT_STAGE";  # timeout: 330000
```

docs block (stale doc refs v4.5 + doc coverage v4.4):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CODEMAP_CURRENCY  2>/dev/null < "${TMPDIR:-/tmp}/review-codemap-currency-${CSID}" || CODEMAP_CURRENCY="no_index"
if [ "$CODEMAP_CURRENCY" = "stale" ]; then export SCAN_NO_AUTOBUILD=1; fi
IFS= read -r CODEMAP_ENABLED  2>/dev/null < "${TMPDIR:-/tmp}/review-codemap-enabled-${CSID}" || CODEMAP_ENABLED="false"
[ "$CODEMAP_ENABLED" = "true" ] || exit 0
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || CLEAN_ARGS=""
IFS= read -r CODEMAP_CONTEXT_STAGE < "${TMPDIR:-/tmp}/oss-review-codemap-context-stage-${CLEAN_ARGS}-${CSID}" 2>/dev/null || CODEMAP_CONTEXT_STAGE=""
[ -n "$CODEMAP_CONTEXT_STAGE" ] && [ -f "$CODEMAP_CONTEXT_STAGE" ] || exit 0
IFS= read -r _SNAP_DIR 2>/dev/null < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" || _SNAP_DIR=""
_PR_HEAD_SHA=""
[ -n "$_SNAP_DIR" ] && _PR_HEAD_SHA=$(jq -br '.headRefOid // empty' "$_SNAP_DIR/pr-meta.json" 2>/dev/null)
_CONTEXT_JSON="${TMPDIR:-/tmp}/oss-review-codemap-structural-${CLEAN_ARGS}-${CSID}.json"
if ! jq -be --arg head "$_PR_HEAD_SHA" '
    .schema == "codemap-py.structural-context"
    and ($head | test("^([0-9a-f]{40}|[0-9a-f]{64})$"))
    and .head == $head and .expected_head == $head
    and (.status == "available" or .status == "degraded")
    and (.index.path | type == "string" and length > 0)
    and (.root | type == "string" and length > 0)
    and (.diff_impact.changed_modules | type == "array")
' "$_CONTEXT_JSON" >/dev/null 2>&1; then
    grep -Fxq "QA/docs evidence unavailable: checkout not at reviewed head" "$CODEMAP_CONTEXT_STAGE" ||
        printf '%s\n' "QA/docs evidence unavailable: checkout not at reviewed head" >> "$CODEMAP_CONTEXT_STAGE"
    exit 0
fi
_REVIEWED_INDEX=$(jq -br '.index.path' "$_CONTEXT_JSON") || exit 1
_REVIEWED_INDEX_DIR=$(jq -br '.index.dir // empty' "$_CONTEXT_JSON") || exit 1
_REVIEWED_ROOT=$(jq -br '.root' "$_CONTEXT_JSON") || exit 1
_MODS="${TMPDIR:-/tmp}/oss-review-changed-mods-${CLEAN_ARGS}-${CSID}"
jq -br '[.diff_impact.changed_modules[] | .module | strings | select(length > 0)][:10][]' "$_CONTEXT_JSON" > "$_MODS" || exit 1
[ -s "$_MODS" ] || exit 0
grep -q '^### Docs queries: ' "$CODEMAP_CONTEXT_STAGE" && exit 0
_REQUEST=$(python -I "$PLUGIN_ROOT/bin/codemap_batch.py" build docs "$_MODS") || exit 1
_N=$(wc -l < "$_MODS")
query_supplement_index() {
    CODEMAP_INDEX_DIR="$_REVIEWED_INDEX_DIR" codemap-py query --index "$_REVIEWED_INDEX" --root "$_REVIEWED_ROOT" --no-heal --timeout "$1" batch - 2>/dev/null
}
_BATCH=$(printf '%s\n' "$_REQUEST" | query_supplement_index "$((_N * 10))")
# Retry unanswered positions with the same explicit index; keep an empty result slot if the retry fails.
printf '%s\n' "$_BATCH" | jq -bRcs --argjson requests "$_REQUEST" '
    (try (fromjson | .batch | arrays) catch [] // []) as $batch
    | $requests | to_entries[] | {answer: $batch[.key], request: [.value]}
' | while IFS= read -r _ITEM; do
    if ! printf '%s\n' "$_ITEM" | jq -bce '.answer | select(.result != null)'; then
        printf '%s\n' "$_ITEM" | jq -bc .request | query_supplement_index 5 | jq -bce '.batch[0] | objects' || printf '{}\n'
    fi
done | jq -bcs '{batch: .}' | python -I "$PLUGIN_ROOT/bin/codemap_batch.py" render docs "$_MODS" >> "$CODEMAP_CONTEXT_STAGE";  # timeout: 330000
```

`codemap_available=true`: Step 2 copies `$CODEMAP_CONTEXT_STAGE` to `$RUN_DIR/codemap-context.md` after `$RUN_DIR` created. Every dimension-agent spawn prompt in Step 2 must then include a literal block (substituted from `$RUN_DIR/codemap-context.md`):

```text
## Structural Context (codemap-py, codemap_available=true)
<content of $RUN_DIR/codemap-context.md>

**Codemap-first protocol** (`codemap_substitution_contract` — availability without enforcement measured a 13.4:1 logged-reads-to-queries ratio; this is the fix, verbatim from codemap-py README's three-part contract):
> Reuse gate: reuse a supplied answer only for the same project, current index, target, query and flags; skip its duplicate pre-flight call. Require success and direction-complete metadata. For batch children require `ok: true` and inspect `result.index`; `ok: false` is a failure, never an empty answer. Missing metadata, `stale`, root mismatch, degraded or incomplete results need targeted fallback. Use legacy `exhaustive: true` only when `query_complete` is absent. A valid empty list settles that scoped query; truncation does not enumerate all matches. Necessary source-body reads, test-quality checks, dynamic behavior and required independent verification remain allowed.

1. **Skill-first**: consult structural context above BEFORE any Grep/Glob/Read aimed at imports, callers, test coverage, or doc coverage for a symbol already listed there — never re-derive what's already answered.
2. **Query choice inheritance**: the orchestrator supplies the invocation’s exact enabled/currency sentinel paths in this prompt. Before every fresh shell that queries Codemap or runs a querying helper, reload those files; disabled means no queries, stale means `export SCAN_NO_AUTOBUILD=1` before the command. Retain an inherited freeze. This also applies to fallback and impact/test-selection helpers. **Bounded call budget**: context above insufficient for a symbol not listed → may run codemap-py queries directly, max 3 additional queries this task.
3. **Hard stop on `query_complete: true`**: a result passing the reuse gate and carrying `query_complete: true` (legacy `exhaustive: true` only when `query_complete` is absent) is final for that query direction — write the answer immediately, no follow-up Grep/Read/query to re-confirm it.

Reuse listed answers only under the reuse gate. `uncovered` reports missing static test callers and mocks, not measured line coverage; mock relationships do not prove implementation execution. Missing measurements are unknown, not zero. Module scope is exact; enumerate children for package-wide questions. Source and test reads remain necessary for behavioral review.
```

`codemap_available=false`: omit the block; agents proceed with current file-read behaviour.

Tier annotation for Agent 1 (sw-engineer) only: label each module's `imported_by` count — **high risk** (>20), **moderate** (5–20), **low** (\<5) — for blast-radius reference.

### Run record — Step 2, once the run record exists

Step 1 has no run dir: its TMPDIR sentinels stay the working state. Step 2 runs this block once, after the last `$RUN_DIR/codemap-context.md` copy (supplement included). It records one `codemap-context` decision read back from the sentinels and the copied context: `enabled`, `currency`, `available`, `impact_tier`, `impact`, `supplement_qa`, `supplement_docs`.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — run-dir sentinel empty; codemap state not recorded"; exit 1; }
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || CLEAN_ARGS=""
IFS= read -r CODEMAP_ENABLED 2>/dev/null < "${TMPDIR:-/tmp}/review-codemap-enabled-${CSID}" || CODEMAP_ENABLED="false"
IFS= read -r CODEMAP_CURRENCY 2>/dev/null < "${TMPDIR:-/tmp}/review-codemap-currency-${CSID}" || CODEMAP_CURRENCY="no_index"
IFS= read -r codemap_available < "${TMPDIR:-/tmp}/oss-review-codemap-available-${CLEAN_ARGS}-${CSID}" 2>/dev/null || codemap_available="false"
IFS= read -r IMPACT_LINE < "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS}-${CSID}" 2>/dev/null || IMPACT_LINE="FULL · impact unknown: codemap unavailable"
_QA=false; _DOCS=false
grep -q '^### QA queries' "$RUN_DIR/codemap-context.md" 2>/dev/null && _QA=true
grep -q '^### Docs queries' "$RUN_DIR/codemap-context.md" 2>/dev/null && _DOCS=true
jq -bcn --arg enabled "$CODEMAP_ENABLED" --arg currency "$CODEMAP_CURRENCY" --arg available "$codemap_available" --arg impact "$IMPACT_LINE" --argjson qa "$_QA" --argjson docs "$_DOCS" '{enabled: ($enabled == "true"), currency: $currency, available: ($available == "true"), impact_tier: ($impact | split(" ") | .[0]), impact: $impact, supplement_qa: $qa, supplement_docs: $docs}' |
    python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$RUN_DIR" --decision codemap-context --step codemap-context --value-stdin || exit $?
```

### Resume — after a compaction, spawn failure or restart in Step 2

Run this block before re-deriving codemap state. `check` passes → the printed `codemap-context` value is the state: `impact_tier` and `impact` feed the report's `Impact:` field, and `supplement_qa` or `supplement_docs` true means that supplement block already appended to the stage, so never re-run it. Nothing printed → recover the final lineup from the persisted launch lineup (the sealed fill-gaps plan for fill-gaps runs), or finish ranking if it was never saved. When codemap is available, rebuild the staged context from the frozen snapshot if the stage is missing. Run the supplement blocks above for any required family missing from the stage, then rerun the context copy block in `agent-launch.md` even if an initial copy exists. Confirm the refreshed copy before running the record block above. `check` fails → stop with the printed reason (`run-record-missing`, `run-record-unreadable`, `run-record-version-unsupported`, `run-record-stale-head`, `run-record-wrong-skill`) and offer a fresh review start. Never infer codemap state from report text, branch names, fences or conversation.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — run-dir sentinel empty; no run record to resume"; exit 1; }
PR_HEAD_SHA=$(jq -ber '.headRefOid' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — frozen PR head unavailable; run record cannot be checked"; exit 1; }
python -I "$PLUGIN_ROOT/bin/run_record.py" check --run-dir "$RUN_DIR" --skill review --head "$PR_HEAD_SHA" || exit $?
_RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$RUN_DIR") || { echo "! BLOCKED — run record unreadable after its check (reason above); offer a fresh start, never guess state"; exit 1; }  # timeout: 5000
_DECISIONS=$(printf '%s\n' "$_RECORD" | jq -bS --arg s decisions '.[$s]') || exit $?
printf '%s\n' "$_DECISIONS" | jq -c '.["codemap-context"].value // empty'
```
