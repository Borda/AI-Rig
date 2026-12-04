<!-- file: worktree-isolation.md — consumers: plugins/cc_oss/skills/resolve/SKILL.md -->

# Worktree isolation (`--worktree`) — /oss:resolve

Opt-in. Offload the run into an isolated git worktree so the caller's working tree + branch are never touched. Gated on `WT_ENABLED=true`; flag absent → run in main tree as today.

Base = current `HEAD` (deterministic). Do NOT lean on `EnterWorktree(name=…)` alone — its default `worktree.baseRef` is `fresh` (branches from `origin/<default>`), wrong base. Create off `HEAD` explicitly, enter by `path`.

## §Enter

Run right after flag parsing, before any checkout / agent spawn / report dir creation.

1. Gate:

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WT_ENABLED < "${TMPDIR:-/tmp}/oss-<skill>-worktree-${CSID}" 2>/dev/null; [ "$WT_ENABLED" = "true" ] || WT_ENABLED=false
```

`WT_ENABLED` != `true` → skip this file.

2. Guard already-in-a-linked-worktree — the block compares absolute `--git-dir` with `--git-common-dir`: equal in the primary checkout, subdirectories included; different only in a linked worktree. Prints `⚠ already in worktree — --worktree no-op` → it set the gate to `false`; skip rest of §Enter, continue.

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
WT_PREFIX="oss-<skill>"
case "$WT_PREFIX" in *'<'*'>'*) echo "! BLOCKED — unsubstituted placeholder in $WT_PREFIX"; exit 1;; esac
_GIT_DIR=$(git rev-parse --path-format=absolute --git-dir) && _COMMON_DIR=$(git rev-parse --path-format=absolute --git-common-dir) || exit 1
if [ "$_GIT_DIR" = "$_COMMON_DIR" ]; then
    echo "primary checkout — create the worktree"
else
    printf '%s\n' false > "${TMPDIR:-/tmp}/${WT_PREFIX}-worktree-${CSID}" || exit 1   # later steps read gate: no worktree entered
    echo "⚠ already in worktree — --worktree no-op"
fi
```

3. Create off HEAD + persist main-tree root (for §Deliverable / restore), then enter:

```bash
# timeout: 15000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
WT_NAME="oss-<skill>-<slug>"      # slug: PR number, or report basename
case "$WT_NAME" in *'<'*'>'*) echo "! BLOCKED — unsubstituted placeholder in $WT_NAME"; exit 1;; esac   # before any write
git rev-parse --show-toplevel > "${TMPDIR:-/tmp}/oss-<skill>-orig-root-${CSID}"
_PRIMARY_ROOT=$(git rev-parse --show-toplevel) || exit 1   # kept when common dir has no checkout parent (submodule, separate git dir)
_COMMON_DIR=$(git rev-parse --path-format=absolute --git-common-dir) && [ "$(git -C "${_COMMON_DIR%/*}" rev-parse --path-format=absolute --git-dir 2>/dev/null)" = "$_COMMON_DIR" ] && _PRIMARY_ROOT=${_COMMON_DIR%/*}
WT_ROOT="$_PRIMARY_ROOT/.worktrees"   # primary checkout, not cwd or a linked checkout: never nests
mkdir -p "$WT_ROOT" && { [ -f "$WT_ROOT/.gitignore" ] || printf '*\n' > "$WT_ROOT/.gitignore"; } || exit 1   # self-ignoring: no project .gitignore entry needed
WT="$WT_ROOT/$WT_NAME"
git -C "$_PRIMARY_ROOT" check-ignore -q "$WT" || echo "⚠ $WT_ROOT/.gitignore does not ignore new trees — add a '*' line, else git add -A stages them"
git worktree add -b "$WT_NAME" "$WT" HEAD || exit $?   # branch off HEAD, not origin/default; failed add → no marker on a foreign path
WT_GITDIR=$(git -C "$WT" rev-parse --absolute-git-dir) && touch "$WT_GITDIR/ai-rig-managed" || echo "⚠ ownership marker not written — automatic sweeps will keep this tree"   # .worktrees is shared: sweeps reclaim only marked trees
echo "$WT" > "${TMPDIR:-/tmp}/oss-<skill>-wt-${CSID}"   # final path, read by EnterWorktree below
```

