#!/usr/bin/env node
/**
 * Keep every version-bearing file aligned with package.json.
 *
 * OpenCode resolves a package version from package.json, while rig.json and the
 * README marker are the discovery and documentation surfaces. A mismatch is a
 * release blocker, so this script fails rather than repairing silently.
 */

import { existsSync, readFileSync, writeFileSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

// Pre-commit supplies hook dependencies through NODE_PATH, which ESM imports ignore.
const { parseTree } = createRequire(import.meta.url)("jsonc-parser")
const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..")
const README_MARKER = /^(Current version:[ \t]*`)([^`\r\n]+)(`)/gm
const TS_MARKER = /^(export const PLUGIN_VERSION = ")([^"\r\n]+)(")/gm

function read(path) {
  if (!existsSync(path)) throw new Error(`missing file: ${path}`)
  return readFileSync(path, "utf8")
}

/** Detect duplicate top-level keys before JSON.parse could discard an earlier version. */
function manifest(path, text) {
  const properties = parseTree(text)?.children?.filter((entry) => entry.children?.[0]?.value === "version")
  if (properties?.length !== 1 || properties[0].children[1]?.type !== "string")
    throw new Error(path + ": expected exactly one version string")
  return JSON.parse(text)
}

export function declaredVersion() {
  const { version } = manifest("package.json", read(join(ROOT, "package.json")))
  if (!/^\d+\.\d+\.\d+$/.test(version)) throw new Error("package.json: version must be a plain MAJOR.MINOR.PATCH")
  return version
}

/** Read the sole replacement anchor from a mirror, refusing absent or ambiguous text. */
function marker(path, text, pattern) {
  const matches = [...text.matchAll(pattern)]
  if (matches.length !== 1) throw new Error(path + ": expected exactly one version marker")
  return matches[0][2]
}

function inspect(version, files) {
  const rig = manifest("rig.json", files["rig.json"])
  if (rig.name !== "opencode-rig" || rig.entrypoint !== "./src/index.ts")
    throw new Error("rig.json: unexpected name or entrypoint")
  const versions = {
    "rig.json": rig.version,
    "src/version.ts": marker("src/version.ts", files["src/version.ts"], TS_MARKER),
    "README.md": marker("README.md", files["README.md"], README_MARKER),
  }
  const drift = Object.keys(versions).filter((path) => versions[path] !== version)
  return { rig, drift }
}

/** Validate every candidate before the first write, then verify the persisted bytes independently. */
function sync(write) {
  const version = declaredVersion()
  const paths = ["rig.json", "src/version.ts", "README.md"]
  const load = () => Object.fromEntries(paths.map((path) => [path, read(join(ROOT, path))]))
  const files = load()
  const { rig, drift } = inspect(version, files)
  if (drift.length) {
    if (!write)
      throw new Error(
        drift.join(", ") + " differ from package.json " + version + ". Run node scripts/sync_version.mjs --write",
      )
    const replace = (_match, prefix, _old, suffix) => prefix + version + suffix
    const candidates = {
      "rig.json": JSON.stringify({ ...rig, version }, null, 2) + "\n",
      "src/version.ts": files["src/version.ts"].replace(TS_MARKER, replace),
      "README.md": files["README.md"].replace(README_MARKER, replace),
    }
    if (inspect(version, candidates).drift.length) throw new Error("invalid version replacement")
    for (const path of drift) writeFileSync(join(ROOT, path), candidates[path], "utf8")
    if (inspect(declaredVersion(), load()).drift.length) throw new Error("version mismatch after write")
  }
  console.log("opencode-rig version sources " + (write ? "written" : "agree") + ": " + version)
  return 0
}

const args = new Set(process.argv.slice(2))
try {
  process.exitCode = sync(args.has("--write"))
} catch (error) {
  console.error(`opencode-rig version check: ${error instanceof Error ? error.message : String(error)}`)
  process.exitCode = 1
}
