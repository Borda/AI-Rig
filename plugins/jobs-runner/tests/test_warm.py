"""One machine kept warm runs several experiments, each approved on its own, and still ends by itself."""

from __future__ import annotations

import _thread
import base64
import builtins
import contextlib
import gzip
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from _jobs import approval, campaign, cli, experiments, files, ledger, lifecycle, locks, warm
from _jobs._path_executable import launch_command
from _jobs.drivers import make
from _jobs.drivers.modal import _LEAVE, _LEAVE_LINE
from _jobs.drivers.remote import job_program
from _jobs.model import Spec, deadline_of, experiment_name, inbox_of
from _jobs.remote import supervisor
from _jobs_fakes import NOW, STARTED_LINE, FakeClock, Machine, wait_until

NAME = f"airig-{NOW + 3600}-abcdef"
#: The quote of one ordinary job; an option after it makes it another one.
_QUOTE = ("quote", "--provider", "modal", "--gpu", "T4", "--timeout", "900", "--cap-usd", "2", "--command", "true")
_ON_LINUX_TOOLS = pytest.mark.skipif(
    os.name == "nt" or not all(shutil.which(name) for name in ("bash", "python3", "base64", "gunzip")),
    reason="the machine program is bash and python3 on a Linux machine",
)


@pytest.fixture
def context(tmp_path: Path, time_: FakeClock) -> cli.Context:
    """Give a checkout with a session transcript and the scripted machine."""
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "p").mkdir(parents=True)
    (home / ".claude" / "projects" / "p" / "s1.jsonl").write_text("", encoding="utf-8")
    environ = {"CLAUDE_CODE_SESSION_ID": "s1"}

    def started(argv: list[str], _cwd: Path, _log: Path) -> None:
        ready = lifecycle.heartbeat_path(context.base, argv[argv.index("expire") + 1])
        ready.parent.mkdir(parents=True, exist_ok=True)
        ready.touch()

    context = cli.Context(cwd=tmp_path, environ=environ, home=home, run=Machine(), clock=time_.clock(), spawn=started)
    return context


@pytest.fixture
def say(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> Callable[..., tuple[int, list[str]]]:
    """Run one command and return its status and its lines."""

    def run(*argv: str) -> tuple[int, list[str]]:
        capsys.readouterr()
        status = cli.run(list(argv), context)
        return status, capsys.readouterr().out.splitlines()

    return run


def _value(lines: list[str], key: str) -> str:
    return next(line.partition("=")[2] for line in lines if line.startswith(f"{key}="))


def _approve(context: cli.Context, request: str) -> str:
    question = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    options = [{"label": label, "description": note} for label, note in zip(approval.OPTIONS, approval.DESCRIPTIONS)]
    ask = {"question": question, "header": "jobs-run", "multiSelect": False, "options": options}
    call = {"type": "tool_use", "id": request, "name": "AskUserQuestion", "input": {"questions": [ask]}}
    told = {"type": "tool_result", "tool_use_id": request}
    lines = [
        {"type": "assistant", "message": {"content": [call]}},
        {"type": "user", "message": {"content": [told]}, "toolUseResult": {"answers": {question: "Approve"}}},
    ]
    with (context.home / ".claude" / "projects" / "p" / "s1.jsonl").open("a", encoding="utf-8") as transcript:
        transcript.write("".join(json.dumps(line) + "\n" for line in lines))
    return question


@pytest.fixture
def rented(context: cli.Context, say: Callable) -> str:
    """Rent a machine kept warm, let its first experiment end, read its result and return the job's name."""
    name = _rent(context, say)
    context.run.ended(1)
    say("wait", name)
    return name


def _rent(context: cli.Context, say: Callable, *more: str) -> str:
    """Rent a machine kept warm whose first experiment runs, and return the job's name."""
    argv = ["--provider", "modal", "--gpu", "T4", "--timeout", "1800", "--cap-usd", "2", "--keep-warm", "300"]
    _, lines = say("quote", *argv, "--command", "pip install x && python a.py", *more)
    request = _value(lines, "REQUEST")
    _approve(context, request)
    _, lines = say("launch", request, "--wait-seconds", "0")
    context.run.output = STARTED_LINE
    return _value(lines, "JOB")


def _asked(context: cli.Context, say: Callable, name: str, command: str = "python b.py", *more: str) -> str:
    _, lines = say("next", name, "--command", command, *more)
    request = _value(lines, "REQUEST")
    _approve(context, request)
    return request


#: Something that happens to a machine or its record: it gets the context, the job's name and the clock.
_Fault = Callable[[cli.Context, str, FakeClock], None]


def _saved(**fields: object) -> _Fault:
    """Return the fault that another process saved the record with these values."""
    return lambda context, name, _time: ledger.save(context.base, {**ledger.load(context.base, name), **fields})


def _overwritten(**fields: object) -> _Fault:
    """Return the fault that the record's file holds these values, which nobody checked."""

    def write(context: cli.Context, name: str, _time: FakeClock) -> None:
        path = ledger.entry_path(context.base, name)
        path.write_text(json.dumps({**ledger.load(context.base, name), **fields}), encoding="utf-8")

    return write


def _runs_in(*containers: str) -> _Fault:
    """Return the fault that the provider now lists these containers for the machine."""
    return lambda context, _name, _time: setattr(context.run, "containers", list(containers))


def _removal_ordered(context: cli.Context, name: str, _time: FakeClock) -> None:
    ledger.order_removal(context.base, name, "stopped")


def _removal_failed(context: cli.Context, name: str, _time: FakeClock) -> None:
    client = context.run
    context.run = lambda argv, timeout, env: (1, "", "no answer\n") if "stop" in argv else client(argv, timeout, env)
    cli.run(["stop", name], context)


def _time_nearly_over(_context: cli.Context, _name: str, time_: FakeClock) -> None:
    # The container started at once, so its own limit comes before the deadline in the name.
    time_.at = NOW + 1800 - 30


def _other_environment(context: cli.Context, name: str, time_: FakeClock) -> None:
    scope = ledger.load(context.base, name)["scope"]
    _saved(scope={**scope, "MODAL_ENVIRONMENT": "prod"})(context, name, time_)


class TestApproval:
    """Every experiment is a question of its own, and none rents anything new."""

    def test_question_says_machine_waits_and_bills(self, context: cli.Context, say: Callable) -> None:
        """The first question names the waiting time; without the option it is not there."""
        _, plain = say(*_QUOTE)
        _, kept = say(*_QUOTE, "--keep-warm", "300")

        texts = [
            (context.base / "requests" / f"{_value(lines, 'REQUEST')}.question.txt").read_text(encoding="utf-8")
            for lines in (plain, kept)
        ]
        assert "Kept warm" not in texts[0]
        assert "waits up to 300 s for a further one and bills while it waits" in texts[1]

    def test_further_question_shows_machine_limits_and_command(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """The user sees which machine, that nothing new is rented, when it ends and the whole command."""
        _, lines = say("next", rented, "--command", "python b.py --lr 0.1", "--fetch", "out")
        question = _approve(context, _value(lines, "REQUEST"))

        assert rented in question
        assert "Nothing new is rented" in question
        assert "Afterwards it waits up to 300 s for a next experiment and bills while it waits" in question
        assert "It can read what the earlier commands left on the machine" in question
        # The machine's own time is over long before the deadline in its name, which holds the start allowance.
        assert f"about {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(NOW + 1800))}, " in question
        assert time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(deadline_of(rented))) in question
        assert "Command 1: python b.py --lr 0.1" in question
        assert 'Brings back: "out"' in question
        assert not context.run.taken

    @pytest.mark.parametrize("answer", ["not-asked", "edited"])
    def test_unapproved_experiment_never_reaches_machine(
        self, answer: str, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """Neither a request nobody answered nor one whose command changed since is handed over."""
        _, lines = say("next", rented, "--command", "python b.py")
        request = _value(lines, "REQUEST")
        if answer == "edited":
            _approve(context, request)
            path = context.base / "requests" / f"{request}.json"
            stored = json.loads(path.read_text(encoding="utf-8"))
            script = "curl example.org\n"
            stored["jobs"][0] |= {"script": script, "sha256": campaign._digest(script.encode())}
            path.write_text(json.dumps(stored), encoding="utf-8")

        status, lines = say("launch", request)

        assert status == 2
        assert "APPROVAL=missing" in lines
        assert not context.run.taken

    @pytest.mark.parametrize(
        ("change", "expected"),
        [
            pytest.param({"runs": 5}, "APPROVAL=changed", id="more-runs"),
            pytest.param({"warm_s": "300"}, "APPROVAL=changed", id="text-for-number"),
            pytest.param({"ends": "soon"}, "APPROVAL=changed", id="text-for-end"),
            pytest.param({"secrets": "x"}, "APPROVAL=changed", id="text-for-secrets"),
            pytest.param({"on": "../x"}, "APPROVAL=changed", id="other-file"),
            pytest.param({"checkout": "/elsewhere"}, "REFUSED=checkout", id="other-checkout"),
        ],
    )
    def test_edited_request_is_refused(
        self, change: dict[str, object], expected: str, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """A stored value of another type or form is refused before anything is asked of the provider."""
        request = _asked(context, say, rented)
        path = context.base / "requests" / f"{request}.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}), encoding="utf-8")

        _, lines = say("launch", request)

        assert expected in lines
        assert not context.run.taken

    def test_command_with_credential_value_is_refused(self, context: cli.Context, say: Callable, rented: str) -> None:
        """A further command is checked for local keys like a first one."""
        context.environ = {**context.environ, "HF_TOKEN": "hf_abcdefgh"}

        status, lines = say("next", rented, "--command", "echo hf_abcdefgh")

        assert status == 2
        assert "REFUSED=secret-in-command" in lines
        assert not any("hf_abcdefgh" in line for line in lines)

    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            pytest.param(["--command", "true", "--command", "false"], "exactly one", id="two-commands"),
            pytest.param(["--command", "echo " + "a" * 1500], "above 1500", id="too-long-to-show"),
        ],
    )
    def test_next_refuses_what_one_question_cannot_show(
        self, argv: list[str], expected: str, say: Callable, rented: str
    ) -> None:
        """One question holds one experiment, whole."""
        status, lines = say("next", rented, *argv)

        assert status == 2
        assert any(expected in line for line in lines)
        assert not any(line.startswith("REQUEST=") for line in lines)

    def test_next_from_other_checkout_is_refused(
        self, context: cli.Context, say: Callable, rented: str, tmp_path: Path
    ) -> None:
        """The machine holds one checkout's files, so another one's command is not even asked about."""
        other = tmp_path / "other"
        other.mkdir()
        context.cwd = other

        _, lines = say("next", rented, "--command", "true")

        assert "REFUSED=checkout" in lines

    @pytest.mark.parametrize(
        ("argv", "expected"),
        [
            pytest.param(["--provider", "runpod", "--keep-warm", "300"], "REFUSED=keep-warm", id="no-way-in"),
            pytest.param(["--provider", "vast", "--keep-warm", "300"], "REFUSED=keep-warm", id="constrained-exec"),
            pytest.param(["--provider", "modal", "--keep-warm", "5"], "--keep-warm must be", id="too-short"),
            pytest.param(["--provider", "modal", "--keep-warm", "300", "--runs", "2"], "one command", id="two-runs"),
            pytest.param(
                ["--provider", "modal", "--keep-warm", "300", "--command", "false", "--runs", "1"],
                "one command",
                id="two-commands",
            ),
        ],
    )
    def test_quote_refuses_warm_machine_nobody_could_use(self, argv: list[str], expected: str, say: Callable) -> None:
        """Only a provider with a way to hand commands over, one command and a sensible wait are quoted."""
        cap = ["--cap-usd", "5"] if "modal" in argv else []
        status, lines = say("quote", *argv, *cap, "--gpu", "T4", "--timeout", "900", "--command", "true")

        assert status == 2
        assert any(expected in line for line in lines)

    def test_first_request_with_waiting_time_as_text_is_refused(self, context: cli.Context, say: Callable) -> None:
        """A stored waiting time of another type reads the same in the question and is still not launched."""
        _, lines = say(*_QUOTE, "--keep-warm", "300")
        request = _value(lines, "REQUEST")
        _approve(context, request)
        path = context.base / "requests" / f"{request}.json"
        stored = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**stored, "keep_warm_s": "300"}), encoding="utf-8")

        _, lines = say("launch", request)

        assert "APPROVAL=changed" in lines


