#!/usr/bin/env node
// agent-spend-guard.js — stops two kinds of avoidable agent spend
//
// PURPOSE
//   1. Untyped spawns. An Agent() call without subagent_type silently becomes a
//      general-purpose agent on the session model (measured: 105 of 429 general-purpose
//      agents in 30 days, 44 of them on Opus, most for plain web lookups). The call is
//      denied so the caller names the type on purpose; "general-purpose" is still allowed.
//   2. Runaway agents. Each spawned agent (agent_id) has a tool-call budget: one warning
//      at 80% of the cap, then every call except Write and SendMessage is denied, a typed
//      Agent() included, so the agent saves its result, reports and ends its turn. After
//      GRACE more calls every call is denied with a "reply now" message and the same
//      response sets continue:false, which the hooks reference documents as ending the turn
//      of only that subagent when the hook runs inside one (documented, not yet observed
//      live; the reference also says the stop does not apply when the permission check
//      refuses a PreToolUse call, so the denial stays as the fallback and the bound is then
//      on tool calls, not on model turns). The main conversation has no agent_id and is
//      never counted or stopped. One agent made 584 tool calls and cost $235.
//
// CAP
//   FOUNDRY_AGENT_CALL_CAP, default 400. 0 turns the budget off; the spawn guard stays.
//   Long legitimate agents measured up to about 310 tool calls.
//
// STATE — one file per agent, one byte per call
//   <sentinel dir>/claude-state-<session_id>/spend/agent-<agent_id>.calls
//   Each call appends one byte (O_APPEND is atomic) and reads the file size back as its
//   count, so parallel calls of one agent never lose an increment: a call may be counted a
//   little early under contention, never late. The one-time warning is claimed with an
//   exclusive create of agent-<agent_id>.warned. Both files are deleted by SubagentStart (spawn or resume: the agent's own turn boundary) and
//   SubagentStop, so every turn starts with a full budget and finished agents leave no file.
//
// EXIT CODES
//   0  always; a denial is a JSON decision, never exit 2. Any hook error fails open.

const fs = require("fs");
const os = require("os");
const path = require("path");
const crypto = require("crypto");

const DEFAULT_CAP = 400;
const WARN_RATIO = 0.8;
const GRACE = 20; // calls past the cap during which Write and SendMessage still pass
const REPORTING_TOOLS = new Set(["Write", "SendMessage"]);

function getSentinelDir() {
  const user =
    typeof process.getuid === "function"
      ? process.getuid()
      : crypto.createHash("sha256").update(os.userInfo().username).digest("hex");
  const dir = path.join(process.env.TMPDIR || os.tmpdir(), `claude-state-user-${user}`);
  privateDirectory(dir);
  return dir;
}

/** Refuse linked or foreign directories and keep owned state private. */
function privateDirectory(dir) {
  try {
    fs.mkdirSync(dir, { mode: 0o700 });
  } catch (err) {
    if (err.code !== "EEXIST") throw err;
  }
  const stat = fs.lstatSync(dir);
  if (!stat.isDirectory() || (typeof process.getuid === "function" && stat.uid !== process.getuid()))
    throw new Error("unsafe state directory");
  if (process.platform !== "win32") fs.chmodSync(dir, 0o700);
}

const sanitize = (s) => String(s).replace(/[^a-zA-Z0-9_-]/g, "_");

function readCap() {
  const raw = process.env.FOUNDRY_AGENT_CALL_CAP;
  if (raw === undefined || !/^\d+$/.test(raw.trim())) return DEFAULT_CAP;
  return Number(raw.trim());
}

function decide(hookSpecific, topLevel = {}) {
  const out = { ...topLevel, hookSpecificOutput: { hookEventName: "PreToolUse", ...hookSpecific } };
  // Exit from the write callback: a pipe write may still be pending when exit() runs.
  process.stdout.write(JSON.stringify(out), () => process.exit(0));
}

