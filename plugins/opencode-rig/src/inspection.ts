/**
 * Positive read-only inspection model for role agents.
 *
 * The guardrail hook may turn the role's `shell: *` ask into allow only for a
 * command this module positively proves to be inspection or a configured
 * verification form, with no write or exec channel. It is stateless and reads
 * no configuration; every check is a function of the command text.
 */

import { lstatSync, realpathSync, statSync } from "node:fs"
import { dirname, isAbsolute, join, parse, relative, resolve, sep } from "node:path"
import { normalizeCommand, splitFragments } from "./blueprint.ts"
import {
  admittedAssignments,
  classifyCommand,
  parseSimpleCommand,
  programIdentity,
  readProgramArguments,
  shellGrammar,
  withoutNumericParameters,
  type GrammarRedirect,
  type GrammarWord,
} from "./guardrails.ts"
import type { GuardrailMode } from "./options.ts"
import { effectiveCommand } from "./trust.ts"

export interface InspectionVerdict {
  readonly ok: boolean
  readonly reason?: string
  /** A read-only inspection or a command that runs project code. */
  readonly kind?: "inspection" | "verification"
}

/** Read-only programs already modelled by the grammar; their options are checked there. */
const READERS = new Set(
  (
    "cat head tail grep egrep fgrep rgrep rg sed sort find ls wc cut tr comm cmp diff nl basename dirname " +
    "realpath stat file du df date pwd jq shasum sha256sum sha384sum sha512sum md5sum sha1sum cksum uniq " +
    "echo printf rev tac fold fmt expand unexpand column paste join tsort od hexdump strings base64 xxd zcat"
  ).split(" "),
)

/**
 * A plain literal word: unquoted characters from a positive path and option class, plus quoted
 * text that holds no expansion. Glob, brace, escape and expansion characters are outside it, so
 * an operand whose final paths depend on shell expansion is never judged by its spelling. An
 * unquoted `~` is admitted only after a name or revision character (`HEAD~1`): at the start of a
 * word, or after `=` or `:` in an assignment-shaped argument, the shell expands it to a home path.
 */
const PLAIN_WORD = /^(?:[A-Za-z0-9_./:@%+,=^-]|(?<=[A-Za-z0-9_.^-])~|'[^']*'|"[^"$`\\]*")*$/
/**
 * Admitted reader options that open paths no operand names: recursion that follows symbolic links
 * below its operands (GNU `grep -R`, `rg --follow`, `find -L`, `ls -L`, `du -L`, and `diff -r`,
 * which follows links by default) and checksum lists.
 */
const UNNAMED_PATH_OPTIONS: Readonly<Record<string, readonly string[]>> = {
  find: ["-L", "-follow"],
  grep: ["-R"],
  egrep: ["-R"],
  fgrep: ["-R"],
  rgrep: ["-R"],
  rg: ["-L", "--follow"],
  ls: ["-L"],
  du: ["-L"],
  diff: ["-r", "--recursive"],
  md5sum: ["-c", "--check"],
  sha1sum: ["-c", "--check"],
  sha256sum: ["-c", "--check"],
  sha384sum: ["-c", "--check"],
  sha512sum: ["-c", "--check"],
  shasum: ["-c", "--check"],
}
const SEARCH_READERS = new Set(["grep", "egrep", "fgrep", "rgrep", "rg"])
const SEARCH_EXPRESSIONS = new Set(["-e", "--regexp"])
const SED_EXPRESSIONS = new Set(["-e", "--expression"])
const JQ_UNINSPECTED_SOURCES = new Set(["-f", "--from-file", "-L", "--rawfile", "--slurpfile"])
/**
 * Git config sections whose keys hold no credential, remote URL or include path. `branch` is
 * absent: `branch.<name>.remote` and `pushRemote` can hold a URL after a push to a URL.
 */
const CONFIG_SECTIONS = new Set(
  "core user init pull push merge diff log color status rebase fetch advice gc commit tag format".split(" "),
)
/** Core keys that name a program to run. */
const CONFIG_PROGRAM_KEYS = new Set(["core.sshcommand", "core.pager"])
const OUTSIDE = "operand outside the reviewed tree"
const GIT_METADATA = "read of the Git directory"
const VENV_PYTEST = /^(?:\.venv\/bin\/python[0-9.]*|\.venv\/Scripts\/python[0-9.]*)\s+-m\s+pytest\b/
const SAFE_REDIRECT = /^\/dev\/(?:null|stdout|stderr)$/
const JQ_AMBIENT =
  /\b(?:env|input|inputs|input_filename|debug|stderr|halt|halt_error|system|include|import|module)\b|\$ENV/

