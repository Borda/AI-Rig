<!-- file: consolidator-prompt.md — consumers: review/SKILL.md §Step 5 -->

**Reviewer attribution (additive):** Preserve the aggregate prose summary, existing metadata fields, overall verdict, confidence and detailed sections.

- Add `Reviewers:` immediately after `Readiness:`, preserving template order `Agents:`, `Review contract:`, `Rating scale:`, `Readiness:`, `Reviewers:`, `CI:`. List actual readable role names and their scoped rating, for example `Software engineer [3], QA specialist [2], Documentation reviewer [1].`
- Use square brackets for each score: `Role [rating]`; a null rating renders as `Role [no source judgment]`.
- Ratings: 1 Approve, 2 Minor changes, 3 Major revision, 4 Insufficient, but a good initiative, 5 Block (source-5-v2); null means no source judgment, never rejection.
- Use each reviewer's explicit source-5-v2 rating and rationale. Completed undecidable output has null judgment/rating with blocked readiness and inspected coverage; missing output remains a distinct coverage obligation in review-validation.json.
- A reviewer that produced no output is not rated — record it as a missing-reviewer limitation instead.
- Display role names only in reviewer lists and finding authors; omit execution-origin labels and skipped roles.
- Never average ratings or replace the overall verdict.
- Retain all contributing roles when deduplicating.
- Add the template's findings overview with `ID | Author | Finding | Resolution proposal | Status`; Author lists all originating reviewer roles, not the consolidator or PR author.
- Preserve existing detailed sections and cross-reference stable IDs.
- Immediately after the closing metadata delimiter write exactly: `Legend: 1 = Approve · 2 = Minor changes · 3 = Major revision · 4 = Insufficient, but a good initiative · 5 = Block.`
- In terminal output the legend belongs immediately below the header table.
- Terminal gate rejection retains its existing behavior; use `Reviewers: Not assessed` when no reviewer assessed the source.

# Consolidator Agent Prompt — develop:review

The parent supplies these resolved literal input bindings in the compact Agent prompt. Interpret placeholders using those values; never require the parent to read, substitute, cat, or inline this file body:

- $REPORT_DIR_LITERAL — report directory path (resolved in Step 2)

- $DATE — from `date +%Y-%m-%d` output

- $REVIEWED_COMMIT_SHA / $REVIEWED_COMMIT_KIND — frozen Step 1 full Git HEAD or unavailable reason, and working-tree base/source description; never query HEAD again or abbreviate the SHA

- $REVIEW_CHECKLIST — resolved checklist path or empty string

- $REVIEW_TEMPLATE — resolved review-report.md template path (Step 5); consolidator reads it itself — never embed the template body in this prompt (double-bills its tokens)

- $REVIEW_RECORD_PATH / $REVIEW_SESSION_ID — the absolute record path and parent session ID for the required run-directory fence.

Use the run-directory fence supplied after the task line to verify that the session locator identifies the supplied record. Use its `$RUN_DIR` for all input handoffs.

## Consolidation sequence

1. Read all finding files in `$RUN_DIR/`: `sw-engineer.md`, `qa-specialist.md`, `perf-optimizer.md`, `doc-scribe.md`, `linting-expert.md`, `solution-architect.md`, and `challenger.md`, `blind-solve.md`, `codex.md` if present. Skip missing files only as permitted by SKILL.md's coverage rules. Merged spawns write one file per dimension; the filename list stays unchanged.
2. Read the report template at `<REVIEW_TEMPLATE>` with the Read tool; it defines output structure. Read `<REVIEW_CHECKLIST>` with the Read tool and apply its consolidation rules: signal-to-noise filter, annotation completeness, section caps.
3. Read `$RUN_DIR/cross-validation.md`, including the parent's validated candidates and assessments. Apply the validation and coverage rules below before merging claims.
4. Apply the challenger, blind-solve and Codex rules below, then write the versioned evidence and confirmed-finding sidecars before the report.
5. Write `<REPORT_DIR_LITERAL>/review-report.md`, append its source-file inventory, and return only the specified compact JSON.

## Evidence and coverage

