#!/usr/bin/env python
"""colab_vm_runner.py — run one Colab job or setup command on the VM and write its result file atomically.

The host helper ``colab_run.py`` uploads this file to the Colab VM and runs it from one blocking cell::

    import subprocess,sys; sys.exit(subprocess.call([sys.executable, "/content/airig/colab_vm_runner.py", MODE, SPEC]))

``MODE`` is ``job`` or ``setup``; ``SPEC`` is the path of a JSON job spec. The runner:

1. Validates the spec. It refuses a schema other than 1, a missing or unknown key, a wrong value type, a relative path,
   and a mode that does not match the spec's kind (``setup`` mode runs only kind ``setup``).
2. Takes an exclusive advisory lock on ``runner.lock`` in the job directory (the directory holding ``result_path``).
   A second runner is refused with exit 3 before it creates, truncates or deletes anything.
3. Runs ``command`` through the platform shell ``repeats`` times in turn. Each run gets its own process group and its
   own wall-clock limit ``timeout_s``; at the limit the whole group is killed and the run is marked ``timed_out``.
   Stdout and stderr are captured to raw files ``run<k>.out`` and ``run<k>.err`` in the private directory
   ``logs_dir/.raw`` (``k`` counts from 1), so a child that outlives the run never holds a pipe the runner waits on.
   After each run, what is left of its process group is killed (POSIX only). A heartbeat line is printed every
   ``heartbeat_s`` while a run is going.
4. After the last run, publishes every raw file as ``logs_dir/run<k>.out`` and ``logs_dir/run<k>.err``: a new file
   written through a temporary file and ``os.replace``, then removes the raw file. A raw file over ``LOG_CAP_BYTES``
   (10 MB) is published as its head and tail around a marker line, within that cap, so no download ever carries more
   and the metric printed near the end survives. A child that left the run's process group and still holds a raw file
   can therefore never change a published log. A run whose raw files are missing at this point fails the job.
5. Collects the environment fingerprint and writes the result record atomically (temporary file, then ``os.replace``),
   so the result exists whole or not at all, and only after every published log exists; any failure before that point
   leaves no result file.

SIGTERM (and SIGHUP on POSIX) is turned into an error while the runner works: the running command's process group,
which lives in a session of its own and never receives a signal sent to the runner, is killed and reaped, the raw
files are removed, no result is written and the runner exits 1.

Spec record (JSON object, every key required, no other key allowed)::

    {"schema": 1, "job_id": "...", "kind": "metric|guard|setup|profile", "snapshot": "...", "runtime": "...",
     "command": "shell string", "repeats": 1, "timeout_s": 300, "workdir": "/abs", "logs_dir": "/abs",
     "result_path": "/abs/result.json", "heartbeat_s": 30}

Result record::

    {"schema": 1, "job_id": "...", "snapshot": "...", "runtime": "...",
     "env": {"compute", "accelerator", "GPU", "driver", "CUDA", "Python", "framework"},
     "runs": [{"exit": 0, "timed_out": false}, ...]}

Standard library only, Python 3.10+, importable on every OS. The VM is Linux; on native Windows (local tests only) the
process group is created with ``CREATE_NEW_PROCESS_GROUP`` and killed with ``taskkill /T /F``, falling back to
``Popen.kill``.

Usage:
    colab_vm_runner.py {job,setup} SPEC
    colab_vm_runner.py notebook NOTEBOOK [NOTEBOOK ...]

``notebook`` is the command of a job of kind ``notebook``: it runs inside such a job, not instead of the two modes
above. It executes each notebook in a real Jupyter kernel with the notebook's folder as working folder, writes the
executed copy under ``colab-executed/`` after every cell, and exits 0 only when every notebook ran to its end.

Exit codes:
    0 — result file written, even when a run failed or timed out
    1 — invalid spec, a termination signal, or the runner itself failed; no result file
    2 — usage error (argparse)
    3 — another runner holds the job lock; nothing touched, no result file
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import importlib.metadata
import itertools
import json
import math
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum, IntEnum
from pathlib import Path
from typing import Any, BinaryIO

#: Version of the spec and result records this runner reads and writes; any other version is refused.
SCHEMA_VERSION = 1
#: Name of the advisory lock file kept in the job directory (the parent of ``result_path``).
LOCK_FILE_NAME = "runner.lock"
#: Private directory inside ``logs_dir`` holding each run's raw output until it is published.
RAW_DIR_NAME = ".raw"
#: Largest published log file in bytes; a larger raw file is published as its head and tail around a marker, so no
#: download of a log ever carries more. Equal to the host helper's ``LOG_CAP``, which therefore never cuts again.
LOG_CAP_BYTES = 10 * 1024 * 1024
#: Bytes of the cap kept free for the cut marker when a log is cut to head and tail.
CUT_RESERVE_BYTES = 256
#: Signals turned into :class:`RunnerTerminated` while the runner works; a name the OS lacks is skipped.
TERMINATION_SIGNALS = ("SIGTERM", "SIGHUP")
#: Value of every fingerprint field the runner cannot determine.
ABSENT = "none"
#: Compute route this runner reports; it only ever runs on a Colab VM.
COMPUTE = "colab"
#: Bound in seconds on each ``nvidia-smi`` probe and on ``taskkill``; process start is slow on some hosts.
PROBE_TIMEOUT_S = 30.0
#: Exit status recorded for a repeat that was never started because the job's budget was already spent.
NOT_STARTED_EXIT = 124
#: Bound in seconds on reaping a run's shell after its process group was killed.
REAP_TIMEOUT_S = 30.0
#: Environment variable a TPU VM sets to its accelerator type (for example ``v5litepod-1``).
TPU_TYPE_VARIABLE = "TPU_ACCELERATOR_TYPE"
#: Folder, under the job's working directory, the executed notebooks are written to.
NOTEBOOK_OUT_DIR = "colab-executed"
#: Seconds kept back from the job's limit to save the notebook and end the kernel; never more than a tenth of it.
NOTEBOOK_MARGIN_S = 30.0
#: Largest executed notebook in bytes. It stays below the host's download cap, since Colab's file service adds a little
#: metadata to every cell on the way, and a copy over that cap would be cut into broken JSON.
NOTEBOOK_CAP_BYTES = 99 * 1024 * 1024
#: A copy is saved again only after this many times the seconds the last save took, so saving a large one between short
#: cells stays a small part of the paid time.
NOTEBOOK_SAVE_SPACING = 10
#: What the last run left in a cell's metadata: when it ran, how it ended and who ran it.
NOTEBOOK_RUN_METADATA = ("execution", "executionInfo", "outputId")
#: Longest error text printed for a failed cell, in characters.
NOTEBOOK_ERROR_CHARS = 300
#: File in the job directory that tells the host whether the runner lives: the time of its last beat, or ``ended``
#: once it stopped without a result.
ALIVE_FILE, ALIVE_ENDED = "alive", "ended"
#: File in the job directory that holds disk space while a notebook runs, and its size: a notebook that fills the disk
#: then still gets its log, of ``LOG_CAP_BYTES`` at most, and its result out.
ROOM_FILE, ROOM_BYTES = "room", LOG_CAP_BYTES + 1024 * 1024
#: What the runner tells the notebook job about itself, through its environment.
ENV_JOB_DIR, ENV_RUN_LIMIT = "AIRIG_JOB_DIR", "AIRIG_RUN_LIMIT_S"
#: Run in the kernel before the first cell: what a browser would answer is answered or refused at once, never awaited.
NOTEBOOK_SHIM = """def _airig_headless():
    def refuse(what):
        def call(*_args, **_kwargs):
            raise RuntimeError(what + " needs a browser; this is a headless Colab run")

        return call

    try:
        from google.colab import userdata
    except ImportError:
        userdata = None
    if userdata is not None:
        missing = getattr(userdata, "SecretNotFoundError", KeyError)

        def get(key):
            error = missing(key)
            # Set afterwards: the library's error puts words of its own around what it is given.
            error.args = (f"colab-session sends no secrets: {key} is not available",)
            raise error

        userdata.get = get
    for module, name in (("drive", "mount"), ("files", "upload"), ("auth", "authenticate_user")):
        try:
            found = __import__("google.colab." + module, fromlist=[name])
        except ImportError:
            continue
        setattr(found, name, refuse("google.colab." + module + "." + name))
    try:
        from google.colab import _message
    except ImportError:
        _message = None
    if hasattr(_message, "read_reply_from_input"):

        def reply(_message_id, timeout_sec=None):
            # Every other question to the browser waits here. One with a limit goes on without an answer by itself.
            if not timeout_sec:
                refuse("this call")()

        _message.read_reply_from_input = reply
    try:
        from google.colab import files
    except ImportError:
        return

    def download(path, *_args, **_kwargs):
        print(f"files.download({path!r}): no browser here; the file comes back if the run names it in --fetch")

    files.download = download


