"""Subcommand: sync."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import hashlib
import secrets
import shutil
import uuid
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Any, BinaryIO, NoReturn

from .approval import _gate
from .cli import _cli, _session_missing
from .constants import (
    CELL_LIMIT_S,
    LIST_SHOWN,
    RUNNER_MISMATCH_EXIT,
    SIZE_CAP,
    SYNC_BUDGET_S,
    TRANSFER_TIMEOUT_S,
    VM_RUNNER,
    VM_SECRETS,
    Exit,
    Fail,
    Kind,
)
from .context import Ctx, _require_run
from .errors import InfraFailure, Refused, StillRunning, UsageError
from .host import CliResult, _emit
from .limits import _check_limits, _question_block
from .lock import _claim, run_call
from .lockfile import SYNC_LEASE, LockRecord, _drop_lease, _fenced, _lock_path, _put_lease
from .pack import (
    Pack,
    PackInput,
    _artifact,
    _cli_file,
    _contained_dir,
    _include_covers,
    _parts_below,
    build_pack,
    read_contained,
)
from .preflight import _pattern_covers
from .records import TERMINAL_STEPS, Snapshot, StateFile, _require_runtime
from .release import _begin_release
from .remote import _exec_cell, _operation_failure, _remote, _vm_run, deploy_cell, prepare_cell
from .scope import (
    Request,
    Scope,
    _figures,
    _names,
    _request_lines,
    _require_snapshot_mode,
    _secret_like,
    _write_request,
    env_keys,
)
from .text import fenced


def _renew_scope(ctx: Ctx, state: StateFile, request: Request, pack: Pack, why: str, **changes: Any) -> NoReturn:
    """Write a new request with a changed scope and refuse until it is approved.

    Its figures count the run's spend from the stored records (``limits._question_block``), like every other question.
    """
    scope = dataclasses.replace(request.scope, **changes)
    files = len(pack.members) + (1 if pack.env else 0)
    size = len(pack.archive) + (len(pack.env.data) if pack.env else 0)
    now = ctx.host.clock()
    figures = _figures(_question_block(ctx, state, now), files, size, auto=request.figures.auto, now=now)
    renewed = _write_request(ctx, state, scope, figures, request.shown)
    from .approval import covered_lines  # approval imports the modules this one imports

    raise Refused(
        f"{why}; a new request needs the user's answer",
        "APPROVAL=needed",
        *_request_lines(ctx, renewed),
        *covered_lines(ctx, state, renewed),
    )


def _uncovered(scope: Scope, pack: Pack) -> list[str]:
    """Return the deployed paths the approval does not cover.

    A path is covered when it was tracked at the request, an include covers it, or a program scope entry matches it. A
    path only a scope entry covers still needs a new answer when its name looks secret, so the question's list of such
    names stays true.
    """
    approved = set(scope.paths)
    outside = []
    for item in pack.members:
        if item.path in approved or _include_covers(scope.includes, item.path):
            continue
        matched = any(_pattern_covers(pattern, item.path) for pattern in scope.patterns)
        if not matched or _secret_like([item.path]):
            outside.append(item.path)
    return sorted(outside)


def _scope_changes(scope: Scope, pack: Pack) -> tuple[dict[str, Any], list[str]]:
    """Return what a pack changes in the approved scope, and why, so one new request covers every change at once.

    Changes: an include that became a directory or a file; paths no approval covers; env key names that changed; an
    env value that became too short to redact (a key growing long enough needs no new answer).
    """
    changes: dict[str, Any] = {}
    why = []
    if pack.includes != scope.includes:
        changes["includes"] = pack.includes
        why.append(f"includes changed kind: {_names(pack.includes, LIST_SHOWN)}")
    outside = _uncovered(dataclasses.replace(scope, **changes), pack)
    if outside:
        changes["paths"] = tuple(sorted({*scope.paths, *outside}))
        why.append(f"paths outside the approved set: {_names(outside, LIST_SHOWN)}")
    keys, short = env_keys(pack.env.data) if pack.env else ((), ())
    if keys != scope.env_keys or not set(short) <= set(scope.short_env_keys):
        changes.update(env_keys=keys, short_env_keys=short)
        why.append("the env file's key names or values too short to redact changed")
    return changes, why


def _ensure_in_scope(ctx: Ctx, state: StateFile, request: Request, pack: Pack) -> None:
    """Refuse a pack the approval does not cover, writing one new request that covers it."""
    changes, why = _scope_changes(request.scope, pack)
    if changes:
        _renew_scope(ctx, state, request, pack, "; ".join(why), **changes)


@contextlib.contextmanager
def _stage(ctx: Ctx, run: str, name: str, data: bytes) -> Iterator[BinaryIO]:
    """Stage an upload and keep its descriptor until the bytes cross the CLI handoff."""
    with _artifact(ctx.root, ctx.run_dir(run) / "staging" / name, private=True) as (staged, _publish):
        staged.write(data)
        staged.seek(0)
        yield staged


def _upload_bytes(ctx: Ctx, state: StateFile, name: str, data: bytes, remote: PurePosixPath) -> None:
    """Upload bytes to a VM path through a fresh private staging file that is removed afterwards."""
    runtime = _require_runtime(state).name
    with _stage(ctx, _require_run(state), name, data) as staged, _cli_file(ctx.root, name) as (handoff, outgoing):
        shutil.copyfileobj(staged, outgoing)
        outgoing.flush()
        result = _cli(
            ctx.host,
            ["upload", "-s", runtime, str(handoff), _remote(remote)],
            timeout=TRANSFER_TIMEOUT_S,
            retry=True,
            settled=_session_missing,
        )
    if result.code != 0:
        raise _operation_failure(ctx, state, result, f"upload of {name}")


def _checked_cell(ctx: Ctx, state: StateFile, source: str, label: str) -> None:
    """Run a short cell and fail unless it exits 0."""
    result = _exec_cell(ctx, state, source, label, CELL_LIMIT_S)
    if ctx.batch_deadline is not None and label == "fetch" and result.budget_limited:
        raise StillRunning("not enough time in this call to fetch outputs; call again")
    if result.code != 0:
        raise _operation_failure(ctx, state, result, f"the {label} cell")


def _runner_bytes(ctx: Ctx) -> bytes:
    """Return the VM runner the helper ships; the bytes uploaded and the digest the deploy cell checks come from it.

    It is read like every other upload source (``read_contained``), beneath its own directory: a link in its place is
    refused, never followed.
    """
    script = ctx.host.runner_script
    try:
        data, _opened = read_contained(script.parent, script, SIZE_CAP)
    except Refused as error:
        raise UsageError(f"the VM runner {script} cannot be read: {error.message}", "ERROR=runner-missing") from error
    return data


def _deploy_uploads(
    run: str, pack: Pack, runner: bytes, runner_sha: str, snapshot: str
) -> tuple[list[tuple[str, bytes, PurePosixPath]], dict[str, str | None]]:
    """Return the uploads of one deploy and the deploy cell's arguments, which hold paths and public digests only.

    The archive and runner go to the run's ``incoming`` directory; the env file and a side file holding its digest go to
    staging names in the private secrets directory, so nothing live changes before the cell has verified them.
    """
    archive = _vm_run(run) / "incoming" / f"{snapshot}.tar.gz"
    runner_incoming = _vm_run(run) / "incoming" / VM_RUNNER.name
    uploads = [(f"{snapshot}.tar.gz", pack.archive, archive), (VM_RUNNER.name, runner, runner_incoming)]
    env_incoming = env_digest = None
    if pack.env is not None:
        env_incoming, env_digest = VM_SECRETS / f"{run}.env.incoming", VM_SECRETS / f"{run}.env.sha256"
        uploads += [("env", pack.env.data, env_incoming), ("env.sha256", pack.env.sha.encode("ascii"), env_digest)]
    args = {
        "archive": str(archive),
        "archive_sha": hashlib.sha256(pack.archive).hexdigest(),
        "runner_incoming": str(runner_incoming),
        "runner_sha": runner_sha,
        "runner": str(VM_RUNNER),
        "env_incoming": str(env_incoming) if env_incoming else None,
        "env_digest": str(env_digest) if env_digest else None,
        "env_live": str(VM_SECRETS / f"{run}.env"),
        "dest": str(_vm_run(run) / "repo"),
        "snapshot": snapshot,
        "marker": str(_vm_run(run) / "snapshot.txt"),
    }
    return uploads, args


#: Deploys made when the deploy cell refuses the uploaded runner: a damaged upload gets one fresh upload.
DEPLOY_TRIES = 2


#: Exit codes the deploy cell itself ends with: deployed, or a refusal it printed (digests, unsafe member, runner).
DEPLOY_CELL_EXITS = frozenset({0, 10, 11, 12, RUNNER_MISMATCH_EXIT})


def _deploy_ended(result: CliResult) -> bool:
    """Return whether an exec result proves the deploy cell is no longer running.

    The cell's own exit codes prove it ended; a call skipped for lack of time never started it; a session that no longer
    exists runs nothing. A killed or timed-out client, a lost connection or a refused sign-in proves nothing, since the
    cell outlives its client.
    """
    if result.skipped or _session_missing(result):
        return True
    return not result.timed_out and result.code in DEPLOY_CELL_EXITS


def _void_setup(ctx: Ctx, state: StateFile, lease: LockRecord) -> None:
    """Void every claim bound to the deployed tree and record the deploy cell as remote work, before that cell starts.

    A cell whose client timed out or died may still have swapped the tree; the deployment is then never recorded, but
    what it replaced must not stay claimed: the setup marker, an outstanding setup job (whose result would otherwise
    mark the replaced tree once harvested), and the snapshot a running batch's cursor holds for its outputs, exactly as
    a recorded deployment clears them. The deploy lease is written in the same step under the state mutex. Only while
    the runtime is still the one this sync deploys to, and only when the lease is recorded: a deploy cell that may
    outlive this call never starts without its own lease, so nothing is written then.

    Raises:
        InfraFailure: An unverified release fenced the runtime meanwhile, so the deploy lease cannot be recorded.
    """
    runtime = state.block.runtime
    with state._edit() as fresh:
        if fresh.runtime != runtime:
            return
        if not _put_lease(_lock_path(ctx, state), lease):
            # Only ``down`` writes beside the call holding the run lock: its unverified release fenced the runtime.
            _begin_release(ctx)
            raise _fenced(ctx, state)
        state.block.setup_snapshot = None
        if fresh.outstanding is not None and fresh.outstanding.kind == Kind.SETUP.value:
            state.block.outstanding = None
        cursor = fresh.batch
        if cursor is not None and cursor.snapshot is not None and cursor.step not in TERMINAL_STEPS:
            state.block.batch = dataclasses.replace(cursor, snapshot=None)


def _run_deploy_cell(ctx: Ctx, state: StateFile, lease: LockRecord, args: dict[str, str | None]) -> CliResult:
    """Record the deploy cell as remote work and run it; its lease is removed only once a result proves the cell ended.

    A killed or timed-out client does not stop the cell, so then the lease stays (also when a signal ends this call): no
    later call deploys over a cell that may still write the tree until a barrier cell shows the kernel idle
    (``lock._deploy_settled``) or the lease's deadline passes.
    """
    _void_setup(ctx, state, lease)
    result = _exec_cell(ctx, state, deploy_cell(args), "deploy", CELL_LIMIT_S)
    if _deploy_ended(result):
        _drop_lease(ctx, state, lease.token)
    return result


def _deploy(ctx: Ctx, state: StateFile, pack: Pack, env_key: bytes | None) -> tuple[str, str]:
    """Deploy the verified runner, archive and env file, returning the snapshot ID and runner digest.

    The deploy cell is recorded as remote work right before it starts, since a killed client would not stop it. A
    deploy cell that refuses the uploaded runner (its digest differs from the helper's copy, so the upload was damaged)
    changed nothing live: everything is uploaded once more and the cell runs again; a second refusal is ``transport``
    with ``RUNNER=mismatch``. ``setup`` stays reserved for a failed setup command.
    """
    run = _require_run(state)
    runner = _runner_bytes(ctx)
    runner_sha = hashlib.sha256(runner).hexdigest()
    snapshot = pack.snapshot_id(env_key, runner_sha=runner_sha)
    _checked_cell(ctx, state, prepare_cell(run), "prepare")
    uploads, args = _deploy_uploads(run, pack, runner, runner_sha, snapshot)
    lease = LockRecord(SYNC_LEASE, ctx.host.clock() + SYNC_BUDGET_S, uuid.uuid4().hex)
    result = CliResult(RUNNER_MISMATCH_EXIT)
    for _try in range(DEPLOY_TRIES):
        for name, data, remote in uploads:
            _upload_bytes(ctx, state, name, data, remote)
        result = _run_deploy_cell(ctx, state, lease, args)
        if result.code != RUNNER_MISMATCH_EXIT:
            break
    if result.code == RUNNER_MISMATCH_EXIT:
        raise InfraFailure(
            Fail.TRANSPORT,
            f"the deploy cell refused the uploaded VM runner {DEPLOY_TRIES} times (runner digest mismatch); nothing "
            "was deployed, run sync again",
            "RUNNER=mismatch",
            *fenced(result, "colab exec"),
        )
    if result.code != 0:
        raise _operation_failure(ctx, state, result, "the deploy cell")
    return snapshot, runner_sha


#: Length of the per-run key that turns the env file's digest in the snapshot id into a keyed digest.
ENV_KEY_BYTES = 32


def _env_key(ctx: Ctx, run: str) -> bytes:
    """Return the run's private key for the env row of the snapshot id, creating it on first use.

    The key is random, kept in ``.temp/colab/<run>/env-key`` (mode 0600, created exclusively without following a link)
    and never uploaded or printed. Keying the env file's digest with it lets the snapshot id change whenever the env
    file changes, while nobody holding only public data (the id, the deployed tree, the CLI's local history) can test a
    guessed env file against the id.
    """
    path = ctx.run_dir(run) / "env-key"
    parts = _parts_below(ctx.root, path)
    try:
        with _contained_dir(ctx.root, parts[:-1], create=True) as parent:
            with contextlib.suppress(FileExistsError), parent.open(path.name, create=True) as created:
                created.write(secrets.token_bytes(ENV_KEY_BYTES))
            with parent.open(path.name) as handle:
                key = handle.read(ENV_KEY_BYTES + 1)
    except Refused as error:
        raise UsageError(
            f"cannot read the run's env key {path}: {error.message}; remove it and sync again", "ERROR=unreadable"
        ) from error
    if len(key) != ENV_KEY_BYTES:
        raise UsageError(f"the run's env key {path} is damaged; remove it and sync again", "ERROR=unreadable")
    return key


def _record_deployment(ctx: Ctx, state: StateFile, deployment: Snapshot) -> None:
    """Record a deployment for the runtime it went to; fail when another call released or replaced that runtime.

    ``save`` applies a deployment only while the runtime this call deployed to is still the run's runtime, so success is
    printed only for a deployment the state records.
    """
    runtime = _require_runtime(state)
    state.save(deployment=deployment)
    if state.block.snapshot != deployment:
        raise InfraFailure(
            Fail.RUNTIME_LOST,
            "another call released or replaced the runtime while sync deployed to it; the deployment was not recorded",
            f"ENDPOINT={runtime.endpoint}",
        )
    ctx.deployed = deployment


def cmd_sync(ctx: Ctx, args: argparse.Namespace) -> Exit:
    """Deploy the exact commit (or the working tree with ``--worktree``) plus approved includes and env file.

    The whole call holds the run lock; only the deploy cell, which may outlive it, is recorded as remote work
    (``_run_deploy_cell``).
    """
    with run_call(ctx, "sync") as state:
        request = _gate(ctx, state)
        _require_snapshot_mode(request, args.worktree, args.commit)
        _require_runtime(state)
        _check_limits(ctx, state, request)
        _claim(ctx, state)
        pack = build_pack(
            ctx, PackInput(args.worktree, args.commit or "HEAD", request.scope.includes, request.scope.env_file)
        )
        _ensure_in_scope(ctx, state, request, pack)
        env_key = _env_key(ctx, _require_run(state)) if pack.env is not None else None
        snapshot, runner_sha = _deploy(ctx, state, pack, env_key)
        now = ctx.host.clock()
        deployment = Snapshot(snapshot, pack.mode, pack.commit, len(pack.members), len(pack.archive), now, runner_sha)
        _record_deployment(ctx, state, deployment)
    lines = [f"SNAPSHOT={snapshot}", f"MODE={pack.mode}", f"FILES={len(pack.members)}", f"BYTES={len(pack.archive)}"]
    if pack.commit:
        lines.append(f"COMMIT={pack.commit}")
    _emit(ctx.host, *lines)
    return Exit.OK
