#!/usr/bin/env python
"""Build the review pre-flight ``codemap-py query batch`` request for changed modules.

Derives changed modules from ``git diff HEAD --name-only`` (reusing the
``codemap_scan.py`` mapping: strip ``./``/``src/``/``.py``, ``/`` → ``.``, map
``__init__`` to its package) and writes one
JSON array with ``central --top 5`` plus the five per-module pre-flight queries.
One ``codemap-py query batch`` process then shares a single coverage block instead of
paying the per-call spawn + coverage cost 5×N times.

Extracted from an inline bash+python heredoc in the review SKILL — heredoc
python in skill bodies is banned (audit Check 23a/30e); ``bin/*.py`` is the
sanctioned home for this transform.

Usage:
    build_codemap_batch.py <out.json> [--modules "m1 m2 ..."] [--queries rdeps,uncovered]

Flags:
    ``--modules`` — space-separated dotted module names; skips git-diff
    derivation entirely (caller already knows its scope, e.g. the refactor
    skill's AFFECTED_MODULES list).
    ``--files`` — newline-separated scoped Python paths, mutually exclusive with ``--modules``; derives module
    names relative to ``--repository`` (default cwd), normalizes separators and package initializers, and warns on
    dropped paths. Absolute paths outside that repository and invalid module names are omitted.
    ``--queries`` — comma-separated subset of the per-module query families
    (``rdeps``, ``mock-rdeps``, ``uncovered``, ``xrefs``, ``undocumented``).
    When given, the ``central`` baseline item is omitted too — the caller asked
    for exactly those queries. Unknown names exit 1 with a message.

Output (stdout):
    Batch request JSON written to ``<out.json>``; derived module names printed
    space-separated on stdout (empty line when no ``.py`` files changed).

Exit codes:
    0 — success (including zero changed modules: writes ``central``-only request).
    1 — missing required output-path argument.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path, PureWindowsPath

# Isolated Python omits the script directory; restore it for sibling imports.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _sentinel_io import physical_path  # noqa: E402  # sibling bin/ module; the shell's reading of ``link/..``
from codemap_scan import (  # noqa: E402
    _git_diff_files,
    derive_module_from_path,
    derive_modules_from_diff,
    is_valid_module,
)
from dev_run_dir import _refuse_foreign_destination  # noqa: E402
from run_pytest_short import within_run_directory  # noqa: E402  # same output-path fence as --log/--record-dir

#: Most modules taken from the git diff when the caller passes no explicit --modules list.
FALLBACK_LIMIT = 10

# fn-rdeps/fn-blast are NOT in this set: they require `module::fn` qnames and a
# name-only diff yields bare modules — every such batch item failed "Symbol not
# found" in production (2026-07 usage audit). Function-level queries return once
# Derive qualified names from diff hunks before resolving the affected symbols.
#: Codemap-py query commands, with their fixed flags, issued once for every module in the batch.
PER_MODULE_QUERIES: tuple[tuple[str, ...], ...] = (
    ("rdeps",),  # importer count → risk tier
    ("mock-rdeps",),
    ("uncovered", "--top", "20"),
    ("xrefs", "--broken"),
    ("undocumented",),
)


def build_batch_request(modules: list[str]) -> list[dict[str, object]]:
    """Assemble the ordered batch request: one ``central`` plus five queries per module.

    Args:
        modules: Dotted module names derived from the diff (possibly empty).

    Returns:
        List of ``{"cmd": ..., "args": [...]}`` items in codemap-py query batch order.

    Examples:
        >>> req = build_batch_request(["pkg.mod"])
        >>> req[0]
        {'cmd': 'central', 'args': ['--top', '5']}
        >>> len(req)
        6
        >>> req[1]
        {'cmd': 'rdeps', 'args': ['pkg.mod']}
        >>> req[3]["args"]
        ['--top', '20', 'pkg.mod']
        >>> build_batch_request([])
        [{'cmd': 'central', 'args': ['--top', '5']}]
    """
    items: list[dict[str, object]] = [{"cmd": "central", "args": ["--top", "5"]}]
    for mod in modules:
        for cmd, *flags in PER_MODULE_QUERIES:
            args = [*flags, mod] if cmd == "uncovered" else [mod, *flags]
            items.append({"cmd": cmd, "args": args})
    return items


def build_filtered_request(modules: list[str], queries: list[str]) -> list[dict[str, object]]:
    """Assemble a batch request restricted to the named per-module query families.

    The ``central`` baseline item is deliberately omitted — a caller passing an
    explicit query list asked for exactly those queries.

    Args:
        modules: Dotted module names supplied by the caller.
        queries: Per-module query family names (``cmd`` values from
            :data:`PER_MODULE_QUERIES`).

    Returns:
        List of ``{"cmd": ..., "args": [...]}`` items in codemap-py query batch order.

    Raises:
        ValueError: If any name in ``queries`` is not a known query family.

    Examples:
        >>> build_filtered_request(["pkg.mod"], ["rdeps"])
        [{'cmd': 'rdeps', 'args': ['pkg.mod']}]
        >>> build_filtered_request([], ["rdeps"])
        []
        >>> build_filtered_request(["pkg.mod"], ["bogus"])
        Traceback (most recent call last):
        ...
        ValueError: unknown query family: bogus
    """
    known = {spec[0]: spec for spec in PER_MODULE_QUERIES}
    for name in queries:
        if name not in known:
            raise ValueError(f"unknown query family: {name}")
    items: list[dict[str, object]] = []
    for mod in modules:
        for name in queries:
            cmd, *flags = known[name]
            args = [*flags, mod] if cmd == "uncovered" else [mod, *flags]
            items.append({"cmd": cmd, "args": args})
    return items


def derive_scoped_modules(files: str, repository: Path) -> list[str]:
    """Map newline-separated scoped Python paths to unique modules and warn about dropped coverage."""
    root = repository.resolve()
    modules: list[str] = []
    for file in files.splitlines():
        if not file:
            continue
        normalized = Path(file.replace("\\", "/"))
        try:
            if PureWindowsPath(file).is_absolute() and not normalized.is_absolute():
                raise ValueError("foreign absolute path")
            relative = (root / normalized).resolve().relative_to(root)
            module = derive_module_from_path(relative.as_posix())
            if relative.suffix != ".py" or not is_valid_module(module):
                raise ValueError("not a Python module path")
        except ValueError as exc:
            print(f"build_codemap_batch: dropped scoped file {file!r}: {exc}", file=sys.stderr)
            continue
        if module not in modules:
            modules.append(module)
    return modules


def _publish_batch(output: Path, request: list[dict[str, object]]) -> None:
    """Atomically replace the batch without extending a potentially full-length filename."""
    _refuse_foreign_destination(output)
    handle = tempfile.NamedTemporaryFile(dir=output.parent, delete=False)
    staged = Path(handle.name)
    try:
        with handle:
            handle.write((json.dumps(request) + "\n").encode("utf-8"))
        staged.replace(output)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    """Derive changed modules, write the batch request JSON, print the module list.

    Args:
        argv: Optional argv override (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` on success; ``1`` when the output-path argument is missing, lies outside the run directory or cannot
        be written. A link at the output path is replaced, never written through.

    No doctest — writes a file and shells out to git; covered by pytest with monkeypatch.
    """
    parser = argparse.ArgumentParser(
        prog="build_codemap_batch.py",
        description="Build the review pre-flight codemap-py query batch request for changed modules.",
    )
    # nargs="?" (not a plain required positional) so a missing path returns exit 1 — argparse's
    # own missing-required exit is 2, but callers and tests rely on the legacy exit-1 contract.
    parser.add_argument("out_json", nargs="?", help="Output path for the batch request JSON.")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--modules",
        help="Space-separated dotted module names; skips git-diff derivation.",
    )
    scope.add_argument("--files", help="Newline-separated scoped Python file paths; skips git-diff derivation.")
    parser.add_argument("--repository", type=Path, default=Path.cwd(), help="Repository root for --files paths.")
    parser.add_argument(
        "--queries",
        help="Comma-separated per-module query families; omits the central baseline item.",
    )
    args = parser.parse_args(argv)
    if args.out_json is None:
        print("usage: build_codemap_batch.py <out.json> [--modules ...] [--queries ...]", file=sys.stderr)
        return 1
    if args.modules is not None:
        modules = args.modules.split()
    elif args.files is not None:
        modules = derive_scoped_modules(args.files, args.repository)
    else:
        modules = derive_modules_from_diff(_git_diff_files(), limit=FALLBACK_LIMIT)
    # Argument-injection guard: reject anything that isn't a plain dotted Python
    # identifier before it reaches a codemap-py query batch argv position.
    modules = [m for m in modules if is_valid_module(m)]
    if args.queries is not None:
        try:
            request = build_filtered_request(modules, args.queries.split(","))
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    else:
        request = build_batch_request(modules)
    try:
        # tempfile normalizes its directory lexically. Resolve links before any parent segments, keeping the leaf.
        output = Path(args.out_json)
        output = physical_path(output.parent) / output.name
        if not within_run_directory(str(output)):
            print(f"build_codemap_batch: output path outside the run directory: {args.out_json}", file=sys.stderr)
            return 1
        _publish_batch(output, request)
    except OSError as exc:
        print(f"build_codemap_batch: cannot write {args.out_json}: {exc.strerror or exc}", file=sys.stderr)
        return 1
    print(" ".join(modules))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    raise SystemExit(main())
