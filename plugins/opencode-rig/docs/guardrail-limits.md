# OpenCode Rig — guardrail limits

[📖 OpenCode Rig README](../README.md)

What the shell guard does not promise: the limits kept by design and the gaps that are still open. It is a speed bump against accidental and obvious misuse, not a sandbox, so read this before relying on it as a boundary.

| At a glance |  |
| -- | -- |
| Use when | You judge the guard's coverage or choose an isolation layer |
| Related | [Git guardrails](git-guardrails.md) · [Design boundaries](design-boundaries.md) · [Permission reference](../src/resources/permissions-guide.md) |

______________________________________________________________________

## What the shell guard does not promise

The shell guard is a text classifier that decides whether a shell command line asks the user or runs.

- Catalogued tools use bounded safe forms; unlisted programs can stay quiet.
- Privilege wrappers require a positively admitted target form and reject its output options, output operands and file-creating wrappers.
- `su` always asks because its command is a shell string.

> [!WARNING]
>
> The shell guard is a speed bump against accidental and obvious misuse by an agent, not a sandbox or a security boundary. A determined or tricked agent can still get code run through forms the classifier cannot see. For a hard boundary, use OS-level sandboxing or isolation around the agent, such as a container, VM, restricted user and network policy.

### Limits kept by design

Evidence names below refer to files under `tests/unit/guardrails/` or to the named review check class.

- **Catalogued tool forms ask.**
  - Listed package managers, project tools, runners and containers ask unless they match an exact safe form; unlisted programs can stay quiet without a privilege wrapper.
  - `awk` and `tree` are not on the read-only list; every awk-family invocation asks, including apparently harmless programs.
  - **Why it stays:** bounded tables avoid guessing an unfamiliar tool's operand language.
  - **In practice:** a quiet unknown command is not proof of a harmless read.
  - **Evidence:** `project-tools.test.ts`, `read-only-programs.test.ts`, `program-identity.test.ts`.
- **The safe forms are bounded and can run project code.**
  - They cover:
    - `pytest` and `python -m pytest` with `-q`, `-x`, `-v`, `-s`, `-n VALUE`, `-k VALUE`, `-m VALUE`, `--tb VALUE`, `--maxfail VALUE`, `--co` or `--collect-only`, plus the literal disable pair `-p no:cacheprovider`;
    - `ruff check`;
    - `ruff format --check` or `--diff`;
    - option-free `mypy`;
    - exactly `tsc --noEmit`;
    - exactly `npm test`, `npm run test|lint|format|typecheck|build|check`, and `npm --prefix <dir> run check`;
    - exactly `make test|lint|format|typecheck`;
    - `pre-commit run --files <literal paths>`;
    - exactly `npm pack --dry-run`;
    - and `node --check <script>`.
  - The hook models `npm --prefix` and `node --check` for the parent session only; a role agent asks for them, as it does for a raw `ruff`, `mypy` or `uv run`.
  - Path operands must be ordinary literal relative project paths; after a `cd` outside the project those literal relative operands stay admissible while absolute, home, glob and parent paths ask.
  - The shipped rules grant the verification scripts without a prompt inside a role agent — the exact forms (`npm test`, `npm run test|lint|typecheck|check`, `make test|lint|typecheck`, `npm pack --dry-run`) plus the hook-bounded `pytest` family; formatter, build and `pre-commit` runs are not granted there and go through `rig_gate` in the parent.
  - [`src/resources/permissions-guide.md`](../src/resources/permissions-guide.md) lists them under "Workflow execution allows" and states the `guardrails: off` caveat.
  - **Why it stays:** users need their chosen test, lint and build tooling.
  - **In practice:** these commands can run the project's own code, and a test can do anything the agent's account can do; approve the project accordingly.
  - **Evidence:** `project-tools.test.ts`, `workflow-commands.test.ts`, `program-identity.test.ts`.
