"""Run work on a Google Colab GPU or TPU through the pinned ``google-colab-cli``, with approval and cleanup.

This helper is the only caller of the Colab CLI. Every call runs
``uvx --exclude-newer 2026-12-06T00:00:00Z --from google-colab-cli==0.8.1 colab --logtostderr --auth <mode> ...``
with standard input closed, in its own process group that is killed whole when the call's local time limit ends.
``COLAB_AUTH`` selects ``oauth2`` (default) or ``adc``.

Subcommands (``colab_run.py <subcommand> --help`` lists the flags):

- ``local-accel``, ``available``, ``resolve-compute``: decide whether Colab is needed and usable.
- ``hardware``: list supported GPU, TPU and CPU types, and those that take ``+highram``, without contacting Colab.
- ``status``: report account usage, sessions and checkout records without changing them, ending with ``NEXT=``.
- ``preflight``, ``request``: check the repository and write the approval question.
- ``up``, ``sync``, ``setup``, ``job``, ``fetch``: billable steps; each needs the user's ``Approve`` to the newest
  question, found in this session's transcript.
- ``down``, ``orphans``: release and report runtimes; no approval needed.
- ``state``: pending iteration, campaign stop and environment fingerprint bookkeeping in the state file.

Global flags ``--state-file PATH`` (the helper owns that file's ``colab`` block) and ``--repo DIR`` (default: the
current directory) go before or after the subcommand.

Output: every result line is ``KEY=value`` first, then optional human text. Relayed CLI text is redacted and fenced
as untrusted data. ``down``, and every gated call that stops after releasing a runtime or meeting one it holds, prints
``RELEASE=verified|none-held|unverified`` as its last line. Every non-zero exit prints one ``NEXT=`` action. If
release is unverified, ``NEXT=down`` can be followed by ``THEN=`` naming the action to take after release verifies.

Exit codes: 0 ok, 1 usage or internal error, 3 still running or lock held, 4 infrastructure failure (prints
``COLAB_FAIL=<auth|quota|capacity|transport|runtime-lost|hung|setup|limit>``), 5 unsupported, refused or not approved.

Colab transport is refused on native Windows. The module imports on every OS and uses the standard library only.
"""

# This docstring is the parser's description, so ``colab_run.py --help`` prints the helper's contract.

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

from .batch import cmd_batch
from .bookkeeping import cmd_fingerprint, cmd_pending, cmd_stop
from .cli import _stop_line
from .constants import CALL_BUDGET_S, COMPUTE_ROUTES, DEFAULT_HW, HW_ACCEPTED, Exit, Fail, Kind
from .context import Ctx
from .down import cmd_down, cmd_orphans
from .errors import (
    ColabError,
    InfraFailure,
    ReleaseStateError,
    SignalGate,
    Terminated,
    UsageError,
    termination_as_exception,
)
from .guidance import _codex_sandboxed, _shown_auth
from .host import Host, _print_line, _write_lines, default_host
from .job import cmd_fetch, cmd_job, cmd_setup
from .preflight import cmd_preflight, cmd_request
from .probe import cmd_available, cmd_hardware, cmd_local_accel, cmd_resolve_compute
from .records import _provably_absent
from .release import ReleaseVerdict, _begin_release, release_state
from .scope import _NUMERIC_LIMITS, ScopeLimits, _limit_value
from .status import cmd_status
from .sync import cmd_sync
from .text import _field_text, visible_name
from .up import cmd_up

#: The only form of command-line text a refusal repeats: a long option's name.
_OPTION_NAME = re.compile(r"--[a-z][a-z0-9-]{0,30}")