_airig_headless()
del _airig_headless
"""

#: Distributions reported in the ``framework`` fingerprint field, in this fixed order.
FRAMEWORK_DISTRIBUTIONS = ("torch", "jax")

#: Every key a schema-1 spec carries; a missing or extra key is refused.
_SPEC_KEYS = frozenset(
    {
        "schema",
        "job_id",
        "kind",
        "snapshot",
        "runtime",
        "command",
        "repeats",
        "timeout_s",
        "workdir",
        "logs_dir",
        "result_path",
        "heartbeat_s",
    }
)
#: Keys a spec may carry beside the required ones.
_OPTIONAL_SPEC_KEYS = frozenset({"approved_s"})
#: Job ids are used by the host in file and directory names, so they stay short and filename-safe.
_JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
#: One ``nvidia-smi -L`` line: ``GPU 0: Tesla T4 (UUID: GPU-...)``.
_GPU_LIST_RE = re.compile(r"^GPU \d+: (?P<name>.+?) \(UUID:", re.MULTILINE)
#: Header fields of plain ``nvidia-smi`` output: ``Driver Version: 580.82.07      CUDA Version: 13.0``.
_DRIVER_RE = re.compile(r"Driver Version:\s*(?P<value>[0-9][\w.]*)")
_CUDA_RE = re.compile(r"CUDA Version:\s*(?P<value>[0-9][\w.]*)")
#: GPU model markers (uppercase word sequences) mapped to the Colab hardware names the host helper accepts.
_GPU_TYPES = (
    ("RTX PRO 6000", "G4"),
    ("H100", "H100"),
    ("A100", "A100"),
    ("L4", "L4"),
    ("T4", "T4"),
)
#: TPU type such as ``v5litepod-1``, ``v5e-1`` or ``v6e1``: generation, variant, chip count.
_TPU_TYPE_RE = re.compile(r"(?P<generation>v\d+)(?P<variant>[a-z]*)-?(?P<chips>\d+)")


class Mode(str, Enum):
    """Runner mode passed on the command line by the Colab cell."""

    JOB = "job"
    SETUP = "setup"


class Kind(str, Enum):
    """Kind of work a spec describes; guard and setup always run once."""

    METRIC = "metric"
    GUARD = "guard"
    SETUP = "setup"
    PROFILE = "profile"
    NOTEBOOK = "notebook"


#: Kinds whose spec must ask for exactly one run.
_SINGLE_RUN_KINDS = frozenset({Kind.GUARD, Kind.SETUP, Kind.NOTEBOOK})


class ExitCode(IntEnum):
    """Process exit status of the runner, as the host helper reads it."""

    OK = 0
    FAILED = 1
    USAGE = 2
    LOCKED = 3


class RunnerError(Exception):
    """Base class of every failure the runner reports without writing a result."""


class SpecError(RunnerError):
    """The job spec is unreadable, has an unknown schema, or holds an invalid field."""


class LockHeldError(RunnerError):
    """Another runner holds the job directory's lock."""


class RunnerTerminated(RunnerError):
    """A termination signal reached the runner; the running command was killed first and no result is written."""


@dataclass(frozen=True, slots=True)
class JobSpec:
    """Validated schema-1 job spec, as the host helper wrote it.

    Attributes:
        job_id: Fresh id the host gave this submission; copied into the result.
        kind: What the command measures or prepares.
        snapshot: Id of the synced code snapshot; copied into the result.
        runtime: Name of the Colab runtime; copied into the result.
        command: Shell command line run once per repeat.
        repeats: Number of runs, at least 1; exactly 1 for guard and setup.
        timeout_s: Wall-clock limit of each run, in seconds.
        workdir: Directory the command runs in.
        logs_dir: Directory receiving ``run<k>.out`` and ``run<k>.err``.
        result_path: Where the result record is written.
        heartbeat_s: Seconds between heartbeat lines while a run is going.
        approved_s: Approved limit of each run when the host shortened ``timeout_s`` below it, else equal or ``None``.
    """

    job_id: str
    kind: Kind
    snapshot: str
    runtime: str
    command: str
    repeats: int
    timeout_s: float
    workdir: Path
    logs_dir: Path
    result_path: Path
    heartbeat_s: float
    approved_s: float | None = None

    @property
    def lock_path(self) -> Path:
        """Return the lock file of this spec's job directory."""
        return self.result_path.parent / LOCK_FILE_NAME

    @property
    def raw_dir(self) -> Path:
        """Return the private directory holding raw run output until it is published."""
        return self.logs_dir / RAW_DIR_NAME

    def log_paths(self, index: int) -> tuple[Path, Path]:
        """Return the published stdout and stderr files of run ``index`` (counted from 1)."""
        return self.logs_dir / f"run{index}.out", self.logs_dir / f"run{index}.err"

    def raw_log_paths(self, index: int) -> tuple[Path, Path]:
        """Return the raw stdout and stderr files run ``index`` writes into (counted from 1)."""
        return self.raw_dir / f"run{index}.out", self.raw_dir / f"run{index}.err"


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """Exit status of one run and whether it hit its wall-clock limit.

    Attributes:
        exit: Return code of the run's shell; negative on POSIX when a signal ended it.
        timed_out: True when the runner killed the run's process group at the limit.
        limit_s: Seconds the job's budget cut this run's limit to; 0 when it was never started, None when not cut.
    """

    exit: int
    timed_out: bool
    limit_s: int | None = None

    def to_record(self) -> dict[str, object]:
        """Return the JSON form stored in the result's ``runs`` list; ``limit_s`` only for a run the budget cut."""
        record: dict[str, object] = {"exit": self.exit, "timed_out": self.timed_out}
        if self.limit_s is not None:
            record["limit_s"] = self.limit_s
        return record


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """Environment a measurement ran in, compared field by field across a campaign.

    Every field is a string; a field the runner cannot determine is ``"none"``.

    Attributes:
        compute: Compute route, always ``"colab"`` for this runner.
        accelerator: Colab hardware type (``T4``, ``L4``, ``G4``, ``H100``, ``A100``, ``v5e1``, ``v6e1``), or ``none``
            on a VM without an accelerator (a CPU runtime); an unrecognised GPU keeps its reported model name, an
            unrecognised TPU its lowercased type.
        gpu: GPU model name reported by ``nvidia-smi -L``.
        driver: NVIDIA driver version from the ``nvidia-smi`` header.
        cuda: CUDA version from the ``nvidia-smi`` header.
        python: Version of the Python running the runner.
        framework: Installed ``torch`` and ``jax`` versions as ``torch==X,jax==Y`` (only those present).
    """

    compute: str
    accelerator: str
    gpu: str
    driver: str
    cuda: str
    python: str
    framework: str

    def to_record(self) -> dict[str, str]:
        """Return the JSON form stored as the result's ``env`` object, with the contract's key spelling."""
        return {
            "compute": self.compute,
            "accelerator": self.accelerator,
            "GPU": self.gpu,
            "driver": self.driver,
            "CUDA": self.cuda,
            "Python": self.python,
            "framework": self.framework,
        }


