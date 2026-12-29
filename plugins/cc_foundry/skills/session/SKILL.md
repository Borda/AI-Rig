---
name: session
description: 'Session state that outlives a context reset — `dump` sweeps the live conversation and writes a compact handover doc (goal, decisions + why, lessons, standing instructions, files-touched table, outstanding items, next step), then prints `/clear`; the `session-restore.js` SessionStart hook re-injects it automatically. `status`, the default when no mode is given, prints a plain-English readout (purpose, accomplished, discovered, pending, safe to close) with TaskList-only task tracking and no file writes; `park` stashes a diverging idea mid-session without derailing; `sweep` audits the conversation for unlanded work. TRIGGER when, by mode: `status` (no args) for "what is this session about", "what did we accomplish", "what is still pending", "anything unfinished before I close", "safe to close this session"; `dump` for "dump the session", "handover before clear", "save state before clearing", "carry this over", "I want to clear but keep the plan"; `park` for "park this for later"; `sweep` for "what did we defer", "audit what never landed"; `list` for "what is parked", "show parked items". Run `sweep` only when the user asks to audit or park unlanded ideas. SKIP: surviving auto-compact (that is the skill contract in `.temp/state/skill-contract.md` per `compaction.md`, written by the running skill); reviving a *finished* conversation (Claude Code native `/resume`).'
argument-hint: '[status] | dump [name] | recall [name] | list | park <idea> | sweep | drop <item>'
allowed-tools: Read, Write, Bash, TaskList, TaskUpdate, AskUserQuestion
effort: low
---

<objective>

Carry the *durable* part of a session across `/clear`, hold open loops until they land, answer where the session stands (`status`). `dump` composes a small handover doc from the live conversation, writes it to `session/<slug>.md` in the checkout's state store, ends by printing `/clear`. The `session-restore.js` hook (SessionStart, matcher `clear`) injects that doc into the fresh session, so restore is free. Implementation detail — diffs, tool output, exploration transcript, abandoned approaches — dropped on purpose; only the decision that settled an approach survives.

Runs **inline, never `context: fork`**. Conversation history *is* the authoritative source for what changed, what was decided, what never landed; a forked run would see none of it.

NOT for: auto-compact survival (`compaction.md` skill contract); reviving a finished conversation (native `/resume`). Boundary table in the notes section below.

</objective>

<inputs>

- **$ARGUMENTS**: optional; empty runs `status`. Seven modes:
  - `status` — plain-English readout for the user: purpose, accomplished, discovered, still pending, safe to close. Writes no file.
  - `dump [name]` — sweep, compose and write handover doc, set `LATEST` pointer, print `/clear` next step. `name` optional; unnamed dumps derive a slug from branch + UTC timestamp.
  - `recall [name]` — print a stored handover into context, mark it consumed. Named, or `LATEST` when omitted. Manual path for dumps the hook skips.
  - `list` — table of stored handovers (slug, age, consumed) plus open parked items.
  - `park <idea>` — append one open-loop item to store entry `session/PARKED.md`. No dump needed; works any time.
  - `sweep` — read conversation for unlanded ideas, unanswered questions, pending tasks; report them, offer to park.
  - `drop <item>` — fuzzy-match a parked item, remove it, log the closure.

</inputs>

<constants>

- The store lives under the user's Claude config home, keyed by the checkout path. Moving or renaming the checkout starts with an empty store. Any older `.claude/state/session` in the checkout is ignored and left in place.
- Item store `session/PARKED.md` holds one bullet per open item, survives every dump and is never auto-deleted.
- Pointer `session/LATEST` holds the most recent unconsumed dump slug as plain text. Blank or missing = nothing pending.
- Closure log `session/dropped.jsonl` holds one JSON line per `drop`.
- Doc size cap: ~1.5K tokens (~75 lines). Compress prose, never drop a decision.
- Hook auto-restore window: unconsumed **and** `created` within 30 min. Outside it, `recall` is the manual path.
- Automatic restore has an 8,000 UTF-16 unit limit including framing. If needed, keep bounded excerpts of `## Goal` and `## Next step`, fit the files table in remaining space and signal omissions with a `→ /foundry:session recall <slug>` pointer. Named recall retrieves the stored body intact even after consumption.
- Stale threshold: 14 days (`⚠ stale` prefix when listing) — applies to handover docs **and** parked items
- Delete threshold: 30 days — consumed handover docs only, swept during `list`. **Unconsumed handovers and parked items never auto-deleted**; only `drop` removes a parked item.
- Files-table row cap: 25 (over that, group by directory, state elided count)

</constants>

<workflow>

Use `session_store.py` with store names such as `session/PARKED.md`. For a write, use the Write tool at the indicated `.temp/state/session-stage-<name>` path in the current checkout, then run its helper block. A successful write consumes its staged file. For `get`, exit 1 without a diagnostic means the entry is absent. Report helper diagnostics and stop the affected operation.

**Task hygiene** — Resolve `MODE` (Step 0) first, then call `TaskList`. In `status` and `sweep`, including `park` with an empty payload (it runs sweep), `TaskList` is read-only from dispatch through final output. This exception covers session-start hygiene and in-session task tracking. Use `TaskList` only, and never call `TaskUpdate` or `TaskCreate` for triage, workflow steps, pivots, or final completion. Report a task that looks done or orphaned with the suggested action (mark completed, delete). <!-- policy-sibling: plugins/cc_foundry/CLAUDE.src.md (§Session-start hygiene read-only exception), plugins/cc_foundry/skills/session/SKILL.md (Task hygiene) -->

