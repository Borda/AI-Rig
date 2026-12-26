# Research — agents and integrations

[📖 Research README](../README.md)

Two specialist agents do the focused work, and a few optional integrations add more when you have them installed. Nothing optional is required to start.

| At a glance |  |
| -- | -- |
| Covers | The two manually invocable agents and the capability-gated integrations |
| Agents | [`research:scientist`](../agents/scientist.md), [`research:data-steward`](../agents/data-steward.md) |
| Related | [Research — workflows](workflows.md) · [Research — troubleshooting](troubleshooting.md) |

<a id="-agents-and-optional-integrations"></a>

## 🔗 Agents and optional integrations

The plugin ships exactly two manually invocable agents:

| Agent | Purpose | Not for |
| -- | -- | -- |
| [`research:scientist`](../agents/scientist.md) | Named-paper analysis, falsifiable hypotheses, experiment design, and result interpretation. | Broad SOTA survey, data acquisition, or general Python. |
| [`research:data-steward`](../agents/data-steward.md) | Dataset acquisition, provenance, split integrity, leakage checks, and data-pipeline validation. | ML hypothesis design, throughput optimization, or undocumented web scraping. |

- `research:scientist` expects a named paper, author, or arXiv anchor for paper implementation. It enforces one hypothesis per experiment, seed averaging, baselines, ablations, and mean ± standard deviation rather than best-run reporting.
- Skill-dispatched scientist reviews keep source, experiment state and existing ledgers read-only and write only caller-requested artifacts. This is an instruction boundary, not a tool sandbox.
- Persistent scientist memory is disabled; independent reviews use current caller-authorized evidence.
- Paper acquisition uses raw PDF downloads plus bounded Read pages, rather than a WebFetch summary.
- `research:data-steward` audits pagination completeness, schema, boundaries, deduplication, split isolation, stateful transforms, augmentations, and DataLoader configuration.
  - It delegates unknown URL discovery to `foundry:web-explorer` when Foundry is available.
  - Acquisition retains raw response bodies and pagination evidence through Bash; WebFetch provides HTML discovery only.
  - External handoffs are mechanically fenced and recorded in `untrusted-content.md`.

Optional integrations are capability-gated:

- `foundry` (requires `foundry` plugin) supplies software, performance, architecture, and web-research agents. Most skills fall back to `general-purpose` role prompts when it is absent; Kaggle stops.
- `codemap-py` (requires `codemap-py` plugin) supplies structural context to `run` and `verify` when enabled and indexed.
  - `--no-codemap` opts out; `--codemap` makes a usable index mandatory.
  - Missing or stale-index preparation follows the provider contract automatically by default; explicit `LAZY_CODEMAP` confirm-first and `SCAN_NO_AUTOBUILD=1` frozen preferences remain controlling.
- A missing, timed-out or invalid registered checker leaves freshness `unknown`. Report the reason and continue when the CLI and index are usable, even in strict mode. Only a verified `current` verdict establishes freshness.
- Bridge checks use the active `CLAUDE_CONFIG_DIR` (default `~/.claude`) and respect project overrides. A registered install missing its manifest, launcher or a required skill (review, implement or advise) reports `stale` and cannot dispatch.
- `bridge@borda-ai-rig` enables `/research:run --codex`; it is never silently substituted when requested.
- The `colab-session` plugin, `uv` and a one-time Colab sign-in (see [Colab setup](outputs.md#colab-setup)) enable `--colab` for `run` and `sweep`.
- `scipy` enables Wilcoxon significance in `retro`; without it, the report uses descriptive statistics.
- The authenticated Kaggle CLI is required for online competition grounding.

See also: [Research — topic, plan, judge](plan-and-review.md) · [Research — run, sweep, verify, fortify](run-and-verify.md) · [Research — retro, kaggle, setup](retro-kaggle-setup.md) · [Research — the experiment contract](experiment-contract.md) · [Research — workflow outputs](outputs.md) · [Research — workflows](workflows.md) · [Research — hooks, rules, artifacts and bin tools](internals.md) · [Research — troubleshooting](troubleshooting.md)
