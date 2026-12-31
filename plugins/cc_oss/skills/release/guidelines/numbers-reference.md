# Numbers & Claims Reference

Source of truth for numeric limits in `release/SKILL.md`. Update when number changes — no undocumented changes.

## Numeric Limits

### PR list limit — `--limit 500`

| Field | Value |
| -- | -- |
| Location | `Gather changes` → `gh pr list` |
| Current value | `500` |
| Floor | GitHub CLI default: **30** (silent truncation) |
| Evidence | `rules/external-data.md` §GitHub CLI: "set at least 10× higher than expected"; typical release = 2–4 sprints × 10–50 PRs/sprint = 40–200 PRs |
| If insufficient | At exactly 500, retry with `--search merged:>=<UTC date of range's earliest commit>`; a still-capped or failed retry is a stated PR-discovery coverage gap. |

### Release convention scan — `--limit 5`

| Field | Value |
| -- | -- |
| Location | `Write release draft` → `gh release list` for style-matching |
| Current value | `5` |
| Evidence | 5 covers interleaved stable/LTS/minor releases; recency + sample variety without latency penalty |
| If insufficient | Bump to 10; read-only, no correctness risk |

### Latest non-prerelease tag detection — `--limit 100`

| Field | Value |
| -- | -- |
| Location | `Write release draft` → `LATEST_TAG` detection |
| Current value | `100` |
| Evidence | GitHub release API reverse-chronological; gap between stable releases exceeding `--limit` returns wrong tag silently; 100 handles repos with ≥80 pre-release tags between stable cuts |
| If insufficient | Use `gh api --paginate 'repos/{owner}/{repo}/releases'` and select the first non-prerelease match; `gh release list` has no `--paginate` flag |

### Demo execution timeout — 10 minutes (`timeout: 600000`)

| Field | Value |
| -- | -- |
| Location | `Generate release demo` and `Mode: prepare / Phase 4a` |
| Current value | `600000` ms (10 min) |
| Evidence | `rules/claude-config.md` §Bash Timeouts: P90 for test suite = 3 min → 3× = 600000 ms; demo P90 ≈ 2–3 min (model load + inference + dataset); 3× headroom = 600000 ms |
| Gate | Demo must exit 0 within 10 min; if legitimately longer, redesign to use cached weights or smaller fixture |
| If wrong | Do not reduce below 300000 (5 min); if timing out, diagnose network I/O or cold-start deps |

### Release fix packages — 4

| Field | Value |
| -- | -- |
| Location | `modes/resolve-findings.md` Start; enforced by `MAX_PACKAGES` in `bin/release_fix_plan.py` |
| Current value | `4` per resolve answer (1 on the `one-pr` route) |
| Evidence | `AskUserQuestion` takes at most 4 questions, so one call covers every push and one every PR; stays under the opus spawn ceiling of 5 |
| If insufficient | Put more findings in a package; leftovers stay open for a rerun |

### Fix PR branches offered — 2 besides the default and the release branch

| Field | Value |
| -- | -- |
| Location | `_MAX_CLOSER` in `bin/release_fix_plan.py`; the question is in `modes/audit.md` Triage |
| Current value | `2`; up to 12 more equally close branches are named in `MORE=`, any others counted |
| Evidence | `AskUserQuestion` takes at most 4 options |
| If insufficient | Nothing to raise: the question names the rest and the user types one |

### Git for release fixes — 2.36

| Field | Value |
| -- | -- |
| Location | `_GIT_VERSION` in `bin/release_fix_plan.py` |
| Current value | `2.36` |
| Evidence | First Git whose `git worktree list` takes `-z`, the only form every path survives |
| If older | No record and no fixes; the audit and the release artifacts still run (`SKILL.md` §Release record, **No record**) |

### Release fix worker deadline — `3600`

| Field | Value |
| -- | -- |
| Location | `SKILL.md` Agent wait discipline, `fix-…` rows; about the worker of another session the user is asked, whatever its age |
| Current value | `3600` s (60 min), twice the default `1800` |
| Evidence | Unmeasured: a worker edits, writes tests and runs a suite, where the default covers read-only agents |
| If wrong | Workers often `timed_out` with a sound partial result → split packages first, then raise |

## Count Guidance

Design choices — adjust when release output feels too sparse or dense.

### Highlights count — 3–5

| Field | Value |
| -- | -- |
| Location | `Identify highlights` |
| Range | 3 to 5 |
| Rationale | >5 = not highlight; \<3 = thin for non-trivial releases; range covers sparse (one breaking change) vs. dense (major version) releases |
| If wrong | Fewer than 3 for major version → expand; more than 5 → split into highlights + "Also in this release" |

### Demo headline features — 2–3

| Field | Value |
| -- | -- |
| Location | `Mode: demo / Phase 1` |
| Range | 2 to 3 |
| Rationale | Demo narrative; >3 sections fragment attention; \<2 thin for release demo |
| If wrong | Adjust per release density; >3 allowed for major versions with distinct user-visible features |

### Fix rounds per source file — 2

| Field | Value |
| -- | -- |
| Location | `SKILL.md` §Release finding scope, two fix rounds; `_FIX_ROUNDS` in `bin/release_fix_plan.py` |
| Current value | `2` landed sets of fixes of one release that changed the same source file |
| Rationale | A third patch on the same code more often adds a defect than closes one; reverting or stating the limit is the user's choice |
| If insufficient | The user answers `One more fix` in the `release-settle` question |

### Release round — 1

| Field | Value |
| -- | -- |
| Location | `SKILL.md` §Release finding scope, One round per release; `round_over` in `bin/release_fix_plan.py` |
| Current value | `1` search, triage, fix set and fix check per release; last release's tests get `10` minutes |
| Rationale | Every further search samples the same code again and finds something else, so without a bound a release never ends |
| If insufficient | The user names a deferred finding by ID; `critical` and `high` ones are always asked about; a failed required gate can only be fixed |

### Contributor summary — 3–6 words

| Field | Value |
| -- | -- |
| Location | `Extract contributors` |
| Range | 3 to 6 words |
| Rationale | Fits credits line without wrapping; specific enough to mean something; short enough to scan |
| If wrong | Expand to phrase if contribution spans multiple areas |

### Release Summary pitch — DRAFT.md

| Limit | Value | Rationale |
| -- | -- | -- |
| Hook line | ≤25 words, one line | Says what the release is before a reader scrolls |
| Win bullets | 1–5, one per real win, ≤20 words each | Readable at a glance; never padded, so a one-fix patch gets one bullet |
| Paragraph length | ≤2 sentences; split or distill longer lines | Keeps the Summary scannable, not a wall of text |
| Upgrade call | One line | Carries breaking/removed items and upgrade cost in one place |
| `--append` fold | Top 5 wins over the whole release; one `New since last draft` pointer line | Stops increments piling up across cycles |

## Performance Claims — Fact-Check Gate

Quantitative claims ("2× faster", "50% memory reduction", "latency −30 ms") in commit messages or PR bodies need evidence before inclusion in release notes. Two tiers:

| Tier | Source | Inclusion rule |
| -- | -- | -- |
| Supported | PR body cites benchmark run, CI artifact, profiling output, or timing table | Include claim verbatim |
| Unsupported | Claim from commit subject only — no artifact linked | Rewrite to "improved performance" without number |

**Never include raw numeric claims from commit subjects alone** — commit subjects unreviewed author claims; PR body + artifacts ground truth.
