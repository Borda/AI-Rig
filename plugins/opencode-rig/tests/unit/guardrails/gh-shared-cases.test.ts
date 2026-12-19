import { readFileSync } from "node:fs"
import { describe, expect, it } from "vitest"
import { classifyCommand, decide } from "../../../src/guardrails.ts"

// One gh read/write record shared byte for byte with the Codex argv reader and the Claude hooks. Each row records
// whether this guard asks before the command; a write that stops asking, or any other change, fails here.
interface GhCase {
  readonly id: string
  readonly command: string
  readonly verdict: "read" | "write" | "other" | "split"
  readonly opencode_asks: boolean
}

const CASES: readonly GhCase[] = readFileSync(new URL("./gh_read_write_cases.jsonl", import.meta.url), "utf8")
  .split("\n")
  .filter((line) => line.trim() !== "")
  .map((line) => JSON.parse(line) as GhCase)

describe("shared gh cases", () => {
  it.each(CASES.map((row) => [row.id, row] as const))("%s asks as recorded", (_id, row) => {
    const decision = decide(classifyCommand(row.command), "standard", { status: "absent" })
    expect(decision?.effect === "ask").toBe(row.opencode_asks)
  })

  it("asks before every recorded write", () => {
    const writes = CASES.filter((row) => row.verdict === "write")
    expect(writes.length).toBeGreaterThan(0)
    for (const row of writes) expect(row.opencode_asks, row.command).toBe(true)
  })
})
