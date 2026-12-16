<!-- file: perm.md — consumers: SKILL.md (Step 4 dispatch, add-perm and remove-perm) -->

### Permission validation (add/remove)

Run before either mutation mode (Add Permission in `perm-add.md`, Remove Permission below). Substitute the exact rule with shell-safe quoting in every block; never execute an unsubstituted placeholder. `jq` is required. Exit 0 from the lookup means present, exit 1 means absent; a missing or null allow list means absent. Missing jq, malformed settings, a present non-array allow list, or any other exit code is a validation error.

```bash
# timeout: 5000
PERM_RULE="<rule>"
case "$PERM_RULE" in *'<'*'>'*|"") echo "! BLOCKED — <rule> not substituted"; exit 1;; esac
command -v jq >/dev/null || { echo "! BLOCKED — jq is required for permission validation"; exit 1; }
PERM_STATUS=0
jq -e --arg rule "$PERM_RULE" '.permissions.allow as $a | if $a == null then false elif ($a | type) != "array" then error("allow must be an array") else $a | index($rule) != null end' .claude/settings.json >/dev/null || PERM_STATUS=$?
case "$PERM_STATUS" in
    0) echo present ;;
    1) echo absent ;;
    *) echo "! BLOCKED — permission lookup failed"; exit 1 ;;
esac
```

For add: require `absent`, description and use case; for remove: require `present`. Otherwise report validation failure and stop before any edit.

### Mode: Remove Permission

Removes rule from both `settings.json` and `permissions-guide.md` atomically.

1. Update `settings.json` — atomic jq edit via shared helper:

   ```bash
   # timeout: 15000
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
   PERM_RULE="<rule>"
   case "$PERM_RULE" in *'<'*'>'*|"") echo "! BLOCKED — <rule> not substituted"; exit 1;; esac
   python -I "$PLUGIN_ROOT/bin/jq_write.py" .claude/settings.json 'del(.permissions.allow[] | select(. == $rule))' --arg rule "$PERM_RULE" || exit 1
   ```

2. Update `permissions-guide.md` — use Edit tool to remove table row containing `` `<rule>` ``.

3. Verify both files clean:

   ```bash
   # timeout: 5000
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
   PERM_RULE="<rule>"
   case "$PERM_RULE" in *'<'*'>'*|"") echo "! BLOCKED — <rule> not substituted"; exit 1;; esac
   python -I "$PLUGIN_ROOT/bin/verify_perm.py" "$PERM_RULE" .claude/settings.json .claude/permissions-guide.md absent || exit 1
   # Exits 0 if both consistent; prints "settings: OK|STILL_PRESENT" + "guide: OK|STILL_PRESENT"
   ```
