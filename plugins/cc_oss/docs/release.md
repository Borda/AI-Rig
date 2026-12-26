# OSS — /oss:release

[📖 OSS README](../README.md)

Reference for `/oss:release`, which prepares release notes, changelog, migration guide, readiness audit and demo notebook from the actual diff. It prepares artifacts only; you decide when and what to publish.

| At a glance |  |
| -- | -- |
| Covers | Release notes, changelog, migration guide, readiness audit, demo notebook |
| Related | [/oss:analyse](analyse.md) · [troubleshooting](troubleshooting.md) |

## Skills reference

______________________________________________________________________

<a id="oss-release"></a>

### /oss:release

Release communication and readiness pipeline with four modes: notes, prepare, audit, and demo.

| Item | Detail |
| -- | -- |
| Use when | Preparing release artifacts or auditing readiness before a human tags or publishes |
| Invocation | `/oss:release notes`, `/oss:release prepare v2.1.0`, `/oss:release audit` or `/oss:release demo` |
| Produces | `releases/<version>/` artifacts for `prepare`; `.temp/` files for individual modes |

**Execution architecture** — animated diagram of fans, joins and gates.

![/oss:release execution architecture: fans, joins and gates (animated)](../assets/images/release-arch.svg)

**Purpose:** Prepare release artifacts from a verified change range and audit readiness before a human tags or publishes the release.

**Invocation:**

```text
/oss:release notes v1.2->HEAD                       # release notes from range
/oss:release notes --changelog                      # notes + CHANGELOG.md entry
/oss:release notes --summary                        # notes + internal summary
/oss:release notes v1.2->v2.0 --migration           # notes + migration guide
/oss:release notes --changelog --summary --migration  # all four outputs
/oss:release notes --append                         # integrate newly-landed commits into existing artifacts
/oss:release prepare v2.1.0                         # full pipeline: audit → all artifacts
/oss:release audit                                  # readiness check; does not tag or publish
/oss:release demo                                   # story-telling notebook for the release
/oss:release demo v1.2->v2.0                        # demo scoped to explicit range
```

**Range notation:** `v1->v2` (e.g. `v1.2->v2.0`). Omit range → defaults to `last-tag..HEAD`.

- When newer stable tags exist off the branch's ancestry (patch releases cut from a maintenance branch such as `release/latest`), commits they already shipped are detected by patch equivalence.
  - Those commits are left out of notes, counts, contributors and breaking-change checks.
  - Commits matched only by PR number are kept and flagged for verification.
- Pre-release tags (`rcN`, `devN`, `alphaN`, `betaN`) are excluded from tag detection automatically.

**PR discovery recovery:**

- It uses UTC-bounded search dates.
- Capped or failed recovery remains a visible Confidence Gap for `notes` and `prepare`.
- Associated PRs missing from the bounded list have their bodies fetched before classification.
- Promoted breaking changes require an inline waiver approval before downstream artifacts are written.

**Modes and flags:**

| Mode / Flag | What it produces |
| -- | -- |
| `notes` | Release notes (`DRAFT.md`, ending with a drafted-by line unless `AI_RIG_FOOTER=off`); add flags for extra outputs |
| `--changelog` | CHANGELOG.md entry (no shepherd review) |
| `--summary` | Internal summary saved to `.temp/` |
| `--migration` | Migration guide for breaking, deprecated and removed items, each with a before/after snippet, saved to `.temp/` (shepherd review) |
| `--append` | Rerun the pipeline scoped to newly-landed commits; integrate results into existing artifacts instead of a full regenerate |
| `prepare` | Full pipeline: audit → project `CHANGELOG.md` entry plus `HIGHLIGHTS.md`, `MIGRATION.md`, `SUMMARY.md`, `DRAFT.md` (ending with a drafted-by line), `demo.py` (closing drafted-by cell), and `waived-changes.md` under `releases/<version>/`. More below. |
| `audit` | Readiness checklist: tests green, changelog present, version bumped, no uncommitted changes, no docs still calling shipped work unreleased (blocker), doc proportionality for new features, upstream `/oss:review` verdict (coverage row; its findings are classed by scope), changelog scope check, a check that could not be run reported incomplete instead of passed, Codex adversarial pass (if `bridge` plugin installed). More below. |
| `demo` | Story-telling jupytext notebook (`demo.py`) highlighting the most significant contributions, following the repo-wide notebook standard in `skills/_shared/notebook-style.md`; ends with a drafted-by cell unless `AI_RIG_FOOTER=off` |

