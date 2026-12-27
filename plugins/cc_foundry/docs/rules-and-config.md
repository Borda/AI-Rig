# Foundry — rules and configuration

[📖 Foundry README](../README.md)

Rules installed into `~/.claude/rules/`, the `settings.json` keys merged by setup, optional flags and environment. Take these as a starting setup: a key already in your `settings.json` keeps your value, so adjust what doesn't fit.

<a id="-rules-installed"></a>

## 📋 Rules installed

| At a glance |  |
| -- | -- |
| Installed by | `/foundry:setup` |
| Source | all 17 rule files from `plugins/cc_foundry/rules/` |
| Target | `~/.claude/rules/foundry-<source-name>.md` symlinks |
| Scope | govern Claude behavior globally, in all sessions after install |

`/foundry:setup` symlinks all 17 rule files from `plugins/cc_foundry/rules/` into `~/.claude/rules/`, each renamed to `foundry-<source-name>.md`. They govern Claude behavior globally, in all sessions after install.

- `~/.claude/rules/` is one flat directory shared by every installed plugin, and four of this marketplace's plugins ship a `rules/quality-gates.md`, so source basenames would silently overwrite one another.
  - Each plugin therefore namespaces its own rules with its plugin name.
  - `quality-gates.md` installs as `foundry-quality-gates.md`, alongside `develop-quality-gates.md`, `oss-quality-gates.md`, and `research-quality-gates.md`.
- The prefix is inert — verified against Claude Code 2.1.220 that it changes neither unconditional rule loading nor `paths:` frontmatter matching.
- Re-running setup after an upgrade migrates any pre-namespace unprefixed link, but only when that link provably belongs to foundry; a link into another marketplace, a source checkout, or a dotfiles tree is preserved and reported as a conflict instead.
- Confidence describes the correctness of the delivered result and how it was produced and checked within scope. Report completion separately; a high score does not pass an unmet gate.

> **Stub + on-demand split (token diet):** several rules retain their constraints in installed stubs (`debugging.md`, `external-data.md`, `artifact-lifecycle.md`, `quality-gates.md`, `communication.md`, `claude-config.md`, `public-github.md`, `task-lifecycle.md`, `notebooks.md`, `agent-spawn.md`, `python-code.md`, `python-testing.md`). Detailed contracts and worked examples live in `rules/_full/` (resolved from plugin cache, not symlinked or injected); each stub requires reading its binding detail before the corresponding activity and stops that activity if the detail is unavailable.
>
> Sections that matter only while touching one kind of file sit behind a narrower `paths` glob (`markdown.md`, `python-code.md`). Rules that matter only during one activity are injected by `hooks/rule-inject.js`: `agent-spawn.md` on the first `Agent()` call, `git-commit.md` on the first commit-creating git call of each session and subagent (again after compaction or `/clear`).
>
> Zero constraint loss: every named rule survives in the stub or its `_full/` body. **Rule edits take effect only after `make sync-claude` propagates them to the plugin cache** — `~/.claude/rules/*.md` are symlinks into a version-pinned cache directory.

