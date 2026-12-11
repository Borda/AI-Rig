/** rig_trust and rig_sandbox: the forked-PR decision and the container boundary. */
import { execFileSync, spawn, spawnSync } from "node:child_process"
import {
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  realpathSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs"
import { tmpdir } from "node:os"
import { dirname, join } from "node:path"
import { afterEach, describe, expect, it, vi } from "vitest"
import { TRUST_WORDS } from "../../src/trust.ts"
import { Project, createHarness, track } from "../helpers/harness.ts"

vi.mock("node:child_process", async (original) => {
  const actual = await original<typeof import("node:child_process")>()
  return { ...actual, spawn: vi.fn(actual.spawn), spawnSync: vi.fn(actual.spawnSync) }
})
vi.mock("node:fs", async (original) => {
  const actual = await original<typeof import("node:fs")>()
  return { ...actual, rmSync: vi.fn(actual.rmSync) }
})

const actualProcess = await vi.importActual<typeof import("node:child_process")>("node:child_process")
const actualFs = await vi.importActual<typeof import("node:fs")>("node:fs")
const pinned = `repo@sha256:${"a".repeat(64)}`
afterEach(() => vi.resetAllMocks())

/** Use a real local child for the process lifecycle while substituting the external container engine. */
function stubEngine(
  ready: boolean,
  payload: string | null = "process.exit(0)",
  onRun?: (args: readonly string[]) => void,
) {
  vi.mocked(spawnSync).mockImplementation((program, args, options) => {
    if (program !== "docker" && program !== "podman") return actualProcess.spawnSync(program, args, options)
    const status = args?.[0] === "--version" || (ready && program === "docker") ? 0 : 125
    const stdout = args?.[0] === "image" ? `sha256:${"b".repeat(64)}` : Buffer.alloc(0)
    return { status, pid: 0, signal: null, output: [], stdout, stderr: Buffer.alloc(0) }
  })
  vi.mocked(spawn).mockImplementation((program, args, options) => {
    if (program !== "docker" && program !== "podman") return actualProcess.spawn(program, args, options)
    onRun?.(args ?? [])
    if (payload === null) return actualProcess.spawn(join(tmpdir(), "missing-engine", "docker"), [], options)
    return actualProcess.spawn(process.execPath, ["-e", payload], options)
  })
}

function reviewRepo(): { root: string; commit: string } {
  mkdirSync(join(tmpdir(), "opencode"), { recursive: true })
  const root = mkdtempSync(join(tmpdir(), "opencode/review-"))
  const run = (...args: string[]) => execFileSync("git", args, { cwd: root, encoding: "utf8", stdio: "ignore" })
  run("init", "-q")
  run("config", "user.email", "rig@example.com")
  run("config", "user.name", "Rig Test")
  run("config", "commit.gpgsign", "false")
  writeFileSync(join(root, "probe.txt"), "third-party\n")
  writeFileSync(join(root, ".env"), "filtered\n")
  run("add", "-A")
  run("commit", "-qm", "third-party")
  return { root, commit: execFileSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).trim() }
}

