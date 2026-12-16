"""Shell blocks and Python helpers must name the same session files and refuse the same unusable directories.

A shell block builds ``${TMPDIR:-/tmp}/<name>-${CSID}`` verbatim, so a Python helper that spells the identifier
differently reads or writes another session's file, and a helper that resolves a directory more leniently than the
kernel names a file the shell cannot open.
"""

from __future__ import annotations

from pathlib import Path

import dev_invocation_input
import dev_run_dir
import pytest


class TestSentinelNameFollowsShellSpelling:
    """``sentinel_path`` uses every identifier the skills accept exactly as the shell writes it."""

    @pytest.mark.parametrize("csid", ["a..b", "run.1", "a-b_c", "..", "x"])
    def test_plain_identifier_is_used_verbatim(
        self, csid: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each identifier of the accepted ``[A-Za-z0-9._-]`` shape names ``<name>-<csid>``, ``..`` included.

        The identifier follows the ``<name>-`` prefix, so no path component can be a parent directory and nothing needs
        stripping; stripping would send ``a..b`` to the file of session ``ab``.
        """
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        monkeypatch.setenv("CSID", csid)

        assert dev_run_dir.sentinel_path("dev-x").name == f"dev-x-{csid}"

    def test_dotted_identifier_does_not_share_a_file_with_its_stripped_form(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Sessions ``a..b`` and ``ab`` keep separate sentinels, so one run never overwrites the other's value."""
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        monkeypatch.setenv("CSID", "a..b")
        dev_run_dir.write_sentinel("dev-x", "dotted")
        monkeypatch.setenv("CSID", "ab")
        dev_run_dir.write_sentinel("dev-x", "plain")
        monkeypatch.setenv("CSID", "a..b")

        assert dev_run_dir.read_sentinel("dev-x") == "dotted"

    def test_unsafe_identifier_stays_inside_sentinel_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An identifier with a path separator is still stripped, so the file stays beside the other sentinels."""
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        monkeypatch.setenv("CSID", "a/../b")

        assert dev_run_dir.sentinel_path("dev-x").parent == tmp_path


class TestInvocationInputDirectoryMatchesShell:
    """``--temp-dir`` with ``..`` resolves only where the kernel would let the shell follow it."""

    def test_missing_component_before_parent_reference_blocks_and_keeps_neighbour(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``<dir>/missing/..`` fails closed: no file is removed or created in ``<dir>`` and the exit is 1.

        Lenient resolution collapses it to ``<dir>``, replaces the file already there and reports success while the
        shell, which cannot traverse ``missing``, reads a path that does not exist.
        """
        monkeypatch.setenv("CSID", "abc")
        neighbour = tmp_path / "dev-fix-arguments-abc.txt"
        neighbour.write_text("keep", encoding="utf-8")

        code = dev_invocation_input.main(["init", "fix", "--temp-dir", f"{tmp_path}/missing/.."])

        assert (code, neighbour.read_text(encoding="utf-8"), "BLOCKED" in capsys.readouterr().out) == (1, "keep", True)

    def test_existing_component_before_parent_reference_resolves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``<dir>/sub/..`` with ``sub`` present names ``<dir>``, the directory the shell reaches too."""
        monkeypatch.setenv("CSID", "abc")
        (tmp_path / "sub").mkdir()

        code = dev_invocation_input.main(["init", "fix", "--temp-dir", f"{tmp_path}/sub/.."])

        assert (code, (tmp_path / "dev-fix-arguments-abc.txt").read_bytes()) == (0, b"")
