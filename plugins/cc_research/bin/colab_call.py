#!/usr/bin/env python
"""Validate research compute settings and dispatch Colab helper calls.

Purpose: Give research run and judge one program Config admission check and one entry point for compute routing.
Scope: Config validation reads JSON locally and runs regardless of whether ``colab-session`` is installed. Other calls
delegate to the installed ``colab_run.py`` in this process or use the local answers when the plugin is absent.
Usage: Run ``colab_call.py check-config FILE`` with a JSON Config object or a run state holding ``config`` and optional
``flags``. Call provider commands such as ``resolve-compute`` and ``batch`` with their normal arguments.
Outputs: Config diagnostics use ``CONFIG_ERROR``, ``CONFIG_WARNING`` or ``CONFIG=ok``. Provider commands retain their
line protocol, including the install guidance when a requested Colab operation is unavailable.
Failure: Config errors exit 1. Operations requiring an absent provider exit 5.
Used by: Research skills including run and judge.

Usage::

    python colab_call.py resolve-compute --accelerator gpu
    python colab_call.py --state-file STATE state pending get
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import runpy
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

#: Sibling import: bin/ is not a package.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command, run_bounded  # noqa: E402
from jobs_call import Refusal  # noqa: E402
from jobs_call import limits as jobs_limits  # noqa: E402
from resolve_shared_path import resolve  # noqa: E402
from run_metric_stats import DEFAULT_REPEATS, MAX_REPEATS  # noqa: E402

#: Plugin that ships the Colab helper.
PROVIDER = "colab-session"
#: Command that installs it, printed wherever Colab is needed and absent.
INSTALL = f"claude plugin install {PROVIDER}@borda-ai-rig"
#: Exit status of a refusal, the same value the helper uses.
REFUSED = 5
#: Read-only ``state`` verbs and the line each prints for a run that never used Colab.
_EMPTY_STATE = {"stop": "STOP", "pending": "PENDING", "fingerprint": "FINGERPRINT"}
#: ``jobs`` rents through the jobs-runner plugin (``jobs_call.py``); it is only ever chosen explicitly.
_COMPUTE_ROUTES = ("local", "docker", "colab", "jobs")
# Upper bounds jobs-runner applies to one campaign: launches per approval, seconds per job, dollars per cap.
_JOBS_MAX_RUNS, _JOBS_MAX_SECONDS, _JOBS_MAX_USD = 200, 4 * 3600, 1000
# <!-- policy-sibling: plugins/colab-session/bin/_colab/constants.py (GPU_TYPES, TPU_TYPES, CPU_TYPE, HIGHRAM_TYPES) -->
#: Hardware names the provider accepts, so a typo is refused the same way with or without it. A copy, since the
#: offline config check runs without the provider; tests/skills/test_colab_call.py compares it with the provider.
_HARDWARE = ("T4", "L4", "G4", "H100", "A100", "v5e1", "v6e1", "cpu")
#: Names that also take the ``+highram`` suffix (High-RAM shape); the CLI ignores it for L4 and the TPUs.
_HIGHRAM = ("cpu", "T4", "G4", "H100", "A100")
_HIGHRAM_SUFFIX = "+highram"
#: Every accepted hardware token, as the refusal texts name them.
_ACCEPTED = f"{', '.join(_HARDWARE)}, or {', '.join(_HIGHRAM)} followed by {_HIGHRAM_SUFFIX}"
#: ``accelerator`` values that need no device: the accelerator rule never sends them to Colab on its own.
_NO_DEVICE = frozenset({"", "none", "cpu", f"cpu{_HIGHRAM_SUFFIX}"})
# Name-based release rule shared with the provider's _colab/registry.py and release.py.
_RUN_ID = r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}"
_ALLOCATION_NAME = re.compile(rf"airig-(?P<run>{_RUN_ID})-[0-9]+(?:-x[0-9a-f]{{6}})?")
#: ``accelerator`` values that name no particular hardware.
_FAMILIES = ("", "none", "gpu", "tpu")
_HARDWARE_KEYS = frozenset(
    {*(name.casefold() for name in _HARDWARE), *(f"{name}{_HIGHRAM_SUFFIX}".casefold() for name in _HIGHRAM)}
)
# The provider enforces this independently on requests. The admission test compares both boundaries.
_STEP_CAP_S = 480
# Upper bounds of the provider's limit flags; the same admission test compares them.
_MAX_MINUTES = 10_080
_MAX_UNITS = 1_000_000
_COLAB_METRIC_TIMEOUT_S = 300
# Record limits shared with the provider's _colab/records.py (_UNITS, CLOCK_LIMIT, _RECORD_CAP).
#: Compute-unit amounts as ``usage`` prints them.
_AMOUNT = re.compile(r"-?\d+(?:\.\d+)?")
#: Every clock reading the provider writes is below this many seconds since the epoch.
_CLOCK_LIMIT = 100_000_000_000
#: Largest record the provider reads (bytes).
_RECORD_CAP = 64 << 10


def _positive_integer(value: object) -> int | None:
    """Return a positive integer from a JSON integer or decimal text, never from a boolean."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        try:
            value = int(value)
        except ValueError:
            return None
    return value if type(value) is int and value > 0 else None


