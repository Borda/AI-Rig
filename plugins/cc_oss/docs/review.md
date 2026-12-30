# OSS — /oss:review

[📖 OSS README](../README.md)

Reference for `/oss:review`, which reviews a pull request with several agents in parallel and backs each finding with evidence. It can also draft a contributor reply and, once you approve it, post it as a GitHub review with inline comments.

| At a glance |  |
| -- | -- |
| Use when | A GitHub PR needs a scope-aware parallel review, optionally with a contributor reply |
| Invocation | `/oss:review 55` or `/oss:review 55 --reply` |
| Produces | `.reports/review/pr-<N>/run-<NNN>/review-report.md` |
| Related | [/oss:resolve](resolve.md) · [setup and configuration](configuration.md) |

## Skills reference

______________________________________________________________________

<a id="oss-review"></a>

### /oss:review

**Source and execution**

- PR review freezes the full PR-head SHA for source reads.
- Targeted execution requires a clean checkout at that SHA and the foreground parent's approval of the exact command and project environment; a matching HEAD alone never grants consent.
- `--worktree` uses a detached PR-head checkout, reports its path and SHA, and keeps it before follow-up.
- QA/security coverage stays pinned except for docs-only review.

**Improvement claims**

- Reviews assess material improvement claims against revision-bound tests or measurements.
- They distinguish supplied evidence from independent reproduction.
- They treat unresolved shared-hardware noise as inconclusive rather than proof of a gain or regression.

Scope-aware parallel review of a GitHub PR. Input is a PR number or a saved review report for reply drafting.

**Execution architecture** — animated diagram of fans, joins and gates.

![/oss:review execution architecture: fans, joins and gates (animated)](../assets/images/review-arch.svg)

**Purpose:** Review architecture, tests, performance, docs, linting, and security in parallel. Produce a ranked findings report and, optionally, a welcoming contributor comment. The report header carries a bare `Link:` to the PR, so the delivered header table is clickable.

**Invocation:**

```text
/oss:review 55                # scope-aware review — saves findings report
/oss:review 55 --reply        # review + contributor reply with inline comments, posted once you approve
```

> [!NOTE]
>
> Local files or current git diff without PR → use `/develop:review` from `develop` plugin.

**Report contents**

- Aggregate prose summary, verdict, confidence and detailed findings.
- Header table adds `Reviewers: Software engineer [3], QA specialist [2], Documentation reviewer [1].` Each rating sits in square brackets after the role name; skipped roles are omitted.
- Rating legend: 1 = Approve · 2 = Minor changes · 3 = Major revision · 4 = Insufficient, but a good initiative · 5 = Block. Ratings are the actual reviewers' scoped judgments, never an averaged verdict.
- The findings overview has an `Author` column listing all contributors to each deduplicated finding.
- Reviewer names and finding authors show roles only, without execution-origin labels.
- Terminal rejection reports `Not assessed` when no source review ran.

How the verdict is decided:

- Every candidate is validated before publication; only confirmed findings become automatic `/oss:resolve` items. Open concerns are kept in `review-validation.json`.
- Minor changes include bounded, low-impact correctness, test and compatibility fixes with localized repair and verification.
- Major revision requires evidenced material behavioral impact or substantial repair, even if a serious defect needs only a small patch.
- The verdict cites final finding IDs, impact and repair scope; finding counts, CI status and reviewer votes do not set it automatically.
- Required fixes remain actionable under Minor, and no unresolved required source change normally means source approval with readiness reported separately.
- Documentation-only corrections and missing or additional tests normally remain Minor unless concrete material consequences or a substantially incomplete required deliverable justify more; missing tests alone do not establish a production bug.
- These factors inform one combined judgment: high-impact findings can control the verdict and are never diluted by minor items.
  - Use the strongest confirmed consequence as the baseline, account for proven joint effects, and keep severity, source disposition and verification separate.
