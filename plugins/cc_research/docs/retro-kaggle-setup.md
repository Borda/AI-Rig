# Research — retro, kaggle, setup

[📖 Research README](../README.md)

Reference for `/research:retro`, `/research:kaggle` and `/research:setup`. `retro` is worth running after a campaign: it reports significance and dead iterations, so you can judge the gains before adopting them.

## Workflow index

<a id="research-retro"></a>

### `/research:retro`

| At a glance |  |
| -- | -- |
| Use when | Analyzing a completed campaign |
| Invocation | `/research:retro [<run-id>]` |
| Produces | `.reports/research/retro-<branch>-<date>.md` |

Automatic run selection:

- It ranks completed and goal-achieved runs by timezone-aware `completed_at`, falling back to the `state.json` modification time when the stamp is missing or invalid.
- The greatest run ID in lexical order wins ties.
- Adding notes to a run directory never changes its rank.
- Both `/research:retro` and `/research:fortify` honor explicit run IDs.

#### Retrospective statistics and next-hypothesis queue

Reads a completed run's JSONL and diary without changing code or experiment state. It computes a one-sided one-sample Wilcoxon comparison of kept iterations against the baseline when at least six kept iterations and `scipy` are available. Otherwise it reports descriptive statistics.

```text
/research:retro
/research:retro <run-id>
/research:retro <run-id> --compare <run-id-2>
/research:retro <run-id> --threshold 0.005 --alpha 0.01
```

The report covers direction-aware significance, dead plateaus and churn, suspicious jumps above two standard deviations, strategy effectiveness, failure patterns, diminishing returns, and three to five next hypotheses compatible with `/research:run --hypothesis`.

`bin/retro_scan.py` deterministically records dead windows and suspicious jumps in `dead-iters.json` and `suspicious-jumps.json`; null or timed-out measurements never enter jump arithmetic.

- `--compare` requires matching program file, goal, program SHA-256 and metric command.
  - A mismatch or a value recorded by only one run stops comparison with `Cannot compare runs of different programs` or `Cannot compare runs with different metrics`.
  - If neither run records a field, retro warns that identity is unverified.
  - Retro warns and substitutes `higher` for each missing direction, so it matches an explicit `higher`.
  - Different effective directions stop comparison with `Cannot compare runs with different metric directions`.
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

| At a glance |  |
| -- | -- |
| Use when | Generating a Kaggle competition notebook as a Jupytext `# %%` Python script |
| Invocation | `/research:kaggle <competition-name>` |
| Requires | `foundry:sw-engineer`; stops when unavailable |
| Produces | `.experiments/kaggle/<competition-name>.py` |

Generates a Kaggle competition notebook as a Jupytext `# %%` Python script. It grounds schema and submission format through the authenticated Kaggle CLI, then produces an EDA → baseline → training → inference pipeline where the selected mode requires it. It requires `foundry:sw-engineer` and stops when that required agent is unavailable.

**Execution architecture** — animated diagram of fans, joins and gates.

![/research:kaggle execution architecture: fans, joins and gates (animated)](../assets/images/kaggle-arch.svg)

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

Generated notebooks use:

- small single-purpose cells, with a why for each meaningful cell;
- visual EDA and leakage-safe evaluation;
- PTL plus torchmetrics for DNN training;
- separate checkpoint load/inference.

Credentials are not written to the notebook. Output is `.experiments/kaggle/<competition-name>.py` or the inference suffix. An opt-in Step 4 gate can additionally distill notebook helpers into a tested `src/` package.

Grounding and generation:

- Grounding selects the sample submission from the actual listing with a case-insensitive `sample.*submission` match, preserving its filename and casing; ambiguous matches require an explicit listed-file choice.
- Competition, competitor and other external findings are mechanically fenced before the notebook-generation prompt, with an `untrusted-content.md` record.
- Generation uses the shared 900-second Agent deadline; missing output or deadline expiry is reported as timed out.

<a id="research-setup"></a>

### `/research:setup`

#### Rule delivery, ownership checks, and conflicts

| At a glance |  |
| -- | -- |
| Use when | Installing or refreshing this plugin's rule links |
| Invocation | `/research:setup [--approve]` |
| Produces | Namespaced links under `~/.claude/rules/` |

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

See also: [Research — topic, plan, judge](plan-and-review.md) · [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — the experiment contract](experiment-contract.md) · [Research — workflow outputs](outputs.md) · [Research — workflows](workflows.md) · [Research — agents and integrations](agents-and-integrations.md) · [Research — hooks, rules, artifacts and bin tools](internals.md) · [Research — troubleshooting](troubleshooting.md)
