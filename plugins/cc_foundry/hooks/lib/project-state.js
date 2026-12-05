"use strict";

const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");

const LEGACY_NOTICE = ".legacy-state-notified";
const STATE_TEMP = /^\.state-[0-9a-f]{32}$/;
const STATE_TEMP_PATHSPECS = [
  ":(icase,glob)**/.state-*",
  // Git's glob does not normalize Unicode. Include dotfiles with non-ASCII bytes and the NFKC aliases of a leading dot.
  ":(glob)**/.*[! -~]*",
  ":(glob)**/\u2024*",
  ":(glob)**/\uFE52*",
  ":(glob)**/\uFF0E*",
];
const STATE_TEMP_TTL_MS = 30 * 24 * 60 * 60 * 1000;

/** Locate the nearest checkout marker without opening it or any Git metadata. */
function nearestCheckout(start) {
  for (let dir = start; ; dir = path.dirname(dir)) {
    if (fs.lstatSync(path.join(dir, ".git"), { throwIfNoEntry: false })) return dir;
    if (path.dirname(dir) === dir) return null;
  }
}

/** Use the canonical project directory as the fallback for an unversioned project. */
function checkoutRoot(project) {
  const absolute = path.isAbsolute(project) ? project : `${process.cwd()}${path.sep}${project}`;
  const start = fs.realpathSync.native(absolute);
  if (!fs.statSync(start).isDirectory()) throw new Error("project is not a directory");
  return nearestCheckout(start) || start;
}

/** Hash the complete canonical slash-separated path, including case and Unicode. */
function projectKey(canonical) {
  const name = canonical
    .slice(canonical.lastIndexOf("/") + 1)
    .replace(/[^A-Za-z0-9._-]/gu, "_")
    .slice(0, 40);
  const digest = crypto.createHash("sha256").update(canonical, "utf8").digest("hex").slice(0, 16);
  return `${name || "project"}-${digest}`;
}

/** Resolve links through the nearest existing parent so a config home that is not created yet is compared by location. */
function physicalPath(target) {
  const missing = [];
  let existing = target;
  while (!fs.existsSync(existing)) {
    const parent = path.dirname(existing);
    if (parent === existing) return target;
    missing.unshift(path.basename(existing));
    existing = parent;
  }
  return path.join(fs.realpathSync.native(existing), ...missing);
}

/** Use the config home outside the checkout's legacy state directory. */
function statePathForCheckout(checkout) {
  const config = path.resolve(process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), ".claude"));
  const legacyConfig = path.join(checkout, ".claude");
  // A session at the user's home, or in a repository rooted there, has the config home as its own .claude folder.
  for (const candidate of [config, physicalPath(config)]) {
    if (candidate.split(path.sep).some((part) => part.toLowerCase() === ".git")) {
      throw new Error("Claude config home overlaps a Git administration directory");
    }
    const relative = path.relative(legacyConfig, candidate);
    const part = relative.split(path.sep)[0];
    if ((process.platform === "win32" ? part.toLowerCase() : part) === "state") {
      throw new Error("Claude config home overlaps checkout state");
    }
  }
  return path.join(config, "state", "projects", projectKey(checkout.split(path.sep).join("/")));
}

/** Compute the storage path without creating or inspecting the state directory. */
function projectStatePath(project) {
  return statePathForCheckout(checkoutRoot(project));
}

/** Validate each component below the user-selected config home without following state links. */
function stateDirectory(dir, create) {
  if (create) {
    try {
      fs.mkdirSync(dir, { mode: 0o700 });
    } catch (err) {
      if (err.code !== "EEXIST") throw err;
    }
  }
  const stat = fs.lstatSync(dir, { throwIfNoEntry: false });
  if (!stat) return null;
  if (!stat.isDirectory() || (typeof process.getuid === "function" && stat.uid !== process.getuid())) {
    throw new Error("unsafe project state directory");
  }
  return dir;
}

