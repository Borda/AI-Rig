"""Pin the Colab handoff that the ``run`` skill and the profiling reference hand to agents and the lead.

An agent's ``request`` must carry every command the approved run executes, or the first gated call refuses after the
user approved and paid for an allocation. A missing transcript and a renewed approval need different handling, and the
skill releases a runtime held across a compaction. Markdown is read line by line; helper flags are read from the
helper's own ``--help`` output.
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


def test_agent_job_runs_the_approved_profile_command() -> None:
    """The profile job runs the same command text the request approved, the only text whose hash is in the scope."""
    line = next(line for line in _section(_REFERENCE, "Agent") if "`job --kind profile" in line)
    assert '--command "<same cmd>"' in line


@pytest.mark.parametrize("skill", [pytest.param(_SKILL, id="claude"), pytest.param(_CODEX_RUN, id="codex")])
def test_direct_batch_uses_requested_profile_command(skill: Path) -> None:
    """Direct runs use the approved profile and setup text, and resume the identical batch while it is running."""
    request = next(line for line in _section(skill, "Approval") if "preflight" in line)
    batch = next(line for line in _section(skill, "Run and Release") if line.startswith("1."))
    job = next(line for line in _section(skill, "Run and Release") if line.startswith("3."))

    assert _missing(request, ['--profile-cmd "<cmd>"', '--setup-cmd "<setup>"', '--include "<path>"']) == []
    assert (
        _missing(
            batch,
            [
                "After `Approve",
                "`batch --state-file",
                '--command "<cmd>"',
                '--setup-cmd "<setup>"',
                "--worktree",
                "--fetch <path>",
                "exact approved profile and setup text",
                "identical call",
                "`NEXT=retry`",
            ],
        )
        == []
    )
    assert 'job --kind profile --command "<cmd>"' in job
    assert "same" in job


@pytest.mark.parametrize(
    ("path", "section"),
    [
        pytest.param(_SKILL, "Detection", id="claude-run"),
        pytest.param(_CODEX_RUN, "Detection", id="codex-run"),
        pytest.param(_REFERENCE, "Agent", id="agent-handoff"),
    ],
)
def test_explicit_run_probes_with_auto_disabled(path: Path, section: str) -> None:
    """An explicit request gets readiness and hardware from an explicit probe for either accelerator family."""
    line = next(line for line in _section(path, section) if "available --need gpu" in line)
    assert "available --explicit --need gpu" in line
    assert "available --explicit --need tpu" in line
    assert "user asked for Colab" in line


def test_claude_lead_passes_explicit_colab_handoff_in_spawn_prompt() -> None:
    """Explicit delegated work gets the user's intent and both paths even when the automatic note is off."""
    handoff = _section(_SKILL, "Agent Handoff")
    assert any(
        all(
            fragment in line
            for fragment in (
                "lead",
                "user asked for Colab",
                "every spawn prompt",
                "absolute paths",
                "${CLAUDE_PLUGIN_ROOT}/references/perf-profiling.md",
                "${CLAUDE_PLUGIN_ROOT}/bin/colab_run.py",
                "`COLAB_AUTO=off`",
            )
        )
        for line in handoff
    )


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


def test_profiling_approval_renewal_checks_release_before_asking() -> None:
    """Renewal happens in the lead after release, using a fresh request only when directed."""
    agent = next(line for line in _section(_REFERENCE, "Agent") if "`harvest-once`" in line)
    lead = next(line for line in _section(_REFERENCE, "Lead") if "return needing new approval" in line)
    assert _missing(agent, ["Hand back the helper output", "`ask`", "`request`"]) == []
    assert lead.index("Run and Release step 5") < lead.index("On `NEXT=ask`")
    assert "ask the printed question unchanged" in lead
    assert "On `NEXT=request`, repeat `request` with `--hw` first" in lead


