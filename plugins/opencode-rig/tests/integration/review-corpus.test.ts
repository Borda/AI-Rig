/**
 * Replay the review shell-call corpus through the permission hook.
 *
 * The corpus reproduces the supplied 16-asks/39-calls measurement: after the
 * path-2 narrowing the shipped review commands are handled without a rig ask.
 */
import { readFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { describe, expect, it } from "vitest"
import { PACKAGE_ROOT, Project, createHarness } from "../helpers/harness.ts"

interface Corpus {
  readonly baseline: { readonly shell_calls: number; readonly asks: number }
  readonly entries: readonly { readonly command: string; readonly baseline: "ask" | "allow" }[]
}

const corpus = JSON.parse(
  readFileSync(join(PACKAGE_ROOT, "tests", "fixtures", "review-shell-corpus.json"), "utf8"),
) as Corpus

function fill(command: string, project: Project): string {
  return command
    .replaceAll("{root}", project.root)
    .replaceAll("{temp}", join(tmpdir(), "opencode"))
    .replaceAll("\\", "/")
}

describe("review shell-call corpus", () => {
  it("records the supplied baseline shape", () => {
    expect(corpus.entries).toHaveLength(corpus.baseline.shell_calls)
    expect(corpus.entries.filter((entry) => entry.baseline === "ask")).toHaveLength(corpus.baseline.asks)
  })

  it("produces zero rig asks on the shipped path", async () => {
    const project = Project.withCommit({ "src/index.ts": "export const a = 1\n" })
    project.write("README.md", "# project\n")
    project.write("package.json", '{"name":"project"}\n')
    const harness = await createHarness(project)
    const hook = harness.permissionHooks.get("evaluate")
    if (!hook) throw new Error("no evaluate hook registered")

    const asks: string[] = []
    for (const entry of corpus.entries) {
      const command = fill(entry.command, project)
      const event: any = { action: "shell", resources: [command], effect: "allow" }
      await hook(event, { command })
      if (event.effect === "ask") asks.push(entry.command)
    }
    expect(asks).toEqual([])
  })
})
