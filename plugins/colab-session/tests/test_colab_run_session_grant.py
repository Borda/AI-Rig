"""One session approval for every run name of a repository on one hardware type, and the limits those runs share."""

from __future__ import annotations

import json
import re
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

import colab_run
import pytest
from _colab import registry as colab_registry
from _colab import scope as colab_scope
from _colab import up as colab_up
from _colab.constants import UNKNOWN_OWNER
from _colab.records import Entry
from _colab_fakes import PROFILE_CMD, Harness, Killed, Outcome, second_checkout

#: What a question says about later runs, for the hardware the tests ask for.
_SHARED = (
    "Approve agent session also covers later requests under any run name in this repository on T4, while all of them "
    "together stay within these limits."
)
_REFUSED = colab_run.Exit.REFUSED
#: A second command, so a kept runtime needs a second request.
_SECOND_CMD = "python -c 'print(2)'"
#: Limits of a run that keeps its runtime and whose job may take eight minutes.
_KEEP = ("--keep-runtime", "--profile-timeout", "480")
#: Longest a thread of a test waits for the other one (seconds); only a hang reaches it.
_HANG_S = 60


@dataclass(frozen=True)
class Run:
    """One run name of a checkout with its own state file."""

    harness: Harness
    name: str

    @property
    def folder(self) -> Path:
        """Return the run's folder with its requests and questions."""
        return self.harness.repo / ".temp" / "colab" / self.name

    @property
    def state_path(self) -> Path:
        """Return the run's state file, which lies outside its folder as a research campaign's does."""
        return self.harness.repo / "state" / f"{self.name}.json"

    def call(self, *args: str) -> Outcome:
        """Run one helper subcommand on this run's state file."""
        return self.harness.call("--state-file", str(self.state_path), *args)

    def request(self, minutes: int = 40, *flags: str) -> Outcome:
        """Write a request for some runtime minutes; later flags win over the defaults."""
        base = ("--hw", "T4", "--max-runtime-minutes", str(minutes), "--profile-cmd", PROFILE_CMD)
        outcome = self.call("request", "--run", self.name, *base, *flags)
        assert outcome.code == 0, outcome.text
        return outcome

    def approve(self, minutes: int = 60, *flags: str, answer: str = "Approve agent session") -> str:
        """Write a request, answer its question and return the question."""
        question = Path(self.request(minutes, *flags).value("QUESTION") or "").read_text(encoding="utf-8")
        self.harness.answer(question, answer)
        return question

    def use(self, minutes: float) -> None:
        """Hold a runtime for some minutes and release it."""
        self.start()
        self.harness.clock.now += minutes * 60
        self.stop()

    def start(self) -> None:
        """Allocate a runtime under the newest request."""
        outcome = self.call("up")
        assert outcome.code == 0, outcome.text

    def stop(self) -> None:
        """Release the runtime."""
        outcome = self.call("down")
        assert outcome.code == 0, outcome.text

    def record(self) -> dict:
        """Return the only allocation record of this run."""
        (path,) = self.records()
        return json.loads(path.read_text(encoding="utf-8"))

    def change_record(self, **changes: object) -> None:
        """Change fields of the only allocation record of this run; a field changed to ``...`` is removed."""
        (path,) = self.records()
        record = {**self.record(), **changes}
        kept = {key: value for key, value in record.items() if value is not ...}
        path.write_text(json.dumps(kept), encoding="utf-8")

    def change_share(self, **changes: object) -> None:
        """Change fields of the only share in this run's only allocation record."""
        (share,) = self.record()["shares"]
        self.change_record(shares=[{**share, **changes}])

    def assigned(self) -> bool:
        """Return whether Colab still holds a runtime of this run."""
        return any(name.startswith(f"airig-{self.name}-") for name, _hw in self.harness.fake.assignments.values())

    def records(self) -> list[Path]:
        """Return the files of this run's allocation records, open and closed."""
        folder = self.harness.repo / ".temp" / "colab" / "registry"
        return sorted(folder.rglob(f"airig-{self.name}-*.json"))


def _covered(outcome: Outcome) -> bool:
    """Return whether the helper said that an earlier session approval covers the request."""
    return "APPROVAL=session" in outcome.lines


def _verdict(outcome: Outcome) -> tuple[int, str | None, str | None]:
    """Return the exit code, approval state and next action of a gated call."""
    return outcome.code, outcome.value("APPROVAL"), outcome.value("NEXT")


def _damage(path: Path) -> None:
    """Cut a file short."""
    path.write_text(path.read_text(encoding="utf-8")[:40], encoding="utf-8")


def _damage_record(run: Run) -> None:
    """Cut the run's allocation record short."""
    (record,) = run.records()
    _damage(record)


def _damage_state(run: Run) -> None:
    """Cut the run's state file short."""
    _damage(run.state_path)


def _damage_request(run: Run) -> None:
    """Cut the run's first request file short."""
    _damage(run.folder / "request-1.json")


def _remove_requests(run: Run) -> None:
    """Delete the run's request files."""
    for path in run.folder.glob("request-*.json"):
        path.unlink()


def _remove_state(run: Run) -> None:
    """Delete the run's state file."""
    run.state_path.unlink()


def _remove_binding(run: Run) -> None:
    """Delete the record that names the run's state file."""
    (run.folder / "owner.json").unlink()


def _remove_folder(run: Run) -> None:
    """Delete the run's folder and keep its allocation record."""
    shutil.rmtree(run.folder)


def _remove_everything(run: Run) -> None:
    """Delete all files of a run but its allocation record."""
    _remove_folder(run)
    _remove_state(run)


def _add_unnamed_record(run: Run) -> None:
    """Put a file that names no run among the allocation records."""
    (run.records()[0].parent / "notes.json").write_text("{}", encoding="utf-8")


def _overrun(run: Run) -> None:
    """Let five minutes pass, more than the run has left, without a call that would stop its runtime."""
    run.harness.clock.now += 5 * 60


#: Ways to lose every file of a run except its allocation record.
_LOST_FILES = [
    pytest.param(_remove_folder, id="run-folder-gone"),
    pytest.param(_remove_requests, id="requests-gone"),
    pytest.param(_damage_request, id="request-damaged"),
    pytest.param(_remove_state, id="state-file-gone"),
    pytest.param(_damage_state, id="state-file-damaged"),
    pytest.param(_remove_binding, id="binding-gone"),
    pytest.param(_remove_everything, id="everything-gone"),
]


def _enter_codex(harness: Harness) -> None:
    """Let the next calls run in a Codex thread."""
    del harness.environ["CLAUDE_CODE_SESSION_ID"]
    harness.environ["CODEX_THREAD_ID"] = "01912abc-56ab-7abc-8000-0123456789ab"


@pytest.fixture
def granting(harness: Harness) -> Run:
    """Return a run whose question for 60 minutes was answered with a session approval and that used nothing yet."""
    run = Run(harness, "first")
    run.approve(60)
    return run


