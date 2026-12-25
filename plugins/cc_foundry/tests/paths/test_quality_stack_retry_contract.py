"""Contract tests over ``quality-stack.md``'s runner, retry and doctest fences.

Exercise the shipped shell fences against private log destinations and check the retry and runner contracts. The full
log must survive test failures and the retry set must come from the captured failure IDs.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _hook_env import _bash_runs_posix_script
from _limits import HANG_LIMIT

_FOUNDRY = Path(__file__).resolve().parent.parent.parent
_QUALITY_STACK = _FOUNDRY / "skills" / "_shared" / "quality-stack.md"

_requires_bash = pytest.mark.skipif(not _bash_runs_posix_script(), reason="Bash cannot execute POSIX scripts")
_requires_zsh = pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh not installed")

#: Shells the shipped runner ``case`` line must behave identically in (Claude Code's Bash tool is zsh on macOS).
_SHELLS = [
    pytest.param("bash", marks=_requires_bash, id="bash"),
    pytest.param("zsh", marks=_requires_zsh, id="zsh"),
]


def _bash_fences(text: str) -> list[str]:
    """Return every fenced ```bash block's body, matched by fence boundary (never a naive greedy span).

    The closing marker must carry the SAME leading indent as the opening one: an unanchored scan silently merges two
    fences when an indented open marker's own indented close is skipped past in favour of a later unindented one.
    quality-stack.md has no indented fences today, but the check stays fence-exact.
    """
    fences: list[str] = []
    body: list[str] | None = None
    indent = ""
    for line in text.split("\n"):
        if body is None:
            stripped = line.lstrip(" \t")
            if stripped == "```bash":
                indent = line[: len(line) - len(stripped)]
                body = []
        elif line.startswith(indent + "```"):
            fences.append("\n".join(body))
            body = None
        else:
            body.append(line)
    return fences


@pytest.fixture(scope="module", name="text")
def _text() -> str:
    """Canonical quality-stack.md content, read once (immutable for the module)."""
    return _QUALITY_STACK.read_text(encoding="utf-8")


@pytest.fixture(scope="module", name="fences")
def _fences(text: str) -> list[str]:
    """Every fenced bash block of quality-stack.md."""
    return _bash_fences(text)


@pytest.fixture(scope="module", name="runner_case_line")
def _runner_case_line(text: str) -> str:
    """Return the closed ``case`` line every runner fence carries, exactly as shipped."""
    return next(line for line in text.splitlines() if line.startswith('case "$RUNNER" in'))


def _run_capture(shell: str, block: str, tmp_path: Path) -> subprocess.CompletedProcess[bytes]:
    """Fail pytest after emitting a diagnostic while running the real log and sentinel writers."""
    (tmp_path / "quality-stack-runner-probe").write_bytes(b"python -m\n")
    (tmp_path / "quality-stack-test-dir-probe").write_bytes(b"tests\n")
    (tmp_path / "quality-stack-target-modules-probe").write_bytes(b"pkg\n")
    stub = 'python() { if [ "$1" = -m ]; then echo collect-error >&2; return 2; fi; "$REAL_PYTHON" "$@"; }\n'
    env = {
        **os.environ,
        "TMPDIR": tmp_path.as_posix(),
        "CLAUDE_CODE_SESSION_ID": "probe",
        "CLAUDE_PLUGIN_ROOT": _FOUNDRY.as_posix(),
        "REAL_PYTHON": Path(sys.executable).as_posix(),
    }
    return subprocess.run([shell, "-c", stub + block], cwd=tmp_path, env=env, capture_output=True, timeout=HANG_LIMIT)


