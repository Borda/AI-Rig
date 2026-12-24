import { writeFileSync } from "node:fs"
import { describe, expect, it } from "vitest"
import {
  convergence,
  latestPerRound,
  latestRecord,
  longUnresolved,
  LOOP_SCHEMA,
  progress,
  readLoop,
  renderLongUnresolved,
  renderProgressTable,
  score,
  WEIGHTS,
  type LoopFinding,
  type LoopRecord,
  type LoopScope,
} from "../../../src/loop.ts"
import { createHarness, Project } from "../../helpers/harness.ts"

function record(round: number, findings: readonly LoopFinding[], stop_reason?: LoopRecord["stop_reason"]): LoopRecord {
  return {
    schema: 1,
    run_id: "run-1",
    round,
    reviewer: "rig-challenger",
    source_digest: "a".repeat(64),
    findings,
    weighted: score(findings).weighted,
    ...(stop_reason ? { stop_reason } : {}),
  }
}

const open = (signature: string, severity: LoopFinding["severity"]): LoopFinding => ({
  signature,
  severity,
  status: "open",
})
const fixed = (signature: string, severity: LoopFinding["severity"]): LoopFinding => ({
  signature,
  severity,
  status: "fixed",
})

function scoped(round: number, scope: LoopScope, findings: readonly LoopFinding[]): LoopRecord {
  return { ...record(round, findings), scope }
}

/** The first `count` signatures of one shared pool of open nits, so the weighted score equals the count. */
const nits = (count: number): LoopFinding[] => Array.from({ length: count }, (_, i) => open(`pool-${i}`, "nit"))

describe("score", () => {
  it("weights each severity as documented", () => {
    expect(WEIGHTS).toEqual({ security: 20, critical: 10, high: 6, medium: 4, low: 2, nit: 1 })
  })

  it("counts only open findings", () => {
    const residue = score([open("a", "security"), fixed("b", "critical"), open("c", "high")])
    expect(residue).toEqual({ weighted: 26, open: 2, security: 1, critical: 0 })
  })

  it("is zero for a clean inventory", () => {
    expect(score([fixed("a", "security")])).toEqual({ weighted: 0, open: 0, security: 0, critical: 0 })
  })
})

describe("progress", () => {
  it("marks a signature seen earlier as old and a first sighting as new", () => {
    const rows = progress([
      record(1, [open("a.ts:null-deref", "high")]),
      record(2, [open("a.ts:null-deref", "high"), open("b.ts:race", "medium")]),
    ])
    expect(rows).toHaveLength(2)
    expect(rows[0]?.bySeverity.high).toEqual({ old: 0, new: 1 })
    expect(rows[1]?.bySeverity.high).toEqual({ old: 1, new: 0 })
    expect(rows[1]?.bySeverity.medium).toEqual({ old: 0, new: 1 })
    expect(rows[1]?.weighted).toBe(10)
  })

  it("treats a terminal marker as superseding the scored record of the same round", () => {
    const rows = progress([record(1, [open("a", "high")]), record(1, [open("a", "high")], "converged")])
    expect(rows).toHaveLength(1)
  })

  it("renders old + new cells", () => {
    const table = renderProgressTable(progress([record(1, [open("a", "nit")])]))
    expect(table.split("\n")[0]).toContain(
      "| Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score |",
    )
    expect(table.split("\n")[2]).toBe("| 1 | 0 + 0 | 0 + 0 | 0 + 0 | 0 + 0 | 0 + 0 | 0 + 1 | 1 |")
  })

  it("counts paraphrases and closed invariants once against previous open count", () => {
    const pair = "class: race\r\ncomponent: queue"
    const rows = progress([
      record(1, [
        { ...open("original", "high"), evidence: pair },
        { ...fixed("closed", "low"), evidence: "invariant: preserve order" },
        open("b", "high"),
        open("c", "high"),
        open("d", "high"),
      ]),
      record(2, [
        { ...open("paraphrase", "nit"), evidence: pair },
        { ...open("reopened", "nit"), evidence: "invariant: preserve order" },
        { ...open("new", "nit"), evidence: "origin: resolver-edit" },
        { ...open("gap", "nit"), evidence: "origin: earlier-snapshot" },
      ]),
    ])
    expect(rows[1]?.bySeverity.nit).toEqual({ old: 2, new: 2 })
    expect(rows[1]?.shares).toEqual({ old: 0.5, induced: 0.25, missed: 0.25 })
    const table = renderProgressTable(rows)
    expect(table).toContain("| Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score |")
    expect(table).not.toContain("| OLD |")
    expect(table).toContain("Shares round 2: OLD 50%, INDUCED 25%, MISSED 25%; plateau-kind: mixed")
    expect(table).toContain("previous open count")
    expect(table).toContain("sibling")
  })

  it("keeps legacy missing origins visible and excludes original changes", () => {
    const rows = progress([
      record(1, [open("a", "high"), open("b", "high")]),
      record(2, [open("gap", "low"), { ...open("original", "nit"), evidence: "origin: original-change" }]),
    ])
    expect(rows[1]?.shares).toEqual({ old: 0, induced: 0, missed: 0.5 })
    expect(renderProgressTable(rows)).toContain("origin-unknown")
  })

  it("returns an empty table for no rounds", () => {
    expect(renderProgressTable([])).toBe("")
  })
})

