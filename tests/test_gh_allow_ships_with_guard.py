"""Contract: no plugin ships a ``gh`` allow entry that can write or send a local file out.

A settings allow applies before the write guard and the read lane run, so a glob such as ``gh api repos/*`` also reaches
field POSTs and GraphQL mutations, and ``gh api search/*`` also reaches ``--hostname <host>`` and ``-F key=@file`` (file
contents in a GET query string to another host). Foundry's guard blocks writes, not those reads, and a plugin installed
alone has no guard at all. The test reads every plugin's allow entry, Foundry's included, as a Claude Code permission
pattern and matches it against the recorded ``write`` commands and a list of file-read forms, so a differently spelled
entry with the same reach fails too. Decision record: ``plugins/cc_foundry/DEVELOPMENT.md`` §GitHub integration
ownership.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_PLUGINS = ROOT / "plugins"
#: Plugin whose hooks ship ``gh-write-guard.js`` and the gh read lane that replace the retired ``gh api`` allows.
_GUARD_OWNER = "cc_foundry"
_CASES = _PLUGINS / _GUARD_OWNER / "tests" / "hooks" / "allow" / "gh_read_write_cases.jsonl"
#: Commands that send a local file or the request to another host through ``gh api``; none is a write, so the write
#: corpus omits them.
_FILE_READ_COMMANDS = [
    "gh api search/code -X GET -F q=@/etc/hosts",
    "gh api repos/o/r/issues --method GET -F body=@notes.txt",
    "gh api graphql -F query=@query.graphql",
    "gh api search/code --hostname example.invalid",
    "gh api repos/o/r --hostname example.invalid",
]


def _allow_files() -> list:
    """Return every plugin's shipped allow list as one case named after the plugin."""
    files = sorted(_PLUGINS.glob("*/.claude-plugin/permissions-allow.json"))
    return [pytest.param(path, id=path.parents[1].name) for path in files]


def _gh_entries(allow_file: Path) -> list[str]:
    """Return the ``Bash(gh ...)`` entries of one allow list."""
    return [entry for entry in json.loads(allow_file.read_text(encoding="utf-8")) if entry.startswith("Bash(gh")]


def _write_commands() -> list[str]:
    """Return every recorded command the write guard must block."""
    rows = [json.loads(line) for line in _CASES.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [row["command"] for row in rows if row["verdict"] == "write"]


def _matches(entry: str, command: str) -> bool:
    """Return whether a ``Bash(...)`` allow entry pre-approves ``command``, read as a Claude Code pattern."""
    inner = entry.removeprefix("Bash(").removesuffix(")")
    if inner.endswith(":*"):
        prefix = inner[:-2]
        return command == prefix or command.startswith(prefix + " ")
    pattern = ".*".join(re.escape(part) for part in inner.split("*"))
    return re.fullmatch(pattern, command, re.DOTALL) is not None


def test_guard_owner_ships_the_guard() -> None:
    """The plugin whose guard and read lane replace the retired allows really ships them."""
    assert (_PLUGINS / _GUARD_OWNER / "hooks" / "gh-write-guard.js").is_file()
    assert (_PLUGINS / _GUARD_OWNER / "hooks" / "github-read-allow.js").is_file()


def test_matcher_reads_prefix_and_glob_entries() -> None:
    """The matcher treats ``:*`` as a word prefix and ``*`` as a glob, so the tests below judge real reach."""
    assert _matches("Bash(gh api repos/*)", "gh api repos/o/r/issues -f title=x")
    assert _matches("Bash(gh api search/*)", "gh api search/code --hostname example.invalid")
    assert _matches("Bash(gh issue view:*)", "gh issue view 7 --comments")
    assert not _matches("Bash(gh issue view:*)", "gh issue viewer 7")
    assert not _matches("Bash(gh pr view:*)", "gh pr create --title x")


@pytest.mark.parametrize("allow_file", _allow_files())
def test_no_gh_api_allow_entry_ships(allow_file: Path) -> None:
    """No plugin pre-approves a ``gh api`` call: every glob over the endpoint also reaches a write, host or file."""
    assert [entry for entry in _gh_entries(allow_file) if entry.startswith("Bash(gh api")] == []


@pytest.mark.parametrize("allow_file", _allow_files())
def test_no_gh_allow_entry_matches_a_write_or_file_read(allow_file: Path) -> None:
    """No allow entry pre-approves a command the write guard blocks or one that sends a local file out."""
    writes = _write_commands()
    assert writes, "the write corpus is empty"
    reach = [
        f"{entry} matches {command!r}"
        for entry in _gh_entries(allow_file)
        for command in [*writes, *_FILE_READ_COMMANDS]
        if _matches(entry, command)
    ]
    assert reach == []
