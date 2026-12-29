"""Stand in for ``ssh``: run the machine's own ``serve`` program in a folder that plays the machine.

Called as ``_fake_ssh.py <machine folder> <request>``. A file ``break-after`` in that folder holds how many bytes one
connection carries before it breaks; it is used once per connection.
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))

try:
    import fcntl  # noqa: F401 - the machine is a Linux one; elsewhere its lock is left out
except ImportError:
    sys.modules["fcntl"] = types.SimpleNamespace(LOCK_EX=0, LOCK_NB=0, flock=lambda *_args: None)  # type: ignore[assignment]

from _jobs.remote import receiver


class _Broken(Exception):
    """The connection is gone."""


def _limit(folder: Path, request: str) -> None:
    """Break this connection after the scripted number of bytes, in the direction the request moves them."""
    mark = folder / "break-after"
    if request == "have" or not mark.is_file():
        return
    left = [int(mark.read_text(encoding="ascii"))]
    mark.unlink()

    def spend(size: int) -> int:
        if left[0] <= 0:
            raise _Broken
        size = min(size, left[0])
        left[0] -= size
        return size

    if request.startswith("put"):
        read = os.read
        receiver.os = types.SimpleNamespace(**{**vars(os), "read": lambda fd, size: read(fd, spend(size))})
        return
    out = sys.stdout.buffer

    def write(data: bytes) -> None:
        while data:
            part = data[: spend(len(data))]
            out.write(part)
            out.flush()
            data = data[len(part) :]

    receiver.sys = types.SimpleNamespace(stdout=types.SimpleNamespace(buffer=types.SimpleNamespace(write=write)))


if __name__ == "__main__":
    machine, asked = Path(sys.argv[1]), sys.argv[2]
    _limit(machine, asked)
    try:
        sys.exit(receiver.serve(str(machine), asked))
    except _Broken:
        print("Connection reset by peer", file=sys.stderr)
        sys.exit(255)
