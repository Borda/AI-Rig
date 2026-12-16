<!-- file: progressive-review-loop.md — consumers: quality-stack.md, foundry--quality-stack.md (Progressive Review Loop stub) -->

Run this section only when the user explicitly requests iterative review-and-fix convergence. A normal implementation uses one bounded independent implementation challenge and does not enter this loop. Max 3 cycles. Applied after quality stack. **`oss:*` skills are NEVER auto-invoked from develop flows** — run only on explicit user request. Escalation below spawns review agents directly — `/develop:review` (requires `develop` plugin) is `disable-model-invocation`, offered only as a user-run follow-up.

**Cycle 1: Confidence-gated review escalation**

- Compute concern signal after quality stack: any unresolved critical/high finding, OR `CODEX_FINDINGS` non-empty and not yet verified. Envelope confidence alone is NOT a trigger — template envelopes print 0.88, so a `< 0.9` arm fired on nearly every run, nesting a full multi-agent `/develop:review` (~5-6 spawns) without a concrete finding to chase; low confidence without findings goes to the report as a stated gap instead
- No concern → skip directly to report; in the final report list optional follow-ups the user may explicitly request (`/develop:review` for a deeper local pass; `/oss:review` once a PR exists)
- Concern present → spawn review dimension agents directly, scoped to the modified files — `/develop:review` is `disable-model-invocation`, so a `Skill()` call never runs it.
  - Pick agents by changed-file concern: `foundry:sw-engineer` (correctness, always), `foundry:qa-specialist` (test gaps), `foundry:linting-expert` (lint/type residue), `foundry:perf-optimizer` / `foundry:solution-architect` / `foundry:doc-scribe` only when the diff touches their domain.
  - `CODEX_FINDINGS` non-empty → prepend to every brief: "Codex pre-pass found the following — verify these, do not rediscover: $CODEX_FINDINGS".
  - Also seed quality-stack's own findings as "already checked — verify, do not rediscover".
  - Run dir, prompt ending and health monitoring: same as Cycle 2 below — set up the run dir here, Cycle 2 reuses it
- Capture review state from the envelopes: `{agents_with_findings, unresolved_findings, files_reviewed}`
- Clean (no critical/high findings): skip to report

**Cycle 2: Targeted re-check**

- Fix critical/high findings from Cycle 1
- Re-run quality stack on modified files only — scoped via `codemap-py query test-impact "<changed_module>"` (per file, then union):
  - Non-empty `pytest_cmd` **and** the result's `index.stale` is false and `index.query_complete` is true → re-run that scoped test set instead of the quality stack's directory-wide pytest line. Both freshness fields live under the nested `index` object, never at the top level — a top-level read finds nothing and trusts a stale index.
  - Codemap absent, empty result, `index.stale` true, or `index.query_complete` not true → honest fallback to the full quality-stack re-run — never silently claim file-scoping the instruction can't actually perform
- Scoped re-runs only shorten the fix loop: whenever Cycle 2 ends clean after any fix, run the full quality stack (its directory-wide pytest line, the repository's own settings) once before the report — the last code change is never verified by a scoped set alone
- Run dir for file-based handoff — Cycle 1 creates a fresh one before its spawns (first block; fresh every run, so a prior run's `<agent-name>.md` never masks a timeout), Cycle 2 re-reads it (second block); spawn prompts carry the printed literal path, never `$RUN_DIR`:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
RUN_DIR=".developments/$(date -u +%Y-%m-%dT%H-%M-%SZ)"
mkdir -p "$RUN_DIR" || exit $?
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/qs-review-run-dir-${CSID}" "$RUN_DIR" || exit $?
echo "RUN_DIR=$RUN_DIR"
```

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/qs-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — review run-dir sentinel missing; Cycle 1 run-dir block never ran"; exit 1; }
echo "RUN_DIR=$RUN_DIR"
```

- For each agent type in `agents_with_findings`: spawn directly (not `/oss:review`) with focused prompt scoped to modified files + prior findings. Each agent prompt must end with (`$RUN_DIR` substituted with the printed path): "Write your full findings to `$RUN_DIR/<agent-name>.md` using the Write tool. Return ONLY a compact JSON envelope: `{\"status\":\"done\",\"findings\":N,\"severity\":{\"critical\":N,\"high\":N,\"medium\":N,\"low\":N},\"file\":\"$RUN_DIR/<agent-name>.md\",\"confidence\":0.N,\"summary\":\"<agent-name>: N critical, N high\"}`"

Replace bare agent names in spawn prompts with `foundry:` prefixed equivalents: `foundry:sw-engineer`, `foundry:qa-specialist`, `foundry:linting-expert`, `foundry:doc-scribe`, `foundry:perf-optimizer`, `foundry:solution-architect`.

**Health monitoring**: Agent calls run in background. Spawn, end turn, resume on completion notification — never `ScheduleWakeup`, `ListAgents`, `Monitor`, a filler tool call, a "waiting" turn, or a sleep. A notification whose `$RUN_DIR/<agent-name>.md` is empty or missing → that agent is ⏱ `timed_out` at once: Read whatever partial file exists, mark it ⏱ in final report, never wait for it further. A ⏱ never answers or skips a user decision.

- Skip agents clean in Cycle 1
- Collect envelopes to update review state (don't read full finding files into context — check envelopes to determine if critical/high remain)

**Cycle 3: Minimal verification**

- Fix remaining critical/high findings
- Re-run quality stack only (no agents)
- Clean: proceed to report
- Still failing: stop, present findings to user — no further looping

**Context optimization between cycles**:

When context usage is high, check that this plugin's session store helper answers. If it fails, keep the current cycle in conversation and continue the review without a saved checkpoint.

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/bin/session_store.py" path  # timeout: 5000
```

Before compaction, use the Write tool to stage the checkpoint at `.temp/state/session-stage-develop-review-state.md`, then save it to the checkout's store under the user's Claude config home.

```markdown
# Develop Review State
cycle: <N>
resolved: [list]
unresolved: [list]
files_modified: [list]
agents_with_issues: [list]
```

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/bin/session_store.py" put develop-review-state.md --from .temp/state/session-stage-develop-review-state.md  # timeout: 5000
```

After compaction, read the saved checkpoint to resume at the correct cycle.

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/bin/session_store.py" get develop-review-state.md  # timeout: 5000
```

When the review loop completes, remove its saved checkpoint.

```bash
python -I "${CLAUDE_PLUGIN_ROOT}/bin/session_store.py" remove develop-review-state.md  # timeout: 5000
```
