"""Exercise the shipped store with an isolated home and checkout."""

import hashlib
import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Event

import pytest
import session_store
from _hook_env import _symlinks_supported
from _limits import HANG_LIMIT
from project_state_dir import project_state_dir

SCRIPT = Path(__file__).resolve().parents[3] / "bin" / "session_store.py"
SYMLINKS = pytest.mark.skipif(not _symlinks_supported(), reason="requires permission to create symlinks")


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set up project-local staging and a separate Claude config home."""
    root = tmp_path.resolve()
    project = root / "checkout"
    (project / ".temp" / "state").mkdir(parents=True)
    (project / ".git").write_bytes(b"not a gitdir: \xff")
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("USERPROFILE", str(root))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root / "config"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    return project


def _run(project: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Invoke the script with the same isolated interpreter option as the skills."""
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args], cwd=project, capture_output=True, timeout=HANG_LIMIT
    )


def test_path_and_missing_reads_leave_home_unchanged(checkout: Path) -> None:
    """Resolve the same path as the hooks without creating it or using legacy state."""
    legacy = checkout / ".claude" / "state" / "session"
    legacy.mkdir(parents=True)
    (legacy / "LATEST").write_bytes(b"legacy")
    path = _run(checkout, "path")
    assert path.returncode == 0, path.stderr
    assert Path(path.stdout.decode().strip()) == project_state_dir(checkout)
    missing = _run(checkout, "get", "session/LATEST")
    assert (missing.returncode, missing.stdout, missing.stderr) == (1, b"", b"")
    listing = _run(checkout, "list", "session/")
    assert (listing.returncode, listing.stdout, listing.stderr) == (0, b"", b"")
    assert not project_state_dir(checkout).exists()
    assert (legacy / "LATEST").read_bytes() == b"legacy"


def test_put_get_list_remove(checkout: Path) -> None:
    """Keep exact bytes, scope listings, and remove only the chosen handover."""
    staged = checkout / ".temp" / "state" / "handover"
    content = b"---\r\nslug: demo\r\n---\r\n\xff"
    staged.write_bytes(content)
    put = _run(checkout, "put", "session/demo.md", "--from", str(staged.relative_to(checkout)))
    assert put.returncode == 0, put.stderr
    assert not staged.exists()
    store = project_state_dir(checkout)
    (store / "session" / "nested").mkdir()
    (store / "session" / "nested" / "ignore.md").touch()
    (store / "session" / "untargeted.txt").touch()
    (store / "session" / "LATEST").write_bytes(b"pending")
    (store / "session-context.md").touch()
    (store / "develop-review-state.md").touch()
    assert _run(checkout, "get", "session/demo.md").stdout == content
    assert _run(checkout, "list", "session/").stdout == b"session/LATEST\nsession/demo.md\n"
    assert _run(checkout, "list", "session/d").stdout == b"session/demo.md\n"
    assert _run(checkout, "list", "").stdout == b"develop-review-state.md\n"
    assert _run(checkout, "remove", "session/LATEST").returncode != 0
    assert _run(checkout, "remove", "session/demo.md").returncode == 0
    assert _run(checkout, "remove", "develop-review-state.md").returncode == 0
    assert not (store / "session" / "demo.md").exists()
    assert not (store / "develop-review-state.md").exists()
    assert (store / "session" / "LATEST").read_bytes() == b"pending"


def test_append_consumes_stage_and_terminates_each_record(checkout: Path) -> None:
    """Append one LF-terminated record without replacing the existing log."""
    staged = checkout / ".temp" / "state" / "drop"
    staged.write_bytes(b'{"item":"first"}')
    first = _run(checkout, "append", "session/dropped.jsonl", "--from", str(staged))
    assert first.returncode == 0, first.stderr
    assert not staged.exists()
    staged.write_bytes(b'{"item":"second"}\r\n')
    second = _run(checkout, "append", "session/dropped.jsonl", "--from", str(staged))
    assert second.returncode == 0, second.stderr
    assert not staged.exists()
    log = project_state_dir(checkout) / "session" / "dropped.jsonl"
    assert log.read_bytes() == b'{"item":"first"}\n{"item":"second"}\n'


def test_put_resolves_relative_stage_from_checkout(checkout: Path) -> None:
    """The skill's project-relative staged path keeps working from a subdirectory."""
    nested = checkout / "nested"
    nested.mkdir()
    staged = checkout / ".temp" / "state" / "handover"
    staged.write_bytes(b"staged")
    result = _run(nested, "put", "session/demo.md", "--from", ".temp/state/handover")
    assert result.returncode == 0, result.stderr
    assert (project_state_dir(checkout) / "session" / "demo.md").read_bytes() == b"staged"


