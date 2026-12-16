#!/usr/bin/env python
"""setup_scan_env.py — derive scan-codebase setup state in one place.

Consolidates the per-invocation setup previously inlined in scan-codebase/SKILL.md:

1. Derive ``PROJ_SLUG`` (hostname short-name + repo basename, alphanumeric-safe).
2. Validate the ``scan-index`` binary exists at ``$CLAUDE_PLUGIN_ROOT/bin/scan-index``.
3. Run ``parse_scan_args`` against the raw ``$ARGUMENTS`` string and capture the
   resulting ``--root <quoted> [--incremental]`` token list.
4. Derive ``PROJ_NAME`` — basename of the ``--root`` value when ``--root`` is present,
   otherwise basename of the git toplevel (or the cwd when outside a repo).
5. Drop a sentinel tmpfile when ``--incremental`` was requested but no prior index
   exists, so Step 2 can report the silent full-scan fallback.
6. Write a ``KEY='value'`` state file read as data and the individual per-``PROJ_SLUG``
   tmpfiles consumed by the second Step 1 block + Step 2.

Usage:
    python setup_scan_env.py --arguments "$ARGUMENTS"

Exit codes:
    0  success — state file path on stdout
    1  scan-index binary missing, or ``CLAUDE_PLUGIN_ROOT`` is not this script's own
       plugin root (message on stderr)
    2  parse_scan_args failed (message on stderr)
    3  bad CLI arguments (message on stderr)
    4  a state or handoff tmpfile could not be written (message on stderr)
    5  ``$ARGUMENTS`` rejected — unknown flag or ``--root`` without a value; the
       user-facing message is on stderr and the caller prints it unchanged

This module replaces the former ``setup_scan_env.sh``, which now survives only as a
thin delegating shim so that pre-existing bash call sites keep working. The port
exists because ``.sh`` does not execute on Windows; everything here is stdlib-only
and avoids POSIX-only tooling (``hostname -s``, ``tr``, ``mktemp``, ``stat``).
"""

from __future__ import annotations

import contextlib
import getpass
import hashlib
import importlib.util
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType

#: This script's own ``bin/`` directory, put on ``sys.path`` so the sibling ``resolve_index_env`` import resolves
#: from this installation even when the file is imported by path (``pytest --doctest-modules``).
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from resolve_index_env import _tmpdir_unsafe_reason  # noqa: E402  (needs the sys.path insert above)

#: Exit code for a successful run.
_EXIT_OK = 0
#: Exit code when the ``scan-index`` binary is missing or not executable.
_EXIT_NO_SCAN_BIN = 1
#: Exit code when the scan arguments could not be parsed into a project identity.
_EXIT_PARSE_FAILED = 2
#: Exit code for a malformed command line.
_EXIT_BAD_ARGS = 3
#: Exit code when a state or handoff tmpfile could not be written (planted file, read-only dir, ...).
_EXIT_WRITE_FAILED = 4
#: Exit code when ``$ARGUMENTS`` is rejected; distinct so the skill prints the message without a prefix.
_EXIT_ARGS_REJECTED = 5

#: Seconds ``git rev-parse`` may run before the cwd fallback applies — a hung git (FUSE, network mount) must not
#: hang setup.
_GIT_TIMEOUT_SECONDS = 10

#: Session suffixes that are safe as a trailing filename component: no path separator, and not a bare "." or "..".
_VALID_CSID_RE = re.compile(r"(?!\.\.?$)[A-Za-z0-9_.-]+")

#: Script name used as the prefix of this script's error messages.
_PROG = "setup_scan_env.py"

#: Field order of the state file — pinned by tests and by the SKILL.md
#: blocks that read it as data.
_STATE_FIELDS = ("PROJ_SLUG", "SCAN_BIN", "SCAN_ARGS_RAW", "PROJ_NAME")


class _BadArgs(Exception):
    """Raised for a malformed command line; carries the exact stderr message."""

    exit_code = _EXIT_BAD_ARGS


class _ArgumentsRejected(_BadArgs):
    """``$ARGUMENTS`` failed validation; the message is the user-facing text, printed unchanged."""

    exit_code = _EXIT_ARGS_REJECTED


class _ParserUnavailable(_BadArgs):
    """``parse_scan_args.py`` could not be loaded or run."""

    exit_code = _EXIT_PARSE_FAILED


