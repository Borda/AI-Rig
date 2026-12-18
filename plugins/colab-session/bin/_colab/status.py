"""Show the signed-in account and this checkout's recorded holdings side by side.

Purpose: Distinguish assignments Colab names now from allocation attempts the helper still records.

Scope: Read the account listing and active registry without reconciling, dismissing or releasing anything.

Usage: Run ``colab_run.py status`` from any checkout directory. An optional state file identifies a live run.

Outputs: Print usage, assignments and registry fields, a marked terminal report and the user's next step. Outside a
checkout the account remains visible and the registry has no count.

Failure: Unsupported hosts and uncounted listings use the shared guidance and exit codes. A failed listing preserves
recorded stop commands without claiming that no assignments exist.

Used by: The Claude and Codex status skills through the helper's command parser.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from collections.abc import Sequence
from decimal import Decimal
from itertools import zip_longest
from pathlib import Path

from .cli import Assignment, _account_lines, _stop_command
from .constants import Exit
from .context import Ctx, _require_supported
from .errors import UsageError
from .guidance import _shown_auth
from .host import _emit, _one_line
from .records import _UNITS, Entry
from .registry import _entries, _entry_run, _live_or_unreadable, _report, _uncounted_scan
from .release import _listing
from .text import redact, visible_name

_WIDTH = 100
_BOX = ("┌┬┐", "├┼┤", "└┴┘", "─", "│")


def _ascii_only() -> bool:
    """Choose borders and approximation marks that the helper's stdout writer can encode."""
    try:
        ("".join(_BOX) + "≈…").encode(sys.stdout.encoding or "ascii")
    except UnicodeEncodeError:
        return True
    return False


def _display(value: str, ascii_only: bool) -> str:
    """Keep untrusted labels on one line and hide links and bare proxy tokens even inside names."""
    text = re.sub(r"(?i:https?://)\S*|eyJ[\w.-]*", "<redacted>", redact(value))
    text = _one_line(text)
    return text.encode("ascii", "backslashreplace").decode("ascii") if ascii_only else text


def _width(text: str) -> int:
    """Reserve two terminal cells for wide glyphs in session names and paths."""
    return len(text) + sum(unicodedata.east_asian_width(char) in "WF" for char in text)


def _wrap(text: str, width: int) -> list[str]:
    """Split only at character boundaries, retaining every space in paths and commands."""
    parts = []
    start = used = 0
    for index, char in enumerate(text):
        size = 2 if unicodedata.east_asian_width(char) in "WF" else 1
        if used + size > width:
            parts.append(text[start:index])
            start, used = index, 0
        used += size
    return [*parts, text[start:]]


def _summary(count: int, held: int | None, balance: str | None, rate: str | None, ascii_only: bool) -> list[str]:
    """Show reported amounts as a one-row table; estimate whole hours only for a positive balance and burn rate."""
    units = Decimal(balance) if balance and _UNITS.fullmatch(balance) else None
    hourly = Decimal(rate) if rate and _UNITS.fullmatch(rate) else None
    head, values = [], []
    if units is not None:
        head.append("Balance")
        values.append(f"{balance} units")
    if hourly is not None:
        head.append("Rate")
        values.append(f"{rate} /h")
    if units is not None and hourly is not None and units > 0 and hourly > 0:
        head.append("Runway")
        values.append(f"{'~' if ascii_only else '≈'} {int(units / hourly)} h")
    head.append("Active")
    values.append(f"{count} runtime{'s' if count != 1 else ''}")
    if held is not None:
        head.append("Held here")
        values.append(f"{held} record{'s' if held != 1 else ''}")
    return ["Colab status", "", *_table([head, values], ascii_only, shorten=False), ""]


def _table(rows: list[list[str]], ascii_only: bool, *, shorten: bool = True) -> list[str]:
    """Size the grid from its data; with ``shorten`` fit the session grid by trimming names and resource labels."""
    top, middle, bottom, horizontal, vertical = ("+++", "+++", "+++", "-", "|") if ascii_only else _BOX
    marker = "..." if ascii_only else "…"
    widths = [max(map(_width, column)) for column in zip(*rows, strict=True)]
    # Each column adds two spaces and a separator. Reserve the indent and left border separately.
    if shorten:
        budget = _WIDTH - 2 - 3 * len(widths)
        while sum(widths[1:]) + len("Session") > budget:
            widest = max(range(1, 4), key=widths.__getitem__)
            widths[widest] -= 1
        widths[0] = min(widths[0], budget - sum(widths[1:]))
    rules = [horizontal * (width + 2) for width in widths]

    def border(joints: str) -> str:
        """Join horizontal rules with matching corners and intersections."""
        return " " + joints[0] + joints[1].join(rules) + joints[2]

    lines = [border(top)]
    for index, row in enumerate(rows):
        if index == 1:
            lines.append(border(middle))
        if _width(row[0]) > widths[0]:
            row[0] = _wrap(row[0], widths[0] - len(marker))[0] + marker
        cells = [_wrap(value, width) for value, width in zip(row, widths, strict=True)]
        for parts in zip_longest(*cells, fillvalue=""):
            padded = [part + " " * (width - _width(part)) for part, width in zip(parts, widths, strict=True)]
            lines.append(f" {vertical} " + f" {vertical} ".join(padded) + f" {vertical}")
    return [*lines, border(bottom)]


