# Develop — debug, review, setup

[📖 Develop README](../README.md)

Reference for `/develop:debug`, `/develop:review` and `/develop:setup`. Run `/develop:setup` once after install; `debug` and `review` are there when you need them.

## Skills reference

| Skill | Use when |
| -- | -- |
| `/develop:debug` | Symptom without confirmed root cause |
| `/develop:review` | Reviewing own changes before committing; structured feedback on local files |
| `/develop:setup` | After installing develop on a new machine, or after upgrading it |

______________________________________________________________________

<a id="develop-debug"></a>

### `/develop:debug`

| At a glance |  |
| -- | -- |
| Purpose | Investigation-first debugging. Gathers all signals, traces failure path, forms single confirmed root-cause hypothesis, writes diagnosis file, hands off to `/develop:fix`. |
| When to use | symptom without confirmed root cause; bug mysterious enough to warrant structured investigation before fixing. |
| Produces | Diagnosis file at `.plans/active/debug_<slug>.md` |

Not for:

- Production incidents without CI run ID or traceback — use `/foundry:investigate` (requires `foundry` plugin).
- `.claude/` config issues — use `/foundry:audit` (requires `foundry` plugin).
- CI-only failures ARE supported — pass `--ci-run <run-id or URL>`.

**Invocation**:

```text
/develop:debug "<symptom description>"
/develop:debug 88                                   # GitHub issue number
/develop:debug 88 --repo owner/upstream-repo        # issue on upstream repo (fork workflow)
/develop:debug "<symptom>" --team                   # parallel hypothesis investigation
```

**Flags**:

| Flag | Description |
| -- | -- |
| `--issue <N>` | Force issue mode — fetch GitHub issue `<N>` instead of inferring mode from a bare numeric argument. Value form only; `--issue=123` is not supported by design (mode-detect matches the bare token). |
| `--repo <owner/repo>` | Route issue fetch to upstream repo. Use when working in fork and issue on original repo (e.g. `--repo owner/my-project`). |
| `--team` | Spawn 2-3 `foundry:sw-engineer` teammates, each investigating distinct root-cause hypothesis independently (read-only: they share your working tree, so no tracked-file edits or `git stash`/`checkout`/`reset`/`restore`; probes run in a temp copy or the run directory). Use when root cause unclear after initial analysis, or failure spans 3+ modules |
| `--worktree` | Run the investigation in an isolated git worktree (base: HEAD) so reproduction attempts never touch main sources. Diagnosis file is written to the **main tree** so `/develop:fix` can read it. |
| `--ci-run <id-or-url>` | Fetch CI failure logs via `gh run view <id> --log-failed` instead of running pytest locally. Accepts bare run ID or any GitHub Actions URL (`/actions/runs/<id>` or `/actions/runs/<id>/jobs/<job>`). Use for CI-only failures, no local repro. |
| `--codemap` | Require Codemap and an index; stop when unavailable |
| `--no-codemap` | Disable codemap even if available |
| `--no-challenge` | Skip challenger adversarial gate entirely |
| `--challenge` | Accepted for compatibility; no effect, since the challenger runs at every size unless `--no-challenge` |
| `--keep "<items>"` | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill |

**Workflow**:

1. **Understand the symptom** (`foundry:sw-engineer`): reads full tracebacks, recent git changes near failing code, traces call path entry point → failure site. GitHub issue number → fetches full issue + comments (upstream if `--repo`).
2. **Pattern analysis**: finds 2-3 similar working code paths, compares exhaustively against broken path — input, environment, call order, conditional branches, None/empty guards. Appends hypothesis events to the session-scoped temp ledger with `append_ledger.py --run-root "${TMPDIR:-/tmp}"` to authorize its location explicitly.
3. **Hypothesis and gate**: states root cause explicitly with supporting + contradicting evidence and confidence (high / medium / low). Presents hypothesis, waits for confirmation before proceeding. Low confidence → targeted probe (minimal script, added assertion) for missing signal. Codemap enabled → one-time `test-impact` query on confirmed suspect module/function.
4. **Hand off to fix**: writes diagnosis file to `.plans/active/debug_<slug>.md`, adding `-2`, `-3`, etc. when the name exists, and emits `-> /develop:fix --diagnosis <path>`.
   - The `## Reproduction` section carries the exact test node/path, runner exit, issue ref, repository override and issue/symptom mode so fix can reuse an existing reproduction test.
   - The diagnosis pre-answers root-cause analysis; fix still verifies the regression gate.
   - `## Test Impact (codemap-py)` carries raw results and the index timestamp: fix reuses them only for a module-level target with changes confined to that module and a matching fresh index; other scopes query again.

