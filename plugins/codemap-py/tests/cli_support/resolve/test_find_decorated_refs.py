"""Tests for ``bin/find_decorated_refs.py`` — the property and overload member search of ``rename-refs``.

The skill edits every reported line, so the cases pin which lines count (decorators and decorated definitions, never the
same text elsewhere), the class-body bound on the hit line, the whole-file scan of the ``.pyi`` sibling, the stop on a
file that does not parse, and the output shape ``<path>:<line>:<text>``. Everything runs in-process under ``tmp_path``
except one real ``python -I`` launch, which proves the script starts isolated with only the standard library.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import find_decorated_refs
import pytest

_SCRIPT = Path(find_decorated_refs.__file__)

#: Two classes: ``Other`` (lines 1-5) and ``Selected`` (lines 6-14); the bound ``"6 14"`` selects ``Selected``.
_PROPERTY_SOURCE = (
    "class Other:\n"
    "    @property\n"
    "    def old(self): ...\n"
    "    @old.setter\n"
    "    def old(self, value): ...\n"
    "class Selected:\n"
    "    @property\n"
    "    def old(self): ...\n"
    "    @old.setter\n"
    "    def old(self, value): ...\n"
    "    @old.deleter\n"
    "    def old(self): ...\n"
    "    @older.setter\n"
    "    def older(self, value): ...\n"
)
#: ``Other`` (lines 1-3) and ``Selected`` (lines 4-9) overload ``old``; the implementation at line 9 has no decorator.
_OVERLOAD_SOURCE = (
    "class Other:\n"
    "    @overload\n"
    "    def old(self): ...\n"
    "class Selected:\n"
    "    @overload\n"
    "    def old(self, x: int): ...\n"
    "    @typing.overload\n"
    "    def old(self, x: str): ...\n"
    "    def old(self, x): return x\n"
)


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    """Run the CLI in-process and return its exit code with captured stdout and stderr."""
    code = find_decorated_refs.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _write(path: Path, text: str) -> str:
    """Write ``text`` byte-for-byte (no newline translation) and return the path as the skill passes it."""
    path.write_bytes(text.encode("utf-8"))
    return str(path)


@pytest.mark.parametrize(
    ("bound", "name", "expected"),
    [
        pytest.param("", "", [], id="module-level"),
        pytest.param("", "Selected", [9, 11], id="class-name"),
        pytest.param("6 14", "", [9, 11], id="selected-class"),
        pytest.param("1 5", "Other", [4], id="other-class"),
    ],
)
def test_property_hits_follow_class_bound(tmp_path: Path, capsys, bound: str, name: str, expected: list[int]) -> None:
    """Setter and deleter lines are reported for the selected class only, and for module-level functions without one."""
    source = _write(tmp_path / "provider.py", _PROPERTY_SOURCE)

    code, out, err = _run(
        capsys, "--kind", "property", "--file", source, "--name", "old", "--class-range", bound, "--class-name", name
    )

    assert (code, err) == (0, "")
    assert out.splitlines() == [f"{source}:{n}:{_PROPERTY_SOURCE.split(chr(10))[n - 1]}" for n in expected]


def test_property_survives_optional_rebinding(tmp_path: Path, capsys) -> None:
    """A branch-local replacement hides the getter only along paths taking that branch."""
    text = (
        "class C:\n    @property\n    def old(self): ...\n"
        "    if TYPE_CHECKING:\n        old = property()\n"
        "        @old.setter\n        def other(self, value): ...\n"
        "    @old.setter\n    def old(self, value): ...\n"
    )
    source = _write(tmp_path / "provider.py", text)
    result = _run(capsys, "--kind", "property", "--file", source, "--name", "old", "--class-name", "C")
    assert result == (0, f"{source}:8:    @old.setter\n", "")


def test_property_ignores_other_names_and_getters(tmp_path: Path, capsys) -> None:
    """``@older.setter`` and the ``@property`` getter are not renamed sites for ``old``."""
    source = _write(tmp_path / "provider.py", _PROPERTY_SOURCE)

    _, out, _ = _run(capsys, "--kind", "property", "--file", source, "--name", "old")

    texts = out.replace(source, "")
    assert "older" not in texts
    assert "@property" not in texts
    assert "def old" not in texts


def test_property_never_scans_stub(tmp_path: Path, capsys) -> None:
    """A property search reads the definition file only; a sibling ``.pyi`` holding a setter is not reported."""
    source = _write(tmp_path / "provider.py", "def old(): ...\n@old.setter\ndef old(v): ...\n")
    _write(tmp_path / "provider.pyi", "def old(): ...\n@old.setter\ndef old(v): ...\n")

    _, out, _ = _run(capsys, "--kind", "property", "--file", source, "--name", "old")

    assert out.splitlines() == [f"{source}:2:@old.setter"]


@pytest.mark.parametrize(
    ("bound", "name", "expected"),
    [
        pytest.param("", "", [], id="module-level"),
        pytest.param("", "Selected", [6, 8], id="class-name"),
        pytest.param("4 9", "", [6, 8], id="selected-class"),
    ],
)
def test_overload_hits_are_definition_lines_inside_bound(
    tmp_path: Path, capsys, bound: str, name: str, expected: list[int]
) -> None:
    """Each stub's ``def`` line in the selected class is reported, the undecorated implementation never."""
    source = _write(tmp_path / "provider.py", _OVERLOAD_SOURCE)

    code, out, err = _run(
        capsys, "--kind", "overload", "--file", source, "--name", "old", "--class-range", bound, "--class-name", name
    )

    lines = _OVERLOAD_SOURCE.split("\n")
    assert (code, err) == (0, "")
    assert out.splitlines() == [f"{source}:{n}:{lines[n - 1]}" for n in expected]


