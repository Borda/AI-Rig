/**
 * Global instruction sources: one exported list drives setup and the package check, every listed reference is
 * committed with content, and the rules copied into other shipped files cannot drift from their source.
 */
import { spawnSync } from "node:child_process"
import { existsSync, readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { pathToFileURL } from "node:url"
import { describe, expect, it } from "vitest"
import { PACKAGE_ROOT, Project, RESOURCES_DIR } from "../helpers/harness.ts"
import { affirmedSentence, ruleSentence } from "../helpers/instructions.ts"

const CLI = join(PACKAGE_ROOT, "bin", "opencode-rig.mjs")
// A computed specifier keeps the untyped `.mjs` CLI out of the type check; the cast states its one export.
const { GLOBAL_INSTRUCTION_FILES } = (await import(pathToFileURL(CLI).href)) as {
  GLOBAL_INSTRUCTION_FILES: readonly string[]
}
const REFERENCES = "src/resources/references"
const TRAILER_PREFIX = "Co-authored-by: OpenCode"

/** Read a package file with line endings normalized, so a CRLF checkout compares like an LF one. */
function read(relative: string): string {
  return readFileSync(join(PACKAGE_ROOT, relative), "utf8").replace(/\r\n/g, "\n")
}

/** Run Git in `cwd` without inherited repository redirects, so the package's own checkout answers. */
function git(cwd: string, args: string[]): { status: number | null; stdout: string } {
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.toUpperCase().startsWith("GIT_")))
  const result = spawnSync("git", args, { cwd, encoding: "utf8", env })
  return { status: result.status, stdout: result.stdout ?? "" }
}

/** True when the suite runs from a Git checkout that tracks this package, not from an unpacked tarball. */
const IN_CHECKOUT = git(PACKAGE_ROOT, ["ls-files", "--error-unmatch", "--", "package.json"]).status === 0

/**
 * List every reference whose Git index entry is missing or holds no content.
 *
 * An untracked file is absent from the index, and an intent-to-add entry (`git add -N`) holds the empty blob, so a
 * plain commit of the CLI would ship a block whose reference is missing from the committed tree.
 */
function uncommittedReferences(root: string, files: readonly string[]): string[] {
  // Name each file from the repository root, so the suggested command runs from there.
  const prefix = git(root, ["rev-parse", "--show-prefix"]).stdout.trim()
  const problems: string[] = []
  for (const file of files) {
    const path = `${prefix}${file}`
    if (git(root, ["ls-files", "--error-unmatch", "--", file]).status !== 0) {
      problems.push(`${path}: not tracked by Git; stage it with its content (git add ${path}) beside the CLI change`)
      continue
    }
    const blob = git(root, ["cat-file", "blob", `:./${file}`])
    if (blob.status !== 0 || blob.stdout.trim() === "") {
      problems.push(`${path}: the Git index holds no content (intent-to-add or empty); stage it with git add ${path}`)
    }
  }
  return problems
}

