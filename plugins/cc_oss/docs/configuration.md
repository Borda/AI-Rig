# OSS — setup and configuration

[📖 OSS README](../README.md)

Reference for `/oss:setup`, the settings and permissions the plugin merges, flags, and the bin helpers. You can skim it once and come back only when something needs changing.

| At a glance |  |
| -- | -- |
| Covers | `/oss:setup`, merged settings and permissions, flags, bin helper inventory |
| Related | [troubleshooting](troubleshooting.md) · [/oss:resolve](resolve.md) |

## Skills reference

______________________________________________________________________

<a id="oss-setup"></a>

### /oss:setup

| Item | Detail |
| -- | -- |
| Purpose | Deliver this plugin's `rules/*.md` into Claude's user-level rule namespace; maintenance command, not part of any OSS workflow |
| Use when | After installing oss on a new machine, or after upgrading it |
| Invocation | `/oss:setup` (interactive) or `/oss:setup --approve` (non-interactive) |

> [!TIP]
>
> `make sync-claude` runs it automatically for every installed managed plugin that ships a setup skill, so a normal sync needs no manual step.

**Invocation**:

```text
/oss:setup            # interactive — asks before replacing anything it does not own
/oss:setup --approve  # non-interactive — used by make sync-claude
```

- Each rule installs as a symlink at `~/.claude/rules/oss-<source-name>.md`. The `oss-` prefix keeps the flat rule namespace collision-free.
- Before installing any link, setup checks every source rule: at most 1 MiB, valid UTF-8, no ASCII control characters except tabs and line endings, a `#` Markdown heading, and closed frontmatter when present.
  - Invalid content returns a coded `RULE_*` error with exit 1; no rule is installed or pruned.
  - This structural check does not authenticate arbitrary prose.
