# Foundry — how it works

[📖 Foundry README](../README.md)

Review and challenge loops, planning and delegation, codemap and QA, the shared quality stack, and how the agents relate.

| At a glance |  |
| -- | -- |
| Use when | You want the cross-workflow behaviour the shipped rules and skills apply |
| Covers | Loops, planning, Codemap and QA, quality stack, agent relationships and model tiers |
| Related | [Agents reference](agents.md) · [Rules and configuration](rules-and-config.md) |

<a id="-how-foundry-works"></a>

## 🧩 How foundry works

These are the behaviors the shipped rules and skills apply across workflows, so you know what to expect before you run them.

| Area | Covers |
| -- | -- |
| Review and challenge loops | Round structure, progress table, stop rules, Codex credit stop |
| Planning and delegation | Plan challenge, bounded outcomes, delivery principles |
| Codemap and QA | Codemap reuse rules, static versus measured coverage |
| Shared quality stack | Close-time gate stack, flaky-test retry, doctest and xdist handling |

### Review and challenge loops

Round structure:

- Review loops fix feasible authorized findings, and investigate repeated signatures; structural labels alone do not stop remediation.
- Each round challenges and collects findings, reports the cumulative old/new table, resolves feasible authorized findings, and escalates unfixable `security`/`critical`/`high` findings.
- It repeats until clean, plateau/non-convergence or an eligible early stop (only low and nit findings open; outcome `converged-no-medium`, never clean).
  - Subject to authority, evidence, recurrence, stricter caller budgets and the default 4-round budget (not applied to an until-clean or resolve-all request).
- After each round, findings of `medium` or above still open for a third round, counted across linked runs, are grouped by shared cause and their history goes to the advisor tool or Codex (requires `bridge` plugin), which weighs a redesign against more patches; the user decides. When the repeats of earlier findings exceed 15% of the findings that were open in the last earlier round of the same scope, the three components with the heaviest repeats go there at once and are not patched before that decision. A redesign has to remove logic; when a later round names the component again, only removal or a documented limit is left. The loop ends when a full review of changed code no longer improves the score enough: when it rises or stays, or falls by less than half twice in a row, counted over all linked runs. Another full review is refused then; you choose between removing the failing part, going back, or accepting the rest as limits, and one last check follows. Each batch of fixes is checked by a fresh reviewer on its own first.
- Each open finding needs a recorded fix, escalation, or justified deferral. Each round's cost lands in an advisory `loop-metrics.jsonl`.

Progress table:

- The table is `Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score`. Score weights are `20/10/6/4/2/1`.
- A loop that continues in a linked run keeps one table: every round since the first one, numbered through. The reply that ends the turn shows it after every recorded round; a Stop hook asks once for it when rows are missing.
- Before any completed round, no progress table is printed; pending reviews and unrelated status updates do not repeat it.

Attestation:

- Before the baseline review of a diff the parent or its resolver wrote, the author records an attestation (invariant, sibling routes, consumer, failing-before/passing-after check) and fixes the gaps it exposes.
- The reviewer never sees it, and it never counts toward scoring.

> [!WARNING]
>
> When a round's challenger reports its Codex cross-check out of credits (`codex_blocked: quota`), later rounds run the challenger without Codex and never switch to a `bridge:review` route. No further security-filter review runs: it is reported blocked with the quota cause and the options (wait for the provider reset, or decide), never as a pass.

Prompts and audits:

- Completion prompts ask only for a missing decision or authorization, regardless of report length, and already-authorized next steps continue. Concrete gates for fresh scope, paid execution, sensitive or destructive actions, and remote changes remain in force.
- Workflow audits and adversarial reviews trace producer guarantees through downstream consumers and the next ordinary user action, and report untested handoffs.
- Out-of-scope declines preserve mandated deliverable files and caller reply formats; `unsupported` envelopes surface a routing miss with `reason` and `owner`, never findings or a timeout.

### Planning and delegation

- Small implementation uses a concise plan, a brief parent self-challenge (not independent), and consolidation with independent result challenge and relevant verification.
- Medium/large work retains independent plan challenge before acceptance.
- Approval prompts only for actual missing authority or protected decisions; accepted parent plans are reused.
- Work is split into coherent bounded outcomes, completed depth-first with context limited to the active piece, its dependencies and interfaces.
  - Required leaf challenge and verification finish before dependent work; unknown causes or design choices first become bounded investigation prerequisites.
  - The context, coordination and rework benefit of this approach is expected, not measured.
