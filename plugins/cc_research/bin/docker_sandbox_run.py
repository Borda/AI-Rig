#!/usr/bin/env python3
"""Run a command inside a sandboxed ``python:3.11-slim`` Docker container.

Two modes:
    ``--mode explore`` — read-only project mount; runs an exploratory script by path.
    ``--mode verify``  — read-only project mount + read-write ``.experiments`` mount; runs a
        metric command. The command is rejected if it contains shell metacharacters or
        destructive binaries (``rm``, ``dd``, ``truncate`` …) that could wipe the
        read-write ``.experiments`` mount — run non-trivial logic via a script entry point.

Limitation: that destructive-binary rejection is a defense-in-depth speed bump against
*accidental* wipes, not a security boundary — a deliberate payload routed through a sanctioned
interpreter (``python -c "...rmtree(...)"``) passes it; containment is the Docker isolation flags.

Network defaults to ``none``; override via ``SANDBOX_NETWORK`` environment variable.
Each ``docker run`` is capped at ``SANDBOX_TIMEOUT_SEC`` seconds (default 600, maximum 86400) as a host-side
backstop; on expiry the container is killed via its ``--cidfile`` id and ``124`` is returned.
Every container also carries in-container resource quotas — ``--cpus`` (``SANDBOX_CPUS``,
default 2), ``--memory`` (``SANDBOX_MEMORY``, default ``2g``) and ``--pids-limit``
(``SANDBOX_PIDS_LIMIT``, default 512) — so a runaway metric command is throttled where it runs
instead of only being reaped at the wall-clock deadline. A malformed, infinite or non-positive
override falls back to its default; the quotas can be loosened or tightened, never disabled.

Usage:
    docker_sandbox_run.py --mode explore <script-path>
    docker_sandbox_run.py --mode verify  <metric-cmd>
    docker_sandbox_run.py --mode verify  --state-json <state.json> --kind guard|metric

The ``--state-json`` form reads ``config.guard_cmd`` / ``config.metric_cmd`` from a run's ``state.json``
itself, so the caller never expands the command into its own shell line. The command then passes the
same verify-mode filters and builds the same docker argv as the positional form; it is never combined
with a positional command.

Exit codes:
    Forwarded from ``docker run``; ``2`` = bad CLI args or unusable state command; ``124`` = timeout;
    ``127`` = no docker.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

#: Sibling import: bin/ is not a package, and ``python -I`` drops the script directory from the module search path.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

import run_config_command  # noqa: E402
from _path_executable import program_command, run_bounded  # noqa: E402

#: Docker image every sandbox container runs.
IMAGE = "python:3.11-slim"
#: Size of the in-memory /tmp mounted inside the sandbox container, as a docker size string.
TMPFS_SIZE = "256m"
TMPFS_MOUNT = f"/tmp:rw,size={TMPFS_SIZE}"  # noqa: S108 - mount point inside the container, not a host temp file
#: Docker network mode used when SANDBOX_NETWORK is unset; none gives the container no network access.
DEFAULT_NETWORK = "none"
# Wall-clock cap for one ``docker run``; override via ``SANDBOX_TIMEOUT_SEC``.  The resource
# quotas below throttle a runaway container but never end it, so this deadline stays the only
# thing that stops a merely *slow* command.  Callers with their own shorter cap hit theirs first.
#: Default wall-clock limit in seconds for one docker run, overridable with SANDBOX_TIMEOUT_SEC.
DEFAULT_TIMEOUT_SEC = 600
MAX_TIMEOUT_SEC = 86400
# Cap for the post-timeout ``docker kill`` itself — a wedged daemon must not re-hang the exit path.
#: Seconds allowed for the docker kill issued after a timeout, so a stuck daemon cannot hang the exit path.
_KILL_TIMEOUT_SEC = 15
# Per-container resource quotas, sized for the workload these sandboxes actually run — a pytest
# metric command or a short exploratory script — on a developer laptop: high enough that a
# legitimate run never notices them, low enough that a runaway one leaves the host usable.
# 2 cores: fits pytest with a couple of workers while leaving cores for the host on a 4-core
# machine; a spin loop then pins 2 cores instead of every core.  A host with fewer cores to
# spare lowers it via ``SANDBOX_CPUS`` — fractional values are allowed (``0.5``).
#: Default CPU allowance passed to docker --cpus, overridable with SANDBOX_CPUS; fractions are allowed.
DEFAULT_CPUS = 2.0
# 2 GiB: covers the interpreter plus the usual scientific imports with headroom.  A leaking run
# is OOM-killed inside the container instead of pushing the host into swap.
#: Default memory limit passed to docker --memory, as a docker size string; also the fallback for an invalid override.
DEFAULT_MEMORY = "2g"
# 512 processes: far above what pytest and its subprocesses need, low enough that a fork bomb
# exhausts the container's own allowance rather than the host pid table.
#: Default process-count limit passed to docker --pids-limit, which contains a fork bomb inside the container.
DEFAULT_PIDS_LIMIT = 512
# Accepted ``SANDBOX_MEMORY`` shape: positive number, optional docker size suffix (``512m``,
# ``2g``, ``1.5g``, or a bare byte count).  Anything else falls back to the default.
#: Shape accepted for a SANDBOX_MEMORY override: a positive number with an optional b, k, m or g suffix.
_MEMORY_PATTERN = re.compile(r"^\d+(?:\.\d+)?[bkmg]?$", re.IGNORECASE)
#: Docker size suffix letters, stripped from a memory string to read its numeric part.
_MEMORY_SUFFIXES = "bkmgBKMG"
# Docker network modes that preserve sandbox isolation.  ``host`` is excluded by
# policy: it removes network namespace isolation and would allow exfiltration
# from inside the verify-mode container.
#: Network modes a SANDBOX_NETWORK override may select; host is excluded because it breaks network isolation.
_ALLOWED_NETWORK_MODES: frozenset[str] = frozenset({"none", "bridge", "internal"})
# Shell metacharacters forbidden in verify-mode command strings.  These reach
# ``sh -c`` inside the container; ``SANDBOX_NETWORK=host`` would otherwise allow
# network exfiltration via embedded ``$(...)``, backticks, redirection, etc.
#: Shell metacharacters rejected in a verify-mode command, which blocks chaining, substitution and redirection.
_VERIFY_FORBIDDEN_CHARS = frozenset(";&|$`<>\n\r\\")
# Destructive binaries forbidden as bare command tokens in verify mode.  The
# ``.experiments`` host dir is the one read-write mount; the metachar filter
# above blocks command *chaining* but not a single space-separated destructive
# invocation (e.g. ``rm -rf /workspace/.experiments/state``), which would silently
# wipe prior-iteration state that retro/significance analysis depends on.
# Defense-in-depth: reject these as whole-word tokens.  Legitimate metric commands
# (``pytest``, ``python``, ``echo`` …) are unaffected.
# Limitation: a speed bump against *accidental* destruction, not a security boundary — it
# cannot stop deliberate destruction expressed as a ``python -c`` interpreter payload.
# Such a payload token-splits to nothing here. Containment is the Docker
# isolation flags in the argv builders below, not this blocklist.
#: Destructive command names rejected as whole-word tokens in a verify-mode command, a guard against accidents.
_VERIFY_FORBIDDEN_TOKENS: frozenset[str] = frozenset(
    {"rm", "rmdir", "unlink", "shred", "truncate", "dd", "mv", "mkfs", "find", "chmod", "chown"}
)


@dataclass(frozen=True, slots=True)
class SandboxLimits:
    """Resource quotas applied to a single sandbox container.

    Each field renders to the ``docker run`` flag of the same purpose. Defaults are the
    module-level ``DEFAULT_*`` constants; :func:`_resolve_limits` builds an instance from the
    ``SANDBOX_*`` environment overrides.

    Attributes:
        cpus: CPU allowance for ``--cpus``; fractional cores allowed.
        memory: Memory allowance for ``--memory`` as a docker size string.
        pids: Process-count allowance for ``--pids-limit``.

    Examples:
        >>> SandboxLimits().as_flags()
        ['--cpus', '2', '--memory', '2g', '--pids-limit', '512']
        >>> SandboxLimits(cpus=1.5, memory="512m", pids=64).as_flags()
        ['--cpus', '1.5', '--memory', '512m', '--pids-limit', '64']
    """

    cpus: float = DEFAULT_CPUS
    memory: str = DEFAULT_MEMORY
    pids: int = DEFAULT_PIDS_LIMIT

    def as_flags(self) -> list[str]:
        """Render the quotas as ``docker run`` flags.

        Returns:
            Flag/value pairs in a stable order, ready to splice into a docker argv.

        Examples:
            >>> SandboxLimits(cpus=4, memory="8g", pids=1024).as_flags()[:2]
            ['--cpus', '4']
        """
        return ["--cpus", f"{self.cpus:g}", "--memory", self.memory, "--pids-limit", str(self.pids)]


#: Quotas used when a caller supplies none — immutable, so it is safe as a parameter default.
DEFAULT_LIMITS = SandboxLimits()


def find_destructive_tokens(arg: str) -> list[str]:
    """Return sorted destructive command tokens found in a verify-mode command string.

    Joins shell-quoted token fragments, then splits on word boundaries and matches whole tokens against
    :data:`_VERIFY_FORBIDDEN_TOKENS`. Substrings never match (``pytest_rm`` is safe;
    ``rm`` is not).

    Args:
        arg: The verify-mode command string destined for ``sh -c``.

    Returns:
        Sorted list of forbidden tokens present in ``arg`` (empty when none).

    Examples:
        >>> find_destructive_tokens("pytest -q metric.py")
        []
        >>> find_destructive_tokens("rm -rf /workspace/.experiments/state")
        ['rm']
        >>> find_destructive_tokens("truncate -s 0 log && dd of=x")
        ['dd', 'truncate']
        >>> find_destructive_tokens("python -c 'import armor'")
        []
    """
    tokens = set(re.split(r"[^A-Za-z0-9_]+", " ".join(shlex.split(arg))))
    return sorted(tokens & _VERIFY_FORBIDDEN_TOKENS)


def _verify_rejection_reason(arg: str) -> str | None:
    """Return why a verify-mode command must be rejected, or ``None`` when it may run.

    Metacharacters are checked before destructive binaries and the first failure wins, so a
    command failing both is reported by its more fundamental problem (metacharacter check before token check).

    Args:
        arg: The verify-mode command string destined for ``sh -c``.

    Returns:
        Rejection message (without the program-name prefix), or ``None`` when both filters pass.

    Examples:
        >>> _verify_rejection_reason("pytest -q metric.py") is None
        True
        >>> "metacharacters" in _verify_rejection_reason("echo a; echo b")
        True
        >>> "destructive binaries" in _verify_rejection_reason("rm -rf /workspace")
        True
    """
    unsafe = sorted({ch for ch in arg if ch in _VERIFY_FORBIDDEN_CHARS})
    if unsafe:
        return (
            f"verify-mode command contains shell metacharacters {unsafe!r}; "
            "use a script entry point instead of inline shell composition"
        )
    try:
        destructive = find_destructive_tokens(arg)
    except ValueError:
        return "verify-mode command has malformed shell quoting; use a script entry point"
    if destructive:
        return (
            f"verify-mode command uses destructive binaries {destructive!r} "
            "that could wipe the read-write .experiments mount; run the metric via a script entry point"
        )
    return None


def bind_mount(source: str | Path, target: str, *, readonly: bool) -> str:
    """Render one ``--mount`` bind value that survives colons and commas in the host path.

    Docker parses ``--mount`` as one CSV record, so a comma inside the path would split the
    ``source`` field; CSV quoting keeps it intact. Colons need no escaping in this form, which
    is why it replaces the ``-v src:dst`` syntax.

    Args:
        source: Host path; resolved to an absolute path.
        target: Mount point inside the container.
        readonly: Whether to append the ``readonly`` option.

    Returns:
        The value to pass after ``--mount``.

    Examples:
        >>> value = bind_mount("/a:b", "/workspace", readonly=True)
        >>> value == f"type=bind,source={Path('/a:b').resolve()},target=/workspace,readonly"
        True
        >>> bind_mount("/a,b", "/w", readonly=False).startswith('type=bind,"source=')
        True
    """
    fields = ["type=bind", f"source={Path(source).resolve()}", f"target={target}"]
    if readonly:
        fields.append("readonly")
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="").writerow(fields)
    return buffer.getvalue()


def _container_argv(
    program: list[str],
    network: str,
    workdir: str,
    cidfile: str | None,
    limits: SandboxLimits,
    extra_mounts: tuple[str, ...] = (),
) -> list[str]:
    """Render the ``docker run`` argv both modes share, so an isolation flag can never be set in only one of them.

    Args:
        program: Command run inside the container.
        network: Docker network mode.
        workdir: Host directory mounted read-only at ``/workspace``.
        cidfile: Path docker writes the container id to, or ``None`` to omit the flag.
        limits: Resource quotas for the container.
        extra_mounts: Further ``--mount`` flags with their values; verify mode adds its writable directory here.

    Returns:
        Arguments for the Docker client, starting with ``run``.

    Examples:
        >>> argv = _container_argv(["true"], "none", "/proj", None, DEFAULT_LIMITS)
        >>> [flag in argv for flag in ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only")]
        [True, True, True]
        >>> argv[-2:]
        ['python:3.11-slim', 'true']
    """
    return [
        "run",
        "--rm",
        *(("--cidfile", cidfile) if cidfile else ()),
        "--network",
        network,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        *limits.as_flags(),
        *(("--user", f"{os.getuid()}:{os.getgid()}") if hasattr(os, "getuid") else ()),
        "--mount",
        bind_mount(workdir, "/workspace", readonly=True),
        *extra_mounts,
        "--tmpfs",
        TMPFS_MOUNT,
        "-w",
        "/workspace",
        IMAGE,
        *program,
    ]


def build_explore_command(
    arg: str,
    network: str,
    workdir: str,
    cidfile: str | None = None,
    limits: SandboxLimits = DEFAULT_LIMITS,
) -> list[str]:
    """Build the ``docker run`` argv for explore mode.

    The script path may be given with a leading ``./``; it's stripped before being
    appended to the container's ``/workspace/`` prefix to match the bash version.

    Args:
        arg: Workspace-relative path to the exploratory script.
        network: Docker network mode (e.g. ``"none"``).
        workdir: Host directory mounted at ``/workspace`` (read-only).
        cidfile: Path docker writes the container id to. Omitted from the argv when ``None``;
            :func:`main` always supplies one so the timeout path has a kill handle.
        limits: Resource quotas for the container; defaults to :data:`DEFAULT_LIMITS`. An
            exploratory script is as capable of wedging the host as a metric command, so
            explore mode carries the same quotas as verify mode.

    Returns:
        Arguments for the Docker client, starting with ``run``.

    Raises:
        ValueError: if the script path contains ``..`` components (path traversal)
            or resolves to an absolute path.

    Examples:
        >>> build_explore_command("scripts/explore.py", "none", "/proj")[:2]
        ['run', '--rm']
        >>> build_explore_command("./scripts/x.py", "none", "/proj")[-1]
        '/workspace/scripts/x.py'
        >>> "--network" in build_explore_command("a.py", "none", "/proj")
        True
        >>> build_explore_command("a.py", "none", "/proj", cidfile="/c.cid")[2:4]
        ['--cidfile', '/c.cid']
        >>> cmd = build_explore_command("a.py", "none", "/proj")
        >>> cmd[cmd.index("--cpus") : cmd.index("--cpus") + 2]
        ['--cpus', '2']
        >>> cmd[cmd.index("--memory") : cmd.index("--memory") + 2]
        ['--memory', '2g']
        >>> cmd[cmd.index("--pids-limit") : cmd.index("--pids-limit") + 2]
        ['--pids-limit', '512']
        >>> build_explore_command("../etc/passwd", "none", "/proj")
        Traceback (most recent call last):
            ...
        ValueError: Path traversal not allowed in script path: '../etc/passwd'
        >>> build_explore_command("./scripts/../../etc/passwd", "none", "/proj")
        Traceback (most recent call last):
            ...
        ValueError: Path traversal not allowed in script path: './scripts/../../etc/passwd'
        >>> build_explore_command("/etc/passwd", "none", "/proj")
        Traceback (most recent call last):
            ...
        ValueError: Absolute script path not allowed: '/etc/passwd'
    """
    script_raw = arg[2:] if arg.startswith("./") else arg
    script_path = Path(script_raw)
    # On Windows Path("/etc/passwd").is_absolute() is False (no drive); check posix form too.
    if script_path.is_absolute() or script_path.as_posix().startswith("/"):
        raise ValueError(f"Absolute script path not allowed: {arg!r}")
    if any(part == ".." for part in script_path.parts):
        raise ValueError(f"Path traversal not allowed in script path: {arg!r}")
    return _container_argv(["python", f"/workspace/{script_raw}"], network, workdir, cidfile, limits)


def _experiments_path(workdir: str) -> Path:
    """Resolve the writable directory, refusing dangling links and non-directory entries."""
    experiments = Path(workdir) / ".experiments"
    if (experiments.exists() or experiments.is_symlink()) and not experiments.is_dir():
        raise ValueError(f".experiments must be a directory: {experiments}")
    return experiments.resolve()


def build_verify_command(
    arg: str,
    network: str,
    workdir: str,
    cidfile: str | None = None,
    limits: SandboxLimits = DEFAULT_LIMITS,
) -> list[str]:
    """Build the ``docker run`` argv for verify mode.

    The ``.experiments`` subdir of ``workdir`` is mounted read-write so metric runs may
    log into it. The supplied metric command is passed to ``sh -c`` inside the container.

    Args:
        arg: Shell string executed inside the container as ``sh -c <arg>``.
        network: Docker network mode (e.g. ``"none"``).
        workdir: Host directory mounted at ``/workspace`` (read-only); its
            ``.experiments`` subdir is mounted read-write.
        cidfile: Path docker writes the container id to. Omitted from the argv when ``None``;
            :func:`main` always supplies one so the timeout path has a kill handle.
        limits: Resource quotas for the container; defaults to :data:`DEFAULT_LIMITS`.

    Returns:
        Arguments for the Docker client, starting with ``run``.

    Examples:
        >>> cmd = build_verify_command("pytest -q", "bridge", "/proj")
        >>> cmd[-3:]
        ['sh', '-c', 'pytest -q']
        >>> any(c.endswith("target=/workspace/.experiments") for c in cmd)
        True
        >>> build_verify_command("pytest -q", "none", "/proj", cidfile="/c.cid")[2:4]
        ['--cidfile', '/c.cid']
        >>> cmd[cmd.index("--cpus") : cmd.index("--cpus") + 2]
        ['--cpus', '2']
        >>> cmd[cmd.index("--memory") : cmd.index("--memory") + 2]
        ['--memory', '2g']
        >>> cmd[cmd.index("--pids-limit") : cmd.index("--pids-limit") + 2]
        ['--pids-limit', '512']
        >>> tight = build_verify_command("pytest -q", "none", "/proj", limits=SandboxLimits(cpus=1))
        >>> tight[tight.index("--cpus") : tight.index("--cpus") + 2]
        ['--cpus', '1']
    """
    # arg in verify mode is treated as shell string — Docker container is primary isolation boundary
    writable = bind_mount(_experiments_path(workdir), "/workspace/.experiments", readonly=False)
    return _container_argv(["sh", "-c", arg], network, workdir, cidfile, limits, extra_mounts=("--mount", writable))


#: Flags that take a value, in both ``--flag VALUE`` and ``--flag=VALUE`` spelling.
_VALUE_FLAGS = frozenset({"--mode", "--state-json", "--kind"})
#: Outside verify mode only ``--mode`` takes a value: the state flags belong to verify mode, so an explore script whose
#: name merely looks like ``--kind=…`` stays the positional it was before those flags existed.
_MODE_FLAG = frozenset({"--mode"})
#: ``--kind`` values and the ``state.json`` ``config`` key each one reads its command from.
_STATE_KINDS: dict[str, str] = {"guard": "guard_cmd", "metric": "metric_cmd"}


@dataclass(frozen=True, slots=True)
class _Invocation:
    """Parsed command line of one wrapper call.

    Attributes:
        mode: Value of ``--mode``; empty when absent.
        arg: Last positional token (script path or verify command), or ``None`` when no positional was given. An
            empty token is still a positional, so it stays distinguishable from an absent one.
        state_json: Value of ``--state-json``, or ``None`` when the flag is absent.
        kind: Value of ``--kind``, or ``None`` when the flag is absent.
    """

    mode: str = ""
    arg: str | None = None
    state_json: str | None = None
    kind: str | None = None


def _parse_args(argv: list[str]) -> _Invocation:
    """Parse the flags and the single positional argument; mirrors the bash interface.

    Bash accepts ``--mode X`` and ``--mode=X``; the final non-flag token becomes ``ARG``. The
    ``--state-json`` and ``--kind`` flags take a value in the same two spellings, so their values
    are never mistaken for the positional argument.
    Unrecognised flags are not supported — we mirror bash's catch-all positional capture.

    Args:
        argv: Raw argv tokens (without program name).

    Returns:
        The parsed invocation; an empty string for an absent mode, ``None`` for an absent
        positional, ``--state-json`` or ``--kind``.

    Examples:
        >>> _parse_args(["--mode", "verify", "pytest -q"])
        _Invocation(mode='verify', arg='pytest -q', state_json=None, kind=None)
        >>> _parse_args(["--mode=verify", "--state-json", "s.json", "--kind=guard"])
        _Invocation(mode='verify', arg=None, state_json='s.json', kind='guard')
        >>> _parse_args(["--mode", "explore", "--kind=probe.py"])
        _Invocation(mode='explore', arg='--kind=probe.py', state_json=None, kind=None)
    """
    # Consume option values before deciding the mode. Only unambiguous explore calls use the
    # legacy positional grammar, where a script name may look like a state option.
    invocation = _scan_tokens(argv, _VALUE_FLAGS)
    if invocation.mode == "explore":
        mode_only = _scan_tokens(argv, _MODE_FLAG)
        if mode_only.mode == invocation.mode:
            return mode_only
    return invocation


def _scan_tokens(argv: list[str], value_flags: frozenset[str]) -> _Invocation:
    """Read ``argv`` with ``value_flags`` as the only flags taking a value; every other token is the positional."""
    values: dict[str, str] = {}
    arg: str | None = None
    i = 0
    while i < len(argv):
        flag, equals, inline = argv[i].partition("=")
        if flag in value_flags:
            if equals:
                values[flag] = inline
                i += 1
            else:
                values[flag] = argv[i + 1] if i + 1 < len(argv) else ""
                i += 2
            continue
        # Bash assigns ARG=$1 for every non-flag token, so the *last* one wins.
        arg = argv[i]
        i += 1
    return _Invocation(
        mode=values.get("--mode", ""), arg=arg, state_json=values.get("--state-json"), kind=values.get("--kind")
    )


def _command_arg(invocation: _Invocation, workdir: str) -> str:
    """Return the command or script to run: the positional, or the command stored in ``state.json``.

    Without ``--state-json`` and ``--kind`` this is the positional argument unchanged. With them, the
    command is ``config.<kind>_cmd`` read through :func:`run_config_command.read_config`, with trailing
    newlines removed as shell command substitution does.

    Args:
        invocation: Parsed command line.
        workdir: Host directory a relative ``--state-json`` path resolves against.

    Returns:
        The positional argument (empty when absent), or the non-blank command read from the state file.

    Raises:
        ValueError: Flags misused (one without the other, outside verify mode, beside any positional
            token, unknown kind) or the state file has no usable command, including one no process can
            receive as an argument (a NUL character, or text the host cannot encode).

    Examples:
        >>> _command_arg(_Invocation(mode="verify", arg="pytest -q"), "/proj")
        'pytest -q'
        >>> _command_arg(_Invocation(mode="verify", state_json="s.json"), "/proj")
        Traceback (most recent call last):
        ValueError: state command options invalid: --state-json and --kind must be given together
    """
    if invocation.state_json is None and invocation.kind is None:
        return invocation.arg or ""
    if invocation.state_json is None or invocation.kind is None:
        raise ValueError("state command options invalid: --state-json and --kind must be given together")
    if invocation.mode != "verify" or invocation.arg is not None:
        raise ValueError(
            "state command options invalid: --state-json is valid only with --mode verify and no positional command"
        )
    if invocation.kind not in _STATE_KINDS:
        raise ValueError(f"state command options invalid: --kind must be one of {sorted(_STATE_KINDS)}")
    key = _STATE_KINDS[invocation.kind]
    try:
        config = run_config_command.read_config(Path(workdir) / invocation.state_json)
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"state command unreadable: {exc}") from exc
    command = config.get(key)
    if not isinstance(command, str) or not command.rstrip("\n").strip():
        raise ValueError(f"state command missing: config.{key} must be a non-empty string in {invocation.state_json}")
    command = command.rstrip("\n")
    # JSON can spell characters no process argument carries; without this check subprocess raises past the exit-2 route.
    if "\0" in command:
        raise ValueError(f"state command invalid: config.{key} contains a NUL character")
    try:
        # Strict encoding keeps escaped surrogates from turning into different argv bytes via surrogateescape.
        command.encode(sys.getfilesystemencoding(), errors="strict")
    except UnicodeEncodeError as exc:
        raise ValueError(f"state command invalid: config.{key} cannot be encoded for a process: {exc.reason}") from exc
    return command


def _resolve_positive_float(raw: str | float, default: float) -> float:
    """Coerce an environment override into a finite positive float, falling back to ``default``.

    Shared contract for every numeric ``SANDBOX_*`` override: a malformed, infinite or non-positive
    value falls back rather than raising, because each of these is a containment backstop that must
    never end up disabled by a typo in the environment.

    Args:
        raw: Raw env value, or the default itself when the variable is unset.
        default: Value returned when ``raw`` is unparsable, not finite or ``<= 0``.

    Returns:
        The parsed value when finite and positive, otherwise ``default``; always ``> 0``.

    Examples:
        >>> _resolve_positive_float("30", 600)
        30.0
        >>> _resolve_positive_float("not-a-number", 600)
        600.0
        >>> _resolve_positive_float("-5", 600)
        600.0
        >>> _resolve_positive_float("inf", 600)
        600.0
    """
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return float(default)
    return value if math.isfinite(value) and value > 0 else float(default)


def _resolve_timeout(raw: str | int) -> float:
    """Coerce a ``SANDBOX_TIMEOUT_SEC`` value into a positive number of seconds.

    A malformed, non-finite, non-positive or greater-than-one-day override falls back to
    :data:`DEFAULT_TIMEOUT_SEC` rather than
    raising: this is a backstop against a hung container, so it must never end up disabled.

    Args:
        raw: Raw env value, or :data:`DEFAULT_TIMEOUT_SEC` when the variable is unset.

    Returns:
        Finite timeout in seconds, always ``0 < timeout <= MAX_TIMEOUT_SEC``.

    Examples:
        >>> _resolve_timeout(600)
        600.0
        >>> _resolve_timeout("30")
        30.0
        >>> _resolve_timeout("not-a-number")
        600.0
        >>> _resolve_timeout("0")
        600.0
        >>> _resolve_timeout("-5")
        600.0
    """
    value = _resolve_positive_float(raw, DEFAULT_TIMEOUT_SEC)
    return value if math.isfinite(value) and value <= MAX_TIMEOUT_SEC else float(DEFAULT_TIMEOUT_SEC)


def _resolve_memory(raw: str) -> str:
    """Coerce a ``SANDBOX_MEMORY`` value into a docker size string.

    Same fallback contract as :func:`_resolve_timeout`: a value outside docker's size grammar — a
    bad suffix, a non-numeric value, zero — falls back to :data:`DEFAULT_MEMORY` instead of
    raising, so the memory cap survives a malformed override. Only the shape and positivity are
    checked here; docker still rejects a well-formed value it considers too small at run time.

    Args:
        raw: Raw env value, or :data:`DEFAULT_MEMORY` when the variable is unset.

    Returns:
        A docker size string accepted by ``--memory``; never empty, never zero.

    Examples:
        >>> _resolve_memory("512m")
        '512m'
        >>> _resolve_memory("1.5G")
        '1.5G'
        >>> _resolve_memory("4096")
        '4096'
        >>> _resolve_memory("2 gigs")
        '2g'
        >>> _resolve_memory("0m")
        '2g'
        >>> _resolve_memory("-1g")
        '2g'
    """
    candidate = str(raw).strip()
    if not _MEMORY_PATTERN.match(candidate):
        return DEFAULT_MEMORY
    return candidate if float(candidate.rstrip(_MEMORY_SUFFIXES)) > 0 else DEFAULT_MEMORY


def _resolve_pids_limit(raw: str | int) -> int:
    """Coerce a ``SANDBOX_PIDS_LIMIT`` value into a positive process count.

    Same fallback contract as :func:`_resolve_timeout`. A fractional override truncates toward
    zero, and a value that truncates to ``0`` falls back — docker reads ``0`` as *unlimited*,
    which would silently remove the fork-bomb ceiling this flag exists to impose.

    Args:
        raw: Raw env value, or :data:`DEFAULT_PIDS_LIMIT` when the variable is unset.

    Returns:
        Maximum process count, always ``>= 1``.

    Examples:
        >>> _resolve_pids_limit("64")
        64
        >>> _resolve_pids_limit("bogus")
        512
        >>> _resolve_pids_limit("0")
        512
        >>> _resolve_pids_limit("0.5")
        512
    """
    count = int(_resolve_positive_float(raw, DEFAULT_PIDS_LIMIT))
    return count if count > 0 else DEFAULT_PIDS_LIMIT


def _resolve_limits(env: Mapping[str, str]) -> SandboxLimits:
    """Build the container resource quotas from the ``SANDBOX_*`` environment overrides.

    Args:
        env: Environment mapping to read ``SANDBOX_CPUS``, ``SANDBOX_MEMORY`` and
            ``SANDBOX_PIDS_LIMIT`` from. Unset or empty values keep the module defaults.

    Returns:
        Quotas for one sandbox container; every field positive.

    Examples:
        >>> _resolve_limits({})
        SandboxLimits(cpus=2.0, memory='2g', pids=512)
        >>> _resolve_limits({"SANDBOX_CPUS": "1", "SANDBOX_MEMORY": "512m"})
        SandboxLimits(cpus=1.0, memory='512m', pids=512)
        >>> _resolve_limits({"SANDBOX_PIDS_LIMIT": "bogus"}).pids
        512
    """
    return SandboxLimits(
        cpus=_resolve_positive_float(env.get("SANDBOX_CPUS") or DEFAULT_CPUS, DEFAULT_CPUS),
        memory=_resolve_memory(env.get("SANDBOX_MEMORY") or DEFAULT_MEMORY),
        pids=_resolve_pids_limit(env.get("SANDBOX_PIDS_LIMIT") or DEFAULT_PIDS_LIMIT),
    )


def _kill_container(cidfile: str) -> None:
    """Best-effort ``docker kill`` of the container id recorded in ``cidfile``.

    Only called after a timeout, once the runner has tried to stop the Docker client. The
    container itself survives that and would keep running unsupervised. Every failure here is
    swallowed — the caller is already returning a timeout exit code and has no better recourse.

    Args:
        cidfile: Path docker wrote the container id to; may be missing or empty.
    """
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        cid = Path(cidfile).read_text(encoding="utf-8").strip()
        if cid:
            run_bounded(program_command("docker", ["kill", cid]), timeout=_KILL_TIMEOUT_SEC)


def _run_docker(cmd: list[str], timeout: float, cidfile: str) -> int:
    """Run a ``docker run`` argv under a wall-clock cap, killing the container on expiry.

    Args:
        cmd: Docker arguments starting with ``run``, containing ``--cidfile <cidfile>``.
        timeout: Wall-clock cap in seconds.
        cidfile: Path docker writes the container id to; removed before returning.

    Returns:
        Exit code from ``docker run``; ``124`` on timeout, ``127`` when docker is not installed, ``2`` when docker
        cannot be started with this command line (for example a command too long for one process argument).
    """
    try:
        return run_config_command.run_inherited(program_command("docker", cmd), timeout=timeout)
    except FileNotFoundError:
        print("docker_sandbox_run.py: 'docker' binary not found in PATH", file=sys.stderr)
        return 127
    except OSError as exc:
        # Nothing ran (E2BIG for an overlong command, among others): a configuration stop, never a measured failure.
        print(f"docker_sandbox_run.py: state command invalid: cannot start the sandbox: {exc}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired:
        print(f"docker_sandbox_run.py: sandbox exceeded {timeout:g}s timeout; killing container", file=sys.stderr)
        _kill_container(cidfile)
        return 124
    finally:
        # Suppressed: a failed cleanup must not replace the exit code we are about to return.
        with contextlib.suppress(OSError):
            Path(cidfile).unlink(missing_ok=True)


def main(argv: list[str] | None = None, env: dict[str, str] | None = None, cwd: str | None = None) -> int:
    """Entry point — mirrors ``docker-sandbox-run.sh`` behaviour exactly.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).
        env: Optional environment mapping (defaults to ``os.environ``).
        cwd: Optional working directory used as host mount (defaults to ``os.getcwd()``).

    Returns:
        Exit code forwarded from ``docker run``; ``2`` on bad CLI args, ``124`` on timeout.
    """
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if env is None else env
    workdir = Path(cwd).as_posix() if cwd else Path(os.getcwd()).as_posix()

    # Honour only ``-h/--help`` via argparse; every other token flows through the manual
    # _parse_args below, which mirrors the bash interface (last non-flag token wins,
    # --mode=X form, bad mode/arg → exit 2). argparse's own positional/choices errors
    # would change the exit-2 message and the last-token-wins capture — keep the
    # manual parser as the sole argv authority, and teach it each new flag explicitly: a
    # flag it does not know is captured as the positional, last token winning.
    if raw_argv in (["-h"], ["--help"]):
        argparse.ArgumentParser(
            prog="docker_sandbox_run.py",
            description="Run a command inside a sandboxed python:3.11-slim Docker container.",
        ).parse_args(["-h"])

    invocation = _parse_args(raw_argv)
    mode = invocation.mode
    try:
        arg = _command_arg(invocation, workdir)
    except ValueError as exc:
        print(f"docker_sandbox_run.py: {exc}", file=sys.stderr)
        return 2

    if not mode or not arg:
        print(
            "usage: docker_sandbox_run.py --mode <explore|verify> <script-path-or-metric-cmd>\n"
            "       docker_sandbox_run.py --mode verify --state-json <state.json> --kind <guard|metric>",
            file=sys.stderr,
        )
        return 2

    network = env.get("SANDBOX_NETWORK") or DEFAULT_NETWORK
    timeout = _resolve_timeout(env.get("SANDBOX_TIMEOUT_SEC") or DEFAULT_TIMEOUT_SEC)
    limits = _resolve_limits(env)
    if network not in _ALLOWED_NETWORK_MODES:
        # ``host`` is explicitly rejected — it removes network-namespace isolation.
        print(
            f"docker_sandbox_run.py: Disallowed SANDBOX_NETWORK: {network!r} "
            f"(allowed: {sorted(_ALLOWED_NETWORK_MODES)})",
            file=sys.stderr,
        )
        return 2

    # Container-id handle for the post-timeout kill: unique per invocation so concurrent sandbox
    # runs never share one, and never pre-created here — docker writes the file itself.
    cidfile = str(Path(tempfile.gettempdir()) / f"docker-sandbox-{uuid.uuid4().hex}.cid")

    if mode == "explore":
        try:
            cmd = build_explore_command(arg, network, workdir, cidfile=cidfile, limits=limits)
        except ValueError as exc:
            print(f"docker_sandbox_run.py: {exc}", file=sys.stderr)
            return 2
    elif mode == "verify":
        # Verify mode forwards ``arg`` to ``sh -c`` inside the container: metacharacters can
        # chain arbitrary commands even on non-host networks, and a bare destructive
        # binary needs no metacharacter to wipe the read-write ``.experiments`` mount.
        reason = _verify_rejection_reason(arg)
        if reason:
            print(f"docker_sandbox_run.py: {reason}", file=sys.stderr)
            return 2
        # ``--mount type=bind`` refuses a missing source, where ``-v`` silently created it.
        try:
            experiments = _experiments_path(workdir)
            experiments.mkdir(exist_ok=True)
            cmd = build_verify_command(arg, network, workdir, cidfile=cidfile, limits=limits)
        except (OSError, ValueError) as exc:
            print(f"docker_sandbox_run.py: {exc}", file=sys.stderr)
            return 2
        if hasattr(os, "getuid") and not os.access(experiments, os.W_OK):
            # Sandboxes before ``--user`` ran as root, so on Linux earlier runs may have left this dir root-owned.
            print(
                f"docker_sandbox_run.py: warning: {experiments} is not writable by uid {os.getuid()}; "
                'earlier root-run sandboxes may have left it root-owned — run: sudo chown -R "$(id -u):$(id -g)" .experiments',
                file=sys.stderr,
            )
    else:
        # argparse choices should have rejected, but guard anyway.
        print(f"unknown mode: {mode} (expected: explore|verify)", file=sys.stderr)
        return 2

    if network == "bridge":
        print(
            "docker_sandbox_run.py: warning: bridge enables outbound network access; "
            "the container can read the entire project, including .env and .git/config",
            file=sys.stderr,
        )
    return _run_docker(cmd, timeout, cidfile)


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors=_stream.errors, newline="\n")
    sys.exit(main())
