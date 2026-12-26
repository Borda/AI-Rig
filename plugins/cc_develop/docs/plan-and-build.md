# Develop — plan, feature, fix, refactor

[📖 Develop README](../README.md)

Reference for `/develop:plan`, `/develop:feature`, `/develop:fix` and `/develop:refactor`. If you're new here, `/develop:plan` is a gentle first run, because it writes no code.

______________________________________________________________________

<a id="-skills-reference"></a>

## 🔧 Skills reference

All skills invoked with `develop:` prefix.

| Skill | Use when |
| -- | -- |
| `/develop:plan` | Before non-trivial feature/fix/refactor; blast radius or complexity unclear |
| `/develop:feature` | Adding new behavior |
| `/develop:fix` | Fixing known bug with traceback, failing test, or GitHub issue |
| `/develop:refactor` | Restructuring existing code without changing observed behavior |

______________________________________________________________________

<a id="develop-plan"></a>

### `/develop:plan`

| At a glance |  |
| -- | -- |
| Purpose | Scope task before committing. Produces structured plan: classification, complexity estimate, affected files, risks, suggested approach. No code written. |
| When to use | before non-trivial feature/fix/refactor; blast radius or complexity unclear; want agent-validated feasibility first. |
| Produces | A plan in `.plans/active/plan-<slug>-<ts>.md` |

**Invocation**:

```text
/develop:plan "<goal>"
```

**Flags**:

| Flag | Description |
| -- | -- |
| `--no-challenge` | Skip challenger adversarial gate |
| `--codemap` | Require Codemap and an index; stop when unavailable |
| `--no-codemap` | Disable Codemap even if available |
| `--max-depth <N>` | Accepted for compatibility; no effect |

**What happens**:

1. Spawns `foundry:sw-engineer` to classify task (feature / fix / refactor / debug), map affected files, estimate complexity (small / medium / large), list risks. With codemap: effort sizing structural, not file-count-based.
   - Reverse-dependency counts per affected module set blast tier (≥5 rdeps HIGH, 1–4 MODERATE, 0 LOW).
   - Affected modules with at least 20 internal imports (`internal_dep_count`, the field `coupled` ranks by) surface as risks; the filter runs over the whole ranking, so a lower-ranked affected module is never cut off.
   - HIGH module or 3+ affected modules push complexity to `large`.
2. Unknown root cause: recommend `/develop:debug <goal>` and stop without writing or challenging an implementation plan. Debug hands off to fix; no automatic plan/debug loop or depth counter runs.
3. Otherwise write a structured plan to `.plans/active/plan-<slug>-<ts>.md`.
   - The UTC timestamp uses `%Y-%m-%dT%H-%M-%SZ`; append `-2`, `-3`, etc. if that path exists.
   - Skip separate feasibility review by default; run it only on explicit request.
   - Save the brief before capturing the revision for challenge.
4. Challenge the plan once for design, feasibility and testability unless `--no-challenge` is passed; resolve feasible authorized findings and escalate unresolved blockers or protected decisions.
   - Record its status and challenged-text SHA-256 in `Challenge:`.
   - Downstream skills reuse the challenge only when its status is passed and its digest still matches.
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

> [!NOTE]
>
> **What plan does NOT do**: write code or tests. Analysis-only.

______________________________________________________________________

<a id="develop-feature"></a>

### `/develop:feature`

**Execution architecture** — same diagram: see `/develop:fix`.

| At a glance |  |
| -- | -- |
| Purpose | TDD-first feature development. Crystallises API as failing demo test, drives implementation to pass, closes quality gaps via one independent challenge + docs update. |
| When to use | adding new behavior. |
| Not for | bug fixes — use `/develop:fix`; non-Python projects or non-Python changes within Python projects — use the project's language-native toolchain. |

**Invocation**:

```text
/develop:feature "<goal>"
/develop:feature "<goal>" --plan <path>                     # skip cold analysis, use existing plan
/develop:feature 123 --repo owner/upstream-repo         # implement issue from upstream repo (fork workflow)
/develop:feature "<goal>" --team                            # parallel agents for complex/cross-module features
```

**Flags**:

| Flag | Description |
| -- | -- |
| `--issue <N>` | Fetch issue `<N>` as the feature request; numeric positional arguments are also recognized as issue references |
| `--repo <owner/repo>` | Route issue fetch to upstream repo. Use when working in fork and issue on original repo (e.g. `--repo owner/my-project`). |
| `--plan <path>` | Read classification, scope, approach from existing plan file |
| `--team` | Spawn parallel `foundry:sw-engineer` + `foundry:qa-specialist` + `foundry:doc-scribe` teammates. Use when feature spans 3+ modules, changes public API, or touches auth/payment/data scope |
| `--worktree` | Run the whole skill in an isolated git worktree (`.claude/worktrees/`) on a new branch — you review + merge (never auto-merged). Codemap index is per-worktree, so parallel runs never race one index. Composes with `--team`. |
| `--no-batch` | Default on, opt out with this flag. TDD loop groups non-overlapping tests/edits into fewer runs instead of one run per piece of functionality; bisects per-edit on batch failure to preserve attribution. Scoped to Step 3's loop only. |
| `--no-codemap` | Disable codemap even if available |
| `--codemap` | Require Codemap and an index; stop when unavailable |
| `--accept-no-plan` | Skip inline plan generation for medium/large scope (trust own scoping) |
| `--no-challenge` | Skip challenger adversarial gate |
| `--challenge` | Accepted for compatibility; no effect, since the challenger runs at every size unless `--no-challenge` |
| `--keep "<items>"` | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill |

**Workflow**:

1. **Scope analysis** (`foundry:sw-engineer`): existing patterns, required reuse inventory (project code, standard library, declared dependencies), affected files, compatibility concerns. GitHub issue number given → fetches full issue + comments (upstream if `--repo`).
2. **Source verification** (conditional): feature calls external library API → detects installed version from `pyproject.toml`, fetches official docs via WebFetch, cites relevant passage in code comments.
3. **Demo use-case**: crystallises API contract as inline doctest (simple functions) or example script (complex features with setup). Demo must fail against current code before proceeding. Gate enforced via exit code — not output text.
4. **TDD implementation loop** (`foundry:sw-engineer`): tests pass in non-overlapping groups by default (`--no-batch` for one run per piece of functionality), full-directory baseline on the first cycle only; every later cycle and the review run only the tests each change touches (`dev_test_targets.py`).
5. **Review and close gaps**: 5-axis quality scan (correctness, readability, architecture, security, performance) → fix feasible gaps.
6. **Documentation** (`foundry:doc-scribe`): updates docstrings and README content when the implementation changes a public API; a separate changelog step is used only when the project has a changelog convention.
7. **Quality stack**, in this order:
   - a. available ruff/mypy checks
   - b. full test suite (parallel via pytest-xdist when available, probed against the detected runner) — rerun in full after any later fix, max 3 gate iterations
   - c. optional Codemap blast-radius check
   - d. one bounded independent implementation challenge; iterative review only when explicitly requested.

> [!WARNING]
>
> **! BREAKING (report format)** — the quality stack folds `--doctest-modules` into the main suite run when a clean-collection check passes; `Doctests:` in the Final Report is now `pass` / `fail` / `not-merged` (was a plain pass/fail line).
>
> Flaky-test retry now re-runs only the specific failing node-ids (was a blind whole-directory re-run); a failure reproducing only under parallel execution is reported as a likely test-isolation bug, not marked flaky.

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

![/develop:fix, /develop:feature and /develop:refactor execution architecture: solo spine, team branches and gates (animated)](../assets/images/change-arch.svg)

| At a glance |  |
| -- | -- |
| Purpose | Reproduce-first bug resolution. Captures bug in failing regression test before any fix. |
| When to use | fixing known bug with traceback, failing test, or GitHub issue. |
| Reuse check | Before writing fix code it checks project code, the standard library and declared dependencies for existing functionality, and records the result in the report. |

Not for:

- CI-only failures — use `/develop:debug --ci-run <run-id>` first.
- Production incidents without CI run or traceback — use `/foundry:investigate` (requires `foundry` plugin).
- Performance optimization — use `foundry:perf-optimizer` (requires `foundry` plugin).
- `.claude/` config issues — use `/foundry:audit` (requires `foundry` plugin).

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

