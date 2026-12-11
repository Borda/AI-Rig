/** Free-first roster validation, task-fit routing, model refs and the trailing acceptance envelope. */
import { describe, expect, it } from "vitest"
import { DEFAULT_DELEGATION_ROSTER, OptionError, parseOptions } from "../../../src/options.ts"
import {
  TASK_CLASS_MODEL,
  TASK_CLASSES,
  formatEnvelope,
  isTaskClass,
  parseEnvelope,
  parseModelRef,
  resolveRouting,
} from "../../../src/delegation.ts"

describe("delegationRoster option", () => {
  it("defaults to the free-first five-model roster", () => {
    expect(parseOptions({}).delegationRoster).toEqual(DEFAULT_DELEGATION_ROSTER)
    expect(DEFAULT_DELEGATION_ROSTER).toEqual([
      "opencode/hy4-flash-free",
      "opencode/deepseek-v4.1-flash-free",
      "opencode-go/deepseek-v4.1-flash",
      "opencode-go/claude-haiku-5-5",
      "opencode-go/deepseek-v4-pro",
    ])
  })

  it("accepts an empty roster (inherit parent) and a custom roster", () => {
    expect(parseOptions({ delegationRoster: [] }).delegationRoster).toEqual([])
    expect(parseOptions({ delegationRoster: ["opencode/hy4-flash-free"] }).delegationRoster).toEqual([
      "opencode/hy4-flash-free",
    ])
  })

  it("caps the roster at five entries and accepts exactly five", () => {
    const five = Array.from({ length: 5 }, (_, i) => `opencode-go/m${i}`)
    expect(parseOptions({ delegationRoster: five }).delegationRoster).toEqual(five)
    const six = Array.from({ length: 6 }, (_, i) => `opencode-go/m${i}`)
    expect(() => parseOptions({ delegationRoster: six })).toThrow(/accepts at most 5 models/)
  })

  it("supports multi-slash model ids and a #variant suffix", () => {
    expect(parseOptions({ delegationRoster: ["openrouter/org/model#high"] }).delegationRoster).toEqual([
      "openrouter/org/model#high",
    ])
  })

  it.each(["no-slash", "opencode-go/", "/model", "opencode-go/m#hi#lo", "opencode-go/m ", "opencode-go/#v", ""])(
    "rejects a malformed entry: %s",
    (entry) => {
      expect(() => parseOptions({ delegationRoster: [entry] })).toThrow(OptionError)
    },
  )

  it("rejects duplicates and non-string entries", () => {
    expect(() => parseOptions({ delegationRoster: ["opencode-go/a", "opencode-go/a"] })).toThrow(OptionError)
    expect(() => parseOptions({ delegationRoster: [1] })).toThrow(OptionError)
    expect(() => parseOptions({ delegationRoster: "opencode-go/a" })).toThrow(OptionError)
  })

  it("compares duplicates on the whole entry, variant included", () => {
    expect(() => parseOptions({ delegationRoster: ["opencode-go/a#high", "opencode-go/a#high"] })).toThrow(
      /must not repeat a model/,
    )
    expect(() => parseOptions({ delegationRoster: ["opencode-go/a#high", "opencode-go/a#low"] })).not.toThrow()
  })
})

describe("parseModelRef", () => {
  it("splits at the first slash then the first hash", () => {
    expect(parseModelRef("openrouter/org/model#high")).toEqual({
      providerID: "openrouter",
      id: "org/model",
      variant: "high",
    })
    expect(parseModelRef("opencode/hy4-flash-free")).toEqual({ providerID: "opencode", id: "hy4-flash-free" })
  })

  it.each(["", "noslash", "/m", "p/", "p/m#", "p/m x", "pro#vider/m", "p/m#a#b"])(
    "returns undefined for %s",
    (value) => {
      expect(parseModelRef(value)).toBeUndefined()
    },
  )
})

