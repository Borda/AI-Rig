/**
 * Plugin options: defaults, validation, and normalization.
 *
 * Options arrive through the object form of the `plugins` config entry. Invalid
 * values fail setup instead of being silently coerced, because a mistyped
 * guardrail mode would otherwise disable a safety class without notice.
 */

export type GuardrailMode = "standard" | "strict" | "off"
export type CodemapMode = "auto" | "off" | "require"
export type ExecutionMode = "fork-sandbox" | "all-sandbox" | "host"
export type CommandStyle = "recipe" | "composed"

export interface RigOptions {
  readonly guardrails: GuardrailMode
  readonly artifacts: string
  readonly gates: readonly string[]
  readonly gateTimeoutMs: number
  readonly maxParallel: number
  readonly maxLoopRounds: number
  /** Allow the hook's positive read-only inspection model inside role agents. */
  readonly inspection: boolean
  /** Allow the narrow designed Git writes (review fetch/worktree, owned staging). */
  readonly designedWrites: boolean
  /** Where a forked pull request's verification runs. */
  readonly execution: ExecutionMode
  /** Pinned container image for sandbox execution; empty means no sandbox is available. */
  readonly sandboxImage: string
  /** Allow the hook to accept exact-text shipped command blocks. */
  readonly blueprint: boolean
  /** Instruction surface: recipe injects the exact command contract; composed keeps grammar-bounded composition. */
  readonly commandStyle: CommandStyle
  readonly ttlDays: number
  readonly journal: boolean
  readonly codemap: CodemapMode
  readonly compactionPreserve: boolean
  /**
   * Cheap-model delegation roster as `provider/model[#variant]`, at most five entries.
   *
   * An empty array is deliberate: it disables routing, so a delegated child inherits
   * the parent model and an explicit model is refused instead of silently substituted.
   */
  readonly delegationRoster: readonly string[]
}

/** Locked default cheap-model roster; users may adjust it up to five entries. */
export const DEFAULT_DELEGATION_ROSTER: readonly string[] = [
  "opencode/hy4-flash-free",
  "opencode/deepseek-v4.1-flash-free",
  "opencode-go/deepseek-v4.1-flash",
  "opencode-go/claude-haiku-5-5",
  "opencode-go/deepseek-v4-pro",
]

export const DEFAULT_OPTIONS: RigOptions = {
  guardrails: "standard",
  artifacts: ".opencode-rig",
  gates: [],
  gateTimeoutMs: 600_000,
  maxParallel: 4,
  maxLoopRounds: 3,
  inspection: true,
  designedWrites: true,
  execution: "fork-sandbox",
  sandboxImage: "",
  blueprint: true,
  commandStyle: "recipe",
  ttlDays: 30,
  journal: true,
  codemap: "auto",
  compactionPreserve: true,
  delegationRoster: DEFAULT_DELEGATION_ROSTER,
}

const GUARDRAIL_MODES: readonly GuardrailMode[] = ["standard", "strict", "off"]
const CODEMAP_MODES: readonly CodemapMode[] = ["auto", "off", "require"]
const EXECUTION_MODES: readonly ExecutionMode[] = ["fork-sandbox", "all-sandbox", "host"]
const COMMAND_STYLES: readonly CommandStyle[] = ["recipe", "composed"]

/**
 * One roster entry: `provider/model[#variant]`.
 *
 * Split at the first `/` only, so a model ID may contain `/` (`openrouter/org/model`);
 * `#` introduces the optional variant and may not appear inside the provider or model ID.
 * No segment may carry whitespace.
 */
