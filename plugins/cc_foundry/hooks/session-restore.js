#!/usr/bin/env node
// session-restore.js — SessionStart hook (matcher: clear)
//
// PURPOSE
//   `/foundry:session dump` writes a compact handover doc to
//   the checkout’s config-home state under session/<slug>.md and points LATEST at its slug.
//   A skill cannot invoke /clear (no programmatic slash invocation outside the
//   Agent SDK), so the user sends it manually. This hook closes the loop from
//   the other side: on the fresh session it injects that doc back into context,
//   making restore free and reducing the flow to dump + /clear.
//
// INJECTION MECHANISM
//   Raw process.stdout.write of plain text. Per hooks.md, SessionStart is one of
//   the three events whose stdout is added as context Claude can see and act on.
//   Chosen over hookSpecificOutput.additionalContext because raw stdout is the
//   variant proven in this environment (caveman-activate.js).
//
// GATES
//   1. SessionStart event; source, when present, must be "clear".
//   2. The store resolves inside the config-home project state and LATEST names a plain basename.
//   3. Frontmatter says consumed: false.
//   4. Frontmatter `created` parses and is within 30 minutes of now.
//   Any gate failing → exit 0 with no stdout. Silence is the correct outcome:
//   almost every /clear has no pending handover.
//
// SIZE GUARD
//   Budget the entire framed output. Preserve named recall and prioritize the goal
//   and next step over the files table when even those excerpts need clipping.
//
// CONSUMPTION
//   After injection, independently rewrite the unchanged document's flag and clear the unchanged pointer.
//   Failures are diagnostic and never block session start.
//
// EXIT CODES
//   0  always — inject (stdout) or stay silent. Never blocks session start.

"use strict";

const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const { openStateFile, readStateFile, openProjectState, sameEntry } = require("./lib/project-state.js");

const MAX_AGE_MS = 30 * 60 * 1000; // auto-restore window
const MAX_INJECT_CHARS = 8000; // Includes the warning, untrusted boundaries and recall pointer.

/**
 * Split a doc into its frontmatter block and body. Returns null when there is no leading `---` block.
 * `head` keeps BOTH delimiter lines and its trailing newline, so `head + body` round-trips the file
 * byte for byte — dropping the closing `---` would corrupt the doc on every consumption rewrite.
 */
function splitFrontmatter(text) {
  if (!text.startsWith("---")) return null;
  const close = text.indexOf("\n---", 3);
  if (close === -1) return null;
  const bodyStart = text.indexOf("\n", close + 1);
  if (bodyStart === -1) return { head: text, body: "" };
  return { head: text.slice(0, bodyStart + 1), body: text.slice(bodyStart + 1) };
}

/**
 * Parse `key: value` lines out of a frontmatter block. Values keep their raw text.
 * Splits on `\r?\n`: a doc written on Windows carries CRLF, and `.` in JS regex excludes `\r`,
 * so a `\n`-only split left every value unmatched — no fields, every gate below failing silent.
 */
function parseFields(head) {
  const fields = {};
  for (const line of head.split(/\r?\n/)) {
    const m = line.match(/^([A-Za-z_][\w-]*):\s*(.*)$/);
    if (m) fields[m[1]] = m[2].trim();
  }
  return fields;
}

/** Extract one `## Heading` section (heading line included) up to the next `##` heading. */
function section(body, heading) {
  const lines = body.split("\n");
  const start = lines.findIndex((l) => l.trim() === heading);
  if (start === -1) return "";
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i++) {
    if (/^##\s/.test(lines[i])) {
      end = i;
      break;
    }
  }
  return lines.slice(start, end).join("\n").trimEnd();
}

/** Minutes elapsed since `createdMs`, floored. */
function ageMinutes(createdMs) {
  return Math.floor((Date.now() - createdMs) / 60000);
}

/** Keep a clipped section valid UTF-16 even at an astral character boundary. */
function clip(text, limit) {
  if (text.length <= limit) return text;
  return text.slice(0, limit - 1).replace(/[\uD800-\uDBFF]$/, "") + "…";
}

function buildOutput(slug, body, fields, docPath, budget) {
  const age = ageMinutes(Date.parse(fields.created));
  const branch = fields.branch ? `, branch ${fields.branch}` : "";
  const banner = `[session] restored from \`${slug}\` — dumped ${age} min ago${branch}. Source: ${docPath}\n\n`;
  const full = banner + body.trim() + "\n";
  if (full.length <= budget) return full;

  const recall = `\n\nContent omitted. → /foundry:session recall ${slug} for the full document\n`;
  // Leave two separators and room for both action sections, even with a huge branch name or file table.
  const header = banner.length <= budget / 4 ? banner : "[session] restored partial handover\n\n";
  const room = budget - header.length - recall.length - 4;
  const goal = section(body, "## Goal");
  const next = section(body, "## Next step");
  const first = clip(goal, room - Math.min(next.length, Math.floor(room / 2)));
  const last = clip(next, room - first.length);
  const files = section(body, "## Files touched");
  const remaining = room - first.length - last.length;
  const table = remaining > 32 ? clip(files, remaining) : "";
  return header + [first, table, last].filter(Boolean).join("\n\n") + recall;
}

