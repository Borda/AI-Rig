#!/usr/bin/env node
// PreToolUse hook: stop the common ways a tool call would show a provider key or a secrets file.
//
// Provider CLIs read their own config inside their own process, so the plugin helpers keep working. What this stops is
// the agent opening such a file, or running a command that prints a key, which would put the value into the
// conversation and every log of it.
//
// It reads text, so it is a speed bump and not a security boundary: a command built to disguise a path gets through.
// Only a sandbox that cannot open the file is a boundary.
//
// A file is looked for where the shell would find it: in the open project and in every folder a plain `cd` has reached,
// with an unquoted `*`, `?` or `[...]` replaced by the files it matches there. Not modeled: a folder or path held in a
// variable other than HOME or printed by another command, `pushd`, `cd` with an option or after `{` or `if`, `{a,b}`
// lists, `**` below one level, a path opened by code inside a script, and a copy of a whole folder that holds a store.
//
// Exit 0 allows the call. Exit 2 blocks it and shows stderr to the agent; Claude Code and Codex read it the same way.

"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");

// Whole path components: these name a credential store wherever the home directory is.
const STORES = [
  ".modal.toml",
  ".runpod",
  ".config/vastai",
  "vast_api_key",
  ".vast_api_key",
  ".config/colab-cli",
  ".config/gcloud",
  "application_default_credentials.json",
  ".aws/credentials",
  ".huggingface/token",
  ".cache/huggingface/token",
  ".cache/huggingface/stored_tokens",
];
// Matched as a file name: common words in code and patterns, so only a real file of that name counts.
const SECRET_FILES =
  /^(kaggle\.json|\.env(\.(?!example$|sample$|template$|dist$).+)?|\.netrc|\.pypirc|id_(rsa|dsa|ecdsa|ed25519))$/i;
// Programs that show or change a file's name and attributes without showing its content.
const NAME_ONLY = new Set(["ls", "stat", "test", "[", "rm", "chmod", "chown", "mkdir", "touch", "du"]);
// find only names files unless it is told to run a program on them.
const FIND_RUNS = /^-(exec|execdir|ok|okdir)$/;
// Options may stand before each part of the subcommand. The word after an option may be its value, so both readings count.
const OPTIONS = "(?:\\s+-\\S+(?:\\s+[^-\\s]\\S*)?)*\\s+";
// Commands whose purpose is to print or take a key; signing in is the user's to do in their own terminal.
const PRINTS_KEYS = [
  "modal (token|config show)",
  "vastai (show (api-keys?|user)|(set|create|reset) api-key)",
  "runpodctl (config|doctor)",
  "gcloud auth (application-default )?print-(access|identity)-token",
].map((usage) => new RegExp(`^${usage.replace(/ /g, () => OPTIONS)}\\b`));
const KEY_PROGRAMS = new Set(["modal", "vastai", "runpodctl", "gcloud"]);
// A shell runs the command it is handed as one quoted word.
const SHELLS = new Set(["bash", "sh", "zsh"]);
// The names whose values the jobs-runner supervisor redacts (CREDENTIAL_NAME there), so one variable is not a credential
// in one place and plain text in the other. Only TOKENIZERS_PARALLELISM and counts such as MAX_TOKENS are let through.
const CREDENTIAL_NAME =
  /TOKEN(?!S|IZER)|SECRET|PASSWORD|PASSWD|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|CREDENTIAL|AUTH(?!OR(?!IZ))|COOKIE|DSN|WEBHOOK|(_KEY|_PAT|_PASS|_PWD)$/i;

// The host stops a slow hook and lets the call through, so the work is bounded and a call beyond the bound is refused. One
// unit of work is about one look at the file system.
const MAX_CHARACTERS = 50000;
const MAX_WORK = 10000;
const OVER_LIMIT = "it is too long, or names too many files, to be checked in time";

class OverLimit extends Error {}

let work = 0;
// What a path leads to, what a folder lists and whether it holds a store, each asked once per call.
const resolved = new Map();
const listed = new Map();
const holding = new Map();

function spend(units) {
  work += units;
  if (work > MAX_WORK) throw new OverLimit();
}

function bounded(text) {
  if (text.length > MAX_CHARACTERS) throw new OverLimit();
  return text;
}

