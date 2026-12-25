"""Tests for ``bin/rename_caller_preflight.py`` — the caller verification ``rename-refs`` runs before any edit.

The external ``codemap-py query symbols`` call is the only boundary replaced: ``find_on_path`` and ``run_text`` are
patched at call time, everything else (saved sentinels, source files, range checks, the written inventory) is real and
lives under ``tmp_path``. The failure strings are asserted byte for byte because the skill routes on them.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import _sentinel_io
import pytest
import rename_caller_preflight
from _host_skips import skip_file_symlink_unavailable

_SESSION = "recipe"
_LAUNCHER = "C:/tools/codemap-py.cmd"
_TARGET = "provider::old"
_IMPORT = "from provider import old\n"
_USE = f"{_IMPORT}def use():\n    old()\n"
_CALLER = {"caller": "consumer::use", "module": "consumer", "path": "consumer.py"}
_FRESH = {"index": {"query_complete": True, "stale": False}}


def _rdeps(*rows: dict, target: str = _TARGET) -> str:
    """Return a saved ``fn-rdeps`` answer for ``target`` the way the index prints it."""
    return json.dumps({"qname": target, "resolved_qname": target, "called_by": list(rows), "count": len(rows)})


class _Project:
    """A saved rename state under ``tmp_path``: the sentinels the skill wrote and the source the callers live in."""

    def __init__(self, tmp_path: Path) -> None:
        """Create the repository root and the sentinel directory."""
        self.root = tmp_path / "proj"
        self.root.mkdir()
        self.sentinels = tmp_path / "sentinels"
        self.sentinels.mkdir()
        self.prefix = str(self.sentinels / "codemap-proj")
        self.select(_TARGET)
        self.save("rdeps-json", _rdeps(_CALLER))

    def select(self, target: str) -> None:
        """Record the selected symbol independently of its saved caller answer."""
        module, name = target.split("::")
        self.save("sym-module", module)
        self.save("sym-qname", name)

    @property
    def output(self) -> Path:
        """Return the path of the caller-ranges inventory."""
        return self.sentinels / f"codemap-proj-caller-ranges-{_SESSION}"

    def save(self, name: str, text: str) -> None:
        """Write one sentinel the way the skill's blocks do (value plus a newline)."""
        (self.sentinels / f"codemap-proj-{name}-{_SESSION}").write_text(text + "\n", encoding="utf-8")

    def run(self, query: mock.Mock, *, launcher: str | None = _LAUNCHER, source: str = _USE) -> int:
        """Run the helper against ``consumer.py`` holding ``source`` with the index query replaced by ``query``."""
        (self.root / "consumer.py").write_text(source, encoding="utf-8")
        with (
            mock.patch("rename_caller_preflight.find_on_path", return_value=launcher, autospec=True),
            mock.patch("rename_caller_preflight.run_text", side_effect=query, autospec=True),
        ):
            return rename_caller_preflight.main([self.prefix, _SESSION, str(self.root)])

    def stop(self, query: mock.Mock, **kwargs: object) -> str:
        """Run the helper expecting a routed stop and return its exact message."""
        with pytest.raises(SystemExit) as raised:
            self.run(query, **kwargs)
        assert isinstance(raised.value.code, str)
        return raised.value.code


@pytest.fixture
def project(tmp_path: Path) -> _Project:
    """Return a saved rename state with one caller, ``consumer::use``, and a recorded old reference."""
    return _Project(tmp_path)


@skip_file_symlink_unavailable
@mock.patch.object(_sentinel_io, "_COLLAPSES_PARENT_SEGMENTS", True)
def test_linked_session_preserves_existing_caller_ranges(
    project: _Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reject the original session entry before walking its path or clearing previous ranges."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    link = tmp_path / "rename-state-shared"
    link.symlink_to(project.sentinels, target_is_directory=True)
    project.prefix = str(link / "codemap-proj")
    project.output.write_bytes(b"keep")

    assert "refusing session directory" in project.stop(mock.Mock(), launcher=None)
    assert project.output.read_bytes() == b"keep"


def _symbols_answer(
    *,
    complete: bool | None = True,
    stale: bool | None = False,
    name: str = "use",
    start: int = 2,
    end: int = 3,
    path: str = "consumer.py",
) -> mock.Mock:
    """Return a mocked query yielding the documented ``symbols`` JSON shape for one definition."""
    payload = {
        "path": path,
        "symbols": [{"qualified_name": name, "start_line": start, "end_line": end}],
        "index": {"query_complete": complete, "stale": stale},
    }
    return mock.Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), ""))


def _index(answers: dict[str, subprocess.CompletedProcess[str]]) -> Callable[..., subprocess.CompletedProcess[str]]:
    """Return a query that answers for the indexed modules and fails like the index does for any other name."""

    def query(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        module = command[-1]
        if module in answers:
            return answers[module]
        raise subprocess.CalledProcessError(3, command, output='{"error": "module not indexed"}', stderr="")

    return query


def test_all_callers_resolve_to_saved_inventory(project: _Project, capsys) -> None:
    """A verified caller is written with its range and source, and the run reports the count and the path."""
    assert project.run(_symbols_answer()) == 0

    rows = json.loads(project.output.read_text(encoding="utf-8"))
    assert rows == [{**_CALLER, "start_line": 2, "end_line": 3, "source": "def use():\n    old()"}]
    assert capsys.readouterr().out == f"PREFLIGHT_CALLERS=1\n{project.output}\n"


def test_inventory_refuses_hard_link_planted_during_query(project: _Project) -> None:
    """Publishing ranges leaves the original inode untouched."""
    original = project.root / "other"
    original.write_bytes(b"keep")

    def plant_link(*args, **kwargs):
        project.output.hardlink_to(original)
        return _symbols_answer().return_value

    message = project.stop(mock.Mock(side_effect=plant_link))
    assert original.read_bytes() == b"keep"
    assert message.startswith("! caller preflight unavailable: caller-ranges")


@mock.patch("os.link", autospec=True, side_effect=OSError(errno.ENOTSUP, "no hard links"))
def test_inventory_publishes_without_hard_links(link, project: _Project) -> None:
    """A writable volume can receive an empty inventory without hard-link support."""
    project.save("rdeps-json", _rdeps())
    assert project.run(mock.Mock()) == 0
    assert project.output.read_bytes() == b"[]\n"


@mock.patch("os.link", autospec=True, side_effect=OSError(errno.ENOTSUP, "no hard links"))
def test_linkless_publication_excludes_concurrent_preflight(link, project, monkeypatch) -> None:
    """Starting another preflight during publication cannot replace the first run's claim."""
    replace = os.replace
    competing = project.sentinels / "other"
    competing.write_bytes(b"other")

    def interleave(source, destination):
        if destination == project.output and source != competing:
            project.output.unlink(missing_ok=True)
            with pytest.raises(FileExistsError):
                rename_caller_preflight._publish_ranges(competing, project.output)
        return replace(source, destination)

    monkeypatch.setattr(os, "replace", interleave)
    project.save("rdeps-json", _rdeps())
    assert project.run(mock.Mock()) == 0
    assert project.output.read_bytes() == b"[]\n"
    assert competing.read_bytes() == b"other"


def test_inventory_uses_unix_newlines(project: _Project) -> None:
    """The sentinel ends in one ``\\n`` on every OS, so a shell reader never sees a carriage return."""
    project.run(_symbols_answer())

    data = project.output.read_bytes()
    assert data.endswith(b"]\n")
    assert b"\r" not in data


def test_each_caller_module_is_queried_once(project: _Project) -> None:
    """Two callers in one module cost a single ``symbols`` query."""
    source = f"{_USE}def again():\n    old()\n"
    project.save("rdeps-json", _rdeps(_CALLER, {**_CALLER, "caller": "consumer::again"}))
    payload = {
        "path": "consumer.py",
        "symbols": [
            {"qualified_name": "use", "start_line": 2, "end_line": 3},
            {"qualified_name": "again", "start_line": 4, "end_line": 5},
        ],
        "index": {"query_complete": True, "stale": False},
    }
    query = mock.Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), ""))

    project.run(query, source=source)

    assert query.call_count == 1
    assert query.call_args.args[0][1:] == ["query", "--timeout", "20", "symbols", "consumer"]
    assert len(json.loads(project.output.read_text(encoding="utf-8"))) == 2


