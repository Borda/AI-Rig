# Convergence rules

## Scoring

| Severity | Weight |
| -- | -- |
| security | 20 |
| critical | 10 |
| high | 6 |
| medium | 4 |
| low | 2 |
| nit | 1 |

The open weighted total counts only findings whose latest state is `open`.

## Review oracle

Before the baseline, the parent records the threat model and closed lists for `component:` and `class:` (at most 20 entries each) in the reviewer brief and `loop-report.md`. Record findings outside the oracle as `rejected` with that reason. Changing the oracle requires a recorded user decision.

## Decision

Compare the open weighted total to the comparable round: the latest earlier validated round of the same review scope.

- A round may declare `scope`: `full` (the whole change) or `delta` (only code changed since the previous round). The first round of a scope is its baseline, with no ratio and no stop from the score. A run declares a scope on every round or on none; mixing the two is refused as `loop-scope-mixed`, and a ledger without scopes compares each round with the previous one. A delta round after `delta-unconfirmed` that reports any finding reads as an increase and stops, so run the full round first. The scope is the parent's declaration: the ledger cannot prove a `delta` round covered only the changed code, so declare `delta` only when the brief limits the review that way.
- Zero is clean, including at baseline, except in a delta round. Otherwise a score at most half the comparable score passes the convergence check.
- A delta round never ends the loop. With nothing open it reads `delta-unconfirmed`, and after a halving it still reads not converged: a full round must confirm the change.
- A smaller decrease is `slow`. Change the fix approach and apply the tactics for all exceeded shares first. Two consecutive slow readings of one scope stop with `slow` and require the same handoff and user decision as a plateau; a slow reading of the other scope in between neither breaks nor extends the run.
- Equal totals are a plateau and stop the loop.
- An increase is non-convergence and stops the loop.

A new finding never resets prior signatures, history, or the baseline. A signature is the changed file plus a normalized invariant, not a line number.

Check plateau kind every round, regardless of score. Baseline and clean rounds read `none`. All repeated open identities read `stuck`, all new read `whack-a-mole`, and a combination reads `mixed`. Two consecutive `whack-a-mole` rounds or any open regression introduced by the previous resolver edit override convergence. These checks compare each round with the immediately previous round, whatever its scope. Stop patching and put a structural alternative to the user. Record `authority-required` with a note unless consecutive slow rounds already require `slow`. Include all triggers in the handoff.

## Progress table

| Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score |
| -- | -- | -- | -- | -- | -- | -- | -- |
| 1 | 0 + 1 | 0 + 0 | 0 + 2 | 0 + 1 | 0 + 0 | 0 + 0 | 36 |

Shares round 1: no previous open count; plateau-kind: none

Each severity cell shows `old + new`. A match on signature, `invariant:` text or the pair of optional `class:` and `component:` evidence lines in any earlier validated round counts as old, even if previously closed. Keep every row. Print the table and legend at the end of every validated round before fixes, the next dispatch, or a stop.

Divide each count by the open count of the comparable round. A scoped round's shares line names its scope and that round, for example `Shares round 5 (full, vs round 2): …`, or `(delta, baseline)` when it has none. A dash means no denominator. Exclude `origin: original-change` from all shares. Count each remaining open finding once, giving OLD priority. Regression stops still apply to repeated identities. Apply every exceeded limit before proceeding, including after approval to resume.

- **OLD above 15%** covers repeated identities. Stop instance fixes for that component and class. Establish root-cause evidence and ask for a redesign on the third occurrence.
- **INDUCED above 20%** covers new findings with `origin: resolver-edit`. Halve the source lines allowed per finding. Before another full review, each fix needs one sweep of sibling write sites per defect class, a rerun of every earlier `probe:` and a clean independent review of the fix delta alone.
- **MISSED above 15%** covers new findings with `origin: earlier-snapshot` or missing origin. Hold fixes and review the same frozen snapshot with another engine or higher effort. Accept the baseline only when a pass adds at most 10% new findings. Stop for a user decision if three passes fail.

## Long-unresolved findings

After every validated round, a stopping round and a replacement baseline included, read the `Long-unresolved` lines `rig_loop` prints. They name each open finding of `medium` severity or above that was open in at least two earlier rounds, counted over this run and every run it replaces. Matching uses the signature or the `invariant:` text. A finding that outlives several fixes is evidence against the design, so the question becomes redesign or patch, not which line to change next. When the line says that older runs could not be read, count those rounds by hand from their `loop.jsonl`. `none` needs no further work.

