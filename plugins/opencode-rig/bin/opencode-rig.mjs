#!/usr/bin/env node
/**
 * opencode-rig CLI.
 *
 * Installs, checks, upgrades, and removes the role agents that OpenCode cannot
 * register from a package, and prints the recommended project configuration.
 * Agent files are hash-stamped so a check can tell our own output from a file
 * the user edited.
 */

import { Buffer } from "node:buffer"
import { spawnSync } from "node:child_process"
import { createHash, randomUUID } from "node:crypto"
import {
  closeSync,
  existsSync,
  fchmodSync,
  fchownSync,
  fstatSync,
  fsyncSync,
  linkSync,
  lstatSync,
  mkdirSync,
  openSync,
  readFileSync,
  readdirSync,
  realpathSync,
  renameSync,
  unlinkSync,
  writeFileSync,
} from "node:fs"
import { createRequire } from "node:module"
import { homedir } from "node:os"
import { delimiter, dirname, isAbsolute, join, parse as parsePath, relative, resolve, sep } from "node:path"
import { fileURLToPath } from "node:url"

const requireFromPackage = createRequire(import.meta.url)
let jsoncParser

/**
 * The JSONC parser, loaded on first use.
 *
 * The package check imports this module for its reference list where no dependency is installed,
 * so only the commands that read a configuration load the parser.
 */
function jsonc() {
  jsoncParser ??= requireFromPackage("jsonc-parser")
  return jsoncParser
}

const HERE = dirname(fileURLToPath(import.meta.url))
const PACKAGE_ROOT = resolve(HERE, "..")
const RESOURCES = join(PACKAGE_ROOT, "src", "resources")
const STAMP = /^<!-- opencode-rig: v(\S+) sha256:([a-f0-9]{64}) -->$/
// The marker keeps its historical `delivery-principles` name so an existing install is migrated in
// place. The body also carries OpenCode's commit and worktree rules.
const BLOCK_BEGIN = "<!-- opencode-rig:delivery-principles begin"
const BLOCK_BEGIN_PATTERN =
  /<!-- opencode-rig:delivery-principles begin sha256=([a-f0-9]{64})(?: created=(yes|no) separator=(none|lf|crlf) prefix=(-|[a-f0-9]{64}) adopted=(-|[^ \r\n]+)(?: file=([a-f0-9]{64}:[a-f0-9]{64}))?)? -->(\r?\n)/
const BLOCK_END = "<!-- opencode-rig:delivery-principles end -->"
const ADOPTION_MARK = "<!-- opencode-rig:adopted-claude "
const ADOPTION_RECORD = /^(\d+|(?:id|line|line-pad)-[a-f0-9]{32}):\d+:[a-f0-9]{64}(?::[a-f0-9]{64})?$/
const MAX_CLAUDE_INSTRUCTIONS_BYTES = 1024 * 1024
const INSTRUCTIONS_MODE = 0o600
const SEPARATORS = { none: "", lf: "\n", crlf: "\r\n" }

/**
 * The references the global instructions block carries, package-relative and in block order.
 *
 * One list drives setup, the package check, and the test that every entry is committed with
 * content, so a reference cannot ship in the block while missing from Git or the tarball.
 */
export const GLOBAL_INSTRUCTION_FILES = Object.freeze([
  "src/resources/references/delivery-principles.md",
  "src/resources/references/commit-rules.md",
  "src/resources/references/worktree-rules.md",
])

const packageJson = JSON.parse(readFileSync(join(PACKAGE_ROOT, "package.json"), "utf8"))
const VERSION = packageJson.version
const NAME = packageJson.name

const HELP = `Usage: opencode-rig <command> [options]

Commands:
  setup           Install the rig-* role agents, merge the shipped permission rules,
                  and write the global instructions block: delivery principles, commit and worktree rules (recommended)
  init            Alias for setup
  check           Verify the installed agents and report the permission and instructions state
  upgrade         Alias for setup --upgrade
  remove          Remove unedited stamped role cards and the managed global instructions block
  doctor          Report install and environment health (install checks only)
  print-config    Print the recommended opencode.jsonc snippet without writing it
  version         Print the package version

Options:
  --project       Target .opencode/agents and opencode.json(c) at the Git root (cwd outside Git)
  --global        Target the user-wide config directory (default)
  --check         Verify only; never write
  --upgrade       Rewrite stamped files whose content changed
  --force         Overwrite a conflicting agent file (setup only)
  --adopt-claude-instructions
                  Setup: copy ~/.claude/CLAUDE.md into the global OpenCode instructions file
                  so the existing global Claude instructions keep applying
  --agents-only   Install or verify the role agents only; skip the permission merge and the
                  global instructions block
  --prune-extra   Setup: remove retired role cards whose complete stamp matches their installed path
                  and bytes; edited, copied or legacy cards are kept and reported
  --assets        Doctor: also curate shipped skill and role cards
  --version       Print the package version
  -h, --help      Show this help
`

const SETUP_FLAGS = [
  "--project",
  "--global",
  "--check",
  "--upgrade",
  "--force",
  "--adopt-claude-instructions",
  "--agents-only",
  "--prune-extra",
]
const COMMAND_FLAGS = {
  setup: SETUP_FLAGS,
  init: SETUP_FLAGS,
  upgrade: SETUP_FLAGS,
  check: ["--project", "--global", "--agents-only", "--adopt-claude-instructions"],
  remove: ["--project", "--global"],
  doctor: ["--project", "--global", "--assets"],
  "print-config": [],
  version: [],
  help: [],
}

function parseArgs(argv) {
  const flags = new Set()
  let command = ""
  for (const arg of argv) {
    if (arg === "-h") flags.add("--help")
    else if (arg === "--version" && !command) command = "version"
    else if (arg.startsWith("-")) flags.add(arg)
    else if (!command) command = arg
    else throw new Error(`unexpected argument: ${arg}`)
  }
  const allowed = Object.hasOwn(COMMAND_FLAGS, command) ? COMMAND_FLAGS[command] : []
  for (const flag of flags) {
    if (flag !== "--help" && !allowed.includes(flag)) {
      throw new Error(`unknown option '${flag}' for ${command || "help"}`)
    }
  }
  return { command, flags }
}

function configRoot() {
  const override = process.env.OPENCODE_CONFIG_DIR?.trim()
  return override || join(homedir(), ".config", "opencode")
}

/**
 * The home directory that anchors the global OpenCode instruction file.
 *
 * OpenCode reads its global rules from the literal `~/.config/opencode/AGENTS.md` and ignores
 * `OPENCODE_CONFIG_DIR` for that path, so the home is a separate seam. `OPENCODE_RIG_HOME` is a
 * test-only override: it lets the suite point setup at a disposable directory without touching
 * the developer's home. It fails closed when the directory does not exist, so a wrong value can
 * never make setup test one home and then create another.
 */
function homeDir() {
  const override = process.env.OPENCODE_RIG_HOME?.trim()
  if (!override) return homedir()
  if (!existsSync(override)) {
    throw new Error(`OPENCODE_RIG_HOME points at a directory that does not exist: ${override}`)
  }
  return override
}

function globalInstructionsPath() {
  return join(homeDir(), ".config", "opencode", "AGENTS.md")
}

/** A label for a failure that may itself come from an unusable home override. */
function instructionsPathLabel() {
  try {
    return globalInstructionsPath()
  } catch {
    return "GLOBAL instructions"
  }
}

function claudeInstructionsPath() {
  return join(homeDir(), ".claude", "CLAUDE.md")
}

/**
 * File ids can use all 64 bits (NTFS), more than a Number keeps, so two files could compare equal. An id a Number
 * holds keeps that form, so stamps written for it earlier still match.
 */
function fileId(value) {
  return value <= Number.MAX_SAFE_INTEGER ? Number(value) : String(value)
}

