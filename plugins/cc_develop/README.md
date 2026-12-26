# 🛠️ develop — Claude Code Plugin

Claude Code is quick to edit and slow to ask whether it understood the change. Six workflows — `plan`, `feature`, `fix`, `refactor`, `debug`, and `review` — slow it down just enough to understand a Python change before it edits production code. `/develop:setup` is the separate post-install command that delivers this plugin's rule symlinks.

| At a glance   |                                                                                                                                                                                                             |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| What it does  | Validate-first Python development: scope work, pin a feature contract, reproduce a bug, preserve behavior during refactoring, investigate failures, and review local Python changes with explicit evidence. |
| Runs in       | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                                                                 |
| Who it is for | Developers using Claude Code on Python projects with pytest-style tooling.                                                                                                                                  |
| Requires      | Claude Code installed (`claude --version`) and Python 3.10+ with a project test runner for code-changing/review workflows.                                                                                  |
| Optional      | `foundry` for named specialist agents such as `foundry:sw-engineer` and `foundry:qa-specialist`; without it, agent dispatches fall back to `general-purpose` with role descriptions.                        |

> [!IMPORTANT]
>
> The gates narrow the failure surface — they do not replace developer judgment on whether a generated change is correct or production-safe.

> [!NOTE]
>
> Works standalone — `foundry` is not required. Without it, agent dispatches fall back to `general-purpose` with role descriptions; with it, the same workflows can route to named specialists such as `foundry:sw-engineer` and `foundry:qa-specialist`.

- [Changelog](CHANGELOG.md) records version-by-version changes, including the plugin's earlier directory history.
- Contributing or want internals? See [DEVELOPMENT.md](DEVELOPMENT.md).

![develop: plan, then feature, fix or refactor behind a gate, then review (animated)](assets/images/develop-architecture.svg)

______________________________________________________________________

**📋 Contents**

