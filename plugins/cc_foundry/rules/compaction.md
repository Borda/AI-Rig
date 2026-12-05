---
description: Compaction contract — verbatim skill state survival across auto-compact via .temp/state/skill-contract.md
paths:
  - '**'
---

## Compaction Contract

### Verbatim-file principle

Must-keep details (run-dir, task IDs, key decisions, report paths) go in `.temp/state/skill-contract.md` — not relied on in prose summary. The PreCompact hook (`task-log.js`) reads the project-local contract and appends only the owner-verified contract file **verbatim** to `session-context.md` in the checkout’s config-home state directory. Unverified and foreign-session contracts are not saved.

Foundry’s `bin/project_state_dir.py` prints the checkout’s state directory under `<Claude config home>/state/projects/`. The config home is `CLAUDE_CONFIG_DIR` when set, otherwise `~/.claude`. The directory key uses the resolved checkout path, so each linked worktree has its own store and a moved or renamed checkout starts with an empty store. There is no automatic migration.

Prose Compact Instructions remain best-effort. Don't over-promise zero loss for anything not in contract.

### When and where to refresh

Refresh at boundary **after** expanding phase (parallel fan-out, iteration loop, large gather), **before** next phase starts. Not after every step.

Block format and placement rule: see `compaction-contract.md`.

Hooks fire on auto or typed `/compact`; skills cannot self-compact. Compaction timing best-effort; only verbatim survival of *whatever contract exists* is deterministic.

**Idle gates are the expensive boundary.** An `AskUserQuestion` the user may leave open for hours outlives the prompt-cache TTL; the next turn then rewrites the whole live context at write rate (12.5–50× read by model, more for a 1-hour write). Measured across review/resolve sessions: cold starts were 40–44% of all cache-write tokens, single rewrites of 240k–320k tokens. A skill cannot compact itself, so at every gate expected to idle it (1) refreshes the contract so a mid-wait `/compact` is lossless, and (2) appends one hint line to that `AskUserQuestion`'s `question` text: `` Long wait? `/compact` now — <state> saved at <path>, resume lossless. `` Never as reply prose before the call — on models such as Opus 5.5 and Sonnet 5.5, text written before a tool call can come back as an empty progress update, and Bash stdout is not reliably shown either; the question text is always rendered. The resumed skill re-reads its report/state files, never the transcript.

> Manual sibling: `/foundry:session dump` before an explicit `/clear`. The automatic skill contract saves in-flight phase state in `.temp/state/skill-contract.md`. An explicit handover saves the plan, decisions, lessons, files table and open loops under `session/` in the checkout’s config-home state directory. Use each only for its own trigger and payload.

### `keep:` semantics

Skills accepting `[--keep "<items>"]` append user's string verbatim to contract's `preserve:` line at Step 0. Free-form text; skill documents it in `argument-hint`. Optional per-invocation user preserve list — see skill-specific `<compaction>` block for details.

### Clear on completion

Delete `.temp/state/skill-contract.md` at skill completion. Hook appends whatever file holds — skill that forgets to clear leaks stale preserve items into later unrelated compaction. Clearing is mandatory, not optional.

### Stale-contract caution

If skill crashes before clearing, `.temp/state/skill-contract.md` persists. Mitigation: at Step 0, delete any pre-existing contract file before writing first boundary contract.
