"""Push-target tests for ``bin/derive_fork_remote.py``: a remote is trusted for where it pushes, not for its name.

The fork remote is named after the pull request's head owner, so a remote that already has that name may point anywhere.
These tests run real Git against a scratch repository, because only Git knows how ``pushurl``, several push URLs and
``insteadOf`` rules combine into the addresses a push uses. Nothing here contacts a remote.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import derive_fork_remote as dfr
import pytest
from _process import git_stdout, requires_git

pytestmark = [requires_git, pytest.mark.integration]

_UPSTREAM = "https://github.com/upstream/repo.git"
_FORK = "https://github.com/contrib/repo.git"
_ARGS = ["--fork-remote", "contrib", "--head-ref", "feature", "--base-ref", "main"]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Enter a repository with one commit, an ``origin`` that holds it, and no user or system Git settings."""
    settings = tmp_path / "gitconfig"
    settings.touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(settings))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "checkout"
    root.mkdir()
    git_stdout(root, "init", "-q")
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    git_stdout(root, *identity, "commit", "-q", "--allow-empty", "-m", "start")
    git_stdout(root, "remote", "add", "origin", _UPSTREAM)
    git_stdout(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.chdir(root)
    return root


def _configure(repo: Path, settings: list[tuple[str, str]]) -> None:
    """Add configuration values in order, keeping earlier values of the same key."""
    for key, value in settings:
        git_stdout(repo, "config", "--add", key, value)


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param([("remote.contrib.url", _FORK)], id="https"),
        pytest.param([("remote.contrib.url", "git@github.com:contrib/repo.git")], id="ssh-short-form"),
        pytest.param([("remote.contrib.url", "ssh://git@github.com/contrib/repo")], id="ssh-url"),
        pytest.param([("remote.contrib.url", "ssh://git@ssh.github.com:443/contrib/repo.git")], id="ssh-over-https"),
        pytest.param([("remote.contrib.url", "https://github.com/Contrib/Repo")], id="other-letter-case"),
        pytest.param(
            [("remote.contrib.url", _UPSTREAM), ("remote.contrib.pushurl", _FORK)], id="push-url-is-what-counts"
        ),
        pytest.param(
            [("remote.contrib.url", _FORK), ("url.git@github.com:.pushInsteadOf", "https://github.com/")],
            id="rewritten-to-ssh",
        ),
        pytest.param([("url.git@github.com:.insteadOf", "https://github.com/")], id="missing-remote-is-added"),
    ],
)
def test_remote_that_pushes_to_the_fork_is_accepted(
    repo: Path, settings: list[tuple[str, str]], capsys: pytest.CaptureFixture[str]
) -> None:
    """Every spelling of the fork's address passes, and the push scope is printed as before."""
    _configure(repo, settings)
    assert dfr.main(_ARGS) == 0
    assert "commits ready to push to contrib/feature" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("settings", "found"),
    [
        pytest.param([("remote.contrib.url", "git@github.com:bigorg/repo.git")], "github.com/bigorg/repo", id="url"),
        pytest.param(
            [("remote.contrib.url", _FORK), ("remote.contrib.pushurl", "https://github.com/bigorg/repo")],
            "github.com/bigorg/repo",
            id="push-url",
        ),
        pytest.param(
            [
                ("remote.contrib.url", _FORK),
                ("remote.contrib.pushurl", _FORK),
                ("remote.contrib.pushurl", "https://github.com/bigorg/repo"),
            ],
            "github.com/bigorg/repo",
            id="second-push-url",
        ),
        pytest.param(
            [("remote.contrib.url", _FORK), ("remote.contrib.url", "https://gitlab.com/contrib/repo.git")],
            "gitlab.com/contrib/repo",
            id="second-url-on-another-host",
        ),
        pytest.param(
            [
                ("remote.contrib.url", _FORK),
                ("url.https://github.com/bigorg/.insteadOf", "https://github.com/contrib/"),
            ],
            "github.com/bigorg/repo",
            id="rewritten-url",
        ),
        pytest.param(
            [("url.https://github.com/bigorg/.pushInsteadOf", "https://github.com/contrib/")],
            "github.com/bigorg/repo",
            id="added-remote-is-rewritten",
        ),
        pytest.param([("remote.contrib.url", "../elsewhere")], "an address that names no repository", id="unreadable"),
    ],
)
def test_remote_that_pushes_elsewhere_is_refused(
    repo: Path, settings: list[tuple[str, str]], found: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run stops before any scope is shown, and the message names the found and the expected repository."""
    _configure(repo, settings)
    assert dfr.main(_ARGS) == 1
    printed = capsys.readouterr().out
    assert "commits ready to push" not in printed
    assert f"pushes to {found}" in printed
    assert "github.com/contrib/repo" in printed


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("https://user:s3cret@github.com/bigorg/repo.git", id="password"),
        pytest.param("https://s3cret@github.com/bigorg/repo.git", id="token"),
        pytest.param("https://user:s3/cret@github.com/repo.git", id="password-with-slash"),
        pytest.param("https://user:a/s3cret@x/repo", id="password-read-as-owner"),
    ],
)
def test_refusal_never_prints_credentials(repo: Path, url: str, capsys: pytest.CaptureFixture[str]) -> None:
    """A secret inside the configured address appears neither in the output nor in the error text."""
    _configure(repo, [("remote.contrib.url", url)])
    assert dfr.main(_ARGS) == 1
    printed = capsys.readouterr()
    assert "s3" not in printed.out + printed.err
    assert "cret" not in printed.out + printed.err


class TestOrigin:
    """A pull request from the repository itself is pushed through ``origin``."""

    _ARGS = ("--fork-remote", "origin", "--head-ref", "feature", "--base-ref", "main")

    @pytest.mark.parametrize(
        "settings",
        [
            pytest.param([], id="plain"),
            pytest.param([("remote.origin.pushurl", "git@github.com:upstream/repo.git")], id="ssh-push-url"),
        ],
    )
    def test_own_repository_is_accepted(
        self, repo: Path, settings: list[tuple[str, str]], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``origin`` is compared with its own repository, not with a fork owned by a user called ``origin``."""
        _configure(repo, settings)
        assert dfr.main([*self._ARGS, "--cross-repo", "false"]) == 0
        assert "commits ready to push to origin/feature" in capsys.readouterr().out

    def test_host_alias_of_origin_is_accepted_for_the_fork(self, repo: Path) -> None:
        """A user who reaches GitHub through an SSH host alias has it in ``origin`` and in the fork remote."""
        git_stdout(repo, "remote", "set-url", "origin", "git@github-work:upstream/repo.git")
        _configure(repo, [("remote.contrib.url", "git@github-work:contrib/repo.git")])
        assert dfr.main(_ARGS) == 0

    @pytest.mark.parametrize(
        ("settings", "cross_repo", "found"),
        [
            pytest.param(
                [("remote.origin.pushurl", _FORK)], "false", "github.com/contrib/repo", id="push-url-elsewhere"
            ),
            pytest.param([], "true", "github.com/upstream/repo", id="fork-owner-is-called-origin"),
            pytest.param([], "", "github.com/upstream/repo", id="answer-is-missing"),
        ],
    )
    def test_other_repository_is_refused(
        self,
        repo: Path,
        settings: list[tuple[str, str]],
        cross_repo: str,
        found: str,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """``origin`` is refused when it pushes elsewhere, and unless the PR is known to come from this repository.

        A fork can be owned by a user called ``origin``, so a missing answer counts as a fork, as in the other steps.
        """
        _configure(repo, settings)
        assert dfr.main([*self._ARGS, "--cross-repo", cross_repo]) == 1
        assert f"pushes to {found}" in capsys.readouterr().out


def test_failed_remote_add_is_not_reported_as_added(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """When Git cannot store the new remote, the run stops and never claims that it was added."""
    lock = Path(subprocess.check_output(["git", "rev-parse", "--absolute-git-dir"], text=True).strip(), "config.lock")
    lock.touch()  # Git refuses to change the configuration while this file exists
    assert dfr.main(_ARGS) == 1
    printed = capsys.readouterr().out
    assert "Added remote" not in printed
    assert "remote contrib" in printed
    assert "github.com/contrib/repo" in printed