def test_range_selects_same_class_in_stub(tmp_path: Path, capsys) -> None:
    """Source line numbers identify the class whose name selects the stub scope."""
    source = _write(tmp_path / "provider.py", _OVERLOAD_SOURCE)
    stub = _write(
        tmp_path / "provider.pyi",
        "@overload\ndef old(x: int): ...\nclass Selected:\n    @overload\n    def old(self): ...\n",
    )

    _, out, _ = _run(capsys, "--kind", "overload", "--file", source, "--name", "old", "--class-range", "4 9")

    assert out.splitlines() == [
        f"{source}:6:    def old(self, x: int): ...",
        f"{source}:8:    def old(self, x: str): ...",
        f"{stub}:5:    def old(self): ...",
    ]


@pytest.mark.parametrize(
    ("prefix", "hit"),
    [
        pytest.param("from typing import overload\nif False: overload = None", True, id="dead-assignment"),
        pytest.param("from cache import overload\nif False: from typing import overload", False, id="dead-import"),
        pytest.param("from typing import overload\noverload: object", True, id="annotation"),
    ],
)
def test_overload_follows_runtime_bindings(tmp_path, capsys, prefix, hit) -> None:
    """Only executed assignments and imports change decorator resolution."""
    source = _write(tmp_path / "provider.py", f"{prefix}\n@overload\ndef old(): ...\n")
    expected = f"{source}:4:def old(): ...\n" if hit else ""
    assert _run(capsys, "--kind", "overload", "--file", source, "--name", "old") == (0, expected, "")


def test_property_requires_prior_class_binding(tmp_path, capsys) -> None:
    """A global property referenced before the selected getter belongs to another symbol."""
    source = _write(
        tmp_path / "provider.py",
        "old = property()\nclass C:\n    @old.getter\n    def other(self): ...\n    @property\n    def old(self): ...\n    @old.setter\n    def old(self, value): ...\n",
    )
    assert _run(capsys, "--kind", "property", "--file", source, "--name", "old", "--class-name", "C") == (
        0,
        f"{source}:7:    @old.setter\n",
        "",
    )


