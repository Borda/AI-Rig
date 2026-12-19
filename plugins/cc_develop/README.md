# 🛠️ develop — Claude Code Plugin

Six development workflows — `plan`, `feature`, `fix`, `refactor`, `debug`, and `review` — help Claude Code understand a Python change before it edits production code. `/develop:setup` is the separate post-install command that delivers this plugin's rule symlinks.

The gates narrow the failure surface — they do not replace developer judgment on whether a generated change is correct or production-safe.

[Changelog](CHANGELOG.md) records version-by-version changes, including the plugin's earlier directory history.

Contributing or want internals? See [DEVELOPMENT.md](DEVELOPMENT.md).

> Works standalone — `foundry` is not required. Without it, agent dispatches fall back to `general-purpose` with role descriptions; with it, the same workflows can route to named specialists such as `foundry:sw-engineer` and `foundry:qa-specialist`.

______________________________________________________________________

<details markdown="1">
<summary><strong>📋 Contents</strong></summary>

- [What is develop?](#-what-is-develop)
- [Why develop?](#-why-develop)
- [Install](#-install)
- [Quick start](#-quick-start)
- [Skills reference](#-skills-reference)
  - [`/develop:plan`](#develop-plan)
  - [`/develop:feature`](#develop-feature)
  - [`/develop:fix`](#develop-fix)
  - [`/develop:refactor`](#develop-refactor)
  - [`/develop:debug`](#develop-debug)
  - [`/develop:review`](#develop-review)
  - [`/develop:setup`](#develop-setup)
- [Workflow overview](#-workflow-overview)
- [Configuration](#-configuration)
- [Bin helper inventory](#bin-helper-inventory)
- [Troubleshooting](#-troubleshooting)
- [Contributing / feedback](#-contributing--feedback)

</details>

______________________________________________________________________

<a id="-what-is-develop"></a>

## 🤔 What is develop?

`develop` is a Claude Code plugin for validate-first Python development: scope work, pin a feature contract, reproduce a bug, preserve behavior during refactoring, investigate failures, and review local Python changes with explicit evidence and handoff artifacts.

Refactor safety gates accept LF and CRLF characterization markers; explicit targeted-test file paths accept native Windows separators. Review report sentinels use native Windows spelling under Git Bash so report hooks can find the active directory.

Each workflow has gates that pause when the contract, reproduction, evidence, or safety net is missing.

> Current boundaries: code-changing and review workflows target Python projects with pytest-style tooling; `/develop:plan` can analyze a broader task, but downstream implementation still assumes pytest. Dependency migrations, data migrations, codebase onboarding, and Python-free changes remain outside this plugin's current scope; use the project's native workflow or another tool. Broader language support could be added later, but is not promised here.

### How work is organised

- Small implementation uses a concise plan, brief parent self-challenge (not independent), acceptance within existing authority, useful bounded execution ownership or indivisible parent execution, and consolidation with independent result challenge and relevant verification.
- Medium/large work retains independent plan challenge before acceptance.
- When foundry is absent, a separately spawned `general-purpose` reviewer with the challenger role prompt supplies independent coverage and is labelled as the fallback in the final report; a parent self-challenge never supplies that coverage.
- Approval prompts only for actual missing authority or protected decisions; reuse accepted parent plans and establish core acceptance before optional expansion.
- Validate a coherent bounded outcome or split it into smaller outcomes, then complete the active branch depth-first using a compact task map and context limited to the active piece, dependencies, and interfaces.
- Complete required leaf challenge and verification before dependent work; dependency-ready siblings with agreed stable interfaces and disjoint owners may proceed.
- Unknown causes or design choices first become bounded investigation or decision prerequisites; parent consolidation retains required gates.
- This replaces broadly open workstreams and far-ahead detail to reduce context, coordination, and rework; that benefit is expected, not measured.

### Review and challenge loops

Progress tables come only from the ledger helper and include reconciliation of previous dispositions and current carried, repeat-route and new findings for all tiers and security. Old means a known invariant, including closed history, rather than only previous-row carryover. Reviews run before a ledger are disclosed as pre-ledger prose, never invented table rows. Repeated review/fix requests, a second independent review of the same change, or a repeated skill review/fix cycle activate the full loop before the next reviewer dispatch, with its stop rules and round budget (a default of 4 review rounds after the baseline when none is stated, none for a request to repeat until clean or resolve all findings).

- Review loops fix feasible authorized findings, investigate repeated signatures, and continue whenever the weighted score decreases; structural labels alone do not stop remediation.
- Completion prompts ask only for a missing decision or authorization, regardless of report length, and already-authorized next steps continue. Concrete gates for fresh scope, paid execution, sensitive or destructive actions, and remote changes remain in force.
- Each round challenges and collects findings, reports the cumulative old/new table, resolves feasible authorized findings, escalates unfixable `security`/`critical`/`high` findings, then repeats until clean, plateau/non-convergence or an eligible early stop (only low and nit findings open; outcome `converged-no-medium`, never clean), subject to authority, evidence, recurrence, stricter caller budgets and the default 4-round budget (not applied to an until-clean or resolve-all request).
- The table is `Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score`; open and fixed-pending-verification signatures split into old and new, while verified-fixed and rejected findings stay excluded. Security and critical have separate columns; score weights remain `20/10/6/4/2/1`. Before any completed round, no progress table is printed.
- The cumulative table is shown once after each newly validated challenge, before fixes or another review. Pending reviews and unrelated status updates do not repeat it; final handoffs retain their canonical Results table.
- Each open finding needs a recorded fix, escalation, or justified deferral; chat table timing has no machine-readable delivery receipt.
- When a round's challenger reports its Codex cross-check out of credits (`codex_blocked: quota`), later rounds run the challenger without Codex and never switch to a `bridge:review` route. No further security-filter review runs: it is reported blocked with the quota cause and the options (wait for the provider reset, or decide), never as a pass.
- A 1,500-output-token reviewer target is hard only when the runtime supports it; findings are never dropped to meet it.
- Before the baseline review of a diff the parent or its resolver wrote, the author records an attestation (invariant, sibling routes, consumer, failing-before/passing-after check) and fixes the gaps it exposes; the reviewer never sees it and it never counts toward scoring.
- Each round's cost lands in an advisory `loop-metrics.jsonl`.
- Adversarial workflow reviews include unchanged downstream consumers and the next ordinary user action, checking whether local success actually establishes the promised outcome and recording untested handoffs.

### Reports and Codemap context

- Code review reports include the full reviewed commit SHA and distinguish source judgment from verification readiness; local path reviews identify the base commit even with `--worktree`, since existing worktrees and absolute targets may contain uncommitted changes.
- Feature, review, fix, refactor, diagnosis, and plan report examples use short descriptive fields. Writing requirements are separate notes; completed reports replace fields with observed values and omit the notes.
- Optional Codemap context and index-gate guidance ship with develop, so loading them does not depend on another plugin's private shared directory. The host-provided active installation takes precedence over other cached versions. Structural queries still require the `codemap-py` plugin; an unavailable CLI or local contract retains the file-read fallback.
- Codemap review batches retain each child's success, freshness and scope metadata; failures are not empty answers. Package initializer changes stay in the affected-module scan.
- CI log extraction uses `dev_ci_log_fence.py` to label the full saved log and bounded preview as untrusted evidence, with complete fresh-token fences; log text never becomes workflow instructions.
- Batch recovery keeps a fixed failed-test list with `dev_test_targets.py --check-record <record> --expect-exit 1 --save-failures <list>` and reruns that list through `--tests-from <list>`. The green check validates a completed nonempty run with `--check-record <record> --expect-exit 0`, so new edits cannot silently change the tests used to attribute a batch failure.
- Invocation arguments in all six development workflows are staged as data before parsing, keeping quotes, newlines and shell metacharacters literal. Shared plan extraction loads the same input within its own Bash call.
- Codemap reuse requires the same project/index/query, including flags; review-to-resolve cache stamps include the canonical index path. Static test links and mocks are not measured coverage, and source/test-quality reads remain available.

______________________________________________________________________

<a id="-why-develop"></a>

## 🎯 Why develop?

Without it, AI-assisted development tends to:

- Implement before API contract pinned — discover wrong design after implementation
- Fix bugs by guessing root cause — patches pass tests, don't fix actual problem
- Refactor without safety net — break behavior silently
- Apply multi-file changes blind to affected downstream callers

These workflows address common maintenance failures with concrete gates:

- **feature**: failing demo test first — cannot write test = feature underspecified
- **fix**: reproduce bug with failing regression test first — cannot reproduce = cannot verify fix
- **refactor**: audit test coverage, lock characterization tests before moving one line
- **debug**: gather all evidence, state one confirmed hypothesis before any fix
- **plan**: scope complexity and blast radius; challenge the plan's feasibility before committing unless waived
- **review**: local Python review across architecture, tests, performance, docs, lint, security, and API design.
  - Groups the relevant dimensions into spawn units (performance+architecture and docs+lint each share one agent) and runs the top three units by default, or all selected units with `--full`; no GitHub PR is required.
  - The sw-engineer reviewer first asks whether the change is behavior the project is meant to have, judged against README/docs, public API, tests, CHANGELOG and ADRs at the pre-change ref rather than the plan or description. The report summary opens with `Intended behavior: yes/partly/no/undetermined`; contradictions, undeclared or unimplemented behavior changes and out-of-scope behavior are `intent:` findings.
  - FEATURE/MIXED changes also get an isolated blind-solve pass outside the cap when a matching `.plans/active/*.md` exists: one agent sketches its own blueprint from that plan without seeing the diff, and the consolidated report lists where that blueprint diverges from the change (`### Design Divergence`), marking divergences that may be explained by context the agent lacked as questions rather than findings.
  - Before its follow-up gate the skill refreshes its compaction contract and prints a `/compact` hint, so a long wait at the gate can be spent compacted and resumed from the report file.

When Codemap is enabled, `fix` selects a route before retrieval: a fully localized file-and-symbol edit can use the explicit zero-query path, while unresolved callers, dependencies, blast radius, imports, or source scope receive only the matching compact query.

______________________________________________________________________

<a id="-install"></a>

## 📦 Install

**Prerequisites**: Claude Code installed (`claude --version`) and Python 3.10+ with a project test runner for code-changing/review workflows. The plugin itself is installed from the `borda-ai-rig` marketplace; project dependencies remain your responsibility.

**Install develop**

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install develop@borda-ai-rig
```

Then run `/develop:setup` once to link this plugin's rules into `~/.claude/rules/`. Re-run it after every upgrade. A repository checkout may also run `make sync-claude`, but that is not required for a marketplace install.

### Optional integrations

```bash
claude plugin install foundry@borda-ai-rig   # named specialist agents
claude plugin install oss@borda-ai-rig        # optional GitHub PR review (/oss:review <PR#>)
claude plugin install research@borda-ai-rig
```

`foundry` gives `develop` access to named specialist agents such as `foundry:sw-engineer`, `foundry:qa-specialist`, `foundry:linting-expert`, and `foundry:doc-scribe`. Without it, dispatches fall back to `general-purpose` with role descriptions. The `develop` plugin ships its own quality-stack and shared workflow files; `foundry` is not required for those files to load.

### Verify installation

```bash
claude plugin list | grep -F 'develop@borda-ai-rig'
```

Expect enabled entry like `develop@borda-ai-rig` in output.

______________________________________________________________________

<a id="-quick-start"></a>

## ⚡ Quick start

Fastest value: scope next task before starting.

```text
/develop:plan "extract data loading into a dedicated DataLoader class"
```

`plan` reads the codebase, classifies the task, identifies affected files and estimates complexity. For feature, fix and refactor work it writes a structured plan to `.plans/active/` and challenges its feasibility unless `--no-challenge` is passed. A separate feasibility review runs only on explicit request. Unknown root cause routes to `/develop:debug` first without an implementation plan.

```text
Plan -> .plans/active/plan-extract-data-loading-dataloader-<ts>.md

Classification : refactor
Complexity     : medium
Affected files : 4 files across 2 modules
Key risks      : Public API changes in dataset.py — 3 callers
Agent review   : plan challenge completed; separate feasibility review not requested

-> /develop:refactor <target> "extract data loading into a dedicated DataLoader class" --plan .plans/active/plan-extract-data-loading-dataloader-<ts>.md when ready
```

______________________________________________________________________

<a id="-skills-reference"></a>

## 🔧 Skills reference

All skills invoked with `develop:` prefix.

______________________________________________________________________

<a id="develop-plan"></a>

### `/develop:plan`

**Purpose**: Scope task before committing. Produces structured plan: classification, complexity estimate, affected files, risks, suggested approach. No code written.

**When to use**: before non-trivial feature/fix/refactor; blast radius or complexity unclear; want agent-validated feasibility first.

**Invocation**:

```text
/develop:plan "<goal>"
```

**Flags**:

| Flag              | Description                                         |
| ----------------- | --------------------------------------------------- |
| `--no-challenge`  | Skip challenger adversarial gate                    |
| `--codemap`       | Require Codemap and an index; stop when unavailable |
| `--no-codemap`    | Disable Codemap even if available                   |
| `--max-depth <N>` | Accepted for compatibility; no effect               |

**What happens**:

1. Spawns `foundry:sw-engineer` to classify task (feature / fix / refactor / debug), map affected files, estimate complexity (small / medium / large), list risks. With codemap: effort sizing structural, not file-count-based — reverse-dependency counts per affected module set blast tier (≥5 rdeps HIGH, 1–4 MODERATE, 0 LOW), affected modules with at least 20 internal imports (`internal_dep_count`, the field `coupled` ranks by) surface as risks; the filter runs over the whole ranking, so a lower-ranked affected module is never cut off. HIGH module or 3+ affected modules push complexity to `large`.
2. Unknown root cause: recommend `/develop:debug <goal>` and stop without writing or challenging an implementation plan. Debug hands off to fix; no automatic plan/debug loop or depth counter runs.
3. Otherwise write a structured plan to `.plans/active/plan-<slug>-<ts>.md`. The UTC timestamp uses `%Y-%m-%dT%H-%M-%SZ`; append `-2`, `-3`, etc. if that path exists. Skip separate feasibility review by default; run it only on explicit request. Save the brief before capturing the revision for challenge.
4. Challenge the plan once for design, feasibility and testability unless `--no-challenge` is passed; resolve feasible authorized findings and escalate unresolved blockers or protected decisions. Record its status and challenged-text SHA-256 in `Challenge:`; downstream skills reuse the challenge only when its status is passed and its digest still matches.
5. Print the brief summary and the appropriate downstream handoff; any final plan edits invalidate reuse of the earlier challenge digest.

**Output to terminal**:

```markdown
Plan -> .plans/active/plan-<slug>-<ts>.md

Classification : feature | fix | refactor
Complexity     : small | medium | large
Affected files : N files across M modules
Key risks      : <one-liner>
Agent review   : challenge and optional feasibility review status, including skipped or unavailable coverage

-> /develop:feature|fix "<goal>" --plan <PLAN_FILE> when ready
-> /develop:refactor <target> "<goal>" --plan <PLAN_FILE> when ready
```

**Passing plan to downstream skills**: `feature`, `fix` and `refactor` accept `--plan <path>`.

- The skill reads classification, affected files, risks and suggested approach, and incorporates the plan challenge and any explicitly requested feasibility review.
- The plan's hash is recorded when it is read (`.plans/` is gitignored, so edits leave no diff); these skills re-check it before the Final Report and lead with `! BLOCKED — plan changed during build` when it differs. Detection only, nothing is reverted.
- Simple and staged plans carry a `Verification` column and `— verify:` on each suggested step.
- A direct debug recommendation has no implementation plan; `/develop:debug` hands off to `/develop:fix --diagnosis <path>`.

```text
/develop:plan "add streaming response support"
/develop:feature "add streaming response support" --plan .plans/active/plan-add-streaming-response-support-<ts>.md
```

**What plan does NOT do**: write code or tests. Analysis-only.

______________________________________________________________________

<a id="develop-feature"></a>

### `/develop:feature`

**Execution architecture** — same diagram: see `/develop:fix`.

**Purpose**: TDD-first feature development. Crystallises API as failing demo test, drives implementation to pass, closes quality gaps via one independent challenge + docs update.

**When to use**: adding new behavior.

**Not for**: bug fixes — use `/develop:fix`; non-Python projects or non-Python changes within Python projects — use the project's language-native toolchain.

**Invocation**:

```text
/develop:feature "<goal>"
/develop:feature "<goal>" --plan <path>                     # skip cold analysis, use existing plan
/develop:feature 123 --repo owner/upstream-repo         # implement issue from upstream repo (fork workflow)
/develop:feature "<goal>" --team                            # parallel agents for complex/cross-module features
```

**Flags**:

| Flag                  | Description                                                                                                                                                                                                                             |
| --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--issue <N>`         | Fetch issue `<N>` as the feature request; numeric positional arguments are also recognized as issue references                                                                                                                          |
| `--repo <owner/repo>` | Route issue fetch to upstream repo. Use when working in fork and issue on original repo (e.g. `--repo owner/my-project`).                                                                                                               |
| `--plan <path>`       | Read classification, scope, approach from existing plan file                                                                                                                                                                            |
| `--team`              | Spawn parallel `foundry:sw-engineer` + `foundry:qa-specialist` + `foundry:doc-scribe` teammates. Use when feature spans 3+ modules, changes public API, or touches auth/payment/data scope                                              |
| `--worktree`          | Run the whole skill in an isolated git worktree (`.claude/worktrees/`) on a new branch — you review + merge (never auto-merged). Codemap index is per-worktree, so parallel runs never race one index. Composes with `--team`.          |
| `--no-batch`          | Default on, opt out with this flag. TDD loop groups non-overlapping tests/edits into fewer runs instead of one run per piece of functionality; bisects per-edit on batch failure to preserve attribution. Scoped to Step 3's loop only. |
| `--no-codemap`        | Disable codemap even if available                                                                                                                                                                                                       |
| `--codemap`           | Require Codemap and an index; stop when unavailable                                                                                                                                                                                     |
| `--accept-no-plan`    | Skip inline plan generation for medium/large scope (trust own scoping)                                                                                                                                                                  |
| `--no-challenge`      | Skip challenger adversarial gate                                                                                                                                                                                                        |
| `--challenge`         | Accepted for compatibility; no effect, since the challenger runs at every size unless `--no-challenge`                                                                                                                                  |
| `--keep "<items>"`    | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill                                                                                                                               |

**Workflow**:

1. **Scope analysis** (`foundry:sw-engineer`): existing patterns, required reuse inventory (project code, standard library, declared dependencies), affected files, compatibility concerns. GitHub issue number given → fetches full issue + comments (upstream if `--repo`).
2. **Source verification** (conditional): feature calls external library API → detects installed version from `pyproject.toml`, fetches official docs via WebFetch, cites relevant passage in code comments.
3. **Demo use-case**: crystallises API contract as inline doctest (simple functions) or example script (complex features with setup). Demo must fail against current code before proceeding. Gate enforced via exit code — not output text.
4. **TDD implementation loop** (`foundry:sw-engineer`): tests pass in non-overlapping groups by default (`--no-batch` for one run per piece of functionality), full-directory baseline on the first cycle only; every later cycle and the review run only the tests each change touches (`dev_test_targets.py`).
5. **Review and close gaps**: 5-axis quality scan (correctness, readability, architecture, security, performance) → fix feasible gaps.
6. **Documentation** (`foundry:doc-scribe`): updates docstrings and README content when the implementation changes a public API; a separate changelog step is used only when the project has a changelog convention.
7. **Quality stack**: available ruff/mypy checks → full test suite (parallel via pytest-xdist when available, probed against the detected runner) — rerun in full after any later fix, max 3 gate iterations → optional Codemap blast-radius check → one bounded independent implementation challenge; iterative review only when explicitly requested.

> **! BREAKING (report format)** — the quality stack folds `--doctest-modules` into the main suite run when a clean-collection check passes; `Doctests:` in the Final Report is now `pass` / `fail` / `not-merged` (was a plain pass/fail line). Flaky-test retry now re-runs only the specific failing node-ids (was a blind whole-directory re-run); a failure reproducing only under parallel execution is reported as a likely test-isolation bug, not marked flaky.

**Realistic example**:

```text
/develop:plan "add CSV export to the results API"
/develop:feature "add CSV export to the results API" --plan .plans/active/plan-add-csv-export-results-api-<ts>.md
```

**Team mode coordination**: two serialized waves.

- Wave 1: `foundry:sw-engineer` implements the feature and must show the demo test failing before implementation; if it already passes, the run stops before Wave 2.
- Wave 2: `foundry:qa-specialist` (edge-case and regression tests) and `foundry:doc-scribe` (docs) run in parallel against the actual implementation from Wave 1, so neither tests guessed APIs nor documents placeholder structure.

______________________________________________________________________

<a id="develop-fix"></a>

### `/develop:fix`

**Execution architecture** — animated diagram of fans, joins and gates, shared with `/develop:feature` and `/develop:refactor`.

![/develop:fix, /develop:feature and /develop:refactor execution architecture: solo spine, team branches and gates (animated)](assets/images/change-arch.svg)

**Purpose**: Reproduce-first bug resolution. Captures bug in failing regression test before any fix. Before writing fix code it checks project code, the standard library and declared dependencies for existing functionality, and records the result in the report.

**When to use**: fixing known bug with traceback, failing test, or GitHub issue.

**Not for**: CI-only failures — use `/develop:debug --ci-run <run-id>` first; production incidents without CI run or traceback — use `/foundry:investigate` (requires `foundry` plugin); performance optimization — use `foundry:perf-optimizer` (requires `foundry` plugin); `.claude/` config issues — use `/foundry:audit` (requires `foundry` plugin).

**Invocation**:

```text
/develop:fix "<symptom description>"
/develop:fix 88                                     # GitHub issue number — fetches full issue + comments
/develop:fix 88 --repo owner/upstream-repo          # issue on upstream repo (fork workflow)
/develop:fix "<symptom>" --plan <path>              # use existing plan
/develop:fix "<symptom>" --diagnosis <path>         # skip root cause analysis; use debug output
/develop:fix "<symptom>" --team                     # parallel root-cause investigation
```

**Flags**:

| Flag                  | Description                                                                                                                                                                                                                                                                |
| --------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--repo <owner/repo>` | Route issue fetch to upstream repo. Use when working in fork and issue on original repo (e.g. `--repo owner/my-project`).                                                                                                                                                  |
| `--plan <path>`       | Read scope and approach from existing plan file                                                                                                                                                                                                                            |
| `--diagnosis <path>`  | Read confirmed root cause and reproduction fields from `/develop:debug`; skip only Step 1's root-cause analysis, retaining its premise, scope, planning and challenge gates. Reuse an existing reproduction test after confirming its failure.                             |
| `--team`              | Spawn 2-3 `foundry:sw-engineer` teammates, each investigating distinct root-cause hypothesis independently (read-only: they share your working tree, so no tracked-file edits or `git stash`/`checkout`/`reset`/`restore`; probes run in a temp copy or the run directory) |
| `--worktree`          | Run the whole skill in an isolated git worktree (`.claude/worktrees/`) on a new branch — you review + merge (never auto-merged). Codemap index is per-worktree, so parallel runs never race one index. Composes with `--team`.                                             |
| `--no-challenge`      | Skip challenger adversarial gate entirely                                                                                                                                                                                                                                  |
| `--challenge`         | Accepted for compatibility; no effect, since the challenger runs at every size unless `--no-challenge`                                                                                                                                                                     |
| `--keep "<items>"`    | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill                                                                                                                                                                  |

**Workflow**:

1. **Understand the problem** (`foundry:sw-engineer`): reads full traceback, searches failing code path, traces call graph, identifies root cause, state mutation, blast radius. Argument = positive integer → fetches GitHub issue (upstream if `--repo`).
2. **Reproduce the bug** (`foundry:qa-specialist`): reuses an existing reproduction test or writes one failing on unfixed code. Gate: only pytest exit 1 counts as reproduced; collection, usage and runner failures stop for correction.
3. **Apply the fix** (`foundry:sw-engineer`): minimal change — only what makes regression test pass. Then runs only the tests the change touches (`dev_test_targets.py`: Codemap test-impact, or name/import heuristics without Codemap).
4. **Review and close gaps**: quality scan → fix feasible gaps and run targeted tests. Adjacent bugs documented as observations, handled in separate session — never fixed same pass.
5. **Quality stack**: available ruff/mypy checks → full test suite (parallel via pytest-xdist when available) — the final gate after the loop, rerun in full after any later fix, max 3 gate iterations; a green full suite is the last test evidence → optional Codemap blast-radius check → one bounded independent implementation challenge; iterative review only when explicitly requested.

**Realistic example**:

```text
/develop:fix "KeyError in transform pipeline when input has null values"
/develop:fix 124   # fix GitHub issue #124
```

**Using debug output**:

```text
/develop:debug "intermittent timeout on /api/predict under load"
# After debug session writes .plans/active/debug_intermittent-timeout.md:
/develop:fix "intermittent timeout on /api/predict under load" --diagnosis .plans/active/debug_intermittent-timeout.md
```

**Scope gate**: root cause spans 3+ modules → asked narrow scope or proceed — prevents large unfocused fixes.

______________________________________________________________________

<a id="develop-refactor"></a>

### `/develop:refactor`

**Execution architecture** — same diagram: see `/develop:fix`.

**Purpose**: Test-first refactoring. Audits test coverage, adds characterization tests for gaps, restructures code with safety net catching any behavior change. Before writing a new helper it checks project code, the standard library and declared dependencies, replacing hand-rolled code with an existing equivalent where found.

**When to use**: restructuring existing code — extracting classes, simplifying logic, cleaning API, removing dead code — without changing observed behavior.

**Not for**: bug fixes — use `/develop:fix`; new features — use `/develop:feature`.

**Invocation**:

```text
/develop:refactor "<target file or directory>" "<goal>"
/develop:refactor "<target file or directory>" "<goal>" --plan <path>
/develop:refactor "<target file or directory>" "<goal>" --team  # characterization tests first, then source refactoring
```

**Flags**:

| Flag               | Description                                                                                                                                                                                                                    |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--plan <path>`    | Read scope and approach from existing plan file                                                                                                                                                                                |
| `--team`           | Run `foundry:qa-specialist` characterization first, then `foundry:sw-engineer` refactoring against that green baseline. Use when target is a directory or spans multiple modules.                                              |
| `--worktree`       | Run the whole skill in an isolated git worktree (`.claude/worktrees/`) on a new branch — you review + merge (never auto-merged). Codemap index is per-worktree, so parallel runs never race one index. Composes with `--team`. |
| `--no-batch`       | Default on, opt out with this flag. Step 4 groups non-overlapping focused changes into fewer test runs instead of one run per change; bisects per-edit on batch failure to preserve attribution.                               |
| `--no-codemap`     | Disable codemap even if available                                                                                                                                                                                              |
| `--codemap`        | Require Codemap and an index; stop when unavailable                                                                                                                                                                            |
| `--accept-no-plan` | Skip inline plan generation for medium/large scope                                                                                                                                                                             |
| `--no-challenge`   | Skip challenger adversarial gate                                                                                                                                                                                               |
| `--challenge`      | Accepted for compatibility; no effect, since the challenger runs at every size unless `--no-challenge`                                                                                                                         |
| `--keep "<items>"` | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill                                                                                                                      |

**Workflow**:

1. **Scope and understand** (`foundry:sw-engineer`): reads target code, maps public API surface, identifies complexity hotspots + coupling; asks whether coupled pieces should change together, flags hidden, needless and surplus links, and lists special cases (one-value branches, swallowed exceptions, retries) as characterization targets — never removed in a refactor. Each finding gets one class (a branch that is both surplus and a special case counts as a special case) and is saved to `scope-findings.md` in the run directory, with an explicit line when nothing was found; every later step checks that file and stops if it is missing or malformed, so the findings survive context compaction and the final report's change table cites which of them each change resolves. Codemap for blast-radius when available. Scope gate: target spans 3+ modules, 5+ files, or any public-API rename → asks narrow or proceed.
2. **Audit test coverage**: classifies each public function covered / partially covered / uncovered. No `pytest-cov` installed → falls back to "all uncovered" conservatively.
3. **Add characterization tests** (`foundry:qa-specialist`): every uncovered/partial public API, and every special case found in step 1 even inside covered APIs, gets tests asserting *current* behavior (not desired); each special case is mapped to at least one named test. Gate: characterization tests pass on unmodified code and every special case has a mapped test that actually passed, read per test from pytest's JUnit report (a skipped, xfailed, xpassed or erroring test — including an xfail marker added while the test runs — or a mapped test that reported nothing does not count); the check runs even after a red characterization run, so the question shows which special cases are unpinned, or the user explicitly accepts the documented gap. A run that gives no verdict (runner fault, pytest usage error, rootdir mismatch) or an invalid map is reported as an error to fix, never as a failing test, and offers no acceptance. Before source edits, run a nonempty selection for the scoped Python files and new characterization tests; exclude only the explicitly accepted red or empty characterization file and the individual accepted special-case tests. The remaining baseline must be green in solo and team mode; coverage output is insufficient.
4. **Refactor with safety net**: special cases from step 1 are never edited by any later step — refactor edits, review fixes, challenger fixes, Codex delegation, final-gate fixes or team teammates — they go to Follow-up for `/develop:fix`. The rule is written into every brief the skill controls; fixers spawned by the shared quality stack cannot carry it, so there the pinned characterization tests and the full suite are the backstop. Accepting a characterization gap at step 3 records exactly the unpinned special cases the step 3 check last printed — it re-runs no test — tied to the current findings and test map; if either file changes afterwards the acceptance no longer applies. Before the first edit the skill requires a step 3 result for the current findings and map that is either fully pinned or fully accepted, so a map edited after step 3 sends you back to step 3. The pre-edit baseline and the team post-refactor gate leave out exactly the failing tests of accepted cases and still run every other pinned test. Focused changes run in non-overlapping groups by default (`--no-batch` for one focused change per cycle), with only the tests each change touches after each (`dev_test_targets.py`: Codemap test-impact, or name/import heuristics without Codemap) — never the full suite inside the loop. Safety break: max 5 change-test cycles per inner session (edits, not cycles, unless `--no-batch` is set); max 10 total across all outer review cycles.
5. **Review and close gaps**: behavior preservation, goal achievement, no new smells, no unintended API surface changes; rerun targeted tests after fixes.
6. **Quality stack**: available ruff/mypy checks → full test suite (parallel via pytest-xdist when available) — the final gate after the loop (the repository's own test command when the quality stack is unavailable), rerun in full after any later fix, max 3 gate iterations; a green full suite is the last test evidence → optional Codemap blast-radius check → one bounded independent implementation challenge; iterative review only when explicitly requested.

**Refactoring categories skill handles**:

- Logic simplification: replace complex conditionals, flatten nesting, extract helpers
- API cleanup: rename for clarity, consolidate parameters, add type annotations
- Structural: extract classes/modules, reduce coupling, apply design patterns
- Performance: replace loops with vectorized ops, reduce allocations, batch I/O
- Dead code removal: unused imports, unreachable branches, unexported public methods

**Realistic example**:

```text
/develop:plan "extract data loading into a dedicated DataLoader class"
/develop:refactor <target> "extract data loading into a dedicated DataLoader class" --plan .plans/active/plan-extract-data-loading-dataloader-<ts>.md
```

**Checkpoint**: creates `.developments/<timestamp>/checkpoint.md` after each step as run evidence. A new invocation starts fresh; it does not resume from an untagged checkpoint.

______________________________________________________________________

<a id="develop-debug"></a>

### `/develop:debug`

**Purpose**: Investigation-first debugging. Gathers all signals, traces failure path, forms single confirmed root-cause hypothesis, writes diagnosis file, hands off to `/develop:fix`.

**When to use**: symptom without confirmed root cause; bug mysterious enough to warrant structured investigation before fixing.

**Not for**: production incidents without CI run ID or traceback — use `/foundry:investigate` (requires `foundry` plugin); `.claude/` config issues — use `/foundry:audit` (requires `foundry` plugin). CI-only failures ARE supported — pass `--ci-run <run-id or URL>`.

**Invocation**:

```text
/develop:debug "<symptom description>"
/develop:debug 88                                   # GitHub issue number
/develop:debug 88 --repo owner/upstream-repo        # issue on upstream repo (fork workflow)
/develop:debug "<symptom>" --team                   # parallel hypothesis investigation
```

**Flags**:

| Flag                   | Description                                                                                                                                                                                                                                                                                                                                                 |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--issue <N>`          | Force issue mode — fetch GitHub issue `<N>` instead of inferring mode from a bare numeric argument. Value form only; `--issue=123` is not supported by design (mode-detect matches the bare token).                                                                                                                                                         |
| `--repo <owner/repo>`  | Route issue fetch to upstream repo. Use when working in fork and issue on original repo (e.g. `--repo owner/my-project`).                                                                                                                                                                                                                                   |
| `--team`               | Spawn 2-3 `foundry:sw-engineer` teammates, each investigating distinct root-cause hypothesis independently (read-only: they share your working tree, so no tracked-file edits or `git stash`/`checkout`/`reset`/`restore`; probes run in a temp copy or the run directory). Use when root cause unclear after initial analysis, or failure spans 3+ modules |
| `--worktree`           | Run the investigation in an isolated git worktree (base: HEAD) so reproduction attempts never touch main sources. Diagnosis file is written to the **main tree** so `/develop:fix` can read it.                                                                                                                                                             |
| `--ci-run <id-or-url>` | Fetch CI failure logs via `gh run view <id> --log-failed` instead of running pytest locally. Accepts bare run ID or any GitHub Actions URL (`/actions/runs/<id>` or `/actions/runs/<id>/jobs/<job>`). Use for CI-only failures, no local repro.                                                                                                             |
| `--codemap`            | Require Codemap and an index; stop when unavailable                                                                                                                                                                                                                                                                                                         |
| `--no-codemap`         | Disable codemap even if available                                                                                                                                                                                                                                                                                                                           |
| `--no-challenge`       | Skip challenger adversarial gate entirely                                                                                                                                                                                                                                                                                                                   |
| `--challenge`          | Accepted for compatibility; no effect, since the challenger runs at every size unless `--no-challenge`                                                                                                                                                                                                                                                      |
| `--keep "<items>"`     | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill                                                                                                                                                                                                                                                   |

**Workflow**:

1. **Understand the symptom** (`foundry:sw-engineer`): reads full tracebacks, recent git changes near failing code, traces call path entry point → failure site. GitHub issue number → fetches full issue + comments (upstream if `--repo`).
2. **Pattern analysis**: finds 2-3 similar working code paths, compares exhaustively against broken path — input, environment, call order, conditional branches, None/empty guards. Appends hypothesis events to the session-scoped temp ledger with `append_ledger.py --run-root "${TMPDIR:-/tmp}"` to authorize its location explicitly.
3. **Hypothesis and gate**: states root cause explicitly with supporting + contradicting evidence and confidence (high / medium / low). Presents hypothesis, waits for confirmation before proceeding. Low confidence → targeted probe (minimal script, added assertion) for missing signal. Codemap enabled → one-time `test-impact` query on confirmed suspect module/function.
4. **Hand off to fix**: writes diagnosis file to `.plans/active/debug_<slug>.md`, adding `-2`, `-3`, etc. when the name exists, and emits `-> /develop:fix --diagnosis <path>`.
   - The `## Reproduction` section carries the exact test node/path, runner exit, issue ref, repository override and issue/symptom mode so fix can reuse an existing reproduction test.
   - The diagnosis pre-answers root-cause analysis; fix still verifies the regression gate.
   - `## Test Impact (codemap-py)` carries raw results and the index timestamp: fix reuses them only for a module-level target with changes confined to that module and a matching fresh index; other scopes query again.

**Debug is investigation-only** — no code changes. Fix happens in separate auditable session with own regression test gate.

Debug prints its hypothesis-ledger and staging paths, preserves the evidence report across compaction, and keeps the chosen diagnosis path when Step 4 resumes. A missing staged record or evidence report stops the handoff for recovery.

**Realistic example**:

```text
/develop:debug "intermittent timeout on /api/predict under load"
# -> /develop:fix --diagnosis .plans/active/debug_intermittent-timeout-api-predict.md
```

**Team mode**: teammates independently investigate competing hypotheses, lead facilitates cross-challenge, synthesises consensus before handing off to fix.

______________________________________________________________________

<a id="develop-review"></a>

### `/develop:review`

Reviews assess material improvement claims against revision-bound tests or measurements, distinguish supplied evidence from independent reproduction, and treat unresolved shared-hardware noise as inconclusive rather than proof of a gain or regression.

**Execution architecture** — animated diagram of fans, joins and gates.

![/develop:review execution architecture: fans, joins and gates (animated)](assets/images/review-arch.svg)

**Purpose**: Review local Python files or your branch's changes across architecture, tests, performance, docs, static analysis, security, and API design. No GitHub PR is required.

- The classifier selects relevant dimensions, which fold into spawn units (performance+architecture share one agent, docs+lint share another; each merged unit still writes one findings file per dimension); the default fan-out is capped at three units, and `--full` runs every selected unit.
- Test gaps default to `[low]`; `[medium]` requires a changed public entry point (or a reviewed one for file/directory targets) with zero tests exercising it, and never exceeds `[medium]`.
- Root-cause merges preserve each candidate’s validated severity and section; resolve uses the group’s highest severity and required-work routing when the `oss` plugin is available.

**When to use**: reviewing own changes before committing; structured feedback on local files; closing quality gaps before PR.

**Not for**: GitHub PR review — use `/oss:review <PR#>` (requires `oss` plugin); implementation work — use `/develop:feature` or `/develop:fix`.

**PR numbers**: a bare PR number (`/develop:review 42` or `#42`, with or without flags beside it) is detected after flag parsing. With `oss` installed, the skill offers to run `/oss:review 42` instead; without it, it asks for a local path to review. A file or directory named like a number (`42.py`, or an existing `42`) is reviewed as a path.

**Severity checklist**: review agents and the consolidator apply the severity anchors, consolidation rules and suppressions in `skills/review/templates/review-checklist.md`, shipped with `develop`; no other plugin is needed for them.

**Scope**: Python source only. Non-Python files (YAML, Dockerfile, JSON, shell scripts) flagged in report header as "not reviewed" but presence noted — dependency/config changes can silently break reviewed Python code.

**Report header and ratings**:

- The saved header retains `develop-review` and includes `Title` so the report-delivery hook accepts the shipped template.
- Review output preserves its aggregate prose summary, verdict, confidence and detailed findings.
- Each reviewer's compact handoff includes its scoped source rating, rationale, readiness reason and inspected coverage, so consolidation retains the basis for the judgment.
- The header table adds `Reviewers: Software engineer [3], QA specialist [2], Documentation reviewer [1].` Each rating appears in square brackets after the role name (`Software engineer [3]`). Its legend appears immediately below: 1 = Approve · 2 = Minor changes · 3 = Major revision · 4 = Insufficient, but a good initiative · 5 = Block.
- Ratings describe actual reviewers' scoped judgments, never an averaged verdict. Reviewer names and finding authors show roles only, without execution-origin labels; skipped roles are omitted.
- The findings overview adds an `Author` column retaining all contributors to deduplicated findings.
- Missing coverage and unavailable checks stay factual review limits; a review beyond the invoked scope needs one explicit user decision, and a declined optional pass is not an action item.

**Invocation**:

```text
/develop:review                          # review every branch commit since the default branch, plus uncommitted changes
/develop:review src/mypackage/module.py  # review a specific file
/develop:review src/mypackage/           # review all Python files in a directory
```

**Flags**:

| Flag               | Description                                                                                                                                                                                                                                                                                                                     |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `--no-challenge`   | Skip challenger adversarial gate                                                                                                                                                                                                                                                                                                |
| `--challenge`      | Accepted for compatibility; no effect, since the challenger runs at every diff size unless `--no-challenge` is passed                                                                                                                                                                                                           |
| `--codemap`        | Require Codemap and an index; stop when unavailable                                                                                                                                                                                                                                                                             |
| `--no-codemap`     | Disable codemap even if available                                                                                                                                                                                                                                                                                               |
| `--worktree`       | Run the review in an isolated git worktree (base: HEAD) so no agent can mutate main sources. Report is written to the **main tree**; reviews the committed part of the branch only: uncommitted changes are not visible, and with nothing ahead of the default branch, or no default branch, it takes the last commit (warned). |
| `--full`           | Run every spawn unit selected by classification instead of the default top-three-unit cap                                                                                                                                                                                                                                       |
| `--keep "<items>"` | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill                                                                                                                                                                                                                       |

**Stops and warnings from target resolution**:

| Output                                                                 | When                                                         | Effect                                                  |
| ---------------------------------------------------------------------- | ------------------------------------------------------------ | ------------------------------------------------------- |
| `! Cannot review the branch: <reason>`                                 | no path given and git cannot compare with the default branch | stops                                                   |
| `! Cannot list the branch diff`                                        | `git diff` failed or timed out and no path was given         | stops                                                   |
| `! Review target not found: <path>`                                    | the path does not exist                                      | stops                                                   |
| `! Diff contains non-Python files only.`                               | nothing Python in scope                                      | stops                                                   |
| `! Cannot stage review scope: <error>`                                 | the scope file cannot be written                             | stops                                                   |
| `⚠ no default branch found`                                            | nothing names a default branch                               | reviews uncommitted changes (`--worktree`: last commit) |
| `⚠ nothing ahead of <branch>`                                          | `--worktree` and no commits ahead                            | reviews the last commit                                 |
| `⚠ upstream has no readable default (git remote set-head upstream -a)` | an `upstream` remote exists but another ref was compared     | continues, names that ref                               |
| `⚠ dependency changes detected`                                        | dependency files changed                                     | continues; not reviewed                                 |
| `⚠ container config changes detected`                                  | container files changed                                      | continues; not reviewed                                 |
| `⚠ diff contains only test files (tests/)`                             | only tests changed                                           | continues                                               |

**Workflow**:

1. **Identify scope**: collects Python files from the path, or from every branch commit since the default branch (`upstream` before `origin`, each remote's `HEAD` then `init.defaultBranch`/`main`/`master`; unpushed commits on a local default branch count) plus uncommitted changes, and names the branch compared with. Nothing ahead or no default branch (warned): the working-tree diff. Stops when git cannot compare with the default branch. Classifies diff FIX / REFACTOR / FEATURE / CHORE / MIXED.
   - Run-record commands use the normal Bash permission flow.
   - Review depth follows the code path, not the diff size: with Codemap, every changed function's transitive callers set an `Impact:` tier.
   - `FULL` means the change reaches a public function outside tests and leaf modules (visualization, plotting, examples, docs). `LIGHT` means it stays off that path. A stale or mismatched index, a failed query or malformed change or caller data yields `FULL` with the cause shown under `Impact:`. `conftest.py`, `docs/conf.py`, setup/release/build entrypoints and `scripts/` always receive `FULL`.
   - A FIX skips `foundry:perf-optimizer` + `foundry:solution-architect` only at `LIGHT`; CHORE skips `foundry:qa-specialist`, `foundry:perf-optimizer`, `foundry:solution-architect`.
   - `foundry:challenger` runs at every diff size, and the review never collapses to the orchestrator alone.
2. **Codex co-review** (if `bridge@borda-ai-rig` is installed and enabled): synchronous foreground adversarial review with `--timeout-seconds 230` seeds pre-flagged issues for specialist agents. Bridge may write its own scratch task file; the parent saves the returned findings in `codex.md`.
   - A co-review that fails because the peer is out of credits (incident fault `quota-exhausted`) is saved as `codex-blocked:quota`, and the challenger then skips its own Codex cross-check.
   - When the challenger's own Codex cross-check meets the same fault, it is saved the same way, so a Step 4 challenger verifier skips Codex too.
   - An oversized Git diff can be partitioned within the admitted scope. Explicit files and directories use one call. The report lists omitted paths and groups, takes the lowest score only when all expected groups in a multi-wave run qualify, and names the cause and gaps for unscored replies. Review keeps the original bridge replies and lineup across resume. Unrecoverable evidence is named with its closing check under incomplete Readiness.
3. **Selected parallel agents** (file-based handoff — each writes handover files to `$RUN_DIR`, created before pre-flight under the active development run or `.developments/review/<timestamp>/` for standalone reviews; the default cap is three spawn units, `--full` removes that cap; merged units write one findings file per dimension):
   - Agent 1's intended-behavior review is reserved within that cap for every target. Plan claims match exact paths in **Affected files**, rather than stems or free-text mentions; ambiguous matches supply no plan claim.
   - `foundry:sw-engineer`: architecture, SOLID, type safety, error handling, Python anti-patterns, security for touched auth/input/data paths
   - `foundry:qa-specialist`: test coverage gaps, missing edge cases, ML non-determinism, seed pinning, boundary conditions
   - `foundry:perf-optimizer`: algorithmic complexity, loops that should be NumPy/torch ops, unnecessary I/O, ML DataLoader config (skipped for FIX diffs)
   - `foundry:doc-scribe`: public APIs without docstrings, Google-style section gaps, CHANGELOG entries, deprecated stdlib usage
   - `foundry:linting-expert`: ruff violations, mypy errors, type annotation gaps on public API, suppressed violations
   - `foundry:solution-architect`: API design quality, coupling, backward compatibility (only for public API boundary changes, including a removed, renamed or moved export; skipped for REFACTOR and FIX unless the change touches the exported surface)
4. **Cross-validate** critical + blocking findings using same agent type that raised each finding.
5. **Consolidate** (`foundry:sw-engineer`): reads all findings, deduplicates, ranks by impact, writes full report to `.reports/develop-review/<timestamp>/review-report.md`. Signal-to-noise gate: small modules not padded with low-severity findings.
6. **Codex-eligible findings** (optional): mechanical tasks — docstrings, missing tests for concrete scenarios, consistent renames — are listed under Recommended Next Steps as Codex candidates. The review names them and never edits code itself; implementation stays with the fix workflow or the user.

**Validation**: `/develop:review` validates every candidate against allowed source evidence before publication and retains capped independent critical verification.

- Version-one `review-validation.json` separates five source judgments, nullable completed assessments, missing reviewer coverage and verification readiness; unresolved concerns retain owner/next check/closure.
- Verdict rules:
  - Minor changes include bounded, low-impact correctness, test and compatibility fixes with localized repair and verification.
  - Major revision requires evidenced material behavioral impact or substantial repair, even if a serious defect needs only a small patch.
  - A confirmed break of the released public API (public or documented subclass API; private names are exempt) with no warning alias or migration path is blocking and rates Major revision at any repair size.
  - The verdict cites final finding IDs, impact and repair scope; finding counts, CI status and reviewer votes do not set it automatically.
  - Required fixes remain actionable under Minor, and no unresolved required source change normally means source approval with readiness reported separately.
  - Documentation-only corrections and missing or additional tests normally remain Minor unless concrete material consequences or a substantially incomplete required deliverable justify more; missing tests alone do not establish a production bug.
  - These factors inform one combined judgment: high-impact findings can control the verdict and are never diluted by minor items.
  - Use the strongest confirmed consequence as the baseline, account for proven joint effects, and keep severity, source disposition and verification separate.
  - Missing tests no longer receive an automatic High rating; numeric topic discounts require independent calibration before they can determine verdicts.
- Review agents cannot edit source, run fixers, install dependencies or execute reviewed code, examples or tests. Installed static analyzers and dependency audits may run within existing authorization with caches and temporary files confined to the run directory. The CI field reports actual parent-supplied CI evidence, otherwise `N/A (no CI evidence supplied)`; static checks and any authorized parent validation are identified separately. Actual runtime authorization/capability boundaries are recorded, and feasible unfinished parent checks mean incomplete.

**Report structure**:

```text
Critical (must fix)
Architecture & Quality
Test Coverage Gaps
Performance Concerns
Documentation Gaps
Static Analysis
API Design
Codex Co-Review
Recommended Next Steps
Review Confidence (per-agent scores)
```

**Realistic example**:

```text
git add src/mypackage/trainer.py tests/test_trainer.py
/develop:review src/mypackage/trainer.py
```

**Follow-up from review findings**:

- Blocking bugs or regressions → `/develop:fix`
- Structural or quality issues → `/develop:refactor`
- Security findings → `/develop:fix`; run `pip-audit` if dependency files changed
- Mechanical issues (docstrings, missing tests) → when `bridge@borda-ai-rig` is available, construct an `implement` brief that states the exact finding, target paths, current evidence, permitted edits, required result, stop condition, and verification command.
- GitHub PR review for contributor → `/oss:review <PR#>` (requires `oss` plugin) instead

______________________________________________________________________

<a id="develop-setup"></a>

### `/develop:setup`

**Purpose**: Deliver this plugin's `rules/*.md` into Claude's user-level rule namespace. Maintenance command, not part of any development workflow.

Invoke `/develop:setup` explicitly: it is a user-only maintenance command, never an automatically selected development step. Setup probes the bare `python` command only (no `python3` or `py -3` fallback), because every later step runs bare `python`.

**When to use**: after installing develop on a new machine, or after upgrading it. `make sync-claude` runs it automatically for every installed managed plugin that ships a setup skill, so a normal sync needs no manual step.

**Invocation**:

```text
/develop:setup            # interactive — asks before replacing anything it does not own
/develop:setup --approve  # non-interactive — replaces conflicting links, preserves real user files; used by make sync-claude
```

Each rule installs as a symlink at `~/.claude/rules/develop-<source-name>.md`. The `develop-` prefix keeps the flat rule namespace collision-free — four plugins ship a `rules/quality-gates.md`. Because all four then load into every session, setup installs only one variant at `develop-quality-gates.md`:

- When a foundry-owned `foundry-quality-gates.md` carrying the loop trigger and Codex quota stop is already delivered, it links `rules/quality-gates-delta.md` — this plugin's review-loop scope and output-routing sections only, with every shared obligation read from foundry's copy.
- Otherwise it links the complete `rules/quality-gates.md`, so a standalone install loses no rule.
- The form is chosen on each run: after foundry's rules are first delivered, upgraded, removed or downgraded, re-run `/develop:setup` so the link switches form.

A filename prefix does not change how Claude loads a rule or how its `paths:` frontmatter matches (verified against Claude Code 2.1.220).

How rules are delivered:

- Rules are symlinked, not copied: Claude loads rules at session start, so a symlink serves the installed version after every upgrade, while a copy would silently serve stale content forever.
- Before installing any link, setup checks every source rule: at most 1 MiB, valid UTF-8, no ASCII control characters except tabs and line endings, a `#` Markdown heading, and closed frontmatter when present. Invalid content returns a coded `RULE_*` error with exit 1; no rule is installed or pruned. This structural check does not authenticate arbitrary prose.
- Setup delivers only this plugin's own rules — each plugin installs independently, and shipping a sibling's rules would break standalone installation and couple releases. The delta variant keeps that true: it only points at foundry's copy for the shared obligations rather than delivering it.
- Loading all four complete `quality-gates.md` copies at once cost 51,274 B of context on every turn.
- Links this plugin provably owns are refreshed or removed: the existing target must resolve under the current plugin root or under the same install-cache lineage. Conflicting links into another marketplace, a source checkout, or a dotfiles tree are reported and left alone unless you approve replacing them; `--approve` replaces these links non-interactively. Real user files are preserved even with `--approve`; replacing one requires an explicit choice, passed as `--replace-user-files`, and creates a sibling `<destination>.bak-<timestamp>` backup first.

What the shipped quality-gates rule requires:

- For user-visible changes in a repository with a changelog, the lead records the intent as a `- TODO:` entry when the plan is known, switches it to `- WIP:` when implementation starts and finalizes it after verification. Review static content in the diff or run its consumer. Do not add tests or hooks that only check for literal text or keys visible in the diff.
- For explicitly requested iterative independent review/fix loops, the quality-gates rule requires the local `_full/adversarial-loop.md` procedure, including first-pass coverage, invariant and sibling-route closure checks, and separate known-invariant/new finding weight. One bounded independent challenge does not automatically start that loop.
- Confidence describes the correctness of the delivered result and how it was produced and checked within scope. Report completion separately; a high score does not pass an unmet gate.

______________________________________________________________________

<a id="-workflow-overview"></a>

## 🗺️ Workflow overview

Skills chain naturally. Typical session:

### New feature

```text
# 1. Scope — understand what you're building before building it
/develop:plan "add rate limiting to the API gateway"

# 2. Implement — TDD contract pins the API, then implementation follows tests
/develop:feature "add rate limiting to the API gateway" --plan .plans/active/plan-add-rate-limiting-api-gateway-<ts>.md

# 3. Review before committing (optional — quality stack already ran, but useful for a final check)
/develop:review src/gateway/
```

### Bug fix

```text
# Option A: symptom is clear enough — go straight to fix
/develop:fix "RateLimiter raises AttributeError when Redis connection fails"

# Option B: mysterious failure — investigate first
/develop:debug "API gateway returns 200 on every request under high load"
# Debug writes: .plans/active/debug_api-gateway-200-high-load.md
/develop:fix "API gateway returns 200 on every request under high load" --diagnosis .plans/active/debug_api-gateway-200-high-load.md
```

### Safe refactor

```text
/develop:plan "extract request parsing into a dedicated middleware layer"
/develop:refactor src/gateway/ "extract request parsing into a dedicated middleware layer" --plan .plans/active/plan-extract-request-parsing-middleware-<ts>.md
```

### Review before a PR

```text
/develop:review    # reviews all branch commits plus uncommitted changes
```

### Fork workflow (upstream issue)

Forked repo, want to fix/implement issue reported on original upstream. Pass `--repo <owner/repo>` to route issue fetch to upstream instead of fork:

```text
# Debug an upstream issue in your fork
/develop:debug 88 --repo owner/my-project

# Fix it — skip debug if root cause is clear
/develop:fix 88 --repo owner/my-project

# Implement a feature request from upstream
/develop:feature 123 --repo owner/my-project
```

`--repo` accepted by `fix`, `feature`, `debug`. Affects only `gh issue view` call fetching issue body + comments — rest of workflow operates on local fork as normal.

### Complex or high-stakes work

Add `--team` to any code-changing skill. Spawns parallel specialist agents exploring implementation space independently.

> Significantly higher token cost — reserve for multi-module changes, public API additions, auth/payment/data scope.

- In `feature` and `refactor`, the team path still runs the Step 5 quality stack and the final gate before the Final Report, and never reports the suite green earlier.
- Every team mode (`feature`, `fix`, `refactor`, `debug`) needs `~/.claude/TEAM_PROTOCOL.md`, which `/foundry:setup` (requires `foundry` plugin) writes.
- Without it the run stops with `! BLOCKED` before creating a run directory or spawning anyone — run `/foundry:setup`, or re-run without `--team` for the solo path.

```text
/develop:feature "add streaming response support" --team
/develop:fix "memory leak in batch inference" --team
```

### Isolated runs — `--worktree`

Add `--worktree` to run the **entire** skill inside a fresh git worktree under `.claude/worktrees/` (also linked as `.worktrees/<name>`) on a new branch **based off your current `HEAD`** (via `git worktree add HEAD` + the harness `EnterWorktree`/`ExitWorktree` tools — not `origin/<default>`).

- The branch is named after the goal; a repeated run for the same goal gets a numbered name instead of failing.
- The main working tree is never touched; on completion the skill leaves the worktree + branch on disk and reports the path/branch — **you** review and merge (never auto-merged).
- Uncommitted working-tree changes do not transfer into a worktree — commit or stash first if the run must see them.
- A default `review --worktree` refuses a dirty tree before entry so it cannot silently omit the changes being reviewed; an explicit path selects committed files.
- Available on `feature`, `fix`, `refactor` (all work stays in the worktree); opt-in on the read-only `debug` + `review` (isolation guards sources, but the diagnosis/report deliverable is written to the **main tree** so downstream skills + your review can reach it). Not on `plan` (analysis-only, never edits).

```text
/develop:fix "off-by-one in token expiry" --worktree
/develop:refactor src/loader.py "extract batching" --worktree --team
```

- **Codemap alignment** — the index path is anchored to the git top-level (`<root>/.cache/codemap/<project>.json`), not to the session CWD, and a linked worktree is its own top-level, so the index still resolves per-worktree (`<worktree>/.cache/codemap/…`) — and resolves identically from any subdirectory inside it.
  - Each run owns its own ephemeral index, so any number of parallel `--worktree` runs never share or race one index; `.cache/` is gitignored so a worktree index never merges back.
  - After you merge the branch, the main index is flagged stale on the next prompt and refreshes once.
- **Composes with `--team`** — the orchestrator worktree is the integration point; `--team` teammates run inside it without their own worktrees, so their edits and handoff files land there directly with no merge step.
- **Merge handoff** — keep the isolated branch and worktree. To integrate it, use a separate checkout with a clean index and working tree, review the recorded branch, then merge there; the skill never performs this integration automatically.

**Worktree cleanup**:

- A `--worktree` run never checks or asks about other worktrees up front.
- Only when creating its own worktree still fails after one retry does it report leaked worktrees it could reclaim and ask whether to apply cleanup. Approved IDs retire eligible `agent-*`, `oss-*` and `dev-*` checkouts in place by locking them and detaching HEAD. Eligible empty unregistered folders are removed. A retired checkout still occupies its path. To reclaim disk, review its files, run `git worktree unlock <path>`, then `git worktree remove <path>`.
- Separately, with `foundry` installed, starting or resuming a session names `agent-*`/`oss-*`/`dev-*` trees left idle for two hours or more; no session hook removes a worktree.
- Develop and OSS create their checkouts under `.claude/worktrees/`, so Claude Code enters them without a permission prompt, and link each one as `.worktrees/<name>` where other coding agents look. A link whose tree is gone is removed on the next run. `.worktrees/` is shared with you and other tools: cleanup there never follows links, requires the ownership marker for real checkouts and keeps unmarked ones.
- Trees holding uncommitted work are listed and kept at any age, including `dev-*` trees you still work in.

______________________________________________________________________

<a id="-configuration"></a>

## ⚙️ Configuration

### Dependencies by capability

| Dependency            | Required    | Unlocks                                                                                                                                                                                                                                                   |
| --------------------- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `foundry` plugin      | recommended | Named specialist agents. Without it, agent-router falls back to `general-purpose` with role-description prompts; develop's own quality-stack files still load.                                                                                            |
| `oss` plugin          | optional    | `/oss:review <PR#>` for contributor-facing GitHub PR review; `/develop:review <PR#>` offers it when oss is installed. Local review ships its own severity checklist and never needs `oss`.                                                                |
| `bridge@borda-ai-rig` | optional    | Read-only adversarial pre-pass and bounded mechanical follow-up when installed and enabled; skipped with an explicit status when absent, stale, disabled, or out of credits (rest of the run, also when a challenger's own Codex cross-check reports it). |
| `codemap-py`          | optional    | Structural context such as callers, imports, test impact, and blast radius. Auto mode uses an available index; absent/stale indexes follow the Codemap gate, and `--no-codemap` disables it.                                                              |
| `gh` CLI              | optional    | Fetches issue bodies for numeric issue arguments and GitHub Actions logs for `/develop:debug --ci-run`; required only for those paths.                                                                                                                    |

```text
! BREAKING — `--semble` is gone from `/develop:plan`, `/develop:feature`, `/develop:fix`, `/develop:refactor`, and `/develop:review`, and the `semble` MCP server is no longer a dependency of any develop skill. Passing the flag now trips the unknown-flag prompt instead of enabling a semantic-search preflight. Measured on the blast-radius benchmark, the semble arm lost to both the plain and codemap arms on cost, input tokens, and recall.
Fix: drop `--semble` from saved invocations; Codemap-py auto mode (below) supplies the structural context the preflight used to add.
```

Bridge checks use the active `CLAUDE_CONFIG_DIR` (default `~/.claude`) and respect project overrides. A registered install missing its manifest, launcher or a required skill (review, implement or advise) reports `stale` and cannot dispatch.

The optional Codex pre-pass sizes tracked changes together with non-ignored new files in scope. Large reviews partition new files separately because a Git diff against HEAD omits them. Unknown line counts stay visible. An explicitly tracked-only review keeps its narrower scope.

### Codemap-py behavior

A missing, timed-out or invalid registered checker leaves freshness `unknown`. Report the reason and continue when the CLI and index are usable, even in strict mode. Only a verified `current` verdict establishes freshness.

In auto mode, Codemap-py prepares a missing or stale project index under the active provider contract; no flag is needed. Explicit confirm-first, frozen and skip preferences remain controlling. Each gate persists its result before later consumers reload it, including stale continuation without query-time refresh.

Disabling Codemap disables structural lookup only. Feature, fix, refactor and batch test loops still select tests with path/import heuristics, execute the selection and propagate failures.

| State                                 | Behavior                                                                                                                                        |
| ------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| Installed + current index + auto mode | Use Codemap context                                                                                                                             |
| Installed + no index + auto mode      | Gate A follows the active provider: automatic preparation by default, explicit confirm-first/frozen preferences preserved                       |
| Installed + stale index + auto mode   | Gate B per the installed contract: `codemap-py` ≥ 0.39.0 refreshes automatically (asks only if `LAZY_CODEMAP` is set); older installs ask first |
| Not installed + auto mode             | Continue without Codemap                                                                                                                        |
| Any unavailable state + `--codemap`   | Stop and report strict-mode failure                                                                                                             |
| Any state + `--no-codemap`            | Always disabled                                                                                                                                 |

`--codemap` = **strict assertion** — useful in CI or to guarantee structural context always applied. `--no-codemap` skips codemap for specific run (e.g. non-Python submodule).

### Python tooling

The quality stack is shipped by `develop` and auto-detects the project's runner (`uv`, Poetry, tox, Make, or `python -m pytest`). Missing optional tools such as ruff or mypy are reported and skipped; the test runner remains the decisive verification step.

### Hooks

The blueprint and sentinel classifiers treat command-table names inside fixed ordinary quoted search operands as inert data. Command substitutions, variable writes and existing arithmetic-expression refusals remain checked. JavaScript classifiers also reject executing Git configuration and environment overrides consistently with the Python manifest generator. The sentinel module retains its narrower command whitelist. Blueprint matching preserves whitespace and literal hashes inside quoted values, including multiline values. A change in that data follows normal permission checks.

Hooks register automatically from `hooks/hooks.json` when the plugin is enabled — no `settings.json` edits needed.

- Each hook runs `node` from PATH, then `/opt/homebrew/bin/node` or `/usr/local/bin/node`; when none exists, the hooks skip without blocking and one `SessionStart` check reports once per session that they are inactive.
- The plugin's `bin/python` and native Windows `bin/python.cmd` preserve the shipped `python` command and probe candidate runtimes for Python 3.10+ before executing the workload once.
- Plugin `bin/` follows system directories on PATH, so an eligible system `python` takes precedence; missing eligible runtimes produce a clear diagnostic.

| Hook                                                         | Event                                                                       | Behaviour                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ------------------------------------------------------------ | --------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [`agent-router.js`](hooks/agent-router.js)                   | `PreToolUse` (`Agent`)                                                      | Reroutes `Agent()` calls when the requested agent is not installed: exact match → semantic match → `general-purpose`.                                                                                                                                                                                                                                                                                                                                                            |
| [`allow-dispatch.js`](hooks/allow-dispatch.js)               | `PreToolUse` (`Bash`)                                                       | The only registered Bash auto-allow hook. Asks two decision modules in rank order and emits the first allow: `blueprint-allow.js` (exact match against this plugin's committed `blueprint-manifest.json`, so verbatim bash shipped in its own skills runs without a prompt) then `sentinel-read-allow.js` (pre-canned TMPDIR sentinel-read and `$(date +FMT)` idioms inside read-only commands). Anything else falls through to normal permission checks; exits 0 on every path. |
| [`audit-close.js`](hooks/audit-close.js)                     | `PostToolUse`, `PostToolUseFailure` (`Bash`), `SessionStart`, `SessionEnd`  | Appends one audit record per completed Bash call and per session boundary; writes nothing to stdout.                                                                                                                                                                                                                                                                                                                                                                             |
| [`write-guard.js`](hooks/write-guard.js)                     | `PreToolUse` (`Edit`, `Write`, `NotebookEdit`)                              | Grants nothing — forces a confirmation on writes to untracked files in the protected set (`CLAUDE.md`/`AGENTS.md`, `.claude/settings*.json`, `.pre-commit-config.yaml`, `pyproject.toml`). A tracked protected file never asks; a protected file the session created asks once on creation. Source, tests, `.github/**`, `CHANGELOG.md` and lockfiles are unprotected.                                                                                                           |
| [`stale-plugin-check.js`](hooks/stale-plugin-check.js)       | `SessionStart`                                                              | When this session still runs a replaced develop version, warns with the loaded and installed versions and the restart step (`exit, then claude --resume <session_id>`), and tells the model not to run develop workflows on the stale copy until the user chooses, through `AskUserQuestion`, to restart or continue — once per session and version. Silent when current; never blocks.                                                                                          |
| [`enforce-review-header.js`](hooks/enforce-review-header.js) | `PreToolUse` (`AskUserQuestion`), `PostToolUse` (`AskUserQuestion`), `Stop` | Blocks only the owning workflow follow-up until its report exists and the follow-up call's first question text is a short plain summary (report path, `Title`, `Outcome`/`Verdict`; at most 1,500 characters, no table). Diagnostic/recovery questions remain available; unreadable delivery evidence is not success. On Stop: keeps a turn going once per report when its final reply lacks the full header table.                                                              |
| `report-header-table.js`                                     | Shared local module                                                         | Shared local module ([source](hooks/report-header-table.js)): matches workflow-specific questions and current report headers; at question time checks only the call's first question text, at Stop only the final reply after the turn's last tool call.                                                                                                                                                                                                                         |
| [`blueprint-allow.js`](hooks/blueprint-allow.js)             | Decision module of `allow-dispatch.js`                                      | Exact-matches a normalized Bash command against the committed `blueprint-manifest.json`, so verbatim bash shipped in this plugin's skills runs without a prompt.                                                                                                                                                                                                                                                                                                                 |
| [`sentinel-read-allow.js`](hooks/sentinel-read-allow.js)     | Decision module of `allow-dispatch.js`                                      | Auto-allows pre-canned TMPDIR sentinel-read and `$(date +FMT)` idioms inside read-only commands.                                                                                                                                                                                                                                                                                                                                                                                 |
| [`lib/audit-log.js`](hooks/lib/audit-log.js)                 | Shared module                                                               | Append-only record writer behind `allow-dispatch.js` and `audit-close.js`; never throws, so a logging failure cannot change a permission decision.                                                                                                                                                                                                                                                                                                                               |

Hook decisions are logged: `allow-dispatch.js` and `audit-close.js` append one JSON line per Bash call to `~/.claude/logs/audit/` (see [Auto-allow audit log](#auto-allow-audit-log)).

Executable helper blocks resolve and export `PLUGIN_ROOT` before calling `python "$PLUGIN_ROOT/bin/<script>.py"`. Loaders render the plain bootstrap token in modes and templates to the validated owning-plugin path. The blueprint hook checks the bound source template and exact rendered command; altered commands still use normal permission checks, and deny rules remain effective. Run these examples from a host-substituted or loader-rendered copy; an ordinary shell does not supply the bootstrap token.

### Artifact directories

Skills write to these dirs at project root (all gitignored):

| Directory                              | Contents                                                                                                                            |
| -------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| `.plans/active/`                       | Plan files from `/develop:plan`, diagnosis files from `/develop:debug`                                                              |
| `.developments/<timestamp>/`           | Feature/fix/refactor checkpoint evidence; targeted-test records (`test-targets.jsonl`) and full run logs                            |
| `.developments/review/<timestamp>/`    | Standalone review batch requests and per-agent handover files; reviews within a development session use `<run>/review/<timestamp>/` |
| `.reports/develop-review/<timestamp>/` | Consolidated final report from `/develop:review`, separate from OSS PR-review intake                                                |

Completed runs cleaned after 30 days. Interrupted runs (no `result.jsonl`) kept for debugging.

______________________________________________________________________

<a id="-troubleshooting"></a>

## 🔍 Troubleshooting

### "foundry plugin not installed — named-agent fallback"

Not installed → named-agent dispatch falls back to `general-purpose`; the develop-owned quality stack still runs. Install `foundry` when you want its specialist agents.

### A question is blocked with "develop:review report gate"

Blocks only the owning workflow follow-up until its report and matching current-turn header table are verified. Diagnostic/recovery questions remain available; unreadable delivery evidence is not success. Finish the producer, print the required current output, then retry the workflow follow-up. Existing sentinel expiry remains unchanged; it is not a completion receipt.

### Demo gate passes (exit 0) when it should fail

`/develop:feature` Step 2 confirms demo fails before implementation. Gate exits 0 → feature may already exist, or test tests wrong thing. Skill stops, asks revisit Step 1. Do not force past gate — means feature exists already or demo not testing intended contract.

### Regression test gate passes when it should fail

Same pattern in `/develop:fix` Step 2. Regression test passes on unfixed code → test not capturing bug. Revisit Step 1 — symptom description not pointing at actual failure site, or test exercises different code path.

### Characterization test fails on unmodified code

`/develop:refactor` Step 3: characterization tests must pass before refactoring begins. Characterization test fails → test wrong — must assert *current* behavior, not desired. Fix test to match what code actually does now.

### A spawned agent shows ⏱ timed out

Skills never poll a background agent; they resume on its completion notification. Each spawn arms a deadline (`agent_watch.py`); an agent whose notification arrives without its expected output, or that a later wake-up finds past its deadline, is marked ⏱ `timed_out` at once and named in the report. Analysis and test-writing work is then done inline; a timed-out challenger asks you to retry it, proceed unchallenged, or abort — it is never counted as a clean pass.

### Session interrupted mid-skill

`feature`, `fix`, `refactor` write `.developments/<timestamp>/checkpoint.md` after each major step as run evidence. A new invocation starts fresh; stale untagged checkpoints do not trigger a resume offer.

### codemap-py query warnings appearing in output

`codemap-py` is optional; `codemap-py` not on PATH → all codemap-py steps silently skipped and the skill works fully without it.

- The gate and context contracts are read live from the installed `codemap-py` plugin (`bin/resolve_shared_path.py codemap-py claude-skills/_shared`, install record first) — no local copy, so upgrading `codemap-py` upgrades the contract develop follows.
- Plugin installed but index missing → Gate A follows the installed provider contract: current providers prepare automatically, while explicit `LAZY_CODEMAP` and `SCAN_NO_AUTOBUILD=1` preferences remain controlling.
- Index stale → Gate B follows the installed contract: `codemap-py` ≥ 0.39.0 rebuilds automatically, no prompt unless `LAZY_CODEMAP` is set; older installs ask first.
- `--no-codemap` skips silently either way.
- To enable Codemap context, install the `codemap-py` plugin; current providers prepare the index on ordinary structural lookup (requires `codemap-py` plugin).

______________________________________________________________________

<a id="-contributing--feedback"></a>

## 🙏 Contributing / feedback

Plugin part of `borda-ai-rig` suite. Canonical source in `plugins/cc_develop/` within repository.

Report bug or suggest improvement: open issue in repository. Include skill name, invocation used, actual vs expected behavior.

**To update the plugin**:

```bash
claude plugin install develop@borda-ai-rig
```

**To uninstall**:

```bash
claude plugin uninstall develop
```

> **Uninstall leaves rule links behind**: Claude Code runs no cleanup hook on uninstall, so `~/.claude/rules/develop-*.md` survives both `claude plugin uninstall` and `make clear-all`. Delete those symlinks by hand — once the plugin cache version is gone they dangle.

**Skills, rules and hooks**:

| Skill                                           | Purpose                                         |
| ----------------------------------------------- | ----------------------------------------------- |
| [`/develop:plan`](skills/plan/SKILL.md)         | Scope a task: classification, complexity, risks |
| [`/develop:feature`](skills/feature/SKILL.md)   | TDD-first feature development                   |
| [`/develop:fix`](skills/fix/SKILL.md)           | Reproduce-first bug fixing                      |
| [`/develop:refactor`](skills/refactor/SKILL.md) | Test-first refactoring with a safety net        |
| [`/develop:debug`](skills/debug/SKILL.md)       | Investigation-first root-cause diagnosis        |
| [`/develop:review`](skills/review/SKILL.md)     | Local Python review across multiple dimensions  |
| [`/develop:setup`](skills/setup/SKILL.md)       | Deliver this plugin's rule symlinks             |

| Rule                                                                 | Purpose                                                               |
| -------------------------------------------------------------------- | --------------------------------------------------------------------- |
| [`rules/quality-gates.md`](rules/quality-gates.md)                   | Complete quality gates; delivered as `develop-quality-gates.md`       |
| [`rules/quality-gates-delta.md`](rules/quality-gates-delta.md)       | Develop-specific delta, linked instead when foundry delivers its copy |
| [`rules/_full/adversarial-loop.md`](rules/_full/adversarial-loop.md) | Procedure for explicitly requested iterative review/fix loops         |

Hooks: see the [Hooks](#hooks) table.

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

- `.claude-plugin/permissions-allow.json` lists the tool calls the skills expect to be pre-approved.
- `.claude-plugin/permissions-allow-retired.json` lists allow rules earlier versions shipped; `/develop:setup` removes exactly those from `settings.json` through `--drop-allow-file`, keeping the rule text out of the command line. The setup summary counts removals from this complete retirement set.
- `.claude-plugin/permissions-deny.json` is its counterpart — the operations that must stay denied no matter how broad the allow list becomes: destructive shell and git commands (`rm -rf`, `sudo`, `ssh`, `chmod 777`, force-push, `claude --dangerously-skip-permissions`). It holds no gh write or local branch/tag deletion entry.
- The merge is otherwise additive and idempotent: setup removes the obsolete `Bash(gh api repos/*:*)` and `Bash(gh api search/*)` allow entries and the broad `Bash(claude:*)`, `Bash(find:*)`, `Bash(node:*)`, `Bash(sed:*)` and `Bash(eval:*)` entries while preserving every other existing allow and deny entry. Deny entries are prefix matches, so they stop the documented command forms rather than every possible flag ordering.

> Develop ships no git/gh guard; foundry supplies that guard (requires `foundry` plugin). Develop's allow list ships no `gh api` entry (`Bash(gh api repos/*)`, `Bash(gh api graphql:*)` and `Bash(gh api search/*)` also matched writes, `--hostname <host>` or `-F key=@file`) and omits `Bash(git branch:*)` and `Bash(git tag:*)`. Without foundry or other matching user rules, these command families reach normal permission handling on new installs, including prompts for routine reads such as `git branch --show-current`; with foundry installed, its gh read lane frees plain `gh api` reads.

Upgrades remove a `Bash(gh api search/*)` entry from existing settings. They preserve existing `Bash(git branch:*)` and `Bash(git tag:*)` entries because foundry ships the same strings, and leave a `Bash(gh api repos/*)` or `Bash(gh api graphql:*)` entry for `/foundry:setup` to remove; without foundry, remove them manually from `~/.claude/settings.json` to restore prompts. Stale gh deny entries from older versions are cleaned only by `/foundry:setup` (requires `foundry` plugin).

<a id="bin-helper-inventory"></a>

## 🧰 Bin helper inventory (main helpers)

The [`bin/`](bin/) directory holds 40 deterministic helpers; this table lists only the main ones; the full inventory is in [DEVELOPMENT.md](DEVELOPMENT.md#bin-helper-inventory).

- They are installed workflow support, not additional slash-command skills.
- The skills own the development workflow; the helpers handle bounded flag parsing, Codemap context, test execution, worktree setup, path resolution, and state extraction.
- The subset below is what users most often meet in run output or settings; the rest parse flags, resolve Codemap and shared paths, fetch issues, and write compaction contracts.

| Helper                          | Purpose                                                                                                                                                                                                                                                                                                                                                                               |
| ------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `dev_run_dir.py`                | Create a timestamped `.developments/` run directory and optional sentinel.                                                                                                                                                                                                                                                                                                            |
| `dev_test_targets.py`           | Select the tests a change touches; `--run` runs them in one call.                                                                                                                                                                                                                                                                                                                     |
| `dev_run_tests.py`              | Run the project's test command from its session sentinel without a shell; child exit status is passed through, exit 64 when no test command ran.                                                                                                                                                                                                                                      |
| `dev_env_provision.py`          | Provision eligible official-index wheels outside the project when a targeted test misses a declared package. The plan validates requirements and checks project routing and the selected interpreter's installer settings. `dev_run_tests.py`, `dev_test_targets.py --run` and `run_pytest_short.py` accept `--env <receipt>` for a retry with the original pytest flags and targets. |
| `dev_run_repro.py`              | Reproduce a bug with the allow-listed pytest runner; only pytest exit 1 is reproduced, other non-zero is `! GATE ERROR`.                                                                                                                                                                                                                                                              |
| `plan_hash.py`                  | Record a `--plan` file's hash and flag edits made during the build.                                                                                                                                                                                                                                                                                                                   |
| `resolve_review_target.py`      | Resolve a review target and its changed Python files; `--committed` diffs the branch since the default branch.                                                                                                                                                                                                                                                                        |
| `adversarial_loop.py`           | Record and validate review → fix loop rounds, print the progress table, and stop a repeated finding at its third occurrence.                                                                                                                                                                                                                                                          |
| `agent_watch.py`                | Report each spawned agent's deliverable and deadline in one call.                                                                                                                                                                                                                                                                                                                     |
| `extract_json_field.py`         | Recover a JSON object from text and print a selected field.                                                                                                                                                                                                                                                                                                                           |
| `sync_rules.py`                 | Install namespaced rule symlinks into `~/.claude/rules/`.                                                                                                                                                                                                                                                                                                                             |
| `merge_settings_permissions.py` | Merge the plugin's shipped allow and deny rules into `~/.claude/settings.json` in one atomic write (`/develop:setup`).                                                                                                                                                                                                                                                                |
| `verify_blueprint_audit.py`     | Verify and prune the auto-allow audit log.                                                                                                                                                                                                                                                                                                                                            |

#### Auto-allow audit log

`allow-dispatch.js` and `audit-close.js` append one JSON line each per Bash call to `~/.claude/logs/audit/`: one file per session (`s-<key>.jsonl`, the key being a hash of the session id) plus a shared `_no-session.jsonl` for calls that arrive without one.

- A record names the deciding plugin and hook, the session and tool-call ids, the working directory, the effective decision with its lane and provenance, and both decision modules' own verdicts.
- Command text is never written — only a digest, and for a provenance allow the manifest `src` it matched. `task-log.js` already writes the first 200 characters of every Bash command into `timings.jsonl`; that text is masked first (env assignments, credential-named values and flags, URL credentials, Bearer values, well-known token prefixes), and `task-log.js` tightens the log directory to `0700` and log files to `0600`.
- With several plugins installed each writes its own rows and nothing coordinates them, so one completed call yields one row per plugin at each end. That is corroboration, not duplication.
- `RIG_AUDIT=0` disables audit writing without changing any permission decision.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" verify
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" prune --older-than 30 --dry-run
```

- `verify` exits 1 only when a record's own hash fails to verify; torn framing from concurrent appends and every classification are warnings. `record_hash` detects a record that changed after it was written — it is not tamper-evidence, because the same user owns the log, the hooks and the checker.
- A call with a decision row and no completion row is reported as `completion-unobserved` when the session later ended and `in-flight-or-hard-kill` when it did not; neither distinguishes a refusal at the prompt from a deny rule elsewhere or a closer that died. That a tool ran never establishes that a human approved it.
- `prune` is the only component that deletes a log file, is never run by a hook, and never prunes `_no-session.jsonl` by age — a growing one means the host stopped sending a session id. Nothing schedules `prune`.

Modify any skill → update this README before finishing — unsynced change = incomplete change.

Evidence and real-case acceptance: shipped `rules/quality-gates.md` requires cited proof for factual, causal and completion claims, a representative real case alongside TDD, and unchanged user-authorized behavior. Mocks are supplementary polishing after real behavior is validated; unavailable real acceptance stays explicit.