/** The one trailer the commit rules require, read from its inline code span. */
function ruleTrailer(rules: string): string {
  const spans = [...rules.matchAll(/`(Co-authored-by: [^`]+)`/g)].map((match) => match[1] ?? "")
  expect(spans, "trailer code spans in the commit rules").toHaveLength(1)
  return spans[0] ?? ""
}

/** Problems that keep the handoff's message template from ending with exactly the rule's trailer. */
function templateTrailerProblems(handoff: string, trailer: string): string[] {
  const template = /```text\n([\s\S]*?)\n```/.exec(handoff)?.[1]
  if (template === undefined) return ["the handoff has no text message template"]
  const lines = template.split("\n")
  const problems: string[] = []
  const trailers = lines.filter((line) => line.startsWith(TRAILER_PREFIX))
  if (trailers.length !== 1) problems.push(`the template carries ${trailers.length} OpenCode trailers, expected 1`)
  const last = lines.length - 1
  if (lines[last] !== trailer) problems.push(`the template ends with ${JSON.stringify(lines[last])}, not the trailer`)
  if (lines[last - 1] !== "") problems.push("the template trailer does not follow a blank line")
  return problems
}

/** The commit-rule bullets the handoff does not carry as complete, identical lines. */
function missingRuleBullets(rules: string, handoff: string): string[] {
  const handoffLines = new Set(handoff.split("\n"))
  return rules
    .split("\n")
    .filter((line) => line.startsWith("- "))
    .filter((bullet) => !handoffLines.has(bullet))
}

/** The numbered workflow step of a skill whose bold label opens with `label`. */
function workflowStep(skill: string, label: string): string | undefined {
  return read(`src/resources/skills/${skill}/SKILL.md`)
    .split("\n")
    .find((line) => /^\d+\. /.test(line) && line.includes(`**${label}`))
}

describe("global instruction references", () => {
  it("exports one list of package-relative reference files that all exist", () => {
    expect(GLOBAL_INSTRUCTION_FILES.length).toBeGreaterThan(0)
    for (const file of GLOBAL_INSTRUCTION_FILES) {
      expect(file).toMatch(new RegExp(`^${REFERENCES}/[a-z-]+\\.md$`))
      expect(existsSync(join(PACKAGE_ROOT, file)), file).toBe(true)
    }
  })

  it("drives the package check from that list instead of restating its entries", () => {
    const source = read("scripts/pack_check.mjs")
    expect(source).toContain('import { GLOBAL_INSTRUCTION_FILES } from "../bin/opencode-rig.mjs"')
    expect(source).toContain("...GLOBAL_INSTRUCTION_FILES,")
    for (const file of GLOBAL_INSTRUCTION_FILES) expect(source).not.toContain(file.slice(REFERENCES.length + 1))
  })

  it.runIf(IN_CHECKOUT)("commits every listed reference with content in the Git index", () => {
    expect(uncommittedReferences(PACKAGE_ROOT, GLOBAL_INSTRUCTION_FILES)).toEqual([])
  })

  it("reports an untracked or intent-to-add reference and accepts a committed one", () => {
    const project = Project.withCommit({ "refs/committed.md": "# Committed\n" })
    project.write("refs/intent.md", "# Intent to add\n")
    project.write("refs/untracked.md", "# Untracked\n")
    project.git("add", "-N", "refs/intent.md")

    const problems = uncommittedReferences(project.root, ["refs/committed.md", "refs/intent.md", "refs/untracked.md"])
    expect(problems).toHaveLength(2)
    expect(problems[0]).toMatch(/^refs\/intent\.md: the Git index holds no content .*git add refs\/intent\.md$/)
    expect(problems[1]).toMatch(/^refs\/untracked\.md: not tracked by Git; .*git add refs\/untracked\.md/)
  })
})

describe("commit rule copies", () => {
  const rules = read(`${REFERENCES}/commit-rules.md`)
  const handoff = read(`${REFERENCES}/commit-handoff.md`)

  it("ends the handoff message template with exactly the commit rule's trailer", () => {
    expect(templateTrailerProblems(handoff, ruleTrailer(rules))).toEqual([])
  })

  it("rejects a template whose trailer drifted from the rule or repeats", () => {
    const trailer = ruleTrailer(rules)
    const drifted = handoff.replace(
      `\n${trailer}\n\`\`\``,
      `\n${TRAILER_PREFIX} <old@users.noreply.github.com>\n\`\`\``,
    )
    expect(drifted).not.toBe(handoff)
    expect(templateTrailerProblems(drifted, trailer)).toContain(
      `the template ends with ${JSON.stringify(`${TRAILER_PREFIX} <old@users.noreply.github.com>`)}, not the trailer`,
    )
    const repeated = handoff.replace(`\n${trailer}\n\`\`\``, `\n${trailer}\n${trailer}\n\`\`\``)
    expect(templateTrailerProblems(repeated, trailer)).toContain("the template carries 2 OpenCode trailers, expected 1")
  })

  it("carries every commit rule in the workflow handoff as a complete line", () => {
    expect(rules.split("\n").filter((line) => line.startsWith("- ")).length).toBeGreaterThan(0)
    expect(missingRuleBullets(rules, handoff)).toEqual([])
  })

  it("rejects a handoff whose rule line gained or lost words", () => {
    const bullet = rules.split("\n").find((line) => line.startsWith("- Never hard-wrap")) ?? ""
    const extended = handoff.replace(bullet, `${bullet} Except in tables.`)
    expect(missingRuleBullets(rules, extended)).toEqual([bullet])
  })

  it("lets a repository's own commit rules take priority without widening any authority", () => {
    const line = rules.split("\n").find((candidate) => candidate.includes("A repository's own commit rules"))
    const sentence = ruleSentence(line, "A repository's own commit rules take priority", ["never"])
    expect(sentence).toContain("attribution and formatting rules")
    expect(sentence).toContain("never widen commit, push or approval authority")
  })
})

