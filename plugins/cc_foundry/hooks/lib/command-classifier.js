// command-classifier.js — the one parser the guards share to classify a git push or a gh invocation.
//
// Classifies arguments read by the shell lexer (lib/shell-git.js) and checks which push shapes an approval covers.
// No I/O or approval records.
//   * git push: whether a git invocation pushes (`asPush`), whether it forces (`isForcePush`), whether it only does a
//     dry run (`isDryRun`), and the options and operands git parses (`parsePushWords`).
//   * gh: which approval scope a gh invocation needs (`ghScopeId`) and whether it is a CI run action (`ghRunReason`).
// commit-guard.js, gh-write-guard.js and the approval backend all read commands through this module, so a guard and
// the approval writer never classify the same command differently.

"use strict";

const path = require("path");

// git's commands that update refs on a remote: `send-pack` is push's plumbing, `http-push` its WebDAV transport.
const PUSH_SUBCOMMANDS = ["push", "send-pack", "http-push"];
// git programs whose own `push` subcommand writes to a remote: `git subtree … push` runs `git push`, `git lfs push`
// uploads LFS objects.
const PUSH_WRAPPERS = ["subtree", "lfs"];
// A `git remote-<transport>` helper reads `push +src:dst` commands on stdin, which no reading sees, so it reads as a
// force push.
const REMOTE_HELPER_PUSH = ["push", "--force"];
// Long options whose any prefix git accepts (`--mir` = `--mirror`). A prefix git finds ambiguous (`--f`:
// `--follow-tags` or `--force`) is refused before anything is pushed, so counting it costs nothing. `--follow-tags`
// itself is a prefix of none of them.
const FORCE_LONG_OPTIONS = ["force", "force-with-lease", "force-if-includes", "mirror"];
// Until a push value is known to be one argv word, expansion may introduce another option or operand.
const UNSETTLED_WORD = /[$`*?\[\]{}~]/;
// What one push approval covers (user decision "approved branch only"): one push of the current branch at the
// approved HEAD to a configured remote name. Options one approval may carry; every other one is outside it — the
// deleting, pruning and every-ref ones (`--delete`, `--prune`, `--all`, `--branches`, `--tags`, `--follow-tags`), a
// destination (`--repo`), a program run for the remote (`--receive-pack`, `--exec`), submodule pushes, any
// abbreviation (`--del`, `--pru`). Exact names only: git takes any unambiguous prefix, so a prefix rule would have to
// track git's whole option table (git-push(1), 2.54).
const PUSH_COVERED_OPTIONS = new Set([
  "--set-upstream",
  "--quiet",
  "--verbose",
  "--progress",
  "--no-progress",
  "--atomic",
  "--no-atomic",
  "--porcelain",
  "--verify",
  "--no-verify",
  "--thin",
  "--no-thin",
  "--ipv4",
  "--ipv6",
  "--signed",
  "--no-signed",
  "--push-option",
  "--no-recurse-submodules",
  "--no-force-with-lease",
  "--no-force-if-includes",
  "--no-follow-tags",
]);
// `--option=<value>` forms one approval may carry, with the values allowed (null: any).
const PUSH_COVERED_VALUES = new Map([
  ["--signed", null],
  ["--push-option", null],
  ["--recurse-submodules", new Set(["check", "no"])],
]);
// Long options that take the next word as their value when written without `=`.
const PUSH_VALUE_OPTIONS = new Set(["--push-option", "--repo", "--receive-pack", "--exec"]);
// Short options one approval may carry. `-o` takes a value, `-n` is a dry run, `-d` deletes, `-f` forces.
const PUSH_COVERED_SHORT = new Set(["u", "q", "v", "4", "6"]);
// `<group> <verb>` of the gh commands the `gh-run` scope covers.
const GH_RUN_COMMANDS = new Set(["workflow run", "run rerun", "run cancel"]);

// Of git push's short options only `-f` uses the letter f, so any short cluster containing it is a force. A long
// option is a force when its name (before any `=`) starts with `force` or is a prefix of a FORCE_LONG_OPTIONS entry;
// never a substring test, since `--follow-tags` also contains an f and is not a force.
function isForceFlag(option) {
  const name = option.slice(2);
  return name.startsWith("force") || (name !== "" && FORCE_LONG_OPTIONS.some((force) => force.startsWith(name)));
}

// A push carrying force in any spelling can never be authorized — checked before any token lookup so a valid push
// token cannot bypass the force block. Spellings caught: `-f` and any short cluster carrying it, any `--force*` and
// any abbreviation git accepts for one, `--mirror` and its abbreviations, and a `+`-prefixed refspec. `pushArgs` is
// one invocation's arguments from `push` on, as lib/shell-git.js reads them. Ref deletion (`:ref`, `--delete`,
// `--prune`) is not a force: it needs a push token like any push.
function isForcePush(pushArgs) {
  const parsed = parsePushWords(pushArgs.slice(1));
  return parsed.force || parsed.operands.slice(parsed.namedRepo ? 0 : 1).some((ref) => ref.startsWith("+"));
}

// One reading's push arguments from `push` on, or null when it pushes nothing. git runs a program that is not a
// builtin by file name, so on a case-insensitive file system `git HTTP-PUSH`, `git SUBTREE` and `git REMOTE-HTTPS` run
// the push programs: the name is matched lower-cased. `subtree … push` and `lfs … push` count with a word `push`
// anywhere after them (fail closed); any `remote-<transport>` helper is a force push (REMOTE_HELPER_PUSH).
function asPush(args) {
  const [subcommand = "", ...rest] = args;
  const program = subcommand.toLowerCase();
  if (PUSH_SUBCOMMANDS.includes(program)) return ["push", ...rest];
  if (PUSH_WRAPPERS.includes(program) && rest.includes("push")) return ["push", ...rest];
  if (program.startsWith("remote-")) return REMOTE_HELPER_PUSH;
  return null;
}

// One reading's words as git receives them: quote and backslash-escape characters dropped, the list cut at a comment,
// redirections and their targets left out — so the lexer's precise and coarse readings of one push read alike. A word
// starting `#` before quote removal is a comment; a quoted `#` word is an argument.
function cleanWords(args, comments = true) {
  const words = [];
  for (let i = 0; i < args.length; i += 1) {
    if (comments && args[i].startsWith("#")) break;
    const word = args[i].replace(/["'\\]/g, "");
    if (/^\d*(?:[<>]+|&>+)&?$/.test(word))
      i += 1; // a bare operator: its target is the next word
    else if (!/[<>]/.test(word)) words.push(word);
  }
  return words;
}

// `git push` arguments as git parses them: `--` ends the options, options may follow the operands. Collects the
// operands, every option one approval never covers, and whether the last dry-run option asks for a dry run.
function parsePushWords(words) {
  const parsed = { operands: [], uncovered: [], dryRun: false, force: false, namedRepo: false, unsettled: false };
  for (let i = 0; i < words.length; i += 1) {
    const word = words[i];
    if (word === "--") {
      parsed.operands.push(...words.slice(i + 1));
      break;
    }
    let takesNext = false;
    if (word.startsWith("--")) takesNext = readLongOption(word, parsed);
    else if (word.length > 1 && word.startsWith("-")) takesNext = readShortCluster(word, parsed);
    else parsed.operands.push(word);
    if (word.startsWith("-") && UNSETTLED_WORD.test(word)) parsed.unsettled = true;
    if (takesNext && UNSETTLED_WORD.test(words[i + 1] ?? "")) parsed.unsettled = true;
    if (takesNext) i += 1;
  }
  return parsed;
}

// One long push option into `parsed`; true when it takes the next word as its value.
function readLongOption(word, parsed) {
  const eq = word.indexOf("=");
  const name = eq < 0 ? word : word.slice(0, eq);
  if (isForceFlag(name)) parsed.force = true;
  if (name === "--repo") parsed.namedRepo = true;
  if (name === "--dry-run" || name === "--no-dry-run") {
    if (eq < 0) parsed.dryRun = name === "--dry-run";
    else parsed.uncovered.push(name);
    return false;
  }
  const values = PUSH_COVERED_VALUES.get(name);
  const covered =
    eq < 0
      ? PUSH_COVERED_OPTIONS.has(name)
      : values !== undefined && (values === null || values.has(word.slice(eq + 1)));
  if (!covered) parsed.uncovered.push(name);
  return eq < 0 && PUSH_VALUE_OPTIONS.has(name);
}

// One short push option cluster (`-uq`) into `parsed`; true when its `-o` takes the next word as its value. `-o`
// takes the rest of the cluster when there is one (`-on`: push option `n`, no dry run).
function readShortCluster(word, parsed) {
  const cluster = word.slice(1);
  const valueAt = cluster.indexOf("o");
  for (const letter of valueAt < 0 ? cluster : cluster.slice(0, valueAt)) {
    if (letter === "n") parsed.dryRun = true;
    else if (letter === "f") parsed.force = true;
    else if (!PUSH_COVERED_SHORT.has(letter)) parsed.uncovered.push(`-${letter}`);
  }
  return valueAt === cluster.length - 1;
}

// True when this push reading sends nothing: `git push --dry-run`/`-n`, `git lfs push --dry-run`. Only with no option
// that could undo it and no word set at run time, which may expand to `--no-dry-run`.
function isDryRun(reading) {
  const words = reading.slice(1);
  if (words.some((word) => UNSETTLED_WORD.test(word))) return false;
  const program = reading[0].toLowerCase();
  if (program === "lfs") {
    const options = words.slice(1).filter((word) => word.startsWith("-"));
    return words[0] === "push" && options.length > 0 && options.every((word) => word === "--dry-run");
  }
  if (program !== "push") return false;
  const parsed = parsePushWords(words);
  return parsed.dryRun && parsed.uncovered.length === 0;
}

// The lexer's coarse operator split (lib/shell-git.js `coarseSegments`): an operator inside quotes
// only adds a segment, which can only add a count.
const COARSE_OPERATORS = /(?:\|\||&&|[;&|\n`()])/;
// A segment running git with a push-family word after it. `push` inside a ref (`refs/heads/push`,
// `push-fix`) is no push word; `alias.p=push` is.
const GIT_THEN_PUSH = /(?<![\w.-])git(?:\.exe)?(?![\w.-])[\s\S]*?(?<![\w./-])(?:push|send-pack|http-push)(?![\w./-])/i;
// Constructs that run their body more than once: one approval would push again and again.
const LOOP_KEYWORDS = new Set(["for", "while", "until", "select"]);
const REPEAT_RUNNERS = new Set(["watch", "parallel", "xargs"]);
const FUNCTION_DEFINITION = /(?:^|[\s;&|{(])(?:function\s+[\w.-]+|[\w.-]+\s*\(\s*\))\s*\{/;

// A word whose value the shell sets at run time.
const DYNAMIC_WORD = /[$`]/;
// Substitutions that print the current branch: a push spelled with one names the branch it is on.
const BRANCH_COMMANDS = [
  "git branch --show-current",
  "git rev-parse --abbrev-ref HEAD",
  "git symbolic-ref --short HEAD",
];
const BRANCH_SUBSTITUTION = new RegExp(
  BRANCH_COMMANDS.flatMap((text) => [`"\\$\\(${text}\\)"`, `\\$\\(${text}\\)`, `"\`${text}\`"`, `\`${text}\``]).join(
    "|",
  ),
  "g",
);
// A branch name the shell reads as one plain word, safe to put in place of its substitution.
const PLAIN_BRANCH = /^[A-Za-z0-9._/][A-Za-z0-9._/-]*$/;

/** Substitute a known current branch only when the shell reads it as one plain word. */
function substitutePushBranch(command, branch) {
  return typeof branch === "string" && PLAIN_BRANCH.test(branch)
    ? command.replace(BRANCH_SUBSTITUTION, branch)
    : command;
}

// One push reading as a comparable key: its words joined by spaces, words the shell sets at run time left out. The
// precise and coarse readings split a substitution (`"$(…)"` against `"$`) and a quoted space (`'a b'` against `a`,
// `b`) differently, which is no second push; a push inside a substitution is a reading of its own and still counts,
// and every reading still passes the scope check on its own.
function readingKey(args) {
  return args.filter((word) => !DYNAMIC_WORD.test(word)).join(" ");
}

// Why the push's destination word is not a configured remote name, or null. No word: git picks a configured remote.
function remoteProblem(remote, scope) {
  if (remote === undefined) return null;
  if (DYNAMIC_WORD.test(remote)) return "a variable or substitution names the remote";
  return scope.remotes.includes(remote)
    ? null
    : "the destination is not a configured remote name (a URL, a path or an unknown name)";
}

// Why one refspec is not the current branch pushed to its own name, or null: source `HEAD`, `<branch>` or
// `refs/heads/<branch>`; destination, when given, `<branch>` or `refs/heads/<branch>`.
function refspecProblem(spec, scope, destinationAllowed) {
  if (DYNAMIC_WORD.test(spec)) return "a variable or substitution names a refspec";
  const names = [scope.branch, `refs/heads/${scope.branch}`];
  const colon = spec.indexOf(":");
  const source = colon < 0 ? spec : spec.slice(0, colon);
  if (source === "") return "an empty source refspec deletes the remote ref";
  if (source !== "HEAD" && !names.includes(source)) {
    return `the refspec pushes another ref (${source}) than the current branch ${scope.branch}`;
  }
  if (colon >= 0 && !(destinationAllowed && names.includes(spec.slice(colon + 1)))) {
    return `the refspec updates another remote ref than the current branch ${scope.branch}`;
  }
  return null;
}

// Why one push reading is outside what an approval covers, or null.
function readingScopeProblem(reading, scope) {
  const program = reading[0].toLowerCase();
  const words = reading.slice(1);
  if (program === "lfs") {
    if (words[0] !== "push") return "`git lfs` options before `push` are not covered";
    const options = words.slice(1).filter((word) => word.startsWith("-"));
    if (options.length > 0) return `it carries ${options.join(" ")}, which a push approval never covers`;
    const [remote, ...refs] = words.slice(1);
    return remoteProblem(remote, scope) || refs.map((ref) => refspecProblem(ref, scope, false)).find(Boolean) || null;
  }
  if (program !== "push") return `\`git ${program}\` is not a push of the current branch to a configured remote`;
  const parsed = parsePushWords(words);
  if (parsed.unsettled) return "a push option or its value may expand at run time";
  if (parsed.uncovered.length > 0) {
    return `it carries ${parsed.uncovered.join(" ")}, which a push approval never covers`;
  }
  const [remote, ...refspecs] = parsed.operands;
  return (
    remoteProblem(remote, scope) || refspecs.map((spec) => refspecProblem(spec, scope, true)).find(Boolean) || null
  );
}

// Why this command is not one push run once, or null: one push reading, once its quoting, comment, redirections and
// run-time words are set aside; one segment running git with a push word (split at operators as the lexer's coarse
// pass does: `git push; git push` reads the same twice); no loop, function definition, `watch`, `parallel` or `xargs`.
function repeatProblem(command, pushReadings) {
  if (new Set(pushReadings.map(readingKey)).size > 1) return "the command holds more than one push";
  const segments = command.split(COARSE_OPERATORS);
  if (segments.filter((segment) => GIT_THEN_PUSH.test(segment)).length > 1) {
    return "the command holds more than one push";
  }
  const words = command.split(/[\s;&|()`{}]+/).map((word) => word.replace(/["']/g, ""));
  const leading = segments.map((segment) => segment.trim().split(/\s+/)[0] || "");
  if (
    leading.some((word) => LOOP_KEYWORDS.has(word)) ||
    words.some((word) => REPEAT_RUNNERS.has(path.basename(word).toLowerCase())) ||
    FUNCTION_DEFINITION.test(command)
  ) {
    return "the command repeats what it runs (a loop, a function, watch, parallel or xargs), so it could push again";
  }
  return null;
}

/** Read the remote operand from a token's displayed command or the actual push. */
function pushRemoteOperand(reading) {
  const [program, ...words] = reading;
  return program.toLowerCase() === "lfs" ? words[1] : parsePushWords(words).operands[0];
}

/**
 * The classification of one git invocation's words from its subcommand on: does it push, force, or only dry-run.
 *
 * @param {string[]} args The words after `git` and its global options, as the lexer read them.
 * @returns {{push: boolean, force: boolean, dryRun: boolean}}
 */
function classifyGit(args) {
  const push = asPush(args);
  if (push === null) return { push: false, force: false, dryRun: false };
  const force = isForcePush(push);
  return { push: true, force, dryRun: !force && isDryRun(args) };
}

/**
 * The first two words of a gh invocation that are no flag, lower-cased, under both readings of an unknown flag: it
 * stands alone, or takes the next word as its value (`-R`/`--repo` always do; gh follows the second reading). Words
 * after `--` are positional.
 *
 * @param {string[]} args The words after the program word.
 * @returns {string[][]} One list of at most two words per reading, bare reading first.
 */
function ghPositionalReadings(args) {
  return [false, true].map((unknownTakesValue) => {
    const positional = [];
    for (let i = 0; i < args.length && positional.length < 2; i += 1) {
      const arg = args[i];
      if (arg === "--") {
        positional.push(...args.slice(i + 1, i + 3 - positional.length).map((word) => word.toLowerCase()));
        break;
      }
      if (arg.length > 1 && arg.startsWith("-")) {
        // A flag takes the next word only when written alone: `--flag` or `-f`, never `--flag=v` or a cluster.
        const bare = arg.startsWith("--") ? !arg.includes("=") : arg.length === 2;
        if (bare && (arg === "-R" || arg === "--repo" || unknownTakesValue)) i += 1;
      } else {
        positional.push(arg.toLowerCase());
      }
    }
    return positional;
  });
}

/**
 * The `gh-write-guard.js` reason (`gh workflow run`, `gh run rerun`, `gh run cancel`) of a gh invocation that is a CI
 * run action, or null. Either reading naming a run action makes the invocation one: gh follows the value-taking
 * reading, so a flag value equal to a sibling verb must not hide the run action.
 *
 * @param {string[]} args The words after the program word.
 * @returns {string|null}
 */
function ghRunReason(args) {
  for (const positional of ghPositionalReadings(args)) {
    // Exactly a group word and a verb word: one quoted word holding a space (`gh "workflow run"`) is no command.
    if (positional.length === 2 && GH_RUN_COMMANDS.has(positional.join(" "))) return `gh ${positional.join(" ")}`;
  }
  return null;
}

/**
 * The approval scope id (`gh-run-once`, `gh-api-once` or `gh-write-once`) a gh invocation belongs to. The one place
 * that decides the scope: the guard asks it for the invocation it blocks and the writer for every approved command,
 * so the two never disagree. A run action wins; `gh api` counts only when both readings of an unknown flag make `api`
 * the command word, so an ambiguous spelling keeps `gh-write-once`.
 *
 * @param {string[]} args The words after the program word.
 * @returns {string}
 */
function ghScopeId(args) {
  if (ghRunReason(args) !== null) return "gh-run-once";
  const readings = ghPositionalReadings(args);
  return readings.every((positional) => positional[0] === "api") ? "gh-api-once" : "gh-write-once";
}

module.exports = {
  GH_RUN_COMMANDS,
  PUSH_COVERED_OPTIONS,
  asPush,
  classifyGit,
  cleanWords,
  ghPositionalReadings,
  ghRunReason,
  ghScopeId,
  isDryRun,
  isForcePush,
  parsePushWords,
  pushRemoteOperand,
  readingKey,
  readingScopeProblem,
  repeatProblem,
  substitutePushBranch,
};
