"""codemap_py.graph — cross-module graph construction, coverage, and scan orchestration.

Combines the flat per-file module entries produced by :mod:`codemap_py.scanner` into the full codemap index: metrics for
reverse dependencies and call graphs, import classification, fixture dependency graphs, coverage annotation, doc-xref
reverse indexes, subprocess call reverse indexes, name-collision dedup across source roots, and the top-level
``scan()``/``incremental_scan()`` pipeline that ``scan-index`` runs (full or incremental) before writing the index JSON
atomically.

``bin/scan-index`` is a thin launcher that calls :func:`main` below over the same argv contract and exit codes.

consumers: bin/scan-index (thin launcher calling main()), codemap_py.cli (via subprocess)
"""

from __future__ import annotations

import argparse
import ast
import errno
import json
import multiprocessing
import os
import signal
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from codemap_py import _deadline, index_paths, rwgate
from codemap_py.call_inference import infer_call_edges
from codemap_py.scanner import (
    _GLOB_META_RE,
    _STDLIB_MODULES,
    _TEST_PATH_RE,
    Exclusions,
    _collect_module_aliases,
    _effective_src_root,
    _is_package_dir,
    _iter_doc_files,
    _iter_python_files,
    _load_exclusions,
    _parse_file,
    _parse_file_star,
    detect_src_root,
    extract_fixture_uses,
    extract_fixtures,
    extract_subprocess_calls,
    find_root,
    get_file_hashes,
    get_git_sha,
    load_src_roots,
    scan_config_refs,
    scan_entry_point_refs,
    scan_mkdocs_xrefs,
    scan_rst_xrefs,
)
from codemap_py.scanner.discovery import fingerprint_file_hashes
from codemap_py.schema import SCAN_VERSION
from codemap_py.telemetry import CliInvocation

#: Number of attempts for an atomic file replace on Windows (defined here; the retry loop lives in rwgate).
_WINDOWS_REPLACE_RETRIES = 8
#: Base back-off in seconds between Windows replace attempts (defined here; the retry loop lives in rwgate).
_WINDOWS_REPLACE_DELAY_SECONDS = 0.025
#: Accepted labels for what triggered an index refresh; any other value is recorded as direct_cli.
_REFRESH_TRIGGERS = {
    "missing_index_explicit",
    "claude_prompt_background",
    "codex_prompt_background",
    "query_self_heal",
    "explicit_scan",
    "direct_cli",
}


def _conftest_depth(path: str) -> int:
    """Return the directory depth of a conftest path; deeper conftests shadow shallower ones.

    A bare ``conftest.py`` at the project root has depth 0; ``tests/conftest.py``
    has depth 1, and so on. Used to sort the conftest list so deeper conftests
    are processed last and win on collision via dict-update semantics.

    Examples:
        >>> _conftest_depth("conftest.py")
        0
        >>> _conftest_depth("tests/conftest.py")
        1
        >>> _conftest_depth("tests/unit/conftest.py")
        2
    """
    parts = Path(path).parts
    return max(len(parts) - 1, 0)


def _collect_conftest_fixture_exports(modules: list[dict]) -> dict[str, dict]:
    """Aggregate every conftest's fixture exports into a single ``name -> info`` map.

    Processes conftest modules sorted by directory depth ascending so deeper
    conftests overwrite shallower ones on name collision — matching pytest's
    "closer conftest wins" scoping rule approximately.

    Args:
        modules: list of module entry dicts (must have ``fixture_exports``
            already attached to conftest entries by the earlier scan pass).

    Returns:
        Mapping ``fixture_name -> {"scope": str, "defined_in": str}``.
    """
    conftests = [m for m in modules if Path(m.get("path", "")).name == "conftest.py"]
    conftests.sort(key=lambda m: _conftest_depth(m.get("path", "")))
    aggregated: dict[str, dict] = {}
    for m in conftests:
        for fix in m.get("fixture_exports", []) or []:
            aggregated[fix["name"]] = {
                "scope": fix.get("scope", "function"),
                "defined_in": m.get("name", ""),
            }
    return aggregated


def _build_fixture_rdep_count(modules: list[dict]) -> dict[str, int]:
    """Count how many distinct test modules use each fixture (reverse index).

    Args:
        modules: module entry list with ``fixture_uses`` already attached.

    Returns:
        Mapping ``fixture_name -> count of test modules referencing it``.
    """
    counts: dict[str, int] = {}
    for m in modules:
        for fix in m.get("fixture_uses", []) or []:
            name = fix.get("name")
            if not name:
                continue
            counts[name] = counts.get(name, 0) + 1
    return counts


# ── v5.4 coverage.py integration ───────────────────────────────────────────────

# Minimum coverage library version required for the CoverageData public API used
# below (read(), measured_files(), lines(), contexts_by_lineno()). 7.4 was the
# first release to stabilise the SQLite schema and the contexts_by_lineno API
# shape we depend on; lower versions raise/return unexpected types.
#: Minimum (major, minor) version of the coverage library whose CoverageData API this module reads.
_COVERAGE_MIN_LIB_VERSION: tuple[int, int] = (7, 4)


def _parse_coverage_version(version: str) -> tuple[int, int] | None:
    """Parse the first two components of a dotted version string into ``(major, minor)``.

    Returns ``None`` when the first two components are not integers — keeps the
    caller's error path simple (any unparsable version is treated as too old).

    Examples:
        >>> _parse_coverage_version("7.4.1")
        (7, 4)
        >>> _parse_coverage_version("7.10")
        (7, 10)
        >>> _parse_coverage_version("garbage") is None
        True
    """
    parts = version.split(".")
    if len(parts) < 2:
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def _read_coverage_data(coverage_path: Path) -> dict[str, dict] | None:
    """Read a ``.coverage`` SQLite file and return per-file coverage information.

    Returns ``None`` (with a stderr warning) when any of the following holds:

      * ``coverage`` is not importable;
      * the installed library is older than :data:`_COVERAGE_MIN_LIB_VERSION`;
      * ``coverage_path`` does not exist on disk;
      * the file is corrupted or unreadable by ``CoverageData.read()``.

    On success, each measured source file is mapped to a dict with two keys:

      * ``lines`` — frozenset of measured line numbers (line-coverage mode);
      * ``contexts`` — ``{lineno: [context_str, ...]}`` mapping (empty when
        ``--cov-context`` was not enabled at collection time).

    Args:
        coverage_path: filesystem path to the coverage SQLite database.

    Returns:
        Mapping ``absolute_file_path -> {"lines": frozenset[int], "contexts": dict}``,
        or ``None`` on any failure mode listed above.
    """
    try:
        import coverage as _coverage  # local import — optional dependency
    except ImportError:
        print("⚠ coverage not installed — skipping coverage integration", file=sys.stderr)
        return None

    version = getattr(_coverage, "__version__", "0.0")
    parsed = _parse_coverage_version(version)
    if parsed is None or parsed < _COVERAGE_MIN_LIB_VERSION:
        min_str = ".".join(str(p) for p in _COVERAGE_MIN_LIB_VERSION)
        print(f"⚠ coverage {min_str}+ required, found {version} — skipping", file=sys.stderr)
        return None

    if not coverage_path.exists():
        print(f"⚠ .coverage file not found at {coverage_path} — skipping", file=sys.stderr)
        return None

    try:
        data = _coverage.CoverageData(basename=str(coverage_path))
        data.read()
    except Exception as exc:
        print(f"⚠ failed to read coverage data at {coverage_path}: {exc} — skipping", file=sys.stderr)
        return None

    result: dict[str, dict] = {}
    for measured_file in data.measured_files():
        lines = data.lines(measured_file)
        if lines is None:
            # File was tracked but no line data (arc-only mode without ``--branch`` line coverage).
            measured_lines: frozenset[int] = frozenset()
        else:
            measured_lines = frozenset(lines)
        try:
            contexts = data.contexts_by_lineno(measured_file)
        except Exception:
            # contexts_by_lineno may raise for arc-only files; treat as no contexts.
            contexts = {}
        result[measured_file] = {
            "lines": measured_lines,
            "contexts": {int(ln): list(ctxs) for ln, ctxs in contexts.items()},
        }
    return result


def _match_coverage_file(module_path: Path, coverage_data: dict[str, dict]) -> dict | None:
    """Resolve a module's filesystem path against the coverage-data keys.

    Coverage records measured files via the path seen at collection time — that
    may be absolute, may differ from the index's relative form, and may use a
    different case-fold on the filesystem. Match in two passes:

      1. Exact absolute match (``module_path`` resolved + cast to string).
      2. Suffix match — coverage key ends with the module's relative path.

    Args:
        module_path: absolute filesystem path of the module being indexed.
        coverage_data: result of :func:`_read_coverage_data` (file → info).

    Returns:
        The matched ``{"lines", "contexts"}`` dict, or ``None`` when no entry
        matches.
    """
    try:
        resolved_abs = str(module_path.resolve())
    except OSError:
        resolved_abs = str(module_path)
    if resolved_abs in coverage_data:
        return coverage_data[resolved_abs]
    str_path = str(module_path)
    if str_path in coverage_data:
        return coverage_data[str_path]
    # Suffix match — coverage paths may carry an alternate prefix (e.g. /private + /var symlinks).
    rel_suffix = module_path.as_posix()
    for key, info in coverage_data.items():
        if key.endswith(rel_suffix) or Path(key).as_posix().endswith(rel_suffix):
            return info
    return None


def _compute_symbol_coverage(
    start_line: int,
    end_line: int,
    measured_lines: frozenset[int],
    contexts: dict[int, list[str]],
) -> tuple[float, list[str] | None]:
    """Compute ``(coverage_pct, covered_by)`` for one symbol's line range.

    ``coverage_pct`` is the fraction of the inclusive ``[start_line, end_line]``
    range that appears in *measured_lines*, rounded to 4 decimal places. The
    denominator is clamped to ``max(1, end_line - start_line + 1)`` so 1-line
    symbols still yield a valid ratio.

    ``covered_by`` is the sorted, deduplicated list of context strings attached
    to any line in the range. It is ``None`` when contexts are empty for the
    entire range (the project was indexed without ``--cov-context``) — callers
    treat ``None`` as "context data not available" rather than "no tests cover
    this".

    Args:
        start_line: 1-based inclusive start line of the symbol.
        end_line: 1-based inclusive end line of the symbol.
        measured_lines: frozenset of line numbers reported by coverage.
        contexts: ``{lineno: [ctx, ...]}`` mapping from the coverage file.

    Examples:
        >>> _compute_symbol_coverage(1, 4, frozenset([1, 2, 3, 4]), {})
        (1.0, None)
        >>> _compute_symbol_coverage(1, 4, frozenset([1, 2]), {})
        (0.5, None)
        >>> _compute_symbol_coverage(1, 1, frozenset(), {})
        (0.0, None)
        >>> pct, ctx = _compute_symbol_coverage(1, 2, frozenset([1, 2]), {1: ["test_a"], 2: ["test_b", "test_a"]})
        >>> (pct, ctx)
        (1.0, ['test_a', 'test_b'])
    """
    total = max(1, end_line - start_line + 1)
    in_range = {ln for ln in measured_lines if start_line <= ln <= end_line}
    pct = round(len(in_range) / total, 4)
    ctx_set: set[str] = set()
    for ln in in_range:
        for ctx in contexts.get(ln, []):
            # Coverage records the empty string for the "no-context" sentinel when ``--cov-context``
            # is enabled but a line is hit outside any pytest test; drop these to avoid noise.
            if ctx:
                ctx_set.add(ctx)
    covered_by = sorted(ctx_set) if ctx_set else None
    return pct, covered_by