def _text_field(raw: Mapping[str, object], key: str) -> str:
    """Return a non-empty string field of the raw spec or raise :class:`SpecError`."""
    value = raw[key]
    if not isinstance(value, str) or not value.strip():
        raise SpecError(f"spec field {key!r} must be a non-empty string")
    return value


def _int_field(raw: Mapping[str, object], key: str, minimum: int) -> int:
    """Return an integer field of at least ``minimum`` or raise :class:`SpecError` (booleans are refused)."""
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise SpecError(f"spec field {key!r} must be an integer of at least {minimum}")
    return value


def _seconds_field(raw: Mapping[str, object], key: str) -> float:
    """Return a finite, positive number of seconds or raise :class:`SpecError` (booleans are refused)."""
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise SpecError(f"spec field {key!r} must be a positive, finite number of seconds")
    return float(value)


def _path_field(raw: Mapping[str, object], key: str) -> Path:
    """Return an absolute path field or raise :class:`SpecError`; relative paths are ambiguous on the VM."""
    path = Path(_text_field(raw, key))
    if not path.is_absolute():
        raise SpecError(f"spec field {key!r} must be an absolute path")
    return path


def _kind_field(raw: Mapping[str, object], mode: Mode) -> Kind:
    """Return the spec's kind after checking it is known and matches the runner mode."""
    try:
        kind = Kind(raw["kind"])
    except ValueError:
        allowed = ", ".join(k.value for k in Kind)
        raise SpecError(f"spec field 'kind' must be one of: {allowed}") from None
    if (mode is Mode.SETUP) != (kind is Kind.SETUP):
        raise SpecError(f"mode {mode.value!r} cannot run a spec of kind {kind.value!r}")
    return kind


def _read_raw_spec(path: Path) -> dict[str, object]:
    """Read the spec file as a JSON object whose schema and key set match schema 1."""
    try:
        raw = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SpecError(f"cannot read spec {path}: {exc}") from None
    if not isinstance(raw, dict):
        raise SpecError("spec must be a JSON object")
    schema = raw.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise SpecError(f"unsupported spec schema {schema!r}; this runner reads schema {SCHEMA_VERSION}")
    missing = sorted(_SPEC_KEYS - raw.keys())
    unknown = sorted(raw.keys() - _SPEC_KEYS - _OPTIONAL_SPEC_KEYS)
    if missing or unknown:
        raise SpecError(f"spec keys differ from schema {SCHEMA_VERSION}: missing {missing}, unknown {unknown}")
    return raw


def load_spec(path: Path, mode: Mode) -> JobSpec:
    """Read and validate a schema-1 job spec for the given runner mode.

    Args:
        path: JSON spec file written by the host helper.
        mode: Mode the cell started the runner in.

    Returns:
        The validated spec.

    Raises:
        SpecError: When the file is unreadable, its schema is not 1, a key is missing or unknown, a value has the wrong
            type or range, a path is relative, or the kind does not match the mode.

    Examples:
        No doctest — reads a file; covered by pytest with ``tmp_path``.
    """
    raw = _read_raw_spec(path)
    job_id = _text_field(raw, "job_id")
    if not _JOB_ID_RE.fullmatch(job_id):
        raise SpecError("spec field 'job_id' must be 1-128 characters of letters, digits, '.', '_' or '-'")
    kind = _kind_field(raw, mode)
    repeats = _int_field(raw, "repeats", 1)
    if kind in _SINGLE_RUN_KINDS and repeats != 1:
        raise SpecError(f"spec kind {kind.value!r} runs exactly once; got repeats={repeats}")
    return JobSpec(
        job_id=job_id,
        kind=kind,
        snapshot=_text_field(raw, "snapshot"),
        runtime=_text_field(raw, "runtime"),
        command=_text_field(raw, "command"),
        repeats=repeats,
        timeout_s=_seconds_field(raw, "timeout_s"),
        workdir=_path_field(raw, "workdir"),
        logs_dir=_path_field(raw, "logs_dir"),
        result_path=_path_field(raw, "result_path"),
        heartbeat_s=_seconds_field(raw, "heartbeat_s"),
        approved_s=_seconds_field(raw, "approved_s") if "approved_s" in raw else None,
    )


