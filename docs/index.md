---
description: Evidence-first Claude Code and Codex plugins for Python, ML, and open-source maintenance, with complete capability inventories and honest runtime boundaries.
---

# Borda's AI-Rig

Practical agent workflows for Python developers who use Claude Code, Codex or OpenCode. Start with one plugin and [two install commands](#quick-install); add the open-source maintenance and ML research workflows when you need them.

AI-Rig is a professional agent rig shaped by a decade of open-source contributions to Python and ML frameworks. It packages recurring Python, ML, and open-source work as explicit Claude Code and Codex workflows, and helps you establish scope before editing, preserve evidence across specialist handoffs, and review the result against measurable gates.

A few terms you'll meet:

- an **agent** is a specialist with one defined role,
- a **skill** is a slash command that runs one workflow,
- a **rule** is a standing instruction the host loads,
- a **hook** is a script the host runs on an event.

The maintainer runs the plugins daily in active development and maintenance, which gives their workflow contracts and recovery paths sustained operational exercise. Foundry and Codex Rig calibration (scoring how well instructions are followed) use synthetic instruction cases; operational use and synthetic calibration are complementary strengths, not guarantees that every model output is correct.

Ten packages serve three runtimes: eight marketplace plugins for Claude Code, five for Codex, and one npm plugin for OpenCode, with Codemap-py, bridge_CC-Codex, colab-session, and jobs-runner shared by Claude Code and Codex. Start with the smallest set that solves the task in front of you, then add more as you need them.

![AI-Rig: ten packages across the Claude Code, Codex and OpenCode runtimes (animated)](assets/images/rig-architecture.svg)

## Quick install

I'd start with `codemap-py`, the smallest of them: it has no setup skill, needs no account of its own and changes no global Claude settings. It answers structural questions about a Python project, such as which modules import the one you're about to change. Its dispatcher needs CPython `>=3.11,<3.15`.

In Claude Code, register the marketplace once and install the plugin. On native Windows, use Claude Code 2.1.340 or newer and leave `disableWindowsBashCommandSplit` off.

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

On another host, go to [Install for Codex](#install-for-codex) or the [OpenCode Rig guide](opencode-rig.md). For more Claude Code plugins, see [Install for Claude Code](#install-for-claude-code).

## Two answers you can check first

If you're curious but not ready to commit, both of these work before you pick a host, grant access or spend money.

- **"If I change this module, what else should I read?"** Index a Python tree and list who imports one module with two local commands, no account or API key.
    - The [Flask comparison](gallery/codemap-py.md) shows the commands, their output and where plain text search found less or the same; for a known literal name, text search is often enough.
    - Importer lists do not say which tests pass, and dynamic imports stay invisible.
    - To install it as a plugin, follow the [Codemap-py guide](codemap-py.md).
- **"Would another model catch something I missed?"** Read a recorded [Bridge review](gallery/bridge-review.md): the request, the findings, the independent check of the top finding, and what stayed unchecked.
    - The [advice example](gallery/bridge-advise.md) does the same for a design question, and the [observed costs](gallery/cost-envelopes.md) show what real calls took, with "not recorded" where a run kept no figure.
    - Reading these sends nothing anywhere. A fresh call sends the files you name to the other provider's account and can be billed; the [Bridge guide](bridge_cc-codex.md) explains direction, context and approvals first.

## Choose a package

| Need                                                                           | Runs in                                                                                                                                                                                                                                      | Package                                  | What it contributes                                                                                                   |
| ------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| Maintain Claude configuration, routing, reusable guidance, and session lessons | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                                                                                                  | [🏭 Foundry](cc_foundry.md)              | 11 skills, 10 specialist agents, 17 rules, and event-driven hooks                                                     |
| Triage issues, review PRs, resolve feedback, and assess release readiness      | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                                                                                                  | [🌱 OSS](cc_oss.md)                      | 5 maintainer skills and 4 agents, with human-owned public actions                                                     |
| Plan, build, fix, refactor, debug, or review Python changes                    | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                                                                                                  | [🛠️ Develop](cc_develop.md)              | 7 validate-first skills with explicit reproduction and acceptance gates                                               |
| Ground and run reviewable ML experiments                                       | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                                                                                                  | [🔬 Research](cc_research.md)            | 10 skills and 2 agents covering literature, design, execution, verification, ablation, retrospective, and Kaggle work |
| Answer structural Python questions from a local index                          | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) | [🗂️ Codemap-py](codemap-py.md)           | 6 skills shared by Claude Code and Codex                                                                              |
| Run evidence-first engineering workflows in Codex                              | [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference)                                                                                                                             | [🤖 Codex Rig](codex-rig.md)             | 15 workflow skills, 1 lifecycle manager, and 15 role cards                                                            |
| Run evidence-first workflows, gates, and Git guardrails in OpenCode            | [![OpenCode](https://img.shields.io/badge/OpenCode-plugin-111827)](https://opencode.ai)                                                                                                                                                      | [⚡ OpenCode Rig](opencode-rig.md)       | 11 workflow skills, 12 tools, 8 role agents, an adversarial loop, and an npm-installable TypeScript package           |
| Hand bounded implement, advise, and review calls between Claude Code and Codex | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) | [🌉 bridge_CC-Codex](bridge_cc-codex.md) | 3 bridge verbs in both directions with explicit models, budgets, compact envelopes, and recursion safety              |
| Run GPU or TPU work on Google Colab when this machine has no accelerator       | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) | [☁️ colab-session](colab-session.md)     | 3 skills for setup, read-only status and approved runs with verified release; reads and sends no keys itself          |
| Run one bounded job on Modal, RunPod or Vast.ai and leave nothing rented       | Claude Code, Codex                                                                                                                                                                                                                           | [🧾 jobs-runner](jobs-runner.md)         | 3 skills: setup, runs on your local code and data with your approval, and cleanup; known credential files never go    |

## Complete skill inventory

| Package            | Shipped skills                                                                                                                                                                                            |
| ------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 🏭 Foundry         | `setup`, `audit`, `calibrate`, `manage`, `brainstorm`, `investigate`, `profile`, `distill`, `session`, `create`, `humanizer`                                                                              |
| 🌱 OSS             | `analyse`, `review`, `resolve`, `release`, `setup`                                                                                                                                                        |
| 🛠️ Develop         | `plan`, `feature`, `fix`, `refactor`, `debug`, `review`, `setup`                                                                                                                                          |
| 🔬 Research        | `topic`, `plan`, `judge`, `run`, `sweep`, `verify`, `fortify`, `retro`, `kaggle`, `setup`                                                                                                                 |
| 🗂️ Codemap-py      | `scan-codebase`, `query-code`, `test-impact`, `rename-refs`, `integration`, `debrief-coding`                                                                                                              |
| 🤖 Codex Rig       | `assess`, `audit`, `calibrate`, `challenge-resolve`, `code-remediate`, `code-review`, `implement`, `investigate`, `kaggle`, `manage`, `optimize`, `profile`, `release`, `research`, `sync`, `agent-shims` |
| ⚡ OpenCode Rig    | `/rig-plan`, `/rig-investigate`, `/rig-research`, `/rig-implement`, `/code-review`, `/code-remediate`, `/rig-challenge`, `/rig-optimize`, `/rig-distill`, `/rig-release`, `/rig-health`                   |
| 🌉 bridge_CC-Codex | `implement`, `advise`, `review`, `setup`, plus Claude-side detached-job `status`, `result`, `cancel`                                                                                                      |
| ☁️ colab-session   | `setup`, `status`, `run`                                                                                                                                                                                  |
| 🧾 jobs-runner     | `setup`, `run`, `cleanup`                                                                                                                                                                                 |

The package pages document every skill's arguments, prerequisites, outputs, stopping conditions, fallbacks, and known boundaries. The repository's [Claude guide](../.claude/README.md) also inventories all Claude agents, rules, and hooks; the [Codex Rig role-card reference](../plugins/codex-rig/roles/README.md) inventories all Codex specialist roles.

## Install for Claude Code

Use a current Claude Code release with plugin support. Begin with the [quick install](#quick-install): it registers the marketplace and installs `codemap-py`. To begin with a different plugin, run only its `claude plugin marketplace add` line, then the install command below.

Add other plugins only when you need them, each with its own command:

```bash
claude plugin install <name>@borda-ai-rig
```

The eight names are `foundry`, `oss`, `develop`, `research`, `codemap-py`, `bridge`, `colab-session` and `jobs-runner`.

Start a new session or run `/reload-plugins`. Then run setup for each installed plugin that ships rules:

```text
/foundry:setup
/oss:setup
/develop:setup
/research:setup
```

Codemap-py needs no setup skill. Build its first project index with `/codemap-py:scan-codebase`.

bridge_CC-Codex ships no rules either:

- `/bridge:setup action=check` inspects the local `codex` and `claude` CLIs without credentials or changes.
- A plain `/bridge:setup` plans configuration changes and asks for approval before applying them or running any paid live check.

Run `/colab-session:setup` to check Colab readiness and get sign-in guidance. Use `/colab-session:status` to see active sessions, remaining compute units, the hourly rate and this checkout's records without changing them.

Useful first commands:

```text
/foundry:audit setup
/develop:plan "describe the next change"
/oss:analyse 42
/research:plan "state a measurable ML goal"
/codemap-py:query-code rdeps mypackage.auth
```

## Install for Codex

Use a current Codex release with plugin support. Register the marketplace once and install one plugin. I'd start with `codex-rig`, which works on its own:

```bash
codex plugin marketplace add Borda/AI-Rig
codex plugin add codex-rig@borda-ai-rig
codex plugin list
```

To pin reproducible marketplace bytes, add the marketplace with `--ref <release-tag>`.

Start a fresh Codex session, then try the investigation-to-review loop:

```text
$codex-rig:agent-shims doctor
$codex-rig:investigate find the root cause of the failing test
$codex-rig:implement apply the verified fix
$codex-rig:code-review review the current diff
```

Add another plugin only when you need it, then start a fresh session:

| Plugin          | Add it when                                                                                     | Command                                       |
| --------------- | ----------------------------------------------------------------------------------------------- | --------------------------------------------- |
| `codemap-py`    | Unresolved Python structure is part of the task; skip it when the edit surface is already known | `codex plugin add codemap-py@borda-ai-rig`    |
| `bridge`        | A task benefits from an independent Claude Code implementation, answer or review                | `codex plugin add bridge@borda-ai-rig`        |
| `colab-session` | You need a GPU or TPU on Google Colab because this machine has no accelerator                   | `codex plugin add colab-session@borda-ai-rig` |
| `jobs-runner`   | You want to run one bounded job on Modal, RunPod or Vast.ai                                     | `codex plugin add jobs-runner@borda-ai-rig`   |

Quote `$codex-rig:...` and `$codemap-py:...` when passing an invocation through a shell so `$` is not expanded.

## What the packages solve

### 🏭 Foundry

Foundry makes Claude configuration and specialist ownership inspectable. Audit and calibration surface stale references, weak routing, and confidence gaps; management and distillation turn reviewed corrections into deliberate changes.

It does not guarantee that a model follows every instruction, and calibration is a synthetic instruction-quality signal rather than production correctness. [Read the full Foundry reference.](cc_foundry.md)

### 🌱 OSS

OSS keeps maintainer work tied to current GitHub and repository evidence. It can prepare contributor-facing text and release artifacts, but the maintainer reviews and performs public actions. The release skill assesses readiness; it does not edit versions, create tags, push, or publish. [Read the full OSS reference.](cc_oss.md)

### 🛠️ Develop

Develop requires the proof appropriate to the change: an acceptance demo for a feature, a reproduction for a fix, characterization for a refactor, or root-cause evidence for an unknown failure. It targets Python 3.10+ projects with executable verification and is not a general non-Python migration framework. [Read the full Develop reference.](cc_develop.md)

### 🔬 Research

Research keeps literature, experiment intent, methodology review, measured changes, and retrospective evidence in the project. It cannot guarantee improvement or repair weak data, metrics, splits, baselines, compute, or credentials.

Optional Colab (GPU or TPU through the `colab-session` plugin after a one-time sign-in and a per-run `Approve` answer), Docker, Codex, Kaggle, Foundry, and Codemap routes have their own preconditions and fallbacks. [Read the full Research reference.](cc_research.md)

### 🗂️ Codemap-py

Codemap-py accelerates import, symbol, call, test-impact, and rename questions from a local static Python index. Static AST evidence can miss dynamic dispatch, callbacks, string imports, inheritance, generated code, and external consumers; it never substitutes for runtime or test evidence. [Read the full Codemap-py reference.](codemap-py.md)

### 🤖 Codex Rig

Codex Rig gives native Codex workflows a shared input, gate, artifact, and confidence contract. Role cards can guide runtime blank agents when that route exists; otherwise the parent performs a disclosed inline pass.

Direct plugin installation does not:

- claim persistent named-agent registration,
- silently enable network access,
- mutate remote GitHub state,
- copy repository instructions into a user's Codex home.

The separate source-checkout `make sync-*` flow can deliberately project managed instructions when its Codex scope is selected. [Read the full Codex Rig reference.](codex-rig.md)

### 🌉 bridge_CC-Codex

bridge_CC-Codex lets each host hand the other a bounded implement, advise, or review request with an explicit model, effort, and wall-clock budget, returning a compact validated envelope instead of a raw transcript.

It does not install or authenticate either CLI, retry write-capable work automatically, or allow recursive cross-host loops; provider cost, credentials, and permissions stay operator-owned. [Read the full bridge_CC-Codex reference.](bridge_cc-codex.md)

### ☁️ Colab Session

Colab Session checks local readiness for GPU and TPU work on Google Colab. The run skill asks for approval before allocation or upload, downloads results, and verifies runtime release.

- **Keys stay with you.** The plugin itself reads and sends no key, and it refuses a command in which it recognises one and an include with a credential file.
- **Whole notebooks.** An `.ipynb` runs as it is within the approved minutes and comes back executed, also after a failing cell.
- **Whole results.** A named file, such as trained weights, comes back up to 2 GiB, and an interrupted download goes on where it ended.
- **One approval, one total.** A session approval covers later runs, which share its minutes and units.

The stops for keys catch mistakes and are no guarantee. [Read the full Colab Session reference.](colab-session.md)

### 🧾 jobs-runner

jobs-runner runs one bounded GPU or CPU job on Modal, RunPod or Vast.ai from your own machine, asks before anything is rented, and removes what it rented.

- **Keys and private files stay with you.** Known credential files never go to a rented machine, and private code goes to RunPod or Vast.ai only with your approval.
- **The right card for the money.** One command compares live prices, stock and speed beside your balances and rents nothing.
- **What is on your disk.** Uncommitted code and a dataset that git ignores go along when you allow it, up to 2 GiB on RunPod and Vast.ai, and results up to 2 GiB come back checked against their digest.
- **An end to the spending.** Prepaid credit is the limit at RunPod and Vast.ai while automatic top-up is off, a cap at Modal, and a watchdog removes the machine when the job ends.

The stops for keys catch mistakes and are no guarantee. [Read the full jobs-runner reference.](jobs-runner.md)

## Practical sequences

Each sequence below chains a few commands so every step hands evidence to the next. Use the shortest one that closes the real uncertainty.

Bug report to verified fix in Claude Code:

```text
/oss:analyse 42
/develop:fix 42
/develop:review
```

ML idea to reviewable result:

```text
/research:topic "candidate method"
/research:plan "state the measurable goal"
/research:judge program.md
/research:run program.md
/research:retro
```

Native Codex investigation and remediation:

```text
$codex-rig:investigate diagnose the failure
$codex-rig:implement apply the verified fix
$codex-rig:code-review review the resulting diff
$codex-rig:code-remediate close selected findings
```

## Current boundaries and possible future work

- AI-Rig makes process, evidence, and uncertainty visible; it does not make generated code or model conclusions correct by construction.
- Every package installs independently. Optional integrations add depth and must degrade or stop explicitly when absent.
- Network-backed workflows depend on user-managed credentials and runtime approval. The plugins do not install credentials or silently broaden access.
- Public GitHub actions and release publication remain human-owned.
- Setup-created rule links and Foundry-managed settings survive plugin uninstall and require the manual cleanup documented by each plugin.
- Core workflows target Windows, macOS, and Linux, while named optional tools and a few cleanup or timeout paths have narrower documented contracts.
- Broader language support, richer dynamic analysis, automatic uninstall cleanup, and deeper native runtime integration are possible future directions, not roadmap promises.

## Update and remove

Use `claude plugin update <plugin>@borda-ai-rig` and rerun that plugin's setup skill after updating Foundry, OSS, Develop, or Research. Use `claude plugin uninstall <plugin>@borda-ai-rig` to uninstall, then follow the package's manual cleanup instructions if you also want setup-created files removed.

For Codex:

1. Run `codex plugin marketplace upgrade borda-ai-rig` to refresh a configured Git marketplace snapshot. A configured local or other non-Git marketplace keeps its current snapshot and skips the refresh.
2. Run `codex plugin add <plugin>@borda-ai-rig` to install the refreshed package.

Use `codex plugin remove <plugin>@borda-ai-rig` to remove a plugin. If pre-release Codex Rig shims exist, run `$codex-rig:agent-shims remove` before removing Codex Rig.

## Articles

Background writing on the ideas behind AI-Rig, by its author. More posts: [Medium profile](https://medium.com/@jborovec).

- [Executed, Not Retyped: What 27 Runs Taught Me About Bash Inside Agent Skills](https://levelup.gitconnected.com/executed-not-retyped-what-27-runs-taught-me-about-bash-inside-agent-skills-72f273fdb341) (Level Up Coding, Sep 2026): a model never types a skill's bash block back verbatim, so a shell-specific block can fail silently. Measured on AI-Rig's own Claude Code skills. See [Foundry](cc_foundry.md).
- [From Two Days of EDA to "Solve This Competition": A Kaggle Workflow, Compressed](https://pub.towardsai.net/from-two-days-of-eda-to-solve-this-competition-a-kaggle-workflow-compressed-aa5cea49c416) (Towards AI, Sep 2026): the agent-assisted Kaggle workflow behind the Research plugin's competition skill. See [Research](cc_research.md).
- [One Tool, Two Agents: What It Actually Costs to Support Both](https://medium.com/codex/one-tool-two-agents-what-it-actually-costs-to-support-both-91b5d9be8130) (CodeX, Sep 2026): the structural engine ported to a second agent platform without a fight; the code built around it did not, and that gap is where assumptions broke. See [Codemap-py](codemap-py.md).
- [Reviewed Plugin Code Shouldn't Ask Permission](https://levelup.gitconnected.com/reviewed-plugin-code-shouldnt-ask-permission-aad049906e14) (Level Up Coding, Sep 2026): what building a blueprint-manifest auto-allow taught, the wall that reviewed code keeps hitting, and the provenance fix that clears it. See [Foundry](cc_foundry.md).
- [Peers, Not Rivals: A Two-Way Street Between Claude Code and Codex](https://levelup.gitconnected.com/peers-not-rivals-a-two-way-street-between-claude-code-and-codex-9efcd04e13e4) (Level Up Coding, Sep 2026): a bridge between the two biggest coding harnesses on a local machine, covering transport layers, authentication, and bidirectional workflow sharing. See [bridge_CC-Codex](bridge_cc-codex.md).
- [A Structural Index Pays Off Most Where the Model Is Weakest](https://medium.com/codex/a-structural-index-pays-off-most-where-the-model-is-weakest-4b4bb3349921) (CodeX, Aug 2026): controlled results from a Codex run on a real refactoring benchmark; token savings were large and the quality gain leaned toward weaker models. See [Codemap-py](codemap-py.md).
- [Your Coding Agent Is Flying Blind — And IDEs Fixed This Twenty Years Ago](https://medium.com/codex/your-coding-agent-is-flying-blind-and-ides-fixed-this-twenty-years-ago-4cf3bfaf1999) (CodeX, Aug 2026): terminal agents regressed to grep; what they lost, what it costs per session, and how to give it back with a stdlib-only plugin. See [Codemap-py](codemap-py.md).
- [My Benchmark Lied to Me Twelve Times Before It Told the Truth](https://medium.com/codex/my-benchmark-lied-to-me-twelve-times-before-it-told-the-truth-12a59948b7ef) (CodeX, Aug 2026): what comparing two coding agents fairly taught about the ways an evaluation harness deceives the person who built it. See [Codemap-py](codemap-py.md).
- [Role Cards, Not Agents: A Three-Tier Fallback for Native Codex Plugins](https://medium.com/codex/role-cards-not-agents-a-three-tier-fallback-for-native-codex-plugins-8f647344cefc) (CodeX, Jul 2026): what building Codex Rig taught about native plugin platforms, the assumption that broke on contact and the three-tier design that survived. See [Codex Rig](codex-rig.md).
- [How I Streamlined OSS Maintenance With AI — Guardrails, Speed, and a Shepherd's Touch](https://medium.com/codex/how-i-streamlined-oss-maintenance-with-ai-guardrails-speed-and-a-shepherds-touch-55a955160abc) (CodeX, Jun 2026): specialist agents run triage, review, and release workflows, built on years of Python OSS practice with every output human-gated. See [OSS](cc_oss.md).
- [The Open-Source Shepherd: Why Your Best Work Is Building a Project That Doesn't Need You](https://medium.com/codex/the-open-source-shepherd-why-your-best-work-is-building-a-project-that-doesnt-need-you-bfd0641f5aca) (CodeX, Jun 2026): beyond maintaining an open-source project, grow contributors, share ownership, and build a self-sustaining community. See [OSS](cc_oss.md).

## Contributing

The source of truth lives under `plugins/`, one package per directory.

- A public skill, agent, role, rule, hook, flag, prerequisite, output, or limitation change is incomplete until the owning README and relevant host/site guides agree.
- Keep benchmark-specific task evidence out of product copy.
- Run the owning tests, package checks, Markdown formatter, link checks, and site build before proposing a release.

Whatever you try, start with one plugin and its first command, keep what helps, and change what doesn't. Questions, bug reports, and design proposals are welcome in [GitHub Issues](https://github.com/Borda/AI-Rig/issues).