def test_resolved_launcher_reaches_subprocess_unchanged(project: _Project) -> None:
    """A PATHEXT-resolved command path is passed to the bounded runner exactly as ``find_on_path`` returned it."""
    query = _symbols_answer()

    project.run(query)

    assert project.output.exists()
    assert query.call_args.args[0][0] == _LAUNCHER


@pytest.mark.parametrize(
    ("status", "data", "expected"),
    [
        pytest.param(0, b'{"symbols": []}', {"symbols": []}, id="indexed"),
        pytest.param(3, b'{"error": "module not indexed"}', None, id="absent"),
    ],
)
def test_batch_launcher_preserves_query_and_decodes_answer(tmp_path, status, data, expected):
    """The bounded runner gets a quoted Windows command and supplies bytes for both successful and absent answers."""
    launcher = str(tmp_path / "R&D" / "codemap-py.cmd")
    preflight = rename_caller_preflight._Preflight(launcher, str(tmp_path), False, _TARGET)
    answer = subprocess.CompletedProcess([], status, data, b"")
    with mock.patch("codemap_py._process.run_bounded", autospec=True, return_value=answer) as run:
        assert preflight.symbols("consumer") == expected
    assert run.call_args.args[0] == f'"{launcher}" "query" "--timeout" "20" "symbols" "consumer"'
    assert run.call_args.kwargs["cwd"] == str(tmp_path)
    assert run.call_args.kwargs["timeout"] == 25


def test_missing_launcher_stops_without_query(project: _Project) -> None:
    """An absent executable is a routed stop before any query, and it removes a stale inventory."""
    project.save("caller-ranges", "stale")
    query = _symbols_answer()

    message = project.stop(query, launcher=None)

    assert message == "! caller preflight unavailable: codemap-py launcher not found"
    query.assert_not_called()
    assert not project.output.exists()


@pytest.mark.parametrize(
    ("complete", "stale"),
    [
        pytest.param(False, True, id="stale"),
        pytest.param(False, False, id="degraded"),
    ],
)
def test_recorded_decision_accepts_incomplete_coverage_for_verified_caller(
    project: _Project, capsys, complete: bool, stale: bool
) -> None:
    """The recorded proceed decision accepts incomplete metadata for a source-verified unique caller and says so."""
    project.save("rename-PROCEED_STALE", "true")

    project.run(_symbols_answer(complete=complete, stale=stale))

    assert json.loads(project.output.read_text(encoding="utf-8"))[0]["source"] == "def use():\n    old()"
    coverage = {"query_complete": complete, "stale": stale}
    assert capsys.readouterr().out.splitlines()[0] == (
        f"⚠ caller preflight used Proceed anyway: consumer::use — {coverage}"
    )


@pytest.mark.parametrize(
    ("complete", "stale"),
    [
        pytest.param(False, True, id="stale"),
        pytest.param(None, None, id="unknown"),
    ],
)
def test_unrecorded_decision_rejects_incomplete_coverage(project: _Project, complete, stale) -> None:
    """Without the user's recorded decision, unverifiable coverage stops with the coverage metadata in the message."""
    message = project.stop(_symbols_answer(complete=complete, stale=stale))

    assert (
        message == f"! caller preflight unavailable: consumer::use — {{'query_complete': {complete}, 'stale': {stale}}}"
    )
    assert not project.output.exists()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param(
            _symbols_answer(name="other"), "! caller preflight missing/ambiguous: consumer::use", id="not-found"
        ),
        pytest.param(
            _symbols_answer(path="elsewhere.py"), "! caller preflight missing/ambiguous: consumer::use", id="other-path"
        ),
        pytest.param(_symbols_answer(end=99), "! caller preflight invalid range: consumer::use", id="range-past-file"),
    ],
)
def test_unresolved_caller_stops_with_identity(project: _Project, answer: mock.Mock, expected: str) -> None:
    """A caller the index cannot place on exactly one valid range leaves no inventory and names itself."""
    project.save("caller-ranges", "stale")

    assert project.stop(answer) == expected
    assert not project.output.exists()


def test_ambiguous_definition_is_rejected(project: _Project) -> None:
    """Two indexed definitions with one qualified name cannot be told apart, so the caller is refused."""
    payload = {
        "path": "consumer.py",
        "symbols": [{"qualified_name": "use", "start_line": 2, "end_line": 3}] * 2,
        "index": {"query_complete": True, "stale": False},
    }
    query = mock.Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(payload), ""))

    assert project.stop(query) == "! caller preflight missing/ambiguous: consumer::use"