def _write_atomic(path: Path, fill: Callable[[BinaryIO], object]) -> None:
    """Write a file so readers see either no file or the complete file, never a partial one.

    ``fill`` writes the content into a temporary file in the same directory, which is flushed to disk and then moved
    over ``path`` with ``os.replace``; a failure removes the temporary file and leaves ``path`` untouched.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("wb") as handle:
            fill(handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _cut_marker(dropped: int) -> bytes:
    """Return the line that stands where a log was cut, naming how many bytes were left out."""
    return f"\n[... {dropped} bytes cut on the VM; head and tail kept ...]\n".encode("ascii")


def publish_log(raw: Path, published: Path, cap: int = LOG_CAP_BYTES) -> None:
    """Publish a raw output file, cut to at most ``cap`` bytes, as a new file; remove the raw file.

    A raw file within the cap is published whole. A larger one is published as its head and tail around a marker line,
    and only those two parts are read, so neither the runner's memory nor the host's download ever handles more than
    about the cap, and the metric a program prints near its end survives.

    The published file is a new inode written through a temporary file and ``os.replace``, so a child that outlived
    its run and still holds the raw file can never change what the host downloads. Removing the raw file is best
    effort: on Windows a child still holding it blocks the removal (the VM is Linux, where removal always works), and
    nothing downloads from the raw directory.

    Args:
        raw: Raw ``run<k>.out`` or ``run<k>.err`` file a run wrote into.
        published: File the host downloads.
        cap: Largest published size in bytes (more than ``CUT_RESERVE_BYTES``).

    Raises:
        OSError: When the raw file is missing or unreadable, or the published file cannot be written.
        ValueError: When a file must be cut and ``cap`` leaves no room for its head and tail.

    Examples:
        No doctest — reads and writes files; covered by pytest with ``tmp_path``.
    """
    with raw.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        if size <= cap:
            body = source.read(size)
        else:
            keep = (cap - CUT_RESERVE_BYTES) // 2
            if keep <= 0:
                raise ValueError(f"log cap {cap} leaves no room for head and tail")
            head = source.read(keep)
            source.seek(size - keep)
            body = head + _cut_marker(size - 2 * keep) + source.read(keep)
    _write_atomic(published, lambda handle: handle.write(body))
    with contextlib.suppress(OSError):
        raw.unlink()


def _lock_descriptor(descriptor: int) -> None:
    """Take a non-blocking exclusive lock on an open descriptor, or raise when another holder has it.

    ``flock`` locks belong to the open file description, so a second open of the same file conflicts even inside one
    process, and the kernel drops the lock when a killed runner's descriptors close.
    """
    if os.name == "nt":
        import msvcrt

        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        return
    import fcntl

    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_descriptor(descriptor: int) -> None:
    """Release the lock taken by :func:`_lock_descriptor`; closing the descriptor would release it as well."""
    with contextlib.suppress(OSError):
        if os.name == "nt":
            import msvcrt

            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
            return
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_UN)


class JobLock:
    """Exclusive advisory lock that keeps a second runner out of one job directory.

    The lock file is created if needed and never deleted: deleting it would let a later runner lock a new file while an
    earlier one still holds the old one. A runner that dies loses the lock with its descriptors, so no stale lock can
    strand the directory.

    Examples:
        No doctest — locks a file; covered by pytest with ``tmp_path``.
    """

    def __init__(self, path: Path) -> None:
        """Remember the lock file path; nothing is opened until the context is entered."""
        self.path = path
        self._descriptor: int | None = None

    def __enter__(self) -> JobLock:
        """Open and lock the file, raising :class:`LockHeldError` when another runner holds it."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _lock_descriptor(descriptor)
        except OSError as exc:
            os.close(descriptor)
            if isinstance(exc, (BlockingIOError, PermissionError)):
                raise LockHeldError(f"another runner holds {self.path}") from None
            raise
        self._descriptor = descriptor
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Unlock and close the file."""
        descriptor, self._descriptor = self._descriptor, None
        if descriptor is None:
            return
        try:
            _unlock_descriptor(descriptor)
        finally:
            os.close(descriptor)


def _say(line: str) -> None:
    """Print one progress line to stdout and flush it, since the cell's stdout is not a terminal."""
    print(line, flush=True)


@contextlib.contextmanager
def termination_as_exception() -> Iterator[None]:
    """Raise :class:`RunnerTerminated` on SIGTERM (and SIGHUP where it exists) inside the block; restore handlers after.

    The run lives in a session of its own, so a signal that ends the runner never reaches it; turning the signal into
    an exception lets the runner's own kill path stop and reap the run first. A handler can only be installed from the
    main thread; elsewhere the block runs with the handlers it found.

    Examples:
        No doctest — installs signal handlers; covered by pytest with a signal raised in the test process.
    """
    previous: dict[int, Any] = {}
    terminating = False

    def raise_once(signum: int, _frame: object) -> None:
        """Start unwinding once, so another shutdown signal cannot interrupt cleanup."""
        nonlocal terminating
        if not terminating:
            terminating = True
            raise RunnerTerminated(f"stopped by signal {signum}")

    for name in TERMINATION_SIGNALS:
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        with contextlib.suppress(ValueError, OSError):
            previous[signum] = signal.signal(signum, raise_once)
    try:
        yield
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)


@contextlib.contextmanager
def _block_termination(*, windows: bool) -> Iterator[Callable[[], set[signal.Signals]] | None]:
    """Defer shutdown on POSIX and offer the original mask for restoring it in the forked child."""
    if windows or not hasattr(signal, "pthread_sigmask"):
        yield None
        return
    signals = {getattr(signal, name) for name in TERMINATION_SIGNALS if hasattr(signal, name)}
    original = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    restore = functools.partial(signal.pthread_sigmask, signal.SIG_SETMASK, original)
    try:
        yield restore
    finally:
        restore()


def _group_popen_kwargs(windows: bool) -> dict[str, Any]:
    """Return the ``Popen`` keywords that start a run in a process group of its own."""
    if windows:
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _taskkill_program() -> str | None:
    """Resolve the Windows utility only when the runner has its local plugin beside it."""
    # The Linux VM receives this script alone. A standalone copy must not borrow a different install.
    bin_dir = Path(__file__).resolve().parent
    if not (bin_dir / "_colab" / "_path_executable.py").is_file():
        return None
    if str(bin_dir) not in sys.path:
        sys.path.insert(0, str(bin_dir))
    from _colab._path_executable import system_program

    return system_program("taskkill")


def kill_process_group(
    proc: subprocess.Popen[bytes],
    *,
    windows: bool,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> None:
    """Kill a run's whole process group: the shell, its children and their children.

    On POSIX the run was started in a new session, so its process group id equals the shell's pid and ``SIGKILL`` to
    the group reaches every descendant that did not start its own session. On Windows ``taskkill /T /F`` kills the
    process tree while the shell is alive; its non-zero exit when a member already ended is expected and ignored, and
    ``Popen.kill`` follows as a fallback for the shell itself.

    Args:
        proc: The run's shell process.
        windows: True on native Windows.
        run: ``subprocess.run`` seam for tests.

    Examples:
        No doctest — kills processes; covered by pytest with real children and with fakes for each platform branch.
    """
    if windows:
        taskkill = _taskkill_program()
        if taskkill is not None:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                run(
                    [taskkill, "/T", "/F", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=PROBE_TIMEOUT_S,
                    check=False,
                )
        with contextlib.suppress(OSError):
            proc.kill()
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)


def _sweep_group(proc: subprocess.Popen[bytes], *, windows: bool) -> None:
    """Kill processes a finished run left behind in its group, so they cannot load later runs or write to its files.

    POSIX only: on Windows the tree of a dead shell cannot be found, and its pid may already belong to another process.
    """
    if windows:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)