describe("rig_trust", () => {
  it("records one commit only after the literal answer and reports it", async () => {
    const project = Project.withCommit()
    project.write(".gitignore", ".opencode-rig/\n")
    const harness = await createHarness(project)
    const review = reviewRepo()
    try {
      await expect(
        harness.call("rig_trust", {
          action: "approve",
          commit: review.commit,
          worktree: review.root,
          ref: "refs/rig-review/pr-563-0123456789ab",
          confirm: "yes",
        }),
      ).rejects.toThrow(/Trust this PR/)
      const approved = await harness.call("rig_trust", {
        action: "approve",
        commit: review.commit,
        worktree: review.root,
        ref: "refs/rig-review/pr-563-0123456789ab",
        confirm: TRUST_WORDS,
      })
      expect(approved.content).toContain(review.commit)
      expect(existsSync(project.path(`.opencode-rig/trust/${review.commit}.json`))).toBe(true)
      expect(harness.assertions.at(-1)?.action).toBe("rig_trust")
      const status = await harness.call("rig_trust", { action: "status" })
      expect(status.content).toContain(review.commit)
    } finally {
      rmSync(review.root, { recursive: true, force: true })
    }
  })

  it.each([{ execution: "all-sandbox" }, { inspection: false }, { guardrails: "off" }])(
    "refuses a trust record the active policy cannot honor (%j)",
    async (options) => {
      const project = Project.withCommit()
      const harness = await createHarness(project, options)
      const review = reviewRepo()
      track(() => rmSync(review.root, { recursive: true, force: true }))
      await expect(
        harness.call("rig_trust", {
          action: "approve",
          commit: review.commit,
          worktree: review.root,
          ref: "refs/rig-review/pr-1-0123456789ab",
          confirm: TRUST_WORDS,
        }),
      ).rejects.toThrow(/active execution policy/)
      expect(project.exists(`.opencode-rig/trust/${review.commit}.json`)).toBe(false)
      expect(harness.assertions).toHaveLength(0)
    },
  )
})