@pytest.fixture
def beta(harness: Harness) -> Run:
    """Return a second run name of the same checkout."""
    return Run(harness, "beta")


@pytest.fixture
def gamma(harness: Harness) -> Run:
    """Return a third run name of the same checkout."""
    return Run(harness, "gamma")


class TestQuestion:
    """The question names what a session approval covers beyond its own run."""

    @pytest.mark.parametrize(
        ("hardware", "sentence"),
        [
            pytest.param("T4", _SHARED, id="gpu"),
            pytest.param("v5e1", _SHARED.replace("T4", "v5e1"), id="tpu"),
        ],
    )
    def test_says_later_runs_share_its_limits(self, beta: Run, hardware: str, sentence: str) -> None:
        """The user reads that other run names are covered, on which hardware, and that one total caps them."""
        question = beta.approve(60, "--hw", hardware)

        assert sentence in question.splitlines()
        assert len(question) <= colab_run.QUESTION_CAP

    def test_codex_question_leaves_session_approval_out(self, harness: Harness, beta: Run) -> None:
        """Codex offers no session approval, so its question promises none."""
        _enter_codex(harness)

        question = Path(beta.request().value("QUESTION") or "").read_text(encoding="utf-8")

        assert "Approve agent session" not in question


class TestCoverage:
    """Another run name needs no question while it asks for nothing the granting question left out."""

    def test_second_run_name_is_covered(self, granting: Run, beta: Run) -> None:
        """A new run name works from allocation to release under the approval given for another one."""
        outcome = beta.request(40)
        done = beta.call("batch", "--command", PROFILE_CMD)

        assert _covered(outcome)
        assert (done.code, done.value("RELEASE")) == (0, "verified"), done.text

    def test_once_answer_covers_no_other_run(self, harness: Harness, beta: Run) -> None:
        """``Approve once`` stays an approval of one request."""
        Run(harness, "first").approve(60, answer="Approve once")

        outcome = beta.request(40)

        assert not _covered(outcome)
        assert _verdict(beta.call("up")) == (_REFUSED, "missing", "ask")

    @pytest.mark.parametrize(
        "flags",
        [
            pytest.param(("--hw", "L4"), id="other-hardware"),
            pytest.param(("--max-runtime-minutes", "61"), id="more-minutes"),
            pytest.param(("--max-units", "6"), id="more-units"),
            pytest.param(("--include", "state/extras"), id="new-include"),
            pytest.param(("--worktree",), id="uncommitted-upload"),
            pytest.param(("--scope-file", "src/**"), id="program-scope"),
            pytest.param(("--keep-runtime",), id="runtime-kept-longer"),
        ],
    )
    def test_run_asking_for_more_is_asked(self, harness: Harness, beta: Run, flags: tuple[str, ...]) -> None:
        """Nothing is allocated for what the granting question did not show, until the user answers."""
        (harness.repo / "state" / "extras").mkdir(parents=True)
        (harness.repo / "state" / "extras" / "data.txt").write_text("text\n", encoding="utf-8", newline="\n")
        Run(harness, "first").approve(60, "--max-units", "5")
        assert _covered(Run(harness, "gamma").request(40, "--max-units", "5"))

        outcome = beta.request(40, "--max-units", "5", *flags)

        assert not _covered(outcome)
        assert _verdict(beta.call("up")) == (_REFUSED, "missing", "ask")
        assert harness.fake.commands("new") == []

    def test_other_repository_is_asked(self, harness: Harness, granting: Run, tmp_path: Path) -> None:
        """The same session in another checkout asks, also when that one was copied with the granting run's folder."""
        (tmp_path / "elsewhere").mkdir()
        other = second_checkout(harness, (tmp_path / "elsewhere").resolve())
        other.environ["CLAUDE_CONFIG_DIR"] = harness.environ["CLAUDE_CONFIG_DIR"]
        run = Run(other, "beta")
        shutil.copytree(granting.folder, Run(other, "first").folder)

        outcome = run.request(40)

        assert not _covered(outcome)
        assert _verdict(run.call("up")) == (_REFUSED, "missing", "ask")

    def test_later_decline_ends_it_for_every_run(self, harness: Harness, beta: Run, gamma: Run) -> None:
        """A ``Decline`` to the granting question stops a run already started under it and any new one."""
        question = Run(harness, "first").approve(60)
        beta.request(20)
        beta.start()

        harness.answer(question, "Decline")

        assert _verdict(beta.call("sync")) == (_REFUSED, "missing", "ask")
        assert not _covered(gamma.request(20))

    def test_codex_has_no_session_approval(self, harness: Harness, granting: Run, beta: Run) -> None:
        """A Codex thread asks for every run, whatever a Claude Code transcript holds."""
        _enter_codex(harness)

        assert not _covered(beta.request(20))


class TestEarlierGrant:
    """A session approval of version 0.5.4, whose question named no other run, covers its own run only."""

    @pytest.fixture
    def earlier(self, harness: Harness) -> Run:
        """Return a run with a request file of version 0.5.4 whose question got a session approval."""
        run = Run(harness, "first")
        run.request(60)
        path = run.folder / "request-1.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        scope = colab_scope.Scope.from_json(record["scope"])
        record["scope"].update(env_file=None, env_keys=[], short_env_keys=[])
        record.update(schema=2, digest=scope.digest(record["request_id"], schema=2))
        record.pop("all_runs")
        path.write_text(json.dumps(record), encoding="utf-8")
        question = colab_scope.render_question(colab_scope.Request.from_json(record, path.name))
        assert "any run name" not in question
        harness.answer(question, "Approve agent session")
        return run

    def test_covers_its_own_run(self, earlier: Run) -> None:
        """The run it named goes on without a question after the update."""
        assert _covered(earlier.request(40))
        assert earlier.call("up").code == 0

    def test_covers_no_other_run(self, earlier: Run, beta: Run) -> None:
        """Its question never spoke of other run names, so they are asked."""
        assert not _covered(beta.request(40))
        assert _verdict(beta.call("up")) == (_REFUSED, "missing", "ask")

    def test_caps_total_of_its_run(self, earlier: Run) -> None:
        """What its run used since counts against it."""
        earlier.request(40)
        earlier.use(30)

        assert not _covered(earlier.request(31))
        assert _covered(earlier.request(30))

    def test_changed_request_file_does_not_widen_it(self, earlier: Run, beta: Run) -> None:
        """A request file changed to name every run no longer gives the question the user answered."""
        path = earlier.folder / "request-1.json"
        path.write_text(
            json.dumps({**json.loads(path.read_text(encoding="utf-8")), "all_runs": True}), encoding="utf-8"
        )

        assert not _covered(beta.request(40))