@pytest.mark.parametrize(
    ("failure", "diagnostic"),
    [
        pytest.param(
            subprocess.CalledProcessError(3, "query", stderr='{"error":"not indexed"}'),
            '{"error":"not indexed"}',
            id="query-error",
        ),
        pytest.param(subprocess.TimeoutExpired("query", 25, stderr=b"timed out"), "timed out", id="timeout"),
        pytest.param(subprocess.CompletedProcess([], 0, "not json", ""), "Expecting value", id="malformed-json"),
        pytest.param(
            subprocess.CompletedProcess([], 0, '{"error":"not indexed"}', ""), "not indexed", id="error-payload"
        ),
        pytest.param(subprocess.CompletedProcess([], 0, '{"index":{}}', ""), "{}", id="missing-keys"),
    ],
)
def test_query_failures_produce_routed_stop(project: _Project, failure: object, diagnostic: str) -> None:
    """Query errors expose a bounded diagnostic and never leave a traceback or reusable caller ranges."""
    query = mock.Mock(side_effect=failure) if isinstance(failure, Exception) else mock.Mock(return_value=failure)
    project.save("caller-ranges", "stale")

    message = project.stop(query)

    assert message.startswith("! caller preflight unavailable: consumer::use — ")
    assert diagnostic in message
    assert not project.output.exists()


def test_diagnostic_is_cut_at_four_hundred_characters(project: _Project) -> None:
    """A long query stderr cannot flood the routed stop."""
    query = mock.Mock(side_effect=subprocess.CalledProcessError(3, "query", stderr="x" * 1000))

    message = project.stop(query)

    assert message == "! caller preflight unavailable: consumer::use — " + "x" * 400


def test_unreadable_inventory_is_routed_stop(project: _Project) -> None:
    """A missing saved ``fn-rdeps`` answer stops with the placeholder identity instead of a traceback."""
    (project.sentinels / f"codemap-proj-rdeps-json-{_SESSION}").unlink()

    message = project.stop(_symbols_answer())

    assert message.startswith("! caller preflight unavailable: saved inventory — ")


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(f"{_IMPORT}def use():\n    other()\n", id="no-old-call"),
        pytest.param(f'{_IMPORT}def use():\n    note = "old()"\n', id="call-only-in-string"),
    ],
)
def test_override_requires_expected_call(project: _Project, source: str) -> None:
    """Stale permission never licenses a caller range whose saved source lacks the old call."""
    project.save("rename-PROCEED_STALE", "true")

    message = project.stop(_symbols_answer(complete=False, stale=True), source=source)

    assert message == "! caller preflight source mismatch: consumer::use"
    assert not project.output.exists()


def test_override_rejects_replaced_caller_definition(project: _Project) -> None:
    """A different function in the stale range cannot impersonate an indexed caller by calling the old name."""
    project.save("rename-PROCEED_STALE", "true")

    message = project.stop(
        _symbols_answer(complete=False, stale=True), source=f"{_IMPORT}def unrelated():\n    old()\n"
    )

    assert message == "! caller preflight source mismatch: consumer::use"
    assert not project.output.exists()


def test_override_accepts_call_in_partially_parseable_module(project: _Project) -> None:
    """Unrelated syntax damage does not veto a uniquely indexed caller with the expected saved call."""
    project.save("rename-PROCEED_STALE", "true")

    project.run(_symbols_answer(complete=False, stale=False), source=f"{_USE}\nsyntax ???\n")

    assert project.output.exists()


def test_damage_above_caller_is_unverifiable(project: _Project) -> None:
    """Broken text above the caller hides its imports, so its callee cannot be known and the run stops."""
    project.save("rename-PROCEED_STALE", "true")

    message = project.stop(_symbols_answer(complete=False, stale=True, start=3, end=4), source=f"syntax ???\n{_USE}")

    assert message.startswith("! caller preflight unavailable: consumer::use — ")
    assert not project.output.exists()


@pytest.mark.parametrize(
    ("source", "start"),
    [
        pytest.param(
            f"{_IMPORT}def replace():\n    global old\n    from other import old\n"
            "def use():\n    replace()\n    old()\n",
            5,
            id="global-import",
        ),
        pytest.param(
            f"{_IMPORT}def remove():\n    global old\n    del old\ndef use():\n    old()\n", 5, id="global-delete"
        ),
        pytest.param(
            "def use():\n    from provider import old\n    def replace():\n        nonlocal old\n"
            "        old = len\n    replace()\n    old()\n",
            1,
            id="nonlocal-reassignment",
        ),
        pytest.param(
            f"{_IMPORT}def use():\n    type old = int\n    old()\n",
            2,
            id="local-type-alias",
            marks=pytest.mark.skipif(sys.version_info < (3, 12), reason="type statements require Python 3.12"),
        ),
        pytest.param(f"{_IMPORT}def use(old): return old()\n", 2, id="parameter"),
        pytest.param(f"{_IMPORT}def use(items): return [old() for old in items]\n", 2, id="comprehension"),
        pytest.param(
            "from unrelated import old\nif False: from provider import old\ndef use(): old()\n", 3, id="dead-import"
        ),
        pytest.param(f"{_IMPORT}def use():\n    if False: old()\n", 2, id="dead-call"),
        pytest.param(f"{_IMPORT}def use():\n    old = lambda: 5\n    return old()\n", 2, id="assignment"),
        pytest.param(
            "from unrelated import old\n@old()\ndef use():\n    from provider import old\n", 3, id="decorator"
        ),
        pytest.param("from unrelated import old\ndef use(x=old()):\n    from provider import old\n", 2, id="default"),
    ],
)
def test_call_requires_visible_import(project, source, start) -> None:
    """Local shadows and definition-time expressions cannot prove an unrelated call."""
    answer = _symbols_answer(start=start, end=len(source.splitlines())).return_value
    query = mock.Mock(side_effect=_index({"consumer": answer}))
    assert project.stop(query, source=source) == "! caller preflight source mismatch: consumer::use"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("    class D:\n        def old(self): pass\n        def run(self): self.old()", id="local-class"),
        pytest.param("    def inner(self): self.old()", id="local-function"),
    ],
)
def test_nested_receiver_cannot_verify_outer_method(project, body) -> None:
    """Only the selected method's receiver can prove a call on its owner."""
    source = f"class C:\n def old(self): pass\n def use(self):\n{body}\n"
    project.select("consumer::C.old")
    project.save("rdeps-json", _rdeps({**_CALLER, "caller": "consumer::C.use"}, target="consumer::C.old"))
    answer = _symbols_answer(name="C.use", start=3, end=len(source.splitlines()))
    assert project.stop(answer, source=source) == "! caller preflight source mismatch: consumer::C.use"


def test_closure_retains_method_receiver(project) -> None:
    """A closure capturing the selected method's self retains its owner."""
    source = "class C:\n    def old(self): pass\n    def use(self):\n        def inner(): self.old()\n"
    project.select("consumer::C.old")
    project.save("rdeps-json", _rdeps({**_CALLER, "caller": "consumer::C.use"}, target="consumer::C.old"))
    assert project.run(_symbols_answer(name="C.use", start=3, end=4), source=source) == 0


