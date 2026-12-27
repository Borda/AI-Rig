# Develop — how it works

[📖 Develop README](../README.md)

A short tour of how develop organises work, how its review and challenge loops run, and what report and Codemap context you get back.

## How develop works

| At a glance |  |
| -- | -- |
| Work organisation | Small work uses a concise plan and self-challenge; medium/large work keeps independent plan challenge |
| Review loops | Cumulative progress table from the ledger helper; default 4 review rounds after the baseline |
| Reports | Include the full reviewed commit SHA and keep source judgment apart from verification readiness |

### How work is organised

Small implementation:

- Uses a concise plan and a brief parent self-challenge (not independent).
- Accepts the plan within existing authority.
- Uses useful bounded execution ownership or indivisible parent execution.
- Ends with consolidation, independent result challenge and relevant verification.

Medium/large work retains independent plan challenge before acceptance.

> [!NOTE]
>
> When foundry is absent, a separately spawned `general-purpose` reviewer with the challenger role prompt supplies independent coverage and is labelled as the fallback in the final report; a parent self-challenge never supplies that coverage.

Principles:

- Approval prompts only for actual missing authority or protected decisions; reuse accepted parent plans and establish core acceptance before optional expansion.
- Validate a coherent bounded outcome or split it into smaller outcomes, then complete the active branch depth-first using a compact task map and context limited to the active piece, dependencies, and interfaces.
- Complete required leaf challenge and verification before dependent work; dependency-ready siblings with agreed stable interfaces and disjoint owners may proceed.
- Unknown causes or design choices first become bounded investigation or decision prerequisites; parent consolidation retains required gates.
- This replaces broadly open workstreams and far-ahead detail to reduce context, coordination, and rework; that benefit is expected, not measured.

### Review and challenge loops

| At a glance |  |
| -- | -- |
| Progress table | Cumulative old/new table, shown in the reply after each newly validated challenge |
| Score weights | `20/10/6/4/2/1` |
| Round budget | A default of 4 review rounds after the baseline when none is stated; none for a request to repeat until clean or resolve all findings |
| Early stop | Only low and nit findings open; outcome `converged-no-medium`, never clean |

Progress tables:

- They come only from the ledger helper and include reconciliation of previous dispositions and current carried, repeat-route and new findings for all tiers and security.
- Old means a known invariant, including closed history, rather than only previous-row carryover.
- Reviews run before a ledger are disclosed as pre-ledger prose, never invented table rows.

Activation:

- Repeated review/fix requests, a second independent review of the same change, or a repeated skill review/fix cycle activate the full loop before the next reviewer dispatch.
- The loop brings its stop rules and round budget (a default of 4 review rounds after the baseline when none is stated, none for a request to repeat until clean or resolve all findings).

Loop behaviour:

- Review loops fix feasible authorized findings, and investigate repeated signatures; structural labels alone do not stop remediation.
- Completion prompts ask only for a missing decision or authorization, regardless of report length, and already-authorized next steps continue.
- Concrete gates for fresh scope, paid execution, sensitive or destructive actions, and remote changes remain in force.

Each round:

1. Challenges and collects findings.
2. Reports the cumulative old/new table.
3. Checks for long-unresolved findings: findings of `medium` or above still open for a third round, counted across linked runs, are grouped by shared cause and their history goes to the advisor tool or Codex (requires `bridge` plugin), which weighs a redesign against more patches; the user decides. When the repeats of earlier findings exceed 15% of the findings that were open in the last earlier round of the same scope, the three components with the heaviest repeats go there at once and are not patched before that decision. A redesign has to remove logic; when a later round names the component again, only removal or a documented limit is left. The loop ends when a full review of changed code no longer improves the score enough: when it rises or stays, or falls by less than half twice in a row, counted over all linked runs. Another full review is refused then; you choose between removing the failing part, going back, or accepting the rest as limits, and one last check follows. Each batch of fixes is checked by a fresh reviewer on its own first.
4. Resolves feasible authorized findings and escalates unfixable `security`/`critical`/`high` findings.
5. Repeats until clean, plateau/non-convergence or an eligible early stop (only low and nit findings open; outcome `converged-no-medium`, never clean), subject to authority, evidence, recurrence, stricter caller budgets and the default 4-round budget (not applied to an until-clean or resolve-all request).

