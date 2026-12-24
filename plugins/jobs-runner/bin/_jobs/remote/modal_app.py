"""Modal app the modal driver launches detached: unpack the upload and run the job program.

The driver passes settings through ``AIRIG_*`` variables. Modal imports this module again inside the container, where
only the variables baked into the image are set, so every other read has a default.
"""

from __future__ import annotations

import io
import os
import signal
import subprocess
import tarfile
import tempfile
import time
import zlib
from pathlib import Path

import modal

NAME = os.environ.get("AIRIG_NAME", "airig-job")
GPU = os.environ.get("AIRIG_GPU") or None
TIMEOUT = int(os.environ.get("AIRIG_TIMEOUT", "60"))
IMAGE = os.environ.get("AIRIG_IMAGE", "")
# Baked into the image below: the container must declare the same secrets the client did, or Modal refuses to start it.
SECRETS = [name for name in os.environ.get("AIRIG_SECRETS", "").split(",") if name]
# Each pair is (request, limit): equal values, so usage cannot exceed what the quote priced.
CPU = (float(os.environ.get("AIRIG_CORES", "2")),) * 2
MEMORY = (int(os.environ.get("AIRIG_MEMORY_MIB", "8192")),) * 2
#: Seconds after the job's own time for ending it and for packing and printing the result.
GRACE_S = 30

_image = modal.Image.from_registry(IMAGE) if IMAGE else modal.Image.debian_slim(python_version="3.12")
app = modal.App(NAME, image=_image.env({"AIRIG_SECRETS": ",".join(SECRETS)}))


def _seconds_to_deadline(name: str) -> int | None:
    """Return the seconds left until the deadline in a job name (``airig-<epoch>-<hex>``), or None for another name."""
    parts = name.split("-")
    if len(parts) == 3 and parts[0] == "airig" and parts[1].isdigit():
        return int(parts[1]) - int(time.time())
    return None


def _prepared(program: str, archive: bytes) -> tuple[str, Path]:
    """Unpack the upload into a fresh directory and write the program beside it, and return both places."""
    folder = tempfile.mkdtemp(prefix="airig-")
    if archive:
        # The archive was built by the client from its own checkout.
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
            # A custom image may run a Python without extraction filters.
            options = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            bundle.extractall(folder, **options)  # noqa: S202
    # A file, not an argument: one argument has a size limit that a long script exceeds.
    runner = Path(tempfile.mkdtemp()) / "job.sh"
    runner.write_text(program, encoding="utf-8")
    return folder, runner


@app.function(
    gpu=GPU,
    cpu=CPU,
    memory=MEMORY,
    timeout=TIMEOUT + GRACE_S + 15,
    secrets=[modal.Secret.from_name(name) for name in SECRETS],
)
def job(program: str, seconds: int, archive: bytes, name: str) -> None:
    """Run ``program`` in a fresh directory holding the upload; the program prints the exit marker itself.

    Neither the job nor the packing of its result runs past the deadline its name carries, whenever this container
    started: a late start or a restart gets what is left before the packing time, and nothing runs without any left.
    """
    try:
        folder, runner = _prepared(program, archive)
        # Read after the unpacking, which takes its part of the time that is left.
        left = _seconds_to_deadline(name)
        seconds = seconds if left is None else min(seconds, left - GRACE_S)
        if seconds <= 0:
            print(f"\nAIRIG_TIMED_OUT {name}\nAIRIG_EXIT=124 {name}", flush=True)
            return
        # launch-ok: fixed shell inside the Modal Linux container, bounded here and by the Function timeout.
        child = subprocess.Popen(  # noqa: S603
            ["bash", str(runner), str(seconds)],  # noqa: S607
            cwd=folder,
            start_new_session=True,
        )
    except (OSError, EOFError, tarfile.TarError, zlib.error):
        # A damaged upload, a full disk or an image without bash: the job never ran, so say so, or it reads as lost.
        print(f"\nAIRIG_SUPERVISOR_FAILED {name}\nAIRIG_EXIT=127 {name}", flush=True)
        return
    with child:
        try:
            # launch-ok: the whole process group is killed below on timeout.
            child.wait(timeout=seconds + GRACE_S)
        except subprocess.TimeoutExpired:
            # The whole group: a packer or a background process must not outlive the reported timeout.
            os.killpg(child.pid, signal.SIGKILL)
            print(f"\nAIRIG_TIMED_OUT {name}\nAIRIG_EXIT=124 {name}", flush=True)


@app.local_entrypoint()
def main() -> None:
    """Start the job and return at once; ``modal run -d`` keeps it running without this client."""
    archive = os.environ.get("AIRIG_ARCHIVE")
    job.spawn(
        Path(os.environ["AIRIG_PROGRAM"]).read_text(encoding="utf-8"),
        TIMEOUT,
        Path(archive).read_bytes() if archive else b"",
        NAME,
    )
