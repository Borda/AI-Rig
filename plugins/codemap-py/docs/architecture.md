# Codemap-py — architecture and index locations

[📖 Codemap-py README](../README.md)

Scanner, query and index architecture, plus where the index lives, non-Git roots and currency. Read it when you want to know what happens between `codemap-py index` and an answer.

## Architecture

| At a glance | Detail |
| -- | -- |
| Scanner | Dependency-free Python that writes an atomic versioned JSON index. |
| Query | Loads the same JSON under a read lease and returns a result plus an `index` coverage block. |
| Nature | A cache, not a daemon or runtime tracer. |

### Scanner, query, and index architecture

**Plugin architecture** — animated diagram of the scanner, the index cache, the query surface and the skill adapters.

![codemap-py architecture: scanner, index cache, query surface and skill adapters (animated)](../assets/images/codemap-architecture.svg)

Scanner:

- The scanner is dependency-free Python. It:
  - walks the selected root,
  - parses `.py` and `.pyi` files with the standard-library AST,
  - resolves imports and selected call edges,
  - computes module/function graph counts,
  - captures supported documentation references,
  - and writes an atomic versioned JSON index.
- Parse or encoding failures are retained as degraded module records instead of being silently dropped.
- Incremental refreshes track changed documentation for freshness and documentation references, but only `.py` and `.pyi` entries become module records, so documentation changes do not contaminate module degradation counts.

Query engine:

- The query engine loads the same JSON under a read lease, performs bounded freshness checks or self-heal, and dispatches one subcommand.
- It returns a primary result plus an `index` coverage block.
- The block holds method, confidence, query completeness, truncation, totals, degraded count, stale/root-mismatch state, `not_covered`.

> [!NOTE]
>
> The index is a cache, not a daemon or runtime tracer; no static result proves dynamic dispatch, external consumers, inheritance, test pass status, or behavior.

Index format:

- New indexes store `scan_root: "."` plus a `scan_root_key` digest to preserve root-mismatch and cache-collision checks; subprocess and mock source files use POSIX project-relative paths.
- Legacy absolute-root indexes remain readable and migrate on incremental rebuild.
- The default index contains:
  - modules, relative paths, symbols and line ranges;
  - direct imports, calls and resolution tags;
  - test/entity classification, source-root metadata, exclusions, collisions and scan version;
  - Git blob or non-Git content hashes.
- The JSON format is version-gated: call-graph, fixture, subprocess, documentation, dead-code, and coverage queries refuse unsupported index versions with an upgrade/rebuild instruction.

### Index locations, non-Git roots, and currency

| Setting | Effect |
| -- | -- |
| default | The index is `.cache/codemap/<project>.json`, where `<project>` is the selected root basename. |
| `CODEMAP_INDEX_DIR` | Changes the base to `<override>/<project>.json`; use separate override directories when two projects share a basename. |
| `CODEMAP_COORDINATION_DIR` | Moves only the `.index-rw` read/write gate to the named directory and leaves the index where it resolved. |
| `--root PATH` | Selects that source root's canonical index and resolves its paths. |
| `--index PATH` | Explicitly selects another admitted query file, retaining provenance and mutation boundaries. |
| `SCAN_NO_AUTOBUILD=1` | Disables implicit query refresh and makes a missing index a structured manual-build error. |

- `CODEMAP_COORDINATION_DIR`: set it when the index directory cannot take writes — a read-only or shared mount, or a sandbox that grants write access to the gate alone.
  - It names that directory itself, so give each index its own: two sharing one directory share a registry mutex and serialise against each other.
- With an explicit root, the guard admits only that exact default or `CODEMAP_INDEX_DIR`-override emitted path outside the caller project; arbitrary sibling files remain rejected.

#### Freshness and non-Git roots

- Git repositories hash actual discovered working-tree bytes using compatible Git blob digests and retain the repository revision.
- Non-Git projects use content hashes, so incremental scans and stale detection still work without `git`.
- If the original root loses `.git`, freshness checks still compare the recorded file digests, including before the first commit.
  - Without a Git revision, the prompt reads the digest map in chunks so mixed formats beyond the header are checked in one source pass.
- A copy at another path has a different project identity even with identical bytes.
  - A frozen query can report `stale=false` alongside `root_mismatch=true` and `query_complete=false`.
  - Run `codemap-py index --root PATH` at the destination before relying on its results.
- Multiple configured `src_roots` are ordered and recorded.
- Prompt freshness runs its indexed dirty-path check from the Git root, so a nested session detects root-level `.py`, `.pyi`, `.rst`, and nested documentation Markdown changes before starting its bounded refresh.

#### Currency gates

- The integration and consumer currency gates prepare missing and stale indexes automatically by default.
- `LAZY_CODEMAP` preserves explicit confirm-first behavior; `SCAN_NO_AUTOBUILD=1` preserves frozen evidence.
- A failed preparation never becomes a fresh/available claim.
- There is no post-commit hook requirement. Explicit scan remains available for CI and benchmarks where build cost should be controlled.

```text
! BREAKING — Gate B (stale index) no longer asks before rebuilding. A consumer that reaches a stale index now runs `codemap-py index` in the foreground unprompted; a repo where a full rebuild takes minutes feels that pause where it used to get a question.
Fix: set `LAZY_CODEMAP` (any non-empty value) in the environment to restore the confirm-first prompt. Consumers reading the contract live pick the new default up as soon as this version is installed.
```

```bash
CODEMAP_INDEX_DIR=<absolute-cache-dir> codemap-py index --root <project-root>
SCAN_NO_AUTOBUILD=1 codemap-py query --index <matching-index> rdeps mypackage.auth
```

See also:

- [Codemap-py — adaptive use](adaptive-use.md)
- [Codemap-py — build and query the index](scan-and-query.md)
- [Codemap-py — honest limits](limits.md)
- [Codemap-py — benchmark evidence](benchmarks.md)
- [Codemap-py — skills](skills.md)
- [Codemap-py — integration with other plugins](integration.md)
- [Codemap-py — test impact, rename and telemetry](test-impact-and-rename.md)
- [Codemap-py — troubleshooting](troubleshooting.md)
- [Codemap-py — configuration and compatibility](configuration.md)
