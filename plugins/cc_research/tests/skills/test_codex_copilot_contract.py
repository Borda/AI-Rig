"""Check the co-pilot's combined-change-set exception and its quota-stop contract."""

from pathlib import Path

import pytest
from _research_text import list_after as _list_after

_PLUGIN = Path(__file__).resolve().parents[2]
_COPILOT = _PLUGIN / "skills/run/modes/codex-copilot.md"
_RUN_SKILL = _PLUGIN / "skills/run/SKILL.md"
_RESUME = _PLUGIN / "skills/run/modes/resume.md"


def _lines(path: Path) -> list[str]:
    """Return the Markdown file's lines without their trailing newlines."""
    return path.read_text(encoding="utf-8").splitlines()


def _unclassified_rule() -> str:
    """Return the outcome bullet that keeps every other stop on today's path."""
    return next(line for line in _lines(_COPILOT) if line.startswith("- Not classified"))


def _r7_section() -> list[str]:
    """Return the lines of run Step R7, up to the next top-level heading."""
    lines = _lines(_RUN_SKILL)
    start = next(index for index, line in enumerate(lines) if line.startswith("### Step R7:"))
    end = next(index for index in range(start + 1, len(lines)) if lines[index].startswith("## "))
    return lines[start:end]


def _r7_quota_rule() -> str:
    """Return the R7 lead line that ends delegation on a harness quota fault."""
    return next(
        line
        for line in _r7_section()
        if line.startswith("A delegation call that ends on a harness-classified quota stop")
    )


def _r7_quota_steps() -> list[str]:
    """Return the ordered numbered steps that follow the R7 quota lead line, in document order."""
    section = _r7_section()
    steps: list[str] = []
    for line in section[section.index(_r7_quota_rule()) + 1 :]:
        if not line.strip():
            if steps:
                break
            continue
        if not line[:1].isdigit():
            break
        steps.append(line)
    return steps


def _r7_quota_step(literal: str) -> int:
    """Return the position of the R7 quota step containing ``literal``."""
    return next(index for index, step in enumerate(_r7_quota_steps()) if literal in step)


def _resume_lift_index() -> int:
    """Return the index of the resume-mode lead line that lifts a stored quota stop."""
    return next(
        i for i, line in enumerate(_lines(_RESUME)) if line.strip().startswith("**Lift a stored Codex quota stop**")
    )


def _resume_lift_bullets() -> list[str]:
    """Return the bullets under the resume-mode quota-lift lead line."""
    return _list_after(_lines(_RESUME), _resume_lift_index())


def _approval_items() -> list[str]:
    """Return the co-pilot dispatch approval bullets: the first line naming a recorded user decision and its list."""
    lines = _lines(_COPILOT)
    start = next(i for i, line in enumerate(lines) if "recorded user decision" in line)
    return [lines[start].strip(), *_list_after(lines, start)]


def test_clean_tree_exception_preserves_existing_safeguards() -> None:
    """The exception retains path limits, the snapshot, review, proof, and commit ownership."""
    lines = (_PLUGIN / "skills/run/modes/codex-copilot.md").read_text(encoding="utf-8").splitlines()
    exception = next(line for line in lines if line.startswith("> **Clean-tree exception.**"))
    assert "All other checklist steps remain in force" in exception
    assert "owned paths" in exception
    assert "`scope_files`" in exception
    assert "iteration-start SHA snapshot" in exception
    assert "Phase 3 scope check" in exception
    assert "read the full combined diff" in exception
    assert "run the actual proof commands" in exception
    assert "the bridge never commits" in exception