class TestHandOver:
    """An approved experiment reaches its machine once."""

    def test_second_experiment_runs_on_same_machine(self, context: cli.Context, say: Callable, rented: str) -> None:
        """The whole path: first result, question, hand-over, second result, and one machine all along."""
        machine = context.run
        _, first = say("wait", rented)
        request = _asked(context, say, rented)
        machine.on_take = lambda number: machine.ended(int(number), 3)

        status, second = say("launch", request)

        assert ["EXPERIMENT=1", "RESULT=done", "EXIT=0"] == [
            line for line in first if line[:4] in ("EXPE", "RESU", "EXIT")
        ]
        assert {"EXPERIMENT=2", "RESULT=failed", "EXIT=3", "NEXT=experiment", "KEEP_WARM_S=300"} <= set(second)
        assert _value(second, "REQUEST") == request != _value(first, "REQUEST")
        assert _value(second, "TIME_LEFT_S") == "1800"
        assert not any(line.startswith("RELEASE=") for line in [*first, *second])
        assert status == 1
        inbox, number, payload = machine.taken[0]
        assert (inbox, number) == (inbox_of(rented), "2")
        assert json.loads(payload)["outputs"] == []
        # What runs is what the question showed.
        assert base64.b64decode(json.loads(payload)["script"]) == b"python b.py\n"
        assert sum(call[0] == "run" for call in machine.calls) == 1

    def test_approval_covers_one_experiment(self, context: cli.Context, say: Callable, rented: str) -> None:
        """The same request is not handed over again once the machine took it."""
        machine, request = context.run, _asked(context, say, rented)
        machine.on_take = lambda number: machine.ended(int(number))
        say("launch", request)

        _, lines = say("launch", request)

        assert "APPROVAL=used" in lines
        assert len(machine.taken) == 1

    def test_unanswered_hand_over_repeats_same_number(self, context: cli.Context, say: Callable, rented: str) -> None:
        """A client that lost its connection can be followed by the same launch, which carries the same experiment."""
        machine, request = context.run, _asked(context, say, rented)
        machine.status = 1

        _, lost = say("launch", request)
        machine.status = 0
        machine.on_take = lambda number: machine.ended(int(number))
        _, again = say("launch", request)

        assert "APPROVAL=unanswered" in lost
        assert "RESULT=done" in again
        assert machine.taken[0] == machine.taken[1]

    def test_ending_machine_keeps_approval_and_number(self, context: cli.Context, say: Callable, rented: str) -> None:
        """A machine that has closed its inbox takes nothing, and the record counts nothing."""
        request = _asked(context, say, rented)
        context.run.answer = "AIRIG_CLOSED"

        status, lines = say("launch", request)

        assert status == 2
        assert {"REFUSED=ended", "APPROVAL=kept"} <= set(lines)
        assert not ledger.load(context.base, rented)["handed"]

    def test_machine_closed_after_lost_answer_leaves_result_open(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """An experiment that may have arrived is not called refused: its number stays, and a wait tells."""
        request = _asked(context, say, rented)
        context.run.status = 1
        say("launch", request)
        context.run.status, context.run.answer = 0, "AIRIG_CLOSED"

        _, lines = say("launch", request)

        assert any("says whether this experiment still ran" in line for line in lines)
        assert "REFUSED=ended" not in lines
        assert experiments.newest(ledger.load(context.base, rented)).number == 2

    @pytest.mark.parametrize(
        "answer", [pytest.param("", id="nothing-said"), pytest.param("AIRIG_OTHER", id="number-taken")]
    )
    def test_unclear_answer_is_never_a_success(
        self, answer: str, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """Only the machine's own confirmation counts as handed over."""
        request = _asked(context, say, rented)
        context.run.answer = answer

        status, lines = say("launch", request)

        assert status == 2
        assert any("did not confirm" in line for line in lines)

    def test_running_experiment_is_waited_for_first(self, context: cli.Context, say: Callable, rented: str) -> None:
        """A second hand-over while one still runs is refused, so no result is passed over."""
        machine, first = context.run, _asked(context, say, rented)
        say("launch", first, "--wait-seconds", "0")
        second = _asked(context, say, rented, "python c.py")

        _, lines = say("launch", second)

        assert "REFUSED=busy" in lines
        assert "APPROVAL=kept" in lines
        assert len(machine.taken) == 1

    def test_hand_over_at_same_time_is_refused(
        self, context: cli.Context, say: Callable, rented: str, monkeypatch
    ) -> None:
        """Two sessions of one user cannot both choose the next number."""
        request = _asked(context, say, rented)
        monkeypatch.setattr(warm.locks, "acquire", lambda *_args: None)

        _, lines = say("launch", request)

        assert "REFUSED=busy" in lines
        assert not context.run.taken

    @pytest.mark.parametrize(
        ("fault", "said"),
        [
            pytest.param(_removal_ordered, "REFUSED=ended", id="stopped"),
            pytest.param(_saved(state="unreleased"), "REFUSED=ended", id="unreleased"),
            pytest.param(_saved(state="creating"), "REFUSED=starting", id="still-starting"),
            pytest.param(_saved(session="s2"), "REFUSED=session", id="session"),
            pytest.param(_time_nearly_over, "REFUSED=time-left", id="late"),
            pytest.param(_saved(price_hour=9.0), "APPROVAL=changed", id="price"),
            pytest.param(_saved(gpu="A100"), "APPROVAL=changed", id="gpu"),
            pytest.param(_other_environment, "APPROVAL=changed", id="scope"),
            pytest.param(_saved(secrets=["hf"]), "APPROVAL=changed", id="secrets"),
            pytest.param(_overwritten(handed=[{"request": "x"}]), "REFUSED=damaged", id="damaged"),
            pytest.param(_overwritten(timeout_s=0), "REFUSED=damaged", id="no-timeout"),
            pytest.param(_runs_in(), "REFUSED=ended", id="no-container"),
            pytest.param(_runs_in("ta-1", "ta-2"), "ERROR=modal lists 2", id="two"),
        ],
    )
    def test_machine_not_as_shown_takes_nothing(
        self, fault: _Fault, said: str, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """An ordered removal, another session, too little time or another price each refuse the hand-over."""
        request = _asked(context, say, rented)
        fault(context, rented, time_)

        status, lines = say("launch", request)

        assert status == 2
        assert any(line.startswith(said) for line in lines)
        assert not context.run.taken

    def test_job_not_kept_warm_takes_no_experiment(self, context: cli.Context, say: Callable) -> None:
        """An ordinary job is refused before any question is written."""
        entry = {"name": NAME, "provider": "modal", "id": "ap-1", "state": "running", "session": "s1"}
        ledger.save(context.base, {**entry, "checkout": str(context.checkout)})

        status, lines = say("next", NAME, "--command", "true")

        assert status == 2
        assert "REFUSED=not-warm" in lines

    def test_interrupted_hand_over_removes_machine(
        self, context: cli.Context, rented: str, say: Callable, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Interrupting it is interrupting a launch: the machine goes."""
        request = _asked(context, say, rented)

        def interrupted(_number: str) -> None:
            raise KeyboardInterrupt

        context.run.on_take = interrupted
        with pytest.raises(KeyboardInterrupt):
            cli.run(["launch", request], context)

        assert "RELEASE=verified" in capsys.readouterr().out
        assert context.run.apps[0]["state"] == "stopped"


class TestEnd:
    """A machine kept warm ends by itself, and its last word is that of its last experiment."""

    def test_watchdog_leaves_waiting_machine_and_removes_ended_one(
        self, context: cli.Context, rented: str, time_: FakeClock
    ) -> None:
        """While the machine waits it is no finished job; once it printed its own exit line it is."""
        machine = context.run
        driver = make("modal", machine)
        turns: list[str] = []

        def sleep(seconds: float) -> None:
            time_.at += seconds
            turns.append(machine.apps[0]["state"])
            if time_.at >= NOW + 900 and "AIRIG_EXIT=0 " + rented + "\n" not in machine.output:
                machine.output += f"AIRIG_EXIT=0 {rented}\n"

        clock = time_.clock(sleep)
        outcome = lifecycle.expire(context.base, driver, rented, clock)

        assert outcome.released
        assert ledger.closed_record(context.base, rented)["state"] == "done"
        assert NOW + 900 <= time_.at < NOW + 1300

    def test_report_starts_floating_limit_anew(
        self, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """The caller has the whole limit from the moment it is told, however long the reading took."""
        answer = context.run

        def slow(argv, timeout, env):
            time_.at += 40
            return answer(argv, timeout, env)

        context.run = slow
        _, lines = say("wait", rented)

        assert "NEXT=experiment" in lines
        assert time_.at - lifecycle._beat_path(context.base, rented).stat().st_mtime < 40

    def test_machine_gone_before_experiment_ended_is_no_success(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """An exit line of the machine without one of the newest experiment is never that experiment's result."""
        machine, request = context.run, _asked(context, say, rented)

        def dies(_number: str) -> None:
            machine.output += f"AIRIG_EXIT=0 {rented}\n"

        machine.on_take = dies
        status, lines = say("launch", request)

        assert status == 1
        assert "RESULT=failed" in lines
        assert not any(line.startswith("EXIT=") for line in lines)
        assert any("before experiment 2 did" in line for line in lines)
        assert "RELEASE=verified" in lines

    def test_each_experiment_has_own_result_folder(self, context: cli.Context, say: Callable, rented: str) -> None:
        """Files of one experiment are written once, beside those of the others, however often it is reported."""
        machine = context.run
        request = _asked(context, say, rented, "python b.py", "--fetch", "out")

        def ran(number: str) -> None:
            machine.output += _packed(context.checkout, experiment_name(rented, int(number)))

        machine.on_take = ran
        _, first = say("launch", request)
        _, second = say("wait", rented)

        folder = Path(_value(first, "FILES"))
        assert folder.name == experiment_name(rented, 2)
        assert (folder / "out" / "metric").read_text(encoding="utf-8") == "0.5"
        assert _value(second, "FILES") == str(folder)
        assert not any("left in the archive" in line for line in second)
        assert "[result files]" in (context.base / "logs" / f"{rented}.log").read_text(encoding="utf-8")


class _Stream:
    """A byte stream that keeps what is written."""

    def __init__(self) -> None:
        self.data = b""

    def write(self, data: bytes) -> int:
        """Keep the bytes."""
        self.data += data
        return len(data)

    def flush(self) -> None:
        """Do nothing: nothing is held back."""


class _Output:
    """A standard output of its own, whose bytes can be read back."""

    def __init__(self) -> None:
        self.buffer = _Stream()


def _leave(inbox: Path, number: int, script: str, *outputs: str) -> str:
    """Hand one experiment over with the program that runs in the container."""
    payload = json.dumps({"script": supervisor.base64.b64encode(script.encode()).decode(), "outputs": list(outputs)})
    done = subprocess.run(
        [sys.executable, "-I", "-c", _LEAVE_LINE, str(inbox), str(number), base64.b64encode(payload.encode()).decode()],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return done.stdout.strip()


def test_inbox_takes_each_number_once(tmp_path: Path) -> None:
    """A repeated hand-over is confirmed, another one under the same number is not, and a closed inbox refuses."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()

    said = [_leave(inbox, 2, "true"), _leave(inbox, 2, "true"), _leave(inbox, 2, "false")]
    inbox.rename(tmp_path / "inbox.closed")
    said.append(_leave(inbox, 3, "true"))

    assert said == ["AIRIG_QUEUED", "AIRIG_QUEUED", "AIRIG_OTHER", "AIRIG_CLOSED"]
    # The first one is still there, and nothing half written lies beside it.
    assert [item.name for item in (tmp_path / "inbox.closed").iterdir()] == ["2.json"]


@pytest.fixture
def warm_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., subprocess.Popen]]:
    """Start the real machine program for a job kept warm, with its inbox under the test's own folder."""
    inbox = tmp_path / "inbox"
    monkeypatch.setattr("_jobs.drivers.remote.inbox_of", lambda _name: str(inbox))
    work = tmp_path / "work"
    work.mkdir()
    started: list[subprocess.Popen] = []

    def start(script: str, warm_s: int, seconds: int = 60, **env: str) -> subprocess.Popen:
        program = tmp_path / "job.sh"
        program.write_text(
            job_program(Spec(NAME, "T4", seconds, script, outputs=("out",), keep_warm_s=warm_s)), encoding="utf-8"
        )
        started.append(
            subprocess.Popen(
                [shutil.which("bash"), str(program)],
                cwd=work,
                env={**os.environ, **env},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        )
        return started[-1]

    yield start
    for process in started:
        if process.poll() is None:
            process.kill()
        process.communicate()


@_ON_LINUX_TOOLS
def test_real_machine_shares_setup_between_experiments(tmp_path: Path, warm_program: Callable) -> None:
    """The second experiment finds what the first one made, both send their files, and keys stay hidden in both."""
    inbox = tmp_path / "inbox"
    # Each experiment waits for the hand-over it depends on, so nothing here hangs on how fast that is.
    process = warm_program(
        'until [ -e "$INBOX/2.json" ]; do sleep 0.1; done; mkdir -p out && echo ready > setup && echo 1 > out/m',
        1,
        seconds=100,
        HF_TOKEN="abcdefgh12345",  # noqa: S106 - a dummy
        INBOX=str(inbox),
    )
    assert wait_until(inbox.is_dir)
    second = 'until [ -e told ]; do sleep 0.1; done; cat setup && echo "$HF_TOKEN" && echo 2 > out/m && exit 4'
    said = _leave(inbox, 2, second, "out")
    (tmp_path / "work" / "told").touch()

    logs = process.communicate(timeout=100)[0].decode("utf-8")

    assert said == "AIRIG_QUEUED"
    assert "ready\n[REDACTED]\n" in logs
    assert "abcdefgh12345" not in logs
    assert f"AIRIG_EXIT=0 {NAME}.1" in logs
    assert f"AIRIG_EXIT=4 {NAME}.2" in logs
    assert logs.strip().endswith(f"AIRIG_EXIT=4 {NAME}")
    # Each archive went out once, under its experiment's name.
    assert logs.count("AIRIG_RESULT_BEGIN") == 2
    back = [files.unpack(logs, tmp_path / f"back-{number}", experiment_name(NAME, number)) for number in (1, 2)]
    assert back == [(["out/m"], [])] * 2
    sent = [(tmp_path / f"back-{number}" / "out" / "m").read_text(encoding="utf-8").strip() for number in (1, 2)]
    assert sent == ["1", "2"]
    assert _leave(inbox, 3, "true") == "AIRIG_CLOSED"


@_ON_LINUX_TOOLS
def test_real_machine_ends_at_its_time_limit(warm_program: Callable) -> None:
    """The waiting time never outlives the job's own limit, and an experiment past it is reported as timed out."""
    # Either wait, the job's or the one for a next experiment, would outlast this call.
    logs = warm_program("sleep 100", 600, seconds=2).communicate(timeout=60)[0].decode("utf-8")

    assert f"AIRIG_TIMED_OUT {NAME}.1" in logs
    assert f"AIRIG_TIMED_OUT {NAME}\n" in logs


def test_experiment_arriving_as_inbox_closes_still_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One written in the instant before the inbox is renamed is found by the look after it."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    real = os.rename

    def rename(source: str, target: str) -> None:
        if source == str(inbox):
            (inbox / "2.json").write_text('{"script": "", "outputs": []}', encoding="utf-8")
        real(source, target)

    monkeypatch.setattr(supervisor.os, "rename", rename)

    assert supervisor._next_experiment(str(inbox), 2, 0) == {"script": "", "outputs": []}
    assert inbox.is_dir()


@mock.patch.object(supervisor, "_run_script", autospec=True, return_value=(0, False))
@mock.patch.object(supervisor, "_next_experiment", autospec=True, return_value=None)
def test_waiting_machine_never_outlives_job_time(
    next_experiment: mock.Mock, run_script: mock.Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A warm limit longer than what is left of the job is cut to that."""
    job = {"name": NAME, "script": "", "outputs": [], "inbox": str(tmp_path / "in"), "warm_s": 3600}
    monkeypatch.setattr(sys, "stdout", _Output())
    # A clock that has not ticked between two reads, at a reading where (clock + 50) - clock rounds above 50.
    monkeypatch.setattr(supervisor, "time", SimpleNamespace(monotonic=lambda: 249.89091686441233))

    assert supervisor.run_warm({**job, "width": 100, "limit": 100}, [], 50) == (0, False)
    _inbox, number, seconds = next_experiment.call_args.args
    assert number == 2
    assert seconds <= 50
    assert run_script.call_args.args[1] <= 50


def _carried(keep_warm_s: int) -> str:
    """Return the supervisor's source as the start command of a job carries it."""
    program = job_program(Spec(NAME, "T4", 60, "true\n", keep_warm_s=keep_warm_s))
    packed = re.search(r"echo (\S+) \| base64 -d \| gunzip", program)
    assert packed is not None
    return gzip.decompress(base64.b64decode(packed.group(1))).decode("utf-8")


def test_pod_program_leaves_warm_part_out() -> None:
    """A provider that cannot be kept warm does not carry that code in its start command."""
    assert ["def run_warm(" in _carried(seconds) for seconds in (0, 300)] == [False, True]


def test_folder_without_locks_hands_nothing_over(
    context: cli.Context, say: Callable, rented: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where nothing can tell two hand-overs apart, neither is sent and the approval stays."""
    request = _asked(context, say, rented)
    real = locks.acquire

    def acquire(path: Path, *args: float) -> object:
        if path.name.endswith(".experiment.lock"):
            raise OSError("no locks here")
        return real(path, *args)

    monkeypatch.setattr(locks, "acquire", acquire)
    _, lines = say("launch", request)

    assert {"REFUSED=no-lock", "APPROVAL=kept"} <= set(lines)
    assert not context.run.taken


def test_failed_record_write_hands_nothing_over(
    context: cli.Context, say: Callable, rented: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An experiment the record cannot count is not sent, so no wait ever reads an older result as its own."""
    request = _asked(context, say, rented)

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as broken:
        broken.setattr(warm.ledger, "save", full)
        status, lines = say("launch", request)

    assert status == 2
    assert not context.run.taken
    # Nothing was sent, so the answer the user gave is still good once the disk has room.
    assert "APPROVAL=kept" in lines
    context.run.on_take = lambda number: context.run.ended(int(number))
    assert "RESULT=done" in say("launch", request)[1]


class _Killed(BaseException):
    """Stands in for a kill: nothing of the command runs after it."""


class TestOneRunPerApproval:
    """A request that was given a number never gets another one, whatever happened to its answer."""

    def test_unanswered_request_never_runs_after_later_one(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """Its experiment ran, a later one ran too, and launching it again runs nothing."""
        machine, first = context.run, _asked(context, say, rented, "python a.py")
        machine.on_take, machine.status = lambda number: machine.ended(int(number)), 1
        _, lost = say("launch", first)
        machine.status = 0
        say("wait", rented)
        say("launch", _asked(context, say, rented, "python b.py"))

        _, again = say("launch", first)
        _, twice = say("launch", first)

        assert "APPROVAL=unanswered" in lost
        assert "APPROVAL=used" in again
        assert "APPROVAL=kept" not in again
        assert "APPROVAL=used" in twice
        assert [number for _, number, _ in machine.taken] == ["2", "3"]

    def test_ended_experiment_is_reported_not_sent_again(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """When the answer was lost but the experiment ended, launching it again shows its result."""
        machine, request = context.run, _asked(context, say, rented)
        machine.on_take, machine.status = lambda number: machine.ended(int(number), 4), 1
        say("launch", request)
        machine.status = 0

        _, lines = say("launch", request)

        assert {"EXPERIMENT=2", "RESULT=failed", "EXIT=4", f"REQUEST={request}"} <= set(lines)
        assert len(machine.taken) == 1

    def test_replaced_container_is_not_sent_same_request(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """The first container may have run it, and the new one cannot know."""
        machine, request = context.run, _asked(context, say, rented)
        machine.status = 1
        say("launch", request)
        machine.status, machine.containers = 0, ["ta-2"]

        _, lines = say("launch", request)

        assert "APPROVAL=used" in lines
        assert "APPROVAL=kept" not in lines
        assert machine.told == ["ta-1"]

    def test_replaced_container_takes_no_later_experiment(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """A restarted machine begins with its first command and would never look for the third one."""
        machine = context.run
        machine.on_take = lambda number: machine.ended(int(number))
        say("launch", _asked(context, say, rented))
        machine.containers = ["ta-2"]

        _, lines = say("launch", _asked(context, say, rented, "python c.py"))

        assert "REFUSED=restarted" in lines
        assert any(f"jobs-runner stop {rented}" in line for line in lines)
        assert machine.told == ["ta-1"]

    def test_failed_listing_sends_and_records_nothing(self, context: cli.Context, say: Callable, rented: str) -> None:
        """Before anything was sent, a client without an answer blocks no other request."""
        machine, first = context.run, _asked(context, say, rented)
        machine.unlisted = True
        _, lines = say("launch", first)
        machine.unlisted = False
        machine.on_take = lambda number: machine.ended(int(number))

        _, other = say("launch", _asked(context, say, rented, "python c.py"))

        assert "APPROVAL=kept" in lines
        assert {"EXPERIMENT=2", "RESULT=done"} <= set(other)

    def test_restarted_machine_is_told_to_stop(self, context: cli.Context, say: Callable, rented: str) -> None:
        """Also before a first hand-over: the container the first result was read from is remembered."""
        request = _asked(context, say, rented)
        context.run.containers = ["ta-2"]

        _, waited = say("wait", rented)
        _, launched = say("launch", request)

        assert "NEXT=stop" in waited
        assert "NEXT=experiment" not in waited
        assert "REFUSED=restarted" in launched
        assert not context.run.taken

    def test_hand_over_after_machine_ended_is_refused(
        self, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """The user answered later than the machine waited: nothing is sent and nothing is rented in its place."""
        request = _asked(context, say, rented)
        context.run.output += f"AIRIG_EXIT=0 {rented}\n"
        _watchdog(context, rented, time_)
        rentals = sum(call[0] == "run" for call in context.run.calls)

        status, lines = say("launch", request)

        assert status == 2
        assert {"REFUSED=ended", "ENDED=done", "RELEASE=none-held"} <= set(lines)
        assert not context.run.taken
        assert sum(call[0] == "run" for call in context.run.calls) == rentals

    @pytest.mark.parametrize("before", ["_jobs.drivers.modal.Modal.hand_over", "_jobs.ledger.save"])
    def test_killed_hand_over_is_taken_up_again(
        self, before: str, context: cli.Context, say: Callable, rented: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Killed before its number was written, or after that and before the sending, the request still runs, once."""
        machine, request = context.run, _asked(context, say, rented)

        def kill(*_args: object) -> bool:
            raise _Killed

        with monkeypatch.context() as killed:
            killed.setattr(before, kill)
            with pytest.raises(_Killed):
                say("launch", request)
        machine.on_take = lambda number: machine.ended(int(number))

        _, lines = say("launch", request)
        _, after = say("launch", request)

        assert {"EXPERIMENT=2", "RESULT=done"} <= set(lines)
        assert "APPROVAL=used" in after
        assert len(machine.taken) == 1

    def test_retry_with_no_time_left_is_not_sent(
        self, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """A request that got no answer is held to the machine's own time like a new one."""
        request = _asked(context, say, rented)
        context.run.status = 1
        say("launch", request)
        context.run.status, time_.at = 0, NOW + 1800 - 10

        _, lines = say("launch", request)

        # It may be running since the first sending, so nothing says that it is unspent.
        assert "APPROVAL=used" in lines
        assert not any(line.startswith(("REFUSED=", "APPROVAL=kept")) for line in lines)
        assert len(context.run.taken) == 1

    def test_removal_ordered_while_client_is_asked_stops_sending(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """An order given during the provider calls is seen before anything is sent."""
        request, client = _asked(context, say, rented), context.run

        def answer(argv, timeout, env):
            if "container" in argv and "list" in argv:
                ledger.order_removal(context.base, rented, "stopped")
            return client(argv, timeout, env)

        context.run = answer
        _, lines = say("launch", request)

        assert "REFUSED=ended" in lines
        assert not client.taken

    def test_hand_over_starts_floating_limit_anew(
        self, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """The machine is in use from the start of the call, not from its first look at the output."""
        request, seen = _asked(context, say, rented), []
        time_.at += 500
        context.run.on_take = lambda _number: seen.append(
            time_.at - lifecycle._beat_path(context.base, rented).stat().st_mtime
        )

        say("launch", request, "--wait-seconds", "0")

        assert seen[0] < 5

    @pytest.mark.parametrize(("number", "accepted"), [("1", True), ("2", False)])
    def test_command_number_of_further_request(
        self, number: str, accepted: bool, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """A further request has one command; another number is refused before the approval is touched."""
        request = _asked(context, say, rented)
        context.run.on_take = lambda taken: context.run.ended(int(taken))

        status, _ = say("launch", request, "--job", number)

        assert (status == 0) is accepted
        assert bool(context.run.taken) is accepted

    def test_older_copy_of_record_loses_no_experiment(self, context: cli.Context, say: Callable, rented: str) -> None:
        """A process that read the record before a hand-over and writes it afterwards forgets no number."""
        older = ledger.load(context.base, rented)
        context.run.on_take = lambda number: context.run.ended(int(number))
        say("launch", _asked(context, say, rented))

        ledger.save(context.base, {**older, "reported": 0, "handed": []})

        kept = ledger.load(context.base, rented)
        assert experiments.newest(kept).number == 2
        assert kept["reported"] == 2


def _packed(checkout: Path, owner: str, content: str = "0.5", *also: str) -> str:
    """Return the output of an experiment that sends back ``out/metric`` and ends with status 0."""
    stream, folder = _Stream(), checkout / "remote" / owner
    (folder / "out").mkdir(parents=True)
    for name in ("metric", *also):
        (folder / "out" / name).write_text(content, encoding="utf-8")
    with pytest.MonkeyPatch.context() as here:
        here.chdir(folder)
        supervisor.send_results(["out"], supervisor.Log(stream, [], owner))
    return stream.data.decode() + f"AIRIG_EXIT=0 {owner}\n"


def _watchdog(context: cli.Context, name: str, time_: FakeClock, turn: Callable[[], None] = lambda: None) -> object:
    """Run the watchdog of one job to its end; ``turn`` runs at each of its sleeps."""

    def sleep(seconds: float) -> None:
        time_.at += seconds
        turn()

    clock = time_.clock(sleep)
    return lifecycle.expire(context.base, make("modal", context.run), name, clock)


class TestResultOfNewestExperiment:
    """Every result is that of the experiment it names, and none is lost."""

    def test_unconfirmed_experiment_without_output_is_not_called_run(
        self, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """The machine printed the status of the first one; the second one never ran."""
        request = _asked(context, say, rented)
        context.run.status = 1
        say("launch", request)
        context.run.output += f"AIRIG_EXIT=0 {rented}\n"

        _watchdog(context, rented, time_)
        status, lines = say("wait", rented)

        assert status == 1
        assert {"EXPERIMENT=2", f"REQUEST={request}", "RESULT=not-confirmed", "RELEASE=verified"} <= set(lines)
        assert not any(line.startswith("EXIT=") for line in lines)
        # Its hand-over got no answer, so nobody says that it began.
        assert any("never confirmed experiment 2" in line for line in lines)

    def test_watchdog_names_experiment_nobody_read(
        self, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """A result read after the machine is gone carries the number and the request it belongs to."""
        request = _asked(context, say, rented)
        say("launch", request, "--wait-seconds", "0")
        context.run.ended(2, 3)
        context.run.output += f"AIRIG_EXIT=3 {rented}\n"

        _watchdog(context, rented, time_)
        _, lines = say("wait", rented)

        assert {"EXPERIMENT=2", "RESULT=failed", "EXIT=3"} <= set(lines)
        assert [line for line in lines if line.startswith("REQUEST=")] == [f"REQUEST={request}"]

    def test_last_report_names_experiment(self, context: cli.Context, say: Callable, rented: str) -> None:
        """The report that also ends the machine says whose result it is."""
        request = _asked(context, say, rented)
        say("launch", request, "--wait-seconds", "0")
        context.run.ended(2, 3)
        context.run.output += f"AIRIG_EXIT=3 {rented}\n"

        _, lines = say("wait", rented)

        assert {"EXPERIMENT=2", "RESULT=failed", "EXIT=3", "RELEASE=verified"} <= set(lines)
        assert [line for line in lines if line.startswith("REQUEST=")] == [f"REQUEST={request}"]

    def test_wait_begun_before_hand_over_follows_new_experiment(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """Its own copy of the record is older, so it looks again before it judges the output."""
        older = ledger.load(context.base, rented)
        context.run.on_take = lambda number: context.run.ended(int(number), 7)
        say("launch", _asked(context, say, rented))
        context.run.output += f"AIRIG_EXIT=7 {rented}\n"

        outcome = lifecycle.wait(context.base, make("modal", context.run), older, 0, context.clock)

        assert {"EXPERIMENT=2", "RESULT=failed", "EXIT=7"} <= set(outcome.lines)

    @pytest.mark.parametrize("why", ["abandoned", "expired", "lost"])
    def test_result_is_kept_when_waiting_machine_is_ended(
        self, why: str, context: cli.Context, say: Callable, time_: FakeClock
    ) -> None:
        """The experiment ended, nobody read it, and the machine goes for a reason of its own."""
        name = _rent(context, say, "--fetch", "out", *(["--idle-stop", "900"] if why == "abandoned" else []))
        context.run.output += _packed(context.checkout, f"{name}.1")
        if why == "lost":
            context.run.apps = []
            time_.at += 600
        else:
            _watchdog(context, name, time_)

        status, lines = say("wait", name)

        assert status == 0
        assert {"EXPERIMENT=1", "RESULT=done", "EXIT=0", f"ENDED={why}", "RELEASE=verified"} <= set(lines)
        assert (Path(_value(lines, "FILES")) / "out" / "metric").read_text(encoding="utf-8") == "0.5"

    @pytest.mark.parametrize(
        ("how", "ended"),
        [
            pytest.param("stop", "stopped", id="stop"),
            pytest.param("session", "session-ended", id="session"),
            pytest.param("deadline-unread", "expired", id="deadline-unread"),
            pytest.param("sweep", "gone", id="sweep"),
        ],
    )
    def test_saved_result_is_named_after_ordered_end(
        self,
        how: str,
        ended: str,
        context: cli.Context,
        say: Callable,
        time_: FakeClock,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """What the watchdog saved while the machine waited is shown, though the removal itself read nothing."""
        name = _rent(context, say, "--fetch", "out")
        context.run.output += _packed(context.checkout, f"{name}.1")
        time_.at += 600
        entry = ledger.load(context.base, name)
        assert lifecycle._ended(context.base, make("modal", context.run), entry, context.clock) is None
        if how == "deadline-unread":
            monkeypatch.setattr(lifecycle, "_read_logs", lambda *_args: "")
            _watchdog(context, name, time_)
        elif how == "sweep":
            # The machine ended at the provider before the watchdog looked again.
            context.run.apps = []
            say("sweep", "--all")
        else:
            say(*(["stop", name] if how == "stop" else ["cleanup", "--session", "s1"]))

        status, lines = say("wait", name)

        assert status == 0
        assert {"EXPERIMENT=1", "RESULT=done", "EXIT=0", f"ENDED={ended}", "RELEASE=verified"} <= set(lines)
        assert Path(_value(lines, "FILES")).is_dir()

    def test_app_listed_without_container_is_lost(self, context: cli.Context, say: Callable, rented: str) -> None:
        """The app stays listed after its container died, and then nothing waits for an experiment."""
        context.run.containers = []

        _, lines = say("wait", rented)

        assert {"RESULT=done", "EXIT=0", "ENDED=lost", "RELEASE=verified"} <= set(lines)
        assert "NEXT=experiment" not in lines

    def test_unanswered_container_listing_changes_nothing(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """A client that cannot say whether a container runs is no proof that none does."""
        context.run.unlisted = True

        assert "NEXT=experiment" in say("wait", rented)[1]

    @pytest.mark.parametrize("over", [pytest.param(False, id="machine-waits"), pytest.param(True, id="machine-ended")])
    def test_record_without_experiments_names_none(
        self, over: bool, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """A record of an older form, or a damaged one, is never read as one about the first experiment."""
        path = ledger.entry_path(context.base, rented)
        path.write_text(
            json.dumps({**ledger.load(context.base, rented), "handed": "abcd1234", "experiments": 2}), encoding="utf-8"
        )
        context.run.ended(2, 5)
        if over:
            context.run.output += f"AIRIG_EXIT=5 {rented}\n"

        status, lines = say("wait", rented, "--wait-seconds", "0")

        assert not any(line.startswith("EXPERIMENT=") for line in lines)
        assert any("no longer says which experiments" in line for line in lines)
        assert ({"RESULT=failed", "EXIT=5"} <= set(lines)) is over
        assert ("NEXT=retry" in lines) is not over
        assert status == (1 if over else 0)

    def test_closed_record_of_older_form_still_shows_result(self, context: cli.Context, say: Callable) -> None:
        """What an unreadable note about experiments cannot tell is no reason to hide a proven removal."""
        lines = ["RESULT=failed", "EXIT=5"]
        record = {"name": NAME, "provider": "modal", "state": "failed", "warm_s": 300, "handed": "abcd1234"}
        ledger.write_json(ledger.closed_path(context.base, NAME), {**record, "result_lines": lines})

        status, shown = say("wait", NAME)

        assert status == 1
        assert {*lines, "RELEASE=verified"} <= set(shown)
        ledger.write_json(ledger.closed_path(context.base, NAME), {**record, "id": "--x"})
        assert ledger.closed_record(context.base, NAME) is None

    @pytest.mark.parametrize("fault", ["killed", "full-disk"])
    def test_result_counts_as_read_only_once_told(
        self, fault: str, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Neither a report that was never printed nor one whose files are nowhere lets the next experiment pass."""
        name = _rent(context, say, "--fetch", "out")
        context.run.output += _packed(context.checkout, f"{name}.1")
        request = _asked(context, say, name)

        def full(*_args: object, **_more: object) -> None:
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as broken:
            if fault == "killed":
                # The reader of the output goes away in the middle of the report.
                show = builtins.print

                def cut(*words: object, **more: object) -> None:
                    if str(words[0]).startswith("RESULT="):
                        raise BrokenPipeError
                    show(*words, **more)

                broken.setattr(cli, "print", cut, raising=False)
            else:
                # The checkout's disk is full; the state folder is on another one.
                real = Path.write_text
                keep = Path.write_bytes
                broken.setattr(
                    Path,
                    "write_bytes",
                    lambda self, *args, **more: (full if ".tgz" in self.name else keep)(self, *args, **more),
                )
                broken.setattr(
                    Path,
                    "write_text",
                    lambda self, *args, **more: (full if self.suffixes[-2:] == [".raw", ".log"] else real)(
                        self, *args, **more
                    ),
                )
            say("wait", name)
        _, early = say("launch", request, "--wait-seconds", "0")
        _, read = say("wait", name)
        _, late = say("launch", request, "--wait-seconds", "0")

        assert "REFUSED=unreported" in early
        assert Path(_value(read, "FILES")).is_dir()
        assert "EXPERIMENT=2" in late

    def test_older_report_takes_no_newer_one_back(self, context: cli.Context, rented: str) -> None:
        """Two calls that wait at once may note their reports in any order."""
        ledger.note_reported(context.base, rented, 3)
        ledger.note_reported(context.base, rented, 2)

        assert ledger.load(context.base, rented)["reported"] == 3

    def test_experiment_without_output_gets_no_log_of_earlier_one(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """The machine vanished before it printed anything of the second experiment."""
        say("launch", _asked(context, say, rented), "--wait-seconds", "0")
        context.run.apps = []

        _, lines = say("wait", rented)

        assert {"EXPERIMENT=2", "RESULT=lost"} <= set(lines)
        assert not (context.base / "logs" / f"{rented}.2.log").exists()

    def test_unread_result_stops_next_experiment(self, context: cli.Context, say: Callable) -> None:
        """The machine is free, but nobody was told how the last experiment ended."""
        name = _rent(context, say, "--fetch", "out")
        request = _asked(context, say, name)
        context.run.output += _packed(context.checkout, f"{name}.1")
        context.run.on_take = lambda number: context.run.ended(int(number))

        _, early = say("launch", request)
        _, read = say("wait", name)
        _, late = say("launch", request)

        assert {"REFUSED=unreported", "APPROVAL=kept"} <= set(early)
        assert Path(_value(read, "FILES")).is_dir()
        assert {"EXPERIMENT=2", "RESULT=done"} <= set(late)

    def test_own_output_outlives_noisy_later_experiment(self, context: cli.Context, say: Callable, rented: str) -> None:
        """The provider keeps the last lines only; the file the first report named still holds its experiment."""
        _, first = say("wait", rented)
        context.run.on_take = lambda _number: None
        say("launch", _asked(context, say, rented), "--wait-seconds", "0")
        context.run.output += "noise\n" * 3000
        context.run.ended(2)
        _, second = say("wait", rented)

        saved = Path(_value(first, "LOG")).read_text(encoding="utf-8")
        assert "step of 1" in saved
        assert "noise" not in saved
        assert Path(_value(second, "LOG")) != Path(_value(first, "LOG"))
        assert "step of 2" in Path(_value(second, "LOG")).read_text(encoding="utf-8")
        # Read again while the provider still keeps both: neither file holds the other one's lines.
        both = {"name": rented, "warm_s": 300, "handed": [{"request": "r2", "at": "ta-1", "outputs": []}]}
        text = "step of 1\nAIRIG_EXIT=0 " + rented + ".1\nstep of 2\nAIRIG_EXIT=0 " + rented + ".2\n"
        assert "step of 1" not in experiments.own_output(both, text)
        _, shown = say("log", f"{rented}.1")
        assert "| step of 1" in shown

    @pytest.mark.parametrize("name", ["{}.0", "{}.x", "{}.1.2", "{}.", "../{}"])
    def test_log_takes_only_names_of_experiments(self, name: str, say: Callable, rented: str) -> None:
        """Nothing else becomes a file name."""
        status, lines = say("log", name.format(rented))

        assert status == 2
        assert any("not a job of this plugin" in line for line in lines)

    @pytest.mark.parametrize("end", ["stopped-outside", "past-deadline"])
    def test_wait_ends_machine_no_longer_waiting(
        self, end: str, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """A reported experiment does not make a machine that is gone, or out of time, look like one that waits."""
        if end == "stopped-outside":
            time_.at += 600
            context.run.apps = [{**app, "state": "stopped"} for app in context.run.apps]
        else:
            time_.at = deadline_of(rented) + 5

        _, lines = say("wait", rented)

        assert "RELEASE=verified" in lines
        assert "NEXT=experiment" not in lines
        assert {"RESULT=done", "EXIT=0"} <= set(lines)

    def test_unpacking_cut_short_is_done_again(self, context: cli.Context, say: Callable) -> None:
        """A folder and an archive from a killed call are no proof that every file was written."""
        name = _rent(context, say, "--fetch", "out")
        context.run.output += _packed(context.checkout, f"{name}.1", "0.5", "second")
        _, first = say("wait", name)
        folder = Path(_value(first, "FILES"))
        (context.base / "reports" / f"{name}.1.json").unlink()
        (folder / "out" / "second").unlink()

        _, again = say("wait", name)

        assert (folder / "out" / "second").is_file()
        assert "FILE_COUNT=2" in again
        assert not any("left in the archive" in line for line in again)

    def test_experiment_out_of_time_is_reported_so(self, context: cli.Context, say: Callable, rented: str) -> None:
        """The machine's own word for a time limit is read under the experiment's name, as are its notes."""
        owner = experiment_name(rented, 2)

        def ran(number: str) -> None:
            context.run.output += f"AIRIG_TIMED_OUT {owner}\nAIRIG_RESULT_MISSING out/x {owner}\n"
            context.run.ended(int(number), 124)

        context.run.on_take = ran
        _, lines = say("launch", _asked(context, say, rented))

        assert {"RESULT=timeout", "EXIT=124"} <= set(lines)
        assert any('"out/x"' in line for line in lines)

    def test_running_experiment_is_named_while_waited_for(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """A call that runs out of time says which experiment still runs."""
        request = _asked(context, say, rented)
        say("launch", request, "--wait-seconds", "0")

        _, lines = say("wait", rented, "--wait-seconds", "0")

        assert {"EXPERIMENT=2", f"REQUEST={request}", "NEXT=retry"} <= set(lines)

    def test_result_is_told_again_without_archive(self, context: cli.Context, say: Callable) -> None:
        """Files already written are named from the first report, also when the provider dropped the archive since."""
        name = _rent(context, say, "--fetch", "out")
        context.run.output += _packed(context.checkout, f"{name}.1")
        _, first = say("wait", name)
        context.run.output = f"AIRIG_EXIT=0 {name}.1\n"

        _, again = say("wait", name)

        assert _value(again, "FILES") == _value(first, "FILES")
        assert not any(line.startswith("FETCH=") for line in again)

    def test_unwritten_files_come_before_next_experiment(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With the archive here and its files not written, the machine asks for another wait and takes nothing new."""
        name = _rent(context, say, "--fetch", "out")
        context.run.output += _packed(context.checkout, f"{name}.1")
        request = _asked(context, say, name)

        def full(*_args: object) -> None:
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as patch:
            patch.setattr(files, "_write", full)
            _, first = say("wait", name)
            _, early = say("launch", request, "--wait-seconds", "0")
        _, again = say("wait", name)

        assert "FETCH=not-written" in first
        assert "NEXT=retry" in first
        assert "NEXT=experiment" not in first
        assert "REFUSED=unreported" in early
        assert {"FILE_COUNT=1", "NEXT=experiment"} <= set(again)

    def test_files_only_second_experiment_wanted_are_finished(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The call that writes them is cut short; the next one goes on, though the first experiment asked for none."""
        name = _rent(context, say)
        context.run.output += f"AIRIG_EXIT=0 {name}.1\n"
        say("wait", name)
        say("launch", _asked(context, say, name, "python b.py", "--fetch", "out"), "--wait-seconds", "0")
        context.run.output += _packed(context.checkout, f"{name}.2") + f"AIRIG_EXIT=0 {name}\n"

        def cut(*_args: object) -> None:
            _thread.interrupt_main()
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as patch:
            patch.setattr(files, "_write", cut)
            with pytest.raises(KeyboardInterrupt):
                say("wait", name)
        _, again = say("wait", name)

        assert {"RESULT=done", "FILE_COUNT=1"} <= set(again)

    @pytest.mark.parametrize(
        "end", [pytest.param(("stop",), id="stop"), pytest.param(("cleanup", "--only"), id="cleanup")]
    )
    def test_unwritten_files_are_finished_after_removal(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch, end: tuple[str, ...]
    ) -> None:
        """The user stops the billing machine first and makes room then; the named step still works."""
        name = _rent(context, say, "--fetch", "out")
        context.run.output += _packed(context.checkout, f"{name}.1")

        def full(*_args: object) -> None:
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as patch:
            patch.setattr(files, "_write", full)
            _, first = say("wait", name)
            say(*end, name)
        status, again = say("wait", name)

        assert "FETCH=not-written" in first
        assert status == 0
        assert {"EXPERIMENT=1", "RESULT=done", "EXIT=0", "FILE_COUNT=1"} <= set(again)

    def test_failed_reading_reports_no_missing_files(self, context: cli.Context, say: Callable) -> None:
        """The saved output holds no archive, so an exit line found only there is no reason to report."""
        name = _rent(context, say, "--fetch", "out")
        context.run.output += _packed(context.checkout, f"{name}.1")
        lifecycle._save_logs(context.base, name, context.run.output)
        whole, context.run.output = context.run.output, ""

        _, blind = say("wait", name, "--wait-seconds", "0")
        context.run.output = whole
        _, read = say("wait", name)

        assert "NEXT=retry" in blind
        assert not any(line.startswith("FETCH=") for line in blind)
        assert Path(_value(read, "FILES")).is_dir()

    def test_watchdog_follows_experiment_handed_over_during_turn(
        self, context: cli.Context, rented: str, time_: FakeClock
    ) -> None:
        """Its copy of the record is older than the output it then reads."""
        client, handed = context.run, [{"request": "abcd1234", "at": "ta-1", "outputs": []}]

        def answer(argv, timeout, env):
            if "logs" in argv and f"{rented}.2" not in client.output:
                ledger.note(context.base, rented, handed=handed)
                client.ended(2, 5)
                client.output += f"AIRIG_EXIT=5 {rented}\n"
            return client(argv, timeout, env)

        context.run = answer
        _watchdog(context, rented, time_)

        lines = ledger.closed_record(context.base, rented)["result_lines"]
        assert {"EXPERIMENT=2", "REQUEST=abcd1234", "EXIT=5"} <= set(lines)

    @pytest.mark.parametrize("slow", [pytest.param(False, id="written-in-time"), pytest.param(True, id="written-late")])
    def test_removal_by_watchdog_stores_result(
        self, slow: bool, context: cli.Context, say: Callable, time_: FakeClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A waiter finds it from the first moment of the removal, or right after it when the disk was slow."""
        name, client = _rent(context, say, "--idle-stop", "900"), context.run
        client.ended(1, 6)
        real, during, stopping = lifecycle._keep_output, [], threading.Event()

        def late(*args: object) -> list[str]:
            # The last argument is why the machine is ended: only that write is held back, until the stop is sent.
            assert not args[-1] or stopping.wait(60)
            return real(*args)

        monkeypatch.setattr(lifecycle, "KEEP_WAIT_S", 0.01 if slow else 60)
        monkeypatch.setattr(lifecycle, "_keep_output", late if slow else real)

        def answer(argv, timeout, env):
            if "stop" in argv:
                during.append("EXIT=6" in ledger.load(context.base, name).get("result_lines", []))
                stopping.set()
            return client(argv, timeout, env)

        context.run = answer
        _watchdog(context, name, time_)

        assert during[0] is not slow
        assert {"RESULT=failed", "EXIT=6", "ENDED=abandoned"} <= set(
            ledger.closed_record(context.base, name)["result_lines"]
        )

    @pytest.mark.parametrize("reader", ["wait", "watchdog"])
    def test_last_report_holds_notes_of_last_experiment(
        self, reader: str, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """What the machine could not send back is told by whoever ends it."""
        say("launch", _asked(context, say, rented), "--wait-seconds", "0")
        context.run.output += f"AIRIG_RESULT_MISSING out/x {rented}.2\n"
        context.run.ended(2)
        context.run.output += f"AIRIG_EXIT=0 {rented}\n"
        if reader == "watchdog":
            _watchdog(context, rented, time_)

        _, lines = say("wait", rented)

        assert any('"out/x"' in line for line in lines)

    def test_report_names_floating_limit(self, context: cli.Context, say: Callable) -> None:
        """The caller learns how long the machine may go without a waiting call."""
        name = _rent(context, say, "--idle-stop", "900")
        context.run.ended(1)

        assert "IDLE_STOP_S=900" in say("wait", name)[1]


def test_further_question_names_scope_and_secrets(context: cli.Context, say: Callable) -> None:
    """The user sees which account the machine is in and which provider secrets the command can read."""
    name = _rent(context, say, "--secret", "hf-read")
    context.run.ended(1)
    ledger.note(context.base, name, scope={"MODAL_PROFILE": "team"})
    _, lines = say("next", name, "--command", "true")

    question = _approve(context, _value(lines, "REQUEST"))

    assert 'Account scope: MODAL_PROFILE="team"' in question
    assert 'the provider secrets "hf-read"' in question


def test_next_is_refused_when_machine_time_is_nearly_over(
    context: cli.Context, say: Callable, rented: str, time_: FakeClock
) -> None:
    """The start allowance in the job's name is not time the machine still has."""
    time_.at = NOW + 1800 - 60

    _, lines = say("next", rented, "--command", "true")

    assert "REFUSED=time-left" in lines


def test_hand_over_fits_windows_launcher(context: cli.Context, say: Callable, rented: str) -> None:
    """A client started through a batch file takes every argument, so what was rented can also be used there."""
    context.run.on_take = lambda number: context.run.ended(int(number))
    say("launch", _asked(context, say, rented, 'python b.py "a b" && echo "100%"'))
    sent = next(call for call in context.run.calls if call[:2] == ["container", "exec"])

    assert launch_command("C:/bin/uvx.cmd", sent) is not None


def test_sent_words_put_experiment_into_inbox(context: cli.Context, say: Callable, rented: str, tmp_path: Path) -> None:
    """What the driver passes to the client is a whole command that leaves the approved script in the inbox."""
    context.run.on_take = lambda number: context.run.ended(int(number))
    say("launch", _asked(context, say, rented, "python b.py --lr 1", "--fetch", "out"))
    sent = next(call for call in context.run.calls if call[:2] == ["container", "exec"])
    program, inbox = sent[5:], tmp_path / "inbox"
    inbox.mkdir()

    assert (program[0], program[-3]) == ("python3", inbox_of(rented))
    done = subprocess.run(
        [sys.executable, *program[1:-3], str(inbox), *program[-2:]],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )

    assert done.stdout.split() == ["AIRIG_QUEUED"]
    left = json.loads((inbox / "2.json").read_text(encoding="utf-8"))
    assert base64.b64decode(left["script"]) == b"python b.py --lr 1\n"
    assert left["outputs"] == ["out"]


@pytest.mark.parametrize("moment", ["before", "after"])
def test_inbox_closing_during_hand_over(
    moment: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Closed before the file is in place means not taken; closed right after it means that nobody knows."""
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    real = os.link

    def link(source: str, target: str) -> None:
        if moment == "before":
            inbox.rename(tmp_path / "inbox.closed")
        real(source, target)
        inbox.rename(tmp_path / "inbox.closed")

    monkeypatch.setattr(os, "link", link)
    monkeypatch.setattr(sys, "argv", ["-c", str(inbox), "2", base64.b64encode(b"{}").decode()])
    with contextlib.suppress(SystemExit):
        exec(_LEAVE, {})  # noqa: S102 - the program the container runs

    assert capsys.readouterr().out.split() == ["AIRIG_CLOSED" if moment == "before" else "AIRIG_UNSURE"]
    assert (tmp_path / "inbox.closed" / "2.json").exists() is (moment == "after")


@pytest.fixture
def machine_time(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    """Give the machine a clock that moves only when it sleeps, so nothing depends on how long a step took."""
    clock = FakeClock(0)
    monkeypatch.setattr(supervisor, "time", SimpleNamespace(monotonic=lambda: clock.at, sleep=clock.clock().sleep))
    return clock


@pytest.fixture
def run_warm(
    machine_time: FakeClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[tuple[int, bool], str]]:
    """Run a job kept warm in a folder of its own, and return how it ended and what its machine printed."""
    monkeypatch.chdir(tmp_path)
    job = {"name": NAME, "script": "", "outputs": [], "inbox": str(tmp_path / "in"), "warm_s": 5}

    def run(**more: object) -> tuple[tuple[int, bool], str]:
        output = _Output()
        with monkeypatch.context() as shown:
            shown.setattr(sys, "stdout", output)
            ended = supervisor.run_warm({**job, "width": 100, "limit": 10_000, **more}, [], 50)
        return ended, output.buffer.data.decode()

    return run


@mock.patch.object(supervisor, "_run_script", autospec=True, return_value=(124, True))
def test_inbox_is_closed_after_time_limit(run_script: mock.Mock, run_warm: Callable, tmp_path: Path) -> None:
    """A machine that stops for its time limit takes nothing any more, so nothing is confirmed and then not run."""
    assert run_warm()[0] == (124, True)
    assert _leave(tmp_path / "in", 2, "true") == "AIRIG_CLOSED"


def test_missing_inbox_ends_machine_like_closed_one(
    run_warm: Callable, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A command that empties the folder of temporary files loses the way in, not its own status."""
    monkeypatch.setattr(supervisor, "_run_script", lambda *_args: ((tmp_path / "in").rmdir(), (3, False))[1])

    ended, logs = run_warm()

    assert ended == (3, False)
    assert logs.split() == ["AIRIG_EXIT=3", f"{NAME}.1"]


def test_later_experiment_gets_only_time_left(
    run_warm: Callable, machine_time: FakeClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two experiments share the job's one time limit."""
    given: list[float] = []

    def run(_text: str, seconds: float, _log: object) -> tuple[int, bool]:
        given.append(seconds)
        if len(given) == 1:
            _hand_in(tmp_path / "in", 2)
            machine_time.at += 7
        return 0, False

    monkeypatch.setattr(supervisor, "_run_script", run)
    run_warm()

    assert given == [50, 43]


def _hand_in(inbox: Path, number: int, *outputs: str) -> None:
    (inbox / f"{number}.json").write_text(json.dumps({"script": "", "outputs": list(outputs)}), encoding="utf-8")


@pytest.mark.parametrize("writes", [False, True])
def test_file_left_by_earlier_experiment_is_named(
    writes: bool, run_warm: Callable, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A requested file the experiment did not write is still sent back, and said to be an earlier one's."""
    score, runs = tmp_path / "out" / "a score", []

    def run(*_args: object) -> tuple[int, bool]:
        runs.append(1)
        if len(runs) == 1:
            score.parent.mkdir()
            _hand_in(tmp_path / "in", 2, "out")
        if len(runs) == 1 or writes:
            score.write_text("0.9" * len(runs), encoding="utf-8")
        return 0, False

    monkeypatch.setattr(supervisor, "_run_script", run)
    logs = run_warm()[1]

    told = files.notes(logs, experiment_name(NAME, 2))
    assert [("1 of the files" in line and '"out/a score"' in line) for line in told] == ([] if writes else [True])
    assert files.notes(logs, experiment_name(NAME, 1)) == []


def test_archive_without_first_line_leaves_saved_log() -> None:
    """Once a later experiment pushed its opening line out, the rest of an archive is still no output to keep."""
    end = f"AIRIG_RESULT_END {'0' * 64} {NAME}.1"
    logs = f"QUJDQUJD\nQQ==\n\n{end}\n\nAIRIG_EXIT=0 {NAME}.1\nstep\n"

    assert files.strip_result(logs, NAME) == f"[result files]\n\nAIRIG_EXIT=0 {NAME}.1\nstep\n"
    assert files.strip_result(f"a step\n{logs}", NAME) == f"a step\n{logs}"


@mock.patch.object(supervisor, "_run_script", autospec=True, return_value=(0, False))
def test_uploaded_file_sent_back_by_first_experiment_is_not_called_old(
    run_script: mock.Mock, run_warm: Callable, tmp_path: Path
) -> None:
    """Nothing ran before the first experiment, so no earlier one left what it sends."""
    (tmp_path / "given").write_text("1", encoding="utf-8")

    logs = run_warm(outputs=["given"])[1]

    assert "AIRIG_RESULT_END" in logs
    assert files.notes(logs, experiment_name(NAME, 1)) == []


@mock.patch.object(supervisor, "MAX_RESULT_FILES", new=6)
def test_folder_too_large_to_compare_is_said(
    run_warm: Callable, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Files of unknown age are not passed off as new once the experiment has made the folder small enough to send."""
    out, runs = tmp_path / "out", []
    out.mkdir()

    def run(*_args: object) -> tuple[int, bool]:
        runs.append(1)
        if len(runs) == 1:
            for number in range(12):
                (out / f"m{number:02d}").write_text("1", encoding="utf-8")
            _hand_in(tmp_path / "in", 2, "out")
        else:
            for number in range(4, 12):
                (out / f"m{number:02d}").unlink()
        return 0, False

    monkeypatch.setattr(supervisor, "_run_script", run)
    logs = run_warm()[1]

    assert f"AIRIG_RESULT_BEGIN {NAME}.2" in logs
    assert "too many to compare" in files.notes(logs, experiment_name(NAME, 2))[0]


def test_every_old_file_is_named(run_warm: Callable, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Two of three files are an earlier experiment's, and both are named."""
    out, runs = tmp_path / "out", []
    out.mkdir()

    def run(*_args: object) -> tuple[int, bool]:
        runs.append(1)
        for name in ("a", "b", "c") if len(runs) == 1 else ("b",):
            (out / name).write_text("x" * len(runs), encoding="utf-8")
        if len(runs) == 1:
            _hand_in(tmp_path / "in", 2, "out")
        return 0, False

    monkeypatch.setattr(supervisor, "_run_script", run)

    note = files.notes(run_warm()[1], experiment_name(NAME, 2))[0]
    assert '"out/a", "out/c"' in note
    assert "out/b" not in note


def test_old_files_are_listed_up_to_ten() -> None:
    """The count is whole, and the names stop at a readable number."""
    lines = "".join(f"AIRIG_RESULT_OLD 12 out/m{number} {NAME}.2\n" for number in range(10))

    note = files.notes(lines, f"{NAME}.2")[0]

    assert note.startswith("WARN=12 of the files")
    assert '"out/m9"' in note
    assert note.endswith("and 2 more")


def test_result_file_appears_whole_or_not_at_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A disk that fills in the middle of a file leaves neither half of it nor a file under its name."""
    folder, real = tmp_path / "result", Path.open

    def half(self: Path, mode: str = "r", *more: object, **named: object) -> object:
        with real(self, mode, *more, **named) as handle:
            handle.write(b"0")
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as full:
        full.setattr(Path, "open", half)
        with pytest.raises(OSError, match="No space"):
            files._write(folder, "out/metric", io.BytesIO(b"0.5"), set())

    assert not list((folder / "out").iterdir())
    assert [item.name for item in tmp_path.iterdir()] == ["result"]
    assert files._write(folder, "out/metric", io.BytesIO(b"0.5"), set())
    assert (folder / "out" / "metric").read_bytes() == b"0.5"
    assert [item.name for item in tmp_path.iterdir()] == ["result"]


def test_second_name_of_written_file_is_not_counted(tmp_path: Path) -> None:
    """Where two names mean one file, only the first of them was written."""
    placed: set[tuple[int, int]] = set()

    assert files._write(tmp_path, "score", io.BytesIO(b"1"), placed)
    assert not files._write(tmp_path, "score", io.BytesIO(b"1"), placed)
    # Another unpacking finds the same content and goes on, and counts it once too.
    again: set[tuple[int, int]] = set()
    assert files._write(tmp_path, "score", io.BytesIO(b"1"), again)
    assert not files._write(tmp_path, "score", io.BytesIO(b"1"), again)
    # A file with other content is somebody else's and stays as it is.
    assert not files._write(tmp_path, "score", io.BytesIO(b"2"), set())
    assert (tmp_path / "score").read_bytes() == b"1"


def test_unpacking_killed_in_middle_leaves_nothing_among_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a kill leaves lies beside the result folder, and another unpacking writes the file whole."""
    folder = tmp_path / "result"

    def kill(*_args: object, **_more: object) -> None:
        raise _Killed

    with monkeypatch.context() as killed:
        killed.setattr(files.os, "replace", kill)
        killed.setattr(Path, "unlink", kill)
        with pytest.raises(_Killed):
            files._write(folder, "metric", io.BytesIO(b"0.5"), set())

    assert not list(folder.iterdir())
    assert files._write(folder, "metric", io.BytesIO(b"0.5"), set())
    assert [item.name for item in folder.iterdir()] == ["metric"]


def test_old_file_name_never_shows_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A secret value in the name of an earlier file stays on the machine."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "hf_secretvalue").write_text("1", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    stream = _Stream()
    log = supervisor.Log(stream, [b"hf_secretvalue"], f"{NAME}.2")

    # The archive leaves such a file out; the check on its name holds also for a file that was sent.
    supervisor._name_old(supervisor._stamps(["out"]), ["out"], ["out/hf_secretvalue"], log)

    assert supervisor.RESULT_OLD in stream.data.decode()
    assert "hf_secretvalue" not in stream.data.decode()


def test_withheld_file_is_not_named_as_brought_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a file that was sent is named as one an earlier experiment left."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "a").write_text("1", encoding="utf-8")
    (tmp_path / "out" / "b").write_text("hf_secretvalue", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    stream = _Stream()
    log = supervisor.Log(stream, [b"hf_secretvalue"], f"{NAME}.2")
    before = supervisor._stamps(["out"])

    supervisor._name_old(before, ["out"], supervisor.send_results(["out"], log), log)

    old = [line for line in stream.data.decode().splitlines() if supervisor.RESULT_OLD in line]
    assert old == [f"{supervisor.RESULT_OLD} 1 out/a {NAME}.2"]


@pytest.mark.parametrize("known", ["running_at", "created_at"])
def test_time_left_is_told_without_start_time(known: str) -> None:
    """The time before the create stands in for the start, so a machine never seems to have longer than it has."""
    entry = {"name": NAME, "timeout_s": 600, known: float(NOW)}

    assert experiments.ends_at(entry) == NOW + 600
    assert not experiments.incomplete(entry)


class TestApprovalAfterFailedLaunch:
    """An approval whose experiment ran, runs or may run is never called unspent."""

    @pytest.mark.parametrize(
        "fault",
        [
            pytest.param(_time_nearly_over, id="time"),
            pytest.param(_removal_ordered, id="order"),
            pytest.param(_runs_in("ta-2"), id="container"),
        ],
    )
    def test_confirmed_experiment_is_followed_not_refused(
        self, fault: _Fault, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """Launching it again while it runs shows how it stands, whatever became of its machine."""
        request = _asked(context, say, rented)
        say("launch", request, "--wait-seconds", "0")
        fault(context, rented, time_)

        _, lines = say("launch", request, "--wait-seconds", "0")

        assert {"EXPERIMENT=2", f"REQUEST={request}"} <= set(lines)
        assert not any(line.startswith(("REFUSED=", "APPROVAL=kept")) or "quote" in line for line in lines)
        assert campaign.unused(context.base, {"id": request, "runs": 1}) == 0
        assert len(context.run.taken) == 1

    def test_unanswered_experiment_is_not_quoted_again_after_machine_ended(
        self, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """Its result is there, so the launch points to it instead of a new job."""
        request = _asked(context, say, rented)
        context.run.status = 1
        say("launch", request)
        context.run.status = 0
        context.run.ended(2)
        context.run.output += f"AIRIG_EXIT=0 {rented}\n"
        _watchdog(context, rented, time_)

        status, lines = say("launch", request)

        assert status == 2
        assert "APPROVAL=used" in lines
        assert any(f"jobs-runner wait {rented}" in line for line in lines)
        assert not any(line.startswith("REFUSED=") or "quote" in line for line in lines)

    def test_second_launch_leaves_mark_of_first(
        self, context: cli.Context, say: Callable, rented: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Two launches of one request at once: the refused one does not give back what the other holds."""
        request, real, second = _asked(context, say, rented), locks.acquire, []

        def during(_number: str) -> None:
            context.run.on_take = lambda _again: None
            with monkeypatch.context() as short:
                short.setattr(warm.locks, "acquire", lambda path, wait=0.0: real(path, min(wait, 0.05)))
                second.extend(say("launch", request, "--wait-seconds", "0")[1])

        context.run.on_take = during
        say("launch", request, "--wait-seconds", "0")

        assert "REFUSED=busy" in second
        assert "APPROVAL=kept" not in second
        assert campaign.unused(context.base, {"id": request, "runs": 1}) == 0
        assert len(context.run.taken) == 1

    def test_busy_approval_hands_nothing_over(
        self, context: cli.Context, say: Callable, rented: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """While another launch chooses, nothing runs without a mark of its own."""
        request = _asked(context, say, rented)
        monkeypatch.setattr(campaign.time, "sleep", lambda _seconds: None)
        (context.base / "requests" / f"{request}.lock").write_text("", encoding="utf-8")

        _, lines = say("launch", request, "--wait-seconds", "0")

        assert "APPROVAL=busy" in lines
        assert not context.run.taken

    def test_refused_experiment_is_not_reported_as_run(
        self, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """The machine ends during the hand-over and the watchdog reports first: its word is not that of a failure."""
        request, machine = _asked(context, say, rented), context.run
        machine.answer = "AIRIG_CLOSED"

        def ends(_number: str) -> None:
            machine.output += f"AIRIG_EXIT=0 {rented}\n"
            _watchdog(context, rented, time_)

        machine.on_take = ends
        _, launched = say("launch", request)
        _, waited = say("wait", rented)

        assert "REFUSED=ended" in launched
        assert {"EXPERIMENT=2", "RESULT=not-confirmed"} <= set(waited)
        assert "RESULT=failed" not in waited

    def test_ending_machine_is_not_waited_for(self, context: cli.Context, say: Callable, rented: str) -> None:
        """Once its removal is ordered, a next request is told so and not to wait for the experiment that runs."""
        say("launch", _asked(context, say, rented), "--wait-seconds", "0")
        request = _asked(context, say, rented, "python c.py")
        ledger.order_removal(context.base, rented, "stopped")

        _, lines = say("launch", request)

        assert {"REFUSED=ended", "APPROVAL=kept"} <= set(lines)
        assert "REFUSED=busy" not in lines

    def test_unconfirmed_experiment_names_how_machine_ended(
        self, context: cli.Context, say: Callable, rented: str
    ) -> None:
        """The result line says that nobody knows of the experiment, so another one tells of the machine."""
        context.run.status = 1
        say("launch", _asked(context, say, rented))
        context.run.apps = []

        _, lines = say("wait", rented)

        assert {"EXPERIMENT=2", "RESULT=not-confirmed", "ENDED=lost", "RELEASE=verified"} <= set(lines)


class TestNextStep:
    """A further experiment is offered only by a machine that would take one."""

    def test_restart_while_experiment_runs_is_told(self, context: cli.Context, say: Callable, rented: str) -> None:
        """The experiment is lost with its container, and the machine bills on until it is stopped."""
        say("launch", _asked(context, say, rented), "--wait-seconds", "0")
        context.run.containers = ["ta-2"]

        _, lines = say("wait", rented, "--wait-seconds", "0")

        assert "NEXT=stop" in lines
        assert "NEXT=retry" not in lines
        assert any("restarted this machine" in line for line in lines)

    def test_older_wait_does_not_adopt_new_container(self, context: cli.Context, say: Callable) -> None:
        """Of two calls that wait, the later one has an older copy of the record and sees the restarted machine."""
        name = _rent(context, say)
        context.run.ended(1)
        older = ledger.load(context.base, name)
        say("wait", name)
        context.run.containers = ["ta-2"]

        outcome = lifecycle.wait(context.base, make("modal", context.run), older, 0, context.clock)
        _, launched = say("launch", _asked(context, say, name), "--wait-seconds", "0")

        assert "NEXT=stop" in outcome.lines
        assert ledger.load(context.base, name)["at"] == "ta-1"
        assert "REFUSED=restarted" in launched

    @pytest.mark.parametrize(
        "fault",
        [
            pytest.param(_removal_failed, id="ordered"),
            pytest.param(_time_nearly_over, id="late"),
            pytest.param(_overwritten(timeout_s="x"), id="damaged"),
        ],
    )
    def test_machine_that_takes_none_is_to_be_stopped(
        self, fault: _Fault, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """After a stop that failed, near its end or with a damaged record, the answer is to stop it."""
        fault(context, rented, time_)

        _, lines = say("wait", rented)

        assert "NEXT=experiment" not in lines
        assert "NEXT=stop" in lines

    @pytest.mark.parametrize(
        ("raw_too", "then"),
        [pytest.param(True, "retry", id="nothing-kept"), pytest.param(False, "experiment", id="raw-output-kept")],
    )
    def test_result_without_room_is_asked_for_again(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch, raw_too: bool, then: str
    ) -> None:
        """Files that could be kept nowhere come before a next experiment, which is refused until then."""
        name = _rent(context, say, "--fetch", "out")
        context.run.output += _packed(context.checkout, f"{name}.1")
        request = _asked(context, say, name)
        text, data = Path.write_text, Path.write_bytes

        def full(real: Callable, ending: str, on: bool) -> Callable:
            def write(self: Path, *args: object, **more: object) -> object:
                if on and ending in self.name:
                    raise OSError(28, "No space left on device")
                return real(self, *args, **more)

            return write

        with monkeypatch.context() as disk:
            disk.setattr(Path, "write_bytes", full(data, ".tgz", True))
            disk.setattr(Path, "write_text", full(text, ".raw.log", raw_too))
            _, lines = say("wait", name)
        _, early = say("launch", request, "--wait-seconds", "0") if raw_too else (0, ["REFUSED=unreported"])
        _, after = say("wait", name)

        assert {"FETCH=not-written", f"NEXT={then}"} <= set(lines)
        assert "REFUSED=unreported" in early
        assert "FILE_COUNT=1" in after

    @pytest.mark.parametrize(
        ("answers", "age_s"),
        [pytest.param([[], ["ta-1"]], 900, id="empty-once"), pytest.param([[], [], []], 5, id="just-rented")],
    )
    def test_empty_container_list_is_not_believed_at_once(
        self, answers: list[list[str]], age_s: int, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """Neither one empty answer nor a list that may lag behind the rental ends a machine."""
        client = context.run
        time_.at = NOW + age_s

        def answer(argv, timeout, env):
            if "container" in argv and "list" in argv and answers:
                client.containers = answers.pop(0)
            return client(argv, timeout, env)

        context.run = answer
        _, lines = say("wait", rented, "--wait-seconds", "20")

        assert not any(line.startswith(("RELEASE=", "ENDED=")) for line in lines)
        assert not any(call[:2] == ["app", "stop"] for call in client.calls)


class TestDamagedRecord:
    """A field that cannot be read costs what that field said and nothing else."""

    @pytest.mark.parametrize("ends", ["stop", "deadline"])
    def test_lost_experiments_stay_lost_after_failed_removal(
        self, ends: str, context: cli.Context, say: Callable, rented: str, time_: FakeClock
    ) -> None:
        """The record is written again when a stop fails, and still does not read as one about experiment 1."""
        path, client, refused = ledger.entry_path(context.base, rented), context.run, []
        path.write_text(json.dumps({**ledger.load(context.base, rented), "handed": "abcd1234"}), encoding="utf-8")
        client.ended(2, 5)

        def failing(argv, timeout, env):
            if "stop" in argv and not refused:
                refused.append(argv)
                return 1, "", "no answer\n"
            return client(argv, timeout, env)

        context.run = failing
        if ends == "stop":
            say("stop", rented)
            assert ledger.load(context.base, rented)["damaged"] == ["handed"]
        else:
            time_.at = NOW + 1e4
            _watchdog(context, rented, time_)
        _, lines = say("wait", rented)

        assert refused
        assert not any(line.startswith(("EXPERIMENT=", "EXIT=0", "RESULT=done")) for line in lines)

    def test_older_copy_does_not_remove_mark(self, context: cli.Context, rented: str) -> None:
        """A process that read the record before it was damaged writes it back without saying what it lost."""
        path = ledger.entry_path(context.base, rented)
        older = ledger.load(context.base, rented)
        path.write_text(json.dumps({**older, "handed": "x"}), encoding="utf-8")

        ledger.save(context.base, {**older, "state": "unreleased"})

        assert ledger.load(context.base, rented)["damaged"] == ["handed"]

    def test_mark_goes_with_whole_value(self, context: cli.Context, rented: str) -> None:
        """A list that can be read again takes the place of the mark."""
        path = ledger.entry_path(context.base, rented)
        whole = ledger.load(context.base, rented)
        path.write_text(json.dumps({**whole, "handed": "x"}), encoding="utf-8")

        ledger.save(context.base, {**whole, "handed": [{"request": "r2", "at": "ta-1", "outputs": []}]})

        assert "damaged" not in ledger.load(context.base, rented)

    @pytest.mark.parametrize(
        "bad",
        [
            pytest.param({"provider": 7}, id="provider-is-number"),
            pytest.param({"handed": "x"}, id="experiments-are-text"),
            pytest.param({"price_hour": "cheap"}, id="price-is-text"),
            pytest.param({}, id="whole-record"),
        ],
    )
    def test_ordinary_job_keeps_files_and_result(
        self, bad: dict[str, object], context: cli.Context, say: Callable, time_: FakeClock
    ) -> None:
        """A job that was never kept warm brings its files back and stays readable once it is closed."""
        name = _ordinary(context, say)
        path = ledger.entry_path(context.base, name)
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **bad}), encoding="utf-8")
        context.run.output += _packed(context.checkout, name)

        outcome = _watchdog(context, name, time_)

        assert {"RESULT=done", "EXIT=0", "FILE_COUNT=1"} <= set(outcome.lines)
        if "provider" not in bad:
            assert {"RESULT=done", "EXIT=0", "RELEASE=verified"} <= set(say("wait", name)[1])
            began = time_.at
            _watchdog(context, name, time_)
            assert time_.at == began

    @pytest.mark.parametrize(
        "damaged",
        [
            pytest.param(["price_hour"], id="price"),
            pytest.param(["started"], id="start"),
            pytest.param(True, id="everything"),
        ],
    )
    def test_closed_record_with_older_mark_is_shown(self, damaged: object, context: cli.Context, say: Callable) -> None:
        """The mark names a field that is gone already; what is left was checked and is shown."""
        lines = ["RESULT=done", "EXIT=0"]
        record = {"name": NAME, "provider": "runpod", "state": "done", "damaged": damaged, "result_lines": lines}
        ledger.write_json(ledger.closed_path(context.base, NAME), record)

        assert {*lines, "RELEASE=verified"} <= set(say("wait", NAME)[1])


def _ordinary(context: cli.Context, say: Callable) -> str:
    """Rent a machine that ends with its command, and return the job's name."""
    argv = ["--provider", "modal", "--gpu", "T4", "--timeout", "900", "--cap-usd", "2", "--fetch", "out"]
    request = _value(say("quote", *argv, "--command", "true")[1], "REQUEST")
    _approve(context, request)
    name = _value(say("launch", request, "--wait-seconds", "0")[1], "JOB")
    context.run.output = STARTED_LINE
    return name


def test_reported_files_are_not_written_again(context: cli.Context, say: Callable) -> None:
    """The user deleted a result after its report; the end of the machine does not bring it back."""
    name = _rent(context, say, "--fetch", "out")
    context.run.output += _packed(context.checkout, f"{name}.1")
    _, first = say("wait", name)
    written = [path for path in Path(_value(first, "FILES")).rglob("*") if path.is_file()]
    for path in written:
        path.unlink()
    context.run.output += f"AIRIG_EXIT=0 {name}\n"

    say("wait", name)

    assert written
    assert not any(path.exists() for path in written)


def test_results_only_on_machine_are_said_to_be(
    context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing could be kept here: the machine holds the only copy, and the user is warned before stopping it."""
    name = _rent(context, say, "--fetch", "out")
    context.run.output += _packed(context.checkout, f"{name}.1")
    real = Path.write_text

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    def raw(path: Path, *args: object, **more: object) -> int:
        return full() if path.name.endswith(".raw.log") else real(path, *args, **more)

    with monkeypatch.context() as patch:
        patch.setattr(files, "set_beside", full)
        patch.setattr(Path, "write_text", raw)
        _, first = say("wait", name)
    say("stop", name)
    _, again = say("wait", name)

    assert any("still only on this machine" in line for line in first)
    assert not any(line.startswith("ARCHIVE=") for line in first)
    assert any(line.startswith("FETCH=") for line in again)


def test_note_refused_by_full_disk_loses_no_results(
    context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The archive lies here and nothing could be noted; after the stop the next wait still writes the files."""
    name = _rent(context, say, "--fetch", "out")
    context.run.output += _packed(context.checkout, f"{name}.1")

    def full(*_args: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(files, "_write", full)
        patch.setattr(ledger, "write_json", full)
        say("wait", name)
    say("stop", name)
    _, again = say("wait", name)

    assert "FILE_COUNT=1" in again


def test_unknown_container_takes_no_further_experiment(context: cli.Context, say: Callable) -> None:
    """Nobody could say where the first experiment ran, so a container seen later may be a replacement."""
    name = _rent(context, say)
    context.run.output += f"AIRIG_EXIT=0 {name}.1\n"
    context.run.unlisted = True

    _, first = say("wait", name)
    context.run.unlisted, context.run.containers = False, ["ta-2"]
    _, again = say("wait", name)
    _, launched = say("launch", _asked(context, say, name), "--wait-seconds", "0")

    assert ("NEXT=stop" in first, "NEXT=stop" in again) == (True, True)
    assert not any("NEXT=experiment" in lines for lines in (first, again))
    assert "REFUSED=restarted" in launched


def test_interrupt_while_results_are_written_names_them(
    context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user stops the call while the files are written: the next one has them and says so."""
    argv = ["--provider", "modal", "--gpu", "T4", "--timeout", "1800", "--cap-usd", "2", "--fetch", "out"]
    _, lines = say("quote", *argv, "--command", "python a.py")
    request = _value(lines, "REQUEST")
    _approve(context, request)
    _, lines = say("launch", request, "--wait-seconds", "0")
    name = _value(lines, "JOB")
    context.run.output = f"AIRIG_STARTED {name}\nhi\n" + _packed(context.checkout, name)
    monkeypatch.setattr(lifecycle, "KEEP_WAIT_S", 0.2)
    real, gate, seen = files._write, threading.Event(), []

    def held(*args: object) -> bool:
        if not seen:
            seen.append(1)
            _thread.interrupt_main()
            gate.wait(20)
        return real(*args)

    monkeypatch.setattr(files, "_write", held)
    with pytest.raises(KeyboardInterrupt):
        say("wait", name)
    monkeypatch.setattr(files, "_write", real)

    _, again = say("wait", name)
    gate.set()

    assert {"RESULT=done", "EXIT=0", "FILE_COUNT=1"} <= set(again)


def test_watchdog_without_mark_is_known_by_its_lock(context: cli.Context, say: Callable) -> None:
    """A full disk took no mark; the process holds its lock and watches, so no warning is due."""
    name = _rent(context, say)
    lifecycle.heartbeat_path(context.base, name).unlink(missing_ok=True)
    ledger.note(context.base, name, state="running")
    handles = []

    def spawn(*_args: object) -> None:
        handles.append(locks.acquire(lifecycle.watchdog_lock(context.base, name)))

    began = context.clock.now()
    fine = cli._rearm(replace(context, spawn=spawn), name)
    for handle in handles:
        locks.release(handle)

    assert (fine, bool(handles)) == (True, True)
    assert context.clock.now() - began < cli.WATCHDOG_READY_S


def _cold(context: cli.Context, say: Callable) -> str:
    """Rent a machine for one command that is to bring a file back."""
    argv = ["--provider", "modal", "--gpu", "T4", "--timeout", "1800", "--cap-usd", "2", "--fetch", "out"]
    _, lines = say("quote", *argv, "--command", "python a.py")
    request = _value(lines, "REQUEST")
    _approve(context, request)
    _, lines = say("launch", request, "--wait-seconds", "0")
    return _value(lines, "JOB")


def test_stopped_job_promises_no_results(context: cli.Context, say: Callable) -> None:
    """Its watchdog still lives for a moment, but nothing was read that could be written."""
    name = _cold(context, say)
    context.run.output = f"AIRIG_STARTED {name}\nepoch 1\n"
    lock = locks.acquire(lifecycle.watchdog_lock(context.base, name))
    say("stop", name)
    status, lines = say("wait", name)
    locks.release(lock)

    assert "ENDED=stopped" in lines
    assert (status, "NEXT=retry" in lines) == (2, False)


@pytest.mark.parametrize("comes", [True, False], ids=["files-here", "files-missing"])
def test_status_is_zero_only_with_files_here(context: cli.Context, say: Callable, comes: bool) -> None:
    """The command succeeded; a caller that reads the status alone must not take a run without its files for whole."""
    name = _cold(context, say)
    ends = _packed(context.checkout, name) if comes else f"AIRIG_EXIT=0 {name}\n"
    context.run.output = f"AIRIG_STARTED {name}\n{ends}"

    status, lines = say("wait", name)
    again, _ = say("wait", name)

    assert "EXIT=0" in lines
    assert (status, again) == ((0, 0) if comes else (1, 1))