describe("rig_sandbox", () => {
  it("rejects an empty command", async () => {
    const project = Project.withCommit()
    project.write(".gitignore", ".opencode-rig/\n")
    const harness = await createHarness(project)
    await expect(harness.call("rig_sandbox", { worktree: project.root, argv: [] })).rejects.toThrow(/argv/)
  })

  it("refuses a worktree outside the project or review root before any runtime work", async () => {
    const project = Project.withCommit()
    project.write(".gitignore", ".opencode-rig/\n")
    const harness = await createHarness(project)
    await expect(
      harness.call("rig_sandbox", {
        worktree: "/etc",
        argv: ["true"],
        image: `repo@sha256:${"a".repeat(64)}`,
      }),
    ).rejects.toThrow(/project root or a review worktree/)
    await expect(
      harness.call("rig_sandbox", {
        worktree: join(project.root, "missing-worktree"),
        argv: ["true"],
        image: `repo@sha256:${"a".repeat(64)}`,
      }),
    ).rejects.toThrow(/project root or a review worktree/)
  })

  describe.each([
    { prerequisite: "image", image: undefined, reason: /no sandbox image is configured/i },
    {
      prerequisite: "runtime",
      image: `repo@sha256:${"a".repeat(64)}`,
      reason: /no container runtime .* reachable/i,
    },
  ])("when the sandbox $prerequisite is unavailable", ({ prerequisite, image, reason }) => {
    it.each([
      { scenario: "fork-sandbox review worktree", options: {}, root: "review", trust: true },
      { scenario: "host review worktree", options: { execution: "host" }, root: "review", trust: true },
      { scenario: "all-sandbox review worktree", options: { execution: "all-sandbox" }, root: "review", trust: false },
      { scenario: "project root", options: {}, root: "project", trust: false },
      { scenario: "inspection disabled", options: { inspection: false }, root: "review", trust: false },
      { scenario: "guardrails disabled", options: { guardrails: "off" }, root: "review", trust: false },
      { scenario: "unmodeled command", options: {}, root: "review", trust: false, argv: ["true"] },
      { scenario: "read-only command", options: {}, root: "review", trust: false, argv: ["git", "status"] },
      { scenario: "ambiguous shell argument", options: {}, root: "review", trust: false, argv: ["npm test"] },
      {
        scenario: "assignment-shaped executable",
        options: {},
        root: "review",
        trust: false,
        argv: ["MODE=test", "npm", "test"],
      },
      {
        scenario: "out-of-tree verification operand",
        options: {},
        root: "review",
        trust: false,
        argv: ["pytest", "../outside"],
      },
    ])("reports the available next action for $scenario", async ({ options, root, trust, argv = ["npm", "test"] }) => {
      const project = Project.withCommit({ ".gitignore": ".opencode-rig/\n" })
      const harness = await createHarness(project, options)
      const worktree = sandboxWorktree(project, root)
      stubEngine(false)
      const result = await harness.call("rig_sandbox", { worktree, argv, image })
      const expected = trust ? "request-trust" : root === "project" ? "run-on-host" : "mark-incomplete"
      const receipt = JSON.parse(result.content)
      expect(receipt).toMatchObject({
        status: "unavailable",
        disposition: `not-run:${prerequisite}`,
        next_action: { kind: expected },
        network: "none",
      })
      expect(receipt.reason).toMatch(reason)
      expect(receipt.next_action.command).toEqual(
        expected === "mark-incomplete" ? undefined : expect.stringContaining("&& npm test"),
      )
      expect(JSON.parse(readFileSync(result.metadata.receipt_path, "utf8"))).toEqual(receipt)
      expect(spawn).not.toHaveBeenCalled()
    })
  })

  it.each(["recorded trust", "own worktree"])("reuses %s when the runtime is unavailable", async (authority) => {
    const project = Project.withCommit({ ".gitignore": ".opencode-rig/\n" })
    const harness = await createHarness(project)
    const worktree = sandboxWorktree(project, authority === "recorded trust" ? "review" : "empty-review")
    if (authority === "recorded trust") {
      const commit = project.git("-C", worktree, "rev-parse", "HEAD")
      await harness.call("rig_trust", {
        action: "approve",
        commit,
        worktree,
        ref: "refs/rig-review/pr-1-0123456789ab",
        confirm: TRUST_WORDS,
      })
    } else {
      project.git("worktree", "add", "--detach", worktree, "HEAD")
    }
    stubEngine(false)
    const { content } = await harness.call("rig_sandbox", { worktree, argv: ["npm", "test"], image: pinned })
    expect(JSON.parse(content)).toMatchObject({
      disposition: "not-run:runtime",
      next_action: { kind: "run-on-host", command: expect.stringContaining("&& npm test") },
    })
  })

  it("mounts a filtered physical copy of the directory named in the authorization", async () => {
    const project = Project.withCommit({ ".env": "filtered\n" })
    const harness = await createHarness(project)
    const alias = new Project().path("alias")
    symlinkSync(project.root, alias, "junction")
    let mounted: { directory: boolean; filtered: boolean } | undefined
    stubEngine(true, "process.exit(0)", (args) => {
      const source = args[args.indexOf("-v") + 1]!.slice(0, -":/work".length)
      mounted = { directory: lstatSync(source).isDirectory(), filtered: !existsSync(join(source, ".env")) }
    })
    const { content } = await harness.call("rig_sandbox", { worktree: alias, argv: ["npm", "test"], image: pinned })
    expect(mounted).toEqual({ directory: true, filtered: true })
    const authorized = realpathSync.native(project.root)
    expect(harness.assertions.at(-1)?.resources).toEqual([authorized])
    expect(JSON.parse(content)).toMatchObject({ worktree: authorized, disposition: "ran-passed" })
  })

  it.each([
    { code: 0, network: true, disposition: "ran-passed", action: "record-result" },
    { code: 1, network: false, disposition: "ran-failed", action: "record-result" },
    ...[125, 126, 127].map((code) => ({
      code,
      network: false,
      disposition: "not-run:launch",
      action: "mark-incomplete",
    })),
  ])(
    "records $disposition for engine exit $code with the effective network setting",
    async ({ code, network, disposition, action }) => {
      const project = Project.withCommit()
      const harness = await createHarness(project)
      const networkMode = network ? "bridge" : "none"
      stubEngine(true, `process.exit(${code})`)
      const { content } = await harness.call("rig_sandbox", {
        worktree: project.root,
        argv: ["npm", "test"],
        image: pinned,
        network,
      })
      expect(spawn).toHaveBeenCalledWith(
        "docker",
        expect.arrayContaining(["--network", networkMode]),
        expect.anything(),
      )
      expect(JSON.parse(content)).toMatchObject({
        disposition,
        exit_code: code,
        network: networkMode,
        next_action: { kind: action },
      })
    },
  )

  it("returns an inline setup receipt when the artifact directory is unusable", async () => {
    const project = Project.withCommit()
    const harness = await createHarness(project)
    project.write(".opencode-rig/sandbox", "file in place of log directory")
    stubEngine(true)
    const { content, metadata } = await harness.call("rig_sandbox", {
      worktree: project.root,
      argv: ["npm", "test"],
      image: pinned,
    })
    expect(JSON.parse(content)).toMatchObject({
      disposition: "not-run:setup",
      next_action: { kind: "mark-incomplete" },
    })
    expect(metadata.receipt_error).toBeDefined()
    expect(spawn).not.toHaveBeenCalled()
  })

  it("refuses an empty review directory before authorization even without an image", async () => {
    const project = Project.withCommit()
    const harness = await createHarness(project)
    const worktree = sandboxWorktree(project, "empty-review")
    await expect(harness.call("rig_sandbox", { worktree, argv: ["npm", "test"] })).rejects.toThrow(
      /review worktree HEAD/,
    )
    expect(harness.assertions).toEqual([])
    expect(spawn).not.toHaveBeenCalled()
  })

  it("records a setup failure when Git cannot archive the authorized commit", async () => {
    const project = Project.withCommit()
    const harness = await createHarness(project)
    const worktree = sandboxWorktree(project, "review")
    stubEngine(true)
    const probe = vi.mocked(spawnSync).getMockImplementation()!
    vi.mocked(spawnSync).mockImplementation((program, args, options) => {
      if (program === "git" && args?.includes("archive")) {
        return { status: 1, pid: 0, signal: null, output: [], stdout: "", stderr: "" }
      }
      return probe(program, args, options)
    })
    const { content, metadata } = await harness.call("rig_sandbox", { worktree, argv: ["npm", "test"], image: pinned })
    expect(JSON.parse(content)).toMatchObject({
      disposition: "not-run:setup",
      reason: expect.stringContaining("could not archive the authorized review commit"),
      next_action: { kind: "mark-incomplete" },
    })
    expect(JSON.parse(readFileSync(metadata.receipt_path, "utf8"))).toEqual(JSON.parse(content))
    expect(spawn).not.toHaveBeenCalled()
  })

  it.each([
    { event: "engine disappearance after readiness probe", payload: null, disposition: "not-run:launch" },
    { event: "timeout", payload: "setInterval(() => {}, 500)", disposition: "not-run:timeout" },
  ])("returns an incomplete receipt for $event", async ({ payload, disposition }) => {
    const project = Project.withCommit()
    const harness = await createHarness(project)
    stubEngine(true, payload)
    const { content } = await harness.call("rig_sandbox", {
      worktree: project.root,
      argv: ["npm", "test"],
      image: pinned,
      timeout_ms: 1_000,
    })
    expect(JSON.parse(content)).toMatchObject({
      disposition,
      exit_code: null,
      next_action: { kind: "mark-incomplete" },
    })
  })

  it("settles with the execution outcome and cleanup error when copy deletion fails", async () => {
    const project = Project.withCommit()
    const harness = await createHarness(project)
    stubEngine(true, "process.exit(0)", (args) => {
      const root = dirname(args[args.indexOf("-v") + 1]!.slice(0, -":/work".length))
      track(() => actualFs.rmSync(root, { force: true, recursive: true }))
      vi.mocked(rmSync).mockImplementation((path, options) => {
        if (path === root) throw Object.assign(new Error("cleanup denied"), { code: "EACCES" })
        return actualFs.rmSync(path, options)
      })
    })
    const { content, metadata } = await harness.call("rig_sandbox", {
      worktree: project.root,
      argv: ["npm", "test"],
      image: pinned,
    })
    expect(JSON.parse(content)).toMatchObject({
      disposition: "ran-passed",
      cleanup_error: expect.stringContaining("cleanup denied"),
      next_action: { kind: "record-result" },
    })
    expect(JSON.parse(readFileSync(metadata.receipt_path, "utf8"))).toEqual(JSON.parse(content))
  }, 3_000)
})

