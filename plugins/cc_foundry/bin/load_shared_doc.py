#!/usr/bin/env python3
"""load_shared_doc.py — resolve a plugin's shared-doc dir and emit one file from it.

Collapses the two-line skill idiom

.. code-block:: bash

    _FS=$(python "$ROOT/bin/resolve_shared_path.py" foundry skills/_shared 2>/dev/null \
        || echo "plugins/cc_foundry/skills/_shared")
    cat "$_FS/file-handoff-protocol.md"

into a single call. Resolution is **not** reimplemented here — the cascade is
imported from :mod:`resolve_shared_path` so the two can never drift. That
cascade already ends in a source-tree tier, which is what the inline ``|| echo``
fallback provided; its "using source-tree fallback" stderr note is suppressed
here because every call site passed ``2>/dev/null``.

Dropping the ``$(...)`` capture is also why this is preferred inside spawned-agent
prompts: command substitution triggers a "Contains expansion" permission prompt,
a bare ``python ...`` invocation does not.

Failure behaviour: a ``! BREAKING`` line on stdout and exit 1 — where the inline
form leaked a raw ``cat: No such file or directory`` to stderr with the same
non-zero exit.
Only the literal bootstrap token is rendered to the validated owning root;
documents without that token remain byte-identical.

``--optional`` is for a doc whose absence the caller already tolerates (the Codex
pre-pass: the step is skipped when its instructions are not installed). A missing
plugin, directory or file then prints one ``⚠ WARNING: … — skipping`` line on stdout
and exits 0 with no doc output, the warn-and-skip the inline ``[ -f ] || printf``
guard it replaces gave. Argument errors still exit 2: they are caller bugs.

Usage:
    PLUGIN_ROOT=$(python "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry) || exit $?; export PLUGIN_ROOT
    python "$PLUGIN_ROOT/bin/load_shared_doc.py" [--optional] <plugin> <subdir> <file.md>

Arguments:
    plugin  Plugin short-name (e.g. ``foundry``, ``oss``) — no ``cc_`` prefix.
    subdir  Subdir under the plugin install (e.g. ``skills/_shared``).
    file    File name inside that subdirectory (plain name; no path separators).

Exit codes:
    0  Success — file content written to stdout (or, with ``--optional``, a doc was missing and a warning printed)
    1  Subdirectory or file not found (never with ``--optional``)
    2  Argument error
"""  # noqa: W505 - the guarded bootstrap command is intentionally one physical line

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from load_mode import validate_file_name
from render_plugin_root import render_file
from resolve_plugin_root import _calibration_root
from resolve_shared_path import _validate_plugin, _validate_subdir
from resolve_shared_path import resolve as resolve_shared

#: Tier value that the shared-path resolver returns when nothing was found.
_NOT_FOUND_TIER = -1


def locate(plugin: str, subdir: str) -> Path | None:
    """Use only the bound source directory during calibration and the shared-path cascade otherwise.

    Args:
        plugin: Plugin short-name (already validated).
        subdir: Subdir under the plugin install.

    Returns:
        The resolved directory, or ``None`` when even the source-tree tier misses.

    Examples:
        >>> locate("__nonexistent__", "skills/_shared") is None
        True
    """
    calibration = _calibration_root(plugin)
    if calibration is not None:
        directory = calibration / subdir
        return directory if directory.is_dir() and directory.resolve().is_relative_to(calibration) else None
    path, tier = resolve_shared(plugin, subdir)
    return None if tier == _NOT_FOUND_TIER else Path(path)


def _build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser.

    Returns:
        Configured :class:`argparse.ArgumentParser`.

    Examples:
        >>> _build_parser().parse_args(["foundry", "skills/_shared", "file-handoff-protocol.md"]).plugin
        'foundry'
        >>> _build_parser().parse_args(["--optional", "foundry", "skills/_shared", "x.md"]).optional
        True
    """
    parser = argparse.ArgumentParser(
        prog="load_shared_doc",
        description="Resolve a plugin's shared-doc dir and emit one file from it.",
    )
    parser.add_argument("plugin", help="Plugin short-name (e.g. foundry, oss).")
    parser.add_argument("subdir", help="Subdir under the plugin install (e.g. skills/_shared).")
    parser.add_argument("file", help="File name inside that subdirectory (plain name).")
    parser.add_argument(
        "--optional",
        action="store_true",
        help="Missing plugin, subdir or file prints one warning line and exits 0 instead of failing.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Optional argv override (defaults to ``sys.argv[1:]``).

    Returns:
        Process exit code (0 success or optional skip, 1 not found, 2 argument error).
    """
    args = _build_parser().parse_args(argv)

    try:
        _validate_plugin(args.plugin)
        _validate_subdir(args.subdir)
        validate_file_name(args.file)
    except ValueError as exc:
        print(f"load_shared_doc: {exc}", file=sys.stderr)
        return 2

    try:
        resolved = locate(args.plugin, args.subdir)
    except ValueError as exc:
        print(f"load_shared_doc: {exc}", file=sys.stderr)
        return 1
    if resolved is None:
        if args.optional:
            print(f"⚠ WARNING: {args.plugin}/{args.subdir} not found — skipping {args.file}")
            return 0
        print(f"! BREAKING: {args.plugin}/{args.subdir} not found — re-install the {args.plugin} plugin")
        return 1

    target = resolved / args.file
    if not target.is_file():
        if args.optional:
            print(f"⚠ WARNING: {args.file} not found at {target.parent.as_posix()} — skipping")
            return 0
        print(f"! BREAKING: {args.file} not found in {target.parent.as_posix()} — re-install the {args.plugin} plugin")
        return 1

    try:
        content = render_file(target, plugin_name=args.plugin)
    except (OSError, ValueError) as exc:
        print(f"! BREAKING: {exc} — re-install the {args.plugin} plugin")
        return 1
    sys.stdout.buffer.write(content)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