class TestOrder:
    """An approval covers what is asked after it, by the time both requests were written."""

    def test_request_written_before_approval_is_asked(self, harness: Harness, beta: Run) -> None:
        """The user answers a question about later requests, so an older one of another run needs its own answer."""
        beta.request(40)
        harness.clock.now += 5
        Run(harness, "first").approve(60)

        assert _verdict(beta.call("up")) == (_REFUSED, "missing", "ask")

    @pytest.mark.parametrize("name", ["first", "beta"])
    def test_clock_set_back_after_approval_asks(self, harness: Harness, granting: Run, name: str) -> None:
        """A clock corrected by two hours never makes earlier use look like use from before the approval."""
        harness.clock.now -= 7200

        assert not _covered(Run(harness, name).request(60))

    def test_clock_set_back_during_run_counts_all_it_reserved(
        self, harness: Harness, granting: Run, beta: Run, gamma: Run
    ) -> None:
        """A runtime that seems to end before it began used an unknown time, so its whole limit counts."""
        harness.clock.now += 7200
        beta.request(40)
        beta.start()
        harness.clock.now -= 3600
        beta.stop()

        assert not _covered(gamma.request(21))
        assert _covered(gamma.request(20))


class TestDeclinedRun:
    """A user who declined a run is asked again before that run starts."""

    def _decline(self, run: Run) -> None:
        """Ask for more than the approval holds and answer ``Decline``."""
        run.harness.clock.now += 5
        run.approve(61, answer="Decline")

    def test_smaller_request_of_declined_run_is_asked(self, granting: Run, beta: Run, gamma: Run) -> None:
        """An older session approval does not start what the user just refused; other run names stay covered."""
        self._decline(beta)

        outcome = beta.request(20)

        assert not _covered(outcome)
        assert outcome.value("SESSION_LEFT") is None
        assert _verdict(beta.call("up")) == (_REFUSED, "missing", "ask")
        assert _covered(gamma.request(20))

    @pytest.mark.parametrize("answer", ["Approve once", "Approve agent session"])
    def test_later_approval_of_that_run_lifts_it(self, granting: Run, beta: Run, answer: str) -> None:
        """Once the user approved a question of that run again, the session approval covers it as before."""
        self._decline(beta)
        beta.approve(60, answer=answer)

        assert _covered(beta.request(20))

    @pytest.mark.parametrize("elsewhere", [True, False])
    def test_no_ends_only_the_run_of_its_own_checkout(
        self, harness: Harness, granting: Run, beta: Run, elsewhere: bool
    ) -> None:
        """A no to a run of the same name in another checkout is not about the one that works here."""
        beta.request(20)
        question = Path(beta.request(20).value("QUESTION") or "").read_text(encoding="utf-8")
        beta.start()
        other = re.sub(r" from .+\. Includes: ", " from /srv/other. Includes: ", question)
        harness.answer(other if elsewhere else question, "Decline")

        assert (beta.call("sync").code == 0) is elsewhere

    def test_later_session_approval_of_another_run_lifts_it(self, granting: Run, beta: Run, gamma: Run) -> None:
        """The newer question names every run, so its answer is the user's last word."""
        self._decline(beta)
        gamma.approve(60)

        assert _covered(beta.request(20))


class TestSeveralApprovals:
    """The newest session approval caps everything after it."""

    @pytest.fixture
    def extras(self, harness: Harness) -> tuple[str, str]:
        """Return the flags of an include only the older question shows."""
        folder = harness.repo / "state" / "extras"
        folder.mkdir(parents=True)
        (folder / "data.txt").write_text("text\n", encoding="utf-8", newline="\n")
        return "--include", "state/extras"

    def test_limits_do_not_add_up(self, harness: Harness, granting: Run, beta: Run, gamma: Run) -> None:
        """Two approvals of 60 minutes leave 60 minutes for all later runs, as the newer question says."""
        harness.clock.now += 5
        Run(harness, "second").approve(60)
        harness.clock.now += 5
        beta.request(40)
        beta.use(39)

        assert not _covered(gamma.request(22))
        assert _covered(gamma.request(21))

    def test_request_only_older_one_covers_needs_room_in_both(
        self, harness: Harness, beta: Run, gamma: Run, extras: tuple[str, str]
    ) -> None:
        """An include of the older question is still approved, and its use counts in both totals."""
        Run(harness, "first").approve(60, *extras)
        harness.clock.now += 5
        Run(harness, "second").approve(30)
        harness.clock.now += 5
        assert not _covered(beta.request(31, *extras))
        assert _covered(beta.request(20, *extras))
        beta.use(20)

        assert len(beta.record()["shares"]) == 2
        assert not _covered(gamma.request(11))
        assert not _covered(gamma.request(11, *extras))
        assert _covered(gamma.request(10, *extras))

    def test_older_approval_keeps_its_own_limit(
        self, harness: Harness, beta: Run, gamma: Run, extras: tuple[str, str]
    ) -> None:
        """Room in the newer approval does not widen the older one whose include a request needs."""
        Run(harness, "first").approve(30, *extras)
        harness.clock.now += 5
        Run(harness, "second").approve(60)
        harness.clock.now += 5
        beta.request(20, *extras)
        beta.use(20)

        assert not _covered(gamma.request(11, *extras))
        assert _covered(gamma.request(10, *extras))
        assert _covered(gamma.request(40))

    def test_run_under_newer_answer_takes_nothing_from_older(self, harness: Harness, granting: Run, beta: Run) -> None:
        """What a question asked for is approved by its own answer, not by an earlier one."""
        harness.clock.now += 5
        second = Run(harness, "second")
        question = second.approve(60)
        second.use(30)

        harness.answer(question, "Decline")

        assert _covered(beta.request(60))


class TestSharedMinutes:
    """The approved minutes cap all covered runs together."""

    @pytest.mark.parametrize(("minutes", "covered"), [pytest.param(30, True, id="rest"), (31, False)])
    def test_run_after_another_gets_what_is_left(
        self, granting: Run, beta: Run, gamma: Run, minutes: int, covered: bool
    ) -> None:
        """A finished run counts with the time it used, not with the limit it asked for."""
        beta.request(50)
        beta.use(30)

        assert _covered(gamma.request(minutes)) is covered

    @pytest.mark.parametrize(("minutes", "covered"), [pytest.param(20, True, id="rest"), (21, False)])
    def test_run_beside_another_gets_what_it_cannot_use(
        self, harness: Harness, granting: Run, beta: Run, gamma: Run, minutes: int, covered: bool
    ) -> None:
        """A run that holds a runtime counts with its whole limit, however little it used so far."""
        beta.request(40)
        beta.start()
        harness.clock.now += 5 * 60

        assert _covered(gamma.request(minutes)) is covered

    def test_two_active_runs_both_go_on(self, harness: Harness, granting: Run, beta: Run, gamma: Run) -> None:
        """Runs that share the total are each held to their own limit and never asked again halfway."""
        beta.request(40)
        beta.start()
        gamma.request(20)
        gamma.start()
        harness.clock.now += 10 * 60

        assert (beta.call("sync").code, gamma.call("sync").code) == (0, 0)

    def test_covered_run_is_checked_again_when_it_starts(self, granting: Run, beta: Run, gamma: Run) -> None:
        """Two requests that fit one by one do not both start when their sum does not fit."""
        assert _covered(beta.request(40))
        assert _covered(gamma.request(40))
        beta.start()

        assert _verdict(gamma.call("up")) == (_REFUSED, "missing", "ask")
        assert len(gamma.harness.fake.commands("new")) == 1

    def test_later_request_of_covered_run_counts_everything_it_used(self, granting: Run, beta: Run) -> None:
        """A second request under the same run name does not start the count again."""
        beta.request(40)
        beta.use(25)

        assert not _covered(beta.request(36))
        assert _covered(beta.request(35))

    def test_time_before_grant_is_not_held_against_it(self, harness: Harness, beta: Run) -> None:
        """Only what is used after the granting request counts, also in the granting run."""
        first = Run(harness, "first")
        first.approve(120, answer="Approve once")
        first.use(90)
        beta.approve(120, answer="Approve once")
        beta.use(90)

        first.approve(60)

        assert _covered(beta.request(60))

    def test_run_approved_on_its_own_is_not_counted(self, granting: Run, beta: Run, gamma: Run) -> None:
        """Time the user approved in another question leaves the session approval as it was."""
        beta.approve(100, answer="Approve once")
        beta.use(100)

        assert _covered(gamma.request(60))
        assert granting.call("up").code == 0


