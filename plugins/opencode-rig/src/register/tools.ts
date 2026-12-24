/**
 * Tool registration.
 *
 * Tools are the only place where a workflow action becomes a durable artifact.
 * Every mutating action loads the run from disk first, validates its input, and
 * writes through the atomic helpers, so a rejected call leaves no trace.
 */

import { randomUUID } from "node:crypto"
import {
  existsSync,
  closeSync,
  lstatSync,
  openSync,
  readFileSync,
  readSync,
  realpathSync,
  readdirSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs"
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path"
import type { Plugin } from "@opencode/plugin"
import { calibrate } from "../calibration.ts"
import { isTaskClass, resolveRouting, TASK_CLASS_MODEL, TASK_CLASSES, type TaskClass } from "../delegation.ts"
import {
  appendDelegationOutcome,
  appendDelegationRecord,
  assertArtifactRootIgnored,
  ledgerPath,
  readDelegationRecords,
  writeDelegationReport,
  SUMMARY_LIMIT,
  type DelegationGateResult,
  type DelegationOutcome,
} from "../delegation-ledger.ts"
import { designedWriteSafe } from "../designed-writes.ts"
import { sha256, sha256File, comparePaths, scopeDigest, type ScopeEntry } from "../digest.ts"
import { dispatchRole, ROLE_IDS, type RoleId } from "../dispatch.ts"
import { doctorReport, installedAgentStatus, resolveAgentDirs, staleRuns } from "../doctor.ts"
import {
  assertPinnedHead,
  assertExecutionCheckout,
  collectCommitScope,
  branchBase,
  BRANCH_SCOPE_MESSAGES,
  collectScope,
  detectDrift,
  lineDiffCount,
  lineHashes,
  refreshScope,
  scopeBase,
} from "../evidence.ts"
import {
  bucketCounts,
  mergeFindings,
  validateFindings,
  SEVERITIES,
  type Finding,
  type FindingsDocument,
} from "../findings.ts"
import { gateDefinitions, detectGates, gateCommand, runGate, type GateSpec } from "../gates.ts"
import { inspectionSequence } from "../inspection.ts"
import { redact } from "../journal.ts"
import { executeScript, INTERPRETERS, resolveScript, type ScriptInterpreter, type ScriptSource } from "../script.ts"
import {
  isPinnedImage,
  runInSandbox,
  sourceIdentity,
  type SandboxNextAction,
  type SandboxOutcome,
  type SandboxReceipt,
  type SourceIdentity,
} from "../sandbox.ts"
import {
  isOwnWorktree,
  isReviewWorktree,
  readTrust,
  resolveHead,
  reviewTempRoot,
  trustFor,
  TRUST_WORDS,
  writeTrust,
} from "../trust.ts"
import { grantPath, readGrant, revokeGrant, writeGrant } from "../git-grant.ts"
import { markdownSection, planTreeState } from "../plan.ts"
import { MAX_MINI_PLAN_LINES, MAX_MINI_PLAN_PATHS, miniPlanProblems, parseMiniPlan } from "../mini-plan.ts"
import {
  appendLoopRecord,
  convergence,
  latestRecord,
  LOOP_SCHEMA,
  LOOP_SCOPES,
  type LoopScope,
  progress,
  readLoop,
  longUnresolved,
  renderLongUnresolved,
  renderProgressTable,
  score,
  STOP_REASONS,
  validateFindingEntries,
  type LoopFinding,
  type StopReason,
} from "../loop.ts"
import { resolveGitCommonDir, type RigPaths } from "../paths.ts"
import {
  appendJournal,
  createRun,
  currentGateReceipts,
  gateSourceDigest,
  finalizeRun,
  loadRun,
  saveRun,
  requirementsForRun,
  writeReport,
  type GateBinding,
  type FileRecord,
  type FindingsSummary,
  type RunRecord,
  type ScopeRecord,
} from "../run.ts"
import { SKILLS } from "../skill-manifest.ts"
import { PLUGIN_VERSION } from "../version.ts"
import { activeRun, rememberRun, skillForRun } from "../state.ts"
import { ensureDir, readJsonIfExists, readLines, writeJsonAtomic } from "../util/fsx.ts"
import { runGit } from "../util/git.ts"
import {
  applicableGates,
  duringVerification,
  matchesSandboxCommand,
  executionGuard,
  type VerificationBatch,
  verificationProblems,
  verifiedPackage,
  withRunWrite,
} from "../verification.ts"
import type { RigOptions } from "../options.ts"

type Ctx = Plugin.Context

export interface ToolDeps {
  readonly ctx: Ctx
  readonly paths: RigPaths
  readonly options: RigOptions
  readonly resourcesDir: string
}

export interface Registration {
  dispose(): Promise<void>
}

const SKILL_IDS = SKILLS.map((skill) => skill.id)
const WRITE_ROLES: ReadonlySet<string> = new Set(["rig-builder", "rig-creator"])

const str = { type: "string" } as const
const strArray = { type: "array", items: str } as const

function json(value: unknown): string {
  return JSON.stringify(value, null, 2)
}

function resolveInsideProject(projectRoot: string, path: string): string {
  const absolute = isAbsolute(path) ? resolve(path) : resolve(projectRoot, path)
  const rel = relative(projectRoot, absolute)
  if (rel === ".." || rel.startsWith(`..${sep}`) || isAbsolute(rel)) {
    throw new Error(`path escapes the project: ${path}`)
  }
  let ancestor = absolute
  while (!lstatSync(ancestor, { throwIfNoEntry: false })) ancestor = dirname(ancestor)
  const physical = relative(realpathSync.native(projectRoot), realpathSync.native(ancestor))
  if (physical === ".." || physical.startsWith(`..${sep}`) || isAbsolute(physical)) {
    throw new Error(`path resolves outside the project: ${path}`)
  }
  return absolute
}

function fileRecords(projectRoot: string, paths: readonly string[], allowDeleted = false): FileRecord[] {
  return paths.map((path) => {
    const absolute = resolveInsideProject(projectRoot, path)
    if (!existsSync(absolute)) {
      const canonical = relative(projectRoot, absolute).split(sep).join("/")
      if (
        allowDeleted &&
        collectScope(projectRoot, [path]).entries.some(
          (entry) => entry.path === canonical && entry.status.includes("D"),
        )
      ) {
        return { path, sha256: sha256("") }
      }
      throw new Error(`evidence path does not exist: ${path}`)
    }
    return { path, sha256: sha256File(absolute) }
  })
}

function resolveRun(paths: RigPaths, sessionID: string, runId: string | undefined): RunRecord {
  const id = runId ?? activeRun(paths.artifactRoot, sessionID)?.runId
  if (!id) throw new Error("no active run; start one with rig_evidence action=start or pass run_id")
  const skill = skillForRun(paths.artifactRoot, id)
  if (!skill) throw new Error(`unknown run: ${id}`)
  return loadRun(paths, skill, id)
}

/** Read and validate the inventory whose exact bytes the run recorded. */
function readFindings(paths: RigPaths, run: RunRecord): FindingsDocument {
  if (!run.findings) throw new Error(`findings artifact is missing for run ${run.run_id}`)
  const path = resolveInsideProject(paths.projectRoot, run.findings.path)
  const document = readJsonIfExists<FindingsDocument>(path)
  if (
    !document ||
    document.schema !== 1 ||
    document.run_id !== run.run_id ||
    document.target_digest !== run.scope.digest
  ) {
    throw new Error(`invalid findings artifact for run ${run.run_id}`)
  }
  if (sha256File(path) !== run.findings.digest) throw new Error(`findings artifact changed for run ${run.run_id}`)
  if (
    run.skill === "code-remediate" &&
    (document.source_run_id !== run.source_run_id || document.source_digest !== run.source_findings?.digest)
  ) {
    throw new Error("remediation findings do not match the bound source inventory")
  }
  if (
    run.skill === "code-review" &&
    (!Array.isArray(document.coverage) ||
      !document.coverage.length ||
      document.coverage.some((area) => typeof area !== "string" || !area.trim()))
  )
    throw new Error("review coverage is missing or blank")
  return { ...document, findings: validateFindings(document.findings) }
}

/** Resolve a completed review and its immutable inventory for remediation. */
function sourceInventory(
  paths: RigPaths,
  sessionID: string,
  runId: string,
): { run: RunRecord; document: FindingsDocument } {
  const run = resolveRun(paths, sessionID, runId)
  if (run.skill !== "code-review" || run.status !== "completed" || run.review?.source_digest !== run.scope.digest)
    throw new Error("source_run_id must name a completed code-review run")
  return { run, document: readFindings(paths, run) }
}

/** Bind implementation to the bytes independently reviewed by a completed planning run. */
function reviewedPlan(
  paths: RigPaths,
  sessionID: string,
  runId: string,
  planPath: string,
): NonNullable<RunRecord["plan"]> {
  const source = resolveRun(paths, sessionID, runId)
  if (source.skill !== "rig-plan" || source.status !== "completed" || !source.plan || !source.review) {
    throw new Error("plan_run_id must name a completed independently reviewed rig-plan run")
  }
  const path = resolveInsideProject(paths.projectRoot, planPath)
  if (
    path !== resolveInsideProject(paths.projectRoot, source.plan.path) ||
    source.review.plan_digest !== source.plan.digest ||
    source.review.source_digest !== source.scope.digest ||
    sha256File(path) !== source.plan.digest
  ) {
    throw new Error("plan bytes or independent review no longer match the completed plan run")
  }
  return { path: planPath, digest: source.plan.digest, run_id: source.run_id }
}

/**
 * Scope a trivial run by its mini-plan's owned paths. A declared file may not
 * exist yet, because a small new file is a normal trivial change, so a missing
 * path enters the inventory as an empty pending entry; the ordinary collection
 * hashes it as soon as the file exists.
 */
function trivialScope(projectRoot: string, owned: readonly string[]): ScopeRecord {
  const present = owned.filter((path) => existsSync(resolveInsideProject(projectRoot, path)))
  const missing = owned.filter((path) => !present.includes(path))
  const collected = present.length > 0 ? collectScope(projectRoot, present) : undefined
  const entries: ScopeEntry[] = [
    ...(collected?.entries ?? []),
    ...missing.map((path) => ({ path, status: "?", sha256: sha256("") })),
  ].sort(comparePaths)
  return {
    base: scopeBase(projectRoot),
    paths: [...owned],
    dirty: collected?.dirty ?? false,
    entries,
    digest: scopeDigest(entries),
  }
}

/** Reject a plan whose task tree is missing or invalid at the binding point. */
function assertPlanTree(paths: RigPaths, planPath: string, owner: string): void {
  const absolute = resolveInsideProject(paths.projectRoot, planPath)
  if (!existsSync(absolute)) throw new Error(`plan does not exist: ${planPath}`)
  const { problems } = planTreeState(readFileSync(absolute, "utf8"))
  if (problems.length > 0) throw new Error(`${owner} plan task tree invalid: ${problems.join("; ")}`)
}

/** The run's own artifacts are never part of the change it certifies. */
function withoutArtifacts(paths: RigPaths, values: readonly string[]): string[] {
  const root = relative(paths.projectRoot, paths.artifactRoot).split(sep).join("/")
  return values.filter((path) => path !== root && !path.startsWith(`${root}/`))
}

interface TrivialBaseline {
  /** Per-line hashes of every owned file at start; the run reports its own delta from these. */
  readonly lineHashes?: Readonly<Record<string, readonly string[]>>
}

type TrivialMeasurement = {
  readonly lines: number
  readonly files: number
  readonly unmeasured: readonly string[]
}

/**
 * Measure the run's own edit from the line hashes recorded at start. This is
 * accounting, not a boundary: Git, its index, attributes, filters and config
 * are not consulted, and the result is reported rather than enforced.
 */
function measureTrivial(paths: RigPaths, run: RunRecord): TrivialMeasurement | undefined {
  const baseline = readBaseline(join(paths.runsRoot, run.skill, run.run_id, "trivial-baseline.json"))
  let lines = 0
  let files = 0
  const unmeasured: string[] = []
  for (const path of run.scope.paths) {
    const absolute = resolveInsideProject(paths.projectRoot, path)
    const current = existsSync(absolute) ? lineHashes(absolute) : []
    const start = baseline?.lineHashes?.[path]
    if (current === undefined || start === undefined) {
      unmeasured.push(path)
      continue
    }
    const changed = lineDiffCount(start, current)
    if (changed > 0) {
      files += 1
      lines += changed
    }
  }
  return { lines, files, unmeasured }
}

/** Read the start baseline without trusting its shape; a damaged file is no measurement. */
function readBaseline(path: string): TrivialBaseline | undefined {
  try {
    const raw = readJsonIfExists<TrivialBaseline>(path)
    if (!raw || raw.lineHashes === undefined) return undefined
    if (typeof raw.lineHashes !== "object" || raw.lineHashes === null || Array.isArray(raw.lineHashes)) return undefined
    const entries = Object.values(raw.lineHashes)
    if (entries.some((entry) => !Array.isArray(entry) || entry.some((value) => typeof value !== "string")))
      return undefined
    return raw
  } catch {
    return undefined
  }
}

/** Real path of the nearest existing ancestor of a declared path. */
function physicalAncestor(projectRoot: string, path: string): string {
  let current = resolveInsideProject(projectRoot, path)
  for (;;) {
    if (existsSync(current)) return realpathSync.native(current)
    const parent = dirname(current)
    if (parent === current) return ""
    current = parent
  }
}

/** True when a recorded path sits inside the run's declared scope. */
function insideScope(projectRoot: string, path: string, scope: readonly string[]): boolean {
  const relativePath = relative(projectRoot, resolveInsideProject(projectRoot, path)).split(sep).join("/")
  return scope.some((entry) => relativePath === entry || relativePath.startsWith(`${entry}/`))
}

/** Refuse a current owned-path state that would escape the project or its source. */
function assertOwnedPathsSafe(paths: RigPaths, run: RunRecord): void {
  if (!run.trivial_plan?.trim() || run.plan) return
  const realArtifactRoot = existsSync(paths.artifactRoot) ? realpathSync.native(paths.artifactRoot).toLowerCase() : ""
  const gitDirs = [resolve(paths.projectRoot, ".git"), resolveGitCommonDir(paths.projectRoot)]
    .filter((value): value is string => value !== undefined && existsSync(value))
    .map((value) => realpathSync.native(value).toLowerCase())
  for (const path of run.scope.paths) {
    const absolute = resolveInsideProject(paths.projectRoot, path)
    const stat = lstatSync(absolute, { throwIfNoEntry: false })
    if (stat?.isSymbolicLink()) throw new Error(`owned path is a symbolic link: ${path}`)
    if (stat?.isDirectory()) throw new Error(`owned path is a directory: ${path}`)
    if (stat && stat.nlink > 1) throw new Error(`owned path is a hard link: ${path}`)
    if (stat && !stat.isFile()) throw new Error(`owned path is not a regular file: ${path}`)
    const real = physicalAncestor(paths.projectRoot, path).toLowerCase()
    if (
      real &&
      ((realArtifactRoot.length > 0 && (real === realArtifactRoot || real.startsWith(`${realArtifactRoot}${sep}`))) ||
        gitDirs.some((dir) => real === dir || real.startsWith(`${dir}${sep}`)))
    )
      throw new Error(`owned path resolves outside project source: ${path}`)
  }
}

/** Keep evidence mutations inside the active phase of a run. */
function requireInProgress(run: RunRecord): void {
  if (run.status !== "in_progress") throw new Error(`run status is '${run.status}', not 'in_progress'`)
}

function runSummary(run: RunRecord): string {
  return [
    `run_id: ${run.run_id}`,
    `skill: ${run.skill}`,
    `status: ${run.status}`,
    `scope_digest: ${run.scope.digest}`,
    `scope_paths: ${run.scope.paths.length ? run.scope.paths.join(", ") : "(all changed paths)"}`,
    run.plan ? `plan: ${run.plan.path} (${run.plan.digest})` : "",
    run.review ? `review: ${run.review.reviewer} @ ${run.review.source_digest}` : "",
  ]
    .filter(Boolean)
    .join("\n")
}

function findingsSummary(path: string, findings: readonly Finding[]): FindingsSummary {
  const counts = bucketCounts(findings)
  return {
    path,
    digest: sha256File(path),
    ...counts,
  }
}

function gateTable(run: RunRecord, binding?: GateBinding): string {
  if (run.gates.length === 0) return "No gate receipts."
  const current = new Set(currentGateReceipts(run, binding))
  const latest = new Map(run.gates.map((gate) => [gate.id, gate]))
  return [
    "| Gate | Status | Exit | Command | Currency |",
    "| --- | --- | --- | --- | --- |",
    ...run.gates.map((gate) => {
      const currency = current.has(gate) ? "current" : latest.get(gate.id) === gate ? "stale" : "superseded"
      return `| \`${gate.id}\` | ${gate.status} | ${gate.exit_code ?? "-"} | \`${gate.command}\` | ${currency} |`
    }),
  ].join("\n")
}

interface EvidenceInput {
  readonly action: "start" | "record" | "refresh" | "finalize" | "inspect"
  readonly run_id?: string
  readonly skill?: string
  readonly paths?: readonly string[]
  readonly commit?: string
  readonly base?: string
  readonly branch?: boolean
  readonly release_head?: string
  readonly plan_path?: string
  readonly plan_run_id?: string
  readonly plan_digest?: string
  readonly trivial_plan?: string
  readonly source_run_id?: string
  readonly gate_exemption?: string
  readonly inputs?: readonly string[]
  readonly outputs?: readonly string[]
  readonly limits?: readonly string[]
  readonly decision?: string
  readonly confidence?: number
  readonly reviewer?: string
  readonly message?: string
}

interface GateInput {
  readonly action: "detect" | "run"
  readonly run_id?: string
  readonly names?: readonly string[]
  readonly files?: readonly string[]
  readonly timeout_ms?: number
}

interface FindingsInput {
  readonly action: "write" | "read"
  readonly run_id?: string
  readonly source_run_id?: string
  readonly axes?: readonly string[]
  readonly aspects?: readonly string[]
  readonly coverage?: readonly string[]
  readonly reviewer?: string
  readonly findings?: readonly unknown[]
}

interface LoopInput {
  readonly action: "start" | "append" | "read" | "finalize"
  readonly run_id?: string
  readonly reviewer?: string
  readonly source_digest?: string
  readonly scope?: LoopScope
  readonly findings?: readonly LoopFinding[]
  readonly stop_reason?: StopReason
  readonly note?: string
}

interface GrantInput {
  readonly action: "status" | "approve" | "revoke"
  readonly confirm?: string
  readonly scope_acknowledged?: boolean
}

interface DispatchInputTool {
  readonly role: RoleId
  readonly task: string
  readonly paths?: readonly string[]
  readonly read_only?: boolean
  readonly keep_session?: boolean
}

interface DelegationInputTool {
  readonly action: "delegate" | "outcome" | "status" | "calibrate"
  readonly role?: RoleId
  readonly task?: string
  readonly paths?: readonly string[]
  readonly read_only?: boolean
  readonly model?: string
  readonly task_class?: TaskClass
  readonly acceptance_check?: string
  readonly keep_session?: boolean
  readonly delegation_id?: string
  readonly outcome?: DelegationOutcome
  readonly gates?: readonly DelegationGateResult[]
  readonly findings?: { readonly open: number; readonly blocking: number }
  readonly min_samples?: number
  readonly since?: string
}

interface DoctorInputTool {
  readonly action: "report" | "clean" | "assets"
  readonly confirm?: boolean
}

interface SandboxInput {
  worktree: string
  argv: string[]
  timeout_ms?: number
  network?: boolean
  image?: string
}

interface ReviewPrepareInput {
  readonly pr_number: number
  readonly pr_repo_url: string
  readonly head_sha: string
  readonly run_id?: string
}

const EVIDENCE_INPUT = {
  type: "object",
  properties: {
    action: {
      type: "string",
      enum: ["start", "record", "refresh", "finalize", "inspect"],
      description:
        "start allocates a run; record binds files and decisions; refresh adopts edited source; finalize validates completion; inspect reads the record.",
    },
    run_id: { type: "string", description: "Run to operate on. Defaults to the active run of this session." },
    skill: { type: "string", enum: SKILL_IDS, description: "Workflow that owns the run. Required for start." },
    paths: {
      ...strArray,
      description: "Paths that define the scope. Omit to scope the run to every changed path.",
    },
    commit: { type: "string", description: "Collect scope from this commit instead of the working tree. Immutable." },
    base: {
      type: "string",
      description:
        "Merge base of a pull request, with commit: scope every change from it to commit, not only the last commit. A shallow clone accepts only an ancestor of commit.",
    },
    branch: {
      type: "boolean",
      description:
        "Working-tree scope only: also include every commit of the current branch since its merge base with the default branch.",
    },
    release_head: { type: "string", description: "Pinned candidate commit SHA required at rig-release start." },
    plan_path: { type: "string", description: "Plan file to bind by digest. The plan text itself is not copied." },
    plan_run_id: {
      type: "string",
      description:
        "Completed rig-plan run that reviewed this unchanged plan. Required for nontrivial implementation start.",
    },
    plan_digest: {
      type: "string",
      description:
        "Exact plan digest assessed by the independent rig-plan reviewer. Required when recording plan review.",
    },
    trivial_plan: {
      type: "string",
      description:
        "Structured mini-plan JSON for a trivial implementation: {goal, owned_paths (at most 2 project-relative files), acceptance_check, feasibility}. Alternative to plan_path and plan_run_id at start; anything larger uses rig-plan.",
    },
    source_run_id: {
      type: "string",
      description: "Completed code-review inventory to reconcile. Required for remediation start.",
    },
    gate_exemption: {
      type: "string",
      description:
        "Reason no configured gate applies. Only for a project with no detectable gate, or a documentation-only code-remediate scope whose detected gates all run the test suite.",
    },
    inputs: { ...strArray, description: "Files read as authoritative evidence. Must exist." },
    outputs: {
      ...strArray,
      description: "Files created, modified, or deleted by the run. Missing paths must be tracked deletions.",
    },
    limits: { ...strArray, description: "Explicit coverage limits, for example an unavailable environment." },
    decision: { type: "string", description: "Decision worth preserving in the journal." },
    confidence: { type: "number", minimum: 0, maximum: 1, description: "Confidence in the recorded result." },
    reviewer: {
      type: "string",
      description: "Independent reviewer identity for the current scope digest. Never the implementing agent.",
    },
    message: { type: "string", description: "Reason for a scope refresh. Required by refresh." },
  },
  required: ["action"],
  additionalProperties: false,
} as const

const GATE_INPUT = {
  type: "object",
  properties: {
    action: {
      type: "string",
      enum: ["detect", "run"],
      description: "detect lists configured gates; run executes them.",
    },
    run_id: { type: "string", description: "Run that receives the receipts. Required by run." },
    names: { ...strArray, description: "Gate IDs to run. Omit for every configured gate." },
    files: { ...strArray, description: "File list for a gate that requires one. Defaults to the run scope." },
    timeout_ms: { type: "number", minimum: 1000, maximum: 3600000, description: "Per-gate timeout in milliseconds." },
  },
  required: ["action"],
  additionalProperties: false,
} as const

const FINDINGS_INPUT = {
  type: "object",
  properties: {
    action: {
      type: "string",
      enum: ["write", "read"],
      description: "write merges a validated inventory; read returns it.",
    },
    run_id: { type: "string", description: "Run that owns the findings artifact." },
    source_run_id: {
      type: "string",
      description: "Source review run bound at remediation start. Required for remediation writes; cannot change.",
    },
    axes: { ...strArray, description: "Review axes that actually ran." },
    aspects: { ...strArray, description: "Alias for axes (review aspects). Use axes/aspects as appropriate." },
    coverage: { ...strArray, description: "Files or areas actually covered." },
    reviewer: { type: "string", description: "Independent reviewer identity. Required for a code-review write." },
    findings: {
      type: "array",
      description: "Finding records. A later record with the same id replaces the earlier one.",
      items: {
        type: "object",
        properties: {
          id: { type: "string", description: "Stable identifier such as F-001." },
          severity: { type: "string", enum: ["security", "critical", "high", "medium", "low", "nit"] },
          dimension: {
            type: "string",
            enum: ["correctness", "security", "tests", "api", "performance", "docs", "data"],
          },
          file: { type: "string" },
          line: { type: "number", minimum: 1 },
          title: { type: "string" },
          evidence: { type: "string", description: "Observed behavior and the source that supports it." },
          status: { type: "string", enum: ["open", "fixed", "rejected", "deferred", "accepted-risk"] },
          disposition: { type: "string", description: "What was done and why. Required for a terminal status." },
          owner: { type: "string" },
          verified_by: { type: "string", description: "Independent check that closed the finding." },
        },
        required: ["id", "severity", "dimension", "file", "title", "evidence", "status"],
        additionalProperties: false,
      },
    },
  },
  required: ["action"],
  additionalProperties: false,
} as const

const LOOP_INPUT = {
  type: "object",
  properties: {
    action: {
      type: "string",
      enum: ["start", "append", "read", "finalize"],
      description:
        "start writes the baseline round; append adds an assessed round; read prints the ledger; finalize records the stop reason.",
    },
    run_id: { type: "string", description: "Run that owns the ledger (rig-challenge or rig-implement)." },
    reviewer: { type: "string", description: "Independent challenger identity for this round." },
    source_digest: { type: "string", description: "Digest the round assessed. Defaults to the run scope digest." },
    scope: {
      type: "string",
      enum: [...LOOP_SCOPES],
      description:
        "Review scope of this round: full covers the whole change, delta only code changed since the previous round. A round is compared only with the latest earlier round of the same scope; a delta round is never clean. Omit for an unscoped round.",
    },
    findings: {
      type: "array",
      items: {
        type: "object",
        properties: {
          signature: { type: "string", description: "Stable file plus normalized invariant, not a line number." },
          severity: { type: "string", enum: ["security", "critical", "high", "medium", "low", "nit"] },
          status: { type: "string", enum: ["open", "fixed", "rejected"] },
          found: {
            type: "string",
            description:
              "What was found. Required on every finding, open, fixed or rejected, unless it repeats its previous occurrence exactly.",
          },
          evidence: {
            type: "string",
            description:
              "Evidence read or run. Required under the same condition as found. Put unindented origin, generation, " +
              "invariant, class and component fields one per line before any probe: line, which begins quoted output.",
          },
          why: {
            type: "string",
            description: "Why it matters at its tier. Required under the same condition as found.",
          },
        },
        required: ["signature", "severity", "status"],
        additionalProperties: false,
      },
    },
    stop_reason: { type: "string", enum: [...STOP_REASONS], description: "Terminal reason. Required by finalize." },
    note: { type: "string", description: "Why the loop stopped, especially for non-convergence and authority stops." },
  },
  required: ["action"],
  additionalProperties: false,
} as const

const GRANT_INPUT = {
  type: "object",
  properties: {
    action: {
      type: "string",
      enum: ["status", "approve", "revoke"],
      description: "status reads the grant; approve records one after an explicit user answer; revoke removes it.",
    },
    confirm: {
      type: "string",
      description:
        "The user's literal Approve always answer after the plain-local-commit scope and exclusions were shown. Required by approve.",
    },
    scope_acknowledged: {
      type: "boolean",
      description:
        "True only when the user explicitly accepted that the grant excludes push, force, history rewrite, and destructive operations.",
    },
  },
  required: ["action"],
  additionalProperties: false,
} as const

const DISPATCH_INPUT = {
  type: "object",
  properties: {
    role: { type: "string", enum: [...ROLE_IDS], description: "Role card to inject into the child session." },
    task: { type: "string", description: "One bounded responsibility, with acceptance criteria." },
    paths: { ...strArray, description: "Paths the child may read, and may edit only when read_only is false." },
    read_only: {
      type: "boolean",
      description: "Defaults to true. Only rig-builder and rig-creator may write; other roles are always read-only.",
    },
    keep_session: { type: "boolean", description: "Keep the child session for inspection. Defaults to false." },
  },
  required: ["role", "task"],
  additionalProperties: false,
} as const

const DELEGATION_GATES = {
  type: "array",
  items: {
    type: "object",
    properties: {
      id: { type: "string", description: "Gate identifier." },
      status: { type: "string", enum: ["passed", "failed", "skipped"] },
    },
    required: ["id", "status"],
    additionalProperties: false,
  },
  description: "Parent gate results that correct the recorded outcome.",
} as const

const DELEGATION_FINDINGS = {
  type: "object",
  properties: {
    open: { type: "integer", minimum: 0 },
    blocking: { type: "integer", minimum: 0 },
  },
  required: ["open", "blocking"],
  additionalProperties: false,
  description: "Parent finding counts at correction time.",
} as const

const DELEGATION_INPUT = {
  type: "object",
  properties: {
    action: {
      type: "string",
      enum: ["delegate", "outcome", "status", "calibrate"],
      description:
        "delegate runs one scoped task on a roster model and records it; outcome corrects a recorded result; status summarizes the ledger; calibrate proposes roster changes without applying them.",
    },
    role: { type: "string", enum: [...ROLE_IDS], description: "Role card to inject. Required by delegate." },
    task: {
      type: "string",
      description: "One bounded responsibility, with acceptance criteria. Required by delegate.",
    },
    paths: { ...strArray, description: "Paths the child may read, and may edit only when read_only is false." },
    read_only: {
      type: "boolean",
      description: "Defaults to true. Only rig-builder and rig-creator may write; other roles are always read-only.",
    },
    model: {
      type: "string",
      description:
        "Roster entry provider/model[#variant]. Omit to route by task class; a model outside the roster is refused.",
    },
    task_class: { type: "string", enum: [...TASK_CLASSES], description: "Task fit that selects the roster model." },
    acceptance_check: {
      type: "string",
      description: "One-line acceptance check the child answers in its trailing envelope. Required by delegate.",
    },
    keep_session: { type: "boolean", description: "Keep the child session for inspection. Defaults to false." },
    delegation_id: { type: "string", description: "Delegation to correct. Required by outcome." },
    outcome: {
      type: "string",
      enum: ["pass", "fail", "blocked"],
      description: "Corrected effective outcome. Required by outcome; it never rewrites the stored report.",
    },
    gates: DELEGATION_GATES,
    findings: DELEGATION_FINDINGS,
    min_samples: {
      type: "integer",
      minimum: 1,
      description: "Calibration sample threshold per model and task class. Defaults to 3.",
    },
    since: { type: "string", description: "Calibration window start as an ISO timestamp." },
  },
  required: ["action"],
  additionalProperties: false,
} as const

const SCRIPT_INPUT = {
  type: "object",
  properties: {
    source: {
      type: "string",
      enum: ["run", "project", "plugin"],
      description:
        "run: the active run's scripts/ directory; project: scripts/, bin/ or tools/; plugin: the installed package's bin/ or scripts/.",
    },
    path: { type: "string", description: "Script file path inside the chosen source root." },
    interpreter: { type: "string", enum: [...INTERPRETERS], description: "Fixed interpreter used to run the file." },
    argv: {
      type: "array",
      items: { type: "string" },
      description: "Arguments after the script path; never a shell string.",
    },
    timeout_ms: { type: "number", description: "Bounded runtime, between 1000 and 3600000 milliseconds." },
  },
  required: ["source", "path", "interpreter"],
  additionalProperties: false,
} as const

const TRUST_INPUT = {
  type: "object",
  properties: {
    action: {
      type: "string",
      enum: ["approve", "status"],
      description: "approve records one commit; status lists records.",
    },
    commit: { type: "string", description: "Fetched PR head commit (40-hex); required by approve." },
    worktree: { type: "string", description: "Absolute review worktree path under <temp>/opencode/review-*." },
    ref: { type: "string", description: "The dedicated refs/rig-review/pr-<n>-<sha12> ref." },
    confirm: { type: "string", description: "The user's literal 'Trust this PR' answer; required by approve." },
  },
  required: ["action"],
  additionalProperties: false,
} as const

const SANDBOX_INPUT = {
  type: "object",
  properties: {
    worktree: { type: "string", description: "Absolute worktree to copy into the sandbox." },
    argv: {
      type: "array",
      items: { type: "string" },
      minItems: 1,
      description: "Command and arguments, never a shell string.",
    },
    timeout_ms: { type: "number", description: "Bounded runtime, between 1000 and 3600000 milliseconds." },
    network: { type: "boolean", description: "Opt in to container networking; the default is off." },
    image: { type: "string", description: "Pinned image overriding options.sandboxImage." },
  },
  required: ["worktree", "argv"],
  additionalProperties: false,
} as const

const REVIEW_PREPARE_INPUT = {
  type: "object",
  properties: {
    pr_number: { type: "integer", minimum: 1, description: "Pull request number." },
    pr_repo_url: {
      type: "string",
      description: "PR repository remote URL, literal, including for fork PRs.",
    },
    head_sha: { type: "string", description: "Observed PR head commit as 40 lowercase hex characters." },
    run_id: {
      type: "string",
      description:
        "Run that receives the receipt. Defaults to the active run; without one the receipt is stored under the artifact root.",
    },
  },
  required: ["pr_number", "pr_repo_url", "head_sha"],
  additionalProperties: false,
} as const

const DOCTOR_INPUT = {
  type: "object",
  properties: {
    action: {
      type: "string",
      enum: ["report", "clean", "assets"],
      description:
        "report is read-only; assets also curates shipped skill and role cards; clean removes stale run directories.",
    },
    confirm: { type: "boolean", description: "Required by clean: true after the user approves deleting stale runs." },
  },
  required: ["action"],
  additionalProperties: false,
} as const

export async function registerTools(deps: ToolDeps): Promise<Registration[]> {
  const { ctx, paths, options, resourcesDir } = deps
  const registrations: Registration[] = []
  const save = (run: RunRecord) => saveRun(paths, run)

  /** Resolve the active pointer before waiting. Only synchronous handlers may write under the lock. */
  function runWriter<T>(write: (raw: unknown, context: any) => T, createsRun = false) {
    return async (raw: unknown, context: any) => {
      const input = raw as { action: string; run_id?: string }
      if ((input.action === "start" && createsRun) || input.action === "inspect" || input.action === "read")
        return write(raw, context)
      const run = resolveRun(paths, context.sessionID, input.run_id)
      return withRunWrite(paths, run, () => write({ ...input, run_id: run.run_id }, context))
    }
  }

  // Concurrency ceiling for inline dispatch. Options are immutable per plugin
  // instance, so one counter is enough.
  let activeDispatches = 0
  const dispatchWaiters: Array<() => void> = []
  async function withDispatchSlot<T>(work: () => Promise<T>): Promise<T> {
    while (activeDispatches >= options.maxParallel) {
      await new Promise<void>((resolveWaiter) => dispatchWaiters.push(resolveWaiter))
    }
    activeDispatches += 1
    try {
      return await work()
    } finally {
      activeDispatches -= 1
      dispatchWaiters.shift()?.()
    }
  }

  const evidence = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_evidence",
      description:
        "Create and finalize an evidence run: bind scope bytes, record inputs and outputs, refresh edited source, and validate completion requirements for the owning skill.",
      input: EVIDENCE_INPUT,
      options: { codemode: true },
      execute: runWriter((raw: unknown, context: any) => {
        const input = raw as EvidenceInput

        if (input.action === "start") {
          if (!input.skill || !SKILL_IDS.includes(input.skill)) {
            throw new Error(`start requires skill: one of ${SKILL_IDS.join(", ")}`)
          }
          if (input.base !== undefined && !input.commit) throw new Error(BRANCH_SCOPE_MESSAGES.baseNeedsCommit)
          if (input.branch && (input.commit || input.skill === "rig-release" || input.trivial_plan?.trim()))
            throw new Error(BRANCH_SCOPE_MESSAGES.branchNeedsWorkingTree)
          if (input.skill === "rig-release") {
            if (input.commit) throw new Error("rig-release gates require a working-tree scope")
            assertPinnedHead(paths.projectRoot, input.release_head)
          }
          let scopePaths = input.paths ?? []
          let trivialOwned: string[] | undefined
          if (input.skill === "rig-implement" && input.trivial_plan?.trim()) {
            if (input.plan_path || input.plan_run_id)
              throw new Error("choose a trivial_plan or a reviewed plan, not both")
            if (input.commit)
              throw new Error("a trivial run binds working-tree bytes; pass a frozen plan for commit evidence")
            const problems = miniPlanProblems(input.trivial_plan)
            if (problems.length > 0)
              throw new Error(
                `trivial_plan is not a valid mini-plan: ${problems.join("; ")}. Expected {"goal","owned_paths","acceptance_check","feasibility"} with at most ${MAX_MINI_PLAN_PATHS} owned paths.`,
              )
            const miniPlan = parseMiniPlan(input.trivial_plan)!
            const normalize = (path: string) =>
              relative(paths.projectRoot, resolveInsideProject(paths.projectRoot, path)).split(sep).join("/") || "."
            trivialOwned = miniPlan.owned_paths.map(normalize)
            if (scopePaths.length > 0) {
              const supplied = scopePaths.map(normalize).sort().join("\n")
              if (supplied !== [...trivialOwned].sort().join("\n"))
                throw new Error(
                  "a trivial run is scoped by its mini-plan owned_paths; pass exactly those paths or none at all",
                )
            }
            scopePaths = trivialOwned
            const artifactRoot = relative(paths.projectRoot, paths.artifactRoot).split(sep).join("/").toLowerCase()
            const realArtifactRoot = existsSync(paths.artifactRoot)
              ? realpathSync.native(paths.artifactRoot).toLowerCase()
              : ""
            const gitDirs = [resolve(paths.projectRoot, ".git"), resolveGitCommonDir(paths.projectRoot)]
              .filter((value): value is string => value !== undefined && existsSync(value))
              .map((value) => realpathSync.native(value))
            for (const path of trivialOwned) {
              const lowered = path.toLowerCase()
              const absolute = resolveInsideProject(paths.projectRoot, path)
              const stat = lstatSync(absolute, { throwIfNoEntry: false })
              const real = physicalAncestor(paths.projectRoot, path).toLowerCase()
              if (
                lowered === artifactRoot ||
                lowered.startsWith(`${artifactRoot}/`) ||
                (real &&
                  realArtifactRoot.length > 0 &&
                  (real === realArtifactRoot || real.startsWith(`${realArtifactRoot}${sep}`)))
              )
                throw new Error(`owned path must be project source, not a run artifact: ${path}`)
              if (stat?.isSymbolicLink())
                throw new Error(`owned path must be a regular file, not a symbolic link: ${path}`)
              if (
                real &&
                gitDirs.some((dir) => {
                  const loweredDir = dir.toLowerCase()
                  return real === loweredDir || real.startsWith(`${loweredDir}${sep}`)
                })
              )
                throw new Error(`owned path must not touch VCS internals: ${path}`)
              if (stat?.isDirectory()) throw new Error(`owned path must name a file, not a directory: ${path}`)
              if (stat && stat.nlink > 1) throw new Error(`owned path must not be a hard link: ${path}`)
              if (stat && !stat.isFile())
                throw new Error(`owned path must be a regular file, not a pipe, socket or device: ${path}`)
              if (stat && lineHashes(absolute) === undefined)
                throw new Error(`owned path must be a small regular text file: ${path}`)
            }
          }
          const branch = input.branch ? branchBase(paths.projectRoot) : undefined
          const collected = trivialOwned
            ? trivialScope(paths.projectRoot, trivialOwned)
            : input.commit
              ? collectCommitScope(paths.projectRoot, input.commit, scopePaths, input.base)
              : collectScope(paths.projectRoot, scopePaths, branch?.base)
          const scope = branch?.base && branch.ref ? { ...collected, base_ref: branch.ref } : collected
          let plan: RunRecord["plan"]
          if (input.plan_path) {
            const absolute = resolveInsideProject(paths.projectRoot, input.plan_path)
            if (!existsSync(absolute)) throw new Error(`plan does not exist: ${input.plan_path}`)
            plan = { path: input.plan_path, digest: sha256File(absolute) }
          }
          if (input.skill === "rig-implement" && !input.trivial_plan?.trim()) {
            if (!input.plan_run_id || !input.plan_path)
              throw new Error(
                "implementation starts from a frozen plan (plan_path and plan_run_id) or a structured trivial_plan; use rig-plan for anything larger",
              )
            plan = reviewedPlan(paths, context.sessionID, input.plan_run_id, input.plan_path)
          }
          if (plan && (input.skill === "rig-plan" || input.skill === "rig-implement")) {
            assertPlanTree(paths, plan.path, "start")
          }
          let source: Pick<RunRecord, "source_run_id" | "source_findings"> = {}
          if (input.skill === "code-remediate") {
            if (!input.source_run_id) throw new Error("remediation start requires source_run_id")
            const inventory = sourceInventory(paths, context.sessionID, input.source_run_id)
            source = {
              source_run_id: inventory.run.run_id,
              source_findings: {
                digest: inventory.run.findings!.digest,
                ids: inventory.document.findings.map((finding) => finding.id),
              },
            }
          }
          if (input.skill === "rig-release") {
            assertPinnedHead(paths.projectRoot, input.release_head)
            if (scope.base !== input.release_head)
              throw new Error("pinned release HEAD changed during scope collection")
          }
          if (input.gate_exemption !== undefined && !input.gate_exemption.trim())
            throw new Error("gate_exemption requires a reason and manual substitute")
          const run = createRun(paths, { skill: input.skill, scope, ...(plan ? { plan } : {}) })
          const baseline = trivialOwned
            ? {
                lineHashes: Object.fromEntries(
                  trivialOwned.map((path) => {
                    const absolute = resolveInsideProject(paths.projectRoot, path)
                    return [path, existsSync(absolute) ? (lineHashes(absolute) ?? []) : []]
                  }),
                ),
              }
            : undefined
          const created: RunRecord = {
            ...run,
            ...(branch?.note ? { limits: [...run.limits, branch.note] } : {}),
            ...source,
            ...(input.trivial_plan?.trim() ? { trivial_plan: input.trivial_plan.trim() } : {}),
            ...(input.gate_exemption ? { gate_exemption: input.gate_exemption.trim() } : {}),
          }
          try {
            if (requirementsForRun(created).gates) {
              const specs = applicableGates(paths, created, options)
              if (created.gate_exemption && specs.length)
                throw new Error("gate_exemption cannot replace applicable configured gates")
              appendJournal(paths, created, { event: "gates.required", ids: specs.map((spec) => spec.id) })
            }
            save(created)
            rememberRun(paths.artifactRoot, context.sessionID, { runId: created.run_id, skill: created.skill })
            if (baseline)
              writeJsonAtomic(join(paths.runsRoot, created.skill, created.run_id, "trivial-baseline.json"), baseline)
          } catch (error) {
            save({ ...created, status: "failed", stop_reason: "session registration failed" })
            throw error
          }
          return {
            content: `Run started.\n${runSummary(created)}\n\nScope entries: ${created.scope.entries.length}`,
            metadata: { run_id: created.run_id, scope_digest: created.scope.digest },
          }
        }

        const run = resolveRun(paths, context.sessionID, input.run_id)

        if (input.action === "inspect") {
          return { content: json(run), metadata: { run_id: run.run_id } }
        }
        const checkReleaseHead = () => {
          if (run.skill === "rig-release") assertPinnedHead(paths.projectRoot, run.scope.base)
        }
        checkReleaseHead()

        if (input.action === "refresh") {
          assertOwnedPathsSafe(paths, run)
          if (run.status === "completed" || run.status === "failed") {
            throw new Error(`cannot refresh a run with status '${run.status}'`)
          }
          if (run.loop && run.loop.stop_reason !== "converged") {
            throw new Error(
              `cannot refresh a run whose loop stopped with '${run.loop.stop_reason}'; a replacement run is needed`,
            )
          }
          if (!input.message?.trim()) throw new Error("refresh requires message: the reason source was recollected")
          if (run.scope.commit) throw new Error("a commit scope is immutable and cannot be refreshed")
          const previous = run.scope.digest
          const next = refreshScope(paths.projectRoot, run.scope)
          checkReleaseHead()
          const updated: RunRecord = {
            ...run,
            status: "in_progress",
            scope: next,
          }
          if (next.digest !== previous) {
            delete updated.review
            delete updated.findings
            if (run.skill === "rig-release") updated.outputs = []
          }
          // A finalized ledger cannot be appended to, so archive it and let the
          // next challenge start a fresh one; an in-progress ledger keeps
          // appending because its rounds remain the honest history.
          if (run.loop?.stop_reason && next.digest !== previous) {
            const ledger = join(paths.runsRoot, run.skill, run.run_id, "loop.jsonl")
            if (existsSync(ledger)) renameSync(ledger, `${ledger}.${Date.now()}.closed`)
            delete updated.loop
          }
          if (requirementsForRun(updated).gates) {
            const specs = applicableGates(paths, updated, options)
            if (specs.length) delete updated.gate_exemption
            appendJournal(paths, updated, {
              event: "gates.required",
              ids: specs.map((spec) => spec.id),
            })
          }
          appendJournal(paths, updated, {
            event: "scope.refresh",
            previous_status: run.status,
            status: updated.status,
            previous_digest: previous,
            scope_digest: next.digest,
            reason: input.message,
          })
          save(updated)
          rememberRun(paths.artifactRoot, context.sessionID, { runId: run.run_id, skill: run.skill })
          return {
            content: `Scope refreshed.\nprevious_digest: ${previous}\ncurrent_digest: ${next.digest}\nentries: ${next.entries.length}\nreason: ${input.message}`,
            metadata: { run_id: run.run_id, scope_digest: next.digest },
          }
        }

        if (input.action === "record") {
          requireInProgress(run)
          assertOwnedPathsSafe(paths, run)
          const outputRecords = fileRecords(paths.projectRoot, input.outputs ?? [], true)
          const outside = outputRecords
            .filter((record) => !insideScope(paths.projectRoot, record.path, run.scope.paths))
            .map((record) => record.path)
          if (run.skill === "rig-implement" && run.scope.paths.length > 0 && outside.length > 0)
            throw new Error(
              `recorded outputs outside the run scope: ${outside.join(", ")}; the run certifies only its declared paths`,
            )
          if (input.reviewer !== undefined && !input.reviewer.trim())
            throw new Error("reviewer identity must be nonblank")
          if (
            run.gate_exemption &&
            input.decision &&
            /^manual (?:acceptance )?check (passed|failed)\b/i.test(input.decision.trim())
          )
            assertExecutionCheckout(paths, run.scope)
          if ((input.reviewer || (run.gate_exemption && input.decision)) && detectDrift(paths.projectRoot, run.scope)) {
            throw new Error(
              "source changed after the recorded scope; refresh the scope before recording independent review so the reviewer evidence binds to current bytes",
            )
          }
          let plan = run.plan
          if (input.plan_path) {
            if (run.skill === "rig-implement")
              throw new Error("an implementation plan is frozen at start; begin a replacement run to change it")
            const absolute = resolveInsideProject(paths.projectRoot, input.plan_path)
            if (!existsSync(absolute)) throw new Error(`plan does not exist: ${input.plan_path}`)
            plan = { path: input.plan_path, digest: sha256File(absolute) }
          }
          if (run.skill === "rig-plan" && input.reviewer && !input.plan_digest?.trim()) {
            throw new Error("recording plan review requires plan_digest: the exact bytes the reviewer assessed")
          }
          if (run.skill === "rig-plan" && input.plan_path) {
            assertPlanTree(paths, input.plan_path, "record")
          }
          const updated: RunRecord = {
            ...run,
            ...(plan ? { plan } : {}),
            inputs: [...run.inputs, ...fileRecords(paths.projectRoot, input.inputs ?? [])],
            outputs: [...run.outputs, ...outputRecords],
            limits: [...run.limits, ...(input.limits ?? [])],
            confidence: input.confidence ?? run.confidence,
            ...(input.reviewer
              ? {
                  review: {
                    run_id: run.run_id,
                    reviewer: input.reviewer.trim(),
                    source_digest: run.scope.digest,
                    ...(run.skill === "rig-plan" ? { plan_digest: input.plan_digest } : {}),
                  },
                }
              : {}),
          }
          checkReleaseHead()
          save(updated)
          if (input.decision) {
            appendJournal(paths, updated, {
              event: "decision",
              text: input.decision,
              source_digest: gateSourceDigest(run, paths.projectRoot),
            })
          }
          return {
            content: `Recorded.\n${runSummary(updated)}\ninputs: ${updated.inputs.length}\noutputs: ${updated.outputs.length}\nlimits: ${updated.limits.length}`,
            metadata: { run_id: updated.run_id },
          }
        }

        // Avoid even a stale status transition until all in-flight checks have published.
        const directory = join(paths.runsRoot, run.skill, run.run_id)
        if (readdirSync(directory).some((file) => file.startsWith(".checking-")))
          return {
            content: "FINALIZE FAILED: verification checks are still outstanding",
            metadata: { run_id: run.run_id, ok: false, status: run.status },
          }
        let binding: GateBinding | undefined
        let manualPassed = false
        let packageVerified = false
        let drift = false
        let planDigest: string | undefined
        let sourceDigest: string | undefined
        let actualFindings: readonly Finding[] | undefined
        const bindingProblems: string[] = []
        const severeIds = new Set<string>()
        const loopSignatures: string[] = []
        try {
          assertOwnedPathsSafe(paths, run)
          drift = detectDrift(paths.projectRoot, run.scope)
          if (run.plan) {
            planDigest = sha256File(resolveInsideProject(paths.projectRoot, run.plan.path))
            if (run.skill === "rig-implement") {
              if (!run.plan.run_id) throw new Error("implementation plan provenance is missing")
              const current = reviewedPlan(paths, context.sessionID, run.plan.run_id, run.plan.path)
              if (current.digest !== run.plan.digest) throw new Error("implementation plan binding changed")
            }
            if (run.skill === "rig-plan") {
              const text = readFileSync(resolveInsideProject(paths.projectRoot, run.plan.path), "utf8")
              const lines = text.split(/\r?\n/)
              const start = lines.findIndex((line) => /^##\s+Challenge rounds\s*$/.test(line))
              const end = start < 0 ? -1 : lines.findIndex((line, index) => index > start && /^##\s/.test(line))
              const body =
                start < 0
                  ? ""
                  : lines
                      .slice(start + 1, end < 0 ? undefined : end)
                      .join("\n")
                      .trim()
              if (!body)
                throw new Error("plan has no Challenge rounds section; record the challenged rounds before finalizing")
            }
          }
          if (run.skill === "code-remediate" && run.source_run_id) {
            const inventory = sourceInventory(paths, context.sessionID, run.source_run_id)
            sourceDigest = inventory.run.findings!.digest
            if (
              run.source_findings &&
              json([...run.source_findings.ids].sort()) !==
                json(inventory.document.findings.map((finding) => finding.id).sort())
            ) {
              throw new Error("source findings inventory IDs changed")
            }
          }
          if (run.findings) actualFindings = readFindings(paths, run).findings
          if (requirementsForRun(run).gates) {
            assertExecutionCheckout(paths, run.scope)
            const specs = applicableGates(paths, run, options)
            binding = { digest: gateSourceDigest(run, paths.projectRoot), ids: specs.map((spec) => spec.id) }
            let boundIds: string[] = []
            for (const line of readLines(join(directory, "journal.jsonl"))) {
              const entry = JSON.parse(line)
              if (entry.run_id !== run.run_id) continue
              if (entry.event === "gates.required") boundIds = entry.ids
              if (entry.event === "challenge.severe") for (const id of entry.ids) severeIds.add(id)
              if (
                entry.event === "decision" &&
                entry.source_digest === binding.digest &&
                /^manual (?:acceptance )?check (passed|failed)\b/i.test(entry.text.trim())
              )
                manualPassed = /^manual (?:acceptance )?check passed\b/i.test(entry.text.trim())
            }
            bindingProblems.push(...verificationProblems(paths, run, options, boundIds, specs, binding))
            if (run.skill === "rig-release") packageVerified = verifiedPackage(paths, run)
            if (run.skill === "rig-implement" && run.plan) {
              const rounds = readLoop(join(directory, "loop.jsonl"))
              const last = latestRecord(rounds)
              if (last && !run.loop)
                bindingProblems.push("challenge loop is outstanding; finish rig_loop before finalizing")
              if (
                run.loop &&
                (!last ||
                  last.run_id !== run.run_id ||
                  last.source_digest !== run.scope.digest ||
                  last.stop_reason !== run.loop.stop_reason)
              )
                bindingProblems.push("challenge ledger does not match the current run and scope")
              for (const round of rounds)
                for (const finding of round.findings)
                  if (["high", "critical", "security"].includes(finding.severity)) severeIds.add(finding.signature)
              for (const finding of last?.findings ?? [])
                if ((finding.status === "fixed" || finding.status === "rejected") && finding.evidence?.trim())
                  loopSignatures.push(finding.signature)
            }
          }
        } catch (error) {
          bindingProblems.push(error instanceof Error ? error.message : String(error))
        }
        let measurement: ReturnType<typeof measureTrivial>
        try {
          measurement =
            run.skill === "rig-implement" && run.trivial_plan?.trim() && !run.plan
              ? measureTrivial(paths, run)
              : undefined
        } catch (error) {
          bindingProblems.push(error instanceof Error ? error.message : String(error))
        }
        const extraLimits: string[] = []
        if (measurement) {
          if (measurement.unmeasured.length > 0)
            extraLimits.push(
              `trivial change not measured for: ${measurement.unmeasured.join(", ")} (binary, oversized or unreadable)`,
            )
          if (measurement.lines > MAX_MINI_PLAN_LINES || measurement.files > MAX_MINI_PLAN_PATHS)
            extraLimits.push(
              `measured trivial change is ${measurement.lines} lines across ${measurement.files} files, above the ${MAX_MINI_PLAN_LINES}-line / ${MAX_MINI_PLAN_PATHS}-file guideline; use rig-plan for work this size`,
            )
        }
        const finalRun = extraLimits.length > 0 ? { ...run, limits: [...run.limits, ...extraLimits] } : run
        const checked = finalizeRun(finalRun, {
          drift,
          plan_digest: planDigest,
          source_findings_digest: sourceDigest,
          findings: actualFindings,
          loop_signatures: loopSignatures,
          severe_ids: [...severeIds],
          binding,
          manual_passed: manualPassed,
          package_verified: packageVerified,
        })
        const result = bindingProblems.length
          ? {
              ...checked,
              ok: false,
              status: checked.ok ? ("in_progress" as const) : checked.status,
              problems: [...checked.problems, ...bindingProblems],
            }
          : checked
        checkReleaseHead()
        if (!result.ok) {
          const failed: RunRecord = { ...run, status: result.status }
          if (run.status === "in_progress") save(failed)
          return {
            content: [
              `FINALIZE FAILED (status: ${result.status})`,
              ...result.problems.map((problem) => `- ${problem}`),
              run.loop && run.loop.stop_reason !== "converged"
                ? "A recorded non-converged loop stop cannot be reopened; a replacement run is needed."
                : drift
                  ? `Source changed after the last recorded scope. Call rig_evidence action=refresh run_id=${run.run_id} with a reason, then rerun gates and required review.`
                  : result.status === "blocked"
                    ? "The challenge loop blocks completion; a replacement run is needed."
                    : "",
            ]
              .filter(Boolean)
              .join("\n"),
            metadata: { run_id: run.run_id, ok: false, status: result.status },
          }
        }
        const completed: RunRecord = { ...finalRun, status: "completed" }
        const reportPath = writeReport(paths, completed, measurement ?? undefined, binding)
        const withReport: RunRecord = { ...completed, report_path: reportPath }
        save(withReport)
        const measured = measurement
          ? `\n\nMeasured change: ${measurement.lines} line(s) across ${measurement.files} file(s) from the start bytes${measurement.unmeasured.length ? `; not measured: ${measurement.unmeasured.join(", ")}` : ""}`
          : ""
        return {
          content: `Run completed.\n${runSummary(withReport)}\nreport: ${reportPath}${measured}\n\n${gateTable(withReport, binding)}`,
          metadata: { run_id: run.run_id, ok: true, report_path: reportPath },
        }
      }, true),
    })
  })
  registrations.push(evidence)

  const gate = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_gate",
      description:
        "Detect and run the project's configured gates, record real exit codes and log digests, and store receipts on a run. Never invents a command.",
      input: GATE_INPUT,
      options: { codemode: true },
      execute: async (raw: unknown, context: any) => {
        const input = raw as GateInput
        if (input.action === "detect") {
          const specs = detectGates(paths.projectRoot, options.gates)
          if (specs.length === 0) {
            return {
              content:
                "No configured gates detected. Do not invent one: configure a gate or record rig_evidence gate_exemption with the manual check that replaces it.",
              metadata: { gates: [] },
            }
          }
          return {
            content: specs.map((spec) => `${spec.id}\t${spec.command}\t(${spec.source})`).join("\n"),
            metadata: { gates: specs.map((spec) => spec.id) },
          }
        }

        if (input.action !== "run") throw new Error(`unknown gate action: ${String(input.action)}`)
        if (options.execution === "all-sandbox") throw new Error("all-sandbox requires rig_sandbox for gate execution")
        let run = resolveRun(paths, context.sessionID, input.run_id)
        requireInProgress(run)
        assertOwnedPathsSafe(paths, run)
        const checkHead = executionGuard(paths, run)
        const specs = applicableGates(paths, run, options)
        if (specs.length === 0) {
          throw new Error("no configured gates detected; record gate_exemption instead of inventing a command")
        }
        const selected = selectGates(specs, input.names)
        const fullScope = run.scope.entries.map((entry) => entry.path)
        const files = input.files ?? fullScope
        const partial = selected.some((spec) => gateCommand(spec, files) !== gateCommand(spec, fullScope))
        for (const spec of selected) {
          if (spec.needsFiles && files.length === 0) {
            throw new Error(`gate '${spec.id}' needs files, but the run scope is empty`)
          }
        }

        if (detectDrift(paths.projectRoot, run.scope)) {
          throw new Error("source changed after the recorded scope; refresh the scope before running gates")
        }
        const approvedScope = run.scope
        const approvedDigest = gateSourceDigest(run, paths.projectRoot)
        return duringVerification(paths, run, async (batch) => {
          await ctx.permission.assert({
            sessionID: context.sessionID,
            agent: context.agent,
            source: { type: "tool", messageID: context.messageID, id: context.id },
            action: "shell",
            resources: selected.map((spec) => gateCommand(spec, files)),
            metadata: { gates: selected.map((spec) => spec.id) },
          })

          run = loadRun(paths, run.skill, run.run_id)
          requireInProgress(run)
          checkHead()
          if (
            detectDrift(paths.projectRoot, approvedScope) ||
            gateSourceDigest(run, paths.projectRoot) !== approvedDigest
          )
            throw new Error("run scope changed during approval; refresh the scope and request gate approval again")
          const timeout = input.timeout_ms ?? options.gateTimeoutMs
          const directory = ensureDir(join(paths.runsRoot, run.skill, run.run_id, "gates"))
          let drift = false
          for (const spec of selected) {
            const result = await runGate(spec, paths.projectRoot, files, timeout, directory)
            batch.samples.push({ ...result.receipt, log_path: result.log_path })
            checkHead()
            // Retain intermediate drift even if a later gate restores the original bytes.
            drift =
              detectDrift(paths.projectRoot, run.scope) ||
              gateSourceDigest(run, paths.projectRoot) !== approvedDigest ||
              drift
          }
          // A rewriting batch may validate different bytes in each gate. Preserve
          // its samples without certifying any scope, including a later reversion.
          const updated = await batch.publish(drift || partial ? undefined : approvedDigest)
          const binding = { digest: gateSourceDigest(updated, paths.projectRoot), ids: specs.map((spec) => spec.id) }
          drift ||= binding.digest !== approvedDigest
          const failed = currentGateReceipts(updated, binding).filter((receipt) => receipt.status === "failed")
          return {
            content: [
              gateTable(updated, binding),
              "",
              drift
                ? "Source changed while gates ran. Receipts do not certify a source digest; refresh the scope and rerun gates."
                : partial
                  ? "The file selection differs from the full scope. Rerun without a files override before finalization."
                  : failed.length === 0
                    ? "All recorded gates passed."
                    : `FAILED: ${failed.map((receipt) => receipt.id).join(", ")}. Fix the cause and rerun the same gate; do not retry unchanged.`,
            ].join("\n"),
            metadata: { run_id: run.run_id, failed: failed.map((receipt) => receipt.id) },
          }
        })
      },
    })
  })
  registrations.push(gate)

  const findings = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_findings",
      description:
        "Write or read a validated findings inventory with bucket accounting. Findings are untrusted until verified against source; every finding must end in one terminal bucket. For code-review, correctness is mandatory and axes/aspects must be recorded with coverage.",
      input: FINDINGS_INPUT,
      options: { codemode: true },
      execute: runWriter((raw: unknown, context: any) => {
        const input = raw as FindingsInput
        const run = resolveRun(paths, context.sessionID, input.run_id)
        const directory = join(paths.runsRoot, run.skill, run.run_id)
        const path = join(directory, "findings.json")
        const stored = readJsonIfExists<FindingsDocument>(path)
        // A refreshed scope invalidates the inventory: merging it would re-certify
        // findings and coverage that describe different bytes.
        const existing = stored?.target_digest === run.scope.digest ? stored : undefined

        if (input.action === "read") {
          if (!existing)
            throw new Error(
              stored
                ? `findings artifact describes bytes that no longer match the current scope; rewrite it for the current scope`
                : `no findings artifact for run ${run.run_id}`,
            )
          return { content: json(readFindings(paths, run)), metadata: { run_id: run.run_id } }
        }

        requireInProgress(run)
        if (run.skill === "code-remediate") {
          if (!input.source_run_id || input.source_run_id !== run.source_run_id) {
            throw new Error("remediation write requires the source_run_id bound at start")
          }
          const source = sourceInventory(paths, context.sessionID, input.source_run_id)
          if (source.run.findings!.digest !== run.source_findings?.digest) {
            throw new Error("source findings changed after remediation start; begin a replacement run")
          }
        }
        if (!input.findings)
          throw new Error("write requires findings: an array, empty only when review genuinely found nothing")
        const incoming = validateFindings(input.findings)
        const rawAxes = (input.axes ?? input.aspects ?? existing?.axes ?? []) as readonly string[]
        if (run.skill === "code-review" && rawAxes.length === 0)
          throw new Error("write requires axes/aspects: the review axes that actually ran (include 'correctness')")
        const normalizedAxes = [...new Set(rawAxes.map((a) => String(a).trim().toLowerCase()))].filter(Boolean)
        const allowed = new Set(["correctness", "security", "tests", "api", "performance", "docs", "data"])
        for (const axis of normalizedAxes) {
          if (!allowed.has(axis)) {
            throw new Error(
              `unknown review axis/aspect '${axis}'; allowed: correctness, security, tests, api, performance, docs, data`,
            )
          }
        }
        if (run.skill === "code-review" && normalizedAxes.length === 0)
          throw new Error("write requires axes/aspects: the review axes that actually ran (include 'correctness')")
        if (run.skill === "code-review" && !normalizedAxes.includes("correctness")) {
          throw new Error(
            "code-review requires correctness axis/aspect (must run correctness review). Add 'correctness' to axes or aspects.",
          )
        }
        const coverage = (input.coverage ?? existing?.coverage ?? []).map((area) => area.trim())
        if (coverage.some((area) => !area)) throw new Error("review coverage entries cannot be blank")
        if (run.skill === "code-review" && coverage.length === 0)
          throw new Error("write requires coverage: the files or areas actually reviewed")
        if (run.skill === "code-review" && normalizedAxes.includes("correctness") && coverage.length === 0) {
          throw new Error(
            "code-review with correctness axis requires non-empty coverage of files/areas actually inspected",
          )
        }
        if (run.skill === "code-review" && !input.reviewer?.trim()) {
          throw new Error("a code-review findings write requires reviewer: the independent reviewer identity")
        }
        if (run.skill === "rig-implement" && !input.reviewer?.trim()) {
          throw new Error("a final-challenge findings write requires reviewer: the independent challenger identity")
        }
        if (run.skill === "code-review" && detectDrift(paths.projectRoot, run.scope)) {
          throw new Error(
            "source changed after the review scope was recorded; start a new review run instead of certifying changed bytes",
          )
        }

        for (const finding of incoming) {
          if (finding.status !== "open" && !finding.disposition) {
            throw new Error(`finding ${finding.id} is '${finding.status}' without a disposition`)
          }
        }

        const merged = mergeFindings(existing?.findings ?? [], incoming)
        const document: FindingsDocument = {
          schema: 1,
          run_id: run.run_id,
          target_digest: run.scope.digest,
          axes: normalizedAxes,
          coverage,
          findings: merged,
          ...(run.source_run_id
            ? { source_run_id: run.source_run_id, source_digest: run.source_findings?.digest }
            : {}),
        }
        ensureDir(directory)
        if (run.skill === "rig-implement" && run.plan) {
          const ids = incoming
            .filter(
              (finding) => ["security", "critical", "high"].includes(finding.severity) && finding.status !== "rejected",
            )
            .map((finding) => finding.id)
          if (ids.length) appendJournal(paths, run, { event: "challenge.severe", ids })
        }
        writeJsonAtomic(path, document)

        const summary = findingsSummary(path, merged)
        const updated: RunRecord = {
          ...run,
          findings: summary,
          ...((run.skill === "code-review" || run.skill === "rig-implement") && input.reviewer
            ? { review: { run_id: run.run_id, reviewer: input.reviewer.trim(), source_digest: run.scope.digest } }
            : {}),
        }
        save(updated)

        return {
          content: [
            `Findings written: ${path}`,
            `axes: ${normalizedAxes.join(", ")}`,
            `coverage: ${coverage.length} area(s)`,
            `counts: open ${summary.open}, fixed ${summary.fixed}, rejected ${summary.rejected}, deferred ${summary.deferred}, accepted-risk ${summary.accepted_risk}`,
          ].join("\n"),
          metadata: { run_id: run.run_id, open: summary.open },
        }
      }),
    })
  })
  registrations.push(findings)

  const loop = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_loop",
      description:
        "Drive the adversarial convergence ledger: append scored rounds, print the old+new progress table, and finalize with a validated stop reason.",
      input: LOOP_INPUT,
      options: { codemode: true },
      execute: runWriter((raw: unknown, context: any) => {
        const input = raw as LoopInput
        const run = resolveRun(paths, context.sessionID, input.run_id)
        if (run.skill !== "rig-challenge" && run.skill !== "rig-implement")
          throw new Error("rig_loop operates on a rig-challenge or rig-implement run")
        const path = join(paths.runsRoot, run.skill, run.run_id, "loop.jsonl")
        const records = readLoop(path)

        if (input.action === "read") {
          const rows = progress(records)
          return {
            content: [
              `Rounds: ${rows.length}`,
              renderProgressTable(rows),
              rows.length ? renderLongUnresolved(longUnresolved(path, records)) : "",
              json(rows),
            ]
              .filter(Boolean)
              .join("\n\n"),
            metadata: { run_id: run.run_id, rounds: rows.length },
          }
        }

        if (input.action === "start") {
          requireInProgress(run)
          if (records.length > 0) throw new Error("loop already started; use action=append")
          const reviewer = requireReviewer(input.reviewer)
          const findingList = validateLoopFindings(input.findings)
          validateFindingEntries(findingList, undefined)
          const residue = score(findingList)
          appendLoopRecord(path, {
            schema: LOOP_SCHEMA,
            run_id: run.run_id,
            round: 1,
            reviewer,
            source_digest: input.source_digest ?? run.scope.digest,
            ...(input.scope ? { scope: input.scope } : {}),
            findings: findingList,
            weighted: residue.weighted,
          })
          const recorded = readLoop(path)
          const rows = progress(recorded)
          return {
            content: [
              `Baseline recorded. Weighted score W0 = ${residue.weighted}.`,
              renderProgressTable(rows),
              renderLongUnresolved(longUnresolved(path, recorded)),
            ].join("\n\n"),
            metadata: { run_id: run.run_id, weighted: residue.weighted },
          }
        }

        if (input.action === "append") {
          requireInProgress(run)
          const last = latestRecord(records)
          if (!last) throw new Error("loop not started; use action=start for the baseline round")
          if (last.stop_reason && run.loop) throw new Error(`loop already finalized with '${last.stop_reason}'`)
          const reviewer = requireReviewer(input.reviewer)
          if (input.findings === undefined)
            throw new Error("append requires findings: every prior signature must be assessed")
          const findingList = validateLoopFindings(input.findings)
          const assessed = new Set(findingList.map((finding) => finding.signature))
          const missing = last.findings
            .map((finding) => finding.signature)
            .filter((signature) => !assessed.has(signature))
          if (missing.length > 0) throw new Error(`re-assessment must address prior signatures: ${missing.join(", ")}`)
          validateFindingEntries(findingList, last)
          const residue = score(findingList)
          const next = {
            schema: LOOP_SCHEMA,
            run_id: run.run_id,
            round: last.round + 1,
            reviewer,
            source_digest: input.source_digest ?? run.scope.digest,
            ...(input.scope ? { scope: input.scope } : {}),
            findings: findingList,
            weighted: residue.weighted,
          }
          const rows = progress([...records, next])
          appendLoopRecord(path, next)
          const decision = convergence(rows)
          return {
            content: [
              `Round ${last.round + 1} recorded. Weighted score = ${residue.weighted}.`,
              renderProgressTable(rows),
              renderLongUnresolved(longUnresolved(path, [...records, next])),
              `Convergence: ${decision.converged ? "yes" : "no"}${decision.stop ? ` (${decision.stop})` : ""} — ${decision.reason}`,
            ].join("\n\n"),
            metadata: { run_id: run.run_id, weighted: residue.weighted, converged: decision.converged },
          }
        }

        // finalize
        requireInProgress(run)
        if (!input.stop_reason) throw new Error(`finalize requires stop_reason: one of ${STOP_REASONS.join(", ")}`)
        const last = latestRecord(records)
        if (!last) throw new Error("loop not started; cannot finalize")
        const reviewer = input.stop_reason === "unavailable-reviewer" ? last.reviewer : requireReviewer(input.reviewer)
        if (last.stop_reason) throw new Error(`loop already finalized with '${last.stop_reason}'`)
        const rows = progress(records)
        const decision = convergence(rows)
        validateStop(input.stop_reason, decision, rows.length, options.maxLoopRounds, input.note)
        if (input.stop_reason !== "drift" && !run.scope.commit && detectDrift(paths.projectRoot, run.scope)) {
          throw new Error(
            "source changed after the recorded scope; refresh and run one more assessed round before finalizing the loop",
          )
        }
        if (input.stop_reason !== "drift" && last.source_digest !== run.scope.digest) {
          throw new Error(
            `the last round assessed ${last.source_digest} but the current scope is ${run.scope.digest}; refresh and append a re-assessment first`,
          )
        }
        const residue = score(last.findings)
        if (input.stop_reason === "converged" && (residue.security > 0 || residue.critical > 0)) {
          throw new Error(
            `cannot finalize with ${residue.security} security and ${residue.critical} critical finding(s) open`,
          )
        }
        if (input.stop_reason === "converged" && run.skill === "rig-implement") {
          const openHigh = last.findings.filter((finding) => finding.severity === "high" && finding.status === "open")
          if (openHigh.length > 0)
            throw new Error(
              `cannot converge an implementation loop with ${openHigh.length} open high finding(s): ${openHigh
                .map((finding) => finding.signature)
                .join(", ")}`,
            )
        }
        appendLoopRecord(path, {
          schema: last.schema,
          run_id: run.run_id,
          round: last.round,
          reviewer,
          source_digest: last.source_digest,
          findings: last.findings,
          weighted: residue.weighted,
          stop_reason: input.stop_reason,
          ...(input.note ? { note: input.note } : {}),
        })
        const updated: RunRecord = {
          ...run,
          ...(input.stop_reason !== "unavailable-reviewer"
            ? { review: { run_id: run.run_id, reviewer, source_digest: last.source_digest } }
            : {}),
          loop: {
            path,
            rounds: rows.length,
            weighted: residue.weighted,
            stop_reason: input.stop_reason,
            open_security: residue.security,
            open_critical: residue.critical,
          },
        }
        save(updated)
        return {
          content: [
            `Loop finalized: ${input.stop_reason}. Weighted score = ${residue.weighted}.`,
            renderProgressTable(rows),
            input.stop_reason === "converged" ? "Converged." : "Not converged: completion will remain blocked.",
          ].join("\n\n"),
          metadata: { run_id: run.run_id, stop_reason: input.stop_reason },
        }
      }),
    })
  })
  registrations.push(loop)

  const grant = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_git_grant",
      description:
        "Read, record, or revoke the local Git approval grant. A grant covers plain local commits only; push, force, history rewrite, and destructive operations always ask.",
      input: GRANT_INPUT,
      options: { codemode: true, permission: "rig_git_grant" },
      execute: async (raw: unknown, context: any) => {
        const input = raw as GrantInput
        const commonDir = resolveGitCommonDir(paths.projectRoot)

        if (input.action === "status") {
          const state = readGrant(commonDir)
          return {
            content: json({ ...state, ...(commonDir ? { expected_path: grantPath(commonDir) } : {}) }),
            metadata: { status: state.status },
          }
        }

        if (!commonDir)
          throw new Error("not inside a Git repository (or inside a bare repository); no grant can be stored")
        const path = grantPath(commonDir)

        if (input.action === "approve") {
          if (!input.confirm?.trim()) {
            throw new Error("approve requires confirm: the user's own approval words for local commits")
          }
          if (input.scope_acknowledged !== true) {
            throw new Error("approve requires scope_acknowledged=true after the user accepted the grant exclusions")
          }
          if (input.confirm !== "Approve always")
            throw new Error("persistent grants require literal Approve always confirmation")
          await ctx.permission.assert({
            sessionID: context.sessionID,
            agent: context.agent,
            source: { type: "tool", messageID: context.messageID, id: context.id },
            action: "rig_git_grant",
            resources: [path],
            metadata: { scope: "local-git" },
          })
          const record = writeGrant(commonDir, input.confirm)
          return {
            content: `Local Git grant recorded at ${path}.\n${json(record)}\nIt covers plain local commits in every worktree of this repository. It never covers push, force, history rewriting, destructive operations, or authentication changes.`,
            metadata: { status: "granted", path },
          }
        }

        if (input.action === "revoke") {
          await ctx.permission.assert({
            sessionID: context.sessionID,
            agent: context.agent,
            source: { type: "tool", messageID: context.messageID, id: context.id },
            action: "rig_git_grant",
            resources: [path],
            metadata: { scope: "local-git" },
          })
          const removed = revokeGrant(commonDir)
          return {
            content: removed ? `Grant revoked: ${path}` : `No grant to revoke at ${path}.`,
            metadata: { status: readGrant(commonDir).status },
          }
        }

        throw new Error(`unknown grant action: ${String(input.action)}`)
      },
    })
  })
  registrations.push(grant)

  const dispatch = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_dispatch",
      description:
        "Run one bounded role in a child session when native rig-* subagents are unavailable. The child never runs gates, commits, or declares completion.",
      input: DISPATCH_INPUT,
      options: { codemode: true },
      execute: async (raw: unknown, context: any) => {
        const input = raw as DispatchInputTool
        if (!WRITE_ROLES.has(input.role) && input.read_only === false) {
          throw new Error(`role ${input.role} is read-only; only rig-builder and rig-creator may receive write scope`)
        }
        if (input.read_only === false && (!input.paths || input.paths.length === 0)) {
          throw new Error("a writing child needs explicit owned paths")
        }
        const result = await withDispatchSlot(() =>
          dispatchRole(
            ctx,
            {
              role: input.role,
              task: input.task,
              ...(input.paths ? { paths: input.paths } : {}),
              ...(input.read_only === undefined ? {} : { read_only: input.read_only }),
              ...(input.keep_session === undefined ? {} : { keep_session: input.keep_session }),
              sessionID: context.sessionID,
            },
            resourcesDir,
          ),
        )
        return {
          content: `role: ${result.role}\nsession: ${result.session_id}\n\n${result.text}\n\nWorkspace checks do not verify ignored untracked trees or submodule working-tree content.${result.scope_violation ? "\nScope violation: stop dependent work and resolve the reported changes before continuing." : ""}`,
          metadata: {
            role: result.role,
            session_id: result.session_id,
            scope_violation: result.scope_violation,
            violations: result.violations,
            workspace_unverified: result.workspace_unverified,
            observed_concurrently: result.observed_concurrently,
          },
        }
      },
    })
  })
  registrations.push(dispatch)

  const delegation = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_delegation",
      description:
        "Delegate one bounded task to a roster model and record it in the local append-only ledger: delegate returns the child's compact acceptance envelope, outcome records a manual correction, status summarizes the ledger, calibrate proposes roster changes. The child never runs gates, commits, or declares completion; the parent stays authoritative.",
      input: DELEGATION_INPUT,
      options: { codemode: true },
      execute: async (raw: unknown, context: any) => {
        const input = raw as DelegationInputTool
        const runID = () =>
          (typeof context.sessionID === "string" ? activeRun(paths.artifactRoot, context.sessionID) : undefined)
            ?.runId ?? "no-active-run"

        if (input.action === "delegate") {
          if (!input.role || !ROLE_IDS.includes(input.role)) {
            throw new Error(`delegate requires role: one of ${ROLE_IDS.join(", ")}`)
          }
          const role = input.role
          if (!WRITE_ROLES.has(role) && input.read_only === false) {
            throw new Error(`role ${role} is read-only; only rig-builder and rig-creator may receive write scope`)
          }
          if (input.read_only === false && (!input.paths || input.paths.length === 0)) {
            throw new Error("a writing child needs explicit owned paths")
          }
          const owned = (input.paths ?? []).map((path) => {
            if (!path.trim()) throw new Error("paths must be non-empty project-relative paths")
            return (
              relative(paths.projectRoot, resolveInsideProject(paths.projectRoot, path)).split(sep).join("/") || "."
            )
          })
          const task = input.task?.trim()
          if (!task) throw new Error("delegate requires task: one bounded responsibility")
          if (!isTaskClass(input.task_class)) {
            throw new Error(`delegate requires task_class: one of ${TASK_CLASSES.join(", ")}`)
          }
          const acceptance = (input.acceptance_check ?? "").trim()
          if (!acceptance || /[\r\n]/.test(acceptance)) {
            throw new Error("delegate requires acceptance_check: one non-empty line")
          }
          // Refuse before dispatch, so an unrecordable delegation spends no tokens.
          assertArtifactRootIgnored(paths.projectRoot, paths.artifactRoot)
          const routing = resolveRouting(options.delegationRoster, input.model, input.task_class)
          if (routing.kind === "refused") throw new Error(`delegation refused: ${routing.reason}`)
          const model = routing.kind === "roster" ? routing.model : "inherit"

          const started = Date.now()
          const result = await withDispatchSlot(() =>
            dispatchRole(
              ctx,
              {
                role,
                task,
                ...(owned.length > 0 ? { paths: owned } : {}),
                ...(input.read_only === undefined ? {} : { read_only: input.read_only }),
                ...(input.keep_session === undefined ? {} : { keep_session: input.keep_session }),
                sessionID: context.sessionID,
                ...(routing.kind === "roster" ? { model: routing.model } : {}),
                task_class: input.task_class,
                acceptance,
                envelope: true,
              },
              resourcesDir,
            ),
          )
          const envelope = result.envelope
          const outcome: DelegationOutcome = result.violations.length > 0 ? "fail" : envelope.status
          const reason =
            result.violations.length > 0
              ? `scope violation: ${result.violations.join("; ")}`
              : envelope.present
                ? `acceptance envelope: ${envelope.status}`
                : "no acceptance envelope returned"
          const delegationID = newDelegationID()
          const report = writeDelegationReport(paths.artifactRoot, delegationID, result.text)
          appendDelegationRecord(paths.artifactRoot, {
            delegation_id: delegationID,
            run_id: runID(),
            session_id: typeof context.sessionID === "string" ? context.sessionID : null,
            role,
            model,
            routing: routing.reason,
            task_class: input.task_class,
            task_summary: task,
            owned_paths: owned,
            acceptance_check: acceptance,
            outcome,
            reason,
            changed: envelope.changed,
            violations: result.violations,
            acceptance_evidence: envelope.evidence,
            tokens: result.usage?.tokens ?? null,
            cost_usd: result.usage?.cost_usd ?? null,
            duration_ms: Date.now() - started,
          })

          const lines = [
            `delegation: ${delegationID}`,
            `role: ${result.role} | model: ${model} | task_class: ${input.task_class} | routing: ${routing.reason}`,
            `status: ${outcome}${envelope.present ? "" : " (no acceptance envelope returned)"}`,
            `acceptance: ${compactField(envelope.acceptance)}`,
            `evidence: ${compactField(envelope.evidence)}`,
          ]
          if (envelope.changed.length === 0) lines.push("changed: none reported")
          else for (const path of compactList(envelope.changed)) lines.push(`changed: ${path}`)
          if (result.violations.length === 0) lines.push("violations: none")
          else for (const violation of compactList(result.violations)) lines.push(`violation: ${violation}`)
          const usage = result.usage
          lines.push(
            usage
              ? `usage: ${usage.tokens.input} in / ${usage.tokens.output} out / ${usage.tokens.reasoning} reasoning tokens; cost ${usage.cost_usd === undefined ? "unavailable" : `$${usage.cost_usd}`}`
              : "usage: unavailable",
          )
          lines.push(`report: ${report}`)
          lines.push(
            "The envelope is the child's claim. Parent gates, the scope check, and the independent challenge remain authoritative.",
          )
          return {
            content: lines.join("\n"),
            metadata: {
              delegation_id: delegationID,
              outcome,
              envelope_present: envelope.present,
              role: result.role,
              model,
              task_class: input.task_class,
              routing: routing.reason,
              changed: envelope.changed,
              violations: result.violations,
              report_path: report,
              usage: result.usage ?? null,
            },
          }
        }

        if (input.action === "outcome") {
          const delegationID = input.delegation_id?.trim()
          if (!delegationID) throw new Error("outcome requires delegation_id")
          if (input.outcome !== "pass" && input.outcome !== "fail" && input.outcome !== "blocked") {
            throw new Error("outcome requires outcome: one of pass, fail, blocked")
          }
          const gates = delegationGates(input.gates)
          const findings = delegationFindings(input.findings)
          assertArtifactRootIgnored(paths.projectRoot, paths.artifactRoot)
          const known = readDelegationRecords(paths.artifactRoot).entries.some(
            (entry) => entry.delegation.delegation_id === delegationID,
          )
          if (!known) throw new Error(`unknown delegation id: ${delegationID}`)
          const record = appendDelegationOutcome(paths.artifactRoot, {
            delegation_id: delegationID,
            run_id: runID(),
            outcome: input.outcome,
            gates,
            findings: findings ?? null,
            reason: "manual outcome correction",
          })
          return {
            content: [
              `outcome recorded: ${record.delegation_id} -> ${record.outcome}`,
              `gates: ${gates.length === 0 ? "none" : gates.map((gate) => `${gate.id}=${gate.status}`).join(", ")}`,
              `findings: ${findings === undefined ? "none" : `${findings.open} open, ${findings.blocking} blocking`}`,
              `ledger: ${ledgerPath(paths.artifactRoot)}`,
            ].join("\n"),
            metadata: {
              delegation_id: record.delegation_id,
              outcome: record.outcome,
              gates,
              findings: findings ?? null,
            },
          }
        }

        if (input.action === "status") {
          const read = readDelegationRecords(paths.artifactRoot)
          const counts = { pass: 0, fail: 0, blocked: 0 }
          for (const entry of read.entries) counts[entry.outcome?.outcome ?? entry.delegation.outcome] += 1
          const classes = TASK_CLASSES.map((taskClass) => `${taskClass} -> ${TASK_CLASS_MODEL[taskClass]}`).join(", ")
          const lines = [
            `delegations: ${read.entries.length} | pass ${counts.pass} | fail ${counts.fail} | blocked ${counts.blocked}`,
            `roster: ${options.delegationRoster.length > 0 ? options.delegationRoster.join(", ") : "(empty: children inherit the parent model)"}`,
            `task classes: ${classes}`,
            `ledger: ${ledgerPath(paths.artifactRoot)}`,
          ]
          if (read.skipped > 0 || read.orphaned > 0) {
            lines.push(`skipped lines: ${read.skipped} | orphaned outcome records: ${read.orphaned}`)
          }
          if (read.entries.length === 0) {
            lines.push("no delegations recorded")
          } else {
            lines.push("latest:")
            for (const entry of read.entries.slice(-10).reverse()) {
              const outcome = entry.outcome?.outcome ?? entry.delegation.outcome
              lines.push(
                `- ${entry.delegation.delegation_id} ${entry.delegation.ts} ${entry.delegation.role} ${entry.delegation.model} ${entry.delegation.task_class} ${outcome}`,
              )
            }
          }
          return {
            content: lines.join("\n"),
            metadata: {
              total: read.entries.length,
              counts,
              skipped: read.skipped,
              orphaned: read.orphaned,
              ledger: ledgerPath(paths.artifactRoot),
            },
          }
        }

        if (input.action === "calibrate") {
          const result = calibrate({
            artifactRoot: paths.artifactRoot,
            projectRoot: paths.projectRoot,
            roster: options.delegationRoster,
            ...(input.min_samples === undefined ? {} : { min_samples: input.min_samples }),
            ...(input.since === undefined ? {} : { since: input.since }),
          })
          return {
            content: [
              result.summary,
              `markdown: ${result.markdown_path}`,
              "Proposal only: edit delegationRoster in opencode.jsonc yourself; this tool never mutates configuration.",
            ].join("\n"),
            metadata: {
              window: result.proposal.window,
              min_samples: result.proposal.min_samples,
              proposals: result.proposal.proposals.length,
              json_path: result.json_path,
              markdown_path: result.markdown_path,
            },
          }
        }

        throw new Error(`unknown delegation action: ${String(input.action)}`)
      },
    })
  })
  registrations.push(delegation)

  const doctor = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_doctor",
      description:
        "Check opencode-rig install health: plugin load, version agreement, agent installation, Git grant, artifact ignore, configured gates, and stale runs. action=assets also curates shipped skill and role cards for roster drift, dead links, duplicated prose, and size.",
      input: DOCTOR_INPUT,
      options: { codemode: true },
      execute: async (raw: unknown, context: any) => {
        const input = raw as DoctorInputTool
        const commonDir = resolveGitCommonDir(paths.projectRoot)
        const dirs = resolveAgentDirs(paths.projectRoot)
        const agentDir =
          [dirs.project, dirs.global].find(
            (directory) => installedAgentStatus(directory, PLUGIN_VERSION).length === 0,
          ) ?? (existsSync(dirs.project) ? dirs.project : dirs.global)
        const listed = await ctx.plugin.list()
        const pluginListed = listed.data.some((plugin: any) => plugin.id === "opencode-rig")

        const report = doctorReport({
          packageRoot: resolve(resourcesDir, "..", ".."),
          projectRoot: paths.projectRoot,
          artifactRoot: paths.artifactRoot,
          pluginListed,
          commonDir,
          agentDir,
          options,
          assets: input.action === "assets",
        })

        if (input.action === "report" || input.action === "assets") {
          return {
            content: [
              report.ok ? "opencode-rig doctor: healthy" : "opencode-rig doctor: problems found",
              ...report.lines,
            ].join("\n"),
            metadata: { ok: report.ok },
          }
        }

        if (input.action !== "clean") throw new Error(`unknown doctor action: ${String(input.action)}`)
        if (input.confirm !== true)
          throw new Error("clean requires confirm=true after the user approves deleting stale runs")
        const stale = staleRuns(join(paths.artifactRoot, "runs"), options.ttlDays)
        if (stale.length === 0) return { content: "No stale runs.", metadata: { removed: 0 } }
        await ctx.permission.assert({
          sessionID: context.sessionID,
          agent: context.agent,
          source: { type: "tool", messageID: context.messageID, id: context.id },
          action: "rig_doctor_clean",
          resources: stale,
        })
        for (const path of stale) rmSync(path, { recursive: true, force: true })
        return {
          content: [
            `Removed ${stale.length} stale run director${stale.length === 1 ? "y" : "ies"}.`,
            ...stale.map((path) => `- ${path}`),
          ].join("\n"),
          metadata: { removed: stale.length },
        }
      },
    })
  })
  registrations.push(doctor)

  const script = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_script",
      description:
        "Run a declared script file with a fixed interpreter and a receipt: source class, digest, argv, exit code, stream digests and a redacted tail. A run probe lives under the active run's scripts/, a project tool under scripts/, bin/ or tools/, and a plugin helper must match the shipped listing. It proves what ran, not that it is safe.",
      input: SCRIPT_INPUT,
      options: { codemode: true, permission: "rig_script" },
      execute: async (raw: unknown, context: any) => {
        if (options.execution === "all-sandbox")
          throw new Error("all-sandbox requires rig_sandbox for script execution")
        const input = raw as {
          source: ScriptSource
          path: string
          interpreter: ScriptInterpreter
          argv?: string[]
          timeout_ms?: number
        }
        if (!["run", "project", "plugin"].includes(input.source))
          throw new Error(`unknown script source: ${String(input.source)}`)
        if (!(INTERPRETERS as readonly string[]).includes(input.interpreter))
          throw new Error(`unknown interpreter: ${String(input.interpreter)}`)
        const active =
          typeof context.sessionID === "string" ? activeRun(paths.artifactRoot, context.sessionID) : undefined
        const runDirectory = active ? join(paths.runsRoot, safeName(active.skill), safeName(active.runId)) : undefined
        const logDirectory = runDirectory ? join(runDirectory, "scripts") : join(paths.artifactRoot, "scripts")
        const packageRoot = resolve(resourcesDir, "..", "..")
        const pluginFiles =
          input.source === "plugin"
            ? readJsonIfExists<{ files?: Record<string, string> }>(join(resourcesDir, "plugin-files.json"))?.files
            : undefined
        const request = {
          source: input.source,
          path: input.path,
          interpreter: input.interpreter,
          argv: input.argv ?? [],
          timeoutMs: input.timeout_ms ?? options.gateTimeoutMs,
          projectRoot: paths.projectRoot,
          packageRoot,
          runsRoot: paths.runsRoot,
          ...(runDirectory ? { runDirectory } : {}),
          ...(pluginFiles ? { pluginFiles } : {}),
          logDirectory,
        }
        // Resolve and validate before the permission prompt names a path.
        const resolved = resolveScript(request)

        await ctx.permission.assert({
          sessionID: context.sessionID,
          agent: context.agent,
          source: { type: "tool", messageID: context.messageID, id: context.id },
          action: "rig_script",
          resources: [resolved.absolute],
          metadata: { source: input.source, interpreter: input.interpreter },
        })

        const receipt = await executeScript(request)
        const receiptPath = `${receipt.log_path}.json`
        writeJsonAtomic(receiptPath, receipt)
        return {
          content: [input.source === "run" ? "Run probe executed." : "Script executed.", json(receipt)].join("\n"),
          metadata: {
            status: receipt.status,
            exit_code: receipt.exit_code,
            digest: receipt.digest,
            log_path: receipt.log_path,
            receipt_path: receiptPath,
          },
        }
      },
    })
  })
  registrations.push(script)

  const trust = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_trust",
      description:
        "Read or record the per-commit trust decision for a forked pull request. A record allows that worktree's verification on the host only at the recorded commit, expires, and is never a general allow. Recording requires the user's literal 'Trust this PR' answer.",
      input: TRUST_INPUT,
      options: { codemode: true, permission: "rig_trust" },
      execute: async (raw: unknown, context: any) => {
        const input = raw as {
          action: "approve" | "status"
          commit?: string
          worktree?: string
          ref?: string
          confirm?: string
        }
        if (input.action === "status") {
          return {
            content: json({ words: TRUST_WORDS, records: readTrust(paths.artifactRoot, input.commit) }),
            metadata: { count: readTrust(paths.artifactRoot, input.commit).length },
          }
        }
        if (input.action !== "approve") throw new Error(`unknown trust action: ${String(input.action)}`)
        if (!input.commit || !input.worktree || !input.ref) throw new Error("approve requires commit, worktree and ref")
        if (!isAbsolute(input.worktree) || !isReviewWorktree(input.worktree))
          throw new Error("worktree must be an absolute path under <temp>/opencode/review-*")
        const realWorktree = realpathSync.native(input.worktree)
        if (input.confirm !== TRUST_WORDS)
          throw new Error(`approve requires the user's literal '${TRUST_WORDS}' answer in confirm`)
        const isProjectRoot = realWorktree === realpathSync.native(paths.projectRoot)
        if (!sandboxPolicy(paths, options, { realWorktree, isProjectRoot }).canRecordTrust)
          throw new Error("The active execution policy or worktree does not support host verification trust.")

        await ctx.permission.assert({
          sessionID: context.sessionID,
          agent: context.agent,
          source: { type: "tool", messageID: context.messageID, id: context.id },
          action: "rig_trust",
          resources: [realWorktree],
          metadata: { commit: input.commit },
        })
        const active =
          typeof context.sessionID === "string" ? activeRun(paths.artifactRoot, context.sessionID) : undefined
        const record = writeTrust(paths.artifactRoot, {
          commit: input.commit,
          worktree: realWorktree,
          ref: input.ref,
          words: input.confirm,
          ...(active ? { runId: active.runId } : {}),
        })
        return {
          content: `Trusted the fetched commit for host verification.\n${json(record)}\nThe record covers this commit only and expires; a different commit asks again.`,
          metadata: { commit: record.commit, expires_at: record.expires_at },
        }
      },
    })
  })
  registrations.push(trust)

  const sandbox = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_sandbox",
      description:
        "Run verification in a container using a copied worktree and a digest-pinned image. The receipt records the network setting, execution disposition and next action. Follow that action for each check.",
      input: SANDBOX_INPUT,
      options: { codemode: true, permission: "rig_sandbox" },
      execute: async (raw: unknown, context: any) => {
        const input = raw as SandboxInput
        const { image, realWorktree, isProjectRoot, isReview, source } = validateSandboxInput(
          input,
          paths.projectRoot,
          options.sandboxImage,
        )
        const active =
          typeof context.sessionID === "string" ? activeRun(paths.artifactRoot, context.sessionID) : undefined
        const logDirectory = active
          ? join(paths.runsRoot, safeName(active.skill), safeName(active.runId), "sandbox")
          : join(paths.artifactRoot, "sandbox")
        const candidate =
          active &&
          isProjectRoot &&
          options.execution === "all-sandbox" &&
          !input.network &&
          (!options.sandboxImage || image === options.sandboxImage)
            ? loadRun(paths, active.skill, active.runId)
            : undefined
        const files = candidate?.scope.entries.map((entry) => entry.path) ?? []
        const matches =
          candidate?.status === "in_progress" && requirementsForRun(candidate).gates
            ? applicableGates(paths, candidate, options).filter(
                (spec) => (!spec.needsFiles || files.length > 0) && matchesSandboxCommand(spec, files, input.argv),
              )
            : []
        // Identical configured commands still have independent gate IDs.
        const binding =
          candidate && matches.length
            ? { digest: gateSourceDigest(candidate, paths.projectRoot), ids: matches.map((spec) => spec.id) }
            : undefined
        const passed =
          candidate && binding
            ? currentGateReceipts(candidate, binding).filter(
                (receipt) => receipt.status === "passed" && receipt.source === "sandbox:" + image,
              )
            : []
        const match =
          matches.find(
            (spec) => !passed.some((receipt) => receipt.id === spec.id && receipt.command === gateCommand(spec, files)),
          ) ?? matches[0]
        const run = match ? candidate : undefined
        const execute = async (batch?: VerificationBatch) => {
          const checkHead = run ? executionGuard(paths, run) : undefined
          if (run && detectDrift(paths.projectRoot, run.scope))
            throw new Error("source changed; refresh the scope before running sandbox gates")
          if (image) {
            await ctx.permission.assert({
              sessionID: context.sessionID,
              agent: context.agent,
              source: { type: "tool", messageID: context.messageID, id: context.id },
              action: "rig_sandbox",
              resources: [realWorktree],
              metadata: { image, ...(source.commit ? { commit: source.commit } : {}) },
            })
          }

          checkHead?.()
          if (run && binding?.digest !== gateSourceDigest(run, paths.projectRoot))
            throw new Error("gate definitions changed during approval; request gate approval again")
          const outcome = await runInSandbox({
            worktree: realWorktree,
            source,
            review: isReview,
            scope: run?.scope,
            definitions: run ? gateDefinitions(paths.projectRoot) : undefined,
            argv: input.argv,
            image,
            timeoutMs: input.timeout_ms ?? options.gateTimeoutMs,
            ...(input.network === true ? { network: true } : {}),
            logDirectory,
          })
          if (batch && match) {
            batch.samples.push({
              id: match.id,
              command: gateCommand(match, files),
              source: "sandbox:" + image,
              status: outcome.status === "failed" ? "failed" : "skipped",
              exit_code: outcome.exit_code,
              duration_ms: outcome.duration_ms,
              stdout_sha256: outcome.stdout_sha256 ?? "",
              stderr_sha256: outcome.stderr_sha256 ?? "",
              tail: outcome.tail ?? "",
              log_path: outcome.log_path,
              reason: outcome.reason ?? outcome.log_error ?? outcome.disposition,
            })
          }
          const { next_action } = sandboxPolicy(paths, options, { realWorktree, isProjectRoot }, outcome)
          const reply = sandboxReply({ ...outcome, next_action }, logDirectory)
          if (run && batch) {
            if (outcome.disposition === "ran-passed" && !outcome.log_error && "receipt_path" in reply.metadata)
              batch.samples[0] = { ...batch.samples[0]!, status: "passed" }
            checkHead?.()
            const drift =
              detectDrift(paths.projectRoot, run.scope) || binding?.digest !== gateSourceDigest(run, paths.projectRoot)
            await batch.publish(drift ? undefined : binding?.digest)
          }
          return reply
        }
        return run ? duringVerification(paths, run, execute) : execute()
      },
    })
  })
  registrations.push(sandbox)

  const reviewPrepare = await ctx.tool.transform((editor: any) => {
    editor.add({
      name: "rig_review_prepare",
      description:
        "Prepare a pull request review in one consent: create the host temp root, fetch the PR head into a new dedicated ref or reuse a verified fetch receipt for that exact head, verify the SHA and add a detached worktree under the temp root. Every path and command is plugin-generated and literal; returns the worktree, ref and verified SHA.",
      input: REVIEW_PREPARE_INPUT,
      options: { codemode: true },
      execute: async (raw: unknown, context: any) => {
        const input = raw as ReviewPrepareInput
        if (!Number.isInteger(input.pr_number) || input.pr_number < 1)
          throw new Error("pr_number must be a positive integer")
        if (typeof input.pr_repo_url !== "string" || !input.pr_repo_url)
          throw new Error("pr_repo_url must be the PR repository's remote URL")
        if (typeof input.head_sha !== "string" || !/^[0-9a-f]{40}$/.test(input.head_sha))
          throw new Error("head_sha must be the observed PR head as 40 lowercase hex characters")

        const tempRoot = reviewTempRoot()
        const worktree = join(tempRoot, `review-pr${input.pr_number}-${randomUUID()}`)
        const ref = `refs/rig-review/pr-${input.pr_number}-${input.head_sha.slice(0, 12)}`
        const fetchArgs = [
          "fetch",
          "--no-tags",
          "--no-write-fetch-head",
          "--no-auto-maintenance",
          input.pr_repo_url,
          `refs/pull/${input.pr_number}/head:${ref}`,
        ]
        const worktreeArgs = ["worktree", "add", "--detach", worktree, input.head_sha]
        const fetchCommand = ["git", ...fetchArgs].join(" ")
        const worktreeCommand = ["git", ...worktreeArgs].join(" ")
        // Refuse before any assertion unless both exact operations are the
        // designed forms the hook already proves.
        for (const command of [fetchCommand, worktreeCommand]) {
          const verdict = designedWriteSafe(command, { projectRoot: paths.projectRoot })
          if (!verdict.ok)
            throw new Error(`refusing review preparation: ${verdict.reason ?? "not a designed Git write"}`)
        }

        const active =
          typeof context.sessionID === "string" ? activeRun(paths.artifactRoot, context.sessionID) : undefined
        const run = input.run_id
          ? resolveRun(paths, context.sessionID, input.run_id)
          : active
            ? resolveRun(paths, context.sessionID, active.runId)
            : undefined

        ensureDir(tempRoot)
        const ownershipPath = join(paths.artifactRoot, "review", "fetch-" + sha256(ref) + ".json")
        const checkRef = () => {
          const existing = runGit(paths.projectRoot, ["show-ref", "--verify", "--quiet", ref], { timeout: 5_000 })
          if (existing.error || (existing.status !== 0 && existing.status !== 1))
            throw new Error("cannot check " + ref + ": " + gitFailure(existing))
          if (existing.status === 1) return false
          const receipt = readJsonIfExists<Record<string, unknown>>(ownershipPath)
          if (
            receipt?.schema !== 1 ||
            receipt.ref !== ref ||
            receipt.head_sha !== input.head_sha ||
            receipt.pr_number !== input.pr_number ||
            receipt.pr_repo_url !== input.pr_repo_url
          )
            throw new Error("dedicated review ref already exists without a matching verified receipt: " + ref)
          return true
        }
        const reuse = checkRef()

        await ctx.permission.assert({
          sessionID: context.sessionID,
          agent: context.agent,
          source: { type: "tool", messageID: context.messageID, id: context.id },
          action: "shell",
          resources: reuse ? [worktreeCommand] : [fetchCommand, worktreeCommand],
          metadata: { pr: input.pr_number, head_sha: input.head_sha },
        })

        if (checkRef() !== reuse) throw new Error("review ref changed during approval")
        if (!reuse) {
          const fetched = runGit(paths.projectRoot, fetchArgs, { timeout: options.gateTimeoutMs, maxBuffer: 8_000_000 })
          if (fetched.error || fetched.status !== 0) throw new Error("review fetch failed: " + gitFailure(fetched))
        }
        const verified = runGit(paths.projectRoot, ["rev-parse", ref], { timeout: 5_000 })
        const found = verified.stdout?.toString("utf8").trim()
        if (verified.error || verified.status !== 0 || found !== input.head_sha)
          throw new Error(`fetched SHA does not match the observed PR head: ${found || gitFailure(verified)}`)
        // Save ownership before worktree creation, so a failed add can retry without overwriting a ref.
        if (!reuse)
          writeJsonAtomic(ownershipPath, {
            schema: 1,
            pr_number: input.pr_number,
            pr_repo_url: input.pr_repo_url,
            head_sha: found,
            ref,
          })
        const added = runGit(paths.projectRoot, worktreeArgs, {
          timeout: options.gateTimeoutMs,
          maxBuffer: 8_000_000,
        })
        if (added.error || added.status !== 0) throw new Error(`review worktree add failed: ${gitFailure(added)}`)

        const directory = run
          ? join(paths.runsRoot, safeName(run.skill), safeName(run.run_id))
          : join(paths.artifactRoot, "review")
        const receiptPath = join(
          directory,
          `review-prepare-pr-${input.pr_number}-${input.head_sha.slice(0, 12)}-${randomUUID()}.json`,
        )
        const receipt = {
          schema: 1,
          pr_number: input.pr_number,
          pr_repo_url: input.pr_repo_url,
          head_sha: input.head_sha,
          ref,
          worktree,
          temp_root: tempRoot,
          disposition: "prepared",
          fetch_exit: 0,
          worktree_exit: added.status ?? 0,
          created_at: new Date().toISOString(),
          log_path: receiptPath,
        }
        writeJsonAtomic(receiptPath, receipt)
        return {
          content: [
            `Review prepared for PR #${input.pr_number}.`,
            `worktree: ${worktree}`,
            `ref: ${ref}`,
            reuse ? "Reused the verified fetch for this head." : "Fetched and verified the PR head.",
            `verified head: ${input.head_sha}`,
            "Use this worktree for verification; remove it with git worktree remove --force after verification, including on failure.",
            `receipt: ${receiptPath}`,
          ].join("\n"),
          metadata: {
            pr_number: input.pr_number,
            head_sha: input.head_sha,
            ref,
            worktree,
            disposition: receipt.disposition,
            receipt_path: receiptPath,
          },
        }
      },
    })
  })
  registrations.push(reviewPrepare)

  return registrations
}

