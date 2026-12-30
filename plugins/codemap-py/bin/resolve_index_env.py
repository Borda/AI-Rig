#!/usr/bin/env python
"""resolve_index_env.py — resolve codemap PROJ + INDEX and write to temp files.

Calls ``bin/resolve_proj_index.py``, reads PROJ (line 1) and INDEX (line 2),
and writes each to ``<tmpdir>/${prefix}-resolve-{proj,index}`` for the
caller to read back with ``cat`` — avoids the ``eval "$(...)"`` anti-pattern.

``CLAUDE_PLUGIN_ROOT`` is validated before use — it must resolve to the exact directory
this script itself runs from — to prevent arbitrary subprocess execution. ``TMPDIR`` is
only honoured when absolute and owned by the current user.

Usage:
    export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
    _CM_PROJ=$(git rev-parse --show-toplevel | xargs basename)
    python "${CLAUDE_PLUGIN_ROOT:-plugins/codemap-py}/bin/resolve_index_env.py" \\
        --output-prefix "codemap-${_CM_PROJ}"
    IFS= read -r PROJ < "${TMPDIR:-/tmp}/codemap-${_CM_PROJ}-resolve-proj-${CSID}" 2>/dev/null || PROJ=""
    IFS= read -r INDEX < "${TMPDIR:-/tmp}/codemap-${_CM_PROJ}-resolve-index-${CSID}" 2>/dev/null || INDEX=""

    python "${CLAUDE_PLUGIN_ROOT:-plugins/codemap-py}/bin/resolve_index_env.py" --check-exists
    # exit 1 when INDEX file missing; temp files still written for diagnostics
    # (uses default prefix "codemap"; prefer ``--output-prefix`` for concurrent safety)

    python "${CLAUDE_PLUGIN_ROOT:-plugins/codemap-py}/bin/resolve_index_env.py" --require-python
    # exit 1 when the project holds no .py/.pyi file the scanner would visit; writes nothing

Flags:
    --require-python     only check that the project holds Python sources; write no temp files.
    --check-exists       verify INDEX file exists; exit 1 with stderr message if missing.
    --output-prefix STR  prefix for temp file names (default: "codemap"); must match
                         [a-zA-Z0-9_.-]+, not "."/".." (no path separators). Use
                         "codemap-${_CM_PROJ}" to scope per-project and avoid concurrent
                         collisions.

Exit codes:
    0 — success (PROJ + INDEX written to temp files)
    1 — no Python source (``--require-python``), resolver produced no output, or (with ``--check-exists``)
        INDEX file missing (temp files still written so caller can read PROJ for diagnostics)
    2 — unknown flag
    3 — unsafe CLAUDE_PLUGIN_ROOT or ``--output-prefix`` (validation failure)
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from codemap_py._process import run_text  # noqa: E402
from codemap_py.scanner.discovery import _is_python_source, _python_subdirs, find_root  # noqa: E402
from codemap_py.scanner.exclusions import SKIP_DIRS  # noqa: E402

# Isolated Python omits the plugin directory from the module search path.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _sentinel_io import (  # noqa: E402
    _entry_identity,
    check_session_directory,
    physical_path,
    sentinel_dir,
    write_private_text,
)

#: Program name used as the argparse ``prog`` and as the prefix of this script's stderr messages.
_SCRIPT_NAME = "resolve_index_env"

#: ``--output-prefix`` must be a single bare token — no path separators — blocking traversal
#: out of TMPDIR (CWE-22). A leading/trailing dot-run is still rejected via the
#: fullmatch below (no bare "." or ".." token), but an embedded "." is legitimate (project
#: basenames like "Borda.local", "site.com" are common).
_VALID_OUTPUT_PREFIX_RE = re.compile(r"(?!\.\.?$)[a-zA-Z0-9_.-]+")


def _own_plugin_root() -> Path:
    """Return the resolved plugin root this script is itself running from (``bin/..``).

    Used as the sole trust anchor for :func:`_validate_plugin_root` — a caller-supplied
    ``CLAUDE_PLUGIN_ROOT`` is safe only if it names the very directory tree this script
    already lives in, whether that is the installed cache path or the source tree.

    Returns:
        Resolved absolute path two levels above this file (``<plugin_root>/bin/<this file>``).
    """
    return Path(__file__).resolve().parent.parent


def _validate_plugin_root(plugin_root: str) -> str:
    """Validate ``CLAUDE_PLUGIN_ROOT`` before it is used to build a subprocess path.

    An attacker-controlled ``CLAUDE_PLUGIN_ROOT`` would otherwise let
    :func:`_run_resolver` execute an arbitrary ``resolve_proj_index.py``. A regex
    on the raw, unnormalized string cannot express containment (``..`` segments are never
    collapsed) and previously both rejected the real installed path (after the
    ``codemap`` -> ``codemap-py`` rename) and accepted attacker-chosen directories whose
    path merely *looked* right. Containment is instead checked directly: the value must
    resolve to the exact directory this script itself runs from (see :func:`_own_plugin_root`).

    Args:
        plugin_root: Raw value read from ``$CLAUDE_PLUGIN_ROOT``.

    Returns:
        The validated ``plugin_root`` unchanged.

    Raises:
        ValueError: if ``plugin_root`` is empty, relative, unresolvable, or does not
            resolve to this script's own plugin root.

    Examples:
        >>> str(_validate_plugin_root(str(_own_plugin_root()))) == str(_own_plugin_root())
        True
        >>> _validate_plugin_root("/opt/evil")
        Traceback (most recent call last):
        ValueError: CLAUDE_PLUGIN_ROOT is not a safe path: '/opt/evil'
        >>> _validate_plugin_root("relative/path")
        Traceback (most recent call last):
        ValueError: CLAUDE_PLUGIN_ROOT is not a safe path: 'relative/path'
    """
    if not plugin_root or not os.path.isabs(plugin_root):
        raise ValueError(f"CLAUDE_PLUGIN_ROOT is not a safe path: {plugin_root!r}")
    try:
        resolved = Path(plugin_root).resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"CLAUDE_PLUGIN_ROOT is not a safe path: {plugin_root!r}") from exc
    if resolved != _own_plugin_root():
        raise ValueError(f"CLAUDE_PLUGIN_ROOT is not a safe path: {plugin_root!r}")
    return plugin_root


def _resolve_plugin_root() -> str:
    """Read and validate ``CLAUDE_PLUGIN_ROOT``, falling back to this script's own plugin root.

    The unset/empty default is :func:`_own_plugin_root`, never a working-directory-relative
    ``plugins/codemap-py``: the latter would run whatever ``resolve_proj_index.py`` the current
    directory (possibly an untrusted repository) ships. Any explicitly set value must pass
    :func:`_validate_plugin_root`.

    Returns:
        A validated, safe plugin-root path string.

    Raises:
        ValueError: if ``CLAUDE_PLUGIN_ROOT`` is set to an unsafe value.

    Examples:
        >>> import os
        >>> _ = os.environ.pop("CLAUDE_PLUGIN_ROOT", None)
        >>> _resolve_plugin_root() == str(_own_plugin_root())
        True
    """
    raw = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if raw is None or raw == "":
        return str(_own_plugin_root())
    return _validate_plugin_root(raw)


def _resolve_csid() -> str:
    """Return the session-scope suffix for written temp filenames.

    Caller exports ``CSID`` (bash ``export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"``);
    read fresh on every call (not cached at import time) so tests can monkeypatch
    ``os.environ`` per-case. Degrades to ``"shared"`` when the caller forgot the
    export (accepted residual collision scope, WS3 lint flags the caller) and when the
    value is not a plain filename component: ``../..`` or a value with a separator would
    move the sentinel write out of the temp dir, so it is replaced with a stderr warning.

    Returns:
        ``CSID`` env value, else ``CLAUDE_CODE_SESSION_ID``, else ``"shared"``.

    Examples:
        >>> import os
        >>> _ = os.environ.pop("CSID", None); _ = os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        >>> _resolve_csid()
        'shared'
        >>> os.environ["CSID"] = "8f3a-1c.x_9"
        >>> _resolve_csid()
        '8f3a-1c.x_9'
        >>> _ = os.environ.pop("CSID")
    """
    raw = os.environ.get("CSID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or "shared"
    if _VALID_OUTPUT_PREFIX_RE.fullmatch(raw):
        return raw
    print(f"resolve_index_env: CSID is not a plain filename component — using 'shared': {raw!r}", file=sys.stderr)
    return "shared"


def _tmpdir_unsafe_reason(path: str) -> str | None:
    """Return why ``path`` is unsafe as the base for predictable sentinel names, or ``None`` when it is safe.

    Ownership alone is not enough. A directory this user owns but leaves group- or other-writable without the sticky bit
    lets another user replace a sentinel between its write and its read, and a symlink anywhere on the path that another
    user owns can be re-pointed at will. Links owned by this user or by root (``/var`` -> ``/private/var`` on macOS) are
    trusted. POSIX only: Windows reports neither meaningful mode bits nor link owners, and guards its per-user temp
    folder with the profile ACL.

    Args:
        path: Absolute candidate directory.

    Returns:
        A short reason, or ``None``.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:  # mkdtemp creates 0700
        ...     _tmpdir_unsafe_reason(d) is None
        True
    """
    if os.name == "nt" or not hasattr(os, "getuid"):
        return None
    trusted_owners = {os.getuid(), 0}
    candidate = Path(path)
    try:
        for component in (candidate, *candidate.parents):
            info = component.lstat()
            if stat.S_ISLNK(info.st_mode) and info.st_uid not in trusted_owners:
                return f"symlink {component} is owned by another user"
        info = candidate.stat()
    except OSError as exc:
        return f"cannot be inspected ({exc.strerror or exc})"
    if not stat.S_ISDIR(info.st_mode):
        return "not a directory"
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not info.st_mode & stat.S_ISVTX:
        return "group- or other-writable without the sticky bit"
    return None


def _shell_tmpdir() -> str:
    """Return the directory the skills' ``${TMPDIR:-/tmp}`` names, so Python writes where Bash reads.

    ``tempfile.gettempdir`` is not that directory on POSIX: with ``TMPDIR`` unset it honours ``TEMP`` and ``TMP``
    first, so a sentinel written there would never be read, and the shell would read an earlier run's copy instead.
    Native Windows has no ``/tmp``, so there the platform temp directory stands in for it.

    Examples:
        >>> import os, tempfile
        >>> from unittest.mock import patch
        >>> with patch.dict(os.environ, {"TEMP": "/elsewhere"}):
        ...     _ = os.environ.pop("TMPDIR", None)
        ...     _shell_tmpdir() == (tempfile.gettempdir() if os.name == "nt" else "/tmp")
        True
    """
    return os.environ.get("TMPDIR") or (tempfile.gettempdir() if os.name == "nt" else "/tmp")  # noqa: S108


def _resolve_tmpdir() -> str:
    """Return the shell's temp directory, refusing it when another user could plant or replace files in it.

    The positive model is "write exactly where the reading block reads": the directory is :func:`_shell_tmpdir`, the
    one ``${TMPDIR:-/tmp}`` names. A ``TMPDIR`` that is relative, owned by another user, writable by others without
    the sticky bit or reached through another user's symlink (see :func:`_tmpdir_unsafe_reason`) is refused with an
    ``OSError``. Falling back to some other directory would publish fresh values where the shell never looks while it
    keeps reading whatever sits in the refused one.

    Returns:
        Absolute path to the temp directory the shell reads.

    Raises:
        OSError: ``TMPDIR`` is set but unsafe; the message names the reason and the value.

    Examples:
        >>> import os, tempfile
        >>> from unittest.mock import patch
        >>> with patch.dict(os.environ), patch.object(tempfile, "tempdir", tempfile.tempdir):
        ...     _ = os.environ.pop("TMPDIR", None)
        ...     _resolve_tmpdir() == _shell_tmpdir()
        True
    """
    tmpdir = os.environ.get("TMPDIR")
    if not tmpdir:
        return _shell_tmpdir()
    reason = None if os.path.isabs(tmpdir) else "not an absolute path"
    if reason is None and hasattr(os, "getuid"):
        try:
            if Path(tmpdir).stat().st_uid != os.getuid():
                reason = "owned by another user"
        except OSError as exc:
            reason = f"cannot be inspected ({exc.strerror or exc})"
    reason = reason or _tmpdir_unsafe_reason(tmpdir)
    if reason is None:
        return tmpdir
    raise OSError(f"TMPDIR {reason}: {tmpdir!r} — point TMPDIR at a directory only you can write, or unset it")


def _validate_output_prefix(prefix: str) -> str:
    """Validate the ``--output-prefix`` value against path traversal.

    A prefix containing ``/`` would escape ``TMPDIR``, and a bare ``.``/``..`` token would
    resolve to a directory rather than a filename prefix (CWE-22) — both rejected.
    An embedded ``.`` is otherwise accepted: the documented recipe builds the prefix from a
    project's git-root basename (``codemap-$(basename ...)``), and basenames containing a
    dot are common (this very repository's is ``Borda.local``).

    Args:
        prefix: Raw ``--output-prefix`` argument.

    Returns:
        The validated prefix unchanged.

    Raises:
        ValueError: if ``prefix`` is empty, ``.``, ``..``, or contains anything outside
            ``[a-zA-Z0-9_.-]``.

    Examples:
        >>> _validate_output_prefix("codemap-myproj")
        'codemap-myproj'
        >>> _validate_output_prefix("codemap-Borda.local")
        'codemap-Borda.local'
        >>> _validate_output_prefix("../escape")
        Traceback (most recent call last):
        ValueError: --output-prefix must match [a-zA-Z0-9_.-]+ (not '.'/'..', no path separators): '../escape'
        >>> _validate_output_prefix("..")
        Traceback (most recent call last):
        ValueError: --output-prefix must match [a-zA-Z0-9_.-]+ (not '.'/'..', no path separators): '..'
    """
    if not _VALID_OUTPUT_PREFIX_RE.fullmatch(prefix):
        raise ValueError(f"--output-prefix must match [a-zA-Z0-9_.-]+ (not '.'/'..', no path separators): {prefix!r}")
    return prefix


def parse_resolver_output(stdout: str) -> tuple[str, str]:
    """Extract PROJ (line 1) and INDEX (line 2) from resolver stdout.

    Trailing newlines on each line are stripped; lines beyond the second are ignored.
    Missing lines return empty strings — the caller treats either empty value as failure.

    Args:
        stdout: Raw stdout text from ``resolve_proj_index.py``.

    Returns:
        Tuple of ``(proj, index)`` strings; empty when the corresponding line is absent.

    Examples:
        >>> parse_resolver_output("myproj\\n/path/to/index.json\\n")
        ('myproj', '/path/to/index.json')
        >>> parse_resolver_output("only-one-line\\n")
        ('only-one-line', '')
        >>> parse_resolver_output("")
        ('', '')
        >>> parse_resolver_output("a\\nb\\nc\\nd\\n")
        ('a', 'b')
    """
    lines = stdout.splitlines()
    proj = lines[0] if len(lines) >= 1 else ""
    index = lines[1] if len(lines) >= 2 else ""
    return proj, index


def _has_python_source(root: Path) -> bool:
    """Whether *root* holds a Python file the scanner would visit, stopping at the first one.

    Uses the scanner's own directory rules: a ``.py`` inside a virtual environment or ``node_modules`` does not count.

    Examples:
        >>> with tempfile.TemporaryDirectory() as d:
        ...     vendored = Path(d) / "node_modules"
        ...     vendored.mkdir()
        ...     _ = (vendored / "gyp.py").write_text("")
        ...     before = _has_python_source(Path(d))
        ...     _ = (Path(d) / "stub.pyi").write_text("")
        ...     before, _has_python_source(Path(d))
        (False, True)
    """
    for directory, names, files in os.walk(root):
        if any(_is_python_source(name) for name in files):
            return True
        names[:] = _python_subdirs(Path(directory), names, SKIP_DIRS)
    return False


def _build_parser() -> argparse.ArgumentParser:
    """Construct the argparse parser for this script."""
    parser = argparse.ArgumentParser(
        prog=_SCRIPT_NAME,
        description="Resolve codemap PROJ + INDEX and write them to session-scoped temp files.",
        add_help=True,
    )
    parser.add_argument(
        "--require-python",
        action="store_true",
        help="Only check that the project holds .py/.pyi sources; exit 1 when it does not. Writes nothing.",
    )
    parser.add_argument(
        "--check-exists",
        action="store_true",
        help="Verify INDEX file exists; exit 1 with stderr message if missing.",
    )
    parser.add_argument(
        "--output-prefix",
        default="codemap",
        help=(
            "Prefix for temp file names (default: 'codemap'); must match [a-zA-Z0-9_.-]+, "
            "not '.'/'..' (no path separators). Use 'codemap-<proj>' to scope per-project "
            "and avoid concurrent collisions."
        ),
    )
    return parser


def _write_sentinel_file(path: Path, content: str) -> None:
    """Replace owned sentinels privately without opening existing links or pipes."""
    # The Windows directory walk would hide a planted session link from the staging writer.
    check_session_directory(path.parent, missing_ok=False)
    _publish_sentinel(sentinel_dir(path.parent) / path.name, content)


def _publish_sentinel(path: Path, content: str) -> None:
    """Stage and replace a sentinel under the parent the caller spelled, so a linked session directory is refused."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if stat.S_ISLNK(info.st_mode):
            raise OSError(f"refusing to write through symlink: {path}")
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise OSError(f"refusing to write sentinel owned by another user: {path}")
    # Publish by one atomic replace: removing the old entry first would leave the name claimable in a shared
    # directory. Stage under a short name so the writer's random suffix stays off the potentially full-length name.
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        prepared = Path(staging) / "value"
        write_private_text(prepared, content)
        os.replace(prepared, path)


def _write_temp_vars(proj: str, index: str, prefix: str = "codemap") -> None:
    """Write PROJ and INDEX to ``<tmpdir>/${prefix}-resolve-{proj,index}-${CSID}`` temp files.

    Callers read back with ``cat`` — avoids the ``eval "$(...)"`` anti-pattern. The
    ``-{_CSID}`` terminal suffix scopes the filename to the calling session, so concurrent
    sessions in the same project never collide (see module-level ``_CSID``). Temp files are
    always written (even on resolver failure) so downstream ``cat`` calls can supply their
    own ``|| echo ""`` fallback without extra conditionals. The temp directory is resolved
    via :func:`_resolve_tmpdir` (owner-checked ``TMPDIR``); each file is written via
    :func:`_publish_sentinel` (symlink-safe, ``0o600``).

    Args:
        proj: Project name string (may be empty on resolver failure or to clear stale state).
        index: Index file path string (may be empty on resolver failure or to clear stale state).
        prefix: Validated temp file name prefix (default: ``"codemap"``). Pass
            ``"codemap-<proj>"`` to scope per-project and avoid concurrent collisions.
    """
    # Pin identity checks, staging and cleanup to the same parent even if a link in TMPDIR changes.
    tmpdir = physical_path(Path(_resolve_tmpdir()))
    csid = _resolve_csid()
    for key, val in (("proj", proj), ("index", index)):
        target = tmpdir / f"{prefix}-resolve-{key}-{csid}"
        replaced = _entry_identity(target)
        try:
            _publish_sentinel(target, f"{val}\n")
        except OSError:
            # A failed write must not leave the previous project's value readable: drop it, then report the failure.
            # Only that value goes: a value another writer published at the name meanwhile has another identity and
            # stays, and an entry absent at the start leaves nothing to drop. A publication landing between this
            # comparison and the unlink can still be removed; the window is two system calls wide.
            if replaced is not None and _entry_identity(target) == replaced:
                with contextlib.suppress(OSError):
                    target.unlink(missing_ok=True)
            raise


def _run_resolver(plugin_root: str) -> str:
    """Invoke ``resolve_proj_index.py`` via subprocess and return its stdout.

    Args:
        plugin_root: Validated plugin root directory (see :func:`_validate_plugin_root`).

    Returns:
        Captured stdout text. Empty string on subprocess failure.
    """
    resolver = str(Path(plugin_root) / "bin" / "resolve_proj_index.py")
    try:
        result = run_text([sys.executable, resolver], timeout=5)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0911
    """CLI entry point - returns the process exit code.

    Always writes PROJ/INDEX to temp files before any failure exit so callers
    can read partial results for diagnostics even when the script exits non-zero.

    Args:
        argv: Argument list (defaults to ``sys.argv[1:]``).

    Returns:
        Exit code — 0 success, 1 resolver/check failure, 2 unknown flag, 3 unsafe input.
    """
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        # argparse exits 2 on unknown flags with its own stderr message.
        # Re-emit a stable, prefixed error line to match the legacy bash contract.
        if exc.code == 2:
            unknown = argv or sys.argv[1:]
            offending = next((a for a in unknown if a.startswith("-")), "")
            sys.stderr.write(f"{_SCRIPT_NAME}: unknown flag: {offending}\n")
            return 2
        return int(exc.code) if exc.code is not None else 0

    if args.require_python:
        if _has_python_source(find_root()):
            return 0
        print("! UNSUPPORTED — no .py/.pyi files: /codemap-py:rename-refs is Python-only. Stop: do not rename by hand.")
        return 1

    # ``--output-prefix`` determines the sentinel filenames, so it must validate first.
    try:
        prefix = _validate_output_prefix(args.output_prefix)
    except ValueError as exc:
        sys.stderr.write(f"{_SCRIPT_NAME}: {exc}\n")
        return 3

    # Clear any prior run's PROJ/INDEX for this prefix before validating the rest of the
    # untrusted input. Without this, a plugin-root validation failure below used to leave a
    # stale, unrelated-project's sentinel readable — the exit code is discarded by the
    # documented shell consumer, whose only liveness check is `[ -n "$PROJ" ]`.
    try:
        _write_temp_vars("", "", prefix=prefix)
    except OSError as exc:
        sys.stderr.write(f"{_SCRIPT_NAME}: cannot write sentinels — {exc}\n")
        return 1

    try:
        plugin_root = _resolve_plugin_root()
    except ValueError as exc:
        sys.stderr.write(f"{_SCRIPT_NAME}: {exc}\n")
        return 3

    stdout = _run_resolver(plugin_root)
    proj, index = parse_resolver_output(stdout)

    # Always write to temp files before any failure exit — callers read with cat.
    _write_temp_vars(proj, index, prefix=prefix)

    if not proj or not index:
        sys.stderr.write(f"{_SCRIPT_NAME}: resolve_proj_index.py produced no output (PROJ/INDEX empty)\n")
        return 1

    if args.check_exists and not Path(index).is_file():
        sys.stderr.write(f"{_SCRIPT_NAME}: INDEX file not found: {index}\n")
        return 1

    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