- The always-loaded `~/.claude/CLAUDE.md` states the five delivery principles. They govern every change, including work done without any foundry skill.
  - consistent simple delivery
  - root cause not symptom
  - automatic correction and recovery
  - honest stops with real handoffs
  - never reverting another owner's work without asking

### Codemap and QA

- Optional Codemap guidance ships locally with foundry. Codemap queries still require the `codemap-py` plugin, with file-read fallback when the CLI or local contract is unavailable.
- Specialist Codemap prompts reuse only matching, successful, fresh answers and preserve valid empty results. Source and independent-review reads remain allowed.
- QA distinguishes static test/mock relationships from measured line coverage and treats missing measurements as unknown.

### Shared quality stack

`skills/_shared/quality-stack.md` is the canonical quality-gate stack that `develop`'s feature/fix/refactor skills run at close. Its Progressive Review Loop is a separate on-demand fragment, `skills/_shared/progressive-review-loop.md`, loaded only when the user explicitly asks for iterative review-and-fix.

- The flaky-test retry re-runs only the failing node-ids.
- Doctests fold into the main pytest run when a collection probe confirms it is safe. The report status is `not-merged`/`pass`/`fail`.
- A `pytest-xdist` capability probe runs the wide pass in parallel when available. A failure that reproduces only under that pass is reported `PARALLEL_FAIL_SERIAL_PASS` (likely a test-isolation bug), not marked flaky.

! BREAKING — the doctest report line changed from a binary pass/fail to the 3-state form above.

<a id="-agent-relationships"></a>

## 🔗 Agent relationships

The agents form a directed pipeline, not a flat pool, so each one knows where it sits:

| Agent | Position | Relation |
| -- | -- | -- |
| `foundry:linting-expert` | **downstream** of `foundry:sw-engineer` | never lints unimplemented code |
| `foundry:doc-scribe` | always **downstream** | documents finalized code, never shapes design |
| `foundry:qa-specialist` | **parallel** to `foundry:sw-engineer` during review, or downstream after implementation |  |
| `foundry:challenger` | **pre-implementation** | challenges plans + proposals before any code; use before `foundry:sw-engineer` |
| `foundry:curator` | **orthogonal** | audits `.claude/` config files, not user code |
| `foundry:web-explorer` | **feeds** `research:scientist` | fetches current docs + papers; scientist interprets |
| `foundry:creator` | always **downstream** of `/foundry:create` | reads approved outline file; never generates without prior outline |

**Model tiering**:

| Tier | Agents |
| -- | -- |
| `opus` — reasoning | `foundry:sw-engineer`, `foundry:perf-optimizer` |
| `opus` — adversarial reasoning | `foundry:challenger` |
| `opus` — high-stakes design/config | `foundry:solution-architect`, `foundry:curator` |
| `sonnet` — execution | `foundry:doc-scribe`, `foundry:web-explorer`, `foundry:creator`, `foundry:qa-specialist`, `foundry:linting-expert` |

Agent and skill frontmatter uses aliases only, never a pinned model ID, so each follows the newest release.

- On the Anthropic API the aliases resolve to the 5.5 family (`opus`→Opus 5.5, `sonnet`→Sonnet 5.5, `haiku`→Haiku 5.5).
- Third-party providers map `haiku` to Haiku 4.5.
- Haiku 5.5 accepts `effort`.
- `opusplan` as subagent frontmatter runs `sonnet` (subagents never enter plan mode) — use `opus` or `sonnet` explicitly.
- `fable` is the reserve tier for demanding long-horizon reasoning, with no standing agent assignment.
- Within the 5 family the tiers sit closer together than the 4.x tiers did, so **effort is the primary cost knob and tier the blunt one**.
  - Tune effort before moving an agent's tier.
  - Prove any downgrade with `/foundry:calibrate <agent> --full --ab-test` rather than a generation-level parity claim.

`/foundry:audit`'s fix dispatch overrides per-call to `haiku` for findings that are pure transcription of an already-known replacement, regardless of the spawned agent's own frontmatter tier — judgment-bearing and cross-file fixes keep the agent's default.

See also: [Foundry — Git and GitHub approvals](approvals.md) · [Foundry — configuration-maintenance skills](skills-maintenance.md) · [Foundry — workflow skills](skills-workflow.md) · [Foundry — agents reference](agents.md) · [Foundry — rules and configuration](rules-and-config.md) · [Foundry — troubleshooting](troubleshooting.md) · [Foundry — plugin reference](reference.md)
