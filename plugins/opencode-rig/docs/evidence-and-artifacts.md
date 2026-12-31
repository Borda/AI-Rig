# OpenCode Rig — evidence and artifacts

[📖 OpenCode Rig README](../README.md)

What a run writes under `.opencode-rig/`, how finalization fails closed, and how findings, refresh and release gating work. This is the page to read when a run ends `stale`, `blocked` or `in_progress` and you want to know why.

| At a glance |  |
| -- | -- |
| Use when | A run will not complete, or you audit what a run proved |
| Related | [Workflows](workflows.md) · [Tools](tools.md) · [Design boundaries](design-boundaries.md) |

______________________________________________________________________

## Evidence and artifacts

### Run directory

A run lives under `.opencode-rig/runs/<skill>/<run-id>/`:

- `run.json` is the authoritative record: scope digest, inputs, outputs, gates, findings summary, review evidence, loop summary, limits, and status.
- `gates/` holds immutable per-execution JSON receipts and logs, a summary, and append-only `receipts.jsonl` history; rerunning a gate preserves its earlier samples.
- `findings.json` holds the validated inventory and its coverage map.
- `loop.jsonl` is append-only; a terminal record supersedes the scored record of its round without rewriting history.
- `report.md` is the human-readable result, written only when a run completes.

### Scope digests

- Only Git-reported working-tree changes mark a scope dirty.
- Explicitly selected unchanged files remain hashed with an empty status.
- Committed inventories describe an immutable commit.
- Paths sort by exact UTF-16 code units, retaining distinct Unicode spellings.
- If a prior working-tree digest changes under these rules, refresh the run and repeat its checks and review. For an immutable scope, start a replacement run.

### Gate receipts

- Concurrent checks retain all receipts.
- Finalization waits for outstanding checks and requires a current pass for each applicable ID and command.
- A file-based gate needs the full scoped list in inventory order.
- Rerun a changed command under its original ID.
- Changes to root Make, npm, pre-commit or pytest definitions invalidate receipts even outside the selected paths.
- Refresh after removing a check to retain its history without requiring it again.
- Commit-scoped checks, including manual substitutes, require the recorded commit checked out with clean source and matching scoped bytes. Historical review alone still reads Git objects.
- A release needs a clean scope and a nonempty `package-files.txt` recorded as an output inside its run directory after package verification.
- If a process stops with a check marker or write lock outstanding, verify the owner has stopped and start a replacement run.

### Finalization

Finalization fails closed.

- Source drift marks the run `stale`; a failed gate, missing review, open remediation finding, or non-converged loop leaves it `in_progress` or `blocked`.
- Gate receipts certify the recorded scope only when every post-gate snapshot matches it; a batch with observed source changes retains its samples without certifying any digest. Refreshing or reverting source cannot make those samples current.
- An executed rerun supersedes the earlier pass even if a later checkout or scope check throws.
- A failed receipt write keeps finalization blocked.
- Commit and release gates also check Git reflogs for temporary HEAD changes.
- File edits made and reverted within a single gate remain outside these boundary checks.
- Sandbox checks compare project definitions before and after execution, including the contents of targets reached through relative links inside the copy.
- To adopt edited source you must call `rig_evidence` with `action: "refresh"` and a reason, then rerun the affected gates.
- Deleted output files use the same empty-bytes SHA-256 as their scope entries, so implementation handoffs preserve their digest through review.

### Release readiness

`rig-release` reports release-scope and pre-existing findings separately.

- Release scope needs proof that the release causes the problem, such as a run of both versions. An open critical, high or medium finding in scope blocks readiness until fixed or explicitly waived by name in this run. A release gets one round of finding and fixing. The skill keeps no record between runs: say that the round is over, and a medium finding your earlier report does not list is recorded for the next release and blocks nothing.
- A vulnerability in a shipped dependency blocks only when the release changed what the package declares and added or moved that dependency.
- A finding of unproven origin is recorded as pre-existing, marked `unverified`, and never blocks.
- Wrong or too broad release texts are corrected, not reported as findings.
- Failed required gates always block, even for baseline failures. You cannot waive or defer them.

### Findings

Findings must be validated against source.

- Every finding ends in exactly one bucket: `fixed`, `rejected`, `deferred`, or `accepted-risk`.
- A terminal bucket requires a disposition.
- Remediation binds `source_run_id` to the source inventory and must reconcile every source finding ID before finalization.
- Blank reviewers or coverage entries cannot certify review.
- A frozen implementation retains severe finding IDs through refresh, and needs evidence disproving each one or a current converged loop addressing it.
- Reviewer identities and `verified_by` are supplied strings rather than authenticated session attestations; independent review and fixed-finding verification remain instruction-enforced.

### Refresh

Refresh may resume a stale run or a run blocked only by missing evidence: name its explicit `run_id`, provide a reason, and rerun evidence invalidated by the new scope.

A recorded non-converged loop stop cannot be reopened by refresh; start a replacement run citing the stopped run ID.

### Gate exemption and documentation-only remediation

A project without configured gates passes `gate_exemption` and its manual substitute at run start, then executes and records that substitute through `rig_evidence` with `action: "record"` and `decision: "Manual check passed: <evidence>"` or `"Manual check failed: <evidence>"`.

A documentation-only remediation, where every changed path is user documentation such as a README, `docs/`, or prose `.md`, `.rst`, or `.txt` files, runs only the gates that check those files, or that exemption with a docs check when every detected gate runs the test suite, so the full test suite does not run; the skipped suite is recorded as a limit that never lowers confidence. Configured suite commands such as `pytest -q` and `python -m pytest -q tests` qualify. Unknown flags, compound shell commands and additional Make targets stay required. Any other changed path runs every configured gate.
