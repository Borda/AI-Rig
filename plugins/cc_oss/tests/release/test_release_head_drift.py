"""Guard the moved-HEAD warning that the release audit and prepare modes share through one helper."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import _path_executable
import pytest
import release_head_drift as rhd
from _review_repo_builder import commit, git, init_repo

_SCRIPT = Path(__file__).resolve().parents[2] / "bin" / "release_head_drift.py"
_AUDIT_TAIL = "read from the checkout."
_PREPARE_TAIL = "The changelog, migration, highlights and demo also use checkout content."


def _released_repo(root: Path) -> tuple[Path, str, str]:
    """Build a repository with one base commit and one later commit; return it with both commit ids."""
    repo = init_repo(root / "repo")
    base = commit(repo, {"a.txt": "one\n"})
    head = commit(repo, {"a.txt": "two\n"})
    return repo, base, head


def _warning(repo: Path, range_text: str, scope: str = "audit") -> str:
    """Return the warning the helper builds for ``range_text`` in ``repo``."""
    return rhd.head_drift_warning(range_text, str(repo), rhd.CheckoutScope(scope), rhd.DEFAULT_GIT_TIMEOUT_S)


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run the helper as a process and return its raw byte output."""
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        capture_output=True,
        env={**os.environ, **(env or {})},
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    ("range_text", "expected"),
    [
        pytest.param("abc..def", "def", id="two-dot"),
        pytest.param("abc...def", "def", id="three-dot"),
        pytest.param("def", "def", id="no-separator"),
        pytest.param("abc..", "", id="empty-end"),
        pytest.param("", "", id="empty-range"),
    ],
)
def test_pinned_end_follows_shell_suffix_removal(range_text: str, expected: str) -> None:
    """The end commit is the text after the last ``..``, matching the shell ``${RANGE##*..}`` it replaces."""
    assert rhd.pinned_end(range_text) == expected


def test_same_head_is_silent(tmp_path: Path) -> None:
    """HEAD at the audited commit prints nothing for either scope."""
    repo, base, head = _released_repo(tmp_path)
    assert [_warning(repo, f"{base}..{head}", scope) for scope in ("audit", "prepare")] == ["", ""]


@pytest.mark.parametrize("end", [pytest.param("short", id="abbreviated-hash"), pytest.param("tag", id="tag")])
def test_end_naming_head_commit_is_silent(tmp_path: Path, end: str) -> None:
    """An end text that is HEAD's commit in another spelling reports no drift, never "behind by 0 commits"."""
    repo, base, head = _released_repo(tmp_path)
    git(repo, "tag", "v1.0")
    pinned = head[:8] if end == "short" else "v1.0"
    assert _warning(repo, f"{base}..{pinned}") == ""


def test_head_ahead_counts_unaudited_commits(tmp_path: Path) -> None:
    """New commits after the pinned end are counted and named as not audited."""
    repo, base, head = _released_repo(tmp_path)
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "later")
    live = git(repo, "rev-parse", "HEAD")

    warning = _warning(repo, f"{base}..{head}")

    assert warning == (
        f"⚠ HEAD is not the audited commit: pinned range {base}..{head} ends at {head}; "
        f"HEAD {live} is ahead and has 1 commit(s) not audited. "
        "The CVE manifests and lockfiles, changelog removal schedule and other working-tree inputs are read from the "
        "checkout."
    )


def test_head_behind_names_absent_pinned_commits(tmp_path: Path) -> None:
    """A rewind names the live commit and how many pinned commits HEAD lacks."""
    repo, base, head = _released_repo(tmp_path)
    git(repo, "switch", "--quiet", "--detach", "HEAD^")

    warning = _warning(repo, f"{base}..{head}")

    assert f"HEAD {base} is behind the audited commit; pinned endpoint has 1 commit(s) absent from HEAD." in warning