/**
 * Rewrite the unchanged document's consumed flag through its checked descriptor.
 * The trailing `(\r?)` is captured and replayed so a CRLF doc keeps its line ending instead of
 * gaining one lone LF line; the rewrite must round-trip the file byte for byte apart from the flag.
 */
function markConsumed(docPath, doc, split) {
  const rewritten = split.head.replace(/^(consumed:[ \t]*)false[ \t]*(\r?)$/m, "$1true$2");
  if (rewritten === split.head) return;
  const fd = openStateFile(docPath, fs.constants.O_RDWR, doc.stat);
  try {
    const current = fs.fstatSync(fd);
    if (current.size !== doc.stat.size || current.mtimeMs !== doc.stat.mtimeMs) {
      throw new Error("handover changed before consumption");
    }
    const content = Buffer.from(rewritten + split.body);
    fs.writeFileSync(fd, content);
    fs.ftruncateSync(fd, content.length);
  } finally {
    fs.closeSync(fd);
  }
}

/** Recheck confinement and identity before accessing the original handover store. */
function verifyStore(cwd, dir, store) {
  if (openProjectState(cwd, { session: true }) !== dir || !sameEntry(store, fs.lstatSync(dir))) {
    throw new Error("handover store changed");
  }
}

let raw = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => (raw += chunk));
process.stdin.on("end", () => {
  try {
    const data = JSON.parse(raw);
    if (data.hook_event_name !== "SessionStart") process.exit(0);
    // Lenient on source: hooks.json already filters with matcher "clear". Reject
    // only an explicitly different source, so a payload without the field still works.
    if (data.source && data.source !== "clear") process.exit(0);

    const cwd = data.cwd;
    if (!cwd || typeof cwd !== "string") process.exit(0);

    const dir = openProjectState(cwd, { session: true });
    if (!dir) return;
    const store = fs.lstatSync(dir);
    const latestPath = path.join(dir, "LATEST");
    const latest = readStateFile(latestPath);
    if (!latest) return;
    const slug = latest.text.trim();
    // Blank LATEST = consumed by `/foundry:session recall`, which empties rather than deletes it.
    // Reject separators/traversal so the pointer can never reach outside the store dir.
    if (!slug || /[/\\:\0]/.test(slug) || slug.includes("..")) return;

    const docPath = path.join(dir, `${slug}.md`);
    const doc = readStateFile(docPath);
    if (!doc) return;
    const split = splitFrontmatter(doc.text);
    if (!split) process.exit(0);

    const fields = parseFields(split.head);
    if (fields.consumed !== "false") process.exit(0);

    const createdMs = Date.parse(fields.created || "");
    const now = Date.now();
    if (Number.isNaN(createdMs) || createdMs > now || now - createdMs > MAX_AGE_MS) process.exit(0);

    const boundary = `untrusted-${crypto.randomBytes(16).toString("hex")}`;
    const start = `Handover written by a prior session in this checkout via /foundry:session dump; confirm the next step with the user before acting.\n<${boundary}>\n`;
    const end = `</${boundary}>\n`;
    const output = buildOutput(slug, split.body, fields, docPath, MAX_INJECT_CHARS - start.length - end.length);
    process.stdout.write(start + output + end);

    try {
      verifyStore(cwd, dir, store);
      markConsumed(docPath, doc, split);
    } catch (err) {
      process.stderr.write(`session-restore: could not mark handover consumed: ${err.message}\n`);
    }
    try {
      verifyStore(cwd, dir, store);
      const pending = readStateFile(latestPath);
      // A concurrent dump may have replaced LATEST. Keep its pointer. Node has no atomic
      // compare-and-unlink, so a replacement after this last check can still race removal.
      if (!pending || !sameEntry(latest.stat, pending.stat) || latest.text !== pending.text) return;
      verifyStore(cwd, dir, store);
      fs.unlinkSync(latestPath);
    } catch (err) {
      process.stderr.write(`session-restore: could not clear LATEST: ${err.message}\n`);
    }
  } catch (err) {
    if (err.name !== "SyntaxError") process.stderr.write(`session-restore: state operation skipped: ${err.message}\n`);
  }
});