def _known_parts(message: str) -> str:
    """Return a parser's refusal built from declared names only.

    A token passed by mistake, as in ``--env HF_TOKEN=$HF_TOKEN``, would otherwise be repeated into the conversation.

    Examples:
        >>> _known_parts("unrecognized arguments: --env HF_TOKEN=abc")
        'unrecognized arguments: --env <value>'
        >>> _known_parts("argument --timeout: invalid int value: 'abc'")
        'argument --timeout: invalid value'
        >>> _known_parts("unrecognized arguments: -kabc --token=abc")
        'unrecognized arguments: <value> --token=<value>'
    """
    head, _, rest = message.partition(": ")
    if head == "unrecognized arguments":
        shown = []
        for word in rest.split():
            name, joined, _value = word.partition("=")
            option = bool(_OPTION_NAME.fullmatch(name))
            shown.append((f"{name}=<value>" if joined else name) if option else "<value>")
        return f"{head}: {' '.join(shown)}"
    if head == "the following arguments are required" or message.startswith("one of the arguments "):
        return message
    if head.startswith("argument "):
        if rest.startswith(("expected ", "not allowed with ")):
            return message
        if rest.startswith("invalid choice: ") and "(choose from " in rest:
            return f"{head}: invalid choice {rest[rest.rfind('(choose from ') :]}"
        return f"{head}: invalid value"
    return "the command line could not be read"


class _Parser(argparse.ArgumentParser):
    """Argument parser whose usage errors exit 1 with a result line, as the exit-code contract requires."""

    def error(self, message: str) -> NoReturn:
        """Raise a usage error instead of exiting 2, naming what was wrong without repeating a value."""
        raise UsageError(f"{self.prog}: {_known_parts(message)}", "USAGE=error")


def _common(*, suppress: bool) -> _Parser:
    """Return the global flags, accepted before or after the subcommand."""
    parent = _Parser(add_help=False)
    parent.add_argument(
        "--state-file",
        type=Path,
        default=argparse.SUPPRESS if suppress else None,
        help="state file whose colab block this helper owns (research state.json or a perf run file)",
    )
    parent.add_argument(
        "--repo",
        type=Path,
        default=argparse.SUPPRESS if suppress else Path(),
        help="directory inside the Git checkout (default: current directory)",
    )
    return parent


def _scope_parent() -> _Parser:
    """Return the flags preflight and request share."""
    parent = _Parser(add_help=False)
    add = parent.add_argument
    add(
        "--hw",
        help=f"hardware: {HW_ACCEPTED}; required by request (the type the task needs), only checked by preflight",
    )
    add(
        "--include",
        action="append",
        default=[],
        help="extra file or directory to deploy (repeatable); a file include covers only that file; one that holds "
        "a credential file is refused",
    )
    add("--worktree", action="store_true", help="pack working-tree bytes of tracked files instead of a commit")
    add("--commit", default="HEAD", help="commit to pack (default HEAD)")
    defaults = ScopeLimits()
    for flag, (field_name, _, _, upper, description) in _NUMERIC_LIMITS.items():
        add(
            flag,
            dest=field_name,
            type=functools.partial(_limit_value, flag, parse=True),
            default=getattr(defaults, field_name),
            help=f"{description} (max {upper})",
        )
    add("--keep-runtime", action="store_true", help="keep the runtime for the campaign instead of per batch")
    return parent


def _add_request_flags(parser: argparse.ArgumentParser) -> None:
    """Add the flags only ``request`` takes."""
    add = parser.add_argument
    add("--run", help="run id (default: the state file's directory name)")
    add("--auto", action="store_true", help="Colab was chosen automatically because no local device exists")
    add(
        "--scope-file",
        action="append",
        default=[],
        help="program scope_files entry (path, glob or directory); files it matches sync without a new question",
    )
    add(
        "--notebook",
        action="append",
        default=[],
        help="notebook to run whole, until done, within the runtime minutes (repeatable)",
    )
    for kind in (kind for kind in Kind if kind is not Kind.NOTEBOOK):
        add(
            f"--{kind.value}-cmd",
            action="append",
            default=[],
            help=f"approved {kind.value} command (repeatable); one that holds a key is refused",
        )


