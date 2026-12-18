"""Pin the compaction contract ``/develop:plan`` writes before each gate that waits on the user.

A gate left open for hours outlives the prompt cache. Plan used to write no contract at all, so a ``/compact`` during
such a wait lost the goal, the scope findings and the plan path. Each idle gate now refreshes the contract and carries
the ``/compact`` hint in its question text; the skill clears the contract when it ends. Every plan fence that reads the
namespace sentinel also refuses an empty namespace, which would otherwise point paths at the filesystem root and let the
resolution loop's iteration cap fail open.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from _develop_shell_plugin import render_shell
from _develop_text import bash_fences, flat

_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "skills" / "plan" / "SKILL.md"
_BASH = shutil.which("bash")
_CSID = "plan-gate-test"
_NS_READ = 'IFS= read -r PLAN_NS < "${TMPDIR:-/tmp}/dev-plan-ns-current-${CSID}" 2>/dev/null || PLAN_NS=""'
_NS_GUARD = '[ -n "$PLAN_NS" ] || { echo "! BLOCKED — plan namespace sentinel missing; re-run Flag parsing"; exit 1; }'

_skip_no_bash = pytest.mark.skipif(_BASH is None, reason="bash unavailable")


def _text() -> str:
    """Return the plan skill's text."""
    return _SKILL.read_text(encoding="utf-8")


def _fences() -> list[str]:
    """Return the body of every ``bash`` fence in the plan skill."""
    return bash_fences(_text())


def _gate_fence() -> str:
    """Return the shipped idle-gate fence."""
    return next(fence for fence in _fences() if '"develop:plan" "idle gate"' in fence)


def _gate_paragraph(opening: str) -> str:
    """Return the prose block opening with ``opening``, joined into one line.

    The block runs from the line starting with ``opening`` to the next blank line, list item, heading or fence, so the
    result does not depend on where the source wraps its prose.
    """
    lines = _text().splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith(opening))
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if not line.strip() or line.startswith(("- ", "#", "```")):
            break
        block.append(line.strip())
    return " ".join(block)


@pytest.fixture
def make_namespace(tmp_path: Path) -> Callable[[dict[str, str]], Path]:
    """Return a factory creating a plan namespace directory holding the given ``{file name: content}`` files."""

    def create(files: dict[str, str]) -> Path:
        """Create ``<tmp>/ns`` with ``files`` and return it."""
        namespace = tmp_path / "ns"
        namespace.mkdir()
        for name, content in files.items():
            (namespace / name).write_text(content, encoding="utf-8", newline="\n")
        return namespace

    return create


def test_every_namespace_read_is_guarded() -> None:
    """Each fence that reads the plan namespace sentinel stops on an empty value right after reading it.

    An empty namespace would point every derived path at the filesystem root, so the guard must follow the read.
    """
    readers = [fence for fence in _fences() if _NS_READ in fence]
    assert readers
    assert all(_NS_READ + "\n" + _NS_GUARD in fence for fence in readers)


@pytest.mark.parametrize(
    "gate_opening",
    [
        pytest.param("**Breaking change gate**", id="breaking-change"),
        pytest.param("- **Blockers found**", id="challenger-blockers"),
        pytest.param("Before invoking `AskUserQuestion`, print the saved brief", id="final"),
    ],
)
def test_idle_gate_refreshes_the_contract_and_carries_the_hint(gate_opening: str) -> None:
    """Each idle gate runs the contract block and puts the ``/compact`` hint in its question text.

    An idle decision gate needs a refreshed contract so a mid-wait ``/compact`` retains the goal and plan path.
    """
    gate = _gate_paragraph(gate_opening)
    assert (re.search(r"[Rr]un the Idle-gate contract block", gate) is not None, "`/compact` hint line" in gate) == (
        True,
        True,
    )


def test_hint_text_names_the_saved_state() -> None:
    """The hint line follows the shared wording and names the path the gate block prints."""
    assert "`` Long wait? `/compact` now — plan state saved at <STATE>, resume lossless. ``" in flat(_text())