def _validate_arguments(arguments: str) -> None:
    """Reject unsupported ``$ARGUMENTS`` on the parser's own tokenization.

    ``scan-codebase`` used to space-split ``$ARGUMENTS`` in the shell first, which rejected a quoted
    root such as ``--root "a --b"`` that ``parse_scan_args`` itself accepts. Validating here keeps one
    tokenizer for both decisions.

    Args:
        arguments: Raw ``$ARGUMENTS`` string.

    Raises:
        _ArgumentsRejected: an unknown flag or a ``--root`` without a value.
        _ParserUnavailable: the parser module could not be loaded or run.
    """
    try:
        module = _load_parse_scan_args(Path(__file__).resolve().parent / "parse_scan_args.py")
        rejection = module.validate_scan_args(arguments)
    except Exception as exc:  # any loader/parser failure maps to the documented parse-failure exit
        raise _ParserUnavailable(
            "! parse_scan_args.py failed — check Python availability and plugin installation"
        ) from exc
    if rejection:
        raise _ArgumentsRejected(rejection)


def _parse_cli(argv: list[str]) -> str:
    """Extract the ``--arguments`` value from the command line.

    Hand-rolled rather than argparse: the value is a raw ``$ARGUMENTS`` blob that
    routinely starts with ``--``, which argparse would treat as a flag.

    Args:
        argv: Argument list without the program name.

    Returns:
        The raw ``$ARGUMENTS`` string; empty when the flag was never supplied.

    Raises:
        _BadArgs: On an unknown flag or a bare ``--arguments`` with no value.
    """
    arguments = ""
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--arguments":  # noqa: S105 - CLI flag name, not a credential
            if index + 1 >= len(argv):
                raise _BadArgs(f"{_PROG}: --arguments needs a value")
            arguments = argv[index + 1]
            index += 2
        elif token.startswith("--arguments="):
            arguments = token[len("--arguments=") :]
            index += 1
        else:
            raise _BadArgs(f"{_PROG}: unknown argument: {token}")
    return arguments


def _load_parse_scan_args(parse_bin: Path) -> ModuleType:
    """Import ``parse_scan_args.py`` from this script's own ``bin/`` directory.

    Loading by path (rather than by ``sys.path`` manipulation) removes the former
    dependency on a ``python3`` subprocess. The path is always this script's own
    sibling — never derived from ``$CLAUDE_PLUGIN_ROOT`` — because an untrusted env
    var reaching ``exec_module`` is arbitrary code execution (ASEC3).

    Args:
        parse_bin: Path to ``parse_scan_args.py`` next to this script.

    Returns:
        The executed module object.

    Raises:
        ImportError: When the file cannot be turned into a loadable module spec.
    """
    spec = importlib.util.spec_from_file_location("_codemap_parse_scan_args", parse_bin)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {parse_bin}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _own_plugin_root() -> Path:
    """Return the resolved plugin root this script itself runs from (``bin/..``).

    Returns:
        Resolved absolute path two levels above this file.
    """
    return Path(__file__).resolve().parent.parent


def _resolve_plugin_root() -> Path:
    """Return the plugin root, trusting ``CLAUDE_PLUGIN_ROOT`` only when it names this install.

    The root decides the ``SCAN_BIN`` path written into the state file the caller reads as data, so an
    environment value (or a cwd-relative ``plugins/codemap-py`` default, which an untrusted checkout
    can populate) must never choose it. Unset or empty means this script's own root; any other
    value must be absolute and resolve to that same directory.

    Returns:
        This script's own plugin root.

    Raises:
        ValueError: When ``CLAUDE_PLUGIN_ROOT`` is relative, unresolvable, or names another directory.
    """
    own = _own_plugin_root()
    raw = os.environ.get("CLAUDE_PLUGIN_ROOT") or ""
    if not raw:
        return own
    try:
        resolved = Path(raw).resolve(strict=True) if os.path.isabs(raw) else None
    except OSError:
        resolved = None
    if resolved != own:
        raise ValueError(f"CLAUDE_PLUGIN_ROOT {raw!r} is not this script's plugin root ({own})")
    return own