class TestRunningWork:
    """A runtime that took its share goes on until its own limit, whatever happens to other runs."""

    @pytest.fixture
    def job(self, harness: Harness, beta: Run, gamma: Run) -> tuple[str, ...]:
        """Run the job of beta's second request on its kept runtime while gamma holds one with a minute left."""
        Run(harness, "first").approve(60, *_KEEP)
        gamma.request(10)
        gamma.start()
        beta.request(48, *_KEEP)
        assert beta.call("batch", "--command", PROFILE_CMD).code == 0
        harness.clock.now += 60
        assert _covered(beta.request(48, *_KEEP, "--profile-cmd", _SECOND_CMD))
        harness.clock.now += 8 * 60
        harness.fake.job_mode = "pending"
        call = ("batch", "--command", _SECOND_CMD)
        assert beta.call(*call).code == colab_run.Exit.RUNNING
        return call

    @pytest.mark.parametrize(
        "harm",
        [
            pytest.param(_overrun, id="overrun"),
            pytest.param(_remove_folder, id="folder-gone"),
            pytest.param(_damage_state, id="state-file"),
            pytest.param(_damage_record, id="allocation-record"),
        ],
    )
    def test_second_request_on_kept_runtime_goes_on(
        self, harness: Harness, beta: Run, gamma: Run, job: tuple[str, ...], harm: Callable[[Run], None]
    ) -> None:
        """The running job delivers although the other run uses too much or its files break."""
        harm(gamma)

        waiting = beta.call(*job)
        harness.fake.finish_pending()
        done = beta.call(*job)

        assert (waiting.code, done.code) == (colab_run.Exit.RUNNING, 0), waiting.text
        assert beta.assigned()

    @pytest.mark.parametrize(
        "harm", [pytest.param(_remove_folder, id="folder"), pytest.param(_damage_record, id="record")]
    )
    def test_granting_run_goes_on(self, harness: Harness, harm: Callable[[Run], None]) -> None:
        """A job under the user's own answer to its question goes on when an unrelated run's files break."""
        first, other = Run(harness, "first"), Run(harness, "other")
        first.approve(60, *_KEEP)
        assert first.call("batch", "--command", PROFILE_CMD).code == 0
        harness.clock.now += 60
        first.approve(90, *_KEEP, "--profile-cmd", _SECOND_CMD)
        harness.fake.job_mode = "pending"
        call = ("batch", "--command", _SECOND_CMD)
        assert first.call(*call).code == colab_run.Exit.RUNNING
        other.approve(30, answer="Approve once")
        other.use(1)

        harm(other)

        assert first.call(*call).code == colab_run.Exit.RUNNING
        assert first.assigned()

    def test_later_answer_to_open_question_does_not_end_it(self, harness: Harness, beta: Run, gamma: Run) -> None:
        """A run goes on under the approval it started with when a newer question gets its answer meanwhile."""
        Run(harness, "first").approve(50)
        harness.clock.now += 5
        question = Path(gamma.request(60).value("QUESTION") or "").read_text(encoding="utf-8")
        harness.clock.now += 5
        beta.request(20)
        beta.start()

        harness.answer(question, "Approve agent session")
        gamma.start()

        assert beta.call("sync").code == 0

    def test_runtime_known_gone_is_reported_as_lost(
        self, harness: Harness, granting: Run, beta: Run, gamma: Run
    ) -> None:
        """Another run's listing may end the record first; the run then hears of its lost runtime, not of a file."""
        beta.request(20)
        beta.start()
        harness.fake.assignments.clear()
        assert gamma.call("preflight").code == 0

        outcome = beta.call("sync")

        assert (outcome.value("APPROVAL"), outcome.value("COLAB_FAIL")) == (None, "runtime-lost"), outcome.text

    def test_decline_of_granting_question_ends_it(self, harness: Harness, beta: Run) -> None:
        """The user's word still ends work whose share is on record."""
        question = Run(harness, "first").approve(60)
        beta.request(20)
        beta.start()

        harness.answer(question, "Decline")

        assert _verdict(beta.call("sync")) == (_REFUSED, "missing", "ask")


