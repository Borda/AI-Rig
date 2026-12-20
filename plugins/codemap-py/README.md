# 🗂️ codemap-py — structural answers for Python codebases

codemap-py builds a local, static index of a Python project so you can answer "what imports this?", "what calls this function?", "which tests are likely affected?", and "where is the highest coupling?" before changing code.

It pays off when a task has unresolved structural scope. A fully localized edit with no such question should skip it.

In the benchmark record, a required codemap-py skill cut input tokens and elapsed time in every model stratum measured so far, at one repetition per cell. The limits sit next to the numbers in [benchmark evidence](docs/benchmarks.md).

| At a glance   | Detail                                                                                                                                                                                                                                       |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| What it does  | Builds a local, static JSON index of a Python project and answers structural queries: importers, callers, affected tests, coupling.                                                                                                          |
| Runs in       | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) |
| Who it is for | Maintainers who need structural scope before changing code, in Claude Code or Codex.                                                                                                                                                         |
| Requires      | CPython `>=3.11,<3.15` and Claude Code or Codex. Git is recommended, not required.                                                                                                                                                           |
| Ships         | The same six skills for both runtimes, plus the `codemap-py` CLI.                                                                                                                                                                            |

The package ships the same six skills for Claude Code and Codex: scan the project, query the index, find affected tests, rename references, inspect integration, and debrief telemetry. The runtime adapters share the capability contract but keep their host-specific invocation and path rules.

Contributing or want internals? See [DEVELOPMENT.md](DEVELOPMENT.md).

<a id="-quick-start"></a>

## ⚡ Quick start

Three steps take you from install to a first answer, so you can judge the index on your own project.

1. Install the plugin in the runtime you use:

```bash
# Claude Code
claude plugin marketplace add Borda/AI-Rig
claude plugin install codemap-py@borda-ai-rig

# OpenAI Codex
codex plugin marketplace add Borda/AI-Rig
codex plugin add codemap-py@borda-ai-rig
```

2. Start a fresh runtime session after installation.
3. Build an index, then ask the first useful structural question:

```text
# Claude Code
/codemap-py:scan-codebase
/codemap-py:query-code rdeps mypackage.auth

# Codex
$codemap-py:scan-codebase
$codemap-py:query-code rdeps mypackage.auth
```

The answer is JSON with an `index` coverage block; read that block before you treat a list as final. If a step fails, [troubleshooting](docs/troubleshooting.md) covers the common cases.

Want to see it before you install? Here is a real run on Flask 3.1.0, timed and compared with plain text search: [codemap-py gallery](../../docs/gallery/codemap-py.md).

### Direct CLI

The direct CLI is also available to a project checkout or to Claude's installed `bin/` PATH. Its first query has the same shape:

```bash
codemap-py index
codemap-py query --compact rdeps mypackage.auth
```

From a source checkout, call the Python entrypoint instead:

```bash
python plugins/codemap-py/scripts/codemap_py_entry.py index
python plugins/codemap-py/scripts/codemap_py_entry.py query --compact rdeps mypackage.auth
python plugins/codemap-py/scripts/codemap_py_entry.py doctor --json
```

> [!IMPORTANT]
>
> **Windows uses this Python entrypoint directly** — `bin/codemap-py` is a `#!/bin/sh` launcher and does not execute there; `bin/codemap-py.cmd` is the installed-package equivalent. macOS and Linux may use either form.
>
> Codex does not add the plugin's `bin/` directory to PATH; use the `$codemap-py:*` skills or resolve the installed plugin root as their runtime instructions describe.

### Review context command

`codemap-py context --root <worktree> --diff-file <diff> [--expect-head <sha>] [--index-dir <dir>] [--no-build] [--timeout <seconds>] [--out <file>]` gives a review structural context for its change.

| Flag            | Meaning                                                                                      |
| --------------- | -------------------------------------------------------------------------------------------- |
| `--expect-head` | Binds the answer to a commit. Omit the flag to describe the working tree with its own index. |
| `--no-build`    | Use an existing index only.                                                                  |
| `--timeout`     | Limit each build and query in seconds.                                                       |