class TestQuotaStop:
    """A harness-classified quota stop disables Codex for the rest of the run and the loop continues in-house."""

    def test_verdict_text_never_decides(self) -> None:
        """Verdict, blockers and the bridge's ``!

        BLOCKED`` line are prose a peer can forge, so they never classify.
        """
        rule = _unclassified_rule()
        assert "verdict or `blockers` text" in rule
        assert "never decide" in rule

    def test_r7_quota_stop_is_persisted_before_remaining_tasks_are_listed(self) -> None:
        """An R7 quota stop is written to codex-state first, so compaction or re-entry cannot lose it.

        The first quota fault can occur inside R7 (run without ``--codex``, or a co-pilot never blocked); the in-context
        stop alone would let a re-entered R7 pass its pre-check and dispatch again. The rule must order the persist step
        before listing the remaining tasks, and a ``blocked`` bump block on the run's codex-state must follow the rule.
        """
        section = _r7_section()
        after_steps = section[section.index(_r7_quota_steps()[-1]) + 1 :]
        block = next(line for line in after_steps if 'codex_state.py" bump' in line)
        persist = _r7_quota_step("persist it with the block below")
        assert persist < _r7_quota_step("dispatch no further delegation task")
        assert persist < _r7_quota_step("List the remaining tasks as not delegated")
        assert '--state ".experiments/state/${RUN_ID}/codex-state" --outcome blocked' in block


class TestQuotaLift:
    """A stored quota stop is lifted only by the user's own ``--codex`` on a resume of the same run."""

    @pytest.mark.parametrize(
        "terms",
        [
            pytest.param(
                (
                    "this invocation's own arguments carry a typed `--codex`",
                    "new approval",
                    "`codex_state.py arm`",
                ),
                id="typed-codex-approves",
            ),
            pytest.param(
                ("- Run the block below on every resume", "`codex_state.py unblock` decides"), id="helper-decides"
            ),
            pytest.param(("restored from `flags`", "never approves the lift"), id="restored-flag"),
            pytest.param(("resume without it", "never approves the lift"), id="resume-without-codex"),
            pytest.param(("another skill's or agent's resume", "never passes `--codex`"), id="internal-invocation"),
            pytest.param(
                (
                    "recorded later in this session spends that approval",
                    "re-running the block after a compaction",
                ),
                id="later-stop-spends-approval",
            ),
        ],
    )
    def test_lift_rule_states(self, terms: tuple[str, ...]) -> None:
        """One bullet under the lift rule keeps each condition for turning Codex on again after a quota stop.

        Only ``--codex`` typed in this resume request is a new user approval, and ``codex_state.py`` decides, not the
        model. Code cannot tell a skill's resume from the user's, so that case stays an instruction.
        """
        assert any(all(term in item for term in terms) for item in _resume_lift_bullets())

    def test_arguments_are_read_in_the_run_skill(self) -> None:
        """The ``arm`` call carrying ``$ARGUMENTS`` lives in ``run/SKILL.md`` Resume Mode, before ``resume.md`` loads.

        The host substitutes ``$ARGUMENTS`` only in the skill file itself; inside a mode file loaded by a command it is
        an unset shell variable, so an argument check there would refuse every lift.
        """
        lines = _lines(_RUN_SKILL)
        start = lines.index("## Resume Mode")
        end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("## "))
        arm = next(i for i in range(start, end) if 'codex_state.py" arm -- "$ARGUMENTS"' in lines[i])
        loader = next(i for i in range(start, end) if 'modes/resume.md"' in lines[i])
        assert arm < loader
        assert not any("$ARGUMENTS" in line for line in _lines(_RESUME) if "codex_state.py" in line)

    def test_lift_block_precedes_r2_and_the_loop(self) -> None:
        """A fixed ``codex_state.py unblock`` block on the run's codex-state follows the lead, before R2 and the
        loop."""
        lines = _lines(_RESUME)
        lead = _resume_lift_index()
        block = next(line for line in lines[lead:] if 'codex_state.py" unblock' in line)
        rerun_r2 = next(i for i, line in enumerate(lines) if "**Re-run R2**" in line)
        loop = next(i for i, line in enumerate(lines) if "**Continue restored mode**" in line)
        assert '--state ".experiments/state/${RUN_ID}/codex-state"' in block
        assert lead < lines.index(block) < rerun_r2 < loop

    def test_approval_names_the_lift(self) -> None:
        """The co-pilot approval list says the same direct request lifts a stored stop and a restored flag does not."""
        items = _approval_items()
        assert any("lifts a stored quota stop" in item and "restored flag" in item for item in items)

    def test_gate_names_the_lift(self) -> None:
        """The quota gate item says the stop holds until the user's own resume with ``--codex`` lifts it."""
        gate = next(line for line in _lines(_COPILOT) if line.startswith("> 3. **Quota stop**"))
        assert "until" in gate
        assert "lifts it" in gate
