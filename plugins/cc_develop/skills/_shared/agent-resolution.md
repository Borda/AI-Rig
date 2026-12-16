## Agent Resolution

> **Foundry plugin check**: run the block below — exit 0 = foundry available through its active install record. This probe accepts the `borda-ai-rig` marketplace slug only; a different marketplace slug or a `--plugin-dir` session without a registry entry uses the fallback. Cache directories or a local source tree alone do not establish availability. Missing install record or agent file → use the fallback below; an explicit foundry dispatch failure also uses that fallback.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
FOUNDRY_PATH=$(python -I "$PLUGIN_ROOT/bin/get_plugin_install_path.py" borda-ai-rig foundry 2>/dev/null) && [ -n "$FOUNDRY_PATH" ] || exit 1
[ -f "$FOUNDRY_PATH/agents/sw-engineer.md" ]
```

Foundry **not** installed → substitute `foundry:X` with `general-purpose`, prepend role + `model: <model>` to spawn call:

| foundry agent | Fallback | Model | Role description prefix |
| -- | -- | -- | -- |
| `foundry:sw-engineer` | `general-purpose` | `opus` | `You are a senior Python software engineer. Write production-quality, type-safe code following SOLID principles.` |
| `foundry:qa-specialist` | `general-purpose` | `sonnet` | `You are a QA specialist. Write deterministic, parametrized pytest tests covering edge cases and regressions.` |
| `foundry:perf-optimizer` | `general-purpose` | `opus` | `You are a performance engineer. Profile before changing. Focus on CPU/GPU/memory/IO bottlenecks in Python/ML workloads.` |
| `foundry:doc-scribe` | `general-purpose` | `sonnet` | `You are a documentation specialist. Write Google-style docstrings and keep README content accurate and concise.` |
| `foundry:linting-expert` | `general-purpose` | `sonnet` | `You are a static analysis specialist. Fix ruff/mypy violations, add missing type annotations, configure pre-commit hooks.` |
| `foundry:solution-architect` | `general-purpose` | `opus` | `You are a system design specialist. Produce ADRs, interface specs, and API contracts — read code, produce specs only.` |
| `foundry:challenger` | `general-purpose` | `opus` | `You are an adversarial reviewer. Challenge the proposed plan or design across 5 dimensions: Assumptions, Missing Cases, Security Risks, Architectural Concerns, Complexity Creep. Apply a refutation step — try to disprove each challenge before keeping it. Report only challenges that survive refutation.` |

Skills with `--team` mode: team spawning works with fallback agents, output quality lower. Apply fallback only for agents skill actually dispatches.

Substituting `general-purpose`: prepend the role and target model from the table to the spawn prompt: `"Act as <role>. Use <model> quality reasoning."` — else inherits session model.

A separately spawned `general-purpose` challenger satisfies the independent plan or implementation challenge when it receives only the scoped plan/diff, acceptance criteria and relevant evidence, never the implementation conversation. Apply the same challenge criteria and finding validation as `foundry:challenger`. Label the Final Report `Independent challenge: general-purpose (foundry:challenger fallback)` with its actual result and coverage limits; missing, timed-out or incomplete output remains a coverage gap, never a passed challenge.

## Challenger Codex quota signal

A `foundry:challenger` spawn runs its own Codex cross-check, and a peer out of credits fails every later Codex call of the run.

Applies to feature, fix and refactor runs, whose quality stack calls Codex later; plan and debug runs make no later Codex call, and `/develop:review` records the stop in its `codex.md` instead.

- The reply signals the stop in one carrier. An envelope, when present, decides alone through its top-level `"codex_blocked": "quota"` key; without a demanded envelope, only a `⚠ codex-blocked:quota` line counts, and only as the first non-blank line under the reply's first `## Codex Cross-Check` heading outside any code fence. The challenger decided it from its incident file's `fault`; never infer it from other report text.
- On that signal, add the line `codex-blocked:quota` to the next `$DEV_DIR/checkpoint.md.rec` record, in the same Write as any pending `step:` line (never a second Write over it), and append it with `append_ledger.py` in the next Bash block.
- `foundry--quality-stack.md` §Codex Quota Stop then keeps every later `bridge:*` call off and adds `--no-codex` to every later challenger prompt. No question is added.
- A `general-purpose` fallback challenger runs no Codex and never signals.

## Agent waits — no polling, per-agent deadlines

