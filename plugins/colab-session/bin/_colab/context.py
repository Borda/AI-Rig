"""One call's repository, state file, run directory and hardware names."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from ._path_executable import run_bounded
from .constants import (
    _GIT_STEER,
    _RUN_ID,
    CPU_TYPE,
    GIT_TIMEOUT_S,
    GPU_TYPES,
    HIGHRAM_SUFFIX,
    HIGHRAM_TYPES,
    HW_ACCEPTED,
    RESERVED_RUN_IDS,
    TPU_TYPES,
    Exit,
    Reason,
)
from .errors import ColabError, Refused, SignalGate, UsageError
from .guidance import _auth_mode, guidance
from .host import Host, _decode, _emit, _host_command
from .records import BatchCursor, Snapshot, StateFile

if TYPE_CHECKING:
    from .cli import Listing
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
    #: The newest listing this call took, kept in memory only: ``up`` reads the allocated runtime's shape from it.
    listing: Listing | None = None
    #: Everything the batch was to bring home is here, so nothing on the runtime is worth waiting for.
    all_here: bool = False
    #: Lines about brought files this call printed; each is printed once.
    named: set[str] = field(default_factory=set)

    def name_file(self, line: str) -> None:
        """Print what became of a file as soon as that is known, so a call cut later still says what it brought."""
        if line not in self.named:
            self.named.add(line)
            _emit(self.host, line)

    @property
    def root(self) -> Path:
        """Return the resolved top level of the Git checkout."""
        if self._root is None:
            env = _git_env(self.host)
            command = _host_command(["git", "-C", str(self.repo_arg), "rev-parse", "--show-toplevel"], env)
            proc = run_bounded(command, env=env, timeout=GIT_TIMEOUT_S)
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
        env = _git_env(self.host)
        command = _host_command(["git", "-C", str(self.root), *args], env)
        proc = run_bounded(command, input=data, env=env, timeout=GIT_TIMEOUT_S)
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
    """Return the accepted spelling of a hardware token, refusing unknown types and High-RAM where the CLI ignores it.

    A token is a GPU type, a TPU type or ``cpu``, optionally followed by ``+highram`` for the High-RAM machine shape.
    Matching ignores case. The CLI offers L4 and the TPUs in one shape only and ignores ``--high-mem`` for them, so
    ``+highram`` on those is refused instead of being approved and silently dropped.

    Examples:
        >>> canonical_hw("t4"), canonical_hw("V5E1"), canonical_hw("CPU"), canonical_hw("cpu+HighRAM")
        ('T4', 'v5e1', 'cpu', 'cpu+highram')
        >>> try:
        ...     canonical_hw("l4+highram")
        ... except UsageError as error:
        ...     print(error.message)
        L4+highram is refused: the Colab CLI ignores High-RAM for L4; +highram is accepted for cpu, T4, G4, H100, A100
    """
    base, separator, suffix = raw.strip().partition("+")
    name = next((name for name in (*GPU_TYPES, *TPU_TYPES, CPU_TYPE) if base.casefold() == name.casefold()), None)
    if name is None or (separator and f"+{suffix}".casefold() != HIGHRAM_SUFFIX):
        raise UsageError(f"unknown hardware {raw!r}; accepted: {HW_ACCEPTED}", "USAGE=error")
    if not separator:
        return name
    if name not in HIGHRAM_TYPES:
        raise UsageError(
            f"{name}{HIGHRAM_SUFFIX} is refused: the Colab CLI ignores High-RAM for {name}; {HIGHRAM_SUFFIX} is "
            f"accepted for {', '.join(HIGHRAM_TYPES)}",
            "USAGE=error",
        )
    return name + HIGHRAM_SUFFIX


def hw_parts(hw: str) -> tuple[str, bool]:
    """Split an accepted hardware token into its base type and whether it asks for the High-RAM shape.

    Examples:
        >>> hw_parts("T4"), hw_parts("cpu+highram")
        (('T4', False), ('cpu', True))
    """
    base, separator, _suffix = hw.partition("+")
    return base, bool(separator)


def hardware_key(value: str) -> str:
    """Return one comparison key for a hardware spelling, whether a token, a listing or a fingerprint wrote it.

    ``sessions`` lists a CPU runtime as ``CPU`` and the VM runner records ``none`` for a VM without an accelerator, so
    both give ``cpu``. ``+highram`` names a shape, not hardware, so it is dropped. Case is ignored.

    Examples:
        >>> hardware_key("CPU"), hardware_key("none"), hardware_key("cpu+highram"), hardware_key("T4+highram")
        ('cpu', 'cpu', 'cpu', 't4')
        >>> hardware_key("V5E1"), hardware_key("NVIDIA L40S")
        ('v5e1', 'nvidia l40s')
    """
    base = value.strip().partition("+")[0].casefold()
    return CPU_TYPE if base in (CPU_TYPE, "none") else base


def _hw_flags(hw: str) -> list[str]:
    """Return the ``new`` flags that request one hardware token.

    Examples:
        >>> _hw_flags("T4"), _hw_flags("v5e1"), _hw_flags("cpu"), _hw_flags("A100+highram")
        (['--gpu', 'T4'], ['--tpu', 'v5e1'], [], ['--gpu', 'A100', '--high-mem'])
    """
    base, highram = hw_parts(hw)
    flags = [] if base == CPU_TYPE else ["--tpu", base] if base in TPU_TYPES else ["--gpu", base]
    return [*flags, "--high-mem"] if highram else flags
