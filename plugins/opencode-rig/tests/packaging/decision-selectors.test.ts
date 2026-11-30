/**
 * Selector decisions: one reference defines the host shape and the literal
 * answers, and the owning skills link it without turning shell prompts into
 * selectors.
 */
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { PACKAGE_ROOT, RESOURCES_DIR } from "../helpers/harness.ts"

const DECISIONS = readFileSync(join(RESOURCES_DIR, "references", "decisions.md"), "utf8")

/** Read a shipped skill card. */
function skill(name: string): string {
  return readFileSync(join(RESOURCES_DIR, "skills", name, "SKILL.md"), "utf8")
}

/** The literal each owner skill must name next to its selector question. */
const LITERALS: Readonly<Record<string, readonly string[]>> = {
  "code-review": ["Trust this PR"],
  "rig-implement": ["Approve always", "Accept risk", "Let the plugin route", "Print snippet"],
  "rig-plan": ["Let the plugin route", "Print snippet"],
  "rig-health": ["Approve always"],
}

describe("selector decisions", () => {
  it("documents the verified questions-array shape and its limits", () => {
    for (const field of ["questions: [", "question:", "header:", "options:", "label:", "description:", "multiple"]) {
      expect(DECISIONS, field).toContain(field)
    }
    expect(DECISIONS).toContain("at most 30 characters")
    expect(DECISIONS).toContain("1–5 words")
    expect(DECISIONS).toContain("Type your own answer")
    expect(DECISIONS).toContain("returns the selected label(s) for each question plus any typed answer")
  })

  it("keeps refusal and confirmation out of the question tool", () => {
    expect(DECISIONS).toContain("`question` has no `confirm` parameter and no refusal behavior")
    expect(DECISIONS).toContain("The owning tool or the leader's comparison enforces an accepted decision")
    expect(DECISIONS).toContain("`question` never authorizes a guarded shell operation")
    expect(DECISIONS).toContain("`ctx.permission.assert` remain authoritative")
  })

  it("maps every decision row to its owner skills and literal answer", () => {
    const rows: ReadonlyArray<readonly [string, readonly string[], string]> = [
      ["pr-trust", ["code-review"], "Trust this PR"],
      ["local-commit-grant", ["rig-implement", "rig-health"], "Approve always"],
      ["accepted-risk", ["rig-implement"], "Accept risk"],
      ["delegation-model", ["rig-implement", "rig-plan"], "Let the plugin route"],
      ["roster-proposal", ["rig-plan", "rig-implement"], "Print snippet"],
    ]
    for (const [id, owners, literal] of rows) {
      const row = DECISIONS.split("\n").find((line) => line.startsWith(`| \`${id}\``))
      expect(row, id).toBeDefined()
      expect(row).toContain(`\`${literal}\``)
      for (const owner of owners) expect(row, `${id}: ${owner}`).toContain(`\`${owner}\``)
    }
  })

  it.each(Object.keys(LITERALS))("%s links the reference and names its literal answers", (name) => {
    const text = skill(name)
    expect(text).toContain("../../references/decisions.md")
    expect(text).toContain("`question`")
    for (const literal of LITERALS[name]!) expect(text, `${name}: ${literal}`).toContain(literal)
  })

  it("keeps one-time commit consent on the runtime shell prompt instead of a selector", () => {
    const implement = skill("rig-implement")
    expect(implement).toContain("runtime shell permission prompt for the one-time **Approve** or **Deny**")
    expect(implement).toContain("stay the runtime shell permission prompt, never a selector")
    expect(DECISIONS).toContain("One-time commit consent is not a selector")
    expect(DECISIONS).toContain("stay the runtime shell permission prompt on that exact commit")
  })

  it("preserves the literal confirmations the owning tools require", () => {
    expect(readFileSync(join(PACKAGE_ROOT, "src", "git-grant.ts"), "utf8")).toContain('confirmation: "Approve always"')
    expect(readFileSync(join(PACKAGE_ROOT, "src", "trust.ts"), "utf8")).toContain('TRUST_WORDS = "Trust this PR"')
  })

  it("keeps publication human-owned with no selector row", () => {
    expect(DECISIONS).toContain("`rig-release` never publishes or tags and has no selector decision")
    expect(DECISIONS).not.toContain("`release-handoff`")
  })
})
