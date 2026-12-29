"""Operations on the runtime: cells and downloads."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

from .cli import Listing, _account_changed, _call_failure, _cli, _session_missing
from .constants import (
    _ABSENT,
    _IS_FOLDER,
    EXEC_MARGIN_S,
    LOG_CAP,
    MIN_RUN_S,
    TRANSFER_TIMEOUT_S,
    VM_ROOT,
    VM_RUNNER,
    Fail,
)
from .context import Ctx, _require_run
from .errors import InfraFailure
from .host import CliResult
from .pack import _artifact, _cli_file, _contained_dir, _Missing, _parts_below
from .records import Entry, Runtime, StateFile, _require_runtime
from .registry import _load_entry, _scan_kept
from .release import _forget_runtime, _listing


def _remote(path: PurePosixPath) -> str:
    """Return the CLI form of a VM path (relative to the Jupyter root ``/``)."""
    return str(path.relative_to("/"))


def _vm_run(run: str) -> PurePosixPath:
    """Return the run's directory on the VM."""
    return VM_ROOT / run


def _absent(result: CliResult) -> bool:
    """Return whether a ``download`` failed because no such file exists: nothing is there, or a folder is."""
    return result.code != 0 and (_ABSENT in result.text or _IS_FOLDER in result.text)


def _final(result: CliResult) -> bool:
    """Return whether a failed transfer is settled: the file or the session does not exist."""
    return _absent(result) or _session_missing(result)


def _runtime_lost(
    ctx: Ctx, state: StateFile, runtime: Runtime, what: str, entry: Entry | None, listing: Listing
) -> InfraFailure:
    """Record a runtime a counting listing no longer shows and build the ``runtime-lost`` failure."""
    warnings = _scan_kept(ctx, [entry], listing) if entry is not None else []
    _forget_runtime(ctx, state, runtime.name, runtime)
    return InfraFailure(Fail.RUNTIME_LOST, f"{what}: the runtime is gone", f"ENDPOINT={runtime.endpoint}", *warnings)


def _holding_failure(ctx: Ctx, state: StateFile, what: str) -> InfraFailure | None:
    """Take a fresh listing and return the failure it proves about the held runtime, or None when it proves none.

    The registry entry is read before the listing, since a listing only clears holdings recorded before it was taken.
    """
    runtime = _require_runtime(state)
    entry = _load_entry(ctx, runtime.name)
    listing = _listing(ctx)
    account = entry.account if entry is not None else runtime.account
    if listing.counted and listing.shows_switch(account):
        return _account_changed(ctx.host, what)
    if listing.speaks_for(account) and runtime.endpoint not in listing.endpoints():
        return _runtime_lost(ctx, state, runtime, what, entry, listing)
    return None


def _operation_failure(ctx: Ctx, state: StateFile, result: CliResult, what: str) -> InfraFailure:
    """Classify a failed remote operation using a fresh listing of the runtime and its recorded holdings."""
    return _holding_failure(ctx, state, what) or _call_failure(ctx.host, result, f"{what} failed")


class _DownloadBudget(InfraFailure):
    """This helper call could not bring a file, for want of time or since the copy cell failed; a later one goes on."""


@contextlib.contextmanager
def _download(
    ctx: Ctx,
    state: StateFile,
    remote: PurePosixPath,
    local: Path | None = None,
    *,
    reuse: bool = False,
    cap: int | None = None,
    timeout: float = TRANSFER_TIMEOUT_S,
) -> Iterator[BinaryIO | None]:
    """Yield a checked download and publish it on success, optionally reusing an already published file."""
    if reuse and local is not None:
        parts = _parts_below(ctx.root, local)
        try:
            with _contained_dir(ctx.root, parts[:-1]) as parent:
                cached = parent.open(parts[-1])
        except _Missing:
            pass
        else:
            with cached:
                yield cached
            return
    name = _require_runtime(state).name
    path = local or ctx.run_dir(_require_run(state)) / "staging" / "download"
    with _artifact(ctx.root, path, private=local is None) as (output, publish):
        with _cli_file(ctx.root, remote.name) as (handoff, incoming):
            result = _cli(
                ctx.host,
                ["download", "-s", name, _remote(remote), str(handoff)],
                timeout=timeout,
                retry=True,
                settled=_final,
            )
            if result.code == 0:
                shutil.copyfileobj(incoming, output)
        if result.budget_limited:
            raise _DownloadBudget(Fail.TRANSPORT, f"not enough time in this call to download {remote.name}")
        if _absent(result):
            yield None
            return
        if result.code != 0:
            raise _operation_failure(ctx, state, result, f"download of {remote.name}")
        output.seek(0)
        if cap is not None:
            cap_file(output, cap)
            output.seek(0)
        yield output
        if local is not None:
            publish()