def _safe_csid(raw: str) -> str | None:
    """Accept a session suffix only when it cannot leave the temp directory.

    Args:
        raw: Candidate ``CSID`` value.

    Returns:
        ``raw`` when it is a plain filename component, else ``None``.

    Examples:
        >>> _safe_csid("8f3a-1c.x_9")
        '8f3a-1c.x_9'
        >>> _safe_csid("../../x") is None
        True
        >>> _safe_csid("..") is None
        True
        >>> _safe_csid("a\\n") is None
        True
    """
    return raw if _VALID_CSID_RE.fullmatch(raw) else None


def _resolve_csid() -> str:
    """Return the session-scope suffix for every written filename.

    The caller exports ``CSID`` before invoking; the ``"shared"`` fallback covers a caller that forgot.
    Deliberately NOT the repo-wide ``CLAUDE_CODE_SESSION_ID`` chain: this script reads only what its
    caller sets. A value that is not a plain filename component (``../..``, a separator) would move the
    sentinel writes out of the temp dir, so it is replaced by ``"shared"`` with a stderr warning.

    Returns:
        Validated ``CSID``, else ``"shared"``.
    """
    raw = os.environ.get("CSID") or ""
    if not raw:
        return "shared"
    safe = _safe_csid(raw)
    if safe is None:
        print(f"{_PROG}: CSID is not a plain filename component — using 'shared': {raw!r}", file=sys.stderr)
        return "shared"
    return safe


def _sanitize_slug(value: str) -> str:
    """Keep only ASCII alphanumerics and dashes, mirroring ``tr -cd '[:alnum:]-'``.

    Args:
        value: Raw hostname or directory basename.

    Returns:
        The filtered string, possibly empty.
    """
    return "".join(char for char in value if char == "-" or (char.isascii() and char.isalnum()))


def _short_hostname() -> str:
    """Return the host short-name, the portable equivalent of ``hostname -s``.

    Returns:
        Hostname with any DNS domain suffix removed; empty string when unavailable.
    """
    try:
        return socket.gethostname().split(".")[0]
    except OSError:
        return ""


def _repo_root() -> str:
    """Return the git toplevel, falling back to the current directory.

    Returns:
        Absolute path string. The cwd is used when git exits non-zero (not a
        repository), is not installed at all, or does not answer within
        ``_GIT_TIMEOUT_SECONDS``.
    """
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],  # noqa: S607 - argv list, no shell; tool resolved via PATH on purpose
            capture_output=True,
            text=True,
            check=False,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return os.getcwd()
    if completed.returncode != 0:
        return os.getcwd()
    toplevel = completed.stdout.strip()
    return toplevel or os.getcwd()


def _reject_tmpdir(reason: str) -> None:
    """Report a rejected ``TMPDIR`` and drop it from the environment.

    Removing the variable matters twice over: ``tempfile.gettempdir()`` would
    otherwise re-read the very value just rejected, and any child process would
    inherit it.

    Args:
        reason: Full stderr line explaining the rejection.
    """
    print(reason, file=sys.stderr)
    os.environ.pop("TMPDIR", None)
    tempfile.tempdir = None  # a value cached while the rejected TMPDIR was set must not survive


def _resolve_tmpdir() -> Path:
    """Resolve the base directory for state files, validating ``TMPDIR`` first.

    An attacker-controlled ``TMPDIR`` could redirect state writes outside
    the expected directories, so a supplied value must be absolute, owned by the
    current user, and not replaceable by others: no group/other write without the
    sticky bit, no symlink on its path owned by another user (shared check in
    ``resolve_index_env._tmpdir_unsafe_reason``). A rejected value falls back to the
    platform temp dir. All state then lives in a real, current-user-owned child directory with POSIX mode 0700;
    invalid pre-existing children are refused rather than repaired or followed.

    Returns:
        Directory in which every tmpfile and the state file are created.
    """
    raw = os.environ.get("TMPDIR") or ""
    if raw and not os.path.isabs(raw):
        _reject_tmpdir(f"{_PROG}: TMPDIR is not an absolute path — ignoring: {raw}")
        raw = ""
    if raw and hasattr(os, "getuid"):
        raw = _reject_foreign_owner(raw)
    unsafe = _tmpdir_unsafe_reason(raw) if raw else None
    if unsafe is not None:
        # Owner alone is not enough: others may replace files in a writable non-sticky dir or re-point their symlink.
        _reject_tmpdir(f"{_PROG}: TMPDIR is {unsafe} — ignoring: {raw}")
        raw = ""
    base = Path(raw) if raw else Path(tempfile.gettempdir())
    user = str(os.getuid()) if hasattr(os, "getuid") else hashlib.sha256(getpass.getuser().encode()).hexdigest()[:16]
    directory = base / f"codemap-scan-{user}"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise OSError(f"scan temp path is not a real directory: {directory}")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise OSError(f"scan temp directory is owned by another user: {directory}")
    if os.name != "nt" and stat.S_IMODE(info.st_mode) != 0o700:
        raise OSError(f"scan temp directory must have mode 0700: {directory}")
    return directory


