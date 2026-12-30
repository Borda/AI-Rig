# Foundry — configuration-maintenance skills

[📖 Foundry README](../README.md)

Reference for the skills that set up, audit, calibrate, manage, distill and create Claude configuration: `/foundry:setup`, `audit`, `calibrate`, `manage`, `distill`, `create`. A good first pair is `setup`, then `audit setup`; the rest can wait until you need them.

| At a glance |  |
| -- | -- |
| Use when | You install, audit, benchmark, edit or distill Claude configuration |
| Covers | `/foundry:setup`, `/foundry:audit`, `/foundry:calibrate`, `/foundry:manage`, `/foundry:distill`, `/foundry:create` |
| Related | [Workflow skills](skills-workflow.md) · [Rules and configuration](rules-and-config.md) |

<a id="-skills-reference"></a>

## 🔧 Skills reference

<a id="foundry-setup"></a>

### `/foundry:setup`

Post-install setup. It merges settings and creates symlinks. Run it once after install and again after any upgrade; it's safe to re-run.

| At a glance |  |
| -- | -- |
| Use when | After install and after any upgrade |
| Invocation | `/foundry:setup` or `/foundry:setup --approve` (non-interactive) |
| Changes | `~/.claude/settings.json` (backed up first), rule symlinks in `~/.claude/rules/` |

```text
/foundry:setup
/foundry:setup --approve      # non-interactive; keeps existing user-owned choices
```

Setup touches your global Claude config, so here is exactly what it does:

- Detects an existing Python 3.10+ runtime (`python` / `py -3` / `python3`); installs no global interpreter shim
- Parses `--approve` case-insensitively as an unquoted standalone token; quoted text stays data and a standalone `--` ends detection.
  - The raw blob follows a literal `--`.
  - Parser or sentinel-read failure stops setup before settings changes.
- Backs up `~/.claude/settings.json` before touching
- Keeps existing user files by default and under `--approve`; explicit replacement writes a backup first.
  - Custom statusLine replacement, bridge enablement and advisorModel promotion have separate gates.
  - Step 12 handles `~/.claude/CLAUDE.md`.
  - Rule linking is repository-optional, and cleanup removes only verified Foundry hook registrations and owned legacy files.
- Merges `statusLine`, `permissions.allow`, `permissions.deny`; `enabledPlugins` bridge enablement and project-pinned `advisorModel` promotion require explicit opt-in and are skipped under `--approve`
- Removes these entries, while preserving all other existing allow and deny entries:
  - The obsolete `Bash(gh api repos/*:*)` allow entry.
  - The `Bash(gh api repos/*)`, `Bash(gh api graphql:*)` and `Bash(gh api search/*)` entries earlier foundry versions shipped (a settings allow applies before the write guard and the read lane, and those globs also matched writes, `--hostname <host>` and `-F key=@file`).
  - The broad `Bash(claude:*)`, `Bash(find:*)`, `Bash(node:*)`, `Bash(sed:*)`, `Bash(eval:*)` and `Bash(xargs:*)` allow entries.
  - The broad `Bash(git remote:*)` entry, which also matched `git remote set-url` and `add`, replaced by the read forms `git remote`, `-v`, `get-url` and `show`; a `git remote` command that changes a remote then prompts unless another allow rule covers it.
  - The unused `Skill(calibrate)` entry and 36 `rtk` mirrors of commands the rewrite hook no longer routes; `Bash(rtk git status:*)` stays. All retired allow entries are listed in `permissions-allow-retired.json`.
  - The retired deny entries (gh writes, local branch/tag deletion; `permissions-deny-retired.json`).
- Merges shipped `env` defaults from `.claude-plugin/env-defaults.json` — currently `CLAUDE_CODE_ENABLE_TODO_TOOLS=1`, without which Claude Code keeps the task tools disabled and every skill that mandates task tracking silently no-ops, and `CLAUDE_CODE_ENABLE_DEPRECATED_ADVISOR=1`, which keeps the deprecated advisor tool after Claude Code turns it off; existing values are never overwritten
- Copies `permissions-guide.md` to `.claude/` at a git repository root (only if absent — preserves project-local edits); skips this copy elsewhere and continues global setup
- Symlinks all `plugins/cc_foundry/rules/*.md` into `~/.claude/rules/` as `foundry-<name>.md`, plus `TEAM_PROTOCOL.md` into `~/.claude/`.
  - On upgrade, auto-replaces stale foundry symlinks.
  - On upgrade, removes rules gone from the current version.
  - On upgrade, migrates pre-namespace unprefixed links it provably owns.