/** A path segment naming a Git directory; Windows ignores a name's trailing dots and spaces. */
const GIT_SEGMENT = /^\.git[. ]*$/i

/** True when a path's segments name a Git directory. */
function namesGitDirectory(path: string): boolean {
  return path.split(/[\\/]/).some((segment) => GIT_SEGMENT.test(segment))
}

/** The repository's Git directory for `directory`: the nearest `.git` directory above it. */
function enclosingGitDirectory(directory: string): string | undefined {
  let current = directory
  for (;;) {
    const candidate = join(current, ".git")
    const entry = lstatSync(candidate, { throwIfNoEntry: false })
    // A `.git` file (linked worktree or submodule) holds only a pointer; its Git directory lies elsewhere.
    if (entry) return entry.isDirectory() ? candidate : undefined
    const parent = dirname(current)
    if (parent === current) return undefined
    current = parent
  }
}

/** Resolve each component before interpreting a following parent segment. */
function resolveReadPath(clean: string, directory: string): string {
  const { root } = parse(clean)
  let current = root ? resolve(directory, root) : directory
  for (const component of clean.slice(root.length).split(sep === "\\" ? /[\\/]/ : "/")) {
    if (!component || component === ".") continue
    if (component === "..") {
      current = dirname(current)
      continue
    }
    current = join(current, component)
    try {
      current = realpathSync.native(current)
    } catch (error) {
      // Missing inputs read nothing. Keep checking the suffix from the last resolved prefix.
      const code = (error as NodeJS.ErrnoException).code
      if (code !== "ENOENT" && code !== "ENOTDIR") throw error
    }
  }
  return current
}

/** Test containment between paths that have already been resolved. */
function containsPath(directory: string, target: string): boolean {
  const rel = relative(directory, target)
  return rel !== ".." && !rel.startsWith(".." + sep) && !isAbsolute(rel)
}

/** True when the decoded options make the reader descend into hidden directories. */
function recursesIntoHidden(program: string, options: readonly string[]): boolean {
  if (program === "rgrep") return true
  if (program === "rg") return options.includes("--hidden") || options.filter((option) => option === "-u").length >= 2
  return SEARCH_READERS.has(program) && options.some((option) => ["-r", "-R", "--recursive"].includes(option))
}

/** Check the top of each search root and whether it contains the enclosing Git directory. */
function recursesIntoGitDirectory(roots: readonly string[], directory: string): boolean {
  const gitDirectory = enclosingGitDirectory(directory)
  return (roots.length ? roots : [directory]).some(
    (root) =>
      (gitDirectory !== undefined && containsPath(root, gitDirectory)) ||
      lstatSync(join(root, ".git"), { throwIfNoEntry: false })?.isDirectory() === true,
  )
}

/** Check each path role against the same physical tree and Git directory rules. */
function pathProblem(
  paths: readonly string[],
  recursiveRoots: readonly string[] | undefined,
  directory: string | undefined,
  nonDirectoryPaths?: ReadonlySet<string>,
): string | undefined {
  try {
    const tree = directory === undefined ? undefined : resolveReadPath(directory, process.cwd())
    for (const path of paths) {
      const needsNonDirectory = nonDirectoryPaths?.has(path)
      if (!needsNonDirectory && SAFE_REDIRECT.test(path)) continue
      if (path.startsWith("~") || /^[A-Za-z]:[\\/]/.test(path) || /^\\\\/.test(path))
        return tree === undefined ? "host path operand" : OUTSIDE
      if (namesGitDirectory(path)) return GIT_METADATA
      if (tree !== undefined) {
        const target = resolveReadPath(path, tree)
        if (namesGitDirectory(target)) return GIT_METADATA
        if (!containsPath(tree, target)) return OUTSIDE
        if (needsNonDirectory && (path === "-" || statSync(target, { throwIfNoEntry: false })?.isDirectory() !== false))
          return "reader requires an existing non-directory operand"
      } else if (path.startsWith("/") || path.split(/[\\/]/).includes("..")) return "host path operand"
      else if (needsNonDirectory) return "cannot prove a non-directory operand without a working directory"
    }
    if (tree !== undefined && recursiveRoots !== undefined) {
      const roots = recursiveRoots.filter((path) => path !== "-").map((path) => resolveReadPath(path, tree))
      if (recursesIntoGitDirectory(roots, tree)) return GIT_METADATA
    }
  } catch {
    return "cannot resolve a read path"
  }
  return undefined
}

