# Research — workflow outputs

[← Research README](../README.md)

Everything a run writes stays in your project, so you can open it later and see what happened. This page lists where each file lands and how to set up Colab.

## 📊 Workflow outputs

### Reports, state, and handoff files

| Workflow | Primary report | Supporting state or output |
| -- | -- | -- |
| `topic` | `.reports/research/topic-<branch>-<date>.md` | Optional topic plan report and gated follow-up context. |
| `judge` | `.reports/research/judge-<branch>-<date>.md` | Review evidence under `.experiments/judge-<timestamp>/`. |
| `run` | `.reports/research/run-<branch>-<date>.md` | `.experiments/state/<run-id>/` plus hypothesis artifacts under `.experiments/<run-id>/`. |
| `sweep` | Delegated `judge` and `run` reports | Generated contract at the requested `--out` path or project root. |
| `verify` | `.reports/research/verify-<branch>-<date>.md` | Scientist audit under `.experiments/verify-<timestamp>/`. |
| `fortify` | `.reports/research/fortify-<branch>-<date>.md` | Candidate list, worktrees, results, and dropped variants under `.experiments/fortify-*/`. |
| `retro` | `.reports/research/retro-<branch>-<date>.md` | Analysis state and compatible `hypotheses.jsonl` under `.experiments/retro-*/`. |
| `kaggle` | N/A | `.experiments/kaggle/<competition-name>.py` and downloaded data. |
| `setup` | Terminal summary | Namespaced links under `~/.claude/rules/`. |

Reports disclose:

- the metric, baseline and commands;
- changed scope and gate results;
- confidence and unresolved limitations;
- a concrete next action.

Generated state is project-rooted:

```text
.experiments/state/<run-id>/              run state, JSONL log, diary, context, scripts
.experiments/<run-id>/                    hypothesis queue, checkpoint, optional journal
.experiments/{judge,verify,fortify,retro}-* intermediate analysis artifacts
.experiments/kaggle/                       generated Jupytext scripts and downloaded data
.reports/research/                         topic, judge, run, verify, fortify, retro reports
.temp/state/                               short-lived cross-phase skill contracts
```

### Colab setup

| At a glance |  |
| -- | -- |
| Provider | The separate [`colab-session`](../../colab-session/README.md) plugin, the only caller of the pinned `google-colab-cli` |
| Used by | `--colab` and the automatic accelerator route |
| Without it | Local and Docker runs work and a Colab request stops with the install command |
| Platforms | Colab runs on Linux and macOS |

The offline release check treats these as evidence that release is unverified:

- a runtime in the supplied state;
- an unreadable state file;
- a Colab state block the plugin would refuse (an unsupported schema or a field in a shape it never writes);
- active registry entries.

How the helper commands read the registry:

- `down` checks entries for the run, including names with no attributable run, and stays unverified while the run is bound to another state file that still exists or its binding cannot be read.
- `orphans` checks the whole registry.
- Records under `registry/closed/` are excluded.

Before the first use:

1. Install the plugin with `claude plugin install colab-session@borda-ai-rig`, and `uv`, for example with `brew install uv` or `pip install uv`.
2. For OAuth sign-in, run `uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab sessions` in a terminal and complete Google sign-in. It grants the `cloud-platform` and `drive.file` scopes.
3. For application default credentials, set `COLAB_AUTH=adc` for the plugin. In a terminal, run `uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab --auth adc sessions`, follow the printed `gcloud` step, then run `uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab --auth adc usage` to confirm ADC. Set `COLAB_AUTO=off` to disable the automatic route.

Every run asks a `colab-run` question before anything is uploaded or billed:

- It names the hardware, balance, files and bytes, secret-looking names, and the runtime policy.
- The run continues only after `Approve once` or `Approve agent session` (the latter also covers later requests of the run within the same hardware and limits).

> [!WARNING]
>
> This control is checked by the helper against the session transcript, which is weaker than the push and GitHub write approvals and is discipline, not a security boundary; the [colab-session README](../../colab-session/README.md#what-you-approve) lists the limits.

- A free account works on a best-effort basis and availability is never guaranteed.
- `up` waits up to `colab_wait_minutes` for a device and never swaps the hardware on its own.
- `--colab` and `--compute=docker` are mutually exclusive.

> [!TIP]
>
> Print the metric near the end of stdout because Colab keeps only the head and tail of logs larger than 10 MiB.

See also: [Research — topic, plan, judge](plan-and-review.md) · [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — retro, kaggle, setup](retro-kaggle-setup.md) · [Research — the experiment contract](experiment-contract.md) · [Research — workflows](workflows.md) · [Research — agents and integrations](agents-and-integrations.md) · [Research — hooks, rules, artifacts and bin tools](internals.md) · [Research — troubleshooting](troubleshooting.md)
