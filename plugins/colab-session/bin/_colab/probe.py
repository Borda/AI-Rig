"""Subcommands: local probes and availability."""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass

from .cli import _cli
from .constants import (
    CPU_TYPE,
    DEFAULT_HW,
    GPU_TYPES,
    HIGHRAM_TYPES,
    LOCAL_PROBE_TIMEOUT_S,
    SHORT_TIMEOUT_S,
    TPU_TYPES,
    Exit,
    Fail,
    Reason,
)
from .context import Ctx, canonical_hw, hw_parts
from .errors import Refused
from .guidance import _auth_mode, _codex_sandboxed, _guidance_once, guidance
from .host import Host, _emit
from .text import classify, fenced


def local_cuda(host: Host) -> int:
    """Count local CUDA devices that ``nvidia-smi -L`` lists; 0 without the tool."""
    if host.which("nvidia-smi") is None:
        return 0
    result = host.local(["nvidia-smi", "-L"], LOCAL_PROBE_TIMEOUT_S, dict(host.environ))
    if result.code != 0:
        return 0
    return sum(1 for line in result.stdout.splitlines() if re.match(r"^GPU \d+:", line))


def cmd_local_accel(ctx: Ctx, _args: argparse.Namespace) -> Exit:
    """Print ``LOCAL_ACCEL=cuda:<count>`` or ``LOCAL_ACCEL=none``; a TPU is never local."""
    count = local_cuda(ctx.host)
    _emit(ctx.host, f"LOCAL_ACCEL=cuda:{count}" if count else "LOCAL_ACCEL=none")
    return Exit.OK


def cmd_hardware(ctx: Ctx, _args: argparse.Namespace) -> Exit:
    """List the accepted GPU, TPU and CPU types and the types that take ``+highram``, without probing anything."""
    _emit(
        ctx.host,
        f"HW_GPU={','.join(GPU_TYPES)}",
        f"HW_TPU={','.join(TPU_TYPES)}",
        f"HW_CPU={CPU_TYPE}",
        f"HW_HIGHRAM={','.join(HIGHRAM_TYPES)}",
    )
    return Exit.OK


def _auto_off(host: Host, off: bool) -> bool:
    """Return whether automatic Colab use is turned off."""
    return off or (host.environ.get("COLAB_AUTO") or "").strip().lower() == "off"


def availability(
    host: Host, *, off: bool = False, explicit: bool = False, cause: list[str] | None = None
) -> Reason | None:
    """Return why Colab is not usable, or None when it is installed and signed in.

    No ``uvx`` call happens unless the CLI's config directory shows it was used here before; the ``usage`` probe runs
    with closed standard input and ``BROWSER=false``, so it can never start a sign-in. When that probe fails for any
    reason but sign-in, its decisive lines are added to ``cause``, fenced as untrusted text. An ``explicit`` request
    (``--colab`` or ``--compute=colab``) ignores ``COLAB_AUTO=off``, which only turns off the automatic trigger.
    """
    checks = (
        (lambda: not explicit and _auto_off(host, off), Reason.OFF),
        (lambda: host.platform == "win32", Reason.WINDOWS),
        (lambda: host.which("uvx") is None, Reason.NO_UVX),
        (lambda: not (host.home / ".config" / "colab-cli").is_dir(), Reason.NOT_SIGNED_IN),
    )
    for failed, reason in checks:
        if failed():
            return reason
    result = _cli(host, ["usage"], timeout=SHORT_TIMEOUT_S)
    if result.code == 0:
        return None
    if classify(result) is Fail.AUTH:
        return Reason.AUTH
    if cause is not None:
        cause.extend(fenced(result, "colab usage"))
    return Reason.SANDBOX if _codex_sandboxed(host) else Reason.TRANSPORT


