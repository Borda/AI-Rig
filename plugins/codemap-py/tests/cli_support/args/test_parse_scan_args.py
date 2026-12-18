"""Tests for ``bin/parse_scan_args.py`` — flag extraction from $ARGUMENTS strings."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest import mock

import pytest
import setup_scan_env
from parse_scan_args import main, validate_scan_args
from parse_scan_args import parse_scan_args as parse


class TestParseScanArgs:
    """Extract the ``--root`` and ``--incremental`` flags from an ``$ARGUMENTS`` string into unquoted tokens.

    All three quoting styles are stripped and the root value is returned raw; the output order is fixed (``--root``
    first, then ``--incremental``); unrecognised or empty input yields no tokens; and the root option is found even
    after unrelated leading tokens.
    """

    @pytest.mark.parametrize(
        ("arguments", "expected"),
        [
            pytest.param("--root /abs/path", ["--root", "/abs/path"], id="root-unquoted"),
            pytest.param("--root '/abs/path'", ["--root", "/abs/path"], id="root-single-quoted"),
            pytest.param('--root "/abs/path"', ["--root", "/abs/path"], id="root-double-quoted"),
            pytest.param(
                "--root '/abs path/with spaces'", ["--root", "/abs path/with spaces"], id="root-single-quoted-spaces"
            ),
            pytest.param(
                '--root "/abs path/with spaces"', ["--root", "/abs path/with spaces"], id="root-double-quoted-spaces"
            ),
            pytest.param(
                "--root '/path/with$dollar'", ["--root", "/path/with$dollar"], id="root-special-chars-returned-raw"
            ),
            pytest.param("--incremental", ["--incremental"], id="incremental-alone"),
            pytest.param(
                "--root /abs/path --incremental", ["--root", "/abs/path", "--incremental"], id="root-then-incremental"
            ),
            # Output order is fixed: ``--root`` first, then ``--incremental``.
            pytest.param(
                "--incremental --root /tmp/x", ["--root", "/tmp/x", "--incremental"], id="incremental-then-root"
            ),
            pytest.param(
                "--root '/p with space' --incremental",
                ["--root", "/p with space", "--incremental"],
                id="both-with-quoted-root-containing-space",
            ),
            pytest.param("", [], id="empty-string"),
            pytest.param("--unknown foo --other bar", [], id="no-recognised-flags"),
            pytest.param("   ", [], id="only-whitespace"),
            pytest.param("prefix-noise --root /abs/path", ["--root", "/abs/path"], id="leading-noise"),
            pytest.param("--root .", [], id="root-dot-means-default-root"),
            pytest.param("--root ./ --incremental", ["--incremental"], id="root-dot-slash-means-default-root"),
            pytest.param('--root ".\u00a0pkg"', ["--root", ".\u00a0pkg"], id="quoted-nonbreaking-space"),
            pytest.param(r'--root "C:\project files\src"', ["--root", r"C:\project files\src"], id="windows-root"),
        ],
    )
    def test_returns_unquoted_tokens(self, arguments: str, expected: list[str]) -> None:
        """Recognised flags come back as unquoted tokens in fixed order."""
        assert parse(arguments) == expected

    @pytest.mark.parametrize(
        "arguments",
        [
            '--root ."src',
            "--root .\u00a0pkg",
            "--root . pkg",
            "--root /abs/path trailing-noise",
            "--root . --root src",
            "--root . --incremental pkg",
        ],
    )
    def test_incomplete_root_rejected_before_output(self, arguments: str, capsys) -> None:
        """Setup, token extraction and reporting all refuse a partial root."""
        assert validate_scan_args(arguments) is not None
        with pytest.raises(
            ValueError,
            match=r"^(No closing quotation|unexpected argument after --root|--root may only be specified once)$",
        ):
            parse(arguments)
        assert main([arguments, "--print-root"]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith("! ")


class TestNamelessRoot:
    """The scanner names its index after the root's last component, so every output must agree on that root."""

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param(['--root ""'], id="empty-shell-word"),
            pytest.param(["--root '' --incremental", "--print-root"], id="empty-report-root"),
            pytest.param(["--root", ""], id="empty-separate-argument"),
        ],
    )
    def test_empty_root_rejected_before_output(self, capsys, argv: list[str]) -> None:
        """An explicit empty root must never select the default scan scope."""
        assert main(argv) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "--root requires a value" in captured.err

    @pytest.mark.parametrize("arguments", ['--root=""', "--root=src"])
    def test_equals_root_rejected_before_output(self, capsys, arguments: str) -> None:
        """An unsupported root spelling must report the validator error instead of printing the git root."""
        assert main([arguments, "--print-root"]) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == f"{validate_scan_args(arguments)}\n"

    def test_empty_root_preserves_token_file(self, tmp_path: Path, capsys) -> None:
        """Reject empty roots before opening the NUL-delimited output."""
        target = tmp_path / "scan-args"
        target.write_bytes(b"prior")
        assert main(['--root ""', "--nul-output", str(target)]) == 1
        assert target.read_bytes() == b"prior"
        assert "--root requires a value" in capsys.readouterr().err

    @pytest.mark.parametrize("root", [".", "./"])
    def test_dot_root_prints_default_root(self, capsys: pytest.CaptureFixture[str], root: str) -> None:
        """``--root .`` is the default root for the report too, matching the scanner that no longer receives it."""
        assert main([f"--root {root}", "--print-root"]) == 0
        assert capsys.readouterr().out == ".\n"

    @pytest.mark.parametrize("root", ["README.md/..", "missing/..", "README.md/../sub/.."])
    def test_untraversable_parent_root_stops_before_output(self, tmp_path, monkeypatch, capsys, root) -> None:
        """A parent component cannot erase an invalid directory from the requested scan scope."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "README.md").touch()
        (tmp_path / "sub").mkdir()
        arguments = f"--root {root}"
        assert main([arguments, "--print-root"]) == 1
        captured = capsys.readouterr()
        assert not captured.out
        assert root in captured.err
        assert root in validate_scan_args(arguments)

    @pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="requires POSIX search permissions")
    def test_parent_root_requires_search_permission(self, tmp_path, monkeypatch) -> None:
        """A directory must be searchable before traversing its parent."""
        monkeypatch.chdir(tmp_path)
        locked = tmp_path / "locked"
        locked.mkdir(mode=0)
        try:
            assert main(["--root locked/..", "--print-root"]) == 1
        finally:
            locked.chmod(0o700)

    def test_scan_tokens_follow_rejected_temp_fallback(self, tmp_path, monkeypatch) -> None:
        """Setup and argument parsing start with identical environments in separate processes."""
        monkeypatch.setenv("TEMP", str(tmp_path))
        monkeypatch.setenv("TMPDIR", "relative")
        monkeypatch.setattr(tempfile, "tempdir", None)
        target = setup_scan_env._resolve_tmpdir() / "scan-args"
        monkeypatch.setenv("TMPDIR", "relative")
        assert main(["--incremental", "--nul-output", str(target)]) == 0
        assert target.read_bytes() == b"--incremental\0"

    def test_scan_tokens_follow_setup_temp_directory(self, tmp_path, monkeypatch) -> None:
        """Without TMPDIR scan setup and the NUL writer use the same platform temp base."""
        monkeypatch.delenv("TMPDIR", raising=False)
        monkeypatch.setenv("TEMP", str(tmp_path))
        monkeypatch.setattr(tempfile, "tempdir", None)
        target = setup_scan_env._resolve_tmpdir() / "scan-args"
        assert target.parent.parent.resolve() == tmp_path.resolve()
        assert main(["--incremental", "--nul-output", str(target)]) == 0
        assert target.read_bytes() == b"--incremental\x00"

    def test_parent_root_is_forwarded_absolute(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A root ending in ``..`` reaches the scanner as the named directory it denotes, not as ``...json``."""
        (tmp_path / "project" / "sub").mkdir(parents=True)
        monkeypatch.chdir(tmp_path / "project" / "sub")

        tokens = parse("--root ..")

        assert tokens == ["--root", str((tmp_path / "project").resolve())]


