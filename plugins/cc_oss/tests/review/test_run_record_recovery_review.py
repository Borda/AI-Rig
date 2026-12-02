"""Pin that a review run can start from its run record alone at every state boundary the review modes write.

Two halves:

- Behaviour tests drive the real ``run_record.py`` command line, one fresh process per call and an empty working
  directory, so every state a review persists comes back from the record alone: no report text, branch name, fence or
  conversation is available to the reader. Refusals name exactly one reason.
- Mode-file contract tests read each review mode file line by line and require the step that writes a state to also
  call ``run_record.py set`` (or ``init``) for it, and each step that resumes after a compaction or a spawn failure to
  carry the ``run_record.py check`` resume rule. A boundary a mode file does not yet cover fails by name.

A step that writes state is one fenced ``bash``/``sh`` block; its set call sits in that block or in the fenced block
right after it, as in the launch prelude of ``agent-launch.md`` and the CI mirror of ``post-agent.md``. Sentinels
written before Step 2 allocates the run directory cannot be set into a record that does not exist yet, so their
boundary is the later ``init`` and ``scope`` mirror plus a pointer in the writing mode file.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "bin" / "run_record.py"
_MODES = Path(__file__).resolve().parents[2] / "skills" / "review" / "modes"
_HEAD = "a" * 40
_OTHER_HEAD = "b" * 40
_REASON_TOKEN = re.compile(r"run-record-[a-z]+(?:-[a-z]+)*")
#: A call of the helper that creates or changes the record.
_SET_CALL = re.compile(r'run_record\.py"?\s+(?:set|init)\b')
#: A call of the helper by command name.
_CALL = re.compile(r'run_record\.py"?\s+(?P<command>init|set|check|read)\b')
#: Target of a state write that names no particular decision or section.
_ANY_TARGET = r"--(?:decision|section)\s+\S+"
_INIT = r'run_record\.py"?\s+init\b'
_GRANT = r"--decision\s+ci-initial-grant"
#: Output redirect into a session sentinel, as opposed to a read of one.
_TMP_WRITE = r'>\s*"\$\{TMPDIR:-/tmp\}/'
_FENCE_OPEN = re.compile(r"^\s*```(?P<info>[A-Za-z0-9_-]*)\s*$")


class _Run:
    """Run the helper command line in fresh processes for one run directory."""

    def __init__(self, run_dir: Path, cwd: Path) -> None:
        """Remember the run directory and the working directory every call uses."""
        self.run_dir = run_dir
        self.cwd = cwd

    def __call__(self, command: str, *args: str) -> subprocess.CompletedProcess[bytes]:
        """Run one helper command in a new Python process and return its raw result."""
        argv = [sys.executable, str(_SCRIPT), command, "--run-dir", str(self.run_dir), *args]
        return subprocess.run(argv, capture_output=True, check=False, timeout=60, cwd=self.cwd)

    def read(self, section: str) -> Any:
        """Return one record field read back by a fresh process, failing when the read is refused."""
        result = self("read", "--section", section)
        assert result.returncode == 0, f"read --section {section} refused: {result.stderr.decode('utf-8')}"
        return json.loads(result.stdout.decode("utf-8"))


@pytest.fixture
def run(tmp_path: Path) -> _Run:
    """Return a runner over an empty ``run-1`` directory, with an empty working directory holding no report text."""
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    return _Run(run_dir, cwd)


@pytest.fixture
def review_run(run: _Run) -> _Run:
    """Return the runner after ``init`` created a review record frozen at ``_HEAD``."""
    created = run("init", "--skill", "review", "--head", _HEAD)
    assert created.returncode == 0, created.stderr.decode("utf-8")
    return run


def _reasons(result: subprocess.CompletedProcess[bytes]) -> list[str]:
    """Return every ``run-record-*`` reason token printed on stderr, in order."""
    return _REASON_TOKEN.findall(result.stderr.decode("utf-8"))


class TestStateComesBackFromRecordAlone:
    """Each state a review persists is read back by a fresh process with no other source."""

    @pytest.mark.parametrize(
        ("name", "step", "value"),
        [
            pytest.param(
                "codemap-context",
                "codemap-context",
                {"enabled": True, "available": True, "impact_tier": "FULL", "supplement_qa": True},
                id="codemap-impact-tier",
            ),
            pytest.param("claims-extracted", "claim-repro-extract", {"count": 2}, id="claims-extracted"),
            pytest.param("claim-plan", "claim-repro-plan", {"sides": ["base", "head"]}, id="claim-plan"),
            pytest.param("claim-approval", "claim-repro-authorize", {"base": "approved"}, id="claim-approval"),
            pytest.param("claims-result", "claim-repro-run", {"base": "fail", "head": "pass"}, id="claims-result"),
            pytest.param(
                "acceptance-gate",
                "acceptance-gate",
                {
                    "state": "reject-prepared",
                    "route": "late",
                    "ground": "REJECT_SCOPE",
                    "evidence": "e.md",
                    "report_dir": "r",
                },
                id="acceptance-gate-reject",
            ),
            pytest.param("ci-initial-grant", "step5-ci", "consumed", id="ci-initial-grant"),
            pytest.param("ci-gate", "ci-status", {"gate": "BLOCK", "status": "failing — lint"}, id="ci-gate"),
            pytest.param("blind-solve", "blind-solve", {"input": "blind-solve-input.md"}, id="blind-solve-input"),
            pytest.param("review-env", "provision-env", {"status": "ready", "env_python": "py"}, id="provision-env"),
            pytest.param("reply", "reply", {"out": "reply.md"}, id="reply-output-path"),
        ],
    )
    def test_decision_survives_a_fresh_process(self, review_run: _Run, name: str, step: str, value: Any) -> None:
        """A decision a review step recorded is read back with its value and step after the writer process is gone.

        A resume after compaction reads ``decisions`` to learn what the step already settled; it cannot ask the original
        session.
        """
        recorded = review_run("set", "--decision", name, "--step", step, "--value", json.dumps(value))
        assert recorded.returncode == 0, recorded.stderr.decode("utf-8")

        decisions = review_run.read("decisions")

        assert (decisions[name]["value"], decisions[name]["step"]) == (value, step)

    def test_launch_scope_survives_a_fresh_process(self, review_run: _Run, tmp_path: Path) -> None:
        """The launch scope staged with the Write tool is read back whole by a fresh process.

        Every later step reads the snapshot, report and worktree locations from ``scope`` instead of the sentinels.
        """
        scope = {
            "pr": "123",
            "run_mode": "full",
            "reviewed_identity": _HEAD,
            "report_dir": ".reports/review/pr-123/run-001",
            "snapshot_dir": "snap",
            "pr_meta_file": "snap/pr-meta.json",
            "changed_files_file": "snap/files.txt",
            "orig_root": "root",
            "worktree": "",
            "oss_shared": "shared",
            "skill_dir": "skill",
            "fill_report": "",
            "prior_resolution": "",
        }
        staged = tmp_path / "value.json"
        staged.write_text(json.dumps(scope), encoding="utf-8")

        recorded = review_run("set", "--section", "scope", "--value-file", str(staged))

        assert (recorded.returncode, review_run.read("scope")) == (0, scope)

    def test_later_scope_write_keeps_earlier_keys(self, review_run: _Run) -> None:
        """A scope write at a later step merges into the launch scope instead of replacing it.

        The CI directory is recorded in Step 5; the launch keys written in Step 2 must still be there for a resume.
        """
        review_run("set", "--section", "scope", "--value", json.dumps({"report_dir": "rd", "snapshot_dir": "sd"}))
        review_run("set", "--section", "scope", "--value", json.dumps({"ci_dir": "sd/ci-final"}))

        assert review_run.read("scope") == {"report_dir": "rd", "snapshot_dir": "sd", "ci_dir": "sd/ci-final"}

    def test_roles_spawned_and_returned_survive_a_fresh_process(self, review_run: _Run) -> None:
        """Spawned roles and the roles that returned are read back, each role once, the latest status winning.

        After a spawn failure the resume re-launches only the roles that never returned, so both lists must be exact.
        """
        qa_spawn = {"role": "qa", "status": "spawned", "attempt": 1}
        sw_spawn = {"role": "sw", "status": "spawned", "attempt": 1}
        qa_done = {"role": "qa", "status": "done", "attempt": 1}
        spawned = review_run("set", "--section", "roles_spawned", "--value", json.dumps(qa_spawn))
        replayed = review_run(
            "set",
            "--section",
            "roles_spawned",
            "--value",
            json.dumps([qa_spawn, sw_spawn]),
        )
        returned = review_run("set", "--section", "roles_returned", "--value", json.dumps(qa_done))

        assert (spawned.returncode, replayed.returncode, returned.returncode) == (0, 0, 0)
        assert (review_run.read("roles_spawned"), review_run.read("roles_returned")) == (
            [qa_spawn, sw_spawn],
            [qa_done],
        )

    @pytest.mark.parametrize("state", ["pending", "published", "refused", "rejected"])
    def test_publication_state_survives_a_fresh_process(self, review_run: _Run, state: str) -> None:
        """Each publication state is read back bound to the frozen head, with the report it names.

        Step 5 and the reply gate decide from this state whether a report is deliverable, never from the file system.
        """
        publication = {"state": state, "report": ".reports/review/pr-1/run-001/review-report.md", "head": _HEAD}

        recorded = review_run("set", "--section", "publication", "--value", json.dumps(publication))

        assert (recorded.returncode, review_run.read("publication")) == (0, publication)

    def test_publication_bound_to_another_head_is_refused(self, review_run: _Run) -> None:
        """A publication naming a head other than the frozen one is refused with the stale-head reason.

        A report must never be recorded as published for a commit the run did not review.
        """
        publication = {"state": "published", "report": "review-report.md", "head": _OTHER_HEAD}

        result = review_run("set", "--section", "publication", "--value", json.dumps(publication))

        assert (result.returncode, _reasons(result)) == (1, ["run-record-stale-head"])

    def test_check_passes_for_matching_skill_and_head(self, review_run: _Run) -> None:
        """``check`` exits 0 and prints nothing when the record belongs to a review of the expected head.

        Every resume rule gates on this call, so success must be silent and unambiguous.
        """
        result = review_run("check", "--skill", "review", "--head", _HEAD)

        assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")

    def test_check_without_head_passes_for_matching_skill(self, review_run: _Run) -> None:
        """``check`` without ``--head`` still passes, for resume steps that compare the head themselves."""
        assert review_run("check", "--skill", "review").returncode == 0

    def test_replayed_init_keeps_recorded_state(self, review_run: _Run) -> None:
        """A second ``init`` is refused and the state recorded before it stays readable.

        A replayed launch prelude after a compaction must never wipe the decisions a run already made.
        """
        review_run("set", "--decision", "acceptance-gate", "--step", "acceptance-gate", "--value", '"passed"')

        again = review_run("init", "--skill", "review", "--head", _HEAD)

        assert (again.returncode, _reasons(again), review_run.read("decisions")["acceptance-gate"]["value"]) == (
            1,
            ["run-record-exists"],
            "passed",
        )

    def test_replayed_decision_replaces_the_earlier_one(self, review_run: _Run) -> None:
        """Recording the same decision twice leaves one entry holding the later value.

        A step re-run after a spawn failure must not leave two answers for one question.
        """
        review_run("set", "--decision", "ci-initial-grant", "--step", "step5-ci", "--value", '"granted"')
        review_run("set", "--decision", "ci-initial-grant", "--step", "step5-ci", "--value", '"consumed"')

        decisions = review_run.read("decisions")

        assert (list(decisions), decisions["ci-initial-grant"]["value"]) == (["ci-initial-grant"], "consumed")


def _break_missing(run: _Run) -> None:
    """Remove the record so the run directory holds none."""
    (run.run_dir / "run-record.json").unlink()


def _break_corrupt(run: _Run) -> None:
    """Replace the record with bytes that are not JSON."""
    (run.run_dir / "run-record.json").write_bytes(b"{not json")


def _break_unsupported_version(run: _Run) -> None:
    """Rewrite the record with a version above the current helper version."""
    path = run.run_dir / "run-record.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["version"] += 1
    path.write_text(json.dumps(document), encoding="utf-8")


class TestRefusalNamesOneReason:
    """A record that cannot be trusted is refused with exactly one named reason and no partial output."""

    @pytest.mark.parametrize(
        ("break_record", "reason"),
        [
            pytest.param(_break_missing, "run-record-missing", id="missing"),
            pytest.param(_break_corrupt, "run-record-unreadable", id="corrupt"),
            pytest.param(_break_unsupported_version, "run-record-version-unsupported", id="unsupported-version"),
        ],
    )
    def test_check_refuses_untrustworthy_record(
        self, review_run: _Run, break_record: Callable[[_Run], None], reason: str
    ) -> None:
        """``check`` exits 1 with one stderr line carrying the one reason that explains the refusal.

        The resume rule prints this reason and tells the user to start a fresh review, so it has to be a single token.
        """
        break_record(review_run)

        result = review_run("check", "--skill", "review", "--head", _HEAD)

        stderr_lines = result.stderr.decode("utf-8").splitlines()
        assert (result.returncode, result.stdout, len(stderr_lines), _reasons(result)) == (1, b"", 1, [reason])

    def test_check_refuses_record_of_another_skill(self, run: _Run) -> None:
        """A resolve record presented to the review resume rule is refused as the wrong skill.

        The review must never continue from the state of another skill's run.
        """
        run("init", "--skill", "resolve", "--head", _HEAD)

        result = run("check", "--skill", "review", "--head", _HEAD)

        assert (result.returncode, result.stdout, _reasons(result)) == (1, b"", ["run-record-wrong-skill"])

    def test_check_refuses_record_frozen_at_another_head(self, review_run: _Run) -> None:
        """A record frozen at one commit is refused as stale when the pull request head moved to another.

        State recorded for an older head must never carry over to a review of a newer one.
        """
        result = review_run("check", "--skill", "review", "--head", _OTHER_HEAD)

        assert (result.returncode, result.stdout, _reasons(result)) == (1, b"", ["run-record-stale-head"])

    def test_stale_head_is_refused_after_state_was_recorded(self, review_run: _Run) -> None:
        """A record that already holds decisions and roles is still refused when the head moved.

        A new head starts a new run; recorded work never leaks across heads.
        """
        review_run("set", "--decision", "codemap-context", "--step", "codemap-context", "--value", '{"enabled": true}')
        spawned = review_run(
            "set", "--section", "roles_spawned", "--value", '{"role":"qa","status":"spawned","attempt":1}'
        )
        assert spawned.returncode == 0, spawned.stderr

        result = review_run("check", "--skill", "review", "--head", _OTHER_HEAD)

        assert (result.returncode, _reasons(result)) == (1, ["run-record-stale-head"])

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(("check", "--skill", "review"), id="check"),
            pytest.param(("read",), id="read"),
            pytest.param(("read", "--section", "scope"), id="read-section"),
            pytest.param(("set", "--section", "scope", "--value", "{}"), id="set-section"),
            pytest.param(("set", "--decision", "gate", "--step", "gate", "--value", '"x"'), id="set-decision"),
        ],
    )
    def test_every_command_refuses_a_missing_record(self, run: _Run, command: tuple[str, ...]) -> None:
        """Each command that needs a record refuses a run directory without one with the missing reason.

        Only ``init`` creates a record, so a resume that lost it must stop instead of inventing state.
        """
        result = run(*command)

        assert (result.returncode, result.stdout, _reasons(result)) == (1, b"", ["run-record-missing"])

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param(("read",), id="read"),
            pytest.param(("read", "--section", "decisions"), id="read-section"),
            pytest.param(("set", "--section", "scope", "--value", "{}"), id="set-section"),
        ],
    )
    def test_corrupt_record_is_never_read_or_overwritten(self, review_run: _Run, command: tuple[str, ...]) -> None:
        """A corrupt record is refused by read and set alike, and its bytes stay as they were.

        A resume must not overwrite damaged state with an empty section and pretend the run is intact.
        """
        _break_corrupt(review_run)

        result = review_run(*command)

        assert (
            result.returncode,
            result.stdout,
            _reasons(result),
            (review_run.run_dir / "run-record.json").read_bytes(),
        ) == (1, b"", ["run-record-unreadable"], b"{not json")


@dataclass(frozen=True)
class _Boundary:
    """One state a review mode file writes, and the run-record call that must cover it."""

    file: str
    #: Regex on code lines (comments excluded) that write the state; ``None`` when no single line identifies it.
    writer: str | None
    #: Regex a ``run_record.py set`` or ``init`` line must match.
    target: str


def _boundary(name: str, file: str, writer: str | None, target: str = _ANY_TARGET) -> Any:
    """Return a ``pytest.param`` carrying one boundary under its own id."""
    return pytest.param(_Boundary(file, writer, target), id=name)


@dataclass(frozen=True)
class _Block:
    """One fenced shell block of a mode file: its first line number and its lines."""

    start: int
    lines: tuple[str, ...]

    def code(self) -> list[str]:
        """Return the lines that are not shell comments."""
        return [line for line in self.lines if not line.lstrip().startswith("#")]


def _shell_blocks(name: str) -> list[_Block]:
    """Return the fenced ``bash`` and ``sh`` blocks of one review mode file, found line by line."""
    blocks: list[_Block] = []
    lines: list[str] | None = None
    start = 0
    in_fence = False
    for number, line in enumerate((_MODES / name).read_text(encoding="utf-8").splitlines(), start=1):
        opened = _FENCE_OPEN.match(line)
        if not in_fence:
            if opened:
                in_fence = True
                lines, start = ([], number + 1) if opened["info"] in {"bash", "sh"} else (None, number)
        elif line.strip() == "```":
            if lines is not None:
                blocks.append(_Block(start, tuple(lines)))
            in_fence, lines = False, None
        elif lines is not None:
            lines.append(line)
    return blocks


def _set_lines(block: _Block, target: str) -> list[str]:
    """Return the ``run_record.py set`` or ``init`` lines of ``block`` that match ``target``."""
    return [line for line in block.code() if _SET_CALL.search(line) and re.search(target, line)]


def _commands(block: _Block) -> list[str]:
    """Return the helper commands ``block`` calls, in order."""
    return [found["command"] for line in block.code() if (found := _CALL.search(line))]


class TestModeFilesWriteStateIntoTheRecord:
    """Each review mode that writes run state also records it with ``run_record.py set``."""

    @pytest.mark.parametrize(
        "boundary",
        [
            _boundary("launch-run-dir-sentinel", "agent-launch.md", _TMP_WRITE + "oss-review-run-dir-", _INIT),
            _boundary("launch-head-file", "agent-launch.md", r'>\s*"\$RUN_DIR/head-sha\.txt"', _INIT + r".*--head\b"),
            _boundary(
                "launch-report-dir-sentinel",
                "agent-launch.md",
                _TMP_WRITE + "oss-review-report-dir-",
                r"--section\s+scope",
            ),
            _boundary("launch-roles-spawned", "agent-launch.md", None, r"--section\s+roles_spawned"),
            _boundary("launch-roles-returned", "agent-launch.md", None, r"--section\s+roles_returned"),
            _boundary("codemap-impact-tier", "codemap-context.md", None, r"--decision\s+codemap-context"),
            _boundary("claims-extracted", "claim-repro.md", None, r"--decision\s+claims-extracted"),
            _boundary("claim-plan", "claim-repro.md", None, r"--decision\s+claim-plan"),
            _boundary("claim-approval", "claim-repro.md", None, r"--decision\s+claim-approval"),
            _boundary("claims-result", "claim-repro.md", None, r"--decision\s+claims-result"),
            _boundary("acceptance-gate-reject", "acceptance-gate.md", None, r"--decision\s+acceptance-gate"),
            _boundary("ci-dir-sentinel", "post-agent.md", _TMP_WRITE + "oss-review-ci-dir-", r"--section\s+scope"),
            _boundary("ci-initial-grant-sentinel", "post-agent.md", _TMP_WRITE + "oss-review-ci-initial-", _GRANT),
            _boundary("blind-solve-input", "blind-solve.md", r'>\s*"\$RUN_DIR/blind-solve-input\.md"'),
            _boundary("ci-gate-record", "ci-status.md", r'>\s*"\$CI_GATE_FILE"'),
            _boundary("ci-grant-consumed", "ci-status.md", r'>\s*"\$CI_GRANT_FILE"'),
            _boundary("provision-env-record", "provision-env.md", r'--out\s+"\$RUN_DIR/review-env\.json"'),
            _boundary("reply-output-path", "reply.md", _TMP_WRITE + "oss-review-reply-out-"),
        ],
    )
    def test_state_writer_also_calls_run_record_set(self, boundary: _Boundary) -> None:
        """The mode file calls ``run_record.py set`` for the state, in the step that writes it.

        Without the call, a review resumed from its record alone loses this state and re-derives it from report text.
        """
        blocks = _shell_blocks(boundary.file)
        found = [line for block in blocks for line in _set_lines(block, boundary.target)]
        writers = [
            index
            for index, block in enumerate(blocks)
            if boundary.writer is not None and any(re.search(boundary.writer, line) for line in block.code())
        ]
        uncovered = [
            f"{boundary.file}:{blocks[index].start}"
            for index in writers
            if not any(_set_lines(block, boundary.target) for block in blocks[index : index + 2])
        ]

        assert found, f"no `run_record.py set` or `init` call matching /{boundary.target}/ in {boundary.file}"
        assert not uncovered, (
            f"step writing /{boundary.writer}/ has no `run_record.py set` or `init` matching /{boundary.target}/ at "
            f"{', '.join(uncovered)}"
        )

    @pytest.mark.parametrize(
        ("key", "pattern"),
        [
            pytest.param("pr", r"[{,]\s*pr\s*:", id="pr"),
            pytest.param("run_mode", r"[{,]\s*run_mode\s*:", id="run-mode"),
            pytest.param("reviewed_identity", r"[{,]\s*reviewed_identity\s*:", id="reviewed-identity"),
            pytest.param("report_dir", r"[{,]\s*report_dir\s*:", id="report-dir"),
            pytest.param("snapshot_dir", r"[{,]\s*snapshot_dir\s*:", id="snapshot-dir"),
            pytest.param("pr_meta_file", r"[{,]\s*pr_meta_file\s*:", id="pr-body-sentinel"),
            pytest.param("changed_files_file", r"[{,]\s*changed_files_file\s*:", id="changed-files-sentinel"),
            pytest.param("orig_root", r"[{,]\s*orig_root\s*:", id="original-root-sentinel"),
            pytest.param("worktree", r"[{,]\s*worktree\s*:", id="worktree-sentinel"),
            pytest.param("oss_shared", r"[{,]\s*oss_shared\s*:", id="oss-shared-sentinel"),
            pytest.param("skill_dir", r"[{,]\s*skill_dir\s*:", id="skill-dir-sentinel"),
            pytest.param("fill_report", r"[{,]\s*fill_report\s*:", id="fill-gaps-sentinel"),
            pytest.param("prior_resolution", r"[{,]\s*prior_resolution\s*:", id="prior-resolution-sentinel"),
            pytest.param("mode flags", r"(?i)mode_flags|cicd_only|docs_only|pr_type", id="mode-flags"),
        ],
    )
    def test_launch_scope_mirrors_pre_run_sentinel(self, key: str, pattern: str) -> None:
        """The launch scope write carries ``key``, so the sentinel written before the run exists is in the record.

        Steps 0 and 1 run before the run directory exists and cannot call ``set``; the Step 2 scope write is the only
        place their state reaches the record.
        """
        blocks = [block for block in _shell_blocks("agent-launch.md") if _set_lines(block, r"--section\s+scope")]
        text = "\n".join(line for block in blocks for line in block.code())

        assert blocks, "agent-launch.md has no `run_record.py set --section scope` call"
        assert re.search(pattern, text), f"launch scope write in agent-launch.md does not carry `{key}`"

    @pytest.mark.parametrize(
        "file",
        [
            pytest.param("preflight.md", id="preflight-sentinels"),
            pytest.param("scope-context.md", id="scope-context-sentinels"),
            pytest.param("scope-detection.md", id="scope-detection-mode-flags"),
            pytest.param("fill-gaps.md", id="fill-gaps-sentinel"),
            pytest.param("acceptance-gate.md", id="acceptance-gate-pr-body"),
        ],
    )
    def test_pre_run_writer_names_the_scope_mirror(self, file: str) -> None:
        """A mode file that writes sentinels before the run exists says the record's scope mirrors them at init.

        The pointer keeps an editor of that step from adding a second, unrecorded copy of the state.
        """
        lines = (_MODES / file).read_text(encoding="utf-8").splitlines()

        assert any("run_record" in line and "scope" in line for line in lines), (
            f"{file} writes state before Step 2 but never names the run-record scope that mirrors it"
        )


class TestModeFilesCarryTheResumeRule:
    """Each step that resumes after a compaction or a spawn failure starts from ``run_record.py check``."""

    @pytest.mark.parametrize(
        "file",
        [
            pytest.param("agent-launch.md", id="launch-wake-up"),
            pytest.param("post-agent.md", id="consolidation-and-publication"),
            pytest.param("claim-repro.md", id="claim-repro-resume"),
            pytest.param("codemap-context.md", id="codemap-resume"),
            pytest.param("blind-solve.md", id="blind-solve-resume"),
            pytest.param("reply.md", id="reply-resume"),
        ],
    )
    def test_resume_checks_the_record_before_reading_it(self, file: str) -> None:
        """The step checks the record for the review skill first, then reads state only from the record.

        A resume that reads before it checks could act on a missing, stale or foreign record.
        """
        lines = (_MODES / file).read_text(encoding="utf-8").splitlines()
        blocks = _shell_blocks(file)
        orders = [_commands(block) for block in blocks]
        checking = [order for order in orders if "check" in order]
        checks_review = any(
            _CALL.search(line) and _CALL.search(line)["command"] == "check" and "--skill review" in line
            for block in blocks
            for line in block.code()
        )

        assert checks_review, f"{file}: no shell block runs `run_record.py check --skill review` (resume rule missing)"
        assert any("resume" in line.lower() for line in lines), f"{file}: the resume rule is not stated in prose"
        assert all("read" not in order[: order.index("check")] for order in checking), (
            f"{file}: a block reads the record before checking it: {checking}"
        )
        reads_in_prose = any("resume" in line.lower() and "`read`" in line for line in lines)
        assert reads_in_prose or any("read" in order for order in orders), (
            f"{file}: the resume rule neither calls nor says to `read` state back from the record"
        )
