"""What the user is told when Colab cannot be used."""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from .constants import CLI_COMMAND, GPU_TYPES, GRANTED_SCOPES, TPU_TYPES, Reason
from .errors import UsageError

if TYPE_CHECKING:
    from .host import Host


_NEEDED = "Needed: a CUDA GPU or TPU; none found locally, or the task asked for Colab."


_NEXT = "Next: the task continues locally or stops, as the task itself dictates."


_APPROVAL_NOTE = "Colab is used only after the question showing GPU, upload and cost is answered Approve."


_FREE_TIER = "A free account works as best effort; paid units unlock larger GPUs."


def _sign_in_steps(mode: str) -> tuple[str, ...]:
    """Return the sign-in steps for the configured auth mode."""
    command = _cli_command(mode)
    if mode == "adc":
        return (
            f"Run the gcloud command that `{command} sessions` prints.",
            f"Run `{command} usage` to confirm; `colab sessions` alone exits 0 without signing in.",
            _FREE_TIER,
        )
    return (
        f"Run `{command} sessions` once in a terminal and complete the Google sign-in (it grants {GRANTED_SCOPES}).",
        _FREE_TIER,
    )


def _guidance_body(reason: Reason, mode: str) -> tuple[str, tuple[str, ...]]:
    """Return why Colab is not usable for one reason and the numbered steps that unlock it."""
    sign_in = _sign_in_steps(mode)
    table: dict[Reason, tuple[str, tuple[str, ...]]] = {
        Reason.NO_UVX: (
            "uv (uvx) is not installed, so the Colab CLI cannot run.",
            ("Install uv, for example `brew install uv` or `pip install uv`.", *sign_in),
        ),
        Reason.NOT_SIGNED_IN: ("the Colab CLI has not been used or signed in on this machine.", sign_in),
        Reason.AUTH: ("the Colab CLI is not signed in, or its sign-in expired.", sign_in),
        Reason.TRANSPORT: ("Colab could not be reached.", ("Check the network and retry.",)),
        Reason.SANDBOX: (
            "the command ran inside the Codex sandbox, which blocks the network and the uv folders the CLI needs, so this "
            "failure says nothing about Colab itself yet.",
            (
                "The assistant reruns this same command outside the sandbox (Codex: `sandbox_permissions=require_escalated`); "
                "there is nothing for you to run.",
            ),
        ),
        Reason.WINDOWS: (
            "the Colab CLI supports Linux and macOS only.",
            ("Use WSL or a Linux or macOS machine, or a machine with a GPU.",),
        ),
        Reason.OFF: (
            "automatic Colab use is turned off.",
            ("Remove `COLAB_AUTO=off` or `colab_auto: false`, or pass `--colab=T4`.",),
        ),
        Reason.QUOTA: (
            "Colab refused this accelerator for your account (no quota or entitlement), or you have too many "
            "runtimes. Waiting does not help.",
            (
                "Ask for another type (`--colab=T4`).",
                f"Stop another runtime with `{_cli_command(mode)} stop -s <endpoint>`.",
                "Check your Colab plan.",
            ),
        ),
        Reason.CAPACITY: (
            "the requested GPU or TPU is not available on Colab right now, and availability is not guaranteed on "
            "any tier. Nothing was left running.",
            (
                "Try again later with the same type.",
                "Use a machine with the device.",
                "When no baseline exists yet, ask for another type with `--colab=L4` (accepted: "
                f"{', '.join((*GPU_TYPES, *TPU_TYPES))}); when a baseline exists, another type ends the campaign.",
            ),
        ),
    }
    return table[reason]


def guidance(reason: Reason, mode: str) -> list[str]:
    """Return the full guidance message for one reason: need, cause, numbered steps, what happens next.

    ``mode`` is the configured auth mode (``oauth2`` or ``adc``); it is required, so no caller can print sign-in steps
    of another mode.

    Examples:
        >>> guidance(Reason.TRANSPORT, "oauth2")[:2]
        ['GUIDANCE=transport', 'Needed: a CUDA GPU or TPU; none found locally, or the task asked for Colab.']
    """
    why, steps = _guidance_body(reason, mode)
    numbered = [f"{index}. {step}" for index, step in enumerate(steps, 1)]
    return [
        f"GUIDANCE={reason.value}",
        _NEEDED,
        f"Why Colab is not usable: {why}",
        "To unlock Colab:",
        *numbered,
        _NEXT,
        _APPROVAL_NOTE,
    ]


