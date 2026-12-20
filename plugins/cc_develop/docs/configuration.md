# Develop — configuration

[📖 Develop README](../README.md)

What develop needs, what it uses when present, and where it writes: dependencies by capability, Codemap behaviour, Python tooling, hooks and artifact directories.

______________________________________________________________________

<a id="-configuration"></a>

## ⚙️ Configuration

| At a glance |  |
| -- | -- |
| Dependencies | `foundry` recommended; `oss`, `bridge@borda-ai-rig`, `codemap-py` and `gh` CLI optional |
| Hooks | Register automatically from `hooks/hooks.json` when the plugin is enabled |
| Artifacts | Written to dot-directories at project root, all gitignored |
| Cleanup | Completed runs cleaned after 30 days |

### Dependencies by capability

| Dependency | Required | Unlocks |
| -- | -- | -- |
| `foundry` plugin | recommended | Named specialist agents. Without it, agent-router falls back to `general-purpose` with role-description prompts; develop's own quality-stack files still load. |
| `oss` plugin | optional | `/oss:review <PR#>` for contributor-facing GitHub PR review; `/develop:review <PR#>` offers it when oss is installed. Local review ships its own severity checklist and never needs `oss`. |
| `bridge@borda-ai-rig` | optional | Read-only adversarial pre-pass and bounded mechanical follow-up when installed and enabled; skipped with an explicit status when absent, stale, disabled, or out of credits (rest of the run, also when a challenger's own Codex cross-check reports it). |
| `codemap-py` | optional | Structural context such as callers, imports, test impact, and blast radius. Auto mode uses an available index; absent/stale indexes follow the Codemap gate, and `--no-codemap` disables it. |
| `gh` CLI | optional | Fetches issue bodies for numeric issue arguments and GitHub Actions logs for `/develop:debug --ci-run`; required only for those paths. |

```text
! BREAKING — `--semble` is gone from `/develop:plan`, `/develop:feature`, `/develop:fix`, `/develop:refactor`, and `/develop:review`, and the `semble` MCP server is no longer a dependency of any develop skill. Passing the flag now trips the unknown-flag prompt instead of enabling a semantic-search preflight. Measured on the blast-radius benchmark, the semble arm lost to both the plain and codemap arms on cost, input tokens, and recall.
Fix: drop `--semble` from saved invocations; Codemap-py auto mode (below) supplies the structural context the preflight used to add.
```

Bridge checks:

- They use the active `CLAUDE_CONFIG_DIR` (default `~/.claude`) and respect project overrides.
- A registered install missing its manifest, launcher or a required skill (review, implement or advise) reports `stale` and cannot dispatch.

The optional Codex pre-pass:

- Sizes tracked changes together with non-ignored new files in scope.
- Large reviews partition new files separately because a Git diff against HEAD omits them.
- Unknown line counts stay visible.
- An explicitly tracked-only review keeps its narrower scope.

### Codemap-py behavior

| At a glance |  |
| -- | -- |
| Default | Auto mode: Codemap context is used when available |
| Strict | `--codemap` stops and reports a strict-mode failure when Codemap is unavailable |
| Off | `--no-codemap` always disables it |

- A missing, timed-out or invalid registered checker leaves freshness `unknown`.
- Report the reason and continue when the CLI and index are usable, even in strict mode.
- Only a verified `current` verdict establishes freshness.

In auto mode, Codemap-py prepares a missing or stale project index under the active provider contract; no flag is needed.

- Explicit confirm-first, frozen and skip preferences remain controlling.
- Each gate persists its result before later consumers reload it, including stale continuation without query-time refresh.

Disabling Codemap disables structural lookup only. Feature, fix, refactor and batch test loops still select tests with path/import heuristics, execute the selection and propagate failures.

| State | Behavior |
| -- | -- |
| Installed + current index + auto mode | Use Codemap context |
| Installed + no index + auto mode | Gate A follows the active provider: automatic preparation by default, explicit confirm-first/frozen preferences preserved |
| Installed + stale index + auto mode | Gate B per the installed contract: `codemap-py` ≥ 0.39.0 refreshes automatically (asks only if `LAZY_CODEMAP` is set); older installs ask first |
| Not installed + auto mode | Continue without Codemap |
| Any unavailable state + `--codemap` | Stop and report strict-mode failure |
| Any state + `--no-codemap` | Always disabled |

> [!TIP]
>
> `--codemap` = **strict assertion** — useful in CI or to guarantee structural context always applied. `--no-codemap` skips codemap for specific run (e.g. non-Python submodule).

### Python tooling

| At a glance |  |
| -- | -- |
| Runner detection | Auto-detects the project's runner (`uv`, Poetry, tox, Make, or `python -m pytest`) |
| Missing tools | Optional tools such as ruff or mypy are reported and skipped |
| Decisive step | The test runner remains the decisive verification step |

The quality stack is shipped by `develop`.

### Hooks

| At a glance |  |
| -- | -- |
| Registration | Automatic from `hooks/hooks.json` when the plugin is enabled — no `settings.json` edits needed |
| Runtime | `node` from PATH, then `/opt/homebrew/bin/node` or `/usr/local/bin/node` |
| Audit | Hook decisions are logged to `~/.claude/logs/audit/` |

The blueprint and sentinel classifiers:

- Treat command-table names inside fixed ordinary quoted search operands as inert data.
- Command substitutions, variable writes and existing arithmetic-expression refusals remain checked.
- JavaScript classifiers also reject executing Git configuration and environment overrides consistently with the Python manifest generator.
- The sentinel module retains its narrower command whitelist.
- Blueprint matching preserves whitespace and literal hashes inside quoted values, including multiline values.
- A change in that data follows normal permission checks.

Hooks register automatically from `hooks/hooks.json` when the plugin is enabled — no `settings.json` edits needed.

- Each hook runs `node` from PATH, then `/opt/homebrew/bin/node` or `/usr/local/bin/node`; when none exists, the hooks skip without blocking and one `SessionStart` check reports once per session that they are inactive.
- The plugin's `bin/python` and native Windows `bin/python.cmd` preserve the shipped `python` command and probe candidate runtimes for Python 3.10+ before executing the workload once.
- Plugin `bin/` follows system directories on PATH, so an eligible system `python` takes precedence; missing eligible runtimes produce a clear diagnostic.

| Hook | Event | Behaviour |
| -- | -- | -- |
| [`agent-router.js`](../hooks/agent-router.js) | `PreToolUse` (`Agent`) | Reroutes `Agent()` calls when the requested agent is not installed: exact match → semantic match → `general-purpose`. |
| [`allow-dispatch.js`](../hooks/allow-dispatch.js) | `PreToolUse` (`Bash`) | The only registered Bash auto-allow hook. Asks two decision modules in rank order and emits the first allow; details below the table. |
| [`audit-close.js`](../hooks/audit-close.js) | `PostToolUse`, `PostToolUseFailure` (`Bash`), `SessionStart`, `SessionEnd` | Appends one audit record per completed Bash call and per session boundary; writes nothing to stdout. |
| [`write-guard.js`](../hooks/write-guard.js) | `PreToolUse` (`Edit`, `Write`, `NotebookEdit`) | Grants nothing — forces a confirmation on writes to untracked files in the protected set. Details below the table. |
| [`stale-plugin-check.js`](../hooks/stale-plugin-check.js) | `SessionStart` | Warns when this session still runs a replaced develop version, once per session and version. Silent when current; never blocks. |
| [`enforce-review-header.js`](../hooks/enforce-review-header.js) | `PreToolUse` (`AskUserQuestion`), `PostToolUse` (`AskUserQuestion`), `Stop` | Blocks only the owning workflow follow-up until its report exists and the follow-up call's first question text is a short plain summary. Details below the table. |
| `report-header-table.js` | Shared local module | Shared local module ([source](../hooks/report-header-table.js)): matches workflow-specific questions and current report headers; at question time checks only the call's first question text, at Stop only the final reply after the turn's last tool call. |
| [`blueprint-allow.js`](../hooks/blueprint-allow.js) | Decision module of `allow-dispatch.js` | Exact-matches a normalized Bash command against the committed `blueprint-manifest.json`, so verbatim bash shipped in this plugin's skills runs without a prompt. |
| [`sentinel-read-allow.js`](../hooks/sentinel-read-allow.js) | Decision module of `allow-dispatch.js` | Auto-allows pre-canned TMPDIR sentinel-read and `$(date +FMT)` idioms inside read-only commands. |
| [`lib/audit-log.js`](../hooks/lib/audit-log.js) | Shared module | Append-only record writer behind `allow-dispatch.js` and `audit-close.js`; never throws, so a logging failure cannot change a permission decision. |

Hook details:

- `allow-dispatch.js` asks two decision modules in rank order and emits the first allow:
  - `blueprint-allow.js` (exact match against this plugin's committed `blueprint-manifest.json`, so verbatim bash shipped in its own skills runs without a prompt).
  - `sentinel-read-allow.js` (pre-canned TMPDIR sentinel-read and `$(date +FMT)` idioms inside read-only commands).
  - Anything else falls through to normal permission checks; exits 0 on every path.
- `write-guard.js` forces a confirmation on writes to untracked files in the protected set (`CLAUDE.md`/`AGENTS.md`, `.claude/settings*.json`, `.pre-commit-config.yaml`, `pyproject.toml`).
  - A tracked protected file never asks; a protected file the session created asks once on creation.
  - Source, tests, `.github/**`, `CHANGELOG.md` and lockfiles are unprotected.
- `stale-plugin-check.js` warns with the loaded and installed versions and the restart step (`exit, then claude --resume <session_id>`).
  - It tells the model not to run develop workflows on the stale copy until the user chooses, through `AskUserQuestion`, to restart or continue — once per session and version.
- `enforce-review-header.js` blocks the follow-up until the question text carries a report path, `Title`, `Outcome`/`Verdict`; at most 1,500 characters, no table.
  - Diagnostic/recovery questions remain available; unreadable delivery evidence is not success.
  - On Stop: keeps a turn going once per report when its final reply lacks the full header table.

Hook decisions are logged: `allow-dispatch.js` and `audit-close.js` append one JSON line per Bash call to `~/.claude/logs/audit/` (see [Auto-allow audit log](reference.md#auto-allow-audit-log)).

Executable helper blocks:

- They resolve and export `PLUGIN_ROOT` before calling `python "$PLUGIN_ROOT/bin/<script>.py"`.
- Loaders render the plain bootstrap token in modes and templates to the validated owning-plugin path.
- The blueprint hook checks the bound source template and exact rendered command; altered commands still use normal permission checks, and deny rules remain effective.

> [!NOTE]
>
> Run these examples from a host-substituted or loader-rendered copy; an ordinary shell does not supply the bootstrap token.

### Artifact directories

| At a glance |  |
| -- | -- |
| Location | Project root, all gitignored |
| Retention | Completed runs cleaned after 30 days |
| Interrupted runs | No `result.jsonl`; kept for debugging |

Skills write to these dirs at project root (all gitignored):

| Directory | Contents |
| -- | -- |
| `.plans/active/` | Plan files from `/develop:plan`, diagnosis files from `/develop:debug` |
| `.developments/<timestamp>/` | Feature/fix/refactor checkpoint evidence; targeted-test records (`test-targets.jsonl`) and full run logs |
| `.developments/review/<timestamp>/` | Standalone review batch requests and per-agent handover files; reviews within a development session use `<run>/review/<timestamp>/` |
| `.reports/develop-review/<timestamp>/` | Consolidated final report from `/develop:review`, separate from OSS PR-review intake |

Completed runs cleaned after 30 days. Interrupted runs (no `result.jsonl`) kept for debugging.

See also: [Develop — how it works](how-it-works.md) · [Develop — plan, feature, fix, refactor](plan-and-build.md) · [Develop — debug, review, setup](debug-review-setup.md) · [Develop — workflows](workflows.md) · [Develop — troubleshooting](troubleshooting.md) · [Develop — reference](reference.md)
