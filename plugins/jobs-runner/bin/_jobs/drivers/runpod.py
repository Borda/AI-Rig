"""RunPod pods as one-shot jobs: community cloud, or secure cloud for a card only that one has.

The pod removes itself at its deadline with its own pod-scoped key, using the ``runpodctl`` that RunPod images carry;
that copy only knows the older ``remove pod`` verb. Other images have no ``runpodctl``, so they are refused.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ..masking import mask
from ..model import PRICE_SLACK, JobsError, Listing, Offer, Overpriced, Refused, Spec
from .base import CREATE_TIMEOUT_S, Driver, ImageRefused, NoContainer, finite, one_line, usable_id, usable_rate
from .remote import MAX_SCRIPT_BYTES, start_command, wrapped

CLI = "runpodctl"
DEFAULT_IMAGE = "runpod/pytorch:1.0.3-cu1281-torch291-ubuntu2404"
SELF_DESTROY = 'runpodctl remove pod "$RUNPOD_POD_ID"'
DISK_GB = 20
#: What stands in for the output of a pod whose host cannot make its container, before the host's own words.
NOT_STARTED = "runpod has not started the container: "
#: Words of the host's own lines that say the image cannot be had: no later try brings it.
_IMAGE_REFUSED = (
    "image_auth_error",
    "unauthorized to use image",
    "pull access denied",
    "manifest unknown",
    "repository does not exist",
)
#: Words of a refused create that say no machine has room for the pod: nothing was rented.
_NO_CAPACITY = ("no longer any instances available", "does not have the resources to deploy your pod")


class Runpod(Driver):
    """Drive ``runpodctl``."""

    name = "runpod"
    signs_in = True
    prepaid = True
    takes_upload = True
    takes_copies = True
    price_note = "If RunPod then names no rate, the pod goes on with a warning"
    default_image = DEFAULT_IMAGE
    disk_gb = DISK_GB
    server_bound = (
        "a started pod with gzip tries to remove itself from its deadline on; any other is removed only from here"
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

    def _terms(self, row: dict[str, Any]) -> tuple[str, float] | None:
        """Return the cloud a card is rented in and its hourly price there, or None when neither cloud has a price.

        Only the secure cloud promises a pod a public address, which a copy over SSH needs.
        """
        for cloud in ("secure",) if self.direct else ("community", "secure"):
            price = usable_rate(row.get(f"{cloud}PricePerHr"))
            if row.get(f"{cloud}Cloud") and price is not None:
                return cloud, price
        return None

    def price(self, gpu: str) -> float:
        """Return the hourly price in the community cloud, or in the secure cloud for a card only that one has."""
        terms = self._terms(self._gpu(gpu))
        if terms is None:
            where = "the secure cloud, which large files need" if self.direct else "either cloud"
            raise JobsError(f"no price for {gpu!r} in {where}, nothing is launched", "CAUSE=price-unknown")
        self.tier = f"{terms[0]} cloud"
        return terms[1]

    def offers(self) -> list[Offer]:
        """Return every card with a price; the list says nothing about CPU cores and memory."""
        rows = self.json([CLI, "gpu", "list", "--include-unavailable"])
        if not isinstance(rows, list):
            raise JobsError("runpod GPU list has an unexpected shape")
        found = []
        for row in (row for row in rows if isinstance(row, dict) and isinstance(row.get("gpuId"), str)):
            terms = self._terms(row)
            if terms:
                stock = str(row.get("stockStatus") or "in stock").lower() if row.get("available") else "none"
                memory = finite(row.get("memoryInGb"))
                found.append(Offer(self.name, row["gpuId"], terms[1], memory, None, None, stock, f"{terms[0]} cloud"))
        return found

    def _user(self) -> dict[str, Any]:
        """Return the account reply, or nothing when it cannot be read; it is never quoted in an error."""
        try:
            reply = json.loads(self.call([CLI, "user"]))
        except (JobsError, ValueError):
            return {}
        return reply if isinstance(reply, dict) else {}

    def balance(self) -> float | None:
        """Return the prepaid balance, or None when the account reply lacks it; the quote then says so."""
        return finite(self._user().get("clientBalance"))

    def account(self) -> str:
        """Return the id of the signed-in account; the reply also holds an address, which is never kept or shown."""
        value = self._user().get("id")
        return value if isinstance(value, str) else ""

    def validate(self, image: str, scripts: list[str]) -> None:
        """Refuse an image that could not remove itself and a script no start command can carry."""
        if image and not image.startswith("runpod/"):
            raise Refused(f"image {image!r} carries no runpodctl, so the pod could not remove itself")
        if any(len(script.encode("utf-8")) > MAX_SCRIPT_BYTES for script in scripts):
            raise Refused(f"a runpod script is at most {MAX_SCRIPT_BYTES} bytes")

    def check_size(self, spec: Spec) -> None:
        """Refuse files that do not fit the start command, before anybody is asked to approve them."""
        start_command(spec, SELF_DESTROY)

    def create(self, spec: Spec) -> str:
        """Create the pod with the job as its start command and return its id."""
        image = spec.image or DEFAULT_IMAGE
        if not image.startswith("runpod/"):
            raise Refused(f"image {image!r} carries no runpodctl, so the pod could not remove itself")
        cloud = "SECURE" if spec.tier == "secure cloud" else "COMMUNITY"
        argv = [CLI, "pod", "create", "--cloud-type", cloud, "--gpu-id", spec.gpu, "--image", image]
        argv += ["--ssh=false", "--container-disk-in-gb", str(spec.disk_gb or DISK_GB), "--name", spec.name]
        argv += ["--ports", "22/tcp"] if spec.transfer else []
        argv += ["--docker-args", wrapped(start_command(spec, SELF_DESTROY))]
        try:
            reply = self.json(argv, timeout=CREATE_TIMEOUT_S)
        except JobsError as error:
            if any(words in str(error) for words in _NO_CAPACITY):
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
        lines, failure, started, refused = [], "", False, False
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
                hopeless = any(words in system.lower() for words in _IMAGE_REFUSED)
                if hopeless or system.lower().startswith(("error creating container", "error response from daemon")):
                    failure, refused = system, hopeless
        # A new try to make the container says nothing about the last failure; only a start ends it. A container that
        # was started once is a job that may run in silence, whatever the host reports later.
        if failure and not started and not lines:
            said = f"{NOT_STARTED}{one_line(mask(failure, os.environ))}\n"
            return ImageRefused(said) if refused else NoContainer(said)
        # A JSON escape can name half a character, which no file could be written with.
        return "".join(f"{line}\n" for line in lines).encode("utf-8", "replace").decode("utf-8")

    def endpoint(self, resource_id: str) -> tuple[str, int] | None:
        """Return the pod's public address for its SSH port once RunPod has mapped one."""
        pod = self.json([CLI, "pod", "get", resource_id])
        found = pod.get("ssh") if isinstance(pod, dict) else None
        host, port = (found.get("ip"), found.get("port")) if isinstance(found, dict) else (None, None)
        return (host, port) if isinstance(host, str) and type(port) is int else None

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
