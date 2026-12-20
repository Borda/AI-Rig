import { describe, expect, it } from "vitest"
import { readFileSync, readlinkSync, rmSync, symlinkSync } from "node:fs"
import { join } from "node:path"
import {
  BRANCH_SCOPE_MESSAGES,
  collectCommitScope,
  collectScope,
  defaultRef,
  detectDrift,
  refreshScope,
  scopeBase,
} from "../../../src/evidence.ts"
import { scopeDigest, sha256 } from "../../../src/digest.ts"
import { Project } from "../../helpers/harness.ts"

describe("collectScope", () => {
  it("records modified bytes under the requested path", () => {
    const project = Project.withCommit({ "src/a.ts": "export const a = 1\n", "docs/b.md": "b\n" })
    project.write("src/a.ts", "export const a = 2\n")
    const scope = collectScope(project.root, ["src"])
    expect(scope.entries.map((entry) => entry.path)).toEqual(["src/a.ts"])
    expect(scope.entries[0]?.status).toBe(" M")
    expect(scope.digest).toBe(scopeDigest(scope.entries))
    expect(scope.base).toBe(scopeBase(project.root))
  })

  it("filters out changes outside the requested paths", () => {
    const project = Project.withCommit({ "src/a.ts": "1\n", "docs/b.md": "b\n" })
    project.write("src/a.ts", "2\n")
    project.write("docs/b.md", "changed\n")
    expect(collectScope(project.root, ["src"]).entries.map((entry) => entry.path)).toEqual(["src/a.ts"])
  })

  it("uses portable paths for a nested native path filter", () => {
    const project = Project.withCommit({ "src/nested/a.ts": "before\n" })
    project.write("src/nested/a.ts", "after\n")
    const scope = collectScope(project.root, [join("src", "nested")])
    expect(scope.paths).toEqual(["src/nested"])
    expect(scope.entries.map((entry) => entry.path)).toEqual(["src/nested/a.ts"])
    const commit = project.commit("update")
    expect(
      collectCommitScope(project.root, commit, [join("src", "nested")]).entries.map((entry) => entry.path),
    ).toEqual(["src/nested/a.ts"])
  })

  it("scopes to every changed path when no filter is supplied", () => {
    const project = Project.withCommit({ "src/a.ts": "1\n", "docs/b.md": "b\n" })
    project.write("src/a.ts", "2\n")
    project.write("docs/b.md", "changed\n")
    expect(
      collectScope(project.root)
        .entries.map((entry) => entry.path)
        .sort(),
    ).toEqual(["docs/b.md", "src/a.ts"])
  })

  it("hashes an explicitly named unchanged file", () => {
    const project = Project.withCommit()
    const scope = collectScope(project.root, ["src/a.ts"])
    expect(scope.entries).toHaveLength(1)
    expect(scope.entries[0]?.path).toBe("src/a.ts")
  })

  it("includes untracked files", () => {
    const project = Project.withCommit()
    project.write("src/new.ts", "export const n = 1\n")
    expect(collectScope(project.root, ["src"]).entries.map((entry) => entry.path)).toContain("src/new.ts")
  })

  it("marks a deleted file with the empty digest", () => {
    const project = Project.withCommit()
    project.git("rm", "-q", "src/a.ts")
    const scope = collectScope(project.root, ["src"])
    expect(scope.entries[0]?.status).toContain("D")
    expect(scope.entries[0]?.sha256).toBe(scopeDigest([]))
  })

  it("skips dependency and artifact directories in an explicit walk", () => {
    const project = new Project()
    project.write("src/a.ts", "a\n")
    project.write("src/node_modules/pkg/index.js", "x\n")
    project.write("src/.opencode-rig/run.json", "{}\n")
    const scope = collectScope(project.root, ["src"])
    expect(scope.entries.map((entry) => entry.path)).toEqual(["src/a.ts"])
  })

  /** Check real checkout registration against explicit walks and scopes inside the copy. */
  it("skips registered worktree copies and includes ordinary worktree directories", () => {
    const project = Project.withCommit({ ".gitignore": "scratch/\n.worktrees/\n" })
    project.git("worktree", "add", "--detach", "scratch/task", "HEAD")
    project.write("scratch/task/src/a.ts", "checkout source\n")
    project.write(".worktrees/ordinary/a.ts", "ordinary source\n")
    const scope = collectScope(project.root, [".", "scratch/task/src", "scratch/task/src/a.ts"])
    expect(scope.entries.map((entry) => entry.path)).toEqual([".gitignore", ".worktrees/ordinary/a.ts"])
    expect(collectScope(join(project.root, "scratch/task"), ["src"]).entries.map((entry) => entry.path)).toEqual([
      "src/a.ts",
    ])
  })

  it("includes a regular file named .worktrees at the root", () => {
    const project = new Project()
    project.write(".worktrees", "ordinary file\n")
    expect(collectScope(project.root, ["."]).entries.map((entry) => entry.path)).toEqual([".worktrees"])
  })

  /** Resolve an alias from Git status before reading changed source bytes. */
  it("excludes changed aliases that resolve inside a nested checkout", () => {
    const project = Project.withCommit({ ".gitignore": "scratch/\n", "src/a.ts": "original\n" })
    project.git("worktree", "add", "--detach", "scratch/task", "HEAD")
    symlinkSync(project.path("scratch/task/src"), project.path("alias"), "junction")
    project.write("src/a.ts", "selected checkout\n")
    expect(collectScope(project.root).entries.map((entry) => entry.path)).toEqual(["src/a.ts"])
  })

  it("retains a changed tracked symlink into a nested checkout", ({ skip }) => {
    const project = Project.withCommit({ ".gitignore": "scratch/\n", "src/a.ts": "original\n" })
    project.git("config", "core.symlinks", "true")
    const link = project.path("alias.ts")
    try {
      symlinkSync(join("src", "a.ts"), link, "file")
    } catch (error) {
      if (process.platform !== "win32" || !["EPERM", "EACCES"].includes((error as NodeJS.ErrnoException).code ?? ""))
        throw error
      skip()
    }
    project.commit("track link")
    project.git("worktree", "add", "--detach", "scratch/task", "HEAD")
    rmSync(link)
    symlinkSync(join("scratch", "task", "src", "a.ts"), link, "file")
    expect(collectScope(project.root, ["alias.ts"]).entries).toEqual([
      { path: "alias.ts", status: " M", sha256: sha256(readlinkSync(link, { encoding: "buffer" })) },
    ])
  })

  it("finds source through an absolute alias to the invoking linked checkout", () => {
    const project = Project.withCommit({ ".gitignore": "scratch/\n", "src/a.ts": "original\n" })
    project.git("worktree", "add", "--detach", "scratch/task", "HEAD")
    project.write("scratch/task/src/a.ts", "updated\n")
    const outside = new Project()
    symlinkSync(project.path("scratch/task"), outside.path("alias"), "junction")
    const scope = collectScope(project.path("scratch/task"), [outside.path("alias/src")])
    expect(scope.paths).toEqual(["src"])
    expect(scope.entries).toEqual([{ path: "src/a.ts", status: " M", sha256: sha256("updated\n") }])
  })

  it("records no base outside Git", () => {
    const project = new Project()
    project.write("a.txt", "a\n")
    const scope = collectScope(project.root, ["a.txt"])
    expect(scope.base).toBeNull()
    expect(scope.entries).toHaveLength(1)
  })
})

