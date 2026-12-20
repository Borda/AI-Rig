/**
 * Runtime hooks.
 *
 * Only the permission hook can refuse or escalate an action. The journal and
 * context hooks are observational; they run in addition to configured rules and
 * never grant authority.
 */

import { appendFileSync, chmodSync, realpathSync } from "node:fs"
import { isAbsolute, join, relative, resolve, sep } from "node:path"
import {
  classifyCommand,
  decide,
  dirtyPaths,
  shellStatements,
  type Classification,
  type DiscardContext,
} from "../guardrails.ts"
import { blueprintSafe, normalizeCommand, splitFragments, templateSafe, type BlueprintManifest } from "../blueprint.ts"
import { designedWriteSafe } from "../designed-writes.ts"
import { inspectionEvent, inspectionSequence, type InspectionSequence } from "../inspection.ts"
import { effectiveCommand, isOwnWorktree, isReviewWorktree, trustFor } from "../trust.ts"
import { readGrant } from "../git-grant.ts"
import { sha256 } from "../digest.ts"
import { redact, redactValue } from "../journal.ts"
import { resolveGitCommonDir, type RigPaths } from "../paths.ts"
import { loadRun } from "../run.ts"
import { activeRun } from "../state.ts"
import type { RigOptions } from "../options.ts"
import { ensureDir, readJsonIfExists } from "../util/fsx.ts"
import { checkoutMayDiscard } from "../util/git.ts"

export interface HookRegistration {
  dispose(): Promise<void>
}

export interface HookDeps {
  readonly ctx: any
  readonly paths: RigPaths
  readonly options: RigOptions
  readonly resourcesDir: string
}

function journal(paths: RigPaths, sessionID: string, entry: Record<string, unknown>): void {
  let directory = paths.artifactRoot
  try {
    const run = activeRun(paths.artifactRoot, sessionID)
    if (run) directory = join(paths.runsRoot, run.skill, run.runId)
  } catch {
    // Keep observations available while the active-run state needs repair.
  }
  ensureDir(directory)
  const path = join(directory, "journal.jsonl")
  appendFileSync(path, `${JSON.stringify({ ts: new Date().toISOString(), ...entry })}\n`, {
    encoding: "utf8",
    mode: 0o600,
  })
  chmodSync(path, 0o600)
}

/** Check containment using real paths before looking up a worktree's Git identity. */
function projectContains(projectRoot: string, directory: string): boolean {
  const rel = relative(realpathSync(projectRoot), realpathSync(directory))
  return rel === "" || (!rel.startsWith("..") && !isAbsolute(rel))
}

/** Permit host verification only in the checkout, an own worktree, or an approved review. */
function trustedRoot(paths: RigPaths, directory: string): boolean {
  try {
    return (
      projectContains(paths.projectRoot, directory) ||
      isOwnWorktree(paths.projectRoot, directory) ||
      trustFor(paths.artifactRoot, directory).status === "trusted"
    )
  } catch {
    return false
  }
}

/** Allow inspection in known review directories without granting verification. */
function allowedDirectory(projectRoot: string, directory: string): boolean {
  try {
    return (
      projectContains(projectRoot, directory) || isReviewWorktree(directory) || isOwnWorktree(projectRoot, directory)
    )
  } catch {
    return false
  }
}

/** Resolve otherwise ambiguous checkout operands using tracked worktree changes. */
function classifyResource(command: string, mode: RigOptions["guardrails"], projectRoot: string): Classification {
  const classification = classifyCommand(command, mode)
  if (!["other", "read-only-git"].includes(classification.kind) || !command.includes("checkout")) return classification
  const effective = effectiveCommand(command, projectRoot)
  if (
    effective &&
    splitFragments(effective.command).some((fragment) => checkoutMayDiscard(fragment, effective.directory))
  )
    return { ...classification, kind: "destructive-local", reason: "destructive local operation" }
  return classification
}

/**
 * Prove the event's resources using the same directory model for inspection and
 * sandbox enforcement; a `cd` in one resource carries to the others in one shell.
 */
function inspectResources(resources: readonly string[], paths: RigPaths, mode: RigOptions["guardrails"]) {
  return inspectionEvent(resources, paths.projectRoot, mode, (directory) =>
    allowedDirectory(paths.projectRoot, directory),
  )
}

const MAX_SHELL_CALLS = 256

interface ShellCall {
  readonly directories: readonly unknown[]
  readonly statements: readonly string[] | undefined
}

