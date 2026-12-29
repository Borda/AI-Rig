"""Take a job's files over SSH on the rented machine, and hand its results back the same way.

The machine makes its own SSH host key and prints the public half in its output, which the client reads through the
provider's signed-in interface: that is how the client knows it talks to this machine. The one key let in was made for
this job, and all it can do is run ``serve`` below: say how much has arrived, add to it, or read the result archive.

Imports only the standard library and runs on Python 3.7 and newer.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time

#: Lines the client reads: the machine's public host key, and why no job was started.
HOST_KEY, TRANSFER_FAILED = "AIRIG_HOST_KEY", "AIRIG_TRANSFER_FAILED"
UPLOADED = "AIRIG_UPLOADED"
#: Names inside the transfer folder.
PARTIAL, ACCEPTED, RESULT = "upload.part", "upload.ok", "result.tgz"
#: Longest an SSH server may take to install, and seconds between two looks at what has arrived.
INSTALL_S, POLL_S = 300, 1
CHUNK = 1024 * 1024
#: Exit statuses of ``serve``: the offset is not where the file ends, another copy is still writing, no such request.
WRONG_OFFSET, BUSY, REFUSED = 3, 4, 5

CONFIG = """\
Port 22
HostKey {folder}/host_key
AuthorizedKeysFile {folder}/authorized_keys
PubkeyAuthentication yes
AuthenticationMethods publickey
PermitRootLogin forced-commands-only
PasswordAuthentication no
ChallengeResponseAuthentication no
UsePAM no
StrictModes no
AllowTcpForwarding no
AllowStreamLocalForwarding no
PermitUserEnvironment no
AllowAgentForwarding no
X11Forwarding no
PermitTunnel no
PermitTTY no
PidFile none
LogLevel QUIET
LoginGraceTime 20
MaxStartups 100:30:300
ClientAliveInterval 15
ClientAliveCountMax 4
"""


class Failed(Exception):
    """The files cannot be taken; the text is the word the client reads."""


def say(marker: str, *words: str) -> None:
    """Write one line for the client, on a line of its own."""
    sys.stdout.write("\n" + " ".join((marker, *words)) + "\n")
    sys.stdout.flush()


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _server() -> str:
    """Return the SSH server of this machine, installed first where the image has none."""
    path = os.environ.get("PATH", "") + ":/usr/sbin:/usr/local/sbin:/sbin"
    # launch-ok: this looks on the rented Linux machine, which has no shared helper.
    found = shutil.which("sshd", path=path)
    if found is None and shutil.which("apt-get"):  # launch-ok: as above
        env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
        steps = (["apt-get", "update"], ["apt-get", "install", "-y", "--no-install-recommends", "openssh-server"])
        for step in steps:
            # launch-ok: fixed commands on the rented Linux machine, bounded.
            subprocess.run(  # noqa: S603
                step,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=INSTALL_S,
                check=True,
            )
        found = shutil.which("sshd", path=path)  # launch-ok: as above
    if found is None:
        raise Failed("no-ssh")
    return os.path.realpath(found)


def listen(folder: str, client_key: str):
    """Start an SSH server that lets in one key for one program, and return it and this machine's public host key."""
    server = _server()
    host_key = os.path.join(folder, "host_key")
    if not os.path.exists(host_key):
        # launch-ok: fixed command on the rented Linux machine, bounded.
        subprocess.run(  # noqa: S603
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "", "-f", host_key],  # noqa: S607
            stdin=subprocess.DEVNULL,
            timeout=60,
            check=True,
        )
    program = f"{sys.executable} -I {os.path.join(folder, 'receiver.py')} serve {folder}"
    with open(os.path.join(folder, "authorized_keys"), "w", encoding="ascii") as handle:
        handle.write(f'restrict,command="{program}" {client_key}\n')
    config = os.path.join(folder, "sshd_config")
    with open(config, "w", encoding="ascii") as handle:
        handle.write(CONFIG.format(folder=folder))
    os.makedirs("/run/sshd", mode=0o755, exist_ok=True)
    with open(os.path.join(folder, "sshd.log"), "ab") as log:
        # launch-ok: the server lives as long as this machine; it is not part of the job.
        child = subprocess.Popen(  # noqa: S603
            [server, "-D", "-e", "-f", config], stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True
        )
    time.sleep(1)
    if child.poll() is not None:
        raise Failed("no-ssh")
    with open(host_key + ".pub", encoding="ascii") as handle:
        return child, " ".join(handle.read().split()[:2])


