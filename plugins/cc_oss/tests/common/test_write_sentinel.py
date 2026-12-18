"""Tests for ``write_sentinel.py``: a sentinel is replaced, never written through a planted entry."""

from __future__ import annotations

import errno
import io
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from _fence_harness import BASH
from _process import requires_symlinks
from _text_io import bash_path

BIN = Path(__file__).resolve().parents[2] / "bin"
SCRIPT = BIN / "write_sentinel.py"
sys.path.insert(0, str(BIN))

import _sentinel_io  # noqa: E402
import parse_analyse_args  # noqa: E402
import parse_release_envelopes  # noqa: E402
import write_sentinel  # noqa: E402
import write_skill_contract  # noqa: E402
from agent_watch import msys_to_native  # noqa: E402

#: A capability probe, not a platform check: native Windows creates symlinks too when the user may (Developer Mode).
needs_symlink = requires_symlinks
needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")


def _run(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run the script in an isolated interpreter, as a skill block does."""
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )


def test_value_is_written_with_one_line_feed(tmp_path: Path) -> None:
    """A value arrives as ``echo`` would write it: the text and one LF, in an isolated interpreter."""
    target = tmp_path / "state-1"
    result = _run(str(target), "feature")
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == b"feature\n"


def test_missing_value_resets_to_empty_file(tmp_path: Path) -> None:
    """No value writes an empty file over the earlier content."""
    target = tmp_path / "state-1"
    target.write_text("old\n", encoding="utf-8")
    assert _run(str(target)).returncode == 0
    assert target.read_bytes() == b""


def test_append_joins_words_and_preserves_binary_input(tmp_path: Path) -> None:
    """Create on first append, then concatenate piped bytes without inserting a line ending."""
    target = tmp_path / "list"
    first = _run("--append", str(target), "two", "words")
    assert first.returncode == 0, first.stderr
    assert target.read_bytes() == b"two words"
    data = b"\xff\r\nnext\n\x00"
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--append", str(target), "-"],
        input=data,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == b"two words" + data
    assert write_sentinel.main(["--append", str(target)]) == 0
    assert target.read_bytes() == b"two words" + data


def test_append_uses_physical_parent_without_nofollow(
    lexical_state: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read and publish at the same physical path when Windows collapses parent segments and lacks O_NOFOLLOW."""
    spelling, physical = lexical_state
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    monkeypatch.delattr(os, "getuid", raising=False)
    target = physical / "list"
    target.write_bytes(b"old\r\n")
    assert write_sentinel.main(["--append", str(spelling / "list"), "next"]) == 0
    assert target.read_bytes() == b"old\r\nnext"


def test_append_rejects_substituted_file_without_nofollow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A different file opened after inspection never supplies bytes, even without the POSIX open flag."""
    target = tmp_path / "list"
    target.write_bytes(b"old")
    other = tmp_path / "other"
    other.write_bytes(b"private")
    real_open = os.open

    def substitute(path, flags, *args, **kwargs):
        """Return the descriptor of another file for the read only."""
        return real_open(other if Path(path) == target.resolve() else path, flags, *args, **kwargs)

    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.setattr(os, "open", substitute)
    assert write_sentinel.main(["--append", str(target), "next"]) == 1
    assert target.read_bytes() == b"old"
    assert other.read_bytes() == b"private"


def test_append_refuses_foreign_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Block a foreign-owned regular file without reading its contents into a new sentinel."""
    target = tmp_path / "list"
    target.write_bytes(b"old\n")
    other_uid = target.stat().st_uid + 1
    monkeypatch.setattr(os, "getuid", lambda: other_uid, raising=False)
    assert write_sentinel.main(["--append", str(target), "next"]) == 1
    assert "! BLOCKED" in capsys.readouterr().err
    assert target.read_bytes() == b"old\n"


@pytest.mark.parametrize(
    ("options", "expected"),
    [pytest.param([], b"-\n", id="replace"), pytest.param(["--append"], b"old\n-", id="append")],
)
def test_dash_after_separator_is_literal(tmp_path: Path, options: list[str], expected: bytes) -> None:
    """A dash after the value separator stays literal even when stdin has data."""
    target = tmp_path / "state"
    target.write_bytes(b"old\n")
    result = _run(*options, str(target), "--", "-", stdin="piped")
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == expected


def test_dash_copies_standard_input_unchanged(tmp_path: Path) -> None:
    """``-`` stores the piped bytes as given: LF kept as LF, CRLF as CRLF, a missing final newline still missing.

    The input is piped as bytes, as a shell pipe delivers it; a text-mode pipe would turn LF into CRLF on native Windows
    before the helper ever saw it.
    """
    target = tmp_path / "state-1"
    piped = b"a\nb\r\nc"
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), str(target), "-"], input=piped, capture_output=True, check=False, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == piped


@pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX mode bits")
def test_file_is_private(tmp_path: Path) -> None:
    """The sentinel is readable and writable by its owner only."""
    target = tmp_path / "state-1"
    assert _run(str(target), "x").returncode == 0
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@needs_symlink
def test_symlink_is_replaced_and_target_left_alone(tmp_path: Path) -> None:
    """A link planted at the sentinel name never receives the value; the link itself is replaced."""
    victim = tmp_path / "victim.txt"
    victim.write_text("keep\n", encoding="utf-8")
    target = tmp_path / "state-1"
    target.symlink_to(victim)
    assert _run(str(target), "value").returncode == 0
    assert victim.read_text(encoding="utf-8") == "keep\n"
    assert not target.is_symlink()
    assert target.read_text(encoding="utf-8") == "value\n"


@needs_symlink
def test_dangling_symlink_is_replaced(tmp_path: Path) -> None:
    """A link to nothing is replaced too, so the value is not created at the link's target."""
    target = tmp_path / "state-1"
    target.symlink_to(tmp_path / "absent" / "elsewhere")
    assert _run(str(target), "value").returncode == 0
    assert not target.is_symlink()
    assert target.read_text(encoding="utf-8") == "value\n"


@pytest.mark.skipif(not hasattr(os, "link"), reason="needs hard links")
def test_hard_link_never_truncates_other_name(tmp_path: Path) -> None:
    """Another name for the same file keeps its content: only the sentinel name is replaced."""
    victim = tmp_path / "victim.txt"
    victim.write_text("keep\n", encoding="utf-8")
    target = tmp_path / "state-1"
    os.link(victim, target)
    assert _run(str(target), "value").returncode == 0
    assert victim.read_text(encoding="utf-8") == "keep\n"
    assert target.read_text(encoding="utf-8") == "value\n"


@needs_fifo
def test_named_pipe_does_not_block_write(tmp_path: Path) -> None:
    """A FIFO with no reader is replaced instead of hanging the redirect."""
    target = tmp_path / "state-1"
    os.mkfifo(target)
    assert _run(str(target), "value").returncode == 0
    assert target.read_text(encoding="utf-8") == "value\n"


@pytest.mark.skipif(os.name == "nt", reason="Windows ignores the read-only bit of the directory entry")
def test_read_only_stale_value_is_replaced(tmp_path: Path) -> None:
    """A read-only leftover from an earlier run cannot keep its stale value."""
    target = tmp_path / "state-1"
    target.write_text("stale\n", encoding="utf-8")
    target.chmod(0o400)
    assert _run(str(target), "fresh").returncode == 0
    assert target.read_text(encoding="utf-8") == "fresh\n"


def test_directory_at_path_blocks_write(tmp_path: Path) -> None:
    """An entry that cannot be replaced stops the block and leaves it untouched."""
    target = tmp_path / "state-1"
    target.mkdir()
    (target / "keep.txt").write_text("keep\n", encoding="utf-8")
    result = _run(str(target), "value")
    assert result.returncode == 1
    assert "! BLOCKED" in result.stderr
    assert (target / "keep.txt").read_text(encoding="utf-8") == "keep\n"


def test_missing_parent_directory_blocks_write(tmp_path: Path) -> None:
    """A path whose directory does not exist reports a block, not a traceback."""
    result = _run(str(tmp_path / "absent" / "state-1"), "value")
    assert result.returncode == 1
    assert "! BLOCKED" in result.stderr
    assert "Traceback" not in result.stderr


def test_empty_path_is_usage_error(tmp_path: Path) -> None:
    """A path that expanded to nothing, such as an unset variable, is refused before any write."""
    assert _run("", "value").returncode == 2


def test_main_returns_status_in_process(tmp_path: Path) -> None:
    """The entry point returns 0 after a write, for callers that import it."""
    target = tmp_path / "state-1"
    assert write_sentinel.main([str(target), "ok"]) == 0
    assert target.read_text(encoding="utf-8") == "ok\n"


