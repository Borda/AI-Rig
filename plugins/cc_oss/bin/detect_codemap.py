#!/usr/bin/env python3
"""detect_codemap.py — detect codemap plugin availability, index presence, and currency.

consumers: resolve/SKILL.md, review/SKILL.md, analyse/modes/codemap-signals.md

Determines whether the codemap plugin is installed and an index exists for the
current project.  Writes result to ${TMPDIR:-/tmp}/<prefix>-codemap-enabled-<CSID>.
Writes verified currency status to ${TMPDIR:-/tmp}/<prefix>-codemap-currency-<CSID>
("current", "stale", "no_index", or "unknown"). Unverified currency disables index use.

Usage:
    python detect_codemap.py --prefix resolve [--arguments "$ARGUMENTS"] [--force-off]
                             [--strict] [--proj <name>]

Flags:
    --prefix <name>   Prefix for temp-file name (e.g. resolve, review). Required.
    --arguments <s>   Raw skill argument text. `--no-codemap` in it implies --force-off;
                      `--codemap` alone implies --strict. Matched as whole tokens, so a
                      longer flag or a quoted value never triggers either. Lets the caller
                      hand over one argv slot instead of interpolating $ARGUMENTS into
                      shell tests, where an embedded quote breaks the block at parse time.
    --force-off       CODEMAP_FORCE_OFF=true — always write false.
    --strict          CODEMAP_STRICT=true — exit 1 when codemap absent/index missing or unverified.
    --proj <name>     Project name override (default: basename of git toplevel). Must be a bare
                      name, not a path — a value containing "/", "\\", or equal to "." or ".."
                      is rejected.
    --idx-dir <path>  Codemap index directory override (default: <git toplevel>/.cache/codemap).

Temp files written, each created fresh with mode 0600 (``_sentinel_io.py``):
    ${TMPDIR:-/tmp}/<prefix>-codemap-enabled-<CSID>   → "true" or "false"
    ${TMPDIR:-/tmp}/<prefix>-codemap-currency-<CSID>  → "current", "stale", "no_index", "unknown", or "off"

Exit codes:
    0   success (CODEMAP_ENABLED written)
    1   ``--strict`` mode: codemap not installed or index missing/unverified
    2   bad argv: missing/unsafe ``--prefix``, or ``--proj`` containing a path separator
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

#: Sibling import: bin/ is not a package. Putting it on the path resolves the private writer whether this file runs as
#: a script, under the test conftest, or as a doctest module.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path  # noqa: E402
from _sentinel_io import write_private_text  # noqa: E402


def _check_currency(index_path: Path) -> tuple[str, str]:
    """Return verified currency or unknown when the probe cannot establish it.

    An absent, failed, or malformed probe leaves the index disabled. Only provider statuses ``current``, ``stale``,
    and ``no_index`` are accepted.

    Args:
        index_path: Path to the codemap index JSON that was already found.

    Returns:
        ``(status, reason)`` with ``unknown`` when the probe could not verify currency.
    """
    try:
        launcher = find_on_path("codemap-py")
        sibling = Path(launcher).parent / "check-index-currency" if launcher else None
        currency_bin = (
            str(sibling) if sibling is not None and sibling.is_file() else find_on_path("check-index-currency")
        )
        if not currency_bin:
            raise FileNotFoundError("currency probe unavailable")
        result = subprocess.run(  # noqa: S603 - argv list, no shell
            [sys.executable, currency_bin, "--index-path", str(index_path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        data = json.loads(result.stdout.strip())
        if not isinstance(data, dict):
            raise ValueError("currency probe response must be an object")
        status = data.get("status")
        if not isinstance(status, str) or status != {0: "current", 1: "stale", 2: "no_index"}.get(result.returncode):
            raise ValueError("invalid currency status")
        return status, str(data.get("reason", ""))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(
            f"⚠ codemap-py: currency probe failed ({type(exc).__name__}) — index disabled; "
            "index staleness was NOT verified.",
            file=sys.stderr,
        )
        return "unknown", str(exc)


def _project_root() -> Path:
    """Return the project root the codemap index is filed under.

    Mirrors the provider's own resolver (``codemap_py.index_paths.canonical_root``):
    the git top-level when the process runs inside a repository, otherwise the CWD.
    Anchoring here — rather than trusting the CWD — is what lets a skill invoked from
    a repo subdirectory still find the index the scanner wrote at the repo root.

    Returns:
        Absolute project root path (git top-level, else the current directory).
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],  # noqa: S607 - git resolved via PATH on purpose
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return Path.cwd()
    top = result.stdout.strip() if result.returncode == 0 else ""
    return Path(top) if top else Path.cwd()