class TestFlakyRetryRedesign:
    """Which failures the wide run hands to the retries, and what survives when a step fails."""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_failure_ids_follow_the_node_id_grammar(self, shell: str, text: str, tmp_path: Path) -> None:
        """The shipped extraction line keeps every node ID whole, whatever the failure reason contains.

        An ID is a prefix without spaces plus at most one bracket group, which may hold spaces, dashes and one nested
        level. Splitting at the first space, or at the last `` - ``, cut parametrized IDs or swallowed part of the
        reason, and the retry then ran no test. ``ERROR`` lines come from fixtures and must be retried too.
        """
        log = tmp_path / "wide.log"
        log.write_text(
            "FAILED tests/a.py::plain - assert 1 == 2 - extra\n"
            "FAILED tests/a.py::case[with spaces - dash] - boom [x]\n"
            "FAILED tests/a.py::nested[[a] b] - reason\n"
            "ERROR tests/b.py::fixture - RuntimeError: port in use\n"
            "tests/a.py::other FAILED is no summary line\n",
            encoding="utf-8",
            newline="\n",
        )
        extraction = next(line for line in text.splitlines() if line.strip().startswith("FAILED_IDS=$("))
        script = f'_QS_LOG={shlex.quote(log.as_posix())}\n{extraction}\nprintf "%s\\n" "$FAILED_IDS"\n'
        result = subprocess.run([shell, "-c", script], capture_output=True, text=True, timeout=HANG_LIMIT, check=False)
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            "tests/a.py::case[with spaces - dash]",
            "tests/a.py::nested[[a] b]",
            "tests/a.py::plain",
            "tests/b.py::fixture",
        ]

    def test_runner_invocations_use_the_closed_case_array(
        self, text: str, fences: list[str], runner_case_line: str
    ) -> None:
        """``$RUNNER`` (a two-token string like "uv run") is mapped to an array and never run as a string.

        Claude Code's Bash tool runs under zsh on macOS (the user's login shell) — zsh does not word-split a bare
        ``"$VAR"``, so a bare ``$RUNNER pytest`` fails with "command not found: uv run pytest". ``eval`` would work but
        runs whatever a planted session file holds; the closed ``case`` accepts only the three detected literals.
        """
        runner_fences = [f for f in fences if '"${R[@]}"' in f]
        assert re.search(r"\beval\b", text) is None
        assert re.search(r"\$RUNNER (pytest|ruff|mypy)", text) is None
        assert len(runner_fences) >= 6
        assert all(runner_case_line in f for f in runner_fences)

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_failed_log_publication_reports_suite_status_and_retains_evidence(
        self, shell: str, fences: list[str], tmp_path: Path
    ) -> None:
        """A blocked display destination cannot hide pytest's exit or destroy the original output."""
        block = next(block for block in fences if "SUITE_EXIT=$?" in block)
        (tmp_path / "quality-stack-run1-probe.log").mkdir()
        result = _run_capture(shell, block, tmp_path)
        assert result.returncode != 0
        assert b"SUITE_EXIT=2" in result.stdout.splitlines()
        (raw,) = tmp_path.glob("quality-stack-probe.*")
        assert raw.read_bytes() == b"collect-error\n"
        assert raw.name.encode() in result.stdout