> `add` fails `already exists` → append a disambiguator to `<slug>` (changes branch **and** path), retry once. Never check or ask about other worktrees up front — they don't block this run. **Only if the retry still fails**, run the report (deletes nothing):

```bash
# timeout: 30000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" worktrees --include-orphans
```

> Exit 0 (nothing reclaimable) or exit 2 (environment error) → leftovers aren't the cause; print the `git worktree add` error, stop. Exit 1 but the `add` error names none of the listed paths or branches → leftovers aren't the cause; print the error, stop. Exit 1 and the error names a listed path or branch → Write the full list and the `add` error to `.temp/worktree-leftovers.md` first; print them once as the last reply text before invoking `AskUserQuestion`, as normal Markdown. The question text carries the leftover count, the `add` error headline and `→ .temp/worktree-leftovers.md`, at most 6 plain lines (target 600 characters, hard cap 1,500), no table, pipe layout or code fence. Both options carry a label and a one-line description, no `preview` — never offer removal of an unseen list: (a) **Stop** — keep everything, end the run · (b) **Remove them and retry** — run the block below in this turn, retry the create once. That retry fails too → print the error, stop; never loop back to the report. Removing a worktree deletes a directory tree, so never run the `--apply` form without that answer.

```bash
# timeout: 30000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/heal_git_artifacts.py" worktrees --include-orphans --apply
```

> Candidates are only clean, registered-or-orphaned, ≥14-day-old `agent-*`/`oss-*` trees; under the shared `.worktrees/` only trees carrying the `ai-rig-managed` marker the create block writes, so unmarked ones, orphans included, are listed `unmarked` and kept. Both calls pass `--include-orphans`, so the approved list and the removal cover the same unregistered dirs; symlinks are never followed or removed. Work is reported and kept at any age: uncommitted or untracked files, ignored files other than rebuildable caches, nested worktrees, commits made there on no branch, remote or tag; `dev-*` and hand-made names are never candidates. Lock healing (`oss:resolve` Step 8) is unconditional and unaffected.

4. `EnterWorktree(path=<final $WT from `${TMPDIR:-/tmp}/oss-<skill>-wt-${CSID}`>)` — the possibly disambiguated path, never the original slug — session CWD now the worktree.

## Historical review entry — superseded

The branch-based review entry below is historical and must not be executed. `/oss:review` uses its SKILL.md §Worktree isolation contract: a detached PR-head worktree, final report path and detached SHA, and `ExitWorktree(action="keep")` before follow-up.

```bash
# timeout: 5000
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _ORIG_ROOT < "${TMPDIR:-/tmp}/oss-review-orig-root-${CSID}" 2>/dev/null || _ORIG_ROOT="$(pwd)"
```

Prefix `REPORT_DIR` with `$_ORIG_ROOT` (absolute). `$RUN_DIR` (`.temp/`) handoffs may stay in the worktree. Review reads the PR diff as usual (`gh pr diff` is remote — CWD-independent).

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

A spawn that itself passes `isolation="worktree"` gets its own worktree and **cannot write into the session worktree** ("This path is in a different worktree"), nor into the main checkout ("Edit the worktree copy of this file instead of the shared-checkout path"). Never give such an agent a deliverable path inside the session worktree — `$RUN_DIR` under `.temp/` included. Hand it a path outside every checkout (`mktemp -d`, as resolve's `IMPL_DIR`), or take its result from its return envelope or its worktree branch (resolve Phase 2 commits there, then cherry-picks). Review dimension agents spawn without `isolation`, so they write `$RUN_DIR` in the session worktree directly.
