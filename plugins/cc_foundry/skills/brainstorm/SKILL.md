---
name: brainstorm
description: 'Iterative brainstorming skill for turning fuzzy ideas into approved tree documents. Diverges into branches, deepens and prunes them over many rounds, saves a tree doc. Run breakdown on the tree to distill it into a spec via guided questions. SKIP: a content outline to co-create, or one already approved and awaiting finished content (use foundry:create — create co-creates the outline, foundry:creator writes the finished artifact; brainstorm is for idea generation before an outline exists); a code-level implementation plan derived from an existing spec (use develop:plan (requires `develop` plugin)).'
argument-hint: <fuzzy idea or feature goal> [--tight|--deep] [--type <type>] [--keep "<items>"] | breakdown <tree-or-spec-file>
disable-model-invocation: true
allowed-tools: Read, Write, Bash, Grep, Agent, TaskCreate, TaskUpdate, TaskList, AskUserQuestion
effort: medium
---

<objective>

Turn unformed idea into branching exploration tree, then distill into spec. Idea mode = pure divergence — grow tree of directions, deepen promising branches, prune others, save result. No premature convergence. Run `breakdown` on tree when ready: asks distillation questions, writes spec section-by-section. NOT for implementation or code-gen — see `develop` plugin (requires `develop` plugin).

> **HARD GATE:** Do NOT take any implementation action — writing code, creating files, scaffolding — until user approves design (spec). Applies regardless of perceived simplicity. Simple idea can have short tree and spec, but process never skipped. </objective>

<inputs>

- **$ARGUMENTS**: required — fuzzy idea, goal, or feature request in any form; one sentence enough

- **`--tight`** — reduced-ceremony mode: see per-step caps below — 5/5/1 bounds vs default 10/10/2. Good for well-scoped ideas where problem already understood.

- **`--deep`** — extended-ceremony mode: 15/15/3 bounds vs default 10/10/2. Good for ambiguous problems where more exploration valuable.

- Default (no flag): behaviour unchanged — 10/10/2 bounds.

- **`--type <type>`** — optional type hint for idea mode. One of: `application` (app/service with users/endpoints), `workflow` (automation, pipeline, script), `utility` (helper library, tool, CLI), `config` (`.claude/` agents/skills/rules), `research` (investigation, survey, experiment design). Affects Step 1 scan patterns and Step 2 question framing. Omit if unsure — skill works without it.

- **`breakdown <tree-or-spec-file>`** — breakdown mode: read already-saved tree (`Status: tree`) or spec (`Status: draft`). For tree: ask distillation questions, write spec section-by-section. For spec: scan for blocking open questions then generate ordered action plan. Skips Steps 1–6 entirely.

</inputs>

<compaction>
- Key boundary 1: end of Step 4 (tree doc saved to .plans/blueprint/), before Step 5 tree review.
- Preserve at boundary 1: tree file path (.plans/blueprint/YYYY-MM-DD-<slug>.md), sidecar path (if viewer active), report run dir (.reports/brainstorm/<ts>/).
- Terminal path: Step 6 option (a) approval — suggest breakdown and stop.
</compaction>

<workflow>

**Task hygiene** — task tools may be deferred; load before first use: `ToolSearch(query="select:TaskList,TaskCreate,TaskUpdate,TaskGet", max_results=4)`. Call `TaskList` first and triage each task it returns: `completed` if work clearly done, `deleted` if orphaned, keep `in_progress` only if genuinely continuing. Never spend a turn on bookkeeping alone — every `TaskCreate`/`TaskUpdate` ships in the same response as the next substantive tool call; one exception, `TaskUpdate(completed)` immediately before a long output block (`rules/task-lifecycle.md`).

**Task tracking**: Before Step 1, create TaskCreate entries for all 6 steps (context scan, clarifying questions, build tree, save tree, tree review, present + gate). Then print session plan to user:

> **Brainstorming: \<goal from $ARGUMENTS>** Plan: context scan → clarifying questions → build tree → save tree doc → review → approval gate. Starting with a codebase scan...

