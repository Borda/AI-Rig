#!/usr/bin/env python
"""Verify the exact result ledger before advancing Fortify's ablation cursor.

Purpose: Bind the result approved before append to the bytes actually recorded for the selected variant. Scope: Inspect
results.jsonl and its single optional staged record. Consume a leftover copy of a logged terminal row on retry. Only
append_ledger.py appends and consumes new records. Check path authorization on both sides of that command. Usage: Run
fortify_result.py -- DIRECTORY VARIANT before append. Pass --advance INDEX DIGEST before the     same arguments
afterward, using the index captured before validation and the digest from the first call. Outputs: Print append: or
logged: followed by the expected SHA-256 digest, or publish the next cursor and     print FORTIFY_CURSOR on verified
advancement. Failure: Exit 2 for unauthorized ledger paths or invalid arguments, 1 for invalid results or changed state.
Used by: skills/fortify/SKILL.md step 4g after worktree cleanup.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from append_ledger import MAX_INPUT_BYTES, _read_source, _validate_paths, terminated
from fortify_next_variant import (
    TERMINAL_STATUSES,
    _cursor_paths,
    bind_cursor,
    normalise_variant_name,
    read_variant_name,
)


def _prepare(ledger: Path, expected: str) -> str:
    """Identify a valid staged or already logged result and hash the expected post-append ledger."""
    record = ledger.with_name("results.jsonl.rec")
    variant = expected.removeprefix("variant-")
    if any(ledger.parent.glob(ledger.name + ".*.rec")) or record.is_symlink() or ledger.is_symlink():
        raise ValueError("unexpected result writer")
    digest = hashlib.sha256()
    logged = None
    if ledger.exists():
        with ledger.open("rb") as history:
            for line in history:
                digest.update(line)
                row = json.loads(line.decode("utf-8"))
                if row.get("variant", "").removeprefix("variant-") != variant:
                    continue
                if row.get("status") in TERMINAL_STATUSES:
                    if logged is not None:
                        raise ValueError("duplicate terminal result")
                    logged = row
    if not record.is_file():
        if not record.exists() and logged is not None:
            return "logged:" + digest.hexdigest()
        raise ValueError("invalid result file")
    data = _read_source(record, MAX_INPUT_BYTES)
    rows = data.splitlines()
    result = json.loads(rows[0].decode("utf-8")) if len(rows) == 1 else {}
    if logged is not None:
        # An interrupted append may have persisted the row before consuming its staged copy.
        if json.dumps(result, sort_keys=True) != json.dumps(logged, sort_keys=True):
            raise ValueError("staged result conflicts with recorded terminal result")
        record.unlink()
        return "logged:" + digest.hexdigest()
    allowed = (*TERMINAL_STATUSES, "timeout")
    if result.get("variant", "").removeprefix("variant-") != variant or result.get("status") not in allowed:
        raise ValueError("mismatched result")
    digest.update(terminated(data))
    return "append:" + digest.hexdigest()


def _advance(ledger: Path, expected: str, index: int, expected_digest: str) -> int:
    """Recheck the ledger and the captured selection before publishing the next index."""
    if not ledger.is_file():
        raise ValueError("missing result ledger")
    digest = hashlib.sha256()
    with ledger.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected_digest:
        raise ValueError("result ledger differs from validated append")
    _, cursor, name_file = _cursor_paths()
    current = int(cursor.read_text(encoding="utf-8")) if cursor.exists() else 1
    selected = read_variant_name(ledger.parent / "variants.jsonl", index)
    if current != index or not selected or normalise_variant_name(selected) != expected:
        raise ValueError("variant selection changed after append")
    return bind_cursor(str(ledger.parent), index, name_file, cursor, advance=True)


def main(argv: list[str] | None = None) -> int:
    """Authorize the ledger on each invocation, then prepare or verify the result."""
    parser = argparse.ArgumentParser(description="Validate a Fortify result before or after append.")
    parser.add_argument("--advance", nargs=2, metavar=("INDEX", "DIGEST"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("variant")
    args = parser.parse_args(argv)
    ledger = args.directory / "results.jsonl"
    try:
        _validate_paths(ledger, [], None, [], [])
    except OSError as error:
        print(error, file=sys.stderr)
        return 2
    try:
        if args.advance:
            index, digest = args.advance
            return _advance(ledger, args.variant, int(index), digest)
        sys.stdout.write(_prepare(ledger, args.variant))
    except (OSError, ValueError, AttributeError, TypeError) as error:
        # A failed preparation may be retried once. Only a failed advance halts that retry path.
        print(f"! BLOCKED — {error}" if args.advance else error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stderr.reconfigure(encoding="utf-8", newline="\n")
    sys.exit(main())
