"""Say which providers are ready on this machine and walk the user through the others.

Nothing here signs in or installs: a sign-in asks for a key and can print it, so every such step is a command the user
runs in their own terminal. A provider's error text is never repeated, only the state it leads to.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from . import install_hint
from .drivers import Runner, make
from .model import JobsError

#: The shipped page with each provider's account, key, permission and sign-in steps.
ACCOUNTS = Path(__file__).resolve().parents[2] / "docs" / "accounts.md"
#: Each provider's heading in that page and what setting it up gives.
CHOICES = {
    "modal": ("Modal", "runs code from your checkout; sign-in in the browser"),
    "runpod": ("RunPod", "community GPU pods; API key"),
    "vast": ("Vast.ai", "marketplace GPU machines; API key"),
}
READY = "ready"
NO_CLIENT = "client not installed"
NO_SIGN_IN = "not signed in, or the provider cannot be reached"
NO_ACCOUNT = "signed in, but the account cannot be read"


def _hint(provider: str) -> dict[str, str]:
    """Return the ``INSTALL_*`` and ``SIGNIN_CMD`` values of one provider by key."""
    return dict(line.split("=", 1) for line in install_hint.lines(provider))


def check(provider: str, run: Runner) -> str:
    """Return how ready one provider is, asking it only for a listing and the account id."""
    if _hint(provider)["INSTALL_ROUTE"] != "present":
        return NO_CLIENT
    driver = make(provider, run)
    try:
        driver.resources()
        # A quote and a launch need the account id; a second read tells a passing fault from a missing permission.
        if driver.signs_in and not (driver.account() or driver.account()):
            return NO_ACCOUNT
    except JobsError:
        return NO_SIGN_IN
    return READY


def _section(title: str) -> list[str]:
    """Return the lines of one provider's section of the accounts page, without its heading."""
    found: list[str] = []
    inside = False
    for line in ACCOUNTS.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            inside = line == f"## {title}"
        elif inside:
            found.append(line)
    return found


def steps(provider: str) -> list[str]:
    """Return the walkthrough of one provider: what to install, the account and key, the sign-in command.

    Examples:
        >>> text = "\\n".join(steps("runpod"))
        >>> "runpodctl doctor" in text and "Permission" in text
        True
    """
    title, _ = CHOICES[provider]
    hint = _hint(provider)
    found = ["", f"=== {title} ==="]
    if hint["INSTALL_CMD"]:
        found.append(f"First install the client: {hint['INSTALL_CMD']}")
    elif hint["INSTALL_ROUTE"] != "present":
        found.append(f"First install the client, see {hint['INSTALL_DOCS']}")
    found += _section(title)
    found += ["", f"Sign in, in your own terminal: {hint['SIGNIN_CMD']}"]
    return found


NODE_PLACES = ("/opt/homebrew/bin/node", "/usr/local/bin/node")


def _chosen(answer: str, pending: list[str]) -> list[str]:
    """Return the providers the typed numbers name, each once, in the order typed; anything else names none.

    Examples:
        >>> _chosen("2, 1 2 9 x", ["modal", "vast"])
        ['vast', 'modal']
        >>> _chosen("all", ["modal", "vast"])
        ['modal', 'vast']
    """
    if answer.strip().lower() == "all":
        return list(pending)
    numbers = [int(word) for word in re.split(r"[\s,]+", answer) if word.isdecimal()]
    return list(dict.fromkeys(pending[number - 1] for number in numbers if 1 <= number <= len(pending)))


def run(
    runner: Runner,
    say: Callable[[str], None],
    ask: Callable[[str], str] | None,
    *,
    status_only: bool = False,
    if_needed: bool = False,
) -> int:
    """Report every provider, then explain how to set up those that are not ready.

    Args:
        runner: Runs a provider's client.
        say: Prints one line.
        ask: Reads the user's answer to a prompt; ``None`` when nobody is at a terminal, and then every provider that
            is not ready is explained.
        status_only: Stop after the status lines.
        if_needed: Stop after the status lines when at least one provider is ready.

    Returns:
        Always 0: a provider that is not set up is a state to report, not a failure.
    """
    states = {provider: check(provider, runner) for provider in CHOICES}
    for provider, state in states.items():
        say(f"PROVIDER={provider} STATE={state}")
    # Both hooks are Node scripts: without it nothing blocks a read of a key, and no session start or end cleans up.
    if not (install_hint.find_on_path("node") or any(Path(place).is_file() for place in NODE_PLACES)):
        say("WARN=Node.js is not installed, so the secret guard and the session hooks are off; install it first")
    pending = [provider for provider, state in states.items() if state != READY]
    if status_only or not pending:
        return 0
    if if_needed and len(pending) < len(states):
        say("At least one provider is ready. To add another, run this setup on its own.")
        return 0
    if ask is not None:
        say("")
        say("Which providers do you want to set up?")
        for number, provider in enumerate(pending, 1):
            title, gives = CHOICES[provider]
            say(f"  [ ] {number}. {title}: {gives} ({states[provider]})")
        try:
            answer = ask("Numbers separated by spaces, `all`, or Enter for none: ")
        except EOFError:
            answer = ""
        pending = _chosen(answer, pending)
        if not pending:
            say("Nothing chosen; nothing was changed.")
            return 0
    for provider in pending:
        for line in steps(provider):
            say(line)
    say("")
    say("Run these commands yourself, never through an agent's shell, then run this setup again to check.")
    return 0