/** Use the grammar's parsed roles to find the paths a reader can open. */
function operandProblem(
  program: string,
  args: readonly GrammarWord[],
  redirects: readonly GrammarRedirect[],
  directory: string | undefined,
): string | undefined {
  const targets = redirects.filter(({ operator }) => operator !== ">&").map(({ target }) => target)
  if ([...args, ...targets].some((word) => !PLAIN_WORD.test(withoutNumericParameters(word.raw))))
    return "glob, brace, escape or expansion in an argument"
  if (targets.some((target) => !target.literal)) return "nonliteral redirection target"
  if (
    redirects.some(({ operator, target }) => operator !== "<" && operator !== ">&" && !SAFE_REDIRECT.test(target.value))
  )
    return "redirect outside the /dev sinks"
  const paths = targets.map((target) => target.value)
  const gitGrep = program === "git" && args[0]?.value === "grep"
  if (!READERS.has(program) && !gitGrep) {
    // Other admitted commands have their own validators. Check their literal words and
    // long-option payloads conservatively without assigning any word a non-path role.
    for (const { literal, value } of args) {
      if (!literal) return "nonliteral path operand"
      paths.push(value)
      const equals = value.indexOf("=")
      if (value.startsWith("--") && equals >= 0) paths.push(value.slice(equals + 1))
    }
    return pathProblem(paths, undefined, directory)
  }
  const parsed = readProgramArguments(program, args)
  if (!parsed) return "reader form outside the modelled grammar"
  const { options, values } = parsed
  let { operands } = parsed
  if (options.some((option) => UNNAMED_PATH_OPTIONS[program]?.includes(option)))
    return "reader option that opens unnamed paths"
  if (program === "jq") {
    if (options.some((option) => JQ_UNINSPECTED_SOURCES.has(option))) return "jq program or input source"
    if (operands.some((word) => JQ_AMBIENT.test(word.value)) || values.some(({ word }) => JQ_AMBIENT.test(word.value)))
      return "jq ambient or input builtin"
    operands = operands.slice(1)
  }
  const expressions = program === "sed" ? SED_EXPRESSIONS : SEARCH_EXPRESSIONS
  const hasExpression = values.some(({ option }) => expressions.has(option))
  const searches = SEARCH_READERS.has(program) || gitGrep
  const patternFile = searches && options.some((option) => option === "-f" || option === "--file")
  if ((searches || program === "sed") && !hasExpression && !patternFile && !options.includes("--files"))
    operands = operands.slice(1)
  // The numeric special parameters can be displayed as data, but cannot prove a filename.
  if (program !== "echo" && program !== "printf" && operands.some((word) => !word.literal))
    return "nonliteral path operand"
  paths.push(...operands.map((word) => word.value))
  for (const { option, word } of values) {
    if ((searches || program === "sed") && expressions.has(option)) continue
    if (!word.literal) return "nonliteral option value"
    paths.push(word.value)
  }
  const roots = recursesIntoHidden(program, options) ? operands.map((word) => word.value) : undefined
  // Comparing against a directory makes diff open children the grammar has not inspected.
  const nonDirectories =
    program === "diff"
      ? new Set([
          ...operands.map((word) => word.value),
          ...values.filter(({ option }) => option === "--to-file").map(({ word }) => word.value),
        ])
      : undefined
  return pathProblem(paths, roots, directory, nonDirectories)
}

/** Split one command into its admitted prefix assignments and the words from its program on. */
function commandShape(
  text: string,
): { words: readonly GrammarWord[]; redirects: readonly GrammarRedirect[]; plain: string } | { reason: string } {
  const parsed = parseSimpleCommand(text)
  if (!parsed) return { reason: "words outside the shell word model" }
  const { words: all, redirects } = parsed
  const assigned = admittedAssignments(all)
  if (assigned === undefined) return { reason: "environment assignment outside the allowlist" }
  let rest = text
  for (const word of all.slice(0, assigned)) {
    rest = rest.trimStart()
    if (!rest.startsWith(word.raw)) return { reason: "assignment after a redirect" }
    rest = rest.slice(word.raw.length)
  }
  return { words: all.slice(assigned), redirects, plain: rest.trimStart() }
}

/**
 * True when a Git read can print a configured remote URL or credential: any
 * `remote` form except the bare name list, `var` listing the configuration, and
 * global options, which are not proven here.
 */
