"""Every state write in the develop skill Markdown goes through the sentinel writer, never a shell redirect.

A redirect into a predictable session path follows a planted symlink, truncates a hard-linked file, blocks on a FIFO and
leaves the earlier value behind when the file is read-only. ``bin/write_sentinel.py`` replaces whatever sits at the path
instead, so the skills call it for each session state file and keep ``>`` for output the user asked for. The shell
fences are read line by line, so a reflow of prose cannot move a verdict.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from _develop_shell_redirects import (
    ShellBlock,
    fenced_shell_blocks,
    read_text,
    session_path_writes,
    write_redirects,
)

_PLUGIN = Path(__file__).resolve().parents[2]
_MARKDOWN = sorted((_PLUGIN / "skills").rglob("*.md"))
_MARKERS = ("TMPDIR", "CSID")
_RESOLVER_RE = re.compile(
    r'PLUGIN_ROOT=\$\(python -I "\$\{CLAUDE_PLUGIN_ROOT\}/bin/resolve_plugin_root\.py" --plugin-name develop\) \|\| exit \$\?'
)
# a block resolves ``$PLUGIN_ROOT`` itself, or names the ``${CLAUDE_PLUGIN_ROOT}`` token a loader renders
_WRITER_CALLS = (
    'python -I "$PLUGIN_ROOT/bin/write_sentinel.py"',
    'python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py"',
)


#: Runs a test once per skill Markdown file; the plugin-relative POSIX name makes a failure name the file.
_each_markdown = pytest.mark.parametrize(
    "path", [pytest.param(path, id=path.relative_to(_PLUGIN).as_posix()) for path in _MARKDOWN]
)


def _blocks(path: Path) -> list[ShellBlock]:
    """Return the fenced shell blocks of one Markdown file."""
    return fenced_shell_blocks(read_text(path))


def _calls_writer_unresolved(block: ShellBlock) -> bool:
    """Tell whether a block calls the writer through ``$PLUGIN_ROOT`` before any line resolves that variable."""
    before, call, _ = "\n".join(block.lines).partition("$PLUGIN_ROOT/bin/write_sentinel.py")
    return bool(call) and not _RESOLVER_RE.search(before)


class TestSessionPathsUseWriter:
    """No fenced block redirects into a path built from ``TMPDIR`` or ``CSID``."""

    @_each_markdown
    def test_no_redirect_writes_session_path(self, path: Path) -> None:
        """A ``>`` whose target is a session sentinel, or a variable holding one, is reported with its file line.

        The target follows a planted link or keeps a stale value; the writer is the one place that decides.
        """
        found = [
            f"{path.name}:{redirect.line}: {redirect.target}"
            for block in _blocks(path)
            for redirect in session_path_writes(block, _MARKERS)
        ]

        assert found == []

    def test_shipped_skills_call_writer(self) -> None:
        """The scan sees writer calls in the skills, so a parser regression cannot pass by finding nothing."""
        calls = sum(line.count("write_sentinel.py") for path in _MARKDOWN for b in _blocks(path) for line in b.lines)

        assert calls > 40


class TestWriterCallsResolvePluginRoot:
    """A block that calls the writer first resolves the plugin root in the same shell."""

    @_each_markdown
    def test_resolver_precedes_every_writer_call(self, path: Path) -> None:
        """Each block holding a writer call has the resolver line before the first call.

        Bash state does not carry between calls, so an unset ``$PLUGIN_ROOT`` would name ``/bin/write_sentinel.py``.
        """
        missing = [f"{path.name}:{block.first_line}" for block in _blocks(path) if _calls_writer_unresolved(block)]

        assert missing == []

    @_each_markdown
    def test_every_writer_call_uses_isolated_python_and_resolved_root(self, path: Path) -> None:
        """Each line naming the writer invokes it as ``python -I "$PLUGIN_ROOT/bin/write_sentinel.py"``.

        ``-I`` keeps a ``json.py`` or ``os.py`` in the working directory from shadowing the standard library.
        """
        lines = [
            f"{path.name}:{block.first_line + offset}"
            for block in _blocks(path)
            for offset, line in enumerate(block.lines)
            if "write_sentinel.py" in line
            and not line.lstrip().startswith("#")
            and not any(call in line for call in _WRITER_CALLS)
        ]

        assert lines == []


class TestRedirectReader:
    """The reader names write redirects and ignores everything that only looks like one."""

    @pytest.mark.parametrize(
        ("lines", "targets"),
        [
            pytest.param(('echo a > "$F"',), ['"$F"'], id="plain-redirect"),
            pytest.param(("echo a >| out",), ["out"], id="clobber-redirect"),
            pytest.param(("echo a >> log",), [], id="append-is-ledger"),
            pytest.param(("cmd 2>&1", "cmd >&2", "cmd >/dev/null"), [], id="fd-duplication-and-null"),
            pytest.param(('echo "a > b"', "echo 'x > y'"), [], id="quoted-arrow"),
            pytest.param(("echo a # > hidden",), [], id="comment"),
            pytest.param(("N=$((A > B))",), [], id="arithmetic-comparison"),
            pytest.param(("python - <<'PY'", "x = 1 > 0", "PY", "echo b > out"), ["out"], id="heredoc-body-skipped"),
            pytest.param(
                ('cmd > "${TMPDIR:-/tmp}/x-${CSID}" || exit 1',), ['"${TMPDIR:-/tmp}/x-${CSID}"'], id="braced"
            ),
        ],
    )
    def test_write_targets(self, lines: tuple[str, ...], targets: list[str]) -> None:
        """Only a redirect that creates or truncates a file yields its target word."""
        assert [r.target for r in write_redirects(ShellBlock(1, lines))] == targets

    def test_session_path_alias_taints_redirect(self) -> None:
        """A variable assigned from ``TMPDIR`` (directly or through another variable) taints its redirect."""
        block = ShellBlock(1, ('A="${TMPDIR:-/tmp}/x"', 'B="$A.next"', 'echo v > "$B"', "echo w > plain.txt"))

        assert [r.line for r in session_path_writes(block, _MARKERS)] == [3]
