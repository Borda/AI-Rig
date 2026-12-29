"""The job script templates run through bash and hold everything the check asks for."""

from __future__ import annotations

import io
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from _jobs import cli, scripts
from _jobs.drivers.remote import MAX_SCRIPT_BYTES


@pytest.mark.parametrize("name", sorted(scripts.TEMPLATES))
def test_template_reads_well_and_misses_nothing(name: str) -> None:
    """A script made from a template passes its own check and fits every provider."""
    text = scripts.template(name)

    assert scripts.missing(text) == []
    # A computer without bash, such as a native Windows one, cannot say.
    assert scripts.syntax(text) == ("" if shutil.which("bash") else None)
    assert len(text.encode("utf-8")) < MAX_SCRIPT_BYTES / 2


@pytest.mark.parametrize("name", sorted(scripts.TEMPLATES))
def test_template_names_quote_that_fits_question(name: str) -> None:
    """The header advises an upload of all that runs and a short command, which the question has room for."""
    head = next(line for line in scripts.template(name).splitlines() if line.startswith("# Quote with:"))

    assert "--upload <this file>" in head
    assert "--command 'bash <this file>' --fetch results" in head
    # The third one clones its program.
    assert ("--upload <the program it runs>" in head) is (name != "fetch-public")


def test_template_is_printed_with_line_ends_bash_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Text mode would end each line in two characters on native Windows, which bash cannot run."""
    context = cli.Context(cwd=tmp_path, environ={}, home=tmp_path)

    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="utf-8", newline="\r\n"))

    assert cli.run(["template", "single"], context) == 0

    assert raw.getvalue() == scripts.template("single").encode("utf-8")
    assert b"\r" not in raw.getvalue()


def test_unread_syntax_is_said(checked: Callable, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a bash here nobody looked at the script, so it is not called sound."""
    monkeypatch.setattr(scripts, "find_on_path", lambda _name: None)

    _, lines = checked(scripts.template("single"))

    assert any("nobody looked" in line for line in lines)
    assert "CHECK=ok" not in lines


@pytest.fixture
def checked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Callable[[str], tuple[int, list[str]]]:
    """Check one script text and return the status and lines."""
    (tmp_path / ".git").mkdir()

    def run(text: str) -> tuple[int, list[str]]:
        (tmp_path / "job.sh").write_text(text, encoding="utf-8", newline="\n")
        status = cli.run(["check", "job.sh"], cli.Context(cwd=tmp_path, environ={}, home=tmp_path / "home"))
        return status, capsys.readouterr().out.splitlines()

    return run


@pytest.mark.parametrize(
    ("line", "package"),
    [
        pytest.param("nvidia-smi; free -m", "procps", id="free"),
        pytest.param("git clone x", "git", id="git"),
        pytest.param("if true; then uv venv; fi", "uv", id="uv"),
        pytest.param("uv pip install torch", "uv", id="uv-installs-another"),
    ],
)
def test_tool_used_before_install_is_named(checked: Callable, line: str, package: str) -> None:
    """The mistake that ends a paid job in its first second is found before the launch, and blocks nothing."""
    status, lines = checked(f"{line}\napt-get install -y procps git; pip install uv\n")

    assert status == 0
    assert any(f"installs `{package}`" in item for item in lines)
    assert lines[-1] == "CHECK=advice"


@pytest.mark.skipif(shutil.which("bash") is None, reason="the syntax is read by bash")
def test_script_bash_cannot_read_fails(checked: Callable) -> None:
    """A script that could never start is the one thing the check refuses."""
    status, lines = checked("if true; then\n")

    assert status == 1
    assert lines[0].startswith("SYNTAX=")


@pytest.mark.parametrize(
    ("line", "complete"),
    [
        ("set -euo pipefail", True),
        ("set -e -u -o pipefail", True),
        ("set -eu\nset -o pipefail", True),
        ("set -o errexit -o nounset -o pipefail", True),
        ("set -eu pipefail", False),
        ("set -eo pipefail", False),
    ],
)
def test_strict_mode_is_known_in_every_spelling(line: str, complete: bool) -> None:
    """Bash reads the options one by one; a bare word turns nothing on."""
    assert any("strict mode" in item for item in scripts.missing(f"{line}\n")) is not complete


def test_install_inside_printed_text_counts_only_when_it_runs() -> None:
    """A command substitution runs although its output is printed."""
    ran, said = ('echo "$(pip install uv)"\nuv run t.py\n', 'echo "pip install uv"\nuv run t.py\n')

    assert [any("`uv`" in item for item in scripts.missing(text)) for text in (ran, said)] == [False, True]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_windows_line_ends_are_no_syntax_error(tmp_path: Path) -> None:
    """The launch sends plain line ends, so the check looks at those."""
    script = tmp_path / "a.sh"
    script.write_bytes(b"set -euo pipefail\r\nif true; then\r\n  echo hi\r\nfi\r\n")

    assert scripts.syntax(script.read_text(encoding="utf-8")) == ""


@pytest.mark.parametrize("line", ["set -e; set -u; set -o pipefail", "set -e && set -u && set -o pipefail"])
def test_strict_mode_in_several_sets_on_one_line_counts(line: str) -> None:
    """Bash runs each of them, so nothing is missing."""
    assert not any("strict mode" in item for item in scripts.missing(f"{line}\n"))
