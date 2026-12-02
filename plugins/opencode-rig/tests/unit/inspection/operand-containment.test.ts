/**
 * Read containment follows the paths the shell and the reader actually open.
 *
 * The inspection allow admits a read only when every operand the shell passes
 * resolves inside the effective directory. Operands are words of the grammar's
 * quote-aware word model, never whitespace-split text; an operand whose final
 * paths depend on filename or brace expansion, and a reader option that follows
 * symbolic links below its operands, cannot be proven and ask (deny under
 * all-sandbox).
 */
import { mkdirSync, symlinkSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { normalizeCommand } from "../../../src/blueprint.ts"
import { inspectionSequence } from "../../../src/inspection.ts"
import { Project, createHarness } from "../../helpers/harness.ts"

/** A project whose tree holds directory links (junctions on Windows) that lead outside it. */
function treeWithOutwardLinks(): Project {
  const project = Project.withCommit()
  const outside = new Project()
  outside.write("secret.txt", "TOKEN=secret\n")
  // A junction needs no privilege on Windows and is a directory symlink elsewhere.
  symlinkSync(outside.root, project.path("escape name"), "junction")
  symlinkSync(outside.root, project.path("linked"), "junction")
  mkdirSync(project.path("plain"), { recursive: true })
  writeFileSync(project.path("plain/file.txt"), "inside\n")
  return project
}

const ESCAPING_READS = [
  'cat "escape name/secret.txt"',
  "cat 'escape name'/secret.txt",
  "cat lin*/secret.txt",
  "cat ?inked/secret.txt",
  "cat {linked,plain}/secret.txt",
  "find -L . -type f",
  "find . -follow -type f",
  "grep -R TOKEN .",
  "grep -nR TOKEN .",
  "rg --follow TOKEN",
  "rg -L TOKEN",
  "ls -RL",
  "du -L .",
  "diff -r . plain",
  "pytest x=~/secret.txt",
  "cat plain/file.txt\rcat linked/secret.txt",
]

describe("operand containment in the inspection model", () => {
  it.each(ESCAPING_READS)("asks for a read that can leave the tree: %s", (command) => {
    const project = treeWithOutwardLinks()
    const verdict = inspectionSequence(command, project.root, "standard", () => true)
    expect(verdict.ok, command).toBe(false)
  })

  it.each([
    "cat plain/file.txt",
    'cat "plain/file.txt"',
    "grep -rn inside plain",
    "rg -n inside plain",
    "find . -name '*.txt'",
    'grep -n "two words" plain/file.txt',
    "ls -R plain",
  ])("keeps a contained literal read quiet: %s", (command) => {
    const project = treeWithOutwardLinks()
    expect(inspectionSequence(command, project.root, "standard", () => true)).toMatchObject({
      ok: true,
      kind: "inspection",
    })
  })
})

/** Evaluate a shell resource with a matching tool call rooted in the fixture. */
async function evaluate(project: Project, command: string, options: Record<string, unknown> = {}) {
  const harness = await createHarness(project, { journal: false, ...options })
  const hook = harness.permissionHooks.get("evaluate")
  if (!hook) throw new Error("no evaluate hook registered")
  const call = { sessionID: "test-session", messageID: "test-message", id: "test-shell" }
  for (const before of harness.toolHooks.get("execute.before") ?? []) {
    await before({ ...call, tool: "shell", input: { command, workdir: project.root } })
  }
  const event = {
    sessionID: call.sessionID,
    source: { type: "tool", messageID: call.messageID, id: call.id },
    action: "shell",
    resources: [command],
    effect: "ask",
    message: "Configured ask",
  }
  await hook(event)
  return event
}

describe("operand containment at the permission hook", () => {
  it.each(ESCAPING_READS)("never allows the read automatically: %s", async (command) => {
    // The configured ask stays, or a guardrail ask replaces it; neither runs the read.
    const event = await evaluate(treeWithOutwardLinks(), command)
    expect(event.effect).toBe("ask")
  })

  it.each(ESCAPING_READS)("denies the read under all-sandbox: %s", async (command) => {
    const event = await evaluate(treeWithOutwardLinks(), command, { execution: "all-sandbox" })
    expect(event.effect).toBe("deny")
  })
})

describe("reads of the Git directory", () => {
  /** A committed project with a contained link (junction on Windows) to its own Git directory. */
  function projectWithGitLink(): Project {
    const project = Project.withCommit()
    symlinkSync(project.path(".git"), project.path("meta"), "junction")
    return project
  }

  it.each([
    "head -n 5 .git/config",
    "head -n 5 .GIT/config",
    "head -n 5 meta/config",
    "grep -r url .",
    "grep -rn url",
    "rgrep url .",
    "rg --hidden url",
    "rg -uu url",
    "wc -l meta/config",
  ])("asks for a read that reaches the Git directory: %s", (command) => {
    const project = projectWithGitLink()
    expect(inspectionSequence(command, project.root, "standard", () => true).ok, command).toBe(false)
  })

  it.each(["grep -rn export src", "rg export", "rg -u export", "cat .gitignore", "git status --short"])(
    "keeps a read outside the Git directory quiet: %s",
    (command) => {
      const project = projectWithGitLink()
      project.write(".gitignore", "node_modules/\n")
      expect(inspectionSequence(command, project.root, "standard", () => true)).toMatchObject({ ok: true })
    },
  )
})

describe("command normalization", () => {
  it("checks a quoted multiline filename without changing the operand", ({ skip }) => {
    const project = new Project()
    const outside = new Project()
    const name = "sample \nname.txt"
    const target = outside.write("sample.txt", "fixture")
    try {
      symlinkSync(target, project.path(name), "file")
    } catch (error) {
      // Windows filenames exclude newlines and creating file links can require privileges.
      if (process.platform !== "win32") throw error
      skip()
    }
    expect(inspectionSequence(`cat '${name}'`, project.root, "standard", () => true)).toMatchObject({
      ok: false,
      reason: "operand outside the reviewed tree",
    })
  })

  it("refuses a bare carriage return, which the shell keeps inside one word", () => {
    expect(normalizeCommand("cat 'escape\rname'").safe).toBe(false)
    expect(normalizeCommand("cat plain/file.txt\rcat x").safe).toBe(false)
  })

  it.each(["cat file.txt\r\n", "cat 'file.txt\r\n'"])("asks for a carriage return in a shell word: %j", (command) => {
    const project = new Project()
    project.write("file.txt", "inside")
    expect(inspectionSequence(command, project.root, "standard", () => true).ok).toBe(false)
  })
})

describe("diff operand containment", () => {
  it.each([
    { comparison: "diff left right", target: "outside" },
    { comparison: "diff sample.txt left", target: "outside" },
    { comparison: "diff left right", target: "Git metadata" },
    { comparison: "diff sample.txt left", target: "Git metadata" },
    { comparison: "diff --to-file=left sample.txt", target: "outside" },
    { comparison: "diff linked-directory right", target: "Git metadata" },
    { comparison: "diff missing.txt sample.txt", target: "outside" },
  ])("asks for $comparison with an unproven path ($target fixture)", async ({ comparison, target }) => {
    const project = new Project()
    const outside = new Project()
    const destination = target === "outside" ? outside.root : project.path(".git")
    project.write(".git/sample.txt", "fixture")
    outside.write("sample.txt", "fixture")
    project.write("sample.txt", "inside")
    project.write("right/sample.txt", "inside")
    mkdirSync(project.path("left"))
    if (process.platform === "win32") {
      symlinkSync(destination, project.path("left/sample.txt"), "junction")
    } else {
      symlinkSync(join(destination, "sample.txt"), project.path("left/sample.txt"), "file")
    }
    symlinkSync(project.path("left"), project.path("linked-directory"), "junction")
    expect((await evaluate(project, comparison)).effect).toBe("ask")
  })

  it.each(["diff first.txt second.txt", "diff --to-file=first.txt second.txt"])(
    "keeps comparisons of contained files quiet: %s",
    async (comparison) => {
      const project = new Project()
      project.write("first.txt", "one")
      project.write("second.txt", "two")
      expect((await evaluate(project, comparison)).effect).toBe("allow")
    },
  )
})

describe.each(["host", "all-sandbox"] as const)("parsed read containment in %s mode", (execution) => {
  const deniedRead = execution === "all-sandbox" ? "deny" : "ask"

  it.each([
    "cat < linked/file.txt",
    "cat < .git/config",
    "grep -nefoo linked/file.txt",
    "grep -- -e linked/file.txt",
    "grep --regexp= linked/file.txt",
    "grep -f=patterns/file.txt",
    "rg -f=linked/file.txt",
    "cat linked/../file.txt",
    "cat hooks/../config",
    "cat file.txt\r\n",
    "cat < $?",
  ])("requires consent for an unproven read: %j", async (command) => {
    const project = new Project()
    const outside = new Project()
    outside.write("file.txt", "fixture")
    outside.write("child/file.txt", "fixture")
    project.write(".git/hooks/.keep", "")
    project.write(".git/config", "fixture")
    symlinkSync(outside.path("child"), project.path("linked"), "junction")
    symlinkSync(outside.path("child"), project.path("=patterns"), "junction")
    symlinkSync(project.path(".git/hooks"), project.path("hooks"), "junction")
    expect(inspectionSequence(command, project.root, "standard", () => true).ok, command).toBe(false)
    expect((await evaluate(project, command, { execution })).effect, command).toBe(deniedRead)
  })

  it.each([
    "jq -nf program.jq",
    "jq -nfprogram.jq",
    "jq --from-file=program.jq",
    "jq -L modules .",
    "jq --rawfile contents file.txt .",
    "jq --slurpfile contents file.json .",
    "jq --jsonargs . 1",
  ])("asks for an uninspected jq program or input source: %s", async (command) => {
    const project = new Project()
    expect(inspectionSequence(command, project.root, "standard", () => true).ok, command).toBe(false)
    expect((await evaluate(project, command, { execution })).effect, command).toBe(deniedRead)
  })

  it.each(["cat < 'src/file name.txt'", "grep -rn x src", "grep -efoo src/file.txt", "rg x", "cat .gitignore"])(
    "permits a proven read: %s",
    async (command) => {
      const project = new Project()
      project.write(".git/config", "fixture")
      project.write(".gitignore", "node_modules/\n")
      project.write("src/file name.txt", "fixture")
      project.write("src/file.txt", "fixture")
      expect((await evaluate(project, command, { execution })).effect, command).toBe("allow")
    },
  )
})
