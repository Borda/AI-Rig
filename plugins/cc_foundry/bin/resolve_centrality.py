#!/usr/bin/env python
"""resolve_centrality.py — turn ``codemap-py query central`` output into a centrality map plus a file→canonical-module
resolver for oss:resolve Step 8 Phase 3 and for the oss:review / oss:resolve structural-context pre-flight.

Phase 3 orders whole worktree groups most-central-first (see
``merge_specialist_batch.order_plan``). That needs two things keyed the **same** way:

1. a ``{module: rdep_count}`` centrality map, and
2. each plan item's module name — and it must equal a key in (1) or the lookup
   silently scores 0.

The earlier approach derived the plan module with a hand-rolled
``sed 's|^src/||; s|/|.|g; s|\\.py$||'`` while the map was keyed by codemap's own
``name``. The two disagree — notably ``pkg/__init__.py`` becomes ``pkg.__init__``
by sed but ``pkg`` in codemap — so package-init items never matched and were
mis-ordered with no error. This helper removes the divergence: both the map and
the per-file resolution come from the **one** ``codemap-py query central`` payload, which
carries ``name``, ``path`` and ``rdep_count`` per module. Files are matched to
modules by path suffix (robust to a scan-root prefix on the index path), so the
returned module name is always a real centrality key.

Usage:
    codemap-py query central --top 100000 | resolve_centrality.py --files a.py,b/c.py
    codemap-py query central --top 100000 | resolve_centrality.py --files a.py --modules-only
    STAMP=$(resolve_centrality.py --map-dir DIR --index FILE --files a.py,b/c.py --check) \
        || codemap-py query central --top 100000 \
        | resolve_centrality.py --map-dir DIR --index FILE --files a.py,b/c.py --stamp "$STAMP"

Output (stdout, JSON):
    {"centrality": {name: rdep_count, ...},
     "file_module": {file: name_or_empty, ...}}

With ``--modules-only``: one canonical module name per line instead of JSON, in
input-file order, de-duplicated, unresolved files omitted. That is the form the
per-module query loops in ``review/modes/codemap-context.md`` and ``resolve/SKILL.md``
consume — they used to re-derive names with the very ``sed`` transform this module
exists to replace.

Map directory (oss:resolve Step 8): ``--map-dir DIR --index FILE`` keeps the maps of one run on disk, so the callers
no longer carry the reuse decision as inline shell.

* **Validate** (``--validate-map-dir DIR``, no stdin): require an ordinary directory before the prescan writes
  any run files, including its empty fallback when the query fails.
* **Build** (stdin = the central payload, ``--stamp`` = the index stamp taken before the query ran): writes
  ``DIR/codemap-maps.json`` (the JSON above) and the index stamp followed by the map's SHA-256 on separate lines
  in ``DIR/codemap-maps.stamp``. A missing or mismatched digest requires a rebuild. The index stamp
  must come from before the query: a rescan that replaces the index while the query reads it then leaves maps of the
  old index under the old stamp, which the next check refuses; a stamp taken after the query would vouch for maps the
  new index never produced. A payload that is not a JSON object leaves an empty map file and still writes the
  stamp, exit 0: the map is a soft feature, and an empty file is the state the later consumers already read as "no
  maps" (``-s`` tests, ``jq --slurpfile``). Both files are replaced atomically.
* **Check** (``--check``, no stdin): exit 0, printing nothing, only when the saved stamp equals the current stamp of
  ``--index`` (never for a missing index) and the saved map is complete: a ``centrality`` object, a ``file_module``
  object with every ``--files`` entry as a key, and every module named there present in ``centrality``. Otherwise exit
  1 and print the current stamp (an empty line for a missing index), which the caller passes to the rebuild as
  ``--stamp``.

The stamp is ``<resolved posix path of the index>:<size>:<mtime in ns>``, so a rescanned index invalidates it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

#: Module names safe to hand to an unquoted shell word-split loop (``for m in $(... --modules-only)``): no whitespace,
#: glob or shell metacharacters, and no leading ``-`` that a downstream CLI would read as an option. A name outside this
#: shape comes from an unusual repo path and is dropped rather than risk splitting, globbing or option injection.
_SAFE_MODULE_NAME_RE = re.compile(r"[\w.][\w.-]*")
#: Upper bound on the ``codemap-py query central`` payload read from stdin, in characters.
_MAX_STDIN_CHARS = 64 * 1024 * 1024
#: File names inside ``--map-dir``. The resolve mode files and their observability baseline name both artifacts.
MAPS_FILE = "codemap-maps.json"
STAMP_FILE = "codemap-maps.stamp"


def match_module(file: str, paths: list[tuple[str, str]]) -> str | None:
    """Resolve one repo-relative file path to its canonical codemap module name.

    Matches ``file`` against each module ``path`` by suffix so a scan-root prefix on
    the index path (e.g. ``project-master/src/pkg/mod.py`` vs ``src/pkg/mod.py``) still
    matches. When several modules match, the one with the longest path wins (most
    specific). Comparison is on ``/``-posix paths as given — callers pass repo-relative
    strings on both sides.

    Args:
        file: Repo-relative file path of the edited item (e.g. ``"src/pkg/auth.py"``).
        paths: ``(name, path)`` pairs for every indexed module.

    Returns:
        The matching module ``name``, or None when nothing matches (non-Python file,
        or a path the index does not know).

    Examples:
        >>> mods = [("pkg", "src/pkg/__init__.py"), ("pkg.auth", "src/pkg/auth.py")]
        >>> match_module("src/pkg/auth.py", mods)
        'pkg.auth'
        >>> match_module("src/pkg/__init__.py", mods)
        'pkg'
        >>> match_module("proj-main/src/pkg/auth.py", mods)  # index path has no prefix
        'pkg.auth'
        >>> match_module("src/pkg/auth.py", [("pkg", "a/b/src/pkg/auth.py")])  # prefix on index side
        'pkg'
        >>> match_module("README.md", mods) is None
        True
    """
    best_name: str | None = None
    best_len = -1
    for name, path in paths:
        if path == file or path.endswith("/" + file) or file.endswith("/" + path):
            if len(path) > best_len:
                best_name, best_len = name, len(path)
    return best_name


def _rdep_count(module: dict[str, object]) -> int:
    """Read ``rdep_count`` as an int; a missing or malformed value counts as 0 (ordered last)."""
    try:
        return int(module.get("rdep_count") or 0)  # type: ignore[call-overload]
    except (TypeError, ValueError, OverflowError):
        return 0


def build_maps(central: dict[str, object], files: list[str]) -> dict[str, object]:
    """Build the centrality map and the file→module resolution from a central payload.

    Args:
        central: Parsed ``codemap-py query central`` output containing entries with
            ``name``, ``rdep_count``, and ``path`` fields.
        files: Repo-relative file paths to resolve to module names.

    Returns:
        ``{"centrality": {name: rdep_count}, "file_module": {file: name_or_empty}}``.
        Unresolved files map to ``""`` (scored 0 downstream, ordered last).

    Examples:
        >>> payload = {"central": [{"name": "pkg.auth", "rdep_count": 9, "path": "src/pkg/auth.py"}]}
        >>> build_maps(payload, ["src/pkg/auth.py", "docs/x.md"])
        {'centrality': {'pkg.auth': 9}, 'file_module': {'src/pkg/auth.py': 'pkg.auth', 'docs/x.md': ''}}
        >>> build_maps({"central": [{"rdep_count": 3}, "junk", {"name": "pkg.a", "rdep_count": None}]}, [])
        {'centrality': {'pkg.a': 0}, 'file_module': {}}
    """
    raw = central.get("central") if isinstance(central, dict) else None
    modules = [m for m in raw if isinstance(m, dict) and "name" in m] if isinstance(raw, list) else []
    centrality = {str(m["name"]): _rdep_count(m) for m in modules}
    paths = [(str(m["name"]), str(m.get("path", ""))) for m in modules if m.get("path")]
    file_module = {f: (match_module(f, paths) or "") for f in files}
    return {"centrality": centrality, "file_module": file_module}


def ordered_modules(maps: dict[str, object]) -> list[str]:
    """Return the resolved module names in input order, de-duplicated, blanks dropped.

    Args:
        maps: A :func:`build_maps` result.

    Returns:
        Canonical module names for the files that resolved to one. A file the index
        does not know (new file, non-Python) contributes nothing rather than a
        guessed name — querying a name the index never had is a guaranteed error. A name that is not shell-word-safe
        (whitespace, glob or shell metacharacters, leading ``-``) is dropped for the same reason: callers split this
        output with an unquoted ``$(...)``.

    Examples:
        >>> ordered_modules({"file_module": {"a.py": "pkg.a", "b.py": "", "c.py": "pkg.a"}})
        ['pkg.a']
        >>> ordered_modules({"file_module": {"z.py": "pkg.z", "a.py": "pkg.a"}})
        ['pkg.z', 'pkg.a']
        >>> ordered_modules({"file_module": {"a.py": "my pkg", "b.py": "*", "c.py": "-x", "d.py": "ok-pkg.d"}})
        ['ok-pkg.d']
    """
    seen: dict[str, None] = {}
    file_module = maps.get("file_module", {})
    for name in file_module.values() if isinstance(file_module, dict) else []:
        if name and _SAFE_MODULE_NAME_RE.fullmatch(str(name)):
            seen.setdefault(str(name), None)
    return list(seen)


def index_stamp(index: Path) -> str:
    """Identify one codemap index file as ``<resolved posix path>:<size>:<mtime in ns>``.

    A rescanned or replaced index changes the stamp, so maps built from the old one are never reused.

    Args:
        index: Path of the codemap index file.

    Returns:
        The stamp, or an empty string when ``index`` is not an existing file (an empty stamp never matches anything).

    Examples:
        >>> index_stamp(Path("/no/such/index.json"))
        ''
    """
    try:
        if not index.is_file():
            return ""
        stat = index.stat()
        return f"{index.resolve().as_posix()}:{stat.st_size}:{stat.st_mtime_ns}"
    except OSError:
        return ""


def _validate_map_dir(directory: Path) -> None:
    """Require a real run directory before accessing cache files, including on Windows junctions."""
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError(f"{directory} is not an ordinary cache directory")


def _atomic_write(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` through a temporary file in its directory, so a reader never sees half a write."""
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as tmp:
            tmp_name = tmp.name
            tmp.write(text)
        os.replace(tmp_name, path)
    except OSError:
        if tmp_name:
            Path(tmp_name).unlink(missing_ok=True)
        raise