def _exec_cell(
    ctx: Ctx, state: StateFile, source: str, label: str, limit: float, *, on_start: Callable[[], None] | None = None
) -> CliResult:
    """Run a cell with no silence limit and allow up to 60 s past its remote limit within the helper deadline.

    ``on_start`` is called right before the CLI is started, once the cell is staged: an error raised before it proves
    the cell never ran.
    """
    run = _require_run(state)
    cell = ctx.run_dir(run) / "cells" / f"{label}.py"
    name = _require_runtime(state).name
    with _artifact(ctx.root, cell) as (staged, publish), _cli_file(ctx.root, cell.name) as (handoff, outgoing):
        staged.write(source.encode("utf-8"))
        staged.seek(0)
        shutil.copyfileobj(staged, outgoing)
        outgoing.flush()
        publish()
        if on_start is not None:
            on_start()
        return _cli(ctx.host, ["exec", "-s", name, "-f", str(handoff), "--timeout", "0"], timeout=limit + EXEC_MARGIN_S)


def _cell(kind: str, args: Mapping[str, Any], body: str) -> str:
    """Return a cell that reads its arguments from one embedded JSON literal."""
    return f"# airig-cell: {kind}\nimport json\nARGS = json.loads({json.dumps(args)!r})\n{body}"


_PREPARE_BODY = """import os
for folder in ARGS["dirs"]:
    os.makedirs(folder, exist_ok=True)
print("prepared")
"""


_DEPLOY_BODY = """import hashlib, os, shutil, sys, tarfile, tempfile
def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
def refuse(code, text):
    print(text)
    sys.exit(code)
if digest(ARGS["archive"]) != ARGS["archive_sha"]:
    refuse(10, "archive digest mismatch")
if digest(ARGS["runner_incoming"]) != ARGS["runner_sha"]:
    refuse(13, "runner digest mismatch")
dest = ARGS["dest"]
parent = os.path.dirname(dest)
staging = tempfile.mkdtemp(prefix=".deploy-", dir=parent)
with tarfile.open(ARGS["archive"], "r:gz") as tar:
    for member in tar.getmembers():
        parts = member.name.split("/")
        if not member.isfile() or member.name.startswith("/") or ".." in parts or "" in parts:
            print("unsafe archive member")
            sys.exit(12)
        target = os.path.join(staging, *parts)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with tar.extractfile(member) as source, open(target, "xb") as out:
            shutil.copyfileobj(source, out)
        os.chmod(target, member.mode & 0o777)
if os.path.lexists(ARGS["marker"]):
    os.remove(ARGS["marker"])
os.replace(ARGS["runner_incoming"], ARGS["runner"])
if os.path.islink(dest):
    os.remove(dest)
elif os.path.lexists(dest):
    os.rename(dest, os.path.join(parent, ".retired-" + os.path.basename(staging)))
os.rename(staging, dest)
for name in os.listdir(parent):
    if name.startswith(("tree-", ".retired-", ".deploy-")):
        shutil.rmtree(os.path.join(parent, name), ignore_errors=True)
# Version 0.5.4 kept key values in this folder; a run of the same name has its own files there.
keys = os.path.join(os.path.dirname(ARGS["runner"]), "secrets")
if keys != parent:
    shutil.rmtree(keys, ignore_errors=True)
with open(ARGS["marker"] + ".tmp", "w") as handle:
    handle.write(ARGS["snapshot"])
os.replace(ARGS["marker"] + ".tmp", ARGS["marker"])
os.remove(ARGS["archive"])
print("deployed " + ARGS["snapshot"])
"""


def prepare_cell(run: str) -> str:
    """Return the cell that creates the run's VM directories."""
    base = _vm_run(run)
    dirs = [str(base / "incoming"), str(base / "jobs")]
    return _cell("prepare", {"dirs": dirs}, _PREPARE_BODY)


def deploy_cell(args: Mapping[str, Any]) -> str:
    """Return the cell that verifies every upload, then publishes runner, tree and marker as one deployment.

    Checks come first and change nothing live: the archive digest (exit 10) and the VM runner digest (exit 13). The
    archive is then extracted with its modes (exit 12 on an unsafe member). Only after that is the marker removed, the
    runner moved into place, the tree swapped and the marker written last, so the marker a job checks always names the
    tree and runner that are live, and an interrupted deploy leaves no marker at all.

    The deployed tree is always the real directory ``dest``, so a path recorded by setup (an editable install records
    its physical working directory) stays valid across syncs. The folder beside the runner in which version 0.5.4 kept
    key values is removed, so a runtime kept across the update holds none.

    ``args`` holds ``archive``, ``archive_sha``, ``runner_incoming``, ``runner_sha``, ``runner``, ``dest``, ``snapshot``
    and ``marker``.
    """
    return _cell("deploy", args, _DEPLOY_BODY)