## Step 0: Parse flags

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py" --flags tight,deep --value-flags type --keep-state brainstorm-state -- "$ARGUMENTS" >/dev/null;  # timeout: 5000 — no eval; brainstorm-state-<flag>-${CSID} sentinels + keep-items, clears stale contract
IFS= read -r ARGUMENTS < "${TMPDIR:-/tmp}/brainstorm-state-clean-args-${CSID}" 2>/dev/null || ARGUMENTS=""
REPORT_DIR=".reports/brainstorm/$(date -u +%Y-%m-%dT%H-%M-%SZ)"
echo "$REPORT_DIR" > "${TMPDIR:-/tmp}/brainstorm-state-report-dir-${CSID}"
echo "report dir: $REPORT_DIR/"
```

**Report run dir**: every `.reports/brainstorm/<ts>/` artifact below (breakdown mode included) uses the one `<ts>` persisted above for this invocation — rounds within a run replace their copy; a later run never overwrites an earlier run's files. Before a later Bash block uses the report directory, re-read it with `IFS= read -r REPORT_DIR < "${TMPDIR:-/tmp}/brainstorm-state-report-dir-${CSID}"`; if missing or empty, stop rather than derive a new timestamp, unless Step 4 recovers the existing run directory from this run's branch report as described below.

## Step 1: Context scan

**Unsupported flag check** — after all supported flags extracted (`--tight`, `--deep`, `--type`, `--keep`), scan `$ARGUMENTS` for remaining `--<token>` tokens. If found: invoke `AskUserQuestion` with question text `` ! Unknown flag(s): `--<token>`. Supported: `--tight`, `--deep`, `--type`, `--keep`. `` — (a) **Abort** (stop, re-invoke with correct flags) · (b) **Continue ignoring** (skip unknown flags, proceed). On Abort: stop.

Gather project context before asking anything:

- Read `README.md` and relevant files under `docs/`
- Grep for keywords from `$ARGUMENTS` across `src/` or project root
- Identify: related code that already exists, stated non-goals in docs, prior design decisions

**Type-aware scan patterns** (when `--type` declared):

- `application`: look for existing routes, controllers, components, API endpoints, auth middleware
- `workflow`: look for existing scripts, pipelines, CI configs, scheduled jobs, automation files
- `utility`: look for existing utils/, helpers/, lib/ directories and similar functions
- `config`: look for `.claude/` agents, skills, rules, and `settings.json` entries
- `research`: look for existing notes, benchmarks, prior experiment results, and related papers/tickets

When no `--type` declared, perform generic scan.

**Existing codebase guidance**: when project has existing code, note patterns in use (naming, architecture, data flow) — Step 3 branches follow established patterns unless idea explicitly requires changing them. Where existing code has problems affecting work (e.g. file grown too large, unclear boundaries), note as open threads — do not propose unrelated refactoring, but flag targeted improvements serving current goal.

Goal: understand constraints so questions targeted, not generic. If idea already exists or out of scope, say so immediately and stop.

**Scope check**: before asking clarifying questions, assess request size. If idea describes multiple independent subsystems (e.g. "build a platform with chat, file storage, billing, and analytics"), flag immediately — do not spend questions refining details of oversized scope. Help user decompose into sub-ideas: what are independent pieces, how do they relate, what order to tackle them? Then proceed with first sub-idea through normal idea mode flow.

**Live viewer init**: ask user whether to create live viewer before proceeding. Call `AskUserQuestion`:

- question: "Create live tree viewer for this session?"
- (a) label: `Yes — create viewer` — description: create JSON sidecar and serve tree viewer in browser
- (b) label: `No — skip viewer` — description: proceed without viewer; tree still saved to disk at Step 4

On **(b)**: skip viewer creation and the print launch note below; set `SIDECAR=""`, write an empty line to `${TMPDIR:-/tmp}/brainstorm-state-sidecar-${CSID}`, and skip all Write-to-sidecar steps throughout (Steps 3–4).

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
echo "" > "${TMPDIR:-/tmp}/brainstorm-state-sidecar-${CSID}"
```

