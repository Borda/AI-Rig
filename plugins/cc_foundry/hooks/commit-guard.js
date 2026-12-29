// commit-guard.js — multi-event hook
//
// PURPOSE
//   Claude must never commit or push autonomously.
//
//   COMMIT: prompt-discipline only, no hook enforcement. Claude asks the
//   `git-approve` question (Approve / Approve always / Decline) before a plain
//   commit unless a skill workflow step, an explicit same-turn request or the
//   user's recorded grant (<git common dir>/claude-git-approval.json, written
//   only by approval-guard.js) covers it — a documented rule
//   (rules/git-commit.md), not a runtime check. The hook does not intercept
//   `git commit` at all, and every other local Git operation and every remote
//   read (fetch, pull, ls-remote, clone) passes it untouched.
//
// GRANT CHECK (`node commit-guard.js --check-grant`)
//   The rule's validity check for the local Git grant; reads no stdin. Prints
//   `grant .git/claude-git-approval.json@<created_at>` and exits 0 only when
//   lib/approval-grants.js accepts the record: the session's own git common dir
//   (discovery env removed, bare repositories refused, named `.git`, linked to
//   its work tree, bound to CLAUDE_PROJECT_DIR when set), a regular non-linked
//   file named exactly so, version 1, scope `local-git-non-destructive`, answer
//   `Approve always`. Otherwise prints `no grant: <reason>` and exits 1. Foundry
//   only, like the writer (approval-guard.js).
//
// PUSH AUTHORIZATION (hook-enforced)
//   Force-push is forbidden on every branch, always — a hard, unconditional
//   block. No token bypasses it: the force check runs before any token
//   lookup, so even a valid push token cannot authorize `git push --force`.
//
//   Detection is on what the command does, not how it is spelled
//   (lib/shell-git.js). Every word naming git starts an invocation wherever it
//   sits, so grouping and prefixes cannot hide one (`{ git push; }`, `if x;
//   then git push; fi`, `time|sudo -u u|nohup|xargs git push`, `env -u V git
//   push`, `/usr/bin/git push`); the name ignores case (`GIT`, `Git.exe` run
//   git on macOS and Windows). Quoting and brace expansion are resolved (`git
//   -C "dir with space" push`, `git {push,} -f`); operators, substitutions and
//   shell source handed to another program are followed (`cd /x && git push`,
//   `echo "$(git push)"`, `bash -c "git push"`, `eval '…'`, `bash <<< '…'`);
//   `python3 -c`, `perl -e`, `ruby -e` and `node -e` code naming git and push
//   reads as a push carrying every token of that code. git's global options
//   are stripped (`git -C /path push`), an unknown one read both as flag and
//   as value-taking; an inline alias (`git -c alias.p=push p`, `--config-env
//   alias.p=VAR`) is expanded, and one whose value is set at run time reads
//   as a force push, as does every subcommand under an enabling inline
//   `help.autocorrect` (git runs its guess for a typo: `-c
//   help.autocorrect=1 pus -f`). `send-pack` (push's plumbing), `http-push`,
//   `subtree … push`, `lfs … push` and every `remote-<transport>` helper are
//   pushes; the program name is matched lower-cased (macOS runs `git HTTP-PUSH`).
//   Force spellings: a short cluster carrying f (`git push -fu`); any `--force*`
//   and any prefix git accepts for a force option (`--mir`, `--force-w`; an
//   ambiguous one such as `--f` git refuses anyway); a `+`-prefixed refspec
//   (`git push origin +main`, also under `subtree push`, which strips it:
//   fail closed), which names no force flag at all; an unquoted glob argument
//   (`git push origin -?` after `touch ./-f`), read as `--force` beside its
//   literal reading; a `remote-<transport>` helper, whose `push +src:dst`
//   commands arrive on stdin.
//   Fail closed: a command whose quoting the lexer cannot follow is scanned for
//   any `git` word, every glob character in it counting as unquoted, and
//   unquoted prose naming one (`echo git push -f`) is treated as the
//   invocation it spells. Quoting bash and zsh read differently (`$"…"`, most
//   `$'…'` escapes, bash 5.3's `${ cmd; }`, a spliced backslash-newline;
//   lib/shell-git.js step 5) may hide
//   the push itself, so a
//   command holding it that names git, or whose program word cannot be read, requests ordinary permission with
//   its own message. If the library itself cannot load, every command requests permission; if it throws or
//   reaches its size, command, word, invocation, time or nesting limit, every command naming git does. Any
//   other unreadable command produces no guard verdict.
//   LIMITS: a push assembled at run time — via a variable (`git push
//   "$FLAGS"`), an alias or include from a config file, or a script on disk —
//   is beyond what any string inspection can see, and some string-visible
//   spellings are accepted limits by decision (assigned values, commands git runs from config, Windows shells, globs naming the
//   program or subcommand, environment aliases, inline `remote.*` config,
//   dashed programs; full list in lib/shell-git.js LIMITS). Also outside this
//   guard, with no guard here:
//     * third-party `git-<name>` programs on PATH that push under their own
//       subcommand (`git town sync`, `git machete traverse`): an unbounded set.
//     * GitHub API force updates (`gh repo sync --force`, `gh api … -X PATCH
//       …/git/refs/…`) run no git push; gh-write-guard.js blocks them with no
//       approval path.
//     * a `!` shell alias re-lexes the arguments appended to it, so a quoted
//       glob character there reads as unquoted: a false force block only.
//   The settings.json
//   deny entries do not cover it either: Claude Code matches them per
//   subcommand after stripping a fixed wrapper set, never by path, inside
//   `sh -c`, or behind `sudo` (permissions reference, "Wrappers").
//
//   A dry run (`git push --dry-run`/`-n`, `git lfs push --dry-run`) sends
//   nothing: after the force check it passes with no token and spends none —
//   only when every push in the command is one, no other option could undo it
//   and no word is set at run time (`"$X"` may expand to `--no-dry-run`).
//
//   Regular (non-force) push requires a single-use push token, recorded only
//   from the user's own answer: `Approve` to the `git-push` question (options
//   `Approve` / `Decline`) makes approval-guard.js write <git common
//   dir>/claude-push-approval.json, scope `push-once`, with the current
//   branch, HEAD, the approving question's tool_use_id and a 15-minute expiry
//   (lib/approval-grants.js PUSH TOKEN).
//   By the user's decision ("approved branch only") it covers one push of that
//   branch at that HEAD to a configured remote name: `git push`, `git push
//   <remote>`, `-u`, `<remote> HEAD|<branch>|refs/heads/<branch>`, `HEAD:<branch>`,
//   a substitution printing the current branch (`"$(git branch
//   --show-current)"`, read as the branch it is on), `git -c x=y push`,
//   `git lfs push <remote> <branch>`.
//   WORKTREE PUSH: the Bash cwd may be another checkout than the one pushed (a worktree outside the
//   session's working directories, where cwd resets after every call, and `cd` is never covered). The
//   push then names its checkout as `git -C <dir> push …`: `-C` is the only global repository option
//   (`--git-dir`, `--work-tree`, `--namespace`, `--exec-path` are never covered), once on the one push, its
//   value one literal absolute directory (no space, quote, glob, variable or
//   substitution) inside a checkout of the session project (same common dir). That checkout's branch, HEAD,
//   remotes and ancestry replace the cwd's in every check below, and the token binds them — approved by a
//   `git-push` question whose `git -C <dir> push …` span names the same checkout. A branch is checked out
//   in one worktree, so branch + HEAD identify it. A current-branch substitution is not read there: it
//   would run in the cwd, not in `<dir>`, and stays a blocking substitution. A worktree push needs the
//   user's explicit selection: the approving question (`git-push`, or the `git-push-run` push span) must have
//   shown that same worktree (lib/approval-grants.js `checkoutProblem`). `env -C`/`--chdir`, `sudo -D`/
//   `--chdir`, `chroot` and `nsenter` move a push elsewhere like `cd` and are never covered. LIMIT: a plain
//   approval is bound by branch + HEAD, not by checkout path; a branch checked out in two worktrees
//   (`git worktree add --force`) is spendable from either, and per-worktree config
//   (`extensions.worktreeConfig`) is unseen, like any config an earlier call changed.
//   Never covered, with or without a token —
//   blocked, the token kept, the message telling Claude the user runs it by
//   hand: deleting a remote ref (`:ref`, `--delete`/`-d`), `--prune`,
//   `--all`/`--branches`, `--tags`, `--follow-tags`, any option outside
//   PUSH_COVERED_OPTIONS or any abbreviation (`--del`), another ref on either
//   side of a refspec, a destination that is a URL, a path or an unknown name
//   (configured names from `git remote` in the checkout), a variable or
//   substitution naming the remote or a refspec, `cd`/`pushd`/`popd`/`chdir`
//   anywhere in the command, `--git-dir`/`--work-tree`/GIT_DIR, a `-C` that is
//   not the one leading option of the push (WORKTREE PUSH below), inline
//   config redirecting the push (`-c`/`--config-env` remote.*, url.*, push.*,
//   branch.*, include*; GIT_CONFIG_* variables), and `send-pack`, `http-push`
//   and `subtree push` (a URL or path destination; a split commit, not HEAD).
//   After the force check and the dry-run pass, a push runs only when, in this
//   order: the library loads; the call is no spawned agent's (`agent_id`); the
//   checkout is the session project's (CLAUDE_PROJECT_DIR) on a named branch;
//   the command is one push run once (`repeatProblem`: one push reading with
//   run-time words and word boundaries set aside — the lexer's two readings
//   split `"$(…)"` and `'a b'` differently — one git-and-push segment, no loop, function,
//   `watch`, `parallel` or `xargs`); the push is covered (`uncoveredProblem`);
//   no other git in the command can move HEAD or a branch or redirect the push
//   first (`movingGitProblem`: commit, reset, checkout, update-ref, a config or
//   remote write, …: the approval names the HEAD the user saw); the token is
//   valid, on this branch at this HEAD; the call carries a tool_use_id; and
//   `spendToken` claims it — a rename to a claim named by the call's
//   tool_use_id, of concurrent calls exactly one wins, after proving the
//   approving question and the user's `Approve` in the session transcript. A
//   failed push therefore needs a new approval; an expired token is deleted
//   when found. Any exception on this path exits 2 (an exit 1 would be a
//   non-blocking error), except a thrown inspection deadline, which asks for
//   permission (exit 0). There is no auto-arm: a "push"-mentioning prompt never
//   creates a token, and the former /tmp/claude-push-auth-* sentinel is no
//   longer read.
//   LIMITS: what git reads from config at run time is unseen — a remote
//   re-pointed (`git remote set-url`, `remote.<name>.pushurl`, `url.*.insteadOf`)
//   or given push refspecs (`remote.<name>.push`, `remote.<name>.mirror`,
//   `push.default=matching`) by an earlier Bash call or by the user sends a
//   covered spelling elsewhere or wider; the remote is bound by name, never by
//   URL. A current-branch substitution is read as the branch only when the
//   branch name is one plain shell word (PLAIN_BRANCH); any other branch name
//   keeps it a substitution, which blocks as one. A program other than git that moves HEAD or a ref earlier in the same
//   command (a script, a Makefile, `gh pr checkout`) is beyond the text checks.
//   The token, branch and HEAD are read where the payload `cwd` points (else
//   the hook's own cwd), or at the `-C` directory of a WORKTREE PUSH; whether
//   the cwd follows a `cd` made in an earlier Bash call is unverified. A linked
//   worktree of the project is checked against its own branch and HEAD. The shape checks read text: a repeat or second push
//   assembled at run time (an alias or function defined elsewhere, `eval "$X"`)
//   is beyond them, and a commit message naming git push beside a real push
//   reads as a second push (a false block only). SessionStart, except after a
//   compaction (`source` is `compact`), wipes the session's own pending push,
//   push run, gh write, gh run and gh api tokens in the project's common dir; a
//   token of another session stays and is spendable only by that session, never
//   by a fork of it (lib/approval-grants.js SESSION BINDING).
//
// HOW IT WORKS
//   1. PreToolUse(Bash|Monitor): acts only on commands holding a `git push`,
//      `git send-pack`, `git http-push`, `git subtree … push`, `git lfs … push`
//      or a `git remote-<transport>` helper.
//      Force-push forbidden unconditionally (exit 2 before any token
//      lookup); a dry run passes; a push outside the approved branch's push
//      exits 2 with the by-hand advice; otherwise spends a matching push token
//      or exits 2 with the git-push question advice.
//   2. SessionStart: deletes the push, push-run, gh write, gh run and gh api tokens (with their
//      spent claims, lib/approval-grants.js `removeRecord`), so prior-session
//      approval never carries over. A compaction (`source` is `compact`) continues the same
//      session, so its tokens stay until they expire; a missing or unknown source deletes. Every
//      start also deletes this repository's leftover /tmp/claude-push-auth-<repo-slug>-* sentinels
//      of the former mechanism.
//   3. UserPromptSubmit: /clear → deletes the same five tokens with their claims.
//
// EXIT CODES
//   0  No block: SessionStart, UserPromptSubmit, a command that is not a push, a dry run, or a
//      push whose matching token was spent; `--check-grant`: a valid grant. With
//      `permissionDecision: "ask"` on stdout: a command naming git, or whose program word cannot be
//      read, that cannot be read exactly (quoting, a size, time or nesting limit, a lexer error) and
//      holds no push this guard blocks, an inspection deadline thrown while a push is checked, or
//      any command when the lexer or the classifier in hooks/lib cannot load.
//   1  `--check-grant`: no grant.
//   2  Block — force-push (unconditionally), a push no approval covers, no
//      matching push token, a spawned agent's call, or any other exception while
//      a push is checked; stderr shown to Claude.

