"""Pin that a resolve run can restart from its run record alone at every state boundary.

Two kinds of tests share this file. The behaviour tests drive the real ``run_record.py`` command line in fresh processes
and prove each boundary's state comes back from ``run-record.json`` with no report text, branch name or sentinel
consulted. The mode-file contract tests read the shipped resolve mode files line by line and prove the step that writes
each state also records it with ``run_record.py set``, and that each step that resumes after a compaction or spawn
failure carries the ``run_record.py check`` resume rule. Contract tests fail until the mode files are migrated.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from run_record import VERSION

_PLUGIN = Path(__file__).resolve().parents[2]
_SCRIPT = _PLUGIN / "bin" / "run_record.py"
_MODES = _PLUGIN / "skills" / "resolve" / "modes"
_SKILL = _PLUGIN / "skills" / "resolve" / "SKILL.md"
_HEAD = "a" * 40
_OTHER_HEAD = "b" * 40
_RECORD_FILE = "run-record.json"
#: Every refusal token ``check`` can print for the states this file exercises.
_REASONS = (
    "run-record-missing",
    "run-record-unreadable",
    "run-record-version-unsupported",
    "run-record-wrong-skill",
    "run-record-stale-head",
)

# --- behaviour: the record alone carries each boundary --------------------------------------------------------------

#: One write the boundary performs: ``("decision", name, step, value)`` or ``("section", name, value)``.
_Write = tuple[Any, ...]

#: Boundary name -> the writes that persist its state, as the mode files record them.
_BOUNDARIES: dict[str, list[_Write]] = {
    "selection": [
        ("section", "scope", {"entry": "pr", "pr": 42, "items": [1, 2, 3]}),
        ("decision", "step-3d-answers", "item-selection", {"selected_items": [1, 3], "skipped": [2]}),
    ],
    "preflight-decisions": [
        (
            "decision",
            "step-3d-answers",
            "item-selection",
            {
                "commit_mode": "grouped",
                "group_strategy": "domain",
                "dispatch_mode": "auto",
                "push_auth": "push",
                "post_pr": "unset",
            },
        ),
    ],
    "execution-approval": [
        ("decision", "pr-code", "exec-approval", "sandbox"),
        ("decision", "hooks", "exec-approval", "approved"),
    ],
    "phase1-drops": [
        ("decision", "skipped-items", "dispatch-phase1", ["3", "7"]),
        ("decision", "c1-quota-blocked", "dispatch-phase1", "codex-blocked:quota source=challenger"),
    ],
    "prelude-decisions": [
        ("decision", "exec-plan", "dispatch-prelude", "pr-code=sandbox hooks=approved"),
        ("decision", "approved-hooks", "dispatch-prelude", "c" * 64),
        ("decision", "challenge-7", "dispatch-prelude", {"resolution": "accepted", "evidence": "tests/x.py:3"}),
    ],
    "report-merge": [
        ("decision", "findings-file", "report-merge", "findings.jsonl"),
        ("decision", "intake-degraded", "report-merge", {"report": "review.md", "active": "pr"}),
        ("decision", "report-links", "report-merge", {"file": "report-links.jsonl", "pairs": 2}),
    ],
    "run-coordination": [
        ("decision", "resolve-base-sha", "dispatch-coordination", "d" * 40),
        ("decision", "resolve-pr-ref", "checkout", "refs/pull/42/head"),
        ("decision", "resolve-fork-remote", "checkout", "fork-owner"),
        ("decision", "resolve-impl-dir", "pr-intelligence", "impl/run-1"),
        ("decision", "agent-watch-phase1", "run-coordination", {"batch": "phase1", "deadline": "2026-12-02T10:00:00Z"}),
    ],
    "phase2": [
        ("decision", "phase2-base", "phase2-dispatch", "e" * 40),
        ("section", "roles_spawned", {"role": "docs+lint", "status": "spawned", "attempt": 1}),
        ("section", "roles_returned", {"role": "docs+lint", "status": "returned", "attempt": 1}),
    ],
    "closeout": [
        ("decision", "step-8", "step-8-closeout", "complete"),
        ("section", "commit_receipt", {"sha": "f" * 40, "branch": "feature/x", "items": ["1", "3"]}),
    ],
    "push": [
        ("decision", "push-status", "push", "pushed"),
    ],
}


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    """Run ``run_record.py`` in a fresh child Python process and capture its text output."""
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        capture_output=True,
        check=False,
        timeout=60,
        text=True,
        encoding="utf-8",
    )


def _init(run_dir: Path, *, skill: str = "resolve", head: str = _HEAD) -> None:
    """Create the run record, failing the test when the helper refuses."""
    done = _cli("init", "--run-dir", str(run_dir), "--skill", skill, "--head", head)
    assert done.returncode == 0, done.stderr


def _apply(run_dir: Path, write: _Write) -> None:
    """Persist one boundary write through the command line, failing the test when the helper refuses."""
    if write[0] == "decision":
        _, name, step, value = write
        args = ["--decision", name, "--step", step, "--value", json.dumps(value)]
    else:
        _, name, value = write
        args = ["--section", name, "--value", json.dumps(value)]
    done = _cli("set", "--run-dir", str(run_dir), *args)
    assert done.returncode == 0, f"set {write[1]} refused: {done.stderr}"


def _read(run_dir: Path, section: str) -> Any:
    """Read one record field in a fresh process and return it as parsed JSON."""
    done = _cli("read", "--run-dir", str(run_dir), "--section", section)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    """Create an empty resolve run directory."""
    path = tmp_path / "run-1"
    path.mkdir()
    return path


class TestBoundaryStateComesBackFromRecord:
    """A fresh process restores every boundary's state from the run record and nothing else."""

    @pytest.mark.parametrize("boundary", [pytest.param(name, id=name) for name in _BOUNDARIES])
    def test_state_survives_a_fresh_process(self, run_dir: Path, boundary: str) -> None:
        """Each write a boundary persists is read back unchanged by a later process, and ``check`` still passes.

        A resolve run that is compacted or whose spawn failed restarts in a new process; it may trust only what this
        record holds, so every decision value and section entry must round-trip exactly.
        """
        _init(run_dir)
        writes = _BOUNDARIES[boundary]
        for write in writes:
            _apply(run_dir, write)

        assert _cli("check", "--run-dir", str(run_dir), "--skill", "resolve", "--head", _HEAD).returncode == 0
        decisions = _read(run_dir, "decisions")
        for write in writes:
            if write[0] == "decision":
                _, name, step, value = write
                assert decisions[name]["value"] == value, f"{boundary}: decision {name} did not come back"
                assert decisions[name]["step"] == step
            elif write[1] == "scope":
                assert _read(run_dir, "scope") == write[2]
            elif write[1] == "commit_receipt":
                assert _read(run_dir, "commit_receipt") == write[2]
            else:
                assert {**write[2], "attempt": 1} in _read(run_dir, write[1])

    @pytest.mark.parametrize("boundary", [pytest.param(name, id=name) for name in _BOUNDARIES])
    def test_record_is_the_only_file_a_boundary_needs(self, run_dir: Path, boundary: str) -> None:
        """The run directory holds just ``run-record.json`` after a boundary's writes, so no report or sentinel is read.

        Recovery from the record alone is only real when deleting every other file leaves the state intact.
        """
        _init(run_dir)
        for write in _BOUNDARIES[boundary]:
            _apply(run_dir, write)

        assert sorted(entry.name for entry in run_dir.iterdir()) == [_RECORD_FILE]

    def test_later_state_does_not_erase_earlier_boundaries(self, run_dir: Path) -> None:
        """Writing every boundary in run order keeps all earlier decisions readable.

        A resume at closeout must still see the selection and approvals recorded much earlier in the run.
        """
        _init(run_dir)
        expected: dict[str, Any] = {}
        for writes in _BOUNDARIES.values():
            for write in writes:
                _apply(run_dir, write)
                if write[0] == "decision":
                    expected[write[1]] = write[3]

        decisions = _read(run_dir, "decisions")
        assert {name: entry["value"] for name, entry in decisions.items()} == expected


