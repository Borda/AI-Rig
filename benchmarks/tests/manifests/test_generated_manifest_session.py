"""Regression checks for generated manifests required during test collection."""

from __future__ import annotations

import io
import json
import os
import runpy
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
from _bench_common import manifest_io, manifest_session
from _slow_child import slow_child

BENCHMARKS_DIR = Path(__file__).resolve().parent.parent.parent
REPO_ROOT = BENCHMARKS_DIR.parent

METHODOLOGY_BUILDER = "build-provider-parity-methodology-manifest.py"
INTEGRATION_BUILDER = "build-codex-integration-manifest.py"
AGENTIC_BUILDER = "build-codex-agentic-manifest.py"
#: Files each builder publishes, in build order.
BUILDER_OUTPUTS = {
    METHODOLOGY_BUILDER: ("provider-parity-methodology.json",),
    INTEGRATION_BUILDER: ("codex-integration.json", "codex-integration.md"),
    AGENTIC_BUILDER: ("codex-agentic.json", "codex-agentic.md"),
}
MANIFEST_NAMES = tuple(name for names in BUILDER_OUTPUTS.values() for name in names)
#: Stand-in builder: publishes its files through the real writer, without reading any source.
_BUILDER_SCRIPT = """\
from pathlib import Path

from _bench_common.manifest_io import write_manifest_bytes

for name in {names!r}:
    write_manifest_bytes(Path(__file__).parent / "manifests" / name, b"current")
"""
#: The one test of the small checkout: it needs the manifests that its own session built.
_READER_TEST = """\
def test_reads_current_manifests(generated_manifest_artifacts):
    assert {path.read_bytes() for path in generated_manifest_artifacts.paths} == {b"current"}
"""


def _publish_with_builder(builder_name: str) -> Callable[[Path, bytes], None]:
    """Return a publisher that writes through the named builder script's own `_write_or_check`."""

    def _publish(output: Path, payload: bytes) -> None:
        runpy.run_path(str(BENCHMARKS_DIR / builder_name))["_write_or_check"](output, payload, check=False)

    return _publish


def _contents(directory: Path) -> dict[str, str]:
    """Return the text of every file in ``directory`` by file name.

    >>> from tempfile import TemporaryDirectory
    >>> with TemporaryDirectory() as directory:
    ...     _ = (Path(directory) / "a.json").write_text("stored", encoding="utf-8")
    ...     _contents(Path(directory))
    {'a.json': 'stored'}
    """
    return {path.name: path.read_text(encoding="utf-8") for path in directory.iterdir()}


@pytest.fixture(name="manifests_dir")
def _manifests_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the session code at an empty private manifest folder and return it."""
    directory = tmp_path / "manifests"
    directory.mkdir()
    monkeypatch.setattr(
        manifest_session, "_GENERATED_MANIFEST_PATHS", tuple(directory / name for name in MANIFEST_NAMES)
    )
    return directory


@pytest.fixture(name="small_checkout")
def _small_checkout(tmp_path: Path) -> Path:
    """Build a checkout with the real session code, three stand-in builders and one test that reads their files."""
    benchmarks = tmp_path / "checkout" / "benchmarks"
    (benchmarks / "_bench_common").mkdir(parents=True)
    for relative in (
        "conftest.py",
        "_bench_common/__init__.py",
        "_bench_common/manifest_io.py",
        "_bench_common/manifest_session.py",
    ):
        shutil.copy2(BENCHMARKS_DIR / relative, benchmarks / relative)
    for builder, names in BUILDER_OUTPUTS.items():
        (benchmarks / builder).write_text(_BUILDER_SCRIPT.format(names=names), encoding="utf-8")
    (benchmarks / "test_reader.py").write_text(_READER_TEST, encoding="utf-8")
    (benchmarks.parent / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    return benchmarks.parent


@pytest.fixture
def observed_manifest_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Record the on-disk bytes of `manifest.json` at the instant each binary write is about to land.

    Real file I/O is kept: only `io.open` is wrapped so a `wb` stream reports what a concurrent reader would see just
    before the payload is written. Exposes `output`, `previous`, `replacement`, and `observed`.
    """
    output = tmp_path / "manifest.json"
    previous = b'{"generation": "previous"}\n'
    output.write_bytes(previous)
    observed: list[bytes] = []
    real_open = io.open

    class ObservedWriter:
        """Keep real file I/O while exposing the moment immediately before the bytes are written."""

        def __init__(self, stream: Any) -> None:
            self.stream = stream

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: Any) -> None:
            self.stream.close()

        def __getattr__(self, name: str) -> Any:
            return getattr(self.stream, name)

        def write(self, payload: bytes) -> int:
            observed.append(output.read_bytes())
            return self.stream.write(payload)

    def observe_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        stream = real_open(file, mode, *args, **kwargs)
        return ObservedWriter(stream) if mode == "wb" else stream

    monkeypatch.setattr(io, "open", observe_open)
    return SimpleNamespace(
        output=output, previous=previous, replacement=b'{"generation": "replacement"}\n', observed=observed
    )


