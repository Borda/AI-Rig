/** Coordinate concurrent verification and bind its receipts to the configured project checks. */
import { randomUUID } from "node:crypto"
import { appendFileSync, chmodSync, readFileSync, lstatSync, unlinkSync, writeFileSync } from "node:fs"
import { join, resolve } from "node:path"
import { setTimeout as delay } from "node:timers/promises"
import { assertExecutionCheckout, pinnedHeadCheckpoint } from "./evidence.ts"
import { sha256 } from "./digest.ts"
import { detectGates, gateCommand, preCommitArguments, type GateSpec } from "./gates.ts"
import type { RigOptions } from "./options.ts"
import type { RigPaths } from "./paths.ts"
import {
  currentGateReceipts,
  gateSourceDigest,
  loadRun,
  runDirectory,
  saveRun,
  validateRunRecord,
  type GateBinding,
  type GateReceipt,
  type RunRecord,
} from "./run.ts"
import { ensureDir, readLines, writeJsonAtomic } from "./util/fsx.ts"

/** Lock only synchronous record changes. Never hold the lock during consent or a command. */
export async function withRunWrite<T>(paths: RigPaths, run: RunRecord, write: (current: RunRecord) => T): Promise<T> {
  const lock = join(runDirectory(paths, run.skill, run.run_id), ".record-lock")
  const until = Date.now() + 30_000
  for (;;) {
    try {
      writeFileSync(lock, String(process.pid), { flag: "wx", mode: 0o600 })
      break
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== "EEXIST") throw error
      if (Date.now() >= until)
        throw new Error("run write lock is still held; verify the owner or start a replacement run")
      await delay(25)
    }
  }
  try {
    return write(loadRun(paths, run.skill, run.run_id))
  } finally {
    unlinkSync(lock)
  }
}

/** Recheck pinned source and the intervening HEAD history around approval and execution. */
export function executionGuard(paths: RigPaths, run: RunRecord): () => void {
  const release = run.skill === "rig-release"
  const pin = release ? run.scope.base : run.scope.commit
  const checkpoint = () => {
    assertExecutionCheckout(paths, run.scope)
    return pin === undefined ? undefined : pinnedHeadCheckpoint(paths.projectRoot, pin)
  }
  const initial = checkpoint()
  return () => {
    if (checkpoint() !== initial)
      throw new Error(
        `pinned ${release ? "release" : "commit"} HEAD changed during gate execution or approval; stop this run`,
      )
  }
}

export interface VerificationBatch {
  readonly samples: GateReceipt[]
  publish(digest?: string): Promise<RunRecord>
}

/** Keep finalization out while any check, including a selective rerun, is outstanding. */
export async function duringVerification<T>(
  paths: RigPaths,
  run: RunRecord,
  execute: (batch: VerificationBatch) => Promise<T>,
): Promise<T> {
  const marker = join(runDirectory(paths, run.skill, run.run_id), ".checking-" + randomUUID())
  await withRunWrite(paths, run, (current) => {
    if (current.status !== "in_progress" || gateSourceDigest(current) !== gateSourceDigest(run))
      throw new Error("run scope changed or run is no longer in progress")
    writeFileSync(marker, String(process.pid), { flag: "wx", mode: 0o600 })
  })
  const samples: GateReceipt[] = []
  let publication: Promise<RunRecord> | undefined
  const publish = (digest?: string) => {
    publication = publishChecks(paths, run, samples, digest)
    return publication
  }
  try {
    return await execute({ samples, publish })
  } finally {
    // An endpoint check can throw after the command ran. Save those samples unbound,
    // superseding earlier passes. Leave the marker in place if persistence itself failed.
    if (!publication && samples.length) publish()
    if (publication) await publication
    unlinkSync(marker)
  }
}

/** Merge against the latest state under the same lock used by refresh and finalization. */
function publishChecks(
  paths: RigPaths,
  run: RunRecord,
  samples: readonly GateReceipt[],
  digest?: string,
): Promise<RunRecord> {
  return withRunWrite(paths, run, (current) => {
    if (current.status !== "in_progress") throw new Error("run is no longer in progress")
    const directory = ensureDir(join(paths.runsRoot, current.skill, current.run_id, "gates"))
    const verified = digest !== undefined && gateSourceDigest(current, paths.projectRoot) === digest
    const receipts = samples.map((receipt) => ({
      ...receipt,
      source_digest: verified ? digest : undefined,
    }))
    const ledger = join(directory, "receipts.jsonl")
    // A prior interruption may have appended a sample before updating run.json.
    const history = readLines(ledger).map((line) => JSON.parse(line))
    if (history.length < current.gates.length)
      throw new Error("gate receipt history is incomplete; start a replacement run")
    validateRunRecord({ ...current, gates: history })
    for (const receipt of receipts) {
      writeFileSync(join(directory, randomUUID() + ".json"), JSON.stringify(receipt, null, 2) + "\n", {
        flag: "wx",
        mode: 0o600,
      })
      appendFileSync(ledger, JSON.stringify(receipt) + "\n", { mode: 0o600 })
    }
    chmodSync(ledger, 0o600)
    const updated = { ...current, gates: [...history, ...receipts] }
    saveRun(paths, updated)
    writeJsonAtomic(join(directory, "summary.json"), updated.gates)
    return updated
  })
}

