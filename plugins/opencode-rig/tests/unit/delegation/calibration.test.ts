/** Calibration: acceptance rates, sample gating, reroute/remove thresholds, proposal-only writes. */
import { execFileSync } from "node:child_process"
import { mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterEach, describe, expect, it } from "vitest"
import {
  DEFAULT_MIN_SAMPLES,
  REMOVE_BLOCKED_MINIMUM,
  REROUTE_MARGIN,
  buildCalibration,
  calibrate,
} from "../../../src/calibration.ts"
import {
  appendDelegationOutcome,
  appendDelegationRecord,
  readDelegationRecords,
} from "../../../src/delegation-ledger.ts"

// NTFS has no POSIX owner-only mode; Node reports 0o666 for any writable file there.
const PRIVATE_MODE = process.platform === "win32" ? 0o666 : 0o600

const dirs: string[] = []
function root(): string {
  const dir = mkdtempSync(join(tmpdir(), "rig-cal-"))
  dirs.push(dir)
  return dir
}
afterEach(() => {
  for (const dir of dirs.splice(0)) rmSync(dir, { recursive: true, force: true })
})

let seq = 0
function add(
  artifactRoot: string,
  model: string,
  taskClass: string,
  outcome: "pass" | "fail" | "blocked",
  ts?: string,
): void {
  seq += 1
  appendDelegationRecord(artifactRoot, {
    delegation_id: `d${seq}`,
    run_id: "r1",
    role: "rig-builder",
    model,
    task_class: taskClass,
    task_summary: "t",
    owned_paths: ["src/a.ts"],
    acceptance_check: "c",
    outcome,
    ts,
  })
}

const FREE = "opencode/hy4-flash-free"
const PAID = "opencode-go/deepseek-v4.1-flash"
const ROSTER = [FREE, PAID, "opencode-go/deepseek-v4-pro"]

