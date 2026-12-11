/**
 * Source-scope collection and drift detection.
 *
 * Scope evidence binds a run to exact bytes. A later finalize compares the
 * recomputed inventory with the recorded one, so edits made after collection
 * cannot be retroactively certified. Collection is explicit: only files that
 * changed under the requested paths or were named directly become in-scope.
 */

import { isUtf8 } from "node:buffer"
import { existsSync, lstatSync, readdirSync, readFileSync, readlinkSync, realpathSync, statSync } from "node:fs"
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path"
import { comparePaths, scopeDigest, sha256, sha256Path, type ScopeEntry } from "./digest.ts"
import type { RigPaths } from "./paths.ts"
import type { ScopeRecord } from "./run.ts"
import { runGit } from "./util/git.ts"

const EMPTY_SHA256 = sha256("")
/** Empty tree object per object format; an attribute source with no rules. */
const EMPTY_TREE: Readonly<Record<string, string>> = {
  sha1: "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
  sha256: "6ef19b41225c5369f1c104d45d8d85efa9b057b53b14b4b9b939dd74decc5321",
}
const MAX_WALK_FILES = 5_000
const IGNORED_SEGMENTS = new Set(["node_modules", ".git", ".opencode-rig", ".reports", ".cache", "dist", "coverage"])

function git(cwd: string, args: readonly string[]): string | undefined {
  return gitBuffer(cwd, args)?.toString("utf8")
}

/** Run Git without environment redirection or executable filesystem monitors. */
function gitBuffer(cwd: string, args: readonly string[], discover = false): Buffer | undefined {
  const result = runGit(cwd, args, { timeout: 10_000 })
  if ((result.error as NodeJS.ErrnoException | undefined)?.code === "ENOBUFS")
    throw new Error("Git output exceeded the 64 MiB limit; evidence collection aborted")
  if (result.error) throw new Error(`cannot run Git for evidence: ${result.error.message}`)
  if (result.status !== 0) {
    if (discover && !/not a git repository/i.test(result.stderr?.toString() ?? ""))
      throw new Error("cannot collect working-tree status: Git repository discovery failed")
    return undefined
  }
  return result.stdout
}

/** Resolve absolute aliases into the checkout and reject paths outside it. */
function resolveScopePath(cwd: string, path: string): string {
  const absolute = resolve(cwd, path)
  const lexical = relative(cwd, absolute)
  const outside = lexical === ".." || lexical.startsWith(`..${sep}`) || isAbsolute(lexical)
  if (path.split(sep === "\\" ? /[\\/]/ : "/").includes("..") || (outside && !isAbsolute(path))) {
    throw new Error(`scope path escapes the project: ${path}`)
  }
  let ancestor = absolute
  while (!lstatSync(ancestor, { throwIfNoEntry: false })) ancestor = dirname(ancestor)
  const physical = relative(realpathSync.native(cwd), realpathSync.native(ancestor))
  if (physical === ".." || physical.startsWith(`..${sep}`) || isAbsolute(physical)) {
    throw new Error(`scope path resolves outside the project: ${path}`)
  }
  return outside ? resolve(cwd, physical, relative(ancestor, absolute)) : absolute
}

/** Normalize scope filters without losing root scopes or native absolute paths. */
function normalizePaths(cwd: string, paths: readonly string[]): string[] {
  return paths.map((path) => relative(resolve(cwd), resolveScopePath(cwd, path)).split(sep).join("/") || ".")
}

/** Hash Git link text except for untracked files, whose inventory records the resolved bytes. */
function hashFile(cwd: string, path: string, untracked = false): { status: string; sha256: string } | undefined {
  const absolute = resolveScopePath(cwd, path)
  if (!existsSync(absolute)) return undefined
  if (!untracked && lstatSync(absolute).isSymbolicLink()) {
    return { status: "", sha256: sha256(readlinkSync(absolute, { encoding: "buffer" })) }
  }
  const stat = statSync(absolute)
  if (stat.isDirectory()) return undefined
  // Opening a FIFO or device blocks or reads forever; a scope path must be a
  // regular file, so fail closed instead of hashing it.
  if (!stat.isFile()) throw new Error(`scope path is not a regular file: ${path}`)
  return { status: "", sha256: sha256Path(absolute) }
}

