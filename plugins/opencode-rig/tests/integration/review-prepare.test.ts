/** Prepare local pull-request fixtures through the registered review tool without contacting a remote. */
import { existsSync, mkdirSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import { afterEach, expect, it, vi } from "vitest"
import { createHarness, Project } from "../helpers/harness.ts"

afterEach(() => vi.unstubAllEnvs())

/** Route the exact literal fetch URL to a private fixture repository. */
async function setupReview() {
  const project = Project.withCommit()
  const origin = Project.withCommit({ "README.md": "sample project\n" })
  const head_sha = origin.git("rev-parse", "HEAD")
  const pr_repo_url = "https://example.invalid/review.git"
  origin.git("update-ref", "refs/pull/42/head", head_sha)
  project.git("config", "url." + origin.root.replaceAll("\\", "/") + ".insteadOf", pr_repo_url)
  const harness = await createHarness(project)
  const request = { pr_number: 42, pr_repo_url, head_sha }
  return { project, harness, request, ref: "refs/rig-review/pr-42-" + head_sha.slice(0, 12) }
}

it("reuses a verified fetch after cleanup without changing a sibling repository's worktree", async () => {
  const temp = new Project()
  vi.stubEnv("TMPDIR", temp.root)
  vi.stubEnv("TEMP", temp.root)
  vi.stubEnv("TMP", temp.root)
  const { harness, project, request, ref } = await setupReview()
  const first = (await harness.call("rig_review_prepare", request)).metadata
  const other = await setupReview()
  const sibling = (await other.harness.call("rig_review_prepare", other.request)).metadata
  expect(first.worktree).not.toBe(sibling.worktree)
  project.git("worktree", "remove", first.worktree)
  const repeated = (await harness.call("rig_review_prepare", request)).metadata
  expect(project.git("rev-parse", ref)).toBe(request.head_sha)
  expect(project.git("-C", repeated.worktree, "rev-parse", "HEAD")).toBe(request.head_sha)
  expect(existsSync(sibling.worktree)).toBe(true)
  expect(harness.assertions.at(-1)?.resources).toEqual([
    "git worktree add --detach " + repeated.worktree + " " + request.head_sha,
  ])
})

it("retains verified ownership after a failed worktree add", async () => {
  const temp = new Project()
  vi.stubEnv("TMPDIR", temp.root)
  vi.stubEnv("TEMP", temp.root)
  vi.stubEnv("TMP", temp.root)
  const { harness, request } = await setupReview()
  const allow = harness.ctx.permission.assert
  harness.ctx.permission.assert = async ({ resources }: { resources: string[] }) => {
    const collision = resources.at(-1)!.split(" ").at(-2)!
    mkdirSync(collision)
    writeFileSync(join(collision, "unrelated"), "keep")
  }
  await expect(harness.call("rig_review_prepare", request)).rejects.toThrow(/worktree add failed/)
  harness.ctx.permission.assert = allow
  const result = await harness.call("rig_review_prepare", request)
  expect(result.metadata.head_sha).toBe(request.head_sha)
  expect(harness.assertions.at(-1)?.resources).toHaveLength(1)
})

it("leaves unowned refs intact even if their SHA matches", async () => {
  const { project, harness, request, ref } = await setupReview()
  project.git("update-ref", ref, "HEAD")
  const head_sha = project.git("rev-parse", "HEAD")
  const matching = "refs/rig-review/pr-42-" + head_sha.slice(0, 12)
  project.git("update-ref", matching, head_sha)
  await expect(harness.call("rig_review_prepare", { ...request, head_sha })).rejects.toThrow(/already exists|unowned/)
  expect(project.git("rev-parse", matching)).toBe(head_sha)
  expect(harness.assertions).toHaveLength(0)
})
