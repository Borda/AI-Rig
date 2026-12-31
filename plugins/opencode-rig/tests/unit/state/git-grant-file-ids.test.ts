import { copyFileSync, mkdirSync, renameSync } from "node:fs"
import { expect, it, vi } from "vitest"
import { grantPath, readGrant, writeGrant } from "../../../src/git-grant.ts"
import { resolveGitCommonDir } from "../../../src/paths.ts"
import { Project } from "../../helpers/harness.ts"

// NTFS file ids use all 64 bits, so two directories can share one `number`. Move every id out of that precision on any
// host: exact ids stay distinct, `number` ids collapse into one.
vi.mock("node:fs", async (importOriginal) => {
  const fs = await importOriginal<typeof import("node:fs")>()
  const statSync = (path: string, options?: { bigint?: boolean }) => {
    const exact = fs.statSync(path, { bigint: true })
    exact.ino += 1n << 90n
    if (options?.bigint) return exact
    const stats = fs.statSync(path)
    stats.ino = Number(exact.ino)
    return stats
  }
  return { ...fs, statSync, default: { ...fs, statSync } }
})

it("refuses a grant moved to another directory whose id rounds to the same number", () => {
  const project = Project.withCommit()
  const common = resolveGitCommonDir(project.root)!
  writeGrant(common)
  expect(readGrant(common).status).toBe("granted")

  const aside = `${common}-aside`
  renameSync(common, aside)
  mkdirSync(common)
  copyFileSync(grantPath(aside), grantPath(common))

  expect(readGrant(common).status).toBe("invalid")
})
