"""Verify literal bootstrap rendering and owning-install validation."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import render_plugin_root
from render_plugin_root import (
    main,
    render_document,
    render_file,
    serialize_root,
    slice_after,
    slice_between,
    slice_from,
)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            'python "${CLAUDE_PLUGIN_ROOT}/bin/run.py"', 'python "/space dir/$a`b\\c"d/bin/run.py"', id="double"
        ),
        pytest.param(
            "python '${CLAUDE_PLUGIN_ROOT}/bin/run.py'", "python '/space dir/$a`b\\c\"d/bin/run.py'", id="single"
        ),
    ],
)
def test_root_shell_roundtrip(source: str, expected: str) -> None:
    """Rendered arguments evaluate to literal path data without expanding dollars or backticks."""
    root = '/space dir/$a`b\\c"d'
    rendered = render_document(source, root)
    command = rendered.replace("python ", "printf '%s' ", 1)
    result = subprocess.run([shutil.which("bash") or "bash", "-c", command], capture_output=True, check=True)
    assert result.stdout.decode() == root + "/bin/run.py"
    assert render_document(expected, root) == expected


def test_single_quote_is_literal_inside_single_quotes() -> None:
    """A path apostrophe closes and reopens a single-quoted operand safely."""
    assert render_document("'${CLAUDE_PLUGIN_ROOT}/bin/a.py'", "/a'b") == "'/a'\\''b/bin/a.py'"


def test_unquoted_root_is_one_shell_operand() -> None:
    """Whitespace in an unquoted token is protected without quoting the whole document."""
    assert render_document("python ${CLAUDE_PLUGIN_ROOT}/bin/a.py", "/a b") == "python '/a b'/bin/a.py"


def test_nested_substitution_restores_quote_context() -> None:
    """Inner command quoting does not inherit the outer capture's quotes."""
    source = 'X="$(python "${CLAUDE_PLUGIN_ROOT}/a.py")"\npython "${CLAUDE_PLUGIN_ROOT}/b.py"'
    expected = 'X="$(python "/a\\$b/a.py")"\npython "/a\\$b/b.py"'
    assert render_document(source, "/a$b") == expected


def test_comment_apostrophe_does_not_change_shell_context() -> None:
    """A possessive word in a comment cannot alter escaping on the next command."""
    source = '# plugin\'s helper\npython "${CLAUDE_PLUGIN_ROOT}/a.py"'
    assert render_document(source, '/a"$b') == '# plugin\'s helper\npython "/a\\"\\$b/a.py"'


def test_backtick_substitution_tracks_inner_quote() -> None:
    """Legacy captures render the token according to the nested command's own quotes."""
    source = 'X="`python "${CLAUDE_PLUGIN_ROOT}/a.py"`"'
    assert render_document(source, "/a$b") == 'X="`python "/a\\$b/a.py"`"'


def test_markdown_fence_does_not_open_backtick_substitution() -> None:
    """Fence delimiters reset lexical context instead of acting as shell backticks."""
    source = '```bash\nX="`python "${CLAUDE_PLUGIN_ROOT}/a.py"`"\n```\n'
    expected = '```bash\nX="`python "/a\\$b/a.py"`"\n```\n'
    assert render_document(source, "/a$b") == expected


@pytest.mark.parametrize(
    ("root", "expected"),
    [
        pytest.param(r"C:\Users\A B\plugin", "C:/Users/A B/plugin", id="drive"),
        pytest.param(r"\\server\share\A B", "//server/share/A B", id="unc"),
    ],
)
def test_windows_paths_preserve_absolute_coordinates(root: str, expected: str) -> None:
    """Windows paths serialize independently of the machine running the renderer."""
    assert serialize_root(root) == expected
    assert render_document('"${CLAUDE_PLUGIN_ROOT}/bin/a.py"', root) == f'"{expected}/bin/a.py"'


def _install(home: Path, version: str) -> Path:
    """Create a valid install with a Markdown fragment containing a bootstrap token."""
    root = home / ".claude/plugins/cache/borda-ai-rig/foundry" / version
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin/plugin.json").write_text('{"name":"foundry"}', encoding="utf-8")
    (root / "bin").mkdir()
    (root / "bin/resolve_plugin_root.py").write_text("# resolver\n", encoding="utf-8")
    (root / "mode.md").write_bytes(b'python "${CLAUDE_PLUGIN_ROOT}/bin/a.py"\r\n')
    return root