def test_lead_runs_returned_commands_before_down() -> None:
    """The lead's two release bullets agree: returned gated commands run first, then the one ``down``."""
    lead = " ".join(" ".join(_section(_REFERENCE, "Lead")).split())
    assert "runs them in order before that `down`" in lead
    assert "run them in order, then `down`" not in lead


def test_request_hardware_follows_the_need() -> None:
    """Requests use explicitly requested hardware or the availability default for the accelerator family."""
    probe = next(line for line in _section(_SKILL, "Detection") if line.startswith("2."))
    detection = next(line for line in _section(_SKILL, "Detection") if line.startswith("5. Hardware"))
    approval = next(line for line in _section(_SKILL, "Approval") if line.startswith("- Run `preflight`"))
    agent = next(line for line in _section(_REFERENCE, "Agent") if "`request --" in line)
    assert _missing(probe, ["`available --need gpu`", "`available --need tpu`"]) == []
    assert "`hw=` printed by step 2" in detection
    assert "Without `--hw`, the helper reports `USAGE=error`" in detection
    assert "explicitly requested hardware as `request --hw`" in detection
    assert "`request --hw <hw>" in approval
    assert "with the type selected in Detection step 5" in approval
    assert "report `REFUSED=limit`" in approval
    assert "Use the explicitly requested type when given" in agent
    assert "Without `--hw`, the helper reports `USAGE=error`" in agent


def test_local_device_skips_automatic_colab_only() -> None:
    """A local device handles automatic work while an explicit request still probes Colab."""
    detection = next(line for line in _section(_SKILL, "Detection") if line.startswith("1. `local-accel`"))
    assert "local device satisfies the automatic route → run locally" in detection
    assert "When the user asked for Colab, continue to `available` even with a local device" in detection


def test_diagram_shows_local_fallback_and_explicit_gate() -> None:
    """The diagram's local branch is automatic and an unavailable Colab can fall back locally."""
    lines = _lines(_PLUGIN / "assets/images/run-arch.svg")
    assert any(">Local device · automatic route</text>" in line for line in lines)
    assert any(">run locally or stop</text>" in line for line in lines)


@pytest.mark.parametrize(
    ("path", "prefix"),
    [
        pytest.param(_REFERENCE, "Load when", id="reference-load"),
        pytest.param(_SKILL, "Applies when", id="skill-scope"),
    ],
)
def test_campaign_agents_never_request_colab(path: Path, prefix: str) -> None:
    """An agent a skill spawns into its own Colab campaign never loads the handoff: the campaign lead measures.

    A second request under the campaign's state file voids the standing approval and asks the user again.
    """
    line = next(line for line in _lines(path) if line.startswith(prefix))
    assert "the lead measures on Colab" in line
    assert "never" in line.split("the lead measures on Colab")[1]