describe("refreshScope and detectDrift", () => {
  it("adopts edited bytes only when refreshed", () => {
    const project = Project.withCommit()
    project.write("src/a.ts", "export const a = 2\n")
    const scope = collectScope(project.root, ["src"])

    project.write("src/a.ts", "export const a = 3\n")
    expect(detectDrift(project.root, scope)).toBe(true)

    const refreshed = refreshScope(project.root, scope)
    expect(refreshed.digest).not.toBe(scope.digest)
    expect(detectDrift(project.root, refreshed)).toBe(false)
  })

  it("does not drift when nothing changed", () => {
    const project = Project.withCommit()
    project.write("src/a.ts", "export const a = 2\n")
    const scope = collectScope(project.root, ["src"])
    expect(detectDrift(project.root, scope)).toBe(false)
  })
})

describe("collectCommitScope", () => {
  it("reads bytes from the commit, not the working tree", () => {
    const project = Project.withCommit()
    project.write("src/a.ts", "export const a = 2\n")
    const commit = project.commit("change a")
    project.write("src/a.ts", "working tree edit\n")
    const scope = collectCommitScope(project.root, commit, ["src"])
    expect(scope.commit).toBe(commit)
    expect(scope.entries.map((entry) => entry.path)).toEqual(["src/a.ts"])
    expect(detectDrift(project.root, scope)).toBe(false)
  })

  it("keeps the recorded digest after later edits", () => {
    const project = Project.withCommit()
    project.write("src/a.ts", "export const a = 2\n")
    const commit = project.commit("change a")
    const scope = collectCommitScope(project.root, commit, ["src"])
    project.write("src/a.ts", "later\n")
    expect(refreshScope(project.root, scope).digest).toBe(scope.digest)
    expect(detectDrift(project.root, scope)).toBe(false)
  })

  it("covers every commit since the merge base, not only the last one", () => {
    const project = Project.withCommit()
    const forkPoint = scopeBase(project.root)!
    project.write("src/first.ts", "1\n")
    project.commit("first")
    project.write("src/second.ts", "2\n")
    const head = project.commit("second")
    const scope = collectCommitScope(project.root, head, [], forkPoint)
    expect(scope.base_commit).toBe(forkPoint)
    expect(scope.entries.map((entry) => entry.path)).toEqual(["src/first.ts", "src/second.ts"])
    expect(collectCommitScope(project.root, head).entries.map((entry) => entry.path)).toEqual(["src/second.ts"])
    expect(refreshScope(project.root, scope).digest).toBe(scope.digest)
  })

  it("leaves out base branch commits, also when the head merged the base in", () => {
    const project = Project.withCommit()
    project.git("checkout", "-qb", "base")
    project.git("checkout", "-qb", "topic")
    project.write("src/topic.ts", "1\n")
    project.commit("topic")
    project.git("checkout", "-q", "base")
    project.write("src/upstream.ts", "1\n")
    const baseTip = project.commit("upstream")
    project.git("checkout", "-q", "topic")
    const paths = (head: string) => collectCommitScope(project.root, head, [], baseTip).entries.map((e) => e.path)
    expect(paths(scopeBase(project.root)!)).toEqual(["src/topic.ts"])
    project.git("merge", "-q", "--no-ff", "--no-edit", "base")
    expect(paths(scopeBase(project.root)!)).toEqual(["src/topic.ts"])
  })

  it("rejects an unreadable base instead of falling back to the last commit", () => {
    const project = Project.withCommit()
    project.write("src/a.ts", "2\n")
    const head = project.commit("change")
    expect(() => collectCommitScope(project.root, head, [], "0".repeat(40))).toThrow(/cannot read base commit/)
  })

  it("rejects an unknown commit", () => {
    const project = Project.withCommit()
    expect(() => collectCommitScope(project.root, "0".repeat(40), [])).toThrow(/cannot read commit/)
  })
})

