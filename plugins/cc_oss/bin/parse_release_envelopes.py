#!/usr/bin/env python
"""Validate release agents' handoffs against the files assigned for this invocation.

Purpose: Keep gather, changelog audit and contributor evidence tied to the same gather directory.
Scope: Validate the reports at their assigned workspace paths. The optional changelog source is a separate workspace
    input. A successful result establishes path identity at validation time.

Usage:
    parse_release_envelopes.py --gather-file "$GATHER_FILE" --envelope-gather "$ENVELOPE"
    parse_release_envelopes.py --gather-file "$GATHER_FILE" --envelope-a "$ENVELOPE_A" --envelope-b "$ENVELOPE_B"

Outputs: Gather validation has no sentinel writes. Audit and contributor validation writes the original accepted path
    spellings to ``release-changelog-audit`` and ``release-contributors`` session sentinels and prints their counts.
    The release-changelog-file sentinel is refreshed from envelope A or cleared when absent or rejected.

Failure: Exit 1 for an invalid required result, before publishing any paths. A rejected optional changelog source warns
    and permits discovery through the changelog resolver.
Used by: The delegated gather and changelog/contributor joins in ``oss:release``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

#: Sibling import: bin/ is not a package. Putting it on the path resolves the private writer whether this file runs as
#: a script, under the test conftest, or as a doctest module.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _sentinel_io import write_private_text  # noqa: E402


def _within_root(path: Path, root: Path) -> bool:
    """Return ``True`` when ``path`` resolves at or under ``root``.

    ``root`` is resolved here rather than at the call site so a symlinked cwd cannot cause a
    spurious rejection.

    The allowed root is deliberately narrower than ``setup_release_dir.py``'s three-root allowlist
    (cwd, ``~/.claude``, the temp dir): that validator gates orchestrator-authored argv, this one
    gates delegate-authored envelope fields from an agent that parses untrusted commit subjects by
    contract. Admitting ``~/.claude`` here would let a compromised delegate name a config file that
    is later symlinked into a public release directory. The sibling's temp-dir root is a pytest
    ``tmp_path`` affordance and has no production caller here.

    Args:
        path: Candidate path.
        root: Directory the path must lie within.

    Returns:
        ``True`` when *path* is *root* or a descendant of it, or when either cannot be resolved
        (OSError) it returns ``False`` — fail closed.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     root = Path(tmp)
        ...     _within_root(root / "a" / "b.md", root)
        True
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     root = Path(tmp) / "work"
        ...     _within_root(Path(tmp) / "other" / "b.md", root)
        False
    """
    if ".." in path.parts:
        return False
    try:
        resolved_path = path.resolve()
        resolved_root = root.resolve()
    except OSError:
        return False
    return resolved_path == resolved_root or resolved_root in resolved_path.parents


def _sentinel_path(name: str) -> Path:
    """Build the session-scoped sentinel path for ``name``.

    Args:
        name: Sentinel base name, without the trailing session token.

    Returns:
        Path of the form ``<tmpdir>/<name>-<csid>``.

    Examples:
        >>> _sentinel_path("release-contributors").name.startswith("release-contributors-")
        True
    """
    csid = os.environ.get("CSID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or "shared"
    tmp_fallback = tempfile.gettempdir() if os.name == "nt" else "/tmp"  # noqa: S108 - shell default of ${TMPDIR:-/tmp}
    tmpdir = os.environ.get("TMPDIR") or tmp_fallback
    return Path(tmpdir) / f"{name}-{csid}"


#: Set by ``--dry-run``. Suppresses every sentinel write for the process.
_DRY_RUN = False


def _set_dry_run(enabled: bool) -> None:
    """Enable or disable dry-run mode for this process."""
    global _DRY_RUN
    _DRY_RUN = enabled


def _write_sentinel(name: str, value: str) -> None:
    """Write ``value`` plus a trailing newline to the sentinel named ``name``.

    Readers use ``IFS= read -r VAR < file``, which exits non-zero on a file with no final newline and silently falls
    back to its default; ``newline="\\n"`` stops Windows from appending a carriage return inside the value.


    Sentinels are live session state, not scratch output: they are named for the current ``CSID`` and are what the
    skill's later steps and its PreToolUse hooks read. Running this script by hand to inspect its output therefore
    forges state for whatever session is running — one observed case wrote an ``analyse-report-file`` naming a report
    that was never produced, and the resulting hook denial blocked an unrelated question. Pass ``--dry-run`` for any
    invocation that is not a real skill step.

    Args:
        name: Sentinel base name, without the trailing session token.
        value: Payload to persist.
    """
    if _DRY_RUN:
        print(f"[dry-run] would write {name}={value}")
        return
    write_private_text(_sentinel_path(name), f"{value}\n")


def load_envelope(raw: str) -> dict | None:
    """Parse one agent envelope.

    Args:
        raw: Raw envelope text as returned by the agent.

    Returns:
        The decoded object, or ``None`` when the text is not a JSON object.

    Examples:
        >>> load_envelope('{"status": "done"}')
        {'status': 'done'}
        >>> load_envelope("not json") is None
        True
    """
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def field(data: dict | None, key: str, absent: str = "null") -> str:
    """Read one envelope field the way ``jq -r`` renders it.

    An unparsable envelope yields an empty string (``jq`` writes nothing to stdout); a parsed envelope missing the key
    yields ``absent`` — ``null`` for a bare ``.key`` lookup, or the alternative operand for ``.key // X``.

    Args:
        data: Decoded envelope, or ``None``.
        key: Field name to read.
        absent: Value to return when the field is missing or null.

    Returns:
        The field rendered as a string.

    Examples:
        >>> field({"status": "done"}, "status")
        'done'
        >>> field({}, "file")
        'null'
        >>> field({}, "added", "0")
        '0'
        >>> field(None, "status")
        ''
    """
    if data is None:
        return ""
    value = data.get(key)
    return absent if value is None else str(value)


def _validate_result(data: dict | None, label: str, root: Path, expected: Path) -> str:
    """Accept only a completed report at the assigned workspace path.

    Args:
        data: Decoded envelope, or ``None``.
        label: Delegation name used in the failure message.
        root: Resolved working directory.
        expected: Report path assigned by the caller before dispatch.

    Returns:
        The validated file path.

    Raises:
        SystemExit: Exit code 1 when a report is incomplete, missing or at a different path.
    """
    status = field(data, "status")
    path = field(data, "file")
    candidate = root / path
    # Do not let a link at the assigned path redirect the reader to a previous run's file.
    try:
        if (
            status == "done"
            and candidate == expected
            and root in expected.parents
            and ".." not in expected.parts
            and candidate.resolve(strict=True) == expected
            and candidate.is_file()
        ):
            return path
    except (OSError, RuntimeError, ValueError):
        pass
    print(f"Error: {label} delegation failed — status={status}, file={path}; expected {expected}", file=sys.stderr)
    raise SystemExit(1)


def _resolve_changelog_sentinel(envelope_a: dict | None, root: Path) -> str:
    """Validate envelope A's optional ``changelog_file`` and write or clear its sentinel.

    A rejected value degrades non-fatally: the sentinel is optional and ``modes/prepare.md``
    re-derives it via search, so the run continues with a warning rather than failing.

    Args:
        envelope_a: Decoded changelog-audit envelope, or ``None``.
        root: Directory the named file must resolve inside.

    Returns:
        The written ``changelog_file`` value, or an empty string when it was rejected or absent.
    """
    changelog_file = field(envelope_a, "changelog_file", "")
    changelog_file_ok = (
        bool(changelog_file)
        and _within_root(Path(changelog_file), root)
        and Path(changelog_file).name.upper().startswith("CHANGELOG")
    )
    if changelog_file_ok:
        _write_sentinel("release-changelog-file", changelog_file)
        return changelog_file
    if _DRY_RUN:
        print("[dry-run] would remove release-changelog-file")
    else:
        _sentinel_path("release-changelog-file").unlink(missing_ok=True)
    if changelog_file:
        print(
            f"[release] ⚠ changelog_file rejected (outside {root} or not a CHANGELOG file): "
            f"{changelog_file} — sentinel not written, falling back to CHANGELOG search"
        )
    return ""


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.

    Args:
        argv: Argument list override for testing. Defaults to ``sys.argv[1:]``.

    Returns:
        Exit code 0 when the selected handoff validates; raises ``SystemExit(1)`` otherwise.
    """
    parser = argparse.ArgumentParser(
        prog="parse_release_envelopes.py",
        description="Validate the agent envelopes for oss:release.",
    )
    parser.add_argument("--gather-file", required=True, help="Gather path assigned by the caller before dispatch.")
    parser.add_argument(
        "--envelope-gather", help="Gather agent envelope (JSON). Validate only, without sentinel writes."
    )
    parser.add_argument("--envelope-a", default="", help="Changelog-audit agent envelope (JSON).")
    parser.add_argument("--envelope-b", default="", help="Contributors agent envelope (JSON).")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Compute and print, but write no sentinels — use for any run that is not a real skill step.",
    )
    args = parser.parse_args(argv)
    _set_dry_run(args.dry_run)

    root = Path.cwd().resolve()
    gather = root / args.gather_file
    if not args.gather_file or gather.name != "gather.md":
        print("Error: this invocation's assigned gather path is missing or invalid", file=sys.stderr)
        return 1
    if args.envelope_gather is not None:
        _validate_result(load_envelope(args.envelope_gather), "gather", root, gather)
        return 0

    envelope_a = load_envelope(args.envelope_a)
    envelope_b = load_envelope(args.envelope_b)
    changelog_audit_file = _validate_result(envelope_a, "changelog-audit", root, gather.with_name("changelog-audit.md"))
    contributors_file = _validate_result(envelope_b, "contributors", root, gather.with_name("contributors.md"))

    _write_sentinel("release-changelog-audit", changelog_audit_file)
    _write_sentinel("release-contributors", contributors_file)
    _resolve_changelog_sentinel(envelope_a, root)

    added = field(envelope_a, "added", "0")
    flagged = field(envelope_a, "flagged", "0")
    scope_flagged = field(envelope_a, "scope_flagged", "0")
    unsourced = field(envelope_a, "unsourced", "0")
    count = field(envelope_b, "count", "0")
    print(
        f"Phases 5–6 delegated: {added} changelog entries added, {flagged} flagged, "
        f"{scope_flagged} scope-flagged (non-PR branch merge), {unsourced} unsourced; {count} contributors extracted."
    )
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
