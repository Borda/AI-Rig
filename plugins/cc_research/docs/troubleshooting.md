# Research — troubleshooting

[📖 Research README](../README.md)

Most of these stops are common and have a short fix. Find your message below, and nothing here means your project is broken.

| At a glance |  |
| -- | -- |
| Use when | A command fails or a state looks wrong |
| Covers | Failure messages and recovery for `plan`, `judge`, `run`, `fortify`, `kaggle`, `retro` and `setup` |
| Related | [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — agents and integrations](agents-and-integrations.md) |

<a id="-troubleshooting"></a>

## 🔍 Troubleshooting

### Common failure messages and recovery

- **`No program.md found`**: run `/research:plan "<measurable goal>"` or pass an existing contract path to `/research:judge` and `/research:run`.
- **Validation was skipped**: metric and guard executability remains unverified, disclosed as medium and excluded from Required Changes. An otherwise sound program can still receive `APPROVED`; each unexecuted command carries its reason in the report and terminal summary.
- **A topic question is blocked by the report gate**: ensure `.reports/research/topic-<branch>-<date>.md` exists and its `---` header is rendered before the follow-up question. The gate is scoped to an active topic run and expires after its resolution window.
- **Metric command failed or emitted no number**: run `metric_cmd` directly and make it print one parseable float, optionally with a label such as `F1: 0.82`. Wrap table or structured output in a command that extracts one number.
- **Guard command exited non-zero during judge**: fix the underlying current-code failure first, then rerun judge. An executed failing guard is a critical finding.
- **`--colab` stops**: install the `colab-session` plugin and `uv`, complete the one-time sign-in in [Colab setup](outputs.md#colab-setup), and use only one of `--colab` or `--compute=docker`.
  - A `capacity` stop means the requested device is busy; retry later or ask for another type while no baseline exists.
  - A stop for a changed environment means the allocated hardware differs from the baseline, so start a new run.
- **`--compute=docker` stops**: verify that a Docker daemon is reachable and that the metric/guard commands are valid inside the configured image.
- **`--codex` stops**: install and enable `bridge@borda-ai-rig`, then reload plugins; the requested co-pilot is not silently replaced.
- **Run stops after five consecutive discards**: inspect `.experiments/state/<run-id>/diary.md`, then adjust the goal, scope, strategy, or hypothesis queue before retrying. That stop is there to keep the loop from spinning blind.
- **`fortify: BLOCKED`**: complete `/research:run` and obtain an `APPROVED` `/research:judge` report for the same program before running ablations.
- **`/research:kaggle` stops before generation**: install Foundry so `foundry:sw-engineer` is available and authenticate the Kaggle CLI for online grounding. Use `--inference-only` only with a checkpoint path available to the generated script.
- **`retro` reports no significance value**: install `scipy`, or interpret the descriptive statistics when fewer than six kept iterations are available.
- **Rule setup reports a conflict**: inspect the destination target. `/research:setup` replaces only links proven to belong to this plugin or its cache lineage; use `--approve` only after reviewing a real conflicting target.

See also: [Research — topic, plan, judge](plan-and-review.md) · [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — retro, kaggle, setup](retro-kaggle-setup.md) · [Research — the experiment contract](experiment-contract.md) · [Research — workflow outputs](outputs.md) · [Research — workflows](workflows.md) · [Research — agents and integrations](agents-and-integrations.md) · [Research — hooks, rules, artifacts and bin tools](internals.md)
