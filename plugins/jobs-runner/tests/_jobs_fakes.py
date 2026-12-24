"""A provider held in memory and a clock that moves only on sleep."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))

from _jobs.drivers.base import Driver
from _jobs.lifecycle import Clock
from _jobs.model import JobsError, Refused, Resource, Spec

NOW = 1_800_000_000
#: What the machine prints before a job runs, the proof that its container came up.
STARTED_LINE = "AIRIG_STARTED airig-1800000660-abc123\n"


class Killed(BaseException):
    """A kill no handler sees: it passes every ``except Exception`` and every interrupt shield."""


@dataclass
class FakeDriver(Driver):
    """A provider held in memory, with each way it can fail switched on by a flag."""

    name = "fake"
    scope_keys = ("profile",)
    items: dict[str, Resource] = field(default_factory=dict)
    output: str = ""
    fail_create: str = ""
    stop_fails: bool = False
    #: A stop that the process is killed in the middle of.
    stop_kills: bool = False
    list_fails: bool = False
    stopped: list[str] = field(default_factory=list)
    #: Ids whose stop fails while the others succeed.
    stop_fails_for: set[str] = field(default_factory=set)
    #: The account the provider's CLI is signed in to.
    account_id: str = ""
    #: What a listing under the pinned profile ``work`` shows instead of ``items``.
    work: dict[str, Resource] = field(default_factory=dict)
    #: Scripted behaviour of the next listings, one entry each: "fail" or "interrupt"; shared by copies of the driver.
    listing_script: list[str] = field(default_factory=list)

    def account(self) -> str:
        """Return the scripted account."""
        return self.account_id

    def create(self, spec: Spec) -> str:
        """Add a resource; ``fail_create`` chooses whether it fails before or after it exists."""
        if self.fail_create == "before":
            raise Refused("refused")
        if self.fail_create == "unknown":
            raise JobsError("no answer")
        self.items["id-1"] = Resource("id-1", spec.name, True)
        if self.fail_create == "after":
            raise JobsError("reply lost")
        if self.fail_create == "interrupt":
            raise KeyboardInterrupt
        return "id-1"

    def logs(self, resource_id: str) -> str:
        """Return the scripted output."""
        return self.output

    def resources(self) -> list[Resource]:
        """List the resources, or fail."""
        step = self.listing_script.pop(0) if self.listing_script else ""
        if step == "interrupt":
            raise KeyboardInterrupt
        if self.list_fails or step == "fail":
            raise JobsError("listing failed")
        return list((self.work if self.pinned.get("profile") == "work" else self.items).values())

    def stop(self, resource_id: str) -> None:
        """Remove the resource, or fail and keep it."""
        if self.stop_kills:
            raise Killed
        if self.stop_fails or resource_id in self.stop_fails_for:
            raise JobsError("stop refused")
        self.stopped.append(resource_id)
        (self.work if self.pinned.get("profile") == "work" else self.items).pop(resource_id, None)

    def stop_command(self, resource_id: str) -> str:
        """Return a recognisable command."""
        return f"fake stop {resource_id}"

    def list_command(self) -> str:
        """Return a recognisable command."""
        return "fake list"


@dataclass
class FakeClock:
    """Time that moves only when something sleeps."""

    at: float = NOW

    def clock(self) -> Clock:
        """Return the lifecycle's clock over this time."""
        return Clock(now=lambda: self.at, sleep=self._sleep)

    def _sleep(self, seconds: float) -> None:
        self.at += seconds