On **(a)**:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# timeout: 3000
IFS= read -r REPORT_DIR < "${TMPDIR:-/tmp}/brainstorm-state-report-dir-${CSID}" 2>/dev/null || REPORT_DIR=""
[ -n "$REPORT_DIR" ] || { printf "! BLOCKED — report directory sentinel missing or empty; recover Step 0 run identity\n"; exit 1; }
VIEWER_DIR="$(pwd -P)/.temp/brainstorm/${REPORT_DIR##*/}/viewer"
mkdir -p "${VIEWER_DIR%/*}" || exit 1
mkdir "$VIEWER_DIR" || exit 1
cp "$PLUGIN_ROOT/skills/brainstorm/scripts/tree-viewer.html" "$VIEWER_DIR/tree-viewer.html" || exit 1
SIDECAR="$VIEWER_DIR/tree.json"
echo "$SIDECAR" > "${TMPDIR:-/tmp}/brainstorm-state-sidecar-${CSID}"
echo "$SIDECAR"
printf 'python -m http.server 8080 --bind 127.0.0.1 --directory %q\n' "$VIEWER_DIR"
```

**Persistence note**: shell variables do NOT persist across separate Bash calls. The `echo "$SIDECAR" > "${TMPDIR:-/tmp}/brainstorm-state-sidecar-${CSID}"` step above writes the path to a state file. At the top of every subsequent Bash block that references `$SIDECAR` (Steps 3–4), re-read it:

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

## Step 2: Clarifying questions

Use `AskUserQuestion` for every clarifying question — renders interactive prompt inline, not plain text.

Rules:

- **Hybrid pacing**: the FIRST `AskUserQuestion` call batches the 2–3 orientation questions whose framing does not depend on any prior answer — the type-aware openers below when `--type` is declared, otherwise the broadest scoping questions. Every question after that first call is asked **one at a time** — call `AskUserQuestion` once, wait for the answer, then decide whether another question is needed; those later questions are the ones that must adapt to what was just said, and batching them would forfeit that adaptation
- Always use **multiple-choice** options in `AskUserQuestion`: list lettered choices so user can reply with just "a", "b", or "c"; mark recommended option with **★** (e.g., `a) Option A`, `b) Option B ★ recommended`) so user has sensible default; apply §Tree summary format — Question text rule
- Maximum **10 questions** (5 in `--tight` mode, 15 in `--deep` mode) — after limit, proceed to Step 3 with what you have
- After question 3 (and every subsequent question), always include **escape hatch option**: `x) Enough questions — let's start building the tree` so user can move on if problem already well-defined. Keep at most 4 options total, including the escape hatch — at most 3 substantive choices plus `x)`.
- No solution proposals during this step — only gather information
- After each answer — for the batched first call, once after its whole answer set returns — briefly restate updated problem understanding in 1–2 sentences before asking next question or proceeding — simple acknowledgment ("Got it", "Understood") does not count; restatement must name what is now known about problem (e.g., "So the goal is X and the constraint is Y.")
- After restatement, add skill's own perspective in blockquote labelled **Skill's read:** — 1–2 sentences on what directions this answer opens up, what it makes more or less likely, or what tension it surfaces. Active hypothesis, not neutral summary (e.g., `> **Skill's read:** This makes me think the core challenge is X, which points toward approaches like Y`). Write as skill speaking.

**Gate**: do not proceed to Step 3 until problem well-defined or maximum question count reached. Aim for at least 3 questions to build enough context for rich tree.

**Type-aware question framing** (when `--type` declared): lead with type-appropriate questions first:

- `application`: ask about users (who uses it?), scale, and integration points before general questions
- `workflow`: ask about triggers (what starts it?), inputs, outputs, and failure handling first
- `utility`: ask about callers (who uses this library/tool?), interface shape, and scope of responsibility
- `config`: ask whether this targets existing agent/skill or is new, and what gap it fills in current setup
- `research`: ask about hypothesis or question being investigated, and what constitutes useful finding

## Step 3: Build the tree

Full creative session — grow, deepen, and prune tree of directions. Tree is output; convergence happens later in `breakdown`. Runs as loop of **tree operations**.

At Step 3 entry, derive `<slug>` from the current title (kebab-case, max 5 words) before writing any report artifact. Keep this slug for the run and reuse it in Step 4.

### Pre-seeding exchange

Before presenting formal branches, run brief free-form idea exchange — 2–3 rapid rounds. Goal: surface intuitions about direction before committing to structure. Like tennis rally — Claude serves first, user returns, branches emerge from what lands.

1. State skill's opening hypothesis: 1–2 sentences on where problem looks most interesting or tricky. Not a branch — just a read.
2. Immediately build **3–5 initial branches** (see Seeding the tree below) for the same call — no separate round-trip. Each branch is numbered (1, 2, 3, …) and ★ on the most promising one.
3. Call a single `AskUserQuestion` for the **reaction choice** (≤4 options per call per AQQ cap): "How does this look?" with exactly four options: (a) ★ recommended — pick branches to focus on (reply naming 1–3 branch numbers in free text) · (b) Not quite — let me redirect (reply describing the redirect) · (c) add more branches first · (d) skip focus selection — start tree ops with all branches open. Write the opening hypothesis, Opening framing and full branch list (Seeding the tree format) to `.reports/brainstorm/<ts>/<slug>-branches.md` first; they are printed once, rendered as normal Markdown, as the last reply text before the call. The question text carries the hypothesis headline, numbered branch names and `→ .reports/brainstorm/<ts>/<slug>-branches.md`; apply §Tree summary format — Question text rule. Users name branches by number rather than by sub-option letter so the AQQ stays at 4 options regardless of branch count.
4. Proceed to **Tree operations loop**:
   - (a) picked: user's free-text reply names 1–3 branches → set those as `▶️` focus; others remain `💭` open. If the reply doesn't parse into 1–3 valid branch numbers from the branches just shown (non-numeric, out of range, or none named), re-ask the same reaction question once, restating the valid branch number range; a second unparsable reply falls back to (d) — all branches `💭` open, no initial focus.
   - (b) picked: regenerate 2–3 fresh branches reflecting the redirect and re-enter step 3 (one re-entry allowed; second redirect proceeds with whatever branches exist)
   - (c) picked: generate 2–3 additional branches with different framing and re-enter step 3
   - (d) picked: enter tree ops with all branches `💭` open and no initial focus

