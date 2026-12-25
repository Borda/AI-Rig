#!/usr/bin/env python3
"""Entry point of the Colab session helper: ``colab_run.py <subcommand> ...``.

The helper's contract (subcommands, approval, output lines, exit codes) is its ``--help`` text, kept as the docstring of
``_colab/app.py``, the module that builds the parser, so the two can never drift apart. The package modules under
``_colab/`` hold the implementation; this module re-exports the names its importers use.
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

# Isolated mode (``python -I``) leaves the script's own directory off the import path.
_BIN = str(Path(__file__).resolve().parent)
if _BIN not in sys.path:
    sys.path.insert(0, _BIN)

# The names importers read from this module; import anything else from its ``_colab`` module.
from _colab.app import build_parser, main  # noqa: E402
from _colab.cli import Assignment, Listing, parse_sessions, take_listing  # noqa: E402
from _colab.constants import (  # noqa: E402
    _BALANCE,
    _SESSION_LINE,
    CALL_BUDGET_S,
    CALL_FLOOR_S,
    CLI_COMMAND,
    CLI_PREFIX,
    DEFAULT_HW,
    EXEC_MARGIN_S,
    HW_ACCEPTED,
    INTENT_SETTLE_S,
    LISTING_FLOOR_S,
    LOG_CAP,
    QUESTION_CAP,
    QUESTION_HEADER,
    QUESTION_OPTIONS,
    SIZE_CAP,
    STAGING_RESERVE_S,
    STEP_CAP_S,
    TRANSFER_TIMEOUT_S,
    VM_RUNNER,
    Exit,
    Fail,
    Reason,
)
from _colab.context import Ctx, _hw_flags, canonical_hw  # noqa: E402
from _colab.errors import ColabError, Refused, Terminated, UsageError, termination_as_exception  # noqa: E402
from _colab.guidance import guidance  # noqa: E402
from _colab.harvest import log_names  # noqa: E402
from _colab.host import CliResult, Host, Runner, default_host, spawn  # noqa: E402
from _colab.lockfile import _run_lock  # noqa: E402
from _colab.pack import Member, Pack, read_contained  # noqa: E402
from _colab.records import Entry, StateFile  # noqa: E402
from _colab.remote import deploy_cell, fetch_cell  # noqa: E402
from _colab.sync import _stage  # noqa: E402
from _colab.text import classify, visible_name  # noqa: E402

__all__ = [
    "CALL_BUDGET_S",
    "CALL_FLOOR_S",
    "CLI_COMMAND",
    "CLI_PREFIX",
    "DEFAULT_HW",
    "EXEC_MARGIN_S",
    "HW_ACCEPTED",
    "INTENT_SETTLE_S",
    "LISTING_FLOOR_S",
    "LOG_CAP",
    "QUESTION_CAP",
    "QUESTION_HEADER",
    "QUESTION_OPTIONS",
    "SIZE_CAP",
    "STAGING_RESERVE_S",
    "STEP_CAP_S",
    "TRANSFER_TIMEOUT_S",
    "VM_RUNNER",
    "_BALANCE",
    "_SESSION_LINE",
    "Assignment",
    "CliResult",
    "ColabError",
    "Ctx",
    "Entry",
    "Exit",
    "Fail",
    "Host",
    "Listing",
    "Member",
    "Pack",
    "Reason",
    "Refused",
    "Runner",
    "StateFile",
    "Terminated",
    "UsageError",
    "_hw_flags",
    "_run_lock",
    "_stage",
    "build_parser",
    "canonical_hw",
    "classify",
    "default_host",
    "deploy_cell",
    "fetch_cell",
    "guidance",
    "log_names",
    "main",
    "parse_sessions",
    "read_contained",
    "spawn",
    "take_listing",
    "termination_as_exception",
    "visible_name",
]

if __name__ == "__main__":
    with contextlib.suppress(AttributeError, ValueError):
        # Result lines arrive escaped; ``backslashreplace`` also keeps argparse's own help and version text printable.
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")  # type: ignore[union-attr]
    sys.exit(main())
