# Codemap-py — honest limits

[📖 Codemap-py README](../README.md)

What the static index cannot see, the limits table, hooks and launchers. Knowing the blind spots up front is what makes the index safe to lean on.

<a id="-honest-limits"></a>

## 🧭 Honest limits

> The graph is static AST evidence.
>
> - It can miss dynamic dispatch, hook and callback registration, string-based dispatch, computed `getattr` and `import_module` arguments, and lazy-loading patterns beyond the literal forms it resolves.
> - Import and call results therefore do not establish runtime behavior, external consumers, test pass status, or inheritance correctness.

| At a glance | Detail |
| -- | -- |
| Nature | Static AST evidence only. |
| Blind spots | Dynamic dispatch, hook and callback registration, string dispatch, `getattr`/`import_module`, lazy loading. |
| Response | Review the returned coverage metadata and inspect source and tests before a behavior or deletion decision. |

### Rename-refs limits

- `rename-refs` calls out dynamic references, cross-repository callers, ABC/Protocol overrides, as manual review items.
- Both hosts preflight every known caller regardless of caller count.
  - Missing, ambiguous or source-mismatched sites stop before source changes, and known callers are never silently skipped.
  - Explicit Proceed anyway permits uniquely resolved, source-verified callers under stale/incomplete metadata; that coverage caveat stays in the reports.
- Every source write is journaled: a failure after an edit restores the run's edits automatically and all-or-nothing (a module `git mv` is undone with `git mv` back).
  - A file changed outside the run's recorded edits is a conflict, and any conflict restores nothing, keeps every file as it is and reports the conflict.
- Tracked module moves preserve uncommitted edits; non-git or untracked sources and conflicted or occupied destinations stop before edits.

### Index limits

- Import edges deliberately include the parent package: importing `a.b.c`, or `from a import b`, also links the importer to `a/__init__.py`, which Python runs first.
  - A tool that counts only the module an import names reports fewer edges for the same code, so compare edge counts only under the same definition.
  - Bare imports in a directory without `__init__.py` resolve against that directory, and an import written with a module's project-root path resolves to a module named from a nested source root.
- Files that fail to parse are marked degraded rather than silently treated as complete.
  - Untracked files, root mismatches, collisions, stale hashes, and list caps can all reduce confidence.
  - Review the returned coverage metadata and inspect the relevant source and tests before making a behavior or deletion decision.

> [!NOTE]
>
> Performance and token use vary with repository size, model, index freshness, query choice, and whether an agent continues exploring after a result.
>
> - Benchmark runs are exploratory and repository/model-specific; they do not establish universal savings or quality guarantees.
> - See the [benchmark record](../../../benchmarks/README.md) for methods and caveats.

Possible future work (broader dynamic-behavior evidence, deeper cross-language support, richer freshness diagnostics) is opportunity, not promise; the current contract remains static Python analysis with explicit coverage metadata.

### Limits table

Each limit has a kind:

| Kind | Meaning |
| -- | -- |
| **Fix** | The gap was closed and the row stays for its cue. |
| **Reduce** | The tool narrows the gap but does not close it. |
| **Declare** | The tool states the limit and cannot close it. |

The cue is what the tool shows you; the manual check is what you do when the cue appears or when the limit applies without one.