@pytest.mark.parametrize("value", ["--help", "-h", "--", "-"])
def test_option_shaped_value_is_written_as_data(tmp_path: Path, value: str) -> None:
    """A value that looks like an option is stored, never parsed: the earlier value must not survive."""
    target = tmp_path / "state-1"
    target.write_text("old\n", encoding="utf-8")
    result = _run(str(target), value, stdin="")
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == (b"" if value == "-" else value.encode() + b"\n")


def test_lone_help_flag_prints_usage_and_writes_nothing(tmp_path: Path) -> None:
    """Only ``--help`` as the single argument asks for the usage text."""
    result = _run("--help")
    assert result.returncode == 0
    assert "usage: write_sentinel.py PATH" in result.stdout


def test_path_starting_with_dash_is_written_in_working_directory(tmp_path: Path) -> None:
    """An option-shaped path is data too: it names a file in the current directory."""
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--", "-state", "x"], cwd=tmp_path, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "-state").read_bytes() == b"x\n"


def test_invalid_utf8_on_standard_input_is_copied_byte_for_byte(tmp_path: Path) -> None:
    """Bytes that are not UTF-8 reach the file unchanged, never replaced with U+FFFD."""
    target = tmp_path / "state-1"
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), str(target), "-"], input=b"\xff\xfe\n", capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == b"\xff\xfe\n"


def test_failed_publication_leaves_no_entry_and_no_temporary_file(tmp_path: Path, monkeypatch) -> None:
    """A failed final rename leaves no partial sentinel, no stray temporary file and no stale value."""
    import _sentinel_io

    target = tmp_path / "state-1"
    target.write_text("old\n", encoding="utf-8")

    def refuse(src: object, dst: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(_sentinel_io.os, "replace", refuse)
    assert write_sentinel.main([str(target), "new"]) == 1
    assert sorted(entry.name for entry in tmp_path.iterdir()) == []


def test_failed_append_preserves_earlier_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed append must leave the partial edit summary intact and discard only its staging file."""
    target = tmp_path / "list"
    target.write_bytes(b"first\n")

    def refuse(src: str, dst: Path) -> None:
        """Check the staged bytes before reporting a failed publication."""
        assert Path(src).read_bytes() == b"first\nnext\n"
        assert dst.samefile(target)
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(os, "replace", refuse)
    assert write_sentinel.main(["--append", str(target), "next\n"]) == 1
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_bytes() == b"first\n"


def test_existing_value_stays_in_place_until_atomic_replace(tmp_path: Path, monkeypatch) -> None:
    """The old entry is never removed before publication, so no window opens for another user to claim the name."""
    import _sentinel_io

    target = tmp_path / "state-1"
    target.write_text("old\n", encoding="utf-8")
    real_replace = os.replace
    seen: list[str] = []

    def watch(src: object, dst: object) -> None:
        seen.append(Path(str(dst)).read_text(encoding="utf-8"))
        real_replace(src, dst)

    monkeypatch.setattr(_sentinel_io.os, "replace", watch)
    assert write_sentinel.main([str(target), "new"]) == 0
    assert seen == ["old\n"]
    assert target.read_text(encoding="utf-8") == "new\n"


@pytest.mark.parametrize("value", ["feature", "--help", "", "-x"])
def test_double_dash_between_path_and_value_is_accepted(tmp_path: Path, value: str) -> None:
    """The ``PATH -- VALUE`` form every skill block uses stores the value, whatever it looks like."""
    target = tmp_path / "state-1"
    result = _run(str(target), "--", value)
    assert result.returncode == 0, result.stderr
    assert target.read_bytes() == value.encode() + b"\n"


@needs_symlink
def test_parent_with_dot_dot_after_link_is_resolved_physically(tmp_path: Path) -> None:
    """``link/..`` names the link target's parent, as a shell does, for removal, staging and publication alike."""
    real = tmp_path / "real" / "inner"
    real.mkdir(parents=True)
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    (tmp_path / "real" / "state-1").write_text("old\n", encoding="utf-8")
    result = _run(f"{tmp_path}/link/../state-1", "new")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "real" / "state-1").read_bytes() == b"new\n"
    assert not (tmp_path / "state-1").exists()
    assert not [entry for entry in (tmp_path / "real").iterdir() if entry.name.endswith(".tmp")]


