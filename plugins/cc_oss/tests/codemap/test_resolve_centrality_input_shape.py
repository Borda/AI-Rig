"""Input-shape tests for ``bin/resolve_centrality.py``.

``--modules-only`` output is split by an unquoted shell ``$(...)`` in callers, and the payload comes from a tool reading
a repository the user may not control. These tests pin that unusual module names never reach the word split and that a
malformed payload degrades to an empty map or a clean exit code instead of a traceback.
"""

from __future__ import annotations

import hashlib
import io
import json
from unittest import mock

import pytest
import resolve_centrality as rc


class TestOrderedModules:
    """ordered_modules: only shell-word-safe module names are emitted."""

    @pytest.mark.parametrize(
        "unsafe_name",
        [
            pytest.param("my pkg", id="space"),
            pytest.param("*", id="glob-star"),
            pytest.param("pkg[0]", id="glob-class"),
            pytest.param("-x", id="leading-dash-option"),
            pytest.param("a;b", id="semicolon"),
            pytest.param("a$(b)", id="command-substitution"),
        ],
    )
    def test_drops_unsafe_name(self, unsafe_name: str) -> None:
        """A module name that a shell would split, glob or read as an option is omitted.

        An unusual repository path can become a module name verbatim; emitting it would let the caller's unquoted loop
        split or expand it, so the safe choice is to skip the name.
        """
        assert rc.ordered_modules({"file_module": {"f.py": unsafe_name}}) == []

    def test_keeps_hyphenated_and_dotted_names(self) -> None:
        """Hyphens and dots inside a name stay valid, since script modules are indexed by their file name."""
        maps = {"file_module": {"a.py": "pkg.sub-mod", "b.py": "tool"}}
        assert rc.ordered_modules(maps) == ["pkg.sub-mod", "tool"]


class TestBuildMaps:
    """build_maps: a malformed central payload yields empty or partial maps, never an exception."""

    @pytest.mark.parametrize(
        "payload",
        [
            pytest.param({"central": [{"rdep_count": 3}]}, id="entry-without-name"),
            pytest.param({"central": ["junk", 7, None]}, id="entries-not-dicts"),
            pytest.param({"central": {"name": "pkg"}}, id="central-not-a-list"),
            pytest.param({}, id="central-missing"),
        ],
    )
    def test_malformed_payload_gives_empty_centrality(self, payload: dict) -> None:
        """Entries that cannot name a module are skipped rather than raising ``KeyError``."""
        assert rc.build_maps(payload, ["src/a.py"]) == {"centrality": {}, "file_module": {"src/a.py": ""}}

    def test_non_numeric_rdep_count_scores_zero(self) -> None:
        """A non-numeric ``rdep_count`` scores 0 so the module still resolves."""
        payload = {"central": [{"name": "pkg", "path": "src/pkg.py", "rdep_count": "many"}]}
        assert rc.build_maps(payload, [])["centrality"] == {"pkg": 0}

    @pytest.mark.parametrize("count", [float("inf"), float("-inf")])
    def test_infinite_rdep_count_preserves_module_resolution(self, count: float) -> None:
        """An unrepresentable count scores zero while keeping its file-to-module match."""
        payload = {"central": [{"name": "pkg", "path": "src/pkg.py", "rdep_count": count}]}
        assert rc.build_maps(payload, ["src/pkg.py"]) == {
            "centrality": {"pkg": 0},
            "file_module": {"src/pkg.py": "pkg"},
        }


class TestMainExitCodes:
    """Main: stdin that is not a central JSON object exits 1."""

    @mock.patch("sys.stdin", new_callable=io.StringIO, initial_value="[" * 200000 + "0" + "]" * 200000)
    def test_deeply_nested_json_returns_one(self, mock_stdin: io.StringIO) -> None:
        """Excessive JSON nesting returns the normal invalid-input status without a traceback."""
        assert rc.main([]) == 1

    @pytest.mark.parametrize(
        "stdin_text",
        [
            pytest.param("[1, 2]", id="json-list"),
            pytest.param('"text"', id="json-string"),
            pytest.param("not json", id="invalid-json"),
        ],
    )
    def test_non_object_stdin_returns_one(self, monkeypatch: pytest.MonkeyPatch, stdin_text: str) -> None:
        """A payload that is not a JSON object (or not JSON at all) is rejected with exit code 1, without a
        traceback."""
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))
        assert rc.main(["--files", "a.py"]) == 1

    @pytest.mark.parametrize(
        "stdin_text",
        [
            pytest.param('{"error": "index failed self-check"}', id="error-object"),
            pytest.param("{}", id="empty-object"),
            pytest.param('{"central": {"a": 1}}', id="central-not-list"),
        ],
    )
    def test_object_without_central_list_is_no_answer(self, monkeypatch: pytest.MonkeyPatch, stdin_text: str) -> None:
        """A failed query can still print a JSON object; only a payload holding a central list is an answer."""
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))
        assert rc.main(["--files", "a.py"]) == 1

    @mock.patch("sys.stdin", new_callable=io.StringIO, initial_value='{"error": "index failed self-check"}')
    def test_error_object_is_never_stamped_as_a_map(self, mock_stdin: io.StringIO, tmp_path) -> None:
        """With --map-dir an error object leaves the map empty, so the next --check does not reuse it."""
        index = tmp_path / "index.json"
        index.write_text("{}", encoding="utf-8")
        stamp = rc.index_stamp(index)
        assert rc.main(["--map-dir", str(tmp_path), "--index", str(index), "--files", "a.py", "--stamp", stamp]) == 0
        assert not rc.maps_are_current(tmp_path, index, ["a.py"])

    @pytest.mark.parametrize(
        "centrality",
        [
            pytest.param({"a": None}, id="null-score"),
            pytest.param({"a": "3"}, id="text-score"),
            pytest.param({"a": -1}, id="negative-score"),
            pytest.param({"a": True}, id="bool-score"),
        ],
    )
    def test_saved_map_with_bad_score_is_not_current(self, tmp_path, centrality: dict) -> None:
        """A saved map whose scores are not non-negative integers reads as not current instead of failing later."""
        index = tmp_path / "index.json"
        index.write_text("{}", encoding="utf-8")
        maps = {"centrality": centrality, "file_module": {"a.py": "a"}}
        payload = json.dumps(maps).encode("utf-8")
        (tmp_path / rc.MAPS_FILE).write_bytes(payload)
        stamp = f"{rc.index_stamp(index)}\n{hashlib.sha256(payload).hexdigest()}\n"
        (tmp_path / rc.STAMP_FILE).write_text(stamp, encoding="utf-8", newline="\n")
        assert not rc.maps_are_current(tmp_path, index, ["a.py"])

    @mock.patch.object(rc, "_MAX_STDIN_CHARS", 8)
    @mock.patch("sys.stdin", new_callable=io.StringIO, initial_value='{"central": []}')
    def test_oversized_stdin_returns_one(self, mock_stdin: io.StringIO) -> None:
        """Input beyond the size cap is refused instead of being parsed whole.

        The cap is lowered to 8 characters so a tiny valid payload exercises the refusal.
        """
        assert rc.main(["--files", "a.py"]) == 1
