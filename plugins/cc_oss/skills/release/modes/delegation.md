<!-- file: delegation.md — consumers: release/SKILL.md (Delegation strategy) -->

> **Agent waits** — SKILL.md §Agent wait discipline (batches `gather`, `changelog-audit`); never `ScheduleWakeup`, `ListAgents` or a `Monitor` loop.

In `prepare` and `audit` modes, delegate gather/explore/validate to subagent via file-based handoff (CLAUDE.md §2) — these phases produce large output, bloat main context:

1. Create this invocation's gather directory and waived-changes ledger:
   ```bash
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
   export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
   # reload BRANCH/DATE written by SKILL.md Shared setup (Check 41)
   IFS= read -r BRANCH < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH" 2>/dev/null || BRANCH=""
   IFS= read -r DATE < "${TMPDIR:-/tmp}/release-setup-${CSID}/DATE" 2>/dev/null || DATE=""
   mkdir -p .temp  # timeout: 5000
   # per-invocation dir: gather, changelog-audit and contributors files never meet another run's; agents Write them new
   GATHER_DIR=$(mktemp -d ".temp/release-gather-$BRANCH-$DATE-XXXXXXXX") || exit 1  # timeout: 5000
   GATHER_FILE="$GATHER_DIR/gather.md"
   python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-gather-file-${CSID}" -- "$GATHER_FILE" || exit $?
   printf 'GATHER_FILE=%s\n' "$GATHER_FILE"
   python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-gather-breaking-${CSID}" || exit $?;  # set by this gather's envelope validation only
   WAIVED_FILE=$(mktemp ".temp/release-waived-$BRANCH-$DATE-XXXXXXXX") || exit 1  # one atomic, distinct ledger per invocation; preserve earlier runs
   python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-waived-${CSID}" -- "$WAIVED_FILE" || exit $?;  # persist for downstream reload (Check 41) — see modes/classify-truth-check.md "Waived changes ledger"
   ```
2. Before spawning the gather agent, read `modes/classify-truth-check.md` and execute its **Resolve the published baseline** block for this invocation. Bind this invocation's `BASELINE_FILE` and bind `EXPECTED_GATHER_FILE` to the literal printed when allocating the gather directory.
   ```bash
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
   export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
   # reload every asserted var — fresh shell (Check 41)
   IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
   IFS= read -r BASELINE_REF 2>/dev/null < "${BASELINE_FILE:-}" || BASELINE_REF=""
   IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT=""
   IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
   IFS= read -r SHIPPED_TAGS < "${TMPDIR:-/tmp}/release-setup-${CSID}/SHIPPED_ELSEWHERE_TAGS" 2>/dev/null || SHIPPED_TAGS=""
   SHIPPED_FILE="${TMPDIR:-/tmp}/release-shipped-${CSID}"
   IFS= read -r WAIVED_FILE < "${TMPDIR:-/tmp}/release-waived-${CSID}" 2>/dev/null || WAIVED_FILE=""
   IFS= read -r GATHER_FILE < "${TMPDIR:-/tmp}/release-gather-file-${CSID}" 2>/dev/null || GATHER_FILE=""
   [ -n "${EXPECTED_GATHER_FILE:-}" ] && [ "$GATHER_FILE" = "$EXPECTED_GATHER_FILE" ] && [ -n "$WAIVED_FILE" ] && [ -n "$REPO_ROOT" ] && [ -n "$RANGE" ] || { echo "Error: gather assignment changed or WAIVED_FILE, REPO_ROOT, or RANGE is missing" >&2; exit 1; }  # timeout: 5000
   OSS_BIN="$PLUGIN_ROOT/bin"  # resolved here, passed absolute: the gather subagent's shell has no CLAUDE_PLUGIN_ROOT
   echo "REPO_ROOT=$REPO_ROOT RANGE=$RANGE GATHER_FILE=$GATHER_FILE WAIVED_FILE=$WAIVED_FILE BASELINE_REF=$BASELINE_REF OSS_BIN=$OSS_BIN SHIPPED_TAGS=$SHIPPED_TAGS SHIPPED_FILE=$SHIPPED_FILE"  # literal values for the template substitution below
   cat "$SKILL_DIR/templates/gather-prompt.md"  # timeout: 5000
   ```

> **Agent budget** — spawn thresholds per `claude-config.md` §Agent/Skill Spawn Discipline. Every spawn prompt must require an envelope even on exhaustion — `partial: true` plus what was finished.

Template (loaded above). Bind both of its baseline spellings, `<LAST_TAG>` and `$LAST_TAG`, to the printed `BASELINE_REF` literal. If it is blank, tell the agent the published baseline is unresolved and to qualify old-side claims. Substitute `<REPO_ROOT>`, `<RANGE>`, `<GATHER_FILE>`, `<WAIVED_FILE>`, `<OSS_BIN>`, `<SHIPPED_TAGS>`, `<SHIPPED_FILE>` with their printed values. `<SHIPPED_TAGS>` may be blank. Spawn:

In the substituted prompt's gather phase, include SKILL.md's Gather changes PR-discovery commands from `TRUNK=` through the final `$PRS` print, with `RANGE` bound to the literal release range, plus the coverage-gap/body-fetch obligation immediately following that block; require execution before classification.

Include the **Same-release feature+fix dedup** and **Breaking vs Deprecated vs Removed** rules from `modes/classify-truth-check.md` in the substituted gather prompt's classification and Truth check phases. Bind `$BASELINE_REF` in those rules to the same printed commit ID as `<LAST_TAG>`. A Breaking claim requires evidence that the affected behavior was published. A Removed claim also requires a caller-visible warning or notice at that commit. Apply these conditions to every final category, including the template's instruction to keep a Removed claim after checking the old name.

> loads: gather-prompt.md `Agent(subagent_type="foundry:sw-engineer", name="gather-changes", description="Gather release range evidence", prompt=<substituted gather-prompt.md content>)`

3. Validate envelope; every "abort" is a hard `exit 1`. Bind `EXPECTED_GATHER_FILE` to the literal path assigned in the spawn prompt. With the Write tool, save the gather agent's returned one-line JSON envelope verbatim, ending in a newline, to `${TMPDIR:-/tmp}/release-envelope-${CSID}`; the block reloads it as `ENVELOPE`. Validated counts persist to `release-envelope-unconfirmed*` sentinels, which the ledger reconcile block below reloads, so the two blocks need not share one Bash call:
   ```bash
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
   export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
   [ -n "${ENVELOPE:-}" ] || IFS= read -r ENVELOPE < "${TMPDIR:-/tmp}/release-envelope-${CSID}" 2>/dev/null || [ -n "$ENVELOPE" ] || ENVELOPE=""
   python -I "$PLUGIN_ROOT/bin/parse_release_envelopes.py" --gather-file "$EXPECTED_GATHER_FILE" --envelope-gather "$ENVELOPE" || exit 1  # timeout: 5000
   BREAKING=$(printf '%s\n' "$ENVELOPE" | jq -r '.breaking // 0' 2>/dev/null)  # default 0 — never skip migration guide on missing field
   UNCONFIRMED=$(printf '%s\n' "$ENVELOPE" | jq -er 'if (.unconfirmed | type) == "number" and (.unconfirmed >= 0) and (.unconfirmed == (.unconfirmed | floor)) then .unconfirmed else error("invalid unconfirmed") end' 2>/dev/null) || { echo "Error: missing or invalid unconfirmed count" >&2; exit 1; }
   UNCONFIRMED_BREAKING=$(printf '%s\n' "$ENVELOPE" | jq -er 'if (.unconfirmed_breaking | type) == "number" and (.unconfirmed_breaking >= 0) and (.unconfirmed_breaking == (.unconfirmed_breaking | floor)) then .unconfirmed_breaking else error("invalid unconfirmed_breaking") end' 2>/dev/null) || { echo "Error: missing or invalid unconfirmed_breaking count" >&2; exit 1; }
   python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-envelope-unconfirmed-${CSID}" -- "$UNCONFIRMED" || exit $?;  # raw envelope count — never release-unconfirmed (verified-count signal, asserted absent on mismatch)
   python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-envelope-unconfirmed-breaking-${CSID}" -- "$UNCONFIRMED_BREAKING" || exit $?
   python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-gather-breaking-${CSID}" -- "${BREAKING:-0}" || exit $?;  # prepare's reuse check reads it, no jq
   ```

