"""Contract: the ``check-bash32-blocks`` hook flags shell forms Claude Code refuses to run on macOS bash 3.2.

A refused skill block makes the model rewrite it into a script file, which ends in a permission prompt mid-run.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from _repo_checker_run import run_checker

ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = ROOT / "scripts" / "check_bash32_blocks.py"


def _run(directory: Path, block: str) -> subprocess.CompletedProcess[str]:
    """Write ``block`` as the only shell fence of a skill file and run the checker on it."""
    skill = directory / "SKILL.md"
    skill.write_text(f"# Step\n\n```bash\n{block}\n```\n", encoding="utf-8", newline="\n")
    return run_checker(_SCRIPT, str(skill))


@pytest.mark.parametrize(
    "block",
    [
        pytest.param("X=${X%$'\\r'}", id="ansi-string-in-braces"),
        pytest.param('X=${X#"${X%%[!0]*}"}', id="quotes-in-braces"),
        pytest.param('echo "${A:-${B:-c}}"', id="nested-default"),
        pytest.param('A+=("$x")', id="array-with-variable"),
        pytest.param("[[ $x =~ ^(a|b)$ ]]", id="regex-with-parenthesis"),
        pytest.param('echo "run `date`"', id="backtick"),
        pytest.param("X=$(date  # now\n)", id="comment-in-substitution"),
        pytest.param('echo a > "$f"  # note', id="comment-after-redirect"),
        pytest.param("case x in a) ;;\n# note\n*) ;; esac", id="comment-between-case-branches"),
        pytest.param(
            "_CR=$'\\r'\nPLUGIN_ROOT=$(python -I \"${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py\" --plugin-name oss)",
            id="carriage-return-before-prologue",
        ),
    ],
)
def test_refused_form_fails_with_line_number(tmp_path: Path, block: str) -> None:
    """Each form the host refuses fails the hook and names the block's line."""
    done = _run(tmp_path, block)

    assert done.returncode == 1, done.stdout + done.stderr
    assert "SKILL.md:" in done.stdout


def test_checkout_under_a_docs_directory_is_still_checked(tmp_path: Path) -> None:
    """A file whose absolute path contains ``/docs/`` is not exempt: only a plugin's own docs pages are skipped."""
    directory = tmp_path / "docs" / "checkout"
    directory.mkdir(parents=True)

    done = _run(directory, 'echo "run `date`"')

    assert done.returncode == 1, done.stdout + done.stderr


@pytest.mark.parametrize(
    "block",
    [
        pytest.param("X=${X%[[:cntrl:]]}", id="control-class-strip"),
        pytest.param("_CR=$'\\r'\nX=${X%$_CR}", id="carriage-return-variable-strip"),
        pytest.param(
            "PLUGIN_ROOT=$(python -I \"${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py\" --plugin-name oss)\n_CR=$'\\r'",
            id="carriage-return-after-prologue",
        ),
        pytest.param('D=${B:-c}\necho "${A:-$D}"', id="flat-default"),
        pytest.param('A=()\nn=1\nA[n]=$x\necho "${A[@]}" "${#A[@]}"', id="indexed-array"),
        pytest.param("RE='^(a|b)$'\n[[ $x =~ $RE ]]", id="regex-in-variable"),
        pytest.param("echo 'literal `x` ${a:-${b}}'  # note `x` ${y%\"z\"}", id="single-quotes-and-comment"),
        pytest.param('n=$((n + 1))\nX=$(printf "%s" "$n")', id="arithmetic-and-substitution"),
        pytest.param("cat <<'EOF'\n`x` ${a:-${b}}\nEOF", id="heredoc-body"),
        pytest.param('echo a > "$f";  # note', id="separated-comment-after-redirect"),
        pytest.param('printf x > "$f" || exit 1  # note', id="comment-after-later-command"),
        pytest.param('done < "$f"  # note', id="comment-after-loop-redirect"),
    ],
)
def test_accepted_form_passes(tmp_path: Path, block: str) -> None:
    """The replacement forms, and refused-looking text inside strings, comments and here-documents, pass."""
    done = _run(tmp_path, block)

    assert done.returncode == 0, done.stdout + done.stderr