1. **Group.** Put each listed finding in exactly one group: the findings one redesign would settle together, by shared cause, deciding code, task or purpose. Start from the `[class@component]` hint. List other open findings of the same cause as context.
2. **Write the history** to `redesign-consult-<round>.md` in the run directory, per group: each finding with its signature, severity, `found` text and open rounds; each earlier attempt in order, with what was changed and what the next round found that shows it did not hold (`not recorded` when no record exists, never rebuilt from memory); the constraints and user decisions that bind the area; and the current source as paths with line ranges.
3. **Consult once.** Dispatch `rig-investigator` read-only with that file and the source paths, per [Role dispatch](evidence.md#role-dispatch). Ask neutrally, with no preference of your own: redesign, keep patching, or accept as a documented limit; which shared cause the attempts missed; which design removes the failure class by construction, at what cost; and which check would show that design failing. The consultant is never this loop's challenger, and neither the file nor the answer enters a challenger brief. The answer is advice: not independent coverage, closure evidence or a score. When no dispatch is available or it fails, record `consultation: unavailable` with the cause, write your own assessment labelled `parent-only`, and go on.
4. **Record and hand over.** Add `Redesign consultation, round <n>` to `loop-report.md`: the groups, open-round counts, the answer per group, and your agreement or reasoned disagreement. Put the answer into the stop handoff or structural question already due for these findings. When none is due, ask the user only if the answer is a redesign or a documented limit; `keep patching` needs no question. The user decides. An answer never authorizes a redesign, lifts a stop or widens the scope, and a decision already given on the same group and design is not asked again.

Limits: one consultation per round covering at most three groups, heaviest first; at most two that include the same group, the second only after the decided approach has landed and a later round still finds the group open; at most six over all linked runs, unless the user raises it. An unavailable attempt spends none.

## Finding entries

Every finding the loop records (schema 2), open, fixed or rejected, carries `found` (what is wrong, one line), `evidence` (file and line, or command output) and `why` (the consequence if left), unless it repeats its previous occurrence exactly (same status, severity and entries). A missing entry is rejected with `finding-missing-found`, `finding-missing-evidence` or `finding-missing-why`. Schema 1 ledgers stay readable.

The parent uses `git diff -U0` between the two snapshots to identify candidates on or within five lines of an added or changed resolver line in the same file. Assign `origin: resolver-edit` and apply the regression stop only when the counterexample passes on the earlier snapshot and fails on the current one, or, where no safe run exists, a cited source comparison proves the resolver change is necessary for the failure. A failure the earlier snapshot already shows is `earlier-snapshot`, even on a changed line. A failure neither check can date is `undated`. Cite the ranges and runs, never infer from judgment. Use `origin: original-change` for the change as first written and `origin: earlier-snapshot` for earlier coverage gaps. Missing origins remain readable and appear as `origin-unknown` when the split is uncertain.

Record `generation: N` on each finding. Start at zero for the original change. A resolver regression inherits the fixed finding's generation plus one. At generation two or higher the checker refuses `fixed`. Revert that chain to the last reviewed bytes and record `escalate` or `reject` with the reason in the handoff. A revert adds no lines, so the chain cannot produce generation three.

## Stop reasons

`converged`, `slow`, `plateau`, `non-converging`, `round-limit`, `unavailable-reviewer`, `authority-required`, `drift`.

Continue after a blocking stop only with user approval in a replacement run of the same skill. Cite the prior run ID, the share or trigger that stopped it and the changed tactic in the continuation handoff or `loop-evidence.json`. Before starting the replacement baseline, call `rig_evidence` on the new run with `action: "record"` and `decision: "replacement-run: <stopped run ID>"`. This decision identifies the prior ledger for `rig_loop`. Without it the tool treats the baseline as a fresh run.

The replacement baseline must list every open finding of the stopped run, including inherited findings, with the same signature and severity. Carry it as `open` with `origin: earlier-snapshot` (its earlier attribution stays in the stopped ledger), or record it as `fixed` or `rejected` with an `independent: <reviewer and proof of closure>` line in `evidence` before any `probe:` output. The parent verifies the independent evidence before submission. The tool checks the recorded entries and refuses an incomplete baseline.

Security or critical residue blocks completion. `round-limit` is a safety ceiling, not a success state.

## Finding classes before fixes

A validated finding is triaged before it is assigned a fix:

| Class | Meaning | Action |
| -- | -- | -- |
| `contract` | A documented guarantee of this workflow is false in a reachable state. | Fix, and add a test that fails on the previous bytes. |
| `ambiguity` | The document does not say which behavior is required. | Decide, write the decision into the contract, then fix if the decision requires it. |
| `limit` | The behavior is outside what the workflow can enforce (an agent that runs arbitrary code, changes ambient state between observations, or declines to record it). | Record it in the limits, with the boundary that makes it a limit. Do not fix, and do not reopen it in a later round. |

## Review question and stop rule

Give every fresh reviewer the contract, the accepted-limit register, and one bounded question: *can a completed run misrepresent its declared work within this contract?* A fresh session is still required; a resumed reviewer carries the previous round's reasoning and is not independent.

Record accepted limits as `rejected` with evidence from the register, even if a reviewer rates them high. Limits do not reopen the loop. Apply the [decision rules](#decision) to all remaining open findings, including lower severities.