class TestRunnerCaseExecution:
    """Runs the shipped ``case`` line in a real shell: a planted runner value never reaches a command."""

    @staticmethod
    def _run(shell: str, case_line: str, runner: str, workdir: Path) -> subprocess.CompletedProcess[str]:
        """Run the shipped case line, then the array call, in ``workdir`` with ``RUNNER`` preset."""
        script = f'RUNNER={shlex.quote(runner)}\n{case_line}\nprintf "[%s]" "${{R[@]}}"\n'
        return subprocess.run(
            [shell, "-c", script], capture_output=True, text=True, timeout=HANG_LIMIT, check=False, cwd=workdir
        )

    @pytest.mark.parametrize("shell", _SHELLS)
    @pytest.mark.parametrize(
        ("runner", "expected"),
        [
            pytest.param("uv run", "[uv][run]", id="uv"),
            pytest.param("poetry run", "[poetry][run]", id="poetry"),
            pytest.param("python -m", "[python][-m]", id="python"),
        ],
    )
    def test_detected_runner_becomes_separate_words(
        self, shell: str, runner: str, expected: str, runner_case_line: str, tmp_path: Path
    ) -> None:
        """Each detected runner expands to one array element per word in bash and zsh alike.

        Scenario: the real shell runs the shipped ``case`` line with one of the three accepted runner literals and
        prints the resulting array, so a word-splitting difference between shells would show up here.
        """
        proc = self._run(shell, runner_case_line, runner, tmp_path)

        assert (proc.returncode, proc.stdout) == (0, expected)

    @pytest.mark.parametrize("shell", _SHELLS)
    @pytest.mark.parametrize(
        "planted",
        [
            pytest.param("uv run; touch pwned", id="semicolon"),
            pytest.param("uv run $(touch pwned)", id="substitution"),
            pytest.param("", id="empty"),
        ],
    )
    def test_planted_runner_is_blocked_and_runs_nothing(
        self, shell: str, planted: str, runner_case_line: str, tmp_path: Path
    ) -> None:
        """A session file holding anything but the three literals exits 1 and executes nothing.

        Scenario: the runner value carries a command separator, a command substitution, or nothing at all. The shipped
        ``case`` must print the BLOCKED message and never run ``touch pwned``.
        """
        proc = self._run(shell, runner_case_line, planted, tmp_path)

        assert proc.returncode == 1
        assert "! BLOCKED" in proc.stdout
        assert not (tmp_path / "pwned").exists()


class TestDoctestFold:
    """Doctests join the wide run only when they collect cleanly."""

    @pytest.mark.parametrize("shell", _SHELLS)
    def test_failed_collection_preserves_log_and_runs_doctests_separately(
        self, shell: str, fences: list[str], tmp_path: Path
    ) -> None:
        """A collection error publishes its raw log and a false merge flag without halting the stack."""
        block = next(block for block in fences if "--collect-only -q" in block)
        result = _run_capture(shell, block, tmp_path)
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "quality-stack-doctest-collect-probe.log").read_bytes() == b"collect-error\n"
        assert (tmp_path / "quality-stack-doctest-merged-probe").read_bytes() == b"false\n"


