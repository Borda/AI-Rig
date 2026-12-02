/** Permission scope and content-free journal contracts. */
import { execFileSync } from "node:child_process"
import { chmodSync, mkdirSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { trustFor, TRUST_WORDS, writeTrust } from "../../../src/trust.ts"
import { afterEach, describe, expect, it, vi } from "vitest"
import { sha256 } from "../../../src/digest.ts"
import * as grants from "../../../src/git-grant.ts"
import { DEFAULT_OPTIONS } from "../../../src/options.ts"
import * as pathsModule from "../../../src/paths.ts"
import { registerHooks } from "../../../src/register/hooks.ts"
import { createHarness, RESOURCES_DIR, Project, withHostShellCall } from "../../helpers/harness.ts"

afterEach(() => vi.restoreAllMocks())

async function permissionHook(
  overrides: Partial<typeof DEFAULT_OPTIONS> = {},
  sharedProject?: Project,
  sessionDirectory?: string,
) {
  const project = sharedProject ?? new Project()
  const paths = {
    projectRoot: project.root,
    artifactRoot: project.path("artifacts"),
    runsRoot: project.path("artifacts/runs"),
    statePath: project.path("artifacts/state.json"),
  }
  let callback: (event: any) => unknown = () => {}
  const toolHooks = new Map<string, Array<(event: any) => unknown>>()
  const ctx = {
    location: { directory: sessionDirectory ?? project.root },
    permission: {
      hook: async (_: string, hook: (event: any) => unknown) => {
        callback = hook
        return { dispose: async () => {} }
      },
    },
    tool: {
      hook: async (name: string, hook: (event: any) => unknown) => {
        toolHooks.set(name, [hook])
        return { dispose: async () => {} }
      },
    },
  }
  await registerHooks({
    ctx,
    paths,
    options: { ...DEFAULT_OPTIONS, journal: false, compactionPreserve: false, ...overrides },
    resourcesDir: RESOURCES_DIR,
  })
  return withHostShellCall((event) => callback(event), toolHooks)
}

describe("inspection allow", () => {
  it.each(["sed -n 1,20p src/a.ts", "grep -n x -A 40 src/a.ts", "git diff HEAD --stat", "uv run pytest tests -q"])(
    "allows positively modelled inspection: %s",
    async (command) => {
      const hook = await permissionHook()
      const event: any = { action: "shell", resources: [command], effect: "ask" }
      await hook(event, { command })
      expect(event.effect).toBe("allow")
      expect(event.message).toMatch(/inspection|verification/)
    },
  )

  it.each([
    "cat src/a.ts > out.txt",
    "sort -o out.txt src/a.ts",
    "git rm src/a.ts",
    "bash script.sh",
    "ls && ./evil",
    "./cat src/a.ts",
  ])("leaves a write or exec command to the rules: %s", async (command) => {
    const hook = await permissionHook()
    const event: any = { action: "shell", resources: [command], effect: "ask" }
    await hook(event, { command })
    expect(event.effect).toBe("ask")
  })

  it("never overrides a host deny", async () => {
    const hook = await permissionHook()
    const event: any = { action: "shell", resources: ["git diff HEAD --stat"], effect: "deny" }
    await hook(event, { command: "git diff HEAD --stat" })
    expect(event.effect).toBe("deny")
  })

  it("leaves inspection to the rules when the option is off", async () => {
    const hook = await permissionHook({ inspection: false })
    const event: any = { action: "shell", resources: ["git diff HEAD --stat"], effect: "ask" }
    await hook(event, { command: "git diff HEAD --stat" })
    expect(event.effect).toBe("ask")
  })

  it("asks when one resource in the event fails the positive model", async () => {
    const hook = await permissionHook()
    const event: any = { action: "shell", resources: ["cat src/a.ts", "cat src/a.ts > out.txt"], effect: "ask" }
    await hook(event, { command: "cat src/a.ts && cat src/a.ts > out.txt" })
    expect(event.effect).toBe("ask")
  })

  it("does not apply the inspection allow to execute events", async () => {
    const hook = await permissionHook()
    const event: any = { action: "execute", resources: ["git diff HEAD --stat"], effect: "ask" }
    await hook(event)
    expect(event.effect).toBe("ask")
  })
})

describe("designed Git writes", () => {
  const sha = "0123456789abcdef0123456789abcdef01234567"
  const reviewPath = join(tmpdir(), "opencode/review-worktree").replaceAll("\\", "/")
  const fetchForm =
    "git fetch --no-tags --no-write-fetch-head --no-auto-maintenance https://example.invalid/o/r.git refs/pull/563/head:refs/rig-review/pr-563-0123456789ab"

  it.each([
    fetchForm,
    `git worktree add --detach ${reviewPath} ${sha}`,
    `git worktree remove ${reviewPath}`,
    "git add src/a.ts",
  ])("allows %s", async (command) => {
    const hook = await permissionHook({}, Project.withCommit())
    const event: any = { action: "shell", resources: [command], effect: "ask" }
    await hook(event, { command })
    expect(event.effect).toBe("allow")
    expect(event.message).toMatch(/designed Git write/)
  })

  it.each(["git fetch origin", "git worktree remove /tmp/elsewhere", "git add -A", "git add src/a.ts && rm -rf src"])(
    "leaves %s to the rules",
    async (command) => {
      const hook = await permissionHook()
      const event: any = { action: "shell", resources: [command], effect: "ask" }
      await hook(event, { command })
      expect(event.effect).toBe("ask")
    },
  )

  it("never overrides a host deny", async () => {
    const hook = await permissionHook()
    const event: any = { action: "shell", resources: ["git add src/a.ts"], effect: "deny" }
    await hook(event, { command: "git add src/a.ts" })
    expect(event.effect).toBe("deny")
  })

  it("is disabled by designedWrites: false", async () => {
    const hook = await permissionHook({ designedWrites: false })
    const event: any = { action: "shell", resources: ["git add src/a.ts"], effect: "ask" }
    await hook(event, { command: "git add src/a.ts" })
    expect(event.effect).toBe("ask")
  })
})

describe("all-sandbox execution mode", () => {
  describe.each(["shell", "execute"])("%s events", (action) => {
    it.each([
      { scenario: "default settings", options: {}, command: "python -m pytest tests -q" },
      { scenario: "inspection off", options: { inspection: false }, command: "npm test" },
      { scenario: "guardrails off", options: { guardrails: "off" as const }, command: "make lint" },
      {
        scenario: "read and verification batch",
        options: {},
        command: "git status && uv run pytest",
        resources: ["git status", "uv run pytest"],
      },
      { scenario: "compound verification resource", options: {}, command: "git status && npm test" },
      { scenario: "unmodeled command", options: {}, command: "node scripts/check.mjs" },
      { scenario: "malformed resources", options: {}, command: "git status", resources: [null] },
      { scenario: "missing resources", options: {}, command: "git status", resources: undefined },
      { scenario: "sparse resources", options: {}, command: "git status", resources: Array<string>(1) },
      { scenario: "empty resources", options: {}, command: "git status", resources: [] },
    ])("denies host execution for $scenario", async (row) => {
      const { options, command } = row
      const hook = await permissionHook({ execution: "all-sandbox", ...options })
      const resources = "resources" in row ? row.resources : [command]
      const event = { action, resources, effect: "allow", message: "Configured allow" }
      await hook(event, { command })
      expect(event).toMatchObject({
        effect: "deny",
        message: expect.stringContaining("all-sandbox requires rig_sandbox"),
      })
    })
  })

  it("denies verification even when the configured rule would ask", async () => {
    const hook = await permissionHook({ execution: "all-sandbox" })
    const event = { action: "shell", resources: ["python -m pytest"], effect: "ask" }
    await hook(event, { command: "python -m pytest" })
    expect(event.effect).toBe("deny")
  })

  it.each(["git status", "npm test"])("preserves the configured deny and message for %s", async (command) => {
    const hook = await permissionHook({ execution: "all-sandbox" })
    const event = { action: "shell", resources: [command], effect: "deny", message: "Configured deny" }
    await hook(event, { command })
    expect(event).toMatchObject({ effect: "deny", message: "Configured deny" })
  })

  it.each([
    {
      scenario: "designed writes off",
      options: { designedWrites: false },
      command: "git add src/a.ts",
      resources: ["git add src/a.ts"],
    },
    {
      scenario: "verification alongside a designed write",
      options: {},
      command: "git add src/a.ts && npm test",
      resources: ["git add src/a.ts", "npm test"],
    },
  ])("denies host execution with $scenario", async ({ options, command, resources }) => {
    const hook = await permissionHook({ execution: "all-sandbox", ...options }, Project.withCommit())
    const event = { action: "shell", resources, effect: "allow" }
    await hook(event, { command })
    expect(event.effect).toBe("deny")
  })

  it("preserves shell inspection and designed writes and denies Code Mode without a shell call", async () => {
    const project = Project.withCommit()
    const hook = await permissionHook({ execution: "all-sandbox" }, project)
    const inspection = { action: "shell", resources: ["git status --porcelain"], effect: "ask" }
    await hook(inspection, { command: "git status --porcelain" })
    expect(inspection.effect).toBe("allow")
    const write = { action: "shell", resources: ["git add src/a.ts"], effect: "ask" }
    await hook(write, { command: "git add src/a.ts" })
    expect(write).toMatchObject({ effect: "allow", message: expect.stringContaining("designed Git write") })
    const codeMode = { ...inspection, action: "execute", effect: "ask", message: "Configured ask" }
    await hook(codeMode)
    expect(codeMode).toMatchObject({ effect: "deny", message: expect.stringContaining("all-sandbox") })
  })

  it("uses the plugin location when workdir is omitted", async () => {
    const project = Project.withCommit()
    const hook = await permissionHook({ execution: "all-sandbox" }, project, project.path("src"))
    const event = { action: "shell", resources: ["git status --porcelain"], effect: "ask" }
    await hook(event, { command: "git status --porcelain" })
    expect(event.effect).toBe("deny")
  })
})

describe("verification trust", () => {
  function reviewRepo(): { root: string; commit: string } {
    mkdirSync(join(tmpdir(), "opencode"), { recursive: true })
    const root = mkdtempSync(join(tmpdir(), "opencode/review-"))
    const run = (...args: string[]) => execFileSync("git", args, { cwd: root, encoding: "utf8", stdio: "ignore" })
    run("init", "-q")
    run("config", "user.email", "rig@example.com")
    run("config", "user.name", "Rig Test")
    run("config", "commit.gpgsign", "false")
    writeFileSync(join(root, "probe.txt"), "third-party code\n")
    run("add", "-A")
    run("commit", "-qm", "third-party")
    return { root, commit: execFileSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).trim() }
  }

  async function ask(command: string, project: Project, resources = [command]) {
    const hook = await permissionHook({}, project)
    const event: any = { action: "shell", resources, effect: "ask" }
    await hook(event, { command })
    return event
  }

  it("asks for inspection and verification after entering a fetched worktree", async () => {
    const project = Project.withCommit()
    const review = reviewRepo()
    try {
      expect((await ask(`cd '${review.root}' && git diff --stat`, project, ["git diff --stat"])).effect).toBe("ask")
      const verify = "python -m pytest tests -q"
      expect((await ask(`cd '${review.root}' && ${verify}`, project, [verify])).effect).toBe("ask")
      expect((await ask("cat ../../etc/passwd", project)).effect).toBe("ask")
      expect((await ask("cd /etc && cat hosts", project, ["cat hosts"])).effect).toBe("ask")
    } finally {
      rmSync(review.root, { recursive: true, force: true })
    }
  })

  it("requires shell directory proof even with a matching per-commit trust record", async () => {
    const project = Project.withCommit()
    const review = reviewRepo()
    try {
      writeTrust(project.path("artifacts"), {
        commit: review.commit,
        worktree: review.root,
        ref: "refs/rig-review/pr-563-0123456789ab",
        words: TRUST_WORDS,
      })
      expect(trustFor(project.path("artifacts"), review.root).status).toBe("trusted")
      const verify = "python -m pytest tests -q"
      const event = await ask(`cd '${review.root}' && ${verify}`, project, [verify])
      expect(event).toMatchObject({ effect: "ask", message: expect.stringContaining("directory change") })
    } finally {
      rmSync(review.root, { recursive: true, force: true })
    }
  })

  it("asks again after the worktree commit changes", async () => {
    const project = Project.withCommit()
    const review = reviewRepo()
    try {
      writeTrust(project.path("artifacts"), {
        commit: review.commit,
        worktree: review.root,
        ref: "refs/rig-review/pr-563-0123456789ab",
        words: TRUST_WORDS,
      })
      writeFileSync(join(review.root, "next.txt"), "next\n")
      execFileSync("git", ["add", "-A"], { cwd: review.root, stdio: "ignore" })
      execFileSync("git", ["commit", "-qm", "next"], { cwd: review.root, stdio: "ignore" })
      expect(trustFor(project.path("artifacts"), review.root).status).not.toBe("trusted")
      const verify = "python -m pytest tests -q"
      expect((await ask(`cd '${review.root}' && ${verify}`, project, [verify])).effect).toBe("ask")
    } finally {
      rmSync(review.root, { recursive: true, force: true })
    }
  })

  it("allows verification in the project root without a record", async () => {
    const project = Project.withCommit()
    const verify = "python -m pytest tests -q"
    expect((await ask(verify, project)).effect).toBe("allow")
    expect((await ask(`cd '${project.root}' && ${verify}`, project, [verify])).effect).toBe("ask")
  })

  it("asks for verification after entering a project subdirectory", async () => {
    const project = Project.withCommit()
    mkdirSync(project.path("packages/api"), { recursive: true })
    const verify = "python -m pytest -q"
    expect((await ask(`cd '${project.path("packages/api")}' && ${verify}`, project, [verify])).effect).toBe("ask")
  })

  it("refuses a verification hidden behind a proven compound prefix", async () => {
    const project = Project.withCommit()
    const review = reviewRepo()
    try {
      const verify = "python -m pytest tests -q"
      expect((await ask(`echo ok && cd '${review.root}' && ${verify}`, project, ["echo ok", verify])).effect).toBe(
        "ask",
      )
      expect((await ask(`cd '${review.root}' && ${verify} && cd '${project.root}'`, project, [verify])).effect).toBe(
        "ask",
      )
    } finally {
      rmSync(review.root, { recursive: true, force: true })
    }
  })

  it.each(["|", "||", ";"])("keeps verification behind an ambiguous cd at ask for %s", async (operator) => {
    const project = Project.withCommit()
    const review = reviewRepo()
    try {
      const event = await ask(`cd '${review.root}' && echo ok ${operator} cd '${project.root}' && pytest -q`, project, [
        "echo ok",
        "pytest -q",
      ])
      expect(event.effect).toBe("ask")
    } finally {
      rmSync(review.root, { recursive: true, force: true })
    }
  })
})