"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");
const { execFileSync } = require("child_process");

// Loaded defensively: a guard that crashed on a missing module would exit 1, which Claude Code treats
// as a non-blocking error — the push would go through. Without the parser, pushes fail closed below.
let gitSubcommandArgs = null;
let programInvocations = null;
let coarseGitSubcommandArgs = null;
let inspectionNow = Date.now;
// Library unavailable: ask on every Bash or Monitor command rather than guessing program names.
let namesProgram = () => true;
// Push, force and dry-run classification, shared with the other guards (lib/command-classifier.js). Loaded first in
// the same block: without it the parser stays unset too, so every git command asks instead of crashing.
let classifier = {};
try {
  classifier = require(path.join(__dirname, "lib", "command-classifier.js"));
  const lexer = require(path.join(__dirname, "lib", "shell-git.js"));
  ({ gitSubcommandArgs, programInvocations, coarseGitSubcommandArgs } = lexer);
  if (lexer.namesProgram) namesProgram = lexer.namesProgram;
  if (lexer.inspectionNow) inspectionNow = lexer.inspectionNow;
} catch {
  // gitSubcommandArgs stays null
}
const {
  asPush,
  classifyGit,
  cleanWords,
  pushRemoteOperand,
  readingKey,
  readingScopeProblem,
  repeatProblem,
  substitutePushBranch,
} = classifier;