> [!IMPORTANT]
>
> **Debug is investigation-only** — no code changes. Fix happens in separate auditable session with own regression test gate.

Debug:

- Prints its hypothesis-ledger and staging paths.
- Preserves the evidence report across compaction.
- Keeps the chosen diagnosis path when Step 4 resumes.
- A missing staged record or evidence report stops the handoff for recovery.

**Realistic example**:

```text
/develop:debug "intermittent timeout on /api/predict under load"
# -> /develop:fix --diagnosis .plans/active/debug_intermittent-timeout-api-predict.md
```

**Team mode**: teammates independently investigate competing hypotheses, lead facilitates cross-challenge, synthesises consensus before handing off to fix.

______________________________________________________________________

<a id="develop-review"></a>

### `/develop:review`

| At a glance |  |
| -- | -- |
| Purpose | Review local Python files or your branch's changes across architecture, tests, performance, docs, static analysis, security, and API design. No GitHub PR is required. |
| Use when | reviewing own changes before committing; structured feedback on local files; closing quality gaps before PR. |
| Not for | GitHub PR review — use `/oss:review <PR#>` (requires `oss` plugin); implementation work — use `/develop:feature` or `/develop:fix`. |
| Produces | `.reports/develop-review/<timestamp>/review-report.md` |

Reviews:

- Assess material improvement claims against revision-bound tests or measurements.
- Distinguish supplied evidence from independent reproduction.
- Treat unresolved shared-hardware noise as inconclusive rather than proof of a gain or regression.

**Execution architecture** — animated diagram of fans, joins and gates.

![/develop:review execution architecture: fans, joins and gates (animated)](../assets/images/review-arch.svg)

Dimensions and units:

- The classifier selects relevant dimensions, which fold into spawn units (performance+architecture share one agent, docs+lint share another; each merged unit still writes one findings file per dimension).
- The default fan-out is capped at three units, and `--full` runs every selected unit.
- Test gaps default to `[low]`; `[medium]` requires a changed public entry point (or a reviewed one for file/directory targets) with zero tests exercising it, and never exceeds `[medium]`.
- Root-cause merges preserve each candidate’s validated severity and section; resolve uses the group’s highest severity and required-work routing when the `oss` plugin is available.

**PR numbers**: a bare PR number (`/develop:review 42` or `#42`, with or without flags beside it) is detected after flag parsing.

- With `oss` installed, the skill offers to run `/oss:review 42` instead; without it, it asks for a local path to review.
- A file or directory named like a number (`42.py`, or an existing `42`) is reviewed as a path.

**Severity checklist**: review agents and the consolidator apply the severity anchors, consolidation rules and suppressions in `skills/review/templates/review-checklist.md`, shipped with `develop`; no other plugin is needed for them.

> [!NOTE]
>
> **Scope**: Python source only. Non-Python files (YAML, Dockerfile, JSON, shell scripts) flagged in report header as "not reviewed" but presence noted — dependency/config changes can silently break reviewed Python code.

**Report header and ratings**:

- The saved header retains `develop-review` and includes `Title` so the report-delivery hook accepts the shipped template.
- Review output preserves its aggregate prose summary, verdict, confidence and detailed findings.
- Each reviewer's compact handoff includes its scoped source rating, rationale, readiness reason and inspected coverage, so consolidation retains the basis for the judgment.
- The header table adds `Reviewers: Software engineer [3], QA specialist [2], Documentation reviewer [1].`
  - Each rating appears in square brackets after the role name (`Software engineer [3]`).
  - Its legend appears immediately below: 1 = Approve · 2 = Minor changes · 3 = Major revision · 4 = Insufficient, but a good initiative · 5 = Block.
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