class TestCheckRefusesUnusableRecord:
    """``check`` refuses a record a resume must not trust, with exactly one named reason."""

    @staticmethod
    def _assert_refused(done: subprocess.CompletedProcess[str], reason: str) -> None:
        """Assert exit 1 with one stderr line that starts with ``reason`` and names no other reason."""
        assert done.returncode == 1, f"expected {reason}, got exit {done.returncode}: {done.stderr!r}"
        lines = done.stderr.strip().splitlines()
        assert len(lines) == 1, f"expected one reason line, got {lines!r}"
        assert lines[0].startswith(reason), f"expected {reason}, got {lines[0]!r}"
        assert [token for token in _REASONS if token in lines[0]] == [reason]

    def test_missing_record(self, run_dir: Path) -> None:
        """A run directory with no record is refused as missing, so a resume never invents state."""
        self._assert_refused(_cli("check", "--run-dir", str(run_dir), "--skill", "resolve"), "run-record-missing")

    def test_missing_run_directory(self, tmp_path: Path) -> None:
        """A run directory that does not exist is refused as missing."""
        absent = tmp_path / "absent"
        self._assert_refused(_cli("check", "--run-dir", str(absent), "--skill", "resolve"), "run-record-missing")

    def test_corrupt_record(self, run_dir: Path) -> None:
        """A record that is not valid JSON is refused as unreadable, never repaired."""
        (run_dir / _RECORD_FILE).write_text("{not json", encoding="utf-8")
        self._assert_refused(_cli("check", "--run-dir", str(run_dir), "--skill", "resolve"), "run-record-unreadable")

    def test_unsupported_version(self, run_dir: Path) -> None:
        """A record of another schema version is refused, never rewritten."""
        _init(run_dir)
        path = run_dir / _RECORD_FILE
        document = json.loads(path.read_text(encoding="utf-8"))
        document["version"] = VERSION + 1
        path.write_text(json.dumps(document), encoding="utf-8")
        self._assert_refused(
            _cli("check", "--run-dir", str(run_dir), "--skill", "resolve"), "run-record-version-unsupported"
        )

    def test_wrong_skill(self, run_dir: Path) -> None:
        """A review run's record is refused for a resolve resume, so one skill never adopts the other's state."""
        _init(run_dir, skill="review")
        self._assert_refused(_cli("check", "--run-dir", str(run_dir), "--skill", "resolve"), "run-record-wrong-skill")

    def test_stale_head(self, run_dir: Path) -> None:
        """A record frozen at another head is refused as stale, so a moved PR head forces a fresh start."""
        _init(run_dir)
        done = _cli("check", "--run-dir", str(run_dir), "--skill", "resolve", "--head", _OTHER_HEAD)
        self._assert_refused(done, "run-record-stale-head")

    def test_refusal_leaves_the_record_untouched(self, run_dir: Path) -> None:
        """A refused check never changes the record bytes."""
        _init(run_dir, skill="review")
        before = (run_dir / _RECORD_FILE).read_bytes()
        _cli("check", "--run-dir", str(run_dir), "--skill", "resolve")
        assert (run_dir / _RECORD_FILE).read_bytes() == before