describe("rig_sandbox authorized source", () => {
  /** Run `change` while the permission prompt is pending, as a parallel agent could. */
  async function sandboxDuringPrompt(change: (root: string) => void, onRun?: (args: readonly string[]) => void) {
    const project = Project.withCommit()
    const review = reviewRepo()
    track(() => actualFs.rmSync(review.root, { recursive: true, force: true }))
    const harness = await createHarness(project)
    const assertPermission = harness.ctx.permission.assert
    harness.ctx.permission.assert = async (input: any) => {
      await assertPermission(input)
      change(review.root)
    }
    stubEngine(true, "process.exit(0)", onRun)
    const { content } = await harness.call("rig_sandbox", {
      worktree: review.root,
      argv: ["npm", "test"],
      image: pinned,
    })
    return { review, receipt: JSON.parse(content) }
  }

  it("records the authorized commit in the receipt", async () => {
    const { review, receipt } = await sandboxDuringPrompt(() => {})
    expect(receipt, receipt.reason).toMatchObject({ disposition: "ran-passed", commit: review.commit })
    const tarCall = vi.mocked(spawnSync).mock.calls.find(([program]) => program === "tar")
    expect(tarCall?.slice(1)).toEqual([
      ["-xf", "source.tar", "-C", "work"],
      expect.objectContaining({ cwd: expect.any(String) }),
    ])
  })

  it("mounts committed review content after tracked and untracked files change during approval", async () => {
    let mounted: { tracked: string; untracked: boolean; filtered: boolean } | undefined
    const { review, receipt } = await sandboxDuringPrompt(
      (root) => {
        writeFileSync(join(root, "probe.txt"), "changed during approval\n")
        writeFileSync(join(root, "untracked.txt"), "created during approval\n")
      },
      (args) => {
        const source = args[args.indexOf("-v") + 1]!.slice(0, -":/work".length)
        mounted = {
          tracked: readFileSync(join(source, "probe.txt"), "utf8"),
          untracked: existsSync(join(source, "untracked.txt")),
          filtered: !existsSync(join(source, ".env")),
        }
      },
    )
    expect(receipt, receipt.reason).toMatchObject({ disposition: "ran-passed", commit: review.commit })
    expect(mounted).toEqual({ tracked: "third-party\n", untracked: false, filtered: true })
  })

  it("mounts committed bytes when the user's Git converts line endings on output", async () => {
    let tracked: string | undefined
    const { review, receipt } = await sandboxDuringPrompt(
      (root) => execFileSync("git", ["config", "core.autocrlf", "true"], { cwd: root }),
      (args) => {
        const source = args[args.indexOf("-v") + 1]!.slice(0, -":/work".length)
        tracked = readFileSync(join(source, "probe.txt"), "utf8")
      },
    )
    expect(receipt, receipt.reason).toMatchObject({ disposition: "ran-passed", commit: review.commit })
    expect(tracked).toBe("third-party\n")
  })

  it("refuses authorization before the prompt when the review HEAD read times out", async () => {
    const project = Project.withCommit()
    const harness = await createHarness(project)
    const worktree = sandboxWorktree(project, "review")
    let timedOut = false
    vi.mocked(spawnSync).mockImplementation((program, args, options) => {
      if (program === "git" && args?.includes("rev-parse") && (options as { timeout?: number })?.timeout === 10_000) {
        timedOut = true
        return {
          error: Object.assign(new Error("git HEAD read timed out"), { code: "ETIMEDOUT" }),
          status: null,
          pid: 0,
          signal: "SIGTERM",
          output: [],
          stdout: "",
          stderr: "",
        }
      }
      return actualProcess.spawnSync(program, args, options)
    })
    await expect(harness.call("rig_sandbox", { worktree, argv: ["npm", "test"], image: pinned })).rejects.toThrow(
      /review worktree HEAD/,
    )
    expect(timedOut).toBe(true)
    expect(harness.assertions).toEqual([])
    expect(spawn).not.toHaveBeenCalled()
  })

  it("reads the authorized commit with its own longer Git timeout", async () => {
    await sandboxDuringPrompt(() => {})
    const headReads = vi
      .mocked(spawnSync)
      .mock.calls.filter(([program, args]) => program === "git" && args?.includes("rev-parse"))
      .map(([, , options]) => (options as { timeout?: number } | undefined)?.timeout)
    // Authorization, before the copy and after it; trust checks elsewhere keep their 1 s bound.
    expect(headReads.filter((timeout) => timeout === 10_000).length).toBeGreaterThanOrEqual(3)
    expect(headReads.every((timeout) => timeout === 10_000 || timeout === 1_000)).toBe(true)
  })

  it("refuses the copy when the worktree moves to another commit while the prompt is pending", async () => {
    const { review, receipt } = await sandboxDuringPrompt((root) => {
      execFileSync("git", ["commit", "-q", "--allow-empty", "-m", "swapped"], { cwd: root, stdio: "ignore" })
    })
    expect(receipt).toMatchObject({
      disposition: "not-run:setup",
      commit: review.commit,
      reason: expect.stringContaining("changed after authorization"),
    })
    expect(spawn).not.toHaveBeenCalled()
  })

  it("refuses the copy when another directory takes the authorized path while the prompt is pending", async () => {
    const { receipt } = await sandboxDuringPrompt((root) => {
      actualFs.rmSync(root, { recursive: true, force: true })
      mkdirSync(root)
      writeFileSync(join(root, "probe.txt"), "other content\n")
    })
    expect(receipt).toMatchObject({
      disposition: "not-run:setup",
      reason: expect.stringContaining("changed after authorization"),
    })
    expect(spawn).not.toHaveBeenCalled()
  })
})

