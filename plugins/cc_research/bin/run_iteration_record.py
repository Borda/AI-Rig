#!/usr/bin/env python
"""Prepare one experiment record for the Phase 8 ledger flush.

Purpose: Keep a retry from appending the same iteration after a crash between append and staging cleanup. Scope: Check
the ordered experiments.jsonl history and its single bounded .rec file. The caller still owns the append, other ledgers,
state advance and compaction contract. Usage: python -I run_iteration_record.py LEDGER ITERATION [--logged] Outputs: An
identical staged retry becomes an empty file for append_ledger.py to consume. A new result stays staged. No stdout token
is needed to distinguish a retry on Windows. Failure: Exit nonzero on invalid history, contradictory staging or a
missing result. With --logged, only a result already in the ledger qualifies, even when the staged record is valid. Used
by: research:run Phase 8 and the logged-outcome flush during resume.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Isolated Python omits the script directory from the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _sentinel_io import write_private_bytes
from append_ledger import MAX_INPUT_BYTES, _read_source, _validate_paths


def _last_result(ledger: Path, iteration: int) -> dict:
    """Return the newest logged result, empty without a ledger; reject a history not ascending up to ``iteration``."""
    last: dict = {}
    if not ledger.exists():
        return last
    if not ledger.is_file():
        raise ValueError("experiment ledger is not a regular file")
    with ledger.open("rb") as stream:
        for line in stream:
            if not line.endswith(b"\n"):
                raise ValueError("experiments.jsonl does not end with a newline")
            row = json.loads(line.decode("utf-8"))
            number = row.get("iteration") if isinstance(row, dict) else None
            if type(number) is not int or not last.get("iteration", -1) < number <= iteration:
                raise ValueError("invalid iteration history")
            last = row
    return last


def _prepare(ledger: Path, iteration: int, logged: bool) -> None:
    """Leave only a new, single result eligible for append, preserving conflicts for inspection."""
    record = ledger.with_name(ledger.name + ".rec")
    _validate_paths(ledger, [record], None, [], [])
    if any(ledger.parent.glob(ledger.name + ".*.rec")):
        raise ValueError("unexpected experiment writer")
    last = _last_result(ledger, iteration)
    retry = last.get("iteration") == iteration
    if logged and not retry:
        raise ValueError("missing logged outcome")
    if record.exists() and not record.is_file():
        raise ValueError("staged result is not a regular file")
    if not record.exists() or not record.stat().st_size:
        if retry:
            return
        raise ValueError("missing staged result")
    rows = _read_source(record, MAX_INPUT_BYTES).splitlines()
    staged = json.loads(rows[0].decode("utf-8")) if len(rows) == 1 else None
    number = staged.get("iteration") if isinstance(staged, dict) else None
    if type(number) is not int or number != iteration:
        raise ValueError("invalid iteration number")
    if retry:
        if json.dumps(staged, sort_keys=True) != json.dumps(last, sort_keys=True):
            raise ValueError("contradictory iteration result")
        write_private_bytes(record, b"")


def main() -> int:
    """Validate the requested iteration before any Phase 8 append."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("iteration", type=int)
    parser.add_argument("--logged", action="store_true", help="require an existing outcome for resume")
    args = parser.parse_args()
    try:
        _prepare(args.ledger, args.iteration, args.logged)
    except (OSError, ValueError) as error:
        print(f"run_iteration_record: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