def test_dot_dot_through_regular_file_modifies_nothing(tmp_path: Path) -> None:
    """``file/../name`` is untraversable: the write fails and the file the lexical collapse would name stays intact."""
    (tmp_path / "marker").write_bytes(b"marker\n")
    (tmp_path / "result").write_bytes(b"keep\n")
    result = _run(f"{tmp_path}/marker/../result", "new")
    assert result.returncode != 0
    assert (tmp_path / "result").read_bytes() == b"keep\n"
    assert (tmp_path / "marker").read_bytes() == b"marker\n"


@pytest.fixture
def lexical_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read paths the way native Windows does: ``name/..`` is removed as text before ``name`` is looked at.

    Metadata calls, opens and unlinks see the collapsed spelling, and the helper takes the walking branch it takes on
    Windows, so every host runs the Windows reading of ``..`` against real files and links.
    """
    for module, name in ((os, "stat"), (os, "lstat"), (os, "unlink"), (os.path, "realpath"), (io, "open")):
        original = getattr(module, name)

        def collapsed(path, *args, _original=original, **kwargs):
            """Collapse ``..`` as text first, as Win32 path handling does."""
            return _original(path if isinstance(path, int) else os.path.normpath(path), *args, **kwargs)

        monkeypatch.setattr(module, name, collapsed)
    # Python 3.10's ``pathlib`` copied these calls at import, so patching ``os`` alone leaves ``Path`` methods physical.
    accessor = getattr(pathlib, "_NormalAccessor", None)
    if accessor is not None:
        patched = {"stat": os.stat, "open": io.open, "unlink": os.unlink, "realpath": os.path.realpath}
        for name, replacement in patched.items():
            monkeypatch.setattr(accessor, name, staticmethod(replacement))
    monkeypatch.setattr(_sentinel_io, "_COLLAPSES_PARENT_SEGMENTS", True)


def _linked_state(tmp_path: Path) -> tuple[Path, Path]:
    """Return ``(spelling, physical)``: ``<tmp>/link/../state`` where ``link`` leads to ``<tmp>/physical/child``."""
    physical = tmp_path / "physical" / "state"
    physical.mkdir(parents=True)
    (physical.parent / "child").mkdir()
    (tmp_path / "link").symlink_to(physical.parent / "child", target_is_directory=True)
    return tmp_path / "link" / ".." / "state", physical


@needs_symlink
def test_simulated_lexical_host_collapses_link_parent_without_walk(tmp_path: Path, lexical_host: None) -> None:
    """The simulation reproduces the Windows failure: without the walk, ``link/..`` names a directory that is absent."""
    spelling, _ = _linked_state(tmp_path)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_sentinel_io, "_COLLAPSES_PARENT_SEGMENTS", False)
        with pytest.raises(FileNotFoundError):
            _sentinel_io.physical_path(spelling)


@needs_symlink
def test_lexical_host_follows_link_before_parent_segment(tmp_path: Path, lexical_host: None) -> None:
    """``link/../state`` is the link target's sibling ``state`` on a host that collapses ``..`` as text."""
    spelling, physical = _linked_state(tmp_path)
    assert _sentinel_io.physical_path(spelling) == physical.resolve()
    assert write_sentinel.main([str(spelling / "state-1"), "value"]) == 0
    assert (physical / "state-1").read_bytes() == b"value\n"