class TestKeptRuntime:
    """A kept runtime that serves another covered request counts what it used and what it may still use."""

    @pytest.fixture
    def held(self, harness: Harness, granting: Run, beta: Run) -> Run:
        """Return a covered run that holds its runtime for ten minutes already."""
        beta.request(20)
        beta.start()
        harness.clock.now += 10 * 60
        return beta

    def test_next_request_gets_what_is_left(self, held: Run, gamma: Run) -> None:
        """Ten used minutes and fifty new ones fill the approval, so another run is asked."""
        assert _covered(held.request(50))
        assert held.call("sync").code == 0

        assert not _covered(gamma.request(1))

    def test_request_without_room_asks_and_stops_nothing(self, held: Run) -> None:
        """A request that does not fit waits for the user while the runtime stays."""
        assert not _covered(held.request(51))

        assert _verdict(held.call("sync")) == (_REFUSED, "missing", "ask")
        assert held.assigned()

    def test_runtime_started_under_other_answer_counts_from_request_on(
        self, harness: Harness, beta: Run, gamma: Run
    ) -> None:
        """Time the user approved in another answer is not held against the session approval."""
        beta.approve(30, answer="Approve once")
        beta.start()
        harness.clock.now += 20 * 60
        Run(harness, "first").approve(60)
        beta.request(40)
        harness.clock.now += 5 * 60
        assert beta.call("sync").code == 0
        harness.clock.now += 5 * 60
        beta.stop()

        assert not _covered(gamma.request(51))
        assert _covered(gamma.request(50))

    def test_other_run_that_took_room_meanwhile_keeps_it(self, harness: Harness, held: Run, gamma: Run) -> None:
        """A second request that fitted when it was written is checked again before the runtime serves it."""
        assert _covered(held.request(40))
        gamma.request(20)
        gamma.start()

        assert _verdict(held.call("sync")) == (_REFUSED, "missing", "ask")
        assert (held.assigned(), held.record()["shares"][0]["runtime_ms"]) == (True, 20 * 60_000)

    def test_request_numbered_anew_is_checked_again(self, harness: Harness, held: Run) -> None:
        """Request 1 written after the run's files were deleted is not the request 1 the share was taken for."""
        harness.clock.now += 9 * 60
        _remove_requests(held)
        _remove_state(held)

        outcome = held.request(45)

        assert (outcome.value("REQUEST"), _covered(outcome)) == ("1", False)
        assert _verdict(held.call("up")) == (_REFUSED, "missing", "ask")
        assert held.assigned()

    def test_call_that_dies_before_its_second_look_starts_nothing(
        self, harness: Harness, held: Run, gamma: Run
    ) -> None:
        """The larger share is written, another run started meanwhile, and the call never compared the two."""
        assert _covered(held.request(40))
        assert _covered(gamma.request(20))
        save = colab_registry._save_entry

        def die_after_write(*args: object) -> None:
            """Let the other run start, save, and end the call."""
            with mock.patch.object(colab_registry, "_save_entry", save):
                gamma.start()
            save(*args)
            raise Killed

        with mock.patch.object(colab_registry, "_save_entry", die_after_write), pytest.raises(Killed):
            held.call("sync")

        assert _verdict(held.call("sync")) == (_REFUSED, "missing", "ask")

    def test_runtime_past_its_limit_counts_with_real_use(self, harness: Harness, held: Run, gamma: Run) -> None:
        """A runtime nobody stopped in time takes more than it reserved."""
        harness.clock.now += 20 * 60

        assert not _covered(gamma.request(31))
        assert _covered(gamma.request(30))

    def test_ended_record_takes_no_new_share(self, harness: Harness, granting: Run, beta: Run) -> None:
        """A record kept only for an unproven candidate has nothing left to use under the next request."""
        beta.approve(20, answer="Approve once")
        beta.start()
        candidate = {"endpoint": "gpu-t4-s-ep9", "state": "open", "seen_at": harness.clock.now}
        gone = {"endpoint": None, "released_endpoint": "gpu-t4-s-ep1", "ended_at": harness.clock.now}
        beta.change_record(state="candidates", candidates=[candidate], **gone)
        assert _covered(beta.request(20))

        beta.call("sync")

        assert beta.record()["shares"] == []

    def test_room_lost_while_share_is_written_restores_it(self, held: Run, gamma: Run) -> None:
        """When another run takes the room in the same moment, the record keeps the share it had."""
        assert _covered(held.request(40))
        assert _covered(gamma.request(20))
        before, save = held.record(), colab_registry._save_entry

        def other_first(*args: object) -> None:
            """Let the other run start before this run's share is written."""
            with mock.patch.object(colab_registry, "_save_entry", save):
                gamma.start()
            save(*args)

        with mock.patch.object(colab_registry, "_save_entry", other_first):
            refused = held.call("sync")

        assert _verdict(refused) == (_REFUSED, "missing", "ask")
        assert held.record() == before


class TestSessionLeft:
    """``request`` says what an approval that covers everything but room has left."""

    @pytest.mark.parametrize(
        ("flags", "left"),
        [
            pytest.param((), "54 min", id="minutes"),
            pytest.param(("--max-units", "5"), "54 min, 3.5 units", id="units-too"),
        ],
    )
    def test_names_rest_that_is_covered(
        self, harness: Harness, beta: Run, gamma: Run, flags: tuple[str, ...], left: str
    ) -> None:
        """After five minutes and a bit, the usual limits no longer fit and the rest does."""
        Run(harness, "first").approve(60, *flags)
        beta.request(60, *flags)
        beta.start()
        harness.fake.balance = "98.50"
        harness.clock.now += 5.2 * 60
        beta.stop()

        assert gamma.request(60, *flags).values("SESSION_LEFT") == [left]
        rest = left.split()
        assert _covered(gamma.request(int(rest[0]), *flags, *(("--max-units", rest[2]) if flags else ())))

    def test_says_when_held_runtimes_take_all(self, granting: Run, beta: Run, gamma: Run) -> None:
        """Nothing smaller fits until another run releases its runtime."""
        beta.request(60)
        beta.start()

        assert gamma.request(10).value("SESSION_LEFT") == "0 min; the runtimes still held take all of it"

    def test_own_runtime_counts_with_its_use_only(self, harness: Harness, granting: Run, beta: Run) -> None:
        """The run that holds the runtime may ask for all it has not used yet, less a minute it uses meanwhile."""
        beta.request(40)
        beta.start()
        harness.clock.now += 10 * 60

        assert beta.request(60).value("SESSION_LEFT") == "49 min"
        harness.clock.now += 59
        assert _covered(beta.request(49))

    @pytest.mark.parametrize(
        ("minutes", "flags"),
        [
            pytest.param(20, (), id="covered"),
            pytest.param(60, ("--worktree",), id="new-scope"),
            pytest.param(61, (), id="larger"),
        ],
    )
    def test_silent_when_room_is_not_what_is_missing(
        self, granting: Run, beta: Run, gamma: Run, minutes: int, flags: tuple[str, ...]
    ) -> None:
        """A covered request needs no hint, and one that asks for something new needs the question anyway."""
        beta.request(20)
        beta.use(10)

        assert gamma.request(minutes, *flags).value("SESSION_LEFT") is None


class TestFreshAnswer:
    """An answer to exactly this question starts the work unless other runs took a share of it."""

    @pytest.mark.parametrize("harm", _LOST_FILES)
    def test_unreadable_run_without_share_does_not_matter(self, harness: Harness, harm: Callable[[Run], None]) -> None:
        """A run approved on its own that still holds a runtime is no reason to ask twice."""
        other = Run(harness, "other")
        other.approve(60, answer="Approve once")
        other.start()
        harm(other)
        first = Run(harness, "first")
        first.approve(60)

        assert first.call("up").code == 0

    def test_unreadable_record_names_file_and_way_out(self, harness: Harness) -> None:
        """Nobody can tell whose share a damaged allocation record holds; approving once works all the same."""
        other, first = Run(harness, "other"), Run(harness, "first")
        other.approve(60, answer="Approve once")
        other.use(5)
        _damage_record(other)
        question = first.approve(60)

        refused = first.call("up")

        assert _verdict(refused) == (_REFUSED, "invalid", "ask")
        assert "registry/closed/airig-other-1.json" in refused.text
        assert "Approve once" in refused.text
        harness.answer(question, "Approve once")
        assert first.call("up").code == 0

    def test_failed_measurement_does_not_ask_again(self, harness: Harness) -> None:
        """Units of the run's own first runtime that were never read do not close its own approval."""
        first = Run(harness, "first")
        first.approve(60, "--max-units", "5")
        first.use(5)
        first.change_share(used=None)

        assert first.call("up").code == 0


