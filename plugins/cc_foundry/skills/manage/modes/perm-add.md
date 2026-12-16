<!-- file: perm-add.md — consumers: SKILL.md (Step 4 dispatch, add-perm) -->

### Mode: Add Permission

Adds rule to both `settings.json` and `permissions-guide.md` atomically.

When `plugins/cc_foundry/.claude-plugin/permissions-allow.json` is absent, skip the question and use `SHIP_PERMISSION=false`; ask only when it exists. Before any write in that source-tree case, invoke `AskUserQuestion`: "Where should this permission apply?" — (a) **Project-only** [default] · (b) **Ship with foundry** (also edits the source allow list and reaches every user after update/reinstall plus setup). Set `SHIP_PERMISSION=true` only after explicit choice (b); otherwise keep it false. Never edit an installed cache. For (a) or an absent source, skip Step 2. For (b), prepend `SHIP_PERMISSION=true` to the Step 2 Bash call and require success before Step 3. In each Bash call prepend a shell-quoted `PERM_RULE` assignment with the exact validated rule because shell state does not persist between calls.

1. Determine guide category from rule prefix:

   - `WebSearch` → `## Web`
   - `WebFetch(domain:...)` → `## WebFetch — allowed domains`
   - `WebFetch` (bare, no domain) → `## WebFetch — allowed domains`
   - `Agent(subagent_type:*)` → `## Shell utilities` (agent dispatch rules)
   - `mcp__*` → `## Shell utilities` (MCP tool rules)
   - `Bash(gh ...)` → `## GitHub CLI — read-only`
   - `Bash(git log:*)`, `Bash(git show:*)`, `Bash(git diff:*)`, `Bash(git rev-*:*)`, `Bash(git ls-*:*)`, `Bash(git -C:*)`, `Bash(git branch:*)`, `Bash(git tag:*)`, `Bash(git status:*)`, `Bash(git describe:*)`, `Bash(git shortlog:*)` → `## Git — read-only`
   - `Bash(git add:*)`, `Bash(git checkout:*)`, `Bash(git stash:*)`, `Bash(git restore:*)`, `Bash(git clean:*)`, `Bash(git apply:*)` → `## Git — local write`
   - `Bash(pytest:*)`, `Bash(python ...)`, `Bash(ruff:*)`, `Bash(mypy:*)`, `Bash(pip ...)` → `## Python toolchain`
   - `Bash(brew ...)`, `Bash(codex:*)` → `## macOS / ecosystem`
   - All other `Bash(...)` → `## Shell utilities`

2. Only for **Ship with foundry**, first append to the plugin **source** `permissions-allow.json` so `/foundry:setup` syncs it to `~/.claude/settings.json` after reinstall. It runs before the project rule is active: the write is idempotent (`unique`) and a missing or malformed source stops here, so no permission is left active without its shipped entry and a retry still passes the absent-rule gate. Project-only skips this write even when the source file exists:

   ```bash
   # timeout: 5000
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
   case "$PERM_RULE" in *'<'*'>'*|"") echo "! BLOCKED — missing permission rule"; exit 1;; esac
   [ "$SHIP_PERMISSION" = true ] || { echo "! BLOCKED — shipping requires explicit approval"; exit 1; }
   PERM_FILE="plugins/cc_foundry/.claude-plugin/permissions-allow.json"
   [ -f "$PERM_FILE" ] || { echo "! BLOCKED — permission source file missing"; exit 1; }
   python -I "$PLUGIN_ROOT/bin/jq_write.py" "$PERM_FILE" 'if type == "array" and all(.[]; type == "string") and ([inputs] | length == 0) then (. + [$rule] | unique) else error("expected one array of permission strings") end' --arg rule "$PERM_RULE" || exit 1
   ```

3. Update `settings.json` — atomic jq edit via shared helper, for project-only or after Step 2 succeeded:

   ```bash
   # timeout: 15000
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
   case "$PERM_RULE" in *'<'*'>'*|"") echo "! BLOCKED — missing permission rule"; exit 1;; esac
   python -I "$PLUGIN_ROOT/bin/jq_write.py" .claude/settings.json '.permissions.allow += [$rule]' --arg rule "$PERM_RULE" || exit 1
   ```

4. Update `permissions-guide.md` — append new row to end of correct section (before its trailing `---` separator). New row format:

   ```markdown
   | `<rule>` | <description> | <use case> |
   ```

   Use Edit tool to insert row: find last table row in target section and insert after it.

5. Verify both files updated:

   ```bash
   # timeout: 5000
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
   case "$PERM_RULE" in *'<'*'>'*|"") echo "! BLOCKED — missing permission rule"; exit 1;; esac
   python -I "$PLUGIN_ROOT/bin/verify_perm.py" "$PERM_RULE" .claude/settings.json .claude/permissions-guide.md present || exit 1
   # Exits 0 if both consistent; prints "settings: OK|MISSING" + "guide: OK|MISSING"
   ```