/** Stat a path or descriptor with exact file ids, from one call, with the other fields this installer reads. */
function exactStats(read, target, options) {
  const stats = read(target, { ...options, bigint: true })
  if (!stats) return undefined
  return {
    dev: fileId(stats.dev),
    ino: fileId(stats.ino),
    mode: Number(stats.mode),
    nlink: Number(stats.nlink),
    uid: Number(stats.uid),
    gid: Number(stats.gid),
    size: Number(stats.size),
    mtimeNs: stats.mtimeNs,
    ctimeNs: stats.ctimeNs,
    isFile: () => stats.isFile(),
    isDirectory: () => stats.isDirectory(),
    isSymbolicLink: () => stats.isSymbolicLink(),
  }
}

/**
 * Inspect a target within its configured base without following links along the destination path.
 *
 * lstat on the leaf alone is not enough: `mkdir` and `writeFile` follow a symlinked directory,
 * so a link planted above the target lands the privileged write somewhere else.
 */
function assertSafeTarget(path, root = homeDir(), readOnly = false) {
  const base = resolve(root)
  const parent = resolve(dirname(path))
  const rel = relative(base, parent)
  if (rel === ".." || rel.startsWith(`..${sep}`) || isAbsolute(rel)) {
    throw new Error(`target is outside the base directory: ${parent}`)
  }
  let current = parsePath(parent).root
  const chain = relative(current, parent)
  const refusal = readOnly ? "target not inspected" : "refusing to write through it"
  let directory
  for (const part of ["", ...(chain === "" ? [] : chain.split(sep))]) {
    current = join(current, part)
    const stats = exactStats(lstatSync, current, { throwIfNoEntry: false })
    if (!stats) {
      // The rest of the chain does not exist yet and will be created normally.
      return {}
    }
    if (stats.isSymbolicLink()) throw new Error(`${current} is a symlink; ${refusal}`)
    if (!stats.isDirectory()) throw new Error(`${current} is not a directory; ${refusal}`)
    directory = stats
  }
  const stats = exactStats(lstatSync, path, { throwIfNoEntry: false })
  if (stats?.isSymbolicLink()) throw new Error(`${path} is a symlink; ${refusal}`)
  return { stats, directory }
}

/** Capture the current state of a regular or missing file for an exclusive create or atomic rewrite. */
function userFileTarget(path, root, readOnly = false) {
  const base = root ?? homeDir()
  const { stats, directory } = assertSafeTarget(path, base, readOnly)
  if (stats && !stats.isFile()) throw new Error(`${path} is not a regular file`)
  return { path, stats, directory, base }
}

/** Compare file or directory identities without following a link. */
function sameIdentity(before, current) {
  return before.dev === current?.dev && before.ino === current?.ino
}

/** Detect an edit or replacement while the installer was preparing its change. */
function assertFileUnchanged({ path, stats, directory, base }) {
  const { stats: current, directory: currentDirectory } = assertSafeTarget(path, base)
  if (directory && !sameIdentity(directory, currentDirectory)) {
    throw new Error(`${dirname(path)} changed while preparing the update`)
  }
  if (!stats && !current) return currentDirectory
  if (
    !stats ||
    !current?.isFile() ||
    !sameIdentity(stats, current) ||
    current.nlink !== stats.nlink ||
    current.mode !== stats.mode ||
    current.uid !== stats.uid ||
    current.gid !== stats.gid ||
    current.size !== stats.size ||
    current.mtimeNs !== stats.mtimeNs ||
    current.ctimeNs !== stats.ctimeNs
  ) {
    throw new Error(`${path} changed while preparing the update`)
  }
  return currentDirectory
}

/** Record the raw bytes that a later rewrite or removal must still be based on. */
function readUserFile(target) {
  target.bytes = readFileSync(target.path)
  return target.bytes
}

/** Check bytes as well as metadata, since two same-size edits can share a timestamp. */
function assertReadyToMutate(target) {
  assertFileUnchanged(target)
  if (!target.stats) return
  if (!target.bytes?.equals(readFileSync(target.path))) {
    throw new Error(`${target.path} changed while preparing the update`)
  }
  assertFileUnchanged(target)
}

/** Remove the verified file. Node has no portable unlink bound to the checked directory and inode. */
function unlinkUserFile(target) {
  if (target.stats.nlink > 1) throw new Error(`${target.path} has hard links; refusing to remove it`)
  assertReadyToMutate(target)
  unlinkSync(target.path)
}

/**
 * Publish a complete rewrite, or create a missing file without clobbering a new arrival.
 * Replacement preserves mode and POSIX ownership, but Node cannot copy every ACL or extended
 * attribute portably. A path component can still change between validation and a filesystem call.
 */
function writeUserFile(target, text, mode = 0o666) {
  const { path, stats, base } = target
  if (stats?.nlink > 1) throw new Error(`${path} has hard links; an atomic rewrite would separate them`)
  if (!assertFileUnchanged(target)) mkdirSync(dirname(path), { recursive: true })
  const directory = assertFileUnchanged(target)
  if (!directory) throw new Error(`${dirname(path)} disappeared while preparing the update`)
  const pending = join(dirname(path), `.opencode-rig-${randomUUID()}.tmp`)
  const fd = openSync(pending, "wx", stats ? INSTRUCTIONS_MODE : mode)
  let pendingStats
  let renamed = false
  const verifyPending = () => {
    const current = assertSafeTarget(pending, base)
    if (!pendingStats || !sameIdentity(directory, current.directory) || !sameIdentity(pendingStats, current.stats)) {
      throw new Error(`${pending} changed while preparing the update`)
    }
  }
  try {
    try {
      pendingStats = exactStats(fstatSync, fd)
      writeFileSync(fd, typeof text === "function" ? text(pendingStats) : text, "utf8")
      if (stats) {
        if (process.platform !== "win32") {
          if (stats.uid !== pendingStats.uid || stats.gid !== pendingStats.gid) {
            fchownSync(fd, stats.uid, stats.gid)
          }
        }
        fchmodSync(fd, stats.mode & 0o7777)
      }
      fsyncSync(fd)
    } finally {
      // Windows cannot replace a file while certain handles are open.
      closeSync(fd)
    }
    verifyPending()
    assertReadyToMutate({ ...target, directory })
    if (stats) {
      renameSync(pending, path)
      renamed = true
    } else {
      // Unlike rename, linking fails if the destination appeared while we wrote the temp file.
      // File systems without hard links fail here without exposing a partial destination.
      linkSync(pending, path)
    }
  } finally {
    if (!renamed) {
      try {
        verifyPending()
        unlinkSync(pending)
      } catch (error) {
        console.error(`opencode-rig: could not safely clean up ${pending}: ${error.message}`)
      }
    }
  }
}

/** Classify a target path without following a final symlink. */
function targetKind(path) {
  try {
    const stats = lstatSync(path)
    if (stats.isSymbolicLink()) return "symlink"
    return stats.isFile() ? "file" : "other"
  } catch {
    return "missing"
  }
}

function countOccurrences(text, needle) {
  let count = 0
  let index = text.indexOf(needle)
  while (index !== -1) {
    count += 1
    index = text.indexOf(needle, index + needle.length)
  }
  return count
}

/** Locate the single authenticated managed block, if the target carries one. */
function findManagedBlock(text) {
  const begins = countOccurrences(text, BLOCK_BEGIN)
  const ends = countOccurrences(text, BLOCK_END)
  if (begins === 0 && ends === 0) return { state: "absent" }
  if (begins !== 1 || ends !== 1) return { state: "malformed" }
  const match = BLOCK_BEGIN_PATTERN.exec(text)
  if (!match) return { state: "malformed" }
  const bodyStart = match.index + match[0].length
  const endIndex = text.indexOf(BLOCK_END, bodyStart)
  if (endIndex < 0) return { state: "malformed" }
  const body = text.slice(bodyStart, endIndex)
  if (sha256(body.replace(/\r\n/g, "\n")) !== match[1]) return { state: "modified" }
  const [, , created, separator, prefixDigest, adopted, fileStamp, newline] = match
  if (adopted && adopted !== "-" && !adopted.split(",").every((record) => ADOPTION_RECORD.test(record))) {
    return { state: "malformed" }
  }
  const ownership = created === undefined ? undefined : { created, separator, prefixDigest, adopted, fileStamp }
  const afterEnd = endIndex + BLOCK_END.length
  // Both formats write the end marker with the same terminator as the begin marker.
  const terminator = text.startsWith(newline, afterEnd) ? newline : ""
  return {
    state: "present",
    start: match.index,
    end: afterEnd + terminator.length,
    newline,
    ownership,
  }
}