def _fence_unassigned_var_refs(fence_body: str) -> set[str]:
    """Return every variable referenced in a fence that is never assigned or read back in it.

    Mirrors ``test_batch_mode_contract.py``'s checker (cc_develop) — duplicated rather than shared across plugins per
    ``plugins/CLAUDE.md`` §Self-Contained `_shared` (no cross-plugin test-helper imports). A var is only safe to
    reference if it was assigned (``VAR=``), read from a sentinel (``IFS= read -r VAR <``), bound by a ``for VAR in``
    loop earlier in the SAME fence, or every occurrence on its line carries a default-value expansion (``${VAR:-x}``).
    """
    # `_SHARED` is documented at this file's own top as "the loading plugin's own skills/_shared, set by the consuming
    # skill" — a cross-cutting convention var, out of scope for this fence-local check.
    # RUNNER deliberately NOT here: it used to be exempted on a false premise (no sentinel exists) while crossing 5
    # fence boundaries unpersisted. It now has a real sentinel and every consuming fence reads it back locally — the
    # checker sees that read as an ordinary in-fence assignment, no safe-list entry needed.
    safe_vars = {
        "CSID",
        "TMPDIR",
        "PPID",
        "CLAUDE_CODE_SESSION_ID",
        "IFS",
        "PYTEST_CMD",
        "TEST_CMD",
        "PWD",
        "_SHARED",
    }
    assign_re = re.compile(r"^[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)=")
    read_re = re.compile(r"^[ \t]*IFS=\s*read\s+-r\s+([A-Za-z_][A-Za-z0-9_]*)\s*<")
    # `while IFS= read -r VAR; do` (reading a piped stream, not a sentinel file — no trailing `<`).
    # Not anchored to segment start: the common shape is `VAR=$(... | while IFS= read -r _x; do`.
    while_read_re = re.compile(r"while\s+IFS=\s*read\s+-r\s+([A-Za-z_][A-Za-z0-9_]*)\b")
    for_re = re.compile(r"^[ \t]*for\s+([A-Za-z_][A-Za-z0-9_]*)\s+in\b")
    ref_re = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)")
    # One-line `if ...; then VAR=x; else VAR=y; fi` — the keyword sits before VAR= on the same segment after
    # `;`-splitting, breaking every anchored regex above (the detection fence's own
    # `if ...; then RUNNER="uv run"; else RUNNER="python -m"; fi` was flagged as an unassigned reference to the very
    # var it defines).
    leading_keyword_re = re.compile(r"^[ \t]*(?:then|else|do)\s+")

    def strip_trailing_comment(segment: str) -> str:
        """Strip a genuine trailing ``# ...`` comment, quote-aware — a prose comment naming ``$VAR`` is no reference."""
        in_squote = in_dquote = False
        for i, ch in enumerate(segment):
            if ch == "'" and not in_dquote:
                in_squote = not in_squote
            elif ch == '"' and not in_squote:
                in_dquote = not in_dquote
            elif ch == "#" and not in_squote and not in_dquote and (i == 0 or segment[i - 1].isspace()):
                return segment[:i]
        return segment

    def defended(var: str, segment: str) -> bool:
        """Report whether every reference to ``var`` in ``segment`` carries a ``${VAR:-x}``-style default."""
        bare = re.findall(r"\$\{?" + re.escape(var) + r"(?![A-Za-z0-9_])", segment)
        defended_forms = re.findall(r"\$\{" + re.escape(var) + r":[-=?+]", segment)
        return len(bare) == len(defended_forms)

    available = set(safe_vars)
    violations: set[str] = set()
    for line in fence_body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # `;`-split so a compound one-liner (`X=$(...); [ -n "$X" ] || X=fallback`) sees its own earlier assignment
        # before the later reference — a whole-line check would flag $X as unassigned on its first (assigning) use.
        for segment in line.split(";"):
            # The shared-doc loader renders this exact token before Bash sees the fence.
            ref_segment = strip_trailing_comment(segment).replace("${CLAUDE_PLUGIN_ROOT}", "")
            for m in ref_re.finditer(ref_segment):
                var = m.group(1)
                if len(var) > 1 and not var.isdigit() and var not in available and not defended(var, ref_segment):
                    violations.add(var)
            anchor_segment = leading_keyword_re.sub("", segment, count=1)
            # not mutually exclusive — `VAR=$(... | while IFS= read -r _x; do` binds both VAR (outer assignment) and _x
            # (inner while-read loop var) in the same segment
            if read_match := read_re.match(anchor_segment):
                available.add(read_match.group(1))
            if while_read_match := while_read_re.search(segment):
                available.add(while_read_match.group(1))
            if for_match := for_re.match(anchor_segment):
                available.add(for_match.group(1))
            if assign_match := assign_re.match(anchor_segment):
                available.add(assign_match.group(1))
    return violations


class TestDerivedPropertyVariables:
    """The derived-property test recommended in three consecutive adversarial rounds."""

    def test_every_fence_variable_is_assigned_or_read_back_in_that_fence(self, fences: list[str]) -> None:
        """No fence in quality-stack.md consumes a variable nothing assigns or reads back.

        Scenario: every bash fence is a separate shell invocation, so a variable used without an in-fence assignment or
        sentinel read-back is empty at run time. This is the check that would have caught the inline ``rm -f`` and the
        doctest-fold collection fence shape before a challenger — or a post-loop re-scan — had to find them by hand.
        """
        unassigned = {i: refs for i, fence in enumerate(fences) if (refs := _fence_unassigned_var_refs(fence))}
        assert not unassigned, f"quality-stack.md fences reference unassigned vars (fence index -> vars): {unassigned}"
