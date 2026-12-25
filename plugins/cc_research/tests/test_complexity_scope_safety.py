"""Judge complexity counts all declared scope entries and handles repeated phrases linearly."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from _research_text import load_module

_mod = load_module(Path(__file__).resolve().parents[1] / "bin" / "detect-complexity.py", "scope_complexity")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("scope_files:\n  - Makefile\n  - config.yaml\n", "true\n", id="unknown-extensions"),
        pytest.param("scope_files:\n  - src/\n  - tests/**/*.py\n", "true\n", id="directory-and-glob"),
        pytest.param("scope_files: [Makefile, config.yaml]\n", "true\n", id="inline-list"),
        pytest.param("scope_files:\n- docs/readme.md\n- data/input.csv\n", "true\n", id="unindented-list"),
        pytest.param('scope_files:\n-\t"src/a.py"\n-\t"src/b.py"\n', "true\n", id="tab-separated-list"),
        pytest.param(
            "scope_files:\n  - Makefile\nnotes:\n  - first note\n  - second note\n", "false\n", id="notes-bullets"
        ),
        pytest.param(
            "scope_files:\n  - Makefile\n## Notes\nscope: keep it narrow\n", "false\n", id="scope-label-in-notes"
        ),
        pytest.param("multiple " * 2000, "false\n", id="repeated-multiple-without-suffix"),
        pytest.param("pipeline " * 2000, "false\n", id="repeated-pipeline-without-suffix"),
    ],
)
def test_declared_scope_decides_full_review(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, expected: str
) -> None:
    """Every declared scope entry counts whatever its form; notes and incomplete keyword phrases never do."""
    program = tmp_path / "program.md"
    program.write_text(text, encoding="utf-8")
    assert _mod.main(["detect-complexity.py", str(program)]) == 0
    assert capsys.readouterr().out == expected


@pytest.mark.parametrize("phrase", ["multiple", "pipeline"])
def test_long_repeated_keyword_finishes_within_cli_budget(tmp_path: Path, phrase: str) -> None:
    """A long nonmatching phrase cannot consume the judge's command timeout through rescanning.

    The text is long enough that rescanning from every repeat takes minutes, while one pass takes well under a second,
    so the limit tells the two apart on a slow machine too.
    """
    program = tmp_path / "program.md"
    program.write_text((phrase + " ") * 100000, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(Path(_mod.__file__)), str(program)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0
    assert result.stdout == "false\n"
