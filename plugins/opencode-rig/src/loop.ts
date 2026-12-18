/**
 * Adversarial convergence ledger.
 *
 * The ledger is append-only: correcting a round means appending a new record,
 * never rewriting history. Convergence requires halving the open weighted
 * total after a validated baseline and passing the structural checks.
 */

import { appendFileSync, lstatSync } from "node:fs"
import { basename, dirname, join } from "node:path"
import { validateRunIdentity } from "./run.ts"
import { readLines } from "./util/fsx.ts"
import { SEVERITIES, type Severity } from "./findings.ts"

export const WEIGHTS: Record<Severity, number> = {
  security: 20,
  critical: 10,
  high: 6,
  medium: 4,
  low: 2,
  nit: 1,
}

export const STOP_REASONS = [
  "converged",
  "slow",
  "plateau",
  "non-converging",
  "round-limit",
  "unavailable-reviewer",
  "authority-required",
  "drift",
] as const

export type StopReason = (typeof STOP_REASONS)[number]

/**
 * Schema written by new assessed rounds. Schema 1 rounds (no finding entries)
 * stay readable and keep their original schema when finalized.
 */
export const LOOP_SCHEMA = 2

export interface LoopFinding {
  readonly signature: string
  readonly severity: Severity
  readonly status: "open" | "fixed" | "rejected"
  /** What the reviewer found. Required on every finding unless it repeats its previous occurrence exactly. */
  readonly found?: string
  /** Evidence the reviewer read or ran, or that proves the closure. Required under the same condition as `found`. */
  readonly evidence?: string
  /** Why the finding matters at its tier. Required under the same condition as `found`. */
  readonly why?: string
}

export interface LoopRecord {
  readonly schema: number
  readonly run_id: string
  readonly round: number
  readonly reviewer: string
  readonly source_digest: string
  readonly findings: readonly LoopFinding[]
  readonly weighted: number
  readonly stop_reason?: StopReason
  readonly note?: string
}

export interface RoundScore {
  readonly round: number
  readonly weighted: number
  readonly bySeverity: Record<Severity, { old: number; new: number }>
  readonly open: number
  readonly shares?: { old: number; induced: number; missed: number }
  readonly plateauKind: "none" | "stuck" | "mixed" | "whack-a-mole"
  readonly regression: boolean
  readonly unknownOrigins: number
}

function isSeverity(value: string): value is Severity {
  return (SEVERITIES as readonly string[]).includes(value)
}

export interface Residue {
  readonly weighted: number
  readonly open: number
  readonly security: number
  readonly critical: number
}

/**
 * Score one set of findings by severity. Only open findings weigh anything.
 */
export function score(findings: readonly LoopFinding[]): Residue {
  let weighted = 0
  let open = 0
  let security = 0
  let critical = 0
  for (const finding of findings) {
    if (finding.status !== "open") continue
    open += 1
    weighted += WEIGHTS[finding.severity]
    if (finding.severity === "security") security += 1
    if (finding.severity === "critical") critical += 1
  }
  return { weighted, open, security, critical }
}

const ENTRY_FIELDS = ["found", "evidence", "why"] as const

/** Read decision fields line by line. A `probe:` line starts quoted output, whose entire body is opaque. */
function evidenceLines(finding: LoopFinding) {
  const origins = new Set<string>()
  const keys = [`signature:${finding.signature}`]
  let limited = false
  let independent = false
  let component = ""
  let defect = ""
  for (const line of finding.evidence?.split("\n") ?? []) {
    const field = /^(origin|generation|invariant|component|class|independent):/i.exec(line)
    if (!field) {
      if (/^\s*probe:/i.test(line)) break
      continue
    }
    const text = line.slice(field[0].length).trim().replace(/\s+/g, " ")
    const value = text.toLowerCase()
    if (isBlankFindingEntry(text)) continue
    switch (field[0].toLowerCase()) {
      case "independent:":
        independent = true
        break
      case "origin:": {
        const label = value.split(" ", 1)[0]?.replace(/[.,;:]+$/, "")
        if (label && ["resolver-edit", "original-change", "earlier-snapshot", "scope-added", "undated"].includes(label))
          origins.add(label)
        break
      }
      case "generation:":
        limited ||= Number(/^[0-9]+\b/.exec(value)?.[0]) >= 2
        break
      case "invariant:":
        keys.push("invariant:" + text)
        break
      case "component:":
        component ||= text
        break
      case "class:":
        defect ||= text
    }
  }
  if (component && defect) keys.push("pair:" + JSON.stringify([defect, component]))
  return { origins, keys, limited, independent }
}

