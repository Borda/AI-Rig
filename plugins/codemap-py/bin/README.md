# 🧰 `bin/` — codemap-py runtime executables

This directory contains the installed runtime surface for codemap-py. The canonical user entry point is `codemap-py`; the `scan-index` and `scan-query` files remain compatibility launchers. The importable implementation lives under `src/codemap_py`.

- All Python executables require Python 3.10 syntax at the source level, while the public `codemap-py` dispatcher and its POSIX/Windows launchers require CPython `>=3.11,<3.15`.
- The dispatcher probes an eligible interpreter before importing the package.
- Set `CODEMAP_PYTHON` to an eligible executable when PATH discovery is insufficient; an invalid override is authoritative and does not fall through to another interpreter.

The importable implementation lives under `src/codemap_py`; these files are thin launchers, deterministic path/argument transforms, or session-scoped helpers.

`setup_scan_env.sh` is the only remaining shell file and is a deprecated `exec` shim for `setup_scan_env.py`, removed no earlier than `1.0.0` — the same window the `scan-index`/`scan-query` aliases carry. New callers use the Python entrypoint so the same behavior works on Windows.

**Complexity gate.**

- The repository-root `pyproject.toml` enables `C901` plus `PLR0911`/`PLR0912`/`PLR0915` at the standard limits (cyclomatic complexity ≤12, branches ≤12, statements ≤50, return points ≤6) and scopes enforcement to this plugin with a negated per-file-ignore (`!plugins/codemap-py/**`).
- Findings that predate the gate are listed as `per-file-ignores` with their counts — accepted debt, not a licence to add more.
- Re-measure after touching any listed file:

```bash
ruff check --select C901,PLR0911,PLR0912,PLR0915
```

<details>
<summary><strong>Contents</strong></summary>