def _digest(path: str) -> str:
    found = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            found.update(chunk)
    return found.hexdigest()


def take(folder: str, size: int, sha256: str, until: float) -> None:
    """Wait for the whole archive and accept it only with the digest the user approved.

    One with another digest is dropped, so the client sends it again while there is time.
    """
    partial = os.path.join(folder, PARTIAL)
    while True:
        if _size(partial) >= size:
            if _size(partial) == size and _digest(partial) == sha256:
                with open(os.path.join(folder, ACCEPTED), "w", encoding="ascii"):
                    return
            os.unlink(partial)
        if time.time() >= until:
            raise Failed("late")
        time.sleep(POLL_S)


def unpack(folder: str, target: str) -> None:
    """Unpack the accepted archive into the job's folder and drop it, which frees its part of the disk."""
    partial = os.path.join(folder, PARTIAL)
    try:
        with tarfile.open(partial, mode="r:gz") as bundle:
            options = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}
            bundle.extractall(target, **options)  # noqa: S202 - the approved digest names this archive
        os.unlink(partial)
    except (OSError, EOFError, tarfile.TarError) as error:
        raise Failed("unpack") from error


def receive(folder: str, target: str) -> int:
    """Open the way in, wait for the files and unpack them; return 0 once the job can start."""
    with open(os.path.join(folder, "transfer.json"), encoding="utf-8") as handle:
        job = json.load(handle)
    for name in (PARTIAL, ACCEPTED, RESULT):
        # What a container before this one was sent went with its files.
        if os.path.exists(os.path.join(folder, name)):
            os.unlink(os.path.join(folder, name))
    try:
        try:
            _, host_key = listen(folder, job["client_key"])
        except (OSError, subprocess.SubprocessError) as error:
            raise Failed("no-ssh") from error
        say(HOST_KEY, host_key, job["name"])
        if job["size"]:
            take(folder, job["size"], job["sha256"], job["until"])
            unpack(folder, target)
            say(UPLOADED, job["name"])
    except Failed as error:
        say(TRANSFER_FAILED, str(error), job["name"])
        return 1
    return 0


def _put(folder: str, offset: int, size: int) -> int:
    """Add standard input to what has arrived, from exactly where it ends and never past the announced size."""
    import fcntl  # only this machine, a Linux one, runs this

    with open(os.path.join(folder, PARTIAL), "ab") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return BUSY
        have = os.fstat(handle.fileno()).st_size
        if have != offset:
            return WRONG_OFFSET
        while have < size:
            # Whatever has come is written at once, so a broken connection costs nothing that arrived.
            chunk = os.read(0, min(CHUNK, size - have))
            if not chunk:
                break
            handle.write(chunk)
            handle.flush()
            have += len(chunk)
    return 0


def serve(folder: str, request: str) -> int:
    """Answer one request of the client; anything but these three is refused."""
    words = request.split()
    with open(os.path.join(folder, "transfer.json"), encoding="utf-8") as handle:
        size = json.load(handle)["size"]
    if words == ["have"]:
        done = os.path.exists(os.path.join(folder, ACCEPTED))
        print(size if done else min(size, _size(os.path.join(folder, PARTIAL))), "whole" if done else "part")
        return 0
    if len(words) == 2 and words[1].isdigit() and words[0] == "put":
        return REFUSED if os.path.exists(os.path.join(folder, ACCEPTED)) else _put(folder, int(words[1]), size)
    if len(words) == 2 and words[1].isdigit() and words[0] == "get":
        with open(os.path.join(folder, RESULT), "rb") as handle:
            handle.seek(int(words[1]))
            shutil.copyfileobj(handle, sys.stdout.buffer, CHUNK)
        return 0
    return REFUSED


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        sys.exit(serve(sys.argv[2], os.environ.get("SSH_ORIGINAL_COMMAND", "")))
    sys.exit(receive(sys.argv[2], sys.argv[3]))
