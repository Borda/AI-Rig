<!-- file: worktree-isolation.md — consumers: plugins/cc_develop/skills/{feature,fix,refactor,debug,review}/SKILL.md (cc_oss ships its own copy) -->

# Worktree isolation (`--worktree`)

Offload whole skill run into isolated git worktree. Gated on `WORKTREE_ENABLED=true`. Flag absent → skip entire file, run in main tree as before.

Base = current `HEAD` (deterministic). Do NOT rely on `EnterWorktree(name=…)` alone — its default `worktree.baseRef` is `fresh` (branches from `origin/<default-branch>`), discarding local commits. Instead create the worktree explicitly off `HEAD`, then enter it by `path`. Keep it under `.claude/worktrees/`: the host asks the user before `EnterWorktree(path=…)` enters a tree anywhere else. The tree is also linked as `.worktrees/<name>`, where other agents look (`bin/worktree_alias.py`, which also removes its own links whose tree is gone); pass `EnterWorktree` the real path.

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
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_SKILL < "${TMPDIR:-/tmp}/dev-worktree-skill-${CSID}" 2>/dev/null || WT_SKILL=""
case "$WT_SKILL" in feature|fix|refactor|debug|review) ;; *) echo "! BLOCKED — calling skill missing; re-run Worktree isolation"; exit 1;; esac
_GIT_DIR=$(git rev-parse --path-format=absolute --git-dir) && _COMMON_DIR=$(git rev-parse --path-format=absolute --git-common-dir) || exit 1
if [ "$_GIT_DIR" = "$_COMMON_DIR" ]; then
    echo "primary checkout — create the worktree"
else
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-${WT_SKILL}-worktree-${CSID}" false || exit 1   # later steps read gate: no worktree entered
    echo "⚠ already in worktree — --worktree no-op"
fi
```

2. Create + enter (deterministic HEAD base). The calling skill's argument parser writes the goal slug to `dev-${WT_SKILL}-worktree-slug-${CSID}`. Persist the original root and base for §Deliverable and §Exit before entering:

```bash
# timeout: 15000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_SKILL < "${TMPDIR:-/tmp}/dev-worktree-skill-${CSID}" 2>/dev/null || WT_SKILL=""
case "$WT_SKILL" in feature|fix|refactor|debug|review) ;; *) echo "! BLOCKED — calling skill missing; re-run Worktree isolation"; exit 1;; esac
WT_SLUG=""
IFS= read -r WT_SLUG 2>/dev/null < "${TMPDIR:-/tmp}/dev-${WT_SKILL}-worktree-slug-${CSID}" || :
case "$WT_SLUG" in ''|*[!a-z0-9._-]*) echo "! BLOCKED — goal slug sentinel missing, empty or invalid"; exit 1;; esac
# primary checkout: this one when its git dir is the common dir; from a linked one the first listed entry, only when it
# is a work tree on that common dir. bare repo, separate git dir, core.worktree → block, never nest or write into git data
_GIT_DIR=$(git rev-parse --path-format=absolute --git-dir) && _COMMON_DIR=$(git rev-parse --path-format=absolute --git-common-dir) || exit 1
if [ "$_GIT_DIR" = "$_COMMON_DIR" ]; then
    _PRIMARY_ROOT=$(git rev-parse --show-toplevel) || exit 1
