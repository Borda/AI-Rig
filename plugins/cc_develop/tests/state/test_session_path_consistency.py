"""Shell blocks and Python helpers must name the same session files and refuse the same unusable directories.

A shell block builds ``${TMPDIR:-/tmp}/<name>-${CSID}`` verbatim, so a Python helper that spells the identifier
differently reads or writes another session's file, and a helper that resolves a directory more leniently than the
kernel names a file the shell cannot open.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest import mock

import dev_invocation_input
import dev_issue_fetch_wrap
import dev_parse_args
import dev_run_dir
import dev_setup_worktree_wrap
import parse_target_qname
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


#: Each script that writes session files: its command, and the base names and values one run records.
_WRITERS = [
    pytest.param(
        lambda: dev_parse_args.main(["--skill", "fix", "--write-files", "--team --no-challenge --repo o/r a.py"]),
        {
            "dev-fix-team": "true",
            "dev-team-mode": "true",
            "dev-fix-no-challenge": "false",
            "dev-fix-challenge-enabled": "false",
            "dev-upstream": "o/r",
            "dev-fix-clean-args": "a.py",
            "dev-fix-worktree-slug": "",
        },
        id="flags",
    ),
    pytest.param(
        lambda: dev_parse_args.main(["--skill", "review", "--write-files", "42"]),
        {"dev-review-pr-number": "42"},
        id="derived-value",
    ),
    pytest.param(
        lambda: dev_issue_fetch_wrap.main(["wrap", "fix", "5"]),
        {"dev-issue-body": "body", "dev-fix-issue-body": "body"},
        id="issue-body",
    ),
    pytest.param(
        lambda: dev_setup_worktree_wrap.main(["wrap", "refactor"]),
        {"dev-refactor-team-ts": "stamp", "dev-refactor-run-dir": "run/dir"},
        id="team-run",
    ),
    pytest.param(
        lambda: parse_target_qname.main(["--query-kind", "blast", "--", "pkg.mod::f"]),
        {
            "dev-fix-codemap-query-kind": "blast",
            "dev-fix-target-module": "pkg.mod",
            "dev-fix-target-fn": "f",
            "dev-fix-target-qualified": "pkg.mod::f",
        },
        id="target-name",
    ),
]


@mock.patch.object(dev_issue_fetch_wrap, "_fence", autospec=True, side_effect=lambda body: body)
@mock.patch.object(dev_issue_fetch_wrap, "_fetch", autospec=True, return_value=("body", 0))
@mock.patch.object(dev_setup_worktree_wrap, "_run_setup", autospec=True, return_value="stamp\nrun/dir")
class TestWritersAndReadersNameOneFile:
    """Every script that writes session files names them the way their readers do."""

    @pytest.mark.parametrize(("write", "expected"), _WRITERS)
    def test_unsafe_identifier_reaches_the_python_reader(
        self,
        mock_setup: mock.MagicMock,
        mock_fetch: mock.MagicMock,
        mock_fence: mock.MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        write: Callable[[], int],
        expected: dict[str, str],
    ) -> None:
        """An identifier with a path separator names files beside the others, and ``read_sentinel`` finds each value.

        Used raw, ``a/../b`` names a file in another directory, while the reader strips it and looks for ``<name>-ab``.
        """
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        monkeypatch.setenv("CSID", "a/../b")

        code = write()

        assert (code, {name: dev_run_dir.read_sentinel(name) for name in expected}) == (0, expected)
        assert all(path.name.endswith("-ab") for path in tmp_path.iterdir())

    @pytest.mark.parametrize(("write", "expected"), _WRITERS)
    @pytest.mark.parametrize(
        "csid",
        [
            pytest.param("run.1", id="dot"),
            pytest.param("a..b", id="double-dot"),
            pytest.param("0b1c-4d5e", id="host-session"),
        ],
    )
    def test_accepted_identifier_keeps_the_shell_spelling(
        self,
        mock_setup: mock.MagicMock,
        mock_fetch: mock.MagicMock,
        mock_fence: mock.MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        csid: str,
        write: Callable[[], int],
        expected: dict[str, str],
    ) -> None:
        """An identifier the skills accept names ``<name>-<csid>``, the file a shell block opens."""
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        monkeypatch.setenv("CSID", csid)

        code = write()

        read_back = {name: (tmp_path / f"{name}-{csid}").read_bytes() for name in expected}
        assert (code, read_back) == (0, {name: f"{value}\n".encode() for name, value in expected.items()})

    @pytest.mark.parametrize(
        ("csid", "code"),
        [
            pytest.param("run.1", 0, id="spelled-alike"),
            pytest.param("a/../b", 1, id="path-separator"),
            pytest.param("a b", 1, id="space"),
        ],
    )
    def test_skill_start_admits_only_identifiers_spelled_alike(
        self,
        mock_setup: mock.MagicMock,
        mock_fetch: mock.MagicMock,
        mock_fence: mock.MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        csid: str,
        code: int,
    ) -> None:
        """The first command of a skill stops for an identifier that Python would strip.

        A shell block writes ``${CSID}`` as it is, so past this check both sides always name the same file.
        """
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        monkeypatch.setenv("CSID", csid)

        assert dev_invocation_input.main(["init", "fix"]) == code
        assert (dev_run_dir.sentinel_path("x").name == f"x-{csid}") == (code == 0)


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
