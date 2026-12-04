<!-- file: worktree-isolation.md — consumers: plugins/cc_develop/skills/{feature,fix,refactor,debug,review}/SKILL.md (cc_oss ships its own copy) -->

# Worktree isolation (`--worktree`)

Offload whole skill run into isolated git worktree. Gated on `WORKTREE_ENABLED=true`. Flag absent → skip entire file, run in main tree as before.

Base = current `HEAD` (deterministic). Do NOT rely on `EnterWorktree(name=…)` alone — its default `worktree.baseRef` is `fresh` (branches from `origin/<default-branch>`), discarding local commits. Instead create the worktree explicitly off `HEAD`, then enter it by `path`.

> **Uncommitted-changes caveat** — a git worktree starts from a commit; uncommitted working-tree edits do NOT transfer. Commit (or stash→apply) local work first if the run must see it. Warn the user when `git status --porcelain` is non-empty at §Enter.

## §Enter — before any mutation

Run right after flag parse, **before** codemap detection + Step 1. Steps:

0. Read gate (values written without trailing newline → explicit equality, not `|| default` which clobbers `read`'s partial assignment):

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_SKILL < "${TMPDIR:-/tmp}/dev-worktree-skill-${CSID}" 2>/dev/null || WT_SKILL=""
case "$WT_SKILL" in feature|fix|refactor|debug|review) ;; *) echo "! BLOCKED — calling skill missing; re-run Worktree isolation"; exit 1;; esac
IFS= read -r WORKTREE_ENABLED < "${TMPDIR:-/tmp}/dev-${WT_SKILL}-worktree-${CSID}" 2>/dev/null; [ "$WORKTREE_ENABLED" = "true" ] || WORKTREE_ENABLED=false
```

`WORKTREE_ENABLED` != `true` → skip rest of file, run in main tree.

1. Guard — already in a linked worktree? The block compares absolute `--git-dir` with `--git-common-dir`: equal in the primary checkout, subdirectories included; different only in a linked worktree. Prints `⚠ already in worktree — --worktree no-op` → it set the gate to `false`; skip rest of §Enter, continue in current tree.

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_SKILL < "${TMPDIR:-/tmp}/dev-worktree-skill-${CSID}" 2>/dev/null || WT_SKILL=""
case "$WT_SKILL" in feature|fix|refactor|debug|review) ;; *) echo "! BLOCKED — calling skill missing; re-run Worktree isolation"; exit 1;; esac
_GIT_DIR=$(git rev-parse --path-format=absolute --git-dir) && _COMMON_DIR=$(git rev-parse --path-format=absolute --git-common-dir) || exit 1
if [ "$_GIT_DIR" = "$_COMMON_DIR" ]; then
    echo "primary checkout — create the worktree"
else
    printf '%s\n' false > "${TMPDIR:-/tmp}/dev-${WT_SKILL}-worktree-${CSID}" || exit 1   # later steps read gate: no worktree entered
    echo "⚠ already in worktree — --worktree no-op"
fi
```

2. Create + enter (deterministic HEAD base). Derive a lowercase goal slug with only `[a-z0-9._-]`, ≤48 chars; empty goal → `dev-$WT_SKILL`. Persist `_ORIG_ROOT` (main tree) for §Deliverable + §Exit — capture **before** entering:

```bash
# timeout: 15000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_SKILL < "${TMPDIR:-/tmp}/dev-worktree-skill-${CSID}" 2>/dev/null || WT_SKILL=""
case "$WT_SKILL" in feature|fix|refactor|debug|review) ;; *) echo "! BLOCKED — calling skill missing; re-run Worktree isolation"; exit 1;; esac
WT_SLUG=$(printf '%s' "$ARGUMENTS" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9._-' '-' | cut -c1-48)
[ -n "$WT_SLUG" ] || WT_SLUG="dev-$WT_SKILL"
git rev-parse --show-toplevel > "${TMPDIR:-/tmp}/dev-${WT_SKILL}-orig-root-${CSID}"   # main-tree root, read later
git rev-parse HEAD > "${TMPDIR:-/tmp}/dev-${WT_SKILL}-wt-base-${CSID}"   # exact base for the final ahead check
git status --porcelain 2>/dev/null | head -1 | grep -q . && echo "⚠ uncommitted changes will NOT appear in the worktree — commit/stash first if needed"
_PRIMARY_ROOT=$(git rev-parse --show-toplevel) || exit 1   # kept when common dir has no checkout parent (submodule, separate git dir)
_COMMON_DIR=$(git rev-parse --path-format=absolute --git-common-dir) && [ "$(git -C "${_COMMON_DIR%/*}" rev-parse --path-format=absolute --git-dir 2>/dev/null)" = "$_COMMON_DIR" ] && _PRIMARY_ROOT=${_COMMON_DIR%/*}
WT_ROOT="$_PRIMARY_ROOT/.worktrees"   # primary checkout, not cwd or a linked checkout: never nests
mkdir -p "$WT_ROOT" && { [ -f "$WT_ROOT/.gitignore" ] || printf '*\n' > "$WT_ROOT/.gitignore"; } || exit 1   # self-ignoring: no project .gitignore entry needed
WT="$WT_ROOT/dev-${WT_SKILL}-${WT_SLUG}"
git -C "$_PRIMARY_ROOT" check-ignore -q "$WT" || echo "⚠ $WT_ROOT/.gitignore does not ignore new trees — add a '*' line, else git add -A stages them"
git worktree add -b "dev-${WT_SKILL}-${WT_SLUG}" "$WT" HEAD || exit $?   # branch off current HEAD, not origin/default
echo "$WT" > "${TMPDIR:-/tmp}/dev-${WT_SKILL}-wt-${CSID}"   # final path, read by EnterWorktree below
```