If task tools are deferred, load only `TaskList` for the read-only modes. In other modes, load task tools before first use with `ToolSearch(query="select:TaskList,TaskCreate,TaskUpdate,TaskGet", max_results=4)`. Triage each task `TaskList` returns: `completed` if work clearly done, `deleted` if orphaned, keep `in_progress` only if genuinely continuing. Each task write rides with the next substantive tool call, with the existing exception for `TaskUpdate(completed)` immediately before a long output block (`rules/task-lifecycle.md`).

## Step 0: Validate and dispatch mode

Extract first word of `$ARGUMENTS` as `MODE`.

If `MODE` is empty or matches:

- empty, `status` (aliases: `summary`, `recap`) → **Mode: status**
- `dump` (alias: `save`) → **Mode: dump**
- `recall` (aliases: `restore`, `load`) → **Mode: recall**
- `list` → **Mode: list**
- `park` → **Mode: park**
- `sweep` → **Mode: sweep**
- `drop` (alias: `archive`) → **Mode: drop**

**Unsupported flag check** — after extracting mode token, scan the tokens after it for `--<token>` patterns — except in `park` and `drop`, whose whole remainder is free-text payload (an idea or item may itself contain `--`), never flags. Found: invoke `AskUserQuestion` with question text `` ! Unknown flag(s): `--<token>`. Supported modes: status, dump, recall, list, park, sweep, drop. `` — (a) **Abort** (stop, re-invoke correctly) · (b) **Continue ignoring** (skip unknown flags, proceed with recognized mode).

Otherwise (unrecognized, misspelled): rank the seven modes, aliases counting as spellings of their mode, by spelling closeness to `MODE`: shared leading letters first, then fewest letters added, dropped, swapped or changed (`lst` → `list`, `recll` → `recall`, `sttus` → `status`, `prak` → `park`). Invoke `AskUserQuestion` with the question "Which session mode did you want?" and exactly four options:

- (a) the second-closest mode
- (b) the closest mode — recommended; `status` when no mode is close
- (c) the third-closest mode
- (d) **Abort** — stop and re-invoke correctly

Each mode option's label is the mode name and its description is that mode's one-line effect from the inputs list. The chosen mode takes the rest of `$ARGUMENTS` as its argument.

## Step 1 / Mode: dump

### Substep 1a: Derive slug and timestamp

One read-only bundle gathers everything `dump` reads before composing:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
git branch --show-current 2>/dev/null; date -u +%Y-%m-%dT%H:%M:%SZ; date -u +%Y-%m-%dT%H-%M-%SZ; echo "--- file evidence (Substep 1c) ---"; git diff --stat HEAD 2>/dev/null; echo "--- candidate commits (last 8 hours) ---"; git log --name-only --pretty=format:'%h %s' --since="8 hours ago" 2>/dev/null | head -60; echo "--- artifact dirs (Substep 1d) ---"; find .temp .reports .experiments .developments -maxdepth 2 -type d -mtime -1 2>/dev/null | head -20
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
printf 'CSID=%s\n' "$CSID"
echo "--- parked items (Substep 1b) ---"; python -I "$PLUGIN_ROOT/bin/session_store.py" get session/PARKED.md || true
echo "--- store path (Substeps 1c, 1g) ---"; python -I "$PLUGIN_ROOT/bin/session_store.py" path || true
echo "--- LATEST pointer (Substep 1f) ---"; python -I "$PLUGIN_ROOT/bin/session_store.py" get session/LATEST || true
echo "--- stored handovers (Substep 1f) ---"; python -I "$PLUGIN_ROOT/bin/session_store.py" list session/ || true  # timeout: 15000
```

> git parses the relative date itself — no BSD/GNU `date` flag split needed.

This one call also gathers the Substep 1c file evidence, the Substep 1d artifact listing, the parked items, the store path, the pointer content and the stored handover names (read-only, independent of the slug). An absent parked or pointer entry prints nothing; a helper diagnostic on stderr stops the dump. First three lines out: branch, ISO `created` stamp, then the filesystem-safe stamp. For a slug, lowercase the supplied `<name>` and replace non-ASCII-alphanumerics with `-`. Without a name, normalize the branch the same way, using `detached` for detached HEAD, and append `-<filesystem-safe stamp>`. Trim leading hyphens and shorten the name or branch as needed for a maximum of 64 characters, keeping the timestamp intact. Slugs must match `[a-z0-9][a-z0-9-]{0,63}`. Reject a name containing `/` or `..`, one that produces no valid slug, or one that normalizes to `latest`, `parked` or `dropped`. Re-ask via `AskUserQuestion`.

### Substep 1b: Sweep for unlanded work

Run **Step 5 / Mode: sweep** detection only — collect its rows; skip its `unlanded.md` Write, its `AskUserQuestion` and any parking (the doc's `## Outstanding` carries the items). `dump` takes the parked items from the `--- parked items ---` section of the Substep 1a bundle, with no separate read. Union becomes doc's `## Outstanding` section. Nothing found and no parked items: omit section. The block below is the standalone parked-items read that `park` and `status` use. It prints `CSID=`, then the SHA-256 digest of the stored text, then the text; an absent entry prints only `CSID=`.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
printf 'CSID=%s\n' "$CSID"
python -I "$PLUGIN_ROOT/bin/session_store.py" get session/PARKED.md --with-sha256  # timeout: 5000
```

### Substep 1c: Gather file evidence

Evidence comes from the Substep 1a call: `git diff --stat HEAD`, then candidate commits under the `--- candidate commits (last 8 hours) ---` marker. The eight-hour window does not establish session start; conversation evidence decides whether each commit belongs to this session.

**Sourcing precedence for files table** — union of four sources, in this order:

1. **Conversation history — authoritative.** Every `Edit`/`Write` of this session is visible to this skill; that's the touched-file list, and the only source that also knows *what* each change was (`Change`) and whether it landed (`State`).
2. `git diff --stat HEAD` → `Ref` column (`+N/-M`). A file with no diff entry and no commit is `Ref: uncommitted-new`, or dropped when it was temp scratch.
3. `git log --name-only --since=…` → candidate committed files no longer appearing in `git diff HEAD`; include only when conversation evidence confirms they belong to this session.
4. `session-context.md` in the checkout's state store → `## Files Modified This Session` — **fallback only**. `task-log.js` writes that section from its PreCompact branch, so only a compaction produces it: typed `/compact`, or auto-compaction (`autoCompactEnabled`, `autoCompactWindow`, `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`); a session dumping before any compaction has no such section, or a stale one from a prior session. When sources 1–3 come up empty, Read `session-context.md` directly inside the directory printed under `--- store path ---` in the Substep 1a bundle, if present.