- Indexing reads Python statically, keeps scan artifacts outside the checkout and leaves the Git index untouched.
- A different HEAD, unreadable Git status or uncommitted or untracked indexed Python yields `head-mismatch` and no fallback.
- The JSON result reports the blast radius or a named cause.
- Where available, the low-confidence text-search fallback can only raise review depth.
- See [the structural context contract](shared/structural-context-contract.md).

### Runtime notes

| Topic                | Note                                                                                                                                                                    |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Indexing and queries | They run through the CLI. `.codex-mcp.json` registers only the local terminal-question tool (`ask_user`); it provides no indexing or query tools.                       |
| Codex debrief        | Helper recipes use the quoted packaged Python launcher (`bin/python`, or `bin/python.cmd` on native Windows), so they do not depend on a bare `python` command on PATH. |
| Consumer plugins     | They read the shared context and gate guidance live from the active `codemap-py` install; they never load private files from another plugin.                            |
| Reference context    | The reference context batch resolves its default index from the repository root, including when invoked from a subdirectory.                                            |

> [!IMPORTANT]
>
> The native question provider requires Python 3.10 or newer available as `python` on the executable search path inherited by Codex, matching its direct MCP command.
>
> Codex Rig sync validates this prerequisite and does not install a global interpreter shim.
>
> If the host cannot start the provider, keep the required decision unresolved and use another permitted input route only when available.

A good way to start small: install it, run `/codemap-py:scan-codebase` and one `rdeps` query on a module you know well, then compare the answer with what you expect. Keep what helps and adjust what doesn't; [adaptive use](docs/adaptive-use.md) lists which route fits which question.

**📋 Contents**