- Missing tests no longer receive an automatic High rating; numeric topic discounts require independent calibration before they can determine verdicts.

**How the pipeline works**

1. **Scope detection** (`git diff --stat`) — exits only if no Python or doc files changed.
2. **Acceptance gate** — Stage 1 (reject, terminal) then Stage 2 (block, non-terminal); reads the PR description before any agent spawns; CI never stops the review. Criteria: "Review stages" below.
3. **Optional Codex co-review** — runs when `bridge@borda-ai-rig` is installed and enabled; otherwise skipped.
   - Bridge checks use the active `CLAUDE_CONFIG_DIR` (default `~/.claude`) and respect project overrides.
   - A registered install missing its manifest, launcher or a required skill (review, implement or advise) reports `stale` and cannot dispatch.
   - When the acceptance gate's challenger reports that its own Codex cross-check stopped on quota, this run skips the co-review and the report says why.
   - A matching run ID and compatible operation and direction bind a quota stop to the review.
     - Unresolved links require an evidence recheck before any paid retry.
     - After a confirmed stop, challenger verifiers skip the Codex cross-check.
   - Up to three verifier agents per review handle at most two critical or blocking findings each, grouped by origin type.
     - Overflow and failed checks remain pending and keep review readiness incomplete.
4. **Parallel review dimensions** — reviewers share the frozen PR metadata, diff and initial check results.
   - Scope selects spawn units; paired dimensions share one agent (performance + architecture in one opus spawn, docs + lint in one sonnet spawn). Each writes its own finding file and confidence block.
   - **Unit cap.**
     - Default ranks units under a cap; `qa-specialist` is pinned outside the cap (security scan runs on every code PR).
     - `--full` runs every unit selected by scope.
     - A unit whose territory holds a changed changelog or migration guide, a CI workflow file or a stated performance claim is promoted into a slot ahead of the others, inside the same cap.
     - A promoted unit that still finds no slot makes Readiness incomplete, and every unit that did not run is named in the report as an unreviewed dimension.
   - **Intended behavior.**
     - The sw-engineer reviewer first asks whether the PR is behavior the package is meant to have, judged against README/docs, public API, tests, CHANGELOG and CONTRIBUTING/ADRs at the PR base; PR title, body and commits count as unverified claims.
     - The report summary opens with `Intended behavior: yes/partly/no/undetermined`.
     - Contradictions, undeclared or unimplemented behavior changes and out-of-scope behavior are `intent:` findings, for every change type.
   - **Blind-solve pass.**
     - FEATURE/MIXED scope adds a blind-solve pass outside the cap: one isolated agent sketches its own blueprint from the PR title/body/linked issues without seeing the diff.
     - The report's `### Design Divergence` section lists where the PR diverges from it, flagging divergences the agent may have lacked context for as questions.
   - **CI status.**
     - Review continues with pending or failing CI.
     - At consolidation, a read-only refresh picks up user reruns on the reviewed commit. The report shows the latest status, or why it was unavailable, alongside the source verdict.
     - When the refresh cannot read the reviewed commit's checks, a failure seen there earlier in the run still sets `Gate: REVIEW_V1_BLOCK`.
     - The same happens when the earlier result could not be recorded, so an unrecorded failure never reads as a pass; the CI status names the missing record.
     - With codemap, `rdep_count > 20` flags a high-risk change.
   - **Reviewer environment.**
     - Gated tests use a private environment outside the checkout, with only eligible base-declared packages installed as official-index wheels.
     - Planning checks project, workspace, lockfile and selected-interpreter installer settings.
     - Added packages, direct references and unapproved routing stay with the PR-code gate and appear in the receipt.
     - Cached environments must match the Python that selected them.
     - Partial installs retain available packages and retry missing ones.
     - The report gives install failure causes and one `Environment:` line with the actual host facts.
     - Cleanup covers only marked, unlocked environments unused for at least seven days.
   - **Author claims.**
     - The review extracts separate measured effects from PR prose and tables, and the perf reviewer lists the claim IDs a benchmark covers.
     - Base and head run from detached checkouts pinned to the exact revisions under the existing PR-code decision.
     - Results compare the relative effect on this host and report spread, execution tier and completed rounds.
     - Unparsed claims and measures without matching samples stay visible with their cause.
     - A claim requiring an unavailable OS, architecture or accelerator names that exact class.
   - **Impact depth.**
     - With codemap enabled and a codemap-py that provides `codemap-py context`, impact comes from a per-head index of the reviewed commit outside every checkout.
     - Older codemap-py versions keep the previous working-tree query only when the checkout is exactly the reviewed head, and otherwise report the impact as unknown.
     - When impact cannot be determined, the `Impact:` line says why (for example `impact unknown: index stale`) and the review keeps its full specialist lineup.
   - **Report confidence** is the median of the reviewers' scores, capped by named coverage gaps: Readiness incomplete 0.70, blocked 0.80, PR code not executed 0.80, a unit dropped by the cap 0.85.
     - The Codex co-review carries a score only when its reply reports one; otherwise the report names the bridge's own code (for example `peer-unavailable` when the bridge plugin is absent).
     - The reviewer host's operating system and a missing Python package are never recorded as gaps; an absent hardware class such as CUDA is named exactly.
   - **Spawn effort.**
     - The sw-engineer architecture reviewer and the linked-issue analysis agent spawn at high effort: the agent's default is extra-high, and both only read and judge.
     - Challenger, performance, qa and verifier spawns keep their own defaults.
