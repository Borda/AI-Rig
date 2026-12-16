/** Planning, optimization, and release instructions bind usable ledger evidence. */
import { spawnSync } from "node:child_process"
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { sha256 } from "../../../src/digest.ts"
import { SKILLS } from "../../../src/skill-manifest.ts"
import { createHarness, Project, RESOURCES_DIR } from "../../helpers/harness.ts"

/** Read a named section as separate instruction lines. */
function section(skill: string, heading: string): string[] {
  const lines = readFileSync(join(RESOURCES_DIR, "skills", skill, "SKILL.md"), "utf8").split("\n")
  const start = lines.indexOf(`## ${heading}`)
  expect(start, `${skill}: ${heading}`).toBeGreaterThan(-1)
  const end = lines.findIndex((line, index) => index > start && line.startsWith("## "))
  return lines.slice(start + 1, end < 0 ? undefined : end)
}

describe("optimization evidence", () => {
  it("refreshes candidate source before measuring it with configured gates", async () => {
    const project = Project.withCommit({ "src/a.ts": "baseline" })
    const harness = await createHarness(project, { gates: ['node -e "process.exit(0)"'] })
    await harness.call("rig_evidence", { action: "start", skill: "rig-optimize", paths: ["src"] })
    await harness.call("rig_gate", { action: "run" })
    project.write("src/a.ts", "candidate")
    await expect(harness.call("rig_gate", { action: "run" })).rejects.toThrow(/source changed/)

    const measure = section("rig-optimize", "Workflow").find((line) => line.includes("**Re-measure the same way.**"))
    expect(measure).toContain('action: "refresh"')
    expect(measure).toMatch(/\bbefore\b/i)
    await harness.call("rig_evidence", { action: "refresh", message: "measure candidate source" })
    const candidate = await harness.call("rig_gate", { action: "run" })
    expect(candidate.metadata.failed).toEqual([])
    const run = JSON.parse((await harness.call("rig_evidence", { action: "inspect" })).content)
    expect(run.gates).toHaveLength(2)
    expect(run.gates[0].source_digest).not.toBe(run.scope.digest)
    expect(run.gates[1].source_digest).toBe(run.scope.digest)
  })

  it("records benchmark inputs after starting the run so their bytes are hashed", async () => {
    const declare = section("rig-optimize", "Workflow").find((line) => line.includes("**Declare the contract.**"))
    expect(declare).toContain('action: "start"')
    expect(declare).toContain('skill: "rig-optimize"')
    expect(declare).toContain('action: "record"')
    expect(declare).toContain("then")
    expect(declare).toContain("`inputs`")
    expect(declare).toContain("`run_id`")
    expect(declare!.indexOf('action: "start"')).toBeLessThan(declare!.indexOf('action: "record"'))

    const project = new Project()
    project.write("src/a.ts", "source")
    project.write("bench/run.js", "benchmark")
    project.write("bench/fixture.txt", "fixture")
    const harness = await createHarness(project)
    const started = await harness.call("rig_evidence", {
      action: "start",
      skill: "rig-optimize",
      paths: ["src"],
    })
    const run_id = started.metadata.run_id
    await harness.call("rig_evidence", {
      action: "record",
      run_id,
      inputs: ["bench/run.js", "bench/fixture.txt"],
    })
    const run = JSON.parse((await harness.call("rig_evidence", { action: "inspect", run_id })).content)
    expect(run.inputs).toEqual([
      { path: "bench/run.js", sha256: sha256("benchmark") },
      { path: "bench/fixture.txt", sha256: sha256("fixture") },
    ])
  })

  it.each(["kept", "reverted"])("refreshes a %s round before recording review and completing", async (outcome) => {
    const workflow = section("rig-optimize", "Workflow")
    const decide = workflow.findIndex((line) => line.includes("**Decide and record.**"))
    const review = workflow.findIndex((line) => line.includes("**Review independently.**"))
    expect(workflow[decide]).toContain('action: "refresh"')
    expect(workflow[decide]).toContain("kept or reverted")
    expect(workflow[decide]).toContain("`message`")
    expect(decide).toBeLessThan(review)
    expect(workflow[review]).toContain("refreshed")

    const project = new Project()
    project.write("src/a.ts", "baseline")
    const harness = await createHarness(project, { gates: ['node -e "process.exit(0)"'] })
    const started = await harness.call("rig_evidence", {
      action: "start",
      skill: "rig-optimize",
      paths: ["src"],
    })
    const run_id = started.metadata.run_id
    project.write("src/a.ts", "earlier kept round")
    await harness.call("rig_evidence", { action: "refresh", run_id, message: "earlier kept round" })
    project.write("src/a.ts", "candidate round")
    await expect(
      harness.call("rig_evidence", {
        action: "record",
        run_id,
        reviewer: "independent-optimizer",
      }),
    ).rejects.toThrow(/refresh the scope before recording independent review/)
    project.write("src/a.ts", outcome === "kept" ? "candidate round" : "earlier kept round")
    await harness.call("rig_evidence", { action: "refresh", run_id, message: `${outcome} round` })
    await harness.call("rig_evidence", { action: "record", run_id, reviewer: "independent-optimizer" })
    await harness.call("rig_gate", { action: "run", run_id })
    const finalized = await harness.call("rig_evidence", { action: "finalize", run_id })
    expect(finalized.metadata.ok).toBe(true)
    const run = JSON.parse((await harness.call("rig_evidence", { action: "inspect", run_id })).content)
    expect(run.status).toBe("completed")
    expect(run.review.source_digest).toBe(run.scope.digest)
    expect(run.scope.entries).toContainEqual(
      expect.objectContaining({
        path: "src/a.ts",
        sha256: sha256(outcome === "kept" ? "candidate round" : "earlier kept round"),
      }),
    )
  })
})

