/** Append-only delegation ledger: privacy, append integrity, redaction caps, ignore precondition. */
import { execFileSync } from "node:child_process"
import { mkdtempSync, readFileSync, rmSync, statSync, writeFileSync, mkdirSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterEach, describe, expect, it } from "vitest"
import {
  SUMMARY_LIMIT,
  appendDelegationOutcome,
  appendDelegationRecord,
  assertArtifactRootIgnored,
  ledgerPath,
  readDelegationRecords,
  reportPath,
  writeDelegationReport,
  type DelegationRecordInput,
} from "../../../src/delegation-ledger.ts"

// NTFS has no POSIX owner-only mode; Node reports 0o666 for any writable file there.
const PRIVATE_MODE = process.platform === "win32" ? 0o666 : 0o600

const dirs: string[] = []
function tempRoot(): string {
  const dir = mkdtempSync(join(tmpdir(), "rig-ledger-"))
  dirs.push(dir)
  return dir
}
afterEach(() => {
  for (const dir of dirs.splice(0)) rmSync(dir, { recursive: true, force: true })
})

function record(overrides: Partial<DelegationRecordInput> = {}): DelegationRecordInput {
  return {
    delegation_id: "d1",
    run_id: "r1",
    role: "rig-builder",
    model: "opencode/hy4-flash-free",
    task_class: "mechanical",
    task_summary: "do a thing",
    owned_paths: ["src/a.ts"],
    acceptance_check: "tests green",
    outcome: "pass",
    ...overrides,
  }
}

function gitRepo(ignore: boolean): { projectRoot: string; artifactRoot: string } {
  const projectRoot = tempRoot()
  execFileSync("git", ["init", "-q"], { cwd: projectRoot })
  if (ignore) writeFileSync(join(projectRoot, ".gitignore"), ".opencode-rig/\n")
  return { projectRoot, artifactRoot: join(projectRoot, ".opencode-rig") }
}

describe("append integrity and privacy", () => {
  it("append preserves prior bytes and creates a 0600 ledger", () => {
    const root = tempRoot()
    appendDelegationRecord(root, record({ delegation_id: "d1" }))
    const first = readFileSync(ledgerPath(root), "utf8")
    appendDelegationRecord(root, record({ delegation_id: "d2" }))
    const second = readFileSync(ledgerPath(root), "utf8")
    expect(second.startsWith(first)).toBe(true)
    expect(statSync(ledgerPath(root)).mode & 0o777).toBe(PRIVATE_MODE)
  })

  it("caps the summary but keeps the report untruncated", () => {
    const root = tempRoot()
    const long = "x".repeat(SUMMARY_LIMIT + 200)
    const rec = appendDelegationRecord(root, record({ task_summary: long }))
    expect(rec.task_summary).toHaveLength(SUMMARY_LIMIT)
    expect(SUMMARY_LIMIT).toBe(500)
    const body = `secret ghp_${"a".repeat(24)} body ${"y".repeat(5000)} tail-marker`
    const path = writeDelegationReport(root, "d1", body)
    const stored = readFileSync(path, "utf8")
    expect(stored.length).toBeGreaterThan(5000)
    expect(stored).toContain("tail-marker")
    expect(stored).not.toContain("ghp_")
    expect(statSync(path).mode & 0o777).toBe(PRIVATE_MODE)
  })

  it("report write never overwrites (wx) and rejects id traversal", () => {
    const root = tempRoot()
    writeDelegationReport(root, "d1", "first")
    expect(() => writeDelegationReport(root, "d1", "second")).toThrow(/EEXIST/)
    expect(() => writeDelegationReport(root, "../evil", "x")).toThrow(/invalid delegation id/)
    expect(readFileSync(reportPath(root, "d1"), "utf8")).toBe("first")
  })

  it("rejects traversal, nested and hidden report ids", () => {
    const root = tempRoot()
    for (const id of ["../evil", "a/b", "..", ".hidden"]) {
      expect(() => reportPath(root, id)).toThrow(/invalid delegation id/)
    }
  })
})

describe("read and last-outcome-per-id", () => {
  it("missing ledger reads empty", () => {
    expect(readDelegationRecords(tempRoot())).toEqual({ entries: [], skipped: 0, orphaned: 0 })
  })

  it("skips malformed lines and counts orphans", () => {
    const root = tempRoot()
    appendDelegationRecord(root, record({ delegation_id: "d1" }))
    const path = ledgerPath(root)
    writeFileSync(path, `${readFileSync(path, "utf8")}not json\n`)
    appendDelegationOutcome(root, { delegation_id: "ghost", run_id: "r1", outcome: "fail" })
    const read = readDelegationRecords(root)
    expect(read.skipped).toBe(1)
    expect(read.orphaned).toBe(1)
    expect(read.entries).toHaveLength(1)
  })

  it("the last outcome correction wins per delegation id", () => {
    const root = tempRoot()
    appendDelegationRecord(root, record({ delegation_id: "d1", outcome: "fail" }))
    appendDelegationOutcome(root, { delegation_id: "d1", run_id: "r1", outcome: "pass" })
    const entry = readDelegationRecords(root).entries[0]!
    expect(entry.delegation.outcome).toBe("fail")
    expect(entry.outcome?.outcome).toBe("pass")
    expect(entry.last.outcome).toBe("pass")
  })
})

describe("git-ignore precondition", () => {
  it("refuses a proven non-ignored work tree", () => {
    const { projectRoot, artifactRoot } = gitRepo(false)
    expect(() => assertArtifactRootIgnored(projectRoot, artifactRoot)).toThrow(/refuses to write/)
    expect(() => assertArtifactRootIgnored(projectRoot, artifactRoot)).toThrow(/gitignore/)
  })

  it("passes when the artifact root is ignored", () => {
    const { projectRoot, artifactRoot } = gitRepo(true)
    expect(() => assertArtifactRootIgnored(projectRoot, artifactRoot)).not.toThrow()
  })

  it("proceeds for a non-repository root (no staging surface)", () => {
    const projectRoot = tempRoot()
    expect(() => assertArtifactRootIgnored(projectRoot, join(projectRoot, ".opencode-rig"))).not.toThrow()
  })
})