def _attach_coverage(modules: list[dict], root: Path, coverage_data: dict[str, dict]) -> None:
    """Annotate every ``status == "ok"`` symbol with ``coverage_pct`` and ``covered_by`` in-place.

    Symbols in modules whose file path is not present in *coverage_data* are
    left untouched — callers distinguish "no field" (coverage not measured
    for this module) from ``coverage_pct == 0.0`` (measured, no lines hit).

    Args:
        modules: module entry list (mutated in-place).
        root: project root used to resolve relative module paths.
        coverage_data: result of :func:`_read_coverage_data`.
    """
    for m in modules:
        if m.get("status") != "ok":
            continue
        rel_path = m.get("path", "")
        if not rel_path:
            continue
        module_path = root / rel_path
        info = _match_coverage_file(module_path, coverage_data)
        if info is None:
            continue
        measured_lines: frozenset[int] = info["lines"]
        contexts: dict[int, list[str]] = info["contexts"]
        for sym in m.get("symbols", []):
            start = sym.get("start_line")
            end = sym.get("end_line")
            if not isinstance(start, int) or not isinstance(end, int):
                continue
            pct, covered_by = _compute_symbol_coverage(start, end, measured_lines, contexts)
            sym["coverage_pct"] = pct
            sym["covered_by"] = covered_by


def _maybe_stamp_coverage_mtime(file_shas: dict[str, str], coverage_path: Path | None) -> None:
    """Add a synthetic ``__coverage_mtime__`` entry to *file_shas* keyed by the coverage file's mtime.

    The stamp records that annotations may need clearing when the next scan omits a coverage input.
    Replacements can retain the same timestamp, so a supplied database is always read again.

    No-op when *coverage_path* is None or the file is unreadable.

    Args:
        file_shas: in-progress hash dictionary (mutated in-place).
        coverage_path: optional ``.coverage`` file whose mtime to stamp.
    """
    if coverage_path is None:
        return
    try:
        mtime_ns = coverage_path.stat().st_mtime_ns
    except OSError:
        return
    file_shas["__coverage_mtime__"] = str(mtime_ns)


def _build_indexed_files(modules: list[dict]) -> dict[str, str]:
    """Build the ``rel-path -> module name`` lookup used to resolve subprocess script args.

    Args:
        modules: module entry list (only ``status == "ok"`` entries are mapped).
    """
    return {m["path"]: m["name"] for m in modules if m.get("status") == "ok" and m.get("path")}


@dataclass(frozen=True)
class _PhaseReuse:
    """Inputs that decide which carried per-file results an incremental scan may keep.

    Attributes:
        indexed_files: ``rel-path -> module name`` map the carried ``subprocess_calls`` were resolved against, or
            ``None`` when that resolution cannot be trusted (project root moved).
        conftest_exports: conftest fixture aggregate the carried ``fixture_uses`` were resolved against.
    """

    indexed_files: dict[str, str] | None
    conftest_exports: dict[str, dict]


def _parse_source(filepath: Path) -> ast.Module | None:
    """Parse *filepath* into an AST, or return ``None`` when it cannot be read or parsed."""
    try:
        source = filepath.read_text(encoding="utf-8", errors="replace")
        return ast.parse(source, filename=str(filepath))
    except (OSError, SyntaxError):
        return None


@dataclass(frozen=True)
class _PhaseKeeps:
    """Which carried per-file results one scan may keep, per result kind."""

    calls: bool
    exports: bool
    uses: bool


def _is_conftest(module: dict) -> bool:
    """Return whether *module* is a ``conftest.py`` entry."""
    return Path(module.get("path", "")).name == "conftest.py"


def _attach_conftest_exports(modules: list[dict], root: Path, keep_exports: bool) -> dict[str, ast.Module | None]:
    """Attach ``fixture_exports`` to every conftest and return the ASTs parsed for them, keyed by path.

    Conftests go first because their exports form the aggregate every test module resolves fixture uses against;
    the returned trees let the per-module pass reuse them instead of parsing a conftest twice.

    Args:
        modules: module entry list (mutated in-place).
        root: project root used to resolve relative file paths.
        keep_exports: keep a carried ``fixture_exports`` value instead of re-extracting it.
    """
    trees: dict[str, ast.Module | None] = {}
    for m in modules:
        if m.get("status") != "ok" or not _is_conftest(m) or (keep_exports and "fixture_exports" in m):
            continue
        path = m.get("path", "")
        trees[path] = _parse_source(root / path)
        tree = trees[path]
        m["fixture_exports"] = [] if tree is None else extract_fixtures(tree, root / path)
    return trees


def _attach_module_phases(
    m: dict,
    root: Path,
    indexed_files: dict[str, str],
    trees: dict[str, ast.Module | None],
    conftest_exports: dict[str, dict],
    keeps: _PhaseKeeps,
) -> None:
    """Attach whichever of the three per-file results *m* still needs, from a single parse.

    Args:
        m: ``status == "ok"`` module entry (mutated in-place).
        root: project root used to resolve file and script paths.
        indexed_files: ``rel-path -> module name`` map for subprocess script resolution.
        trees: ASTs already parsed for conftests, consumed here when present.
        conftest_exports: aggregated conftest fixture exports for resolving fixture uses.
        keeps: which carried results may be kept.
    """
    path = m.get("path", "")
    is_test = bool(m.get("is_test"))
    if not path:
        m["fixture_exports"] = []
        if is_test:
            m["fixture_uses"] = []
        return
    need_calls = not (keeps.calls and "subprocess_calls" in m)
    need_exports = not _is_conftest(m) and not (keeps.exports and "fixture_exports" in m)
    need_uses = is_test and not (keeps.uses and "fixture_uses" in m)
    if not (need_calls or need_exports or need_uses):
        return
    filepath = root / path
    tree = trees.pop(path) if path in trees else _parse_source(filepath)
    if need_calls:
        m["subprocess_calls"] = [] if tree is None else extract_subprocess_calls(tree, filepath, root, indexed_files)
    if need_exports:
        m["fixture_exports"] = [] if tree is None else extract_fixtures(tree, filepath)
    if need_uses:
        defined_local = {f["name"]: f for f in m.get("fixture_exports", []) or []}
        m["fixture_uses"] = [] if tree is None else extract_fixture_uses(tree, defined_local, conftest_exports)


def _attach_per_file_phases(modules: list[dict], root: Path, reuse: _PhaseReuse | None = None) -> None:
    """Attach ``subprocess_calls``, ``fixture_exports`` and ``fixture_uses``, parsing each source file at most once.

    Subprocess edges and fixture extraction need the complete module list only for their cross-file lookups: script
    paths resolve against the indexed-files map, and fixture uses resolve against the aggregated conftest exports.
    Conftests are therefore handled first so the aggregate is complete before any test module needs it, and every
    other module is then parsed once for all three results.

    With *reuse*, a module entry that already carries a key is an unchanged file (a re-parsed file is a fresh entry
    without it), so its stored value is kept whenever the lookup it depends on is unchanged:
    ``fixture_exports`` depends on the file alone; ``subprocess_calls`` on the indexed-files map;
    ``fixture_uses`` on the conftest aggregate.

    Args:
        modules: module entry list (mutated in-place).
        root: project root used to resolve relative file paths and script paths.
        reuse: carried-result context of an incremental scan; ``None`` recomputes everything.
    """
    indexed_files = _build_indexed_files(modules)
    keep_exports = reuse is not None
    trees = _attach_conftest_exports(modules, root, keep_exports)
    conftest_exports = _collect_conftest_fixture_exports(modules)
    keeps = _PhaseKeeps(
        calls=reuse is not None and reuse.indexed_files == indexed_files,
        exports=keep_exports,
        uses=reuse is not None and reuse.conftest_exports == conftest_exports,
    )
    for m in modules:
        if m.get("status") == "ok":
            _attach_module_phases(m, root, indexed_files, trees, conftest_exports, keeps)


def _build_subprocess_rdep_count(modules: list[dict]) -> dict[str, int]:
    """Build the reverse index ``target_module -> caller_count`` from subprocess_calls entries.

    Args:
        modules: module entry list with ``subprocess_calls`` already attached.
    """
    counts: dict[str, int] = {}
    for m in modules:
        for call in m.get("subprocess_calls", []) or []:
            target = call.get("target_module")
            if target:
                counts[target] = counts.get(target, 0) + 1
    return counts


def _apply_config_refs(root: Path, modules: list[dict]) -> None:
    """Attach config_refs and pyproject entry_point_refs to matching module entries in-place.

    Both keys are cleared first and set only when non-empty: an incremental scan carries the previous module dicts,
    so a reference removed from the config must not survive on an unchanged module.

    Args:
        root: project root used for config file discovery.
        modules: module entry list (mutated in-place).
    """
    module_names = {m["name"] for m in modules if m.get("status") == "ok"}
    refs = scan_config_refs(root, module_names)
    entry_refs = scan_entry_point_refs(root, module_names)
    for m in modules:
        name = m.get("name", "")
        m.pop("config_refs", None)
        m.pop("entry_point_refs", None)
        if name in refs:
            m["config_refs"] = refs[name]
        if name in entry_refs:
            m["entry_point_refs"] = entry_refs[name]