/** Arrange the checkout, a committed review worktree, or an empty directory with the same shape. */
function sandboxWorktree(project: Project, root: string): string {
  if (root === "project") return project.root
  mkdirSync(join(tmpdir(), "opencode"), { recursive: true })
  const worktree = root === "review" ? reviewRepo().root : mkdtempSync(join(tmpdir(), "opencode/review-"))
  track(() => rmSync(worktree, { recursive: true, force: true }))
  return worktree
}

it("binds only matching sandbox checks to a release and supersedes failed checks", async () => {
  const project = Project.withCommit({ ".gitignore": ".opencode-rig/\n", "src/a.ts": "export const a=1\n" })
  const harness = await createHarness(project, {
    execution: "all-sandbox",
    gates: ["node --version"],
    sandboxImage: pinned,
  })
  const begun = await harness.call("rig_evidence", {
    action: "start",
    skill: "rig-release",
    release_head: project.git("rev-parse", "HEAD"),
    paths: ["src"],
  })
  const output = `.opencode-rig/runs/rig-release/${begun.metadata.run_id}/package-files.txt`
  project.write(output, "src/a.ts\n")
  await harness.call("rig_evidence", { action: "record", outputs: [output] })
  await expect(harness.call("rig_gate", { action: "run" })).rejects.toThrow(/all-sandbox/)
  const run = { worktree: project.root, argv: ["node", "--version"] }
  const final = { action: "finalize" }
  stubEngine(true)
  await harness.call("rig_sandbox", { ...run, argv: ["node", "--help"] })
  await harness.call("rig_sandbox", { ...run, image: "other@sha256:" + "c".repeat(64) })
  await harness.call("rig_sandbox", { ...run, network: true })
  expect((await harness.call("rig_evidence", final)).metadata.ok).toBe(false)
  stubEngine(false)
  await harness.call("rig_sandbox", run)
  expect((await harness.call("rig_evidence", final)).metadata.ok).toBe(false)
  stubEngine(true, "process.exit(1)")
  await harness.call("rig_sandbox", run)
  expect((await harness.call("rig_evidence", final)).metadata.ok).toBe(false)
  stubEngine(true)
  await harness.call("rig_sandbox", run)
  expect((await harness.call("rig_evidence", final)).metadata.ok).toBe(true)
})

