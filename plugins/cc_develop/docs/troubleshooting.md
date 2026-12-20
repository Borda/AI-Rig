# Develop — troubleshooting

[📖 Develop README](../README.md)

These problems come up often, and each has a short fix: symptoms, causes and fixes for common develop problems.

| At a glance |  |
| -- | -- |
| Use when | A command fails or a state looks wrong |
| Covers | Fallbacks, report and test gates, timed-out agents, interrupted runs, `codemap-py` warnings |
| Related | [Develop — how it works](how-it-works.md) · [Develop — workflows](workflows.md) |

______________________________________________________________________

<a id="-troubleshooting"></a>

## 🔍 Troubleshooting

| Symptom | Related step |
| -- | -- |
| Named-agent fallback message | foundry plugin not installed |
| Question blocked by the review report gate | `develop:review` follow-up |
| Demo gate passes (exit 0) | `/develop:feature` Step 2 |
| Regression test gate passes | `/develop:fix` Step 2 |
| Characterization test fails on unmodified code | `/develop:refactor` Step 3 |
| ⏱ timed out agent | `agent_watch.py` deadline |
| Interrupted run | `.developments/<timestamp>/checkpoint.md` |
| `codemap-py` query warnings | optional `codemap-py` plugin |

### "foundry plugin not installed — named-agent fallback"

Not installed → named-agent dispatch falls back to `general-purpose`; the develop-owned quality stack still runs. Install `foundry` when you want its specialist agents.

### A question is blocked with "develop:review report gate"

Blocks only the owning workflow follow-up until its report and matching current-turn header table are verified.

- Diagnostic/recovery questions remain available; unreadable delivery evidence is not success.
- Fix: finish the producer, print the required current output, then retry the workflow follow-up.
- Existing sentinel expiry remains unchanged; it is not a completion receipt.

### Demo gate passes (exit 0) when it should fail

`/develop:feature` Step 2 confirms demo fails before implementation. Gate exits 0 → feature may already exist, or test tests wrong thing. Skill stops, asks revisit Step 1.

> [!WARNING]
>
> Do not force past gate — means feature exists already or demo not testing intended contract.

### Regression test gate passes when it should fail

Same pattern in `/develop:fix` Step 2. Regression test passes on unfixed code → test not capturing bug. Revisit Step 1 — symptom description not pointing at actual failure site, or test exercises different code path.

### Characterization test fails on unmodified code

`/develop:refactor` Step 3: characterization tests must pass before refactoring begins. Characterization test fails → test wrong — must assert *current* behavior, not desired. Fix test to match what code actually does now.

### A spawned agent shows ⏱ timed out

Skills never poll a background agent; they resume on its completion notification.

- Each spawn arms a deadline (`agent_watch.py`).
- An agent whose notification arrives without its expected output, or that a later wake-up finds past its deadline, is marked ⏱ `timed_out` at once and named in the report.
- Analysis and test-writing work is then done inline.
- A timed-out challenger asks you to retry it, proceed unchallenged, or abort — it is never counted as a clean pass.

### Session interrupted mid-skill

`feature`, `fix`, `refactor` write `.developments/<timestamp>/checkpoint.md` after each major step as run evidence. A new invocation starts fresh; stale untagged checkpoints do not trigger a resume offer.

### codemap-py query warnings appearing in output

`codemap-py` is optional; `codemap-py` not on PATH → all codemap-py steps silently skipped and the skill works fully without it.

- The gate and context contracts are read live from the installed `codemap-py` plugin (`bin/resolve_shared_path.py codemap-py claude-skills/_shared`, install record first) — no local copy, so upgrading `codemap-py` upgrades the contract develop follows.
- Plugin installed but index missing → Gate A follows the installed provider contract: current providers prepare automatically, while explicit `LAZY_CODEMAP` and `SCAN_NO_AUTOBUILD=1` preferences remain controlling.
- Index stale → Gate B follows the installed contract: `codemap-py` ≥ 0.39.0 rebuilds automatically, no prompt unless `LAZY_CODEMAP` is set; older installs ask first.
- `--no-codemap` skips silently either way.
- To enable Codemap context, install the `codemap-py` plugin; current providers prepare the index on ordinary structural lookup (requires `codemap-py` plugin).

See also: [Develop — how it works](how-it-works.md) · [Develop — plan, feature, fix, refactor](plan-and-build.md) · [Develop — debug, review, setup](debug-review-setup.md) · [Develop — workflows](workflows.md) · [Develop — configuration](configuration.md) · [Develop — reference](reference.md)