def _build_internal_prefix_set(indexed_names: set[str]) -> set[str]:
    """Return every dotted prefix of every indexed module name (plus sans-``src.`` variants).

    Used by ``classify_imports`` to decide whether an import string targets an
    internal project module. ``src``-layout packages indexed under ``src.pkg.x``
    must also match a bare ``import pkg`` — so for any name starting with
    ``src.``, also add the name with the ``src.`` prefix stripped.

    Args:
        indexed_names: set of dotted module names discovered during the scan.

    Examples:
        >>> sorted(_build_internal_prefix_set({"pkg.a", "src.lib.b"}))
        ['lib', 'lib.b', 'pkg', 'pkg.a', 'src', 'src.lib', 'src.lib.b']
    """
    prefixes: set[str] = set()
    for name in indexed_names:
        if not name:
            continue
        parts = name.split(".")
        for i in range(1, len(parts) + 1):
            prefixes.add(".".join(parts[:i]))
        if parts[0] == "src" and len(parts) > 1:
            sans_parts = parts[1:]
            for i in range(1, len(sans_parts) + 1):
                prefixes.add(".".join(sans_parts[:i]))
    return prefixes


def classify_imports(imports: list[str], internal_prefixes: set[str]) -> dict[str, list[str]]:
    """Classify each import string as stdlib, third-party, or internal.

    Classification rules (checked in order):

    1. **Relative** (starts with ``.``) → internal (same package).
    2. **stdlib** — top-level dotted component is in :data:`sys.stdlib_module_names`.
    3. **internal** — any dotted prefix of the import path appears in
       *internal_prefixes* (computed via :func:`_build_internal_prefix_set`).
    4. **third-party** — everything else.

    The original import strings are preserved verbatim in each group; no
    normalisation is applied.

    Args:
        imports: raw import strings as recorded by :func:`extract_imports`.
        internal_prefixes: prefix set returned by :func:`_build_internal_prefix_set`.

    Examples:
        >>> classify_imports(
        ...     ["os", "os.path", "numpy", "mypkg.core", ".local"],
        ...     {"mypkg", "mypkg.core"},
        ... )
        {'stdlib': ['os', 'os.path'], 'third_party': ['numpy'], 'internal': ['mypkg.core', '.local']}
        >>> classify_imports(["__future__"], set())
        {'stdlib': ['__future__'], 'third_party': [], 'internal': []}
    """
    stdlib: list[str] = []
    third_party: list[str] = []
    internal: list[str] = []
    for imp in imports:
        if imp.startswith("."):
            internal.append(imp)
            continue
        top = imp.split(".", 1)[0]
        if top in _STDLIB_MODULES:
            stdlib.append(imp)
            continue
        parts = imp.split(".")
        matched_internal = False
        for i in range(1, len(parts) + 1):
            if ".".join(parts[:i]) in internal_prefixes:
                matched_internal = True
                break
        if matched_internal:
            internal.append(imp)
        else:
            third_party.append(imp)
    return {"stdlib": stdlib, "third_party": third_party, "internal": internal}


def _canonicalize_symbol_aliases(modules: list[dict]) -> dict[str, str]:
    """Canonicalize statically proven symbol aliases for reverse-call queries.

    The scanner preserves direct top-level import provenance per module. This
    cross-module pass is intentionally strict: a terminal target must be either a
    known project symbol or an external module, and alias cycles or imports of an
    indexed module as though it were a symbol are discarded. This prevents
    package re-export spelling from splitting a reverse-call graph without using
    fuzzy suffix matching.

    Args:
        modules: parsed module entries carrying direct alias provenance.

    Returns:
        Persistable ``alias_qname -> canonical_qname`` mappings.
    """
    indexed_modules = {m["name"] for m in modules if m.get("status") == "ok"}
    symbols = {
        f"{module['name']}::{symbol['qualified_name']}"
        for module in modules
        if module.get("status") == "ok"
        for symbol in module.get("symbols", [])
    }
    direct: dict[str, str] = {}
    for module in modules:
        if module.get("status") != "ok":
            continue
        for local_name, target in (module.get("symbol_aliases") or {}).items():
            if isinstance(local_name, str) and isinstance(target, str) and "::" in target:
                direct[f"{module['name']}::{local_name}"] = target

    resolved: dict[str, str] = {}
    invalid: set[str] = set()

    def _resolve(alias: str, trail: set[str]) -> str | None:
        if alias in resolved:
            return resolved[alias]
        if alias in invalid or alias in trail:
            invalid.update(trail)
            return None
        target = direct.get(alias)
        if target is None:
            return alias
        terminal = _resolve(target, {*trail, alias}) if target in direct else target
        if terminal is None:
            invalid.add(alias)
            return None
        target_module, separator, _symbol = terminal.partition("::")
        if not separator or (terminal not in symbols and target_module in indexed_modules):
            invalid.add(alias)
            return None
        resolved[alias] = terminal
        return terminal

    for alias in sorted(direct):
        _resolve(alias, set())

    return dict(sorted(resolved.items()))


def _aliases_with_inferred_calls(modules: list[dict]) -> dict[str, str]:
    """Canonicalize symbol aliases, then add the inferred method-call edges that resolve through them.

    Args:
        modules: parsed module entries; their symbols gain ``inferred`` call edges in place.

    Returns:
        The canonical ``alias_qname -> qname`` map of :func:`_canonicalize_symbol_aliases`.
    """
    symbol_aliases = _canonicalize_symbol_aliases(modules)
    infer_call_edges(modules, symbol_aliases)
    return symbol_aliases


def _resolve_import_submodule_edges(modules: list[dict]) -> None:
    """Add statically proven ``from package import submodule`` edges in-place.

    The parser keeps every ``package.name`` candidate because a ``from`` import may bind either a module or an
    attribute. Only candidates matching an indexed module become import edges; this retains parent-package imports
    without inventing reverse module edges for imported symbols.
    """
    indexed_names = {module["name"] for module in modules if module.get("status") == "ok"}
    for module in modules:
        candidates = module.get("from_import_submodules", [])
        direct = set(module.get("unresolved_direct_imports", module.get("direct_imports", [])))
        direct.update(candidate for candidate in candidates if candidate in indexed_names)
        module["direct_imports"] = sorted(direct)


def _resolve_import_edges(modules: list[dict], root: Path) -> None:
    """Complete every module's ``direct_imports`` with the edges that plain name matching cannot see, in-place.

    The three passes run in this order because each reads stored raw fields, never another pass's output, so a full and
    an incremental scan reach the same result.

    Args:
        modules: parsed module entries, mutated in place.
        root: project root, used to tell a script directory from a regular package directory.
    """
    _resolve_import_submodule_edges(modules)
    _resolve_script_dir_edges(modules, root)
    _resolve_root_qualified_edges(modules)


def _sibling_module_name(directory: str, dotted: str, name_by_path: dict[str, str]) -> str | None:
    """Return the indexed module that the dotted import names inside *directory*, or None.

    Args:
        directory: posix directory of the importing file, relative to the project root (empty for the root).
        dotted: absolute dotted import name as written in the statement.
        name_by_path: indexed module name keyed by its posix path.

    Examples:
        >>> _sibling_module_name("tools", "util", {"tools/util.py": "tools.util"})
        'tools.util'
        >>> _sibling_module_name("tools", "pkg.mod", {"tools/pkg/mod.py": "tools.pkg.mod"})
        'tools.pkg.mod'
        >>> _sibling_module_name("tools", "missing", {"tools/util.py": "tools.util"}) is None
        True
    """
    stem = "/".join(part for part in (directory, dotted.replace(".", "/")) if part)
    for candidate in (f"{stem}/__init__.py", f"{stem}/__init__.pyi", f"{stem}.py", f"{stem}.pyi"):
        if candidate in name_by_path:
            return name_by_path[candidate]
    return None


def _resolve_script_dir_edges(modules: list[dict], root: Path) -> None:
    """Add edges for bare imports that resolve against the importing file's own directory, in-place.

    A file in a directory without ``__init__.py`` runs with that directory first on ``sys.path``: as a script, or as a
    test collected by pytest's default import mode. ``import helpers`` there names the sibling ``helpers.py`` and
    ``from pkg.sub import x`` a sibling package, yet the dotted name carries no directory prefix, so name matching alone
    never links them. Each resolved target is added to ``direct_imports`` beside the raw name, as parent-package imports
    already are. Files inside a regular package are untouched, because their sibling imports are relative or absolute.

    Args:
        modules: parsed module entries; ``direct_imports`` of script-directory files is extended in place.
        root: project root, used to tell a regular package directory from a script directory.
    """
    name_by_path = {m["path"]: m["name"] for m in modules if m.get("status") == "ok"}
    package_dirs: dict[str, bool] = {}
    for module in modules:
        if module.get("status") != "ok":
            continue
        directory = module["path"].rpartition("/")[0]
        if directory not in package_dirs:
            package_dirs[directory] = _is_package_dir(root / directory)
        if package_dirs[directory]:
            continue
        found = {_sibling_module_name(directory, name, name_by_path) for name in _imported_names(module)}
        _add_import_edges(module, found)


def _imported_names(module: dict) -> set[str]:
    """Return every dotted name a module's import statements could bind to an indexed module."""
    names = set(module.get("unresolved_direct_imports", module.get("direct_imports", [])))
    names.update(module.get("from_import_submodules", []))
    return names


def _add_import_edges(module: dict, targets: set[str | None]) -> None:
    """Add *targets* to the module's ``direct_imports``, ignoring ``None`` and the module itself."""
    found = {target for target in targets if target is not None and target != module["name"]}
    if found:
        module["direct_imports"] = sorted({*module["direct_imports"], *found})


def _root_qualified_name(path: str) -> str:
    """Return the dotted name a module path has when the project root is on ``sys.path``.

    Examples:
        >>> _root_qualified_name("modules/models/uni_pc/uni_pc.py")
        'modules.models.uni_pc.uni_pc'
        >>> _root_qualified_name("modules/models/uni_pc/__init__.py")
        'modules.models.uni_pc'
    """
    parts = path.rsplit(".", 1)[0].split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _resolve_root_qualified_edges(modules: list[dict]) -> None:
    """Add edges for imports written with a module's project-root-qualified dotted path, in-place.

    A module is named from its detected source root, which can sit below the project root (for example the parent of
    the only regular package inside a tree of plain directories). Code that runs with the project root on ``sys.path``
    still imports it as ``modules.models.pkg.mod``, a name that never equals the module's own. Only modules whose own
    name differs from their root-qualified one are mapped, so an ordinary layout is untouched.

    Args:
        modules: parsed module entries; ``direct_imports`` is extended in place.
    """
    canonical_by_qualified = {
        _root_qualified_name(m["path"]): m["name"]
        for m in modules
        if m.get("status") == "ok" and _root_qualified_name(m["path"]) != m["name"]
    }
    if not canonical_by_qualified:
        return
    for module in modules:
        if module.get("status") == "ok":
            _add_import_edges(module, {canonical_by_qualified.get(name) for name in _imported_names(module)})