const cases = readFileSync(new URL("./default_branch_cases.jsonl", import.meta.url), "utf8")
  .split("\n")
  .filter(Boolean)
  .map(
    (line) =>
      JSON.parse(line) as { id: string; remotes: string[]; refs: string[]; configured: string; expected: string },
  )

describe("branch range", () => {
  it.each(cases)("picks the shared default branch: $id", ({ remotes, refs, configured, expected }) => {
    const listing = refs.map((ref) => `${ref}\n`).join("")
    expect(defaultRef(listing, remotes, configured) ?? "").toBe(expected)
  })

  it("keeps each registered stop and limit on the workflows page", () => {
    const workflows = readFileSync(new URL("../../../docs/workflows.md", import.meta.url), "utf8")
    expect(Object.values(BRANCH_SCOPE_MESSAGES).filter((message) => !workflows.includes(`\`${message}\``))).toEqual([])
  })

  it("lists the net change since the base, also across a file and directory swap", () => {
    const project = Project.withCommit({ "pkg/module.ts": "1\n", "keep.ts": "1\n" })
    const base = project.git("rev-parse", "HEAD").trim()
    project.write("added.ts", "2\n")
    project.commit("add a file")
    rmSync(join(project.root, "added.ts"))
    rmSync(join(project.root, "pkg"), { recursive: true })
    project.write("pkg", "now a file\n")
    const paths = collectScope(project.root, [], base).entries.map((entry) => entry.path)
    expect(paths).toEqual(["pkg", "pkg/module.ts"])
  })

  it("trusts only an ancestor base in a shallow clone", () => {
    const origin = Project.withCommit({ "a.ts": "1\n" })
    const root = origin.git("rev-parse", "HEAD").trim()
    origin.git("checkout", "-qb", "topic")
    origin.write("b.ts", "2\n")
    origin.commit("topic")
    const head = origin.git("rev-parse", "HEAD").trim()
    origin.git("checkout", "-q", "-")
    origin.write("c.ts", "3\n")
    origin.commit("base moved")
    const tip = origin.git("rev-parse", "HEAD").trim()
    // A depth-limited clone keeps both tips and the fork point, yet reports itself shallow.
    const shallow = Project.withCommit()
    shallow.git("fetch", "-q", "--depth=2", `file://${origin.root}`, head, tip)
    expect(shallow.git("rev-parse", "--is-shallow-repository").trim()).toBe("true")
    expect(collectCommitScope(shallow.root, head, [], root).base_commit).toBe(root)
    expect(() => collectCommitScope(shallow.root, head, [], tip)).toThrow(BRANCH_SCOPE_MESSAGES.shallow)
  })
})

it("hashes clean selections and keeps commit changes separate from Git dirtiness", () => {
  const project = Project.withCommit()
  const scope = collectScope(project.root, ["src/a.ts"])
  expect(scope.dirty).toBe(false)
  expect(scope.entries).toEqual([{ path: "src/a.ts", status: "", sha256: sha256("export const a = 1\n") }])
  expect(collectCommitScope(project.root, "HEAD").dirty).toBe(false)
  project.write("src/a.ts", "revised\n")
  expect(collectScope(project.root, ["src/a.ts"]).dirty).toBe(true)
  expect(detectDrift(project.root, scope)).toBe(true)
})
