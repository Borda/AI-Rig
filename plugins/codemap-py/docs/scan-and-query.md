# Codemap-py — build and query the index

[📖 Codemap-py README](../README.md)

Building the index, the scan flags, performance and exclusions, and every query subcommand with its completeness contract. The README quick start is enough to begin; come back here when you need a flag or a subcommand.

<a id="-build-and-query-the-index"></a>

## 🗂️ Build and query the index

| At a glance | Detail |
| -- | -- |
| Build | `codemap-py index`, via `/codemap-py:scan-codebase` or the CLI. |
| Query | `codemap-py query <subcommand>`; results are JSON with an `index` coverage block. |
| Check | `codemap-py doctor [--json]` reports interpreter, plugin root and index path. |

The canonical CLI is:

```text
codemap-py index [--root PATH] [--incremental] [--with-coverage PATH] [--timeout N]
codemap-py query [global flags] <subcommand> ...
codemap-py doctor [--json]
codemap-py integrate {audit,plan,apply,sync,demo} ...
```

Index build flags:

- `--incremental` requires an existing v3-or-newer index.
- `--with-coverage` reads a `.coverage` SQLite file when the optional dependency is available.
  - Each incremental scan replaces previous measurements, even if the source files and database timestamp are unchanged.
  - Supply the database on each scan to retain coverage. Omitting it or supplying a missing database clears previous annotations.
