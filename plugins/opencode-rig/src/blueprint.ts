/**
 * Shipped command blocks: exact-text provenance for the commands the workflows
 * publish.
 *
 * A block is eligible only when it is literal at run time. Its top-level
 * fragments are normalized the same way at build and run time, and each
 * fragment's SHA-256 names the manifest entry. A compound command is allowed
 * only when every fragment is shipped; the whole-block digest is audit only.
 *
 * A parameterized template is a shipped fragment with named `<slot-name>`
 * placeholders. It is recorded as a `template` entry and proves a concrete
 * command only when the text is exactly the template with every slot filled
 * by a literal value; exact-text matching is unchanged.
 */

import { isAbsolute, resolve } from "node:path"
import { sha256 } from "./digest.ts"
import { classifyCommand } from "./guardrails.ts"

export interface BlueprintLiteralEntry {
  readonly kind: "command" | "block"
  /** Representative source; an identical command in another block shares this entry. */
  readonly src: string
}

export interface BlueprintTemplateEntry {
  readonly kind: "template"
  readonly src: string
  /** Normalized fragment text with named `<slot-name>` placeholders. */
  readonly template: string
  /** Distinct slot names in first-appearance order. */
  readonly slots: readonly string[]
}

export type BlueprintEntry = BlueprintLiteralEntry | BlueprintTemplateEntry

export interface BlueprintManifest {
  readonly schema: 1
  readonly plugin: string
  readonly entries: Readonly<Record<string, BlueprintEntry>>
  readonly skipped: readonly { src: string; reason: string }[]
}

export interface NormalizedCommand {
  readonly text: string
  readonly safe: boolean
  readonly reason?: string
}

/** Identify quote boundaries shared by normalization and fragment splitting. */
function isShellQuote(char: string): char is "'" | '"' | "`" {
  return char === "'" || char === '"' || char === "`"
}

