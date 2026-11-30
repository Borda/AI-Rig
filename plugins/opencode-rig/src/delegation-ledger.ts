/**
 * Local, append-only delegation ledger.
 *
 * Every delegation and every later outcome correction is one JSON line under
 * `<artifactRoot>/delegation/`. The ledger is never rewritten: earlier bytes stay
 * untouched and readers take the last record per delegation id. Full child
 * answers live beside it under `reports/`, redacted without truncation.
 *
 * The ledger is private to the machine. It must never be shipped, transmitted,
 * or staged by Git, so writes are refused when the artifact root is provably not
 * ignored. A directory with no Git staging surface (non-repository, Git
 * unavailable) is allowed through because it cannot be staged here.
 */

import { appendFileSync, chmodSync, lstatSync, readFileSync, writeFileSync } from "node:fs"
import { spawnSync } from "node:child_process"
import { isAbsolute, join, relative, sep } from "node:path"
import { redact, redactAll } from "./journal.ts"
import { ensureDir } from "./util/fsx.ts"
import { PLUGIN_VERSION } from "./version.ts"

export const DELEGATION_LEDGER_SCHEMA = 1
export const LEDGER_DIRECTORY = "delegation"
export const LEDGER_FILENAME = "delegations.jsonl"
export const REPORTS_DIRECTORY = "reports"
/** Summary prose is capped on purpose; report bodies are not. */
export const SUMMARY_LIMIT = 500

export type DelegationOutcome = "pass" | "fail" | "blocked"
export type DelegationGateStatus = "passed" | "failed" | "skipped"

export interface DelegationGateResult {
  readonly id: string
  readonly status: DelegationGateStatus
}

export interface DelegationFindings {
  readonly open: number
  readonly blocking: number
}

export interface DelegationTokens {
  readonly input: number
  readonly output: number
  readonly reasoning: number
  readonly cache_read: number
  readonly cache_write: number
}

export interface DelegationRecord {
  readonly schema: number
  readonly kind: "delegation"
  readonly delegation_id: string
  readonly ts: string
  readonly plugin_version: string
  readonly run_id: string
  readonly session_id: string | null
  readonly role: string
  readonly model: string
  readonly routing: string
  readonly task_class: string
  readonly task_summary: string
  readonly owned_paths: readonly string[]
  readonly acceptance_check: string
  readonly outcome: DelegationOutcome
  readonly reason: string
  readonly changed: readonly string[]
  readonly violations: readonly string[]
  readonly acceptance_evidence: string
  readonly gates: readonly DelegationGateResult[]
  readonly findings: DelegationFindings | null
  readonly tokens: DelegationTokens | null
  readonly cost_usd: number | null
  readonly duration_ms: number | null
}

export interface DelegationOutcomeRecord {
  readonly schema: number
  readonly kind: "outcome"
  readonly delegation_id: string
  readonly ts: string
  readonly run_id: string
  readonly outcome: DelegationOutcome
  readonly gates: readonly DelegationGateResult[]
  readonly findings: DelegationFindings | null
  readonly reason: string
}

export type DelegationLedgerRecord = DelegationRecord | DelegationOutcomeRecord

export interface DelegationRecordInput {
  readonly delegation_id: string
  readonly run_id: string
  readonly session_id?: string | null
  readonly role: string
  readonly model: string
  readonly routing?: string
  readonly task_class: string
  readonly task_summary: string
  readonly owned_paths: readonly string[]
  readonly acceptance_check: string
  readonly outcome: DelegationOutcome
  readonly reason?: string
  readonly changed?: readonly string[]
  readonly violations?: readonly string[]
  readonly acceptance_evidence?: string
  readonly gates?: readonly DelegationGateResult[]
  readonly findings?: DelegationFindings | null
  readonly tokens?: DelegationTokens | null
  readonly cost_usd?: number | null
  readonly duration_ms?: number | null
  readonly ts?: string
  readonly plugin_version?: string
}

export interface DelegationOutcomeInput {
  readonly delegation_id: string
  readonly run_id: string
  readonly outcome: DelegationOutcome
  readonly gates?: readonly DelegationGateResult[]
  readonly findings?: DelegationFindings | null
  readonly reason?: string
  readonly ts?: string
}

