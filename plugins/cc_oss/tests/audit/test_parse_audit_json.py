"""Tests for ``bin/parse_audit_json.py`` — the pip-audit JSON summariser.

``summarize*`` and the ``pyproject.toml`` readers are pure; ``main`` is driven through a replaced ``sys.stdin``.
"""

from __future__ import annotations

import doctest
import json
import sys
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import parse_audit_json
import pytest
from parse_audit_json import (
    dependency_set,
    main,
    shipped_extra_groups,
    shipped_requirements,
    summarize,
    summarize_scoped,
)


class _BrokenStdin:
    """Stdin stand-in whose read raises an operating-system error."""

    def read(self, *_args: object) -> str:
        """Raise the injected stdin failure when the parser reads input."""
        raise OSError("broken pipe")


class TestSummarize:
    """Summarize: output format and edge cases."""

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            pytest.param({"dependencies": []}, "0 deps, 0 vulns", id="empty-dependencies"),
            pytest.param(
                {"dependencies": [{"vulns": []}, {"vulns": [{}, {}]}]}, "2 deps, 2 vulns", id="vulns-summed-across-deps"
            ),
        ],
    )
    def test_summary_for_payload_shape(self, payload: dict, expected: str) -> None:
        """Count verified dependency records and their vulnerabilities."""
        assert summarize(payload) == expected

    @pytest.mark.parametrize(
        "summary",
        [
            pytest.param(summarize, id="plain"),
            pytest.param(lambda payload: summarize_scoped(payload, set()), id="scoped"),
        ],
    )
    def test_summary_rejects_dependency_without_audit_evidence(self, summary: Callable[[dict], str]) -> None:
        """A named dependency needs an explicit vulnerability list or a skip reason in either summary."""
        with pytest.raises(ValueError, match="vulnerability results or skip reason"):
            summary({"dependencies": [{"name": "unverifiable"}]})

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            pytest.param({"dependencies": [{"vulns": [{}] * n}]}, f"1 deps, {n} vulns", id=f"{n}-vulns")
            for n in [0, 1, 5, 10]
        ],
    )
    def test_vuln_count_matches_list_length(self, payload: dict, expected: str) -> None:
        """The vuln count equals the length of the dependency's ``vulns`` list."""
        assert summarize(payload) == expected


