## Worktree placement

<!-- policy-sibling: plugins/cc_foundry/rules/claude-config.md (§Worktree Placement), plugins/codex-rig/assets/AGENTS.md (§Work Handover, Default rules), plugins/codex-rig/shared/global-baseline-details.md (§Named worktrees) -->

> OpenCode-specific extension of the global instructions.

- Worktrees created by name go in `<repo>/.worktrees/<name>`, never beside the repo, unless the user or the project names another place. `<repo>` is the primary checkout, also when you start from a linked worktree. It is the current toplevel when the directories `git rev-parse --git-dir` and `git rev-parse --git-common-dir` print, each read from the current directory when relative, are the same. Otherwise it is the first `worktree` entry of `git worktree list --porcelain -z`, only when that path is a work tree whose git dir is that common dir. In any other case, such as a bare repository, a separate git dir or `core.worktree`, do not create the tree: ask where it should go. When `<repo>/.worktrees/.gitignore` is missing, write it holding `*`. Tool-owned run trees stay where their tool puts them.
- Remove your own tree once its branch is merged or dropped. Removal deletes ignored files without warning: list them first by running `git status --short --ignored --untracked-files=normal` inside the tree, and keep anything wanted. Never `--force` over uncommitted work. For a tree another owner created, ask before removing it.