def test_range_requires_qualified_class_identity(tmp_path, capsys) -> None:
    """An identically named class in another owner cannot satisfy a stale bound."""
    source = _write(
        tmp_path / "provider.py",
        "class A:\n    class Item: ...\nclass B:\n    class Item:\n        @overload\n        def old(self): ...\n",
    )
    code, out, err = _run(
        capsys,
        "--kind",
        "overload",
        "--file",
        source,
        "--name",
        "old",
        "--class-name",
        "A.Item",
        "--class-range",
        "4 6",
    )
    assert (code, out) == (1, "")
    assert "no class A.Item" in err


def test_missing_stub_is_silent(tmp_path: Path, capsys) -> None:
    """A definition file without a ``.pyi`` sibling still searches cleanly."""
    source = _write(tmp_path / "provider.py", "@overload\ndef old(): ...\n")

    code, out, err = _run(capsys, "--kind", "overload", "--file", source, "--name", "old")

    assert (code, err) == (0, "")
    assert out.splitlines() == [f"{source}:2:def old(): ..."]


def test_stub_is_skipped_when_definition_file_is_not_py(tmp_path: Path, capsys) -> None:
    """Only ``.py`` has a sibling stub: a ``.pyi`` definition file never derives ``.pyi.pyi``."""
    source = _write(tmp_path / "provider.pyi", "@overload\ndef old(): ...\n")
    _write(tmp_path / "provider.pyi.pyi", "@overload\ndef old(): ...\n")

    _, out, _ = _run(capsys, "--kind", "overload", "--file", source, "--name", "old")

    assert out.splitlines() == [f"{source}:2:def old(): ..."]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("@overload\nasync def old(x: int): ...\n", [2], id="async"),
        pytest.param("@overload\ndef  old(x: int): ...\n", [2], id="two-spaces-after-def"),
        pytest.param("@overload\ndef old (x: int): ...\n", [2], id="space-before-parenthesis"),
        pytest.param("@overload\n\n# note\ndef old(x): ...\n", [4], id="gap-below-decorator"),
        pytest.param("@overload\n@staticmethod\ndef old(x): ...\n", [3], id="another-decorator-between"),
        pytest.param("import typing as t\n@t.overload\ndef old(x): ...\n", [3], id="module-alias"),
        pytest.param("from typing import overload as ov\n@ov\ndef old(x): ...\n", [3], id="name-alias"),
        pytest.param(
            "from functools import lru_cache as mark\n@mark\ndef old(): ...\nfrom typing import overload as mark\n",
            [],
            id="future-alias",
        ),
        pytest.param(
            "from typing import overload as mark\n@mark\ndef old(): ...\nmark = cache\n@mark\ndef old(): ...\n",
            [3],
            id="rebound-alias",
        ),
        pytest.param("import typing as t\nimport other as t\n@t.overload\ndef old(): ...\n", [], id="rebound-module"),
        pytest.param("@staticmethod\ndef old(x): ...\n", [], id="other-decorator"),
        pytest.param("@registry.overload\ndef old(x): ...\n", [], id="foreign-overload-attribute"),
        pytest.param("@overload\ndef old_helper(x): ...\n", [], id="longer-name"),
        pytest.param("# @overload\ndef old(x): ...\n", [], id="commented-decorator"),
        pytest.param('note = """\n@overload\ndef old(x): ...\n"""\n', [], id="inside-string"),
    ],
)
def test_overload_reports_exactly_decorated_definitions(tmp_path: Path, capsys, text: str, expected: list[int]) -> None:
    """Every ``overload``-decorated ``def`` of the name is a hit however it is spaced; look-alike text never is."""
    source = _write(tmp_path / "provider.py", text)

    code, out, err = _run(capsys, "--kind", "overload", "--file", source, "--name", "old")

    assert (code, err) == (0, "")
    assert out.splitlines() == [f"{source}:{n}:{text.split(chr(10))[n - 1]}" for n in expected]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("def old(): ...\n@old.getter\ndef old(): ...\n", [2], id="getter"),
        pytest.param("def old(): ...\n@old.setter\nclass Setter: ...\n", [2], id="callable-class"),
        pytest.param("def old(): ...\n@ old . setter\ndef old(v): ...\n", [2], id="spaced-decorator"),
        pytest.param('usage = "@old.setter"\n', [], id="string-literal"),
        pytest.param("# @old.setter\n", [], id="comment"),
        pytest.param("@registry.old.setter\ndef other(v): ...\n", [], id="attribute-of-another-object"),
        pytest.param("@old.setter_for(int)\ndef other(v): ...\n", [], id="longer-attribute"),
    ],
)
def test_property_reports_exactly_decorators(tmp_path: Path, capsys, text: str, expected: list[int]) -> None:
    """Only a decorator on the named property is a hit: quoted, commented and foreign spellings must stay unedited."""
    source = _write(tmp_path / "provider.py", text)

    code, out, err = _run(capsys, "--kind", "property", "--file", source, "--name", "old")

    assert (code, err) == (0, "")
    assert out.splitlines() == [f"{source}:{n}:{text.split(chr(10))[n - 1]}" for n in expected]


