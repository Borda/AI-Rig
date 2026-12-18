#!/usr/bin/env python
"""parse_scan_args.py — extract ``--root`` and ``--incremental`` flags from a single $ARGUMENTS string.

Usage:
    parse_scan_args.py "$ARGUMENTS" [--nul-output <file>] [--print-root]

Output (default):
    Shell-quoted argument tokens suitable for ``eval``:

        eval "SCAN_ARGS=( $(python3 parse_scan_args.py "$ARGUMENTS") )"

Output (--nul-output <file>):
    Writes each argument token NUL-delimited to <file>. No stdout.
    Caller reads safely with: while IFS= read -r -d '' arg; do ...; done < <file>

Output (--print-root):
    Prints just the resolved ``--root`` value (or '.' when absent) on stdout.

Root normalization: every output carries the root the scanner will use, so the scanner, the report and ``scan-stats.py``
name the same index. ``--root .`` (or ``./``) means the default root, exactly like an absent ``--root``: it is dropped.
A root whose last component is ``..`` is made absolute, because the scanner names the index after that component.

Exit codes:
    0  scan arguments emitted.
    1  root validation, root traversal or --nul-output failed.
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys
import tempfile
from pathlib import Path


def _scan_options(arguments: str, *, validate: bool = False) -> tuple[str | None, bool]:
    """Read the entire argument string once, rejecting incomplete roots before normalization."""
    # Use shlex.split's POSIX lexer with Unicode whitespace as separators outside quotes only.
    lexer = shlex.shlex(arguments, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.whitespace += "".join(char for char in set(arguments) if char.isspace() and char not in lexer.whitespace)
    tokens = list(lexer)
    root = None
    if "--root" in tokens:
        index = tokens.index("--root")
        if index + 1 == len(tokens) or not tokens[index + 1] or tokens[index + 1].startswith("--"):
            raise ValueError("--root requires a value")
        root = tokens[index + 1]
        del tokens[index : index + 2]
        if "--root" in tokens:
            raise ValueError("--root may only be specified once")
        # Never discard a second word of an unquoted path, especially after a leading dot.
        if any(not token.startswith("--") for token in tokens[index:]):
            raise ValueError("unexpected argument after --root")
    unknown = [token for token in tokens if token.startswith("--") and token != "--incremental"]  # noqa: S105 - CLI flag name, not a credential
    if unknown and (validate or root is not None or any(token.startswith("--root=") for token in unknown)):
        raise ValueError(f"Unknown flag(s): {' '.join(unknown)}")
    try:
        return _normalize_root(root), "--incremental" in tokens
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"cannot traverse --root {root}: {exc}") from exc


def scan_root(arguments: str) -> str | None:
    """Return the ``--root`` the scanner should receive, or ``None`` for the default root.

    The scanner names the index ``<root name>.json``. ``--root .`` has no name, so it is treated as the default root
    (the git root), the documented meaning; a root ending in ``..`` is resolved to the directory it names.

    Args:
        arguments: Raw $ARGUMENTS string from the caller.

    Returns:
        The root to forward, or ``None`` when the scanner should use its default.

    Raises:
        ValueError: The arguments are malformed or the root cannot be traversed.

    Examples:
        >>> scan_root("--root src/pkg")
        'src/pkg'
        >>> scan_root("--root ."), scan_root("--root ./"), scan_root("--incremental")
        (None, None, None)
        >>> Path(scan_root("--root ..")).is_absolute()
        True
    """
    return _scan_options(arguments)[0]


def _normalize_root(root: str | None) -> str | None:
    """Map a complete root token to the directory used for index naming."""
    if root is None or Path(root) == Path("."):
        return None
    path = Path(root)
    if path.name in ("", ".."):
        # Windows can collapse '..' before checking the preceding component, even in strict mode.
        for index, part in enumerate(path.parts):
            if part == "..":
                prefix = Path(*path.parts[:index])
                if not prefix.is_dir():
                    raise NotADirectoryError(root)
                # Ask the OS to traverse the original component before realpath can collapse it.
                (prefix / "..").stat()
        return str(path.resolve(strict=True))
    return root


#: Second line of every rejection message; ``scan-codebase`` prints the message verbatim.
_SUPPORTED_LINE = "Supported: --root <path>, --incremental"


def validate_scan_args(arguments: str) -> str | None:
    """Return the user-facing rejection message for unsupported $ARGUMENTS, or ``None`` when valid.

    Args:
        arguments: Raw $ARGUMENTS string from the caller.

    Returns:
        ``None`` when only ``--root <path>`` and ``--incremental`` appear; otherwise a two-line message
        describing the error and listing the supported flags.

    Examples:
        >>> validate_scan_args('--root "a --b" --incremental') is None
        True
        >>> print(validate_scan_args("--incremental --root"))
        ! --root requires a value
        Supported: --root <path>, --incremental
        >>> print(validate_scan_args("--root --incremental"))
        ! --root requires a value
        Supported: --root <path>, --incremental
        >>> print(validate_scan_args('--root ""'))
        ! --root requires a value
        Supported: --root <path>, --incremental
        >>> print(validate_scan_args("--full --root=/x"))
        ! Unknown flag(s): --full --root=/x
        Supported: --root <path>, --incremental
    """
    try:
        _scan_options(arguments, validate=True)
    except ValueError as exc:
        return f"! {exc}\n{_SUPPORTED_LINE}"
    return None


def parse_scan_args(arguments: str) -> list[str]:
    """Parse the $ARGUMENTS string for ``--root`` and ``--incremental`` flags.

    Args:
        arguments: Raw $ARGUMENTS string from the caller.

    Returns:
        List of argument tokens (unquoted strings). Empty when neither flag is
        present. The ``--root`` value is the resolved path string; callers that
        need shell-safe output must apply :func:`shlex.quote` themselves.

    Examples:
        >>> parse_scan_args("--root /abs/path")
        ['--root', '/abs/path']
        >>> parse_scan_args("--root '/abs path/with spaces' --incremental")
        ['--root', '/abs path/with spaces', '--incremental']
        >>> parse_scan_args('--root "/abs/path"')
        ['--root', '/abs/path']
        >>> parse_scan_args("--incremental")
        ['--incremental']
        >>> parse_scan_args("")
        []
        >>> parse_scan_args("--incremental --root /opt/x")
        ['--root', '/opt/x', '--incremental']
        >>> parse_scan_args("--root . --incremental")
        ['--incremental']
    """
    tokens: list[str] = []

    root_val, incremental = _scan_options(arguments)
    if root_val is not None:
        tokens.extend(["--root", root_val])

    if incremental:
        tokens.append("--incremental")

    return tokens


def format_scan_args(tokens: list[str]) -> str:
    """Render parsed tokens as the shell-quoted single-line form printed on stdout.

    ``--root`` and its value stay one space-separated pair so a caller can splice the
    result straight into a command line; every other token is quoted on its own.

    Args:
        tokens: Token list as returned by :func:`parse_scan_args`.

    Returns:
        Space-joined shell-quoted string. Empty string when ``tokens`` is empty.

    Examples:
        >>> format_scan_args(["--root", "/abs/path"])
        '--root /abs/path'
        >>> format_scan_args(["--root", "/abs path", "--incremental"])
        "--root '/abs path' --incremental"
        >>> format_scan_args([])
        ''
    """
    quoted_tokens: list[str] = []
    it = iter(tokens)
    for token in it:
        if token == "--root":  # noqa: S105 - CLI flag name, not a credential
            root_val = next(it, "")
            quoted_tokens.append(f"--root {shlex.quote(root_val)}")
        else:
            quoted_tokens.append(shlex.quote(token))
    return " ".join(quoted_tokens)


def main(argv: list[str] | None = None) -> int:
    """Emit the requested scan argument representation after validating root traversal.

    Flags (after the positional $ARGUMENTS):
        --nul-output <file>  Write tokens NUL-delimited to <file>; no stdout.
        --print-root         Print only the resolved --root value (or '.').

    Args:
        argv: Optional argv override for testing. Defaults to ``sys.argv[1:]``.

    Returns:
        Exit code (0 on success, 1 when root validation, root traversal or NUL output fails).

    Examples:
        >>> import os, tempfile
        >>> with tempfile.NamedTemporaryFile(delete=False) as f:
        ...     path = f.name
        >>> main(["--root /opt/x --incremental", "--nul-output", path])
        0
        >>> with open(path, "rb") as fh:
        ...     fh.read() == b"--root\\x00/opt/x\\x00--incremental\\x00"
        True
        >>> os.unlink(path)
        >>> main(["--root /opt/x", "--print-root"])
        /opt/x
        0
    """
    args = sys.argv[1:] if argv is None else argv

    # arg[0] is the raw $ARGUMENTS blob (its embedded ``--root``/``--incremental`` tokens feed the
    # INNER parser below, NOT argparse). Extracted positionally BEFORE argparse so a blob
    # beginning with "--" is never handed to argparse's flag matcher — all call sites quote it
    # as one argv element. Only the genuine OUTER flags in args[1:] reach argparse.
    arguments = args[0] if args else ""
    rest = args[1:]

    parser = argparse.ArgumentParser(
        prog="parse_scan_args.py",
        description="Extract --root and --incremental flags from a single $ARGUMENTS blob.",
    )
    parser.add_argument("--nul-output", default=None, help="Write tokens NUL-delimited to <file>; no stdout.")
    parser.add_argument(
        "--print-root", action="store_true", help="Print only the resolved --root value (or '.') on stdout."
    )
    # parse_known_args: unknown outer tokens are silently absorbed (legacy "ignore" strictness — the
    # SKILL pre-rejects unsupported $ARGUMENTS flags upstream, so this never newly rejects a call site).
    parsed, _unknown = parser.parse_known_args(rest)
    nul_output: str | None = parsed.nul_output
    print_root: bool = parsed.print_root

    try:
        tokens = parse_scan_args(arguments)
    except ValueError as exc:
        print(f"! {exc}\n{_SUPPORTED_LINE}", file=sys.stderr)
        return 1

    if print_root or nul_output is None:
        root = tokens[1] if tokens[:1] == ["--root"] else "."
        print(root if print_root else format_scan_args(tokens))
        return 0

    # Isolated Python omits the sibling private writer and temp directory validator.
    bin_dir = str(Path(__file__).resolve().parent)
    if bin_dir not in sys.path:
        sys.path.insert(0, bin_dir)
    from _sentinel_io import write_private_text
    from resolve_index_env import _resolve_tmpdir
    from setup_scan_env import _resolve_tmpdir as scan_directory

    try:
        # Setup hands back the state path directly. Without TMPDIR it uses the platform base, including TEMP/TMP.
        try:
            base = Path(_resolve_tmpdir() if os.environ.get("TMPDIR") else tempfile.gettempdir()).resolve()
        except OSError:
            # Only setup's validated private directory is eligible after rejecting a supplied base.
            base = scan_directory().resolve()
        target = Path(nul_output)
        target = target.parent.resolve() / target.name
        if not target.is_relative_to(base):
            print(f"! --nul-output path outside TMPDIR ({base}): {nul_output}", file=sys.stderr)
            return 1
        if target.is_symlink():
            raise OSError("refusing symbolic link")
        if target.exists() and hasattr(os, "getuid") and target.lstat().st_uid != os.getuid():
            raise OSError("refusing output owned by another user")
        write_private_text(target, "".join(token + "\0" for token in tokens))
    except (OSError, RuntimeError) as exc:
        print(f"! cannot open --nul-output {nul_output}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors=_stream.errors, newline="\n")
    sys.exit(main())
