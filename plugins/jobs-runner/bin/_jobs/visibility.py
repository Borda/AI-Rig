"""Whether a checkout belongs to a public repository, asked of its host without any sign-in.

Local files of a public project are not private because they are uncommitted, so they may go to a rented machine of
another party. Files of any other project may, once the user says so.
"""

from __future__ import annotations

import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .files import _git
from .model import JobsError

#: Seconds the repository host may take to answer.
ASK_TIMEOUT_S = 15
#: Hosts anyone can reach. Any other may answer without a sign-in only because this computer is inside its network, and
#: nothing seen from here tells the two apart: a company's server can have a public address and still be closed.
_OPEN_HOSTS = frozenset(("github.com", "gitlab.com", "bitbucket.org", "codeberg.org", "huggingface.co", "git.sr.ht"))
#: What git writes for a remote: ``git@host:owner/name``, or a URL with an optional user part and port.
_SHORT = re.compile(r"(?:[^@/\s]+@)?(?P<host>[A-Za-z0-9.-]+):(?!//)(?P<path>[^\s?#]+)")
_LONG = re.compile(
    r"(?P<way>https|ssh|git)://(?:[^@/\s]+@)?(?P<host>[A-Za-z0-9.-]+)(?::(?P<port>\d{1,5}))?/(?P<path>[^\s?#]+)"
)


def public_url(remote: str) -> str | None:
    """Return the address at which anyone could read a remote, without any user name or key it holds.

    Examples:
        >>> public_url("git@github.com:owner/name.git"), public_url("https://user:key@github.com/owner/name")
        ('https://github.com/owner/name.git', 'https://github.com/owner/name.git')
        >>> public_url("https://git.example.com:8443/a/b"), public_url("ssh://git@git.example.com:2222/a/b")
        ('https://git.example.com:8443/a/b.git', 'https://git.example.com/a/b.git')
        >>> public_url("../local"), public_url("C:/code/name"), public_url("/srv/name.git")
        (None, None, None)
    """
    found = _LONG.fullmatch(remote) or _SHORT.fullmatch(remote)
    # A host has a dot; a Windows drive letter and a name from the user's ssh settings have none.
    if found is None or "." not in found["host"].strip("."):
        return None
    path = found["path"].strip("/").removesuffix(".git")
    # The port of an https address is part of whom it names; that of ssh says nothing about where https is answered.
    port = found.groupdict().get("port") if found.groupdict().get("way") == "https" else None
    return f"https://{found['host']}{f':{port}' if port and port != '443' else ''}/{path}.git"


def _server(url: str) -> tuple[str, str | None, int]:
    """Return who answers at an address: its scheme, host and port."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def is_public(checkout: Path) -> bool:
    """Say whether anyone can read the repository ``origin`` names; anything that is not proven is not public."""
    try:
        # In a folder whose own repository is damaged, git answers for the one around it.
        top = _git(checkout, ["rev-parse", "--show-toplevel"])
        named = top.stdout.decode("utf-8", "replace").strip()
        if top.returncode != 0 or not named or not Path(named).samefile(checkout):
            return False
        done = _git(checkout, ["remote", "get-url", "origin"])
    except (JobsError, OSError, subprocess.SubprocessError):
        return False
    url = public_url(done.stdout.decode("utf-8", "replace").strip()) if done.returncode == 0 else None
    host = urllib.parse.urlsplit(url).hostname if url else None
    if url is None or host is None or host.lower() not in _OPEN_HOSTS:
        return False
    # The question a clone asks first. No sign-in goes along, so a private repository answers with a refusal.
    asked = urllib.request.Request(  # noqa: S310 - the address always starts with https
        f"{url}/info/refs?service=git-upload-pack", headers={"User-Agent": "git/2"}
    )
    try:
        with urllib.request.urlopen(asked, timeout=ASK_TIMEOUT_S) as reply:  # noqa: S310 - https only, as above
            # An answer of another server, where this one sent us, says nothing about this one.
            same = _server(reply.geturl()) == _server(url)
            return same and reply.status == 200 and "git-upload-pack" in (reply.headers.get("Content-Type") or "")
    except (urllib.error.URLError, OSError, ValueError):
        return False
