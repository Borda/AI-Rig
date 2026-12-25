"""Tests for ``bin/extract_changed_symbols.py``.

Most tests replace ``run_bounded`` and ``find_on_path`` with autospecced fakes and use a ``tmp_path`` working directory
to control which ``__init__.py`` files ``_find_init_files`` sees. Cases cover ref validation, empty and failing diffs,
symbol extraction, deduplication and the default range. ``TestRealRanges`` runs real Git, because the meaning of a range
is Git's own.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest import mock

import extract_changed_symbols as ecs
import pytest
from _process import git_stdout, requires_git


def _patch_git(
    monkeypatch: pytest.MonkeyPatch,
    *,
    rev_parse_rc: int = 0,
    diff_rc: int = 0,
    diff_stdout: str = "",
) -> list[list[str]]:
    """Fake ``git`` by subcommand (ref validation vs diff) and return the list of recorded commands."""
    calls: list[list[str]] = []

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Record the command, then return the configured ref-validation result or diff payload."""
        calls.append(list(cmd))
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, rev_parse_rc, stdout=b"", stderr=b"fatal: bad revision\n")
        return subprocess.CompletedProcess(cmd, diff_rc, stdout=diff_stdout.encode(), stderr=b"fatal: no diff\n")

    monkeypatch.setattr(ecs, "run_bounded", mock.create_autospec(ecs.run_bounded, side_effect=_fake_run))
    monkeypatch.setattr(ecs, "find_on_path", mock.create_autospec(ecs.find_on_path, return_value="/fake/git"))
    return calls


class TestMain:
    """The CLI prints the sorted, unique ``class``/``def`` names touched in ``__init__.py`` diffs."""

    @pytest.mark.parametrize(
        "ref",
        [
            pytest.param("nonexistent..HEAD", id="left-ref-of-range"),
            pytest.param("HEAD..nonexistent", id="right-ref-of-range"),
            pytest.param("nonexistent...HEAD", id="three-dot-range"),
            pytest.param("nonexistent_ref", id="single-ref"),
        ],
    )
    def test_unresolvable_ref_exits_1_with_reason(
        self, monkeypatch: pytest.MonkeyPatch, workdir: Path, capsys: pytest.CaptureFixture[str], ref: str
    ) -> None:
        """A ref that does not resolve is an error, because empty output reads as "no public symbol changed".

        The release step skips its breaking-change check on empty output, so a shallow clone or a deleted branch must
        stop it with git's own reason instead.
        """
        calls = _patch_git(monkeypatch, rev_parse_rc=128)

        assert ecs.main([ref]) == 1

        printed = capsys.readouterr()
        assert printed.out == ""
        assert f"cannot read range {ref!r}: git rev-parse failed: fatal: bad revision" in printed.err
        assert not any("diff" in call for call in calls)

    def test_failing_diff_exits_1_with_reason(
        self, monkeypatch: pytest.MonkeyPatch, workdir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A diff that git refuses is reported, even when it printed symbol lines before it failed."""
        (workdir / "__init__.py").write_text("")
        _patch_git(monkeypatch, diff_rc=128, diff_stdout="+class Partial:\n")

        assert ecs.main(["a..b"]) == 1

        printed = capsys.readouterr()
        assert printed.out == ""
        assert "git diff failed: fatal: no diff" in printed.err

    def test_slow_diff_exits_1_with_reason(
        self, monkeypatch: pytest.MonkeyPatch, workdir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A diff over its limit ends in the script's own message, after the range itself was read."""
        (workdir / "__init__.py").write_text("")
        _patch_git(monkeypatch)
        answer = ecs.run_bounded.side_effect

        def slow_diff(command: list[str], *, timeout: float) -> subprocess.CompletedProcess[bytes]:
            """Time out on the diff only."""
            if "diff" in command:
                raise subprocess.TimeoutExpired(command, timeout)
            return answer(command, timeout=timeout)

        monkeypatch.setattr(ecs.run_bounded, "side_effect", slow_diff)
        assert ecs.main(["a..b"]) == 1
        assert "timed out after 30 seconds" in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("filename", "content"),
        [
            pytest.param("module.py", "class Foo: pass\n", id="no-init-py-in-tree"),
            pytest.param("__init__.py", "", id="empty-diff-for-unchanged-initializer"),
        ],
    )
    def test_nothing_to_extract_exits_0_with_empty_output(
        self,
        monkeypatch: pytest.MonkeyPatch,
        workdir: Path,
        capsys: pytest.CaptureFixture[str],
        filename: str,
        content: str,
    ) -> None:
        """No ``__init__.py`` in the tree, or an empty diff for an unchanged initializer, exits 0 and prints nothing.

        Both situations are normal (a change that never touched a package surface) and must stay silent.
        """
        (workdir / filename).write_text(content)
        _patch_git(monkeypatch, diff_stdout="")

        rc = ecs.main(["HEAD~1..HEAD"])

        assert rc == 0
        assert capsys.readouterr().out.strip() == ""

    @pytest.mark.parametrize(
        ("diff_stdout", "expected"),
        [
            pytest.param("+class Foo:\n+def bar():\n+    pass\n", ["Foo", "bar"], id="class-and-def-names-extracted"),
            pytest.param(
                "+def zoo():\n+class Alpha:\n+def Beta():\n",
                ["Alpha", "Beta", "zoo"],
                id="symbols-sorted-sort-u-behaviour",
            ),
            pytest.param("+class Dup:\n-class Dup:\n+class Dup:\n", ["Dup"], id="repeated-symbol-printed-once"),
            pytest.param(" class Context: pass\n+class Added:\n", ["Added"], id="context-lines-not-extracted"),
            pytest.param(
                "--- a/__init__.py\n+++ b/__init__.py\n+class Real:\n",
                ["Real"],
                id="diff-header-lines-not-symbol-lines",
            ),
        ],
    )
    def test_symbols_extracted_from_changed_lines(
        self,
        monkeypatch: pytest.MonkeyPatch,
        workdir: Path,
        capsys: pytest.CaptureFixture[str],
        diff_stdout: str,
        expected: list[str],
    ) -> None:
        """Only added or removed ``class``/``def`` lines yield symbols, printed sorted and without duplicates.

        Context lines (no leading +/-) and the ``---``/``+++`` diff header lines are not symbol lines; the same name
        from several diff lines is printed once; output order is the ``sort -u`` order.
        """
        (workdir / "__init__.py").write_text("")
        _patch_git(monkeypatch, diff_stdout=diff_stdout)

        rc = ecs.main(["HEAD~1..HEAD"])

        assert rc == 0
        assert capsys.readouterr().out.splitlines() == expected

    def test_defaults_to_previous_commit_range(self, monkeypatch: pytest.MonkeyPatch, workdir: Path) -> None:
        """Without arguments the script validates and diffs ``HEAD~1..HEAD``.

        The default range goes through ``git rev-parse`` before the diff runs, which is how an unresolvable default (a
        repository with one commit) is detected.
        """
        (workdir / "__init__.py").write_text("")
        calls = _patch_git(monkeypatch)

        ecs.main([])

        assert [call[call.index("HEAD~1..HEAD") - 1] for call in calls] == ["rev-parse", "diff"]


