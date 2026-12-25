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
    EXEC_MARGIN_S,
    LOG_CAP,
    MIN_RUN_S,
    TRANSFER_TIMEOUT_S,
    VM_ROOT,
    VM_RUNNER,
    VM_SECRETS,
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
    """Return whether a ``download`` failed because the remote file does not exist."""
    return result.code != 0 and _ABSENT in result.text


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
    """A download could not finish within this helper call's remaining time."""


@contextlib.contextmanager
def _download(
    ctx: Ctx,
    state: StateFile,
    remote: PurePosixPath,
    local: Path | None = None,
    *,
    reuse: bool = False,
    cap: int | None = None,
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
                timeout=TRANSFER_TIMEOUT_S,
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
os.makedirs(ARGS["secrets"], mode=0o700, exist_ok=True)
os.chmod(ARGS["secrets"], 0o700)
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
env = ARGS["env_incoming"]
if env is not None:
    os.chmod(ARGS["env_digest"], 0o600)
    os.chmod(env, 0o600)
    with open(ARGS["env_digest"], encoding="ascii") as handle:
        expected = handle.read().strip()
    os.remove(ARGS["env_digest"])
    if digest(env) != expected:
        os.remove(env)
        refuse(11, "env digest mismatch")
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
if env is not None:
    os.replace(env, ARGS["env_live"])
elif os.path.lexists(ARGS["env_live"]):
    os.remove(ARGS["env_live"])
if os.path.islink(dest):
    os.remove(dest)
elif os.path.lexists(dest):
    os.rename(dest, os.path.join(parent, ".retired-" + os.path.basename(staging)))
os.rename(staging, dest)
for name in os.listdir(parent):
    if name.startswith(("tree-", ".retired-", ".deploy-")):
        shutil.rmtree(os.path.join(parent, name), ignore_errors=True)
with open(ARGS["marker"] + ".tmp", "w") as handle:
    handle.write(ARGS["snapshot"])
os.replace(ARGS["marker"] + ".tmp", ARGS["marker"])
os.remove(ARGS["archive"])
print("deployed " + ARGS["snapshot"])
"""


def prepare_cell(run: str) -> str:
    """Return the cell that creates the run's VM directories and the private secrets directory."""
    base = _vm_run(run)
    dirs = [str(base / "incoming"), str(base / "jobs")]
    return _cell("prepare", {"dirs": dirs, "secrets": str(VM_SECRETS)}, _PREPARE_BODY)


def deploy_cell(args: Mapping[str, Any]) -> str:
    """Return the cell that verifies every upload, then publishes runner, env file, tree and marker as one deployment.

    Checks come first and change nothing live: the env file, set to 0600, against the digest in its private side file,
    which the cell reads and removes before anything else can stop it (exit 11; the digest is never part of the cell
    text, which the CLI keeps in its local history), then the archive digest (exit 10) and the VM runner digest
    (exit 13). The archive is then extracted with its
    modes (exit 12 on an unsafe member). Only after that is the marker removed, the runner and env file moved into
    place (an env file the new deployment lacks is removed), the tree swapped and the marker written last, so the
    marker a job checks always names the tree, runner and env file that are live, and an interrupted deploy leaves no
    marker at all.

    The deployed tree is always the real directory ``dest``, so a path recorded by setup (an editable install records
    its physical working directory) stays valid across syncs.

    ``args`` holds ``archive``, ``archive_sha``, ``runner_incoming``, ``runner_sha``, ``runner``, ``env_incoming`` and
    ``env_digest`` (both None without an env file), ``env_live``, ``dest``, ``snapshot`` and ``marker``: paths and
    digests of non-secret bytes only.
    """
    return _cell("deploy", args, _DEPLOY_BODY)


_FETCH_BODY = """import json, os, shutil, time
out = ARGS["out"]
parent = os.path.dirname(out)
os.makedirs(parent, exist_ok=True)
for name in os.listdir(parent):
    old = os.path.join(parent, name)
    try:
        stale = time.time() - os.path.getmtime(old) > ARGS["keep_s"]
    except OSError:
        continue
    if stale:
        shutil.rmtree(old, ignore_errors=True)
os.makedirs(out)
cap = ARGS["cap"]
half = (cap - 256) // 2
tree = os.path.realpath(ARGS["tree"])
files = []
for index, rel in enumerate(ARGS["paths"]):
    source = os.path.join(ARGS["tree"], *rel.split("/"))
    inside = os.path.realpath(source).startswith(tree + os.sep)
    if not inside or not os.path.isfile(source):
        files.append({"present": False})
        continue
    with open(source, "rb") as src, open(os.path.join(out, str(index)), "xb") as dst:
        size = os.fstat(src.fileno()).st_size
        if size <= cap:
            dst.write(src.read(size))
        else:
            dst.write(src.read(half))
            dst.write(("\\n[... %d bytes cut on the VM; head and tail kept ...]\\n" % (size - 2 * half)).encode())
            src.seek(size - half)
            dst.write(src.read(half))
    files.append({"present": True, "size": size, "cut": size > cap})
manifest = os.path.join(out, "manifest.json")
with open(manifest + ".tmp", "w") as handle:
    json.dump({"files": files}, handle)
os.replace(manifest + ".tmp", manifest)
print("bounded %d" % len(files))
"""


#: Seconds a fetch's bounded copies stay on the VM; the next fetch removes older ones.
FETCH_KEEP_S = 3600


def fetch_cell(args: Mapping[str, Any]) -> str:
    """Return the cell that copies listed outputs of the deployed tree into a private folder, each within the cap.

    A file up to ``cap`` bytes is copied whole; a larger one keeps its head and tail around a marker line, so nothing
    the helper then downloads is larger than the cap and an oversized output gives a cut copy, never a failed transfer.
    The sizes read come from the open file, so a file still growing cannot push a copy past the cap. A path whose real
    location (links followed) leaves the deployed tree counts as absent. ``manifest.json``, written last, says for each
    path whether it exists and whether it was cut.

    ``args`` holds ``tree`` (the deployed tree), ``paths`` (relative POSIX paths), ``out`` (a fresh folder), ``cap`` and
    ``keep_s``.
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
