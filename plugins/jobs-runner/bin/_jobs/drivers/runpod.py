"""RunPod community pods as one-shot jobs.

The pod removes itself at its deadline with its own pod-scoped key, using the ``runpodctl`` that RunPod images carry;
that copy only knows the older ``remove pod`` verb. Other images have no ``runpodctl``, so they are refused.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ..masking import mask
from ..model import PRICE_SLACK, JobsError, Listing, Overpriced, Refused, Spec
from .base import CREATE_TIMEOUT_S, Driver, NoContainer, finite, one_line, usable_id, usable_rate
from .remote import MAX_SCRIPT_BYTES, start_command, wrapped

CLI = "runpodctl"
DEFAULT_IMAGE = "runpod/pytorch:1.0.3-cu1281-torch291-ubuntu2404"
SELF_DESTROY = 'runpodctl remove pod "$RUNPOD_POD_ID"'
DISK_GB = 20
#: What stands in for the output of a pod whose host cannot make its container, before the host's own words.
NOT_STARTED = "runpod has not started the container: "


class Runpod(Driver):
    """Drive ``runpodctl``."""

    name = "runpod"
    signs_in = True
    price_note = (
        "RunPod's rate is read after the create; if it cannot be read the pod keeps running with a warning, "
        "and the cap is not checked against it"
    )
    default_image = DEFAULT_IMAGE
    disk_gb = DISK_GB
    server_bound = (
        "once its container has started the pod tries to remove itself at its deadline, and keeps trying; "
        "otherwise it is removed only from this machine"
    )

    def _gpu(self, gpu: str) -> dict[str, Any]:
        # The plain list leaves out a card that is out of stock this second, so an approved card would seem not to
        # exist. A create without stock says so itself, and gives the approval back.
        rows = self.json([CLI, "gpu", "list", "--include-unavailable"])
        try:
            found = next((row for row in rows if row["gpuId"] == gpu), None)
        except (KeyError, TypeError) as error:
            raise JobsError("runpod GPU list has an unexpected shape") from error
        if found is None:
            raise JobsError(f"runpod has no GPU id {gpu!r}; run: {CLI} gpu list --include-unavailable")
        return found

    def price(self, gpu: str) -> float:
        """Return the community-cloud hourly price."""
        row = self._gpu(gpu)
        price = usable_rate(row.get("communityPricePerHr"))
        if not row.get("communityCloud") or price is None:
            raise JobsError(f"no community price for {gpu!r}, nothing is launched", "CAUSE=price-unknown")
        return price

    def balance(self) -> float | None:
        """Return the prepaid balance, or None when the account reply lacks it."""
        try:
            reply = json.loads(self.call([CLI, "user"]))
        except (JobsError, ValueError):
            # An account reply is never quoted in an error; without a balance the quote says so.
            return None
        return finite(reply.get("clientBalance")) if isinstance(reply, dict) else None

    def account(self) -> str:
        """Return the id of the signed-in account; the reply also holds an address, which is never kept or shown."""
        try:
            reply = json.loads(self.call([CLI, "user"]))
        except (JobsError, ValueError):
            return ""
        value = reply.get("id") if isinstance(reply, dict) else None
        return value if isinstance(value, str) else ""

    def validate(self, image: str, scripts: list[str]) -> None:
        """Refuse an image that could not remove itself and a script no start command can carry."""
        if image and not image.startswith("runpod/"):
            raise Refused(f"image {image!r} carries no runpodctl, so the pod could not remove itself")
        if any(len(script.encode("utf-8")) > MAX_SCRIPT_BYTES for script in scripts):
            raise Refused(f"a runpod script is at most {MAX_SCRIPT_BYTES} bytes")

    def create(self, spec: Spec) -> str:
        """Create the pod with the job as its start command and return its id."""
        image = spec.image or DEFAULT_IMAGE
        if not image.startswith("runpod/"):
            raise Refused(f"image {image!r} carries no runpodctl, so the pod could not remove itself")
        argv = [CLI, "pod", "create", "--cloud-type", "COMMUNITY", "--gpu-id", spec.gpu, "--image", image]
        argv += ["--ssh=false", "--container-disk-in-gb", str(DISK_GB), "--name", spec.name]
        argv += ["--docker-args", wrapped(start_command(spec, SELF_DESTROY))]
        try:
            reply = self.json(argv, timeout=CREATE_TIMEOUT_S)
        except JobsError as error:
            if "no longer any instances available" in str(error):
                raise Refused(str(error), "CAUSE=capacity") from error
            raise
        pod = reply.get("id") if isinstance(reply, dict) else None
        if not isinstance(pod, str) or not usable_id(pod):
            raise JobsError("runpod did not return a pod id", "CAUSE=create-unknown")
        return pod

    def verify(self, resource_id: str, spec: Spec) -> list[str]:
        """Refuse a pod billed above the approved price; the create call takes no price ceiling.

        Returns:
            A warning when no rate above 0 could be read: the pod is still bounded by its deadline, and one slow read
            must not end a good job.
        """
        try:
            pod = self.json([CLI, "pod", "get", resource_id])
        except JobsError:
            return ["the pod's hourly rate could not be read, so it is not confirmed to match the approved price"]
        rate = usable_rate(pod.get("costPerHr")) if isinstance(pod, dict) else None
        if rate is None:
            return [
                "the provider's reply gives no usable hourly rate for the pod, so it is not confirmed to match the "
                "approved price"
            ]
        if spec.price_hour and rate > spec.price_hour * PRICE_SLACK:
            raise Overpriced(
                f"the pod bills {rate:.3f} USD/h, above the approved {spec.price_hour:.3f}; removing it",
                "REFUSED=price",
                rate=rate,
            )
        return []

    def logs(self, resource_id: str) -> str:
        """Return the container's output lines, or the host's last failure while it cannot make the container."""
        lines, failure, started = [], "", False
        for raw in self.call([CLI, "pod", "logs", resource_id]).splitlines():
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("source") == "container":
                lines.append(str(record.get("line", "")))
            elif isinstance(record, dict) and record.get("source") == "system":
                system = str(record.get("line", ""))
                started = started or system.lower().startswith("start container")
                if system.lower().startswith(("error creating container", "error response from daemon")):
                    failure = system
        # A new try to make the container says nothing about the last failure; only a start ends it. A container that
        # was started once is a job that may run in silence, whatever the host reports later.
        if failure and not started and not lines:
            return NoContainer(f"{NOT_STARTED}{one_line(mask(failure, os.environ))}\n")
        # A JSON escape can name half a character, which no file could be written with.
        return "".join(f"{line}\n" for line in lines).encode("utf-8", "replace").decode("utf-8")

    def resources(self) -> Listing:
        """List every pod; an existing pod bills whatever state it reports."""
        rows = self.json([CLI, "pod", "list", "--all"])
        return self.listed(rows, lambda row: (row["id"], row.get("name"), True))

    def stop(self, resource_id: str) -> None:
        """Delete the pod; a stopped pod would still bill for its disk."""
        self.call([CLI, "pod", "delete", resource_id])

    def stop_command(self, resource_id: str) -> str:
        """Return the hand-run delete command."""
        return f"{CLI} pod delete {resource_id}"

    def list_command(self) -> str:
        """Return the hand-run listing command."""
        return f"{CLI} pod list --all"
