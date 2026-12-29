"""Modal: a detached app running one Function with a server-side timeout.

The app stays listed, and keeps its place, after the function returns, so every path ends with ``app stop``.
"""

from __future__ import annotations

import base64
import contextlib
import os
import re
import shlex
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..model import JobsError, Listing, Offer, Refused, Spec
from .base import CREATE_TIMEOUT_S, Driver, usable_id, usable_rate
from .remote import job_program

#: Variables that make Modal use a token from the environment instead of a profile.
TOKEN_VARIABLES = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")
CLI = ("uvx", "--exclude-newer", "2026-12-20T00:00:00Z", "--from", "modal==1.7.1", "modal")
REMOTE = Path(__file__).resolve().parents[1] / "remote" / "modal_app.py"
#: Modal GPU name to the key of its price in ``billing rates --json``; "" runs on CPU.
GPUS = {
    "": "",
    "T4": "gpu_hour_cost_t4",
    "L4": "gpu_hour_cost_l4",
    "A10": "gpu_hour_cost_a10g",
    "A10G": "gpu_hour_cost_a10g",
    "L40S": "gpu_hour_cost_l40s",
    "A100": "gpu_hour_cost_a100_40gb",
    "A100-40GB": "gpu_hour_cost_a100_40gb",
    "A100-80GB": "gpu_hour_cost_a100_80gb",
    "RTX-PRO-6000": "gpu_hour_cost_rtx6000",
    "H100": "gpu_hour_cost_h100",
    "H200": "gpu_hour_cost_h200",
    "B200": "gpu_hour_cost_b200",
    "B300": "gpu_hour_cost_b300",
}
#: Memory of each card in GB, which the price table does not hold; second names of a card are left out.
VRAM_GB = {
    "T4": 16,
    "L4": 24,
    "A10": 24,
    "L40S": 48,
    "A100-40GB": 40,
    "A100-80GB": 80,
    "RTX-PRO-6000": 96,
    "H100": 80,
    "H200": 141,
    "B200": 192,
    "B300": 288,
}
#: CPU cores and memory the Function is limited to; Modal bills them beside the GPU.
CORES, MEMORY_GIB = 2, 8
#: The image builder the pinned client accepts; a workspace default can be older than it allows.
BUILDER = "2025.06"
#: What an environment name may hold, as the client checks it.
_ENVIRONMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
#: Said in the approval question when the environment a job runs in has no name to record.
UNNAMED_ENVIRONMENT = (
    "Modal named no environment: the profile's default environment decides where the job is looked for, "
    "so changing that default hides an open job"
)
#: Runs in the container beside the supervisor: puts one experiment into the inbox whole, never over another one, and
#: says what became of it. The supervisor renames the folder before it ends, so a late one finds no folder and is
#: refused. ``AIRIG_CLOSED`` is said only while nothing was put there; when the folder moves right after that, the
#: answer is that nobody knows, and the same experiment can be sent again.
_LEAVE = """
import base64, os, sys, tempfile
folder, number, payload = sys.argv[1:]
payload, target = base64.b64decode(payload), os.path.join(folder, number + ".json")
try:
    handle, part = tempfile.mkstemp(prefix=".", dir=folder)
    with os.fdopen(handle, "wb") as whole:
        whole.write(payload)
    try:
        os.link(part, target)
    except FileExistsError:
        pass
except FileNotFoundError:
    print("AIRIG_CLOSED")
    sys.exit()
try:
    with open(target, "rb") as found:
        print("AIRIG_QUEUED" if found.read() == payload else "AIRIG_OTHER")
    os.unlink(part)
except OSError:
    print("AIRIG_UNSURE")
"""
#: The same program as one line without a double quote or a line break, which a ``.cmd`` launcher on Windows refuses.
_LEAVE_LINE = f"exec(__import__('base64').b64decode('{base64.b64encode(_LEAVE.encode()).decode()}'))"
#: Every character PowerShell reads as a single quote; inside single quotes each is written twice.
_POWERSHELL_QUOTE = re.compile("['\u2018-\u201b]")
#: PowerShell text that cmd.exe, PowerShell and Git Bash all pass on unchanged inside double quotes: no character that
#: one of them expands there, and no doubled backslash.
_SAME_IN_EVERY_SHELL = re.compile(r"(?:[\w .:;/@+,=()~'-]|\\(?!\\))*")


