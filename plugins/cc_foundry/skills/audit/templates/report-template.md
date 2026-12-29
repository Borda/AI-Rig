Output complete audit summary. List each audited file by name in `### Files Audited` — from Step 2 inventory; counts alone insufficient.

```markdown
---
Title:    Audit — .claude/ config
Date:     [YYYY-MM-DD]
Scope:    [N agents, N skills, N rules, N hooks]
Focus:    [config quality audit — agents / skills / routing / all]
Agents:   foundry:curator, foundry:challenger (adversarial mode only)
Outcome:  CLEAN | NEEDS_ATTENTION | BLOCKED
Findings: [N] security · [N] critical · [N] high · [N] medium · [N] low
Confidence: [aggregate of agent Confidence-block scores]
Next steps: fix findings → re-run /foundry:audit; plugin-source edits: update/reinstall, then /foundry:setup
Path:       → .reports/audit/[report timestamp]/report.md
---

## Audit Complete — .claude/ config

### Files Audited
- **Agents** (N): name-1, name-2, ...
- **Skills** (N): name-1, name-2, ...
- **Rules** (N): name-1, name-2, ...
- **Hooks** (N): file-1.js, file-2.js, ...
- **Settings**: settings.json
- **Communication** (if in scope): communication.md, quality-gates.md, TEAM_PROTOCOL.md, file-handoff-protocol.md

### Unscanned Plugins

> Omit section entirely when the `unscanned-plugins` sentinel is empty (written by SKILL.md Step 2 — `--local`/`plugins` coverage reconciliation or the default-scope coverage guard).

⚠ UNSCANNED: codemap-py — no files matched scope globs

**A non-empty section here means the sweep above is incomplete for that plugin** — its findings count of zero is not "clean", it is "not checked". Re-run after confirming the plugin's `.claude-plugin/plugin.json` `skills`/`agents` fields resolve correctly.

### Security Findings

> Omit section entirely when no security findings present.

| Severity | ID | File | Finding | Fix |
|---|---|---|---|---|
| `security/critical` | C37-1 | `hooks/foo.js` | Hardcoded API key on line 12 | Remove; use env var `$MY_KEY` |
| `security/high` | C35-1 | `skills/bar/SKILL.md` | Unquoted `$ARGUMENTS` in bash block | Route via bin/parse-skill-flags.py |

**Required action before any `/foundry:setup` or merge**: resolve all security findings — they are not deferred to "fix all" queue.

### Findings
| Severity | Found | Fixed | Remaining |
|---|---|---|---|
| security | N | N | 0 |
| critical | N | N | 0 |
| high | N | N | 0 |
| medium | N | N | 0 |
| low | N | N (options a and c) | N |

**Fix convergence**: Converged in N pass(es) — 0 fixable findings remain.
```

Or if limit hit:

```markdown
**Fix convergence**: ⚠ CONVERGENCE LIMIT reached (5 passes) — N fixable findings remain (see Remaining section).
```

(Omit fix convergence line when user picked "skip" from gate — only shown when fix option chosen.)

```markdown
### Fixes Applied

| File | Change |
| --- | --- |
| agents/foo.md | Replaced broken ref `old-agent` → `correct-agent` |

### Remaining (low/nits not fixed in this run; manual review optional)

- [low findings that were not auto-fixed]
- [any infinite loops flagged for user decision]
```

### Code Block Similarity

Include when any `$RUN_DIR/efficiency/efficiency-check33-*.md` file exists (`--efficiency` mode; also accept run-root `$RUN_DIR/efficiency-check33-*.md` reports), or when `$RUN_DIR/similarity-check33.md` exists (non-efficiency Check 33 output written by `checks-skills-duplication.md`). When per-plugin efficiency files exist they take precedence over `similarity-check33.md` so tables are not embedded twice. Read each matching file from the selected output set and embed both tables verbatim, grouped by plugin for per-plugin reports — do NOT summarize. Label:

```markdown
#### Purpose-based similarity clusters — Check 33 / --efficiency only
[table 1]
[table 2]
```

> Replace each placeholder with the corresponding table from each matching Check 33 file, verbatim and in order.

Omit section only if neither per-plugin nor non-efficiency Check 33 files exist.

```markdown
### Agent Confidence

| File | Score | Label | Gaps |
| --- | --- | --- | --- |
| agents/foo.md | 0.92 | high | — |
| skills/bar/SKILL.md | 0.64 | ⚠ low | no runtime data for bash validation |

Low-confidence files re-audited: N | Still uncertain after retry: N (see gaps above)

### Next Step

Plugin-source edits reach `~/.claude/` only via plugin update or reinstall; `/foundry:setup` afterwards merges plugin settings/rules only, it does not copy project `.claude/` edits.

```