def _resolve_proj(proj_override: str | None, root: Path) -> str:
    """Return the project name the index file is named after.

    The provider names the index after the **raw** basename of the project root
    (``codemap_py.index_paths.resolve_index`` → ``base_root.name``) with no
    sanitization. A consumer that strips characters would seek a filename the
    scanner never wrote — a permanent false ``no_index`` for any repository whose
    directory name contains a space, ``+``, or a non-ASCII character. This function
    itself never sanitizes ``proj_override`` either, for the same reason; ``main()``
    instead rejects unsafe ``--proj`` values (containing ``/``, ``\\``, or equal to
    ``.``/``..``) before this function is ever reached, so the two contracts —
    reject-don't-sanitize at the CLI boundary, pass-through-unsanitized here — both
    hold at once.

    Args:
        proj_override: Explicit ``--proj`` value; wins when non-empty.
        root: Project root from :func:`_project_root`.

    Returns:
        Project name used as ``<name>.json`` under the index directory.

    Examples:
        >>> _resolve_proj(None, Path("work/my-project"))
        'my-project'
        >>> _resolve_proj("checkout", Path("work/my-project"))
        'checkout'
    """
    return proj_override or root.name


def _parse_args(args: list[str]) -> tuple[dict, str | None]:
    """Parse the manual argv flags into a fields dict, validating ``--proj``.

    Args:
        args: Argument list to parse (``-h``/``--help`` already handled by the caller).

    Returns:
        ``(fields, None)`` on success, or ``(fields, error_message)`` when ``--proj``
        contains a path separator or is ``.``/``..``. ``fields`` keys: ``prefix``,
        ``force_off``, ``strict``, ``arguments``, ``proj_override``, ``idx_dir``.
    """
    prefix: str | None = None
    force_off = False
    strict = False
    arguments: str | None = None
    proj_override: str | None = None
    # None = "not overridden" → derived from the project root below. An explicit
    # ``--idx-dir`` wins over CODEMAP_INDEX_DIR, which wins over the default layout.
    idx_dir: str | None = os.environ.get("CODEMAP_INDEX_DIR") or None

    i = 0
    while i < len(args):
        a = args[i]
        if a == "--prefix" and i + 1 < len(args):
            prefix = args[i + 1]
            i += 2
        elif a == "--force-off":
            force_off = True
            i += 1
        elif a == "--strict":
            strict = True
            i += 1
        elif a == "--arguments" and i + 1 < len(args):
            arguments = args[i + 1]
            i += 2
        elif a.startswith("--arguments="):
            arguments = a[len("--arguments=") :]
            i += 1
        elif a == "--proj" and i + 1 < len(args):
            proj_override = args[i + 1]
            i += 2
        elif a == "--idx-dir" and i + 1 < len(args):
            idx_dir = args[i + 1]
            i += 2
        else:
            i += 1

    fields = {
        "prefix": prefix,
        "force_off": force_off,
        "strict": strict,
        "arguments": arguments,
        "proj_override": proj_override,
        "idx_dir": idx_dir,
    }

    if proj_override and ("/" in proj_override or "\\" in proj_override or proj_override in {".", ".."}):
        return fields, f"detect_codemap: --proj must be a bare project name, not a path: {proj_override!r}"

    return fields, None


def _apply_arguments_flags(arguments: str | None, force_off: bool, strict: bool) -> tuple[bool, bool]:
    """Derive ``--no-codemap``/``--codemap`` from the skill's raw ``--arguments`` blob.

    Lets the caller hand over one argv slot instead of interpolating ``$ARGUMENTS``
    into shell tests, where an embedded quote breaks the block at parse time. shlex,
    not ``str.split``: a plain split leaves ``--keep "use --codemap later"`` looking
    like a ``--codemap`` request, because the quotes stay attached to their
    neighbours instead of grouping the value. An explicit ``--force-off``/``--strict``
    still wins; this only adds.

    Args:
        arguments: Raw skill argument text, or ``None`` when ``--arguments`` wasn't passed.
        force_off: Current ``force_off`` value.
        strict: Current ``strict`` value.

    Returns:
        Updated ``(force_off, strict)`` — unchanged when ``arguments`` is ``None``.
    """
    if arguments is not None:
        try:
            tokens = shlex.split(arguments)
        except ValueError:
            # Unbalanced quote in the argument text. Degrade to the coarser split rather
            # than abort: a codemap-mode guess is not worth failing the whole skill over.
            tokens = arguments.split()
        if "--no-codemap" in tokens:
            force_off = True
        elif "--codemap" in tokens:
            strict = True
    return force_off, strict