def _collect_symbol_alias_limitations(modules: list[dict]) -> list[dict[str, str]]:
    """Return sorted target-specific evidence for rejected alias paths.

    These records do not alter call edges. They preserve why a scanner deliberately omitted an otherwise recognizable
    alias so reverse-call queries can decline to claim completeness for that exact canonical target.
    """
    records: set[tuple[str, str, str]] = set()
    for module in modules:
        if module.get("status") != "ok":
            continue
        for record in module.get("symbol_alias_limitations", []):
            if not isinstance(record, dict):
                continue
            alias_qname = record.get("alias_qname")
            target_qname = record.get("target_qname")
            reason = record.get("reason")
            if all(isinstance(value, str) and "::" in value for value in (alias_qname, target_qname)) and isinstance(
                reason, str
            ):
                records.add((alias_qname, target_qname, reason))
    return [
        {"alias_qname": alias_qname, "target_qname": target_qname, "reason": reason}
        for alias_qname, target_qname, reason in sorted(records)
    ]


@dataclass(frozen=True)
class _ReferenceCounts:
    """Reverse-reference tallies collected in one pass over every module entry.

    Attributes:
        rdep_counts: Module name -> count of modules importing it.
        rcall_counts: Module name -> count of resolved inbound call edges.
        fn_test_caller: ``module::symbol`` -> count of calls from test modules.
        mock_per_symbol: ``module::symbol`` -> set of test files mocking it.
    """

    rdep_counts: dict[str, int]
    rcall_counts: dict[str, int]
    fn_test_caller: dict[str, int]
    mock_per_symbol: dict[str, set[str]]


def _collect_reference_counts(
    modules: list[dict],
    aliases: dict[str, str],
    canonical_symbols: dict[str, str],
) -> _ReferenceCounts:
    """Tally every reverse reference the metrics pass needs, without mutating *modules*.

    Args:
        modules: list of module entry dicts, read only.
        aliases: ``bare_name -> full_dotted_name`` map applied to import names.
        canonical_symbols: ``alias_qname -> canonical_qname`` map applied to call targets.

    Returns:
        The four tallies as a :class:`_ReferenceCounts`.
    """
    counts = _ReferenceCounts(rdep_counts={}, rcall_counts={}, fn_test_caller={}, mock_per_symbol={})
    for m in modules:
        for imp in m.get("direct_imports", []):
            resolved = aliases.get(imp, imp)
            counts.rdep_counts[resolved] = counts.rdep_counts.get(resolved, 0) + 1
        caller_is_test = bool(m.get("is_test"))
        for sym in m.get("symbols", []):
            for edge in sym.get("calls", []):
                if edge["resolution"] != "import":
                    continue
                target = canonical_symbols.get(edge["target"], edge["target"])
                target_module = target.split("::")[0]
                counts.rcall_counts[target_module] = counts.rcall_counts.get(target_module, 0) + 1
                if caller_is_test:
                    counts.fn_test_caller[target] = counts.fn_test_caller.get(target, 0) + 1
        # mock_patches: only present on test modules; map each unique (target, file) once.
        for entry in m.get("mock_patches", []) or []:
            target = entry.get("target")
            file_ = entry.get("file")
            if not target or not file_:
                continue
            counts.mock_per_symbol.setdefault(target, set()).add(file_)
    return counts


def _stamp_reference_counts(modules: list[dict], counts: _ReferenceCounts) -> None:
    """Write the collected tallies onto each ok module entry and its symbols, in place."""
    for m in modules:
        if m.get("status") != "ok":
            continue
        m["rdep_count"] = counts.rdep_counts.get(m["name"], 0)
        m["rcall_count"] = counts.rcall_counts.get(m["name"], 0)
        m["dep_count"] = len(m.get("direct_imports", []))
        # Per-module mock_rdep_count: total distinct test files mocking any symbol in this module.
        mod_files: set[str] = set()
        mod_prefix = f"{m['name']}::"
        for target, files in counts.mock_per_symbol.items():
            if target.startswith(mod_prefix):
                mod_files.update(files)
        m["mock_rdep_count"] = len(mod_files)
        # Per-symbol: stamp fn_rdep_test_count and mock_rdep_count on each symbol dict.
        for sym in m.get("symbols", []):
            full_qname = f"{m['name']}::{sym['qualified_name']}"
            sym["fn_rdep_test_count"] = counts.fn_test_caller.get(full_qname, 0)
            sym["mock_rdep_count"] = len(counts.mock_per_symbol.get(full_qname, set()))


def _stamp_import_groups(modules: list[dict], aliases: dict[str, str]) -> None:
    """Classify each ok module's direct imports into stdlib/third_party/internal, in place.

    Bare aliases from conftest.py ``sys.path`` shims count as internal prefixes (v5.1).
    """
    indexed_names = {m["name"] for m in modules if m.get("status") == "ok"}
    internal_prefixes = _build_internal_prefix_set(indexed_names) | set(aliases.keys())
    for m in modules:
        if m.get("status") != "ok":
            continue
        m["import_groups"] = classify_imports(m.get("direct_imports", []), internal_prefixes)


def _stamp_dynamic_rdeps(modules: list[dict]) -> None:
    """Cross-reference dynamic-import literals against known modules, stamping in place."""
    all_module_names = {m["name"] for m in modules if m.get("status") == "ok"}
    dynamic_rdeps: dict[str, list[dict]] = {}
    for m in modules:
        caller_name = m.get("name", "")
        caller_path = m.get("path", "")
        for entry in m.get("dynamic_imports", []):
            literal: str = entry["literal"]
            # Match exact module name; avoid matching sub-paths of a shorter module name twice.
            if literal in all_module_names:
                matched: str | None = literal
            else:
                # literal may be a sub-path like "pkg.sub.mod" — attribute to the longest prefix match.
                matched = next(
                    (n for n in sorted(all_module_names, key=len, reverse=True) if literal.startswith(n + ".")), None
                )
            if matched:
                record = {"importer": caller_name, "path": caller_path, "line": entry["line"], "literal": literal}
                # Resolved non-literal forms say how the path was found; a plain literal keeps its old record shape.
                if entry.get("via"):
                    record["via"] = entry["via"]
                dynamic_rdeps.setdefault(matched, []).append(record)
    for m in modules:
        name = m.get("name", "")
        # An incremental scan carries unchanged modules over, so a module whose last dynamic importer went away must
        # lose the list here; setting it only when present left the old importers in place.
        m.pop("dynamic_imported_by", None)
        if name in dynamic_rdeps:
            m["dynamic_imported_by"] = dynamic_rdeps[name]


def _resolve_dynamic_refs(records: object, indexed_names: set[str]) -> tuple[list[dict], int]:
    """Split one module's ``dynamic_refs`` into resolved ``getattr`` references and a dynamic-site count.

    A ``getattr`` record counts only when its base is an indexed module: a base that is a class, a function or an
    external module can neither reference an indexed symbol nor hide one. An unresolved import call always counts,
    since its argument may name any indexed module.

    Args:
        records: the module's ``dynamic_refs`` value (read defensively; anything malformed is skipped).
        indexed_names: names of every ok module in the index.

    Returns:
        ``(getattr_refs, dynamic_sites)`` — references as ``{"target": "module::attr", "line"}`` records.

    Examples:
        >>> records = [
        ...     {"kind": "getattr", "module": "pkg.mod", "name": "run", "line": 3},
        ...     {"kind": "getattr", "module": "pkg.mod", "line": 4},
        ...     {"kind": "getattr", "module": "pkg.mod.Cls", "name": "x", "line": 5},
        ...     {"kind": "import", "line": 6},
        ... ]
        >>> _resolve_dynamic_refs(records, {"pkg.mod"})
        ([{'target': 'pkg.mod::run', 'line': 3}], 2)
    """
    refs: list[dict] = []
    sites = 0
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict):
            continue
        if record.get("kind") == "import":
            sites += 1
        elif record.get("kind") == "getattr" and record.get("module") in indexed_names:
            if isinstance(record.get("name"), str):
                refs.append({"target": f"{record['module']}::{record['name']}", "line": record.get("line")})
            else:
                sites += 1
    return refs, sites


def _stamp_dynamic_refs(modules: list[dict]) -> None:
    """Stamp each module's resolved ``getattr_refs`` and its ``dynamic_sites`` count, in place.

    Both are derived from the per-file ``dynamic_refs`` and the current module set, so they are rebuilt on every full
    and incremental scan; each is absent when empty so an index without dynamic references keeps its old key set.
    """
    indexed_names = {m["name"] for m in modules if m.get("status") == "ok"}
    for m in modules:
        m.pop("getattr_refs", None)
        m.pop("dynamic_sites", None)
        refs, sites = _resolve_dynamic_refs(m.get("dynamic_refs", []), indexed_names)
        if refs:
            m["getattr_refs"] = refs
        if sites:
            m["dynamic_sites"] = sites


def _recompute_metrics(
    modules: list[dict],
    module_aliases: dict[str, str] | None = None,
    symbol_aliases: dict[str, str] | None = None,
) -> None:
    """Recompute rdep_count and rcall_count in-place from the current module list.

    Also computes the v4.1 reverse indexes (``mock_rdep_count`` per module and
    per symbol, plus per-symbol ``fn_rdep_test_count``). When *module_aliases*
    is provided (v5.1+), bare import names that match an alias key are
    attributed to the full dotted target during rdep counting and import
    classification.

    Args:
        modules: list of module entry dicts (mutated in-place).
        module_aliases: optional ``bare_name -> full_dotted_name`` map from
            ``_collect_module_aliases`` (conftest.py ``sys.path`` shims).
        symbol_aliases: optional static ``alias_qname -> canonical_qname`` map.
    """
    aliases = module_aliases or {}
    counts = _collect_reference_counts(modules, aliases, symbol_aliases or {})
    _stamp_reference_counts(modules, counts)
    _stamp_import_groups(modules, aliases)
    _stamp_dynamic_rdeps(modules)
    _stamp_dynamic_refs(modules)


def _collect_doc_xrefs(root: Path) -> list[dict]:
    """Scan ``.rst`` and ``docs/**/*.md`` files for cross-references.

    Wraps :func:`scan_rst_xrefs` and :func:`scan_mkdocs_xrefs` over every doc
    file found by :func:`_iter_doc_files`. Used as a top-level pool of refs that
    have no owning Python module entry.

    Args:
        root: project root used to discover doc files and compute relative paths.

    Returns:
        Flat list of xref dicts from all ``.rst`` and ``.md`` files.
    """
    rst_files, md_files = _iter_doc_files(root)
    refs: list[dict] = []
    for rst in rst_files:
        refs.extend(scan_rst_xrefs(rst, root))
    for md in md_files:
        refs.extend(scan_mkdocs_xrefs(md, root))
    return refs