**Skip on re-entry**: when looping back from Step 6 (b) "Needs more exploration", skip BOTH the pre-seeding exchange AND the Seeding the tree section — go straight to the Tree operations loop with existing branches as starting state. Do NOT re-seed (do NOT present new top-level branches as if starting fresh); user's previous tree is the operand for re-entry operations (add, close, deepen, etc.).

### Seeding the tree

Build **3–5 initial branches** (top-level directions) for the pre-seeding reaction question (steps 2–3 above own save/print/question; step 4 owns reaction handling). For each include:

- **Name**: short label
- **Core idea**: 2–3 sentences — what makes this branch distinct
- **Tension it resolves**: which aspect of problem this branch prioritises
- **What it trades away**: what gets harder or left unsolved
- **Skill's lean**: short honest opinion — what makes branch interesting or worth exploring, and any reservation skill has about it (e.g., "Interesting because it sidesteps the auth problem entirely, but risky if the data model isn't flexible.")

**YAGNI filter**: when generating branches, actively prune speculative "we might need this later" directions — include only branches that directly address stated problem. Flag any branch requiring features or scale not mentioned in clarifying questions as "speculative" in its **What it trades away** line.

Write **Opening framing** paragraph (2–3 sentences, saved and printed with the seeding branches per §Tree summary format): skill's initial read on problem space — core tension, which branch(es) most promising and why, one thing it's uncertain about. Not recommendation to converge — divergence still goal — but honest perspective to spark reaction.

Reaction question and its (a)–(d) handling (1–3 focus branches via free text, others stay `💭` open): pre-seeding exchange step 4 above.

After user selects initial focus, write sidecar immediately with all branch details populated — set `core_idea`, `tension`, and `trades_away` on every branch node before first tree operation begins. Do not wait for first operation to write branch content into sidecar.

### Tree operations loop

After seeding, enter operations loop. Each iteration:

1. Build current **tree summary** (see format below) — stage it for saving and printing together with Step 2's **Skill's moment**, following §Tree summary format.

2. Write **Skill's moment** — 2–3 sentences of skill's current read: which open branches look most interesting and why, what closed branches revealed about problem, and what skill would explore next if it had a vote. Make specific to current tree state (refer to actual branch names by their labels). Include it in the saved tree-summary block, printed once immediately before Step 3's question per §Tree summary format, so the user can react before choosing an operation.

3. Call `AskUserQuestion` with **four operation-category** options (AQQ cap is 4 per call — pick a category here; if the category needs a specific operation, ask one follow-up AQQ enumerating the operations within it):

   - (a) **per-branch operation** — deepen, reject, accept, or merge a branch (follow-up AQQ enumerates the four per-branch operations and asks which branch)
   - (b) **tree-level operation** — add a new top-level branch, or reopen a closed one (follow-up AQQ enumerates the two tree-level operations)
   - (c) **back to idea stacking** — free-form exchange, then return here (no follow-up needed)
   - (d) **ready** — save tree and proceed to Step 4

   When (a) is picked, the follow-up AQQ (still capped at 4 options) lists:

   - a) deepen [branch name] — add sub-directions
   - b) reject [branch name] — close with a reason
   - c) accept [branch name] — mark as the chosen direction
   - d) merge [branch name] + [branch name] — combine into one

   When (b) is picked, the follow-up AQQ lists:

   - a) add a new top-level branch — explore a fresh angle
   - b) reopen [branch name] — revisit a closed branch

   For per-branch operations that need a branch name, ask the user for the branch number/name in the follow-up AQQ's free-text reply rather than enumerating each branch as a separate option (keeps every AQQ ≤ 4).

4. **Write viewer state** (after any operation except Ready; skip entirely if `$SIDECAR` is empty — viewer opt-out): overwrite `$SIDECAR` with current full tree state using Write tool; set `ui.active_node_id` to just-operated node's `id`; update `updated_at` to current ISO timestamp; update `session.title` to current brainstorm title. All branch objects in JSON — regardless of status (open, rejected, merged, resolved) — must retain `core_idea`, `tension`, and `trades_away` fields; these are set at seeding time and must not be dropped when branch status changes. On write failure: log `> Viewer write failed: <reason>` inline and continue; on next successful write, set `ui.last_error: "<reason>"`.

**Operations**:

- **Deepen**: generate 2–3 sub-branches under named branch. Sub-branches use same format as top-level branches. Ask which one(s) to focus on. After executing, write 1–2 sentences reacting to what deepening this branch opens up — what new tensions or opportunities sub-branches reveal.
- **Reject**: mark named branch as ⛔ (rejected) with user's reason shown after `—`. Add one-line entry to pruning log. Ask if reason captures it correctly before proceeding. After executing, write 1–2 sentences reacting to what rejecting this branch reveals — what it tells us about where exploration is headed.
- **Accept**: mark named branch as ✅ (resolved) with note explaining why chosen as direction. Do NOT add to pruning log (accepted, not pruned). After executing, write 1–2 sentences on what this choice commits to — what it confirms and implicitly rules out.
- **Merge**: synthesise two named branches into single hybrid branch; present merged description; mark originals as 🔗 with `[merged -> <number>: <new-branch-name>]` immediately in tree summary shown after merge, and in all subsequent tree summaries. When writing merged branch state to sidecar, use field name `merged_into_id` with value equal to target branch's `id` field (e.g. `"b6"`), not a label string. After executing, write 1–2 sentences on what merge suggests about where idea is heading — what synthesis makes clearer or harder.
- **Add**: generate 1–2 fresh top-level branches with directions not yet represented in tree. After executing, write 1–2 sentences on why new angle matters — what gap it fills or challenges in existing branches.
- **Reopen**: change ⛔ (rejected) or ✅ (resolved) back to 💭 (open) on named branch; note re-opening reason. After executing, write 1–2 sentences on what reopening this branch might change — what it puts back on the table.
- **Idea stacking**: pause tree operations and enter brief free-form exchange — same format as pre-seeding exchange (2–3 rounds max). Useful when exploration feels stuck or a new angle just surfaced but isn't fully formed yet. After exchange, return to tree operations loop with any new angles incorporated as branches or sub-branches. Does NOT consume operation slot — counter unchanged.
- **Ready**: exit loop, proceed to Step 4.

### Tree summary format

Every `AskUserQuestion` that follows a tree summary: Write the full summary to `.reports/brainstorm/<ts>/<slug>-tree.md` first (slug per Step 3 entry), replacing the previous round's copy; it is printed once, rendered as normal Markdown, as the last reply text before the question call. Include the current **Skill's moment** in that saved and printed block when present. For the pre-seeding reaction question, use the opening hypothesis, **Opening framing** and numbered branches in Seeding-the-tree format instead, saved first to `.reports/brainstorm/<ts>/<slug>-branches.md`. The question text still carries the headline, branch names/numbers needed for the choice, status counts and `→ <file path>` as a fallback if pre-call text is hidden.

**Question text rule**: Keep the question text to at most 6 plain lines (target 600 characters, hard cap 1,500), with no table, no pipe layout and no code fence. Options carry labels and one-line action descriptions, no `preview`; place the recommended option second without changing labels or answer mapping.

Tree rendering in the reply:

```text
Tree: <title>
├─ ▶️ Branch 1: <name>
│  ├─ 💭 1.1: <name>
│  └─ ⛔ 1.2: <name> — <reason>
├─ 💭 Branch 2: <name>
│  ├─ ▶️ 2.1: <name>
│  │  ├─ 💭 2.1.1: <name>
│  │  └─ ⛔ 2.1.2: <name> — <reason>
│  └─ ⛔ 2.2: <name> — <reason>
├─ ✅ Branch 3: <name> — <reason chosen>
└─ 🔗 Branch 4: <name> [merged -> <number>: <new-branch-name>]
Open: N · Rejected: N · Resolved: N · Merged: N
Legend: ▶️ active focus · 💭 open · ⛔ rejected · ✅ resolved/accepted · 🔗 merged
```

Use `├─`, `│  ├─`, `└─` for tree rendering. Show sub-branches indented one level per depth. Sub-branches use hierarchical dot notation: branch 2 splits into 2.1, 2.2, …; those split further into 2.1.1, 2.1.2, … Prefix each branch with status emoji: ▶️ for branch currently operated on (most recently deepened, or selected as initial focus during seeding), 💭 for all other open branches, ⛔ for rejected branches (show reason after `—`), ✅ for resolved/accepted branches (show reason after `—`), 🔗 for merged branches (show merge target as `[merged -> <number>: <new-branch-name>]`). Legend line always last.

### Loop bounds

- Maximum **10 operations** (5 in `--tight` mode, 15 in `--deep` mode) (round = one operation; idea stacking does not count)
- After limit: Write the current tree summary to `.reports/brainstorm/<ts>/<slug>-tree.md` first; it is printed once, rendered as normal Markdown, as the last reply text before `AskUserQuestion`, whose question text carries the tree headline, status counts and `→ .reports/brainstorm/<ts>/<slug>-tree.md`. Apply §Tree summary format — Question text rule. Choices: a) Save tree as-is ★ recommended / b) Do 2 more operations then save.
- **Gate**: do not proceed to Step 4 until user selects "Ready" or max reached with at least 2 rejected branches (1 in `--tight`, 3 in `--deep`); selecting "Save tree as-is" at the operation limit overrides the minimum rejected-branch count and proceeds directly to Step 4. Resolved/accepted branches do not count toward this minimum (they are the goal, not waste); if fewer than required rejected branches exist, prompt: "The tree has few rejected branches — consider rejecting 1–2 that are clearly not the right direction before saving."