> Branch/path name collision (`add` fails `already exists`) → append a short disambiguator to `WT_SLUG` (changes branch **and** path) and retry once, persisting the successful final path in the same `dev-${WT_SKILL}-wt-${CSID}` sentinel. Never check or ask about other worktrees up front — they don't block this run. **Only if the retry still fails**, run the report (deletes nothing):

```bash
# timeout: 30000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" worktrees --include-orphans
```

> Exit 0 (nothing reclaimable) or exit 2 (environment error) → leftovers aren't the cause; print the `git worktree add` error, stop. Exit 1 but the `add` error names none of the listed paths or branches → leftovers aren't the cause; print the error, stop. Exit 1 and the error names a listed path or branch → Write the full list and the `add` error to `.temp/worktree-leftovers.md` first; print them once as the last reply text before invoking `AskUserQuestion`, as normal Markdown. The question text carries the leftover count, the `add` error headline and `→ .temp/worktree-leftovers.md`, at most 6 plain lines (target 600 characters, hard cap 1,500), no table, pipe layout or code fence. Both options carry a label and a one-line description, no `preview` — never offer removal of an unseen list: (a) **Stop** — keep everything, end the run · (b) **Remove them and retry** — run the block below in this turn, retry the create once. That retry fails too → print the error, stop; never loop back to the report. Removing a worktree deletes a directory tree, so never run the `--apply` form without that answer.

```bash
# timeout: 30000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" worktrees --include-orphans --apply
```

> Candidates are only clean, registered-or-orphaned, ≥14-day-old `agent-*`/`oss-*` trees — subagent-isolation and oss-skill trees, not yours. Under the shared `.worktrees/` only trees an oss skill marked as its own count; unmarked ones, orphans included, are listed `unmarked` and kept. Both calls pass `--include-orphans`, so the approved list and the removal cover the same unregistered dirs; symlinks are never followed or removed. **`dev-*` is never a candidate** — §Exit contracts those as deliverables you review and merge yourself. Work is reported, kept at any age: uncommitted or untracked files, ignored files other than rebuildable caches, nested worktrees, commits made there on no branch, remote or tag.

3. Reload `WT_SKILL` from `dev-worktree-skill-${CSID}` and the final `WT` from `${TMPDIR:-/tmp}/dev-${WT_SKILL}-wt-${CSID}`, then call `EnterWorktree(path=<the resolved WT>)` — the possibly disambiguated path, never the original slug — switches session CWD into the worktree. All later edits, tests, codemap scans land there.
4. Warm-start codemap (optional, cheap) — copy main index in so first query is `current`, not cold scan:

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_SKILL < "${TMPDIR:-/tmp}/dev-worktree-skill-${CSID}" 2>/dev/null || WT_SKILL=""
IFS= read -r _ORIG < "${TMPDIR:-/tmp}/dev-${WT_SKILL}-orig-root-${CSID}" 2>/dev/null || _ORIG=""
_PROJ="$(basename "$(pwd)")"
[ -n "$_ORIG" ] && [ -f "$_ORIG/.cache/codemap/$_PROJ.json" ] && { mkdir -p .cache/codemap && cp "$_ORIG/.cache/codemap/$_PROJ.json" ".cache/codemap/$_PROJ.json" 2>/dev/null; } || true
```

> Silent no-op if main index absent or basename differs — worktree cold-builds its own. Never block on copy failure.

## §Codemap alignment — automatic, no coordination

Index path is anchored to the git toplevel (`<root>/.cache/codemap/<project>.json`, project = raw basename of that root), not the CWD; under `CODEMAP_INDEX_DIR` it is flat (`<override>/<project>.json`). A linked worktree is its own git toplevel, so root differs either way → **each worktree owns its own index**. Parallel runs never share/race one index. `.cache/` gitignored → worktree index never merges back → main index untouched. After user merges branch, `inject-preamble.py` currency check flags main index stale next prompt → one standard refresh.

Do NOT point `CODEMAP_INDEX_DIR` at a shared path inside worktree mode — breaks isolation.

## §Deliverable — read-only skills only (review, debug)

Code-editing skills (feature, fix, refactor) want everything in the worktree — skip this section. Read-only skills produce a report/diagnosis that is the deliverable, must stay reachable from the main tree (a later `fix` reads the diagnosis; the user reads the report). Write the **final** deliverable to the main tree, not the worktree:

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_SKILL < "${TMPDIR:-/tmp}/dev-worktree-skill-${CSID}" 2>/dev/null || WT_SKILL=""
IFS= read -r _ORIG_ROOT < "${TMPDIR:-/tmp}/dev-${WT_SKILL}-orig-root-${CSID}" 2>/dev/null || _ORIG_ROOT="$(pwd)"
```

