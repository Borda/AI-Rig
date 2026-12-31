import { spawnSync } from "node:child_process"
import { chmodSync, linkSync, mkdirSync, readdirSync, readFileSync, renameSync, statSync, symlinkSync } from "node:fs"
import { dirname, join } from "node:path"
import { parse } from "jsonc-parser"
import { describe, expect, it } from "vitest"
import { PACKAGE_ROOT, Project, RESOURCES_DIR } from "../helpers/harness.ts"

const CLI = join(PACKAGE_ROOT, "bin", "opencode-rig.mjs")
const AGENTS = "home/.config/opencode/AGENTS.md"
const CONFIG = "config/opencode.jsonc"
const ROLE = "config/agents/rig-auditor.md"
const SHIPPED = JSON.parse(readFileSync(join(RESOURCES_DIR, "permissions.json"), "utf8")).permissions

/** Run installer commands with every home and configuration path rooted in the fixture. */
function cli(project: Project, args: string[], preload?: string, program = CLI) {
  const home = project.path("home")
  mkdirSync(home, { recursive: true })
  return spawnSync(process.execPath, [...(preload ? ["--require", preload] : []), program, ...args], {
    cwd: project.root,
    encoding: "utf8",
    env: {
      ...process.env,
      HOME: home,
      USERPROFILE: home,
      OPENCODE_CONFIG_DIR: project.path("config"),
      OPENCODE_RIG_HOME: home,
      XDG_CONFIG_HOME: project.path("xdg"),
      CODEX_HOME: project.path("codex"),
      CLAUDE_CONFIG_DIR: project.path("claude"),
      TMPDIR: project.root,
    },
  })
}

/** Compare published content apart from destination-specific ownership stamps. */
function installedPayload(text: string) {
  return text
    .replace(/^<!-- opencode-rig(?:: v| installed at sha256:).* -->\n/gm, "")
    .replace(/ file=[a-f0-9]{64}:/, " file-digest=")
}