- [User-facing launchers](#-user-facing-launchers)
- [Maintenance and analysis helpers](#-maintenance-and-analysis-helpers)
- [Internal compatibility shims](#-internal-compatibility-shims)
- [Portability and safety](#-portability-and-safety)

</details>

## 🧰 User-facing launchers

### `codemap-py` and `codemap-py.cmd`

`codemap-py` is the POSIX launcher; `codemap-py.cmd` is its Windows batch equivalent. Both forward arguments to `scripts/codemap_py_entry.py`, which dispatches `index`, `query`, `context`, `doctor`, and `integrate` without shell-command mode or dependency installation.

```text
codemap-py index [--root PATH] [--incremental] [--with-coverage PATH] [--timeout N]
codemap-py query [global flags] <subcommand> ...
codemap-py context --root PATH --diff-file PATH [--expect-head SHA] [--index-dir PATH] [--no-build] [--timeout N] [--out PATH]
codemap-py doctor [--json]
codemap-py integrate {audit,plan,apply,sync,demo} ...
```

The dispatcher returns `127` when no eligible CPython is found, `2` for invalid top-level syntax, and the underlying command's documented result for valid `index`, `query`, or `integrate` requests. `doctor --json` reports the selected interpreter, plugin root, support status, and resolved index path.

### `scan-index`

Thin compatibility launcher over `codemap_py.graph.main`. It discovers `.py` and `.pyi` files, parses them with `ast.parse`, builds import/call/test/mock/fixture/subprocess and documentation-reference metadata, and writes `.cache/codemap/<project>.json` or the flat `$CODEMAP_INDEX_DIR/<project>.json` override.

```bash
scan-index [--root PATH] [--incremental] [--with-coverage PATH] [--timeout N]
```

Use `codemap-py index` in new scripts. `--incremental` requires an existing v3-or-newer index; `--timeout` uses `SIGALRM` where the host provides it.

### `scan-query`

Thin compatibility launcher over `codemap_py.query.main`. It reads an existing index and emits JSON for module, symbol, call-graph, test-impact, fixture/mock/subprocess, documentation, coverage, dead-code, diff-impact, and batch queries. Run `scan-query --help` for the authoritative roster and flags.

```bash
scan-query rdeps mypackage.auth
scan-query fn-rdeps 'mypackage.auth::check' --exclude-tests
```

The canonical dispatcher calls the query engine in-process; this file remains for direct invocation and compatibility. Both paths use the shared read/write gate in the engine.

### `check-index-currency`

- Checks whether an index still matches the source tree.
- Git repositories use the stored Git identity plus dirty-file checks where possible; non-Git or older indexes fall back to stored file hashes.
- It reads the index under the shared read lease and prefers a false `stale` result to silently trusting uncertain state.

```text
check-index-currency --index-path PATH [--root PATH] [--field NAME]
```

It emits `{"status":"current"|"stale"|"no_index", ...}`. Exit `0` means current, `1` stale, `2` missing/unreadable or unavailable index, and `3` argument error.

<details>
<summary><strong>Launcher contracts and compatibility details</strong></summary>

`codemap-py` is the canonical dispatcher on POSIX and Windows.

- The POSIX launcher probes an explicit `CODEMAP_PYTHON` first and then eligible PATH interpreters; `codemap-py.cmd` performs the equivalent Windows probe through `py -3`, `python.exe`, and `python3.exe`.
- Both forward arguments unchanged to `scripts/codemap_py_entry.py`, which checks the supported CPython range before importing the package.

`scan-index` and `scan-query` are compatibility launchers for direct callers and older skill paths.

- New scripts should use `codemap-py index` and `codemap-py query`; the aliases still share the package's read/write gate and return the same structured exit-code contract.
- `scan-index --incremental` requires an existing v3-or-newer index, and its `--timeout` option is Unix-specific because it uses `SIGALRM`.

`check-index-currency` is a cheap preflight: in a Git repository it compares the stored Git identity and dirty tracked Python files, while non-Git or older indexes fall back to content hashes. It prefers a false stale answer to silently trusting uncertain state. Use it before treating a query list as complete, not as a replacement for the query's own coverage block.

</details>

## 🧰 Maintenance and analysis helpers

<details>
<summary><strong>Helper inventory</strong></summary>

These helpers are called by skills or maintainer workflows rather than ordinary project queries. They are listed here so installed-path debugging has one reference:

| File                         | Contract                                                                                                                                                                                                                                                                                                 | Exit codes                                                                                                                                                                                 |
| ---------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `anonymize.py`               | Copy qualified names in JSONL telemetry to stable salted pseudonyms; accepts a file or recursive directory input, preserves runtime topology, and keeps the salt separate from export output.                                                                                                            | `0` ok · `1` input unreadable · `2` refused output or directory `--output`                                                                                                                 |
| `check_index_smoke.py`       | Project `smoke_test_index.py` to compact `{ok, stale, age_hours}` JSON for shell callers.                                                                                                                                                                                                                | `0` ok+fresh · `1` stale or failed · `2` bad args                                                                                                                                          |
| `smoke_test_index.py`        | Validate an index file and report age-based freshness.                                                                                                                                                                                                                                                   | `0` ok and not stale · `1` invalid or stale                                                                                                                                                |
| `scan-stats.py`              | Print module, degraded-module, symbol, call-edge, and centrality counts for the root in `SCAN_ARGS`.                                                                                                                                                                                                     | `0` printed · `1` index missing/oversized · `2` root or cache escape                                                                                                                       |
| `resolve_proj_index.py`      | Resolve the project key and default index path; `--check` also reports existence.                                                                                                                                                                                                                        | `0` ok · `1` `--check` and index missing, or `CODEMAP_INDEX_DIR` unresolvable · `2` bad args                                                                                               |
| `resolve_index_env.py`       | Safely write resolved project/index values to session-scoped temporary files without `eval`.                                                                                                                                                                                                             | `0` ok · `1` no resolver output or index missing · `2` unknown flag · `3` unsafe plugin root or prefix                                                                                     |
| `join_avoidance.py`          | Recursively join flat legacy and runtime-scoped CLI/tool telemetry, preserving runtime/session identity and reporting per-runtime plus unattributed avoidance metrics.                                                                                                                                   | `0` ok, including zero events · `2` no `--logs` and no `--cli`/`--tools` pair                                                                                                              |
| `gen_deprecation_wrapper.py` | Generate the `pyDeprecate` wrapper used by `rename-refs --deprecate`.                                                                                                                                                                                                                                    | `0` printed · `1` malformed decorator or type                                                                                                                                              |
| `parse_scan_args.py`         | Parse scan skill arguments into the scan state consumed by setup helpers.                                                                                                                                                                                                                                | `0` parsed · `1` root validation, root traversal or NUL output failed                                                                                                                      |
| `parse_rename_args.py`       | Tokenize `rename-refs` arguments once, validate them before any edit, and write the `rename-*` session sentinels.                                                                                                                                                                                        | `0` valid · `1` arguments rejected · `2` usage · `3` unsafe prefix · `4` sentinel unwritable                                                                                               |
| `rename_snapshot.py`         | Journal each `rename-refs` source write (original bytes, mode, pre/post SHA-256, `git mv`) in a private session-scoped directory; `restore` is all-or-nothing: it undoes the run's recorded writes only when none conflicts, otherwise it restores nothing and reports every conflict.                   | `0` done · `2` usage · `3` refused (path, changed or unjournaled file, unsafe journal) · `4` restore refused, nothing restored · `5` `discard --retain` kept a leftover journal with edits |
| `parse_test_impact_args.py`  | Parse `test-impact` arguments into the target and `--no-mocks` sentinels.                                                                                                                                                                                                                                | `0` parsed · `2` malformed or sentinel not writable safely · `3` no target                                                                                                                 |
| `summarize_test_impact.py`   | Classify a `test-impact` query outcome, persist its fields as sentinels and print the report summary.                                                                                                                                                                                                    | `0` summary printed · `1` query failed or sentinel not writable safely                                                                                                                     |
| `test_impact_union.py`       | Build a mock-excluding whole-change affected-test union from captured diff-impact JSON.                                                                                                                                                                                                                  | `0` union printed · `1` invalid input or failed query                                                                                                                                      |
| `debrief_stats.py`           | Stream every telemetry shard and print the `debrief-coding` statistics as one JSON object.                                                                                                                                                                                                               | `0` printed · `1` no telemetry/crash · `2` bad args/output or oversized telemetry · `3` helper timed out · `4` requested anonymization failed                                              |
| `cm_json.py`                 | Copy fields of `codemap-py query` JSON answers (first match, caller summary, module path, index freshness, class range) into session-scoped sentinels for `rename-refs`, or narrow a `find-symbol` answer in place; unusable input writes fail-closed defaults.                                          | `0` written · `1` sentinel unwritable · `2` bad args · `3` unsafe prefix · `4` `narrow` input unusable                                                                                     |
| `rename_move.py`             | Check the source of a `rename-refs` module rename and move it with `git mv` after checking the target.                                                                                                                                                                                                   | `0` passed or moved · `1` check failed, nothing moved · `2` usage · `3` unsafe prefix                                                                                                      |
| `find_module_refs.py`        | Print residual `rename-refs` references (`__all__`, imports including indented ones, attribute uses, relative re-exports, packaging config, Sphinx roles, whole-word symbol names) as `path:line:text`, like `grep -rn` without needing a shell; can search only the files named by saved query answers. | `0` searched, with or without hits · `1` unusable `--files-from-json` answer or unreadable explicit source file · `2` bad args                                                             |
| `find_decorated_refs.py`     | Print the `@NAME.getter`/`@NAME.setter`/`@NAME.deleter` decorators and the `overload`-decorated definitions (sibling `.pyi` included) a `rename-refs` method rename must also touch, read from the parsed source, as `path:line:text`, without needing a shell.                                          | `0` searched, with or without hits · `1` unreadable or unparsable file or missing source class · `2` bad args                                                                              |
| `rename_caller_preflight.py` | Resolve every known caller of a `rename-refs` symbol rename to one verified source range through `codemap-py query symbols`, and publish the caller-ranges inventory only when all of them resolve.                                                                                                      | `0` inventory written · `1` a caller is unavailable, missing/ambiguous, out of range or mismatched · `2` bad args                                                                          |
| `anti_overwrite_path.py`     | Print the first free `<dir>/<stem>[-<branch>-<date>][-N].md` report path so a same-day rerun never overwrites an earlier report.                                                                                                                                                                         | `0` printed · `2` empty or traversing argument                                                                                                                                             |
| `setup_scan_env.py`          | Prepare portable scan state, paths, sentinels, and parsed arguments for `scan-codebase`.                                                                                                                                                                                                                 | `0` ok · `1` `scan-index` missing · `2` arg parse failed · `3` bad args · `4` state file unwritable · `5` arguments rejected                                                               |
| `setup_scan_env.sh`          | Deprecated POSIX `exec` shim to `setup_scan_env.py`; retain only for old call sites. It is not a Windows entry point.                                                                                                                                                                                    | inherits the Python script's code                                                                                                                                                          |

- `summarize_test_impact.py` also supports `--diff-impact`: `summarize_test_impact.py --diff-impact --rc N [--stderr-file PATH] --output-prefix NAME`, with captured diff-impact stdout on stdin.
- It emits compact JSON (`test_impact`, `unmapped_files`, changed module names/errors, and `index` completeness metadata) without writing sentinels.
- The prefix remains required.
- Query failure, non-JSON or missing diff fields exits `1`, never an empty test set.

`test_impact_union.py <diff-impact-json-path>` consumes the original captured diff stdout, including each module's `changed_symbols` (not the compact summary).

- It resolves `codemap-py` on PATH once and batches all distinct changed modules and symbols with `--no-mocks`; the batch has a 110-second timeout.
- On success (`0`), it prints JSON with a sorted deduplicated `test_impact` union (`test_files`, `total`, host-quoted `pytest_cmd`), diff gaps, `diff_index`, batch `index` and per-target `target_caveats`.
- Missing/unreadable input, no mapped targets, missing launcher, timeout, failed or malformed batch result exits `1` with a diagnostic; invalid CLI syntax exits `2`.
- Unmapped paths remain coverage gaps, never targets inferred from filenames.

`debrief_stats.py` exit `1` indicates absent telemetry only when stderr starts with `No codemap telemetry found`; another exit `1` is a helper crash and must relay stderr. `find_module_refs.py` also exits `1` when an explicit source file from a saved answer cannot be read; reference sites remain unknown.

- Exit codes are what a `SKILL.md` bash block branches on, so they are part of the contract, not an implementation detail.
- Use the installed plugin root supplied by the host when invoking helpers from a skill.
- Do not assume the source checkout, a sibling plugin, or a fixed home/temp directory exists.

`resolve_index_env.py` exists so a skill can read `PROJ`/`INDEX` without `eval "$(...)"`. Its handoff files are session-scoped, so the caller derives `CSID` once and reads them with `read`, never command substitution:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_index_env.py" --output-prefix "codemap-myproj"
IFS= read -r PROJ < "${TMPDIR:-/tmp}/codemap-myproj-resolve-proj-${CSID}" 2>/dev/null || PROJ=""
IFS= read -r INDEX < "${TMPDIR:-/tmp}/codemap-myproj-resolve-index-${CSID}" 2>/dev/null || INDEX=""
```

The helpers with security-sensitive boundaries are intentionally narrow:

- `anonymize.py` keeps its random salt separate from exported JSONL and refuses an output directory containing that salt;
- `resolve_index_env.py` writes resolved values to session-scoped temporary files without `eval` and validates plugin-root and output-prefix inputs;
- and `join_avoidance.py` reports repeated manual searches only when a preceding complete query answered the same module.

</details>

<details>
<summary><strong>Detailed helper API contracts</strong></summary>

The helpers below are stable skill-facing seams, not a second public CLI. Their arguments and output files are listed because installed-path debugging often happens outside the source checkout.

| Helper                       | Invocation and output contract                                                                                                                                                                                                                                                                                                               |
| ---------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `anonymize.py`               | `anonymize.py --input PATH [--output PATH] [--out-dir DIR] [--salt PATH]`; reads JSONL, writes a separate pseudonymized export, and refuses an output directory containing `.salt`.                                                                                                                                                          |
| `check_index_smoke.py`       | `check_index_smoke.py --index-path PATH [--max-age-hours N]`; projects the child validator to one JSON line with `ok`, `stale`, `age_hours`, and a bounded error. Exit 0 is fresh/valid, 1 is stale/failure, and 2 is invalid arguments.                                                                                                     |
| `smoke_test_index.py`        | `smoke_test_index.py --index-path PATH [--max-age-hours N]`; emits the raw `ok/stale/age_hours/path` object after checking readable non-empty JSON and age.                                                                                                                                                                                  |
| `scan-stats.py`              | `SCAN_ARGS='--root PATH' scan-stats.py`; prints module, degraded-module, symbol, resolved-call, and top reverse-dependency counts. The root is intentionally passed through `SCAN_ARGS`, not a second parser.                                                                                                                                |
| `resolve_proj_index.py`      | `resolve_proj_index.py [--check]`; prints the project key and canonical index path, using Git root or current-directory fallback and `CODEMAP_INDEX_DIR`. `--check` also reports existence. A `CODEMAP_INDEX_DIR` that cannot be resolved (unknown `~user`, unreadable path) prints a `!` line and exits 1; no directory allow-list applies. |
| `resolve_index_env.py`       | `resolve_index_env.py [--check-exists] [--output-prefix NAME]`; resolves project/index values into exclusively-created session files without `eval`, validating the prefix and plugin-root boundary.                                                                                                                                         |
| `join_avoidance.py`          | `join_avoidance.py --logs DIR [--window-min N] [--json]`; joins CLI and tool JSONL layers and reports searches after a complete query. It is offline telemetry analysis, not a runtime guard.                                                                                                                                                |
| `gen_deprecation_wrapper.py` | `gen_deprecation_wrapper.py --old-name NAME [--type {function,method,class} --new-name NAME --since V or --decorator LINE] [--removed-in V]`; prints deprecation-wrapper source.                                                                                                                                                             |
| `parse_scan_args.py`         | `parse_scan_args.py RAW_ARGUMENTS [--nul-output PATH] [--print-root]`; extracts only `--root` and `--incremental` from the raw skill argument blob, checking traversal before resolving a trailing `..`. NUL output uses the scan setup temp directory (`TMPDIR` when set, otherwise the platform temp directory).                           |
| `parse_rename_args.py`       | `parse_rename_args.py "$ARGUMENTS" --output-prefix NAME`                                                                                                                                                                                                                                                                                     |
| `rename_snapshot.py`         | `rename_snapshot.py [--root DIR] [--runtime claude\|codex] {before [--file P]... \| after (--file P... \| --move SRC DST) \| restore \| discard [--retain]}`                                                                                                                                                                                 |
| `parse_test_impact_args.py`  | `parse_test_impact_args.py --output-prefix NAME --arguments="$ARGUMENTS"`; takes the first non-flag token as the target and `--no-mocks` as an exact token in any position, rewriting the `ti-qname` and `ti-mocks` sentinels on every run.                                                                                                  |
| `summarize_test_impact.py`   | `summarize_test_impact.py [--diff-impact] --rc N --stderr-file PATH --output-prefix NAME`                                                                                                                                                                                                                                                    |
| `test_impact_union.py`       | `test_impact_union.py DIFF_JSON`; batches changed modules and symbols with `--no-mocks`, unions `test_files`, emits host-quoted `pytest_cmd`, and retains `diff_index`, batch `index`, `target_caveats`, unmapped files and module errors. Any failed query stops the union.                                                                 |
| `debrief_stats.py`           | `debrief_stats.py --arguments="$ARGUMENTS"` or `[--since YYYY-MM-DD] [--session ID] [--anonymize] [--output PATH]`                                                                                                                                                                                                                           |
| `cm_json.py`                 | `cm_json.py {first-match --field KEY=NAME [--default V], rdeps-summary --kind {fn,module}, index-path --module M --name NAME, stale --name NAME, class-range --qualified-name Q --name NAME} --input PATH-or-`-` --output-prefix NAME`                                                                                                       |
| `rename_move.py`             | `rename_move.py {check,move} --output-prefix NAME`                                                                                                                                                                                                                                                                                           |
| `find_module_refs.py`        | `find_module_refs.py --kind {all-exports,sphinx-symbol,import,from-import,package-import,attribute,relative,config,sphinx-mod,name} [--module M] [--name N] [--scope DIR-or-FILE] [--files-from-json FILE]... [--alias-in FILE]`                                                                                                             |
| `find_decorated_refs.py`     | `find_decorated_refs.py --kind {property,overload} --file PATH --name NAME [--class-range "START END"] [--class-name A.B]`                                                                                                                                                                                                                   |
| `rename_caller_preflight.py` | `rename_caller_preflight.py PREFIX SESSION ROOT`                                                                                                                                                                                                                                                                                             |
| `anti_overwrite_path.py`     | `anti_overwrite_path.py DIR STEM [--branch-date]`; prints `DIR/STEM[-BRANCH-DATE][-N].md` with `N` counting from 2; `--branch-date` appends the `/`-to-`-` branch slug (`main` fallback) and the local date. Creates nothing.                                                                                                                |
| `setup_scan_env.py`          | `setup_scan_env.py [--arguments RAW]`                                                                                                                                                                                                                                                                                                        |
| `setup_scan_env.sh`          | `setup_scan_env.sh [args...]`; deprecated POSIX `exec` shim forwarding unchanged arguments to `setup_scan_env.py`. It is not a Windows entrypoint and should not receive new callers.                                                                                                                                                        |

Longer contracts, for the rows above that show only the invocation:

**`parse_rename_args.py`**

- Splits with `shlex`, accepts only the `symbol` or `module` grammar (`--no-deprecate` included, symbol-only flags rejected for `module`), requires dotted-identifier references and writes eleven `<prefix>-rename-<NAME>-<CSID>` sentinels.
- Nothing is written when the arguments are rejected.

**`rename_snapshot.py`**

- `before` with no file opens the run's journal; a first-time file changed after that point is refused.
- Paths must stay inside the project root with no symlink or junction component.
- `restore` replays in reverse: a file holding the run's last recorded edit gets its original bytes and mode back, a created file is deleted only while it holds the created bytes, a `git mv` is undone with `git mv` back; any other file is a `CONFLICT`, and then nothing at all is restored (a first pass checks every operation without writing) and the journal is retained with the original bytes.
- `discard --retain` on a journal that holds recorded edits sets it aside and exits `5`; `restore --journal DIR` restores such a retained journal.
- The journal lives in `$TMPDIR/codemap-rename-journal-<project>-<session>` (0700), keyed like the hook layer's session key; a second project with the same folder name in one session gets that name plus a digest of its own path.

**`summarize_test_impact.py`**

- Takes the query result on stdin and branches on the engine's `rejected_target` key, not the exit code: a target that does not resolve prints candidates without rebuild advice, other failures print the rebuild advice.
- `--diff-impact` summarizes whole-change union fields, unmapped files and module errors instead of a single-target call/mock breakdown.

**`debrief_stats.py`**

Resolves the log root with the writer's resolver, filters before anonymizing, excludes and counts `bench`, empty-command and unversioned records, and prints per-version cohorts plus the avoidance join.

**`cm_json.py`**

- Writes `<TMPDIR>/<prefix>-<name>-<CSID>` sentinels read back with `IFS= read -r`.
- `rdeps-summary` writes `rdep-count`, `rename-EXHAUSTIVE`, `rename-RDEP_HINT`, `rename-INDEX_HINT`; `rename-EXHAUSTIVE` is `true` only for a literal `index.query_complete: true` (legacy `index.exhaustive` applies only when `query_complete` is absent).
- `stale` writes `true`, `false`, or `unknown` (never fresh unless `ok: true`).
- `cm_json.py narrow --input FILE {--qualified-name Q, --index N}` rewrites a `find-symbol` answer to its exact or chosen match; exit `4` leaves it unchanged.

**`find_module_refs.py`**

- Prints `path:line:text` in sorted order, escapes every input literally, prunes VCS, virtualenv, and tool-cache directories, and never follows symlinks.
- `package-import` finds imports that reach MODULE through its package or a relative path (`from pkg import old`, `from . import old`, `from .old import x`), also inside parentheses; a file that does not parse is named on stderr.
- `import`/`from-import` also match indented statements; `attribute` reports `MODULE.<name>` uses outside import lines.
- `--kind name` matches NAME as a whole word in `*.py`/`*.pyi`.
- `--files-from-json FILE` (repeatable) searches only the files a saved `fn-rdeps`, `find-symbol` or `batch` (`list --limit 0` + `rdeps`) answer names; an unreadable, `error`-carrying or unmappable answer, or an unreadable explicit source file, exits `1`.
- Run from the repository root to resolve repository-relative source paths.
- `--alias-in FILE` (name kind only) skips the `def`/`class NAME` stub line of a `--deprecate` alias in FILE.

**`find_decorated_refs.py`**

- Prints `path:line:text` in file then line order.
- Lines use one-based numbering.
- It matches whole identifiers in parsed code, ignoring comments and strings.
- `property` reports each `@NAME.getter`, `@NAME.setter` or `@NAME.deleter` on a function or class.
- `overload` reports each decorated `def NAME` or `async def NAME` using `overload`, `typing.overload`, `typing_extensions.overload` or a visible import alias anywhere in the decorator list, then searches the sibling `.pyi` of a `.py` file.
- `--class-range` accepts the `cls-range` sentinel `START END`, the first and last class lines in `--file`.
- An empty range selects `--class-name` by qualified name, including a dotted path to a nested class.
- With neither a range nor a class name the search stays at module level.
- Definitions inside control-flow blocks count as direct members.
- The search skips bodies of nested classes and functions and does not enter other classes.
- Stubs use the name alone because line numbers differ.
- A missing stub or absent stub class contributes no hits.
- A missing source class or mismatched range exits `1` with `class body unknown`.
- Unreadable or invalid Python exits `1` with `cannot read` or `cannot parse`.
- An empty `--name` or malformed range exits `2`.

**`rename_caller_preflight.py`**

- Reads `<PREFIX>-rdeps-json-<SESSION>` (refused when its `called_by` rows do not match its `count` or a row is malformed) and `<PREFIX>-rename-PROCEED_STALE-<SESSION>`, queries `symbols <module>` once per caller module and once per module a call is re-exported through, and checks every caller against its current file: the definition must sit at the indexed lines and call the renamed symbol, resolved through imports and package re-exports (an `inferred` row needs a method call of the old name on a receiver that is not a module).
- Only after every caller passes it writes `<PREFIX>-caller-ranges-<SESSION>` (JSON rows with `start_line` from the first decorator line, `end_line`, `source`) through the link-refusing sentinel writer.
- Prints the Proceed-anyway warning per caller accepted on stale or incomplete coverage, then `PREFLIGHT_CALLERS=<n>` and the written path.
- Every refusal, a write failure included, is a `! caller preflight ...` line on stderr with exit `1`.

**`setup_scan_env.py`**

- Derives a sanitized project slug, validates the installed scanner, parses scan flags, records the incremental-without-index fallback, and writes portable per-invocation state and scan sentinels in a validated private per-user temporary directory (0700 on POSIX).
- An unknown flag or a `--root` without a value exits 5 with the user-facing message on stderr; a state file that cannot be written exits 4.

Rules shared by the helpers:

- The helpers are stdlib-only and use host temporary-directory facilities.
- Callers should pass explicit scratch paths and treat non-zero exits as structured failure; no helper installs dependencies or mutates a remote service.
- Security-sensitive helpers reject unsafe roots, symlinks, pre-planted temp files, and salt/output co-location rather than attempting recovery.

</details>

## 🧰 Internal compatibility shims

The `_exclusions.py`, `_index_identity.py`, `_runtime_log.py`, `_rwgate.py`, `_schema.py`, and `_telemetry.py` files alias package implementations for legacy bare-module imports used by launchers and tests. They are not standalone commands and should not be imported by new application code; use `codemap_py` modules instead.

<details>
<summary><strong>Shim map</strong></summary>

| Shim                 | Authoritative implementation | Boundary                                            |
| -------------------- | ---------------------------- | --------------------------------------------------- |
| `_exclusions.py`     | `codemap_py.scanner`         | Shared scanner exclusions and source-root handling. |
| `_index_identity.py` | `codemap_py.index_paths`     | Project and index identity resolution.              |
| `_runtime_log.py`    | `codemap_py.runtime_log`     | Project-anchored telemetry log paths.               |
| `_rwgate.py`         | `codemap_py.rwgate`          | Cross-process index read/write coordination.        |
| `_schema.py`         | `codemap_py.schema`          | Index schema compatibility.                         |
| `_telemetry.py`      | `codemap_py.telemetry`       | Runtime/version telemetry compatibility.            |

Each shim prepends the installed `src/` directory and replaces its own `sys.modules` entry with the real implementation, so tests and legacy bare imports cannot create a divergent shadow copy. Import the package modules directly in new code.

</details>

## 🧭 Portability and safety

- The core uses standard-library Python and `pathlib`-based paths.
- Launchers preserve arguments, avoid shell evaluation, and keep the interpreter probe before package import.
- The index writer and reader lease the shared index, write atomically, and report bounded structured failures.
- The `scan-index` timeout flag is Unix-specific because it relies on `SIGALRM`; normal indexing and querying remain available on Windows through `codemap-py.cmd`.