// Directory of the former push sentinels (claude-push-auth-*), wiped at SessionStart only.
function getSentinelDir() {
  return process.platform === "win32" ? os.tmpdir() : "/tmp";
}

// git options and variables that run git in another repository than the checkout whose branch and
// HEAD the token names.
// `--namespace` moves the refs a push writes on a local remote; `--exec-path` runs `git-<command>` programs from a
// directory the command names: neither is covered, so both read as pointing git elsewhere.
const REPOSITORY_OPTION = /^(?:-C|--git-dir|--work-tree|--namespace|--exec-path)(?:=|$)/;
const REPOSITORY_VARIABLE = /\bGIT_(?:DIR|WORK_TREE|COMMON_DIR)=/;
// git global options that take the next word as their value.
// `-C`, `--git-dir` and `--work-tree` take the next word as their value (`-c` after `-C <dir>` must still be scanned).
const GLOBAL_OPTIONS_WITH_VALUE = new Set([
  "-c",
  "-C",
  "--config-env",
  "--git-dir",
  "--work-tree",
  "--namespace",
  "--exec-path",
  "--attr-source",
]);
// Shell builtins that move a later command into another directory, so into another repository.
const DIRECTORY_CHANGERS = ["cd", "pushd", "popd", "chdir"];
// Wrapper programs whose own leading option changes the directory the wrapped command runs in: `env -C <dir>` /
// `--chdir`, `sudo -D <dir>` / `--chdir`. Options that take a value, so the value is not read as the command.
// `chroot` and `nsenter` relocate whatever they run: any invocation counts.
const DIRECTORY_WRAPPERS = new Map([
  ["chroot", { always: true }],
  ["nsenter", { always: true }],
  ["env", { option: /^(?:-[A-Za-z]*C|--chdir(?:=|$))/, valued: new Set(["-u", "-S", "-P", "-a"]) }],
  [
    "sudo",
    {
      option: /^(?:-[A-Za-z]*D|--chdir(?:=|$))/,
      valued: new Set(["-u", "-g", "-h", "-p", "-r", "-t", "-U", "-T", "-R"]),
    },
  ],
]);
// Inline config that changes where a push goes or what it sends: remote.<name>.url/pushurl/push/mirror,
// url.<base>.insteadOf/pushInsteadOf, push.default/followTags, branch.<name>.pushRemote, config includes.
const REDIRECTING_CONFIG = /^(?:remote|url|push|branch|include|includeif)\./i;
// Variables that inject config the same way (GIT_CONFIG_COUNT/_KEY_<n>, GIT_CONFIG_PARAMETERS) or swap a config file
// (GIT_CONFIG_GLOBAL, and HOME / XDG_CONFIG_HOME, where git finds the global one).
const CONFIG_VARIABLE = /\b(?:GIT_CONFIG(?:_[A-Z0-9_]+)?|HOME|XDG_CONFIG_HOME)=/;
// git commands that can move HEAD or a branch, or change where a push goes, before a push later in the same command
// runs: the approval names the HEAD the user saw. Read forms of `branch`, `config`, `remote`, `symbolic-ref` and
// `lfs` are told apart in READ_FORMS.
const MOVING_SUBCOMMANDS = new Set([
  "am",
  "bisect",
  "checkout",
  "cherry-pick",
  "commit",
  "fast-import",
  "fetch",
  "filter-branch",
  "filter-repo",
  "merge",
  "p4",
  "pull",
  "rebase",
  "replace",
  "reset",
  "revert",
  "subtree",
  "svn",
  "switch",
  "update-ref",
]);
const BRANCH_READ_OPTIONS = new Set(["--show-current", "-a", "-r", "-v", "-vv", "-l", "--list", "--all", "--remotes"]);
const CONFIG_READ_OPTIONS = new Set(["--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list"]);
const firstOperand = (words) => words.find((word) => !word.startsWith("-"));
// True when the arguments of that subcommand only read.
const READ_FORMS = {
  branch: (rest) => rest.every((word) => BRANCH_READ_OPTIONS.has(word)),
  config: (rest) => rest.some((word) => CONFIG_READ_OPTIONS.has(word)) || ["get", "list"].includes(firstOperand(rest)),
  remote: (rest) =>
    rest.every((word) => word === "-v" || word === "--verbose") || ["get-url", "show"].includes(firstOperand(rest)),
  "symbolic-ref": (rest) =>
    !rest.some((word) => ["-d", "--delete", "-m"].includes(word)) &&
    rest.filter((word) => !word.startsWith("-")).length <= 1,
  lfs: (rest) => rest[0] !== "migrate",
};