class TestMain:
    """CLI entry point: the opaque ``$ARGUMENTS`` blob is parsed by the inner parser, not by argparse."""

    @pytest.mark.parametrize(
        ("argv", "expected_out"),
        [
            pytest.param(["--root /tmp/x --incremental"], "--root /tmp/x --incremental", id="with-arg"),
            pytest.param([""], "", id="with-empty-arg"),
            # Calling with no argv at all — must not crash; should print empty line.
            pytest.param([], "", id="with-no-args"),
            pytest.param(["--help"], "", id="leading-help-is-blob-not-flag"),
            pytest.param(
                ["--root /abs/proj --incremental"], "--root /abs/proj --incremental", id="blob-reaches-inner-parser"
            ),
            pytest.param(
                ["--root /abs/proj", "--unrecognised-outer"], "--root /abs/proj", id="unknown-outer-token-ignored"
            ),
        ],
    )
    def test_prints_inner_parsed_tokens(
        self, capsys: pytest.CaptureFixture[str], argv: list[str], expected_out: str
    ) -> None:
        """``main`` exits 0 and prints the tokens the inner parser extracted from the opaque blob argument.

        The blob feeds the inner parser rather than argparse, so a leading ``--help`` is blob content (empty output)
        rather than a flag, and an unrecognised OUTER flag is silently ignored (legacy strictness) instead of raising or
        exiting nonzero.
        """
        rc = main(argv)

        assert rc == 0
        assert capsys.readouterr().out.strip() == expected_out

    def test_help_exits_0(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Print help successfully when requested as an outer option.

        arg[0] is the opaque $ARGUMENTS blob, so ``-h``/``--help`` is only an argparse flag when it follows the blob
        (here an empty blob); a leading ``--help`` is treated as blob content, not a flag.
        """
        with pytest.raises(SystemExit) as exc:
            main(["", "--help"])

        assert exc.value.code == 0
        assert "usage" in capsys.readouterr().out.lower()


class TestNulOutput:
    """The ``--nul-output`` file holds NUL-delimited tokens and opens only a path that passed the TMPDIR check."""

    def test_skill_call_site_argv_writes_nul_tokens(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Exact SKILL.md argv shape (blob positional + outer ``--nul-output``) writes NUL tokens; no stdout, exit 0.

        This is the golden invocation scan-codebase makes; a drift in either the argv handling or the file format breaks
        the skill's shell read-back.
        """
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        args_file = tmp_path / "codemap-scan-args-nul"

        rc = main(["--root /abs/proj --incremental", "--nul-output", str(args_file)])

        assert rc == 0
        assert capsys.readouterr().out == ""
        assert args_file.read_bytes() == b"--root\x00/abs/proj\x00--incremental\x00"

    def test_directory_target_reports_error_instead_of_traceback(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A target inside TMPDIR that cannot be opened for writing exits 1 with a one-line stderr message.

        A directory planted at the expected sentinel name made the former bare ``open`` raise an uncaught
        ``IsADirectoryError``; the caller then saw a traceback rather than the documented non-zero exit.
        """
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        target = tmp_path / "codemap-scan-args-nul"
        target.mkdir()

        rc = main(["--root /abs/proj", "--nul-output", str(target)])

        assert rc == 1
        assert "cannot open --nul-output" in capsys.readouterr().err

    @pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="platform has no O_NOFOLLOW")
    @mock.patch.object(Path, "resolve", autospec=True, side_effect=lambda self, strict=False: self)
    def test_symlink_swapped_in_after_check_is_not_followed(
        self, mock_resolve, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A symlink at the checked path is refused at open time, leaving its target untouched.

        ``Path.resolve`` is pinned to the identity so the containment check passes on the unresolved path, which is
        exactly the state after an attacker swaps a symlink in between the check and the open. The open must then fail
        rather than write through the link into a file the caller never named.
        """
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        victim = tmp_path / "victim.txt"
        victim.write_text("keep")
        link = tmp_path / "codemap-scan-args-nul"
        link.symlink_to(victim)

        rc = main(["--root /abs/proj", "--nul-output", str(link)])

        assert rc == 1
        assert victim.read_text() == "keep"
        assert "cannot open --nul-output" in capsys.readouterr().err