Details for the longer modes:

- **`prepare`**: After the changelog, asks you to waive or stops if any doc still reads as unreleased.
- **`audit`**
  - The Codex pass and the checks run beside change gathering and join before the verdict.
  - The changelog is reported on, never edited.

**What each mode does:**

| Primitive | `notes` | `prepare` | `audit` | `demo` |
| -- | -- | -- | -- | -- |
| Read git log + PRs | full | diff | full | full |
| Classify changes | ✓ | ✓ | - | ✓ |
| Explore codebase | full | diff | full | diff |
| Shepherd voice review | ✓ | ✓ | - | - |
| DRAFT.md | write | write | - | - |
| CHANGELOG.md | `--changelog` | write | - | - |
| SUMMARY.md | `--summary` | write | - | - |
| MIGRATION.md | `--migration` | write¹ | - | - |
| HIGHLIGHTS.md | - | write | - | - |
| waived-changes.md | - | write | - | - |
| demo.py | - | write² | - | write² |
| Release mode (informational, never blocking) | - | ✓ | ✓ | - |
| Working tree | - | ✓ | ✓ | - |
| CI status | - | ✓ | ✓ | - |
| Open issues / PRs | - | ✓ | ✓ | - |
| Docs alignment | - | diff | full | - |
| Version consistency | - | ✓ | ✓ | - |
| CVEs | - | ✓ | ✓ | - |
| Upstream review verdict | - | ✓ | ✓ | - |
| Codex adversarial pass | - | ✓ | ✓ | - |

Flag mark = output produced only when flag passed. ¹ Full guide when breaking changes detected; single-line stub otherwise. ² Jupytext percent-format Python script with `# %%` code cells and `# %% [markdown]` narrative cells; self-contained with references to additional resources.

**Dependency CVEs.** Release audit and prepare automatically run an installed `pip-audit` against shipped dependencies.

- They check `PATH`, the current Python and user scripts directories, configured uv and pipx tool directories, `~/.local/bin` and the isolated Python package.
- Only a missing scanner prompts for installation.
- A failed scan remains visible in the report.

**Audit overlap.** `audit` and the first phase of `prepare` pin the release range, then start change gathering, the Codex adversarial waves and the readiness checks together.

- Even on an early stop, the verdict waits for every spawned agent to return or reach its deadline.
- Python deprecation markers, scheduled-symbol definitions and Codex source reads use the pinned end commit.
- The readiness checks identify checkout evidence and pinned range attribution separately.
- Both modes recheck HEAD after their last write and at early stops, and `prepare` carries a moved-HEAD warning into its final reply.
- A repository with no Git remote can finish with the GitHub checks marked not applicable.
- A known PR is matched by its repository URL and number.
- A review the audit cannot read leaves readiness incomplete.
- An unresolved removal version warns without blocking.
- Gather, changelog audit, Codex and draft review files belong to their invocation, and each draft review round writes its own findings.
- A stopped Codex pass is reported as incomplete, and a provider stop prevents further Codex calls in that run.
- `prepare` reuses accepted gather evidence and reruns the off-scope check if it rebuilds proposals for the changelog it will stamp.
  - Only verified prior shipment makes an off-scope row critical.

**Finding scope.** Every release finding is classed by its relation to this release, never by who found it (readiness check, scanner, upstream review, Codex pass or draft reviewer):

- **Release scope** covers findings introduced or affected by the pinned range, or affecting what the release ships or claims (notes, changelog, migration guide, version stamps, packaged files, CI and working-tree state).
  - A finding whose origin is not proven counts here.
  - Each one, at any severity, must be resolved before the release is ready, unless you waive it by explicitly answering a question in that run that names it; the report quotes your answer beside the finding.
  - This finding waiver is separate from the `waived-changes.md` ledger of excluded change claims.
