# OpenCode Rig — Git guardrails

[📖 OpenCode Rig README](../README.md)

How the permission hook decides what asks and what runs: the two domains, the Git grant, inspection and designed-write allows, forked pull requests and shipped command blocks. The short version is that anything that publishes or destroys asks, and routine work you can prove safe stays quiet.

| At a glance |  |
| -- | -- |
| Use when | A command asks unexpectedly, or you decide how strict the guard should be |
| Related | [Guardrail limits](guardrail-limits.md) · [Configuration](configuration.md) · [Permission reference](../src/resources/permissions-guide.md) |

______________________________________________________________________

## Git guardrails

![Git guardrails flow: ordered permission checks, then command classes that run, ask or stay blocked (animated)](../assets/images/git-guardrails-flow.svg)

This is the densest part of the reference, so here is the short version: the plugin asks before anything that publishes or destroys, and stays quiet for work it can prove is routine. The details follow.

The permission hook runs after configured rules and separates two domains.

- **Plugin-defined commands.** A command the plugin's own skills, roles or tools define — a shipped command block or parameterized template, a designed Git write, or positively proven inspection and verification — is proven end to end and allowed without a prompt.
- **Host protocol.** Everything else stays with the host's standard permission protocol: the hook preserves a host-resolved `allow` for unparsed non-Git code-execution and dynamic-shell forms below, so a saved **Approve always** approval or matching allow rule for those commands keeps working, while the guarded classes still escalate even over an allow. In the permissive parent session a command with no matching rule resolves to `allow`, so such an unparsed code channel also runs without a prompt by default; inside a role agent the `shell: *` ask still applies.

The hook never turns a configured `deny` into `allow`.

- Push, remote configuration, `gh` publication, package publishing, and container pushes always ask.

- Hard reset, forced clean, forced checkout, an implicit path checkout that would discard unstaged tracked changes, restore, stash drop, forced worktree removal, and recursive file deletion ask under Git guardrails.

- Rebase, amend, filter-repo, and replace always ask.

- A plain local shell commit asks when the hook cannot prove the shell context or there is no valid Git grant. A grant can preserve a host `allow` for a proven shell call.

- Standard mode also asks for Git and GitHub forms outside the literal command-and-option allowlist, including unreadable shell syntax that names either tool; a non-Git command outside the modelled grammar follows the host's resolved effect instead of being escalated by a blanket fallback.

- Strict mode classifies merge and cherry-pick as destructive-local rather than the standard unparsed-Git fallback; both modes ask even over a host allow.

- Configured rebase recovery allows and non-destructive clean forms still ask through that fallback.

### The host-defer residual

The narrowed fallback follows the host's resolved effect for non-Git grammar-modelled code-execution channels and dynamic shell forms:

- `python -c`/`node -e`,
- `awk 'BEGIN{system(…)}'`, `sed 'e …'`,
- `rg --pre` (including its abbreviations and `--hostname-bin`),
- `grep --open-files-in-pager`,
- `find -exec`, shells, Python heredocs, `for` loops and command substitutions,
- and a code-execution target behind an opaque or elevation launcher such as `sudo`, `doas`, `pkexec`, `gsudo`, `pfexec`, `dzdo`, `pbrun` or `please`.

When OpenCode resolved `allow` — from a matching rule, a saved **Approve always** decision, or the permissive parent default when no rule matches — the hook leaves it in place; when OpenCode resolved `ask`, the prompt remains.

In the permissive parent session a plain `python -c` or `for` loop therefore runs without a prompt by default unless a rule asks; inside a role agent the `shell: *` ask still prompts.

A form that names Git or GitHub, a parser-failure form, a project or verification tool such as `pytest`, `npm`, `make` or `pre-commit` (including a prefixed, wrapped or unsafe-argument form), and every guarded class still ask even when a rule allows it.

Two further classes follow the host's permissive parent default rather than a rig escalation:

- A non-Git, non-exec unmodelled write, such as `mkdir`, `dd`, `chmod` or `mv`.
- An exec carrier the grammar never modelled, such as `vim -c '!…'`, `emacs --batch --eval`, `ed` or `hub`.

Inside a role agent the `shell: *` ask still catches these forms, so they prompt there; the change is visible in the permissive parent session.

> [!IMPORTANT]
>
> This is deliberate: the classifier is a speed bump, not a security boundary, and sandbox or trust isolation is the real boundary for third-party code.
>
> A command it does not model is a host decision, not a rig grant. A host-resolved allow for a code channel proves the command shape, not the code it runs, so in the permissive parent session a plain interpreter or dynamic-shell command can run arbitrary project or system code without an approval prompt; tools the hook models as project or verification commands keep their own checks.

Only masked `gh auth status` forms qualify for automatic inspection. Journal redaction recognizes Basic and Bearer authorization values regardless of capitalization, including truncated values.

A grant is a single JSON file in the repository's common Git directory, outside version control and shared by every worktree.

Record it only after the user explicitly accepts that it covers local commits and excludes push, force, history rewriting, and destructive operations:

```text
rig_git_grant action=approve confirm="Approve always" scope_acknowledged=true
```

