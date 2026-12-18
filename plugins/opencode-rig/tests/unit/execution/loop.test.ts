import { describe, expect, it } from "vitest"
import {
  convergence,
  latestPerRound,
  latestRecord,
  LOOP_SCHEMA,
  progress,
  renderProgressTable,
  score,
  WEIGHTS,
  type LoopFinding,
  type LoopRecord,
} from "../../../src/loop.ts"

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
