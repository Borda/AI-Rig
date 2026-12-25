"""Process-safe read/write gate tests.

Each cross-process case uses the ``spawn`` start method so every child is a genuinely independent process with its own
``fcntl``/``msvcrt`` handles — the only faithful way to exercise the coordination contract. POSIX ``fork`` cases use
``os.fork`` directly and are skipped on Windows with a named reason. Workers use bounded waits and joins.

Cross-process ordering is reconstructed from the gate's event log (``CODEMAP_RWGATE_EVENTLOG``): every lifecycle
transition appends one JSON line, and the file's APPEND order (atomic ``O_APPEND`` writes) is the order key — not the
wall-clock ``t`` field, which is diagnostics only. A parent asserts global ordering (e.g. no index open during any
writer's exclusive phase) from that.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import sys
import threading
import time
from multiprocessing.synchronize import Event
from pathlib import Path
from unittest import mock

import pytest

_BIN = str(Path(__file__).resolve().parent.parent.parent / "bin")
if _BIN not in sys.path:
    sys.path.insert(0, _BIN)
# Repo root on sys.path so ``spawn`` children can re-import this test module by its
# importlib dotted name (plugins.codemap.tests.test_gate_core) via PEP 420 namespace
# packages; multiprocessing inherits the parent's sys.path.
_REPO = str(Path(__file__).resolve().parents[4])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

import _rwgate  # noqa: E402  (path set above; also re-imported in spawn children)

_SPAWN = multiprocessing.get_context("spawn")
WIN = sys.platform == "win32"
NO_FORK = pytest.mark.skipif(WIN, reason="POSIX fork semantics — no fork() on Windows")
# The fork tests' own process starts no threads; the "multi-threaded" warning comes from the runner's threads
# (pytest-rerunfailures' status-DB server, pytest-xdist's execnet worker) and is absent with neither loaded.
IGNORE_RUNNER_THREAD_FORK_WARNING = pytest.mark.filterwarnings(
    r"ignore:This process \(pid=\d+\) is multi-threaded, use of fork\(\) may lead to deadlocks:DeprecationWarning"
)

#: Bound for work that must succeed: only a hang reaches it, however loaded the machine is.
_LIMIT = 60.0


# ── worker functions (must be top-level for spawn pickling) ──────────────────
def _load_current(target: str) -> dict:
    """Read the current JSON index, treating absent or invalid data as empty."""
    try:
        with open(target, "rb") as fh:
            return json.loads(fh.read().decode("utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def _w_reader_once(index: str, out: str, timeout: float) -> None:
    """Read one gated index snapshot and write its version to an output file."""
    with _rwgate.read_index(index, timeout=timeout) as data:
        Path(out).write_text(json.dumps({"v": (data or {}).get("v")}), encoding="utf-8")


def _w_reader_hold(index: str, ready: str, release: Event) -> None:
    """Hold a read lease until the parent explicitly releases it."""
    with _rwgate.read_index(index, timeout=_LIMIT) as data:
        Path(ready).write_text(json.dumps({"v": (data or {}).get("v")}), encoding="utf-8")
        assert release.wait(_LIMIT), "parent did not release reader"


def _w_reader_loop(index: str, marker: str) -> None:
    """Repeat gated reads until the writer leaves its completion marker."""
    end = time.monotonic() + _LIMIT
    while not Path(marker).exists() and time.monotonic() < end:
        with _rwgate.read_index(index, timeout=_LIMIT):
            pass


def _w_reader_expect_busy(index: str, out: str, timeout: float) -> None:
    """Record whether a gated read succeeds or reports index contention."""
    try:
        with _rwgate.read_index(index, timeout=timeout) as data:
            Path(out).write_text(json.dumps({"stale": True, "v": (data or {}).get("v")}), encoding="utf-8")
    except _rwgate.IndexBusy:
        Path(out).write_text(json.dumps({"busy": True}), encoding="utf-8")


def _w_writer_increment(index: str, timeout: float) -> None:
    """Increment the published version while holding the write lease."""

    def _build(target: Path) -> None:
        """Increment and publish the version in the child writer process."""
        cur = _load_current(str(target))
        cur["v"] = cur.get("v", 0) + 1
        _rwgate.atomic_publish(target, json.dumps(cur).encode("utf-8"))

    _rwgate.write_index(index, _build, timeout=timeout)


def _w_writer_marker(index: str, marker: str, timeout: float) -> None:
    """Publish version 42 and mark completion from inside the write lease."""

    def _build(target: Path) -> None:
        """Publish the marker version and completion file."""
        _rwgate.atomic_publish(target, b'{"v": 42}')
        Path(marker).write_text("done", encoding="utf-8")

    _rwgate.write_index(index, _build, timeout=timeout)


def _w_writer_hold_intent(index: str, ready: str, release: Event | None = None) -> None:
    """Hold writer intent until released, then publish version 99.

    A victim that the test kills passes no event: killing a process that waits on a shared event would leave the event's
    waiter count wrong, and setting it at teardown would then block.
    """

    def _build(target: Path) -> None:
        """Signal writer intent, hold it, and then publish the version."""
        Path(ready).write_text("x", encoding="utf-8")
        if release is None:
            time.sleep(_LIMIT)
        else:
            assert release.wait(_LIMIT), "parent did not release writer"
        _rwgate.atomic_publish(target, b'{"v": 99}')

    _rwgate.write_index(index, _build, timeout=_LIMIT)


def _w_writer_crash_midwrite(index: str, ready: str) -> None:
    """Leave an orphan temporary payload while simulating a stalled writer."""

    def _build(target: Path) -> None:
        """Write an orphan temp payload while holding the lease."""
        tmp = Path(target).parent / f".{Path(target).name}.orphan.tmp"
        tmp.write_bytes(b'{"v": 777}')  # written but never os.replace'd
        Path(ready).write_text("x", encoding="utf-8")
        time.sleep(_LIMIT)

    _rwgate.write_index(index, _build, timeout=_LIMIT)


# ── helpers ──────────────────────────────────────────────────────────────────
def _wait_file(path: str) -> bool:
    """Wait for a coordination file and report whether it appeared."""
    end = time.monotonic() + _LIMIT
    while time.monotonic() < end:
        if Path(path).exists():
            return True
        time.sleep(0.01)
    return False


def _join(procs: list) -> None:
    """Join workers within the test bound and fail if one remains alive."""
    for proc in procs:
        proc.join(_LIMIT)
        assert not proc.is_alive(), "worker did not finish within bound"


def _events(log: str) -> list[dict]:
    """Return gate events in file-APPEND order — the cross-process order key.

    ``O_APPEND`` writes are atomic at EOF on host-local filesystems, so line order reflects real write order and
    preserves causality. We deliberately do NOT sort by wall-clock ``t`` because it is diagnostic only and can move
    backward when the clock is adjusted.

    On Windows an emitter appends under an exclusive ``msvcrt.locking`` byte-0 lock, and those byte-range locks are
    mandatory: a concurrent read of the locked byte fails with ``PermissionError`` instead of blocking. The lock is held
    for a single ``os.write``, so the read is retried briefly rather than surfaced as a test failure.
    """
    if not Path(log).exists():
        return []
    deadline = time.monotonic() + _LIMIT
    while True:
        try:
            text = Path(log).read_text(encoding="utf-8")
            break
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.005)
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


def _wait_for_event(log: str, name: str, processes: int = 1) -> None:
    """Block until *processes* different processes logged *name* in the gate event log, or fail the test.

    A fixed ``time.sleep`` cannot stand in for this. Spawning a child costs a fresh interpreter, and under a loaded
    parallel run (``pytest -n 4``) that start-up routinely outlasts the tenth-of-a-second a caller would guess, so the
    "later" worker races ahead of the writer it is supposed to follow. Waiting on the writer's own recorded transition
    removes the guess: the event is appended once and never removed, so a slow observer still sees it.

    Args:
        log: Path to the gate event log.
        name: Event name to wait for.
        processes: Number of distinct processes that must have logged it.
    """
    deadline = time.monotonic() + _LIMIT
    while time.monotonic() < deadline:
        if len({event["pid"] for event in _events(log) if event["event"] == name}) >= processes:
            return
        time.sleep(0.01)
    raise AssertionError(f"{name!r} was not logged by {processes} process(es) within {_LIMIT}s")


def _start(procs: list) -> None:
    """Start every worker process in order."""
    for proc in procs:
        proc.start()


def _exclusive_window_report(events: list[dict]) -> tuple[bool, bool]:
    """Walk append-ordered gate events and report ``(saw_exclusive_window, index_opened_inside_one)``.

    Append order is real write order, so a reader parse during an exclusive window lands between the writer's enter and
    exit markers.
    """
    open_writers: set[int] = set()
    saw_window = False
    opened_inside = False
    for e in events:
        if e["event"] == "writer_exclusive_enter":
            open_writers.add(e["pid"])
            saw_window = True
        elif e["event"] == "writer_exclusive_exit":
            open_writers.discard(e["pid"])
        elif e["event"] == "index_open" and open_writers:
            opened_inside = True
    return saw_window, opened_inside


def _pos(events: list[dict], name: str) -> int:
    """Return the append-order index of the first event named *name*.

    >>> _pos([{"event": "read"}, {"event": "write"}], "write")
    1
    """
    return next(i for i, e in enumerate(events) if e["event"] == name)


@pytest.fixture(name="index")
def _index(tmp_path: Path) -> Path:
    """Publish an initial index (``v=1``) through the gate; return its path."""
    path = tmp_path / "idx.json"
    _rwgate.write_index(path, lambda t: _rwgate.atomic_publish(t, b'{"v": 1}'), timeout=_LIMIT)
    return path


@pytest.fixture(name="eventlog")
def _eventlog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Point the gate's cross-process event log at a temp file."""
    log = tmp_path / "events.jsonl"
    monkeypatch.setenv("CODEMAP_RWGATE_EVENTLOG", str(log))
    return str(log)


