# Codemap-py — benchmark evidence

[📖 Codemap-py README](../README.md)

Measured benchmark results behind the plugin's claims, with their limits stated beside them so you can judge how far they apply to your project.

<a id="-benchmark-evidence"></a>

## 📈 Benchmark evidence

| At a glance | Detail |
| -- | -- |
| Claim | On structural questions with unresolved dependency or caller scope, a required Codemap Skill reduced context and elapsed time in every model stratum measured so far. |
| Quality | The aggregate semantic answer score improved in five of the six strata. |
| Scope | Historical scored-cell summaries; the record retains unfavorable and unobserved cells. |

Headline claim, bounded: on structural questions with unresolved dependency or caller scope, a required Codemap Skill reduced context and elapsed time in every model stratum measured so far, and improved the aggregate semantic answer score in five of the six.

The sixth, the 2026-09-07 Codex `gpt-5.6-sol` stratum, is a quality tie against a control already at a median score of 1.000 — the cost reduction reproduced there and the quality gain did not.

> [!NOTE]
>
> These are historical scored-cell summaries, not an all-assigned pass rate; the record retains unfavorable and unobserved cells.

Headline results, 45-task structural cohort shared by both providers, `C_strict` (required Skill) against the no-Codemap baseline, measured 2026-09-06:

| Provider | Model | Paired n | Baseline accuracy | Treatment accuracy | Gain | Input tokens | Elapsed |
| -- | -- | -: | -: | -: | -: | -: | -: |
| Claude | Haiku | 39 | 71.8% (28/39) | 87.2% (34/39) | +15.4 pp (+6) | −80% | −74% |
| Claude | Sonnet | 42 | 83.3% (35/42) | 92.9% (39/42) | +9.5 pp (+4) | −57% | −53% |
| Claude | Opus | 43 | 88.4% (38/43) | 97.7% (42/43) | +9.3 pp (+4) | −19% | −31% |
| Codex | Luna | 43 | 88.4% (38/43) | 97.7% (42/43) | +9.3 pp (+4) | −29% | −36% |
| Codex | Terra | 40 | 87.5% (35/40) | 92.5% (37/40) | +5.0 pp (+2) | −42% | −51% |
| Codex | Sol | 45 | 93.3% (42/45) | 93.3% (42/45) | 0.0 pp (+0) | −51% | −49% |

How to read it:

> [!WARNING]
>
> Not yet checked for denied tool calls. A December 2026 audit of newer reruns found that Claude Code denied 211 of 214 interpreter calls across three agentic runs (121 of 123 in the plain arm), because the prompt told agents to compute through the interpreter.
>
> The September runs in this table were not checked for such denials, so the input and time reductions describe one setup and are not a promise for yours. The audit report is a local file and is not published here.

Measurement notes:

- Input tokens and elapsed are per-task medians of treatment ÷ baseline restated as change; Codex input tokens are gross, mostly cached, and the Codex runner records no per-cell cost.
- Every stratum is one study at one repetition per cell, never a Codex or Claude average.
- Every row has some tasks where the Codemap arm cost more: reading less is a distributional result, never a per-task guarantee.

Where it helps and where it does not:

- Optional use (`B_auto`) is not reliable.
  - On Codex it regressed on agentic import-graph tasks under prompts that left the answer population implicit, and splitting by whether a cell actually queried Codemap changed nothing on the structural cohort.
  - Required use of the Skill is what produced the effect.
- A fully localized edit with no unresolved structural fact is not a Codemap workload: single- and multi-file Fix stages cost 15–45% more input at identical correctness.
- Agentic blast-radius tasks (16 shared tasks): every required-Skill cell reports full recall and no baseline does.
  - The Codex accuracy gains there were measured under prompts that did not state the answer population.
  - A re-run with explicit populations inverted the Luna accuracy half while the output-token and latency savings held.

Extended suite (20 graph-query tasks, six model studies, 2026-09-08–09):

- Optional Codemap raised Claude Haiku semantic credit from 77.9% to 97.3% with whole-arm cost down 46.4%.
- Codex required use cut median output tokens (−15% to −41%) and elapsed time (−9% to −34%) on correct-answer pairs while gross input rose.
- One repetition on one graph-centric repository limits generalization.

Accuracy censuses (2026-11-16), run without a model: `benchmarks/run-import-census.py` scores import edges against a stdlib-`ast` truth and `benchmarks/run-callgraph-census.py` scores `fn-rdeps` callers against a jedi reference.

| Census | Scope | Result |
| -- | -- | -- |
| Import edges | Three held-out repositories of the baseline set | Recall 7128/7128; 133 false positives, all the deliberate parent-package edge. |
| Import edges | Five further held-out repositories | Recall 7075/7077 with strict precision 0.959 (parent-package-adjusted 0.999). |
| Call graph | Two repositories (rich, click) | Recall 0.555 and precision 0.999 before instance-call inference, 0.854 and 0.995 after. |

Records are archived under `benchmarks/results-archive/` as `2026-11-16-*census*`; the limits table below lists what these samples do not cover.

Full per-cohort narrative: [DEVELOPMENT.md](../DEVELOPMENT.md#benchmark-narrative). Full cohorts, estimators, per-provider snapshots, distributions, and caveats: [benchmark results](../../../benchmarks/README.md#results).

See also:

- [Codemap-py — adaptive use](adaptive-use.md)
- [Codemap-py — build and query the index](scan-and-query.md)
- [Codemap-py — honest limits](limits.md)
- [Codemap-py — skills](skills.md)
- [Codemap-py — integration with other plugins](integration.md)
- [Codemap-py — test impact, rename and telemetry](test-impact-and-rename.md)
- [Codemap-py — architecture and index locations](architecture.md)
- [Codemap-py — troubleshooting](troubleshooting.md)
- [Codemap-py — configuration and compatibility](configuration.md)
