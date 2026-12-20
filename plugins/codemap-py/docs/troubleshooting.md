# Codemap-py — troubleshooting

[← Codemap-py README](../README.md)

Common codemap-py problems and fixes. Most of these are quick to sort out: find your symptom in the table and follow the response.

| At a glance |  |
| -- | -- |
| Use when | A command fails or a state looks wrong |
| Covers | Launcher, index, completeness, cap, upgrade and integration symptoms |
| Related | [Codemap-py — build and query the index](scan-and-query.md) · [Codemap-py — honest limits](limits.md) |

## Troubleshooting

### Troubleshooting

| Symptom | Evidence-led response |
| -- | -- |
| `127` from a launcher | Check `CODEMAP_PYTHON`, PATH, and the supported CPython range before inspecting imports. |
| `index not found` or empty results | Confirm the selected root has Python files, check `CODEMAP_INDEX_DIR`, then run an explicit scan. |
| stale or `root_mismatch` | Re-scan the exact root and query from that root or pass the matching `--index`; do not report the graph as complete. |
| `query_complete=false` | Read `completeness_reason`, `degraded`, `untracked`, `collision`, and `not_covered`; investigate only the named gap. |
| capped result | Inspect `truncated` and `total_available`, then rerun with a supported larger `--limit` or `--limit 0`. |
| `upgrade required` | Rebuild the index with the current scanner; feature-gated graph data cannot be inferred from an older file. |
| degraded modules | Inspect the recorded path/reason; generated or syntax-invalid files remain outside reliable graph coverage. |
| `scan-query` not found | Use the skill, resolve the installed launcher path, or add the package `bin/` directory to PATH; Codex does not inject it automatically. |
| integration missing/outdated | Run `integration audit`, inspect observed evidence and the source-owned managed block, then create a fresh stage-specific plan rather than editing an installed cache. |
| dynamic hook/callback/override behavior | Treat static results as candidates; inspect implementation and named tests/oracles because AST edges cannot prove runtime behavior. |
| integration drift | Run `codemap-py integrate audit --json`, inspect observed findings, and create a fresh stage-specific plan before applying or syncing anything. |

See also:

- [Codemap-py — adaptive use](adaptive-use.md)
- [Codemap-py — build and query the index](scan-and-query.md)
- [Codemap-py — honest limits](limits.md)
- [Codemap-py — benchmark evidence](benchmarks.md)
- [Codemap-py — skills](skills.md)
- [Codemap-py — integration with other plugins](integration.md)
- [Codemap-py — test impact, rename and telemetry](test-impact-and-rename.md)
- [Codemap-py — architecture and index locations](architecture.md)
- [Codemap-py — configuration and compatibility](configuration.md)
