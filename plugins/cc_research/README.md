# 🔬 research — Claude Code Plugin

I built `research` so a vague ML improvement idea can become a reviewable path: gather literature, write a measurable experiment contract, check the methodology, run bounded iterations, and inspect what changed. Experiment state and reports stay in your project, so the next maintainer can see what was tried.

[Changelog](CHANGELOG.md) records version-by-version changes, including the plugin's earlier directory history.

| At a glance   |                                                                                                                                                              |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| What it does  | Turns a vague ML improvement idea into a reviewable path: literature, experiment contract, methodology check, bounded iterations, inspection of what changed |
| Runs in       | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                  |
| Who it is for | Project owners who keep datasets, compute, credentials, and scientific judgment                                                                              |
| Requires      | Claude Code, `jq`, Python 3.10+ as bare `python`, Git; see [Install](#-install)                                                                              |
| Install       | `claude plugin install research@borda-ai-rig`                                                                                                                |

> [!NOTE]
>
> Value at a glance: research connects literature, code, metrics, guards, commits, ablations, and retrospective evidence in one namespaced plugin while leaving datasets, compute, credentials, and scientific judgment with the project owner.

> [!WARNING]
>
> Current limits at a glance:
>
> - the plugin does not provide data, GPUs, credentials, or companion plugins
> - `/research:run --codex` requires the installed and enabled `bridge@borda-ai-rig` plugin
> - unavailable explicit integrations stop the requested path rather than silently degrading
> - metric proxies still require human validation

![research: from topic to retro, with a human gate on every run (animated)](assets/images/research-architecture.svg)

<details markdown="1">
<summary><strong>📋 Contents</strong></summary>

- [What research solves](#-what-research-solves)
- [Install](#-install)
- [Quick start](#-quick-start)
- [Documentation](#-documentation)
- [Current boundaries](#-current-boundaries)
- [Related articles](#-related-articles)
- [Contributing and maintenance](#-contributing-and-maintenance)
- [Acknowledgments and license](#-acknowledgments-and-license)

</details>

<a id="-what-research-solves"></a>

## 🎯 What research solves

Without a contract, ML work often drifts from intuition to experiment to an unclear result, then repeats. Baselines move, proxy metrics go unquestioned, paper details get misimplemented, and GPU hours can go out before a guard or split audit catches the design flaw.

With research, the evidence path is explicit. Each step below writes something you can read before you move on:

1. `/research:topic` gathers literature and maps a recommendation to the current codebase.
2. `/research:plan` records the goal, metric, guard, scope, strategy, and budget in `program.md`.
3. `/research:judge` checks methodology, scientific rigor, and command executability before expensive work.
4. `/research:run` proposes one scoped change per iteration, commits before measurement, keeps guarded improvements, and reverts regressions.
5. `/research:retro` analyzes significance, dead iterations, suspicious jumps, and next hypotheses.
6. `/research:verify` checks whether an implementation matches a named paper across formulas, hyperparameters, evaluation, notation, and citations.
7. `/research:fortify` isolates components in worktrees to test which changes mattered.

Every step is explicit and reviewable. The chain is not a guarantee of scientific validity, and you still decide whether a result is worth adopting.

<a id="-install"></a>

## 📦 Install

Prerequisites:

- Claude Code with plugin support.
- `jq` on PATH. Setup, `run` and `fortify` use it, and each stops with `! MISSING` when it is absent. Shell recipes use `jq -b` to preserve LF output when native `jq.exe` runs under Git Bash on Windows.
- Python 3.10+ available as the bare `python` command, which is the only interpreter setup probes.
- Git for `/research:run`, which starts only from a clean worktree.
- `curl`, permitted HTTPS network access to the source and its redirects, and Read support for PDF pages when `/research:verify` uses a remote PDF.
- Datasets, project dependencies, compute, credentials, and optional companion plugins remain user-managed.

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install research@borda-ai-rig
```

After installation, run `/research:setup` once to deliver this plugin's `rules/quality-gates.md` into the user rule directory. Run it again after an upgrade if the rule link is stale. The plugin is independently installable; most optional specialist paths degrade to `general-purpose` with a role prompt when Foundry is absent.

For companion development and release workflows:

```bash
claude plugin install foundry@borda-ai-rig
claude plugin install develop@borda-ai-rig
claude plugin install oss@borda-ai-rig
```

`/research:kaggle` requires `foundry:sw-engineer` from the `foundry` plugin and has no fallback. Other skills that request `foundry:*` agents use `general-purpose` with a role description when Foundry is unavailable, so review and implementation quality can be lower.

### Upgrade and uninstall

Upgrade from the marketplace and refresh delivered rules:

```bash
claude plugin install research@borda-ai-rig
```

```text
/research:setup
```

Uninstall the plugin with the Claude Code plugin manager:

```bash
claude plugin uninstall research
```

Uninstall does not remove created rule links. Delete only dangling `~/.claude/rules/research-*.md` links after confirming they target this plugin's former cache.

<a id="-quick-start"></a>

## ⚡ Quick start

Start with a measurable optimization goal. These three commands are a good starting setup: the contract is written first, checked cheaply, and only then run.

```text
/research:plan "improve validation F1 from 0.82 to 0.87"
/research:judge program.md
/research:run program.md
```

1. `/research:plan` scans the project, proposes metric and guard commands, and writes `program.md` (field layout and an example: [the experiment contract](docs/experiment-contract.md)).
2. `/research:judge` checks completeness, methodology, scientific rigor, and (unless skipped) runs the commands once.
3. `/research:run` asks a specialist agent for one scoped change per iteration, measures the configured metric, runs the guard, and keeps or reverts the change.

Before `/research:run`: the metric and guard must be shell commands you can run yourself, and the Git worktree must be clean. Each iteration is committed before it is measured, and a rejected one is undone with a `git revert`, so the history keeps both.

What the loop prints (sample from [run, sweep, verify, fortify](docs/run-and-verify.md#research-run)):

```text
Baseline: f1_score = 0.820
[✓ Iter 1/20 — kept · metric=0.831 (Δ1.3%) · agent=research:scientist]
[✓ Iter 2/20 — reverted · metric=0.818 (Δ-0.2%) · agent=codex]
```

Iteration 1 improved the metric and is kept. Iteration 2 regressed and was reverted.

> [!NOTE]
>
> The metric and guard commands are supplied by you. Research can check that a metric emits a number and a guard exits successfully, but it cannot prove that a proxy metric represents the real goal.

If you're new to it, start small: install the plugin, run `/research:plan` on a goal you can measure in a minute, and read the `program.md` it writes before you run anything. Keep what helps and change what doesn't. The [Documentation](#-documentation) table below has a page for each skill.

<a id="-documentation"></a>

## 📚 Documentation

Detail lives in `docs/` beside the plugin, so it ships with the install and is published on the documentation site.

| Page                                                       | Covers                                     |
| ---------------------------------------------------------- | ------------------------------------------ |
| [topic, plan, judge](docs/plan-and-review.md)              | `topic`, `plan`, `judge`                   |
| [run, sweep, verify, fortify](docs/run-and-verify.md)      | `run`, `sweep`, `verify`, `fortify`        |
| [retro, kaggle, setup](docs/retro-kaggle-setup.md)         | `retro`, `kaggle`, `setup`                 |
| [the experiment contract](docs/experiment-contract.md)     | `program.md` fields and validation rules   |
| [workflow outputs](docs/outputs.md)                        | Reports, state, handoff files, Colab setup |
| [workflows](docs/workflows.md)                             | Skill chains, common paths, run internals  |
| [agents and integrations](docs/agents-and-integrations.md) | Agents and optional integrations           |
| [hooks, rules, artifacts and bin tools](docs/internals.md) | Hooks, rules, permissions merge, bin tools |
| [troubleshooting](docs/troubleshooting.md)                 | Failure messages and recovery              |

<a id="skills"></a>

### Skills

| Skill               | Purpose                                                                    | Reference                                          |
| ------------------- | -------------------------------------------------------------------------- | -------------------------------------------------- |
| `/research:topic`   | Survey the state of the art for an AI/ML topic and build a comparison      | [docs](docs/plan-and-review.md#research-topic)     |
| `/research:plan`    | Wizard that writes the `program.md` run specification                      | [docs](docs/plan-and-review.md#research-plan)      |
| `/research:judge`   | Review the methodology of `program.md` before any run                      | [docs](docs/plan-and-review.md#research-judge)     |
| `/research:run`     | Bounded metric-improvement loop with atomic commits and rollback           | [docs](docs/run-and-verify.md#research-run)        |
| `/research:sweep`   | End-to-end pipeline: configure, judge, then run, with per-command approval | [docs](docs/run-and-verify.md#research-sweep)      |
| `/research:verify`  | Check an implementation against the paper's claims                         | [docs](docs/run-and-verify.md#research-verify)     |
| `/research:fortify` | Ablation study runner for the components of an improvement                 | [docs](docs/run-and-verify.md#research-fortify)    |
| `/research:retro`   | Post-run retrospective and next-hypothesis queue                           | [docs](docs/retro-kaggle-setup.md#research-retro)  |
| `/research:kaggle`  | Generate a Kaggle competition notebook as a Jupytext script                | [docs](docs/retro-kaggle-setup.md#research-kaggle) |
| `/research:setup`   | Post-install setup: rules and permissions                                  | [docs](docs/retro-kaggle-setup.md#research-setup)  |

<a id="-current-boundaries"></a>

## 🧭 Current boundaries

These are current constraints, not promises about future releases:

- `/research:run` operates on the current Git worktree and can create commits or reverts. Review `scope_files`, metric commands, guard commands, and the resulting diff before accepting a campaign result.
- Research does not provide datasets, GPU capacity, Kaggle credentials, Colab runtimes, Codex, or specialist companion plugins; those remain user-managed prerequisites.
- `fortify` executes ablations locally. Worktree isolation protects the main worktree, but it does not make arbitrary metric or guard commands safe.
- Statistical conclusions are limited by run history, baseline design, data quality, and independence assumptions. `retro` reports what it computed; it does not establish causal validity.
- A Codemap index still missing or stale after permitted automatic preparation reduces structural context, and an unavailable optional specialist falls back or stops according to the specific skill contract.
- `--colab`, `--compute=docker`, `--codex`, `--researcher`, and `--architect` are explicit requirements when requested; the workflow reports missing capability instead of pretending it ran.
- Rule links can outlive plugin uninstall because Claude Code has no uninstall cleanup hook; ownership must be checked before manual removal.

<a id="-related-articles"></a>

## 📝 Related articles

- [From Two Days of EDA to "Solve This Competition": A Kaggle Workflow, Compressed](https://pub.towardsai.net/from-two-days-of-eda-to-solve-this-competition-a-kaggle-workflow-compressed-aa5cea49c416) (Towards AI, Sep 2026): the agent-assisted Kaggle workflow behind the Research plugin's competition skill.

<a id="-contributing-and-maintenance"></a>

## 🙏 Contributing and maintenance

Want to contribute, or just see how it works inside? [DEVELOPMENT.md](DEVELOPMENT.md) is the place to start.

- Canonical sources are the ten `skills/*/SKILL.md` files, the two `agents/*.md` files, `rules/*.md`, registered hooks, sidecar references, and `bin/*`.
- Keep this README synchronized when a public skill, flag, trigger, prerequisite, output path, hook, or boundary changes.
- The current plugin version is recorded in `.claude-plugin/plugin.json`.

<a id="-acknowledgments-and-license"></a>

## 🙏 Acknowledgments and license

Research automation design draws on [fcakyon/phd-skills](https://github.com/fcakyon/claude-skills) for hook-first guardrails and [karpathy/autoresearch](https://github.com/karpathy/autoresearch) for metric-driven, commit-preserving iteration contracts. Those influences inform the design; this plugin's current behavior is defined by its shipped skills, agents, hooks, rules, and tests.

Research is licensed under Apache-2.0.