describe("buildCalibration", () => {
  it("computes per-model acceptance rates", () => {
    const r = root()
    for (let i = 0; i < 3; i += 1) add(r, FREE, "mechanical", "pass")
    add(r, FREE, "mechanical", "fail")
    const proposal = buildCalibration(readDelegationRecords(r), { roster: ROSTER })
    const model = proposal.models.find((m) => m.model === FREE)!
    expect(model.n).toBe(4)
    expect(model.acceptance_rate).toBeCloseTo(0.75)
  })

  it("gates reportability at min_samples", () => {
    const r = root()
    add(r, FREE, "mechanical", "pass")
    add(r, FREE, "mechanical", "pass")
    const proposal = buildCalibration(readDelegationRecords(r), { roster: ROSTER })
    expect(proposal.min_samples).toBe(DEFAULT_MIN_SAMPLES)
    const item = proposal.proposals.find((p) => p.model === FREE)
    expect(item?.action).toBe("insufficient evidence")
  })

  it("the last outcome correction overrides the identity outcome", () => {
    const r = root()
    for (let i = 0; i < 3; i += 1) {
      add(r, FREE, "mechanical", "fail")
      appendDelegationOutcome(r, { delegation_id: `d${seq}`, run_id: "r1", outcome: "pass" })
    }
    const model = buildCalibration(readDelegationRecords(r), { roster: ROSTER }).models.find((m) => m.model === FREE)!
    expect(model.pass).toBe(3)
    expect(model.acceptance_rate).toBe(1)
  })

  it("removes a model with zero passes and >=3 blocked", () => {
    const r = root()
    for (let i = 0; i < 3; i += 1) add(r, PAID, "mechanical", "blocked")
    const proposal = buildCalibration(readDelegationRecords(r), { roster: ROSTER })
    const removal = proposal.proposals.find((p) => p.model === PAID && p.action === "remove")
    expect(REMOVE_BLOCKED_MINIMUM).toBe(3)
    expect(removal).toMatchObject({
      action: "remove",
      task_class: null,
      acceptance_rate: 0,
      replacement_roster: [FREE, "opencode-go/deepseek-v4-pro"],
    })
  })

  it("keeps a model that has a pass or fewer than three blocked outcomes", () => {
    const withPass = root()
    add(withPass, PAID, "mechanical", "pass")
    add(withPass, PAID, "mechanical", "blocked")
    add(withPass, PAID, "mechanical", "blocked")
    expect(
      buildCalibration(readDelegationRecords(withPass), { roster: ROSTER }).proposals.filter(
        (p) => p.action === "remove",
      ),
    ).toHaveLength(0)

    const fewBlocked = root()
    add(fewBlocked, PAID, "mechanical", "blocked")
    add(fewBlocked, PAID, "mechanical", "blocked")
    add(fewBlocked, PAID, "mechanical", "fail")
    expect(
      buildCalibration(readDelegationRecords(fewBlocked), { roster: ROSTER }).proposals.filter(
        (p) => p.action === "remove",
      ),
    ).toHaveLength(0)
  })

  it("proposes a reroute only when the lead reaches the 20-point margin", () => {
    const r = root()
    for (let i = 0; i < 5; i += 1) {
      add(r, FREE, "mechanical", i === 0 ? "pass" : "fail")
      add(r, PAID, "mechanical", i < 4 ? "pass" : "fail")
    }
    const proposal = buildCalibration(readDelegationRecords(r), { roster: ROSTER })
    expect(REROUTE_MARGIN).toBe(0.2)
    const reroute = proposal.proposals.find((p) => p.action === "reroute")
    expect(reroute).toMatchObject({
      model: FREE,
      task_class: "mechanical",
      recommended_model: PAID,
      acceptance_rate: 0.2,
      recommended_rate: 0.8,
    })
    expect(reroute?.replacement_roster?.[0]).toBe(PAID)
    expect(proposal.classes.find((c) => c.task_class === "mechanical")?.best_model).toBe(PAID)
  })

  it("keeps the routing model when no alternative clears the margin", () => {
    const r = root()
    for (let i = 0; i < 4; i += 1) {
      add(r, FREE, "mechanical", "pass")
      add(r, PAID, "mechanical", i < 2 ? "pass" : "fail")
    }
    const proposal = buildCalibration(readDelegationRecords(r), { roster: ROSTER })
    expect(proposal.proposals).toEqual([
      expect.objectContaining({ action: "keep", model: FREE, task_class: "mechanical" }),
    ])
    expect(proposal.proposals[0]?.reason).toMatch(/no alternative leads by 20\.0 points/)
  })

  it("reports an unknown task class instead of routing it", () => {
    const r = root()
    for (let i = 0; i < 3; i += 1) add(r, FREE, "novel", "pass")
    const proposal = buildCalibration(readDelegationRecords(r), { roster: ROSTER })
    expect(proposal.classes[0]).toMatchObject({ task_class: "novel", routing_model: null })
    expect(proposal.proposals[0]).toMatchObject({ action: "insufficient evidence", task_class: "novel" })
    expect(proposal.proposals[0]?.reason).toMatch(/unknown task class 'novel'/)
  })

  it("computes token and cost medians from the samples that carry them", () => {
    const r = root()
    const tokens = (input: number) => ({ input, output: 0, reasoning: 0, cache_read: 0, cache_write: 0 })
    appendDelegationRecord(r, {
      delegation_id: "median-1",
      run_id: "r1",
      role: "rig-builder",
      model: FREE,
      task_class: "mechanical",
      task_summary: "t",
      owned_paths: ["src/a.ts"],
      acceptance_check: "c",
      outcome: "pass",
      tokens: tokens(20),
      cost_usd: 0.1,
    })
    appendDelegationRecord(r, {
      delegation_id: "median-2",
      run_id: "r1",
      role: "rig-builder",
      model: FREE,
      task_class: "mechanical",
      task_summary: "t",
      owned_paths: ["src/a.ts"],
      acceptance_check: "c",
      outcome: "fail",
      tokens: tokens(40),
      cost_usd: 0.3,
    })
    appendDelegationRecord(r, {
      delegation_id: "median-3",
      run_id: "r1",
      role: "rig-builder",
      model: FREE,
      task_class: "mechanical",
      task_summary: "t",
      owned_paths: ["src/a.ts"],
      acceptance_check: "c",
      outcome: "blocked",
      tokens: tokens(60),
    })
    const model = buildCalibration(readDelegationRecords(r), { roster: ROSTER }).models.find((m) => m.model === FREE)!
    expect(model.tokens_median).toBe(40)
    expect(model.cost_usd_median).toBe(0.2)
    expect(model.classes[0]).toMatchObject({ n: 3, pass: 1, fail: 1, blocked: 1, acceptance_rate: 1 / 3 })
  })

  it("honors the since window", () => {
    const r = root()
    add(r, FREE, "mechanical", "pass", "2020-01-01T00:00:00Z")
    add(r, FREE, "mechanical", "pass", "2026-01-01T00:00:00Z")
    const proposal = buildCalibration(readDelegationRecords(r), { roster: ROSTER, since: "2025-01-01T00:00:00Z" })
    const model = proposal.models.find((m) => m.model === FREE)
    expect(model?.n ?? 0).toBe(1)
  })
})