@pytest.mark.parametrize(
    ("path", "fragments"),
    [
        pytest.param(
            _SKILL,
            [
                "**Only the main conversation asks.**",
                "header `colab-run`, options exactly `Approve once`, `Approve agent session` then `Decline` in that order, no pre-filled answer",
                "Append nothing",
                "run `down` after every return of that dispatch, a failed or timed-out one included",
            ],
            id="skill",
        ),
        pytest.param(
            _REFERENCE,
            [
                "No `AskUserQuestion`, no `up`, no `down`, and no `batch`",
                "header `colab-run`, options exactly `Approve once`, `Approve agent session` then `Decline` in that order, nothing appended",
                "after every return of that dispatch, a failed or timed-out one included",
            ],
            id="reference",
        ),
    ],
)
def test_colab_question_stays_with_the_lead(path: Path, fragments: list[str]) -> None:
    """The approval question keeps its header, its two options and its owner in every file that states it.

    Only the main conversation can answer an ``AskUserQuestion`` the helper accepts, so agents hand the question back
    and the lead asks it unchanged and always releases the runtime after the agent returns.
    """
    text = " ".join(path.read_text(encoding="utf-8").split())
    assert _missing(text, fragments) == []


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(_SKILL, id="claude"),
        pytest.param(_CODEX_RUN, id="codex"),
    ],
)
def test_run_skill_follows_release_next_before_question(path: Path) -> None:
    """The skills follow the helper's release action before starting any question or new work."""
    line = next(line for line in _section(path, "Run and Release") if line.startswith("5. Release"))
    assert "`RELEASE=`" in line
    assert all(state in line for state in ("verified", "none-held", "unverified"))
    assert "do not repeat `down`" in line.lower()
    assert "follow `NEXT=`" in line
    assert "`NEXT=down` → run `down` once" in line
    actions = next(candidate for candidate in _lines(path) if "final `NEXT=`" in candidate)
    assert "original call's `THEN=` only after `down` returns `RELEASE=verified` or `RELEASE=none-held`" in actions
    assert "With no `THEN=`, report and stop" in actions
    stop = line.split("`NEXT=report-and-stop`", 1)[1]
    # ``check=`` rides on ``PENDING=`` lines: without it an unresolved intent is reported with no command to find it.
    assert all(
        token in stop for token in ("`STOP_CMD=`", "`stop=`", "`check=`", "`CHECK_CMD=`", "`CANDIDATE=`", "then stop")
    )
    assert "ask a question" in stop.lower()
    recovery = next(line for line in _section(path, "Failures") if "`ORPHAN=<name>`" in line)
    assert "`FENCED=unreleased`" in recovery
    assert recovery.index("follow `NEXT=`") < recovery.index("Retry `up` only after release is done")
    assert not any("RELEASED=" in candidate for candidate in _lines(path))


@pytest.mark.parametrize("path", [pytest.param(_SKILL, id="claude"), pytest.param(_CODEX_RUN, id="codex")])
def test_interrupted_call_gets_one_harvest_retry_then_release(path: Path) -> None:
    """A killed call is retried once; a second kill goes to release instead of looping on the same call."""
    timeout = next(line for line in _lines(path) if "timeout kill with no output" in line)
    actions = next(line for line in _lines(path) if "final `NEXT=`" in line)
    assert "`harvest-once` repeats it once, then applies step 5 and stops" in actions
    assert "same single harvest retry, except for `down`" in timeout
    assert "apply Run and Release step 5 and stop" in timeout


def test_profiling_lead_follows_helper_release_next() -> None:
    """The profiling lead delegates the release action to the run skill, including after an up refusal."""
    lead = _section(_REFERENCE, "Lead")
    release = next(line for line in lead if line.startswith("- Follow Run and Release"))
    assert "follow `NEXT=`" in release
    up = next(line for line in lead if "returned `up`" in line)
    assert all(token in up for token in ("`ORPHAN=<name>`", "`FENCED=unreleased`", "Run and Release step 5"))
    assert "Retry `up` only after release is done" in up


def test_skill_runs_approved_setup_after_each_sync() -> None:
    """The skill runs approved setup after every sync and recovers a job that still needs setup."""
    sync = next(line for line in _section(_SKILL, "Run and Release") if line.startswith("2. For manual use"))
    actions = next(line for line in _lines(_SKILL) if "final `NEXT=`" in line)
    assert "approved `setup` command after every sync" in sync
    assert "`setup` runs approved setup, then the same job" in actions


def test_agent_fetch_retries_lock_and_retains_output_ends() -> None:
    """The profiler keeps key results where VM-side truncation leaves them and retries when the runtime is locked."""
    line = next(line for line in _section(_REFERENCE, "Agent") if "truncated=1" in line)
    assert "over 10 MB on the VM before download" in line
    assert "`FETCHED=... truncated=1`" in line
    assert "near the start or end" in line
    actions = next(line for line in _section(_REFERENCE, "Agent") if "final `NEXT=`" in line)
    assert "`retry` repeats the same call with the same arguments, including a locked `fetch`, within this cutoff" in (
        actions
    )