def _positive_units(value: object) -> bool:
    """Return whether the value sets a finite spend ceiling above zero."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return False
    try:
        units = float(value)
    except (ValueError, OverflowError):
        return False
    return math.isfinite(units) and 0 < units <= _MAX_UNITS


def _colab_setting_problems(config: dict) -> list[str]:
    """Return what is wrong with the ``colab_*`` switches, durations and spend ceiling, whatever route is chosen.

    Examples:
        >>> _colab_setting_problems({"colab_auto": "yes", "colab_wait_minutes": 0})
        ['colab_auto: expected true or false', 'colab_wait_minutes: expected a positive integer']
        >>> _colab_setting_problems({})
        []
    """
    problems = []
    for key in ("colab_auto", "colab_keep_runtime"):
        if key in config and not isinstance(config[key], bool):
            problems.append(f"{key}: expected true or false")
    for key in ("colab_wait_minutes", "colab_max_runtime_minutes", "colab_setup_timeout_sec"):
        if key not in config:
            continue
        value = _positive_integer(config[key])
        if value is None:
            problems.append(f"{key}: expected a positive integer")
        elif key == "colab_setup_timeout_sec" and value > _STEP_CAP_S:
            problems.append(f"{key}: exceeds {_STEP_CAP_S} seconds")
        elif key != "colab_setup_timeout_sec" and value > _MAX_MINUTES:
            problems.append(f"{key}: exceeds {_MAX_MINUTES} minutes")
    units = config.get("colab_max_units")
    if units is not None and not _positive_units(units):
        problems.append(f"colab_max_units: expected a number above zero and at most {_MAX_UNITS}")
    return problems


def _config_problems(config: dict, flags: dict) -> tuple[list[str], list[str]]:
    """Return unconditional and Colab-only problems for the effective requested route."""
    errors, colab = [], _colab_setting_problems(config)
    compute = config.get("compute")
    if compute is not None and compute not in _COMPUTE_ROUTES:
        errors.append(f"compute: expected {', '.join(_COMPUTE_ROUTES)}")
    colab_flag = flags.get("colab") is not None
    requested = flags.get("compute_requested")
    chosen = "colab" if colab_flag else (requested or compute)
    accelerator = config.get("accelerator")
    preferred = config.get("colab_hw")
    need = accelerator.strip().casefold() if isinstance(accelerator, str) else ""
    # The template's local value leaves the accelerator rule active; an explicit local flag overrides it.
    uses_need = not colab_flag and chosen not in ("docker", "jobs") and requested != "local"
    if chosen != "jobs" and (
        (accelerator is not None and not isinstance(accelerator, str))
        or (uses_need and need not in _FAMILIES and need not in _HARDWARE_KEYS)
    ):
        errors.append(f"accelerator: expected none, gpu, tpu or {_ACCEPTED}")
    uses_preference = (
        not colab_flag and chosen != "jobs" and (need in ("gpu", "tpu") or (chosen == "colab" and need in _FAMILIES))
    )
    if chosen != "jobs" and (
        (preferred is not None and not isinstance(preferred, str))
        or (uses_preference and preferred and preferred.strip().casefold() not in _HARDWARE_KEYS)
    ):
        errors.append(f"colab_hw: expected {_ACCEPTED}")

    timeout = os.environ.get("VERIFY_TIMEOUT_SEC") or config.get("metric_timeout_sec")
    seconds = _COLAB_METRIC_TIMEOUT_S if timeout is None else _positive_integer(timeout)
    repeats = config.get("metric_repeats", DEFAULT_REPEATS)
    # R1 and C9b use the campaign default for an invalid repeat count, before remote limits apply.
    if type(repeats) is not int or not 1 <= repeats <= MAX_REPEATS:
        repeats = DEFAULT_REPEATS
    if seconds is None:
        errors.append("metric_timeout_sec: expected positive integer seconds (including VERIFY_TIMEOUT_SEC override)")
    elif repeats * seconds > _STEP_CAP_S:
        colab.append(
            f"metric_timeout_sec: metric_repeats ({repeats}) × metric_timeout_sec ({seconds}) exceeds {_STEP_CAP_S} seconds"
        )

    if chosen == "jobs":
        return errors + _jobs_problems(config), []
    if chosen == "colab":
        return errors + colab, []
    # Without a Colab route or a device need, nothing can reach Colab, so its limits are not worth a warning.
    return errors, colab if uses_need and need not in _NO_DEVICE else []


def _jobs_problems(config: dict) -> list[str]:
    """Return what would stop a rented campaign, before anything is quoted.

    Examples:
        >>> _jobs_problems({"jobs_cap_usd": 2})
        []
        >>> [problem.split(":")[0] for problem in _jobs_problems({"max_iterations": 500})]
        ['jobs_cap_usd', 'max_iterations']
    """
    errors = []
    cap = config.get("jobs_cap_usd")
    try:
        usable = not isinstance(cap, bool) and 0 < float(cap) <= _JOBS_MAX_USD  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        usable = False
    if not usable:
        errors.append(f"jobs_cap_usd: required, a number above zero and at most {_JOBS_MAX_USD}")
    iterations = _positive_integer(config.get("max_iterations", 20))
    if iterations is None or iterations + 2 > _JOBS_MAX_RUNS:
        errors.append(f"max_iterations: a rented campaign covers at most {_JOBS_MAX_RUNS - 2}")
    for key in ("jobs_gpu", "jobs_setup", "jobs_image"):
        if key in config and not isinstance(config[key], str):
            errors.append(f"{key}: expected text")
    paths = config.get("jobs_upload", ["."])
    paths = [paths] if isinstance(paths, str) else paths
    if not isinstance(paths, list) or not paths or not all(isinstance(item, str) and item for item in paths):
        errors.append("jobs_upload: expected a path or a list of paths")
    try:
        _, _, seconds = jobs_limits(config)
    except Refusal as refusal:
        errors.append(str(refusal))
    else:
        if seconds > _JOBS_MAX_SECONDS:
            errors.append(f"metric_timeout_sec: setup, metric runs and the guard exceed {_JOBS_MAX_SECONDS} seconds")
    return errors


def _jobs_route(argv: list[str]) -> list[str] | None:
    """Return the arguments of a ``resolve-compute`` call that asks for rented compute, else None.

    The Colab helper does not know that route. Words before the command are parsed strictly by ``_split_call``.

    Examples:
        >>> _jobs_route(["resolve-compute", "--compute=jobs"]), _jobs_route(["state", "get"])
        (['--compute=jobs'], None)
        >>> _jobs_route(["resolve-compute", "--colab", "--program-compute", "jobs"]) is None
        True
    """
    if "resolve-compute" not in argv:
        return None
    _, _, command, rest, _ = _split_call(argv)
    if command != "resolve-compute":
        return None
    args, _ = _route_parser().parse_known_args(rest)
    return rest if args.colab is None and (args.compute or args.program_compute) == "jobs" else None


def _without_overridden_jobs(argv: list[str]) -> list[str]:
    """Drop a program's ``compute: jobs`` that a flag overrode, before a helper that does not know the value reads it.

    Examples:
        >>> _without_overridden_jobs(["resolve-compute", "--compute", "local", "--program-compute", "jobs"])
        ['resolve-compute', '--compute', 'local']
        >>> _without_overridden_jobs(["resolve-compute", "--program-compute=jobs", "--colab"])
        ['resolve-compute', '--colab']
    """
    if "resolve-compute" not in argv:
        return argv
    kept: list[str] = []
    for word in argv:
        if word == "--program-compute=jobs":
            continue
        if word == "jobs" and kept[-1:] == ["--program-compute"]:
            kept.pop()
            continue
        kept.append(word)
    return kept


def _check_config(argv: list[str]) -> int:
    """Read program settings from JSON and emit the shared offline admission verdict."""
    parser = argparse.ArgumentParser(prog="colab_call check-config", allow_abbrev=False)
    parser.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        config, flags = (data["config"], data.get("flags", {})) if "config" in data else (data, {})
        if not isinstance(config, dict) or not isinstance(flags, dict):
            raise ValueError
    except (OSError, ValueError):
        print("CONFIG_ERROR=config: expected a readable JSON object with program Config values")
        return 1
    errors, warnings = _config_problems(config, flags)
    for problem in errors:
        print(f"CONFIG_ERROR={problem}")
    for problem in warnings:
        print(f"CONFIG_WARNING={problem}")
    if not errors and not warnings:
        print("CONFIG=ok")
    return int(bool(errors))


def provider_helper() -> Path | None:
    """Return the installed provider's ``colab_run.py``, or None when the plugin is absent."""
    directory, tier = resolve(PROVIDER, "bin")
    helper = Path(directory) / "colab_run.py"
    return helper.resolve() if tier >= 0 and helper.is_file() else None


