<!-- file: default.md — consumers: SKILL.md (Step 1 block, default mode) -->

## Step 2: Analyze work patterns

Look for signals of repetitive or specialist work. Guard each independent git command with `git rev-parse --is-inside-work-tree >/dev/null 2>&1` before running it; outside a repository, report git history unavailable and continue with task and lesson evidence. First three git commands independent — run in parallel:

```bash
# timeout: 3000
# --- run these three in parallel ---
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then git log --oneline -50; else echo "git history unavailable"; fi

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then git log --name-only --pretty="" -30 | sort | uniq -c | sort -rn | head -20; else echo "git history unavailable"; fi

if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then git log --oneline -100 | cut -d' ' -f2 | sort | uniq -c | sort -rn | head -15; else echo "git history unavailable"; fi
```

Issue the git block above and the Glob tool call (pattern `todo_*.md`, path `.plans/active/`) listing active task files in one response. Then read each listed task file with Read tool. Also read `.notes/lessons.md` (if exists) for task history and conversation hints.

If `ARGUMENTS_FINAL` from the parse stdout is non-empty, use it as additional context for pattern analysis.

Step 2 is complete only after those reads. Write the boundary contract now, never earlier: a resume from it goes straight to Step 3, so a checkpoint written before the reads would skip required pattern evidence. The contract carries `EAGER`, `ARGUMENTS_FINAL` and the keep items, no scan result; the block re-reads both flags from the parse sentinels. If either is missing, rerun the `parse-skill-flags.py` block before Step 1 in `SKILL.md` with the original invocation, then repeat Steps 1–2 before checkpointing.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
export TMPDIR="${TMPDIR:-/tmp}"
IFS= read -r EAGER < "${TMPDIR:-/tmp}/distill-state-eager-${CSID}" 2>/dev/null || { echo "! BLOCKED — missing eager flag"; exit 1; }
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/distill-state-clean-args-${CSID}" 2>/dev/null || { echo "! BLOCKED — missing parsed arguments"; exit 1; }
_PRESERVE="run-dir=n/a, eager=$EAGER, arguments-final=$CLEAN_ARGS"
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-file "${TMPDIR:-/tmp}/distill-state-${CSID}/keep-items" "foundry:distill" "gap-analysis (after work-pattern scan and task/lesson reads)" "n/a" "$_PRESERVE" "load skills/distill/modes/default.md via the Step 1 loader → gap analysis (Step 3) → duplication check (Step 4) → report (Step 5)" || exit $?  # timeout: 5000
```

### Frequency Heuristics

- **3+ occurrences** of pattern in recent history: candidate for automation
- **2+ different projects** using same manual process: cross-project skill
- **significant manual effort** per occurrence (subjective — use git history context): high-value automation target
- **Domain-specific knowledge** required: candidate for specialist agent (not just skill)

With `--eager` (lower thresholds):

- **2+ occurrences**: candidate for automation
- **1 occurrence** with significant manual effort: qualifies as high-value candidate
- Domain-specific threshold unchanged

## Step 3: Gap analysis

For each identified pattern, check:

1. **Already covered?** — search existing agent/skill descriptions for overlap
2. **Frequent enough?** — recurring ≥3 times or clearly domain-specialized (see Step 2 heuristics — combine ≥3 occurrences with effort/frequency signals from Steps 1–2)
3. **Would specialist add quality?** — needs deep domain knowledge?
4. **Too narrow?** — single-use task doesn't warrant persistent agent

Thresholds for recommendation:

- **New agent**: recurring specialist role, complex decision-making, 5+ distinct capabilities
- **New skill**: workflow orchestration, multi-step process with fixed structure
- **No new file needed**: one-off or already covered by existing agent

## Step 4: Check for duplication

Before recommending anything, run overlap check and anti-pattern checklist:

```markdown
For each candidate agent/skill:
- Does any existing agent cover >50% of its scope? → enhance existing instead
  (with --eager: lower to >30%; any shared single named capability → flag as boundary issue)
- Is the name/description confusingly similar to an existing one? → rename existing
```

Anti-pattern checklist — reject candidate if any apply:

1. **Role vs task confusion**: agents are roles, not tasks. Don't create agent per different topic.
2. **Near-duplicate**: candidate duplicates existing agent, slightly different name. Enhance existing instead.
3. **Thin wrapper**: candidate skill just calls one agent with fixed args. Not enough value for new skill file. Exception: skills adding measure-first/measure-after bookends, multi-mode dispatch across 3+ agents, or safety breaks (retry limits, validation gates) justify wrapper even if only one agent executes for given invocation.

## Step 5: Report

Print report below in reply, rendered normal Markdown (§Report-first gate: all five parts, empty ones stated). Default mode has no gate: after the report, print next steps as plain-text user-run commands, never as a question (§Report-first gate, default-mode line).

```markdown
## Agent/Skill Suggestions

**Summary**: [N patterns scanned · N gaps · N recommendations]

**Recommendations** (`none — <reason>` when empty):

### Existing Coverage (no gaps found)
- [agent/skill]: covers [pattern] well — no new file needed

### Recommend: New Agent — [name]
**Trigger**: [what recurring pattern or gap justifies this]
**Gap**: [what existing agents don't cover]
**Scope**: [what it would do — 3-5 bullet points]
**Suggested tools**: [Read, Write, Edit, Bash, etc.]
**Draft description**: "[one-line description for frontmatter]"

### Recommend: New Skill — [name]
**Trigger**: [what repetitive workflow justifies this]
**Gap**: [why existing skills don't cover it]
**Scope**: [what workflow steps it would orchestrate]
**Draft description**: "[one-line description for frontmatter]"

### Recommend: Enhance Existing — [agent/skill name]
**Add**: [specific capability missing from current version]
**Why**: [what recurring task would benefit]

### No Action Needed
[pattern]: already handled by [existing agent/skill]

**Findings table** (`none — <reason>` when no pattern found):

| Pattern | Occurrences | Covered by | Gap |
|---------|-------------|------------|-----|
| [pattern] | [N] | [agent/skill or —] | [yes/no] |

**Review verdict**: none — default mode runs no reviewer

**Open decisions**:
- [choice needing user input, e.g. which recommendation to scaffold — or `none — <reason>`]

## Confidence
**Score**: [0.NN]
**Gaps**:
- (-0.NN) [e.g., git history too shallow, task files not present, descriptions too generic to compare]

**Refinements**: N passes. [Pass 1: <what improved>. Pass 2: <what improved>.] — omit if 0 passes
```

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --clear  # clear contract — skill complete (compaction-contract.md §Lifecycle)  # timeout: 5000
```