class TestGrantingRun:
    """The run whose question was answered shares the limits it asked for."""

    def test_holding_runtime_leaves_nothing_for_others(self, granting: Run, beta: Run) -> None:
        """It may still use its whole approval, so another run asks meanwhile."""
        granting.start()

        assert not _covered(beta.request(1))

    def test_smaller_request_makes_room(self, granting: Run, beta: Run) -> None:
        """Once it asks for less, the difference is free for another run beside it."""
        assert _covered(granting.request(30))
        granting.start()

        assert _covered(beta.request(30))
        assert beta.call("up").code == 0

    def test_starts_again_only_with_what_others_left(self, granting: Run, beta: Run) -> None:
        """Its first answer covers the full limits only while no other run used part of them."""
        granting.use(10)
        beta.request(20)
        beta.use(20)

        refused = granting.call("up")
        assert _verdict(refused) == (_REFUSED, "changed", "request"), refused.text
        assert "limits that fit what is left" in refused.text
        assert not _covered(granting.request(31))
        assert _covered(granting.request(30))
        assert granting.call("up").code == 0

    def test_starts_again_while_no_other_run_used_it(self, granting: Run) -> None:
        """The same call goes on without a new request, as with a single run."""
        granting.use(10)

        assert granting.call("up").code == 0


class TestTwoCallsAtOnce:
    """Calls of two runs that overlap never both take the same part of the approval."""

    @pytest.fixture
    def both(self, granting: Run, beta: Run, gamma: Run) -> tuple[Run, Run]:
        """Return two covered runs whose limits fit one by one and not together."""
        assert _covered(beta.request(40))
        assert _covered(gamma.request(40))
        return beta, gamma

    @pytest.mark.parametrize(
        ("other_first", "codes"),
        [
            pytest.param(True, (_REFUSED, 0), id="other-starts-before-record"),
            pytest.param(False, (0, _REFUSED), id="other-starts-after-record"),
        ],
    )
    def test_only_one_starts(self, both: tuple[Run, Run], other_first: bool, codes: tuple[int, int]) -> None:
        """Whichever call writes its record second finds the first one, at any point between check and record."""
        beta, gamma = both
        save, seen = colab_up._save_entry, []

        def other() -> None:
            """Let the other run try to start, with the original write."""
            with mock.patch.object(colab_up, "_save_entry", save):
                seen.append(gamma.call("up").code)

        def save_beside_other(*args: object) -> None:
            """Write the first record before or after the other run tries to start."""
            steps: list[Callable[[], object]] = [other, lambda: save(*args)]
            for step in ([] if seen else steps if other_first else steps[::-1]) or [lambda: save(*args)]:
                step()

        with mock.patch.object(colab_up, "_save_entry", save_beside_other):
            started = beta.call("up")

        assert (started.code, *seen) == codes, started.text
        assert len(beta.harness.fake.commands("new")) == 1

    def test_never_both_when_neither_saw_other(self, both: tuple[Run, Run]) -> None:
        """Both records are written before either total is computed again; at least one call then gives way."""
        save, step, waited, done = colab_up._save_entry, threading.Barrier(2), set(), {}

        def save_and_wait(ctx: object, entry: Entry) -> None:
            """Write each call's first record once both passed their check, and go on once both are written."""
            first = entry.name not in waited
            waited.add(entry.name)
            step.wait(_HANG_S) if first else None
            save(ctx, entry)
            step.wait(_HANG_S) if first else None

        with mock.patch.object(colab_up, "_save_entry", save_and_wait):
            threads = [threading.Thread(target=lambda run=run: done.update({run.name: run.call("up")})) for run in both]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(_HANG_S)

        codes = {done["beta"].code, done["gamma"].code}
        assert codes in ({0, _REFUSED}, {_REFUSED}), [done["beta"].text, done["gamma"].text]
        assert len(both[0].harness.fake.assignments) <= 1
        assert sum(run.call("up").code == 0 for run in both) == 1

    def test_time_of_start_itself_costs_no_question(self, harness: Harness, granting: Run, beta: Run) -> None:
        """A request for exactly what is left starts although the clock moves while its record is written."""
        save = colab_up._save_entry

        def save_slowly(*args: object) -> None:
            """Take half a second for each write."""
            save(*args)
            harness.clock.now += 0.5

        assert _covered(beta.request(60))
        with mock.patch.object(colab_up, "_save_entry", save_slowly):
            started = beta.call("up")

        assert started.code == 0, started.text

    def test_refused_start_leaves_no_share(self, both: tuple[Run, Run]) -> None:
        """The call that gives way asks the user, and its record takes nothing."""
        beta, gamma = both
        save = colab_up._save_entry

        def other_first(*args: object) -> None:
            """Let the other run start before the record is written."""
            with mock.patch.object(colab_up, "_save_entry", save):
                gamma.start()
            save(*args)

        with mock.patch.object(colab_up, "_save_entry", other_first):
            refused = beta.call("up")

        assert _verdict(refused) == (_REFUSED, "missing", "ask")
        assert beta.record()["state"] == "closed"
        gamma.stop()
        assert _covered(beta.request(60))

    @pytest.mark.parametrize("step", ["_registry_files", "_entries"])
    def test_record_archived_while_total_is_read_counts_once(
        self, granting: Run, beta: Run, gamma: Run, step: str
    ) -> None:
        """A record moving to the closed folder once it was listed or read is neither unreadable nor counted twice."""
        beta.request(40)
        beta.use(30)
        ((archived,), real) = beta.records(), getattr(colab_registry, step)
        active = archived.parents[1] / archived.name

        def move_afterwards(where: object, **closed: bool) -> object:
            """Read the active folder with the record still in it, then let its run archive it."""
            if where != archived.parent and not closed:
                archived.replace(active)
            found = real(where, **closed)
            if active.exists():
                active.replace(archived)
            return found

        with mock.patch.object(colab_registry, step, move_afterwards):
            outcomes = [_covered(gamma.request(minutes)) for minutes in (30, 31)]

        assert outcomes == [True, False]