**Column rules**: `Change` ≤6 words, what changed, never why (why belongs in `## Decisions`). `State` ∈ `done` / `wip` / `needs-test` / `reverted`. Cap 25 rows — over that, group by directory, state elided count explicitly, never silently truncate (`quality-gates.md`). Scratchpad and `.temp/` paths are never rows; belong in `## Artifacts`.

### Substep 1d: Gather artifacts and open tasks

Artifact dirs come from the Substep 1a call (`--- artifact dirs (Substep 1d) ---` marker).

Call `TaskList` for tasks still `in_progress` or `pending` — they feed `## Next step` and `## Outstanding`, not a section of their own.

### Substep 1e: Compose the doc

Fill this template. Omit any section with nothing real in it — an empty heading is noise next session pays for.

```markdown
---
slug: <slug>
created: <ISO8601-UTC>
consumed: false
branch: <git branch>
---

## Goal
[goal or plan]

## Decisions
- [decision] — why: [reason]

## Lessons / corrections
- [correction received] — rule going forward: [rule]

## Standing instructions
- [standing directive]

## Files touched

| File | Change | State | Ref |
| --- | --- | --- | --- |
| `path/to/a.py` | added retry guard | done | +42/-3 |
| `path/to/b.md` | README sync | wip | +8/-0 |

## Outstanding
- **[slug]** — [summary]. Why: [reason]. Next: [next action].

## Artifacts

| Path | Kind | Note |
| --- | --- | --- |
| `.reports/<skill>/<ts>/report.md` | report | consolidated findings |
| `.temp/<skill>/<ts>/` | run-dir | agent handover files |

## Next step
[next action]

## Dropped deliberately
implementation detail, tool output, exploration transcript
```

> Section rules:
>
> - Keep `## Goal` to 1–3 lines.
> - Under `## Standing instructions`, include only programmatic-level directives that must keep applying.
> - Each `## Outstanding` item has a one-line summary, a one-sentence reason, and the next ask or action.
> - Keep `## Next step` to one concrete action.

**Written in ultra-caveman tier** (`plugins/CLAUDE.md` §Writing Style) — this doc is re-injected into a fresh context on every restore, so every word is a recurring cost. Explicit exclusions: no diffs, no code bodies, no command output, no per-file reasoning, no history of abandoned approaches — only the decision that settled them.

### Substep 1f: Write the doc and the pointer

The `LATEST` pointer is read before it is replaced: the `--- LATEST pointer ---` section of the Substep 1a bundle holds its current value (the Substep 2a block is the standalone read). Use the `CSID=` value printed in Substep 1a and the validated slug to stage the composed doc with Write at `.temp/state/session-stage-<CSID>.<slug>.md`. The block stages the pointer itself as `.temp/state/session-stage-LATEST-<CSID>.<slug>`, a per-session, per-slug name, so a dump running beside this one never publishes another handover's slug. Stage relative to the checkout root. Prepend the validated `SLUG` assignment to each Bash call and run this create-only block. It lists the store again right before the write, because another session can take the slug while the doc is composed; the `--- stored handovers ---` names from Substep 1a are older and never authorize a write. The pointer is stored only after the doc was stored:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
case "$SLUG" in *'<'*|*'>'*|""|*[!a-z0-9-]*) echo "! BLOCKED — slug not substituted or invalid"; exit 1;; esac
STORED=$(python -I "$PLUGIN_ROOT/bin/session_store.py" list session/) || exit $?
if printf '%s\n' "$STORED" | grep -qxF "session/$SLUG.md"; then
    IDENTITY=$(python -I "$PLUGIN_ROOT/bin/session_store.py" get "session/$SLUG.md" --identity) || exit $?
    echo "! EXISTS — session/$SLUG.md $IDENTITY; nothing written"; exit 1