/** Compare execution bytes to scoped evidence without relying on Git metadata inside the copy. */
export function verifyCopiedScope(directory: string, scope: ScopeRecord): void {
  for (const entry of scope.entries) {
    const path = resolveScopePath(directory, entry.path)
    const valid = entry.status.includes("D")
      ? !lstatSync(path, { throwIfNoEntry: false })
      : hashFile(directory, entry.path, entry.status === "??")?.sha256 === entry.sha256
    if (!valid) throw new Error("execution copy does not match scoped source: " + entry.path)
  }
}

/** Read one small Git registration line from a regular file. */
function registrationLine(path: string): string | undefined {
  const stat = lstatSync(path, { throwIfNoEntry: false })
  if (!stat?.isFile() || stat.size > 4096) return undefined
  const line = readFileSync(path, "utf8").replace(/\r?\n$/, "")
  return line && !/[\r\n]/.test(line) ? line : undefined
}

/** A linked checkout has a Git administrative directory that points back to its own gitfile. */
function isLinkedCheckout(directory: string): boolean {
  const pointer = join(directory, ".git")
  try {
    const line = registrationLine(pointer)
    if (!line?.startsWith("gitdir: ") || line.length === 8) return false
    const admin = realpathSync.native(resolve(directory, line.slice(8)))
    const common = registrationLine(join(admin, "commondir"))
    const backlink = registrationLine(join(admin, "gitdir"))
    return (
      common !== undefined &&
      backlink !== undefined &&
      dirname(admin) === join(realpathSync.native(resolve(admin, common)), "worktrees") &&
      realpathSync.native(resolve(admin, backlink)) === realpathSync.native(pointer)
    )
  } catch (error) {
    // Missing or unreadable registration is insufficient evidence to exclude source.
    if ((error as NodeJS.ErrnoException).code) return false
    throw error
  }
}

/** Check ancestors between a path and the selected project for a worktree registration. */
function hasCheckoutAncestor(root: string, absolute: string): boolean {
  for (let directory = absolute; relative(root, directory) !== ""; directory = dirname(directory)) {
    if (directory === dirname(directory)) return false
    // An alias can expose the invoking worktree's own .git registration.
    if (isLinkedCheckout(directory) && relative(realpathSync.native(root), realpathSync.native(directory)) !== "") {
      return true
    }
  }
  return false
}

/** Check both spellings when a path can be reached through a symlink. */
function inNestedCheckout(root: string, absolute: string): boolean {
  if (hasCheckoutAncestor(root, absolute)) return true
  let existing = absolute
  while (!lstatSync(existing, { throwIfNoEntry: false })) existing = dirname(existing)
  const physical = realpathSync.native(existing)
  return physical !== existing && hasCheckoutAncestor(realpathSync.native(root), physical)
}

/** Walk source directories without entering registered worktree copies. */
function* walk(root: string, current: string): Generator<string> {
  for (const entry of readdirSync(current, { withFileTypes: true })) {
    if (IGNORED_SEGMENTS.has(entry.name) || entry.isSymbolicLink()) continue
    const absolute = resolveScopePath(root, join(current, entry.name))
    if (entry.isDirectory() && !isLinkedCheckout(absolute)) yield* walk(root, absolute)
    else if (entry.isFile()) yield relative(root, absolute).split(sep).join("/")
  }
}

