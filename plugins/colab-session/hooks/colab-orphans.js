#!/usr/bin/env node
// colab-orphans.js — turn-end Stop hook (and, on Codex, a SessionEnd hook)
//
// PURPOSE
//   Warn when a turn ends while a Colab runtime may still be allocated. The Colab helper
//   (bin/colab_run.py) records every allocation attempt under .temp/colab/registry/ and keeps the
//   entry until the runtime is verified released. This hook only reads that registry and reports;
//   it never calls the network or the Colab CLI and never stops anything.
//
// WHAT COUNTS
//   Every visible .json directory entry in the active registry stands for an unreleased allocation.
//   This hook covers the whole checkout, including entries without an allocation-shaped name.
//   The helper archives entries under registry/closed/ after proof of release. Only the active
//   directory is listed. Its contents are read for endpoint and candidate guidance.
//
// COMMANDS
//   The CLI invocation and the endpoint pattern come from bin/_colab/cli-pin.json, the file the
//   helper (bin/_colab/constants.py) reads too, so both always print the same command. With
//   COLAB_AUTH=adc every command carries "--auth adc" right after the colab executable, as the helper's
//   own CLI calls do; with the default (oauth2, or unset) the commands are unchanged. Only an
//   endpoint matching that pattern in full enters a printed command; any other registry text is
//   counted, never echoed. Without a usable pin file no command is printed at all: the allocation
//   names are listed and the warning says the check is incomplete.
//
// HOSTS
//   Both hosts run it on Stop (end of each turn), whose systemMessage reaches the user. It prints the
//   warning, scan gaps included, once per session for each set of holdings, and never blocks or
//   continues the turn (the output is {"systemMessage": ...} and nothing else).
//   Claude Code runs it from claude-hooks.json (10 s timeout), on Stop only. SessionEnd cannot carry the
//   warning there: Claude Code discards a SessionEnd hook's systemMessage, 2.1.358 showed no stderr of
//   one on /exit either, and it cancels a plugin's SessionEnd hook after 1.5 s whatever its timeout.
//   Codex runs it from codex-hooks.json with the argument "codex", on Stop and on SessionEnd: Codex caps
//   SessionEnd hooks at 3 s, so the scan budget is shorter, and defines no output schema for them (0.175.0).
//
// BOUNDED SCAN
//   Locate and list the active registry within MAX_SCAN_MS. Inspect up to MAX_LISTED names and
//   render up to MAX_READ entries, reading at most MAX_READ_BYTES of record data, newest first.
//   Non-regular, oversized and unreadable entries are named with a check command. A bound on
//   details still leaves the remaining entries unreleased, and the warning says so.
//
// OUTPUT
//   Something to report from a listed registry, or an incomplete discovery → one JSON object on stdout:
//     systemMessage   shown to the user: each endpoint's note on one line and its stop command
//                     alone on the next, so pasting the command line runs exactly that command
//   Otherwise no stdout. Allocation names shown come from their file names.
//   A turn end reports the same as a session end, scan gaps included: neither host displays what a
//   SessionEnd hook prints, so the turn end is the only channel that reaches the user.
//
// ONE WARNING PER SESSION
//   After listing the registry, the first run to create .temp/colab/orphans-warned-<session id>
//   (exclusive create, so parallel runs cannot both win) prints; a later one stays silent. Incomplete
//   discovery and session-end payloads without a usable session id warn without a marker.
//   The turn end claims its own marker, orphans-warned-<session id>.stop-<holdings digest>
//   ("." never occurs in a session key, so it never silences the session-end warning). The digest
//   covers the names in the listing, displayed endpoint guidance, and whether discovery failed.
//   A new holding or stop command can prompt another warning in the same session. The marker
//   goes into .temp/colab only when the registry was listed (its path then holds no symlink); when
//   that fails, or the registry could not be listed, it goes into the system temp directory, keyed by
//   checkout. A turn end stays silent when neither marker can be created, and without a session id:
//   a warning repeated at every turn is worse than none there.
//
// EXIT CODES
//   0  always — never blocks session end or a turn. A registry that cannot be located or listed is reported as
//      incomplete. A missing or empty registry prints nothing.

"use strict";

const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { TextDecoder } = require("util");

