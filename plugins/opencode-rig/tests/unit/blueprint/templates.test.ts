/** Parameterized templates prove a literal-slot fill and refuse every runtime value. */
import { describe, expect, it } from "vitest"
import { templateSafe, type BlueprintManifest, type BlueprintTemplateEntry } from "../../../src/blueprint.ts"

const template = (text: string, slots: string[]): BlueprintTemplateEntry => ({
  kind: "template",
  src: "test",
  template: text,
  slots,
})

const manifest = (...templates: BlueprintTemplateEntry[]): BlueprintManifest => ({
  schema: 1,
  plugin: "test",
  entries: Object.fromEntries(templates.map((entry, index) => [`template-${index}`, entry])),
  skipped: [],
})

describe("templateSafe literal slots", () => {
  const add = template("git add <path>", ["path"])

  it("accepts a literal fill of every slot", () => {
    expect(templateSafe("git add src/a.ts", manifest(add))).toBe(true)
    expect(templateSafe("git add tests/unit/core/options.test.ts", manifest(add))).toBe(true)
  })

  it("binds a repeated slot to one value", () => {
    const repeated = template("cp <path> <path>", ["path"])
    expect(templateSafe("cp a.txt a.txt", manifest(repeated))).toBe(true)
    expect(templateSafe("cp a.txt b.txt", manifest(repeated))).toBe(false)
  })

  it.each([
    ["$TMPROOT", "expansion"],
    ["$(pwd)", "command substitution"],
    ["`pwd`", "backtick substitution"],
    ["a${x}", "braced expansion"],
    ["a; rm -rf /", "command separator"],
    ["a|cat", "pipeline"],
    ["a b", "whitespace"],
    ["'a'", "quote"],
    ['"a"', "quote"],
    ["-rf", "option"],
    ["~/.ssh", "home expansion"],
    ["*.py", "glob"],
    ["a>b", "redirect"],
  ])("refuses a non-literal slot value %s (%s)", (value) => {
    expect(templateSafe(`git add ${value}`, manifest(add))).toBe(false)
  })

  it("refuses a template with adjacent or stray angle brackets", () => {
    expect(templateSafe("git add ab", manifest(template("git add <a><b>", ["a", "b"])))).toBe(false)
    expect(templateSafe("git add src > out", manifest(template("git add <path> > out", ["path"])))).toBe(false)
  })

  it("refuses a command that is not the template", () => {
    expect(templateSafe("git push", manifest(add))).toBe(false)
    expect(templateSafe("git add", manifest(add))).toBe(false)
  })
})
