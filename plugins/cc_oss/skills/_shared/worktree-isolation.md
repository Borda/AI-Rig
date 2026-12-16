<!-- file: worktree-isolation.md — consumers: resolve/SKILL.md, review/modes/scope-context.md -->

# Worktree isolation (`--worktree`) — /oss:resolve

Opt-in. Offload the run into an isolated git worktree so the caller's working tree + branch are never touched. Gated on `WT_ENABLED=true`; flag absent → run in main tree as today.

Base = current `HEAD` (deterministic). Do NOT lean on `EnterWorktree(name=…)` alone — its default `worktree.baseRef` is `fresh` (branches from `origin/<default>`), wrong base. Create off `HEAD` explicitly, enter by `path`. Keep the tree under `.claude/worktrees/`: the host asks the user before `EnterWorktree(path=…)` enters a tree anywhere else. The tree is also linked as `.worktrees/<name>`, where other agents look (`bin/worktree_alias.py`, which also removes its own links whose tree is gone); pass `EnterWorktree` the real path.

## §Enter

Run right after flag parsing, before any checkout / agent spawn / report dir creation.

1. Gate:

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_ENABLED 2>/dev/null < "${TMPDIR:-/tmp}/oss-resolve-worktree-${CSID}"; [ "$WT_ENABLED" = "true" ] || WT_ENABLED=false
```

`WT_ENABLED` != `true` → skip this file.

2. Guard already-in-a-linked-worktree — the block compares absolute `--git-dir` with `--git-common-dir`: equal in the primary checkout, subdirectories included; different only in a linked worktree. Prints `⚠ already in worktree — --worktree no-op` → it set the gate to `false`; skip rest of §Enter, continue.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_GIT_DIR=$(git rev-parse --path-format=absolute --git-dir) && _COMMON_DIR=$(git rev-parse --path-format=absolute --git-common-dir) || exit 1
if [ "$_GIT_DIR" = "$_COMMON_DIR" ]; then
    echo "primary checkout — create the worktree"
else
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-resolve-worktree-${CSID}" false || exit $?   # later steps read gate: no worktree entered
    echo "⚠ already in worktree — --worktree no-op"
fi
```

3. Create off HEAD using the `resolve-pr-number-${CSID}` sentinel written by resolve intake. Persist the original root, then enter:

```bash
# timeout: 15000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
WT_SLUG=""
IFS= read -r WT_SLUG 2>/dev/null < "${TMPDIR:-/tmp}/resolve-pr-number-${CSID}" || :
case "$WT_SLUG" in ''|*[!0-9]*) echo "! BLOCKED — resolve PR number sentinel missing, empty or invalid"; exit 1;; esac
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
WT_BASE="oss-resolve-$WT_SLUG"
WT_NAME="$WT_BASE"
_SUFFIX=2
while git show-ref --verify --quiet "refs/heads/$WT_NAME" || [ -e "$WT_ROOT/$WT_NAME" ] || [ -L "$WT_ROOT/$WT_NAME" ]; do
    WT_NAME="$WT_BASE-$_SUFFIX"
    _SUFFIX=$((_SUFFIX + 1))
done
git check-ref-format "refs/heads/$WT_NAME" || { echo "! BLOCKED — invalid worktree branch: $WT_NAME"; exit 1; }
_ORIG_TOP=$(git rev-parse --show-toplevel) || exit 1
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-resolve-orig-root-${CSID}" -- "$_ORIG_TOP" || exit $?
mkdir -p "$WT_ROOT" && { [ -f "$WT_ROOT/.gitignore" ] || printf '*\n' > "$WT_ROOT/.gitignore"; } || exit 1   # self-ignoring: no project .gitignore entry needed
WT="$WT_ROOT/$WT_NAME"
git -C "$_PRIMARY_ROOT" check-ignore -q "$WT" || echo "⚠ $WT_ROOT/.gitignore does not ignore new trees — add a '*' line, else git add -A stages them"
git worktree add -b "$WT_NAME" "$WT" HEAD || exit $?   # branch off HEAD, not origin/default; failed add → no marker on a foreign path
WT_GITDIR=$(git -C "$WT" rev-parse --absolute-git-dir) && touch "$WT_GITDIR/ai-rig-managed" || echo "⚠ ownership marker not written"   # marks tree as skill-owned
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-resolve-wt-${CSID}" -- "$WT" || exit $?   # final path, read by EnterWorktree below
python -I "$PLUGIN_ROOT/bin/worktree_alias.py" "$WT" || echo "⚠ .worktrees link not made — tree still usable"   # other agents look in .worktrees
```

> An existing branch or path gets a numeric suffix on both the new branch and path. If another run claims the selected name during creation, rerun the same block once. If creation still fails, run the report before deciding whether to apply cleanup.

```bash
# timeout: 30000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-resolve-worktree-approved-${CSID}" || exit $?
python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" worktrees --include-orphans
```

> Exit 0 (nothing eligible) or exit 2 (environment error) → leftovers aren't the cause; print the `git worktree add` error, stop. Exit 1 but the `add` error names none of the listed paths or branches → leftovers aren't the cause; print the error, stop. Exit 1 and the error names a listed path or branch → Write the full list and the `add` error to `.temp/worktree-leftovers.md` first; print them once as the last reply text before invoking `AskUserQuestion`, as normal Markdown. The question text carries the leftover count, the `add` error headline and `→ .temp/worktree-leftovers.md`, at most 6 plain lines (target 600 characters, hard cap 1,500), no table, pipe layout or code fence. Both options carry a label and a one-line description, no `preview` — only offer cleanup for the displayed list: (a) **Stop** — keep everything, end the run · (b) **Apply cleanup and retry** — run the block below in this turn, retry the create once. Apply reports `retirement incomplete`, or that retry fails → print the error, stop; never loop back to the report. Registered worktrees are retired in place: locked and detached, which frees their branches while their folders stay. Eligible empty orphans are removed. For either action, never run the `--apply` form without that answer.