## Step 4: Save tree

Assemble tree state and write to `.plans/blueprint/YYYY-MM-DD-<slug>.md` using Write tool (creates directory if absent). Reuse the slug derived at Step 3 entry. If file already exists at target path (e.g., same day, same slug after restart), append counter suffix (`-2`, `-3`, etc.) rather than overwriting.

```markdown
# <title>

**Date**: YYYY-MM-DD
**Status**: tree

## Root idea

[The original user input and the refined problem understanding built up during Step 2 — 2–3 sentences.]

## Branches

[For each branch in the tree, using this structure:]

### Branch N: <name> [open | rejected — <reason> | resolved — <reason> | merged into <name>]

**Core idea**: ...
**Tension it resolves**: ...
**What it trades away**: ...

[Sub-branches nested as H4 headings if present:]

#### N.1: <sub-branch name> [open | rejected — <reason> | resolved — <reason>]

**Core idea**: ...

[Deeper splits nest as H5 headings, e.g. `##### N.1.1: <name>`]

## Pruning log

- Branch N rejected: <reason>
- Sub-branch N.1 rejected: <reason>
[One bullet per rejected or merged branch (NOT resolved/accepted), in the order they were closed.]

## Resolved branches

- Branch N accepted: <reason/decision note>
[One bullet per ✓ resolved branch.]

## Open threads

[Unanswered questions, untested combinations, and constraints that surfaced during Step 3. Each thread is a one-line bullet.]
```

Record the path just written so later steps identify this session's tree by identity, not by recency. Substitute the real path into `TREE_FILE` and this run's Step 3 slug into `RUN_SLUG` before running — the guards abort if a required placeholder survives. If the report-directory sentinel is missing or empty, recover it only when exactly one `.reports/brainstorm/<ts>/` directory holds this run's `<slug>-branches.md`; rewrite the sentinel with that directory and continue. Otherwise block with the recovery explanation below:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
TREE_FILE="<tree-file-path>"
case "$TREE_FILE" in *'<'*'>'*|"") printf "! BLOCKED — tree file path not substituted\n"; exit 1;; esac
[ -f "$TREE_FILE" ] || { printf "! BLOCKED — %s does not exist; Step 4 Write did not land\n" "$TREE_FILE"; exit 1; }
echo "$TREE_FILE" > "${TMPDIR:-/tmp}/brainstorm-state-tree-file-${CSID}"
IFS= read -r _TREE_FILE < "${TMPDIR:-/tmp}/brainstorm-state-tree-file-${CSID}" 2>/dev/null || _TREE_FILE=""
IFS= read -r _SIDECAR < "${TMPDIR:-/tmp}/brainstorm-state-sidecar-${CSID}" 2>/dev/null || _SIDECAR=""
IFS= read -r _REPORT_DIR < "${TMPDIR:-/tmp}/brainstorm-state-report-dir-${CSID}" 2>/dev/null || _REPORT_DIR=""
if [ -z "$_REPORT_DIR" ]; then
  RUN_SLUG="<run-slug>"
  case "$RUN_SLUG" in *'<'*'>'*|""|*/*) printf "! BLOCKED — run slug not substituted for report-directory recovery\n"; exit 1;; esac
  _MATCH_COUNT=0
  for _BRANCHES in .reports/brainstorm/*/"${RUN_SLUG}-branches.md"; do
    [ -f "$_BRANCHES" ] || continue
    _MATCH_COUNT=$((_MATCH_COUNT + 1))
    _REPORT_DIR="${_BRANCHES%/*}"
  done
  [ "$_MATCH_COUNT" -eq 1 ] || { printf "! BLOCKED — report directory sentinel missing or empty; recovery requires exactly one directory holding this run's %s-branches.md, found %s\n" "$RUN_SLUG" "$_MATCH_COUNT"; exit 1; }
  echo "$_REPORT_DIR" > "${TMPDIR:-/tmp}/brainstorm-state-report-dir-${CSID}"
  printf 'Recovered report directory: %s\n' "$_REPORT_DIR"
fi
_PRESERVE="tree-file=$_TREE_FILE, report-dir=$_REPORT_DIR"
[ -n "$_SIDECAR" ] && _PRESERVE="$_PRESERVE, sidecar=$_SIDECAR"
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --keep-sentinel brainstorm-state-keep-items "foundry:brainstorm" "tree-review (after tree saved to disk)" "$_REPORT_DIR" "$_PRESERVE" "challenger tree review (Step 5) → approval gate (Step 6)"  # timeout: 5000
TS=$(date -u +%Y-%m-%dT%H-%M-%SZ)
mkdir -p ".temp/brainstorm/$TS"
OUTPUT_PATH=".temp/brainstorm/$TS/tree-review.md"
echo "TS=$TS OUTPUT_PATH=$OUTPUT_PATH"  # shell vars die at block end; the Step 5 prompt, watch row and agent_watch call take these printed values
```

