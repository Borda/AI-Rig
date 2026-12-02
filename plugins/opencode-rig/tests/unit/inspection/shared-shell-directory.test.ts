/**
 * The host can omit shell context commands from permission resources.
 * Evaluate the full shell input and the host's resource list independently.
 */
import { execFileSync } from "node:child_process"
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterEach, describe, expect, it } from "vitest"
import { trustFor, TRUST_WORDS, writeTrust } from "../../../src/trust.ts"
import { Project, createHarness } from "../../helpers/harness.ts"

const cleanup: string[] = []
afterEach(() => {
  for (const path of cleanup.splice(0)) rmSync(path, { recursive: true, force: true })
})

/** Create a committed third-party checkout under the host review temp root. */
function reviewWorktree(): { root: string; commit: string } {
  mkdirSync(join(tmpdir(), "opencode"), { recursive: true })
  const root = mkdtempSync(join(tmpdir(), "opencode", "review-"))
  cleanup.push(root)
  const git = (...args: string[]) => execFileSync("git", args, { cwd: root, encoding: "utf8", stdio: "pipe" })
  git("init", "-q")
  git("config", "user.email", "rig@example.com")
  git("config", "user.name", "Rig Test")
  git("config", "commit.gpgsign", "false")
  writeFileSync(join(root, "probe.txt"), "third-party code\n")
  git("add", "-A")
  git("commit", "-qm", "third-party")
  return { root, commit: git("rev-parse", "HEAD").trim() }
}

/** Send the full command and the resources the host keeps from it. */
async function evaluate(project: Project, command: string, resources: string[], options: Record<string, unknown> = {}) {
  const harness = await createHarness(project, options)
  const hook = harness.permissionHooks.get("evaluate")
  if (!hook) throw new Error("no evaluate hook registered")
  const event: any = { action: "shell", resources, effect: "ask", message: "Configured ask" }
  await hook(event, { command })
  return event
}

describe("verification across shell resources", () => {
  it.each([
    { order: "cd first", entered: true },
    { order: "cd last", entered: false },
  ])("asks when untrusted review code could run the check ($order)", async ({ entered }) => {
    const project = Project.withCommit()
    const review = reviewWorktree()
    const enter = `cd '${review.root}' && git status`
    const verify = "python -m pytest tests -q"
    const command = entered ? `${enter}\n${verify}` : `${verify}\n${enter}`
    const resources = entered ? ["git status", verify] : [verify, "git status"]
    const event = await evaluate(project, command, resources)
    expect(event).toMatchObject({ effect: "ask", message: expect.stringContaining("directory change") })
  })

  it("keeps the ask after a directory change into a trusted review", async () => {
    const project = Project.withCommit()
    const review = reviewWorktree()
    writeTrust(project.path(".opencode-rig"), {
      commit: review.commit,
      worktree: review.root,
      ref: "refs/rig-review/pr-563-0123456789ab",
      words: TRUST_WORDS,
    })
    expect(trustFor(project.path(".opencode-rig"), review.root).status).toBe("trusted")
    const verify = "python -m pytest tests -q"
    const event = await evaluate(project, `cd '${review.root}' && git status && ${verify}`, ["git status", verify])
    expect(event).toMatchObject({ effect: "ask", message: expect.stringContaining("directory change") })
  })

  it("allows verification that stays in the project for every resource", async () => {
    const project = Project.withCommit()
    const verify = "python -m pytest tests -q"
    const event = await evaluate(project, `git status && ${verify}`, ["git status", verify])
    expect(event.effect).toBe("allow")
  })

  it.each([
    { execution: "host", effect: "ask", expected: "ask" },
    { execution: "host", effect: "allow", expected: "ask" },
    { execution: "all-sandbox", effect: "allow", expected: "deny" },
  ])("requires consent after an omitted assignment before verification in $execution ($effect)", async (row) => {
    const harness = await createHarness(Project.withCommit(), { execution: row.execution, journal: false })
    const verification = "python -m pytest -q"
    const event = { action: "shell", resources: [verification], effect: row.effect }
    await harness.permissionHooks.get("evaluate")!(event, { command: `PATH=/x:$PATH; ${verification}` })
    expect(event.effect).toBe(row.expected)
  })
})

