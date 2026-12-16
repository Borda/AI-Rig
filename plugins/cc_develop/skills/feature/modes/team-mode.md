<!-- file: team-mode.md — consumers: plugins/cc_develop/skills/feature/SKILL.md (## Team Mode Branch, gated on TEAM_MODE=true) -->

# Feature — Team Mode Protocol

Loaded only when `TEAM_MODE=true`. Runs Step 1 inline (teammates need scope context), then spawns teammates for Steps 2-4 in two waves. After synthesis run only the closing blocks named at the end of this file, then exit — do not continue to solo Steps 1-4.

Team-protocol guard, shared by every develop team mode — run first, before Step 1 or any run-dir: printed `! BLOCKED` → stop the skill and relay that line as the final reply; never fall back to solo, never spawn teammates told to read a missing file.

```bash
# timeout: 5000
[ -f ~/.claude/TEAM_PROTOCOL.md ] || { echo "! BLOCKED — --team needs ~/.claude/TEAM_PROTOCOL.md, written by /foundry:setup (requires foundry plugin); run /foundry:setup, or re-run without --team"; exit 1; }
echo "✓ TEAM_PROTOCOL.md present"
```

Run Step 1 scope analysis inline (same as solo Step 1, including its Source Verification subsection) — teammates need orientation context. Then run feature/SKILL.md §Challenger gate against that analysis before any teammate spawn; its proportional decision and explicit overrides apply unchanged. Follow the same blocker resolution, protected-decision and authorized plan hash refresh instructions in that gate. After Step 1, broadcast to teammates: `{feature: <desc>, scope: <modules>, API: <proposed signature>}`.

```bash
# timeout: 5000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/dev_load_shared.py" preflight-helpers.md
```

§Team Spawn Template to get spawn prompt template. Replace `[ROLE_PHRASE]` with feature description, `[FILE_SLUG]` with `feature`. Drop the template's `Your hypothesis: …` line — writer teammates investigate no root cause.

Compute run directory:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/dev_setup_worktree_wrap.py" feature  # timeout: 5000
```

**IMPORTANT**: in spawn prompts below, substitute `$_SPAWN_TS` and `$_SPAWN_TEAM_DIR` with actual computed values from bash block above — literal resolved strings, not shell variable references. Bare `$TS`/`$TEAM_DIR` inside a quoted Agent prompt string will NOT expand; spawned agent receives literal dollar-sign text — path mismatches, false health-monitoring timeouts.

```bash
# timeout: 5000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r TS < "${TMPDIR:-/tmp}/dev-feature-team-ts-${CSID}" 2>/dev/null || TS=""        # re-derive — bash resets between calls
[ -n "$TS" ] || { echo "! dev-feature-team-ts missing — cannot build teammate output paths; aborting team mode"; exit 1; }
IFS= read -r TEAM_DIR < "${TMPDIR:-/tmp}/dev-feature-team-dir-${CSID}" 2>/dev/null || TEAM_DIR=""
_SPAWN_TS="$TS"
_SPAWN_TEAM_DIR="$TEAM_DIR"
[ -d "$TEAM_DIR" ] || { echo "! BLOCKED — team run directory missing"; exit 1; }
DEMO_TEAM_NONCE="$$.$RANDOM.$RANDOM"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$TEAM_DIR/demo-red-nonce" "$DEMO_TEAM_NONCE" || exit $?
echo "DEMO_TEAM_NONCE=$DEMO_TEAM_NONCE"
```

Use `$_SPAWN_TS` (resolved to literal before prompt construction) inside spawn prompt strings — never bare `$TS`.

Resolve the feature skill's absolute `skills/feature/SKILL.md` path from this plugin root and pass it as `<FEATURE_SKILL>` in Teammate 1's prompt. Pass the generated nonce and the absolute `$TEAM_DIR/demo-red-proof` path as resolved literals too; the teammate exports them as `DEMO_TEAM_NONCE` and `DEMO_TEAM_PROOF` only for Step 2's gate. Do not reuse a nonce or regenerate it while waiting for Wave 1.

> **Agent budget** — each teammate costs ~120,851 tok fixed overhead (~73 tool-calls' worth) plus ~12.0 s/call, so work under ~73 calls is cheaper done inline: spawn nothing — work-displacement only; an isolation-motivated spawn (adversarial reviewer, distinct specialist role, model tier, worktree) runs regardless of size. Keep each teammate near ~55 tool-calls; past ~60 they stall without returning an envelope, forcing reconstruction from disk. Every spawn prompt requires an envelope even on exhaustion — `partial: true` plus what was finished.

Spawn teammates in **two serialized waves** — qa-specialist and doc-scribe cannot meaningfully audit/document an implementation that doesn't exist yet; parallel with sw-engineer produces tests against guessed APIs and docs of placeholder structure:

- **Wave 1 — foundry:sw-engineer alone**: spawn Teammate 1 (sw-engineer), end the turn, resume on its completion notification (`Status: complete`).
- **Wave 2 — foundry:qa-specialist + foundry:doc-scribe in parallel**: after Wave 1 returns, spawn Teammates 2 and 3 together. Both receive actual implementation file path from Wave 1's output as input context (resolved via `.temp/develop/$_SPAWN_TS/feature-sw-engineer-$_SPAWN_TS.md`).

<!-- loads: team-spawn-prompts.md -->

Spawn prompts: load full prompt text per teammate via `cat` (not the Read tool — `Bash(cat:*)` grant is version-proof):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
cat "$PLUGIN_ROOT/skills/feature/templates/team-spawn-prompts.md"  # timeout: 5000
```

Summary below:

- **Teammate 1 — foundry:sw-engineer (model=opus)**: implement feature (Steps 2-3: demo test, TDD loop); edit source and create primary red-green test files under `tests/` as scoped in the canonical prompt; write to `.temp/develop/$_SPAWN_TS/feature-sw-engineer-$_SPAWN_TS.md`; return compact JSON with the demo evidence required by that prompt.
- **Teammate 2 — foundry:qa-specialist (model=sonnet)**: add edge-case/regression/security tests; edit `tests/` only, not source; write to `.temp/develop/$_SPAWN_TS/feature-qa-specialist-$_SPAWN_TS.md`; return compact JSON.
- **Teammate 3 — foundry:doc-scribe (model=sonnet)**: prepare docstrings and README only (no CHANGELOG); write to `.temp/develop/$_SPAWN_TS/feature-doc-scribe-$_SPAWN_TS.md`; return compact JSON.

**Note on `model=` assignments**: `model=opus`/`model=sonnet` labels above are advisory hints — effective only when actual foundry agents installed. Falling back to `general-purpose` (foundry absent): prompt-prepend `model=` doesn't reliably override agent-resolution fallback tier; effective model set by `agent-resolution.md`'s fallback table, not spawn prompt. Intentional — sonnet sufficient for qa-specialist/doc-scribe, opus for sw-engineer; on fallback, expect tier degradation noted in Final Report.

**Wave 1 output gate** — verify sw-engineer wrote expected file before launching Wave 2:

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r TS < "${TMPDIR:-/tmp}/dev-feature-team-ts-${CSID}" 2>/dev/null || TS=""
[ -n "$TS" ] || { echo "! dev-feature-team-ts missing — cannot verify Wave 1 output; aborting team mode"; exit 1; }
WAVE1_FILE=".temp/develop/$TS/feature-sw-engineer-$TS.md"
if [ ! -f "$WAVE1_FILE" ]; then
    echo "! Wave 1 output missing: $WAVE1_FILE — sw-engineer did not write expected file"
    echo "! Cannot proceed to Wave 2 without implementation. Aborting."
    exit 1
fi
echo "✓ Wave 1 output verified: $WAVE1_FILE"
grep -q '"demo_red_exit"[[:space:]]*:[[:space:]]*[1-9]' "$WAVE1_FILE" || { echo "! Wave 1 gate: demo_red_exit missing or zero — demo passed pre-implementation, or sw-engineer returned status: blocked. Aborting Wave 2."; exit 1; }
DEMO_TEAM_DIR=".temp/develop/$TS"
IFS= read -r DEMO_TEAM_NONCE < "$DEMO_TEAM_DIR/demo-red-nonce" 2>/dev/null || DEMO_TEAM_NONCE=""
DEMO_TEAM_VERDICT=""
[ -f "$DEMO_TEAM_DIR/demo-red-proof" ] && [ ! -L "$DEMO_TEAM_DIR/demo-red-proof" ] && [ -O "$DEMO_TEAM_DIR/demo-red-proof" ] && IFS= read -r DEMO_TEAM_VERDICT < "$DEMO_TEAM_DIR/demo-red-proof"
[ -n "$DEMO_TEAM_NONCE" ] && [ "$DEMO_TEAM_VERDICT" = "failed $DEMO_TEAM_NONCE" ] || { echo "! Wave 1 gate: fresh demo proof missing or nonce mismatch — aborting Wave 2"; exit 1; }
```

**Coordination order**: QA is spawned only in Wave 2, so it never challenges SW's API design before implementation — the Challenger gate above covers the approach. QA receives SW's implementation file path from Wave 1's output so tests stay accurate.

Health monitoring (CLAUDE.md §6): re-derive `$TS` at block start (bash resets between calls — read back from temp file the spawn block persisted):

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r TS < "${TMPDIR:-/tmp}/dev-feature-team-ts-${CSID}" 2>/dev/null || TS=""
[ -n "$TS" ] || { echo "! dev-feature-team-ts missing — cannot locate team run dir; aborting team mode"; exit 1; }
```

Every spawn is background: spawn, end the turn, resume on the harness completion notification — never a fixed-interval poll, never a liveness probe (`find -newer` or similar). Arm batch `team` in each spawn response (deliverables `.temp/develop/$TS/feature-<role>-$TS.md`; `agent-resolution.md` §Agent waits — no polling, per-agent deadlines, 1800 s) and run the §Agent waits check block (`agent_watch.py`) once per wake-up. On timeout (`timed_out` row, or a notification without its deliverable): read `tail -100` of the stalled file; surface with ⏱; never omit timed-out teammates.

**Path verification** — after Wave 2 completes (all three teammates spawned), verify agents got correct paths — check expected output files exist. Re-read `$TS` from temp file (bash resets between calls — spawn block persisted it). Runs only once every teammate spawned; earlier would false-flag "missing" for Wave-2 agents not yet existing:

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r TS < "${TMPDIR:-/tmp}/dev-feature-team-ts-${CSID}" 2>/dev/null || TS=""
[ -n "$TS" ] || { echo "! dev-feature-team-ts missing — cannot verify teammate output paths; aborting team mode"; exit 1; }
for agent in sw-engineer qa-specialist doc-scribe; do
    expected=".temp/develop/$TS/feature-${agent}-$TS.md"
    [ -f "$expected" ] && echo "✓ $agent wrote $expected" || echo "⚠ $agent missing expected output $expected"
done
```

After all teammates complete: read output files from `.temp/develop/$TS/`, synthesize, then run only these solo blocks, in order:

1. CHANGELOG entry — the lead detects and follows the existing changelog convention, as in Step 5; absent convention or suitable section → note in Follow-up (doc-scribe wrote none).
2. Step 5's `foundry--quality-stack.md` load block and the steps it lists (Branch Safety Guard, Quality Stack, bounded implementation challenge, Codex Mechanical Delegation; Codex Pre-pass only when selected as the challenge, Progressive Review Loop only on explicit request) — run the bounded implementation challenge in the calling skill; the Step 4 review does not run.
3. Step 5's Final gate rerun block (full suite with `$TEST_CMD`) — the quality stack's wide run is its first full-suite run only when `$TEST_CMD` is that same pytest invocation (else run the block once); rerun after any later code change, max 3 gate iterations.

Then the solo `## Final Report` section in full (plan drift check, report template, worktree exit, contract cleanup). Never report the suite green before block 3 passes. Exit after the Final Report — do not continue to solo Steps 1-4 or Step 5's doc-scribe spawn.
