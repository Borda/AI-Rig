# Foundry — Git and GitHub approvals

[📖 Foundry README](../README.md)

How foundry gates local Git operations, pushes and GitHub writes made through `gh`, so you stay the one who approves what gets committed, pushed or posted.

<a id="-git-and-github-approvals"></a>

## 🔐 Git and GitHub approvals

| At a glance |  |
| -- | -- |
| Owner | Foundry alone ships the git/gh guards, approval records and one-time tokens |
| Recorded by | `approval-guard.js`, from your actual answer to a question |
| Gates | Plain commit, every push, every GitHub write through `gh` |

Foundry alone ships the git/gh guards, approval records and one-time tokens. Each approval is recorded by the `approval-guard.js` hook from your actual answer to a question.

### Inspection limits

- Commands naming git or gh that cannot be inspected within the parser's size, nesting or time bounds ask for permission. This includes lexer failures and dynamically built command words.
- A command naming neither also asks when its program word cannot be read, as in `${x:=ls} -l`.
- Readable force pushes are blocked; the accepted limit is a slow-host branch-substitution inspection deadline that can downgrade that block to an ask.
- Alias-of-config inspection uses the same bounds.
- `gh config set` requires approval, and browser/watch flags are excluded from automatic read approval.

### Blueprint hook

The blueprint hook matches command text from its manifest and preserves whitespace and blank lines inside quoted arguments in the digest. For loader-rendered fragments it binds the source template to its recorded digest, renders only the validated owning-plugin bootstrap path, then matches the rendered command. Changes to quoted values and command forms outside the generator's admitted grammar use normal permission checks. Each helper block resolves and exports `PLUGIN_ROOT` before calling `python "$PLUGIN_ROOT/bin/<helper>.py"`.

### Local Git operations

| At a glance |  |
| -- | -- |
| Asks | One question, for a plain commit only |
| Needs no question | Staging, a local merge with its merge commit, cherry-pick and branch/worktree prep |
| Standing grant | `claude-git-approval.json` in git's common directory |

A plain commit needs authorization and asks one question (every other local Git operation, such as staging, a local merge with its merge commit, cherry-pick and branch/worktree prep, runs with no question):

- **Approve** — this operation only
- **Approve always** — this operation, plus a standing grant for this project
- **Decline** — skip this commit; leave changes as they are

How the standing grant works:

- The hook records an Approve always answer in `claude-git-approval.json` inside git's own common directory (`git rev-parse --git-common-dir`): once per project, applies to every worktree, never tracked or checked out by git.
- The question's Approve always option tells you that it persists, what it covers and how to revoke it.
- While a grant passes the rule's check (`node <foundry>/hooks/commit-guard.js --check-grant`: a regular, non-linked file with the expected version, scope and answer, in the session project's own common directory):
  - Later sessions skip the question for task-scoped non-destructive local operations.
  - Committing the agent's own completed task is then the default on completion.
- The reply that commits states `grant .git/claude-git-approval.json@<created_at>` or `no grant`.
- Without a grant or an active skill workflow, the question is asked.
- The hook blocks direct writes to approval record paths, including named output redirects and writes into `.git`. Its inspection covers named paths. The rule also applies to indirect writes through a patch, script or archive.
- Revoke with `rm "$(git rev-parse --git-common-dir)/claude-git-approval.json"`.

> [!IMPORTANT]
>
> A grant never covers push (asked every time), force operations, history rewriting or destructive recovery. A checkout under review gains nothing from it. Your narrower instructions (no commit, leave unstaged, read-only, wait) still win. Spawned subagents, teammates and bridge children never use it.

### Push

| At a glance |  |
| -- | -- |
| Question | `git-push`: **Approve** (this push, once) or **Decline** |
| Token | `claude-push-approval.json` (or a slot beside it), single use, 15 minutes |
| Run-wide variant | `git-push-run`, asked once by `/oss:resolve` |

Every push asks its own question, `git-push`: **Approve** (this push, once) or **Decline**. The question shows the branch, the target and the command the agent will run.

Token handling:

- Approve makes the hook record a single-use token in the git common directory, named `claude-push-approval.json` or a slot beside it.
- It binds the branch, HEAD and configured remote in your question and expires after 15 minutes.
- Approve replaces and Decline cancels only the same question's token in the same session.
- Each scope can hold eight pending tokens. A full scope refuses another approval.

Checking and spending:

- `commit-guard.js` checks your transcript answer and spends one matching token.
- Only the session in which you gave a single-use approval, push or `gh`, can spend it; a fork of that session or any other session has to ask you again.
- A push with no remote operand must resolve to the configured remote in the question.
- If one call gets delivered twice, replay uses the same claim across the one-off and run scopes.
- Only one of two parallel calls can spend a given token, and spawned agents cannot spend it.
- Each shell-text inspection phase has a one-second budget that excludes Git discovery time, so slow Git subprocesses do not invalidate an otherwise readable push.

Shape of the push:

- The push must run from the checkout itself (or as the worktree push below), be the only push in its command, and have no commit, reset or checkout beside it.
- A second push, a new commit or another branch needs a new Approve.

Worktree push:

- A worktree of the project that the session is not in is pushed without `cd`, as `git -C <absolute worktree path> push <remote> <branch>`:
  - One `-C`, on the one push, its directory one literal absolute path (no space, quote, backslash, glob or variable; on Windows with forward slashes) inside a checkout of this project.
  - The question shows that command, and the token then holds that worktree's branch and HEAD; a current-branch substitution is not read there, so the branch is written out.
  - A worktree push needs your explicit selection: it runs only on an approval whose question showed that worktree (`git-push`, or the `git-push-run` push span), never on one that named no worktree or another.

> [!WARNING]
>
> No Approve covers deleting a remote branch, `--prune`, `--all`, `--tags`, another branch or ref, a URL, path or variable destination, `cd`, `env -C`, `sudo -D`, `chroot`, `--git-dir`, `--work-tree`, any other `-C` use, `send-pack`, `http-push` or `subtree push`: the agent gives you the command to run yourself.

Exceptions and cleanup:

- One exception to a question per push: `/oss:resolve` asks once at its start, `git-push-run` (**Approve** / **Decline**), naming one `git push <remote> <branch>` and the PR head commit id.
  - Approve records `claude-push-run-approval.json`, valid 12 hours; one push of that branch to that remote then runs while HEAD descends from that head, so the run does not ask again.
  - Every other rule above still holds.
  - A run approval may name a worktree in its push span, as `git -C <absolute worktree path> push <remote> <branch>`; `/oss:resolve` itself pushes from the lead's own checkout and names none.
- A dry run (`--dry-run`) needs no approval. Force pushes stay forbidden even with a token.
- SessionStart and `/clear` remove only the pending tokens and spent claims owned by the hook's session. A compaction, automatic or typed as `/compact`, removes nothing: the session goes on, so a run approval and any pending token keep their own expiry. If the scope's reservation is busy, cleanup leaves those records in place.

### GitHub writes through `gh`

| Command class | Question | Token file |
| -- | -- | -- |
| Other `gh` writes | `gh-write` | `claude-gh-write-approval.json` |
| CI run actions (`gh workflow run`, `gh run rerun`, `gh run cancel`) | `gh-run` | `claude-gh-run-approval.json` |
| `gh api` writes | `gh-api` | `claude-gh-api-approval.json` |

GitHub reads through `gh` run without a question. Inline GraphQL queries can include comments, fragments and strings. Unreadable query text and ref-update bodies, and non-false force arguments on writes, are blocked.

Each GitHub write command asks a `gh-write` question (a CI run action asks `gh-run` and a `gh api` write asks `gh-api`, below) with **Approve** (this exact command, once) or **Decline**.

- Related replies and resolutions can share one aliased GraphQL mutation.
- When separate commands are needed, the agent asks up to four questions per call and spends or revokes the tokens before the next batch.

`gh-write`:

- The question names the command once in an inline code span. Approve makes the hook record a single-use token, `claude-gh-write-approval.json`, holding that command for 15 minutes.
- `gh-write-guard.js` allows the approved text once as the whole Bash command, after checking that its files still match the approval. This includes option-shaped file operands.
- Ambiguous Windows paths and `gh repo create --source` require a separate publication route because the token cannot bind that input.
- The same replacement, scoped Decline, eight-slot limit and session cleanup rules apply to `gh-write` tokens.

`gh-run`:

- CI run actions (`gh workflow run`, `gh run rerun`, `gh run cancel`) start, repeat or stop compute and post no text, so they ask their own `gh-run` question (**Approve** / **Decline**) and use their own single-use token, `claude-gh-run-approval.json`, with the same 15-minute, eight-slot and cleanup rules.
- The guard picks the gate from the command; neither token covers the other's commands, and `gh workflow enable|disable` and `gh run delete` stay `gh-write`.
- The question names the workflow or run, the ref and every input, and shows no body; a file-backed input (`-F key=@file`) has its text shown before the question, as for `gh-write`.

`gh-api`:

- `gh api` writes (a method other than GET, `-f`/`-F` fields without an explicit GET, `--input`, a GraphQL mutation, including the routes that dispatch, rerun or cancel CI runs) ask their own `gh-api` question (**Approve** / **Decline**) and use their own single-use token, `claude-gh-api-approval.json`, with the same 15-minute, eight-slot and cleanup rules.
- `gh api` reads stay free, except a `-F` GraphQL query holding a gh placeholder (`{owner}`, `{repo}`, `{branch}`, `:owner`, `:repo`, `:branch`), which gh expands before it sends: it is no read and no approvable write, so it is blocked like a force update (pass the value as a typed variable, `-F owner='{owner}'`).
- A file operand that is a named pipe or device cannot be bound, so such a command records no approval.
- The question names the method and endpoint and shows every field and body file before it asks. No token covers another's commands.

Other rules:

- Outside a git repository nothing is recorded, so you run the command yourself.
- Claude Code still applies a settings deny rule after a hook allows a call, so the plugins no longer ship gh write deny entries. Re-run `/foundry:setup` once to remove the ones an earlier setup merged.

#### Pull request footer

- Pull request bodies Claude drafts end with an italic note, `*🐰 Built with AI help from **[AI Rig](https://github.com/Borda/AI-Rig)**, the open-source agent setup I use. If it saved you time, a ⭐ helps others find it.*`, set off by a `---` line unless the body already ends with another footer, replacing the host's default Claude Code footer; the footer sits in the body you approve.
- A release PR body that ends with the `Drafted by /oss:release` line of its draft keeps that line as its only footer.
- Set `AI_RIG_FOOTER=off` in the `env` block of Claude Code settings to omit it.
- `gh-write-guard.js` enforces the note: a `gh pr create`, `gh pr new` or `gh pr edit` whose `--body-file` or `--body` body does not end with it is blocked before your approval is spent, so a body drafted after the rule was lost, for example following a `/compact`, cannot go out with the host's footer.
- Not checked: `--fill`, `--template`, stdin, a body file the hook cannot open by its literal path (absent, `~`, `$VAR`, a Windows Git Bash `/c/...` path) and `gh api` pull request writes.
- An empty body file or a body path that is no regular file is blocked.

> [!NOTE]
>
> Single-use approvals take an exclusive reservation in the git common directory while a token is validated, spent, replaced or revoked. Concurrent calls wait at most one second, then deny if it remains busy. If a hook crashes, stop active hooks before manually deleting the scope's `<token-file>.spent-lock` from the git common directory. The hook protects named token slots, claims, reservations, writer temp files and transcripts, including as output redirection targets.

See also: [Foundry — how it works](how-it-works.md) · [Foundry — configuration-maintenance skills](skills-maintenance.md) · [Foundry — workflow skills](skills-workflow.md) · [Foundry — agents reference](agents.md) · [Foundry — rules and configuration](rules-and-config.md) · [Foundry — troubleshooting](troubleshooting.md) · [Foundry — plugin reference](reference.md)
