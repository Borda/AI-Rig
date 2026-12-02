"""Bound the generator's one heredoc exception: Python code read by ``python -`` through a quoted delimiter.

Normalization strips ``#`` comments and trailing blanks inside heredoc bodies, so a block holding a data heredoc gets no
manifest entry. The exception admits only a heredoc that feeds code to the interpreter, where the stripped text is
inert. Interpreter flags that take no value (``-I`` isolation) may precede the ``-`` operand. Any other shape, including
a second command on the same line whose heredoc would ride on the exception, stays a data heredoc.
"""

import build_blueprint_manifest as bbm
import pytest


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("python - <<'PY'", id="bare-dash"),
        pytest.param("python -I - <<'PY'", id="isolation-flag"),
        pytest.param("python3 -I -s - <<'PY'", id="python3-two-flags"),
        pytest.param("python -I - \"$F\" <<'PY'", id="script-argument"),
        pytest.param('python -I - <<"PY"', id="double-quoted-delimiter"),
        pytest.param("python -I - <<'PY' > out.txt", id="output-redirection-after"),
        pytest.param("python -I - 2>&1 <<'PY'", id="descriptor-duplication-before"),
        pytest.param("python -I - <<'PY' | tee out.txt", id="pipeline-after-heredoc"),
    ],
)
def test_quoted_python_code_heredoc_is_admitted(line: str) -> None:
    """A quoted heredoc feeding code to ``python -`` keeps its exception."""
    assert bbm._python_code_heredoc(line)
    assert not bbm.has_data_heredoc(f"{line}\nprint(1)\nPY")


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("python -I - <<PY", id="unquoted-delimiter"),
        pytest.param("python -I - <<-PY", id="unquoted-tab-strip"),
        pytest.param("python -I - <<'A' <<B", id="second-unquoted-heredoc"),
        pytest.param("python -c - <<'PY'", id="value-option-c"),
        pytest.param("python -m - <<'PY'", id="value-option-m"),
        pytest.param("python -X dev - <<'PY'", id="value-option-x"),
        pytest.param("python -W ignore - <<'PY'", id="value-option-w"),
        pytest.param("python -Ic - <<'PY'", id="cluster-with-value-option"),
        pytest.param("python -i - <<'PY'", id="interactive-flag"),
        pytest.param("python -I -- - <<'PY'", id="end-of-options-marker"),
        pytest.param("python -I script.py <<'PY'", id="script-operand"),
        pytest.param("python -I <<'PY'", id="no-dash-operand"),
        pytest.param("python3.11 -I - <<'PY'", id="versioned-interpreter"),
        pytest.param("/usr/bin/python -I - <<'PY'", id="interpreter-path"),
        pytest.param("env python -I - <<'PY'", id="env-wrapper"),
        pytest.param("cat -I - <<'PY'", id="non-python-command"),
        pytest.param("cat > f <<'EOF'", id="plain-data-heredoc"),
        pytest.param("python -I - <<'PY'; cat > f <<'EOF'", id="second-command-after-semicolon"),
        pytest.param("python -I - ; cat > f <<'EOF'", id="semicolon-before-only-heredoc"),
        pytest.param("python - ; cat > f <<'EOF'", id="semicolon-before-only-heredoc-no-flag"),
        pytest.param("python -I - | cat <<'EOF' > f", id="pipeline-stage-owns-heredoc"),
        pytest.param("python -I - && cat <<'EOF' > f", id="and-list-owns-heredoc"),
        pytest.param("python -I - || cat <<'EOF' > f", id="or-list-owns-heredoc"),
        pytest.param("python -I - & cat <<'EOF' > f", id="background-list-owns-heredoc"),
        pytest.param("python -I - $(cat <<'EOF'", id="command-substitution-owns-heredoc"),
        pytest.param("python -I - `cat <<'EOF'`", id="backtick-substitution-owns-heredoc"),
        pytest.param("python -I - <(cat <<'EOF'", id="process-substitution-owns-heredoc"),
        pytest.param("python -I - (cat <<'EOF')", id="subshell-owns-heredoc"),
    ],
)
def test_other_heredoc_shapes_stay_data(line: str) -> None:
    """A heredoc that is not quoted code read by ``python -`` itself is data, so the block gets no entry."""
    assert not bbm._python_code_heredoc(line)
    assert bbm.has_data_heredoc(f"{line}\n# kept\nEOF")


@pytest.mark.parametrize(
    "block",
    [
        pytest.param("python -I - ; cat > f <<'EOF'\n# written data\nEOF", id="second-command-same-line"),
        pytest.param("cat > f \\\n  python -I - <<'PY'\n# written data\nPY", id="continued-from-writer"),
        pytest.param("tee f \\\n  python - <<'PY'\n# written data\nPY", id="continued-from-tee"),
    ],
)
def test_heredoc_owned_by_another_command_keeps_block_unlisted(block: str) -> None:
    """A heredoc that another command reads, on its line or through a continuation, leaves the block without entry."""
    assert bbm.has_data_heredoc(bbm.normalize(block))


def test_continued_python_command_keeps_code_exception() -> None:
    """An assignment continued onto the ``python -`` line still feeds code to the interpreter (control)."""
    assert not bbm.has_data_heredoc(bbm.normalize("FOO=1 \\\n  python -I - <<'PY'\nprint(1)\nPY"))
