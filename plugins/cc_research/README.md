# 🔬 research — Claude Code Plugin

`research` turns a vague ML improvement idea into a reviewable path: gather literature, write a measurable experiment contract, check the methodology, run bounded iterations, and inspect what changed. Experiment state and reports stay in the project so the next maintainer can see what was tried.

[Changelog](CHANGELOG.md) records version-by-version changes, including the plugin's earlier directory history.

> Value at a glance: research connects literature, code, metrics, guards, commits, ablations, and retrospective evidence in one namespaced plugin while leaving datasets, compute, credentials, and scientific judgment with the project owner.

> Current limits at a glance: the plugin does not provide data, GPUs, credentials, or companion plugins; `/research:run --codex` requires the installed and enabled `bridge@borda-ai-rig` plugin; unavailable explicit integrations stop the requested path rather than silently degrading; metric proxies still require human validation.

<details markdown="1">
<summary><strong>📋 Contents</strong></summary>

- [What research solves](#-what-research-solves)
- [Install](#-install)
- [Quick start](#-quick-start)
- [Workflow index](#-workflow-index)
  - [`/research:topic`](#research-topic)
  - [`/research:plan`](#research-plan)
  - [`/research:judge`](#research-judge)
  - [`/research:run`](#research-run)
  - [`/research:sweep`](#research-sweep)
  - [`/research:verify`](#research-verify)
  - [`/research:fortify`](#research-fortify)
  - [`/research:retro`](#research-retro)
  - [`/research:kaggle`](#research-kaggle)
  - [`/research:setup`](#research-setup)
- [Experiment contract](#-experiment-contract)
- [Workflow overview](#-workflow-overview)
- [Agents and optional integrations](#-agents-and-optional-integrations)
- [Hooks, rules, artifacts, and bin tools](#-hooks-rules-artifacts-and-bin-tools)
- [Current boundaries](#-current-boundaries)
- [Troubleshooting](#-troubleshooting)
- [Contributing and maintenance](#-contributing-and-maintenance)
- [Acknowledgments and license](#-acknowledgments-and-license)

</details>

<a id="-what-research-solves"></a>

## 🎯 What research solves

Without a contract, ML work often becomes intuition → experiment → unclear result → repeated effort. Baselines drift, proxy metrics go unquestioned, paper details are misimplemented, and GPU hours can be spent before a guard or split audit catches the design flaw.

With research, the evidence path is explicit:

1. `/research:topic` gathers literature and maps a recommendation to the current codebase.
2. `/research:plan` records the goal, metric, guard, scope, strategy, and budget in `program.md`.
3. `/research:judge` checks methodology, scientific rigor, and command executability before expensive work.
4. `/research:run` proposes one scoped change per iteration, commits before measurement, keeps guarded improvements, and reverts regressions.
5. `/research:retro` analyzes significance, dead iterations, suspicious jumps, and next hypotheses.
6. `/research:verify` checks whether an implementation matches a named paper across formulas, hyperparameters, evaluation, notation, and citations.
7. `/research:fortify` isolates components in worktrees to test which changes mattered.

Every step is explicit and reviewable. The chain is not a guarantee of scientific validity, and a user still decides whether a result is worth adopting.

<a id="-install"></a>

## 📦 Install

Prerequisites:

- Claude Code with plugin support.
- `jq` on PATH. Setup, `run` and `fortify` use it, and each stops with `! MISSING` when it is absent. Shell recipes use `jq -b` to preserve LF output when native `jq.exe` runs under Git Bash on Windows.
- Python 3.10+ available as the bare `python` command, which is the only interpreter setup probes.
- Git for `/research:run`, which starts only from a clean worktree.
- `curl`, permitted HTTPS network access to the source and its redirects, and Read support for PDF pages when `/research:verify` uses a remote PDF.
- Datasets, project dependencies, compute, credentials, and optional companion plugins remain user-managed.

```bash
claude plugin marketplace add Borda/AI-Rig
claude plugin install research@borda-ai-rig
```

After installation, run `/research:setup` once to deliver this plugin's `rules/quality-gates.md` into the user rule directory. Run it again after an upgrade if the rule link is stale. The plugin is independently installable; most optional specialist paths degrade to `general-purpose` with a role prompt when Foundry is absent.

For companion development and release workflows:

```bash
claude plugin install foundry@borda-ai-rig
claude plugin install develop@borda-ai-rig
claude plugin install oss@borda-ai-rig
```

`/research:kaggle` requires `foundry:sw-engineer` from the `foundry` plugin and has no fallback. Other skills that request `foundry:*` agents use `general-purpose` with a role description when Foundry is unavailable, so review and implementation quality can be lower.

### Upgrade and uninstall

Upgrade from the marketplace and refresh delivered rules:

```bash
claude plugin install research@borda-ai-rig
```

```text
/research:setup
```

Uninstall the plugin with the Claude Code plugin manager:

```bash
claude plugin uninstall research
```

Uninstall does not remove created rule links. Delete only dangling `~/.claude/rules/research-*.md` links after confirming they target this plugin's former cache.

<a id="-quick-start"></a>

## ⚡ Quick start

Start with a measurable optimization goal:

```text
/research:plan "improve validation F1 from 0.82 to 0.87"
/research:judge program.md
/research:run program.md
```

- `/research:plan` scans the project, proposes metric and guard commands, and writes `program.md`.
- `/research:judge` checks completeness, methodology, scientific rigor, and (unless skipped) runs the commands once.
- `/research:run` asks a specialist agent for one scoped change per iteration, measures the configured metric, runs the guard, and keeps or reverts the change.

The metric and guard commands are supplied by you. Research can check that a metric emits a number and a guard exits successfully, but it cannot prove that a proxy metric represents the real goal.

<a id="-workflow-index"></a>

## 🔧 Workflow index

| Need                                        | Command                                                        | Result                                                                                 |
| ------------------------------------------- | -------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| Compare current AI/ML methods               | `/research:topic "<topic>"`                                    | Literature report and codebase-mapped recommendation in `.reports/research/`           |
| Convert a goal into an experiment contract  | `/research:plan "<goal>"`                                      | `program.md` or a requested output path                                                |
| Check a contract before spending compute    | `/research:judge [<program.md>]`                               | `APPROVED`, `NEEDS-REVISION`, or `BLOCKED` report                                      |
| Run a bounded improvement campaign          | `/research:run <program.md>`                                   | State, iteration log, diary, and report under `.experiments/` and `.reports/research/` |
| Run plan → judge → campaign in one command  | `/research:sweep "<goal>"`                                     | Contract, up to three judge/refinement passes, then a run                              |
| Check an implementation against a paper     | `/research:verify <paper>`                                     | Formula, hyperparameter, evaluation, notation, and citation-chain audit                |
| Test which changes mattered                 | `/research:fortify <run-id>` or `/research:fortify program.md` | Isolated-worktree ablations and component-importance report                            |
| Analyze a completed campaign                | `/research:retro [<run-id>]`                                   | Significance/descriptive statistics, dead-iteration analysis, and next hypotheses      |
| Generate a Kaggle notebook script           | `/research:kaggle <competition-name>`                          | Jupytext `# %%` Python script under `.experiments/kaggle/`                             |
| Install or refresh this plugin's rule links | `/research:setup [--approve]`                                  | Namespaced symlinks under `~/.claude/rules/`                                           |

All ten commands are Claude Code skills under the `research:` namespace. Their `SKILL.md` files are the source of truth for validation rules, output schemas, flags, and edge cases.

<a id="research-topic"></a>

### `/research:topic`

#### Literature search, report gating, and plan follow-up

Searches AI/ML literature, compares methods, recommends an approach for the current codebase, and can turn the recommendation into a phased plan. A broad survey uses the workflow; a named-paper deep dive belongs to `research:scientist`.

**Execution architecture** — animated diagram of fans, joins and gates.

![/research:topic execution architecture: fans, joins and gates (animated)](assets/images/topic-arch.svg)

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

Builds a `program.md` contract from a measurable goal. An existing runnable `*.py` file can be supplied instead: the wizard checks eligibility, then asks before `cProfile` executes it for up to 600 seconds. Enter a goal directly through Other to skip profiling; ineligible files use the goal-entry fallback.

```text
/research:plan "reduce inference latency by 30%"
/research:plan src/train.py
/research:plan "reduce inference latency by 30%" out/program.md
```

The wizard scans the codebase, proposes metric and guard commands, chooses a strategy, and asks before overwriting an existing output. It uses `foundry:solution-architect`, `foundry:perf-optimizer`, and `research:scientist` when available, with documented fallbacks.

The output records `Goal`, `Metric`, `Guard`, `Config`, and optional `Notes`. `scope_files` constrain ideation, `max_iterations` is capped at 50, and `agent_strategy` accepts `auto`, `perf`, `code`, `ml`, or `arch`. Setting `accelerator` preserves any explicit `compute` choice when writing the program.

<a id="research-judge"></a>

### `/research:judge`

#### Methodology gate and verdict semantics

Reviews a contract before a campaign. It checks required fields, scope adequacy, metric/goal alignment, methodology, scientific rigor, and command execution.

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
- When the Codex adversarial review ends on a harness-classified `quota-exhausted` bridge fault (read from the incident file, never the verdict text), the judge records `codex-blocked:quota` in the report's `Codex:` header field, does not retry, and finishes the review without Codex.
- A `{field}` token in the `## Config` block is flagged high, because `run` does not substitute it, and the dry run skips a command that contains one.

A dry run checks that the metric emits a numeric value and the guard exits successfully. How the dry run executes and what it reports:

- Judge asks for per-command execution approval; each question carries the exact command, its directly invoked repository entry-point file, compute route, network setting and timeout.
- Docker compute uses `docker_sandbox_run.py --mode verify` with a read-only project mount, writable `.experiments` and the resolved network isolation; it never falls back to host execution.
- Judge uses the same compute resolver as run. A local verdict uses the local route, and a resolver input error stops validation with a critical finding.
- Colab validation is skipped with a medium finding; when the program resolves to Colab through `accelerator`, `plan`, `sweep` and `judge` skip the local dry run and say so.
- Snapshots check Git-visible dirty paths and prior `.experiments/state/**` outside the current run dir; other ignored files are not checked.
- Metric drift is reported as medium and the separately approved guard still runs.

| Verdict          | Meaning                                                       |
| ---------------- | ------------------------------------------------------------- |
| `APPROVED`       | Protocol is sufficiently sound for the configured run.        |
| `NEEDS-REVISION` | Fixable gaps remain; read the Required Changes section.       |
| `BLOCKED`        | A fundamental design or execution condition must be repaired. |

A `NEEDS-REVISION` verdict names the gap and the concrete repair:

```text
Verdict: NEEDS-REVISION
Finding: target not set — the campaign will run to max_iterations
Finding: measurement validity — metric_cmd measures a proxy, not the stated metric
Required changes: (1) add `target:` under ## Metric  (2) replace metric_cmd
```

`--skip-validation` is for cross-machine planning. It leaves metric and guard executability unverified, adds a medium disclosure excluded from Required Changes, and does not by itself prevent `APPROVED`.

Unverified and failed checks are reported as follows:

- Snapshot errors, missing or malformed judge-side rating/Goodhart fields and unavailable Docker are also medium non-program unverified findings, excluded from Required Changes; unresolved Goodhart fields remain explicitly unreviewed.
- Real command failures and wrapper safety rejection remain critical.
- Checks that could not be verified appear separately from severity counts on an `Unverified checks:` line in both the report and terminal summary.
- Every unexecuted command is shown as `not run (<reason>)` in Dry-Run Results and terminal Validation.

Reports are written to `.reports/research/judge-<branch>-<date>.md`.

<a id="research-run"></a>

### `/research:run`

#### Bounded metric-improvement loop, flags, and state

Runs the core loop. Each iteration:

1. builds bounded context;
2. proposes one scoped change;
3. verifies that files changed;
4. commits before measuring;
5. runs the metric and guard;
6. keeps a guarded improvement, or reverts the change.

A campaign defaults to 20 iterations and is capped at 50. Five consecutive discards trigger strategy escalation; when neither proposal produces a kept change, the run ends through reporting with `stop_reason: stuck`.

Run requires an existing `program.md`, including on resume. A bare goal redirects to `/research:sweep`; missing programs stop before configuration or interrupted-iteration recovery. A dry-run or walkthrough traces the requested steps without executing commands or iterations.

**Execution architecture** — animated diagram of fans, joins and gates.

![/research:run execution architecture: fans, joins and gates (animated)](assets/images/run-arch.svg)

```text
/research:run program.md
/research:run program.md "focus on data augmentation"
/research:run program.md --resume
/research:run program.md --team --researcher --journal
```

What the loop prints:

```text
Baseline: f1_score = 0.820
[→ Iter 1/20 — best so far: 0.820 (Δ0.0% vs baseline)]
[✓ Iter 1/20 — kept · metric=0.831 (Δ1.3%) · agent=research:scientist]
[✓ Iter 2/20 — reverted · metric=0.818 (Δ-0.2%) · agent=codex]
```

Supported flags are `--resume`, `--team`, `--compute=local|colab|docker`, `--colab[=<hardware>]`, `--codex`, `--researcher`, `--architect`, `--journal`, `--hypothesis <path>`, `--scientist`, `--codemap`, `--no-codemap`, and `--keep "<items>"`.

| Strategy | Agent                        | Typical goal signals              |
| -------- | ---------------------------- | --------------------------------- |
| `perf`   | `foundry:perf-optimizer`     | latency, throughput, memory       |
| `code`   | `foundry:sw-engineer`        | coverage, complexity, coupling    |
| `ml`     | `research:scientist`         | accuracy, loss, F1, AUC           |
| `arch`   | `foundry:solution-architect` | modularity, cohesion              |
| `auto`   | inferred from keywords       | default when no explicit strategy |

The `ml` and `arch` specialists propose changes without modifying source; `foundry:sw-engineer` applies the selected proposal. The same separation applies to team Phase C. Docker proposals are validated in the sandbox before source application.

#### Compute and integration flags

- Default execution is local.
- `--compute=docker` requires a reachable Docker daemon and routes metric/guard verification through the sandbox.
- `--colab[=HW]` measures each committed experiment on a Colab GPU or TPU through the [`colab-session`](../colab-session/README.md) plugin, which drives the pinned [`google-colab-cli`](https://github.com/googlecolab/google-colab-cli) without a browser; it needs that plugin, `uv` and a one-time Google sign-in (see [Colab setup](#colab-setup)). Bare `--colab` now requests `T4` regardless of the program's accelerator preference; it used to accept whatever notebook was connected, so this is a breaking change. `HW` is a GPU (`T4`, `L4`, `G4`, `H100`, `A100`), a TPU (`v5e1`, `v6e1`) or `cpu` for a CPU runtime, and `+highram` after `cpu`, `T4`, `G4`, `H100` or `A100` asks for the High-RAM shape (Colab Pro or Pro+); the run compares the allocated hardware with the request and stops instead of silently using another device. Run `colab_call.py hardware` to list supported names. The resolver refuses an unknown name.
- Colab can also start without the flag: when the program sets `accelerator: gpu`, `tpu` or a hardware name, the requested device family is unavailable locally, and Colab is installed and signed in, `resolve-compute` routes the run to Colab. `COLAB_AUTO=off` or `colab_auto: false` disables this automatic route; an explicit `--colab` or `--compute=colab` always means Colab and stops when it is unavailable. `accelerator: cpu` never starts Colab on its own: a CPU runtime needs `compute: colab` or `--colab=cpu`. If the automatic route is off, declined or unavailable, or a fresh run's preflight refuses it (for example `metric_repeats` times `metric_timeout_sec` above 480 s), the run continues locally with one warning that names the reason, `accelerator: none` and `--compute=local`.
- One Colab job runs all `metric_repeats` of a measurement; `metric_repeats` times `metric_timeout_sec` may not exceed 480 s, and guard and setup limits may not exceed 480 s either.
- A change of environment stops the campaign. The first baseline metric records the environment fingerprint (compute, accelerator, GPU, driver, CUDA, Python, framework). Every later job, including the baseline guard, checks against it; on a difference the uncompared experiment commit is reverted with the decision `environment changed` and the run stops, so a new run measures a fresh baseline. Runs with the same fingerprint on different VMs count as comparable, with noise covered by `metric_repeats` and `min_delta_pct`.
- Unless `colab_keep_runtime: true`, the lead attempts release after each measurement batch (all samples plus the guard). Idle time on a kept runtime costs compute units. The lead also checks release before questions and on campaign stops. At the `LOCKED=1` retry cutoff it skips `down` and reports release as unverified. When release remains unverified, the run stops and the report shows any stop and check commands exactly as the helper printed them.
- Agents the campaign spawns are told the lead measures on Colab, so they never request Colab themselves and one approval covers the campaign. An experiment commit Colab cannot take (for example a file over 20 MB) is reverted as `not deployable` instead of stopping the campaign, and a refused runner upload is retried instead of being logged as a setup failure.
- `--codex` requires `bridge@borda-ai-rig` installed and enabled; the bridge availability probe does not require a `claude` CLI in the current host.
- `--codex` co-pilot deliberately builds on Claude's uncommitted Phase 2 edit as a sanctioned exception to the clean-tree step of the Write-Delegation Checklist, so both passes are reviewed as one combined change set under the existing scope, snapshot, diff-review, and bridge no-commit safeguards.
- `--codex` co-pilot stops for the rest of the run, including R7 delegation, when a bridge call ends on a harness-classified `quota-exhausted` fault:
  - The fault comes from the incident file the bridge links, never from the verdict text.
  - The run continues without Codex, and the iteration diary notes `codex-blocked:quota` instead of a Codex no-op.
  - Rate limits and model-capacity stops keep the per-pass handling.
  - The stop survives `--resume` of the same run. Typing `--codex` again on that resume (`/research:run --resume <program.md> --codex`, for example after adding credits) is a fresh approval that lifts a stop stored before it; the Codex run budget already spent still counts. A stop recorded later in the same Claude Code session stays, even if the lift step runs again; resume from a new session to approve Codex again.
- Explicit integrations stop when unavailable rather than silently degrading.

#### Hypothesis and resume flags

- `--researcher` generates hypotheses with `research:scientist`; `--architect` adds architectural hypotheses from `foundry:solution-architect`. Both can run together, and every oracle annotates its own hypotheses' feasibility (no separate annotation pass).
- `--hypothesis <path>` consumes a pre-built JSONL queue without spawning an oracle. One entry is popped per iteration, progress is checkpointed, the file is never modified, and normal ideation resumes when the queue is exhausted.
- `--resume` continues only a run whose status is `running`. It restores saved flags, sandbox, Colab and clarification settings, reuses the existing hypothesis file, and skips hypotheses already tried by id. A branch that no longer contains `best_commit` requires an explicit continue-or-abort decision. Logged outcomes finish any pending ledger flush without replay; an unlogged interrupted experiment commit is reverted and recorded with no invented metric. Team recovery reconciles the persisted active iteration and queue position before advancing the cursor. `--keep`, `--codemap` and `--no-codemap` typed with `--resume` apply to the resumed session, and `--codemap` without a usable index stops before the run is restored.
- `--journal` requires one of the hypothesis flags and records every outcome.
- `--team` uses the team mode for parallel hypothesis exploration; combined with `--hypothesis`, the supplied queue joins the team's axis hypotheses in the shared queue.
- `--keep "<items>"` preserves named context through compaction.
- Each iteration and every guard rework are checked by `bin/check_iteration_scope.py` before committing or amending: a change outside `scope_files` or to the metric, guard or program is restored and recorded as `scope-violation`. Missing or unchecked scope results stop the run.

#### Keep and revert logic

Keep logic is metric-direction aware:

- An improved metric with a passing guard is kept.
- A regression is reverted.
- A guard failure may be reworked up to the configured limit.
- A large low-value change can be discarded under the simplicity guard.

Every revert is a `git revert`, preserving history rather than deleting evidence. The revert guard stops with `! BLOCKED` instead of skipping when `HEAD` is another iteration's experiment commit, so a mistyped iteration number in a commit subject can no longer keep a change the loop decided to revert.

By default each iteration's metric is measured once and any measured gain is kept, which is right for deterministic metrics such as coverage or line counts. For timing, throughput, or stochastic training metrics set `metric_repeats` (2–10) in `## Config`:

- The baseline and every iteration run the metric that many times, each run under its own verify timeout.
- A change is kept only when its mean gain beats `max(min_delta_pct, 2σ of the difference)` — the noise model `/research:fortify` uses for ablations.
- Metric cost scales with `metric_repeats`; the default stays 1, so existing campaigns behave as before.

#### State and outputs

- Run state lives under `.experiments/state/<run-id>/` with `state.json`, `experiments.jsonl`, diary, context, progress, scripts, and resume data.
- `state.json` records the parsed contract under `config` — metric and guard commands, `metric.direction`, scope, compute, strategy, iteration ceiling, `metric_repeats`, and `min_delta_pct` — which `/research:fortify` and `/research:retro` read. Raw signed step delta, signed step percentage and baseline percentage are separate fields; unavailable measurements or zero percentage denominators remain `null`.
- With `metric_repeats` > 1 the individual runs are kept in `metric-runs.jsonl`.
- Hypothesis queues, checkpoints, and optional journals live under `.experiments/<run-id>/`.
- The final report is `.reports/research/run-<branch>-<date>.md`.

> The run starts from a clean Git worktree and can create commits or reverts. Review scope files, commands, diffs, and the final report before accepting a campaign result.

<a id="research-sweep"></a>

### `/research:sweep`

#### Plan → judge/refine → run pipeline

Runs the plan → judge/refine → run pipeline from a goal, accepting planning defaults and retaining J4 per-command execution approval.

- A failed planning dry run stops before writing or running the contract and reports the command error for correction.
- It accepts the run's compute, team, Codex, researcher, architect, journal, and hypothesis options, plus `--skip-validation`, `--out <path>`, and `--keep "<items>"`.
- It asks before overwriting an existing contract.
- Within one sweep run, approval is reused across refine iterations only while command text, compute route and network setting are byte-identical; any change asks again, as does a script change.
- A standalone judge invocation always asks anew.
- After a judge iteration records `codex-blocked:quota` in its report's `Codex:` header field, the sweep makes no further Codex call: later judge iterations skip the Codex review, and the campaign starts with its Codex quota stop already stored and no Codex pass counted, so the co-pilot and R7 delegation stay off. The marker anywhere else in a report never counts.

```text
/research:sweep "increase validation F1 to 0.87"
/research:sweep "reduce test runtime" --out .experiments/program.md
/research:sweep "improve recall" --researcher --journal
```

Judge refinement runs at most three times, applying Required Changes between passes:

- `APPROVED` starts the run.
- `BLOCKED` stops with critical findings.
- Unresolved `NEEDS-REVISION` remains a user decision.

Sweep-specific options are `--skip-validation`, `--out <path>`, and `--keep "<items>"`; use the `/research:run` section for forwarded run flags. Use separate `/research:plan` and `/research:judge` when you need to inspect or tune the contract before spending compute.

<a id="research-verify"></a>

### `/research:verify`

#### Paper-to-code fidelity audit

Audits whether code matches a named paper; it does not judge whether the paper's claims are valid. Input may be a PDF path, arXiv/PDF URL, DOI URL, or pasted full paper text. Remote PDFs require `curl`, permitted HTTPS network access to the source and its redirects, and Read support for PDF pages; downloads are capped at 100 MiB and checked for the PDF signature. DOI/HTML landing pages are used only to locate a full PDF. If no accessible full PDF is reachable, or download/Read fails, verify stops and requests a local PDF or pasted full text; it never substitutes a WebFetch summary.

```text
/research:verify paper.pdf
/research:verify paper.pdf --scope "src/model/**/*.py"
/research:verify paper.pdf --program program.md --strict
/research:verify paper.pdf --dim F,H --no-codemap
```

The five dimensions are formula (`F`), hyperparameter (`H`), evaluation (`E`), notation (`N`), and citation chain (`C`).

- The model transcribes paper text to `paper.raw.md`, marking unreadable equations or values UNVERIFIABLE. `bin/fence_untrusted.py` mechanically fences the paper, extracted metadata and claims, codebase scope, and non-empty codemap output as `paper.md`, `claims.md`, `scope.md` and `structural-context.md`; the scientist treats all four as data only. Paper- and agent-derived report bodies and terminal summaries are mechanically fenced too.
- Fidelity is `(MATCH + 0.5 * PARTIAL) / total_verified_claims`; unverifiable claims are excluded from the denominator and documented.
- A paper with no checkable claims reports `NO VERIFIABLE CLAIMS` with a null fidelity.
- `--strict` stops on HIGH-severity formula or evaluation mismatches.
- `--codemap` requires a usable index, while `--no-codemap` opts out; missing or stale structural context otherwise degrades the audit with an explicit gap.
- Changed training budgets or schedule durations are HIGH protocol mismatches; a setting difference that preserves computation and training budget is MEDIUM. Numeric ratio alone does not set severity. MATCH rows leave Paper Reference, Severity and Detail as `-`.

Reports are written to `.reports/research/verify-<branch>-<date>.md`, with the detailed scientist audit retained under `.experiments/verify-<timestamp>/`.

Illustrative finding shape:

```text
Fidelity: MODERATE (0.74)
BREAKING — HIGH severity mismatch in F (formula)
Fix: src/model.py:42 — reduction differs from the paper specification
```

<a id="research-fortify"></a>

### `/research:fortify`

#### Isolated ablations and optional reviewer Q&A

Runs one-component-at-a-time ablations after a completed run and an `APPROVED` judge report for the same program. It identifies candidates from the diff and diary, creates an isolated Git worktree for each variant, runs metric and guard commands locally, ranks importance, and can generate venue-specific reviewer Q&A.

**Execution architecture** — animated diagram of fans, joins and gates.

![/research:fortify execution architecture: fans, joins and gates (animated)](assets/images/fortify-arch.svg)

```text
/research:fortify
/research:fortify <run-id>
/research:fortify program.md --max-ablations 5 --skip-run
/research:fortify <run-id> --venue NeurIPS
```

Supported options:

- `--venue CVPR|NeurIPS|ICML|workshop`
- `--max-ablations <N>`
- `--runs <N>` (default 3, range 1–10) measures every variant N times in its worktree, so metric-command cost scales with N; `--runs 1` has no sigma and classifies against the noise floor alone.
- `--skip-run` identifies candidates without executing ablations.
- `--keep "<items>"`

Fortify executes only source campaigns whose persisted compute route is `local`; a Docker or Colab source stops unless `--skip-run` requests candidate discovery only. Measurement and input rules:

- Each measurement verifies that cwd and HEAD identify the expected variant checkout (`best_commit` plus its selected reverts), binds that checkout evidence to the sample, and stops if executed project code cannot be established as belonging to the variant.
- Checkout guards compare physical directories and receipts use native Python paths, so Git Bash path spelling does not reject a matching Windows checkout.
- Absolute data paths may still reference the original repository.
- Unrelated positional input is rejected before source-run lookup.
- Variant identifiers use ASCII lowercase letters, digits and hyphens; descriptive component labels may retain Unicode.

| Class         | Metric loss after component removal |
| ------------- | ----------------------------------- |
| `CRITICAL`    | More than 50% of the full metric    |
| `SIGNIFICANT` | 10–50% of the full metric           |
| `MARGINAL`    | Less than 10% of the full metric    |

- An ablation counts as an effect only beyond `max(noise floor, 2σ of the difference)` computed by `bin/fortify_metric_stats.py`. An effect inside that threshold is `BORDERLINE` (never `MARGINAL`) and is listed separately, with a prompt to add `--runs`.
- A removal that improves the metric by up to 5% is `NEUTRAL`, and beyond 5% is `Potentially Harmful`.
- The full variant runs first as a sanity check and must reproduce the source run's best metric within 2% (widened to 2σ of the full variant); otherwise fortify aborts as `diverged`, reported as possible nondeterminism or environment drift.
- `SANITY_DIVERGENCE_PCT` and `NOISE_FLOOR_PCT` (percent, defaults 2.0) override the two tolerances, and `FORTIFY_DIR_BASE` moves the artifact directory.
- The main worktree is never modified by ablation execution.
- Reports are written to `.reports/research/fortify-<branch>-<date>.md`.

Illustrative report shape:

```text
Components: 4 identified, 4 ablations completed
Top: learning-rate-warmup (importance: 62.3%, CRITICAL)
Reviewer Q&A: generated only when --venue was supplied
```

<a id="research-retro"></a>

### `/research:retro`

Automatic selection ranks completed and goal-achieved runs by timezone-aware `completed_at`, falling back to the `state.json` modification time when the stamp is missing or invalid. The greatest run ID in lexical order wins ties. Adding notes to a run directory never changes its rank. Both `/research:retro` and `/research:fortify` honor explicit run IDs.

#### Retrospective statistics and next-hypothesis queue

Reads a completed run's JSONL and diary without changing code or experiment state. It computes a one-sided one-sample Wilcoxon comparison of kept iterations against the baseline when at least six kept iterations and `scipy` are available; otherwise it reports descriptive statistics.

```text
/research:retro
/research:retro <run-id>
/research:retro <run-id> --compare <run-id-2>
/research:retro <run-id> --threshold 0.005 --alpha 0.01
```

The report covers direction-aware significance, dead plateaus and churn, suspicious jumps above two standard deviations, strategy effectiveness, failure patterns, diminishing returns, and three to five next hypotheses compatible with `/research:run --hypothesis`.

`bin/retro_scan.py` deterministically records dead windows and suspicious jumps in `dead-iters.json` and `suspicious-jumps.json`; null or timed-out measurements never enter jump arithmetic.

- `--compare` requires matching program file, goal, program SHA-256 and metric command. A mismatch or a value recorded by only one run stops comparison with `Cannot compare runs of different programs` or `Cannot compare runs with different metrics`. If neither run records a field, retro warns that identity is unverified. Retro warns and substitutes `higher` for each missing direction, so it matches an explicit `higher`. Different effective directions stop comparison with `Cannot compare runs with different metric directions`.
- Both compared runs use the same truncation rule, and significance is computed over kept iterations only.
- A scale advisory automatically adjusts the default dead-iteration threshold and reports the applied value. An explicit `--threshold` stays unchanged; the advisory instead suggests a re-run with its proposed value.
- Timed-out measurements are classified as `unreliable-timeout` and excluded from valid improvement evidence.
- Reports are written to `.reports/research/retro-<branch>-<date>.md`.

Illustrative report shape:

```text
Significance: p=0.031 (interpret with the recorded sample and assumptions)
Dead iterations: 4/20
Suspicious jumps: 1 (investigate)
Next: /research:run program.md --hypothesis .experiments/retro-<ts>/hypotheses.jsonl
```

<a id="research-kaggle"></a>

### `/research:kaggle`

#### Grounded Jupytext notebook generation

Generates a Kaggle competition notebook as a Jupytext `# %%` Python script. It grounds schema and submission format through the authenticated Kaggle CLI, then produces an EDA → baseline → training → inference pipeline where the selected mode requires it. It requires `foundry:sw-engineer` and stops when that required agent is unavailable.

**Execution architecture** — animated diagram of fans, joins and gates.

![/research:kaggle execution architecture: fans, joins and gates (animated)](assets/images/kaggle-arch.svg)

```text
/research:kaggle competition-name
/research:kaggle competition-name "problem description"
/research:kaggle competition-name --type classification
/research:kaggle competition-name --eda-only
/research:kaggle competition-name --inference-only
/research:kaggle competition-name --resume .experiments/kaggle/existing.py
```

Supported options:

- `--type classification|regression|segmentation|detection|tabular`
- `--eda-only` is always online and omits training.
- `--inference-only` is offline, uses the frozen-package pattern, and writes an `-inference.py` suffix.
- `--offline-setup` adds frozen package setup and is ignored for EDA-only mode.
- `--resume <path>`
- `--keep "<items>"`

Generated notebooks use small single-purpose cells, a why for each meaningful cell, visual EDA, leakage-safe evaluation, PTL plus torchmetrics for DNN training, and separate checkpoint load/inference. Credentials are not written to the notebook. Output is `.experiments/kaggle/<competition-name>.py` or the inference suffix. An opt-in Step 4 gate can additionally distill notebook helpers into a tested `src/` package.

Grounding selects the sample submission from the actual listing with a case-insensitive `sample.*submission` match, preserving its filename and casing; ambiguous matches require an explicit listed-file choice. Competition, competitor and other external findings are mechanically fenced before the notebook-generation prompt, with an `untrusted-content.md` record. Generation uses the shared 900-second Agent deadline; missing output or deadline expiry is reported as timed out.

<a id="research-setup"></a>

### `/research:setup`

#### Rule delivery, ownership checks, and conflicts

Delivers this plugin's `rules/*.md` into Claude's flat user-rule namespace with a `research-` prefix, avoiding collisions with other plugins' `quality-gates.md` files.

```text
/research:setup
/research:setup --approve
```

- The default mode previews changes and asks before replacing a conflicting destination.
- `--approve` is the non-interactive mode used by synchronization.
- Only links whose targets resolve under this plugin's current cache or install-cache lineage are replaced or removed; a real file, another marketplace, a source checkout, or a dotfiles tree remains a conflict unless explicitly approved.
- Each rule becomes `~/.claude/rules/research-<source-name>.md`.
- Claude Code does not run cleanup on uninstall, so dangling links must be removed manually after confirming ownership.
- An upgrade refreshes links from the new cache lineage and removes links for rules no longer shipped.

<a id="-experiment-contract"></a>

## 🧾 Experiment contract

### `program.md` fields and validation rules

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

| Field                       | Values                                      | Default                     | Contract                                                                                                                                                          |
| --------------------------- | ------------------------------------------- | --------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `max_iterations`            | 1–50                                        | 20                          | Hard ceiling; set deliberately before a campaign.                                                                                                                 |
| `agent_strategy`            | `auto`, `perf`, `code`, `ml`, `arch`        | `auto`                      | Auto infers from goal/metric keywords and warns on fallback.                                                                                                      |
| `scope_files`               | paths or globs                              | required                    | Bounds what ideation may inspect and modify.                                                                                                                      |
| `compute`                   | `local`, `colab`, `docker`                  | `local`                     | Routes metric and guard execution.                                                                                                                                |
| `colab_hw`                  | hardware name from `colab_call.py hardware` | none                        | Legacy name for `accelerator`; `--colab=HW` overrides it, an `accelerator` that names a type wins over it, and `gpu` or `tpu` take it only from their own family. |
| `accelerator`               | `none`, `gpu`, `tpu` or a hardware name     | `none`                      | Declares that the metric needs a GPU or TPU; with no local device it routes the run to Colab automatically (default hardware `T4` for a GPU, `v5e1` for a TPU).   |
| `colab_auto`                | `true`, `false`                             | `true`                      | `false` disables the automatic Colab route; an explicit `--colab` still works.                                                                                    |
| `colab_wait_minutes`        | positive integer                            | 10                          | How long `up` waits for a busy device before stopping with a capacity message.                                                                                    |
| `colab_setup`               | shell command                               | none                        | Runs on the VM after every sync, for example `pip install -e .`.                                                                                                  |
| `colab_setup_timeout_sec`   | positive integer up to 480                  | 480                         | Limit for the setup command.                                                                                                                                      |
| `colab_env_file`            | path inside the repository                  | none                        | Untracked, Git-ignored `KEY=VALUE` file uploaded to the VM for secrets; output is redacted for values of 8 or more characters.                                    |
| `colab_keep_runtime`        | `true`, `false`                             | `false`                     | Keep the runtime for the whole campaign instead of releasing it after each batch.                                                                                 |
| `colab_max_units`           | number above 0                              | none                        | Paid compute units this run may spend after the newest approval.                                                                                                  |
| `colab_max_runtime_minutes` | positive integer                            | 120                         | Total allocation time after the newest approval. Reaching the limit triggers a stop attempt. Renew approval only after release is established.                    |
| `sandbox_network`           | `none`, `bridge`                            | `none`                      | Network isolation for Docker sandbox execution.                                                                                                                   |
| `metric_repeats`            | 1–10                                        | 1                           | Metric runs per measurement; above 1, keep only gains beyond noise.                                                                                               |
| `metric_timeout_sec`        | positive integer seconds                    | 120 local/Docker, 300 Colab | One per-measurement limit shared by plan, judge, run and fortify; `VERIFY_TIMEOUT_SEC` overrides it.                                                              |
| `min_delta_pct`             | number ≥ 0                                  | 0.1                         | Smallest kept gain, percent of the best metric.                                                                                                                   |

The metric command must exit zero and emit a finite numeric value, and the guard must exit successfully for a kept iteration. The effective metric timeout is persisted in `state.json` under `config.metric_timeout_sec`; the guard retains its separate timeout. A target is recommended because running only to the iteration ceiling can waste compute. Scope files, direction, baseline, controls, and stopping criteria should be reviewable before `/research:run`.

## 📊 Workflow outputs

### Reports, state, and handoff files

| Workflow  | Primary report                                 | Supporting state or output                                                                |
| --------- | ---------------------------------------------- | ----------------------------------------------------------------------------------------- |
| `topic`   | `.reports/research/topic-<branch>-<date>.md`   | Optional topic plan report and gated follow-up context.                                   |
| `judge`   | `.reports/research/judge-<branch>-<date>.md`   | Review evidence under `.experiments/judge-<timestamp>/`.                                  |
| `run`     | `.reports/research/run-<branch>-<date>.md`     | `.experiments/state/<run-id>/` plus hypothesis artifacts under `.experiments/<run-id>/`.  |
| `sweep`   | Delegated `judge` and `run` reports            | Generated contract at the requested `--out` path or project root.                         |
| `verify`  | `.reports/research/verify-<branch>-<date>.md`  | Scientist audit under `.experiments/verify-<timestamp>/`.                                 |
| `fortify` | `.reports/research/fortify-<branch>-<date>.md` | Candidate list, worktrees, results, and dropped variants under `.experiments/fortify-*/`. |
| `retro`   | `.reports/research/retro-<branch>-<date>.md`   | Analysis state and compatible `hypotheses.jsonl` under `.experiments/retro-*/`.           |
| `kaggle`  | N/A                                            | `.experiments/kaggle/<competition-name>.py` and downloaded data.                          |
| `setup`   | Terminal summary                               | Namespaced links under `~/.claude/rules/`.                                                |

Reports disclose the metric, baseline, commands, changed scope, gate results, confidence, unresolved limitations, and a concrete next action. Generated state is project-rooted:

```text
.experiments/state/<run-id>/              run state, JSONL log, diary, context, scripts
.experiments/<run-id>/                    hypothesis queue, checkpoint, optional journal
.experiments/{judge,verify,fortify,retro}-* intermediate analysis artifacts
.experiments/kaggle/                       generated Jupytext scripts and downloaded data
.reports/research/                         topic, judge, run, verify, fortify, retro reports
.temp/state/                               short-lived cross-phase skill contracts
```

### Colab setup

`--colab` and the automatic accelerator route use the separate [`colab-session`](../colab-session/README.md) plugin, the only caller of the pinned `google-colab-cli`. Without it, local and Docker runs work and a Colab request stops with the install command. The offline release check treats a runtime in the supplied state, an unreadable state file, a Colab state block the plugin would refuse (an unsupported schema or a field in a shape it never writes), and active registry entries as evidence that release is unverified. `down` checks entries for the run, including names with no attributable run, and stays unverified while the run is bound to another state file that still exists or its binding cannot be read. `orphans` checks the whole registry. Records under `registry/closed/` are excluded. Colab runs on Linux and macOS. Before the first use:

1. Install the plugin with `claude plugin install colab-session@borda-ai-rig`, and `uv`, for example with `brew install uv` or `pip install uv`.
2. For OAuth sign-in, run `uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab sessions` in a terminal and complete Google sign-in. It grants the `cloud-platform` and `drive.file` scopes.
3. For application default credentials, set `COLAB_AUTH=adc` for the plugin. In a terminal, run `uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab --auth adc sessions`, follow the printed `gcloud` step, then run `uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab --auth adc usage` to confirm ADC. Set `COLAB_AUTO=off` to disable the automatic route.

Every run asks a `colab-run` question before anything is uploaded or billed. It names the hardware, balance, files and bytes, secret-looking names, and the runtime policy, and the run continues only after `Approve once` or `Approve agent session` (the latter also covers later requests of the run within the same hardware and limits). This control is checked by the helper against the session transcript, which is weaker than the push and GitHub write approvals and is discipline, not a security boundary; the [colab-session README](../colab-session/README.md#what-you-approve) lists the limits. A free account works on a best-effort basis and availability is never guaranteed; `up` waits up to `colab_wait_minutes` for a device and never swaps the hardware on its own. `--colab` and `--compute=docker` are mutually exclusive.

Print the metric near the end of stdout because Colab keeps only the head and tail of logs larger than 10 MiB.

<a id="-workflow-overview"></a>

## 🗺️ Workflow overview

### Common paths and run internals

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

Inside `/research:run`, the fixed sequence is: build context from Git and JSONL history; spawn a bounded specialist; verify files changed; commit before measuring; run the metric; run the guard; keep, rework, or revert; write the diary and JSONL record; then check stuck runs, diminishing returns, and early-stop conditions. The commit-before-measure choice makes every rollback an auditable `git revert`.

The workflow is user-invoked and bounded. Chaining `/research:retro`, `/research:run --hypothesis`, or `/research:fortify` remains an explicit next action; no unattended campaign is promised.

<a id="-agents-and-optional-integrations"></a>

## 🔗 Agents and optional integrations

The plugin ships exactly two manually invocable agents:

| Agent                                             | Purpose                                                                                         | Not for                                                                      |
| ------------------------------------------------- | ----------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------- |
| [`research:scientist`](agents/scientist.md)       | Named-paper analysis, falsifiable hypotheses, experiment design, and result interpretation.     | Broad SOTA survey, data acquisition, or general Python.                      |
| [`research:data-steward`](agents/data-steward.md) | Dataset acquisition, provenance, split integrity, leakage checks, and data-pipeline validation. | ML hypothesis design, throughput optimization, or undocumented web scraping. |

- `research:scientist` expects a named paper, author, or arXiv anchor for paper implementation. It enforces one hypothesis per experiment, seed averaging, baselines, ablations, and mean ± standard deviation rather than best-run reporting.
- Skill-dispatched scientist reviews keep source, experiment state and existing ledgers read-only and write only caller-requested artifacts. This is an instruction boundary, not a tool sandbox. Persistent scientist memory is disabled; independent reviews use current caller-authorized evidence. Paper acquisition uses raw PDF downloads plus bounded Read pages, rather than a WebFetch summary.
- `research:data-steward` audits pagination completeness, schema, boundaries, deduplication, split isolation, stateful transforms, augmentations, and DataLoader configuration. It delegates unknown URL discovery to `foundry:web-explorer` when Foundry is available. Acquisition retains raw response bodies and pagination evidence through Bash; WebFetch provides HTML discovery only. External handoffs are mechanically fenced and recorded in `untrusted-content.md`.

Optional integrations are capability-gated:

- `foundry` (requires `foundry` plugin) supplies software, performance, architecture, and web-research agents. Most skills fall back to `general-purpose` role prompts when it is absent; Kaggle stops.
- `codemap-py` (requires `codemap-py` plugin) supplies structural context to `run` and `verify` when enabled and indexed. `--no-codemap` opts out; `--codemap` makes a usable index mandatory. Missing or stale-index preparation follows the provider contract automatically by default; explicit `LAZY_CODEMAP` confirm-first and `SCAN_NO_AUTOBUILD=1` frozen preferences remain controlling.
- A missing, timed-out or invalid registered checker leaves freshness `unknown`. Report the reason and continue when the CLI and index are usable, even in strict mode. Only a verified `current` verdict establishes freshness.
- Bridge checks use the active `CLAUDE_CONFIG_DIR` (default `~/.claude`) and respect project overrides. A registered install missing its manifest, launcher or a required skill (review, implement or advise) reports `stale` and cannot dispatch.
- `bridge@borda-ai-rig` enables `/research:run --codex`; it is never silently substituted when requested.
- The `colab-session` plugin, `uv` and a one-time Colab sign-in (see [Colab setup](#colab-setup)) enable `--colab` for `run` and `sweep`.
- `scipy` enables Wilcoxon significance in `retro`; without it, the report uses descriptive statistics.
- The authenticated Kaggle CLI is required for online competition grounding.

<a id="-hooks-rules-artifacts-and-bin-tools"></a>

## 📐 Hooks, rules, artifacts, and bin tools

### Hooks

The blueprint and sentinel classifiers treat command-table names inside fixed ordinary quoted search operands as inert data. Command substitutions, variable writes and existing arithmetic-expression refusals remain checked. JavaScript classifiers also reject executing Git configuration and environment overrides consistently with the Python manifest generator. The sentinel module retains its narrower command whitelist.

Hooks register from `hooks/hooks.json` when the plugin is enabled; no settings edit is needed.

Executable helper blocks resolve and export `PLUGIN_ROOT` before calling `python "$PLUGIN_ROOT/bin/<script>.py"`. Loaders render the plain bootstrap token in modes and templates to the validated owning-plugin path. The blueprint hook checks the bound source template and rendered command, preserving whitespace and blank lines inside quoted arguments in the digest. An altered quoted value uses normal permission checks, and deny rules remain effective. Run these examples from a host-substituted or loader-rendered copy, where the bootstrap token is available.

- They run `node` from PATH, then `/opt/homebrew/bin/node` or `/usr/local/bin/node`. When none exists, hooks skip without blocking and one `SessionStart` check reports once per session that they are inactive.
- The plugin's `bin/python` and native Windows `bin/python.cmd` probe candidate runtimes for Python 3.10+ before executing the workload once. An eligible system `python` takes precedence; missing eligible runtimes produce a clear diagnostic.

| Hook                                                       | Event                                                                         | Purpose                                                                                                                                |
| ---------------------------------------------------------- | ----------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| [`agent-router.js`](hooks/agent-router.js)                 | `PreToolUse(Agent)`                                                           | Exact agent route, semantic fallback, then `general-purpose`.                                                                          |
| [`allow-dispatch.js`](hooks/allow-dispatch.js)             | `PreToolUse(Bash)`                                                            | Only registered Bash auto-allow hook; asks the two decision modules below and logs one audit record.                                   |
| [`sentinel-read-allow.js`](hooks/sentinel-read-allow.js)   | decision module of `allow-dispatch.js`                                        | Allows only pre-canned read-only temporary-state idioms; other commands use normal permission checks.                                  |
| [`blueprint-allow.js`](hooks/blueprint-allow.js)           | decision module of `allow-dispatch.js`                                        | Allows a command only when it exactly matches this plugin's committed `blueprint-manifest.json`.                                       |
| [`audit-close.js`](hooks/audit-close.js)                   | `PostToolUse(Bash)`, `PostToolUseFailure(Bash)`, `SessionStart`, `SessionEnd` | Appends one audit record when a Bash call completes and at session boundaries; writes nothing to stdout.                               |
| [`write-guard.js`](hooks/write-guard.js)                   | `PreToolUse(Edit, Write, NotebookEdit)`                                       | Forces confirmation on writes to untracked protected files (agent instructions, permission config, pre-commit gate, package metadata). |
| [`stale-plugin-check.js`](hooks/stale-plugin-check.js)     | `SessionStart`                                                                | Warns once per session and version when a replaced research version is running, and asks whether to restart or continue.               |
| [`enforce-topic-header.js`](hooks/enforce-topic-header.js) | `PreToolUse(AskUserQuestion)`, `PostToolUse(AskUserQuestion)`, `Stop`         | Requires a saved report and matching plain question summary; checks header-table delivery in the final reply (see `/research:topic`).  |
| [`report-header-table.js`](hooks/report-header-table.js)   | shared module                                                                 | Verifies header-table delivery for `enforce-topic-header.js`.                                                                          |
| [`lib/audit-log.js`](hooks/lib/audit-log.js)               | shared module                                                                 | Append-only audit record writer; never throws, never deletes. `RIG_AUDIT=0` disables writing only.                                     |

The audit log holds one JSON line per Bash call under `~/.claude/logs/audit/`; command text is never written.

After the guarded resolver prologue below, `verify` checks audit-log record hashes and `prune --older-than 30 --dry-run` previews deletion of old log files. Nothing schedules `prune`, and the log is an observation record, not tamper-evidence.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name research) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" verify
python -I "$PLUGIN_ROOT/bin/verify_blueprint_audit.py" prune --older-than 30 --dry-run
```

### Rules

| Rule                                                           | Purpose                                                                                        |
| -------------------------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| [`rules/quality-gates.md`](rules/quality-gates.md)             | Complete quality gates: confidence blocks, report/header format, adversarial review/fix loops. |
| [`rules/quality-gates-delta.md`](rules/quality-gates-delta.md) | Scope and output-routing delta used when foundry already delivers the shared gates.            |

Progress tables come only from the ledger helper and include reconciliation of previous dispositions and current carried, repeat-route and new findings for all tiers and security. Old means a known invariant, including closed history, rather than only previous-row carryover. Reviews run before a ledger are disclosed as pre-ledger prose, never invented table rows. Repeated review/fix requests, a second independent review of the same change, or a repeated skill review/fix cycle activate the full loop before the next reviewer dispatch, with its stop rules and round budget (a default of 4 review rounds after the baseline when none is stated, none for a request to repeat until clean or resolve all findings).

`rules/quality-gates.md` requires confidence blocks on analysis output, defines report-file and terminal-header formatting, and requires independent review/fix cycles to follow its local adversarial-loop procedure. With Foundry installed, each loop round uses `foundry:challenger --codex-full`. With Bridge alone, permitted independent passes use `bridge:review`. When a challenger round reports `"codex_blocked": "quota"`, the rest of that loop runs without Codex. Confidence describes the correctness of the delivered result and how it was checked. Completion and gate status are reported separately.

For user-visible changes in a repository with a changelog, the lead records the intent as a `- TODO:` entry when the plan is known, switches it to `- WIP:` when implementation starts and finalizes it after verification. Review static content in the diff or run its consumer. Do not add tests or hooks that only check for literal text or keys visible in the diff.

`/research:setup` installs one variant at `research-quality-gates.md`:

- When a foundry-owned `foundry-quality-gates.md` carrying the loop trigger and Codex quota stop is already delivered, it links `rules/quality-gates-delta.md` — this plugin's scope and output-routing sections only.
- Otherwise it links the complete `rules/quality-gates.md`, so a standalone install loses no rule.
- The form is chosen on each run: after foundry's rules are first delivered, upgraded, removed or downgraded, re-run `/research:setup` so the link switches form.

Before changing rule links, setup validates every source rule: a non-empty regular UTF-8 Markdown file of at most 1 MiB, with a heading, no control characters except tabs and line endings, and closed optional frontmatter. Invalid content aborts before any link is installed or removed.

### Permissions merge

`/research:setup` merges the plugin's `permissions-allow.json` and `permissions-deny.json` into `~/.claude/settings.json`. The merge is additive and idempotent.

- Allow rules shipped by earlier versions are listed in `permissions-allow-retired.json`; setup removes exactly those.
- The deny list keeps destructive shell and git commands denied (`rm -rf`, `sudo`, `ssh`, `chmod 777`, force-push, `claude --dangerously-skip-permissions`). Deny entries are prefix matches, so they stop the documented command forms rather than every possible flag ordering.
- Setup removes only the obsolete `Bash(gh api repos/*:*)` and `Bash(gh api search/*)` allow entries and the broad `Bash(claude:*)`, `Bash(find:*)`, `Bash(node:*)`, `Bash(sed:*)` and `Bash(eval:*)` entries; nothing replaces them. Every other existing allow and deny entry is preserved.

Research ships no git/gh guard; foundry provides it when installed. New installs ship no `gh api` entry (`Bash(gh api repos/*)`, `Bash(gh api graphql:*)` and `Bash(gh api search/*)` also matched writes, `--hostname <host>` or `-F key=@file`) and omit `Bash(git branch:*)` and `Bash(git tag:*)`, so commands covered only by those entries, including API writes and branch/tag deletion, reach the normal permission prompt without foundry. Routine reads such as `git branch --show-current` may also prompt; with foundry installed, its gh read lane frees plain `gh api` reads.

Upgrades remove an existing `Bash(gh api search/*)` entry. Existing `Bash(git branch:*)` and `Bash(git tag:*)` entries stay because foundry uses the same strings, and a leftover `Bash(gh api repos/*)` or `Bash(gh api graphql:*)` is left for `/foundry:setup` to remove. Standalone users must remove those manually to get the new prompt behavior. For stale gh deny entries from older versions, run `/foundry:setup` (requires `foundry` plugin); research setup preserves those denies.

### Bin tools

Helper scripts live in `bin/` and are invoked by the skills; they are not user commands. User-visible ones referenced above: `bin/check_iteration_scope.py` (iteration and rework scope checks), `bin/fortify_metric_stats.py` (fortify noise model), `bin/fence_untrusted.py` (external content and derived handoffs in verify, topic, Kaggle and data-steward), and `bin/verify_blueprint_audit.py` (audit-log verify and prune).

<a id="-current-boundaries"></a>

## 🧭 Current boundaries

These are current constraints, not promises about future releases:

- `/research:run` operates on the current Git worktree and can create commits or reverts. Review `scope_files`, metric commands, guard commands, and the resulting diff before accepting a campaign result.
- Research does not provide datasets, GPU capacity, Kaggle credentials, Colab runtimes, Codex, or specialist companion plugins; those remain user-managed prerequisites.
- `fortify` executes ablations locally. Worktree isolation protects the main worktree, but it does not make arbitrary metric or guard commands safe.
- Statistical conclusions are limited by run history, baseline design, data quality, and independence assumptions. `retro` reports what it computed; it does not establish causal validity.
- A Codemap index still missing or stale after permitted automatic preparation reduces structural context, and an unavailable optional specialist falls back or stops according to the specific skill contract.
- `--colab`, `--compute=docker`, `--codex`, `--researcher`, and `--architect` are explicit requirements when requested; the workflow reports missing capability instead of pretending it ran.
- Rule links can outlive plugin uninstall because Claude Code has no uninstall cleanup hook; ownership must be checked before manual removal.

<a id="-troubleshooting"></a>

## 🔍 Troubleshooting

### Common failure messages and recovery

**`No program.md found`**: run `/research:plan "<measurable goal>"` or pass an existing contract path to `/research:judge` and `/research:run`.

**Validation was skipped**: metric and guard executability remains unverified, disclosed as medium and excluded from Required Changes. An otherwise sound program can still receive `APPROVED`; each unexecuted command carries its reason in the report and terminal summary.

**A topic question is blocked by the report gate**: ensure `.reports/research/topic-<branch>-<date>.md` exists and its `---` header is rendered before the follow-up question. The gate is scoped to an active topic run and expires after its resolution window.

**Metric command failed or emitted no number**: run `metric_cmd` directly and make it print one parseable float, optionally with a label such as `F1: 0.82`. Wrap table or structured output in a command that extracts one number.

**Guard command exited non-zero during judge**: fix the underlying current-code failure first, then rerun judge. An executed failing guard is a critical finding.

**`--colab` stops**: install the `colab-session` plugin and `uv`, complete the one-time sign-in in [Colab setup](#colab-setup), and use only one of `--colab` or `--compute=docker`. A `capacity` stop means the requested device is busy; retry later or ask for another type while no baseline exists. A stop for a changed environment means the allocated hardware differs from the baseline, so start a new run.

**`--compute=docker` stops**: verify that a Docker daemon is reachable and that the metric/guard commands are valid inside the configured image.

**`--codex` stops**: put the `claude` executable on `PATH` and install and enable `bridge@borda-ai-rig`; the requested co-pilot is not silently replaced.

**Run stops after five consecutive discards**: inspect `.experiments/state/<run-id>/diary.md`, then adjust the goal, scope, strategy, or hypothesis queue before retrying. The stop prevents blind looping.

**`fortify: BLOCKED`**: complete `/research:run` and obtain an `APPROVED` `/research:judge` report for the same program before running ablations.

**`/research:kaggle` stops before generation**: install Foundry so `foundry:sw-engineer` is available and authenticate the Kaggle CLI for online grounding. Use `--inference-only` only with a checkpoint path available to the generated script.

**`retro` reports no significance value**: install `scipy`, or interpret the descriptive statistics when fewer than six kept iterations are available.

**Rule setup reports a conflict**: inspect the destination target. `/research:setup` replaces only links proven to belong to this plugin or its cache lineage; use `--approve` only after reviewing a real conflicting target.

## 📝 Related articles

- [From Two Days of EDA to "Solve This Competition": A Kaggle Workflow, Compressed](https://pub.towardsai.net/from-two-days-of-eda-to-solve-this-competition-a-kaggle-workflow-compressed-aa5cea49c416) (Towards AI, Sep 2026): the agent-assisted Kaggle workflow behind the Research plugin's competition skill.

<a id="-contributing-and-maintenance"></a>

## 🙏 Contributing and maintenance

Contributing or want internals? See [DEVELOPMENT.md](DEVELOPMENT.md).

- Canonical sources are the ten `skills/*/SKILL.md` files, the two `agents/*.md` files, `rules/*.md`, registered hooks, sidecar references, and `bin/*`.
- Keep this README synchronized when a public skill, flag, trigger, prerequisite, output path, hook, or boundary changes.
- The current plugin version is recorded in `.claude-plugin/plugin.json`.

<a id="-acknowledgments-and-license"></a>

## 🙏 Acknowledgments and license

Research automation design draws on [fcakyon/phd-skills](https://github.com/fcakyon/claude-skills) for hook-first guardrails and [karpathy/autoresearch](https://github.com/karpathy/autoresearch) for metric-driven, commit-preserving iteration contracts. Those influences inform the design; this plugin's current behavior is defined by its shipped skills, agents, hooks, rules, and tests.

Research is licensed under Apache-2.0.