@pytest.fixture(name="release")
def _release():
    """Provide a cross-process event that frees a holder; teardown sets it so no holder outlives a failure."""
    event = _SPAWN.Event()
    yield event
    event.set()


@pytest.fixture(name="readonly_root")
def _readonly_root(tmp_path: Path):
    """Create a coordination root without write permission and restore its mode at teardown."""
    ro = tmp_path / "ro"
    ro.mkdir()
    os.chmod(ro, 0o500)
    yield ro
    os.chmod(ro, 0o700)  # restore so pytest can clean up


@pytest.fixture(autouse=True)
def _clear_instrument():
    """Clear gate instrumentation after each test."""
    yield
    _rwgate.set_instrument(None)


# ── reader / writer coordination ─────────────────────────────────────────────
def test_reader_before_writer_drains_first(index: Path, tmp_path: Path, eventlog: str, release: Event) -> None:
    """A reader linearized before a writer must drain before the exclusive phase.

    A reader holds its lease until the writer has taken intent, so the two always overlap; the append-ordered event log
    must show the reader's release before the writer's exclusive enter.
    """
    ready = str(tmp_path / "r.ready")
    reader = _SPAWN.Process(target=_w_reader_hold, args=(str(index), ready, release))
    reader.start()
    assert _wait_file(ready), "reader never acquired"
    writer = _SPAWN.Process(target=_w_writer_marker, args=(str(index), str(tmp_path / "w.done"), _LIMIT))
    writer.start()
    _wait_for_event(eventlog, "writer_intent")
    release.set()
    _join([reader, writer])

    ev = _events(eventlog)
    # append order: the reader marks its lease end before dropping the token, and
    # the writer cannot enter exclusive until that token drains — deterministic.
    assert _pos(ev, "reader_release") < _pos(ev, "writer_exclusive_enter"), (
        "writer entered exclusive phase before the reader drained"
    )