describe.each(["host", "all-sandbox"])("shell statement accounting in %s", (execution) => {
  it.each([
    { command: "FOO=1; git status --short", resources: ["git status --short"] },
    { command: "FOO=1\ncat README.md", resources: ["cat README.md"] },
    { command: "<README.md && git status", resources: ["git status"] },
    { command: "git status", resources: ["git status", "git status"] },
  ])("withholds approval when input and resources differ for %j", async ({ command, resources }) => {
    const project = Project.withCommit()
    project.write("README.md", "fixture\n")
    const event = await evaluate(project, command, resources, { execution })
    expect(event.effect).toBe(execution === "all-sandbox" ? "deny" : "ask")
  })

  it.each([
    { command: "git status", resources: ["git status"] },
    { command: "  git status  &&   git diff --stat    # summary\n\n", resources: ["git status", "git diff --stat"] },
    { command: "git status; git status", resources: ["git status", "git status"] },
    {
      command: "echo 'a;#b' | cat || git status &\ngit diff --stat",
      resources: ["git diff --stat", "echo 'a;#b'", "cat", "git status"],
    },
  ])("allows accounted inspection for %j", async ({ command, resources }) => {
    const event = await evaluate(Project.withCommit(), command, resources, { execution })
    expect(event.effect).toBe("allow")
  })
})

