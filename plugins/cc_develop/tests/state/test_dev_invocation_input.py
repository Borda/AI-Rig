"""Tests for ``dev_invocation_input.py`` — the helper that creates each develop skill's private invocation-input file.

Covers:
* An invalid or missing session identifier is refused and creates nothing
* A stale regular file is replaced; a planted symlink is removed, never followed
* The new file is empty, owner-only (POSIX) and exclusive; a directory in the way fails closed
* The printed path is the one the skills' trust checks and parsers derive from ``${TMPDIR:-/tmp}`` and ``CSID``
* The temp-dir fallback follows the OS rule shared with the other sentinel writers
* Each develop skill calls the helper with its own name, and keeps no inline copy of the old shell setup
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from unittest import mock

import dev_invocation_input
import dev_run_dir
import pytest
from _develop_shell_plugin import render_shell
from _develop_symlinks import requires_symlinks
from _develop_text import bash_blocks

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILLS_DIR = _PLUGIN / "skills"
_HELPER = _PLUGIN / "bin" / "dev_invocation_input.py"
_BLOCKED_CSID = "! BLOCKED — invalid session identifier\n"


@pytest.fixture(name="tmp_env")
def _tmp_env_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ``$TMPDIR`` at an empty directory and set a valid ``CSID``.

    >>> getfixture("tmp_env").is_dir()
    True
    """
    base = tmp_path / "tmp"
    base.mkdir()
    monkeypatch.setenv("TMPDIR", str(base))
    monkeypatch.setenv("CSID", "sess-1.a_b")
    return base


class TestSessionIdentifier:
    """The identifier names the file, so anything outside ``[A-Za-z0-9._-]`` is refused before any write."""

    @pytest.mark.parametrize(
        "csid",
        [
            pytest.param("", id="empty"),
            pytest.param("a/b", id="slash"),
            pytest.param("a b", id="space"),
            pytest.param("a\nb", id="newline"),
            pytest.param("ok\n", id="trailing-newline"),
            pytest.param("a;b", id="semicolon"),
        ],
    )
    def test_invalid_value_is_blocked(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], csid: str
    ) -> None:
        """An unusable identifier prints the BLOCKED line, exits 1 and leaves the temp dir empty."""
        monkeypatch.setenv("CSID", csid)
        rc = dev_invocation_input.main(["init", "fix"])
        assert rc == 1
        assert capsys.readouterr().out == _BLOCKED_CSID
        assert list(tmp_env.iterdir()) == []

    def test_missing_variable_is_blocked_not_defaulted(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """No ``CSID`` is refused: a default would name a different file than the shell blocks that read it back.

        ``CLAUDE_CODE_SESSION_ID`` is also set here, to prove the helper does not borrow it the way the sentinel writers
        do — the skill blocks always export ``CSID`` first.
        """
        monkeypatch.delenv("CSID")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "from-session")
        rc = dev_invocation_input.main(["init", "fix"])
        assert rc == 1
        assert capsys.readouterr().out == _BLOCKED_CSID
        assert list(tmp_env.iterdir()) == []

    @pytest.mark.parametrize("csid", [pytest.param("abc", id="plain"), pytest.param("a.b_c-9", id="punctuation")])
    def test_valid_value_is_accepted(self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch, csid: str) -> None:
        """Letters, digits, dot, underscore and hyphen name the file."""
        monkeypatch.setenv("CSID", csid)
        assert dev_invocation_input.main(["init", "plan"]) == 0
        assert (tmp_env / f"dev-plan-arguments-{csid}.txt").is_file()