def test_agent_held_back_retries_bounded() -> None:
    """The agent's retries of a held-back call end: its own job's deadline, else three answers in a row.

    A held-back call answers at once, so unbounded retries would spin until the holder ended; the cutoff hands the
    output back with its check command and runs no ``down``, which could stop another call's work.
    """
    actions = next(line for line in _section(_REFERENCE, "Agent") if "final `NEXT=`" in line)
    cutoff = actions.split("within this cutoff:", 1)[1].split("`harvest-once`", 1)[0]
    assert "`LOCKED=1`" in cutoff
    own = cutoff.split("While `HOLDER=job:<id>`", 1)[1].split(". ", 1)[0]
    assert "printed in its `JOB=` line" in own
    assert "until its printed `DEADLINE=` has passed" in own
    other = cutoff.split("for any other holder", 1)[1]
    assert "three such answers in a row end the retries" in other
    assert "run no `down`" in other
    assert "`CHECK_CMD=`" in other
    assert "NOT verified" in other


@pytest.mark.parametrize(
    ("section", "action"),
    [
        pytest.param("Agent", "hands back to the lead for `down` and stop", id="agent"),
        pytest.param("Lead", "runs `down` and stops on a second interrupt", id="lead"),
    ],
)
def test_handoff_retries_same_call_after_helper_termination(section: str, action: str) -> None:
    """A terminated helper dropped its lock and is replayed via the same command before cleanup."""
    line = next(line for line in _section(_REFERENCE, section) if "`harvest-once`" in line)
    assert "`harvest-once` repeats it once" in line
    assert "Bash timeout kill with no output" in line
    assert action in line


_ALL_PROTOCOLS = [
    pytest.param(_SKILL, id="claude"),
    pytest.param(_CODEX_RUN, id="codex"),
    pytest.param(_REFERENCE, id="agent-handoff"),
]


def _lead_rule(path: Path) -> str:
    """Return the line holding the lead's ``NEXT=`` rules: a skill's final-``NEXT=`` line, the reference's Lead one."""
    if path == _REFERENCE:
        return next(line for line in _section(path, "Lead") if "return needing new approval" in line)
    return next(line for line in _lines(path) if "final `NEXT=`" in line)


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
    ("path", "section", "marker"),
    [
        pytest.param(_SKILL, "Approval", "- Run `preflight`", id="claude"),
        pytest.param(_CODEX_RUN, "Approval", "1. Run `preflight`", id="codex"),
        pytest.param(_REFERENCE, "Agent", "- No `AskUserQuestion`", id="agent-handoff"),
    ],
)
def test_automatic_detection_requests_with_auto_flag(path: Path, section: str, marker: str) -> None:
    """A run chosen automatically passes ``--auto``, so the approval question says Colab was not requested."""
    line = next(line for line in _section(path, section) if line.startswith(marker))
    assert "`--auto`" in line
    assert "user did not ask for Colab" in line


_RUN_SKILLS = [pytest.param(_SKILL, id="claude"), pytest.param(_CODEX_RUN, id="codex")]


def _holder_rule(path: Path, opening: str) -> str:
    """Return the sentence of a run skill's ``NEXT=`` rules opening with ``opening``: one ``HOLDER=`` shape's rule."""
    return next(sentence for sentence in _lead_rule(path).split(". ") if sentence.startswith(opening))


@pytest.mark.parametrize("path", _RUN_SKILLS)
def test_locked_call_held_by_own_batch_job_retries_until_deadline(path: Path) -> None:
    """A ``batch`` held back by the job it started keeps retrying through that job's deadline."""
    rule = _holder_rule(path, "`HOLDER=job:<id>`")
    assert "the job this same `batch` call printed in its own `JOB=` line" in rule
    assert "keep retrying until its printed `DEADLINE=` has passed" in rule
    assert "count it as any other holder" in rule


@pytest.mark.parametrize("path", _RUN_SKILLS)
def test_locked_call_held_by_other_work_reports_release_unverified(path: Path) -> None:
    """Three answers naming any other holder end the retries with release reported as not verified.

    Another batch may keep the runtime. The user gets the helper's check command and the call to retry.
    """
    rule = _holder_rule(path, "Any other holder")
    assert "three times in a row" in rule
    assert "run no `down`" in rule
    assert "release is NOT verified" in rule
    assert "including `HOLDER=call:batch`" in rule
    assert "the printed `CHECK_CMD=` line" in rule
    assert "releases it itself" not in _lead_rule(path)


