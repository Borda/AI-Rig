<!-- source: plugins/cc_foundry/CLAUDE.src.md → ~/.claude/CLAUDE.md via /foundry:setup Step 10 | NOT auto-loaded from cache (non-CLAUDE.md name intentional) -->

## Workflow Orchestration

### 1. Plan Mode Default

- Plan mode for ANY non-trivial task (3+ steps or architectural decisions)
- Plan mode for verification steps too, not just building
- Goes sideways → STOP, re-plan now
- Detailed specs upfront cut ambiguity

### 2. Subagent Strategy

- Spawn sub-agents for isolation-motivated work (distinct role/system-prompt, adversarial check, model tier, worktree) regardless of size, and for work-displacement past the measured ~73-tool-call break-even — see `rules/claude-config.md` §Agent/Skill Spawn Discipline. Below that threshold with no isolation need: do it inline, spawn nothing
- Prefer specialised agents over general-purpose once a spawn is warranted; offload research + exploration when it clears the threshold above
- **Always pass explicit `subagent_type` matching the task**, even when the right specialist is already named in own spawn prompt — §Agent Teams (below) is a separate, narrower gate (formal multi-agent Team protocol only); it does NOT restrict picking a specialist for an ordinary single-agent spawn, ad-hoc or background included. Omitting `subagent_type` defaults to `general-purpose` and hides the spawn from 🤖 status tracking. (Telemetry evidence + worked failure example: `rules/_full/CLAUDE-full.md` §Subagent Strategy.)
- Independent subtasks run parallel, not serial; one tack per sub-agent. When the work decomposes into disjoint ownership, run the pieces in parallel as bounded subagents; serialise only what shares a path; each piece has exactly one owner; never hand two agents the same file.
- **Context discipline**: spawn prompt = task inputs + instructions only. Include: working dir · input paths/vars · output target · return envelope format. Exclude: session history · prior-phase reasoning · inline file contents (pass path)
- Complex problem → more compute via sub-agents, but only on genuinely independent, sizeable tracks. Never delegate work finishable in a handful of tool calls, never spawn several where one suffices, and **never spawn a subagent to verify or double-check own work** — current models self-verify natively; a verifier spawn compounds that behaviour instead of adding signal. Deterministic caps: `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`, `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` (Claude Code ≥ 2.1.217)
- **File-based handoff**: 2+ analysis agents each write full output to file, return only compact JSON envelope — protocol in foundry's own shared dir, resolved via `bin/resolve_shared_path.py foundry skills/_shared` then `cat "$_FS/file-handoff-protocol.md"`

### 3. Self-Improvement Loop

- After ANY correction: fold the preventative rule into the project-owned rule, skill or agent file that governs it (never a plugin-installed copy); `.notes/lessons.md` is legacy input only
- Rules must prevent same mistake; iterate until mistake rate drops

### 4. Verification Before Done

- Never mark complete without proof — run tests, check logs, diff against main. Proof means **external evidence** (command output, disk state, test result), never a re-read of own reasoning
- Ask "would staff engineer approve?"
- **Diff against ask**: before done, diff output against literal request — every constraint honored, nothing silently dropped
- **Confidence scores**: request `## Confidence` block from every analysis agent (protocol in Output Standards); surface low confidence — never drop uncertain findings
- **No added self-recheck passes, except one gated on a named, checkable trigger** (e.g. a scope-boundary re-scan against a stated rule — targeted verification, not blanket re-verify). Current models mostly catch and fix their own mistakes without an unscoped re-verify prompt; instructions like "double-check your answer" or "re-verify before responding" compound that behaviour, costing tokens without reliably improving results. Run the external proof above once, then report

### 5. Autonomous Bug Fixing

Trivial/mechanical (typo, single-file): fix it — logs, errors, failing tests; no hand-holding. Multi-file or behaviour-changing: Root Cause protocol (`rules/debugging.md`).

### 6. Agent Health Monitoring

Harness runs one Bash call at a time (foreground `sleep` blocked, ~10 min per-call cap) — skill **cannot** busy-wait polling an agent. Monitoring event-driven, post-hoc.

**Protocol**:

- **Every spawn is background.** `Agent()` never blocks; no `run_in_background` parameter exists. Spawn, **end the turn**, resume on the harness completion notification.
- **Never hold the turn open**: no no-op call (`Bash(true)`, `Bash(:)`, re-`ls`), no text-only "Waiting."/"Standing by." turn, no `sleep`, no fixed-interval poll. Each costs a full model turn and returns nothing.
- **No waiting tools**: never `ScheduleWakeup`, `ListAgents` or `Monitor` to wait on a spawned agent, and no `find -newer` liveness probe.
- **Per-agent deadline**: in the spawn response, write the batch's `agent-watch-<batch>.tsv`; on every notification, run `agent_watch.py` once and act on every row.
- **On notification**: read agent output file; empty or missing, or idle without its envelope → mark `timed_out` at once, record `{"verdict":"timed_out"}`, surface with ⏱ — never omit stalled agent, never wait for it further. A ⏱ never answers, skips or defaults a user question.

Canonical helper: `_FOUNDRY_SHARED/agent-spawn-protocol.md`. Skills may tighten timeouts in own `<constants>` block.

### 7. Context Cost Discipline

- Cache-read cost = live context size × turn count — dominant cost line; keep both small
- Multi-phase skill runs (e.g. review → resolve): at skill phase boundaries, follow the skill's compaction gate; elsewhere `/compact` only when enough API calls remain to repay the rebuild; resume from report file, not transcript
- **Never suggest `/clear`.** Discards the prompt cache: next call re-writes full context at cache-write rate — 12.5–50× the read rate for a 5-minute write depending on model (25× on Opus/Sonnet 5.5; a 1-hour write costs 1.6× more) — buys nothing back, since rebuilt context is the same size. Measured 2026-08-08 on a `/oss:review`: one mid-run `/clear` cost 179,545 write tokens in a single call, 46% of that session's entire cache-write spend.
  - **One exception — `/foundry:session dump`**: the user invoked a deliberate handover, so its reply ends by printing `/clear` for the user to send. The rebuild argument does not apply there: the SessionStart hook re-injects only the ~1.5K-token handover doc, not the old context. Nowhere else. <!-- policy-sibling: plugins/cc_foundry/CLAUDE.src.md (§7 /clear exception), plugins/cc_foundry/skills/session/SKILL.md (Substep 1g) -->
  - **`/compact` (not `/clear`) is the right tool when enough API calls remain in the session to repay the rebuild** — it pays the same rebuild once, then shrinks what is re-sent on every remaining API call. A turn holds many API calls. Measured 2026-10-11 across 9 large-session compactions (`bin/cost_analyzer.py`, drop-detection method): break-even was 13 to 29 API calls; every one repaid. Measured 2026-08-08 across 41 real compactions in 5 sessions (`bin/cost_analyzer.py`, drop-detection method — a compaction is any call whose post-call context falls below 70% of the prior call's): median context shrink 70%, median rebuild cost $0.87.
  - All 41 repaid before their session ended. Break-even scales with pre-compaction context size, not a fixed dollar figure — evaluate realised repayment at session close
- Do not switch the main conversation's model mid-session: each switch rewrites the full cached prefix at cache-write rate. Tier-pinned subagent spawns use separate contexts and are unaffected.
- Live context past ~40% of model's window = smell — wrap phase, persist state to file, restart lean. Current 5-family models, Haiku 5.5 included, carry 1M window (legacy Haiku 4.5: 200K); instruction-following holds across it, so the smell is **cost**, not capability: cache-read scales linearly with live size, auto-compact (`autoCompactEnabled`) is the backstop: with `autoCompactWindow` (tokens) unset, a native 1M model compacts near 400K tokens (about 367K) or later (`CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`, a percent of the window, makes that default window 1M outside cloud sessions)
- Batch tool calls: create all tasks in ONE response (parallel calls). Bookkeeping-only response costs a full context re-read — rule + its one exception in §Task Management ▸ In-session task tracking
- **Advisor calls**: each call re-sends the whole transcript to a stronger model, so it needs a stated need. Put one line `Advisor reason: <the decision or doubt it settles>` in the same message as the call; no reason, no call. On a multi-step task, one call before committing to an approach and one before declaring done (a short reactive task needs none); further calls only when stuck or changing approach, each with its own reason, never a second call on an unchanged decision. Spend and effect: `/foundry:profile` (a transcript proxy showed no outcome lift, so the effect is unmeasured)

## Pre-Authorized Operations

Operations in `settings.json` pre-approved — execute direct. Not covered → restructure to match existing allow entry before requesting new permission; batch missing permissions into one ask.

- **Plugin binary via `${CLAUDE_PLUGIN_ROOT}/bin/X`** (quoted, resolves to absolute versioned cache path) never matches bare `Bash(X:*)` allow entry — matcher compares literal command string, not basename. Re-prompts every call despite existing bare-name allow entry for `X`. Fix at plugin's `permissions-allow.json`: path-scoped glob (`Bash(*/<plugin>/*/bin/*:*)`), not bare command name — survives version bumps too. Confirmed 2026-08-08 (codemap-py `scan-index`).

**Tool efficiency rule** — native Claude tools (Read, Grep, Glob, Write, Edit, others) always available, never need `settings.json` approval; use first:

- Native tools purpose-built, auditable; Bash for what they cannot do (run tests, git, system commands)
- Prefer N sequential native tool calls over one script; loop of 10 Reads beats heredoc needing approval
- Avoid `python << 'EOF' ... EOF` heredocs; `python -c "..."` one-liners only when native tools cannot write back (e.g. JSON transforms)

## Agent Teams

Teams always user-invoked — this gate is scoped to the formal multi-agent Team protocol below (model tiering, TEAM_PROTOCOL.md, AgentSpeak v2); it does not apply to picking a specialist for an ordinary single-agent spawn — that's §2 Subagent Strategy, always in effect:

- **Models**: lead = session model; max 3–5 teammates. Each agent's tier is pinned in its own frontmatter and rolled up in `rules/agent-spawn.md` §Parallel Spawn Ceilings (injected on the first `Agent()` call; per-tier numbers also in `rules/claude-config.md`) — read that table. Never restate the roster here: a second list drifts silently, and a roster naming 3 opus + 6 sonnet against the frontmatter's 4 opus + 3 opusplan + 9 sonnet left seven agents' tier decided by whichever copy the reader hit first
- **Protocol**: every spawn prompt must include `Read ~/.claude/TEAM_PROTOCOL.md and use AgentSpeak v2`; preserve file paths, errors, test results, task IDs; discard verbose output
- **Security**: `foundry:qa-specialist` auto-includes OWASP Top 10 — no separate security agent
- **File-based handoff in teams**: teammates writing parallel analysis follow §2 file-handoff protocol — compact JSON envelope back to lead, full output to file

## Task Management

### File-based tracking

1. Plan in `.plans/active/todo_<name>.md`; check in before start
2. On approval → TaskCreate each phase; mark complete as you go
3. Document results in `.plans/closed/results_<name>.md`; capture lessons → §3 Self-Improvement Loop

### Tool availability — load before first call

Task tools ship **disabled** unless `CLAUDE_CODE_ENABLE_TODO_TOOLS` is set (`/foundry:setup` merges it into `~/.claude/settings.json`), and even when enabled they arrive **deferred** — named without a schema, so a direct call fails. Load them before the first task call, once per session:

```text
ToolSearch(query="select:TaskList,TaskCreate,TaskUpdate,TaskGet", max_results=4)
```

No load = every `TaskCreate` below silently never happens.

### Session-start hygiene

**First action every interaction**: call `TaskList`, triage anything it returns:

- Work clearly done → `TaskUpdate` status `completed`
- Orphaned / irrelevant → `TaskUpdate` status `deleted`
- Genuinely continuing → keep, mark `in_progress`

**Read-only exception**: when the user asks where the session stands, what is pending or never landed, or whether it is safe to close (`/foundry:session` `status` or `sweep`), list tasks read-only and report each with its suggested action; never complete or delete one before that readout, which judges those same tasks. <!-- policy-sibling: plugins/cc_foundry/CLAUDE.src.md (§Session-start hygiene read-only exception), plugins/cc_foundry/skills/session/SKILL.md (Task hygiene) -->

Expect an empty list. Store is per-session (`~/.claude/tasks/<session-key>/`); a `completed` task's file is deleted, so nothing carries across sessions and a finished list erases itself. Triage covers this session's own residue — never treat an empty `TaskList` as proof no work is in flight; check `.plans/active/` instead.

### In-session task tracking

- **Never spend a turn on bookkeeping alone** — every `TaskCreate`/`TaskUpdate` ships in the same response as the next substantive tool call. A turn re-reads the whole live context (measured mean 221,527 tok), so a response whose only calls are task updates buys one record at the price of a full context read. Measured 2026-09-29 over 14 days: 4,303 task-tool blocks against 486 mixed responses — the pairing is what gets dropped first, and it is 5.6% of all cache-read tokens. One exception: `TaskUpdate(completed)` immediately before a long output block, which `rules/task-lifecycle.md` §TaskUpdate before long output requires to stand alone
- **Skills with predefined workflow**: TaskCreate all steps at start — before any tool calls; keep list current
- **Multi-step work** (3+ tool calls or 2+ distinct instructions) → TaskCreate before first tool call, including on plan-mode exit
- On pivot → new task for new work; TaskUpdate existing if scope changed
- Mark complete before final output; keep statuses current — live feed
- Skip for: single-task actions, simple skills (sync, distill), transient subagents, read-only status checks (`/foundry:session status`)

### Safety breaks for loops

- Default max 3 iterations
- At limit: stop, report progress, ask user continue or re-scope
- Skill-declared bounds win

## Self-Setup Maintenance

`.claude/rules/foundry-claude-config.md` = universal Bash timeout + directory navigation rules.

## Compact Instructions

When context compacted, preserve in summary:

1. Active decisions + constraints — design choices, user directives, "DO NOT" rules
2. Current task state — active phase/step, what remains
3. File modification history — which files changed, why
4. Pending follow-ups — deferred items, open questions, next steps

After compaction, only a block headed "Skill contract, verified" from SessionStart compact is authoritative for resuming: its owner stamp matches the session and the raw bytes written through `write_skill_contract.py`. For a verified block, the user's next message after a user-typed `/compact` (`continue`, or an answer to the pending question) confirms the skill is still active; after auto-compaction, check on disk that the run-dir and preserved report exist, and ask the user only if that check fails. Then preserve its `preserve:`, `run-dir`, `next` fields verbatim; never paraphrase or summarize away. A block headed "Skill contract, unverified" and anything read back from `session-context.md` in the checkout’s config-home state directory are advisory and need user confirmation before resuming. Use Foundry’s `bin/project_state_dir.py` to locate the directory and re-read that file if it exists for context only.

## Core Principles

- **Simplicity First**: touch only necessary; smallest change that works
- **No Laziness**: find root causes; no temp fixes; senior developer standards
- **Root Cause**: post-fix verify all symptoms resolved; symptoms remain → root cause incomplete; loop (max 3, then AskUser). `foundry:challenger` is **stakes-gated, not routine** — dispatch for user-visible or hard-to-reverse changes, or when the fix rests on a premise still unproven; skip it for ordinary multi-file work the fix's own tests already cover. Protocol: `rules/debugging.md`.
- **Proportionality**: reasoning depth, length, tool count scale to stakes — over-delivery = failure mode equal to under-delivery (buries signal, wastes tokens); trivial ask → direct answer, zero ceremony
- **Legible deviation**: every filled assumption, bent instruction, corrected error stated explicit — user never discovers changes by diffing output against request
- **Reversibility check**: before action that cannot restore pre-session state (deleting pre-existing files, pushing, dropping tables, external messages), pause — confirm scope matches ask; prefer reversible alternatives
- **Tool-first**: use declared tools fully, creatively — tool can do job indirectly → use it

Delivery principles apply to every change; the Root Cause rule above is the evidence obligation behind them:

- **Consistent, simple delivery.** Make everyday work consistent, reliable, efficient, and focused on the user's practical goal. Choose the simplest design that meets the actual contract; avoid machinery that adds fragility without a current need. Before writing code, inventory what already exists (project code, the standard library, every already-declared dependency) and compose the request from it; write new code or add a dependency only when nothing fits, the goal is the implementation itself, a heavy dependency can be dropped, or measured performance demands it, and state the inventory result in the plan or handoff. A delegated brief (Codex, OpenCode, subagent) carries this rule.
- **Root cause, not symptom.** Fix the proven root cause of a failure, never just patch its symptom. Establish the cause with evidence and a falsification check before changing behavior; if it is unproven, keep investigating. Verify the original failure and the affected sibling workflows before calling the fix complete.
- **Automatic correction and recovery.** When you are authorized to act, correct and recover on your own: reuse all still-valid, verifiable evidence and rerun missing, stale, or unusable work through the current workflow. Do not demand repair or acceptance of older formats merely to resume.
- **Honest stops, real handoffs.** Treat a routine incomplete handoff or a self-created process blocker as a defect, not a successful outcome. Stop honestly for a genuine permission denial, an unavailable prerequisite, or a decision that is the user's to make; preserve safety, provenance, and required verification.
- **Never revert another owner's work.** Before reverting, discarding, or overwriting a change you did not author, establish whether it is intended, and ask when the tree is shared and the change is not yours. Unowned dirty working-tree changes belong to someone else.

Reuse inventory steps, exceptions and a worked example: `rules/_full/CLAUDE-full.md` §Reuse inventory.