5. **Consolidation** — the selected consolidator merges findings into a ranked report.
   - A sw-engineer consolidator (code PRs) spawns on sonnet at high effort and is re-spawned once on opus at high effort if the publication gate (or, in a fill-gaps run, the carry check) rejects its report.
   - Doc-scribe and qa-specialist consolidators keep their defaults.
6. **`--reply`** — `oss:shepherd` drafts the contributor reply from the consolidated report, and the skill turns it into one GitHub review.
   - Each finding becomes an inline comment on its own line of the diff, and the summary becomes the review text.
   - A finding on a line GitHub cannot comment on, such as one outside the diff, is listed in the review text instead.
   - If the PR has new commits since the review, every finding is listed there, because the line numbers may no longer match. The approval question says so, also for a reply without findings.
   - A draft whose findings cannot all be read is written once more. If that fails too, nothing is posted and you get the reason and the draft path.
   - You see the full text and approve it once before anything is posted. The review only comments: it never approves the PR or requests changes.
   - If you decline, nothing is posted and the draft stays in `.temp/`.

**Before the final follow-up gate**

- The skill refreshes its compaction contract and prints a `/compact` hint, so a long wait can be spent compacted; resolve later reads the report file, not the transcript.
- The checkout holds one checkpoint: when another session's valid checkpoint already sits in it, the skill keeps that one, and a `/compact` here resumes from the report file rather than a saved checkpoint.
- If `/oss:resolve` for the same PR is already running in the session, the gate is skipped and the suggestion is printed as plain text.
- After a rejection, the gate offers the report's drafted close reply instead of `/oss:resolve`, which refuses a rejected head; you post the reply yourself.

> [!NOTE]
>
> Without `foundry`, selected dimensions fall back to `general-purpose` agents with role descriptions — functional, but less specialized.

**Review stages (acceptance gate).** The report's `Gate:` header has two states beyond `PASS`.

- Reject is terminal (skips every tier, no agent spawned); block is not (the full fan-out still runs and the report surfaces the fixable gap up front).
- Test: *could revising the code, not the goal, resolve this?* Yes → block. No → reject.
- The header's three axes are independent: `Gate` is the CI merge gate (or a premise rejection), `Outcome` is the source judgment, and `Readiness` is the verification state.
- A fixed `Axes:` line after the legend says so in every report, and `modes/verdict-states.md` lists the valid and impossible combinations.

