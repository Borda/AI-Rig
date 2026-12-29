# Foundry — agents reference

[📖 Foundry README](../README.md)

The ten specialist agents: purpose, model tier, tools and when to use each. Think of them as a small team where every role has its own lane, which is why each card ends with a NOT-for list.

| At a glance |  |
| -- | -- |
| Use when | You need an agent's role, model tier, trigger or NOT-for list |
| Covers | One card per agent, from `foundry:sw-engineer` to `foundry:creator` |
| Related | [Agent summary table](../README.md#agents) · [How it works](how-it-works.md) |

<a id="-agents-reference"></a>

## 🤖 Agents reference

> [!IMPORTANT]
>
> All ten agents available by full plugin-prefixed name. In spawn directives and `subagent_type` values, always use full prefix (`foundry:sw-engineer`, not `sw-engineer`).

The agent table lives in the [README](../README.md#agents); each card below expands one row.

Details per agent follow.

<a id="foundry-sw-engineer"></a>

### foundry:sw-engineer

|  |  |
| -- | -- |
| **Role** | senior software engineer — writing/refactoring Python. |
| **Use for** | implementing features, fixing bugs, TDD/test-first, SOLID, type safety, production-quality Python for OSS libraries. |
| **Model** | `opus` |
| **Auto-invokes when** | user asks to implement, build, write, modify, fix code across 3+ files; phrases: "implement", "build", "write the code for", "add feature", "fix this bug". |

**Not for**:

- docstrings (`foundry:doc-scribe`), ruff/mypy config (`foundry:linting-expert`)
- system design (`foundry:solution-architect`), test quality analysis (`foundry:qa-specialist`), perf profiling (`foundry:perf-optimizer`)
- ML paper implementations (`research:scientist`), `.claude/` config edits (`foundry:curator`)
- CI/CD pipeline config — GitHub Actions and CI YAML (`oss:cicd-steward` — requires `oss` plugin); pre-commit hook configuration belongs to `foundry:linting-expert`
- read-only third-party release impact questions without a fix request (general-purpose)

Scope notes:

- Bug-finding reviews remain in scope and leave source, tests, configuration and the index unchanged.
- Compatibility review of the project's own public API belongs to `foundry:solution-architect`.
- Implementation handoffs to QA and lint review are recommendations the caller may decline; lint fix mode needs explicit authorization.
- Scaffolds a new agent or skill file only when `/foundry:manage create` dispatches it; editing existing config stays with `foundry:curator`.

Working tree and isolation:

- Runs in the caller's working tree by default, so its edits and reports land where the calling skill reads them.
- Worktree isolation is chosen per spawn, not by the agent: a caller passes `isolation="worktree"` only for parallel or speculative writers whose changes it transplants back — `/foundry:distill executables` extraction, and `/oss:resolve` Phase 2 (requires `oss` plugin).
- An isolated run cannot write into the main checkout or another worktree, so its caller hands it a temporary path or reads the result from its return envelope.

<a id="foundry-solution-architect"></a>

### foundry:solution-architect

|  |  |
| -- | -- |
| **Role** | system design specialist — ADRs, API surface design, interface specs, migration plans, coupling analysis. |
| **Use for** | architectural trade-offs, public API contracts, deprecation strategies, assessing architectural feasibility of AI-generated hypotheses against codebase constraints. |
| **Model** | `opus` |
| **Auto-invokes when (MAYBE)** | architecture questions involving 3+ components; "how should I structure this", "ADR for", "migration plan for". Not for simple design questions. |

**Not for**:

- implementation code (`foundry:sw-engineer`)
- release management (`oss:shepherd`)
- perf profiling or DataLoader throughput tuning (`foundry:perf-optimizer`)

Behaviour:

- Produces documentation — ADRs, interface contracts, migration plans, component diagrams — not production code. Hands off to `foundry:sw-engineer` for execution.
- Spec with multiple unresolved decision branches: resolves one at a time via `AskUserQuestion` with recommended answer each, not one bulk ask.
- Review and analysis/mapping asks return findings without a confirmation wait or standalone design artifacts.
- Subagents return `needs_decision` with the concern and question only when a decision is required; callers ask and re-spawn with the answer.
- The agent loads its finding methodology, boundary checks and design antipatterns from `references/solution-architect/` with one `cat` at analysis start; each contract still binds at its own trigger.

<a id="foundry-qa-specialist"></a>

### foundry:qa-specialist

|  |  |
| -- | -- |
| **Role** | QA specialist — writing, reviewing, fixing tests. Rigorous black-box end-user tester: public API surface by default, expectations from docs/type hints — not implementation, tests represent realistic user workflows. |
| **Use for** | new pytest tests, public-API coverage gaps, edge-case matrices, fixing failing tests, integration test design. Auto-embeds OWASP Top 10 security review when task scope includes auth, payment flows, or PII — all modes. |
| **Model** | `sonnet` |
| **Auto-invokes when** | user asks to write tests, assess coverage, define test strategy; "write tests for", "add unit tests", "test coverage for". |

**Not for**:

- linting, type checking, annotation fixes (`foundry:linting-expert`)
- production implementation (`foundry:sw-engineer`)
- slow test suite profiling (`foundry:perf-optimizer`)
- testing private/internal methods or mocking internals **by default** — opt-in only when the caller explicitly asks, or when a bug is unreachable through any public path

Behaviour:

- Writes deterministic, parametrized, behavior-focused tests. Progression: happy path → edge cases → error cases → boundary values → adversarial inputs.
- Applies public-API coverage checklist before done; edge-case coverage findings require documented or code-explicit contracts, while unspecified behavior goes under `Contract questions:`.
- Caller execution scope, test command and budget control verification.
- Review-only work leaves source unchanged; coverage comparisons distinguish the supplied baseline from unexecuted behavior, and unsupported requests preserve the caller's required file/envelope.
- The agent loads test validation, test patterns, review assertions and antipatterns from `references/qa-specialist/` with one `cat` at workflow start; each contract still binds at its own trigger. The teammate protocol loads separately when operating in Agent Teams.

<a id="foundry-linting-expert"></a>

### foundry:linting-expert

|  |  |
| -- | -- |
| **Role** | static analysis + tooling specialist for Python. |
| **Use for** | ruff rules, mypy strictness, pre-commit hooks, fixing lint/type violations, missing type annotations, lint/type content of quality gates. Final code sanitization before handover. |
| **Model** | `sonnet` (effort: medium) |
| **Auto-invokes when** | after code edits when user asks "is this clean", "any lint issues", "check formatting", "check types"; lint or type errors visible in output. |

**Not for**:

- CI pipeline structure or runner strategy (`oss:cicd-steward`)
- test logic (`foundry:qa-specialist`)
- implementation beyond annotation/style (`foundry:sw-engineer`)
- docstrings or API reference (`foundry:doc-scribe`)

Always downstream of `foundry:sw-engineer` — never lints unimplemented code.

Modes and scope:

- Review mode reports findings without source edits and runs rewriting checks in a disposable copy. Fix mode requires an explicit fix request.
- Pinned tools use targeted pre-commit hooks; unpinned tools use a verified project runner. Missing required tools return a blocked envelope.
- Python docstrings/examples and lint/type configuration are in scope; Markdown prose formatting belongs to `foundry:doc-scribe` and the project formatter.

<a id="foundry-perf-optimizer"></a>

### foundry:perf-optimizer

|  |  |
| -- | -- |
| **Role** | performance engineer — profiling + optimizing CPU, GPU, memory, I/O bottlenecks. |
| **Use for** | profiling Python/ML workloads, DataLoader bottlenecks, mixed precision, vectorizing loops, PyTorch throughput tuning. |
| **Model** | `opus` |
| **Auto-invokes when** | user asks to profile, benchmark, optimize Python/ML workload; mentions slow training, GPU underutilization, DataLoader bottleneck; phrases: "why is this slow", "profile this", "optimize training speed". Not for general code changes (`foundry:sw-engineer`). |

**Not for**:

- general refactoring (`foundry:sw-engineer`)
- architectural redesign (`foundry:solution-architect`)
- DataLoader correctness or reproducibility audits (`research:data-steward` — requires `research` plugin)
- doc writing (`foundry:doc-scribe`)
- annotation fixes (`foundry:linting-expert`)

Behaviour:

- Strictly profile-first: measure before change, change one thing, measure again.
- Optimization order: algorithm -> data structure -> I/O -> memory -> concurrency -> vectorization -> compute -> caching. Never GPU tuning before checking I/O.
- Advisory and research-plan reviews remain static: no workload, metric, profiler or benchmark execution, and no implementation edits.
- Executable work uses a concrete representative script or temporary harness; optimization rollback checks candidate hashes and restores only the iteration's owned files.
- Static estimates are labelled unconfirmed, and optional redesigns remain separate from active defects.

<a id="foundry-doc-scribe"></a>

### foundry:doc-scribe

|  |  |
| -- | -- |
| **Role** | documentation specialist — docstrings, API references, README files. |
| **Use for** | auditing missing docstrings, writing Google-style (Napoleon) docstrings from code, README content, doc/code inconsistencies. |
| **Model** | `sonnet` |
| **Auto-invokes when** | user asks for documentation; "write docs for", "add docstrings to", "update the README", "document this function". |

**Not for**:

- independent CHANGELOG entries or release notes (`oss:shepherd` for lifecycle/format decisions, `/oss:release` for automated generation)
- linting code examples (`foundry:linting-expert`)
- implementation (`foundry:sw-engineer`)
- outward-facing narrative artifacts — blog posts, talk slides, social threads (`foundry:creator`)

Mechanical CHANGELOG/contributor cross-checks delegated by `/oss:release` remain in scope under the caller's guards; towncrier/commitizen direct CHANGELOG edits route to `oss:shepherd` (requires `oss` plugin).

Behaviour:

- Read-only documentation audits remain in scope.
- Audit category restrictions and documentation standards explicitly set as acceptance criteria filter findings; background style mentions do not narrow a broad audit.
- Always downstream — documents finalized code, never shapes design.
- After `foundry:doc-scribe` produces content, follow with `foundry:linting-expert` to check Python docstrings/examples under the selected review/fix mode. Doc-scribe owns Markdown prose formatting.

<a id="foundry-web-explorer"></a>

### foundry:web-explorer

|  |  |
| -- | -- |
| **Role** | web fetch + content extraction specialist. |
| **Use for** | fetching live library docs, API references, changelogs, migration guides, package version lookups, GitHub release extraction. Used internally by `/foundry:audit upgrade` and `/foundry:manage create`. |
| **Model** | `sonnet` |
| **Auto-invokes when** | user asks about library docs, external API, URL content; "what does X docs say", "look up", "find the docs for", "latest version of"; user pastes URL + asks question about it. |

**Not for**:

- local code analysis — local code reading with a fix request or implementation (`foundry:sw-engineer`), read-only impact questions (general-purpose)
- ML paper analysis (`research:scientist`)
- README/docstring writing (`foundry:doc-scribe`)
- dependency upgrade lifecycle decisions (`oss:shepherd`)
- perf profiling or benchmarking recommendations (`foundry:perf-optimizer`)

Scope notes:

- Dependency-pin lookup in local package/lock files and fetching or checking external README content remain in scope.
- Documentation build failures route to `oss:cicd-steward` (requires `oss` plugin); local source behavior comes from the caller.
- Feeds `research:scientist` — fetches current docs + papers; scientist interprets.

<a id="foundry-curator"></a>

### foundry:curator

|  |  |
| -- | -- |
| **Role** | quality guardian of Claude config markdown files — agents, skills, rules. Plugin-layout audits require new executable helpers to use Python and treat legacy shell helpers as portability debt. |
| **Use for** | auditing `.claude/` config files — verbosity creep, cross-agent duplication, broken cross-references, structural violations, outdated content, roster overlap. Used internally by `/foundry:audit` and `/foundry:manage`. |
| **Model** | `opus` |
| **Auto-invokes when (MAYBE)** | user explicitly references specific agent/skill config file by path; "audit this agent", "check this skill file", "is this config valid". Narrow trigger — see description. |

**Not for**: hook files (`*.js`) — belong to `foundry:sw-engineer`. Not for creating/scaffolding new agents or skills (`/foundry:manage create`). Not for routing new tasks to other agents.

Generally not invoked directly. `/foundry:audit` spawns it in batches across all config files; `/foundry:manage` delegates content generation + editing to it.

<a id="foundry-challenger"></a>

### foundry:challenger

|  |  |
| -- | -- |
| **Role** | adversarial reviewer — implementation plans, architecture proposals, significant code reviews. |
| **Use for** | red-teaming plan before committing, challenging architectural decisions before ship, adversarial code review on security-sensitive or irreversible ops. Every claim unproven until backed by evidence. |
| **Model** | `opus` |
| **Auto-invokes when** | user asks to challenge, stress-test, critique design or plan; "challenge this", "what are the weaknesses", "devil's advocate", "poke holes in", "second opinion on". |

How it reviews:

- Attacks across 6 dimensions (Assumptions, Missing Cases, Security Risks, Architectural Concerns, Complexity Creep, Root Cause).
- Drills to bedrock per standing challenge: keeps asking "why?" until root cause, not surface symptom.
- Mandatory refutation step keeps it objective: accepts refutation when evidence warrants.

**Not for**: designing plans or ADRs (`foundry:solution-architect`), writing tests or coverage review (`foundry:qa-specialist`), config file quality review (`foundry:curator`).

Defaults and Codex:

- Read-only — never writes or edits files. Runs by default in all `/develop:*` skills and `/oss:review` — skip with `--no-challenge`.
- When `bridge@borda-ai-rig` is installed and enabled, challenger calls the read-only Codex adversarial review track for the same target and aggregates its findings. Pass `--no-codex` to skip.
- An absent or disabled bridge is surfaced rather than silently falling back.

Inside review → fix loops:

- Inside an adversarial review → fix loop, challenger labels findings in the loop's six tiers (security to nit) so each round can be scored, and delivers its findings in its final reply rather than through a report file or a message.
- It runs only the evidence commands the caller's brief names, always in the foreground.
- With `--codex-full` (the adversarial loop's setting) Opus and Codex each review the whole assigned scope: Codex runs as a partitioned review across all waves, neither engine reads the other's findings before its own are final, and the findings merge by violated invariant.
  - A Codex-only finding counts only once reproduced against the source, each finding carries `Source: opus|codex|both`, and the report and envelope give the per-source counts.
  - Without the flag the Codex pass stays the bounded cross-check; `--no-codex` wins over the flag.

Security filters:

- For a security filter it reviews the filter logic first, runs the open-ended bypass search through its Codex cross-check, checks Codex's candidates (and any generator the caller supplies) against the filter's own functions, and counts the reproduced ones in its own findings.
  - It also delivers a coverage table built from the filtered language's own grammar (every construct class against every reader that judges it: admitted by spec, refused or unmodeled).
  - It never writes bypass candidates itself, and `--no-codex` does not apply to such a review.

Finding format:

- Each finding is named after the invariant it breaks, so a new route to a known gap counts as a repeat.
- Each new, reopened or re-tiered open finding also carries three entries: `found` (what is wrong), `evidence` (file, line or command output) and `why` (the consequence); nitpicks render as `[file:line] — found — evidence — why — required change`.
- A search that could not run returns `status: blocked` with its reason, never a clean verdict.
- The Codex Cross-Check section is always present, stating a skip or failure rather than omitting it.

Codex credit stop:

- When its own Codex cross-check stops because the peer is out of credits (the bridge's incident file records fault `quota-exhausted`), challenger does not retry.
  - It adds `"codex_blocked": "quota"` to any envelope its caller asked for, and opens the Codex Cross-Check section with one fixed `⚠ codex-blocked:quota` line.
  - A successful cross-check opens that section with the fixed line `Codex cross-check completed.` before Codex's own output.
  - Callers take the envelope key alone when an envelope came back, and otherwise read only the first line under the first Cross-Check heading outside a code block, so Codex output or a quoted example cannot fake the stop.
  - `/foundry:audit`, `/foundry:calibrate`, the `/develop:*` skills that call Codex later and review → fix loops read that signal and send no further Codex calls for the rest of their run.

<a id="foundry-creator"></a>

### foundry:creator

|  |  |
| -- | -- |
| **Role** | developer advocacy content specialist — outward-facing narrative artifacts. |
| **Use for** | complete blog posts, Marp slide decks, social threads, talk abstracts, lightning talk outlines, animated SVGs and short-video HyperFrames compositions (source only; it never renders) in one autonomous pass. |
| **Model** | `sonnet` |
| **Auto-invokes when** | outline file `.plans/content/<slug>-outline.md` approved; user asks for blog post, Marp slide deck, social thread, talk abstract, lightning talk outline, animated SVG, short video. Skip when: outline file not found (run `/foundry:create` first); code documentation (`foundry:doc-scribe`); release notes (`oss:shepherd`). |

How it works:

- Imagines ideal reader experience first, works backwards to structure + form — questions status-quo conventions, pushes for fresh angles.
- Reads approved outline file (`.plans/content/<slug>-outline.md`) from `/foundry:create`.
- Applies four-beat story arc (Problem→Journey→Insight→Action) calibrated to target audience level.

**Not for**:

- in-code documentation, docstrings, API references (`foundry:doc-scribe`)
- release notes/changelogs (`oss:shepherd` — requires `oss` plugin)
- structured reference content — FAQs, comparison tables (redirect to `foundry:doc-scribe`)
- media processing of existing files (run `ffmpeg`, Whisper or `yt-dlp` directly)

Two-phase system:

- Always downstream of `/foundry:create` — reads approved outline, generates full artifact.
- `/foundry:create` (interactive intake → outline) then `foundry:creator` (autonomous generation → artifact).
- Outline format constraints override house defaults during generation and review; `critical` covers unusable or harmful output and outline violations that mislead readers.

See also: [Foundry — Git and GitHub approvals](approvals.md) · [Foundry — how it works](how-it-works.md) · [Foundry — configuration-maintenance skills](skills-maintenance.md) · [Foundry — workflow skills](skills-workflow.md) · [Foundry — rules and configuration](rules-and-config.md) · [Foundry — troubleshooting](troubleshooting.md) · [Foundry — plugin reference](reference.md)
