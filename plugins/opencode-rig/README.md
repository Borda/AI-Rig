# opencode-rig

Current version: `0.21.4`

Evidence-first delivery workflows for [OpenCode](https://opencode.ai): frozen plans, recorded gates, independent review, adversarial convergence, and Git guardrails that keep publication human-owned.

I built `opencode-rig` so an agent's "done" comes with proof you can check, and so publishing stays your call.

It is a TypeScript plugin with no Python runtime. It is packaged for npm (not yet published; see Install), registers one small set of tools and skills, and writes every run to an auditable artifact directory. A run cannot report `completed` without the evidence its workflow requires.

## What it does

Here is what you get once it's installed:

- Binds each run to the exact bytes it reviewed or changed, and refuses completion after source drift.
- Runs only gates the project already configures, recording the real exit code, duration, output digests, and a truncated tail.
- Requires a named independent reviewer before review, remediation, and challenge runs can complete.
- Keeps review findings, remediation buckets, and the challenge ledger as validated artifacts with reconciliation counts.
- Escalates remote mutations, destructive operations, and unreviewed commits to `ask` without ever downgrading a configured `ask` to `allow`.
- Dispatches bounded specialists through native subagents when they are installed, with an inline child-session fallback when they are not.

### Plugin architecture

**Plugin architecture** — animated diagram of the two-domain permission hook, the guarded safety floor, the workflows, the role agents, bounded dispatch and the evidence gates.

![opencode-rig architecture: proven work, the two-domain permission hook, the guarded safety floor, roles and evidence gates (animated)](assets/images/opencode-rig-architecture.svg)

## At a glance

| Item         | Detail                                                                       |
| ------------ | ---------------------------------------------------------------------------- |
| Runtime      | OpenCode `2.1.0` or newer, Node.js `20` or newer, Git                        |
| Shape        | 11 workflow skills, 12 tools, 8 role agents, one permission hook             |
| Evidence     | Every run writes `.opencode-rig/runs/<skill>/<run-id>/` and ends fail-closed |
| Publication  | Nothing here pushes, tags or publishes; that stays with you                  |
| Not included | A sandbox: the shell guard is a speed bump, not a security boundary          |

## Requirements

- OpenCode `2.1.0` or newer. The plugin is developed and checked against the `2.2.0` host recorded in `rig.json`. The `@opencode/plugin` SDK dependency range is `^2.1.4` in `package.json`.
- Node.js `20` or newer.
- Git for scope evidence and the optional local commit grant.

## Install

A good first step is to install the plugin and run `init`, which sets up the role agents and permission rules. Once an npm release is published, install it by version:

```bash
opencode plugin add opencode-rig@<version>
npx opencode-rig@<version> init
```

No release is published yet: the registry returned 404 for `opencode-rig` on 2026-12-19. Until one appears, install straight from this repository:

```bash
opencode plugin add 'github:Borda/AI-Rig#main::path:plugins/opencode-rig'
node plugins/opencode-rig/bin/opencode-rig.mjs init   # or the path inside your clone
```

`init` writes the eight `rig-*` role agents and merges the shipped permission rules into your OpenCode configuration, so push, hard reset, clean, and rebase stop for an explicit answer while routine inspection keeps running.

`opencode-rig setup` is the recommended command and also writes the global instructions block.

[Install and CLI](docs/install-and-cli.md) lists every command, flag and destination file, plus upgrade and removal.

Runs write their evidence under `.opencode-rig/`, so keep that directory out of version control in projects that use the plugin:

```bash
printf '\n.opencode-rig/\n' >> .gitignore
```

## Workflows

Each workflow is a slash command with a matching skill. Run the command, or load the skill by name. If you're unsure where to begin, `/rig-health` is a gentle first run, and `/code-review` on a small change shows how the evidence works.

| Command            | Skill             | Use it for                                                                | Completion evidence                                                                     |
| ------------------ | ----------------- | ------------------------------------------------------------------------- | --------------------------------------------------------------------------------------- |
| `/rig-plan`        | `rig-plan`        | Multi-file or ambiguous changes that need a frozen plan                   | Bound plan digest, task tree, and challenged rounds                                     |
| `/rig-investigate` | `rig-investigate` | Bugs, CI failures, and unexplained behavior before a fix                  | Reproduction, root cause, eliminated hypotheses                                         |
| `/rig-research`    | `rig-research`    | Source-backed answers before a design, dependency, or evaluation decision | Labeled claims, implementation fit, contradictions, independent source check            |
| `/rig-implement`   | `rig-implement`   | Executing a reviewed frozen plan or a trivial change with a mini-plan     | Passing gates, leaf checks, resolved challenge findings, converged loop, commit handoff |
| `/code-review`     | `code-review`     | Reviewing a working tree, commit, or path                                 | Validated findings artifact with mandatory `correctness` axis and reviewer identity     |
| `/code-remediate`  | `code-remediate`  | Closing findings from a review                                            | Every finding in a terminal bucket plus re-review                                       |
| `/rig-challenge`   | `rig-challenge`   | Risky or security-sensitive changes                                       | Converged loop with no security or critical residue                                     |
| `/rig-optimize`    | `rig-optimize`    | A concrete performance target with a configured benchmark gate            | Baseline spread, kept rounds, correctness gates                                         |
| `/rig-distill`     | `rig-distill`     | Repeated friction across runs, instructions, or an external inventory     | Counted patterns, consolidation and prune proposals, accepted asset proposals           |
| `/rig-release`     | `rig-release`     | Release readiness before a human publishes                                | Last-release-tag baseline (HEAD only for a first release), gates, package list, drafts  |
| `/rig-health`      | `rig-health`      | A workflow or tool is missing or failing                                  | Pass/warn/fail report with remediation commands                                         |

Every workflow follows the same envelope: classify the request, collect authoritative source, act in small batches, verify with configured checks, finalize the run, then report limits honestly. [Workflows](docs/workflows.md) covers the envelope, the adversarial loop and what a code review reports.

## Agents

`opencode-rig init` installs eight subagents. Only the builder and the creator may write, and none may create further subagents.

| Agent              | Role                                                                                               |
| ------------------ | -------------------------------------------------------------------------------------------------- |
| `rig-investigator` | Reproduces failures and narrows them to an evidence-backed cause.                                  |
| `rig-builder`      | Executes a bounded change with focused tests.                                                      |
| `rig-creator`      | Writes articles, user docs, decks, threads, animated SVGs, and short-video source from an outline. |
| `rig-auditor`      | Reviews assigned axes and returns structured findings.                                             |
| `rig-challenger`   | Tries to falsify a change and re-assesses earlier findings.                                        |
| `rig-verifier`     | Checks whether a fix actually closes its finding.                                                  |
| `rig-researcher`   | Grades research claims against their sources and method.                                           |
| `rig-optimizer`    | Recomputes benchmark deltas, checks methodology, and proposes experiments.                         |

Without installed agents, `rig_dispatch` provides the same role cards through a child session. [Delegation and agents](docs/delegation-and-agents.md) has the dispatch rules and cheap-model routing.

## Documentation

The detail lives on these pages, so the README stays a landing page:

| Page                                                     | Read it for                                                                      |
| -------------------------------------------------------- | -------------------------------------------------------------------------------- |
| [Install and CLI](docs/install-and-cli.md)               | Install paths, what `setup` writes, every CLI command, upgrade and removal       |
| [Workflows](docs/workflows.md)                           | The run envelope, adversarial convergence, code review ranges, remediation       |
| [Tools](docs/tools.md)                                   | The twelve tools, a findings example, declared scripts                           |
| [Delegation and agents](docs/delegation-and-agents.md)   | Cheap-model routing, the acceptance envelope, the eight role agents              |
| [Configuration](docs/configuration.md)                   | Every plugin option with its default                                             |
| [Evidence and artifacts](docs/evidence-and-artifacts.md) | Run layout, fail-closed finalization, findings buckets, refresh, release gating  |
| [Git guardrails](docs/git-guardrails.md)                 | The permission hook, Git grant, inspection and designed-write allows, forked PRs |
| [Guardrail limits](docs/guardrail-limits.md)             | What the shell guard does not promise, limits by design, open gaps               |
| [Design boundaries](docs/design-boundaries.md)           | What the plugin deliberately does not do                                         |

Reference documents that ship with the package:

- [Evidence rules](src/resources/references/evidence.md)
- [Commit handoff](src/resources/references/commit-handoff.md)
- [Commit attribution](src/resources/references/commit-rules.md)
- [Worktree placement](src/resources/references/worktree-rules.md)
- [Convergence](src/resources/references/convergence.md)
- [Permission reference](src/resources/permissions-guide.md)
- [Changelog](CHANGELOG.md)

## Development

Start small, then adapt it. Install the plugin, run one workflow, and keep the defaults that help. Change the options that don't fit your project. To work on the plugin itself:

```bash
npm install
npm run check
```

`npm run check` runs the typecheck, the Vitest suite, the version-source check, and the tarball content check. Focused runs:

```bash
npx vitest run tests/unit/guardrails/guardrails.test.ts
node scripts/sync_version.mjs --check
node scripts/pack_check.mjs
```

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