/**
 * A shipped reference file as a managed-block body.
 *
 * The body carries no plugin version and no install path, so a release bump never rewrites the
 * user's file and running setup twice is byte-identical.
 */
function shippedBody(file) {
  const path = join(PACKAGE_ROOT, ...file.split("/"))
  const text = readFileSync(path, "utf8")
    .replace(/\r\n/g, "\n")
    .replace(
      /^[\t ]*<!-- policy-sibling:[^\n]*?-->[\t ]*(?:\n|$)([\t ]*\n)?/gm,
      (_comment, followingBlank, offset, source) =>
        /\n[\t ]*\n$/.test(source.slice(0, offset)) ? "" : (followingBlank ?? ""),
    )
  const body = text.endsWith("\n") ? text : `${text}\n`
  if (body.trim() === "") throw new Error(`${file} is empty: ${path}`)
  if (body.includes(BLOCK_BEGIN) || body.includes(BLOCK_END)) {
    throw new Error(`${file} contains the managed-block markers: ${path}`)
  }
  return body
}

/**
 * The shipped global instructions: the shared delivery principles plus OpenCode's own rules.
 *
 * The delivery principles stay byte-identical across hosts; the commit and worktree rules are
 * appended only in this host's block, so an OpenCode session follows them outside a rig workflow.
 */
function instructionsBody() {
  return GLOBAL_INSTRUCTION_FILES.map((file) => shippedBody(file)).join("\n")
}

/**
 * Read a user-owned text file, or return undefined when writing its text back would change its bytes.
 *
 * Setup and remove rewrite the whole file, so a decode that replaced an invalid sequence (a UTF-16
 * or Latin-1 file) would silently change the user's bytes. A UTF-8 byte order mark survives the
 * round trip and is kept.
 */
function exactText(bytes) {
  const text = bytes.toString("utf8")
  return Buffer.from(text, "utf8").equals(bytes) ? text : undefined
}

/** Keep the body hash compatible with legacy blocks and stamp ownership separately. */
function managedBlock(body, ownership) {
  const { created, separator, prefixDigest, adopted, fileStamp } = ownership
  const record = `created=${created} separator=${separator} prefix=${prefixDigest} adopted=${adopted}`
  return `${BLOCK_BEGIN} sha256=${sha256(body)} ${record}${fileStamp ? ` file=${fileStamp}` : ""} -->\n${body}${BLOCK_END}\n`
}

/** Identify the original file at its installed path using portable Node stat fields. */
function instructionsFileIdentity(path, stats) {
  return stats.ino ? sha256(JSON.stringify([resolve(path), stats.dev, stats.ino])) : undefined
}

/** Stamp a wholly managed file using the unpublished inode and all bytes except the stamp itself. */
function writeCreatedInstructions(target, body, ownership, suffix) {
  writeUserFile(
    target,
    (stats) => {
      const identity = instructionsFileIdentity(target.path, stats)
      const unsigned = managedBlock(body, { ...ownership, fileStamp: undefined }) + suffix
      if (!identity) return unsigned
      return managedBlock(body, { ...ownership, fileStamp: `${identity}:${sha256(unsigned)}` }) + suffix
    },
    INSTRUCTIONS_MODE,
  )
}

/** Distinguish an edited original from a copy and from older unstamped files. */
function instructionsOwnership(target, existing, found) {
  const stamp = found.ownership?.fileStamp
  if (!stamp) return "unverified"
  const [identity, digest] = stamp.split(":")
  if (identity !== instructionsFileIdentity(target.path, target.stats)) return "replaced"
  const stampStart = existing.indexOf(` file=${stamp}`, found.start)
  const unsigned = existing.slice(0, stampStart) + existing.slice(stampStart + stamp.length + " file=".length)
  return sha256(unsigned) === digest ? "owned" : "edited"
}

/**
 * Read the global Claude instructions for adoption.
 *
 * Returns a state instead of following a symlink or reading an unbounded file: a symlink would
 * launder another file's bytes into the OpenCode rules, and an oversized file would be copied
 * into a privileged global write. Callers decide whether the state is a refusal.
 */
function readClaudeInstructions(adopt) {
  const path = claudeInstructionsPath()
  let stats
  try {
    stats = lstatSync(path)
  } catch {
    return { state: "missing", path }
  }
  if (stats.isSymbolicLink()) return { state: "refused", path, reason: "it is a symlink" }
  if (!stats.isFile()) return { state: "refused", path, reason: "it is not a regular file" }
  if (stats.size > MAX_CLAUDE_INSTRUCTIONS_BYTES) {
    return { state: "refused", path, reason: `it is larger than ${MAX_CLAUDE_INSTRUCTIONS_BYTES} bytes` }
  }
  if (!adopt) return { state: "file", path }
  const text = exactText(readFileSync(path))
  if (text === undefined) return { state: "refused", path, reason: "it is not valid UTF-8" }
  if (text.includes(BLOCK_BEGIN) || text.includes(BLOCK_END) || text.includes(ADOPTION_MARK)) {
    return { state: "refused", path, reason: "it contains a managed-block marker" }
  }
  return { state: "file", path, text }
}

/** Restore verified adoption spans and retain any copy whose bytes can no longer be established. */
function removeAdoptions(suffix, adopted) {
  if (adopted === "-") return { suffix, kept: 0 }
  let kept = 0
  const spans = []
  for (const record of adopted.split(",")) {
    const [anchor, length, digest, prefixDigest] = record.split(":")
    let start = Number(anchor)
    let textStart = start
    let textEnd = start + Number(length)
    let end = textEnd
    if (anchor.includes("-")) {
      const framed = anchor.startsWith("line-")
      const opening = `${ADOPTION_MARK}${anchor} -->`
      const closing = `${ADOPTION_MARK}${anchor} end -->`
      start = suffix.indexOf(opening)
      const close = suffix.indexOf(closing)
      const afterMarker = start + opening.length
      const newline = /^\r?\n/.exec(suffix.slice(afterMarker))?.[0]
      textStart = afterMarker + (newline?.length ?? 0)
      textEnd = close
      end = close + closing.length
      if (
        start < 0 ||
        !newline ||
        textEnd < textStart ||
        suffix.lastIndexOf(opening) !== start ||
        suffix.lastIndexOf(closing) !== close
      ) {
        kept += 1
        continue
      }
      // The line-format record owns its framing LFs separately from the exact Claude bytes.
      if (framed) {
        if (anchor.startsWith("line-pad-") && suffix.slice(textStart, textEnd).endsWith(newline)) {
          textEnd -= newline.length
        }
        if (suffix.startsWith(newline, end)) end += newline.length
        const prefix = suffix.slice(0, start)
        if (prefixDigest && prefix.endsWith(newline) && sha256(prefix.slice(0, -newline.length)) === prefixDigest) {
          start -= newline.length
        }
      }
    }
    if (
      textEnd <= suffix.length &&
      textEnd - textStart === Number(length) &&
      sha256(suffix.slice(textStart, textEnd)) === digest
    ) {
      spans.push({ start, end })
    } else {
      kept += 1
      if (textStart > start) spans.push({ start, end: textStart }, { start: textEnd, end })
    }
  }
  let boundary = suffix.length
  for (const { start, end } of spans.sort((left, right) => right.start - left.start)) {
    if (end > boundary) {
      kept += 1
      continue
    }
    suffix = suffix.slice(0, start) + suffix.slice(end)
    boundary = start
  }
  return { suffix, kept }
}

