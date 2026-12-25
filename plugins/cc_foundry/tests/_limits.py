"""The one time limit for child processes in these tests."""

from __future__ import annotations

#: Seconds before a child process or a wait counts as hung. A hang guard only: no test may prove anything with it, so it
#: is far above what a loaded Windows runner needs. A test that proves a limit fires names its own short one.
HANG_LIMIT = 60