def test_writer_blocks_later_readers(index: Path, tmp_path: Path, eventlog: str, release: Event) -> None:
    """Once writer intent is live, a later reader waits until release.

    A writer sits in its exclusive phase until a reader started afterwards reports that it waits; the reader must open
    the index only after the writer exits and must see the newly published value.
    """
    writer = _SPAWN.Process(target=_w_writer_hold_intent, args=(str(index), str(tmp_path / "w.ready"), release))
    writer.start()
    _wait_for_event(eventlog, "writer_exclusive_enter")
    out = str(tmp_path / "r.out")
    reader = _SPAWN.Process(target=_w_reader_once, args=(str(index), out, _LIMIT))
    reader.start()
    _wait_for_event(eventlog, "reader_wait")
    release.set()
    _join([writer, reader])

    assert json.loads(Path(out).read_text(encoding="utf-8"))["v"] == 99  # reader saw the published value
    ev = _events(eventlog)
    exit_pos = _pos(ev, "writer_exclusive_exit")
    open_positions = [i for i, e in enumerate(ev) if e["event"] == "index_open"]
    assert open_positions, "a later reader opened before the writer released"
    assert min(open_positions) > exit_pos, "a later reader opened before the writer released"


def test_no_index_open_during_exclusive_phase(index: Path, tmp_path: Path, eventlog: str, release: Event) -> None:
    """Event-order oracle: no reader parses the index inside any exclusive window.

    The writer stays in its exclusive phase until all four readers have asked for the index; reconstructing the cross-
    process order from the event log shows whether any ``index_open`` fell between a writer's enter and exit.
    """
    writer = _SPAWN.Process(target=_w_writer_hold_intent, args=(str(index), str(tmp_path / "w.ready"), release))
    writer.start()
    _wait_for_event(eventlog, "writer_exclusive_enter")
    readers = [
        _SPAWN.Process(target=_w_reader_once, args=(str(index), str(tmp_path / f"r{i}"), _LIMIT)) for i in range(4)
    ]
    _start(readers)
    _wait_for_event(eventlog, "reader_wait", processes=4)
    release.set()
    _join([writer, *readers])

    saw_window, opened_inside = _exclusive_window_report(_events(eventlog))

    assert saw_window, "no exclusive window recorded"
    assert not opened_inside, "index opened during an exclusive phase"


