#!/usr/bin/env node
// jobs-orphans.js — SessionStart and SessionEnd hook (and, on Codex, a turn-end Stop hook)
//
// PURPOSE
//   Warn while a rented resource may still exist, and at session end remove what that session rented. The
//   helper writes one file under the user's state folder, open/, before it asks a provider to create anything
//   and removes it only after a listing shows the resource gone. The hook itself only reads those files; the
//   removal is a detached `jobs_run.py cleanup --session <id>`, logged to cleanup.log beside them. The folder
//   belongs to the user, not to a checkout, so records of every project are seen and no repository can ship one.
//
// WHEN
//   SessionStart catches a session that died without its end hook. SessionEnd catches leftovers on a normal
//   exit. Codex shows nothing a SessionEnd hook prints, so it also runs on Stop, once per session for each
//   set of open names.
//
// EXIT CODES
//   0 always as a hook: a hook failure must not block a session. Started by itself with --run-helper (Windows), it
//   exits as the helper did.

"use strict";

const { spawn } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");

const CODEX = process.argv[2] === "codex";
const RUN_HELPER = "--run-helper";
const BIN = path.join(__dirname, "..", "bin");
const MAX_LISTED = 50;
const CLEANUP = CODEX ? "$jobs-runner:cleanup" : "/jobs-runner:cleanup";

// The same rule as the helper's `ledger.state_root`: it follows from the home folder alone.
function stateRoot(platform, home) {
  const parts = platform === "win32" ? ["AppData", "Local", "jobs-runner"] : [".local", "state", "jobs-runner"];
  return path.join(home, ...parts);
}

// Only names the helper itself builds are echoed, so no other file text reaches the screen.
function openNames(state) {
  return fs
    .readdirSync(path.join(state, "open"))
    .filter((name) => /^airig-\d{9,11}-[0-9a-f]{6}\.json$/.test(name))
    .map((name) => name.slice(0, -5))
    .sort();
}

const due = (name, now) => Number(name.split("-")[1]) < now;

function message(names, now) {
  const lines = ["jobs-runner: rented resources may still exist and bill; nothing was stopped by this warning."];
  for (const name of names.slice(0, MAX_LISTED)) {
    lines.push(`  ${name}${due(name, now) ? " (past its deadline)" : ""}`);
  }
  if (names.length > MAX_LISTED) lines.push(`  and ${names.length - MAX_LISTED} more`);
  lines.push("Check and clean up: ask the agent to run", `    ${CLEANUP}`);
  return lines.join("\n");
}

function firstWarning(state, session, names) {
  const digest = crypto
    .createHash("sha256")
    .update(`${session}\n${names.join("\n")}`)
    .digest("hex")
    .slice(0, 16);
  try {
    fs.closeSync(fs.openSync(path.join(state, `warned-${digest}`), "wx"));
    return true;
  } catch (error) {
    return error.code !== "EEXIST";
  }
}

// Names of the open records this agent session made, and of those that cannot be read: such a record may be this
// session's, and the cleanup says so. Record text is only compared, never echoed.
function ownNames(state, names, session) {
  const found = { own: [], broken: [] };
  if (typeof session !== "string" || !/^[A-Za-z0-9_-]{1,128}$/.test(session)) return found;
  for (const name of names) {
    try {
      const record = JSON.parse(fs.readFileSync(path.join(state, "open", `${name}.json`), "utf8"));
      if (record.session === session) found.own.push(name);
    } catch (_) {
      found.broken.push(name);
    }
  }
  return found;
}

// Whether a record names a provider, which is what a removal needs to start.
function readable(state, name) {
  try {
    const { provider } = JSON.parse(fs.readFileSync(path.join(state, "open", `${name}.json`), "utf8"));
    return typeof provider === "string" && provider !== "";
  } catch (_) {
    return false;
  }
}

// Both hosts start the helper through the plugin's own Python launcher, which finds an interpreter.
function launcher(platform, bin, args, env) {
  if (platform !== "win32") return ["/bin/sh", [path.join(bin, "python"), ...args], {}];
  // With /s, cmd drops the outer pair of quotes and keeps each part quoted as written.
  const line = [path.join(bin, "python.cmd"), ...args].map((part) => `"${part}"`).join(" ");
  return [env.ComSpec || "cmd.exe", ["/d", "/s", "/c", `"${line}"`], { windowsVerbatimArguments: true }];
}

// Isolated: no module of the project this hook runs for can stand in for one the helper imports.
const helperArgs = (command) => ["-I", path.join(BIN, "jobs_run.py"), ...command];

// The process the hook starts detached. On Windows a detached process has no console, so a console program that it
// starts gets a new one, and the handles of that console replace the log. The launcher is a command file and cannot
// prevent that for the Python it starts, so there this script runs detached instead and hands the log on.
function starter(platform, command, env) {
  if (platform === "win32") return [process.execPath, [__filename, RUN_HELPER, ...command]];
  return launcher(platform, BIN, helperArgs(command), env).slice(0, 2);
}

// Run one helper command and stay until it ends: Windows ends the children of a Node process together with it.
function runHelper(command) {
  const [program, argv, extra] = launcher(process.platform, BIN, helperArgs(command), process.env);
  const child = spawn(program, argv, { stdio: ["ignore", "inherit", "inherit"], windowsHide: true, ...extra });
  child.on("error", (error) => {
    process.stdout.write(`ERROR=cleanup did not start: ${error}\n`);
    process.exitCode = 1;
  });
  child.on("exit", (code) => {
    process.exitCode = code ?? 1;
  });
}