/** One delegation with its identity record and the last correction for it. */
export interface DelegationLedgerEntry {
  readonly delegation: DelegationRecord
  readonly outcome?: DelegationOutcomeRecord
  readonly last: DelegationLedgerRecord
}

export interface DelegationLedgerRead {
  readonly entries: readonly DelegationLedgerEntry[]
  /** Ledger lines that were not parseable delegation records. */
  readonly skipped: number
  /** Outcome records whose delegation record is absent. */
  readonly orphaned: number
}

/** Artifact-root ignore state; only a proven `false` blocks a write. */
export interface ArtifactIgnore {
  readonly ignored: boolean | "unknown"
  readonly reason: string
  readonly directive?: string
}

const OUTCOMES: ReadonlySet<string> = new Set<DelegationOutcome>(["pass", "fail", "blocked"])
const GATE_STATUSES: ReadonlySet<string> = new Set<DelegationGateStatus>(["passed", "failed", "skipped"])
const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9._-]*$/

export function ledgerDirectory(artifactRoot: string): string {
  return join(artifactRoot, LEDGER_DIRECTORY)
}

export function ledgerPath(artifactRoot: string): string {
  return join(ledgerDirectory(artifactRoot), LEDGER_FILENAME)
}

export function reportPath(artifactRoot: string, delegationID: string): string {
  if (!SAFE_ID.test(delegationID) || delegationID.includes("..")) {
    throw new Error(`invalid delegation id: ${delegationID}`)
  }
  return join(ledgerDirectory(artifactRoot), REPORTS_DIRECTORY, `${delegationID}.md`)
}

/** Redacted and bounded prose for a ledger summary field. */
function summary(value: string): string {
  return redact(value).slice(0, SUMMARY_LIMIT)
}

function appendLedgerLine(artifactRoot: string, record: DelegationLedgerRecord): void {
  const path = ledgerPath(artifactRoot)
  ensureDir(ledgerDirectory(artifactRoot))
  appendFileSync(path, `${JSON.stringify(record)}\n`, { encoding: "utf8", mode: 0o600 })
  chmodSync(path, 0o600)
}

export function appendDelegationRecord(artifactRoot: string, input: DelegationRecordInput): DelegationRecord {
  const record: DelegationRecord = {
    schema: DELEGATION_LEDGER_SCHEMA,
    kind: "delegation",
    delegation_id: input.delegation_id,
    ts: input.ts ?? new Date().toISOString(),
    plugin_version: input.plugin_version ?? PLUGIN_VERSION,
    run_id: input.run_id,
    session_id: input.session_id ?? null,
    role: input.role,
    model: input.model,
    routing: input.routing ?? "",
    task_class: input.task_class,
    task_summary: summary(input.task_summary),
    owned_paths: [...input.owned_paths],
    acceptance_check: summary(input.acceptance_check),
    outcome: input.outcome,
    reason: input.reason ?? "",
    changed: [...(input.changed ?? [])],
    violations: [...(input.violations ?? [])],
    acceptance_evidence: summary(input.acceptance_evidence ?? ""),
    gates: [...(input.gates ?? [])],
    findings: input.findings ?? null,
    tokens: input.tokens ?? null,
    cost_usd: input.cost_usd ?? null,
    duration_ms: input.duration_ms ?? null,
  }
  appendLedgerLine(artifactRoot, record)
  return record
}

export function appendDelegationOutcome(artifactRoot: string, input: DelegationOutcomeInput): DelegationOutcomeRecord {
  const record: DelegationOutcomeRecord = {
    schema: DELEGATION_LEDGER_SCHEMA,
    kind: "outcome",
    delegation_id: input.delegation_id,
    ts: input.ts ?? new Date().toISOString(),
    run_id: input.run_id,
    outcome: input.outcome,
    gates: [...(input.gates ?? [])],
    findings: input.findings ?? null,
    reason: summary(input.reason ?? ""),
  }
  appendLedgerLine(artifactRoot, record)
  return record
}

/**
 * Store the full child answer once, redacted but not truncated.
 *
 * `wx` refuses to overwrite: a report is evidence of one delegation and a later
 * write must not silently replace it.
 */