function gitRevealsConfiguration(values: readonly string[]): boolean {
  const verb = values[1] ?? ""
  if (verb.startsWith("-")) return true
  if (verb === "remote") return values.length > 2
  return verb === "var" && values.slice(2).some((value) => value.startsWith("-"))
}

/** Admit `git config --get|--get-all <key>` only for one literal key in a section without credentials. */
function admittedConfigRead(values: readonly string[]): boolean {
  const args = values.slice(2)
  if (!args.some((arg) => arg === "--get" || arg === "--get-all")) return false
  const keys = args.filter((arg) => !arg.startsWith("-"))
  if (keys.length !== 1) return false
  const key = keys[0]!.toLowerCase()
  return (
    /^[a-z0-9-]+\.(?:\S+\.)?[a-z0-9-]+$/.test(key) &&
    CONFIG_SECTIONS.has(key.split(".", 1)[0]!) &&
    !CONFIG_PROGRAM_KEYS.has(key)
  )
}

/** Return ok only for a positively proven inspection or verification command. */
export function inspectionSafe(
  command: string,
  mode: GuardrailMode = "standard",
  directory?: string,
): InspectionVerdict {
  const normalized = normalizeCommand(command)
  if (!normalized.safe) return { ok: false, reason: normalized.reason ?? "not a literal command" }
  // One command only: the sequence checker splits compounds.
  const fragments = splitFragments(normalized.text)
  if (fragments.length !== 1) return { ok: false, reason: "compound command" }
  const text = normalized.text
  if (!text) return { ok: false, reason: "empty command" }
  // A runtime value or a host path is not provable inspection. The closed numeric
  // special parameters ($?, $#, $$, $! and their braced forms) expand to digits only
  // and stay data; every other expansion still refuses.
  if (/[`$]/.test(withoutNumericParameters(text))) return { ok: false, reason: "runtime value" }
  // Prefix assignments pass only through the grammar's own allowlist, on every route below.
  const shape = commandShape(text)
  if ("reason" in shape) return { ok: false, reason: shape.reason }
  const { words, redirects, plain } = shape
  const first = words[0]
  if (!first) return { ok: false, reason: "no program" }
  const program = programIdentity(first.value)
  // With a proven effective directory, containment is judged by resolution (including a
  // contained `..` or absolute operand); without one, only shape is provable.
  const operands = operandProblem(program, words.slice(1), redirects, directory)
  if (operands) return { ok: false, reason: operands }

  if ((/[\\/]/.test(first.value) || first.value.startsWith("~")) && !VENV_PYTEST.test(plain))
    return { ok: false, reason: "path-qualified program" }

  // A test runner with a script-argument tail is still the project's own
  // verification; a watch/interactive mode is refused.
  if (/^npm\s+(?:test|run\s+(?:test|lint|typecheck|check))\s+--\s+.*--(?:watch|watchAll|ui|serve)\b/.test(plain))
    return { ok: false, reason: "watch or interactive test mode" }
  if (
    /^npm\s+(?:test|run\s+(?:test|lint|typecheck|check))\s+--\s+[A-Za-z0-9 _.,:=/@+-]+$/.test(plain) ||
    /^uv\s+run\s+python[0-9.]*\s+-m\s+pytest\b/.test(plain)
  )
    return { ok: true, kind: "verification" }
  if (/^make\b/.test(plain) && !/^make\s+(?:test|lint|typecheck)\b/.test(plain))
    return { ok: false, reason: "make target not in the allowed set" }

  const classification = classifyCommand(text, mode)
  if (classification.kind !== "other" && classification.kind !== "read-only-git")
    return { ok: false, reason: classification.reason }
  if (classification.writes) return { ok: false, reason: "file write" }
  if (classification.executes) return { ok: false, reason: "shell or exec channel" }

  // Git and GitHub reads are proven by the classification itself, except the
  // Git forms whose output can carry a configured remote URL or credential.
  const values = words.map((word) => word.value)
  const git = program === "git"
  if (classification.kind === "read-only-git") {
    // The classifier sees through wrappers (`env`, `time`, `nice`); this check reads the
    // program word itself, so a wrapped read asks rather than escaping it.
    if (program !== "git" && program !== "gh") return { ok: false, reason: "wrapped Git or GitHub read" }
    if (git && gitRevealsConfiguration(values)) return { ok: false, reason: "remote URL or configuration listing" }
    return { ok: true, kind: "inspection" }
  }
  // A config read and a reader are `other` for quietness; they are inspection
  // only inside the modelled grammar, which is the positive acceptance.
  if (git && values[1] === "config") {
    if (!admittedConfigRead(values)) return { ok: false, reason: "credential-bearing or executing config key" }
    if (!shellGrammar(text)) return { ok: false, reason: "config read outside the modelled grammar" }
    return { ok: true, kind: "inspection" }
  }

  if (READERS.has(program)) {
    if (!shellGrammar(text)) return { ok: false, reason: "reader form outside the modelled grammar" }
    return { ok: true, kind: "inspection" }
  }
  if (VENV_PYTEST.test(plain) || /^(?:python3?|py)\s+-m\s+pytest\b/.test(plain))
    return { ok: true, kind: "verification" }
  if (program === "pytest") return { ok: true, kind: "verification" }
  if (/^uv\s+run\s+(?:python[0-9.]*\s+-m\s+)?(?:pytest|ruff|mypy)\b/.test(plain))
    return { ok: true, kind: "verification" }
  if (/^npm\s+(?:test|run\s+(?:test|lint|typecheck|check)|pack\s+--dry-run)\b/.test(plain))
    return { ok: true, kind: "verification" }
  if (/^make\s+(?:test|lint|typecheck)\b/.test(plain)) return { ok: true, kind: "verification" }
  return { ok: false, reason: `program not in the positive set: ${program}` }
}

export interface InspectionSequence {
  readonly ok: boolean
  readonly reason?: string
  readonly kind?: "inspection" | "verification"
  readonly directory?: string
  /** True when the command enters `directory` with its own leading literal `cd`. */
  readonly prefixed?: boolean
  /** Effective directory of every verification fragment, in order. */
  readonly verifications: readonly string[]
}

/**
 * Prove a whole shell event: each top-level fragment must be inspection or
 * verification, all in one positively established directory.
 */
export function inspectionSequence(
  command: string,
  projectRoot: string,
  mode: GuardrailMode = "standard",
  allowedDirectory: (directory: string) => boolean,
): InspectionSequence {
  const effective = effectiveCommand(command, projectRoot)
  if (!effective) return { ok: false, reason: "unproven shell syntax or directory", verifications: [] }
  const { directory, prefixed } = effective
  if (prefixed && !allowedDirectory(directory))
    return { ok: false, reason: "cd outside the reviewed tree", verifications: [] }
  let kind: "inspection" | "verification" | undefined
  const verifications: string[] = []
  for (const fragment of splitFragments(effective.command)) {
    // The directory makes inspectionSafe judge every operand's containment there.
    const verdict = inspectionSafe(fragment, mode, directory)
    if (!verdict.ok) return { ok: false, reason: verdict.reason, verifications: [] }
    if (verdict.kind === "verification") {
      kind = "verification"
      verifications.push(directory)
    } else kind ??= "inspection"
  }
  if (!kind) return { ok: false, reason: "no command after cd", verifications: [] }
  return { ok: true, kind, directory, prefixed, verifications }
}

/**
 * Prove every resource of one shell event against the directories it can run in.
 *
 * The resources of one event run in one shell, and the host's resource order is
 * not proven, so a leading `cd` in one resource can decide where another runs. A
 * resource with its own leading `cd` runs only there (a failed `cd` stops its
 * `&&` chain). Every other resource may run in the project root or in any
 * directory another resource enters: it must be proven in each of them, and each
 * of them is a verification directory for the trust check.
 */
export function inspectionEvent(
  resources: readonly string[],
  projectRoot: string,
  mode: GuardrailMode = "standard",
  allowedDirectory: (directory: string) => boolean,
): InspectionSequence[] {
  const sequences = resources.map((command) => inspectionSequence(command, projectRoot, mode, allowedDirectory))
  const entered = new Set<string>()
  for (const sequence of sequences)
    if (sequence.ok && sequence.prefixed && sequence.directory !== undefined) entered.add(sequence.directory)
  entered.delete(projectRoot)
  if (entered.size === 0) return sequences
  return sequences.map((sequence, index) => {
    if (!sequence.ok || sequence.prefixed) return sequence
    const verifications = [...sequence.verifications]
    let kind = sequence.kind
    for (const directory of entered) {
      const carried = inspectionSequence(resources[index]!, directory, mode, allowedDirectory)
      if (!carried.ok)
        return { ok: false, reason: `${carried.reason} (after a cd in another resource)`, verifications: [] }
      verifications.push(...carried.verifications)
      if (carried.kind === "verification") kind = "verification"
    }
    return { ...sequence, kind, verifications }
  })
}