**Gate**: do not proceed to Step 5 until file written, path confirmed, and contract refreshed (all three enforced in the block above — `exit 1` on either guard blocks the contract write too).

**Sidecar finalise** (skip if `$SIDECAR` is empty — viewer opt-out): using Write tool, write full current JSON content (same as `$SIDECAR`) with `session_status: "complete"` to `.plans/blueprint/<final-slug>.json` (same slug as `.md` file, `.json` extension). Then also overwrite `$SIDECAR` with `session_status: "complete"`. Do NOT move or rename `$SIDECAR` — open browser tabs keep polling its original live path.

## Step 5: Tree review

The output path was pre-computed and printed (`TS=… OUTPUT_PATH=…`) by the Step 4 block above; the prompt, watch row and agent_watch call below take those printed values.

Spawn **foundry:challenger** (`subagent_type="foundry:challenger"`, `name="review-tree"`, `description="Brainstorm tree review"`) with tree-focused prompt — not `foundry:curator`, whose SKIP excludes non-agent markdown and would pass a tree vacuously. Substitute the printed `OUTPUT_PATH` value for `<output-path>` template slot and the actual tree file path (as recorded in Step 4) for `<tree-file>` before passing prompt — do NOT pass literal `$OUTPUT_PATH` variable name or the bare `<output-path>` / `<tree-file>` placeholder strings in the prompt string. Example substitutions: `<output-path>` → `.temp/brainstorm/2026-05-20T10-30-00Z/tree-review.md`; `<tree-file>` → `.plans/blueprint/2026-05-20-my-idea.md`:

```markdown
Read <tree-file>. Adversarial review of tree quality only — pass --no-codex (no git diff to cross-check), do NOT audit `.claude/` config files — scope is the brainstorm tree only:
- Root idea: is the original problem clearly stated in the "Root idea" section?
- Branch depth: do open branches have enough detail (not just a name)?
- Closure quality: are closure reasons substantive (not just "not chosen" or "skipped")?
- Coverage: are there obvious high-level directions completely missing from the tree?
- Open threads: are there unresolved questions worth capturing?
Write your full findings to <output-path> using the Write tool, one numbered finding per gap, each with its required change.
Return ONLY a compact JSON envelope: {"status":"done","findings":N,"severity":{"critical":N,"high":N,"medium":N,"low":N},"file":"<path>","confidence":0.N,"summary":"<one-line>"}
```

**Health monitoring** (`_shared/agent-spawn-protocol.md` §Deadlines): in the spawn response Write `.temp/brainstorm/<TS>/agent-watch-review.tsv` = `challenger\t<OUTPUT_PATH>\t900`, end the turn — never `ScheduleWakeup`, `ListAgents`, `Monitor`, a filler call, a "waiting" line, or a sleep. On its notification run `python -I "${CLAUDE_PLUGIN_ROOT}/bin/agent_watch.py" --state-dir ".temp/brainstorm/<TS>"` once (substitute `<TS>`). Row not `done` → ⏱ `timed_out` now: surface any partial output already in `$OUTPUT_PATH` with ⏱ and continue to Step 6 with incomplete review noted. A ⏱ never skips the Step 6 gate.

If `findings > 0`: add missing details, improve closure reasons, or add open threads as needed — loop back to Step 5 (max 2 revision cycles per Step 6 approval cycle; counter resets each time Step 3 re-entry is triggered from Step 6 option b). After 2 cycles with remaining findings, surface unresolved issues to user and proceed to Step 6 anyway.

**Gate**: do not proceed to Step 6 until `findings == 0` or 2 revision cycles exhausted.

## Step 6: Present and gate

Write the compact tree summary (same format as Step 3) to `.reports/brainstorm/<ts>/<slug>-tree.md` first, naming the saved tree file; it is printed once, rendered as normal Markdown, as the last reply text before the question call. The question text carries the tree headline, status counts and `→ <tree file path>`. Apply §Tree summary format — Question text rule. Then call `AskUserQuestion` tool — do NOT write options as plain text first. Map options directly into tool call arguments:

- question: "How does the exploration tree look?"
- (a) label: `Tree looks good — ready to distill` — description: proceed to distillation (★ recommended)
- (b) label: `Needs more exploration` — description: describe what to add or close; loop back to Step 3
- (c) label: `Start over` — description: back to clarifying questions

**Gate**: do not exit until user approves.

