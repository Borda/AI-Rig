"""One call's repository, state file, run directory and hardware names."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from .constants import _GIT_STEER, _RUN_ID, GIT_TIMEOUT_S, GPU_TYPES, RESERVED_RUN_IDS, TPU_TYPES, Exit, Reason
from .errors import ColabError, Refused, SignalGate, UsageError
from .guidance import _auth_mode, guidance
from .host import Host, _decode
from .records import BatchCursor, Snapshot, StateFile

if TYPE_CHECKING:
    from .lock import Claim
    from .release import ReleaseTrack


def _git_env(host: Host) -> dict[str, str]:
    """Return the environment for git calls, without variables that would point git at another repository."""
    return {key: value for key, value in host.environ.items() if key not in _GIT_STEER}


@dataclass
class Ctx:
    """What every subcommand shares: the host, the repository and the state file.

    ``release`` is set once the call enters a release path (``down``, a stop that releases, a fenced runtime, an
    allocation attempt); ``main`` then prints the ``RELEASE=`` line computed from it last.

    A ``batch`` call sets the rest. ``batch`` is the cursor the batch expects at its current step: every step claims the
    runtime only while the stored cursor still equals it. ``deployed`` is the deployment this call's sync recorded.
    ``final`` is the batch's settled outcome (an error to report or an exit code) once its terminal release is done, so
    a termination signal arriving afterwards reports that outcome; ``reported`` runs once ``main`` printed it.

    ``state_error`` is set only for ``down``, ``orphans`` and ``preflight`` when ``--state-file`` cannot be resolved:
    ``state_path`` then still names where it points, so the registry can name what was recorded there, and reading the
    state (``state``) raises this.

    ``run_held`` names the held run lock. A batch's steps reuse its lock, and registry updates check the exact run.
    ``binding_error`` is the refusal of a run whose binding could not be read: new work raises it, owed stops still run.
    """

    host: Host
    repo_arg: Path
    state_path: Path | None
    _root: Path | None = None
    release: ReleaseTrack | None = None
    batch_deadline: float | None = None
    batch: BatchCursor | None = None
    batch_claim: Claim | None = None
    batch_cursor_unsaved: bool = False
    deployed: Snapshot | None = None
    final: ColabError | Exit | None = None
    reported: Callable[[], None] | None = None
    #: A release listing of this call failed for want of a sign-in; ``down`` then names the sign-in steps.
    sign_in_failed: bool = False
    #: A release listing of this call belonged to another account than the runtime's; ``down`` then says so.
    account_switched: bool = False
    #: The call's signal gate, so a short state write can finish before a signal unwinds the call.
    gate: SignalGate | None = None
    state_error: ColabError | None = None
    run_held: str | None = None
    binding_error: ColabError | None = None

    @property
    def root(self) -> Path:
        """Return the resolved top level of the Git checkout."""
        if self._root is None:
            proc = subprocess.run(  # noqa: S603 - argv list, no shell
                ["git", "-C", str(self.repo_arg), "rev-parse", "--show-toplevel"],  # noqa: S607 - git via PATH
                capture_output=True,
                env=_git_env(self.host),
                timeout=GIT_TIMEOUT_S,
                check=False,
            )
            if proc.returncode != 0:
                raise UsageError(f"{self.repo_arg} is not inside a Git checkout", "ERROR=not-a-repository")
            self._root = Path(_decode(proc.stdout).strip()).resolve()
        return self._root

    @property
    def colab_dir(self) -> Path:
        """Return the helper's artifact directory in the checkout."""
        return self.root / ".temp" / "colab"

    def run_dir(self, run: str) -> Path:
        """Return one run's artifact directory."""
        return self.colab_dir / run

    def state(self) -> StateFile:
        """Open the state file named by ``--state-file``; one that could not be resolved raises ``state_error``."""
        if self.state_error is not None:
            raise self.state_error
        if self.state_path is None:
            raise UsageError("this subcommand needs --state-file", "USAGE=error")
        return StateFile(self.state_path)

    def git(self, *args: str, data: bytes | None = None, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        """Run one git command in the checkout and return its completed process."""
        proc = subprocess.run(  # noqa: S603 - argv list, no shell
            ["git", "-C", str(self.root), *args],  # noqa: S607 - git resolved via PATH on purpose
            input=data,
            capture_output=True,
            env=_git_env(self.host),
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
        if proc.returncode not in ok:
            raise UsageError(f"git {args[0]} failed: {_decode(proc.stderr).strip()[:300]}", "ERROR=git")
        return proc


def _require_supported(host: Host) -> None:
    """Refuse native Windows and a machine without ``uvx`` before any CLI call."""
    if host.platform == "win32":
        raise Refused(
            "the Colab CLI supports Linux and macOS only",
            "REFUSED=windows",
            *guidance(Reason.WINDOWS, _auth_mode(host)),
        )
    if host.which("uvx") is None:
        raise Refused("uvx is not on PATH", "REFUSED=no-uvx", *guidance(Reason.NO_UVX, _auth_mode(host)))


def _run_id(raw: str) -> str:
    """Validate a run id, which names directories, remote paths and allocations.

    A run directory sits beside the registry folder, so that folder's name is refused in any case and with trailing
    dots: macOS and Windows ignore case (``Registry``), and Windows also drops trailing dots (``registry.``).

    Examples:
        >>> _run_id("registry-1")
        'registry-1'
        >>> try:
        ...     _run_id("Registry.")
        ... except UsageError as error:
        ...     print(error.message)
        run id 'Registry.' is reserved for the helper's registry folder; pass --run with another name
    """
    if not _RUN_ID.fullmatch(raw):
        raise UsageError(f"run id {raw!r} must match {_RUN_ID.pattern}", "USAGE=error")
    if raw.rstrip(".").casefold() in RESERVED_RUN_IDS:
        raise UsageError(
            f"run id {raw!r} is reserved for the helper's registry folder; pass --run with another name", "USAGE=error"
        )
    return raw


def _default_run(state_path: Path) -> str:
    """Derive a run id from the state file's directory name."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "-", state_path.parent.name).strip("-._") or "run"
    return cleaned[:48]


def _require_run(state: StateFile) -> str:
    """Return the run id an earlier ``request`` stored."""
    if state.block.run is None:
        raise UsageError("no run in this state file; run request first", "USAGE=error")
    return _run_id(state.block.run)


def _check_state_run(stored: str | None, requested: str) -> None:
    """Keep the run already assigned to a state file."""
    if stored is not None and stored != requested:
        raise Refused(f"this state file belongs to run {stored}; use a new state file", "REFUSED=state-run")


def canonical_hw(raw: str) -> str:
    """Return the accepted spelling of a GPU or TPU type, refusing unknown types.

    Examples:
        >>> canonical_hw("t4"), canonical_hw("V5E1")
        ('T4', 'v5e1')
    """
    for name in (*GPU_TYPES, *TPU_TYPES):
        if raw.strip().casefold() == name.casefold():
            return name
    accepted = ", ".join((*GPU_TYPES, *TPU_TYPES))
    raise UsageError(f"unknown accelerator {raw!r}; accepted: {accepted}", "USAGE=error")


def _hw_flags(hw: str) -> list[str]:
    """Return the ``new`` flags that request one accelerator."""
    return ["--tpu", hw] if hw in TPU_TYPES else ["--gpu", hw]