describe("installer file publication", () => {
  it("refuses to open a temporary file after destination directory becomes a junction", () => {
    const project = new Project()
    const dir = dirname(project.path(AGENTS))
    const moved = project.path("moved-instructions")
    const preload = project.write(
      "move-directory-after-mkdir.cjs",
      `
      const fs = require("node:fs")
      const mkdir = fs.mkdirSync
      const open = fs.openSync
      fs.mkdirSync = (path, ...args) => {
        const result = mkdir(path, ...args)
        if (path === ${JSON.stringify(dir)}) {
          fs.renameSync(path, ${JSON.stringify(moved)})
          fs.symlinkSync(${JSON.stringify(moved)}, path, "junction")
        }
        return result
      }
      fs.openSync = (path, flags, ...args) => {
        if (flags === "wx" && require("node:path").dirname(path) === ${JSON.stringify(dir)}) {
          console.error("opened temporary file through junction")
        }
        return open(path, flags, ...args)
      }
      require("node:module").syncBuiltinESMExports()
      `,
    )

    const result = cli(project, ["setup"], preload)

    expect(result.status).toBe(1)
    expect(result.stdout).toMatch(/GLOBAL .*symlink/)
    expect(result.stderr).toBe("")
    expect(readdirSync(moved)).toEqual([])
  })

  it.each([AGENTS, CONFIG, ROLE])("preserves concurrent creation of %s", (file) => {
    const project = new Project()
    const path = project.path(file)
    const captured = project.path("pending-copy")
    const preload = project.write(
      "race.cjs",
      `
      const fs = require("node:fs")
      const link = fs.linkSync
      fs.linkSync = (from, to) => {
        if (to === ${JSON.stringify(path)}) {
          require("node:assert/strict").equal(fs.existsSync(to), false)
          fs.copyFileSync(from, ${JSON.stringify(captured)})
          fs.writeFileSync(to, "concurrent contents")
        }
        return link(from, to)
      }
      require("node:module").syncBuiltinESMExports()
      `,
    )

    const attempt = cli(project, ["setup"], preload)

    expect(attempt.status).toBe(1)
    expect(attempt.stdout + attempt.stderr).toContain("EEXIST")
    expect(project.read(file)).toBe("concurrent contents")
    expect(readdirSync(dirname(path)).filter((name) => name.endsWith(".tmp"))).toEqual([])

    const clean = new Project()
    expect(cli(clean, ["setup"]).status).toBe(0)
    expect(installedPayload(readFileSync(captured, "utf8"))).toBe(installedPayload(clean.read(file)))
  })

  it.each([
    ["setup", CONFIG],
    ["remove", ROLE],
  ])("%s preserves same-size edits even when timestamps match", (command, file) => {
    const project = new Project()
    if (command === "setup") project.write(CONFIG, '{"theme":"local"}\n')
    else expect(cli(project, ["setup"]).status).toBe(0)
    const path = project.path(file)
    const original = project.read(file)
    const edited = command === "setup" ? original.replace("local", "other") : `${original.slice(0, -2)}!\n`
    expect(Buffer.byteLength(edited)).toBe(Buffer.byteLength(original))
    expect(edited).not.toBe(original)
    const preload = project.write(
      "same-timestamps.cjs",
      `
      const fs = require("node:fs")
      const path = ${JSON.stringify(path)}
      const read = fs.readFileSync
      const lstat = fs.lstatSync
      const before = lstat(path)
      let edited = false
      fs.readFileSync = (file, ...args) => {
        const content = read(file, ...args)
        if (file === path && !edited) {
          fs.writeFileSync(path, ${JSON.stringify(edited)})
          edited = true
        }
        return content
      }
      fs.lstatSync = (file, ...args) => file === path && edited ? before : lstat(file, ...args)
      require("node:module").syncBuiltinESMExports()
      `,
    )

    const result = cli(project, [command], preload)

    expect(result.status).toBe(1)
    expect(result.stdout).toMatch(/changed while preparing the update/)
    expect(project.read(file)).toBe(edited)
  })

  it("reports unavailable hard links without publishing config", () => {
    const project = new Project()
    const path = project.path(CONFIG)
    const preload = project.write(
      "no-links.cjs",
      `
      const fs = require("node:fs")
      const link = fs.linkSync
      fs.linkSync = (from, to) => {
        if (to === ${JSON.stringify(path)}) throw new Error("ENOTSUP: hard links unavailable")
        return link(from, to)
      }
      require("node:module").syncBuiltinESMExports()
      `,
    )

    const result = cli(project, ["setup"], preload)

    expect(result.status).toBe(1)
    expect(result.stdout + result.stderr).toContain("ENOTSUP: hard links unavailable")
    expect(project.exists(CONFIG)).toBe(false)
    expect(readdirSync(dirname(path)).filter((name) => name.endsWith(".tmp"))).toEqual([])
  })

  it.each(["--force", "--upgrade"])("preserves role bytes when %s cannot publish", (flag) => {
    const project = new Project()
    expect(cli(project, ["setup"]).status).toBe(0)
    const installed = project.read(ROLE)
    const original = flag === "--force" ? "# Local role\n" : `${installed}local edit\n`
    const path = project.write(ROLE, original)
    if (process.platform !== "win32") chmodSync(path, 0o640)
    const { mode, uid, gid } = statSync(path)
    const preload = project.write(
      "deny-rename.cjs",
      `
      const fs = require("node:fs")
      const rename = fs.renameSync
      fs.renameSync = (from, to) => {
        if (to === ${JSON.stringify(path)}) throw new Error("injected rename failure")
        return rename(from, to)
      }
      require("node:module").syncBuiltinESMExports()
      `,
    )

    const attempt = cli(project, ["setup", flag], preload)

    expect(attempt.status).toBe(1)
    expect(attempt.stdout + attempt.stderr).toContain("injected rename failure")
    expect(readFileSync(path)).toEqual(Buffer.from(original))
    expect(statSync(path)).toMatchObject({ mode, uid, gid })
    expect(readdirSync(dirname(path)).filter((name) => name.endsWith(".tmp"))).toEqual([])

    expect(cli(project, ["setup", flag]).status).toBe(0)
    expect(installedPayload(project.read(ROLE))).toBe(installedPayload(installed))
    expect(statSync(path)).toMatchObject({ mode, uid, gid })
  })
})

/** Removal requires the original stamp and destination as well as an unchanged body. */
it.each(["stamp version", "stamp whitespace", "renamed copy"])("keeps role with changed %s", (change) => {
  const project = new Project()
  expect(cli(project, ["setup"]).status).toBe(0)
  const original = project.read(ROLE)
  const file = change === "renamed copy" ? "config/agents/copied.md" : ROLE
  const edited = original.replace(/^<!-- opencode-rig: v\S+.* -->$/m, (stamp) => {
    if (change === "stamp version") return stamp.replace(/v\S+/, "v999.0.0")
    return change === "stamp whitespace" ? ` ${stamp}` : stamp
  })
  project.write(file, edited)

  const result = cli(project, ["remove"])

  expect(result.status).toBe(0)
  expect(project.read(file)).toBe(edited)
  expect(project.exists("config/agents/rig-challenger.md")).toBe(false)
})

