<!-- file: codemap-context.md — consumers: plugin-local codemap-context.md wrappers (foundry, develop) read this file from the active codemap-py install via `resolve_shared_path.py codemap-py claude-skills/_shared`; provider→consumer wiring uses the codemap-py.integration.v2 managed-block body with a v1 sentinel schema -->

# Codemap context contract — v5

Plugin-agnostic structural-context contract. Consumers read this file live from the active `codemap-py` install (no local copies — the text always matches the CLI actually installed). Wrappers add only per-agent query maps + flag surfaces + plugin-local batch/cache paths; query mechanics, evidence-line contract, completeness/staleness semantics, batch pre-flight, effort tiers stay maintained here.

> `v5` = context-contract doc version — bump on query-set or evidence-contract change. Provider→consumer wiring uses `codemap-py.integration.v2` managed-block body with `v1` sentinel schema (see `shared/integration-contract.md`), independent of this doc version.

## Target derivation — pluggable (consumer supplies)

`TARGET_MODULE` (dotted), `TARGET_FN` (bare name), `CODEMAP_QUERY_KIND`, `CODEMAP_ENABLED`, and `CODEMAP_CURRENCY` = **consumer-supplied inputs** — contract doesn't derive them. Consumer wrapper/SKILL reloads enabled and currency values from its own sentinels before each batch, then sets query targets from `$ARGUMENTS`, review diff, or finding. Explicit `CODEMAP_ENABLED=false` prevents the batch; an unset value preserves optional legacy callers. `CODEMAP_QUERY_KIND=skip` = executable zero-query route for a fully localized edit. Safe adaptive vocabulary: `skip`, `central`, `callers`, `blast`, `dependencies`, `test-impact`, `coupling`, `standard`; unset/unknown value preserves legacy `standard` batch. Optional `TARGET_QUALIFIED` (`module::function`) = consumer-supplied target of the `test-impact` route; unset → that route falls back to `TARGET_MODULE`.

- explicit `module.path` or `module.path::function` in args → split into `TARGET_MODULE` / `TARGET_FN`
- module-only known → set `TARGET_MODULE`, leave `TARGET_FN` empty
- both empty → only global `central` baseline runs (correct when affected surface unknown until agent searches)

Normalize file path to dotted module: strip leading `./` and `src/`, strip trailing `.py`, replace `/` with `.`.

## Core query map

- `central --top 5` — global blast-radius baseline; always safe, runs with no target.
- `fn-rdeps <mod>::<fn> --exclude-tests` — direct callers of function; benchmarked 94k vs 1M+ tokens, +40pp accuracy; run first when symbol known.
- `fn-blast <mod>::<fn>` — transitive caller impact (depth > 1).
- `rdeps <mod>` — reverse module dependencies; run when only module (no function) known.
- `test-impact <mod | mod::fn>` — transitive affected-test selection for a known changed target.
- `coupled` — internal-import coupling; does not take a target.
- `symbol --with-imports <fn>` — read symbol's contract without re-reading file (all agents).

> Consumer wrappers extend this map with per-agent dimensions (test gaps, doc gaps, mock coverage, etc.). Keep additions in wrapper — not here.

## Batch pre-flight pattern

Reference bash, single-target run. Consumers inline it or call plugin-local batch producer; completeness/evidence logic below stays invariant.

