# Permission reference

> Ship this file with the package so the approval rules can be read before the plugin is installed, not only after it has already changed a session.

The permission hook runs after the rules OpenCode has already resolved. It works in two domains: a command the plugin's own skills, roles or tools define — a shipped command block or template, a designed Git write, or positively proven inspection and verification — is proven and allowed without a prompt; everything else follows the host's standard permission protocol, with the hook preserving a host-resolved `allow` for unparsed code-execution and dynamic-shell channels below and escalating its guarded classes and Git-named fallback; it never turns a configured `deny` into `allow`. The ruleset this package ships is a separate thing: ordinary OpenCode configuration that you read before it is merged, with `ask` and `allow` entries the host resolves the same way it resolves your own rules.

## Shipped rules

[`permissions.json`](permissions.json) holds the ruleset that `opencode-rig init` merges into your configuration, that `opencode-rig check` reports on, and that `opencode-rig print-config` prints.

### Rules that stop

| Rule | Effect | Why it is here |
| -- | -- | -- |
| `git push*` | `ask` | Publication is human-owned. Bare `git push` and any refspec both stop. |
| `git reset --hard*` | `ask` | Discards staged and working-tree changes without recovery. |
| `git clean*` | `ask` | Deletes untracked files. The whole class stops, `git clean -n` included. |
| `git rebase*` | `ask` | Rewrites commits that other branches may already contain. |
| `* --output=*` | `ask` | `git log`, `git show`, and `git rev-list` write a file when they are given `--output=FILE`. |
| `* --output *` | `ask` | The same option in the space-separated form. |
| `* --pre *` | `ask` | `rg` runs an arbitrary program before the search when it is given `--pre <command>`, and an option may follow another option, so the rule names the option in any position. |
| `* --pre=*` | `ask` | The same option in the equals form. |

The four rules that name no command are the two `--output` rules and the two `* --pre` rules. The `--output` rules exist because `git log --output=FILE`, `git show --output=FILE`, and `git rev-list --output=FILE` each create that file, and the read-only allowlist below would otherwise match them. The `--pre` rules cover the one executing option of the `rg *` allow; they name no command because `rg --passthru --pre <command>` is the same option after another one, and any command line that contains the space-delimited `--pre` token asks, not only `rg`. All four sit after the allows they override, so the last matching rule is the one that asks: a read-only command that accepts `--output` or `--pre` asks instead of writing or executing silently.

A rule of your own still wins over them, exactly as it wins over every other shipped rule: the shipped rules are inserted ahead of yours in the file you are merged into.

### Rules that allow

| Rule | Effect | Why it is here |
| -- | -- | -- |
| `git rebase --abort` | `allow` | Configuration allows recovery; the hook still asks through its unparsed-Git fallback. |
| `git rebase --continue` | `allow` | Configuration allows recovery after resolving a conflict; the hook still asks. |
| `git rebase --skip` | `allow` | Configuration allows dropping the current patch; the hook still asks. |
| `git rebase --quit` | `allow` | Configuration allows abandoning the rebase state; the hook still asks. |