describe("latestPerRound / latestRecord", () => {
  it("keeps the last record for each round in round order", () => {
    const records = [record(2, []), record(1, []), record(2, [], "converged")]
    const latest = latestPerRound(records)
    expect(latest.map((entry) => entry.round)).toEqual([1, 2])
    expect(latest[1]?.stop_reason).toBe("converged")
    expect(latestRecord(records)?.round).toBe(2)
  })

  it("returns undefined for an empty ledger", () => {
    expect(latestRecord([])).toBeUndefined()
  })
})

describe("convergence", () => {
  it("preserves generation limit after rejection replaces evidence", () => {
    const entries = { found: "stale value", evidence: "verified on replay", why: "incorrect result" }
    const chain = { ...open("chain", "high"), ...entries, evidence: "generation: 2" }
    const rejected = { ...chain, status: "rejected" as const, evidence: "reverted chain" }
    const other = { ...open("other", "low"), ...entries }
    const resolved = { ...fixed("other", "low"), ...entries }
    const history = [
      { ...record(1, [chain, other]), schema: LOOP_SCHEMA },
      { ...record(2, [rejected, other]), schema: LOOP_SCHEMA },
    ]
    const reassess = (finding: LoopFinding) => [...history, { ...record(3, [finding, resolved]), schema: LOOP_SCHEMA }]

    expect(progress(reassess(rejected)).map((row) => row.weighted)).toEqual([8, 2, 0])
    expect(() => progress(reassess({ ...fixed("chain", "high"), ...entries }))).toThrow(/^generation-limit: .* chain$/)
    expect(() => latestRecord(reassess({ ...chain, ...entries }))).toThrow("generation-downgrade: chain")
  })

  it("preserves resolver stop across later closure during replay", () => {
    const regression = { ...open("regression", "low"), evidence: "origin: resolver-edit" }
    const rows = progress([
      record(1, [open("initial", "high")]),
      record(2, [fixed("initial", "high"), regression]),
      record(3, [fixed("initial", "high"), fixed("regression", "low")]),
    ])
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "authority-required" })
    expect(convergence(rows).reason).toContain("6 -> 2")
  })

  it("preserves consecutive fresh round stop across later closure", () => {
    const rows = progress([
      record(1, [open("first", "critical")]),
      record(2, [open("second", "medium")]),
      record(3, [open("third", "nit")]),
      record(4, [fixed("third", "nit")]),
    ])
    expect(convergence(rows).reason).toContain("whack-a-mole")
  })

  it.each([
    "origin: resolver-edit\nprobe: output\n  origin: original-change",
    "origin: resolver-edit\r\nprobe: output\r\norigin: original-change",
    "origin: Resolver-Edit (diff)\n  origin: original-change",
  ])("retains assessed origin before quoted output in %s", (evidence) => {
    const rows = progress([
      record(1, [open("initial", "high")]),
      record(2, [{ ...open("regression", "low"), evidence }]),
    ])
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "authority-required" })
    expect(rows[1]?.shares?.induced).toBe(1)
  })

  it("keeps embedded decision keys inside command output opaque", () => {
    const evidence = "probe: output\norigin: resolver-edit\ninvariant: order\nclass: race\ncomponent: queue"
    const rows = progress([
      record(1, [{ ...open("initial", "high"), evidence: "invariant: order\nclass: race\ncomponent: queue" }]),
      record(2, [{ ...open("next", "low"), evidence }]),
    ])
    expect(rows[1]).toMatchObject({ regression: false, unknownOrigins: 1, plateauKind: "whack-a-mole" })
    expect(convergence(rows).converged).toBe(true)
  })

  it("reads decision fields that follow a citation line", () => {
    const evidence = "src/app.ts:42\norigin: resolver-edit\ngeneration: 2"
    const rows = progress([
      record(1, [open("initial", "high")]),
      record(2, [{ ...open("regression", "low"), evidence }]),
    ])
    expect(rows[1]?.regression).toBe(true)
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "authority-required" })
  })

  it.each(["  ", " ", "\t"])("replays closed schema-2 evidence with indented generation %j", (indent) => {
    const entries = { found: "rollout stalled", why: "replicas stay stale" }
    const evidence = `kubectl get deploy web -o yaml\nmetadata:\n${indent}generation: 2\n${indent}name: web`
    const history = [
      { ...record(1, [{ ...open("rollout", "medium"), ...entries, evidence }]), schema: 2 },
      { ...record(2, [{ ...fixed("rollout", "medium"), ...entries, evidence }]), schema: 2 },
    ]

    expect(progress(history).map((row) => row.weighted)).toEqual([4, 0])
    expect(latestRecord(history)?.round).toBe(2)
    expect(convergence(progress(history))).toMatchObject({ converged: true, stop: "converged" })
  })

  it("treats an indented probe marker as the start of quoted output", () => {
    const evidence = "generation: 0\n  probe: output\ngeneration: 2"
    const rows = progress([record(1, [open("initial", "high")]), record(2, [{ ...open("next", "low"), evidence }])])
    expect(rows[1]?.bySeverity.low).toEqual({ old: 0, new: 1 })
  })

  it("keeps invariants that differ only in case distinct", () => {
    const rows = progress([
      record(1, [{ ...open("first", "high"), evidence: "invariant: preserve ID" }]),
      record(2, [{ ...open("second", "low"), evidence: "invariant: preserve id" }]),
    ])
    expect(rows[1]?.bySeverity.low).toEqual({ old: 0, new: 1 })
  })

  it("preserves assessed class and component across duplicate labels", () => {
    const pair = "class: race\ncomponent: queue"
    const rows = progress([
      record(1, [{ ...open("initial", "high"), evidence: pair }]),
      record(2, [{ ...open("next", "low"), evidence: pair + "\ncomponent: cache\nclass: leak" }]),
    ])
    expect(rows[1]?.bySeverity.low).toEqual({ old: 1, new: 0 })
  })

  it("requires a validated round", () => {
    const decision = convergence([])
    expect(decision.converged).toBe(false)
    expect(decision.stop).toBe("unavailable-reviewer")
  })

  it("does not converge on a baseline alone", () => {
    const decision = convergence(progress([record(1, [open("a", "high")])]))
    expect(decision.converged).toBe(false)
    expect(decision.stop).toBeUndefined()
  })

  it("converges on a clean round", () => {
    const decision = convergence(progress([record(1, [open("a", "high")]), record(2, [fixed("a", "high")])]))
    expect(decision).toMatchObject({ converged: true, stop: "converged" })
  })

  it.each([
    [50, true],
    [51, false],
  ] as const)("checks halving at %i percent", (count, converged) => {
    const findings = Array.from({ length: 100 }, (_, i) => open(String(i), "nit"))
    const rows = progress([record(1, findings), record(2, findings.slice(0, count))])
    const decision = convergence(rows)
    expect(decision.converged).toBe(converged)
    expect(decision.stop).toBe(converged ? "converged" : undefined)
    expect(decision.reason).toContain(converged ? "100 -> 50" : "slow")
    expect(renderProgressTable(rows)).toContain("plateau-kind: stuck")
  })

  it("stops consecutive slow decreases", () => {
    const rows = progress([
      record(1, [open("a", "critical")]),
      record(2, [open("a", "high")]),
      record(3, [open("a", "medium")]),
    ])
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "slow" })
  })

  it("requires structural decision after consecutive fresh rounds even when halving", () => {
    const rows = progress([
      record(1, [open("a", "critical")]),
      record(2, [open("b", "medium")]),
      record(3, [open("c", "nit")]),
    ])
    expect(convergence(rows.slice(0, 2)).converged).toBe(true)
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "authority-required" })
    expect(convergence(rows).reason).toContain("whack-a-mole")
  })

  it("stops on resolver regression even for old identity below induced limit", () => {
    const rows = progress([
      record(1, [open("a", "high")]),
      record(2, [{ ...open("a", "nit"), evidence: "origin: resolver-edit" }]),
    ])
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "authority-required" })
    expect(convergence(rows).reason).toContain("structural")
  })

  it("reports all structural triggers together", () => {
    const rows = progress([
      record(1, [open("a", "critical")]),
      record(2, [open("b", "medium")]),
      record(3, [{ ...open("c", "nit"), evidence: "origin: resolver-edit" }]),
    ])
    const decision = convergence(rows)
    expect(decision.reason).toContain("resolver-edit")
    expect(decision.reason).toContain("whack-a-mole")
  })

  it("stops on a plateau", () => {
    const decision = convergence(progress([record(1, [open("a", "high")]), record(2, [open("b", "high")])]))
    expect(decision).toMatchObject({ converged: false, stop: "plateau" })
  })

  it("stops on an increase", () => {
    const decision = convergence(
      progress([record(1, [open("a", "high")]), record(2, [open("a", "high"), open("b", "critical")])]),
    )
    expect(decision).toMatchObject({ converged: false, stop: "non-converging" })
  })
})