def _rate(value: object) -> float:
    """Read one rate of the price table, where Modal writes numbers as text.

    Raises:
        ValueError: It is no finite rate above 0, so it prices nothing.
    """
    rate = usable_rate(float(value) if isinstance(value, str) else value)
    if rate is None:
        raise ValueError("not a rate")
    return rate


def _launch_files(folder: Path, spec: Spec) -> dict[str, str]:
    """Write what the launch program reads into ``folder`` and return the variables that name it."""
    program = folder / "job.sh"
    program.write_bytes(job_program(spec).encode("utf-8"))
    env = {
        "AIRIG_NAME": spec.name,
        "AIRIG_GPU": spec.gpu,
        "AIRIG_CORES": str(CORES),
        "AIRIG_MEMORY_MIB": str(MEMORY_GIB * 1024),
        "AIRIG_TIMEOUT": str(spec.timeout_s),
        "AIRIG_PROGRAM": str(program),
        "AIRIG_ARCHIVE": "",
        "AIRIG_SECRETS": ",".join(spec.secrets),
        "AIRIG_IMAGE": spec.image,
        "MODAL_IMAGE_BUILDER_VERSION": os.environ.get("MODAL_IMAGE_BUILDER_VERSION") or BUILDER,
    }
    if spec.archive:
        upload = folder / "upload.tgz"
        upload.write_bytes(spec.archive)
        env["AIRIG_ARCHIVE"] = str(upload)
    return env


def addressed(command: str, scope: Mapping[str, str], windows: bool) -> str:
    """Make a hand-run command use ``scope`` whatever shell it is pasted into; without a scope it stays as it is.

    A value is set and an empty one is unset, since the client reads an empty value as a choice and a shell holding a
    token or another environment would otherwise move the command to another workspace. They hold for this command
    alone, so later commands of the user keep their own settings: ``env`` runs it on a POSIX shell, a child PowerShell
    on native Windows. There the line may be pasted into cmd.exe, PowerShell or Git Bash. The child therefore gets its
    script as one double-quoted text without anything those three expand, since cmd.exe knows no script block; a value
    that holds such a character travels encoded instead.

    Examples:
        >>> addressed("modal app list", {"MODAL_PROFILE": "me", "MODAL_TOKEN_ID": ""}, False)
        'env -u MODAL_TOKEN_ID MODAL_PROFILE=me modal app list'
        >>> print(addressed("modal app list", {"MODAL_PROFILE": "me"}, True))
        powershell -NoProfile -Command "Set-Item -Path Env:MODAL_PROFILE -Value 'me'; modal app list"
        >>> addressed("modal app list", {}, True)
        'modal app list'
    """
    unset = [key for key, value in scope.items() if not value]
    shown = {key: value for key, value in scope.items() if value}
    if not scope:
        return command
    if not windows:
        words = [f"-u {key}" for key in unset] + [f"{key}={shlex.quote(value)}" for key, value in shown.items()]
        return f"env {' '.join(words)} {command}"
    parts = [f"Remove-Item -Path Env:{key} -ErrorAction SilentlyContinue" for key in unset]
    for key, value in shown.items():
        doubled = _POWERSHELL_QUOTE.sub(lambda quote: quote.group() * 2, value)
        parts.append(f"Set-Item -Path Env:{key} -Value '{doubled}'")
    script = "; ".join([*parts, command])
    if _SAME_IN_EVERY_SHELL.fullmatch(script):
        return f'powershell -NoProfile -Command "{script}"'
    return f"powershell -NoProfile -EncodedCommand {base64.b64encode(script.encode('utf-16-le')).decode('ascii')}"