def test_concurrent_readers_after_update(index: Path, tmp_path: Path) -> None:
    """Acquisition race: many readers acquire tokens concurrently and all succeed.

    Eight reader processes start together on an idle index; shared leases must never exclude each other.
    """
    outs = [str(tmp_path / f"r{i}.out") for i in range(8)]
    procs = [_SPAWN.Process(target=_w_reader_once, args=(str(index), out, _LIMIT)) for out in outs]
    _start(procs)
    _join(procs)

    assert [json.loads(Path(out).read_text(encoding="utf-8"))["v"] for out in outs] == [1] * 8


def test_competing_writers_serialize_without_lost_update(index: Path) -> None:
    """Three writers serialize under the gate; no increment is lost.

    Each writer reads, increments and publishes; without mutual exclusion two would read the same version and lose an
    update.
    """
    procs = [_SPAWN.Process(target=_w_writer_increment, args=(str(index), _LIMIT)) for _ in range(3)]
    _start(procs)
    _join(procs)
    with _rwgate.read_index(index, timeout=_LIMIT) as data:
        assert data["v"] == 1 + 3, "a concurrent writer's update was lost"


def test_writer_not_starved_under_reader_load(index: Path, tmp_path: Path) -> None:
    """Writer preference: a sustained reader stream does not starve the writer.

    Six processes keep reading until the writer has published, so the writer must get its lease under load that never
    pauses for it.
    """
    marker = str(tmp_path / "w.done")
    load = [_SPAWN.Process(target=_w_reader_loop, args=(str(index), marker)) for _ in range(6)]
    writer = _SPAWN.Process(target=_w_writer_marker, args=(str(index), marker, _LIMIT))
    _start([*load, writer])
    _join([writer, *load])
    assert Path(marker).exists(), "writer was starved by continuous readers"


