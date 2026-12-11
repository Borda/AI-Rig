/**
 * Delegation core: task classes, roster routing, and the acceptance envelope.
 *
 * Pure functions only. Routing selects which roster model runs a bounded child;
 * a child's `pass` envelope is an advisory claim that never replaces the
 * parent's gates, scope check, or independent challenge.
 */

export type TaskClass = "mechanical" | "verifiable" | "bulk" | "risky" | "complex"

export const TASK_CLASSES: readonly TaskClass[] = ["mechanical", "verifiable", "bulk", "risky", "complex"]

/** Advisory task-fit defaults; a roster that lacks an entry falls back to its first model. */
export const TASK_CLASS_MODEL: Readonly<Record<TaskClass, string>> = {
  mechanical: "opencode/hy4-flash-free",
  verifiable: "opencode/deepseek-v4.1-flash-free",
  bulk: "opencode/hy4-flash-free",
  risky: "opencode-go/deepseek-v4.1-flash",
  complex: "opencode-go/deepseek-v4-pro",
}

export function isTaskClass(value: unknown): value is TaskClass {
  return typeof value === "string" && (TASK_CLASSES as readonly string[]).includes(value)
}

export interface ModelRef {
  readonly providerID: string
  readonly id: string
  readonly variant?: string
}

/**
 * Split `provider/model[#variant]` at the first `/`, so a model ID may contain
 * `/`; `#` introduces the optional variant. Malformed entries yield `undefined`
 * so a caller never creates a session on a guess.
 */