const expandsCredential = (text) =>
  [...text.matchAll(/\$\{?([A-Za-z_][A-Za-z0-9_]*)/g)].some((found) => CREDENTIAL_NAME.test(found[1]));

const forward = (text) => String(text).replace(/\\/g, "/");

const escaped = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

const HOME = os.homedir();

const expandHome = (text) => text.replace(/^~(?=$|[\\/])/, () => HOME).replace(/^\$\{?HOME\}?/, () => HOME);

// Quoted and plain pieces that touch are one word, as in "$HOME"/notes, and an escaped space does not end a word.
const WORD = /(?:"[^"]*"|'[^']*'|\\ |[^\s"'<>])+/g;
const QUOTED = /"[^"]*"|'[^']*'/g;

const plain = (word) => word.replace(QUOTED, (piece) => piece.slice(1, -1)).replace(/\\ /g, " ");

const wordsOf = (segment) => (segment.match(WORD) || []).map(plain);

const WILDCARD = /[*?]|\[[^\]]+\]/;

// The words the shell replaces by the files they match: a quoted or escaped wildcard stays as it is.
const patternsOf = (segment) =>
  new Set(
    (segment.match(WORD) || [])
      .filter((word) => WILDCARD.test(word.replace(QUOTED, "").replace(/\\./g, "")))
      .map(plain),
  );

const ANY_STORE = STORES.map(escaped).join("|");
const STORE_NAMED = new RegExp(`(?:^|/)(${ANY_STORE})(?:$|/)`);
const STORE_REACHED = new RegExp(`/(${ANY_STORE})(?:$|[^a-z0-9_.-])`);

function namesStore(text) {
  const found = STORE_NAMED.exec(forward(text).toLowerCase());
  return found && found[1];
}

// In a command a store counts only as part of a path, so searching code or writing a message about it stays possible.
function reachesStore(segment) {
  const found = STORE_REACHED.exec(forward(segment).toLowerCase());
  return found && found[1];
}

// Where a path really leads, so a link with a plain name is judged by its target.
function realPath(candidate, cwd) {
  const place = path.resolve(cwd, expandHome(candidate));
  if (!resolved.has(place)) {
    spend(1);
    let real = null;
    try {
      if (fs.existsSync(place)) real = fs.realpathSync(place);
    } catch {
      // It cannot be opened from here, so nothing is shown.
    }
    resolved.set(place, real);
  }
  return resolved.get(place);
}

function entriesOf(folder) {
  if (!listed.has(folder)) {
    spend(5);
    let entries = [];
    try {
      entries = fs.readdirSync(folder, { withFileTypes: true });
    } catch {
      // No such folder: the pattern matches nothing there.
    }
    listed.set(folder, entries);
  }
  return listed.get(folder);
}

// Whether a shell pattern matches a file name. A bracket group counts as any one character, and as in the shell a leading
// dot has to be written out. After a mismatch only the last `*` takes one character more, so a long pattern stays cheap.
function matches(pattern, name) {
  if (name.startsWith(".") && !pattern.startsWith(".")) return false;
  const signs = pattern.replace(/\[[^\]]+\]/g, "?").toLowerCase();
  const letters = name.toLowerCase();
  let [sign, letter, star, resume] = [0, 0, -1, 0];
  while (letter < letters.length) {
    if (signs[sign] === "*") {
      star = sign;
      resume = letter;
      sign += 1;
    } else if (signs[sign] === "?" || signs[sign] === letters[letter]) {
      sign += 1;
      letter += 1;
    } else if (star >= 0) {
      resume += 1;
      sign = star + 1;
      letter = resume;
    } else return false;
  }
  return /^\**$/.test(signs.slice(sign));
}

// The paths a pattern stands for in a folder, written the way the command would have named them. An ordinary file is left
// out, as no rule here looks at one; a folder, a link, a secrets file or a store is kept.
function filesMatching(pattern, folder) {
  const text = forward(expandHome(pattern));
  const { root } = path.parse(text);
  const parts = text.slice(root.length).split("/");
  let found = [root];
  parts.forEach((part, at) => {
    const last = at === parts.length - 1;
    const kept = (entry, start) =>
      entry.isDirectory() ||
      entry.isSymbolicLink() ||
      (last && (SECRET_FILES.test(entry.name) || namesStore(path.resolve(folder, start, entry.name)) !== null));
    const next = [];
    for (const start of found) {
      if (!WILDCARD.test(part)) next.push(`${start}${part}${last ? "" : "/"}`);
      else {
        // In shells that know it, `**` also stands for no folder at all.
        if (part === "**" && !last) next.push(start);
        const entries = entriesOf(path.resolve(folder, start));
        spend(1 + entries.length / 200);
        for (const entry of entries)
          if (matches(part, entry.name) && kept(entry, start)) next.push(`${start}${entry.name}${last ? "" : "/"}`);
      }
    }
    found = next;
  });
  return found;
}

