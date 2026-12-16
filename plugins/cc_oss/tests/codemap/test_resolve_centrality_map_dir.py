"""Tests for the ``--map-dir`` mode of ``bin/resolve_centrality.py``.

The resolve dispatch keeps its codemap maps on disk: a build call saves ``codemap-maps.json`` plus the index stamp, and
a ``--check`` call tells the caller whether that pair is still usable, so the reuse decision no longer lives as inline
shell. The stdin-to-stdout behaviour stays covered by ``test_resolve_centrality.py``.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest
import resolve_centrality as rc
from _process import requires_symlinks

_CENTRAL = json.dumps({"central": [{"name": "pkg.auth", "rdep_count": 4, "path": "src/pkg/auth.py"}]})
_FILES = "src/pkg/auth.py,docs/x.md"


@pytest.fixture
def index(tmp_path: Path) -> Path:
    """Return a small codemap index file standing in for the scanner's output."""
    path = tmp_path / "project.json"
    path.write_text('{"modules": []}\n', encoding="utf-8", newline="\n")
    return path


@pytest.fixture
def map_dir(tmp_path: Path) -> Path:
    """Return the empty run directory that receives the maps."""
    path = tmp_path / "run"
    path.mkdir()
    return path


def _build(
    feed_stdin: Callable[[str], None], map_dir: Path, index: Path, payload: str = _CENTRAL, files: str = _FILES
) -> int:
    """Run the build form on ``payload`` with the index stamp taken first, as the shipped blocks do; return the code."""
    stamp = rc.index_stamp(index)
    feed_stdin(payload)
    return rc.main(["--map-dir", str(map_dir), "--index", str(index), "--files", files, "--stamp", stamp])


def _check(map_dir: Path, index: Path, files: str = _FILES) -> int:
    """Run the reuse check and return its exit code."""
    return rc.main(["--map-dir", str(map_dir), "--index", str(index), "--files", files, "--check"])


def _stamp_text(directory: Path, stamp: str) -> str:
    """Bind the expected stamp to the saved map bytes."""
    digest = hashlib.sha256((directory / rc.MAPS_FILE).read_bytes()).hexdigest()
    return f"{stamp}\n{digest}\n"


@requires_symlinks
def test_linked_directory_prevents_cache_publication_and_reuse(
    feed_stdin: Callable[[str], None], map_dir: Path, index: Path
) -> None:
    """A directory link cannot replace another run's files or expose them as a cache hit."""
    assert _build(feed_stdin, map_dir, index) == 0
    before = {entry.name: entry.read_bytes() for entry in map_dir.iterdir()}
    alias = map_dir.with_name("alias")
    alias.symlink_to(map_dir, target_is_directory=True)
    assert _build(feed_stdin, alias, index, payload="{}") == 1
    assert {entry.name: entry.read_bytes() for entry in map_dir.iterdir()} == before
    assert _check(alias, index) == 1
    assert _check(map_dir, index) == 0


