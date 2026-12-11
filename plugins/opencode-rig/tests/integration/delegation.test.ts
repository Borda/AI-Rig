import { describe, expect, it } from "vitest"
import { readFileSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import { Project, createHarness } from "../helpers/harness.ts"
import { appendDelegationRecord, readDelegationRecords } from "../../src/delegation-ledger.ts"

function changedProject(): Project {
  const project = Project.withCommit({ "src/a.ts": "export const a = 1\n" })
  project.write("src/a.ts", "export const a = 2\n")
  project.write(".gitignore", ".opencode-rig/\n")
  return project
}

function envelopeText(status = "pass"): string {
  return `did the work\n\n\`\`\`envelope\nstatus: ${status}\nacceptance: tests green\nevidence: 10 pass\nchanged: src/a.ts\n\`\`\`\n`
}

describe("rig_delegation integration", () => {
  it("passes a roster model to session.create as a Model.Ref, including variant", async () => {
    const project = changedProject()
    const harness = await createHarness(project, { delegationRoster: ["opencode/hy4-flash-free#high"] })
    const creates: any[] = []
    harness.ctx.session.create = async (input: any) => {
      creates.push(input)
      return { id: `child-${creates.length}` }
    }
    harness.childReply = envelopeText()
    await harness.call("rig_delegation", {
      action: "delegate",
      role: "rig-auditor",
      task: "Inspect",
      task_class: "mechanical",
      acceptance_check: "tests green",
      model: "opencode/hy4-flash-free#high",
      read_only: true,
      paths: ["src"],
    })
    expect(creates[0]).toMatchObject({ model: { providerID: "opencode", id: "hy4-flash-free", variant: "high" } })
  })

  it("creates the child without a model field when the roster is empty (inherit)", async () => {
    const project = changedProject()
    const harness = await createHarness(project, { delegationRoster: [] })
    const creates: any[] = []
    harness.ctx.session.create = async (input: any) => {
      creates.push(input)
      return { id: `child-${creates.length}` }
    }
    harness.childReply = envelopeText()
    await harness.call("rig_delegation", {
      action: "delegate",
      role: "rig-auditor",
      task: "Inspect",
      task_class: "mechanical",
      acceptance_check: "tests green",
      read_only: true,
      paths: ["src"],
    })
    expect(creates[0]).not.toHaveProperty("model")
  })

  it("adds an acceptance envelope section only for delegation, not rig_dispatch", async () => {
    const project = changedProject()
    const harness = await createHarness(project)
    const before = harness.childPrompts.length
    harness.childReply = envelopeText()
    await harness.call("rig_delegation", {
      action: "delegate",
      role: "rig-auditor",
      task: "Inspect",
      task_class: "mechanical",
      acceptance_check: "tests green",
      read_only: true,
      paths: ["src"],
    })
    const delegationPrompt = harness.childPrompts[before]?.text ?? ""
    expect(delegationPrompt).toContain("## Acceptance")
    expect(delegationPrompt).toContain("envelope")

    const beforeDispatch = harness.childPrompts.length
    harness.childReply = "the child reports a concrete result"
    await harness.call("rig_dispatch", { role: "rig-auditor", task: "Review", paths: ["src"] })
    const dispatchPrompt = harness.childPrompts[beforeDispatch]?.text ?? ""
    expect(dispatchPrompt).not.toContain("## Acceptance")
  })

  it("parses a trailing-block envelope when an earlier filled example is present", async () => {
    const project = changedProject()
    const harness = await createHarness(project)
    harness.childReply =
      "```envelope\nstatus: pass\n```\nmore prose\n\nstatus: fail\nacceptance: real\nevidence: check failed"
    const result = await harness.call("rig_delegation", {
      action: "delegate",
      role: "rig-auditor",
      task: "Inspect",
      task_class: "mechanical",
      acceptance_check: "tests green",
      read_only: true,
      paths: ["src"],
    })
    expect(result.content).toContain("status: fail")
  })

  it("sums usage from assistant messages", async () => {
    const project = changedProject()
    const harness = await createHarness(project)
    harness.childReply = envelopeText()
    harness.ctx.session.context = async () => [
      {
        info: {
          role: "assistant",
          tokens: { input: 10, output: 5, reasoning: 2, cache: { read: 1, write: 3 } },
          cost: 0.01,
        },
        parts: [{ type: "text", text: envelopeText() }],
      },
      {
        info: {
          role: "assistant",
          tokens: { input: 1, output: 2, reasoning: 0, cache: { read: 0, write: 0 } },
          cost: 0.002,
        },
        parts: [{ type: "text", text: "" }],
      },
    ]
    const result = await harness.call("rig_delegation", {
      action: "delegate",
      role: "rig-auditor",
      task: "Inspect",
      task_class: "mechanical",
      acceptance_check: "tests green",
      read_only: true,
      paths: ["src"],
    })
    expect(result.content).toContain("usage: 11 in / 7 out / 2 reasoning tokens")
    expect(result.content).toContain("cost $0.012")
  })

  it("delegate writes a compact envelope, ledger record, and report", async () => {
    const project = changedProject()
    const harness = await createHarness(project)
    harness.childReply = envelopeText()
    const result = await harness.call("rig_delegation", {
      action: "delegate",
      role: "rig-auditor",
      task: "Inspect",
      task_class: "mechanical",
      acceptance_check: "tests green",
      read_only: true,
      paths: ["src"],
    })
    expect(result.content).toContain("delegation: dlg-")
    expect(result.content).toContain("status: pass")
    expect(result.content).toContain("acceptance: tests green")
    expect(result.content).toContain("report:")
    const read = readDelegationRecords(join(project.root, ".opencode-rig"))
    expect(read.entries).toHaveLength(1)
    expect(result.metadata.report_path).toBeTruthy()
  })

  it("records an outcome correction", async () => {
    const project = changedProject()
    const harness = await createHarness(project)
    harness.childReply = envelopeText()
    const delegated = await harness.call("rig_delegation", {
      action: "delegate",
      role: "rig-auditor",
      task: "Inspect",
      task_class: "mechanical",
      acceptance_check: "tests green",
      read_only: true,
      paths: ["src"],
    })
    const id = delegated.metadata.delegation_id
    const outcome = await harness.call("rig_delegation", {
      action: "outcome",
      delegation_id: id,
      outcome: "pass",
      gates: [{ id: "tsc", status: "passed" }],
      findings: { open: 0, blocking: 0 },
    })
    expect(outcome.content).toContain(`outcome recorded: ${id} -> pass`)
    const entry = readDelegationRecords(join(project.root, ".opencode-rig")).entries[0]!
    expect(entry.outcome?.outcome).toBe("pass")
  })

  it("status summarizes the ledger", async () => {
    const project = changedProject()
    const harness = await createHarness(project)
    const result = await harness.call("rig_delegation", { action: "status" })
    expect(result.content).toContain("delegations: 0")
    expect(result.content).toContain("roster:")
  })

  it("calibrate writes a proposal and does not mutate config", async () => {
    const project = changedProject()
    const harness = await createHarness(project)
    // seed ledger directly
    appendDelegationRecord(join(project.root, ".opencode-rig"), {
      delegation_id: "d1",
      run_id: "r1",
      role: "rig-builder",
      model: "opencode/hy4-flash-free",
      task_class: "mechanical",
      task_summary: "t",
      owned_paths: ["src/a.ts"],
      acceptance_check: "c",
      outcome: "pass",
    })
    const configPath = join(project.root, "opencode.jsonc")
    writeFileSync(configPath, '{ "plugins": [] }\n')
    const before = readFileSync(configPath, "utf8")
    const result = await harness.call("rig_delegation", { action: "calibrate", min_samples: 1 })
    expect(result.content).toContain("proposal:")
    expect(readFileSync(configPath, "utf8")).toBe(before)
  })

  it("refuses a non-ignored artifact root before dispatch", async () => {
    const project = Project.withCommit({ "src/a.ts": "export const a = 1\n" })
    project.write("src/a.ts", "export const a = 2\n")
    // no .gitignore
    const harness = await createHarness(project)
    const creates: any[] = []
    harness.ctx.session.create = async (input: any) => {
      creates.push(input)
      return { id: "child-1" }
    }
    await expect(
      harness.call("rig_delegation", {
        action: "delegate",
        role: "rig-auditor",
        task: "Inspect",
        task_class: "mechanical",
        acceptance_check: "tests green",
        read_only: true,
        paths: ["src"],
      }),
    ).rejects.toThrow(/refuses to write/)
    expect(creates).toHaveLength(0)
  })

  it("refuses a non-roster model", async () => {
    const project = changedProject()
    const harness = await createHarness(project)
    await expect(
      harness.call("rig_delegation", {
        action: "delegate",
        role: "rig-auditor",
        task: "Inspect",
        task_class: "mechanical",
        acceptance_check: "tests green",
        model: "opencode-go/nope",
        read_only: true,
        paths: ["src"],
      }),
    ).rejects.toThrow(/delegation refused/)
  })

  it("refuses an unknown task class", async () => {
    const project = changedProject()
    const harness = await createHarness(project)
    await expect(
      harness.call("rig_delegation", {
        action: "delegate",
        role: "rig-auditor",
        task: "Inspect",
        task_class: "nope",
        acceptance_check: "tests green",
        read_only: true,
        paths: ["src"],
      }),
    ).rejects.toThrow(/task_class/)
  })
})

it("retains a partial answer and calibrates it as blocked until corrected", async () => {
  const project = changedProject()
  const harness = await createHarness(project)
  harness.childReply = "Inspected the supplied code.\n\nstatus: pass"
  const delegated = await harness.call("rig_delegation", {
    action: "delegate",
    role: "rig-auditor",
    task: "Inspect",
    task_class: "mechanical",
    acceptance_check: "tests green",
    paths: ["src"],
  })
  expect(readFileSync(delegated.metadata.report_path, "utf8")).toContain(harness.childReply)
  expect(readDelegationRecords(project.path(".opencode-rig")).entries[0]?.delegation.outcome).toBe("blocked")
  const calibrate = async () =>
    JSON.parse(
      readFileSync(
        (await harness.call("rig_delegation", { action: "calibrate", min_samples: 1 })).metadata.json_path,
        "utf8",
      ),
    )
  expect((await calibrate()).models[0]).toMatchObject({ pass: 0, blocked: 1 })
  await harness.call("rig_delegation", {
    action: "outcome",
    delegation_id: delegated.metadata.delegation_id,
    outcome: "pass",
    gates: [{ id: "test", status: "passed" }],
    findings: { open: 0, blocking: 0 },
  })
  expect((await calibrate()).models[0]).toMatchObject({ pass: 1, blocked: 0 })
})
