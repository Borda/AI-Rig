"""A provider held in memory and a clock that moves only on sleep."""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from _jobs.drivers.base import Driver
from _jobs.lifecycle import Clock
from _jobs.model import JobsError, Refused, Resource, Spec, experiment_name

NOW = 1_800_000_000
#: What the machine prints before a job runs, the proof that its container came up.
STARTED_LINE = "AIRIG_STARTED airig-1800000660-abc123\n"


def wait_until(condition: Callable[[], bool], limit_s: float = 60) -> bool:
    """Wait for something a real process does, and say whether it came in time."""
    until = time.monotonic() + limit_s
    while not condition() and time.monotonic() < until:
        time.sleep(0.05)
    return condition()


class LockClock:
    """The clock of the file locks: it stands still, so no wait gives up, and it tells when a lock was found taken."""

    def __init__(self) -> None:
        self.refused = threading.Event()

    def monotonic(self) -> float:
        """Return the one time there is."""
        return 0.0

    def sleep(self, seconds: float) -> None:
        """Pause between two tries for a lock another holder has."""
        self.refused.set()
        time.sleep(seconds)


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

    def clock(self, sleep: Callable[[float], None] | None = None) -> Clock:
        """Return the lifecycle's clock over this time; ``sleep`` stands in for the plain one that only moves it."""
        return Clock(now=lambda: self.at, sleep=sleep or self._sleep)

    def _sleep(self, seconds: float) -> None:
        self.at += seconds


RATES = {"cpu_hour_cost": "0.05", "mem_gib_hour_cost": "0.01", "gpu_hour_cost_t4": "0.54"}


class Machine:
    """Scripted Modal client with one container that takes experiments and answers with scripted output."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.apps: list[dict[str, str]] = []
        self.containers = ["ta-1"]
        self.output = ""
        #: What the container says to a hand-over, and what the client's own status is then.
        self.answer, self.status = "AIRIG_QUEUED", 0
        self.taken: list[tuple[str, str, str]] = []
        #: The containers experiments were sent to, and whether the client cannot list them.
        self.told: list[str] = []
        self.unlisted = False
        #: Run when an experiment is taken, before the answer goes out.
        self.on_take: Callable[[str], None] = lambda _number: None

    def __call__(self, argv, timeout, env):
        """Answer one client call."""
        words = list(argv[argv.index("modal") + 1 :])
        self.calls.append(words)
        if words[:2] == ["billing", "rates"]:
            return 0, json.dumps(RATES), ""
        if words[0] == "run":
            self.apps = [{"app_id": "ap-1", "description": env["AIRIG_NAME"], "state": "ephemeral (detached)"}]
        if words[:2] == ["app", "stop"]:
            self.apps = [{**app, "state": "stopped"} for app in self.apps]
        if words[:2] == ["app", "list"]:
            return 0, json.dumps(self.apps), ""
        if words[:2] == ["app", "logs"]:
            tail = int(words[words.index("--tail") + 1])
            return 0, "".join(self.output.splitlines(keepends=True)[-tail:]), ""
        if words[:2] == ["container", "list"]:
            if self.unlisted:
                return 1, "", "connection lost\n"
            return 0, json.dumps([{"container_id": item, "app_id": "ap-1"} for item in self.containers]), ""
        if words[:2] == ["container", "exec"]:
            if words[2:4] != ["--no-pty", "--"]:
                # The client reads what follows the container's id as its own options.
                return 2, "", "No such option: -I\n"
            self.told.append(words[4])
            inbox, number, payload = *words[-3:-1], base64.b64decode(words[-1]).decode("utf-8")
            self.taken.append((inbox, number, payload))
            self.on_take(number)
            return self.status, f"{self.answer}\n", "" if self.status == 0 else "connection lost\n"
        return 0, "", ""

    def ended(self, number: int, code: int = 0) -> None:
        """Print the exit line of one experiment."""
        self.output += f"step of {number}\nAIRIG_EXIT={code} {experiment_name(self.name, number)}\n"

    @property
    def name(self) -> str:
        """Return the name of the one job."""
        return self.apps[0]["description"]