The four `allow` entries override the blanket `git rebase*` configuration rule for recovery. The hook still asks because these forms are outside its literal Git allowlist. OpenCode resolves the last matching rule, so they must stay after `git rebase*`; the ordering is documented in the [OpenCode v2 permission documentation](https://opencode.ai/v2/docs/permissions/).

A plain local commit is deliberately absent. `git commit` is governed by the guardrail hook instead of a blanket rule, so a recorded grant can take effect; adding `git commit*` here would pin every commit to `ask` and make the grant useless.

## The read-only shell allowlist

Every rule below is `allow`, and every one of them names a command whose own arguments only read; the channels below list the effects no rule can see. They exist because each role agent ships its own `shell: *` catch-all that asks, so without them every inspection command in a role agent stops for an answer.

The list lives in one place. `opencode-rig init` appends the shipped ruleset to each role agent, after that agent's own rules, so the list cannot drift per agent and a command that is not on it still asks. The shipped order is kept, so the `rg --pre` and `--output` asks land after the allows they override and an agent resolves `git log --output=FILE` or `rg --pre cat` to `ask` as well.

Git inspection:

```text
git show *
git log *
git status *
git diff *
git blame *
git rev-parse *
git rev-list *
git ls-files *
git ls-tree *
git cat-file *
git describe *
git shortlog *
git show-ref *
git for-each-ref *
git merge-base *
git check-ignore *
git check-attr *
git count-objects *
git worktree list *
git stash list *
git config --get *
git var *
```

File and text inspection:

```text
cat *
head *
tail *
grep *
rg *
wc *
cut *
tr *
comm *
cmp *
diff *
nl *
basename *
dirname *
realpath *
which *
type *
stat *
file *
du *
df *
date
ls *
pwd *
jq *
shasum *
sha256sum *
uniq *
echo *
printf *
```

A command whose wildcard also admits a writing or an executing form is not on the list: `git grep` (`--open-files-in-pager=<command>` executes a command), `git remote -v` (git accepts `-v` before a mutating subcommand), `sort` (`-o FILE`), `tree` (`-o DIR`), `sed` and `awk` (`-i`, or a redirection inside the program), `find` (`-exec`, `-delete`), `tee`, `xargs`, `env`, and every interpreter or package manager. The Git families `git branch`, `git tag`, `git stash`, `git config`, and `git remote` are excluded for the same reason: their wildcard also matches their mutating forms. Two read-only forms of those families are on the list because their wildcard cannot reach a mutating form: `git stash list *` and `git config --get *`. `git pull` and `git fetch` write to the repository.

`git diff` and `rg` are on the list with their known writing or executing options closed by a later `ask`: `git diff --output=FILE` is stopped by the `* --output=*` rules, and `rg --pre <command>` and `rg --pre=<command>` are stopped by the `* --pre *` and `* --pre=*` rules before them, in any position. Those two patterns require a single space between `--pre` and its value; a tab-separated spelling is outside the rule and is left to the hook. `git diff --no-index <a> <b>` reads two arbitrary paths and a configured textconv or external driver still runs (see the channels below); the hook asks for the literal driver options but cannot see a driver configured for a path. Neither option reorders past its stop: the last matching rule wins.

`date` is on the list without a wildcard on purpose: GNU `date -s` sets the system clock on Linux, so only the bare command is allowed and `date -u` still asks.

## Workflow execution allows

The rules below are `allow` too, but they are a different class from the inspection list: they run project-defined code, so they can execute whatever the repository's test, lint, or package script contains. They are here because every shipped workflow needs them, they are reviewed in this file before `init` writes anything, and asking again in each project only blocks the same work. They are inserted before the trailing `ask` rules, so no `--output` or `--pre` form becomes quiet through them.

| Rule | Effect | Why it is here |
| -- | -- | -- |
| `pytest *` | `allow` | The review, investigation, and remediation workflows reproduce a reported failure or check a claim with the project's test runner. |
| `python -m pytest *` | `allow` | The same runner through the interpreter. |
| `python3 -m pytest *` | `allow` | The same runner through the Python 3 launcher. |
| `py -m pytest *` | `allow` | The same runner through the Windows launcher. |
| `.venv/bin/python -m pytest *` | `allow` | The same runner in a project virtual environment, the documented form in this repository. |
| `.venv/bin/python3 -m pytest *` | `allow` | The same runner through the versioned interpreter name a virtual environment also provides. |
| `.venv/Scripts/python.exe -m pytest *` | `allow` | The same runner in a native Windows virtual environment. |
| `npm test` | `allow` | The JavaScript test gate detected from `package.json`. |
| `npm run test` | `allow` | The same gate in its `run` spelling. |
| `npm run lint` | `allow` | The JavaScript lint gate detected from `package.json`. |
| `npm run typecheck` | `allow` | The JavaScript typecheck gate detected from `package.json`. |
| `npm run check` | `allow` | An aggregate check script. |
| `make test` | `allow` | The Makefile test gate detected by `rig_gate`. |
| `make lint` | `allow` | The Makefile lint gate detected by `rig_gate`. |
| `make typecheck` | `allow` | The Makefile typecheck gate detected by `rig_gate`. |
| `npm pack --dry-run` | `allow` | The release workflow's package check; `npm pack` without `--dry-run` still asks. |

> Acceptance: these entries can run project code. Read the list before installing; if a project must not run code from its own checkout, remove the entries you do not want. They never cover `git push`, a Git write, a history rewrite, a destructive operation, a package publication, or a form outside the listed prefix. An allowed script can also write: a test target may emit coverage or caches, and a project that defines `test` to format will format. Formatter, build and pre-commit-hook grants are deliberately absent because their normal job is to rewrite the working tree.

> The `pytest` grants are hook-bounded: the rule names a prefix and the hook checks the arguments. With `guardrails: off` the hook does not run, so `pytest --basetemp=<dir>` (pytest deletes that directory) and `pytest -p` or `-c` (load a plugin or configuration) are no longer bounded. The literal cache-plugin disable pair `-p no:cacheprovider` is modelled and admitted with the hook on; every other `-p`/`-c` form still asks. Keep the hook on for these forms; the `exact` rules (`npm test`, `npm run <script>`, `make <target>`, `npm pack --dry-run`) have no tail to bound.

`npx <tool>` can download and then run a package, so the workflows use `npm test`, `npm run <script>`, `make <target>`, or the project interpreter instead. `.venv/bin/python *` (any script) is broader than the gate needs and stays asking; only the `-m pytest` form is listed. Raw `.venv/bin/ruff`, `mypy`, `uv run <tool>`, and `npm --prefix <dir> run <script>` stay asking in a role agent: their option tails cannot be bounded by a rule, and the workflows use `make lint`, `make typecheck`, `npm run <script>` after a `cd`, or the gate instead. `npm run format`, `make format`, `npm run build`, and `pre-commit run --files` are not granted to a role agent at all; they run through `rig_gate` in the parent, where the gate approval covers them.

### Hook-bound inspection allow (default on)

The option `inspection: false` turns off one hook allow; the default is `true`. Each role agent declares `shell: *` → `ask` before the shipped rules. When the host resolves a command to `ask`, the hook can allow it if it proves the command is inspection or a configured verification form. A configured `deny` is final; `guardrails: off` disables the allow with the rest of the hook.

- **Positive model, not a denylist.** The command must be inside the shell grammar and its program must be in a shipped positive set: the read-only readers (`cat`, `head`, `tail`, `grep`, `sed`, `sort`, `find`, `ls`, `wc`, `cut`, `tr`, `comm`, `cmp`, `diff`, `nl`, `basename`, `dirname`, `realpath`, `stat`, `file`, `du`, `df`, `date`, `pwd`, `jq`, `shasum`, `sha256sum`, `uniq`, `echo`, `printf`, `rg`, and the additions below), a read-only Git verb, a read-only `gh` view, or the verification family (`pytest`, an environment-prefixed `python -m pytest`, `uv run pytest|ruff|mypy`, `npm test`, `npm run test|lint|typecheck|check`, `make test|lint|typecheck`). A program outside the set asks.
- **Structural write and exec refusal.** The grammar exposes two signals on every classification: `writes` for an output redirect, a write-valued option (`sort -o`, `sort --output=`, `uniq` output, `find -fls/-fprintf/-fprint/-fprint0`, a Git write verb) and `executes` for a shell, script interpreter or exec channel (`find -exec/-ok/-execdir`, `grep --open-files-in-pager`, `rg --pre`). Either signal makes the allow refuse. `git add`, `sort -o`, `sed -i`, `bash script.sh` and `python script.py` therefore stay prompts even though some of them classify as `other`.
- **Grammar gaps this closes.** `2>/dev/null` (and `/dev/stdout`, `/dev/stderr`) is a supported sink, and stream duplication (`2>&1`, `>&2`, `1>&2`) is not a file redirect; a word made only of `=` is data in a data command (`echo ====`, `grep ==== file`); the closed numeric special parameters (`$?`, `$#`, `$$`, `$!` and their braced forms) expand to digits only and stay data (`echo "exit=$?"`); `uv run pytest|ruff|mypy` resolves to the inner tool; an environment-prefixed command reaches the allow only when every prefix assignment passes the grammar's small literal allowlist (`CI`, `NODE_ENV`, `PYTHONDONTWRITEBYTECODE` and similar), on every route including `npm test -- <args>` and `uv run python -m pytest`, so `PYTHONPATH=... pytest` or `FOO=1 rg x` asks. `/dev/tty`, a general `=`-prefixed word, `$VAR`, a command substitution, a backtick and `uv run python script.py` still ask.
- **Operands are the words the shell passes.** Operands are read with the grammar's quote-aware word model, never split on whitespace, and each must resolve inside the effective directory, through symlinks and junctions. An argument with an unquoted glob (`*`, `?`), a brace, a backslash escape or an expansion asks, because the paths it reaches are not its spelling; so does a reader option that opens paths no operand names (`grep -R`, `rg -L/--follow`, `find -L/-follow`, `ls -L`, `du -L`, `diff -r`, a checksum `-c` list). Every `diff` operand and `--to-file` value must resolve to an existing non-directory because comparing directories can open unnamed child paths. A reader or `git config --get` counts as inspection only when the whole command is inside the modelled grammar. Command normalization preserves quoted bytes. Any carriage return, including one in a CRLF line ending, makes the command ineligible for automatic inspection.
- **The inspection allow excludes Git reads that can print a remote URL or credential.** `git remote` with any argument (`-v`, `get-url`, `show`), `git var -l`, a Git global option, a Git or GitHub read behind a wrapper (`env`, `time`, `nice`), and `git config --get` of a key outside a small set of credential-free sections (`core`, `user`, `init`, `pull`, `push`, `merge`, `diff`, `log`, `color`, `status`, `rebase`, `fetch`, `advice`, `gc`, `commit`, `tag`, `format`; `core.sshCommand` and `core.pager` excluded) are excluded. The model also excludes Git metadata reads, including an operand that reaches a `.git` directory by its name (any case, trailing dots or spaces) or through a link, and a recursive content search that would descend into the repository's `.git` or into a `.git` at the top of its operand (`grep -r`/`-R`/`--recursive`, `rgrep`, `rg --hidden`, `rg -uu`; with no operand the search starts in the working directory). Under this model, `grep -r x .` over the whole checkout stays at `ask`. The model admits `grep -r x src`, plain `rg`, `find` and `ls -R` because they skip hidden directories or print names only. The check does not look for a Git directory nested deeper inside a searched subdirectory or resolve a `.git` pointer file to a separately named Git directory inside the tree.
- **Automatic allows require proven shell context.** The hook matches the permission event's tool source to the preceding shell call by session, message and call ID. The starting directory must resolve to the project root. With an omitted `workdir`, the hook checks the plugin location, while the host's experimental session-cwd feature can run the call elsewhere. The grammar reads the full tool input as top-level statements. Each trimmed statement must have one matching permission resource, and each resource must match one statement. Omitted statements, such as directory changes, declarations or assignment-only commands, and extra resources leave the context unproven and withhold the local Git grant. Configured verification allows ask when the context is unproven or untrusted, even when inspection or Git guardrails are disabled. Under `all-sandbox`, an unproven context is denied.
- **Every fragment and resource must pass.** A compound is split into top-level fragments, and every fragment must pass. A path-qualified program asks because the bytes at that path may differ from the named program. `.venv/bin/python -m pytest` is the documented exception. The inspection allow applies to `shell` events.
- **The hook has no agent identity.** It cannot tell a role agent from the parent session, so the allow applies to any `shell` event. In the parent session the rules usually already allow these forms, so the visible change is inside a role agent; if you configured an `ask` for one of these forms in the parent, this allow answers it too.
- **Call-scoped context proof.** The hook tracks active shell calls in memory and removes them when the call completes. It also evicts old entries when the map reaches its limit, so missing completion events cannot grow it indefinitely.
- **A verification command runs code.** The allow proves the command shape, not the code it runs: a project's `conftest.py`, test dependency or build hook can do anything the agent's account can do. A fetched pull-request worktree is third-party code; the review skill routes it to `rig_sandbox` or asks for the one per-commit trust answer. The sandbox is the boundary, not the command name.
- **Safe readers are broad, writers are not.** Besides the original readers, the set covers `egrep`/`fgrep`/`rgrep`, the checksum tools, `rev`/`tac`/`fold`/`fmt`/`expand`/`unexpand`/`column`/`paste`/`join`/`tsort`, `od`/`hexdump`/`strings`/`base64`/`xxd` read form/`zcat`, and `git config --get`. Pagers (`less`, `more`, `bat`), `tree` (`-o`), `gunzip`/`xz`/`bzip2` without a stdout guarantee, archive extraction, `awk`, and `sed -i` remain outside the positive set.
- **Host paths and runtime values are refused.** A reader fragment with a home, Windows-drive or UNC operand (`cat ~/.ssh/id_rsa`, `cat C:\Users\me\.ssh\id_rsa`), an operand that resolves outside the effective directory (`cat ../outside`, `cat /etc/passwd`), or a runtime value (`$VAR`, a command substitution, a backtick) asks. An operand that resolves inside the effective directory is admitted, including a contained `..` (`cat tests/../pyproject.toml`) or an absolute path inside the tree; the closed numeric special parameters are data, not runtime payloads. Inspection is for paths inside the reviewed tree.

### Hook-bound designed Git writes (default on)

`designedWrites: false` turns off a second hook allow; the default is `true`. These are the Git writes the workflows perform by design, so they are not read-only and are not covered by the inspection allow. Each is a whole simple command in one literal form, independent of the `guardrails` mode (a host `deny` stays final):

- **Review fetch.** Exactly `git fetch --no-tags --no-write-fetch-head --no-auto-maintenance <url> refs/pull/<n>/head:refs/rig-review/pr-<n>-<sha12>`, with no leading `+`, a literal URL and matching `<n>`. This is the sole fetch the review performs. Any other fetch keeps its normal classification and asks.
- **Review worktree.** `git worktree add --detach <path> <sha40>`, `git worktree remove [--force] <path>` and `git worktree prune`, where `<path>` is an absolute path under the host temp root's `opencode/review-*` and the remove path is deliberately allowed ahead of the destructive class. A worktree anywhere else keeps the destructive stop. `git worktree add -b <branch>` is not admitted.
- **Owned staging.** `git add <literal relative paths>`, with no option, no `-A`/`--all`, no `.`/`..` segment, no glob, no absolute or parent path, no pathspec magic and no shell expansion. Staging stays inside the project root.
- **Still asks:** every other Git write, a compound command, a quoted operand, a substitution, a path outside the two roots, and a commit without a grant. The allow proves the command shape, not the content staged or fetched.
- **Composition with inspection.** One designed write composed with inert inspection fragments is allowed only when every top-level fragment passes its own prover: the write keeps the whole designed form and each tail passes the positive inspection model in a trusted directory. A variable path or an unproven tail still asks.
- **One-consent review preparation.** `rig_review_prepare` creates the host temp root, fetches only into an absent dedicated ref, verifies the SHA and adds a fresh detached worktree, with every path and command plugin-generated and literal. An existing ref requires a matching verified fetch receipt and full SHA. Only the detached worktree add is requested on reuse. It refuses before asserting anything when the host temp root contains a space, because the literal designed path can no longer be proven; point `TMPDIR` (`TEMP`/`TMP` on Windows) at a space-free directory.

### Channels the allowlist does not close

These channels depend on rule matching or on behavior the command text leaves implicit.

- **Shipped wildcard allows are resolved before the hook.** In normal host execution, the hook can leave these reads allowed even when its inspection model would decline them. `git var *` and `git config --get *` can expose configuration or credentials, `jq *` can match forms that access ambient data or open input files, and `cat *` can match paths outside the reviewed tree or reads of Git metadata.
- **A redirection attached to an allowed command still matches.** `cat a > b` matches `cat *`, and the shell performs the write. The list matches a command string, not its effect. Six of the eight role agents declare `edit: *` as `deny`, and that rule does not cover a redirection, so inside those agents a redirection is a write path their own read-only contract does not close.
- **A configured diff driver still runs on a diff.** `git diff`, `git log -p`, and `git show` run a `textconv` or external diff driver when the user's Git config defines one for a path. The driver name is in `.gitattributes`, not in the command text, so no shell rule can name it. The hook asks for any Git option it does not model, `--ext-diff` and `--textconv` included, yet a driver configured for a path still runs; review only repositories whose attributes and Git configuration you trust.
- **An abbreviated option spelling reaches the same effect.** Git accepts an unambiguous long-option prefix, so `git status --porc` runs `--porcelain` and an abbreviation of a writing option reaches the same write while no shipped rule names it. The hook asks for an option it does not know, so the write is stopped while guardrails are on; with `guardrails: off` only the shipped rules apply and the abbreviation is not named. Enumerating every abbreviation is the spelling list this package deliberately avoids.
- **An agent rule is appended after the global rules.** The [OpenCode v2 permission documentation](https://opencode.ai/v2/docs/permissions/) states that OpenCode combines rules in order and uses the last match: lower-priority configuration first, global rules next, agent rules last. An agent `allow` therefore outranks a global `deny` for the same command. That consequence is the documented one; the composition order was not confirmed against the installed host binary, so read it as documented behaviour rather than a verified one. The host's own shipped agents append their permissions the same way, which is why this package does it too. The shipped ruleset contains no `deny` rule, so the list contains no command that a shipped rule denies, and this only matters if you add a global `deny` for a command on the list.

### Reading another checkout

OpenCode can send the target of `cd <directory> && <command>` as an `external_directory` resource and omit the directory change from the shell resources. The unmatched statement leaves the shell context unproven and withholds automatic approval for the call. `git -C <directory> <command>` also asks because the Git global option leaves the target outside the inspection model. For verification in a fetched PR worktree, use the trust and sandbox flow below.

### Permissive role access (opt-in)

The default above keeps every role agent at `shell: *` → `ask` plus the shipped lists. If you would rather have the six read-only agents inherit the host's permissive default and let the hook be their only shell bound, remove the `shell: *` rule from `~/.config/opencode/agents/rig-*.md` (or the project copies) and keep the rest of the shipped rules. That posture is **hook-bounded, not sandboxed**: it removes the per-read prompt but lets an agent run any non-Git command the hook does not stop. `opencode-rig init` renders the default again unless you re-apply the edit, so treat it as a deliberate local choice rather than a package option.

## What the hook escalates

These run regardless of the rules above, because the hook classifies the command itself. An unparsed code-execution or dynamic-shell channel without Git naming follows a host-resolved `allow` instead, as described under The narrowed fallback. The guarded classes are listed so the shipped file can be reviewed against them rather than trusted on its own.

- **Remote mutation** — `git push`, `git remote add|remove|set-url|prune|update`, `gh pr create|merge|close|reopen|edit|comment|review|ready`, `gh release create|upload|delete|edit`, `gh repo create|delete|edit|rename|archive`, `gh issue`, `gh gist`, `gh label`, `gh secret`, `gh variable` and `gh workflow`/`gh run` writes, `gh api` with a method other than GET, a field, `--input` or a GraphQL mutation (checked against the shared gh case record, which also notes the few reads it asks about too, such as `gh api -X GET` with fields), `npm publish`, `uv publish`, `twine upload`, `docker push`, and a `git tag` that is pushed.
- **History rewrite** — `git rebase` outside `--abort|continue|skip|quit`, `git commit --amend`, `git filter-repo`, `git filter-branch`, `git replace`.
- **Destructive local** — `git reset --hard`, a `git clean` carrying `-f`, `-d`, or `-x`, `git branch -D`, `git branch --delete --force`, a forced `git checkout` (`-f` or `--force`), a `git checkout -- <path>` that overwrites the working tree, `git restore` outside `--staged`, `git stash drop|clear`, a forced `git worktree remove`, recursive `rm`, `find -delete`, and `truncate -s 0`.
- **Unreviewed commit** — `git commit` with no recorded grant.

In `standard` mode, any Git form outside the hook's literal command-and-option allowlist asks through the `unparsed-git` fallback, including unreadable shell syntax that names Git or GitHub, even when a configured or saved rule allows the form. Readable guarded operations retain their stronger classifications. In `strict` mode, `git merge` and `git cherry-pick` receive the destructive-local classification; they already ask through the fallback in standard mode.

### The narrowed fallback

The fallback no longer escalates every command outside the modelled grammar. A non-Git grammar-modelled code-execution channel or dynamic shell form follows the host's resolved effect: a host-resolved `allow` — a matching configuration rule, a saved **Approve always** decision, or the permissive parent default when no rule matches — is preserved, and a host-resolved `ask` keeps its prompt. In the permissive parent session a plain `python -c` or `for` loop therefore runs without a prompt by default; inside a role agent the `shell: *` ask still prompts. This covers `python -c`/`node -e`, Python heredocs, `for` loops, command substitutions, `awk 'BEGIN{system(…)}'`, `sed 'e …'`, `rg --pre` (including abbreviations and `--hostname-bin`), `grep --open-files-in-pager`, `find -exec`, shells, and a code-execution target behind an opaque or elevation launcher (`sudo`, `doas`, `pkexec`, `gsudo`, `pfexec`, `dzdo`, `pbrun`, `please`). A form whose text names Git or GitHub, a parser-failure form, a project or verification tool such as `pytest`, `npm`, `make` or `pre-commit` (including a prefixed, wrapped or unsafe-argument form), a hook-bounded `pytest` argument, and every guarded class still ask even when a rule allows the command. A benign non-Git, non-exec command the grammar does not model also defers to the host's configured effect instead of being escalated.

### The host-defer residual

Two further classes follow the host's permissive parent default:

- A non-Git, non-exec unmodelled write such as `mkdir`, `dd`, `chmod` or `mv`.
- An exec carrier the grammar never modelled such as `vim -c '!…'`, `emacs --batch --eval`, `ed` or `hub`.

Inside a role agent the `shell: *` ask still catches both, so they prompt there; the parent session is where they run without a question when its configuration allows them. The classifier is a speed bump, not a security boundary; sandbox and trust isolation are the real boundary for third-party code (see [Forked pull request trust](#forked-pull-request-trust)). A form the classifier does not model is a host decision, not a rig grant.

The `git clean` rule stops the whole class. The hook classifies `git clean` carrying `-f`, `-d`, or `-x` as destructive-local and asks for other forms through its unparsed-Git fallback, so `git clean -n`, `git clean -i`, and bare `git clean` also ask.

With `guardrails` set to `off` the hook stops escalating, and the shipped `ask` rules become the only stops for push, hard reset, clean, rebase, and the `--output` writes. Turning the hook off therefore removes the hook's stops and keeps the configuration's; the shipped rules still ask.

## Instruction style

`commandStyle` (default `"recipe"`) selects the command guidance appended to skill bodies and role-card prompts. `recipe` injects one command contract: run only the shipped literal forms, use the exact parameterized template with literal substitution values, route ad-hoc code through `rig_script` instead of inline `-c` snippets or heredocs, never append `; echo "exit=$?"` tails or spell a designed path as a shell variable, chain worktree inspection with `&&` rather than `;`, and stop on an unproven form instead of trying variants until one passes. `composed` keeps the previous grammar-bounded instruction text. Neither style grants a permission; guarded, write, exec and remote operations still follow the protocol in this file.

## What still asks

Outside a role agent, OpenCode starts permissive, so most actions default to `allow`. You do not need an allow list for routine work there:

- Reading, globbing, and searching the project.
- Editing project files.
- Shell commands, including supported literal forms of `git status`, `git diff`, and `git log`, test runners, linters, and build tools. Git or GitHub forms outside the hook's literal allowlist still ask, while a non-Git code-execution or dynamic-shell form and a non-Git, non-exec command outside the modelled grammar follow your host-resolved effect — including a saved **Approve always** approval or the permissive parent default when no rule matches. In the permissive parent session those code channels run without a prompt by default; project and verification tools keep their hook checks.
- `external_directory` is allowed by default, not asked. The [v2 documentation](https://opencode.ai/v2/docs/permissions/) says no default rule asks for it, so a read or an edit outside the Location and worktree proceeds without a prompt. Add `{ "action": "external_directory", "resource": "*", "effect": "ask" }` to your own configuration to be asked. `doom_loop` and `lsp` are not v2 Core permission actions, so a rule naming either of them does nothing.

Inside a role agent the shell is different: each role agent declares `shell: *` as `ask` before the shipped rules. A command that those rules leave at `ask` still asks unless a hook allow applies. That includes `tree`, `awk`, `tee`, `xargs`, `npx <tool>`, a script (`python script.py`), `git -C`, and a make target outside the listed set. The inspection model declines commands with a home, drive or UNC operand, an operand escaping the effective directory, or a non-numeric runtime value. The shipped wildcard allows described above can still cover matching commands. The allow covers per-fragment inspection and the standard verification forms (including `npm test -- <script args>` and `uv run python -m pytest`), not arbitrary execution.

The classifier models canonical gate commands such as `make <test|lint|typecheck>`, `pre-commit run --files <paths>`, `npm pack --dry-run` and `node --check <script>`. The role's permissions and inspection rules still apply. Use `rig_gate` for `pre-commit run --files` in a role workflow.

### Shipped command blocks

`blueprint` (default on) is a second hook allow that proves exact text rather than command shape. The plugin ships `src/resources/blueprint-manifest.json`, built from the fenced `bash`/`sh` blocks in its shipped skills, roles and references. A block is eligible only when it is literal at run time; a block with an expansion, redirect, heredoc, unterminated quote, line continuation or non-ASCII whitespace is recorded as skipped, except that a shipped fragment may carry named `<slot-name>` placeholders. A command is allowed only when every top-level fragment (`;`, `&&`, `||`, `|`, newline) is an exact `kind: "command"` entry or a `kind: "template"` entry whose slots are filled by literal values; a slot value may not contain whitespace, a quote, a shell metacharacter, a leading `-` or `~`, a variable or a command substitution. The hook requires the same proven shell context as the inspection allow. The whole-block digest is audit only. A tampered manifest can add a read-only entry that the danger re-check cannot see; that is the stated limit. The allow runs before the `guardrails: off` return, but the always-ask classes and a configured `deny` still win, and `blueprint: false` disables it.

### Forked pull request trust

`rig_trust` records the user's literal **Trust this PR** answer when the active policy supports host verification trust. Trust lasts up to 24 hours while the resolved worktree path and HEAD match, including a worktree re-created at the same path and commit. A record missing the words, ref, worktree or timestamps is ignored. The shipped rule below uses the `rig_trust` action.

`rig_sandbox` accepts the project root or a review worktree and extracts a `git archive` of the authorized commit with `tar` for a review worktree. The archive honors `export-ignore` and `export-subst` from the commit and from the repository-local `$GIT_DIR/info/attributes` file, which is outside the commit. For the project root, it copies the live directory. Both exclude `.git` or credential-shaped files (`.env*`, `*.pem`, `*.key`, the `id_rsa` family, `.ssh`, `.aws`, `.npmrc`, `.pypirc`). The image must be digest-pinned and the network defaults to off. The authorization binds the worktree's HEAD commit and directory identity, passed as `commit` in the permission request metadata and recorded in the receipt; a worktree moved to another commit or replaced at the same path before the copy is refused as `not-run:setup`. A review worktree with an unreadable HEAD cannot be authorized. Follow the receipt's `disposition` and `next_action`. Under `execution: "all-sandbox"`, run workflow verification through `rig_sandbox`. Host `rig_gate` execution and `rig_script` refuse that mode, and the permission hook enforces it for `shell` and Code Mode `execute` events even when `inspection` or `guardrails` is off.

Code Mode `execute` events carry no recorded shell call for the hook to verify. `all-sandbox` denies all Code Mode `execute` events. In other execution modes, Git guardrails make a plain commit ask even with a valid local Git grant.

| Rule | Effect | Why it is here |
| -- | -- | -- |
| `*` | `ask` | The `rig_trust` tool's per-commit decision for a forked PR's host verification (`action: "rig_trust"`). |

## Plain commits and the grant

If host execution is permitted and Git guardrails are enabled, a valid grant can preserve a host `allow` for a plain shell commit only when the hook proves the shell context. Use the runtime shell permission prompt for one-time consent; do not first ask for a conversational **Approve** answer. The plugin's **Approve always** grant is one JSON file in the repository's common Git directory, outside version control and shared by every worktree, valid for 30 days or until revoked. It is distinct from the host's own saved permission rules.

```text
rig_git_grant action=approve confirm="Approve always" scope_acknowledged=true
```

`confirm` must preserve the user's literal **Approve always** answer after the scope was explained. The record stores that confirmation, a creation ID, physical repository binding, and creation and expiry times. Expired, differently bound, or incomplete older records are invalid and require fresh approval. Writers to the common Git directory remain trusted; the record is not cryptographically signed. The grant covers local commits only — never push, force, destructive operations, or history rewrites — and `rig_git_grant action=revoke` removes it. `rig_git_grant action=status` reports `granted`, `absent`, `invalid`, or `no-git`.

## How `init` merges

`opencode-rig init` writes these rules into one configuration file. Without `--project` it targets the global configuration directory: `~/.config/opencode/opencode.jsonc` when that file exists, otherwise `~/.config/opencode/opencode.json` when that one exists, otherwise it creates `~/.config/opencode/opencode.jsonc`. With `--project` it targets the current directory: `opencode.jsonc` when it exists, otherwise `opencode.json` when it exists, otherwise it creates `opencode.jsonc`. `opencode-rig check` resolves the same file, so the report and the merge always name the same one.

- Rules already present under the same action and resource are left as they are; your effect for that resource wins.
- Rules you wrote yourself are never removed, reordered, or weakened. Shipped rules are inserted ahead of yours, and OpenCode evaluates the last matching rule, so within that file your configuration keeps the final say.
- If you already declare a rule in the `git rebase` family — `git rebase*`, `git rebase --abort`, or any other rule whose command starts with `git rebase` — the four shipped recovery allows are not added. Your rule governs that whole family, so `git rebase --abort` follows your effect rather than the shipped one. The blanket `git rebase*` stop is still added unless you declared that exact rule yourself.
- That guarantee covers the rules in the file being merged. A `deny` you keep in another configuration file is not protected by it: cross-file precedence is your own configuration, and an agent's own rules are appended after all of them.
- Your existing text survives unchanged, comments inside and outside the `permissions` array included: the missing rules are inserted into it and nothing is re-serialized.
- Re-running `init` is a no-op once the rules are present.
- If the file still uses the deprecated singular `permission` key, `init` leaves it untouched and prints the snippet instead, because mixing the two forms makes precedence ambiguous.

`opencode-rig print-config` prints the same snippet without writing anything, for a configuration you would rather edit by hand. `opencode-rig check` reports whether the shipped rules are present and never fails on the report, so a configuration you have reviewed and declined is not a blocker.

`init` replaces the configuration file with a complete new copy and keeps no backup of the previous content, so keep your own copy before the first merge. A file you already keep under version control already has one.