/** Count one call: append a byte to the agent's file and return the resulting size. */
function tick(file) {
  const flags = fs.constants.O_WRONLY | fs.constants.O_APPEND | fs.constants.O_CREAT | (fs.constants.O_NOFOLLOW || 0);
  const fd = fs.openSync(file, flags, 0o600);
  try {
    const stat = fs.fstatSync(fd);
    if (!stat.isFile() || stat.nlink !== 1 || (typeof process.getuid === "function" && stat.uid !== process.getuid()))
      throw new Error("unsafe counter file");
    fs.writeSync(fd, "x");
    return fs.fstatSync(fd).size;
  } finally {
    fs.closeSync(fd);
  }
}

/** True for the one call that claims the warning; later claimants find the file and lose. */
function claimWarning(file) {
  try {
    fs.closeSync(fs.openSync(file, "wx", 0o600));
    return true;
  } catch (_) {
    return false;
  }
}

let raw = "";
process.stdin.setEncoding("utf8");
process.stdin.on("error", () => process.exit(0));
process.stdin.on("data", (d) => (raw += d));
process.stdin.on("end", () => {
  try {
    const { hook_event_name, session_id, agent_id, tool_name, tool_input } = JSON.parse(raw);
    if (typeof session_id !== "string" || !/^[a-zA-Z0-9_-]+$/.test(session_id)) process.exit(0);

    const lifecycle = hook_event_name === "SubagentStart" || hook_event_name === "SubagentStop";
    if (!lifecycle && hook_event_name !== "PreToolUse") process.exit(0);

    const type = tool_input && typeof tool_input.subagent_type === "string" ? tool_input.subagent_type.trim() : "";
    const untypedSpawn = !lifecycle && tool_name === "Agent" && !type;
    const denySpawn = (notice = "") =>
      decide({
        permissionDecision: "deny",
        permissionDecisionReason:
          notice +
          "Agent() needs an explicit subagent_type: an omitted one becomes a general-purpose agent on the " +
          "session model. Pass the specialist that fits (foundry:web-explorer for lookups, " +
          'foundry:sw-engineer, ...) or "general-purpose" on purpose, and set model= when a cheaper tier is enough.',
      });

    if (!agent_id) {
      if (untypedSpawn) denySpawn();
      else process.exit(0);
      return;
    }

    const dir = path.join(getSentinelDir(), `claude-state-${session_id}`);
    privateDirectory(dir);
    const spendDir = path.join(dir, "spend");
    privateDirectory(spendDir);
    const base = path.join(spendDir, `agent-${sanitize(agent_id)}`);

    if (lifecycle) {
      for (const suffix of [".calls", ".warned"]) {
        try {
          fs.unlinkSync(base + suffix);
        } catch (_) {}
      }
      process.exit(0);
    }

    const cap = readCap();
    const count = cap === 0 ? 0 : tick(`${base}.calls`);

    // Claimed before any denial so a burst crossing 80% and the cap together still gets its one notice.
    const warned = cap > 0 && count >= Math.max(1, Math.floor(cap * WARN_RATIO)) && claimWarning(`${base}.warned`);
    const notice = warned
      ? `Budget notice: ${count} of ${cap} tool calls used. Finish with the evidence you have; past ${cap} ` +
        "every tool except Write and SendMessage is denied. "
      : "";

    if (cap > 0 && count > cap + GRACE) {
      decide(
        {
          permissionDecision: "deny",
          permissionDecisionReason:
            notice +
            `Tool budget exhausted (cap ${cap}, grace used). No tool will run now. Reply with your compact ` +
            "envelope and what is left unfinished; the lead continues from there.",
        },
        { continue: false, stopReason: `agent-spend-guard: tool budget exhausted (cap ${cap}, grace used)` },
      );
      return;
    }
    if (cap > 0 && count > cap && !REPORTING_TOOLS.has(tool_name)) {
      decide({
        permissionDecision: "deny",
        permissionDecisionReason:
          notice +
          `Tool budget reached (cap ${cap}). Stop calling tools. Write your result file if it is not written ` +
          "yet, report with SendMessage if you are a teammate, then reply with the compact envelope and what is " +
          "left unfinished; the lead continues from there. FOUNDRY_AGENT_CALL_CAP raises the cap.",
      });
      return;
    }
    if (untypedSpawn) {
      denySpawn(notice);
      return;
    }
    if (warned) {
      decide({ additionalContext: notice.trim() });
      return;
    }
    process.exit(0);
  } catch (_) {
    // Never crash or block Claude due to a hook bug.
    process.exit(0);
  }
});
