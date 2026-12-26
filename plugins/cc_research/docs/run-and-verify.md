# Research — run, sweep, verify, fortify

[📖 Research README](../README.md)

Reference for `/research:run`, `/research:sweep`, `/research:verify` and `/research:fortify`. `run` is the core loop. The other three wrap it: `sweep` chains the steps before it, and `verify` and `fortify` check the result afterwards.

## Workflow index

<a id="research-run"></a>

### `/research:run`

#### Bounded metric-improvement loop, flags, and state

| At a glance |  |
| -- | -- |
| Use when | Running a bounded improvement campaign |
| Invocation | `/research:run <program.md>` |
| Requires | An existing `program.md`; a clean Git worktree |
| Produces | State, iteration log, diary, and report under `.experiments/` and `.reports/research/` |

Runs the core loop. Each iteration follows the same six steps, so you can read any one of them and know what happened:

1. builds bounded context;
2. proposes one scoped change;
3. verifies that files changed;
4. commits before measuring;
5. runs the metric and guard;
6. keeps a guarded improvement, or reverts the change.

A campaign defaults to 20 iterations and is capped at 50. Five consecutive discards trigger strategy escalation; when neither proposal produces a kept change, the run ends through reporting with `stop_reason: stuck`.

Run requires an existing `program.md`, including on resume. A bare goal redirects to `/research:sweep`; missing programs stop before configuration or interrupted-iteration recovery. A dry-run or walkthrough traces the requested steps without executing commands or iterations.

**Execution architecture** — animated diagram of fans, joins and gates.

![/research:run execution architecture: fans, joins and gates (animated)](../assets/images/run-arch.svg)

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

Supported flags are `--resume`, `--team`, `--compute=local|colab|docker|jobs`, `--colab[=<hardware>]`, `--codex`, `--researcher`, `--architect`, `--journal`, `--hypothesis <path>`, `--scientist`, `--codemap`, `--no-codemap`, and `--keep "<items>"`.

| Strategy | Agent | Typical goal signals |
| -- | -- | -- |
| `perf` | `foundry:perf-optimizer` | latency, throughput, memory |
| `code` | `foundry:sw-engineer` | coverage, complexity, coupling |
| `ml` | `research:scientist` | accuracy, loss, F1, AUC |
| `arch` | `foundry:solution-architect` | modularity, cohesion |
| `auto` | inferred from keywords | default when no explicit strategy |

The `ml` and `arch` specialists propose changes without modifying source; `foundry:sw-engineer` applies the selected proposal. The same separation applies to team Phase C. Docker proposals are validated in the sandbox before source application.

#### Compute and integration flags

- Default execution is local.
- `--compute=docker` requires a reachable Docker daemon and routes metric/guard verification through the sandbox.
- `--compute=jobs` measures each committed experiment on a rented Modal machine through the [`jobs-runner`](../../jobs-runner/README.md) plugin. It is used only when asked for, never picked by the accelerator rule.
  - Set `jobs_cap_usd`, the most one approval may cost: a resume or a new quote asks again with the same cap. `jobs_gpu`, `jobs_setup`, `jobs_image` and `jobs_upload` (what to send instead of the whole checkout) are optional.
  - One question at the start covers `max_iterations` + 2 measurements. The commands are fixed by it; the upload is whatever git lists in the checkout at each measurement, so ignored data must be fetched by `jobs_setup`.
  - Interrupting a measurement stops its rented machine before the call ends. Changing the metric, guard, setup, limits, upload paths, GPU or image during a run needs a new approval.
  - Each measurement is one job on a fresh machine that runs setup, the metric and the guard.