def test_remove_refuses_parked_case_alias(checkout: Path) -> None:
    """The handover removal path cannot remove the reserved parked-items file."""
    parked = project_state_dir(checkout) / "session" / "PARKED.md"
    parked.parent.mkdir(parents=True)
    parked.write_bytes(b"open item")
    assert _run(checkout, "remove", "session/parked.md").returncode != 0
    assert parked.read_bytes() == b"open item"


@pytest.mark.parametrize("data", [pytest.param(b"", id="empty"), pytest.param(b"one\ntwo\n", id="multiple-lines")])
def test_append_refuses_stage_without_one_record(checkout: Path, data: bytes) -> None:
    """Reject an empty or multi-line stage before opening the destination."""
    staged = checkout / ".temp" / "state" / "drop"
    staged.write_bytes(data)
    assert _run(checkout, "append", "session/dropped.jsonl", "--from", str(staged)).returncode != 0
    assert staged.read_bytes() == data
    assert not project_state_dir(checkout).exists()


@pytest.mark.parametrize(
    "name", ["../escape", "session/../escape", "session/A.md", "session/a.md:stream", "session/a/b.md"]
)
def test_put_refuses_names_outside_allowlist(checkout: Path, name: str) -> None:
    """Reject noncanonical or unrecognized names before consuming the stage."""
    staged = checkout / ".temp" / "state" / "handover"
    staged.write_bytes(b"saved")
    result = _run(checkout, "put", name, "--from", str(staged))
    assert result.returncode != 0
    assert staged.read_bytes() == b"saved"
    assert not project_state_dir(checkout).exists()


def test_put_refuses_outside_stage_and_directory_destination(checkout: Path) -> None:
    """Keep an out-of-scope source and refuse a directory in place of a state file."""
    outside = checkout / "original"
    outside.write_bytes(b"original")
    assert _run(checkout, "put", "session/demo.md", "--from", str(outside)).returncode != 0
    assert outside.read_bytes() == b"original"
    assert not project_state_dir(checkout).exists()
    destination = project_state_dir(checkout) / "session" / "demo.md"
    destination.mkdir(parents=True)
    staged = checkout / ".temp" / "state" / "handover"
    staged.write_bytes(b"staged")
    assert _run(checkout, "put", "session/demo.md", "--from", str(staged)).returncode != 0
    assert destination.is_dir()
    assert staged.read_bytes() == b"staged"