/** Treat Unicode White_Space and the byte order mark as blank entry text. */
function isBlankFindingEntry(value: string): boolean {
  return /^[\p{White_Space}\uFEFF]*$/u.test(value)
}

/**
 * Whether a finding repeats its previous occurrence exactly: same status,
 * same severity and the same three entries, each compared as recorded.
 */
function repeatsUnchanged(finding: LoopFinding, before: LoopFinding): boolean {
  return (
    before.status === finding.status &&
    before.severity === finding.severity &&
    ENTRY_FIELDS.every((field) => before[field] === finding[field])
  )
}

/**
 * Require the finding entries on every finding the round records, whatever its status.
 *
 * Every finding, open, fixed or rejected, needs non-blank `found`,
 * `evidence` and `why`. The one exemption is an occurrence that repeats the
 * previous round's occurrence of its signature exactly (same status,
 * severity and entries), so a loop started before closed findings needed
 * entries can keep carrying an older finding unchanged. A finding that is
 * new, reopened, closed, re-tiered, or whose entries changed or were dropped
 * carries all three. `previous` is the latest earlier record, or undefined
 * for the baseline. Throws `finding-missing-<field>: <signature>` for the
 * first gap. Replay shares `limitedSignatures` across effective rounds so a
 * rejection with replacement evidence cannot reset the generation limit.
 */
export function validateFindingEntries(
  findings: readonly LoopFinding[],
  previous: LoopRecord | undefined,
  limitedSignatures = new Set<string>(),
): void {
  const earlier = new Map<string, LoopFinding>()
  for (const finding of previous?.findings ?? []) {
    earlier.set(finding.signature, finding)
    if (evidenceLines(finding).limited) limitedSignatures.add(finding.signature)
  }
  for (const finding of findings) {
    const before = earlier.get(finding.signature)
    if (before && repeatsUnchanged(finding, before)) continue
    for (const field of ENTRY_FIELDS) {
      const value: unknown = finding[field]
      if (typeof value !== "string" || isBlankFindingEntry(value))
        throw new Error(`finding-missing-${field}: ${finding.signature}`)
    }
    // A closure may replace the original evidence with proof of the fix.
    const priorLimited = limitedSignatures.has(finding.signature)
    const { limited } = evidenceLines(finding)
    if (finding.status === "fixed" && (priorLimited || limited))
      throw new Error(`generation-limit: revert the fix chain and escalate or reject ${finding.signature}`)
    if (finding.status === "open" && priorLimited && !limited)
      throw new Error(`generation-downgrade: ${finding.signature}`)
  }
}

/**
 * The latest record for each round. Finalization appends a terminal marker with
 * the same round number, so a later record supersedes an earlier one without
 * rewriting history.
 */
export function latestPerRound(records: readonly LoopRecord[]): LoopRecord[] {
  const byRound = new Map<number, LoopRecord>()
  for (const record of records) byRound.set(record.round, record)
  return [...byRound.values()].sort((left, right) => left.round - right.round)
}

