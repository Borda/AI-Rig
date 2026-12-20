# Codemap-py — adaptive use

[← Codemap-py README](../README.md)

How agents and skills adapt their use of the structural index to what a project provides. The route table below is a good starting set; keep the routes you reach for and adjust the rest.

<a id="-adaptive-use"></a>

## 🔗 Adaptive use

| At a glance | Detail |
| -- | -- |
| Use when | A structural question is unresolved. |
| Skip when | The exact file and symbol are known and no structural fact remains. |
| Principle | Use the smallest route that answers the unresolved question. |

Use the smallest route that answers the unresolved question:

| Question | Route |
| -- | -- |
| Exact file and symbol are known; no structural fact remains | Skip codemap-py and edit or inspect directly |
| Which modules import a module? | `rdeps <module>` |
| Which modules does it import? | `deps <module>` |
| Which production functions directly call a function? | `fn-rdeps <module::symbol> --exclude-tests` |
| Which functions transitively depend on it? | `fn-blast <module::symbol>` |
| Which modules have the highest reverse-dependency count? | `central --top N --exclude-tests` |
| What source slice and imports define a symbol? | `symbol <name> --with-imports` |
| Which tests are structurally affected? | `/codemap-py:test-impact` or `$codemap-py:test-impact` |
| Is the integration wiring and runtime evidence healthy? | `/codemap-py:integration audit` or `$codemap-py:integration` |

### Rules of use

- For an explicit request for structural context, query even when an edit looks small.
- A lifecycle boundary such as a callback, hook, cancellation path, cleanup path, or state transfer also needs source and the named test or oracle.
  - A complete structural result does not prove runtime behavior.
- Resolve the installed launcher once and retain its literal for the workflow.
- `rdeps` and `deps` answer opposite directions. Query names and paths are relative to the project being queried, not the installed plugin.

### Concurrency and bounds

- Independent standalone read-only queries may run concurrently only against a prepared stable index with self-heal disabled (`SCAN_NO_AUTOBUILD=1`).
- Dependent queries wait, and refresh/self-heal/index writes are serial.
- There is no arbitrary total-query cap for facts required to finish; only targeted correction retries are bounded.
- Recurring correction failures stop with an explicit gap.
- A complete untruncated result settles its own fact, not sibling dimensions, and an independent AST/oracle read remains valid.

### Index selection

- Explicit `--root <root>` selects that root's canonical index.
- After a custom-index scan, retain the emitted index path and query with `--index <emitted-index-path> --root <same-root>` so index selection and path resolution refer to the same source.

### Overrides

`fn-rdeps` reports incoming call edges; it does not discover inheritance or same-name override relationships.

> [!TIP]
>
> Use `find-symbol '<ClassSuffix>\.<method>$' --exclude-tests --limit 0` to gather same-name override candidates, then verify ancestry and package boundaries in source.

See also:

- [Codemap-py — build and query the index](scan-and-query.md)
- [Codemap-py — honest limits](limits.md)
- [Codemap-py — benchmark evidence](benchmarks.md)
- [Codemap-py — skills](skills.md)
- [Codemap-py — integration with other plugins](integration.md)
- [Codemap-py — test impact, rename and telemetry](test-impact-and-rename.md)
- [Codemap-py — architecture and index locations](architecture.md)
- [Codemap-py — troubleshooting](troubleshooting.md)
- [Codemap-py — configuration and compatibility](configuration.md)
