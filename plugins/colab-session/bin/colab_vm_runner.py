#!/usr/bin/env python
"""colab_vm_runner.py — run one Colab job or setup command on the VM and write its result file atomically.

The host helper ``colab_run.py`` uploads this file to the Colab VM and runs it from one blocking cell::

    import subprocess,sys; sys.exit(subprocess.call([sys.executable, "/content/airig/colab_vm_runner.py", MODE, SPEC]))

``MODE`` is ``job`` or ``setup``; ``SPEC`` is the path of a JSON job spec. The runner:

1. Validates the spec. It refuses a schema other than 1, a missing or unknown key, a wrong value type, a relative path,
   and a mode that does not match the spec's kind (``setup`` mode runs only kind ``setup``).
2. Takes an exclusive advisory lock on ``runner.lock`` in the job directory (the directory holding ``result_path``).
   A second runner is refused with exit 3 before it creates, truncates or deletes anything.
3. Parses ``env_file`` as ``KEY=VALUE`` lines without shell evaluation and adds the values to the child environment.
4. Runs ``command`` through the platform shell ``repeats`` times in turn. Each run gets its own process group and its
   own wall-clock limit ``timeout_s``; at the limit the whole group is killed and the run is marked ``timed_out``.
   Stdout and stderr are captured to raw files ``run<k>.out`` and ``run<k>.err`` in the private directory
   ``logs_dir/.raw`` (``k`` counts from 1), so a child that outlives the run never holds a pipe the runner waits on.
   After each run, what is left of its process group is killed (POSIX only). A heartbeat line is printed every
   ``heartbeat_s`` while a run is going.
5. After the last run, publishes every raw file as ``logs_dir/run<k>.out`` and ``logs_dir/run<k>.err``: a new file
   written through a temporary file and ``os.replace``, with every env-file value of at least ``redact_min_len``
   characters masked (empty and shorter values are never replaced), then removes the raw file. A raw file over
   ``LOG_CAP_BYTES`` (10 MB) is published as its redacted head and tail around a marker line, within that cap, so no
   download ever carries more and the metric printed near the end survives. A child that left the run's process group
   and still holds a raw file can therefore never change a published log. A run whose raw files are missing at this
   point fails the job.
6. Collects the environment fingerprint and writes the result record atomically (temporary file, then ``os.replace``),
   so the result exists whole or not at all, and only after every published log exists; any failure before that point
   leaves no result file.

SIGTERM (and SIGHUP on POSIX) is turned into an error while the runner works: the running command's process group,
which lives in a session of its own and never receives a signal sent to the runner, is killed and reaped, the raw
files are removed, no result is written and the runner exits 1.

Spec record (JSON object, every key required, no other key allowed)::

    {"schema": 1, "job_id": "...", "kind": "metric|guard|setup|profile", "snapshot": "...", "runtime": "...",
     "command": "shell string", "repeats": 1, "timeout_s": 300, "workdir": "/abs", "env_file": "/abs" | null,
     "logs_dir": "/abs", "result_path": "/abs/result.json", "redact_min_len": 8, "heartbeat_s": 30}

Result record::

    {"schema": 1, "job_id": "...", "snapshot": "...", "runtime": "...",
     "env": {"compute", "accelerator", "GPU", "driver", "CUDA", "Python", "framework"},
     "runs": [{"exit": 0, "timed_out": false}, ...]}

Standard library only, Python 3.10+, importable on every OS. The VM is Linux; on native Windows (local tests only) the
process group is created with ``CREATE_NEW_PROCESS_GROUP`` and killed with ``taskkill /T /F``, falling back to
``Popen.kill``.

Usage:
    colab_vm_runner.py {job,setup} SPEC

Exit codes:
    0 — result file written, even when a run failed or timed out
    1 — invalid spec or env file, a termination signal, or the runner itself failed; no result file
    2 — usage error (argparse)
    3 — another runner holds the job lock; nothing touched, no result file
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import importlib.metadata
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
#: Private directory inside ``logs_dir`` holding each run's raw output until it is published redacted.
RAW_DIR_NAME = ".raw"
#: Largest published log file in bytes; a larger raw file is published as its redacted head and tail around a marker,
#: so no download of a log ever carries more. Equal to the host helper's ``LOG_CAP``, which therefore never cuts again.
LOG_CAP_BYTES = 10 * 1024 * 1024
#: Bytes of the cap kept free for the cut marker when a log is cut to head and tail.
CUT_RESERVE_BYTES = 256
#: Markers tried, in order, when a key-named marker would itself contain a secret value; if none fits, the secret is
#: removed without a marker.
FALLBACK_MARKERS = (b"[REDACTED]", b"[X]")
#: Signals turned into :class:`RunnerTerminated` while the runner works; a name the OS lacks is skipped.
TERMINATION_SIGNALS = ("SIGTERM", "SIGHUP")
#: Smallest ``redact_min_len`` a spec may ask for; shorter values would shred ordinary output text.
MIN_REDACT_LEN = 8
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
        "env_file",
        "logs_dir",
        "result_path",
        "redact_min_len",
        "heartbeat_s",
    }
)
#: Keys a spec may carry beside the required ones.
_OPTIONAL_SPEC_KEYS = frozenset({"approved_s"})
#: Job ids are used by the host in file and directory names, so they stay short and filename-safe.
_JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
#: Env-file keys are plain identifiers; anything else in front of ``=`` makes the line malformed.
_ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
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


#: Kinds whose spec must ask for exactly one run.
_SINGLE_RUN_KINDS = frozenset({Kind.GUARD, Kind.SETUP})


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


class EnvFileError(RunnerError):
    """The env file is not UTF-8 text or holds a malformed line; messages name line numbers, never content."""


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
        env_file: ``KEY=VALUE`` file loaded into the child environment, or ``None``.
        logs_dir: Directory receiving ``run<k>.out`` and ``run<k>.err``.
        result_path: Where the result record is written.
        redact_min_len: Shortest env value, in characters, that is redacted from the output files.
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
    env_file: Path | None
    logs_dir: Path
    result_path: Path
    redact_min_len: int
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
    env_file = None if raw["env_file"] is None else _path_field(raw, "env_file")
    return JobSpec(
        job_id=job_id,
        kind=kind,
        snapshot=_text_field(raw, "snapshot"),
        runtime=_text_field(raw, "runtime"),
        command=_text_field(raw, "command"),
        repeats=repeats,
        timeout_s=_seconds_field(raw, "timeout_s"),
        workdir=_path_field(raw, "workdir"),
        env_file=env_file,
        logs_dir=_path_field(raw, "logs_dir"),
        result_path=_path_field(raw, "result_path"),
        redact_min_len=_int_field(raw, "redact_min_len", MIN_REDACT_LEN),
        heartbeat_s=_seconds_field(raw, "heartbeat_s"),
        approved_s=_seconds_field(raw, "approved_s") if "approved_s" in raw else None,
    )


def _unquote(value: str) -> str:
    """Strip one pair of matching single or double quotes around a value; nothing inside is interpreted."""
    if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
        return value[1:-1]
    return value


def parse_env_text(text: str) -> dict[str, str]:
    """Parse env-file text into a mapping of keys to values, without any shell evaluation.

    Rules, applied to each line split on ``\\n`` and stripped of surrounding whitespace (``str.strip``):

    - an empty line or one starting with ``#`` is skipped;
    - otherwise the line is ``KEY=VALUE``: ``KEY`` is everything before the first ``=`` and must match
      ``[A-Za-z_][A-Za-z0-9_]*`` exactly (no spaces around ``=``), ``VALUE`` is everything after it;
    - one pair of matching single or double quotes around ``VALUE`` is removed; there are no escapes, no variable
      expansion and no inline comments, so ``#`` inside a value is kept;
    - an empty value is allowed; a NUL character, a duplicate key or a line without ``=`` is refused.

    Args:
        text: Decoded env-file content.

    Returns:
        Keys and values in file order.

    Raises:
        EnvFileError: On a malformed line. The message names the line number only, never its content, because runner
            output is logged on the host.

    Examples:
        >>> parse_env_text('# comment\\n\\nTOKEN="a b#c"\\nEMPTY=\\n')
        {'TOKEN': 'a b#c', 'EMPTY': ''}
    """
    env: dict[str, str] = {}
    for number, raw_line in enumerate(text.split("\n"), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            raise EnvFileError(f"env file line {number}: expected KEY=VALUE")
        if not _ENV_KEY_RE.fullmatch(key):
            raise EnvFileError(f"env file line {number}: key must be letters, digits and '_' with no spaces")
        if key in env:
            raise EnvFileError(f"env file line {number}: duplicate key")
        value = _unquote(value)
        if "\x00" in value:
            raise EnvFileError(f"env file line {number}: value holds a NUL character")
        env[key] = value
    return env


def read_env_file(path: Path) -> dict[str, str]:
    """Restrict an env file to its owner, then parse it as UTF-8 ``KEY=VALUE`` lines.

    Args:
        path: Env file uploaded by the host helper.

    Returns:
        Parsed keys and values (see :func:`parse_env_text`).

    Raises:
        EnvFileError: When the file is not UTF-8 text or holds a malformed line.
        OSError: When the file cannot be read or its mode cannot be set.

    Examples:
        No doctest — reads and changes a file; covered by pytest with ``tmp_path``.
    """
    if os.name != "nt":
        os.chmod(path, 0o600)
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise EnvFileError(f"env file is not UTF-8 text (first bad byte at offset {exc.start})") from None
    return parse_env_text(text)


def _safe_marker(preferred: bytes, secrets: Sequence[bytes]) -> bytes:
    """Return the first marker, ``preferred`` then each fallback, that contains none of the secrets; else no marker."""
    for marker in (preferred, *FALLBACK_MARKERS):
        if not any(secret in marker for secret in secrets):
            return marker
    return b""


def redaction_pairs(env: Mapping[str, str], min_len: int) -> list[tuple[bytes, bytes]]:
    """Return ``(secret, marker)`` byte pairs for every value long enough to redact, longest secret first.

    Values shorter than ``min_len`` characters, and empty values whatever ``min_len`` is, are never redacted: replacing
    them would shred ordinary output, and replacing an empty byte string would insert a marker between every byte.
    The marker names the key, ``[REDACTED:<KEY>]``, unless that text contains one of the secrets (a key whose name is
    another key's value); then it is ``[REDACTED]``, or a shorter fallback when even that would spell a secret.

    Args:
        env: Parsed env-file values.
        min_len: Shortest value length, in characters, that is redacted.

    Returns:
        Pairs of UTF-8 encoded secret and its marker, longest secret first.

    Examples:
        >>> redaction_pairs({"SHORT": "abc", "EMPTY": "", "TOKEN": "s3cr3t-value"}, 8)
        [(b's3cr3t-value', b'[REDACTED:TOKEN]')]
        >>> redaction_pairs({"NAME_OF_A": "abcdefgh", "B": "NAME_OF_A"}, 8)
        [(b'NAME_OF_A', b'[REDACTED:B]'), (b'abcdefgh', b'[REDACTED]')]
    """
    eligible = [(key, value.encode("utf-8")) for key, value in env.items() if value and len(value) >= min_len]
    eligible.sort(key=lambda item: len(item[1]), reverse=True)
    secrets = [secret for _key, secret in eligible]
    return [(secret, _safe_marker(f"[REDACTED:{key}]".encode("ascii"), secrets)) for key, secret in eligible]


def _secret_spans(data: bytes, secret: bytes, marker: bytes) -> list[tuple[int, int, bytes]]:
    """Return every occurrence of ``secret`` in ``data`` as a ``(start, end, marker)`` span, overlapping ones merged."""
    spans: list[tuple[int, int, bytes]] = []
    start = data.find(secret)
    while start != -1:
        end = start + len(secret)
        if spans and start < spans[-1][1]:
            spans[-1] = (spans[-1][0], end, marker)
        else:
            spans.append((start, end, marker))
        start = data.find(secret, start + 1)
    return spans


def redact_bytes(data: bytes, pairs: Sequence[tuple[bytes, bytes]]) -> bytes:
    """Mask every byte that any secret covers in the original ``data``, one marker per merged run of matches.

    All matches of all secrets are found on the original bytes first, overlapping ones included; overlapping matches
    merge into one span that keeps the marker of its leftmost match (the longest one when several start there). So a
    secret overlapping another, or itself, leaves none of its bytes behind, and a marker inserted for one secret is
    never scanned again.

    Args:
        data: Raw output bytes; never decoded, so binary output survives unchanged apart from the replacements.
        pairs: Pairs from :func:`redaction_pairs`.

    Returns:
        The redacted bytes; the length changes when a marker differs in length from the span it replaces.

    Examples:
        >>> redact_bytes(b"key=s3cr3t-value\\xff", [(b"s3cr3t-value", b"[REDACTED:TOKEN]")])
        b'key=[REDACTED:TOKEN]\\xff'
        >>> redact_bytes(b"abcdefghijklmnop", [(b"abcdefghij", b"[REDACTED:A]"), (b"ijklmnop", b"[REDACTED:B]")])
        b'[REDACTED:A]'
    """
    spans = sorted(
        (span for secret, marker in pairs for span in _secret_spans(data, secret, marker)),
        key=lambda span: (span[0], -span[1]),
    )
    pieces: list[bytes] = []
    cursor = 0  # end of the bytes already masked or copied
    for start, end, marker in spans:
        if pieces and start < cursor:
            cursor = max(cursor, end)
            continue
        pieces.append(data[cursor:start])
        pieces.append(marker)
        cursor = end
    if not pieces:
        return data
    pieces.append(data[cursor:])
    return b"".join(pieces)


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


def _keep_bytes(cap: int) -> int:
    """Return how many bytes of head, and of tail, a log cut to ``cap`` bytes keeps."""
    keep = (cap - CUT_RESERVE_BYTES) // 2
    if keep <= 0:
        raise ValueError(f"log cap {cap} leaves no room for head and tail")
    return keep


def _within_cap(body: bytes, cap: int) -> bytes:
    """Return already redacted bytes whole when they fit ``cap``, else their head and tail around a marker."""
    if len(body) <= cap:
        return body
    keep = _keep_bytes(cap)
    return body[:keep] + _cut_marker(len(body) - 2 * keep) + body[-keep:]


def _all_spans(data: bytes, pairs: Sequence[tuple[bytes, bytes]]) -> list[tuple[int, int, bytes]]:
    """Return every match span of every secret in ``data``."""
    return [span for secret, marker in pairs for span in _secret_spans(data, secret, marker)]


def _head_end(window: bytes, keep: int, pairs: Sequence[tuple[bytes, bytes]]) -> int:
    """Return where a head cut ends: at ``keep``, or later so that no secret starting before ``keep`` is split.

    ``window`` reaches the longest secret's length minus one past ``keep``, so every secret starting before ``keep`` is
    whole in it. The bytes between ``keep`` and the returned end lie inside one such secret, so the redacted head never
    holds a fragment of a secret the cut left out.
    """
    starts_before = [end for start, end, _marker in _all_spans(window, pairs) if start < keep]
    return max([keep, *starts_before])


def _tail_start(window: bytes, start: int, pairs: Sequence[tuple[bytes, bytes]]) -> int:
    """Return where a tail cut starts: at ``start``, or earlier so that no secret ending after ``start`` is split."""
    ends_after = [begin for begin, end, _marker in _all_spans(window, pairs) if end > start]
    return min([start, *ends_after])


def _cut_raw(source: BinaryIO, size: int, pairs: Sequence[tuple[bytes, bytes]], cap: int) -> bytes:
    """Return a raw file over the cap as its redacted head and tail around a marker, within ``cap`` bytes.

    Only the head and tail windows are read, each widened by the longest secret's length minus one, and the cut points
    move outward to whole secrets, so redaction sees every secret a kept byte belongs to. When the two windows meet (a
    secret longer than the reserved room), the whole file is redacted first and then cut.
    """
    keep = _keep_bytes(cap)
    reach = max((len(secret) for secret, _marker in pairs), default=1) - 1
    source.seek(0)
    head_window = source.read(keep + reach)
    head_end = _head_end(head_window, keep, pairs)
    window_start = max(0, size - keep - reach)
    source.seek(window_start)
    tail_window = source.read(size - window_start)
    tail_from = _tail_start(tail_window, size - keep - window_start, pairs)
    if window_start + tail_from <= head_end:
        source.seek(0)
        return _within_cap(redact_bytes(source.read(size), pairs), cap)
    head = redact_bytes(head_window[:head_end], pairs)[:keep]
    tail = redact_bytes(tail_window[tail_from:], pairs)[-keep:]
    return head + _cut_marker(window_start + tail_from - head_end) + tail


def publish_log(raw: Path, published: Path, pairs: Sequence[tuple[bytes, bytes]], cap: int = LOG_CAP_BYTES) -> None:
    """Publish a redacted copy of a raw output file, cut to at most ``cap`` bytes, as a new file; remove the raw file.

    A raw file within the cap is redacted whole. A larger one is published as its redacted head and tail around a
    marker line, read from two windows only, so neither the runner's memory nor the host's download ever handles more
    than about the cap, and the metric a program prints near its end survives. Redaction always happens before the
    cut is final, so a cut never leaves a fragment of a secret behind.

    The published file is a new inode written through a temporary file and ``os.replace``, so a child that outlived
    its run and still holds the raw file can never change what the host downloads. Removing the raw file is best
    effort: on Windows a child still holding it blocks the removal (the VM is Linux, where removal always works), and
    nothing downloads from the raw directory.

    Args:
        raw: Raw ``run<k>.out`` or ``run<k>.err`` file a run wrote into.
        published: File the host downloads.
        pairs: Pairs from :func:`redaction_pairs`; an empty sequence publishes the bytes unchanged.
        cap: Largest published size in bytes (more than ``CUT_RESERVE_BYTES``).

    Raises:
        OSError: When the raw file is missing or unreadable, or the published file cannot be written.

    Examples:
        No doctest — reads and writes files; covered by pytest with ``tmp_path``.
    """
    with raw.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        body = (
            _within_cap(redact_bytes(source.read(size), pairs), cap)
            if size <= cap
            else _cut_raw(source, size, pairs, cap)
        )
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


def _wait_with_heartbeat(proc: subprocess.Popen[bytes], *, index: int, timeout_s: float, heartbeat_s: float) -> bool:
    """Wait for a run's shell to exit, printing a heartbeat line every ``heartbeat_s``; return True on timeout."""
    start = time.monotonic()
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
                    env=dict(child_env),
                    stdin=subprocess.DEVNULL,
                    stdout=out_file,
                    stderr=err_file,
                    # The runner launches from its single thread. The child needs its normal signal mask.
                    preexec_fn=restore_child_mask,
                    **_group_popen_kwargs(windows),
                )
            timed_out = _wait_with_heartbeat(proc, index=index, timeout_s=spec.timeout_s, heartbeat_s=spec.heartbeat_s)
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


