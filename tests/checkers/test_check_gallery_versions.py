"""Contract: the gallery version check warns about stale, ahead or unlinked pages and never blocks a commit."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_gallery_versions.py"


def _run(tmp_path: Path, pages: dict[str, str], versions: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the checker on a gallery of ``pages`` against plugins shipping ``versions``."""
    gallery = tmp_path / "gallery"
    gallery.mkdir()
    for name, text in pages.items():
        (gallery / name).write_text(text, encoding="utf-8", newline="\n")
    for plugin, version in versions.items():
        manifest = tmp_path / "plugins" / plugin / ".claude-plugin"
        manifest.mkdir(parents=True)
        (manifest / "plugin.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    command = [sys.executable, str(SCRIPT), "--gallery", str(gallery), "--plugins", str(tmp_path / "plugins")]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def _page(marker: str) -> str:
    """Return a page whose marker is on line 3."""
    return f"# Page\n\n{marker}\n\nBody.\n"


@pytest.mark.parametrize(
    "marker",
    [
        pytest.param("<!-- gallery-record: bridge 0.19.1 -->", id="current"),
        pytest.param("<!-- gallery-record: none -->", id="not-tied-to-one-plugin"),
    ],
)
def test_page_in_step_with_plugin_is_silent(tmp_path: Path, marker: str) -> None:
    """A page recording the shipped version, or marked ``none``, produces no output."""
    result = _run(tmp_path, {"page.md": _page(marker)}, {"bridge": "0.19.1"})

    assert (result.returncode, result.stdout) == (0, "")


@pytest.mark.parametrize(
    ("marker", "fragment"),
    [
        pytest.param("<!-- gallery-record: bridge 0.19.0 -->", "recorded bridge 0.19.0, current 0.19.1", id="behind"),
        pytest.param("<!-- gallery-record: bridge 0.20.0 -->", "is newer than current 0.19.1", id="ahead"),
        pytest.param("<!-- gallery-record: ghost 1.0.0 -->", "plugin `ghost` has no readable version", id="unknown"),
        pytest.param("<!-- gallery-record: bridge latest -->", "unreadable `gallery-record` marker", id="malformed"),
    ],
)
def test_page_out_of_step_warns_without_failing(tmp_path: Path, marker: str, fragment: str) -> None:
    """Every mismatch is reported with its page and marker line, and the exit status stays 0."""
    result = _run(tmp_path, {"page.md": _page(marker)}, {"bridge": "0.19.1"})

    assert result.returncode == 0
    assert "page.md:3: warning:" in result.stdout
    assert fragment in result.stdout


def test_page_without_marker_warns(tmp_path: Path) -> None:
    """A page that links to no plugin version is reported so new pages cannot skip the marker."""
    result = _run(tmp_path, {"page.md": "# Page\n\nBody.\n"}, {"bridge": "0.19.1"})

    assert result.returncode == 0
    assert "page.md:1: warning: no `gallery-record` marker" in result.stdout


def test_versions_compare_as_numbers(tmp_path: Path) -> None:
    """``0.9.0`` is older than ``0.10.0``; a text comparison would call it newer."""
    result = _run(tmp_path, {"page.md": _page("<!-- gallery-record: bridge 0.9.0 -->")}, {"bridge": "0.10.0"})

    assert "recorded bridge 0.9.0, current 0.10.0" in result.stdout


def test_every_marker_on_page_is_checked(tmp_path: Path) -> None:
    """A page with two markers reports only the one that is behind."""
    page = "# Page\n\n<!-- gallery-record: bridge 0.19.1 -->\n<!-- gallery-record: codemap 0.1.0 -->\n"
    result = _run(tmp_path, {"page.md": page}, {"bridge": "0.19.1", "codemap": "0.2.0"})

    assert "page.md:4: warning:" in result.stdout
    assert "page.md:3:" not in result.stdout