/** Frame each copy on its own Markdown lines without changing the source bytes. */
function adoptClaude(suffix, text, ownership) {
  if (text === "" || suffix.includes(text)) return suffix
  const leading = suffix === "" || /[\r\n]$/.test(suffix) ? "" : "\n"
  const padding = /[\r\n]$/.test(text) ? "" : "\n"
  const anchor = `line-${padding ? "pad-" : ""}${randomUUID().replaceAll("-", "")}`
  const record = `${anchor}:${text.length}:${sha256(text)}${leading ? `:${sha256(suffix)}` : ""}`
  ownership.adopted = ownership.adopted === "-" ? record : `${ownership.adopted},${record}`
  return `${suffix}${leading}${ADOPTION_MARK}${anchor} -->\n${text}${padding}${ADOPTION_MARK}${anchor} end -->\n`
}

/**
 * Write the managed block into the global OpenCode instructions file.
 *
 * Returns the number of problems for the caller's aggregate exit status. Every refusal leaves
 * the user's bytes untouched: OpenCode reads this file instead of `~/.claude/CLAUDE.md`, so a
 * refused write must never silently stop the user's existing global instructions from applying.
 */
function installGlobalInstructions(flags) {
  const path = globalInstructionsPath()
  const checkOnly = flags.has("--check")
  const target = userFileTarget(path, undefined, checkOnly)
  const adopt = flags.has("--adopt-claude-instructions")
  const claude = adopt || !target.stats ? readClaudeInstructions(adopt || checkOnly) : { state: "missing" }

  if (adopt && claude.state === "refused") {
    console.log(`GLOBAL   ${path}: conflict: ${claude.path} cannot be adopted because ${claude.reason}`)
    console.log(checkOnly ? "         fix the Claude source before attempting adoption" : "         refusing to write")
    return 1
  }

  const adoptedText = claude.text ?? ""

  if (!target.stats) {
    if (claude.state !== "missing" && !adopt) {
      const detail = `${claude.path} exists and OpenCode reads this file instead of it`
      if (checkOnly) {
        console.log(`GLOBAL   ${path}: conflict: ${detail}`)
        const command = setupCommand(new Set([...flags, "--adopt-claude-instructions"]))
        if (claude.state === "refused") console.log(`         fix the Claude source first: ${claude.reason}`)
        console.log(`         to copy the Claude instructions, run: ${command}`)
        return 1
      }
      // A decision only the user can make. Report it loudly and let the rest of the install
      // finish, so a routine sync is not red for a choice this step cannot take on their behalf.
      console.log(`WARN     ${path}: skipped, ${detail}`)
      console.log(
        "         creating it would stop your global Claude instructions from applying; run `opencode-rig setup --adopt-claude-instructions` to copy them in",
      )
      console.log(
        "         the block's commit attribution rule is skipped too, with its worktree rule: ad-hoc commits get no OpenCode trailer until the block is installed",
      )
      return 0
    }
    if (checkOnly) {
      console.log(`GLOBAL   ${path}: absent (run ${setupCommand(flags)})`)
      return 1
    }
    const ownership = { created: "yes", separator: "none", prefixDigest: "-", adopted: "-" }
    const suffix = adoptClaude("", adoptedText, ownership)
    writeCreatedInstructions(target, instructionsBody(), ownership, suffix)
    console.log(`GLOBAL   ${path}: created${adoptedText === "" ? "" : " and adopted the global Claude instructions"}`)
    return 0
  }

  const existing = exactText(readUserFile(target))
  if (existing === undefined) {
    const refusal = checkOnly ? "" : "; refusing to write"
    console.log(`GLOBAL   ${path}: conflict: the file is not valid UTF-8${refusal}`)
    console.log(`         convert the file to UTF-8 before running ${setupCommand(flags)}`)
    return 1
  }
  const found = findManagedBlock(existing)
  if (found.state === "malformed" || found.state === "modified") {
    const reason =
      found.state === "modified" ? "the managed block was edited by hand" : "the managed markers are malformed"
    console.log(`GLOBAL   ${path}: conflict: ${reason}${checkOnly ? "" : "; refusing to write"}`)
    if (checkOnly) {
      console.log(
        `         save your edits, then restore or remove the managed block before running ${setupCommand(flags)}`,
      )
    }
    return 1
  }

  if (found.state === "absent") {
    if (checkOnly) {
      console.log(`GLOBAL   ${path}: absent (run ${setupCommand(flags)} to append the global instructions block)`)
      return 1
    }
    // Keep an existing lone CR distinct from the newline setup inserts after it.
    const separator = existing === "" ? "none" : existing.endsWith("\r") ? "crlf" : "lf"
    const prefixDigest = existing === "" ? "-" : sha256(existing.replace(/\r\n/g, "\n"))
    const ownership = { created: "no", separator, prefixDigest, adopted: "-" }
    const suffix = adoptClaude("", adoptedText, ownership)
    const updated = existing + SEPARATORS[separator] + managedBlock(instructionsBody(), ownership) + suffix
    writeUserFile(target, updated)
    console.log(
      `GLOBAL   ${path}: appended the global instructions block${adopt ? " and the global Claude instructions" : ""}`,
    )
    return 0
  }

  // Upgrading a legacy block establishes no ownership over its existing surroundings.
  const ownership = found.ownership ?? { created: "no", separator: "none", prefixDigest: "-", adopted: "-" }
  const suffix = adoptClaude(existing.slice(found.end), adoptedText, ownership)
  const body = instructionsBody()
  const replacement = managedBlock(body, ownership).replace(/\n/g, found.newline)
  const updated = existing.slice(0, found.start) + replacement + suffix
  if (updated === existing) {
    console.log(`GLOBAL   ${path}: global instructions block current`)
    return 0
  }
  if (checkOnly) {
    console.log(`GLOBAL   ${path}: stale global instructions block (run ${setupCommand(flags)})`)
    return 1
  }
  // Many editors save by rename, so a changed file identity never blocks an update.
  if (instructionsOwnership(target, existing, found) === "owned") {
    writeCreatedInstructions(target, body, ownership, suffix)
  } else {
    // A rewrite of edited or replaced bytes must not renew whole-file deletion authority.
    const block = managedBlock(body, { ...ownership, fileStamp: undefined }).replace(/\n/g, found.newline)
    writeUserFile(target, existing.slice(0, found.start) + block + suffix)
  }
  console.log(`GLOBAL   ${path}: updated the global instructions block`)
  return 0
}

/** Strip the managed block, restoring the user's bytes and deleting a file setup created. */
function removeGlobalInstructions() {
  const path = globalInstructionsPath()
  let target
  try {
    target = userFileTarget(path)
  } catch (error) {
    console.log(`GLOBAL   ${path}: left untouched (${error.message})`)
    return
  }
  if (!target.stats) {
    console.log(`GLOBAL   ${path}: no managed block`)
    return
  }
  const existing = exactText(readUserFile(target))
  if (existing === undefined) {
    console.log(`GLOBAL   ${path}: left untouched (not valid UTF-8; rewriting it would change its bytes)`)
    return
  }
  const found = findManagedBlock(existing)
  if (found.state === "absent") {
    console.log(`GLOBAL   ${path}: no managed block`)
    return
  }
  if (found.state === "malformed" || found.state === "modified") {
    console.log(`GLOBAL   ${path}: left untouched (the managed block was edited by hand)`)
    return
  }
  let prefix = existing.slice(0, found.start)
  let suffix = existing.slice(found.end)
  const ownership = found.ownership
  const original = instructionsOwnership(target, existing, found)
  if (ownership) {
    // Confirm the prefix before claiming its boundary, including after an editor converts to CRLF.
    const breaks =
      ownership.separator === "lf" && found.newline === "\r\n" ? ["\r\n", "\n"] : [SEPARATORS[ownership.separator]]
    for (const separator of breaks) {
      if (!separator || !prefix.endsWith(separator)) continue
      const original = prefix.slice(0, -separator.length)
      if (sha256(original.replace(/\r\n/g, "\n")) !== ownership.prefixDigest) continue
      prefix = original
      break
    }
    const adoption = removeAdoptions(suffix, ownership.adopted)
    suffix = adoption.suffix
    if (adoption.kept > 0) {
      console.log(
        `GLOBAL   ${path}: kept ${adoption.kept} adoption(s) whose original bytes or location could not be verified`,
      )
    }
  }
  const updated = `${prefix}${suffix}`
  if ((ownership?.created === "yes" || ownership?.fileStamp) && updated === "") {
    if (original !== "owned") {
      console.log(`GLOBAL   ${path}: left untouched (original file identity and exact bytes could not be verified)`)
      return
    }
    unlinkUserFile(target)
    console.log(`GLOBAL   ${path}: removed the file setup created`)
    return
  }
  writeUserFile(target, updated)
  console.log(`GLOBAL   ${path}: removed the global instructions block`)
}