it("refuses certification when the sandbox copy omits scoped files", async () => {
  const project = Project.withCommit({ ".env": "private test sample\n" })
  const harness = await createHarness(project, { execution: "all-sandbox", gates: ["node --version"] })
  await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", paths: [".env"] })
  stubEngine(true)
  const result = await harness.call("rig_sandbox", {
    worktree: project.root,
    argv: ["node", "--version"],
    image: pinned,
  })
  expect(result.metadata.disposition).toBe("not-run:setup")
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(false)
})

it("certifies full pre-commit coverage only", async () => {
  const project = Project.withCommit({ ".pre-commit-config.yaml": "repos: []\n", "src/one": "one", "src/two": "two" })
  const harness = await createHarness(project, { execution: "all-sandbox", sandboxImage: pinned })
  await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", paths: ["src"] })
  await harness.call("rig_evidence", { action: "record", reviewer: "auditor" })
  stubEngine(true)
  const argv = ["pre-commit", "run", "--files", "src/one"]
  await harness.call("rig_sandbox", { worktree: project.root, argv })
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(false)
  await harness.call("rig_sandbox", { worktree: project.root, argv: [...argv, "src/two"] })
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(true)
})

it.skipIf(!process.env.OPENCODE_RIG_TEST_IMAGE)("runs an isolated release gate", async () => {
  const project = Project.withCommit({
    ".gitignore": ".opencode-rig/\n",
    "src/check.js": "if (require('node:fs').existsSync('.git')) process.exit(1)\n",
  })
  const harness = await createHarness(project, {
    execution: "all-sandbox",
    gates: ["node src/check.js"],
    sandboxImage: process.env.OPENCODE_RIG_TEST_IMAGE,
  })
  const begun = await harness.call("rig_evidence", {
    action: "start",
    skill: "rig-release",
    release_head: project.git("rev-parse", "HEAD"),
    paths: ["src"],
  })
  const output = `.opencode-rig/runs/rig-release/${begun.metadata.run_id}/package-files.txt`
  project.write(output, "src/check.js\n")
  await harness.call("rig_evidence", { action: "record", outputs: [output] })
  const result = await harness.call("rig_sandbox", { worktree: project.root, argv: ["node", "src/check.js"] })
  expect(result.metadata.disposition, result.content).toBe("ran-passed")
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(true)
})