def _tmp_base(environ: Mapping[str, str]) -> Path:
    """Return the temporary directory the shell's ``${TMPDIR:-/tmp}`` names."""
    fallback = tempfile.gettempdir() if os.name == "nt" else "/tmp"  # noqa: S108 - shell default of ${TMPDIR:-/tmp}
    return Path(environ.get("TMPDIR") or fallback)


def _session_token(environ: Mapping[str, str]) -> str:
    """Return a file-name-safe token for this session: the Codex thread in Codex, else the Claude session.

    Codex is recognised as the approval gate does (``approval._in_codex``): a Codex thread id without a Claude session
    id. Its token is prefixed so a thread id can never equal a Claude session's token.

    Examples:
        >>> _session_token({"CODEX_THREAD_ID": "t/1"})
        'codex-t_1'
        >>> _session_token({"CLAUDE_CODE_SESSION_ID": "s", "CODEX_THREAD_ID": "t"})
        's'
    """
    thread = environ.get("CODEX_THREAD_ID")
    if thread and not environ.get("CLAUDE_CODE_SESSION_ID"):
        raw = f"codex-{thread}"
    else:
        raw = environ.get("CSID") or environ.get("CLAUDE_CODE_SESSION_ID") or "shared"
    return re.sub(r"[^A-Za-z0-9_-]", "_", raw)[:128]


def _guidance_once(host: Host, reason: Reason) -> list[str]:
    """Return the guidance the first time a reason is shown in this session, a short marker line afterwards.

    The guidance is rendered before the marker is claimed, so a call that cannot render it (an invalid ``COLAB_AUTH``)
    leaves the guidance unshown for the next call.
    """
    lines = guidance(reason, _auth_mode(host))
    marker = _tmp_base(host.environ) / f"claude-colab-guidance-{_session_token(host.environ)}-{reason.value}"
    try:
        os.close(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except FileExistsError:
        return [f"GUIDANCE={reason.value} shown earlier in this session"]
    except OSError:
        pass
    return lines


#: Auth modes the pinned CLI knows; the first is its default.
_AUTH_MODES = ("oauth2", "adc")


def _auth_mode(host: Host) -> str:
    """Return the configured auth mode, refusing values the CLI does not know."""
    mode = (host.environ.get("COLAB_AUTH") or _AUTH_MODES[0]).strip().lower()
    if mode not in _AUTH_MODES:
        raise UsageError(f"COLAB_AUTH must be oauth2 or adc, not {mode!r}", "USAGE=error")
    return mode


def _shown_auth(host: Host) -> str:
    """Return the auth mode printed commands carry: the configured one, the CLI default when it is not valid.

    Printing a stop or check command never fails: a ``COLAB_AUTH`` value the CLI does not know already fails the call's
    own first CLI call with ``USAGE=error``.
    """
    try:
        return _auth_mode(host)
    except UsageError:
        return _AUTH_MODES[0]


def _cli_command(mode: str) -> str:
    """Return the pinned CLI as one shell command signed in as ``mode``, the way the helper's own calls are.

    The CLI's default (``oauth2``) needs no flag, so those commands stay as they always were; any other mode is passed
    right after the ``colab`` executable, as every helper call passes it.

    Examples:
        >>> _cli_command("oauth2") == CLI_COMMAND, _cli_command("adc") == f"{CLI_COMMAND} --auth adc"
        (True, True)
    """
    return CLI_COMMAND if mode == _AUTH_MODES[0] else f"{CLI_COMMAND} --auth {mode}"


def _codex_sandboxed(host: Host) -> bool:
    """Return whether Codex marked this process as sandboxed; a failed CLI call then never reached Colab."""
    return any(host.environ.get(name) for name in ("CODEX_SANDBOX", "CODEX_SANDBOX_NETWORK_DISABLED"))
