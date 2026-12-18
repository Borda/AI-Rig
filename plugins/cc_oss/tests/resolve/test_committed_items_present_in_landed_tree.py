"""Require committed-tree proof when grouped close-out recovers an interrupted commit."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest import mock

import pytest
import resolve_group_replay as replay
from _text_io import write_lf

_SIGNATURE = "committed-items-present-in-landed-tree"


@pytest.fixture
def _installed_claude_plugins() -> None:
    """Use checkout helpers without installing a copy into a Claude home."""


@pytest.mark.parametrize(
    ("landed_shared", "completed", "absorbed"),
    [
        pytest.param(
            b"size=1\nlimit=1\ndisplay=0\n",
            ["1", "2"],
            [{"item": "3", "path": "shared.cfg", "group": "settings"}],
            id="original-edits-landed",
        ),
        pytest.param(b"size=0\nlimit=0\ndisplay=1\n", ["1"], [], id="hook-reverted-item-edits"),
    ],
)
@mock.patch.object(replay, "find_on_path", autospec=True, return_value="/fake/git")
def test_closeout_recovers_only_proven_items(
    mock_which: mock.MagicMock,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    landed_shared: bytes,
    completed: list[str],
    absorbed: list[dict[str, str]],
) -> None:
    """Keep reverted requested and carried edits pending even when their shared path still changed."""
    parent, head, built = (digit * 40 for digit in "abc")
    built_shared = b"size=1\nlimit=1\ndisplay=0\n"
    landed = built if landed_shared == built_shared else "d" * 40
    message = "Update settings\n"
    write_lf(tmp_path / "c1-item-files.tsv", "1\tlocal.cfg\n2\tshared.cfg\n3\tshared.cfg\n")
    write_lf(tmp_path / "group-commit-attempt.txt", "settings-fence\n")
    write_lf(tmp_path / "group-replay-fence-settings-fence.json", json.dumps(["settings", ["1", "2"], False]))
    attempt = {
        "before": parent,
        "target": built,
        "tree": built,
        "files": ["local.cfg", "shared.cfg"],
        "items": ["1", "2"],
        "message": message,
        "fallbacks": [{"path": "shared.cfg", "item": "2", "reason": "shared direct edits", "absorbed": ["3"]}],
    }
    write_lf(tmp_path / "group-replay-attempt-settings.json", json.dumps(attempt))
    trees = {
        parent: {"local.cfg": b"enabled=0\n", "shared.cfg": b"size=0\nlimit=0\ndisplay=0\n"},
        built: {"local.cfg": b"enabled=1\n", "shared.cfg": built_shared},
        landed: {"local.cfg": b"enabled=1\n", "shared.cfg": landed_shared},
    }

    def run_git(argv: list[str], **_options: object) -> subprocess.CompletedProcess[bytes]:
        """Serve the synthetic commit and tree queries without starting Git."""
        assert argv[:2] == ["/fake/git", "--literal-pathspecs"], f"{_SIGNATURE}: unexpected command {argv!r}"
        match argv[2:]:
            case ["rev-parse", "--show-toplevel"]:
                stdout = str(tmp_path).encode("utf-8") + b"\n"
            case ["rev-parse", "--verify", "HEAD"]:
                stdout = head.encode("ascii") + b"\n"
            case ["cat-file", "commit", commit] if commit == head:
                stdout = f"tree {landed}\nparent {parent}\n\n{message}".encode()
            case ["diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=none", before, after, "--"]:
                stdout = b"".join(
                    path.encode("utf-8") + b"\0" for path in trees[before] if trees[before][path] != trees[after][path]
                )
            case _:
                pytest.fail(f"{_SIGNATURE}: unexpected Git query {argv!r}")
        return subprocess.CompletedProcess(argv, 0, stdout, b"")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(replay, "run_bounded", run_git)

    assert replay.main(["--close-out", str(tmp_path)]) == 0, _SIGNATURE
    assert capsys.readouterr().out.splitlines() == ["committed-blocked", *completed], _SIGNATURE
    assert (tmp_path / replay.COMMITTED_RECORD).read_text(encoding="utf-8").splitlines() == completed, _SIGNATURE
    absorption = tmp_path / replay.ABSORBED_RECORD
    rows = absorption.read_text(encoding="utf-8").splitlines() if absorption.exists() else []
    assert [json.loads(row) for row in rows] == absorbed, _SIGNATURE