describe("review scope", () => {
  it("compares a scoped round with the latest earlier round of the same scope", () => {
    const rows = progress([scoped(1, "full", nits(100)), scoped(2, "delta", nits(10)), scoped(3, "full", nits(40))])
    expect(rows[2]).toMatchObject({ scope: "full", base: 1, shares: { old: 0.4, induced: 0, missed: 0 } })
    expect(convergence(rows)).toMatchObject({ converged: true, stop: "converged" })
    expect(convergence(rows).reason).toContain("100 -> 40 (full, vs round 1)")
  })

  it("reads a scoped round without an earlier round of its scope as a baseline", () => {
    const rows = progress([scoped(1, "full", nits(100)), scoped(2, "delta", nits(30))])
    expect(rows[1]?.base).toBeUndefined()
    expect(rows[1]?.shares).toBeUndefined()
    const decision = convergence(rows)
    expect(decision).toMatchObject({ converged: false })
    expect(decision.stop).toBeUndefined()
    expect(decision.reason).toContain("baseline for delta scope")
  })

  it("stops on consecutive slow readings of one scope across an interleaved delta round", () => {
    const rows = progress([
      scoped(1, "full", nits(100)),
      scoped(2, "full", nits(60)),
      scoped(3, "delta", nits(20)),
      scoped(4, "full", nits(40)),
    ])
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "slow" })
    expect(convergence(rows).reason).toContain("60 -> 40 (full, vs round 2)")
  })

  it("does not chain slow readings of different scopes", () => {
    const rows = progress([
      scoped(1, "full", nits(100)),
      scoped(2, "delta", nits(50)),
      scoped(3, "full", nits(60)),
      scoped(4, "delta", nits(30)),
    ])
    const decision = convergence(rows)
    expect(decision.stop).toBeUndefined()
    expect(decision).toMatchObject({ converged: false })
    expect(decision.reason).toContain("slow 50 -> 30 (delta, vs round 2)")
  })

  it.each([
    [
      "a delta round after a full round",
      [
        scoped(1, "full", [open("a", "high")]),
        scoped(2, "delta", [{ ...open("b", "nit"), evidence: "origin: resolver-edit" }]),
      ],
    ],
    [
      "a full round after a delta round",
      [
        scoped(1, "full", [open("a", "high")]),
        scoped(2, "delta", [open("a", "high")]),
        scoped(3, "full", [{ ...open("b", "nit"), evidence: "origin: resolver-edit" }]),
      ],
    ],
  ])("stops on a resolver regression in %s", (_, ledger) => {
    const decision = convergence(progress(ledger))
    expect(decision).toMatchObject({ converged: false, stop: "authority-required" })
    expect(decision.reason).toContain("resolver-edit regression")
  })

  it("detects consecutive all-new rounds across scopes", () => {
    const rows = progress([
      scoped(1, "full", [open("a", "critical")]),
      scoped(2, "delta", [open("b", "medium")]),
      scoped(3, "full", [open("c", "nit")]),
    ])
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "authority-required" })
    expect(convergence(rows).reason).toContain("whack-a-mole")
  })

  it("leaves a clean delta round unconfirmed until a clean full round follows", () => {
    const history = [scoped(1, "full", [open("a", "high")]), scoped(2, "delta", [fixed("a", "high")])]
    const unconfirmed = convergence(progress(history))
    expect(unconfirmed).toMatchObject({ converged: false })
    expect(unconfirmed.stop).toBeUndefined()
    expect(unconfirmed.reason).toMatch(/^delta-unconfirmed: /)
    const confirmed = convergence(progress([...history, scoped(3, "full", [fixed("a", "high")])]))
    expect(confirmed).toMatchObject({ converged: true, stop: "converged" })
  })

  it("never converges on a halving delta round", () => {
    const rows = progress([scoped(1, "full", nits(100)), scoped(2, "delta", nits(40)), scoped(3, "delta", nits(10))])
    const decision = convergence(rows)
    expect(decision).toMatchObject({ converged: false })
    expect(decision.stop).toBeUndefined()
    expect(decision.reason).toContain("40 -> 10 (delta, vs round 2)")
    expect(decision.reason).toContain("full round")
  })

  it("stops on a plateau between delta rounds", () => {
    const rows = progress([scoped(1, "full", nits(100)), scoped(2, "delta", nits(40)), scoped(3, "delta", nits(40))])
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "plateau" })
  })

  it("keeps the scope of a round whose terminal marker omits it", () => {
    const history = [scoped(1, "full", [open("a", "high")]), scoped(2, "delta", [fixed("a", "high")])]
    const marked = [...history, record(2, [fixed("a", "high")], "authority-required")]
    expect(latestPerRound(marked)[1]).toMatchObject({ scope: "delta", stop_reason: "authority-required" })
    expect(convergence(progress(marked)).reason).toMatch(/^delta-unconfirmed: /)
    const corrected = [...history, scoped(2, "full", [fixed("a", "high")])]
    expect(latestPerRound(corrected)[1]?.scope).toBe("full")
  })

  it("rejects an unknown review scope", () => {
    const ledger = [scoped(1, "full", nits(2)), { ...record(2, nits(1)), scope: "partial" as LoopScope }]
    expect(() => progress(ledger)).toThrow("invalid-loop-scope: round 2")
  })

  it("names the scope and comparable round in each scoped shares line", () => {
    const table = renderProgressTable(
      progress([scoped(1, "full", nits(100)), scoped(2, "delta", nits(10)), scoped(3, "full", nits(40))]),
    )
    expect(table.split("\n")[2]).toBe("| 1 | 0 + 0 | 0 + 0 | 0 + 0 | 0 + 0 | 0 + 0 | 0 + 100 | 100 |")
    expect(table).toContain("Shares round 1 (full, baseline): no previous open count; plateau-kind: none")
    expect(table).toContain("Shares round 2 (delta, baseline): no previous open count; plateau-kind: stuck")
    expect(table).toContain("Shares round 3 (full, vs round 1): OLD 40%, INDUCED 0%, MISSED 0%; plateau-kind: stuck")
    expect(table).toContain("latest earlier round of the same scope")
  })

  it("replays delta rounds between full rounds against the earlier full round", () => {
    const rows = progress([
      scoped(1, "full", nits(589)),
      scoped(2, "full", nits(523)),
      scoped(3, "delta", nits(98)),
      scoped(4, "delta", nits(12)),
      scoped(5, "full", nits(318)),
    ])
    expect(rows.map((row) => row.base)).toEqual([undefined, 1, undefined, 3, 2])
    expect(convergence(rows.slice(0, 2)).reason).toContain("slow 589 -> 523 (full, vs round 1)")
    const decision = convergence(rows)
    expect(decision).toMatchObject({ converged: false, stop: "slow" })
    expect(decision.reason).toContain("523 -> 318 (full, vs round 2)")
    expect(renderProgressTable(rows)).toContain("Shares round 5 (full, vs round 2): OLD 60.8%")
  })

  it("compares unscoped rounds with the immediately previous round", () => {
    const rows = progress([
      record(1, nits(589)),
      record(2, nits(523)),
      record(3, nits(98)),
      record(4, nits(12)),
      record(5, nits(318)),
    ])
    expect(rows.every((row) => row.scope === undefined && row.base === undefined)).toBe(true)
    expect(rows[4]?.shares?.old).toBe(318 / 12)
    expect(convergence(rows)).toMatchObject({ converged: false, stop: "non-converging" })
    expect(convergence(rows).reason).toBe("weight rose from 12 to 318")
    expect(renderProgressTable(rows)).toContain("Shares round 5: OLD")
    expect(renderProgressTable(rows)).not.toContain("same scope")
  })

  describe("through rig_loop", () => {
    const entries = {
      found: "src/a.ts line 12 dereferences a value that can be null",
      evidence: "calling run() with an empty input throws a TypeError",
      why: "every caller that passes an empty input crashes",
    }
    const finding = { signature: "src/a.ts:null-deref", severity: "high", status: "open", ...entries } as const

    async function started() {
      const project = Project.withCommit()
      project.write("src/a.ts", "export const a = 2\n")
      const harness = await createHarness(project, { gates: ["true"] })
      const run = await harness.call("rig_evidence", { action: "start", skill: "rig-challenge", paths: ["src"] })
      const ledger = project.path(`.opencode-rig/runs/rig-challenge/${run.metadata.run_id}/loop.jsonl`)
      const call = (action: string, extra: Record<string, unknown>) =>
        harness.call("rig_loop", { action, reviewer: "rig-challenger", ...extra })
      return { ledger, call }
    }

    it("records the declared scope and needs a full round after a clean delta round", async () => {
      const { ledger, call } = await started()
      await call("start", { scope: "full", findings: [finding] })
      const closed = { ...finding, status: "fixed" }
      const delta = await call("append", { scope: "delta", findings: [closed] })
      expect(delta.metadata.converged).toBe(false)
      expect(delta.content).toContain("delta-unconfirmed")
      expect(delta.content).toContain("Shares round 2 (delta, baseline)")
      await expect(call("finalize", { stop_reason: "converged" })).rejects.toThrow("delta-unconfirmed")
      const full = await call("append", { scope: "full", findings: [closed] })
      expect(full.metadata.converged).toBe(true)
      await call("finalize", { stop_reason: "converged" })
      expect(readLoop(ledger).map((row) => row.scope)).toEqual(["full", "delta", "full", undefined])
      expect(latestPerRound(readLoop(ledger)).map((row) => row.scope)).toEqual(["full", "delta", "full"])
    })

    it("keeps rounds without a scope unscoped", async () => {
      const { ledger, call } = await started()
      await call("start", { findings: [finding] })
      await call("append", { findings: [{ ...finding, status: "fixed" }] })
      expect(readLoop(ledger).every((row) => !("scope" in row))).toBe(true)
    })

    it("rejects an unknown scope without writing the round", async () => {
      const { ledger, call } = await started()
      await expect(call("start", { scope: "partial", findings: [finding] })).rejects.toThrow("invalid-loop-scope")
      expect(readLoop(ledger)).toEqual([])
    })
  })

  it("refuses a ledger that mixes scoped and unscoped rounds", () => {
    expect(() => progress([record(1, nits(100)), scoped(2, "full", nits(10)), record(3, nits(40))])).toThrow(
      "loop-scope-mixed",
    )
    expect(() => progress([scoped(1, "delta", nits(0)), record(2, nits(0))])).toThrow("loop-scope-mixed")
  })
})