else
    # drain the listing so pipefail sees git's status; appended slash keeps trailing newlines of the path
    _PRIMARY_ENTRY=$(set -o pipefail; git worktree list --porcelain -z | {
        IFS= read -r -d '' _ENTRY && cat >/dev/null && printf '%s/' "$_ENTRY"
    }) || { echo "! BLOCKED — cannot list Git worktrees"; exit 1; }
    case "$_PRIMARY_ENTRY" in 'worktree '?*/) ;; *) echo "! BLOCKED — primary checkout unavailable"; exit 1;; esac
    _PRIMARY_ROOT=${_PRIMARY_ENTRY#worktree }
    _PRIMARY_ROOT=${_PRIMARY_ROOT%/}
    [ "$(git -C "$_PRIMARY_ROOT" rev-parse --is-inside-work-tree 2>/dev/null)" = true ] \
        && [ "$(git -C "$_PRIMARY_ROOT" rev-parse --path-format=absolute --git-dir)" = "$_COMMON_DIR" ] \
        || { echo "! BLOCKED — primary checkout unavailable (bare repository, separate git dir or core.worktree)"; exit 1; }
fi
WT_ROOT="$_PRIMARY_ROOT/.claude/worktrees"
if [ -L "$WT_ROOT" ]; then printf '⚠ following symlinked worktree placement root: %s\n' "$WT_ROOT"; fi
WT_BASE="dev-${WT_SKILL}-$WT_SLUG"
WT_NAME="$WT_BASE"
_SUFFIX=2
while git show-ref --verify --quiet "refs/heads/$WT_NAME" || [ -e "$WT_ROOT/$WT_NAME" ] || [ -L "$WT_ROOT/$WT_NAME" ]; do
    WT_NAME="$WT_BASE-$_SUFFIX"
    _SUFFIX=$((_SUFFIX + 1))
done
git check-ref-format "refs/heads/$WT_NAME" || { echo "! BLOCKED — invalid worktree branch: $WT_NAME"; exit 1; }
_ORIG_TOP=$(git rev-parse --show-toplevel) || exit 1
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-${WT_SKILL}-orig-root-${CSID}" "$_ORIG_TOP" || exit 1
_BASE_SHA=$(git rev-parse HEAD) || exit 1
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-${WT_SKILL}-wt-base-${CSID}" "$_BASE_SHA" || exit 1
git status --porcelain 2>/dev/null | head -1 | grep -q . && echo "⚠ uncommitted changes will NOT appear in the worktree — commit/stash first if needed"
mkdir -p "$WT_ROOT" && { [ -f "$WT_ROOT/.gitignore" ] || printf '*\n' > "$WT_ROOT/.gitignore"; } || exit 1   # self-ignoring: no project .gitignore entry needed
WT="$WT_ROOT/$WT_NAME"
git -C "$_PRIMARY_ROOT" check-ignore -q "$WT" || echo "⚠ $WT_ROOT/.gitignore does not ignore new trees — add a '*' line, else git add -A stages them"
git worktree add -b "$WT_NAME" "$WT" HEAD || exit $?   # branch off current HEAD, not origin/default
WT_GITDIR=$(git -C "$WT" rev-parse --absolute-git-dir) && touch "$WT_GITDIR/ai-rig-managed" || echo "⚠ ownership marker not written — worktree kept"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-${WT_SKILL}-wt-${CSID}" "$WT" || exit 1   # final path, read by EnterWorktree below
python -I "$PLUGIN_ROOT/bin/worktree_alias.py" "$WT" || echo "⚠ .worktrees link not made — tree still usable"   # other agents look in .worktrees
```

> An existing branch or path gets a numeric suffix on both the new branch and path. If another run claims the selected name during creation, rerun the same block once. If creation still fails, run the report before deciding whether to apply cleanup.

```bash
# timeout: 30000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-worktree-approved-${CSID}" || exit 1
python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" worktrees --include-orphans
```

> Exit 0 (nothing eligible) or exit 2 (environment error) → leftovers aren't the cause; print the `git worktree add` error, stop. Exit 1 but the `add` error names none of the listed paths or branches → leftovers aren't the cause; print the error, stop. Exit 1 and the error names a listed path or branch → Write the full list and the `add` error to `.temp/worktree-leftovers.md` first; print them once as the last reply text before invoking `AskUserQuestion`, as normal Markdown. The question text carries the leftover count, the `add` error headline and `→ .temp/worktree-leftovers.md`, at most 6 plain lines (target 600 characters, hard cap 1,500), no table, pipe layout or code fence. Both options carry a label and a one-line description, no `preview` — only offer cleanup for the displayed list: (a) **Stop** — keep everything, end the run · (b) **Apply cleanup and retry** — run the block below in this turn, retry the create once. Apply reports `retirement incomplete`, or that retry fails → print the error, stop; never loop back to the report. Registered worktrees are retired in place: locked and detached, which frees their branches while their folders stay. Eligible empty orphans are removed. For either action, never run the `--apply` form without that answer.

> After **Apply cleanup and retry**, write the candidate IDs from the approved rows (the value after `--only`), one per line, to `${TMPDIR:-/tmp}/dev-worktree-approved-${CSID}`. Include only approved candidates from the displayed report.

```bash
# timeout: 30000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_APPROVED="${TMPDIR:-/tmp}/dev-worktree-approved-${CSID}"
[ -s "$_APPROVED" ] || exit 0
_ONLY=()
n=1
while IFS= read -r _NAME || [ -n "$_NAME" ]; do
    [ -n "$_NAME" ] || continue
    _ONLY[n]="--only=$_NAME"; n=$((n+1))
done < "$_APPROVED" || exit 1
[ "${#_ONLY[@]}" -gt 0 ] || exit 0
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_APPROVED" || exit 1
python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" worktrees --include-orphans --apply "${_ONLY[@]}"
```

> The preview can mark a checkout `eligible to retire in place` or `eligible to finish retirement`. `locked`, `retired` and `retirement incomplete` describe preserved checkouts. Approved registered candidates are locked with reason `retired by heal_git_artifacts.py` and their HEAD is detached. The original directory remains occupied, so creation must select an available name. To reclaim the disk after reviewing the files, run `git worktree unlock <path>`, then `git worktree remove <path>`. Legacy `retired-*` directories are still recognized. Both calls pass `--include-orphans` so eligible empty unregistered directories can be removed. Cleanup never follows or removes symlinks. Worktrees with held work stay in place, including edits Git is told to skip, uncommitted or untracked files, ignored files other than rebuildable caches, nested worktrees and commits held only by the checkout.

> Only eligible `agent-*`, `oss-*` and `dev-*` trees at least 14 days old are covered. In the shared `.worktrees/` directory, unmarked trees and orphans are kept. A `dev-*` tree stays a deliverable under §Exit until it has been idle that long with nothing uncommitted.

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