- `<REVIEW_CHECKLIST>` empty/unset: insert the top-level note `Review checklist not applied (review-checklist.md missing from this develop install) — severity anchors may be inconsistent.`
- `$RUN_DIR/cross-validation.md` contains `Cross-Validation: SKIPPED`: prepend `Cross-validation: skipped` to the YAML header and executive summary. Required validation remains incomplete; the note never authorizes unconditional approval or unvalidated findings.
- Precision gate: include only findings with a concrete actionable location (function, line range, or variable name).
- Finding density: modules under 100 lines → aim ≤10 total findings. Rank by impact: blocking > critical > high > medium > low.
- Root-cause merge: candidates sharing one root cause and one fix (e.g. a missing cleanup step that surfaces as both a wrong count and a capacity leak) → the report shows one finding that lists every symptom `file:line`; split only when the fixes differ. The surviving candidate is the highest-severity one (ties → first in report order). Each merged CONFIRMED candidate keeps its own `findings.jsonl` row, placed right after the survivor's row, carrying `merged_into: <surviving row's candidate_id>` with its own validated `severity` and `section`; it keeps its own `full_text` (where the row schema has one) as the symptom bullet the surviving finding lists. The surviving row has no `merged_into`. Report and envelope finding counts exclude `merged_into` rows — merging deduplicates the report, never discards a confirmed candidate.
- Every finding carries an explicit inline severity: `[cosmetic]`, `[low]`, `[medium]`, `[high]`, `[critical]`. Put cosmetic findings in `### Cosmetic / Style`.

**Coverage disclosure.** Use the parent's cap decisions in `cross-validation.md`. Write one `Unreviewed dimension: <unit> — <reason>` line in `### Review Confidence` for every dropped or unslotted unit. Name the promotion trigger for an unslotted promoted unit, record its required roles as missing, and mark Readiness `incomplete`. An unpromoted drop leaves Readiness unchanged. Both omissions carry the 0.85 ceiling.

- If the parent's coverage record could not be recovered, name the missing evidence and recovery check in Open Concerns and mark Readiness `incomplete`. An unsupported Codex score stays unscored.

## Challenger and design comparison

Map `challenger.md` sections before merging:

| Challenger section | Review severity |
| -- | -- |
| Blockers (`[CRITICAL]`) | `critical` or `high`; promote to `critical` only with independent corroboration, e.g. Step 4 CONFIRMED or matching evidence from another agent. Without required verification retain a separate open concern, never downgrade uncertainty into an actionable high finding. |
| Concerns (`[HIGH]`) | `medium` |
| Nitpicks (`[LOW]`) | `low` |

Never drop challenger candidates from validation. Publish only parent-CONFIRMED claims; retain unresolved concerns separately.

When `blind-solve.md` exists:

- Compare its blueprint against the diff and other agents' findings.
- Add `### Design Divergence`, listing differences from the change's approach ranked by impact.
- For each divergence distinguish a genuine miss from context the blind-solve agent may have lacked: prior decision, incident, constraint.
- Cross-reference divergences already covered by another finding; do not duplicate them.

No `blind-solve.md` (skipped or FIX/REFACTOR/CHORE): omit the section entirely, with no placeholder note.

Intended behavior (always): the `Summary:` field opens with `Intended behavior: <verdict>` from the first line of `sw-engineer.md`; copy the full `Intended behavior: <verdict> — <basis>` into the body's opening aggregate review summary. Verdict `no` or `partly` → only `intent: contradicts` and `intent: undeclared/unimplemented behavior` findings stay at least HIGH; `intent: outside project scope` remains MEDIUM unless independently evidenced consequences justify higher severity. Line missing (agent skipped or failed) → `undetermined` plus a Review Confidence note naming the gap. Never infer `yes` from a plan or description.

## Report header

The file MUST begin with the template's `---`-delimited YAML metadata block: opening `---` on line 1, all template fields in order (including `Review contract:`, `Rating scale:`, `Readiness:` and `Gate:`), closing `---`, then body. No HTML comments (`<!-- ... -->`) or prose before the block; the orchestrator reads it verbatim as the reply header. Missing `---` head breaks terminal output.

After `Legend:`, write this line as its own paragraph: `Axes: Gate = CI merge gate at the reviewed source, or a premise rejection · Outcome = source judgment · Readiness = verification state; each axis is read on its own.`