def _kill_and_reap(proc: subprocess.Popen[bytes], *, windows: bool, timed_out: bool = False) -> None:
    """Kill the group and reap its shell, preserving any error that was already unwinding the run."""
    kill_process_group(proc, windows=windows)
    try:
        proc.wait(timeout=REAP_TIMEOUT_S)  # launch-ok: bounded shell reap after killing the run group.
    except subprocess.TimeoutExpired:
        if timed_out:
            raise


def _note_alive(folder: Path, text: str) -> None:
    """Write whether the runner lives, always in the same few bytes, so that a full disk still takes it."""
    with contextlib.suppress(OSError):
        path = folder / ALIVE_FILE
        with path.open("r+b" if path.exists() else "wb") as handle:
            handle.write(f"{text:<16}".encode("ascii"))


def _wait_with_heartbeat(
    proc: subprocess.Popen[bytes], *, index: int, timeout_s: float, heartbeat_s: float, folder: Path | None = None
) -> bool:
    """Wait for a run's shell to exit, beating every ``heartbeat_s`` in the output and ``folder``; True on timeout."""
    start = time.monotonic()
    if folder is not None:
        _note_alive(folder, f"{start:.0f}")
    deadline = start + timeout_s
    next_beat = start + heartbeat_s
    while proc.poll() is None:
        now = time.monotonic()
        if now >= deadline:
            return True
        with contextlib.suppress(subprocess.TimeoutExpired):
            # launch-ok: each heartbeat wait ends by the run deadline.
            proc.wait(timeout=max(0.0, min(deadline, next_beat) - now))
        if proc.returncode is None and time.monotonic() >= next_beat:
            _say(f"HEARTBEAT run={index} elapsed_s={time.monotonic() - start:.0f}")
            if folder is not None:
                _note_alive(folder, f"{time.monotonic():.0f}")
            next_beat = time.monotonic() + heartbeat_s
    return False


def _run_once(spec: JobSpec, index: int, child_env: Mapping[str, str], *, windows: bool) -> RunOutcome:
    """Run the spec's command once in its own process group with output redirected to its two raw run files.

    Any exception while the run is going, a termination signal included, kills the run's group and reaps its shell
    (bounded by ``REAP_TIMEOUT_S``) before it propagates.
    """
    out_path, err_path = spec.raw_log_paths(index)
    proc: subprocess.Popen[bytes] | None = None
    timed_out = False
    try:
        try:
            # Popen can be interrupted after fork but before returning the process handle.
            with (
                out_path.open("wb") as out_file,
                err_path.open("wb") as err_file,
                _block_termination(windows=windows) as restore_child_mask,
            ):
                # launch-ok: _kill_and_reap stops the run group on heartbeat loop timeout.
                proc = subprocess.Popen(  # noqa: S602 - the spec's command is a shell string by contract
                    spec.command,
                    shell=True,
                    cwd=spec.workdir,
                    env={**child_env, ENV_RUN_LIMIT: str(spec.timeout_s)},
                    stdin=subprocess.DEVNULL,
                    stdout=out_file,
                    stderr=err_file,
                    # The runner launches from its single thread. The child needs its normal signal mask.
                    preexec_fn=restore_child_mask,
                    **_group_popen_kwargs(windows),
                )
            timed_out = _wait_with_heartbeat(
                proc,
                index=index,
                timeout_s=spec.timeout_s,
                heartbeat_s=spec.heartbeat_s,
                folder=spec.result_path.parent,
            )
        finally:
            if proc is not None:
                with _block_termination(windows=windows):
                    if proc.returncode is None:
                        _kill_and_reap(proc, windows=windows, timed_out=timed_out)
                    else:
                        _sweep_group(proc, windows=windows)
                    exit_code = proc.returncode
                    proc = None
    except RunnerTerminated:
        # If the first signal arrived while another error was entering cleanup, finish it now.
        if proc is not None:
            with _block_termination(windows=windows):
                _kill_and_reap(proc, windows=windows)
        raise
    return RunOutcome(exit=exit_code, timed_out=timed_out)


def _probe(run: Callable[..., subprocess.CompletedProcess[bytes]], argv: list[str]) -> str | None:
    """Run a probe command and return its decoded stdout, or None when it fails in any way."""
    try:
        completed = run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=PROBE_TIMEOUT_S, check=False)
        if completed.returncode != 0:
            return None
        return completed.stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None


def gpu_accelerator(name: str) -> str:
    """Map a GPU model name to the Colab hardware type the host helper uses for it.

    Matching is on whole words of the uppercased name, so ``L40S`` is not taken for ``L4``. A model outside the Colab
    list keeps its reported name, so it never compares equal to a requested type.

    Args:
        name: Model name as ``nvidia-smi -L`` reports it.

    Returns:
        ``T4``, ``L4``, ``G4``, ``H100``, ``A100``, or the name itself.

    Examples:
        >>> gpu_accelerator("Tesla T4"), gpu_accelerator("NVIDIA A100-SXM4-40GB"), gpu_accelerator("NVIDIA L40S")
        ('T4', 'A100', 'NVIDIA L40S')
    """
    words = f" {' '.join(re.findall(r'[A-Z0-9]+', name.upper()))} "
    for marker, accelerator in _GPU_TYPES:
        if f" {marker} " in words:
            return accelerator
    return name


def tpu_accelerator(raw: str) -> str:
    """Map a TPU VM's accelerator type to the hardware spelling the host helper uses.

    ``v5litepod-1`` and ``v5e-1`` both give ``v5e1``; ``v6e-1`` gives ``v6e1``. A type without a variant letter, such as
    the legacy ``v2-8``, is kept as given.

    Args:
        raw: Value of the TPU type environment variable; empty when the VM has no TPU.

    Returns:
        ``none`` for an empty value, the Colab spelling for a recognised type, else the lowercased value.

    Examples:
        >>> tpu_accelerator("v5litepod-1"), tpu_accelerator("v6e-1"), tpu_accelerator(""), tpu_accelerator("v2-8")
        ('v5e1', 'v6e1', 'none', 'v2-8')
    """
    value = raw.strip().lower()
    if not value:
        return ABSENT
    match = _TPU_TYPE_RE.fullmatch(value)
    if match is None or not match["variant"]:
        return value
    variant = "e" if match["variant"] == "litepod" else match["variant"]
    return f"{match['generation']}{variant}{match['chips']}"


def framework_versions(version: Callable[[str], str] = importlib.metadata.version) -> str:
    """Report installed ``torch`` and ``jax`` versions from package metadata, without importing either framework.

    Args:
        version: ``importlib.metadata.version`` seam for tests.

    Returns:
        ``torch==X,jax==Y`` with only the installed distributions, in that order, or ``none``.

    Examples:
        >>> framework_versions(lambda name: "2.8.0")
        'torch==2.8.0,jax==2.8.0'
    """
    found = []
    for distribution in FRAMEWORK_DISTRIBUTIONS:
        with contextlib.suppress(importlib.metadata.PackageNotFoundError):
            found.append(f"{distribution}=={version(distribution)}")
    return ",".join(found) or ABSENT