/** True when an executable with this name resolves on PATH. */
function commandExists(name) {
  const extensions = process.platform === "win32" ? (process.env.PATHEXT ?? ".EXE;.CMD;.BAT;.COM").split(";") : [""]
  for (const directory of (process.env.PATH ?? "").split(delimiter)) {
    if (!directory) continue
    for (const extension of extensions) {
      if (existsSync(join(directory, `${name}${extension}`))) return true
      if (existsSync(join(directory, `${name}${extension.toLowerCase()}`))) return true
    }
  }
  return false
}

/** Resolve the project the host discovers without accepting Git environment redirects. */
function projectRoot() {
  const env = { ...process.env }
  for (const key of Object.keys(env)) {
    if (key.startsWith("GIT_")) delete env[key]
  }
  const result = spawnSync("git", ["rev-parse", "--show-toplevel"], { encoding: "utf8", env })
  return result.status === 0 && result.stdout.trim() ? result.stdout.trim() : process.cwd()
}

function targetDir(flags) {
  if (flags.has("--project")) return join(projectRoot(), ".opencode", "agents")
  return join(configRoot(), "agents")
}

function sha256(value) {
  return createHash("sha256").update(value).digest("hex")
}

function loadAgentSpecs() {
  const manifest = JSON.parse(readFileSync(join(RESOURCES, "agents.json"), "utf8"))
  if (manifest.schema !== 1) throw new Error(`agents.json: unsupported schema ${String(manifest.schema)}`)
  const specs = []
  for (const [name, config] of Object.entries(manifest.agents)) {
    const bodyPath = join(RESOURCES, "roles", `${name}.md`)
    if (!existsSync(bodyPath)) throw new Error(`missing role card: ${bodyPath}`)
    specs.push({ name, config, body: readFileSync(bodyPath, "utf8").trim() })
  }
  return specs
}

/**
 * Render an agent frontmatter block.
 *
 * The agent's own rules come first, then the shipped ruleset in its shipped order.
 * The host resolves the last matching rule and appends agent rules after the global
 * ones, so the shared rules have to land after the agent's own `shell: *` catch-all
 * to take effect; anything the ruleset does not name still asks. The shipped order is
 * kept so the `--output` asks stay after the read-only allows they override.
 */
function frontmatter(config, sharedRules) {
  const lines = ["---", `description: ${quote(config.description)}`, `mode: ${config.mode}`]
  if (config.steps !== undefined) lines.push(`steps: ${config.steps}`)
  lines.push("permissions:")
  for (const permission of config.permissions ?? []) {
    lines.push(`  - action: ${permission.action}`)
    lines.push(`    resource: ${quote(permission.resource)}`)
    lines.push(`    effect: ${permission.effect}`)
  }
  for (const rule of sharedRules) {
    lines.push(`  - action: ${rule.action}`)
    lines.push(`    resource: ${quote(rule.resource)}`)
    lines.push(`    effect: ${rule.effect}`)
  }
  lines.push("---")
  return lines.join("\n")
}

function quote(value) {
  const text = String(value)
  return /^[A-Za-z0-9][A-Za-z0-9 ._/-]*$/.test(text) ? text : JSON.stringify(text)
}

/** Bind the card's path, version and file identity inside the existing body digest. */
function roleBinding(path, version, stats) {
  const identity = JSON.stringify([resolve(path), version, stats.dev, stats.ino])
  return `<!-- opencode-rig installed at sha256:${sha256(identity)} -->`
}

/** Render the original stamp syntax so existing doctor readers can still check the body. */
function renderAgent(spec, sharedRules, path, stats) {
  const header = frontmatter(spec.config, sharedRules)
  const body = `${roleBinding(path, VERSION, stats)}\n\n${spec.body}\n`
  const withoutStamp = `${header}\n${body}`
  const digest = sha256(withoutStamp)
  const stamped = `${header}\n<!-- opencode-rig: v${VERSION} sha256:${digest} -->\n${body}`
  return { content: stamped, digest }
}

function readStamp(content) {
  for (const line of content.split("\n")) {
    const match = STAMP.exec(line.trim())
    if (match) return { version: match[1], digest: match[2] }
  }
  return undefined
}

/** Exclude the ownership stamp from the body digest, keeping any later stamp-like lines. */
function stripStamp(content) {
  const lines = content.split("\n")
  const index = lines.findIndex((line) => STAMP.test(line.trim()))
  if (index === -1) return content
  lines.splice(index, 1)
  return lines.join("\n")
}

/** Decide whether the card's exact bytes, stamp and destination establish install ownership. */
function roleRemovalReason({ path, stats }, content, stamp) {
  if (content === undefined) return "not valid UTF-8"
  if (!stamp) return "no opencode-rig stamp"
  if (sha256(stripStamp(content)) !== stamp.digest) return "edited after install"
  const exactStamp = `<!-- opencode-rig: v${stamp.version} sha256:${stamp.digest} -->`
  if (!stats.ino || !content.includes(`\n${exactStamp}\n${roleBinding(path, stamp.version, stats)}\n`)) {
    return "original stamp and installed file identity could not be verified"
  }
  return undefined
}

/** Preserve the selection from the check when suggesting a repair. */
function setupCommand(flags) {
  const scope = ["--project", "--global", "--agents-only", "--adopt-claude-instructions"]
  return ["opencode-rig setup", ...scope.filter((flag) => flags.has(flag))].join(" ")
}