def test_render_file_uses_validated_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The selected owning install renders only its literal bootstrap token and preserves CRLF."""
    root = _install(tmp_path, "1.0.0")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert render_file(root / "mode.md") == f'python "{root.as_posix()}/bin/a.py"\r\n'.encode()


def test_render_file_rejects_mixed_install_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An old loaded document cannot silently bootstrap the newer selected version."""
    old = _install(tmp_path, "1.0.0")
    active = _install(tmp_path, "2.0.0")
    registry = tmp_path / ".claude/plugins/installed_plugins.json"
    registry.write_text(
        json.dumps(
            {
                "plugins": {
                    "foundry@borda-ai-rig": [
                        {"installPath": str(active), "installedAt": "2026-01-01T00:00:00Z"},
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    with pytest.raises(ValueError, match="selected plugin install"):
        render_file(old / "mode.md")


def test_no_token_file_is_byte_identical(tmp_path: Path) -> None:
    """Legacy documents without bootstrap tokens need no root selection or decoding."""
    path = tmp_path / "legacy.md"
    path.write_bytes(b"raw\xff\r\n")
    assert render_file(path) == b"raw\xff\r\n"


_SCRIPT = Path(render_plugin_root.__file__)
_DOCUMENT = b"head\n### A:\nbody a\n### B:\nbody b\n### C:\ntail\n"


def _run_cli(*arguments: str) -> subprocess.CompletedProcess[bytes]:
    """Run the real script in isolated mode so exit codes and streams are the ones a skill block sees."""
    return subprocess.run([sys.executable, "-I", str(_SCRIPT), *arguments], capture_output=True, check=False)


class TestLineSelectors:
    """Each selector cuts the rendered document by literal line anchors without changing kept bytes."""

    def test_between_stops_before_end_anchor(self) -> None:
        """Lines run from the start anchor up to, not including, the next end anchor line."""
        assert slice_between(_DOCUMENT, "### A:", "### C:") == b"### A:\nbody a\n### B:\nbody b\n"

    def test_between_ignores_end_anchor_before_start(self) -> None:
        """An end-anchor line above the start line cannot close the range early."""
        document = b"### B:\n### A:\nbody\n### B:\nrest\n"
        assert slice_between(document, "### A:", "### B:") == b"### A:\nbody\n"

    def test_from_keeps_start_through_end_of_file(self) -> None:
        """The range runs from the first line starting with the anchor to the end, last line included."""
        assert slice_from(_DOCUMENT, "### B:") == b"### B:\nbody b\n### C:\ntail\n"

    def test_after_drops_through_equal_line(self) -> None:
        """Everything through the first line equal to the anchor is dropped, that line included."""
        assert (
            slice_after(b"<objective>\nx\n</objective>\nrest\n</objective>\n", "</objective>")
            == b"rest\n</objective>\n"
        )

    def test_after_requires_whole_line_match(self) -> None:
        """A line that only starts with the anchor text is not the anchor."""
        with pytest.raises(ValueError, match="anchor not found"):
            slice_after(b"</objective >\nrest\n", "</objective>")

    def test_after_ignores_trailing_cr_and_keeps_crlf_bytes(self) -> None:
        """A CRLF document matches the anchor and its kept lines keep their CRLF endings."""
        assert slice_after(b"a\r\n</objective>\r\nb\r\nc\r\n", "</objective>") == b"b\r\nc\r\n"

    def test_unterminated_last_line_passes_through(self) -> None:
        """A final line without a newline is kept as is, with no newline added."""
        assert slice_from(b"a\nb\nc", "b") == b"b\nc"

    @pytest.mark.parametrize("separator", ["\u2028", "\x85", "\x0c"])
    def test_split_is_lf_only(self, separator: str) -> None:
        """A character that str.splitlines splits on never starts a new line, so an anchor after it is not matched."""
        document = f"### A:\nx{separator}### B:\nstill A\n### B:\nlast\n".encode()
        expected = f"### A:\nx{separator}### B:\nstill A\n".encode()
        assert slice_between(document, "### A:", "### B:") == expected

    def test_kept_lines_pass_through_byte_for_byte(self) -> None:
        """Bytes that are not valid UTF-8 survive a slice unchanged."""
        assert slice_from(b"x\n### A:\n\xff\xfe\r\n", "### A:") == b"### A:\n\xff\xfe\r\n"

    @pytest.mark.parametrize(
        ("call", "missing"),
        [
            pytest.param(lambda: slice_between(_DOCUMENT, "### Z:", "### C:"), "### Z:", id="between-start"),
            pytest.param(lambda: slice_between(_DOCUMENT, "### A:", "### Z:"), "### Z:", id="between-end"),
            pytest.param(lambda: slice_between(_DOCUMENT, "### C:", "### A:"), "### A:", id="between-end-before-start"),
            pytest.param(lambda: slice_from(_DOCUMENT, "### Z:"), "### Z:", id="from"),
            pytest.param(lambda: slice_after(_DOCUMENT, "### Z:"), "### Z:", id="after"),
        ],
    )
    def test_missing_anchor_names_it(self, call: Callable[[], bytes], missing: str) -> None:
        """A missing anchor raises with the anchor's text, so the CLI can report which heading drifted."""
        with pytest.raises(ValueError, match="anchor not found") as raised:
            call()
        assert missing in str(raised.value)


class TestSelectorCli:
    """The script keeps its exit-code contract: 0 success, 1 failed load, 2 usage error, empty stdout on failure."""

    @pytest.fixture
    def document(self, tmp_path: Path) -> Path:
        """Write a token-free document, which needs no plugin install to render."""
        path = tmp_path / "doc.md"
        path.write_bytes(_DOCUMENT)
        return path

    def test_no_selector_output_is_unchanged(self, document: Path) -> None:
        """Without a selector the document passes through byte for byte, as before the selectors existed."""
        done = _run_cli(str(document))
        assert (done.returncode, done.stdout) == (0, _DOCUMENT)

    @pytest.mark.parametrize(
        ("selector", "expected"),
        [
            pytest.param(["--between", "### A:", "### C:"], b"### A:\nbody a\n### B:\nbody b\n", id="between"),
            pytest.param(["--from", "### C:"], b"### C:\ntail\n", id="from"),
            pytest.param(["--after", "### B:"], b"body b\n### C:\ntail\n", id="after"),
        ],
    )
    def test_selector_prints_the_cut(self, document: Path, selector: list[str], expected: bytes) -> None:
        """Each selector prints its cut and exits 0."""
        done = _run_cli(str(document), *selector)
        assert (done.returncode, done.stdout) == (0, expected)

    @pytest.mark.parametrize(
        "selector",
        [
            pytest.param(["--between", "### Z:", "### C:"], id="between-start"),
            pytest.param(["--between", "### A:", "### Z:"], id="between-end"),
            pytest.param(["--from", "### Z:"], id="from"),
            pytest.param(["--after", "### Z:"], id="after"),
        ],
    )
    def test_missing_anchor_exits_one_with_empty_stdout(self, document: Path, selector: list[str]) -> None:
        """A drifted heading fails the load instead of printing a shortened or over-long document."""
        done = _run_cli(str(document), *selector)
        assert done.returncode == 1
        assert done.stdout == b""
        assert done.stderr.decode().startswith("render_plugin_root: anchor not found: ")

    @pytest.mark.parametrize(
        "selector",
        [
            pytest.param(["--from", "### A:", "--after", "### B:"], id="two-selectors"),
            pytest.param(["--from", "### A:", "--from", "### B:"], id="same-selector-twice"),
            pytest.param(["--between", "### A:", "### B:", "--between", "### A:", "### B:"], id="between-twice"),
            pytest.param(["--between", "### A:"], id="between-arity"),
            pytest.param(["--from", ""], id="empty-anchor"),
        ],
    )
    def test_usage_error_exits_two_with_empty_stdout(self, document: Path, selector: list[str]) -> None:
        """Combining selectors, a wrong arity or an empty anchor is a usage error that prints nothing."""
        done = _run_cli(str(document), *selector)
        assert done.returncode == 2
        assert done.stdout == b""

    def test_unreadable_document_still_exits_one(self, tmp_path: Path) -> None:
        """The existing failure path keeps its exit code when a selector is given."""
        done = _run_cli(str(tmp_path / "missing.md"), "--from", "### A:")
        assert (done.returncode, done.stdout) == (1, b"")


class TestSelectorOnRenderedText:
    """Selectors cut the document after the bootstrap token is rendered, never the raw text."""

    @pytest.fixture
    def sliced_install(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """Install a plugin whose document names the bootstrap token, and make it the selected one."""
        root = _install(tmp_path, "1.0.0")
        (root / "slice.md").write_bytes(b'keep\r\nrun "${CLAUDE_PLUGIN_ROOT}/bin/a.py"\r\nafter\r\n')
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
        return root

    def test_after_matches_the_rendered_line(
        self, sliced_install: Path, capsysbinary: pytest.CaptureFixture[bytes]
    ) -> None:
        """An anchor spelled with the installed root matches, and CRLF endings of kept lines survive."""
        rendered_line = f'run "{sliced_install.as_posix()}/bin/a.py"'
        assert main([str(sliced_install / "slice.md"), "--after", rendered_line]) == 0
        assert capsysbinary.readouterr().out == b"after\r\n"

    def test_raw_token_anchor_is_not_found(
        self, sliced_install: Path, capsysbinary: pytest.CaptureFixture[bytes]
    ) -> None:
        """An anchor spelled with the raw token matches nothing, so slicing never sees the unrendered text."""
        assert main([str(sliced_install / "slice.md"), "--from", 'run "${CLAUDE_PLUGIN_ROOT}']) == 1
        assert capsysbinary.readouterr().out == b""
