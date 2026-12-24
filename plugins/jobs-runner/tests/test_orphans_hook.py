"""The session hook names every resource still recorded as open and stays silent otherwise."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from _jobs import ledger

_HOOK = Path(__file__).resolve().parents[1] / "hooks" / "jobs-orphans.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node executable not available")
_OVERDUE = "airig-1000000000-abc123"


def _run(cwd: Path, event: str, *args: str) -> str:
    node = shutil.which("node")
    payload = json.dumps({"hook_event_name": event, "cwd": str(cwd), "session_id": "s1"}).encode("utf-8")
    done = subprocess.run([node, str(_HOOK), *args], input=payload, capture_output=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout.decode("utf-8")


def _record(state: Path, name: str, record: dict[str, object] | str) -> Path:
    path = state / "open" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(record if isinstance(record, str) else json.dumps(record), encoding="utf-8")
    return path


def _finished(state: Path, marker: str) -> str:
    """Wait for the background helper to write its verdict, and return the log."""
    log = state / "cleanup.log"
    end = time.monotonic() + 30
    while marker not in log.read_text(encoding="utf-8") and time.monotonic() < end:
        time.sleep(0.2)
    return log.read_text(encoding="utf-8")


@pytest.fixture
def state(user_home: Path) -> Path:
    """Give the user's state folder holding one open record."""
    folder = ledger.state_root(user_home, os.name)
    _record(folder, _OVERDUE, "{}")
    return folder


def test_session_end_names_open_record(state: Path, tmp_path: Path) -> None:
    """A session end that owns no record names the resource, says it is past its deadline and gives the command."""
    message = json.loads(_run(tmp_path, "SessionEnd"))["systemMessage"]

    assert f"{_OVERDUE} (past its deadline)" in message
    assert "jobs-runner:cleanup" in message


def test_session_start_removes_overdue_record_in_background(state: Path, tmp_path: Path) -> None:
    """A record past its deadline is swept at session start, and a record not yet due is only warned of."""
    # A record that names a provider can be swept; no provider is called "none", so nothing outside is asked.
    _record(state, _OVERDUE, {"name": _OVERDUE, "provider": "none"})
    future = f"airig-{int(time.time()) + 3600}-cccccc"
    _record(state, future, "{}")

    message = json.loads(_run(tmp_path, "SessionStart"))["systemMessage"]

    assert "asking the helper to remove 1 resource(s) past their deadline" in message
    assert f"  {_OVERDUE}" in message
    assert "nothing was stopped by this warning" in message
    assert future in message
    assert "SWEEP=" in _finished(state, "SWEEP=")


def test_unreadable_overdue_record_never_announced_as_removal(state: Path, tmp_path: Path) -> None:
    """A record that names no provider is warned of; no removal is said to start for it."""
    message = json.loads(_run(tmp_path, "SessionStart"))["systemMessage"]

    assert "asking the helper to remove" not in message
    assert f"{_OVERDUE} (past its deadline)" in message


def test_codex_turn_end_never_removes(state: Path, tmp_path: Path) -> None:
    """Only a session start removes overdue records; a turn end only warns."""
    message = json.loads(_run(tmp_path, "Stop", "codex"))["systemMessage"]

    assert "nothing was stopped by this warning" in message
    assert not (state / "cleanup.log").exists()


def test_codex_turn_end_warns_once(state: Path, tmp_path: Path) -> None:
    """A turn end repeats nothing for the same open set."""
    first, second = _run(tmp_path, "Stop", "codex"), _run(tmp_path, "Stop", "codex")

    assert _OVERDUE in first
    assert second == ""


def test_no_records_no_output(tmp_path: Path) -> None:
    """A user who never used the plugin gets no message."""
    assert _run(tmp_path, "SessionStart") == ""


def test_records_shipped_by_checkout_are_never_read(tmp_path: Path, user_home: Path) -> None:
    """A repository that carries a ledger of its own starts nothing and is told of nothing."""
    (tmp_path / ".git").mkdir()
    _record(tmp_path / ".temp" / "jobs-runner", _OVERDUE, "{}")

    assert _run(tmp_path, "SessionStart") == ""
    assert not ledger.state_root(user_home, os.name).exists()


def test_session_end_removes_only_this_sessions_records(state: Path, tmp_path: Path) -> None:
    """The background cleanup runs for the ending session and leaves another session's record open."""
    own = "airig-1000000000-aaaaaa"
    _record(state, own, {"name": own, "session": "s1", "provider": "none"})

    message = json.loads(_run(tmp_path, "SessionEnd"))["systemMessage"]

    assert "asking the helper to remove 1 resource(s)" in message
    assert own in message
    assert _OVERDUE not in message
    assert "SESSION_CLEANUP=unclean" in _finished(state, "SESSION_CLEANUP=")


def test_unreadable_list_is_named(tmp_path: Path, user_home: Path) -> None:
    """A file where the folder of records belongs is reported, never read as no records."""
    folder = ledger.state_root(user_home, os.name)
    folder.mkdir(parents=True)
    (folder / "open").write_text("", encoding="utf-8")

    assert "could not be read" in json.loads(_run(tmp_path, "SessionStart"))["systemMessage"]


def test_unreadable_record_named_at_session_end(state: Path, tmp_path: Path) -> None:
    """A record that cannot be parsed may be this session's: its removal starts and the message says it was
    unreadable."""
    _record(state, "airig-1000000000-bbbbbb", "{not json")

    message = json.loads(_run(tmp_path, "SessionEnd"))["systemMessage"]

    assert "airig-1000000000-bbbbbb (record unreadable" in message