/** Replay the entry rule over the effective history before a caller uses it. */
function validatedLoopRounds(records: readonly LoopRecord[]): LoopRecord[] {
  // Check stored order before a replacement row can hide the schema it replaced.
  let seenModernSchema = false
  for (const record of records) {
    if (record.schema !== 1) seenModernSchema = true
    else if (seenModernSchema) throw new Error("loop-schema-downgrade")
  }
  const rounds = latestPerRound(records)
  const limitedSignatures = new Set<string>()
  let previous: LoopRecord | undefined
  for (const record of rounds) {
    if (record.schema !== 1) validateFindingEntries(record.findings, previous, limitedSignatures)
    else if (previous !== undefined && previous.schema !== 1) throw new Error("loop-schema-downgrade")
    previous = record
  }
  return rounds
}

/** Return the latest round only after its effective history passes entry validation. */
export function latestRecord(records: readonly LoopRecord[]): LoopRecord | undefined {
  return validatedLoopRounds(records).at(-1)
}

/** Read the stopped run ID from the decision recorded before a replacement baseline. */
function replacementSource(directory: string, runId: string): string | undefined {
  const journal = join(directory, "journal.jsonl")
  const info = lstatSync(journal, { throwIfNoEntry: false })
  if (!info) return undefined
  if (!info.isFile()) throw new Error("invalid loop journal")
  let prior: string | undefined
  for (const line of readLines(journal)) {
    const entry = JSON.parse(line)
    if (entry.event !== "decision" || !entry.text.trim().startsWith("replacement-run:")) continue
    const id = entry.text.trim().slice("replacement-run:".length).trim()
    validateRunIdentity(basename(dirname(directory)), id)
    if (entry.run_id !== runId || id === runId || (prior && prior !== id))
      throw new Error("conflicting replacement run identity")
    prior = id
  }
  return prior
}

/** A binding cannot skip a damaged row and fall back to an older verdict as a display read might. */
function stoppedRun(directory: string, prior: string): LoopRecord {
  const sibling = join(dirname(directory), prior)
  const path = join(sibling, "loop.jsonl")
  if (!lstatSync(sibling).isDirectory() || !lstatSync(path).isFile()) throw new Error("invalid prior loop path")
  const records = readLines(path).map((line) => JSON.parse(line) as LoopRecord)
  if (records.some((row) => row.run_id !== prior || !isSeverityRecord(row))) throw new Error("invalid prior loop")
  const last = latestRecord(records)
  if (!last?.stop_reason || !STOP_REASONS.includes(last.stop_reason) || last.stop_reason === "converged")
    throw new Error("replacement requires a blocking stop")
  return last
}

/** Every replacement baseline must account for the previous run's open findings, including inherited ones. */
function validateReplacementBaseline(path: string, baseline: LoopRecord): void {
  const directory = dirname(path)
  const id = replacementSource(directory, baseline.run_id)
  if (!id) return
  const stopped = stoppedRun(directory, id)
  const assessed = new Map(baseline.findings.map((finding) => [finding.signature, finding]))
  for (const prior of stopped.findings) {
    if (prior.status === "fixed" || prior.status === "rejected") continue
    if (prior.status !== "open") throw new Error("invalid prior finding status")
    const finding = assessed.get(prior.signature)
    if (!finding || finding.severity !== prior.severity)
      throw new Error(`prior-signature-unresolved: ${prior.signature}`)
    const { origins, independent } = evidenceLines(finding)
    if (finding.status === "open") {
      if (!origins.has("earlier-snapshot")) throw new Error(`missing earlier-snapshot origin: ${prior.signature}`)
    } else if (!independent) throw new Error(`missing independent closure evidence: ${prior.signature}`)
  }
}

/** A mandatory stop permits a terminal marker on the assessed round, never another assessment. */
export function appendLoopRecord(path: string, record: LoopRecord): void {
  const records = readLoop(path)
  const rows = progress(records)
  const { stop } = convergence(rows)
  if (record.stop_reason === "slow" && stop !== "slow")
    throw new Error("cannot record a slow stop without consecutive slow rounds")
  if (stop === "authority-required" || stop === "slow") {
    if (record.round !== rows.at(-1)?.round || !record.stop_reason || record.stop_reason === "converged")
      throw new Error(`round-after-stop: ${stop}. Finalize the loop and request approval for a replacement run.`)
  }
  validatedLoopRounds([...records, record])
  if (!records.length) validateReplacementBaseline(path, record)
  appendFileSync(path, `${JSON.stringify(record)}\n`, "utf8")
}