/** Recognize literal suite commands with common runner flags, never shell expressions or extra make targets. */
function testSuite(command: string): boolean {
  if (!/^[A-Za-z0-9_.\/ \t-]+$/.test(command)) return false
  const normalized = command.trim().replace(/[ \t]+/g, " ")
  if (/^(?:npm (?:run )?test|make test)$/.test(normalized)) return true
  const runner = /^((?:uv run )?(?:python(?:3)? -m )?pytest|(?:npx )?vitest run)(?: |$)/.exec(normalized)
  if (!runner) return false
  const flags = runner[1]!.endsWith("pytest")
    ? /^(?:-[qvx]+|--(?:quiet|verbose|disable-warnings|strict-markers|no-cov))$/
    : /^--(?:coverage|silent)$/
  const args = normalized.slice(runner[0].length)
  return (
    !args ||
    args.split(" ").every((arg) => flags.test(arg) || /^tests?(?:\/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*\/?$/.test(arg))
  )
}

/** Only documentation remediation can omit known test-suite commands. */
export function applicableGates(paths: RigPaths, run: RunRecord, options: RigOptions): GateSpec[] {
  const specs = detectGates(paths.projectRoot, options.gates)
  const docs =
    run.skill === "code-remediate" &&
    run.scope.entries.length > 0 &&
    run.scope.entries.every(
      ({ path }) =>
        !/(^|\/)(?:\.github|\.gitlab|\.claude|\.codex|tests?|skills?|agents?|rules?|prompts?|ci|config)(?:\/|\.)/i.test(
          path,
        ) &&
        !/(^|\/)(?:(?:AGENTS|CLAUDE|GEMINI|SKILL)\.md|(?:CMakeLists|requirements[^/]*)\.txt)$/i.test(path) &&
        /(?:^|\/)README$|\.(?:md|rst|txt)$/i.test(path),
    )
  if (!docs) return specs
  return specs.filter((spec) => spec.id !== "test" && !testSuite(spec.command))
}

/** Accept literal direct argv or the configured shell command as one exact argument. */
export function matchesSandboxCommand(spec: GateSpec, files: readonly string[], argv: readonly string[]): boolean {
  const args = spec.needsFiles
    ? ["pre-commit", ...preCommitArguments(files)]
    : /^[A-Za-z0-9_.,:/@+=-]+(?: [A-Za-z0-9_.,:/@+=-]+)*$/.test(spec.command)
      ? spec.command.split(" ")
      : ["sh", "-c", spec.command]
  return args.length === argv.length && args.every((arg, index) => argv[index] === arg)
}

/** Recheck the latest result for every applicable operation, including its whole file list. */
export function verificationProblems(
  paths: RigPaths,
  run: RunRecord,
  options: RigOptions,
  boundIds: readonly string[],
  specs: readonly GateSpec[],
  binding: GateBinding,
): string[] {
  const directory = runDirectory(paths, run.skill, run.run_id)
  const problems: string[] = []
  const history = readLines(join(directory, "gates", "receipts.jsonl")).map((line) => JSON.parse(line))
  if (JSON.stringify(history) !== JSON.stringify(run.gates))
    problems.push("gate receipt history disagrees with run.json; rerun the affected checks")
  const absent = boundIds.filter((id) => !specs.some((spec) => spec.id === id))
  if (absent.length) problems.push("configured gates removed; refresh the scope: " + absent.join(", "))
  const latest = currentGateReceipts(run, binding)
  const files = run.scope.entries.map((entry) => entry.path)
  for (const spec of specs) {
    const receipt = latest.find((gate) => gate.id === spec.id)
    if (
      !receipt ||
      receipt.status !== "passed" ||
      receipt.exit_code !== 0 ||
      receipt.command !== gateCommand(spec, files) ||
      (options.execution === "all-sandbox"
        ? !receipt.source.startsWith("sandbox:") ||
          (options.sandboxImage && receipt.source !== "sandbox:" + options.sandboxImage)
        : receipt.source !== spec.source)
    )
      problems.push("missing passing check for the current command and complete scope: " + spec.id)
  }
  if (!specs.length && !run.gate_exemption) problems.push("no applicable gate; record a manual substitute at run start")
  return problems
}

/** Require a regular nonempty file list bound by the release run after the latest source change. */
export function verifiedPackage(paths: RigPaths, run: RunRecord): boolean {
  const path = join(runDirectory(paths, run.skill, run.run_id), "package-files.txt")
  const record = run.outputs.filter((output) => resolve(paths.projectRoot, output.path) === path).at(-1)
  if (!record || !lstatSync(path, { throwIfNoEntry: false })?.isFile()) return false
  const bytes = readFileSync(path)
  return Boolean(bytes.toString("utf8").trim()) && sha256(bytes) === record.sha256
}
