/**
 * Coverage obligation: every command a shipped skill or role instructs is
 * provable by a positive model or routed to a plugin tool.
 *
 * The extractor is positive: only fenced shell blocks and inline code spans that
 * name a modelled shell program are candidates. Everything else (JSON keys, tool
 * arguments, prose nouns, negated examples) is not a command instruction. A
 * candidate that no prover accepts fails the test with its `file:line`.
 */
import { readFileSync, readdirSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, relative } from "node:path"
import { describe, expect, it } from "vitest"
import {
  analyzeBlock,
  blueprintSafe,
  normalizeCommand,
  templateSafe,
  type BlueprintManifest,
  type BlueprintTemplateEntry,
} from "../../src/blueprint.ts"
import { designedWriteSafe } from "../../src/designed-writes.ts"
import { inspectionSequence } from "../../src/inspection.ts"
import { PACKAGE_ROOT, RESOURCES_DIR } from "../helpers/harness.ts"

const MANIFEST = JSON.parse(readFileSync(join(RESOURCES_DIR, "blueprint-manifest.json"), "utf8")) as BlueprintManifest
const PROJECT_ROOT = PACKAGE_ROOT

/** Programs the hook grammar models as shell commands. */
const PROGRAMS = new Set([
  "git",
  "gh",
  "npm",
  "npx",
  "node",
  "python",
  "python3",
  "pytest",
  "uv",
  "sh",
  "bash",
  "zsh",
  "sed",
  "awk",
  "grep",
  "rg",
  "find",
  "xargs",
  "ls",
  "cat",
  "head",
  "tail",
  "wc",
  "sort",
  "uniq",
  "cut",
  "tr",
  "jq",
  "shasum",
  "sha256sum",
  "cd",
  "mkdir",
  "rm",
  "cp",
  "mv",
  "touch",
  "env",
  "printf",
  "echo",
  "test",
  "diff",
  "stat",
  "du",
  "date",
  "tar",
])

/** Bare program mentions, option fragments and generic forms are prose, not instructions. */
const FRAGMENTS = new Set([
  "cd",
  "rm",
  "ls",
  "head",
  "tail",
  "grep",
  "rg",
  "sed",
  "find",
  "sort",
  "gh",
  "git -C",
  "python3 -c",
  "sha256sum",
])

/** A designed verb written in prose; the absolute path and SHA are described beside it. */
const DESIGNED_PREFIX: readonly { readonly prefix: string; readonly suffix: string }[] = [
  {
    prefix: "git worktree add --detach",
    suffix: `${join(tmpdir(), "opencode", "review-pr3107").replaceAll("\\", "/")} 0123456789abcdef0123456789abcdef01234567`,
  },
  { prefix: "git worktree remove --force", suffix: join(tmpdir(), "opencode", "review-pr3107").replaceAll("\\", "/") },
]

/** Literal witnesses for named slots; an unknown slot is a generic form and is skipped. */
const SLOT_SAMPLES: Readonly<Record<string, string>> = {
  n: "3107",
  pr: "3107",
  sha12: "0123456789ab",
  sha40: "0123456789abcdef0123456789abcdef01234567",
  "verified-sha": "0123456789abcdef0123456789abcdef01234567",
  ref: "refs/heads/main",
  "pr-repo-url": "https://github.com/owner/repo",
  repo: "owner/repo",
}

const SLOT = /<([a-z][a-z0-9-]*)>/g

/** Doc spellings whose slot is not a manifest-token name. */
function normalizePlaceholders(text: string): string {
  return text.replaceAll("<verified SHA>", "<verified-sha>").replaceAll("<owner/repo>", "<repo>")
}

function filled(text: string): { witness: string; template: string; slots: string[] } | undefined {
  const template = normalizePlaceholders(text)
  let witness = ""
  let last = 0
  let unknown = false
  const slots: string[] = []
  for (const match of template.matchAll(SLOT)) {
    witness += template.slice(last, match.index)
    const name = match[1]!
    const value = SLOT_SAMPLES[name]
    if (value === undefined) unknown = true
    witness += value ?? match[0]
    slots.push(name)
    last = match.index + match[0].length
  }
  witness += template.slice(last)
  if (unknown || slots.length === 0) return undefined
  return { witness, template, slots: [...new Set(slots)] }
}