# ── timeouts: never a stale read ─────────────────────────────────────────────
@pytest.mark.parametrize("contender_start_delay", [0.0, 2.0])
def test_reader_timeout_returns_busy_never_stale(
    index: Path, tmp_path: Path, release: Event, contender_start_delay: float
) -> None:
    """A reader hits IndexBusy while writer intent stays live, including delayed startup.

    A writer process holds intent until the test releases it; a reader with a 0.3s budget starts immediately or 2s late
    (longer than the former timed hold) and must report busy instead of reading a stale snapshot. After release the
    writer publishes and the new version is readable.
    """
    ready = str(tmp_path / "w.ready")
    holder = _SPAWN.Process(target=_w_writer_hold_intent, args=(str(index), ready, release))
    out = str(tmp_path / "r.out")
    reader = _SPAWN.Process(target=_w_reader_expect_busy, args=(str(index), out, 0.3))
    holder.start()
    assert _wait_file(ready), "writer never took intent"
    # Real time on purpose: a live holder's intent never expires by age. The state holds until ``release``.
    time.sleep(contender_start_delay)
    reader.start()
    _join([reader])
    still_holding = holder.is_alive()
    release.set()
    _join([holder])

    assert reader.exitcode == 0
    assert json.loads(Path(out).read_text(encoding="utf-8")) == {"busy": True}
    assert still_holding, "writer released before reader timeout"
    assert holder.exitcode == 0
    with _rwgate.read_index(index, timeout=_LIMIT) as data:
        assert data["v"] == 99, "writer did not publish after release"


@pytest.mark.parametrize("contender_start_delay", [0.0, 2.0])
def test_writer_drain_timeout_returns_busy(
    index: Path, tmp_path: Path, release: Event, contender_start_delay: float
) -> None:
    """A writer times out without mutation while a reader remains live through delayed startup.

    A reader process holds a lease until the test releases it; a writer with a 0.3s budget (immediately or 2s late) must
    raise IndexBusy and leave the published index unchanged.
    """
    ready = str(tmp_path / "r.ready")
    reader = _SPAWN.Process(target=_w_reader_hold, args=(str(index), ready, release))
    reader.start()
    assert _wait_file(ready), "reader never acquired"
    time.sleep(contender_start_delay)
    with pytest.raises(_rwgate.IndexBusy):
        _rwgate.write_index(index, lambda t: _rwgate.atomic_publish(t, b'{"v": 2}'), timeout=0.3)
    still_holding = reader.is_alive()
    release.set()
    _join([reader])

    assert still_holding, "reader released before writer timeout"
    assert reader.exitcode == 0
    with _rwgate.read_index(index, timeout=_LIMIT) as data:
        assert data["v"] == 1, "index was mutated despite drain timeout"


# ── crash recovery (liveness, never PID/age) ─────────────────────────────────
def test_dead_writer_intent_is_recovered(index: Path, tmp_path: Path) -> None:
    """A hard-killed writer's intent is reclaimed by the next writer via liveness.

    The victim is killed while holding intent (no cleanup runs); the next writer must detect the dead owner by liveness,
    not PID age, and publish.
    """
    ready = str(tmp_path / "w.ready")
    victim = _SPAWN.Process(target=_w_writer_hold_intent, args=(str(index), ready))
    victim.start()
    assert _wait_file(ready), "victim never took intent"
    victim.kill()  # SIGKILL on POSIX, TerminateProcess on Windows — no cleanup runs
    _join([victim])
    # next writer must recover the orphaned intent and publish
    _rwgate.write_index(index, lambda t: _rwgate.atomic_publish(t, b'{"v": 5}'), timeout=_LIMIT)
    with _rwgate.read_index(index, timeout=_LIMIT) as data:
        assert data["v"] == 5


