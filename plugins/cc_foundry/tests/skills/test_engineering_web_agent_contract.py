"""Protect engineering review boundaries and source-grounded external lookups."""

import os
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from _hook_env import _bash_runs_posix_script
from _markdown_text import agent_section

_requires_bash = pytest.mark.skipif(not _bash_runs_posix_script(), reason="requires Bash executing POSIX scripts")


def _metadata_recipe() -> str:
    """Read the executable metadata block without substituting runtime values."""
    lines = agent_section("web-explorer", "## Finding Docs Pages", "## Search Queries")
    first = lines.index("```bash") + 1
    last = lines.index("```", first)
    return "\n".join(lines[first:last])


@_requires_bash
@pytest.mark.parametrize("project_urls", [False, True])
def test_web_installed_metadata_recipe_reads_all_project_urls(tmp_path: Path, project_urls: bool) -> None:
    """Execute the lookup on real distribution metadata with repeated or absent URL headers."""
    distribution = tmp_path / "sample_library-1.2.3.dist-info"
    distribution.mkdir()
    urls = "Project-URL: Documentation, https://example.org/docs\nProject-URL: Source, https://example.org/source\n"
    (distribution / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: sample-library\nVersion: 1.2.3\n" + (urls if project_urls else ""),
        encoding="utf-8",
    )
    result = subprocess.run(
        ["bash", "-c", f'python() {{ {shlex.quote(sys.executable)} "$@"; }}\n' + _metadata_recipe()],
        cwd=tmp_path,
        env=os.environ | {"PYTHONPATH": str(tmp_path), "LIB": "sample-library"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == (
        ["1.2.3", "Documentation, https://example.org/docs", "Source, https://example.org/source"]
        if project_urls
        else ["1.2.3", ""]
    )


def _release_recipe() -> str:
    """Read the executable release block without substituting runtime values."""
    lines = agent_section("web-explorer", "## GitHub Release Notes Extraction", "## Ecosystem")
    first = lines.index("```bash") + 1
    last = lines.index("```", first)
    return "\n".join(lines[first:last])


_GH_BOUNDARY = """
gh() {
    printf '%s\\n' "$*" >> "$GH_LOG"
    case "$*" in
        'api repos/example/library --silent') return "$ACCESS_STATUS" ;;
        'release view v1.2.3 --repo example/library') return "$VIEW_STATUS" ;;
        'api --paginate repos/example/library/releases --jq .[] | [.tag_name, .published_at, .prerelease] | @tsv') return "$RELEASE_STATUS" ;;
        *) return 91 ;;
    esac
}
"""


@_requires_bash
@pytest.mark.parametrize(
    ("access_status", "view_status", "release_status", "expected_calls", "fallback"),
    [
        pytest.param(0, 0, 0, 3, False, id="all-release-pages-read"),
        pytest.param(1, 0, 0, 1, True, id="access-denied"),
        pytest.param(0, 1, 0, 3, True, id="release-view-failed"),
        pytest.param(0, 0, 1, 2, True, id="paginated-read-failed"),
    ],
)
def test_web_release_recipe_falls_back_on_each_read_failure(
    tmp_path: Path, access_status: int, view_status: int, release_status: int, expected_calls: int, fallback: bool
) -> None:
    """Exercise the real shell sequence while replacing only the external GitHub CLI boundary."""
    log = tmp_path / "gh-requests.txt"
    result = subprocess.run(
        ["bash", "-c", _GH_BOUNDARY + _release_recipe()],
        cwd=tmp_path,
        env=os.environ
        | {
            "GH_LOG": str(log),
            "GH_TOKEN": "dummy",
            "GH_HOST": "x.invalid",
            "REPO": "example/library",
            "TAG": "v1.2.3",
            "ACCESS_STATUS": str(access_status),
            "VIEW_STATUS": str(view_status),
            "RELEASE_STATUS": str(release_status),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert len(log.read_text(encoding="utf-8").splitlines()) == expected_calls
    assert ("WebFetch" in result.stdout) == fallback
    assert result.stderr == ""


@_requires_bash
def test_web_release_recipe_falls_back_without_cli(tmp_path: Path) -> None:
    """Avoid executing a release command when the executable availability probe fails."""
    result = subprocess.run(
        ["bash", "-c", "command() { return 1; }\n" + _release_recipe()],
        cwd=tmp_path,
        env=os.environ | {"REPO": "example/library", "TAG": "v1.2.3", "GH_TOKEN": "dummy", "GH_HOST": "x.invalid"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "use WebFetch" in result.stdout
    assert result.stderr == ""


@_requires_bash
@pytest.mark.parametrize(
    ("recipe", "variable", "value"),
    [
        pytest.param(_metadata_recipe, "LIB", "", id="missing-library"),
        pytest.param(_metadata_recipe, "LIB", "<library>", id="unsubstituted-library"),
        pytest.param(_release_recipe, "REPO", "", id="missing-repository"),
        pytest.param(_release_recipe, "REPO", "<org>/<repo>", id="unsubstituted-repository"),
        pytest.param(_release_recipe, "TAG", "", id="missing-tag"),
        pytest.param(_release_recipe, "TAG", "v<version>", id="unsubstituted-tag"),
    ],
)
def test_web_recipes_abort_before_tools_for_unset_runtime_values(
    tmp_path: Path, recipe: Callable[[], str], variable: str, value: str
) -> None:
    """Reject missing or placeholder input without misdiagnosing a CLI access failure."""
    log = tmp_path / "unexpected-tool-call.txt"
    boundary = 'gh() { echo gh >> "$GH_LOG"; return 91; }\npython() { echo python >> "$GH_LOG"; return 91; }\n'
    result = subprocess.run(
        ["bash", "-c", boundary + recipe()],
        cwd=tmp_path,
        env=os.environ
        | {
            "GH_LOG": str(log),
            "GH_TOKEN": "dummy",
            "GH_HOST": "x.invalid",
            "REPO": "example/library",
            "TAG": "v1.2.3",
            "LIB": "sample-library",
        }
        | {variable: value},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert result.stdout.strip() == f"! BLOCKED — set {variable}"
    assert result.stderr == ""
    assert not log.exists()


@_requires_bash
def test_web_release_recipe_bounds_index_before_reading_selected_tag(tmp_path: Path) -> None:
    """Read all release pages as a compact index before fetching the selected release body."""
    log = tmp_path / "gh-requests.txt"
    result = subprocess.run(
        ["bash", "-c", _GH_BOUNDARY + _release_recipe()],
        cwd=tmp_path,
        env=os.environ
        | {
            "GH_LOG": str(log),
            "GH_TOKEN": "dummy",
            "GH_HOST": "x.invalid",
            "REPO": "example/library",
            "TAG": "v1.2.3",
            "ACCESS_STATUS": "0",
            "VIEW_STATUS": "0",
            "RELEASE_STATUS": "0",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert log.read_text(encoding="utf-8").splitlines() == [
        "api repos/example/library --silent",
        "api --paginate repos/example/library/releases --jq .[] | [.tag_name, .published_at, .prerelease] | @tsv",
        "release view v1.2.3 --repo example/library",
    ]
    lines = agent_section("web-explorer", "## GitHub Release Notes Extraction", "## Ecosystem")
    assert any("only for tags inside the requested range" in line for line in lines)
