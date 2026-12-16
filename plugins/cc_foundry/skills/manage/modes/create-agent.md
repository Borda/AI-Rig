<!-- file: create-agent.md — consumers: SKILL.md (Step 4 dispatch) -->

### Mode: Create Agent

1. Fetch latest Claude Code agent frontmatter schema:

   - Resolve schema cache path (24h TTL — schema changes rarely; saves one web-explorer spawn per create):
     ```bash
     mkdir -p .cache/manage  # timeout: 3000
     MANAGE_SCHEMA_FILE=".cache/manage/agent-schema.md"
     if [ -s "$MANAGE_SCHEMA_FILE" ] && [ -n "$(find "$MANAGE_SCHEMA_FILE" -mmin -1440 2>/dev/null)" ] && grep -qw name "$MANAGE_SCHEMA_FILE" && grep -qw description "$MANAGE_SCHEMA_FILE" && [ "$(tail -n 1 "$MANAGE_SCHEMA_FILE")" = '<!-- manage-schema-complete -->' ]; then MANAGE_SCHEMA_CACHED=true; else MANAGE_SCHEMA_CACHED=false; fi
     echo "Schema file: $MANAGE_SCHEMA_FILE (cached: $MANAGE_SCHEMA_CACHED)"  # timeout: 3000
     ```
   - **`MANAGE_SCHEMA_CACHED=true`**: skip spawn and deadline below; Read the complete resolved schema file `<MANAGE_SCHEMA_FILE>` for its field list, continue at extraction bullet. Substitute this same concrete path in the scaffold prompt on either cache or fetch branch.
   - On a cache miss, remove any old completion marker using Edit before spawning. After a `done` envelope, Read the complete resolved schema file, require a non-empty field list including `name` and `description`, and check the field count against the envelope; only then append `<!-- manage-schema-complete -->` as the last line using Edit. A timeout, partial result, missing file or invalid field list never gets the marker; use default frontmatter fields and report the missing schema.
   - Spawn **foundry:web-explorer** to fetch `https://code.claude.com/docs/en/sub-agents` with instruction: "Write your full findings (schema fields, new fields, deprecated fields) to `<MANAGE_SCHEMA_FILE>` (substitute resolved path from bash block above) using the Write tool. Return ONLY a compact JSON envelope on your final line — nothing else after it: `{\"status\":\"done\",\"file\":\"<MANAGE_SCHEMA_FILE>\",\"fields\":N,\"new\":N,\"deprecated\":N,\"confidence\":0.N,\"summary\":\"N fields, N new, N deprecated\"}`"

   Deadline (§Deadlines, constants): in this spawn response Write `.temp/manage/agent-watch-manage.tsv` = `web-explorer\t<MANAGE_SCHEMA_FILE>\t300`.

   - Read returned summary; extract: valid frontmatter fields (`name`, `description`, `tools`, `disallowedTools`, `model`, `permissionMode`, `maxTurns`, `effort`, `initialPrompt`, `skills`, `mcpServers`, `hooks`, `memory`, `background`, `isolation`, `color`, `autoCompactWindow`, `omitClaudeMd`, `experimental`), current model shorthands, new fields
   - Note new fields worth including. Adjust template to reflect current schema. New field broadly useful for agent's role (e.g. `maxTurns` for long-running agents): include with sensible default and inline comment.

2. Pick first unused color from AVAILABLE_COLORS pool (compare against Step 3 colors); pool exhausted → reuse the least-used color, note it in Step 10

3. Choose model based on role complexity:

   - `opus` — high-stakes design/config and complex implementation roles (foundry:solution-architect, foundry:curator, foundry:sw-engineer, research:scientist, foundry:perf-optimizer)
   - `sonnet` — focused execution roles (research:data-steward (requires `research` plugin), foundry:web-explorer, foundry:doc-scribe, foundry:creator, foundry:qa-specialist, oss:cicd-steward, oss:shepherd)
   - `haiku` — mechanical high-frequency work ONLY, with every judgement-free step scripted (e.g. oss:gh-scraper and oss:repo-warden, whose fetch, assembly and metric extraction run as `bin/` scripts); NOT for analysis/auditing roles that require substantive reasoning
   - Aliases only, never a pinned model ID. `opusplan` as subagent frontmatter runs `sonnet` (subagents never enter plan mode) — use `opus` or `sonnet` explicitly.

4. Resolve the template directory through `resolve_skill_subdir.py manage templates`; use its returned concrete path and stop if resolution fails:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
MANAGE_TPL=$(python -I "$PLUGIN_ROOT/bin/resolve_skill_subdir.py" manage templates) || { printf "! BREAKING: manage templates not found — run /foundry:setup first\n"; exit 1; }  # timeout: 5000
echo "Template dir: $MANAGE_TPL"
```

5. Spawn **foundry:sw-engineer** subagent to scaffold and write agent file. `foundry:curator` is the wrong delegate here — its NOT-for explicitly excludes creating or scaffolding agents/skills; curator only reviews and edits existing config. `foundry:sw-engineer` owns scaffolding (treat agent `.md` as a config artifact whose authoring is a software task — frontmatter schema, tool selection, structural completeness).

> Before passing the resolved schema file path to sw-engineer: require the completed validation above on either branch. Schema unavailable or invalid: proceed with default frontmatter fields (name, description, tools, model, color) — note omission in Step 10 report. Choose `<tools>` from the scaffold's tool-selection guidance.

```markdown
Run `cat "<MANAGE_TPL>/agent-scaffold.md"` via the Bash tool (substitute resolved path from bash block above — do not pass literal `$MANAGE_TPL` to the agent).
Also read the validated resolved schema file `<MANAGE_SCHEMA_FILE>` to incorporate any new frontmatter fields (substitute its concrete path on either branch; if unavailable, omit this read and use default frontmatter fields: name, description, tools, model, color).
Scaffold `.claude/agents/<name>.md` with:
- Frontmatter: name=<name>, description=<description>, tools=<tools>, model=<model>, color=<color>; add any broadly-useful new fields from the schema
- Body: rich domain-specific content for the role described by the description, following all content rules and tool selection guidelines in the scaffold template
Write the file using the Write tool.
Return ONLY: {"status":"done","file":".claude/agents/<name>.md","lines":N,"confidence":0.N}
```

Deadline (§Deadlines, constants): in this spawn response Write `.temp/manage/agent-watch-manage.tsv` = `sw-engineer-agent\t-\t900` (envelope-only).

Spawn passes no `isolation` (`agents/sw-engineer.md` §Worktree isolation), so the scaffolded file lands in the caller's tree and later steps Glob it in place.
