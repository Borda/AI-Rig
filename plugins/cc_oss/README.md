# 🌱 oss — Claude Code Plugin

Maintaining an open-source project means switching between triage, review and release work all day. `oss` takes some of that switching cost off you.

It is a workflow plugin for Python/ML open-source projects with four agents (two user-facing, two internal pipeline) and five slash-command skills: issue analysis, parallel code review, PR resolution, release artifacts/readiness, and post-install rule setup.

### At a glance

| Item          | Detail                                                                                                                                                               |
| ------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| What it does  | Five slash-command skills (analyse, review, resolve, release, setup) plus four agents for contributor communication, CI health, and vitality data collection/scoring |
| Runs in       | [![Claude Code](https://img.shields.io/badge/Claude_Code-plugins-D97757)](https://code.claude.com/docs/en/discover-plugins)                                          |
| Who it is for | Python/ML open-source maintainers                                                                                                                                    |
| Requires      | Claude Code, Python 3.10+, and an authenticated GitHub CLI (`gh auth login`) for GitHub-backed workflows                                                             |
| Optional      | `foundry` for the specialized agent roster; `bridge@borda-ai-rig` and `codemap-py` for extra capabilities                                                            |

[Changelog](CHANGELOG.md) records version-by-version changes, including the plugin's earlier directory history.

> [!NOTE]
>
> Works standalone — `foundry` not required. Without it, agent dispatches fall back to `general-purpose` with role descriptions and less specialization. Installing `foundry` unlocks the specialized agent roster.

**Core guarantees**

- Public actions stay maintainer-owned: replies, merges, pushes, tags, and releases are drafted or prepared here, and nothing is posted or published without your approval.
- Review reports carry the full reviewed PR commit SHA and separate source judgment from verification readiness.
- Review → fix loops keep fixing feasible authorized findings, and print the cumulative old/new progress table after each validated round.
  - Completion prompts ask only for a missing decision or authorization.
- Concrete gates for fresh scope, paid execution, sensitive or destructive actions, and remote changes always remain in force.

![oss: four skills in sequence, one maintainer gate on every public action (animated)](assets/images/oss-architecture.svg)

______________________________________________________________________

<a id="oss-install"></a>

## 📦 Install

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install oss@borda-ai-rig
```

After installation:

1. Run `/oss:setup` once to link this plugin's rules into `~/.claude/rules/`; use `/oss:setup --approve` for the non-interactive path.
2. Re-run it after an upgrade.
3. In this repository, `make sync-claude` invokes that setup path for managed installs.

Recommended setup:

```bash
claude plugin install foundry@borda-ai-rig   # specialized agents; optional
```

Requirements:

- `oss` requires Claude Code, Python 3.10+, and an authenticated GitHub CLI (`gh auth login`) for GitHub-backed workflows.
- The plugin can run without `foundry`, but agent calls then use `general-purpose` fallbacks with lower specialization.

> [!IMPORTANT]
>
> On native Windows it needs Claude Code 2.1.340 or newer with `disableWindowsBashCommandSplit` left off: several skill shell blocks are long enough for older releases to cut them short.

**Optional integrations** (unlock extra capabilities inside `oss` skills):

| Plugin                | What it unlocks                                                                                                                                                                        |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `foundry`             | Specialized review and implementation agents instead of `general-purpose` fallbacks                                                                                                    |
| `bridge@borda-ai-rig` | Optional Codex co-review in `/oss:review` and Codex action-item dispatch in `/oss:resolve`; a CodeQL alert a dispatched item links is fetched by the calling session and sent to Codex |
| `codemap-py`          | `rdep_count` in `/oss:review` risk assessment; stale-symbol detection in `/oss:analyse` triage; Open-PR Overlap + Structural Constraints in `/oss:analyse vitality`                    |

All `oss` skills degrade gracefully when optional plugins are absent — reduced capability, not broken commands. Install the optional pieces only if you need them:

```text
/plugin install bridge@borda-ai-rig
/reload-plugins
```

```bash
claude plugin install codemap-py@borda-ai-rig
```

For local-file review, install `develop` and use `/develop:review` (requires `develop` plugin); `/oss:review` is for GitHub pull requests.

> [!NOTE]
>
> Skills always use the `oss:` prefix: `/oss:analyse`, `/oss:review`, `/oss:resolve`, `/oss:release`, and `/oss:setup`.

### Upgrade

```bash
claude plugin install oss@borda-ai-rig
```

### Uninstall

```bash
claude plugin uninstall oss
```

> [!WARNING]
>
> Uninstall leaves the `~/.claude/rules/oss-*.md` symlinks behind (see [/oss:setup](docs/configuration.md#oss-setup)); delete them by hand.

______________________________________________________________________

<a id="-quick-start"></a>

## ⚡ Quick start

The four steps below follow one maintainer day, so each result feeds the next command. Nothing is posted or published for you along the way.

1. Morning: understand what needs attention.

   ```text
   # Morning: understand what needs attention
   /oss:analyse vitality
   ```

   The terminal report starts with a scorecard (sample from [/oss:analyse](docs/analyse.md)):

   ```text
   **Health Score:** 73% 🟢 · 5 healthy · 4 warning · 0 critical · 0 unavailable (⚪)
   **Top Risk:** Axis 3 Contributor health (conf 0.90) — bus factor = 2, one departure stalls merges

   | 4 | Issue & PR health    |  5.0   | 🟡     | stale 18%, close 0.71, review 62%    |
   ```

   A warning axis such as Issue & PR health, together with the report's prioritised triage list, tells you which PRs wait longest. Pick one by its number.

2. Review the PR you picked (here 55) and answer the contributor with inline comments.

   ```text
   # Review the chosen PR and prepare a reply with inline comments
   /oss:review 55 --reply
   ```

   The review writes a ranked report, and `oss:shepherd` drafts the reply to `.temp/output-reply-55-<date>.md`. You then see the full review text and approve it once to post it as a GitHub review with inline comments; without your approval nothing is posted. See [/oss:review](docs/review.md) for the report format.

3. Apply selected review feedback.

   ```text
   # Apply selected review feedback
   /oss:resolve 55 report
   ```

4. Prepare release artifacts.

   ```text
   # Prepare release artifacts
   /oss:release prepare v2.1.0
   ```

A good place to start is the first command: install `oss`, run `/oss:analyse vitality` on one repository, and see whether the scorecard matches your own sense of it. Keep what helps, and change the rest as your project needs.

______________________________________________________________________

**📋 Contents**

- [What is oss?](#-what-is-oss)
- [Why oss?](#-why-oss)
- [Install](#oss-install)
- [Quick start](#-quick-start)
- [Documentation](#-documentation)
- [Related articles](#-related-articles)
- [Contributing / feedback](#contributing--feedback)

______________________________________________________________________

<a id="-what-is-oss"></a>

## 🤔 What is oss?

`oss` is a Claude Code plugin (a bundle of slash commands and helper agents) for Python/ML open-source maintainers. Five slash-command skills — analyse, review, resolve, release, and setup — plus four agents for contributor communication, CI health, and vitality data collection/scoring.

It covers recurring maintainer work:

- Triaging GitHub threads.
- Multi-perspective PR review.
- Organizing review feedback into fixes.
- Preparing release artifacts with readiness checks.

______________________________________________________________________

<a id="-why-oss"></a>

## 🎯 Why oss?

Maintaining OSS pulls you three ways: review code carefully to catch regressions, respond to contributors quickly to keep them engaged, and ship releases users can upgrade to with confidence. Each switch costs context, and `oss` is aimed at that cost:

- **Less review context switching.** `/oss:review` classifies the PR, runs relevant review dimensions in parallel, and writes a ranked report.
  - The default fan-out is capped at four scope-selected dimensions; `--full` runs every dimension selected by scope.
  - An optional Codex integration can add a co-review, and missing optional agents fall back gracefully.
- **Contributors get feedback on the lines it is about.** The `--reply` flag drafts a welcoming review in project voice, citing project conventions, with each finding as an inline comment.
  - You read the full text and approve it before it is posted.
- **Review feedback becomes traceable action items.** `/oss:resolve` reads live PR comments, a saved review report, or both.
  - It deduplicates sources and resolves conflicts semantically.
  - It implements selected items with `[resolve No.N]` attribution, using isolated worktrees for specialist batches.
- **Release communication stays grounded in the diff.** `/oss:release` classifies changes, checks documentation/version consistency, writes release notes and optional changelog/summary/migration artifacts, credits human and automated contributors distinctly, and audits readiness.
  - It does not edit package versions, create tags, or publish packages.
- **Triage with structure.** `/oss:analyse vitality` produces a repo vitality scorecard with duplicate issue clustering and stale-PR detection.
  - A specific thread becomes a structured summary with next actions.

**Contributor credits**

- Credits combine Git authors/coauthors with verified in-range PR authors, including PR-only authors lost from squash metadata.
- Identity reconciliation uses verified login/email links, never name similarity.
- Missing PR identity or range evidence remains a coverage warning.
- Bots share one automated-contributions line.

______________________________________________________________________

<a id="-documentation"></a>

## 📚 Documentation

Detail lives in `docs/` beside the plugin, so it ships with the install and is published on the documentation site.

| Page                                             | Covers                                                            |
| ------------------------------------------------ | ----------------------------------------------------------------- |
| [/oss:analyse](docs/analyse.md)                  | Issue, PR and discussion triage, repository vitality, fix lineage |
| [/oss:review](docs/review.md)                    | Multi-agent PR review, acceptance gates, contributor replies      |
| [/oss:resolve](docs/resolve.md)                  | Resolving review feedback, checkpoints, tests, guarded push       |
| [/oss:release](docs/release.md)                  | Release notes, changelog, migration guide, readiness audit, demo  |
| [agents reference](docs/agents.md)               | The four oss agents and their roles                               |
| [setup and configuration](docs/configuration.md) | `/oss:setup`, configuration, bin helpers                          |
| [troubleshooting](docs/troubleshooting.md)       | Symptoms, causes and fixes                                        |

<a id="skills"></a>

### Skills

| Skill          | Purpose                                                              | Reference                               |
| -------------- | -------------------------------------------------------------------- | --------------------------------------- |
| `/oss:analyse` | Triage issues, PRs and discussions; repository vitality; fix lineage | [docs](docs/analyse.md#oss-analyse)     |
| `/oss:review`  | Multi-agent PR review with evidence and acceptance gates             | [docs](docs/review.md#oss-review)       |
| `/oss:resolve` | Apply review feedback to a PR with checkpoints and a guarded push    | [docs](docs/resolve.md#oss-resolve)     |
| `/oss:release` | Release notes, changelog, migration guide and readiness audit        | [docs](docs/release.md#oss-release)     |
| `/oss:setup`   | Post-install setup: rules, permissions                               | [docs](docs/configuration.md#oss-setup) |

<a id="agents"></a>

### Agents

| Agent                                        | Model  | Purpose                                                                                                 |
| -------------------------------------------- | ------ | ------------------------------------------------------------------------------------------------------- |
| [`oss:shepherd`](agents/shepherd.md)         | sonnet | Contributor reply drafts, triage recommendations, release coordination; triage reports → `/oss:analyse` |
| [`oss:cicd-steward`](agents/cicd-steward.md) | sonnet | GitHub Actions health: CI failures, build times, caching, SHA pinning, flaky tests                      |
| [`oss:gh-scraper`](agents/gh-scraper.md)     | haiku  | Internal: fetches raw GitHub data for `/oss:analyse vitality`                                           |
| [`oss:repo-warden`](agents/repo-warden.md)   | haiku  | Internal: scores vitality axis groups from the scraped data                                             |

______________________________________________________________________

<a id="-related-articles"></a>

## 📝 Related articles

- [How I Streamlined OSS Maintenance With AI — Guardrails, Speed, and a Shepherd's Touch](https://medium.com/codex/how-i-streamlined-oss-maintenance-with-ai-guardrails-speed-and-a-shepherds-touch-55a955160abc) (CodeX, Jun 2026): specialist agents for triage, review, and release, with every output human-gated.
- [The Open-Source Shepherd: Why Your Best Work Is Building a Project That Doesn't Need You](https://medium.com/codex/the-open-source-shepherd-why-your-best-work-is-building-a-project-that-doesnt-need-you-bfd0641f5aca) (CodeX, Jun 2026): growing contributors and shared ownership in open-source projects.

<a id="contributing--feedback"></a>

## 🙏 Contributing / feedback

`oss` is part of the Borda-AI-Rig plugin suite. Contribute or report issues:

- **Bugs and feature requests:** open an issue in the Borda-AI-Rig repository
- **Plugin authoring rules:** see `plugins/CLAUDE.md` — file layout, naming conventions, cross-plugin references, README sync requirements, versioning policy
- **Voice and tone:** all contributor-facing text follows the same principles as `oss:shepherd` — welcoming, specific, treats contributors as partners

Contributing or want internals? See [DEVELOPMENT.md](DEVELOPMENT.md).

> [!IMPORTANT]
>
> Editing `oss` skills or agents → update this README before commit (changed trigger, scope, NOT-for, or hook behaviour; added/removed agent or skill). Unsynced change = incomplete.