| Flag | Description |
| -- | -- |
| `--repo <owner/repo>` | Route issue fetch to upstream repo. Use when working in fork and issue on original repo (e.g. `--repo owner/my-project`). |
| `--plan <path>` | Read scope and approach from existing plan file |
| `--diagnosis <path>` | Read confirmed root cause and reproduction fields from `/develop:debug`; skip only Step 1's root-cause analysis, retaining its premise, scope, planning and challenge gates. Reuse an existing reproduction test after confirming its failure. |
| `--team` | Spawn 2-3 `foundry:sw-engineer` teammates, each investigating distinct root-cause hypothesis independently (read-only: they share your working tree, so no tracked-file edits or `git stash`/`checkout`/`reset`/`restore`; probes run in a temp copy or the run directory) |
| `--worktree` | Run the whole skill in an isolated git worktree (`.claude/worktrees/`) on a new branch — you review + merge (never auto-merged). Codemap index is per-worktree, so parallel runs never race one index. Composes with `--team`. |
| `--no-challenge` | Skip challenger adversarial gate entirely |
| `--challenge` | Accepted for compatibility; no effect, since the challenger runs at every size unless `--no-challenge` |
| `--keep "<items>"` | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill |

**Workflow**:

1. **Understand the problem** (`foundry:sw-engineer`): reads full traceback, searches failing code path, traces call graph, identifies root cause, state mutation, blast radius. Argument = positive integer → fetches GitHub issue (upstream if `--repo`).
2. **Reproduce the bug** (`foundry:qa-specialist`): reuses an existing reproduction test or writes one failing on unfixed code. Gate: only pytest exit 1 counts as reproduced; collection, usage and runner failures stop for correction.
3. **Apply the fix** (`foundry:sw-engineer`): minimal change — only what makes regression test pass. Then runs only the tests the change touches (`dev_test_targets.py`: Codemap test-impact, or name/import heuristics without Codemap).
4. **Review and close gaps**: quality scan → fix feasible gaps and run targeted tests. Adjacent bugs documented as observations, handled in separate session — never fixed same pass.
5. **Quality stack**, in this order:
   - a. available ruff/mypy checks
   - b. full test suite (parallel via pytest-xdist when available) — the final gate after the loop, rerun in full after any later fix, max 3 gate iterations; a green full suite is the last test evidence
   - c. optional Codemap blast-radius check
   - d. one bounded independent implementation challenge; iterative review only when explicitly requested.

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

> [!NOTE]
>
> **Scope gate**: root cause spans 3+ modules → asked narrow scope or proceed — prevents large unfocused fixes.

______________________________________________________________________

<a id="develop-refactor"></a>

### `/develop:refactor`

**Execution architecture** — same diagram: see `/develop:fix`.

| At a glance |  |
| -- | -- |
| Purpose | Test-first refactoring. Audits test coverage, adds characterization tests for gaps, restructures code with safety net catching any behavior change. |
| When to use | restructuring existing code — extracting classes, simplifying logic, cleaning API, removing dead code — without changing observed behavior. |
| Not for | bug fixes — use `/develop:fix`; new features — use `/develop:feature`. |
| Reuse check | Before writing a new helper it checks project code, the standard library and declared dependencies, replacing hand-rolled code with an existing equivalent where found. |

**Invocation**:

```text
/develop:refactor "<target file or directory>" "<goal>"
/develop:refactor "<target file or directory>" "<goal>" --plan <path>
/develop:refactor "<target file or directory>" "<goal>" --team  # characterization tests first, then source refactoring
```

**Flags**:

| Flag | Description |
| -- | -- |
| `--plan <path>` | Read scope and approach from existing plan file |
| `--team` | Run `foundry:qa-specialist` characterization first, then `foundry:sw-engineer` refactoring against that green baseline. Use when target is a directory or spans multiple modules. |
| `--worktree` | Run the whole skill in an isolated git worktree (`.claude/worktrees/`) on a new branch — you review + merge (never auto-merged). Codemap index is per-worktree, so parallel runs never race one index. Composes with `--team`. |
| `--no-batch` | Default on, opt out with this flag. Step 4 groups non-overlapping focused changes into fewer test runs instead of one run per change; bisects per-edit on batch failure to preserve attribution. |
| `--no-codemap` | Disable codemap even if available |
| `--codemap` | Require Codemap and an index; stop when unavailable |
| `--accept-no-plan` | Skip inline plan generation for medium/large scope |
| `--no-challenge` | Skip challenger adversarial gate |
| `--challenge` | Accepted for compatibility; no effect, since the challenger runs at every size unless `--no-challenge` |
| `--keep "<items>"` | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill |

**Workflow**:

1. **Scope and understand** (`foundry:sw-engineer`): reads target code, maps public API surface, identifies complexity hotspots + coupling.
   - Asks whether coupled pieces should change together, flags hidden, needless and surplus links, and lists special cases (one-value branches, swallowed exceptions, retries) as characterization targets — never removed in a refactor.
   - Each finding gets one class (a branch that is both surplus and a special case counts as a special case).
   - Findings are saved to `scope-findings.md` in the run directory, with an explicit line when nothing was found.
   - Every later step checks that file and stops if it is missing or malformed, so the findings survive context compaction and the final report's change table cites which of them each change resolves.
   - Codemap for blast-radius when available.
   - Scope gate: target spans 3+ modules, 5+ files, or any public-API rename → asks narrow or proceed.
2. **Audit test coverage**: classifies each public function covered / partially covered / uncovered. No `pytest-cov` installed → falls back to "all uncovered" conservatively.
3. **Add characterization tests** (`foundry:qa-specialist`): every uncovered/partial public API, and every special case found in step 1 even inside covered APIs, gets tests asserting *current* behavior (not desired); each special case is mapped to at least one named test.
   - Gate: characterization tests pass on unmodified code and every special case has a mapped test that actually passed, read per test from pytest's JUnit report (a skipped, xfailed, xpassed or erroring test — including an xfail marker added while the test runs — or a mapped test that reported nothing does not count).
   - The check runs even after a red characterization run, so the question shows which special cases are unpinned, or the user explicitly accepts the documented gap.
   - A run that gives no verdict (runner fault, pytest usage error, rootdir mismatch) or an invalid map is reported as an error to fix, never as a failing test, and offers no acceptance.
   - Before source edits, run a nonempty selection for the scoped Python files and new characterization tests; exclude only the explicitly accepted red or empty characterization file and the individual accepted special-case tests.
   - The remaining baseline must be green in solo and team mode; coverage output is insufficient.
4. **Refactor with safety net**: special cases from step 1 are never edited by any later step — refactor edits, review fixes, challenger fixes, Codex delegation, final-gate fixes or team teammates — they go to Follow-up for `/develop:fix`.
   - The rule is written into every brief the skill controls; fixers spawned by the shared quality stack cannot carry it, so there the pinned characterization tests and the full suite are the backstop.
   - Accepting a characterization gap at step 3 records exactly the unpinned special cases the step 3 check last printed — it re-runs no test — tied to the current findings and test map; if either file changes afterwards the acceptance no longer applies.
   - Before the first edit the skill requires a step 3 result for the current findings and map that is either fully pinned or fully accepted, so a map edited after step 3 sends you back to step 3.
   - The pre-edit baseline and the team post-refactor gate leave out exactly the failing tests of accepted cases and still run every other pinned test.
   - Focused changes run in non-overlapping groups by default (`--no-batch` for one focused change per cycle), with only the tests each change touches after each (`dev_test_targets.py`: Codemap test-impact, or name/import heuristics without Codemap) — never the full suite inside the loop.
   - Safety break: max 5 change-test cycles per inner session (edits, not cycles, unless `--no-batch` is set); max 10 total across all outer review cycles.
5. **Review and close gaps**: behavior preservation, goal achievement, no new smells, no unintended API surface changes; rerun targeted tests after fixes.
6. **Quality stack**, in this order:
   - a. available ruff/mypy checks
   - b. full test suite (parallel via pytest-xdist when available) — the final gate after the loop (the repository's own test command when the quality stack is unavailable), rerun in full after any later fix, max 3 gate iterations; a green full suite is the last test evidence
   - c. optional Codemap blast-radius check
   - d. one bounded independent implementation challenge; iterative review only when explicitly requested.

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

> [!NOTE]
>
> **Checkpoint**: creates `.developments/<timestamp>/checkpoint.md` after each step as run evidence. A new invocation starts fresh; it does not resume from an untagged checkpoint.

See also: [Develop — how it works](how-it-works.md) · [Develop — debug, review, setup](debug-review-setup.md) · [Develop — workflows](workflows.md) · [Develop — configuration](configuration.md) · [Develop — troubleshooting](troubleshooting.md) · [Develop — reference](reference.md)
