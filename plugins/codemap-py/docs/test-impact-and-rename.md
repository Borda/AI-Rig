# Codemap-py — test impact, rename and telemetry

[📖 Codemap-py README](../README.md)

The test-impact and rename-refs contracts and the debrief-coding telemetry and anonymization rules. Both are worth trying first on a small change: `rename-refs` has `--dry-run`, and `test-impact` emits a pytest command for you to review instead of running it.

## Test impact, rename and telemetry

### Test impact and rename-refs contracts

| At a glance | Detail |
| -- | -- |
| `test-impact` | Identifies structurally affected test files and emits a pytest command; it does not run tests. |
| `rename-refs` | Two subcommands, `symbol` and `module`, with `--dry-run` preview. |
| `debrief-coding` | Reads local JSONL telemetry and writes a diagnostic report. |

`test-impact`:

- Accepts one explicit target, either a bare module or `module::symbol`, plus `--no-mocks`.
  - Dotted `module.symbol` and bare names defined once are normalized to `module::symbol`; a module-name suffix or bare method name exits with candidates.
  - For more than one explicit target, use separate invocations; the skill warns rather than silently combining them.
- Tokenizes the arguments once: `--no-mocks` is an exact token in any position, the first non-flag token is the target, and an unknown or flag-shaped argument is rejected.
- With no target, queries `diff-impact` for tracked staged and unstaged Python changes against `HEAD` (untracked files excluded).
  - More than one changed Python file, counting both `changed_modules` and `unmapped_files`, selects the whole-change union.
  - Zero/one changed file or failed/unparsable diff analysis asks for a concrete target, retaining `--no-mocks`.
  - A failed diff query is reported as `whole-change analysis unavailable`, never as an empty set.
- Identifies structurally affected test files, preserves the index completeness and `not_covered` caveats, and emits a pytest command for the maintainer to review and run.
  - Paths are quoted for POSIX shells on POSIX hosts or PowerShell on native Windows; `test_files` remains the authoritative argv list for other shells or direct subprocess execution.
- A target that does not resolve prints the engine's candidates or suggestions without index-rebuild advice; rebuild advice is reserved for provider failures such as a missing, oversized or corrupt index.
- Single-target reports list test files, `via_call` and `via_mock` counts, the pytest command and completeness signals exactly as returned, plus `Scope: covers <qname> only; N other changed modules not analysed.` (count unknown when mapping is unreliable).
- Index builds run with `--timeout 360`.
- Whole-change reports use `summarize_test_impact.py --diff-impact`:
  - fields: `test_impact.test_files`, `test_impact.total`, `test_impact.pytest_cmd`, top-level `index`, `unmapped_files` and each `changed_modules[].errors`;
  - scope is `working-tree changes`, with no invented call/mock breakdown.
  - `--no-mocks` uses `test_impact_union.py` on the original captured diff to batch each changed module and its changed symbols; any failed batch query stops.
  - Retain `diff_index`, batch `index`, every `target_caveats` entry and diff coverage gaps.
  - The union is a static selection, never proof of complete coverage; retain dynamic/hook/string-dispatch caveats even if `not_covered` is absent, since failed subqueries may be omitted without listed errors.
- When the index holds `import_module`, `__import__` or `getattr` calls it cannot resolve (`dynamic_sites`), both hosts say that tests may be missing.
  - With up to 20 such calls they read them and list tests that reach the target separately, with a second command; the static list, counts and command stay unchanged.
- Both zero-test and nonempty outputs surface `query_complete: false` or `stale: true` independently of `not_covered`, using `completeness_reason` when present.
  - Missing signals remain absent; a compact complete answer may omit the reason.
  - Failed queries and malformed JSON never become a benign zero-test result.
- Does not execute tests, find every caller, or prove runtime behavior.

```text
/codemap-py:test-impact mypackage.auth::validate --no-mocks
$codemap-py:test-impact mypackage.auth
```

`rename-refs` has two explicit subcommands:

```text
/codemap-py:rename-refs symbol <old-qname> <new-qname> [--dry-run] [--deprecate[=<decorator>] | --no-deprecate] [--since <version>] [--removed-in <version>] [--remove-if-no-callers]
/codemap-py:rename-refs module <old-module> <new-module> [--dry-run]
```