describe("calibrate (proposal-only)", () => {
  it("writes proposal artifacts and never touches configuration", () => {
    const r = root()
    for (let i = 0; i < 3; i += 1) add(r, FREE, "mechanical", "pass")
    const config = join(r, "opencode.jsonc")
    writeFileSync(config, '{ "plugins": [] }\n')
    const before = readFileSync(config, "utf8")
    const result = calibrate({ artifactRoot: r, roster: ROSTER, now: "2026-01-01T00:00:00Z" })
    expect(result.proposal.schema).toBe(1)
    expect(readFileSync(result.json_path, "utf8")).toContain("proposal")
    expect(readFileSync(config, "utf8")).toBe(before)
  })

  it("writes deterministic private filenames with a stable proposal schema", () => {
    const r = root()
    for (let i = 0; i < 3; i += 1) add(r, FREE, "mechanical", i === 0 ? "pass" : "fail")
    const roster = [...ROSTER]
    const rosterSnapshot = [...roster]
    const ledgerBefore = readFileSync(join(r, "delegation", "delegations.jsonl"))
    const now = "2026-11-30T10:15:00.000Z"
    const first = calibrate({ artifactRoot: r, roster, now })
    expect(first.json_path).toBe(join(r, "delegation", "calibration-20261130T101500Z.json"))
    expect(first.markdown_path).toBe(join(r, "delegation", "calibration-20261130T101500Z.md"))
    expect(statSync(first.json_path).mode & 0o777).toBe(PRIVATE_MODE)
    expect(statSync(first.markdown_path).mode & 0o777).toBe(PRIVATE_MODE)

    const proposal = JSON.parse(readFileSync(first.json_path, "utf8"))
    expect(proposal).toMatchObject({ schema: 1, generated_at: now, min_samples: 3, skipped: 0, orphaned: 0 })
    expect(Array.isArray(proposal.models)).toBe(true)
    expect(Array.isArray(proposal.classes)).toBe(true)
    expect(Array.isArray(proposal.proposals)).toBe(true)
    expect(Array.isArray(proposal.notes)).toBe(true)
    expect(proposal.window.records).toBe(3)
    expect(readFileSync(first.markdown_path, "utf8")).toContain("# Delegation calibration proposal")
    expect(first.summary).toContain("proposal:")

    const second = calibrate({ artifactRoot: r, roster, now })
    expect(second.json_path).toBe(first.json_path)
    expect(second.markdown_path).toBe(first.markdown_path)
    expect(roster).toEqual(rosterSnapshot)
    expect(readFileSync(join(r, "delegation", "delegations.jsonl"))).toEqual(ledgerBefore)
  })

  it("refuses a non-ignored artifact root before writing a proposal", () => {
    const r = root()
    execFileSync("git", ["init", "-q"], { cwd: r, stdio: ["ignore", "pipe", "pipe"] })
    expect(() => calibrate({ artifactRoot: join(r, ".opencode-rig"), projectRoot: r })).toThrow(
      /delegation ledger refuses to write/,
    )
    expect(() => statSync(join(r, ".opencode-rig", "delegation"))).toThrow()
  })
})