- Removes only verified stale Foundry hook registrations from settings, preserving user hooks; `--approve` keeps an existing block containing user hooks (hooks now register via plugin manifest)

Hooks (`hooks.json`) register automatically when the plugin is enabled. Setup cleans verified stale Foundry registrations from user settings only after its cleanup gate; it preserves user-owned registrations and does not rewrite the plugin manifest.

Codemap integration metadata uses the `codemap-py.integration.v2` managed-block body while retaining the `v1` sentinel format; use `codemap-py integrate audit` for read-only integration evidence.

<a id="foundry-audit"></a>

### `/foundry:audit`

Full-sweep quality audit of the project's `.claude/` config by default, or of all `plugins/*/` agent and skill files with `--local` (plugin source checkout).

| At a glance |  |
| -- | -- |
| Use when | You want a quality sweep of agents, skills, rules and setup |
| Invocation | `/foundry:audit [scope] [flags]` |
| Flags | `--upgrade`, `--adversarial`, `--consolidate`, `--efficiency`, `--measured`, `--keep` |
| Produces | A structured report by severity; fixes only with authorization |

- Installed plugins in `~/.claude/plugins/cache/` are not audited; a default run that finds no `.claude/` agents or skills reports them as `⚠ UNSCANNED` instead of a clean sweep.

- Catches broken cross-references, model-tier mismatches, description overlap, doc staleness.

- Command-rebinding checks keep a complete single-quoted first `grep` pattern as data while still reporting quoted commands, declaration targets, and concatenated operands.

- Reports findings by severity; asks for fix scope only when authorization is missing. Zero findings complete without a fix question; already-authorized fixes continue.

- Bridge checks use the active `CLAUDE_CONFIG_DIR` (default `~/.claude`) and respect project overrides. A registered install missing its manifest, launcher or a required skill (review, implement or advise) reports `stale` and cannot dispatch.

- The optional Codex pre-pass sizes tracked changes together with non-ignored new files in scope. Large reviews partition new files separately because a Git diff against HEAD omits them. Unknown line counts stay visible.