def _add_state_parsers(sub: argparse._SubParsersAction, common: _Parser) -> None:
    """Add ``state pending|stop|fingerprint`` subcommands."""
    state = sub.add_parser("state", parents=[common], help="pending iteration, campaign stop, fingerprint")
    topics = state.add_subparsers(dest="topic", required=True)
    pending = topics.add_parser("pending", parents=[common], help="pending Colab iteration")
    pending_actions = pending.add_subparsers(dest="action", required=True)
    pending_set = pending_actions.add_parser("set", parents=[common])
    pending_set.add_argument("--iteration", type=int, required=True)
    pending_set.add_argument("--base", required=True, help="HEAD before the experiment commit")
    for action in ("rework", "clear", "get"):
        pending_actions.add_parser(action, parents=[common])
    pending.set_defaults(handler=cmd_pending)
    stop = topics.add_parser("stop", parents=[common], help="terminal campaign stop")
    stop_actions = stop.add_subparsers(dest="action", required=True)
    stop_set = stop_actions.add_parser("set", parents=[common])
    stop_set.add_argument("--reason", required=True)
    stop_set.add_argument("--iteration", type=int)
    stop_actions.add_parser("get", parents=[common])
    stop.set_defaults(handler=cmd_stop)
    prints = topics.add_parser("fingerprint", parents=[common], help="baseline environment fingerprint")
    print_actions = prints.add_subparsers(dest="action", required=True)
    for action in ("set", "check"):
        parser = print_actions.add_parser(action, parents=[common])
        parser.add_argument("--from-result", type=Path, help="job result.json to read the env fingerprint from")
        parser.add_argument("--local", action="store_true", help="the local fingerprint (compute local)")
        if action == "check":
            parser.add_argument("--compute", choices=COMPUTE_ROUTES, help="route known before allocation")
            parser.add_argument("--accelerator", help="accelerator known before allocation")
    print_actions.add_parser("get", parents=[common])
    prints.set_defaults(handler=cmd_fingerprint)


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser with every subcommand."""
    parser = _Parser(
        prog="colab_run.py",
        description=__doc__,
        parents=[_common(suppress=False)],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    common = _common(suppress=True)
    scope = _scope_parent()
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    simple = (
        ("local-accel", cmd_local_accel, "print LOCAL_ACCEL=cuda:<n> or none"),
        ("hardware", cmd_hardware, "list supported GPU, TPU and CPU types and those that take +highram"),
        ("preflight", cmd_preflight, "check sign-in, assignments, registry and repository before spending"),
        ("up", cmd_up, "allocate the approved runtime (gated)"),
        ("sync", cmd_sync, "deploy the commit or working tree (gated)"),
        ("setup", cmd_setup, "run the approved setup command (gated)"),
        ("job", cmd_job, "run or harvest a metric, guard or profile job (gated)"),
        ("fetch", cmd_fetch, "download outputs from the deployed tree (gated)"),
        ("batch", cmd_batch, "run or resume an approved profile batch (gated)"),
        ("down", cmd_down, "release this run's runtimes, verified by endpoint"),
        ("orphans", cmd_orphans, "name runtimes and candidates the registry still holds"),
        ("status", cmd_status, "show account usage, active sessions and checkout records without changing them"),
        ("available", cmd_available, "print AVAILABLE=1 hw=<default> or AVAILABLE=0 reason=<reason>"),
        ("resolve-compute", cmd_resolve_compute, "resolve where the work runs"),
        ("request", cmd_request, "write the approval request and question"),
    )
    parsers = {}
    for name, handler, text in simple:
        parents = [common, scope] if name in ("preflight", "request") else [common]
        parsers[name] = sub.add_parser(name, parents=parents, help=text, description=text)
        parsers[name].set_defaults(handler=handler)
    _add_request_flags(parsers["request"])
    parsers["up"].add_argument("--hw", help="must equal the approved accelerator when given")
    parsers["sync"].add_argument("--worktree", action="store_true", help="deploy working-tree bytes of tracked files")
    parsers["sync"].add_argument("--commit", help="commit to deploy (default HEAD)")
    parsers["setup"].add_argument("--command", required=True, help="the approved setup command")
    parsers["job"].add_argument(
        "--kind", required=True, choices=[kind.value for kind in Kind if kind is not Kind.SETUP]
    )
    parsers["job"].add_argument("--command", required=True, help="the approved command for this kind")
    parsers["fetch"].add_argument("--path", action="append", required=True, help="output path in the deployed tree")
    batch = parsers["batch"]
    work = batch.add_mutually_exclusive_group(required=True)
    work.add_argument("--command", help="the approved profile command")
    work.add_argument(
        "--notebook",
        action="append",
        default=[],
        help="an approved notebook to run whole; repeatable, in the approved order; its executed copy comes back with the result",
    )
    batch.add_argument("--setup-cmd", help="the approved setup command")
    batch.add_argument("--worktree", action="store_true", help="deploy working-tree bytes of tracked files")
    batch.add_argument("--fetch", action="append", default=[], help="output path in the deployed tree (repeatable)")
    parsers["down"].add_argument("--name", help="release only this allocation name")
    parsers["orphans"].add_argument(
        "--dismiss",
        action="append",
        default=[],
        help="dismiss a candidate endpoint, or by name a record whose owner is unknown (its time stays counted)",
    )
    parsers["available"].add_argument(
        "--need", choices=tuple(DEFAULT_HW), default="gpu", help="family whose default hardware is printed"
    )
    parsers["available"].add_argument("--off", action="store_true", help="the program sets colab_auto: false")
    parsers["available"].add_argument("--full", action="store_true", help="always print the full guidance")
    parsers["available"].add_argument(
        "--explicit", action="store_true", help="the user asked for Colab, so COLAB_AUTO=off does not apply"
    )
    resolve = parsers["resolve-compute"]
    resolve.add_argument("--colab", nargs="?", const=DEFAULT_HW["gpu"], help="explicit --colab[=HW]; bare means T4")
    resolve.add_argument("--compute", choices=COMPUTE_ROUTES, help="explicit --compute flag")
    resolve.add_argument("--program-compute", choices=COMPUTE_ROUTES, help="the program's compute key")
    resolve.add_argument("--template-default", default="local", help="the template's default compute")
    resolve.add_argument(
        "--accelerator",
        default="none",
        help="program key: none, gpu, tpu or a hardware token; cpu reaches Colab only on an explicit Colab route",
    )
    resolve.add_argument(
        "--colab-hw",
        help="program key colab_hw (preferred type): fills a generic gpu or tpu need of its own family, or a Colab "
        "route with no need; a named accelerator type wins",
    )
    resolve.add_argument("--colab-auto", choices=("true", "false"), default="true", help="program key colab_auto")
    resolve.add_argument("--declined", action="store_true", help="the user declined the approval question")
    _add_state_parsers(sub, common)
    return parser


_STOP_ACTION = "report-and-stop"


#: Next actions that run a standalone call on the runtime this call holds; none can follow once the call released it.
_HELD_RUNTIME_ACTIONS = frozenset({"setup", "sync"})


def _failure_action(error: ColabError) -> str:
    """Choose the next action from the error's structured results before release takes priority."""
    lines = error.lines
    if "SETUP=needed" in lines:
        return "setup"
    if any(line.startswith("SNAPSHOT_MISMATCH=") for line in lines):
        return "sync"
    if isinstance(error, InfraFailure) and error.fail in (Fail.RUNTIME_LOST, Fail.HUNG):
        return "re-measure"
    if "APPROVAL=changed" in lines or "APPROVAL=scope-differs" in lines:
        return "request"
    needs_approval = (isinstance(error, InfraFailure) and error.fail is Fail.LIMIT) or any(
        marker in lines for marker in ("APPROVAL=needed", "APPROVAL=missing", "APPROVAL=invalid")
    )
    if needs_approval and any(line.startswith("QUESTION=") for line in lines):
        return "ask"
    if "APPROVAL=missing" in lines:
        return "request"
    return _STOP_ACTION