/** Use the host's session, message and call IDs to correlate the two hooks. */
function shellCallKey(sessionID: unknown, source: { messageID?: unknown; id?: unknown }): string | undefined {
  if (typeof sessionID !== "string" || typeof source.messageID !== "string" || typeof source.id !== "string")
    return undefined
  return JSON.stringify([sessionID, source.messageID, source.id])
}

/** Prove that the shell starts in the project directory used by the command model. */
function projectShellDirectory(directory: unknown, projectRoot: string): boolean {
  if (typeof directory !== "string" || !isAbsolute(directory)) return false
  try {
    const root = realpathSync.native(projectRoot)
    const normalized = resolve(directory)
    return (
      relative(root, realpathSync.native(directory)) === "" &&
      (directory === normalized || relative(root, realpathSync.native(normalized)) === "")
    )
  } catch {
    return false
  }
}

/** Require positive proof that a host event is inspection or a designed Git write. */
function permittedInSandboxMode(sequences: readonly InspectionSequence[], designedWrite: boolean): boolean {
  return designedWrite || (sequences.length > 0 && sequences.every(({ ok, kind }) => ok && kind === "inspection"))
}

/** Read the host's extracted commands without assuming their runtime shape. */
function commandResources(value: unknown): string[] | undefined {
  if (!Array.isArray(value)) return undefined
  const resources: unknown[] = Array.from(value)
  return resources.every((item) => typeof item === "string") ? resources : undefined
}

/** Prove that the event covers the whole shell call from the project's directory. */
function shellContextIssue(
  call: ShellCall | undefined,
  resources: readonly string[] | undefined,
  root: string,
): string | undefined {
  if (!call) return "No matching shell tool call was recorded."
  if (!call.statements) return "The full shell tool input could not be parsed."
  if (!resources) return "The shell permission resources could not be read."
  // Match counts as well as text because the host's resource order is unproven.
  const counts = new Map<string, number>()
  for (const resource of resources) {
    const text = resource.trim()
    counts.set(text, (counts.get(text) ?? 0) + 1)
  }
  for (const statement of call.statements) {
    const count = counts.get(statement) ?? 0
    if (!count) {
      const change = classifyCommand(statement).shellContextChange
      return change && change !== "unparsed input"
        ? `Shell permission resources omit a ${change} command.`
        : "Shell permission resources omit a statement from the tool input."
    }
    counts.set(statement, count - 1)
  }
  if (resources.length !== call.statements.length) return "A shell permission resource has no matching input statement."
  if (!call.directories.every((directory) => projectShellDirectory(directory, root)))
    return "The shell starting directory could not be proven to be the project root."
  return undefined
}

/** Bound journaled resource records so one oversized event cannot bloat the ledger. */
const MAX_JOURNAL_RESOURCES = 20

/** Append the permission outcome without recording command text. */
function journalDecision(event: any, resources: readonly string[] | undefined, deps: HookDeps): void {
  const decisions = (resources ?? []).slice(0, MAX_JOURNAL_RESOURCES).map((command) => {
    let classification: Classification
    try {
      classification = classifyResource(command, deps.options.guardrails, deps.paths.projectRoot)
    } catch {
      return { sha256: sha256(command), kind: "unclassified" }
    }
    return { sha256: sha256(command), kind: classification.kind, reason: redact(classification.reason) }
  })
  const omitted = (resources?.length ?? 0) - decisions.length
  journal(deps.paths, event.sessionID, {
    event: "permission.evaluate",
    action: event.action,
    effect: event.effect,
    resources: decisions,
    ...(omitted > 0 ? { omitted } : {}),
  })
}

/** Prove the narrow Git-write exception for preparing reviews or staging owned paths. */
function isDesignedWriteEvent(action: string, resources: readonly string[] | undefined, deps: HookDeps): boolean {
  return Boolean(
    action === "shell" &&
    deps.options.designedWrites &&
    resources?.length &&
    resources.every((command) => designedWriteSafe(command, { projectRoot: deps.paths.projectRoot }).ok),
  )
}

/**
 * Prove a designed write composed with inert inspection fragments.
 *
 * Every top-level fragment must pass its own prover: a write fragment still has
 * to be the whole designed form, and a tail is allowed only when the positive
 * inspection model proves it. The event never passes as one string, so a write
 * cannot ride an unproven tail and a variable path stays refused. One designed
 * write is still required, so plain inspection keeps the stricter directory
 * and trust checks in `inspectionSequence` alone.
 */
