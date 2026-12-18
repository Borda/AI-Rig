/** Loop finding entries: schema 2 records, entry validation, and schema 1 ledgers that still read. */
import { appendFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { describe, expect, it } from "vitest"
import * as loop from "../../../src/loop.ts"
import { createHarness, Project, RESOURCES_DIR } from "../../helpers/harness.ts"

describe("shipped instructions state the entry rule rig_loop enforces", () => {
  it.each(["roles/rig-challenger.md", "references/convergence.md", "skills/rig-challenge/SKILL.md"])(
    "%s requires the entries on every finding and exempts only an exact repeat",
    (file) => {
      const lines = readFileSync(join(RESOURCES_DIR, file), "utf8").split("\n")
      const rule = lines.filter((line) => line.includes("`found`") && line.includes("`why`"))
      expect(rule.length).toBeGreaterThan(0)
      expect(rule.some((line) => line.includes("repeats its previous occurrence exactly"))).toBe(true)
      expect(lines.filter((line) => /needs? no new entries|re-tiered open finding/.test(line))).toEqual([])
    },
  )
})

interface Entries {
  found?: string
  evidence?: string
  why?: string
}

type Finding = loop.LoopFinding & Entries

const api = loop as unknown as Record<string, unknown>

const entries: Required<Entries> = {
  found: "src/a.ts line 12 dereferences a value that can be null",
  evidence: "calling run() with an empty input throws a TypeError",
  why: "every caller that passes an empty input crashes",
}

/** Run the validator against the previous round, given as its findings; an empty list means the baseline. */
function validate(findings: readonly Finding[], previous: readonly Finding[]): void {
  const validator = api.validateFindingEntries
  if (typeof validator !== "function") throw new Error("loop.ts does not export validateFindingEntries")
  const record: loop.LoopRecord | undefined =
    previous.length === 0
      ? undefined
      : {
          schema: 2,
          run_id: "run-1",
          round: 1,
          reviewer: "rig-challenger",
          source_digest: "a".repeat(64),
          findings: previous,
          weighted: loop.score(previous).weighted,
        }
  validator(findings, record)
}

const open = (signature: string, severity: Finding["severity"], extra: Entries = {}): Finding => ({
  signature,
  severity,
  status: "open",
  ...extra,
})
const fixed = (signature: string, severity: Finding["severity"], extra: Entries = {}): Finding => ({
  signature,
  severity,
  status: "fixed",
  ...extra,
})
const rejected = (signature: string, severity: Finding["severity"], extra: Entries = {}): Finding => ({
  signature,
  severity,
  status: "rejected",
  ...extra,
})

describe("schema version", () => {
  it("writes ledger records at schema 2", () => {
    expect(api.LOOP_SCHEMA).toBe(2)
  })
})

describe("validateFindingEntries", () => {
  it("binds generation limit to assessment before probe output", () => {
    const regression = { ...entries, evidence: "generation: 2\nprobe: output\n  generation: 0" }
    expect(() => validate([fixed("chain", "low", regression)], [])).toThrow(/generation-limit/)
    expect(() => validate([open("chain", "low", entries)], [open("chain", "low", regression)])).toThrow(
      /generation-downgrade/,
    )
    const output = { ...entries, evidence: "probe: output\ngeneration: 2" }
    expect(() => validate([fixed("chain", "low", output)], [])).not.toThrow()
  })

  it("prevents fixing a regression chain even if closure drops generation evidence", () => {
    const regression = { ...entries, evidence: "origin: resolver-edit\ngeneration: 2" }
    expect(() => validate([fixed("a", "high", entries)], [open("a", "high", regression)])).toThrow(/generation/)
    expect(() => validate([fixed("a", "high", regression)], [])).toThrow(/generation/)
    expect(() => validate([rejected("a", "high", entries)], [open("a", "high", regression)])).not.toThrow()
  })

  it.each([
    ["found", { evidence: entries.evidence, why: entries.why }],
    ["evidence", { found: entries.found, why: entries.why }],
    ["why", { found: entries.found, evidence: entries.evidence }],
  ])("rejects a new open finding missing %s", (missing, partial) => {
    expect(() => validate([open("a.ts:null-deref", "high", partial)], [])).toThrow(
      new RegExp(`^finding-missing-${missing}`),
    )
  })

  it("rejects a new open finding with no entries, naming found first", () => {
    expect(() => validate([open("a.ts:null-deref", "high")], [])).toThrow(/^finding-missing-found/)
  })

  it.each([
    ["Unicode BOM", "\ufeff"],
    ["Unicode NEXT LINE", "\u0085"],
    ["ordinary whitespace", " \t\n"],
  ])("rejects a finding entry containing only %s", (_label, evidence) => {
    expect(() => validate([open("a.ts:null-deref", "high", { ...entries, evidence })], [])).toThrow(
      /^finding-missing-evidence: a\.ts:null-deref$/,
    )
  })

  it("rejects a new open finding that is absent from a non-empty previous round", () => {
    expect(() => validate([open("a.ts:race", "medium")], [open("a.ts:null-deref", "high", entries)])).toThrow(
      /^finding-missing-found/,
    )
  })

  it.each([
    ["fixed", fixed],
    ["rejected", rejected],
  ])("rejects a reopened signature whose previous status was %s", (_label, previous) => {
    expect(() => validate([open("a.ts:null-deref", "high")], [previous("a.ts:null-deref", "high", entries)])).toThrow(
      /^finding-missing-found/,
    )
  })

  it("rejects a re-tiered open finding that keeps its old entries missing", () => {
    expect(() => validate([open("a.ts:null-deref", "critical")], [open("a.ts:null-deref", "high")])).toThrow(
      /^finding-missing-found/,
    )
  })

  it("rejects a re-tiered open finding that only carries found and evidence", () => {
    expect(() =>
      validate(
        [open("a.ts:null-deref", "critical", { found: entries.found, evidence: entries.evidence })],
        [open("a.ts:null-deref", "high", entries)],
      ),
    ).toThrow(/^finding-missing-why/)
  })

  it("accepts a new open finding with all three entries", () => {
    expect(() => validate([open("a.ts:null-deref", "high", entries)], [])).not.toThrow()
  })

  it("accepts a reopened signature with all three entries", () => {
    expect(() =>
      validate([open("a.ts:null-deref", "high", entries)], [fixed("a.ts:null-deref", "high", entries)]),
    ).not.toThrow()
  })

  it("accepts a re-tiered open finding with all three entries", () => {
    expect(() =>
      validate([open("a.ts:null-deref", "critical", entries)], [open("a.ts:null-deref", "high", entries)]),
    ).not.toThrow()
  })

  it("accepts an open finding unchanged from the previous round without entries", () => {
    expect(() => validate([open("a.ts:null-deref", "high")], [open("a.ts:null-deref", "high")])).not.toThrow()
  })

  it.each([
    ["a new fixed finding", [fixed("a.ts:null-deref", "high")], []],
    ["a new rejected finding", [rejected("a.ts:null-deref", "high")], []],
    ["an open finding that became fixed", [fixed("a.ts:null-deref", "high")], [open("a.ts:null-deref", "high")]],
    ["an open finding that became rejected", [rejected("a.ts:null-deref", "high")], [open("a.ts:null-deref", "high")]],
    ["a fixed finding that changed severity", [fixed("a.ts:null-deref", "low")], [fixed("a.ts:null-deref", "high")]],
  ])("requires entries for %s", (_label, findings, previous) => {
    expect(() => validate(findings, previous)).toThrow(/^finding-missing-found/)
  })

  it.each([
    ["fixed", fixed],
    ["rejected", rejected],
  ])("accepts a %s finding that carries all three entries", (_label, closed) => {
    expect(() =>
      validate([closed("a.ts:null-deref", "high", entries)], [open("a.ts:null-deref", "high", entries)]),
    ).not.toThrow()
  })

  it("rejects an unchanged open finding whose entries were dropped", () => {
    expect(() => validate([open("a.ts:null-deref", "high")], [open("a.ts:null-deref", "high", entries)])).toThrow(
      /^finding-missing-found/,
    )
  })

  it("rejects an unchanged open finding whose entries changed and lost one", () => {
    expect(() =>
      validate(
        [open("a.ts:null-deref", "high", { found: "a different claim", why: entries.why })],
        [open("a.ts:null-deref", "high", entries)],
      ),
    ).toThrow(/^finding-missing-evidence/)
  })

  it("accepts an unchanged open finding whose entries changed but stay complete", () => {
    expect(() =>
      validate(
        [open("a.ts:null-deref", "high", { ...entries, why: "a sharper consequence" })],
        [open("a.ts:null-deref", "high", entries)],
      ),
    ).not.toThrow()
  })

  it("accepts a closed finding repeated exactly from the previous round", () => {
    expect(() => validate([fixed("a.ts:null-deref", "high")], [fixed("a.ts:null-deref", "high")])).not.toThrow()
  })

  it("checks every finding of the round, not only the first", () => {
    expect(() =>
      validate(
        [open("a.ts:null-deref", "high", entries), open("b.ts:race", "medium")],
        [open("a.ts:null-deref", "high", entries)],
      ),
    ).toThrow(/^finding-missing-found/)
  })
})

describe("schema 1 ledgers stay readable", () => {
  const schemaOne = (round: number, findings: readonly loop.LoopFinding[]): loop.LoopRecord => ({
    schema: 1,
    run_id: "run-1",
    round,
    reviewer: "rig-challenger",
    source_digest: "a".repeat(64),
    findings,
    weighted: loop.score(findings).weighted,
  })

  it("scores and renders schema 1 records that carry no entries", () => {
    const records = [
      schemaOne(1, [{ signature: "a.ts:null-deref", severity: "high", status: "open" }]),
      schemaOne(2, [{ signature: "a.ts:null-deref", severity: "high", status: "fixed" }]),
    ]
    const rows = loop.progress(records)
    expect(rows.map((row) => row.weighted)).toEqual([6, 0])
    expect(loop.renderProgressTable(rows).split("\n")[2]).toBe(
      "| 1 | 0 + 0 | 0 + 0 | 0 + 1 | 0 + 0 | 0 + 0 | 0 + 0 | 6 |",
    )
    expect(loop.convergence(rows)).toMatchObject({ converged: true, stop: "converged" })
  })

  it("reads a schema 1 ledger file from disk", () => {
    const project = new Project()
    const path = project.write(
      "loop.jsonl",
      `${JSON.stringify(schemaOne(1, [{ signature: "a.ts:null-deref", severity: "high", status: "open" }]))}\n`,
    )
    const records = loop.readLoop(path)
    expect(records).toHaveLength(1)
    expect(records[0]).toMatchObject({ schema: 1, round: 1, weighted: 6 })
  })

  it("scores the latest row of each round and carries a legacy finding across the schema upgrade", () => {
    const signature = "a.ts:null-deref"
    const baseline = schemaOne(1, [open(signature, "high")])
    const superseded = { ...schemaOne(2, [fixed(signature, "high")]), schema: 2 }
    const corrected = { ...schemaOne(2, [open(signature, "high")]), schema: 2 }

    expect(loop.progress([baseline, superseded, corrected]).map(({ round, weighted }) => [round, weighted])).toEqual([
      [1, 6],
      [2, 6],
    ])
  })

  it("refuses a legacy closure that sorts after a modern round even if stored before it", () => {
    const signature = "a.ts:null-deref"
    const closure = schemaOne(2, [fixed(signature, "high")])
    const baseline = { ...schemaOne(1, [open(signature, "high", entries)]), schema: 2 }

    expect(() => loop.progress([closure, baseline])).toThrow("loop-schema-downgrade")
  })
})

describe("rig_loop finding entries", () => {
  async function started() {
    const project = Project.withCommit()
    project.write("src/a.ts", "export const a = 2\n")
    const harness = await createHarness(project, { gates: ["true"] })
    const result = await harness.call("rig_evidence", { action: "start", skill: "rig-challenge", paths: ["src"] })
    const ledger = project.path(`.opencode-rig/runs/rig-challenge/${result.metadata.run_id}/loop.jsonl`)
    const records = (): Array<Record<string, any>> =>
      readFileSync(ledger, "utf8")
        .split("\n")
        .filter(Boolean)
        .map((line) => JSON.parse(line))
    const call = (action: string, findings: readonly Finding[]) =>
      harness.call("rig_loop", { action, reviewer: "rig-challenger", findings })
    return { harness, ledger, records, call }
  }

  const high = "src/a.ts:null-deref"

  it.each(["../other", "..\\other", "D:\\other"])("rejects a path in place of a stopped run ID: %s", async (id) => {
    const { call, harness, ledger } = await started()
    await harness.call("rig_evidence", { action: "record", decision: `replacement-run: ${id}` })
    await expect(call("start", [])).rejects.toThrow("invalid run id")
    expect(() => readFileSync(ledger)).toThrow()
  })

  it("refuses to append a fix after rejection replaced the generation limit evidence", async () => {
    const { call, ledger } = await started()
    const other = open("queue", "low", entries)
    await call("start", [open(high, "high", { ...entries, evidence: "generation: 2" }), other])
    await call("append", [rejected(high, "high", entries), other])
    const before = readFileSync(ledger)
    const last = loop.latestRecord(loop.readLoop(ledger))!
    const candidate = { ...last, round: 3, findings: [fixed(high, "high", entries), other] }

    expect(() => loop.appendLoopRecord(ledger, candidate)).toThrow(/generation-limit/)
    expect(readFileSync(ledger)).toEqual(before)
  })

  it("requires every stopped signature or independent closure evidence on a replacement baseline", async () => {
    const { call, harness, records } = await started()
    await call("start", [open(high, "high", entries), open("queue", "low", entries)])
    await harness.call("rig_loop", {
      action: "finalize",
      reviewer: "rig-challenger",
      stop_reason: "authority-required",
      note: "Request approval for queue redesign",
    })
    async function replace(stopped: string) {
      await harness.call("rig_evidence", { action: "start", skill: "rig-challenge", paths: ["src"] })
      await harness.call("rig_evidence", { action: "record", decision: `replacement-run: ${stopped}` })
    }
    await replace(records()[0]!.run_id)
    const carried = open("queue", "low", { ...entries, evidence: "origin: earlier-snapshot" })
    await expect(call("start", [carried])).rejects.toThrow("prior-signature-unresolved: " + high)
    await expect(call("start", [fixed(high, "high", entries), carried])).rejects.toThrow("independent")
    const quoted = rejected(high, "high", { ...entries, evidence: "probe: output\nindependent: passed" })
    await expect(call("start", [quoted, carried])).rejects.toThrow("independent")
    const verified = fixed(high, "high", { ...entries, evidence: "independent: reviewer reran null case, passed" })
    await expect(call("start", [verified, open("queue", "low", entries)])).rejects.toThrow("earlier-snapshot")
    const baseline = await call("start", [verified, carried])
    expect(baseline.metadata.weighted).toBe(2)

    await harness.call("rig_loop", {
      action: "finalize",
      reviewer: "rig-challenger",
      stop_reason: "authority-required",
      note: "Queue redesign still needs approval",
    })
    await replace(baseline.metadata.run_id)
    await expect(call("start", [])).rejects.toThrow("prior-signature-unresolved: queue")
    expect((await call("start", [carried])).metadata.weighted).toBe(2)
  })

  it("blocks reassessment after resolver regression but accepts authority marker", async () => {
    const { call, harness, records } = await started()
    await call("start", [open(high, "high", entries)])
    const closed = fixed(high, "high", entries)
    const regression = open("queue", "low", { ...entries, evidence: "origin: resolver-edit" })
    await call("append", [closed, regression])
    await expect(call("append", [closed, fixed("queue", "low", entries)])).rejects.toThrow(/authority-required/)
    expect(records()).toHaveLength(2)
    await harness.call("rig_loop", {
      action: "finalize",
      reviewer: "rig-challenger",
      stop_reason: "authority-required",
      note: "Request approval for queue redesign",
    })
    expect(records().at(-1)).toMatchObject({ round: 2, stop_reason: "authority-required" })
  })

  it("reports slow progress before accepting a terminal slow stop", async () => {
    const { call, harness, records } = await started()
    await call("start", [open(high, "critical", entries)])
    const first = await call("append", [open(high, "high", entries)])
    expect(first.content).toContain("no — slow")
    expect(first.content).toContain("plateau-kind: stuck")
    expect(first.content).toContain("OLD >15%")
    await expect(
      harness.call("rig_loop", { action: "finalize", reviewer: "rig-challenger", stop_reason: "slow" }),
    ).rejects.toThrow(/slow/)
    expect(records()).toHaveLength(2)
    const next = await call("append", [open(high, "medium", entries)])
    expect(next.content).toContain("no (slow)")
    await harness.call("rig_loop", { action: "finalize", reviewer: "rig-challenger", stop_reason: "slow" })
    expect(records().at(-1)).toMatchObject({ schema: 2, stop_reason: "slow" })
  })

  it("rejects a baseline whose new open finding has no entries", async () => {
    const { call } = await started()
    await expect(call("start", [open(high, "high")])).rejects.toThrow(/finding-missing-found/)
  })

  it.each([
    ["found", { evidence: entries.evidence, why: entries.why }],
    ["evidence", { found: entries.found, why: entries.why }],
    ["why", { found: entries.found, evidence: entries.evidence }],
  ])("rejects a baseline whose new open finding misses %s", async (missing, partial) => {
    const { call, ledger } = await started()
    await expect(call("start", [open(high, "high", partial)])).rejects.toThrow(new RegExp(`finding-missing-${missing}`))
    expect(() => readFileSync(ledger, "utf8")).toThrow()
  })

  it("writes a schema 2 baseline that keeps the entries", async () => {
    const { call, records } = await started()
    const started1 = await call("start", [open(high, "high", entries)])
    expect(started1.content).toMatch(/Weighted score W0 = 6/)
    expect(records()).toHaveLength(1)
    expect(records()[0]).toMatchObject({ schema: 2, round: 1, findings: [{ signature: high, ...entries }] })
  })

  it("writes a schema 2 append round that repeats an unchanged open finding with its entries", async () => {
    const { call, records } = await started()
    await call("start", [open(high, "high", entries)])
    const appended = await call("append", [open(high, "high", entries)])
    expect(appended.content).toMatch(/Round 2 recorded/)
    expect(records().map((record) => record.schema)).toEqual([2, 2])
  })

  it.each(["read", "finalize"])("refuses to %s a persisted closure missing its finding entries", async (action) => {
    const { call, harness, ledger, records } = await started()
    await call("start", [open(high, "high", entries)])
    const closure = { ...records()[0], round: 2, findings: [fixed(high, "high")], weighted: 0 }
    appendFileSync(ledger, `${JSON.stringify(closure)}\n`, "utf8")
    const before = readFileSync(ledger, "utf8")

    await expect(
      harness.call("rig_loop", { action, reviewer: "rig-challenger", stop_reason: "converged" }),
    ).rejects.toThrow(`finding-missing-found: ${high}`)
    expect(readFileSync(ledger, "utf8")).toBe(before)
  })

  it("refuses to append after an invalid earlier round even when the latest round has entries", async () => {
    const { call, ledger, records } = await started()
    await call("start", [open(high, "high", entries)])
    const baseline = records()[0]
    const invalid = { ...baseline, round: 2, findings: [fixed(high, "high")], weighted: 0 }
    const latest = { ...baseline, round: 3 }
    appendFileSync(ledger, `${JSON.stringify(invalid)}\n${JSON.stringify(latest)}\n`, "utf8")
    const before = readFileSync(ledger, "utf8")

    await expect(call("append", [fixed(high, "high", entries)])).rejects.toThrow(`finding-missing-found: ${high}`)
    expect(readFileSync(ledger, "utf8")).toBe(before)
  })

  it.each([
    ["read", "a later round", 2],
    ["finalize", "a replacement round", 1],
  ])("refuses to %s an entry-less legacy closure stored as %s after a modern row", async (action, _label, round) => {
    const { call, harness, ledger, records } = await started()
    await call("start", [open(high, "high", entries)])
    const closure = { ...records()[0], schema: 1, round, findings: [fixed(high, "high")], weighted: 0 }
    appendFileSync(ledger, `${JSON.stringify(closure)}\n`, "utf8")
    const before = readFileSync(ledger, "utf8")

    await expect(
      harness.call("rig_loop", { action, reviewer: "rig-challenger", stop_reason: "converged" }),
    ).rejects.toThrow("loop-schema-downgrade")
    expect(readFileSync(ledger, "utf8")).toBe(before)
  })

  it("rejects an appended unchanged open finding whose entries were dropped", async () => {
    const { call, records } = await started()
    await call("start", [open(high, "high", entries)])
    await expect(call("append", [open(high, "high")])).rejects.toThrow(/finding-missing-found/)
    expect(records()).toHaveLength(1)
  })

  it("rejects an appended new open finding without entries", async () => {
    const { call, records } = await started()
    await call("start", [open(high, "high", entries)])
    await expect(call("append", [open(high, "high", entries), open("src/b.ts:race", "medium")])).rejects.toThrow(
      "finding-missing-found: src/b.ts:race",
    )
    expect(records()).toHaveLength(1)
  })

  it("accepts an appended new open finding with entries", async () => {
    const { call, records } = await started()
    await call("start", [open(high, "high", entries)])
    await call("append", [open(high, "high", entries), open("src/b.ts:race", "medium", entries)])
    expect(records()).toHaveLength(2)
  })

  it("rejects an appended reopened signature without entries", async () => {
    const { call, records } = await started()
    await call("start", [open(high, "high", entries)])
    await call("append", [fixed(high, "high", entries)])
    await expect(call("append", [open(high, "high")])).rejects.toThrow(/finding-missing-found/)
    expect(records()).toHaveLength(2)
  })

  it("accepts an appended reopened signature with entries", async () => {
    const { call, records } = await started()
    await call("start", [open(high, "high", entries)])
    await call("append", [fixed(high, "high", entries)])
    await call("append", [open(high, "high", entries)])
    expect(records()).toHaveLength(3)
  })

  it("rejects an appended severity change without entries", async () => {
    const { call, records } = await started()
    await call("start", [open(high, "high", entries)])
    await expect(call("append", [open(high, "critical")])).rejects.toThrow(/finding-missing-found/)
    expect(records()).toHaveLength(1)
  })

  it("rejects an appended severity change that lacks the why entry", async () => {
    const { call } = await started()
    await call("start", [open(high, "high", entries)])
    await expect(
      call("append", [open(high, "critical", { found: entries.found, evidence: entries.evidence })]),
    ).rejects.toThrow(/finding-missing-why/)
  })

  it("rejects fixed and rejected findings that carry no entries", async () => {
    const { call, records } = await started()
    await call("start", [open(high, "high", entries), open("src/b.ts:race", "medium", entries)])
    await expect(call("append", [fixed(high, "high"), rejected("src/b.ts:race", "medium", entries)])).rejects.toThrow(
      /finding-missing-found/,
    )
    expect(records()).toHaveLength(1)
  })

  it("records fixed and rejected findings that carry all three entries", async () => {
    const { call, records } = await started()
    await call("start", [open(high, "high", entries), open("src/b.ts:race", "medium", entries)])
    await call("append", [
      fixed(high, "high", entries),
      rejected("src/b.ts:race", "medium", entries),
      fixed("src/c.ts:leak", "low", entries),
    ])
    expect(records().map((record) => record.schema)).toEqual([2, 2])
  })

  it("rejects a baseline whose closed finding has no entries", async () => {
    const { call, ledger } = await started()
    await expect(call("start", [fixed(high, "high")])).rejects.toThrow(/finding-missing-found/)
    expect(() => readFileSync(ledger, "utf8")).toThrow()
  })

  it("keeps a schema 1 ledger readable, scoreable and appendable", async () => {
    const { harness, ledger, records } = await started()
    mkdirSync(dirname(ledger), { recursive: true })
    const legacy = {
      schema: 1,
      run_id: "legacy",
      round: 1,
      reviewer: "rig-challenger",
      source_digest: "a".repeat(64),
      findings: [{ signature: high, severity: "high", status: "open" }],
      weighted: 6,
    }
    writeFileSync(ledger, `${JSON.stringify(legacy)}\n`, "utf8")

    const read = await harness.call("rig_loop", { action: "read", reviewer: "rig-challenger" })
    expect(read.content).toContain("| 1 | 0 + 0 | 0 + 0 | 0 + 1 |")

    const appended = await harness.call("rig_loop", {
      action: "append",
      reviewer: "rig-challenger",
      findings: [{ signature: high, severity: "high", status: "fixed", ...entries }],
    })
    expect(appended.metadata.converged).toBe(true)
    expect(records()).toHaveLength(2)
    expect(records()[0]).toMatchObject({ schema: 1, weighted: 6 })
  })

  it("preserves a schema 1 round when finalizing a legacy ledger", async () => {
    const { call, harness, ledger, records } = await started()
    await call("start", [fixed(high, "high", entries)])
    const legacy = { ...records()[0], schema: 1, findings: [fixed(high, "high")] }
    writeFileSync(ledger, `${JSON.stringify(legacy)}\n`, "utf8")

    const finalized = await harness.call("rig_loop", {
      action: "finalize",
      reviewer: "rig-challenger",
      stop_reason: "converged",
    })
    expect(finalized.metadata.stop_reason).toBe("converged")
    expect(records()[1]).toMatchObject({ schema: 1, round: 1, findings: legacy.findings, stop_reason: "converged" })
    const read = await harness.call("rig_loop", { action: "read" })
    expect(read.metadata.rounds).toBe(1)
  })

  it("accepts a finalize marker that retains the preceding round's modern schema", async () => {
    const { call, harness, records } = await started()
    const findings = [fixed(high, "high", entries)]
    await call("start", findings)

    const finalized = await harness.call("rig_loop", {
      action: "finalize",
      reviewer: "rig-challenger",
      stop_reason: "converged",
    })
    expect(finalized.metadata.stop_reason).toBe("converged")
    expect(records()[1]).toMatchObject({ schema: 2, round: 1, findings, stop_reason: "converged" })
    const read = await harness.call("rig_loop", { action: "read" })
    expect(read.metadata.rounds).toBe(1)
  })
})