describe("resolveRouting (free-first)", () => {
  const roster = DEFAULT_DELEGATION_ROSTER

  it("maps mechanical/bulk to free Hy4, verifiable to free DeepSeek, risky to the paid default, and complex to the stronger fallback", () => {
    expect(TASK_CLASS_MODEL.mechanical).toBe("opencode/hy4-flash-free")
    expect(TASK_CLASS_MODEL.verifiable).toBe("opencode/deepseek-v4.1-flash-free")
    expect(TASK_CLASS_MODEL.bulk).toBe("opencode/hy4-flash-free")
    expect(TASK_CLASS_MODEL.risky).toBe("opencode-go/deepseek-v4.1-flash")
    expect(TASK_CLASS_MODEL.complex).toBe("opencode-go/deepseek-v4-pro")
    for (const taskClass of TASK_CLASSES) {
      const routing = resolveRouting(roster, undefined, taskClass)
      expect(routing.kind).toBe("roster")
      if (routing.kind === "roster") expect(routing.model).toBe(TASK_CLASS_MODEL[taskClass])
    }
  })

  it("empty roster inherits with no model, and refuses an explicit model", () => {
    expect(resolveRouting([], undefined, "mechanical").kind).toBe("inherit")
    expect(resolveRouting([], "opencode/hy4-flash-free", "mechanical").kind).toBe("refused")
  })

  it("empty-roster refusal precedes the non-roster check", () => {
    const routing = resolveRouting([], "not-in-roster", "risky")
    expect(routing.kind).toBe("refused")
    if (routing.kind === "refused") expect(routing.reason).toMatch(/empty/)
  })

  it("honors an explicit roster model and refuses a non-roster model", () => {
    expect(resolveRouting(roster, "opencode-go/deepseek-v4-pro", "mechanical")).toMatchObject({
      kind: "roster",
      model: "opencode-go/deepseek-v4-pro",
    })
    expect(resolveRouting(roster, "opencode-go/unknown", "mechanical").kind).toBe("refused")
  })

  it("falls back to the first roster entry when the class default is absent", () => {
    const routing = resolveRouting(["opencode-go/deepseek-v4.1-flash"], undefined, "mechanical")
    expect(routing).toMatchObject({ kind: "roster", model: "opencode-go/deepseek-v4.1-flash" })
  })

  it("isTaskClass accepts only the five classes", () => {
    expect(isTaskClass("mechanical")).toBe(true)
    expect(isTaskClass("risky")).toBe(true)
    expect(isTaskClass("unknown")).toBe(false)
    expect(isTaskClass(3)).toBe(false)
  })
})

describe("parseEnvelope (trailing block only)", () => {
  it("reads a trailing fenced envelope block", () => {
    const text =
      "did the work\n\n```envelope\nstatus: pass\nacceptance: tests green\nevidence: 10 pass\nchanged: src/a.ts\n```\n"
    expect(parseEnvelope(text)).toMatchObject({ status: "pass", present: true, changed: ["src/a.ts"] })
  })

  it("reads a bare trailing field run", () => {
    expect(parseEnvelope("note\n\nstatus: fail\nacceptance: x\nevidence: bad result").status).toBe("fail")
  })

  it("a trailing real result wins over an earlier filled fenced example", () => {
    const text = "```envelope\nstatus: pass\n```\nmore prose\n\nstatus: fail\nacceptance: real\nevidence: check failed"
    expect(parseEnvelope(text)).toMatchObject({ status: "fail", present: true })
  })

  it("ignores a fenced block that is not trailing (prose after it)", () => {
    const text = "```envelope\nstatus: pass\n```\ntrailing prose without fields"
    expect(parseEnvelope(text)).toMatchObject({ status: "blocked", present: false })
  })

  it.each(["status: pass|fail|blocked", "status: pass\nstatus: fail", "status: unknown", "no fields here"])(
    "fails closed to blocked for %s",
    (run) => {
      expect(parseEnvelope(`intro\n\n${run}`)).toMatchObject({ status: "blocked", present: false })
    },
  )

  it("round-trips through formatEnvelope", () => {
    const fields = { status: "pass" as const, acceptance: "ok", evidence: "e", changed: ["src/a.ts"] }
    const parsed = parseEnvelope(`prose\n\n${formatEnvelope(fields)}`)
    expect(parsed).toMatchObject({ status: "pass", acceptance: "ok", present: true })
  })

  it("normalizes CRLF line endings", () => {
    const text = "done\r\n\r\n```envelope\r\nstatus: pass\r\nacceptance: crlf ok\r\nevidence: passed\r\n```\r\n"
    expect(parseEnvelope(text)).toMatchObject({ status: "pass", acceptance: "crlf ok", present: true })
  })

  it("formatEnvelope writes one line per field and omits an empty changed list", () => {
    const text = formatEnvelope({
      status: "fail",
      acceptance: "gate red on\ntwo lines",
      evidence: "npm test exited 1",
      changed: [],
    })
    expect(text).toBe("status: fail\nacceptance: gate red on two lines\nevidence: npm test exited 1")
    expect(parseEnvelope(`\`\`\`envelope\n${text}\n\`\`\``)).toMatchObject({
      acceptance: "gate red on two lines",
      changed: [],
      present: true,
    })
  })
})

it.each([
  "",
  "acceptance: ok",
  "evidence: seen",
  "acceptance:   \nevidence: seen",
  "acceptance: ok\nevidence: ",
  "acceptance: ok\nacceptance: duplicate\nevidence: seen",
  "acceptance: ok\nevidence: seen\nevidence: duplicated",
])("blocks incomplete or ambiguous envelope fields %j", (fields) => {
  expect(parseEnvelope("status: pass\n" + fields)).toMatchObject({ present: false, status: "blocked" })
})