function isComposedWriteEvent(action: string, resources: readonly string[] | undefined, deps: HookDeps): boolean {
  if (action !== "shell" || !deps.options.designedWrites || !resources?.length) return false
  let designedWrite = false
  for (const resource of resources) {
    const normalized = normalizeCommand(resource)
    if (!normalized.safe) return false
    const fragments = splitFragments(normalized.text)
    if (fragments.length === 0) return false
    for (const fragment of fragments) {
      if (designedWriteSafe(fragment, { projectRoot: deps.paths.projectRoot }).ok) {
        designedWrite = true
        continue
      }
      const sequence = inspectionSequence(fragment, deps.paths.projectRoot, deps.options.guardrails, (directory) =>
        allowedDirectory(deps.paths.projectRoot, directory),
      )
      if (!sequence.ok || !sequence.verifications.every((directory) => trustedRoot(deps.paths, directory))) return false
    }
  }
  return designedWrite
}

/** Prove exact shipped text, literal or as a shipped template with literal slots, without granting the effect. */
function isShippedBlock(
  action: string,
  resources: readonly string[] | undefined,
  blueprint: BlueprintManifest | undefined,
  deps: HookDeps,
): boolean {
  const trustedDirectory = (directory: string) => trustedRoot(deps.paths, directory)
  return Boolean(
    action === "shell" &&
    deps.options.blueprint &&
    blueprint &&
    resources?.length &&
    resources.every(
      (command) =>
        blueprintSafe(command, blueprint, trustedDirectory) || templateSafe(command, blueprint, trustedDirectory),
    ),
  )
}

/** Allow proven shell inspection and verification in trusted worktrees. */
function allowInspection(event: any, sequences: readonly InspectionSequence[], deps: HookDeps): boolean {
  if (event.action !== "shell" || !deps.options.inspection || !sequences.every((sequence) => sequence.ok)) return false
  const verifications = sequences.flatMap((sequence) => sequence.verifications)
  if (!verifications.every((directory) => trustedRoot(deps.paths, directory))) return false
  event.effect = "allow"
  event.message = verifications.length
    ? "opencode-rig: verification in a trusted checkout or worktree."
    : "opencode-rig: read-only inspection (positive model)."
  return true
}

/** Escalate commands that need confirmation under the configured Git guardrails. */
function escalateGuardrails(
  event: any,
  resources: string[],
  contextProven: boolean,
  { options, paths }: HookDeps,
  hostAllow: boolean,
): void {
  const classifications = resources.map((command) => classifyResource(command, options.guardrails, paths.projectRoot))
  let grant: ReturnType<typeof readGrant> = { status: "absent" }
  let grantResolved = !contextProven || classifications.some((classification) => classification.changesDirectory)

  let discard: DiscardContext | undefined
  let discardResolved = false
  const discardContext = (kind: string): DiscardContext | undefined => {
    if (kind !== "destructive-local" && kind !== "history-rewrite") return undefined
    if (discardResolved) return discard
    discardResolved = true
    // Resolve the run scope first: an unreadable scope already suppresses every
    // path claim, so the bounded Git lookup would only block the host for nothing.
    let scopePaths: readonly string[] | undefined
    try {
      const active = typeof event.sessionID === "string" ? activeRun(paths.artifactRoot, event.sessionID) : undefined
      if (active) {
        scopePaths = loadRun(paths, active.skill, active.runId).scope.paths
      }
    } catch {
      // An unreadable run scope cannot prove a path belongs to someone else.
      discard = { dirtyPaths: [], scopeUnknown: true }
      return discard
    }
    const artifactPath = relative(paths.projectRoot, paths.artifactRoot).split(sep).join("/")
    const dirty = dirtyPaths(paths.projectRoot, artifactPath ? [artifactPath] : [])
    if (dirty === undefined) return undefined
    discard = scopePaths === undefined ? { dirtyPaths: dirty } : { dirtyPaths: dirty, scopePaths }
    return discard
  }

  let escalate: { message: string } | undefined
  for (const classification of classifications) {
    if (classification.kind === "plain-commit" && !grantResolved) {
      grantResolved = true
      try {
        grant = readGrant(resolveGitCommonDir(paths.projectRoot))
      } catch {
        grant = { status: "invalid", reason: "unable to read local Git grant" }
      }
    }
    const decision = decide(classification, options.guardrails, grant, discardContext(classification.kind))
    // Only escalation is allowed: a configured `ask` never becomes `allow`. A host-resolved
    // allow stays in place for unparsed code channels so a saved approval or rule takes effect.
    if (decision?.effect === "ask") {
      if (hostAllow && classification.kind === "unparsed-git" && classification.hostDeferrable === true) continue
      escalate = { message: decision.message }
    }
  }
  if (!escalate) return
  event.effect = "ask"
  event.message = escalate.message
}