def _read_cache_file(path: Path) -> bytes:
    """Read only regular files, including when a pipe replaces the entry between inspection and open."""
    if not stat.S_ISREG(path.lstat().st_mode):
        raise OSError(f"{path} is not a regular cache file")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{path} changed while opening")
        return handle.read()


def maps_are_current(map_dir: Path, index: Path, files: list[str]) -> bool:
    """Tell whether the maps saved in ``map_dir`` still describe ``files`` for the current ``index``.

    Args:
        map_dir: Directory holding :data:`MAPS_FILE` and :data:`STAMP_FILE`.
        index: Codemap index file the maps were built from.
        files: Repo-relative files the caller needs resolved; empty entries are ignored.

    Returns:
        True only when the saved stamp equals the current non-empty stamp of ``index`` and the saved map is complete
        (see :func:`_complete_maps`) with every file as a ``file_module`` key. Anything missing, unreadable or
        malformed reads as not current.

    Examples:
        >>> maps_are_current(Path("/no/such/dir"), Path("/no/such/index.json"), [])
        False
    """
    stamp = index_stamp(index)
    if not stamp:
        return False
    try:
        _validate_map_dir(map_dir)
        saved, digest = _read_cache_file(map_dir / STAMP_FILE).decode("utf-8").splitlines()
        if saved != stamp:
            return False
        payload = _read_cache_file(map_dir / MAPS_FILE)
        if hashlib.sha256(payload).hexdigest() != digest:
            return False
        maps = json.loads(payload.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    known = _complete_maps(maps)
    return known is not None and {f for f in files if f} <= known


def _complete_maps(maps: object) -> set[str] | None:
    """Return the files a saved map resolves, or None when the map lacks what Phase 2 and Phase 3 read from it.

    Args:
        maps: Decoded :data:`MAPS_FILE` content.

    Returns:
        The ``file_module`` keys, when ``centrality`` is an object of non-negative integer module counts,
        ``file_module`` maps files to module names, and every non-empty module name there is a ``centrality`` key;
        otherwise None.

    Examples:
        >>> sorted(_complete_maps({"centrality": {"a": 1}, "file_module": {"a.py": "a", "b.md": ""}}))
        ['a.py', 'b.md']
        >>> _complete_maps({"file_module": {"a.py": "a"}}) is None
        True
        >>> _complete_maps({"centrality": {}, "file_module": {"a.py": "a"}}) is None
        True
        >>> _complete_maps({"centrality": {"a": None}, "file_module": {"a.py": "a"}}) is None
        True
    """
    centrality = maps.get("centrality") if isinstance(maps, dict) else None
    file_module = maps.get("file_module") if isinstance(maps, dict) else None
    if not isinstance(centrality, dict) or not isinstance(file_module, dict):
        return None
    if not all(isinstance(count, int) and not isinstance(count, bool) and count >= 0 for count in centrality.values()):
        return None
    names = file_module.values()
    if not all(isinstance(name, str) and (not name or name in centrality) for name in names):
        return None
    return set(file_module)


def write_maps(map_dir: Path, stamp: str, central: dict[str, object] | None, files: list[str]) -> None:
    """Save the maps for ``central`` and the index stamp taken before the query in ``map_dir``.

    Args:
        map_dir: Existing directory that receives :data:`MAPS_FILE` and :data:`STAMP_FILE`.
        stamp: :func:`index_stamp` of the index, taken before ``codemap-py query central`` read it. A stamp taken now
            could describe an index that replaced the one the payload came from.
        central: Parsed ``codemap-py query central`` payload, or None when it was unusable: the map file is then left
            empty (the "no maps" state the consumers already read), and the stamp is still written.
        files: Repo-relative files to resolve.

    Raises:
        OSError: If a file cannot be written.
    """
    _validate_map_dir(map_dir)
    payload = "" if central is None else json.dumps(build_maps(central, files)) + "\n"
    # Bind this build's bytes, never bytes read back after a competing writer could have replaced them.
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    _atomic_write(map_dir / MAPS_FILE, payload)
    _atomic_write(map_dir / STAMP_FILE, f"{stamp.splitlines()[0] if stamp else ''}\n{digest}\n")


def _read_central() -> dict[str, object] | None:
    """Read the central payload from stdin; None unless it is a JSON object holding a ``central`` list.

    A query that failed can still print a JSON object such as ``{"error": ...}``; only the real payload shape counts as
    an answer, so an error object is never stamped as a current map.
    """
    payload = sys.stdin.read(_MAX_STDIN_CHARS + 1)
    try:
        central = json.loads(payload) if len(payload) <= _MAX_STDIN_CHARS else None
    except (json.JSONDecodeError, ValueError, RecursionError):
        return None
    return central if isinstance(central, dict) and isinstance(central.get("central"), list) else None


def _path_argument(raw: str) -> Path:
    """Parse a path option that must name something: an empty value would silently mean the current directory."""
    if not raw:
        raise argparse.ArgumentTypeError("expected a non-empty path")
    return Path(raw)


def _build_parser() -> argparse.ArgumentParser:
    """Build the command line; ``--map-dir`` selects the on-disk mode, ``--check`` its reuse test."""
    # Argparse can emit the Unicode description before any module names are printed.
    parser = argparse.ArgumentParser(prog="resolve_centrality.py", description=__doc__)
    parser.add_argument("--files", default="", help="Comma-separated repo-relative file paths to resolve.")
    parser.add_argument(
        "--modules-only",
        action="store_true",
        help="Print one canonical module name per line instead of the JSON maps.",
    )
    directories = parser.add_mutually_exclusive_group()
    directories.add_argument(
        "--validate-map-dir", type=_path_argument, help="Check the run directory before prescan writes."
    )
    directories.add_argument(
        "--map-dir",
        type=_path_argument,
        help=f"Save the maps as {MAPS_FILE} and their index stamp as {STAMP_FILE} in this existing directory.",
    )
    parser.add_argument(
        "--index", type=_path_argument, help="With --map-dir: the codemap index file the maps are stamped with."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="With --map-dir: read no stdin; exit 0 when the saved maps are current for --index and --files, else"
        " print the current index stamp and exit 1.",
    )
    parser.add_argument(
        "--stamp",
        help="With --map-dir, building: the index stamp --check printed before the query ran; saved as the maps' stamp.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point — read central JSON from stdin, print maps as JSON or module lines, or keep them in a directory.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Exit code 0 on success; 1 when stdin is not a valid central JSON object or exceeds the size cap (with
        ``--map-dir`` that case still exits 0 and leaves an empty map), when ``--check`` finds the maps not current
        (it then prints the current index stamp), or when ``--map-dir`` cannot be written; 2 on an argument error.

    Examples:
        No doctest — reads stdin; covered by pytest with monkeypatch/capsys.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.map_dir is None and (args.index is not None or args.check):
        parser.error("--index and --check need --map-dir")
    if args.map_dir is not None and (args.index is None or args.modules_only):
        parser.error("--map-dir needs --index and cannot be combined with --modules-only")
    if (args.stamp is not None) != (args.map_dir is not None and not args.check):
        parser.error("--stamp is required to build with --map-dir, and accepted nowhere else")

    if args.validate_map_dir is not None:
        try:
            _validate_map_dir(args.validate_map_dir)
        except OSError as exc:
            print(f"resolve_centrality: {exc}", file=sys.stderr)
            return 1
        return 0

    files = [f for f in args.files.split(",") if f]
    if args.check:
        if maps_are_current(args.map_dir, args.index, files):
            return 0
        print(index_stamp(args.index))
        return 1

    central = _read_central()
    if args.map_dir is not None:
        try:
            write_maps(args.map_dir, args.stamp, central, files)
        except OSError as exc:
            print(f"resolve_centrality: cannot write the maps in {args.map_dir}: {exc}", file=sys.stderr)
            return 1
        return 0
    if central is None:
        return 1

    maps = build_maps(central, files)
    if args.modules_only:
        for name in ordered_modules(maps):
            print(name)
        return 0
    print(json.dumps(maps))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