export function readLoop(path: string): LoopRecord[] {
  return readLines(path)
    .map((line) => {
      try {
        return JSON.parse(line) as LoopRecord
      } catch {
        return undefined
      }
    })
    .filter((record): record is LoopRecord => record !== undefined)
    .filter((record) => isSeverityRecord(record))
}

function isSeverityRecord(record: LoopRecord): boolean {
  return (
    Number.isInteger(record.round) &&
    Array.isArray(record.findings) &&
    record.findings.every((finding) => isSeverity(finding.severity))
  )
}

/**
 * Match identities against earlier rounds only, including closed findings.
 * An old identity takes precedence in the shares, but never hides a regression.
 */
export function progress(records: readonly LoopRecord[]): RoundScore[] {
  const seen = new Set<string>()
  const rows: RoundScore[] = []
  for (const record of validatedLoopRounds(records)) {
    const bySeverity = Object.fromEntries(SEVERITIES.map((severity) => [severity, { old: 0, new: 0 }])) as Record<
      Severity,
      { old: number; new: number }
    >
    const { weighted, open } = score(record.findings)
    const previous = rows.at(-1)
    const current: string[] = []
    let old = 0
    let induced = 0
    let missed = 0
    let regression = false
    let unknownOrigins = 0
    for (const finding of record.findings) {
      const { origins, keys } = evidenceLines(finding)
      current.push(...keys)
      if (finding.status !== "open") continue
      if (origins.has("resolver-edit")) regression = true
      const repeated = keys.some((key) => seen.has(key))
      bySeverity[finding.severity][repeated ? "old" : "new"] += 1
      if (origins.has("original-change")) continue
      if (repeated) old += 1
      else if (origins.has("resolver-edit")) induced += 1
      else {
        missed += 1
        if (origins.size !== 1 || !origins.has("earlier-snapshot")) unknownOrigins += 1
      }
    }
    for (const key of current) seen.add(key)
    const count = previous?.open
    const shares = count ? { old: old / count, induced: induced / count, missed: missed / count } : undefined
    const repeats = SEVERITIES.reduce((total, severity) => total + bySeverity[severity].old, 0)
    const plateauKind = !previous || !open ? "none" : !repeats ? "whack-a-mole" : repeats === open ? "stuck" : "mixed"
    rows.push({ round: record.round, weighted, bySeverity, open, shares, plateauKind, regression, unknownOrigins })
  }
  return rows
}

export interface Convergence {
  readonly converged: boolean
  readonly stop?: StopReason
  readonly reason: string
}

/** A decrease is slow when more than half of the previous weight remains. */
function slow(previous: RoundScore, latest: RoundScore): boolean {
  return latest.weighted < previous.weighted && latest.weighted * 2 > previous.weighted
}