def render_status(
    sessions: Sequence[Assignment],
    *,
    now: float,
    balance: str | None = None,
    rate: str | None = None,
    held: int | None = None,
    entries: Sequence[Entry] = (),
    root: Path | None = None,
    auth: str = "oauth2",
    ascii_only: bool = False,
) -> list[str]:
    """Render a counted listing without reading files, clocks or the CLI.

    Args:
        sessions: Assignments in the order Colab listed them.
        now: Wall-clock seconds at the time of the report.
        balance: Reported compute units, if available.
        rate: Reported units per hour, if available.
        held: Count including unreadable records, absent outside a checkout.
        entries: Readable records from this checkout.
        root: Checkout root for relative state paths.
        auth: Validated CLI authentication mode for printed stop commands.
        ascii_only: Use plain ASCII on limited output streams.

    Returns:
        The report lines including both table markers.

    Examples:
        >>> render_status([], now=0, held=0)[-2:]
        ['No active runtimes.', 'TABLE=end']
    """
    lines = ["TABLE=begin", *_summary(len(sessions), held, balance, rate, ascii_only)]
    if not sessions:
        return [*lines, "No active runtimes.", "TABLE=end"]

    owners = {entry.endpoint: entry for entry in entries if entry.endpoint}
    rows = [["Session", "Accel", "Shape", "Variant", "Age", "Owner"]]
    details = []
    for session in sessions:
        entry = owners.get(session.endpoint)
        name = _display(session.name, ascii_only)
        endpoint = _display(session.endpoint, ascii_only)
        age = ""
        detail = f"endpoint  {endpoint}"
        if entry:
            hours, minutes = divmod(int(max(0, now - entry.created_at) // 60), 60)
            age = f"{hours}h {minutes}m" if hours else f"{minutes}m"
            path = Path(entry.state_file)
            if root and path.is_relative_to(root):
                path = path.relative_to(root)
            run = _display(_entry_run(entry.name) or "?", ascii_only)
            detail += f"      run  {run} ({_display(path.as_posix(), ascii_only)})"
        resources = [_display(value or "", ascii_only) for value in (session.hardware, session.shape, session.variant)]
        rows.append([name, *resources, age, "this checkout" if entry else "not recorded here"])
        details.extend(" " + part for part in _wrap(name, _WIDTH - 1))
        details.extend("   " + part for part in _wrap(detail, _WIDTH - 3))
        if entry and (command := _stop_command(endpoint, auth)):
            details.append("   stop")
            details.extend("  " + part for part in _wrap(command, _WIDTH - 2))
    return [*lines, *_table(rows, ascii_only), *details, "TABLE=end"]


def cmd_status(ctx: Ctx, _args: argparse.Namespace) -> Exit:
    """Report a counted listing alongside the records as stored, including any live run.

    Examples:
        Run ``colab_run.py status`` to print the fields, marked report and final ``NEXT=`` line.
    """
    _require_supported(ctx.host)
    listing = _listing(ctx)
    next_action = "report-and-stop"
    auth = _shown_auth(ctx.host)
    held = None
    entries: list[Entry] = []
    try:
        entries, skipped = _entries(ctx)
    except UsageError as error:
        if "ERROR=not-a-repository" not in error.lines:
            raise
        recorded = ["REGISTRY=not-read reason=not-a-repository"]
    else:
        skipped_lines = [f"REGISTRY_SKIPPED={visible_name(name)}" for name in skipped]
        live = _live_or_unreadable(ctx, entries, skipped_lines)
        # Count records once even when they name multiple candidates or belong to the supplied state file.
        held = len(entries) + len(skipped)
        recorded = [f"HELD={held}", *_report(entries, live, auth), *skipped_lines]
        if any(listing.shows_switch(entry.account) for entry in entries):
            recorded.extend(_account_lines(ctx.host))
        if held:
            next_action = "colab-session orphans"

    if not listing.counted:
        raise _uncounted_scan(ctx, listing, "status", recorded)

    lines = ["STATUS=ok"]
    if listing.balance is not None:
        lines.append(f"BALANCE={listing.balance}")
    if listing.rate is not None:
        lines.append(f"RATE={listing.rate}")
    lines.append(f"ACTIVE={len(listing.assignments)}")
    ascii_only = _ascii_only()
    for session in listing.assignments:
        name = _display(session.name, ascii_only)
        endpoint = _display(session.endpoint, ascii_only)
        lines.append(f"SESSION={name} endpoint={endpoint} hardware={_display(session.hardware, ascii_only)}")
    table = render_status(
        listing.assignments,
        now=ctx.host.clock(),
        balance=listing.balance,
        rate=listing.rate,
        held=held,
        entries=entries,
        root=ctx.root if entries else None,
        auth=auth,
        ascii_only=ascii_only,
    )
    _emit(ctx.host, *lines, *recorded, *table, f"NEXT={next_action}")
    return Exit.OK