class TestBuild:
    """Build: the central payload becomes a saved map and the stamp of the index it came from."""

    def test_saves_map_and_stamp(self, feed_stdin: Callable[[str], None], map_dir: Path, index: Path) -> None:
        """The stamp binds the index to the same map JSON the stdin mode prints."""
        assert _build(feed_stdin, map_dir, index) == 0
        saved = (map_dir / rc.MAPS_FILE).read_text(encoding="utf-8")
        assert json.loads(saved) == rc.build_maps(json.loads(_CENTRAL), ["src/pkg/auth.py", "docs/x.md"])
        assert saved.endswith("\n")
        assert (map_dir / rc.STAMP_FILE).read_text(encoding="utf-8") == _stamp_text(map_dir, rc.index_stamp(index))

    def test_prints_nothing_and_leaves_no_temporary_file(
        self, feed_stdin: Callable[[str], None], capsys: pytest.CaptureFixture[str], map_dir: Path, index: Path
    ) -> None:
        """The saved pair is the only output: stdout stays empty and no half-written temporary file remains."""
        assert _build(feed_stdin, map_dir, index) == 0
        assert capsys.readouterr().out == ""
        assert sorted(entry.name for entry in map_dir.iterdir()) == [rc.MAPS_FILE, rc.STAMP_FILE]

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param("not json", id="invalid-json"),
            pytest.param("[1, 2]", id="json-list"),
            pytest.param("", id="empty-stdin"),
        ],
    )
    def test_unusable_payload_leaves_empty_map_and_exits_zero(
        self, feed_stdin: Callable[[str], None], map_dir: Path, index: Path, payload: str
    ) -> None:
        """A failed central query is a soft state: a 0-byte map (not ``{}``), the stamp, and exit 0.

        Later blocks test the map with ``-s`` and ``jq --slurpfile``, both of which read a 0-byte file as "no maps".
        """
        assert _build(feed_stdin, map_dir, index, payload) == 0
        assert (map_dir / rc.MAPS_FILE).read_bytes() == b""
        assert (map_dir / rc.STAMP_FILE).read_text(encoding="utf-8") == _stamp_text(map_dir, rc.index_stamp(index))
        assert _check(map_dir, index) == 1

    def test_replaces_an_earlier_map(self, feed_stdin: Callable[[str], None], map_dir: Path, index: Path) -> None:
        """A second build overwrites the first pair instead of merging into it."""
        assert _build(feed_stdin, map_dir, index) == 0
        other = json.dumps({"central": [{"name": "pkg.other", "rdep_count": 1, "path": "src/pkg/other.py"}]})
        assert _build(feed_stdin, map_dir, index, other, "src/pkg/other.py") == 0
        saved = json.loads((map_dir / rc.MAPS_FILE).read_text(encoding="utf-8"))
        assert saved == {"centrality": {"pkg.other": 1}, "file_module": {"src/pkg/other.py": "pkg.other"}}

    def test_unwritable_map_dir_exits_one(
        self,
        feed_stdin: Callable[[str], None],
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
        index: Path,
    ) -> None:
        """A directory that does not exist is reported on stderr with exit 1, never as a traceback."""
        assert _build(feed_stdin, tmp_path / "absent", index) == 1
        assert "cannot write the maps" in capsys.readouterr().err

    def test_missing_index_writes_an_empty_stamp(
        self, feed_stdin: Callable[[str], None], map_dir: Path, tmp_path: Path
    ) -> None:
        """Without an index the stamp line is empty, so no later check can ever reuse the map."""
        absent = tmp_path / "no-index.json"
        assert _build(feed_stdin, map_dir, absent) == 0
        assert (map_dir / rc.STAMP_FILE).read_text(encoding="utf-8") == _stamp_text(map_dir, "")
        assert _check(map_dir, absent) == 1

    def test_index_replaced_during_query_is_never_reused(
        self, feed_stdin: Callable[[str], None], map_dir: Path, index: Path
    ) -> None:
        """Maps of the index the query read keep that index's stamp, so a rescan during the query forces a rebuild."""
        before = rc.index_stamp(index)
        index.write_text('{"modules": ["rescanned"]}\n', encoding="utf-8", newline="\n")
        feed_stdin(_CENTRAL)

        assert rc.main(["--map-dir", str(map_dir), "--index", str(index), "--files", _FILES, "--stamp", before]) == 0

        assert (map_dir / rc.STAMP_FILE).read_text(encoding="utf-8") == _stamp_text(map_dir, before)
        assert _check(map_dir, index) == 1