@pytest.mark.parametrize("kind", ["property", "overload"])
def test_name_is_not_treated_as_pattern(tmp_path: Path, capsys, kind: str) -> None:
    """Regular-expression metacharacters in ``--name`` select nothing beyond the literal name."""
    source = _write(tmp_path / "provider.py", "@overload\ndef old(): ...\n@old.setter\ndef old(v): ...\n")

    assert _run(capsys, "--kind", kind, "--file", source, "--name", "o.d") == (0, "", "")


@pytest.mark.parametrize("kind", ["property", "overload"])
@pytest.mark.parametrize(
    "text",
    [
        pytest.param("@old.setter\ndef old(:\n", id="syntax-error"),
        pytest.param("x = '\0'\n", id="null-byte"),
    ],
)
def test_unparsable_definition_file_exits_one(tmp_path: Path, capsys, kind: str, text: str) -> None:
    """A file the parser refuses is a failure that names the file, never an empty search."""
    source = _write(tmp_path / "provider.py", text)

    code, out, err = _run(capsys, "--kind", kind, "--file", source, "--name", "old")

    assert (code, out) == (1, "")
    assert err.startswith(f"! find_decorated_refs: cannot parse {source} (")
    assert err.count("\n") == 1


def test_unparsable_stub_exits_one_without_partial_hits(tmp_path: Path, capsys) -> None:
    """A damaged ``.pyi`` names itself and withholds the ``.py`` hits, so a partial list never looks complete."""
    source = _write(tmp_path / "provider.py", "@overload\ndef old(): ...\n")
    stub = _write(tmp_path / "provider.pyi", "def old(:\n")

    code, out, err = _run(capsys, "--kind", "overload", "--file", source, "--name", "old")

    assert (code, out) == (1, "")
    assert err.startswith(f"! find_decorated_refs: cannot parse {stub} (")


def test_line_numbers_match_parser(tmp_path: Path, capsys) -> None:
    """A form feed, a byte-order mark or a CRLF ending shifts no line number and leaves no carriage return behind."""
    source = _write(
        tmp_path / "provider.py", "\ufeffx = 1  # a\x0cb\r\ndef old(): ...\r\n@old.setter\r\ndef old(v): ...\r\n"
    )

    _, out, _ = _run(capsys, "--kind", "property", "--file", source, "--name", "old")

    assert out == f"{source}:3:@old.setter\n"


