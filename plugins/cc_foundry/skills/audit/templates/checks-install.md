# Install Checks — I1, I2, I3

Checks validate post-install state in `~/.claude/`. Operate on home dir, not project `.claude/`. Run via `/foundry:audit setup`; initialize or repair the install with `/foundry:setup`.

## Check I1 — Plugin cache intact

Verify foundry plugin installed, cache dir accessible.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/check_install_state.py" --check I1  # timeout: 10000
```

**Severity**: missing/broken cache → **high** (plugin non-functional).

## Check I2 — Settings merge complete

Verify `foundry:setup` ran: `~/.claude/settings.json` has required entries, no stale hooks block.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/check_install_state.py" --check I2  # timeout: 10000
```

**Severity**: missing entry or stale hooks block → **medium** per sub-check (non-blocking, degrades functionality). Fix: re-run `/foundry:setup` — idempotent.

## Check I3 — Link health (conditional)

Two distinct expectations, both asserted here:

- `~/.claude/agents/` and `~/.claude/skills/` must contain **zero** foundry symlinks. Both namespaces dispatch from the plugin (`foundry:sw-engineer`, `/foundry:audit`); a skills link additionally registers a user-level skill shadowing Claude Code's bundled skill of the same name. `/foundry:setup` Step 10 Phase 1 purges both.
- `~/.claude/rules/` and `~/.claude/TEAM_PROTOCOL.md` **are** symlinked, so checked for staleness — they break silently when a version upgrade moves the cache path.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/check_install_state.py" --check I3  # timeout: 10000
```

**Severity**: both → **high**. A foundry symlink under `agents/` or `skills/` shadows namespaced dispatch; a broken `rules/` symlink silently drops a rule file. Fix for either: re-run `/foundry:setup` (no `link` subcommand exists — `argument-hint` is `[--approve]`).

## Check R1 — Computed path resolution (local + installed duality)

Root cause guard for `adversarial.md` / `upgrade.md` silent-deletion bug class. Skill `.md` files construct paths via variable substitution (`$AUDIT_TPL/../modes/upgrade.md`, `$_FS/file-handoff-protocol.md`, `$PLUGIN_ROOT/bin/<script>` after the guarded resolver prologue). Loaders render the prologue's plain bootstrap token to the validated absolute owning-plugin root. Those paths exist as literal strings only if target filename is grep-visible. File existing locally but never copied to installed plugin cache silently fails for users who install plugin.

**What it checks**: for every computed-path reference in `plugins/*/skills/*/SKILL.md`, `plugins/*/skills/*/modes/*.md`, `plugins/*/agents/*.md` — verify resolved target exists both locally (`plugins/<plugin>/...`) and in installed cache (`~/.claude/plugins/cache/borda-ai-rig/<plugin>/*/<path>`). Skip if `LOCAL_MODE != true` (no plugin source tree to scan).

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r LOCAL_MODE < "${TMPDIR:-/tmp}/audit-state-${CSID}/local-mode" 2>/dev/null || LOCAL_MODE="false"
printf "=== Checks R1–R3: computed paths, grep-visible refs, bin/ scripts ===\n"
if [ "$LOCAL_MODE" != "true" ]; then
    printf "✓: Checks R1–R3 skipped in non-local mode (no plugin source tree)\n"
else
    python -I "$PLUGIN_ROOT/bin/check_routing_links.py" \
        --plugins-dir plugins \
        --installed-plugins-json ~/.claude/plugins/installed_plugins.json  # timeout: 20000
fi
```

One pass runs R1, R2 and R3 (`--check` omitted); the R2 and R3 sections below carry only their own scope and severity.

**Severity**:

- `R1-WARN` (file exists locally but absent from installed cache) → **medium**, advisory — none needed if newly added and not yet released; otherwise verify inclusion in the plugin manifest. Local source can legitimately lead the installed release.
- `R1-WARN` (file exists in installed cache but absent locally) → **medium** — stale installed copy; breaks after plugin update
- `R1-INFO` (plugin not installed) → **low/info** — cannot verify installed state; note in report only

Fix: local-only WARN needs no change for an unreleased addition; otherwise verify the file ships in the plugin manifest and update/reinstall the released plugin when appropriate. Installed-only WARN: restore missing local file or remove reference.

## Check R2 — Grep-visible referencing (orphan-risk detection)

Structural guard: for every `.md` file in `plugins/*/skills/*/modes/`, `plugins/*/skills/*/templates/`, `plugins/*/skills/_shared/` — verify its **basename** appears as literal string in ≥1 consumer `.md` file in same plugin.

**Scope**: `modes/`, `templates/`, `_shared/` only. SKILL.md and agent `.md` files covered by Check 32a (checks-skills-deadfiles.md); R2 complementary — covers subdirectories 32a doesn't walk.

**Why**: grep-based dead-file checks (Check 32a, 32b) and agent zero-hit analysis search for filename. File loaded only via computed path (e.g. `$AUDIT_TPL/../modes/adversarial.md`) has zero literal-basename hits → grep tools conclude unreferenced → deletion risk.

Skip if `LOCAL_MODE != true`. Run by the R1 block above.

**Severity**: `R2-ORPHAN-RISK` → **medium** — file is grep-invisible; any automated or agent-assisted dead-file sweep will incorrectly flag as unreferenced and may delete it.

Fix: add comment in consumer `SKILL.md` making basename a literal string, e.g.:

```
# loads: adversarial.md  (via $AUDIT_TPL/../modes/adversarial.md)
```

This single-line comment costs ~5 tokens, permanently protects file from grep-based false-positive orphan detection.

## Check R3 — bin/ script reference integrity (reverse of Check 32d)

Check 32d walks `bin/` scripts and flags those whose basenames are unreferenced by any `.md` file, including `$PLUGIN_ROOT/bin/<script>` and loader-rendered absolute paths. R3 is the reverse: for every `$PLUGIN_ROOT/bin/<script>` reference after a guarded resolver prologue, or equivalent loader-rendered absolute reference, verify the script exists in the owning plugin — catches typos, deleted scripts, refactor leftovers leaving dangling references. Keep recognizing plain bootstrap references and literal source paths.

Skip if `LOCAL_MODE != true`. Run by the R1 block above.

**Severity**:

- `R3-FAIL` (script referenced but missing locally) → **high** — skill dispatch fails immediately at `python ...` call site
- `R3-WARN` (script exists locally but absent from installed cache) → **high** — same as R1-FAIL but for bin/ scripts; users get broken skill at runtime after install

Fix: create missing script locally (FAIL) or re-install plugin to sync (WARN).

| Sub-check | Condition | Severity | Auto-fix |
| -- | -- | -- | -- |
| R1-WARN — local-only file | resolved file exists locally but absent from installed cache | medium | no — none needed if newly added and unreleased; otherwise verify manifest inclusion |
| R1-WARN — installed-only file | file exists in cache but missing locally | medium | no — restore local file or remove ref |
| R1-INFO — plugin not installed | cannot verify installed state | info | n/a |
| R2-ORPHAN-RISK — grep-invisible | basename not literal in any consumer .md file | medium | no — add `# loads: <basename>` comment |
| R3-FAIL — bin/ script missing locally | script referenced but local file absent | high | no — create script |
| R3-WARN — bin/ script missing from cache | script local but absent from installed cache | high | no — re-install plugin |

## Check R4 — bin/ Python test coverage

For every `plugins/<plugin>/bin/<script>.py`, verify corresponding `plugins/<plugin>/tests/test_<script>.py` exists and non-empty. Skip if `LOCAL_MODE != true`.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r LOCAL_MODE < "${TMPDIR:-/tmp}/audit-state-${CSID}/local-mode" 2>/dev/null || LOCAL_MODE="false"
python -I "$PLUGIN_ROOT/bin/check_bin_test_coverage.py" $( [ "$LOCAL_MODE" = "true" ] && echo "--local" )  # timeout: 30000
```

**Severity**:

- `R4-FAIL` (any sub-check) → **medium** — plugin policy violation; new bin/ scripts must ship with tests containing real assertions

Fix: create `tests/test_<basename>.py` with at minimum one test class covering script's public API.

| Sub-check | Condition | Severity | Auto-fix |
| -- | -- | -- | -- |
| R4-FAIL — missing test file | `bin/*.py` with no matching `tests/test_*.py` | medium | no — write tests |
| R4-FAIL — empty test file | `tests/test_*.py` exists but has zero size | medium | no — populate test file |
| R4-FAIL — no test functions | test file non-empty but has zero `def test_` functions | medium | no — write tests |
| R4-FAIL — stub tests only | all `def test_` functions body is only `pass` or `...` | medium | no — implement assertions |

Note: the `_*.py` exclusion (e.g. `_schema.py`) is intentional only for pure type-definition modules with no runnable logic. Files with `__name__ == "__main__"` guards must have tests regardless of leading underscore. Auditor verifies exclusion appropriate per file when `_FAIL` reports absent.

## Check R5 — Consumer→template orphan (reverse of R2)

Check R2 verifies every template file has its basename visible in a consumer `.md` file. R5 is the reverse: for every `<!-- loads: X -->` or `# loads: X` comment in any `.md` file, verify `X` exists on disk (locally or in installed cache).

Catches deleted or renamed templates where consumer `<!-- loads: -->` comment wasn't updated — silent runtime failure when audit tries to `Read $AUDIT_TPL/X`.

Skip if `LOCAL_MODE != true`.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r LOCAL_MODE < "${TMPDIR:-/tmp}/audit-state-${CSID}/local-mode" 2>/dev/null || LOCAL_MODE="false"
printf "=== Check R5: Consumer→template orphan ===\n"
if [ "$LOCAL_MODE" != "true" ]; then
    printf "✓: Check R5 skipped in non-local mode\n"
else
    grep -rn "loads:\s\+\([a-zA-Z0-9_-]\+\.md\)" plugins/ \
        --include="*.md" -o 2>/dev/null \
    | sed 's/.*loads:[[:space:]]*//' \
    | sort -u \
    | while IFS= read -r target; do
        found=$(find plugins -name "$target" 2>/dev/null | head -1)
        if [ -z "$found" ]; then
            printf "R5-FAIL: loads: %s — file not found in plugins/ tree\n" "$target"
        fi
    done  # timeout: 10000
fi
```

**Severity**: medium — audit itself may crash at runtime trying to read missing template; silent breakage for users. Fix: restore missing template file or remove/update stale `<!-- loads: -->` comment in consumer.

| Sub-check | Condition | Severity | Auto-fix |
| -- | -- | -- | -- |
| R5-FAIL — missing template | `loads: X` comment but `X` not found on disk | medium | no — restore file or remove dead comment |
