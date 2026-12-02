"""Pin that every run-record key a resume rule names has a writer in the shipped mode files.

A resume reads ``scope`` and ``decisions`` instead of re-deriving state. A rule that names a key nothing records sends
the run down the wrong route after a compaction: a tests/CI or docs-typing review resumed past Step 2 used to lose its
``PR_TYPE``, ``DOCS_TYPING_MODE`` and ``TESTS_CI_MODE`` flags and route as CODE. This file collects the keys the resolve
and review instructions name (```scope.<key>``` / ```decisions.<key>```) and the keys their fences write.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_SKILLS = Path(__file__).resolve().parent.parent / "skills"
_FILES = sorted([*_SKILLS.glob("resolve/**/*.md"), *_SKILLS.glob("review/**/*.md")])
_NAMED = re.compile(r"`(scope|decisions)\.([A-Za-z0-9_-]+)")
_DECISION_WRITE = re.compile(r"--decision ([A-Za-z0-9_-]+)")
_SCOPE_KEY = re.compile(r"""(?:^|[{,\s])"?([a-z][a-z0-9_]*)"?\s*:""")
_REVIEW_FLAGS = ("PR_TYPE", "DOCS_TYPING_MODE", "TESTS_CI_MODE", "CICD_ONLY_MODE", "DOCS_ONLY_MODE", "DOCS_CICD_MODE")


def _fences(text: str) -> list[str]:
    """Return every ``bash`` fence body in ``text``."""
    fences: list[str] = []
    body: list[str] | None = None
    for line in text.splitlines():
        if body is None and line.strip() == "```bash":
            body = []
        elif body is not None and line.strip() == "```":
            fences.append("\n".join(body))
            body = None
        elif body is not None:
            body.append(line)
    return fences


def _written(texts: list[str]) -> dict[str, set[str]]:
    """Return the decision names and scope keys the fences of ``texts`` record."""
    fences = [fence for text in texts for fence in _fences(text)]
    decisions = {name for fence in fences for name in _DECISION_WRITE.findall(fence)}
    scope = {key for fence in fences if "--section scope" in fence for key in _SCOPE_KEY.findall(fence)}
    return {"decisions": decisions, "scope": scope}


def _unwritten(texts: list[str]) -> list[str]:
    """Return every ``section.key`` a rule names that no fence records."""
    written = _written(texts)
    named = {(section, key) for text in texts for section, key in _NAMED.findall(text)}
    return sorted(f"{section}.{key}" for section, key in named if key not in written[section])


def test_every_named_record_key_has_a_writer() -> None:
    """No resume or state rule names a ``scope`` or ``decisions`` key that no fence records."""
    assert _unwritten([path.read_text(encoding="utf-8") for path in _FILES]) == []


@pytest.mark.parametrize("flag", _REVIEW_FLAGS)
def test_review_mode_flag_is_read_and_recorded(flag: str) -> None:
    """Each Step 1 mode flag is read from its state file and stored under its lowercase scope key."""
    launch = (_SKILLS / "review" / "modes" / "agent-launch.md").read_text(encoding="utf-8")
    assert f"{flag}) {flag}=$_SV" in launch
    assert f'--arg {flag.lower()} "${flag}"' in launch
    assert f"`scope.{flag.lower()}`" in (_SKILLS / "review" / "modes" / "scope-detection.md").read_text("utf-8")


def test_reply_mode_reaches_the_record() -> None:
    """A full review run with ``--reply`` records its delivery mode for the Step 8 resume."""
    launch = (_SKILLS / "review" / "modes" / "agent-launch.md").read_text(encoding="utf-8")
    assert '--arg reply_mode "$REPLY_MODE"' in launch


def test_report_mode_parse_records_the_intake_decision() -> None:
    """The report-only route mirrors the degraded-intake decision, as the intake gate's run-record rule promises."""
    text = (_SKILLS / "resolve" / "modes" / "report-intelligence.md").read_text(encoding="utf-8")
    assert any("--decision intake-degraded" in fence for fence in _fences(text))


def test_checker_flags_a_key_without_writer() -> None:
    """A rule naming a key nothing records fails the check, so a passing run is not vacuous."""
    rule = "Resume: read `scope.pr_type` from the record.\n```bash\nrun_record.py set --section scope --value x\n```\n"
    assert _unwritten([rule]) == ["scope.pr_type"]


_EARLIER_MODES = {
    ("resolve", "dispatch-phase3"): ("dispatch-prelude", "dispatch-coordination", "dispatch-phase2"),
    ("resolve", "final-report"): ("report-intelligence", "item-selection", "dispatch-prelude", "lint-qa-gate"),
    ("resolve", "lint-qa-gate"): (),
    ("resolve", "report-intake"): ("report-intelligence", "report-merge"),
    ("review", "acceptance-gate"): ("agent-launch",),
    ("review", "fill-gaps"): ("agent-launch",),
    ("review", "post-agent"): ("agent-launch",),
    ("review", "reply"): ("agent-launch",),
}


def _late_keys(earlier: list[str], rule: str) -> list[str]:
    """Find named keys the reader can reach before their writers."""
    return sorted(set(_unwritten([*earlier, rule])) & {f"{s}.{k}" for s, k in _NAMED.findall(rule)})


@pytest.mark.parametrize(
    ("skill", "mode", "earlier_modes"),
    [pytest.param(skill, mode, earlier, id=f"{skill}-{mode}") for (skill, mode), earlier in _EARLIER_MODES.items()],
)
def test_resume_keys_have_earlier_writers(skill: str, mode: str, earlier_modes: tuple[str, ...]) -> None:
    """In workflow order, require each named resume key to have been written before its rule."""
    modes = _SKILLS / skill / "modes"
    earlier = [(modes / f"{name}.md").read_text(encoding="utf-8") for name in earlier_modes]
    lines = (modes / f"{mode}.md").read_text(encoding="utf-8").splitlines()
    rules = [(index, line) for index, line in enumerate(lines) if "resume" in line.lower() and _NAMED.search(line)]
    for index, rule in rules:
        assert _late_keys([*earlier, "\n".join(lines[:index])], rule) == [], rule


def test_checker_refuses_a_writer_after_its_reader() -> None:
    """A later writer cannot make a preceding resume rule usable."""
    write = " ```bash\npython run_record.py set --decision base-sha --step base --value-stdin\n```\n"
    rule = "Resume with `decisions.base-sha`."
    assert _unwritten([rule, write]) == []
    assert _late_keys([], rule) == ["decisions.base-sha"]
    assert _late_keys([write], rule) == []


def test_every_resolve_route_records_its_parse_mode_at_intake() -> None:
    """Both intake routes persist the selected run mode before any phase resumes."""
    modes = _SKILLS / "resolve" / "modes"
    for mode in ("report-intelligence", "pr-intelligence"):
        assert "run_mode" in _written([(modes / f"{mode}.md").read_text(encoding="utf-8")])["scope"], mode


def test_no_merge_route_records_the_base_before_phase_work() -> None:
    """The ordinary dispatch prelude saves the reset anchor even when coordination has no merge."""
    prelude = (_SKILLS / "resolve" / "modes" / "dispatch-prelude.md").read_text(encoding="utf-8")
    assert "base-sha" in _written([prelude])["decisions"]