> After **Apply cleanup and retry**, write the candidate IDs from the approved rows (the value after `--only`), one per line, to `${TMPDIR:-/tmp}/oss-resolve-worktree-approved-${CSID}`. Include only approved candidates from the displayed report.

```bash
# timeout: 30000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_APPROVED="${TMPDIR:-/tmp}/oss-resolve-worktree-approved-${CSID}"
[ -s "$_APPROVED" ] || exit 0
_ONLY=()
n=1
while IFS= read -r _NAME || [ -n "$_NAME" ]; do
    [ -n "$_NAME" ] || continue
    _ONLY[n]="--only=$_NAME"; n=$((n+1))
done < "$_APPROVED" || exit 1
[ "${#_ONLY[@]}" -gt 0 ] || exit 0
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_APPROVED" || exit $?
python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" worktrees --include-orphans --apply "${_ONLY[@]}"
```

> The preview can mark a checkout `eligible to retire in place` or `eligible to finish retirement`. `locked`, `retired` and `retirement incomplete` describe preserved checkouts. Approved registered candidates are locked with reason `retired by heal_git_artifacts.py` and their HEAD is detached. The original directory remains occupied, so creation must select an available name. To reclaim the disk after reviewing the files, run `git worktree unlock <path>`, then `git worktree remove <path>`. Legacy `retired-*` directories are still recognized. Both calls pass `--include-orphans` so eligible empty unregistered directories can be removed. Cleanup never follows or removes symlinks. Worktrees with held work stay in place, including edits Git is told to skip, uncommitted or untracked files, ignored files other than rebuildable caches, nested worktrees and commits held only by the checkout.

> Only eligible `agent-*`, `oss-*` and `dev-*` trees at least 14 days old are covered. In the shared `.worktrees/` directory, unmarked trees and orphans are kept. Lock healing (`oss:resolve` Step 8) is unconditional and unaffected.

4. Read the final path from `${TMPDIR:-/tmp}/oss-resolve-wt-${CSID}` and pass it to `EnterWorktree(path=…)`. The session CWD is now the worktree.

## §review — keep run output in the invoking checkout

`/oss:review` uses its SKILL.md §Worktree isolation contract for the detached PR-head checkout and exits it with `ExitWorktree(action="keep")` before follow-up.

Step 1 records the invoking checkout root before entering the snapshot. Put run files and handoffs under that root's `.temp/review/`, the reply draft under its `.temp/`, and the review report under `.reports/review/`. Keep the absolute run-directory sentinel for agent handoffs and follow-up after exiting. The compaction contract stays in the checkout the session is in, where the hook reads it. Leave every file in the snapshot in place, including the compaction contract. If the host refuses a write to the recorded root, stop and report the failed step, path and permission error.

## §resolve — wrap the whole run above its existing isolation

`oss:resolve` mutates a PR branch and **pushes to the contributor fork** (its real deliverable is remote — reachable regardless of local worktree). Entering the session worktree **before** Step 4 `gh pr checkout` means the checkout, Phase-2 per-specialist `git worktree`s, cherry-pick merge-back, and push all happen off the isolated worktree; the caller's main tree + branch never change.

Composition facts (verified against `resolve/modes/dispatch-phase2.md`):

- **Mutex path** derives from git-common-dir + branch. Worktrees share the common-dir, so the lock is identical inside the session worktree → a second concurrent resolve on the same PR branch is still blocked. No regression.
- **Phase-2 specialist worktrees** register on the same common-dir (siblings, not nested) and pin to `phase2-base-sha` — the PR HEAD captured right before the first spawn wave, after C1's `each` commits — exactly as before; `resolve-base-sha` (the prelude fingerprint) stays the reset fence's anchor.
- **Step 11 caller-branch restore** becomes a harmless no-op — the main tree was never switched.
- **Push** targets the same remote fork, but the push approval is bound to the checkout it was asked from: from the session worktree the push is written `git -C <worktree path> push <remote> <branch>` and the Step 3d `git-push-run` question names that worktree (`resolve/modes/push.md` §`WT_PUSH`). A plain `git push` there is refused by the guard.

Enter is the only addition; do not alter checkout, mutex or fingerprint logic. The push logic changes only in how the push is spelled and named in the approval.

## §Exit

End of run, after gates/push:

1. `git branch --show-current` (from worktree CWD).
2. `ExitWorktree(action="keep")` — returns session to original dir, leaves worktree + branch on disk. Never `remove`, never auto-merge. (`path`-entered worktrees are never auto-removed.)
3. Surface a `Worktree` block: `path` · `branch` · note: `` commits already pushed to the fork — worktree is disposable, remove with `git worktree remove` when done ``. If the push was skipped or blocked, state that outcome instead and preserve the unpushed commits.

## §Isolated spawns

A spawn that itself passes `isolation="worktree"` gets its own worktree and **cannot write into the session worktree** ("This path is in a different worktree"), nor into the main checkout ("Edit the worktree copy of this file instead of the shared-checkout path"). Hand it a path outside every checkout (`mktemp -d`, as resolve's `IMPL_DIR`), or take its result from its return envelope or its worktree branch (resolve Phase 2 commits there, then cherry-picks). Review dimension agents spawn without `isolation` and use the absolute `$RUN_DIR` in the invoking checkout.