| Limit | Kind | Cue the tool gives | Manual check |
| -- | -- | -- | -- |
| Dynamic dispatch, hook and callback registration, string dispatch, computed `getattr` or `import_module` arguments, lazy loading beyond the literal and constant forms (unresolved ones listed below) | Reduce | `not_covered`; `dynamic_sites` count; `via` on `rdeps` dynamic importers | Read the call sites `dynamic_sites` counts; grep for the string |
| Runtime behavior, test pass status, inheritance correctness | Declare | `not_covered`; `test-impact` selects tests and never runs them | Run the tests; read overrides and subclasses in source |
| Other repositories and external consumers of a public API | Reduce | `possibly_public: true` and `possibly_public_check` on dead-code findings | Check downstream projects and documented API before deleting |
| A module reached only by a plugin mechanism the index does not read carries no `possibly_public` hint | Declare | None; an unmarked finding is not proof of safety | Check packaging metadata and downstream use |
| Instance-method calls on receivers whose class is not stated: return values, containers, unannotated parameters, other objects' attributes, module variables, `cls.m()`, nested classes | Reduce | Zero-caller `hint` on `fn-rdeps`, `fn-blast`, `test-impact` | `grep -rnE "\.method\b"` as the hint suggests |
| Only `fn-rdeps` shows which callers were inferred; `fn-deps`, `fn-blast` and `test-impact` count inferred call edges without marking them | Reduce | `inferred: true` on `fn-rdeps` `called_by` rows | Confirm an `inferred` caller in source before acting on it; for a surprising caller from another verb, run `fn-rdeps` on the called symbol and check whether that caller's row is marked |
| A parameter or local variable that reuses a star-imported name counts as that name; a base class that only a star import binds is not followed | Declare | `inferred: true` for the first; none for the second | Read the call site; search for the inherited method |
| Call-graph accuracy is measured on two repositories (rich, click) against jedi, whose own errors are not measured; rich dominates the gain | Declare | Archived census record | Treat 0.854 recall and 0.995 precision as an in-sample, two-repository figure; no held-out call-graph run exists |
| Import-edge accuracy is measured on small pinned samples; the constant, lazy-map and `getattr` forms have no held-out instance (n=0), so their precision rests on fixtures | Declare | Archived census records | Spot-check a surprising `via` row or `getattr_refs` entry |
| A function-local import is recorded in module scope (one false call edge in the click census) | Declare | None | Read the importing function when a caller looks wrong |
| A cross-root `from dummy import *` can add a false import edge (one probable case in the held-out census) | Declare | None | Check the star import's resolution in source |
| Two roots holding a package of the same dotted name keep one module; the other's imports are missed (two false negatives in sphinx) | Reduce | `collision` reducer, `query_complete: false`, a `remedies` entry | Exclude the unwanted copy or order `src_roots`, then run a full scan |
| Entry points are read only from root `pyproject.toml` (`[project.scripts]`, `[project.gui-scripts]`, `[project.entry-points.*]`); `[tool.poetry.scripts]`, `setup.cfg`, `setup.py` and nested `pyproject.toml` are not | Declare | A target listed by `dead-symbols` or `dead-modules` | Check the declaration in the unread file |
| A module-only entry target (typical `pytest11` plugin) exempts no symbol, so its hook functions can still be listed as dead | Declare | `dead-symbols` lists them | Read the plugin module before deleting |
| A hook failing before the recorder runs (import error, launcher or interpreter failure, `--run-hook` refusal) is not counted; inner best-effort writes are not counted | Declare | `last_success` null or stale while the tool is in use | Run the hook by hand: `echo '{}' \| python hooks/<hook>.py`, then read exit status and stderr |
| Hook-failure recording drops silently when the log directory is unwritable, and is off under `CODEMAP_LOGGING=false`; a count of 50 means at least 50; `doctor` reads only its own project root and `CODEMAP_LOG_DIR` | Declare | Counts 0 and times null | Check `.cache/codemap/logs/<runtime>/hook-health/` is a plain directory; run `doctor` with the hooks' environment |
| `--timeout` is proven on macOS and Linux only; native Windows is unproven until its CI leg runs. It has further limits, listed below | Declare | Exit 2 with the timeout record where it works | Read the Windows CI leg for the plugin tests; remove stray `.tmp` files |
| Rename rollback covers writes the skill journals; a human edit between a journal `before` and the edit is folded into the recorded state, and journaling is enforced by skill instructions, not a hook | Fix | `⚠ Rename incomplete` summary with `CONFLICT` lines; retained journal under the temporary directory | Resolve each conflict by hand, then `restore --journal <path>`; the retained journal keeps the original bytes |
| Console-script, GUI-script and plugin entry-point targets listed as dead; filtered `central` falling back to a test-inclusive count; an incomplete answer naming only its first reason | Fix | None needed | None |
| Optional use: the agent may skip the tool, and the optional arm (`B_auto`) regressed against plain use on Codex, declared until a later measured treatment | Declare | None | Require the skill or an explicit query when the structural fact matters |
| Codex has no skill-start hook | Declare | Skill telemetry and some cross-layer joins unavailable in `debrief-coding` | None; the query engine is identical |
| Languages other than Python | Declare | Non-`.py`/`.pyi` files are never indexed as modules | Use other tooling |

Forms beyond the literal and constant ones that are not resolved (first row of the limits table):

- f-strings, concatenation and parameters;
- `sys.modules[...]`, `importlib.util` loaders and `exec`;
- list-based lazy maps.

Further `--timeout` limits:

- A portable query deadline is checked between Python bytecodes, so a long C call finishes first.
- A host that replaced Python's SIGINT handler gets no in-process query deadline.
- A stopped index worker can leave orphan temporary files.

### Hooks and launchers

> [!NOTE]
>
> Hooks are optional; they are not required for indexing or querying.