describe("shipped command blocks", () => {
  it("allows an exact shipped command and a compound of shipped fragments", async () => {
    const hook = await permissionHook()
    const single: any = { action: "shell", resources: ["test -f package.json"], effect: "ask" }
    await hook(single, { command: "test -f package.json" })
    expect(single.effect).toBe("allow")
    expect(single.message).toMatch(/shipped command block/)

    const compound: any = {
      action: "shell",
      resources: ["git status --porcelain", "git diff --stat"],
      effect: "ask",
    }
    await hook(compound, { command: "git status --porcelain && git diff --stat" })
    expect(compound.effect).toBe("allow")
  })

  it("asks when a fragment is not shipped or the option is off", async () => {
    const hook = await permissionHook()
    const compound: any = { action: "shell", resources: ["git status --porcelain", "git push"], effect: "ask" }
    await hook(compound, { command: "git status --porcelain && git push" })
    expect(compound.effect).toBe("ask")

    const off = await permissionHook({ blueprint: false })
    const command: any = { action: "shell", resources: ["test -f package.json"], effect: "ask" }
    await off(command, { command: "test -f package.json" })
    expect(command.effect).toBe("ask")
  })

  it("never overrides a host deny", async () => {
    const hook = await permissionHook()
    const event: any = { action: "shell", resources: ["test -f package.json"], effect: "deny" }
    await hook(event, { command: "test -f package.json" })
    expect(event.effect).toBe("deny")
  })

  it("does not let a non-inspection shipped block bypass all-sandbox", async () => {
    const hook = await permissionHook({ execution: "all-sandbox" })
    const event: any = { action: "shell", resources: ["test -f package.json"], effect: "ask" }
    await hook(event, { command: "test -f package.json" })
    expect(event.effect).toBe("deny")
  })

  it("refuses non-ASCII whitespace and heredoc bodies", async () => {
    const hook = await permissionHook()
    const command = "git diff\u000b#; echo INJECTED"
    const injected: any = { action: "shell", resources: [command], effect: "ask" }
    await hook(injected, { command })
    expect(injected.effect).toBe("ask")
    const heredoc: any = { action: "shell", resources: ["cat <<\\EOF\nrm -rf x\nEOF\n"], effect: "ask" }
    await hook(heredoc, { command: "cat <<\\EOF\nrm -rf x\nEOF\n" })
    expect(heredoc.effect).toBe("ask")
  })
})