def collect_fingerprint(
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    environ: Mapping[str, str] = os.environ,
    version: Callable[[str], str] = importlib.metadata.version,
) -> Fingerprint:
    """Collect the environment fingerprint of this VM.

    The GPU name comes from ``nvidia-smi -L``; driver and CUDA versions come from the header of plain ``nvidia-smi``
    (``Driver Version: …  CUDA Version: …``). The two reads are independent, so one failing leaves the other's fields
    set. Without a GPU, the accelerator comes from the TPU type environment variable. Every probe failure, a missing
    ``nvidia-smi`` included, yields ``none`` for the affected fields instead of an error.

    Args:
        which: ``shutil.which`` seam for tests.
        run: ``subprocess.run`` seam for tests.
        environ: Environment to read the TPU type from.
        version: ``importlib.metadata.version`` seam for tests.

    Returns:
        The fingerprint; absent fields are ``none``.

    Examples:
        No doctest — probes the host; covered by pytest with fakes.
    """
    smi = which("nvidia-smi")
    gpu = driver = cuda = ABSENT
    if smi:
        listing = _probe(run, [smi, "-L"]) or ""
        gpu_match = _GPU_LIST_RE.search(listing)
        gpu = gpu_match["name"].strip() if gpu_match else ABSENT
        header = _probe(run, [smi]) or ""
        driver_match, cuda_match = _DRIVER_RE.search(header), _CUDA_RE.search(header)
        driver = driver_match["value"] if driver_match else ABSENT
        cuda = cuda_match["value"] if cuda_match else ABSENT
    accelerator = gpu_accelerator(gpu) if gpu != ABSENT else tpu_accelerator(environ.get(TPU_TYPE_VARIABLE, ""))
    return Fingerprint(
        compute=COMPUTE,
        accelerator=accelerator,
        gpu=gpu,
        driver=driver,
        cuda=cuda,
        python=platform.python_version(),
        framework=framework_versions(version),
    )


def write_result_atomic(path: Path, record: Mapping[str, object]) -> None:
    """Write a JSON record so readers see either no file or the complete file.

    The record goes to a temporary file in the same directory, is flushed to disk, then moved over ``path`` with
    ``os.replace``; a failure removes the temporary file and leaves ``path`` untouched.

    Args:
        path: Final location of the record.
        record: JSON-serialisable mapping.

    Examples:
        No doctest — writes a file; covered by pytest with ``tmp_path``.
    """
    data = (json.dumps(record, indent=2) + "\n").encode("utf-8")
    _write_atomic(path, lambda handle: handle.write(data))


def build_result(spec: JobSpec, runs: Sequence[RunOutcome], fingerprint: Fingerprint) -> dict[str, object]:
    """Assemble the schema-1 result record of a finished job.

    Args:
        spec: The job's spec.
        runs: One outcome per run, in run order.
        fingerprint: Environment the runs executed in.

    Returns:
        ``{schema, job_id, snapshot, runtime, env, runs}`` for every kind of job.

    Examples:
        No doctest — needs a full spec; covered by pytest.
    """
    return {
        "schema": SCHEMA_VERSION,
        "job_id": spec.job_id,
        "snapshot": spec.snapshot,
        "runtime": spec.runtime,
        "env": fingerprint.to_record(),
        "runs": [outcome.to_record() for outcome in runs],
    }


def _run_budgeted(
    spec: JobSpec, index: int, child_env: Mapping[str, str], *, windows: bool, deadline: float, min_run_s: float
) -> RunOutcome:
    """Run one repeat within its share of the budget left, or record it without starting its command.

    A repeat starts only when the budget still holds ``min_run_s`` (its own limit, when that is shorter); it then gets
    an even share of what is left over the repeats to go, never less than that floor.
    """
    left = deadline - time.monotonic()
    floor = min(spec.timeout_s, min_run_s)
    if left <= 0 or left < floor:
        for path in spec.raw_log_paths(index):
            path.write_bytes(b"")
        return RunOutcome(exit=NOT_STARTED_EXIT, timed_out=True, limit_s=0)
    limit = min(spec.timeout_s, left, max(floor, left / (spec.repeats - index + 1)))
    outcome = _run_once(dataclasses.replace(spec, timeout_s=limit), index, child_env, windows=windows)
    approved = spec.approved_s or spec.timeout_s
    return (
        outcome
        if limit >= approved
        else dataclasses.replace(outcome, limit_s=max(min(round(limit), int(approved) - 1), 1))
    )


def _run_all(
    spec: JobSpec, child_env: Mapping[str, str], *, windows: bool, deadline: float | None = None, min_run_s: float = 0.0
) -> list[RunOutcome]:
    """Run every repeat in turn, each writing into its own raw files in the private raw directory."""
    spec.raw_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    runs: list[RunOutcome] = []
    for index in range(1, spec.repeats + 1):
        if deadline is None:
            outcome = _run_once(spec, index, child_env, windows=windows)
        else:
            outcome = _run_budgeted(spec, index, child_env, windows=windows, deadline=deadline, min_run_s=min_run_s)
        _say(f"RUN {index}/{spec.repeats} exit={outcome.exit} timed_out={str(outcome.timed_out).lower()}")
        runs.append(outcome)
    return runs


def _publish_logs(spec: JobSpec) -> None:
    """Publish every run's raw stdout and stderr as ``run<k>`` files in ``logs_dir``.

    Raises:
        OSError: When a run's raw file is missing or a published file cannot be written; no result may follow then.
    """
    for index in range(1, spec.repeats + 1):
        for raw, published in zip(spec.raw_log_paths(index), spec.log_paths(index)):
            publish_log(raw, published)


def _give_room_back(folder: Path) -> None:
    """Free the disk space held for the end of a notebook job; it may be free already."""
    with contextlib.suppress(OSError):
        (folder / ROOM_FILE).unlink()


@contextlib.contextmanager
def _room_kept(spec: JobSpec) -> Iterator[None]:
    """Hold disk space while a notebook runs, for the log and the result that say how it ended.

    Without a result the host runs the job again. Other jobs hold none, since writing it would disturb a measurement; a
    disk without that much space left is no reason not to start.
    """
    folder = spec.result_path.parent
    if spec.kind is Kind.NOTEBOOK:
        with contextlib.suppress(OSError):
            _write_whole(folder / ROOM_FILE, bytes(ROOM_BYTES))
    try:
        yield
    finally:
        _give_room_back(folder)