- **Host verification requires a proven trusted directory or a permission answer.**
  - This applies to the shipped `pytest`, `npm test` and `make test` shell allows as well as to positively modelled verification.
  - The project checkout and own worktrees can satisfy the trust check.
  - For third-party review worktrees, `code-review` assesses the code and asks for per-commit trust before host verification.
  - Under `all-sandbox`, host verification is denied.
  - See [Forked pull requests](git-guardrails.md#forked-pull-requests).
- **Root-changing and configuration options ask.**
  - This includes `pytest -c ../pytest.ini` and options that move a tool's root or select another configuration; only the literal `-p no:cacheprovider` disable pair is modelled, and every other `-p` plugin load still asks.
  - **Why it stays:** an input file can load code or redirect writes, so a filename is not proof of a harmless read.
  - **In practice:** users approve tests and checks with custom configurations even when they trust the file.
  - **Evidence:** `project-tools.test.ts`, `write-targets.test.ts`.
- **Shell syntax outside the small grammar asks unless it is a host-allowed code channel.**
  - Loops, same-text functions, arithmetic, most assignments and builtins, background jobs, complex parameter expansions and ambiguous comments are outside the quiet grammar.
  - **Why it stays:** rejecting an unfamiliar construct avoids guessing how a shell will evaluate it.
  - A non-Git code-execution or dynamic-shell form follows the host's resolved effect instead, so a plain loop or interpreter call in the permissive parent session runs without a prompt; Git-named forms, parser failures, project and verification tools keep asking.
  - **In practice:** users approve ordinary shell scripts and even comments with unmatched quotes; a small literal assignment allowlist does not grant arbitrary environment changes.
  - **Evidence:** `dynamic-code.test.ts`, `grammar-allowlist.test.ts`.
- **Writes need ordinary project paths.**
  - Quiet write targets must be literal ASCII relative paths without a parent segment or a leading-dot segment outside `.github`, `.temp`, `.reports`, `.plans`, `.notes`, `.cache`, `.experiments` and `.developments`; moving to an unknown directory makes later writes ask.
  - **Why it stays:** the guard cannot prove that an arbitrary path is an ordinary project file.
  - **In practice:** users approve absolute, home, parent, non-ASCII and hidden-file writes, even legitimate ones, and cannot assume that an accepted relative path resolves without symlinks.
  - **Evidence:** `write-targets.test.ts`.
- **Interpreter and debugger options need a positive match.**
  - PHP, Julia and ts-node admit only `-h`, `-v`, `--help` and `--version`;
  - Perl additionally admits `-V`, `-w` and `-X`, Ruby additionally admits `-w` and `-c`;
  - Lua admits only `-v`;
  - R/Rscript, IPython, tsx, Deno, Bun and gdb admit only `--help` and `--version`;
  - lldb additionally admits `-v`, `-h`, `-x` and `--no-lldbinit`;
  - osascript admits no options before its script.
  - All other options ask, including abbreviations, attached values, module loads, load paths, initialization files and inline code.
  - Python and Node retain their existing rules.
  - Plain literal script-file runs retain their existing content-visibility limit; osascript words after its script are script arguments.
  - **Why it stays:** understanding arbitrary programs would exceed a shell-text classifier's scope.
  - **In practice:** even harmless programs and unsupported diagnostic flags need approval; an approved program can write files, run commands or use the network.
  - **Evidence:** `positive-options.test.ts`, `launchers.test.ts`, `program-identity.test.ts`.
- **Saved prose can be treated as shell text.**
  - A saved README, fenced command, Markdown bullet or other prose that reads as shell asks; a saved read-only Git script also asks, and unquoted attached parentheses have no file-extension exemption.
  - **Why it stays:** the guard cannot reliably distinguish instructions from executable text by filename, and parentheses can execute shell code.
  - **In practice:** saving documentation, Python or JavaScript examples, or a harmless Git inspection script may need approval.
  - **Evidence:** `dynamic-code.test.ts`, `write-targets.test.ts`, `overasks.test.ts`.
- **Uncatalogued wrapper and launcher options ask when recognised as command channels.**
  - **Why it stays:** guessing where an unfamiliar option ends and a program begins can hide execution.
  - **In practice:** users approve unfamiliar launch syntax; unrecognised wrappers remain a separate open gap below.
  - **Evidence:** `wrappers.test.ts`.
- **File-fed shells cannot be checked from their contents.**
  - `bash < file` asks.
  - A remote shell fed from a file is an accepted content-visibility limit: the current `ssh h < script.sh` is quiet, a regression from an earlier version that asked, retained because the classifier sees the path but not the script.
  - **Why it stays:** the guard does not open script files or inspect the remote environment.
  - **In practice:** local file-fed shell use needs approval, while the remote form can run unseen commands without a question; its remaining risk is also listed below.
  - **Evidence:** `write-targets.test.ts`, static local and remote file-input checks.
- **Indirect options ask; literal reader filenames stay quiet.**
  - Compiler and linker response files, configuration-as-options files and catalogued argument-file channels ask in separate, attached and equals spellings.
  - This includes clang configuration, curl configuration, wget configuration, file-list inputs and patch in every form.
  - Literal `@` filenames to cat, ls, head, tail, stat, sort, diff, cmp and wc, Git revisions, and search patterns stay quiet; option values still follow their own tables.
  - **Why it stays:** some tools expand options where others read data.
  - **In practice:** users approve indirect options and bulk input even when they trust the file.
  - **Evidence:** `positive-options.test.ts`, `read-only-programs.test.ts`, `program-identity.test.ts`.
- **Listed installers and trust changes ask.**
  - Listed system package managers and version managers ask, including apt, apt-get, dnf, yum, brew, port, nix and its hyphenated entry points, scoop, winget, choco, nodenv, goenv, proto, pkgx and easy_install.
  - This also includes anacron, fcrontab, hook and schedule installers, `prek`, `direnv`, `mise` and its `rtx` alias, `asdf`, `nvm`, `fnm`, `pyenv`, `rbenv`, `volta`, `rustup`, `sdk` and `corepack` installation, activation or trust forms.
  - Unlisted programs can stay quiet.
  - Only `sudo` (including `sudo-rs`, `gsudo`, versioned names, absolute paths, executable suffixes and capitalization) and `doas` admit a target quietly, and only for a positively admitted read-only form through the wrapper chain.
  - `run0`, system-level `systemd-run`, `machinectl`, `pkexec`, `su`, `gosu`, `pfexec`, `dzdo`, `pbrun`, `please`, `pleaseedit`, `doasedit`, `sudoedit`, `super`, `really`, `runas` and `ksu` always ask, regardless of target or option order.
  - Unprivileged `systemd-run --user` retains its treatment only without machine, UID or GID selectors; it cannot remove inherited privilege. System-mode properties are never admitted.
  - Output options such as `sort -o`, output operands such as `uniq input output`, and file-creating wrappers such as `flock` ask under privilege.
  - `env` and `sudo` assignments use the same literal-name allowlist as command prefixes: names must be unquoted and unescaped, and values must be plain literals after quote removal. Safe assignments preserve read-only Git forms.
  - Builtin `test` and `[` retain their operand checks under privilege, including absolute-path spellings.
  - List-only forms of sudo, doas and their identity aliases print rights quietly, including `-n` and user selection; bare sudo, validation and invalidation ask.
  - **Why it stays:** these commands can install code or arrange for it to run later outside the project.
  - **In practice:** approving an untrusted installer can affect later shells, commits or scheduled jobs.
  - **Evidence:** `wrappers.test.ts`, `program-identity.test.ts`, `project-tools.test.ts`.
- **Input-driven operands need an operand-safe form.**
  - `xargs` accepts appended or replacement input quietly only for a short table of direct programs without write or execution options, such as cat, ls and wc, or a recognised reader whose parsed `--` ends options before input words.
  - Targets behind wrappers ask, including `xargs sudo cat`, `xargs env cat` and `xargs nohup cat`; `sudo xargs cat` remains a read form.
  - An external printf with a literal format not starting with `-`, including after `--`, also stays quiet; direct builtin printf retains its arithmetic checks.
  - The program word cannot contain the replacement string. Other targets ask regardless of pipe, heredoc or argument-file input.
  - BSD `time -l`, `-h`, `-p` and their clusters preserve the target's verdict.
  - **Why it stays:** input words can become options as well as filenames.
  - **In practice:** bulk rg, file, less and diff invocations need approval unless options are bounded.
  - **Evidence:** `program-identity.test.ts`, `wrappers.test.ts`.
- **Read-only entries do not inherit write options.**
  - Every `sed` in-place spelling asks, including GNU and BSD suffix and cluster forms; other programs' write or execution modes must leave the read-only path and be checked separately or ask.
  - **Why it stays:** a familiar program name does not make all its modes read-only.
  - **In practice:** users approve in-place edits and uncatalogued options, including some routine read options; a quiet read entry is not permission to overwrite its operands.
  - **Evidence:** `positive-options.test.ts`, `read-only-programs.test.ts`, `overasks.test.ts`.

### Known gaps

The following content and environment limits remain open. Regression tests and static classification cover program identity, argument-file options, installers and the bounded safe forms; they do not prove runtime isolation.

- **Open — code stored in files or transformed before execution.**
  - Earlier reviews recorded heredocs written to a file and then run by path, printf/echo-written scripts, transformed bodies and other-language scripts calling commands.
  - A current direct heredoc containing `git push` followed by `bash run.sh` asks, but `bash run.sh` and `python3 script.py` alone are quiet.
  - **In practice:** an agent can run unseen file contents, including destructive or publishing code, without a question.
  - **Evidence:** `persisted-bodies.test.ts`, persisted-script and transformed-body review checks; current static file-launch checks.
- **Open — shell options before a script.**
  - Current static checks leave `bash +x script.sh` and `bash +o errexit script.sh` quiet; the recorded `bash --rcfile /dev/null script.sh` form now asks.
  - **In practice:** an agent can still run an unchecked script through the quiet option forms, with the account's file and network access.
  - **Evidence:** `launchers.test.ts`, `write-targets.test.ts`, shell-option-before-script review checks.
- **Open — function, alias and execution indirection coverage.**
  - Same-text shell functions and aliases, redefinition order and `exec -a` were recorded as classifier limits; current samples defining a function or alias that pushes, and `exec -a label git push`, all ask.
  - Those samples do not establish complete coverage of shell name resolution.
  - **In practice:** an unrecognised indirection could let a tricked agent execute a different program from the one the text appears to name.
  - **Evidence:** `wrappers.test.ts`, `dynamic-code.test.ts`, function and alias review checks.
- **Open — inherited state and indirect write destinations.**
  - The guard does not track environment variables or files supplied outside the command text, earlier-call symlinks, archives unpacked into configuration directories, `core.hooksPath` pointing at an ordinary directory, or commands inside a named configuration such as `ssh -F`.
  - **In practice:** an agent's apparently ordinary command can load other code or reach files outside the project; users can lose data or have code run later through hooks or configuration.
  - **Evidence:** `guardrails.ts` lexical write-target and command-option limits; inherited-state and indirect-write review checks.
- **Open — other platforms and shell languages.**
  - Windows spellings and fish/csh/pwsh bodies had partial or no semantic coverage in the final review.
  - Normalising executable suffixes does not prove those shells' syntax is understood.
  - **In practice:** users on those platforms may encounter extra prompts or an unseen execution path that runs code without asking.
  - **Evidence:** platform and alternate-shell review coverage checks, `program-identity.test.ts`.
- **Open — unrecognised wrappers and launchers.**
  - Recognised opaque shell bodies ask, but a current `mystery-wrapper payload` sample is quiet because the classifier does not know that program's operand language.
  - **In practice:** an agent can invoke a launcher that interprets an innocent-looking operand as code, potentially writing, deleting or publishing without a question.
  - **Evidence:** `wrappers.test.ts`, `guardrails.ts` unlisted-wrapper limit, static unknown-wrapper check.
- **Open — code and file input behind a safe-looking form.**
  - A safe-list command can honour inherited environment and project configuration, and the remote file-fed shell above still runs unseen input.
  - Allowing the project's chosen code is deliberate; verifying what that code actually does remains outside this classifier.
  - **In practice:** a malicious test or build, or a remote script, can use the agent's privileges without an additional guard prompt.
  - **Evidence:** `project-tools.test.ts`, `write-targets.test.ts`, project-code and remote-file-input review checks.
  - The regression suite also checks quiet numbered and executable-suffixed pytest entry points, Python module and tool-script launches, time-wrapped reads, and literal reader filenames.
  - Script contents and platform shell semantics remain subject to the limits above.
