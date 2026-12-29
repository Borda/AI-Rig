# Foundry — workflow skills

[📖 Foundry README](../README.md)

Reference for the skills used while working: `/foundry:brainstorm`, `investigate`, `profile`, `session`, `humanizer`. Try `brainstorm` when an idea is still fuzzy and `investigate` when something fails and you don't yet know why.

| At a glance |  |
| -- | -- |
| Use when | You are planning, diagnosing, profiling, handing over a session or polishing prose |
| Covers | `/foundry:brainstorm`, `/foundry:investigate`, `/foundry:profile`, `/foundry:session`, `/foundry:humanizer` |
| Related | [Configuration-maintenance skills](skills-maintenance.md) · [Troubleshooting](troubleshooting.md) |

## 🔧 Workflow skills

<a id="foundry-brainstorm"></a>

### `/foundry:brainstorm`

Turns a fuzzy idea into an approved exploration tree, then spec, then ordered action plan, so you settle the design before any code. Nothing implemented until user approves design.

| At a glance |  |
| -- | -- |
| Use when | You have a fuzzy idea that needs an approved design |
| Modes | Idea mode (default) and `breakdown <file>` |
| Produces | Tree, then spec, then action plan under `.plans/blueprint/` |
| Flags | `--tight`, `--deep`, `--type`, `--keep` |

```text
/foundry:brainstorm "add caching layer to the data pipeline"
/foundry:brainstorm "add caching layer to the data pipeline" --tight    # fewer questions and operations
/foundry:brainstorm "add caching layer to the data pipeline" --deep     # more exploration
/foundry:brainstorm "add caching layer to the data pipeline" --type workflow

/foundry:brainstorm breakdown .plans/blueprint/2026-04-01-caching-layer.md       # tree -> spec
/foundry:brainstorm breakdown .plans/blueprint/2026-04-01-caching-layer-spec.md  # spec -> action plan

# Preserve key context across session compaction
/foundry:brainstorm "add caching layer to the data pipeline" --keep "task-789, .plans/blueprint/2026-04-01-caching-layer.md"
```

**Idea mode** (default):

1. Scans codebase for relevant existing code + constraints
2. Asks up to 10 clarifying questions (5 with `--tight`, 15 with `--deep`) — the first call batches 2-3 orientation questions, the rest follow one at a time so each can adapt to the prior answer
3. Presents 3-5 initial branches: core idea, tension resolved, what it trades away
4. Interactive operations loop: deepen, reject, resolve, merge, add — up to 10 rounds
5. Saves tree to `.plans/blueprint/YYYY-MM-DD-<slug>.md` with `Status: tree`
6. Live tree viewer: Step 1 prints `python -m http.server 8080 --bind 127.0.0.1 --directory <dir>` with an isolated directory holding only `tree-viewer.html` and `tree.json`, never the project root. Run the printed command in a separate terminal and open `http://127.0.0.1:8080/tree-viewer.html?state=tree.json`.

![/foundry:brainstorm live tree viewer: exploration tree with the accepted branch and its detail panel](../assets/images/brainstorm-map-tree.svg)

**Breakdown mode** (`breakdown <file>`):

- `Status: tree` file: distillation questions, then section-by-section spec, saved `Status: draft`
- `Status: draft` file: resolves blocking open questions, produces ordered action plan with tagged invocations

`--type` hint (`application`, `workflow`, `utility`, `config`, `research`) shapes question framing + codebase scan patterns in idea mode.

<a id="foundry-investigate"></a>

### `/foundry:investigate`

Systematic diagnosis for unknown failures. Gathers signals, ranks hypotheses, probes top candidates, reports confirmed root cause + recommended next action.

| At a glance |  |
| -- | -- |
| Use when | Unknown failure, no Python traceback |
| Not for | Known Python test failures (`/develop:debug`), config quality sweeps (`/foundry:audit`) |
| Produces | Confirmed root cause or narrowed suspects, evidence, ruled-out list, one next action |

```text
/foundry:investigate "hooks not firing on Save"
/foundry:investigate "CI fails but passes locally"
/foundry:investigate "codex agent exits 127 on this machine"
/foundry:investigate "/calibrate times out every run"
/foundry:investigate "hooks not firing" --keep "task-999"  # preserve across compaction
```

**Covers**: broken local setup, environment mismatches, tool misconfigurations, hook misbehavior, CI vs local divergence, permission errors, runtime anomalies.

**Not for**: known Python test failures with traceback (use `/develop:debug`); `.claude/` config quality sweep (use `/foundry:audit`).

Workflow: parse symptom -> gather signals in parallel (tool versions, PATH, recent git changes, config state, logs) -> rank hypotheses -> optional Codex adversarial review for ambiguous cases -> probe top hypotheses -> report root cause + recommended next skill.

