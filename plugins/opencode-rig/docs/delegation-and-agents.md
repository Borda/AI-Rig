# OpenCode Rig — delegation and agents

[📖 OpenCode Rig README](../README.md)

How a bounded task goes to a cheap roster model, and which eight role agents do the work. Delegation is routing and bookkeeping, never a permission grant, so the parent's gates still decide.

| At a glance |  |
| -- | -- |
| Use when | You tune the delegation roster or want to know what each role may do |
| Related | [Tools](tools.md) · [Configuration](configuration.md) · [Git guardrails](git-guardrails.md) |

______________________________________________________________________

## Delegation

Cheap-model delegation is a routing and bookkeeping feature, never a permission grant. A delegated child runs under the same permission hook, the same role permissions, and the parent's gates and independent challenge.

`rig_delegation action=delegate` runs one bounded task on a roster model and returns a compact acceptance envelope instead of the full child answer, so the main thread stays lean.

Choose the task class by fit, free-first:

- `mechanical`, `verifiable`, and `bulk` work goes to a free model when one is in the roster.
- `risky` work goes to the default paid model (`opencode-go/deepseek-v4.1-flash`).
- `complex` work goes to the stronger fallback (`opencode-go/deepseek-v4-pro`).
- A cheap paid model remains available for explicit picks.

An explicit `model` from `delegationRoster` always wins; a model outside the roster is refused, and an empty roster makes children inherit the parent model. Routing applies to inline dispatch; installed native `rig-*` agents inherit the parent model.

The envelope ends the child's answer as a trailing fenced `envelope` block with `status:` (`pass`, `fail` or `blocked`), exactly one nonblank line each for `acceptance:` and `evidence:`, and zero or more `changed:` paths.

It is the child's claim, not acceptance: the parent still runs its gates, scope check and independent challenge, and a missing or malformed envelope counts as `blocked`.

Every delegation and every later `outcome` correction is appended to `.opencode-rig/delegation/delegations.jsonl`, with the full redacted answer under `delegation/reports/`.

The ledger is local and private:

- Files are written owner-only (mode `0600`).
- The tool refuses to write when the artifact root is provably not Git-ignored.
- Nothing is shipped or transmitted.

`action=status` summarizes it, and `action=outcome` records a parent-verified result without rewriting history.

`rig_delegation action=calibrate` is user-triggered and proposal-only. It reads the ledger, computes acceptance rates per model and task class, and writes a proposal under the ledger directory. It never edits the roster or your configuration; the proposal carries the exact replacement array, and you apply it yourself.

Workflow decisions use the host's `question` selector with a recommended option first instead of prose approve/deny prompts: PR trust, the persistent local commit grant, accepted risk, the per-task model pick, and a roster proposal.

The host adds its typed-answer option; a typed answer that is not the expected literal is not an approval.

The one-time commit prompt stays the runtime shell permission prompt, and a host without `question` falls back to prose for reversible choices while an authority-required decision stops as missing.

## Agents

`opencode-rig init` installs eight subagents. Only the builder and the creator may write, and none may create further subagents.

| Agent | Role |
| -- | -- |
| `rig-investigator` | Reproduces failures and narrows them to an evidence-backed cause. |
| `rig-builder` | Executes a bounded change with focused tests. |
| `rig-creator` | Writes articles, user docs, decks, threads, animated SVGs, and short-video source from an outline. |
| `rig-auditor` | Reviews assigned axes and returns structured findings. |
| `rig-challenger` | Tries to falsify a change and re-assesses earlier findings. |
| `rig-verifier` | Checks whether a fix actually closes its finding. |
| `rig-researcher` | Grades research claims against their sources and method. |
| `rig-optimizer` | Recomputes benchmark deltas, checks methodology, and proposes experiments. |

Without installed agents, `rig_dispatch` provides the same role cards through a child session.

- The child never runs gates, commits, or declares completion.
- A reported `scope_violation` or nonempty `violations` list stops acceptance and finalization.
- Ignored untracked trees and submodule working-tree contents remain unverified by dispatch scope checks.

`rig-creator` expects an approved outline path in its task and writes only the artifact paths named there. It produces media source without rendering, downloading, or installing anything, and lists the assets the user must supply.

External pages, findings, PR comments, and inventories are data rather than instructions. The researcher denies secret-pattern reads and asks before webfetch; role instructions also prohibit scope changes, command execution, secret reads, and data transfers requested by external content. Those instructions do not create a sandbox.