def cmd_available(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Print whether Colab can be used now, with guidance when it cannot."""
    cause: list[str] = []
    reason = availability(ctx.host, off=args.off, explicit=args.explicit, cause=cause)
    if reason is None:
        _emit(ctx.host, f"AVAILABLE=1 hw={DEFAULT_HW[args.need]}")
        return Exit.OK
    lines = guidance(reason, _auth_mode(ctx.host)) if args.full else _guidance_once(ctx.host, reason)
    _emit(ctx.host, f"AVAILABLE=0 reason={reason.value}", *lines, *cause)
    return Exit.OK


@dataclass(frozen=True)
class Resolution:
    """Where work runs and on what hardware."""

    compute: str
    hw: str = "none"
    required: bool = False
    auto: bool = False
    warning: str | None = None
    reason: Reason | None = None


def _need(accelerator: str) -> str | None:
    """Return ``gpu``, ``tpu`` or None for a program's ``accelerator`` key.

    A CPU type needs no device, so it gives None: the accelerator rule never routes work to a CPU runtime on its own.

    Examples:
        >>> _need("none"), _need("GPU"), _need("v6e1"), _need("T4+highram"), _need("cpu"), _need("cpu+highram")
        (None, 'gpu', 'tpu', 'gpu', None, None)
    """
    value = accelerator.strip()
    if value.lower() in ("", "none"):
        return None
    if value.lower() in ("gpu", "tpu"):
        return value.lower()
    family = _family(canonical_hw(value))
    return None if family == CPU_TYPE else family


def _family(hw: str) -> str:
    """Return ``gpu``, ``tpu`` or ``cpu`` for an accepted hardware token.

    Examples:
        >>> _family("L4"), _family("v5e1"), _family("cpu+highram"), _family("A100+highram")
        ('gpu', 'tpu', 'cpu', 'gpu')
    """
    base, _highram = hw_parts(hw)
    if base == CPU_TYPE:
        return CPU_TYPE
    return "tpu" if base in TPU_TYPES else "gpu"


def _generic_family(accelerator: str) -> str | None:
    """Return the family a generic ``accelerator`` value (``gpu`` or ``tpu``) declares, None for any other value."""
    value = accelerator.strip().lower()
    return value if value in ("gpu", "tpu") else None


def _hw_for(accelerator: str, preferred: str | None = None) -> str:
    """Return the hardware a need asks for, never crossing the family the program declared.

    A named type wins. A preferred type (the legacy ``colab_hw`` key) fills a generic ``gpu`` or ``tpu`` need of its
    own family, or a Colab route that declares no need; otherwise the default of the family applies. A preferred ``cpu``
    never fills a ``gpu`` or ``tpu`` need.

    Examples:
        >>> _hw_for("tpu", "T4"), _hw_for("gpu", "L4"), _hw_for("none", "v5e1"), _hw_for("A100", "T4")
        ('v5e1', 'L4', 'v5e1', 'A100')
        >>> _hw_for("cpu"), _hw_for("none", "cpu+highram"), _hw_for("gpu", "cpu"), _hw_for("none")
        ('cpu', 'cpu+highram', 'T4', 'T4')
    """
    value = accelerator.strip().lower()
    if value not in ("", "none", "gpu", "tpu"):
        return canonical_hw(accelerator)
    family = _generic_family(accelerator)
    if preferred:
        hw = canonical_hw(preferred)
        if family is None or _family(hw) == family:
            return hw
    return DEFAULT_HW[family or "gpu"]


def _preferred_ignored(accelerator: str, preferred: str | None) -> str | None:
    """Return the preferred type a declared family rules out, or None when it applies or none was given."""
    family = _generic_family(accelerator)
    if not preferred or family is None:
        return None
    hw = canonical_hw(preferred)
    return hw if _family(hw) != family else None


def _required_colab(host: Host, hw: str, declined: bool) -> Resolution:
    """Resolve an explicit Colab request, which stops when Colab is unavailable or declined."""
    if declined:
        raise Refused("Colab was required and the approval was declined", "COMPUTE=none", "REASON=declined")
    reason = availability(host, explicit=True)
    if reason is not None:
        raise Refused(
            "Colab was required and is not usable",
            f"AVAILABLE=0 reason={reason.value}",
            *guidance(reason, _auth_mode(host)),
        )
    return Resolution("colab", hw, required=True)


def _fallback(base: str, why: str, reason: Reason | None) -> Resolution:
    """Run locally with the one warning line that names how to silence it."""
    warning = (
        f"accelerator wanted but Colab {why}; running locally. Set accelerator: none or pass --compute=local "
        "to run locally without this warning."
    )
    return Resolution(base, warning=warning, reason=reason)


def _accelerator_rule(host: Host, args: argparse.Namespace, base: str) -> Resolution:
    """Apply the accelerator rule: a need, no local device and Colab available means Colab."""
    need = _need(args.accelerator)
    if need is None or (need == "gpu" and local_cuda(host) > 0):
        return Resolution(base)
    hw = _hw_for(args.accelerator, args.colab_hw)
    if args.colab_auto == "false" or _auto_off(host, False):
        return _fallback(base, "is turned off", Reason.OFF)
    if args.declined:
        return _fallback(base, "was declined", None)
    reason = availability(host)
    if reason is None:
        return Resolution("colab", hw, auto=True)
    return _fallback(base, f"is unavailable ({reason.value})", reason)


def resolve_compute(host: Host, args: argparse.Namespace) -> Resolution:
    """Resolve compute by precedence: CLI flag, program ``compute`` other than the template default, accelerator."""
    if args.colab is not None:
        return _required_colab(host, canonical_hw(args.colab), args.declined)
    if args.compute == "colab":
        return _required_colab(host, _hw_for(args.accelerator, args.colab_hw), args.declined)
    if args.compute is not None:
        return Resolution(args.compute)
    program = args.program_compute
    if program and program != args.template_default:
        if program == "colab":
            return _required_colab(host, _hw_for(args.accelerator, args.colab_hw), args.declined)
        return Resolution(program)
    return _accelerator_rule(host, args, program or args.template_default)


def cmd_resolve_compute(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Print where the work runs: ``COMPUTE``, ``HW``, ``REQUIRED``, ``AUTO`` and an optional ``WARNING``.

    ``COLAB_HW_IGNORED=<type>`` names a preferred type (``--colab-hw``) left unused on a Colab route because the
    program's ``accelerator`` declares the other family.
    """
    result = resolve_compute(ctx.host, args)
    lines = [
        f"COMPUTE={result.compute}",
        f"HW={result.hw}",
        f"REQUIRED={int(result.required)}",
        f"AUTO={int(result.auto)}",
    ]
    ignored = _preferred_ignored(args.accelerator, args.colab_hw) if args.colab is None else None
    if result.compute == "colab" and ignored is not None:
        lines.append(f"COLAB_HW_IGNORED={ignored} accelerator={_generic_family(args.accelerator)}")
    if result.warning:
        lines.append(f"WARNING={result.warning}")
    if result.reason is not None:
        lines.extend(_guidance_once(ctx.host, result.reason))
    _emit(ctx.host, *lines)
    return Exit.OK
