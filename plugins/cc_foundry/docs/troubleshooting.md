# Foundry — troubleshooting

[📖 Foundry README](../README.md)

Most of these problems have a short fix. Find your symptom below, check the cause, and apply the fix.

| At a glance |  |
| -- | -- |
| Use when | A command fails or a state looks wrong |
| Covers | Setup and runtime problems, skill behaviour problems, denied follow-up questions |
| Related | [Rules and configuration](rules-and-config.md) · [Plugin reference](reference.md) |

<a id="-troubleshooting"></a>

## 🔍 Troubleshooting

| Symptom | Jump to |
| -- | -- |
| Broken symlinks, hooks silent, timeouts | Setup and runtime problems below |
| Wrong model tier, low curator confidence, missing `jq` | Skill behaviour problems below |
| A follow-up question is denied by a guard | Denied follow-up questions below |

### Setup and runtime problems

**`/foundry:audit` reports broken symlinks (Check I3)**

- Cause: symlinks in `~/.claude/rules/` point to previous plugin cache path after upgrade.
- Fix: re-run `/foundry:setup`. Step 10 auto-replaces verified stale Foundry links; conflicting user files are kept by default.

**Hooks not firing**

- Run `/foundry:investigate "hooks not firing on Save"`.
- Most common cause: `hooks` block still in `~/.claude/settings.json` from pre-plugin-migration install (hooks now register via plugin manifest, not `hooks` key).
- `/foundry:setup` Step 3 offers selective removal of verified stale Foundry registrations and preserves user hooks.

**`/foundry:calibrate` times out**

- Each pipeline has a 52-minute fast deadline (139 minutes when Codex is active); `--full` and `--ab-test` use a computed allowance for serial children, real fixtures and Codex work.
- Timeouts are reported as incomplete with null metrics, and reservations remain until the pipeline and its children stop.
- Target consistently times out: run in isolation: `/foundry:calibrate foundry:sw-engineer --fast`.
- Persistent: `/foundry:investigate "/calibrate times out every run"`.

### Skill behaviour problems

**`/foundry:manage create` picks wrong model tier**

- Model tier chosen by role complexity at creation: `opus` for high-stakes quality review and complex reasoning (e.g. `foundry:curator`, `foundry:sw-engineer`), `sonnet` for focused execution, `haiku` for mechanical high-frequency work.
- `opusplan` as subagent frontmatter runs `sonnet` (subagents never enter plan mode) — use `opus` or `sonnet` explicitly.
- Fix after creation: `/foundry:manage update <name> "change model to sonnet"`.

**`foundry:curator` returns low confidence during `/foundry:audit`**

- Audit re-runs agent with specific gap named in `Gaps:` field.
- Confidence still below 0.7 after one retry: gap surfaced with warning in final report for manual review.
- Recurring gaps: add to `foundry:curator` antipatterns section: `/foundry:manage update foundry-curator "add gap X to antipatterns-to-flag"`.

**`jq` not found warning during `/foundry:audit setup`**

- Check 4 (permissions-guide drift) requires `jq`.
- Install: `brew install jq` on macOS, `apt install jq` on Linux.
- Audit continues without — only Check 4 skipped.

### Denied follow-up questions

**`/foundry:audit`'s fix-level question is denied**

- The guard blocks only audit's fix follow-up until `aggregate.md` and a valid `summary.jsonl` exist and Step 7 delivers the Audit Report, exact Total, and every finding.
- A valid empty summary permits a zero-finding audit. Recovery questions remain available.
- Fix: finish the producer, print the required current output, then retry the workflow follow-up.
- Existing sentinel expiry remains unchanged; it is not a completion receipt.

**`/foundry:profile`'s drill-down question is denied**

- The guard blocks only the profile follow-up until its report exists and the follow-up call's first question text is a short plain summary (report path, `Title`, `Outcome`/`Verdict`; at most 1,500 characters, no table).
- Diagnostic and recovery questions remain available.
- Fix: print the required report header, then retry the follow-up.

See also: [Foundry — Git and GitHub approvals](approvals.md) · [Foundry — how it works](how-it-works.md) · [Foundry — configuration-maintenance skills](skills-maintenance.md) · [Foundry — workflow skills](skills-workflow.md) · [Foundry — agents reference](agents.md) · [Foundry — rules and configuration](rules-and-config.md) · [Foundry — plugin reference](reference.md)