_FETCH_BODY = """import hashlib, json, os, shutil
out = ARGS["out"]
# One fetch runs at a time, so what an earlier one left is of no use, and large files would fill the disk.
shutil.rmtree(os.path.dirname(out), ignore_errors=True)
os.makedirs(out)
half = (ARGS["cut"] - 256) // 2
tree = os.path.realpath(ARGS["tree"])
files = []
for index, rel in enumerate(ARGS["paths"]):
    source = os.path.join(ARGS["tree"], *rel.split("/"))
    inside = os.path.realpath(source).startswith(tree + os.sep)
    if not inside or not os.path.isfile(source):
        files.append({"present": False})
        continue
    sha, sent, parts = hashlib.sha256(), 0, 0
    with open(source, "rb") as src:
        size = os.fstat(src.fileno()).st_size
        cut = size > ARGS["cap"]
        if cut:
            note = ("\\n[... %d bytes cut on the VM; head and tail kept ...]\\n" % (size - 2 * half)).encode()
            head = src.read(half)
            src.seek(size - half)
            body = head + note + src.read(half)
        while True:
            data = body[sent : sent + ARGS["part"]] if cut else src.read(min(ARGS["part"], size - sent))
            if not data and parts:
                break
            with open(os.path.join(out, "%d-%d" % (index, parts)), "xb") as dst:
                dst.write(data)
            sha.update(data)
            sent += len(data)
            parts += 1
    files.append({"present": True, "size": sent, "cut": cut, "parts": parts, "sha256": sha.hexdigest()})
manifest = os.path.join(out, "manifest.json")
with open(manifest + ".tmp", "w") as handle:
    json.dump({"files": files}, handle)
os.replace(manifest + ".tmp", manifest)
print("bounded %d" % len(files))
"""


def fetch_cell(args: Mapping[str, Any]) -> str:
    """Return the cell that copies listed outputs of the deployed tree into a private folder, in parts.

    A file up to ``cap`` bytes is copied whole; a larger one keeps its head and tail around a marker line, ``cut`` bytes
    in all, so an oversized output gives a cut copy, never a failed transfer. Part ``k`` of path ``i`` is the file
    ``<i>-<k>`` of at most ``part`` bytes; an empty output has one empty part. The size read comes from the open file,
    so a file still growing cannot push a copy past the cap. A path whose real location (links followed) leaves the
    deployed tree counts as absent. ``manifest.json``, written last, says for each path whether it exists, whether it
    was cut, and the size, digest and number of parts of its copy.

    ``args`` holds ``tree`` (the deployed tree), ``paths`` (relative POSIX paths), ``out`` (a fresh folder), ``cap``,
    ``cut`` and ``part``. Everything else beside ``out`` is removed first.
    """
    return _cell("fetch", args, _FETCH_BODY)


def job_cell(mode: str, spec: PurePosixPath, budget_s: int) -> str:
    """Return the one-line cell that runs the VM runner on a spec, exactly as the runner contract fixes it.

    ``budget_s`` is the approved runtime left once the spec is uploaded. The runner counts it from the time the spec was
    written on the VM, so neither the upload nor a slow cell start lengthens a job past the approval.
    """
    return (
        f'import subprocess,sys; sys.exit(subprocess.call([sys.executable, "{VM_RUNNER}", '
        f'{json.dumps(mode)}, {json.dumps(str(spec))}, "--budget-s", "{budget_s}", "--min-run-s", "{MIN_RUN_S}"]))\n'
    )


def cap_file(handle: BinaryIO, cap: int = LOG_CAP) -> bool:
    """Keep a download whole up to the cap and rewrite larger files through the same descriptor.

    Returns whether it was cut.
    """
    size = os.fstat(handle.fileno()).st_size
    if size <= cap:
        return False
    half = cap // 2
    handle.seek(0)
    head = handle.read(half)
    handle.seek(size - half)
    tail = handle.read(half)
    marker = f"\n[... {size - 2 * half} bytes cut by colab_run.py; head and tail kept ...]\n".encode()
    handle.seek(0)
    handle.write(head + marker + tail)
    handle.truncate()
    return True


def _job_paths(run: str, job_id: str) -> tuple[PurePosixPath, PurePosixPath, PurePosixPath]:
    """Return the VM paths of a job's spec, result and logs directory."""
    jobs = _vm_run(run) / "jobs"
    return jobs / f"{job_id}.json", jobs / job_id / "result.json", jobs / job_id / "logs"