def _build_sphinx_xref_count(modules: list[dict], doc_xrefs: list[dict]) -> dict[str, int]:
    """Compute the reverse-index ``target -> total reference count`` for v4.5.

    Aggregates every xref across module docstrings and external doc files into
    a single counter. Stored as a top-level key on the index so :func:`cmd_xrefs`
    can answer "is this symbol referenced anywhere in the docs?" in O(1).

    Args:
        modules: module entry list (each may carry ``sphinx_xrefs``).
        doc_xrefs: top-level xref list from ``.rst`` / ``.md`` files.

    Returns:
        Mapping of canonical symbol key → total reference count.
    """
    counts: dict[str, int] = {}
    for m in modules:
        for entry in m.get("sphinx_xrefs", []) or []:
            target = entry.get("target")
            if not target:
                continue
            counts[target] = counts.get(target, 0) + 1
    for entry in doc_xrefs:
        target = entry.get("target")
        if not target:
            continue
        counts[target] = counts.get(target, 0) + 1
    return counts


def _src_root_rels(src_root_rel: str | tuple[str, ...]) -> tuple[str, ...]:
    """Normalise a single source-root rel or a priority tuple into a non-empty tuple.

    Accepts the legacy single-string form (``""`` when src root == project root) or a
    tuple of source-root rels in priority order (monorepo ``src_roots``). Empty strings
    are dropped — they denote "src root is the project root", which every path is
    trivially under, so they carry no ranking signal.

    Args:
        src_root_rel: source root rel string, or tuple of rels in priority order.

    Returns:
        Tuple of non-empty source-root rels in priority order (possibly empty).

    Examples:
        >>> _src_root_rels("src")
        ('src',)
        >>> _src_root_rels("")
        ()
        >>> _src_root_rels(("libs/core/src", "services/api/src", ""))
        ('libs/core/src', 'services/api/src')
    """
    rels = (src_root_rel,) if isinstance(src_root_rel, str) else tuple(src_root_rel)
    return tuple(r for r in rels if r)


def _under_root_rank(path: str, root_rels: tuple[str, ...]) -> int:
    """Return the priority rank of the first source root *path* lies under.

    Rank ``0`` is the highest-priority (first-listed) root; a path under no configured
    root gets ``len(root_rels)`` so it always sorts after any in-root path. With a single
    root this reproduces the original ``0 (under) vs 1 (outside)`` ranking exactly.

    Args:
        path: module path relative to project root, posix separators.
        root_rels: source-root rels in priority order (from :func:`_src_root_rels`).

    Returns:
        Index of the matching root (0-based priority), or ``len(root_rels)`` if none.

    Examples:
        >>> _under_root_rank("src/pkg/mod.py", ("src",))
        0
        >>> _under_root_rank("copy/pkg/mod.py", ("src",))
        1
        >>> _under_root_rank("services/api/src/pkg/m.py", ("libs/core/src", "services/api/src"))
        1
    """
    for rank, rel in enumerate(root_rels):
        if path == rel or path.startswith(rel + "/"):
            return rank
    return len(root_rels)


def _dedup_key(path: str, src_root_rel: str | tuple[str, ...]) -> tuple[int, int, str]:
    """Sort key selecting the canonical winner among modules sharing a dotted name.

    Prefers, in order: a path under a configured source root (earlier-listed roots win
    over later ones), then the shortest path (by component count), then lexicographic
    order. Fully deterministic regardless of filesystem walk order.

    Args:
        path: module path relative to project root, posix separators.
        src_root_rel: source root rel (``""`` when src root == root) or, for monorepos
            with multiple ``src_roots``, a tuple of rels in priority order.

    Returns:
        Tuple ranking this path — lower sorts first (= preferred winner).

    Examples:
        >>> _dedup_key("src/pkg/mod.py", "src")
        (0, 3, 'src/pkg/mod.py')
        >>> _dedup_key("copy/pkg/mod.py", "src")
        (1, 3, 'copy/pkg/mod.py')
        >>> _dedup_key("services/api/src/pkg/m.py", ("libs/core/src", "services/api/src"))
        (1, 5, 'services/api/src/pkg/m.py')
    """
    root_rels = _src_root_rels(src_root_rel)
    return (_under_root_rank(path, root_rels), len(path.split("/")), path)


def _dedup_modules(modules: list[dict], src_root_rel: str | tuple[str, ...]) -> tuple[list[dict], list[dict]]:
    """Drop duplicate dotted names deterministically, keeping the canonical path.

    Args:
        modules: parsed module entries (each with ``name`` and ``path``).
        src_root_rel: source root rel used by :func:`_dedup_key` — a single rel string,
            or a priority-ordered tuple of rels for monorepos with multiple ``src_roots``.

    Returns:
        Tuple ``(kept_modules, collisions)`` where ``collisions`` is a list of
        ``{"name", "kept", "dropped"}`` records (empty when no name repeated).
    """
    by_name: dict[str, list[dict]] = {}
    for m in modules:
        by_name.setdefault(m.get("name", ""), []).append(m)

    kept: list[dict] = []
    collisions: list[dict] = []
    for name in sorted(by_name):
        entries = by_name[name]
        if len(entries) == 1:
            kept.append(entries[0])
            continue
        entries.sort(key=lambda m: _dedup_key(m.get("path", ""), src_root_rel))
        winner, *losers = entries
        kept.append(winner)
        dropped = [m.get("path", "") for m in losers]
        collisions.append({"name": name, "kept": winner.get("path", ""), "dropped": dropped})
        print(
            f"[codemap] ⚠ name collision: '{name}' at {[winner.get('path', ''), *dropped]} "
            f"— kept '{winner.get('path', '')}'",
            file=sys.stderr,
        )
    return kept, collisions


def _stub_slot(path: str) -> tuple[str, str]:
    """Split a module rel-path into its sibling-slot key and Python suffix.

    The slot key is the path without its ``.py``/``.pyi`` suffix, so an implementation and
    its stub share one slot: ``pkg/mod.py`` and ``pkg/mod.pyi`` both key ``pkg/mod``, and
    ``pkg/__init__.py`` and ``pkg/__init__.pyi`` both key ``pkg/__init__``.

    Examples:
        >>> _stub_slot("pkg/mod.pyi")
        ('pkg/mod', '.pyi')
        >>> _stub_slot("pkg/__init__.py")
        ('pkg/__init__', '.py')
    """
    if path.endswith(".pyi"):
        return path[:-4], ".pyi"
    if path.endswith(".py"):
        return path[:-3], ".py"
    return path, ""


def _resolve_stub_shadowing(modules: list[dict]) -> tuple[list[dict], list[str], list[dict]]:
    """Apply ``.py``/``.pyi`` sibling precedence before name dedup.

    - Case-fold collision: two distinct paths equal under ``str.casefold`` cannot be
      resolved by walk/sort order, so both entries are dropped and recorded — identically
      on every OS, never selecting by directory order (fail closed).
    - A sibling ``.py`` is authoritative: its ``.pyi`` is removed from ``modules`` and
      recorded in ``shadowed_stubs``; the surviving ``.py`` entry gains ``has_stub=True``.
    - A ``.pyi`` with no ``.py`` sibling is kept once with ``stub_only=True``.

    Args:
        modules: parsed module entries (each with a ``path`` and ``name``).

    Returns:
        ``(kept_modules, shadowed_stubs, casefold_collisions)``. ``kept_modules`` keeps the
        input order (name dedup re-sorts afterward); ``shadowed_stubs`` is sorted; each
        ``casefold_collisions`` record is ``{"paths": [...], "reason": "case_fold_collision"}``.
    """
    by_casefold: dict[str, list[dict]] = {}
    for m in modules:
        by_casefold.setdefault(m.get("path", "").casefold(), []).append(m)
    casefold_collisions: list[dict] = []
    survivors: list[dict] = []
    for group in by_casefold.values():
        distinct = sorted({m.get("path", "") for m in group})
        if len(distinct) > 1:
            casefold_collisions.append({"paths": distinct, "reason": "case_fold_collision"})
            print(
                f"[codemap] ⚠ case-fold collision: {distinct} — dropped (no directory-order winner)",
                file=sys.stderr,
            )
            continue
        survivors.extend(group)

    slots: dict[str, dict[str, dict]] = {}
    for m in survivors:
        slot, suffix = _stub_slot(m.get("path", ""))
        slots.setdefault(slot, {})[suffix] = m

    kept: list[dict] = []
    shadowed_stubs: list[str] = []
    for m in survivors:
        path = m.get("path", "")
        slot, suffix = _stub_slot(path)
        slot_entries = slots[slot]
        # Flags are recomputed from current siblings every run — never only set — so an
        # incremental scan clears a stale has_stub/stub_only after a sibling is deleted.
        if suffix == ".pyi":
            if ".py" in slot_entries:
                shadowed_stubs.append(path)
                continue
            m["stub_only"] = True
            m.pop("has_stub", None)
        else:
            m.pop("stub_only", None)
            if suffix == ".py" and ".pyi" in slot_entries:
                m["has_stub"] = True
            else:
                m.pop("has_stub", None)
        kept.append(m)
    return kept, sorted(shadowed_stubs), casefold_collisions


def _build_excluded_roots(exclusions: Exclusions, counts: dict[str, int]) -> list[dict]:
    """Assemble the ``excluded_roots`` meta list from loaded exclusions and hit counts.

    Every user-configured entry appears (even at ``count == 0``) so consumers can see
    what was requested; built-in ``SKIP_DIRS`` are omitted — they are implicit and
    constant. Entries are sorted by descending count then name for stable output.

    Args:
        exclusions: loaded user exclusions (carries source provenance).
        counts: per-entry ``.py`` files removed, keyed by the raw pattern/dir-name.

    Returns:
        List of ``{"pattern", "kind", "source", "count"}`` records.
    """
    roots = []
    for entry, source in exclusions.sources.items():
        kind = "glob" if _GLOB_META_RE.search(entry) else "dir"
        roots.append({"pattern": entry, "kind": kind, "source": source, "count": counts.get(entry, 0)})
    roots.sort(key=lambda r: (-r["count"], r["pattern"]))
    return roots


