# Research — hooks, rules, artifacts and bin tools

[📖 Research README](../README.md)

You can skip this page and still use the plugin. It's here for when you want to know what the plugin installs: hooks, rules, the permissions merge and bin tools.

<a id="-hooks-rules-artifacts-and-bin-tools"></a>

## 📐 Hooks, rules, artifacts, and bin tools

### Hooks

| At a glance |  |
| -- | -- |
| Registration | From `hooks/hooks.json` when the plugin is enabled; no settings edit is needed |
| Runtime | `node` from PATH, then `/opt/homebrew/bin/node` or `/usr/local/bin/node` |
| Audit log | One JSON line per Bash call under `~/.claude/logs/audit/` |

Classifier behaviour:

- The blueprint and sentinel classifiers treat command-table names inside fixed ordinary quoted search operands as inert data.
- Command substitutions, variable writes and existing arithmetic-expression refusals remain checked.
- JavaScript classifiers also reject executing Git configuration and environment overrides consistently with the Python manifest generator.
- The sentinel module retains its narrower command whitelist.

Hooks register from `hooks/hooks.json` when the plugin is enabled; no settings edit is needed.

How executable helper blocks and the blueprint hook work:

- Executable helper blocks resolve and export `PLUGIN_ROOT` before calling `python "$PLUGIN_ROOT/bin/<script>.py"`.
- Loaders render the plain bootstrap token in modes and templates to the validated owning-plugin path.
- The blueprint hook checks the bound source template and rendered command, preserving whitespace and blank lines inside quoted arguments in the digest.
- An altered quoted value uses normal permission checks, and deny rules remain effective.

> [!NOTE]
>
> Run these examples from a host-substituted or loader-rendered copy, where the bootstrap token is available.

- They run `node` from PATH, then `/opt/homebrew/bin/node` or `/usr/local/bin/node`. When none exists, hooks skip without blocking and one `SessionStart` check reports once per session that they are inactive.
- The plugin's `bin/python` and native Windows `bin/python.cmd` probe candidate runtimes for Python 3.10+ before executing the workload once. An eligible system `python` takes precedence; missing eligible runtimes produce a clear diagnostic.

| Hook | Event | Purpose |
| -- | -- | -- |
| [`agent-router.js`](../hooks/agent-router.js) | `PreToolUse(Agent)` | Exact agent route, semantic fallback, then `general-purpose`. |
| [`allow-dispatch.js`](../hooks/allow-dispatch.js) | `PreToolUse(Bash)` | Only registered Bash auto-allow hook; asks the two decision modules below and logs one audit record. |
| [`sentinel-read-allow.js`](../hooks/sentinel-read-allow.js) | decision module of `allow-dispatch.js` | Allows only pre-canned read-only temporary-state idioms; other commands use normal permission checks. |
| [`blueprint-allow.js`](../hooks/blueprint-allow.js) | decision module of `allow-dispatch.js` | Allows a command only when it exactly matches this plugin's committed `blueprint-manifest.json`. |
| [`audit-close.js`](../hooks/audit-close.js) | `PostToolUse(Bash)`, `PostToolUseFailure(Bash)`, `SessionStart`, `SessionEnd` | Appends one audit record when a Bash call completes and at session boundaries; writes nothing to stdout. |
| [`write-guard.js`](../hooks/write-guard.js) | `PreToolUse(Edit, Write, NotebookEdit)` | Forces confirmation on writes to untracked protected files (agent instructions, permission config, pre-commit gate, package metadata). |
| [`stale-plugin-check.js`](../hooks/stale-plugin-check.js) | `SessionStart` | Warns once per session and version when a replaced research version is running, and asks whether to restart or continue. |
| [`enforce-topic-header.js`](../hooks/enforce-topic-header.js) | `PreToolUse(AskUserQuestion)`, `PostToolUse(AskUserQuestion)`, `Stop` | Requires a saved report and matching plain question summary; checks header-table delivery in the final reply (see `/research:topic`). |
| [`report-header-table.js`](../hooks/report-header-table.js) | shared module | Verifies header-table delivery for `enforce-topic-header.js`. |
| [`lib/audit-log.js`](../hooks/lib/audit-log.js) | shared module | Append-only audit record writer; never throws, never deletes. `RIG_AUDIT=0` disables writing only. |

The audit log holds one JSON line per Bash call under `~/.claude/logs/audit/`; command text is never written.

After the guarded resolver prologue below:

- `verify` checks audit-log record hashes.
- `prune --older-than 30 --dry-run` previews deletion of old log files.