@dataclass
class _Outcome:
    """How one call ended: what it prints through, its exit code, next action, diagnostics and release evidence.

    ``write`` starts as the caller's writer (or standard output) and becomes the built host's writer, so even a call
    whose host cannot be built prints its result and ``NEXT=`` line. ``handler`` is the subcommand handler once the
    arguments were parsed.
    """

    write: Callable[[str], None]
    code: int = int(Exit.ERROR)
    action: str = _STOP_ACTION
    diagnostics: tuple[str, ...] = ()
    ctx: Ctx | None = None
    handler: Callable[..., object] | None = None
    #: The call's signal gate, handed to the context once it is built.
    gate: SignalGate | None = None
    verdict: ReleaseVerdict | None = None
    state_unreadable: bool = False
    #: A termination signal ended the call before its outcome was settled.
    terminated: bool = False


#: Diagnostics of a call ended by a termination signal or an interrupt.
_TERMINATED = (
    f"COLAB_FAIL={Fail.TRANSPORT.value}",
    "ERROR=terminated",
    "the helper was stopped by a signal; its lock was released and its records kept, call it again",
)


#: Why a state path that names nothing is still not an absent state file.
_UNREACHABLE = "a link on its path leads nowhere or a folder on it cannot be read"

#: Subcommands that go on with a state path they cannot resolve, so the registry still names what was recorded under
#: it: ``down`` stops it, and the read-only scans print it with its stop commands before failing.
_KEEPS_UNRESOLVED_STATE = frozenset({cmd_down, cmd_orphans, cmd_preflight})