Prefix final report/diagnosis path with `$_ORIG_ROOT` (absolute). Intermediate `.temp/` handoffs may stay in the worktree (ephemeral). Report main-tree deliverable path to user.

## §Exit + report — end of run

After quality/review gates, before final summary:

For code-editing skills, report uncommitted changes as a normal labelled handoff. Complete any already-authorized commit workflow first. Ignore run artifacts in `.developments/` and `.temp/` when inspecting changes. Offer the direct merge command only for a clean branch ahead of its recorded base. Read-only skills skip this inspection because their deliverable is the main-tree report. Branch capture and `ExitWorktree(action="keep")` always run, including when edits are uncommitted or inspection fails.

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_SKILL < "${TMPDIR:-/tmp}/dev-worktree-skill-${CSID}" 2>/dev/null || WT_SKILL=""
_WORKTREE_KNOWN=true
_WORKTREE_DIRTY=$(git status --porcelain --untracked-files=all -- ':/' ':(top,exclude).developments' ':(top,exclude).temp') || _WORKTREE_KNOWN=false
_WORKTREE_BRANCH=$(git branch --show-current)
printf 'Worktree branch: %s\n' "$_WORKTREE_BRANCH"
if [ "$_WORKTREE_KNOWN" != true ]; then
    echo "Worktree — inspection unavailable; keep it and inspect changes before committing or merging"
elif [ -n "$_WORKTREE_DIRTY" ]; then
    echo "Worktree — uncommitted changes"
    printf '%s\n' "$_WORKTREE_DIRTY"
    echo "Review changes; commit inside the worktree first, then merge its branch from the original checkout"
else
    IFS= read -r _WORKTREE_BASE < "${TMPDIR:-/tmp}/dev-${WT_SKILL}-wt-base-${CSID}" 2>/dev/null || _WORKTREE_BASE=""
    _WORKTREE_AHEAD=0
    [ -z "$_WORKTREE_BASE" ] || _WORKTREE_AHEAD=$(git rev-list --count "${_WORKTREE_BASE}..HEAD")
    case "$_WORKTREE_AHEAD" in ''|*[!0-9]*) _WORKTREE_AHEAD=0;; esac
    if [ "$_WORKTREE_AHEAD" -gt 0 ] && [ -n "$_WORKTREE_BRANCH" ]; then
        printf 'Review, then git merge %s from the original checkout\n' "$_WORKTREE_BRANCH"
    else
        echo "Worktree — no verified commits ahead of its base; keep for inspection"
    fi
fi
```

1. Capture branch — `git branch --show-current` (from worktree CWD); the block above always attempts this.
2. `ExitWorktree(action="keep")` — returns session to original dir, leaves worktree + branch on disk. **Never** `remove`; **never** auto-merge. (A `path`-entered worktree is never auto-removed by `ExitWorktree` — keep is the only sane action.)
3. In Final Report, surface `Worktree` block:

```
Worktree — isolated run (base: HEAD)
  path:   <final $WT from ${TMPDIR:-/tmp}/dev-${WT_SKILL}-wt-${CSID}>/
  branch: <branch>
  status: <uncommitted changes / clean and ahead / no verified commits / inspection unavailable>
  next:   <the matching recipe printed above; direct merge only when clean and ahead>
```

## §Team interaction

`--worktree` + `--team` compose. Orchestrator worktree = integration point. `--team` teammates spawn without `isolation`, so they run in the orchestrator worktree: edits and `$RUN_DIR` handoffs land there directly — no per-teammate branch, no merge step. Team flow otherwise unchanged — runs one level deeper.

## §Isolated spawns

A spawn that itself passes `isolation="worktree"` gets its own worktree and **cannot write into the session worktree** ("This path is in a different worktree"), nor into the main checkout ("Edit the worktree copy of this file instead of the shared-checkout path"). Never give such an agent a deliverable path inside the session worktree. Hand it a path outside every checkout (`mktemp -d`), or take its result from its return envelope or its worktree branch.