const CODEX = process.argv[2] === "codex";
// Shipped with the helper's package; the helper reads the same file (bin/_colab/constants.py).
const PIN_FILE = path.join(__dirname, "..", "bin", "_colab", "cli-pin.json");
const PIN_HINT = "bin/_colab/cli-pin.json";
const REGISTRY_PARTS = [".temp", "colab", "registry"];
const MARKER_DIR_PARTS = [".temp", "colab"];
// Scan bounds, a time budget included (host timeouts: 10 s on Claude Code, 3 s on Codex).
const MAX_LISTED = 10000;
const MAX_READ = 1000;
const MAX_READ_BYTES = 8 * 1024 * 1024;
const MAX_SCAN_MS = CODEX ? 1500 : 4000;
// Counted from process start: node startup and stdin already spent part of the host's timeout.
const DEADLINE = Date.now() - Math.round(process.uptime() * 1000) + MAX_SCAN_MS;
// The helper's records.py also caps registry files at this size.
const MAX_ENTRY_BYTES = 64 * 1024;
const SAFE_SESSION = /^[A-Za-z0-9_-]{1,128}$/;
// Candidate states meaning the user or a listing already settled that endpoint.
const SETTLED_CANDIDATE = new Set(["dismissed", "gone"]);

// Keep invalid UTF-8 and a byte order mark from being repaired into displayable JSON.
const UTF8 = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
const TURN_END_MARKER_SUFFIX = ".stop";
const OUT_OF_TIME_LOCATING = "ran out of time locating";

/** True once the scan's time budget is spent. */
function outOfTime() {
  return Date.now() > DEADLINE;
}

/** Return the auth option the helper passes the CLI, as printed after it: " --auth adc" when COLAB_AUTH selects
 *  application default credentials (any case, surrounding space ignored), else "" so the CLI keeps its default. The
 *  helper (bin/_colab/guidance.py) reads the same variable and puts the option in the same place. */
function authOption() {
  return (process.env.COLAB_AUTH || "").trim().toLowerCase() === "adc" ? " --auth adc" : "";
}

/** Read the shared CLI pin: {command, endpoint} or null when the file is missing or malformed. The command carries the
 *  auth option, so every printed stop and check command runs with the credentials the helper itself uses. */
function loadPin() {
  try {
    const pin = JSON.parse(fs.readFileSync(PIN_FILE, "utf8"));
    const cli = pin?.cli;
    const usable = Array.isArray(cli) && cli.length > 0 && cli.every((part) => typeof part === "string" && part !== "");
    if (!usable || typeof pin.endpoint !== "string") return null;
    return { command: cli.join(" ") + authOption(), endpoint: new RegExp(`^(?:${pin.endpoint})$`) };
  } catch (_) {
    return null;
  }
}

/** Find the checkout root, or use the working directory outside a checkout. */
function searchRoot(start, stat) {
  for (let dir = start; ; dir = path.dirname(dir)) {
    if (outOfTime()) return { reason: OUT_OF_TIME_LOCATING };
    const location = stat(dir);
    if (location && !location.isDirectory()) return { reason: "could not locate" };
    if (stat(path.join(dir, ".git"))) return { root: dir };
    if (path.dirname(dir) === dir) return { root: start };
  }
}

/** Classify registry discovery as absent, listed or incomplete without following registry path symlinks.
 *  An incomplete result keeps the directory it was searching from (`start`) and, once reached, the one it stopped in
 *  (`root`), so a turn-end marker can still be keyed by checkout. */
function discoverRegistry(cwd) {
  const stat = (file) => fs.lstatSync(file, { throwIfNoEntry: false });
  const incomplete = { status: "incomplete", reason: "could not locate" };
  try {
    incomplete.start = path.resolve(cwd || process.cwd());
    const { root, reason } = searchRoot(incomplete.start, stat);
    if (!root) return { ...incomplete, reason };
    incomplete.root = root;
    let registry = root;
    for (const part of REGISTRY_PARTS) {
      if (outOfTime()) return { ...incomplete, reason: OUT_OF_TIME_LOCATING };
      registry = path.join(registry, part);
      const component = stat(registry);
      if (!component) return { status: "absent" };
      if (!component.isDirectory()) return incomplete;
    }
    incomplete.reason = "could not list";
    return { status: "listed", root, registry, names: fs.readdirSync(registry) };
  } catch (_) {
    return incomplete;
  }
}