def _state_file(args: argparse.Namespace, ctx: Ctx) -> None:
    """Resolve ``--state-file`` into ``ctx.state_path``; some subcommands keep an unresolvable path as unreadable.

    A path that names nothing only because a link on it leads nowhere (or a folder on it cannot be read) is refused
    before it is resolved: resolving would follow that link to a location where an empty state reads as "nothing held".
    ``down``, ``orphans`` and ``preflight`` never read a state file that does not exist as empty, so they go on with the
    path the link names (as far as it resolves) and the refusal kept in ``ctx.state_error``: the registry still names
    what was recorded under it, and every such holding is stopped (``down``) or printed with its stop command.
    """
    path = args.state_file.absolute()
    try:
        if not path.exists() and not _provably_absent(path):
            raise UsageError(f"cannot read state file {visible_name(str(path))}: {_UNREACHABLE}", "ERROR=unreadable")
        ctx.state_path = path.resolve()
    except (OSError, RuntimeError, UsageError) as error:
        if args.handler not in _KEEPS_UNRESOLVED_STATE:
            raise
        shown = visible_name(str(args.state_file))
        if args.handler is cmd_down:
            ctx.state_error = ReleaseStateError(
                f"cannot resolve state file {shown}: {error}", "USAGE=error", _stop_line(None, _shown_auth(ctx.host))
            )
        else:
            ctx.state_error = UsageError(f"cannot resolve state file {shown}: {error}", "ERROR=unreadable")
        ctx.state_path = _resolved_as_far_as_possible(path)


def _resolved_as_far_as_possible(path: Path) -> Path:
    """Return the path a link names even when its target is gone, or the path as given when it cannot be resolved."""
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError):
        return path


def _invoke(argv: Sequence[str] | None, host: Host | None, outcome: _Outcome) -> None:
    """Build the host, parse the arguments and run the subcommand, recording each piece on the outcome as it exists."""
    host = host or default_host()
    outcome.write = host.write
    host = dataclasses.replace(host, call_deadline=host.clock() + CALL_BUDGET_S)
    args = build_parser().parse_args(argv)
    outcome.handler = args.handler
    ctx = outcome.ctx = Ctx(host, args.repo, None)
    ctx.gate = outcome.gate
    if args.handler is cmd_down:
        _begin_release(ctx, name=args.name, always=True)
    ctx.repo_arg = args.repo.absolute()
    if args.state_file is not None:
        _state_file(args, ctx)
    outcome.code = int(args.handler(ctx, args))


def _record_error(outcome: _Outcome, error: ColabError) -> None:
    """Record a subcommand's failure: its exit code, next action and result lines."""
    outcome.state_unreadable = isinstance(error, ReleaseStateError)
    outcome.code = int(error.exit_code)
    outcome.action = _failure_action(error)
    outcome.diagnostics = (*error.lines, *_sandbox_hint(outcome, error), error.message)


def _sandbox_hint(outcome: _Outcome, error: ColabError) -> tuple[str, ...]:
    """Name the Codex sandbox beside a failure to reach Colab, on whichever subcommand it happened."""
    ctx = outcome.ctx
    if ctx is None or not (isinstance(error, InfraFailure) and error.fail is Fail.TRANSPORT):
        return ()
    if outcome.handler is cmd_down and ctx.release is not None and ctx.release.counted:
        # A counting listing reached Colab even when it could not settle every record.
        return ()
    if not _codex_sandboxed(ctx.host):
        return ()
    return (
        "SANDBOX=1",
        "this process carries the Codex sandbox marker: a call made inside the sandbox never reaches Colab, so rerun "
        "the same command outside the sandbox (Codex: sandbox_permissions=require_escalated)",
    )


