# Develop — reference

[📖 Develop README](../README.md)

A lookup page for when you need an exact name: skill, rule and hook inventory with the permission notes, and the main bin helpers.

## Skills, rules and hooks

| At a glance |  |
| -- | -- |
| Skills | Seven slash commands under `/develop:`, one `SKILL.md` each |
| Rules | Quality gates, delivered as `develop-quality-gates.md` |
| Hooks | See the [Hooks](configuration.md#hooks) table |
| Permissions | Allow, retired-allow and deny manifests merged by `/develop:setup` |

**Skills, rules and hooks**:

| Skill | Purpose |
| -- | -- |
| [`/develop:plan`](../skills/plan/SKILL.md) | Scope a task: classification, complexity, risks |
| [`/develop:feature`](../skills/feature/SKILL.md) | TDD-first feature development |
| [`/develop:fix`](../skills/fix/SKILL.md) | Reproduce-first bug fixing |
| [`/develop:refactor`](../skills/refactor/SKILL.md) | Test-first refactoring with a safety net |
| [`/develop:debug`](../skills/debug/SKILL.md) | Investigation-first root-cause diagnosis |
| [`/develop:review`](../skills/review/SKILL.md) | Local Python review across multiple dimensions |
| [`/develop:setup`](../skills/setup/SKILL.md) | Deliver this plugin's rule symlinks |

| Rule | Purpose |
| -- | -- |
| [`rules/quality-gates.md`](../rules/quality-gates.md) | Complete quality gates; delivered as `develop-quality-gates.md` |
| [`rules/quality-gates-delta.md`](../rules/quality-gates-delta.md) | Develop-specific delta, linked instead when foundry delivers its copy |
| [`rules/_full/adversarial-loop.md`](../rules/_full/adversarial-loop.md) | Procedure for explicitly requested iterative review/fix loops |

Hooks: see the [Hooks](configuration.md#hooks) table.

**Plugin structure**:

```text
plugins/cc_develop/
├── .claude-plugin/    -- plugin.json manifest and permissions-*.json manifests
├── assets/images/     -- animated execution diagrams
├── bin/               -- deterministic helper scripts
├── hooks/             -- hook registrations and modules
├── rules/             -- quality-gates.md (delivered as ~/.claude/rules/develop-quality-gates.md)
└── skills/            -- plan, feature, fix, refactor, debug, review, setup (one SKILL.md each)
```

**Permission manifests** (merged into `~/.claude/settings.json` by `/develop:setup`, Step 5):

| Manifest | Contents |
| -- | -- |
| `.claude-plugin/permissions-allow.json` | Lists the tool calls the skills expect to be pre-approved. |
| `.claude-plugin/permissions-allow-retired.json` | Lists allow rules earlier versions shipped, for `/develop:setup` to remove. |
| `.claude-plugin/permissions-deny.json` | Its counterpart — the operations that must stay denied no matter how broad the allow list becomes. |

More on these two manifests:

- `.claude-plugin/permissions-allow-retired.json`: `/develop:setup` removes exactly the rules it lists from `settings.json` through `--drop-allow-file`, keeping the rule text out of the command line. The setup summary counts removals from this complete retirement set.
- `.claude-plugin/permissions-deny.json`: covers destructive shell and git commands (`rm -rf`, `sudo`, `ssh`, `chmod 777`, force-push, `claude --dangerously-skip-permissions`). It holds no gh write or local branch/tag deletion entry.

The merge is otherwise additive and idempotent:

- Setup removes the obsolete `Bash(gh api repos/*:*)` and `Bash(gh api search/*)` allow entries and the broad `Bash(claude:*)`, `Bash(find:*)`, `Bash(node:*)`, `Bash(sed:*)`, `Bash(eval:*)` and `Bash(xargs:*)` entries. It also removes the broad `Bash(git remote:*)`, which also matched `git remote set-url` and `add`; the read forms `git remote`, `-v`, `get-url` and `show` replace it. Every other existing allow and deny entry is preserved.
- Deny entries are prefix matches, so they stop the documented command forms rather than every possible flag ordering.

> [!IMPORTANT]
>
> Develop ships no git/gh guard; foundry supplies that guard (requires `foundry` plugin).
>
> - Develop's allow list ships no `gh api` entry (`Bash(gh api repos/*)`, `Bash(gh api graphql:*)` and `Bash(gh api search/*)` also matched writes, `--hostname <host>` or `-F key=@file`) and omits `Bash(git branch:*)` and `Bash(git tag:*)`.
> - Without foundry or other matching user rules, these command families reach normal permission handling on new installs, including prompts for routine reads such as `git branch --show-current`; with foundry installed, its gh read lane frees plain `gh api` reads.

Upgrades:

- They remove a `Bash(gh api search/*)` entry from existing settings.
- They preserve existing `Bash(git branch:*)` and `Bash(git tag:*)` entries because foundry ships the same strings.
- They leave a `Bash(gh api repos/*)` or `Bash(gh api graphql:*)` entry for `/foundry:setup` to remove; without foundry, remove them manually from `~/.claude/settings.json` to restore prompts.
- Stale gh deny entries from older versions are cleaned only by `/foundry:setup` (requires `foundry` plugin).

<a id="bin-helper-inventory"></a>

## 🧰 Bin helper inventory (main helpers)

| At a glance |  |
| -- | -- |
| Count | The [`bin/`](../bin) directory holds 40 deterministic helpers |
| Listed here | Only the main ones; the full inventory is in [DEVELOPMENT.md](../DEVELOPMENT.md#bin-helper-inventory) |

- They are installed workflow support, not additional slash-command skills.
- The skills own the development workflow; the helpers handle bounded flag parsing, Codemap context, test execution, worktree setup, path resolution, and state extraction.
- The subset below is what users most often meet in run output or settings; the rest parse flags, resolve Codemap and shared paths, fetch issues, and write compaction contracts.

| Helper | Purpose |
| -- | -- |
| `dev_run_dir.py` | Create a timestamped `.developments/` run directory and optional sentinel. |
| `dev_test_targets.py` | Select the tests a change touches; `--run` runs them in one call. |
| `dev_run_tests.py` | Run the project's test command from its session sentinel without a shell; child exit status is passed through, exit 64 when no test command ran. |
| `dev_env_provision.py` | Provision eligible official-index wheels outside the project when a targeted test misses a declared package. The plan validates requirements and checks project routing and the selected interpreter's installer settings. `dev_run_tests.py`, `dev_test_targets.py --run` and `run_pytest_short.py` accept `--env <receipt>` for a retry with the original pytest flags and targets. |
| `dev_run_repro.py` | Reproduce a bug with the allow-listed pytest runner; only pytest exit 1 is reproduced, other non-zero is `! GATE ERROR`. |
| `plan_hash.py` | Record a `--plan` file's hash and flag edits made during the build. |
| `resolve_review_target.py` | Resolve a review target and its changed Python files; `--committed` diffs the branch since the default branch. |
| `adversarial_loop.py` | Record and validate review → fix loop rounds, print the progress table, and stop a repeated finding at its third occurrence. |
| `agent_watch.py` | Report each spawned agent's deliverable and deadline in one call. |
| `extract_json_field.py` | Recover a JSON object from text and print a selected field. |
| `sync_rules.py` | Install namespaced rule symlinks into `~/.claude/rules/`. |
| `merge_settings_permissions.py` | Merge the plugin's shipped allow and deny rules into `~/.claude/settings.json` in one atomic write (`/develop:setup`). |
| `verify_blueprint_audit.py` | Verify and prune the auto-allow audit log. |

#### Auto-allow audit log

| At a glance |  |
| -- | -- |
| Writers | `allow-dispatch.js` and `audit-close.js` append one JSON line each per Bash call |
| Location | `~/.claude/logs/audit/` |
| Files | One per session (`s-<key>.jsonl`, the key being a hash of the session id) plus a shared `_no-session.jsonl` for calls that arrive without one |
| Disable | `RIG_AUDIT=0` |

- A record names the deciding plugin and hook, the session and tool-call ids, the working directory, the effective decision with its lane and provenance, and both decision modules' own verdicts.
- Command text is never written — only a digest, and for a provenance allow the manifest `src` it matched.
- `task-log.js` already writes the first 200 characters of every Bash command into `timings.jsonl`.
  - That text is masked first (env assignments, credential-named values and flags, URL credentials, Bearer values, well-known token prefixes).
  - `task-log.js` tightens the log directory to `0700` and log files to `0600`.
- With several plugins installed each writes its own rows and nothing coordinates them, so one completed call yields one row per plugin at each end. That is corroboration, not duplication.
- `RIG_AUDIT=0` disables audit writing without changing any permission decision.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" verify
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" prune --older-than 30 --dry-run
```

- `verify` exits 1 only when a record's own hash fails to verify; torn framing from concurrent appends and every classification are warnings.
  - `record_hash` detects a record that changed after it was written — it is not tamper-evidence, because the same user owns the log, the hooks and the checker.
- A call with a decision row and no completion row is reported as `completion-unobserved` when the session later ended and `in-flight-or-hard-kill` when it did not.
  - Neither distinguishes a refusal at the prompt from a deny rule elsewhere or a closer that died.
  - That a tool ran never establishes that a human approved it.
- `prune` is the only component that deletes a log file, is never run by a hook, and never prunes `_no-session.jsonl` by age — a growing one means the host stopped sending a session id.
  - Nothing schedules `prune`.

> [!IMPORTANT]
>
> Modify any skill → update this README before finishing — unsynced change = incomplete change.

Evidence and real-case acceptance:

- Shipped `rules/quality-gates.md` requires cited proof for factual, causal and completion claims, a representative real case alongside TDD, and unchanged user-authorized behavior.
- Mocks are supplementary polishing after real behavior is validated; unavailable real acceptance stays explicit.

See also: [Develop — how it works](how-it-works.md) · [Develop — plan, feature, fix, refactor](plan-and-build.md) · [Develop — debug, review, setup](debug-review-setup.md) · [Develop — workflows](workflows.md) · [Develop — configuration](configuration.md) · [Develop — troubleshooting](troubleshooting.md)