Route flags:

| Flag | Meaning |
| -- | -- |
| `--dry-run` | Previews without editing. |
| `--deprecate` | Symbol-only; defaults to the project deprecation decorator. `--since` and `--removed-in` add the version window. |
| `--no-deprecate` | Declines the wrapper explicitly and does not conflict with `--remove-if-no-callers`. |
| `--remove-if-no-callers` | Hard safety gate, described below. |

> [!WARNING]
>
> Quote a `--deprecate` decorator value with single quotes (`--deprecate='@deprecated_class(...)'`): the Claude skill pastes its arguments into a double-quoted shell word, so a double quote ends it.

Behavior:

- **Scope:** both hosts check for Python sources and run reference helpers/grep scans from the repository root, excluding Git metadata, virtual environments and `node_modules`.
  - Saved repository-relative source paths must be readable; a missing explicit reference file stops discovery rather than counting as zero sites.
- **Symbol route:** updates a one-to-one Python definition and statically visible references.
  - Call edges alone miss most references to a class or callback, so it also edits non-call references — imports, base classes, `isinstance` targets, callback values, `__all__` strings and ancestor `__init__.py` re-exports — in every file that imports the symbol's module or an ancestor package (`rdeps`).
  - A same-name symbol imported from another module is left alone. Callers reached through `module::Class.method` are resolved by exact qualified name.
- **Ambiguous symbols:** the Claude adapter saves the full candidate list with 0-based indices to `.temp/rename-refs-candidates-<session-id>.md` before asking.
  - With more than four candidates, it offers the first three plus `Abort — keep code unchanged`; the Other free-text answer accepts any in-range index, including candidates 4 and later.
  - Bind `CHOSEN_IDX` to that saved list, never to a new query or module-qualified re-invocation; abort stops without edits.
- **Module route:** renames a file/module and its import lines, indented ones inside functions, `try` or `if TYPE_CHECKING:` blocks included, plus attribute uses such as `mypackage.old.func()` after `import mypackage` and imports through the package or a relative path (`from mypackage import old`, `from . import old`).
  - It derives its import root from the whole relative path, so `src/` layouts rename correctly; a path that does not match the indexed file stops.
  - The blast report also prints the index's advisory search for references outside the static AST, such as hook-registered callers.
- **Validation before any edit:** arguments are tokenized once.
  - Unknown flags, flags missing a value, leftover tokens, references that are not dotted identifiers, and symbol-only flags on `module` are rejected, and `::` input to `module` gets its own message.
  - A `fn-rdeps`, `rdeps` or `find-symbol` error stops the run before any edit.
  - Caller sets and the `--remove-if-no-callers` delete gate also require a whole-word search that finds no non-definition reference, in dry-run and apply alike.
- **`--remove-if-no-callers` is a hard safety gate:** honored only when the caller graph is complete, zero callers are found, and the user confirms removal.
  - A method or constructor whose zero-caller answer carries a `hint` is refused: instance calls, overrides, and subclass constructors are never resolved statically.
  - Run the hint's search and delete manually if it finds no reference; a protocol (dunder) method is never deleted on zero callers.
- **Caller preflight:** no caller-count edit cap.
  - Resolve every known caller before confirmation and source edits; save exact identities, paths, bounds and source in a caller-ranges inventory, then apply without querying ranges again after edits.
  - Stale/incomplete caller metadata requires an explicit recorded Proceed anyway decision plus current-source identity and expected-call checks; missing, ambiguous or source-mismatched sites stop.
  - Preserve the caveat in the blast report and summary; hard-delete still requires exhaustive evidence.

Stops and recovery:

- A stop before the first source write ends the invocation.
- A failure after a write halts further rename edits, restores the run's journaled edits without a question, and reaches the `⚠ Rename incomplete` summary with restored files, conflicts and remaining work.
  - Restore also runs when the re-scan fails or verification is unavailable: every outcome other than `Renamed` restores.
  - The journal helper `bin/rename_snapshot.py` records each write's original bytes and mode.