describe("host shell working directory", () => {
  it.each([
    { execution: "host", effect: "ask", expected: "ask" },
    { execution: "host", effect: "allow", expected: "ask" },
    { execution: "all-sandbox", effect: "allow", expected: "deny" },
  ])("requires proof for verification after a directory change in $execution ($effect)", async (row) => {
    const project = Project.withCommit()
    const review = reviewWorktree()
    const harness = await createHarness(project, { execution: row.execution, journal: false })
    const verification = "python -m pytest -q"
    const event = { action: "shell", resources: [verification], effect: row.effect, message: "Configured rule" }
    await harness.permissionHooks.get("evaluate")!(event, {
      command: `cd '${review.root}' && ${verification}`,
      workdir: project.root,
    })
    expect(event).toMatchObject({ effect: row.expected, message: expect.stringMatching(/directory change/i) })
  })

  it.each([
    { command: "cd .git && cat config", resource: "cat config", reason: "directory change" },
    { command: "cd /etc && cat hosts", resource: "cat hosts", reason: "directory change" },
    { command: "export CI=1 && git status", resource: "git status", reason: "declaration" },
    { command: "export CI=1 && git worktree prune", resource: "git worktree prune", reason: "declaration" },
  ])("withholds automatic allow when the host omits a $reason command ($resource)", async (row) => {
    const project = Project.withCommit()
    for (const execution of ["host", "all-sandbox"]) {
      const harness = await createHarness(project, { execution, journal: false })
      const event = { action: "shell", resources: [row.resource], effect: "ask", message: "Configured ask" }
      await harness.permissionHooks.get("evaluate")!(event, { command: row.command })
      expect(event).toMatchObject({
        effect: execution === "all-sandbox" ? "deny" : "ask",
        message: expect.stringContaining(row.reason),
      })
    }
  })

  it("keeps inspection quiet when context command names appear only as arguments", async () => {
    const project = Project.withCommit()
    const harness = await createHarness(project, { journal: false, execution: "all-sandbox" })
    const command = "echo 'cd export'"
    const event = { action: "shell", resources: [command], effect: "ask" }
    await harness.permissionHooks.get("evaluate")!(event, { command, workdir: project.root })
    expect(event.effect).toBe("allow")
  })

  it("keeps the ask when the full tool command exceeds the parser budget", async () => {
    const harness = await createHarness(Project.withCommit(), { journal: false })
    const resource = "git status"
    const event = { action: "shell", resources: [resource], effect: "ask", message: "Configured ask" }
    await harness.permissionHooks.get("evaluate")!(event, { command: `${" ".repeat(65_536)}${resource}` })
    expect(event).toMatchObject({ effect: "ask", message: expect.stringContaining("could not be parsed") })
  })

  it("preserves a configured deny when the input changes the shell directory", async () => {
    const harness = await createHarness(Project.withCommit(), { journal: false })
    const event = { action: "shell", resources: ["git status"], effect: "deny", message: "Configured deny" }
    await harness.permissionHooks.get("evaluate")!(event, { command: "cd src && git status" })
    expect(event).toMatchObject({ effect: "deny", message: "Configured deny" })
  })

  it("proves the default directory from a matching shell tool call without metadata", async () => {
    const project = Project.withCommit()
    const harness = await createHarness(project, { journal: false, execution: "all-sandbox" })
    const call = { sessionID: "session-1", agent: "build", messageID: "message-1", id: "call-shell" }
    for (const before of harness.toolHooks.get("execute.before") ?? []) {
      await before({ ...call, tool: "shell", input: { command: "git status --short" } })
    }
    const event = {
      sessionID: call.sessionID,
      agent: call.agent,
      action: "shell",
      resources: ["git status --short"],
      metadata: undefined,
      source: { type: "tool", messageID: call.messageID, id: call.id },
      effect: "ask",
    }
    await harness.permissionHooks.get("evaluate")!(event)
    expect(event.effect).toBe("allow")
    expect(project.exists(".opencode-rig/journal.jsonl")).toBe(false)
  })

  it.each([
    { execution: "host", guardrails: "off", command: "pytest ../outside", expected: "ask" },
    { execution: "host", guardrails: "off", command: ".venv/Scripts/python.exe -m pytest -q", expected: "ask" },
    { execution: "host", guardrails: "off", command: ".venv\\Scripts\\python.exe -m pytest -q", expected: "ask" },
    { execution: "fork-sandbox", command: "npm test", expected: "ask" },
    { execution: "all-sandbox", command: "make test", expected: "deny" },
  ])(
    "escalates a shipped verification allow without a matching call in $execution",
    async ({ execution, guardrails, command, expected }) => {
      const harness = await createHarness(Project.withCommit(), { execution, ...(guardrails ? { guardrails } : {}) })
      const event = {
        sessionID: "session-1",
        agent: "build",
        action: "shell",
        resources: ["git status --short", command],
        metadata: undefined,
        source: { type: "tool", messageID: "message-1", id: "no-such-call" },
        effect: "allow",
      }
      await harness.permissionHooks.get("evaluate")!(event)
      expect(event.effect).toBe(expected)
    },
  )

  /** Emit the host's shell tool lifecycle and return its corresponding permission event. */
  async function shellEvent(
    harness: Awaited<ReturnType<typeof createHarness>>,
    input: Record<string, unknown>,
    id = "call-shell",
  ) {
    const call = {
      sessionID: "session-1",
      agent: "build",
      messageID: "message-1",
      id,
      tool: "shell",
      input: { command: "git status --short", ...input },
    }
    for (const before of harness.toolHooks.get("execute.before") ?? []) await before(call)
    const event = {
      sessionID: call.sessionID,
      agent: call.agent,
      action: "shell",
      resources: [call.input.command],
      metadata: undefined,
      source: { type: "tool", messageID: call.messageID, id: call.id },
      effect: "ask",
    }
    return { call, event, evaluate: harness.permissionHooks.get("evaluate")! }
  }

  it.each([
    { label: "relative workdir", input: () => ({ workdir: "." }) },
    { label: "non-string workdir", input: () => ({ workdir: 7 }) },
    { label: "review worktree workdir", input: () => ({ workdir: reviewWorktree().root }) },
    { label: "outside cwd", input: () => ({ cwd: Project.withCommit().root }) },
    { label: "outside workdir", input: () => ({ workdir: Project.withCommit().root }) },
  ])("keeps the ask for an unproven shell input ($label)", async ({ input }) => {
    const project = Project.withCommit()
    const harness = await createHarness(project, { journal: false })
    const directory = input()
    // Inspection, verification and a designed Git write: none is allowed; a guardrail ask may replace the message.
    for (const command of ["git status --short", "python -m pytest tests -q", "git worktree prune"]) {
      const { event, evaluate } = await shellEvent(harness, { ...directory, command })
      await evaluate(event)
      expect(event.effect, command).toBe("ask")
    }
  })

  it("demotes a configured verification allow in a review worktree passed as workdir", async () => {
    const harness = await createHarness(Project.withCommit(), { journal: false, inspection: false })
    const { event, evaluate } = await shellEvent(harness, { command: "npm test", workdir: reviewWorktree().root })
    event.effect = "allow"
    await evaluate(event)
    expect(event.effect).toBe("ask")
  })

  it("allows when the shell input resolves to the project root, even through a link", async () => {
    const project = Project.withCommit()
    const harness = await createHarness(project, { journal: false })
    const holder = mkdtempSync(join(tmpdir(), "cwd-link-"))
    cleanup.push(holder)
    const alias = join(holder, "checkout")
    symlinkSync(project.root, alias, "junction")
    const { event, evaluate } = await shellEvent(harness, { workdir: alias, cwd: project.root })
    await evaluate(event)
    expect(event.effect).toBe("allow")
  })

  it("keeps an event unproven when the message or session differs from the tool call", async () => {
    const harness = await createHarness(Project.withCommit(), { journal: false, execution: "all-sandbox" })
    const { event, evaluate } = await shellEvent(harness, {})
    const anotherMessage = { ...event, source: { ...event.source, messageID: "another-message" } }
    const anotherSession = { ...event, sessionID: "another-session" }
    await evaluate(anotherMessage)
    await evaluate(anotherSession)
    expect(anotherMessage.effect).toBe("deny")
    expect(anotherSession.effect).toBe("deny")
  })

  it("forgets a finished call before evaluating any later event with those IDs", async () => {
    const harness = await createHarness(Project.withCommit(), { journal: false, execution: "all-sandbox" })
    const { call, event, evaluate } = await shellEvent(harness, {})
    await evaluate(event)
    expect(event.effect).toBe("allow")
    for (const after of harness.toolHooks.get("execute.after") ?? []) {
      await after({ ...call, status: "completed", result: { content: [] } })
    }
    await evaluate(event)
    expect(event.effect).toBe("deny")
  })

  it("evicts the oldest entry when shell calls never send a completion hook", async () => {
    const harness = await createHarness(Project.withCommit(), { journal: false, execution: "all-sandbox" })
    const first = await shellEvent(harness, {}, "oldest-call")
    for (let index = 0; index < 256; index += 1) await shellEvent(harness, {}, `pending-${index}`)
    const newest = await shellEvent(harness, {}, "newest-call")
    await first.evaluate(first.event)
    await newest.evaluate(newest.event)
    expect(first.event.effect).toBe("deny")
    expect(newest.event.effect).toBe("allow")
  })
})