@pytest.mark.parametrize("path", _RUN_SKILLS)
def test_release_step_names_locked_cutoff_exception(path: Path) -> None:
    """Step 5's release-at-every-stop rule names the ``LOCKED=1`` cutoff, which runs no ``down``, as its exception.

    The agent's separate route bounds its held-back retries the same way (``test_agent_held_back_retries_bounded``).
    """
    release = next(line for line in _section(path, "Run and Release") if line.startswith("5. Release"))
    exception = release.split("except the `LOCKED=1` cutoff", 1)[1].split(". ", 1)[0]
    assert "runs no `down`" in exception
    assert "NOT verified" in exception


@pytest.mark.parametrize("path", [pytest.param(_SKILL, id="claude"), pytest.param(_CODEX_RUN, id="codex")])
def test_setup_or_sync_after_batch_release_stops_and_names_the_rerun(path: Path) -> None:
    """The helper answers ``report-and-stop`` once ``batch`` has released, so the skill names the rerun and stops.

    A standalone ``setup`` or ``sync`` would need a held runtime and only fail with a usage error. The rerun follows
    the marker: a missing setup needs the approved ``--setup-cmd``, while a runtime that held another snapshot needs
    only the same ``batch`` call, whose sync uploads again; naming a setup command there could exceed the approval.
    """
    rule = _lead_rule(path)
    assert "A needed setup or sync after a call that released its runtime prints `NEXT=report-and-stop`" in rule
    setup = rule.split("after `batch` with `SETUP=needed`", 1)[1].split(";", 1)[0]
    snapshot = rule.split("after `batch` with `SNAPSHOT_MISMATCH=`", 1)[1].split(". ", 1)[0]
    assert "tell the user the rerun needs the approved `--setup-cmd`" in setup
    assert "the rerun is the same `batch` call" in snapshot
    assert "--setup-cmd" not in snapshot
    assert "run `batch` again once" not in rule


@pytest.mark.parametrize("path", [pytest.param(_SKILL, id="claude"), pytest.param(_CODEX_RUN, id="codex")])
def test_registry_skipped_shows_helper_commands_only(path: Path) -> None:
    """An unreadable registry file gets the helper's printed commands, never a bare ``colab`` the user cannot run."""
    line = next(line for line in _section(path, "Failures") if "`REGISTRY_SKIPPED=<file>`" in line)
    assert "command lines the helper printed" in line
    assert "colab sessions" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("path", [pytest.param(_SKILL, id="claude"), pytest.param(_CODEX_RUN, id="codex")])
def test_registry_repair_removes_only_named_file(path: Path) -> None:
    """Repairing an unreadable registry never erases the records of other runs.

    The helper prints ``REGISTRY_SKIPPED=registry/`` for a folder it cannot list, a missing permission included, while
    the folder still holds every other run's allocation records: the user restores access and the same call rescans. A
    named entry can be removed after checking assignments when it belongs to this run or has no allocation name.
    """
    line = next(line for line in _section(path, "Failures") if "`REGISTRY_SKIPPED=<file>`" in line)
    assert "file or folder" not in line
    named = line.split("`REGISTRY_SKIPPED=registry/`", 1)[0]
    assert "After checking assignments" in named
    assert "`airig-<run>-<number>` (an `-x` token may follow) with `<run>` exactly this run's name" in named
    assert "matches no allocation name" in named
    assert "Leave other runs' entries in place" in named
    folder = line.split("`REGISTRY_SKIPPED=registry/`", 1)[1].split(". ", 1)[0]
    assert "restores access" in folder
    assert "reruns the same call" in folder
    assert "never delete or move the folder" in folder