class Modal(Driver):
    """Drive the pinned Modal CLI."""

    name = "modal"
    scope_keys = ("MODAL_PROFILE", "MODAL_ENVIRONMENT", "MODAL_CONFIG_PATH", *TOKEN_VARIABLES)
    default_image = "Modal's Debian slim image with Python 3.12"
    server_bound = "Modal cancels the function at its timeout even if this machine is gone"
    takes_upload = True
    takes_secrets = True
    takes_warm = True

    def own_env(self) -> dict[str, str]:
        """Unset a token the caller's shell holds, and name its config file by an absolute path.

        A token outranks every profile, so a price or a listing read with it would describe another workspace than the
        one the job runs in. The client starts in a folder of its own, where a relative path names nothing.
        """
        found = {name: "" for name in TOKEN_VARIABLES if name in os.environ}
        config = os.environ.get("MODAL_CONFIG_PATH")
        if config:
            found["MODAL_CONFIG_PATH"] = str(Path(config).expanduser().resolve())
        return found

    def scope(self) -> dict[str, str]:
        """Return the active profile, its config file and the environment: they decide which apps a listing shows.

        An environment nobody set is asked for by name and recorded, so a later change of the default does not hide the
        job. When the client names none it is recorded as empty, which removes the variable from later calls, and
        ``scope_note`` says that the profile's default decides. A pinned driver answers with what it is pinned to.

        Raises:
            JobsError: The client did not run or answer in time, or names no usable profile.
        """
        if self.pinned:
            return dict(self.pinned)
        # The file the profiles are read from: another file holds other profiles and other defaults.
        file = {"MODAL_CONFIG_PATH": self.own_env().get("MODAL_CONFIG_PATH", "")}
        profile = os.environ.get("MODAL_PROFILE") or self.call([*CLI, "profile", "current"]).strip()
        if not profile.isprintable():
            raise JobsError("modal did not name one active profile; set MODAL_PROFILE")
        scope = {"MODAL_PROFILE": profile} if profile else {}
        scope["MODAL_ENVIRONMENT"] = os.environ.get("MODAL_ENVIRONMENT", "")
        # A token in the environment outranks every profile; emptied, the profile named here decides alone.
        scope.update(file, **dict.fromkeys(TOKEN_VARIABLES, ""))
        if not scope["MODAL_ENVIRONMENT"]:
            scope["MODAL_ENVIRONMENT"] = self._environment(scope)
        self.scope_note = "" if scope["MODAL_ENVIRONMENT"] else UNNAMED_ENVIRONMENT
        return scope

    def account(self) -> str:
        """Return the workspace the profile signs in to, or "" when the client does not say.

        A profile keeps its name when its token is replaced by one of another workspace, whose listing then proves
        nothing about a job rented before.
        """
        try:
            rows = self.json([*CLI, "profile", "list", "--json"])
        except JobsError:
            return ""
        profile = self.pinned.get("MODAL_PROFILE")
        rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        found = [row.get("workspace") for row in rows if (row.get("name") == profile if profile else row.get("active"))]
        return found[0] if len(found) == 1 and isinstance(found[0], str) else ""

    def _environment(self, scope: dict[str, str]) -> str:
        """Return the name of the environment the client uses under ``scope`` now, or "" when it names no single one.

        Raises:
            JobsError: The client did not run or did not answer: that says nothing about the environment.
        """
        try:
            rows = self.json([*CLI, "environment", "list", "--json"], env=scope)
        except JobsError as error:
            if any(line.startswith("CAUSE=") for line in error.lines):
                raise
            return ""
        rows = rows if isinstance(rows, list) else []
        active = [row.get("name") for row in rows if isinstance(row, dict) and row.get("active") is True]
        return active[0] if len(active) == 1 and _ENVIRONMENT.fullmatch(str(active[0])) else ""

    def price(self, gpu: str) -> float:
        """GPU list price plus the CPU cores and memory the Function is limited to."""
        if gpu not in GPUS:
            raise JobsError(
                f"this plugin knows no modal GPU {gpu!r}, which does not mean that Modal has none; it knows "
                f"{', '.join(name for name in GPUS if name)}"
            )
        return self._priced(self.json([*CLI, "billing", "rates", "--json"]), gpu)

    def _priced(self, rates: Any, gpu: str) -> float:
        """Add up the hourly price of one job from the price table.

        Raises:
            JobsError: The table lacks a rate the job needs.
        """
        try:
            base = CORES * _rate(rates["cpu_hour_cost"]) + MEMORY_GIB * _rate(rates["mem_gib_hour_cost"])
            return base + (_rate(rates[GPUS[gpu]]) if gpu else 0.0)
        except (KeyError, TypeError, ValueError) as error:
            raise JobsError("modal price unknown, nothing is launched", "CAUSE=price-unknown") from error

    def offers(self) -> list[Offer]:
        """Return every card the price table holds; Modal does not say what is in stock."""
        rates = self.json([*CLI, "billing", "rates", "--json"])
        found = []
        for gpu, memory in VRAM_GB.items():
            # A card the table no longer lists is not offered; the others still are.
            with contextlib.suppress(JobsError):
                found.append(Offer(self.name, gpu, self._priced(rates, gpu), memory, CORES, MEMORY_GIB))
        if not found:
            raise JobsError("modal price unknown", "CAUSE=price-unknown")
        return found

    def create(self, spec: Spec) -> str:
        """Run the app detached and return its app id, found by the unique name.

        Raises:
            Refused: The files of the launch could not be written here, so Modal was not asked for anything.
            JobsError: The launch failed, or Modal does not list the app.
        """
        with contextlib.ExitStack() as stack:
            try:
                folder = stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
                env = _launch_files(Path(folder).resolve(), spec)
            except OSError as error:
                raise Refused(
                    f"the launch files cannot be written on this machine ({type(error).__name__}), nothing was launched"
                ) from error
            self.call([*CLI, "run", "-d", "-n", spec.name, str(REMOTE)], timeout=CREATE_TIMEOUT_S, env=env)
        found = [item.id for item in self.resources() if item.name == spec.name]
        if not found:
            raise JobsError("modal started the app but does not list it", "CAUSE=transport")
        return found[0]

    def logs(self, resource_id: str) -> str:
        """Return the newest output lines."""
        return self.call([*CLI, "app", "logs", resource_id, "--tail", "2000"])

    def container(self, resource_id: str) -> str:
        """Return the app's one running container."""
        rows = self.json([*CLI, "container", "list", "--app-id", resource_id, "--json"])
        try:
            found = [row["container_id"] for row in rows if row["app_id"] == resource_id]
        except (KeyError, TypeError) as error:
            raise JobsError("modal container list has an unexpected shape") from error
        if not found:
            return ""
        if len(found) != 1 or not usable_id(found[0]):
            raise JobsError(f"modal lists {len(found)} containers for this job, not one")
        return found[0]

    def hand_over(self, container: str, inbox: str, number: int, payload: str) -> bool:
        """Write the experiment into the running container through Modal's own exec call."""
        packed = base64.b64encode(payload.encode("utf-8")).decode("ascii")
        program = ("python3", "-I", "-c", _LEAVE_LINE, inbox, str(number), packed)
        said = self.call([*CLI, "container", "exec", "--no-pty", "--", container, *program])
        words = said.split()
        if "AIRIG_CLOSED" in words:
            return False
        if "AIRIG_QUEUED" not in words:
            raise JobsError("modal did not confirm that the machine took the experiment")
        return True

    def resources(self) -> Listing:
        """List apps; anything not ``stopped`` counts as running."""
        rows = self.json([*CLI, "app", "list", "--json"])
        return self.listed(rows, lambda row: (row["app_id"], row["description"], row["state"] != "stopped"))

    def stop(self, resource_id: str) -> None:
        """Stop the app and its containers."""
        self.call([*CLI, "app", "stop", "--yes", resource_id])

    def _addressed(self, command: str) -> str:
        """Point a hand-run command at the scope this driver's own calls use.

        Only the variables a scope of this driver may name are ever written, whatever a record on disk holds.
        """
        scope = {**self.own_env(), **self.pinned}
        return addressed(command, {key: scope[key] for key in scope if key in self.scope_keys}, os.name == "nt")

    def stop_command(self, resource_id: str) -> str:
        """Return the hand-run stop command, addressed to the job's own profile and environment."""
        return self._addressed(f"{' '.join(CLI)} app stop --yes {resource_id}")

    def list_command(self) -> str:
        """Return the hand-run listing command, addressed to the job's own profile and environment."""
        return self._addressed(f"{' '.join(CLI)} app list")