- Restore is all-or-nothing: a file changed outside the run's recorded edits is a conflict, and any conflict restores nothing, keeps every file as it is, reports each conflict and retains the journal.
- A run that ends after an edit without reaching the summary leaves its journal behind; the next run stops before any index query, prints the retained journal path and offers to restore it.
- Neither host finishes a stopped rename by hand.

Verification:

- Require a successful rescan, exact old-definition/importer checks and residual classifications.
  - Symbols count whole-word old names in Python/stubs (methods: reference-site files only; alias definition excluded) and compare every new (`caller`, `path`) identity and total count to preflight. A subclass override renamed together with its base method matches under its new name and is listed.
  - Modules compare static/dynamic/config consumers and their source locations, then search old dotted targets in source, docs and config; changelog/history is advisory and never rewritten.
- Complete, fresh post-query metadata is required when pre-rename evidence was exhaustive; otherwise matching known consumers retains its non-exhaustive caveat.
- Any unresolved reference or unavailable required verification reports `Rename incomplete` with exact locations.

Bounded smoke:

- In the project's Python environment, import the renamed provider and every inventoried Python consumer in separate processes with 20 seconds per module; record modules, commands and statuses.
- Config consumers require source-location checks.
- Success states `M/N consumers verified`, residual count/classifications and any stale/incomplete coverage caveat. Import smoke covers import-time behavior only.
- The new target's `test-impact` pytest command is advisory; no covering test or unavailable test-impact does not block completion, and no test suite runs automatically.

```text
/codemap-py:rename-refs symbol mypackage.auth::validate mypackage.auth::verify --dry-run
/codemap-py:rename-refs symbol mypackage.auth::validate mypackage.auth::verify --deprecate --since 2.1 --removed-in 3.0
/codemap-py:rename-refs module mypackage.old_utils mypackage.utils
```

### Debrief-coding telemetry and anonymization

`debrief-coding` reads local JSONL telemetry and writes a diagnostic report; it does not build or query the index.

| Flag | Meaning |
| -- | -- |
| `--since YYYY-MM-DD` | Filters records by date before anonymization. |
| `--session ID` | Filters to one session before anonymization. |
| `--anonymize` | Pseudonymizes the export; see Anonymization below. |
| `--output PATH` | Report path (default `.reports/codemap/debrief-<date>.md`). |

- Explicit and default report paths must resolve within the project root; relative paths resolve from that root.
- Existing paths are never overwritten: a `-2`, `-3` counter is appended.

Sources and filtering:

- Claude records CLI, skill, and tool layers under `.cache/codemap/logs/`.
- Codex hooks record runtime-scoped CLI and tool shards but have no skill-start hook, so skill telemetry and some cross-layer joins can be unavailable.
- `debrief_stats.py` streams every shard under the log root the hooks wrote (Git top level, `CODEMAP_LOG_DIR` honoured), so a run from a subdirectory reads the same tree; the report is written from its single JSON object, not from hand-read shards.
- `--since` and `--session` filter before anonymization.
- `bench` records, empty-command CLI records and records without a version are excluded and counted; the newest version is the primary cohort and older cohorts are never pooled.
- Flat legacy records remain unattributed.

Exit codes:

| Exit | Meaning |
| -: | -- |
| `1` | Absent telemetry only when stderr starts with `No codemap telemetry found`; any other exit `1` is a helper crash — relay stderr and stop. |
| `2` | Bad arguments, an output outside the project, or telemetry over its byte/record cap. |
| `3` | `anonymize.py` or `join_avoidance.py` ran past its 50-second cap. |
| `4` | Requested anonymization failed: stop without a report, never fall back to raw statistics. |

Measuring use and reports:

- Background indexing records preparation.
  - To measure use by host, match subsequent successful CLI queries and structural context receipts by project, runtime and session when those identities are available.
  - Structural context has its own entry point, so a session can use the index without a CLI query.
  - Report failed probes, test traffic, inapplicable changes and missing attribution separately.
- Reports include overall, per-runtime, and unattributed usage summaries, refresh provenance, timing, completeness, and repeated-search avoidance.
  - An avoidance event means a search/read names a module that a complete Codemap query already answered, not that the agent's runtime answer is incorrect; `join_avoidance.py` joins offline with a bounded time window.