class TestSymbolScope:
    """Only the definitions sharing the renamed symbol's scope are hits; same-name members elsewhere stay untouched."""

    def test_nested_class_descriptor_is_not_hit(self, tmp_path: Path, capsys) -> None:
        """Renaming ``A.old`` never reports ``@old.getter`` of the nested ``A.B.old`` inside A's line range."""
        text = (
            "class A:\n    @property\n    def old(self): ...\n    @old.setter\n    def old(self, v): ...\n"
            "    class B:\n        @property\n        def old(self): ...\n        @old.getter\n        def old(self): ...\n"
        )
        source = _write(tmp_path / "provider.py", text)

        code, out, _ = _run(capsys, "--kind", "property", "--file", source, "--name", "old", "--class-range", "1 10")

        assert (code, out) == (0, f"{source}:4:    @old.setter\n")

    def test_stub_other_class_overloads_are_not_hit(self, tmp_path: Path, capsys) -> None:
        """Renaming ``A.run`` reports the stub's ``A.run`` overloads, never ``B.run`` behind an aliased decorator."""
        source = _write(tmp_path / "provider.py", "class A:\n    def run(self, x): return x\n")
        stub_text = (
            "from typing import overload as ov\nclass A:\n    @ov\n    def run(self, x: int) -> int: ...\n"
            "class B:\n    @ov\n    def run(self, x: str) -> str: ...\n"
        )
        stub = _write(tmp_path / "provider.pyi", stub_text)

        code, out, _ = _run(
            capsys, "--kind", "overload", "--file", source, "--name", "run", "--class-range", "1 2", "--class-name", "A"
        )

        assert (code, out) == (0, f"{stub}:4:    def run(self, x: int) -> int: ...\n")

    def test_class_decorator_uses_bindings_visible_at_definition(self, tmp_path: Path, capsys) -> None:
        """Only imports visible while the class executes can identify its overloads."""
        source = _write(
            tmp_path / "provider.py",
            "match value:\n    case _:\n        pass\n"
            "from typing import overload as mark\nclass Selected:\n"
            "    @mark\n    def old(self): ...\n"
            "    from functools import lru_cache as mark\n    @mark\n    def old(self): ...\n"
            "from typing import overload as mark\n",
        )
        code, out, err = _run(
            capsys, "--kind", "overload", "--file", source, "--name", "old", "--class-name", "Selected"
        )
        assert (code, out, err) == (0, f"{source}:7:    def old(self): ...\n", "")

    def test_overload_alias_in_unrelated_function_is_not_overload(self, tmp_path: Path, capsys) -> None:
        """A function-local ``overload as mark`` does not make a module-level ``@mark`` an overload."""
        text = "def setup():\n    from typing import overload as mark\n@mark\ndef old(): ...\n"
        source = _write(tmp_path / "provider.py", text)

        assert _run(capsys, "--kind", "overload", "--file", source, "--name", "old") == (0, "", "")

    def test_missing_named_source_class_matches_documented_exit(self, tmp_path: Path, capsys) -> None:
        """An empty range still requires the selected class in the source file."""
        source = _write(tmp_path / "provider.py", "@old.setter\ndef change(v): ...\n")
        code, out, err = _run(
            capsys,
            "--kind",
            "property",
            "--file",
            source,
            "--name",
            "old",
            "--class-range",
            "",
            "--class-name",
            "Missing",
        )
        assert (code, out) == (1, "")
        assert "no class Missing" in err
        readme = Path(find_decorated_refs.__file__).with_name("README.md").read_text(encoding="utf-8")
        rows = [line.split("|") for line in readme.splitlines() if line.startswith("| `find_decorated_refs.py`")]
        assert "missing source class" in rows[0][-2]
        assert "neither a range nor a class name" in rows[1][2]

    def test_missing_bounded_class_stops(self, tmp_path: Path, capsys) -> None:
        """A range naming no class is an unknown class body, never a search of the whole file."""
        source = _write(tmp_path / "provider.py", _PROPERTY_SOURCE)

        code, out, err = _run(capsys, "--kind", "property", "--file", source, "--name", "old", "--class-range", "2 3")

        assert (code, out) == (1, "")
        assert err.startswith("! find_decorated_refs: no class (any name) spans lines 2-3")


@pytest.mark.parametrize(
    ("kind", "text", "line"),
    [
        pytest.param(
            "property",
            "class A:\n    def old(): ...\n    @(\n        old\n    ).setter\n    def old(v): ...\n",
            4,
            id="property",
        ),
        pytest.param("overload", "@overload\nasync \\\n  def old(): ...\n", 3, id="overload-async"),
    ],
)
def test_hit_line_holds_renamed_identifier(tmp_path: Path, capsys, kind: str, text: str, line: int) -> None:
    """A decorator or ``def`` split over lines reports the line holding the name to edit, not the first line."""
    source = _write(tmp_path / "provider.py", text)
    scope = ["--class-name", "A"] if kind == "property" else []

    _, out, _ = _run(capsys, "--kind", kind, "--file", source, "--name", "old", *scope)

    assert out == f"{source}:{line}:{text.split(chr(10))[line - 1]}\n"