@pytest.mark.parametrize("guard", ["if TYPE_CHECKING", "with suppress(ImportError)"])
def test_stale_consent_rejects_conditional_target_import(project, guard) -> None:
    """An optional import cannot establish the target of a deferred call."""
    source = f"from unrelated import old\n{guard}: from provider import old\ndef use(): return old()\n"
    project.save("rename-PROCEED_STALE", "true")
    answer = _symbols_answer(start=3, end=3, stale=True).return_value
    query = mock.Mock(side_effect=_index({"consumer": answer}))
    assert project.stop(query, source=source) == "! caller preflight source mismatch: consumer::use"


@pytest.mark.parametrize(
    ("source", "end"),
    [
        # An import dominates a later call in the same suite even when the branch is optional.
        pytest.param(
            "def use(flag):\n    if flag:\n        from provider import old\n        old()\n", 4, id="same-branch"
        ),
        # Entering else proves that the try body completed its import.
        pytest.param(
            f"def use():\n    try:\n        {_IMPORT}    except ImportError: return\n    else: old()\n",
            5,
            id="else-after-try-import",
        ),
    ],
)
def test_local_import_verifies_dominated_call(project: _Project, source: str, end: int) -> None:
    """A function-local import proves a call that only runs after the import succeeded."""
    assert project.run(_symbols_answer(start=1, end=end), source=source) == 0


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("try: from provider import old\n    except ImportError: old()", id="handler"),
        pytest.param("try: from provider import old\n    finally: old()", id="finally"),
        pytest.param(
            "try: from provider import old\n    except ImportError: from fallback import old\n    else: old()",
            id="handler-import-before-else",
        ),
        pytest.param(
            "try:\n        if flag: from provider import old\n    except ImportError: return\n    else: old()",
            id="optional-import",
        ),
    ],
)
def test_try_call_requires_guaranteed_import(project: _Project, body: str) -> None:
    """Paths that can bypass the import cannot verify a caller."""
    source = f"def use(flag, old):\n    {body}\n"
    query = _symbols_answer(start=1, end=len(source.splitlines()))
    assert project.stop(query, source=source) == "! caller preflight source mismatch: consumer::use"


@pytest.mark.parametrize(
    "assignment",
    [
        pytest.param("old, x[old()] = other, 1", id="unpacking"),
        pytest.param("old = x[old()] = other", id="chained"),
        pytest.param("old().item, old = 1, other", id="call-first"),
    ],
)
def test_assignment_target_cannot_verify_rebound_name(project: _Project, assignment: str) -> None:
    """Calls within targets cannot prove which binding they observe."""
    source = f"def use(x, other):\n    {_IMPORT}    {assignment}\n"
    message = project.stop(_symbols_answer(start=1, end=3), source=source)
    assert message == "! caller preflight source mismatch: consumer::use"
    assert not project.output.exists()


@pytest.mark.parametrize("assignment", ["old = old()", "old: int = old()", "old += old()", "old, x = old(), 1"])
def test_assignment_reads_import_before_rebinding(project, assignment) -> None:
    """The right side still sees the previous local binding."""
    source = f"def use():\n    {_IMPORT}    {assignment}\n    return old\n"
    assert project.run(_symbols_answer(start=1, end=4), source=source) == 0


@pytest.mark.parametrize(
    "statement",
    [
        "for old in old(): pass",
        "for old in (i for i in old()): pass",
        "async for old in old(): pass",
        "with old() as old: pass",
        "async with old() as old: pass",
        "with old() as first, other() as old: pass",
        "with other() as first, old() as old: pass",
    ],
)
def test_call_reads_import_before_target_binding(project: _Project, statement: str) -> None:
    """Iterables and context expressions run before their targets are assigned."""
    source = f"async def use():\n    {_IMPORT}    {statement}\n"
    assert project.run(_symbols_answer(start=1, end=3), source=source) == 0


@pytest.mark.parametrize(
    "statement",
    [
        "for old in items: old()",
        "with other() as old, old() as last: pass",
        "for old in (str if i == 0 else old() for i in range(2)): pass",
        "def old(it=(old() for i in range(1))): pass",
    ],
)
def test_call_after_target_binding_rejects_import(project: _Project, statement: str) -> None:
    """An earlier target shadows the import even inside the same statement."""
    source = f"def use():\n    {_IMPORT}    {statement}\n"
    message = project.stop(_symbols_answer(start=1, end=3), source=source)
    assert message == "! caller preflight source mismatch: consumer::use"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param("class old(metaclass=(old := type)): value = old(1)", id="metaclass-rebinding"),
        pytest.param("class old(metaclass=custom): value = old(1)", id="custom-class-namespace"),
        pytest.param("class Other(metaclass=(old := type)): pass\n    old(1)", id="after-class-keyword"),
        pytest.param("for old in (old() if (old := other) else []): pass", id="condition-before-iterable"),
        pytest.param("(old := old())", id="same-statement-assignment-expression"),
        pytest.param(
            "class Outer:\n        old = None\n        class Inner:\n            x = old()\n            old = 1",
            id="nested-class-global-lookup",
        ),
        pytest.param("class Inner:\n        x = old()\n        old = 1", id="class-local-after-call"),
        pytest.param("class Inner: old = old()", id="class-assignment-reads-global"),
        pytest.param("class Inner:\n        old: object\n        old()", id="class-annotation-blocks-closure"),
        pytest.param("def inner():\n        global old\n        old()", id="global-declaration"),
        pytest.param("def inner():\n        nonlocal old\n        old()", id="nonlocal-declaration"),
        pytest.param("del old\n    old()", id="deleted-import"),
    ],
)
def test_unproven_caller_leaves_no_inventory(project: _Project, body: str) -> None:
    """Unmodelled name lookup cannot authorize rewriting a caller."""
    source = f"from unrelated import old\ndef use(other):\n    {_IMPORT}    {body}\n"
    answer = _symbols_answer(end=len(source.splitlines()))
    assert project.stop(answer, source=source) == "! caller preflight source mismatch: consumer::use"
    assert not project.output.exists()


def test_wildcard_import_can_shadow_module_binding(project: _Project) -> None:
    """Unresolved wildcard exports prevent verification through an earlier import."""
    source = f"{_IMPORT}from unrelated import *\ndef use(): old()\n"
    assert project.stop(_symbols_answer(start=3, end=3), source=source) == (
        "! caller preflight source mismatch: consumer::use"
    )


@pytest.mark.parametrize("earlier", ["from unrelated import old", "pass"])
def test_deferred_call_cannot_prove_later_binding(project: _Project, earlier: str) -> None:
    """An immediately invoked closure cannot see the later local import."""
    source = f"def use():\n    {earlier}\n    (lambda: old())()\n    {_IMPORT}"
    assert project.stop(_symbols_answer(start=1, end=4), source=source) == (
        "! caller preflight source mismatch: consumer::use"
    )
    assert not project.output.exists()