// The approval store, or null when it cannot load. Loaded only where a record is read or removed, so a broken
// install still runs the force check; every push then fails closed. The store alone reads approval records.
function loadGrants() {
  try {
    return require(path.join(__dirname, "lib", "approval-store.js"));
  } catch {
    return null;
  }
}

// Delete this repository's leftover sentinels of the former push mechanism at session start; nothing
// reads them any more. Scoped to the repository, as their names are
// (claude-push-auth-<repo-slug>-<branch-slug>): another project's are removed when a session starts
// there, and a session still running an earlier release keeps its own.
function wipeLegacySentinels(cwd) {
  let slug;
  try {
    const top = execFileSync("git", ["rev-parse", "--show-toplevel"], {
      cwd: cwd || process.cwd(),
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
      timeout: 5000,
    });
    slug = path
      .basename(top.trim())
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "");
  } catch {
    return;
  }
  try {
    for (const name of fs.readdirSync(getSentinelDir())) {
      if (slug && name.startsWith(`claude-push-auth-${slug}-`)) {
        fs.rmSync(path.join(getSentinelDir(), name), { force: true });
      }
    }
  } catch {}
}

/** Clean up the owning session's pending and spent tokens in the common dir. */
function wipeTokens({ cwd, session_id: sessionId }) {
  const grants = loadGrants();
  if (grants) grants.revokeSession({ cwd, sessionId });
}

// A git invocation split at its global options: the repository options it carries (`-C <dir>` as {name: "-C", value},
// any other spelling or option as {name} alone) and the words from its subcommand on. An unknown option reads as a flag.
function globalRepositoryOptions(words) {
  const options = [];
  let i = 1;
  for (; i < words.length && words[i].startsWith("-"); i += 1) {
    const word = words[i];
    if (word === "-C") {
      options.push({ name: "-C", value: words[i + 1] ?? "" });
      i += 1;
    } else if (REPOSITORY_OPTION.test(word)) {
      options.push({ name: word.split("=")[0] });
      if (!word.includes("=")) i += 1;
    } else if (GLOBAL_OPTIONS_WITH_VALUE.has(word)) {
      i += 1;
    }
  }
  return { options, rest: words.slice(i) };
}