function install(flags) {
  const dir = targetDir(flags)
  const base = flags.has("--project") ? projectRoot() : configRoot()
  const checkOnly = flags.has("--check")
  assertSafeTarget(dir, base, checkOnly)
  const specs = loadAgentSpecs()
  // One ruleset drives both the merged configuration and the rules every agent carries.
  const shipped = loadPermissions()
  const upgrade = flags.has("--upgrade")
  const force = flags.has("--force")
  const agentsOnly = flags.has("--agents-only")
  // A check never deletes: reviewing the install must not change it.
  const pruneExtra = flags.has("--prune-extra") && !checkOnly
  let problems = 0
  let changed = 0
  let pruned = 0
  let canRepairCards = false

  console.log(`opencode-rig ${VERSION}`)
  console.log(`target: ${dir}`)
  console.log(`mode: ${checkOnly ? "check" : upgrade ? "upgrade" : "init"}`)

  for (const spec of specs) {
    const path = join(dir, `${spec.name}.md`)
    let target
    try {
      target = userFileTarget(path, base, checkOnly)
    } catch (error) {
      problems += 1
      console.log(`CONFLICT ${spec.name}: ${error.message}`)
      continue
    }
    const render = (stats) => renderAgent(spec, shipped, path, stats)
    const publish = (stats) => render(stats).content

    if (!target.stats) {
      if (checkOnly) {
        problems += 1
        canRepairCards = true
        console.log(`MISSING  ${spec.name}`)
        continue
      }
      writeUserFile(target, publish)
      changed += 1
      console.log(`INSTALL  ${spec.name}`)
      continue
    }

    const current = readUserFile(target).toString("utf8")
    const stamp = readStamp(current)
    if (!stamp) {
      console.log(`CONFLICT ${spec.name}: file exists without an opencode-rig stamp`)
      if (checkOnly) {
        problems += 1
        console.log(`         move the custom card aside before running ${setupCommand(flags)}`)
      } else if (force) {
        writeUserFile(target, publish)
        changed += 1
        console.log("         overwritten with --force")
      } else {
        problems += 1
        console.log("         left untouched; pass --force to replace it")
      }
      continue
    }

    const rendered = render(target.stats)
    const digest = sha256(stripStamp(current))
    // The stamp records the body digest captured at install time, so a mismatch against it is a
    // local edit. Comparing against the package instead reported every shipped card revision as
    // a user edit, which failed a routine sync; a package-only change is safe to apply.
    const userEdited = digest !== stamp.digest
    const packageMoved = rendered.digest !== stamp.digest

    if (!userEdited && current === rendered.content) {
      console.log(`OK       ${spec.name}`)
      continue
    }

    if (userEdited && (checkOnly || (!upgrade && !force))) {
      problems += 1
      console.log(`CONFLICT ${spec.name}: stamped file was edited after install`)
      console.log(
        checkOnly
          ? `         save your edits elsewhere, then run ${setupCommand(flags)} --upgrade to restore the packaged card`
          : "         pass --upgrade to restore the packaged role card, or edit the package instead",
      )
      continue
    }

    console.log(
      `STALE    ${spec.name}: stamped v${stamp.version}${packageMoved ? ", content differs from this package" : ""}`,
    )
    if (checkOnly) {
      problems += 1
      canRepairCards = true
      continue
    }
    writeUserFile(target, publish)
    changed += 1
    console.log(`         updated to v${VERSION}`)
  }

  const extra = existsSync(dir)
    ? readdirSync(dir)
        .filter((file) => file.endsWith(".md"))
        .filter((file) => targetKind(join(dir, file)) === "file")
        .filter((file) => !specs.some((spec) => `${spec.name}.md` === file))
    : []
  for (const file of extra) {
    const path = join(dir, file)
    try {
      const target = userFileTarget(path, base, checkOnly)
      if (!target.stats) continue
      const content = exactText(readUserFile(target))
      const stamp = content === undefined ? undefined : readStamp(content)
      if (!stamp) continue
      if (!pruneExtra) {
        console.log(`EXTRA    ${file}: stamped by opencode-rig but not in this package (remove manually)`)
        continue
      }
      const reason = roleRemovalReason(target, content, stamp)
      if (reason) {
        console.log(`KEEP     ${file}: ${reason}, left in place`)
        continue
      }
      unlinkUserFile(target)
    } catch (error) {
      problems += 1
      console.log(`KEEP     ${file}: ${error.message}`)
      continue
    }
    pruned += 1
    console.log(`PRUNE    ${file}: no longer in this package, removed`)
  }

  // The approval rules ship inside the package so they can be reviewed before install;
  // merging them here is what makes them take effect without hand-editing a config file.
  // Reported separately from the agent counts above, which describe role cards only.
  // `check` only reports the permission state: a user who read the guide and declined the
  // merge has not broken anything, so the report never becomes a failure of its own.
  // `--agents-only` stops before this stage so `make sync-opencode` can install agents and
  // leave the configuration and global instructions to the stage that owns their refusals.
  if (!agentsOnly) {
    const configPath = configTarget(flags)
    try {
      const target = userFileTarget(configPath, base, checkOnly)
      if (!target.stats) {
        if (checkOnly) {
          console.log(`PERMS    ${configPath}: not merged (run ${setupCommand(flags)})`)
        } else {
          const initial = `${JSON.stringify({ $schema: "https://opencode.ai/config.json", permissions: shipped }, null, 2)}\n`
          writeUserFile(target, initial)
          console.log(`PERMS    created ${configPath} with ${shipped.length} rule(s)`)
          reportRules(shipped)
        }
      } else {
        const existing = exactText(readUserFile(target))
        if (existing === undefined) throw new Error("configuration is not valid UTF-8")
        const result = mergePermissions(existing, shipped)
        if (result.state === "legacy") {
          console.log(`PERMS    ${configPath}: uses the deprecated 'permission' key, left untouched`)
          console.log("         merge manually with: opencode-rig print-config")
        } else if (result.state === "present") {
          console.log(`PERMS    ${configPath}: shipped rules already present`)
        } else if (checkOnly) {
          console.log(`PERMS    ${configPath}: ${result.added} shipped rule(s) missing (run ${setupCommand(flags)})`)
        } else {
          writeUserFile(target, result.text)
          console.log(`PERMS    merged ${result.added} rule(s) into ${configPath}`)
          reportRules(result.rules)
        }
      }
    } catch (error) {
      problems += 1
      console.log(`CONFIG   ${configPath}: ${error.message}`)
    }
  }

  // The managed block is global-only: `--project` must neither write it nor require it.
  if (!agentsOnly && !flags.has("--project")) {
    try {
      problems += installGlobalInstructions(flags)
    } catch (error) {
      problems += 1
      console.log(`GLOBAL   ${instructionsPathLabel()}: ${error.message}`)
    }
  }

  if (checkOnly && problems > 0) {
    console.log(`\n${problems} problem(s).`)
    if (canRepairCards) console.log(`For missing or stale role cards, run: ${setupCommand(flags)}`)
    return 1
  }
  if (!checkOnly) {
    const prunedNote = pruned > 0 ? `, ${pruned} removed` : ""
    console.log(`\n${changed} file(s) written${prunedNote}, ${problems} problem(s).`)
  }
  return problems > 0 ? 1 : 0
}

/** Remove verified cards independently, so an unavailable entry does not strand later cards. */
function remove(flags) {
  const dir = targetDir(flags)
  const base = flags.has("--project") ? projectRoot() : configRoot()
  assertSafeTarget(dir, base)
  let removed = 0
  let skipped = 0
  let problems = 0
  if (existsSync(dir)) {
    for (const file of readdirSync(dir).filter((entry) => entry.endsWith(".md"))) {
      try {
        const path = join(dir, file)
        const target = userFileTarget(path, base)
        if (!target.stats) continue
        const content = exactText(readUserFile(target))
        const stamp = content === undefined ? undefined : readStamp(content)
        const reason = roleRemovalReason(target, content, stamp)
        if (reason) {
          skipped += 1
          console.log(`kept     ${file} (${reason})`)
          continue
        }
        unlinkUserFile(target)
      } catch (error) {
        skipped += 1
        problems += 1
        console.log(`kept     ${file} (${error.message})`)
        continue
      }
      removed += 1
      console.log(`removed  ${file}`)
    }
  } else {
    console.log(`opencode-rig: no agent files to remove (${dir} does not exist)`)
  }
  console.log(`\n${removed} removed, ${skipped} kept.`)
  // The managed block lives outside the agents directory, so an absent directory never strands it.
  if (!flags.has("--project")) removeGlobalInstructions()
  return problems > 0 ? 1 : 0
}

const MAX_SKILL_LINES = 160
const MAX_ROLE_LINES = 80
const DUPLICATE_MIN_LENGTH = 60
const MAX_REPORTED_DUPLICATES = 3

function rosterDiff(expected, actual) {
  const left = [...new Set(expected)].sort()
  const right = [...new Set(actual)].sort()
  const missing = left.filter((name) => !right.includes(name))
  const extra = right.filter((name) => !left.includes(name))
  if (missing.length === 0 && extra.length === 0) return undefined
  return [
    missing.length > 0 ? `missing ${missing.join(", ")}` : "",
    extra.length > 0 ? `unlisted ${extra.join(", ")}` : "",
  ]
    .filter(Boolean)
    .join("; ")
}