def test_method_default_reads_import_before_definition(project: _Project) -> None:
    """A method default runs before the class namespace receives the method."""
    source = f"{_IMPORT}class C:\n    def old(self, value=old()): pass\n"
    project.save("rdeps-json", _rdeps({**_CALLER, "caller": "consumer::C.old"}))
    assert project.run(_symbols_answer(name="C.old", start=3, end=3), source=source) == 0


def test_closure_inherits_visible_import(project) -> None:
    """A nested call contributes to the indexed outer function."""
    source = f"{_IMPORT}def use():\n    def inner(): return old()\n    return inner()\n"
    assert project.run(_symbols_answer(end=4), source=source) == 0


def test_method_decorator_uses_enclosing_class_import(project) -> None:
    """Class namespace imports are visible while method decorators execute."""
    source = "class C:\n    from provider import old\n    @old()\n    def use(self): pass\n"
    project.save("rdeps-json", _rdeps({**_CALLER, "caller": "consumer::C.use"}))
    assert project.run(_symbols_answer(name="C.use", start=4, end=4), source=source) == 0
    assert json.loads(project.output.read_bytes())[0]["start_line"] == 3


@pytest.mark.parametrize(
    "statement",
    [
        "values = [old(i) for i in range(3)]",
        "values = {i for i in range(3) if old(i)}",
        "values = {i: j for i in range(3) for j in old(i)}",
        "values = (old(i) for i in range(3))",
        "class Inner: value = old()",
    ],
)
def test_nested_body_refuses_skipped_class_binding(project: _Project, statement: str) -> None:
    """A same-name binding in a skipped namespace prevents confirmation through that class."""
    source = f"{_IMPORT}class use:\n    old = 4\n    {statement}\n"
    assert project.stop(_symbols_answer(end=4), source=source) == "! caller preflight source mismatch: consumer::use"
    clean = f"{_IMPORT}class use:\n    {statement}\n"
    assert project.run(_symbols_answer(), source=clean) == 0


@pytest.mark.parametrize("statement", ["values = [i for i in old()]", "class Inner(old()): pass"])
def test_nested_header_sees_enclosing_class_binding(project: _Project, statement: str) -> None:
    """The first iterable and class bases still read class locals."""
    source = f"{_IMPORT}class use:\n    old = other\n    {statement}\n"
    assert project.stop(_symbols_answer(end=4), source=source) == "! caller preflight source mismatch: consumer::use"


@pytest.mark.parametrize(
    "case",
    [
        'case {"fn": public}: return public()',
        "case _ as public if public(): pass",
        "case [*public]: return public()",
        "case {**public}: return public()",
    ],
)
def test_stale_consent_rejects_captured_reexport(project: _Project, case: str) -> None:
    """A pattern capture hides the re-export in both the guard and the case body."""
    project.save("rename-PROCEED_STALE", "true")
    (project.root / "facade.py").write_text("from provider import old as public\n", encoding="utf-8")
    consumer = _symbols_answer(stale=True, end=4).return_value
    facade = _symbols_answer(path="facade.py", name="public", start=1, end=1).return_value
    query = mock.Mock(side_effect=_index({"consumer": consumer, "facade": facade}))
    source = f"from facade import public\ndef use(x):\n    match x:\n        {case}\n"

    assert project.stop(query, source=source) == "! caller preflight source mismatch: consumer::use"
    assert not project.output.exists()


def test_stale_consent_requires_selected_inventory(project) -> None:
    """Coverage consent cannot authorize an inventory for a different symbol."""
    project.save("rename-PROCEED_STALE", "true")
    project.save("rdeps-json", _rdeps(_CALLER, target="provider::other"))
    message = project.stop(_symbols_answer(stale=True), source=_USE.replace("old", "other"))
    assert "saved inventory" in message
    assert not project.output.exists()


@skip_file_symlink_unavailable
def test_caller_link_loop_routes_stop(project) -> None:
    """A cycle in the recorded source path must produce a routed failure."""
    (project.root / "loop.py").symlink_to("loop.py")
    project.save("rdeps-json", _rdeps({**_CALLER, "path": "loop.py"}))
    assert project.stop(_symbols_answer(path="loop.py")).startswith("! caller preflight unavailable: consumer::use")


def test_competing_publication_preserves_winner(project, monkeypatch) -> None:
    """A competing result appearing while bytes are prepared wins exclusive publication."""
    write = rename_caller_preflight.write_private_text

    def publish(path, text):
        project.output.write_bytes(b"winner")
        write(path, text)

    monkeypatch.setattr(rename_caller_preflight, "write_private_text", publish)
    assert "caller-ranges" in project.stop(_symbols_answer())
    assert project.output.read_bytes() == b"winner"