- [Install](#-install)
- [Quick start](#-quick-start)
- [What is develop?](#-what-is-develop)
- [Why develop?](#-why-develop)
- [Documentation](#-documentation)
- [Contributing / feedback](#-contributing--feedback)

______________________________________________________________________

<a id="-install"></a>

## 📦 Install

| Install at a glance |                                                                                                                            |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| Prerequisites       | Claude Code installed (`claude --version`) and Python 3.10+ with a project test runner for code-changing/review workflows. |
| Source              | The plugin itself is installed from the `borda-ai-rig` marketplace; project dependencies remain your responsibility.       |
| After install       | Run `/develop:setup` once to link this plugin's rules into `~/.claude/rules/`. Re-run it after every upgrade.              |

**Install develop**

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install develop@borda-ai-rig
```

Then run `/develop:setup` once to link this plugin's rules into `~/.claude/rules/`. Re-run it after every upgrade. A repository checkout may also run `make sync-claude`, but that is not required for a marketplace install.

### Optional integrations

```bash
claude plugin install foundry@borda-ai-rig   # named specialist agents
claude plugin install oss@borda-ai-rig        # optional GitHub PR review (/oss:review <PR#>)
claude plugin install research@borda-ai-rig
```

- `foundry` gives `develop` access to named specialist agents such as `foundry:sw-engineer`, `foundry:qa-specialist`, `foundry:linting-expert`, and `foundry:doc-scribe`.
- Without it, dispatches fall back to `general-purpose` with role descriptions.
- The `develop` plugin ships its own quality-stack and shared workflow files; `foundry` is not required for those files to load.

### Verify installation

```bash
claude plugin list | grep -F 'develop@borda-ai-rig'
```

Expect enabled entry like `develop@borda-ai-rig` in output.

______________________________________________________________________

<a id="-quick-start"></a>

## ⚡ Quick start

A good first run is `plan`: it scopes your next task before anything is edited, so you see the size and risks up front. Three steps:

1. Run `plan` on the task:

   ```text
   /develop:plan "extract data loading into a dedicated DataLoader class"
   ```

2. `plan` reads the codebase, classifies the task, identifies affected files and estimates complexity.

   - For feature, fix and refactor work it writes a structured plan to `.plans/active/` and challenges its feasibility unless `--no-challenge` is passed.
   - A separate feasibility review runs only on explicit request.
   - Unknown root cause routes to `/develop:debug` first without an implementation plan.

3. Read the summary it prints. If it looks like this, the plan worked and the last line is your next command:

   ```text
   Plan -> .plans/active/plan-extract-data-loading-dataloader-<ts>.md

   Classification : refactor
   Complexity     : medium
   Affected files : 4 files across 2 modules
   Key risks      : Public API changes in dataset.py — 3 callers
   Agent review   : plan challenge completed; separate feasibility review not requested

   -> /develop:refactor <target> "extract data loading into a dedicated DataLoader class" --plan .plans/active/plan-extract-data-loading-dataloader-<ts>.md when ready
   ```

______________________________________________________________________

<a id="-what-is-develop"></a>

## 🤔 What is develop?

`develop` is a Claude Code plugin for validate-first Python development: scope work, pin a feature contract, reproduce a bug, preserve behavior during refactoring, investigate failures, and review local Python changes with explicit evidence and handoff artifacts.

- Refactor safety gates accept LF and CRLF characterization markers; explicit targeted-test file paths accept native Windows separators.
- Review report sentinels use native Windows spelling under Git Bash so report hooks can find the active directory.
- Each workflow has gates that pause when the contract, reproduction, evidence, or safety net is missing.

> [!NOTE]
>
> Current boundaries: code-changing and review workflows target Python projects with pytest-style tooling; `/develop:plan` can analyze a broader task, but downstream implementation still assumes pytest.
>
> - Dependency migrations, data migrations, codebase onboarding, and Python-free changes remain outside this plugin's current scope; use the project's native workflow or another tool.
> - Broader language support could be added later, but is not promised here.

______________________________________________________________________

<a id="-why-develop"></a>

## 🎯 Why develop?

These are the maintenance failures the gates are built around. Without gates, AI-assisted development tends to:

- Implement before API contract pinned — discover wrong design after implementation
- Fix bugs by guessing root cause — patches pass tests, don't fix actual problem
- Refactor without safety net — break behavior silently
- Apply multi-file changes blind to affected downstream callers

Each workflow answers one of them with a concrete gate:

- **feature**: failing demo test first — cannot write test = feature underspecified
- **fix**: reproduce bug with failing regression test first — cannot reproduce = cannot verify fix
- **refactor**: audit test coverage, lock characterization tests before moving one line
- **debug**: gather all evidence, state one confirmed hypothesis before any fix
- **plan**: scope complexity and blast radius; challenge the plan's feasibility before committing unless waived
- **review**: local Python review across architecture, tests, performance, docs, lint, security, and API design.
  - Groups the relevant dimensions into spawn units (performance+architecture and docs+lint each share one agent) and runs the top three units by default, or all selected units with `--full`; no GitHub PR is required.
  - The sw-engineer reviewer first asks whether the change is behavior the project is meant to have, judged against README/docs, public API, tests, CHANGELOG and ADRs at the pre-change ref rather than the plan or description.
  - The report summary opens with `Intended behavior: yes/partly/no/undetermined`; contradictions, undeclared or unimplemented behavior changes and out-of-scope behavior are `intent:` findings.
  - FEATURE/MIXED changes also get an isolated blind-solve pass outside the cap when a matching `.plans/active/*.md` exists: one agent sketches its own blueprint from that plan without seeing the diff.
  - The consolidated report lists where that blueprint diverges from the change (`### Design Divergence`), marking divergences that may be explained by context the agent lacked as questions rather than findings.
  - Before its follow-up gate the skill refreshes its compaction contract and prints a `/compact` hint, so a long wait at the gate can be spent compacted and resumed from the report file.

When Codemap is enabled, `fix` selects a route before retrieval.

- A fully localized file-and-symbol edit can use the explicit zero-query path.
- Unresolved callers, dependencies, blast radius, imports, or source scope receive only the matching compact query.

______________________________________________________________________

<a id="-documentation"></a>

## 📚 Documentation

Detail lives in `docs/` beside the plugin, so it ships with the install and is published on the documentation site.

| Page                                                   | Covers                                                                     |
| ------------------------------------------------------ | -------------------------------------------------------------------------- |
| [how it works](docs/how-it-works.md)                   | Work organisation, review and challenge loops, reports and Codemap context |
| [plan, feature, fix, refactor](docs/plan-and-build.md) | `plan`, `feature`, `fix`, `refactor`                                       |
| [debug, review, setup](docs/debug-review-setup.md)     | `debug`, `review`, `setup`                                                 |
| [workflows](docs/workflows.md)                         | Sequences for features, fixes, refactors, reviews, forks and isolated runs |
| [configuration](docs/configuration.md)                 | Dependencies, Codemap, Python tooling, hooks, artifact directories         |
| [troubleshooting](docs/troubleshooting.md)             | Symptoms, causes and fixes                                                 |
| [reference](docs/reference.md)                         | Skill, rule and hook inventory, permission notes, bin helpers              |

<a id="skills"></a>

### Skills

| Skill               | Purpose                                                            | Reference                                         |
| ------------------- | ------------------------------------------------------------------ | ------------------------------------------------- |
| `/develop:plan`     | Scope a task and write a reviewable plan                           | [docs](docs/plan-and-build.md#develop-plan)       |
| `/develop:feature`  | Pin a feature contract, then implement it test-first               | [docs](docs/plan-and-build.md#develop-feature)    |
| `/develop:fix`      | Reproduce a bug, then fix it with a regression test                | [docs](docs/plan-and-build.md#develop-fix)        |
| `/develop:refactor` | Restructure code behind characterization tests                     | [docs](docs/plan-and-build.md#develop-refactor)   |
| `/develop:debug`    | Investigate a failure and write a diagnosis                        | [docs](docs/debug-review-setup.md#develop-debug)  |
| `/develop:review`   | Review local changes across architecture, tests, docs and security | [docs](docs/debug-review-setup.md#develop-review) |
| `/develop:setup`    | Post-install setup: rules and permissions                          | [docs](docs/debug-review-setup.md#develop-setup)  |

______________________________________________________________________

<a id="-contributing--feedback"></a>

## 🙏 Contributing / feedback

Start small: install the plugin, run `/develop:plan` on your next task, and add `feature`, `fix` or `refactor` when the plan reads well. Keep what helps and change what doesn't.

The plugin is part of the `borda-ai-rig` suite, and its canonical source is `plugins/cc_develop/` in the repository. To report a bug or suggest an improvement, open an issue with the skill name, the invocation you used, and actual versus expected behavior.

**To update the plugin**:

```bash
claude plugin install develop@borda-ai-rig
```

**To uninstall**:

```bash
claude plugin uninstall develop
```

> [!WARNING]
>
> **Uninstall leaves rule links behind**: Claude Code runs no cleanup hook on uninstall, so `~/.claude/rules/develop-*.md` survives both `claude plugin uninstall` and `make clear-all`. Delete those symlinks by hand — once the plugin cache version is gone they dangle.
