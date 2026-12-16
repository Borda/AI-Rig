"""Tests for ``bin/resolve-anti-overwrite-path.py`` — first free ``<dir>/<stem>.md`` resolver.

Covers the free path, the ``-2``/``-3`` counter when names are taken (files and directories), the textual path form,
rejection of empty arguments and ``..`` traversal, and the ``--branch-date`` / ``--mkdir`` flags.
"""

from __future__ import annotations

import datetime
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from _research_git_env import GIT_REPO_ENV_KEYS
from _research_marks import skip_no_symlink
from _research_text import load_module

_mod = load_module(
    Path(__file__).resolve().parents[2] / "bin" / "resolve-anti-overwrite-path.py",
    "research_resolve_anti_overwrite_path",
)

main = _mod.main


def _occupy(root: Path, files: list[str], dirs: list[str]) -> None:
    """Create the given files and directories under ``root``."""
    for name in files:
        (root / name).write_text("x", encoding="utf-8")
    for name in dirs:
        (root / name).mkdir()


class TestResolve:
    """The printed path for a given directory state."""

    @pytest.mark.parametrize(
        ("files", "dirs", "expected"),
        [
            pytest.param([], [], "report.md", id="free"),
            pytest.param(["report.md"], [], "report-2.md", id="first-taken"),
            pytest.param(["report.md", "report-2.md"], [], "report-3.md", id="two-taken"),
            pytest.param([], ["report.md"], "report-2.md", id="directory-squatting-on-name"),
        ],
    )
    def test_first_free_name(
        self, files: list[str], dirs: list[str], expected: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The counter suffix starts at 2 and skips every existing entry, directories included.

        A directory on the target name must also push the counter forward, else the caller's Write fails on a path this
        script declared free.
        """
        _occupy(tmp_path, files, dirs)

        code = main(["resolve-anti-overwrite-path.py", str(tmp_path), "report"])

        assert code == 0
        assert capsys.readouterr().out.strip() == f"{tmp_path}/{expected}"

    def test_creates_nothing(self, tmp_path: Path) -> None:
        """Resolution is pure: the directory is left untouched, callers keep their own ``mkdir -p``.

        Resolving inside a directory that does not exist yet must not create it as a side effect.
        """
        main(["resolve-anti-overwrite-path.py", str(tmp_path / "absent"), "report"])

        assert not (tmp_path / "absent").exists()

    def test_relative_dir_is_printed_verbatim(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A ``./`` prefix survives, since callers capture the string as their report path.

        Runs from an empty cwd so the relative directory is guaranteed absent and the first name is free.
        """
        monkeypatch.chdir(tmp_path)

        main(["resolve-anti-overwrite-path.py", "./.reports/research", "report"])

        assert capsys.readouterr().out.strip() == "./.reports/research/report.md"


class TestRejected:
    """Arguments that exit 2 with nothing printed to stdout."""

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param(["resolve-anti-overwrite-path.py"], id="no-args"),
            pytest.param(["resolve-anti-overwrite-path.py", "dir"], id="no-stem"),
            pytest.param(["resolve-anti-overwrite-path.py", "", "stem"], id="empty-dir"),
            pytest.param(["resolve-anti-overwrite-path.py", "dir", ""], id="empty-stem"),
            pytest.param(["resolve-anti-overwrite-path.py", "../out", "stem"], id="dir-traversal"),
            pytest.param(["resolve-anti-overwrite-path.py", "dir", "a/../../b"], id="stem-traversal"),
            pytest.param(["resolve-anti-overwrite-path.py", "dir\\..\\out", "stem"], id="backslash-traversal"),
        ],
    )
    def test_invalid_arguments(self, argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
        """Missing, empty or ``..``-bearing arguments exit 2 and print no path."""
        code = main(argv)

        assert code == 2
        assert capsys.readouterr().out == ""


_PROG = "resolve-anti-overwrite-path.py"
_FIXED_DAY = datetime.date(2026, 3, 9)


def _git_answer(monkeypatch: pytest.MonkeyPatch, *, stdout: str = "", returncode: int = 0) -> list[list[str]]:
    """Replace the git call with a canned answer; the returned list records each argv the script ran."""
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr="")

    monkeypatch.setattr(_mod.subprocess, "run", fake_run)
    return calls