function assetReport() {
  const rig = JSON.parse(readFileSync(join(PACKAGE_ROOT, "rig.json"), "utf8"))
  const failures = []
  const warnings = []
  const skillsDir = join(RESOURCES, "skills")
  const rolesDir = join(RESOURCES, "roles")
  const skills = readdirSync(skillsDir, { withFileTypes: true })
    .filter((entry) => entry.isDirectory())
    .map((entry) => entry.name)
    .sort()
  const roles = readdirSync(rolesDir)
    .filter((file) => file.endsWith(".md"))
    .map((file) => file.slice(0, -3))
    .sort()
  const agents = Object.keys(JSON.parse(readFileSync(join(RESOURCES, "agents.json"), "utf8")).agents).sort()

  const compare = (label, expected, actual) => {
    const diff = rosterDiff(expected, actual)
    if (diff) failures.push(`assets: ${label} do not match shipped files (${diff})`)
  }
  compare("skills", rig.skills, skills)
  compare("agents", rig.agents, agents)
  const roleDiff = rosterDiff(agents, roles)
  if (roleDiff) failures.push(`assets: role files do not match agents.json (${roleDiff})`)

  const prose = new Map()
  for (const skill of skills) {
    const path = join(skillsDir, skill, "SKILL.md")
    if (!existsSync(path)) {
      failures.push(`assets: ${skill}/SKILL.md is missing`)
      continue
    }
    const text = readFileSync(path, "utf8")
    const frontmatter = /^---\r?\n([\s\S]*?)\r?\n---/.exec(text)?.[1]
    if (!frontmatter) {
      failures.push(`assets: ${skill}/SKILL.md has no frontmatter`)
    } else {
      const name = /^name: (.+)$/m.exec(frontmatter)?.[1]?.trim()
      if (!name) failures.push(`assets: ${skill}/SKILL.md has no frontmatter name`)
      if (!/^description: .+/m.test(frontmatter)) failures.push(`assets: ${skill}/SKILL.md has no description`)
      if (name && !new RegExp(`^# ${name}$`, "m").test(text)) {
        failures.push(`assets: ${skill}/SKILL.md heading does not match '${name}'`)
      }
    }
    for (const match of text.matchAll(/\]\((\.[^)#]+)\)/g)) {
      const target = match[1]
      if (target && !existsSync(join(skillsDir, skill, target))) {
        failures.push(`assets: ${skill}/SKILL.md references missing ${target}`)
      }
    }
    const lineCount = text.split("\n").length
    if (lineCount > MAX_SKILL_LINES) {
      warnings.push(`assets: ${skill}/SKILL.md has ${lineCount} lines (soft limit ${MAX_SKILL_LINES})`)
    }
    for (const line of text.split("\n")) {
      const key = line.trim()
      if (key.length < DUPLICATE_MIN_LENGTH || /^[>#|`]/.test(key)) continue
      const cards = prose.get(key) ?? []
      if (!cards.includes(skill)) cards.push(skill)
      prose.set(key, cards)
    }
  }

  for (const role of roles) {
    const text = readFileSync(join(rolesDir, `${role}.md`), "utf8")
    if (!text.trim()) failures.push(`assets: roles/${role}.md is empty`)
    const lineCount = text.split("\n").length
    if (lineCount > MAX_ROLE_LINES) {
      warnings.push(`assets: roles/${role}.md has ${lineCount} lines (soft limit ${MAX_ROLE_LINES})`)
    }
  }

  const duplicates = [...prose.entries()].filter(([, cards]) => cards.length > 1)
  for (const [line, cards] of duplicates.slice(0, MAX_REPORTED_DUPLICATES)) {
    const excerpt = line.length > 80 ? `${line.slice(0, 80)}…` : line
    warnings.push(`assets: repeated prose in ${cards.join(", ")}: "${excerpt}"`)
  }
  if (duplicates.length > MAX_REPORTED_DUPLICATES) {
    warnings.push(`assets: ${duplicates.length - MAX_REPORTED_DUPLICATES} more repeated prose line(s)`)
  }

  return {
    failures,
    warnings,
    summary: `assets: ${skills.length} skills, ${roles.length} role agents, ${duplicates.length} repeated prose line(s)`,
  }
}

function doctor(flags) {
  const dir = targetDir(flags)
  const base = flags.has("--project") ? projectRoot() : configRoot()
  assertSafeTarget(dir, base, true)
  const specs = loadAgentSpecs()
  const lines = []
  let ok = true
  const pass = (text) => lines.push(`PASS  ${text}`)
  const fail = (text) => {
    ok = false
    lines.push(`FAIL  ${text}`)
  }

  lines.push(`opencode-rig ${VERSION}`)
  lines.push("INFO  install checks only; use rig_doctor for full project and runtime health")
  lines.push("INFO  --assets checks shipped files only; rig_doctor also checks the runtime skill manifest")
  lines.push(`node ${process.version}`)
  lines.push(`package ${PACKAGE_ROOT}`)
  if (commandExists("rtk")) {
    lines.push("RTK   ok: rtk is on PATH (optional); rig workflows run every command raw")
  } else {
    lines.push("RTK   warn: rtk is not on PATH (optional); rig workflows do not use it")
  }
  if (existsSync(join(RESOURCES, "agents.json"))) pass("shipped resources present")
  else fail("shipped resources are missing; reinstall the package")

  if (!existsSync(dir)) fail(`agents: ${dir} does not exist (run opencode-rig setup)`)
  else {
    for (const spec of specs) {
      const path = join(dir, `${spec.name}.md`)
      assertSafeTarget(path, base, true)
      if (!existsSync(path)) {
        fail(`agents: ${spec.name} is missing`)
        continue
      }
      const content = readFileSync(path, "utf8")
      const stamp = readStamp(content)
      if (!stamp) fail(`agents: ${spec.name} has no opencode-rig stamp`)
      else if (stamp.version !== VERSION) fail(`agents: ${spec.name} is v${stamp.version}, expected v${VERSION}`)
      else if (sha256(stripStamp(content)) !== stamp.digest) fail(`agents: ${spec.name} has local edits`)
      else pass(`agents: ${spec.name} v${stamp.version}`)
    }
  }

  if (flags.has("--assets")) {
    const assets = assetReport()
    if (assets.failures.length === 0) pass(assets.summary)
    else fail(assets.summary)
    for (const failure of assets.failures) fail(failure)
    for (const warning of assets.warnings) lines.push(`WARN  ${warning}`)
  }

  const configPath = join(configRoot(), "opencode.jsonc")
  const configJson = join(configRoot(), "opencode.json")
  if (existsSync(configPath) || existsSync(configJson)) pass("global OpenCode config exists")
  else lines.push("INFO  no global opencode.json(c); add the plugin with: opencode plugin add " + NAME)

  const root = projectRoot()
  const artifacts = configuredArtifacts(root)
  const artifactPath = relative(root, resolve(root, artifacts)).split(sep).join("/") + "/"
  const ignored = spawnSync(
    "git",
    ["-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", "check-ignore", "-q", "--", artifactPath],
    {
      cwd: root,
      encoding: "utf8",
      timeout: 5000,
      env: Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.toUpperCase().startsWith("GIT_"))),
    },
  )
  if (ignored.status === 0) pass(`artifact root is gitignored: ${artifactPath}`)
  else lines.push(`WARN  add '${artifactPath}' to .gitignore`)

  console.log([ok ? "opencode-rig doctor: healthy" : "opencode-rig doctor: problems found", ...lines].join("\n"))
  return ok ? 0 : 1
}

/** Read the artifact option from global configuration, then project overrides. */
function configuredArtifacts(root) {
  let artifacts = ".opencode-rig"
  for (const directory of [configRoot(), root]) {
    const path = ["opencode.jsonc", "opencode.json"].map((name) => join(directory, name)).find(existsSync)
    if (!path) continue
    const errors = []
    const config = jsonc().parse(readFileSync(path, "utf8").replace(/^\uFEFF/, ""), errors, {
      allowTrailingComma: true,
      disallowComments: false,
    })
    if (errors.length) throw new Error(`invalid OpenCode configuration: ${path}`)
    for (const plugin of config?.plugins ?? []) {
      if (
        typeof plugin?.package === "string" &&
        /^opencode-rig(?:@|$)/.test(plugin.package) &&
        plugin.options?.artifacts !== undefined
      ) {
        if (typeof plugin.options.artifacts !== "string" || !plugin.options.artifacts.trim())
          throw new Error("artifacts must be a non-empty string")
        artifacts = plugin.options.artifacts
      }
    }
  }
  const rel = relative(root, resolve(root, artifacts))
  if (rel === ".." || rel.startsWith(`..${sep}`) || isAbsolute(rel))
    throw new Error("artifacts must stay inside the project")
  return artifacts
}

/** Read the shipped ruleset: the single source for `print-config` and the `init` merge. */
function loadPermissions() {
  const manifest = JSON.parse(readFileSync(join(RESOURCES, "permissions.json"), "utf8"))
  if (manifest.schema !== 1) throw new Error(`permissions.json: unsupported schema ${String(manifest.schema)}`)
  if (!Array.isArray(manifest.permissions)) throw new Error("permissions.json: permissions must be an array")
  for (const rule of manifest.permissions) {
    if (typeof rule?.action !== "string" || typeof rule?.resource !== "string" || typeof rule?.effect !== "string") {
      throw new Error("permissions.json: every rule needs string action, resource, and effect")
    }
    if (!["allow", "ask", "deny"].includes(rule.effect)) {
      throw new Error(`permissions.json: unknown effect ${JSON.stringify(rule.effect)}`)
    }
  }
  return manifest.permissions
}

/** A rule is identified by its action and resource so a user-chosen effect is never replaced. */
function ruleKey(rule) {
  return `${rule.action} ${rule.resource}`
}

/** The shipped recovery allows, which the `git rebase` family rule would otherwise shadow. */
const RECOVERY_RESOURCES = ["git rebase --abort", "git rebase --continue", "git rebase --skip", "git rebase --quit"]

/**
 * True when a rule governs the whole `git rebase` family.
 *
 * The command prefix decides, so `git rebase`, `git rebase*`, `git rebase --abort`, and
 * `git rebase -i` all belong to the family; a trailing wildcard on that prefix does not
 * change it, and a different command such as `git push` does not belong to it.
 */
function governsRebaseFamily(rule) {
  const prefix = rule.resource.trim().split(/\s+/).slice(0, 2).join(" ").replace(/\*+$/, "")
  return prefix === "git rebase"
}

/**
 * Insert the shipped rules into a JSONC configuration without disturbing what is already there.
 *
 * Shipped rules go first: OpenCode resolves the last matching rule, so any rule the user wrote
 * keeps the final say. Only rules whose action and resource are absent are added, which keeps the
 * merge idempotent and leaves a user's stricter effect untouched.
 */
function mergePermissions(text, shipped) {
  const errors = []
  const bomLength = text.startsWith("\uFEFF") ? 1 : 0
  const root = jsonc().parseTree(text.slice(bomLength), errors, { allowTrailingComma: true, disallowComments: false })
  if (errors.length > 0) throw new Error(`configuration has ${errors.length} JSONC error(s); fix them before merging`)
  if (root?.type !== "object") throw new Error("configuration must be a JSON object")
  // The deprecated singular key and the ordered list cannot both be honored without guessing precedence.
  const properties = root.children
  if (properties.some((property) => property.children[0].value === "permission")) {
    return { text, state: "legacy", added: 0 }
  }
  // Match JSONC's last-value semantics when the user has repeated the key.
  const permissions = properties.findLast((property) => property.children[0].value === "permissions")?.children[1]
  if (permissions && permissions.type !== "array") {
    throw new Error("configuration: 'permissions' must be an array of rules")
  }
  const existing = permissions ? jsonc().getNodeValue(permissions) : []
  const present = new Set(existing.map(ruleKey))
  // A rule the user wrote for the `git rebase` family governs that family, and it is matched by
  // the blanket `git rebase*` rule too. Adding the shipped recovery allows in front of it would
  // only shadow them, so they are left out and the user's rule decides.
  const userGovernsRebase = existing.some(governsRebaseFamily)
  const missing = shipped.filter((rule) => {
    if (present.has(ruleKey(rule))) return false
    if (userGovernsRebase && RECOVERY_RESOURCES.includes(rule.resource)) return false
    return true
  })
  if (missing.length === 0) return { text, state: "present", added: 0, rules: [] }

  // Insert immediately after the opening token so comments stay with their original entries.
  const container = permissions ?? root
  const offset = bomLength + container.offset + 1
  const suffix = text.slice(offset)
  const newline = /\r\n|\n|\r/.exec(text)?.[0] ?? "\n"
  const entries = missing.map((rule) => `    ${JSON.stringify(rule)}`).join(`,${newline}`)
  const insertion = permissions ? entries : `  "permissions": [${newline}${entries}${newline}  ]`
  const hasEntries = container.children.length > 0
  const indent = (permissions ? "  " : "") + (hasEntries ? "  " : "")
  const separator = /^[ \t]*[\r\n]/.test(suffix) ? "" : newline + indent
  const merged = text.slice(0, offset) + newline + insertion + (hasEntries ? "," : "") + separator + suffix
  return { text: merged, state: "merged", added: missing.length, rules: missing }
}

/**
 * The configuration file `init` merges into: global by default, project with `--project`.
 *
 * A file the user already keeps always wins over the name this package would create, so the
 * merge lands in the configuration the host is already reading. Only when neither name exists
 * is a new file created, and then it is the `opencode.jsonc` the host's own writer prefers.
 */
function configTarget(flags) {
  const base = flags.has("--project") ? projectRoot() : configRoot()
  const jsonc = join(base, "opencode.jsonc")
  const json = join(base, "opencode.json")
  if (lstatSync(jsonc, { throwIfNoEntry: false })) return jsonc
  if (lstatSync(json, { throwIfNoEntry: false })) return json
  return jsonc
}

/**
 * Print the rules that were written. A merge into someone's configuration is never
 * silent: the rules are listed and the guide that explains them is pointed at.
 */
function reportRules(rules) {
  console.log(`         applied ${rules.length} rule(s):`)
  for (const rule of rules) {
    console.log(`           ${rule.effect.padEnd(5)} ${rule.action} ${rule.resource}`)
  }
  console.log(`         review and rationale: ${join(RESOURCES, "permissions-guide.md")}`)
}

function printConfig() {
  const snippet = {
    plugins: [{ package: NAME, options: { guardrails: "standard" } }],
    permissions: loadPermissions(),
  }
  console.log(JSON.stringify(snippet, null, 2))
  console.log(
    "\n// Merge into opencode.jsonc. Plain local commits are governed by the guardrail hook:\n" +
      "// with no grant it escalates to ask, and a recorded grant leaves your configured effect alone.\n" +
      "// `opencode-rig init` writes the same rules for you; this is the manual form.",
  )
  return 0
}

function main(argv) {
  let parsed
  try {
    parsed = parseArgs(argv)
  } catch (error) {
    console.error(`opencode-rig: ${error.message}`)
    console.error(HELP)
    return 2
  }
  const { command, flags } = parsed
  if (flags.has("--help") || command === "help" || command === "") {
    console.log(HELP)
    return 0
  }
  try {
    if (command === "version") {
      console.log(VERSION)
      return 0
    }
    if (command === "setup" || command === "init" || command === "upgrade") {
      if (command === "upgrade") flags.add("--upgrade")
      return install(flags)
    }
    if (command === "check") return install(new Set([...flags, "--check"]))
    if (command === "remove") return remove(flags)
    if (command === "doctor") return doctor(flags)
    if (command === "print-config") return printConfig()
    console.error(`opencode-rig: unknown command '${command}'`)
    console.error(HELP)
    return 2
  } catch (error) {
    console.error(`opencode-rig: ${error instanceof Error ? error.message : String(error)}`)
    return 1
  }
}

/**
 * True when Node runs this file as the program, false when another module imports its exports.
 *
 * Both sides resolve through realpath: npm installs the command as a symlink to this file, and a
 * spelling difference must never turn a real launch into a silent no-op.
 */
function isProgramEntry() {
  const entry = process.argv[1]
  if (!entry) return false
  try {
    return realpathSync(entry) === realpathSync(fileURLToPath(import.meta.url))
  } catch {
    return false
  }
}

if (isProgramEntry()) process.exitCode = main(process.argv.slice(2))
