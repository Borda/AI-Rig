# 🏭 foundry — Claude Code Plugin

Foundry keeps Claude Code organized on Python/ML OSS projects. It brings 10 specialist agents, 11 skills, event-driven hooks, and repeatable audit and calibration workflows.

[Changelog](CHANGELOG.md) records version-by-version changes, including the plugin's earlier directory history.

| At a glance   | Detail                                                                                                                      |
| ------------- | --------------------------------------------------------------------------------------------------------------------------- |
| What it does  | Gives Claude Code 10 specialist agents, 11 skills, event-driven hooks, and repeatable audit and calibration workflows.      |
| Runs in       | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins) |
| Who it is for | Maintainers of Python/ML OSS projects who want explicit role boundaries and corrections that survive between sessions.      |
| Requires      | Claude Code with plugin support, Python 3.10+, `jq` and Node.js; see [Install](#-install).                                  |
| Install       | `claude plugin install foundry@borda-ai-rig`, then run `/foundry:setup` once.                                               |

Contributing or want internals? See [DEVELOPMENT.md](DEVELOPMENT.md).

> Optional integrations: `/oss:review` and `/oss:release` add release/review workflows (requires the `oss` plugin); `/develop:feature` and `/develop:fix` add implementation workflows (requires the `develop` plugin); `/research:run` and `/research:topic` add ML research workflows (requires the `research` plugin).

![foundry at a glance: roles, rules and hooks go in; audits, calibration and distilled lessons feed back (animated)](assets/images/foundry-architecture.svg)

______________________________________________________________________

<details markdown="1">
<summary><strong>📋 Contents</strong></summary>

- [What is foundry?](#-what-is-foundry)
- [Why foundry?](#-why-foundry)
- [Install](#-install)
- [Quick start](#-quick-start)
- [Current boundaries](#-current-boundaries)
- [Documentation](#-documentation)
- [Upgrade](#upgrade)
- [Uninstall](#uninstall)
- [Contributing / feedback](#-contributing--feedback)

</details>

______________________________________________________________________

<a id="-what-is-foundry"></a>

## 🤔 What is foundry?

foundry is the configuration and workflow layer for Claude Code on Python/ML OSS projects. It gives Claude Code ten specialist agents, eleven namespaced skills, rules, and event-driven hooks for routing work, checking configuration, measuring instruction quality, and recording lessons for review.

The problem it solves is workflow drift: a generalist session can mix architecture, implementation, tests, docs, and tooling without clear ownership, while corrections disappear between sessions. Foundry gives you explicit role boundaries, repeatable audits and calibration runs, and project-local state for the parts it supports. It does not replace application-code, release, or ML-research plugins.

<a id="-why-foundry"></a>

## 🎯 Why foundry?

**Without**: one model handles architecture, implementation, docs, linting, testing, performance — no boundary enforcement. Corrections evaporate per session. No way to know if agent accuracy drifted.

**With**:

- `/foundry:audit` catches config drift before it becomes debugging session
- `/foundry:calibrate` measures recall vs stated confidence — know exactly where agents fall short
- `/foundry:manage` creates, renames, deletes agents with full cross-reference propagation, one command
- `/foundry:brainstorm` turns vague idea into approved spec before any code written
- `/foundry:distill` converts accumulated corrections into durable rules + agent instruction updates
- Hooks keep lint, task tracking, teammate quality gates, and report checks running around Claude tool events (including Write/Edit operations)

Reach for `/foundry:audit` when you want structural checks, `/foundry:calibrate` for measured routing and agent behavior, and `/foundry:distill` to turn recurring corrections into proposed instruction updates.

<a id="-install"></a>

## 📦 Install

**Prerequisites**:

- Claude Code with plugin support
- Python 3.10+; `git` is needed only for setup's project-local permissions guide copy
- `jq` on PATH for audit/manage JSON work (setup uses Python only)
- Node.js for the plugin's hooks

Each hook runs `node` from PATH, then `/opt/homebrew/bin/node` or `/usr/local/bin/node`. When none exists, the hooks skip without blocking, and one `SessionStart` check reports once per session that they are inactive.

The plugin's `bin/python` and native Windows `bin/python.cmd` preserve the shipped `python` command and probe candidate runtimes for Python 3.10+ before executing the workload once. Plugin `bin/` follows system directories on PATH, so an eligible system `python` takes precedence; missing eligible runtimes produce a clear diagnostic.

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install foundry@borda-ai-rig
```

Companion plugins for full workflow suite:

```bash
claude plugin install oss@borda-ai-rig
claude plugin install develop@borda-ai-rig
claude plugin install research@borda-ai-rig
```

Setup is what wires foundry's rules and settings into your Claude Code config, so it's worth running right after install. **One-time setup** — run inside Claude Code after install, from any directory (the project repository root for the project-local permissions guide copy):

```text
/foundry:setup
```

Setup, in short:

- merges `statusLine`, `permissions.allow`, `permissions.deny` and the shipped `env` defaults into `~/.claude/settings.json`; enabling an installed bridge or promoting a project-pinned `advisorModel` requires explicit opt-in
- removes retired allow and deny entries (details under [`/foundry:setup`](docs/skills-maintenance.md#foundry-setup)), preserving every other existing entry
- symlinks all rule files into `~/.claude/rules/` as `foundry-<name>.md`, and `TEAM_PROTOCOL.md` into `~/.claude/`
- reports added and retired allow/deny counts, retained conflicts and actual timestamped backup paths in its summary
- is idempotent — safe to re-run, so run it again if something looks off

**After any plugin upgrade**, re-run `/foundry:setup` — auto-replaces stale foundry symlinks, removes rules gone from new version. No prompt for old-version symlinks.

<a id="-quick-start"></a>

## ⚡ Quick start

These steps check that the install works and show how well routing behaves. Run setup once, then check the installation from the project repository root:

```text
/foundry:setup
```

The first useful workflow is:

```text
/foundry:audit setup
```

It produces a structured report of system config checks (hooks, `settings.json`, `permissions-guide.md`, `MEMORY.md`, configuration README files, plugin integration, and symlinks). Treat any critical findings as blockers and resolve the report's suggested next action.

Follow with:

```text
/foundry:calibrate routing --fast
```

Quick routing benchmark — measures whether Claude Code dispatches synthetic tasks to the right agent.

- The roster includes the `general-purpose` fallback, and the report counts specialist misses (fallback picked where a specialist applied) and over-routing separately.
- The calibration threshold is 90%; use the measured result to identify routing gaps rather than treating it as a guarantee. Details are in the [calibrate docs](docs/skills-maintenance.md#foundry-calibrate).

A good way to start small: install foundry, run `/foundry:setup` and `/foundry:audit setup`, and keep what helps. Add the companion plugins or adjust the agents and rules when your project asks for it.

<a id="-current-boundaries"></a>

## 🧭 Current boundaries

- Foundry manages Claude Code configuration and workflow guidance; it does not implement application code or provide release-management and ML-research workflows. For those workflows, install `develop` (requires the `develop` plugin), `oss` (requires the `oss` plugin), or `research` (requires the `research` plugin).
- Calibration uses synthetic problems with quasi-ground-truth. It is an instruction-quality signal, not a production benchmark or guarantee of agent correctness.
- Hooks are event-driven and depend on Claude Code loading the enabled plugin plus Node.js. Most report or nudge; selected guards intentionally gate unsafe pushes, direct agent self-grants of an approval record, or incomplete follow-up prompts.
- Setup intentionally leaves some state behind on uninstall: merged settings, `foundry-*.md` rule links, `TEAM_PROTOCOL.md`, and any `~/.claude/CLAUDE.md` or `~/.claude/CLAUDE.src.md` setup wrote need manual review or removal; see [Uninstall](#uninstall).
- Profile cost output is best-effort and uses public list rates, not an account billing statement; when transcripts are unavailable, the clock report can still run without the cost section.

These are current boundaries of the shipped plugin, not promises about future support.

<a id="-documentation"></a>

## 📚 Documentation

The README stays short on purpose. Detail lives in `docs/` beside the plugin, so it ships with the install and is published on the documentation site.

| Page                                                | Covers                                                                    |
| --------------------------------------------------- | ------------------------------------------------------------------------- |
| [Approvals](docs/approvals.md)                      | Local Git operations, pushes and GitHub writes through `gh`               |
| [How foundry works](docs/how-it-works.md)           | Review and challenge loops, planning, codemap and QA, agent relationships |
| [Maintenance skills](docs/skills-maintenance.md)    | `setup`, `audit`, `calibrate`, `manage`, `distill`, `create`              |
| [Workflow skills](docs/skills-workflow.md)          | `brainstorm`, `investigate`, `profile`, `session`, `humanizer`            |
| [Agents](docs/agents.md)                            | One card per specialist agent                                             |
| [Rules and configuration](docs/rules-and-config.md) | Installed rules, merged `settings.json` keys, flags, environment          |
| [Troubleshooting](docs/troubleshooting.md)          | Symptoms, causes and fixes                                                |
| [Reference](docs/reference.md)                      | Plugin structure, bin helpers, audit log, development and testing         |

<a id="skills"></a>

### Skills

| Skill                  | Purpose                                                                                                   | Reference                                            |
| ---------------------- | --------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| `/foundry:setup`       | Post-install setup: merges settings, links rules; run once and after upgrades                             | [docs](docs/skills-maintenance.md#foundry-setup)     |
| `/foundry:audit`       | Full-sweep quality audit of `.claude/` config: cross-references, permissions, model tiers, docs freshness | [docs](docs/skills-maintenance.md#foundry-audit)     |
| `/foundry:calibrate`   | Measures agent and skill recall and confidence calibration on synthetic problems                          | [docs](docs/skills-maintenance.md#foundry-calibrate) |
| `/foundry:manage`      | Creates, updates and deletes agents, skills and rules with cross-reference propagation                    | [docs](docs/skills-maintenance.md#foundry-manage)    |
| `/foundry:distill`     | Turns accumulated lessons and work history into rules and agent updates                                   | [docs](docs/skills-maintenance.md#foundry-distill)   |
| `/foundry:create`      | Co-creates outlines for developer-advocacy content: posts, slides, threads                                | [docs](docs/skills-maintenance.md#foundry-create)    |
| `/foundry:brainstorm`  | Turns a fuzzy idea into an approved tree document before any code                                         | [docs](docs/skills-workflow.md#foundry-brainstorm)   |
| `/foundry:investigate` | Diagnoses unknown failures: environment, CI vs local, hooks                                               | [docs](docs/skills-workflow.md#foundry-investigate)  |
| `/foundry:profile`     | Session clock-time and token/cost analyzer                                                                | [docs](docs/skills-workflow.md#foundry-profile)      |
| `/foundry:session`     | Handover, status, park and sweep for session state across context resets                                  | [docs](docs/skills-workflow.md#foundry-session)      |
| `/foundry:humanizer`   | Strips AI-writing tells from prose meant for humans                                                       | [docs](docs/skills-workflow.md#foundry-humanizer)    |

<a id="agents"></a>

### Agents

All ten agents are available by full plugin-prefixed name. In spawn directives and `subagent_type` values, always use the full prefix (`foundry:sw-engineer`, not `sw-engineer`).

| Agent                                                        | Model    | Purpose                                                          |
| ------------------------------------------------------------ | -------- | ---------------------------------------------------------------- |
| [`foundry:sw-engineer`](agents/sw-engineer.md)               | `opus`   | Senior engineer: implements, fixes and refactors Python          |
| [`foundry:solution-architect`](agents/solution-architect.md) | `opus`   | System design: ADRs, API contracts, migration plans              |
| [`foundry:qa-specialist`](agents/qa-specialist.md)           | `sonnet` | Writes and reviews pytest tests; OWASP review for auth/PII scope |
| [`foundry:linting-expert`](agents/linting-expert.md)         | `sonnet` | ruff, mypy, pre-commit; final code sanitization                  |
| [`foundry:perf-optimizer`](agents/perf-optimizer.md)         | `opus`   | Profile-first CPU/GPU/memory/I/O optimization                    |
| [`foundry:doc-scribe`](agents/doc-scribe.md)                 | `sonnet` | Docstrings, API references, README content                       |
| [`foundry:web-explorer`](agents/web-explorer.md)             | `sonnet` | Fetches live docs, changelogs and version info                   |
| [`foundry:curator`](agents/curator.md)                       | `opus`   | Audits agent, skill and rule config files                        |
| [`foundry:challenger`](agents/challenger.md)                 | `opus`   | Read-only adversarial review of plans and code                   |
| [`foundry:creator`](agents/creator.md)                       | `sonnet` | Blog posts, slide decks, threads from an approved outline        |

<a id="upgrade"></a>

## 🔄 Upgrade

```bash
claude plugin install foundry@borda-ai-rig
```

Then, inside Claude Code:

```text
/foundry:setup
```

Re-run `/foundry:setup` after upgrade required — symlinks point to versioned cache path, go stale after reinstall.

<a id="uninstall"></a>

## 🗑️ Uninstall

```bash
claude plugin uninstall foundry
```

Claude Code runs no cleanup hook on uninstall, so nothing `/foundry:setup` created is removed by `claude plugin uninstall` or by `make clear-all`. Remove by hand:

- Settings keys merged into `~/.claude/settings.json` (`statusLine`, `permissions.allow`, `permissions.deny`, `enabledPlugins`, `advisorModel`, `env`), if desired.
- The `~/.claude/rules/foundry-*.md` symlinks and `~/.claude/TEAM_PROTOCOL.md`, which dangle once the plugin cache version is gone.
- `~/.claude/CLAUDE.md` and `~/.claude/CLAUDE.src.md`, if setup wrote them. A shipped `CLAUDE.md` stays active, so review it first: it may be your own file or hold your edits, and `CLAUDE.md.bak-<timestamp>` is the version that setup replaced.

## 📝 Related articles

- [Executed, Not Retyped: What 27 Runs Taught Me About Bash Inside Agent Skills](https://levelup.gitconnected.com/executed-not-retyped-what-27-runs-taught-me-about-bash-inside-agent-skills-72f273fdb341) (Level Up Coding, Sep 2026): why a model's retyped bash block can differ from the skill's original, measured on AI-Rig's own skills.
- [Reviewed Plugin Code Shouldn't Ask Permission](https://levelup.gitconnected.com/reviewed-plugin-code-shouldnt-ask-permission-aad049906e14) (Level Up Coding, Sep 2026): the blueprint-manifest auto-allow and the provenance fix for reviewed plugin code.

<a id="-contributing--feedback"></a>

## 🙏 Contributing / feedback

foundry is part of the Borda-AI-Rig repository, and ideas and bug reports are welcome:

1. Run `/foundry:brainstorm "your idea"` to develop idea before filing
2. File issue on repository — include output of `/foundry:audit setup` + Claude Code version
3. Plugin updates reach users via `claude plugin install foundry@borda-ai-rig` (update or reinstall); `/foundry:setup` afterwards only links rules and merges settings

New agent or skill: use `/foundry:manage create` — handles scaffolding and README sync automatically.

The shipped review and evidence rules, in brief:

- Factual, causal and completion claims need cited proof; real-case acceptance comes before mocks.
- Review outcomes follow the concrete impact of the final findings, not counts, CI status or votes.
- `bridge:implement` needs a complete brief, and the parent reads the full diff and runs the proof before committing.

Full policy: [rules and configuration](docs/rules-and-config.md#review-and-evidence-policy).