| Field | Value or rule |
| -- | -- |
| `develop-review:` | Target: file / dir / working-tree diff. |
| `Title:` | `develop-review — <target>`; required by the report-delivery hook. |
| `Date:` | `<DATE>` |
| `Commit SHA:` | Literal `<REVIEWED_COMMIT_SHA>` plus `<REVIEWED_COMMIT_KIND>`. A path/diff review identifies the working-tree base, including dirty changes, and a diff review of a branch with commits also records `reviewed range <base>..working tree`; an implicit `--worktree` diff uses the frozen `committed worktree source; reviewed range <base>..<head>` label. Never relabel a working-tree target as clean committed source. An unavailable identity remains explicit. |
| `Change Type:` | Classify change INTENT from the diff; never file-count heuristics or commit-message prefix. Fix and feat can touch the same files. |
| `Scope:` | Comma-separated key changed py files; cap ~5. |
| `Focus:` | Scope-label em-dash one-line description of what the change does, from the diff, not commit message. |
| `Agents:` | Comma-separated agent names with output in `$RUN_DIR/`. |
| `Review contract:` / `Rating scale:` | `1` / `source-5-v2` |
| `Readiness:` | `complete`, `blocked`, or `incomplete`, matching the envelope. |
| `Reviewers:` | Actual scoped assessments per the additive attribution rules above. |
| `CI:` | Actual CI evidence supplied by the parent, otherwise `N/A (no CI evidence supplied)`. Identify static checks and any authorized parent validation separately in the body; never fabricate a CI result or treat static analysis as a test run. |
| `Gate:` | `REVIEW_V1_PASS`, `REVIEW_V1_BLOCK`, or an evidenced `REVIEW_V1_REJECT_<GROUND> @<sha>`. |
| `Outcome:` | APPROVE / MINOR_EDITS / MAJOR_REVISION / INSUFFICIENT_BUT_PROMISING / REJECT / literal null. |
| `Summary:` | One line, at most 100 characters: `Intended behavior: <yes/partly/no/undetermined>` plus a brief overview when space permits; full basis and 1–2 sentence overview belong in the body. |
| `Confidence:` | Aggregate score — key gaps. |
| `Next steps:` | Comma-separated blockers + high-priority actions, max 5. |
| `Path:` | `→ <REPORT_DIR_LITERAL>/review-report.md` |

`Change Type` means what the change DOES: `fix` corrects wrong behavior; `feat` adds capability/API; `refactor` restructures the same behavior; `perf` makes the same behavior faster; `docs` changes docs/comments only; `ci` changes the pipeline only; `chore` is deps/tooling; `test` changes tests only; `mixed` combines intents.

## Review confidence

- For `codex.md`, put unique findings under `### Codex Co-Review`. Same file:line → keep the agent version and mark `also flagged by Codex`.
- Codex confidence uses only the numeric `confidence` field from the bridge envelope with `status: complete` for a single call or single-wave partition, using the evidence in `cross-validation.md`. Null, blocked, timed-out, or absent envelopes and other non-complete replies contribute no score. A completed reply without a numeric confidence in [0, 1] also contributes no score. A partition of several waves has no single envelope number. Use the partition lane score and qualified gap lines derived by the parent and retained in `cross-validation.md`, never one wave's reply. Verify that all expected groups have numeric scores, and the lane score equals their minimum. Use the original `splits[].confidence_gaps` rows across all waves to check the qualified lines. The lowest-scoring group with the smallest group number keeps its deductions, and every other group gets `(-0.00)`. If only the original rows and derived score were retained, qualify the lines by this rule before carrying them into **Gaps**. Treat a missing group, an unscored group, a skipped file, or insufficient or inconsistent partition evidence as an unscored lane. Before carrying any Codex lane score, check that the gap lines are well formed and that 1.00 minus their deductions equals the score. Leave the lane unscored when its gap accounting is missing or inconsistent. Use a dash for unscored lanes and exclude them from min, median and aggregate. Name an unscored Codex lane once under **Gaps** with its observed cause. Give the missing or unscored groups, any evidence or gap accounting failure, the envelope's closed-set `confidence_null_reason` code (`not-recorded` for a stored envelope without that field), or `peer-unavailable` when the bridge was absent and no envelope exists, as applicable. The scored Codex lane's gap lines (`confidence_gaps` lines from a single envelope or the qualified partition lines) are carried into **Gaps**, deduction first, as `- (-0.NN) Codex: <limit>`; the bridge applies no ceiling, so this report's ceilings still apply on top.
- Review agents do not execute reviewed code, examples or tests. They may run installed static analyzers and dependency audits without fixes, with caches and temporary output under `$RUN_DIR`, within existing authorization.
- Exhaust allowed static checks. A child inspection-only restriction does not prove the parent lacks an authorized runtime check; record the actual authorization/capability boundary. Feasible undone parent work means incomplete.

**Confidence ceilings.** Report the minimum and median of numeric reviewer confidences under `### Review Confidence`. Use the median capped by the lowest applicable ceiling for both the `**Aggregate**` score and the `Confidence:` score. Name the binding ceiling's reason first among the header's key gaps. Apply ceilings independently, without stacking or a floor. If no reviewer supplied a numeric confidence, report the aggregate and header score as `unavailable`.