def test_encoding_python_rejects_is_parse_failure(tmp_path: Path, capsys) -> None:
    """A stub declaring an encoding Python does not know is unsearchable, never searched as replaced text."""
    source = _write(tmp_path / "provider.py", "def old(): ...\n")
    stub = tmp_path / "provider.pyi"
    stub.write_bytes(b"# coding: nonesuch\n@overload\ndef old(): ...\n")

    code, out, err = _run(capsys, "--kind", "overload", "--file", source, "--name", "old")

    assert (code, out) == (1, "")
    assert err.startswith(f"! find_decorated_refs: cannot parse {stub} (")


def test_no_hits_is_completed_search(tmp_path: Path, capsys) -> None:
    """Nothing to rename is exit 0 with no output, the same outcome ``grep`` reported to the skill."""
    source = _write(tmp_path / "provider.py", "def old(): ...\n")

    assert _run(capsys, "--kind", "property", "--file", source, "--name", "old") == (0, "", "")


@pytest.mark.parametrize("kind", ["property", "overload"])
def test_unreadable_definition_file_exits_one(tmp_path: Path, capsys, kind: str) -> None:
    """A missing definition file is an error the skill can route, never an empty answer."""
    missing = str(tmp_path / "gone.py")

    code, out, err = _run(capsys, "--kind", kind, "--file", missing, "--name", "old")

    assert (code, out) == (1, "")
    assert err.startswith(f"! find_decorated_refs: cannot read {missing}")


@pytest.mark.parametrize(
    "bound",
    [
        pytest.param("9 4", id="inverted"),
        pytest.param("4", id="one-number"),
        pytest.param("4 9 12", id="three-numbers"),
        pytest.param("a b", id="not-integers"),
        pytest.param("0 5", id="zero-start"),
        pytest.param("-3 5", id="negative"),
    ],
)
def test_malformed_class_range_is_usage_error(tmp_path: Path, capsys, bound: str) -> None:
    """A range that is not two ordered positive integers exits 2 before any file is read."""
    source = _write(tmp_path / "provider.py", "@old.setter\n")

    with pytest.raises(SystemExit) as raised:
        find_decorated_refs.main(["--kind", "property", "--file", source, "--name", "old", "--class-range", bound])

    assert raised.value.code == 2
    assert "--class-range" in capsys.readouterr().err


def test_empty_name_is_usage_error(tmp_path: Path, capsys) -> None:
    """An empty old name (a lost sentinel) is refused instead of reporting a misleading empty search."""
    source = _write(tmp_path / "provider.py", "@old.setter\n")

    with pytest.raises(SystemExit) as raised:
        find_decorated_refs.main(["--kind", "property", "--file", source, "--name", ""])

    assert raised.value.code == 2
    assert "--name" in capsys.readouterr().err


def test_unknown_kind_is_usage_error(tmp_path: Path) -> None:
    """Only ``property`` and ``overload`` exist."""
    source = _write(tmp_path / "provider.py", "x = 1\n")

    with pytest.raises(SystemExit) as raised:
        find_decorated_refs.main(["--kind", "classmethod", "--file", source, "--name", "old"])

    assert raised.value.code == 2


def test_script_runs_isolated_and_prints_utf8(tmp_path: Path) -> None:
    """``python -I`` launches the helper and non-ASCII source text reaches stdout as UTF-8."""
    source = _write(tmp_path / "provider.py", "def old(): ...\n@old.setter  # größe ✓\ndef old(v): ...\n")

    result = subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), "--kind", "property", "--file", source, "--name", "old"],
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout == f"{source}:2:@old.setter  # größe ✓\n".encode()