```bash
_ROOT=$(git rev-parse --show-toplevel 2>/dev/null) || _ROOT="$PWD"
PROJ=$(basename "$_ROOT")
_IDX="${CODEMAP_INDEX_DIR:-$_ROOT/.cache/codemap}"
_CM_ROUTE="${CODEMAP_QUERY_KIND:-standard}"
_CM_NO_HEAL=""
if [ "${CODEMAP_CURRENCY:-}" = "stale" ] || [ "${SCAN_NO_AUTOBUILD:-0}" = "1" ]; then _CM_NO_HEAL="--no-heal"; fi
if [ "${CODEMAP_ENABLED:-true}" != "false" ] && [ "$_CM_ROUTE" != "skip" ] && command -v codemap-py >/dev/null 2>&1; then
    _CM_N=0 _CM_H=0 _CM_STALE=0 _CM_NONEXH=0
    # tsv only for flat wide tables: rdeps/test-impact exit 1 "format_not_tabular", symbol = 1 row.
    # --format is codemap-py 0.37.0+; older builds exit 2 with empty stdout, so probe once.
    _CM_TSV=0
    case "$(codemap-py query --help 2>&1)" in *--format*) _CM_TSV=1 ;; esac
    _cq() {
        local out err envelope fmt=json rc=0; _CM_N=$((_CM_N+1))
        err=$(mktemp "${TMPDIR:-/tmp}/codemap-envelope-XXXXXX")
        case "${_CM_TSV}:$1" in
            1:central|1:coupled|1:fn-rdeps|1:fn-blast) fmt=tsv; out=$(codemap-py query --timeout 5 $_CM_NO_HEAL --format tsv "$@" 2>"$err") || rc=$? ;;
            *)                                        out=$(codemap-py query --timeout 5 $_CM_NO_HEAL "$@" 2>"$err") || rc=$? ;;
        esac
        envelope=$(cat "$err" 2>/dev/null); rm -f "$err"
        if [ "$rc" -ne 0 ]; then printf 'codemap query unavailable: %s\n' "$1" >&2; return 0; fi
        # Errors stay JSON on stdout under any --format, so this test is format-independent.
        case "$out" in *'"error"'*) return 0 ;; esac
        # Empty tsv writes no rows but still an envelope — judge emptiness on the envelope's stream.
        case "$fmt" in
            tsv) case "$envelope" in '') return 0 ;; esac ;;
            *)   case "$out" in '') return 0 ;; esac ;;
        esac
        _CM_H=$((_CM_H+1))
        [ -n "$out" ] && printf '%s\n' "$out"
        # tsv envelope on stderr, JSON envelope in $out — scan both or a stale index reads exhaustive.
        case "$out$envelope" in *'"stale":true'*|*'"stale": true'*) _CM_STALE=1 ;; esac
        # Missing metadata never proves completeness; the forward field takes precedence.
        case "$out$envelope" in
            *'"query_complete"'*) case "$out$envelope" in *'"query_complete":true'*|*'"query_complete": true'*) ;; *) _CM_NONEXH=1 ;; esac ;;
            *) case "$out$envelope" in *'"exhaustive":true'*|*'"exhaustive": true'*) ;; *) _CM_NONEXH=1 ;; esac ;;
        esac
    }
    case "$_CM_ROUTE" in
        central) _cq central --top 5 ;;
        callers) [ -n "$TARGET_MODULE" ] && [ -n "$TARGET_FN" ] && _cq fn-rdeps "${TARGET_MODULE}::${TARGET_FN}" --exclude-tests ;;
        blast) [ -n "$TARGET_MODULE" ] && [ -n "$TARGET_FN" ] && _cq fn-blast "${TARGET_MODULE}::${TARGET_FN}" ;;
        dependencies) [ -n "$TARGET_MODULE" ] && _cq rdeps "$TARGET_MODULE" ;;
        test-impact) _CM_TARGET="${TARGET_QUALIFIED:-$TARGET_MODULE}"; [ -n "$_CM_TARGET" ] && _cq test-impact "$_CM_TARGET" ;;
        coupling) _cq coupled ;;
        *)
            _cq central --top 5
            [ -n "$TARGET_FN" ] && _cq fn-rdeps "${TARGET_MODULE}::${TARGET_FN}" --exclude-tests
            [ -n "$TARGET_FN" ] && _cq fn-blast "${TARGET_MODULE}::${TARGET_FN}"
            [ -z "$TARGET_FN" ] && [ -n "$TARGET_MODULE" ] && _cq rdeps "$TARGET_MODULE"
            [ -n "$TARGET_FN" ] && _cq symbol --with-imports "$TARGET_FN"
            ;;
    esac
    _IDX_MTIME=$(date -u -r "${_IDX}/${PROJ}.json" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || echo "?")
    if [ "$_CM_STALE" -eq 1 ]; then _CM_COMPL="stale"
    elif [ "$_CM_H" -eq 0 ]; then _CM_COMPL="unknown"
    elif [ "$_CM_NONEXH" -eq 1 ] || [ "$_CM_H" -lt "$_CM_N" ]; then _CM_COMPL="partial"
    else _CM_COMPL="exhaustive"
    fi
    echo "codemap_evidence: queries_run=${_CM_N} hits=${_CM_H} completeness=${_CM_COMPL} index_mtime=${_IDX_MTIME}"
fi
```

