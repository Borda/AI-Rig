#!/usr/bin/env node
// Stop hook: a recorded review round has to reach the user as the whole progress table.
// `adversarial_loop.py --append --progress` prints the table and a "Round N recorded" line. From that result on the
// table is owed until a reply that ends a turn shows it, across a compaction, an interruption or a message of another
// agent. While it is owed, the turn is continued with the reason below, once per recorded round.
// A command that names the helper and --append counts, together with its own result, however the shell text is written. A
// saved log, a table that is looked at again or this file being read asks for nothing, and a script that wraps the helper
// is not covered. A search whose text holds both words and whose output is a saved helper result can ask once too often.
// Only the last text before a turn ends counts: text before a later tool call may never reach the user.
// Fails open: no transcript, no reply to read or a malformed payload lets the turn end, and so does a round recorded
// more than TAIL_BYTES of transcript ago. This is a delivery check, not proof of rendering. Exit 0 always; stdout is
// empty or holds the block decision.

"use strict";

const fs = require("fs");

const { finalReplyText } = require("./report-header-table.js");

// One turn can hold many large tool results, so this reads further back than the header check does.
const TAIL_BYTES = 8 * 1024 * 1024;
const HELPER = "adversarial_loop.py";
const APPEND_FLAG = /[\s"']--append(?![-\w])/;
const RECORDED = /^\s*Round (\d+) recorded: /gm;
const TABLE_HEAD = /^\|Iteration\|Security\|Critical\|High\|Medium\|Low\|Nits\|Weightedscore\|$/;
const TABLE_RULE = /^\|(:?-+:?\|){8}$/;
const TABLE_ROW = /^\|(\d+)\|(\d+\+\d+\|){7}$/;
// Plain ASCII, because the transcript may escape anything else.
// Written once a turn has ended; other rows of the host can stand between a text and the next tool call.
const TURN_END = new Set(["stop_hook_summary", "turn_duration"]);
const REASON_START = "Review round table:";

/** The last part of a file as text, or "" when it cannot be read. */
function tail(file) {
  let fd;
  try {
    fd = fs.openSync(file, "r");
    const { size } = fs.fstatSync(fd);
    const buffer = Buffer.alloc(Math.min(TAIL_BYTES, size));
    fs.readSync(fd, buffer, 0, buffer.length, size - buffer.length);
    return buffer.toString("utf8");
  } catch (_) {
    return "";
  } finally {
    if (fd !== undefined) fs.closeSync(fd);
  }
}

/** Text of one tool result, whose content is a string or a list of blocks. */
function resultText(block) {
  if (typeof block.content === "string") return block.content;
  const parts = Array.isArray(block.content) ? block.content : [];
  return parts.map((part) => (part && typeof part.text === "string" ? part.text : "")).join("\n");
}

/** Lines without blanks and emphasis, so that a reformatted cell still matches. */
function plainLines(text) {
  return text.split(/\r?\n/).map((line) => line.replace(/[*`\s]/g, ""));
}

/** Every progress table in a text, each as the list of its data rows; rows without the table's head are no table. */
function tables(text) {
  const lines = plainLines(text);
  const found = [];
  lines.forEach((line, start) => {
    if (!TABLE_HEAD.test(line) || !TABLE_RULE.test(lines[start + 1] || "")) return;
    let end = start + 2;
    while (end < lines.length && TABLE_ROW.test(lines[end])) end++;
    found.push(lines.slice(start + 2, end));
  });
  return found;
}

/** The round a helper result announces with every row it still shows, or null when it announces none. */
function recordedRound(text) {
  const mark = [...text.matchAll(RECORDED)].pop(); // an older log can stand in front of the append's own line
  if (!mark) return null;
  // Output that was cut can lack the head or some rows; the announced number still says how many rows there are.
  const rows = new Map();
  for (const line of plainLines(text)) {
    const row = TABLE_ROW.exec(line);
    if (row) rows.set(Number(row[1]), line);
  }
  return { count: Number(mark[1]), rows };
}

/** How many rows of an owed round the best table of a reply lacks; a row too many or out of order counts as one. */
function missingRows(owed, reply) {
  let best = owed.count;
  for (const table of tables(reply)) {
    const numbers = table.map((line) => Number(TABLE_ROW.exec(line)[1]));
    let wrong = 0;
    for (let number = 1; number <= owed.count; number++) {
      const line = table[numbers.indexOf(number)];
      if (!line || (owed.rows.has(number) && line !== owed.rows.get(number))) wrong++;
    }
    const inOrder = numbers.length === owed.count && numbers.every((number, index) => number === index + 1);
    best = Math.min(best, wrong || (inOrder ? 0 : 1));
  }
  return best;
}

/** Whether a row can hold the message of a hook; other rows can quote its text from a file or a command. */
function isFeedback(row) {
  const kind = row.attachment && row.attachment.type;
  return row.type === "user" || row.type === "system" || (typeof kind === "string" && kind.startsWith("hook_"));
}

/** The newest recorded round whose table no finished reply has shown yet, or null. */
function owedRound(transcriptPath) {
  const text = tail(transcriptPath);
  if (!text.includes(HELPER)) return null;
  const appends = new Set();
  let owed = null;
  let reply = "";
  for (const line of text.split("\n")) {
    let row;
    try {
      row = JSON.parse(line);
    } catch (_) {
      continue;
    }
    if (!row || row.isSidechain) continue;
    const content = row.message && row.message.content;
    const blocks = Array.isArray(content) ? content.filter(Boolean) : [];
    if (row.type === "assistant") {
      for (const block of blocks) {
        if (block.type === "text" && typeof block.text === "string") reply += `${block.text}\n`;
        if (block.type !== "tool_use") continue;
        reply = "";
        const command = block.input && typeof block.input.command === "string" ? block.input.command : "";
        if (command.includes(HELPER) && APPEND_FLAG.test(command)) appends.add(block.id);
      }
      continue;
    }
    const results = blocks.filter((block) => block.type === "tool_result");
    for (const result of results) {
      const round = appends.has(result.tool_use_id) ? recordedRound(resultText(result)) : null;
      if (round) owed = round;
    }
    if (results.length > 0) continue;
    if (owed && isFeedback(row) && line.includes(`${REASON_START} round ${owed.count} `)) owed = null; // asked already
    if (row.type !== "user" && !TURN_END.has(row.subtype)) continue;
    if (owed && missingRows(owed, reply) === 0) owed = null;
    reply = "";
  }
  return owed;
}

/** Reason to continue the turn, or null to let it end. */
function blockReason(payload) {
  if (!payload || payload.hook_event_name !== "Stop" || payload.stop_hook_active || !payload.transcript_path)
    return null;
  const owed = owedRound(payload.transcript_path);
  if (!owed) return null;
  const reply =
    typeof payload.last_assistant_message === "string" && payload.last_assistant_message
      ? payload.last_assistant_message
      : finalReplyText(payload.transcript_path);
  if (!reply) return null;
  const missing = missingRows(owed, reply);
  if (missing === 0) return null;
  return (
    `${REASON_START} round ${owed.count} was recorded, but ${missing} of ${owed.count} table rows are missing or ` +
    "different in the final reply. Print the helper's whole progress table there now, every round from the first to " +
    "the newest in one table with its header and unchanged, followed by its legend, shares, reconciliation and " +
    "plateau kind. Tool output does not reach the user. This check fires once per recorded round."
  );
}

if (typeof module !== "undefined" && module.exports) module.exports = { blockReason, owedRound, tables };

if (require.main === module) {
  let raw = "";
  process.stdin.setEncoding("utf8");
  process.stdin.on("data", (chunk) => (raw += chunk));
  process.stdin.on("end", () => {
    try {
      const reason = blockReason(JSON.parse(raw));
      if (reason) process.stdout.write(JSON.stringify({ decision: "block", reason }));
    } catch (_) {
      // A delivery check never breaks the session.
    }
  });
}