class TestMain:
    """Main: command-line entry point reading pip-audit JSON from stdin."""

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            pytest.param(
                {"dependencies": [{"vulns": []}, {"vulns": [{}]}]}, "2 deps, 1 vulns", id="pipe-with-one-vuln"
            ),
            pytest.param({"dependencies": []}, "0 deps, 0 vulns", id="empty-dependency-list"),
        ],
    )
    def test_prints_summary_and_exits_zero(
        self, feed_stdin: Callable[[str], None], capsys: pytest.CaptureFixture[str], payload: dict, expected: str
    ) -> None:
        """Valid pip-audit JSON piped on stdin → exit code 0 and the summary on stdout.

        This is the documented call site (``pip-audit --format=json | parse_audit_json.py``): stdin only, no arguments.
        """
        feed_stdin(json.dumps(payload))
        rc = main()
        assert (rc, capsys.readouterr().out.strip()) == (0, expected)

    def test_invalid_json_exits_one(
        self, feed_stdin: Callable[[str], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Malformed JSON → exit code 1 and error on stderr."""
        feed_stdin("not json {{")
        rc = main()
        assert (rc, "invalid JSON" in capsys.readouterr().err) == (1, True)

    def test_incomplete_dependency_exits_one_without_summary(
        self, feed_stdin: Callable[[str], None], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The scoped CLI rejects incomplete input even when another package has valid results."""
        feed_stdin(json.dumps({"dependencies": [{"name": "verified", "vulns": []}, {"name": "unknown"}]}))

        assert main(["--introduced", ""]) == 1
        result = capsys.readouterr()
        assert result.out == ""
        assert "dependency record 2" in result.err

    @mock.patch.object(sys, "stdin", _BrokenStdin())
    def test_stdin_read_error_exits_one(self, capsys: pytest.CaptureFixture[str]) -> None:
        """OSError on stdin read → exit code 1 and error on stderr."""
        rc = main()
        assert (rc, "stdin read error" in capsys.readouterr().err) == (1, True)

    def test_ignores_unknown_argv(self, feed_stdin: Callable[[str], None]) -> None:
        """Arguments retained for signature compatibility are accepted and ignored."""
        feed_stdin(json.dumps({"dependencies": []}))
        assert main(["--ignored"]) == 0


def test_module_doctests_pass() -> None:
    """Doctest examples in parse_audit_json.py must not regress.

    The module documents its summary format through doctests, which pytest does not collect from ``bin/`` on its own.
    """
    assert doctest.testmod(parse_audit_json, verbose=False).failed == 0


class TestScopedSummary:
    """summarize_scoped / ``--introduced``: vulnerable packages touched in the release range are new, the rest old."""

    @pytest.mark.parametrize(
        ("introduced", "expected"),
        [
            pytest.param(set(), "3 deps, 3 vulns | new: 0 [] | pre-existing: 3 [Old_Pkg, fresh]", id="none-introduced"),
            pytest.param({"fresh"}, "3 deps, 3 vulns | new: 1 [fresh] | pre-existing: 2 [Old_Pkg]", id="one-new"),
            pytest.param(
                {"old-pkg", "fresh"}, "3 deps, 3 vulns | new: 3 [Old_Pkg, fresh] | pre-existing: 0 []", id="all-new"
            ),
        ],
    )
    def test_splits_by_introduced_names(self, introduced: set[str], expected: str) -> None:
        """Names are PEP 503 normalized, so ``Old_Pkg`` matches ``old-pkg``; clean packages never appear.

        Guards the release audit's red-flag-versus-warning decision: a vulnerable package mislabelled as pre-existing
        would downgrade a regression introduced by the release to a warning.
        """
        payload = {
            "dependencies": [
                {"name": "Old_Pkg", "vulns": [{}, {}]},
                {"name": "fresh", "vulns": [{}]},
                {"name": "clean", "vulns": []},
            ]
        }
        assert summarize_scoped(payload, introduced, unchanged=True) == expected

    def test_cli_introduced_flag(self, feed_stdin: Callable[[str], None], capsys: pytest.CaptureFixture[str]) -> None:
        """``--introduced a,b`` switches the CLI to the scoped line, which proves nothing about the baseline."""
        feed_stdin(json.dumps({"dependencies": [{"name": "a", "vulns": [{}]}]}))
        rc = main(["--introduced", ""])
        out = capsys.readouterr().out.strip()
        assert (rc, out) == (0, "1 deps, 1 vulns | new: 0 [] | pre-existing: 0 [] | unclassified: 1 [a]")


class TestShippedExtraGroups:
    """shipped_extra_groups: the optional-dependency groups a release exports for its CVE scan."""

    @pytest.mark.parametrize(
        ("pyproject", "expected"),
        [
            pytest.param('[project]\nname = "x"\n', [], id="no-extras"),
            pytest.param(
                '[project]\nname = "x"\n[project.optional-dependencies]\nzeta = ["a"]\nalpha = ["b"]\ndev = ["c"]\n'
                'Docs = ["d"]\n',
                ["alpha", "zeta"],
                id="dev-groups-dropped-and-sorted",
            ),
            pytest.param('[tool.x]\nname = "x"\n', None, id="no-project-table"),
            pytest.param("", None, id="empty-file"),
        ],
    )
    def test_lists_non_dev_groups_or_none_without_project(
        self, tmp_path: Path, pyproject: str, expected: list[str] | None
    ) -> None:
        """Non-dev extras come back sorted as spelled; a file without ``[project]`` means no shipped set.

        A dropped shipped extra would hide its vulnerabilities from the release scan, and a dev group kept in would
        report test tooling as a release finding.
        """
        path = tmp_path / "pyproject.toml"
        path.write_text(pyproject)
        assert shipped_extra_groups(path) == expected


class TestShippedRequirements:
    """shipped_requirements: the declared requirements an unlocked release scan audits."""

    @pytest.mark.parametrize(
        ("pyproject", "expected"),
        [
            pytest.param('[project]\nname = "x"\n', [], id="no-dependencies"),
            pytest.param(
                '[project]\nname = "x"\ndependencies = ["a>=1", "b ; sys_platform == \'win32\'"]\n'
                '[project.optional-dependencies]\nplot = ["c"]\ndev = ["pytest"]\n',
                ["a>=1", "b ; sys_platform == 'win32'", "c"],
                id="core-plus-non-dev-extras",
            ),
            pytest.param(
                '[project]\nname = "x"\ndynamic = ["dependencies"]\n', None, id="dynamic-dependencies-unknowable"
            ),
            pytest.param('[tool.x]\nname = "x"\n', None, id="no-project-table"),
        ],
    )
    def test_lists_shipped_requirements_or_none_when_unknowable(
        self, tmp_path: Path, pyproject: str, expected: list[str] | None
    ) -> None:
        """Core and non-dev extra requirements come back in file order; an unknowable set is ``None``.

        Dynamic dependencies are filled in by the build backend, so reading them statically would report an empty set
        and turn a release that ships dependencies into a clean CVE row.
        """
        path = tmp_path / "pyproject.toml"
        path.write_text(pyproject)
        assert shipped_requirements(path) == expected


class TestSkippedDependencies:
    """Pip-audit entries with a ``skip_reason`` were never audited and must be reported, not counted as clean."""

    def test_reports_skipped_dependencies_apart_from_the_scanned_count(self) -> None:
        """A local or URL requirement is listed under ``skipped`` and excluded from ``N deps``.

        Counting it as a clean dependency would let a release with unauditable requirements read as fully scanned.
        """
        payload = {
            "dependencies": [
                {"name": "scanned", "vulns": []},
                {"name": "local-pkg", "skip_reason": "Dependency not found on PyPI"},
            ]
        }
        assert summarize_scoped(payload, set()) == (
            "1 deps, 0 vulns | new: 0 [] | pre-existing: 0 [] | skipped: 1 [local-pkg]"
        )


_PROJECT = '[project]\nname = "app"\nversion = "{version}"\ndependencies = [{requirements}]\n{extra}'
_LOCK = """
[[package]]
name = "app"
version = "{version}"
source = {{ editable = "." }}
dependencies = [{{ name = "direct" }}{runtime}]

[package.dev-dependencies]
dev = [{{ name = "linter" }}]

[[package]]
name = "direct"
version = "{direct}"
source = {{ registry = "https://pypi.org/simple" }}

[[package]]
name = "linter"
version = "4.0"
source = {{ registry = "https://pypi.org/simple" }}
"""


def _files(
    version: str = "1.0",
    requirements: str = '"direct>=1"',
    extra: str = "",
    direct: str | None = "1.0",
    runtime: str = "",
) -> dict[str, str | None]:
    """Build the two dependency files of one release; ``direct=None`` means the project keeps no lock."""
    lock = None if direct is None else _LOCK.format(version=version, direct=direct, runtime=runtime)
    return {"lock": lock, "pyproject": _PROJECT.format(version=version, requirements=requirements, extra=extra)}


_NEW = "new: 1 [direct] | pre-existing: 0 []"
_PRE_EXISTING = "new: 0 [] | pre-existing: 1 [direct]"
_UNCLASSIFIED = "new: 0 [] | pre-existing: 0 [] | unclassified: 1 [direct]"
_LOCK_ONLY = "new: 0 [] | pre-existing: 0 [] | lock-only: 1 [direct]"


_FAST = '[project.optional-dependencies]\nspeed = ["fast>=1"]\n'
_SAME = "same-as-checkout"
_DYNAMIC_EXTRAS = _files(direct=None, extra='dynamic = ["optional-dependencies"]\n')


@pytest.mark.skipif(dependency_set(None, _files(direct=None)["pyproject"]) is None, reason="No TOML reader.")
@pytest.mark.parametrize(
    ("baseline", "checkout", "pinned", "others_changed", "attribution", "diagnosed"),
    [
        pytest.param(_files(), _files(), _SAME, False, _PRE_EXISTING, False, id="same-dependencies"),
        pytest.param(_DYNAMIC_EXTRAS, _DYNAMIC_EXTRAS, _SAME, False, _UNCLASSIFIED, True, id="dynamic-extras"),
        pytest.param(_files(), _files(version="1.1"), _SAME, False, _PRE_EXISTING, False, id="version-bump-only"),
        pytest.param(
            _files(direct=None), _files(version="1.1", direct=None), _SAME, False, _PRE_EXISTING, False, id="no-lock"
        ),
        pytest.param(_files(), _files(direct="1.1"), _SAME, False, _LOCK_ONLY, False, id="locked-version-changed"),
        pytest.param(
            _files(), _files(runtime=', { name = "linter" }'), _SAME, False, _LOCK_ONLY, False, id="dev-to-runtime"
        ),
        pytest.param(
            _files(direct=None),
            _files(requirements='"direct>=2"', direct=None),
            _SAME,
            False,
            _NEW,
            False,
            id="requirement-changed",
        ),
        pytest.param(
            _files(extra=_FAST, direct=None),
            _files(requirements='"direct>=1", "fast>=1"', direct=None),
            _SAME,
            False,
            _UNCLASSIFIED,
            False,
            id="extra-moved-into-core",
        ),
        pytest.param(_files(), _files(), _files(direct="1.1"), False, _LOCK_ONLY, False, id="head-differs"),
        pytest.param(
            _files(),
            _files(requirements='"direct>=2"', direct="2.0"),
            _SAME,
            False,
            _NEW,
            False,
            id="requirement-and-lock-changed",
        ),
        pytest.param(
            _files(), _files(direct="1.1"), _SAME, True, _UNCLASSIFIED, False, id="lock-beside-other-manifest"
        ),
        pytest.param(_files(), _files(), _SAME, True, _UNCLASSIFIED, False, id="other-manifest-changed"),
        pytest.param(_files(), _files(), None, False, _UNCLASSIFIED, True, id="head-unreadable"),
        pytest.param(_files(), _files(direct=None), _SAME, False, _LOCK_ONLY, False, id="lock-removed"),
        pytest.param(_files(direct=None), _files(), _SAME, False, _LOCK_ONLY, False, id="lock-added"),
        pytest.param(None, _files(), _SAME, False, _UNCLASSIFIED, True, id="no-published-baseline"),
        pytest.param(
            {**_files(), "lock": 'package = ["bad"]\n'},
            _files(),
            _SAME,
            False,
            _UNCLASSIFIED,
            True,
            id="malformed-lock",
        ),
        pytest.param({**_files(), "lock": ""}, _files(), _SAME, False, _UNCLASSIFIED, True, id="unreadable-lock"),
        pytest.param(
            {**_files(), "pyproject": None}, _files(), _SAME, False, _UNCLASSIFIED, True, id="no-baseline-project"
        ),
        pytest.param(
            _files(), _files(extra='dynamic = ["dependencies"]\n'), _SAME, False, _UNCLASSIFIED, True, id="dynamic"
        ),
    ],
)
def test_vulnerability_is_pre_existing_only_when_release_changes_no_dependency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    feed_stdin: Callable[[str], None],
    capsys: pytest.CaptureFixture[str],
    baseline: dict[str, str | None] | None,
    checkout: dict[str, str | None],
    pinned: dict[str, str | None] | str | None,
    others_changed: bool,
    attribution: str,
    diagnosed: bool,
) -> None:
    """A CVE no changed line names is deferred only when the release ships the published dependencies unchanged."""
    for key, name in (("lock", "uv.lock"), ("pyproject", "pyproject.toml")):
        if checkout[key] is not None:
            (tmp_path / name).write_text(checkout[key], encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    context = {
        "baseline": baseline,
        "release_head": checkout if pinned == _SAME else pinned,
        "other_manifests_changed": others_changed,
        "introduced": [],
    }
    payload = {"dependencies": [{"name": "direct", "version": "1.0", "vulns": [{}]}]}
    feed_stdin(f"{json.dumps(context)}\n{json.dumps(payload)}")

    assert main(["--report-context"]) == 0

    out = capsys.readouterr().out
    assert out.strip().endswith(attribution)
    assert ("scan-partial: baseline dependency set unavailable" in out) == diagnosed


@pytest.mark.skipif(dependency_set(None, _files(direct=None)["pyproject"]) is None, reason="No TOML reader.")
@pytest.mark.parametrize(
    ("before", "after", "elsewhere", "attribution"),
    [
        pytest.param({"requirements": '"bar>=1"'}, {"requirements": '"bar>=1", "direct==1"'}, [], _NEW, id="one-line"),
        pytest.param({"requirements": ""}, {"requirements": "'direct==1'"}, [], _NEW, id="single-quoted"),
        pytest.param({}, {"requirements": '"direct @ https://example.invalid/d.whl"'}, [], _NEW, id="url"),
        pytest.param({}, {"requirements": '\n"direct>=1", # keep\n'}, [], _PRE_EXISTING, id="only-a-comment"),
        pytest.param({}, {"requirements": '"Direct >= 1"'}, [], _PRE_EXISTING, id="other-spelling"),
        pytest.param(
            {"requirements": '"direct>=1,<2"'}, {"requirements": '"direct<2, >=1"'}, [], _PRE_EXISTING, id="other-order"
        ),
        pytest.param({}, {"requirements": '"direct>=1", # keep\n"bar"'}, [], _UNCLASSIFIED, id="comment-beside-change"),
        pytest.param(
            {}, {"extra": '[project.optional-dependencies]\nall = ["direct>=1"]\n'}, [], _UNCLASSIFIED, id="more-groups"
        ),
        pytest.param(
            {"requirements": "", "extra": '[project.optional-dependencies]\ntest = ["direct>=1"]\n'},
            {},
            [],
            _NEW,
            id="test-tool-becomes-runtime",
        ),
        pytest.param({}, {}, ["direct"], _NEW, id="line-in-requirements-file"),
        pytest.param(
            {"direct": "1.0"},
            {"requirements": '"direct>=1", "bar"', "direct": "1.1"},
            ["direct"],
            _NEW,
            id="moved-lock-beside-changed-declaration",
        ),
        pytest.param(
            {"direct": "1.0"},
            {"requirements": '"direct >=1"', "direct": "1.1"},
            ["direct"],
            _LOCK_ONLY,
            id="moved-lock",
        ),
    ],
)
def test_declared_requirements_decide_whatever_their_format(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    feed_stdin: Callable[[str], None],
    capsys: pytest.CaptureFixture[str],
    before: dict[str, str],
    after: dict[str, str],
    elsewhere: list[str],
    attribution: str,
) -> None:
    """A vulnerable package is new when the release declares it anew, not when its line only looks different."""
    baseline, head = (_files(**{"direct": None, **change}) for change in (before, after))
    for key, name in (("lock", "uv.lock"), ("pyproject", "pyproject.toml")):
        if head[key] is not None:
            (tmp_path / name).write_text(head[key], encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    context = {
        "baseline": baseline,
        "release_head": head,
        "other_manifests_changed": bool(elsewhere) and head["lock"] is None,
        "introduced": ["direct"],
        "introduced_elsewhere": elsewhere,
    }
    payload = {"dependencies": [{"name": "direct", "version": "1.0", "vulns": [{}]}]}
    feed_stdin(f"{json.dumps(context)}\n{json.dumps(payload)}")

    assert main(["--report-context"]) == 0
    assert capsys.readouterr().out.strip().endswith(attribution)