/** An identical copy at the original path has a different file identity. */
it("keeps byte-identical replacement at its installed path", () => {
  const project = new Project()
  expect(cli(project, ["setup"]).status).toBe(0)
  const installed = project.read(ROLE)
  renameSync(project.write("replacement", installed), project.path(ROLE))

  expect(cli(project, ["remove"]).status).toBe(0)
  expect(project.read(ROLE)).toBe(installed)
  expect(project.exists("config/agents/rig-challenger.md")).toBe(false)
})

/** Global instructions need exact bytes and original file identity before deletion. */
it.each(["byte-identical replacement", "missing final newline"])("keeps global instructions with %s", (change) => {
  const project = new Project()
  expect(cli(project, ["setup"]).status).toBe(0)
  const installed = project.read(AGENTS)
  const expected = change === "missing final newline" ? installed.slice(0, -1) : installed
  if (change === "missing final newline") {
    project.write(AGENTS, expected)
  } else {
    renameSync(project.write("replacement", expected), project.path(AGENTS))
    expect(cli(project, ["setup"]).status).toBe(0)
  }

  expect(cli(project, ["remove"]).status).toBe(0)
  expect(project.read(AGENTS)).toBe(expected)
  expect(project.exists(ROLE)).toBe(false)
})

/**
 * NTFS file ids use all 64 bits, so two files can share one `Number`. The preload moves every id out of `Number`
 * precision on any host: exact ids stay distinct, `Number` ids collapse into one.
 */
const HIGH_FILE_IDS = `const fs = require("node:fs")
for (const name of ["lstatSync", "fstatSync", "statSync"]) {
  const real = fs[name]
  fs[name] = (target, options) => {
    const exact = real(target, { ...options, bigint: true })
    if (!exact) return exact
    exact.ino += 1n << 90n
    if (options?.bigint) return exact
    const stats = real(target, options)
    stats.ino = Number(exact.ino)
    return stats
  }
}
require("node:module").syncBuiltinESMExports()
`

it.each([AGENTS, ROLE])("keeps replaced %s when file ids exceed Number precision", (file) => {
  const project = new Project()
  const preload = project.write("high-file-ids.cjs", HIGH_FILE_IDS)
  expect(cli(project, ["setup"], preload).status).toBe(0)
  const installed = project.read(file)
  renameSync(project.write("replacement", installed), project.path(file))

  expect(cli(project, ["remove"], preload).status).toBe(0)
  expect(project.exists(file)).toBe(true)
  expect(project.read(file)).toBe(installed)
})

/** An editor that saves by rename gives the file a new identity; the user's text must not pin the block. */
it("removes only the block after the instructions are saved by rename with added text", () => {
  const project = new Project()
  expect(cli(project, ["setup"]).status).toBe(0)
  const added = "# My notes\n"
  renameSync(project.write("replacement", `${project.read(AGENTS)}${added}`), project.path(AGENTS))

  expect(cli(project, ["remove"]).status).toBe(0)
  expect(project.read(AGENTS)).toBe(added)
})

/** A directory link introduced after the card read cannot redirect removal. */
it("keeps role when its directory becomes a junction after reading", () => {
  const project = new Project()
  expect(cli(project, ["setup"]).status).toBe(0)
  const original = project.read(ROLE)
  const preload = project.write(
    "move-directory.cjs",
    `
    const fs = require("node:fs")
    const read = fs.readFileSync
    fs.readFileSync = (file, ...args) => {
      const contents = read(file, ...args)
      if (file === ${JSON.stringify(project.path(ROLE))}) {
        const dir = ${JSON.stringify(project.path("config/agents"))}
        const moved = ${JSON.stringify(project.path("moved"))}
        fs.renameSync(dir, moved)
        fs.symlinkSync(moved, dir, "junction")
      }
      return contents
    }
    require("node:module").syncBuiltinESMExports()
    `,
  )

  const result = cli(project, ["remove"], preload)

  expect(result.status).toBe(1)
  expect(result.stdout).toMatch(/kept\s+rig-auditor\.md.*symlink/)
  expect(project.read("moved/rig-auditor.md")).toBe(original)
})