it("does not certify sandbox checks after the copied source was rewritten", async () => {
  const project = Project.withCommit()
  const harness = await createHarness(project, {
    execution: "all-sandbox",
    gates: ["node --version"],
    sandboxImage: pinned,
  })
  await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", paths: ["src"] })
  await harness.call("rig_evidence", { action: "record", reviewer: "auditor" })
  stubEngine(true, "process.exit(0)", (args) => {
    const mount = args[args.indexOf("-v") + 1]!.replace(/:\/work$/, "")
    writeFileSync(join(mount, "src/a.ts"), "rewritten")
  })
  await harness.call("rig_sandbox", { worktree: project.root, argv: ["node", "--version"] })
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(false)
})

it("keeps a partial host pre-commit receipt without certifying the entire scope", async () => {
  const project = Project.withCommit({ ".pre-commit-config.yaml": "repos: []\n", "src/one": "one", "src/two": "two" })
  const harness = await createHarness(project)
  await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", paths: ["src"] })
  await harness.call("rig_evidence", { action: "record", reviewer: "auditor" })
  vi.mocked(spawn).mockImplementation((program, args, options) =>
    program === "pre-commit"
      ? actualProcess.spawn(process.execPath, ["-e", "process.exit(0)"], options)
      : actualProcess.spawn(program, args, options),
  )
  await harness.call("rig_gate", { action: "run", files: ["src/one"] })
  const partial = JSON.parse((await harness.call("rig_evidence", { action: "inspect" })).content)
  expect(partial.gates[0].status).toBe("passed")
  expect(partial.gates[0].source_digest).toBeUndefined()
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(false)
  await harness.call("rig_gate", { action: "run" })
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(true)
})