def test_diverged_head_reports_both_sides(tmp_path: Path) -> None:
    """A HEAD that shares only the base reports its own commits and the pinned commits it lacks."""
    repo, base, head = _released_repo(tmp_path)
    git(repo, "switch", "--quiet", "--detach", "HEAD^")
    commit(repo, {"b.txt": "one\n"})
    live = commit(repo, {"b.txt": "two\n"})

    warning = _warning(repo, f"{base}..{head}")

    assert (
        f"HEAD {live} diverged and has 2 commit(s) not audited; pinned endpoint has 1 commit(s) absent from HEAD."
        in warning
    )


@pytest.mark.parametrize("range_text", [pytest.param("", id="empty"), pytest.param("abc..", id="empty-end")])
def test_missing_range_is_reported_without_touching_git(tmp_path: Path, range_text: str) -> None:
    """An empty range or end commit prints the missing-range line even outside a repository."""
    assert _warning(tmp_path, range_text) == "⚠ pinned range missing — HEAD not compared with the audited commit"


def test_range_without_separator_is_whole_end(tmp_path: Path) -> None:
    """A range holding no ``..`` is itself the end commit: equal to HEAD is silent, any other value drifts."""
    repo, base, head = _released_repo(tmp_path)

    assert _warning(repo, head) == ""
    assert f"ends at {base}; HEAD {head} is ahead and has 1 commit(s) not audited." in _warning(repo, base)


def test_head_unavailable_outside_repository(tmp_path: Path) -> None:
    """A directory with no repository leaves HEAD unresolved and the drift unmeasured."""
    warning = _warning(tmp_path, "abc..def")

    assert warning.startswith("⚠ HEAD is not the audited commit: pinned range abc..def ends at def; HEAD unavailable; ")
    assert "drift could not be measured." in warning


@pytest.mark.parametrize(
    "end",
    [pytest.param("0" * 40, id="unknown-commit"), pytest.param("--output=drift.txt", id="option-shaped")],
)
def test_unresolvable_end_commit_is_unmeasured(tmp_path: Path, end: str) -> None:
    """An end commit git cannot count against HEAD leaves the drift unmeasured and never reaches git as an option."""
    repo, base, head = _released_repo(tmp_path)

    warning = _warning(repo, f"{base}..{end}")

    assert f"ends at {end}; HEAD {head} differs; drift could not be measured." in warning
    assert not (repo / "drift.txt").exists()