@requires_git
@pytest.mark.integration
class TestRealRanges:
    """Every range form Git accepts reads the same diff Git shows for it, and an impossible one is refused."""

    @pytest.fixture
    def forked(self, workdir: Path) -> Path:
        """Enter a repository on ``topic``; ``topic`` and ``main`` each added one class after ``start``."""
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        git_stdout(workdir, "init", "-q")

        def commit(branch: str, base: str | None, source: str) -> None:
            """Commit ``source`` as the package initializer on a new branch."""
            git_stdout(workdir, "checkout", "-q", *(["-b", branch, base] if base else ["--orphan", branch]))
            (workdir / "__init__.py").write_text(source, encoding="utf-8", newline="\n")
            git_stdout(workdir, "add", "__init__.py")
            git_stdout(workdir, *identity, "commit", "-q", "-m", branch)

        # longer than the added classes, so every diff algorithm keeps it as the unchanged part
        shared = "class Shared:\n    first = 1\n    second = 2\n    third = 3\n    fourth = 4\n"
        commit("start", None, shared)
        commit("main", "start", f"{shared}\n\nclass FromMain:\n    pass\n")
        commit("topic", "start", f"class FromTopic:\n    pass\n\n\n{shared}")
        return workdir

    @pytest.mark.parametrize(
        ("range_arg", "expected"),
        [
            pytest.param("main..topic", ["FromMain", "FromTopic"], id="two-dot-compares-both-ends"),
            pytest.param("main...topic", ["FromTopic"], id="three-dot-starts-at-merge-base"),
            pytest.param("main...", ["FromTopic"], id="omitted-end-is-head"),
            pytest.param("..main", ["FromMain", "FromTopic"], id="omitted-start-is-head"),
            pytest.param("start", ["FromTopic"], id="single-revision-against-working-tree"),
        ],
    )
    def test_range_form_yields_its_symbols(
        self, forked: Path, capsys: pytest.CaptureFixture[str], range_arg: str, expected: list[str]
    ) -> None:
        """The printed names are those of the lines Git reports as added or removed for that form."""
        assert ecs.main([range_arg]) == 0
        assert capsys.readouterr().out.split() == expected

    def test_three_dot_range_without_common_history_is_refused(
        self, forked: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Both refs resolve, but Git finds no merge base for the diff, so the run ends with that reason."""
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
        git_stdout(forked, "checkout", "-q", "--orphan", "unrelated")
        git_stdout(forked, *identity, "commit", "-q", "-m", "unrelated")
        assert ecs.main(["main...unrelated"]) == 1
        printed = capsys.readouterr()
        assert printed.out == ""
        assert "no merge base" in printed.err

    def test_file_name_is_not_a_revision(self, forked: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """A lone argument that names a file is refused, although ``git rev-parse`` alone would echo it back."""
        assert ecs.main(["__init__.py"]) == 1
        assert "bad revision" in capsys.readouterr().err


class TestFindInitFiles:
    """The capped search for package initializers returns the same files on every machine."""

    @mock.patch.object(ecs, "_MAX_INIT_FILES", 4)
    def test_cap_keeps_the_first_files_in_sorted_order(self, workdir: Path) -> None:
        """The cap keeps the first folders by name, and neither a hidden folder nor ``node_modules`` uses a place.

        The folders are created out of order and far outnumber the cap, so neither creation order nor a file system's
        own listing order gives this result by chance.
        """
        names = [f"pkg{number:02}" for number in (7, 11, 2, 9, 0, 5, 12, 3, 10, 1, 8, 4, 6)]
        for folder in (".hidden", "node_modules/dep", *names, "pkg00/sub", "pkg00/.cache", "pkg00/node_modules"):
            (workdir / folder).mkdir(parents=True, exist_ok=True)
            (workdir / folder / "__init__.py").touch()

        found = [path.as_posix() for path in ecs._find_init_files()]

        assert found == [f"{name}/__init__.py" for name in ("pkg00", "pkg00/sub", "pkg01", "pkg02")]