- Out-of-credits stop: when a bridge call fails because the Codex peer is out of credits (the bridge's incident file records fault `quota-exhausted`), the rest of the audit run makes no further bridge call.

  - Later Codex passes are skipped.
  - The fix fast path uses its per-file agent.
  - Challengers run without their Codex cross-check.
  - The report shows `codex-blocked:quota`.
  - A fix-gate or residual-scan challenger whose own Codex cross-check meets the same fault triggers the same stop.
  - Rate limits, capacity errors and verdict text alone keep the usual route.

- Default mode checks declared handoff inputs and outputs within scope.

- Adversarial mode adds deep producer/consumer tracing and independently challenges claims via `foundry:challenger` + Codex.

- Preflight validates configuration without rewriting sources, and Step 3 then Step 4 curators share bounded Opus waves alongside Bash checks and Sonnet docs lookup.

- Combined efficiency runs place their report under `RUN_DIR/efficiency/` and stage rows in `summary.jsonl.efficiency.rec`; Step 5 alone writes the canonical summary.

- Run `--upgrade` as a separate invocation; the report follow-up does not switch the current audit into upgrade mode.

- Upgrade reuses only a completed same-project audit from the last four hours whose sources remain unchanged; otherwise it runs a fresh scoped audit.

- Each proposal snapshots exact pre-edit bytes, records its edited bytes and restores only while those bytes still match; concurrent changes require reconciliation.

**Execution architecture** — animated diagram of fans, joins and gates.

![/foundry:audit execution architecture: fans, joins and gates (animated)](../assets/images/audit-arch.svg)

```text
/foundry:audit                      # full sweep; asks for fix scope only when authorization is missing
/foundry:audit --upgrade            # fetch latest Claude Code docs, apply improvements with A/B testing
/foundry:audit --adversarial        # adversarial review with foundry:challenger + Codex
/foundry:audit --consolidate        # advisory: propose merging narrow same-intent rules; edits nothing, standalone
/foundry:audit --efficiency         # cost/efficiency sweep: model tiers, effort, spawn patterns, token bloat; P1-4 plan + extraction candidates
/foundry:audit --efficiency --measured  # adds measured dollars for inline `model:` pins from this project's transcripts

# Tier 1 — group scopes
/foundry:audit agents               # all agents
/foundry:audit skills               # all skills
/foundry:audit rules                # all rules
/foundry:audit communication        # communication governance files
/foundry:audit setup                # system config: settings.json, hooks, plugin integration
/foundry:audit plugin               # foundry plugin integration checks only
/foundry:audit plugins              # deep audit of all installed plugins

# Tier 2 — plugin name (shorthand for 'plugins <name>')
/foundry:audit oss                  # oss plugin agents + skills only
/foundry:audit foundry              # foundry plugin only (same as 'plugins foundry')
/foundry:audit oss research         # oss + research plugins

# Tier 3 — specific agent or skill name
/foundry:audit shepherd             # single agent
/foundry:audit curator challenger   # two agents
/foundry:audit review resolve       # two skills

# Combine scope + flags
/foundry:audit oss --adversarial           # oss plugin, adversarial review
/foundry:audit agents --adversarial        # all agents, adversarial review

# Preserve key context across session compaction
/foundry:audit --keep "task-123, .reports/audit/2026-07-03T10-00-00Z"
```

> [!WARNING]
>
> `fix` and `upgrade` mutually exclusive — never combine.

`--efficiency` flags model-tier and effort mismatches, unbounded spawn patterns, token bloat, boilerplate duplication, ceremony turns, and text that outweighs its load class.

With `--measured`, the dollar figures come from this project's own transcripts, with a baseline kept in `.notes/efficiency/`. The extraction gate offers EXTRACT / EXTRACT+RECOMMENDED / skip.

> **Behaviour change (0.40.1)**: the dead-model-spec check and Check 21 (skill frontmatter conflicts) were removed, and `--efficiency`'s missing-model check no longer exempts skills declaring `disable-model-invocation: true`.
>
> `disable-model-invocation: true` does not nullify a co-declared `model:` or `context: fork`: it blocks Claude-automatic invocation, subagent preloading, and scheduled dispatch, while a user-typed `/skill-name` still runs and still honours `model:`. The removed checks would have recommended deleting a field that has real effect.
>
> Dropping the exemption widens missing-model detection from 14 to 35 skills, so expect more findings under `--efficiency` than before.

**Sweep checks**, among them:

- README agent/skill tables vs files on disk
- Broken cross-references between agents and skills
- Hardcoded absolute user paths
- Model-tier appropriateness (reasoning vs execution roles)
- Agent description routing overlap (40%+ consecutive step overlap flagged)
- settings.json permissions vs Bash calls in skills
- Hook event names vs documented schema
- Claude Code docs freshness (spawns `foundry:web-explorer` for live docs)
- Plugin integration correctness (codex plugin, foundry plugin)
- File length, heading hierarchy, LLM context minimality
- Config token overhead: total always-loaded config >100 KB, single rules file >10 KB (rules/ loads at session start; agents/skills lazy-loaded)
- Codemap index guards: every file resolving a codemap index path must be MANIFEST-managed, declared in the guard registry with its shape, or call the provider CLI; registry entries whose file no longer holds a guard fail too

Outputs structured report. With fix level: delegates fixes to sub-agents (never edits inline), re-audits modified files to confirm fixes held. Convergence loop up to 5 passes.

<a id="foundry-calibrate"></a>

### `/foundry:calibrate`

Benchmarks agents and skills against synthetic problems with defined ground truth. Primary signal = calibration bias — gap between self-reported confidence and actual recall. Well-calibrated agent reports 0.9 when finds ~90% of issues.

| At a glance |  |
| -- | -- |
| Use when | After any agent description change, or to benchmark agents and skills |
| Invocation | `/foundry:calibrate <scope> [--fast\|--full] [--ab-test] [--apply]` |
| Produces | Results under `.reports/calibrate/<timestamp>/<slug>/`, with a `proposal.md` per slug |

`/foundry:calibrate --local` runs source agent and skill files with their own plugin’s helpers and documents from the same checkout.

Problems are checked before they count.

- A deterministic validator rejects any problem whose answer key the input does not support.
- Every high or extreme problem first goes to a weak solver (Haiku with no domain instructions): one it fully solves is downgraded to medium.
- Reports show the weak-solver recall per tier, so a perfect score on a tier the weak solver also aces reads as "does not discriminate", not as a strong target.
- With `--full`, a domain can add frozen real cases (public issue threads whose outcome a maintainer recorded, cut before the verdict, kept only when a weak solver missed them); they report as `recall_real`, and a domain whose generated problems stay too easy can take its verdict from them (`verdict_tier: real`).
- A domain whose answers follow from a rubric the skill ships, such as vitality scoring, skips the weak solver (it cannot answer without the rubric) and gets hard problems from band edges instead.
- A domain can pin the target's model to the tier the skill itself uses for that step (`solver_model:`), as the `/oss:analyse evolution` adjudication domain does with Sonnet, and can void every answer in a role where the response also names something wrong (`precision_gate: per-role`), so listing every candidate never scores.

When a Codex call fails because the peer is out of credits (the bridge's incident file records fault `quota-exhausted`), the calibration run makes no further Codex call:

- The pipeline records a run-level stop that every later pipeline of the run reads.
- Remaining problems are generated and scored by Claude alone, without one doomed retry per problem.
- The report names `codex-blocked:quota`.
- When the calibrated agent is `foundry:challenger`, a response whose own Codex cross-check met the same fault triggers the same stop, so the next problem's challenger skips Codex.
- A pipeline already waiting on a Codex call when the stop lands pays at most one more call.
- Codex problems generated before a scoring-time stop keep the run labelled dual-source.

With `--ab-test`, each target also runs against a `general-purpose` baseline and gets one verdict, first match wins: `significant`, `marginal`, `baseline-ahead`, `inconclusive` (both arms at ceiling), or `no-lift`. A mixed-sign result (one metric up, the other down) can still be `significant` or `marginal`; the report then describes the negative delta as a trade-off.

**Execution architecture** — animated diagram of fans, joins and gates.

![/foundry:calibrate execution architecture: fans, joins and gates (animated)](../assets/images/calibrate-arch.svg)

```text
/foundry:calibrate all --fast              # quick benchmark across all modes (3 problems each)
/foundry:calibrate all --full              # thorough benchmark (10 problems each)
/foundry:calibrate routing --fast          # routing accuracy only — run after any agent description change
/foundry:calibrate agents --full --ab-test # agents + general-purpose baseline comparison
/foundry:calibrate all --fast --apply      # benchmark, then review the concrete edits and approve before they apply
/foundry:calibrate --apply                 # review the newest saved proposal per target and approve before it applies
/foundry:calibrate foundry:sw-engineer --fast  # single agent (tier 3 by full name)

# Tier 2 — plugin name
/foundry:calibrate oss --fast              # all oss plugin agents + calibratable skills
/foundry:calibrate oss research --fast     # oss + research plugins

# Tier 3 — specific agent or skill (bare name or plugin-prefixed)
/foundry:calibrate curator --fast          # single agent by bare name
/foundry:calibrate curator shepherd        # two agents (default --fast)

# Multiple targets
/foundry:calibrate agents skills --fast    # agents + skills in one run

# Preserve key context across session compaction
/foundry:calibrate --keep "task-456, .reports/calibrate/2026-07-03T10-00-00Z"
```

**Large fan-out gate**:

- Broad scopes (`all`, `agents`, `skills`, `plugins`, `rules`, `<plugin-name>`) always confirm via `AskUserQuestion` before spawning — they expand to dozens of agent/skill/rule pipelines only inside Step 2, so no exact count is known upfront. `routing` and `communication` are one pipeline each and are not gated.
- Narrow scopes (single agent/skill) confirm only when exact spawn count exceeds 50.
- `--apply` no longer bypasses the gate alone; only `--skip-gate` does.

**Thresholds**:

| Metric | Threshold |
| -- | -- |
| Routing accuracy | 90% (hard-problem accuracy: 80%) |
| Recall per agent | 0.70 (below = instruction improvement needed) |
| Calibration bias | within +/-0.15 (beyond = confidence decoupled from quality) |

**Modes**:

| Mode | Covers |
| -- | -- |
| `agents` | all specialist agents |
| `skills` | registered synthetic domains, including `/foundry:audit` and diagnostic-only `/foundry:investigate`; optional domains depend on their owning plugins. `/bridge:*`, `/colab-session:*` and `/jobs-runner:*` skills are tested on saved helper output only: nothing is rented, uploaded or sent to Codex. `/oss:review` is excluded because it requires a live GitHub PR, setup skills because they change the real machine |
| `routing` | orchestrator dispatch accuracy for synthetic task prompts |
| `communication` | team protocol compliance, file-handoff protocol violations |
| `rules` | rule adherence across global + path-scoped rule files |
| `plugins` / `<plugin-name>` | all agents + calibratable skills, one or all plugins |
| `<agent-name>` / `<skill-name>` | single target, bare or plugin-prefixed name |
| `all` | all above |

Results and proposals:

- Results saved to `.reports/calibrate/<timestamp>/<slug>/`, where the slug strips a leading `/` and replaces remaining `:`, `/` and spaces with `-` (`foundry-sw-engineer`, `oss-analyse-vitality`; the communication mode uses `communication`).

- Improvement proposals written to `proposal.md` per slug dir; `--apply` shows the exact edits for approval first and applies only the approved ones, and never trusts a proposal without that review.

- Agents and skills modes use dual-source evaluation: Claude + Codex generate problems and score responses independently, Claude 51% tiebreaker.

Discovery, concurrency and outcome reporting:

- Target discovery uses installed plugin manifests and cache by default; `--local` selects plugin source in the current checkout.
- Pipelines use at most two categories together, four Sonnet coordinators per session (four in one category or two each), with child tier slots reserved before dispatch.
- Missing dependencies, unmeasured trigger fidelity and incomplete outcomes are reported explicitly; unmeasured values stay null rather than becoming scores.
- Edit approval still applies under `--skip-gate`.
- Availability checks distinguish absent plugins from resolver refusals or failures, and disclose each skipped target.
- Every expected target retains a persisted outcome; timeouts keep their reservations until the coordinator and children stop.
- Routing and rules run their children serially within the reserved tier budget.

<a id="foundry-manage"></a>

### `/foundry:manage`

Create, update, or delete agents, skills, and rules; update or delete hooks. Full cross-reference propagation. Keeps README and `settings.json` in sync automatically.

| At a glance |  |
| -- | -- |
| Use when | You create, rename, edit or delete agents, skills, rules or hooks, or change permissions |
| Invocation | `/foundry:manage create\|update\|delete\|add perm\|remove perm ...` |
| Follow-up | `/foundry:calibrate routing --fast` after a create or update that changes the routing surface |

Resolution uses the current project’s `.claude/` configuration by default.

- `--local` supports content updates to plugin-source agents, skills and rules using a quoted directive or spec file; it rejects creation, rename, deletion, hooks and permission operations.
- Hook creation and rename are unsupported; content updates delegate to `foundry:sw-engineer`.
- Hook deletion deregisters only the selected hook before removing its file.
- Permission operations validate the requested rule and distinguish unavailable settings/tools from an absent entry; permission shipping applies only to operations that need it.

**Execution architecture** — animated diagram of fans, joins and gates.

![/foundry:manage execution architecture: fans, joins and gates (animated)](../assets/images/manage-arch.svg)

```text
/foundry:manage create agent security-auditor "Vulnerability scanning specialist for OWASP Top 10 and supply chain threats"
/foundry:manage create skill benchmark "Benchmark orchestrator for measuring performance across commits"
/foundry:manage create rule torch-patterns "PyTorch coding patterns — compile, AMP, distributed"

/foundry:manage update my-agent "add a section on error handling patterns"
/foundry:manage update my-agent new-agent-name        # rename
/foundry:manage update my-agent docs/spec.md          # apply spec file as change directive

/foundry:manage delete old-agent-name

/foundry:manage add perm "Bash(jq:*)" "Parse and filter JSON" "Extract fields from REST API responses"
/foundry:manage remove perm "Bash(jq:*)"
```

- **Create**: fetches latest Claude Code agent/skill frontmatter schema, picks unused color, assigns model tier by role complexity, delegates agent/skill scaffolding to `foundry:sw-engineer`; rules are written inline. Checks overlap with existing agents first.
- **Update**: auto-detects type from disk. Rename writes and verifies the new file before deleting the old one. Content edits delegated to `foundry:curator` (agents/skills) or `foundry:sw-engineer` (hooks). Propagates description changes to cross-references when more than 3 files affected.
- **Delete**: confirms the target and affected references before removal, cleans broken references across `.claude/`, updates README; hooks are deregistered from project settings before their file is removed.
- **Permissions**: `add perm` / `remove perm` update both `settings.json` and `permissions-guide.md` atomically — never one without other; shipping an added permission in the plugin source list requires a separate choice when that list exists.

After a create or update that changes the routing surface: `/foundry:calibrate routing --fast` to confirm routing accuracy unaffected.

<a id="foundry-distill"></a>

### `/foundry:distill`

Extracts patterns from work history + corrections, distills into durable improvements — new agent/skill suggestions, roster quality review, memory pruning, promoting lessons into rules, or analysing external plugins/agentic resources for adoption.

| At a glance |  |
| -- | -- |
| Use when | Monthly, or after any correction burst |
| Modes | Default, `prune`, `memory`, `"external <source>"` |
| Flags | `--project`, `--keep` |

**Execution architecture** — animated diagram of fans, joins and gates.

![/foundry:distill execution architecture: fans, joins and gates (animated)](../assets/images/distill-arch.svg)

```text
/foundry:distill                                     # analyze project patterns, suggest new agents/skills
/foundry:distill prune                               # prune current-project memory files and their MEMORY.md index links
/foundry:distill prune --project                     # interactive picker: select which project(s) to prune
/foundry:distill memory                              # promote current-project patterns into rules/agents/skills
/foundry:distill memory --project                    # interactive picker: select which project(s) to distill from
/foundry:distill "external https://..."              # analyse external plugin/skill/agent resource, produce adoption proposal
/foundry:distill "external ./path/to/plugin"         # same — local path or directory
/foundry:distill "I keep doing X manually"           # use description as context for suggestions
/foundry:distill --keep "task-111"                       # preserve key context across compaction
```

- `--project` triggers an interactive project picker — lists slugs under `~/.claude/projects/*/memory/` with MEMORY.md size in tokens. Select one or more.
- Without `--project`, `prune` and `memory` use only the current project's memory; an absent current entry stops `prune`, while `memory` continues with `.notes/lessons.md` alone rather than selecting another project.
- Both run parallel across selected projects (one agent per project), then consolidate for confirmation.
  - `memory` mode's Review first path approves or skips each proposal.
  - `memory` mode also enriches each project's feedback with project-level context (CLAUDE.md, recent git log, active plans) for better classification.
- **`memory` mode** selects memory files by `type: feedback` frontmatter and includes a legacy `.notes/lessons.md` when present.
  - It also mines the project's recent session transcripts for recurring tool failures that never became a lesson (`bin/mine_transcript_failures.py`: failures grouped by tool and masked error line, with session and retry-run counts).
  - The output is untrusted data and only feeds proposals, which still need confirmation.
  - Clusters by domain, classifies each entry as `→ rule`, `→ agent update`, `→ skill update`, `→ already covered`, or `→ too narrow`, and generates proposals.
  - Before applying, a conflict pre-check greps each target file and flags cross-proposal collisions with ⚠.
  - Each proposal names its concrete target and edits for approval; confirmed changes are snapshotted and applied, followed by a `git diff` review before committing.
  - Pruning evaluates memory bodies, including unlinked files, and updates approved memory files and their MEMORY.md index links together; failed index updates restore only the affected memory snapshot.
- **`external` mode** reads the source (URL, file, directory), extracts its mental model and standout implementation details, and compares against the live local setup.
  - Candidates split into *Align + improve* (maps onto existing agents/skills/rules) and *Differentiated highlights* (novel, larger work).
  - Each is scored and assigned a lane: adopt-as-is / tweak / discuss / skip.
  - When the first group is thin or cumulative edit effort is large, it recommends installing the source as a standalone plugin instead of cherry-picking.
  - Nothing is written until confirmed.
- **Report before every decision** — every mode prints its report in the reply.
  - Before any question about what to apply, port, extract or prune:
    - the report carries a summary, recommendations, the findings table (or list), the challenger or review verdict and the open decisions
    - the question itself repeats the counts, the top recommendation and the report path
    - its menu offers only options that apply, with `Skip` always present
    - its open decisions list everything the mode left unresolved, including anything that timed out
  - The copy saved under `.temp/` or `.reports/` is in addition, never instead.
  - The default mode asks nothing: its report carries the same five parts, with the review verdict stated as `none — default mode runs no reviewer`, and next steps such as `/foundry:manage create` are printed as commands to run.
  - A run that finds nothing to propose prints the same report with its empty parts stated and asks nothing.

After applying: update or reinstall the plugin so the new rule files ship; `/foundry:setup` then only links rules into `~/.claude/rules/` and merges settings.

Executable cleanup is Python-only: `foundry:sw-engineer` extracts logic into `bin/` with narrowly scoped consumer edits, while Markdown instruction design remains with `foundry:curator`.

Run monthly or after any correction burst.

<a id="foundry-create"></a>

### `/foundry:create`

Interactive outline co-creation for developer advocacy content. Collects format, audience profile, four-beat arc, voice/tone via structured questions; detects out-of-scope requests; surfaces editorial conflicts; writes approved outline for `foundry:creator` to execute.

| At a glance |  |
| -- | -- |
| Use when | You want a blog post, slide deck, social thread, talk abstract, lightning talk, animated SVG or short video |
| Invocation | `/foundry:create "<topic>"` or no topic, then the skill asks |
| Produces | `.plans/content/<slug>-outline.md` for `foundry:creator` |

```text
/foundry:create "tracing Python microservices with OpenTelemetry"
/foundry:create "why your CI pipeline is lying to you"
/foundry:create                   # no topic — skill asks interactively
```

- **Supported formats**: blog post, Marp slide deck (conference/meetup talk), social thread (Twitter/LinkedIn), talk abstract (CFP submission), lightning talk (5–10 min), animated SVG (SMIL, plays inside `<img>`), short video (up to 60 s, written as a [HyperFrames](https://github.com/heygen-com/hyperframes) HTML composition).

> [!NOTE]
>
> Short video generation needs Node 22 or newer, npm/npx and network access; see the prerequisites bullet below.

- **Short video prerequisites**: Node 22 or newer, npm/npx and network access to npm/scaffold dependency sources are required; `ffmpeg` is needed later for rendering, so a missing `ffmpeg` only triggers a warning.
  - Choosing generation authorizes downloading/executing the latest package and installing project dependencies; only then does the skill run `npx hyperframes@latest init --skip-skills` with telemetry turned off (`HYPERFRAMES_NO_TELEMETRY=1 DO_NOT_TRACK=1`) to scaffold `.plans/content/<slug>-video/`.
  - It renames the `CLAUDE.md` and `AGENTS.md` that the scaffold copies in to `HYPERFRAMES-*.txt`, so no agent loads them as instructions.
  - `foundry:creator` then writes the scenes into the project and lists the media files you need to copy into `assets/`.
  - Check, preview and render stay user-run, and the skill prints the commands: `npm run check`, `npm run dev` and `npm run render -- --quality delivery --fps <fps> -o <slug>.mp4`. These use the CLI version pinned at scaffold time, run with the same telemetry opt-out, and come with optional `ffmpeg` GIF/WebM conversion.
  - The skill never runs HyperFrames sign-in, skill installs, publish or cloud renders.
  - If you stop before generating, the skill prints subshell-wrapped commands to resume later without redoing the outline.
- **Out-of-scope detection**: refuses FAQs, comparison tables, reference docs at Step 1, redirects to `foundry:doc-scribe`.
  - Pure media processing (download, transcode, trim, transcribe existing media) is redirected to `ffmpeg`, Whisper or `yt-dlp` run directly.
  - Their outputs, such as a transcript of your own talk, can be passed as source paths in the outline `## Constraints`.
  - Remotion is not supported.
- **Editorial conflict detection**: brief implies expert-level topic for beginner audience (or reverse) — skill surfaces mismatch explicitly before writing.
- Writes `.plans/content/<slug>-outline.md`. Hand off to `foundry:creator` after approval: `@foundry:creator`.
- Max 5 `AskUserQuestion` interactions for well-specified brief (format, audience, arc, voice). Skips interactive steps if all choices in initial brief.

See also: [Foundry — Git and GitHub approvals](approvals.md) · [Foundry — how it works](how-it-works.md) · [Foundry — workflow skills](skills-workflow.md) · [Foundry — agents reference](agents.md) · [Foundry — rules and configuration](rules-and-config.md) · [Foundry — troubleshooting](troubleshooting.md) · [Foundry — plugin reference](reference.md)