def test_midwrite_crash_preserves_last_index(index: Path, tmp_path: Path) -> None:
    """A crash between temp write and publish preserves the last complete index.

    The victim leaves an orphan temp payload and dies before ``os.replace``; the published file must stay intact, and
    the next clean writer removes the orphan.
    """
    ready = str(tmp_path / "w.ready")
    victim = _SPAWN.Process(target=_w_writer_crash_midwrite, args=(str(index), ready))
    victim.start()
    assert _wait_file(ready), "victim never started build"
    victim.kill()  # SIGKILL on POSIX, TerminateProcess on Windows — no cleanup runs
    _join([victim])
    assert json.loads(index.read_text(encoding="utf-8"))["v"] == 1, "last complete index was corrupted"
    assert list(index.parent.glob(".idx.json.*.tmp")), "orphan temp expected before recovery"
    # a clean writer recovers: orphan temp removed, new index published
    _rwgate.write_index(index, lambda t: _rwgate.atomic_publish(t, b'{"v": 6}'), timeout=_LIMIT)
    assert json.loads(index.read_text(encoding="utf-8"))["v"] == 6
    assert not list(index.parent.glob(".idx.json.*.tmp")), "orphan temp not cleaned"


# ── same-process thread safety ───────────────────────────────────────────────
def test_same_process_reader_writer_no_false_stale(index: Path) -> None:
    """One thread's live reader token is never treated as stale by another thread.

    POSIX locks are per-process, so a thread-level writer must still wait for a same-process reader instead of
    reclaiming its token as dead.
    """
    order: list[str] = []
    hold_started, writer_waits = threading.Event(), threading.Event()

    def _record(name: str, fields: dict) -> None:
        """Keep the event order and report when the writer has taken intent."""
        order.append(name)
        if name == "writer_intent":
            writer_waits.set()

    _rwgate.set_instrument(_record)

    def _reader() -> None:
        """Hold a read lease until the writer has asked for the index."""
        with _rwgate.read_index(index, timeout=_LIMIT):
            hold_started.set()
            writer_waits.wait(_LIMIT)

    def _writer() -> None:
        """Attempt the competing write."""
        _rwgate.write_index(index, lambda t: _rwgate.atomic_publish(t, b'{"v": 2}'), timeout=_LIMIT)

    tr, tw = threading.Thread(target=_reader), threading.Thread(target=_writer)
    tr.start()
    assert hold_started.wait(_LIMIT), "reader never acquired"
    tw.start()
    tr.join(_LIMIT)
    tw.join(_LIMIT)
    assert order.index("reader_release") < order.index("writer_exclusive_enter")


# ── single registry handle discipline (POSIX trap) ───────────────────────────
@NO_FORK
def test_single_registry_handle_serializes_in_process(index: Path) -> None:
    """Nested/sequential same-process acquisitions never drop another holder's lock.

    Closing any descriptor on the registry file releases every POSIX lock on it, so the process must reuse one handle;
    the descriptor number must be stable across sequential acquisitions.
    """
    coord = index.parent / ".index-rw"
    reg = _rwgate._registry_for(coord)
    order: list[str] = []
    holding = threading.Event()
    release = threading.Event()

    def _holder() -> None:
        """Hold the registry mutex until the outer test releases it."""
        with reg.mutex(time.monotonic() + _LIMIT):
            order.append("a_in")
            holding.set()
            release.wait(_LIMIT)
            order.append("a_out")

    ta = threading.Thread(target=_holder)
    ta.start()
    assert holding.wait(_LIMIT)
    fd_before = reg._registry_fd()
    # a second thread's acquire must not proceed while A holds (bounded → IndexBusy)
    with pytest.raises(_rwgate.IndexBusy):
        with reg.mutex(time.monotonic() + 0.3):
            order.append("b_in")
    release.set()
    ta.join(_LIMIT)
    assert "b_in" not in order
    assert order == ["a_in", "a_out"]
    # sequential reacquire reuses the single per-process handle
    with reg.mutex(time.monotonic() + _LIMIT):
        pass
    assert reg._registry_fd() == fd_before, "registry handle was reopened (trap)"


# ── POSIX fork resets inherited coordination state ───────────────────────────
def _run_in_fork(child) -> int:
    """Run a callback in a forked child and return its normalized exit code."""
    pid = os.fork()
    if pid == 0:  # pragma: no cover - child branch
        code = 0
        try:
            child()
        except BaseException:
            code = 1
        os._exit(code)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