const DIRECTORY_SPELLING =
  "the `-C` directory may point git at another repository: only one literal absolute path is covered (no space, " +
  "quote, backslash, glob, variable or substitution; on Windows write it with forward slashes)";
const NOT_ONE_WORKTREE_PUSH =
  "the command points git at another repository or work tree: only one `-C <absolute directory>` on the one push is " +
  "covered (no --git-dir, --work-tree, second -C, or -C on another git command)";

// The checkout the push runs in, or why none is covered: `{dir: null}` for the session cwd, `{dir}` for a WORKTREE PUSH
// (one `-C <literal absolute directory>` on the one push invocation, nothing else pointing git elsewhere), else `{reason}`.
// The lexer reads one command twice (decoded and coarse), so identical readings count once.
function repositoryTarget(command, deadline, grants) {
  const gits = programInvocations(command, "git", { deadline });
  if (gits === null) return { reason: "the command holds text the guard cannot read for a git invocation" };
  const pointed = gits
    .map(globalRepositoryOptions)
    .filter(({ options }) => options.length > 0)
    .map(({ options, rest }) => ({ options, push: asPush(rest) !== null }));
  if (pointed.length === 0) return { dir: null };
  // The directory's spelling is judged first: a quoted, spaced, escaped or variable path splits differently in the
  // lexer's two readings, and "second -C" would send the reader hunting for an option that is not there.
  const badDirectory = pointed
    .flatMap(({ options }) => options)
    .find((o) => o.name === "-C" && (grants.UNSAFE_DIRECTORY_WORD.test(o.value) || !path.isAbsolute(o.value)));
  if (badDirectory) return { reason: DIRECTORY_SPELLING };
  const [first] = pointed;
  const same = pointed.every((found) => JSON.stringify(found) === JSON.stringify(first));
  const [option] = first.options;
  if (!same || !first.push || first.options.length !== 1 || option.name !== "-C")
    return { reason: NOT_ONE_WORKTREE_PUSH };
  return { dir: option.value };
}