/** Apply structural stops independently of score, including on a fast decrease. */
export function convergence(rows: readonly RoundScore[]): Convergence {
  if (rows.length === 0) return { converged: false, stop: "unavailable-reviewer", reason: "no validated rounds" }
  // Replay mandatory stops before a later score (including zero) can erase them.
  for (const [index, latest] of rows.entries()) {
    const previous = rows[index - 1]
    if (!previous) {
      if (latest.regression)
        return { converged: false, stop: "authority-required", reason: "resolver-edit regression at baseline" }
      continue
    }
    const churn = previous.plateauKind === "whack-a-mole" && latest.plateauKind === "whack-a-mole"
    const change = `${previous.weighted} -> ${latest.weighted}`
    const before = rows[index - 2]
    const isSlow = slow(previous, latest)
    const repeatedSlow = isSlow && before && slow(before, previous)
    const triggers = []
    if (latest.regression) triggers.push("resolver-edit regression")
    if (churn) triggers.push("consecutive whack-a-mole rounds")
    if (triggers.length) {
      const reading = repeatedSlow ? "consecutive slow decreases" : isSlow ? "slow" : "score"
      return {
        converged: false,
        stop: repeatedSlow ? "slow" : "authority-required",
        reason: `${reading} ${change}, ${triggers.join(" and ")}. Stop patching. Ask about a structural alternative.`,
      }
    }
    if (repeatedSlow)
      return {
        converged: false,
        stop: "slow",
        reason: `consecutive slow decreases (${change}). Stop for user decision.`,
      }
  }
  const latest = rows[rows.length - 1]
  if (!latest) return { converged: false, reason: "incomplete history" }
  if (latest.weighted === 0) return { converged: true, stop: "converged", reason: "no open findings" }
  if (rows.length === 1)
    return { converged: false, reason: "baseline only; convergence needs a second validated round" }
  const previous = rows[rows.length - 2]
  if (!previous) return { converged: false, reason: "incomplete history" }
  const change = `${previous.weighted} -> ${latest.weighted}`
  if (slow(previous, latest))
    return { converged: false, reason: `slow ${change}. Change tactics before dispatching more fixes.` }
  if (latest.weighted < previous.weighted) return { converged: true, stop: "converged", reason: change }
  if (latest.weighted === previous.weighted)
    return { converged: false, stop: "plateau", reason: `weight stayed at ${latest.weighted}` }
  return {
    converged: false,
    stop: "non-converging",
    reason: `weight rose from ${previous.weighted} to ${latest.weighted}`,
  }
}

/** Show every tripped tactic, including requirements for an approved continuation. */
function tactics({ shares }: RoundScore): string[] {
  if (!shares) return []
  const actions: string[] = []
  if (shares.old > 0.15)
    actions.push("OLD >15% — no instance fix. Prove the root cause and request redesign on the third occurrence.")
  if (shares.induced > 0.2)
    actions.push(
      "INDUCED >20% — halve lines per finding. Before full review sweep sibling writes by class, rerun all probes and get a clean independent delta review.",
    )
  if (shares.missed > 0.15)
    actions.push(
      "MISSED >15% — hold fixes. Re-review frozen bytes with another engine or higher effort until ≤10% new findings, at most three passes.",
    )
  return actions
}

/** Print the cumulative scores, share denominators and latest dispatch constraints. */
export function renderProgressTable(rows: readonly RoundScore[]): string {
  const latest = rows.at(-1)
  if (!latest) return ""
  const header = "| Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score |"
  const divider = "| --- | --- | --- | --- | --- | --- | --- | --- |"
  const percent = (value: number) => `${Number((100 * value).toFixed(2))}%`
  const body = rows.map((row) => {
    const cell = (severity: Severity) => `${row.bySeverity[severity].old} + ${row.bySeverity[severity].new}`
    return `| ${[row.round, ...SEVERITIES.map(cell), row.weighted].join(" | ")} |`
  })
  // The table keeps its exact shape; the shares and plateau kind follow as one line per round.
  const shares = rows.map((row) => {
    const parts = row.shares
      ? [
          `OLD ${percent(row.shares.old)}`,
          `INDUCED ${percent(row.shares.induced)}`,
          `MISSED ${percent(row.shares.missed)}${row.unknownOrigins ? " (origin-unknown)" : ""}`,
        ]
      : ["no previous open count"]
    return `Shares round ${row.round}: ${parts.join(", ")}; plateau-kind: ${row.plateauKind}`
  })
  const legend =
    "Severity cells = old + new. Shares use the previous open count: OLD repeated, INDUCED resolver edits, MISSED coverage gaps (unknown origins included). Original changes are excluded."
  return [header, divider, ...body, "", legend, ...shares, ...tactics(latest)].join("\n")
}