def _reject_foreign_owner(raw: str) -> str:
    """Blank out ``TMPDIR`` when it is not owned by the current user.

    An unreadable path leaves the value untouched — the later write fails loudly
    on its own rather than being silently redirected here.

    Args:
        raw: Absolute ``TMPDIR`` value already validated for absoluteness.

    Returns:
        ``raw`` when the owner check passes or cannot be performed, else ``""``.
    """
    try:
        owner_uid = os.stat(raw).st_uid
    except OSError:
        return raw
    current_uid = os.getuid()
    if owner_uid == current_uid:
        return raw
    _reject_tmpdir(f"{_PROG}: TMPDIR owner UID ({owner_uid}) != current UID ({current_uid}) — ignoring: {raw}")
    return ""


def _write_atomic(target: Path, content: str) -> None:
    """Write ``content`` to ``target`` via a temp file plus an atomic rename.

    CWE-377: writing straight to the target would follow a pre-planted symlink and
    truncate whatever it points at. ``os.replace`` swaps the destination inode
    outright instead of writing through it, and the byte content is written with no
    trailing newline because the consumers compare it exactly.

    Args:
        target: Final path to create or replace.
        content: Exact bytes (as text) to store.

    Raises:
        OSError: When the rename is refused (e.g. a file planted by another user in a sticky
            directory); the temp file is removed first.
    """
    handle, tmp_name = tempfile.mkstemp(prefix=".codemap-setup-tmp.", dir=str(target.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(content)
        os.replace(tmp_name, target)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _touch_nofollow(target: Path) -> None:
    """Create an empty marker file without following a symlink at ``target``.

    ``Path.touch`` opens through a planted symlink, creating or touching whatever it points at.
    Reject planted symlinks before exclusive creation, which can follow dangling links on Windows.
    Existing-file opens validate identity even without ``O_NOFOLLOW``.
    Existing markers must be regular files owned by the current user when UID checks are available.

    Args:
        target: Marker path to create.

    Raises:
        OSError: When ``target`` is a symlink or cannot be created.
    """
    if target.is_symlink():
        raise OSError(f"scan marker is not a regular file: {target}")
    previous = None
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        previous = target.lstat()
        if not stat.S_ISREG(previous.st_mode):
            raise OSError(f"scan marker is not a regular file: {target}") from None
        fd = os.open(target, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (previous is not None and not os.path.samestat(previous, info)):
            raise OSError(f"scan marker changed while opening: {target}")
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise OSError(f"scan marker is owned by another user: {target}")
    finally:
        os.close(fd)


def _write_handoff_tmpfiles(tmpdir: Path, csid: str, state: dict[str, str]) -> None:
    """Write the per-``PROJ_SLUG`` tmpfiles consumed by later skill steps.

    Both a PID-qualified set (so concurrent same-project scans cannot race on shared
    state) and a non-PID set (for callers predating that change) are produced.

    Args:
        tmpdir: Validated base temp directory.
        csid: Session-scope suffix.
        state: Mapping with the four ``_STATE_FIELDS`` keys.
    """
    slug = state["PROJ_SLUG"]
    for qualifier in (f"-{os.getpid()}", ""):
        _write_atomic(tmpdir / f"codemap-proj-slug{qualifier}-{csid}", slug)
        _write_atomic(tmpdir / f"codemap-scan-bin-{slug}{qualifier}-{csid}", state["SCAN_BIN"])
        _write_atomic(tmpdir / f"codemap-scan-args-{slug}{qualifier}-{csid}", state["SCAN_ARGS_RAW"])
        _write_atomic(tmpdir / f"codemap-proj-name-{slug}{qualifier}-{csid}", state["PROJ_NAME"])


def _mark_incremental_noop(arguments: str, tmpdir: Path, csid: str, state: dict[str, str]) -> None:
    """Drop the full-scan-fallback sentinel when ``--incremental`` cannot apply.

    The surrounding spaces make this a whole-token match, so ``--incremental-foo``
    does not trigger it.

    ``arguments`` stays a separate parameter rather than being read from
    ``state["SCAN_ARGS_RAW"]``: that field holds the re-quoted token line from
    ``_derive_scan_args``, whose quoting would break this whole-token match.

    Args:
        arguments: Raw ``$ARGUMENTS`` string.
        tmpdir: Validated base temp directory.
        csid: Session-scope suffix.
        state: Mapping with the four ``_STATE_FIELDS`` keys; ``PROJ_SLUG`` names the
            sentinel and ``PROJ_NAME`` names the expected index file.
    """
    if f" {arguments} ".find(" --incremental ") < 0:
        return
    slug, proj_name = state["PROJ_SLUG"], state["PROJ_NAME"]
    # The scanner publishes under <scan root>/.cache/codemap (graph._resolve_out_path), and the skill's report checks
    # the same directory: --root's own cache for a custom root, the git root's otherwise (never a cwd-relative path,
    # which would report "no prior index" from a subdirectory). Checking the git root for a custom root announced a
    # full scan while the scanner reused the custom root's existing index.
    scan_root = _load_parse_scan_args(Path(__file__).resolve().parent / "parse_scan_args.py").scan_root(arguments)
    index_dir = os.environ.get("CODEMAP_INDEX_DIR") or os.path.join(scan_root or _repo_root(), ".cache/codemap")
    if Path(index_dir, f"{proj_name}.json").is_file():
        return
    # stderr — keeps stdout reserved for the state file path so the caller can
    # capture only that path.
    print("[codemap] No prior index: falling back to full scan", file=sys.stderr)
    _touch_nofollow(tmpdir / f"codemap-incremental-noop-{slug}-{csid}")


def _escape_single_quotes(value: str) -> str:
    r"""Escape a value for embedding inside single quotes in a state file read as data.

    Args:
        value: Raw value.

    Returns:
        Value with every ``'`` replaced by the standard ``'\''`` shell idiom.

    Examples:
        >>> _escape_single_quotes("plain")
        'plain'
        >>> _escape_single_quotes("it's")
        "it'\\''s"
    """
    return value.replace("'", "'\\''")


def _write_state_file(tmpdir: Path, state: dict[str, str]) -> Path:
    """Write the ``KEY='value'`` state file for callers to read as data and return its path.

    The caller reads this file as data. ``mkstemp`` creates it atomically
    (``O_CREAT|O_EXCL``, mode 0600) under an unguessable name, so a co-located
    attacker in a shared temp dir cannot pre-plant a symlink at the exact target;
    the caller additionally asserts ownership and non-symlink-ness before reading it as data.

    Args:
        tmpdir: Validated base temp directory.
        state: Mapping with the four ``_STATE_FIELDS`` keys.

    Returns:
        Path of the created state file.
    """
    handle, name = tempfile.mkstemp(prefix="codemap-scan-state-", dir=str(tmpdir))
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        for field in _STATE_FIELDS:
            stream.write(f"{field}='{_escape_single_quotes(state[field])}'\n")
    return Path(name)


def _derive_scan_args(plugin_root: Path, arguments: str) -> tuple[str, str | None]:
    """Parse ``$ARGUMENTS`` into the quoted token line plus the raw ``--root`` value.

    Args:
        plugin_root: Resolved ``$CLAUDE_PLUGIN_ROOT`` — unused here (ASEC3). Left in
            the signature to keep this fix a one-line change; ``main()`` still needs
            its own ``plugin_root`` for the unrelated ``scan-index`` existence check.
        arguments: Raw ``$ARGUMENTS`` string.

    Returns:
        Tuple of ``(SCAN_ARGS_RAW, root_value_or_None)``.
    """
    # CLAUDE_PLUGIN_ROOT is untrusted input, used only for bookkeeping (the scan-index
    # existence check in main()) — the module actually executed via exec_module must
    # always come from this script's own installation, never from caller-supplied
    # plugin_root, or an attacker-controlled env var becomes RCE (ASEC3).
    module = _load_parse_scan_args(Path(__file__).resolve().parent / "parse_scan_args.py")
    tokens: list[str] = module.parse_scan_args(arguments)
    root = tokens[1] if tokens[:1] == ["--root"] else None
    return module.format_scan_args(tokens), root


def _derive_identity(arguments: str, plugin_root: Path) -> tuple[str, str, str] | None:
    """Derive ``SCAN_ARGS_RAW``, ``PROJ_SLUG`` and ``PROJ_NAME``.

    Args:
        arguments: Raw ``$ARGUMENTS`` string.
        plugin_root: Resolved ``$CLAUDE_PLUGIN_ROOT`` — forwarded to
            ``_derive_scan_args`` but no longer read there (ASEC3); see that
            function's docstring.

    Returns:
        Tuple of ``(scan_args_raw, proj_slug, proj_name)``, or ``None`` when the
        argument parser could not be loaded or run.
    """
    try:
        scan_args_raw, root = _derive_scan_args(plugin_root, arguments)
    except Exception:
        return None
    repo_root = _repo_root()
    proj_slug = f"{_sanitize_slug(_short_hostname())}-{_sanitize_slug(Path(repo_root).name)}"
    # "." is what an absent ``--root`` resolves to, and ``--root .`` is deliberately treated
    # the same way: basename(".") is empty, which would produce a nameless index.
    proj_name = Path(repo_root).name if root in (None, ".") else Path(root).name
    return scan_args_raw, proj_slug, proj_name


def main(argv: list[str] | None = None) -> int:
    """CLI entry point: derive setup state, write the handoff files, print the path.

    Args:
        argv: Optional argv override for testing. Defaults to ``sys.argv[1:]``.

    Returns:
        Exit code — 0 success, 1 missing ``scan-index`` or foreign ``CLAUDE_PLUGIN_ROOT``, 2 parse
        failure, 3 bad CLI, 4 unwritable state or handoff file.

    Examples:
        Invoked from a shell, the only stdout is the state-file path::

            $ python setup_scan_env.py --arguments "--root . --incremental"
            /tmp/codemap-scan-state-8f3a1c
    """
    try:
        arguments = _parse_cli(sys.argv[1:] if argv is None else argv)
        _validate_arguments(arguments)
    except _BadArgs as exc:
        print(str(exc), file=sys.stderr)
        return exc.exit_code

    try:
        plugin_root = _resolve_plugin_root()
    except ValueError as exc:
        print(
            f"! scan-index binary not found — {exc} — reinstall: claude plugin install codemap-py@borda-ai-rig",
            file=sys.stderr,
        )
        return _EXIT_NO_SCAN_BIN
    scan_bin = plugin_root / "bin" / "scan-index"
    if not os.access(scan_bin, os.X_OK):
        print(
            f"! scan-index binary not found at {scan_bin} — reinstall: claude plugin install codemap-py@borda-ai-rig",
            file=sys.stderr,
        )
        return _EXIT_NO_SCAN_BIN

    identity = _derive_identity(arguments, plugin_root)
    if identity is None:
        print("! parse_scan_args.py failed — check Python availability and plugin installation", file=sys.stderr)
        return _EXIT_PARSE_FAILED
    scan_args_raw, proj_slug, proj_name = identity

    csid = _resolve_csid()

    state = {
        "PROJ_SLUG": proj_slug,
        "SCAN_BIN": str(scan_bin),
        "SCAN_ARGS_RAW": scan_args_raw,
        "PROJ_NAME": proj_name,
    }
    tmpdir = Path(tempfile.gettempdir())
    try:
        tmpdir = _resolve_tmpdir()
        _write_handoff_tmpfiles(tmpdir, csid, state)
        _mark_incremental_noop(arguments, tmpdir, csid, state)
        state_file = _write_state_file(tmpdir, state)
    except OSError as exc:
        # Non-zero exit: a caller that ignored a swallowed error would read a stale or planted sentinel.
        print(f"! {_PROG}: cannot write state under {tmpdir} — {exc}", file=sys.stderr)
        return _EXIT_WRITE_FAILED
    print(state_file)
    return _EXIT_OK


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