class TestInterruptedStarts:
    """An attempt counts what it reserved until its end is known, and nothing when it never got a runtime."""

    def test_refused_allocation_takes_nothing(self, granting: Run, beta: Run, gamma: Run) -> None:
        """Colab gave no runtime, so the whole approval is left."""
        beta.request(60)
        beta.harness.fake.new_outcomes = ["entitlement"]
        assert beta.call("up").code == colab_run.Exit.INFRA

        assert _covered(gamma.request(60))

    def test_lost_reply_counts_until_settled(self, harness: Harness, granting: Run, beta: Run, gamma: Run) -> None:
        """A runtime may have been allocated, so its share is kept until the attempt is proved empty."""
        beta.request(40)
        harness.fake.new_outcomes = ["lost"]
        assert beta.call("up").code == colab_run.Exit.INFRA
        assert not _covered(gamma.request(21))
        assert _covered(gamma.request(20))

        harness.clock.now += colab_run.INTENT_SETTLE_S
        beta.stop()

        assert _covered(gamma.request(60))

    def _die_starting(self, run: Run, *, allocated: bool) -> None:
        """End the run's ``up`` once its record is written, after or before the server allocated a runtime."""

        def die(name: str) -> None:
            """Stand in for the process that dies here."""
            run.harness.fake.assign(name) if allocated else None
            raise Killed(name)

        with mock.patch.object(run.harness.fake, "on_new", die), pytest.raises(Killed):
            run.call("up")

    def test_call_that_dies_after_allocation_goes_on(
        self, harness: Harness, granting: Run, beta: Run, gamma: Run
    ) -> None:
        """The next call of the run takes its runtime over, and its share counts once all the time."""
        beta.request(40)
        self._die_starting(beta, allocated=True)
        assert not _covered(gamma.request(21))

        beta.start()

        assert len(harness.fake.assignments) == 1
        assert not _covered(gamma.request(21))
        assert _covered(gamma.request(20))

    def test_call_that_dies_before_allocation_counts_until_dismissed(
        self, harness: Harness, granting: Run, beta: Run, gamma: Run
    ) -> None:
        """Nobody can tell whether a runtime was left, so the share is kept until the user says that there is none."""
        beta.request(40)
        self._die_starting(beta, allocated=False)
        assert not _covered(gamma.request(21))
        assert _covered(gamma.request(20))

        harness.call("orphans", "--dismiss", beta.records()[0].stem)

        assert _covered(gamma.request(60))
        assert beta.call("up").code == 0

    def test_new_request_after_died_call_replaces_its_share(self, harness: Harness, granting: Run, beta: Run) -> None:
        """The open attempt is the run's own, so its share makes room for the run's next request."""
        beta.request(40)
        self._die_starting(beta, allocated=True)
        harness.clock.now += 10 * 60

        assert _covered(beta.request(50))
        assert beta.call("up").code == 0

    def test_dismissed_runtime_counts_until_then(self, harness: Harness, granting: Run, beta: Run, gamma: Run) -> None:
        """A runtime ended at the user's word counts from its start to that moment."""
        beta.request(40)
        beta.start()
        beta.change_record(state="open", endpoint=None, account=UNKNOWN_OWNER)
        harness.fake.assignments.clear()
        harness.clock.now += 10 * 60

        harness.call("orphans", "--dismiss", beta.records()[0].stem)

        assert not _covered(gamma.request(51))
        assert _covered(gamma.request(50))


class TestLostFiles:
    """A run's use is read from its allocation records only, so nothing else that goes missing hides it."""

    @pytest.mark.parametrize(
        ("finished", "left"), [pytest.param(True, 50, id="finished"), pytest.param(False, 40, id="holding")]
    )
    @pytest.mark.parametrize("harm", _LOST_FILES)
    def test_total_stays(
        self, granting: Run, beta: Run, gamma: Run, harm: Callable[[Run], None], finished: bool, left: int
    ) -> None:
        """The next run gets exactly what it got before the files were lost."""
        beta.request(20)
        beta.start()
        beta.harness.clock.now += 10 * 60
        beta.stop() if finished else None

        harm(beta)

        assert not _covered(gamma.request(left + 1))
        assert _covered(gamma.request(left))
        assert gamma.call("up").code == 0

    @pytest.mark.parametrize("harm", [_remove_folder, _remove_requests, _remove_everything])
    def test_same_name_again_does_not_start_over(self, granting: Run, beta: Run, harm: Callable[[Run], None]) -> None:
        """Deleting a finished run and using its name again brings no minutes back."""
        beta.request(60)
        beta.use(50)

        harm(beta)

        assert not _covered(beta.request(11))
        assert _covered(beta.request(10))

    def test_damaged_folder_of_run_without_allocation_changes_nothing(
        self, granting: Run, beta: Run, gamma: Run
    ) -> None:
        """A run that never held a runtime used nothing."""
        beta.request(20)
        _damage_request(beta)

        assert _covered(gamma.request(60))
        assert gamma.call("up").code == 0

    def test_deleted_granting_request_approves_nothing(self, granting: Run, beta: Run) -> None:
        """An answer counts only beside the whole request file its question was made from."""
        _remove_folder(granting)

        assert not _covered(beta.request(20))
        assert _verdict(beta.call("up")) == (_REFUSED, "missing", "ask")


class TestAllocationRecords:
    """The records carry the shares, and one that cannot be read never counts as nothing used."""

    @pytest.mark.parametrize("finished", [pytest.param(True, id="finished"), pytest.param(False, id="holding")])
    @pytest.mark.parametrize(
        ("harm", "named"),
        [
            pytest.param(_damage_record, "airig-beta-1.json", id="damaged"),
            pytest.param(_add_unnamed_record, "notes.json", id="record-of-no-run"),
        ],
    )
    def test_unreadable_record_asks_and_names_it(
        self, granting: Run, beta: Run, gamma: Run, harm: Callable[[Run], None], named: str, finished: bool
    ) -> None:
        """The same small request is covered while every record is whole and asked once one is not."""
        beta.request(20)
        beta.start()
        beta.stop() if finished else None
        assert _covered(gamma.request(10))

        harm(beta)
        outcome, refused = gamma.request(10), gamma.call("up")

        assert not _covered(outcome)
        assert _verdict(refused) == (_REFUSED, "missing", "ask")
        assert named in (outcome.value("WARN") or "")
        assert named in refused.text

    @pytest.mark.parametrize(("folder", "named"), [("registry", "registry/"), ("registry/closed", "registry/closed/")])
    def test_unlistable_folder_asks_and_names_it(
        self, granting: Run, beta: Run, gamma: Run, folder: str, named: str
    ) -> None:
        """A folder replaced by a file may have held any record."""
        beta.request(20)
        beta.use(5)
        assert _covered(gamma.request(10))
        path = beta.harness.repo / ".temp" / "colab" / folder
        shutil.rmtree(path)
        path.write_text("", encoding="utf-8")

        outcome = gamma.request(10)

        assert not _covered(outcome)
        assert f".temp/colab/{named}" in re.split(", | cannot be read", outcome.value("WARN") or "")

    @pytest.mark.parametrize(
        "shares",
        [
            pytest.param(5, id="no-list"),
            pytest.param([5], id="no-object"),
            pytest.param([{}], id="empty"),
            pytest.param({"grant": "x"}, id="grant"),
            pytest.param({"request": True}, id="request"),
            pytest.param({"request": "1"}, id="request-number"),
            pytest.param({"begin": "1"}, id="begin"),
            pytest.param({"runtime_ms": -1}, id="negative-time"),
            pytest.param({"units": "-1"}, id="negative-units"),
            pytest.param({"used": 1.5}, id="used"),
            pytest.param({"balance": "x"}, id="balance"),
        ],
    )
    def test_malformed_share_makes_record_unreadable(
        self, granting: Run, beta: Run, gamma: Run, shares: object
    ) -> None:
        """A share the helper never writes is damage, never a smaller use."""
        beta.request(20)
        beta.use(5)
        (share,) = beta.record()["shares"]
        beta.change_record(shares=[{**share, **shares}] if isinstance(shares, dict) else shares)

        assert not _covered(gamma.request(10))

    def test_record_without_field_takes_no_share(self, granting: Run, beta: Run, gamma: Run) -> None:
        """A record of an earlier version is read as before and leaves the approval whole."""
        beta.request(20)
        beta.use(20)

        beta.change_record(shares=...)

        assert _covered(gamma.request(60))

    def test_run_approved_once_takes_no_share(self, granting: Run, beta: Run) -> None:
        """Only runs under a session approval have something to add up."""
        beta.approve(20, answer="Approve once")
        beta.start()

        assert beta.record()["shares"] == []

    def test_held_runtime_without_record_asks(self, granting: Run, beta: Run) -> None:
        """A share that cannot be written is never assumed, so the run asks for its next request."""
        beta.request(20)
        beta.start()
        beta.records()[0].unlink()

        beta.request(20)

        assert _verdict(beta.call("sync")) == (_REFUSED, "missing", "ask")
        assert beta.assigned()