> [!NOTE]
>
> Nothing schedules `prune`, and the log is an observation record, not tamper-evidence.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" verify
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" prune --older-than 30 --dry-run
```

### Rules

| Rule | Purpose |
| -- | -- |
| [`rules/quality-gates.md`](../rules/quality-gates.md) | Complete quality gates: confidence blocks, report/header format, adversarial review/fix loops. |
| [`rules/quality-gates-delta.md`](../rules/quality-gates-delta.md) | Scope and output-routing delta used when foundry already delivers the shared gates. |

Progress tables:

- They come only from the ledger helper and include reconciliation of previous dispositions and current carried, repeat-route and new findings for all tiers and security.
- A loop that continues in a linked run keeps one table: every round since the first one, numbered through.
- Old means a known invariant, including closed history, rather than only previous-row carryover.
- Reviews run before a ledger are disclosed as pre-ledger prose, never invented table rows.

When the full loop activates:

- Repeated review/fix requests, a second independent review of the same change, or a repeated skill review/fix cycle activate the full loop before the next reviewer dispatch, with its stop rules and round budget.
- The round budget is a default of 4 review rounds after the baseline when none is stated, none for a request to repeat until clean or resolve all findings.
- After each round, findings of `medium` or above still open for a third round, counted across linked runs, are grouped by shared cause and their history goes to the advisor tool or Codex (requires `bridge` plugin), which weighs a redesign against more patches; the user decides. When the repeats of earlier findings exceed 15% of the findings that were open in the last earlier round of the same scope, the three components with the heaviest repeats go there at once and are not patched before that decision. A redesign has to remove logic; when a later round names the component again, only removal or a documented limit is left. The loop ends when a full review of changed code no longer improves the score enough: when it rises or stays, or falls by less than half twice in a row, counted over all linked runs. Another full review is refused then; you choose between removing the failing part, going back, or accepting the rest as limits, and one last check follows. Each batch of fixes is checked by a fresh reviewer on its own first.

`rules/quality-gates.md` defines and requires:

- Confidence blocks on analysis output.
- Report-file and terminal-header formatting.
- Independent review/fix cycles that follow its local adversarial-loop procedure.

Reviewer routing and confidence:

- With Foundry installed, each loop round uses `foundry:challenger --codex-full`.
- With Bridge alone, permitted independent passes use `bridge:review`.
- When a challenger round reports `"codex_blocked": "quota"`, the rest of that loop runs without Codex.
- Confidence describes the correctness of the delivered result and how it was checked. Completion and gate status are reported separately.

Changelog and test practice for user-visible changes:

- In a repository with a changelog, the lead records the intent as a `- TODO:` entry when the plan is known, switches it to `- WIP:` when implementation starts and finalizes it after verification.
- Review static content in the diff or run its consumer.
- Do not add tests or hooks that only check for literal text or keys visible in the diff.

`/research:setup` installs one variant at `research-quality-gates.md`:

- When a foundry-owned `foundry-quality-gates.md` carrying the loop trigger and Codex quota stop is already delivered, it links `rules/quality-gates-delta.md` — this plugin's scope and output-routing sections only.
- Otherwise it links the complete `rules/quality-gates.md`, so a standalone install loses no rule.
- The form is chosen on each run: after foundry's rules are first delivered, upgraded, removed or downgraded, re-run `/research:setup` so the link switches form.

Before changing rule links, setup validates every source rule: a non-empty regular UTF-8 Markdown file of at most 1 MiB, with a heading, no control characters except tabs and line endings, and closed optional frontmatter. Invalid content aborts before any link is installed or removed.

### Permissions merge

`/research:setup` merges the plugin's `permissions-allow.json` and `permissions-deny.json` into `~/.claude/settings.json`. The merge is additive and idempotent.

- Allow rules shipped by earlier versions are listed in `permissions-allow-retired.json`; setup removes exactly those.
- The deny list keeps destructive shell and git commands denied (`rm -rf`, `sudo`, `ssh`, `chmod 777`, force-push, `claude --dangerously-skip-permissions`). Deny entries are prefix matches, so they stop the documented command forms rather than every possible flag ordering.
- Setup removes only the obsolete `Bash(gh api repos/*:*)` and `Bash(gh api search/*)` allow entries and the broad `Bash(claude:*)`, `Bash(find:*)`, `Bash(node:*)`, `Bash(sed:*)` and `Bash(eval:*)` entries, which nothing replaces, and the broad `Bash(git remote:*)`, which also matched `git remote set-url` and `add`; the read forms `git remote`, `-v`, `get-url` and `show` replace it. Every other existing allow and deny entry is preserved.

Research ships no git/gh guard; foundry provides it when installed. For new installs:

- No `gh api` entry ships (`Bash(gh api repos/*)`, `Bash(gh api graphql:*)` and `Bash(gh api search/*)` also matched writes, `--hostname <host>` or `-F key=@file`).
- `Bash(git branch:*)` and `Bash(git tag:*)` are omitted.
- Commands covered only by those entries, including API writes and branch/tag deletion, reach the normal permission prompt without foundry.
- Routine reads such as `git branch --show-current` may also prompt; with foundry installed, its gh read lane frees plain `gh api` reads.

For upgrades:

- Upgrades remove an existing `Bash(gh api search/*)` entry.
- Existing `Bash(git branch:*)` and `Bash(git tag:*)` entries stay because foundry uses the same strings.
- A leftover `Bash(gh api repos/*)` or `Bash(gh api graphql:*)` is left for `/foundry:setup` to remove.
- For stale gh deny entries from older versions, run `/foundry:setup` (requires `foundry` plugin); research setup preserves those denies.

> [!IMPORTANT]
>
> Standalone users must remove those manually to get the new prompt behavior.

### Bin tools

Helper scripts live in `bin/` and are invoked by the skills; they are not user commands. User-visible ones referenced above:

- `bin/check_iteration_scope.py` (iteration and rework scope checks)
- `bin/fortify_metric_stats.py` (fortify noise model)
- `bin/fence_untrusted.py` (external content and derived handoffs in verify, topic, Kaggle and data-steward)
- `bin/verify_blueprint_audit.py` (audit-log verify and prune)

See also: [Research — topic, plan, judge](plan-and-review.md) · [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — retro, kaggle, setup](retro-kaggle-setup.md) · [Research — the experiment contract](experiment-contract.md) · [Research — workflow outputs](outputs.md) · [Research — workflows](workflows.md) · [Research — agents and integrations](agents-and-integrations.md) · [Research — troubleshooting](troubleshooting.md)
