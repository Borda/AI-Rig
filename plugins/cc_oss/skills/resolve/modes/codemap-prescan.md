<!-- file: codemap-prescan.md — consumers: dispatch-closeout.md, dispatch-phase1.md -->

<!-- fragment — no <workflow> wrapper; executed inline at the pointers in dispatch-prelude.md and dispatch-phase1.md -->

<!-- Input: IMPL_DIR, selected-items.txt, action-items.jsonl, the codemap sentinels; loaded by dispatch-closeout.md only when CODEMAP_ENABLED=true -->

<!-- Output: codemap-maps.json + codemap-maps.stamp + codemap-deps.jsonl (Structural prep); printed per-item `← callers:` lines (Pre-loop blast-radius scan) -->

> Loaded with the Step 8 prelude only when `CODEMAP_ENABLED=true`. Both fences below re-read the sentinel and exit as a no-op when it is not `true`, so a stray load changes nothing.

## Structural prep (Phase 1, same turn as the early-wave challenge spawns; skipped when `--no-challenge`)

> Run only from the pointer in `dispatch-phase1.md`. Phase 1 is not loaded under `--no-challenge`, so this section never runs there even though the file is loaded for the pre-loop scan.

**Structural prep — fire in this same turn, concurrently with the challenge agents.**

- Why now: the codemap queries below are read-only and depend only on item *files*, known from Step 3b — not on any challenge verdict — so they run under the challenge agents' latency shadow, adding ~0 wall-clock; grouping in Phase 2 then finds its maps already warm.
- Keyed off all `SELECTED_ITEMS` (not yet-unknown `SURVIVING_ITEMS`) — a few queries for items challenge later drops are cheap and hidden under the agent latency; Phase 2 filters to survivors.
- Resolve each file to its canonical module name + build the whole-repo centrality map (`resolve_centrality.py --map-dir` saves `$IMPL_DIR/codemap-maps.json` and its index stamp `$IMPL_DIR/codemap-maps.stamp`; a rerun reuses the pair while the stamp and the file set still match), then capture each module's **forward imports** (`deps`, fan-*out*, naturally small — never the 20-cap that truncates reverse `rdeps`):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CODEMAP_CURRENCY  2>/dev/null < "${TMPDIR:-/tmp}/resolve-codemap-currency-${CSID}" || CODEMAP_CURRENCY="no_index"
if [ "$CODEMAP_CURRENCY" = "stale" ]; then export SCAN_NO_AUTOBUILD=1; fi
IFS= read -r CODEMAP_ENABLED  2>/dev/null < "${TMPDIR:-/tmp}/resolve-codemap-enabled-${CSID}" || CODEMAP_ENABLED="false"
[ "$CODEMAP_ENABLED" = "true" ] || exit 0
[ -f "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" ] && IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" || IMPL_DIR=""
[ -f "$IMPL_DIR/selected-items.txt" ] && IFS= read -r SELECTED_ITEMS < "$IMPL_DIR/selected-items.txt" || SELECTED_ITEMS=""
python -I "$PLUGIN_ROOT/bin/resolve_centrality.py" --validate-map-dir "$IMPL_DIR" || exit $?  # timeout: 5000
CODEMAP_MAPS="$IMPL_DIR/codemap-maps.json"
DEPS_MAP="$IMPL_DIR/codemap-deps.jsonl"; python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$DEPS_MAP" || exit $?
if command -v codemap-py >/dev/null 2>&1 && [ -f "$IMPL_DIR/action-items.jsonl" ]; then
    # cmd-substitution splits in both shells — bare `$VAR` is a silent 1-iteration no-op under zsh
    _FILES=$(for _id in $(printf '%s\n' "$SELECTED_ITEMS"); do
        jq -b -r "select(.id == $_id) | .file // empty" "$IMPL_DIR/action-items.jsonl"
    done | paste -sd, -)  # timeout: 5000
    _ROOT=$(git rev-parse --show-toplevel 2>/dev/null); [ -n "$_ROOT" ] || _ROOT="$PWD"
    _IDX_FILE="${CODEMAP_INDEX_DIR:-$_ROOT/.cache/codemap}/$(basename "$_ROOT").json"
    # reuse the saved pair while the index stamp and file set match; else rebuild map + stamp, an empty map on failure
    # a failed check prints the index stamp taken before the query: a rescan during the query then forces the next rebuild
    # Only ordinary files belong to this run. Invalidate redirected or special cache entries before checking freshness.
    for _ENTRY in "$IMPL_DIR/codemap-maps.json" "$IMPL_DIR/codemap-maps.stamp"; do
        if [ -L "$_ENTRY" ] || { [ -e "$_ENTRY" ] && [ ! -f "$_ENTRY" ]; }; then
            python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_ENTRY" || exit $?
        fi
    done
    _MAP_STAMP=$(python -I "$PLUGIN_ROOT/bin/resolve_centrality.py" --map-dir "$IMPL_DIR" --index "$_IDX_FILE" --files "$_FILES" --check 2>/dev/null) \
        || { _CENTRAL=$(codemap-py query central --top 100000 2>/dev/null) && printf '%s' "$_CENTRAL" | jq -e '(type == "object" and has("error")) | not' >/dev/null 2>&1 && printf '%s\n' "$_CENTRAL" | python -I "$PLUGIN_ROOT/bin/resolve_centrality.py" --map-dir "$IMPL_DIR" --index "$_IDX_FILE" --files "$_FILES" --stamp "$_MAP_STAMP" 2>/dev/null || { python -I "$PLUGIN_ROOT/bin/resolve_centrality.py" --validate-map-dir "$IMPL_DIR" && python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CODEMAP_MAPS" || exit $?; }; }
    if [ -s "$CODEMAP_MAPS" ]; then
        for _m in $(python -I -c 'import json,sys; sys.stdout.write(" ".join(sorted({v for v in json.load(open(sys.argv[1]))["file_module"].values() if v})))' "$CODEMAP_MAPS"); do
            codemap-py query deps "$_m" 2>/dev/null \
                | python -I -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({d["module"]: d.get("direct_imports", [])}))' >> "$DEPS_MAP";  # timeout: 5000
        done
    fi
fi
```

## Pre-loop blast-radius scan (Step 8 prelude, before the item loop)

**Pre-loop blast-radius scan** — run once in main orchestrator before loop starts; collect caller context per item so each impl subagent knows which contracts to preserve. Soft: missing `codemap-py query` is a no-op.

Group selected items by canonical module before querying: one `rdeps` answer per module per pre-loop, shared with every matching item. Read the **review pre-flight cache** first (materialized in SKILL.md Step 8; contract in the `bin/codemap_cache.py` module docstring). `codemap_cache.py read` validates index freshness; reuse requires an actual `rdeps` answer, including a valid empty caller list. Cache miss → one live query. Never use empty rendered text as a cache-miss signal. Reused hits retain their `delta.notes` marker for the existing health report.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CODEMAP_ENABLED  2>/dev/null < "${TMPDIR:-/tmp}/resolve-codemap-enabled-${CSID}" || CODEMAP_ENABLED="false"
IFS= read -r CODEMAP_CURRENCY  2>/dev/null < "${TMPDIR:-/tmp}/resolve-codemap-currency-${CSID}" || CODEMAP_CURRENCY="no_index"
if [ "$CODEMAP_CURRENCY" = "stale" ]; then export SCAN_NO_AUTOBUILD=1; fi
_CODEMAP_NO_HEAL=""
if [ "$CODEMAP_CURRENCY" = "stale" ] || [ "${SCAN_NO_AUTOBUILD:-0}" = "1" ]; then _CODEMAP_NO_HEAL="--no-heal"; fi
[ -f "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" ] && IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" || IMPL_DIR="";  # prelude's mktemp path
[ -f "$IMPL_DIR/selected-items.txt" ] && IFS= read -r SELECTED_ITEMS < "$IMPL_DIR/selected-items.txt" || SELECTED_ITEMS=""
# pre-loop; BLAST_RADIUS_CONTEXT shared with impl agents
BLAST_RADIUS_CONTEXT=""
[ -f "${TMPDIR:-/tmp}/resolve-codemap-cache-dir-${CSID}" ] && IFS= read -r CODEMAP_CACHE_DIR < "${TMPDIR:-/tmp}/resolve-codemap-cache-dir-${CSID}" || CODEMAP_CACHE_DIR="";  # timeout: 3000
# index dir anchors at git root, not cwd; raw basename, no `tr -cd` — the scanner writes the name unsanitized, so stripping would seek a file it never wrote
_ROOT=$(git rev-parse --show-toplevel 2>/dev/null); [ -n "$_ROOT" ] || _ROOT="$PWD"
_IDX_FILE="${CODEMAP_INDEX_DIR:-$_ROOT/.cache/codemap}/$(basename "$_ROOT").json"
_CACHE_BIN="$PLUGIN_ROOT/bin/codemap_cache.py"
if [ "$CODEMAP_ENABLED" = "true" ] && command -v codemap-py >/dev/null 2>&1 && [ -f "$IMPL_DIR/action-items.jsonl" ]; then
    python -I "$PLUGIN_ROOT/bin/resolve_centrality.py" --validate-map-dir "$IMPL_DIR" || exit $?  # timeout: 5000
    echo "→ Codemap pre-scan — caller context for selected action items:"
    # file→module from the index's own `name` field (same source as §Structural prep, and as the cache keys). A sed transform names pkg/__init__.py `pkg.__init__` while codemap calls it `pkg` — every package-init item then missed its cache entry AND errored on the live query.
    _MODMAP="$IMPL_DIR/codemap-maps.json"
    # Native Windows jq must emit LF: CR would become part of shell IDs, paths, and module names.
    _ALL_PY=$(jq -b -r '.file // empty' "$IMPL_DIR/action-items.jsonl" | grep '\.py$' | paste -sd, -)  # timeout: 5000
    # stamp from before the query (a failed check prints it); maps already current for these files are reused
    # Only ordinary files belong to this run. Invalidate redirected or special cache entries before checking freshness.
    for _ENTRY in "$IMPL_DIR/codemap-maps.json" "$IMPL_DIR/codemap-maps.stamp"; do
        if [ -L "$_ENTRY" ] || { [ -e "$_ENTRY" ] && [ ! -f "$_ENTRY" ]; }; then
            python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_ENTRY" || exit $?
        fi
    done
    _MAP_STAMP=$(python -I "$PLUGIN_ROOT/bin/resolve_centrality.py" --map-dir "$IMPL_DIR" --index "$_IDX_FILE" --files "$_ALL_PY" --check 2>/dev/null) \
        || { _CENTRAL=$(codemap-py query --timeout 15 $_CODEMAP_NO_HEAL central --top 100000 2>/dev/null) && printf '%s' "$_CENTRAL" | jq -e '(type == "object" and has("error")) | not' >/dev/null 2>&1 && printf '%s\n' "$_CENTRAL" | python -I "$PLUGIN_ROOT/bin/resolve_centrality.py" --map-dir "$IMPL_DIR" --index "$_IDX_FILE" --files "$_ALL_PY" --stamp "$_MAP_STAMP" 2>/dev/null || { python -I "$PLUGIN_ROOT/bin/resolve_centrality.py" --validate-map-dir "$IMPL_DIR" && python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_MODMAP" || exit $?; }; };  # timeout: 20000
    _MODULE_ITEMS=$(jq -s --arg ids "$SELECTED_ITEMS" --slurpfile maps "$_MODMAP" '
        ($ids | split(" ")) as $selected |
        map(select((.id | tostring) as $id | $selected | index($id))) |
        map(. + {module: ($maps[0].file_module[.file] // "")}) |
        map(select(.module != "")) | group_by(.module) |
        map({key: .[0].module, value: map(.id)}) | from_entries
    ' "$IMPL_DIR/action-items.jsonl" 2>/dev/null)
    for _m in $(printf '%s' "$_MODULE_ITEMS" | jq -b -r 'keys[]'); do
        _c=""
        _CACHE_HIT=false
        # cache-first: reuse review's rdeps answer when fresh; only query on miss
        if [ -n "$CODEMAP_CACHE_DIR" ] && [ -f "$_CACHE_BIN" ] && [ -f "$_IDX_FILE" ]; then
            _V=$(python -I "$_CACHE_BIN" read --module "$_m" --index "$_IDX_FILE" --cache-dir "$CODEMAP_CACHE_DIR" 2>/dev/null)  # timeout: 5000
            if printf '%s' "$_V" | jq -e --arg module "$_m" '
                .reuse == true and (.answers.rdeps | type == "object") and
                (.answers.rdeps.module == $module) and (.answers.rdeps.imported_by | type == "array") and
                (.answers.rdeps.error == null) and
                (.answers.rdeps.index | type == "object") and
                (.answers.rdeps.index | if has("query_complete") then .query_complete == true else .exhaustive == true end) and
                ([.answers.rdeps, .answers.rdeps.index // {}] | all(
                    .stale != true and .root_mismatch != true and .truncated != true
                ))
            ' >/dev/null 2>&1; then
                _CACHE_HIT=true
                _c=$(printf '%s' "$_V" | python -I -c "import json,sys; print(json.dumps(json.load(sys.stdin)['answers']['rdeps']))")
                _ART="$CODEMAP_CACHE_DIR/${_m}.json"
                [ -f "$_ART" ] && python -I -c "import json,sys; p=sys.argv[1]; d=json.load(open(p)); d['delta']['notes'].append('reused'); json.dump(d,open(p,'w'))" "$_ART" 2>/dev/null || true
            fi
        fi
        [ "$_CACHE_HIT" = true ] || _c=$(codemap-py query $_CODEMAP_NO_HEAL rdeps "$_m" 2>/dev/null)  # timeout: 10000
        if [ -n "$_c" ]; then
            for _id in $(printf '%s' "$_MODULE_ITEMS" | jq -b -r --arg module "$_m" '.[$module][]'); do
                printf "  #%s %s ← callers: %s\n" "$_id" "$_m" "$(printf '%s\n' "$_c" | tr '\n' ' ')"
                BLAST_RADIUS_CONTEXT+="item #${_id} (${_m}) callers:"$'\n'"${_c}"$'\n\n'
            done
        fi
    done
    [ -z "$BLAST_RADIUS_CONTEXT" ] && echo "  (no Python callers found for selected items)"
    # health metric — reuse_ratio over the materialized cache
    [ -n "$CODEMAP_CACHE_DIR" ] && [ -f "$_CACHE_BIN" ] && python -I "$_CACHE_BIN" report --cache-dir "$CODEMAP_CACHE_DIR" 2>/dev/null || true  # timeout: 5000
fi
```