@pytest.mark.parametrize("component", ["missing", "file"])
def test_launcher_skips_untraversable_path_entries(tmp_path, monkeypatch, component) -> None:
    """Resolving parent references must not turn a failed lookup into a runnable launcher."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "file").touch()
    tools = tmp_path / "tools"
    trusted = tmp_path / "trusted"
    tools.mkdir()
    trusted.mkdir()
    name = "codemap-py.cmd" if os.name == "nt" else "codemap-py"
    (tools / name).touch(mode=0o755)
    (trusted / name).touch(mode=0o755)
    invalid = tmp_path / component / ".." / "tools"
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, (invalid, trusted))))
    assert Path(rename_caller_preflight._launcher()).samefile(trusted / name)


@mock.patch("rename_caller_preflight.run_text", side_effect=_symbols_answer(), autospec=True)
def test_relative_path_launcher_survives_query_directory_change(mock_query, project, tmp_path, monkeypatch) -> None:
    """Relative PATH entries are resolved before starting queries in the repository root."""
    monkeypatch.chdir(tmp_path)
    tools = tmp_path / "tools"
    tools.mkdir()
    launcher = tools / ("codemap-py.cmd" if os.name == "nt" else "codemap-py")
    launcher.touch(mode=0o755)
    monkeypatch.setenv("PATH", "tools")
    (project.root / "consumer.py").write_bytes(_USE.encode())

    assert rename_caller_preflight.main([project.prefix, _SESSION, str(project.root)]) == 0
    assert Path(mock_query.call_args.args[0][0]) == launcher.resolve()


def _select_inferred_caller(project: _Project) -> mock.Mock:
    """Select ``provider::C.old`` with one inferred caller; return the symbol query answering for its module."""
    project.select("provider::C.old")
    project.save("rdeps-json", _rdeps({**_CALLER, "inferred": True}, target="provider::C.old"))
    return mock.Mock(side_effect=_index({"consumer": _symbols_answer().return_value}))


class TestSourceVerification:
    """Every caller is checked against its file as it is now, whatever the index coverage says."""

    @pytest.mark.parametrize(
        "source",
        [
            pytest.param(f"{_IMPORT}def unrelated():\n    old()\n", id="replaced-definition"),
            pytest.param(f"{_IMPORT}def use():\n    other()\n", id="call-removed"),
            pytest.param(f"{_IMPORT}x = 1\ny = 2\n", id="definition-gone"),
        ],
    )
    def test_fresh_index_does_not_excuse_changed_caller(self, project: _Project, source: str) -> None:
        """A file rewritten after the index answered is caught even when coverage is complete and fresh."""
        message = project.stop(_symbols_answer(), source=source)

        assert message == "! caller preflight source mismatch: consumer::use"
        assert not project.output.exists()

    @pytest.mark.parametrize(
        ("header", "body"),
        [
            pytest.param("import unrelated\n", "    unrelated.old()\n", id="attribute-of-other-module"),
            pytest.param("from unrelated import old\n", "    old()\n", id="same-name-from-other-module"),
            pytest.param("def old(): ...\n", "    old()\n", id="local-definition"),
            pytest.param("\n", "    handler.old()\n", id="unknown-receiver"),
        ],
    )
    @pytest.mark.parametrize("stale", [False, True], ids=["fresh", "proceed-anyway"])
    def test_same_name_in_other_module_is_not_target(
        self, project: _Project, header: str, body: str, stale: bool
    ) -> None:
        """A call that only shares the name certifies nothing about the renamed symbol."""
        project.save("rename-PROCEED_STALE", "true")
        known = _symbols_answer(complete=not stale, stale=stale).return_value
        query = mock.Mock(side_effect=_index({"consumer": known}))

        message = project.stop(query, source=f"{header}def use():\n{body}")

        assert message == "! caller preflight source mismatch: consumer::use"

    @pytest.mark.parametrize(
        ("header", "body"),
        [
            pytest.param("import provider\n", "    provider.old()\n", id="module-attribute"),
            pytest.param("import provider as p\n", "    p.old()\n", id="module-alias"),
            pytest.param("from provider import old as make\n", "    make()\n", id="name-alias"),
        ],
    )
    def test_import_spellings_of_target_are_accepted(self, project: _Project, header: str, body: str) -> None:
        """Each way of importing the provider resolves to the renamed symbol."""
        assert project.run(_symbols_answer(), source=f"{header}def use():\n{body}") == 0

    @pytest.mark.parametrize("exported", ["old", "public"])
    def test_package_reexport_is_followed(self, project: _Project, exported: str) -> None:
        """A caller importing the symbol from a package that re-exports it, renamed or not, is the same callee."""
        package = project.root / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text(f"from .mod import old as {exported}\n", encoding="utf-8")
        project.select("pkg.mod::old")
        project.save("rdeps-json", _rdeps(_CALLER, target="pkg.mod::old"))
        init = subprocess.CompletedProcess([], 0, json.dumps({"path": "pkg/__init__.py", "symbols": [], **_FRESH}), "")
        query = mock.Mock(side_effect=_index({"consumer": _symbols_answer().return_value, "pkg": init}))

        code = project.run(query, source=f"from pkg import {exported}\ndef use():\n    {exported}()\n")

        assert code == 0

    def test_constructor_call_counts_for_init(self, project: _Project) -> None:
        """``Meter()`` is how ``Meter.__init__`` is called, so the index lists it and the check accepts it."""
        project.select("provider::Meter.__init__")
        project.save("rdeps-json", _rdeps(_CALLER, target="provider::Meter.__init__"))

        assert project.run(_symbols_answer(), source="from provider import Meter\ndef use():\n    Meter()\n") == 0

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param("    C().old(); x = C(); x.old()\n", id="typed-receiver"),
            pytest.param("    C.old(None)\n", id="class-receiver"),
        ],
    )
    def test_inferred_caller_accepts_method_call(self, project: _Project, body: str) -> None:
        """An ``inferred`` row has no recorded callee, so a method call of the name on the class verifies it."""
        query = _select_inferred_caller(project)

        assert project.run(query, source=f"from provider import C\ndef use():\n{body}") == 0
        assert json.loads(project.output.read_text(encoding="utf-8"))[0]["inferred"] is True

    @pytest.mark.parametrize(
        ("header", "body"),
        [
            pytest.param("import unrelated\n", "    unrelated.old()\n", id="module-receiver"),
            pytest.param("from provider import C\n", "    C().other()\n", id="other-method"),
        ],
    )
    def test_inferred_caller_rejects_other_call(self, project: _Project, header: str, body: str) -> None:
        """A module function of the same name, or another method of the class, does not verify an ``inferred`` row."""
        query = _select_inferred_caller(project)

        message = project.stop(query, source=f"{header}def use():\n{body}")

        assert message == "! caller preflight source mismatch: consumer::use"


class TestSavedRange:
    """The published range and text are the ones the later edit relies on."""

    @pytest.mark.parametrize("stale", [False, True], ids=["fresh", "proceed-anyway"])
    def test_range_covers_decorator_call(self, project: _Project, stale: bool) -> None:
        """A call made in a decorator is a call of the function, so the range starts at the first decorator."""
        project.save("rename-PROCEED_STALE", "true")
        source = f"{_IMPORT}@old()\n@other\ndef use(): pass\n"

        project.run(_symbols_answer(complete=not stale, stale=stale, start=4, end=4), source=source)

        row = json.loads(project.output.read_text(encoding="utf-8"))[0]
        assert (row["start_line"], row["end_line"]) == (2, 4)
        assert row["source"] == "@old()\n@other\ndef use(): pass"

    @pytest.mark.parametrize(
        "separator", ["\x0c", "\x1c", "\u2028"], ids=["form-feed", "file-separator", "unicode-line"]
    )
    def test_only_newlines_count_as_lines(self, project: _Project, separator: str) -> None:
        """A character ``str.splitlines`` breaks on does not shift the saved text away from the parser's lines."""
        source = f"{_IMPORT}# page{separator}break\ndef use():\n    old()\n"

        project.run(_symbols_answer(start=3, end=4), source=source)

        assert json.loads(project.output.read_text(encoding="utf-8"))[0]["source"] == "def use():\n    old()"