/** Sort registry entries newest first for display, keeping names whose contents cannot be read. */
function listFiles(registry, names) {
  const files = [];
  for (const name of names) {
    if (outOfTime()) break;
    const file = path.join(registry, name);
    let stats;
    try {
      stats = fs.lstatSync(file);
    } catch (_) {
      // The listing already found this entry; failed metadata only limits its display.
    }
    const readable = stats?.isFile() && stats.size <= MAX_ENTRY_BYTES;
    files.push({ name, file: readable ? file : null, size: readable ? stats.size : 0, mtime: stats?.mtimeMs ?? 0 });
  }
  files.sort((a, b) => b.mtime - a.mtime || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
  return files;
}

/** Read an object for display, or return null when no object can be read. */
function readEntry(file) {
  if (file === null) return null;
  try {
    const entry = JSON.parse(UTF8.decode(fs.readFileSync(file)));
    return entry !== null && typeof entry === "object" && !Array.isArray(entry) ? entry : null;
  } catch (_) {
    return null;
  }
}

/** Keep the presence verdict for every listed name and gather display details within the scan bounds. */
function readEntries(registry, names) {
  names = names.filter((name) => name.endsWith(".json") && !name.startsWith(".")).sort();
  const files = listFiles(registry, names.slice(0, MAX_LISTED));
  const entries = [];
  let bytes = 0;
  for (const { file, name, size } of files) {
    if (outOfTime() || entries.length >= MAX_READ || bytes + size > MAX_READ_BYTES) break;
    bytes += size;
    entries.push({ name, record: readEntry(file) });
  }
  return { entries, names, scan: { timedOut: outOfTime() } };
}

/** Short hex digest of `text`. */
function digest(text) {
  return crypto.createHash("sha256").update(text, "utf8").digest("hex").slice(0, 16);
}

/** Key the warning on listed holdings and rendered details, ignoring scan order and timing. */
function holdingsDigest(entries, names, scan, pin, registryHint) {
  const blocks = entries.map((entry) => [entry.name, entryLines(entry, pin, registryHint)]);
  blocks.sort(([left], [right]) => (left < right ? -1 : left > right ? 1 : 0));
  return digest(JSON.stringify({ names, blocks, incomplete: Boolean(scan.incomplete) }));
}

/** Collect what one unresolved entry still holds: endpoints the pin's pattern admits, a count of all others. */
function holdings(entry, pin) {
  const found = [];
  let hidden = 0;
  const take = (endpoint, candidate) => {
    if (typeof endpoint !== "string" || endpoint === "") return;
    if (pin !== null && pin.endpoint.test(endpoint)) found.push({ endpoint, candidate });
    else hidden += 1;
  };
  take(entry.endpoint, false);
  for (const item of Array.isArray(entry.candidates) ? entry.candidates : []) {
    if (!SETTLED_CANDIDATE.has(item?.state)) take(item?.endpoint, true);
  }
  return { found, hidden };
}

/** Render an entry by its filename, with stop or check guidance when the CLI pin is available. */
function entryLines(entry, pin, registryHint) {
  const file = entry.name.replace(/[\\\p{C}\p{Zl}\p{Zp}]/gu, (char) =>
    char === "\\" ? "\\\\" : `\\u${char.codePointAt(0).toString(16).padStart(4, "0")}`,
  );
  const name = file.slice(0, -".json".length);
  const check = pin === null ? [] : [`    ${pin.command} sessions`];
  if (entry.record === null) {
    return ["", `Could not read registry entry: ${file}.${pin === null ? "" : " Check with:"}`, ...check];
  }
  const { found, hidden } = holdings(entry.record, pin);
  if (found.length === 0 && hidden === 0) {
    return ["", `Allocation with no endpoint recorded yet: ${name}.${pin === null ? "" : " Check with:"}`, ...check];
  }
  const lines = ["", `  ${name}:`];
  for (const { endpoint, candidate } of found) {
    if (candidate) lines.push("    Candidate (ownership unproven):");
    lines.push(`    ${pin.command} stop -s ${endpoint}`);
  }
  if (hidden > 0 && pin === null) {
    lines.push(`    ${hidden} endpoint(s) recorded, no command shown, see ${registryHint}`);
  } else if (hidden > 0) {
    lines.push(`    ${hidden} endpoint(s) with unreadable text, see ${registryHint}. Check with:`, ...check);
  }
  return lines;
}

/** Render the listed holdings and any gaps in discovery or display. */
function render(entries, total, scan, pin, registryHint) {
  if (total === 0 && !scan.incomplete) return "";
  const lines = ["Colab runtimes may still be allocated; nothing was stopped. Stop each one you no longer need:"];
  for (const entry of entries) lines.push(...entryLines(entry, pin, registryHint));
  if (scan.incomplete) {
    lines.push("", `Registry check incomplete: ${scan.incomplete} ${registryHint}`);
  }
  if (pin === null && total > 0) {
    lines.push(
      `Registry check incomplete: the Colab CLI pin ${PIN_HINT} of the colab-session plugin is unreadable, so no ` +
        "command is shown; reinstall the plugin",
    );
  }
  if (entries.length < total) {
    const reason = scan.timedOut ? "ran out of time after showing" : "showed";
    lines.push(
      `Registry check incomplete: ${reason} ${entries.length} of ${total} entries; ` +
        `the remaining entries still count as unreleased, see ${registryHint}`,
    );
    if (pin !== null) lines.push("Check with:", `    ${pin.command} sessions`);
  }
  return lines.join("\n");
}

/** Return the marker file name part for a session id, or null when the payload has none. */
function markerKey(sessionId) {
  if (typeof sessionId !== "string" || sessionId === "") return null;
  if (SAFE_SESSION.test(sessionId)) return sessionId;
  return crypto.createHash("sha256").update(sessionId, "utf8").digest("hex").slice(0, 32);
}

/** Return the path of this session's session-end warning marker, or null when the payload has no session id. */
function markerPath(root, sessionId) {
  const key = markerKey(sessionId);
  return key === null ? null : path.join(root, ...MARKER_DIR_PARTS, `orphans-warned-${key}`);
}

/** Create `marker` exclusively: true when this run created it, false when it already existed, null on any other
 *  failure. Of two runs for one session, only one may win. */
function createMarker(marker) {
  try {
    fs.closeSync(fs.openSync(marker, "wx"));
    return true;
  } catch (error) {
    return error?.code === "EEXIST" ? false : null;
  }
}

/** Claim this session's single session-end warning; false only when another copy of this hook already holds it. */
function claimWarning(root, sessionId) {
  const marker = markerPath(root, sessionId);
  // Any other failure (read-only directory, quota) still warns: a repeated line beats a silent orphan.
  return marker === null || createMarker(marker) !== false;
}

/** Claim the turn-end warning for one set of holdings: the checkout marker, else one in the system temp directory.
 *  False when either already exists or when neither can be created. */
function claimTurnEnd(discovery, sessionId, holdings) {
  const name = `orphans-warned-${markerKey(sessionId)}${TURN_END_MARKER_SUFFIX}-${holdings}`;
  const markers = [];
  // Only a listed registry proved .temp/colab a real directory: never write through a symlink met while locating it.
  if (discovery.status === "listed") markers.push(path.join(discovery.root, ...MARKER_DIR_PARTS, name));
  // Keyed by checkout: one warning per checkout and session, as the checkout marker gives.
  const checkout = digest(discovery.root || discovery.start || "");
  markers.push(path.join(os.tmpdir(), `colab-session-${checkout}-${name}`));
  for (const marker of markers) {
    const claimed = createMarker(marker);
    if (claimed !== null) return claimed;
  }
  return false;
}

/** Return the systemMessage for one payload, or "" when this run stays silent. */
function warning(data) {
  const event = data?.hook_event_name;
  const turnEnd = event === "Stop";
  if (event !== "SessionEnd" && !turnEnd) return "";
  // A turn end that cannot be deduplicated would repeat at every turn.
  if (turnEnd && markerKey(data.session_id) === null) return "";
  const discovery = discoverRegistry(typeof data.cwd === "string" ? data.cwd : undefined);
  if (discovery.status === "absent") return "";
  const { entries, names, scan } =
    discovery.status === "listed"
      ? readEntries(discovery.registry, discovery.names)
      : { entries: [], names: [], scan: { incomplete: discovery.reason } };
  const pin = names.length > 0 ? loadPin() : null;
  const registryHint = REGISTRY_PARTS.join("/");
  const message = render(entries, names.length, scan, pin, registryHint);
  if (!message) return "";
  if (turnEnd) {
    const reported = holdingsDigest(entries, names, scan, pin, registryHint);
    return claimTurnEnd(discovery, data.session_id, reported) ? message : "";
  }
  return discovery.status === "listed" && !claimWarning(discovery.root, data.session_id) ? "" : message;
}

let raw = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => (raw += chunk));
process.stdin.on("end", () => {
  let data;
  try {
    data = JSON.parse(raw);
  } catch (_) {
    return;
  }
  let systemMessage;
  try {
    systemMessage = warning(data);
  } catch (_) {
    // Exit 0 whatever failed: a non-zero Stop exit can keep a turn going. Session end still gets a notice.
    systemMessage =
      data?.hook_event_name === "SessionEnd"
        ? "Registry check incomplete: the colab-session check failed; a Colab runtime may still be allocated"
        : "";
  }
  if (systemMessage) process.stdout.write(JSON.stringify({ systemMessage }));
});
