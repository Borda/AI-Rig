"""Name the install command for a provider's CLI on this machine, without running anything.

A route that pipes a downloaded script into a shell is never offered: only a package manager, or ``uvx`` for a pinned
Python package, is printed. Where no such route is verified the answer is ``none`` and a documentation link.
"""

from __future__ import annotations

import sys

from ._path_executable import find_on_path

#: The command the user runs to sign in, spelled with the same pins the drivers use.
SIGNIN = {
    "modal": "uvx --exclude-newer 2026-12-20T00:00:00Z --from modal==1.7.1 modal setup",
    "runpod": "runpodctl doctor",
    "vast": "uvx --exclude-newer 2026-12-20T00:00:00Z --from vastai==1.15.1 vastai set api-key",
}
UV_DOCS = "https://docs.astral.sh/uv/getting-started/installation/"
DOCS = {
    "modal": "https://modal.com/docs/guide",
    "runpod": "https://docs.runpod.io/runpodctl/overview",
    "vast": "https://docs.vast.ai/cli/hello-world",
}


def lines(provider: str, platform: str = sys.platform) -> list[str]:
    """Return the ``INSTALL_*`` lines for one provider.

    Args:
        provider: ``modal``, ``runpod`` or ``vast``.
        platform: ``sys.platform`` value, overridable so every branch runs on any host.

    Examples:
        >>> lines("runpod", platform="linux")[2]
        'INSTALL_DOCS=https://docs.runpod.io/runpodctl/overview'
    """
    route, command = "none", ""
    if provider in ("modal", "vast"):
        # Both run as pinned packages through uvx, so uv is the only thing to install.
        if find_on_path("uvx"):
            route = "present"
        elif platform == "darwin" and find_on_path("brew"):
            route, command = "brew", "brew install uv"
        elif platform == "win32" and find_on_path("winget"):
            route, command = "winget", "winget install --id=astral-sh.uv -e"
    elif find_on_path("runpodctl"):
        route = "present"
    elif platform == "darwin" and find_on_path("brew"):
        route, command = "brew", "brew install runpod/runpodctl/runpodctl"
    docs, missing = DOCS[provider], []
    if provider in ("modal", "vast") and route != "present":
        docs, missing = UV_DOCS, ["MISSING=uv"]
    found = [f"INSTALL_ROUTE={route}", f"INSTALL_CMD={command}", f"INSTALL_DOCS={docs}", *missing]
    return [*found, f"SIGNIN_CMD={SIGNIN[provider]}"]
