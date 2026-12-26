# AI-Rig — checkout, upgrade, removal and troubleshooting

[📖 AI-Rig README](../../README.md)

Repository checkout and synchronization, upgrading and removing packages, and common problems. The checkout part only matters if you work from a source checkout.

## 🏗️ Repository checkout and synchronization

Direct marketplace installation is the normal public path. A source checkout adds maintainer tooling and the deliberate `Makefile` restore flow. Checkout sync requires [RTK](https://github.com/rtk-ai/rtk) on `PATH` (check with `make preflight-sync`, which changes nothing); ordinary plugin use does not.

```bash
make sync-all         # Claude + Codex + OpenCode, plus standing Claude consent when operator proof exists (default target)
make sync-claude      # Claude scope only
make sync-codex       # Codex scope only
make sync-opencode    # OpenCode scope only: GitHub refresh + version check + role agents
make rig-check        # OpenCode Rig typecheck, formatting, tests, version, and package checks
```

> The `Makefile` installs from the pushed GitHub remote, not uncommitted local files. Commit and push first if you want a checkout change to become installable; never use sync as a preview of a dirty worktree.

Restart open Claude Code and OpenCode sessions after a sync: a session keeps the plugin versions it loaded at start.

Consent handling, sync internals, repository layout, and local development without installing: [DEVELOPMENT.md](../../DEVELOPMENT.md).

## ⬆️ Upgrade and remove

Claude Code:

```bash
claude plugin update foundry@borda-ai-rig
claude plugin update oss@borda-ai-rig
claude plugin update develop@borda-ai-rig
claude plugin update research@borda-ai-rig
claude plugin update codemap-py@borda-ai-rig
```

Run the installed plugin's setup skill again after upgrading Foundry, OSS, Develop, or Research. Uninstall with `claude plugin uninstall <plugin>@borda-ai-rig`. Setup-created rule links and Foundry-managed settings require the manual cleanup documented in each plugin README.

Codex:

`marketplace upgrade` refreshes configured Git marketplace sources. A configured local or other non-Git marketplace keeps its current snapshot and skips this step.

```bash
codex plugin marketplace upgrade borda-ai-rig
codex plugin add codex-rig@borda-ai-rig
codex plugin add codemap-py@borda-ai-rig
```

Remove with `codex plugin remove <plugin>@borda-ai-rig`. If pre-release Codex Rig shims exist, run `$codex-rig:agent-shims remove` before removing the plugin.

OpenCode:

```bash
opencode plugin update 'github:Borda/AI-Rig#main::path:plugins/opencode-rig'
opencode-rig init --upgrade
```

Update the package, then refresh the role agents.

- The update target is the configured specifier, not the package name; bare `opencode plugin update` refreshes every outdated configured plugin.
- `opencode-rig init --upgrade` replaces stale or locally edited stamped agents; without it, `init` and `check` stop on a conflict instead of overwriting your edits.
- A role card a later package no longer ships is reported `EXTRA`; `init --upgrade --prune-extra` removes it when you have not edited it, and `make sync-opencode` already does.

Remove with:

```bash
opencode-rig remove
opencode plugin remove opencode-rig
```

<details>
<summary><strong>Show cleanup and recovery notes</strong></summary>

- **Claude:** setup merges settings additively and creates namespaced rule links, so uninstall does not revoke them. Review `~/.claude/settings.json`, the matching `~/.claude/rules/<plugin>-<source-name>.md` links, and Foundry's `~/.claude/TEAM_PROTOCOL.md`; remove only entries attributable to this suite and keep unrelated user settings. Each plugin README has the exact steps.
- **Codex:** remove Codex Rig shims while the plugin is still available, then remove the plugin. Remove a sync-managed global instruction block only after checking its authenticated markers and preserving user-owned content.
- **OpenCode:** `remove` deletes only stamped agent files; `.opencode-rig/` run artifacts stay until you delete them.
- **Blocked cleanup:** do not force-delete. Reinstall the plugin, start a fresh session, run its doctor or setup check, and repeat the guarded cleanup. Marketplace registrations and unrelated plugins are outside this repository's removal scope.

</details>

## 🔍 Troubleshooting

<details>
<summary><strong>Show first recovery checks</strong></summary>

These are the first checks to try when something looks off.

- Skill names are missing: start a fresh Claude/Codex session or reload plugins, then run the host's install/doctor check.
- Codemap queries report stale or absent: run the explicit scan from the project root, then inspect the returned freshness and coverage block.
- GitHub or Kaggle work stops: authenticate the user-owned CLI and approve the complete owning network command when the runtime requests it.
- `Makefile` installs an older state: remember that it reads the pushed GitHub remote, so commit and push intentionally before syncing.
- Codex Rig shim cleanup is blocked: preserve the diagnostic evidence, reinstall the plugin if needed, and rerun `agent-shims doctor` before an approved `remove`.
- OpenCode Rig tools or skills are missing: rerun `opencode-rig check` to compare installed role agents with the package, then `opencode-rig doctor` for version, grant, ignore, and gate state.

</details>

See also: [AI-Rig — what each package solves](packages.md) · [AI-Rig — practical workflow sequences](workflows.md) · [AI-Rig — how the packages compose](architecture.md) · [AI-Rig — artifacts, evidence and current boundaries](artifacts.md)