@_skip_no_bash
@pytest.mark.integration
@pytest.mark.parametrize("heading", ["## Flag parsing", "## Step 5: Final output"])
def test_plan_boundary_clears_contract(tmp_path: Path, heading: str) -> None:
    """Starting a plan clears stale state and completing the handoff clears the last idle checkpoint."""
    lines = _text().splitlines()
    start = lines.index(heading) + 1
    end = next(index for index in range(start, len(lines)) if lines[index].startswith("## "))
    block = bash_fences("\n".join(lines[start:end]))[0]
    contract = tmp_path / ".temp" / "state" / "skill-contract.md"
    contract.parent.mkdir(parents=True)
    contract.write_bytes(b"unfinished")
    (tmp_path / f"dev-plan-arguments-{_CSID}.txt").write_bytes(b"add retry")
    script = tmp_path / "boundary.sh"
    script.write_text(render_shell(block, _PLUGIN, "develop"), encoding="utf-8", newline="\n")
    env = dict(
        os.environ,
        TMPDIR=tmp_path.as_posix(),
        CLAUDE_CODE_SESSION_ID=_CSID,
        CLAUDE_PLUGIN_ROOT=_PLUGIN.as_posix(),
        PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""),
    )
    result = subprocess.run([_BASH, script.name], cwd=tmp_path, env=env, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert not contract.exists()


@_skip_no_bash
class TestIdleGateBlock:
    """The shipped idle-gate fence, run in bash against a scratch namespace."""

    def _run(self, tmp_path: Path, namespace: Path | None) -> subprocess.CompletedProcess[str]:
        """Run the gate fence with ``namespace`` recorded in the sentinel (``None`` = sentinel missing)."""
        sentinel = tmp_path / f"dev-plan-ns-current-{_CSID}"
        if namespace is not None:
            sentinel.write_text(f"{namespace.as_posix()}\n", encoding="utf-8", newline="\n")
        env = {
            **os.environ,
            "TMPDIR": tmp_path.as_posix(),
            "CLAUDE_CODE_SESSION_ID": _CSID,
            "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
            "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", ""),
        }
        return subprocess.run(
            [_BASH, "-c", _gate_fence()], capture_output=True, encoding="utf-8", env=env, cwd=tmp_path, check=False
        )

    def test_before_step_two_points_at_the_scope_file(
        self, tmp_path: Path, make_namespace: Callable[[dict[str, str]], Path]
    ) -> None:
        """Before a plan file exists the contract names the goal and scope file, and the block prints that path.

        Only the cleaned goal is recorded in the namespace, so a ``/compact`` here must resume from the scope file.
        """
        namespace = make_namespace({"clean-args": "add retry to loader \n"})
        result = self._run(tmp_path, namespace)
        contract = (tmp_path / ".temp" / "state" / "skill-contract.md").read_text(encoding="utf-8")
        assert result.returncode == 0, result.stderr
        assert f"STATE=.temp/develop/plan-scope-{_CSID}.md" in result.stdout
        assert "develop:plan" in contract
        assert "goal=add retry to loader" in contract
        assert "plan-file=not written yet" in contract

    def test_after_step_two_points_at_the_plan_file(
        self, tmp_path: Path, make_namespace: Callable[[dict[str, str]], Path]
    ) -> None:
        """Once Step 2 persisted the plan path, the contract and the printed state both name the plan file.

        From then on the plan file, not the scope file, is the state a resumed session must re-read.
        """
        namespace = make_namespace({"clean-args": "add retry \n", "plan-file": ".plans/active/plan_add-retry.md\n"})
        result = self._run(tmp_path, namespace)
        contract = (tmp_path / ".temp" / "state" / "skill-contract.md").read_text(encoding="utf-8")
        assert "STATE=.plans/active/plan_add-retry.md" in result.stdout
        assert "plan-file=.plans/active/plan_add-retry.md" in contract

    def test_missing_namespace_blocks_without_writing(self, tmp_path: Path) -> None:
        """A lost namespace sentinel stops the block before any contract is written.

        Writing a contract from an empty namespace would record a goal and plan path that do not exist.
        """
        result = self._run(tmp_path, None)
        assert (result.returncode, "! BLOCKED" in result.stdout) == (1, True)
        assert not (tmp_path / ".temp" / "state" / "skill-contract.md").exists()