| Hook | Runtime | Purpose |
| -- | -- | -- |
| [`seed-session.py`](../hooks/seed-session.py) | Claude | Seeds session state at start. |
| [`inject-preamble.py`](../hooks/inject-preamble.py) | Both | Ambient index status and bounded refresh. Its source probe shares index exclusions. |
| [`guard-redundant-scan.py`](../hooks/guard-redundant-scan.py) | Both | Narrow guard against redundant import greps. |
| [`log-skill-start.py`](../hooks/log-skill-start.py) | Claude | Skill-start telemetry records. |
| [`log-tool-use.py`](../hooks/log-tool-use.py) | Both | Runtime-scoped tool records. |
| [`record-exhausted.py`](../hooks/record-exhausted.py) | Both | Records exhausted-query state for the gate; sentinel writes reject symlink redirection. |

Registrations: [`claude-hooks.json`](../hooks/claude-hooks.json), [`codex-hooks.json`](../hooks/codex-hooks.json).

Hook sentinel writers reject planted file symlinks, including dangling links on Windows, before opening them.

Behavior:

- **Claude** hooks provide ambient index status, session-sharded telemetry, skill-start records, and a narrow redundant-import-grep guard.
  - Hook commands invoke the packaged launcher with `--run-hook` and a supported hook basename; the launcher verifies a supported CPython runtime before dispatch.
- **Codex** hooks cover ambient preamble/guard behavior and runtime-scoped tool records.
  - The Codex host has no Codemap skill-start hook. The runtime difference is an evidence boundary, not a query-engine difference.
- **Missing index:** the shared prompt hook stays silent when scanner exclusions leave no indexable `.py` or `.pyi` sources.
  - Its automatic-query directive keeps the bounded package marker condition (`__init__.py`, `pyproject.toml`, or `setup.py`), so marker-free scripts receive no ambient directive and need a manual `codemap-py index`.
  - An existing index still refreshes after the final source deletion.
- **Preamble:** the status preamble tells agents to reuse an earlier answer to the same query rather than re-running it, and to keep `--top` small when output enters context.
- **Refresh suppression:** keyed on HEAD and actual discovered source/documentation and consumed configuration bytes.
  - Unstaged edits and eligible untracked files schedule a new refresh; a published fingerprint suppresses repeated scans only while those inputs stay unchanged.
  - Frozen environments retain `SCAN_NO_AUTOBUILD=1`.
- **Scan state:** setup stores scan handoff/fallback sentinels in a validated private per-user temporary directory (0700 on POSIX); later scan blocks retain the returned state-file path.
- **Reminders:** prompt status and missing-index sentinels are scoped per runtime and session (falling back to `shared`).
  - After the first full stale preamble, an unchanged index SHA and currency suppress reminders for 30 minutes.
  - A changed state emits one line and restarts the window; an expired window re-emits the full preamble; a current index clears the stale record.
- An incremental scan records current source fingerprints and HEAD as `git_sha`, including when no graph rebuild is needed.
- Hooks suppress expected parsing and filesystem failures; this is not a guarantee against every malformed event. Skill/tool logging expects mapping-shaped `tool_input` when that field is truthy.
- Each hook's main-level failure is counted and each clean run stamps a last-success time; `codemap-py doctor` shows both as `hook_failures`.
  - An unexpected exception outside a hook's expected set is recorded and then re-raised, so the hook keeps its previous exit behaviour.
  - `CODEMAP_LOGGING=false` turns recording off.

Launchers:

- Plugin `bin/python` and native Windows `bin/python.cmd` preserve the shipped `python` command and probe candidate runtimes for Python 3.10+ before executing the workload once. Plugin `bin/` follows system directories on PATH, so an eligible system `python` takes precedence; missing eligible runtimes produce a clear diagnostic.
- Hook launchers select a verified Python 3.11–3.14 runtime and pass `--run-hook` only for supported hook basenames. Linux, macOS and native Windows use the same closed dispatch contract.

See also:

- [Codemap-py — adaptive use](adaptive-use.md)
- [Codemap-py — build and query the index](scan-and-query.md)
- [Codemap-py — benchmark evidence](benchmarks.md)
- [Codemap-py — skills](skills.md)
- [Codemap-py — integration with other plugins](integration.md)
- [Codemap-py — test impact, rename and telemetry](test-impact-and-rename.md)
- [Codemap-py — architecture and index locations](architecture.md)
- [Codemap-py — troubleshooting](troubleshooting.md)
- [Codemap-py — configuration and compatibility](configuration.md)