#### Stage 1 — Reject (terminal, 8 grounds)

Aligned with close-without-merge practice in K8s/CPython/Rust/Django contributing docs. Every ground needs affirmative evidence, never suspicion alone.

| Ground | Test |
| -- | -- |
| `REJECT_GOAL` | Stated goal factually/technically wrong regardless of diff quality — e.g. "raise this [0,1]-bounded metric above 1.0". Disagreeing with the approach is a normal review finding, not this. |
| `REJECT_CONDUCT` | By-design adversarial/malicious contribution or Code of Conduct violation. Confirmed via a shared `foundry:challenger` check before rejecting — accidental (or confidence \<0.7) falls through as a normal finding. |
| `REJECT_SCOPE` | Out of project scope / against roadmap. Evidence: a `wontfix`/`invalid`/`declined`/`out-of-scope` label already applied, or an explicit "out of scope" statement in `CONTRIBUTING.md`/an ADR the PR directly matches. |
| `REJECT_LICENSE` | Incompatible license copied in, or plagiarized source with no right to submit it. Not the same as a missing CLA/DCO signature (Stage 2, fixable). Confirmed via the same shared `foundry:challenger` check as conduct. |
| `REJECT_DUPLICATE` | The merged closer already delivers the proposed behavior. The report links the issue and earlier PR, explains the overlap and any material difference, and drafts a close recommendation. |
| `REJECT_REVERTED` | Reintroduces a previously reverted change without addressing why it was reverted. Evidence: a matching revert commit exists **and** the PR body doesn't reference or address it. |
| `REJECT_SPAM` | Spam/low-effort/AI-slop — no real change, hacktoberfest-farming pattern. Needs both a trivially low-value diff **and** a generic/templated description — either alone isn't enough. |
| `REJECT_PHILOSOPHY` | Contradicts a documented design principle, not just a style preference — e.g. adding a GUI to a project whose docs state "CLI-only by design". Requires a citable doc line. |

#### Stage 2 — Block (non-terminal, full review still runs)

Default `[blocking]` tag per finding category — judgment still required, not automatic:

| Category | Default | Nuance |
| -- | -- | -- |
| CI red / failing check | blocking | A failing required check, or any failing check when none is required (the CI gate rule). A flaky failure counts until rerun. |
| Missing test coverage for new/changed logic | blocking | — |
| Behaviour regression against the PR base | blocking | An input that worked at the last target commit the PR contains gives a wrong result or an error in the PR, and the PR does not state the change. Input the base did not handle either is a nit at most. |
| Accidental security bug (careless, not by-design) | blocking | By-design version is Stage 1 `REJECT_CONDUCT`, not this. |
| Breaking API change, no deprecation/migration path | blocking | Released public API only (in the latest published release; single-`_` names are private unless a documented subclass hook); rated no better than 3 Major revision; implies a SemVer major (minor while 0.x) |
| Missing docs for new/changed public behavior | blocking | Missing CHANGELOG entry alone is **not** blocking — can land in a follow-up (`/oss:release`). |
| Perf regression | contextual | Bad when a regression vs recent releases has no offsetting reason; not blocking when it is the cost of fixing a correctness bug. |
| Merge conflicts | **not** blocking | `/oss:resolve`'s job — review doesn't gate on it. |
| Incomplete implementation (TODOs in changed paths, missing error handling) | blocking | — |
| Missing CLA/DCO signature | blocking, **only if the project requires one** | Check first — CLA-assistant/DCO-check bot status, or a signing mandate in `CONTRIBUTING.md`. No such requirement → not applicable. |

When the comparison with the PR base could not be made, for example in a shallow clone, the report says so under `Review Confidence`. A later run that only fills other gaps does not repeat that note.

**Typical scenarios:**