describe("worktree rule copies", () => {
  const lines = read(`${REFERENCES}/worktree-rules.md`).split("\n")
  const placement = lines.find((line) => line.startsWith("- Worktrees created by name"))
  const removal = lines.find((line) => line.startsWith("- Remove your own tree"))

  it("names the shared policy siblings it must stay in step with", () => {
    const marker = lines.find((line) => line.startsWith("<!-- policy-sibling:"))
    expect(marker).toContain("plugins/cc_foundry/rules/claude-config.md")
    expect(marker).toContain("plugins/codex-rig/assets/AGENTS.md")
  })

  it("places named trees under the primary checkout, with the user or project override", () => {
    const where = ruleSentence(placement, "Worktrees created by name go in", ["never"])
    expect(where).toContain("`<repo>/.worktrees/<name>`")
    expect(where).toContain("unless the user or the project names another place")
    const root = affirmedSentence(placement, "`<repo>` is the primary checkout")
    expect(root).toContain("also when you start from a linked worktree")
    expect(affirmedSentence(placement, "It is the current toplevel when")).toContain("`git rev-parse --git-common-dir`")
    const linked = affirmedSentence(placement, "Otherwise it is the first `worktree` entry")
    expect(linked).toContain("`git worktree list --porcelain -z`")
    expect(linked).toContain("only when that path is a work tree whose git dir is that common dir")
    const otherwise = ruleSentence(placement, "In any other case", ["not"])
    expect(otherwise).toContain("a separate git dir")
    expect(otherwise).toContain("ask where it should go")
    expect(affirmedSentence(placement, "When `<repo>/.worktrees/.gitignore` is missing")).toContain(
      "write it holding `*`",
    )
  })

  it("keeps wanted files and uncommitted work, and asks before touching another owner's tree", () => {
    affirmedSentence(removal, "Remove your own tree once its branch is merged or dropped")
    const ignored = ruleSentence(removal, "Removal deletes ignored files", ["without"])
    expect(ignored).toContain("list them first")
    expect(ignored).toContain("keep anything wanted")
    ruleSentence(removal, "Never `--force` over uncommitted work", ["never"])
    expect(affirmedSentence(removal, "For a tree another owner created")).toContain("ask before removing it")
  })

  /** Ensure explicit untracked mode overrides Git configuration during removal checks. */
  it("lists ignored files even when configuration hides untracked files", () => {
    expect(removal).toContain("`git status --short --ignored --untracked-files=normal`")
  })

  it("leaves rig-implement deferring to the shared rule instead of restating it", () => {
    const step = workflowStep("rig-implement", "Implement the task tree depth-first.")
    expect(step).toContain("(../../references/worktree-rules.md)")
    const target = join(RESOURCES_DIR, "skills", "rig-implement", "../../references/worktree-rules.md")
    expect(existsSync(target)).toBe(true)
    expect(dirname(target)).toBe(join(PACKAGE_ROOT, REFERENCES))
    // A restated placement would be a second copy that can lose the user or project override.
    expect(step).not.toContain(".worktrees")
    expect(step).not.toContain("beside the project")
  })
})