<!-- policy-sibling: plugins/cc_oss/skills/resolve/SKILL.md (§Agent wait discipline — same agent_watch.py contract), plugins/cc_research/skills/_shared/agent-resolution.md (§Agent waits — no polling) -->

Every `Agent()` spawn runs in the background. Waiting on one is **never** a tool call:

- **Never** `Bash(true)`, a "waiting" line, or a sleep to hold the turn open — and never call `ScheduleWakeup`, `ListAgents`, or a `Monitor` loop to wait for agents: the notification is the only resume signal. No fixed-interval polling and no liveness probe (`find -newer` or similar) — the deadline file below is the only liveness mechanism.
- **Arm a deadline per agent.** Before the first spawn of the run, the arm block below creates this run's watch directory (it can ride with any earlier real call). In the same response as each spawn batch, write `<WATCH_DIR>/agent-watch-<batch>.tsv` with the Write tool — one row per agent, `<name>\t<deliverable path, or - for an envelope-only agent>\t<deadline seconds>`. The file's write time is the spawn time, so no clock value is ever typed. A re-spawn of a batch rewrites its file.
- **Spawn turn names what is in flight.** End the spawning turn with one line naming each agent in flight and its deliverable — the user never has to ask whether a run is still waiting.
- **Check once per wake-up.** On every completion or idle notification — and whenever the user writes while agents are open — run the check block once before acting on any agent output, and act on every row: `done` → consume it · `timed_out` → ⏱ `timed_out` now · a row whose notification arrived but which is still `pending`/`awaiting-envelope` (finished or idle without its deliverable) → ⏱ `timed_out` now, never wait for it further · rows still open with no notification → end the turn. Before ending it, print one status line per name in the check's top-level `pending` list — agent, batch, `elapsed_s` since spawn and `seconds_left` to its deadline — so in-flight progress stays visible. Never leave a stalled agent for the user to notice: a run the user returns to already shows every ⏱.
- **A ⏱ only informs.** It never answers, skips, or defaults a user question, and never counts as a clean result. A timed-out analysis or test-writing agent's deliverable is produced inline by the lead. A timed-out `foundry:challenger` is never read as "no findings": invoke `AskUserQuestion` once — (a) retry the challenge once · (b) proceed unchallenged, ⏱ recorded in the Final Report · (c) abort.

| Batch | Spawn sites | Deadline (s) |
| -- | -- | -- |
| `scope` | feature/refactor/fix/debug/plan Step 1 `foundry:sw-engineer` analysis | 1800 |
| `challenge` | `## Challenger gate` `foundry:challenger` (feature, refactor, fix, debug, plan Step 4) | 900 |
| `tests` | refactor Step 3 characterization / fix Step 2 Part B reproduction `foundry:qa-specialist` | 1200 |
| `team` | team-mode teammates (refactor, fix, debug, feature) | 1800 |
| `review` | `/develop:review` Step 3 spawn units and Agent 0 | 900 |
| `verify` | `/develop:review` Step 4 cross-validation verifiers | 900 |
| `consolidate` | `/develop:review` Step 5 consolidator | 900 |
| `other` | any other spawn | 900 |

Arm — once per run, before the first spawn (prints the absolute `WATCH_DIR` the Write tool needs):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WATCH_DIR < "${TMPDIR:-/tmp}/dev-agent-watch-dir-${CSID}" 2>/dev/null || WATCH_DIR=""
[ -n "$WATCH_DIR" ] || { WATCH_DIR="$PWD/.temp/develop/agent-watch-$(date -u +%Y-%m-%dT%H-%M-%SZ)"; python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-agent-watch-dir-${CSID}" "$WATCH_DIR" || exit $?; }
mkdir -p "$WATCH_DIR" && echo "WATCH_DIR=$WATCH_DIR"  # timeout: 5000
```

Check — once per wake-up:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WATCH_DIR < "${TMPDIR:-/tmp}/dev-agent-watch-dir-${CSID}" 2>/dev/null || WATCH_DIR=""
[ -n "$WATCH_DIR" ] || { echo "! BLOCKED — agent-watch dir sentinel missing; run the arm block before spawning"; exit 1; }
python -I "$PLUGIN_ROOT/bin/agent_watch.py" --state-dir "$WATCH_DIR"  # timeout: 5000
```

A deadline is enforced at the next wake-up — another agent's notification or a user message — since nothing else can wake a waiting run; the check then reports every agent past its deadline at once.