describe("planning evidence", () => {
  it("starts before collecting inputs and supplies a missing-gate exemption at start", async () => {
    const workflow = section("rig-plan", "Workflow")
    const start = workflow.findIndex((line) => line.includes("**Start the run.**"))
    const collect = workflow.findIndex((line) => line.includes("**Collect evidence.**"))
    expect(start).toBeGreaterThan(-1)
    expect(start).toBeLessThan(collect)
    expect(workflow[start]).toContain('action: "detect"')
    expect(workflow[start]).toContain("`gate_exemption`")
    expect(workflow[start]).toContain("manual check")
    expect(workflow[collect]).toContain('action: "record"')
    expect(workflow[collect]).toContain("`inputs`")
    expect(workflow[collect]).toContain("`run_id`")

    const project = new Project()
    project.write("src/a.ts", "authoritative source")
    const harness = await createHarness(project)
    const previous = await harness.call("rig_evidence", { action: "start", skill: "rig-distill", paths: ["src"] })
    await harness.call("rig_evidence", { action: "finalize", run_id: previous.metadata.run_id })
    const started = await harness.call("rig_evidence", {
      action: "start",
      skill: "rig-plan",
      paths: ["src"],
      gate_exemption: "Review source manually",
    })
    const run_id = started.metadata.run_id
    await harness.call("rig_evidence", { action: "record", run_id, inputs: ["src/a.ts"] })
    const run = JSON.parse((await harness.call("rig_evidence", { action: "inspect", run_id })).content)
    const old = JSON.parse(
      (
        await harness.call("rig_evidence", {
          action: "inspect",
          run_id: previous.metadata.run_id,
        })
      ).content,
    )
    expect(run.gate_exemption).toBe("Review source manually")
    expect(run.inputs).toEqual([{ path: "src/a.ts", sha256: sha256("authoritative source") }])
    expect(old.inputs).toEqual([])
    expect(old.status).toBe("completed")
  })
})

