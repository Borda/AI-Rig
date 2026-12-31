# 🏠 Borda's AI-Rig

![Borda's AI-Rig banner](docs/assets/images/banner.webp)

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE) [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) [![OpenCode](https://img.shields.io/badge/OpenCode-plugin-111827)](https://opencode.ai) [![Python 3.10+](https://img.shields.io/badge/Python-3.10+-3776AB?logo=python&logoColor=white)](pyproject.toml) ![Platforms](https://img.shields.io/badge/platform-linux%20%7C%20macOS%20%7C%20windows-lightgrey)

[![CI manifests](https://github.com/Borda/AI-Rig/actions/workflows/ci-manifests.yml/badge.svg?event=push)](https://github.com/Borda/AI-Rig/actions/workflows/ci-manifests.yml) [![CI executables](https://github.com/Borda/AI-Rig/actions/workflows/ci-tests.yml/badge.svg?event=push)](https://github.com/Borda/AI-Rig/actions/workflows/ci-tests.yml) [![CI harness](https://github.com/Borda/AI-Rig/actions/workflows/ci-harness.yml/badge.svg)](https://github.com/Borda/AI-Rig/actions/workflows/ci-harness.yml) [![codecov](https://codecov.io/gh/Borda/AI-Rig/graph/badge.svg?token=NTJKY4o4es)](https://codecov.io/gh/Borda/AI-Rig) [![pre-commit.ci status](https://results.pre-commit.ci/badge/github/Borda/AI-Rig/main.svg)](https://results.pre-commit.ci/latest/github/Borda/AI-Rig/main)

Practical agent workflows for Python developers who use Claude Code, Codex or OpenCode. Start with one plugin and [two install commands](#quick-install); add the open-source maintenance and ML research workflows when you need them.

AI-Rig is a professional agent rig shaped by a decade of open-source contributions to Python and ML frameworks. It turns work that keeps coming back (scoping a change, reproducing a bug, reviewing a pull request, running an experiment, checking release readiness) into explicit workflows with specialist ownership, evidence gates, and reviewable artifacts.

<a id="-let-your-agent-pick"></a>

## 🤝 Let your agent pick

Not sure which plugin you need? Let your agent make the case. Paste this into Claude Code, Codex or OpenCode. It looks at your project and recent sessions, shows every package for your agent in one table with a recommendation, and installs your choice once you say yes.

```text
Analyse Borda's AI-Rig plugins: read and follow https://raw.githubusercontent.com/Borda/AI-Rig/main/docs/agent-setup.md. Compare them with our setup, my daily tasks and the pitfalls we hit in recent sessions on this project. Then tell me in simple words which ones, if any, would make my work easier, and why the others would not. Once I confirm or adjust your picks, install and set them up yourself.
```

Your host may still ask you to reload it or sign in. The [page your agent follows](docs/agent-setup.md) lists everything it may change. Prefer to choose yourself? See [Choose a plugin](#choose-a-plugin).

<a id="-what-ai-rig-is"></a>

## 🧭 What AI-Rig is

A few terms you'll meet:

- an **agent** is a specialist with one defined role,
- a **skill** is a slash command that runs one workflow,
- a **rule** is a standing instruction the host loads,
- a **hook** is a script the host runs on an event.

Ten packages serve three runtimes: eight marketplace plugins for Claude Code, five for Codex, and one npm plugin for OpenCode, with `codemap-py`, `bridge_CC-Codex`, `colab-session` and `jobs-runner` shared by Claude Code and Codex.

![AI-Rig: ten packages across the Claude Code, Codex and OpenCode runtimes (animated)](docs/assets/images/rig-architecture.svg)

Four principles guide every workflow:

- **Simple and reliable:** favor workflows that complete the user's goal, recover from routine problems, and reuse valid evidence.
- **No silent blockers:** routine incomplete handoffs and self-created blockers are defects to fix. Genuine permission, prerequisite, and user-decision boundaries stay explicit, with safety and verification intact.
- **Root cause, not symptom:** establish the cause with evidence and a falsification check before changing behavior. If it is unproven, keep investigating.
- **Verified fixes:** a fix is complete only after the original failure and affected sibling workflows are verified.

<details markdown="1">
<summary><strong>Contents</strong></summary>

- [Let your agent pick](#-let-your-agent-pick)
- [What AI-Rig is](#-what-ai-rig-is)
- [Start here](#-start-here)
- [What this setup enables](#-what-this-setup-enables)
- [Complete capability map](#-complete-capability-map)
- [How it fits together](#-how-it-fits-together)
- [Install for Claude Code](#-install-for-claude-code)
- [Install for Codex](#-install-for-codex)
- [Install for OpenCode](#-install-for-opencode)
- [Guides](#-guides)
- [Articles](#-articles)
- [Documentation map](#-documentation-map)
- [Contributing](#-contributing)

</details>

<a id="-start-here"></a>

## ⚡ Start here

Start small: pick the one plugin that solves the job in front of you, and add others only if they earn their place. Every package installs independently; optional integrations add specialist depth or structural context without becoming hidden prerequisites.

### Quick install

I'd start with `codemap-py`, the smallest of them: it has no setup skill, needs no account of its own and changes no global Claude settings. It answers structural questions about a Python project, such as which modules import the one you're about to change. Its dispatcher needs CPython `>=3.11,<3.15`.

In Claude Code (on native Windows, check the [version note](#-install-for-claude-code) first), register the marketplace once and install the plugin:

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install codemap-py@borda-ai-rig
```

Start a fresh Claude session or run `/reload-plugins`, then index the project and ask one structural question, with a module of your own in place of `mypackage.auth`:

```text
/codemap-py:scan-codebase
/codemap-py:query-code rdeps mypackage.auth
```

The answer lists the importers and carries a freshness and coverage block. If that block reports the index stale or absent, rescan before trusting the list.

On another host, go to [Install for Codex](#-install-for-codex) or [Install for OpenCode](#-install-for-opencode). For more Claude Code plugins, see [Install for Claude Code](#-install-for-claude-code).

### Look before you install

If you're curious but not ready to commit, two questions can be answered before you pick a host, grant access or spend money:

**"If I change this module, what else should I read?"** Index a Python tree and list who imports one module. It runs locally with two commands, needs no account or API key, and from a source checkout looks like this (CPython 3.11–3.14 as `python`, run from the checkout root):

```bash
python plugins/codemap-py/scripts/codemap_py_entry.py index --root plugins/codemap-py/src
python plugins/codemap-py/scripts/codemap_py_entry.py query --root plugins/codemap-py/src --compact rdeps codemap_py.query.index_io
```

Open one listed importer and confirm it imports the module.

- Importer lists say nothing about which tests pass, and dynamic imports stay invisible.
- For a known literal name, plain text search is often enough.
- The [Flask comparison](docs/gallery/codemap-py.md) shows where each approach found less, and the [Codemap quick start](plugins/codemap-py/README.md#-quick-start) covers installing it as a plugin.

**"Would another model catch something I missed?"** Read a recorded [Bridge review](docs/gallery/bridge-review.md): the request, the findings, the independent check of the top finding, and what stayed unchecked.

- The [advice example](docs/gallery/bridge-advise.md) shows the same for a design question, and the [observed costs](docs/gallery/cost-envelopes.md) show what real calls took, with "not recorded" where a run kept no figure.
- Reading these sends nothing anywhere. A fresh Bridge call sends the files you name to the other provider's account and can be billed; the [Bridge quick start](plugins/bridge_cc-codex/README.md#-quick-start) explains the direction, context and approvals first.

### Choose a plugin

| Need                                                                     | Runs in                                                                                                                                                                                                                                      | Start with                                                | What it gives you                                                                                                                       |
| ------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| Keep Claude agent configuration, routing, and reusable guidance healthy  | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                                                                                                  | [🏭 `foundry`](plugins/cc_foundry/README.md)              | 10 specialist agents, 11 configuration/content skills, rules, hooks, audit, and calibration                                             |
| Triage GitHub work, review PRs, resolve feedback, and prepare releases   | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                                                                                                  | [🌱 `oss`](plugins/cc_oss/README.md)                      | 4 agents and 5 maintainer skills with human-reviewed replies and no automatic publish step                                              |
| Plan, build, fix, refactor, debug, or review Python changes              | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                                                                                                  | [🛠️ `develop`](plugins/cc_develop/README.md)              | 6 validate-first development workflows plus setup, with reproduction/demo/safety-net gates                                              |
| Plan and run literature-grounded ML experiments                          | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                                                                                                  | [🔬 `research`](plugins/cc_research/README.md)            | 2 research agents and 10 skills for planning, judging, running, verifying, ablation, retrospectives, and Kaggle notebooks               |
| Answer import, caller, coupling, rename, and affected-test questions     | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) | [🗂️ `codemap-py`](plugins/codemap-py/README.md)           | The same 6 structural-analysis skills for Claude Code and Codex, backed by a local static Python index                                  |
| Use evidence-first workflows and specialist role cards in Codex          | [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference)                                                                                                                             | [🤖 `Codex Rig`](plugins/codex-rig/README.md)             | 15 workflow skills, 1 lifecycle manager, 15 role cards, shared gates, calibration, and artifact contracts                               |
| Run evidence-first workflows, gates, and Git guardrails in OpenCode      | [![OpenCode](https://img.shields.io/badge/OpenCode-plugin-111827)](https://opencode.ai)                                                                                                                                                      | [⚡ `OpenCode Rig`](plugins/opencode-rig/README.md)       | 11 workflow skills, 12 tools, 8 role agents, an adversarial loop, and an npm-installable TypeScript package                             |
| Hand bounded implement, advise, and review calls between the two hosts   | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) | [🌉 `bridge_CC-Codex`](plugins/bridge_cc-codex/README.md) | 3 bridge verbs in both directions with explicit models, effort, budgets, compact envelopes, and recursion safety                        |
| Run GPU or TPU work on Google Colab when this machine has no accelerator | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) | [☁️ `colab-session`](plugins/colab-session/README.md)     | 3 skills: setup, read-only status, and runs with your approval before allocation and a verified release; reads and sends no keys itself |
| Run one bounded job on Modal, RunPod or Vast.ai and leave nothing rented | Claude Code, Codex                                                                                                                                                                                                                           | [🧾 `jobs-runner`](plugins/jobs-runner/README.md)         | 3 skills: setup, runs on your local code and data with your approval, and cleanup; known credential files never go                      |

If you use Claude Code, read the [Claude guide](.claude/README.md). If you use Codex, read the [Codex guide](.codex/README.md). OpenCode installs the npm package directly; its [README](plugins/opencode-rig/README.md) is the host guide.

<a id="-what-this-setup-enables"></a>

## 🎯 What this setup enables

<details>
<summary><strong>Show the evidence-first value of the full suite</strong></summary>

- A bounded route from uncertainty to evidence: Foundry audits configuration and routing, Develop gates Python changes, OSS organizes maintainer work, Research keeps experiments reviewable, Codemap-py supplies static structure, and Codex Rig and OpenCode Rig provide the host-native workflow layer for Codex and OpenCode.
- Scope-selected specialist review: OSS and Codex Rig use narrow context packs and mandatory QA/challenge coverage where their contracts require it; smaller or lower-risk work can stay on the parent path.
- Review-to-remediation continuity: OSS and Codex Rig save findings as artifacts, ask which work to select, group related findings, and verify the selected closure rather than silently applying every comment.
- Validate-first development: Develop's feature path requires a failing demo, its fix path requires a failing regression test, and its refactor path protects current behavior before editing.
- Metric-guarded research: Research proposes one scoped change, measures the configured metric and guard, keeps improvements, and reverts regressions as auditable Git history.
- Calibration and recovery: Foundry and Codex Rig measure workflow/instruction quality, confidence, and known leaks; those results improve the process but do not guarantee model correctness.

These are workflow contracts, not promises that every run launches every specialist, finds every dynamic dependency, or publishes a correct change. The linked plugin READMEs define each route's prerequisites, fallback, and stop behavior.

</details>

<a id="-complete-capability-map"></a>

## 🔧 Complete capability map

This is the literal shipped skill inventory. The host guides list every agent, role, rule, and hook; the plugin READMEs document arguments, outputs, prerequisites, recovery, and edge cases.

<details>
<summary><strong>Show complete capability map</strong></summary>

| Package            | Complete skill roster                                                                                                                                                                                                                                                                                                                                                                     |
| ------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 🏭 Foundry         | `/foundry:setup`, `/foundry:audit`, `/foundry:calibrate`, `/foundry:manage`, `/foundry:brainstorm`, `/foundry:investigate`, `/foundry:profile`, `/foundry:distill`, `/foundry:session`, `/foundry:create`, `/foundry:humanizer`                                                                                                                                                           |
| 🌱 OSS             | `/oss:analyse`, `/oss:review`, `/oss:resolve`, `/oss:release`, `/oss:setup`                                                                                                                                                                                                                                                                                                               |
| 🛠️ Develop         | `/develop:plan`, `/develop:feature`, `/develop:fix`, `/develop:refactor`, `/develop:debug`, `/develop:review`, `/develop:setup`                                                                                                                                                                                                                                                           |
| 🔬 Research        | `/research:topic`, `/research:plan`, `/research:judge`, `/research:run`, `/research:sweep`, `/research:verify`, `/research:fortify`, `/research:retro`, `/research:kaggle`, `/research:setup`                                                                                                                                                                                             |
| 🗂️ Codemap-py      | `scan-codebase`, `query-code`, `test-impact`, `rename-refs`, `integration`, `debrief-coding`, namespaced as `/codemap-py:...` in Claude Code and `$codemap-py:...` in Codex                                                                                                                                                                                                               |
| 🤖 Codex Rig       | `$codex-rig:assess`, `$codex-rig:audit`, `$codex-rig:calibrate`, `$codex-rig:challenge-resolve`, `$codex-rig:code-remediate`, `$codex-rig:code-review`, `$codex-rig:implement`, `$codex-rig:investigate`, `$codex-rig:kaggle`, `$codex-rig:manage`, `$codex-rig:optimize`, `$codex-rig:profile`, `$codex-rig:release`, `$codex-rig:research`, `$codex-rig:sync`, `$codex-rig:agent-shims` |
| ⚡ OpenCode Rig    | `/rig-plan`, `/rig-investigate`, `/rig-research`, `/rig-implement`, `/code-review`, `/code-remediate`, `/rig-challenge`, `/rig-optimize`, `/rig-distill`, `/rig-release`, `/rig-health`                                                                                                                                                                                                   |
| 🌉 bridge_CC-Codex | `implement`, `advise`, `review`, `setup`, plus Claude-side detached-job `status`, `result`, `cancel`; namespaced as `/bridge:...` in Claude Code and `$bridge:...` in Codex                                                                                                                                                                                                               |
| ☁️ colab-session   | `setup`, `status`, `run`; namespaced as `/colab-session:...` in Claude Code and `$colab-session:...` in Codex                                                                                                                                                                                                                                                                             |
| 🧾 jobs-runner     | `setup`, `run`, `cleanup`; namespaced as `/jobs-runner:...` in Claude Code and `$jobs-runner:...` in Codex                                                                                                                                                                                                                                                                                |

</details>

<a id="-how-it-fits-together"></a>

## 🏗️ How it fits together

| Runtime     | Packages                                                                                        | What you get                                                        |
| ----------- | ----------------------------------------------------------------------------------------------- | ------------------------------------------------------------------- |
| Claude Code | `foundry`, `oss`, `develop`, `research`, `codemap-py`, `bridge`, `colab-session`, `jobs-runner` | Specialist agents, skills, rules, and hooks loaded from marketplace |
| Codex       | `codex-rig`, `codemap-py`, `bridge`, `colab-session`, `jobs-runner`                             | Namespaced skills and role cards                                    |
| OpenCode    | `opencode-rig`                                                                                  | npm package: tools, skills, and role agents                         |

- `plugins/` is the source of truth; `.claude/` and `.codex/` are host guides and configuration.
- Specialist roles are requested by name or auto-selected. Claude agents dispatch as `<plugin>:<agent>`; the [Claude guide](.claude/README.md) and [Codex guide](.codex/README.md) list every agent, role, rule, hook, and skill.
- A role card, task name, artifact, or green gate is not proof that a model followed it or that the change is correct. Human review stays the acceptance boundary for consequential work.

### Specialist roles

Each role links to its own definition file. Claude agents dispatch as `<plugin>:<agent>`; Codex role cards are injected into blank agents or run as a disclosed inline pass.

| Role                          | Plugin      | Owns                                                                | Definition                                                                                                                  |
| ----------------------------- | ----------- | ------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| `sw-engineer`                 | 🏭 foundry  | Implementation, refactors, SOLID, type safety; also authors hook JS | [agent](plugins/cc_foundry/agents/sw-engineer.md) · [Codex card](plugins/codex-rig/roles/sw-engineer/ROLE.md)               |
| `solution-architect`          | 🏭 foundry  | ADRs, API surface, migration plans — specs only                     | [agent](plugins/cc_foundry/agents/solution-architect.md) · [Codex card](plugins/codex-rig/roles/solution-architect/ROLE.md) |
| `qa-specialist`               | 🏭 foundry  | pytest, hypothesis, mutation testing; OWASP coverage                | [agent](plugins/cc_foundry/agents/qa-specialist.md) · [Codex card](plugins/codex-rig/roles/qa-specialist/ROLE.md)           |
| `linting-expert`              | 🏭 foundry  | ruff, mypy, pre-commit, type annotations                            | [agent](plugins/cc_foundry/agents/linting-expert.md) · [Codex card](plugins/codex-rig/roles/linting-expert/ROLE.md)         |
| `perf-optimizer` / `squeezer` | 🏭 foundry  | Profile-first CPU/GPU/memory/I/O work                               | [agent](plugins/cc_foundry/agents/perf-optimizer.md) · [Codex card](plugins/codex-rig/roles/squeezer/ROLE.md)               |
| `doc-scribe`                  | 🏭 foundry  | Docstrings, API references, README                                  | [agent](plugins/cc_foundry/agents/doc-scribe.md) · [Codex card](plugins/codex-rig/roles/doc-scribe/ROLE.md)                 |
| `web-explorer`                | 🏭 foundry  | External docs, release notes, version lookups                       | [agent](plugins/cc_foundry/agents/web-explorer.md) · [Codex card](plugins/codex-rig/roles/web-explorer/ROLE.md)             |
| `curator`                     | 🏭 foundry  | Config quality: verbosity, duplication, roster overlap              | [agent](plugins/cc_foundry/agents/curator.md) · [Codex card](plugins/codex-rig/roles/curator/ROLE.md)                       |
| `challenger`                  | 🏭 foundry  | Adversarial review; claims unproven until evidence                  | [agent](plugins/cc_foundry/agents/challenger.md) · [Codex card](plugins/codex-rig/roles/challenger/ROLE.md)                 |
| `creator`                     | 🏭 foundry  | Blog posts, slide decks, threads from an approved outline           | [agent](plugins/cc_foundry/agents/creator.md)                                                                               |
| `shepherd` / `oss-shepherd`   | 🌱 oss      | Contributor communication, triage, SemVer, releases                 | [agent](plugins/cc_oss/agents/shepherd.md) · [Codex card](plugins/codex-rig/roles/oss-shepherd/ROLE.md)                     |
| `cicd-steward`                | 🌱 oss      | GitHub Actions health, matrices, caching, SHA pinning               | [agent](plugins/cc_oss/agents/cicd-steward.md) · [Codex card](plugins/codex-rig/roles/cicd-steward/ROLE.md)                 |
| `gh-scraper`                  | 🌱 oss      | Internal: bulk GitHub fetch for vitality scoring                    | [agent](plugins/cc_oss/agents/gh-scraper.md)                                                                                |
| `repo-warden`                 | 🌱 oss      | Internal: scores vitality axes from fetched data                    | [agent](plugins/cc_oss/agents/repo-warden.md)                                                                               |
| `scientist`                   | 🔬 research | Paper analysis, hypotheses, experiment design                       | [agent](plugins/cc_research/agents/scientist.md) · [Codex card](plugins/codex-rig/roles/scientist/ROLE.md)                  |
| `data-steward`                | 🔬 research | Dataset versioning, split validation, leakage detection             | [agent](plugins/cc_research/agents/data-steward.md) · [Codex card](plugins/codex-rig/roles/data-steward/ROLE.md)            |
| `delegation-lead`             | Codex only  | Routes disjoint workstreams, parent handover gate                   | [Codex card](plugins/codex-rig/roles/delegation-lead/ROLE.md)                                                               |
| `security-auditor`            | Codex only  | Read-only trust-boundary, secrets, supply-chain audit               | [Codex card](plugins/codex-rig/roles/security-auditor/ROLE.md)                                                              |

16 Claude agents, 15 Codex role cards. On the Claude side, security review is folded into `foundry:qa-specialist`. The [Codex role index](plugins/codex-rig/roles/README.md) maps each card to its ownership and model tier.

### Rules

Foundry ships the shared rules; each companion ships its own `quality-gates` rule. `/foundry:setup`, `/oss:setup`, `/develop:setup` and `/research:setup` link them into `~/.claude/rules/`.

- Foundry: [`plugins/cc_foundry/rules/`](plugins/cc_foundry/rules) — e.g. [`quality-gates.md`](plugins/cc_foundry/rules/quality-gates.md), [`git-commit.md`](plugins/cc_foundry/rules/git-commit.md), [`debugging.md`](plugins/cc_foundry/rules/debugging.md), [`python-code.md`](plugins/cc_foundry/rules/python-code.md).
- Companions: [oss](plugins/cc_oss/rules), [develop](plugins/cc_develop/rules), [research](plugins/cc_research/rules).
- bridge_CC-Codex ships its own policy files in [`plugins/bridge_cc-codex/rules/`](plugins/bridge_cc-codex/rules).

<a id="-install-for-claude-code"></a>

## 📦 Install for Claude Code

Prerequisite: a current Claude Code release with plugin support. The commands below follow Anthropic's [marketplace and plugin installation flow](https://code.claude.com/docs/en/discover-plugins).

On native Windows, use Claude Code 2.1.340 or newer and leave `disableWindowsBashCommandSplit` off. Older releases can cut a long skill shell block short or change its backslashes.

Begin with the [quick install](#quick-install): it registers the marketplace and installs `codemap-py`. To begin with a different plugin, run only its `claude plugin marketplace add` line, then the install command below.

Add other plugins only when you need them, each with `claude plugin install <name>@borda-ai-rig`. Run a plugin's setup skill once after installing and again after an upgrade. Setup edits files outside the project, so please read this table first:

| Plugin          | Needs besides Claude Code                          | Run                          | What it changes outside the project                                                                                                                                    |
| --------------- | -------------------------------------------------- | ---------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `foundry`       | Node.js for hooks, Python 3.10+                    | `/foundry:setup`             | Merges `statusLine`, `permissions` and `env` into `~/.claude/settings.json`, removes retired allow and deny entries, links `foundry-*.md` rules and `TEAM_PROTOCOL.md` |
| `oss`           | Python 3.10+, authenticated `gh` (`gh auth login`) | `/oss:setup`                 | Links `oss-*.md` rules, merges its own `permissions` into the same file, removes its retired allow entries by exact text (an identical entry you wrote goes too)       |
| `develop`       | Python 3.10+, a project test runner                | `/develop:setup`             | Links `develop-*.md` rules, merges its own `permissions`, removes its retired allow entries by exact text                                                              |
| `research`      | Python 3.10+ as bare `python`, `jq`, Git           | `/research:setup`            | Links `research-*.md` rules, merges its own `permissions`, removes its retired allow entries by exact text                                                             |
| `bridge`        | Claude and Codex CLIs, `codex login`               | `/bridge:setup action=check` | Nothing: it inspects the CLIs without credentials. A plain `/bridge:setup` plans changes and asks before applying them or running a paid check                         |
| `colab-session` | `uv`, a Google account                             | `/colab-session:setup`       | Checks the pieces it needs and adds one Claude Code permission rule                                                                                                    |
| `jobs-runner`   | `uv` or `runpodctl`, a provider account            | `/jobs-runner:setup`         | Checks one provider's CLI and sign-in                                                                                                                                  |

Setup details: [foundry](plugins/cc_foundry/docs/skills-maintenance.md#foundry-setup), [oss](plugins/cc_oss/docs/configuration.md#oss-setup), [develop](plugins/cc_develop/docs/debug-review-setup.md#develop-setup), [research](plugins/cc_research/docs/retro-kaggle-setup.md#research-setup).

> [!WARNING]
>
> Claude Code runs no cleanup hook on uninstall. `claude plugin uninstall` leaves the rule links, merged settings entries and `TEAM_PROTOCOL.md` in place. Remove them by hand, and only entries you can attribute to the plugin; the [Foundry uninstall steps](plugins/cc_foundry/README.md#uninstall) and each plugin README list them.

After the optional installs, one first command each:

```text
/foundry:audit setup
/develop:plan "describe the next change"
/oss:analyse vitality
/research:plan "state a measurable ML goal"
```

<a id="-install-for-codex"></a>

## 📦 Install for Codex

Prerequisite: a current Codex release with stable plugin commands. The commands below match the [official Codex developer command reference](https://developers.openai.com/codex/cli/reference#codex-plugin).

Register the marketplace once and install one plugin. I'd start with `codex-rig`, which works on its own:

```bash
codex plugin marketplace add Borda/AI-Rig --sparse .agents/plugins --sparse plugins/codex-rig --sparse plugins/codemap-py --sparse plugins/bridge_cc-codex --sparse plugins/colab-session --sparse plugins/jobs-runner
codex plugin add codex-rig@borda-ai-rig
codex plugin list
```

The `--sparse` paths make all five Codex plugins available from the marketplace; they install nothing by themselves. To pin reproducible marketplace bytes, add the marketplace with `--ref <release-tag>` rather than copying an old example tag.

Start a fresh Codex session, then try:

```text
$codex-rig:agent-shims doctor
$codex-rig:investigate find the root cause of the failing test
$codex-rig:implement apply the verified fix
$codex-rig:code-review review the current diff
```

Add another plugin only when you need it, then start a fresh session:

| Plugin          | Add it when                                                                         | Command                                       |
| --------------- | ----------------------------------------------------------------------------------- | --------------------------------------------- |
| `codemap-py`    | Unresolved Python structure is part of the task; skip it for a fully localized edit | `codex plugin add codemap-py@borda-ai-rig`    |
| `bridge`        | A task benefits from an independent Claude Code implementation, answer or review    | `codex plugin add bridge@borda-ai-rig`        |
| `colab-session` | You need a GPU or TPU on Google Colab because this machine has no accelerator       | `codex plugin add colab-session@borda-ai-rig` |
| `jobs-runner`   | You want to run one bounded job on Modal, RunPod or Vast.ai                         | `codex plugin add jobs-runner@borda-ai-rig`   |

With `codemap-py` added, index the project and ask one structural question:

```text
$codemap-py:scan-codebase
$codemap-py:query-code rdeps mypackage.auth
```

From a shell, quote `$codex-rig:...` and `$codemap-py:...` invocations so the shell does not expand `$`.

<a id="-install-for-opencode"></a>

## 📦 Install for OpenCode

Prerequisite: OpenCode `2.1.0` or newer and Node.js `20` or newer. OpenCode Rig is an npm package with no Python runtime.

> [!NOTE]
>
> No npm release of `opencode-rig` is published yet: the registry returned 404 for it on 2026-12-19, so the install-by-version commands below are not usable until a release appears.

Install straight from this repository:

```bash
opencode plugin add 'github:Borda/AI-Rig#main::path:plugins/opencode-rig'
node plugins/opencode-rig/bin/opencode-rig.mjs init
```

This repository already does the first step: [`opencode.jsonc`](opencode.jsonc) registers the same Git specifier for the project. `make sync-opencode` registers it in the global config, refreshes the cached package to the GitHub head, verifies the installed version, and installs the role agents, following the same pushed-remote rule as the other sync targets.

- `opencode plugin add` installs the package and adds it to the OpenCode configuration.
- `init` writes the eight `rig-*` role agents that a plugin package cannot register: `~/.config/opencode/agents/` by default, or `.opencode/agents/` with `--project`.
- `opencode plugin add` does not link the package's CLI on `PATH`, so run `init` with `npx` or the checked-out script.
- Plain local commits ask until you record an explicit grant with `rig_git_grant`; push and every other remote mutation keep asking.

Start a fresh session, then try:

```text
/rig-research compare the two caching designs against the official docs
/rig-investigate find the root cause of the failing test
/rig-implement apply the verified fix
/code-review review the current diff
/rig-challenge challenge the change and iterate to convergence
/rig-optimize cut the indexing benchmark median by 20%
/rig-distill which failures kept repeating across the last runs?
```

Ignore the run artifact directory in projects that use the plugin; it holds scope digests, gate logs, findings, and reports:

```bash
printf '\n.opencode-rig/\n' >> .gitignore
```

`opencode-rig print-config` prints the recommended permission rules, and `opencode-rig doctor` reports install and environment health.

<a id="-guides"></a>

## 📖 Guides

Longer guides live in `docs/guides/` and are published on the documentation site. If you're unsure which plugin to try, start with what each package solves.

| Page                                                                         | Covers                                                 |
| ---------------------------------------------------------------------------- | ------------------------------------------------------ |
| [what each package solves](docs/guides/packages.md)                          | The problem each package solves and when to pick it    |
| [practical workflow sequences](docs/guides/workflows.md)                     | Task-shaped sequences across the packages              |
| [how the packages compose](docs/guides/architecture.md)                      | Package composition and optional integrations          |
| [artifacts, evidence and current boundaries](docs/guides/artifacts.md)       | Artifacts, evidence and current boundaries             |
| [checkout, upgrade, removal and troubleshooting](docs/guides/maintenance.md) | Checkout and sync, upgrade and remove, troubleshooting |

<a id="-articles"></a>

## 📝 Articles

Background writing on the ideas behind AI-Rig, by its author. More posts: [Medium profile](https://medium.com/@jborovec).

- [Executed, Not Retyped: What 27 Runs Taught Me About Bash Inside Agent Skills](https://levelup.gitconnected.com/executed-not-retyped-what-27-runs-taught-me-about-bash-inside-agent-skills-72f273fdb341) (Level Up Coding, Sep 2026): a model never types a skill's bash block back verbatim, so a shell-specific block can fail silently. Measured on AI-Rig's own Claude Code skills. See [Foundry](plugins/cc_foundry/README.md).
- [From Two Days of EDA to "Solve This Competition": A Kaggle Workflow, Compressed](https://pub.towardsai.net/from-two-days-of-eda-to-solve-this-competition-a-kaggle-workflow-compressed-aa5cea49c416) (Towards AI, Sep 2026): the agent-assisted Kaggle workflow behind the Research plugin's competition skill. See [Research](plugins/cc_research/README.md).
- [One Tool, Two Agents: What It Actually Costs to Support Both](https://medium.com/codex/one-tool-two-agents-what-it-actually-costs-to-support-both-91b5d9be8130) (CodeX, Sep 2026): the structural engine ported to a second agent platform without a fight; the code built around it did not, and that gap is where assumptions broke. See [Codemap-py](plugins/codemap-py/README.md).
- [Reviewed Plugin Code Shouldn't Ask Permission](https://levelup.gitconnected.com/reviewed-plugin-code-shouldnt-ask-permission-aad049906e14) (Level Up Coding, Sep 2026): what building a blueprint-manifest auto-allow taught, the wall that reviewed code keeps hitting, and the provenance fix that clears it. See [Foundry](plugins/cc_foundry/README.md).
- [Peers, Not Rivals: A Two-Way Street Between Claude Code and Codex](https://levelup.gitconnected.com/peers-not-rivals-a-two-way-street-between-claude-code-and-codex-9efcd04e13e4) (Level Up Coding, Sep 2026): a bridge between the two biggest coding harnesses on a local machine, covering transport layers, authentication, and bidirectional workflow sharing. See [Bridge_CC-Codex](plugins/bridge_cc-codex/README.md).
- [A Structural Index Pays Off Most Where the Model Is Weakest](https://medium.com/codex/a-structural-index-pays-off-most-where-the-model-is-weakest-4b4bb3349921) (CodeX, Aug 2026): controlled results from a Codex run on a real refactoring benchmark; token savings were large and the quality gain leaned toward weaker models. See [Codemap-py](plugins/codemap-py/README.md).
- [Your Coding Agent Is Flying Blind — And IDEs Fixed This Twenty Years Ago](https://medium.com/codex/your-coding-agent-is-flying-blind-and-ides-fixed-this-twenty-years-ago-4cf3bfaf1999) (CodeX, Aug 2026): terminal agents regressed to grep; what they lost, what it costs per session, and how to give it back with a stdlib-only plugin. See [Codemap-py](plugins/codemap-py/README.md).
- [My Benchmark Lied to Me Twelve Times Before It Told the Truth](https://medium.com/codex/my-benchmark-lied-to-me-twelve-times-before-it-told-the-truth-12a59948b7ef) (CodeX, Aug 2026): what comparing two coding agents fairly taught about the ways an evaluation harness deceives the person who built it. See [Codemap-py](plugins/codemap-py/README.md).
- [Role Cards, Not Agents: A Three-Tier Fallback for Native Codex Plugins](https://medium.com/codex/role-cards-not-agents-a-three-tier-fallback-for-native-codex-plugins-8f647344cefc) (CodeX, Jul 2026): what building Codex Rig taught about native plugin platforms, the assumption that broke on contact and the three-tier design that survived. See [Codex Rig](plugins/codex-rig/README.md).
- [How I Streamlined OSS Maintenance With AI — Guardrails, Speed, and a Shepherd's Touch](https://medium.com/codex/how-i-streamlined-oss-maintenance-with-ai-guardrails-speed-and-a-shepherds-touch-55a955160abc) (CodeX, Jun 2026): specialist agents run triage, review, and release workflows, built on years of Python OSS practice with every output human-gated. See [OSS](plugins/cc_oss/README.md).
- [The Open-Source Shepherd: Why Your Best Work Is Building a Project That Doesn't Need You](https://medium.com/codex/the-open-source-shepherd-why-your-best-work-is-building-a-project-that-doesnt-need-you-bfd0641f5aca) (CodeX, Jun 2026): beyond maintaining an open-source project, grow contributors, share ownership, and build a self-sustaining community. See [OSS](plugins/cc_oss/README.md).

<a id="-documentation-map"></a>

## 📚 Documentation map

| Document                                                      | Audience                                                                                  |
| ------------------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| [Documentation site](https://borda.github.io/AI-Rig/)         | Public overview and rendered plugin pages                                                 |
| [Claude guide](.claude/README.md)                             | Claude installation, plugin selection, setup, architecture, hooks, and runtime boundaries |
| [Codex guide](.codex/README.md)                               | Codex installation, product selection, first workflows, artifacts, and runtime boundaries |
| [Foundry - README](plugins/cc_foundry/README.md)              | Complete Foundry skill, agent, rule, hook, and setup reference                            |
| [OSS - README](plugins/cc_oss/README.md)                      | Complete maintainer workflow and agent reference                                          |
| [Develop - README](plugins/cc_develop/README.md)              | Complete validate-first development reference                                             |
| [Research - README](plugins/cc_research/README.md)            | Complete ML research workflow reference                                                   |
| [Codemap-py - README](plugins/codemap-py/README.md)           | Complete dual-runtime structural-analysis reference                                       |
| [Codex Rig - README](plugins/codex-rig/README.md)             | Complete Codex workflow, role, lifecycle, and calibration reference                       |
| [OpenCode Rig - README](plugins/opencode-rig/README.md)       | Complete OpenCode install, tool, skill, agent, guardrail, and artifact reference          |
| [Bridge_CC-Codex - README](plugins/bridge_cc-codex/README.md) | Complete bidirectional bridge verb, budget, and envelope reference                        |
| [colab-session - README](plugins/colab-session/README.md)     | Colab GPU and TPU runs: setup, approval, runtimes, and cost                               |

<a id="-contributing"></a>

## 🙏 Contributing

- New here? [CONTRIBUTING.md](.github/CONTRIBUTING.md) has a short "change one thing" route that needs no account and no global setup. Please also read the [code of conduct](.github/CODE_OF_CONDUCT.md); report vulnerabilities as described in [SECURITY.md](.github/SECURITY.md).
- Contributor and agent technical detail: [DEVELOPMENT.md](DEVELOPMENT.md).
- Source of truth is `plugins/`, one directory per package.
- Keep each plugin README synchronized with every public skill, agent, rule, hook, flag, prerequisite, output, or limitation change.
- Keep benchmark task details in benchmark evidence, not product copy.
- Before proposing a release, run the owning plugin's tests, package validation, Markdown formatter, and link/site checks.
- `plugins/opencode-rig/` runs `npm run check` (typecheck, formatting, Vitest, version sources, tarball contract) instead of pytest.

Whatever you try, start with one plugin and its first command, keep what helps, and change what doesn't. Questions, bug reports, and design proposals are welcome in [GitHub Issues](https://github.com/Borda/AI-Rig/issues/new/choose).

License: [Apache-2.0](LICENSE).
