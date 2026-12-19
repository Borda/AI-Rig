"""Subcommands: state bookkeeping."""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
from collections.abc import Mapping
from pathlib import Path

from .constants import Exit
from .context import Ctx, hardware_key
from .errors import UsageError
from .harvest import _read_artifact_json
from .host import _emit
from .pack import _contained_dir
from .records import Pending, Stop, _record, fingerprint
from .text import _field_text


def _json_line_value(value: object) -> str:
    """Return a compact JSON rendering for a ``KEY=value`` line."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def cmd_pending(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Set, count a rework of, clear or print the pending Colab iteration."""
    state = ctx.state()
    block = state.block
    if args.action == "set":
        block.pending = Pending(args.iteration, args.base, 0)
    elif args.action == "rework":
        if block.pending is None:
            raise UsageError("no pending iteration to rework", "PENDING=none")
        block.pending.reworks += 1
    elif args.action == "clear":
        block.pending = None
    if args.action != "get":
        state.save()
    value = _json_line_value(dataclasses.asdict(block.pending)) if block.pending else "none"
    _emit(ctx.host, f"PENDING={value}")
    return Exit.OK


def cmd_stop(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Store or print the terminal campaign stop."""
    state = ctx.state()
    if args.action == "set":
        state.block.stop = Stop(args.reason, args.iteration, ctx.host.clock())
        state.save()
    stop_value = state.block.stop
    _emit(ctx.host, f"STOP={_json_line_value(dataclasses.asdict(stop_value)) if stop_value else 'none'}")
    return Exit.OK


def _fingerprint_from(ctx: Ctx, args: argparse.Namespace) -> dict[str, str]:
    """Read a fingerprint from a job result file, or build the local one."""
    if args.from_result is not None:
        path = Path(os.path.abspath(args.from_result))
        try:
            checkout = ctx.root
        except UsageError:
            checkout = None
        # A caller may explicitly use a baseline saved outside this checkout.
        root = checkout if checkout is not None and path.is_relative_to(checkout) else path.parent.resolve()
        parts = path.relative_to(root).parts if path.is_relative_to(root) else (path.name,)
        with _contained_dir(root, parts[:-1]) as parent, parent.open(parts[-1]) as handle:
            return fingerprint(_record(_read_artifact_json(handle, "job result"), "job result").get("env"))
    return fingerprint({"compute": "local"})


def _same_field(name: str, old: str, new: str) -> bool:
    """Return whether two fingerprint values agree; ``accelerator`` compares hardware, so a hardware token matches.

    The VM runner records ``none`` on a CPU runtime and a bare ``T4`` on a High-RAM T4, while a caller passes the
    hardware token (``cpu``, ``T4+highram``) it resolved.

    Examples:
        >>> _same_field("accelerator", "none", "cpu"), _same_field("accelerator", "T4", "T4+highram")
        (True, True)
        >>> _same_field("accelerator", "cpu", "none"), _same_field("accelerator", "T4+highram", "T4")
        (True, True)
        >>> _same_field("accelerator", "T4", "L4"), _same_field("GPU", "none", "cpu")
        (False, False)
    """
    if name == "accelerator":
        return hardware_key(old) == hardware_key(new)
    return old.casefold() == new.casefold()


def _differences(stored: Mapping[str, str] | None, current: Mapping[str, str]) -> list[str]:
    """Compare two fingerprints field by field; a missing baseline is a difference."""
    if stored is None:
        return ["DIFF=baseline:no-colab-fingerprint"]
    pairs = [(name, _field_text(stored.get(name, "none")), _field_text(value)) for name, value in current.items()]
    return [f"DIFF={name}:{old}->{new}" for name, old, new in pairs if not _same_field(name, old, new)]


def cmd_fingerprint(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Set, check or print the baseline environment fingerprint."""
    state = ctx.state()
    if args.action == "get":
        stored = state.block.fingerprint
        _emit(ctx.host, f"FINGERPRINT={_json_line_value(stored) if stored else 'none'}")
        return Exit.OK
    if args.action == "set":
        state.block.fingerprint = _fingerprint_from(ctx, args)
        state.save()
        _emit(ctx.host, f"FINGERPRINT={_json_line_value(state.block.fingerprint)}")
        return Exit.OK
    if args.from_result is not None or args.local:
        current = _fingerprint_from(ctx, args)
    else:
        current = {"compute": args.compute or "colab", "accelerator": args.accelerator or "none"}
    diffs = _differences(state.block.fingerprint, current)
    _emit(ctx.host, f"FINGERPRINT={'different' if diffs else 'same'}", *diffs)
    return Exit.OK
