"""Tests for ``bin/_regular_file.py`` — the non-blocking open shared by the run-file readers."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest
from _regular_file import open_regular
from _research_marks import skip_no_symlink

#: Holds what a text-mode descriptor on native Windows would change: a CRLF pair and the end-of-file character 0x1A.
_PAYLOAD = b"first\r\nsecond\x1athird\n"


def test_reads_exact_bytes(tmp_path: Path) -> None:
    """A regular file is read byte for byte, without newline or end-of-file translation on any OS."""
    source = tmp_path / "state.json"
    source.write_bytes(_PAYLOAD)

    with open_regular(source) as stream:
        assert stream.read() == _PAYLOAD


@skip_no_symlink
def test_follows_link_to_regular_file(tmp_path: Path) -> None:
    """A run file that is a link to a regular file stays readable, as with a plain open."""
    target = tmp_path / "target.json"
    target.write_bytes(_PAYLOAD)
    link = tmp_path / "state.json"
    link.symlink_to(target)

    with open_regular(link) as stream:
        assert stream.read() == _PAYLOAD


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires FIFO creation capability")
@mock.patch("_regular_file.os.close", side_effect=os.close)
def test_refused_pipe_is_named_and_closed(close: mock.MagicMock, tmp_path: Path) -> None:
    """A named pipe is refused with its path in the message, and the descriptor opened to check it is released."""
    pipe = tmp_path / "state.json"
    os.mkfifo(pipe)

    with pytest.raises(OSError, match="not a regular file") as caught:
        open_regular(pipe)

    assert caught.value.filename == str(pipe)
    close.assert_called_once()


@pytest.mark.parametrize(
    ("name", "error"),
    [
        pytest.param("folder", OSError, id="folder"),
        pytest.param("absent", FileNotFoundError, id="missing"),
    ],
)
def test_unreadable_path_raises_os_error(tmp_path: Path, name: str, error: type[OSError]) -> None:
    """A folder or a missing file raises ``OSError``, which every reader already handles."""
    (tmp_path / "folder").mkdir()

    with pytest.raises(error):
        open_regular(tmp_path / name)