@dataclass(frozen=True)
class _SrcRootContext:
    """Resolved source-root context shared by full and incremental scans.

    Bundles the effective source root(s) so both :func:`scan` and :func:`incremental_scan` derive module names and rank
    collisions identically. ``configured`` is the explicit monorepo ``[tool.codemap] src_roots`` list (empty when
    unconfigured); ``default`` is the single-root ``detect_src_root`` fallback used for any file not under a configured
    root — and the only root when none are configured.
    """

    configured: tuple[Path, ...]
    default: Path

    def name_root_for(self, filepath: Path) -> Path:
        """Return the source root *filepath*'s dotted name is computed relative to."""
        return _effective_src_root(filepath, self.configured, self.default)

    def dedup_rels(self, root: Path) -> tuple[str, ...]:
        """Return source-root rels (posix, relative to *root*) in dedup-priority order.

        Configured roots come first, in declaration order; the default root is appended last so an in-``src`` path still
        beats a stray copy when no explicit roots match. The project-root sentinel (``""``) is dropped by
        :func:`_src_root_rels`.
        """
        ordered = [*self.configured, self.default]
        rels: list[str] = []
        seen: set[str] = set()
        for candidate in ordered:
            rel = "" if candidate == root else candidate.relative_to(root).as_posix()
            if rel and rel not in seen:
                seen.add(rel)
                rels.append(rel)
        return tuple(rels)

    def meta(self, root: Path) -> list[str]:
        """Return the effective source roots as posix rels for the index meta.

        Configured roots first (declaration order), then the default root when it is a proper subdirectory of *root* —
        so single-``src`` layouts still record ``["src"]``. The project root itself is omitted (represented by an empty
        list).
        """
        return list(self.dedup_rels(root))


def _resolve_src_roots(root: Path) -> _SrcRootContext:
    """Build the :class:`_SrcRootContext` for *root* from config and heuristics.

    Reads explicit ``[tool.codemap] src_roots`` (monorepo multi-root layout) and always
    computes the single-root ``detect_src_root`` fallback. When no roots are configured
    the context collapses to that single root, so behaviour is byte-identical to the
    prior single-root path.

    Args:
        root: project root to resolve source roots for.
    """
    # In-process callers can edit configuration between scans; source-root memoization must not outlive one scan.
    detect_src_root.cache_clear()
    return _SrcRootContext(configured=tuple(load_src_roots(root)), default=detect_src_root(root))


def scan(root: Path, coverage_path: Path | None = None) -> dict:
    """Run a full scan of all .py files under root and return the index dict.

    Args:
        root: project root to scan.
        coverage_path: optional path to a ``.coverage`` SQLite file. When
            provided and loadable, per-symbol ``coverage_pct`` / ``covered_by``
            fields are attached (v5.4).
    """
    src_ctx = _resolve_src_roots(root)
    exclusions = _load_exclusions(root)

    filepaths, excluded_counts = _iter_python_files(root, exclusions)
    filepaths = sorted(filepaths, key=lambda p: p.relative_to(root).as_posix())
    if excluded_counts:
        total = sum(excluded_counts.values())
        print(
            f"[codemap] excluded {total} .py file(s) via {len(excluded_counts)} pattern(s): "
            f"{', '.join(sorted(excluded_counts))}",
            file=sys.stderr,
        )
    parse_args = [(fp, root, src_ctx.name_root_for(fp)) for fp in filepaths]
    if sys.platform == "win32":
        # spawn (Windows' only start method) would re-import this extension-less __main__
        # script to unpickle the worker, with no freeze_support guard. Parse serially —
        # functional parity with the Unix fork path, only slower.
        modules = [_parse_file_star(a) for a in parse_args]
    else:
        # fork keeps parallelism and avoids the __main__ re-import entirely.
        try:
            _mp_ctx = multiprocessing.get_context("fork")
        except ValueError:
            print(
                "[codemap] fork process context unavailable; parsing serially",
                file=sys.stderr,
            )
            modules = [_parse_file_star(a) for a in parse_args]
        else:
            try:
                pool = ProcessPoolExecutor(max_workers=os.cpu_count(), mp_context=_mp_ctx)
            except PermissionError as exc:
                if exc.errno != errno.EPERM:
                    raise
                print(
                    "[codemap] process pool unavailable (EPERM); parsing serially",
                    file=sys.stderr,
                )
                modules = [_parse_file_star(a) for a in parse_args]
            else:
                with pool:
                    modules = list(pool.map(_parse_file_star, parse_args))

    src_root_rels = src_ctx.dedup_rels(root)
    # .pyi precedence resolves before name dedup: shadowed stubs are removed
    # so they never reach name-collision dedup; lone stubs stay as stub_only modules.
    modules, shadowed_stubs, casefold_collisions = _resolve_stub_shadowing(modules)
    modules, collisions = _dedup_modules(modules, src_root_rels)
    excluded_roots = _build_excluded_roots(exclusions, excluded_counts)

    # v5.1: collect conftest.py sys.path aliases before metric recompute so
    # rdep_count and import_groups attribute bare imports to their full names.
    conftest_paths = [fp for fp in filepaths if fp.name == "conftest.py"]
    indexed_names = {m["name"] for m in modules if m.get("status") == "ok"}
    module_aliases = _collect_module_aliases(conftest_paths, indexed_names, root)

    _resolve_import_edges(modules, root)
    symbol_aliases = _aliases_with_inferred_calls(modules)
    symbol_alias_limitations = _collect_symbol_alias_limitations(modules)
    _recompute_metrics(modules, module_aliases, symbol_aliases)
    # Phase 3: config-file refs — scan pyproject.toml, setup.cfg, *.yml, *.yaml.
    _apply_config_refs(root, modules)
    # Phase 4 (v4.5): collect xrefs from .rst and docs/**/*.md and build reverse index.
    doc_xrefs = _collect_doc_xrefs(root)
    sphinx_xref_count = _build_sphinx_xref_count(modules, doc_xrefs)
    # Phases 5-7 (v5.2-v5.4): subprocess edges, fixture graph, coverage — all need the
    # complete module list; fixtures run after metrics so is_test stays consistent.
    subprocess_rdep_count, fixture_rdep_count = _attach_whole_index_phases(modules, root, coverage_path)

    file_shas = get_file_hashes(root, exclusions)
    _maybe_stamp_coverage_mtime(file_shas, coverage_path)

    index = {
        "scan_version": SCAN_VERSION,
        "source_fingerprint": fingerprint_file_hashes(file_shas),
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "git_sha": get_git_sha(root),
        "project": root.name,
        "scan_root": ".",
        "scan_root_key": index_paths.root_key(root.resolve()),
        "src_layout": bool(src_root_rels),
        "src_roots": src_ctx.meta(root),
        "file_shas": file_shas,
        "modules": modules,
        "doc_xrefs": doc_xrefs,
        "sphinx_xref_count": sphinx_xref_count,
        "module_aliases": module_aliases,
        "symbol_aliases": symbol_aliases,
        "symbol_alias_limitations": symbol_alias_limitations,
        "subprocess_rdep_count": subprocess_rdep_count,
        "fixture_rdep_count": fixture_rdep_count,
        "excluded_roots": excluded_roots,
        "collisions": collisions,
    }
    _apply_stub_keys(index, shadowed_stubs, casefold_collisions)
    return index


def _refresh_coverage(modules: list[dict], root: Path, coverage_path: Path | None) -> None:
    """Replace all annotations, including measurements absent from the new input."""
    for module in modules:
        for symbol in module.get("symbols", []):
            symbol.pop("coverage_pct", None)
            symbol.pop("covered_by", None)
    if coverage_path is not None:
        coverage_data = _read_coverage_data(coverage_path)
        if coverage_data is not None:
            _attach_coverage(modules, root, coverage_data)


def _attach_whole_index_phases(
    modules: list[dict],
    root: Path,
    coverage_path: Path | None,
    reuse: _PhaseReuse | None = None,
) -> tuple[dict[str, int], dict[str, int]]:
    """Run the phases that need the complete module list, then return their reverse counts.

    Subprocess caller resolution, conftest fixture visibility, and coverage annotation
    are all project-wide: none can be invalidated per file, so a full and an incremental
    scan run them identically over their final module set.

    Args:
        modules: complete module list, annotated in place.
        root: project root the modules were scanned from.
        coverage_path: optional measurement input replacing prior annotations.
        reuse: carried per-file results an incremental scan may keep (see :func:`_attach_per_file_phases`);
            ``None`` recomputes every file.

    Returns:
        ``(subprocess_rdep_count, fixture_rdep_count)``.
    """
    _attach_per_file_phases(modules, root, reuse)
    subprocess_rdep_count = _build_subprocess_rdep_count(modules)
    fixture_rdep_count = _build_fixture_rdep_count(modules)
    if coverage_path is not None or reuse is not None:
        _refresh_coverage(modules, root, coverage_path)
    return subprocess_rdep_count, fixture_rdep_count


def _apply_stub_keys(index: dict, shadowed_stubs: list[str], casefold_collisions: list[dict]) -> None:
    """Attach ``shadowed_stubs``/``casefold_collisions`` root keys only when non-empty.

    Omitting empty values mirrors the schema's "older indexes omit them" philosophy and keeps a tree without stubs byte
    identical to an index created before ``.pyi`` support. On an incremental re-scan a key that became empty is removed
    so a stale value never lingers under ``{**old_index, ...}``.
    """
    for key, value in (("shadowed_stubs", shadowed_stubs), ("casefold_collisions", casefold_collisions)):
        if value:
            index[key] = value
        else:
            index.pop(key, None)


def _carried_phase_reuse(old_index: dict, stored_modules: list[dict], root: Path) -> _PhaseReuse:
    """Describe the lookups the stored per-file results were resolved against.

    Only results carrying the current project's path-free identity can be reused.

    Args:
        old_index: previously written index.
        stored_modules: module entries of *old_index*, before this scan changed them.
        root: project root being scanned.
    """
    same_root = old_index.get("scan_root") == "." and old_index.get("scan_root_key") == index_paths.root_key(
        root.resolve()
    )
    return _PhaseReuse(
        indexed_files=_build_indexed_files(stored_modules) if same_root else None,
        conftest_exports=_collect_conftest_fixture_exports(stored_modules),
    )