class TestCreation:
    """The file is new, empty and private, whatever stood at the predictable name before."""

    def test_creates_empty_file_and_prints_path(self, tmp_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """Success prints exactly the path the shell trust check and parsers derive from ``TMPDIR`` and ``CSID``."""
        rc = dev_invocation_input.main(["init", "fix"])
        expected = tmp_env / "dev-fix-arguments-sess-1.a_b.txt"
        assert rc == 0
        assert capsys.readouterr().out == f"Invocation input file: {expected.as_posix()}\n"
        assert expected.read_bytes() == b""

    def test_parent_after_regular_file_preserves_existing_input(self, tmp_env: Path) -> None:
        """A non-directory before a parent segment must block replacement at the collapsed path."""
        obstacle = tmp_env / "file"
        obstacle.touch()
        existing = tmp_env / "dev-fix-arguments-sess-1.a_b.txt"
        existing.write_bytes(b"keep")
        code = dev_invocation_input.main(["init", "fix", "--temp-dir", str(obstacle / "..")])
        assert (code, existing.read_bytes()) == (1, b"keep")

    def test_stale_regular_file_is_replaced(self, tmp_env: Path) -> None:
        """A previous invocation's text must not survive into the next run."""
        stale = tmp_env / "dev-fix-arguments-sess-1.a_b.txt"
        stale.write_text("old arguments\n", encoding="utf-8")
        assert dev_invocation_input.main(["init", "fix"]) == 0
        assert stale.read_bytes() == b""

    @requires_symlinks
    def test_planted_symlink_is_removed_not_followed(self, tmp_env: Path, tmp_path: Path) -> None:
        """A link pre-created at the predictable name must not redirect the later Write onto its target."""
        target = tmp_path / "victim.txt"
        target.write_text("keep me\n", encoding="utf-8")
        link = tmp_env / "dev-fix-arguments-sess-1.a_b.txt"
        link.symlink_to(target)
        assert dev_invocation_input.main(["init", "fix"]) == 0
        assert not link.is_symlink()
        assert link.read_bytes() == b""
        assert target.read_text(encoding="utf-8") == "keep me\n"

    @requires_symlinks
    def test_dangling_symlink_is_removed(self, tmp_env: Path, tmp_path: Path) -> None:
        """A link to a path that does not exist yet is replaced too, so the file is not created at the target."""
        target = tmp_path / "not-yet.txt"
        link = tmp_env / "dev-fix-arguments-sess-1.a_b.txt"
        link.symlink_to(target)
        assert dev_invocation_input.main(["init", "fix"]) == 0
        assert not link.is_symlink()
        assert not target.exists()

    @pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits do not exist on native Windows")
    def test_file_is_owner_only(self, tmp_env: Path) -> None:
        """Mode is 0600, so another local user cannot read the arguments or write into the file."""
        assert dev_invocation_input.main(["init", "fix"]) == 0
        mode = (tmp_env / "dev-fix-arguments-sess-1.a_b.txt").stat().st_mode & 0o777
        assert mode == 0o600

    @pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits do not exist on native Windows")
    def test_restrictive_umask_does_not_leave_file_unwritable(self, tmp_env: Path) -> None:
        """The Write tool must be able to fill the file even when the caller's umask would strip the owner bit."""
        previous = os.umask(0o277)
        try:
            assert dev_invocation_input.main(["init", "fix"]) == 0
        finally:
            os.umask(previous)
        mode = (tmp_env / "dev-fix-arguments-sess-1.a_b.txt").stat().st_mode & 0o777
        assert mode == 0o600

    def test_directory_at_path_fails_closed(self, tmp_env: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """``rm -f`` could not remove a directory either; the helper reports it and exits 1 instead of crashing."""
        (tmp_env / "dev-fix-arguments-sess-1.a_b.txt").mkdir()
        rc = dev_invocation_input.main(["init", "fix"])
        out = capsys.readouterr().out
        assert rc == 1
        assert out.startswith("! BLOCKED — cannot create invocation input file ")
        assert out.count("\n") == 1

    def test_missing_temp_dir_fails_closed(
        self, tmp_env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A ``TMPDIR`` that does not exist reports one BLOCKED line, like the failed redirect it replaces."""
        monkeypatch.setenv("TMPDIR", str(tmp_env / "absent"))
        rc = dev_invocation_input.main(["init", "fix"])
        assert rc == 1
        assert capsys.readouterr().out.startswith("! BLOCKED — cannot create invocation input file ")


class TestSkillArgument:
    """Only the six develop skills own an invocation-input file."""

    @pytest.mark.parametrize("skill", dev_invocation_input.SKILLS)
    def test_each_skill_owns_one_file(self, tmp_env: Path, skill: str) -> None:
        """The file name carries the skill, so two skills in one session never share arguments."""
        assert dev_invocation_input.main(["init", skill]) == 0
        assert (tmp_env / f"dev-{skill}-arguments-sess-1.a_b.txt").is_file()

    @pytest.mark.parametrize("argv", [pytest.param(["init", "setup"], id="unknown-skill"), pytest.param([], id="none")])
    def test_unknown_skill_or_missing_command_exits_2(self, tmp_env: Path, argv: list[str]) -> None:
        """Argparse rejects a skill outside the closed set with exit 2, before any file is touched."""
        with pytest.raises(SystemExit) as raised:
            dev_invocation_input.main(argv)
        assert raised.value.code == 2
        assert list(tmp_env.iterdir()) == []


class TestTempDirRule:
    """The temp dir is the Python twin of the shell ``${TMPDIR:-/tmp}``."""

    @pytest.mark.skipif(os.name == "nt", reason="native Windows has no shell /tmp; it keeps tempfile.gettempdir()")
    def test_posix_fallback_is_slash_tmp_not_temp_variables(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """With ``TMPDIR`` unset the path is under ``/tmp`` even when ``TEMP`` and ``TMP`` name another directory."""
        monkeypatch.delenv("TMPDIR", raising=False)
        monkeypatch.setenv("TEMP", "/elsewhere")
        monkeypatch.setenv("TMP", "/elsewhere")
        assert dev_invocation_input.invocation_input_path("fix", "abc").as_posix() == "/tmp/dev-fix-arguments-abc.txt"

    @pytest.mark.skipif(os.name != "nt", reason="the gettempdir() fallback applies on native Windows only")
    def test_windows_fallback_is_system_temp_dir(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Native Windows keeps ``tempfile.gettempdir()`` as the unset-``TMPDIR`` fallback."""
        monkeypatch.delenv("TMPDIR", raising=False)
        expected = Path(os.path.abspath(tempfile.gettempdir())) / "dev-fix-arguments-abc.txt"
        assert dev_invocation_input.invocation_input_path("fix", "abc") == expected

    @mock.patch.object(dev_run_dir, "os", types.SimpleNamespace(name="nt", environ={}))
    def test_windows_fallback_rule_applies_on_every_host(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """With ``os.name == "nt"`` and ``TMPDIR`` unset the shared rule picks ``tempfile.gettempdir()``.

        The OS check is faked inside ``dev_run_dir`` only, because a global ``os.name`` change breaks ``pathlib``; this
        keeps the Windows branch covered on POSIX hosts too.
        """
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        assert dev_invocation_input.invocation_input_path("fix", "abc") == tmp_path / "dev-fix-arguments-abc.txt"

    def test_relative_temp_dir_prints_absolute_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The printed path is absolute, so the Write tool that follows needs no working-directory guess."""
        (tmp_path / "rel").mkdir()
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("TMPDIR", "rel")
        monkeypatch.setenv("CSID", "abc")
        assert dev_invocation_input.main(["init", "fix"]) == 0
        printed = capsys.readouterr().out.removeprefix("Invocation input file: ").strip()
        assert Path(printed).is_absolute()
        assert Path(printed).read_bytes() == b""


class TestShellDirectory:
    """The file lands in the directory the shell readers name, spelled the way the shell resolves it."""

    def test_given_temp_dir_wins_over_python_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The shell's own directory is used even when Python's temp-dir rule would pick another one.

        Native Windows without ``TMPDIR`` is the real case: Git Bash's ``/tmp`` need not be Python's temp dir.
        """
        shell_dir = tmp_path / "shell-tmp"
        shell_dir.mkdir()
        monkeypatch.setenv("TMPDIR", str(tmp_path / "python-default"))
        monkeypatch.setenv("CSID", "abc")

        assert dev_invocation_input.main(["init", "fix", "--temp-dir", str(shell_dir)]) == 0

        expected = shell_dir / "dev-fix-arguments-abc.txt"
        assert capsys.readouterr().out == f"Invocation input file: {expected.as_posix()}\n"
        assert expected.read_bytes() == b""

    @requires_symlinks
    def test_parent_segment_after_link_follows_the_link(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``link/..`` is the link target's parent for the shell, so it must be for the helper too.

        Text normalization would collapse it to the link's own directory, where a stale file of the same name waits.
        """
        (tmp_path / "work").mkdir()
        (tmp_path / "other" / "sub").mkdir(parents=True)
        (tmp_path / "work" / "link").symlink_to(tmp_path / "other" / "sub")
        stale = tmp_path / "work" / "dev-fix-arguments-abc.txt"
        stale.write_text("older arguments\n", encoding="utf-8")
        monkeypatch.setenv("CSID", "abc")

        assert dev_invocation_input.main(["init", "fix", "--temp-dir", str(tmp_path / "work" / "link" / "..")]) == 0

        printed = Path(capsys.readouterr().out.removeprefix("Invocation input file: ").strip())
        assert ".." not in printed.parts
        assert printed.resolve() == (tmp_path / "other" / "dev-fix-arguments-abc.txt").resolve()
        assert printed.read_bytes() == b""
        assert stale.read_text(encoding="utf-8") == "older arguments\n"

    def test_relative_temp_dir_keeps_its_text(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A relative directory without ``..`` is joined to the working directory exactly as written."""
        (tmp_path / "rel").mkdir()
        monkeypatch.chdir(tmp_path)

        path = dev_invocation_input.invocation_input_path("fix", "abc", "rel")

        assert path == Path.cwd() / "rel" / "dev-fix-arguments-abc.txt"


@pytest.mark.integration
class TestCommandLine:
    """The shipped invocation form: isolated interpreter, exported environment, one stdout line."""

    def test_isolated_run_prints_one_line_and_creates_file(self, tmp_path: Path) -> None:
        """``python -I`` runs without the script directory on ``sys.path`` and still finds its sibling module."""
        base = tmp_path / "tmp"
        base.mkdir()
        env = {**os.environ, "TMPDIR": str(base), "CSID": "cli-1"}
        result = subprocess.run(
            [sys.executable, "-I", str(_HELPER), "init", "review"],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
        expected = base / "dev-review-arguments-cli-1.txt"
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"Invocation input file: {expected.as_posix()}\n"
        assert expected.read_bytes() == b""

    def test_blocked_line_survives_legacy_console_encoding(self, tmp_path: Path) -> None:
        """The em dash in the BLOCKED line is written as UTF-8 even when the console encoding cannot carry it."""
        env = {**os.environ, "TMPDIR": str(tmp_path), "CSID": "bad id", "PYTHONIOENCODING": "ascii"}
        result = subprocess.run(
            [sys.executable, "-I", str(_HELPER), "init", "fix"],
            env=env,
            capture_output=True,
            check=False,
            timeout=60,
        )
        assert result.returncode == 1
        assert result.stdout.decode("utf-8") == _BLOCKED_CSID


@pytest.mark.integration
@pytest.mark.skipif(shutil.which("bash") is None, reason="invocation setup requires Bash")
@pytest.mark.parametrize("skill", dev_invocation_input.SKILLS)
@pytest.mark.parametrize("blocked", [False, True])
def test_invocation_setup_creates_private_input_or_stops(skill: str, blocked: bool, tmp_path: Path) -> None:
    """A fresh shell publishes this skill's input path and cannot advance past a failed initialization."""
    session = "invocation"
    target = tmp_path / f"dev-{skill}-arguments-{session}.txt"
    if blocked:
        target.mkdir()
    else:
        target.write_bytes(b"prior run")
    text = (_SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")
    block = next(block for block in bash_blocks(text) if "dev_invocation_input.py" in block)
    # Isolate the subsequent installation lookup from the invoking user's plugin cache.
    boundary = 'python() { case "$2" in */dev_shared_resolve.py) return 0;; esac; command python "$@"; }\n'
    script = tmp_path / "setup.sh"
    script.write_text(render_shell(boundary + block, _PLUGIN, "develop"), encoding="utf-8", newline="\n")
    env = dict(os.environ, TMPDIR=str(tmp_path), CLAUDE_CODE_SESSION_ID=session, CLAUDE_PLUGIN_ROOT=str(_PLUGIN))
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    result = subprocess.run(
        [shutil.which("bash"), script.name], cwd=tmp_path, env=env, capture_output=True, encoding="utf-8", timeout=30
    )
    assert result.returncode == int(blocked), result.stdout + result.stderr
    if blocked:
        assert target.is_dir()
        assert "BLOCKED" in result.stdout
        assert not (tmp_path / f"dev-agent-watch-dir-{session}").exists()
    else:
        assert target.read_bytes() == b""
        assert target.name in result.stdout
