"""Check the shipped Colab instructions: facts the helper decides, and the rules that guard approval and spend.

An instruction that names another flag, option or limit than the helper fails after the user approved a paid run. The
rules on who asks, when a runtime is released and which records may be removed have no code behind them: an agent that
reads a weakened one spends or deletes without an answer. Other wording is reviewed in the diff. Markdown is read line
by line; helper flags are read from the helper's own ``--help`` output.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import colab_run
import pytest

_PLUGIN = Path(__file__).resolve().parents[1]
_HELPER = _PLUGIN / "bin" / "colab_run.py"
_SKILL = _PLUGIN / "claude-skills" / "run" / "SKILL.md"
_CODEX_RUN = _PLUGIN / "codex-skills" / "run" / "SKILL.md"
_SETUP = _PLUGIN / "claude-skills" / "setup" / "SKILL.md"
_README = _PLUGIN / "README.md"
_REFERENCE = _PLUGIN / "references" / "perf-profiling.md"
_GPU_TESTS = _PLUGIN / "references" / "gpu-tests.md"


def _missing(text: str, fragments: list[str]) -> list[str]:
    """Return the fragments ``text`` does not contain."""
    return [fragment for fragment in fragments if fragment not in text]


def _lines(path: Path) -> list[str]:
    """Return the lines of a shipped Markdown file."""
    return path.read_text(encoding="utf-8").splitlines()


def _section(path: Path, heading: str) -> list[str]:
    """Return the lines under one ``## heading`` up to the next level-2 heading."""
    lines = _lines(path)
    start = lines.index(f"## {heading}") + 1
    end = next((index for index in range(start, len(lines)) if lines[index].startswith("## ")), len(lines))
    return lines[start:end]