def incremental_scan(root: Path, old_index: dict, coverage_path: Path | None = None) -> dict:
    """Re-parse only files whose hash changed since the last scan.

    Args:
        root: project root path.
        old_index: previously written index dict loaded from disk.
        coverage_path: current measurements, reread even if the timestamp matches. Omitting clears old annotations.
    """
    # Rebuild legacy absolute coordinates together, including mock sites in otherwise unchanged modules.
    src_ctx = _resolve_src_roots(root)
    if (
        src_ctx.meta(root) != old_index.get("src_roots", [])
        or old_index.get("scan_root") != "."
        or old_index.get("scan_root_key") != index_paths.root_key(root.resolve())
    ):
        print("[codemap] Source roots or coordinates changed — rebuilding with a full scan.", file=sys.stderr)
        return scan(root, coverage_path=coverage_path)
    exclusions = _load_exclusions(root)
    current_shas = get_file_hashes(root, exclusions)
    _maybe_stamp_coverage_mtime(current_shas, coverage_path)
    stored_shas: dict[str, str] = old_index.get("file_shas", {})

    # Source parsing is independent of coverage, including replacement with an identical timestamp.
    changed = {p for p, sha in current_shas.items() if stored_shas.get(p) != sha} - {"__coverage_mtime__"}
    deleted = stored_shas.keys() - current_shas.keys() - {"__coverage_mtime__"}

    stored_modules = old_index.get("modules", [])
    # Classification controls mock and fixture extraction as well as metrics. Reparse stale entries
    # even with identical bytes so an older index acquires all test-only evidence together.
    changed.update(
        module["path"]
        for module in stored_modules
        if isinstance(module, dict)
        and module.get("status") == "ok"
        and isinstance(module.get("path"), str)
        and module.get("is_test") != bool(_TEST_PATH_RE.search(module["path"]))
    )
    legacy_non_python = {
        module.get("path")
        for module in stored_modules
        if isinstance(module, dict)
        and isinstance(module.get("path"), str)
        and not module["path"].endswith((".py", ".pyi"))
    }
    if not changed and not deleted and not legacy_non_python:
        if coverage_path is not None or "__coverage_mtime__" in stored_shas:
            _refresh_coverage(stored_modules, root, coverage_path)
        else:
            print("[codemap] Index already up to date.", file=sys.stderr)
        # Re-stamp the commit the unchanged content was verified against. Returning the old ``git_sha`` after a commit
        # that left every staged indexed blob unchanged kept the index "behind HEAD" for the prompt hook,
        # check-index-currency and the integration audit, so each prompt spawned another no-op refresh until the next
        # staged edit. ``scanned_at`` stays: the content itself was parsed then.
        return {
            **old_index,
            "file_shas": current_shas,
            "git_sha": get_git_sha(root),
            "source_fingerprint": fingerprint_file_hashes(current_shas),
        }

    # Freshness tracks documentation too, but only Python sources belong in the module graph.
    # Filtering the carried index also repairs indexes produced by the former parse-all path.
    source_paths = {path.relative_to(root).as_posix() for path in _iter_python_files(root, exclusions)[0]}
    modules_by_path: dict[str, dict] = {
        module["path"]: module
        for module in stored_modules
        if isinstance(module, dict) and isinstance(module.get("path"), str) and module["path"] in source_paths
    }
    # Suppressed stubs and colliding modules are absent from the carried graph. Reconsider their still-discovered
    # inputs when rebuilding, so deleting a winner restores the unchanged candidate just as a full scan would.
    changed.update(source_paths - modules_by_path.keys())
    for path in sorted(deleted | legacy_non_python):
        modules_by_path.pop(path, None)
        print(f"[codemap]   - removed {path}", file=sys.stderr)

    for rel_path_str in sorted(changed):
        if rel_path_str not in source_paths:
            print(f"[codemap]   refreshed {rel_path_str}", file=sys.stderr)
            continue
        filepath = root / rel_path_str
        if not filepath.exists():
            modules_by_path.pop(rel_path_str, None)
            continue
        entry = _parse_file(filepath, root, src_ctx.name_root_for(filepath))
        action = "updated" if rel_path_str in stored_shas else "added"
        modules_by_path[entry["path"]] = entry
        print(f"[codemap]   {action} {rel_path_str}", file=sys.stderr)

    modules, shadowed_stubs, casefold_collisions = _resolve_stub_shadowing(list(modules_by_path.values()))
    src_root_rels = src_ctx.dedup_rels(root)
    modules, collisions = _dedup_modules(modules, src_root_rels)
    # v5.1: re-collect conftest.py aliases from disk (cheap full sweep — every
    # conftest can affect rdep_count, so per-file invalidation is unsafe).
    conftest_paths = [root / m["path"] for m in modules if m.get("path", "").endswith("conftest.py")]
    indexed_names = {m["name"] for m in modules if m.get("status") == "ok"}
    module_aliases = _collect_module_aliases(conftest_paths, indexed_names, root)

    _resolve_import_edges(modules, root)
    symbol_aliases = _aliases_with_inferred_calls(modules)
    symbol_alias_limitations = _collect_symbol_alias_limitations(modules)
    _recompute_metrics(modules, module_aliases, symbol_aliases)
    _apply_config_refs(root, modules)
    # v4.5: rebuild doc_xrefs / sphinx_xref_count — cheap full re-scan beats trying
    # to invalidate per-file (RST/MD files have no module entry to update).
    doc_xrefs = _collect_doc_xrefs(root)
    sphinx_xref_count = _build_sphinx_xref_count(modules, doc_xrefs)
    # Rebuild the whole-index phases over the merged module set: subprocess caller
    # resolution and conftest fixture visibility are project-wide, so per-file
    # invalidation cannot preserve them.
    subprocess_rdep_count, fixture_rdep_count = _attach_whole_index_phases(
        modules, root, coverage_path, _carried_phase_reuse(old_index, stored_modules, root)
    )

    index = {
        **old_index,
        "scan_version": SCAN_VERSION,
        "source_fingerprint": fingerprint_file_hashes(current_shas),
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "git_sha": get_git_sha(root),
        "project": root.name,
        "scan_root": ".",
        "scan_root_key": index_paths.root_key(root.resolve()),
        "src_layout": bool(src_root_rels),
        "src_roots": src_ctx.meta(root),
        "file_shas": current_shas,
        "modules": modules,
        "doc_xrefs": doc_xrefs,
        "sphinx_xref_count": sphinx_xref_count,
        "module_aliases": module_aliases,
        "symbol_aliases": symbol_aliases,
        "symbol_alias_limitations": symbol_alias_limitations,
        "subprocess_rdep_count": subprocess_rdep_count,
        "fixture_rdep_count": fixture_rdep_count,
        "excluded_roots": _build_excluded_roots(exclusions, {}),
        "collisions": collisions,
    }
    _apply_stub_keys(index, shadowed_stubs, casefold_collisions)
    return index


def _build_index(args: argparse.Namespace, root: Path, out_path: Path) -> dict:
    """Dispatch to incremental or full scan based on args and existing index state.

    Args:
        args: parsed CLI arguments (uses ``args.incremental`` and
            ``args.with_coverage``).
        root: project root path.
        out_path: path to the existing index file (may not exist yet).
    """
    coverage_path = Path(args.with_coverage) if args.with_coverage else None
    if args.incremental and out_path.exists():
        old_index = rwgate._load_index(out_path)
        if not isinstance(old_index, dict):
            raise rwgate.IndexUnreadable(f"index must be a JSON object: {out_path}; rebuild with `codemap-py index`")
        try:
            version = int(old_index.get("scan_version", 0))
        except (ValueError, TypeError, OverflowError) as exc:
            raise rwgate.IndexUnreadable(f"invalid scan_version: {out_path}; rebuild with `codemap-py index`") from exc
        if version >= SCAN_VERSION and isinstance(old_index.get("file_shas"), dict):
            print(f"[codemap] Incremental scan {root} ...", file=sys.stderr)
            return incremental_scan(root, old_index, coverage_path=coverage_path)
        print(f"[codemap] pre-v{SCAN_VERSION} index found — falling back to full scan ...", file=sys.stderr)
        return scan(root, coverage_path=coverage_path)
    if args.incremental:
        print("[codemap] No existing index found — running full scan ...", file=sys.stderr)
    print(f"[codemap] Scanning {root} ...", file=sys.stderr)
    return scan(root, coverage_path=coverage_path)


def _die_gate(code: str, detail: str) -> None:
    """Write one bounded structured gate error to stderr and exit 1.

    The capability contract's exit-1 row requires a bounded structured error and
    forbids a traceback, so every way the RW gate can refuse a build funnels through
    here into the same ``{"error", "detail"}`` shape the CLI dispatcher already emits.

    Args:
        code: stable machine-readable slug (e.g. ``index_busy``).
        detail: human-readable one-line cause.
    """
    sys.stderr.write(json.dumps({"error": code, "detail": detail}) + "\n")
    sys.exit(1)