fi
python -I "$PLUGIN_ROOT/bin/session_store.py" put "session/$SLUG.md" --create-only --from ".temp/state/session-stage-$CSID.$SLUG.md" || exit $?
CHECKOUT=$(python -I "$PLUGIN_ROOT/bin/session_store.py" checkout) || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CHECKOUT/.temp/state/session-stage-LATEST-$CSID.$SLUG" "$SLUG" || exit $?
python -I "$PLUGIN_ROOT/bin/session_store.py" put session/LATEST --from ".temp/state/session-stage-LATEST-$CSID.$SLUG"  # timeout: 15000
```

`! EXISTS`: a slug that already exists is overwritten only after `AskUserQuestion` confirms, with the slug, `created` stamp and SHA-256 from `! EXISTS` in the question text: (a) **Overwrite** that handover · (b) **Keep both** — save under the next free `-2`, `-3`, … suffix, recommended. On (b), shorten the base if needed to fit the 64-character limit, stage the document again with the new slug and rerun the create-only block. On (a), run this block with the slug and the `created` stamp the user approved. Prepend shell-quoted assignments for `SLUG`, `APPROVED` (stamp) and `APPROVED_SHA256` (full digest) from that question in the same call. Preserve any surrounding timestamp quotes as data, e.g. `APPROVED="'2026-01-01T00:00:00Z'"`. It replaces only that handover:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
case "$SLUG" in *'<'*|*'>'*|""|*[!a-z0-9-]*) echo "! BLOCKED — slug not substituted or invalid"; exit 1;; esac
case "$APPROVED" in ""|*'<'*|*'>'*) echo "! BLOCKED — approved created stamp missing"; exit 1;; esac
STORE=$(python -I "$PLUGIN_ROOT/bin/session_store.py" path) || exit $?
[ -n "$STORE" ] || exit 1
# Serialize approval checks and publication across sessions sharing this store, even from different checkouts.
LOCK="$STORE/session/.$SLUG.lock"
mkdir "$LOCK" || { echo "! BLOCKED — cannot lock handover; retry after verifying no writer is active"; exit 1; }
trap 'rmdir "$LOCK"' EXIT
python -I "$PLUGIN_ROOT/bin/session_store.py" put "session/$SLUG.md" --replace-created "$APPROVED" --replace-sha256 "$APPROVED_SHA256" --from ".temp/state/session-stage-$CSID.$SLUG.md" || exit $?
CHECKOUT=$(python -I "$PLUGIN_ROOT/bin/session_store.py" checkout) || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CHECKOUT/.temp/state/session-stage-LATEST-$CSID.$SLUG" "$SLUG" || exit $?
python -I "$PLUGIN_ROOT/bin/session_store.py" put session/LATEST --from ".temp/state/session-stage-LATEST-$CSID.$SLUG"  # timeout: 15000
```

`changed since approval`: the store moved on since the answer; rerun the create-only block.

The create-only block stores the handover with `put --create-only`, which publishes it only when no entry exists, so a session that took the slug since the list check is never replaced. The overwrite block uses `put --replace-created "$APPROVED" --replace-sha256 "$APPROVED_SHA256"` to check the approved stamp and exact document bytes again while holding the store mutation lock. A per-slug lock covers the overwrite check and publication. A busy lock never authorizes a retry with a changed identity. If interrupted, verify the writer has exited before clearing a leftover empty lock directory.

`PARKED.md` is **not** cleared by a dump — doc copies items, doesn't consume them. An item leaves only via `drop`.

### Substep 1g: Print the next step

Terminal only, short. Use the directory printed under `--- store path ---` in the Substep 1a bundle to confirm the stored file, with the files table row count.

```text
→ <store>/session/<slug>.md (N files, M decisions, K outstanding)
Next: clear the context. I cannot run it for you — Claude Code exposes no programmatic slash invocation, so the line below is yours to send. The SessionStart hook re-injects this doc automatically on the other side.

/clear
```

The literal `/clear` is the **last line of the reply** — nothing after it, so it's one copy away. This is the sole sanctioned `/clear` suggestion — `CLAUDE.md` §7 "Never suggest `/clear`" names `dump` as its one exception, because only the small handover doc is rebuilt. <!-- policy-sibling: plugins/cc_foundry/CLAUDE.src.md (§7 /clear exception), plugins/cc_foundry/skills/session/SKILL.md (Substep 1g) -->

End with a `## Confidence` block per `quality-gates.md` — score on: files table backed by conversation evidence (not guessed), decisions captured with their reasons, sweep run before composing, next step concrete enough to act on cold.

## Step 2 / Mode: recall

### Substep 2a: Resolve the target

For a named recall, use the slug from the argument, following the name rules in Substep 1a. For unnamed recall, use the slug returned by this block. Blank or missing pointer: print `No pending handover. → /foundry:session list`, stop.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/session_store.py" get session/LATEST  # timeout: 5000
```

Missing target file: print the miss, fall through to a `list` render so user sees what does exist.

### Substep 2b: Print it into context

Prepend the validated `SLUG` assignment to this block. Save its first `CSID=` line for staging. The remaining output is the document. Print its body verbatim, frontmatter stripped, under a one-line banner naming slug and age. **Terminal only — never route this to a file**: landing it in context *is* the mechanism, output-routing to `.temp/` would defeat it.

```bash
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
printf 'CSID=%s\n' "$CSID"
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/session_store.py" get "session/$SLUG.md"  # timeout: 5000
```

### Substep 2c: Mark consumed

1. Use the Write tool to stage the full doc at `.temp/state/session-stage-<CSID>.<slug>.md` using the `CSID=` line from Substep 2b, changing only `consumed: false` to `consumed: true` in the frontmatter, then prepend the validated `SLUG` assignment to this block.
2. Read `session/LATEST` with the Substep 2a block (reuse that read when the target was unnamed) and compare its content to the resolved slug. **Only when they match**, prepend the validated `SLUG` assignment to the pointer block below in the same shell call; it stages the empty pointer itself. The hook treats blank and missing alike. Preserve a pointer that names a different pending handover.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
python -I "$PLUGIN_ROOT/bin/session_store.py" put "session/$SLUG.md" --from ".temp/state/session-stage-$CSID.$SLUG.md"  # timeout: 5000
```

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
case "$SLUG" in *'<'*|*'>'*|""|*[!a-z0-9-]*) echo "! BLOCKED — slug not substituted or invalid"; exit 1;; esac
CHECKOUT=$(python -I "$PLUGIN_ROOT/bin/session_store.py" checkout) || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CHECKOUT/.temp/state/session-stage-LATEST-$CSID.$SLUG" || exit $?
python -I "$PLUGIN_ROOT/bin/session_store.py" put session/LATEST --from ".temp/state/session-stage-LATEST-$CSID.$SLUG"  # timeout: 5000
```

End with a `## Confidence` block per `quality-gates.md` — score on: target resolved unambiguously, doc printed intact, consumed marker written.

