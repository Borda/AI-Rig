<!-- file: codemap-context.md — consumers: plugins/cc_develop/skills/{plan,fix,feature,refactor,review}/SKILL.md, plugins/cc_oss/skills/review/SKILL.md -->

**Structural context (codemap-py)** — callers reload their own persisted `CODEMAP_ENABLED` and currency sentinels before each query batch; skip the batch if disabled. Callers also pre-set `TARGET_MODULE` (dotted), `TARGET_FN` (bare function name), `CODEMAP_QUERY_KIND`, and `CODEMAP_CURRENCY`; the provider batch passes `--no-heal` while currency is stale or inherited `SCAN_NO_AUTOBUILD=1` is set. Use `skip` for a fully localized edit, a task-fit kind for one unresolved structural fact, `standard` only when broader context is justified.

**Wrapper** — query mechanics, batch pre-flight bash, evidence-line contract, completeness/staleness semantics, coverage-metadata rules, targeted-edit pattern, and effort tiers live in codemap-shipped contract. Resolve the active `codemap-py` install (registry first, never a newer orphaned cache dir) and read its contract — no local copy, so the text always matches the CLI actually installed:

```bash
# gate before resolve: absent CLI spawns nothing; && chain keeps set -e off resolver exit 1
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
command -v codemap-py >/dev/null 2>&1 && _CODEMAP_SHARED=$(python -I "$PLUGIN_ROOT/bin/resolve_shared_path.py" codemap-py claude-skills/_shared 2>/dev/null) && python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_CODEMAP_SHARED/codemap-context.md" --plugin-name codemap-py 2>/dev/null || echo "codemap contract absent — use fallback below"
```

Contract (version as loaded) — follow §Batch pre-flight pattern (run with `TARGET_MODULE`/`TARGET_FN`/`CODEMAP_QUERY_KIND`), §Evidence-line contract, §Coverage metadata, §Targeted-edit pattern, §Effort-tier guidance.

**Fallback when codemap plugin absent**: `CODEMAP_QUERY_KIND=skip` → run no Codemap command. Else run only the task-fit query when known, falling back to `codemap-py query --timeout 5 central --top 5 2>/dev/null`; treat output as advisory only, never as complete without metadata; proceed with targeted file reads for the rest. Never break load.

## Per-agent query map (develop dimension)

Extends contract core map with develop's dimension queries:

- `central --top 5` — global blast-radius baseline (sw-engineer, architect)
- `fn-rdeps --exclude-tests` — direct callers; benchmarked (94k vs 1M+ tokens, +40pp accuracy); run first (sw-engineer)
- `fn-blast` — transitive caller impact when depth > 1 needed (sw-engineer)
- `uncovered --top 20` — missing static test callers and mocks, not measured line coverage (qa-specialist)
- `mock-rdeps` — static mock relationships; mocking a symbol does not prove its implementation was exercised (qa-specialist)
- `undocumented` — docstring gaps (doc-scribe)
- `symbol --with-imports` — contract reading without re-reading file (all agents)

> Reuse gate: reuse a supplied answer only for the same project, current index, target, query and flags; skip its duplicate pre-flight call. Require success and direction-complete metadata. For batch children require `ok: true` and inspect `result.index`; `ok: false` is a failure, never an empty answer. Missing metadata, `stale`, root mismatch, degraded or incomplete results need targeted fallback. Use legacy `exhaustive: true` only when `query_complete` is absent. A valid empty list settles that scoped query; truncation does not enumerate all matches. Necessary source-body reads, test-quality checks, dynamic behavior and required independent verification remain allowed.

Results returned: prepend `## Structural Context (codemap-py)` block to foundry:sw-engineer spawn prompt with hotspot JSON + per-query output, followed by the reuse gate above verbatim and this **codemap-first protocol** (own copy — self-contained, no cross-plugin reference): (1) **Skill-first** — use the block above before any Grep/Glob/Read aimed at imports, callers, or symbol contracts for a symbol already listed there. (2) **Query choice inheritance**: the orchestrator supplies the invocation’s exact enabled/currency sentinel paths in this prompt. Before every fresh shell that queries Codemap or runs a querying helper, reload those files; disabled means no queries, stale means `export SCAN_NO_AUTOBUILD=1` before the command. Retain an inherited freeze. This also applies to fallback and impact/test-selection helpers. **Bounded call budget** — symbol not listed → up to 3 additional `codemap-py query` calls this task. (3) **Hard stop on `query_complete: true`** (legacy `exhaustive: true` only when `query_complete` is absent) — a result passing the reuse gate is final for its direction, no follow-up Grep/Read/query to re-confirm it. `codemap-py` not found or index missing: emit ⚠ warning to stderr (`>&2 echo "⚠ codemap-py: codemap-py unavailable or index missing — context reduced to central --top 5"`), omit the protocol paragraph, proceed.

Note: `foundry:sw-engineer` also carries its own `<codemap_context>` pre-flight (workflow step 00), reuses supplied answers passing the reuse gate and queries only missing directions — protocol above governs the query output this wrapper hands the agent inline; sw-engineer's own step 00 governs what remains unanswered on spawn.

## Extended scan — multi-file / API changes (develop batch producer)