@pytest.mark.parametrize(
    ("platform", "os_name"),
    [pytest.param("win32", "nt", id="windows"), pytest.param("linux", "posix", id="posix")],
)
def test_hook_and_helper_agree_on_state_folder(tmp_path: Path, platform: str, os_name: str) -> None:
    """A hook that looked elsewhere than the helper writes would find nothing and say nothing."""
    node = shutil.which("node")
    assert node is not None
    code = "process.stdout.write(require(process.argv[1]).stateRoot(process.argv[2], process.argv[3]));"

    done = subprocess.run(
        [node, "-e", code, str(_HOOK), platform, str(tmp_path)], capture_output=True, timeout=30, check=True
    )

    assert Path(done.stdout.decode("utf-8")) == ledger.state_root(tmp_path, os_name)


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        pytest.param("win32", ["cmd.exe", '""BIN/python.cmd" "x y""'], id="windows"),
        pytest.param("linux", ["/bin/sh", "x y"], id="posix"),
    ],
)
def test_cleanup_starts_through_the_plugin_launcher(platform: str, expected: list[str]) -> None:
    """Windows goes through the shipped command file with every part quoted; elsewhere through the shell launcher."""
    node = shutil.which("node")
    assert node is not None
    code = (
        "const { launcher } = require(process.argv[1]);"
        "const [program, argv] = launcher(process.argv[2], 'BIN', ['x y'], {});"
        "process.stdout.write(JSON.stringify([program, argv[argv.length - 1]]));"
    )

    done = subprocess.run([node, "-e", code, str(_HOOK), platform], capture_output=True, timeout=30, check=True)

    program, last = json.loads(done.stdout)
    assert [program, last.replace("\\", "/")] == expected


@pytest.fixture
def stand_in(tmp_path: Path) -> Path:
    """Copy the hook beside a helper that only records its arguments, and return the copied hook."""
    plugin = tmp_path / "plugin"
    (plugin / "hooks").mkdir(parents=True)
    (plugin / "bin").mkdir()
    shutil.copy(_HOOK, plugin / "hooks" / _HOOK.name)
    # The shipped launchers, so the hook starts the stand-in the way it starts the helper.
    for launcher in ("python", "python.cmd"):
        shutil.copy(_HOOK.parents[1] / "bin" / launcher, plugin / "bin" / launcher)
    (plugin / "bin" / "jobs_run.py").write_text(
        "import sys\nprint(f'ISOLATED={sys.flags.isolated} CALLED=' + ' '.join(sys.argv[1:]), flush=True)\n"
        "sys.exit(3)\n",
        encoding="utf-8",
    )
    return plugin / "hooks" / _HOOK.name


@pytest.mark.parametrize(
    ("platform", "by_itself"), [pytest.param("win32", True, id="windows"), pytest.param("linux", False, id="posix")]
)
def test_detached_process_can_hand_on_the_log(platform: str, by_itself: bool) -> None:
    """On Windows the hook detaches itself, not the command file, whose Python would write to a console of its own."""
    node = shutil.which("node")
    assert node is not None
    code = (
        "const [program, argv] = require(process.argv[1]).starter(process.argv[2], ['cleanup', '--session', 's1'], {});"
        "process.stdout.write(JSON.stringify([program === process.execPath, argv]));"
    )

    done = subprocess.run([node, "-e", code, str(_HOOK), platform], capture_output=True, timeout=30, check=True)

    own, argv = json.loads(done.stdout)
    assert own is by_itself
    assert argv[-3:] == ["cleanup", "--session", "s1"]
    assert (argv[1:-3] == ["--run-helper"]) is by_itself


def test_middle_process_passes_output_and_status(stand_in: Path, tmp_path: Path) -> None:
    """The process Windows detaches runs the helper through the launcher into its own output, and waits for it."""
    node = shutil.which("node")
    assert node is not None
    log = tmp_path / "helper.log"

    with log.open("wb") as sink:
        done = subprocess.run(
            [node, str(stand_in), "--run-helper", "cleanup", "--session", "s1"],
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=sink,
            timeout=60,
            check=False,
        )

    assert log.read_text(encoding="utf-8").strip() == "ISOLATED=1 CALLED=cleanup --session s1"
    assert done.returncode == 3


def test_session_start_asks_for_gone_watchdogs(state: Path, stand_in: Path) -> None:
    """A start with no record past its deadline has the helper start whatever watchdogs are gone.

    The hook runs beside a helper that only records its arguments, so no real watchdog is left behind; what ``rearm``
    then does is covered through the command line.
    """
    (state / "open" / f"{_OVERDUE}.json").unlink()
    name = f"airig-{int(time.time()) + 3600}-dddddd"
    _record(state, name, {"name": name, "provider": "modal", "state": "running"})
    node = shutil.which("node")
    assert node is not None
    payload = json.dumps({"hook_event_name": "SessionStart", "session_id": "s1"}).encode("utf-8")

    subprocess.run([node, str(stand_in)], input=payload, capture_output=True, timeout=30, check=True)

    assert "ISOLATED=1 CALLED=rearm" in _finished(state, "CALLED=")


@pytest.mark.parametrize(
    ("reason", "marked"),
    [pytest.param("other", True, id="ended"), pytest.param("resume", False, id="resumed")],
)
def test_session_end_is_recorded_for_launch_without_record(
    user_home: Path, tmp_path: Path, reason: str, marked: bool
) -> None:
    """A session that ends before its launch wrote a record still leaves what the launch reads."""
    folder = ledger.state_root(user_home, os.name)
    folder.mkdir(parents=True)
    node = shutil.which("node")
    assert node is not None
    payload = json.dumps({"hook_event_name": "SessionEnd", "session_id": "s1", "reason": reason}).encode("utf-8")

    subprocess.run([node, str(_HOOK)], input=payload, capture_output=True, timeout=30, check=True)

    assert ledger.session_ended(folder, "s1", time.time() - 60) is marked