def _record_termination(outcome: _Outcome) -> None:
    """Record a termination signal; a call whose outcome was already settled reports that outcome instead.

    A batch settles its outcome once its terminal release verdict is known (``ctx.final``). A signal after that changes
    nothing the caller must redo, so the call reports the settled outcome with its ``RELEASE=`` line rather than asking
    for a rerun that would only repeat it.
    """
    final = outcome.ctx.final if outcome.ctx is not None else None
    if isinstance(final, ColabError):
        _record_error(outcome, final)
    elif final is not None:
        outcome.code = int(final)
    else:
        outcome.terminated = True
        outcome.code = int(Exit.INFRA)
        outcome.action = "harvest-once"
        outcome.diagnostics = _TERMINATED


def _settle(argv: Sequence[str] | None, host: Host | None, gate: SignalGate, outcome: _Outcome) -> None:
    """Run the call and record how it ended; a signal at any point before the gate holds again ends it as terminated.

    The gate is armed only inside this ``try``, and holds again before any outcome is recorded, so a signal that arrives
    while handlers install, during setup or while the subcommand unwinds becomes the terminated outcome instead of
    escaping without a ``NEXT=`` line.
    """
    outcome.gate = gate
    try:
        try:
            gate.arm()
            _invoke(argv, host, outcome)
        finally:
            gate.hold()
    except ColabError as error:
        _record_error(outcome, error)
    except OSError as error:
        outcome.diagnostics = ("ERROR=os", str(error))
    except (Terminated, KeyboardInterrupt):
        _record_termination(outcome)
    except Exception as error:
        outcome.diagnostics = ("ERROR=internal", f"{type(error).__name__}: {_field_text(str(error))}")


def _release_due(outcome: _Outcome) -> bool:
    """Return whether the call prints a ``RELEASE=`` line: it entered a release path and is ``down`` or stops.

    A batch ended by a signal prints none: it keeps its runtime and cursor, so its retry resumes at the saved step.
    """
    ctx = outcome.ctx
    if ctx is None or ctx.release is None:
        return False
    if ctx.batch_deadline is not None and outcome.action == "harvest-once":
        return False
    return ctx.release.always or outcome.code in (Exit.ERROR, Exit.INFRA, Exit.REFUSED)


def _verdict_of(gate: SignalGate, ctx: Ctx, outcome: _Outcome) -> tuple[ReleaseVerdict, ReleaseStateError | None]:
    """Return the call's release verdict, and the error of a state file that cannot supply one.

    A call that held its run's lock settled the verdict before dropping it (``release._settle_verdict``), after every
    line it printed under the lock: that verdict is final, since holdings recorded after the lock dropped belong to the
    next call. Any other call (``down``) looks the registry up here. A pending signal leaves a settled lookup
    uninterrupted; before settlement, the signal leaves release unverified.
    """
    if outcome.state_unreadable or ctx.release is None:
        return ReleaseVerdict.UNVERIFIED, None
    if ctx.release.final:
        return ctx.release.verdict or ReleaseVerdict.UNVERIFIED, ctx.release.state_error
    settled = ctx.release.verdict
    if settled is ReleaseVerdict.UNVERIFIED:
        return settled, None
    found = ReleaseVerdict.UNVERIFIED
    # Any other failure, or a signal, leaves release unproven, so the verdict stays unverified.
    with contextlib.suppress(Exception, Terminated, KeyboardInterrupt):
        try:
            try:
                if settled is None:
                    gate.arm()
                found = release_state(ctx)
            finally:
                if settled is None:
                    gate.hold()
        except ReleaseStateError as error:
            return ReleaseVerdict.UNVERIFIED, error
    return found, None


def _check_release(gate: SignalGate, outcome: _Outcome) -> None:
    """Decide the ``RELEASE=`` verdict of a call that entered a release path; a signal here leaves it unverified.

    The lines printed after the verdict lookup are never cut short (``_verdict_of``).
    """
    ctx = outcome.ctx
    if ctx is None or ctx.release is None or not _release_due(outcome):
        return
    found, unreadable = _verdict_of(gate, ctx, outcome)
    if unreadable is not None:
        outcome.state_unreadable = True
        outcome.code = int(unreadable.exit_code)
        _write_lines(outcome.write, *unreadable.lines, unreadable.message)
    outcome.verdict = found
    if found is ReleaseVerdict.NONE_HELD and ctx.release.report_empty:
        _write_lines(outcome.write, "RELEASED=none")