def run_job(
    spec: JobSpec, *, windows: bool | None = None, budget_s: float | None = None, min_run_s: float = 0.0
) -> None:
    """Run every repeat of a locked job, publish its output and write its result atomically.

    The caller holds the job lock. A result left by an earlier runner at ``result_path`` is removed first, so any
    failure from here on leaves no result file at all. The result is written only after every run's two published log
    files exist. The raw directory is removed on every exit: nothing downloads from it, and without a result the host
    downloads no log, so no raw output stays behind (on Windows a child still holding a raw file keeps it).

    Args:
        spec: Validated spec.
        windows: Platform override for tests; defaults to the running OS.
        budget_s: Seconds all runs together may take from now, shared evenly over the repeats left when it is short; a
            run past its share is killed and marked ``timed_out``, and none starts once nothing is left.
        min_run_s: Fewest seconds of budget worth starting a run with; a shorter per-run limit lowers it.

    Raises:
        RunnerError: When the workdir is missing.
        OSError: When a file or process operation fails, or a run's output files are missing at publication.

    Examples:
        No doctest — runs processes; covered by pytest.
    """
    deadline = None if budget_s is None else time.monotonic() + budget_s
    is_windows = os.name == "nt" if windows is None else windows
    if not spec.workdir.is_dir():
        raise RunnerError(f"workdir {spec.workdir} is not a directory")
    child_env = {**os.environ, ENV_JOB_DIR: str(spec.result_path.parent)}
    spec.result_path.unlink(missing_ok=True)
    spec.logs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _say(f"START job_id={spec.job_id} kind={spec.kind.value} repeats={spec.repeats}")
    try:
        with _room_kept(spec):
            runs = _run_all(spec, child_env, windows=is_windows, deadline=deadline, min_run_s=min_run_s)
        _publish_logs(spec)
    finally:
        shutil.rmtree(spec.raw_dir, ignore_errors=True)
    write_result_atomic(spec.result_path, build_result(spec, runs, collect_fingerprint()))
    _say(f"RESULT={spec.result_path.as_posix()}")


@dataclass(frozen=True, slots=True)
class NotebookRun:
    """How one notebook ended: ``ok``, ``failed`` or ``timeout``, with the cells finished and the error when not ok."""

    status: str
    done: int
    cells: int
    error: str = ""


def _whole_text(text: str) -> str:
    """Return the text with every half character pair replaced: UTF-8 has no form for one, so printing it fails."""
    return text.encode("utf-8", "surrogatepass").decode("utf-8", "replace")


def _join_streams(outputs: list[Any]) -> list[Any]:
    """Join neighbouring text of one stream, so the many small writes of a progress bar count as one output.

    The cap drops whole outputs and leaves a note for each; notes for pieces shorter than a note would save nothing.
    """

    def stream_of(output: Mapping[str, Any]) -> str | None:
        return str(output.get("name")) if output.get("output_type") == "stream" else None

    joined: list[Any] = []
    for name, group in itertools.groupby(outputs, stream_of):
        if name is None:
            joined.extend(group)
            continue
        # Joined once per stream: a progress bar writes thousands of pieces, and adding them one by one takes minutes.
        pieces = [output["text"] for output in group]
        text = "".join(piece if isinstance(piece, str) else "".join(piece) for piece in pieces)
        joined.append({"output_type": "stream", "name": name, "text": text})
    return joined


def _saved_bytes(notebook: Mapping[str, Any], cap: int) -> bytes:
    """Return the executed notebook as JSON within ``cap``; the largest outputs are dropped first.

    It is written the way the download rewrites it (two spaces, ASCII only), so the size measured here is the size that
    arrives. Returns ``b""`` when it does not fit even without outputs: a notebook is never cut in the middle.
    """
    # A copy, since outputs are dropped from it; nbformat fails on a notebook that holds half a character pair.
    document = json.loads(_whole_text(json.dumps(notebook, ensure_ascii=False)))
    for cell in document.get("cells", []):
        if cell.get("outputs"):
            cell["outputs"] = _join_streams(cell["outputs"])
    data = json.dumps(document, indent=2).encode("ascii")
    if len(data) > cap and document.get("metadata", {}).pop("widgets", None):
        # Widgets then show as nothing, which costs less than any output.
        document["metadata"]["colab_session"] = "the state of the widgets was dropped to keep the notebook small"
        data = json.dumps(document, indent=2).encode("ascii")
    if len(data) <= cap:
        return data
    # Counted down rather than encoded again per output, which takes minutes for hundreds of plots.
    left = len(data)
    outputs = [
        (len(json.dumps(output)), c, o)
        for c, cell in enumerate(document.get("cells", []))
        for o, output in enumerate(cell.get("outputs") or [])
    ]
    for size, cell, index in sorted(outputs, reverse=True):
        if left <= cap:
            break
        text = f"[output of {size} bytes dropped: the notebook would be over {cap} bytes]\n"
        note = {"output_type": "stream", "name": "stdout", "text": text}
        document["cells"][cell]["outputs"][index] = note
        # The indented output takes more than ``size`` and the note less than twice its own, so ``left`` is never low.
        left -= size - 2 * len(json.dumps(note))
    data = json.dumps(document, indent=2).encode("ascii")
    return data if len(data) <= cap else b""


def _write_whole(path: Path, data: bytes) -> None:
    """Replace ``path`` with ``data`` in one step, so a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    try:
        part.write_bytes(data)
        os.replace(part, path)
    except OSError:
        # On a full disk the half that was written holds the last free bytes, which the next cell may need.
        with contextlib.suppress(OSError):
            part.unlink()
        raise


def _first_line(error: BaseException) -> str:
    """Return the name and the message of a cell's error on one short line, without terminal colour codes."""
    name = getattr(error, "ename", "") or type(error).__name__
    said = getattr(error, "evalue", "") or str(error)
    said = _whole_text(re.sub(r"\x1b\[[0-9;]*m", "", f"{name}: {said}"))
    return " ".join(said.split())[:NOTEBOOK_ERROR_CHARS]


def _copy_path(path: Path) -> Path:
    """Return where the executed copy goes; Colab's file service does not serve names that start with a dot.

    Examples:
        >>> _copy_path(Path(".examples/a.ipynb")).as_posix()
        'colab-executed/_examples/a.ipynb'
    """
    return Path(NOTEBOOK_OUT_DIR, *(f"_{part[1:]}" if part.startswith(".") else part for part in path.parts))


def _tell(line: str) -> None:
    """Print one line about a notebook; the disk that holds the job's output may be full, which must not end it.

    A line that could not be written stays in the stream's buffer and goes out with the next one that can.
    """
    with contextlib.suppress(OSError):
        _say(line)


def _forget_last_run(notebook: Any) -> None:
    """Remove what an earlier run left in the file: it must not read as a result of this one when that stops early."""
    for cell in notebook.cells:
        if cell.cell_type == "code":
            cell.outputs, cell.execution_count = [], None
            for key in NOTEBOOK_RUN_METADATA:
                cell.metadata.pop(key, None)
    notebook.metadata.pop("widgets", None)