Output always includes: confirmed root cause (or narrowed suspects), key evidence, what was ruled out, single recommended next action.

**Auto-invokes when (MAYBE):** unknown failure, no Python traceback — hook not firing, CI passes locally but fails remotely, behavior inconsistent with config; "not working but config looks right", "hook not triggering", "why isn't X running".

> [!WARNING]
>
> Investigation diagnostics print environment names and sanitized configuration projections, mask permission/hook strings and exclude MCP definitions. Credentials must not enter reports, contracts, probes or review prompts.

<a id="foundry-profile"></a>

### `/foundry:profile`

| At a glance |  |
| -- | -- |
| Use when | You ask where wall-clock time or tokens/cost go |
| Reads | Session logs and Claude Code transcripts only |
| Produces | A report under `.reports/profile/<UTC-timestamp>-<suffix>/` |
| Not for | Per-line Python perf, known failure diagnosis, billing statements |

- Buckets session **clock time** from `~/.claude/logs/{timings,invocations}.jsonl` into local-tool, agent-spawn, Skill, AskUserQuestion idle, and unattributed time (gaps between recorded calls, excluded from compute time).
- It also reports session **tokens/cost** from Claude Code transcripts (`~/.claude/projects/**`, main-loop + subagent files), split into main vs subagent spend by model tier — merged into one report.
- Pure log/transcript read — no instrumentation, no LLM calls, no skill edits.

```text
/foundry:profile                          # last 24h, top 5 slowest calls + cost ranking
/foundry:profile --since 7d               # last 7 days
/foundry:profile --session-id 9c1bded7    # drill one session: clock breakdown + cost/agent-roster/cache-rebuild detail
/foundry:profile --top-n 20               # 20 longest single calls
/foundry:profile --pair-label LABEL --pair-side before|after   # one side of a before/after measurement
```

**Covers**:

- Per-session clock breakdown (local% / agent% / skill% / unattributed / idle).
- Per-skill clock rollup (runs, total, mean, median, p90).
- Top-N longest single calls.
- Headline split over window.
- `## Tokens & cost` section:
  - Sessions ranked by cost (main $ / subagent $ / total $) counting only in-window calls.
  - Dollars by token class (input, output, cache read, 5-minute and 1-hour cache write).
  - Subagent 5-minute cache writes by agent type split into first-call prefix and later writes.
  - Main-loop cache rebuilds by cause (compaction, model switch, idle over 1h, other).
  - Per-command rollup.
  - With `--session-id`:
    - cost by main/sidechain × model tier
    - agent roster
    - per-agent rows for the 25 costliest agents (type, model, effort, API and tool calls, cache-read, cost) flagged `long` (over 60 tool calls), `link` (chained continuation) or `challenge` / `challenge-retry` (spawn named `challenge-*`)
    - an agent-phase table over all agents
    - top cache-rebuild calls
    - cold-start share
  - Subagent spend is read directly from each session's `subagents/agent-*.jsonl` transcripts, not inferred.

**Not for**: per-line Python perf (use `foundry:perf-optimizer`); known failure diagnosis (use `/foundry:investigate`); a real billing statement (prices are public list rates, not effective plan rates).

Notes:

- The clock side reads JSONL logs the `task-log.js` hook already writes (`bin/timing_analyzer.py`); the cost side reads Claude Code transcripts (`bin/cost_analyzer.py`).
- Agents run in the background, so a spawn-only row carries a false-zero `duration_ms`; the real span is recovered by joining the matching `started→completed` pair in `invocations.jsonl`.
- The cost side is best-effort: if no transcripts fall in the window, the `## Tokens & cost` section is omitted and the clock report still ships.
- Advisor tool calls are priced at the advisor model, included in the totals and named on an `Advisor:` line. Context size, cache rebuilds and the price band are judged per request, never on the sum of the two requests around an advisor call.

**Context composition** — `cost_analyzer.py --composition` writes a `## Context composition` section with per-window usage, injection bytes (including instructions), estimated tool-result tokens and duplicate bytes, and likely large-input triggers.

- Each run writes `report.md` under a unique `.reports/profile/<UTC-timestamp>-<suffix>/` directory.
  - Clock windows clip calls at both edges, count overlaps once per session and show inactive gaps as unattributed.
  - The clock report applies the subagent-visibility and background-join deductions only when the window holds agent spawns.
- Paired mode: `--pair-label LABEL --pair-side before|after` adds one side to `.notes/profile/pairs.jsonl` and reports changes in wall time, observed compute time, tokens and dollars separately.
  - Each analyzer requires equal session counts and ordered, nonoverlapping observations.
  - Use distinct reports with the same `--since` for window pairs, or distinct, fully observed sessions for session pairs.
  - `profile_pair.py check-claims <CHANGELOG.md> --section Unreleased` checks the named section and requires `(unmeasured)` or a `(measured: <label>)` backed by a comparable pair showing a decrease in every quantity claimed.
