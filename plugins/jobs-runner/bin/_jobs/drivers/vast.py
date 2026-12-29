"""Vast.ai marketplace instances as one-shot jobs.

``vastai`` exits 0 when a request fails, so every reply is judged by its JSON. The instance removes itself at its
deadline with the instance-scoped key Vast injects, which may only start, stop or destroy that instance.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Sequence
from typing import Any

from ..masking import mask
from ..model import PRICE_SLACK, JobsError, Listing, Offer, Refused, Spec
from .base import CALL_TIMEOUT_S, CREATE_TIMEOUT_S, Driver, NoContainer, finite, one_line, usable_rate
from .remote import MAX_SCRIPT_BYTES, piped, start_command

#: The fields of an offer that hold the memory of the card and of the machine, in MiB.
_SIZES = ("gpu_ram", "cpu_ram")
#: The pinned client, here and on the rented machine.
PACKAGE = "vastai==1.15.1"
CLI = ("uvx", "--exclude-newer", "2026-12-20T00:00:00Z", "--from", PACKAGE, "vastai")
#: A fixed version, because the image's ``latest`` tag is years old and cannot use newer cards.
DEFAULT_IMAGE = "pytorch/pytorch:2.11.0-cuda12.8-cudnn9-runtime"
#: Every machine must have a driver new enough for that image, and a card its PyTorch is built for (RTX 20 and later).
_DRIVER = " cuda_vers>=12.8 compute_cap>=750"
SELF_DESTROY = 'vastai destroy instance "$CONTAINER_ID" --api-key "$CONTAINER_API_KEY" -y'
#: What the client prints when the delete was accepted; it exits 0 whether or not it was.
DESTROY_CONFIRMED = "destroying instance"
PREPARE = f"command -v vastai >/dev/null || pip install -q {PACKAGE}"
#: A GPU name as the offer query spells it, such as ``RTX_4090``; nothing else may enter the query.
_GPU = re.compile(r"[A-Za-z0-9_]{2,40}")
#: A 4xx answer: the server turned the request down, so it created nothing. A request timeout (408) says nothing.
_REJECTED = re.compile(r'"status_code": 4(?!08)\d\d\b')
#: ``vastai logs`` cuts a line at 500 characters (seen live), so the result is printed narrower.
RESULT_LINE = 400
#: Largest result archive whose lines at that width still fit the log tail asked for, with room for job output.
RESULT_MAX_BYTES = 384 * 1024
DISK_GB = 20
#: Highest traffic price, in USD per GB, of a machine rented for a copy over SSH: hosts set their own, both ways.
TRAFFIC_USD_GB = 0.03
#: What an offer must have for such a copy: a port of its own to the internet, and traffic within that price.
_REACHABLE = f" direct_port_count>=1 inet_up_cost<={TRAFFIC_USD_GB} inet_down_cost<={TRAFFIC_USD_GB}"
#: Offers beyond the cheapest that the approved price leaves room for.
SPARE_OFFERS = 2
#: Most offers one reply holds, whatever limit is asked for (seen live), and most replies one comparison reads.
PAGE, MAX_PAGES = 512, 20
#: Part of an advertised memory size that a card must report: a 24 GB card reports about 22.5.
REPORTED = 0.9


class _Failed(JobsError):
    """A request the client reports as failed; ``reply`` is its whole answer, for this module to judge, not to show."""

    reply = ""


class Vast(Driver):
    """Drive the pinned Vast CLI."""

    name = "vast"
    signs_in = True
    prepaid = True
    takes_upload = True
    takes_copies = True
    states_sizes = True
    default_image = DEFAULT_IMAGE
    disk_gb = DISK_GB
    server_bound = (
        "a started instance with the vastai CLI (a custom image needs gzip, pip and network for it) tries to destroy itself "
        "from its deadline on; any other is removed only from here"
    )

    @property
    def price_note(self) -> str:
        """Say what traffic can cost on top when files are copied: the hourly price does not hold it."""
        if not self.direct:
            return ""
        return f"Vast.ai also bills traffic, at most {TRAFFIC_USD_GB} USD per GB each way"

    @property
    def _reach(self) -> str:
        return _REACHABLE if self.direct else ""

    @property
    def _disk(self) -> str:
        return str(self.room_gb or DISK_GB)

    def _reply(self, argv: Sequence[str], judge_output: bool = True, timeout: float = CALL_TIMEOUT_S) -> str:
        status, out, err = self.run([*CLI, *argv], self.bounded(timeout), {})
        failed = status != 0 or (judge_output and '"error": true' in out) or '"error": true' in err
        if failed:
            reply = err or out
            error = _Failed(
                f"vast: {argv[0]} {argv[1] if len(argv) > 1 else ''} failed: {one_line(mask(reply, os.environ))}"
            )
            error.reply = reply
            raise error
        return out

    def _rows(self, argv: Sequence[str]) -> object:
        """Return the reply as it is; what one odd row in it means is for the reader of the rows to say."""
        out = self._reply(argv)
        try:
            return json.loads(out)
        except ValueError as error:
            raise JobsError(f"vast: the reply is not JSON ({len(out.strip())} characters)") from error

    def _offers(self, gpu: str) -> list[tuple[int, float]]:
        """Return the cheapest verified offers as (offer id, hourly price), cheapest first."""
        if not _GPU.fullmatch(gpu):
            raise JobsError(f"vast GPU name must look like RTX_4090, got {gpu!r}")
        sizes = f" cpu_cores_effective>={self.min_cpu:g}" if self.min_cpu else ""
        sizes += f" cpu_ram>={self.min_ram:g}" if self.min_ram else ""
        query = f"gpu_name={gpu} num_gpus=1{sizes}{_DRIVER}{self._reach}"
        rows = self._rows(
            ["search", "offers", query, "--storage", self._disk, "-o", "dph_total", "--limit", "8", "--raw"]
        )
        if not isinstance(rows, list):
            raise JobsError("vast reply has an unexpected shape")
        found = []
        for offer in (row for row in rows if isinstance(row, dict)):
            number, price = offer.get("id"), usable_rate(offer.get("dph_total"))
            if isinstance(number, int) and not isinstance(number, bool) and price is not None:
                found.append((number, price))
        if not found:
            raise JobsError(f"no vast offer for {gpu}, nothing is launched", "CAUSE=capacity")
        return found

    def price(self, gpu: str) -> float:
        """Return the hourly price ceiling to approve: the third cheapest offer.

        A marketplace offer can be taken between the quote and the create, so the approval leaves room for the next
        ones.
        """
        offers = self._offers(gpu)
        return offers[min(SPARE_OFFERS, len(offers) - 1)][1]

    def launch_price(self, gpu: str) -> float:
        """Return the cheapest offer: the launch goes ahead while any offer within the approved price is left."""
        return self._offers(gpu)[0][1]

    def compared(self, min_vram_gb: float, min_cpu: float, min_ram_gb: float) -> list[Offer]:
        """Return the cheapest verified machine of each card that has at least what is asked for."""
        sizes = f"gpu_ram>={min_vram_gb * REPORTED:g} cpu_ram>={min_ram_gb:g}"
        found: dict[str, Offer] = {}
        for row in self._pages(f"num_gpus=1 cpu_cores_effective>={min_cpu:g} {sizes}{_DRIVER}{self._reach}"):
            price = usable_rate(row.get("dph_total"))
            # The reply writes the name with spaces, a query takes it with underscores.
            gpu = str(row.get("gpu_name") or "").replace(" ", "_")
            if price is None or not _GPU.fullmatch(gpu) or (gpu in found and found[gpu].price_hour <= price):
                continue
            memory, ram = map(finite, map(row.get, _SIZES))
            # A query for machine memory counts 1,000 MB to the GB, so what it lets through is stated the same way.
            memory, ram = memory and memory / 1024, ram and ram / 1000
            cores, speed = finite(row.get("cpu_cores_effective")), usable_rate(row.get("dlperf"))
            found[gpu] = Offer(self.name, gpu, price, memory, cores, ram, "offered", speed=speed)
        return list(found.values())

    def _pages(self, query: str) -> Iterator[dict[str, Any]]:
        """Yield every offer of a query, cheapest first; each reply goes on at the price the one before ended with.

        Raises:
            JobsError: A reply is no list, or the offers do not end: a part of them is never taken for all.
        """
        least = 0.0
        for _ in range(MAX_PAGES):
            argv = ["search", "offers", f"{query} dph_total>={least!r}", "--storage", self._disk]
            rows = self._rows([*argv, "-o", "dph_total", "--limit", str(PAGE), "--raw"])
            if not isinstance(rows, list):
                raise JobsError("vast reply has an unexpected shape")
            kept = [row for row in rows if isinstance(row, dict)]
            yield from kept
            last = max((usable_rate(row.get("dph_total")) or 0.0 for row in kept), default=0.0)
            if len(rows) < PAGE:
                return
            if last <= least:
                break
            least = last
        raise JobsError("vast has more offers than one comparison reads; ask for a larger card or machine")

    def offers(self) -> list[Offer]:
        """Return the cheapest verified machine of each card."""
        return self.compared(0, 0, 0)

    def _user(self) -> dict[str, Any]:
        """Return the account reply, or nothing when it cannot be read; it is never quoted in an error."""
        try:
            reply = json.loads(self._reply(["show", "user", "--raw"]))
        except (JobsError, ValueError):
            return {}
        return reply if isinstance(reply, dict) else {}

    def balance(self) -> float | None:
        """Return the prepaid credit, or None when the account reply lacks it."""
        return finite(self._user().get("credit"))

    def tops_up(self) -> bool | None:
        """Say whether the account names an amount or a threshold for charging it, None when nobody can tell."""
        user = self._user()
        named = [user[key] for key in ("autobill_threshold", "autobill_amount") if key in user]
        if any(usable_rate(value) is not None for value in named):
            return True
        # A field that holds something else than a number may still mean that it does.
        return False if named and all(value in (None, "") or finite(value) is not None for value in named) else None

    def account(self) -> str:
        """Return the id of the signed-in account; the reply holds much more, none of which is kept or shown."""
        value = self._user().get("id")
        return str(value) if isinstance(value, int) and not isinstance(value, bool) else ""

    def validate(self, image: str, scripts: list[str]) -> None:
        """Refuse a script no start command can carry."""
        if any(len(script.encode("utf-8")) > MAX_SCRIPT_BYTES for script in scripts):
            raise Refused(f"a vast script is at most {MAX_SCRIPT_BYTES} bytes")

    def _program(self, spec: Spec) -> str:
        return piped(start_command(spec, SELF_DESTROY, PREPARE, RESULT_LINE, RESULT_MAX_BYTES, DESTROY_CONFIRMED))

    def check_size(self, spec: Spec) -> None:
        """Refuse files that do not fit the start command, before anybody is asked to approve them."""
        self._program(spec)

    def create(self, spec: Spec) -> str:
        """Rent the cheapest offer that is still free within the approved price and return the instance id."""
        try:
            offers = self._offers(spec.gpu)
        except JobsError as error:
            raise Refused(str(error), *error.lines) from error
        allowed = [offer for offer, price in offers if price <= spec.price_hour * PRICE_SLACK]
        if not allowed:
            raise Refused(
                f"cheapest offer is now {offers[0][1]:.3f} USD/h, above the approved {spec.price_hour:.3f}",
                "REFUSED=price",
            )
        program = self._program(spec)
        for offer in allowed:
            if self.too_late(spec):
                raise Refused("too little time is left before the deadline, nothing is launched")
            self.go_ahead()
            argv = ["create", "instance", str(offer), "--image", spec.image or DEFAULT_IMAGE, "--disk"]
            argv += [str(spec.disk_gb or DISK_GB), *(["--env", "-p 22:22"] if spec.transfer else [])]
            argv += ["--label", spec.name, "--cancel-unavail", "--raw", "--entrypoint", "bash", "--args", "-c", program]
            try:
                out = self._reply(argv, timeout=CREATE_TIMEOUT_S)
            except _Failed as error:
                if "no_such_ask" in error.reply:
                    continue
                kind = Refused if _REJECTED.search(error.reply) else JobsError
                raise kind(str(error), *error.lines) from error
            try:
                contract = json.loads(out)["new_contract"]
                if isinstance(contract, bool) or not isinstance(contract, (int, str)) or not str(contract).isdigit():
                    raise TypeError(contract)
                return str(contract)
            except (ValueError, KeyError, TypeError) as error:
                raise JobsError("vast did not return a usable instance id", "CAUSE=create-unknown") from error
        raise Refused("every vast offer within the approved price was taken, nothing is launched", "CAUSE=capacity")

    def logs(self, resource_id: str) -> str:
        """Return the newest output lines, or the host's answer for a container it has not made."""
        # The reply is the job's own output, which says nothing about the call; vastai reports errors on stderr.
        out = self._reply(["logs", resource_id, "--tail", "2000"], judge_output=False)
        # Only as the whole reply, about this very instance: a job may print the same words among its own.
        absent = f"Error response from daemon: No such container: C.{resource_id}"
        return NoContainer(out) if out.strip() == absent else out

    def endpoint(self, resource_id: str) -> tuple[str, int] | None:
        """Return the machine's public address for its SSH port once the host has mapped one."""
        rows = self._rows(["show", "instances", "--raw"])
        try:
            row = next(row for row in rows if str(row["id"]) == resource_id)
            return str(row["public_ipaddr"]).strip(), int(row["ports"]["22/tcp"][0]["HostPort"])
        except (StopIteration, KeyError, IndexError, TypeError, ValueError):
            return None

    def resources(self) -> Listing:
        """List every instance; a stopped one still bills its disk."""
        rows = self._rows(["show", "instances", "--raw"])
        return self.listed(rows, lambda row: (row["id"], row.get("label"), True))

    def stop(self, resource_id: str) -> None:
        """Destroy the instance; the client prints its confirmation only when the server said it succeeded."""
        out = self._reply(["destroy", "instance", resource_id, "-y"])
        if not re.search(rf"destroying instance {re.escape(resource_id)}(?![A-Za-z0-9])", out):
            raise JobsError(f"vast: destroy instance {resource_id} was not confirmed ({len(out.strip())} characters)")

    def stop_command(self, resource_id: str) -> str:
        """Return the hand-run destroy command."""
        return f"{' '.join(CLI)} destroy instance {resource_id} -y"

    def list_command(self) -> str:
        """Return the hand-run listing command."""
        return f"{' '.join(CLI)} show instances"