| Flag | Description |
| -- | -- |
| `--no-challenge` | Skip challenger adversarial gate |
| `--challenge` | Accepted for compatibility; no effect, since the challenger runs at every diff size unless `--no-challenge` is passed |
| `--codemap` | Require Codemap and an index; stop when unavailable |
| `--no-codemap` | Disable codemap even if available |
| `--worktree` | Run the review in an isolated git worktree (base: HEAD) so no agent can mutate main sources. Report is written to the **main tree**; reviews the committed part of the branch only. Uncommitted changes are not visible; with nothing ahead of the default branch, or no default branch, it takes the last commit (warned). |
| `--full` | Run every spawn unit selected by classification instead of the default top-three-unit cap |
| `--keep "<items>"` | Append items to compaction contract preserve field — keeps key context if auto-compaction fires mid-skill |

**Stops and warnings from target resolution**:

| Output | When | Effect |
| -- | -- | -- |
| `! Cannot review the branch: <reason>` | no path given and git cannot compare with the default branch | stops |
| `! Cannot list the branch diff` | `git diff` failed or timed out and no path was given | stops |
| `! Review target not found: <path>` | the path does not exist | stops |
| `! Diff contains non-Python files only.` | nothing Python in scope | stops |
| `! Cannot stage review scope: <error>` | the scope file cannot be written | stops |
| `⚠ no default branch found` | nothing names a default branch | reviews uncommitted changes (`--worktree`: last commit) |
| `⚠ nothing ahead of <branch>` | `--worktree` and no commits ahead | reviews the last commit |
| `⚠ upstream has no readable default (git remote set-head upstream -a)` | an `upstream` remote exists but another ref was compared | continues, names that ref |
| `⚠ dependency changes detected` | dependency files changed | continues; not reviewed |
| `⚠ container config changes detected` | container files changed | continues; not reviewed |
| `⚠ diff contains only test files (tests/)` | only tests changed | continues |

**Workflow**:

1. **Identify scope**: collects Python files from the path, or from every branch commit since the default branch plus uncommitted changes, and names the branch compared with.
   - The default branch resolves as `upstream` before `origin`, each remote's `HEAD` then `init.defaultBranch`/`main`/`master`; unpushed commits on a local default branch count.
   - Nothing ahead or no default branch (warned): the working-tree diff.
   - Stops when git cannot compare with the default branch.
   - Classifies diff FIX / REFACTOR / FEATURE / CHORE / MIXED.
   - Run-record commands use the normal Bash permission flow.
   - Review depth follows the code path, not the diff size: with Codemap, every changed function's transitive callers set an `Impact:` tier.
   - `FULL` means the change reaches a public function outside tests and leaf modules (visualization, plotting, examples, docs). `LIGHT` means it stays off that path.
     - A stale or mismatched index, a failed query or malformed change or caller data yields `FULL` with the cause shown under `Impact:`.
     - `conftest.py`, `docs/conf.py`, setup/release/build entrypoints and `scripts/` always receive `FULL`.
   - A FIX skips `foundry:perf-optimizer` + `foundry:solution-architect` only at `LIGHT`; CHORE skips `foundry:qa-specialist`, `foundry:perf-optimizer`, `foundry:solution-architect`.
   - `foundry:challenger` runs at every diff size, and the review never collapses to the orchestrator alone.
2. **Codex co-review** (if `bridge@borda-ai-rig` is installed and enabled): synchronous foreground adversarial review with `--timeout-seconds 230` seeds pre-flagged issues for specialist agents.
   - Bridge may write its own scratch task file; the parent saves the returned findings in `codex.md`.
   - A co-review that fails because the peer is out of credits (incident fault `quota-exhausted`) is saved as `codex-blocked:quota`, and the challenger then skips its own Codex cross-check.
   - When the challenger's own Codex cross-check meets the same fault, it is saved the same way, so a Step 4 challenger verifier skips Codex too.
   - An oversized Git diff can be partitioned within the admitted scope. Explicit files and directories use one call.
   - The report lists omitted paths and groups, takes the lowest score only when all expected groups in a multi-wave run qualify, and names the cause and gaps for unscored replies.
   - Review keeps the original bridge replies and lineup across resume.
   - Unrecoverable evidence is named with its closing check under incomplete Readiness.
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

| Validation at a glance |  |
| -- | -- |
| Artifact | Version-one `review-validation.json` |
| Verdict scale | 1 = Approve · 2 = Minor changes · 3 = Major revision · 4 = Insufficient, but a good initiative · 5 = Block |
| Verdict basis | Final finding IDs, impact and repair scope; counts, CI status and reviewer votes do not set it |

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

> [!WARNING]
>
> Review agents cannot edit source, run fixers, install dependencies or execute reviewed code, examples or tests.