def _settled_action(outcome: _Outcome) -> str:
    """Return the action a stop names, never one that needs the runtime the call released.

    ``setup`` and ``sync`` run as standalone calls on the runtime this call held; once the call released it or tried to
    (a ``RELEASE=`` line follows), the caller could not follow them, so the call reports and stops instead. A ``batch``
    never names them either: it runs both itself, and its rerun needs the approved ``--setup-cmd``.
    """
    action = "retry" if outcome.code == Exit.RUNNING else outcome.action
    held_by_call = outcome.verdict is not None or outcome.handler is cmd_batch
    if held_by_call and action in _HELD_RUNTIME_ACTIONS:
        return _STOP_ACTION
    return action


def _footer(outcome: _Outcome) -> None:
    """Print the ``NEXT=`` (and ``THEN=``) line of a non-zero exit and the final ``RELEASE=`` line, fixing the code.

    A batch whose terminal cursor could not be saved reports and stops, except when its stop is held back (exit 3): that
    answer keeps ``NEXT=retry``, so the caller repeats it instead of ending the work the hold protects.
    """
    action = _settled_action(outcome)
    next_action = action
    if outcome.verdict is ReleaseVerdict.UNVERIFIED:
        if outcome.code == Exit.OK:
            outcome.code = int(Exit.INFRA)
        next_action = _STOP_ACTION if outcome.state_unreadable or outcome.handler is cmd_down else "down"
    if outcome.ctx is not None and outcome.ctx.batch_cursor_unsaved and outcome.code != Exit.RUNNING:
        next_action = _STOP_ACTION
    lines = []
    if outcome.code != Exit.OK:
        lines.append(f"NEXT={next_action}")
        if next_action == "down" and action != _STOP_ACTION:
            lines.append(f"THEN={action}")
    if outcome.verdict is not None:
        lines.append(f"RELEASE={outcome.verdict.value}")
    _write_lines(outcome.write, *lines)


def _after_report(outcome: _Outcome) -> None:
    """Run the call's after-report step (a batch removes its settled cursor) once its whole outcome is printed.

    Skipped when a signal ended the call unsettled: the cursor then keeps the outcome for the rerun to report.
    """
    ctx = outcome.ctx
    if ctx is None or ctx.reported is None or outcome.terminated:
        return
    # A cursor left behind only makes the next identical call report this outcome once more, never repeat work.
    with contextlib.suppress(Exception):
        ctx.reported()


def main(argv: Sequence[str] | None = None, host: Host | None = None) -> int:
    """Run one subcommand and return its exit code.

    Args:
        argv: Arguments after the program name (default: ``sys.argv[1:]``).
        host: Outside dependencies (default: the real machine).

    Returns:
        The exit code: 0, 1, 3, 4 or 5. A termination signal or an interrupt is exit 4 ``COLAB_FAIL=transport`` with
        ``ERROR=terminated``, after every lock this call held was dropped and its CLI child group killed. A call that
        entered a release path prints ``RELEASE=<verdict>`` as its very last line: ``down`` on every exit, any other
        subcommand when it stops (exit 1, 4 or 5), whatever ended it. A non-zero exit prints exactly one ``NEXT=``
        before any final ``RELEASE=`` line, also when a signal arrives while handlers install, the host is built or
        the result lines print; a later signal waits until they are printed.
    """
    outcome = _Outcome(write=host.write if host is not None else _print_line)
    with termination_as_exception(armed=False) as gate:
        _settle(argv, host, gate, outcome)
        _write_lines(outcome.write, *outcome.diagnostics)
        if outcome.ctx is not None and outcome.ctx.release is not None:
            _write_lines(outcome.write, *(f"WARN={warning}" for warning in outcome.ctx.release.unsaved))
        _check_release(gate, outcome)
        _footer(outcome)
        _after_report(outcome)
    return outcome.code