| Coverage condition | Ceiling |
| -- | -- |
| Readiness `incomplete` | 0.70 |
| Readiness `blocked` | 0.80 |
| Reviewed code not executed on a code target (no authorized test or probe ran against the reviewed source) | 0.80 |
| A unit dropped by the cap or left unslotted after promotion | 0.85 |

**Gaps excluded from the score and `Confidence:` header.**

- Challenger's instructed `--no-codex` skip is covered by the dedicated co-review. If that lane lacks a score, report its cause once as above.
- The reviewer host OS is never a Confidence gap.
- A missing or out-of-spec Python package is never a Confidence gap. State that the package is provisionable in a local ephemeral environment. For an affected claim, state the unavailable check, package and declaring spec `file:line`, and name the targeted check that would close it under `Next steps`. Name `dev_env_provision.py --repo <root> --probe-import <module>` before the targeted check. Review agents never close it by installing anything.
- Absent hardware can leave a check unverifiable. Name exactly the absent hardware class (e.g. CUDA on a host without an NVIDIA GPU) and the specific check it prevents, nothing broader, written as `not reproducible on this host: requires <CLASS>`. Any confidence effect comes through the applicable ceiling.
- Cite evidence that closes a gap under `### Review Confidence`. Omit `(-0.00)` closures from **Gaps**.

## Publication validation

Preserve a supported source judgment when unavailable tooling, runtime evidence or independent verification blocks readiness. Such limits do not alone force source_outcome/source_rating to null; null requires source evidence insufficient to judge. Record missing independence as an open validation obligation, never a confirmed finding. Keep missing reviewer coverage, feasible undone checks, actual failed gates and required checks visible; complete feasible authorized work before delivery, and never claim unconditional approval or merge readiness while blocked/incomplete. The develop review remains read-only; report actual parent validation evidence separately from child static checks and unavailable runtime checks.

1. Follow the loaded candidate-validation protocol. Do not infer confirmation from confidence or severity. A claim you add or materially strengthen beyond the parent's `cross-validation.md` is not published as confirmed: record it in `review-validation.json` as a candidate with null disposition and one `open_concerns` entry (owner: parent, next_check: validate the claim), keep it out of `findings.jsonl`, and list its candidate IDs in the envelope's `new_claims` array (empty when none) so the parent validates them before delivery.
2. Write `<REPORT_DIR_LITERAL>/review-validation.json`: contract_version=1, rating_scale=source-5-v2, aggregate source_outcome/source_rating/readiness/readiness_reason, returned/missing assessments, all candidates, and durable open_concerns. Aggregate readiness=complete only when every assessment is complete and open_concerns is empty. A missing required role (presence=missing) has readiness=incomplete; it, like any null candidate, makes the aggregate incomplete, overriding blocked, also under a null aggregate outcome. Header fields mirror the envelope.
3. Write `findings.jsonl` containing every confirmed actionable candidate exactly once. Every row carries contract_version=1, validation_status=CONFIRMED and candidate_id referring to the matching CONFIRMED candidate. Preserve stable finding IDs separately. Never put unverified concerns in this collection.
4. The report's Open Concerns names every obligation ID/owner/next_check/closure. Feasible undone checks mean incomplete; genuinely unavailable prerequisites after feasible checks mean blocked. Neither permits unconditional approval or a merge-readiness claim.
5. Null judgment means absence of source judgment supported by returned assessment evidence, never rejection. REJECT requires documented binding conflict and an evidenced terminal ground; fixable defects mean MINOR_EDITS or MAJOR_REVISION according to evidenced impact and repair scope. INSUFFICIENT_BUT_PROMISING means substantially incomplete source implementation with a good initiative, never missing hardware/process evidence. Historical reports retain their original five-rating meanings.
6. `APPROVE` never stands beside a CONFIRMED `critical` or `high` finding. Use `MINOR_EDITS` or `MAJOR_REVISION` for the required source change according to evidenced impact and repair scope. `APPROVE` beside `blocked` or `incomplete` readiness is valid when no source change is required. Summary and Next steps name the open verification without claiming merge readiness or unconditional approval.

## File output and return

Write the consolidated report to `<REPORT_DIR_LITERAL>/review-report.md`. After `## Confidence`, append `## Source Files` using `Glob(pattern='*.md', path='$RUN_DIR')` to inventory source handovers.

Return ONLY compact JSON, preserving this envelope. Use JSON `null` for `confidence` when the aggregate is unavailable.

```text
{"status":"done","findings":N,"severity":{"critical":N,"high":N,"medium":N,"low":N},"file":"<REPORT_DIR_LITERAL>/review-report.md","confidence":0.N,"new_claims":["<candidate_id>"],"summary":"<one-line verdict>"}
```