// The words as the program gets them; a pattern without such a match stays as written.
const expanded = (words, patterns, folder) =>
  words.flatMap((word) => {
    const found = patterns.has(word) ? filesMatching(word, folder) : [];
    return found.length ? found : [word];
  });

function isSecretFile(candidate, cwd) {
  const real = realPath(candidate, cwd);
  if (real === null) return false;
  const named = [candidate, real].some((item) => SECRET_FILES.test(path.posix.basename(forward(item))));
  try {
    return named && fs.statSync(real).isFile();
  } catch {
    return false;
  }
}

const under = (root, target) => {
  const step = path.relative(root, target);
  return step === "" || (!step.startsWith("..") && !path.isAbsolute(step));
};

// A folder holds credential stores when it is the home directory, above it, or any folder a store sits in.
const HOLDERS = [HOME, ...STORES.map((store) => path.join(HOME, store))];

function holdsStore(root) {
  if (!holding.has(root)) {
    spend(1);
    const holds = HOLDERS.some((place) => under(root, place));
    holding.set(root, holds);
  }
  return holding.get(root);
}

// Content searches: the roots they name are judged by what lies below, whatever the program is called.
const GREP_PROGRAMS = new Set(["grep", "egrep", "fgrep"]);
const ALWAYS_RECURSIVE = new Set(["rg", "ag", "ack"]);
const GREP_RECURSIVE =
  /^(-[A-Za-z]*[rR][A-Za-z]*|--recursive|--dereference-recursive|--directories=recurse|-d=?recurse)$/;

const SEARCHES_STORES = "it searches a folder that holds credential stores";

const searches = (program) => GREP_PROGRAMS.has(program) || ALWAYS_RECURSIVE.has(program);

// Where the search pattern stands among the words; -1 when an option carries it or the program is no search.
const patternAt = (program, words) =>
  searches(program) && !words.some((word) => /^(-e|-f|--regexp|--file)/.test(word))
    ? words.findIndex((word, at) => at > 0 && !word.startsWith("-"))
    : -1;

// A search root is judged both as written and by where a link leads.
function reachesStores(root, cwd) {
  const real = realPath(root, cwd);
  return holdsStore(path.resolve(cwd, expandHome(root))) || (real !== null && holdsStore(real));
}

function searchReason(program, words, cwd) {
  if (!searches(program)) return null;
  const recursive =
    ALWAYS_RECURSIVE.has(program) ||
    words.some(
      (word, at) =>
        GREP_RECURSIVE.test(word) || (word === "recurse" && /^(-d|--directories)$/.test(words[at - 1] || "")),
    );
  if (!recursive) return null;
  const pattern = patternAt(program, words);
  const isRoot = (word, at) => at > 0 && at !== pattern && !word.startsWith("-");
  // A word right after an option may be that option's value, so it does not show where the search starts.
  const named = words.some(
    (word, at) => isRoot(word, at) && !words[at - 1].startsWith("-") && realPath(word, cwd) !== null,
  );
  // Without a named root the search starts in the current folder.
  const roots = new Set(named ? words.filter(isRoot) : [...words.filter(isRoot), "."]);
  return [...roots].some((root) => reachesStores(root, cwd)) ? SEARCHES_STORES : null;
}

// A file of the open project that merely sits in a folder named like a store is project content. A folder that holds the
// user's own stores, such as the home directory, is no such project.
function insideProject(candidate, cwd) {
  if (holdsStore(path.resolve(cwd)) || namesStore(path.resolve(cwd))) return false;
  if (/^[A-Za-z]:/.test(candidate) && process.platform !== "win32") return false;
  return under(path.resolve(cwd), path.resolve(cwd, expandHome(candidate)));
}

function pathReason(candidate, cwd) {
  if (!candidate) return null;
  const named = insideProject(candidate, cwd) ? null : namesStore(candidate);
  const real = realPath(candidate, cwd);
  const store = named || (real && !insideProject(real, cwd) ? namesStore(real) : null);
  if (store) return `it opens the credential store ${store}`;
  return isSecretFile(candidate, cwd) ? `it opens the secrets file ${path.posix.basename(forward(candidate))}` : null;
}