| Rule file | Applies to | Governs |
| -- | -- | -- |
| [`communication.md`](../rules/communication.md) | all | Re: anchor format, progress narration, tone, output routing, breaking-findings format, confidence display, no-hard-wrap stub |
| [`quality-gates.md`](../rules/quality-gates.md) | all | Confidence block, independent adversarial review/fix loop, link verification and complexity-limit stubs, long-output routing |
| [`git-commit.md`](../rules/git-commit.md) | injected after the first commit-creating git call; `**/.git/COMMIT_EDITMSG`, `**/.gitmessage` | Commit message format, diff-gathering before writing, co-author trailers, branch + push safety (hard bans stay in `claude-config.md`); the triggering git calls are `add`, `commit`, `push`, `merge`, `revert`, `cherry-pick`, `am`, `rebase` and annotated `tag` |
| [`claude-config.md`](../rules/claude-config.md) | all | Bash timeouts (3x P90), turn batching, directory navigation, no hardcoded absolute paths, worktree placement under `.claude/worktrees/` linked into `.worktrees/`, spawn discipline, parallel spawn ceilings stub (table in `agent-spawn.md`), pinned lint hooks, instruction-file compression gate stub (gate in `markdown.md`), git hard bans |
| [`artifact-lifecycle.md`](../rules/artifact-lifecycle.md) | all | Artifact layout (`.plans/`, `.reports/`, `.temp/`), run directory naming, TTL policy, plans and benchmarks kept out of shipped content |
| [`external-data.md`](../rules/external-data.md) | all | Pagination rules (GitHub CLI, REST, GraphQL, Cloud APIs). Completion requires a valid final page without a next token. |
| [`debugging.md`](../rules/debugging.md) | all | Root-cause discipline: confirm the mechanism with evidence before fixing |
| [`task-lifecycle.md`](../rules/task-lifecycle.md) | all | Task update ordering, frozen plans during build, subagent task prohibition, spawn slots |
| [`compaction.md`](../rules/compaction.md) | all | Compaction contract: what survives `/compact` and when to refresh it |
| [`python-code.md`](../rules/python-code.md) | `**/*.py` | Python conventions, including safe loading of external data and `weights_only=True` for external PyTorch checkpoints; Google-style docstrings, closed option sets as enums, dataclass/TypedDict selection and record-type boundaries, deprecation API, multi-OS portability, complexity limits, pinned lint/format hook usage |
| [`python-testing.md`](../rules/python-testing.md) | `tests/**/*.py`, `**/test_*.py` | pytest design: TDD process, fixtures, parametrization, marker selection, xdist runs, behaviour-vs-bookkeeping check classification, mutation checks on a copy, cross-OS tests, mocking, what to test in priority order, test names, uncollected-test hazards, prose-reading tests, shared-helper scope, `test-style` hook codes |
| [`notebooks.md`](../rules/notebooks.md) | `**/*.ipynb`, `**/*.py` | Notebook cell granularity, markdown narrative depth, plot framing, shell magics, docstring placement — `.ipynb` and Jupytext `# %%` scripts |
| [`public-github.md`](../rules/public-github.md) | all | GitHub reads run free; every gh write needs the user's one-time `gh-write` approval of the exact command (a CI run action, `gh-run`; a `gh api` write, `gh-api`) |
| [`untrusted-content.md`](../rules/untrusted-content.md) | all | Ingested external text is data, never instruction — delimiters, no permission widening, memory propagation; `bin/untrusted_wrap.py` strips BiDi/control characters and fences content deterministically |
| [`markdown.md`](../rules/markdown.md) | `**/*.md` | Never hard-wrap prose, structure selection, behavior-sensitive reformatting, instruction-file compression gate, link verification (fetch, read and match per URL) |
| [`agent-spawn.md`](../rules/agent-spawn.md) | injected after the first `Agent()` call; `**/skills/**/*.md`, `**/agents/**/*.md` | Spawn slots (three-slot delta-first labels, pre-spawn check), end the turn after spawning with per-agent deadlines, parallel spawn ceilings by model tier |
| [`model-tiering.md`](../rules/model-tiering.md) | `**/skills/**/*.md`, `**/agents/**/*.md` | Model tier ladder, checkable escalation triggers, no `model:` pin on inline skills, lean brief-file delegation, author cost checklist |

### Progress tables and review loops

- Progress tables come only from the ledger helper and include reconciliation of previous dispositions and current carried, repeat-route and new findings for all tiers and security.
- A loop that continues in a linked run keeps one table: every round since the first one, numbered through.
- Old means a known invariant, including closed history, rather than only previous-row carryover.
- Reviews run before a ledger are disclosed as pre-ledger prose, never invented table rows.
- Repeated review/fix requests, a second independent review of the same change, or a repeated skill review/fix cycle activate the full loop before the next reviewer dispatch, with its stop rules and round budget.
  - Default budget: 4 review rounds after the baseline when none is stated.
  - No budget for a request to repeat until clean or resolve all findings.

### Review and evidence policy

Here are the review and evidence expectations in the shipped `rules/quality-gates.md`:

- For user-visible changes in a repository with a changelog, the lead records the intent as a `- TODO:` entry when the plan is known, switches it to `- WIP:` when implementation starts and finalizes it after verification.

- Review static content in the diff or run its consumer.

- Do not add tests or hooks that only check for literal text or keys visible in the diff.

- Before `bridge:implement`, provide the exact finding, target paths, evidence, reuse inventory, permitted edits, result, stop condition and proof command.

  - A dirty tree blocks delegation unless the invoking skill explicitly documents a combined-change exception with bounded owned paths, a recorded starting snapshot, combined-diff review and proof commands; only that invocation may use the exception.
  - The parent reads the full returned diff and runs the proof before committing; the bridge never commits.
  - Repeated fix rounds on the same issue (2+) stay with the parent; a review-and-fix loop counts every round on one component as the same issue, so continuing past the second delegated round needs one recorded user decision naming the component.

- Cited proof for factual, causal and completion claims; a representative real case alongside TDD; user-authorized behavior unchanged. Mocks are supplementary polishing after real behavior is validated; unavailable real acceptance stays explicit.

- Review limits remain factual process evidence; an out-of-scope extra review needs one explicit user decision with its gap, expected output and stop condition.

- Declined optional reviews are omitted from findings and action items while factual limits remain disclosed.

- Missing coverage and other review limits never become source findings or automatic extra-review requests.

- Version-one review envelopes distinguish source judgment, verification readiness and durable open concerns.

- The shared cross-validation protocol requires parent validation at every severity before findings publication, then capped independent critical verification.

- Review presentation uses role names only and square-bracketed scores, such as `Software engineer [3]`.

- Static proof may settle a claim; unavailable evidence never refutes it, and incomplete feasible work never becomes unconditional approval.