/** Adoption keeps Markdown delimiters on their own lines and removal restores the suffix. */
it("keeps an adopted closing fence and adjacent markers on separate lines", () => {
  const project = new Project()
  const claude = "home/.claude/CLAUDE.md"
  const source = "```js\nexample()\n```"
  const user = "# Local rules without a final newline"
  expect(cli(project, ["setup"]).status).toBe(0)
  project.write(AGENTS, project.read(AGENTS) + user)
  project.write(claude, source)

  expect(cli(project, ["setup", "--adopt-claude-instructions"]).status).toBe(0)
  expect(project.read(AGENTS)).toMatch(/final newline\n<!-- opencode-rig:adopted-claude .+ -->\n```js/)
  expect(project.read(AGENTS)).toContain(`${source}\n<!-- opencode-rig:adopted-claude`)
  expect(project.read(AGENTS)).toMatch(/ end -->\n$/)
  expect(cli(project, ["remove"]).status).toBe(0)
  expect(project.read(AGENTS)).toBe(user)
})

/** An edited suffix invalidates the provenance of the newline before an adoption. */
it("keeps user newline added before adoption marker", () => {
  const project = new Project()
  const user = "Local text"
  const inserted = "# Added\n"
  expect(cli(project, ["setup"]).status).toBe(0)
  project.write(AGENTS, project.read(AGENTS) + user)
  project.write("home/.claude/CLAUDE.md", "Copied text\n")
  expect(cli(project, ["setup", "--adopt-claude-instructions"]).status).toBe(0)
  const text = project.read(AGENTS).replace(`${user}\n`, `${user}\n${inserted}`)
  project.write(AGENTS, text)

  expect(cli(project, ["remove"]).status).toBe(0)
  expect(project.read(AGENTS)).toBe(`${user}\n${inserted}`)
})

/** Existing source line endings belong to the copied text. */
it.each(["\n", "\r\n", "\r"])("keeps source ending %j in an edited adoption", (ending) => {
  const project = new Project()
  const source = `Copied text${ending}`
  const edited = `Edited text${ending}`
  project.write("home/.claude/CLAUDE.md", source)
  expect(cli(project, ["setup", "--adopt-claude-instructions"]).status).toBe(0)
  const text = project.read(AGENTS)
  expect(text).toContain(`${source}<!-- opencode-rig:adopted-claude`)
  project.write(AGENTS, text.replace(source, edited))

  expect(cli(project, ["remove"]).status).toBe(0)
  expect(project.read(AGENTS)).toBe(edited)
})

/** Removal finds the adopted bytes without claiming user text inserted before them. */
it("removes shifted adoption and preserves inserted bytes", () => {
  const project = new Project()
  const inserted = "\uFEFF# New local rules\r\n"
  project.write("home/.claude/CLAUDE.md", "Keep this source intact.\n")
  expect(cli(project, ["setup", "--adopt-claude-instructions"]).status).toBe(0)
  project.write(AGENTS, project.read(AGENTS).replace(/(delivery-principles end -->\n)/, `$1${inserted}`))

  expect(cli(project, ["remove"]).status).toBe(0)
  expect(readFileSync(project.path(AGENTS))).toEqual(Buffer.from(inserted))
})

/** A user extension within the adopted span keeps the whole edited copy. */
it("keeps adoption when user extends its final line", () => {
  const project = new Project()
  const original = "Keep the original sentence."
  const edited = `${original} Also retain this.`
  project.write("home/.claude/CLAUDE.md", original)
  expect(cli(project, ["setup", "--adopt-claude-instructions"]).status).toBe(0)
  project.write(AGENTS, project.read(AGENTS).replace(original, edited))

  const result = cli(project, ["remove"])

  expect(result.status).toBe(0)
  expect(result.stdout).toContain("kept 1 adoption(s)")
  expect(project.read(AGENTS)).toBe(edited)
})

/** A refused card does not strand later role cards or global instructions. */
it("continues removal past directory named as role card", () => {
  const project = new Project()
  expect(cli(project, ["setup"]).status).toBe(0)
  project.write("config/agents/00-refused.md/keep", "local bytes")

  const result = cli(project, ["remove"])

  expect(result.status).toBe(1)
  expect(result.stdout).toMatch(/kept\s+00-refused\.md.*not a regular file/)
  expect(result.stdout).toContain("8 removed, 1 kept.")
  expect(project.exists(ROLE)).toBe(false)
  expect(project.exists(AGENTS)).toBe(false)
  expect(project.read("config/agents/00-refused.md/keep")).toBe("local bytes")
})

/** Rewrite refusal leaves the target and its other hard link on the original inode. */
it("reports hard links before rewriting user configuration", () => {
  const project = new Project()
  const config = project.write(CONFIG, '{"theme":"local"}\n')
  const alias = project.path("config-alias")
  linkSync(config, alias)
  const { dev, ino } = statSync(config)

  const result = cli(project, ["setup"])

  expect(result.status).toBe(1)
  expect(result.stdout).toMatch(/hard links.*atomic rewrite/i)
  expect(readFileSync(config)).toEqual(readFileSync(alias))
  expect(statSync(config)).toMatchObject({ dev, ino, nlink: 2 })
  expect(statSync(alias)).toMatchObject({ dev, ino, nlink: 2 })
})

/** Removal keeps both names of an installed file with a second hard link. */
it("keeps hard-linked role during removal", () => {
  const project = new Project()
  expect(cli(project, ["setup"]).status).toBe(0)
  const role = project.path(ROLE)
  const alias = project.path("role-alias")
  const original = readFileSync(role)
  linkSync(role, alias)
  const { dev, ino } = statSync(role)

  const result = cli(project, ["remove"])

  expect(result.status).toBe(1)
  expect(result.stdout).toMatch(/hard links; refusing to remove/)
  expect(readFileSync(role)).toEqual(original)
  expect(readFileSync(alias)).toEqual(original)
  expect(statSync(role)).toMatchObject({ dev, ino, nlink: 2 })
  expect(statSync(alias)).toMatchObject({ dev, ino, nlink: 2 })
})

/** The parser accepts a UTF-8 BOM while the atomic merge keeps it in the file. */
it.each(["opencode.jsonc", "opencode.json"])("merges BOM-prefixed %s without dropping BOM", (name) => {
  const project = new Project()
  const file = `config/${name}`
  project.write(file, '\uFEFF{"theme":"local"}\n')

  expect(cli(project, ["setup"]).status).toBe(0)
  const merged = project.read(file)
  expect(merged.startsWith("\uFEFF{")).toBe(true)
  expect(parse(merged.slice(1))).toMatchObject({ theme: "local", permissions: SHIPPED })
  expect(cli(project, ["doctor"]).status).toBe(0)
})

/** A read-only diagnosis names the unsafe path without describing a write attempt. */
it("reports symlinked destination as uninspected during check", () => {
  const project = new Project()
  project.write("outside/keep", "local bytes")
  symlinkSync(project.path("outside"), project.path("config"), "junction")

  const result = cli(project, ["check"])

  expect(result.status).toBe(1)
  expect(result.stderr).toMatch(/symlink.*not inspected/)
  expect(result.stderr).not.toContain("refusing to write")
  expect(readdirSync(project.path("outside"))).toEqual(["keep"])
})

/** Removing the shipped policy comment leaves one blank line between visible paragraphs. */
it("keeps single blank line around stripped source comment", () => {
  const project = new Project()
  expect(cli(project, ["setup"]).status).toBe(0)

  expect(project.read(AGENTS)).not.toMatch(/\n{3}/)
})

/** Missing cards advertise a repair that can clear the same selected check. */
it("prints repair command with selected check scope", () => {
  const project = new Project()

  const result = cli(project, ["check", "--agents-only"])

  expect(result.status).toBe(1)
  expect(result.stdout).toContain("opencode-rig setup --agents-only")
  expect(result.stdout).not.toContain("setup --upgrade")
  expect(cli(project, ["setup", "--agents-only"]).status).toBe(0)
  expect(cli(project, ["check", "--agents-only"]).status).toBe(0)
  expect(project.exists(CONFIG)).toBe(false)
})

it.each(["body edit", "extra stamp"])("keeps role with %s and finishes removal", (edit) => {
  const project = new Project()
  expect(cli(project, ["setup"]).status).toBe(0)
  const installed = project.read(ROLE)
  const addition = edit === "extra stamp" ? installed.match(/^<!-- opencode-rig:.* -->$/m)?.[0] : "local edit"
  expect(addition).toBeDefined()
  const edited = `${installed}${addition}\n`
  const role = project.write(ROLE, edited)

  const result = cli(project, ["remove"])

  expect(result.status).toBe(0)
  expect(result.stdout).toMatch(/kept\s+rig-auditor\.md.*edited after install/)
  expect(result.stdout).toContain("7 removed, 1 kept.")
  expect(readFileSync(role)).toEqual(Buffer.from(edited))
  expect(readdirSync(dirname(role))).toEqual(["rig-auditor.md"])
  expect(project.exists(AGENTS)).toBe(false)
})

/** Pruning still removes cards an earlier roster installed, unless an edit wins the race. */
it("keeps retired role saved during pruning and removes unchanged roles", () => {
  const project = new Project()
  const older = new Project()
  const source = JSON.parse(readFileSync(join(RESOURCES_DIR, "agents.json"), "utf8"))
  const card = readFileSync(join(RESOURCES_DIR, "roles/rig-auditor.md"), "utf8")
  older.write("package.json", readFileSync(join(PACKAGE_ROOT, "package.json"), "utf8"))
  older.write("src/resources/permissions.json", readFileSync(join(RESOURCES_DIR, "permissions.json"), "utf8"))
  older.write("src/resources/roles/retired.md", card)
  older.write("src/resources/roles/retired-unchanged.md", card)
  older.write(
    "src/resources/agents.json",
    JSON.stringify({
      schema: source.schema,
      agents: { retired: source.agents["rig-auditor"], "retired-unchanged": source.agents["rig-auditor"] },
    }),
  )
  const olderCli = older.write("bin/opencode-rig.mjs", readFileSync(CLI, "utf8"))
  expect(cli(project, ["setup", "--agents-only"], undefined, olderCli).status).toBe(0)

  const file = "config/agents/retired.md"
  const unchanged = "config/agents/retired-unchanged.md"
  const path = project.path(file)
  const edited = `${project.read(file)}local edit\n`
  const preload = project.write(
    "save-before-prune.cjs",
    `
    const fs = require("node:fs")
    const read = fs.readFileSync
    let saved = false
    fs.readFileSync = (file, ...args) => {
      const contents = read(file, ...args)
      if (file === ${JSON.stringify(path)} && !saved) {
        saved = true
        fs.writeFileSync(file, ${JSON.stringify(edited)})
      }
      return contents
    }
    require("node:module").syncBuiltinESMExports()
    `,
  )

  const result = cli(project, ["setup", "--prune-extra"], preload)

  expect(project.exists(file)).toBe(true)
  expect(project.read(file)).toBe(edited)
  expect(result.stdout).toMatch(/KEEP\s+retired\.md.*changed/)
  expect(result.stdout).toMatch(/PRUNE\s+retired-unchanged\.md/)
  expect(project.exists(unchanged)).toBe(false)
  expect(result.status).toBe(1)
})

describe("permission merge", () => {
  const push = { action: "shell", resource: "git push*", effect: "deny" }
  const userRules = [push]
  const cases = [
    { name: "LF with trailing comma", head: '{\n  "permissions"  :[', tail: "" },
    { name: "CRLF with trailing comma", head: '{\r\n  "permissions"  :[', tail: "" },
    { name: "empty array with comment", head: '{\n "permissions": [', tail: " /* empty on purpose */ ]\n}\n" },
    { name: "missing key with trailing comma", head: "{", tail: '\r\n  // theme\r\n  "theme":"dark",\r\n}\r\n' },
    { name: "missing key in empty object", head: "{", tail: " /* empty on purpose */ }" },
  ]

  it.each(cases)("inserts rules and preserves original bytes for $name", ({ head, tail }) => {
    const project = new Project()
    const newline = head.includes("\r\n") || tail.includes("\r\n") ? "\r\n" : "\n"
    const existing = tail ? [] : userRules
    const remainder =
      tail ||
      ["", "    // Local rule", `    ${JSON.stringify(push)}, // Keep this effect`, "  ],", "}", ""].join(newline)
    project.write(CONFIG, head + remainder)

    expect(cli(project, ["setup"]).status).toBe(0)

    const merged = project.read(CONFIG)
    expect(merged.startsWith(head)).toBe(true)
    expect(merged.endsWith(remainder)).toBe(true)
    if (newline === "\r\n") expect(merged.replaceAll("\r\n", "")).not.toContain("\n")
    const errors: Parameters<typeof parse>[1] = []
    const parsed = parse(merged, errors, { allowTrailingComma: true })
    expect(errors).toEqual([])
    const missing = existing.length ? SHIPPED.filter((rule: typeof push) => rule.resource !== push.resource) : SHIPPED
    expect(parsed.permissions).toEqual([...missing, ...existing])
    expect(cli(project, ["setup"]).status).toBe(0)
    expect(project.read(CONFIG)).toBe(merged)
  })
})
