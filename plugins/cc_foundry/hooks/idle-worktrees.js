#!/usr/bin/env node
// idle-worktrees.js — SessionStart hook (matcher: startup|resume)
//
// PURPOSE
//   Name the managed worktrees earlier runs left idle, so the user can decide about them. This
//   hook only reports: bin/heal_git_artifacts.py assesses and retires in place trees the user approves.
//
// WHAT COUNTS
//   Registered linked worktrees named agent-*, oss-* or dev-* directly under the primary checkout's
//   .worktrees/ or .claude/worktrees/, untouched for 2 hours (directory, index, HEAD or HEAD log). Under a root
//   that is or resolves into .worktrees/, shared with the user and other tools, only trees whose
//   git admin dir holds the ai-rig-managed marker count. Symlinked entries, a root resolving
//   outside the checkout, retired trees, and the tree this session runs in are left out. A retired tree carries
//   the cleanup helper's lock reason and a detached HEAD (older releases renamed it retired-*); one still on a
//   branch is an unfinished retirement and is named. Idle says nothing about whether a tree holds work.
//
// OUTPUT
//   At least one idle tree → one JSON object on stdout:
//     systemMessage                         shown to the user: the names, and that nothing was moved
//     hookSpecificOutput.additionalContext  for the model: how to review and retire approved trees
//   Nothing idle, not a git checkout, or unreadable → no stdout. No git process is started.
//
// EXIT CODES
//   0  always — never blocks session start; every error is silent.

"use strict";

const fs = require("fs");
const path = require("path");

const ROOTS = [[".worktrees"], [".claude", "worktrees"]];
const SHARED_ROOT = ".worktrees";
const OWNER_MARKER = "ai-rig-managed";
// Names earlier releases gave retired trees: a renamed sibling, or a shared retirement directory.
const RETIRED_ENTRY = /^(?:retired|retired-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{16}-[\s\S]+)$/i;
// The exact bytes heal_git_artifacts.py writes into a retired worktree's lock.
const RETIRED_LOCK = "retired by heal_git_artifacts.py\n";
// The name reaches model context, so only plain characters qualify.
const MANAGED_NAME = /^(agent|oss|dev)-[A-Za-z0-9._-]{1,100}$/;
const IDLE_MS = 2 * 60 * 60 * 1000;
// 2 hours in days, for the review command; the script's own default age is far longer.
const IDLE_DAYS = "0.083";
const SHOWN = 5;

function isStrictlyInside(child, parent) {
  const rel = path.relative(parent, child);
  return rel !== "" && rel !== ".." && !rel.startsWith(".." + path.sep) && !path.isAbsolute(rel);
}

/** Read a Git metadata line only from a regular file. */
function gitMetadataLine(file) {
  if (!fs.lstatSync(file).isFile()) return null;
  return fs.readFileSync(file, "utf8").replace(/\r?\n$/, "");
}

/** Return the registration only when Git's admin directory and checkout point to each other. */
function linkedCheckout(tree) {
  const marker = path.join(tree, ".git");
  const pointer = gitMetadataLine(marker);
  if (!pointer?.startsWith("gitdir: ")) return null;
  const admin = path.resolve(tree, pointer.slice("gitdir: ".length));
  if (!fs.lstatSync(admin).isDirectory()) return null;
  const head = fs.lstatSync(path.join(admin, "HEAD"));
  if (!head.isFile() || head.size === 0) return null;
  const commonPointer = gitMetadataLine(path.join(admin, "commondir"));
  const backlink = gitMetadataLine(path.join(admin, "gitdir"));
  if (!commonPointer || !backlink) return null;
  const common = fs.realpathSync.native(path.resolve(admin, commonPointer));
  const registry = fs.realpathSync.native(path.join(common, "worktrees"));
  const adminParent = path.dirname(fs.realpathSync.native(admin));
  if (path.relative(registry, adminParent) !== "") return null;
  if (path.relative(marker, fs.realpathSync.native(path.resolve(admin, backlink))) !== "") return null;
  return { admin, common };
}

/** Report whether the cleanup helper locked this registration as retired; any doubt reads as not retired. */
function hasRetiredLock(admin) {
  try {
    const file = path.join(admin, "locked");
    const stats = fs.lstatSync(file);
    return stats.isFile() && stats.size === RETIRED_LOCK.length && fs.readFileSync(file, "utf8") === RETIRED_LOCK;
  } catch (_) {
    return false;
  }
}

/** Report whether a sweep root lies in a retired checkout below the primary one. */
function insideRetiredTree(root, primary) {
  for (let dir = root; isStrictlyInside(dir, primary); dir = path.dirname(dir)) {
    try {
      const checkout = linkedCheckout(dir);
      if (checkout && hasRetiredLock(checkout.admin)) return true;
    } catch (_) {}
  }
  return false;
}

