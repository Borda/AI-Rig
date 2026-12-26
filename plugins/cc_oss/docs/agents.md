# OSS — agents reference

[📖 OSS README](../README.md)

The four oss agents, which are specialist helpers the skills call on: two you can use directly, two internal to `/oss:analyse vitality`.

| At a glance |  |
| -- | -- |
| Covers | `gh-scraper`, `repo-warden`, `oss:shepherd`, `oss:cicd-steward` |
| Related | [/oss:analyse](analyse.md) · [setup and configuration](configuration.md) |

______________________________________________________________________

<a id="-agents-reference"></a>

## 🤖 Agents reference

The agent table lives in the [README](../README.md#agents); each card below expands one row.

### gh-scraper

| Item | Detail |
| -- | -- |
| Model | `haiku` |
| Invocation | Internal — spawned by vitality Step 1 only |
| Produces | `raw-data-{owner}-{repo}-{date}.jsonl`, consumed by `oss:repo-warden` |

**Role:** Raw GitHub data fetcher for `/oss:analyse vitality`.

- Fetches all GitHub API data (REST + GraphQL) in two sequential groups with parallel calls inside each and writes the raw JSONL consumed by `oss:repo-warden`.
- Reads `GH_OWNER`, `GH_REPO` and `DATA_FILE` from the caller's `analyse-gh-owner`, `analyse-gh-repo` and `vitality-data-file` session sentinels, never prompt assignments.
- Internal — spawned by vitality Step 1 only.

**Model:** `haiku` (mechanical data collection; every fetch, the assembly and the coverage check are `bin/` scripts it runs verbatim)

**What gh-scraper does:**

- Runs all independent fetches in parallel (Group 1), then Group 2 on the repository's real default branch: README, CONTRIBUTING and SECURITY (root, `.github/` or `docs/`), the changelog's dated headings, workflow files, CODEOWNERS, branch protection flag and CI runs.
- Scopes lists to what scoring reads: closed issues and PRs since the 30-day cutoff (truncated lists are flagged as lower bounds; GitHub search returns at most 1000 issues), one page of 100 completed default-branch CI runs, and the `archived` flag.
- Assembles `raw-data-{owner}-{repo}-{date}.jsonl` with one record per dataset, truncation flags, `"403"` for unreadable security alerts and `202_pending` for contributor stats GitHub is still computing (no retry). Admin-only branch protection is expected to be absent and never lowers confidence.
- Checks the file against the expected dataset list: a missing required dataset returns `status: "partial"` with `missing_required` and confidence capped at 0.70.

**What gh-scraper does NOT do:**

- Non-fetch requests run no commands and return only the error envelope. Missing, empty or unsubstituted `GH_OWNER`, `GH_REPO` or `DATA_FILE` sentinel values return only the setup error envelope before authentication, API calls or output writes.
- Axis scoring → `oss:repo-warden`
- Report generation, terminal output, adversarial review → `oss:analyse vitality` Steps 4–7
- Direct user invocation — always spawned by the vitality skill

______________________________________________________________________

### repo-warden

| Item | Detail |
| -- | -- |
| Model | `haiku` |
| Invocation | Spawned 3× in parallel by vitality Step 2 — not for direct user invocation |
| Produces | `partial-{group}-{owner}-{repo}-{ts}.json` for vitality Step 3 assembly |

**Role:** Axis scorer for `/oss:analyse vitality`.

Reads pre-fetched raw JSONL from `oss:gh-scraper`, scores its assigned group of vitality axes per the scoring rubric, and writes a partial scores JSON for assembly.

Spawned 3× in parallel by vitality Step 2 — not for direct user invocation.

**Model:** `haiku` (copies the extractor-computed band, score and confidence, then writes the signal and notes)

**What repo-warden does:**

- Scores one literal prompt `AXIS_GROUP` (A: Axes 1,2,5,6 / B: Axes 4,7,8 / C: Axes 3,9).
  - Reads `DATA_FILE`, `GH_OWNER`, `GH_REPO` and the group's `PARTIAL_FILE` from the caller's `vitality-data-file`, `vitality-gh-owner`, `vitality-gh-repo` and `vitality-partial-a/b/c` session sentinels.
  - Prompt assignments never override these values.
- Extracts metrics with `vitality_extract.py` (counts, dates, presence flags, ratios, bot filtering, and a met / unmet / indeterminate state per checkpoint).
  - The extractor also computes each axis's band, in-band score and confidence, which repo-warden copies — two scorer models on the same data report the same numbers.
  - It never opens the multi-megabyte JSONL directly.
- Checkpoint axes score strictly: an unconfirmable checkpoint counts as unmet and its upper bound goes in the notes.
- Band-only axes put a boundary value in the better band, compared on unrounded metrics.
- Axis 9 (Trajectory) is capped at the band maximum in 🟡/🔴 (🟡 6, 🔴 3).
- CI test-step and security-scan detection counts only recognised test runners/scanners (tox, nox, hatch, npm/yarn/pnpm test, `python -m unittest`, `make test`; zizmor, osv-scanner, gitleaks, trufflehog, pip-audit and similar) — never lint, docs, typing, build, publish or report environments.
- The Axis 2 ⛔ abandonment override needs an archived repository or an explicit discontinuation statement about the repository itself (README banner, description, or the repo name as sentence subject) — never a bare keyword or a statement about something else (a branch, module, feature or flag).
- Axis 8 without Dependabot alert access: partial score from config signals, capped at the 🟡 maximum 6, confidence 0.4. Axis 3 without contributor stats: bus factor = distinct non-bot `commits_50` authors capped at 3, confidence 0.5.
- Writes `partial-{group}-{owner}-{repo}-{ts}.json` for vitality Step 3 assembly.

**What repo-warden does NOT do:**

- Off-shape requests (missing or unsubstituted literal `AXIS_GROUP=A|B|C`, missing/empty/unsubstituted session inputs, or the `vitality-data-file` sentinel not naming an existing raw JSONL) stop with only a `declined` envelope and the reason; vitality surfaces it and stops before assembly
- Raw data fetching → `oss:gh-scraper`
- Report generation, terminal output, adversarial review → `oss:analyse vitality` Steps 4–7
- Direct user invocation — always spawned by the vitality skill

______________________________________________________________________

<a id="oss-shepherd"></a>

### oss:shepherd

| Item | Detail |
| -- | -- |
| Model | sonnet |
| Use when | Drafting PR replies, issue responses, release notes, changelog entries or migration guides |
| NOT for | Docstrings, CI configuration or implementation code |

**Role:** Public voice of the project.

- Owns all external-facing communication — PR replies, issue responses, release notes, changelog entries, migration guides.
- Never writes implementation code.
- When severity tiers overlap, picks the lower tier and names the trigger that would raise it.

**Model:** sonnet

**Tools:** includes `Skill`, used to invoke the `humanizer` skill; drafts stay draft-only and any GitHub write needs the user's approval (`gh-write`, `gh-run` or `gh-api`).

**When to use shepherd directly:**

```bash
use shepherd to draft a response for issue #88, citing the contributing guide
use shepherd to review this changelog entry for tone before I post it
use shepherd to write a migration guide for the v3.0 breaking changes
```

**What shepherd does:**

<!-- policy-sibling: plugins/cc_oss/agents/shepherd.md, plugins/cc_oss/skills/_shared/semver-rules.md, plugins/cc_oss/README.md -->

- **Triage recommendations:** Classifies issues into seven archetypes (bug confirmed, feature request, question/support, duplicate, stale, out of scope, breaking change), drafts a response fitting each; thread triage reports and conversation analysis route to `/oss:analyse`
- **Close-scenario replies:** Seven close archetypes — fixed in release, fixed on `develop`, superseded by architecture change, external/wrong repo, self-resolved/stale, keep open + relabel, superseded PR
- **PR review response:**
  - Drafts from a supplied `/oss:analyse` thread report or `/oss:review` report, preserving findings and uncertainty.
  - Two-part format — leads with what is genuinely good, then specific actionable asks with line references; never adversarial.
  - Without a report, returns only the normal envelope with `status: "blocked"` and a one-line reason naming the report needed; never asks a prose question or drafts code-level feedback.
- **SemVer validation:** Uses the supplied report for PR feedback, flags an incorrect bump type and breaking changes in a report block — code diff review routes to `/oss:review`; the invoking skill or human decides whether to act before release
- **Release pipeline:** Writes release notes, changelog entries, migration guides in consistent project voice
- **Deprecation lifecycle:** Works with `pyDeprecate`; tracks deprecated APIs, writes migration guides, flags deprecation → warning → removal timeline violations

**What shepherd does NOT do:**

- Inline docstrings or API reference docs → use `foundry:doc-scribe`
- CI pipeline configuration or GitHub Actions YAML structure for publish/release workflows → use `oss:cicd-steward`
- Implementation code of any kind

**Voice principles:**

- Lead with what's good.
- Treat contributors as partners, never supplicants.
- Cite specific conventions (contributing guide, coding style) when asking for changes.
- Never adversarial or dismissive of effort.

______________________________________________________________________

<a id="oss-cicd-steward"></a>

### oss:cicd-steward

| Item | Detail |
| -- | -- |
| Model | Sonnet |
| Use when | Diagnosing or optimising GitHub Actions workflows |
| NOT for | Lint rule selection, PyPI release management or contributor communication |

**Role:** GitHub Actions health specialist.

- Owns CI configuration quality: workflow topology, runner strategy, caching, branch protections, flaky test detection.
- Reports `ubuntu-latest` drift only when the prompt names runner reproducibility.

**Model:** Sonnet (fast iteration on workflow YAML)

**When to use cicd-steward directly:**

```bash
use cicd-steward to reduce the build time in .github/workflows/ci.yml
use cicd-steward to diagnose the failing test matrix on PR #72
use cicd-steward to add SHA pinning to all actions in the workflow
```

**What cicd-steward does:**

- Diagnoses CI failures by failure type (linting, type errors, test failures, import errors, timeouts, OOM)
- Audits GitHub Actions workflow files for antipatterns (unpinned actions, missing concurrency groups, broken caching, wrong parallelism)
- Optimises build time toward targets: unit tests < 5 min, full CI < 15 min
- Enforces cache hit rate > 80% using `astral-sh/setup-uv` with `uv.lock`-keyed caching
- Detects + quarantines flaky tests (target: 0% flakiness)
- Configures test matrices, reusable workflows, nightly upstream CI, performance regression benchmarks

**SHA pinning enforcement** (flagged as primary findings):

| Severity | Pattern | Example |
| -- | -- | -- |
| Critical | Branch/named refs | `uses: actions/checkout@main` |
| High | Mutable version tags | `uses: actions/checkout@v4` |
| Compliant | Full 40-char SHA | `uses: actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683` |

> [!WARNING]
>
> Short SHAs (fewer than 40 hex chars) are treated as unpinned — they can collide and are not cryptographically safe.

**What cicd-steward does NOT do:**

- ruff/mypy rule selection or `.pre-commit-config.yaml` authoring → use `foundry:linting-expert` (IS for CI workflow steps that invoke pre-commit, e.g. `pre-commit/action@SHA`)
- PyPI release management, release notes, CHANGELOG entries, contributor communication → use `oss:shepherd`
- PyPI project registration, OIDC trusted publisher setup on pypi.org dashboard, GitHub environment configuration → use `oss:shepherd`

**Health targets:**

| Metric | Target |
| -- | -- |
| Main branch | Green 100% of the time |
| Unit test suite | < 5 minutes |
| Full CI | < 15 minutes |
| Cache hit rate | > 80% |
| Flaky tests | 0% — any flaky test is quarantined immediately |

See also: [OSS — /oss:analyse](analyse.md) · [OSS — /oss:review](review.md) · [OSS — /oss:resolve](resolve.md) · [OSS — /oss:release](release.md) · [OSS — setup and configuration](configuration.md) · [OSS — troubleshooting](troubleshooting.md)