/** One-shot delegation id: a sortable UTC stamp plus a short unique suffix. */
function newDelegationID(): string {
  const stamp = new Date()
    .toISOString()
    .replace(/\.\d{3}Z$/, "Z")
    .replace(/[-:]/g, "")
  return `dlg-${stamp}-${randomUUID().slice(0, 6)}`
}

/** Bound a list for a compact answer; the ledger record and report keep the full set. */
function compactList(values: readonly string[], limit = 10): string[] {
  const shown = values.slice(0, limit)
  return values.length > limit ? [...shown, `... and ${values.length - limit} more`] : shown
}

/** Keep the leader-facing envelope lean: redact and cap a free-text field; the full line lives in the 0600 report. */
function compactField(value: string): string {
  const clean = redact(value)
    .replace(/\s*\r?\n\s*/g, " ")
    .trim()
  if (!clean) return "(empty)"
  return clean.length > SUMMARY_LIMIT
    ? `${clean.slice(0, SUMMARY_LIMIT)} …[truncated; full text in local report]`
    : clean
}

/** Validate correction gates before they reach the append-only ledger. */
function delegationGates(value: unknown): DelegationGateResult[] {
  if (value === undefined) return []
  if (!Array.isArray(value)) throw new Error("gates must be an array of {id, status} entries")
  return value.map((entry) => {
    const gate = entry as { id?: unknown; status?: unknown }
    if (typeof gate?.id !== "string" || !gate.id.trim()) throw new Error("each gate needs a non-empty id")
    if (gate.status !== "passed" && gate.status !== "failed" && gate.status !== "skipped") {
      throw new Error(`unknown gate status: ${String(gate.status)}`)
    }
    return { id: gate.id, status: gate.status }
  })
}