const MODEL_REF = /^[^\s/#]+\/[^\s#]+(?:#[^\s#]+)?$/

const MAX_DELEGATION_ROSTER = 5

/**
 * Recipe-mode command contract, injected as guidance into skill bodies and
 * role-card dispatch. It grants no permission: guarded write, exec,
 * destructive, and remote operations still follow the permission protocol.
 */
export const RECIPE_COMMAND_CONTRACT = [
  "- Run only the shipped literal command forms; parameterized steps use the exact template with named substitution slots filled by literal values.",
  "- Route ad-hoc code through `rig_script`; never inline `-c` snippets or heredocs.",
  '- Never append `; echo "exit=$?"` tails to a designed Git write, and never spell a designed path as a shell variable.',
  "- Chain worktree inspection with `&&`, not `;`.",
  "- If a form is not proven, stop and switch to the shipped template or `rig_script`; do not spam variants until one passes.",
].join("\n")

export class OptionError extends Error {
  constructor(message: string) {
    super(`opencode-rig options: ${message}`)
    this.name = "OptionError"
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

function readEnum<T extends string>(raw: Record<string, unknown>, key: string, allowed: readonly T[], fallback: T): T {
  const value = raw[key]
  if (value === undefined) return fallback
  if (typeof value !== "string" || !(allowed as readonly string[]).includes(value)) {
    throw new OptionError(`'${key}' must be one of ${allowed.join(", ")}`)
  }
  return value as T
}

function readNumber(raw: Record<string, unknown>, key: string, fallback: number, min: number, max: number): number {
  const value = raw[key]
  if (value === undefined) return fallback
  if (typeof value !== "number" || !Number.isFinite(value) || value < min || value > max) {
    throw new OptionError(`'${key}' must be a number between ${min} and ${max}`)
  }
  return value
}

function readString(raw: Record<string, unknown>, key: string, fallback: string): string {
  const value = raw[key]
  if (value === undefined) return fallback
  if (typeof value !== "string" || value.trim() === "") {
    throw new OptionError(`'${key}' must be a non-empty string`)
  }
  return value
}

function readStringAllowEmpty(raw: Record<string, unknown>, key: string, fallback: string): string {
  const value = raw[key]
  if (value === undefined) return fallback
  if (typeof value !== "string") throw new OptionError(`'${key}' must be a string`)
  return value
}

function readBoolean(raw: Record<string, unknown>, key: string, fallback: boolean): boolean {
  const value = raw[key]
  if (value === undefined) return fallback
  if (typeof value !== "boolean") throw new OptionError(`'${key}' must be a boolean`)
  return value
}

function readStringArray(raw: Record<string, unknown>, key: string, fallback: readonly string[]): readonly string[] {
  const value = raw[key]
  if (value === undefined) return fallback
  if (!Array.isArray(value) || value.some((entry) => typeof entry !== "string" || entry.trim() === "")) {
    throw new OptionError(`'${key}' must be an array of non-empty strings`)
  }
  return value as string[]
}

function readModelRoster(raw: Record<string, unknown>, key: string, fallback: readonly string[]): readonly string[] {
  const value = raw[key]
  if (value === undefined) return fallback
  if (!Array.isArray(value) || value.some((entry) => typeof entry !== "string" || entry.trim() === "")) {
    throw new OptionError(`'${key}' must be an array of provider/model strings`)
  }
  const roster = value as string[]
  if (roster.length > MAX_DELEGATION_ROSTER) {
    throw new OptionError(`'${key}' accepts at most ${MAX_DELEGATION_ROSTER} models`)
  }
  for (const entry of roster) {
    if (!MODEL_REF.test(entry)) throw new OptionError(`'${key}' entries must be provider/model[#variant]`)
  }
  if (new Set(roster).size !== roster.length) throw new OptionError(`'${key}' must not repeat a model`)
  return roster
}

const KNOWN_KEYS = new Set([
  "guardrails",
  "artifacts",
  "gates",
  "gateTimeoutMs",
  "maxParallel",
  "maxLoopRounds",
  "inspection",
  "designedWrites",
  "execution",
  "sandboxImage",
  "blueprint",
  "commandStyle",
  "ttlDays",
  "journal",
  "codemap",
  "compactionPreserve",
  "delegationRoster",
])

/**
 * Normalize raw plugin options. Unknown keys are rejected so a typo cannot
 * silently leave a setting at its default.
 */
export function parseOptions(raw: unknown): RigOptions {
  if (raw === undefined || raw === null) return DEFAULT_OPTIONS
  if (!isRecord(raw)) throw new OptionError("options must be an object")

  for (const key of Object.keys(raw)) {
    if (!KNOWN_KEYS.has(key)) throw new OptionError(`unknown option '${key}'`)
  }

  return {
    guardrails: readEnum(raw, "guardrails", GUARDRAIL_MODES, DEFAULT_OPTIONS.guardrails),
    artifacts: readString(raw, "artifacts", DEFAULT_OPTIONS.artifacts),
    gates: readStringArray(raw, "gates", DEFAULT_OPTIONS.gates),
    gateTimeoutMs: readNumber(raw, "gateTimeoutMs", DEFAULT_OPTIONS.gateTimeoutMs, 1_000, 3_600_000),
    maxParallel: Math.trunc(readNumber(raw, "maxParallel", DEFAULT_OPTIONS.maxParallel, 1, 16)),
    maxLoopRounds: Math.trunc(readNumber(raw, "maxLoopRounds", DEFAULT_OPTIONS.maxLoopRounds, 1, 10)),
    inspection: readBoolean(raw, "inspection", DEFAULT_OPTIONS.inspection),
    designedWrites: readBoolean(raw, "designedWrites", DEFAULT_OPTIONS.designedWrites),
    execution: readEnum(raw, "execution", EXECUTION_MODES, DEFAULT_OPTIONS.execution),
    sandboxImage: readStringAllowEmpty(raw, "sandboxImage", DEFAULT_OPTIONS.sandboxImage),
    blueprint: readBoolean(raw, "blueprint", DEFAULT_OPTIONS.blueprint),
    commandStyle: readEnum(raw, "commandStyle", COMMAND_STYLES, DEFAULT_OPTIONS.commandStyle),
    ttlDays: Math.trunc(readNumber(raw, "ttlDays", DEFAULT_OPTIONS.ttlDays, 1, 3_650)),
    journal: readBoolean(raw, "journal", DEFAULT_OPTIONS.journal),
    codemap: readEnum(raw, "codemap", CODEMAP_MODES, DEFAULT_OPTIONS.codemap),
    compactionPreserve: readBoolean(raw, "compactionPreserve", DEFAULT_OPTIONS.compactionPreserve),
    delegationRoster: readModelRoster(raw, "delegationRoster", DEFAULT_OPTIONS.delegationRoster),
  }
}