/** Apply the optional inspection allow and Git guardrails after execution policy. */
function evaluateGuardrails(
  event: any,
  resources: string[] | undefined,
  sandboxSequences: readonly InspectionSequence[] | undefined,
  deps: HookDeps,
  contextProven: boolean,
  shippedAllows: readonly string[],
  hostAllow: boolean,
): void {
  if (resources === undefined) {
    if (deps.options.guardrails === "off") return
    event.effect = "ask"
    event.message = "opencode-rig: shell resources must be strings; confirmation required."
    return
  }
  if (resources.length === 0) return
  if (deps.options.guardrails === "off" && event.effect !== "allow") return
  const sequences = sandboxSequences ?? inspectResources(resources, deps.paths, deps.options.guardrails)
  if (event.effect === "allow" && verificationNeedsConsent(resources, sequences, contextProven, shippedAllows, deps)) {
    event.effect = "ask"
    event.message =
      "opencode-rig: host verification requires confirmation unless the shell directory is proven trusted."
    return
  }
  if (deps.options.guardrails === "off") return
  if (contextProven && allowInspection(event, sequences, deps)) return
  escalateGuardrails(event, resources, contextProven, deps, hostAllow)
}

/** Demote configured verification allows when the execution directory cannot be vouched for. */
function verificationNeedsConsent(
  resources: readonly string[],
  sequences: readonly InspectionSequence[],
  contextProven: boolean,
  shippedAllows: readonly string[],
  { paths, options }: HookDeps,
): boolean {
  const directories = sequences.flatMap(({ verifications }) => verifications)
  if (
    contextProven &&
    sequences.every(({ ok }) => ok) &&
    directories.every((directory) => trustedRoot(paths, directory))
  )
    return false
  if (directories.length > 0) return true

  const isVerification = (command: string) =>
    inspectionSequence(command, paths.projectRoot, options.guardrails, () => true).kind === "verification"
  // The host can allow a wildcard whose argument tail the inspection model refuses.
  // Classify the literal part of the shipped rule, using the same verification model.
  return resources.some((resource) =>
    splitFragments(resource).some((fragment) => {
      if (isVerification(fragment)) return true
      // The host's resource matcher normalizes path separators.
      const normalized = fragment.replaceAll("\\", "/")
      return shippedAllows.some((pattern) => {
        const wildcard = pattern.endsWith(" *")
        const base = wildcard ? pattern.slice(0, -2) : pattern
        return (
          (normalized === base || (wildcard && normalized.startsWith(`${base} `))) &&
          isVerification(base.replace(/\.exe(?= )/, ""))
        )
      })
    }),
  )
}