def _execute(path: Path, copy: Path, deadline: float, saved: list[str]) -> NotebookRun:
    """Run one notebook cell by cell, saving the executed copy after each one."""
    import nbformat  # only a Colab image has these; the rest of the runner stays on the standard library
    from nbclient import NotebookClient

    out = copy.resolve()
    notebook = nbformat.read(str(path), as_version=4)
    _forget_last_run(notebook)
    notebook.cells.insert(0, nbformat.v4.new_code_cell(NOTEBOOK_SHIM))
    total = len(notebook.cells) - 1
    client = NotebookClient(
        notebook,
        kernel_name="python3",
        # No limit means none; rounded up, so a cell is never cut before the deadline it is judged by.
        timeout_func=lambda _cell: None if deadline == math.inf else max(math.ceil(deadline - time.monotonic()), 1),
        resources={"metadata": {"path": str(path.parent.resolve())}},
    )

    def save() -> None:
        # Without their state, widgets such as a notebook progress bar show as nothing in the copy.
        client.set_widgets_metadata()
        kept = dict(notebook)
        kept["cells"] = notebook.cells[1:]
        data = _saved_bytes(kept, NOTEBOOK_CAP_BYTES)
        if data:
            _write_whole(out, data)
            if copy.as_posix() not in saved:
                saved.append(copy.as_posix())
                _progress(path, done, total, saved)

    done, status, error = 0, "ok", ""
    saved_at, took, unsaved = -math.inf, 0.0, True
    with client.setup_kernel():
        client.execute_cell(notebook.cells[0], 0, store_history=False)  # so the notebook's own cells count from 1
        for index in range(1, total + 1):
            _tell(f"NOTEBOOK={path.as_posix()} cell={index}/{total}")
            _progress(path, index, total, saved)
            if time.monotonic() >= deadline:
                status, error = "timeout", "the job's time limit was reached"
                break
            try:
                client.execute_cell(notebook.cells[index], index)
            except Exception as failure:
                timed_out = type(failure).__name__ == "CellTimeoutError" or time.monotonic() >= deadline
                status = "timeout" if timed_out else "failed"
                error = "the job's time limit was reached" if timed_out else _first_line(failure)
                unsaved = True
                break
            done = index
            began, unsaved = time.perf_counter(), True
            if began - saved_at >= NOTEBOOK_SAVE_SPACING * took:
                # A save that fails, on a full disk for one, costs that save only: a later one brings the same cells.
                with contextlib.suppress(OSError):
                    save()
                    unsaved = False
                saved_at = time.perf_counter()
                took = saved_at - began
        if unsaved:
            # Before the kernel ends, which can take seconds the job may not have.
            try:
                save()
            except OSError as failure:
                lost = f"the copy lacks the last results: {failure.strerror or failure}"
                error = f"{error}; {lost}" if error else lost
    return NotebookRun(status, done, total, error)


def _progress(path: Path, cell: int, total: int, saved: Sequence[str]) -> None:
    """Note the cell about to run, and the copies saved so far, where the host can read it while the kernel is busy.

    It is a note only: one that cannot be written stops nothing.
    """
    folder = os.environ.get(ENV_JOB_DIR)
    if folder:
        record = {"notebook": path.as_posix(), "cell": cell, "cells": total, "saved": list(saved)}
        with contextlib.suppress(OSError):
            _write_whole(Path(folder) / "progress.json", json.dumps(record).encode("utf-8"))


def notebook_main(names: Sequence[str]) -> int:
    """Run the notebooks in turn, one kernel each; a failed one does not stop the next.

    Returns:
        0 when every notebook ran to its end, else 1.
    """
    limit = float(os.environ.get(ENV_RUN_LIMIT) or 0)
    margin = min(NOTEBOOK_MARGIN_S, limit / 10)
    deadline = time.monotonic() + limit - margin if limit else math.inf
    failed = 0
    saved: list[str] = []
    for name in names:
        path = Path(name)
        out = _copy_path(path)
        out.unlink(missing_ok=True)
        try:
            if time.monotonic() >= deadline:
                run = NotebookRun("timeout", 0, 0, "not started: the job's time limit was reached")
            else:
                run = _execute(path, out, deadline, saved)
        except Exception as failure:
            run = NotebookRun("failed", 0, 0, _first_line(failure))
        failed += run.status != "ok"
        # On a line of its own: a program a cell started writes here as well and may leave its last line open.
        _tell(f"\nNOTEBOOK_RESULT={name} status={run.status} cells={run.done}/{run.cells}")
        if run.error:
            _tell(f"NOTEBOOK_ERROR={name} cell={run.done + 1 if run.done < run.cells else 0} {run.error}")
        _tell(f"NOTEBOOK_SAVED={out.as_posix()}" if out.is_file() else f"NOTEBOOK_UNSAVED={name}")
    if os.environ.get(ENV_JOB_DIR):
        # Lines a full disk held back are written when this process ends.
        _give_room_back(Path(os.environ[ENV_JOB_DIR]))
    return 1 if failed else 0


def _budget_left(spec_path: Path, budget_s: float | None) -> float | None:
    """Return the part of the submitted budget still left now, counted from when the spec was written here.

    The host measured the budget after its upload returned, so this machine's own write time of the spec is never later
    than that moment: however long the cell took to start, the runs end inside the approval, and no other clock is read.
    A clock stepped back since the write takes nothing off.
    """
    if budget_s is None:
        return None
    return budget_s - max(0.0, time.time() - spec_path.stat().st_mtime)


def main(argv: list[str] | None = None) -> int:
    """Validate the spec, lock the job directory, run the job and report the runner's exit status.

    Args:
        argv: Argument list (defaults to ``sys.argv[1:]``).

    Returns:
        0 when the result file was written, 1 on an invalid spec, a termination signal or a runner failure, 3 when
        another runner holds the lock (argparse exits 2 on a usage error).

    Examples:
        No doctest — runs processes and writes files; covered by pytest.
    """
    parser = argparse.ArgumentParser(
        prog="colab_vm_runner.py",
        description="Run one Colab job or setup command from a JSON spec and write its result file atomically.",
    )
    parser.add_argument("mode", choices=[mode.value for mode in Mode], help="job or setup")
    parser.add_argument("spec", type=Path, help="path of the JSON job spec (schema 1)")
    parser.add_argument(
        "--budget-s", type=float, help="seconds all runs together may take, counted from when the spec was written"
    )
    parser.add_argument("--min-run-s", type=float, default=0.0, help="fewest seconds of budget to start a run with")
    words = list(sys.argv[1:] if argv is None else argv)
    if words[:1] == ["notebook"]:
        return notebook_main(words[1:])
    args = parser.parse_args(words)
    try:
        with termination_as_exception():
            spec = load_spec(args.spec, Mode(args.mode))
            with JobLock(spec.lock_path):
                try:
                    run_job(spec, budget_s=_budget_left(args.spec, args.budget_s), min_run_s=args.min_run_s)
                except BaseException:
                    # The client that started the cell may be long gone, so the host reads it here.
                    _note_alive(spec.result_path.parent, ALIVE_ENDED)
                    raise
    except LockHeldError as exc:
        print(f"ERROR=locked {exc}", file=sys.stderr, flush=True)
        return ExitCode.LOCKED
    except (RunnerError, OSError, subprocess.SubprocessError) as exc:
        print(f"ERROR=failed {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return ExitCode.FAILED
    except Exception as exc:  # top-level boundary: report the type and frames, never a message that may quote data
        print(f"ERROR=internal {type(exc).__name__}", file=sys.stderr, flush=True)
        traceback.print_tb(exc.__traceback__, file=sys.stderr)
        return ExitCode.FAILED
    return ExitCode.OK


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