@NO_FORK
@IGNORE_RUNNER_THREAD_FORK_WARNING
def test_fork_idle_parent_child_operates(index: Path) -> None:
    """Child of an idle parent gets fresh handles and completes a full cycle.

    After ``fork`` the child must not reuse inherited coordination state; a full write then read in the child proves it.
    """

    def _child() -> None:
        """Exercise a complete write/read cycle in the forked child."""
        _rwgate.write_index(index, lambda t: _rwgate.atomic_publish(t, b'{"v": 3}'), timeout=_LIMIT)
        with _rwgate.read_index(index, timeout=_LIMIT) as data:
            assert data["v"] == 3

    assert _run_in_fork(_child) == 0


@NO_FORK
@IGNORE_RUNNER_THREAD_FORK_WARNING
def test_fork_reader_parent_child_sees_foreign_token(index: Path) -> None:
    """Child cannot steal the parent's live reader token; it must wait/IndexBusy.

    The parent holds a read lease across the fork; the child's writer must see a foreign live token and time out.
    """
    with _rwgate.read_index(index, timeout=_LIMIT):

        def _child() -> None:
            """Attempt a write while the parent reader token remains live."""
            # parent's reader token is foreign & live → writer drain must time out
            try:
                _rwgate.write_index(index, lambda t: None, timeout=0.4)
            except _rwgate.IndexBusy:
                return
            raise AssertionError("child drained a live parent reader")

        assert _run_in_fork(_child) == 0


@NO_FORK
@IGNORE_RUNNER_THREAD_FORK_WARNING
def test_fork_writer_intent_parent_child_blocked(index: Path, tmp_path: Path) -> None:
    """Child cannot inherit or steal the parent's live writer intent.

    The child is forked from inside the parent's build; its read must time out with IndexBusy because the intent belongs
    to the parent.
    """
    forked: dict[str, int] = {}

    def _build(target: Path) -> None:
        """Fork a reader during writer intent, then publish the test version."""

        def _child() -> None:
            """Attempt to read while the parent writer intent is live."""
            try:
                with _rwgate.read_index(index, timeout=0.4):
                    raise AssertionError("child read under live writer intent")
            except _rwgate.IndexBusy:
                return

        forked["code"] = _run_in_fork(_child)
        _rwgate.atomic_publish(target, b'{"v": 4}')

    _rwgate.write_index(index, _build, timeout=_LIMIT)
    assert forked["code"] == 0


@NO_FORK
@IGNORE_RUNNER_THREAD_FORK_WARNING
def test_fork_mutex_holder_parent_child_no_deadlock(index: Path) -> None:
    """Child forked while parent holds the registry mutex times out cleanly.

    A mutex inherited locked across ``fork`` must not deadlock the child; its bounded acquire reports IndexBusy.
    """
    coord = index.parent / ".index-rw"
    reg = _rwgate._registry_for(coord)
    with reg.mutex(time.monotonic() + _LIMIT):

        def _child() -> None:
            """Attempt a write while the parent holds the registry mutex."""
            try:
                _rwgate.write_index(index, lambda t: None, timeout=0.4)
            except _rwgate.IndexBusy:
                return
            raise AssertionError("child acquired mutex held by parent")

        assert _run_in_fork(_child) == 0


# ── read-only coordination root ──────────────────────────────────────────────
@pytest.mark.skipif(WIN, reason="POSIX permission bits — unreliable chmod on Windows")
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root bypasses mode bits")
def test_readonly_root_refused(readonly_root: Path) -> None:
    """An unwritable coordination root is refused, never read without a token.

    Reading an index whose lock directory cannot be written would mean reading without registering a lease, so the gate
    must raise ``CoordinationUnavailable`` instead.
    """
    with pytest.raises(_rwgate.CoordinationUnavailable):
        with _rwgate.read_index(readonly_root / "idx.json", timeout=1.0):
            pass