Contract §Extended scan defines risk tiers (`>=5` HIGH, `1–4` MODERATE, `0` LOW). Develop's batch producer:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CODEMAP_CURRENCY  2>/dev/null < "${TMPDIR:-/tmp}/dev-codemap-currency-${CSID}" || CODEMAP_CURRENCY="no_index"
if [ "$CODEMAP_CURRENCY" = "stale" ]; then export SCAN_NO_AUTOBUILD=1; fi
python -I "$PLUGIN_ROOT/bin/codemap_scan.py" --source=diff  # timeout: 15000
```

> Interpret: `rdeps` output = external callers affected; `coupled` output = modules ranked by `internal_dep_count`; use only in-scope modules with `internal_dep_count` ≥ 20, never the repo-wide list.
>
> Fallback (specific known module): `codemap-py query rdeps <mod> --limit 10 2>/dev/null || true`.

## Review-pipeline injection (oss:review, develop:review)

Review orchestrators run v5 pre-flight queries **per changed module** before spawning dimension agents, persist structured output, pass to each agent as `CODEMAP_CONTEXT` so agents skip only equivalent structural retrieval. Pre-flight queries are module-level only: a name-only changed-files list cannot supply the `module::fn` qualified names required by `fn-rdeps` and `fn-blast`. Derive function-qualified names from changed hunks before using function-level queries:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CODEMAP_CURRENCY  2>/dev/null < "${TMPDIR:-/tmp}/dev-codemap-currency-${CSID}" || CODEMAP_CURRENCY="no_index"
if [ "$CODEMAP_CURRENCY" = "stale" ]; then export SCAN_NO_AUTOBUILD=1; fi
codemap-py query --timeout 5 rdeps       "$MODULE"            2>/dev/null;  # importer count → risk tier
codemap-py query --timeout 5 mock-rdeps  "$MODULE"            2>/dev/null;  # mock coverage (v4.1)
codemap-py query --timeout 5 uncovered   --top 20 "$MODULE"   2>/dev/null;  # test gaps (v4.2)
codemap-py query --timeout 5 xrefs --broken      "$MODULE"    2>/dev/null;  # stale doc refs (v4.5)
codemap-py query --timeout 5 undocumented "$MODULE"  2>/dev/null;  # doc coverage (v4.4)
```

> Per-agent consumption:
>
> - `qa-specialist` — read `uncovered` + `mock-rdeps` first; skip manual test-file grep for symbols codemap already classifies; retain source reads for assertions, behavioral coverage and gaps under the reuse gate
> - `doc-scribe` — read `undocumented` + `xrefs --broken` first; skip docstring-scan reads on listed symbols
> - `sw-engineer` — read `rdeps` first (importers per changed module); `fn-rdeps`/`fn-blast` only when a concrete `module::fn` qname known (dimension queries above)
> - `challenger` — unchanged; always reads source directly
>
> **Bounded call budget + hard stop** (mirrors the `review-codemap-preflight.md` spawn-prompt block — update both together): symbol not covered by pre-flight batch above → up to 3 additional `codemap-py query` calls this review pass. A result passing the reuse gate and carrying `query_complete: true` (legacy `exhaustive: true` only when `query_complete` is absent) is final for that direction — no follow-up Grep/Read/query to re-confirm it.

## Review→resolve pre-flight cache (persisted artifact)

Review runs per-changed-module pre-flight batch once (§Review-pipeline injection). Follow-on skill on same PR — `oss:resolve` after `/review` — otherwise re-issues identical `rdeps`/`mock-rdeps`/`uncovered`/`xrefs`/`undocumented` queries for same modules. Persisted cache lets follow-on **reuse** those answers.

**Artifact shape (report §5.3)** — one file per module at `.temp/<run>/codemap-context/<module>.json`, split into stable *prefix* (index-derived, content-hashed + git-sha stamped) and volatile *delta* (touched files, exhausted queries, notes) so a later cross-skill handoff generalizes without rework:

```json
{"module": "pkg.mod",
 "prefix": {"git_sha": "<index git_sha>", "scanned_at": "<index ISO ts>", "index_stamp": "<canonical-path>:<size>:<mtime_ns> of index file", "content_hash": "<sha256>", "answers": {"rdeps": {...}, "fn-rdeps": {...}}},
 "delta": {"touched_files": [], "exhausted_queries": [], "notes": []}}
```

**Freshness rule** (fail-closed, three conditions — all must hold): `prefix.git_sha` matches current index `git_sha`; `prefix.scanned_at` not older than current index `scanned_at` (rebuilt index — newer `scanned_at` — invalidates every artifact); `prefix.index_stamp` still equals index file's `<canonical-path>:<size>:<mtime_ns>`. Stamp makes the rule fail closed without trusting index-declared metadata: an `--incremental` re-scan, a restored backup, or a manual edit can leave `git_sha`/`scanned_at` untouched, invisible to the first two checks alone. An artifact written before the stamp field existed carries none, is re-queried rather than trusted. Verdict reasons from `codemap_cache.py read`: `fresh` · `git_sha_mismatch` · `index_rebuilt` · `index_stamp_mismatch` · `content_hash_mismatch` · `missing_freshness_metadata` · `invalid_freshness_metadata`. Missing SHA/timestamps and invalid or timezone-naive timestamps reject reuse; compare timezone-aware timestamps as instants. Old path-free stamps reject reuse. Health metric: `reuse_ratio` = reused answers / total persisted.

**Writer/reader ownership** — the `write` / `read` / `report` subcommands of `codemap_cache.py` ship in the oss plugin and run only from `oss:resolve`; develop never invokes them. develop's part of the contract is the producer side: `develop:review` persists its pre-flight batch blob as `$RUN_DIR/codemap-context.md`, and `oss:resolve` materializes the per-module artifacts above from that blob on first use. No `oss` plugin installed → nothing reads the blob and every module is re-queried live; no develop behaviour changes.
