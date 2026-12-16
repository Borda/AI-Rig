<!-- file: viewer.md — consumers: SKILL.md (Step 1 live viewer init, option (a)) -->

## Mode: Live Viewer

Runs after the option (a) setup block of Step 1 has printed the viewer path and server command.

**Persistence note**: shell variables do NOT persist across separate Bash calls. The `write_sentinel.py` call on `"${TMPDIR:-/tmp}/brainstorm-state-sidecar-${CSID}"` in the Step 1 setup block writes the path to a state file. At the top of every subsequent Bash block that references `$SIDECAR` (Steps 3–4), re-read it:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r SIDECAR < "${TMPDIR:-/tmp}/brainstorm-state-sidecar-${CSID}" 2>/dev/null || SIDECAR=""
```

If `$SIDECAR` is empty after re-read, treat as viewer opt-out and skip all sidecar Write steps.

Record `$SIDECAR` path — referenced in Steps 3 and 4. Write initial JSON to that path using the Write tool:

```json
{
  "schema_version": 1,
  "session_status": "active",
  "updated_at": "<current ISO timestamp>",
  "session": { "title": "<raw $ARGUMENTS text>", "slug": "", "started_at": "<current ISO timestamp>" },
  "tree": { "id": "root", "label": "<raw $ARGUMENTS text>", "status": "open", "core_idea": "", "tension": "", "trades_away": "", "skill_lean": "", "children": [] },
  "ui": { "active_node_id": null, "last_error": null }
}
```

On write failure: log `> Viewer write failed: <reason>` inline and continue.

Print launch note: replace the placeholder below with the resolved command printed by the setup block.

> **Live tree viewer**: serve the isolated directory prepared above (viewer HTML is copied from the installed plugin or the source-tree fallback):
>
> ```text
> <printed python -m http.server command with the absolute viewer directory>
> http://127.0.0.1:8080/tree-viewer.html?state=tree.json
> ```
>
> Run the printed command in a separate terminal. Serve only the fresh directory containing the copied `tree-viewer.html` and live `tree.json` sidecar, never the home directory or the project root; do not add symlinks or other files. Open the URL above. Keep writing viewer updates to `$SIDECAR` in this directory throughout the session, and stop the server when finished.