# ── release-path exception safety ──────────────────────────
@mock.patch.object(_rwgate, "_RELEASE_TIMEOUT", 0.2)
def test_build_failure_with_contended_release_propagates_and_recovers(index: Path) -> None:
    """Preserve build errors during contended release and intent cleanup.

    Forces the release-mutex reacquire to time out (a holder thread keeps the registry mutex through the writer's
    release window) while build_fn raises. The original exception must propagate (not IndexBusy), the writer's OS lock
    must still be dropped (no leak), and a later writer must reclaim the stale intent by liveness and publish.
    """
    coord = index.parent / ".index-rw"
    reg = _rwgate._registry_for(coord)
    writer_path = coord / "writer.json"

    build_started = threading.Event()
    holder_has_mutex = threading.Event()
    let_holder_release = threading.Event()
    seen: list[str] = []
    _rwgate.set_instrument(lambda name, fields: seen.append(name))

    def _hold_mutex() -> None:
        """Hold the registry mutex through the writer's degraded release path."""
        build_started.wait(3.0)  # writer has intent + is inside build
        with reg.mutex(time.monotonic() + _LIMIT):
            holder_has_mutex.set()
            let_holder_release.wait(3.0)  # keep the registry mutex through the release window

    def _build(target: Path) -> None:
        """Raise the original build failure after the holder takes the mutex."""
        build_started.set()
        assert holder_has_mutex.wait(3.0), "holder never took the registry mutex"
        raise RuntimeError("boom")

    holder = threading.Thread(target=_hold_mutex)
    holder.start()
    with pytest.raises(RuntimeError, match="boom"):  # original error, NOT masked by IndexBusy
        _rwgate.write_index(index, _build, timeout=_LIMIT)
    let_holder_release.set()
    holder.join(5.0)

    assert "writer_release_degraded" in seen, "release fallback path was not exercised"
    # OS lock was dropped under contention (no leak); a later writer reclaims + publishes.
    _rwgate.write_index(index, lambda t: _rwgate.atomic_publish(t, b'{"v": 7}'), timeout=_LIMIT)
    assert not writer_path.exists(), "writer intent leaked after recovery"
    with _rwgate.read_index(index, timeout=_LIMIT) as data:
        assert data["v"] == 7


# ── event-log append: Windows branch runs on every host (no OS skip) ─────────
@mock.patch.object(_rwgate.sys, "platform", "win32")
def test_append_event_line_win32_branch_writes_parseable_lines(tmp_path: Path) -> None:
    """The lock-guarded Windows append path emits whole, parseable JSON lines.

    Windows CRT ``_O_APPEND`` is seek-then-write, not atomic across processes; the guarded branch is the fix for torn
    event lines (JSONDecodeError "Extra data" in the order oracles). Simulate ``win32`` on every host — the branch only
    touches the portable ``_os_try_lock``/``_os_unlock`` seam, so no host-only API is missing on POSIX.
    """
    log = tmp_path / "ev.jsonl"
    for i in range(5):
        _rwgate._append_event_line(str(log), "probe", {"pid": os.getpid(), "seq": i})
    lines = log.read_text().splitlines()
    assert len(lines) == 5
    assert [json.loads(ln)["seq"] for ln in lines] == list(range(5))


@mock.patch.object(_rwgate.sys, "platform", "win32")
def test_append_event_line_win32_branch_spins_until_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A briefly contended log lock delays the append instead of tearing or dropping.

    First acquisition attempt is refused (simulated contention); the spin loop must retry and still land the complete
    event line.
    """
    attempts = {"n": 0}
    real_try = _rwgate._os_try_lock

    def _flaky_try(fd: int) -> bool:
        """Refuse the first lock attempt, then delegate to the real lock."""
        attempts["n"] += 1
        if attempts["n"] == 1:
            return False
        return real_try(fd)

    monkeypatch.setattr(_rwgate, "_os_try_lock", _flaky_try)
    log = tmp_path / "ev.jsonl"
    _rwgate._append_event_line(str(log), "probe", {"pid": os.getpid(), "seq": 0})
    assert attempts["n"] >= 2, "spin loop never retried the refused lock"
    assert json.loads(log.read_text().splitlines()[0])["event"] == "probe"