export function writeDelegationReport(artifactRoot: string, delegationID: string, body: string): string {
  const path = reportPath(artifactRoot, delegationID)
  ensureDir(join(ledgerDirectory(artifactRoot), REPORTS_DIRECTORY))
  writeFileSync(path, redactAll(body), { encoding: "utf8", mode: 0o600, flag: "wx" })
  chmodSync(path, 0o600)
  return path
}

function asObject(value: unknown): Record<string, unknown> | undefined {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined
}

function text(value: unknown): string | undefined {
  return typeof value === "string" ? value : undefined
}

function count(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined
}

function paths(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((entry): entry is string => typeof entry === "string") : []
}

function gates(value: unknown): DelegationGateResult[] {
  if (!Array.isArray(value)) return []
  const out: DelegationGateResult[] = []
  for (const entry of value) {
    const record = asObject(entry)
    const id = text(record?.id)
    const status = text(record?.status)
    if (id && status && GATE_STATUSES.has(status)) {
      out.push({ id, status: status as DelegationGateStatus })
    }
  }
  return out
}

function findings(value: unknown): DelegationFindings | null {
  const record = asObject(value)
  const open = count(record?.open)
  const blocking = count(record?.blocking)
  return open === undefined || blocking === undefined ? null : { open, blocking }
}

function tokens(value: unknown): DelegationTokens | null {
  const record = asObject(value)
  if (!record) return null
  const input = count(record.input)
  const output = count(record.output)
  const reasoning = count(record.reasoning)
  const cacheRead = count(record.cache_read)
  const cacheWrite = count(record.cache_write)
  if (
    input === undefined ||
    output === undefined ||
    reasoning === undefined ||
    cacheRead === undefined ||
    cacheWrite === undefined
  ) {
    return null
  }
  return { input, output, reasoning, cache_read: cacheRead, cache_write: cacheWrite }
}

function parseDelegation(record: Record<string, unknown>): DelegationRecord | undefined {
  const outcome = text(record.outcome)
  const delegationID = text(record.delegation_id)
  const ts = text(record.ts)
  const runID = text(record.run_id)
  const role = text(record.role)
  const model = text(record.model)
  const taskClass = text(record.task_class)
  const taskSummary = text(record.task_summary)
  const acceptanceCheck = text(record.acceptance_check)
  if (
    !delegationID ||
    !ts ||
    !runID ||
    !role ||
    !model ||
    !taskClass ||
    taskSummary === undefined ||
    acceptanceCheck === undefined ||
    !outcome ||
    !OUTCOMES.has(outcome)
  ) {
    return undefined
  }
  return {
    schema: count(record.schema) ?? DELEGATION_LEDGER_SCHEMA,
    kind: "delegation",
    delegation_id: delegationID,
    ts,
    plugin_version: text(record.plugin_version) ?? "",
    run_id: runID,
    session_id: text(record.session_id) ?? null,
    role,
    model,
    routing: text(record.routing) ?? "",
    task_class: taskClass,
    task_summary: taskSummary,
    owned_paths: paths(record.owned_paths),
    acceptance_check: acceptanceCheck,
    outcome: outcome as DelegationOutcome,
    reason: text(record.reason) ?? "",
    changed: paths(record.changed),
    violations: paths(record.violations),
    acceptance_evidence: text(record.acceptance_evidence) ?? "",
    gates: gates(record.gates),
    findings: findings(record.findings),
    tokens: tokens(record.tokens),
    cost_usd: count(record.cost_usd) ?? null,
    duration_ms: count(record.duration_ms) ?? null,
  }
}

function parseOutcome(record: Record<string, unknown>): DelegationOutcomeRecord | undefined {
  const outcome = text(record.outcome)
  const delegationID = text(record.delegation_id)
  const ts = text(record.ts)
  const runID = text(record.run_id)
  if (!delegationID || !ts || !runID || !outcome || !OUTCOMES.has(outcome)) return undefined
  return {
    schema: count(record.schema) ?? DELEGATION_LEDGER_SCHEMA,
    kind: "outcome",
    delegation_id: delegationID,
    ts,
    run_id: runID,
    outcome: outcome as DelegationOutcome,
    gates: gates(record.gates),
    findings: findings(record.findings),
    reason: text(record.reason) ?? "",
  }
}