export function parseModelRef(value: string): ModelRef | undefined {
  const slash = value.indexOf("/")
  if (slash <= 0) return undefined
  const providerID = value.slice(0, slash)
  let id = value.slice(slash + 1)
  let variant: string | undefined
  const hash = id.indexOf("#")
  if (hash !== -1) {
    variant = id.slice(hash + 1)
    id = id.slice(0, hash)
  }
  for (const segment of [providerID, id, variant]) {
    if (segment === undefined) continue
    if (segment === "" || /[\s#]/.test(segment)) return undefined
  }
  return variant === undefined ? { providerID, id } : { providerID, id, variant }
}

export type Routing =
  | { readonly kind: "roster"; readonly model: string; readonly reason: string }
  | { readonly kind: "inherit"; readonly reason: string }
  | { readonly kind: "refused"; readonly reason: string }

/**
 * Resolve the model for one bounded task.
 *
 * An empty roster disables routing first: with no request the child inherits the
 * parent model, and an explicit model is refused instead of silently
 * substituted. A non-empty roster accepts an explicit model only when the roster
 * contains it verbatim; the user pick therefore always wins.
 */
export function resolveRouting(
  roster: readonly string[],
  requestedModel: string | undefined,
  taskClass: TaskClass,
): Routing {
  if (roster.length === 0) {
    return requestedModel === undefined
      ? { kind: "inherit", reason: "delegationRoster is empty; the child inherits the parent model" }
      : {
          kind: "refused",
          reason: `delegationRoster is empty; routing is disabled and model '${requestedModel}' cannot be used`,
        }
  }
  if (requestedModel !== undefined) {
    return roster.includes(requestedModel)
      ? { kind: "roster", model: requestedModel, reason: "explicit roster model" }
      : { kind: "refused", reason: `model '${requestedModel}' is not in delegationRoster: ${roster.join(", ")}` }
  }
  const preferred = TASK_CLASS_MODEL[taskClass]
  if (roster.includes(preferred)) {
    return { kind: "roster", model: preferred, reason: `task-class default for ${taskClass}` }
  }
  return { kind: "roster", model: roster[0]!, reason: "task-class default unavailable; first roster entry" }
}

export interface TokenTotals {
  readonly input: number
  readonly output: number
  readonly reasoning: number
  readonly cache_read: number
  readonly cache_write: number
}

export type EnvelopeStatus = "pass" | "fail" | "blocked"

export interface EnvelopeFields {
  readonly status: EnvelopeStatus
  readonly acceptance: string
  readonly evidence: string
  readonly changed: readonly string[]
}

export interface DelegationEnvelope extends EnvelopeFields {
  /** False when no trailing envelope block was found or it was malformed. */
  readonly present: boolean
}

/** One envelope field line, with an optional list bullet like the `changed:` report lines. */
const FIELD_LINE = /^\s*(?:[-*+]\s*)?(status|acceptance|evidence|changed(?:\s+paths?)?)\s*:\s*(.*?)\s*$/i

const FENCE_OPEN = /^(`{3,}|~{3,})\s*envelope\s*$/i

const NOTHING_CHANGED = /^(?:none|nothing|no changes?)$/i

function absentEnvelope(): DelegationEnvelope {
  return {
    status: "blocked",
    acceptance: "no acceptance envelope returned",
    evidence: "",
    changed: [],
    present: false,
  }
}

function readStatus(value: string): EnvelopeStatus | undefined {
  const normalized = value.trim().toLowerCase()
  return normalized === "pass" || normalized === "fail" || normalized === "blocked" ? normalized : undefined
}

/**
 * Parse envelope field lines. `status:` must appear exactly once and be one of
 * the three literals; a duplicate, unknown value, or template placeholder such
 * as `pass|fail|blocked` fails closed to an absent (blocked) envelope.
 */
function parseFields(lines: readonly string[]): DelegationEnvelope {
  let statusValue: string | undefined
  let statusCount = 0
  let acceptance: string | undefined
  let evidence: string | undefined
  const changed: string[] = []
  for (const line of lines) {
    const match = FIELD_LINE.exec(line)
    if (!match) continue
    const field = (match[1] ?? "").toLowerCase()
    const value = (match[2] ?? "").trim()
    if (field === "status") {
      statusCount += 1
      statusValue = value
    } else if (field === "acceptance") {
      if (acceptance !== undefined) return absentEnvelope()
      acceptance = value
    } else if (field === "evidence") {
      if (evidence !== undefined) return absentEnvelope()
      evidence = value
    } else if (field.startsWith("changed") && value && !NOTHING_CHANGED.test(value)) {
      changed.push(value)
    }
  }
  const status = statusCount === 1 ? readStatus(statusValue ?? "") : undefined
  return status && acceptance && evidence ? { status, acceptance, evidence, changed, present: true } : absentEnvelope()
}

/** Index of the closing fence for an opening fence, or `-1` when it never closes. */
function closingFence(lines: readonly string[], start: number, fence: string): number {
  const marker = fence[0]!
  for (let index = start; index < lines.length; index += 1) {
    const trimmed = (lines[index] ?? "").trim()
    if (trimmed.length < fence.length) continue
    let closes = true
    for (const char of trimmed) {
      if (char !== marker) {
        closes = false
        break
      }
    }
    if (closes) return index
  }
  return -1
}

/**
 * Last fenced `envelope` block, and only when nothing but whitespace follows its
 * closing fence. An earlier block or trailing prose falls through to the
 * field-run rule instead, so an echoed contract can never supply a result.
 */
function trailingFencedEnvelope(lines: readonly string[]): readonly string[] | undefined {
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    const opening = FENCE_OPEN.exec(lines[index] ?? "")
    if (!opening) continue
    const close = closingFence(lines, index + 1, opening[1]!)
    if (close === -1) continue
    if (lines.slice(close + 1).some((line) => line.trim() !== "")) return undefined
    return lines.slice(index + 1, close)
  }
  return undefined
}

/** Maximal trailing run of field lines, preceded by a blank line or the answer's start. */
function trailingFieldRun(lines: readonly string[]): readonly string[] | undefined {
  let end = lines.length
  while (end > 0 && (lines[end - 1] ?? "").trim() === "") end -= 1
  if (end === 0) return undefined
  let start = end
  while (start > 0 && FIELD_LINE.test(lines[start - 1] ?? "")) start -= 1
  if (start === end) return undefined
  if (start > 0 && (lines[start - 1] ?? "").trim() !== "") return undefined
  return lines.slice(start, end)
}

/**
 * Read the acceptance envelope from the final assistant text.
 *
 * Only a trailing fenced `envelope` block or a bare trailing field run counts;
 * anything earlier is ignored. A missing or malformed envelope is `blocked`
 * with `present: false`, never `pass`.
 */
export function parseEnvelope(text: string): DelegationEnvelope {
  const lines = text.replace(/\r\n?/g, "\n").split("\n")
  const fenced = trailingFencedEnvelope(lines)
  if (fenced) return parseFields(fenced)
  const run = trailingFieldRun(lines)
  return run ? parseFields(run) : absentEnvelope()
}

/** Serialize envelope fields as the compact line-prefixed block. */
export function formatEnvelope(envelope: EnvelopeFields): string {
  const oneLine = (value: string) => value.replace(/\s*\r?\n\s*/g, " ").trim()
  const lines = [
    `status: ${envelope.status}`,
    `acceptance: ${oneLine(envelope.acceptance)}`,
    `evidence: ${oneLine(envelope.evidence)}`,
  ]
  for (const path of envelope.changed) {
    const value = oneLine(path)
    if (value) lines.push(`changed: ${value}`)
  }
  return lines.join("\n")
}