/** Collect changed entries and keep rename origins separate from deletion evidence. */
function collectChanged(cwd: string, paths: readonly string[]): { entries: ScopeEntry[]; renameOrigins: Set<string> } {
  const renameOrigins = new Set<string>()
  // Plain directories keep explicit filesystem scopes; failed repository status never certifies an empty scope.
  const repository = gitBuffer(cwd, ["rev-parse", "--is-inside-work-tree"], true)
  if (repository === undefined) return { entries: [], renameOrigins }
  const status = gitBuffer(cwd, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
  if (status === undefined) throw new Error("cannot collect working-tree status: Git status failed")
  const records = nulRecords(status)
  const entries: ScopeEntry[] = []
  const root = resolve(cwd)
  for (let index = 0; index < records.length; index += 1) {
    const record = records[index]
    if (!record?.length) continue
    const code = record.subarray(0, 2).toString("ascii")
    const origin = /[RC]/.test(code) ? records[++index] : undefined
    if (code.includes("R") && origin) renameOrigins.add(evidencePath(origin))
    const candidates = [
      { rawPath: record.subarray(3), status: code },
      ...(code.includes("R") && origin ? [{ rawPath: origin, status: "D" }] : []),
    ]
    for (const candidate of candidates) {
      const path = evidencePath(candidate.rawPath)
      if (
        paths.length > 0 &&
        !paths.some((prefix) => prefix === "." || path === prefix || path.startsWith(`${prefix}/`))
      )
        continue
      if (isUtf8(candidate.rawPath) && hasCheckoutAncestor(root, dirname(resolve(root, path)))) continue
      const digest = candidate.status.includes("D")
        ? EMPTY_SHA256
        : hashChangedFile(cwd, candidate.rawPath, candidate.status !== "??")
      if (digest === undefined) continue
      entries.push({
        path,
        status: candidate.status,
        sha256: digest,
      })
    }
  }
  return { entries, renameOrigins }
}

/** Split Git's NUL-delimited output without decoding filename bytes. */
function nulRecords(value: Buffer): Buffer[] {
  const records: Buffer[] = []
  let start = 0
  for (let end = value.indexOf(0); end !== -1; end = value.indexOf(0, start)) {
    records.push(value.subarray(start, end))
    start = end + 1
  }
  if (start !== value.length) throw new Error("truncated Git path inventory")
  return records
}

/** Preserve invalid UTF-8 filenames as distinct, printable byte identities. */
function evidencePath(path: Buffer): string {
  return isUtf8(path) ? path.toString("utf8") : `${GIT_BYTES_PREFIX}${path.toString("hex")}`
}

/** Internal spelling of a path whose bytes are not valid UTF-8. A NUL cannot
 * appear in a real filename, so no user-supplied path can impersonate it. */
export const GIT_BYTES_PREFIX = "\u0000git-bytes:"

/** Hash tracked links as source entries and check containment before reading file contents. */
function hashChangedFile(cwd: string, path: Buffer, tracked: boolean): string | undefined {
  const absolute = Buffer.concat([Buffer.from(resolve(cwd) + sep), path])
  let entry
  try {
    entry = lstatSync(absolute, { throwIfNoEntry: false })
  } catch (error) {
    // A file now stands where a parent directory was, so the entry is gone.
    if ((error as NodeJS.ErrnoException).code !== "ENOTDIR") throw error
  }
  if (!entry) return EMPTY_SHA256
  if (tracked && entry.isSymbolicLink()) return sha256(readlinkSync(absolute, { encoding: "buffer" }))
  if (!existsSync(absolute)) return EMPTY_SHA256
  const physical = realpathSync.native(absolute, { encoding: "buffer" })
  const project = realpathSync.native(cwd)
  const root = Buffer.from(project + sep)
  if (!physical.subarray(0, root.length).equals(root))
    throw new Error(`scope path resolves outside the project: ${evidencePath(path)}`)
  if (isUtf8(physical) && hasCheckoutAncestor(project, physical.toString("utf8"))) return undefined
  const stat = statSync(absolute)
  if (stat.isDirectory()) return EMPTY_SHA256
  if (!stat.isFile()) throw new Error(`scope path is not a regular file: ${evidencePath(path)}`)
  return sha256Path(absolute)
}

/** Collect explicit paths, rejecting missing rename origins before allowing deletions. */
function collectExplicit(
  cwd: string,
  paths: readonly string[],
  changed: readonly ScopeEntry[],
  renameOrigins: ReadonlySet<string>,
): ScopeEntry[] {
  const files = new Set<string>()
  const root = resolve(cwd)
  for (const path of paths) {
    const absolute = resolveScopePath(cwd, path)
    if (inNestedCheckout(root, absolute)) continue
    if (!existsSync(absolute)) {
      if (renameOrigins.has(path)) throw new Error(`scope path was renamed away: ${path}`)
      if (
        changed.some(
          (entry) => (entry.path === path || entry.path.startsWith(`${path}/`)) && entry.status.includes("D"),
        )
      )
        continue
      throw new Error(`scope path does not exist: ${path}`)
    }
    const candidates = statSync(absolute).isDirectory() ? walk(cwd, absolute) : [path]
    for (const candidate of candidates) {
      files.add(candidate)
      if (files.size > MAX_WALK_FILES) {
        throw new Error(`scope file scan incomplete: more than ${MAX_WALK_FILES.toLocaleString("en-US")} files`)
      }
    }
  }
  return [...files].map((path) => {
    const hashed = hashFile(cwd, path)
    return { path, status: hashed?.status ?? "?", sha256: hashed?.sha256 ?? EMPTY_SHA256 }
  })
}

function mergeEntries(...groups: ScopeEntry[][]): ScopeEntry[] {
  const byPath = new Map<string, ScopeEntry>()
  for (const group of groups) {
    for (const entry of group) byPath.set(entry.path, entry)
  }
  return [...byPath.values()].sort(comparePaths)
}

/** List what differs between `base` and the working tree, the same net change the reviewers' patch shows. */
function collectSinceBase(cwd: string, base: string, paths: readonly string[]): ScopeEntry[] {
  const listing = gitBuffer(cwd, [
    "diff",
    "--raw",
    "--no-abbrev",
    "-z",
    "--no-renames",
    "--no-relative",
    "--end-of-options",
    base,
    "--",
  ])
  if (listing === undefined) throw new Error(`${BRANCH_SCOPE_MESSAGES.noCommits} ${base}`)
  const records = nulRecords(listing)
  const entries: ScopeEntry[] = []
  for (let index = 0; index < records.length; index += 2) {
    const header = records[index]?.toString("ascii").split(" ")
    const rawPath = records[index + 1]
    if (!header || !rawPath) continue
    const path = evidencePath(rawPath)
    if (paths.length > 0 && !paths.some((prefix) => prefix === "." || path === prefix || path.startsWith(`${prefix}/`)))
      continue
    const status = header[4]!
    const digest = status.startsWith("D")
      ? EMPTY_SHA256
      : header[1] === "160000" && !/^0+$/.test(header[3]!)
        ? sha256(Buffer.from(header[3]!))
        : (hashChangedFile(cwd, rawPath, true) ?? EMPTY_SHA256)
    entries.push({ path, status, sha256: digest })
  }
  return entries
}

/** Every stop and recorded limit of a branch or pull-request range; the README table lists each one. */
export const BRANCH_SCOPE_MESSAGES = {
  noDefault: "no default branch found; reviewing uncommitted changes only",
  upstreamUnreadable: "upstream has no readable default (git remote set-head upstream -a)",
  noRange: "cannot establish the branch range",
  noCommits: "cannot read the commits since",
  shallow: "cannot establish the pull-request range in a shallow clone",
  noMergeBase: "no merge base between",
  unreadableBase: "cannot read base commit",
  baseNeedsCommit: "base requires commit",
  branchNeedsWorkingTree: "branch scopes a working-tree run; drop commit, release or trivial_plan",
} as const

/** Where a workspace review of the current branch starts, and what the user must be told about it. */
export interface BranchBase {
  readonly base?: string
  readonly ref?: string
  readonly note?: string
}

/** Run one discovery probe; only a command that documents exit 1 as "none" may read it that way. */
function probe(cwd: string, args: readonly string[], exitOneMeansNone = false): string {
  const result = runGit(cwd, args, { timeout: 10_000 })
  if (!result.error && result.status === 0) return result.stdout?.toString("utf8").trim() ?? ""
  if (!result.error && result.status === 1 && exitOneMeansNone) return ""
  throw new Error(`${BRANCH_SCOPE_MESSAGES.noRange}: git ${args[0]} failed`)
}

/**
 * Pick the default branch: remotes `upstream`, `origin`, then the rest, each by
 * its `HEAD` and then the names `init.defaultBranch`, `main`, `master`; local
 * branches of those names last.
 */
export function defaultRef(listing: string, remotes: readonly string[], configured: string): string | undefined {
  const refs = new Map(
    listing.split("\n").map((line) => {
      const [name = "", target = ""] = line.replace(/^[ \r]+|[ \r]+$/g, "").split(" ")
      return [name, target] as const
    }),
  )
  const names = [configured, "main", "master"].filter(Boolean)
  const rank = (name: string) => (name === "upstream" ? 0 : name === "origin" ? 1 : 2)
  const ordered = [...remotes].sort(
    (left, right) => rank(left) - rank(right) || Buffer.compare(Buffer.from(left), Buffer.from(right)),
  )
  for (const remote of ordered) {
    const prefix = `refs/remotes/${remote}`
    const found = [refs.get(`${prefix}/HEAD`), ...names.map((name) => `${prefix}/${name}`)].find(
      (ref) => ref && refs.has(ref),
    )
    if (found) return found
  }
  return names.map((name) => `refs/heads/${name}`).find((ref) => refs.has(ref))
}

/**
 * Resolve the merge base of `HEAD` with the default branch. Throws when a default
 * branch exists but cannot be compared, since any range then could hide commits.
 */
export function branchBase(cwd: string): BranchBase {
  if (gitBuffer(cwd, ["rev-parse", "--is-inside-work-tree"], true) === undefined) return {}
  const head = scopeBase(cwd)
  if (head === null) return {}
  const listing = probe(cwd, ["for-each-ref", "--format=%(refname) %(symref)", "refs/remotes", "refs/heads"])
  const remotes = probe(cwd, ["remote"])
    .split("\n")
    .map((name) => name.replace(/^[ \r]+|[ \r]+$/g, ""))
    .filter(Boolean)
  const ref = defaultRef(listing, remotes, probe(cwd, ["config", "--get", "init.defaultBranch"], true))
  if (!ref) return { note: BRANCH_SCOPE_MESSAGES.noDefault }
  const base = probe(cwd, ["merge-base", ref, head], true)
  if (!base) throw new Error(`${BRANCH_SCOPE_MESSAGES.noRange}: no merge base with ${ref}`)
  const note =
    remotes.includes("upstream") && !ref.startsWith("refs/remotes/upstream/")
      ? `${BRANCH_SCOPE_MESSAGES.upstreamUnreadable}; compared with ${ref}`
      : undefined
  return { ref, ...(base === head ? {} : { base }), ...(note ? { note } : {}) }
}

export function scopeBase(cwd: string): string | null {
  const value = git(cwd, ["rev-parse", "--verify", "HEAD^{commit}"])
  return value === undefined ? null : value.trim()
}

/** Fail closed when the live checkout cannot substantiate the pinned candidate. */
export function assertPinnedHead(cwd: string, expected: string | null | undefined): void {
  if (!expected || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(expected)) {
    throw new Error("a pinned release HEAD requires a full candidate commit SHA")
  }
  const actual = scopeBase(cwd)
  if (actual !== expected) {
    throw new Error(`pinned release HEAD mismatch: expected ${expected}, found ${actual ?? "no commit"}; stop this run`)
  }
}

/** Use Git's reflogs to detect a checkout or ref move that returns to the pin during a gate. */
export function pinnedHeadCheckpoint(cwd: string, expected: string | null): string {
  assertPinnedHead(cwd, expected)
  const branch = git(cwd, ["symbolic-ref", "--quiet", "HEAD"])?.trim()
  const logs = ["HEAD", ...(branch ? [branch] : [])].map((ref) => {
    const log = git(cwd, ["reflog", "show", "--format=%H", ref, "--"])
    if (!log?.trim()) throw new Error(`cannot verify pinned release HEAD without a readable ${ref} reflog`)
    return log
  })
  return sha256(JSON.stringify([branch, logs]))
}

/**
 * Collect exact working-tree bytes for the requested paths, or every changed
 * path when no filter is supplied. Explicit file paths in the selected checkout
 * are hashed even when unchanged.
 */
export function collectScope(cwd: string, paths: readonly string[] = [], base?: string): ScopeRecord {
  const normalizedPaths = normalizePaths(cwd, paths)
  const { entries: working, renameOrigins } = collectChanged(cwd, normalizedPaths)
  // A branch scope lists the net change since `base` plus untracked files, matching the reviewed patch.
  const changed = base
    ? mergeEntries(
        collectSinceBase(cwd, base, normalizedPaths),
        working.filter((entry) => entry.status === "??"),
      )
    : working
  // Inventory membership says nothing about Git state. Keep porcelain's status on overlaps.
  const entries = mergeEntries(collectExplicit(cwd, normalizedPaths, changed, renameOrigins), changed)
  return {
    base: scopeBase(cwd),
    ...(base ? { base_commit: base } : {}),
    paths: normalizedPaths,
    dirty: working.length > 0,
    entries,
    digest: scopeDigest(entries),
  }
}

/**
 * Resolve where a reviewed range starts. A base branch tip is reduced to the
 * merge base, so commits that landed on the base branch are never in scope.
 */
function mergeBase(cwd: string, base: string, commit: string): string {
  const unreadable = `${BRANCH_SCOPE_MESSAGES.unreadableBase} ${base}`
  if (!/^[^-]/.test(base) || base.includes("..")) throw new Error(unreadable)
  const oid = git(cwd, ["rev-parse", "--verify", "--end-of-options", `${base}^{commit}`])?.trim()
  if (!oid || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(oid)) throw new Error(unreadable)
  // A cut history can yield a merge base that is not the real one, so a shallow clone only accepts
  // a base that is already an ancestor of the commit, which is then its own merge base.
  if (probe(cwd, ["rev-parse", "--is-shallow-repository"]) === "true") {
    if (git(cwd, ["merge-base", "--is-ancestor", oid, commit]) !== undefined) return oid
    throw new Error(
      `${BRANCH_SCOPE_MESSAGES.shallow}: ${base} is not an ancestor of ${commit}; ` +
        "pass the hosted merge base or run git fetch --unshallow",
    )
  }
  const found = git(cwd, ["merge-base", oid, commit])?.trim()
  if (!found) throw new Error(`${BRANCH_SCOPE_MESSAGES.noMergeBase} ${base} and ${commit}`)
  return found
}

/**
 * Collect the inventory of a single commit, or of every commit since its merge
 * base with `base` (a pull request). The recorded bytes come from Git, not the
 * working tree, so later edits cannot change what was reviewed.
 */
export function collectCommitScope(
  cwd: string,
  commit: string,
  paths: readonly string[] = [],
  base?: string,
): ScopeRecord {
  const normalizedPaths = normalizePaths(cwd, paths)
  if (commit.includes("..")) throw new Error("commit evidence requires a single commit, not a range")
  if (!/^[^-]/.test(commit)) throw new Error(`cannot read commit ${commit}`)
  const oid = git(cwd, ["rev-parse", "--verify", "--end-of-options", `${commit}^{commit}`])?.trim()
  if (!oid || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(oid)) throw new Error(`cannot read commit ${commit}`)
  const ancestry = git(cwd, ["rev-list", "--parents", "--max-count=1", oid, "--"])
  if (ancestry === undefined) throw new Error(`cannot read commit ${commit}`)
  const baseCommit = base === undefined ? undefined : mergeBase(cwd, base, oid)
  const from = baseCommit ?? ancestry.trim().split(/\s+/)[1]
  const listing = gitBuffer(cwd, [
    "diff-tree",
    "--no-commit-id",
    "--raw",
    "--no-abbrev",
    "-r",
    "--root",
    "-z",
    "--no-renames",
    "--end-of-options",
    ...(from ? [from] : []),
    oid,
    "--",
  ])
  if (listing === undefined) throw new Error(`cannot read commit ${commit}`)
  const entries: ScopeEntry[] = []
  const records = nulRecords(listing)
  for (let index = 0; index < records.length; index += 2) {
    const header = records[index]?.toString("ascii").split(" ")
    const rawPath = records[index + 1]
    if (!header || !rawPath) continue
    const code = header[4]!
    const path = evidencePath(rawPath)
    if (
      normalizedPaths.length > 0 &&
      !normalizedPaths.some((prefix) => prefix === "." || path === prefix || path.startsWith(`${prefix}/`))
    )
      continue
    const gitlink = header[1] === "160000"
    const blob = code.startsWith("D")
      ? undefined
      : gitlink
        ? Buffer.from(header[3]!)
        : gitBuffer(cwd, ["show", "--no-ext-diff", "--no-textconv", "--end-of-options", header[3]!])
    if (!code.startsWith("D") && blob === undefined) throw new Error(`cannot read committed path: ${path}`)
    entries.push({ path, status: code, sha256: blob ? sha256(blob) : EMPTY_SHA256 })
  }
  if (entries.length === 0) throw new Error(`empty commit scope: ${commit}`)
  return {
    base: scopeBase(cwd),
    commit: oid,
    ...(baseCommit ? { base_commit: baseCommit } : {}),
    paths: normalizedPaths,
    dirty: false,
    entries: entries.sort(comparePaths),
    digest: scopeDigest(entries),
  }
}

/**
 * Recompute an existing scope with its recorded filter. This is the only way a
 * run adopts post-change source; finalize compares whatever was recorded last.
 */
export function refreshScope(cwd: string, scope: ScopeRecord): ScopeRecord {
  if (scope.commit) return collectCommitScope(cwd, scope.commit, scope.paths, scope.base_commit)
  const next = collectScope(cwd, scope.paths, scope.base_commit)
  return { ...next, base: scope.base, ...(scope.base_ref ? { base_ref: scope.base_ref } : {}) }
}

/** Host execution reads the checkout, even when review evidence comes from immutable Git objects. */
export function assertExecutionCheckout(paths: RigPaths, scope: ScopeRecord): void {
  if (!scope.commit) return
  const cwd = paths.projectRoot
  // Journals and logs are expected untracked outputs. Other untracked files can replace a gate definition.
  const artifacts = "?? " + relative(cwd, paths.artifactRoot).split(sep).join("/") + "/"
  const status = git(cwd, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
  if (
    scopeBase(cwd) !== scope.commit ||
    status === undefined ||
    status.split("\0").some((row) => row && !row.startsWith(artifacts))
  )
    throw new Error("gate execution requires the recorded commit checked out with clean source")
  verifyCopiedScope(cwd, scope)
}

/**
 * A commit scope is immutable, so only a working-tree scope can drift.
 */
export function detectDrift(cwd: string, scope: ScopeRecord): boolean {
  if (scope.commit) return false
  return refreshScope(cwd, scope).digest !== scope.digest
}

/** Largest owned file the trivial bound will read; a bigger one must be planned. */
export const MAX_MEASURED_BYTES = 4 * 1024 * 1024

/**
 * Hash each line of a text file, so a later run can measure its own added and
 * removed lines without trusting Git, its attributes, its index or its filters.
 * Returns `undefined` for a non-text, oversized or unreadable file.
 */
export function lineHashes(absolute: string): string[] | undefined {
  try {
    const stat = statSync(absolute)
    if (!stat.isFile() || stat.size > MAX_MEASURED_BYTES) return undefined
    const buffer = readFileSync(absolute)
    if (!isUtf8(buffer) || buffer.includes(0)) return undefined
    const text = buffer.toString("utf8")
    if (text.length === 0) return []
    const lines = text.split(/\r\n|\r|\n/)
    if (/(?:\r\n|\r|\n)$/.test(text)) lines.pop()
    return lines.map((line) => sha256(line).slice(0, 16))
  } catch {
    return undefined
  }
}

/** Added plus removed lines between two line-hash sequences, order-insensitive. */
export function lineDiffCount(start: readonly string[], current: readonly string[]): number {
  const remaining = new Map<string, number>()
  for (const hash of start) remaining.set(hash, (remaining.get(hash) ?? 0) + 1)
  let added = 0
  for (const hash of current) {
    const left = remaining.get(hash) ?? 0
    if (left > 0) remaining.set(hash, left - 1)
    else added += 1
  }
  let removed = 0
  for (const count of remaining.values()) removed += count
  return added + removed
}