## Step 3 / Mode: list

### Substep 3a: Sweep expired handover docs (≥ 30 days)

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
set -o pipefail
_CR=$'\r'; _NL=$'\n'
CUTOFF=$(date -u -v-30d +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -d '30 days ago' +%Y-%m-%dT%H:%M:%SZ) || exit $?
python -I "$PLUGIN_ROOT/bin/session_store.py" list session/ | while IFS= read -r NAME; do
    NAME=${NAME%$_CR}
    [[ "$NAME" =~ ^session/[a-z0-9][a-z0-9-]{0,63}\.md$ ]] || continue
    DOC=$(python -I "$PLUGIN_ROOT/bin/session_store.py" get "$NAME" --with-sha256 | sed $'s/\r$//') || continue  # a CRLF doc would match no field below
    DIGEST=${DOC%%$_NL*}
    DOC=${DOC#*$_NL}
    # Only a closing delimiter can confirm that the fields belong to the header.
    FRONTMATTER=$(printf '%s\n' "$DOC" | awk '
        NR == 1 { in_header = ($0 == "---"); next }
        in_header && /^---$/ { printf "%s", header; in_header = 0 }
        in_header { header = header $0 ORS }
    ') || exit $?
    CREATED=$(printf '%s\n' "$FRONTMATTER" | awk '/^created:/ { count++; sub(/^created: */, ""); value=$0 } END { if (count == 1) print value }' | sed "s/^['\"]//; s/['\"]$//")
    CONSUMED=$(printf '%s\n' "$FRONTMATTER" | awk '/^consumed:/ { count++; sub(/^consumed: */, ""); value=$0 } END { if (count == 1) print value }') || exit $?
    BRANCH=$(printf '%s\n' "$FRONTMATTER" | sed -n 's/^branch: *//p' | head -1)
    if [ "$CONSUMED" = true ] && [[ "$CREATED" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] && [[ "$CREATED" < "$CUTOFF" ]]; then
        python -I "$PLUGIN_ROOT/bin/session_store.py" remove "$NAME" --if-sha256 "$DIGEST" || exit $?
        echo "expired: $NAME"
        continue
    fi
    printf 'handover|%s|%s|%s|%s\n' "${NAME#session/}" "$CREATED" "$CONSUMED" "$BRANCH"
done || exit $?
echo "--- parked items ---"; python -I "$PLUGIN_ROOT/bin/session_store.py" get session/PARKED.md || true  # timeout: 5000
```

> `PARKED.md` excluded by name — parked items have no TTL, only `drop` removes them. Unconsumed docs and duplicate `consumed` or `created` fields are kept. Strip surrounding quotes from `created` and require the ISO-8601 UTC shape before comparing; missing or malformed timestamps are kept, never guessed old. Normalized ISO-8601 UTC stamps compare correctly as strings. Each kept handover prints one `handover|<slug.md>|<created>|<consumed>|<branch>` row (the file's own frontmatter values, from the single read the sweep already made); the parked items follow under `--- parked items ---`.

Expiry removes only the version inspected. If the store reports `changed since inspection`, report the interruption and rerun list to inspect the replacement.

### Substep 3b: Render

Render from the rows and the parked text printed by Substep 3a — no per-handover reads, no second `list`. Age comes from `created` (a row whose `created` is not an ISO-8601 UTC stamp shows age `unknown`) because marking a doc consumed rewrites the file. Take each parked item's age from its `Raised:` date.

```markdown
## Session store — [date]

### Handovers

| Slug | Age | Branch | Consumed |
| --- | --- | --- | --- |
| `plan-x` | 12 min | main | no |
| `⚠ stale refactor-auth` | 16 d | feat/auth | yes |

### Parked ([open item count])

- **retry-backoff** — revisit exponential vs linear. Raised: 2026-08-10.
- ⚠ stale **split-ratio** — 80/20 vs 70/30 never settled. Raised: 2026-07-20.

→ /foundry:session recall <slug> to print a handover back into context
→ /foundry:session drop <item> to close a parked item
```

`⚠ stale` prefix at ≥14 days, both tables. Nothing in either: `No stored handovers, no parked items.`

End with a `## Confidence` block per `quality-gates.md` — score on: the store listing succeeded (even if empty), every frontmatter parsed, ages computed from `created` / `Raised:`.

## Step 4 / Mode: park

Payload is everything after `park ` in `$ARGUMENTS`. Empty payload: run **Mode: sweep** instead, offer its findings as parking candidates, rather than asking for text conversation already holds.

Derive a short kebab slug from payload, then run the Substep 1b read block, once per write: a digest from before the last write is stale. If the entry is absent, start with the `# Parked items` heading. Keep the existing text and append a bullet at the end.

```markdown
# Parked items

- **[slug]** — [summary]. Raised: [date]. Why: [reason]. Next: [next action].
```

> Keep each summary to one line and each Why to one sentence. Next states what to ask or do when revisiting.

Date from `date -u +%Y-%m-%d`, its own Bash call beside the read block. Slug already present: update that bullet rather than adding a near-duplicate, say so.

Stage two files with the Write tool, then run this block unchanged:

- `.temp/state/session-stage-PARKED-<CSID>.md`: the complete text, without the `CSID=` and digest lines.
- `.temp/state/session-stage-PARKED-<CSID>.sha256`: one line, the digest that read printed, or `absent` when it printed none. Every run consumes this file.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
# same checkout root as session_store.py, so a call from a subdirectory reads the staged digest
CHECKOUT=$(python -I "$PLUGIN_ROOT/bin/session_store.py" checkout) || exit $?
DIGEST_FILE="$CHECKOUT/.temp/state/session-stage-PARKED-$CSID.sha256"
PARKED_SHA256=""; _CR=$'\r'; DIGEST_RE='^[0-9a-f]{64}$'
[ -f "$DIGEST_FILE" ] && IFS= read -r PARKED_SHA256 < "$DIGEST_FILE"
PARKED_SHA256=${PARKED_SHA256%$_CR}  # Write-tool file: may end in CRLF
# one digest, one write: a leftover never vouches for a later park
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --remove "$DIGEST_FILE" || exit $?
if [ "$PARKED_SHA256" = absent ]; then
    python -I "$PLUGIN_ROOT/bin/session_store.py" put session/PARKED.md --create-only --from ".temp/state/session-stage-PARKED-$CSID.md" || exit $?
elif [[ "$PARKED_SHA256" =~ $DIGEST_RE ]]; then
    python -I "$PLUGIN_ROOT/bin/session_store.py" put session/PARKED.md --if-sha256 "$PARKED_SHA256" --from ".temp/state/session-stage-PARKED-$CSID.md" || exit $?
else
    echo "! BLOCKED — digest of the parked-items read missing or malformed"; exit 1
fi  # timeout: 10000
```

`changed since inspection` or `already exists`: another session changed the parked items after the read. Nothing was written. Rerun the read block, apply the same edit to the new text, stage both files again and rerun this block. Third refusal: stop and report the item as not parked.

Print one line: `Parked: [slug]` plus current open count. Terminal only.

## Step 5 / Mode: sweep

Read the **conversation**, not the filesystem. Nothing to run — history already in context. Collect, in this order:

| Type | Trigger |
| -- | -- |
| Unanswered question | Claude asked, user sent a new top-level request instead of answering |
| Deferred exploration | "come back to that", "park this", "later" — idea named, not pursued |
| Diverging idea | feature/design idea raised while solving something else |
| Unfinished task | `TaskList` entry still `pending` / `in_progress` |
| Stated-but-unlanded | a change discussed and agreed, with no Edit/Write backing it in this session |

Call `TaskList` read-only for the fourth row, never `TaskUpdate`; a task that looks done or orphaned stays a row, with its suggested action. Detection stays **behavioural** — a new top-level request without an answer to prior question — never semantic-similarity scoring. Commits held only by a checkout's private refs count as unlanded.

Build the Unlanded table and Write it to `.temp/session/unlanded.md` first (Read it first if it exists, then replace it whole):

```markdown
## Unlanded — [item count] items

| # | Item | Type | Why it did not land |
| --- | --- | --- | --- |
| 1 | retry backoff shape | deferred | user said "later, after the bench lands" |
```

The saved Unlanded table is printed once, rendered as normal Markdown, as the last reply text before `AskUserQuestion`: (a) park all · (b) park a subset (list the numbers) · (c) skip. The question text carries the Unlanded headline, item count, brief item names/numbers and `→ .temp/session/unlanded.md`. Keep the question text to at most 6 plain lines (target 600 characters, hard cap 1,500), with no table, no pipe layout and no code fence. Options carry labels and one-line action descriptions, no `preview`; place the recommended option second without changing labels or answer mapping. Selecting (a) or (b) runs **Mode: park** for each chosen item in the same turn. Zero items: no question — `## Unlanded — 0 items` opens the final reply instead.

When a `session-restore.js`-injected handover doc is present at the start of this conversation (a freshly restored session), its `## Decisions` and `## Outstanding` sections are part of the candidate set too — an item listed there and not yet re-confirmed as landed in the live turns since restore still counts as stated-but-unlanded. Do not require post-restore Edit/Write evidence for something the restored doc's own `## Files touched` table already marked `done`.

Sweep sees the **current conversation only**. A finished session's unlanded ideas are unreachable — native `/resume` revives the conversation itself; this skill never mines transcript JSONL.

End with a `## Confidence` block per `quality-gates.md` — score on: every row traceable to a concrete conversation turn (not inferred), `TaskList` consulted, no already-landed work listed as outstanding.

## Step 6 / Mode: drop

### Substep 6a: Fuzzy-match the target

Read the parked items with this block (read-only). Output as in Substep 1b:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
printf 'CSID=%s\n' "$CSID"
python -I "$PLUGIN_ROOT/bin/session_store.py" get session/PARKED.md --with-sha256 || true  # timeout: 5000
```

Match everything after `drop ` against the slugs and summaries. Ambiguous (2+ equally close): `AskUserQuestion` to disambiguate, one option per candidate (closest 4; label = slug, description = its summary). After that answer run the block above again and use its output: another session may have parked an item while the question waited. No match: render parked list, stop.

### Substep 6b: Remove the bullet and log the closure

Use the Write tool to stage the complete parked-items text, without the `CSID=` and digest lines, at `.temp/state/session-stage-PARKED-<CSID>.md` with only the matched bullet removed. Prepend shell-quoted assignments to this block: `ITEM` with the validated slug and `READ_SHA256` with the digest from the last Substep 6a read. It builds the audit record itself (`ts`, `item`, `action`), stamped and appended only after the parked rewrite was stored.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
case "$CSID" in ""|*[!A-Za-z0-9_-]*) echo "! BLOCKED — invalid session ID"; exit 1;; esac
SLUG_RE='^[a-z0-9]+(-[a-z0-9]+)*$'
[[ "$ITEM" =~ $SLUG_RE ]] || { echo "! BLOCKED — resolve the matched slug before logging"; exit 1; }
case "$READ_SHA256" in [0-9a-f]*) ;; *) echo "! BLOCKED — digest of the parked-items read missing"; exit 1;; esac
# same checkout root as session_store.py, so a call from a subdirectory stages where the helper reads
CHECKOUT=$(python -I "$PLUGIN_ROOT/bin/session_store.py" checkout) || exit $?
RECORD="$CHECKOUT/.temp/state/session-stage-dropped-$CSID.jsonl"
python -I "$PLUGIN_ROOT/bin/session_store.py" put session/PARKED.md --if-sha256 "$READ_SHA256" --from ".temp/state/session-stage-PARKED-$CSID.md" || exit $?
# ts after the removal: the closure is never dated before it happened
STAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ) || exit $?
[ -n "$STAMP" ] || { echo "! BLOCKED — closure timestamp unavailable"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$RECORD" '{"ts":"'"$STAMP"'","item":"'"$ITEM"'","action":"dropped"}' || exit $?
python -I "$PLUGIN_ROOT/bin/session_store.py" append session/dropped.jsonl --from ".temp/state/session-stage-dropped-$CSID.jsonl"  # timeout: 10000
```

`changed since inspection`: another session changed the parked items after the read. Nothing was written or logged. Rerun the Substep 6a block: bullet still there → stage and run this block again with the new digest; bullet gone → another session closed it, say so and log nothing. Third refusal: stop and report the item as still parked.

Print `Dropped: [slug]` plus remaining open count. Terminal only.

End with a `## Confidence` block per `quality-gates.md` — score on: match unambiguous, only the matched bullet removed, audit line appended.

## Step 7 / Mode: status

Answer the user's "where are we?" in one readout. Terminal only. Use read-only tools through the verdict, with no file writes, no `TaskUpdate`, no `TaskCreate`, no `AskUserQuestion`, no parking, and no `/clear`.

> The evidence command reads session state and suppresses inherited Git tracing. The plugin's tool-logging hook still writes activity state before the command starts and records its timing after it finishes. The status command has no per-call switch for that hook.

### Substep 7a: Gather evidence

Conversation gives purpose, work done and findings. Gather the Git and record inventory with this block.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
LIMIT=40
python -I "$PLUGIN_ROOT/bin/session_status_evidence.py" --limit "$LIMIT"  # timeout: 30000
```

> The helper uses worktree cleanup readers for held work. `git status` runs with `--no-optional-locks` to avoid taking another checkout's index lock. It passes `--porcelain --untracked-files=all` to count changed and untracked files independently of display settings. Linked worktrees also count ignored files that cleanup keeps and files that Git is told not to check (`assume-unchanged`, `skip-worktree`). A registered checkout has its own row, including when Git groups it into an ignored parent directory. The primary checkout's ignored files, unchecked files and nested worktrees are omitted because cleanup keeps it.
>
> With a remote configured, branch counts show commits beyond remote-tracking refs. When a bare repository has no tracking refs, the helper can compare with branch tips in configured remotes at verified absolute local paths. An unavailable comparison reads as `unknown`. Without a configured remote, `-` means no branch commits are pending. Every checkout also counts commits reachable from HEAD or either ID in its own HEAD reflog that branches, remotes and tags do not reach. A linked checkout excludes its creation commit and ancestors only when the first reflog entry's old ID is all zeros. The primary checkout has no borrowed creation snapshot to exclude. For attached HEAD, `+ N reflog-only` reports this work separately from branch commits. Detached HEAD reports the count based on HEAD and its reflog. For either checkout, `+ N private-ref-only` reports additional commits held by its private refs. An unreadable reflog is `unknown`.
>
> The helper skips the bare repository entry and verifies each checkout against the registry before reading its state. Git and filesystem reads can observe changes made during collection. Failed, partial or overdue reads print `unknown`. The helper waits up to 25 seconds and prints available evidence, including completed fields in a checkout row whose other reads stalled. Rows show checkouts with uncommitted files, nested worktrees, commits or unknowns. Unlisted checkouts are clean unless a `... N more not clean, not shown` line follows. Each list shows its total and at most 40 lines.

Same turn, use the parked-items read block in Substep 1b. The `verified notes` section gives canonical paths for direct `.notes/` entries whose contents resolve to ordinary files in an accepted record root. Read the canonical file to check it contains the item. The verdict still checks whether that physical location survives closing.

Pending items: run **Step 5 / Mode: sweep** detection only — collect its rows; skip its `unlanded.md` Write, its `AskUserQuestion` and any parking. Add:

- background shells, agents, monitors or scheduled wake-ups this session started with no completion seen — never poll them;
- this session's uncommitted files, stash entries, unpushed branch commits and commits held only by a checkout's HEAD, reflog or private refs, including on an attached branch, in the current checkout and every worktree it created or worked in. Count other dirty or unpushed worktrees and branches in one line;
- active plans and parked items this session touched or raised; count the rest in one line.

Shared tree: attribute every change by conversation evidence. Changes this session did not make are never its pending work — one line with their count, "not from this session". Owner unprovable → say unknown.

### Substep 7b: Decide the close verdict

First match wins:

| Verdict | When |
| -- | -- |
| **No** | Closing would lose or interrupt something: background work still running or its result unread; a question or approval waiting on an answer; pending work, a decision, or a finding held by no file. |
| **Yes, with loose ends** | Nothing lost, but work is unfinished and safe on disk. |
| **Yes** | Nothing pending from this session, nothing running, its changes committed. |

- Unknown tree, stash, branch or push state in a checkout this session touched never yields plain **Yes**.
- Changes of unknown owner in a checkout this session touched never yield plain **Yes**.
- Earlier history compacted away in this session never yields plain **Yes**; the reason names what the summary could not confirm, such as background work started or questions asked before it.
- A `... N more not clean, not shown` worktree line makes the state of every unlisted tree unknown: a tree this session worked in may be among them.
- An unknown picks one row: an unknown in a tree or stash holding this session's work → **No**, with checking it by hand as the action; any other unknown, with nothing else pending → **Yes, with loose ends**, naming each unknown.
- No remote configured: commits on a local branch are not pending, so a committed local-only repository can reach plain **Yes**.
- Commits flagged by the worktree readout that no branch, remote or tag reaches are loose ends. Worktree cleanup keeps the tree. Name putting the commits on a new branch as the next action, using the checkout's HEAD reflog to find commits left behind by HEAD. Removing the tree by hand can orphan them.
- For a filesystem record, follow every link in the file and its parent directories to verify the existing canonical path. Compare the resolved location with the physical checkout and its storage roots. Count it only when the record and the path needed to recover it are known to survive SessionEnd, including session teardown and artifact expiry. Use read-only evidence available without a permission prompt.
- Only Git (committed or stashed work itself, or verified files in a checkout outside artifact folders), `.plans/active/`, `.plans/closed/`, and `.notes/` count as safe on disk when their contents and location meet that test. A committed or stashed symlink stores a pointer, so check the same durability rule for its target if that target holds the work. Unresolvable or unverified records and records kept only elsewhere count as held by no file. For that **No**, name the action to record it in a durable place.
- For **No**, give an action for each cause. Wait for running work and read its result. Answer an open question or resolve an approval. For work held by no file, advise the user to record the item, context and next action in an ordinary file directly inside `.notes/` in a verified durable checkout and verify the resolved destination. If that location cannot be verified, finish the work or preserve its contents in a verified Git commit or stash before closing. A session dump is a context handover and cannot substitute for this record.

### Substep 7c: Print the readout

Plain English for a reader who did not follow the session, even when a terse output style is active: whole sentences, no unexplained shorthand, labels or internal IDs. The closing `## Confidence` block keeps its `quality-gates.md` format; this plain-English rule does not apply to it. All headings, in this order; an empty one says `Nothing.`

```markdown
## Session status

### Purpose
[main theme in one or two sentences; side threads as bullets]

### Accomplished
- [what changed or got done] — [verified by what, or "not verified"]

### Discovered
- [finding and why it matters]

### Still pending
- [open item] — next: [action]; [who it waits on, when not this session]

### Safe to close?
**[No / Yes, with loose ends / Yes]** — [reason]. [what survives on disk, what does not]
```

Group related work into one bullet; never drop a pending item to shorten. Earlier history compacted away → say the readout rests on the summary for that part.

End with a `## Confidence` block per `quality-gates.md` — score on: every accomplished row backed by a conversation turn or disk evidence, unverified work labelled, `TaskList` and git consulted, verdict follows the table.

</workflow>

<notes>

**Why not one command.** A skill cannot invoke `/clear` — Claude Code exposes no programmatic slash invocation (that's Agent SDK `query()` only), and neither keybindings, `UserPromptSubmit`, nor `UserPromptExpansion` can trigger one either. So `dump` + `/clear` stays two steps; the mechanism buys its keep by making the *third* step (restore) automatic.

**Why inline, not forked.** `context: fork` skills can't read conversation history. Files table's `Change` and `State` columns, decisions, lessons, and the whole of `sweep` come from that history — a forked run would have nothing to write.

**Two state mechanisms — they do not overlap.**

| Mechanism | Survives | Trigger | Store |
| -- | -- | -- | -- |
| Skill contract (`compaction.md`) | in-flight skill phase state | auto-compact | `.temp/state/skill-contract.md` |
| Session handover (this skill) | plan, decisions, lessons, files table, open loops | explicit `dump` before `/clear` | `session/` in the checkout's state store |

**Restore is best-effort, dump is not.** Hook injects only when pointer exists, doc unconsumed, and under 30 minutes old — a deliberately narrow window, so an old dump never ambushes an unrelated session. Everything outside it is reachable by `/foundry:session recall <slug>`, which has no age gate. The four cases landing there: dumped and walked away (>30 min); handover exceeds the framed limit (hook injects excerpts plus a pointer); fresh terminal rather than a `/clear` (matcher is `clear`); wanting the same doc a second time (first restore set `consumed: true`).

**`recall`, not `resume`.** Claude Code's native `/resume` revives a whole past conversation — strictly better recall than any document. This mode name stays clear of it deliberately; the two aren't alternatives.

**Parking is a command, not a behaviour.** The predecessor made parking an automatic behavioural rule documented only inside this file, which loads only on invocation — so it never fired, and store held zero items for four months. `park` is now an explicit mode with an explicit store. Nothing writes to `PARKED.md` unless user asks for it, no TTL deletes from it.

</notes>