def _check_index_availability(
    scan_query_available: bool, index_found: bool, strict: bool, proj: str, index_path: Path
) -> int | None:
    """Handle the not-available/not-found branch when the index isn't usable yet.

    Args:
        scan_query_available: Whether ``codemap-py`` itself is on PATH.
        index_found: Whether the project's index JSON file exists.
        strict: Whether ``--strict``/``--codemap`` was requested.
        proj: Resolved project name (for messages).
        index_path: Resolved index file path (for messages).

    Returns:
        ``1`` when strict mode should fail (error already printed to stderr), ``0``
        when the caller should write the no-index state and return 0, or ``None``
        when the index is usable and the caller should proceed to the currency check.
    """
    if scan_query_available and index_found:
        return None

    if strict:
        if not scan_query_available:
            print(
                "! --codemap passed but codemap plugin not installed.\n"
                "  Install: claude plugin install codemap-py@borda-ai-rig",
                file=sys.stderr,
            )
        else:
            print(
                f"! --codemap passed but no index found for project '{proj}'.\n"
                "  Build index: /codemap-py:scan-codebase (requires codemap-py plugin)",
                file=sys.stderr,
            )
        return 1

    if scan_query_available and not index_found:
        print(
            f"⚠ codemap-py: no index for project '{proj}' at {index_path}\n"
            "  Run /codemap-py:scan-codebase to build it, then re-run this skill.",
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Entry point.

    Args:
        argv: Argument list (defaults to sys.argv[1:]).

    Returns:
        Exit code.
    """
    args = list(sys.argv[1:] if argv is None else argv)

    # Honour only ``-h/--help`` via argparse; every other flag flows through the manual
    # loop below, which ignores unknowns and keeps the legacy exit-2-on-missing-prefix
    # contract (argparse's native errors would change both behaviors).
    if args in (["-h"], ["--help"]):
        argparse.ArgumentParser(
            prog="detect_codemap.py",
            description="Detect codemap plugin availability, index presence, and currency.",
        ).parse_args(["-h"])

    fields, err = _parse_args(args)
    if err:
        print(err, file=sys.stderr)
        return 2

    prefix: str | None = fields["prefix"]
    force_off: bool = fields["force_off"]
    strict: bool = fields["strict"]
    arguments: str | None = fields["arguments"]
    proj_override: str | None = fields["proj_override"]
    idx_dir: str | None = fields["idx_dir"]

    if not prefix:
        print(
            'Usage: detect_codemap.py --prefix <name> [--force-off] [--strict] [--arguments "$ARGUMENTS"]',
            file=sys.stderr,
        )
        return 2

    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", prefix) is None:
        print("detect_codemap: --prefix must be a simple name of at most 64 characters", file=sys.stderr)
        return 2

    force_off, strict = _apply_arguments_flags(arguments, force_off, strict)

    csid = os.environ.get("CSID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or "shared"
    tmp_fallback = tempfile.gettempdir() if os.name == "nt" else "/tmp"  # noqa: S108 - shell default of ${TMPDIR:-/tmp}
    tmpdir = os.environ.get("TMPDIR") or tmp_fallback
    out_file = Path(tmpdir) / f"{prefix}-codemap-enabled-{csid}"
    currency_file = Path(tmpdir) / f"{prefix}-codemap-currency-{csid}"
    # Distinct from `enabled`: the user asking for --no-codemap is not the same as codemap
    # being unavailable, and the Gate A/B machinery branches on the difference. Callers that
    # used to derive this from an inline shell test read it back from here instead.
    write_private_text(Path(tmpdir) / f"{prefix}-codemap-forced-off-{csid}", f"{str(force_off).lower()}\n")

    if force_off:
        write_private_text(out_file, "false\n")
        write_private_text(currency_file, "off\n")
        return 0

    root = _project_root()
    proj = _resolve_proj(proj_override, root)
    scan_query_available = find_on_path("codemap-py") is not None
    index_dir = Path(idx_dir) if idx_dir else root / ".cache" / "codemap"
    index_path = index_dir / f"{proj}.json"
    # is_file, not exists: a *directory* named "<proj>.json" would otherwise pass the
    # gate and every downstream query would then fail against an unreadable index.
    index_found = index_path.is_file()

    rc = _check_index_availability(scan_query_available, index_found, strict, proj, index_path)
    if rc is not None:
        if rc == 0:
            write_private_text(currency_file, "no_index\n")
            write_private_text(out_file, "false\n")
        return rc

    currency, currency_reason = _check_currency(index_path)
    write_private_text(currency_file, f"{currency}\n")
    if currency not in {"current", "stale"}:
        write_private_text(out_file, "false\n")
        return 1 if strict else 0

    if currency == "stale":
        print(
            f"⚠ codemap-py: index is stale — {currency_reason}\n  Run /codemap-py:scan-codebase to refresh it.",
        )

    write_private_text(out_file, "true\n")
    return 0


if __name__ == "__main__":
    # Warning text and project paths may contain characters unsupported by a Windows pipe's code page.
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.stderr.reconfigure(errors="backslashreplace")
    sys.exit(main())