def test_git_timeout_counts_as_unmeasured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A git call that times out leaves HEAD unavailable instead of crashing the check."""

    def _hang(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        """Stand in for a git process that outlives its timeout."""
        raise subprocess.TimeoutExpired(cmd="git", timeout=0.01)

    monkeypatch.setattr(rhd, "run_bounded", _hang)

    assert "HEAD unavailable; drift could not be measured." in _warning(tmp_path, "abc..def")


@pytest.mark.parametrize(
    ("scope", "has_extra"), [pytest.param("audit", False, id="audit"), pytest.param("prepare", True, id="prepare")]
)
def test_checkout_scope_adds_prepare_sentence_only_for_prepare(tmp_path: Path, scope: str, has_extra: bool) -> None:
    """Only the prepare scope names the artifacts it also builds from checkout content."""
    repo, base, head = _released_repo(tmp_path)
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "later")

    warning = _warning(repo, f"{base}..{head}", scope)

    assert warning.endswith(_AUDIT_TAIL + (f" {_PREPARE_TAIL}" if has_extra else ""))
    assert (_PREPARE_TAIL in warning) is has_extra


@pytest.mark.integration
def test_cli_prints_utf8_on_narrow_console_codec(tmp_path: Path) -> None:
    """The warning symbols reach stdout as UTF-8 even when the process default codec cannot encode them."""
    repo, base, head = _released_repo(tmp_path)
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "later")

    done = _run(
        "--range",
        f"{base}..{head}",
        "--repo-root",
        str(repo),
        "--checkout-scope",
        "prepare",
        env={"PYTHONIOENCODING": "cp1252:strict"},
    )

    text = done.stdout.decode("utf-8")
    assert (done.returncode, done.stderr, text.count("\n")) == (0, b"", 1)
    assert text.startswith("⚠ HEAD is not the audited commit: pinned range ")
    assert text.endswith(_PREPARE_TAIL + "\n")
    assert b"\r" not in done.stdout


@pytest.mark.integration
def test_cli_is_silent_with_exit_zero_when_head_matches(tmp_path: Path) -> None:
    """An unmoved HEAD prints nothing and exits 0."""
    repo, base, head = _released_repo(tmp_path)

    done = _run("--range", f"{base}..{head}", "--repo-root", str(repo))

    assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")


@pytest.mark.integration
def test_cli_accepts_empty_range(tmp_path: Path) -> None:
    """The empty-string range a lost sentinel produces is a warning, never a usage error."""
    done = _run("--range=", "--repo-root", str(tmp_path))

    assert (done.returncode, done.stdout.decode("utf-8")) == (
        0,
        "⚠ pinned range missing — HEAD not compared with the audited commit\n",
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    "args",
    [
        pytest.param((), id="no-range"),
        pytest.param(("--range", "a..b", "--checkout-scope", "other"), id="unknown-scope"),
    ],
)
def test_cli_usage_errors_exit_two(args: tuple[str, ...]) -> None:
    """Only invalid arguments are a failure; every evaluated outcome exits 0."""
    done = _run(*args)

    assert (done.returncode, done.stdout) == (2, b"")
    assert b"usage:" in done.stderr


@mock.patch.object(_path_executable, "_WINDOWS", True)
@mock.patch.object(shutil, "which", autospec=True, side_effect="{}.exe".format)
def test_git_uses_installed_executable(which: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only an absolute Git path can bypass Windows' implicit checkout search."""
    installed = tmp_path / "installed" / "git.exe"
    installed.parent.mkdir()
    installed.touch()
    (tmp_path / "git.exe").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(installed.parent))
    monkeypatch.setenv("PATHEXT", ".exe")
    calls = []

    def capture(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Record the program passed to the OS without executing checkout code."""
        calls.append(argv[0])
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setattr(rhd, "run_bounded", capture)
    assert "HEAD unavailable" in _warning(tmp_path, "abc..def")
    assert calls == [str(installed)]


@mock.patch.object(_path_executable, "_WINDOWS", True)
@pytest.mark.parametrize("suffix", [".cmd", ".bat"])
def test_batch_git_quotes_checkout_metacharacters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str) -> None:
    """A batch launcher receives the checkout as one quoted argument even when it contains no spaces."""
    installed = tmp_path / f"git{suffix}"
    installed.touch()
    monkeypatch.setattr(shutil, "which", {"git": str(installed)}.get)
    # A native Git elsewhere on PATH would outrank the shim, even after which found it.
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("PATHEXT", suffix)
    calls = []

    def capture(command: str | list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Capture the command line Windows hands to its batch interpreter."""
        calls.append(command)
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(rhd, "run_bounded", capture)
    warning = rhd.head_drift_warning("abc..def", "C:/R&D/repo", rhd.CheckoutScope.AUDIT, 5)
    assert "HEAD unavailable" in warning
    assert calls == [f'"{installed}" "-C" "C:/R&D/repo" "rev-parse" "--verify" "HEAD^{{commit}}"']


def test_malformed_range_keeps_warning_advisory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Undecodable range bytes still yield printable UTF-8 output and a zero exit status."""
    output = io.BytesIO()
    stream = io.TextIOWrapper(output, encoding="utf-8", errors="strict", newline="\n")
    monkeypatch.setattr(sys, "stdout", stream)
    malformed = b"abc..bad\xff".decode("utf-8", errors="surrogateescape")
    assert rhd.main(["--range", malformed, "--repo-root", str(tmp_path)]) == 0
    stream.flush()
    warning = output.getvalue().decode("utf-8")
    assert "abc..bad" in warning
    assert "drift could not be measured" in warning


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "0", "-1", "soon", "1e300"])
def test_unusable_timeout_is_usage_error(value: str, capsys: pytest.CaptureFixture[str]) -> None:
    """A ``--timeout`` that is not a finite number of seconds above zero exits 2 before any git call."""
    with pytest.raises(SystemExit) as exc:
        rhd.main(["--range", "a..b", f"--timeout={value}"])
    assert exc.value.code == 2
    assert "finite number of seconds above zero" in capsys.readouterr().err