- `token_measurement` is unavailable because host hooks provide no token usage. Debrief does not measure token savings or verify live fresh-session activation.
- Set `CODEMAP_LOGGING=false` to disable logging. Logs rotate at the implementation-defined size limit.

Anonymization:

- `--anonymize` pseudonymizes qualified names with a project-local salt at `.cache/codemap/logs/.salt`.
  - It scrubs identifying tokens, paths and bare names inside error and stderr text, and hashes `not_covered` values.
  - It writes export JSONL separately into a run-scoped `.cache/codemap/export/<UTC stamp>/` directory, so earlier exports are never read.
- An existing salt must be a regular, owner-only file of exactly 32 hex bytes; a symlinked or loosely permissioned salt stops the export with exit 1.

> [!WARNING]
>
> Never share the salt with an anonymized export. Exports are scrubbed for the documented fields, not guaranteed fully de-identified; review them before sharing.
>
> Anonymization protects names in the supported log fields; it is not a guarantee that arbitrary free text contains no identifying information.

### Telemetry record details

- CLI telemetry records handled terminal success/failure once with `exit_code`, including parse, gate, and supported timeout failures.
  - Logging is best-effort and optional; abrupt termination or an unwritable destination can leave gaps.
  - `--timeout` is portable. Unix keeps the in-process SIGALRM timer. Hosts without SIGALRM bound `index` with a supervising parent process that stops an overdue scan worker, and bound `query` with a watchdog thread that interrupts the query.
  - Both report exit code 2 and the same timeout record; Windows behaviour is not yet proven (see [Honest limits](limits.md#-honest-limits)).
  - `find-symbol` additionally runs regex matching in a bounded worker process.
- New CLI/tool/skill records carry a SHA-256 digest of their originating project root.
  - CLI absolute local path arguments become project-relative; external POSIX/Windows absolute path arguments become `<external-path>`.
  - Legacy records stay untouched; absolute-root and digest identities do not join across eras.
  - Missing project identity or terminal outcome remains unjoinable.
  - Tool targets/search paths and CLI result payloads retain their existing raw fields: this storage reduction is not full anonymization.
- Debriefs isolate recent version/project/runtime cohorts.
  - `join_avoidance.py` labels `avoidance_count` and `rate` as `module_overlap_proxy_v3`: verified successful complete answers followed by matching tool targets, including legitimate source reads.
  - This is not confirmed misuse, a guard-failure rate, or measured token savings, and a changed eligibility rule makes earlier rates non-comparable.
- Each overlap carries a `kind`:

| `kind` | Meaning |
| -- | -- |
| `source_read` | Verified own-file inspection; a `file` scope is always this, even for a single-file search. |
| `structural_search` | A `directory` scope search. |
| `unknown` | Grep/Glob scope is absent or indeterminate; reported as `unknown_count`, overall and per runtime. |

- Bash `grep`/`rg` records carry `search_path` and `search_scope` only when the hook can parse a standalone command; pipelines, command lists, shell expansions, other redirections and unknown options stay `unknown`.
- Hook-triggered `changed_count` is the eligible working-tree path delta against the index commit, including unstaged and untracked sources and indexed documentation.
  - It is not a measured reparse count; scanner exclusions apply, and invalid or unreachable revisions leave it unknown.
- Explicit-root CLI telemetry and Claude marker lookup follow the resolved target project, not the caller directory.

```text
/codemap-py:debrief-coding
/codemap-py:debrief-coding --since 2026-08-01 --session <session-id>
/codemap-py:debrief-coding --anonymize --output .reports/codemap/debrief-shareable.md
```

See also:

- [Codemap-py — adaptive use](adaptive-use.md)
- [Codemap-py — build and query the index](scan-and-query.md)
- [Codemap-py — honest limits](limits.md)
- [Codemap-py — benchmark evidence](benchmarks.md)
- [Codemap-py — skills](skills.md)
- [Codemap-py — integration with other plugins](integration.md)
- [Codemap-py — architecture and index locations](architecture.md)
- [Codemap-py — troubleshooting](troubleshooting.md)
- [Codemap-py — configuration and compatibility](configuration.md)