describe("long-unresolved findings", () => {
  const entry = (evidence: string) => ({ found: "a null value is read", evidence, why: "an empty input crashes" })
  const leak = (extra: Partial<LoopFinding> = {}): LoopFinding => ({
    signature: "leak",
    severity: "high",
    status: "open",
    ...entry("invariant: guard holds\nclass: leftover\ncomponent: teardown\norigin: earlier-snapshot"),
    ...extra,
  })

  /** Write one linked run per entry and return the ledger path and rounds of the last. */
  function chain(...runs: readonly (readonly (readonly LoopFinding[])[])[]) {
    const project = Project.withCommit()
    let path = ""
    let rows: LoopRecord[] = []
    for (const [index, rounds] of runs.entries()) {
      const id = `run-${index + 1}`
      const folder = `.opencode-rig/runs/rig-challenge/${id}`
      rows = rounds.map((findings, position) => ({
        ...record(position + 1, findings),
        schema: LOOP_SCHEMA,
        run_id: id,
      }))
      project.write(`${folder}/loop.jsonl`, rows.map((row) => JSON.stringify(row) + "\n").join(""))
      if (index > 0) {
        const decision = { event: "decision", run_id: id, text: `replacement-run: run-${index}` }
        project.write(`${folder}/journal.jsonl`, JSON.stringify(decision) + "\n")
      }
      path = project.path(`${folder}/loop.jsonl`)
    }
    return { path, rows, report: () => longUnresolved(path, rows) }
  }

  it("counts open rounds over every linked run, oldest first", () => {
    const { report } = chain([[leak()]], [[leak()]], [[leak()]])
    expect(report()).toEqual({
      findings: [
        {
          signature: "leak",
          severity: "high",
          group: "leftover@teardown",
          rounds: [
            { run_id: "run-1", round: 1 },
            { run_id: "run-2", round: 1 },
            { run_id: "run-3", round: 1 },
          ],
        },
      ],
      runs: ["run-1", "run-2", "run-3"],
    })
  })

  it("names nothing before the third open round", () => {
    const { report } = chain([[leak()]], [[leak()]])
    expect(report().findings).toEqual([])
    expect(renderLongUnresolved(report())).toBe("Long-unresolved: none.")
  })

  it.each([
    ["a new signature with the same invariant", leak({ signature: "reworded" }), ["reworded"]],
    [
      "another invariant of the same class and component",
      leak({ signature: "other", ...entry("invariant: scope holds\nclass: leftover\ncomponent: teardown") }),
      [],
    ],
    ["a finding that is low now", leak({ severity: "low" }), []],
    ["a finding that is closed now", leak({ status: "fixed" }), []],
  ])("judges the latest round: %s", (_name, latest, expected) => {
    const { report } = chain([[leak()]], [[leak()]], [[leak()]], [[latest]])
    expect(report().findings.map((finding) => finding.signature)).toEqual(expected)
  })

  it("adds no age for a round that recorded the finding fixed", () => {
    const { report } = chain([[leak()]], [[leak({ status: "fixed" })]], [[leak()]])
    expect(report().findings).toEqual([])
  })

  it("puts the heaviest history first", () => {
    const old = { ...leak({ signature: "old", severity: "medium" as const }), ...entry("invariant: order holds") }
    const { report } = chain([[old, leak()]], [[old, leak()]], [[old, leak()]])
    expect(report().findings.map((finding) => finding.signature)).toEqual(["leak", "old"])
  })

  it.each([
    ["a missing run", "replacement-run: run-9"],
    ["a run that names itself back", "replacement-run: run-2"],
  ])("still reports what it can read and says so: %s", (_name, text) => {
    const { path, rows } = chain([[leak()]], [[leak()], [leak()], [leak()]])
    const first = path.replace("run-2", "run-1").replace("loop.jsonl", "journal.jsonl")
    writeFileSync(first, JSON.stringify({ event: "decision", run_id: "run-1", text }) + "\n")
    const report = longUnresolved(path, rows)
    expect(report.findings.map((finding) => finding.rounds.length)).toEqual([4])
    expect(report.incomplete).toBeTruthy()
    expect(renderLongUnresolved(report)).toContain("count them by hand")
  })

  it("prints the report on a replacement baseline, a new round and a read", async () => {
    const project = Project.withCommit()
    project.write("src/a.ts", "export const a = 2\n")
    const harness = await createHarness(project, { gates: ["true"] })
    const begin = () => harness.call("rig_evidence", { action: "start", skill: "rig-challenge", paths: ["src"] })
    const call = (action: string, extra: Record<string, unknown>) =>
      harness.call("rig_loop", { action, reviewer: "rig-challenger", ...extra })
    const stopped = await begin()
    expect((await call("start", { findings: [leak()] })).content).toContain("Long-unresolved: none.")
    await call("append", { findings: [leak()] })
    await call("finalize", { stop_reason: "plateau" })
    await begin()
    await harness.call("rig_evidence", {
      action: "record",
      decision: `replacement-run: ${stopped.metadata.run_id}`,
    })
    const baseline = await call("start", { findings: [leak()] })
    expect(baseline.content).toContain("- leak (high) [leftover@teardown]: open in 3 rounds:")
    const next = await call("append", { findings: [leak({ severity: "medium" })] })
    expect(next.content).toContain("- leak (medium) [leftover@teardown]: open in 4 rounds:")
    expect((await call("read", {})).content).toContain("open in 4 rounds:")
  })
})