def _gate_timeout_kwargs() -> dict[str, float]:
    """Return the optional bounded gate timeout.

    Absent or non-positive leaves the gate's own default bound; a positive value lets callers (and tests) shorten the
    wait before ``index_busy``. Mirrors the query engine's reader-side handling of the same variable, so one setting
    bounds both halves of the gate.
    """
    raw = os.environ.get("CODEMAP_GATE_TIMEOUT", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return {}
    return {"timeout": value} if value > 0 else {}


def _build_and_publish(args: argparse.Namespace, root: Path, out_path: Path) -> dict:
    """Scan *root* and publish the index to *out_path*; the writer's exclusive phase.

    Runs as ``build_fn`` inside :func:`codemap_py.rwgate.write_index`, so it is the
    only writer touching *out_path* for its duration. Serialisation streams straight
    into the gate's temp file rather than being materialised as one payload — a real
    index reaches hundreds of megabytes, and buffering it whole would multiply peak
    memory during the write for no benefit.

    Args:
        args: parsed scan-index arguments (``incremental``, ``with_coverage``).
        root: project root to scan.
        out_path: index path to publish.

    Returns:
        The freshly built index dict (the caller reports its module counts).
    """
    index = _build_index(args, root, out_path)
    with rwgate.publish_stream(out_path) as fh:
        # Header readers inspect a bounded prefix, including for an upgraded legacy index whose dict order differs.
        published = {"source_fingerprint": index["source_fingerprint"], **index}
        json.dump(published, fh, separators=(",", ":"))
    return index


def _refresh_result(args: argparse.Namespace) -> dict[str, str | int | bool | None]:
    """Return bounded refresh provenance for the successful index telemetry record.

    Background and self-heal callers set only facts they observed before spawning this process. A raw CLI invocation has
    no such probe, so its stale state and changed count remain ``None`` rather than being inferred after the fact.
    """
    changed_raw = os.environ.get("CODEMAP_REFRESH_CHANGED_COUNT", "")
    try:
        parsed_changed_count = int(changed_raw)
    except ValueError:
        changed_count = None
    else:
        changed_count = parsed_changed_count if parsed_changed_count >= 0 else None
    stale_raw = os.environ.get("CODEMAP_REFRESH_STALE_BEFORE", "").lower()
    stale_before: bool | None = {"true": True, "false": False}.get(stale_raw)
    trigger = os.environ.get("CODEMAP_REFRESH_TRIGGER") or "direct_cli"
    return {
        "trigger": trigger if trigger in _REFRESH_TRIGGERS else "direct_cli",
        "changed_count": changed_count,
        "incremental": bool(args.incremental),
        "stale_before": stale_before,
        "result_currency": "current",
    }


#: Basename prefix of the prompt hook's refresh record; any other path in the environment is ignored.
_REFRESH_RECORD_PREFIX = "codemap-refresh-fp-"


def _mark_refresh_published() -> None:
    """Mark the prompt hook's refresh record as published, after this scan's own publish succeeded.

    The hook skips later refreshes only for a record whose fingerprint matches and whose state is ``published``. An
    index publish alone could not prove that: a refresh that failed ``index_busy`` behind an older scan would see the
    older scan's publish land after its spawn and wrongly count it. Only the scan the hook spawned writes this line, so
    a failed or still-running refresh leaves the record ``spawned`` and the next prompt may retry.

    Reads ``CODEMAP_REFRESH_RECORD`` and ``CODEMAP_REFRESH_FINGERPRINT``; absent (raw CLI, self-heal) or a record path
    whose name lacks the hook's prefix means no write.
    """
    record = os.environ.get("CODEMAP_REFRESH_RECORD", "")
    fingerprint = os.environ.get("CODEMAP_REFRESH_FINGERPRINT", "")
    if not record or not fingerprint or not Path(record).name.startswith(_REFRESH_RECORD_PREFIX):
        return
    try:
        # Replacing the leaf keeps a planted marker symlink from redirecting this acknowledgement.
        rwgate.atomic_publish(Path(record), f"{fingerprint}\n{int(time.time() * 1000)}\npublished".encode())
    except OSError:
        pass  # best effort: a missing record only costs the hook one more refresh


def _resolve_out_path(root: Path) -> Path:
    """Return the index path to publish for *root*.

    Under ``CODEMAP_INDEX_DIR`` the path comes from
    :func:`codemap_py.index_paths.resolve_index`, the single resolver the reader,
    the RW gate, and ``codemap-py doctor`` also use — so all four derive one
    identical path from one function. Previously this function derived the
    override path itself (``<override>/<root.name>.json``) while the resolver
    root-keyed it, and reader and writer each normalized the root differently;
    an alias of the same project could therefore resolve to two different
    ``<root_name>.json`` files under one override directory.

    The default (no-override) layout keeps its root-relative derivation
    unchanged: it is already root-scoped, and the reader's git-root strategy
    matches it verbatim.

    Args:
        root: the project root being scanned.

    Returns:
        Absolute path of the ``<project>.json`` index to publish.

    Examples:
        >>> import os, tempfile
        >>> d = Path(tempfile.mkdtemp()) / "proj"
        >>> d.mkdir()
        >>> _resolve_out_path(d) == d / ".cache" / "codemap" / "proj.json"
        True
    """
    identity = index_paths.resolve_index(root=root)
    if identity.override:
        return identity.index_path
    target = root / ".cache" / "codemap" / f"{root.name}.json"
    if not index_paths.is_within(target.parent, root):
        raise rwgate.CoordinationUnavailable(f"index directory escapes project root: {target.parent}")
    return target


#: The scan launcher a supervising parent runs as its worker (same layout ``bin/scan-index`` uses to find ``src/``).
_SCAN_INDEX_LAUNCHER = Path(__file__).resolve().parents[2] / "bin" / "scan-index"


def _requested_root(argv: list[str]) -> Path | None:
    """Return the last complete ``--root`` in ``argv`` without validating the rest of the command line.

    Examples:
        >>> _requested_root(["--root", "a", "--root", "b", "--incremental"]) == Path("b")
        True
        >>> _requested_root(["--incremental"]) is None
        True
    """
    # Preserve the last complete root even if a later root option is malformed.
    root_parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
    root_parser.add_argument("--root", type=Path)
    root_args = argparse.Namespace(root=None)
    try:
        root_parser.parse_known_args(argv, namespace=root_args)
    except argparse.ArgumentError:
        pass  # The full parser owns malformed-root diagnostics and exit status.
    return root_args.root


def _requested_timeout(argv: list[str]) -> int:
    """Return the ``--timeout`` seconds in ``argv``, or ``0`` when absent or malformed.

    A malformed value yields ``0`` so the run continues to the full parser, which owns the diagnostic and exit status.

    Examples:
        >>> _requested_timeout(["--incremental", "--timeout", "7"])
        7
        >>> _requested_timeout(["--timeout", "soon"]), _requested_timeout([])
        (0, 0)
    """
    timeout_parser = argparse.ArgumentParser(add_help=False, exit_on_error=False)
    timeout_parser.add_argument("--timeout", type=int, default=0)
    try:
        known, _ = timeout_parser.parse_known_args(argv)
    except argparse.ArgumentError:
        return 0
    return known.timeout


def _supervise_portable_timeout(argv: list[str]) -> None:
    """Own a ``--timeout`` deadline from a parent process on hosts without ``SIGALRM``.

    Returns at once when there is no deadline or the host has ``SIGALRM`` (the in-process alarm keeps that path).
    Otherwise it never returns: the scan runs in a ``scan-index`` worker that records its own outcome, and this parent
    exits with the worker's status; on expiry it stops the worker and writes the run's single record itself, with the
    same stderr line, result and exit status ``2`` as the ``SIGALRM`` path.
    """
    seconds = _requested_timeout(argv)
    if seconds <= 0 or _deadline.select_mechanism() is _deadline.DeadlineMechanism.ALARM:
        return
    status = _deadline.run_supervised([sys.executable, str(_SCAN_INDEX_LAUNCHER), *argv], seconds)
    if status is not None:
        sys.exit(status)
    with CliInvocation("index", argv) as invocation:
        invocation.root = _requested_root(argv) or find_root()
        invocation.result = {"error": "timeout", "timeout_seconds": seconds}
        print(f"scan-index: timed out after {seconds}s", file=sys.stderr)
        sys.exit(2)


def main() -> None:
    """Run one scan attempt with terminal telemetry, including handled failures."""
    deadline_owned_by_parent = _deadline.claim_worker_role()
    if not deadline_owned_by_parent:
        _supervise_portable_timeout(sys.argv[1:])
    previous_alarm = signal.getsignal(signal.SIGALRM) if hasattr(signal, "SIGALRM") else None
    previous_timer = signal.getitimer(signal.ITIMER_REAL) if hasattr(signal, "getitimer") else (0.0, 0.0)
    timer_started = time.monotonic()
    with CliInvocation("index", sys.argv[1:]) as invocation:
        invocation.root = _requested_root(invocation.argv)
        try:
            _run_scan(invocation, deadline_owned_by_parent)
        finally:
            if hasattr(signal, "SIGALRM") and signal.getsignal(signal.SIGALRM) != previous_alarm:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, previous_alarm)
                if previous_timer[0] > 0:
                    # Preserve the enclosing caller's elapsed deadline and repeat interval.
                    remaining = max(1e-6, previous_timer[0] - (time.monotonic() - timer_started))
                    signal.setitimer(signal.ITIMER_REAL, remaining, previous_timer[1])


def _run_scan(invocation: CliInvocation, deadline_owned_by_parent: bool = False) -> None:
    """Parse CLI arguments and run the scan.

    Args:
        invocation: The run's telemetry scope.
        deadline_owned_by_parent: This process is a supervised worker; its parent enforces ``--timeout``, so no
            in-process alarm is armed (it would race the parent's deadline).
    """
    parser = argparse.ArgumentParser(description="Build the codemap structural index.")
    parser.add_argument("--root", type=Path, default=None, help="Project root (default: git root or cwd)")
    parser.add_argument(
        "--incremental",
        action="store_true",
        help="Re-parse only files changed since last scan (requires an existing v3 index).",
    )
    parser.add_argument(
        "--with-coverage",
        type=str,
        default=None,
        metavar="PATH",
        help=(
            "Path to a .coverage SQLite file (v5.4). When provided, per-symbol "
            "coverage_pct and covered_by fields are attached. Requires coverage>=7.4."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        metavar="N",
        help="Hard timeout in seconds; 0 = no limit (default). Uses SIGALRM on Unix and a parent-process deadline elsewhere.",
    )
    args = parser.parse_args()

    alarm_host = _deadline.select_mechanism() is _deadline.DeadlineMechanism.ALARM
    if args.timeout > 0 and alarm_host and not deadline_owned_by_parent:

        def _timeout_handler(signum: int, frame: object) -> None:
            """Retain the handled timeout outcome before unwinding the scan."""
            invocation.result = {"error": "timeout", "timeout_seconds": args.timeout}
            print(f"scan-index: timed out after {args.timeout}s", file=sys.stderr)
            sys.exit(2)

        signal.signal(signal.SIGALRM, _timeout_handler)
        signal.alarm(args.timeout)

    try:
        root = args.root or find_root()
        invocation.root = root
        out_path = _resolve_out_path(root)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        # The exclusive writer lease is taken HERE, in the engine, not in whatever
        # launched it — so every route in (the codemap-py dispatcher, bin/scan-index,
        # the query engine's self-heal spawn, a hook's background refresh) is gated by
        # construction. A caller must NOT wrap this in a second lease: the parent's
        # intent is foreign and live to this process, so the child would wait out its
        # whole deadline and fail index_busy on every run.
        index = rwgate.write_index(
            out_path,
            lambda target: _build_and_publish(args, root, target),
            writer_version=SCAN_VERSION,
            **_gate_timeout_kwargs(),
        )

        ok = sum(1 for m in index["modules"] if m.get("status") == "ok")
        degraded = sum(1 for m in index["modules"] if m.get("status") == "degraded")

        print(f"[codemap] \u2713 {out_path}", file=sys.stderr)
        print(f"[codemap]   {ok} modules indexed, {degraded} degraded", file=sys.stderr)
        if degraded:
            for m in index["modules"]:
                if m.get("status") == "degraded":
                    print(f"[codemap]   \u26a0 {m['path']}: {m['reason']}", file=sys.stderr)
        invocation.result = {**_refresh_result(args), "modules_indexed": ok, "degraded": degraded}
        _mark_refresh_published()
    except rwgate.IndexBusy as exc:
        invocation.result = {"error": "index_busy"}
        _die_gate("index_busy", str(exc))
    except rwgate.VersionSkewRefused as exc:
        invocation.result = {"error": "index_version_skew"}
        _die_gate("index_version_skew", str(exc))
    except rwgate.IndexUnreadable as exc:
        invocation.result = {"error": "index_unreadable"}
        # Subclass of CoordinationUnavailable, so it must be caught ahead of it.
        _die_gate("index_unreadable", str(exc))
    except rwgate.CoordinationUnavailable as exc:
        invocation.result = {"error": "index_coordination_unavailable"}
        _die_gate("index_coordination_unavailable", str(exc))
    except PermissionError as exc:
        print(f"[codemap] ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
