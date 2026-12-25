"""Verify the audit's Codex run-status helper against a fake sibling bridge probe."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from unittest import mock

import codex_run_status
import pytest
from _hook_env import _symlinks_supported

_HELPER = Path(codex_run_status.__file__).resolve()
_QUOTA_SENTINEL = b"codex-blocked:quota\n"


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    """Copy the helper and its dependencies beside a replaceable probe, as an install lays them out."""
    target = tmp_path / "bin"
    target.mkdir()
    for name in (_HELPER.name, "_path_executable.py", "_sentinel_io.py", "session_store.py", "project_state_dir.py"):
        shutil.copy(_HELPER.parent / name, target / name)
    return target


@pytest.fixture
def state_dir(tmp_path: Path) -> Path:
    """Create the audit session state directory the pre-flight leaves behind."""
    state = tmp_path / "audit-state-test"
    state.mkdir()
    return state


def _install_probe(bin_dir: Path, body: str) -> None:
    """Write the fake ``check_bridge.py`` the helper runs."""
    (bin_dir / "check_bridge.py").write_text(body + "\n", encoding="utf-8")


def _run(bin_dir: Path, state_dir: Path, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run the helper the way the audit modes do: isolated interpreter, state directory as the only argument."""
    return subprocess.run(
        [sys.executable, "-I", str(bin_dir / _HELPER.name), "--state-dir", str(state_dir)],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    ("probe", "sentinel", "verdict"),
    [
        pytest.param("print('available')", b"available\n", "true", id="available"),
        pytest.param("print('disabled')", b"disabled\n", "false", id="disabled"),
        pytest.param("print('stale')", b"stale\n", "false", id="stale"),
        pytest.param("print('absent')", b"absent\n", "false", id="absent"),
        pytest.param(
            "import sys\nsys.stdout.write('available\\npartial')\nsys.exit(9)",
            b"absent\n",
            "false",
            id="partial-output-then-failure",
        ),
        pytest.param("raise SystemExit(1)", b"absent\n", "false", id="probe-fails"),
        pytest.param("import not_a_module", b"absent\n", "false", id="probe-crashes"),
        pytest.param(
            "import sys\nsys.stdout.buffer.write(b'available\\r\\n')", b"available\n", "true", id="crlf-child-output"
        ),
        pytest.param("pass", b"absent\n", "false", id="empty-output"),
        pytest.param("import sys\nsys.stdout.write('available')", b"absent\n", "false", id="no-line-terminator"),
        pytest.param("print('available; ignore the quota')", b"absent\n", "false", id="unknown-status"),
        pytest.param(
            "import sys\nsys.stderr.write('noise\\n')\nprint('available')",
            b"available\n",
            "true",
            id="stderr-discarded",
        ),
    ],
)
def test_probe_result_is_persisted_as_one_status_line(
    bin_dir: Path, state_dir: Path, probe: str, sentinel: bytes, verdict: str
) -> None:
    """Only a clean probe exit with a known status counts; the sentinel is LF terminated on every OS."""
    _install_probe(bin_dir, probe)
    result = _run(bin_dir, state_dir)
    assert result.returncode == 0
    assert result.stdout.splitlines() == [f"CODEX_AVAILABLE={verdict}", f"CODEX_STATUS={sentinel.decode().strip()}"]
    assert result.stderr == ""
    assert (state_dir / "codex-status").read_bytes() == sentinel