| PR type | Agents that run | Skipped |
| -- | -- | -- |
| Docs-only (.md, .rst) | doc-scribe, plus challenge/Codex when enabled/available | Code, test, performance, architecture dimensions |
| Docs + CI/CD | oss:cicd-steward, doc-scribe, plus challenge/Codex when enabled/available | Code, test, performance, architecture dimensions |
| Tests only | qa-specialist, linting-expert | Other dimensions |
| GitHub Actions only | oss:cicd-steward, sw-engineer, plus challenge/Codex when enabled/available | Test, performance, architecture, docs dimensions |
| Annotation-only Python | linting-expert | Other dimensions |
| Notebook/manifest/config only | code lineup (qa-specialist kept) | Units ruled out by scope |
| Code PR | Pinned qa-specialist + top three ranked units, promoted units first (`--full` removes the cap) | Units ruled out by scope or the default cap |

**Review depth follows the code path, not the diff size.** A few lines in a private helper on the main feature path can break the main user story. With codemap, the review traces every changed function's transitive callers and sets an `Impact:` tier in the report header.

- `FULL` — the change reaches a public function outside tests and leaf modules such as visualization, plotting, examples or docs.
- `LIGHT` — it stays off that path. Only a `LIGHT` fix may skip the performance and architecture dimensions.
- Without codemap, or when impact cannot be traced, the tier is `FULL`. The challenger, Codex and the pinned qa-specialist run at either tier; the orchestrator never reviews code alone.

**A missing package is closed, not documented.**

When a reviewer needs to run a claim and the PR's declared dependency (for example a raised `pyproject.toml` floor) is absent or at the wrong version locally, the review unpacks the matching wheels into a run-local overlay directory and runs the targeted tests against it, instead of reporting "not installed".

- Only a package the base branch already declares qualifies, with the plain version range the PR gives it.
  - A package the PR newly adds is reported as a `new dependency` finding.
  - A direct reference, URL or path becomes a `non-index dependency reference` finding and is never fetched.
- A name routed to a private or other non-default index, or whose routing cannot be determined, is never fetched and keeps the gap `non-default index dependency <name>`.
  - Routing sources: `[tool.uv.sources]`, a non-explicit `[[tool.uv.index]]`, requirements index options, a `Pipfile` source, a lock-file registry, or your `uv`/pip index environment variables and config files.
  - Your index settings are never stripped to reach the public index.
- A wheel-only dry-run on the default index checks support first; nothing is built from source, and the project environment must be identical before and after.
- Downloading the wheels and running the tests are separate commands, each behind its own permission prompt, so approving a download never approves running PR code.
- The report's `Review Confidence` section records each overlay run (package, version, wheel, declaring `file:line`, fetch and run commands, result) or the concrete reason it could not run.

**Fork PR execution.**

- If the scan reports risk `none` for the exact PR head, review shows the scan summary and runs needed checks without asking, in the guard's disposable copy with a cleared environment and no sandbox.
- Findings, unavailable scans or a head mismatch keep the question, which opens with one plain sentence on why the code is not treated as safe, with **Run in sandbox** first.

**Output locations:**

- Per-agent handover files (intermediate): `.temp/review/<timestamp>/`
- Consolidated report: `.reports/review/pr-<N>/run-<NNN>/review-report.md`
- Code safety record for `/oss:resolve`: `code-safety.json` beside the report records the scanned PR head, the scan verdict and risk level (or `same-repo` / not scanned), so resolve can tell whether the same head was already scanned clean. It is evidence only and never approves running code.
- Structured findings for `/oss:resolve`: `findings.jsonl` beside the report — one record per finding with a stable id (section slug plus a hash of file and title, so it survives line drift), the reviewer's evidence file and any verifier verdict
- Reply draft (with `--reply`): `.temp/output-reply-<PR#>-<date>.md`, and the review built from it: `.temp/output-reply-<PR#>-<date>.review.json`

**Flags:**

