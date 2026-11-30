/**
 * Delegation calibration: a read-only rate analysis that only ever proposes.
 *
 * The ledger is the sole input. Groups are `(model, task class)` and rates count
 * the effective outcome, so the last `outcome` correction wins and a delegation
 * with no envelope stays `blocked`. Advisory thresholds decide what is worth
 * reporting:
 *
 * - a group is reportable at `n >= min_samples` (default 3);
 * - `reroute` needs the measured routing model and the best alternative for a
 *   class to both be reportable and the alternative to lead by at least 20
 *   percentage points;
 * - `remove` needs a reportable model with zero passes and at least three
 *   blocked outcomes.
 *
 * Everything else is `keep` or `insufficient evidence`. There is deliberately no
 * import, call, or write path from this module to configuration, `RigOptions`,
 * or the roster: a proposal is written under the ledger directory and the user
 * applies any edit themselves.
 */

import { chmodSync, writeFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { TASK_CLASSES, TASK_CLASS_MODEL, isTaskClass } from "./delegation.ts"
import {
  assertArtifactRootIgnored,
  ledgerDirectory,
  readDelegationRecords,
  type DelegationLedgerRead,
  type DelegationOutcome,
  type DelegationTokens,
} from "./delegation-ledger.ts"
import { redactAll } from "./journal.ts"
import { ensureDir } from "./util/fsx.ts"

export const CALIBRATION_SCHEMA = 1
export const DEFAULT_MIN_SAMPLES = 3
/** A reroute is proposed only when the alternative leads by this rate fraction. */
export const REROUTE_MARGIN = 0.2
/** A model is proposed for removal only after this many blocked outcomes. */
export const REMOVE_BLOCKED_MINIMUM = 3

export type CalibrationAction = "keep" | "reroute" | "remove" | "insufficient evidence"

export interface CalibrationWindow {
  /** Delegations inside the `since` window. */
  readonly records: number
  readonly first: string | null
  readonly last: string | null
}

export interface CalibrationGroup {
  readonly model: string
  readonly task_class: string
  readonly n: number
  readonly pass: number
  readonly fail: number
  readonly blocked: number
  readonly acceptance_rate: number
  readonly blocked_rate: number
  /** Median of `input + output + reasoning + cache` over samples that carry tokens. */
  readonly tokens_median: number | null
  readonly cost_usd_median: number | null
}

export interface CalibrationModelSummary {
  readonly model: string
  readonly n: number
  readonly pass: number
  readonly fail: number
  readonly blocked: number
  readonly acceptance_rate: number
  readonly blocked_rate: number
  readonly tokens_median: number | null
  readonly cost_usd_median: number | null
  readonly classes: readonly CalibrationGroup[]
}

export interface CalibrationClassSummary {
  readonly task_class: string
  readonly n: number
  readonly pass: number
  readonly fail: number
  readonly blocked: number
  readonly acceptance_rate: number
  readonly blocked_rate: number
  /** Model the advisory routing would pick, or `null` when routing is unavailable. */
  readonly routing_model: string | null
  /** Best reportable model for the class, regardless of routing. */
  readonly best_model: string | null
}

export interface CalibrationProposalItem {
  readonly action: CalibrationAction
  readonly model: string
  readonly task_class: string | null
  readonly acceptance_rate: number | null
  readonly recommended_model?: string
  readonly recommended_rate?: number
  readonly reason: string
  readonly replacement_roster?: readonly string[]
}

export interface CalibrationProposal {
  readonly schema: typeof CALIBRATION_SCHEMA
  readonly generated_at: string
  readonly window: CalibrationWindow
  readonly min_samples: number
  readonly models: readonly CalibrationModelSummary[]
  readonly classes: readonly CalibrationClassSummary[]
  readonly proposals: readonly CalibrationProposalItem[]
  readonly notes: readonly string[]
  readonly skipped: number
  readonly orphaned: number
}

export interface CalibrationOptions {
  /** Report groups only at this many samples; defaults to {@link DEFAULT_MIN_SAMPLES}. */
  readonly min_samples?: number
  /** ISO timestamp; earlier delegations are ignored. */
  readonly since?: string
  /** Read-only copy of `delegationRoster` used to compare the current routing. */
  readonly roster?: readonly string[]
  /** Clock override for deterministic tests; defaults to now. */
  readonly now?: Date | string
}

export interface CalibrationFiles {
  readonly json_path: string
  readonly markdown_path: string
}

export interface CalibrationResult extends CalibrationFiles {
  readonly proposal: CalibrationProposal
  readonly summary: string
}

export interface CalibrateInput extends CalibrationOptions {
  readonly artifactRoot: string
  /** When present, a non-ignored artifact root refuses before any write. */
  readonly projectRoot?: string
}

interface Sample {
  readonly ts: string
  readonly model: string
  readonly task_class: string
  readonly outcome: DelegationOutcome
  readonly tokens: number | null
  readonly cost_usd: number | null
}

const ACTION_ORDER: Readonly<Record<CalibrationAction, number>> = {
  remove: 0,
  reroute: 1,
  keep: 2,
  "insufficient evidence": 3,
}

function normalizeMinSamples(value: number | undefined): number {
  if (value === undefined) return DEFAULT_MIN_SAMPLES
  if (!Number.isInteger(value) || value < 1) {
    throw new Error(`calibration min_samples must be a positive integer, got ${value}`)
  }
  return value
}

function sinceMillis(value: string | undefined): number | null {
  if (value === undefined) return null
  const parsed = Date.parse(value)
  if (Number.isNaN(parsed)) throw new Error(`calibration since must be an ISO timestamp, got '${value}'`)
  return parsed
}

function isoNow(value: Date | string | undefined): string {
  if (value === undefined) return new Date().toISOString()
  const date = value instanceof Date ? value : new Date(value)
  if (Number.isNaN(date.getTime())) throw new Error(`calibration time is invalid: ${String(value)}`)
  return date.toISOString()
}

function totalTokens(tokens: DelegationTokens | null): number | null {
  if (tokens === null) return null
  return tokens.input + tokens.output + tokens.reasoning + tokens.cache_read + tokens.cache_write
}

function median(values: readonly number[]): number | null {
  if (values.length === 0) return null
  const sorted = [...values].sort((left, right) => left - right)
  const middle = Math.floor(sorted.length / 2)
  if (sorted.length % 2 === 1) return sorted[middle] ?? null
  return ((sorted[middle - 1] ?? 0) + (sorted[middle] ?? 0)) / 2
}

function numbers(values: readonly (number | null)[]): number[] {
  return values.filter((value): value is number => value !== null)
}

function rate(pass: number, n: number): number {
  return n === 0 ? 0 : pass / n
}

function percent(value: number): string {
  return `${(value * 100).toFixed(1)}%`
}

function append<K, V>(map: Map<K, V[]>, key: K, value: V): void {
  const bucket = map.get(key)
  if (bucket) bucket.push(value)
  else map.set(key, [value])
}

function classOrder(value: string | null): number {
  if (value === null) return -1
  return (TASK_CLASSES as readonly string[]).indexOf(value)
}

function compareClasses(left: string, right: string): number {
  const order = classOrder(left) - classOrder(right)
  return order === 0 ? left.localeCompare(right) : order
}

function compareBestModels(left: CalibrationGroup, right: CalibrationGroup): number {
  if (left.acceptance_rate !== right.acceptance_rate) return right.acceptance_rate - left.acceptance_rate
  if (left.blocked_rate !== right.blocked_rate) return left.blocked_rate - right.blocked_rate
  if (left.pass !== right.pass) return right.pass - left.pass
  return left.model.localeCompare(right.model)
}

/** Mirror `resolveRouting` without importing the option parser. */
function routingModelForClass(roster: readonly string[], taskClass: string): string | null {
  if (roster.length === 0 || !isTaskClass(taskClass)) return null
  const preferred = TASK_CLASS_MODEL[taskClass]
  return roster.includes(preferred) ? preferred : (roster[0] ?? null)
}

function withoutModel(roster: readonly string[], model: string): readonly string[] | undefined {
  if (!roster.includes(model)) return undefined
  return roster.filter((entry) => entry !== model)
}

/**
 * Put the recommended model first: ordering is the only roster-level lever the
 * user has, and a model already in the roster cannot be introduced twice.
 */
function rerouteRoster(
  roster: readonly string[],
  currentModel: string,
  betterModel: string,
): readonly string[] | undefined {
  if (roster.length === 0) return undefined
  if (roster.includes(betterModel)) return [betterModel, ...roster.filter((entry) => entry !== betterModel)]
  const index = roster.indexOf(currentModel)
  if (index === -1) return undefined
  return roster.map((entry, position) => (position === index ? betterModel : entry))
}

function collectSamples(read: DelegationLedgerRead, since: number | null): Sample[] {
  const samples: Sample[] = []
  for (const entry of read.entries) {
    if (since !== null) {
      const ts = Date.parse(entry.delegation.ts)
      // An unparsable timestamp cannot be proven outside the window, so it stays.
      if (!Number.isNaN(ts) && ts < since) continue
    }
    samples.push({
      ts: entry.delegation.ts,
      model: entry.delegation.model,
      task_class: entry.delegation.task_class,
      outcome: entry.outcome?.outcome ?? entry.delegation.outcome,
      tokens: totalTokens(entry.delegation.tokens),
      cost_usd: entry.delegation.cost_usd,
    })
  }
  return samples
}

function windowOf(samples: readonly Sample[]): CalibrationWindow {
  const timestamps = samples.map((sample) => sample.ts).filter((value) => !Number.isNaN(Date.parse(value)))
  timestamps.sort((left, right) => left.localeCompare(right))
  return {
    records: samples.length,
    first: timestamps[0] ?? null,
    last: timestamps[timestamps.length - 1] ?? null,
  }
}

function summarizeGroup(model: string, taskClass: string, samples: readonly Sample[]): CalibrationGroup {
  let pass = 0
  let fail = 0
  let blocked = 0
  for (const sample of samples) {
    if (sample.outcome === "pass") pass += 1
    else if (sample.outcome === "fail") fail += 1
    else blocked += 1
  }
  const n = samples.length
  return {
    model,
    task_class: taskClass,
    n,
    pass,
    fail,
    blocked,
    acceptance_rate: rate(pass, n),
    blocked_rate: rate(blocked, n),
    tokens_median: median(numbers(samples.map((sample) => sample.tokens))),
    cost_usd_median: median(numbers(samples.map((sample) => sample.cost_usd))),
  }
}

function summarizeTotals(samples: readonly Sample[]): Pick<CalibrationGroup, "n" | "pass" | "fail" | "blocked"> {
  let pass = 0
  let fail = 0
  let blocked = 0
  for (const sample of samples) {
    if (sample.outcome === "pass") pass += 1
    else if (sample.outcome === "fail") fail += 1
    else blocked += 1
  }
  return { n: samples.length, pass, fail, blocked }
}

function compareProposals(left: CalibrationProposalItem, right: CalibrationProposalItem): number {
  const action = ACTION_ORDER[left.action] - ACTION_ORDER[right.action]
  if (action !== 0) return action
  const taskClass = classOrder(left.task_class) - classOrder(right.task_class)
  if (taskClass !== 0) return taskClass
  return left.model.localeCompare(right.model)
}

function buildProposals(
  models: readonly CalibrationModelSummary[],
  classes: readonly CalibrationClassSummary[],
  roster: readonly string[],
  minSamples: number,
): CalibrationProposalItem[] {
  const proposals: CalibrationProposalItem[] = []
  const removed = new Set<string>()
  for (const model of models) {
    if (model.n < minSamples || model.pass > 0 || model.blocked < REMOVE_BLOCKED_MINIMUM) continue
    removed.add(model.model)
    proposals.push({
      action: "remove",
      model: model.model,
      task_class: null,
      acceptance_rate: model.acceptance_rate,
      reason: `0 of ${model.n} delegations passed and ${model.blocked} blocked; drop it from the roster`,
      replacement_roster: withoutModel(roster, model.model),
    })
  }

  const groupsByKey = new Map<string, CalibrationGroup>()
  for (const model of models) {
    for (const group of model.classes) groupsByKey.set(JSON.stringify([group.model, group.task_class]), group)
  }

  for (const summary of classes) {
    const routing = routingModelForClass(roster, summary.task_class)
    if (routing === null) {
      const reason = isTaskClass(summary.task_class)
        ? "delegationRoster is empty; routing is disabled, so there is nothing to compare"
        : `unknown task class '${summary.task_class}'; only ${TASK_CLASSES.join(", ")} carry routing defaults`
      proposals.push({
        action: "insufficient evidence",
        model: summary.best_model ?? "(unrouted)",
        task_class: summary.task_class,
        acceptance_rate: null,
        reason: redactAll(reason),
      })
      continue
    }
    if (removed.has(routing)) {
      // The removal proposal already covers this model; rerouting away from it would
      // propose a second edit to the same roster entry.
      continue
    }
    const current = groupsByKey.get(JSON.stringify([routing, summary.task_class]))
    if (!current || current.n < minSamples) {
      proposals.push({
        action: "insufficient evidence",
        model: routing,
        task_class: summary.task_class,
        acceptance_rate: current?.acceptance_rate ?? null,
        reason: redactAll(
          `routing model ${routing} has ${current?.n ?? 0} sample(s) for ${summary.task_class}; ` +
            `at least ${minSamples} are required`,
        ),
      })
      continue
    }
    const better = models
      .flatMap((model) => model.classes)
      .filter((group) => group.task_class === summary.task_class && group.n >= minSamples && !removed.has(group.model))
      .sort(compareBestModels)[0]
    if (
      better &&
      better.model !== routing &&
      better.acceptance_rate - current.acceptance_rate >= REROUTE_MARGIN - 1e-9
    ) {
      proposals.push({
        action: "reroute",
        model: routing,
        task_class: summary.task_class,
        acceptance_rate: current.acceptance_rate,
        recommended_model: better.model,
        recommended_rate: better.acceptance_rate,
        reason: redactAll(
          `${better.model} passes ${percent(better.acceptance_rate)} of ${better.n} vs ` +
            `${percent(current.acceptance_rate)} of ${current.n} for ${routing}`,
        ),
        replacement_roster: rerouteRoster(roster, routing, better.model),
      })
      continue
    }
    proposals.push({
      action: "keep",
      model: routing,
      task_class: summary.task_class,
      acceptance_rate: current.acceptance_rate,
      reason: redactAll(
        `${routing} passes ${percent(current.acceptance_rate)} of ${current.n}; ` +
          `no alternative leads by ${(REROUTE_MARGIN * 100).toFixed(1)} points`,
      ),
    })
  }
  return proposals.sort(compareProposals)
}

/**
 * Compute the proposal without touching the filesystem.
 *
 * `roster` is a read-only snapshot supplied by the caller; omitting it leaves
 * class routing uncompared rather than assuming a default roster.
 */
export function buildCalibration(read: DelegationLedgerRead, options: CalibrationOptions = {}): CalibrationProposal {
  const minSamples = normalizeMinSamples(options.min_samples)
  const since = sinceMillis(options.since)
  const roster = [...(options.roster ?? [])]
  const generatedAt = isoNow(options.now)
  const samples = collectSamples(read, since)

  const groupsByKey = new Map<string, Sample[]>()
  const byModel = new Map<string, Sample[]>()
  const byClass = new Map<string, Sample[]>()
  for (const sample of samples) {
    append(groupsByKey, JSON.stringify([sample.model, sample.task_class]), sample)
    append(byModel, sample.model, sample)
    append(byClass, sample.task_class, sample)
  }

  const groups: CalibrationGroup[] = []
  for (const bucket of groupsByKey.values()) {
    const first = bucket[0]
    if (!first) continue
    groups.push(summarizeGroup(first.model, first.task_class, bucket))
  }
  groups.sort((left, right) => {
    const model = left.model.localeCompare(right.model)
    return model === 0 ? compareClasses(left.task_class, right.task_class) : model
  })

  const models: CalibrationModelSummary[] = [...byModel.keys()].sort().map((model) => {
    const bucket = byModel.get(model) ?? []
    const totals = summarizeTotals(bucket)
    return {
      model,
      ...totals,
      acceptance_rate: rate(totals.pass, totals.n),
      blocked_rate: rate(totals.blocked, totals.n),
      tokens_median: median(numbers(bucket.map((sample) => sample.tokens))),
      cost_usd_median: median(numbers(bucket.map((sample) => sample.cost_usd))),
      classes: groups.filter((group) => group.model === model),
    }
  })

  const classes: CalibrationClassSummary[] = [...byClass.keys()].sort(compareClasses).map((taskClass) => {
    const bucket = byClass.get(taskClass) ?? []
    const totals = summarizeTotals(bucket)
    const best = groups
      .filter((group) => group.task_class === taskClass && group.n >= minSamples)
      .sort(compareBestModels)[0]
    return {
      task_class: taskClass,
      ...totals,
      acceptance_rate: rate(totals.pass, totals.n),
      blocked_rate: rate(totals.blocked, totals.n),
      routing_model: routingModelForClass(roster, taskClass),
      best_model: best?.model ?? null,
    }
  })

  const proposals = buildProposals(models, classes, roster, minSamples)
  const notes = [
    "Proposal only. Edit `delegationRoster` in `opencode.jsonc` yourself; this tool never mutates configuration.",
    `A group is reportable at n >= ${minSamples}; a reroute needs a ` +
      `${(REROUTE_MARGIN * 100).toFixed(1)}-point lead; removal needs zero passes and ` +
      `${REMOVE_BLOCKED_MINIMUM}+ blocked outcomes.`,
    "Rates use the effective outcome: the last `outcome` correction wins and a missing envelope is `blocked`.",
    // The class map is plugin code, not user configuration, so the array alone cannot reroute a class.
    "Roster order is advisory: the class-to-model map is plugin code, so a reroute proposal guides the " +
      "leader's per-task pick and the next roster edit rather than switching a setting.",
  ]
  if (samples.length === 0) notes.push("No delegations in the window; nothing to calibrate.")
  if (roster.length === 0) notes.push("No delegationRoster was supplied; class routing was not compared.")
  if (proposals.filter((item) => item.replacement_roster !== undefined).length > 1) {
    notes.push("Each replacement array starts from the roster supplied to this run; apply one edit at a time.")
  }
  if (read.skipped > 0 || read.orphaned > 0) {
    notes.push(
      `${read.skipped} unreadable ledger line(s) and ${read.orphaned} orphaned outcome record(s) were skipped.`,
    )
  }

  return {
    schema: CALIBRATION_SCHEMA,
    generated_at: generatedAt,
    window: windowOf(samples),
    min_samples: minSamples,
    models,
    classes,
    proposals,
    notes,
    skipped: read.skipped,
    orphaned: read.orphaned,
  }
}

/** `2026-11-30T10:15:00.000Z` -> `20261130T101500Z`. */
export function calibrationStamp(generatedAt: string): string {
  return generatedAt.replace(/\.\d{3}Z$/, "Z").replace(/[-:]/g, "")
}

export function calibrationPaths(artifactRoot: string, generatedAt: string): CalibrationFiles {
  const base = join(ledgerDirectory(artifactRoot), `calibration-${calibrationStamp(generatedAt)}`)
  return { json_path: `${base}.json`, markdown_path: `${base}.md` }
}

function formatNumber(value: number | null): string {
  if (value === null) return "n/a"
  return String(Math.round(value * 10_000) / 10_000)
}

function escapeCell(value: string): string {
  return value.replace(/\|/g, "\\|")
}

function proposalLine(item: CalibrationProposalItem): string {
  const taskClass = item.task_class === null ? "" : ` class \`${item.task_class}\``
  const recommended = item.recommended_model === undefined ? "" : ` -> \`${item.recommended_model}\``
  return `- **${item.action}** \`${item.model}\`${taskClass}${recommended}: ${item.reason}`
}

export function calibrationMarkdown(proposal: CalibrationProposal): string {
  const lines: string[] = ["# Delegation calibration proposal", ""]
  lines.push(`Generated: ${proposal.generated_at}`)
  const window = proposal.window
  const span = window.first === null ? "" : ` (${window.first} to ${window.last})`
  lines.push(`Window: ${window.records} delegation(s)${span}`)
  lines.push(`Minimum samples per group: ${proposal.min_samples}`)
  lines.push(`Skipped ledger lines: ${proposal.skipped}; orphaned outcome records: ${proposal.orphaned}`)
  lines.push("")
  for (const note of proposal.notes) lines.push(`> ${note}`)
  lines.push("")

  lines.push("## Models", "")
  lines.push("| Model | n | Pass | Fail | Blocked | Acceptance | Blocked | Median tokens | Median cost USD |")
  lines.push("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
  for (const model of proposal.models) {
    lines.push(
      `| ${escapeCell(model.model)} | ${model.n} | ${model.pass} | ${model.fail} | ${model.blocked} | ` +
        `${percent(model.acceptance_rate)} | ${percent(model.blocked_rate)} | ` +
        `${formatNumber(model.tokens_median)} | ${formatNumber(model.cost_usd_median)} |`,
    )
  }
  lines.push("")

  lines.push("## Task classes", "")
  lines.push("| Class | n | Pass | Fail | Blocked | Acceptance | Blocked | Routing model | Best model |")
  lines.push("| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |")
  for (const summary of proposal.classes) {
    lines.push(
      `| ${escapeCell(summary.task_class)} | ${summary.n} | ${summary.pass} | ${summary.fail} | ` +
        `${summary.blocked} | ${percent(summary.acceptance_rate)} | ${percent(summary.blocked_rate)} | ` +
        `${summary.routing_model === null ? "n/a" : escapeCell(summary.routing_model)} | ` +
        `${summary.best_model === null ? "n/a" : escapeCell(summary.best_model)} |`,
    )
  }
  lines.push("")

  lines.push("## Model x task class", "")
  lines.push("| Model | Class | n | Pass | Fail | Blocked | Acceptance | Blocked |")
  lines.push("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
  for (const model of proposal.models) {
    for (const group of model.classes) {
      lines.push(
        `| ${escapeCell(group.model)} | ${escapeCell(group.task_class)} | ${group.n} | ${group.pass} | ` +
          `${group.fail} | ${group.blocked} | ${percent(group.acceptance_rate)} | ${percent(group.blocked_rate)} |`,
      )
    }
  }
  lines.push("")

  lines.push("## Proposals", "")
  if (proposal.proposals.length === 0) {
    lines.push("Nothing to propose: no group reached the sample threshold.")
  } else {
    for (const item of proposal.proposals) {
      lines.push(proposalLine(item))
      if (item.replacement_roster !== undefined) {
        lines.push(`  - suggested \`delegationRoster\`: \`${JSON.stringify(item.replacement_roster)}\``)
      }
    }
  }
  return lines.join("\n")
}

/** Compact text for the tool response; no paths so it stays reusable. */
export function calibrationSummary(proposal: CalibrationProposal): string {
  const window = proposal.window
  const span = window.first === null ? "" : `, ${window.first} to ${window.last}`
  const lines = [
    `calibration: ${window.records} delegation(s)${span}, min_samples ${proposal.min_samples}`,
    `models: ${proposal.models.length} | classes: ${proposal.classes.length} | proposals: ${proposal.proposals.length}`,
  ]
  for (const item of proposal.proposals) {
    if (item.action === "reroute") {
      lines.push(
        `reroute ${item.task_class}: ${item.model} -> ${item.recommended_model} ` +
          `(${percent(item.acceptance_rate ?? 0)} -> ${percent(item.recommended_rate ?? 0)})`,
      )
    } else if (item.action === "remove") {
      lines.push(`remove ${item.model}: ${percent(item.acceptance_rate ?? 0)} acceptance`)
    } else if (item.action === "keep") {
      lines.push(`keep ${item.task_class}: ${item.model} (${percent(item.acceptance_rate ?? 0)})`)
    } else {
      lines.push(`insufficient evidence ${item.task_class}: ${item.model}`)
    }
  }
  return lines.join("\n")
}

function writePrivate(path: string, body: string): void {
  ensureDir(dirname(path))
  writeFileSync(path, body, { encoding: "utf8", mode: 0o600 })
  chmodSync(path, 0o600)
}

export function writeCalibrationProposal(artifactRoot: string, proposal: CalibrationProposal): CalibrationFiles {
  const files = calibrationPaths(artifactRoot, proposal.generated_at)
  writePrivate(files.json_path, `${JSON.stringify(proposal, null, 2)}\n`)
  writePrivate(files.markdown_path, `${calibrationMarkdown(proposal)}\n`)
  return files
}

/**
 * Read the ledger, compute the proposal, and write it under `delegation/`.
 *
 * User-triggered only: nothing here schedules itself or reaches configuration.
 * A supplied `projectRoot` runs the same Git-ignore refusal as the ledger writer
 * before the first byte is written.
 */
export function calibrate(input: CalibrateInput): CalibrationResult {
  if (input.projectRoot !== undefined) assertArtifactRootIgnored(input.projectRoot, input.artifactRoot)
  const read = readDelegationRecords(input.artifactRoot)
  const proposal = buildCalibration(read, input)
  const files = writeCalibrationProposal(input.artifactRoot, proposal)
  return {
    proposal,
    ...files,
    summary: `${calibrationSummary(proposal)}\nproposal: ${files.json_path}`,
  }
}
