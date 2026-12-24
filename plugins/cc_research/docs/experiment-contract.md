# Research — the experiment contract

[📖 Research README](../README.md)

`program.md` is the one file every run is bound to, so it's worth a slow read. This page lists its fields, validation rules and an example; the defaults are a good starting point to adjust.

<a id="-experiment-contract"></a>

## 🧾 Experiment contract

### `program.md` fields and validation rules

| At a glance |  |
| -- | -- |
| Role | Boundary between planning and execution |
| Written by | `/research:plan` or by hand |
| Read by | `/research:run`, and the judge before any run |

`program.md` is the boundary between planning and execution. Write it with `/research:plan` or by hand:

````markdown
## Goal
One measurable improvement target.

## Metric
```yaml
command: python eval.py
direction: higher
target: 0.87
```

## Guard
```yaml
command: python -m pytest tests/
```

## Config
```yaml
max_iterations: 20
agent_strategy: auto
scope_files:
  - src/
compute: local
```
````

| Field | Values | Default | Contract |
| -- | -- | -- | -- |
| `max_iterations` | 1–50 | 20 | Hard ceiling; set deliberately before a campaign. |
| `agent_strategy` | `auto`, `perf`, `code`, `ml`, `arch` | `auto` | Auto infers from goal/metric keywords and warns on fallback. |
| `scope_files` | paths or globs | required | Bounds what ideation may inspect and modify. |
| `compute` | `local`, `colab`, `docker`, `jobs` | `local` | Routes metric and guard execution. |
| `colab_hw` | hardware name from `colab_call.py hardware` | none | Legacy name for `accelerator`; `--colab=HW` overrides it, an `accelerator` that names a type wins over it, and `gpu` or `tpu` take it only from their own family. |
| `accelerator` | `none`, `gpu`, `tpu` or a hardware name | `none` | Declares that the metric needs a GPU or TPU; with no local device it routes the run to Colab automatically (default hardware `T4` for a GPU, `v5e1` for a TPU). |
| `colab_auto` | `true`, `false` | `true` | `false` disables the automatic Colab route; an explicit `--colab` still works. |
| `colab_wait_minutes` | positive integer | 10 | How long `up` waits for a busy device before stopping with a capacity message. |
| `colab_setup` | shell command | none | Runs on the VM after every sync, for example `pip install -e .`. |
| `colab_setup_timeout_sec` | positive integer up to 480 | 480 | Limit for the setup command. |
| `colab_env_file` | path inside the repository | none | Untracked, Git-ignored `KEY=VALUE` file uploaded to the VM for secrets; output is redacted for values of 8 or more characters. |
| `colab_keep_runtime` | `true`, `false` | `false` | Keep the runtime for the whole campaign instead of releasing it after each batch. |
| `colab_max_units` | number above 0 | none | Paid compute units this run may spend after the newest approval. |
| `colab_max_runtime_minutes` | positive integer | 120 | Total allocation time after the newest approval. Reaching the limit triggers a stop attempt. Renew approval only after release is established. |
| `sandbox_network` | `none`, `bridge` | `none` | Network isolation for Docker sandbox execution. |
| `metric_repeats` | 1–10 | 1 | Metric runs per measurement; above 1, keep only gains beyond noise. |
| `metric_timeout_sec` | positive integer seconds | 120 local/Docker, 300 Colab | One per-measurement limit shared by plan, judge, run and fortify; `VERIFY_TIMEOUT_SEC` overrides it. |
| `min_delta_pct` | number ≥ 0 | 0.1 | Smallest kept gain, percent of the best metric. |

What a kept iteration requires:

- The metric command must exit zero and emit a finite numeric value.
- The guard must exit successfully.
- The effective metric timeout is persisted in `state.json` under `config.metric_timeout_sec`; the guard retains its separate timeout.

> [!TIP]
>
> I'd set a target, because running only to the iteration ceiling can waste compute. Scope files, direction, baseline, controls, and stopping criteria should be reviewable before `/research:run`.

See also: [Research — topic, plan, judge](plan-and-review.md) · [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — retro, kaggle, setup](retro-kaggle-setup.md) · [Research — workflow outputs](outputs.md) · [Research — workflows](workflows.md) · [Research — agents and integrations](agents-and-integrations.md) · [Research — hooks, rules, artifacts and bin tools](internals.md) · [Research — troubleshooting](troubleshooting.md)