def test_put_refuses_config_under_checkout_state(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A config home inside the checkout's legacy state folder is refused, exactly as the hooks refuse it."""
    config = checkout / ".claude" / "state" / "alternate-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    staged = checkout / ".temp" / "state" / "handover"
    staged.write_bytes(b"staged")
    assert _run(checkout, "put", "session/demo.md", "--from", str(staged)).returncode != 0
    assert staged.read_bytes() == b"staged"
    assert not config.exists()


@pytest.mark.parametrize("home", ["config-in-checkout", "checkout-claude"])
def test_store_accepts_the_config_homes_the_hooks_accept(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, home: str
) -> None:
    """A config home beside or equal to the checkout's own .claude folder holds the store like any other."""
    config = checkout / "alternate-config" if home == "config-in-checkout" else checkout / ".claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    staged = checkout / ".temp" / "state" / "handover"
    staged.write_bytes(b"staged")
    assert _run(checkout, "put", "session/demo.md", "--from", str(staged)).returncode == 0
    assert _run(checkout, "get", "session/demo.md").stdout == b"staged"
    assert not staged.exists()


@SYMLINKS
def test_store_accepts_a_symlinked_config_home(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Links above the store are the user's own layout; only links below the config home are refused."""
    real = checkout.parent / "real-config"
    real.mkdir()
    link = checkout.parent / "linked-config"
    link.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(link))
    staged = checkout / ".temp" / "state" / "handover"
    staged.write_bytes(b"staged")
    assert _run(checkout, "put", "session/demo.md", "--from", str(staged)).returncode == 0
    assert _run(checkout, "list", "session/").stdout == b"session/demo.md\n"


def _link_surface(checkout: Path, surface: str) -> tuple[Path, Path]:
    """Build a linked state or staging component alongside an external target."""
    state = project_state_dir(checkout) / "session"
    stage = checkout / ".temp" / "state"
    outside = checkout.parent / "outside"
    outside.mkdir()
    (outside / "demo.md").write_bytes(b"outside")
    (stage / "handover").write_bytes(b"original stage")
    state.parent.mkdir(parents=True)
    if surface == "state-directory":
        state.symlink_to(outside, target_is_directory=True)
    elif surface == "state-file":
        state.mkdir()
        (state / "demo.md").symlink_to(outside / "demo.md")
    elif surface == "stage-directory":
        stage.rename(stage.with_name("stage-backup"))
        stage.symlink_to(outside, target_is_directory=True)
        (outside / "handover").write_bytes(b"external stage")
    else:
        (stage / "handover").unlink()
        (stage / "handover").symlink_to(outside / "demo.md")
    return stage / "handover", outside / "demo.md"


@SYMLINKS
@pytest.mark.parametrize("surface", ["state-directory", "state-file", "stage-directory", "stage-file"])
def test_put_refuses_linked_source_or_destination(checkout: Path, surface: str) -> None:
    """A linked source or state component cannot redirect a write or consume its input."""
    staged, target = _link_surface(checkout, surface)
    before = staged.read_bytes()
    assert _run(checkout, "put", "session/demo.md", "--from", str(staged)).returncode != 0
    assert staged.read_bytes() == before
    assert target.read_bytes() == b"outside"


@pytest.mark.skipif(os.name == "nt", reason="Windows does not expose POSIX permission bits")
def test_put_creates_private_state(checkout: Path) -> None:
    """Use owner-only POSIX access bits when creating state."""
    staged = checkout / ".temp" / "state" / "handover"
    staged.write_bytes(b"staged")
    result = _run(checkout, "put", "session/demo.md", "--from", str(staged))
    assert result.returncode == 0, result.stderr
    directory = project_state_dir(checkout) / "session"
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "demo.md").stat().st_mode) == 0o600


def _stage(project: Path, name: str, data: bytes) -> str:
    """Stage ``data`` under the checkout's .temp/state and return its checkout-relative path."""
    staged = project / ".temp" / "state" / name
    staged.write_bytes(data)
    return str(staged.relative_to(project))


def test_create_only_put_never_replaces_a_stored_handover(checkout: Path) -> None:
    """A handover stored by another session since the caller looked survives a create-only put."""
    first = _run(
        checkout, "put", "session/demo.md", "--create-only", "--from", _stage(checkout, "one", b"created: 1\n")
    )
    assert first.returncode == 0, first.stderr
    second = _run(
        checkout, "put", "session/demo.md", "--create-only", "--from", _stage(checkout, "two", b"created: 2\n")
    )
    assert second.returncode == 1
    assert b"already exists" in second.stderr
    assert _run(checkout, "get", "session/demo.md").stdout == b"created: 1\n"
    assert (checkout / ".temp" / "state" / "two").exists()


def test_replace_created_put_checks_the_stamp_at_the_write(checkout: Path) -> None:
    """An approved overwrite replaces only the handover carrying the approved created stamp."""
    stored = _run(checkout, "put", "session/demo.md", "--from", _stage(checkout, "one", b"created: 1\nold\n"))
    assert stored.returncode == 0, stored.stderr
    stale = _run(
        checkout, "put", "session/demo.md", "--replace-created", "0", "--from", _stage(checkout, "two", b"created: 2\n")
    )
    assert stale.returncode == 1
    assert b"changed since approval" in stale.stderr
    assert _run(checkout, "get", "session/demo.md").stdout == b"created: 1\nold\n"
    approved = _run(
        checkout,
        "put",
        "session/demo.md",
        "--replace-created",
        "1",
        "--from",
        _stage(checkout, "three", b"created: 3\n"),
    )
    assert approved.returncode == 0, approved.stderr
    assert _run(checkout, "get", "session/demo.md").stdout == b"created: 3\n"


def test_replace_created_put_refuses_a_missing_handover(checkout: Path) -> None:
    """An approved overwrite of a handover that no longer exists writes nothing."""
    done = _run(
        checkout, "put", "session/demo.md", "--replace-created", "1", "--from", _stage(checkout, "one", b"created: 1\n")
    )
    assert done.returncode == 1
    assert b"no stored handover" in done.stderr


