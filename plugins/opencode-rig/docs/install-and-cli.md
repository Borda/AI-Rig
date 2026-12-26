# OpenCode Rig — install and CLI

[📖 OpenCode Rig README](../README.md)

How opencode-rig gets onto a machine and off again: the install paths, what `setup` writes, every CLI command, upgrades and removal. The README's two-command install is enough to try it; come here when you want to know exactly what lands where.

| At a glance |  |
| -- | -- |
| Use when | You install, upgrade, check or remove the plugin |
| Related | [Configuration](configuration.md) · [Git guardrails](git-guardrails.md) · [README](../README.md) |

______________________________________________________________________

## Install

A good first step is to install the plugin and run `init`, which sets up the role agents and permission rules. Once an npm release is published, install it by version:

```bash
opencode plugin add opencode-rig@<version>
npx opencode-rig@<version> init
```

No release is published yet: the registry returned 404 for `opencode-rig` on 2026-12-19. Until one appears, install straight from this repository:

```bash
opencode plugin add 'github:Borda/AI-Rig#main::path:plugins/opencode-rig'
node plugins/opencode-rig/bin/opencode-rig.mjs init   # or the path inside your clone
```

A branch specifier follows `main`; replace it with a full commit hash when the install must stay pinned.

`opencode plugin add` is idempotent and writes the package specifier into `~/.config/opencode/opencode.json`, so an already-recorded specifier is never re-resolved: run `opencode plugin update '<specifier>'` (or `make sync-opencode`) to move the cached package to the branch head. The target is the configured specifier, not the package name; bare `opencode plugin update` refreshes every outdated plugin. It caches the package for loading but does not link this package's CLI on `PATH`, so run `init` through `npx` for a published version or the checked-out script otherwise.

### What `init` writes

- **Role agents.** `init` writes the eight `rig-*` role agents that OpenCode cannot register from a plugin package; they land in `~/.config/opencode/agents/`, or in `.opencode/agents/` with `--project`.

- **Permission rules.** It also merges the shipped permission rules into your OpenCode configuration: `~/.config/opencode/opencode.jsonc` when that file exists, otherwise an existing `opencode.json` beside it, otherwise a new `opencode.jsonc` — and with `--project` the `opencode.jsonc` or `opencode.json` at the Git root, falling back to the current directory outside Git.

A card the package itself revised is reported `STALE` and refreshed automatically, because the stamp records the digest it was installed with.

- Add `--upgrade` to replace a stamped agent you edited locally; without it, `init` and `check` stop on a locally edited file and never overwrite it.
- Add `--prune-extra` to remove a stamped card this package no longer ships: it is deleted only while its body still matches the stamp, an edited card is reported `KEEP` and left alone, and `check` never deletes.

`opencode-rig setup` is the recommended command, and `init` is its alias.

Besides the agents and rules above, it writes the global instructions into `~/.config/opencode/AGENTS.md` as a digest-stamped managed block with the shipped delivery principles and OpenCode's commit attribution and worktree placement rules.

- OpenCode reads that file instead of `~/.claude/CLAUDE.md`, so setup skips creation while your Claude global instructions exist unless you pass `--adopt-claude-instructions` to copy them in.
- A new global file is created owner-only.
- `remove` deletes it only when its installed file identity and exact bytes still match.
- It keeps a byte-identical replacement and leaves an older, unverified file in place when removal would otherwise empty it.

`setup --agents-only` installs or verifies just the role agents. `OPENCODE_RIG_HOME` is a test-only seam that relocates the home directory and fails closed when it points at a directory that does not exist.

Setup and removal reject detected destination symlinks, hard-linked files they would mutate, and changes to a file they are preparing to rewrite or remove.

> [!NOTE]
>
> Atomic rewrites replace the inode and preserve the mode and POSIX owner and group when supported. Node has no portable API to enumerate and copy file-specific ACLs or extended attributes, so those can be lost.
>
> Node's path-based file operations can resolve a different destination if an ancestor directory is swapped for a symlink after validation. A file edit, replacement or new hard link made after the last check can also race the final rename or unlink, because those operations cannot be made conditional on the checked file's identity and contents.