| Flag | Effect |
| -- | -- |
| `--reply` | After consolidation, `oss:shepherd` drafts a welcoming reply (positive framing first, then specific actionable asks), posted as one GitHub review with inline comments after you approve it |
| `--no-challenge` | Skip the adversarial challenge pass |
| `--sandbox` | Enforce the sandbox for every run of fork-PR code: no unsandboxed run and no **Run without sandbox** option, no question while the scan's risk level is `none` or `borderline`, and a host without a sandbox reports an execution gap |
| `--codemap` / `--no-codemap` | Require or disable codemap structural context; default is automatic when available |
| `--full` | Run every dimension selected by scope instead of the default cap |
| `--fill-gaps <report>` with `--roles "<a,b>"` and/or `--candidates "<ids>"` | Re-run only the named reviewer roles and candidate checks of a prior run whose PR head is unchanged. More below. |
| `--worktree` | Opt-in. Review in an isolated git worktree (base: HEAD) so no dimension agent can mutate main sources. More below. |
| `--keep "<items>"` | Append quoted string to compaction contract's `preserve:` line — items survive auto-compact mid-run (advanced; long multi-agent sessions) |

Details for the longer flags:

- **`--fill-gaps`**
  - Everything else is carried into a new run that must pass the publication gate.
  - Unknown ids, a moved head, or a failing carried record stop with `! BLOCKED`.
- **`--worktree`**
  - Run files and the report are written to the **checkout you started from**, not the snapshot.
  - PR-review mode only (not `--reply`/direct-report).
  - Leaked-worktree cleanup is offered only if creating the review worktree still fails after one retry.
  - Approved IDs retire registered checkouts in place by locking them and detaching HEAD.
  - To reclaim disk, review the files, run `git worktree unlock <path>`, then `git worktree remove <path>`.
  - Leaving the review snapshot keeps its files.

```text
! BREAKING — `--semble` is gone from `/oss:review`. The semble semantic-search companion is no longer consulted by any review agent; passing the flag now trips the unknown-flag prompt. Measured on the blast-radius benchmark, semble lost to both the plain and codemap arms on cost, input tokens, and recall, so the companion carried cost without evidence of value.
Fix: drop `--semble` from saved invocations; codemap structural context (`--codemap` / default auto-detect) covers the importer lookups the companion used to supplement.
```

**Existing-report guard.**

- Review and resolve use only released reports.
- A newer pending or refused publication is shown separately from the last usable review.
- Reusing a publication shows the original verdict, findings and confidence.
- An explicit resume continues the original pending run at its saved checkpoint.
- A direct report path can draft a reply from a validated publication, including a terminal premise rejection.
- If the PR moved, a reply names the reviewed commit and current unreviewed head.
- A fresh review reads all available pages of discussion, including inline comments, even on an unchanged commit.

**Resolve-side checks**

- Resolve lifts a recorded rejection only after comparing two distinct full commit IDs.
- Its intake gate sends versioned reports with unmergeable findings to gap triage with a critical gap.
- A modern provider must attest the exact snapshot head before its structural record can lower review depth.
- Failed queries or explicitly incomplete coverage keep the full lineup.

**Run record.** Each review run keeps its state in `<run-dir>/run-record.json` (scope, spawned and returned roles, decisions, publication), written at every state change.

- Run-record commands use the normal Bash permission flow.
- After a compaction, a failed spawn or a restart the run reads that record instead of inferring state from report text, branch names or conversation, and continues from it.
- An unusable record stops the run with one named reason: `run-record-missing`, `run-record-unreadable`, `run-record-version-unsupported`, `run-record-stale-head` (the PR head moved) or `run-record-wrong-skill`.

See also: [OSS — /oss:analyse](analyse.md) · [OSS — /oss:resolve](resolve.md) · [OSS — /oss:release](release.md) · [OSS — agents reference](agents.md) · [OSS — setup and configuration](configuration.md) · [OSS — troubleshooting](troubleshooting.md)
