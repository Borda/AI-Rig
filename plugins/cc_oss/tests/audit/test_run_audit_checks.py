"""Tests for ``bin/run_audit_checks.py``.

The ``audit`` fixture patches subprocess calls and moves the working directory into ``tmp_path`` so filesystem scans
only see fixture files. Dependency attribution also runs against real Git in a temporary repository. Covers argument
parsing, the tag-injection guard, the gh preflight, check-banner emission, the grep helpers and the range resolution.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import sysconfig
from collections.abc import Callable, Iterator
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest
import run_audit_checks as rac

_BANNERS = [
    "--- check: gh-auth ---",
    "--- check: repo-state ---",
    "--- check: ci-health ---",
    "--- check: open-issues-prs ---",
    "--- check: docs-alignment ---",
    "--- check: version-consistency ---",
    "--- check: code-signals ---",
    "--- check: end ---",
]


def _tool_name(executable: str) -> str:
    """Match resolved tools across both path separators and Windows executable spellings."""
    return PureWindowsPath(executable).name.casefold().removesuffix(".exe")


def _dispatch(responses: dict[str, tuple[int, str]]) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """Build a ``run_bounded`` stub dispatching on ``<binary> <first subcommand>``.

    The first pattern contained in that key wins; an unmatched command succeeds with empty output.
    """

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Return the canned response for one command."""
        key = f"{_tool_name(cmd[0])} {cmd[1] if len(cmd) > 1 else ''}".strip()
        if key == "git rev-parse" and cmd[2:] == ["--show-toplevel"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{Path.cwd().as_posix()}\n".encode(), stderr=b"")
        for pattern, (rc, out) in responses.items():
            if pattern in key:
                return subprocess.CompletedProcess(cmd, rc, stdout=out.encode(), stderr=b"")
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    return _fake_run


def _happy_dispatch() -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """Return a ``run_bounded`` stub that makes every check pass."""
    return _dispatch(
        {
            "gh auth": (0, "Logged in to github.com\n"),
            "git status": (0, ""),
            "git log": (0, "abc123 some commit\n"),
            "git rev-parse": (0, "main"),
            "git diff": (0, ""),
            "git describe": (0, "v1.0.0"),
            "git remote": (0, "origin\n"),
            "gh run": (0, "[]"),
            "gh repo": (0, "main\n"),
            "gh issue": (0, "[]"),
            "gh pr": (0, "[]"),
        }
    )


def _write_numbered_files(root: Path, prefix: str, template: str, count: int) -> None:
    """Write ``count`` files ``<prefix><i>.py`` under ``root``, each holding ``template`` with ``{i}`` filled in."""
    for i in range(count):
        (root / f"{prefix}{i}.py").write_text(template.format(i=i))


def _which_without(missing: str) -> Callable[[str], str | None]:
    """Build a ``which`` stub that finds every tool except ``missing``."""
    return lambda cmd: None if _tool_name(cmd) == missing else f"/fake/{cmd}"


@pytest.fixture
def repo_dir(workdir: Path) -> Path:
    """Run the test from inside ``tmp_path``, so scans only see files the test writes."""
    return workdir


@pytest.fixture
def audit(repo_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """Stub tool lookup and bounded execution, exposing both mocks to retune per test."""
    monkeypatch.delenv("LAST_TAG", raising=False)
    with (
        mock.patch.object(rac, "find_on_path", autospec=True, side_effect=_which_without("")) as which,
        mock.patch.object(rac, "run_bounded", autospec=True, side_effect=_happy_dispatch()) as run,
    ):
        yield SimpleNamespace(which=which, run=run)


class TestMainArgs:
    """Main: argument parsing and the tag-injection guard."""

    def test_unknown_arg_exits_1(self, audit: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
        """Unrecognized flag → exit 1 with 'unknown arg' on stderr."""
        rc = rac.main(["--unknown"])
        assert (rc, "unknown arg" in capsys.readouterr().err) == (1, True)

    def test_accepts_repository_tag_and_range(self, audit: SimpleNamespace) -> None:
        """Repository, tag and range options are accepted together."""
        assert rac.main(["--repo", "owner/repo", "--tag", "v1.0.0", "--range", "v0.9.0..HEAD"]) == 0

    @pytest.mark.parametrize("bad_tag", ["-injected", "--injected", "-x"])
    def test_rejects_tag_starting_with_dash(
        self,
        audit: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        bad_tag: str,
    ) -> None:
        """``LAST_TAG`` starting with '-' → exit 2 with 'invalid tag' on stderr.

        The tag reaches ``git`` as an argument, where a leading dash would be read as an option rather than a ref.
        """
        monkeypatch.setenv("LAST_TAG", bad_tag)
        audit.run.side_effect = _dispatch({})
        rc = rac.main([])
        assert (rc, "invalid tag" in capsys.readouterr().err) == (2, True)


class TestGhPreflight:
    """Main: with a configured remote, the audit cannot proceed without an installed, authenticated ``gh``."""

    @pytest.mark.parametrize(
        ("which_side_effect", "responses"),
        [
            pytest.param(_which_without("gh"), {"git describe": (0, "v1.0.0")}, id="gh-not-on-path"),
            pytest.param(_which_without(""), {"gh auth": (1, "not logged in")}, id="gh-not-authenticated"),
        ],
    )
    def test_exits_2_when_gh_is_unusable(
        self,
        audit: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
        which_side_effect: Callable[[str], str | None],
        responses: dict[str, tuple[int, str]],
    ) -> None:
        """``gh`` missing from PATH, or present but not logged in, in a repository with a remote → exit 2.

        The later checks of such a repository read GitHub, so continuing without a working ``gh`` would report empty
        results as clean.
        """
        monkeypatch.setenv("LAST_TAG", "v1.0.0")
        audit.which.side_effect = which_side_effect
        audit.run.side_effect = _dispatch({"git remote": (0, "origin\n"), **responses})
        assert rac.main(["--range", "v1.0.0..HEAD"]) == 2


class TestOutput:
    """Main: what the audit prints."""

    def test_emits_every_check_banner(self, audit: SimpleNamespace, capsys: pytest.CaptureFixture[str]) -> None:
        """All mocked tools pass → every check banner and the end banner are emitted.

        The release skill splits the output on these banners, so a missing one hides a whole check from the report.
        """
        rc = rac.main(["--range", "v1.0.0..HEAD"])
        out = capsys.readouterr().out
        assert (rc, [banner for banner in _BANNERS if banner not in out]) == (0, [])

    def test_includes_requested_tag_in_version_section(
        self, audit: SimpleNamespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The requested tag appears in the version-consistency output."""
        rac.main(["--range", "v1.0.0..HEAD", "--tag", "v2.0.0"])
        assert "v2.0.0" in capsys.readouterr().out

    @pytest.mark.parametrize(
        "repo", [pytest.param([], id="implicit"), pytest.param(["--repo", "team/project"], id="explicit")]
    )
    def test_open_prs_use_default_branch_from_gh_without_origin(
        self, audit: SimpleNamespace, capsys: pytest.CaptureFixture[str], repo: list[str]
    ) -> None:
        """An upstream-only checkout uses the branch from the same GitHub scope as the open PR listing."""
        github = _dispatch({"gh repo": (0, "develop\n"), "gh pr": (0, '[{"number": 19}]')})
        happy = _happy_dispatch()

        def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
            """Model an upstream remote and independently successful GitHub queries."""
            if cmd[1:] == ["remote"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=b"upstream\n", stderr=b"")
            if cmd[1:] == ["remote", "show", "origin"]:
                return subprocess.CompletedProcess(cmd, 2, stdout=b"", stderr=b"no such remote")
            if _tool_name(cmd[0]) == "gh" and cmd[1] in {"repo", "pr"}:
                return github(cmd, **kwargs)
            return happy(cmd, **kwargs)

        audit.run.side_effect = run
        assert rac.main(["--range", "v1.0.0..HEAD", *repo]) == 0

        out = capsys.readouterr().out
        assert '## open PRs targeting develop:\n[{"number": 19}]' in out
        assert "check-incomplete: default branch" not in out
        repo_call = next(call.args[0] for call in audit.run.call_args_list if call.args[0][1:3] == ["repo", "view"])
        pr_call = next(call.args[0] for call in audit.run.call_args_list if call.args[0][1:3] == ["pr", "list"])
        ci_call = next(call.args[0] for call in audit.run.call_args_list if call.args[0][1:3] == ["run", "list"])
        assert pr_call[pr_call.index("--base") + 1] == "develop"
        assert ("team/project" in repo_call, "--repo=team/project" in pr_call) == (bool(repo), bool(repo))
        assert ("--repo=team/project" in ci_call) == bool(repo)
        assert "headSha" in ci_call[ci_call.index("--json") + 1].split(",")

    def test_source_scans_start_at_repo_root_from_subdirectory(
        self,
        audit: SimpleNamespace,
        repo_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A root-level version and release marker are found even when the caller starts deeper in the checkout."""
        (repo_dir / "root_module.py").write_text(
            '__version__ = "9.2"\n# FIXME root release blocker\n', encoding="utf-8"
        )
        subdir = repo_dir / "nested"
        subdir.mkdir()
        monkeypatch.chdir(subdir)
        happy = _happy_dispatch()

        def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
            """Provide Git's checkout root independently of the caller's working directory."""
            if cmd[1:] == ["rev-parse", "--show-toplevel"]:
                return subprocess.CompletedProcess(cmd, 0, stdout=f"{repo_dir.as_posix()}\r\n".encode(), stderr=b"")
            return happy(cmd, **kwargs)

        audit.run.side_effect = run
        audit.which.side_effect = _which_without("pip-audit")
        assert rac.main(["--range", "v1.0.0..HEAD"]) == 0

        out = capsys.readouterr().out
        assert 'root_module.py:1:__version__ = "9.2"' in out
        assert "root_module.py:2:# FIXME root release blocker" in out
        assert Path.cwd().resolve() == subdir.resolve()

    def test_reports_missing_pip_audit_with_greppable_signal(
        self, audit: SimpleNamespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A missing audit dependency is reported on a greppable line without failing the overall command.

        Check 6 turns this signal into the install-or-skip question (see ``templates/audit-checks.md``), so it must be
        emitted exactly when ``pip-audit`` is absent.
        """
        audit.which.side_effect = _which_without("pip-audit")
        rc = rac.main(["--range", "v1.0.0..HEAD"])
        out = capsys.readouterr().out
        assert (rc, rac.PIP_AUDIT_MISSING_SIGNAL in out, "install with: pip install pip-audit" in out) == (
            0,
            True,
            True,
        )

    def test_omits_pip_audit_signal_when_available(
        self, audit: SimpleNamespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The missing-tool signal is absent when the audit dependency is available."""
        rc = rac.main(["--range", "v1.0.0..HEAD"])
        assert (rc, rac.PIP_AUDIT_MISSING_SIGNAL in capsys.readouterr().out) == (0, False)


class TestRangeResolution:
    """Main: the release range comes from ``--range``, ``LAST_TAG`` or the initial commit."""

    def test_uses_last_tag_env_when_no_range_given(
        self, audit: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``LAST_TAG`` forms the range left side when ``--range`` is not supplied."""
        monkeypatch.setenv("LAST_TAG", "v0.5.0")
        rc = rac.main([])
        assert (rc, "v0.5.0..HEAD" in capsys.readouterr().out) == (0, True)

    def test_falls_back_to_initial_commit_without_tags(
        self, audit: SimpleNamespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No tags at all → the initial commit SHA is the range left side.

        A brand-new repository has nothing to diff against, so the audit must still cover its whole history.
        """
        audit.run.side_effect = _dispatch(
            {"git describe": (1, ""), "git rev-list": (0, "deadbeef\n"), "gh auth": (0, "Logged in\n")}
        )
        rc = rac.main([])
        assert (rc, "deadbeef" in capsys.readouterr().out) == (0, True)

    @pytest.mark.parametrize(
        ("repo_response", "expected"),
        [
            pytest.param((0, "develop\r\n"), "develop", id="parses-default-branch"),
            pytest.param((0, ""), None, id="missing-default-branch"),
            pytest.param((0, "develop\nmain\n"), None, id="multiple-lines-are-incomplete"),
            pytest.param((1, "main\n"), None, id="failed-lookup-with-stdout"),
        ],
    )
    @mock.patch("run_audit_checks.run_bounded", autospec=True)
    def test_detect_trunk(
        self,
        run: mock.MagicMock,
        repo_response: tuple[int, str],
        expected: str | None,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Only a successful lookup with a named default branch supplies a PR base."""
        run.side_effect = _dispatch({"gh repo": repo_response})
        assert rac._detect_trunk("/fake/gh", "") == expected
        assert ("check-incomplete:" in capsys.readouterr().out) == (expected is None)


class TestGrepScans:
    """_grep_version_files / _grep_code_signals: bounded scans of the checked-out tree.

    These write real files into ``tmp_path`` and scan them: the file walk is the behaviour under test.
    """

    @pytest.mark.parametrize(
        ("scan", "filename", "content", "needle"),
        [
            pytest.param(rac._grep_version_files, "mod.py", '__version__ = "1.0.0"\n', "__version__", id="version-py"),
            pytest.param(
                rac._grep_version_files,
                "pyproject.toml",
                '[project]\nversion = "0.1.0"\n',
                "version",
                id="version-toml",
            ),
            pytest.param(
                rac._grep_code_signals, "src.py", "# FIXME: clean this up\nx = 1\n", "FIXME", id="signal-fixme"
            ),
            pytest.param(
                rac._grep_code_signals,
                "src.py",
                "# TODO before release: update changelog\n",
                "TODO",
                id="signal-todo-release",
            ),
        ],
    )
    def test_finds_match(self, repo_dir: Path, scan: Any, filename: str, content: str, needle: str) -> None:
        """A Python ``__version__`` or TOML ``version =`` line, and a FIXME or release-TODO comment, are returned."""
        (repo_dir / filename).write_text(content)
        assert any(needle in result for result in scan())

    @pytest.mark.parametrize(
        ("scan", "dirname", "filename", "content", "needle"),
        [
            pytest.param(
                rac._grep_version_files, ".git", "config.py", '__version__ = "0.0.1"\n', ".git", id="version-git-dir"
            ),
            pytest.param(
                rac._grep_code_signals, "tests", "test_x.py", "# FIXME in test\n", "FIXME", id="signals-tests-dir"
            ),
        ],
    )
    def test_excludes_directory(
        self, repo_dir: Path, scan: Any, dirname: str, filename: str, content: str, needle: str
    ) -> None:
        """Files inside ``.git/`` are not scanned for versions, and files inside ``tests/`` not for code signals."""
        (repo_dir / dirname).mkdir()
        (repo_dir / dirname / filename).write_text(content)
        assert not any(needle in result for result in scan())

    @pytest.mark.parametrize(
        ("scan", "content"),
        [
            pytest.param(rac._grep_version_files, '__version__ = "1"\r\n', id="version"),
            pytest.param(rac._grep_code_signals, "# FIXME before release\r\n", id="code-signals"),
        ],
    )
    @mock.patch.object(rac, "_MAX_SCAN_FILES", 1)
    def test_scans_current_checkout_without_nested_worktree_noise(
        self, repo_dir: Path, capsys: pytest.CaptureFixture[str], scan: Any, content: str
    ) -> None:
        """The root worktree container cannot exhaust the cap or hide a same-named source directory."""
        other_checkout = repo_dir / ".worktrees" / "other checkout"
        source = repo_dir / "src" / ".worktrees"
        other_checkout.mkdir(parents=True)
        source.mkdir(parents=True)
        (other_checkout / "other.py").write_bytes(content.encode())
        (source / "own.py").write_bytes(content.encode())

        assert [line.split(":", 1)[0] for line in scan()] == [str(Path("src", ".worktrees", "own.py"))]
        assert "scan-partial:" not in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("scan", "limit_name", "prefix", "content"),
        [
            pytest.param(
                rac._grep_version_files, "_MAX_VERSION_LINES", "m", '__version__ = "{i}"\n', id="version-lines"
            ),
            pytest.param(rac._grep_code_signals, "_MAX_SIGNAL_LINES", "s", "# FIXME item {i}\n", id="signal-lines"),
        ],
    )
    def test_reports_match_cap(
        self, repo_dir: Path, capsys: pytest.CaptureFixture[str], scan: Any, limit_name: str, prefix: str, content: str
    ) -> None:
        """A result cap retains the reported matches and discloses omitted matches."""
        limit = getattr(rac, limit_name)
        _write_numbered_files(repo_dir, prefix, content, limit + 5)
        assert len(scan()) == limit
        assert f"scan-partial: match limit {limit} reached" in capsys.readouterr().out

    @pytest.mark.parametrize("scan", [rac._grep_version_files, rac._grep_code_signals])
    def test_returns_empty_list_without_matches(self, repo_dir: Path, scan: Any) -> None:
        """An empty tree gives an empty list, never ``None`` or an exception."""
        assert scan() == []

    @pytest.mark.parametrize(
        ("scan", "prefix", "content"),
        [
            pytest.param(rac._grep_version_files, "m", '__version__ = "{i}"\n', id="version-files"),
            pytest.param(rac._grep_code_signals, "s", "# FIXME item {i}\n", id="code-signals"),
        ],
    )
    @mock.patch.object(rac, "_MAX_SCAN_FILES", 2)
    def test_signals_file_count_truncation(
        self, repo_dir: Path, capsys: pytest.CaptureFixture[str], scan: Any, prefix: str, content: str
    ) -> None:
        """Hitting the file-count cap prints SCAN_TRUNCATED_SIGNAL and still returns a bounded list.

        The cap is lowered via monkeypatch so the test only needs a handful of fixture files, not thousands, to exercise
        the truncation path.
        """
        _write_numbered_files(repo_dir, prefix, content, 4)
        results = scan()
        assert len(results) <= 2
        assert rac.SCAN_TRUNCATED_SIGNAL in capsys.readouterr().err

    @pytest.mark.parametrize(
        ("scan", "content"),
        [
            pytest.param(
                rac._grep_version_files, '__version__ = "0.0.0"  # padding beyond the size cap\n', id="version-files"
            ),
            pytest.param(rac._grep_code_signals, "# FIXME padding beyond the size cap\n", id="code-signals"),
        ],
    )
    @mock.patch.object(rac, "_MAX_SCAN_FILE_SIZE", 10)
    def test_reports_oversized_file_as_partial(
        self, repo_dir: Path, capsys: pytest.CaptureFixture[str], scan: Any, content: str
    ) -> None:
        """An oversized source file is omitted and leaves a partial-scan diagnostic."""
        (repo_dir / "huge.py").write_text(content)
        assert scan() == []
        assert "scan-partial: 'huge.py' exceeds 10 bytes" in capsys.readouterr().out


class TestIntroducedDependencies:
    """Which dependencies the release range touched."""

    @pytest.mark.parametrize(
        ("diff", "expected"),
        [
            pytest.param(
                '+++ b/pyproject.toml\n+    "Foo_Bar>=1",\n+    "baz[x]==2",', {"foo-bar", "baz"}, id="pyproject-added"
            ),
            pytest.param('+++ b/pyproject.toml\n-    "gone>=1",', set(), id="pyproject-removed-ignored"),
            pytest.param("+++ b/requirements.txt\n+requests>=2\n+rich", {"requests", "rich"}, id="requirements-plain"),
            pytest.param(
                '+++ b/uv.lock\n name = "pkg"\n-version = "1"\n+version = "2"', {"pkg"}, id="lock-version-bump"
            ),
            pytest.param('+++ b/uv.lock\n+name = "newdep"\n+version = "1"', {"newdep"}, id="lock-new-package"),
            pytest.param(
                '+++ b/uv.lock\n name = "pkg"\n version = "1"\n+    { name = "x" },',
                set(),
                id="lock-dependency-edit-not-bump",
            ),
            pytest.param("", set(), id="empty-diff"),
        ],
    )
    def test_reports_added_or_bumped_dependencies(self, diff: str, expected: set[str]) -> None:
        """Added or bumped dependencies are reported; removals and unrelated lock edits are not.

        The release audit treats a vulnerable package in this set as a red flag and any other as a warning, so a missed
        addition would silently downgrade a regression and a false hit would block a clean release.
        """
        assert rac._dependency_changes(diff) == (expected, False)


_REAL_RUN = subprocess.run
_REAL_BOUNDED = rac.run_bounded
_VULN_JSON = '{"dependencies": [{"name": "requests", "version": "2.19.0", "vulns": [{"id": "PYSEC-2018-28"}]}]}'
_LOCKED_REQUESTS = '[[packages]]\nname = "requests"\nversion = "2.19.0"\n'
_SHIPPED_PYPROJECT = '[project]\nname = "demo"\nversion = "1"\ndependencies = ["requests==2.19.0"]\n'
_EXTRAS_PYPROJECT = _SHIPPED_PYPROJECT + '[project.optional-dependencies]\nextra1 = ["pyyaml==5.3"]\ndev = ["pytest"]\n'
_DYNAMIC_PYPROJECT = '[project]\nname = "demo"\nversion = "1"\ndynamic = ["dependencies"]\n'


@pytest.fixture
def local_git(monkeypatch: pytest.MonkeyPatch, repo_dir: Path) -> Callable[..., bytes]:
    """Run Git against an isolated throwaway checkout without user configuration."""
    git = rac._resolve("git")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    def run(*args: str, expected: int = 0) -> bytes:
        """Capture raw output so diff line endings reach the scanner."""
        result = _REAL_RUN([git, *args], cwd=repo_dir, capture_output=True, timeout=60, check=False)
        assert result.returncode == expected, result.stderr
        return result.stdout

    run("init", "--quiet", "--template=")
    return run


def _real_dependency_diff(repo_dir: Path, local_git: Callable[..., bytes], name: str, before: str, after: str) -> str:
    """Diff the snapshots with the same two context lines as the release audit."""
    for folder, contents in (("before", before), ("after", after)):
        snapshot = repo_dir / folder
        snapshot.mkdir()
        if contents:
            (snapshot / name).write_bytes(contents.encode())
    return local_git("diff", "-U2", "--no-index", "--no-ext-diff", "before", "after", expected=1).decode("utf-8")


@pytest.mark.integration
@pytest.mark.skipif(rac.find_on_path("git") is None, reason="Git is required for a real manifest diff")
class TestDependencyDiffAttribution:
    """Classify release CVEs using actual Git hunks and the production summary parser."""

    @pytest.mark.parametrize(
        ("name", "template", "classification"),
        [
            pytest.param("requirements.txt", " " * 16_384 + "requests=={}\r\n", "new", id="leading-padding-crlf"),
            pytest.param("requirements.txt", "requests=={}  # " + "x" * 16_384 + "\n", "new", id="pip-comment"),
            pytest.param("pyproject.toml", '\n    "requests=={}", # ' + "x" * 16_384 + "\n", "new", id="toml-comment"),
            pytest.param(
                "uv.lock",
                '[[package]]\nname = "requests"\nversion = "{}" # ' + "x" * 16_384 + "\n",
                "new",
                id="lock-comment",
            ),
            pytest.param(
                "requirements.txt",
                "requests @ https://example.invalid/pkg#{}" + "x" * 16_384 + "\n",
                "unclassified",
                id="url-fragment-keeps-oversized-line",
            ),
            pytest.param(
                "pyproject.toml", '    "requests=={}' + "1" * 16_384 + '",\n', "unclassified", id="oversized-toml"
            ),
            pytest.param(
                "uv.lock",
                '[[package]]\nname = "requests"\nversion = "{}' + "1" * 16_384 + '"\n',
                "unclassified",
                id="oversized-lock-version",
            ),
            pytest.param(
                "pyproject.toml",
                'description = """\n{}' + '\\"' * 40_000 + ' # prose\n"""\n',
                "unclassified",
                id="oversized-escaped-quotes",
                marks=pytest.mark.timeout(10),
            ),
        ],
    )
    def test_dependency_line_budget_preserves_attribution(
        self,
        local_git: Callable[..., bytes],
        audit: SimpleNamespace,
        repo_dir: Path,
        capsys: pytest.CaptureFixture[str],
        name: str,
        template: str,
        classification: str,
    ) -> None:
        """Without a published project file to compare, trim ignorable content and disclose lines over the limit."""
        diff = _real_dependency_diff(repo_dir, local_git, name, template.format("1"), template.format("2"))
        (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT, encoding="utf-8")
        audit.run.side_effect = _cve_dispatch([], diff=diff, baseline={})

        rac._check_code_signals("git", "v1.0.0..HEAD")

        out = capsys.readouterr().out
        assert f"{classification}: 1 [requests]" in out
        assert ("scan-partial:" in out) == (classification == "unclassified")
        assert "resolver options changed" not in out

    def test_changed_lines_of_a_skipped_file_name_nothing(self) -> None:
        """A file whose declarations are compared directly adds no name, while the lock beside it still does."""
        diff = '+++ b/pyproject.toml\n@@ -1 +1 @@\n+    "foo>=1", # keep\n'
        diff += 'diff --git a/uv.lock b/uv.lock\n+++ b/uv.lock\n@@ -1 +1,2 @@\n+name = "bar"\n+version = "2"\n'
        assert rac._dependency_changes(diff, skip="pyproject.toml") == ({"bar"}, False)

    def test_oversized_hunk_content_cannot_look_like_a_file_header(
        self, local_git: Callable[..., bytes], repo_dir: Path
    ) -> None:
        """Report an oversized added line even when Git prints it with three leading plus signs."""
        before = 'description = """\nunchanged\n"""\n'
        after = before.replace("unchanged\n", "unchanged\n++ " + "x" * 16_384 + "\n")
        diff = _real_dependency_diff(repo_dir, local_git, "pyproject.toml", before, after)
        diagnostics: list[str] = []

        assert rac._dependency_changes(diff, diagnostics=diagnostics) == (set(), False)
        assert diagnostics == ["changed dependency line exceeds 16,384 characters"]

    @pytest.mark.parametrize(
        ("before", "after", "expected"),
        [
            pytest.param("--find-links 'a  b'\n", "--find-links 'a b'\n", (set(), True), id="changed-find-links"),
            pytest.param("", "--no-index\n", (set(), True), id="added-index-option"),
            pytest.param("-r base.txt\n", "", (set(), True), id="deleted-requirements-include"),
            pytest.param("--hash=sha256:abc\n", "--hash=sha256:def\n", (set(), False), id="hash-option"),
            pytest.param(
                "--index=https://a.invalid/\n", "--index=https://b.invalid/\n", (set(), True), id="abbreviated"
            ),
            pytest.param(
                "--pypi-url=https://a.invalid/\n", "--pypi-url=https://b.invalid/\n", (set(), True), id="alias"
            ),
            pytest.param(
                "requests==1 \\\r\n    --hash=sha256:abc\r\n",
                "requests==2 \\\r\n    --hash=sha256:def\r\n",
                ({"requests"}, False),
                id="hash-pinned-bump-crlf",
            ),
            pytest.param(
                "requests==1 \\\n    --config-settings \\\n    --global-option=old\n",
                "requests==2 \\\n    --config-settings \\\n    --global-option=new\n",
                ({"requests"}, False),
                id="requirement-option-continuation",
            ),
            pytest.param(
                "requests @ https://example.invalid/pkg\\\nfirst\\\nsecond\\\n--no-index\\\n.whl\n",
                "requests @ https://example.invalid/pkg\\\nfirst\\\nsecond\\\n--require-hashes\\\n.whl\n",
                (set(), False),
                id="continued-url-outside-hunk-context",
            ),
            pytest.param(
                "requests @ https://example.invalid/pkg\\ # note\n--no-index\n",
                "requests @ https://example.invalid/pkg\\ # note\n--require-hashes\n",
                (set(), True),
                id="comment-after-backslash-does-not-continue",
            ),
            pytest.param(
                "requests==1 \\\n    --hash=sha256:abc\n",
                "requests==2\n--no-index\n",
                ({"requests"}, True),
                id="global-option-after-removed-continuation",
            ),
        ],
    )
    def test_only_global_resolver_options_open_an_attribution_gap(
        self, local_git: Callable[..., bytes], repo_dir: Path, before: str, after: str, expected: tuple[set[str], bool]
    ) -> None:
        """Keep requirement continuations local to the respective sides of the diff."""
        diff = _real_dependency_diff(repo_dir, local_git, "requirements.txt", before, after)
        assert rac._dependency_changes(diff) == expected


@pytest.mark.integration
@pytest.mark.skipif(rac.find_on_path("git") is None, reason="Git is required for nested checkout markers")
@pytest.mark.parametrize(
    ("scan", "content"),
    [
        pytest.param(rac._grep_version_files, '__version__ = "1"\r\n', id="version"),
        pytest.param(rac._grep_code_signals, "# FIXME before release\r\n", id="code-signals"),
    ],
)
@mock.patch.object(rac, "_MAX_SCAN_FILES", 1)
def test_source_scan_excludes_other_git_checkouts(
    local_git: Callable[..., bytes],
    repo_dir: Path,
    capsys: pytest.CaptureFixture[str],
    scan: Callable[[], list[str]],
    content: str,
) -> None:
    """Skip foreign checkouts and root worktree containers before applying the candidate cap."""
    admin = repo_dir / ".git" / "nested-admin"
    linked = repo_dir / ".claude" / "worktrees" / "agent-a"
    nested = repo_dir / "copies" / "nested"
    root_container = repo_dir / ".WORKTREES"
    for folder in (linked, nested, root_container):
        folder.mkdir(parents=True)
        (folder / "foreign.py").write_bytes(content.encode())
    local_git("-C", str(linked), "init", "--quiet", "--template=", f"--separate-git-dir={admin}")
    local_git("-C", str(nested), "init", "--quiet", "--template=")
    (repo_dir / "own.py").write_bytes(content.encode())

    assert [line.split(":", 1)[0] for line in scan()] == ["own.py"]
    assert "scan-partial:" not in capsys.readouterr().out


def _cve_dispatch(
    calls: list[list[str]],
    *,
    uv_rc: int = 0,
    audit_rc: int = 1,
    audit_out: str = _VULN_JSON,
    timeout_on: str = "",
    requirements: list[str] | None = None,
    lock_text: str = _LOCKED_REQUESTS,
    diff: str = "",
    baseline: dict[str, str] | None = None,
    tags: str = "v1.0.0\n",
) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """Build a ``run_bounded`` stub for the CVE scan that records every command in ``calls``.

    ``baseline`` maps the dependency files the published baseline holds; by default it matches the shipped project file.
    ``tags`` lists the tags on the range start.

    ``pip-audit`` exits 1 by default, as the real tool does whenever it finds a vulnerability. A successful ``uv`` run
    writes the ``-o`` file it is asked for, and the contents of a ``-r`` requirements file are appended to
    ``requirements`` at call time (the scan deletes its temp directory afterwards). The tool named by ``timeout_on``
    raises ``TimeoutExpired``. The summary parser runs for real so the printed scan line is the production one.
    """

    def _fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Answer uv, pip-audit and git with canned output; run everything else for real."""
        calls.append(list(cmd))
        name = _tool_name(cmd[0])
        if name == timeout_on:
            raise subprocess.TimeoutExpired(cmd, 1)
        if name == "uv" and uv_rc == 0:
            Path(cmd[cmd.index("-o") + 1]).write_text(lock_text, encoding="utf-8")
        if name == "pip-audit" and requirements is not None and "-r" in cmd:
            requirements.append(Path(cmd[cmd.index("-r") + 1]).read_text(encoding="utf-8"))
        held = {"pyproject.toml": _SHIPPED_PYPROJECT} if baseline is None else baseline
        git_out = diff
        if cmd[1:2] == ["ls-tree"]:
            git_out = "\n".join(held)
        elif cmd[1:2] == ["tag"]:
            git_out = tags
        elif cmd[1:2] == ["show"]:
            git_out = held[cmd[2].split(":./", 1)[1]]
        canned = {
            "uv": (uv_rc, ""),
            "pip-audit": (audit_rc, audit_out),
            "git": (0, git_out),
        }.get(name)
        if not canned:
            return _REAL_BOUNDED(cmd, **kwargs)
        code, output = canned
        return subprocess.CompletedProcess(cmd, code, stdout=output.encode(), stderr=f"{name} failed".encode())

    return _fake_run


class TestDependencyCveScan:
    """_check_code_signals: the CVE scan covers the dependency set the release ships, never the host environment."""

    @mock.patch("_path_executable._WINDOWS", new=True)
    @mock.patch("_path_executable.Path", new=PureWindowsPath)
    @mock.patch("_path_executable.shutil.which", autospec=True, return_value="C:/Program Files/Git/bin/git.EXE")
    def test_windows_tools_preserve_locked_attribution(
        self, which: mock.Mock, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A drive-qualified Git and mixed-case executable suffixes still deliver the locked dependency diff."""
        (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT, encoding="utf-8")
        (repo_dir / "uv.lock").touch()
        audit.which.side_effect = {"pip-audit": r"C:\Tools\pip-audit.exe", "uv": r"C:\Tools\UV.Exe"}.get
        calls: list[list[str]] = []
        audit.run.side_effect = _cve_dispatch(calls, diff='+++ b/uv.lock\n+name = "requests"\n+version = "2.19.0"\n')

        rac._check_code_signals("git", "v1.0.0..HEAD")

        assert "new: 1 [requests]" in capsys.readouterr().out
        assert [which.return_value, "diff", "-U2"] in [cmd[:3] for cmd in calls]

    @pytest.mark.integration
    @pytest.mark.skipif(rac.find_on_path("git") is None, reason="Git is required for a real manifest diff")
    @pytest.mark.parametrize(
        "driver_config",
        [
            pytest.param("diff.external", id="external-diff"),
            pytest.param("diff.audit.textconv", id="textconv"),
        ],
    )
    @mock.patch.object(
        rac,
        "_run_pip_audit",
        autospec=True,
        return_value=(
            subprocess.CompletedProcess(["pip-audit"], 1, stdout=_VULN_JSON, stderr=""),
            "test requirements",
            None,
        ),
    )
    @mock.patch.object(rac, "run_bounded", wraps=rac.run_bounded)
    def test_attributes_changes_without_running_diff_drivers(
        self,
        mock_run_bounded: mock.MagicMock,
        mock_run_pip_audit: mock.MagicMock,
        repo_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        driver_config: str,
    ) -> None:
        """The audit attributes changed requirements without running configured diff programs."""
        git = rac._resolve("git")
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv("GIT_NO_LAZY_FETCH", "0")
        monkeypatch.delenv("GIT_EXTERNAL_DIFF", raising=False)

        def git_fixture(*args: str) -> None:
            """Prepare Git state inside the temporary repository."""
            _REAL_RUN([git, *args], cwd=repo_dir, check=True, capture_output=True, timeout=60)

        git_fixture("init", "--quiet", "--template=")
        git_fixture("config", "core.attributesFile", os.devnull)
        (repo_dir / ".gitattributes").write_text("requirements.txt diff=audit\n", encoding="utf-8")
        requirements = repo_dir / "requirements.txt"
        for version in ("2.18.0", "2.19.0"):
            requirements.write_text(f"requests=={version}\n", encoding="utf-8")
            git_fixture("add", ".gitattributes", requirements.name)
            git_fixture("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-qm", version)

        marker = repo_dir / "diff-driver-ran"
        driver = repo_dir / "diff driver.py"
        driver.write_text(f"from pathlib import Path\nPath({marker.as_posix()!r}).touch()\n", encoding="utf-8")
        git_fixture("config", driver_config, f'"{Path(sys.executable).as_posix()}" "{driver.as_posix()}"')

        monkeypatch.setattr(rac, "find_on_path", _which_without(""))
        rac._check_code_signals(git, "HEAD^..HEAD")

        assert not marker.exists(), f"Git ran {driver_config} during dependency attribution"
        assert "new: 1 [requests]" in capsys.readouterr().out
        diff_call = next(call for call in mock_run_bounded.call_args_list if call.args[0][:2] == [git, "diff"])
        assert diff_call.kwargs["env"]["GIT_NO_LAZY_FETCH"] == "1"

    def test_scans_locked_export_and_keeps_findings_on_exit_one(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A vulnerable locked dependency is reported although pip-audit exits 1 for it.

        pip-audit signals "vulnerabilities found" with exit 1 and still prints complete JSON, so treating a non-zero
        exit as a parse failure discards exactly the findings a release audit exists to surface.
        """
        (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT)
        (repo_dir / "uv.lock").write_text("")
        calls: list[list[str]] = []
        audit.run.side_effect = _cve_dispatch(calls)
        rac._check_code_signals("git", "v1.0.0..HEAD")
        out = capsys.readouterr().out
        audit_cmd = next(c for c in calls if _tool_name(c[0]) == "pip-audit")
        assert ("--locked" in audit_cmd, "-r" in audit_cmd, "1 vulns" in out, "JSON parsing failed" in out) == (
            True,
            False,
            True,
            False,
        )

    @pytest.mark.parametrize(
        ("diff", "payload", "split"),
        [
            pytest.param(
                "+++ b/requirements.txt\r\n+requests==2.19.0" + " " * 16_384 + "\r\n+other==1\r\n",
                _VULN_JSON,
                "new: 1 [requests] | pre-existing: 0 []",
                id="padded-requirement-before-another-line",
            ),
            pytest.param(
                '+++ b/uv.lock\n+name = "vendor,requests"\n+version = "1"\n',
                '{"dependencies": [{"name": "vendor,requests", "vulns": [{}]}, {"name": "requests", "vulns": [{}, {}]}]}',
                "new: 1 [vendor,requests] | pre-existing: 2 [requests]",
                id="comma-in-lock-name",
            ),
            pytest.param(
                "--- a/deps/base.txt\n+++ b/requirements/runtime.txt\n@@ -1 +1 @@\n-requests==2.18.0\n+requests==2.19.0\n",
                _VULN_JSON,
                "new: 1 [requests] | pre-existing: 0 []",
                id="renamed-requirements-manifest",
            ),
        ],
    )
    def test_dependency_changes_preserve_package_attribution(
        self,
        audit: SimpleNamespace,
        repo_dir: Path,
        capsys: pytest.CaptureFixture[str],
        diff: str,
        payload: str,
        split: str,
    ) -> None:
        """Transport line-derived package names to the parser without changing their identities."""
        (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT, encoding="utf-8")
        audit.run.side_effect = _cve_dispatch([], diff=diff, audit_out=payload)
        rac._check_code_signals("git", "v1.0.0..HEAD")
        assert split in capsys.readouterr().out

    @pytest.mark.parametrize(
        "options_diff",
        [
            pytest.param(
                '+++ b/requirements.txt\r\n@@ -1,2 +1,2 @@\r\n---find-links "a  b"\r\n+--find-links "a b"\r\n',
                id="quoted-path-whitespace",
            ),
            pytest.param(
                "--- a/requirements.txt\n+++ /dev/null\n@@ -1 +0,0 @@\n--r base.txt\n",
                id="deleted-requirements-include",
            ),
            pytest.param("+++ b/requirements.txt\n@@ -0,0 +1 @@\n+--no-index\n", id="added-index-option"),
        ],
    )
    def test_resolver_option_change_preserves_known_and_unclassified_vulnerabilities(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str], options_diff: str
    ) -> None:
        """A changed or deleted resolver option leaves unmatched CVEs unclassified."""
        (repo_dir / "pyproject.toml").write_text(_EXTRAS_PYPROJECT, encoding="utf-8")
        diff = (
            options_diff + "diff --git a/requirements/runtime.txt b/requirements/runtime.txt\n"
            "+++ b/requirements/runtime.txt\n@@ -1 +1 @@\n-requests==2.18.0\n+requests==2.19.0\n"
        )
        payload = '{"dependencies": [{"name": "requests", "vulns": [{}]}, {"name": "pyyaml", "vulns": [{}]}]}'
        audit.run.side_effect = _cve_dispatch([], diff=diff, audit_out=payload)

        rac._check_code_signals("git", "v1.0.0..HEAD")

        out = capsys.readouterr().out
        assert "scan-partial: resolver options changed in requirements files" in out
        assert "new: 1 [requests] | pre-existing: 0 [] | unclassified: 1 [pyyaml]" in out
        assert "check-incomplete:" not in out

    def test_rejects_empty_audit_payload_for_nonempty_lock(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A successful process with no package records does not establish a clean nonempty lock."""
        (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT, encoding="utf-8")
        (repo_dir / "uv.lock").touch()
        audit.run.side_effect = _cve_dispatch([], audit_rc=0, audit_out='{"dependencies": []}')
        rac._check_code_signals("git", "v1.0.0..HEAD")

        out = capsys.readouterr().out
        assert "JSON parsing failed" in out
        assert "0 deps, 0 vulns" not in out

    @pytest.mark.parametrize(
        ("package", "version"),
        [
            pytest.param("Other_Pkg", "1", id="missing-package"),
            pytest.param("requests", "2.18.0", id="missing-version"),
        ],
    )
    def test_partial_locked_payload_flags_gap_and_retains_known_vulnerabilities(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str], package: str, version: str
    ) -> None:
        """A returned vulnerability remains visible alongside the gap for a missing lock entry."""
        (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT, encoding="utf-8")
        (repo_dir / "uv.lock").touch()
        lock = _LOCKED_REQUESTS + f'[[packages]]\nname = "{package}"\nversion = "{version}"\n'
        diff = '+++ b/uv.lock\n+name = "requests"\n+version = "2.19.0"\n'
        audit.run.side_effect = _cve_dispatch([], lock_text=lock, diff=diff)
        rac._check_code_signals("git", "v1.0.0..HEAD")

        out = capsys.readouterr().out
        name = package.lower().replace("_", "-")
        assert f"scan-partial: pip-audit returned no record for {name}=={version}" in out
        assert "new: 1 [requests]" in out

    def test_reports_clean_for_a_lock_without_runtime_packages(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A project with no runtime dependencies reads clean, and pip-audit never sees the package-less lock.

        pip-audit errors on a lockfile with no packages ("missing packages in lockfile"), which would turn a project
        that ships nothing into a failed scan on every release.
        """
        (repo_dir / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1"\n')
        (repo_dir / "uv.lock").write_text("")
        calls: list[list[str]] = []
        audit.run.side_effect = _cve_dispatch(calls, lock_text="packages = []\n")
        rac._check_code_signals("git", "v1.0.0..HEAD")
        ran_pip_audit = any(_tool_name(c[0]) == "pip-audit" for c in calls)
        assert (ran_pip_audit, "0 deps, 0 vulns" in capsys.readouterr().out) == (False, True)

    def test_exports_shipped_extras_without_dev_groups(self, audit: SimpleNamespace, repo_dir: Path) -> None:
        """The locked export is current, marker-independent and limited to shipped groups.

        A shipped extra missing from the export would hide its vulnerabilities; a dev or default group in it would turn
        test and docs tooling into release findings; a stale lock would audit a different set than the release ships; a
        requirements-format export would drop packages whose markers do not match the auditing machine.
        """
        (repo_dir / "pyproject.toml").write_text(_EXTRAS_PYPROJECT)
        (repo_dir / "uv.lock").write_text("")
        calls: list[list[str]] = []
        audit.run.side_effect = _cve_dispatch(calls)
        rac._check_code_signals("git", "v1.0.0..HEAD")
        export_cmd = next(c for c in calls if _tool_name(c[0]) == "uv")
        flags = {"--locked", "--no-dev", "--no-default-groups", "--extra=extra1", "pylock.toml"}
        assert (flags <= set(export_cmd), "--frozen" in export_cmd, "--extra=dev" in export_cmd) == (True, False, False)

    def test_audits_declared_requirements_without_lock(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Without ``uv.lock`` the core and non-dev extra requirements are audited, not the installed packages.

        A bare ``pip-audit`` call inspects whichever environment the tool runs in, and its own project mode ignores
        extras, so the declared requirements are handed over as a file.
        """
        (repo_dir / "pyproject.toml").write_text(_EXTRAS_PYPROJECT)
        calls: list[list[str]] = []
        requirements: list[str] = []
        audit.run.side_effect = _cve_dispatch(calls, requirements=requirements)
        rac._check_code_signals("git", "v1.0.0..HEAD")
        out = capsys.readouterr().out
        assert (requirements, "scan-target: pyproject.toml" in out) == (["requests==2.19.0\npyyaml==5.3\n"], True)

    @pytest.mark.parametrize(
        ("pyproject", "uv_rc", "reason"),
        [
            pytest.param("", 0, "no readable [project] table", id="no-project-table"),
            pytest.param(_SHIPPED_PYPROJECT, 1, "uv export of uv.lock failed (uv failed)", id="uv-export-fails"),
        ],
    )
    def test_skips_scan_when_shipped_set_is_unavailable(
        self,
        audit: SimpleNamespace,
        repo_dir: Path,
        capsys: pytest.CaptureFixture[str],
        pyproject: str,
        uv_rc: int,
        reason: str,
    ) -> None:
        """No readable shipped set means an announced skip with its cause, never a scan of the host environment.

        Scanning whatever happens to be installed would report vulnerabilities in packages the release never ships and
        miss the ones it does.
        """
        (repo_dir / "pyproject.toml").write_text(pyproject)
        (repo_dir / "uv.lock").write_text("")
        calls: list[list[str]] = []
        audit.run.side_effect = _cve_dispatch(calls, uv_rc=uv_rc)
        rac._check_code_signals("git", "v1.0.0..HEAD")
        ran_pip_audit = any(_tool_name(c[0]) == "pip-audit" for c in calls)
        assert (ran_pip_audit, f"scan-skipped: {reason}" in capsys.readouterr().out.replace("; ", ";")) == (False, True)

    def test_scans_core_and_reports_unscanned_dynamic_extras(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A scan of static requirements must disclose missing backend-defined extras."""
        project = _SHIPPED_PYPROJECT + 'dynamic = ["optional-dependencies"]\n'
        (repo_dir / "pyproject.toml").write_text(project, encoding="utf-8")
        requirements: list[str] = []
        audit.run.side_effect = _cve_dispatch([], requirements=requirements)

        rac._check_code_signals("git", "v1.0.0..HEAD")

        assert requirements == ["requests==2.19.0\n"]
        assert "scan-partial: dynamic extras (optional-dependencies) not scanned" in capsys.readouterr().out

    def test_skips_unlocked_scan_for_dynamic_dependencies(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Dynamic dependencies cannot be read statically, so nothing is scanned rather than an empty set reading
        clean."""
        (repo_dir / "pyproject.toml").write_text(_DYNAMIC_PYPROJECT)
        calls: list[list[str]] = []
        audit.run.side_effect = _cve_dispatch(calls)
        rac._check_code_signals("git", "v1.0.0..HEAD")
        ran_pip_audit = any(_tool_name(c[0]) == "pip-audit" for c in calls)
        assert (ran_pip_audit, "scan-skipped: pyproject.toml dependencies are dynamic" in capsys.readouterr().out) == (
            False,
            True,
        )

    def test_skips_scan_when_lock_exists_but_uv_is_missing(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A lock that cannot be read is not replaced by an unlocked scan of different versions.

        Resolving the declared requirements would audit the newest allowed versions, so a vulnerable pinned version
        would read clean.
        """
        (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT)
        (repo_dir / "uv.lock").write_text("")
        audit.which.side_effect = lambda cmd: None if cmd == "uv" else f"/fake/{cmd}"
        calls: list[list[str]] = []
        audit.run.side_effect = _cve_dispatch(calls)
        rac._check_code_signals("git", "v1.0.0..HEAD")
        ran_pip_audit = any(_tool_name(c[0]) == "pip-audit" for c in calls)
        assert (ran_pip_audit, "scan-skipped: uv.lock present but uv not installed" in capsys.readouterr().out) == (
            False,
            True,
        )

    def test_skips_scan_when_pip_audit_times_out(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A timed-out scan step is announced as a skip instead of aborting the whole audit with a traceback.

        The CVE scan is the last data-gathering check, so an uncaught timeout would also drop the closing banner the
        release agent waits for.
        """
        (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT)
        (repo_dir / "uv.lock").write_text("")
        audit.run.side_effect = _cve_dispatch([], timeout_on="pip-audit")
        rac._check_code_signals("git", "v1.0.0..HEAD")
        assert "scan-skipped: pip-audit timed out after 120s" in capsys.readouterr().out

    def test_reports_failed_scan_when_pip_audit_crashes(
        self, audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An exit code above 1 with no JSON is a failed scan carrying pip-audit's own reason, not a clean one."""
        (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT)
        (repo_dir / "uv.lock").write_text("")
        audit.run.side_effect = _cve_dispatch([], audit_rc=2, audit_out="")
        rac._check_code_signals("git", "v1.0.0..HEAD")
        assert "JSON parsing failed (exit 2: pip-audit failed)" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("available", "module", "selected"),
    [
        pytest.param(("path", "local"), False, "path", id="path-first"),
        pytest.param(("scripts",), False, "scripts", id="interpreter-scripts"),
        pytest.param(("user",), False, "user", id="user-scripts"),
        pytest.param(("local",), False, "local", id="uv-default"),
        pytest.param(("configured",), False, "configured", id="configured-uv"),
        pytest.param(("pipx",), False, "pipx", id="configured-pipx"),
        pytest.param((), True, "module", id="isolated-package"),
    ],
)
@mock.patch.object(rac, "sys", SimpleNamespace(flags=SimpleNamespace(isolated=1), executable=sys.executable))
def test_release_finds_installed_auditor(
    repo_dir: Path,
    audit: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    available: tuple[str, ...],
    module: bool,
    selected: str,
) -> None:
    """Run the resolved scanner against release requirements and report failure without offering installation."""
    home = repo_dir.parent / "scanner home"
    launcher = "pip-audit.exe" if os.name == "nt" else "pip-audit"
    candidates = {
        "path": "pip-audit",
        "scripts": str(home / "scripts" / launcher),
        "user": str(home / "user" / launcher),
        "local": str(home / ".local/bin" / launcher),
        "configured": str(home / "configured" / launcher),
        "pipx": str(home / "pipx" / launcher),
    }
    installed = {candidates[key]: candidates[key] for key in available}
    if "path" in available:
        candidates["path"] = installed["pip-audit"] = str(home / "path" / launcher)
    audit.which.side_effect = installed.get
    monkeypatch.setenv("UV_TOOL_BIN_DIR", str(home / "configured"))
    monkeypatch.setenv("PIPX_BIN_DIR", str(home / "pipx"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(sysconfig, "get_path", lambda name, scheme=None: str(home / ("user" if scheme else "scripts")))
    audit.run.side_effect = [
        subprocess.CompletedProcess([], 0, stdout=b'{"requirements":["requests==2.19.0"]}', stderr=b""),
        subprocess.CompletedProcess([], 2, stdout=b"", stderr=b"scanner failed"),
    ]
    with mock.patch("importlib.util.find_spec", autospec=True, return_value=object() if module else None):
        rac._check_dependency_cves("git", "v1..HEAD", float("inf"))

    assert audit.run.call_count == 2
    command = audit.run.call_args.args[0]
    expected = [sys.executable, "-I", "-m", "pip_audit"] if module else [candidates[selected]]
    assert command == [*expected, "-r", mock.ANY, "--format=json"]
    assert Path(command[-2]).name == "requirements.txt"
    output = capsys.readouterr().out
    assert "JSON parsing failed (exit 2: scanner failed)" in output
    assert rac.PIP_AUDIT_MISSING_SIGNAL not in output


_HEAD_SHA = "a" * 40


def _ci_dispatch(
    calls: list[list[str]], head_runs: str, by_event: dict[str, str] | None = None
) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """Answer the commit and branch run listings, recording each command."""

    def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Return the canned response for one command."""
        calls.append(list(cmd))
        out = "main"
        if "--commit" in cmd:
            event = cmd[cmd.index("--event") + 1] if "--event" in cmd else ""
            out = head_runs if by_event is None else by_event.get(event, "[]")
        elif "--branch" in cmd:
            out = "[]"
        elif "--verify" in cmd:
            out = _HEAD_SHA
        return subprocess.CompletedProcess(cmd, 0, stdout=out.encode(), stderr=b"")

    return _fake_run


@pytest.mark.parametrize(
    ("head_runs", "signal"),
    [
        pytest.param("[]", "ci-head: no-runs", id="head-without-run"),
        pytest.param(json.dumps([{"name": "ci"}]), "", id="head-with-run"),
        pytest.param(json.dumps([{"name": "ci", "event": "push"}]), "", id="head-with-push-run"),
        pytest.param(json.dumps([{"name": "nightly", "event": "schedule"}]), "ci-head: no-runs", id="optional-only"),
    ],
)
def test_ci_health_lists_release_head_by_commit(
    audit: SimpleNamespace, capsys: pytest.CaptureFixture[str], head_runs: str, signal: str
) -> None:
    """A failing head run cannot drop out of a short branch listing, and a head without runs is stated."""
    calls: list[list[str]] = []
    audit.run.side_effect = _ci_dispatch(calls, head_runs)

    rac._check_ci_health("git", "gh", "", "v1.0.0..HEAD")

    out = capsys.readouterr().out
    head_call = next(call for call in calls if "--commit" in call)
    assert head_call[head_call.index("--commit") + 1] == _HEAD_SHA
    assert int(head_call[head_call.index("--limit") + 1]) >= 100
    assert [line for line in ("ci-head: no-runs", "scan-partial: release-head run list") if line in out] == (
        [signal] if signal else []
    )


_NIGHTLY = json.dumps([{"name": "nightly", "event": "schedule", "databaseId": n} for n in range(100)])
_PUSHES = json.dumps([{"name": "ci", "event": "push", "databaseId": n} for n in range(100)])
_FAILED_PUSH = json.dumps([{"name": "ci", "event": "push", "conclusion": "failure", "databaseId": 7000}])


def test_required_listing_replaces_unfinished_head_run(
    audit: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    """A required run can finish between the unfiltered and push listings."""
    pending = json.dumps([{"event": "push", "status": "in_progress", "databaseId": 7000}])
    audit.run.side_effect = _ci_dispatch([], "[]", {"": pending, "push": _FAILED_PUSH})

    rac._check_ci_health("git", "gh", "", "v1.0.0..HEAD")

    out = capsys.readouterr().out
    assert out.count('"databaseId":7000') == 1
    assert '"conclusion":"failure"' in out


@pytest.mark.parametrize(
    ("by_event", "shown", "signal"),
    [
        pytest.param(
            {"": _NIGHTLY, "push": _FAILED_PUSH}, '"databaseId":7000', "scan-partial: release-head", id="behind-cap"
        ),
        pytest.param({"push": _PUSHES}, '"databaseId":99', "check-incomplete: release-head", id="required-cut-off"),
    ],
)
def test_ci_health_cannot_lose_a_required_run_behind_the_listing_cap(
    audit: SimpleNamespace,
    capsys: pytest.CaptureFixture[str],
    by_event: dict[str, str],
    shown: str,
    signal: str,
) -> None:
    """Each required event is listed on its own, and a cut-off required listing is not treated as complete."""
    audit.run.side_effect = _ci_dispatch([], "[]", by_event)

    rac._check_ci_health("git", "gh", "", "v1.0.0..HEAD")

    out = capsys.readouterr().out
    assert shown in out
    assert signal in out


_BASE_FILES = {"pyproject.toml": "[project]\n", "poetry.lock": "one\n", "requirements.txt": "six==1\n"}


@pytest.mark.integration
@pytest.mark.skipif(rac.find_on_path("git") is None, reason="Git is required to compare commits")
@pytest.mark.parametrize(
    ("committed", "checkout", "changed"),
    [
        pytest.param({}, {}, False, id="no-change"),
        pytest.param({"pyproject.toml": "[project]\nversion = '2'\n"}, {}, False, id="compared-file"),
        pytest.param({"uv.lock": ""}, {}, False, id="compared-new"),
        pytest.param({"poetry.lock": "two\n"}, {}, True, id="lock-content"),
        pytest.param({"requirements.txt": None}, {}, True, id="removed-file"),
        pytest.param({"requirements.txt": None, "requirements-b.txt": "six==1\n"}, {}, True, id="renamed-file"),
        pytest.param({"setup.cfg": ""}, {}, True, id="empty-new"),
        pytest.param({"requirements/dev.txt": "six==2\n"}, {}, True, id="nested-new"),
        pytest.param({}, {"requirements.txt": "six==2\n"}, True, id="checkout-edit"),
        pytest.param({}, {"poetry.lock": None}, True, id="checkout-removal"),
        pytest.param({}, {"requirements-local.txt": "six==9\n"}, False, id="untracked-file"),
    ],
)
def test_changed_manifest_outside_the_comparison_keeps_cves_in_release_scope(
    local_git: Callable[..., bytes],
    repo_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    committed: dict[str, str | None],
    checkout: dict[str, str | None],
    changed: bool,
) -> None:
    """A dependency file the structured comparison never reads still counts, whatever Git prints for a diff."""
    monkeypatch.chdir(repo_dir)
    identity = ("-c", "user.email=t@example.invalid", "-c", "user.name=t")
    local_git("config", "color.diff", "always")
    local_git("config", "core.autocrlf", "false")

    def write(files: dict[str, str | None]) -> None:
        """Create, replace or delete the named files."""
        for name, content in files.items():
            path = repo_dir / name
            if content is None:
                path.unlink()
            else:
                path.parent.mkdir(exist_ok=True)
                path.write_text(content, encoding="utf-8", newline="\n")

    for files in (_BASE_FILES, committed):
        write(files)
        local_git("add", "--all", "--", ".")
        local_git(*identity, "commit", "--quiet", "--allow-empty", "-m", "step")
    write(checkout)

    assert rac._other_manifests_changed("git", "HEAD^..HEAD", rac.monotonic() + 600) is changed


@pytest.mark.integration
@pytest.mark.skipif(rac.find_on_path("git") is None, reason="Git is required to compare commits")
def test_unreadable_commit_counts_as_changed_manifest(
    local_git: Callable[..., bytes], repo_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A commit Git cannot read never proves that dependency files are unchanged."""
    monkeypatch.chdir(repo_dir)

    assert rac._other_manifests_changed("git", "missing..HEAD", rac.monotonic() + 600) is True


@pytest.mark.integration
@pytest.mark.skipif(rac.find_on_path("git") is None or os.name == "nt", reason="needs Git and POSIX symlinks")
@pytest.mark.parametrize(
    "target",
    [pytest.param("shared.txt", id="linked-file"), pytest.param("gone.txt", id="dangling-link")],
)
def test_unchanged_linked_manifest_is_not_reported_changed(
    local_git: Callable[..., bytes], repo_dir: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    """A tracked link is compared as Git stores it, never through the file it points to."""
    monkeypatch.chdir(repo_dir)
    identity = ("-c", "user.email=t@example.invalid", "-c", "user.name=t")
    (repo_dir / "shared.txt").write_text("six==1\n", encoding="utf-8")
    (repo_dir / "requirements.txt").symlink_to(target)
    local_git("add", "--all", "--", ".")
    for _ in range(2):
        local_git(*identity, "commit", "--quiet", "--allow-empty", "-m", "step")

    assert rac._other_manifests_changed("git", "HEAD^..HEAD", rac.monotonic() + 600) is False


@pytest.mark.parametrize(
    ("overrides", "attribution"),
    [
        pytest.param({"failing": "--quiet"}, "unclassified: 1 [requests]", id="checkout-comparison-fails"),
        pytest.param({"baseline": {}}, "unclassified: 1 [requests]", id="baseline-without-project"),
        pytest.param({"failing": "show"}, "unclassified: 1 [requests]", id="baseline-read-fails"),
    ],
)
def test_unproven_baseline_never_blocks_the_audit(
    audit: SimpleNamespace,
    repo_dir: Path,
    capsys: pytest.CaptureFixture[str],
    overrides: dict[str, Any],
    attribution: str,
) -> None:
    """A dependency change or an unreadable baseline leaves CVEs unclassified without marking the audit incomplete."""
    (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT, encoding="utf-8")
    failing = overrides.pop("failing", "")
    stub = _cve_dispatch([], **overrides)

    def _run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Fail the chosen git read and otherwise answer as the scan stub does."""
        if failing and failing in cmd[1:3]:
            return subprocess.CompletedProcess(cmd, 128, stdout=b"", stderr=b"missing object")
        return stub(cmd, **kwargs)

    audit.run.side_effect = _run

    rac._check_code_signals("git", "v1.0.0..HEAD")

    out = capsys.readouterr().out
    assert attribution in out
    assert "check-incomplete:" not in out


@pytest.mark.parametrize(
    ("event", "gate"),
    [
        pytest.param("push", "required", id="push"),
        pytest.param("pull_request", "required", id="pull-request"),
        pytest.param("pull_request_target", "required", id="pull-request-target"),
        pytest.param("merge_group", "required", id="merge-queue"),
        pytest.param("", "required", id="unreadable-event"),
        pytest.param("schedule", "optional", id="scheduled"),
        pytest.param("workflow_dispatch", "optional", id="manual"),
    ],
)
def test_ci_health_marks_which_head_runs_are_required(
    audit: SimpleNamespace, capsys: pytest.CaptureFixture[str], event: str, gate: str
) -> None:
    """Only push and pull-request failures on the release head are gates the user cannot waive."""
    audit.run.side_effect = _ci_dispatch([], json.dumps([{"name": "ci", "event": event}]))

    rac._check_ci_health("git", "gh", "", "v1.0.0..HEAD")

    assert f'"gate":"{gate}"' in capsys.readouterr().out


@pytest.mark.parametrize(
    ("tags", "attribution"),
    [
        pytest.param("v1.0.0\n", "new: 0 [] | pre-existing: 1 [requests]", id="release-tag"),
        pytest.param("", "unclassified: 1 [requests]", id="untagged-start"),
        pytest.param("v1.0.0rc1\nnightly\n", "unclassified: 1 [requests]", id="no-stable-tag"),
    ],
)
def test_cve_is_pre_existing_only_after_a_published_release(
    audit: SimpleNamespace, repo_dir: Path, capsys: pytest.CaptureFixture[str], tags: str, attribution: str
) -> None:
    """A range starting at an unreleased commit, as in a first release, defers no vulnerability."""
    (repo_dir / "pyproject.toml").write_text(_SHIPPED_PYPROJECT, encoding="utf-8")
    audit.run.side_effect = _cve_dispatch([], tags=tags)

    rac._check_code_signals("git", "v1.0.0..HEAD")

    assert attribution in capsys.readouterr().out


@pytest.mark.integration
@pytest.mark.skipif(rac.find_on_path("git") is None, reason="Git is required to read baseline files")
@pytest.mark.parametrize(
    ("tag_args", "published"),
    [
        pytest.param(("v1.0.0",), True, id="lightweight-tag"),
        pytest.param(("-a", "-m", "release", "1.2"), True, id="annotated-tag"),
        pytest.param(("v1.0.0rc1",), False, id="pre-release-tag"),
        pytest.param((), False, id="untagged"),
    ],
)
def test_baseline_manifests_come_from_published_commit(
    local_git: Callable[..., bytes],
    repo_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tag_args: tuple[str, ...],
    published: bool,
) -> None:
    """Proof of what predates the release is read at a released range start, not from the checkout."""
    monkeypatch.chdir(repo_dir)
    (repo_dir / "pyproject.toml").write_text("published\n", encoding="utf-8", newline="\n")
    local_git("add", "pyproject.toml")
    identity = ("-c", "user.email=t@example.invalid", "-c", "user.name=t")
    local_git(*identity, "commit", "--quiet", "-m", "published")
    if tag_args:
        local_git(*identity, "tag", *tag_args)
    base = local_git("rev-parse", "HEAD").decode().strip()
    (repo_dir / "pyproject.toml").write_text("changed\n", encoding="utf-8", newline="\n")

    manifests = rac._baseline_manifests("git", f"{base}..HEAD", rac.monotonic() + 600)

    assert manifests == ({"lock": None, "pyproject": "published"} if published else None)
