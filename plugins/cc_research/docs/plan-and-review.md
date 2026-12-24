# Research — topic, plan, judge

[📖 Research README](../README.md)

These three skills come first on purpose: they cost little and settle the design before any compute is spent. This page is the reference for `/research:topic`, `/research:plan` and `/research:judge`.

<a id="-workflow-index"></a>

## 🔧 Workflow index

| Need | Command | Result |
| -- | -- | -- |
| Compare current AI/ML methods | `/research:topic "<topic>"` | Literature report and codebase-mapped recommendation in `.reports/research/` |
| Convert a goal into an experiment contract | `/research:plan "<goal>"` | `program.md` or a requested output path |
| Check a contract before spending compute | `/research:judge [<program.md>]` | `APPROVED`, `NEEDS-REVISION`, or `BLOCKED` report |
| Run a bounded improvement campaign | `/research:run <program.md>` | State, iteration log, diary, and report under `.experiments/` and `.reports/research/` |
| Run plan → judge → campaign in one command | `/research:sweep "<goal>"` | Contract, up to three judge/refinement passes, then a run |
| Check an implementation against a paper | `/research:verify <paper>` | Formula, hyperparameter, evaluation, notation, and citation-chain audit |
| Test which changes mattered | `/research:fortify <run-id>` or `/research:fortify program.md` | Isolated-worktree ablations and component-importance report |
| Analyze a completed campaign | `/research:retro [<run-id>]` | Significance/descriptive statistics, dead-iteration analysis, and next hypotheses |
| Generate a Kaggle notebook script | `/research:kaggle <competition-name>` | Jupytext `# %%` Python script under `.experiments/kaggle/` |
| Install or refresh this plugin's rule links | `/research:setup [--approve]` | Namespaced symlinks under `~/.claude/rules/` |

All ten commands are Claude Code skills under the `research:` namespace. Their `SKILL.md` files are the source of truth for validation rules, output schemas, flags, and edge cases.

<a id="research-topic"></a>

### `/research:topic`

#### Literature search, report gating, and plan follow-up

| At a glance |  |
| -- | -- |
| Use when | Comparing current AI/ML methods for a topic |
| Invocation | `/research:topic "<topic>"` |
| Produces | Literature report and codebase-mapped recommendation in `.reports/research/` |

Searches AI/ML literature, compares methods, recommends an approach for the current codebase, and can turn the recommendation into a phased plan. A broad survey uses the workflow; a named-paper deep dive belongs to `research:scientist`.

**Execution architecture** — animated diagram of fans, joins and gates.

![/research:topic execution architecture: fans, joins and gates (animated)](../assets/images/topic-arch.svg)

```text
/research:topic "efficient fine-tuning methods"
/research:topic "efficient fine-tuning methods" --team
/research:topic plan
/research:topic plan path/to/topic-report.md
```

- `--team` runs competing method-family researchers in parallel and costs more context.
- `--keep "<items>"` preserves named context through compaction.
- `plan` consumes the most recent or supplied topic report and writes a plan report under `.reports/research/topic-<branch>-<date>.md`.
- Literature search stays inline when `foundry:web-explorer` is unavailable or declines; plan analysis can use `general-purpose` when `foundry:solution-architect` is unavailable. Findings and teammate outputs are mechanically fenced before delegated reuse; each run records that boundary in `untrusted-content.md`.

> The workflow follow-up question is blocked until the saved report exists and the question text carries its matching path, Title and Outcome as a plain summary. The full header table appears once in the final reply after the answer. Diagnostic and recovery questions remain available.

<a id="research-plan"></a>

### `/research:plan`

#### Experiment wizard and profile-first mode

| At a glance |  |
| -- | -- |
| Use when | Converting a goal into an experiment contract |
| Invocation | `/research:plan "<goal>"` |
| Produces | `program.md` or a requested output path |

Builds a `program.md` contract from a measurable goal. An existing runnable `*.py` file can be supplied instead: the wizard checks eligibility, then asks before `cProfile` executes it for up to 600 seconds. Enter a goal directly through Other to skip profiling; ineligible files use the goal-entry fallback.

```text
/research:plan "reduce inference latency by 30%"
/research:plan src/train.py
/research:plan "reduce inference latency by 30%" out/program.md
```

The wizard scans the codebase, proposes metric and guard commands, chooses a strategy, and asks before overwriting an existing output. It uses `foundry:solution-architect`, `foundry:perf-optimizer`, and `research:scientist` when available, with documented fallbacks.

The output records `Goal`, `Metric`, `Guard`, `Config`, and optional `Notes`:

- `scope_files` constrain ideation.
- `max_iterations` is capped at 50.
- `agent_strategy` accepts `auto`, `perf`, `code`, `ml`, or `arch`.
- Setting `accelerator` preserves any explicit `compute` choice when writing the program.

<a id="research-judge"></a>

### `/research:judge`

#### Methodology gate and verdict semantics

| At a glance |  |
| -- | -- |
| Use when | Checking a contract before spending compute |
| Invocation | `/research:judge [<program.md>]` |
| Produces | `APPROVED`, `NEEDS-REVISION`, or `BLOCKED` report in `.reports/research/judge-<branch>-<date>.md` |

Reviews a contract before a campaign, so a design flaw shows up while it is still cheap to fix. It checks required fields, scope adequacy, metric/goal alignment, methodology, scientific rigor, and command execution.

```text
/research:judge
/research:judge path/to/program.md
/research:judge path/to/program.md --skip-validation
```

The review has 16 checks covering:

- hypothesis clarity, measurement validity, and control adequacy;
- experimental scope, strategy fit, and protocol consistency;
- stopping criteria, reproducibility, and falsifiability;
- Goodhart risk, baseline quality, and missing variance evidence.

Notable checks:

- C13 flags a `scope_files` overlap with the metric or guard scripts as high severity.
- C9b validates `metric_repeats` and `min_delta_pct`, and adds a low advisory when a `perf` or `ml` strategy measures one sample per iteration. The advisory never becomes a Required Change, because repeated runs are a cost you opt into.
- A Codex reply that only disputes one of the judge's listed findings is shown under `Codex Review` and changes no finding, count or verdict.
- When the Codex adversarial review ends on a harness-classified `quota-exhausted` bridge fault (read from the incident file, never the verdict text), the judge records `codex-blocked:quota` in the report's `Codex:` header field, does not retry, and finishes the review without Codex.
- A `{field}` token in the `## Config` block is flagged high, because `run` does not substitute it, and the dry run skips a command that contains one.

A dry run checks that the metric emits a numeric value and the guard exits successfully. How the dry run executes and what it reports:

- Judge asks for per-command execution approval; each question carries the exact command, its directly invoked repository entry-point file, compute route, network setting and timeout.
- Docker compute uses `docker_sandbox_run.py --mode verify` with a read-only project mount, writable `.experiments` and the resolved network isolation; it never falls back to host execution.
- Judge uses the same compute resolver as run. A local verdict uses the local route, and a resolver input error stops validation with a critical finding.
- Colab validation is skipped with a medium finding; when the program resolves to Colab through `accelerator`, `plan`, `sweep` and `judge` skip the local dry run and say so.
- Snapshots check Git-visible dirty paths and prior `.experiments/state/**` outside the current run dir; other ignored files are not checked.
- Metric drift is reported as medium and the separately approved guard still runs.

| Verdict | Meaning |
| -- | -- |
| `APPROVED` | Protocol is sufficiently sound for the configured run. |
| `NEEDS-REVISION` | Fixable gaps remain; read the Required Changes section. |
| `BLOCKED` | A fundamental design or execution condition must be repaired. |

A `NEEDS-REVISION` verdict names the gap and the concrete repair:

```text
Verdict: NEEDS-REVISION
Finding: target not set — the campaign will run to max_iterations
Finding: measurement validity — metric_cmd measures a proxy, not the stated metric
Required changes: (1) add `target:` under ## Metric  (2) replace metric_cmd
```

> [!NOTE]
>
> `--skip-validation` is for cross-machine planning. It leaves metric and guard executability unverified, adds a medium disclosure excluded from Required Changes, and does not by itself prevent `APPROVED`.

Unverified and failed checks are reported as follows:

- Snapshot errors, missing or malformed judge-side rating/Goodhart fields and unavailable Docker are also medium non-program unverified findings, excluded from Required Changes; unresolved Goodhart fields remain explicitly unreviewed.
- Real command failures and wrapper safety rejection remain critical.
- Checks that could not be verified appear separately from severity counts on an `Unverified checks:` line in both the report and terminal summary.
- Every unexecuted command is shown as `not run (<reason>)` in Dry-Run Results and terminal Validation.

Reports are written to `.reports/research/judge-<branch>-<date>.md`.

See also: [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — retro, kaggle, setup](retro-kaggle-setup.md) · [Research — the experiment contract](experiment-contract.md) · [Research — workflow outputs](outputs.md) · [Research — workflows](workflows.md) · [Research — agents and integrations](agents-and-integrations.md) · [Research — hooks, rules, artifacts and bin tools](internals.md) · [Research — troubleshooting](troubleshooting.md)