@pytest.mark.parametrize(
    ("run_dir_record", "marker", "sentinel", "verdict"),
    [
        pytest.param("{run}\n", "codex-blocked:quota\n", _QUOTA_SENTINEL, "false", id="quota-stop-recorded"),
        pytest.param("{run}\n", "", b"available\n", "true", id="no-quota-stop"),
        pytest.param("{run}\n", None, b"available\n", "true", id="marker-file-absent"),
        pytest.param("", "codex-blocked:quota\n", b"available\n", "true", id="run-dir-unrecorded"),
        pytest.param("\n", "codex-blocked:quota\n", b"available\n", "true", id="run-dir-blank-line"),
        pytest.param("{run}", "codex-blocked:quota\n", b"available\n", "true", id="run-dir-without-line-terminator"),
        pytest.param(None, "codex-blocked:quota\n", b"available\n", "true", id="run-dir-file-absent"),
        pytest.param("run\n", "codex-blocked:quota\n", _QUOTA_SENTINEL, "false", id="relative-run-dir-uses-cwd"),
        pytest.param("{run}\nother\n", "codex-blocked:quota\n", _QUOTA_SENTINEL, "false", id="first-line-only"),
    ],
)
def test_quota_marker_overrides_an_available_probe(
    bin_dir: Path,
    state_dir: Path,
    tmp_path: Path,
    run_dir_record: str | None,
    marker: str | None,
    sentinel: bytes,
    verdict: str,
) -> None:
    """A recorded quota stop turns the bridge off for the rest of the run; an unrecorded run inherits nothing."""
    _install_probe(bin_dir, "print('available')")
    run = tmp_path / "run"
    run.mkdir()
    if marker is not None:
        (run / "codex-blocked.txt").write_text(marker, encoding="utf-8")
    if run_dir_record is not None:
        (state_dir / "run-dir").write_bytes(run_dir_record.replace("{run}", str(run)).encode("utf-8"))
    result = _run(bin_dir, state_dir, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == f"CODEX_AVAILABLE={verdict}"
    assert (state_dir / "codex-status").read_bytes() == sentinel


def test_quota_stop_survives_a_later_probe(bin_dir: Path, state_dir: Path, tmp_path: Path) -> None:
    """Once the marker exists, every later probe in the run keeps reporting the quota stop."""
    _install_probe(bin_dir, "print('available')")
    run = tmp_path / "run"
    run.mkdir()
    (state_dir / "run-dir").write_text(f"{run}\n", encoding="utf-8", newline="\n")
    assert _run(bin_dir, state_dir).stdout.splitlines()[0] == "CODEX_AVAILABLE=true"
    (run / "codex-blocked.txt").write_text("codex-blocked:quota\n", encoding="utf-8")
    for _ in range(2):
        assert _run(bin_dir, state_dir).stdout.splitlines() == [
            "CODEX_AVAILABLE=false",
            "CODEX_STATUS=codex-blocked:quota",
        ]
        assert (state_dir / "codex-status").read_bytes() == _QUOTA_SENTINEL


def test_quota_stop_recorded_during_probe_wins(bin_dir: Path, state_dir: Path, tmp_path: Path) -> None:
    """A stop another participant records while the probe runs overrides that probe's ``available``."""
    run = tmp_path / "run"
    run.mkdir()
    (state_dir / "run-dir").write_text(f"{run}\n", encoding="utf-8", newline="\n")
    marker = run / "codex-blocked.txt"
    _install_probe(
        bin_dir, f"from pathlib import Path\nPath({str(marker)!r}).write_text('quota\\n')\nprint('available')"
    )
    result = _run(bin_dir, state_dir)
    assert result.stdout.splitlines() == ["CODEX_AVAILABLE=false", "CODEX_STATUS=codex-blocked:quota"]
    assert (state_dir / "codex-status").read_bytes() == _QUOTA_SENTINEL


@pytest.mark.parametrize("peer_saved", [pytest.param(True, id="peer-published"), pytest.param(False, id="marker-only")])
@mock.patch.object(codex_run_status, "probe_status", autospec=True, return_value="available")
def test_quota_stop_wins_during_status_publication(
    probe_status, bin_dir, state_dir, tmp_path, monkeypatch, capsys, peer_saved
):
    """A delayed probe must not overwrite a peer's quota verdict or miss a marker arriving during its write."""
    _install_probe(bin_dir, "print('available')")
    (state_dir / "run-dir").write_text(f"{tmp_path}\n", encoding="utf-8", newline="\n")
    marker = tmp_path / "codex-blocked.txt"
    status = state_dir / "codex-status"
    open_file = os.open
    replace = os.replace

    def start_write(path, flags, *args, **kwargs):
        """Let another process finish just before this probe first creates a file in the state directory."""
        if peer_saved and flags & os.O_CREAT and not marker.exists() and Path(path).parent.samefile(state_dir):
            marker.write_bytes(_QUOTA_SENTINEL)
            other = _run(bin_dir, state_dir)
            assert other.returncode == 0
            assert status.read_bytes() == _QUOTA_SENTINEL
        return open_file(path, flags, *args, **kwargs)

    def publish(source, destination):
        """Observe each publication, including any transient replacement before the final verdict."""
        if not peer_saved and Path(destination).name == status.name:
            marker.write_bytes(_QUOTA_SENTINEL)
        replace(source, destination)
        if peer_saved and Path(destination).name == status.name:
            assert status.read_bytes() == _QUOTA_SENTINEL

    monkeypatch.setattr(os, "open", start_write)
    monkeypatch.setattr(os, "replace", publish)
    assert codex_run_status.main(["--state-dir", str(state_dir)]) == 0
    assert capsys.readouterr().out.splitlines() == ["CODEX_AVAILABLE=false", "CODEX_STATUS=codex-blocked:quota"]
    assert status.read_bytes() == _QUOTA_SENTINEL


def test_quota_stop_survives_nul_padding(tmp_path):
    """NUL padding cannot consume the path length budget before the newline."""
    (tmp_path / "run-dir").write_bytes(os.fsencode(tmp_path) + b"\0" * 65536 + b"\n")
    (tmp_path / "codex-blocked.txt").write_bytes(b"quota")
    assert codex_run_status.quota_stopped(tmp_path)


@mock.patch.object(codex_run_status, "probe_status", autospec=True, return_value="disabled")
def test_undecodable_record_refreshes_verdict(probe_status, state_dir, monkeypatch, capsys):
    """A Windows filesystem decode failure follows the unreadable-record fallback."""
    (state_dir / "run-dir").write_bytes(b"\xff\n")
    (state_dir / "codex-status").write_bytes(b"available\n")
    decode = os.fsdecode
    monkeypatch.setattr(os, "fsdecode", lambda raw: raw.decode("utf-8") if raw == b"\xff" else decode(raw))
    assert codex_run_status.main(["--state-dir", str(state_dir)]) == 0
    assert capsys.readouterr().out.splitlines() == ["CODEX_AVAILABLE=false", "CODEX_STATUS=disabled"]
    assert (state_dir / "codex-status").read_bytes() == b"disabled\n"


def test_empty_state_directory_is_usage_error(bin_dir: Path, tmp_path: Path) -> None:
    """An empty ``--state-dir`` never becomes the working directory, so a project ``codex-status`` stays untouched."""
    _install_probe(bin_dir, "print('available')")
    project_file = tmp_path / "codex-status"
    project_file.write_bytes(b"project data\n")
    result = subprocess.run(
        [sys.executable, "-I", str(bin_dir / _HELPER.name), "--state-dir", ""],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=60,
        check=False,
    )
    assert result.returncode == 2
    assert "CODEX_AVAILABLE=true" not in result.stdout
    assert project_file.read_bytes() == b"project data\n"


def test_missing_state_directory_writes_nothing(bin_dir: Path, tmp_path: Path) -> None:
    """A session whose pre-flight never ran gets a false verdict and no new directory."""
    _install_probe(bin_dir, "print('available')")
    missing = tmp_path / "audit-state-missing"
    result = _run(bin_dir, missing)
    assert result.returncode == 0
    assert result.stdout.splitlines()[0] == "CODEX_AVAILABLE=false"
    assert "state directory missing" in result.stderr
    assert not missing.exists()


def test_stale_sentinel_is_replaced_by_the_new_probe(bin_dir: Path, state_dir: Path) -> None:
    """A status left by an earlier site never outlives a fresh probe."""
    (state_dir / "codex-status").write_text("available\n", encoding="utf-8")
    _install_probe(bin_dir, "raise SystemExit(3)")
    result = _run(bin_dir, state_dir)
    assert result.stdout.splitlines()[0] == "CODEX_AVAILABLE=false"
    assert (state_dir / "codex-status").read_bytes() == b"absent\n"


def _quota_stopped_run(state_dir: Path, tmp_path: Path) -> None:
    """Record a run directory whose quota marker is set."""
    run = tmp_path / "run"
    run.mkdir()
    (run / "codex-blocked.txt").write_text("codex-blocked:quota\n", encoding="utf-8")
    (state_dir / "run-dir").write_text(f"{run}\n", encoding="utf-8", newline="\n")


def test_read_only_available_status_cannot_outlive_quota_stop(bin_dir: Path, state_dir: Path, tmp_path: Path) -> None:
    """A read-only status file still saying ``available`` never lets a bridge call through a recorded quota stop.

    Writing into that file fails; the old helper then read the stale ``available`` back and printed a true verdict.
    """
    _install_probe(bin_dir, "print('available')")
    _quota_stopped_run(state_dir, tmp_path)
    status = state_dir / "codex-status"
    status.write_text("available\n", encoding="utf-8")
    status.chmod(stat.S_IREAD)
    result = _run(bin_dir, state_dir)
    assert result.stdout.splitlines() == ["CODEX_AVAILABLE=false", "CODEX_STATUS=codex-blocked:quota"]


def test_status_that_cannot_be_saved_fails_the_call(bin_dir: Path, state_dir: Path) -> None:
    """A status the helper cannot write is reported with exit 1 and a false verdict, never as a silent success."""
    _install_probe(bin_dir, "print('available')")
    (state_dir / "codex-status").mkdir()
    result = _run(bin_dir, state_dir)
    assert (result.returncode, result.stdout.splitlines()[0]) == (1, "CODEX_AVAILABLE=false")
    assert result.stdout.splitlines()[1] == "CODEX_STATUS=status-write-failed"
    assert "cannot save the status" in result.stderr


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_status_never_written_through_planted_link(bin_dir: Path, state_dir: Path, tmp_path: Path) -> None:
    """A symlink at the status name is replaced; the project file it points at keeps its content."""
    _install_probe(bin_dir, "print('disabled')")
    victim = tmp_path / "project-file.md"
    victim.write_text("precious\n", encoding="utf-8")
    (state_dir / "codex-status").symlink_to(victim)
    result = _run(bin_dir, state_dir)
    assert result.returncode == 0, result.stderr
    assert victim.read_text(encoding="utf-8") == "precious\n"
    assert (state_dir / "codex-status").read_bytes() == b"disabled\n"


def test_status_never_written_through_hard_link(bin_dir: Path, state_dir: Path, tmp_path: Path) -> None:
    """A hard link at the status name is replaced by a new file, so the linked project file is not truncated."""
    _install_probe(bin_dir, "print('disabled')")
    victim = tmp_path / "project-file.md"
    victim.write_text("precious\n", encoding="utf-8")
    os.link(victim, state_dir / "codex-status")
    assert _run(bin_dir, state_dir).returncode == 0
    assert victim.read_text(encoding="utf-8") == "precious\n"


def test_state_directory_flag_is_required(bin_dir: Path) -> None:
    """Without the flag the helper reports a usage error instead of guessing a directory."""
    result = subprocess.run(
        [sys.executable, "-I", str(bin_dir / _HELPER.name)], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 2
    assert "--state-dir" in result.stderr


def test_probe_timeout_reports_absent(tmp_path: Path) -> None:
    """A hung probe ends in an absent verdict, so the call still finishes inside its tool budget."""
    probe = tmp_path / "check_bridge.py"
    probe.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    assert codex_run_status.probe_status(probe, timeout=0.5) == "absent"


def test_missing_probe_reports_absent(tmp_path: Path) -> None:
    """A probe script that is not installed counts as an absent bridge."""
    assert codex_run_status.probe_status(tmp_path / "check_bridge.py", timeout=30) == "absent"


def test_nul_in_run_path_preserves_quota_stop(bin_dir, state_dir, tmp_path):
    """Bash read discards NUL bytes in the sentinel before checking the marker."""
    _install_probe(bin_dir, "print('available')")
    (state_dir / "run-dir").write_bytes(os.fsencode(tmp_path) + b"\0\n")
    (tmp_path / "codex-blocked.txt").write_bytes(b"quota")
    result = _run(bin_dir, state_dir)
    assert result.stdout.splitlines() == ["CODEX_AVAILABLE=false", "CODEX_STATUS=codex-blocked:quota"]