def _git_raises(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    """Replace the git call with one that raises ``error``."""

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        raise error

    monkeypatch.setattr(_mod.subprocess, "run", fake_run)


class TestBranchDate:
    """``--branch-date`` appends ``-<branch>-<date>`` to the stem before the counter probe."""

    @pytest.fixture(autouse=True)
    def _frozen_day(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Pin the clock so the expected stem is deterministic."""
        monkeypatch.setattr(_mod, "_today", lambda: _FIXED_DAY)

    @pytest.mark.parametrize(
        ("stdout", "expected_branch"),
        [
            pytest.param("feature/x\n", "feature-x", id="slash-branch"),
            pytest.param("feature/deep/x\n", "feature-deep-x", id="every-slash"),
            pytest.param("dev\n", "dev", id="plain-branch"),
            pytest.param("", "main", id="detached-head-prints-nothing"),
            pytest.param("\n", "main", id="blank-line"),
            pytest.param("feature\N{NO-BREAK SPACE}\n", "feature\N{NO-BREAK SPACE}", id="trailing-no-break-space"),
            pytest.param(
                "\N{IDEOGRAPHIC SPACE}feature\N{LINE SEPARATOR}\n",
                "\N{IDEOGRAPHIC SPACE}feature\N{LINE SEPARATOR}",
                id="edge-unicode-whitespace",
            ),
        ],
    )
    def test_branch_slug(
        self,
        stdout: str,
        expected_branch: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A ``/`` branch becomes ``-``; an empty answer (detached HEAD) falls back to ``main``.

        Git allows Unicode whitespace in a branch name, so only the line terminator git prints is dropped: two branches
        that differ in such a character keep separate report stems.
        """
        calls = _git_answer(monkeypatch, stdout=stdout)

        code = main([_PROG, str(tmp_path), "fortify", "--branch-date"])

        assert code == 0
        assert capsys.readouterr().out.strip() == f"{tmp_path}/fortify-{expected_branch}-2026-03-09.md"
        assert [[Path(cmd[0]).stem, *cmd[1:]] for cmd in calls] == [["git", "branch", "--show-current"]]

    @pytest.mark.parametrize(
        "failure",
        [
            pytest.param(FileNotFoundError("git"), id="git-missing"),
            pytest.param(PermissionError("git"), id="git-not-executable"),
            pytest.param(subprocess.TimeoutExpired(cmd="git", timeout=3), id="git-hangs"),
        ],
    )
    def test_unavailable_git_falls_back_to_main(
        self,
        failure: BaseException,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A missing, unrunnable or wedged git never fails the call: the branch is ``main``."""
        _git_raises(monkeypatch, failure)

        code = main([_PROG, str(tmp_path), "run", "--branch-date"])

        assert code == 0
        assert capsys.readouterr().out.strip() == f"{tmp_path}/run-main-2026-03-09.md"

    def test_outside_repository_falls_back_to_main(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Git exits non-zero outside a work tree (128): whatever it printed is ignored."""
        _git_answer(monkeypatch, stdout="stale-branch\n", returncode=128)

        main([_PROG, str(tmp_path), "judge", "--branch-date"])

        assert capsys.readouterr().out.strip() == f"{tmp_path}/judge-main-2026-03-09.md"

    @pytest.mark.parametrize("suffix", [b"\xff", b"\xfe"])
    def test_branch_slug_preserves_non_utf8_bytes(self, suffix: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
        """Distinct raw Git branch names must round-trip without sharing a replacement character."""
        run = subprocess.run

        def branch_output(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            assert cmd[1:] == ["branch", "--show-current"]
            data = b"feature/" + suffix + b"\n"
            return run([sys.executable, "-I", "-c", f"import sys; sys.stdout.buffer.write({data!r})"], **kwargs)

        monkeypatch.setattr(_mod.subprocess, "run", branch_output)
        assert _mod._branch_slug().encode("utf-8", "surrogateescape") == b"feature-" + suffix

    def test_git_call_is_bounded(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The git subprocess carries a timeout inside the caller's 5 s tool bound and decodes as UTF-8.

        An unbounded call would hang the skill on a wedged repo, and the locale codec would fail on a non-ASCII branch
        name under a Windows code page.
        """
        seen: dict[str, object] = {}

        def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            seen.update(kwargs)
            return subprocess.CompletedProcess(cmd, 0, stdout="b\n", stderr="")

        monkeypatch.setattr(_mod.subprocess, "run", fake_run)

        main([_PROG, str(tmp_path), "retro", "--branch-date"])

        timeout = seen["timeout"]
        assert isinstance(timeout, (int, float))
        assert 0 < timeout < 5
        assert seen["encoding"] == "utf-8"

    def test_counter_applies_to_dated_stem(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A same-day re-run gets ``-2`` after the date, never before it."""
        _git_answer(monkeypatch, stdout="dev\n")
        (tmp_path / "fortify-dev-2026-03-09.md").write_text("x", encoding="utf-8")

        main([_PROG, str(tmp_path), "fortify", "--branch-date"])

        assert capsys.readouterr().out.strip() == f"{tmp_path}/fortify-dev-2026-03-09-2.md"

    @pytest.mark.parametrize(
        "argv_tail",
        [
            pytest.param(["--branch-date", "{dir}", "fortify"], id="flag-first"),
            pytest.param(["{dir}", "--branch-date", "fortify"], id="flag-between"),
            pytest.param(["{dir}", "fortify", "--branch-date"], id="flag-last"),
        ],
    )
    def test_flag_position_is_free(
        self, argv_tail: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Flags may sit before, between or after the positionals."""
        _git_answer(monkeypatch, stdout="dev\n")

        code = main([_PROG, *[arg.format(dir=tmp_path) for arg in argv_tail]])

        assert code == 0
        assert capsys.readouterr().out.strip() == f"{tmp_path}/fortify-dev-2026-03-09.md"

    def test_no_git_call_without_flag(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The two-positional form stays pure: git is never consulted."""
        calls = _git_answer(monkeypatch, stdout="dev\n")

        main([_PROG, str(tmp_path), "report"])

        assert calls == []

    def test_real_git_branch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Against a real repository a ``feature/x`` branch prints as ``feature-x``.

        Variables a git hook exports are cleared first, so neither ``git init`` nor the resolver's own git call can
        reach the repository this suite runs in.
        """
        for key in GIT_REPO_ENV_KEYS:
            monkeypatch.delenv(key, raising=False)
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "--quiet"], cwd=repo, check=True, timeout=30)
        subprocess.run(
            ["git", "symbolic-ref", "HEAD", "refs/heads/feature/x"],
            cwd=repo,
            check=True,
            timeout=30,
        )
        monkeypatch.chdir(repo)
        monkeypatch.setattr(_mod, "_today", lambda: _FIXED_DAY)

        main([_PROG, "out", "fortify", "--branch-date"])

        assert capsys.readouterr().out.strip() == "out/fortify-feature-x-2026-03-09.md"


class TestRealClock:
    """The date is the machine's local day, the clock ``date +%Y-%m-%d`` read."""

    def test_stem_ends_in_local_iso_day(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No clock pin: the printed day is today's local date, allowing for a midnight rollover mid-call."""
        _git_answer(monkeypatch, stdout="dev\n")
        before = datetime.date.today()

        main([_PROG, str(tmp_path), "run-team", "--branch-date"])

        after = datetime.date.today()
        printed = capsys.readouterr().out.strip()
        assert printed in {f"{tmp_path}/run-team-dev-{day:%Y-%m-%d}.md" for day in (before, after)}


class TestMkdir:
    """``--mkdir`` creates the directory before probing, and only when asked."""

    def test_creates_missing_directory_tree(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Missing parents are created, and the first name in the new directory is free."""
        target = tmp_path / ".reports" / "research"

        code = main([_PROG, str(target), "fortify", "--mkdir"])

        assert code == 0
        assert target.is_dir()
        assert capsys.readouterr().out.strip() == f"{target}/fortify.md"

    def test_existing_directory_is_no_error(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """A second run finds the directory in place and still counts taken names."""
        (tmp_path / "fortify.md").write_text("x", encoding="utf-8")

        code = main([_PROG, str(tmp_path), "fortify", "--mkdir"])

        assert code == 0
        assert capsys.readouterr().out.strip() == f"{tmp_path}/fortify-2.md"

    def test_creation_failure_exits_1_without_path(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """A file squatting on the directory name makes ``mkdir`` fail on every OS: exit 1, nothing on stdout."""
        blocker = tmp_path / "reports"
        blocker.write_text("x", encoding="utf-8")

        code = main([_PROG, str(blocker), "fortify", "--mkdir"])

        captured = capsys.readouterr()
        assert code == 1
        assert captured.out == ""
        assert "cannot create" in captured.err

    def test_without_flag_nothing_is_created(self, tmp_path: Path) -> None:
        """The flag is opt-in: the default call leaves a missing directory missing."""
        main([_PROG, str(tmp_path / "absent"), "report"])

        assert not (tmp_path / "absent").exists()

    def test_combined_with_branch_date(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The call shape the report sites use: both flags, directory created, dated path printed."""
        _git_answer(monkeypatch, stdout="dev\n")
        monkeypatch.setattr(_mod, "_today", lambda: _FIXED_DAY)
        target = tmp_path / "reports"

        code = main([_PROG, str(target), "retro", "--branch-date", "--mkdir"])

        assert code == 0
        assert target.is_dir()
        assert capsys.readouterr().out.strip() == f"{target}/retro-dev-2026-03-09.md"


class TestFlagValidation:
    """Argument checks still run first, and flags add no way around them."""

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param([_PROG, "dir", "stem", "--unknown"], id="unknown-flag"),
            pytest.param([_PROG, "dir", "stem", "--branch_date"], id="underscore-spelling"),
            pytest.param([_PROG, "../out", "stem", "--branch-date", "--mkdir"], id="dir-traversal"),
            pytest.param([_PROG, "dir", "a/../b", "--mkdir"], id="stem-traversal"),
            pytest.param([_PROG, "dir", "--branch-date", "--mkdir"], id="flags-without-stem"),
            pytest.param([_PROG, "--branch-date"], id="flag-only"),
            pytest.param([_PROG, "", "stem", "--mkdir"], id="empty-dir"),
        ],
    )
    def test_rejected_before_any_side_effect(
        self,
        argv: list[str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Exit 2, no stdout, and neither git nor the filesystem is touched."""
        monkeypatch.chdir(tmp_path)
        calls = _git_answer(monkeypatch, stdout="dev\n")

        code = main(argv)

        assert code == 2
        assert capsys.readouterr().out == ""
        assert calls == []
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("flag", [pytest.param("--help", id="long"), pytest.param("-h", id="short")])
    def test_help_prints_usage_and_no_path(
        self, flag: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Help exits 0 with the usage text and creates nothing."""
        monkeypatch.chdir(tmp_path)

        code = main([_PROG, flag])

        out = capsys.readouterr().out
        assert code == 0
        assert "--branch-date" in out
        assert "--mkdir" in out
        assert list(tmp_path.iterdir()) == []

    def test_legacy_two_argument_output_is_unchanged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The call form topic and verify use prints the bare ``<dir>/<stem>.md`` path, byte for byte."""
        calls = _git_answer(monkeypatch, stdout="dev\n")
        monkeypatch.chdir(tmp_path)

        code = main([_PROG, ".reports/research", "topic-main-2026-01-02"])

        assert code == 0
        assert capsys.readouterr().out == ".reports/research/topic-main-2026-01-02.md\n"
        assert calls == []


def test_junction_blocks_report_directory_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Windows junction on the route must stop mkdir before any child is created."""
    monkeypatch.chdir(tmp_path)
    junction = Path.cwd() / ".reports" / "research"
    junction.mkdir(parents=True)
    tag = 0xA0000003
    monkeypatch.setattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", tag, raising=False)
    lstat = Path.lstat

    def junction_metadata(path: Path) -> os.stat_result | SimpleNamespace:
        if path == junction:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_reparse_tag=tag)
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", junction_metadata)
    code = main([_PROG, ".reports/research/new", "run", "--mkdir"])

    assert code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "junction" in output.err
    assert not (junction / "new").exists()


def test_candidate_probe_error_refuses_unconfirmed_path(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An oversized filename cannot count as available."""
    code = main([_PROG, str(tmp_path), "x" * 260])

    assert code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "cannot inspect" in output.err


@skip_no_symlink
def test_absolute_report_path_outside_project_refuses_linked_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An absolute path outside cwd must be checked before mkdir traverses a linked ancestor."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "reports"
    link.symlink_to(target, target_is_directory=True)

    assert main([_PROG, str(link / "new"), "run", "--mkdir"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "is a symbolic link" in output.err
    assert not (target / "new").exists()


@skip_no_symlink
def test_linked_report_directory_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A report directory reached through a symbolic link is refused, so no report lands in the link's target."""
    outside = tmp_path / "outside"
    outside.mkdir()
    project = tmp_path / "project"
    (project / ".reports").mkdir(parents=True)
    (project / ".reports" / "research").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(project)

    assert _mod.main(["resolve-anti-overwrite-path.py", ".reports/research", "run", "--mkdir"]) == 1

    assert "is a symbolic link" in capsys.readouterr().err
    assert list(outside.iterdir()) == []


@skip_no_symlink
def test_dangling_link_at_candidate_counts_as_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A dangling link at the report name is taken: a Write through it would land wherever the link points."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "run.md").symlink_to(tmp_path / "missing.md")
    monkeypatch.chdir(tmp_path)

    assert _mod.main(["resolve-anti-overwrite-path.py", "out", "run"]) == 0

    assert capsys.readouterr().out.strip() == "out/run-2.md"