- Gap ledger: `gap_ledger.py` validates, appends and carries open gaps in `gaps.jsonl`.
  - A waiver requires a direct physical-absence observation and a registry match for the repository, gap ID, OS and architecture.
  - `gap_rollup.py` includes managed Git report directories for checkout roots, counts unverified waivers as gaps and reports invalid ledgers separately.
  - The contract is `skills/_shared/gap-ledger.md`, propagated to cc_oss as `foundry--gap-ledger.md`.
  - The Confidence Block rule derives scores from named gaps only.
- Options: `--projects-root`, `--session-id` (full id or prefix), `--since`, `--output`, `--compactions-log` (override `~/.claude/logs/compactions.jsonl`). Main and subagent contexts are reported independently.
- Windows start at explicit compaction records when present; otherwise at a post-call context drop below 70%.
- `--runtime claude` (default) also reports repeated Read content flags, hook counts and sizes per prompt, large cache-write triggers, the 5-minute/1-hour cache-write split, and a timestamp-ordered table of logged compaction events with gate estimates versus realised calls and first-call context. Missing timing or a matching window is reported as unavailable; missing logs add a note; malformed rows warn and are skipped.
- `--runtime codex` reports tokens only, without prices, from `$CODEX_HOME/sessions` (default `~/.codex/sessions`); `--projects-root` overrides discovery.
  - It deduplicates usage records, reports subagent shares across linked rollout threads, flags attempted code edits, and estimates each thread's AGENTS.md bytes × calls.
  - Historical event-only usage in mixed-format threads is unavailable.

**Auto-invokes when (MAYBE):** user asks where wall-clock time or tokens/cost go, why a skill is slow or expensive, what dominates session runtime or spend; "where does time go", "why so slow", "what did this cost", "token spend", "profile last session", "clock breakdown", "session timing", "which skill burns tokens".

<a id="foundry-session"></a>

### `/foundry:session`

Session state that outlives a context reset — a handover document plus a parking lot for open loops.

| At a glance |  |
| -- | -- |
| Use when | You want to clear context without losing the plan, or park an open loop |
| Modes | `status`, `dump`, `recall`, `list`, `park`, `sweep`, `drop` |
| Stores | Handover docs and `session/PARKED.md` in the checkout's project state directory |

`dump` sweeps the live conversation and composes goal, decisions + why, lessons, standing instructions, a files-touched table, outstanding items and an artifacts table, writes it to `session/<slug>.md` in the checkout's project state directory, and ends by printing `/clear` as the last line of the reply. The `session-restore.js` hook injects the handover after `/clear`.

Each checkout stores state in `<Claude config home>/state/projects/<readable-name>-<hash>/`.

| Part | Meaning |
| -- | -- |
| Config home | `CLAUDE_CONFIG_DIR` when set and `~/.claude` otherwise. |
| Readable name | The checkout folder name with characters outside `[A-Za-z0-9._-]` replaced by underscores and limited to 40 characters. |
| Hash | The first 16 hexadecimal digits of SHA-256 over the UTF-8 resolved checkout root with slash separators. |

- Linked worktrees have separate stores.
- A moved or renamed checkout starts with an empty store.
- Existing checkout-local state stays in place without automatic migration.
- If the new store is empty and the checkout has the old `.claude/state/session-context.md` or `.claude/state/session/`, a hook prints the old path once.

```text
/foundry:session [status]        # default: plain-English purpose, done, discovered, pending, safe to close
/foundry:session dump [name]     # sweep, write the handover doc, then print /clear
/foundry:session recall [name]   # print a stored handover back into context (named, or latest)
/foundry:session list            # handovers (slug / age / consumed) + open parked items
/foundry:session park <idea>     # stash one open loop without derailing the current task
/foundry:session sweep           # audit the conversation for unlanded ideas and questions
/foundry:session drop <item>     # close a parked item and log the closure
```

**Auto-invokes when** the user asks, by mode:

| Mode | Example phrases |
| -- | -- |
| `status` | "what is this session about", "what did we accomplish", "what is still pending", "anything unfinished before I close", "safe to close this session" |
| `dump` | "dump the session", "handover before clear", "save state before clearing", "carry this over", "I want to clear but keep the plan" |
| `park` | "park this for later" |
| `sweep` | "what did we defer", "audit what never landed" |
| `list` | "what is parked", "show parked items" |

Sweep runs only when you ask to audit or park unlanded ideas, because it writes a file and asks a question.

