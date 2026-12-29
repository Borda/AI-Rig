# Foundry — plugin reference

[📖 Foundry README](../README.md)

Plugin structure, bin helpers, the auto-allow audit log and development and testing notes. Come here when you want to know where things live or how a helper behaves.

<a id="-plugin-structure"></a>

## 🏗️ Plugin structure

```text
plugins/cc_foundry/
├── .claude-plugin/    plugin.json (version + metadata), env-defaults.json, permissions-{allow,deny}[-retired].json merged by /foundry:setup
├── agents/            10 specialist agent files (flat — a nested `agents/<x>/y.md` would register as a dispatchable agent)
├── references/        agent sidecar fragments (`references/<agent>/*.md`), loaded on demand; outside `agents/` so never scanned as agents
├── skills/            11 skill directories (audit, brainstorm, calibrate, create, distill, humanizer, investigate, manage, profile, session, setup)
├── rules/             17 rule files symlinked to ~/.claude/rules/foundry-*.md by /foundry:setup (+ on-demand bodies in rules/_full/)
├── hooks/             hooks.json registrations + Node hook scripts and hooks/lib/
├── bin/               Python helpers used by skills and hooks (see Bin helpers below)
├── assets/images/     SVG execution diagrams and viewer screenshot embedded in this README
├── CLAUDE.src.md      workflow rules + the five delivery principles; /foundry:setup Step 12 copies → ~/.claude/CLAUDE.md
├── TEAM_PROTOCOL.md   AgentSpeak v2 inter-agent protocol
└── permissions-guide.md  annotated allow/deny reference (copied to .claude/ by /foundry:setup)
```

Hooks register through [`hooks/hooks.json`](../hooks/hooks.json) (`${CLAUDE_PLUGIN_ROOT}` paths). All hooks fail open unless noted: a hook that crashes grants nothing and falls back to normal permission handling. The push guard (`commit-guard.js`) and the GitHub write guard (`gh-write-guard.js`) are the exception: on Claude Code 2.1.295 or later, a Bash or Monitor call is blocked when one of them crashes or times out. Without Node.js neither guard runs, so nothing is blocked; the plugin reports the missing Node.js at session start.

### Hook state and cleanup

Activity state:

- Activity state for task logging, the statusline and batch nudges lives under owner-private `claude-state-user-<uid>/claude-state-<session>/` in TMPDIR or the OS temp directory; absent session IDs do not share activity state.
- Router caches and stale-plugin warning markers are owner-private, and warning writes are exclusive.
- Report-header sentinels are checked for owner, type and links before reading.
- Restored repository contracts and handovers carry fresh untrusted-content fences; PreCompact saves only owner-verified contracts.

Project state:

- The [checkout's project state directory](skills-workflow.md#foundry-session) holds `session-context.md`, the `session/` handover store including `LATEST`, `hook-errors.jsonl`, and `develop-review-state.md`.
- Hooks only read the project-local `.temp/state/skill-contract.md`. Subscription state stays in `~/.claude/state/subscription.json`.
- Hook expiry in the project store removes only abandoned `.state-<32 hex digits>` temporary files older than 30 days. Hooks leave the checkout's old `.claude/state/` intact.

Session-end sweep:

- At session end `task-log.js` also expires project artifacts older than 30 days, but only in an artifact root that carries a `.foundry-owned` marker.
- It adds the marker to a root that holds Foundry's own run layout (timestamped run folders, `pr-<N>` review folders, or `bridge`, `colab`, `gh` or `codemap` folders), and leaves any other `.cache`, `.temp`, `.experiments` or `.developments` content, and `.plans/blueprint`, alone.
- It never touches `.temp/colab/`, where `colab-session` records which runtimes a run still holds, or `.temp/jobs-runner/`, where `jobs-runner` saves the result files of rented jobs.
- Each sweep appends one record per root that lost files to `~/.claude/logs/sweep.jsonl`.
- Cleanup preserves files when Git cannot reliably enumerate tracked paths, including damaged repository metadata.
- The Foundry cleanup rule selects old loop runs by their `result.jsonl` age and old review runs at their respective run directory levels.
- For plan, cache and temp containers it removes aged files individually.

| `FOUNDRY_SWEEP` value | Effect |
| -- | -- |
| `off` | No sweep records |
| `counts` (default) | Records counts per root |
| `paths` | Adds the removed paths |
| `dry-run` | Lists what would expire, deletes nothing and adds no marker |

Opt-ins and guards:

- Automatic linting requires user-set absolute `FOUNDRY_LINT_CONFIG` before Claude starts; repository config alone does not opt in.
- External routing requires `AGENT_ROUTER_ALLOW_EXTERNAL=1`.
- Markdown normalization runs after Edit on regular in-project files, refuses symlinked targets, and grants no permission.
- Bash and Monitor share the rewritten-command and approval checks; RTK rewrites do not allow a command by themselves.
- Native PowerShell hook behavior remains unverified.

> [!NOTE]
>
> `gh api --allow-escape-sequences` is recognized by the write guard as an output-display flag, including `=true` and `=false`; write detection and single-use approval stay unchanged. The read allow hook intentionally excludes it, so each use reaches normal permission handling before terminal escape sequences enter the session.

### Hook inventory

| Hook | Purpose |
| -- | -- |
| [`agent-router.js`](../hooks/agent-router.js) | PreToolUse `Agent`: 3-tier fallback routing when an agent name does not resolve |
| [`agent-spend-guard.js`](../hooks/agent-spend-guard.js) | PreToolUse: denies an `Agent()` spawn without `subagent_type`; gives each spawned agent a tool-call budget (default 400, `FOUNDRY_AGENT_CALL_CAP`) and denies all tools but `Write`/`SendMessage` past it |
| [`allow-dispatch.js`](../hooks/allow-dispatch.js) | PreToolUse Bash/Monitor: the one registered auto-allow hook; asks the decision modules in rank order and logs the verdicts |
| [`approval-guard.js`](../hooks/approval-guard.js) | Records your Approve answers as grants/tokens; blocks agent writes to approval records |
| [`artifact-guard.js`](../hooks/artifact-guard.js) | Feedback on `.reports/` and `.temp/` Markdown size and density; never blocks |
| [`audit-close.js`](../hooks/audit-close.js) | Appends completion and session-boundary rows to the auto-allow audit log |
| [`batch-nudge.js`](../hooks/batch-nudge.js) | Reminds an agent after 4 consecutive single read-only tool calls to batch them |
| [`blueprint-allow.js`](../hooks/blueprint-allow.js) | Decision module: allows a Bash command that exactly matches a shipped skill blueprint |
| [`commit-guard.js`](../hooks/commit-guard.js) | Blocks force pushes; spends the single-use push token; `--check-grant` reports the local Git grant |
| [`enforce-audit-header.js`](../hooks/enforce-audit-header.js) | Blocks audit's fix follow-up question until the Audit Report is delivered |
| [`enforce-profile-header.js`](../hooks/enforce-profile-header.js) | Blocks the profile follow-up question until the report header is delivered |
| [`enforce-loop-table.js`](../hooks/enforce-loop-table.js) | Continues a turn once when a review round was recorded but the reply lacks the full progress table |
| [`gh-write-guard.js`](../hooks/gh-write-guard.js) | Blocks every `gh` write without a single-use approval of the exact command |
| [`github-read-allow.js`](../hooks/github-read-allow.js) | Decision module: allows commands made only of allowlisted `gh` reads |
| [`idle-worktrees.js`](../hooks/idle-worktrees.js) | SessionStart: names idle managed worktrees; removes nothing |
| [`lint-on-save.js`](../hooks/lint-on-save.js) | Runs pre-commit after Write/Edit; async, cross-session lock, 15 s timeout, skips `.temp/` |
| [`md-compress.js`](../hooks/md-compress.js) | Normalizes Markdown whitespace and table padding on Edit |
| [`report-header-table.js`](../hooks/report-header-table.js) | Shared check that report headers and follow-up questions carry the required summary |
| [`rtk-rewrite.js`](../hooks/rtk-rewrite.js) | Rewrites `git status` to `rtk` for token compression; lossy, unrecoverable and unmeasured verbs run raw |
| [`rule-inject.js`](../hooks/rule-inject.js) | Injects `agent-spawn.md` and `git-commit.md` on first use; restores the skill contract after compaction |
| [`rules-check.js`](../hooks/rules-check.js) | SessionStart: names missing `foundry-*.md` rule links when setup never ran |
| [`sentinel-read-allow.js`](../hooks/sentinel-read-allow.js) | Decision module: allows sentinel reads and date stamps in read-only compounds |
| [`session-restore.js`](../hooks/session-restore.js) | On `/clear`, injects an unconsumed handover under 30 minutes old from the checkout's config-home store |
| [`stale-plugin-check.js`](../hooks/stale-plugin-check.js) | SessionStart: warns when the loaded plugin copy is orphaned or not the installed one |
| [`statusline.js`](../hooks/statusline.js) | Status bar agent, Codex bridge run (🧠) and tool counts |
| [`task-log.js`](../hooks/task-log.js) | Tracks agents, tasks and timings, preserves compaction context, and writes persistent project state in the Claude config home |
| [`teammate-quality.js`](../hooks/teammate-quality.js) | TeammateIdle: sends an idle teammate to claimable pending tasks, again only after they change; TaskCompleted: no-op |
| [`write-guard.js`](../hooks/write-guard.js) | Asks before writing untracked `CLAUDE.md`/`AGENTS.md`, `.claude/settings*.json`, `.pre-commit-config.yaml`, `pyproject.toml` |
| [`lib/approval-store.js`](../hooks/lib/approval-store.js) | The one module hooks ask about approvals: `covers(action)` binds and spends a token; only it loads the record backend |
| [`lib/command-classifier.js`](../hooks/lib/command-classifier.js) | One parser the guards share: push, force and dry-run of a git invocation, approval scope of a gh invocation |
| [`lib/approval-grants.js`](../hooks/lib/approval-grants.js) | Record backend behind the store: scope table, record files, transcript proof, writer and self-grant guard |
| [`lib/audit-log.js`](../hooks/lib/audit-log.js) | Append-only audit record writer used by `allow-dispatch.js` and `audit-close.js` |
| [`lib/project-state.js`](../hooks/lib/project-state.js) | Resolves the config-home store per checkout, checks state file access, and handles legacy notices and temporary file expiry |
| [`lib/shell-git.js`](../hooks/lib/shell-git.js) | Quote-aware shell lexer used by the git and `gh` guards |

For per-hook detail see the header comment of each script in `hooks/`; the repository-level [`.claude/README.md`](../../../.claude/README.md) summarizes the rule and hook inventory.

<a id="bin-helper-inventory"></a>

## 🧰 Bin helpers

`bin/` holds Python helpers (Python 3.10+, no shell scripts) that skills and hooks call; they are workflow support, not additional slash-command skills. Invoke them through the owning skill or with the installed plugin root. Main groups:

| Group | Covers |
| -- | -- |
| **Audit and document checks** | The deterministic Layer-1 checks behind `/foundry:audit` (cross-reference, layout, fence/tag symmetry, plugin version sync, README drift via `check_readme_drift.py`, orphaned helpers via `check_orphaned_bin.py`, bare program launches and unbounded timed children via `check_program_launch.py`, efficiency signals). |
| **Session, install and state** | Path and plugin-root resolvers, config-home project state resolver (`project_state_dir.py`), settings merge (`settings_json.py`), run-directory creation, append-only ledgers, review-loop recording, compaction gate, spawned-agent deadline reporting (`agent_watch.py`), stale lock and worktree cleanup, session status evidence, symlink guard. |
| **Reporting, sync and transforms** | Profile analyzers (`timing_analyzer.py`, `cost_analyzer.py`), blueprint manifest builder, cross-plugin shared-file propagation (`propagate_shared.py`), code-block extraction, flag parsing. |
| **Auto-allow audit** | `verify_blueprint_audit.py` verifies and prunes the audit log (see [Auto-allow audit log](#auto-allow-audit-log)). |

**Ledger confinement** — `append_ledger.py` limits where a ledger may be written:

- Without `--run-root`, it authorizes only `.reports/`, `.temp/`, `.notes/`, `.experiments/` and `.developments/` directly under the ledger's nearest `.git` ancestor, falling back to cwd.
- Optional `--run-root` replaces those defaults with an existing run directory; `--history-root` adds ledger destinations and `--source-root` adds read-only sources.
- Linked paths, parent traversal and combined inputs above 64 MiB are refused before appending or deleting staged records.

Portability and versions:

- Status labels printed by `propagate_shared.py` and `check_orphaned_bin.py` are ASCII, so they work with legacy console encodings such as Windows cp1252.
- Plugin manifests accept numeric `X.Y.Z` versions: unchanged or one patch, minor, or major bump from committed HEAD.

<a id="auto-allow-audit-log"></a>

## 🧾 Auto-allow audit log

| At a glance |  |
| -- | -- |
| Writers | `allow-dispatch.js` and `audit-close.js`, one JSON line each per Bash call |
| Location | `~/.claude/logs/audit/` |
| Verify and prune | `verify_blueprint_audit.py` |
| Disable | `RIG_AUDIT=0` |

Classifier behaviour:

- The blueprint and sentinel classifiers treat command-table names inside fixed ordinary quoted search operands as inert data.
- Command substitutions, variable writes and existing arithmetic-expression refusals remain checked.
- JavaScript classifiers also reject executing Git configuration and environment overrides consistently with the Python manifest generator.
- The sentinel module retains its narrower command whitelist.

`allow-dispatch.js` and `audit-close.js` append one JSON line each per Bash call to `~/.claude/logs/audit/`: one file per session (`s-<key>.jsonl`, the key being a hash of the session id) plus a shared `_no-session.jsonl` for calls that arrive without one.

- A record names the deciding plugin and hook, the session and tool-call ids, the working directory, the effective decision with its lane and provenance, and all three decision modules' own verdicts.
- Command text is never written — only a digest, and for a provenance allow the manifest `src` it matched.
  - The limit: `task-log.js` already writes the first 200 characters of every Bash command into `timings.jsonl` under the same `tool_use_id`.
  - That text is masked first (env assignments, credential-named values and flags, URL credentials, Bearer values, well-known token prefixes), and `task-log.js` tightens the log directory to `0700` and log files to `0600`.
- With several plugins installed each writes its own rows and nothing coordinates them, so one completed call yields one row per plugin at each end. That is corroboration, not duplication.
- `RIG_AUDIT=0` disables audit writing without changing any permission decision.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" verify
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" prune --older-than 30 --dry-run
```

- `verify` exits 1 only when a record's own hash fails to verify; torn framing from concurrent appends and every classification are warnings.
  - `record_hash` detects a record that changed after it was written — it is not tamper-evidence, because the same user owns the log, the hooks and the checker.
- Read the classifications as observations rather than proof.
  - A call with a decision row and no completion row is reported as `completion-unobserved` when the session later ended and `in-flight-or-hard-kill` when it did not.
  - Neither distinguishes a refusal at the prompt from a deny rule elsewhere or a closer that died.
  - That a tool ran never establishes that a human approved it.
- `prune` is the only component that deletes a log file, is never run by a hook, and never prunes `_no-session.jsonl` by age — a growing one means the host stopped sending a session id. Nothing schedules `prune`.

Records follow the twelve mandatory fields of ["Agent Audit Trail: A Standard Logging Format for Autonomous AI Systems"](https://datatracker.ietf.org/doc/draft-sharif-agent-audit-trail/), an active individual-submission Internet-Draft that is not endorsed by the IETF and has no standing in its standards process. Deliberate deviations:

- `outcome` adds `pending`, because a decision that has not executed yet has no outcome in the draft's vocabulary.
- `trust_level` is `plugin`/`unknown` rather than the draft's `L0`–`L4`, because what is observed is which component proposed an allow, not an authentication level.
- `agent_id` is `<plugin>/<hook>` rather than a URI; `session_id` is the host's id verbatim rather than a UUID.
- `parent_record_id` and `prev_hash` are always null, because this log is not chained — lineage is derived on read instead.

<a id="-development--testing"></a>

## 🧪 Development / testing

| At a glance |  |
| -- | -- |
| Runner | One runner (pytest) covers both Python `bin/` scripts and JS hooks |
| Requires | Python ≥ 3.10 and Node ≥ 18 |
| CI | Full suite on every push to `main` and on PRs touching `plugins/` |

One runner (pytest) covers both Python `bin/` scripts and JS hooks. Current test count: `grep -rc 'def test_' plugins/cc_foundry/tests/*.py | awk -F: '{s+=$2} END{print s}'`.

Apply pytest markers and conditional skips directly to test functions or existing test classes.

**Run locally** (requires Python ≥ 3.10 and Node ≥ 18 — run from repo root):

```bash
pip install pytest pytest-cov
pytest plugins/cc_foundry/tests/ -v
```

JS hook tests only:

```bash
pytest plugins/cc_foundry/tests/ -v -k "js"
```

- **JS hook tests** are subprocess, black-box contract tests:
  - Each spawns a real `node <hook>.js` with a JSON payload on stdin and asserts filesystem side-effects (under the owner-private temporary state root) and exit codes.
  - The `run_hook` and `state_dir` fixtures live in `conftest.py`.
  - Python is only the orchestrator, so no `package.json` or `node_modules` is needed.
  - Tradeoff: these tests cover the hook *interface* contract, not individual JS function internals.
- **Python `bin/` script tests** cover the helpers directly, one test module per script under `plugins/cc_foundry/tests/`.
- Tests are grouped in topic subfolders (`audit/`, `hooks/`, `paths/`, `analysis/`, …); the hooks suite includes the guards, auto-allow decision modules, audit log, and the shell lexer.

CI runs full test suite on every push to `main` and on PRs touching `plugins/` (see `.github/workflows/ci-tests.yml`).

See also: [Foundry — Git and GitHub approvals](approvals.md) · [Foundry — how it works](how-it-works.md) · [Foundry — configuration-maintenance skills](skills-maintenance.md) · [Foundry — workflow skills](skills-workflow.md) · [Foundry — agents reference](agents.md) · [Foundry — rules and configuration](rules-and-config.md) · [Foundry — troubleshooting](troubleshooting.md)
