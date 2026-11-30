/** The narrowed fallback keeps every guarded class and grammar-modelled exec channel asking. */
import { describe, expect, it } from "vitest"
import { classifyCommand, decide } from "../../../src/guardrails.ts"

const NO_GRANT = { status: "absent" } as const

/** A saved script the same command line then runs with sh. */
const savedThenSh = (body: string) => `cat > x.sh <<'SAVED_END'\n${body}\nSAVED_END\nsh x.sh`

const GUARDED = [
  "git push",
  "git push origin main",
  "git push --force origin main",
  "rm -rf build",
  "rm -rf /",
  "git reset --hard HEAD~1",
  "git rebase main",
  "git commit --amend",
  "git filter-branch --all",
]

// A destructive or remote operation hidden in a grammar-modelled code channel is still visible.
const HIDDEN = [
  "python3 -c 'import os; os.remove(\"build\")'",
  'node -e \'require("node:fs").rmSync("build", { recursive: true })\'',
  "awk 'BEGIN{system(\"rm -rf /\")}'",
  "sed 'e rm -rf /'",
  "rg --pre cat -n TODO src",
  "grep --open-files-in-pager=cat -n TODO src",
  "find . -exec rm -rf {} \\;",
  "sh -c 'git push origin main'",
  "bash -c 'rm -rf build'",
]

describe("guarded classes still ask after the narrowed fallback", () => {
  it.each(GUARDED)("asks for %s", (command) => {
    expect(decide(classifyCommand(command), "standard", NO_GRANT)?.effect).toBe("ask")
    expect(decide(classifyCommand(savedThenSh(command)), "standard", NO_GRANT)?.effect).toBe("ask")
  })

  it("asks for an ungranted plain commit and defers once a grant exists", () => {
    expect(decide(classifyCommand("git commit -m 'feat: x'"), "standard", NO_GRANT)?.effect).toBe("ask")
    expect(
      decide(classifyCommand("git commit -m 'feat: x'"), "standard", { status: "granted", path: "approval.json" }),
    ).toBeUndefined()
  })
})

describe("grammar-modelled exec channels still ask", () => {
  it.each(HIDDEN)("asks for %s", (command) => {
    expect(decide(classifyCommand(command), "standard", NO_GRANT)?.effect).toBe("ask")
    expect(decide(classifyCommand(savedThenSh(command)), "standard", NO_GRANT)?.effect).toBe("ask")
  })
})

describe("benign non-Git non-exec syntax defers to the host", () => {
  it.each(["mkdir -p /tmp/x", "echo hello"])("defers %s", (command) => {
    expect(classifyCommand(command).kind).toBe("other")
    expect(decide(classifyCommand(command), "standard", NO_GRANT)).toBeUndefined()
  })
})