def _help(subcommand: str) -> str:
    """Return the helper's ``--help`` text for one subcommand."""
    done = subprocess.run(
        [sys.executable, "-I", str(_HELPER), subcommand, "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.parametrize(
    ("subcommand", "flags"),
    [
        pytest.param(
            "request", ["--hw", "--worktree", "--include", "--profile-cmd", "--setup-cmd", "--auto"], id="request"
        ),
        pytest.param("job", ["--kind", "--command"], id="job"),
    ],
)
def test_agent_request_names_every_command_flag_the_run_uses(subcommand: str, flags: list[str]) -> None:
    """The Agent section's ``request`` and ``job`` lines name the flags that put the profile command in the scope.

    Each named flag must exist in the helper, so the documented call is one the helper accepts.
    """
    line = next(line for line in _section(_REFERENCE, "Agent") if f"`{subcommand} --" in line)
    assert _missing(line, flags) == []
    assert _missing(_help(subcommand), flags) == []


@pytest.mark.parametrize("path", [pytest.param(_SKILL, id="skill"), pytest.param(_REFERENCE, id="reference")])
def test_question_rule_names_options_the_helper_accepts(path: Path) -> None:
    """The question rule names exactly the header and the options, in order, that the transcript check accepts.

    The check compares both literally, so a renamed or reordered option would refuse every approval the user gives.
    """
    once, session, decline = colab_run.QUESTION_OPTIONS
    rule = f"header `{colab_run.QUESTION_HEADER}`, options exactly `{once}`, `{session}` then `{decline}` in that order"
    assert any(rule in line for line in _lines(path))


def _first_missing(path: Path, anchor: str, terms: list[str]) -> str | None:
    """Return the first term not found, in the given order, on the line holding ``anchor``; None when all are."""
    line = next(line for line in _lines(path) if anchor in line)
    position = 0
    for term in terms:
        position = line.find(term, position)
        if position < 0:
            return term
        position += len(term)
    return None


@pytest.mark.parametrize("path", [pytest.param(_SKILL, id="claude"), pytest.param(_CODEX_RUN, id="codex")])
@pytest.mark.parametrize(
    ("anchor", "terms"),
    [
        pytest.param(
            "Run `preflight`, then `request --hw <hw>",
            [
                '--profile-cmd "<cmd>"',
                "the exact command to run",
                '--setup-cmd "<setup>"',
                '--include "<path>"',
                "`--worktree` if sync will use it",
                "Add `--auto`",
                "the user did not ask for Colab",
            ],
            id="request-names-whole-scope",
        ),
        pytest.param(
            "1. After `Approve",
            [
                "run `batch --state-file",
                '--command "<cmd>"',
                "Use the exact approved profile and setup text",
                "Repeat the identical call while `NEXT=retry`",
            ],
            id="batch-only-after-approval",
        ),
        pytest.param(
            "3. For that separate route",
            ['`job --kind profile --command "<cmd>"`', "the same command text as `--profile-cmd`"],
            id="job-runs-approved-command",
        ),
        pytest.param(
            "5. Release after every measurement batch",
            [
                "before every user question",
                "after every final failure or stop, except the `LOCKED=1` cutoff",
                "runs no `down`",
                "NOT verified",
                "`RELEASE=verified` or `RELEASE=none-held`",
                "not repeat `down`",
                "`RELEASE=unverified`, follow `NEXT=`",
                "`NEXT=down` → run `down` once",
                "`NEXT=report-and-stop`",
                "`STOP_CMD=`",
                "`stop=`",
                "`check=`",
                "`CHECK_CMD=`",
                "`CANDIDATE=`",
                "then stop",
                "ask a question or start",
                "while release is unverified",
            ],
            id="release-before-question-or-stop",
        ),
        pytest.param(
            "Follow the final `NEXT=`",
            [
                "only a reply without `LOCKED=1` resets its count",
                "the job this same `batch` call printed in its own `JOB=` line",
                "keep retrying until its printed `DEADLINE=` has passed, then count it as any other holder",
                "Any other holder, including `HOLDER=call:batch`, three times in a row",
                "whether the same holder or different ones",
                "run no `down`",
                "release is NOT verified",
                "the printed `CHECK_CMD=` line",
            ],
            id="held-back-retries-end",
        ),
        pytest.param(
            "Follow the final `NEXT=`",
            [
                "`harvest-once` repeats it once, then applies step 5 and stops",
                "after `batch` with `SETUP=needed`",
                "the rerun needs the approved `--setup-cmd`",
                "after `batch` with `SNAPSHOT_MISMATCH=`",
                "the rerun is the same `batch` call",
                "Renew approval at most once per gated step",
                "again after the renewed `Approve`, apply step 5 and stop",
                "`THEN=` only after `down` returns `RELEASE=verified` or `RELEASE=none-held`",
                "With no `THEN=`, report and stop",
            ],
            id="reruns-and-renewals-bounded",
        ),
        pytest.param(
            "timeout kill with no output",
            ["same single harvest retry, except for `down`", "apply Run and Release step 5 and stop"],
            id="killed-call-retried-once",
        ),
        pytest.param(
            "ompaction with a runtime possibly held",
            ["run `down` before new work", "harvest"],
            id="release-after-compaction",
        ),
        pytest.param(
            "`FENCED=unreleased`, follow `NEXT=`",
            ["Retry `up` only after release is done"],
            id="no-new-allocation-before-release",
        ),
        pytest.param(
            "For `REGISTRY_SKIPPED=<file>`",
            [
                "the command lines the helper printed",
                "After checking assignments",
                "`airig-<run>-<number>` (an `-x` token may follow) with `<run>` exactly this run's name",
                "matches no allocation name",
                "The token is `-x` and exactly six lowercase hex digits ending the name",
                "Leave other runs' entries in place",
                "`REGISTRY_SKIPPED=registry/`",
                "restores access",
                "reruns the same call",
                "never delete or move the folder",
            ],
            id="registry-repair-removes-own-file-only",
        ),
    ],
)
def test_run_skill_states_approval_and_release_rule(path: Path, anchor: str, terms: list[str]) -> None:
    """Both run skills keep each rule on asking, spending, releasing and removing records, in its order."""
    assert _first_missing(path, anchor, terms) is None


@pytest.mark.parametrize(
    ("path", "anchor", "terms"),
    [
        pytest.param(
            _SKILL,
            "**Only the main conversation asks.**",
            ["that text unchanged", "no pre-filled answer", "Append nothing"],
            id="skill-only-lead-asks",
        ),
        pytest.param(
            _SKILL,
            "- Lead, on that return",
            ["run `down` after every return of that dispatch, a failed or timed-out one included"],
            id="skill-lead-releases-after-every-return",
        ),
        pytest.param(
            _SKILL, "Applies when", ["the lead measures on Colab", "never"], id="skill-campaign-agent-never-asks"
        ),
        pytest.param(
            _REFERENCE, "Load when", ["the lead measures on Colab", "never"], id="reference-campaign-agent-never-asks"
        ),
        pytest.param(
            _REFERENCE,
            "- No `AskUserQuestion`",
            ["no `up`, no `down`, and no `batch`", "Add `--auto` when the user did not ask for Colab"],
            id="agent-never-asks-or-allocates",
        ),
        pytest.param(
            _REFERENCE,
            "`job --kind profile",
            ['--command "<same cmd>"', "the exact `--profile-cmd` text"],
            id="agent-job-runs-approved-command",
        ),
        pytest.param(
            _REFERENCE,
            "- On `APPROVAL=no-session`",
            ["`APPROVAL=no-transcript`", "`APPROVAL=missing`", "return the remaining commands"],
            id="agent-without-approval-returns-commands",
        ),
        pytest.param(
            _REFERENCE,
            "While `HOLDER=job:<id>`",
            [
                "within this cutoff",
                "`LOCKED=1`",
                "printed in its `JOB=` line",
                "until its printed `DEADLINE=` has passed",
                "any other holder, three such answers in a row end the retries",
                "run no `down`",
                "`CHECK_CMD=`",
                "NOT verified",
                "`harvest-once` repeats it once, then hands back to the lead for `down` and stop",
                "Bash timeout kill with no output",
                "Hand back the helper output for `ask`, `request`",
            ],
            id="agent-retries-end-without-down",
        ),
        pytest.param(
            _REFERENCE,
            "Verify release per Run and Release step 5 before each question",
            ["ask its text unchanged", "nothing appended"],
            id="lead-releases-then-asks-unchanged",
        ),
        pytest.param(
            _REFERENCE,
            "- Follow the final `NEXT=` from a lead call",
            [
                "`harvest-once` repeats it once then runs `down` and stops on a second interrupt",
                "Bash timeout kill with no output",
            ],
            id="lead-retries-killed-call-once",
        ),
        pytest.param(
            _REFERENCE,
            "run the returned `up` command",
            [
                "`ORPHAN=<name>`",
                "`FENCED=unreleased`",
                "Run and Release step 5",
                "Retry `up` only after release is done",
            ],
            id="lead-releases-before-new-allocation",
        ),
        pytest.param(
            _REFERENCE,
            "- Follow Run and Release step 5 of that skill",
            [
                "after every return of that dispatch, a failed or timed-out one included",
                "`RELEASE=unverified`, follow `NEXT=`",
            ],
            id="lead-releases-after-every-return",
        ),
        pytest.param(
            _REFERENCE,
            "- A return with gated commands",
            ["`APPROVAL=no-session`", "`APPROVAL=no-transcript`", "`APPROVAL=missing`", "in order before that `down`"],
            id="lead-runs-returned-commands-before-down",
        ),
        pytest.param(
            _REFERENCE,
            "- A return needing new approval",
            [
                "Run and Release step 5 before asking",
                "On `NEXT=ask`, ask the printed question unchanged",
                "On `NEXT=request`, repeat `request` with `--hw` first",
                "at most once per gated step",
                "again after the renewed `Approve`, apply",
                "and stop",
            ],
            id="lead-renews-approval-once",
        ),
        pytest.param(
            _SETUP,
            "regardless of the probe output",
            ["`--approve`", "go directly to Step 4", "exit status"],
            id="setup-approve-goes-to-permission-merge",
        ),
        pytest.param(
            _SETUP,
            "`colab-run` question",
            [
                "Permission rules do not change run approval",
                "main conversation asks",
                "checks for the answer before allocating, uploading or running",
            ],
            id="setup-permission-is-not-approval",
        ),
        pytest.param(
            _README,
            "end retries",
            ["whether they name the same holder or different ones", "only a reply without `LOCKED=1` resets the count"],
            id="readme-held-back-retries-end",
        ),
        pytest.param(
            _README,
            "Remove only an entry named for this exact run",
            ["an optional `-x` suffix of exactly six lowercase hex digits"],
            id="readme-registry-repair-removes-own-file-only",
        ),
    ],
)
def test_handoff_and_setup_state_approval_and_release_rule(path: Path, anchor: str, terms: list[str]) -> None:
    """Each file that hands Colab work on keeps its own rules on asking, releasing and removing, in their order."""
    assert _first_missing(path, anchor, terms) is None


@pytest.mark.parametrize(
    ("path", "text"),
    [
        pytest.param(_SKILL, "colab sessions", id="claude-bare-check-command"),
        pytest.param(_CODEX_RUN, "colab sessions", id="codex-bare-check-command"),
        pytest.param(_SKILL, "RELEASED=", id="claude-detail-line-as-proof"),
        pytest.param(_CODEX_RUN, "RELEASED=", id="codex-detail-line-as-proof"),
        pytest.param(_REFERENCE, "run them in order, then `down`", id="reference-second-down-rule"),
    ],
)
def test_misleading_release_text_stays_out(path: Path, text: str) -> None:
    """No file offers a command the user cannot run, or takes anything but ``RELEASE=`` as proof of release."""
    assert not any(text in line for line in _lines(path))


def test_gpu_test_time_limits_match_helper() -> None:
    """The limits the reference tells the skill to pass are the longest the helper accepts."""
    lines = _GPU_TESTS.read_text(encoding="utf-8").splitlines()
    flags = next(line for line in lines if "--setup-timeout" in line)
    assert f"--setup-timeout {colab_run.STEP_CAP_S} --profile-timeout {colab_run.STEP_CAP_S}" in flags


def _lead_rule(path: Path) -> str:
    """Return the line holding the lead's ``NEXT=`` rules: a skill's final-``NEXT=`` line, the reference's Lead one."""
    if path == _REFERENCE:
        return next(line for line in _section(path, "Lead") if "return needing new approval" in line)
    return next(line for line in _lines(path) if "final `NEXT=`" in line)


_ALL_PROTOCOLS = [
    pytest.param(_SKILL, id="claude"),
    pytest.param(_CODEX_RUN, id="codex"),
    pytest.param(_REFERENCE, id="agent-handoff"),
]


def test_profiling_approval_renewal_checks_release_before_asking() -> None:
    """Renewal happens in the lead after release, using a fresh request only when directed."""
    agent = next(line for line in _section(_REFERENCE, "Agent") if "`harvest-once`" in line)
    lead = next(line for line in _section(_REFERENCE, "Lead") if "return needing new approval" in line)
    assert _missing(agent, ["Hand back the helper output", "`ask`", "`request`"]) == []
    assert lead.index("Run and Release step 5") < lead.index("On `NEXT=ask`")
    assert "ask the printed question unchanged" in lead
    assert "On `NEXT=request`, repeat `request` with `--hw` first" in lead


@pytest.mark.parametrize("path", _ALL_PROTOCOLS)
def test_approval_renewal_is_bounded_to_once_per_gated_step(path: Path) -> None:
    """A question that keeps failing the check is asked again once, then the workflow releases and stops.

    Without the bound, ``NEXT=ask`` after every renewed ``Approve`` makes the lead ask the user over and over.
    """
    rule = _lead_rule(path)
    assert "at most once per gated step" in rule
    assert "again after the renewed `Approve`, apply" in rule
    assert "and stop" in rule.split("at most once per gated step", 1)[1]


@pytest.mark.parametrize(
    ("section", "action"),
    [
        pytest.param("Agent", "return the remaining commands", id="agent"),
        pytest.param("Lead", "lead runs them in order", id="lead"),
    ],
)
def test_unreadable_agent_approval_returns_commands_to_lead(section: str, action: str) -> None:
    """The lead runs the commands when the agent cannot read the standing approval."""
    line = next(line for line in _section(_REFERENCE, section) if "`APPROVAL=no-session`" in line)
    assert _missing(line, ["`APPROVAL=no-transcript`", "`APPROVAL=missing`", action]) == []