- Revoke it with `rig_git_grant action=revoke`.
- `rig_git_grant action=status` reports `granted`, `absent`, `invalid`, or `no-git`.
- A grant lasts 30 days or until revoked and stores the literal user confirmation, creation ID, physical common-directory binding, and creation and expiry times.
- A symlink, an unknown schema, an expired or differently bound record, or an incomplete older record counts as no grant and requires a fresh **Approve always** answer.
- Writers to the common Git directory remain trusted; the record is not cryptographically signed.
- One-time commit consent uses the runtime shell permission prompt, without an additional conversational **Approve** question.

### Inspection allow

A role agent declares a shell catch-all of `ask`, followed by shipped rules that allow matching commands.

With `inspection` on (the default), the hook can answer a host-resolved `ask` with `allow` when every resource in the event is positively proven read-only inspection or a configured verification form.

The proof is a positive program set plus two structural signals from the shell grammar:

- a `writes` signal for a redirect, a write-valued option (`sort -o`, `uniq` output, `find -fls/-fprintf`) or a Git write verb,
- and an `executes` signal for a shell, script interpreter or exec channel (`find -exec`, `rg --pre`, `grep --open-files-in-pager`).

Either signal rules out this allow for `git add`, `sort -o`, `sed -i`, `bash script.sh` and `python script.py`.

- A configured `deny` is final, one failing resource leaves the event to the rules, and `inspection: false` or `guardrails: off` disables the automatic allow.
- Code Mode `execute` events follow execution policy and never receive this inspection allow.
- The hook has no agent identity, so the allow applies to any `shell` event: in the parent session it only matters if you configured an `ask` for one of these forms. No agent-identity scoping is applied, because the host's `event.agent` value is not verified at runtime.
- The allow checks the command shape. Verification in a fetched worktree follows the trust and sandbox rules below.

#### Operands, Git reads and call matching

The shipped grammar also gained a `/dev/null` sink, marker data in `echo`/`printf`/`grep`, and `uv run pytest|ruff|mypy` identity. Stream duplication (`2>&1`, `>&2`, `1>&2`) is not a file redirect, and the closed numeric special parameters `$?`, `$#`, `$$`, `$!` (and their braced forms) are data; `$VAR`, command substitution, backticks and real file redirects still ask.

- An operand that resolves inside the effective directory — a contained `tests/../pyproject.toml` or an absolute path inside the tree — is admitted, while an escaping, home, Windows drive or UNC operand still asks.
- Operands are read with the grammar's quote-aware word model, so a quoted name with a space is judged as one path.
- An argument with an unquoted glob, brace, backslash escape or expansion asks, as does a reader option that opens paths no operand names (`grep -R`, `rg -L/--follow`, `find -L/-follow`, `ls -L`, `du -L`, `diff -r`, a checksum `-c` list). Every `diff` operand and `--to-file` value must resolve to an existing non-directory because comparing directories can open unnamed child paths. Under `all-sandbox` these reads are denied.
- A prefix assignment reaches the allow only when the grammar's small literal allowlist admits it (`CI=1 npm test` passes, `PYTHONPATH=... pytest` asks), and a reader or `git config --get` is inspection only inside the modelled grammar.

The hook's automatic inspection allow excludes Git reads that can print a configured remote URL or credential, including `git remote` with any argument (`-v`, `get-url`, `show`), `git var -l`, a wrapped Git read, and `git config --get` outside a small set of credential-free sections (`core`, `user`, `pull`, `push` and similar). The shipped `git var *` and `git config --get *` rules can still allow matching reads before the hook.

The inspection model also excludes Git metadata reads, including an operand that reaches a `.git` directory by name or through a link (`cat .git/config`, `head meta/config` when `meta` links there), and a recursive content search that would descend into one (`grep -r x .` or `grep -rn x` at the repository root, `rgrep`, `rg --hidden`, `rg -uu`). Under this model, a recursive `grep` over the whole checkout stays at `ask`.

The model admits `grep -r x src`, plain `rg x`, `find` and `ls -R` because they skip `.git` or print only names.

- A `.git` directory deeper inside a searched subdirectory (a vendored clone) is not looked for.
- A checkout whose `.git` is a pointer file to a separately named Git directory inside the tree is outside this check.

The hook matches each shell permission event to the host's tool call.

Automatic allows require the starting directory to resolve to the project root and a one-to-one text match between the full tool command's top-level statements and the host's permission resources after trimming.

- An omitted or extra statement leaves the context unproven, including when OpenCode omits directory changes, declarations or assignment-only statements.
- The hook judges an omitted `workdir` against the plugin location, while the host's experimental session-cwd feature can run the call elsewhere.
- An unproven shell context withholds the local Git grant, makes configured verification allows ask, and makes `all-sandbox` deny the event.

See [`src/resources/permissions-guide.md`](../src/resources/permissions-guide.md), "Hook-bound inspection allow".

### Designed Git writes

A review has to fetch a pull request into its own ref, create and remove a worktree under the host temp root, and the builder stages owned paths.

With `designedWrites` on (the default), the hook allows exactly those literal forms:

- `git fetch --no-tags --no-write-fetch-head --no-auto-maintenance <url> refs/pull/<n>/head:refs/rig-review/pr-<n>-<sha12>`,
- `git worktree add --detach <path> <sha40>`, `git worktree remove [--force] <path>` and `git worktree prune` for a path under `<host temp>/opencode/review-*`,
- and `git add` of literal relative paths with no option, `.`/`..`, glob or pathspec magic.

These literal forms are admitted ahead of the destructive class; a fetch with any other shape, a worktree outside that prefix, a compound command and a commit without a grant still ask.

The allow is independent of the guardrail mode, and `designedWrites: false` turns it off.

The hook also allows one designed write composed with inert inspection fragments, proving each top-level fragment on its own: the write must still be the whole designed form and every other fragment must pass the positive inspection model. A variable path or an unproven tail still asks.

`rig_review_prepare` bundles the review fetch and worktree add behind one consent.

- It records ownership of the verified fetch before adding a fresh worktree, so a failed add or repeated review can reuse the same ref when the repository URL, PR number and full head SHA match.
- An unowned ref blocks preparation.
- The tool generates every path and command literally; when the host temp root contains a space, the literal designed path cannot be proven, so it refuses before asserting anything.
- Point `TMPDIR` (or `TEMP`/`TMP` on Windows) at a space-free directory.

For staging, the hook resolves the selected files through Git, including tracked files matched by ignore rules. A protected path anywhere in that selection or a failed lookup prevents automatic approval. Configured denies apply to every designed Git write.

### Forked pull requests

A pull request from a different repository is third-party code; one from a branch in the same repository is your own code. The review records `isCrossRepository` and the head repository before any verification and treats an unknown value as a fork.

- `all-sandbox` routes workflow verification through `rig_sandbox`, including same-repository PRs and your own checkout.
  - `rig_gate` can still detect gates.
  - A matching `rig_sandbox` call on the active run’s project root records its gate result when the copied scope matches, the network is off and the image matches the configured pin, or a supplied digest pin if none is configured.
  - Pass the configured command as literal argument tokens or use `["sh","-c","<configured command>"]` for shell expressions.
  - Failed and unavailable checks never count as passes.
  - Host gate and script execution refuse, and the permission hook applies to shell and Code Mode `execute` events even with `inspection` or `guardrails` off.
  - Shell events for proven inspection and eligible designed Git writes can proceed subject to configured permissions.
- Under `fork-sandbox`, a forked PR runs through `rig_sandbox` first.
  - For a review worktree, the tool extracts a `git archive` of the authorized commit with `tar`.
  - The archive honors `export-ignore` and `export-subst` from the commit and from the repository-local `$GIT_DIR/info/attributes` file, which is outside the commit.
  - The container copy excludes Git metadata and credential-shaped files (`.env*`, keys, `.ssh`, `.npmrc`).
  - Verification runs in a digest-pinned image such as `python@sha256:<64 hex>` with CPU, memory and process caps.
  - A dependency-fetching test needs `network: true`.
  - Follow the receipt's `disposition` and `next_action` to record the result, use existing host authority, ask for trust, or mark the check incomplete.
  - The receipt is returned inline even if its file cannot be written.
  - The authorization is bound to the worktree's HEAD commit and directory identity: the receipt records that `commit`, and a worktree moved to another commit or replaced at the same path while the prompt was pending is refused as `not-run:setup`.
  - A review worktree with an unreadable HEAD cannot be authorized.
- The shell hook requires a proven project-root context for automatic host verification.
  - `rig_trust` records the literal **Trust this PR** answer for a review worktree with a verifiable commit when host verification, inspection and guardrails are enabled.
  - Trust lasts up to 24 hours while the resolved worktree path and HEAD match, including a worktree re-created at the same path and commit.
  - A declined or unanswered request leaves the check incomplete.

Code Mode `execute` events carry no recorded shell call for the hook to verify. `all-sandbox` denies all Code Mode `execute` events. In other execution modes, Git guardrails make a plain commit ask even with a valid local Git grant.

### Shipped command blocks

The workflows publish a small number of literal command blocks (a `git status --porcelain` before reading the tree, a `git diff --stat | tail -n 20` summary, and similar).

With `blueprint` on (the default), the hook allows a command whose every top-level fragment is an exact block in the shipped manifest, after normalization of unquoted trailing whitespace, comments and blank runs.

- Quoted bytes are preserved, and a carriage return, including in CRLF, makes the block ineligible.
- The whole-block digest is kept for audit, and only `kind: "command"` entries are looked up, so a compound is allowed only when each fragment is shipped.
- A block with a runtime value, a heredoc, an unterminated quote or a line continuation is skipped at build time and asks at run time.
- The hook also requires the shell context described above.
- A modified fragment, a partial compound or an always-ask class still asks.
- A configured `deny` stays binding.
- `blueprint: false` turns the allow off, and `blueprint-manifest.test.ts` keeps the manifest byte-derived from the published blocks.

Nothing in this plugin pushes, tags, or publishes. Release and publication remain human-owned.