class TestSharedUnits:
    """An approved unit limit caps all covered runs together, counted from the account's balance."""

    @pytest.fixture
    def metered(self, harness: Harness) -> Run:
        """Return a run whose session approval allows five units."""
        run = Run(harness, "first")
        run.approve(120, "--max-units", "5")
        return run

    def _spend(self, run: Run, balance: str) -> None:
        """Hold a runtime for ten minutes while the balance changes to a value."""
        run.start()
        run.harness.fake.balance = balance
        run.harness.clock.now += 600
        run.stop()

    @pytest.mark.parametrize(("units", "covered"), [pytest.param("3", True, id="rest"), ("3.01", False)])
    def test_run_after_another_gets_what_is_left(
        self, metered: Run, beta: Run, gamma: Run, units: str, covered: bool
    ) -> None:
        """Units another run used under the approval are gone for the next one."""
        beta.request(20, "--max-units", "4")
        self._spend(beta, "98.00")

        assert _covered(gamma.request(20, "--max-units", units)) is covered

    @pytest.mark.parametrize(("units", "covered"), [pytest.param("1", True, id="rest"), ("1.01", False)])
    def test_run_beside_another_gets_what_it_cannot_use(
        self, metered: Run, beta: Run, gamma: Run, units: str, covered: bool
    ) -> None:
        """A run that holds a runtime counts with its whole unit limit."""
        beta.request(20, "--max-units", "4")
        beta.start()

        assert _covered(gamma.request(20, "--max-units", units)) is covered

    def test_units_before_grant_are_not_held_against_it(self, harness: Harness, beta: Run) -> None:
        """What the granting run used under an earlier answer does not count."""
        first = Run(harness, "first")
        first.approve(60, "--max-units", "9", answer="Approve once")
        self._spend(first, "92.00")

        first.approve(60, "--max-units", "5")

        assert _covered(beta.request(20, "--max-units", "5"))

    @pytest.mark.parametrize("harm", _LOST_FILES)
    def test_lost_files_bring_no_units_back(
        self, metered: Run, beta: Run, gamma: Run, harm: Callable[[Run], None]
    ) -> None:
        """The use stays on the allocation record when the run's own files are gone and a new balance is read."""
        beta.request(20, "--max-units", "5")
        self._spend(beta, "95.50")
        harm(beta)
        assert gamma.call("preflight").code == 0

        assert not _covered(gamma.request(20, "--max-units", "0.51"))
        assert _covered(gamma.request(20, "--max-units", "0.5"))

    def test_use_hidden_by_refill_counts_all_it_reserved(self, metered: Run, beta: Run, gamma: Run) -> None:
        """A balance that rose shows no use, so a finished run counts with its whole unit limit."""
        beta.request(20, "--max-units", "2")
        self._spend(beta, "150.00")

        assert not _covered(gamma.request(20, "--max-units", "3.01"))
        assert _covered(gamma.request(20, "--max-units", "3"))

    def test_end_without_release_counts_all_it_reserved(self, metered: Run, beta: Run, gamma: Run) -> None:
        """Another run's listing shows that the runtime is gone, not what it used."""
        beta.request(20, "--max-units", "2")
        beta.start()
        beta.harness.fake.balance = "99.00"
        beta.harness.fake.assignments.clear()
        assert gamma.call("preflight").code == 0

        assert beta.record()["state"] == "closed"
        assert not _covered(gamma.request(20, "--max-units", "3.01"))
        assert _covered(gamma.request(20, "--max-units", "3"))

    @pytest.mark.parametrize(("units", "covered"), [pytest.param("3", True, id="rest"), ("3.01", False)])
    def test_next_request_on_kept_runtime_adds_to_use(self, metered: Run, beta: Run, units: str, covered: bool) -> None:
        """What the runtime used so far is gone for the requests it serves next."""
        beta.request(20, "--max-units", "4")
        beta.start()
        beta.harness.fake.balance = "98.00"
        assert beta.call("sync").code == 0

        assert _covered(beta.request(20, "--max-units", units)) is covered

    def test_refill_on_kept_runtime_counts_all_it_reserved(self, metered: Run, beta: Run) -> None:
        """A balance that rose hides the use so far, so the next request gets only what was never reserved."""
        beta.request(20, "--max-units", "2")
        beta.start()
        beta.harness.fake.balance = "150.00"
        assert beta.call("sync").code == 0

        assert not _covered(beta.request(20, "--max-units", "3.01"))
        assert _covered(beta.request(20, "--max-units", "3"))

    def test_open_candidate_keeps_reserved_units(self, harness: Harness, metered: Run, beta: Run, gamma: Run) -> None:
        """A runtime that may still be this attempt's goes on using units after its own one was released."""
        beta.request(20, "--max-units", "4")
        harness.fake.on_new = lambda _name: harness.fake.assign("?")
        beta.start()
        harness.fake.balance = "99.00"
        beta.call("down")

        assert beta.record()["state"] == "candidates"
        assert not _covered(gamma.request(20, "--max-units", "1.01"))
        assert _covered(gamma.request(20, "--max-units", "1"))

    def test_share_without_unit_limit_leaves_none(self, metered: Run, beta: Run, gamma: Run) -> None:
        """A holding that may use any amount never counts as zero units."""
        beta.request(20, "--max-units", "2")
        beta.start()

        beta.change_share(units=None)

        assert not _covered(gamma.request(20, "--max-units", "1"))
