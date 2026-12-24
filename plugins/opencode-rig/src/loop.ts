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

/**
 * Review scope of one round: `full` assesses the whole change under review,
 * `delta` only the code changed since the previous round's snapshot.
 */
export const LOOP_SCOPES = ["full", "delta"] as const

export type LoopScope = (typeof LOOP_SCOPES)[number]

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
  /**
   * Optional review scope. A round is compared only with the latest earlier
   * round of the same scope; rounds without one form a single unscoped class,
   * so a ledger written before scopes existed compares with the previous round.
   */
  readonly scope?: LoopScope
  readonly stop_reason?: StopReason
  readonly note?: string
}

export interface RoundScore {
  readonly round: number
  /** Review scope the round declared, absent for an unscoped round. */
  readonly scope?: LoopScope
  /** Round a scoped round is compared with; absent for an unscoped round or a baseline for its scope. */
  readonly base?: number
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
 * rewriting history. A superseding record that declares no scope keeps the
 * latest scope an earlier record of the same round declared, so a terminal
 * marker cannot turn a delta round into an unscoped one.
 */
export function latestPerRound(records: readonly LoopRecord[]): LoopRecord[] {
  const byRound = new Map<number, LoopRecord>()
  for (const record of records) {
    const scope = record.scope ?? byRound.get(record.round)?.scope
    byRound.set(record.round, scope === record.scope ? record : { ...record, scope })
  }
  return [...byRound.values()].sort((left, right) => left.round - right.round)
}

/** Replay the entry rule over the effective history before a caller uses it. */
function validatedLoopRounds(records: readonly LoopRecord[]): LoopRecord[] {
  // Check stored order before a replacement row can hide the schema it replaced.
  let seenModernSchema = false
  for (const record of records) {
    // An unknown scope must not fall back to the unscoped previous-round comparison.
    const scope: unknown = record.scope
    if (scope !== undefined && !(LOOP_SCOPES as readonly unknown[]).includes(scope))
      throw new Error(`invalid-loop-scope: round ${record.round}`)
    if (record.schema !== 1) seenModernSchema = true
    else if (seenModernSchema) throw new Error("loop-schema-downgrade")
  }
  const rounds = latestPerRound(records)
  // One ledger uses one comparison regime: a scoped round beside an unscoped one would add a free baseline.
  if (rounds.some((round) => round.scope === undefined) && rounds.some((round) => round.scope !== undefined))
    throw new Error("loop-scope-mixed")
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
function siblingRounds(directory: string, prior: string): LoopRecord[] {
  const sibling = join(dirname(directory), prior)
  const path = join(sibling, "loop.jsonl")
  if (!lstatSync(sibling).isDirectory() || !lstatSync(path).isFile()) throw new Error("invalid prior loop path")
  const records = readLines(path).map((line) => JSON.parse(line) as LoopRecord)
  if (records.some((row) => row.run_id !== prior || !isSeverityRecord(row))) throw new Error("invalid prior loop")
  return validatedLoopRounds(records)
}

/** The final round of the run a replacement names, which must have ended at a blocking stop. */
function stoppedRun(directory: string, prior: string): LoopRecord {
  const last = siblingRounds(directory, prior).at(-1)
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

/** Open rounds, the latest included, from which a finding counts as long-unresolved. */
export const LONG_UNRESOLVED_ROUNDS = 3

/** Most linked runs one report follows. */
const MAX_LINKED_RUNS = 64

export interface LongUnresolvedFinding {
  readonly signature: string
  readonly severity: Severity
  /** Every round that held the finding open, oldest first. */
  readonly rounds: readonly { readonly run_id: string; readonly round: number }[]
  /** `class@component` of the latest occurrence, a hint for grouping findings that one redesign would settle. */
  readonly group?: string
}

export interface LongUnresolved {
  readonly findings: readonly LongUnresolvedFinding[]
  /** Linked runs read, oldest first, this run last. */
  readonly runs: readonly string[]
  /** Why older linked runs could not be read, so the counts may be too low. */
  readonly incomplete?: string
}

/** Signature and invariant make two findings one defect; the class and component pair only groups them. */
function defectKeys(finding: LoopFinding): string[] {
  return evidenceLines(finding).keys.filter((key) => !key.startsWith("pair:"))
}

function groupHint(finding: LoopFinding): string | undefined {
  const pair = evidenceLines(finding).keys.find((key) => key.startsWith("pair:"))
  return pair && (JSON.parse(pair.slice("pair:".length)) as string[]).join("@")
}

/** Follow the recorded `replacement-run:` decisions back. A run that cannot be read ends the walk and is reported. */
function linkedHistory(directory: string, runId: string, records: readonly LoopRecord[]) {
  const history = [{ run_id: runId, rounds: validatedLoopRounds(records) }]
  const seen = new Set([runId])
  let current = runId
  try {
    for (;;) {
      const prior = replacementSource(join(dirname(directory), current), current)
      if (!prior) return { history }
      if (seen.has(prior) || seen.size >= MAX_LINKED_RUNS) throw new Error(`replacement chain does not end at ${prior}`)
      history.unshift({ run_id: prior, rounds: siblingRounds(directory, prior) })
      seen.add(prior)
      current = prior
    }
  } catch (error) {
    return { history, incomplete: error instanceof Error ? error.message : String(error) }
  }
}

/**
 * Name each finding of medium severity or above that the latest round holds
 * open and that was open in at least two earlier rounds, counted over this run
 * and every run it replaces.
 *
 * Occurrences match by signature or `invariant:` text, directly or through
 * another recorded occurrence, so a reworded finding keeps its age. Rounds that
 * recorded the finding as fixed or rejected add none. The report never changes
 * a score or a stop. `path` is the ledger file of the run `records` belong to.
 */
export function longUnresolved(path: string, records: readonly LoopRecord[]): LongUnresolved {
  const directory = dirname(path)
  const runId = basename(directory)
  const { history, incomplete } = linkedHistory(directory, runId, records)
  const related = new Map<string, Set<string>>()
  for (const finding of history.flatMap((run) => run.rounds.flatMap((round) => round.findings))) {
    const keys = defectKeys(finding)
    for (const key of keys) related.set(key, new Set([...(related.get(key) ?? []), ...keys]))
  }
  const latest = history.at(-1)?.rounds.at(-1)
  const findings: LongUnresolvedFinding[] = []
  for (const finding of latest?.findings ?? []) {
    if (finding.status !== "open" || WEIGHTS[finding.severity] < WEIGHTS.medium) continue
    const keys = new Set(defectKeys(finding))
    // A set grows while it is iterated, so this reaches keys connected through several occurrences.
    for (const key of keys) for (const next of related.get(key) ?? []) keys.add(next)
    const rounds = history.flatMap((run) =>
      run.rounds
        .filter((round) =>
          round.findings.some((item) => item.status === "open" && defectKeys(item).some((key) => keys.has(key))),
        )
        .map((round) => ({ run_id: run.run_id, round: round.round })),
    )
    if (rounds.length < LONG_UNRESOLVED_ROUNDS) continue
    const group = groupHint(finding)
    findings.push({ signature: finding.signature, severity: finding.severity, rounds, ...(group ? { group } : {}) })
  }
  findings.sort(
    (left, right) =>
      WEIGHTS[right.severity] * right.rounds.length - WEIGHTS[left.severity] * left.rounds.length ||
      (left.signature < right.signature ? -1 : 1),
  )
  return { findings, runs: history.map((run) => run.run_id), ...(incomplete ? { incomplete } : {}) }
}

/** Print the report the parent acts on before the next fix, or that nothing qualifies. */
export function renderLongUnresolved(report: LongUnresolved): string {
  const gap = report.incomplete
    ? ` Older linked runs could not be read (${report.incomplete}); count them by hand.`
    : ""
  if (!report.findings.length) return `Long-unresolved: none.${gap}`
  const lines = report.findings.map((finding) => {
    const rounds = finding.rounds.map((entry) => `${entry.run_id} round ${entry.round}`).join(", ")
    const group = finding.group ? ` [${finding.group}]` : ""
    return `- ${finding.signature} (${finding.severity})${group}: open in ${finding.rounds.length} rounds: ${rounds}`
  })
  return [
    `Long-unresolved: ${report.findings.length}. Weigh a redesign before the next fix or stop question (convergence reference, "Long-unresolved findings").${gap}`,
    ...lines,
  ].join("\n")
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
 * Index of the row that the row at `index` is compared with: the latest
 * earlier row of the same scope. Rounds without a scope share one unscoped
 * class, so a ledger written before scopes existed keeps comparing each round
 * with the previous one. Undefined when the round is a baseline for its scope.
 */
function comparableIndex(rows: readonly RoundScore[], index: number, scope: LoopScope | undefined): number | undefined {
  for (let earlier = index - 1; earlier >= 0; earlier -= 1) if (rows[earlier]?.scope === scope) return earlier
  return undefined
}

/**
 * Match identities against earlier rounds only, including closed findings.
 * An old identity takes precedence in the shares, but never hides a regression.
 * Shares use the open count of the comparable round (see `comparableIndex`);
 * the plateau kind stays tied to the immediately previous round.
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
    const baseIndex = comparableIndex(rows, rows.length, record.scope)
    const base = baseIndex === undefined ? undefined : rows[baseIndex]
    const count = base?.open
    const shares = count ? { old: old / count, induced: induced / count, missed: missed / count } : undefined
    const repeats = SEVERITIES.reduce((total, severity) => total + bySeverity[severity].old, 0)
    const plateauKind = !previous || !open ? "none" : !repeats ? "whack-a-mole" : repeats === open ? "stuck" : "mixed"
    rows.push({
      round: record.round,
      ...(record.scope ? { scope: record.scope } : {}),
      // Unscoped rows keep their earlier shape; only a scoped row names its comparable round.
      ...(record.scope && base ? { base: base.round } : {}),
      weighted,
      bySeverity,
      open,
      shares,
      plateauKind,
      regression,
      unknownOrigins,
    })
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

/** Whether the row at `index` reads slow against its comparable round. */
function slowReading(rows: readonly RoundScore[], index: number): boolean {
  const latest = rows[index]
  if (!latest) return false
  const baseIndex = comparableIndex(rows, index, latest.scope)
  const base = baseIndex === undefined ? undefined : rows[baseIndex]
  return base !== undefined && slow(base, latest)
}

/** Describe a score change; a scoped round also names its scope and comparable round. */
function describeChange(base: RoundScore | undefined, latest: RoundScore): string {
  if (!base) return `${latest.weighted} (${latest.scope ?? "unscoped"} baseline)`
  const change = `${base.weighted} -> ${latest.weighted}`
  return latest.scope ? `${change} (${latest.scope}, vs round ${base.round})` : change
}

/**
 * Apply structural stops independently of score, including on a fast decrease.
 *
 * Score readings (slow, converging, plateau, non-converging) compare a round
 * with its comparable round: the latest earlier round of the same scope, where
 * rounds without a scope share one unscoped class. Two
 * consecutive slow readings of one scope stop the loop. A resolver-edit
 * regression and consecutive whack-a-mole rounds stay tied to the immediately
 * previous round. A latest `delta` round never converges: with no open
 * findings it reads `delta-unconfirmed`, and the loop needs a `full` round.
 */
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
    const baseIndex = comparableIndex(rows, index, latest.scope)
    const change = describeChange(baseIndex === undefined ? undefined : rows[baseIndex], latest)
    const isSlow = slowReading(rows, index)
    // The previous reading of the same scope is the comparable round's own reading.
    const repeatedSlow = isSlow && baseIndex !== undefined && slowReading(rows, baseIndex)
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
  const lastIndex = rows.length - 1
  const latest = rows[lastIndex]
  if (!latest) return { converged: false, reason: "incomplete history" }
  const delta = latest.scope === "delta"
  if (delta && latest.weighted === 0)
    return {
      converged: false,
      reason: "delta-unconfirmed: the delta round has no open findings. Run a full round before ending the loop.",
    }
  if (latest.weighted === 0) return { converged: true, stop: "converged", reason: "no open findings" }
  const baseIndex = comparableIndex(rows, lastIndex, latest.scope)
  if (baseIndex === undefined)
    return {
      converged: false,
      reason: latest.scope
        ? `baseline for ${latest.scope} scope; convergence needs a later ${latest.scope} round${delta ? " and a full round" : ""}`
        : "baseline only; convergence needs a second validated round",
    }
  const previous = rows[baseIndex]
  if (!previous) return { converged: false, reason: "incomplete history" }
  const change = describeChange(previous, latest)
  if (slow(previous, latest))
    return { converged: false, reason: `slow ${change}. Change tactics before dispatching more fixes.` }
  if (latest.weighted < previous.weighted)
    return delta
      ? { converged: false, reason: `${change}. A delta round never ends the loop; run a full round to confirm.` }
      : { converged: true, stop: "converged", reason: change }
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
    const comparison = row.scope
      ? ` (${row.scope}, ${row.base === undefined ? "baseline" : `vs round ${row.base}`})`
      : ""
    return `Shares round ${row.round}${comparison}: ${parts.join(", ")}; plateau-kind: ${row.plateauKind}`
  })
  const scoped = rows.some((row) => row.scope) ? " A scoped round uses the latest earlier round of the same scope." : ""
  const legend = `Severity cells = old + new. Shares use the previous open count: OLD repeated, INDUCED resolver edits, MISSED coverage gaps (unknown origins included). Original changes are excluded.${scoped}`
  return [header, divider, ...body, "", legend, ...shares, ...tactics(latest)].join("\n")
}