- Only one quality-gates variant is installed, at `oss-quality-gates.md`:
  - When a foundry-owned `foundry-quality-gates.md` carrying the loop trigger and Codex quota stop is already delivered it links `rules/quality-gates-delta.md` (review-loop scope and output-routing only, shared obligations read from foundry's copy).
  - Otherwise it links the complete `rules/quality-gates.md`, so a standalone install loses no rule.
- The form is chosen on each run: after foundry's rules are first delivered, upgraded, removed or downgraded, re-run `/oss:setup` so the link switches form.
- Only links this plugin provably owns are replaced or removed. A real file, a link into another marketplace, a source checkout, or a dotfiles tree is reported as a conflict and left alone unless you approve replacing it.

> [!WARNING]
>
> **Uninstall leaves rule links behind.** Claude Code runs no cleanup hook on uninstall, so `~/.claude/rules/oss-*.md` survives both `claude plugin uninstall` and `make clear-all`. Delete those symlinks by hand — once the plugin cache version is gone they dangle.

______________________________________________________________________

<a id="-configuration"></a>

## ⚙️ Configuration

`oss` needs no required configuration, because it reads your project structure automatically. The table below says where each setting lives if you do want to change one.

| Topic | Where |
| -- | -- |
| PR-code execution safety | `bin/untrusted_code_guard.py` |
| Permissions | `.claude-plugin/permissions-allow.json`, `.claude-plugin/permissions-deny.json` |
| Hooks | `hooks/hooks.json` |
| Cache | `.cache/gh/` |

**Blueprint and sentinel classifiers:**

- They treat command-table names inside fixed ordinary quoted search operands as inert data.
- Command substitutions, variable writes and existing arithmetic-expression refusals remain checked.
- JavaScript classifiers also reject executing Git configuration and environment overrides consistently with the Python manifest generator.
- The sentinel module retains its narrower command whitelist.
- Blueprint matching preserves whitespace and literal hashes inside quoted values, including multiline values.
- A change in that data follows normal permission checks.

> [!WARNING]
>
> **PR-code execution safety:** running a contributor's tests, hooks or an issue author's snippet is execution of untrusted code. `/oss:review`, `/oss:resolve` and the `/oss:analyse` reproduction step run it through `bin/untrusted_code_guard.py`:

- **Scan and show evidence:** the guard lists the files a test run loads on its own, scans what the contribution changed (credential reads, secret environment, exfiltration endpoints, dynamic execution, persistence, destructive commands, agent-instruction edits, hidden Unicode, files no rule can read) and reports dependency provenance.
  - The user sees the evidence and risk level (`none`, `borderline`, `high`, `likely-malicious`).
  - A `pip install` hint inside a Python message or docstring is data, not a finding.
  - Review skips the question after a clean scan of the exact PR head and then binds that exact head, so the guard refuses a run once the tree has moved or gained files; the record notes the run as automatic.
  - Resolve also requires a clean review record for that head.
  - The scan is a static heuristic.
- **Same-repo PRs skip the gate (resolve and review):** when the PR's head branch lives in the repository itself (`isCrossRepository` false, not a fork), `/oss:resolve` and `/oss:review` neither scan nor ask, and run tests directly in the checkout.
  - A fork PR, or an unknown value, keeps the full gate.
  - A `/oss:resolve` run with no PR (a report or comment run) runs its tests directly too, but only when the checked-out branch tracks `origin` through a branch ref; a branch with no upstream (for example one fetched by hand from a pull ref), a fork branch left checked out by an earlier run, a detached HEAD or an unreadable answer keeps the gate.
- **Trust model:** files the base ref already contains, and packages the base ref declares and the official index supplies, are trusted by name. Added packages, direct URL/VCS/path references, index overrides, lookalike names and changed lockfiles or `setup.py` are reported.
- **Contained run:** the command runs in a disposable copy of the working tree with an environment allowlist and a temporary home.
  - Where the host can start one (`sandbox-exec` on macOS, `bwrap` on Linux) the sandbox denies the network, confines writes to the copy and hides the real home except the interpreter and tools.
  - **Run without sandbox** is offered beside the sandbox and *Do not run* on every question in `/oss:review`, `/oss:resolve` and the `/oss:analyse` reproduction step (after a clean scan of the exact head, review applies it without asking, limited to that exact head; resolve then only skips its question and keeps the sandbox).
    - It keeps the disposable copy and the cleared environment but drops containment, and is recorded as `--tier env-only --decision unsandboxed`.
    - Without containment, code that was chosen to run, by the user or by a clean scan, can also rewrite this run's local state files (the clause and the same-repo answer), so the choice is only as safe as the PR.
  - The Linux tier is covered by argument-construction tests only; it has not been run on a Linux host by this plugin's tests.
- **Limits:**
  - The command's output returns to the agent, so a secret the code can read can still leave through it.
  - macOS system services other than the keychain daemons stay reachable.
  - A suite that opens a loopback socket (`pytest-rerunfailures`) fails inside the sandbox unless `-p no:xdist` is added or the parent re-asks with `--allow-loopback` (macOS only).

**Model and cost:**

- `analyse`, `review`, `resolve` and `release` carry no `model:` pin and run on the session model.
- A pin on an inline skill swaps the model for one turn and back, which rewrites the whole cached prompt prefix twice — measured at about $1.4 to $1.5 per `/oss:resolve` run in an Opus session.
- Start these sessions on Sonnet for the cheap path; an Opus session now saves about $0.4 per resolve run and keeps Opus quality.
- Measure a skill with `/foundry:audit --efficiency`.

**GitHub authentication:** skills use the `gh` CLI. Run `gh auth login` once if not already.

**Permission manifests:** `.claude-plugin/permissions-allow.json` lists the tool calls the skills expect to be pre-approved; `.claude-plugin/permissions-deny.json` lists operations that stay denied no matter how broad the allow list becomes.

- Deny covers destructive shell and git commands (`rm -rf`, `sudo`, `ssh`, `chmod 777`, force-push, `claude --dangerously-skip-permissions`) and the `curl` write verbs the broad `Bash(curl:*)` allowance would otherwise reach. Deny entries are prefix matches, so they stop the documented command forms rather than every possible flag ordering.
- `/oss:setup` (Step 5) merges both files into `~/.claude/settings.json` additively and idempotently.
  - It also removes allow entries earlier oss versions shipped (listed in `.claude-plugin/permissions-allow-retired.json`, applied through `--drop-allow-file`):
    - `Bash(gh api repos/*:*)`, `Bash(gh api search/*)`, `Bash(uv pip install:*)`;
    - the broad `Bash(claude:*)`, `Bash(find:*)`, `Bash(node:*)`, `Bash(sed:*)`, `Bash(eval:*)` and `Bash(xargs:*)`;
    - the broad `Bash(git remote:*)`, which also matched `git remote set-url` and `add`; the read forms `git remote`, `-v`, `get-url` and `show` replace it;
    - the former PR-number `sed -nE` grant whose regex `*` read as wildcards (`bin/extract_review_pr.py` replaces it).
  - Retirement matches exact rule text, so an identical user-authored entry is removed too.
  - Every other existing allow and deny entry is preserved.
- No shipped allow entry matches `uv pip install`, `uv run --with`, `pip install` or `pip download`, so the review's dependency overlay downloads each reach their own permission prompt.

**Git/GitHub permissions**

- oss ships no git/gh guard; the guard ships only in `foundry` (requires `foundry` plugin).
- The OSS allow list ships no `gh api` entry (`Bash(gh api repos/*)`, `Bash(gh api graphql:*)` and `Bash(gh api search/*)` also matched writes, `--hostname <host>` or `-F key=@file`) and omits `Bash(git branch:*)` and `Bash(git tag:*)`, so a fresh standalone install leaves every `gh api` call and local branch/tag deletion to normal permission handling. With foundry installed, its gh read lane frees plain `gh api` reads (requires `foundry` plugin).
- `/oss:setup` removes an existing `Bash(gh api search/*)` entry. It preserves existing `Bash(git branch:*)` and `Bash(git tag:*)` entries because foundry also ships them, and leaves a `Bash(gh api repos/*)` or `Bash(gh api graphql:*)` entry for `/foundry:setup` to remove.
- Without foundry, remove those entries from your settings to restore normal prompts for these operations.
- Stale gh deny entries from older versions are scrubbed only by `/foundry:setup` (requires `foundry` plugin).

**Codemap behaviour:**

- Structural queries need the `codemap-py` plugin; an unavailable CLI or local contract falls back to plain file reads. Codemap index-gate guidance ships inside oss itself.
- Missing or stale index preparation follows the active provider contract automatically by default; explicit `LAZY_CODEMAP` (confirm-first) and `SCAN_NO_AUTOBUILD=1` (frozen index) preferences stay controlling.
- Review and resolve reuse a prior fresh, matching structural answer instead of re-querying. Source and test-quality review is still always performed.
- `--no-codemap` disables structural lookup but keeps heuristic test plans and required verification.

**Optional plugin integrations** are detected automatically at runtime. Install any from [Install](../README.md#oss-install) — skills use them next invocation, no config changes.

**Rules** ship in [`rules/`](../rules) and are linked into `~/.claude/rules/` by `/oss:setup`:

| Rule | Purpose |
| -- | -- |
| [`quality-gates.md`](../rules/quality-gates.md) | Complete quality gates (evidence, confidence, review loop, output routing); installed standalone |
| [`quality-gates-delta.md`](../rules/quality-gates-delta.md) | Review-loop scope and output routing only; installed when foundry's quality gates are present |
| [`_full/adversarial-loop.md`](../rules/_full/adversarial-loop.md) | Detailed review → fix loop procedure the quality gates require |

**Changelog intent for user-visible changes** (repository with a changelog):

1. The lead records the intent as a `- TODO:` entry when the plan is known.
2. It switches the entry to `- WIP:` when implementation starts.
3. It finalizes the entry after verification.

Review static content in the diff or run its consumer. Do not add tests or hooks that only check for literal text or keys visible in the diff.

**Progress tables and the review loop:**

- Progress tables come only from the ledger helper.
  - They include reconciliation of previous dispositions and current carried, repeat-route and new findings for all tiers and security.
  - A loop that continues in a linked run keeps one table: every round since the first one, numbered through.
  - Old means a known invariant, including closed history, rather than only previous-row carryover.
- Reviews run before a ledger are disclosed as pre-ledger prose, never invented table rows.
- Repeated review/fix requests, a second independent review of the same change, or a repeated skill review/fix cycle activate the full loop before the next reviewer dispatch, with its stop rules and round budget.
  - The default is 4 review rounds after the baseline when none is stated, none for a request to repeat until clean or resolve all findings.
- After each round, findings of `medium` or above still open for a third round, counted across linked runs, are grouped by shared cause and their history goes to the advisor tool or Codex (requires `bridge` plugin), which weighs a redesign against more patches; the user decides. When the repeats of earlier findings exceed 15% of the findings that were open in the last earlier round of the same scope, the three components with the heaviest repeats go there at once and are not patched before that decision. A redesign has to remove logic; when a later round names the component again, only removal or a documented limit is left. The loop ends when a full review of changed code no longer improves the score enough: when it rises or stays, or falls by less than half twice in a row, counted over all linked runs. Another full review is refused then; you choose between removing the failing part, going back, or accepting the rest as limits, and one last check follows. Each batch of fixes is checked by a fresh reviewer on its own first.

**Hooks** register automatically from `hooks/hooks.json` when the plugin is enabled — no `settings.json` edits needed.

**Helper blocks and `PLUGIN_ROOT`:**

- Executable helper blocks resolve and export `PLUGIN_ROOT` before calling `python "$PLUGIN_ROOT/bin/<script>.py"`.
- Loaders render the plain bootstrap token in modes and templates to the validated owning-plugin path.
- The blueprint hook checks the bound source template and exact rendered command; altered commands still use normal permission checks, and deny rules remain effective.

> [!NOTE]
>
> Run these examples from a host-substituted or loader-rendered copy; an ordinary shell does not supply the bootstrap token.

- Each hook runs `node` from PATH, then `/opt/homebrew/bin/node` or `/usr/local/bin/node`; when none exists, the hooks skip without blocking and one `SessionStart` check reports once per session that they are inactive.
- The plugin's `bin/python` (native Windows `bin/python.cmd`) probes for a Python 3.10+ runtime before executing a workload; an eligible system `python` takes precedence, and a missing runtime produces a clear diagnostic.

| Hook | Event | Purpose |
| -- | -- | -- |
| [`agent-router.js`](../hooks/agent-router.js) | `PreToolUse` (`Agent`) | Reroutes `Agent()` calls when the requested agent is not installed: exact → semantic match → `general-purpose` |
| [`allow-dispatch.js`](../hooks/allow-dispatch.js) | `PreToolUse` (`Bash`) | Sole Bash auto-allow hook; asks the two decision modules below and emits the first allow, with an audit record |
| [`blueprint-allow.js`](../hooks/blueprint-allow.js) | decision module of `allow-dispatch.js` | Allows verbatim bash blocks shipped in this plugin's skills (exact match against its blueprint manifest) |
| [`sentinel-read-allow.js`](../hooks/sentinel-read-allow.js) | decision module of `allow-dispatch.js` | Allows pre-canned sentinel-read and `$(date +FMT)` idioms in read-only commands, so no "Contains expansion" prompt |
| [`audit-close.js`](../hooks/audit-close.js) | `PostToolUse`, `PostToolUseFailure`, session start/end | Records Bash completions in the auto-allow audit log |
| [`audit-log.js`](../hooks/lib/audit-log.js) | shared module | Append-only record writer behind the audit hooks; `RIG_AUDIT=0` disables writing |
| [`write-guard.js`](../hooks/write-guard.js) | `PreToolUse` (`Edit`, `Write`, `NotebookEdit`) | Confirms writes to untracked protected files (`CLAUDE.md`/`AGENTS.md`, `.claude/settings*.json`, `.pre-commit-config.yaml`, `pyproject.toml`) |
| [`stale-plugin-check.js`](../hooks/stale-plugin-check.js) | `SessionStart` | Warns when the session runs a replaced oss version and asks whether to restart or continue |
| [`enforce-review-header.js`](../hooks/enforce-review-header.js) | `PreToolUse`/`PostToolUse` (`AskUserQuestion`), `Stop` | Holds the review follow-up until the report exists and its header table is shown |
| [`enforce-analyse-header.js`](../hooks/enforce-analyse-header.js) | `PreToolUse`/`PostToolUse` (`AskUserQuestion`), `Stop` | Stop only for `/oss:analyse`: its final reply must carry the matching header table |
| [`enforce-resolve-table.js`](../hooks/enforce-resolve-table.js) | `PreToolUse` (`AskUserQuestion`) | Blocks the resolve bulk picker until it lists every pending item (or top items plus counts and table path) |
| [`report-header-table.js`](../hooks/report-header-table.js) | shared module | Matches workflow questions and report headers for the two header gates |

**Cache location:** `.cache/gh/` at project root. Cached responses: 30-day TTL. Force a fresh fetch by deleting the relevant cache file or the whole `.cache/gh/` directory.

**Artifact directories** created by `oss` skills (all gitignored):

| Directory | Created by | Contents |
| -- | -- | -- |
| `.reports/analyse/` | `/oss:analyse` | Thread, vitality, ecosystem reports |
| `.temp/review/` | `/oss:review` | Per-agent handover files (intermediate, per-run) |
| `.reports/resolve/` | `/oss:resolve` | Resolve run outputs |
| `.temp/` | All skills | Long-form output files |
| `.cache/gh/` | `/oss:analyse` | GitHub API response cache |
| `releases/<version>/` | `/oss:release prepare` | Release artefacts |

**Auto-allow audit log.** `allow-dispatch.js` and `audit-close.js` append one JSON line each per Bash call to `~/.claude/logs/audit/` (one file per session, plus `_no-session.jsonl` for calls without a session id).

- A record names the deciding plugin and hook, the effective decision and its lane, and both decision modules' verdicts.
- Command text is never written — only a digest.
- With several plugins installed each writes its own rows, so one call yields one row per plugin.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" verify
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" prune --older-than 30 --dry-run
```

- `verify` exits 1 only when a record's own hash fails; torn framing from concurrent appends and every classification are warnings.
- `record_hash` detects a record changed after writing; it is not tamper-evidence. A call that ran never establishes that a human approved it.
- `prune` is the only component that deletes log files, is never run by a hook, and nothing schedules it.
- `RIG_AUDIT=0` disables audit writing without changing any permission decision.

Records follow the twelve mandatory fields of ["Agent Audit Trail: A Standard Logging Format for Autonomous AI Systems"](https://datatracker.ietf.org/doc/draft-sharif-agent-audit-trail/), an active individual-submission Internet-Draft that is not endorsed by the IETF and has no standing in its standards process.

Deliberate deviations:

- `outcome` adds `pending`.
- `trust_level` is `plugin`/`unknown`.
- `agent_id` is `<plugin>/<hook>`.
- `session_id` is the host's id verbatim.
- `parent_record_id` and `prev_hash` are always null because the log is not chained.

______________________________________________________________________

<a id="bin-helper-inventory"></a>

## 🧰 Bin helper inventory

The plugin ships deterministic helpers in `bin/`. They are installed workflow support, not additional slash-command skills: the skills own orchestration, the helpers handle bounded parsing, evidence collection, path resolution, scoring, and artifact preparation. Only the groups matter at user level:

| Group | What the helpers cover | Examples |
| -- | -- | -- |
| Analysis and vitality | GitHub data fetching, vitality assembly/scoring, thread-type and PR-scope classification, codemap detection and batching | `fetch_gh_data_group1.py`, `assemble_vitality_scores.py`, `classify_pr_scope.py` |
| Review and resolve | PR intel fetch, finding ids, action-item merge, commits, fork/remote handling, test planning, grouped-commit replay, end-of-run remote and leftover checks, report stub, worktree cleanup, git state, inline-comment reviews | `fetch_pr_intel.py`, `build_review_payload.py`, `merge_action_items.py`, `resolve_test_plan.py`, `git_state_snapshot.py`, `resolve_group_replay.py`, `resolve_remote_state.py`, `resolve_leftovers.py`, `resolve_report_stub.py` |
| Release and install | Range/contributor extraction, release directory and marker handling, audit evidence, unreleased-leftover doc scan, rule-link install, permission merge | `release_append_publish.py`, `run_audit_checks.py`, `scan_unreleased_leftovers.py`, `sync_rules.py` |
| Loop and session support | Review → fix loop ledgers, append-only ledgers, compaction contracts, agent deadline checks, auto-allow audit verification | `adversarial_loop.py`, `append_ledger.py`, `agent_watch.py`, `verify_blueprint_audit.py` |
| Untrusted code | Contributor-code scan, approval binding and the contained runner for PR tests and issue snippets | `untrusted_code_guard.py` |
| Untrusted text | Strips BiDi, zero-width and control characters from the saved thread report; one-line sanitising and deterministic fence wrapping for external text | `untrusted_wrap.py` |

See also: [OSS — /oss:analyse](analyse.md) · [OSS — /oss:review](review.md) · [OSS — /oss:resolve](resolve.md) · [OSS — /oss:release](release.md) · [OSS — agents reference](agents.md) · [OSS — troubleshooting](troubleshooting.md)