# --- contract: the mode files record and resume through the run record ----------------------------------------------

_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
#: A recording call: ``run_record.py set``, or the merge-commit helper that records the ``hooks`` decision itself.
_SET_RE = re.compile(r"run_record\.py\"?\s+set\b|resolve_commit_hooks\.py\"?\s+--commit-merge\b.*--record-step\b")
#: ``resume`` is the check and the read in one process, so it satisfies both halves of the resume rule.
_CHECK_RE = re.compile(r"run_record\.py\"?\s+(?:check|resume)\b")
_READ_RE = re.compile(r"run_record\.py\"?\s+(?:read|resume)\b")


def _mode_lines(name: str) -> list[str]:
    """Return the lines of one shipped resolve mode file."""
    return (_MODES / name).read_text(encoding="utf-8").splitlines()


def _fenced_blocks(lines: list[str]) -> list[tuple[int, list[str]]]:
    """Return every fenced code block as ``(first line number, body lines)``, tracking fence kind and length."""
    blocks: list[tuple[int, list[str]]] = []
    opener = ""
    start = 0
    body: list[str] = []
    for number, line in enumerate(lines, start=1):
        match = _FENCE_RE.match(line)
        marker = match.group(1) if match else ""
        if not opener:
            if marker:
                opener, start, body = marker, number + 1, []
        elif marker and line.strip() == marker and marker[0] == opener[0] and len(marker) >= len(opener):
            blocks.append((start, body))
            opener = ""
        else:
            body.append(line)
    return blocks