The progress table:

- The table is `Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score`; open and fixed-pending-verification signatures split into old and new, while verified-fixed and rejected findings stay excluded.
- Security and critical have separate columns; score weights remain `20/10/6/4/2/1`.
- A loop that continues in a linked run keeps one table: every round since the first one, numbered through.
- Before any completed round, no progress table is printed.
- The reply that ends a turn in which a round was validated shows the whole table; later replies without a new round do not.
- Pending reviews and unrelated status updates do not repeat it; final handoffs retain their canonical Results table.
- Each open finding needs a recorded fix, escalation, or justified deferral; chat table timing has no machine-readable delivery receipt.

> [!WARNING]
>
> When a round's challenger reports its Codex cross-check out of credits (`codex_blocked: quota`), later rounds run the challenger without Codex and never switch to a `bridge:review` route. No further security-filter review runs: it is reported blocked with the quota cause and the options (wait for the provider reset, or decide), never as a pass.

Other loop rules:

- A 1,500-output-token reviewer target is hard only when the runtime supports it; findings are never dropped to meet it.
- Before the baseline review of a diff the parent or its resolver wrote, the author records an attestation (invariant, sibling routes, consumer, failing-before/passing-after check) and fixes the gaps it exposes; the reviewer never sees it and it never counts toward scoring.
- Each round's cost lands in an advisory `loop-metrics.jsonl`.
- Adversarial workflow reviews include unchanged downstream consumers and the next ordinary user action, checking whether local success actually establishes the promised outcome and recording untested handoffs.

### Reports and Codemap context

| At a glance |  |
| -- | -- |
| Review reports | Full reviewed commit SHA; source judgment kept apart from verification readiness |
| Codemap context | Ships with develop; structural queries still require the `codemap-py` plugin |
| Fallback | An unavailable CLI or local contract retains the file-read fallback |

Reports:

- Code review reports include the full reviewed commit SHA and distinguish source judgment from verification readiness.
- Local path reviews identify the base commit even with `--worktree`, since existing worktrees and absolute targets may contain uncommitted changes.
- Feature, review, fix, refactor, diagnosis, and plan report examples use short descriptive fields.
- Writing requirements are separate notes; completed reports replace fields with observed values and omit the notes.

Codemap context:

- Optional Codemap context and index-gate guidance ship with develop, so loading them does not depend on another plugin's private shared directory.
- The host-provided active installation takes precedence over other cached versions.
- Structural queries still require the `codemap-py` plugin; an unavailable CLI or local contract retains the file-read fallback.
- Codemap review batches retain each child's success, freshness and scope metadata; failures are not empty answers.
- Package initializer changes stay in the affected-module scan.
- Codemap reuse requires the same project/index/query, including flags; review-to-resolve cache stamps include the canonical index path.
- Static test links and mocks are not measured coverage, and source/test-quality reads remain available.

Helpers and inputs:

- CI log extraction uses `dev_ci_log_fence.py` to label the full saved log and bounded preview as untrusted evidence, with complete fresh-token fences; log text never becomes workflow instructions.
- Invocation arguments in all six development workflows are staged as data before parsing, keeping quotes, newlines and shell metacharacters literal.
- Shared plan extraction loads the same input within its own Bash call.

Batch recovery:

1. Keep a fixed failed-test list with `dev_test_targets.py --check-record <record> --expect-exit 1 --save-failures <list>`.
2. Rerun that list through `--tests-from <list>`.
3. The green check validates a completed nonempty run with `--check-record <record> --expect-exit 0`, so new edits cannot silently change the tests used to attribute a batch failure.

See also: [Develop — plan, feature, fix, refactor](plan-and-build.md) · [Develop — debug, review, setup](debug-review-setup.md) · [Develop — workflows](workflows.md) · [Develop — configuration](configuration.md) · [Develop — troubleshooting](troubleshooting.md) · [Develop — reference](reference.md)