class TestManifestSession:
    """A session builds the manifest chain once and never takes back or deletes a stored manifest."""

    @pytest.mark.integration
    @pytest.mark.parametrize("builder", [METHODOLOGY_BUILDER, INTEGRATION_BUILDER, AGENTIC_BUILDER])
    def test_makes_manifests_ready_once_with_byte_stable_outputs(
        self, generated_manifest_artifacts: Any, built_checkout: Path, builder: str
    ) -> None:
        """Session generation must make every manifest available and satisfy read-only checks.

        The session builds the whole chain once, so collection never sees a missing manifest. The same chain, run in a
        private checkout whose files nothing else edits, must then pass each builder's real `--check`.
        """
        artifacts = generated_manifest_artifacts

        result = subprocess.run(
            [sys.executable, str(built_checkout / "benchmarks" / builder), "--check"],
            cwd=built_checkout,
            check=False,
            capture_output=True,
            text=True,
        )

        assert (artifacts.generation_count, artifacts.build_error) == (1, None)
        assert all(path.is_file() for path in artifacts.paths)
        assert result.returncode == 0, result.stderr

    @mock.patch(
        "subprocess.run", autospec=True, return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="")
    )
    def test_builds_chain_once_in_dependency_order(self, mock_run: mock.Mock, manifests_dir: Path) -> None:
        """One session starts each of the three builders once, a builder always after those whose files it reads."""
        session = SimpleNamespace(config=SimpleNamespace())

        manifest_session.start_session(session)

        assert session.config._generated_manifest_artifacts.generation_count == 1
        assert [call.args[0] for call in mock_run.call_args_list] == [
            [sys.executable, str(BENCHMARKS_DIR / builder)] for builder in BUILDER_OUTPUTS
        ]

    @pytest.mark.integration
    @pytest.mark.parametrize(
        "stored", [pytest.param("stale", id="stale-manifests"), pytest.param(None, id="fresh-clone")]
    )
    def test_finished_session_leaves_current_manifests(self, small_checkout: Path, stored: str | None) -> None:
        """The manifests that a session built stay in place, because another session may still read them.

        Scenario: a real pytest session runs over a checkout whose manifests are out of date, or that has none yet. A
        session that put the old state back at its end would do so in the middle of any other session here.
        """
        manifests = small_checkout / "benchmarks" / "manifests"
        manifests.mkdir()
        for name in MANIFEST_NAMES if stored else ():
            (manifests / name).write_text(stored, encoding="utf-8")

        result = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "benchmarks"],
            cwd=small_checkout,
            env={name: value for name, value in os.environ.items() if name != "PYTEST_ADDOPTS"},
            check=False,
            capture_output=True,
            encoding="utf-8",
            timeout=120,
        )

        assert result.returncode == 0, result.stdout + result.stderr
        assert _contents(manifests) == dict.fromkeys(MANIFEST_NAMES, "current")

    @pytest.mark.parametrize(
        "stored", [pytest.param("stale", id="stale-manifests"), pytest.param(None, id="fresh-clone")]
    )
    @mock.patch("subprocess.run", autospec=True)
    def test_failed_build_keeps_manifests_of_other_session(
        self, mock_run: mock.Mock, manifests_dir: Path, stored: str | None
    ) -> None:
        """A session whose build fails must not undo what another session published meanwhile.

        Scenario: two sessions start at the same moment. The second one publishes all manifests while the first
        builder of this session still runs; then that builder fails.
        """
        for name in MANIFEST_NAMES if stored else ():
            (manifests_dir / name).write_text(stored, encoding="utf-8")

        def _lose_to_other_session(command: list[str], **_: object) -> None:
            """Publish every manifest for the other session, then fail this one's builder."""
            for name in MANIFEST_NAMES:
                (manifests_dir / name).write_text("current", encoding="utf-8")
            raise subprocess.CalledProcessError(1, command, output="", stderr="builder exploded")

        mock_run.side_effect = _lose_to_other_session
        session = SimpleNamespace(config=SimpleNamespace())

        manifest_session.start_session(session)

        assert session.config._generated_manifest_artifacts.build_error == "builder exploded"
        assert _contents(manifests_dir) == dict.fromkeys(MANIFEST_NAMES, "current")

    @pytest.mark.parametrize(
        ("failure", "recorded"),
        [
            pytest.param(
                subprocess.CalledProcessError(1, "builder", output="", stderr="builder exploded\n"),
                "builder exploded",
                id="error-output",
            ),
            pytest.param(
                subprocess.CalledProcessError(3, "builder", output="", stderr=""), "exit status 3", id="silent-exit"
            ),
            pytest.param(slow_child(), "timed out after 600 seconds", id="time-limit"),
            pytest.param(OSError("no interpreter"), "no interpreter", id="start-failure"),
        ],
    )
    @mock.patch("subprocess.run", autospec=True)
    def test_builder_failure_is_recorded_instead_of_aborting_collection(
        self,
        mock_run: mock.Mock,
        manifests_dir: Path,
        failure: Exception | Callable[..., Any],
        recorded: str,
    ) -> None:
        """A failing manifest builder must not turn every unrelated test into a usage error, or lose a manifest.

        The failure is kept on the session artifacts, so the one test that checks the build reports it while every other
        test still runs, against the manifests stored before.
        """
        stored = dict.fromkeys(MANIFEST_NAMES, "stored")
        for name, text in stored.items():
            (manifests_dir / name).write_text(text, encoding="utf-8")
        mock_run.side_effect = failure
        session = SimpleNamespace(config=SimpleNamespace())

        manifest_session.start_session(session)

        artifacts = session.config._generated_manifest_artifacts
        assert artifacts.generation_count == 0
        assert recorded in artifacts.build_error
        assert _contents(manifests_dir) == stored

    @pytest.mark.parametrize(
        ("generation_count", "build_error"),
        [pytest.param(1, None, id="successful-build"), pytest.param(0, "builder failed", id="failed-build")],
    )
    @mock.patch.object(manifest_session, "_generate_manifest_artifacts", autospec=True)
    def test_xdist_worker_reuses_controller_result_without_rebuilding(
        self,
        mock_generate_manifest_artifacts,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        generation_count: int,
        build_error: str | None,
    ) -> None:
        """A worker must leave the controller's shared manifest files untouched.

        An xdist worker receives the controller's generation result in `workerinput`; it adopts that result as is and
        never starts its own build.
        """
        output = tmp_path / "methodology.json"
        output.write_text("controller output", encoding="utf-8")
        monkeypatch.setattr(manifest_session, "_GENERATED_MANIFEST_PATHS", (output,))
        session = SimpleNamespace(
            config=SimpleNamespace(workerinput={"generated_manifest_result": (generation_count, build_error)})
        )

        manifest_session.start_session(session)
        artifacts = session.config._generated_manifest_artifacts

        assert artifacts.generation_count == generation_count
        assert artifacts.build_error == build_error
        mock_generate_manifest_artifacts.assert_not_called()
        assert output.read_text(encoding="utf-8") == "controller output"


