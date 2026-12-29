# Codemap-py — configuration and compatibility

[📖 Codemap-py README](../README.md)

Configuration, permissions, compatibility and exit codes. The defaults are a good place to start; change a setting only when you hit the case it covers.

<a id="-configuration"></a>

## ⚙️ Configuration

| At a glance | Detail |
| -- | -- |
| Index path | The default is `.cache/codemap/<project>.json`, where `<project>` is the project-root basename. |
| Overrides | `CODEMAP_INDEX_DIR`, `SCAN_NO_AUTOBUILD=1`, `--root PATH`. |
| Permissions | Claude only: `.claude-plugin/permissions-allow.json` and `.claude-plugin/permissions-deny.json`. |

| Setting | Effect |
| -- | -- |
| `CODEMAP_INDEX_DIR` | Set it to an absolute override directory to use `<override>/<project>.json`; separate colliding project names with separate override directories. |
| `SCAN_NO_AUTOBUILD=1` | Keeps query and test-impact routes from creating or refreshing an index implicitly. |
| `--root PATH` | Use it when the Python tree is a subproject or monorepo component. The scan names the index from that root's basename, and later queries must use the same root or an explicit matching index. |

- `--root` on query controls file-path resolution; it does not retarget an index built for a different tree, and a mismatch is reported rather than silently accepted.

### Permissions (Claude)

| File | Role |
| -- | -- |
| `.claude-plugin/permissions-allow.json` | Lists the tool calls the skills expect to be pre-approved. |
| `.claude-plugin/permissions-deny.json` | Lists operations that must stay denied no matter how broad the allow list becomes: destructive shell and git commands (`rm -rf`, `sudo`, `ssh`, `chmod 777`, force-push, `claude --dangerously-skip-permissions`). |

GitHub writes:

- The deny list no longer denies GitHub writes made through `gh`: foundry's gh write guard (`gh-write-guard.js`) lets each one run only after the user approves that exact command.
- Claude Code still applies a settings deny rule after a hook allows a call, so a merged deny entry would defeat that approval.
- Without Foundry every gh write, `gh api` writes included, reaches the normal permission prompt.

> [!IMPORTANT]
>
> The allow list pre-approves no `gh api` call at all: `repos/*` and `graphql` also match field POSTs and mutations, and `search/*` also matches `--hostname <host>` and `-F key=@file`, which send a request to another host or local file contents.
>
> A codemap-only install is prompted for every `gh api` call; with foundry installed, its read lane frees plain `gh api` reads and refuses those two forms.

Merging the files:

- Neither file is merged into `~/.claude/settings.json` automatically.
- The sibling `cc_*` plugins each merge their own pair from their `/<plugin>:setup` skill; this plugin ships no setup skill, so the merge is manual.
- On upgrade, the allow command below removes:
  - the obsolete `Bash(gh api repos/*:*)` entry, the `Bash(gh api repos/*)`, `Bash(gh api graphql:*)` and `Bash(gh api search/*)` entries earlier versions merged;
  - the broad `Bash(find:*)`, `Bash(node:*)`, `Bash(claude:*)`, `Bash(sed:*)`, `Bash(eval:*)`, and `Bash(xargs:*)` entries, including identical user-added entries;
  - the broad `Bash(git remote:*)` entry, which also matched `git remote set-url` and `add`; the read forms `git remote`, `-v`, `get-url` and `show` replace it.
- Other allow entries are preserved. Ad-hoc commands in those six shell families, and `git remote` commands that change a remote, now prompt unless a narrower rule covers them.
- A broad `python` allow remains for plugin helpers, flag parsing, and `python -m` recipes; no shipped skill runs `eval`.
- The deny merge is additive; stale gh write and local branch/tag deletion denies from earlier installs remain until you run `/foundry:setup` (requires `foundry` plugin).
- The merges are idempotent — the `reduce` dedupe keeps the first occurrence of each rule, so existing entries neither duplicate nor get re-sorted:

Use a host-substituted or loader-rendered copy of this block. For an ordinary shell, first emit the installed README through the installed `render_plugin_root.py`, selected by its absolute path; the shell does not receive the bootstrap token automatically.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py) || exit $?; export PLUGIN_ROOT
[ -f ~/.claude/settings.json ] || printf '{}\n' > ~/.claude/settings.json
cp ~/.claude/settings.json ~/.claude/settings.json.bak
jq --slurpfile perms "$PLUGIN_ROOT/.claude-plugin/permissions-allow.json" \
    '.permissions.allow = (((.permissions.allow // []) | map(select(. != "Bash(gh api repos/*:*)" and . != "Bash(gh api repos/*)" and . != "Bash(gh api graphql:*)" and . != "Bash(gh api search/*)" and . != "Bash(git remote:*)" and . != "Bash(claude:*)" and . != "Bash(find:*)" and . != "Bash(node:*)" and . != "Bash(sed:*)" and . != "Bash(eval:*)" and . != "Bash(xargs:*)"))) + $perms[0] | reduce .[] as $x ([]; if index($x) == null then . + [$x] else . end))' \
    ~/.claude/settings.json > ~/.claude/settings.json.tmp && mv ~/.claude/settings.json.tmp ~/.claude/settings.json
jq --slurpfile deny "$PLUGIN_ROOT/.claude-plugin/permissions-deny.json" \
    '.permissions.deny = (((.permissions.deny // []) + $deny[0]) | reduce .[] as $x ([]; if index($x) == null then . + [$x] else . end))' \
    ~/.claude/settings.json > ~/.claude/settings.json.tmp && mv ~/.claude/settings.json.tmp ~/.claude/settings.json
```

The first two lines cover a first install, where `~/.claude/settings.json` may not exist yet, and leave a backup at `~/.claude/settings.json.bak`; run `jq empty ~/.claude/settings.json` afterwards and restore from that backup if it does not parse.

- Deny wins over allow in Claude Code, so the order of the two merges does not matter.
- Deny entries are prefix matches, so they stop the documented command forms rather than every possible flag ordering.

#### "Contains expansion" permission prompt

- Claude Code may show a "Contains expansion" permission prompt when running Codemap skill or mode shell blocks: their root-resolving prologue, `PLUGIN_ROOT=$(python "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py) || exit $?; export PLUGIN_ROOT`, uses command substitution.
- Loaded modes pass through `render_plugin_root.py` so the bootstrap token names the validated owning install.
- Codemap-py's hooks are Python-only by design; it ships no Node `PreToolUse` allow-dispatch or blueprint auto-allow hook.
- Standalone Codemap calls therefore retain normal permission handling, and prefix allow rules do not bypass this gate.
- See the permissions guide's ["Contains expansion" gate](../../cc_foundry/permissions-guide.md#known-limitation--contains-expansion-gate-on-).

<a id="-compatibility-and-exit-codes"></a>

## 🔢 Compatibility and exit codes

`scan-index` and `scan-query` remain compatibility aliases for the canonical `codemap-py index` and `codemap-py query` launchers.

- New skill and documentation examples use the canonical dispatcher.
- The `.cache/codemap/` layout and `CODEMAP_*` variables remain compatible with the renamed product.

```text
! BREAKING — the Claude skill namespace changed from `/codemap:*` to `/codemap-py:*`. Every saved prompt, alias, or automation invoking a `/codemap:scan-codebase`-style trigger stops resolving.
Fix: update each call site to `/codemap-py:<skill>`. `scan-index`/`scan-query`, `.cache/codemap/`, and every `CODEMAP_*` variable are unaffected and keep working unchanged.
```

```text
! BREAKING — the `path` query changed its no-path result shape. A legitimate "no import path exists" answer now returns `{"path": null, "reason": "no-import-path"}` at exit 0; the former `{"error": "No import path found."}` key is gone. Any consumer branching on that `error` key silently misreads a valid empty result as a failure.
Fix: test `path === null` or read `reason`. Genuine failures (unknown module) still use the non-zero `error` contract, so the two cases are now distinguishable.
```

| Exit | Meaning |
| -: | -- |
| `0` | Successful request, including a valid empty result. |
| `1` | Runtime, index, filesystem, or integration failure. |
| `2` | Invalid command syntax, option, or approval. |
| `3` | Requested module or symbol is not indexed where the command distinguishes that case. |
| `127` | No eligible CPython interpreter was found by the dispatcher. |

See also:

- [Codemap-py — adaptive use](adaptive-use.md)
- [Codemap-py — build and query the index](scan-and-query.md)
- [Codemap-py — honest limits](limits.md)
- [Codemap-py — benchmark evidence](benchmarks.md)
- [Codemap-py — skills](skills.md)
- [Codemap-py — integration with other plugins](integration.md)
- [Codemap-py — test impact, rename and telemetry](test-impact-and-rename.md)
- [Codemap-py — architecture and index locations](architecture.md)
- [Codemap-py — troubleshooting](troubleshooting.md)
