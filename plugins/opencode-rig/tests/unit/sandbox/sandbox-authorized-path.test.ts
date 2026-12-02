/**
 * The sandbox receipt names the directory it authorized.
 *
 * `rig_sandbox` authorizes the physical path of the requested worktree. The
 * receipt must record that same physical path, never the caller's spelling. With
 * no image configured the call stops before any copy, so this file proves only
 * the receipt path; the copy of the authorized physical directory through a
 * symlinked spelling is exercised with a stub engine in
 * `tests/integration/trust-sandbox.test.ts`.
 */
import { mkdtempSync, realpathSync, rmSync, symlinkSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { afterEach, describe, expect, it } from "vitest"
import { Project, createHarness } from "../../helpers/harness.ts"

const cleanup: string[] = []
afterEach(() => {
  for (const path of cleanup.splice(0)) rmSync(path, { recursive: true, force: true })
})

describe("rig_sandbox authorized path", () => {
  it("records the physical worktree in the receipt when called through a symlink", async () => {
    const project = Project.withCommit()
    const holder = mkdtempSync(join(tmpdir(), "sandbox-link-"))
    cleanup.push(holder)
    const link = join(holder, "checkout")
    // A junction needs no privilege on Windows and is a directory symlink elsewhere.
    symlinkSync(project.root, link, "junction")
    const harness = await createHarness(project)
    const reply = await harness.call("rig_sandbox", { worktree: link, argv: ["npm", "test"], timeout_ms: 5_000 })
    const receipt = JSON.parse(reply.content)
    expect(receipt.disposition).toBe("not-run:image")
    expect(receipt.worktree).toBe(realpathSync.native(project.root))
    expect(receipt.worktree).not.toBe(link)
  })
})