export async function registerHooks(deps: HookDeps): Promise<HookRegistration[]> {
  const { ctx, paths, options, resourcesDir } = deps
  const registrations: HookRegistration[] = []
  const blueprint = readJsonIfExists<BlueprintManifest>(join(resourcesDir, "blueprint-manifest.json"))
  const shippedBlueprint = blueprint?.schema === 1 && blueprint.entries ? blueprint : undefined
  const shippedRules = readJsonIfExists<{ permissions: { action: string; resource: string; effect: string }[] }>(
    join(resourcesDir, "permissions.json"),
  )
  const shippedAllows = (shippedRules?.permissions ?? [])
    .filter(({ action, effect }) => action === "shell" && effect === "allow")
    .map(({ resource }) => resource)
  const shellCalls = new Map<string, ShellCall>()

  registrations.push(
    await ctx.permission.hook("evaluate", (event: any) => {
      // v2 reports shell commands as `shell` and Code Mode commands as
      // `execute`; both carry extractable subcommands that need classifying.
      if (event.action !== "shell" && event.action !== "execute") return
      const resources = commandResources(event.resources)
      try {
        if (event.effect === "deny") return
        const hostAllow = event.effect === "allow"
        const key =
          event.action === "shell" && event.source?.type === "tool"
            ? shellCallKey(event.sessionID, event.source)
            : undefined
        const call = key === undefined ? undefined : shellCalls.get(key)
        const contextIssue = shellContextIssue(call, resources, paths.projectRoot)
        const contextProven = contextIssue === undefined
        const contextMessage = contextIssue && event.action === "shell" ? ` ${contextIssue}` : ""
        const designedWrite = contextProven && isDesignedWriteEvent(event.action, resources, deps)
        const sandboxSequences =
          options.execution === "all-sandbox" && contextProven
            ? inspectResources(resources ?? [], paths, options.guardrails)
            : undefined
        if (
          options.execution === "all-sandbox" &&
          (!sandboxSequences || !permittedInSandboxMode(sandboxSequences, designedWrite))
        ) {
          event.effect = "deny"
          event.message =
            "opencode-rig: all-sandbox requires rig_sandbox for verification. Host commands must be proven inspection or designed Git writes." +
            contextMessage
          return
        }
        // A shipped command block is exact-text provenance; the always-ask classes
        // still run below, so this only sets the effect and continues.
        if (contextProven && isShippedBlock(event.action, resources, shippedBlueprint, deps)) {
          event.effect = "allow"
          event.message = "opencode-rig: shipped command block (exact text)."
        }
        if (designedWrite) {
          event.effect = "allow"
          event.message = "opencode-rig: designed Git write (review fetch, review worktree, owned staging)."
          return
        }
        if (contextProven && isComposedWriteEvent(event.action, resources, deps)) {
          event.effect = "allow"
          event.message = "opencode-rig: designed Git write with proven inspection fragments."
          return
        }
        evaluateGuardrails(event, resources, sandboxSequences, deps, contextProven, shippedAllows, hostAllow)
        if (contextMessage && event.effect === "ask")
          event.message = (event.message || "opencode-rig: shell context requires confirmation.") + contextMessage
      } finally {
        // Journaling is observation only; a ledger failure must not change the decision.
        if (options.journal) {
          try {
            journalDecision(event, resources, deps)
          } catch {
            // Keep the evaluation result even when the ledger cannot be written.
          }
        }
      }
    }),
  )

  registrations.push(
    await ctx.tool.hook("execute.before", (event: any) => {
      const key = shellCallKey(event.sessionID, event)
      if (key !== undefined) shellCalls.delete(key)
      const input = event.input
      if (key !== undefined && event.tool === "shell" && typeof input?.command === "string") {
        // OpenCode's shell input is `workdir`; its internal shell request uses `cwd`.
        // An omitted path is judged against the plugin location. When both
        // spellings are present, neither can override evidence of another directory.
        const directories = [input.workdir, input.cwd].filter((directory) => directory !== undefined)
        if (shellCalls.size >= MAX_SHELL_CALLS) shellCalls.delete(shellCalls.keys().next().value!)
        shellCalls.set(key, {
          directories: directories.length ? directories : [ctx.location?.directory],
          statements: shellStatements(input.command),
        })
      }
      if (!options.journal) return
      const plainObject =
        typeof input === "object" && input !== null && [Object.prototype, null].includes(Object.getPrototypeOf(input))
      const summary = plainObject
        ? Object.entries(input)
            .slice(0, 50)
            .map(([key, value]) => {
              const keyPolicy = redactValue({ [key]: null }) as Record<string, unknown>
              return Object.values(keyPolicy)[0] === "[redacted]"
                ? { key: redact(key), value: "[redacted]" }
                : { key: redact(key), sha256: sha256(JSON.stringify(value) ?? "undefined") }
            })
        : { sha256: sha256(JSON.stringify(input) ?? "undefined") }
      journal(paths, event.sessionID, {
        event: "tool.before",
        tool: event.tool,
        call_id: String(event.id),
        input: summary,
      })
    }),
  )
  registrations.push(
    await ctx.tool.hook("execute.after", (event: any) => {
      const key = shellCallKey(event.sessionID, event)
      if (key !== undefined) shellCalls.delete(key)
      if (!options.journal) return
      journal(paths, event.sessionID, {
        event: "tool.after",
        tool: event.tool,
        call_id: String(event.id),
        status: event.status,
        ...(event.status === "error" ? { error_sha256: sha256(String(event.error?.message ?? "unknown error")) } : {}),
      })
    }),
  )

  if (options.compactionPreserve) {
    registrations.push(
      await ctx.session.hook("context", (event: any) => {
        let run
        try {
          run = activeRun(paths.artifactRoot, event.sessionID)
        } catch {
          return
        }
        if (!run) return
        const text = `Active opencode-rig run: ${run.runId} (${run.skill}). Preserve the run ID, plan digest, open findings, and gate state in any summary.`
        if (Array.isArray(event.system)) event.system.push({ type: "text", text })
      }),
    )
  }

  return registrations
}