/** Find the primary checkout above `cwd`; a linked checkout names it through its common git dir. */
function primaryCheckout(cwd) {
  for (let dir = cwd; ; dir = path.dirname(dir)) {
    if (fs.existsSync(path.join(dir, ".git"))) {
      if (fs.statSync(path.join(dir, ".git")).isDirectory()) return dir;
      const checkout = linkedCheckout(dir);
      if (!checkout) return null;
      const { common } = checkout;
      return path.basename(common) === ".git" ? path.dirname(common) : null;
    }
    if (path.dirname(dir) === dir) return null;
  }
}

function lastActivityMs(tree, admin) {
  let latest = fs.statSync(tree).mtimeMs;
  for (const name of ["index", "HEAD", path.join("logs", "HEAD")]) {
    const stats = fs.statSync(path.join(admin, name), { throwIfNoEntry: false });
    if (stats) latest = Math.max(latest, stats.mtimeMs);
  }
  return latest;
}

/** List idle managed trees as paths relative to the primary checkout. */
function idleTrees(here, primary, now) {
  const primaryGit = fs.realpathSync.native(path.join(primary, ".git"));
  const shared = path.join(primary, SHARED_ROOT);
  const sharedReal = fs.existsSync(shared) ? fs.realpathSync.native(shared) : shared;
  const found = new Map();
  for (const parts of ROOTS) {
    let root;
    let entries;
    try {
      root = fs.realpathSync.native(path.join(primary, ...parts));
      if (!isStrictlyInside(root, primary) || insideRetiredTree(root, primary)) continue;
      if (
        path
          .relative(primary, root)
          .split(path.sep)
          .some((part) => RETIRED_ENTRY.test(part))
      )
        continue;
      entries = fs.readdirSync(root, { withFileTypes: true });
    } catch (_) {
      continue;
    }
    const isShared =
      parts[parts.length - 1] === SHARED_ROOT || root === sharedReal || isStrictlyInside(root, sharedReal);
    for (const entry of entries) {
      if (!entry.isDirectory() || !MANAGED_NAME.test(entry.name)) continue;
      const tree = path.join(root, entry.name);
      if (here === tree || isStrictlyInside(here, tree)) continue;
      try {
        const checkout = linkedCheckout(tree);
        if (!checkout || path.relative(primaryGit, checkout.common) !== "") continue;
        const { admin } = checkout;
        if (hasRetiredLock(admin) && !gitMetadataLine(path.join(admin, "HEAD"))?.startsWith("ref: ")) continue;
        if (isShared && !fs.statSync(path.join(admin, OWNER_MARKER), { throwIfNoEntry: false })?.isFile()) continue;
        if (now - lastActivityMs(tree, admin) < IDLE_MS) continue;
        found.set(tree, path.relative(primary, tree).split(path.sep).join("/"));
      } catch (_) {}
    }
  }
  return [...found.values()].sort();
}

/** Quote a filesystem path as a single Bash argument, including in Git Bash on Windows. */
function bashPath(file) {
  return "'" + file.split(path.sep).join("/").replace(/'/g, "'\\''") + "'";
}

/** Render the preview with the same working directory used to enumerate trees. */
function report(names, primary) {
  const listed = names.slice(0, SHOWN).join(", ") + (names.length > SHOWN ? `, and ${names.length - SHOWN} more` : "");
  const summary = `Idle worktrees from earlier runs, nothing moved: ${listed}.`;
  const script = path.join(__dirname, "..", "bin", "heal_git_artifacts.py");
  const context =
    `${summary} Idle trees can still hold work. If the user wants cleanup, run this preview.\n` +
    `cd -- ${bashPath(primary)} && python -I ${bashPath(script)} worktrees --include-orphans --min-age-days ${IDLE_DAYS}\n` +
    "Show what it lists, and rerun the command with --apply and the exact --only ID from the preview for each " +
    "candidate the user approves. Leave the session's current checkout in place. " +
    "A registered worktree is retired where it is: HEAD is detached and the worktree locked, and its folder stays. " +
    "To free the disk the user runs git worktree unlock <path>, then git worktree remove <path>. " +
    "Eligible empty orphans are removed.";
  return JSON.stringify({
    systemMessage: summary,
    hookSpecificOutput: { hookEventName: "SessionStart", additionalContext: context },
  });
}

let raw = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => (raw += chunk));
process.stdin.on("end", () => {
  try {
    const data = JSON.parse(raw);
    if (data.hook_event_name !== "SessionStart") return;
    if (data.source && data.source !== "startup" && data.source !== "resume") return;
    const here = fs.realpathSync.native(data.cwd || process.cwd());
    const primary = primaryCheckout(here);
    if (!primary) return;
    const names = idleTrees(here, primary, Date.now());
    if (names.length) process.stdout.write(report(names, primary));
  } catch (_) {}
});