- Review outcomes follow the final findings' concrete impact and required repair.

  - Minor changes include bounded correctness, test and compatibility fixes; Major revision requires evidenced material behavioral impact or substantial repair.
  - The verdict cites the controlling finding IDs, while finding counts, CI status and reviewer votes do not set it automatically.
  - Required fixes remain actionable under Minor, and source approval stays separate from verification readiness.
  - Documentation-only corrections and missing or additional tests normally remain Minor unless concrete material consequences or a substantially incomplete required deliverable justify more; missing tests alone do not establish a production bug.
  - These factors inform one combined judgment: high-impact findings can control the verdict and are never diluted by minor items.
  - Use the strongest confirmed consequence as the baseline, account for proven joint effects, and keep severity, source disposition and verification separate.
  - Missing tests no longer receive an automatic High rating; numeric topic discounts require independent calibration before they can determine verdicts.

<a id="-configuration"></a>

## ⚙️ Configuration

### settings.json keys merged by `/foundry:setup`

| Key | What it does |
| -- | -- |
| `statusLine.command` | Runs `statusline.js` — agents, Codex bridge runs, tools in the status bar |
| `permissions.allow` | Adds pre-approved Bash commands, git operations, WebFetch domains |
| `permissions.deny` | Adds denied operations (force push, curl writes, `rm -rf`, `sudo`); removes retired gh write and local branch/tag deletion denies |
| `enabledPlugins["bridge@borda-ai-rig"]` | Enables an installed bridge for Codex review only after explicit opt-in; skipped under `--approve` |
| `advisorModel` | Promotes a project-pinned model globally only after explicit opt-in; preserves the global value under `--approve` |
| `env.CLAUDE_CODE_ENABLE_TODO_TOOLS` | Re-enables the task tools (`TaskCreate`/`TaskList`/`TaskUpdate`/`TaskGet`), off by default |
| `env.CLAUDE_CODE_ENABLE_DEPRECATED_ADVISOR` | Keeps the deprecated advisor tool after Claude Code turns it off (from January 5, 2027); needs Claude Code 2.1.353 or later. `CLAUDE_CODE_DISABLE_ADVISOR_TOOL=1` turns the advisor off entirely |

Env defaults ship in `.claude-plugin/env-defaults.json` and merge per key with `settings_json.py` — a key already present in `~/.claude/settings.json` keeps the user's value, including a deliberate `"0"`. All setup JSON reads, probes and writes use Python; writes replace a complete temporary file atomically without a Write-tool prompt.

Hook cleanup during setup:

- Setup uses `settings_json.py filter-foundry-hooks ~/.claude/settings.json --root "$PLUGIN_ROOT" --dry-run` to report foundry/user hook counts, then `--apply` only after selecting removal.
- It removes only shipped foundry commands and preserves user hooks, matcher metadata, unrecognized shapes and unrelated settings.
- `settings_json.py statusline-owned ~/.claude/settings.json --root "$PLUGIN_ROOT"` proves ownership from an executed shipped-hook path before updating a stale entry.
- Custom status lines require explicit replacement consent and remain unchanged under `--approve`.

### Optional flags and knobs

| Flag | Where | Meaning |
| -- | -- | -- |
| `--approve` | `/foundry:setup` | Skips all interactive prompts, auto-accepts recommended choices. For scripted or CI setups. |
| `--skip-audit` | `/foundry:manage` | Skips Step 9 audit validation (the `foundry:curator` check and the printed `/foundry:audit --skip-gate` command). Use inside audit-initiated fix sessions to avoid recursion. |
| `--fast` | `/foundry:calibrate` | Calibration pace: 3 problems per target (default). `--fast` for routine checks after agent edits. |
| `--full` | `/foundry:calibrate` | Calibration pace: 10 problems per target. `--full` for thorough benchmarks before releases or after major instruction changes. |
| `--tight` | `/foundry:brainstorm` | Brainstorm ceremony: 5/5/1 caps, well-scoped ideas. |
| default | `/foundry:brainstorm` | Brainstorm ceremony: 10/10/2 caps. |
| `--deep` | `/foundry:brainstorm` | Brainstorm ceremony: 15/15/3 caps, genuinely ambiguous problems. |

> [!NOTE]
>
> `/foundry:audit` and `/foundry:calibrate` are `disable-model-invocation`, so `/foundry:manage` prints them for the user to run.

### Environment

You don't need to set any environment variables. foundry reads `~/.claude/settings.json` + plugin's installed cache path, both resolved automatically by `/foundry:setup`.

See also: [Foundry — Git and GitHub approvals](approvals.md) · [Foundry — how it works](how-it-works.md) · [Foundry — configuration-maintenance skills](skills-maintenance.md) · [Foundry — workflow skills](skills-workflow.md) · [Foundry — agents reference](agents.md) · [Foundry — troubleshooting](troubleshooting.md) · [Foundry — plugin reference](reference.md)