function parseLine(line: string): DelegationLedgerRecord | undefined {
  let value: unknown
  try {
    value = JSON.parse(line)
  } catch {
    return undefined
  }
  const record = asObject(value)
  if (!record || count(record.schema) === undefined) return undefined
  if (record.kind === "delegation") return parseDelegation(record)
  if (record.kind === "outcome") return parseOutcome(record)
  return undefined
}

/**
 * Read the ledger without ever rewriting it.
 *
 * Malformed or unknown lines are skipped and counted, so a partial write or a
 * hand edit cannot crash a reader. The last record per delegation id wins.
 */
export function readDelegationRecords(artifactRoot: string): DelegationLedgerRead {
  let content: string
  try {
    content = readFileSync(ledgerPath(artifactRoot), "utf8")
  } catch {
    return { entries: [], skipped: 0, orphaned: 0 }
  }
  let skipped = 0
  let orphaned = 0
  const byID = new Map<
    string,
    { delegation?: DelegationRecord; outcome?: DelegationOutcomeRecord; last?: DelegationLedgerRecord }
  >()
  for (const line of content.split("\n")) {
    if (line.trim() === "") continue
    const record = parseLine(line)
    if (!record) {
      skipped += 1
      continue
    }
    const current = byID.get(record.delegation_id) ?? {}
    current.last = record
    if (record.kind === "delegation") current.delegation = record
    else current.outcome = record
    byID.set(record.delegation_id, current)
  }
  const entries: DelegationLedgerEntry[] = []
  for (const value of byID.values()) {
    if (!value.delegation || !value.last) {
      orphaned += 1
      continue
    }
    entries.push({ delegation: value.delegation, outcome: value.outcome, last: value.last })
  }
  entries.sort((left, right) => left.delegation.ts.localeCompare(right.delegation.ts))
  return { entries, skipped, orphaned }
}

/**
 * Ask Git whether the artifact root is ignored.
 *
 * This repeats `doctor.ts`'s check instead of importing it: the write path must
 * not depend on a diagnostic module, and a test runs both on the same fixture.
 * Only a proven `false` (a work tree that says "not ignored") blocks a write.
 */
export function artifactRootIgnore(projectRoot: string, artifactRoot: string): ArtifactIgnore {
  const artifactPath = relative(projectRoot, artifactRoot).split(sep).join("/")
  if (artifactPath === "" || artifactPath === ".") {
    return { ignored: false, reason: "artifact root is the project root" }
  }
  if (artifactPath === ".." || artifactPath.startsWith("../") || isAbsolute(artifactPath)) {
    return { ignored: "unknown", reason: "outside project" }
  }
  // A symlinked root could follow a link to a non-ignored target the logical check-ignore never sees.
  if (lstatSync(artifactRoot, { throwIfNoEntry: false })?.isSymbolicLink()) {
    return { ignored: false, reason: "artifact root is a symlink; refusing a link that escapes the ignore proof" }
  }
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.toUpperCase().startsWith("GIT_")))
  const repository = spawnSync("git", ["rev-parse", "--is-inside-work-tree"], { cwd: projectRoot, env })
  if (repository.error) return { ignored: "unknown", reason: "git unavailable" }
  if (repository.status !== 0) return { ignored: "unknown", reason: "non-repository" }
  const result = spawnSync("git", ["check-ignore", "--quiet", "--", `${artifactPath}/`], { cwd: projectRoot, env })
  if (result.error) return { ignored: "unknown", reason: "git unavailable" }
  if (result.status === 0) return { ignored: true, reason: "ignored" }
  if (result.status === 1) return { ignored: false, reason: "not ignored", directive: `${artifactPath}/` }
  return { ignored: "unknown", reason: "git check-ignore failed" }
}

/**
 * Refuse a ledger write that Git could stage.
 *
 * Callers run this before dispatch, so an unrecordable delegation spends no
 * tokens. Non-repositories and Git-unavailable directories pass: they have no
 * staging surface here.
 */
export function assertArtifactRootIgnored(projectRoot: string, artifactRoot: string): void {
  const check = artifactRootIgnore(projectRoot, artifactRoot)
  if (check.ignored !== false) return
  const remedy = check.directive
    ? `add '${check.directive}' to .gitignore so the ledger and reports cannot be staged`
    : check.reason
  throw new Error(`delegation ledger refuses to write under ${artifactRoot}: ${remedy}`)
}