/** Validate correction findings; an absent object stays absent. */
function delegationFindings(value: unknown): { open: number; blocking: number } | undefined {
  if (value === undefined) return undefined
  const findings = value as { open?: unknown; blocking?: unknown }
  const count = (entry: unknown) => typeof entry === "number" && Number.isInteger(entry) && entry >= 0
  if (!count(findings?.open) || !count(findings.blocking)) {
    throw new Error("findings needs non-negative integer open and blocking counts")
  }
  return { open: findings.open as number, blocking: findings.blocking as number }
}

/** Validate sandbox input before a permission assertion or an unavailable receipt. */
function validateSandboxInput(input: SandboxInput, projectRoot: string, configuredImage: string) {
  if (!Array.isArray(input.argv) || input.argv.some((arg) => typeof arg !== "string") || !input.argv[0]?.trim())
    throw new Error("argv must be an array of strings starting with a command")
  if (!isAbsolute(input.worktree)) throw new Error("worktree must be an absolute path")
  const image = input.image?.trim() || configuredImage
  if (image && !isPinnedImage(image))
    throw new Error("sandbox image must be digest-pinned as <repository>@sha256:<64 hex>")

  const invalidWorktree = "worktree must be the project root or a review worktree under <temp>/opencode/review-*"
  let realWorktree: string
  try {
    realWorktree = realpathSync.native(input.worktree)
  } catch {
    throw new Error(invalidWorktree)
  }
  const isProjectRoot = realWorktree === realpathSync.native(projectRoot)
  const isReview = isReviewWorktree(realWorktree)
  if (!isProjectRoot && !isReview) throw new Error(invalidWorktree)
  // Bind the authorization to this directory and commit; the copy re-checks both.
  let source: SourceIdentity
  try {
    source = sourceIdentity(realWorktree)
  } catch {
    throw new Error(invalidWorktree)
  }
  if (isReview && !source.commit) throw new Error("cannot authorize sandbox without a readable review worktree HEAD")
  return { image, realWorktree, isProjectRoot, isReview, source }
}

