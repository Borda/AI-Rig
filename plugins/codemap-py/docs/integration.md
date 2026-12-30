# Codemap-py — integration with other plugins

[📖 Codemap-py README](../README.md)

How other plugins consume the index and the complete integration mode reference. You only need this page if you run codemap-py alongside one of the consumer plugins listed below.

<a id="-integration-with-other-plugins"></a>

## 🔗 Integration with other plugins

| At a glance | Detail |
| -- | -- |
| Consumers | Claude: `foundry`, `oss`, `develop`, `research`. Codex: `codex-rig`. |
| Invocation | `/codemap-py:integration audit` or `$codemap-py:integration`. |
| Modes | `audit`, `plan`, `apply`, `sync`, `demo`. |

The integration engine has an explicit closed consumer set:

- Claude consumers: `foundry`, `oss`, `develop`, and `research`.
- Codex consumer: `codex-rig`.

`/codemap-py:integration audit` or `$codemap-py:integration` reports observed installed versions, roots, protocol compatibility, managed blocks, runtime-scoped telemetry, and wiring state without guessing at unavailable runtime facts.

### Shared contracts

Shared contracts are read live, not copied:

- Claude consumers load two files from the active `codemap-py` install, resolved through each consumer's own `resolve_shared_path.py codemap-py claude-skills/_shared`.
  - `claude-skills/_shared/codemap-gates.md` holds the missing/stale-index gates and `LAZY_CODEMAP`.
  - `claude-skills/_shared/codemap-context.md` holds query mechanics, evidence lines, and the batch pre-flight.
- The install record picks the version; the resolver's newest-cache tier is a degraded fallback used only when no usable install record exists or the recorded install lacks the subdir.
- Upgrading `codemap-py` upgrades the contract everywhere at once.
- Without the plugin installed, every consumer prints its own "contract absent — use fallback below" line and continues; a `codemap-py` CLI on `PATH` without the plugin install is treated the same way.

### Consumer behavior

Consumer integrations treat Codemap as optional structural context:

| Situation | Behavior |
| -- | -- |
| Missing canonical index | Normal queries prepare it automatically; explicit frozen mode retains a structured missing-index error. |
| Stale index | Normal queries attempt bounded refresh; retain any remaining stale-data caveat and targeted source inspection. Explicit opt-outs remain controlling. |
| Unavailable launcher | Use the host's normal source exploration rather than silently claiming that no callers or tests exist. |

### Integration modes

- `audit` is the bounded read-only route.
  - It reports observed provider and consumer versions, managed blocks, index identity, runtime-scoped logs, usage and findings.
  - It also reports bounded provider content identity, same-version content drift, and an explicit `session_catalog: unobservable` state when the native listing has no session provenance.
- `plan` writes an inspectable candidate and SHA-256.
- `apply` changes only an approved managed block in checked-in consumer source.
- `sync` installs only an approved local candidate or immutable release through the native runtime CLI.
- `demo` records audit evidence plus one representative structural smoke query; it does not claim a plain-vs-structural comparison, token savings, or current-session activation.
- Both mutation modes require the plan SHA-256 and never push Git, publish a release, edit installed caches directly, or write global Codex instructions.

> [!NOTE]
>
> Audit reports provider identity and active-guidance reachability/content separately; it cannot claim live fresh-session activation or semantic currency from hashes alone.
>
> After a runtime sync, follow the host's fresh-session guidance. For Codex, `shared/codemap-py-integration.md` is metadata-only; the active consumer contract owns launcher validation and query guidance.

### Complete integration mode reference

The integration skill is a thin, source-owned adapter over `codemap-py integrate`. It has a closed consumer set (above); it does not discover arbitrary plugins or invoke another runtime's model.

