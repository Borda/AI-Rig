# Research — workflows

[← Research README](../README.md)

You don't need every skill every time. This page shows the chains I'd try first, then what happens inside one run.

| At a glance |  |
| -- | -- |
| Use when | You choose which skills to chain, or want the fixed sequence inside `/research:run` |
| Covers | Common paths, one example per path, the nine-step run sequence |
| Related | [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — workflow outputs](outputs.md) |

<a id="-workflow-overview"></a>

## 🗺️ Workflow overview

### Common paths and run internals

| Path | Commands |
| -- | -- |
| Standard evidence path | `topic`, `plan`, `judge`, `run`, `retro`, `verify`, `fortify` |
| Fast iteration | `plan`, `judge`, `run` |
| Paper implementation | `topic`, `plan`, `judge`, `run`, `verify`, `retro` |
| Conference preparation | `fortify --venue NeurIPS` |
| Resumption after interruption | `run --resume` |

Standard evidence path:

```text
1. /research:topic "<method>"       understand current methods before coding
2. /research:plan "<goal>"          write program.md
3. /research:judge                   validate methodology cheaply
4. /research:run program.md          run bounded improvement loop
5. /research:retro                   analyze results and next hypotheses
6. /research:verify paper.pdf        confirm paper-to-code fidelity
7. /research:fortify                 isolate component importance
```

Fast iteration:

```text
/research:plan "reduce inference latency by 30%"
/research:judge
/research:run program.md
```

Paper implementation:

```text
/research:topic "flash attention variants"
/research:plan "reduce training step time by 20%"
/research:judge
/research:run program.md --researcher
/research:verify paper.pdf --strict
/research:retro
```

Conference preparation:

```text
/research:fortify --venue NeurIPS
```

Resumption after interruption:

```text
/research:run --resume
```

Inside `/research:run`, the fixed sequence is:

1. Build context from Git and JSONL history.
2. Spawn a bounded specialist.
3. Verify files changed.
4. Commit before measuring.
5. Run the metric.
6. Run the guard.
7. Keep, rework, or revert.
8. Write the diary and JSONL record.
9. Check stuck runs, diminishing returns, and early-stop conditions.

Committing before measuring is deliberate: every rollback becomes an auditable `git revert`, so the history keeps both the attempt and the undo.

> [!NOTE]
>
> The workflow is user-invoked and bounded. Chaining `/research:retro`, `/research:run --hypothesis`, or `/research:fortify` remains an explicit next action; no unattended campaign is promised.

See also: [Research — topic, plan, judge](plan-and-review.md) · [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — retro, kaggle, setup](retro-kaggle-setup.md) · [Research — the experiment contract](experiment-contract.md) · [Research — workflow outputs](outputs.md) · [Research — agents and integrations](agents-and-integrations.md) · [Research — hooks, rules, artifacts and bin tools](internals.md) · [Research — troubleshooting](troubleshooting.md)