@pytest.mark.parametrize(
    "stored",
    [pytest.param(b"read\nplus another item\n", id="changed"), pytest.param(None, id="missing")],
)
def test_if_sha256_put_refuses_entry_changed_since_read(checkout: Path, stored: bytes | None) -> None:
    """A write-back made from older bytes leaves the store and its own stage untouched."""
    entry = project_state_dir(checkout) / "session" / "PARKED.md"
    if stored is not None:
        entry.parent.mkdir(parents=True)
        entry.write_bytes(stored)
    digest = hashlib.sha256(b"read\n").hexdigest()
    staged = _stage(checkout, "parked", b"rewritten\n")
    result = _run(checkout, "put", "session/PARKED.md", "--if-sha256", digest, "--from", staged)
    assert result.returncode == 1
    assert b"changed since inspection, nothing written: PARKED.md" in result.stderr
    assert (entry.read_bytes() if entry.exists() else None) == stored
    assert (checkout / staged).read_bytes() == b"rewritten\n"


def test_if_sha256_put_replaces_bytes_of_read(checkout: Path) -> None:
    """The digest line of a read authorizes the write-back of the text read with it."""
    first = _run(checkout, "put", "session/PARKED.md", "--from", _stage(checkout, "one", b"read\r\n\xff"))
    assert first.returncode == 0, first.stderr
    digest = _run(checkout, "get", "session/PARKED.md", "--with-sha256").stdout.split(b"\n", 1)[0].decode()
    staged = _stage(checkout, "two", b"rewritten\n")
    result = _run(checkout, "put", "session/PARKED.md", "--if-sha256", digest, "--from", staged)
    assert result.returncode == 0, result.stderr
    assert _run(checkout, "get", "session/PARKED.md").stdout == b"rewritten\n"
    assert not (checkout / staged).exists()


@pytest.mark.parametrize(
    ("guard", "refusal"),
    [
        pytest.param({"replace_created": "old"}, "changed since approval", id="approved-stamp"),
        pytest.param(
            {"if_sha256": hashlib.sha256(b"created: old\n").hexdigest()}, "changed since inspection", id="read-digest"
        ),
    ],
)
def test_concurrent_replacements_consume_approval_once(tmp_path, monkeypatch, guard, refusal):
    """Hold the first writer after its guarded read while another writer attempts the same replacement.

    The first writer goes on only after the second has asked for the lock. The short wait after that can only run out
    while the lock works; it gives a second writer that got past the lock the chance to publish and fail the test.
    """
    path = tmp_path / "demo.md"
    path.write_bytes(b"created: old\n")
    read_stored = session_store._read
    lock = session_store._mutation_lock
    first_read = Event()
    second_asks = Event()
    second_done = Event()

    @contextmanager
    def reported_lock(directory):
        """Report the second writer's lock request, then take the real lock."""
        if first_read.is_set():
            second_asks.set()
        with lock(directory):
            yield

    def pause_first(target, expected):
        """Let an unguarded competitor publish before the first writer resumes."""
        stored = read_stored(target, expected)
        if not first_read.is_set():
            first_read.set()
            assert second_asks.wait(timeout=HANG_LIMIT)
            second_done.wait(timeout=1)
        return stored

    monkeypatch.setattr(session_store, "_mutation_lock", reported_lock)
    monkeypatch.setattr(session_store, "_read", pause_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(session_store._put, path, b"created: first\n", **guard)
        assert first_read.wait(timeout=HANG_LIMIT)
        second = pool.submit(session_store._put, path, b"created: second\n", **guard)
        second.add_done_callback(lambda future: second_done.set())
        first.result()
        with pytest.raises(ValueError, match=refusal):
            second.result()
    assert path.read_bytes() == b"created: first\n"


def test_create_only_readable_before_cleanup(tmp_path, monkeypatch):
    """Publication must leave a single readable link even when cleanup never runs."""
    path = tmp_path / "demo.md"
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", lambda *args, **kwargs: None)
        session_store._put(path, b"created: now\n", create_only=True)
    assert session_store._read(path, session_store._file_stat(path)) == b"created: now\n"
    assert not list(tmp_path.glob(".state-*"))


@pytest.mark.parametrize("data", [b"no metadata\n", b"created:   \n"])
def test_empty_approval_never_replaces_unstamped_handover(tmp_path, data):
    """A missing or blank creation stamp cannot authorize replacement."""
    path = tmp_path / "demo.md"
    path.write_bytes(data)
    with pytest.raises(ValueError, match="changed since approval"):
        session_store._put(path, b"replacement", replace_created="")
    assert path.read_bytes() == data
