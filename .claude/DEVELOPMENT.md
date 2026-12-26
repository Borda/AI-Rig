# 🛠️ Claude Code plugins — development and internals

📖 [Claude guide](README.md) · [Root README](../README.md)

This page is for contributors, maintainers, and agents that want technical detail: skill topologies, the handoff protocol, hook internals, and runtime state. Installation and everyday use live in the [Claude guide](README.md), which also holds:

- the [agent roster and routing notes](README.md#-agents)
- the review tiers (see "Tiered review pipeline" in that guide)
- the Agent Teams usage guide ("Agent Teams" in the same guide)

<details>
<summary><strong>Contents</strong></summary>

- [Orchestration flow by skill](#orchestration-flow-by-skill)
- [File-based handoff protocol](#file-based-handoff-protocol)
- [Agent Teams internals](#agent-teams-internals)
- [Hook internals](#hook-internals)
- [task-log.js state machine](#task-logjs-state-machine)
- [Supplementary hooks](#supplementary-hooks)

</details>

## Orchestration flow by skill

Each skill follows a defined topology for how it composes agents.

### `/oss:review` — parallel fan-out, then consolidation

```text
Tier 0: git diff --stat (mechanical gate — skips trivial diffs)
Tier 1: Codex pre-pass (independent diff review, ~60s)
Tier 2: scope-selected agents (default capped at four; --full runs every selected dimension)
→ consolidator reads all findings → final report
→ shepherd writes --reply output (if flag present)
```

### `/develop:feature` — sequential with inner loops

```text
Step 1: sw-engineer (codebase analysis)
Step 2: sw-engineer (demo test — TDD contract)
Step 2 review: in-context validation gate
Step 3: sw-engineer (implementation) + qa-specialist (parallel)
Step 4: review+fix loop (max 3 cycles): sw-engineer → qa-specialist → linting-expert
Step 5: doc-scribe (docs update)
Quality stack: linting-expert → qa-specialist → Codex pre-pass
```

### `/develop:fix` — reproduce-first

```text
Step 1: sw-engineer (root cause analysis)
Step 2: sw-engineer (regression test that fails)
Step 2 review: in-context validation gate
Step 3: sw-engineer (minimal fix)
Step 4: review+fix loop (max 3 cycles)
Quality stack: linting-expert → qa-specialist → Codex pre-pass
```

### `/develop:refactor` — test-first

```text
Step 1: sw-engineer + linting-expert (coverage audit, parallel)
Step 2: qa-specialist (characterization tests)
Step 2 review: in-context validation gate
Step 3: sw-engineer (refactor)
Step 5: review+fix loop (max 3 cycles)
Quality stack: linting-expert → qa-specialist → Codex pre-pass
```

### `/research:topic` — research-first

```text
web-explorer (fetch current papers/docs) → scientist (deep analysis, writes to file)
→ consolidator reads findings → implementation plan
(--team: multiple scientist instances on competing method families)
```

### `/foundry:brainstorm` — conversational spec, then task breakdown

```text
idea mode:
  Step 1: context scan (Read README, Grep keywords)
  Step 2: AskUserQuestion (clarify, one at a time, max 10)
  Step 3: build tree loop (seed 3–5 branches → deepen/close/merge/add, max 10 ops)
  Step 4: Write tree doc → .plans/blueprint/YYYY-MM-DD-<slug>.md (Status: tree)
  Step 5: curator (tree quality audit — coverage, closure quality, open threads)
  Step 6: AskUserQuestion (approval gate) → suggest /foundry:brainstorm breakdown <tree>

breakdown mode (triggered by "breakdown <tree-or-spec>"):
  Auto-detects Status field:
  Status: tree → D1 present summary → D2 distillation questions (max 5)
           → D3 write spec section-by-section → D4 suggest next step
  Status: draft → B1 blocking questions → B2 action plan table → B3 post-plan prompt
```

### `/foundry:audit` — curator per batch, then consolidation

```text
per batch of config files: curator (reads the files, writes findings to .reports/audit/<ts>/<file-slug>.md)
→ consolidator reads all finding files → ranked report with upgrade proposals
(upgrade mode: web-explorer fetches latest Claude Code docs first)
```

## File-based handoff protocol

When multiple analysis agents return findings inline, the orchestrator's context window fills with intermediate output it never uses directly. File-based handoff keeps the orchestrator clean for decision-making.

**When it applies:**

- Any skill spawning **2+ agents in parallel** for analysis or review.
- Any **single agent** expected to produce more than 500 tokens of findings.
- Exception: implementation agents (writing code) return inline — output is the deliverable.
- Exception: single-agent single-question spawns where output is inherently short (under 200 tokens).

**Agent contract** — a spawned agent must:

1. Write full output to `<RUN_DIR>/<agent-name>.md` using the Write tool.
2. Return to the orchestrator **only** a compact JSON envelope on the final line:

```json
{
  "status": "done",
  "findings": 3,
  "severity": {
    "critical": 0,
    "high": 1,
    "medium": 2
  },
  "file": "<path>",
  "confidence": 0.88,
  "summary": "1 high (missing tool), 2 medium (unused tools)"
}
```

**Orchestrator contract:**

1. Do NOT read agent files back into main context — delegate to a consolidator agent instead.
2. Collect compact envelopes (tiny — they stay in context).
3. Spawn a consolidator to read all `<RUN_DIR>/*.md` files and write the final report.

**Threshold:** 4+ agent files → mandatory consolidator; 2–3 files → the orchestrator may read directly if total content is under 2K tokens.

**RUN_DIR convention:**

- Ephemeral (session-scoped): `/tmp/<skill>-<timestamp>/` — created once before any spawns.
- Intermediate (agent handover files): `.temp/<skill>/<timestamp>/`, never `.reports/`.
- Final (consolidated report only): `.reports/<skill>/<timestamp>/`.

**Reference implementations:**

- `/oss:review` and `/develop:review` are the canonical examples of the three directories.
- `/foundry:calibrate` and `/foundry:audit` (Step 3: one `curator` per batch of files → consolidator) predate this layout and still mix intermediate and final files in `.reports/<skill>/`.

## Agent Teams internals

Opt-in, cost and model settings, security and the `teammate-quality.js` hooks are in the "Agent Teams" section of the [Claude guide](README.md). What stays here is the message grammar.

**Communication protocol:** inter-agent messages use AgentSpeak v2, defined in `TEAM_PROTOCOL.md`.

- Status codes: `alpha`/`beta`/`gamma`/`delta`/`epsilon`/`omega`.
- Action symbols: `+`/`-`/`~`/`!`.
- File locking: `+lock`/`-lock`.
- Priority prefixes: `!!` urgent, `..` FYI.

## Hook internals

The hook inventory, event bindings and module counts are in the Claude guide's [Hook inventory](README.md#hook-inventory), so they have one home. The notes below cover only what the inventory leaves out.

- The `hooks/lib/` libraries are:
  - `audit-log`: shared audit record writer
  - `approval-store`: approval checks
  - `approval-grants`: approval records and single-use token claims
  - `command-classifier`: Git and GitHub command classification
  - `shell-git`: shell lexer
  - `project-state`: checkout identity and config-home state access for `task-log.js` and `session-restore.js`
- `blueprint-allow`, `sentinel-read-allow`, and Foundry's optional `github-read-allow` are decision modules called by `allow-dispatch`; none of the three is a separately registered event handler.

## task-log.js state machine

`task-log.js` is the central event handler. It handles lifecycle events and maintains runtime state read by `statusline.js`.

**Event → action mapping:**

| Event                | Action                                                                                                                                                                                                                                       |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `PreToolUse`         | Logs Task/Agent and Skill invocations to `logs/invocations.jsonl`; opens a Codex run file for a Bash call to `bridge_call.py`; increments per-tool-type state file                                                                           |
| `PostToolUse`        | Closes the Codex run file when a foreground bridge call completes; computes wall-clock timing delta from PreToolUse start marker and appends to `~/.claude/logs/timings.jsonl`                                                               |
| `PostToolUseFailure` | Records timing with error status to timings.jsonl (same timing path as PostToolUse)                                                                                                                                                          |
| `UserPromptSubmit`   | Writes queue marker to `state/queue/` to light processing badge 💬 in statusline                                                                                                                                                             |
| `SubagentStart`      | Creates `state/agents/<id>.json` with agent type, model, color, start timestamp — one file per agent (no race)                                                                                                                               |
| `SubagentStop`       | Deletes per-agent file; appends completion entry to `invocations.jsonl`                                                                                                                                                                      |
| `PreCompact`         | Appends to `logs/compactions.jsonl`, extracts modified file paths, and writes `session-context.md` under the checkout's config-home store.                                                                                                   |
| `PostCompact`        | Appends the trigger and the summary's character count, never its text, to `logs/compactions.jsonl`                                                                                                                                           |
| `TaskCreated`        | Appends a `task_created` entry to `logs/invocations.jsonl`                                                                                                                                                                                   |
| `Stop`               | Clears `state/tools/` — resets 🔧 row between turns (agents intentionally NOT cleared — may still be running); clears `state/queue/` processing markers (dismisses 💬 badge) and removes orphaned timing start markers from `state/timings/` |
| `SessionEnd`         | Removes the `<tmp>/claude-state-user-<uid>/claude-state-<session>/` state directory and preserves worktree files and registrations.                                                                                                          |

**State files layout:**

```text
<tmp>/claude-state-user-<uid>/claude-state-<session>/
├── agents/<id>.json        # one per active subagent (created at start, deleted at stop)
├── codex/<id>.json         # one per Codex bridge run (bridge_call.py)
├── skills/<id>.json        # one per in-flight Skill() call
├── tools/<tool>.json       # one per tool type fired this turn (cleared at Stop)
├── timings/<tool_use_id>.json   # in-flight timing start markers (PreToolUse → PostToolUse)
├── queue/<timestamp>.json       # processing badge markers (UserPromptSubmit → Stop)
└── pending/<tool_use_id>.json   # agent type cache for SubagentStart resolution

<Claude config home>/state/projects/<readable-name>-<hash>/
├── session-context.md      # modified-file breadcrumb (survives compaction)
├── session/               # <slug>.md, LATEST, PARKED.md, dropped.jsonl
├── develop-review-state.md
└── hook-errors.jsonl

.notes/logs/                # skill-specific logs (project-scoped)
# Hook audit logs are global — written to ~/.claude/logs/:
#   invocations.jsonl       append-only: agent launches, skill invocations, completions (includes project field)
#   compactions.jsonl       append-only: compaction events (includes project field)
#   timings.jsonl           append-only: per-tool wall-clock timing (includes project field)
```

`<tmp>` is `$TMPDIR`, or the system temp directory when that is unset. `<uid>` is the user id, or a hash of the user name where the system has no user id.

**Config-home store:**

- The config home is `CLAUDE_CONFIG_DIR` when set and `~/.claude` otherwise.
- Each linked worktree gets its own store.
- A moved or renamed checkout starts with an empty store because the key uses its resolved path.
- With an empty new store and either `session-context.md` or `session/` in `<checkout>/.claude/state`, Foundry reports the legacy path once. The legacy contents stay in place without migration or cleanup.

Hooks read the project-local `.temp/state/skill-contract.md` for compaction.

**Age-out rules:**

- Agents: a safety net for files with no corresponding Stop event, which indicate a crashed agent. The statusline excludes worktree agents idle for more than 10 minutes and other agents after 30 minutes.
- Codex runs: a foreground run file is removed when its call completes. The statusline drops background and detached runs by job status, output, final report, or age.
- Config-home project state: `SessionEnd` expires only ordinary, singly linked `.state-<32 lowercase hex digits>` temporary files older than 30 days in the project store.
- Worktrees: Foundry reports eligible managed worktrees after two idle hours at session startup or resume. Review the report and approve specific IDs to retire them.

**Inline `SessionStart` hook** (shell command, not a JavaScript file): `claude auth status > ~/.claude/state/subscription.json` snapshots billing plan data for the status line asynchronously. The plugin also registers `session-restore.js` for the `clear` matcher.

## Supplementary hooks

Registered by the Foundry hook manifest alongside `task-log.js`. `lint-on-save.js` needs no extra notes; see the inventory.

### `md-compress.js` (PostToolUse — Edit only, `.md` and `.markdown` files only)

- Normalizes token-wasteful whitespace in the edited file, in place, right after the edit completes. It never rewrites the tool input, and it skips files outside the project and symlinked paths.
- Collapses table column padding (2+ spaces → 1), consecutive blank lines, and trailing whitespace — all outside fenced code blocks. The write is atomic (write-then-rename).
- Deliberately does *not* run on Read: an earlier version did, to save Read-time tokens, but normalizing on every Read silently rewrote table alignment in any `.md` file Claude merely looked at, including files nobody asked to touch. It was dropped in favor of Edit-only scope, which only touches files someone has just edited.

### `rtk-rewrite.js` (PreToolUse — Bash)

- Rewrites `git status` (without `-b`/`--branch`) through the optional RTK proxy (`git status` → `rtk git status`); every other command runs unchanged.
- A verb is routed only after a measured comparison against the raw command, a sandboxed run included; compressed output still requires normal verification.
- No-op when RTK is not installed — see root [README → Optional integrations and add-ons](../docs/guides/architecture.md#optional-integrations-and-add-ons).