Validate the gather result against this invocation's ledger before any artifact phase. Each `unconfirmed` item has exactly one `REMOVED:` or `NET-STATE-ADD:` line; cross-cycle and post-merge entries use other prefixes. Persist the verified count for `prepare` Phase 6, which runs in a fresh shell:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
[ -n "${UNCONFIRMED:-}" ] || IFS= read -r UNCONFIRMED < "${TMPDIR:-/tmp}/release-envelope-unconfirmed-${CSID}" 2>/dev/null || UNCONFIRMED=""
[ -n "${UNCONFIRMED_BREAKING:-}" ] || IFS= read -r UNCONFIRMED_BREAKING < "${TMPDIR:-/tmp}/release-envelope-unconfirmed-breaking-${CSID}" 2>/dev/null || UNCONFIRMED_BREAKING=""
IFS= read -r WAIVED_FILE < "${TMPDIR:-/tmp}/release-waived-${CSID}" 2>/dev/null || WAIVED_FILE=""
[ -n "$WAIVED_FILE" ] && [ -f "$WAIVED_FILE" ] || { echo "Error: waiver ledger missing after gather" >&2; exit 1; }
case "$UNCONFIRMED" in ''|*[!0-9]*) echo "Error: invalid unconfirmed count" >&2; exit 1;; esac
LEDGER_UNCONFIRMED=$(grep -Ec '^(REMOVED|NET-STATE-ADD):' "$WAIVED_FILE" || true)
[ "$LEDGER_UNCONFIRMED" -eq "$UNCONFIRMED" ] || { echo "Error: gather waiver count disagrees with ledger" >&2; exit 1; }
LEDGER_BREAKING=$(grep -Ec '^(REMOVED|NET-STATE-ADD): ⚠️ Breaking Changes:' "$WAIVED_FILE" || true)
[ "$LEDGER_BREAKING" -eq "$UNCONFIRMED_BREAKING" ] || { echo "Error: breaking waiver count disagrees with category ledger" >&2; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-unconfirmed-${CSID}" -- "$UNCONFIRMED" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-unconfirmed-breaking-${CSID}" -- "$UNCONFIRMED_BREAKING" || exit $?
```

> After the ledger reconcile above, apply SKILL.md's Delegation strategy gate (breaking-waiver review + unconfirmed notification), then continue with Phases 5–6 below (they run after phases 1–4 complete).

**Phases 5–6 parallel delegation** (`prepare`/`audit` modes, after phases 1–4 complete): Audit changelog and Extract contributors are independent — delegate concurrently to reclaim tokens. Both run inside the readiness audit: the changelog audit only reports, and `modes/audit.md` §Execution order keeps its other checks and the Codex runner running beside this step.

Pre-compute output paths for dispatch. The validator publishes the downstream handoff paths after the delegates return:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# fresh shell loses vars between blocks (Check 41)
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT=""
IFS= read -r RELEASE_MODE < "${TMPDIR:-/tmp}/release-mode-${CSID}" 2>/dev/null || RELEASE_MODE="notes"
IFS= read -r VERSION < "${TMPDIR:-/tmp}/release-prepare-version-${CSID}" 2>/dev/null || VERSION=""
IFS= read -r GATHER_FILE < "${TMPDIR:-/tmp}/release-gather-file-${CSID}" 2>/dev/null || GATHER_FILE=""
[ -n "$GATHER_FILE" ] && [ -f "$GATHER_FILE" ] || { echo "Error: GATHER_FILE missing — phases 1–4 must complete first"; exit 1; }  # timeout: 5000
# beside this run's gather: another run's audit never stands in
GATHER_DIR="${GATHER_FILE%/*}"
CHANGELOG_AUDIT_FILE="$GATHER_DIR/changelog-audit.md"
CONTRIBUTORS_FILE="$GATHER_DIR/contributors.md"
echo "GATHER_FILE=$GATHER_FILE CHANGELOG_AUDIT_FILE=$CHANGELOG_AUDIT_FILE CONTRIBUTORS_FILE=$CONTRIBUTORS_FILE"  # literal values for the prompt below
# reload SKILL_DIR (Check 41)
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/modes/changelog-audit-prompt.md"  # timeout: 5000
```

<!-- loads: modes/changelog-audit-prompt.md -->

Prompt (loaded above) — confirm the printed `$GATHER_FILE` is the path assigned to the validated gather, then substitute `$RELEASE_MODE`, `$VERSION` along with the other listed variables and spawn Agent A + Agent B per instructions in that file.

Validate both envelopes: bind `EXPECTED_GATHER_FILE` to the literal gather path given to both agents. With the Write tool, save Agent A's and Agent B's returned one-line JSON envelopes verbatim, each ending in a newline, to `${TMPDIR:-/tmp}/release-envelope-a-${CSID}` and `${TMPDIR:-/tmp}/release-envelope-b-${CSID}`; the block reloads them:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
ENVELOPE_A=""; IFS= read -r ENVELOPE_A < "${TMPDIR:-/tmp}/release-envelope-a-${CSID}" 2>/dev/null || [ -n "$ENVELOPE_A" ] || ENVELOPE_A=""
ENVELOPE_B=""; IFS= read -r ENVELOPE_B < "${TMPDIR:-/tmp}/release-envelope-b-${CSID}" 2>/dev/null || [ -n "$ENVELOPE_B" ] || ENVELOPE_B=""
python -I "$PLUGIN_ROOT/bin/parse_release_envelopes.py" --gather-file "$EXPECTED_GATHER_FILE" --envelope-a "$ENVELOPE_A" --envelope-b "$ENVELOPE_B"  # timeout: 5000
```

Consume the reported paths and counts only after this invocation's validation exits 0. `$SCOPE_FLAGGED` > 0 → read the "Scope check" section of `$CHANGELOG_AUDIT_FILE`; every row there (critical = already-released commit landed a second time, medium = unreviewed branch merge) must reach the Findings summary table in `audit`/`prepare` modes — see `templates/audit-checks.md` Output, "Changelog scope" row. Same rule for the printed `unsourced` count: > 0 → copy each "unsourced entry" row from `$CHANGELOG_AUDIT_FILE` into the "Changelog evidence" row of the Findings summary (`templates/audit-checks.md`).