// The config keys a git invocation sets inline: `-c <key>=<value>`, `--config-env[=]<key>=<variable>`.
function inlineConfigKeys(words) {
  const keys = [];
  for (let i = 1; i < words.length && words[i].startsWith("-"); i += 1) {
    const word = words[i].replace(/["']/g, "");
    const next = (words[i + 1] || "").replace(/["']/g, "");
    if (word === "-c" || word === "--config-env") keys.push(next.split("=")[0]);
    else if (word.startsWith("--config-env=")) keys.push(word.slice("--config-env=".length).split("=")[0]);
    if (word === "-c" || word === "--config-env" || GLOBAL_OPTIONS_WITH_VALUE.has(word)) i += 1;
  }
  return keys;
}

// True when a wrapper invocation's leading options (up to the command it wraps) include its directory option.
function wrapperChangesDirectory(words, { always, option, valued }) {
  if (always) return true;
  for (let i = 1; i < words.length; i += 1) {
    const word = words[i];
    if (option.test(word)) return true;
    if (valued.has(word)) i += 1;
    else if (!word.startsWith("-") && !word.includes("=")) return false;
  }
  return false;
}

// Why no approval can cover this command — the user runs it by hand — or null: a directory change, another
// repository, inline config redirecting the push, or a push reading outside the approved branch's push.
function uncoveredProblem(command, pushReadings, scope, deadline, target) {
  for (const name of DIRECTORY_CHANGERS) {
    const found = programInvocations(command, name, { deadline });
    if (found === null) return "the command holds text the guard cannot read for a directory change";
    if (found.length > 0) return `the command changes directory (${name}), so the push may run in another repository`;
  }
  const gits = programInvocations(command, "git", { deadline });
  if (gits === null) return "the command holds text the guard cannot read for a git invocation";
  for (const [name, wrapper] of DIRECTORY_WRAPPERS) {
    const found = programInvocations(command, name, { deadline });
    if (found === null) return "the command holds text the guard cannot read for a directory change";
    if (found.some((words) => wrapperChangesDirectory(words, wrapper))) {
      return `the command runs through \`${name}\` with an option that changes directory, so the push may run in another repository`;
    }
  }
  if (REPOSITORY_VARIABLE.test(command)) {
    return "the push points git at another repository or work tree (GIT_DIR, GIT_WORK_TREE, GIT_COMMON_DIR)";
  }
  if (target.reason) return target.reason;
  if (CONFIG_VARIABLE.test(command)) {
    return "a GIT_CONFIG, HOME or XDG_CONFIG_HOME assignment swaps config that can change where the push goes";
  }
  const key = gits.flatMap(inlineConfigKeys).find((name) => REDIRECTING_CONFIG.test(name));
  if (key) return `inline config ${key} can change where the push goes or what it sends`;
  return pushReadings.map((reading) => readingScopeProblem(reading, scope)).find(Boolean) || null;
}

// Why another git command beside the push may move HEAD or a branch, or redirect the push, before it runs, or null.
// The approval names the HEAD the user saw: that command runs in its own Bash call first, then the push is asked for.
function movingGitProblem(otherReadings) {
  for (const reading of otherReadings) {
    const [subcommand = "", ...rest] = cleanWords(reading);
    const name = subcommand.toLowerCase();
    const readForm = READ_FORMS[name];
    if (MOVING_SUBCOMMANDS.has(name) || (readForm && !readForm(rest))) {
      return `the command also runs \`git ${name}\`, which can move HEAD or a branch, or redirect the push, before it runs`;
    }
  }
  return null;
}

// The configured remote names of the checkout at `cwd`, listed with git's discovery variables removed, as the
// library resolves the checkout; none when git cannot list them.
function configuredRemotes(cwd, grants) {
  const env = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (!grants.DISCOVERY_ENV.includes(key.toUpperCase())) env[key] = value;
  }
  try {
    return execFileSync("git", ["remote"], {
      cwd: cwd || process.cwd(),
      env,
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
      timeout: 5000,
    })
      .split(/\r?\n/)
      .filter(Boolean);
  } catch {
    return [];
  }
}

/** Resolve the default for a plain push using Git's remote selection precedence. */
function defaultPushRemote(here, remotes, grants) {
  const env = Object.fromEntries(
    Object.entries(process.env).filter(([key]) => !grants.DISCOVERY_ENV.includes(key.toUpperCase())),
  );
  for (const key of [`branch.${here.branch}.pushRemote`, "remote.pushDefault", `branch.${here.branch}.remote`]) {
    try {
      const value = execFileSync("git", ["config", "--get", key], {
        cwd: here.dir || process.cwd(),
        env,
        encoding: "utf8",
        stdio: ["ignore", "pipe", "ignore"],
        timeout: 5000,
      }).replace(/\r?\n$/, "");
      return remotes.includes(value) ? value : null;
    } catch (error) {
      if (error.status !== 1) return null;
    }
  }
  return remotes.length === 1 ? remotes[0] : remotes.includes("origin") ? "origin" : null;
}

// A reason computed in the `-C` checkout `dir` names it: the session's own cwd is another checkout, so "the current
// branch" would otherwise read as the cwd's.
function inCheckout(reason, dir) {
  return dir ? `${reason} [in ${dir}]` : reason;
}

// The hint for a refspec naming a branch that another worktree of the project has checked out, or "": that branch is
// pushed as `git -C <that worktree> push <remote> <branch>`, which a `git-push` question showing it can cover.
function siblingWorktreeHint(reason, cwd, grants) {
  // A path the `-C` form cannot carry gets no hint (the guard would refuse it): `grants.UNSAFE_DIRECTORY_WORD`.
  const named = /another ref \(([^)]+)\) than/.exec(reason);
  if (!named) return "";
  const env = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (!grants.DISCOVERY_ENV.includes(key.toUpperCase())) env[key] = value;
  }
  let listing;
  try {
    listing = execFileSync("git", ["worktree", "list", "--porcelain"], {
      cwd: cwd || process.cwd(),
      env,
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
      timeout: 5000,
    });
  } catch {
    return "";
  }
  const block = listing
    .split(/\r?\n\r?\n/)
    .find((entry) => entry.split(/\r?\n/).includes(`branch refs/heads/${named[1]}`));
  const dir = block && /^worktree (.+)$/m.exec(block)?.[1];
  if (!dir || grants.UNSAFE_DIRECTORY_WORD.test(dir) || !path.isAbsolute(dir)) return "";
  return (
    ` — branch ${named[1]} is checked out in ${dir}: push it as \`git -C ${dir} push <remote> ${named[1]}\` after ` +
    "a git-push question that shows that command"
  );
}

/** Explain why the actual push cannot use a run approval. */
function runPushShapeProblem(reading, branch) {
  const [program, ...words] = reading;
  if (program.toLowerCase() !== "push" || words.some((word) => word.startsWith("-"))) {
    return "the run's push approval covers only \`git push <remote> <branch>\` with no option";
  }
  if (words.length !== 2 || words[1] !== branch) {
    return "the push is not exactly the \`git push <remote> <branch>\` the run's question showed";
  }
  return null;
}

/** Resolve the destination once and ask the store whether an approval covers this push, spending it if one does. */
function tokenProblem(grants, here, data, reading, remotes) {
  const operand = pushRemoteOperand(reading);
  const remote = operand ?? (reading[0].toLowerCase() === "push" ? defaultPushRemote(here, remotes, grants) : null);
  const spent = grants.covers({
    kind: "push",
    cwd: data.cwd,
    callId: data.tool_use_id,
    sessionId: data.session_id,
    checkout: here.checkout,
    transcriptPath: data.transcript_path,
    push: {
      cwd: here.dir,
      branch: here.branch,
      head: here.head,
      remote,
      operand,
      runProblem: runPushShapeProblem(reading, here.branch),
    },
  });
  return spent.ok ? null : inCheckout(spent.reason, here.checkout.explicit ? here.dir : null);
}

/** Keep conservative readings only when the tokenizer could not supply their argument boundaries. */
function approximatePushes(exact, readings) {
  const keys = new Set(exact.map(readingKey));
  return readings.filter(
    (args) =>
      asPush(args) !== null &&
      !keys.has(readingKey(args)) &&
      !keys.has(readingKey(cleanWords(args))) &&
      !keys.has(readingKey(cleanWords(args, false))),
  );
}

// The verdict on a non-force push, or null after spending the token. `kind` picks the advice: `ask` (the git-push
// question can cover it), `byHand` (no approval can: the user runs it), `agent` (a spawned agent's call). Order:
// the library, the caller, the checkout, the command's shape, its scope, git beside it, then the token. Reasons never
// echo token values.
function pushVerdict(command, data, inspection) {
  const grants = loadGrants();
  if (!grants)
    return { kind: "ask", reason: "commit-guard cannot load the approval store (hooks/lib) to read the push token" };
  if (data.agent_id) return { kind: "agent", reason: "a spawned agent never spends the user's push approval" };
  const session = grants.checkoutRoot(data.cwd);
  if (session.reason) return { kind: "ask", reason: session.reason };
  // The checkout the push runs in: the session cwd, or the `-C` directory of a worktree push, which must itself be a
  // checkout of the session project. A target no approval can cover is reported by `uncoveredProblem` below.
  const target = repositoryTarget(command, inspectionNow() + 1000, grants);
  const home = target.dir ? grants.siblingCheckout(target.dir, data.cwd) : session;
  if (home.reason) return { kind: "byHand", reason: home.reason };
  const checkout = target.dir || data.cwd;
  const here = grants.gitHead(checkout);
  // No branch to approve on (detached HEAD, no commit): a question can never record, so Claude fixes the checkout first.
  if (here.reason) return { kind: "checkout", reason: inCheckout(here.reason, target.dir) };
  here.dir = checkout;
  // The spend proves the approving question showed this checkout: a `-C` push needs a question naming that worktree.
  here.checkout = { toplevel: home.toplevel, explicit: Boolean(target.dir) };
  // A branch substitution runs in the session cwd, not in the `-C` directory, so it names no branch of the target.
  const scoped = target.dir ? command : substitutePushBranch(command, here.branch);
  // Git discovery can outlast the text budget; substituted text gets its own bounded inspection phase.
  const info = scoped === command ? inspection : { ...inspection, deadline: inspectionNow() + 1000 };
  const all = scoped === command ? inspection.readings : gitSubcommandArgs(scoped, info);
  const readings = info.exactReadings || [];
  const pushReadings = readings.filter((args) => asPush(args) !== null);
  if (!pushReadings.length) return { kind: "byHand", reason: "the push's arguments could not be read exactly" };
  if (!info.unreadable && approximatePushes(pushReadings, all).length > 0) {
    return { kind: "ask", reason: "the command holds more than one push reading" };
  }
  const repeated = repeatProblem(scoped, pushReadings);
  if (repeated) return { kind: "ask", reason: repeated };
  const scope = { branch: here.branch, remotes: configuredRemotes(checkout, grants) };
  // Remote discovery is subprocess time, so scope inspection starts a fresh text-only budget.
  const uncovered = uncoveredProblem(scoped, pushReadings, scope, inspectionNow() + 1000, target);
  if (uncovered) {
    // A branch checked out in a sibling worktree is pushed through `-C`: a question can cover that, so ask, not by hand.
    const hint = target.dir ? "" : siblingWorktreeHint(uncovered, data.cwd, grants);
    return hint ? { kind: "ask", reason: uncovered + hint } : { kind: "byHand", reason: uncovered };
  }
  const moving = movingGitProblem(readings.filter((args) => asPush(args) === null));
  if (moving) return { kind: "ask", reason: moving };
  const token = tokenProblem(grants, here, data, pushReadings[0], scope.remotes);
  return token ? { kind: "ask", reason: token } : null;
}

const PUSH_ADVICE = {
  ask:
    "Pushes are never auto-armed: each push needs the user's own approval. Invoke one AskUserQuestion with header " +
    "`git-push` and options exactly `Approve` / `Decline`, whose question shows the branch, the target and the command " +
    "you will run. The user's `Approve` records a single-use token (claude-push-approval.json in the git common dir, " +
    "15 min) for one push of this branch at this HEAD to the configured remote shown in the question — `git push [-u] [<remote>] " +
    "[HEAD|<branch>][:<branch>]`, remote and branch written out — run from this checkout as the only push in its Bash " +
    "command, beside no git that moves HEAD. To push another checkout of this project (a worktree) without changing " +
    "directory, write the push as `git -C <absolute worktree path> push <remote> <branch>` — path unquoted, no space or " +
    "backslash (on Windows with forward slashes), branch written out — in the question's one inline code span and in " +
    "the Bash call; the question's branch, HEAD and commits are then that worktree's (read them with `git -C <path>`) " +
    "and its first line says it is that worktree, not this session's checkout. The token binds that worktree's branch " +
    "and HEAD, and a worktree push runs only on a question that showed that worktree. A resolve run may instead ask " +
    "once at its start with header `git-push-run` (a `git push <remote> <branch>` span, or `git -C <absolute worktree " +
    "path> push <remote> <branch>` for a worktree, and the PR head commit id in the question); that token allows one " +
    "such push while HEAD descends from that head. Never create, copy or edit a token yourself.",
  byHand:
    "A push approval covers only one push of the branch checked out where the push runs, at the approved HEAD, to a " +
    "configured remote name — `git push [-u] [<remote>] [HEAD|<branch>][:<branch>]`, remote and branch written out, " +
    "run from this checkout, or as `git -C <absolute worktree path> push …` for another worktree of this project (path " +
    "unquoted, no space or backslash) — so no `git-push` answer can cover this one; do not ask for it. Give the user " +
    "the exact command to run by hand in their own shell, or write the push in one of those plain forms when a plain " +
    "push of the branch checked out there is what the task needs.",
  checkout:
    "A push is approved on a named branch at a commit, so no `git-push` answer can record for this checkout yet: " +
    "check out a named branch (with a commit) there in its own Bash call, then ask the git-push question and push. " +
    "Asking now would record nothing.",
  agent: "Only the lead session spends the user's push approval: hand the push back to it.",
  fault:
    "commit-guard fails closed: no push runs until it can check the approval. Retry; if it persists, reinstall the " +
    "foundry plugin.",
};

// The rule's grant check: one line on stdout, exit 0 for a valid grant, 1 otherwise.
function runGrantCheck() {
  const grants = loadGrants();
  const status = grants
    ? grants.covers({ kind: "grant", cwd: process.cwd() })
    : { ok: false, reason: "commit-guard cannot load the approval store (hooks/lib)" };
  process.stdout.write(status.ok ? `${status.line}\n` : `no grant: ${status.reason}\n`);
  process.exitCode = status.ok ? 0 : 1;
}

let raw = "";

/** Request ordinary permission when command inspection cannot establish git's arguments. */
function askInspection(command, reason, executable = false) {
  if (executable || namesProgram(command, "git")) {
    if (reason.includes("size limit") && /\bcommit\b/i.test(command))
      reason += "; pass a long commit message with -F <file>";
    process.stdout.write(
      JSON.stringify({
        hookSpecificOutput: {
          hookEventName: "PreToolUse",
          permissionDecision: "ask",
          permissionDecisionReason: `commit-guard cannot read this command exactly: ${reason}; it may hold a push or GitHub write the guard could not read`,
        },
      }),
    );
  }
  process.exit(0);
}

/** Stop before approval lookup when a reading requests a force update. */
function blockForcePush() {
  process.stderr.write(
    "git push blocked — force-push is forbidden on any branch. No override, no token bypasses this.\n",
  );
  process.exit(2);
}

function handlePayload() {
  let data;
  try {
    data = JSON.parse(raw);
  } catch {
    process.exit(0);
  }

  const { hook_event_name, tool_name, tool_input } = data;

  // --- SessionStart: no approval carries over from a prior session; a compaction continues the same session ---
  if (hook_event_name === "SessionStart") {
    if (data.source !== "compact") wipeTokens(data);
    wipeLegacySentinels(data.cwd);
    process.exit(0);
  }

  // --- UserPromptSubmit: wipe on /clear ---
  if (hook_event_name === "UserPromptSubmit") {
    const prompt = (data.prompt || data.user_message || "").trim();
    if (/^\/clear\b/.test(prompt)) wipeTokens(data);
    process.exit(0);
  }

  // --- PreToolUse: guard git push (git commit is prompt-discipline only) ---
  if (tool_name !== "Bash" && tool_name !== "Monitor") process.exit(0);

  const command = (tool_input && tool_input.command) || "";
  if (typeof command !== "string") process.exit(0);
  const info = { deadline: inspectionNow() + 1000 };
  try {
    if (gitSubcommandArgs === null) {
      askInspection(command, "cannot load hooks/lib/shell-git.js");
    }
    info.coarseReadings = coarseGitSubcommandArgs?.(command, info) || [];
    // Anchoring on /^\s*git push\b/ would miss `git -C /path push`, a push after
    // a shell operator, and one inside a group or behind a prefix; all reach the
    // same remote. Inspect every invocation the library finds instead.
    const all = gitSubcommandArgs(command, info);
    info.readings = all;
    const exact = (info.exactReadings || []).filter((args) => asPush(args) !== null);
    const approximate = approximatePushes(exact, [
      ...(info.unreadable ? [] : all),
      ...info.coarseReadings,
      ...(info.prefixReadings || []),
    ]);
    // Force-push is forbidden on any branch, always — checked before any
    // token lookup, so a valid push token never bypasses it.
    const exactVerdicts = exact.map(classifyGit);
    if (exactVerdicts.some(({ force }) => force) || approximate.some((args) => classifyGit(args).force))
      blockForcePush();
    if (info.unreadable && !exact.length) {
      askInspection(command, info.unreadableReason || "unreadable shell syntax", info.unreadableExecutable);
    }
    // A dry run sends nothing: no token needed, none spent.
    if (
      (!exact.length && !approximate.length) ||
      (exact.length && !approximate.length && exactVerdicts.every(({ dryRun }) => dryRun))
    ) {
      // The lexer adds a synthetic force reading for syntax it cannot read exactly, so this branch also catches commands
      // naming no git at all (`echo ${(U)HOME}`): ask only when the command names git or its program word is
      // unreadable, never apply a synthetic force ban.
      if (info.unreadable)
        askInspection(command, info.unreadableReason || "unreadable shell syntax", info.unreadableExecutable);
      process.exit(0);
    }

    // Any exception from here on exits 2, a thrown inspection deadline excepted (it asks): exit 1 is a non-blocking
    // error, which would let the push run.
    let verdict;
    try {
      verdict = pushVerdict(command, data, info);
    } catch (error) {
      if (error.message === "command inspection deadline exceeded") askInspection(command, error.message);
      verdict = { kind: "fault", reason: `the push approval check failed (${(error && error.message) || error})` };
    }
    if (verdict) {
      process.stderr.write(`git push blocked — ${verdict.reason}.\n${PUSH_ADVICE[verdict.kind]}\n`);
      process.exit(2);
    }

    if (info.unreadable)
      askInspection(command, info.unreadableReason || "unreadable shell syntax", info.unreadableExecutable);

    process.exit(0);
  } catch (error) {
    if ((info.coarseReadings || []).some((args) => classifyGit(args).force)) blockForcePush();
    askInspection(command, (error && error.message) || "lexer error");
  }
}

// `--check-grant` reads no stdin, so no payload reaches anything in that mode.
if (process.argv[2] === "--check-grant") {
  runGrantCheck();
} else {
  process.stdin.on("data", (chunk) => (raw += chunk));
  process.stdin.on("end", handlePayload);
}
