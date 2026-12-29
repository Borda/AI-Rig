"""Subcommands: preflight and request."""

from __future__ import annotations

import argparse
import re
import shlex
from collections.abc import Sequence

from .approval import covered_lines
from .cli import Listing, _call_failure, _cli, _stop_line
from .constants import SHORT_TIMEOUT_S, SIZE_CAP, Exit, Kind
from .context import Ctx, _require_supported, _run_id, canonical_hw
from .credentials import refuse_keys
from .errors import UsageError
from .guidance import _shown_auth
from .host import _emit
from .limits import _question_block
from .lock import run_call
from .notebooks import check_notebooks, notebook_paths
from .pack import Pack, PackInput, _export_ignored, _include_spec, _nul_list, _tracked_paths, build_pack
from .records import StateFile, Usage
from .registry import (
    _entries,
    _live_or_unreadable,
    _report,
    _scan_kept,
    _skipped_lines,
    _switch_lines,
    _uncounted_scan,
)
from .release import _listing
from .scope import _NUMERIC_LIMITS, Scope, ScopeLimits, Shown, _figures, _request_lines, _write_request
from .text import _sha, visible_name


def _limits_from_args(args: argparse.Namespace) -> ScopeLimits:
    """Build the scope limits from command-line flags."""
    values = {spec[0]: getattr(args, spec[0]) for spec in _NUMERIC_LIMITS.values()}
    limits = ScopeLimits(**values, keep_runtime=args.keep_runtime)
    limits.require_metric_budget()
    return limits


def _pack_input(ctx: Ctx, args: argparse.Namespace) -> PackInput:
    """Build the pack input from command-line flags; each include is recorded with its kind, file or directory."""
    includes = tuple(sorted({_include_spec(ctx, raw) for raw in args.include}))
    return PackInput(args.worktree, args.commit, includes)


def _preflight_listing(ctx: Ctx) -> tuple[Listing, list[str]]:
    """Prove sign-in, list assignments and bring the registry up to date."""
    usage = _cli(ctx.host, ["usage"], timeout=SHORT_TIMEOUT_S, retry=True)
    if usage.code != 0:
        raise _call_failure(ctx.host, usage, "colab usage failed; sign-in is not proven", "colab usage")
    # Read before the listing: a listing only clears holdings recorded before it was taken.
    auth = _shown_auth(ctx.host)
    entries, skipped = _entries(ctx)
    lines = _skipped_lines(skipped)
    # A state file that cannot be read fails here, every recorded holding printed with its stop command.
    live = _live_or_unreadable(ctx, entries, lines)
    if skipped:
        lines.append(_stop_line(None, auth))
    listing = _listing(ctx)
    if not listing.counted:
        raise _uncounted_scan(ctx, listing, "preflight", [*_report(entries, live, auth), *lines])
    # Records that cannot be written never hide what the listing showed: the report comes from the scanned copies.
    unsaved = _scan_kept(ctx, entries, listing)
    return listing, lines + _report(entries, live, auth) + unsaved + _switch_lines(ctx, entries, listing)


def _preflight_warnings(ctx: Ctx, listing: Listing, pack: Pack) -> list[str]:
    """Warn on ``export-ignore`` paths that are deployed anyway, on edits that stay here and on a zero paid balance."""
    warnings = [
        f"WARN=export-ignore {visible_name(path)} is deployed anyway"
        for path in _export_ignored(ctx, [item.path for item in pack.members])
    ]
    warnings += pack.edited_lines()
    if listing.balance is not None and float(listing.balance) <= 0:
        warnings.append("WARN=zero paid balance; free-tier runtimes are best effort")
    return warnings


def _save_figures(ctx: Ctx, listing: Listing) -> None:
    """Keep the balance and rate in the state file for the next question and the earlier-use figure."""
    if ctx.state_path is None:
        return
    state = ctx.state()
    state.block.preflight = Usage(listing.balance or "unknown", listing.rate or "unknown", ctx.host.clock())
    # Stamped with the listing's times: the pack built since may have let another call save a later reading first.
    state.save(balance=listing.balance, balance_at=listing.at, balance_since=listing.since)


