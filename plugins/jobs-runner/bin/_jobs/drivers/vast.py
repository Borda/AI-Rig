"""Vast.ai marketplace instances as one-shot jobs.

``vastai`` exits 0 when a request fails, so every reply is judged by its JSON. The instance removes itself at its
deadline with the instance-scoped key Vast injects, which may only start, stop or destroy that instance.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence

from ..masking import mask
from ..model import PRICE_SLACK, JobsError, Listing, Refused, Spec
from .base import CALL_TIMEOUT_S, CREATE_TIMEOUT_S, Driver, NoContainer, one_line, usable_rate
from .remote import MAX_SCRIPT_BYTES, piped, start_command

#: The pinned client, here and on the rented machine.
PACKAGE = "vastai==1.15.1"
CLI = ("uvx", "--exclude-newer", "2026-12-20T00:00:00Z", "--from", PACKAGE, "vastai")
DEFAULT_IMAGE = "pytorch/pytorch:latest"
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
#: Offers beyond the cheapest that the approved price leaves room for.
SPARE_OFFERS = 2


class _Failed(JobsError):
    """A request the client reports as failed; ``reply`` is its whole answer, for this module to judge, not to show."""

    reply = ""


class Vast(Driver):
    """Drive the pinned Vast CLI."""

    name = "vast"
    signs_in = True
    default_image = DEFAULT_IMAGE
    disk_gb = DISK_GB
    server_bound = (
        "once its container has started and has the vastai CLI (a custom image needs pip and network for it) "
        "the instance tries to destroy itself at its deadline, and keeps trying; otherwise it is removed only from "
        "this machine"
    )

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
        query = f"gpu_name={gpu} num_gpus=1"
        rows = self._rows(
            ["search", "offers", query, "--storage", str(DISK_GB), "-o", "dph_total", "--limit", "8", "--raw"]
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

    def account(self) -> str:
        """Return the id of the signed-in account; the reply holds much more, none of which is kept or shown."""
        try:
            reply = json.loads(self._reply(["show", "user", "--raw"]))
        except (JobsError, ValueError):
            return ""
        value = reply.get("id") if isinstance(reply, dict) else None
        return str(value) if isinstance(value, int) and not isinstance(value, bool) else ""

    def validate(self, image: str, scripts: list[str]) -> None:
        """Refuse a script no start command can carry."""
        if any(len(script.encode("utf-8")) > MAX_SCRIPT_BYTES for script in scripts):
            raise Refused(f"a vast script is at most {MAX_SCRIPT_BYTES} bytes")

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
        command = start_command(spec, SELF_DESTROY, PREPARE, RESULT_LINE, RESULT_MAX_BYTES, DESTROY_CONFIRMED)
        program = piped(command)
        for offer in allowed:
            if self.too_late(spec):
                raise Refused("too little time is left before the deadline, nothing is launched")
            argv = ["create", "instance", str(offer), "--image", spec.image or DEFAULT_IMAGE, "--disk", str(DISK_GB)]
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