On (b): return to Step 3 with existing tree state — add requested branches or close specified ones, then loop back to Step 5. Use a re-entry cap scaled to the active mode's base operation budget (~30%, rounded to nearest whole operation, minimum 1): **2** additional operations in `--tight` (5-op base), **3** in default (10-op base), **5** in `--deep` (15-op base) — not a fresh full budget reset; cap resets only at start of Step 3, not on re-entry. On (c): loop back to Step 2. (Max 3 approval cycles as guideline — track in context; if 3 cycles pass without convergence, surface unresolved concerns to user.)

On approval, suggest: `/foundry:brainstorm breakdown .plans/blueprint/<file>` to distill tree into spec.

```bash
rm -f .temp/state/skill-contract.md  # clear contract — skill complete (compaction-contract.md §Lifecycle)  # timeout: 5000
```

> Tree file is durable record of exploration. Share with teammates or use as context for future `/foundry:brainstorm` sessions on related ideas.

When finished, stop the viewer server if you started it; its directory under `.temp/` expires with normal artifact cleanup.

## Mode: Breakdown

**Trigger**: `$ARGUMENTS` starts with `breakdown ` followed by a tree-or-spec file path. Skips Steps 1–6 entirely.

Resolve the modes dir, then read and execute `breakdown.md` — it carries distillation mode (Steps D1–D4) and action plan mode (Steps B1–B3):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/load_mode.py" brainstorm modes breakdown.md  # timeout: 5000
```

> loads: modes/breakdown.md Execute the mode loaded above matching the file's `**Status**:` field (`tree` → distillation; `draft` → action plan).

</workflow>

<notes>

- **No code at any point** — skill produces tree documents and specs only; implementation out of scope
- **`disable-model-invocation: true`** — slash-only entry; skill requires literal $ARGUMENTS (idea text or `breakdown <file>` path); auto-dispatch from other skills would receive no arguments and fail
- **foundry:challenger scope in Step 5** — spawn prompt must constrain scope to tree quality explicitly; do not let it audit `.claude/` config files. Not `foundry:curator`: its SKIP covers non-agent/skill markdown, so `findings == 0` would pass the tree vacuously
- **.plans/blueprint/ directory** — created if absent; filenames use `YYYY-MM-DD-<kebab-slug>.md` format; tree files use base slug; spec files append `-spec` to slug to avoid collision
- **Status field**: tree documents use `Status: tree`; spec documents use `Status: draft`; breakdown auto-detects which path to take
- **Breakdown heading convention**: distillation mode uses D-prefix steps (D1–D4); action plan mode uses B-prefix steps (B1–B3)
- **Exploration notes in spec**: Section 6 derived from tree's Pruning log — intentional context for future readers; do not remove in the Step 5 tree review
- **Interaction budget**: idea mode — worst case: 10 (`--tight`) / 20 (default) / 30 (`--deep`) (pre-seeding+branch selection merged to 1 call, saves ~1; Step-2 hybrid pacing batches the first 3 orientation questions into 1 call, saving 2 more); breakdown distillation — max 5 calls (D2, question 1 alone and dependent questions sequenced) + 1 call (D3 full-spec approval), excluding revisions; typical sessions use ~6–12 total AskUserQuestion calls across both. <!-- Branch-path audit: confirm no single branch through the workflow asks more than 4 AskUserQuestion calls in one response — communication.md 4-question-per-call cap is per invocation, not per branch; multiple sequential AskUserQuestion calls in one branch path are permitted but should be reviewed for batching opportunities. -->
- **Flag modes**: `--tight` / `--deep` scale question and operation caps (5/15 vs default 10); `--type` enables type-aware scan and question framing in Steps 1–2; flags apply to idea mode only, ignored in breakdown
- **Follow-up**: after spec approval in distillation mode → if targeting `.claude/` config: `/foundry:manage update <name> <spec-file>`; for application or mixed changes: `/foundry:brainstorm breakdown .plans/blueprint/<spec-file>` for action plan
- **Rejected vs resolved distinction**: ⛔ marks branches dismissed as wrong direction; ✅ marks branch explicitly chosen as direction. Resolved branches don't count toward minimum-rejected-branches gate — they're the goal. Pruning log captures rejected only; resolved branches go in separate "Resolved branches" section.
- **Idea stacking vs pre-seeding exchange**: both are free-form tennis rallies but serve different purposes — pre-seeding runs once before branches exist to seed directions; idea stacking can be invoked at any point during tree ops when exploration feels stuck or a half-formed thought needs batting around before committing to a branch. Neither consumes an operation slot.
- **Confidence block**: idea mode is a conversational session producing a file (not an inline report) — Confidence block requirement from CLAUDE.md output standards applies to analysis responses only; omitted by design for Steps 1–6. foundry:challenger spawn in Step 5 returns its own Confidence block, surfaced in review but not re-emitted to user.

</notes>
