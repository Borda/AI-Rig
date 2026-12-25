"""Reject sensitive contexts and unsafe lifecycle Git configuration before use."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from _modules import load_module, load_module_registered

SHARED = Path(__file__).resolve().parents[2] / "shared"


@pytest.mark.parametrize(
    "token",
    [
        pytest.param("AKIA" + "A" * 16, id="aws"),
        pytest.param("prefix_ghp_" + "a" * 24, id="github-after-underscore"),
        pytest.param("xoxb-" + "a" * 24, id="slack"),
        pytest.param("AIza" + "a" * 35, id="google"),
        pytest.param("npm_" + "a" * 36, id="npm"),
        pytest.param("eyJ" + "a" * 20 + ".eyJ" + "b" * 20 + "." + "c" * 30, id="jwt"),
    ],
)
def test_both_scanners_reject_provider_tokens(token: str) -> None:
    """Prevent a clean context attestation for provider credential shapes."""
    execution = load_module("execution_input_safety", SHARED / "parallel_execution.py")
    reviewer = load_module_registered("reviewer_input_safety", SHARED / "local_reviewer_wave.py")
    assert execution.review_input_has_sensitive_material(token, [])
    assert reviewer._contains_secret(token.encode())


@pytest.mark.parametrize("binary", [pytest.param(False, id="text"), pytest.param(True, id="bytes")])
def test_git_read_disables_command_hooks_and_diff_transforms(tmp_path: Path, binary: bool) -> None:
    """Prevent parent reads from invoking child-configured commands."""
    lifecycle = load_module("worktree_input_safety", SHARED / "parallel_worktrees.py")
    result = subprocess.CompletedProcess([], 0, stdout=b"")
    no_filters = subprocess.CompletedProcess([], 1, stdout=b"")
    reader = lifecycle._git_bytes if binary else lifecycle._git

    with (
        mock.patch.object(lifecycle._DIFF_MODULE, "run_bounded", autospec=True, return_value=no_filters),
        mock.patch.object(lifecycle, "run_bounded", autospec=True, return_value=result) as run,
    ):
        reader(tmp_path, "diff", "--binary", "HEAD", "--", "owned.txt")
    argv = run.call_args.args[0]
    assert "core.fsmonitor=false" in argv
    assert "core.hooksPath=" + lifecycle.os.devnull in argv
    assert "--no-ext-diff" in argv
    assert "--no-textconv" in argv


@mock.patch("subprocess.Popen", autospec=True)
def test_child_gitfile_cannot_redirect_to_other_repository(start: mock.MagicMock, tmp_path: Path) -> None:
    """Reject a rewritten child gitfile before a parent Git subprocess starts."""
    lifecycle = load_module("worktree_gitfile_safety", SHARED / "parallel_worktrees.py")
    source = tmp_path / "source"
    source.mkdir()
    (source / ".git").mkdir()
    child = tmp_path / "child"
    child.mkdir()
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (child / ".git").write_text("gitdir: " + str(foreign), encoding="utf-8")
    state = {"repository": "source", "baseline_head": "a" * 40}
    node = {"node_id": "n1", "worktree_path": "child", "owned_paths": ["owned.txt"]}
    with pytest.raises(lifecycle.PilotError, match="worktree-gitfile"):
        lifecycle._child_patch(state, tmp_path, node)
    start.assert_not_called()


@pytest.fixture
def pipe_release() -> Iterator[threading.Event]:
    """Yield the event that unblocks a stalled pipe and set it afterwards, so no writer thread outlives its test."""
    release = threading.Event()
    yield release
    release.set()


def test_send_returns_at_shared_deadline_when_pipe_blocks(
    monkeypatch: pytest.MonkeyPatch, pipe_release: threading.Event
) -> None:
    """Keep a nonreading reviewer from blocking the parent indefinitely.

    The module's clock stands still 0.04 s before the deadline, so the send always reaches the blocked pipe however
    loaded the machine is. The timeout is raised while the write is still blocked.
    """
    reviewer = load_module_registered("reviewer_send_safety", SHARED / "local_reviewer_wave.py")
    monkeypatch.setattr(reviewer, "time", SimpleNamespace(monotonic=lambda: 100.0))
    written = threading.Event()

    def block(frame: str) -> None:
        """Hold the write until the test ends."""
        pipe_release.wait(60)
        written.set()

    stream = mock.Mock(spec=io.TextIOBase)
    stream.write.side_effect = block
    client = reviewer._JsonRpcStdio(SimpleNamespace(stdin=stream, stdout=io.StringIO()), 100.04)

    with pytest.raises(reviewer.ReviewRouteError, match="app-server-timeout"):
        client.send({"method": "initialize"})

    assert not written.is_set()


def test_event_queue_retains_at_most_two_maximum_frames() -> None:
    """Bound buffered reviewer events independently of the former 800 MiB budget."""
    reviewer = load_module_registered("reviewer_queue_safety", SHARED / "local_reviewer_wave.py")
    assert reviewer.MAX_BUFFERED_EVENTS <= 2
    assert reviewer.MAX_BUFFERED_EVENT_BYTES <= 26 * 1024 * 1024


@pytest.mark.parametrize("windows", [False, True])
def test_mcp_discovery_reads_configuration_without_starting_app_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    """Disable only servers that exist under the reviewer's own configuration."""
    reviewer = load_module_registered("reviewer_discovery_safety", SHARED / "local_reviewer_wave.py")

    # Simulate Windows finding a checkout-local executable before the installed one.
    installed = tmp_path / "bin" / ("codex.exe" if windows else "codex")
    installed.parent.mkdir()
    installed.touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(installed.parent))
    monkeypatch.setenv("PATHEXT", ".exe")
    monkeypatch.setattr(sys.modules["_path_executable"], "_WINDOWS", windows)
    found = tmp_path / "codex.exe" if windows else installed
    monkeypatch.setattr(shutil, "which", lambda name: str(found) if name == "codex" else None)

    def list_servers(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Return the configuration visible under the requested plugin settings."""
        servers = [{"name": "local", "enabled": True}]
        if "features.plugins=false" not in argv:
            servers.append({"name": "plugin_only", "enabled": True})
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(servers).encode(), stderr=b"")

    with mock.patch.object(reviewer, "run_bounded", autospec=True, side_effect=list_servers) as run:
        names = reviewer._discover_mcp_servers(Path("codex"), tmp_path, time.monotonic() + 60)
    run.assert_called_once()
    discovery = run.call_args.args[0]
    launch = reviewer._server_command(Path("codex"), names)
    assert names == ["local"]
    assert discovery[:4] == [str(installed), "mcp", "list", "--json"]
    assert launch == ["codex", "app-server", "--stdio", *discovery[4:], "-c", "mcp_servers.local.enabled=false"]
    assert 0 < run.call_args.kwargs["timeout"] <= 60


def test_pending_events_obey_aggregate_byte_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bound unmatched decoded events by bytes while permitting normal small lifecycle notifications."""
    reviewer = load_module_registered("reviewer_pending_safety", SHARED / "local_reviewer_wave.py")
    client = reviewer._JsonRpcStdio(SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO()), time.monotonic() + 60)
    monkeypatch.setattr(reviewer, "MAX_BUFFERED_EVENT_BYTES", 100)
    monkeypatch.setattr(client, "_read", lambda: {"id": 2, "result": {"text": "a" * 75}})
    with pytest.raises(reviewer.ReviewRouteError, match="pending-events-overflow"):
        client.request("initialize", {})
    assert client._pending == []
