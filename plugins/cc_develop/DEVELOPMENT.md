# develop — Development Guide

Technical detail for contributors and agents working on the `develop` plugin. User-facing documentation lives in [README.md](README.md).

## Contents

- [Plugin structure](#plugin-structure)
- [Permission manifests](#permission-manifests)
- [Hook internals](#hook-internals)
- [Bin helper inventory](#bin-helper-inventory)
- [Auto-allow audit log](#auto-allow-audit-log)

## Plugin structure

```text
plugins/cc_develop/
├── .claude-plugin/
│   ├── plugin.json              -- manifest (name, version, author)
│   ├── permissions-allow.json   -- tool calls the skills expect to be pre-approved
│   ├── permissions-allow-retired.json -- obsolete allow rules /develop:setup removes
│   └── permissions-deny.json    -- operations that must stay denied (see below)
├── bin/
│   └── sync_rules.py            -- installs rules/*.md into ~/.claude/rules/
├── rules/
│   ├── quality-gates.md         -- delivered as ~/.claude/rules/develop-quality-gates.md
│   └── _full/adversarial-loop.md -- procedure for explicitly requested iterative review/fix loops
└── skills/
    ├── plan/
    │   └── SKILL.md
    ├── feature/
    │   └── SKILL.md
    ├── fix/
    │   └── SKILL.md
    ├── refactor/
    │   └── SKILL.md
    ├── debug/
    │   └── SKILL.md
    ├── review/
    │   └── SKILL.md
    └── setup/
        └── SKILL.md
```

## Permission manifests

What each `permissions-*.json` manifest holds, how `/develop:setup` merges them and what upgrades do: [reference](docs/reference.md#skills-rules-and-hooks) (Permission manifests). Edit the manifests under `.claude-plugin/` and keep that table in step.

## Hook internals

Hook behaviour, runtime and Python-launcher details live in [configuration](docs/configuration.md#hooks). This section keeps what only maintainers need.

- `allow-dispatch.js`, `blueprint-allow.js`, `audit-close.js`, `lib/audit-log.js`, `write-guard.js` and `stale-plugin-check.js` are byte-identical copies of the cc_foundry canonical, propagated via `propagate_shared.py`; edit the canonical, never the copy. `sentinel-read-allow.js` and `blueprint-allow.js` are no longer registered hooks, only decision modules `allow-dispatch.js` calls in rank order.
- `allow-dispatch.js` appends one audit record naming the effective verdict and both modules' own verdicts. It exits 0 on every path: an allow-only hook that crashes grants nothing, and the call falls back to normal permission handling.
- `sentinel-read-allow.js` skips whole-line `# …` comments inside a block rather than blocking it, and matches `..` as a path component so ellipsis and version ranges are not mistaken for traversal.
- `lib/audit-log.js` is append-only: no lock, marker, state directory or deletion path, and it never throws. `RIG_AUDIT=0` disables writing only.
- `stale-plugin-check.js` treats a session as stale when the loaded root carries `.orphaned_at` or is no longer the installed path. After the ask, a compact/clear warning drops it, while a first detection at compact/clear still asks.
- `enforce-review-header.js` counts only the follow-up call's first question text: option descriptions and previews never supply the summary, and a reply-text table before the call does not count.
  - At Stop, a shown follow-up does not satisfy the header-table check.
  - `report-header-table.js` is its shared local module.

## Bin helper inventory

These helpers are installed workflow support and maintainer surfaces, not additional slash-command skills. The skills own the development workflow; the helpers handle bounded flag parsing, Codemap context, test execution, worktree setup, path resolution, and state extraction.

| Helper | Purpose |
| -- | -- |
| `agent_watch.py` | Report each spawned agent's deliverable and deadline in one call. |
| `append_ledger.py` | Append staged `.rec` records (or `--from` files) to a growing ledger without rewriting it. |
| `adversarial_loop.py` | Record and validate review → fix loop rounds. |
| `check_bridge.py` | Report whether the Claude-Codex bridge plugin is installed and enabled (`true`/`false`, or `--status` for `available`, `disabled`, `absent`). |
| `build_codemap_batch.py` | Build one Codemap pre-flight batch for changed modules. |
| `codemap_resolve.py` | Resolve Codemap auto, strict, or disabled mode. |
| `codemap_scan.py` | Derive affected modules and emit structural Codemap queries. |
| `compaction_boundary.py` | Print the compaction Boundary step from the plugin's contract, then run the optional foundry compaction gate. |
| `derive_codemap_target.py` | Derive TARGET_MODULE/TARGET_FN from a skill goal; `--keep-state <prefix>` writes each value to a per-session sentinel the skill reads with `IFS= read -r`, so no `eval`. |
| `dev_batch_gate.py` | Decide whether feature/refactor run in batch mode (`--no-batch` opts out); when on, record the calling skill in `dev-batch-skill`. |
| `dev_codemap_gate.py` | Normalize and persist Codemap mode for all six workflows. |
| `dev_invocation_input.py` | `init <skill> --temp-dir "${TMPDIR:-/tmp}"`: validate the session identifier, replace the skill's invocation-input file in the caller's temp dir with a fresh empty one (a planted symlink is removed, never followed) and print its path. |
| `dev_issue_fetch_wrap.py` | Fetch and persist upstream issue context for development skills. |
| `dev_load_shared.py` | Print one `skills/_shared` document (warm `dev-shared` sentinel, else a fresh resolve); `--optional` turns a missing document into a skip warning. A cold resolve outside the develop source repository with no install exits 1. |
| `dev_parse_args.py` | Parse development-skill arguments into shell-safe assignments. |
| `dev_run_dir.py` | Create a timestamped `.developments/` run directory and optional sentinel; `--persist <skill>` also writes the skill's `dev-<skill>-dev-dir` sentinel. |
| `dev_run_repro.py` | Reproduce a bug with the allow-listed pytest runner (`--tb=long`, last 60 lines); only pytest exit 1 is reproduced, other non-zero is `! GATE ERROR`. |
| `dev_run_tests.py` | Run the project's test command from its session sentinel without a shell: `pytest` mode appends literal arguments to an allow-listed pytest runner, `suite` mode also accepts `tox`, `tox -q`, `make test`, `npm test`, `cargo test`, `go test ./...`. |
| `dev_setup_worktree_wrap.py` | Set up team-mode worktree run directories and state. |
| `dev_shared_resolve.py` | Resolve develop's own shared directory portably; `--init` persists the `dev-shared` and a fresh `dev-agent-watch-dir` sentinel for the run. |
| `dev_test_targets.py` | Select the tests a change touches; `--run` runs them in one call; `--skill <skill>` reads the pytest command and run directory from sentinels. |
| `diagnosis_parse.py` | Parse and validate a `--diagnosis` path from arguments. |
| `extract-keep-flag.py` | Parse `--keep "<items>"` and clear a stale compaction contract. |
| `extract_json_field.py` | Recover a JSON object from text and print a selected field. |
| `find-polluter.py` | Binary-search test isolation contamination. |
| `get_plugin_install_path.py` | Resolve the active plugin path from Claude's registry. |
| `heal_git_artifacts.py` | Reclaim stale skill locks and leftover git worktrees; unregistered dirs only with `--include-orphans`, symlinks never followed, `*` prefix rejected. |
| `issue_fetch.py` | Validate an issue argument and fetch it through `gh`. |
| `merge_settings_permissions.py` | Merge the plugin's shipped allow and deny rules into `~/.claude/settings.json` in one atomic write (`/develop:setup`). |
| `parse-skill-flags.py` | Parse boolean and value skill flags into shell assignments; `--keep-state <prefix>` also writes per-session sentinels, so skills read values without `eval`. |
| `plan_hash.py` | Record a `--plan` file's hash and flag edits made during the build. |
| `parse_target_qname.py` | Split a `module::function` suspect out of a skill's arguments. |
| `pytest_gate.py` | Run an allow-listed pytest command with full output. |
| `resolve_review_target.py` | Resolve a review target and its changed Python files. |
| `resolve_shared_path.py` | Resolve the active `codemap-py` install for its shared contracts; the cwd source-tree fallback is used only inside that plugin's own source repository. |
| `review_impact_tier.py` | Read `codemap-py query diff-impact` JSON from stdin and print `FULL` or `LIGHT` with a reason; unknown impact always yields `FULL`. |
| `run_pytest_short.py` | Run an allow-listed pytest command on one or more targets; show final lines. |
| `setup_worktree.py` | Create a team-mode `.temp/develop/` run directory; prints its timestamp and path. |
| `sync_rules.py` | Install namespaced rule symlinks into `~/.claude/rules/`. |
| `verify_blueprint_audit.py` | Verify and prune the auto-allow audit log. |
| `untrusted_wrap.py` | Closing-marker neutraliser (`neutralise_closers`) that `issue_fetch`'s wrapper and `dev_ci_log_fence.py` fence external text with. Byte-identical copy of the cc_foundry canonical. |
| `write_skill_contract.py` | Write the compaction-boundary contract the PreCompact hook appends verbatim. |
| `write_sentinel.py` | Write one session state file (`PATH [VALUE \| -]`): removes whatever sits at `PATH` (link, hard link, FIFO, stale or read-only file), atomically publishes a fresh file with mode 0600 on POSIX, and exits 1 with `! BLOCKED` when the entry cannot be replaced. |

More on some of these helpers:

- `adversarial_loop.py`: Append a round (and, with `--append-metrics`, its advisory cost record), print the progress table, require root cause on a repeated finding and stop at its third occurrence.
- `dev_invocation_input.py`: On POSIX the file is owner-only (mode 0600); native Windows has no mode bits, so the file takes the access rules of the temp dir it is created in.
- `dev_run_tests.py`: Takes `--tail N`; the child exit status is passed through, with exit 64 when no test command ran (unresolved, disallowed or failed-to-launch runner); writes the `dev-tests-verdict` session file (`failed <nonce>` only for a pytest failure with a summary, echoing the gate's `DEV_TESTS_VERDICT_NONCE`), which red gates require beside exit 1.
- `dev_shared_resolve.py`: Without an install, the cwd `plugins/cc_develop` tree is used only inside the develop source repository; elsewhere it exits 1.
- `resolve_review_target.py`: Without a path it diffs the branch's merge base with the default branch against the working tree (`--committed`: to `HEAD`) and names that branch; with nothing ahead or no default branch it is the working-tree diff (`--committed`: `HEAD~1..HEAD`, warned); exits 1 when git cannot compare the two. Exits 1 on a missing path or a target with no Python file.
- `write_sentinel.py`: On native Windows the file inherits the directory ACL. The writer sets no private ACL. Use this CLI for direct shell state writes. Python helpers also persist state separately. For example, `dev_run_dir.py --persist feature` calls `dev_run_dir.write_sentinel`, which uses `write_atomic` to replace the run-directory sentinel; `tests/skills/test_skill_sentinel_writes.py` fails on a redirect into a `TMPDIR`/`CSID` path. Byte-identical copy of the cc_oss canonical.
- `merge_settings_permissions.py` (a byte-identical copy propagated from foundry) merges the plugin's shipped `permissions-allow.json` / `permissions-deny.json` into `~/.claude/settings.json` in one atomic write for `/develop:setup`.
- `write_skill_contract.py --keep-sentinel dev-<skill>-keep-items` reads the user's `--keep` text from the session sentinel and appends it to the contract's `preserve:` line.
- `compaction_boundary.py` (a byte-identical copy propagated from foundry) replaces the inline Boundary-step print and gate lines in the fix and review boundary blocks.

## Auto-allow audit log

What a record holds, the `verify` and `prune` commands and how to read the classifications: [reference](docs/reference.md#auto-allow-audit-log).

Records follow the twelve mandatory fields of ["Agent Audit Trail: A Standard Logging Format for Autonomous AI Systems"](https://datatracker.ietf.org/doc/draft-sharif-agent-audit-trail/), an active individual-submission Internet-Draft that is not endorsed by the IETF and has no standing in its standards process.

Deliberate deviations:

- `outcome` adds `pending`, because a decision that has not executed yet has no outcome in the draft's vocabulary.
- `trust_level` is `plugin`/`unknown` rather than the draft's `L0`–`L4`, because what is observed is which component proposed an allow, not an authentication level.
- `agent_id` is `<plugin>/<hook>` rather than a URI.
- `session_id` is the host's id verbatim rather than a UUID.
- `parent_record_id` and `prev_hash` are always null, because this log is not chained — lineage is derived on read instead.