- Installed static analyzers and dependency audits may run within existing authorization with caches and temporary files confined to the run directory.
- The CI field reports actual parent-supplied CI evidence, otherwise `N/A (no CI evidence supplied)`; static checks and any authorized parent validation are identified separately.
- Actual runtime authorization/capability boundaries are recorded, and feasible unfinished parent checks mean incomplete.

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

| At a glance |  |
| -- | -- |
| Purpose | Deliver this plugin's `rules/*.md` into Claude's user-level rule namespace. Maintenance command, not part of any development workflow. |
| When to use | after installing develop on a new machine, or after upgrading it. |
| Automatic | `make sync-claude` runs it automatically for every installed managed plugin that ships a setup skill, so a normal sync needs no manual step. |

> [!IMPORTANT]
>
> Invoke `/develop:setup` explicitly: it is a user-only maintenance command, never an automatically selected development step. Setup probes the bare `python` command only (no `python3` or `py -3` fallback), because every later step runs bare `python`.

**Invocation**:

```text
/develop:setup            # interactive — asks before replacing anything it does not own
/develop:setup --approve  # non-interactive — replaces conflicting links, preserves real user files; used by make sync-claude
```

Each rule installs as a symlink at `~/.claude/rules/develop-<source-name>.md`.

The `develop-` prefix keeps the flat rule namespace collision-free — four plugins ship a `rules/quality-gates.md`.

Because all four then load into every session, setup installs only one variant at `develop-quality-gates.md`:

- When a foundry-owned `foundry-quality-gates.md` carrying the loop trigger and Codex quota stop is already delivered, it links `rules/quality-gates-delta.md` — this plugin's review-loop scope and output-routing sections only, with every shared obligation read from foundry's copy.
- Otherwise it links the complete `rules/quality-gates.md`, so a standalone install loses no rule.

The form is chosen on each run: after foundry's rules are first delivered, upgraded, removed or downgraded, re-run `/develop:setup` so the link switches form.

A filename prefix does not change how Claude loads a rule or how its `paths:` frontmatter matches (verified against Claude Code 2.1.220).

How rules are delivered:

- Rules are symlinked, not copied: Claude loads rules at session start, so a symlink serves the installed version after every upgrade, while a copy would silently serve stale content forever.
- Before installing any link, setup checks every source rule: at most 1 MiB, valid UTF-8, no ASCII control characters except tabs and line endings, a `#` Markdown heading, and closed frontmatter when present.
  - Invalid content returns a coded `RULE_*` error with exit 1; no rule is installed or pruned.
  - This structural check does not authenticate arbitrary prose.
- Setup delivers only this plugin's own rules — each plugin installs independently, and shipping a sibling's rules would break standalone installation and couple releases.
  - The delta variant keeps that true: it only points at foundry's copy for the shared obligations rather than delivering it.
- Loading all four complete `quality-gates.md` copies at once cost 51,274 B of context on every turn.
- Links this plugin provably owns are refreshed or removed: the existing target must resolve under the current plugin root or under the same install-cache lineage.
  - Conflicting links into another marketplace, a source checkout, or a dotfiles tree are reported and left alone unless you approve replacing them; `--approve` replaces these links non-interactively.
  - Real user files are preserved even with `--approve`; replacing one requires an explicit choice, passed as `--replace-user-files`, and creates a sibling `<destination>.bak-<timestamp>` backup first.

What the shipped quality-gates rule requires:

- For user-visible changes in a repository with a changelog, the lead records the intent as a `- TODO:` entry when the plan is known, switches it to `- WIP:` when implementation starts and finalizes it after verification.
- Review static content in the diff or run its consumer. Do not add tests or hooks that only check for literal text or keys visible in the diff.
- For explicitly requested iterative independent review/fix loops, the quality-gates rule requires the local `_full/adversarial-loop.md` procedure, including first-pass coverage, invariant and sibling-route closure checks, and separate known-invariant/new finding weight. One bounded independent challenge does not automatically start that loop.
- Confidence describes the correctness of the delivered result and how it was produced and checked within scope. Report completion separately; a high score does not pass an unmet gate.

See also: [Develop — how it works](how-it-works.md) · [Develop — plan, feature, fix, refactor](plan-and-build.md) · [Develop — workflows](workflows.md) · [Develop — configuration](configuration.md) · [Develop — troubleshooting](troubleshooting.md) · [Develop — reference](reference.md)
