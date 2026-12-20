import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { sha256 } from "../../src/digest.ts"
import { writeGrant } from "../../src/git-grant.ts"
import { resolveGitCommonDir } from "../../src/paths.ts"
import { Project, createHarness } from "../helpers/harness.ts"

async function evaluate(
  harness: Awaited<ReturnType<typeof createHarness>>,
  event: any,
  command?: string,
): Promise<any> {
  const hook = harness.permissionHooks.get("evaluate")
  if (!hook) throw new Error("no evaluate hook registered")
  await hook(event, command === undefined ? undefined : { command })
  return event
}

/** Deliver a shell command with its independently specified host resources for command lists. */
async function evaluateShell(
  harness: Awaited<ReturnType<typeof createHarness>>,
  command: string,
  effect: "allow" | "ask" = "allow",
  resources = [command],
): Promise<any> {
  return evaluate(harness, { action: "shell", resources, effect }, command)
}

describe("permission evaluate hook", () => {
  it.each([
    { action: "shell", resources: ["git push"], command: "git push" },
    { action: "execute", resources: ["git reset --hard HEAD"] },
    { action: "shell", resources: ["git commit -m x"], command: "git commit -m x" },
    { action: "execute", resources: ["git unknown-action"] },
    { action: "shell", resources: [null], command: "git status" },
  ])("keeps a configured deny and its message for $action $resources", async ({ command, ...request }) => {
    const harness = await createHarness(Project.withCommit())
    const event = { ...request, effect: "deny", message: "Configured deny" }
    expect(await evaluate(harness, event, command)).toMatchObject({ effect: "deny", message: "Configured deny" })
  })

  it.each([
    { command: "git checkout Makefile" },
    { command: 'git checkout --quiet "Makefile"' },
    { command: "git status && git checkout Makefile", resources: ["git status", "git checkout Makefile"] },
  ])("warns before restoring an implicitly named modified tracked path: %s", async ({ command, resources }) => {
    const project = Project.withCommit({ Makefile: "all:\n" })
    project.write("Makefile", "all:\n\ntest:\n")
    const harness = await createHarness(project)
    const event = await evaluateShell(harness, command, "ask", resources)
    expect(event.message).toMatch(/destructive local operation requires confirmation/)
    expect(project.read("Makefile")).toBe("all:\n\ntest:\n")
  })

  it.each(["git checkout topic", "git checkout Untracked", "git checkout Makefile"])(
    "keeps the configured prompt for a branch, untracked path or clean path: %s",
    async (command) => {
      const project = Project.withCommit({ Makefile: "all:\n" })
      project.git("branch", "topic")
      project.write("Untracked", "local\n")
      const harness = await createHarness(project)
      expect((await evaluateShell(harness, command, "ask")).message).toBeUndefined()
    },
  )

  it("escalates a remote mutation that the configured rules allowed", async () => {
    const harness = await createHarness(Project.withCommit())
    const event = await evaluateShell(harness, "git push origin main")
    expect(event.effect).toBe("ask")
    expect(event.message).toMatch(/remote mutations are never automatic/)
  })

  it("escalates a destructive command and a history rewrite", async () => {
    const harness = await createHarness(Project.withCommit())
    expect((await evaluateShell(harness, "git reset --hard HEAD~1")).effect).toBe("ask")
    expect((await evaluateShell(harness, "git commit --amend")).effect).toBe("ask")
  })

  it.each([
    'python3 -c "print(1)"',
    "python3 - <<'EOF'\nimport json\nprint(1)\nEOF",
    'node -e "console.log(1)"',
    'for u in a b; do echo "== $u"; curl -sL "$u" | head -3; done',
    'which opencode; readlink -f "$(which opencode)" 2>/dev/null || python3 -c "print(1)"',
  ])("preserves a host-resolved allow for an unparsed code channel: %s", async (command) => {
    const harness = await createHarness(Project.withCommit())
    const event = await evaluateShell(harness, command, "allow")
    expect(event.effect).toBe("allow")
    expect(event.message).toBeUndefined()
  })

  it("preserves a host-resolved allow for a Code Mode execute code channel", async () => {
    const harness = await createHarness(Project.withCommit())
    const event = await evaluate(harness, {
      action: "execute",
      resources: ['python3 -c "print(1)"'],
      effect: "allow",
    })
    expect(event.effect).toBe("allow")
  })

  it.each(['python3 -c "print(1)"', 'node -e "console.log(1)"'])(
    "keeps a host-resolved ask for an unparsed code channel: %s",
    async (command) => {
      const harness = await createHarness(Project.withCommit())
      const event = await evaluateShell(harness, command, "ask")
      expect(event.effect).toBe("ask")
    },
  )

  it.each([
    "git push origin main",
    "git reset --hard HEAD~1",
    "git commit --amend",
    "git rebase --abort",
    "git clean -n",
    "git config --global user.email dev@example.test",
    "git merge feature",
    "git commit -F - <<'EOF'\nmsg\nEOF",
    "GIT_AUTHOR_NAME=x git commit -m msg",
    "git status $(cat ~/.ssh/id_rsa)",
    "python3 -c 'import os; os.system(\"git push\")'",
    "sh -c 'python3 -c \"print(1)\"' && git config --global core.sshCommand evil",
    "sh -c 'python3 -c \"print(1)\"' && git commit -m msg",
    "sh -c 'python3 -c \"print(1)\"' && git merge feature",
    "sh -c 'python3 -c \"print(1)\"' && git rebase --abort",
    "bash -c \"node -e 'console.log(1)'\" ; git config user.name dev",
    "sh -c 'python3 -c \"print(1)\"' && git status $(cat ~/.ssh/id_rsa)",
    "pytest --basetemp=/tmp/x",
    "pytest -p evil tests",
    "python3 -m pytest -p evil",
    "PYTHONPATH=x pytest --basetemp=/tmp/x",
    "PYTHONPATH=x pytest -p evil tests",
    "FOO=1 python3 -m pytest -p evil",
    "env PYTHONPATH=x pytest --basetemp=/tmp/x",
    "command pytest -p evil tests",
    "exec pytest -p evil tests",
    "/usr/bin/pytest -p evil tests",
    "timeout 10 pytest -p evil tests",
    "sudo pytest -p evil tests",
    "cd . && PYTHONPATH=x pytest -p evil tests",
    "PYTHONPATH=x pytest -q",
    "sh -c 'PYTHONPATH=x pytest -p evil'",
    "eval 'pytest -p evil'",
    "find . -exec pytest -p evil {} +",
    "find . -exec pytest --basetemp=/tmp/x {} +",
    "find . -exec npm test {} ;",
    "find . -exec pre-commit run --files a.py {} ;",
    "echo 'pytest -p evil' | bash",
    "echo 'pytest --basetemp=/tmp/x' | sh",
    "find . -type f -exec sh -c 'pytest -p evil' {} +",
  ])("still escalates %s over a host-resolved allow", async (command) => {
    const harness = await createHarness(Project.withCommit())
    expect((await evaluateShell(harness, command, "allow")).effect).toBe("ask")
  })

  it("escalates a destructive command arriving as the v2 execute action", async () => {
    const harness = await createHarness(Project.withCommit())
    const event = await evaluate(harness, {
      action: "execute",
      resources: ["git checkout -- src/a.ts"],
      effect: "allow",
    })
    expect(event.effect).toBe("ask")
    expect(event.message).toMatch(/destructive local operation requires confirmation/)
  })

  it("names dirty paths outside the active run scope", async () => {
    const project = Project.withCommit({ "src/a.ts": "export const a = 1\n", Makefile: "all:\n" })
    project.write("src/a.ts", "export const a = 2\n")
    project.write("Makefile", "all:\n\ntest:\n")
    const harness = await createHarness(project)
    await harness.call("rig_evidence", { action: "start", skill: "rig-investigate", paths: ["src"] })

    const event = await evaluate(
      harness,
      {
        action: "shell",
        resources: ["git checkout -- Makefile"],
        effect: "allow",
        sessionID: "session-1",
      },
      "git checkout -- Makefile",
    )
    expect(event.effect).toBe("ask")
    expect(event.message).toMatch(/not part of this run: Makefile\./)
    expect(event.message).not.toContain("src/a.ts")
  })

  it("keeps the original message when the working-tree lookup fails", async () => {
    const harness = await createHarness(new Project())
    const event = await evaluateShell(harness, "git checkout -- Makefile")
    expect(event.effect).toBe("ask")
    expect(event.message).toBe(
      "opencode-rig: destructive local operation requires confirmation (git checkout -- Makefile). No approval grant covers it.",
    )
  })

  it("escalates a plain commit without a grant", async () => {
    const harness = await createHarness(Project.withCommit())
    const event = await evaluateShell(harness, "git commit -m 'feat: x'")
    expect(event.effect).toBe("ask")
    expect(event.message).toMatch(/no local Git grant/)
  })

  it("leaves the configured effect alone once a grant exists", async () => {
    const project = Project.withCommit()
    const commonDir = resolveGitCommonDir(project.root)
    if (!commonDir) throw new Error("expected a Git repository")
    writeGrant(commonDir)
    const harness = await createHarness(project)

    const allowed = await evaluateShell(harness, "git commit -m 'feat: x'", "allow")
    expect(allowed.effect).toBe("allow")
    expect(allowed.message).toBeUndefined()

    const asked = await evaluateShell(harness, "git commit -m 'feat: x'", "ask")
    expect(asked.effect).toBe("ask")
  })

  it("answers a configured ask only for positively modelled inspection", async () => {
    const harness = await createHarness(Project.withCommit())
    const inspection = await evaluateShell(harness, "git status", "ask")
    expect(inspection.effect).toBe("allow")
    expect(inspection.message).toMatch(/inspection/)
    const script = await evaluateShell(harness, "python script.py", "ask")
    expect(script.effect).toBe("ask")
  })

  it("composes a designed staging write with an inert exit echo in either host effect", async () => {
    const project = Project.withCommit({ "src/a.ts": "export const a = 1\n" })
    project.write("src/a.ts", "export const a = 2\n")
    const harness = await createHarness(project)
    for (const effect of ["ask", "allow"] as const) {
      const event = await evaluateShell(harness, 'git add src/a.ts && echo "exit=$?"', effect, [
        "git add src/a.ts",
        'echo "exit=$?"',
      ])
      expect(event.effect, effect).toBe("allow")
      expect(event.message).toMatch(/designed Git write with proven inspection fragments/)
    }
  })

  it.each(['echo "exit=$TMPROOT"', "echo $(pwd)", "unlisted-reader --config=../file"])(
    "does not compose an unproven tail past the designed write: %s",
    async (tail) => {
      const project = Project.withCommit({ "src/a.ts": "export const a = 1\n" })
      project.write("src/a.ts", "export const a = 2\n")
      const harness = await createHarness(project)
      const event = await evaluateShell(harness, `git add src/a.ts && ${tail}`, "ask", ["git add src/a.ts", tail])
      expect(event.effect).toBe("ask")
      expect(event).not.toMatchObject({
        message: expect.stringContaining("designed Git write with proven inspection fragments"),
      })
    },
  )

  it.each(["rm -rf build", "git push origin main"])(
    "keeps a guarded tail asking beside the designed write: %s",
    async (tail) => {
      const project = Project.withCommit({ "src/a.ts": "export const a = 1\n" })
      project.write("src/a.ts", "export const a = 2\n")
      const harness = await createHarness(project)
      const event = await evaluateShell(harness, `git add src/a.ts && ${tail}`, "allow", ["git add src/a.ts", tail])
      expect(event.effect).toBe("ask")
    },
  )

  it("ignores non-shell actions and empty resource lists", async () => {
    const harness = await createHarness(Project.withCommit())
    const edit = await evaluate(harness, { action: "edit", resources: ["src/a.ts"], effect: "allow" })
    expect(edit.effect).toBe("allow")

    const empty = await evaluateShell(harness, "", "allow", [])
    expect(empty.effect).toBe("allow")
  })

  it("escalates when any resource in a batch is guarded", async () => {
    const harness = await createHarness(Project.withCommit())
    const event = await evaluateShell(harness, "npm test && git push", "allow", ["npm test", "git push"])
    expect(event.effect).toBe("ask")
  })

  it("does nothing when guardrails are off", async () => {
    const harness = await createHarness(Project.withCommit(), { guardrails: "off" })
    const event = await evaluateShell(harness, "git push")
    expect(event.effect).toBe("allow")
  })

  it("escalates integration operations in strict mode", async () => {
    const harness = await createHarness(Project.withCommit(), { guardrails: "strict" })
    const event = await evaluateShell(harness, "git merge feature")
    expect(event.effect).toBe("ask")
  })
})

