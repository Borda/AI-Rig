"""Pin that resolve and review mode files never start the interpreter in a way that imports from the PR checkout.

Phase work runs with the PR checkout as the working directory. ``python -c``, ``python -m`` and ``python -`` put that
directory first on ``sys.path``, so a fork PR that adds a top-level ``json.py`` would run during bookkeeping even after
the user refused PR code. Isolated mode (``-I``) drops the working directory from the path.

The detector parses each interpreter call the way the interpreter does: it accepts versioned names (``python3.12``) and
interpreter variables (``"$PY"``), skips the argument of ``-X`` and ``-W``, reads clustered flags (``-Ic``,
``-cprint(1)``) and joins backslash-continued lines, so a spelling outside one regex cannot slip past it.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

_SKILLS = Path(__file__).resolve().parents[2] / "skills"
_MODE_FILES = sorted(path for skill in ("resolve", "review") for path in (_SKILLS / skill).rglob("*.md"))
#: An interpreter word: ``python``, ``python3``, ``python3.12``, or the ``PY``/``PYTHON`` variables (braced or not).
_INTERPRETER = re.compile(r"^(?:python(?:\d+(?:\.\d+)*)?(?:\.exe)?|\$(?:PY|PYTHON|\{PY\}|\{PYTHON\}))$")
#: Options that take the next word as their argument when it is not attached.
_WITH_ARGUMENT = frozenset("XW")


def _commands(path: Path) -> list[tuple[int, str]]:
    """Return ``(first line number, text)`` for every fenced command, with backslash continuations joined."""
    commands: list[tuple[int, str]] = []
    inside, pending, start = False, "", 0
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.lstrip().startswith("```"):
            inside = not inside
            continue
        if not inside:
            continue
        if not pending:
            start = number
        if line.rstrip().endswith("\\"):
            pending += line.rstrip()[:-1] + " "
            continue
        commands.append((start, pending + line))
        pending = ""
    return commands


def _reads_code_unisolated(words: list[str]) -> bool:
    """Detect inline code or a shipped helper script invoked without isolated mode."""
    isolated, index = False, 0
    while index < len(words):
        word = words[index]
        if word == "-":
            return not isolated
        if word == "--check-hash-based-pycs":
            index += 2
            continue
        if word == "--":
            index += 1
            break
        if not word.startswith("-") or word.startswith("--"):
            break
        for position, flag in enumerate(word[1:], start=1):
            if flag == "I":
                isolated = True
            elif flag in "cm":
                return not isolated
            elif flag in _WITH_ARGUMENT:
                index += 0 if word[position + 1 :] else 1
                break
        index += 1
    return not isolated and index < len(words) and "/bin/" in words[index] and words[index].endswith(".py")


def _flags_command(command: str) -> bool:
    """Return whether any interpreter call in one shell command reads code from the checkout without ``-I``."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="();|&<>")
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        words = command.split()
    return any(
        (_INTERPRETER.fullmatch(word.rsplit("/", 1)[-1]) and _reads_code_unisolated(words[index + 1 :]))
        or (bool(re.match(r"^(?:\w+=)?\$\(", word)) and _flags_command(word.split("$(", 1)[1]))
        for index, word in enumerate(words)
    )


def _unisolated(path: Path) -> list[str]:
    """Name every code-block interpreter call that reads code from ``-c``, ``-m`` or stdin without isolated mode."""
    return [f"{path.relative_to(_SKILLS)}:{number}" for number, command in _commands(path) if _flags_command(command)]


def test_mode_files_were_found() -> None:
    """The scan covers both skills, so an empty glob cannot make the guard pass without checking anything."""
    assert {path.relative_to(_SKILLS).parts[0] for path in _MODE_FILES} == {"resolve", "review"}


@pytest.mark.parametrize("path", _MODE_FILES, ids=lambda path: str(path.relative_to(_SKILLS)))
def test_mode_file_python_runs_isolated(path: Path) -> None:
    """Every ``python -c``, ``python -m`` or ``python -`` in a code block of ``path`` runs in isolated mode."""
    assert not _unisolated(path), "bookkeeping interpreter calls would import PR-checkout modules"


@pytest.mark.parametrize(
    ("command", "flagged"),
    [
        pytest.param("python -c 'print(1)'", True, id="dash-c"),
        pytest.param("python - arg <<'PY'", True, id="stdin-script"),
        pytest.param("python3 -m json.tool", True, id="dash-m"),
        pytest.param("python -X utf8 -c x", True, id="option-argument-before-c"),
        pytest.param("python -W ignore -c x", True, id="warning-argument-before-c"),
        pytest.param("python3.12 -c x", True, id="versioned-name"),
        pytest.param('"$PY" -c x', True, id="interpreter-variable"),
        pytest.param("${PYTHON} -m json.tool", True, id="braced-interpreter-variable"),
        pytest.param("python -X utf8 --check-hash-based-pycs always -m json.tool", True, id="long-option-argument"),
        pytest.param("RESULT=$(python3.12 -X utf8 -c x)", True, id="versioned-substitution"),
        pytest.param('RESULT=$("$PY" -W ignore -c x)', True, id="variable-substitution"),
        pytest.param('RESULT="$(python3.12 -X utf8 -c x)"', True, id="quoted-substitution"),
        pytest.param('python -X utf8 "$PLUGIN_ROOT/bin/helper.py"', True, id="option-before-unisolated-plugin-script"),
        pytest.param("python -cprint(1)", True, id="attached-code"),
        pytest.param("python -E -s -c x", True, id="other-flags-only"),
        pytest.param("python -I -c 'print(1)'", False, id="isolated-c"),
        pytest.param("python -Ic x", False, id="clustered-isolated"),
        pytest.param("python -X utf8 -I -c x", False, id="isolated-after-option-argument"),
        pytest.param("python -I - arg <<'PY'", False, id="isolated-stdin"),
        pytest.param('python3.12 -I "$PLUGIN_ROOT/bin/helper.py" --flag', False, id="isolated-versioned-script"),
        pytest.param('"$PY" -W ignore -I "$PLUGIN_ROOT/bin/helper.py"', False, id="isolated-variable-script"),
        pytest.param("python script.py -c x", False, id="script-arguments-are-not-options"),
        pytest.param("python -c x -I", True, id="isolation-after-code-is-a-script-argument"),
    ],
)
def test_detector_flags_only_unisolated_calls(command: str, flagged: bool) -> None:
    """The detector flags interpreter calls that lack ``-I`` and leaves isolated and script calls alone."""
    assert _flags_command(command) is flagged


def test_detector_joins_continued_lines(tmp_path: Path) -> None:
    """A call split across lines with a trailing backslash is read as one command."""
    mode = tmp_path / "mode.md"
    mode.write_text("```bash\npython \\\n    -c 'print(1)'\n```\n", encoding="utf-8")
    assert _commands(mode) == [(2, "python      -c 'print(1)'")]
    assert _flags_command(_commands(mode)[0][1])