// A quoted message or search pattern stays one word, so writing about a command passes. Any word that is a key program
// counts, whatever stands before it: listing the wrappers that could run it would miss the next one.
function printsKey(words, place) {
  const names = words.map((word) => path.posix.basename(forward(word)));
  if (names.some((name) => SHELLS.has(name))) {
    const at = words.findIndex((word) => /^-[a-z]*c$/.test(word));
    if (at > 0 && /\s/.test(words[at + 1] || "") && commandReason(words[at + 1], place)) return true;
  }
  return names.some((name, at) => {
    if (!KEY_PROGRAMS.has(name)) return false;
    // The subcommand stands near the program; a fixed reach keeps a long line cheap.
    const run = [name, ...words.slice(at + 1, at + 25)].join(" ");
    return PRINTS_KEYS.some((pattern) => pattern.test(run));
  });
}

// The words a command reads: a search pattern and a copy's destination are not read.
function readWords(program, words) {
  const pattern = patternAt(program, words);
  if (pattern > 0) return words.filter((_, at) => at !== pattern);
  return program === "cp" && words.length > 2 ? words.slice(0, -1) : words;
}

// The body of a quoted here-document handed to git, gh, cat or tee is text being written, not commands being run. An
// unquoted one is expanded by the shell, and one that is piped on may be run, so both are still judged.
const HEREDOC_OPENS = /<<-?[ \t]*(['"])([A-Za-z_]\w*)\1/g;
const HEREDOC_ENDS = /^[ \t]*([A-Za-z_]\w*)(?=\)|$)/;
const TEXT_PROGRAMS = new Set(["git", "gh", "cat", "tee"]);

// A backslash at the end of a line joins it to the next one, so it is neither a word nor the end of a command. Left in,
// it reads as the root of a drive on Windows. The line still ends where the shell ends it: before a carriage return,
// after a `#` that could open a comment and in a quoted here-document. Where that is unsure the line ends, which only judges more on its own.
const CONTINUATION = /(?<!\\)((?:\\\\)*)\\(\r?)$/;
const COMMENT = /(?:^|[\s;&|()`])#/;

function joinedLines(command) {
  const lines = command.split("\n");
  // The tags of the quoted here-documents that are still open, and the start of a command that goes on.
  let tags = [];
  let started = "";
  let joined = "";
  lines.forEach((line, at) => {
    const newline = at < lines.length - 1 ? "\n" : "";
    if (tags.length) {
      if (HEREDOC_ENDS.exec(line)?.[1] === tags[0]) tags.shift();
      joined += line + newline;
      return;
    }
    const found = newline && CONTINUATION.exec(line);
    const text = found ? line.slice(0, found.index) + found[1] : line;
    started += text;
    if (found && !found[2] && !COMMENT.test(line)) return;
    tags = [...started.matchAll(HEREDOC_OPENS)].map((opener) => opener[2]);
    joined += text === started ? text + newline : started + newline;
    started = "";
  });
  return joined + started;
}

// A commit message or a comment body is text too. Double quotes count only when nothing in them is expanded. The line is
// read once from left to right: a message counts after a `git` or `gh` that no separator has ended.
const MESSAGE =
  /\b(?:git|gh)\b|[\n;|&]|(\s(?:-[a-z]*m|--message|--body|--title)(?:=|\s+))(?:'[^']*'|"(?:[^"\\$`]|\\.)*")/g;

function withoutMessages(command) {
  let writes = false;
  return command.replace(MESSAGE, (piece, option) => {
    if (option !== undefined) return writes ? `${option}MESSAGE` : piece;
    writes = /^g/.test(piece);
    return piece;
  });
}

function writesText(head, rest) {
  const last = head
    .split(/&&|\|\||[;|&(`]|\$\(/)
    .pop()
    .trim();
  return TEXT_PROGRAMS.has(path.posix.basename(forward(last.split(/\s+/)[0] || ""))) && !rest.includes("|");
}

function withoutText(command) {
  const lines = withoutMessages(command).split("\n");
  // The last line that could close each tag, so a tag that is never closed costs no search.
  const closes = new Map();
  lines.forEach((line, at) => {
    const end = HEREDOC_ENDS.exec(line);
    if (end) closes.set(end[1], at);
  });
  const kept = [];
  for (let at = 0; at < lines.length; at += 1) {
    const line = lines[at];
    const opener = [...line.matchAll(HEREDOC_OPENS)].filter((found) => closes.get(found[2]) > at).pop();
    if (!opener) {
      kept.push(line);
      continue;
    }
    const start = at;
    let end = null;
    while (end === null || end[1] !== opener[2]) {
      at += 1;
      end = HEREDOC_ENDS.exec(lines[at]);
    }
    const head = line.slice(0, opener.index);
    const rest = line.slice(opener.index + opener[0].length);
    if (writesText(head, rest)) kept.push(head + rest + lines[at].slice(end[0].length));
    else kept.push(lines.slice(start, at + 1).join("\n"));
  }
  return kept.join("\n");
}

// A search program runs none of its words, and quotes in which nothing is expanded keep every character: a separator in
// such a word belongs to the search pattern. Any other program may run what it is handed, so there the quotes give way and
// the text is judged in parts. The pieces are an escape, a quoted text, a separator and anything else.
const SHELL_PIECE = /\\[\s\S]|"(?:\\[\s\S]|[^"\\])*"|'[^']*'|[;|&\n()`]|[^\\"';|&\n()`]+/g;
const SEPARATOR = /^[;|&\n()`]$/;
const QUOTED_SEPARATOR = /^["'][^;|&\n()`]*[;|&\n()`]/;
const LITERAL = /^'|^"(?:\\[\s\S]|[^"\\$`])*"$/;

function withoutQuotedSeparators(command) {
  let program = null;
  return command.replace(SHELL_PIECE, (piece) => {
    if (SEPARATOR.test(piece)) program = null;
    else if (program === null && piece.trim()) {
      const [first, second] = piece.trim().split(/\s+/);
      program = first === "git" && second === "grep" ? second : path.posix.basename(forward(first));
    }
    if (searches(program) && LITERAL.test(piece)) return piece.replace(/\\"|[;|&\n()`]/g, " ");
    return QUOTED_SEPARATOR.test(piece) ? ` ${piece.slice(1, -1)} ` : piece;
  });
}

// Where a command runs: the open project, the folder it has changed to, and every folder it has been in. A subshell, a
// failed `cd` or `cd -` may leave the last folder again, so a file to read is looked for in each of them.
const starting = (cwd) => ({ project: cwd, folder: cwd, entered: new Set([cwd]) });

// The folder the shell is in after a segment. A target that another command prints is unknown, so nothing is followed.
function folderAfter(segment, cwd, separator) {
  if (separator === "$(" || separator === "`") return cwd;
  const [program, target = "~", ...rest] = wordsOf(segment.split(/\s\d*[<>]/)[0]);
  return program === "cd" && !rest.length && realPath(target, cwd) !== null
    ? path.resolve(cwd, expandHome(target))
    : cwd;
}

function readReason(program, words, folder, place) {
  const read = readWords(program, words);
  spend((1 + read.length / 20) / 5);
  const store = reachesStore(read.join(" "));
  if (store) return `it reaches into the credential store ${store}`;
  // Loading an env file into the shell shows nothing of it; loading any other secrets file does.
  const loads = program === "source" || program === ".";
  for (const [at, word] of read.entries()) {
    // A file handed to a program as its environment is read by that program, not shown to the agent.
    if (at === 0 || word.startsWith("--env-file") || read[at - 1] === "--env-file") continue;
    const base = path.posix.basename(forward(word));
    for (const name of new Set([word, word.replace(/^([^=]*=)?@?/, "")])) {
      const real = realPath(name, folder);
      if (real !== null && namesStore(real) && !insideProject(real, place.project))
        return `it reaches into a credential store through ${base}`;
      if (!(loads && base.startsWith(".env")) && isSecretFile(name, folder)) return `it reads the secrets file ${base}`;
    }
  }
  return null;
}

function segmentReason(segment, place) {
  const all = wordsOf(segment);
  const first = all.findIndex((word) => !/^[A-Za-z_][A-Za-z0-9_]*=/.test(word));
  if (first < 0) return null;
  // `$(<file)` shows the file without any program.
  const words = all.length === 1 && /^\s*<(?!<)/.test(segment) ? ["cat", ...all] : all.slice(first);
  const program = path.posix.basename(forward(words[0]));
  if (printsKey(words, place)) return "it prints or takes an API key";
  if ((program === "env" || program === "printenv") && words.length === 1)
    return "it prints every environment variable";
  if (program === "printenv" && words.slice(1).some((word) => CREDENTIAL_NAME.test(word))) {
    return "it prints a credential variable";
  }
  if ((program === "echo" || program === "printf") && expandsCredential(segment)) {
    return "it prints a credential variable";
  }
  if (NAME_ONLY.has(program)) return null;
  if (program === "find" && !words.some((word) => FIND_RUNS.test(word))) return null;
  const patterns = patternsOf(segment);
  const searched = searchReason(program, expanded(words, patterns, place.folder), place.folder);
  if (searched) return searched;
  for (const folder of place.entered) {
    const reason = readReason(program, expanded(words, patterns, folder), folder, place);
    if (reason) return reason;
  }
  return null;
}

// A shell started only to run one quoted script is that script; Codex sends its commands this way.
const WRAPPED = /^\s*(?:\S*\/)?(?:bash|sh|zsh)\s+-[a-z]*c\s+(?:'([^']*)'|"([^"]*)")\s*$/;

function commandReason(command, start) {
  const wrapped = WRAPPED.exec(command);
  const script = wrapped ? wrapped[1] || wrapped[2] || "" : command;
  const place = { ...start, entered: new Set(start.entered) };
  const outer = [];
  // Every second piece is the separator that ended the piece before it.
  const pieces = withoutQuotedSeparators(withoutText(joinedLines(script))).split(/(&&|\|\||[;|\n&()`]|\$\()/);
  for (let at = 0; at < pieces.length; at += 2) {
    const separator = pieces[at + 1];
    const reason = segmentReason(pieces[at], place);
    if (reason) return reason;
    place.folder = folderAfter(pieces[at], place.folder, separator);
    place.entered.add(place.folder);
    // What a subshell changes to ends with it.
    if (separator === "(" || separator === "$(") outer.push(place.folder);
    else if (separator === ")" && outer.length) place.folder = outer.pop();
  }
  return null;
}

// The command as one text. A shell with its script as separate arguments is that script.
function commandText(command) {
  if (!Array.isArray(command)) return String(command);
  const [program, option, script] = command.map(String);
  const wraps = command.length === 3 && SHELLS.has(path.posix.basename(forward(program))) && /^-[a-z]*c$/.test(option);
  return wraps ? script : command.join(" ");
}

function judge(event) {
  const input = (event && event.tool_input) || {};
  // A patch carries file content as its command; content is not a read.
  if (event && event.tool_name === "apply_patch") return null;
  const cwd = (event && event.cwd) || process.cwd();
  if (input.command !== undefined) return commandReason(bounded(commandText(input.command)), starting(cwd));
  const root = typeof input.path === "string" && input.path ? input.path : cwd;
  // A content search started above the home directory reads the stores inside it.
  if (event && event.tool_name === "Grep" && reachesStores(root, cwd)) return SEARCHES_STORES;
  for (const key of ["file_path", "notebook_path", "path"]) {
    const reason = typeof input[key] === "string" ? pathReason(input[key], cwd) : null;
    if (reason) return reason;
  }
  if (typeof input.glob !== "string") return null;
  // A file filter counts from the folder that is searched.
  for (const folder of new Set([cwd, path.resolve(cwd, expandHome(root))])) {
    for (const name of [input.glob, ...filesMatching(bounded(input.glob), folder)]) {
      const reason = pathReason(path.resolve(folder, expandHome(name)), cwd);
      if (reason) return reason;
    }
  }
  return null;
}

// Why a tool call is refused, or null when it may run.
function verdict(event) {
  work = 0;
  resolved.clear();
  listed.clear();
  holding.clear();
  try {
    return judge(event);
  } catch (error) {
    if (error instanceof OverLimit) return OVER_LIMIT;
    throw error;
  }
}

function main() {
  let event;
  try {
    event = JSON.parse(fs.readFileSync(0, "utf8"));
  } catch {
    return 0; // No readable event: nothing to judge, and a broken hook must not stop every tool.
  }
  const reason = verdict(event);
  if (!reason) return 0;
  const advice =
    reason === OVER_LIMIT
      ? "Split it into shorter commands that name fewer files, or write long text with a file tool."
      : "Keys and secrets stay out of the conversation. " +
        "Do not try another way; if the step is needed, ask the user to run it in their own terminal.";
  process.stderr.write(`Blocked by the secret guard: ${reason}. ${advice}\n`);
  return 2;
}

if (require.main === module) process.exitCode = main();

module.exports = { verdict };
