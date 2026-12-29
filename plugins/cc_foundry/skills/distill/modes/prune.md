# Mode: Memory Pruning

<!-- file: prune.md — consumers: distill/SKILL.md -->

Triggered when the first normalized argument token is `prune`. Locate, evaluate, and trim project memory files and their index.

**Find memory file:**

<!-- Note: if the auto-memory path convention changes, update this slug derivation. -->

<!-- Slug-divergence guard: `resolve_memory_dir.py` is the single source of truth for the memory directory and `MEMORY.md` filename. Any consumer that reads or writes project memory (e.g. distill's `memory` mode — `modes/memory.md`) MUST resolve the same path via this script — do NOT hardcode an alternate slug or filename here or elsewhere; divergence causes silent split-brain between writer and reader. -->

```bash
# timeout: 45000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
FOUND=$(find "$HOME/.claude/projects" -maxdepth 3 -name "MEMORY.md" -path "*/memory/MEMORY.md" 2>/dev/null | sort)
CUR_MEM=$(python -I "$PLUGIN_ROOT/bin/resolve_memory_dir.py" 2>/dev/null)
if [ -z "$FOUND" ]; then
    echo "PRUNE_ABORT"
    echo "PRUNE_ABORT_REASON: no memory files found under ~/.claude/projects/"
else
    echo "PRUNE_FOUND"
    echo "$FOUND" | while IFS= read -r f; do
        slug=$(echo "$f" | sed 's|.*/projects/||;s|/memory/MEMORY.md||')
        tokens=$(( $(wc -c < "$f" 2>/dev/null || echo 0) / 3 ))
        # -ef, not string compare: resolver slug casing can differ from on-disk dir name
        scope=other; [ -n "$CUR_MEM" ] && [ "$f" -ef "$CUR_MEM/MEMORY.md" ] && scope=current
        echo "PRUNE_ENTRY: $slug | ${tokens} tokens | $scope | $f"
    done
fi
```

**Short-circuit**: after block runs, scan for `PRUNE_ABORT` (exact-line match). If present, stop prune mode, end with Confidence block. Otherwise collect all `PRUNE_ENTRY:` lines — each has format `<slug> | <N> tokens | <scope> | <path>`.

**CLAUDE.md overlap scope**: only the `current` entry (memory of the project in the working directory) is compared against this project's CLAUDE.md. An `other` entry belongs to a different project whose CLAUDE.md is not loaded here — never Drop or Trim its memory files for duplication, judge them on their own content only.

**If `PROJECT_FLAG == true`** (interactive picker): call `AskUserQuestion` with `multiSelect: true` (§Report-first gate exclusion: `--project` picker). Build options from `PRUNE_ENTRY` lines — label = `<slug> (tokens=<N>)`, description = `prune this project's memory`. Max 3 project options plus `Skip` (4-option cap): more than 3 projects found, take the `current` entry plus the largest others by token count up to 3, note in question text that remaining projects were omitted (user can re-run). Always add a final option with label `Skip`, description `exit without changes`. Checked slugs: extract matching `<path>` fields as working set.

**If `PROJECT_FLAG == false`**: working set = the `<path>` of the `current` PRUNE_ENTRY only — memory of the project in the working directory. No `current` entry: print `No memory file for the current project — re-run with --project to pick another.`, stop prune mode, end with Confidence block. Never prune `other` projects without the picker.

**Memory inventory** — for each selected project, Read `MEMORY.md` as the index, then Glob `*.md` in its memory directory excluding `MEMORY.md`; Read every memory file's frontmatter and full body, including unlinked files. Evaluate bodies, never index summaries alone. Key each proposal by exact memory-file path and its matching index link(s); retain frontmatter on trims. Missing files, malformed frontmatter, ambiguous links, and legacy inline facts in the index are reported separately for manual review, never silently dropped or treated as file-backed memories.

**Approved prune actions** — applies to both standard and eager flows, only after approval of the listed file paths and actions, including removals for Drop and Convert to rule. Before any memory mutation, create the snapshot directory with Bash `mkdir -p -- ".temp/distill/prune/pre/<slug>"`, then copy each selected memory file and its project's `MEMORY.md` with Bash `cp -p -- "<source-path>" "<snapshot-path>"` into that directory, using unique snapshot names and recording the source-to-snapshot mapping. Substitute concrete paths before each command; any failed directory creation or snapshot stops that project's writes. Drop: delete only the approved memory file with Bash `rm -- "<approved-memory-file>"`, then remove its matching index link(s) with Edit; a failed deletion leaves the index unchanged. A failed index edit restores the file from its snapshot and stops that project's apply. Trim: Edit the memory file body, preserve frontmatter, and update its index summary only if meaning changed. Convert to rule: Write the proposed rule draft first; only after that Write succeeds, remove the selected memory file and index link(s) using the same approved Drop procedure. After applying, compare each surviving target with its snapshot, list deletions, and verify every retained index link resolves and every retained memory stays discoverable. Unexpected changes stop for review; never restore unrelated user edits.

**Parallel analysis across projects** (`$EAGER == false` only) — everything from here to the Prune open items paragraph is skipped when `$EAGER == true`: no analysis spawn, no `agent-watch-analysis.tsv`; eager runs spawn only at P-eager-1 (which reads the same files) and P-eager-3. Working sets with 2+ projects: spawn one analysis agent per project simultaneously. Single-project working sets: run P1–P2 inline (no spawn).

Spawn one `Agent(subagent_type="general-purpose", model="sonnet", name="prune-analysis-<slug>", description="Classify project memory files", prompt="<analysis prompt below>")` per project (mechanical Drop/Trim/Keep classification — no reasoning tier needed; no schema — returns text analysis):

```text
Read MEMORY.md at <absolute-path> as the index (scope: <current|other>), then Glob *.md in its directory excluding MEMORY.md and Read every memory file's frontmatter and full body, including unlinked files. Evaluate file bodies, not index summaries; report missing files, malformed frontmatter, ambiguous links and legacy inline index facts separately for manual review, never as Drop/Trim proposals.
Scope current only: also read CLAUDE.md and .claude/CLAUDE.md in the current working directory (limit=40 each, whichever exist) to identify overlap — anything already there need not live in memory. Scope other: skip CLAUDE.md; that project's CLAUDE.md is not this one, so never cite duplication.
Evaluate every memory file using these criteria:
  Drop: stale/no-longer-accurate, fully duplicated in CLAUDE.md (scope current only), resolved one-time issues
  Trim: accurate but contains rationale/history no longer needed day-to-day; keep operational facts only
  Keep: rules applied every session, project-specific facts absent from CLAUDE.md
Return structured analysis (no prose):
PROJECT: <slug>
DROP: <memory-file path and index links> — <one-line reason>
TRIM: <memory-file path and index links> — <what to keep vs remove>
KEEP: <memory-file path>
CONFIDENCE: 0.N
```

In the spawn response Write `.temp/distill/prune/agent-watch-analysis.tsv` — one row per project, `<slug>\t-\t600` (envelope-only) — then end the turn; never `ScheduleWakeup`, `ListAgents`, `Monitor`, a filler call, a "waiting" line, or a sleep (`_shared/agent-spawn-protocol.md` §Deadlines). On each notification run `python -I "${CLAUDE_PLUGIN_ROOT}/bin/agent_watch.py" --state-dir ".temp/distill/prune"` once; a project whose notification carried no analysis is ⏱ `timed_out` — list it as not analysed. Once every row is settled, merge into consolidated proposal list keyed by slug, labeling each section with its project slug.

**Prune open items** — manual-review items (missing files, malformed frontmatter, ambiguous links, legacy inline index facts) + timed-out projects (not analysed). Every prune report's Open decisions lists them.

**If `$EAGER == true`**: skip P1–P3 below, execute P-eager steps:

**P-eager-1**: spawn one `Agent(subagent_type="general-purpose", model="sonnet", name="prune-score-<slug>", description="Score project memory files", prompt="<scoring prompt below>")` per project in parallel (structured two-dimension scoring — no reasoning tier needed); working sets with 2+ projects; inline for single project. Each agent scores every memory file in its assigned memory directory:

```text
Read MEMORY.md at <absolute-path> as the index, then Glob *.md in its directory excluding MEMORY.md and Read every memory file's frontmatter and full body, including unlinked files. Evaluate file bodies, not index summaries; report missing files, malformed frontmatter, ambiguous links and legacy inline index facts separately for manual review, never as scored Drop/Trim candidates.
Score every memory file on two dimensions:
  Usage likelihood: High (every session) | Moderate (occasional) | Low (rare/one-off)
  Impact if missing: High (wrong behavior) | Moderate (degraded output) | Low (no effect)
  Tier: P0=keep (High×High or High×Moderate) | P1=trim (Moderate×Moderate or mixed) | P2=drop (Low on either)
  Action: if content belongs in rules/*.md or agent file → "→ rule"
Return ONLY (one TSV line per memory file, no prose):
PROJECT:<slug>  #:<n>  File:<exact path>  IndexLinks:<matching links or unlinked>  Usage:<tier>  Impact:<tier>  Tier:P<n>  Action:<keep|drop|trim|→ rule>
```

Working sets with 2+ projects: in the spawn response Write `.temp/distill/prune/agent-watch-score.tsv` — one row per project, `prune-score-<slug>\t-\t600` (envelope-only) — then end the turn; never `ScheduleWakeup`, `ListAgents`, `Monitor`, a filler call, a "waiting" line, or a sleep (`_shared/agent-spawn-protocol.md` §Deadlines). On each notification run `python -I "${CLAUDE_PLUGIN_ROOT}/bin/agent_watch.py" --state-dir ".temp/distill/prune"` once; a project whose notification carried no scores is ⏱ `timed_out` — list it as not analysed. A row settled here stays settled when a later check reprints it.

After every row is settled (single project: after the inline scoring), collect responses from all projects. Assign sequential `#` IDs across all projects. Build one consolidated scored table (all projects, `#` as primary sort) with the legend below; save and print it at P-eager-2:

- **Usage likelihood**: High = needed every session · Moderate = occasional · Low = rare/one-off
- **Impact if missing**: High = wrong behavior without it · Moderate = degraded output · Low = no effect
- **Tier** (derived): P0 = keep · P1 = trim candidate · P2 = drop/convert candidate
  - P0: High×High or High×Moderate
  - P1: any Moderate×Moderate or mixed High/Low signal
  - P2: Low usage OR Low impact (especially both)
- **Action**: entries whose content could live in `rules/*.md` or an agent file → mark `→ rule` in Action column

```text
| #  | Project | Memory file | Usage likelihood | Impact if missing | Tier | Action      |
|----|---------|---------|-----------------|-------------------|------|-------------|
| 1  | slug-a  | ...     | High            | High              | P0   | Keep        |
| 2  | slug-b  | ...     | Low             | Low               | P2   | Drop        |
| 3  | slug-a  | ...     | Moderate        | High              | P1   | Trim        |
| 4  | slug-b  | ...     | Low             | High              | P2   | → rule      |

Legend:
  Usage likelihood — High: every session · Moderate: occasional · Low: rare/one-off
  Impact if missing — High: wrong behavior · Moderate: degraded · Low: no effect
  Tier — P0: keep · P1: trim candidate · P2: drop/convert candidate
  Action — "→ rule" entries can be promoted to rules/*.md then dropped from memory
```

**P-eager-2 zero-result** — no P1/P2 row (every entry P0 keep, no `→ rule`): zero-result run (SKILL.md §Report-first gate) — print five-part report, no question: **Summary** — counts by tier, project count; **Recommendations** — `none — every analysed entry P0, keep all`; **Findings table** — full scored table and legend; **Review verdict** — `none — prune mode runs no reviewer`; **Open decisions** — prune open items, or `none — nothing open`. Skip P-eager-2 question and P-eager-3; end with Confidence.

**P-eager-2**: Write the gate report (SKILL.md §Report-first gate) to `.temp/distill/prune/scored.md` first: **Summary** — counts by tier, project count; **Recommendations** — recommended tier selection and `→ rule` conversions; **Findings table** — full scored table and legend; **Review verdict** — `none — prune mode runs no reviewer`; **Open decisions** — prune open items and what this question decides. It is printed once, rendered as normal Markdown, as the last reply text before the question call — same response, no tool call between; the saved file never replaces the print. Call `AskUserQuestion` tool; its question text carries the prune headline, counts by tier, project count, the one-line top recommendation and `→ .temp/distill/prune/scored.md` — do NOT write question as plain text. Keep the question text to at most 6 plain lines (target 600 characters, hard cap 1,500), with no table, no pipe layout and no code fence. Options carry labels and one-line action descriptions, no `preview`; place the recommended option second without changing labels or answer mapping.

- question: "Which entries to prune? Select tier or type item numbers (e.g. 2, 4, 7)." Offer only actionable options: `All P2` only when P2 rows exist, `All P1 + P2` only when P1 rows exist, `Specific items` and `Skip` always.
- (a) label: `All P2` — description: drop all tier-P2 entries; apply `→ rule` conversions as proposals
- (b) label: `All P1 + P2` — description: trim P1 entries and drop P2 entries
- (c) label: `Specific items` — description: item numbers asked next via the question tool; applies only those
- (d) label: `Skip` — description: leave memory files and MEMORY.md untouched; user edits manually

User picks (c): call `AskUserQuestion` (§Report-first gate exclusion: follow-up within printed gate); its question text carries counts by tier, the one-line top recommendation and `→ .temp/distill/prune/scored.md`, asking for item numbers such as `2, 4, 7` typed in the auto-added `Other` answer; options `Back` (return to the prune choice) and `Skip` (leave memory untouched). Resolve item numbers against # column before proceeding.

**P-eager-3**: Spawn one `Agent(subagent_type="foundry:curator", name="prune-apply-<slug>", description="Apply approved memory pruning", prompt="<apply prompt below>")` per project in parallel. Group selected `#` items by project slug; each agent receives only the items for its project. Substitute the absolute index path, the Memory inventory and Approved prune actions instructions, and the selected file paths inline before issuing each Agent call:

```text
Read MEMORY.md at <absolute-path> as the index and each selected memory file in full.
Apply these prune actions (files identified by # from scored table — only the items for this project):
  <list: # — exact memory-file path and index links — action (Drop | Trim | Convert to rule)>
Rules:
- Follow the supplied Approved prune actions snapshot, deletion, rollback and verification rules.
- Drop: delete only the approved memory file and remove its index link(s) together.
- Trim: keep operational directives in the memory file body (1 line max per entry), preserve frontmatter; remove rationale/backstory.
- Convert to rule: first Write the proposed rule content to .temp/distill/prune/rule-<slug>-<n>.md (<n> = item #) for user review; remove the selected memory file and index link(s) using the approved Drop procedure only after that Write succeeds — Write failed → keep both, count it as not converted. Do NOT write the rule file under rules/ or into an agent file.
Write memory body and MEMORY.md index changes using Edit; use Bash only for approved snapshots, exact-path deletions and verification.
Return ONLY: {"status":"done","project":"<slug>","sections_dropped":N,"sections_trimmed":N,"rule_conversions":N,"rule_drafts":["<draft path>",...],"confidence":0.N}
```

The existing `sections_dropped` and `sections_trimmed` envelope fields count memory files; `rule_conversions` counts proposed drafts, never unapproved removals.

Same deadline protocol: in the spawn response Write `.temp/distill/prune/agent-watch-apply.tsv` (`<slug>\t-\t600` per curator), end the turn, run the check once per notification; a curator whose notification carried no envelope is ⏱ `timed_out` — report that project's MEMORY.md as unverified. Once every row is settled, collect results. Print consolidated summary:

```text
Pruned MEMORY.md — <date>
  Projects processed: N
  Dropped: N memory files total — [project: paths, ...]
  Trimmed: N memory files total — [project: paths, ...]
  Rule conversions proposed: N — [project: names, ...] (review and write manually or via /foundry:manage)
  Rule drafts: [every rule_drafts path from the envelopes]
  Kept:    N memory files unchanged
  Saved:   ~N lines total
```

End response with `## Confidence` block per CLAUDE.md output standards.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --clear  # clear contract — skill complete (compaction-contract.md §Lifecycle)  # timeout: 5000
```

**Otherwise** (`$EAGER == false`) — standard read-only advisory flow:

**Evaluate each memory file body against these criteria:**

- **Drop**: content no longer accurate (removed features, resolved one-time issues, superseded decisions), or fully duplicated in CLAUDE.md (`current` entry only — see CLAUDE.md overlap scope above)
- **Trim**: memory files still accurate but containing implementation history or rationale no longer needed day-to-day — keep operational facts (what/where), drop why-it-was-built backstory
- **Keep**: rules actively applied every session; project-specific facts absent from CLAUDE.md; anything model needs to act correctly

**Memory-write gate** — prune mode runs read-only by default and never edits or deletes any memory file or changes `MEMORY.md` before an explicit approval answer at the P3 or P-eager-2 gate; this rule applies in every installation, regardless of project CLAUDE.md content. Produce advisory diff/report rather than applying edits silently:

**P1**: Read all memory file bodies from the Memory inventory (parallel across 2+ projects). Analyse each for stale, redundant, and verbose entries.

**P2**: Build consolidated proposed prune report across all projects and Write it to `.temp/distill/prune/proposals.md` first as the gate report (SKILL.md §Report-first gate): **Summary** — project count, Drop/Trim/Keep counts; **Recommendations** — Drop/Trim proposals below with reasons; **Findings list** — per-project proposal list; **Review verdict** — `none — prune mode runs no reviewer`; **Open decisions** — prune open items and what P3 decides. It is printed once, rendered as normal Markdown, as the last reply text before the P3 question call — same response, no tool call between; the saved file never replaces the print. The question text carries the prune headline, project count, Drop/Trim counts, the one-line top recommendation and `→ .temp/distill/prune/proposals.md`. Keep the question text to at most 6 plain lines (target 600 characters, hard cap 1,500), with no table, no pipe layout and no code fence. Options carry labels and one-line action descriptions, no `preview`; place the recommended option second without changing labels or answer mapping. Report format:

```text
Prune proposals (apply manually unless explicitly approved below):

[Project: <slug>]
  Drop  — <exact memory-file path and index links>: <reason>
  Trim  — <exact memory-file path and index links>: <what to remove vs keep>

[Project: <slug>]
  ...
```

**P2 zero-result** — no Drop or Trim proposal in any project: zero-result run (SKILL.md §Report-first gate) — print five-part report, no question: **Summary** — project count, `0` Drop/Trim, Keep count; **Recommendations** — `none — every analysed memory file kept`; **Findings list** — `none — no Drop/Trim proposal`; **Review verdict** — `none — prune mode runs no reviewer`; **Open decisions** — prune open items, or `none — nothing open`. Skip P3; end with Confidence.

**P3**: Call `AskUserQuestion` after the P2 gate report print (SKILL.md §Report-first gate); its question text carries the prune headline, project count, Drop/Trim counts, the one-line top recommendation and `→ .temp/distill/prune/proposals.md`, no `preview` — do NOT write question as plain text. Map options directly into tool call:

- question: "Apply prune edits across all N project memory files?" Options always actionable: P2 zero-result handles an empty proposal set.
- (a) label: `Apply now` — description: apply all proposals to all memory files in parallel
- (b) label: `Show diff first` — description: print line-by-line preview before applying any change
- (c) label: `Skip` — description: leave all MEMORY.md files untouched; user will edit manually

User picks (b): line-by-line diff printed first; per change, `AskUserQuestion` approve or skip (§Report-first gate exclusion: per-item approval after printed diff). Only after user picks (a), or approves under (b), may memory files or index links be changed or deleted. **Never apply prune edits silently.** Follow Approved prune actions above for snapshots, body edits, exact-path deletions, index updates and verification; apply across projects in parallel (one owner per project).

Print consolidated summary after applying (or after user declines):

```text
Pruned MEMORY.md — <date>
  Projects: N
  Dropped: N memory files total — [project: paths, ...]
  Trimmed: N memory files total — [project: paths, ...]
  Kept:    N memory files unchanged
  Saved:   ~N lines total
```

End response with `## Confidence` block per CLAUDE.md output standards.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --clear  # clear contract — skill complete (compaction-contract.md §Lifecycle)  # timeout: 5000
```