@pytest.fixture
def lexical_state(tmp_path: Path, lexical_host: None, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Provide real directory links when permitted and model their metadata on restricted Windows hosts."""
    try:
        spelling, physical = _linked_state(tmp_path)
        (tmp_path / "alias").symlink_to(spelling.relative_to(tmp_path), target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
            raise
        physical = tmp_path / "physical" / "state"
        spelling = tmp_path / "link" / ".." / "state"
        links = {tmp_path / "link": physical.parent / "child", tmp_path / "alias": spelling.relative_to(tmp_path)}
        lstat, readlink = os.lstat, os.readlink

        def link_stat(path, *args, **kwargs):
            """Expose the directory links to the walker without requiring symlink creation privileges."""
            if Path(path) in links:
                return os.stat_result((stat.S_IFLNK,) + (0,) * 9)
            return lstat(path, *args, **kwargs)

        def link_text(path, *args, **kwargs):
            """Return the target spelling without collapsing embedded parent segments."""
            if Path(path) in links:
                return str(links[Path(path)])
            return readlink(path, *args, **kwargs)

        monkeypatch.setattr(os, "lstat", link_stat)
        monkeypatch.setattr(os, "readlink", link_text)
    return spelling, physical


@pytest.mark.parametrize(
    "spelling",
    [pytest.param("absent", id="missing-directory"), pytest.param("absent/deeper", id="missing-chain")],
)
def test_lexical_host_leaves_missing_sentinel_directory_to_reader(
    tmp_path: Path, lexical_host: None, spelling: str
) -> None:
    """A directory that does not exist is named, not raised, so the reader meets the missing file as on POSIX."""
    assert _sentinel_io.sentinel_dir(tmp_path / spelling) == tmp_path.resolve() / spelling


def test_lexical_host_refuses_parent_segment_after_missing_directory(tmp_path: Path, lexical_host: None) -> None:
    """``absent/..`` stays untraversable: collapsed as text it would name a different, existing directory."""
    (tmp_path / "state").mkdir()
    with pytest.raises(FileNotFoundError):
        _sentinel_io.sentinel_dir(tmp_path / "absent" / ".." / "state")


def test_lexical_host_reads_published_session_date(
    tmp_path: Path, lexical_state: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session reader finds the published date even when a stale file exists at the lexical location."""
    spelling, physical = lexical_state
    monkeypatch.setenv("TMPDIR", str(spelling))
    monkeypatch.setenv("CSID", "test")
    stale = tmp_path / "state" / "analyse-today-test"
    stale.parent.mkdir()
    stale.write_bytes(b"2000-01-01\n")
    assert write_sentinel.main([str(spelling / stale.name), "2026-04-03"]) == 0
    assert (physical / stale.name).read_bytes() == b"2026-04-03\n"
    assert parse_analyse_args.ensure_today() == "2026-04-03"
    assert stale.read_bytes() == b"2000-01-01\n"


def test_lexical_host_rejects_changelog_and_removes_only_published_sentinel(
    tmp_path: Path, lexical_state: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rejecting a later changelog clears the published path and leaves the lexical namesake intact."""
    spelling, physical = lexical_state
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TMPDIR", str(spelling))
    monkeypatch.setenv("CSID", "test")
    other = tmp_path / "state" / "release-changelog-file-test"
    other.parent.mkdir()
    other.write_bytes(b"unrelated\n")
    (tmp_path / "changelog-audit.md").touch()
    (tmp_path / "contributors.md").touch()
    audit = {"status": "done", "file": "changelog-audit.md", "changelog_file": "CHANGELOG.md"}
    contributors = json.dumps({"status": "done", "file": "contributors.md"})
    args = ["--gather-file", "gather.md", "--envelope-b", contributors, "--envelope-a"]
    assert parse_release_envelopes.main([*args, json.dumps(audit)]) == 0
    assert (physical / other.name).read_bytes() == b"CHANGELOG.md\n"
    audit["changelog_file"] = "README.md"
    assert parse_release_envelopes.main([*args, json.dumps(audit)]) == 0
    assert not (physical / other.name).exists()
    assert other.read_bytes() == b"unrelated\n"


def test_lexical_host_reads_keep_items_from_producer_directory(
    tmp_path: Path, lexical_state: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the native flag parser's directory separate from the private writer's physical directory."""
    spelling, physical = lexical_state
    monkeypatch.setenv("TMPDIR", str(spelling))
    monkeypatch.setenv("CSID", "test")
    lexical = tmp_path / "state"
    lexical.mkdir()
    (lexical / "analyse-keep-items-test").write_bytes(b"native\n")
    _sentinel_io.write_private_text(spelling / "kaggle-keep-items-test", "private\n")
    assert write_skill_contract._sentinel_path("kaggle-keep-items") == physical.resolve() / "kaggle-keep-items-test"
    assert write_skill_contract._sentinel_path("analyse-keep-items") == lexical.resolve() / "analyse-keep-items-test"


@needs_symlink
def test_lexical_host_refuses_linked_session_directory(
    tmp_path: Path, lexical_state: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With ``TMPDIR`` spelled ``link/../state`` on a host that collapses ``..`` as text, a session link is refused.

    The session directory is looked up below the physical temp root, never at the collapsed spelling, which names a
    different directory on native Windows.
    """
    spelling, physical = lexical_state
    monkeypatch.setenv("TMPDIR", str(spelling))
    outside = tmp_path / "outside"
    outside.mkdir()
    (physical / "audit-state-s1").symlink_to(outside, target_is_directory=True)
    assert write_sentinel.main([str(spelling / "audit-state-s1" / "run-dir"), "value"]) == 1
    assert list(outside.iterdir()) == []


def test_lexical_host_writes_through_link_with_hidden_parent(
    tmp_path: Path, lexical_state: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link target can hide a parent segment even when the writer receives only a plain directory name."""
    spelling, physical = lexical_state
    alias = tmp_path / "alias"
    lexical = tmp_path / "state"
    lexical.mkdir()
    realpath = os.path.realpath

    def collapse_target(path: Path, *, strict: bool = False) -> str:
        """Model native expansion of the alias target before realpath follows the nested link."""
        return realpath(spelling if Path(path) == alias else path, strict=strict)

    monkeypatch.setattr(os.path, "realpath", collapse_target)
    assert write_sentinel.main([str(alias / "state-1"), "new"]) == 0
    assert not (lexical / "state-1").exists()
    assert (physical / "state-1").read_bytes() == b"new\n"


def test_lexical_host_refuses_parent_segment_after_regular_file(
    tmp_path: Path, lexical_host: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """``file/../name`` stays untraversable when the host would collapse it onto ``name``."""
    (tmp_path / "marker").write_bytes(b"marker\n")
    (tmp_path / "result").write_bytes(b"keep\n")
    with pytest.raises(NotADirectoryError):
        _sentinel_io.physical_path(tmp_path / "marker" / ".." / "result")
    assert write_sentinel.main([f"{tmp_path}/marker/../result", "new"]) == 1
    assert "cannot write sentinel" in capsys.readouterr().err
    assert (tmp_path / "result").read_bytes() == b"keep\n"


@needs_symlink
@pytest.mark.parametrize(
    ("target", "expected"),
    [
        pytest.param(os.path.join("absent", "..", "rule.md"), None, id="missing-component-in-target"),
        pytest.param(os.path.join("sub", "..", "rule.md"), "rule.md", id="existing-component-in-target"),
        pytest.param(os.path.join("hop", "..", "rule.md"), os.path.join("deep", "rule.md"), id="link-inside-target"),
    ],
)
def test_lexical_host_walks_parent_segment_inside_link_target(
    tmp_path: Path, lexical_host: None, target: str, expected: str | None
) -> None:
    """A ``..`` inside a link's own target text is applied after the components before it, never collapsed as text."""
    (tmp_path / "rule.md").write_text("top\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "deep" / "inner").mkdir(parents=True)
    (tmp_path / "deep" / "rule.md").write_text("deep\n", encoding="utf-8")
    (tmp_path / "hop").symlink_to(tmp_path / "deep" / "inner", target_is_directory=True)
    (tmp_path / "link.md").symlink_to(target)
    if expected is None:
        with pytest.raises(FileNotFoundError):
            _sentinel_io.physical_path(tmp_path / "link.md")
    else:
        assert _sentinel_io.physical_path(tmp_path / "link.md") == (tmp_path / expected).resolve()


@needs_symlink
def test_lexical_host_reports_link_loop(tmp_path: Path, lexical_host: None) -> None:
    """Links that lead back to each other end in ``ELOOP``, never an endless walk."""
    (tmp_path / "a").symlink_to(tmp_path / "b")
    (tmp_path / "b").symlink_to(tmp_path / "a")
    with pytest.raises(OSError, match=re.escape(os.strerror(errno.ELOOP))) as raised:
        _sentinel_io.physical_path(tmp_path / "a")
    assert raised.value.errno == errno.ELOOP


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        pytest.param(r"\\?\C:\Users\x\state", r"C:\Users\x\state", id="drive"),
        pytest.param(r"\\?\UNC\server\share\state", r"\\server\share\state", id="unc"),
        pytest.param(r"..\state", r"..\state", id="relative-untouched"),
        pytest.param("/home/x/state", "/home/x/state", id="posix-untouched"),
    ],
)
def test_link_target_drops_windows_device_prefix(monkeypatch: pytest.MonkeyPatch, reported: str, expected: str) -> None:
    """Native Windows reports an absolute link target as ``\\\\?\\C:\\...``; the walk must start at ``C:\\`` instead."""
    monkeypatch.setattr(_sentinel_io.os, "readlink", lambda link: reported)
    assert _sentinel_io._link_target(Path("link")) == expected


@needs_symlink
@pytest.mark.parametrize(
    "spelling",
    [
        pytest.param(("link", "..", "state"), id="parent-after-link"),
        pytest.param(("physical", "child", "..", "state"), id="parent-after-directory"),
        pytest.param(("link", "..", "..", "physical", "state"), id="two-parents"),
    ],
)
def test_walk_reaches_physical_state_directory(tmp_path: Path, spelling: tuple[str, ...]) -> None:
    """Every spelling reaches the fixture's state directory, including through Bash where available."""
    _, physical = _linked_state(tmp_path)
    path = tmp_path.joinpath(*spelling)
    expected = physical.resolve()
    assert _sentinel_io._walk_physical(path) == expected
    assert _sentinel_io.physical_path(path) == expected
    _check_bash_directory(tmp_path, "/".join(spelling), expected)


def _check_bash_directory(root: Path, spelling: str, expected: Path) -> None:
    """Pass the relative spelling intact so Windows argument conversion cannot simplify it before Bash sees it."""
    if BASH:
        result = subprocess.check_output(
            [BASH, "-c", 'cd -P -- "$1" && pwd -P', "bash", spelling], cwd=root, timeout=30
        )
        assert Path(msys_to_native(result.decode("utf-8").rstrip("\r\n"), os.name == "nt")) == expected


def test_staging_name_fits_previous_mkstemp_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A 241-byte POSIX basename still fits alongside the original 14-byte staging overhead."""
    target = tmp_path / ("x" * (32 if os.name == "nt" else 241))
    target.write_bytes(b"old")
    replace = os.replace

    def check_length(source: str, destination: Path) -> None:
        """Check the same name budget on Windows without requiring long-path support."""
        assert len(Path(source).name) <= len(target.name) + 14
        replace(source, destination)

    monkeypatch.setattr(os, "replace", check_length)
    _sentinel_io.write_private_bytes(target, b"new")
    assert target.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    ("windows_denial", "expected_attempts"),
    [
        pytest.param(True, _sentinel_io._STAGING_ATTEMPTS, id="windows-retries-a-bounded-number-of-names"),
        pytest.param(False, 1, id="posix-stops-at-first-denial"),
    ],
)
def test_denied_staging_create_stops_after_bounded_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows_denial: bool, expected_attempts: int
) -> None:
    """A directory that refuses every create ends the write with ``PermissionError``, never an endless retry.

    Native Windows reports a directory sitting at the chosen name as access denied, so another name is worth a try
    there. ``tempfile.mkstemp`` on Python 3.10-3.12 retried that up to ``os.TMP_MAX`` (2**31 - 1) times on Windows,
    which hung the writer; the counter below fails fast instead of hanging if that ever comes back.
    """
    attempts: list[str] = []
    real_open = os.open

    def refuse_staging(path: str, flags: int, *args: object, **kwargs: object) -> int:
        """Deny creating any staging file beside the sentinel, as a read-only directory would."""
        if flags & os.O_CREAT and Path(path).name.startswith(".state-1."):
            attempts.append(path)
            if len(attempts) > 1000:
                raise RuntimeError("staging create retried without bound")
            raise PermissionError(errno.EACCES, "access denied", path)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(_sentinel_io, "_DENIAL_MAY_BE_NAME_CLASH", windows_denial)
    monkeypatch.setattr(os, "open", refuse_staging)
    target = tmp_path / "state-1"
    target.write_text("old\n", encoding="utf-8")
    with pytest.raises(PermissionError, match="access denied"):
        _sentinel_io.write_private_bytes(target, b"new\n")
    assert len(attempts) == expected_attempts
    assert len(set(attempts)) == expected_attempts, "every retry must use a fresh name"
    assert not target.exists(), "a failed write leaves no stale value behind"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "planted",
    [
        pytest.param("symlink", id="symlink", marks=needs_symlink),
        pytest.param("hardlink", id="hard-link", marks=pytest.mark.skipif(not hasattr(os, "link"), reason="links")),
        pytest.param("fifo", id="named-pipe", marks=needs_fifo),
    ],
)
@pytest.mark.parametrize("options", [pytest.param([], id="replace"), pytest.param(["--append"], id="append")])
def test_command_output_never_written_through_planted_entry(tmp_path: Path, planted: str, options: list[str]) -> None:
    """``cmd | write_sentinel.py FILE -`` stores a command's output in place of a planted link, hard link or pipe.

    A shell redirect would write through the link, truncate the other name of the hard link, or block on the pipe.
    """
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"keep\n")
    target = tmp_path / "pr.diff"
    if planted == "symlink":
        target.symlink_to(victim)
    elif planted == "hardlink":
        os.link(victim, target)
    else:
        os.mkfifo(target)
    output = b"diff --git a/x b/x\n+line\n"
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *options, str(target), "-"],
        input=output,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    prior = b"keep\n" if planted == "hardlink" and options == ["--append"] else b""
    assert target.read_bytes() == prior + output
    assert not target.is_symlink()
    assert victim.read_bytes() == b"keep\n"


@pytest.mark.skipif(BASH is None, reason="the documented recipe runs in Bash")
@pytest.mark.parametrize(
    ("producer_status", "expected_status"),
    [pytest.param(0, 0, id="producer-succeeds"), pytest.param(3, 3, id="producer-failure-kept")],
)
def test_pipefail_recipe_keeps_producer_status(tmp_path: Path, producer_status: int, expected_status: int) -> None:
    """The documented ``( set -o pipefail; cmd | write_sentinel.py FILE - )`` form reports the producer's own exit.

    A bare pipe would report only the writer's status, so a failed command would pass for a successful one.
    """
    block = '( set -o pipefail; { printf "partial\\n"; exit "$STATUS"; } | "$PY" -I "$WRITER" out.log - )'
    env = {**os.environ, "PY": bash_path(sys.executable), "WRITER": bash_path(SCRIPT), "STATUS": str(producer_status)}
    result = subprocess.run([BASH, "-c", block], cwd=tmp_path, env=env, capture_output=True, check=False, timeout=60)
    assert result.returncode == expected_status, result.stderr
    assert (tmp_path / "out.log").read_bytes() == b"partial\n"


def test_remove_deletes_every_named_entry(tmp_path: Path) -> None:
    """``--remove`` takes several paths and, like ``rm -f``, treats an absent one as already removed."""
    first, second = tmp_path / "state-1", tmp_path / "state-2"
    first.write_text("a\n", encoding="utf-8")
    second.write_text("b\n", encoding="utf-8")
    result = _run("--remove", str(first), str(tmp_path / "absent"), str(second))
    assert result.returncode == 0, result.stderr
    assert list(tmp_path.iterdir()) == []


def test_remove_reports_blocked_entry_and_removes_the_rest(tmp_path: Path) -> None:
    """A directory at one name blocks that name only: the block exits 1 and every other entry is still removed."""
    blocked, removable = tmp_path / "state-1", tmp_path / "state-2"
    blocked.mkdir()
    removable.write_text("b\n", encoding="utf-8")
    result = _run("--remove", str(blocked), str(removable))
    assert result.returncode == 1
    assert "! BLOCKED" in result.stderr
    assert blocked.is_dir()
    assert not removable.exists()


@needs_symlink
def test_remove_never_deletes_link_target(tmp_path: Path) -> None:
    """Removing a sentinel that is a link deletes the link, never the file it names."""
    victim = tmp_path / "victim.txt"
    victim.write_text("keep\n", encoding="utf-8")
    target = tmp_path / "state-1"
    target.symlink_to(victim)
    assert _run("--remove", str(target)).returncode == 0
    assert not os.path.lexists(target)
    assert victim.read_text(encoding="utf-8") == "keep\n"


def test_remove_without_path_is_usage_error(tmp_path: Path) -> None:
    """``--remove`` alone names nothing to remove: it exits 2 and never writes a file named ``--remove``."""
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--remove"], cwd=tmp_path, capture_output=True, check=False, timeout=30
    )
    assert result.returncode == 2
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("path", [pytest.param("", id="empty"), pytest.param("   ", id="blank")])
def test_remove_refuses_empty_path(tmp_path: Path, path: str) -> None:
    """A path that expanded to nothing is a usage error, and the other named entry is left alone."""
    keep = tmp_path / "state-1"
    keep.write_text("a\n", encoding="utf-8")
    assert _run("--remove", str(keep), path).returncode == 2
    assert keep.read_text(encoding="utf-8") == "a\n"


def test_double_dash_before_remove_keeps_it_data(tmp_path: Path) -> None:
    """``-- --remove VALUE`` writes VALUE to a file named ``--remove``: a leading ``--`` still makes every operand
    data."""
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--", "--remove", "x"], cwd=tmp_path, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "--remove").read_bytes() == b"x\n"