@pytest.mark.parametrize("path", _RUN_SKILLS)
def test_report_shows_unsaved_result_lines(path: Path) -> None:
    """Report an unsaved result without claiming the remote job completed."""
    note = next(line for line in _lines(path) if "`KEPT=`" in line)
    assert "Show every `UNSAVED=job:<id>` line" in note
    assert "job completion may be unknown" in note
    assert "`WARN=`" in note


def test_skill_releases_runtime_held_across_compaction() -> None:
    """After a compaction the lead releases a held runtime unless it is harvesting a running job."""
    step = next(line for line in _section(_SKILL, "Run and Release") if "compaction" in line)
    assert "`down`" in step
    assert "harvest" in step


@pytest.mark.parametrize("path", _RUN_SKILLS)
def test_locked_cutoff_counts_held_back_replies_across_holders(path: Path) -> None:
    """Held-back replies count toward one cutoff whichever holders they name; only a reply not held back resets it.

    Counted per holder, holders that take turns (another session's ``sync``, then a job) never make three in a row, so
    the skill would retry without end instead of stopping with release reported as not verified.
    """
    rule = _lead_rule(path)
    assert "counts its retries by that holder" not in rule
    assert "only a reply without `LOCKED=1` resets its count" in rule
    assert "three times in a row, whether the same holder or different ones:" in _holder_rule(path, "Any other holder")


def test_readme_locked_cutoff_counts_held_back_replies_across_holders() -> None:
    """The README states the same cutoff as the skills: three held-back replies, the same holder or not."""
    line = next(line for line in _lines(_PLUGIN / "README.md") if "end retries" in line)
    assert "naming the same other holder" not in line
    assert "whether they name the same holder or different ones" in line
    assert "only a reply without `LOCKED=1` resets the count" in line


@pytest.mark.parametrize("path", _RUN_SKILLS)
def test_registry_repair_names_exact_token_form(path: Path) -> None:
    """The repair rule names the token exactly, so a malformed suffix is read as matching no allocation name.

    Only ``-x`` plus six lowercase hex digits attributes a name to a run; read loosely, ``airig-other-1-x12345`` looks
    like run ``other``'s file, so the user leaves it and this run's release stays unverified with no way forward.
    """
    from _colab.registry import _entry_run

    line = next(line for line in _section(path, "Failures") if "`REGISTRY_SKIPPED=<file>`" in line)
    named = line.split("`REGISTRY_SKIPPED=registry/`", 1)[0]
    assert "The token is `-x` and exactly six lowercase hex digits ending the name" in named
    assert "a name ending in `-x12345` or `-xABCDEF`, for example, matches no allocation name" in named
    assert [_entry_run(f"airig-other-1-{token}") for token in ("x12345", "xABCDEF", "x0a1b2c")] == [None, None, "other"]


def test_readme_registry_repair_names_lowercase_token() -> None:
    """The README's removal rule names the token as the helper matches it: six lowercase hex digits."""
    line = next(
        line for line in _lines(_PLUGIN / "README.md") if "Remove only an entry named for this exact run" in line
    )
    assert "an optional `-x` suffix of exactly six lowercase hex digits" in line


@pytest.mark.parametrize("host", ["claude-skills", "codex-skills"])
def test_run_skill_loads_gpu_test_reference(host: str) -> None:
    """Both run skills send a GPU test request to the reference, and it exists."""
    lines = (_PLUGIN / host / "run" / "SKILL.md").read_text(encoding="utf-8").splitlines()
    assert any("references/gpu-tests.md" in line for line in lines)
    assert _GPU_TESTS.is_file()


def test_gpu_test_time_limits_match_helper() -> None:
    """The limits the reference tells the skill to pass are the longest the helper accepts."""
    lines = _GPU_TESTS.read_text(encoding="utf-8").splitlines()
    flags = next(line for line in lines if "--setup-timeout" in line)
    assert f"--setup-timeout {colab_run.STEP_CAP_S} --profile-timeout {colab_run.STEP_CAP_S}" in flags