- `--colab[=HW]` measures each committed experiment on a Colab GPU or TPU through the [`colab-session`](../../colab-session/README.md) plugin, which drives the pinned [`google-colab-cli`](https://github.com/googlecolab/google-colab-cli) without a browser.
  - It needs that plugin, `uv` and a one-time Google sign-in (see [Colab setup](outputs.md#colab-setup)).
  - Bare `--colab` now requests `T4` regardless of the program's accelerator preference; it used to accept whatever notebook was connected, so this is a breaking change.
  - `HW` is a GPU (`T4`, `L4`, `G4`, `H100`, `A100`), a TPU (`v5e1`, `v6e1`) or `cpu` for a CPU runtime.
  - `+highram` after `cpu`, `T4`, `G4`, `H100` or `A100` asks for the High-RAM shape (Colab Pro or Pro+).
  - The run compares the allocated hardware with the request and stops instead of silently using another device.
  - Run `colab_call.py hardware` to list supported names. The resolver refuses an unknown name.
- Colab can also start without the flag:
  - It starts when the program sets `accelerator: gpu`, `tpu` or a hardware name, the requested device family is unavailable locally, and Colab is installed and signed in: `resolve-compute` routes the run to Colab.
  - `COLAB_AUTO=off` or `colab_auto: false` disables this automatic route; an explicit `--colab` or `--compute=colab` always means Colab and stops when it is unavailable.
  - `accelerator: cpu` never starts Colab on its own: a CPU runtime needs `compute: colab` or `--colab=cpu`.
  - If the automatic route is off, declined or unavailable, or a fresh run's preflight refuses it (for example `metric_repeats` times `metric_timeout_sec` above 480 s), the run continues locally with one warning that names the reason, `accelerator: none` and `--compute=local`.
- One Colab job runs all `metric_repeats` of a measurement; `metric_repeats` times `metric_timeout_sec` may not exceed 480 s, and guard and setup limits may not exceed 480 s either.
- A change of environment stops the campaign:
  - The first baseline metric records the environment fingerprint (compute, accelerator, GPU, driver, CUDA, Python, framework).
  - Every later job, including the baseline guard, checks against it; on a difference the uncompared experiment commit is reverted with the decision `environment changed` and the run stops, so a new run measures a fresh baseline.
  - Runs with the same fingerprint on different VMs count as comparable, with noise covered by `metric_repeats` and `min_delta_pct`.
- Runtime release:
  - Unless `colab_keep_runtime: true`, the lead attempts release after each measurement batch (all samples plus the guard). Idle time on a kept runtime costs compute units.
  - The lead also checks release before questions and on campaign stops.
  - At the `LOCKED=1` retry cutoff it skips `down` and reports release as unverified.
  - When release remains unverified, the run stops and the report shows any stop and check commands exactly as the helper printed them.
- Agents the campaign spawns are told the lead measures on Colab, so they never request Colab themselves and one approval covers the campaign.
- An experiment commit Colab cannot take (for example a file over 20 MB) is reverted as `not deployable` instead of stopping the campaign, and a refused runner upload is retried instead of being logged as a setup failure.
- `--codex` requires `bridge@borda-ai-rig` installed and enabled; the bridge availability probe does not require a `claude` CLI in the current host.
- `--codex` co-pilot deliberately builds on Claude's uncommitted Phase 2 edit as a sanctioned exception to the clean-tree step of the Write-Delegation Checklist.
  - Both passes are reviewed as one combined change set under the existing scope, snapshot, diff-review, and bridge no-commit safeguards.
- `--codex` co-pilot stops for the rest of the run, including R7 delegation, when a bridge call ends on a harness-classified `quota-exhausted` fault:
  - The fault comes from the incident file the bridge links, never from the verdict text.
  - The run continues without Codex, and the iteration diary notes `codex-blocked:quota` instead of a Codex no-op.
  - Rate limits and model-capacity stops keep the per-pass handling.
  - The stop survives `--resume` of the same run. Typing `--codex` again on that resume (`/research:run --resume <program.md> --codex`, for example after adding credits) is a fresh approval that lifts a stop stored before it; the Codex run budget already spent still counts. A stop recorded later in the same Claude Code session stays, even if the lift step runs again; resume from a new session to approve Codex again.
- Explicit integrations stop when unavailable rather than silently degrading.

#### Hypothesis and resume flags

- `--researcher` generates hypotheses with `research:scientist`; `--architect` adds architectural hypotheses from `foundry:solution-architect`. Both can run together, and every oracle annotates its own hypotheses' feasibility (no separate annotation pass).
- `--hypothesis <path>` consumes a pre-built JSONL queue without spawning an oracle. One entry is popped per iteration, progress is checkpointed, the file is never modified, and normal ideation resumes when the queue is exhausted.
- `--resume` continues only a run whose status is `running`.
  - It restores saved flags, sandbox, Colab and clarification settings, reuses the existing hypothesis file, and skips hypotheses already tried by id.
  - A branch that no longer contains `best_commit` requires an explicit continue-or-abort decision.
  - Logged outcomes finish any pending ledger flush without replay; an unlogged interrupted experiment commit is reverted and recorded with no invented metric.
  - Team recovery reconciles the persisted active iteration and queue position before advancing the cursor.
  - `--keep`, `--codemap` and `--no-codemap` typed with `--resume` apply to the resumed session, and `--codemap` without a usable index stops before the run is restored.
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
- `state.json` records the parsed contract under `config` — metric and guard commands, `metric.direction`, scope, compute, strategy, iteration ceiling, `metric_repeats`, and `min_delta_pct` — which `/research:fortify` and `/research:retro` read.
- Raw signed step delta, signed step percentage and baseline percentage are separate fields; unavailable measurements or zero percentage denominators remain `null`.
- With `metric_repeats` > 1 the individual runs are kept in `metric-runs.jsonl`.
- Hypothesis queues, checkpoints, and optional journals live under `.experiments/<run-id>/`.
- The final report is `.reports/research/run-<branch>-<date>.md`.

> [!WARNING]
>
> The run starts from a clean Git worktree and can create commits or reverts. Review scope files, commands, diffs, and the final report before accepting a campaign result.

<a id="research-sweep"></a>

### `/research:sweep`

#### Plan → judge/refine → run pipeline

| At a glance |  |
| -- | -- |
| Use when | Running plan → judge → campaign in one command |
| Invocation | `/research:sweep "<goal>"` |
| Produces | Contract, up to three judge/refinement passes, then a run |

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

| At a glance |  |
| -- | -- |
| Use when | Checking an implementation against a paper |
| Invocation | `/research:verify <paper>` |
| Produces | Formula, hyperparameter, evaluation, notation, and citation-chain audit |

Audits whether code matches a named paper; it does not judge whether the paper's claims are valid. Input may be a PDF path, arXiv/PDF URL, DOI URL, or pasted full paper text.

Remote PDFs:

- They require `curl`, permitted HTTPS network access to the source and its redirects, and Read support for PDF pages.
- Downloads are capped at 100 MiB and checked for the PDF signature.
- DOI/HTML landing pages are used only to locate a full PDF.
- If no accessible full PDF is reachable, or download/Read fails, verify stops and requests a local PDF or pasted full text; it never substitutes a WebFetch summary.

```text
/research:verify paper.pdf
/research:verify paper.pdf --scope "src/model/**/*.py"
/research:verify paper.pdf --program program.md --strict
/research:verify paper.pdf --dim F,H --no-codemap
```

The five dimensions are formula (`F`), hyperparameter (`H`), evaluation (`E`), notation (`N`), and citation chain (`C`).

- The model transcribes paper text to `paper.raw.md`, marking unreadable equations or values UNVERIFIABLE.
- `bin/fence_untrusted.py` mechanically fences the paper, extracted metadata and claims, codebase scope, and non-empty codemap output as `paper.md`, `claims.md`, `scope.md` and `structural-context.md`; the scientist treats all four as data only.
- Paper- and agent-derived report bodies and terminal summaries are mechanically fenced too.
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

| At a glance |  |
| -- | -- |
| Use when | Testing which changes mattered |
| Invocation | `/research:fortify <run-id>` or `/research:fortify program.md` |
| Requires | A completed run and an `APPROVED` judge report for the same program |
| Produces | Isolated-worktree ablations and component-importance report |

Runs one-component-at-a-time ablations after a completed run and an `APPROVED` judge report for the same program.

It identifies candidates from the diff and diary, creates an isolated Git worktree for each variant, runs metric and guard commands locally, ranks importance, and can generate venue-specific reviewer Q&A.

**Execution architecture** — animated diagram of fans, joins and gates.

![/research:fortify execution architecture: fans, joins and gates (animated)](../assets/images/fortify-arch.svg)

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

| Class | Metric loss after component removal |
| -- | -- |
| `CRITICAL` | More than 50% of the full metric |
| `SIGNIFICANT` | 10–50% of the full metric |
| `MARGINAL` | Less than 10% of the full metric |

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

See also: [Research — topic, plan, judge](plan-and-review.md) · [Research — retro, kaggle, setup](retro-kaggle-setup.md) · [Research — the experiment contract](experiment-contract.md) · [Research — workflow outputs](outputs.md) · [Research — workflows](workflows.md) · [Research — agents and integrations](agents-and-integrations.md) · [Research — hooks, rules, artifacts and bin tools](internals.md) · [Research — troubleshooting](troubleshooting.md)