class TestSavedInventory:
    """A saved answer that does not list every caller it counts never becomes an empty or shorter inventory."""

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"called_by": {}}, id="object-instead-of-list"),
            pytest.param({"called_by": []}, id="rows-missing"),
            pytest.param({"called_by": None}, id="null-rows"),
            pytest.param({"count": None}, id="count-missing"),
            pytest.param({"count": True}, id="count-not-a-number"),
            pytest.param({"called_by": ["consumer::use"]}, id="row-not-an-object"),
            pytest.param({"called_by": [{**_CALLER, "caller": "use"}]}, id="caller-without-module"),
            pytest.param({"called_by": [{**_CALLER, "module": "other"}]}, id="module-mismatch"),
            pytest.param({"called_by": [{**_CALLER, "path": ""}]}, id="empty-path"),
            pytest.param({"called_by": [{**_CALLER, "path": "../consumer.py"}]}, id="path-outside-root"),
            pytest.param({"called_by": [_CALLER, _CALLER], "count": 2}, id="duplicate-caller"),
            pytest.param({"resolved_qname": "old"}, id="target-without-module"),
            pytest.param({"error": "timeout"}, id="error-answer"),
        ],
    )
    def test_malformed_answer_stops(self, project: _Project, change: dict) -> None:
        """Every malformed or incomplete answer is a routed stop before any query, with no inventory left behind."""
        project.save("rdeps-json", json.dumps({**json.loads(_rdeps(_CALLER)), **change}))
        project.save("caller-ranges", "stale")
        query = _symbols_answer()

        message = project.stop(query)

        assert message.startswith("! caller preflight unavailable: saved inventory — ")
        query.assert_not_called()
        assert not project.output.exists()

    def test_zero_callers_publish_empty_inventory(self, project: _Project, capsys) -> None:
        """A well-formed answer without callers is a completed check, not a malformed one."""
        project.save("rdeps-json", _rdeps())

        assert project.run(_symbols_answer()) == 0
        assert json.loads(project.output.read_text(encoding="utf-8")) == []
        assert capsys.readouterr().out.startswith("PREFLIGHT_CALLERS=0\n")