def _publish_logs(spec: JobSpec, pairs: Sequence[tuple[bytes, bytes]]) -> None:
    """Publish every run's raw stdout and stderr as redacted ``run<k>`` files in ``logs_dir``.

    Raises:
        OSError: When a run's raw file is missing or a published file cannot be written; no result may follow then.
    """
    for index in range(1, spec.repeats + 1):
        for raw, published in zip(spec.raw_log_paths(index), spec.log_paths(index)):
            publish_log(raw, published, pairs)


def run_job(
    spec: JobSpec, *, windows: bool | None = None, budget_s: float | None = None, min_run_s: float = 0.0
) -> None:
    """Run every repeat of a locked job, publish its redacted output and write its result atomically.

    The caller holds the job lock. A result left by an earlier runner at ``result_path`` is removed first, so any
    failure from here on leaves no result file at all. The result is written only after every run's two published log
    files exist. The raw directory is removed on every exit: nothing downloads from it, and without a result the host
    downloads no log, so no unredacted output stays behind (on Windows a child still holding a raw file keeps it).

    Args:
        spec: Validated spec.
        windows: Platform override for tests; defaults to the running OS.
        budget_s: Seconds all runs together may take from now, shared evenly over the repeats left when it is short; a
            run past its share is killed and marked ``timed_out``, and none starts once nothing is left.
        min_run_s: Fewest seconds of budget worth starting a run with; a shorter per-run limit lowers it.

    Raises:
        RunnerError: When the workdir is missing or the env file is malformed.
        OSError: When a file or process operation fails, or a run's output files are missing at publication.

    Examples:
        No doctest — runs processes; covered by pytest.
    """
    deadline = None if budget_s is None else time.monotonic() + budget_s
    is_windows = os.name == "nt" if windows is None else windows
    if not spec.workdir.is_dir():
        raise RunnerError(f"workdir {spec.workdir} is not a directory")
    env_values = read_env_file(spec.env_file) if spec.env_file is not None else {}
    pairs = redaction_pairs(env_values, spec.redact_min_len)
    child_env = {**os.environ, **env_values}
    spec.result_path.unlink(missing_ok=True)
    spec.logs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _say(f"START job_id={spec.job_id} kind={spec.kind.value} repeats={spec.repeats}")
    try:
        runs = _run_all(spec, child_env, windows=is_windows, deadline=deadline, min_run_s=min_run_s)
        _publish_logs(spec, pairs)
    finally:
        shutil.rmtree(spec.raw_dir, ignore_errors=True)
    write_result_atomic(spec.result_path, build_result(spec, runs, collect_fingerprint()))
    _say(f"RESULT={spec.result_path.as_posix()}")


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
        0 when the result file was written, 1 on an invalid spec or env file, a termination signal or a runner failure,
        3 when another runner holds the lock (argparse exits 2 on a usage error).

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
    args = parser.parse_args(argv)
    try:
        with termination_as_exception():
            spec = load_spec(args.spec, Mode(args.mode))
            with JobLock(spec.lock_path):
                run_job(spec, budget_s=_budget_left(args.spec, args.budget_s), min_run_s=args.min_run_s)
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