The recommended registration is already checked in at the repository root as [`opencode.jsonc`](../../../opencode.jsonc), and `make sync-opencode` performs the global registration, refreshes the cached package to the GitHub head, verifies the installed version against it, then runs the agent-only install and the full `setup` from pushed state.

Set `OPENCODE_ADOPT_CLAUDE_INSTRUCTIONS=1` on that command when a global Claude instructions file should be copied in rather than refused.

The defaults are a sensible place to start. If you want something different, add the plugin options to `opencode.jsonc`:

```jsonc
{
  "plugins": [{ "package": "opencode-rig", "options": { "guardrails": "standard" } }],
}
```

`init` merges the shipped permission rules into your configuration, so push, hard reset, clean, and rebase stop for an explicit answer while routine inspection and the standard gate commands keep running. The rules and the reasoning behind them ship with the package as [`src/resources/permissions-guide.md`](../src/resources/permissions-guide.md), so you can read them before anything is written; `opencode-rig print-config` prints the same rules for a configuration you would rather edit by hand. Plain commits are governed by the guardrail hook instead of a blanket rule, so a recorded grant can take effect.

Runs write their evidence under `.opencode-rig/`, so keep that directory out of version control in projects that use the plugin:

```bash
printf '\n.opencode-rig/\n' >> .gitignore
```

## CLI

| Command | Effect |
| -- | -- |
| `opencode-rig setup` | Install the role agents, merge the shipped rules, and write the global instructions block. |
| `opencode-rig setup --adopt-claude-instructions` | Also copy `~/.claude/CLAUDE.md` into the global instructions file. |
| `opencode-rig setup --agents-only` | Install or verify only the role agents; skip the rule merge and the instructions block. |
| `opencode-rig init` | Alias for `setup`. Install or refresh the role agents and merge the shipped permission rules. Stops on an edited or unstamped file. |
| `opencode-rig check` | Verify installed agents against this package and report the permission rules, without writing. |
| `opencode-rig init --upgrade` | Replace stale or locally edited stamped agents. |
| `opencode-rig remove` | Remove unedited files that carry the opencode-rig stamp, plus the global block setup wrote. |
| `opencode-rig doctor` | Report install and environment health. |
| `opencode-rig doctor --assets` | Also curate shipped skill and role cards for roster drift and dead links. |
| `opencode-rig print-config` | Print the shipped permission rules for a hand-edited configuration. |
| `opencode-rig version` | Print the package version. |

Use `--project` to target `.opencode/agents` and the project's `opencode.jsonc` or `opencode.json` at the Git root instead of the global configuration directory. Outside Git, it uses the current directory. It redirects the rule merge as well as the agents.

The CLI doctor checks installation and environment basics. With `--assets`, it also checks the shipped file rosters, card structure, links, duplicate prose, and size. Use the in-session `rig_doctor` tool for plugin load, version-source agreement, Git grant, configured gates, stale runs, and exact frontmatter-description agreement with the routing manifest; a healthy CLI result does not establish those checks passed.

## Upgrading and removal

```bash
opencode plugin update 'github:Borda/AI-Rig#main::path:plugins/opencode-rig'
opencode-rig init --upgrade
```

Removal is the reverse:

```bash
opencode-rig remove
opencode plugin remove opencode-rig
```

`remove` keeps any agent file you wrote yourself, and any stamped agent file you edited after install; only unedited stamped files are deleted. A copied card, or one `remove` cannot verify, is kept and reported.

> [!WARNING]
>
> `remove` does not undo the permission rules `init` merged into your configuration: those survive the removal and have to be removed by hand from `opencode.json` or `opencode.jsonc`.

Re-running `init --upgrade` restores the agent files after a package upgrade.

`init` replaces the configuration file with a complete new copy that adds the shipped rules ahead of yours and leaves your existing text and comments as they were.

- Creating a new file needs a filesystem with hard links, and `init` fails with the link error where there are none.
- `init` keeps no backup of the previous content, so to roll the rules back delete the shipped entries from your configuration by hand — and keep your own copy before the first merge, because a file you already keep under version control already has one.