def _blocks_with_set(names: tuple[str, ...]) -> list[str]:
    """Return the text of every fenced block, across ``names``, that holds a ``run_record.py set`` call."""
    texts: list[str] = []
    for name in names:
        for _, body in _fenced_blocks(_mode_lines(name)):
            if any(_SET_RE.search(line) for line in body):
                texts.append("\n".join(body))
    return texts


#: Boundary -> (mode files that own it, regex naming the state the same fenced block must record).
#: A state is recorded when a block with a ``run_record.py set`` call also names it, so the call sits beside the write.
_WRITERS: list[Any] = [
    pytest.param(("item-selection.md",), r"--section scope", id="selection-scope"),
    pytest.param(("item-selection.md",), r"step-3d-answers", id="selection-answers"),
    pytest.param(("preflight.md", "item-selection.md"), r"push[-_]auth", id="preflight-push-auth"),
    pytest.param(("preflight.md", "item-selection.md"), r"commit[-_]mode", id="preflight-commit-mode"),
    pytest.param(("preflight.md", "item-selection.md"), r"group[-_]strategy", id="preflight-group-strategy"),
    pytest.param(("preflight.md", "item-selection.md"), r"dispatch[-_]mode", id="preflight-dispatch-mode"),
    pytest.param(("exec-approval.md",), r"pr-code", id="exec-approval-pr-code"),
    pytest.param(("exec-approval.md",), r"--decision hooks", id="exec-approval-hooks"),
    pytest.param(("dispatch-phase1.md",), r"skipped-items", id="phase1-skipped-items"),
    pytest.param(("dispatch-phase1.md",), r"c1-quota-blocked", id="phase1-c1-quota-blocked"),
    pytest.param(("dispatch-prelude.md",), r"exec-plan", id="prelude-exec-plan"),
    pytest.param(("dispatch-prelude.md",), r"approved-hooks", id="prelude-approved-hooks"),
    pytest.param(("dispatch-prelude.md",), r"challenge-", id="prelude-challenge-log"),
    pytest.param(("report-merge.md",), r"findings-file|report-findings", id="report-merge-findings"),
    pytest.param(("report-merge.md",), r"report-links", id="report-merge-links"),
    pytest.param(("report-intake.md", "report-merge.md"), r"intake", id="report-intake-state"),
    pytest.param(("dispatch-coordination.md",), r"base-sha", id="coordination-base-sha"),
    pytest.param(("checkout.md",), r"pr-ref", id="checkout-pr-ref"),
    pytest.param(("checkout.md",), r"fork-remote", id="checkout-fork-remote"),
    pytest.param(("pr-intelligence.md",), r"impl-dir", id="pr-intelligence-impl-dir"),
    pytest.param(("report-intelligence.md",), r"impl-dir", id="report-intelligence-impl-dir"),
    pytest.param(("run-coordination.md",), r"agent-watch|deadline", id="run-coordination-agent-watch"),
    pytest.param(("comment-dispatch.md",), r"impl-dir|--section scope", id="comment-dispatch-sentinel"),
    pytest.param(("lint-qa-gate.md",), r"run-dir|suite", id="lint-qa-gate-run-dir-and-suite"),
    pytest.param(("dispatch-phase2.md",), r"phase2-base", id="phase2-base"),
    pytest.param(("dispatch-phase2.md",), r"roles_spawned", id="phase2-roles-spawned"),
    pytest.param(("dispatch-phase3.md",), r"phase2-plan-shas", id="phase3-plan-shas"),
    pytest.param(("dispatch-phase3.md",), r"base-sha", id="phase3-base-sha"),
    pytest.param(("conflict-resolution.md",), r"remote-imports", id="conflict-remote-imports"),
    pytest.param(("conflict-resolution.md",), r"--record-step", id="conflict-approved-hooks-refresh"),
    pytest.param(("run-coordination.md",), r"WATCH_BATCH", id="watched-dispatch-attempt"),
    pytest.param(("dispatch-closeout.md",), r"step-8", id="closeout-step-8"),
    pytest.param(("push.md",), r"push-status", id="push-status"),
    pytest.param(("final-report.md",), r"keep", id="final-report-keep-items"),
    pytest.param(("final-report.md",), r"run-dir|report-stub|stub", id="final-report-run-dir"),
]