A mistyped mode is answered with a question offering the closest-spelled modes, the closest one recommended.

`status` (aliases `summary`, `recap`) runs when no mode is given, answers in plain English and writes no file.

- It reads the task list without changing it, so a task that looks finished or orphaned is reported rather than closed.
- It reads uncommitted files, stash entries, local branches holding commits that are on no remote (checked out or not), and every git worktree of the repository.
  - Listing only trees with uncommitted files, unpushed or unreferenced commits, worktrees nested inside them, or an unreadable state.
  - In a linked worktree, ignored files the cleanup would keep count as uncommitted.
  - A repository without a remote counts committed branch work as not pending.
- A state it cannot read is reported as unknown, never as clean, and each list prints its total with at most 40 lines.
- Commits that no branch, remote or tag reaches are a loose end to put on a branch, not a loss.
- Changes made by another session are counted separately, never listed as this session's pending work.

Close verdict:

| Verdict | When |
| -- | -- |
| **No** | Closing would lose or interrupt something (running background work, a waiting question, a needed finding held only in the chat). |
| **Yes, with loose ends** | Unfinished work is safe on disk. |
| **Yes** | Nothing is left. |

- Safe on disk means in Git or under `.plans/active/`, `.plans/closed/` or `.notes/`.
- A record kept only elsewhere, or reached through a link into expiring storage, makes the verdict **No** until it is recorded there.
- A read that is overdue or fails, or a symlinked or unsearchable plans folder, prints unknown, and a bare clone compares against its local remote branches.
- Unknown git state, changes of unknown owner in a checkout the session touched, or history compacted away during the session never give a plain **Yes**; the reason names what could not be confirmed.

Other behaviour:

- `sweep` also reads the task list without changing it.
- Runs **inline, not forked** — the conversation history is the authoritative source for what changed, what was decided, and what never landed. Implementation detail (diffs, tool output, exploration transcript, abandoned approaches) is dropped on purpose.
- The hook auto-restores only an **unconsumed** handover **under 30 minutes old**, so an old dump never ambushes an unrelated session.
  - Anything outside that window is reachable via `recall`, which has no age gate.
  - Automatic restore stays within 8,000 UTF-16 units including framing.
  - A shortened handover prioritizes the goal, next step and named recall command, then uses remaining room for files.
  - Named recall still reads the full body.
- Handover docs older than 14 days list as `⚠ stale`; only consumed handovers older than 30 days are swept during `list`. Unconsumed handovers are retained.
- Parked items live in `session/PARKED.md` in the checkout's project state directory and are copied into every dump. They have **no TTL**.
  - Only `drop` removes an item and appends an audit line to `session/dropped.jsonl`.
  - Parking is an explicit command.
- The mode is `recall`, not `resume`, to stay clear of Claude Code's native `/resume` — which revives a whole past conversation and is the better tool whenever it applies.
- **Not** auto-compact survival (the skill contract in `.temp/state/skill-contract.md`, per `rules/compaction.md`) — the two are distinguished in a boundary table in the skill.

<a id="foundry-humanizer"></a>

### `/foundry:humanizer`

Strips AI-writing tells from human-facing prose — docs, PR/commit bodies, reports, release notes, blog posts. Removes LLM-vocabulary clichés, banned constructions (rule-of-three triads, "not just X but Y"), formatting tells (title-case headings, em-dash overuse). Final pass — preserves meaning + structure; no rewrite from scratch.

| At a glance |  |
| -- | -- |
| Use when | Finalizing a substantial prose artifact |
| Invocation | `/foundry:humanizer <text or file path>` or `/foundry:humanizer check <file>` |
| Skips | Code, config, machine-parsed envelopes, inter-agent handover files |

```text
/foundry:humanizer <text or file path>    # humanize in place
/foundry:humanizer check <file>           # report tells without editing
```

Primarily model-initiated self-review pass: foundry may invoke before finalizing substantial prose artifact drafted during task.

Best-effort, not guaranteed intercept. Skips code, config, machine-parsed envelopes, inter-agent handover files. Commit-message edits preserve the commit rules, including omission of a scope that repeats the type. PR-body edits keep headings, bullet structure and any existing footer verbatim and change wording only.

Ordinary document frontmatter is preserved verbatim while the prose body is edited. `check` remains read-only; confidence and findings stay in the response rather than being inserted into the target artifact.

See also: [Foundry — Git and GitHub approvals](approvals.md) · [Foundry — how it works](how-it-works.md) · [Foundry — configuration-maintenance skills](skills-maintenance.md) · [Foundry — agents reference](agents.md) · [Foundry — rules and configuration](rules-and-config.md) · [Foundry — troubleshooting](troubleshooting.md) · [Foundry — plugin reference](reference.md)
