"""Run a hook at one fixed instant, so no result depends on the date, the time zone or how fast the host is.

A hook that compares a stored timestamp with ``Date.now()`` sees the seconds its own start took. On a busy machine that
moves a record across an age limit. The tests give node a preloaded clock instead and derive every timestamp from
:data:`NOW`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

#: The instant every frozen hook run sees: midday UTC, so no time zone puts it on another day than intended.
NOW = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)

_CLOCK = """const RealDate = Date;
globalThis.Date = class extends RealDate {
  constructor(...args) { super(...(args.length ? args : [%d])); }
  static now() { return %d; }
};
"""


def ago(seconds: float) -> datetime:
    """Return the instant ``seconds`` before :data:`NOW`.

    Examples:
        >>> ago(90).isoformat()
        '2026-01-15T11:58:30+00:00'
    """
    return NOW - timedelta(seconds=seconds)


def node_clock_args(directory: Path) -> tuple[str, str]:
    """Write the frozen clock into ``directory`` and return the node options that preload it."""
    script = directory / "frozen-clock.cjs"
    stamp = int(NOW.timestamp() * 1000)
    script.write_text(_CLOCK % (stamp, stamp), encoding="utf-8")
    return ("--require", str(script))