def cmd_preflight(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Check sign-in, assignments, the registry and the repository before anything billable; print the figures."""
    _limits_from_args(args)
    _require_supported(ctx.host)
    if args.hw is not None:
        canonical_hw(args.hw)
    listing, registry = _preflight_listing(ctx)
    pack = build_pack(ctx, _pack_input(ctx, args))
    warnings = _preflight_warnings(ctx, listing, pack)
    _save_figures(ctx, listing)
    _emit(
        ctx.host,
        "PREFLIGHT=ok",
        f"BALANCE={listing.balance or 'unknown'}",
        f"RATE={listing.rate or 'unknown'}",
        f"ASSIGNED={len(listing.assignments)}",
        f"FILES={len(pack.members)}",
        f"BYTES={len(pack.archive)}",
        *registry,
        *warnings,
    )
    return Exit.OK


def _scope_files(raw: Sequence[str]) -> list[str]:
    """Validate program ``scope_files`` entries (paths, globs or directories) relative to the repository.

    The entry is kept as written apart from slashes and a leading ``./``, so a trailing ``/`` that marks a directory
    survives into the scope.

    Examples:
        >>> _scope_files(["./src/**/*.py", "pkg/"])
        ['src/**/*.py', 'pkg/']
    """
    patterns = []
    for item in raw:
        entry = item.strip().replace("\\", "/").removeprefix("./")
        if not entry or entry.startswith("/") or ".." in entry.split("/"):
            raise UsageError(f"scope file {visible_name(item)} must be a relative path inside the repository")
        patterns.append(entry)
    return patterns


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """Compile a program scope glob where ``**`` spans directories and ``*`` and ``?`` stay inside one.

    The same rules as the research scope gate (``check_iteration_scope.py``), so an approval covers exactly the files
    that gate lets an iteration change. A trailing ``/`` matches everything below that directory.

    Examples:
        >>> bool(_glob_regex("src/**/*.py").match("src/pkg/new.py")), bool(_glob_regex("src/*.py").match("src/a/b.py"))
        (True, False)
    """
    pattern = pattern.strip().removeprefix("./")
    pattern = re.sub(r"(?:\*\*/){2,}", "**/", pattern)
    if pattern.endswith("/"):
        pattern += "**"
    out, index = [], 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(out) + r"\Z")


def _pattern_covers(pattern: str, path: str) -> bool:
    """Return whether one program scope entry covers a deployed path: as a glob, or as a directory holding it.

    A deployed ``dir/file`` proves ``dir`` is a directory of the deployed tree, which is the research gate's directory
    rule.

    Examples:
        >>> _pattern_covers("src", "src/a.py"), _pattern_covers("src/**/*.py", "other.py")
        (True, False)
    """
    return _glob_regex(pattern).match(path) is not None or path.startswith(pattern.rstrip("/") + "/")


def _commands(args: argparse.Namespace) -> dict[str, tuple[str, ...]]:
    """Return every approved command once, per kind that has any."""
    by_kind = {
        Kind.METRIC.value: args.metric_cmd,
        Kind.GUARD.value: args.guard_cmd,
        Kind.SETUP.value: args.setup_cmd,
        Kind.PROFILE.value: args.profile_cmd,
        # One job runs them all, so they are approved as one list.
        Kind.NOTEBOOK.value: [shlex.join(notebook_paths(args.notebook))] if args.notebook else [],
    }
    return {kind: tuple(dict.fromkeys(commands)) for kind, commands in by_kind.items() if commands}


def _command_hashes(commands: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    """Return the sorted SHA-256 of every approved command, for every kind."""
    return {kind.value: tuple(sorted(_sha(command) for command in commands.get(kind.value, ()))) for kind in Kind}


def _approved_paths(ctx: Ctx, commit: str | None) -> tuple[str, ...]:
    """Return the paths a request covers: every file tracked now and every file of the commit it packed.

    That commit may hold files the index no longer does. Files an include brings are left to the include.
    """
    paths = _tracked_paths(ctx)
    if commit is not None:
        paths += _nul_list(ctx.git("ls-tree", "-r", "-z", "--name-only", "--full-tree", commit).stdout)
    return tuple(sorted(set(paths)))


def cmd_request(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Write a request and its question; this grants nothing until the user approves it.

    An earlier ``Approve agent session`` that covers the request prints ``APPROVAL=session``: the question is then not
    asked.

    ``--hw`` is required: only the caller knows whether the task needs a GPU or a TPU, so the question never names a
    type the helper guessed. A command that holds a key is refused before anything is written. The call holds the run
    lock, so a newer request is never written while another call of the run dispatches under the approval it checked:
    that call finishes under it first, and this one is held back.
    """
    if args.hw is None:
        raise UsageError(
            "request needs --hw naming the hardware the task needs (available --need gpu|tpu|cpu prints the default "
            "type of each family)",
            "USAGE=error",
        )
    limits = _limits_from_args(args)
    refuse_keys(_commands(args), ctx.host.environ)
    with run_call(ctx, "request", requested_run=args.run) as state:
        _write_requested(ctx, args, state, _run_id(ctx.run_held or ""), limits)
    return Exit.OK


def _write_requested(ctx: Ctx, args: argparse.Namespace, state: StateFile, run: str, limits: ScopeLimits) -> None:
    """Build the scope ``request`` asks for from its flags and write the request and question; print where they are."""
    state.block.run = run
    pack_input = _pack_input(ctx, args)
    pack = build_pack(ctx, pack_input)
    commands = _commands(args)
    if args.notebook:
        check_notebooks(pack, notebook_paths(args.notebook))
    scope = Scope(
        run=run,
        hw=canonical_hw(args.hw),
        repo=ctx.root.as_posix(),
        paths=_approved_paths(ctx, pack.commit),
        patterns=tuple(sorted(set(_scope_files(args.scope_file)))),
        includes=pack.includes,
        byte_cap=SIZE_CAP,
        commands=_command_hashes(commands),
        limits=limits,
    )
    now = ctx.host.clock()
    figures = _figures(_question_block(ctx, state, now), len(pack.members), len(pack.archive), auto=args.auto, now=now)
    # Pinned by its id: a branch or HEAD~1 may name another commit by the time it is uploaded.
    chosen = pack.commit if args.commit != "HEAD" and not args.worktree else None
    shown = Shown(commands, pack_input.worktree, chosen)
    request = _write_request(ctx, state, scope, figures, shown)
    _emit(ctx.host, *_request_lines(ctx, request), *covered_lines(ctx, state, request), *pack.edited_lines())