#: Resume steps: each carries the ``check`` then ``read`` rule, so a compaction or spawn failure restarts from it.
_RESUMERS: list[Any] = [
    pytest.param(name, id=name.removesuffix(".md"))
    for name in (
        "item-selection.md",
        "exec-approval.md",
        "dispatch-prelude.md",
        "dispatch-phase1.md",
        "dispatch-phase2.md",
        "dispatch-phase3.md",
        "dispatch-closeout.md",
        "conflict-resolution.md",
        "lint-qa-gate.md",
        "report-merge.md",
        "push.md",
        "final-report.md",
        "comment-dispatch.md",
    )
]


class TestModeFilesRecordState:
    """Each step that writes resolve state also records it in the run record."""

    @pytest.mark.parametrize(("files", "state"), _WRITERS)
    def test_writer_records_state_with_run_record_set(self, files: tuple[str, ...], state: str) -> None:
        """A fenced block with a ``run_record.py set`` call also names the state this boundary persists.

        Sentinels and files stay the compatibility copy; the record is what a resume trusts, so a boundary without a
        ``set`` call beside its write cannot be recovered from the record alone.
        """
        blocks = _blocks_with_set(files)
        matching = [text for text in blocks if re.search(state, text)]
        assert matching, (
            f"boundary not recorded: none of {', '.join(files)} has a fenced block with `run_record.py set` "
            f"that names /{state}/ ({len(blocks)} set block(s) found); add the set call beside the write"
        )


class TestModeFilesResumeFromRecord:
    """Each resuming step checks the run record and reads its state from it before acting."""

    @pytest.mark.parametrize("name", _RESUMERS)
    def test_resume_step_checks_then_reads_the_record(self, name: str) -> None:
        """A fenced block holds ``check --skill resolve`` and a ``read`` (or one ``resume``), and stops when it fails.

        After a compaction or spawn failure the step must refuse a missing, corrupt, wrong-skill or stale record with
        the named reason and never guess state from report text, branch names or conversation.
        """
        resuming = [
            "\n".join(body)
            for _, body in _fenced_blocks(_mode_lines(name))
            if any(_CHECK_RE.search(line) for line in body)
        ]
        assert resuming, f"resume rule missing in {name}: no fenced block runs `run_record.py check`"
        complete = [
            text
            for text in resuming
            if "--skill resolve" in text and any(_READ_RE.search(line) for line in text.splitlines())
        ]
        assert complete, f"resume rule incomplete in {name}: a check block needs `--skill resolve` and a `read` call"
        assert any("BLOCKED" in text for text in complete), f"resume rule in {name} never stops on a refused check"


class TestSkillCompactionBlock:
    """The skill's compaction block states the record-based resume rule."""

    def test_names_helper_and_every_refusal_reason(self) -> None:
        """The ``<compaction>`` block names ``run_record.py`` and every refusal reason a resume must stop on.

        The block is what a resumed run reads first, so a missing reason leaves one refusal without a stop rule.
        """
        lines = _SKILL.read_text(encoding="utf-8").splitlines()
        start = next(number for number, line in enumerate(lines) if line.strip() == "<compaction>")
        end = next(number for number, line in enumerate(lines) if line.strip() == "</compaction>")
        block = "\n".join(lines[start:end])

        assert "run_record.py" in block, "compaction block never names run_record.py"
        suffixes = [reason.removeprefix("run-record") for reason in _REASONS]
        missing = [suffix for suffix in suffixes if suffix not in block]
        assert not missing, f"compaction block lacks refusal reason(s): {missing}"