type SandboxTarget = { realWorktree: string; isProjectRoot: boolean }

const SANDBOX_RETRY: Partial<Record<SandboxOutcome["disposition"], string>> = {
  "not-run:image": "Set sandboxImage to a digest-pinned image (<repository>@sha256:<64 hex>) and retry.",
  "not-run:runtime": "Make Docker or Podman reachable and retry.",
}

/** Check whether this target has a verifiable commit to bind to an approval. */
function reviewHasCommit(target: SandboxTarget): boolean {
  return !target.isProjectRoot && resolveHead(target.realWorktree) !== undefined
}

/** Check the same existing authority the hook recognizes for the authorized target. */
function hasHostAuthority(paths: RigPaths, target: SandboxTarget): boolean {
  return (
    target.isProjectRoot ||
    isOwnWorktree(paths.projectRoot, target.realWorktree) ||
    trustFor(paths.artifactRoot, target.realWorktree).status === "trusted"
  )
}

/** Decide which host trust can take effect and what each sandbox outcome authorizes next. */
function sandboxPolicy(
  paths: RigPaths,
  options: RigOptions,
  target: SandboxTarget,
  outcome?: SandboxOutcome,
): { canRecordTrust: boolean; next_action: SandboxNextAction } {
  const hostEnabled = options.execution !== "all-sandbox" && options.guardrails !== "off" && options.inspection
  const incomplete = { kind: "mark-incomplete", instruction: "Mark the check incomplete." } as const
  if (!outcome) return { canRecordTrust: hostEnabled && reviewHasCommit(target), next_action: incomplete }
  if (outcome.disposition.startsWith("ran-"))
    return { canRecordTrust: false, next_action: { kind: "record-result", instruction: "Record the sandbox result." } }

  const retry = SANDBOX_RETRY[outcome.disposition]
  const incompleteWithRetry = retry ? { ...incomplete, instruction: `${incomplete.instruction} ${retry}` } : incomplete
  const command =
    hostEnabled && retry ? hostVerificationCommand(target.realWorktree, outcome.argv, options.guardrails) : undefined
  if (!command) return { canRecordTrust: false, next_action: incompleteWithRetry }
  try {
    if (hasHostAuthority(paths, target)) {
      return {
        canRecordTrust: false,
        next_action: {
          kind: "run-on-host",
          command,
          instruction: "Run the command through the host shell under existing authority.",
        },
      }
    }
  } catch {
    return {
      canRecordTrust: false,
      next_action: { ...incomplete, instruction: "Mark the check incomplete. Host authority could not be verified." },
    }
  }
  const canRecordTrust = reviewHasCommit(target)
  return {
    canRecordTrust,
    next_action: canRecordTrust
      ? {
          kind: "request-trust",
          command,
          instruction: `Ask once for the user's literal '${TRUST_WORDS}' answer. Record it with rig_trust before running the command through the host shell. If declined or unanswered, mark the check incomplete.`,
        }
      : incompleteWithRetry,
  }
}