describe("grant evaluation", () => {
  it("asks for a Code Mode commit even when the same commit has a shell grant", async () => {
    const hook = await permissionHook()
    vi.spyOn(pathsModule, "resolveGitCommonDir").mockReturnValue("unused")
    const grant = vi.spyOn(grants, "readGrant").mockReturnValue({ status: "granted" })
    const command = "git commit -m update"

    const codeMode = { action: "execute", resources: [command], effect: "allow" }
    await hook(codeMode)
    expect(codeMode.effect).toBe("ask")
    expect(grant).not.toHaveBeenCalled()

    const shell = { action: "shell", resources: [command], effect: "allow" }
    await hook(shell, { command })
    expect(shell.effect).toBe("allow")
    expect(grant).toHaveBeenCalledOnce()
  })

  it("withholds this project's grant when the host omits a directory change", async () => {
    const hook = await permissionHook()
    const other = new Project()
    vi.spyOn(pathsModule, "resolveGitCommonDir").mockReturnValue("unused")
    const grant = vi.spyOn(grants, "readGrant").mockReturnValue({ status: "granted" })
    const commit = "git commit -m probe"
    const event = { action: "shell", resources: [commit], effect: "allow" }
    await hook(event, { command: `cd '${other.root}' && ${commit}` })
    expect(event.effect).toBe("ask")
    expect(grant).not.toHaveBeenCalled()
  })

  it("requires explicit shell input when the harness supplies the tool lifecycle", async () => {
    const hook = await permissionHook()
    const event = { action: "shell", resources: ["git status"], effect: "ask" }
    await expect(hook(event)).rejects.toThrow("explicit shell input")
  })

  it.each(["npm test", "git status", "git push origin main"])("does not resolve a grant for %s", async (command) => {
    const hook = await permissionHook()
    const lookup = vi.spyOn(pathsModule, "resolveGitCommonDir").mockImplementation(() => {
      throw new Error("Git lookup must not run")
    })
    const event: any = { action: "shell", resources: [command], effect: "allow" }
    await hook(event, { command })
    expect(lookup).not.toHaveBeenCalled()
    expect(event.effect).toBe(command.startsWith("git push") ? "ask" : "allow")
  })

  it.each([null, {}, ["git commit -m x", 17], [null]])("asks on malformed shell resources: %j", async (resources) => {
    const hook = await permissionHook()
    const event: any = { action: "execute", resources, effect: "allow" }
    await expect(Promise.resolve().then(() => hook(event))).resolves.toBeUndefined()
    expect(event.effect).toBe("ask")
    expect(event.message).toMatch(/resources/)
  })

  it("fails closed if the grant reader throws", async () => {
    const hook = await permissionHook()
    vi.spyOn(pathsModule, "resolveGitCommonDir").mockReturnValue("unused")
    vi.spyOn(grants, "readGrant").mockImplementation(() => {
      throw new Error("EACCES")
    })
    const event: any = { action: "shell", resources: ["git commit -m x"], effect: "allow" }
    await hook(event, { command: "git commit -m x" })
    expect(event.effect).toBe("ask")
    expect(event.message).toMatch(/grant/)
  })

  it.each([
    ["cd ../other-repo && git commit -m x"],
    ["pushd ../other-repo; git commit -m x"],
    ["c\\d ../other-repo && git commit -m x"],
    ["chdir ../other-repo && git commit -m x"],
    ["CD ../other-repo && git commit -m x"],
    ["Set-Location ../other-repo; git commit -m x"],
    ["sl ../other-repo; git commit -m x"],
    ["git -C ../other-repo commit -m x"],
    ["git --git-dir=../other-repo/.git commit -m x"],
    ["cd ../other-repo", "git commit -m x"],
    ["sudo -D ../other-repo git commit -m x"],
    ["sudo -D../other-repo git commit -m x"],
    ["sudo --chdir ../other-repo git commit -m x"],
    ["sudo --chdir=../other-repo git commit -m x"],
    ["sudo -R ../other-root git commit -m x"],
    ["sudo -R../other-root git commit -m x"],
    ["sudo --chroot ../other-root git commit -m x"],
    ["sudo --chroot=../other-root git commit -m x"],
    ["env -C ../other-repo git commit -m x"],
    ["env -C../other-repo git commit -m x"],
    ["env --chdir ../other-repo git commit -m x"],
    ["env --chdir=../other-repo git commit -m x"],
  ])("never uses this repository's grant across a directory change: %j", async (...[command, tail]) => {
    const hook = await permissionHook()
    vi.spyOn(pathsModule, "resolveGitCommonDir").mockReturnValue("unused")
    const grant = vi.spyOn(grants, "readGrant").mockReturnValue({ status: "granted" })
    const resources = tail === undefined ? [command] : [command, tail]
    const event: any = { action: "shell", resources, effect: "allow" }
    await hook(event, { command: tail === undefined ? command! : `${command}\n${tail}` })
    expect(event.effect).toBe("ask")
    expect(grant).not.toHaveBeenCalled()
  })

  it.each(["grep -C 3 needle source.txt", "echo sl"])("keeps this project's grant beside %s", async (command) => {
    const hook = await permissionHook()
    vi.spyOn(pathsModule, "resolveGitCommonDir").mockReturnValue("unused")
    const grant = vi.spyOn(grants, "readGrant").mockReturnValue({ status: "granted" })
    const event: any = { action: "shell", resources: [command, "git commit -m x"], effect: "allow" }
    await hook(event, { command: `${command} && git commit -m x` })
    expect(event.effect).toBe("allow")
    expect(grant).toHaveBeenCalledOnce()
  })
})