- Query help is authoritative for the complete subcommand and flag list; the groups are in [Query-code subcommands](#query-code-subcommands-and-completeness-contract).

`doctor` reports the selected interpreter, plugin root, support status and resolved index path, plus `hook_failures`.

- For each runtime (`claude`, `codex`) and each hook it shows `count` (failures the hook swallowed, capped at 50), `last_class`, `last_time` and `last_success` (UTC).
- Text output appends one `hook_failures.<runtime>.<hook>: count=… last_class=… last_time=… last_success=…` line per hook, with `-` for an unset value.
- A hook that fails on every call shows a rising count; a hook that stopped running shows a missing or stale `last_success`.
- Only the exception class name and UTC times are stored, under `.cache/codemap/logs/<runtime>/hook-health/`.

Most query results include an `index` block. Read it before treating a list as final:

| Field | Meaning |
| -- | -- |
| `stale` | The index may no longer describe the working tree. |
| `query_complete` | Describes graph coverage for the queried direction; it does not mean a display list was not truncated. |
| `confidence`, `truncated`, `total_available` | Result completeness. The default display limit is bounded for several list commands; use `--limit 0` where that command supports it when the full set matters. |
| `not_covered` | Static-analysis blind spots; it should remain in the final reasoning. |
| `remedies` | Present on an incomplete answer (`query_complete: false`); see below. |
| `dynamic_sites` | Present when the search set holds a dynamic call the scanner cannot resolve; see below. |

- An incomplete answer (`query_complete: false`) also carries `remedies`, in the full and the compact block.
  - It holds one `{reason, remedy}` record per active reducer, not only the first, in priority order, so the first `reason` equals `completeness_reason`.
  - Each `remedy` is a fixed one-line action; the `note` carries the same text.
  - A collision remedy names the fix: exclude the unwanted copy (`[tool.codemap] exclude` or `.codemapignore`) or list its root first in `src_roots`, then run a full scan.
- An answer whose search set holds a dynamic call the scanner cannot resolve carries `dynamic_sites` (`{count, modules, scope, check}`), whether or not it is complete.
  - It counts `import_module`/`__import__` calls with a non-literal argument and `getattr` calls with a computed name on an indexed module.
  - For `deps` and `symbols` it covers the queried module only (`scope: "module"`); for every other query it covers the whole index (`scope: "index"`).
  - It never makes an answer incomplete; inspect those call sites before relying on the answer.

Index preparation and self-heal:

- Ordinary queries automatically prepare a missing canonical index and check discovered working-tree source, documentation and consumed configuration bytes for bounded incremental self-heal, including unstaged edits, additions and deletions.
- Nested Git worktrees use their own index, never an ancestor checkout's.
- `SCAN_NO_AUTOBUILD=1` or `--no-heal` disables query-time preparation; explicit foreign/custom indexes are not implicitly created or rewritten.
- A self-heal stands down when a writer takes the index while the query is reading it (most often another query's own heal) and answers from the index it already loaded. A refresh already running when the query started is waited out by the read lease, after which no heal is needed.
- An explicit scan is the predictable choice after a clone, a large change, a branch switch, or when a query reports stale/degraded coverage.

The shared Claude context contract runs its selected queries directly and reports partial pre-flight retrieval when any requested query fails, misses or lacks completeness metadata.

- Consumer gates persist successful preparation, stale continuation and explicit skips; later queries carry `--no-heal` after a stale choice.
- Consumers retain per-child batch outcomes and reuse matching fresh answers without suppressing necessary source or test-quality inspection.

### Scan-codebase flags, performance, and exclusions

> [!NOTE]
>
> The scan skill dispatches `codemap-py index`; it does not answer a query.

| Flag | Contract |
| -- | -- |
| `--root PATH` | Scan the selected project root instead of the Git root or current directory. |
| `--incremental` | Re-parse changed files against an existing v3-or-newer index; without one, fall back to a full scan. |
| `--with-coverage PATH` | Attach per-symbol line coverage from a `.coverage` SQLite file when `coverage>=7.4` is installed. |
| `--timeout N` | Set a hard timeout in seconds; `0` means no limit. Unix uses `SIGALRM`; hosts without it use a supervising parent process, with the same exit code 2. |

- The full scan walks Python files with `ast.parse`, records imports, symbols, calls, hashes, source-root metadata, and degraded-file reasons, then writes one JSON index.
- Incremental mode compares stored Git blob hashes or non-Git content hashes and reparses modules whose test classification has changed.
- `setup_scan_env.py` validates the arguments before any scan.
  - An unknown flag or `--root` without a value stops with the message printed unchanged, while a quoted value such as `--root "a --b"` is accepted.
  - A failure parsing the arguments stops the run instead of starting a default scan.
  - The index path is derived from the scan root (`<root>/.cache/codemap`), or from the Git root when `--root` is absent or `.`.
- Build duration varies with repository size and filesystem; the scanner reports indexed and degraded counts, so no fixed timings are promised.
- Run a full scan after clone or a large structural change, and use incremental mode after smaller changes or when a currency gate requests it.

```text
/codemap-py:scan-codebase
/codemap-py:scan-codebase --incremental
/codemap-py:scan-codebase --root services/api
codemap-py index --with-coverage .coverage
```

Built-in pruning excludes `.git`, virtual environments, build/dist/cache trees, `node_modules`, scratch/report directories, and dot-directories. Add project-specific exclusions in either form:

```toml
[tool.codemap]
exclude = ["vendor-copy", "generated/*.py"]
src_roots = ["packages/core/src", "services/api/src"]
```

```text
# .codemapignore: one directory name or fnmatch path per line
vendor-copy
generated/*.py
```

- A bare name prunes matching directories anywhere; a path or glob matches a project-relative file path.
- Exclusions are recorded in `excluded_roots` and do not trigger incremental rebuilds.
- `src_roots` is ordered: the first matching root determines module naming and collision priority.
- The index records effective roots and any deterministic module-name collisions so a result is not mistaken for a complete graph.

### Query-code subcommands and completeness contract

The query CLI reads an existing index and emits JSON. Feature-gated commands report that an older index must be rebuilt rather than silently returning an incomplete answer.

| Group | Commands and purpose |
| -- | -- |
| Modules | `deps <module>`, `rdeps <module> [--limit N]`, `path <from> <to>`, `central [--top N]`, `coupled [--top N]`, `list [--limit N]`, `packages` |
| Symbols | `symbol <name> [--limit N] [--exclude-tests] [--with-imports]`, `symbols <module>`, `find-symbol <regex> [--limit N] [--exclude-tests]` |
| Calls | `fn-deps <module::symbol>`, `fn-rdeps <module::symbol> [--exclude-tests]`, `fn-central [--top N] [--exclude-tests]`, `fn-blast <module::symbol>` |
| Tests and edges | `test-impact <module[::symbol]> [--no-mocks]`, `mock-rdeps <module[::symbol]>`, `fixture-rdeps <fixture>`, `fixture-graph <test-file>`, `subprocess-deps <module>`, `subprocess-rdeps <module>` |
| Coverage and docs | `coverage <module[::symbol]>`, `coverage-gap [module] [--all] [--threshold P]`, `uncovered [module] [--all] [--sort loc, name, or module] [--top N]`, `undocumented [module] [--all]` |
| Cross-references and dead code | `xrefs <symbol-or-module> [--broken]`, `dead-symbols [--min-loc N]`, `dead-modules` |
| Composite | `diff-impact [--base REF] [--diff-file PATH]`, `batch [JSON-ARRAY or JSON-PATH or stdin]` |

`fixture-graph` expands each requested root independently.

- Within a root, repeated dependencies have `reference: true` and an empty `depends_on`; their full expansion appears earlier in that root's tree.
- A top-level `truncated: true` means the shared 1,000-node budget or depth cap omitted part of the graph; affected nodes can also carry `truncated: true`.
- A `cycle: true` node identifies a dependency cycle.

Every query accepts these global flags before or after the subcommand:

| Flag | Meaning |
| -- | -- |
| `--index PATH` | Selects the index file. |
| `--root PATH` | Resolves paths only; it does not retarget or rebuild an index, and a mismatch forces `query_complete=false`. |
| `--timeout N` | Sets the query timeout. |
| `--no-heal` | Answers from the existing index without bounded query-time refresh. |
| `--verbose-coverage` | Keeps the full coverage block on every query. |
| `--compact` | Reduces repeated coverage metadata. |
| `--format tsv` | Writes a table result as a header line plus tab-separated rows; the metadata envelope moves to stderr. JSON remains the default. |

`--timeout` details:

- `find-symbol` has a 5-second search deadline by default, including direct and batch entrypoints.
- Explicit timeouts use `SIGALRM` on Unix and a watchdog thread where it is unavailable, and `find-symbol` regex matching also has a bounded worker.
- Pattern length and known-danger checks remain input limits, not a complete regex-safety proof.

`--format tsv` details:

- It is refused for any result that is not a single table of flat, uniform records, so a nested value is never flattened into an unparsable cell.
- The batch pre-flight requests it for `central`, `coupled`, `fn-rdeps` and `fn-blast`; `rdeps`, `test-impact` and `symbol` stay on JSON.

#### Query contracts

Modules:

- The module group also includes `import-types <module>`.
- `deps` accepts `--stdlib`, `--third-party`, or `--internal`; `rdeps`, `central`, and `coupled` accept `--entity TYPE` for indexed project, test, docs, or example entities.
- `rdeps --limit N` previews static `imported_by` only; `dynamic_imported_by` and `config_refs` remain exhaustive. Default `rdeps` and `rdeps --limit 0` return every static importer.
- `path` returns exit 0 with a null path and reason `no-import-path` when known modules are disconnected; unknown-module and filesystem failures remain errors.

Symbols and calls:

- Symbol responses expose `stale` and `stale_reason` when recorded line ranges no longer match source.
- Function results carry call-edge resolution (`import`, `local`, `self`, `star`, or `unresolved`); `fn-rdeps` reports distinct caller count, not raw call-site multiplicity.
- A method call on a receiver whose class the source states produces a call edge marked `inferred` in the index.
  - The stated forms are a constructor assignment, an annotation (including `Optional[C]`, `C | None` and string annotations), an instance attribute set from either, `super()`, a class-qualified call through an imported class, and an inherited `self.method()`.
  - An annotation may use a class imported only under `if TYPE_CHECKING:`.
  - The receiver must be an indexed class and the method is found in its hierarchy before any unindexed base; anything else stays unresolved.
  - `fn-rdeps`, `fn-deps`, `fn-blast` and `test-impact` count inferred edges like recorded ones, so `dead-symbols` reports fewer dead methods.
  - `fn-rdeps` marks a `called_by` row `inferred: true` when every edge that makes that symbol a caller is inferred; rows with a recorded edge are unchanged, and no other verb shows the marker.
  - On the rich and click census, the sample the rules were developed against and with no held-out call-graph run yet, this raised caller recall from 0.555 to 0.854 at precision 0.995.
- A name bound by `from module import *` is followed to the indexed module that defines it, also through further star imports, and the call edge is marked `inferred`. Star-importing a package also links the submodules it exposes, so `rdeps` lists that importer.
- When a parameter's annotated class is never imported in its file, `fn-rdeps` and `fn-blast` on the method it could reach answer with `query_complete: false` and the reason `receiver_unbound`, because that call may be a missing caller.
- `fn-deps`, `fn-rdeps`, `fn-blast`, and function-level `test-impact` accept `module::symbol`, a dotted `module.symbol` (split at the longest indexed module prefix), or a bare function or `Class.method` name defined once in the index. A rewritten target reports the caller's spelling in `normalized_from`.
  - A name matching several symbols, a bare method name with no class (`open` against `Box.open`), or a name that is also the last segment of an indexed module (`cli` beside `tools.cli`) exits with a `candidates` list instead of guessing.
  - `test-impact` still treats an exact indexed module name as module-level impact.
- Every target-resolution failure adds `rejected_target` (the caller's target as supplied) to its JSON error beside the unchanged exit code.
  - Exit 1 also covers provider-side failures such as an invalid index or a disabled feature.
  - A consumer tells "this target does not resolve" from "this provider cannot answer" by that key, never by the message text.
- The scanner records `Foo()` as a call to `Foo`, so a `Foo.__init__` target also counts every `Foo()` call site, in direct callers and at each step of `fn-blast` and `test-impact` walks.
  - Such payloads carry `constructor_callers_merged: true` and add `inherited-constructors` to `not_covered`, because the index records no class bases and no `super().__init__()` edge.
- A method or constructor with zero static callers returns a `hint` from `fn-rdeps`, `fn-blast`, and function-level `test-impact`: instance calls on a receiver whose class the source does not state (`obj.method()`), property reads, bound-method references, and dynamic dispatch are not resolved statically, and a reference search is suggested (`grep -rnE "\.method\b"`, or `"\bClass\b"` for a constructor).
  - A protocol (dunder) method such as `__len__` or `__eq__` gets no search: Python calls it implicitly, so zero references is expected and never means unused, and its hint opens with "Never delete".
  - A `test*` method in a test module gets no hint, since the test runner calls it.
  - The hint is advisory and does not change `query_complete`; a complete answer that carries it no longer claims grep verification is not needed.

Dead code:

- `dead-symbols` and `dead-modules` count an entry point declared in the root `pyproject.toml` (`[project.scripts]`, `[project.gui-scripts]`, `[project.entry-points.<group>]`, `pytest11` included) as a reference.
  - A target `pkg.mod:Cls.method` keeps both `Cls` and `Cls.method` off `dead-symbols`, and the target module leaves `dead-modules`.
  - A module-only target exempts the module but no symbol in it. Other config-file references still do not keep a module off `dead-modules`.
  - Index generation 16 adds this data, so older indexes rebuild once.
- A `dead-symbols` or `dead-modules` finding that outside code could import carries `possibly_public: true`, and the payload then carries one fixed `possibly_public_check` sentence.
  - For `dead-symbols` that means symbols of a top-level module or of a package `__init__.py` without `__all__`.
  - For `dead-modules`, a top-level module, a package `__init__.py`, or a module declaring `__all__`.
  - The hint never removes a finding or changes a count.

Dynamic importers:

- `rdeps` also lists dynamic importers resolved from a module-level string constant (`import_module(TARGET)`, `via: "constant"`, `line` = the constant's line), from a PEP 562 lazy-import map read by a module `__getattr__` (`via: "lazy_getattr"`), and from a bare `import_module("x")` imported from `importlib`.
- `getattr(module, "name")` with a literal name on an indexed module is recorded in the index (`getattr_refs`) but no query reads it yet.
- None of these forms changes the import graph, `rdep_count` or `dead-modules`.

#### Direction and scope rules

- `rdeps` means importers; `deps` means imports.
- `fn-rdeps` means direct callers; `fn-blast` means transitive callers — use it only for an explicitly transitive request.
- `central` ranks reverse imports; `coupled` ranks internal import count. Under `--exclude-tests` a module with no production importer reports a count of 0, never its test-inclusive count.
- To order or threshold modules a previous query returned, pass them to `central --among <a,b,c>` rather than filtering a repository-wide ranking by hand.
  - `unmatched` names every requested module the ranking did not cover, and a scoped ranking returns every candidate unless `--top` is given.
- `rdeps` reports `importer_count`, and `excluded_test_importer_count` alongside it under `--exclude-tests`, so both totals come from one call; never derive one by subtracting a second call from the first.
- For direct test-module importers, use `rdeps` and filter test modules; reserve `test-impact` for transitive affected-test selection.
- Use `symbol --with-imports` for a source slice plus its module imports, `find-symbol` for a regex, and `path` for the shortest import chain. `find-symbol` name matches are override candidates, not inheritance proof.

#### Batch and diff behavior

- Batch input is a JSON array of objects such as `[{"cmd":"rdeps","args":["mypackage.auth"]}]`, passed inline as the argument, as a path to a file holding one, or on stdin via `-` (the default).
- Items execute in one process and share one index load; nested `batch` and `diff-impact` items are rejected.
  - Each item retains its own `result.index` completeness, truncation, total, and scope metadata, and per-item failures remain on that item.
  - The top-level index is a conservative summary and cannot upgrade an item. Skills keep standalone queries as the default.
- `diff-impact` reads changed files and hunks from the selected project, or from the patch supplied with `--diff-file`.
  - It reports per-module reverse dependencies, internal import counts, function callers and a union of affected tests.
  - The union includes changed `test_*.py` and `*_test.py` files even when nothing imports them.
- `test-impact` and `diff-impact` follow indexed fixture dependencies from test support modules to their consuming tests.
  - A fixture symbol selects its own consumers, including tests reached through dependent fixtures. They omit support files such as `conftest.py` from the pytest command.
  - An unresolved dependency leaves the selection incomplete. This includes autouse fixtures, dynamic activation options and unavailable fixture declarations, even when some tests explicitly request the fixture.
  - Check custom collection rules and fixtures activated through hooks separately.
  - A C-quoted path (git's default for a non-ASCII name) is unquoted before it is mapped, and Git listings are read NUL-separated, so a non-ASCII module is neither dropped nor reported stale forever.
  - A `--diff-file` maps only its added lines, so a default three-context-line diff names the same changed symbols as the zero-context git path; lines split on newline only.
  - A changed method or constructor with zero static callers keeps the `fn-rdeps` `hint` on its `fn_rdeps` entry; the payload then adds a top-level `hint` stating how many there are and naming up to five, and lists the call graph's `not_covered` blind spots. A changed test method carries none of these.

#### Coverage metadata

Coverage metadata is intentionally dieted after the first query in a process:

- Use `--verbose-coverage` when each result must carry the full block.
- `query_complete` is direction-scoped graph coverage, not a guarantee that a list is untruncated; read `confidence`, `truncated`, and `total_available`.
- `symbol`, `find-symbol`, and list-like commands default to bounded output and accept `--limit 0` where documented.
- A complete graph with a capped display is still only a displayed slice; a truncated `rdeps` preview never settles exhaustive callers.

Interpretation sequence for the `index` block:

1. Query first; do not spend a call on an unconditional pre-scan or freshness probe.
2. Read `query_complete` as direction-scoped graph coverage.
3. Inspect `confidence`, `truncated`, and `total_available`; use `--limit 0` where supported when the complete list matters.
4. After a complete, untruncated result, do not re-query, read, or grep for the same structural fact; sibling queries for distinct dimensions still run when required. Source-body reads remain valid for distinct implementation or runtime details and explicit independent AST/oracle work.
5. For an incomplete or degraded result, use only a targeted fallback for the named gap (`stale`, `degraded`, `not_covered`, or similar); use `test-impact` when the open question is test choice.

`stale`, degraded modules, untracked files, root mismatches, and collisions lower confidence and require source/test review.

```text
codemap-py query --compact rdeps mypackage.auth --exclude-tests
codemap-py query fn-rdeps mypackage.auth::validate --exclude-tests
codemap-py query symbol validate --with-imports --limit 0
codemap-py query find-symbol '^Auth.*Handler$' --exclude-tests --limit 0
codemap-py query batch - < requests.json
```

See also:

- [Codemap-py — adaptive use](adaptive-use.md)
- [Codemap-py — honest limits](limits.md)
- [Codemap-py — benchmark evidence](benchmarks.md)
- [Codemap-py — skills](skills.md)
- [Codemap-py — integration with other plugins](integration.md)
- [Codemap-py — test impact, rename and telemetry](test-impact-and-rename.md)
- [Codemap-py — architecture and index locations](architecture.md)
- [Codemap-py — troubleshooting](troubleshooting.md)
- [Codemap-py — configuration and compatibility](configuration.md)