- **Pre-existing** findings were present at the published baseline, are untouched by the range and do not affect what ships or claims.
  - They never block and never change the verdict; the report lists them under `Deferred pre-existing findings` for a later session.
  - One explicit exception: a CVE in a shipped dependency counts as pre-existing only when the range starts at a stable release tag and the release changes no dependency (declared runtime requirements per extra and, with a `uv.lock`, every locked package identical at the tag, the release head and the checkout; the project's own version ignored; no difference in `poetry.lock`, `requirements*.txt`, `requirements/*.txt` or `setup.cfg` between the tag, the head and the tracked checkout).
  - Otherwise it is a release-scope finding, so a release that changes any dependency asks you about older CVEs too.
- **Required gate**: a failing `push`, pull-request or merge-queue run on the release head (or one whose event cannot be read) keeps the release not ready until it is fixed.
  - It is never offered for a waiver and never deferred, even when the failure predates the release, and it does not stop artifact writing.
  - A failing run of another event there, such as a scheduled or manual one, is a release-scope finding you can fix or waive.
  - The audit lists the head runs by commit; a head with no finished required run is a warning, not a block.
  - Failing CI runs on older commits are ordinary findings.
- Every finding gets a stable ID (`R1`, `R2`, … for release scope, `P1`, … for pre-existing), and severities are counted as critical, high, medium and low (a nit counts as low).
- `audit` never asks for a finding waiver: `READY` means every mandatory check completed and no release-scope finding is open.
- `notes` and `prepare` write their artifacts first and end with one closing question for every release-scope finding still open (`Waive` or `Stop`; `Stop` keeps the written files).
- Only what stopped a run before still asks earlier: `critical` findings before `prepare` writes anything, a critical off-scope changelog row, a doc that still reads as unreleased, and a `critical` or `high` draft-review finding that survives its rounds.
- A version not yet bumped is never asked about; it stays open until the bump step, or until you waive it by name.
- A check that could not run is reported incomplete and cannot be waived.
- Every final reply ends its findings with two rows, `Release scope` and `Pre-existing`, giving counts by severity, how many are resolved, waived, open or deferred, and the next action.
  - The upstream review and Codex rows in the readiness table report coverage only.
  - The audit lists each finding of a matching review report with its own ID, severity and class, re-checked at the pinned release head, instead of one row for the review's verdict; an unreadable findings file keeps the single verdict row.

**Boundaries**

> [!IMPORTANT]
>
> The skill does not choose or write a package version, create a git tag, or upload to PyPI/another registry; perform those project-specific steps yourself after reviewing the artifacts.

- Version consistency is checked in every flow. `notes` also classifies public breaking changes when codemap evidence is available; delegated `prepare` and `audit` use their gather classification without a codemap pass.
- Each release invocation pins its published baseline, including the maintenance-line tag when applicable, for classification, migration examples and the final review.
  - Breaking changes require verified prior public behavior and evidence it stopped working.
  - Removal also requires published deprecation evidence.
  - An unresolved baseline leaves Before claims unverified and without snippets.
  - Skipping a needed Truth check lowers confidence.
- Shepherd review applies to release notes and migration guides; CHANGELOG entries and summaries are written directly.

**Breaking-change classification in `notes` mode** (codemap-gated):

- After the truth check, each diff-derived public symbol runs through `fn-rdeps --exclude-tests`. A caller outside the symbol's top-level package proposes a move to ⚠️ Breaking Changes, with external call sites as evidence.
- The proposal needs a separate baseline check and item approval before the category or migration guide changes. Symbols with only same-package callers keep their human label.
- Requires a codemap v3 index — no index skips the phase. Partial coverage (`query_complete:false`) is labeled possibly incomplete, never treated as exhaustive.

**CHANGELOG section ordering** (strict, enforced):

```text
Added → Breaking Changes → Changed → Deprecated → Removed → Fixed → 🔒 Security
```

**Deprecation tracking:**

- Uses `pyDeprecate` for the deprecation lifecycle.
- Migration guides include a before/after table with argument mapping for all renamed/removed parameters.

**Waived changes.** Every ⚠️ Breaking Changes / ❌ Removed / rename claim is checked against `$LAST_TAG` (the last published tag). A claim found to never have shipped under the claimed name is dropped from the public artifacts and logged instead — never silently discarded.

- Reclassified or removed Breaking claims, and codemap promotions from Added/Changed to Breaking, need item-by-item approval before artifacts are written.
- A valid ❌ Removed claim stays when the old name existed at `$LAST_TAG` and is absent at `HEAD`.
- Python truth checks need the claim's exact module path; unknown paths, class methods, unmatched or unsupported forms stay inconclusive until source review.
- Each invocation gets its own `.temp/release-waived-<branch>-<date>-<suffix>` ledger. `prepare` requires it and checks its claim count against the gather result before producing `releases/<version>/waived-changes.md`; other modes leave the ledger in `.temp/`.

**`--append`** assumes an earlier `notes` run already produced `DRAFT.md` (and `CHANGELOG.md`/`SUMMARY.md`/`MIGRATION.md` when their flags were used) and reruns the pipeline for only the commits landed since then, tracked by a per-branch marker under `.temp/release-state-v2/<branch-key>/`.

- Results merge (never overwrite) into every existing artifact: DRAFT.md's Summary/Spotlights/Migration-guide/Notable-changes/Contributors, plus root-level `SUMMARY.md`/`MIGRATION.md` when their flags are set.
  - Each Notable-changes category in `DRAFT.md` is a collapsed `<details>` block with a bold summary label, so readers open only what they need.
  - A collapse guard fails closed (exit 1) against an accidental whole-file wipe.
- Purely additive — except when a commit reverts or materially changes something a prior cycle wrote: that stale entry is struck or superseded, never left beside a contradicting new one. A genuine `git revert` is resolved deterministically from a per-branch, patch-id-keyed provenance store (survives rewords, rebases and cherry-picks); a pivot with no revert commit relies on semantic judgment.
- After merging, a re-validation pass re-runs the truth check, highlight ranking, migration-doc and docs validation against the final merged content.
- Routine `--append` adds increment bullets to DRAFT.md's Summary (and a paragraph to internal SUMMARY.md), re-folds the Summary to the top five wins with a one-line `New since last draft` pointer, and re-derives the release-wide upgrade-call line.
- With no marker and no legacy state, the default `$LAST_TAG..HEAD` range and a full overwrite establish a new baseline.
- An ambiguous legacy marker, provenance file, or journal stops `notes` and `--append` before writes.
- Migration needs an explicit decision and preserves the legacy bytes.

**Notes publication safety**

- Plain `notes` and `notes --append` freeze the checked-out branch, HEAD, range endpoints and local tag refs at gather. State is keyed by the exact raw branch ref and its SHA-256, so refs that once shared a slug have separate state. A tag change anywhere in the local repository requires a fresh gather.
- Edits go to candidate copies of DRAFT.md, the changelog, provenance and the range marker; the flow seals the candidate bytes and repeats the full truth gate on the sealed set before publishing. A source change before staging or publishing stops publication; one during promotion triggers rollback to the exact original bytes.
- A per-branch journal resumes an interrupted multi-file promotion. An unknown live edit blocks recovery instead of being overwritten.
- Publication across files is not atomic: interruption can leave partial files with a pending journal. The marker publishes last, so a successful retry cannot repeat the same Summary increment.
- On POSIX, staged candidates, originals and each live replacement are synced before the journal is removed. Native Windows has no portable directory sync, so recovery from a host crash there is not guaranteed; ordinary interruption recovery still applies.

**Output location:**

- `releases/<version>/` for `prepare` artifacts (the project `CHANGELOG.md` is updated at its discovered path and linked from the release directory).
- `.temp/` for individual modes and demo on non-release branches.
- Prepare checks the selected release paths before delegated changelog editing and rechecks them before publication; linked source artifacts and linked append markers stop before writes.

See also: [OSS — /oss:analyse](analyse.md) · [OSS — /oss:review](review.md) · [OSS — /oss:resolve](resolve.md) · [OSS — agents reference](agents.md) · [OSS — setup and configuration](configuration.md) · [OSS — troubleshooting](troubleshooting.md)