// Removing takes longer than a session hook may run, so it goes to a process that outlives the hook.
function startHelper(state, command) {
  const file = path.join(state, "cleanup.log");
  let log = "ignore";
  try {
    log = fs.openSync(file, "a", 0o600);
  } catch (_) {
    // Without a log the removal still runs; only its record of what it did is lost.
  }
  const [program, argv] = starter(process.platform, command, process.env);
  const options = { cwd: state, detached: true, windowsHide: true, stdio: ["ignore", log, log] };
  const child = spawn(program, argv, options);
  child.on("error", (error) => {
    try {
      fs.appendFileSync(file, `ERROR=cleanup did not start: ${error}\n`);
    } catch (_) {
      // Nothing more can be recorded.
    }
  });
  child.unref();
  if (log !== "ignore") fs.closeSync(log);
  return log === "ignore" ? "" : file;
}

// Start one helper command and return the lines that say what it works on and where to read the result.
function announce(state, command, names) {
  let log;
  try {
    log = startHelper(state, command);
  } catch (error) {
    return [`jobs-runner: removal could not start (${error.code || error.message}), ask the agent to run ${CLEANUP}`];
  }
  return [...names, ...(log ? [`Result: ${log}`] : [])];
}

// A machine whose deadline passed has no reader left that could still want it: the sweep that removes expired
// resources starts in the background, and the message names what it works on. Records not yet due are only warned
// of. A restart can end a job's watchdog with the host that started it, so a new one is started where it is gone.
function sessionStart(state, names, now) {
  // A record that cannot be read names no provider, so no removal is announced for it: the warning names it.
  const late = names.filter((name) => due(name, now) && readable(state, name));
  if (late.length === 0) {
    try {
      startHelper(state, ["rearm"]);
    } catch (_) {
      // The warning below names the records either way.
    }
    return "";
  }
  // The sweep also starts the missing watchdogs of what it leaves open.
  const listed = late.map((name) => `  ${name}`);
  const rest = names.filter((name) => !late.includes(name));
  return [
    `jobs-runner: asking the helper to remove ${late.length} resource(s) past their deadline, in the background; what it cannot remove is named in the result file:`,
    ...announce(state, ["sweep"], listed),
    ...(rest.length > 0 ? [message(rest, now)] : []),
  ].join("\n");
}

// A launch of this session that has no record yet is told by this file that the session ended. The helper reads it
// under the same name: the first 32 hex digits of the SHA-256 of the session id.
function markEnded(state, session) {
  if (typeof session !== "string" || !session || !fs.existsSync(state)) return;
  try {
    const folder = path.join(state, "ended");
    fs.mkdirSync(folder, { recursive: true, mode: 0o700 });
    const name = crypto.createHash("sha256").update(session, "utf8").digest("hex").slice(0, 32);
    fs.writeFileSync(path.join(folder, name), `${Date.now() / 1000}\n`, { mode: 0o600 });
  } catch (_) {
    // The cleanup below still removes every job that has a record.
  }
}

function sessionEnd(state, names, session) {
  const { own, broken } = ownNames(state, names, session);
  if (own.length === 0 && broken.length === 0) return "";
  const listed = [
    ...own.map((name) => `  ${name}`),
    ...broken.map(
      (name) => `  ${name} (record unreadable, not removed by this cleanup: ask the agent to run ${CLEANUP})`,
    ),
  ];
  const head =
    own.length > 0
      ? [
          `jobs-runner: asking the helper to remove ${own.length} resource(s) this session rented; what it cannot remove is named in the result file:`,
        ]
      : [];
  return [...head, ...announce(state, ["cleanup", "--session", session], listed)].join("\n");
}

function warning(data) {
  const event = data.hook_event_name;
  const turnEnd = CODEX && event === "Stop";
  if (!turnEnd && event !== "SessionStart" && event !== "SessionEnd") return "";
  const state = stateRoot(process.platform, os.homedir());
  if (event === "SessionEnd" && data.reason !== "resume") markEnded(state, data.session_id);
  let names;
  try {
    names = openNames(state);
  } catch (error) {
    if (error.code === "ENOENT") return "";
    return `jobs-runner: the list of open resources could not be read; ask the agent to run ${CLEANUP}`;
  }
  if (names.length === 0) return "";
  const now = Math.floor(Date.now() / 1000);
  // "resume" keeps the same conversation going; every other end drops the only reader of these jobs.
  if (event === "SessionEnd" && data.reason !== "resume") {
    const ended = sessionEnd(state, names, data.session_id);
    if (ended) return ended;
  }
  if (event === "SessionStart") {
    const started = sessionStart(state, names, now);
    if (started) return started;
  }
  if (turnEnd && !firstWarning(state, data.session_id, names)) return "";
  return message(names, now);
}

if (require.main === module && process.argv[2] === RUN_HELPER) {
  runHelper(process.argv.slice(3));
} else if (require.main === module) {
  let raw = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk) => (raw += chunk));
  process.stdin.on("end", () => {
    let systemMessage = "";
    try {
      systemMessage = warning(JSON.parse(raw));
    } catch (_) {
      return;
    }
    if (systemMessage) process.stdout.write(JSON.stringify({ systemMessage }));
  });
}

module.exports = { launcher, starter, stateRoot };