class TestManifestPublication:
    """Atomic publication of generated manifest bytes: no truncated reads, no stray staging files."""

    @pytest.mark.parametrize(
        "publish",
        [
            pytest.param(_publish_with_builder(METHODOLOGY_BUILDER), id="methodology"),
            pytest.param(_publish_with_builder(INTEGRATION_BUILDER), id="integration"),
            pytest.param(_publish_with_builder(AGENTIC_BUILDER), id="agentic"),
        ],
    )
    def test_readers_never_observe_a_truncated_publication(
        self, tmp_path: Path, observed_manifest_writes: SimpleNamespace, publish: Callable[[Path, bytes], None]
    ) -> None:
        """Read at the write boundary that nested pytest sessions can overlap with launcher readers.

        Each writer replaces an existing manifest; at every moment bytes are written, the visible target must still be
        the complete previous generation, and the final file must be the full replacement with no staging leftovers.
        """
        writes = observed_manifest_writes

        publish(writes.output, writes.replacement)

        assert writes.observed
        assert all(payload == writes.previous for payload in writes.observed)
        assert json.loads(writes.output.read_bytes()) == {"generation": "replacement"}
        assert list(tmp_path.iterdir()) == [writes.output]

    def test_failed_publication_preserves_bytes_and_removes_temporary_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed rename must neither truncate the old manifest nor leave a stray staging file.

        The final `os.replace` is made to fail after the staged bytes are complete; the previous manifest must remain
        byte-identical and the directory must contain only the manifest.
        """
        output = tmp_path / "manifest.json"
        output.write_bytes(b'{"generation":"previous"}')

        def fail_replace(source: Path, destination: Path) -> None:
            assert source.parent == destination.parent == tmp_path
            assert source.read_bytes() == b'{"generation":"replacement"}'
            assert destination.read_bytes() == b'{"generation":"previous"}'
            raise PermissionError("publication denied")

        monkeypatch.setattr(manifest_io.os, "replace", fail_replace)

        with pytest.raises(PermissionError, match="publication denied"):
            manifest_io.write_manifest_bytes(output, b'{"generation":"replacement"}')

        assert output.read_bytes() == b'{"generation":"previous"}'
        assert list(tmp_path.iterdir()) == [output]

    def test_identical_bytes_do_not_republish(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Nested collection sessions must avoid replacing already-current generated coordinates.

        A manifest already holding the exact payload is left alone: no rename happens, so a concurrent reader never
        races a pointless replacement.
        """
        output = tmp_path / "manifest.json"
        payload = b'{"generation":"same"}'
        manifest_io.write_manifest_bytes(output, payload)
        replace = mock.create_autospec(os.replace)
        monkeypatch.setattr(manifest_io.os, "replace", replace)

        manifest_io.write_manifest_bytes(output, payload)

        replace.assert_not_called()
        assert output.read_bytes() == payload
        assert list(tmp_path.iterdir()) == [output]