describe("inspection across shell resources", () => {
  it("asks for read-only inspection after a directory change into a review worktree", async () => {
    const project = Project.withCommit()
    const review = reviewWorktree()
    const event = await evaluate(project, `cd '${review.root}' && git status && git diff --stat`, [
      "git status",
      "git diff --stat",
    ])
    expect(event).toMatchObject({ effect: "ask", message: expect.stringContaining("directory change") })
  })

  it("asks when an operand leaves the tree from the entered directory", async () => {
    const project = Project.withCommit()
    const review = reviewWorktree()
    const outside = mkdtempSync(join(tmpdir(), "outside-"))
    cleanup.push(outside)
    writeFileSync(join(outside, "secret.txt"), "TOKEN=secret\n")
    // A junction needs no privilege on Windows and is a directory symlink elsewhere.
    symlinkSync(outside, join(review.root, "linked"), "junction")
    const read = "cat linked/secret.txt"
    const event = await evaluate(project, `cd '${review.root}' && git status && ${read}`, ["git status", read])
    expect(event).toMatchObject({ effect: "ask", message: expect.stringContaining("directory change") })
  })

  it("denies the same escaping read under all-sandbox", async () => {
    const project = Project.withCommit()
    const review = reviewWorktree()
    const outside = mkdtempSync(join(tmpdir(), "outside-"))
    cleanup.push(outside)
    writeFileSync(join(outside, "secret.txt"), "TOKEN=secret\n")
    symlinkSync(outside, join(review.root, "linked"), "junction")
    const read = "cat linked/secret.txt"
    const event = await evaluate(project, `cd '${review.root}' && git status && ${read}`, ["git status", read], {
      execution: "all-sandbox",
    })
    expect(event.effect).toBe("deny")
  })
})