/** Return the receipt inline even when its artifact directory cannot be written. */
function sandboxReply(receipt: SandboxReceipt, logDirectory: string) {
  const metadata = {
    status: receipt.status,
    disposition: receipt.disposition,
    next_action: receipt.next_action.kind,
    exit_code: receipt.exit_code,
    image: receipt.image,
    log_path: receipt.log_path,
  }
  const content = json(receipt)
  try {
    const receiptPath = receipt.log_path
      ? `${receipt.log_path}.json`
      : join(ensureDir(logDirectory), `unavailable-${randomUUID().slice(0, 8)}.json`)
    writeJsonAtomic(receiptPath, receipt)
    return { content, metadata: { ...metadata, receipt_path: receiptPath } }
  } catch (error) {
    return { content, metadata: { ...metadata, receipt_error: redact(String(error)) } }
  }
}

/** Render only literal arguments that the host verification hook can model. */
function hostVerificationCommand(worktree: string, argv: readonly string[], mode: RigOptions["guardrails"]) {
  // Joining an argument containing whitespace or shell syntax can change the command the hook sees.
  if (/['`\r\n]/.test(worktree) || argv[0]?.includes("=") || !argv.every((arg) => /^[A-Za-z0-9_.,:/@+=-]+$/.test(arg)))
    return undefined
  const command = `cd '${worktree}' && ${argv.join(" ")}`
  const verdict = inspectionSequence(command, worktree, mode, (directory) => directory === worktree)
  return verdict.ok && verdict.kind === "verification" ? command : undefined
}

function selectGates(specs: readonly GateSpec[], names: readonly string[] | undefined): GateSpec[] {
  if (!names || names.length === 0) return [...specs]
  const byId = new Map(specs.map((spec) => [spec.id, spec]))
  const unknown = names.filter((name) => !byId.has(name))
  if (unknown.length > 0) {
    throw new Error(`unknown gate(s): ${unknown.join(", ")}; available: ${specs.map((spec) => spec.id).join(", ")}`)
  }
  return names.map((name) => byId.get(name)!).filter(Boolean)
}

function gitFailure(result: {
  readonly error?: Error
  readonly status: number | null
  readonly stderr?: Buffer
}): string {
  const stderr = result.stderr?.toString("utf8").trim()
  return result.error?.message ?? (stderr || `git exited ${String(result.status)}`)
}

function safeName(value: string): string {
  return value.replace(/[^a-zA-Z0-9._-]+/g, "-")
}

function validateLoopFindings(findings: readonly LoopFinding[] | undefined): LoopFinding[] {
  if (!findings) throw new Error("findings are required")
  const seen = new Set<string>()
  return findings.map((finding) => {
    if (!finding.signature?.trim()) throw new Error("every loop finding needs a signature")
    if (seen.has(finding.signature)) throw new Error(`duplicate loop signature: ${finding.signature}`)
    if (!(SEVERITIES as readonly string[]).includes(finding.severity)) {
      throw new Error(`unknown severity: ${String(finding.severity)}`)
    }
    if (finding.status !== "open" && finding.status !== "fixed" && finding.status !== "rejected") {
      throw new Error(`unknown loop status: ${String(finding.status)}`)
    }
    seen.add(finding.signature)
    return finding
  })
}

function requireReviewer(reviewer: string | undefined): string {
  if (!reviewer?.trim()) throw new Error("this loop action requires reviewer: the independent challenger identity")
  return reviewer.trim()
}

function validateStop(
  stop: StopReason,
  decision: ReturnType<typeof convergence>,
  rounds: number,
  maxRounds: number,
  note: string | undefined,
): void {
  if (!(STOP_REASONS as readonly string[]).includes(stop)) throw new Error(`unknown stop reason: ${stop}`)
  if (stop === "converged" && !decision.converged) {
    throw new Error(`cannot record convergence: ${decision.reason}`)
  }
  if (stop === "plateau" && decision.stop !== "plateau") {
    throw new Error(`cannot record a plateau: ${decision.reason}`)
  }
  if (stop === "non-converging" && decision.stop !== "non-converging") {
    throw new Error(`cannot record non-convergence: ${decision.reason}`)
  }
  if (stop === "round-limit" && rounds < maxRounds) {
    throw new Error(`round-limit needs ${maxRounds} assessed rounds, found ${rounds}`)
  }
  if ((stop === "authority-required" || stop === "drift" || stop === "unavailable-reviewer") && !note?.trim()) {
    throw new Error(`${stop} requires a note explaining the stop`)
  }
}