it("credits each sandbox execution to one configured gate", async () => {
  const project = Project.withCommit()
  const harness = await createHarness(project, {
    execution: "all-sandbox",
    gates: ["node --version", "node --version"],
    sandboxImage: pinned,
  })
  await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", paths: ["src"] })
  await harness.call("rig_evidence", { action: "record", reviewer: "auditor" })
  stubEngine(true)
  const check = { worktree: project.root, argv: ["node", "--version"] }
  await harness.call("rig_sandbox", check)
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(false)
  await harness.call("rig_sandbox", check)
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(true)
})

it("requires a new sandbox check if a Makefile recipe changes", async () => {
  const project = Project.withCommit({ Makefile: "test:\n\tnode --version\n", "src/one": "one" })
  const harness = await createHarness(project, { execution: "all-sandbox", sandboxImage: pinned })
  await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", paths: ["src"] })
  await harness.call("rig_evidence", { action: "record", reviewer: "auditor" })
  stubEngine(true)
  const check = { worktree: project.root, argv: ["make", "test"] }
  await harness.call("rig_sandbox", check)
  project.write("Makefile", "test:\n\tnode --help\n")
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(false)
  await harness.call("rig_sandbox", check)
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(true)
})

it("certifies a matching commit checkout under all-sandbox", async () => {
  const project = Project.withCommit()
  const harness = await createHarness(project, {
    execution: "all-sandbox",
    sandboxImage: pinned,
    gates: ["node --version"],
  })
  await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", commit: "HEAD" })
  await harness.call("rig_evidence", { action: "record", reviewer: "auditor" })
  stubEngine(true)
  await harness.call("rig_sandbox", { worktree: project.root, argv: ["node", "--version"] })
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(true)
})

it.each([{ paths: ["src"] }, { paths: ["src", "Makefile"] }])(
  "checks target bytes of an internal recipe link before and after the sandbox check: $paths",
  async ({ paths }) => {
    const project = Project.withCommit({ "src/a.ts": "valid", "build.mk": "test:\n\tnode --version\n" })
    symlinkSync("build.mk", project.path("Makefile"), "file")
    const harness = await createHarness(project, { execution: "all-sandbox", sandboxImage: pinned })
    await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", paths })
    await harness.call("rig_evidence", { action: "record", reviewer: "auditor" })
    const check = { worktree: project.root, argv: ["make", "test"] }
    stubEngine(true, "process.exit(0)", (args) => {
      const mount = args[args.indexOf("-v") + 1]!.replace(/:\/work$/, "")
      writeFileSync(join(mount, "build.mk"), "test:\n\tfalse\n")
    })
    const outcome = await harness.call("rig_sandbox", check)
    expect(outcome.metadata.disposition, outcome.content).toBe("ran-failed")
    expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(false)
    stubEngine(true)
    expect((await harness.call("rig_sandbox", check)).metadata.disposition).toBe("ran-passed")
    expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(true)
  },
)

it("supersedes a sandbox pass after a failed rerun leaves a dirty checkout", async () => {
  const project = Project.withCommit()
  const original = project.read("src/a.ts")
  const harness = await createHarness(project, {
    execution: "all-sandbox",
    sandboxImage: pinned,
    gates: ["node --version"],
  })
  await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", commit: "HEAD" })
  await harness.call("rig_evidence", { action: "record", reviewer: "auditor" })
  stubEngine(true)
  const check = { worktree: project.root, argv: ["node", "--version"] }
  await harness.call("rig_sandbox", check)
  stubEngine(true, "process.exit(1)", () => project.write("src/a.ts", "dirty"))
  await expect(harness.call("rig_sandbox", check)).rejects.toThrow(/commit/)
  project.write("src/a.ts", original)
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(false)
  const run = JSON.parse((await harness.call("rig_evidence", { action: "inspect" })).content)
  expect(run.gates[1]).toMatchObject({ status: "failed", exit_code: 1 })
  expect(run.gates[1].source_digest).toBeUndefined()
  stubEngine(true)
  await harness.call("rig_sandbox", check)
  expect((await harness.call("rig_evidence", { action: "finalize" })).metadata.ok).toBe(true)
})