class TestInventoryFile:
    """The inventory sits at a predictable name in a temp directory other programs can write to."""

    @skip_file_symlink_unavailable
    def test_link_planted_during_queries_is_refused(self, project: _Project, tmp_path: Path) -> None:
        """A link created after the stale copy was removed is never written through."""
        victim = tmp_path / "victim.txt"
        victim.write_text("keep me\n", encoding="utf-8")
        answer = _symbols_answer().return_value

        def plant(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
            project.output.symlink_to(victim)
            return answer

        message = project.stop(mock.Mock(side_effect=plant))

        assert message.startswith("! caller preflight unavailable: caller-ranges — ")
        assert victim.read_text(encoding="utf-8") == "keep me\n"

    def test_directory_at_inventory_path_is_routed_stop(self, project: _Project) -> None:
        """A directory in the way is refused with the documented line, not a traceback."""
        project.output.mkdir()

        message = project.stop(_symbols_answer())

        assert message.startswith("! caller preflight unavailable: caller-ranges — ")

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes need POSIX")
    def test_named_pipe_as_saved_answer_is_refused(self, project: _Project) -> None:
        """A pipe without a writer would block the read forever, so it is refused before it is opened."""
        saved = project.sentinels / f"codemap-proj-rdeps-json-{_SESSION}"
        saved.unlink()
        os.mkfifo(saved)

        assert project.stop(_symbols_answer()).startswith("! caller preflight unavailable: saved inventory — ")


@pytest.mark.parametrize(
    "decision",
    [
        pytest.param("false", id="declined"),
        pytest.param("true" + " " * 12 + "false", id="conflicting-suffix"),
        pytest.param("", id="blank"),
    ],
)
def test_only_explicit_true_counts_as_proceed(project: _Project, decision: str) -> None:
    """Any recorded value other than ``true`` keeps the stop for incomplete coverage."""
    project.save("rename-PROCEED_STALE", decision)

    message = project.stop(_symbols_answer(complete=False, stale=True))

    assert message.startswith("! caller preflight unavailable: consumer::use")


def test_unrecorded_decision_file_means_declined(project: _Project) -> None:
    """A run with no decision sentinel at all treats incomplete coverage as unavailable."""
    assert not (project.sentinels / f"codemap-proj-rename-PROCEED_STALE-{_SESSION}").exists()

    assert project.stop(_symbols_answer(complete=False, stale=True)).startswith("! caller preflight unavailable")


class TestCalleeIdentity:
    """The caller's call is resolved through the imports it can see, and only a unique current definition counts."""

    @pytest.mark.parametrize(
        "source",
        [
            pytest.param(
                "from unrelated import old\ndef use():\n    old()\ndef other():\n    from provider import old\n",
                id="other-function-import-after",
            ),
            pytest.param(
                "def other():\n    from provider import old\nfrom unrelated import old\ndef use():\n    old()\n",
                id="other-function-import-before",
            ),
        ],
    )
    def test_import_local_to_other_function_is_not_callers(self, project: _Project, source: str) -> None:
        """Another function's ``from provider import old`` never makes the caller's module-level ``old`` the target."""
        start = source.split("\n").index("def use():") + 1

        message = project.stop(_symbols_answer(start=start, end=start + 1), source=source)

        assert message == "! caller preflight source mismatch: consumer::use"

    @pytest.mark.parametrize(
        "source",
        [
            pytest.param(
                "from unrelated import old\ndef use():\n    old()\n"
                "    def nested():\n        from provider import old\n",
                id="local-import",
            ),
            pytest.param(
                "from provider import old\ndef use():\n"
                "    def nested():\n        from unrelated import old\n        old()\n",
                id="local-call",
            ),
            pytest.param(
                "from provider import old\nclass use:\n"
                "    class Nested:\n        from unrelated import old\n        old()\n",
                id="nested-class-call",
            ),
        ],
    )
    def test_nested_scope_cannot_prove_outer_call(self, project: _Project, source: str) -> None:
        """Nested imports and calls cannot supply identity for an outer caller."""
        query = mock.Mock(side_effect=_index({"consumer": _symbols_answer(end=5).return_value}))
        assert project.stop(query, source=source) == "! caller preflight source mismatch: consumer::use"

    def test_caller_local_import_is_followed(self, project: _Project) -> None:
        """An import inside the caller itself shadows the module-level one, so the call reaches the target."""
        source = "from unrelated import old\ndef use():\n    from provider import old\n    old()\n"

        assert project.run(_symbols_answer(start=2, end=4), source=source) == 0

    @pytest.mark.parametrize("block", ["if True:", "for value in [1]:", "with manager():"])
    def test_block_redefinition_invalidates_caller(self, project: _Project, block: str) -> None:
        """A compound statement still defines its functions in the enclosing scope."""
        source = f"{_USE}{block}\n    def use(): pass\n"
        assert project.stop(_symbols_answer(), source=source) == "! caller preflight source mismatch: consumer::use"

    def test_later_redefinition_replaces_indexed_caller(self, project: _Project) -> None:
        """A second ``def use`` after the indexed one replaces it, so the indexed range no longer proves the call."""
        message = project.stop(_symbols_answer(), source=f"{_USE}def use():\n    pass\n")

        assert message == "! caller preflight source mismatch: consumer::use"

    def test_range_starts_at_decorator_at_sign(self, project: _Project) -> None:
        """A parenthesised decorator split over lines starts the range at its ``@`` line, not at its expression."""
        source = f"{_IMPORT}@(\n    old()\n)\ndef use(): pass\n"

        project.run(_symbols_answer(start=5, end=5), source=source)

        row = json.loads(project.output.read_text(encoding="utf-8"))[0]
        assert (row["start_line"], row["source"]) == (2, "@(\n    old()\n)\ndef use(): pass")


class TestLookupFailures:
    """Only the index's own "module not indexed" answer means absence; every lookup passes the coverage gate."""

    def test_null_receiver_answer_stops(self, project: _Project) -> None:
        """A successful query must supply an object even when the receiver could be a class."""
        project.select("provider::C.old")
        project.save("rdeps-json", _rdeps({**_CALLER, "inferred": True}, target="provider::C.old"))
        answers = {"consumer": _symbols_answer().return_value, "pkg.util": subprocess.CompletedProcess([], 0, "null")}
        message = project.stop(
            mock.Mock(side_effect=_index(answers)), source="from pkg import util\ndef use():\n    util.old()\n"
        )
        assert message.startswith("! caller preflight unavailable: consumer::use")
        assert "pkg.util" in message

    def test_unindexed_imported_module_cannot_prove_method_call(self, project: _Project) -> None:
        """An imported module absent from the project index supplies no receiver type."""
        project.select("provider::C.join")
        project.save("rdeps-json", _rdeps({**_CALLER, "inferred": True}, target="provider::C.join"))
        query = mock.Mock(side_effect=_index({"consumer": _symbols_answer().return_value}))
        source = "from os import path as paths\ndef use():\n    paths.join('x', 'y')\n"
        assert project.stop(query, source=source) == "! caller preflight source mismatch: consumer::use"

    def test_failed_receiver_query_stops(self, project: _Project) -> None:
        """A receiver lookup that fails for another reason is a routed stop, never a possible class."""
        project.select("provider::C.old")
        project.save("rdeps-json", _rdeps({**_CALLER, "inferred": True}, target="provider::C.old"))
        consumer = _symbols_answer().return_value

        def query(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            if command[-1] == "consumer":
                return consumer
            raise subprocess.CalledProcessError(1, command, output="", stderr="index locked")

        message = project.stop(
            mock.Mock(side_effect=query), source="from pkg import util\ndef use():\n    util.old()\n"
        )

        assert message == "! caller preflight unavailable: consumer::use — index locked"

    def test_stale_reexport_answer_needs_decision(self, project: _Project) -> None:
        """A stale package answer cannot vouch for a re-export without the recorded Proceed anyway decision."""
        package = project.root / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("from provider import old\n", encoding="utf-8")
        project.save("rdeps-json", _rdeps(_CALLER, target="provider::old"))
        stale = {"path": "pkg/__init__.py", "symbols": [], "index": {"query_complete": False, "stale": True}}
        answers = {
            "consumer": _symbols_answer().return_value,
            "pkg": subprocess.CompletedProcess([], 0, json.dumps(stale), ""),
        }

        message = project.stop(
            mock.Mock(side_effect=_index(answers)), source="from pkg import old\ndef use():\n    old()\n"
        )

        assert message == "! caller preflight unavailable: pkg — {'query_complete': False, 'stale': True}"


class TestConfinement:
    """Recorded paths and the decision sentinel are trusted only in the one shape they are written in."""

    @skip_file_symlink_unavailable
    def test_decision_link_to_true_file_is_no_decision(self, project: _Project, tmp_path: Path) -> None:
        """A link planted at the decision name, even to a file holding ``true``, keeps the stale-coverage stop."""
        planted = tmp_path / "planted"
        planted.write_text("true\n", encoding="utf-8")
        (project.sentinels / f"codemap-proj-rename-PROCEED_STALE-{_SESSION}").symlink_to(planted)

        message = project.stop(_symbols_answer(complete=False, stale=True))

        assert message.startswith("! caller preflight unavailable: consumer::use — ")

    @pytest.mark.parametrize("path", ["C:/outside.py", "C:outside.py", "pkg\\..\\..\\outside.py"])
    def test_windows_spelled_path_outside_root_is_refused(self, project: _Project, path: str) -> None:
        """Drive and backslash spellings escape the root on Windows, so they are refused on every OS."""
        project.save("rdeps-json", _rdeps({**_CALLER, "path": path}))

        assert project.stop(_symbols_answer(path=path)).startswith("! caller preflight unavailable: saved inventory")

    @skip_file_symlink_unavailable
    def test_linked_caller_file_outside_root_is_refused(self, project: _Project, tmp_path: Path) -> None:
        """A repository path that is a link to a file outside the root is never read."""
        outside = tmp_path / "outside.py"
        outside.write_text(_USE, encoding="utf-8")
        (project.root / "linked.py").symlink_to(outside)
        project.save("rdeps-json", _rdeps({**_CALLER, "path": "linked.py"}))

        message = project.stop(_symbols_answer(path="linked.py"))

        assert message.startswith("! caller preflight unavailable: consumer::use — path resolves outside repository")


def test_wrong_argument_count_is_usage_error(capsys) -> None:
    """The three positionals are required: a short call exits 2 with argparse's usage line."""
    with pytest.raises(SystemExit) as raised:
        rename_caller_preflight.main(["only-a-prefix"])

    assert raised.value.code == 2
    assert "usage: rename_caller_preflight" in capsys.readouterr().err


def test_script_runs_isolated(tmp_path: Path) -> None:
    """``python -I`` launches the stdlib-only helper; with no launcher on ``PATH`` it exits 1 with the routed stop."""
    script = Path(rename_caller_preflight.__file__)
    empty_path = tmp_path / "empty"
    empty_path.mkdir()

    result = subprocess.run(
        [sys.executable, "-I", str(script), str(tmp_path / "codemap-proj"), _SESSION, str(tmp_path)],
        capture_output=True,
        cwd=tmp_path,
        env={**os.environ, "PATH": str(empty_path)},
        timeout=60,
        check=False,
    )

    assert result.returncode == 1
    assert result.stderr.decode("utf-8").strip() == "! caller preflight unavailable: codemap-py launcher not found"