/** Resolve the state directory for hook I/O and emit any pending legacy-location notice. */
function openProjectState(project, { create = false, session = false } = {}) {
  const checkout = checkoutRoot(project);
  const dir = statePathForCheckout(checkout);
  const projects = path.dirname(dir);
  const state = path.dirname(projects);
  const config = path.dirname(state);
  let present = stateDirectory(state, false) && stateDirectory(projects, false) && stateDirectory(dir, false);
  const legacy = path.join(checkout, ".claude", "state");
  const marker = path.join(dir, LEGACY_NOTICE);
  const legacyFound =
    !fs.existsSync(marker) &&
    (fs.existsSync(path.join(legacy, "session-context.md")) || fs.existsSync(path.join(legacy, "session")));
  if (!present && (create || legacyFound)) {
    fs.mkdirSync(config, { recursive: true, mode: 0o700 });
    stateDirectory(state, true);
    stateDirectory(projects, true);
    present = stateDirectory(dir, true);
  }
  if (!present) return null;
  if (
    legacyFound &&
    !fs.readdirSync(dir).some((name) => {
      if (name === LEGACY_NOTICE || STATE_TEMP.test(name)) return false;
      if (name !== "session") return true;
      const store = stateDirectory(path.join(dir, name), false);
      return store && fs.readdirSync(store).length > 0;
    })
  ) {
    try {
      fs.closeSync(fs.openSync(marker, "wx", 0o600));
      const displayed = legacy.replace(/[\x00-\x1f\x7f]/g, (char) => JSON.stringify(char).slice(1, -1));
      process.stderr.write(`Foundry: Previous project state remains at ${displayed}. It was not migrated.\n`);
    } catch (err) {
      if (err.code !== "EEXIST") throw err;
    }
  }
  return session ? stateDirectory(path.join(dir, "session"), false) : dir;
}

/** Expire only abandoned atomic-write files inside the selected project store. */
function expireStateFiles(project, gitTrackedFiles) {
  const dir = openProjectState(project);
  if (!dir) return;
  // An overridden repository or index can hide tracked files from normal checkout discovery.
  if (["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"].some((key) => process.env[key])) return;
  const checkout = nearestCheckout(fs.realpathSync.native(dir));
  let indexedNames;
  const cutoff = Date.now() - STATE_TEMP_TTL_MS;
  for (const name of fs.readdirSync(dir)) {
    if (!STATE_TEMP.test(name)) continue;
    const file = path.join(dir, name);
    const stat = fs.lstatSync(file, { throwIfNoEntry: false });
    if (!stat?.isFile() || stat.nlink !== 1 || stat.mtimeMs >= cutoff) continue;
    // Compare basenames across the index so case or Unicode spelling differences in parent paths cannot hide a match.
    if (checkout && !indexedNames) {
      indexedNames = new Set(
        Array.from(gitTrackedFiles(checkout, STATE_TEMP_PATHSPECS), (file) =>
          path.basename(file).toUpperCase().normalize("NFKC"),
        ),
      );
    }
    if (indexedNames?.has(name.toUpperCase())) continue;
    try {
      fs.unlinkSync(file);
    } catch (err) {
      if (err.code !== "ENOENT") throw err;
    }
  }
}

/** Reject nonordinary or multiply linked leaves before reading or mutating state. */
function stateFileStat(file) {
  const stat = fs.lstatSync(file, { throwIfNoEntry: false });
  if (stat?.isSymbolicLink() || (stat?.isFile() && stat.nlink !== 1)) {
    throw new Error("unsafe linked state file");
  }
  if (stat && !stat.isFile()) throw new Error("unsafe state file");
  return stat;
}

/** Open a verified leaf without truncating it, or create a missing leaf exclusively. */
function openStateFile(file, flags, before) {
  const create = before ? 0 : fs.constants.O_CREAT | fs.constants.O_EXCL;
  const noFollow = (fs.constants.O_NOFOLLOW || 0) | (fs.constants.O_NONBLOCK || 0);
  let fd;
  try {
    fd = fs.openSync(file, flags | create | noFollow, 0o600);
  } catch (err) {
    // Another hook may have created the file first. Use it only after normal leaf verification.
    if (!before && err.code === "EEXIST") {
      const appeared = stateFileStat(file);
      if (appeared) return openStateFile(file, flags, appeared);
    }
    throw err;
  }
  try {
    const opened = fs.fstatSync(fd);
    if (!opened.isFile() || opened.nlink !== 1 || (before && !sameEntry(before, opened))) {
      throw new Error("state file changed during open");
    }
    return fd;
  } catch (err) {
    fs.closeSync(fd);
    throw err;
  }
}

/** Compare identities from independent filesystem lookups. */
function sameEntry(expected, current) {
  return current?.dev === expected.dev && current.ino === expected.ino && current.birthtimeMs === expected.birthtimeMs;
}

/** Read an ordinary state file and retain its identity for a later consume operation. */
function readStateFile(file) {
  const stat = stateFileStat(file);
  if (!stat) return null;
  const fd = openStateFile(file, fs.constants.O_RDONLY, stat);
  try {
    return { stat, text: fs.readFileSync(fd, "utf8") };
  } finally {
    fs.closeSync(fd);
  }
}

module.exports = {
  expireStateFiles,
  openProjectState,
  openStateFile,
  projectKey,
  projectStatePath,
  readStateFile,
  sameEntry,
  stateFileStat,
};