def local_cuda() -> int:
    """Count local CUDA devices that ``nvidia-smi -L`` lists; 0 without the tool."""
    try:
        done = run_bounded(program_command("nvidia-smi", ["-L"]), timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return 0
    if done.returncode != 0:
        return 0
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    return sum(1 for line in lines if re.match(r"^GPU \d+:", line))


def _refuse(*lines: str) -> int:
    """Print why Colab cannot be used, with the install step, and return the refusal status."""
    print("\n".join(("REFUSED=no-plugin", f"INSTALL={INSTALL}", *lines)))
    print(f"Colab needs the {PROVIDER} plugin, which is not installed. Install it with: {INSTALL}")
    return REFUSED


class _RouteParser(argparse.ArgumentParser):
    """Report usage errors with the same status and marker as the installed provider."""

    def error(self, message: str) -> NoReturn:
        """Emit the resolver's input-error verdict and exit."""
        print(f"USAGE=error\n{self.prog}: {message}")
        self.exit(1)


def _route_parser() -> argparse.ArgumentParser:
    """Return the parser for the ``resolve-compute`` arguments the skills pass."""
    parser = _RouteParser(prog="colab_call resolve-compute", allow_abbrev=False)
    parser.add_argument("--colab", nargs="?", const="T4")
    parser.add_argument("--compute", choices=_COMPUTE_ROUTES)
    parser.add_argument("--program-compute", choices=_COMPUTE_ROUTES)
    parser.add_argument("--template-default", default="local")
    parser.add_argument("--accelerator", default="none")
    parser.add_argument("--colab-hw")
    parser.add_argument("--colab-auto", choices=("true", "false"), default="true")
    parser.add_argument("--declined", action="store_true")
    return parser


def _route(compute: str, warning: str | None = None) -> int:
    """Print a route that needs no Colab, in the helper's line format."""
    lines = [f"COMPUTE={compute}", "HW=none", "REQUIRED=0", "AUTO=0"]
    if warning:
        lines.append(f"WARNING={warning}")
    print("\n".join(lines))
    return 0


def _lacks_device(accelerator: str) -> bool:
    """Return whether the declared accelerator is missing here; a TPU is never local and a CPU is always here.

    Examples:
        >>> _lacks_device("none"), _lacks_device("tpu"), _lacks_device("v5e1")
        (False, True, True)
        >>> _lacks_device("cpu"), _lacks_device("CPU+highram")
        (False, False)
    """
    value = accelerator.strip().lower()
    if value in _NO_DEVICE:
        return False
    if value == "tpu" or re.match(r"v\d", value):
        return True
    return local_cuda() == 0


def _hardware_read(args: argparse.Namespace, chosen: str | None) -> list[str]:
    """Return the hardware names the provider would check on this route.

    Examples:
        >>> route = _route_parser().parse_args(["--accelerator", "gpu", "--colab-hw", "L4"])
        >>> _hardware_read(route, None)
        ['L4']
    """
    if args.colab is not None:
        return [args.colab]
    accelerator = args.accelerator.strip().lower()
    named = accelerator not in _FAMILIES
    read = [args.accelerator] if named and chosen in (None, "colab") else []
    if args.colab_hw and (accelerator in ("gpu", "tpu") or (chosen == "colab" and not named)):
        read.append(args.colab_hw)
    return read


def resolve_locally(argv: list[str]) -> int:
    """Resolve compute without the provider: flag first, then the program key, then the accelerator rule."""
    parser = _route_parser()
    args = parser.parse_args(argv)
    program = args.program_compute if args.program_compute != args.template_default else None
    chosen = "colab" if args.colab is not None else (args.compute or program)
    for name in _hardware_read(args, chosen):
        if name.strip().casefold() not in _HARDWARE_KEYS:
            parser.error(f"unknown hardware {name!r}; accepted: {_ACCEPTED}")
    if chosen == "colab":
        return _refuse("AVAILABLE=0 reason=no-plugin")
    base = chosen or args.program_compute or args.template_default
    if chosen or not _lacks_device(args.accelerator):
        return _route(base)
    off = args.colab_auto == "false" or os.environ.get("COLAB_AUTO", "").strip().lower() == "off"
    why = "is turned off" if off else f"needs the {PROVIDER} plugin ({INSTALL})"
    return _route(
        base,
        f"accelerator wanted but Colab {why}; running locally. Set accelerator: none or pass --compute=local "
        "to run locally without this warning.",
    )


def _provably_absent(path: Path) -> bool:
    """Return whether ``path`` provably does not exist: one component is missing and every one before it resolves.

    A link whose target is gone, at the path or at any folder above it, proves nothing: what it pointed to may still
    hold a record. Neither does any other failure to look, such as a missing permission or a file where a folder
    should be. Such a path is unreadable, never empty.

    Examples:
        >>> _provably_absent(Path(sys.executable).parent / "colab-call-no-such-file"), _provably_absent(Path("."))
        (True, False)
    """
    full = path.absolute()
    current = Path(full.anchor)
    for part in full.parts[1:]:
        current = current / part
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if stat.S_ISLNK(mode) and not os.path.exists(current):
            return False
    return False


def _used_colab(state_file: str | None) -> bool:
    """Return whether the run file holds Colab records; a file that cannot be read counts as holding them.

    Only a file that provably does not exist (``_provably_absent``) holds none.
    """
    if state_file is None:
        return False
    path = Path(state_file)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return bool(state.get("colab"))
    except FileNotFoundError:
        return not _provably_absent(path)
    except (OSError, ValueError, AttributeError, RecursionError):
        return True


def _is_run(value: object) -> bool:
    """Return whether a block's ``run`` is a value the provider writes: none yet, or a run id.

    Examples:
        >>> _is_run(None), _is_run("demo"), _is_run(["demo"]), _is_run(5), _is_run(""), _is_run("a b")
        (True, True, False, False, False, False)
    """
    return value is None or (isinstance(value, str) and re.fullmatch(_RUN_ID, value) is not None)


def _is_text(value: object) -> bool:
    """Return whether a value is JSON text."""
    return isinstance(value, str)


def _is_count(value: object) -> bool:
    """Return whether a value is a JSON integer, never the flags ``true`` or ``false``.

    Examples:
        >>> _is_count(3), _is_count(True), _is_count(3.0)
        (True, False, False)
    """
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    """Return whether a value is a finite JSON number, never a flag or an integer too long for a float.

    Examples:
        >>> _is_number(1.5), _is_number(2), _is_number(True), _is_number(10**400), _is_number(float("nan"))
        (True, True, False, False, False)
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _is_flag(value: object) -> bool:
    """Return whether a value is ``true`` or ``false``."""
    return isinstance(value, bool)


def _is_texts(value: object) -> bool:
    """Return whether a value is a list of text."""
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_amount(value: object) -> bool:
    """Return whether a value is a compute-unit amount as ``usage`` prints it.

    Examples:
        >>> _is_amount("99.90"), _is_amount("-1"), _is_amount(99.9), _is_amount("1e3")
        (True, True, False, False)
    """
    return isinstance(value, str) and _AMOUNT.fullmatch(value) is not None


def _is_stamp(value: object) -> bool:
    """Return whether a value is a clock reading the provider writes: from 0 up to its clock limit."""
    return _is_number(value) and 0 <= value < _CLOCK_LIMIT  # type: ignore[operator]


def _is_request(value: object) -> bool:
    """Return whether a value is a request number a balance reading carries: an integer from 0."""
    return _is_count(value) and value >= 0  # type: ignore[operator]


#: One field's shape: the check its value passes, whether null is allowed, and whether the field must be present.
_Field = tuple[Callable[[object], bool], bool, bool]

# <!-- policy-sibling: plugins/colab-session/bin/_colab/records.py (Block.from_json and the records it loads) -->
#: Shapes of the provider's ``colab`` block, so a block it refuses is unreadable here too. A copy, since this check runs
#: without the provider; tests/skills/test_colab_call.py compares both readers field by field. The runtime has no entry:
#: any runtime keeps release unverified here, whatever its shape. Nor has ``fingerprint``: the provider takes any value.
_BLOCK_FIELDS: dict[str, _Field] = {
    "allocations": (_is_count, False, False),
    "runtime_closed_s": (_is_number, False, False),
    "setup_snapshot": (_is_text, True, False),
    "consumed": (_is_texts, False, False),
    "first_balance": (_is_number, True, False),
    "last_balance": (_is_number, True, False),
    "units_spent": (_is_number, True, False),
    "units_before": (_is_amount, False, False),
}
_BLOCK_RECORDS: dict[str, dict[str, _Field]] = {
    "snapshot": {
        "id": (_is_text, False, True),
        "mode": (_is_text, False, True),
        "commit": (_is_text, True, True),
        "files": (_is_count, False, True),
        "bytes": (_is_count, False, True),
        "synced_at": (_is_number, False, True),
        "runner_sha": (_is_text, True, False),
    },
    "outstanding": {
        "job_id": (_is_text, False, True),
        "kind": (_is_text, False, True),
        "command_sha": (_is_text, False, True),
        "snapshot": (_is_text, False, True),
        "deadline": (_is_number, False, True),
        "submitted_at": (_is_number, False, True),
        "repeats": (_is_count, False, True),
    },
    "wait": {
        "started_at": (_is_number, False, True),
        "attempts": (_is_count, False, True),
        "next_at": (_is_number, False, True),
    },
    "limits": {
        "request": (_is_count, False, True),
        "units_base": (_is_number, True, True),
        "runtime_base_s": (_is_number, False, True),
        "digest": (_is_text, True, False),
        "created_at": (_is_number, True, False),
        "units_spent": (_is_number, True, False),
    },
    "preflight": {
        "balance": (_is_text, False, True),
        "rate": (_is_text, False, True),
        "at": (_is_number, False, True),
    },
    "pending": {
        "iteration": (_is_count, False, True),
        "base": (_is_text, False, True),
        "reworks": (_is_count, False, False),
    },
    "stop": {
        "reason": (_is_text, False, True),
        "iteration": (_is_count, True, True),
        "at": (_is_number, False, True),
    },
    "batch": {
        "key": (_is_text, False, True),
        "step": (_is_text, False, True),
        "runtime": (_is_text, True, False),
        "snapshot": (_is_text, True, False),
        "job_id": (_is_text, True, False),
        "fetch": (_is_flag, False, False),
        "code": (_is_count, False, False),
        "message": (_is_text, False, False),
        "lines": (_is_texts, False, False),
        "keep": (_is_flag, False, False),
    },
}
#: One entry of the block's ``readings`` list.
_READING: dict[str, _Field] = {
    "units": (_is_amount, False, True),
    "request": (_is_request, True, False),
    "at": (_is_stamp, True, False),
    "since": (_is_stamp, True, False),
}


def _fits(record: dict, fields: dict[str, _Field]) -> bool:
    """Return whether every listed field of a record is present when required and has its shape; others are ignored.

    Examples:
        >>> _fits({"reason": "limit", "iteration": None, "at": 1}, _BLOCK_RECORDS["stop"])
        True
        >>> _fits({"reason": "limit", "at": 1}, _BLOCK_RECORDS["stop"])
        False
    """
    for name, (check, nullable, required) in fields.items():
        if name not in record:
            if required:
                return False
            continue
        value = record[name]
        if not ((nullable and value is None) or check(value)):
            return False
    return True


def _writable(value: object) -> bool:
    """Return whether every text in a JSON value can be written back as UTF-8, as the provider requires.

    Examples:
        >>> _writable({"consumed": ["job-1"]}), _writable({"consumed": ["\\ud800"]})
        (True, False)
    """
    try:
        json.dumps(value, ensure_ascii=False).encode("utf-8")
    except (UnicodeEncodeError, ValueError, RecursionError):
        return False
    return True


def _block_readable(block: object) -> bool:
    """Return whether the provider would load a ``colab`` block: schema 1, a run id or null, every field in shape.

    Examples:
        >>> _block_readable({"schema": 1, "run": "demo", "pending": {"iteration": 2, "base": "abc"}})
        True
        >>> _block_readable({"schema": 1, "allocations": "x"}), _block_readable({"schema": 1, "pending": "x"})
        (False, False)
    """
    if not isinstance(block, dict):
        return False
    schema = block.get("schema")
    if type(schema) is not int or schema != 1 or not _is_run(block.get("run")):
        return False
    if not _fits(block, _BLOCK_FIELDS):
        return False
    for name, fields in _BLOCK_RECORDS.items():
        record = block.get(name)
        if record is not None and not (isinstance(record, dict) and _fits(record, fields)):
            return False
    readings = block.get("readings")
    if readings is None:
        return True
    return isinstance(readings, list) and all(isinstance(item, dict) and _fits(item, _READING) for item in readings)


def _colab_block(state_file: str | None) -> dict | None:
    """Return the run file's ``colab`` block, ``{}`` when there is none, or None when the file cannot be read.

    A file that does not exist has no block only when that is provable (``_provably_absent``); a link to nothing is
    unreadable. A present block must be one the provider loads (``_block_readable``), and a file holding one must hold
    only text the provider can write back, so damaged state cannot produce an empty release verdict the provider would
    not. A file without a block is a run that never used Colab, whatever else it holds.
    """
    if state_file is None:
        return {}
    path = Path(state_file)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {} if _provably_absent(path) else None
    except (OSError, ValueError, RecursionError):
        # RecursionError: JSON nested deeper than the parser's stack, as a damaged or crafted file can be.
        return None
    if not isinstance(state, dict):
        return None
    if "colab" not in state:
        return {}
    block = state["colab"]
    return block if _block_readable(block) and _writable(state) else None


def _checkout_root(repo: Path) -> Path:
    """Return the nearest folder at or above ``repo`` holding ``.git``, else ``repo`` itself, resolved."""
    start = repo.resolve()
    return next((path for path in (start, *start.parents) if (path / ".git").exists()), start)


def _registry_names(root: Path) -> list[str]:
    """List visible JSON entries in the checkout registry, without opening them.

    An absent registry is empty. A registry that cannot be listed raises OSError.
    """
    registry = root / ".temp" / "colab" / "registry"
    try:
        return [
            entry.stem
            for entry in registry.iterdir()
            if entry.name.endswith(".json") and not entry.name.startswith(".")
        ]
    except FileNotFoundError:
        if _provably_absent(registry):
            return []
        raise


def _entry_run(name: str) -> str | None:
    """Return the exact run in a registry entry's stem, or None when unattributed."""
    match = _ALLOCATION_NAME.fullmatch(name)
    return match["run"] if match else None


def _refuse_constant(name: str) -> NoReturn:
    """Refuse a ``NaN`` or ``Infinity`` literal in a record, as the provider's record reader does."""
    raise ValueError(f"{name} is not standard JSON")


def _read_record(path: Path) -> object:
    """Read one small JSON record as the provider does: a regular file, never through a final link or from a pipe.

    Raises:
        FileNotFoundError: Nothing is at the path.
        OSError: The path is a link, a folder or another non-regular file, or cannot be opened.
        ValueError: The record is larger than the provider reads, not UTF-8, or not standard JSON.
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if not nofollow and not stat.S_ISREG(path.lstat().st_mode):
        # Windows has no O_NOFOLLOW: refuse a link or folder before opening, as the provider does there.
        raise OSError(f"{path} is not a regular file")
    descriptor = os.open(path, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    chunks: list[bytes] = []
    size = 0
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(f"{path} is not a regular file")
        while size <= _RECORD_CAP:
            chunk = os.read(descriptor, 1 << 16)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(descriptor)
    if size > _RECORD_CAP:
        raise ValueError(f"{path} is larger than {_RECORD_CAP} bytes")
    return json.loads(b"".join(chunks).decode("utf-8"), parse_constant=_refuse_constant)


def _same_file(stored: str, own: str) -> bool:
    """Return whether a recorded state-file path names the same file as this call's, whatever its spelling."""
    try:
        return os.path.samefile(stored, own)
    except OSError:
        return os.path.normcase(os.path.realpath(stored)) == os.path.normcase(os.path.realpath(own))


def _bound_elsewhere(root: Path, run: str, state_file: str) -> bool:
    """Return whether the run's binding keeps release unverified for this state file, as the provider's check decides.

    A binding (``owner.json``) that provably does not exist, names this same file, or names a file that provably no
    longer exists leaves the verdict to the registry. One that names another existing file, or cannot be read as the
    provider writes it (schema 1 and an absolute ``state_file`` path), keeps release unverified.
    """
    path = root / ".temp" / "colab" / run / "owner.json"
    try:
        owner = _read_record(path)
    except FileNotFoundError:
        return not _provably_absent(path)
    except (OSError, ValueError, RecursionError):
        return True
    schema = owner.get("schema") if isinstance(owner, dict) else None
    stored = owner.get("state_file") if isinstance(owner, dict) else None
    if isinstance(schema, bool) or schema != 1 or not _writable(owner):
        return True
    if not isinstance(stored, str) or "\0" in stored or not Path(stored).is_absolute():
        return True
    return not (_same_file(stored, state_file) or _provably_absent(Path(stored)))


def _may_hold_runtime(repo: Path, state_file: str | None, target: str | None = None, *, all_runs: bool = False) -> bool:
    """Return whether runtime state, the run's binding or active registry names keep release unverified.

    An unattributed entry applies to every run, and an explicitly requested allocation counts alongside the run's own.
    For ``orphans`` or when no run is known, every visible JSON entry counts. Any non-null runtime data keeps release
    unverified, including a malformed runtime the provider would refuse. For ``down`` with a known run, a binding to
    another state file keeps it unverified too (``_bound_elsewhere``); ``orphans`` lists the whole checkout and, like
    the provider's, never consults a binding.
    """
    block = _colab_block(state_file)
    if block is None or block.get("runtime") is not None:
        return True
    try:
        root = _checkout_root(repo)
        names = _registry_names(root)
    except (OSError, RuntimeError):
        return True
    run = None if all_runs else block.get("run")
    if run is not None and state_file is not None and _bound_elsewhere(root, run, state_file):
        return True
    return any(run is None or name == target or _entry_run(name) in (None, run) for name in names)


def _split_call(argv: list[str]) -> tuple[Path, str | None, str, list[str], str | None]:
    """Read the repository, state and any named allocation from the helper call."""
    options = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    options.add_argument("--repo", type=Path)
    options.add_argument("--state-file")
    parser = argparse.ArgumentParser(prog="colab_call", parents=[options], add_help=False, allow_abbrev=False)
    parser.add_argument("command", nargs="?", default="")
    parser.add_argument("rest", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.command == "down":
        options.add_argument("--name")
    late, rest = options.parse_known_args(args.rest)
    target = getattr(late, "name", None)
    return late.repo or args.repo or Path.cwd(), late.state_file or args.state_file, args.command, rest, target


def _answer_without_provider(argv: list[str]) -> int:
    """Answer one helper call when the provider is absent."""
    repo, state_file, command, rest, target = _split_call(argv)
    if command == "resolve-compute":
        return resolve_locally(rest)
    if command == "local-accel":
        count = local_cuda()
        print(f"LOCAL_ACCEL=cuda:{count}" if count else "LOCAL_ACCEL=none")
        return 0
    if command == "state" and rest[1:] == ["get"] and rest[0] in _EMPTY_STATE and not _used_colab(state_file):
        print(f"{_EMPTY_STATE[rest[0]]}=none")
        return 0
    if command in ("down", "orphans"):
        # ``down`` answers for its own run; ``orphans`` lists every run's leftovers in the checkout.
        if not _may_hold_runtime(repo, state_file, target, all_runs=command == "orphans"):
            print("RELEASE=none-held" if command == "down" else "ORPHANS=0")
            return 0
        status = _refuse("NEXT=report-and-stop")
        print("RELEASE=unverified")  # The release line stays last: skills branch on it.
        return status
    return _refuse()


def main(argv: list[str] | None = None) -> int:
    """Hand the call to the provider's helper, or answer it here when the provider is absent."""
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["check-config"]:
        return _check_config(argv[1:])
    rented = _jobs_route(argv)
    if rented is not None:
        # Strict: a misspelt option must not leave the run on rented compute.
        _route_parser().parse_args(rented)
        return _route("jobs")
    argv = _without_overridden_jobs(argv)
    helper = provider_helper()
    if helper is None:
        return _answer_without_provider(argv)
    sys.argv = [str(helper), *argv]
    sys.path.insert(0, str(helper.parent))
    runpy.run_path(str(helper), run_name="__main__")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    sys.exit(main())
