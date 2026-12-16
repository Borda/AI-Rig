# Preflight Helpers

Shared preflight protocols for develop skills. Read + run relevant section(s) per active flags.

## Codemap Preflight

**If `CODEMAP_ENABLED=true`**: no-op — `codemap_resolve.py` confirmed `codemap-py query` on PATH, index present before setting `CODEMAP_ENABLED=true`.

## --plan Path Extraction

Run when skill accepts `--plan <path>` flag. Sets `$PLAN_FILE`.

In the same Bash call, first run the calling skill's invocation-input read block to load `ARGUMENT_BLOB` from its printed `Invocation input file` path. Do not run the parser with a shell-substituted invocation or rely on a variable from an earlier Bash call.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
[ "${ARGUMENT_BLOB+x}" = x ] || { echo "! BLOCKED — invocation input not loaded; run the calling skill's input-file read block in this Bash call first"; exit 1; }
# --keep-state: no eval; --inlined: runs mid-skill, the calling skill's contract stays
python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py" --flags worktree --value-flags plan --keep-state dev-preflight --inlined -- "$ARGUMENT_BLOB" >/dev/null;  # timeout: 5000 — both --plan spellings
IFS= read -r PLAN_FILE < "${TMPDIR:-/tmp}/dev-preflight-plan-${CSID}" 2>/dev/null || PLAN_FILE=""
if [ -n "$PLAN_FILE" ] && [ ! -f "$PLAN_FILE" ]; then
  echo "! BREAKING — plan file not found: $PLAN_FILE"
  echo "Fix: pass an existing plan path via --plan <path> or --plan=<path>"
  exit 1
fi
# persist so later cross-Bash-call reads (compaction-contract boundaries in feature/fix/refactor) resolve it — shell var is lost between Bash() calls
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-plan-file-${CSID}" - <<< "$PLAN_FILE" || exit $?
python -I "$PLUGIN_ROOT/bin/plan_hash.py" record -- "$PLAN_FILE"  # timeout: 5000 — .plans/ is gitignored; hash lets Final Report detect mid-build edits (empty path clears a stale hash)
```

## Team Spawn Template

Spawn prompt template for foundry:sw-engineer teammate spawns. Replace `[ROLE_PHRASE]` and `[FILE_SLUG]` with skill-specific values before inserting. Each `Agent()` call sets `name` (e.g. `fix-hypothesis-a`) and `description` (3–5 words of scope) and opens prompt line 1 with the teammate's delta (`[TASK_DELTA]`, e.g. `Investigate root-cause hypothesis [N].`); the shared `[ROLE_PHRASE]` and boilerplate follow line 1. debug and fix run 2-3 hypothesis investigators in parallel in the caller's tree (no worktree isolation, so their reports land where the lead reads them): keep the `Read-only investigation` line verbatim for them; feature and refactor teammates are writers — drop that line.

Output filenames are per-skill contracts — the consumer skill's spawn prompts and completion-check/gate expressions are the source of truth; this table mirrors them. Never invent a different shape from the generic `[FILE_SLUG]-[N]-[timestamp]` pattern below — feature's Wave-1 gate and each completion-check glob key on these exact names:

| skill | `[ROLE_PHRASE]` | output file(s) |
| -- | -- | -- |
| debug | `[symptom]` | `.temp/develop/[TS]/debug-hypothesis-[N]-[TS].md` (N = 1..3) |
| feature | `[feature description]` | `.temp/develop/[TS]/feature-[agent-name]-[TS].md` (agent-name = sw-engineer, qa-specialist, doc-scribe) |
| fix | `[bug description]` | `[RUN_DIR]/fix-hypothesis-[N]-[TS].md` (N = A, B — hypothesis letters serve as `[N]`) |
| refactor | `[refactor goal]` | `[RUN_DIR]/refactor-[agent-name].md` (agent-name = qa-specialist, sw-engineer; no timestamp — completion check globs `-type f`) |

```
[TASK_DELTA]
You are a foundry:sw-engineer teammate working on: [ROLE_PHRASE].
Read ~/.claude/TEAM_PROTOCOL.md — use AgentSpeak v2 for inter-agent messages.
Your hypothesis: [hypothesis N]. Investigate ONLY this root cause.
[debug/fix hypothesis investigators only] Read-only investigation: never edit, create or delete tracked files and never run `git stash`, `git checkout`, `git reset` or `git restore` — sibling investigators share this working tree; run reproduction probes in a `mktemp -d` copy or under the run directory; write only your analysis file.
Report findings to @lead using deltaT# or epsilonT# codes.
Compact Instructions: preserve file paths, errors, line numbers. Discard verbose tool output.
Task tracking: do NOT call TaskCreate or TaskUpdate — the lead owns all task state. Signal your completion in your final delta message: "Status: complete | blocked — <reason>".
Write your full analysis to .temp/develop/[timestamp]/[FILE_SLUG]-[N]-[timestamp].md using the Write tool (use the run-dir timestamp provided in your spawn context, not a new timestamp). Return ONLY compact JSON: {"status":"done","file":"<path>","findings":N,"confidence":0.N,"summary":"<one-line description of what found/done>"}.
```