class TestCheck:
    """Check: reuse only a saved pair that matches the index stamp and covers every requested file."""

    @pytest.fixture
    def built(self, feed_stdin: Callable[[str], None], map_dir: Path, index: Path) -> Path:
        """Return a map directory that holds a fresh build."""
        assert _build(feed_stdin, map_dir, index) == 0
        return map_dir

    @pytest.mark.parametrize(
        ("files", "expected"),
        [
            pytest.param(_FILES, 0, id="same-files"),
            pytest.param("src/pkg/auth.py", 0, id="subset"),
            pytest.param("", 0, id="no-files"),
            pytest.param(",src/pkg/auth.py,,", 0, id="empty-entries-ignored"),
            pytest.param("src/pkg/auth.py,src/new.py", 1, id="uncovered-file"),
        ],
    )
    def test_covers_requested_files(self, built: Path, index: Path, files: str, expected: int) -> None:
        """The saved map answers a check when every non-empty file is already a ``file_module`` key."""
        assert _check(built, index, files) == expected

    def test_mixed_builds_require_rebuild(self, built: Path, index: Path) -> None:
        """A previous map published between the new map and stamp must never pass the next check."""
        old = (built / rc.MAPS_FILE).read_bytes()
        index.write_bytes(b'{"modules": ["pkg.auth"]}')
        central = json.loads(_CENTRAL)
        central["central"][0]["rdep_count"] = 17
        rc.write_maps(built, rc.index_stamp(index), central, _FILES.split(","))
        assert _check(built, index) == 0
        assert (built / rc.MAPS_FILE).read_bytes() != old
        (built / rc.MAPS_FILE).write_bytes(old)
        assert _check(built, index) == 1

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
    @pytest.mark.parametrize("entry", [rc.STAMP_FILE, rc.MAPS_FILE])
    def test_fifo_never_opens_for_blocking_read(
        self, built: Path, index: Path, entry: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cache check must miss without waiting for a pipe writer."""
        fifo = built / entry
        fifo.unlink()
        os.mkfifo(fifo)
        original = Path.open

        def guarded_open(path: Path, *args, **kwargs):
            """Fail immediately if the check would hang on a named pipe."""
            assert path != fifo
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", guarded_open)
        assert _check(built, index) == 1

    def test_reads_no_stdin(self, built: Path, index: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The check never touches stdin, so the caller's pipe producer is not consumed."""

        class _Forbidden(io.StringIO):
            def read(self, *args: object) -> str:
                """Fail the test when the check reads stdin."""
                raise AssertionError("--check read stdin")

        monkeypatch.setattr("sys.stdin", _Forbidden())
        assert _check(built, index) == 0

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param("size", id="index-size-changes"),
            pytest.param("mtime", id="index-mtime-changes"),
            pytest.param("remove-index", id="index-missing"),
            pytest.param("remove-stamp", id="stamp-missing"),
            pytest.param("remove-map", id="map-missing"),
            pytest.param("empty-map", id="map-empty"),
            pytest.param("corrupt-map", id="map-not-json"),
            pytest.param("list-map", id="map-not-an-object"),
            pytest.param("stale-stamp", id="stamp-differs"),
            pytest.param("empty-stamp", id="stamp-empty"),
        ],
    )
    def test_rebuilds_when_state_changed(self, built: Path, index: Path, change: str) -> None:
        """Every way the pair can stop matching the index makes the check fail, which tells the caller to rebuild."""
        maps, stamp = built / rc.MAPS_FILE, built / rc.STAMP_FILE
        if change == "size":
            index.write_text('{"modules": [1]}\n', encoding="utf-8", newline="\n")
        elif change == "mtime":
            stat = index.stat()
            os.utime(index, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
        elif change == "remove-index":
            index.unlink()
        elif change == "remove-stamp":
            stamp.unlink()
        elif change == "remove-map":
            maps.unlink()
        elif change == "empty-map":
            maps.write_bytes(b"")
        elif change == "corrupt-map":
            maps.write_text("{", encoding="utf-8", newline="\n")
        elif change == "list-map":
            maps.write_text("[1]\n", encoding="utf-8", newline="\n")
        elif change == "stale-stamp":
            stamp.write_text(_stamp_text(built, "elsewhere:1:1"), encoding="utf-8", newline="\n")
        else:
            stamp.write_text("\n", encoding="utf-8", newline="\n")
        assert _check(built, index) == 1

    @pytest.mark.parametrize(
        "maps",
        [
            pytest.param({"file_module": {"src/pkg/auth.py": "pkg.auth", "docs/x.md": ""}}, id="no-centrality"),
            pytest.param(
                {"centrality": [], "file_module": {"src/pkg/auth.py": "pkg.auth"}}, id="centrality-not-object"
            ),
            pytest.param({"centrality": {}, "file_module": {"src/pkg/auth.py": "pkg.auth"}}, id="module-not-scored"),
            pytest.param({"centrality": {"pkg.auth": 4}, "file_module": {"src/pkg/auth.py": 7}}, id="module-not-text"),
        ],
    )
    def test_incomplete_map_is_rebuilt(self, built: Path, index: Path, maps: dict[str, object]) -> None:
        """A map Phase 3 could not read a centrality from is never reused, even under a matching stamp."""
        (built / rc.MAPS_FILE).write_text(json.dumps(maps), encoding="utf-8", newline="\n")
        (built / rc.STAMP_FILE).write_text(_stamp_text(built, rc.index_stamp(index)), encoding="utf-8", newline="\n")
        assert _check(built, index, "src/pkg/auth.py") == 1

    def test_failed_check_prints_current_stamp(
        self, built: Path, index: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A failed check prints the stamp the rebuild saves, taken before the query runs; a pass prints nothing."""
        assert _check(built, index) == 0
        assert capsys.readouterr().out == ""
        assert _check(built, index, "src/new.py") == 1
        assert capsys.readouterr().out == rc.index_stamp(index) + "\n"

    def test_crlf_stamp_still_matches(self, built: Path, index: Path) -> None:
        """A stamp saved with CRLF endings (a Windows editor) is read the same as one with LF."""
        (built / rc.STAMP_FILE).write_text(_stamp_text(built, rc.index_stamp(index)), encoding="utf-8", newline="\r\n")
        assert _check(built, index) == 0


class TestIndexStamp:
    """Index_stamp: the identity the maps are tied to."""

    def test_format_is_posix_path_size_and_mtime(self, index: Path) -> None:
        """The stamp is ``<resolved posix path>:<size>:<mtime ns>``, with no backslash on any OS."""
        stat = index.stat()
        assert rc.index_stamp(index) == f"{index.resolve().as_posix()}:{stat.st_size}:{stat.st_mtime_ns}"
        assert "\\" not in rc.index_stamp(index)

    @pytest.mark.parametrize("kind", [pytest.param("missing", id="missing"), pytest.param("directory", id="directory")])
    def test_not_a_file_gives_empty_stamp(self, tmp_path: Path, kind: str) -> None:
        """A missing path or a directory never identifies an index, so it gives the empty stamp."""
        target = tmp_path / "x"
        if kind == "directory":
            target.mkdir()
        assert rc.index_stamp(target) == ""


class TestArguments:
    """Arguments: the on-disk mode refuses combinations that would write or reuse the wrong thing."""

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param(["--check"], id="check-without-map-dir"),
            pytest.param(["--index", "i.json"], id="index-without-map-dir"),
            pytest.param(["--map-dir", "d"], id="map-dir-without-index"),
            pytest.param(["--map-dir", "d", "--index", "i.json", "--modules-only"], id="map-dir-with-modules-only"),
            pytest.param(["--map-dir", "", "--index", "i.json"], id="empty-map-dir"),
            pytest.param(["--map-dir", "d", "--index", ""], id="empty-index"),
            pytest.param(["--map-dir", "d", "--index", "i.json"], id="build-without-stamp"),
            pytest.param(["--map-dir", "d", "--index", "i.json", "--check", "--stamp", "s"], id="stamp-with-check"),
            pytest.param(["--stamp", "s"], id="stamp-without-map-dir"),
        ],
    )
    def test_refused_with_usage_error(self, argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
        """Each bad combination exits 2 and names the problem on stderr before any file is touched."""
        with pytest.raises(SystemExit) as exc:
            rc.main(argv)
        assert exc.value.code == 2
        assert capsys.readouterr().err

    def test_stdin_mode_without_map_dir_is_unchanged(
        self, feed_stdin: Callable[[str], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Without ``--map-dir`` the filter still prints the JSON maps and exits 1 on a bad payload."""
        feed_stdin(_CENTRAL)
        assert rc.main(["--files", "src/pkg/auth.py"]) == 0
        assert json.loads(capsys.readouterr().out)["file_module"] == {"src/pkg/auth.py": "pkg.auth"}
        feed_stdin("not json")
        assert rc.main(["--files", "src/pkg/auth.py"]) == 1
        assert capsys.readouterr().out == ""
