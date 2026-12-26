# Codex Rig — quality gates and artifacts

[📖 Codex Rig README](../README.md)

Quality gates, evidence artifacts and where workflows write them. The gates exist so a "done" report comes with proof you can open and check.

<a id="-quality-gates-and-artifacts"></a>

## 📊 Quality gates and artifacts

| At a glance |  |
| -- | -- |
| Produces | `result.json`, gate logs and skill-specific evidence under `.reports/codex/<skill>/<timestamp>/` |
| Completes when | Requested output, explainable gate results, unresolved risks and validated `result.json` exist |
| Confidence | Evidence-backed, from named deductions only |

For user-visible changes in a repository with a changelog, the lead records the intent as a `- TODO:` entry when the plan is known, switches it to `- WIP:` when implementation starts and finalizes it after verification.

> [!NOTE]
>
> Review static content in the diff or run its consumer. Do not add tests or hooks that only check for literal text or keys visible in the diff.

Workflow artifacts commonly use this shape; exact files vary by workflow:

```text
.reports/codex/<skill>/<timestamp>/
├── result.json
├── gates.json
├── gates.txt
├── failed.txt
├── gates.checks.jsonl
└── skill-specific evidence
```

Completion requires requested output, explainable gate results, unresolved risks, and validated `result.json`.

- Shared helpers provide diff collection, PR evidence collection, gate execution, artifact validation, severity mapping, and result writing.
- Historical `.reports/codex/review/` and `.reports/codex/resolve/` artifacts remain readable fallback inputs; `code-review` and `code-remediate` are canonical names.

### Status and run state

- Each Code Review result keeps three status axes in `metadata.status_axes`:

  | Axis | Records |
  | -- | -- |
  | `gates_status` | Whether the executed gates passed |
  | `review_status` | Whether a review was assessed, unavailable or closed |
  | `review_decision` | The source recommendation |

- The overall `status` stays `pass`, `fail` or `timeout`; a failed review names every cause from a closed list of check ids, so a reader can tell a failed gate from unfinished verification or missing independent coverage.

- A Code Review run that stops before its result is promoted leaves `run-state.json` with the last checkpoint it reached, superseded by the promoted `result.json`; `skills/code-review/review_run_state.py classify <run-dir>` reports one state per Code Review run directory.

- A Code Remediate run that stops early leaves its own `run-state.json` with `remediation_status` and its own checkpoints, which the shared gap roll-up counts; the classifier does not read it.

### Gate environment and causes

- Each gate that does not pass records a cause, such as a missing Python package, an unwritable hook cache or an unreachable network, so environment limits are reported as such.
  - A checkout refused before the first gate is recorded once as a top-level refusal and no gate command runs.
  - Ignored files under `.reports/` and `.temp/` and inside a virtual environment (a directory holding `pyvenv.cfg`, except the checkout root itself) are not counted as source inputs, and an untracked `.DS_Store` or `Thumbs.db` does not make the checkout dirty.
  - `--tool-cache <dir>` gives pre-commit and uv a writable cache outside the checkout.
- `gate_env_provision.py` plans and builds a reviewer-owned environment for the selected test lane outside the checkout from packages the review base already declares, installed from default-index wheels; packages the change adds, direct references and index overrides stay with the contributor-code gate.
- `benchmark_claims.py` turns base-versus-head samples measured on one host into a verdict per claim:
  - Verdicts are `reproduced`, `not-reproduced`, `hardware-unavailable`, `no-benchmark` and `not-run`, each with host specification, method and spread.
  - The host class (operating system, architecture, accelerators) is recorded per run.
  - Only a required class this host does not have is reported as unavailable, naming that class and its probe evidence.

### Resume and retry

- Every skill keeps its normal closing gate after user intervention, recovery, compaction, or repeated invocation: resume at the first unmet checkpoint using still-valid evidence, and do not replace the required final summary/tables with an informal recap.
- On a retry, the runner verifies its new evidence in private. Readers can use the previous result while checks run.
  - Once the runner starts publishing, validation reports any incomplete publication.
  - Completed archives use `gate-attempts/<NNN>`.
  - The runner retains observations about damaged receipt-owned tracked inputs under `gate-diagnostics/<NNN>`, alongside the original receipt and any remaining bytes. It can also retain changed output logs there when the retry is bound to the same source.
  - If an older interrupted attempt’s diagnostic number is occupied, recovery uses the next free number and preserves the existing diagnostic.
  - Before running checks, the runner refuses to replace a log outside the previous receipt or publish over a damage marker.
  - If an existing tracked-source inventory might conflict and Git cannot list the tracked files, the runner retries that read once. A second failure stops the run before any gate command starts and preserves the current report.
  - If the inventory conflicts and the runner confirms a dirty checkout or unexpected commit, it runs no gate commands and publishes a failed checkout report at the usual path. It archives the previous complete report and preserves the conflicting inventory file.
  - A structured run bound to a commit uses one tracked-file list for the whole attempt.
  - If the runner detects a checkout change after a gate starts, it keeps the results of commands that finished, fails checkout verification, and disables the remaining workloads for that attempt.
  - Failed, timed-out, and missing-command checks retain their failure status.

### Confidence and handoffs

- Confidence comes only from named deductions; `shared/gap_ledger.py` is the schema owner for a run's `gaps.jsonl`, shared with the Claude plugins.

- `run_gap_records.py prepare --run <run>` prints the repository's listed known limits for this host before confidence is scored, so a limit the evidence still shows is recorded at `(-0.00)` and never deducted.

- New confidence sections show status, deduction, gap or limitation, and closure evidence in a four-column table; historical reports keep their original rendering.

- Confidence is evidence-backed. Every reported gap starts with `(-0.NN)` before its description; deductions total `1.00 - score`. See [shared accounting rules](../shared/quality-gates.md#confidence-deduction-accounting). Bands:

  | Confidence | Meaning |
  | -- | -- |
  | `<= 0.80` | Incomplete; continue recovery or report blocker. |
  | `0.80 < confidence < 0.85` | Very questionable; stronger evidence is required. |
  | `0.85 <= confidence < 0.90` | Cautious-low; objective recovery evidence and remaining limits must be explicit. |
  | `>= 0.90` | Fair, not automatic; material residual limits still belong in result. |

- Terminal handoffs keep verification results and evidence together in one `Check | Status | Evidence` table, using compact `Log` links. Other tables list file paths below as `- Item: file-path`. Machine records and historical reports retain full evidence and original rendering.

- Cosmetic handoff failures recover automatically by regenerating display fields from retained evidence; genuine evidence, verification and authority failures retain their gates.

See also: [Codex Rig — roles and routing](roles-and-routing.md) · [Codex Rig — PR review to remediation](pr-review.md) · [Codex Rig — network access and command preapproval](approvals-and-network.md) · [Codex Rig — operations](operations.md) · [Codex Rig — design notes and package reference](reference.md)