| Mode | Supported arguments | Writes or mutates |
| -- | -- | -- |
| `audit` | \[`--runtime {claude,codex,both}`\] \[`--json`\] \[`--since YYYY-MM-DD`\] | Nothing; reports observed provider/consumer/index/log evidence, findings, and remediation. |
| `plan` | \[`--runtime ...`\] \[`--consumers <csv>`\] \[`--source {local-candidate,release}`\] \[`--out <artifact>`\] | A reviewable plan artifact containing targets, hashes, argv, and rollback identities. |
| `apply` | `--plan <artifact> --approve <sha256>` | Approved managed blocks in checked-in consumer source only. |
| `sync` | `--source {local-candidate,release} --plan <artifact> --approve <sha256> [--runtime ...]` | Approved local runtime plugin state through the native runtime CLI. |
| `demo` | \[`--runtime {claude,codex,both}`\] | Audit plus one structural smoke query; disposable evidence only. |

Routing and exit codes:

- Usage/telemetry requests route to `debrief-coding` before integration runs.
- No arguments or flags only select `audit`, preserving all supplied flags.
- An unrecognized mode prints the supported modes (`audit`, `plan`, `apply`, `sync`, `demo`) and stops on Claude; Codex asks through its native User Questions flow.
- Exit codes are read per mode:
  - for `audit` and `demo`, `1` is a fail verdict;
  - for `apply`, drift or a filesystem failure;
  - for `sync`, a partial result or an incomplete journal.
- Exit `127` means no eligible CPython: relay the launcher's stderr and stop without retrying another interpreter.

`audit` contract:

- Defaults to `both`; supports `--runtime claude|codex|both`, JSON schema 2 (`codemap-py.integration.v2`), and `--since YYYY-MM-DD`.
- Reports `pass`, `warn`, or `fail`; exits `0`, `1`, or `2` for completed status/syntax semantics.
- Records stable findings such as `runtime_log_isolation_bypassed`, `runtime_identity_missing`, `runtime_logs_not_observed`, `managed_block_invalid`, `split_index_roots`, `index_stale_or_unknown`, and `index_degraded`.
- Remediation values are advisory (`plan_apply`, `plan_sync`, `source_maintenance`, `provider_release_required`, `scan_codebase`, `observe_next_session`, `none`) and are never executable artifacts.
- `--runtime claude` scopes to the four Claude consumers; `--runtime codex` scopes to `codex-rig`.
- `--approve` is valid only with `apply` or `sync`, a saved plan, and the exact SHA-256 printed for that plan.
- Active consumer guidance is checked separately from provider metadata. Missing, unreachable, or outdated guidance is reported as source maintenance or an approved `plan_sync` action; static references prove reachability only, not semantic loading or current-session activation.

Mutation boundaries:

- `plan` is non-mutating.
- `apply` refuses path escapes, symlinks, installed-cache roots, dirty overlap, foreign markers, and body hashes that were not generated by the engine.
- `apply` handles one target at a time and, when one fails, restores every target it wrote, the failing one included.
- `sync` uses either a deterministic local candidate or an immutable release identity and reports a journal for partial failure.
  - It refuses to run when an installed plugin changed after the plan was made: its version, and for Claude also its files. Codex reports no path to the installed copy, so there only the version counts.
  - Undoing a failed run reinstalls earlier versions but never uninstalls. A plugin installed for the first time stays, the run ends in `recovery-required`, and `not_reverted` lists it together with refreshed marketplaces.
- Both mutation modes leave Git commits and pushes to the maintainer.

```text
/codemap-py:integration audit --runtime both --json
/codemap-py:integration plan --consumers foundry,oss --out .reports/integrate/plan.json
/codemap-py:integration apply --plan .reports/integrate/plan.json --approve <printed-sha256>
/codemap-py:integration sync --source release --plan .reports/integrate/plan.json --approve <printed-sha256> --runtime codex
/codemap-py:integration demo --runtime both
```

See also:

- [Codemap-py — adaptive use](adaptive-use.md)
- [Codemap-py — build and query the index](scan-and-query.md)
- [Codemap-py — honest limits](limits.md)
- [Codemap-py — benchmark evidence](benchmarks.md)
- [Codemap-py — skills](skills.md)
- [Codemap-py — test impact, rename and telemetry](test-impact-and-rename.md)
- [Codemap-py — architecture and index locations](architecture.md)
- [Codemap-py — troubleshooting](troubleshooting.md)
- [Codemap-py — configuration and compatibility](configuration.md)
