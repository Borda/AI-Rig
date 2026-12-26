# OpenCode Rig — workflows

[📖 OpenCode Rig README](../README.md)

How the eleven workflows share one run envelope, how the adversarial loop converges, and what a code review reports. The command table lives in the README; this page is the detail behind each row.

| At a glance |  |
| -- | -- |
| Use when | You want to know what a workflow records before it may report `completed` |
| Related | [Tools](tools.md) · [Evidence and artifacts](evidence-and-artifacts.md) · [README workflow table](../README.md#workflows) |

______________________________________________________________________

## The run envelope

Every workflow follows the same envelope: classify the request, collect authoritative source, act in small batches, verify with configured checks, finalize the run, then report limits honestly.

- A non-trivial plan carries a depth-first task tree (leaves with one owner and one acceptance check) and is challenged until it converges.
- A frozen-plan implementation records one final independent challenge bound to its final bytes, resolves every finding, and runs a recorded fix-and-re-challenge loop when that challenge reports a security, critical or high issue.
- A trivial change starts from a structured mini-plan, and the run reports its own measured change; exceeding the guideline is a recorded limit rather than a failed run.

Every handoff leads with the shared [handoff table](../src/resources/references/handoff.md): verdict, alignment with the project's codebase and direction, findings by severity, the next action, and confidence with each named confidence gap and what would close it, followed by the evidence that supports each value.

## Adversarial convergence

**Adversarial convergence** — animated diagram of `rig-challenge`: frozen baseline, independent challenger, validated findings, fixes with a refreshed scope, a fresh re-assessment and scored convergence rounds.

Freeze the threat model and allowed components and defect classes before review.

- A clean round converges immediately.
- Otherwise the open weighted score must fall by at least half.
- A smaller drop is `slow`. Change tactics before more fixes and stop for a user decision after consecutive slow drops.
- A plateau or increase also stops the loop.

Every round reports repeated findings (OLD), regressions (INDUCED) and coverage gaps (MISSED) against the previous open count. A resolver regression or consecutive all-new reassessments require a structural alternative even when the score halves.

Findings of medium severity or above that stay open for a third round, counted over the run and every run it replaces, are listed after each round. Their history then goes to one read-only `rig-investigator` pass that weighs a redesign against more patches, and you decide.

A round may declare its review scope: `full` for the whole change, `delta` for only the code changed since the previous round.

- A scoped round is scored, counts toward consecutive slow drops, and takes its share denominator only against the latest earlier round of the same scope, so a shrinking delta review cannot make a later full review look like a regression or a fast drop.
- Resolver regressions and all-new reassessments are still checked against the immediately previous round.
- A delta round never ends the loop: with no open findings it reads `delta-unconfirmed`, and a full round must follow.
- A run either declares a scope on every round or on none (`loop-scope-mixed` otherwise); rounds without a scope compare with the previous round as before.

See the [convergence rules](../src/resources/references/convergence.md) for evidence, share limits, generation limits and approved continuations.

> **Resuming a loop started before 0.21.0.**
>
> Since 0.21.0 an `evidence` line that starts with `generation:` and a number of 2 or more is read as a fix-generation marker, so quoted output such as `kubectl get -o yaml` can make `rig_loop` reject an older run with `generation-limit` or `generation-downgrade`.
>
> Do not edit `loop.jsonl`. Start a new run and record the still-open findings in its baseline; indent quoted output or put it under a `probe:` line.

![rig-challenge execution architecture: baseline, challenger, fix, re-assessment and convergence loop (animated)](../assets/images/challenge-arch.svg)

## Code review

A review verdict is a source judgment on one five-level scale: `APPROVE`, `MINOR_EDITS`, `MAJOR_REVISION`, `INSUFFICIENT_BUT_PROMISING` or `REJECT`, or `null` when no defensible judgment exists.

An unmet required check or unavailable reviewer lowers confidence instead of producing a rejection. `investigated` and `blocked` report diagnostic and blocked runs.

- A `code-review` of the workspace covers every commit of the current branch since the default branch (`upstream` before `origin`) plus uncommitted changes, and stops when git cannot compare the two.
- A `code-review` of a pull request covers every change from its merge base to the head, never only the head commit. It stops, naming `git fetch --unshallow`, when local history does not reach that merge base.

| Branch or pull-request range output | When | Effect |
| -- | -- | -- |
| `no default branch found; reviewing uncommitted changes only` | nothing names a default branch | recorded run limit |
| `upstream has no readable default (git remote set-head upstream -a)` | an `upstream` remote exists but another ref was compared | recorded run limit naming that ref |
| `cannot read the commits since` | Git cannot list the change since the base | run stops |
| `cannot establish the branch range` | no merge base with the default branch, or a Git probe failed | run stops |
| `cannot establish the pull-request range in a shallow clone` | `base` is not an ancestor of `commit`; run `git fetch --unshallow` | run stops |
| `no merge base between` | `base` and `commit` share no history | run stops |
| `cannot read base commit` | `base` is not a commit this clone holds | run stops |
| `base requires commit` | `base` given without `commit` | call refused |
| `branch scopes a working-tree run; drop commit, release or trivial_plan` | `branch` combined with one of them | call refused |

`code-review` prioritizes changes to changelogs, migration guides and CI workflows, and stated performance or memory claims within its review cap. It reports selected axes that could not run. Each improvement claim gets one disposition (`supported`, `contradicted`, `unverified`, `incomplete` or `inconclusive`) with its tested scope, evidence and any outstanding verification.

**Review architecture** — animated diagram of intake, the local or PR source route, reviewer fan-out, findings validation, the verification route and finalize.

![code-review execution architecture: intake, reviewer fan-out, findings join, verification route and report (animated)](../assets/images/code-review-arch.svg)

The opening Verdict cell names the reason and decisive evidence for a rejection, including a disproved premise (`FALSE_GOAL`) or a fully shipped outcome (`DUPLICATE`).

A duplicate handoff links to the original change or resolved issue, describes the behavior it delivered, and explains any remaining difference.

## Research, distill, optimize and implement

- `rig-research` covers docs, state-of-the-art comparisons, papers, experiment methodology, and paper-versus-code fidelity, and maps the recommendation onto the current code without editing it.
- `rig-distill` reads exact preselected run artifacts, instruction files, or an inventory record inside the project; external source identifiers, digests, and access limits are recorded as decisions and limits. It proposes new or extended assets and quoted instruction consolidation or pruning, but never installs, edits, or deletes anything.
- `rig-health` offers stale-run cleanup only in a separate workflow after explicit confirmation.
- `rig-optimize` only uses a benchmark that is already a configured gate, so a performance claim always has a reproducible command behind it. It refreshes each edited candidate's scope before measurement and preserves the baseline receipts.

`rig-implement` accepts a structured mini-plan for a trivial change: `{goal, owned_paths, acceptance_check, feasibility}` with at most two files.

- A free-text, directory-valued, VCS-internal, or scope-widening plan is rejected; paths are normalized, the run is scoped to its owned files, and a declared new file may not exist yet.
- The run reports the change it measured as a line-hash diff from its own start bytes, and a change above the 50-line or 2-file guideline is recorded as a limit that points later work at `rig-plan`; it is not a failure.
- The measurement is independent of Git's index, attributes, filters and config.
- A recorded output must stay inside the declared paths: `rig_evidence` refuses an undeclared one.
- An edit outside the recorded evidence is outside the run's certificate, and the handoff says so.
- Larger, ambiguous, or high-risk work requires a completed independently reviewed `rig-plan` run.

An implementation-to-review handoff supplies the implementation run ID, recorded output paths and digests, its bound plan, and acceptance criteria.

- Review scope uses those outputs instead of unrelated working-tree changes.
- PR review covers every change from the merge base to the verified head, never only the head commit.

For a user-visible change in a repository with a changelog, include the changelog in the plan. `rig-implement` records a `- TODO:` entry when the plan is known, switches it to `- WIP:` before the first edit and finalizes it after the gates pass. The builder and verifier use diff review for static text and reserve tests for runtime behavior.

**Implementation architecture** — animated diagram of the plan or mini-plan route, depth-first leaves fanned to bounded subagents, gates, the final challenge and its convergence loop.

![rig-implement execution architecture: depth-first leaves, gates, final challenge and convergence loop (animated)](../assets/images/implement-arch.svg)

## Pull-request review and remediation

PR reviews record hosted CI for the reviewed SHA at intake and refresh it once after the reviewers return. The report names pending or failing checks and any change since intake. A failed CI read, empty check list or changed PR head is recorded as a coverage limit with its reason. Review proceeds while checks run.

A PR-backed remediation handoff links the PR number to the original review target and states whether fixes are local or verified on the PR. Publication stays with the maintainer.