- [Quick start](#-quick-start)
- [What it solves](#-what-it-solves)
- [Documentation](#-documentation)
- [Prerequisites and supported runtimes](#-prerequisites-and-supported-runtimes)
- [Upgrade, uninstall, and migration](#-upgrade-uninstall-and-migration)
- [Maintainer documentation](#-maintainer-documentation)
- [Related articles](#-related-articles)
- [Contributing and feedback](#-contributing-and-feedback)

<a id="-what-it-solves"></a>

## 🎯 What it solves

| At a glance | Detail                                                                         |
| ----------- | ------------------------------------------------------------------------------ |
| Problem     | Refactors start with repeated file searches for importers, callers, and tests. |
| Answer      | Relationships are queryable from one local JSON index.                         |
| Metadata    | Each result carries coverage and freshness metadata.                           |

Without a structural index, a refactor often starts with repeated file searches to discover importers, callers, and tests. That exploration can miss a reverse dependency or spend time reading files that do not answer the question.

codemap-py makes those relationships queryable from one local JSON index and gives each result coverage and freshness metadata.

> [!NOTE]
>
> The index is not a replacement for reading source or running tests. It is a narrow, fast source of structural evidence that helps choose the next inspection or verification step.

- Coverage queries distinguish missing measurements from measured zero with `measurement.status` (`empty`, `unavailable`, `partial`, `available`). Static `uncovered` relationships are not measured line coverage.
- `selection` makes exact-module scope explicit: querying a package module does not include descendants. Enumerate and batch selected modules for package-wide work, or intentionally use `--all`.

### Telemetry in brief

- Logging is local, best-effort and optional; set `CODEMAP_LOGGING=false` to turn it off.
- CLI runs record success or failure once with an `exit_code`; `--timeout` is portable and reports exit code 2 (Windows behaviour is not yet proven, see [Honest limits](docs/limits.md#-honest-limits)).
- Records carry a SHA-256 digest of the project root, not the path; this is not full anonymization.
- Debrief reports label repeated-search avoidance as a proxy, not misuse and not measured token savings.

Record fields, the timeout mechanism per host, overlap kinds and path handling: [test impact, rename and telemetry](docs/test-impact-and-rename.md#telemetry-record-details).

<a id="-documentation"></a>

## 📚 Documentation

Detail lives in `docs/` beside the plugin, so it ships with the install and is published on the documentation site.

| Page                                                                | Covers                                                       |
| ------------------------------------------------------------------- | ------------------------------------------------------------ |
| [adaptive use](docs/adaptive-use.md)                                | Adaptive use of the index by agents and skills               |
| [build and query the index](docs/scan-and-query.md)                 | Index build, scan flags, query subcommands                   |
| [honest limits](docs/limits.md)                                     | Static-analysis limits, hooks and launchers                  |
| [benchmark evidence](docs/benchmarks.md)                            | Benchmark results                                            |
| [skills](docs/skills.md)                                            | The six skills                                               |
| [integration with other plugins](docs/integration.md)               | Consumer wiring and integration modes                        |
| [test impact, rename and telemetry](docs/test-impact-and-rename.md) | `test-impact`, `rename-refs`, `debrief-coding` contracts     |
| [architecture and index locations](docs/architecture.md)            | Scanner and query architecture, index locations and currency |
| [troubleshooting](docs/troubleshooting.md)                          | Common problems and fixes                                    |
| [configuration and compatibility](docs/configuration.md)            | Configuration, permissions, compatibility, exit codes        |

<a id="skills"></a>

### Skills

| Skill                                                                                                     | Purpose                                                                                              |
| --------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| [`scan-codebase`](claude-skills/scan-codebase/SKILL.md) · [Codex](codex-skills/scan-codebase/SKILL.md)    | Build or refresh the Python structural index. Explicit invocation; it does not answer a query.       |
| [`query-code`](claude-skills/query-code/SKILL.md) · [Codex](codex-skills/query-code/SKILL.md)             | Select and render a structural query without rebuilding or editing source.                           |
| [`test-impact`](claude-skills/test-impact/SKILL.md) · [Codex](codex-skills/test-impact/SKILL.md)          | Identify affected test files and emit a pytest command; it does not run tests.                       |
| [`rename-refs`](claude-skills/rename-refs/SKILL.md) · [Codex](codex-skills/rename-refs/SKILL.md)          | Rename a Python symbol or module using static caller/import evidence, with confirmation and caveats. |
| [`integration`](claude-skills/integration/SKILL.md) · [Codex](codex-skills/integration/SKILL.md)          | Audit, plan, apply, sync, or demo the supported consumer wiring and runtime evidence.                |
| [`debrief-coding`](claude-skills/debrief-coding/SKILL.md) · [Codex](codex-skills/debrief-coding/SKILL.md) | Analyze local cross-runtime Codemap telemetry, optionally producing an anonymized report.            |

<a id="-prerequisites-and-supported-runtimes"></a>

## ✅ Prerequisites and supported runtimes

| Requirement | Detail                                                                                                                                                               |
| ----------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Runtime     | Claude Code or Codex, depending on the runtime you are installing into.                                                                                              |
| CPython     | `>=3.11,<3.15` for the shipped dispatcher and launchers. The CLI checks this before importing the package and exits `127` when no eligible interpreter is available. |
| Fallback    | Set `CODEMAP_PYTHON` to an eligible interpreter when PATH discovery is not enough.                                                                                   |
| Git         | Recommended for branch-aware freshness checks and incremental rebuilds. Outside Git, content hashes provide a fallback.                                              |
| Optional    | `coverage>=7.4` is needed only for `scan-index --with-coverage` and the `coverage`/`coverage-gap` queries.                                                           |

The core scanner and query engine use the Python standard library. The scanner is intended for Python projects:

- It parses `.py` and `.pyi` files with `ast.parse`. A `.py` implementation takes precedence over a sibling `.pyi`; a stub without an implementation contributes declarations and imports but no call edges.
- It also records selected Sphinx references from `.rst` files, `docs/**/*.md`, and supported root configuration files for cross-reference and freshness checks.
- It does not index TypeScript, Go, Rust, or other non-Python source as Python modules.

<a id="-upgrade-uninstall-and-migration"></a>

## ⬆️ Upgrade, uninstall, and migration

| At a glance | Detail                                                             |
| ----------- | ------------------------------------------------------------------ |
| Upgrade     | Through the runtime's normal plugin manager, then a fresh session. |
| Cache       | The project cache is retained and revalidated; nothing deletes it. |
| Rollback    | Reinstall legacy `codemap` `0.24.1` from commit `08e06b7a`.        |

Upgrade through the runtime's normal plugin manager and start a fresh session. Run only the command for the runtime you use:

```bash
claude plugin install codemap-py@borda-ai-rig
codex plugin add codemap-py@borda-ai-rig
```

Consumer wiring is source-owned and managed through the integration contract; an upgrade does not inject files into an installed cache.

### Upgrading from codemap

The switch is short, and the steps below keep a rollback target in hand. The direct successor to the old `codemap` plugin is `codemap-py`.

> [!WARNING]
>
> Do not run both identities in one session — the legacy plugin does not implement the shared-index read/write gate and is rejected as a concurrent producer.

1. Note the installed `codemap` version so a rollback has a known target.
2. Close old sessions, then uninstall or disable the old plugin.
3. Install `codemap-py`.
4. Start a fresh session and run the runtime's integration audit.

The project cache is retained and revalidated; no migration step deletes it.

### Rolling back

If the upgrade doesn't suit you, rolling back is safe: it never touches the project cache.

1. Uninstall or disable `codemap-py` and close its sessions.
2. Reinstall the old `codemap` release from the immutable rollback source — commit `08e06b7a`, legacy `codemap` `0.24.1`.
3. Start a fresh session.
4. Verify the old `/codemap:*` commands resolve again against the retained `.cache/codemap/` project cache.

Rollback never deletes or rewrites the project cache; it is only ever read and revalidated.

### Uninstall

Run only the command for the runtime you installed into:

```bash
claude plugin uninstall codemap-py
codex plugin remove codemap-py@borda-ai-rig
```

<a id="-maintainer-documentation"></a>

## 📚 Maintainer documentation

- [`bin/README.md`](bin/README.md) documents shipped launchers, helpers, and compatibility shims.
- [`scripts/README.md`](scripts/README.md) documents deterministic package builds, validation, and install probes.
- [The rendered Codemap-py page](https://borda.github.io/AI-Rig/codemap-py/) projects this README into the documentation site.
- [`CHANGELOG.md`](CHANGELOG.md) records versioned runtime and documentation changes.

<a id="-related-articles"></a>

## 📝 Related articles

- [One Tool, Two Agents: What It Actually Costs to Support Both](https://medium.com/codex/one-tool-two-agents-what-it-actually-costs-to-support-both-91b5d9be8130) (CodeX, Sep 2026): the structural engine ported to a second agent platform, and where assumptions broke.
- [A Structural Index Pays Off Most Where the Model Is Weakest](https://medium.com/codex/a-structural-index-pays-off-most-where-the-model-is-weakest-4b4bb3349921) (CodeX, Aug 2026): controlled refactoring-benchmark results on token savings and quality.
- [Your Coding Agent Is Flying Blind — And IDEs Fixed This Twenty Years Ago](https://medium.com/codex/your-coding-agent-is-flying-blind-and-ides-fixed-this-twenty-years-ago-4cf3bfaf1999) (CodeX, Aug 2026): terminal agents regressed to grep, and a stdlib-only plugin that restores structural lookup.
- [My Benchmark Lied to Me Twelve Times Before It Told the Truth](https://medium.com/codex/my-benchmark-lied-to-me-twelve-times-before-it-told-the-truth-12a59948b7ef) (CodeX, Aug 2026): how an evaluation harness deceives its builder when comparing two coding agents.

<a id="-contributing-and-feedback"></a>

## 🙏 Contributing and feedback

Feedback is welcome, including when something didn't work for you. Open an issue in [Borda/AI-Rig](https://github.com/Borda/AI-Rig) with:

- The codemap-py version, CPython version, command, project layout, and the complete error or coverage block.
- Keep benchmark task IDs and repository-specific fixtures in benchmark evidence, not in shipped plugin docs.

Changes to skills, hooks, manifests, or runtime contracts require synchronized README updates and the plugin checks described in the repository authoring guidance.

Python hook module docstrings describe their event inputs, local side effects, output envelopes, and failure handling. Pure helper examples run as doctests in the repository pytest suite; hook lifecycle and filesystem behavior use pytest fixtures.

<a id="claude-agentic-2026-08-04"></a> <a id="codex-structural-2026-08-03"></a> <a id="three-model-comparison"></a>

Historical benchmark anchors are retained for links from the benchmark record. Current values, methods, and limitations belong in [`benchmarks/README.md`](../../benchmarks/README.md); this plugin README intentionally does not duplicate run-specific tables.