describe("release evidence", () => {
  it("reports exactly two finding rows by scope, including zero counts and nits", () => {
    const output = section("rig-release", "Output")
    expect(output.some((line) => line.includes("exactly two rows, even when counts are zero"))).toBe(true)
    const rows = output.filter((line) => /^- \*\*.*findings\*\*/i.test(line))
    expect(rows).toHaveLength(2)
    expect(rows[0]).toMatch(/\*\*Release-scope findings\*\*.*resolved, waived and open.*next action/i)
    expect(rows[1]).toMatch(/\*\*Pre-existing findings\*\*.*deferred.*next action/i)
    for (const row of rows) {
      expect(row).toContain("critical, high, medium and low")
      expect(row).toContain("nits count as low")
    }
  })

  it("defers proven baseline findings, including vulnerabilities in unchanged shipped dependencies", () => {
    const rules = section("rig-release", "Rules")
    const scope = rules.find((line) => line.startsWith("- **Release scope**"))
    expect(scope).toContain("Treat unproven origin as release scope")
    const baseline = rules.find((line) => line.startsWith("- **Pre-existing**"))
    expect(baseline).toContain("present at the published baseline")
    expect(baseline).toContain("never block or change the verdict")
    const exception = rules.find((line) => line.startsWith("- **Shipped dependency exception**"))
    expect(exception).toContain("vulnerability in a shipped dependency")
    expect(exception).toContain("the published baseline is a stable release tag (no pre-release)")
    expect(exception).toContain("the release changes no dependency")
    expect(exception).toContain("and the range changes no `poetry.lock`, `requirements*.txt` or `setup.cfg`")
    expect(exception).toContain("pre-existing and never blocks")
    expect(exception).toContain("In every other case keep the finding in release scope")
  })

  it("keeps unavailable checks and failed required gates outside finding waivers and deferrals", () => {
    const rules = section("rig-release", "Rules")
    const gates = rules.find((line) => line.startsWith("- **Required checks**"))
    expect(gates).toContain("An unavailable check or a failed required gate blocks readiness")
    expect(gates).toContain("even if the failure predates the release")
    expect(gates).toContain("A failed required gate is an open release-scope finding")
    expect(gates).toContain("An unavailable check is not a finding")
    expect(gates).toContain("Never waive or defer either one")
    expect(gates).toContain("keep both out of the waived list")
    const waiver = rules.find((line) => line.startsWith("- Every open release-scope finding"))
    expect(waiver).toContain("explicit answer in this run naming the findings")
    expect(waiver).toContain("Quote the answer beside each waived finding")
  })

  /** The release range must be immutable before parallel collection and every release write. */
  it("pins release endpoints before collecting evidence or writing verdicts", () => {
    const workflow = section("rig-release", "Workflow")
    const pin = workflow.findIndex((line) => line.includes("**Pin the release range.**"))
    const start = workflow.findIndex((line) => line.includes("**Start the run.**"))
    const gates = workflow.findIndex((line) => line.includes("**Run the full gate set.**"))
    expect(pin).toBeGreaterThanOrEqual(0)
    expect(pin).toBeLessThan(start)
    expect(start).toBeLessThan(gates)
    expect(workflow[pin]).toContain("full commit SHAs")
    expect(workflow[start]).toContain("`release_head` set to the pinned candidate SHA")
    expect(workflow[start]).toContain("baseline and candidate SHAs")
    expect(workflow[gates]).toContain("pinned SHAs")
    expect(workflow.find((line) => line.includes("**Synchronize documentation.**"))).toContain("pinned candidate SHA")
    const writeGuard = section("rig-release", "Rules").find((line) => line.includes("Before every release write"))
    expect(writeGuard).toContain("current `HEAD`")
    expect(writeGuard).toContain("stop")
    expect(writeGuard).toContain("pinned candidate SHA")
  })

  it("records a release range as a decision rather than an ignored commit argument", () => {
    const draft = section("rig-release", "Workflow").find((line) => line.includes("**Draft the release pack.**"))
    expect(draft).toContain('action: "record"')
    expect(draft).toContain("`decision`")
    expect(draft).toContain("commit range")
    expect(draft).toContain("resolved endpoint")
    expect(draft).not.toContain("`commit`")
  })

  it("uses the package's last release tag in the workflow and routing description", () => {
    const workflow = section("rig-release", "Workflow")
    const baseline = workflow.find((line) => line.includes("**Read the baseline"))
    expect(baseline).toContain("last release tag")
    expect(baseline).toContain("version manifest")
    expect(baseline).not.toContain("this plugin family")
    expect(baseline).not.toContain("Record")
    const start = workflow.find((line) => line.includes("**Start the run.**"))
    expect(start).toContain("returned `run_id`")
    expect(start).toContain('action: "record"')
    expect(start).toContain("baseline ref and version")
    expect(start!.indexOf('action: "start"')).toBeLessThan(start!.indexOf('action: "record"'))
    const compare = workflow.find((line) => line.includes("**Compare versions.**"))
    expect(compare).toContain("baseline")
    expect(compare).not.toContain("`HEAD` plus")
    const description = readFileSync(join(RESOURCES_DIR, "skills/rig-release/SKILL.md"), "utf8")
      .split("\n")
      .find((line) => line.startsWith("description:"))
    expect(description).toContain("last release tag")
    expect(SKILLS.find((skill) => skill.id === "rig-release")?.description).toContain(
      "version baseline from the last release tag",
    )
  })

  it("prefers a declared baseline over HEAD when no release tag matches", () => {
    const baseline = section("rig-release", "Workflow").find((line) => line.includes("**Read the baseline"))
    expect(baseline).toContain("If no release tag matches")
    expect(baseline).toContain("the request or the project's declared release policy")
    expect(baseline).toContain("takes precedence over `HEAD`")
  })

  it("records the no-tag fallback as a limit and identifies previously shipped packages", () => {
    const baseline = section("rig-release", "Workflow").find((line) => line.includes("**Read the baseline"))
    expect(baseline).toContain("no release tag found, using HEAD as the first-release baseline")
    expect(baseline).toContain("limit")
    expect(baseline).toContain("a package that shipped before without tags needs the user's declared baseline")
    expect(baseline).not.toContain("stop")
    const start = section("rig-release", "Workflow").find((line) => line.includes("**Start the run.**"))
    expect(start).toContain("`limits`")
  })

  it("records package verification and explicitly finalizes the gated release", async () => {
    const workflow = section("rig-release", "Workflow")
    const verify = workflow.findIndex((line) => line.includes("**Verify the package.**"))
    const finalize = workflow.findIndex((line) => line.includes("**Finalize.**"))
    expect(verify).toBeLessThan(finalize)
    expect(workflow[verify]).toContain("configured")
    expect(workflow[verify]).toContain("`rig_gate`")
    expect(workflow[verify]).toContain('action: "record"')
    expect(workflow[verify]).toContain("`outputs`")
    expect(workflow[finalize]).toContain("`rig_evidence`")
    expect(workflow[finalize]).toContain('action: "finalize"')
    expect(workflow[finalize]).toContain("fails")

    const project = Project.withCommit({
      ".gitignore": ".opencode-rig/\n",
      "package.json": '{"name":"sample","version":"1.0.1"}',
    })
    const harness = await createHarness(project, { gates: ["node -e \"console.log('package.json')\""] })
    const started = await harness.call("rig_evidence", {
      action: "start",
      skill: "rig-release",
      release_head: project.git("rev-parse", "HEAD"),
      paths: ["package.json"],
    })
    const run_id = started.metadata.run_id
    const gate = await harness.call("rig_gate", { action: "run", run_id })
    expect(gate.content).toContain("All recorded gates passed")
    const fileList = ".opencode-rig/runs/rig-release/" + run_id + "/package-files.txt"
    project.write(fileList, "package.json\n")
    await harness.call("rig_evidence", {
      action: "record",
      run_id,
      outputs: [fileList],
    })
    const finalized = await harness.call("rig_evidence", { action: "finalize", run_id })
    expect(finalized.metadata.ok).toBe(true)
    const run = JSON.parse((await harness.call("rig_evidence", { action: "inspect", run_id })).content)
    expect(run.status).toBe("completed")
    expect(run.gates).toMatchObject([{ status: "passed", exit_code: 0 }])
    expect(run.outputs).toEqual([{ path: fileList, sha256: sha256("package.json\n") }])
  })

  it("finalizes with detected correctness gates and a directly recorded package dry-run", async () => {
    const verify = section("rig-release", "Workflow").find((line) => line.includes("**Verify the package.**"))
    expect(verify).toContain("Under `all-sandbox`, run the package command only through `rig_sandbox`")
    expect(verify).toContain("prefer it")
    expect(verify).toContain("otherwise run `npm pack --dry-run` (or the project equivalent) directly")
    expect(verify).toContain("lint, format, typecheck, and test")
    expect(verify).not.toContain("stop and ask")
    expect(verify).toContain("run directory")
    expect(verify).toContain('action: "record"')
    expect(verify).toContain("`outputs`")

    const project = new Project()
    project.write(
      "package.json",
      JSON.stringify({
        name: "sample",
        version: "1.0.1",
        files: ["src"],
        scripts: { test: 'node -e "process.exit(0)"', pack: 'node -e "process.exit(37)"' },
      }),
    )
    project.write("src/index.js", "export const value = 1\n")
    project.write("tests/private.js", "private test fixture\n")
    project.write(".gitignore", ".opencode-rig/\n")
    const releaseHead = project.initGit().commit("candidate")
    const harness = await createHarness(project)
    const detected = await harness.call("rig_gate", { action: "detect" })
    expect(detected.metadata.gates).toEqual(["test"])
    const started = await harness.call("rig_evidence", {
      action: "start",
      skill: "rig-release",
      release_head: releaseHead,
      paths: ["package.json", "src"],
    })
    const run_id = started.metadata.run_id
    const gate = await harness.call("rig_gate", { action: "run", run_id })
    expect(gate.content).toContain("All recorded gates passed")
    const packed = spawnSync("npm", ["pack", "--dry-run", "--json", "--offline", "--ignore-scripts"], {
      cwd: project.root,
      encoding: "utf8",
      shell: process.platform === "win32",
      env: { ...process.env, npm_config_cache: project.path(".opencode-rig/npm-cache") },
      timeout: 10_000,
    })
    expect(packed.status, packed.stderr).toBe(0)
    const files = JSON.parse(packed.stdout)[0].files.map((file: { path: string }) => file.path)
    expect(files).toEqual(["package.json", "src/index.js"])
    const fileList = `${files.join("\n")}\n`
    const output = `.opencode-rig/runs/rig-release/${run_id}/package-files.txt`
    project.write(output, fileList)
    await harness.call("rig_evidence", { action: "record", run_id, outputs: [output] })
    const finalized = await harness.call("rig_evidence", { action: "finalize", run_id })
    expect(finalized.metadata.ok).toBe(true)
    const run = JSON.parse((await harness.call("rig_evidence", { action: "inspect", run_id })).content)
    expect(run.status).toBe("completed")
    expect(run.gates).toMatchObject([{ id: "test", source: "package.json", status: "passed", exit_code: 0 }])
    expect(run.outputs).toEqual([{ path: output, sha256: sha256(fileList) }])
  })

  it("prohibits skipped SemVer steps and versions below the selected baseline", () => {
    expect(section("rig-release", "Rules")).toContain(
      "- Never skip a SemVer step or move the version below the baseline.",
    )
  })
})