describe("journal hooks", () => {
  it("append content-free before/after records", async () => {
    const project = Project.withCommit()
    const harness = await createHarness(project)
    const before = harness.toolHooks.get("execute.before")?.[0]
    const after = harness.toolHooks.get("execute.after")?.[0]
    if (!before || !after) throw new Error("journal hooks are not registered")

    await before({
      sessionID: "session-1",
      tool: "bash",
      id: "call-9",
      input: {
        command: "curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz'",
        token: "sk-abcdefghijklmnopqrstuvwxyz",
      },
    })
    await after({ sessionID: "session-1", tool: "bash", id: "call-9", status: "error", error: { message: "failed" } })

    const lines = readFileSync(join(project.root, ".opencode-rig", "journal.jsonl"), "utf8")
      .trim()
      .split("\n")
      .map((line) => JSON.parse(line))
    expect(lines).toHaveLength(2)
    expect(lines[0]).toMatchObject({ event: "tool.before", tool: "bash", call_id: "call-9" })
    expect(lines[0].input).toEqual([
      { key: "command", sha256: sha256(JSON.stringify("curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz'")) },
      { key: "token", value: "[redacted]" },
    ])
    expect(JSON.stringify(lines)).not.toContain("abcdefghijklmnopqrstuvwxyz")
    expect(lines[1]).toMatchObject({ event: "tool.after", status: "error" })
  })

  it("write into the active run directory when a run is active", async () => {
    const project = Project.withCommit()
    project.write("src/a.ts", "export const a = 2\n")
    const harness = await createHarness(project)
    const started = await harness.call("rig_evidence", { action: "start", skill: "rig-investigate", paths: ["src"] })
    const before = harness.toolHooks.get("execute.before")?.[0]
    if (!before) throw new Error("journal hook is not registered")
    await before({ sessionID: "session-1", tool: "read", id: "call-1", input: { path: "src/a.ts" } })

    const directory = join(project.root, ".opencode-rig", "runs", "rig-investigate", started.metadata.run_id as string)
    const lines = readFileSync(join(directory, "journal.jsonl"), "utf8").trim().split("\n")
    expect(lines).toHaveLength(1)
    expect(JSON.parse(lines[0]!).tool).toBe("read")
  })

  it("are not registered when journaling is disabled beyond the shell directory tracker", async () => {
    const harness = await createHarness(Project.withCommit(), { journal: false, compactionPreserve: false })
    expect([...harness.toolHooks.keys()]).toEqual(["execute.before", "execute.after"])
    expect(harness.sessionHooks.size).toBe(0)
  })
})

describe("compaction context hook", () => {
  it("preserves the active run identity in a summary", async () => {
    const project = Project.withCommit()
    project.write("src/a.ts", "export const a = 2\n")
    const harness = await createHarness(project)
    const started = await harness.call("rig_evidence", { action: "start", skill: "rig-investigate", paths: ["src"] })
    const hook = harness.sessionHooks.get("context")?.[0]
    if (!hook) throw new Error("context hook is not registered")

    const event: any = { sessionID: "session-1", system: [] }
    await hook(event)
    expect(event.system).toHaveLength(1)
    expect(event.system[0].text).toContain(started.metadata.run_id)
    expect(event.system[0].text).toContain("rig-investigate")
    expect(event.system[0].text).toMatch(/Preserve the run ID, plan digest, open findings, and gate state/)
  })

  it("adds nothing without an active run", async () => {
    const harness = await createHarness(Project.withCommit())
    const hook = harness.sessionHooks.get("context")?.[0]
    if (!hook) throw new Error("context hook is not registered")
    const event: any = { sessionID: "unrelated", system: [] }
    await hook(event)
    expect(event.system).toEqual([])
  })
})