/** Strip comments and normalize line endings and blank runs outside quotes. */
function normalizeUnquotedText(text: string): string | undefined {
  let out = ""
  let quote: "'" | '"' | "`" | undefined
  let escaped = false
  let wordStart = true
  let trailingBlanks = 0
  for (let index = 0; index < text.length; index += 1) {
    let char = text[index]!
    if (escaped) {
      out += char
      escaped = false
      continue
    }
    if (char === "\\" && quote !== "'") {
      out += char
      escaped = true
      wordStart = false
      trailingBlanks = 0
      continue
    }
    // Shell expansions can nest quotes inside the surrounding quote span.
    if (char === "`" && quote === '"') return text
    if (char === "$" && quote !== "'") {
      const opening = text[index + 1]
      if (
        opening === "(" ||
        opening === "[" ||
        (opening === "{" && !/^\$\{(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[?#$!@*-])\}/.test(text.slice(index)))
      )
        return text
    }
    if (quote) {
      out += char
      if (char === quote) quote = undefined
      continue
    }
    if (isShellQuote(char)) {
      quote = char
      out += char
      wordStart = false
      trailingBlanks = 0
      continue
    }
    if (char === "#" && wordStart) {
      index = text.indexOf("\n", index)
      if (index === -1) break
      char = "\n"
    }
    // Only blanks scanned outside quotes can be trimmed from a line.
    if (char === "\n") {
      if (trailingBlanks) out = out.slice(0, -trailingBlanks)
      if (!out.endsWith("\n\n")) out += char
    } else out += char
    trailingBlanks = /[ \t]/.test(char) ? trailingBlanks + 1 : 0
    wordStart = /[ \t\n]/.test(char)
  }
  return quote === undefined ? out.replace(/^[ \t\n]+|[ \t\n]+$/g, "") : undefined
}

/** Normalize whitespace and comments in a literal shell block. */
export function normalizeCommand(text: string): NormalizedCommand {
  // The shell can keep a carriage return in an argument even before LF.
  // Refuse it before trimming or comparing the command with shipped text.
  if (
    /[\u0000-\u0008\u000B-\u001F\u007F\u0085\u00A0\u1680\u2000-\u200A\u2028\u2029\u202F\u205F\u3000\uFEFF]/.test(text)
  )
    return { text, safe: false, reason: "non-ASCII whitespace or control character" }
  const normalized = normalizeUnquotedText(text)
  if (normalized === undefined) return { text, safe: false, reason: "unterminated quote" }
  if (!normalized) return { text: normalized, safe: false, reason: "empty block" }
  if (normalized.includes("<<")) return { text: normalized, safe: false, reason: "heredoc" }
  if (/\\\n/.test(normalized)) return { text: normalized, safe: false, reason: "line continuation" }
  return { text: normalized, safe: true }
}

interface ShellFragment {
  readonly text: string
  readonly next?: string
}

const SHELL_SEPARATORS = new Set(["\n", ";", "|", "&"])
const DOUBLE_SEPARATORS = new Set(["&&", "||"])
const DESCRIPTOR_REDIRECTS = new Set(["<&", ">&"])

/** Keep shell separators alongside their fragments so consumers can prove control flow. */
function shellFragments(text: string): ShellFragment[] {
  const fragments: ShellFragment[] = []
  let current = ""
  let quote: "'" | '"' | "`" | undefined
  let escaped = false
  const push = (next?: string) => {
    const fragment = current.trim()
    if (fragment || next !== "\n") fragments.push({ text: fragment, next })
    current = ""
  }
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index]!
    if (escaped) {
      current += char
      escaped = false
      continue
    }
    if (char === "\\" && quote !== "'") {
      current += char
      escaped = true
      continue
    }
    if (quote) {
      current += char
      if (char === quote) quote = undefined
      continue
    }
    if (isShellQuote(char)) {
      quote = char
      current += char
      continue
    }
    const pair = text.slice(index, index + 2)
    if (DESCRIPTOR_REDIRECTS.has(pair)) {
      current += pair
      index += 1
      continue
    }
    if (SHELL_SEPARATORS.has(char)) {
      const operator = DOUBLE_SEPARATORS.has(pair) ? pair : char
      push(operator)
      index += operator.length - 1
      continue
    }
    current += char
  }
  push()
  return fragments
}

/** Return the text fragments used by the manifest, omitting empty pieces. */
export function splitFragments(text: string): string[] {
  return shellFragments(text)
    .map((fragment) => fragment.text)
    .filter(Boolean)
}

const SLOT_TOKEN = /<([a-z][a-z0-9-]*)>/g

/** Split a template into literal parts and named slots, or refuse a malformed one. */
function templateParts(template: string): { literals: string[]; slots: string[] } | undefined {
  const literals: string[] = []
  const slots: string[] = []
  let last = 0
  for (const match of template.matchAll(SLOT_TOKEN)) {
    literals.push(template.slice(last, match.index))
    slots.push(match[1]!)
    last = match.index + match[0].length
  }
  literals.push(template.slice(last))
  if (slots.length === 0) return undefined
  // Every angle bracket must belong to a slot: a stray one is a redirect, and
  // an expansion would change the text the manifest claims to prove.
  if (literals.some((part) => /[<>$`]/.test(part))) return undefined
  // Adjacent slots have no deterministic boundary between their values.
  if (literals.slice(1, -1).some((part) => part === "")) return undefined
  return { literals, slots }
}

/** A slot value must be inert literal text: no expansion, metacharacter, quote or whitespace. */
function literalSlot(value: string): boolean {
  return value.length > 0 && !/[\s"'`$\\*?[\]{}()<>|;&]/.test(value) && !value.startsWith("-") && !value.startsWith("~")
}

/** Prove the fragment is exactly the template with every slot filled by a literal value. */
function fillTemplate(fragment: string, template: string): boolean {
  const parts = templateParts(template)
  if (!parts) return false
  const { literals, slots } = parts
  if (!fragment.startsWith(literals[0]!)) return false
  let position = literals[0]!.length
  const bound = new Map<string, string>()
  for (let index = 0; index < slots.length; index += 1) {
    const next = literals[index + 1]!
    const end = next ? fragment.indexOf(next, position) : fragment.length
    if (end <= position) return false
    const value = fragment.slice(position, end)
    if (!literalSlot(value)) return false
    const name = slots[index]!
    const prior = bound.get(name)
    if (prior !== undefined && prior !== value) return false
    bound.set(name, value)
    position = end + next.length
  }
  return position === fragment.length
}

/** Read the only directory-changing form eligible for automatic permission. */
function literalCd(text: string): string | undefined {
  const match = /^cd[ \t]+(?:"([^"\\]+)"|'([^']+)'|([^\s"'\\;&|<>]+))$/.exec(text)
  const target = match?.[1] ?? match?.[2] ?? match?.[3]
  if (!target || !isAbsolute(target) || /[$`\r\n*?[\]{}()<>]/.test(target)) return undefined
  if (target.split(/[\\/]/).some((segment) => segment === "." || segment === "..")) return undefined
  return resolve(target)
}

/** Prove that every command runs from one directory, with an optional leading literal cd. */
function commandLayout(text: string): { fragments: ShellFragment[]; directory?: string } | undefined {
  const fragments = shellFragments(text)
  if (!fragments.at(-1)?.text && [";", "\n"].includes(fragments.at(-2)?.next ?? "")) fragments.pop()
  if (fragments.some((fragment) => !fragment.text || fragment.next === "&")) return undefined
  const first = fragments[0]!
  const directory = first.next === "&&" ? literalCd(first.text) : undefined
  const commands = directory === undefined ? fragments : fragments.slice(1)
  if (commands.some((fragment) => classifyCommand(fragment.text).changesDirectory)) return undefined
  // A fallback branch or independent list item could run even when cd fails.
  if (directory !== undefined && commands.some((fragment) => ![undefined, "&&", "|"].includes(fragment.next)))
    return undefined
  return { fragments, directory }
}

export interface EffectiveCommand {
  readonly directory: string
  readonly command: string
  readonly prefixed: boolean
}

/** Resolve a shell sequence whose directory is established before any command runs. */
export function effectiveCommand(command: string, projectRoot: string): EffectiveCommand | undefined {
  const normalized = normalizeCommand(command)
  if (!normalized.safe) return undefined
  const layout = commandLayout(normalized.text)
  if (!layout) return undefined
  if (layout.directory === undefined) return { directory: projectRoot, command: normalized.text, prefixed: false }
  const rest = layout.fragments
    .slice(1)
    .map(({ text, next }) => (next ? `${text} ${next}` : text))
    .join(" ")
  return { directory: layout.directory, command: rest, prefixed: true }
}

export interface AnalyzedBlock {
  readonly safe: boolean
  readonly text: string
  readonly fragments: readonly string[]
  readonly reason?: string
}

/** Analyze a published block for eligibility and its fragments. */
export function analyzeBlock(text: string): AnalyzedBlock {
  const normalized = normalizeCommand(text)
  if (!normalized.safe) return { safe: false, text: normalized.text, fragments: [], reason: normalized.reason }
  const fragments = splitFragments(normalized.text)
  if (fragments.length === 0) return { safe: false, text: normalized.text, fragments: [], reason: "empty block" }
  // A literal block cannot contain an expansion, substitution or redirect: the
  // shell would change the text this manifest claims to prove. A parameterized
  // template is the one exception: every angle bracket belongs to a named slot
  // whose runtime value is validated as a literal.
  for (const fragment of fragments) {
    if (/[<>$`]/.test(fragment) && !templateParts(fragment))
      return { safe: false, text: normalized.text, fragments, reason: "runtime value or redirect" }
  }
  return { safe: true, text: normalized.text, fragments }
}

/** Require shipped fragments and a proven directory, checking prefix trust when supplied. */
export function blueprintSafe(
  command: string,
  manifest: BlueprintManifest,
  trustedDirectory?: (directory: string) => boolean,
): boolean {
  const normalized = normalizeCommand(command)
  if (!normalized.safe) return false
  const layout = commandLayout(normalized.text)
  if (!layout || !layout.fragments.every(({ text }) => manifest.entries[sha256(text)]?.kind === "command")) return false
  return layout.directory === undefined || (trustedDirectory?.(layout.directory) ?? true)
}

/**
 * Prove a command against shipped templates: every fragment is an exact shipped
 * command or a template whose slots are all filled by literal values. The
 * layout and directory-trust rules are the same as `blueprintSafe`.
 */
export function templateSafe(
  command: string,
  manifest: BlueprintManifest,
  trustedDirectory?: (directory: string) => boolean,
): boolean {
  const normalized = normalizeCommand(command)
  if (!normalized.safe) return false
  const layout = commandLayout(normalized.text)
  if (!layout) return false
  const templates = Object.values(manifest.entries).filter(
    (entry): entry is BlueprintTemplateEntry => entry.kind === "template",
  )
  const proven = (text: string): boolean =>
    manifest.entries[sha256(text)]?.kind === "command" || templates.some((entry) => fillTemplate(text, entry.template))
  if (!layout.fragments.every(({ text }) => proven(text))) return false
  return layout.directory === undefined || (trustedDirectory?.(layout.directory) ?? true)
}

/** Build a manifest from every analyzed block; pure so the harness can diff it. */
export function buildManifest(plugin: string, blocks: readonly { src: string; text: string }[]): BlueprintManifest {
  const entries: Record<string, BlueprintEntry> = {}
  const skipped: { src: string; reason: string }[] = []
  for (const block of blocks) {
    const analyzed = analyzeBlock(block.text)
    if (!analyzed.safe) {
      skipped.push({ src: block.src, reason: analyzed.reason ?? "ineligible" })
      continue
    }
    // A single-command block has one digest; the command view is the one the
    // runtime looks up, so it wins over the audit-only block view. A template
    // fragment is recorded with its slot names instead of an exact command.
    for (const fragment of analyzed.fragments) {
      const digest = sha256(fragment)
      const parts = templateParts(fragment)
      if (parts) {
        if (entries[digest]?.kind !== "template")
          entries[digest] = { kind: "template", src: block.src, template: fragment, slots: [...new Set(parts.slots)] }
      } else if (entries[digest]?.kind !== "command") entries[digest] = { kind: "command", src: block.src }
    }
    const blockDigest = sha256(analyzed.text)
    if (!entries[blockDigest]) entries[blockDigest] = { kind: "block", src: block.src }
  }
  return { schema: 1, plugin, entries, skipped }
}