describe("tool journal", () => {
  it.each(["password", "apiKey", "access_token", "clientSecret"])(
    "removes the value and digest for %s",
    async (key) => {
      const project = new Project()
      const harness = await createHarness(project)
      const before = harness.toolHooks.get("execute.before")![0]!
      await before({ sessionID: "session-1", tool: "write", id: "sensitive", input: { [key]: "1234", count: 5 } })
      const entry = JSON.parse(project.read(".opencode-rig/journal.jsonl"))
      expect(entry.input).toEqual([
        { key, value: "[redacted]" },
        { key: "count", sha256: sha256("5") },
      ])
      expect(JSON.stringify(entry)).not.toContain(sha256(JSON.stringify("1234")))
    },
  )

  it.each([{ input: "private" }, { input: ["private", 3] }, { input: null }, { input: 7 }])(
    "hashes a non-object input as one value: $input",
    async ({ input }) => {
      const project = new Project()
      const harness = await createHarness(project)
      await harness.toolHooks.get("execute.before")![0]!({ sessionID: "session-1", tool: "write", id: "shape", input })
      expect(JSON.parse(project.read(".opencode-rig/journal.jsonl")).input).toEqual({
        sha256: sha256(JSON.stringify(input)),
      })
    },
  )

  it("records at most fifty object keys", async () => {
    const project = new Project()
    const harness = await createHarness(project)
    const input = Object.fromEntries(Array.from({ length: 51 }, (_, index) => [`field${index}`, index]))
    await harness.toolHooks.get("execute.before")![0]!({ sessionID: "session-1", tool: "write", id: "bounded", input })
    const entry = JSON.parse(project.read(".opencode-rig/journal.jsonl"))
    expect(entry.input).toHaveLength(50)
    expect(entry.input.at(-1)).toEqual({ key: "field49", sha256: sha256("49") })
    expect(JSON.stringify(entry)).not.toContain("field50")
  })

  it.each(["write", "edit"])("records %s argument digests without retaining file contents", async (tool) => {
    const project = new Project()
    const harness = await createHarness(project)
    const content = "private customer text that does not resemble a credential"
    const before = harness.toolHooks.get("execute.before")![0]!
    const after = harness.toolHooks.get("execute.after")![0]!
    const journal = project.path(".opencode-rig/journal.jsonl")
    await before({ sessionID: "session-1", tool, id: "write-1", input: { path: "private.txt", content } })
    const first = readFileSync(journal, "utf8")
    expect(first).not.toContain(content)
    expect(first).not.toContain("private.txt")
    expect(JSON.parse(first).input).toEqual([
      { key: "path", sha256: sha256(JSON.stringify("private.txt")) },
      { key: "content", sha256: sha256(JSON.stringify(content)) },
    ])
    if (process.platform !== "win32") expect(statSync(journal).mode & 0o777).toBe(0o600)
    chmodSync(journal, 0o644)
    await after({ sessionID: "session-1", tool, id: "write-1", status: "error", error: { message: content } })
    expect(readFileSync(journal, "utf8").startsWith(first)).toBe(true)
    expect(readFileSync(journal, "utf8")).not.toContain(content)
    if (process.platform !== "win32") expect(statSync(journal).mode & 0o777).toBe(0o600)
  })
})
