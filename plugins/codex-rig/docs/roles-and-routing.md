# Codex Rig — roles and routing

[📖 Codex Rig README](../README.md)

How portable role routing works, parallel execution, orchestration and cost control, and the optional codemap-py structural context. The defaults are a fair starting point; adjust routing once you see which specialists your own work leans on.

## 🔗 How portable role routing works

| At a glance |  |
| -- | -- |
| Use when | Work benefits from an independent specialist |
| Route | Runtime blank agent with the role card injected, else inline role pass |
| Owner | The parent reconciles outputs and owns final acceptance |

The canonical policy is [`shared/specialist-orchestration.md`](../shared/specialist-orchestration.md#delegation-lead-and-model-routing).

1. The parent determines whether work actually benefits from independent specialist.
2. It reads and hashes `roles/<role-id>/ROLE.md`.
3. It builds narrow context pack: objective, relevant evidence, exclusions, concrete questions, output contract, and stop rule.
4. It asks runtime-provided blank/default subagent to follow complete role card before context pack.
5. If no safe subagent route exists, it performs inline role pass and reports that independence is false.
6. The parent reconciles outputs, inspects executable evidence, and owns final acceptance.

- Passing only role name or path is not role injection. A task name records provenance only; it does not select custom profile.
- General role fallback is permitted for route absence or rejection before substantive work. Code Review also permits its existing separate parent-sequential fallback after substantive specialist evidence is rejected: preserve that evidence as unaccepted and perform fresh parent inspection. Neither route permits fallback merely because a specialist disagreed or found a problem.
- For every routed pass, Codex Rig records role ID, card hash, attempted and selected routes, fallback reason, observable model/effort, requested and observed controls, independence, nesting depth, and material fidelity limits.
- Read-only specialists return findings or executable probe requests; the parent saves responses and owns authorized scratch execution. Review and investigation do not grant source-edit authority.
- Typical high-value splits are implementation versus tests, architecture versus migration docs, or CI diagnosis versus static analysis.
- Use delegation only when two or more disjoint workstreams can proceed without duplicating same context. Narrow work stays in parent when handoff cost would exceed its value.

### Parallel execution

The package covers capabilities Codex can currently install and verify. It includes a local native-question provider and no native bundled agent registrations.

- Parallel work uses runtime blank agent with exact role card injected when that route is available; inline role pass is serial fallback.

> [!NOTE]
>
> Persistent named-agent routing remains platform-blocked until Codex exposes verifiable custom-agent selector.

- **Execution selector:** Implement and Manage use `--execution=serial|parallel-read|parallel-write|auto`.
  - An explicit invocation value wins over `CODEX_RIG_EXECUTION`, which wins over the default `auto`; a launch-wide default can be selected with `CODEX_RIG_EXECUTION=auto codex`.
  - `auto` keeps narrow work on the lightweight parent path and uses bounded native delegation only when useful disjoint ownership and observed tool controls permit it. It never selects the portable route.
  - `parallel-read` selects the promoted read-only route; planned parent mutations need exact-digest approval.
  - `parallel-write` rejects before dispatch, `serial` remains parent-serial, and unknown values reject before dispatch.
- **Fan-out rules:** the parent fixes routes and narrow context packs first, dispatches approved work in one wave when the runtime supports it, and joins every handoff before acceptance.
  - Fan-out never expands scope, overlaps ownership, bypasses approval, or accepts unjoined output.
  - Unsafe or unavailable fan-out becomes `serial-fallback` with equal gates.
- **Token admission:** each wave freezes a positive token ceiling and per-node reservations before dispatch.
  - Admission stops before the first node that would exceed the ceiling and unstarted nodes are re-planned serially.
  - The host has no provider-enforced per-child usage cap, so actual context may exceed a reservation and telemetry reports any overrun.
- **Production write route:** only `code-remediate` has a parallel write lifecycle (isolated worktrees per bucket, parent-reconciled integration, rollback and non-force cleanup).
  - Generic portable writes stay disabled.
  - Independent buckets run in parallel by default; indivisible, dependent, or capacity-limited work continues parent-owned or sequentially with the reason recorded and no approval prompt.
- **Commit grouping:** With an explicit topic-commit choice and disjoint work buckets, each worker prepares one local commit after targeted checks. The parent verifies the integrated commits with the configured full suite before advancing the local branch. All-at-once mode can use parallel patch workers and creates one final parent commit.
- **Measured speedups:** two matched live pairs measured `1.6091x` and `1.0791x` with token multipliers `1.0024x` and `0.9976x`. These are workload-specific observations, not guarantee. `shared/parallel_telemetry.py` retains only privacy-minimized timing and token counters.

The split schema, approval allowlist, synchronization gates, runtime evidence, telemetry, fallback, and promotion lifecycle are defined in the [parallel execution diagram](../assets/images/parallel-execution-architecture.svg). See the [canonical G0–G8 execution flow](../assets/images/parallel-execution-architecture.svg) for forked dispatch and synchronization chart.

**Parallel execution architecture — animated G0–G8 flow with approvals, tiers and failure modes**

![Codex Rig parallel execution: G0–G8 gate flow, capability tiers, approval allowlist and failure responses (animated)](../assets/images/parallel-execution-architecture.svg)

Operator rollback is deliberately procedural:

1. Disable the affected skill's parallel opt-in without changing the frozen plan or its digest.
2. Preserve completed outputs, terminal child evidence, parent joins, and the original quality gates.
3. Serially execute only unfinished work; never replay completed nodes.
4. Retain failed or conflicted worktrees and stop when cleanup or repository state is ambiguous.

## 💰 Orchestration and cost control

| At a glance |  |
| -- | -- |
| Guardrail | Stall ledger with one advisory escalation |
| Waits | `timeout_ms: 60000`, 30-minute default per-agent deadline |
| Sandbox | Optional, `--sandbox` on `code-review` and `code-remediate` |

- Role cards preserve their assigned reasoning effort and execution boundaries without pinning a model. Architecture and security roles remain explicit-selection, read-only advisory passes. The parent owns integration and executable acceptance.
- **Stall guardrail:** two consecutive primary work cycles without material progress, or three evidence-backed unsuccessful primary attempts since the last material progress, trigger a persisted stall ledger and one advisory escalation.
  - Escalation order: supported higher reasoning effort first, then next permitted tier.
  - If no safe route exists or that action fails, Codex Rig stops and asks the user with consolidated evidence, rejected alternatives, and a recommended next step.
- The primary goal stays fixed through reviewer setup and artifact repair; auxiliary work cannot count as primary progress, and an open acceptance condition alone is not a stall.
- Child-agent waits use `timeout_ms: 60000`, shortened for the host's update cadence or nearest child deadline, with a 30-minute default per-agent deadline.
  - Honor the tool's timeout bounds: report early for a short progress-update budget; if a child deadline is closer than the minimum wait, use that minimum and disclose delayed deadline observation without extending the deadline.
  - Complete useful parent work before waiting; never poll with `list_agents` or `sleep`.
  - Report state changes and required cadence updates, coalesce unchanged empty returns, and check deadlines after every return.
  - This reduces repeated wait output; it does not hide the terminal's built-in banners.
- PR-specific helper preparation loads only for PR workflows; wait details have one canonical owner, loaded before waiting.
- **Optional sandbox:** `code-review --sandbox` and `code-remediate --sandbox` request confinement for executable checks.
  - Ordinary checks use current host permissions by default.
  - Review results include an execution safety assessment bound to the PR and commit.
  - Remediation uses ordinary execution for an authenticated safe result on the same clean revision.
  - Explicit `--sandbox` takes precedence. Unsafe code retains its automatic protections.
  - A check requiring unavailable confinement is reported without launching it.
- Workflow helpers expose their current options through packaged `--help`; skills batch help checks for helpers already needed on the selected path, and a failed check blocks the affected helper invocation.
- Targeted pytest runs in fix and acceptance loops add `-p no:xdist` when neither command nor pytest `addopts` requests parallelism, because plugins such as `pytest-rerunfailures` open a localhost socket whenever xdist is installed and the sandbox blocks it.
  - The full suite normally runs once at the canonical gate. PR reviews reuse completed CI jobs for the reviewed revision and configuration.
  - If pytest’s optional worker infrastructure hits a denied localhost bind before collection, the gate workflow retries the full selection in the sandbox with xdist disabled when worker semantics are incidental.
  - With sandbox-only execution, the review reports any check that still needs unavailable worker capabilities.
  - `shared/test_targets.py` picks per-loop tests from the change set.
  - When every changed path is user documentation, Code Review, Code Remediate and Challenge Resolve skip the full suite and list it as a zero-weight confidence gap instead.
- Fork reviews and remediations use ordinary host permissions by default.
  - The parent inspects what each proposed command would load.
  - Specific evidence of a reachable hazard, or an explicit sandbox request, selects confinement.
  - An authenticated safe review of matching inputs carries forward.
  - Remediation patches suspicious changes before running affected checks and reassesses the edited inputs.
  - See [Contributed Code Execution](../shared/native-skill-contract.md#contributed-code-execution).

<a id="-optional-codemap-py-structural-context"></a>

## 🔗 Optional codemap-py structural context

| At a glance |  |
| -- | -- |
| Provider | [codemap-py](../../codemap-py/README.md), probed through `shared/codemap_adapter.py` |
| Dependency | None at runtime; absence falls back to bounded file inspection |
| Artifact | `codemap-context.json` |

`challenge-resolve`, `implement`, `investigate`, and `optimize` select a route and probe the [codemap-py](../../codemap-py/README.md) plugin once at a bounded decision point via `shared/codemap_adapter.py`, then persist the result in the run artifact; specialists consume that artifact first.

- `code-review`, `code-remediate`, and `implement` must run the probe whenever changed or target files include Python, so every such run records why structural evidence was present or absent.
- Specialists may add at most three targeted follow-up queries each.
- **Routes:** an exact localized edit with no unresolved structural fact uses `skip`; one unresolved fact uses the matching single route; broad or unknown scope uses the `standard` batch. An explicit structural request overrides `skip`.
- **Status:** the adapter reports one of `available`, `absent`, `stale`, `incompatible`, `degraded`, `stale+degraded`, or `skipped`. `skipped` means no Codemap subprocess was selected and is not structural evidence.
- **Fallback:** absence and incompatibility are non-fatal; the workflow falls back to bounded file inspection. Required means the adapter runs and persists `codemap-context.json`; it never means Codemap must be installed. Codex Rig has zero runtime dependency on it.
- **Launcher:** when an active installed Codemap skill's launcher is outside PATH, pass its plugin root through `--provider-root`. Explicit `CODEMAP_BIN` retains precedence. The adapter never scans versioned caches or installs dependencies, and provider presence is not proof the index matches the review worktree.
- **Not applicable:** `manage`, `sync`, `agent-shims`, `calibrate`, `profile`, and `kaggle` have no Python call-graph subject. Full protocol: `shared/codemap-contract.md`.

See also: [Codex Rig — quality gates and artifacts](quality-gates.md) · [Codex Rig — PR review to remediation](pr-review.md) · [Codex Rig — network access and command preapproval](approvals-and-network.md) · [Codex Rig — operations](operations.md) · [Codex Rig — design notes and package reference](reference.md)