> Consumer wrappers run this batch pattern (or a shorter inline variant — `central --top 3` + one derived query — for quick tasks), pointing here for full map. Before each batch, callers load their own currency sentinel into `CODEMAP_CURRENCY`; when it says `stale`, every query carries `--no-heal`, preserving a Gate B "continue with stale" choice even if the query runs in a later tool call. Inherited `SCAN_NO_AUTOBUILD=1` also adds `--no-heal`. No index-file preflight or separate index command is needed: the first ordinary query prepares the canonical index. Queries run serially while preparation may occur. With inherited `SCAN_NO_AUTOBUILD=1`, queries leave the existing index unchanged and a missing index is reported as unavailable evidence. `codemap-py` not found → pre-flight emits nothing; callers fall back to normal exploration path.

## Evidence-line contract

Every run emits one `codemap_evidence:` line summarising retrieval reliability:

```
codemap_evidence: queries_run=<n> hits=<h> completeness=<exhaustive|partial|stale|unknown> index_mtime=<iso|?>
```

Completeness semantics:

- `exhaustive` — all queries hit, none stale, none direction-incomplete → consumers may **skip** re-querying (grep/read) for what codemap returned.
- `partial` — at least one query failed, missed, lacked completeness metadata or returned `query_complete:false` → fill gaps via consumer's fallback (grep, targeted file reads), not by re-running identical codemap queries.
- `stale` — index older than source (`stale:true`) → rebuild or accept reduced currency; see gates contract.
- `unknown` — no query hit → index empty or target absent; fall back to file reads.

Consumers may skip re-querying **only** when `completeness=exhaustive`.

> Reuse only successful answers for the same project, current index, target, query and flags. Inspect each batch child's `ok` and `result.index`; outer success never clears a failed child. Missing, stale, root-mismatched or degraded evidence cannot settle the question. A valid empty list is an answer, not a miss. Completeness is direction-scoped, not an untruncated enumeration. Necessary source-body, test-quality, dynamic-behavior and independent-review reads remain allowed.

`uncovered` reports absent static test callers and mocks, not measured line coverage; mock relationships do not prove implementation execution. Missing measurements are unknown, not zero. Module scope is exact: enumerate child modules explicitly for package-wide questions.

## Coverage metadata in output

Each `codemap-py query` result carries `index` block with per-command coverage fields:

- `index.method` — analysis technique used (`static-ast`, `import-graph`, `index-lookup`, `ast-flags`).
- `index.not_covered` — what method structurally misses (list); non-empty → surface as scope caveat in response. Targeted source/runtime evidence may answer a different dynamic-behavior question; do not claim it makes the static graph complete.
- `index.hint` — actionable alternative if deeper coverage needed (e.g. grep pattern for hook-registered callers).
- `index.remedies`, `index.dynamic_sites` — when present, one action per incomplete-coverage reason, and a count of dynamic imports/`getattr` calls the static index cannot resolve; relay both with the caveat.
- `index.confidence: "exact"` — exact within the reported method and scope; does not override freshness, completeness or truncation limits.

**Codemap = primary codebase navigation tool.** Do NOT grep/bash to re-verify what codemap already returned. When `not_covered` non-empty: (1) include one-line caveat — "Note: callers via [not_covered items] not included — structurally invisible to static AST"; (2) log gap:

In the data heredoc below, supply the subcommand and target as JSON strings and replace `<raw_index_json>` with the query result's raw `index` object. Keep JSON string escapes, including escaped newlines, so no data line can equal the distinctive `CODEMAP_GAP` delimiter; never splice these values into shell source. Python extracts `not_covered` and optional `hint`, resolves the Git top level with a current-directory fallback, and appends the record. Gap logging never blocks the caller: a failed write or invalid input emits one stderr diagnostic and continues.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py 2>/dev/null) python -I -c '
import datetime, json, os, pathlib, subprocess, sys
try:
    payload = json.load(sys.stdin)
    index = payload["index"]
    record = {"ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "cmd": payload["cmd"], "target": payload["target"], "not_covered": index["not_covered"], "hint": index.get("hint", "")}
    root = ""
    plugin = pathlib.Path(os.environ["PLUGIN_ROOT"])
    if plugin.is_absolute():
        sys.path.insert(0, str(plugin / "src"))
        try:
            from codemap_py._process import run_text
            repo = run_text(["git", "rev-parse", "--show-toplevel"], timeout=30, check=True)
            root = repo.stdout.strip()
        except (ImportError, OSError, subprocess.SubprocessError, UnicodeError):
            pass
    ledger = (pathlib.Path(root) if root else pathlib.Path.cwd()) / ".cache" / "codemap" / "gaps.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record) + "\n")
    if not root:
        print("codemap gap log: using current directory (git root unavailable)", file=sys.stderr)
except (OSError, ValueError, KeyError, TypeError):
    print("codemap gap log skipped", file=sys.stderr)
' <<'CODEMAP_GAP' || printf '%s\n' 'codemap gap log skipped' >&2
{"cmd": "<subcommand>", "target": "<target>", "index": <raw_index_json>}
CODEMAP_GAP
```

(3) Continue achieving goal — do NOT abandon task because of structural gap.

When `method=index-lookup` + `confidence=exact`: reuse the lookup subject to the same freshness and scope limits; avoid redundant verification of that fact.

## Effort-tier guidance

Scale query set to task blast-radius; more queries cost more tokens.

Set `CODEMAP_QUERY_KIND=skip`, skip Codemap when exact file+symbol supplied for a localized edit and no caller, dependency, blast-radius, test-impact, or coupling fact remains unresolved. Explicit structural query or tool requirement overrides this skip; otherwise set kind for smallest complete query.

- **quick** (one unresolved structural fact): run only `central`, `callers`, `blast`, `dependencies`, `test-impact`, or `coupling` matching that fact. Do not add centrality or transitive walk by default.
- **standard** (feature/fix touching one module): add `fn-blast` + `symbol --with-imports`; add wrapper's per-agent dimensions.
- **deep** (multi-module / public-API change): run per-affected-module reverse-dependency batch (below), tier blast radius.

## Extended scan — multi-file / API changes

Task touches multiple modules or changes public-API surface → run per-affected-module reverse-dependency scan. Interpret: non-empty `rdeps.imported_by` = external callers affected; `coupled` output = modules ranked by `internal_dep_count`; use only in-scope modules with `internal_dep_count` ≥ 20, never the repo-wide list. Fallback for one known module: `codemap-py query rdeps <mod> --exclude-tests`.

Risk tier by `importer_count` from a successful result:

- `>= 5` → HIGH blast radius — flag before proceeding.
- `1–4` → MODERATE — note in plan/report.
- `0` → LOW — proceed normally.
- Query failure or missing `importer_count` → unknown — report unavailable evidence; never substitute zero or LOW.

> Batch producer (plugin `bin/` script or inline per-module loop) and any persisted-cache artifact are plugin-local — those paths live in wrapper, not here.

## Targeted-edit pattern (known symbol, large file)

Known symbol + file >~300 lines: `symbol <mod::name>` → take line span → `Read(offset=span_start−10, limit=span_len+20)` → Edit. Slice Read suffices — Edit needs only target's slice, not whole file. Spans come from index; file changed since scan → spans may drift (self-heal usually covers it). Edit errors "Found N matches" (`old_string` not file-wide unique) or no-match (drifted) → full `Read`, then Edit with larger unique `old_string`.

## Result-prepend contract

Prepend returned results as `## Structural Context (codemap)` section to any agent spawn prompt, with hotspot JSON + per-query output. `codemap_evidence:` line at end of block reports retrieval reliability; agents may skip re-querying only when `completeness=exhaustive`. `codemap-py` unavailable or index missing → emit one-line ⚠ to stderr, proceed with file-read context.

## Change set at a reviewed head

Only when wrapper supplies worktree at reviewed head, its diff file and head commit (review, resolve, remediation of change set at another head): `codemap-py context --root <worktree-at-head> --diff-file <diff> --expect-head <sha> --out <run-dir>/codemap-structural-context.json` replaces batch above for that change set. Wrapper without those inputs keeps batch above. Builds/refreshes index for that head outside the worktree, returns `diff-impact` or one closed cause slug plus low-confidence text-search fallback. Record, status, cause table, fallback rules: `shared/structural-context-contract.md` (same install; `resolve_shared_path.py codemap-py shared`). Report missing structural context only by cause slug; launcher absent → consumer records `codemap-not-installed`, exit `127` → `codemap-interpreter-unsupported`.