function routedByTool(lines: readonly string[], index: number): boolean {
  const window = lines.slice(Math.max(0, index - 3), index + 2).join("\n")
  return /\brig_(?:review_prepare|script|gate|sandbox|trust)\b/.test(window)
}

function proven(command: string, template?: BlueprintTemplateEntry): boolean {
  if (!normalizeCommand(command).safe) return false
  if (blueprintSafe(command, MANIFEST)) return true
  if (template && templateSafe(command, { ...MANIFEST, entries: { ...MANIFEST.entries, synthetic: template } }))
    return true
  if (designedWriteSafe(command, { projectRoot: PROJECT_ROOT }).ok) return true
  return inspectionSequence(command, PROJECT_ROOT, "standard", () => true).ok
}

interface Candidate {
  readonly src: string
  readonly command: string
  readonly template?: BlueprintTemplateEntry
}

function markdownFiles(): { file: string; text: string }[] {
  const files: { file: string; text: string }[] = []
  for (const root of ["skills", "roles", "references"]) {
    const directory = join(RESOURCES_DIR, root)
    const walk = (path: string) => {
      for (const entry of readdirSync(path, { withFileTypes: true })) {
        const child = join(path, entry.name)
        if (entry.isDirectory()) walk(child)
        else if (entry.name.endsWith(".md")) files.push({ file: child, text: readFileSync(child, "utf8") })
      }
    }
    walk(directory)
  }
  return files.sort((left, right) => left.file.localeCompare(right.file))
}

/** The one spelling of a shipped file's name, with `/` on every OS, for candidates and lookups alike. */
function sourceKey(file: string): string {
  return relative(PACKAGE_ROOT, file).split("\\").join("/")
}

/** Every instructed command, with its `file:line` and optional template form. */
function candidates(): Candidate[] {
  const found: Candidate[] = []
  for (const { file, text } of markdownFiles()) {
    const src = sourceKey(file)
    const normalized = text.replace(/\r\n/g, "\n")
    const lines = normalized.split("\n")

    // Every safe fenced shell block is a command surface; its fragments must pass a prover.
    for (const match of normalized.matchAll(/^```(bash|sh)[ \t]*\n([\s\S]*?)^```[ \t]*$/gm)) {
      const line = normalized.slice(0, match.index).split("\n").length
      const block = analyzeBlock(match[2]!)
      if (!block.safe) continue
      for (const fragment of block.fragments) found.push({ src: `${src}:${line}`, command: fragment })
    }

    lines.forEach((line, index) => {
      for (const span of line.matchAll(/`([^`\n]+)`/g)) {
        const command = span[1]!.trim()
        const first = command.split(/\s+/)[0]!
        if (!PROGRAMS.has(first) || FRAGMENTS.has(command)) continue
        // A form written in prose, not a concrete instruction.
        if (/<command>/.test(command)) continue
        // Negated examples name the form to avoid.
        const before = line.slice(0, span.index).toLowerCase()
        if (/\b(?:not|never|instead of|do not|don't)\s+$/.test(before)) continue
        const slot = filled(command)
        if (slot) {
          found.push({
            src: `${src}:${index + 1}`,
            command: slot.witness,
            template: { kind: "template", src: `${src}:${index + 1}`, template: slot.template, slots: slot.slots },
          })
          continue
        }
        const designed = DESIGNED_PREFIX.find((entry) => command === entry.prefix)
        if (designed) {
          found.push({ src: `${src}:${index + 1}`, command: `${command} ${designed.suffix}` })
          continue
        }
        found.push({ src: `${src}:${index + 1}`, command })
      }
    })
  }
  return found
}

describe("shipped command coverage", () => {
  it("proves every instructed command or routes it to a plugin tool", () => {
    const files = new Map(markdownFiles().map(({ file, text }) => [sourceKey(file), text]))
    const unprovable: string[] = []
    for (const candidate of candidates()) {
      if (proven(candidate.command, candidate.template)) continue
      const path = candidate.src.split(":")[0]!
      const line = Number(candidate.src.split(":").at(-1))
      if (routedByTool(files.get(path)!.split("\n"), line - 1)) continue
      unprovable.push(`${candidate.src}: ${candidate.command}`)
    }
    expect(unprovable, unprovable.join("\n")).toEqual([])
  })

  it("fails closed on an unprovable command", () => {
    expect(proven("git push origin main")).toBe(false)
    expect(proven("python3 -c 'import os'")).toBe(false)
    expect(proven("mkdir -p /tmp/x")).toBe(false)
  })
})
