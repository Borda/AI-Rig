"""One answer covers later jobs of an agent session on one provider, inside its total and nothing beyond it."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import pytest
from _jobs import approval, campaign, cli, grants, ledger, lifecycle, warm
from _jobs.model import Overpriced
from _jobs_fakes import NOW, STARTED_LINE, FakeClock, FakeDriver, Machine

_ARGV = ("--provider", "modal", "--gpu", "T4", "--timeout", "600", "--cap-usd", "1")
#: A job that takes 0.714 USD of a total at most.
_LONG = ("--provider", "modal", "--gpu", "T4", "--timeout", "3000", "--cap-usd", "3")
_WARM = (*_ARGV, "--keep-warm", "60", "--command", "a")
#: What one of these jobs can cost at most, as the quote works it out.
_WORST = 0.269
#: One file time for several transcripts.
_SAME_NS = 1_700_000_000_000_000_000


@pytest.fixture
def context(tmp_path: Path, time_: FakeClock) -> cli.Context:
    """Give a checkout with a session transcript and the scripted machine."""
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "p").mkdir(parents=True)
    (home / ".claude" / "projects" / "p" / "s1.jsonl").write_text("", encoding="utf-8")

    def started(argv: list[str], _cwd: Path, _log: Path) -> None:
        ready = lifecycle.heartbeat_path(context.base, argv[argv.index("expire") + 1])
        ready.parent.mkdir(parents=True, exist_ok=True)
        ready.touch()

    environ = {"CLAUDE_CODE_SESSION_ID": "s1"}
    context = cli.Context(cwd=tmp_path, environ=environ, home=home, run=Machine(), clock=time_.clock(), spawn=started)
    return context


@pytest.fixture
def say(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> Callable[..., list[str]]:
    """Run one command and return its lines."""

    def run(*argv: str) -> list[str]:
        capsys.readouterr()
        cli.run(list(argv), context)
        return capsys.readouterr().out.splitlines()

    return run


@pytest.mark.parametrize("listing", [pytest.param(("a", "b"), id="a-first"), pytest.param(("b", "a"), id="b-first")])
def test_equally_old_transcripts_are_judged_in_one_order(tmp_path: Path, listing: tuple[str, str]) -> None:
    """Two project folders can hold one session id; folder order must not decide which approval record is read."""
    found = {name: tmp_path / ".claude" / "projects" / name / "s1.jsonl" for name in listing}
    for path in found.values():
        path.parent.mkdir(parents=True)
        path.write_text("", encoding="utf-8")
        os.utime(path, ns=(_SAME_NS, _SAME_NS))

    with mock.patch.object(Path, "glob", autospec=True, return_value=iter(found.values())):
        judged = approval._transcript({"CLAUDE_CODE_SESSION_ID": "s1"}, tmp_path)

    assert judged == found["b"]


def _value(lines: list[str], key: str) -> str:
    return next(line.partition("=")[2] for line in lines if line.startswith(f"{key}="))


def _reason(lines: list[str]) -> str:
    return next((line for line in lines if line.startswith("SESSION=not-covered")), "")


def _answer(context: cli.Context, request: str, answer: str, offers: bool = True) -> str:
    """Record that the user was asked a request's question, with or without the session option, and what they said."""
    question = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    options = [{"label": label, "description": note} for label, note in approval.choices(offers)]
    ask = {"question": question, "header": "jobs-run", "multiSelect": False, "options": options}
    transcript = context.home / ".claude" / "projects" / "p" / "s1.jsonl"
    call = f"t{len(transcript.read_text(encoding='utf-8').splitlines())}"
    use = {"type": "tool_use", "id": call, "name": "AskUserQuestion", "input": {"questions": [ask]}}
    told = {"type": "tool_result", "tool_use_id": call}
    lines = [
        {"type": "assistant", "message": {"content": [use]}},
        {"type": "user", "message": {"content": [told]}, "toolUseResult": {"answers": {question: answer}}},
    ]
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(line) + "\n" for line in lines))
    return question


def _rented(context: cli.Context) -> int:
    """Count the machines the provider was asked for."""
    return sum(call[0] == "run" for call in context.run.calls)


def _left(say: Callable) -> float:
    """Return what the session approval has left, as a quote says it."""
    return float(_value(say("quote", *_ARGV, "--command", "left"), "SESSION_LEFT_USD"))


def _record(context: cli.Context, folder: str = "closed", number: int = 5000, **fields: object) -> str:
    """Write the record of one more job, as a file nobody checked, and return its name."""
    name = f"airig-{NOW + number}-abcdef"
    path = context.base / folder / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": name, "provider": "modal", **fields}), encoding="utf-8")
    return name


def _git(context: cli.Context, *argv: str) -> None:
    """Run git in the checkout."""
    subprocess.run(["git", "-C", str(context.checkout), *argv], check=True, capture_output=True, timeout=60)


def _launch(context: cli.Context, say: Callable, request: str) -> list[str]:
    """Launch a request, let its job end at once and return what the launch said."""
    context.run.output = STARTED_LINE
    return say("launch", request, "--wait-seconds", "0")


def _run_for(context: cli.Context, say: Callable, time_: FakeClock, request: str, seconds: float) -> list[str]:
    """Launch a request, let its job run that long, stop it and return what the launch said."""
    launched = _launch(context, say, request)
    time_.at += seconds
    _end(context, say, _value(launched, "JOB"))
    return launched


def _end(context: cli.Context, say: Callable, name: str) -> None:
    """Stop a job, so that its real length counts from now on."""
    assert "RELEASE=verified" in say("stop", name)


def _approve(context: cli.Context, say: Callable, *more: str) -> str:
    """Quote a job that offers a session approval, answer with it, launch nothing and return the request."""
    request = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "a", *more), "REQUEST")
    _answer(context, request, "Approve agent session")
    return request


def _as_before(context: cli.Context, request: str, answer: str, offers: bool) -> None:
    """Turn a stored request into one of version 0.2.0, whose question showed 12 digits of the digest, and answer it."""
    path = context.base / "requests" / f"{request}.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    digest = stored["upload"]["sha256"]
    stored["question"] = stored["question"].replace(digest[:32], digest[:12])
    path.write_text(json.dumps(stored), encoding="utf-8")
    campaign.question_path(context.base, request).write_text(stored["question"], encoding="utf-8")
    _answer(context, request, answer, offers=offers)


@pytest.fixture
def granted(context: cli.Context, say: Callable, time_: FakeClock) -> str:
    """Approve the agent session with a total of 1 USD, run and end the first job, and return its request."""
    request = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "python a.py"), "REQUEST")
    _answer(context, request, "Approve agent session")
    name = _value(_launch(context, say, request), "JOB")
    time_.at += 60
    _end(context, say, name)
    return request


class TestQuestion:
    """The user sees what a session approval allows before giving one."""

    def test_question_names_provider_total_end_and_what_still_asks(self, context: cli.Context, say: Callable) -> None:
        """The third option is explained in the question itself; its end is 24 hours after the quote."""
        lines = say("quote", *_ARGV, "--session-usd", "1.5", "--command", "true")
        question = "\n".join(say("question", _value(lines, "REQUEST")))

        assert "NEXT=ask" in lines
        assert "Approve agent session also starts later modal jobs unasked" in question
        assert "until it ends or 2027-01-16 08:00:00 UTC, together with the jobs above at most 1.5 USD" in question
        assert "Asks again: other secrets, other upload paths, untracked scripts, another account" in question
        assert "tracked files" not in question

    def test_question_without_total_offers_no_session(self, context: cli.Context, say: Callable) -> None:
        """An ordinary quote stays as it was."""
        lines = say("quote", *_ARGV, "--command", "true")

        assert "agent session" not in "\n".join(say("question", _value(lines, "REQUEST")))
        assert "NEXT=ask" in lines

    @pytest.mark.parametrize("total", ["0.1", "-1", "2000", "nan"])
    def test_total_must_hold_jobs_of_question(self, total: str, say: Callable) -> None:
        """A total below the question's own worst case, or no usable amount, is refused."""
        assert not any(
            line.startswith("REQUEST=") for line in say("quote", *_ARGV, "--session-usd", total, "--command", "true")
        )

    @pytest.mark.parametrize(
        ("change", "named"),
        [
            pytest.param({"session_usd": 900.0}, False, id="other-total"),
            pytest.param({"session_until": NOW * 2}, False, id="later-end"),
            pytest.param({"session": 7}, False, id="no-session"),
            pytest.param({"session_usd": "1"}, True, id="total-as-text"),
            pytest.param({"session_usd": 0.2}, True, id="total-below-own-jobs"),
            pytest.param({"session_until": 5}, True, id="end-before-any-quote"),
            pytest.param({"id": "other"}, True, id="other-request"),
        ],
    )
    def test_changed_terms_approve_nothing(
        self, change: dict, named: bool, context: cli.Context, say: Callable, granted: str
    ) -> None:
        """The answer was given to other words; a request that no longer fits itself is named as changed as well."""
        path = context.base / "requests" / f"{granted}.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}), encoding="utf-8")

        lines = say("quote", *_ARGV, "--command", "true")

        assert "NEXT=ask" in lines
        assert "APPROVAL=session" not in lines
        assert ("cannot be read or was changed" in _reason(lines)) is named

    @pytest.mark.parametrize("change", [{"session_usd": "1"}, {"session_until": "soon"}, {"session_until": None}])
    def test_terms_of_another_type_refuse_launch(self, change: dict, context: cli.Context, say: Callable) -> None:
        """A stored value of another type is named as changed, never a crash."""
        request = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "a"), "REQUEST")
        path = context.base / "requests" / f"{request}.json"
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}), encoding="utf-8")

        assert "APPROVAL=changed" in say("launch", request)

    def test_session_needed_to_offer_its_approval(self, context: cli.Context, say: Callable) -> None:
        """Without a session id nothing could ever tell whose approval it is."""
        context.environ = {}

        assert "APPROVAL=no-session" in say("quote", *_ARGV, "--session-usd", "1", "--command", "a")

    def test_warm_machine_says_what_session_approval_changes(self, say: Callable) -> None:
        """Each further command is asked for, unless this very question can approve them."""
        plain, offered = (
            "\n".join(say("question", _value(say("quote", *_WARM, *more), "REQUEST")))
            for more in ([], ["--session-usd", "1"])
        )

        assert "every further command is asked for on its own\n" in plain
        assert "asked for on its own unless you approve the session\n" in offered

    def test_new_total_is_always_asked_for(self, say: Callable, granted: str) -> None:
        """A standing approval does not raise its own total."""
        assert "NEXT=ask" in say("quote", *_ARGV, "--session-usd", "5", "--command", "b")


class TestCovered:
    """What the user did not have to be asked about again."""

    @pytest.mark.parametrize(
        "argv",
        [
            pytest.param([*_ARGV, "--command", "python b.py"], id="other-command"),
            pytest.param(["--provider", "modal", "--timeout", "60", "--cap-usd", "1", "--command", "x"], id="no-gpu"),
            pytest.param([*_ARGV, "--image", "python:3.12", "--command", "x", "--fetch", "out"], id="image-and-files"),
            pytest.param([*_ARGV, "--command", "x", "--runs", "3"], id="three-runs"),
        ],
    )
    def test_later_job_needs_no_question(
        self, argv: list[str], context: cli.Context, say: Callable, granted: str
    ) -> None:
        """Another command, GPU or image within the total is quoted as covered and launched."""
        quoted = say("quote", *argv)
        launched = _launch(context, say, _value(quoted, "REQUEST"))

        assert {"APPROVAL=session", "NEXT=launch"} <= set(quoted)
        assert float(_value(quoted, "SESSION_LEFT_USD")) < 1
        assert "APPROVAL=session" in launched
        assert ledger.load(context.base, _value(launched, "JOB"))["grant"] == granted

    def test_plain_approve_covers_its_own_job_only(self, context: cli.Context, say: Callable) -> None:
        """The first option stays what it was, also in a question that offers the session."""
        request = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "a"), "REQUEST")
        _answer(context, request, "Approve")
        launched = _launch(context, say, request)

        assert _value(launched, "JOB")
        assert "APPROVAL=session" not in launched
        assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")

    def test_answer_from_question_without_option_approves_nothing(self, context: cli.Context, say: Callable) -> None:
        """A session answer to a question that never offered it, or offered it with other options, does not count."""
        plain = _value(say("quote", *_ARGV, "--command", "a"), "REQUEST")
        _answer(context, plain, "Approve agent session")
        offered = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "b"), "REQUEST")
        _answer(context, offered, "Approve agent session", offers=False)

        assert "APPROVAL=missing" in say("launch", plain)
        assert "APPROVAL=missing" in say("launch", offered)
        assert not any(call[0] == "run" for call in context.run.calls)

    def test_declined_job_is_not_started_by_session_approval(
        self, context: cli.Context, say: Callable, granted: str
    ) -> None:
        """Asked all the same, the user said no to this one."""
        request = _value(say("quote", *_ARGV, "--command", "b"), "REQUEST")
        _answer(context, request, "Decline", offers=False)

        assert "APPROVAL=declined" in say("launch", request)

    @pytest.mark.parametrize(
        "words", [pytest.param("No, wait until tomorrow", id="own-words"), pytest.param(None, id="dismissed")]
    )
    def test_job_user_did_not_approve_is_not_started(
        self, words: str | None, context: cli.Context, say: Callable, granted: str
    ) -> None:
        """Once a job was put to the user, only an approval of it starts it, whatever else they said."""
        request = _value(say("quote", *_ARGV, "--command", "b"), "REQUEST")
        _answer(context, request, words, offers=False)
        before = _rented(context)

        assert "APPROVAL=missing" in _launch(context, say, request)
        assert _rented(context) == before

    def test_further_experiment_needs_no_question(self, context: cli.Context, say: Callable, granted: str) -> None:
        """A machine kept warm under the approval takes the next command without one."""
        warm = [*_ARGV[:5], "600", "--cap-usd", "1", "--keep-warm", "60", "--command", "a"]
        name = _value(_launch(context, say, _value(say("quote", *warm), "REQUEST")), "JOB")
        context.run.ended(1)
        say("wait", name)
        context.run.on_take = lambda number: context.run.ended(int(number))

        quoted = say("next", name, "--command", "python c.py")
        launched = say("launch", _value(quoted, "REQUEST"))

        assert {"APPROVAL=session", "NEXT=launch"} <= set(quoted)
        assert {"EXPERIMENT=2", "RESULT=done"} <= set(launched)


class TestNotCovered:
    """What still asks, each time with the reason."""

    def test_other_provider_asks(self, context: cli.Context, say: Callable, granted: str) -> None:
        """The approval names one provider."""
        now = context.clock.now()
        standing = grants.standing(context.base, context.environ, context.home, "s1", "vast", now)

        assert standing is None
        assert grants.standing(context.base, context.environ, context.home, "s1", "modal", now)["id"] == granted

    @pytest.mark.parametrize("field", ["provider", "account", "scope", "checkout"])
    def test_other_place_or_account_asks(self, field: str, context: cli.Context, say: Callable, granted: str) -> None:
        """Each of them was named in the question."""
        grant = ledger.read_json(context.base / "requests" / f"{granted}.json")
        request = {**grant, "id": "r2", field: {"MODAL_PROFILE": "x"} if field == "scope" else "other"}

        with pytest.raises(cli.Refused, match="it is for another"):
            grants.judge(context.base, grant, request, context.clock.now())

    @pytest.mark.parametrize(
        ("shown", "asked", "covered"),
        [
            pytest.param(None, None, True, id="no-upload"),
            pytest.param(["src"], ["src/a.py"], True, id="below"),
            pytest.param(["."], ["src"], True, id="whole-checkout"),
            pytest.param(["src"], ["src", "data"], False, id="one-more-path"),
            pytest.param(["src"], ["."], False, id="wider"),
            pytest.param(None, ["src"], False, id="first-upload"),
        ],
    )
    def test_only_shown_paths_are_uploaded(self, shown: list | None, asked: list | None, covered: bool) -> None:
        """A path the user did not see in the question asks again."""
        upload = [{"paths": paths, "include_untracked": False} if paths else None for paths in (shown, asked)]
        grant, request = ({"secrets": [], "upload": item} for item in upload)

        assert (grants._outside(grant, request) == "") is covered

    def test_untracked_files_and_secrets_ask_unless_shown(self) -> None:
        """Both can hold what the user never meant to send."""
        grant = {"secrets": ["hf"], "upload": {"paths": ["."], "include_untracked": False}}
        untracked = {"secrets": [], "upload": {"paths": ["."], "include_untracked": True}}

        assert "does not track" in grants._outside(grant, untracked)
        assert "secret" in grants._outside(grant, {"secrets": ["hf", "wandb"], "upload": None})
        assert not grants._outside(grant, {"secrets": ["hf"], "upload": None})
        shown = {**grant, "upload": {"paths": ["."], "include_untracked": True}}
        assert not grants._outside(shown, untracked)

    def test_machine_approved_on_its_own_keeps_asking(self, context: cli.Context, say: Callable, granted: str) -> None:
        """Its question said that every further command is asked for, so an earlier session approval covers none."""
        request = _value(say("quote", *_LONG, "--timeout", "6000", "--keep-warm", "60", "--command", "a"), "REQUEST")
        _answer(context, request, "Approve", offers=False)
        name = _value(_launch(context, say, request), "JOB")
        context.run.ended(1)
        say("wait", name)

        quoted = say("next", name, "--command", "c")

        assert "not rented under this session approval" in _reason(quoted)
        assert "SESSION=not-covered" in "\n".join(say("launch", _value(quoted, "REQUEST")))

    def test_hand_over_to_machine_that_ended_says_so(self, context: cli.Context, say: Callable, granted: str) -> None:
        """There is nothing left to ask the user about; without an approval the missing one is still named."""
        name = _value(_launch(context, say, _value(say("quote", *_WARM), "REQUEST")), "JOB")
        context.run.ended(1)
        say("wait", name)
        request = _value(say("next", name, "--command", "c"), "REQUEST")
        _end(context, say, name)

        assert "REFUSED=ended" in say("launch", request)
        say("revoke")
        assert "APPROVAL=missing" in say("launch", request)

    def test_script_unknown_to_git_asks(self, context: cli.Context, say: Callable, granted: str) -> None:
        """Its text would leave this computer unseen; one git tracks needs no question."""
        _git(context, "init", "-q")
        (context.checkout / "notes.sh").write_text("# private\necho hi\n", encoding="utf-8")
        name = _value(_launch(context, say, _value(say("quote", *_WARM), "REQUEST")), "JOB")
        context.run.ended(1)
        say("wait", name)

        assert "script git does not track" in _reason(say("quote", *_ARGV, "--script", "notes.sh"))
        assert "script git does not track" in _reason(say("next", name, "--script", "notes.sh"))
        _git(context, "add", "notes.sh")
        assert "NEXT=launch" in say("quote", *_ARGV, "--script", "notes.sh")

    @pytest.mark.parametrize("name", [pytest.param("--command", id="name-of-option"), pytest.param("lib", id="folder")])
    def test_script_only_reads_as_known_asks(
        self, context: cli.Context, say: Callable, granted: str, name: str
    ) -> None:
        """Neither a name that looks like a typed command nor one git knows as a folder makes a file known."""
        _git(context, "init", "-q")
        (context.checkout / "lib").mkdir()
        (context.checkout / "lib" / "a.py").write_text("1\n", encoding="utf-8")
        _git(context, "add", "lib")
        shutil.move(context.checkout / "lib", context.checkout / "moved")
        (context.checkout / name).write_text("echo hi\n", encoding="utf-8")

        quoted = say("quote", *_ARGV, f"--script=./{name}")

        assert "script git does not track" in _reason(quoted)
        assert "not tracked by git" in "\n".join(say("question", _value(quoted, "REQUEST")))

    def test_file_added_below_shown_path_is_covered_as_question_says(self, context: cli.Context, say: Callable) -> None:
        """The question names paths; host settings are never part of the whole checkout, so they ask."""
        for name in ("src/a.py", ".claude/settings.json"):
            (context.checkout / name).parent.mkdir(exist_ok=True)
            (context.checkout / name).write_text("{}", encoding="utf-8")
        _git(context, "init", "-q")
        _git(context, "add", "src", ".claude")
        request = _value(say("quote", *_ARGV, "--session-usd", "1", "--upload", ".", "--command", "a"), "REQUEST")
        assert "changed tracked files" in "\n".join(say("question", request))
        _answer(context, request, "Approve agent session")
        (context.checkout / "src/b.py").write_text("b", encoding="utf-8")
        _git(context, "add", "src")

        assert "NEXT=launch" in say("quote", *_ARGV, "--upload", "src", "--command", "b")
        assert "uploads a path" in _reason(say("quote", *_ARGV, "--upload", ".claude", "--command", "b"))

    def test_newest_question_of_one_second_decides(self, context: cli.Context, say: Callable, time_: FakeClock) -> None:
        """Two offers in the same second: the no to the later one counts, whatever their file names are."""
        for _ in range(6):
            time_.at += 2
            for part, answer in ((0.2, "Approve agent session"), (0.6, "Decline")):
                time_.at = int(time_.at) + part
                request = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "a"), "REQUEST")
                _answer(context, request, answer)

            assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")

    @pytest.mark.parametrize("why", ["late", "ended", "revoked", "cleanup", "declined", "other-session"])
    def test_approval_ends(self, why: str, context: cli.Context, say: Callable, granted: str, time_: FakeClock) -> None:
        """After 24 hours, with the session, when revoked, with a cleanup of everything or by a later no."""
        assert "APPROVAL=session" in say("quote", *_ARGV, "--command", "b")
        if why == "late":
            time_.at = NOW + 24 * 3600
        elif why == "ended":
            ledger.end_session(context.base, "s1", context.clock.now())
        elif why == "revoked":
            assert say("revoke") == ["SESSION_APPROVALS=ended providers=modal,runpod,vast sessions=s1"]
        elif why == "cleanup":
            assert "SESSION_APPROVALS=ended providers=modal,runpod,vast sessions=all" in say("cleanup", "--all")
        elif why == "declined":
            _answer(context, granted, "Decline")
        else:
            context.environ = {"CLAUDE_CODE_SESSION_ID": "s2"}
            (context.home / ".claude" / "projects" / "p" / "s2.jsonl").write_text("", encoding="utf-8")

        quoted = say("quote", *_ARGV, "--command", "c")
        rented = sum(call[0] == "run" for call in context.run.calls)
        launched = say("launch", _value(quoted, "REQUEST"))

        assert "NEXT=ask" in quoted
        # For another session it is as if there never was one.
        assert bool(_reason(quoted)) is (why != "other-session")
        assert "APPROVAL=missing" in launched
        assert sum(call[0] == "run" for call in context.run.calls) == rented

    def test_later_plain_approve_narrows_session(self, context: cli.Context, say: Callable, granted: str) -> None:
        """Asked the same again, the user approved only the jobs of that question."""
        _answer(context, granted, "Approve")

        assert "for its own jobs only" in _reason(say("quote", *_ARGV, "--command", "b"))

    def test_refused_newer_terms_do_not_bring_older_ones_back(
        self, context: cli.Context, say: Callable, granted: str, time_: FakeClock
    ) -> None:
        """A newer question decides once it was asked; one only quoted changes nothing."""
        time_.at += 60
        newer = _value(say("quote", *_ARGV, "--session-usd", "5", "--command", "b"), "REQUEST")
        assert "APPROVAL=session" in say("quote", *_ARGV, "--command", "c")
        _answer(context, newer, "Approve agent session")
        assert _left(say) == 5
        _answer(context, newer, "Decline")

        assert "NEXT=ask" in say("quote", *_ARGV, "--command", "c")

    @pytest.mark.parametrize(
        "how",
        [
            pytest.param(("revoke",), id="revoke"),
            pytest.param(("revoke", "--all"), id="revoke --all"),
            pytest.param(("cleanup", "--all"), id="cleanup --all"),
        ],
    )
    def test_revocation_before_first_launch_stands(
        self, how: tuple[str, ...], context: cli.Context, say: Callable, time_: FakeClock
    ) -> None:
        """The answer was given, nothing ran yet and the user took it back: only the question's own job still runs."""
        request = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "a"), "REQUEST")
        _answer(context, request, "Approve agent session")
        time_.at += 10
        say(*how)
        time_.at += 10

        launched = _launch(context, say, request)

        assert _value(launched, "JOB")
        assert "APPROVAL=session" not in launched
        assert "revoked" in _reason(say("quote", *_ARGV, "--command", "b"))

    @pytest.mark.parametrize(
        "damage",
        [
            pytest.param("", id="empty"),
            pytest.param("x", id="text"),
            pytest.param("nan", id="nan"),
            pytest.param("inf", id="infinity"),
        ],
    )
    @pytest.mark.parametrize("mark", ["s1", "revoked:s1:modal", "revoked::modal"])
    def test_end_that_cannot_be_read_ends_approval(
        self, mark: str, damage: str, context: cli.Context, say: Callable
    ) -> None:
        """A damaged mark may be the end of this approval, so the user is asked; an older, whole one ends nothing."""
        ledger.mark_ended(context.base, mark, 0)
        _approve(context, say)
        assert "APPROVAL=session" in say("quote", *_ARGV, "--command", "b")
        ledger._ended_path(context.base, mark).write_text(damage, encoding="utf-8")

        assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")

    def test_damaged_end_is_mended_by_next_revocation(self, context: cli.Context, say: Callable) -> None:
        """The approval from before the damage stays ended, and one given after the new revocation holds."""
        mark = ledger._ended_path(context.base, "revoked:s1:modal")
        say("revoke")
        _approve(context, say)
        mark.write_text("", encoding="utf-8")

        say("revoke")

        assert "revoked" in _reason(say("quote", *_ARGV, "--command", "b"))
        _approve(context, say)
        assert "APPROVAL=session" in say("quote", *_ARGV, "--command", "b")

    def test_approval_ended_during_launch_rents_nothing(
        self, context: cli.Context, say: Callable, granted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The user took it back while the launch still looked for a price and swept."""
        request = _value(say("quote", *_ARGV, "--command", "b"), "REQUEST")
        real, before = lifecycle.sweep, _rented(context)

        def slow(*args: object, **more: object) -> object:
            grants.revoke(context.base, context.clock.now(), ["modal"], "s1")
            return real(*args, **more)

        monkeypatch.setattr(lifecycle, "sweep", slow)

        assert {"REFUSED=session-ended", "APPROVAL=kept"} <= set(_launch(context, say, request))
        assert _rented(context) == before

    def test_copied_history_does_not_carry_approval_over(self, context: cli.Context, say: Callable) -> None:
        """A forked session holds the same answers under a new id: a leftover launch runs, later jobs ask."""
        two = say("quote", *_ARGV, "--session-usd", "1", "--runs", "2", "--command", "a")
        _answer(context, _value(two, "REQUEST"), "Approve agent session")
        _end(context, say, _value(_launch(context, say, _value(two, "REQUEST")), "JOB"))
        folder = context.home / ".claude" / "projects" / "p"
        (folder / "s2.jsonl").write_bytes((folder / "s1.jsonl").read_bytes())
        context.environ = {"CLAUDE_CODE_SESSION_ID": "s2"}

        launched = _launch(context, say, _value(two, "REQUEST"))

        assert _value(launched, "JOB")
        assert "APPROVAL=session" not in launched
        assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")

    def test_transcript_line_that_cannot_be_read_ends_approval(
        self, context: cli.Context, say: Callable, granted: str
    ) -> None:
        """It may hold a later refusal."""
        with (context.home / ".claude" / "projects" / "p" / "s1.jsonl").open("a", encoding="utf-8") as handle:
            handle.write('{"tool_result": \n')

        assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")

    def test_machine_of_other_session_asks(self, context: cli.Context, say: Callable, granted: str) -> None:
        """Another agent session's machine is not this one's to use."""
        warm = [*_ARGV[:5], "600", "--cap-usd", "1", "--keep-warm", "60", "--command", "a"]
        name = _value(_launch(context, say, _value(say("quote", *warm), "REQUEST")), "JOB")
        ledger.save(context.base, {**ledger.load(context.base, name), "session": "s2"})

        assert "another agent session" in _reason(say("next", name, "--command", "b"))

    def test_leftover_launch_does_not_bring_back_revoked_approval(self, context: cli.Context, say: Callable) -> None:
        """The question's own jobs stay approved; the session does not come back with them."""
        two = say("quote", *_ARGV, "--session-usd", "1", "--runs", "2", "--command", "a")
        request = _value(two, "REQUEST")
        _answer(context, request, "Approve agent session")
        _end(context, say, _value(_launch(context, say, request), "JOB"))
        say("revoke")

        again = _launch(context, say, request)

        assert _value(again, "JOB")
        assert "APPROVAL=session" not in again
        assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")

    def test_older_question_does_not_replace_newer_total(
        self, context: cli.Context, say: Callable, time_: FakeClock
    ) -> None:
        """The user's later answer named the terms that hold now."""
        older = _value(say("quote", *_ARGV, "--session-usd", "1", "--runs", "2", "--command", "a"), "REQUEST")
        _answer(context, older, "Approve agent session")
        _end(context, say, _value(_launch(context, say, older), "JOB"))
        time_.at += 60
        newer = _value(say("quote", *_ARGV, "--session-usd", "5", "--command", "b"), "REQUEST")
        _answer(context, newer, "Approve agent session")
        _end(context, say, _value(_launch(context, say, newer), "JOB"))
        _end(context, say, _value(_launch(context, say, older), "JOB"))

        assert float(_value(say("quote", *_ARGV, "--command", "c"), "SESSION_LEFT_USD")) > 4


class TestQuestionOfEarlierVersion:
    """An answer to the shorter words is never taken for no answer at all."""

    @pytest.fixture
    def pinned(self, context: cli.Context) -> tuple[str, ...]:
        """Give a quote that uploads one file, which its question names by digest."""
        (context.checkout / "a.py").write_text("print()\n", encoding="utf-8")
        _git(context, "init", "-q")
        _git(context, "add", "a.py")
        return (*_ARGV, "--upload", "a.py", "--command", "b")

    def test_refusal_does_not_bring_older_approval_back(
        self, context: cli.Context, say: Callable, granted: str, pinned: tuple[str, ...], time_: FakeClock
    ) -> None:
        """The newest question that was asked still decides after an update changed how it reads."""
        assert "APPROVAL=session" in say("quote", *_ARGV, "--command", "c")
        newer = _value(say("quote", *pinned, "--session-usd", "1"), "REQUEST")
        _as_before(context, newer, "Decline", offers=True)

        quoted = say("quote", *_ARGV, "--command", "c")

        assert "NEXT=ask" in quoted
        assert "another version" in _reason(quoted)
        time_.at += 1
        _approve(context, say)
        assert "APPROVAL=session" in say("quote", *_ARGV, "--command", "c")

    @pytest.mark.parametrize("answer", ["Decline", "Approve"])
    def test_job_asks_again_under_new_words(
        self, answer: str, context: cli.Context, say: Callable, granted: str, pinned: tuple[str, ...]
    ) -> None:
        """Neither the session approval nor the answer to the shorter words starts it; a new quote does."""
        _approve(context, say, "--upload", "a.py")
        request = _value(say("quote", *pinned), "REQUEST")
        _as_before(context, request, answer, offers=False)
        before = _rented(context)

        assert "APPROVAL=changed" in _launch(context, say, request)
        assert _rented(context) == before
        assert _value(_launch(context, say, _value(say("quote", *pinned), "REQUEST")), "JOB")


_REVOKE = pytest.param(("revoke",), id="revoke")
_REVOKE_ALL = pytest.param(("revoke", "--all"), id="revoke-all")
_CLEANUP_ALL = pytest.param(("cleanup", "--all"), id="cleanup-all")
#: Every command that ends the approvals of this session.
_EACH_END = pytest.mark.parametrize(
    "how", [_REVOKE, _REVOKE_ALL, _CLEANUP_ALL, pytest.param(("cleanup", "--session", "s1"), id="session-end")]
)
#: How far the clock was off when an approval was ended.
_EACH_OFFSET = pytest.mark.parametrize(
    "offset",
    [
        pytest.param(-NOW, id="at-zero"),
        pytest.param(-100, id="behind"),
        pytest.param(0, id="right"),
        pytest.param(9000, id="ahead"),
    ],
)


class TestEndUnderClockChange:
    """An end holds and a new approval counts, whatever this computer's clock showed at either."""

    @_EACH_END
    @_EACH_OFFSET
    def test_ended_approval_never_counts_again(
        self, offset: int, how: tuple[str, ...], context: cli.Context, say: Callable, time_: FakeClock
    ) -> None:
        """The clock was wrong when the user took the approval back and is right again afterwards."""
        _approve(context, say)
        later = _value(say("quote", *_ARGV, "--command", "b"), "REQUEST")
        time_.at = NOW + offset
        say(*how)
        time_.at = NOW + 600

        quoted, launched = say("quote", *_ARGV, "--command", "b"), _launch(context, say, later)

        assert "NEXT=ask" in quoted
        assert _reason(quoted)
        assert "APPROVAL=missing" in launched
        assert _rented(context) == 0

    @pytest.mark.parametrize("how", [_REVOKE, _REVOKE_ALL, _CLEANUP_ALL])
    @_EACH_OFFSET
    def test_approval_of_earlier_version_never_counts_again(
        self, offset: int, how: tuple[str, ...], context: cli.Context, say: Callable, time_: FakeClock
    ) -> None:
        """A request of version 0.2.0 holds nothing but its time to tell which ends came after it."""
        path = context.base / "requests" / f"{_approve(context, say)}.json"
        stored = json.loads(path.read_text(encoding="utf-8"))
        stored.pop("session_marks", None)
        path.write_text(json.dumps(stored), encoding="utf-8")
        assert "APPROVAL=session" in say("quote", *_ARGV, "--command", "b")
        time_.at = NOW + offset
        say(*how)
        time_.at = NOW + 600

        assert "revoked" in _reason(say("quote", *_ARGV, "--command", "b"))

    @_EACH_END
    @pytest.mark.parametrize(
        ("ended_at", "asked_at"),
        [
            pytest.param(-100, -100, id="behind-and-not-moved"),
            pytest.param(-100, -90, id="still-behind"),
            pytest.param(-100, 600, id="behind-then-right"),
            pytest.param(0, 0, id="same-moment"),
            pytest.param(60, 600, id="right"),
            pytest.param(10**8, 600, id="ahead-then-right"),
        ],
    )
    def test_approval_given_after_end_holds(
        self,
        ended_at: int,
        asked_at: int,
        how: tuple[str, ...],
        context: cli.Context,
        say: Callable,
        time_: FakeClock,
    ) -> None:
        """The user approves again and later jobs start under the new question, until that is ended as well."""
        _approve(context, say)
        time_.at = NOW + ended_at
        say(*how)
        time_.at = NOW + asked_at
        assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")

        newer = _approve(context, say)

        assert "APPROVAL=session" in say("quote", *_ARGV, "--command", "b")
        assert json.loads(_value(say("status"), "SESSION_APPROVAL"))["request"] == newer
        say(*how)
        assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")

    def test_later_job_is_launched_after_new_approval(
        self, context: cli.Context, say: Callable, time_: FakeClock
    ) -> None:
        """A revocation under a clock that was behind stops no job of the approval given after it."""
        _approve(context, say)
        time_.at = NOW - 100
        say("revoke")
        newer = _approve(context, say)

        launched = _launch(context, say, _value(say("quote", *_ARGV, "--command", "b"), "REQUEST"))

        assert "APPROVAL=session" in launched
        assert ledger.load(context.base, _value(launched, "JOB"))["grant"] == newer

    @pytest.mark.parametrize(
        "damage",
        [
            pytest.param("{", id="half-written"),
            pytest.param("[]", id="no-object"),
            pytest.param('{"session_usd": 1, "session_until": 1e999}', id="endless"),
            pytest.param('{"session_usd": 1}', id="without-end"),
        ],
    )
    def test_damaged_request_does_not_stop_revocation(
        self, damage: str, context: cli.Context, say: Callable, time_: FakeClock
    ) -> None:
        """What one stored request holds never keeps the others from being ended."""
        _approve(context, say)
        broken = context.base / "requests" / "ab12.json"
        broken.write_text(damage, encoding="utf-8")
        time_.at = NOW - 100

        assert say("revoke") == ["SESSION_APPROVALS=ended providers=modal,runpod,vast sessions=s1"]
        broken.unlink()
        time_.at = NOW + 600
        assert "revoked" in _reason(say("quote", *_ARGV, "--command", "b"))

    @pytest.mark.parametrize(
        "marks",
        [
            pytest.param(7, id="number"),
            pytest.param([], id="none-of-three"),
            pytest.param([None], id="one-of-three"),
            pytest.param({"s1": None}, id="by-name"),
        ],
    )
    def test_changed_note_of_earlier_ends_approves_nothing(
        self, marks: object, context: cli.Context, say: Callable
    ) -> None:
        """What a request stored about the ends before it is of one form, or the request was changed."""
        path = context.base / "requests" / f"{_approve(context, say)}.json"
        path.write_text(
            json.dumps({**json.loads(path.read_text(encoding="utf-8")), "session_marks": marks}), encoding="utf-8"
        )

        assert "was changed" in _reason(say("quote", *_ARGV, "--command", "b"))


class TestTotal:
    """The total holds whatever runs at once and however jobs end."""

    def test_open_job_counts_its_worst_case_and_ended_one_its_time(
        self, context: cli.Context, say: Callable, granted: str, time_: FakeClock
    ) -> None:
        """What is left falls by the whole worst case at the launch and rises again once the machine is gone."""
        before = float(_value(say("quote", *_ARGV, "--command", "b"), "SESSION_LEFT_USD"))
        name = _value(_launch(context, say, _value(say("quote", *_ARGV, "--command", "b"), "REQUEST")), "JOB")
        during = float(_value(say("quote", *_ARGV, "--command", "c"), "SESSION_LEFT_USD"))
        time_.at += 60
        _end(context, say, name)
        after = float(_value(say("quote", *_ARGV, "--command", "c"), "SESSION_LEFT_USD"))

        assert before - during == pytest.approx(_WORST, abs=0.01)
        assert during < after < before

    def test_job_above_what_is_left_asks_and_is_not_launched(
        self, context: cli.Context, say: Callable, granted: str
    ) -> None:
        """A job that still runs holds its worst case, so the next one does not fit."""
        early = _value(say("quote", *_ARGV, "--command", "late"), "REQUEST")
        long = ["--provider", "modal", "--gpu", "T4", "--timeout", "3000", "--cap-usd", "1", "--command", "sleep 1"]
        _launch(context, say, _value(say("quote", *long), "REQUEST"))

        quoted, launched = say("quote", *_ARGV, "--command", "b"), say("launch", early)

        assert "NEXT=ask" in quoted
        assert "the session approval has left" in _reason(quoted)
        assert "APPROVAL=missing" in launched
        assert sum(call[0] == "run" for call in context.run.calls) == 2

    @pytest.mark.parametrize("end", ["none", "revoke", "cleanup", "late"])
    def test_leftover_launch_never_passes_total(
        self, end: str, context: cli.Context, say: Callable, time_: FakeClock
    ) -> None:
        """The question named one total for its own jobs and the later ones; ending the approval frees none of it."""
        two = say("quote", *_LONG, "--session-usd", "1.6", "--runs", "2", "--command", "a")
        request = _value(two, "REQUEST")
        _answer(context, request, "Approve agent session")
        _run_for(context, say, time_, request, 3500)
        _run_for(context, say, time_, _value(say("quote", *_LONG, "--command", "b"), "REQUEST"), 3500)
        if end == "late":
            time_.at = NOW + 24 * 3600 + 5
        elif end != "none":
            say(end, "--all")
            time_.at += 5
        before = _rented(context)

        assert "REFUSED=session-total" in _launch(context, say, request)
        assert _rented(context) == before

    def test_clock_moved_back_leaves_total_unknown(
        self, context: cli.Context, say: Callable, granted: str, time_: FakeClock
    ) -> None:
        """Jobs of a time before the quote would not be found, so none starts then."""
        time_.at -= 36000

        assert "clock" in _reason(say("quote", *_ARGV, "--command", "b"))

    def test_job_listed_again_after_its_end_still_counts(
        self, context: cli.Context, say: Callable, granted: str, time_: FakeClock
    ) -> None:
        """A machine that came back is removed again; its record keeps the approval and the price."""
        name = _value(_launch(context, say, _value(say("quote", *_ARGV, "--command", "b"), "REQUEST")), "JOB")
        time_.at += 300
        _end(context, say, name)
        before = _left(say)
        context.run.apps = [{"app_id": "ap-1", "description": name, "state": "ephemeral (detached)"}]
        time_.at += 1000

        assert any(line.startswith("SWEPT=") for line in say("sweep", "--provider", "modal"))
        assert _left(say) < before

    def test_job_listed_again_with_lost_history_leaves_total_unknown(self, context: cli.Context) -> None:
        """What it ran under cannot be read any more, and the new record says so."""
        name = _record(context, grant=7)
        assert lifecycle._stranger(context.base, FakeDriver(), name, None)["damaged"] == ["grant"]
        ledger.closed_path(context.base, name).write_text("{", encoding="utf-8")
        entry = lifecycle._stranger(context.base, FakeDriver(), name, None)
        ledger.save(context.base, {**entry, "provider": "modal"})

        assert ledger.load(context.base, name)["damaged"] == ["grant"]

    @pytest.mark.parametrize("lost", ["price_hour", "created_at", "ended_at"])
    def test_ended_job_without_its_numbers_leaves_total_unknown(
        self, lost: str, context: cli.Context, say: Callable, granted: str
    ) -> None:
        """It may have run far longer than its estimate."""
        fields = {"grant": granted, "worst_usd": 0.1, "price_hour": 1.0, "created_at": NOW, "ended_at": NOW + 7200}
        _record(context, **{key: value for key, value in fields.items() if key != lost})

        assert "not known" in _reason(say("quote", *_ARGV, "--command", "b"))

    def test_job_without_name_in_its_record_is_found_by_its_file(
        self, context: cli.Context, say: Callable, granted: str
    ) -> None:
        """Its cost counts, and the quote does not end in a crash."""
        before = _left(say)
        fields = {"grant": granted, "worst_usd": 0.1, "price_hour": 1.0, "created_at": NOW, "ended_at": NOW + 360}
        _record(context, name=None, **fields)

        assert before - _left(say) == pytest.approx(0.102, abs=0.002)

    @pytest.mark.parametrize(
        ("fields", "cost"),
        [
            pytest.param({"price_hour": 1.0, "created_at": NOW - 7200}, 2.04, id="open-past-its-estimate"),
            pytest.param({"price_hour": 1.0, "created_at": NOW + 60}, 0.5, id="clock-moved-back"),
            pytest.param({}, 0.5, id="open-without-price"),
            pytest.param({"worst_usd": None}, float("inf"), id="open-without-estimate"),
        ],
    )
    def test_open_job_counts_at_least_its_worst_case(self, fields: dict, cost: float) -> None:
        """What is not proven to have ended may cost more than was estimated, never less."""
        record = {key: value for key, value in {"worst_usd": 0.5, **fields}.items() if value is not None}

        assert grants._cost({**record, "closed": False}, NOW) == pytest.approx(cost)

    def test_job_that_ended_before_it_began_counts_its_worst_case(self) -> None:
        """Only a clock moved back meanwhile records that."""
        record = {"worst_usd": 0.5, "price_hour": 1.0, "created_at": NOW, "ended_at": NOW - 60, "closed": True}

        assert grants._cost(record, NOW) == 0.5

    def test_job_in_both_folders_counts_once_as_open(self, context: cli.Context, say: Callable, granted: str) -> None:
        """Another command was closing it while the records were read."""
        before = _left(say)
        fields = {"grant": granted, "worst_usd": 0.3, "price_hour": 1.0, "created_at": NOW, "running_at": NOW}
        _record(context, "open", **fields, state="running", id="ap-9")
        _record(context, "closed", **fields, state="done", ended_at=NOW + 36)

        assert before - _left(say) == pytest.approx(0.3, abs=0.002)

    def test_launch_is_judged_by_its_own_worst_case(
        self, context: cli.Context, say: Callable, granted: str, time_: FakeClock
    ) -> None:
        """Three runs were quoted within the total; the last one counts itself, not all three again."""
        request = _value(say("quote", *_ARGV, "--runs", "3", "--command", "b"), "REQUEST")

        launches = [_run_for(context, say, time_, request, 1000) for _ in range(3)]

        assert ["APPROVAL=session" in lines for lines in launches] == [True] * 3

    def test_machine_billed_above_approved_price_counts_at_its_own_rate(
        self, tmp_path: Path, time_: FakeClock, driver: FakeDriver, spec: object, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It is removed at once, and what it billed until then is known."""

        def verify(_self: object, _id: str, _spec: object) -> list[str]:
            time_.at += 36.5
            raise Overpriced("too dear", "REFUSED=price", rate=2.0)

        monkeypatch.setattr(type(driver), "verify", verify, raising=False)
        meta = {"grant": "g1", "worst_usd": 1.0, "price_hour": 1.0}
        with pytest.raises(Overpriced):
            lifecycle.launch(tmp_path, driver, spec, meta, time_.clock())
        record = json.loads(next((tmp_path / "closed").glob("*.json")).read_text(encoding="utf-8"))

        assert record["ended_at"] >= time_.at
        assert grants._cost({**record, "closed": True}, time_.at) >= 2.0 * 36.5 / 3600

    def test_every_run_of_quote_counts(self, say: Callable, granted: str) -> None:
        """Four launches that fit one by one, but not together, are asked for."""
        argv = [*_ARGV[:-1], "5", "--runs", "4", "--command", "b"]

        assert "the session approval has left" in _reason(say("quote", *argv))

    def test_two_launches_at_once_do_not_pass_total(
        self, context: cli.Context, say: Callable, granted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Another launch writes its record after this one was judged; this one sees it before it rents."""
        request = _value(say("quote", *_ARGV, "--command", "b"), "REQUEST")
        real, name = lifecycle.sweep, f"airig-{NOW + 5000}-abcdef"

        def slow(*args: object, **more: object) -> object:
            other = {"name": name, "provider": "modal", "state": "running", "id": "ap-9", "created_at": NOW}
            more_fields = {"grant": granted, "worst_usd": 0.9, "price_hour": 0.6, "running_at": NOW}
            ledger.save(context.base, {**other, **more_fields})
            return real(*args, **more)

        monkeypatch.setattr(lifecycle, "sweep", slow)
        rented = sum(call[0] == "run" for call in context.run.calls)
        launched = say("launch", request)

        assert {"REFUSED=session-total", "APPROVAL=kept"} <= set(launched)
        assert sum(call[0] == "run" for call in context.run.calls) == rented

    @pytest.mark.parametrize("damage", ["unreadable", "no-grant", "no-worst"])
    def test_record_nobody_can_read_leaves_total_unknown(
        self, damage: str, context: cli.Context, say: Callable, granted: str
    ) -> None:
        """What it spent cannot be told, so the user is asked."""
        path = context.base / "closed" / f"airig-{NOW + 5000}-abcdef.json"
        fields = {"no-grant": {"grant": 7}, "no-worst": {"grant": granted, "worst_usd": "x"}}.get(damage, {})
        record = {"name": path.stem, "provider": "modal", **fields}
        path.write_text("{" if damage == "unreadable" else json.dumps(record), encoding="utf-8")

        quoted = say("quote", *_ARGV, "--command", "b")

        assert "NEXT=ask" in quoted
        assert "not known" in _reason(quoted)

    def test_job_that_rented_nothing_costs_nothing(
        self, context: cli.Context, say: Callable, granted: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A launch refused before the create gives its part of the total back."""
        quoted = say("quote", *_ARGV, "--command", "b")
        with monkeypatch.context() as broken:
            broken.setattr(lifecycle, "MIN_CREATE_S", 10**6)
            assert "APPROVAL=kept" in say("launch", _value(quoted, "REQUEST"))

        again = say("quote", *_ARGV, "--command", "b")

        assert _value(again, "SESSION_LEFT_USD") == _value(quoted, "SESSION_LEFT_USD")

    @pytest.mark.parametrize("state", ["not-asked", "create-refused"])
    def test_time_before_refused_create_is_not_spent(
        self, state: str, context: cli.Context, say: Callable, granted: str
    ) -> None:
        """However long the checks took, no machine ran."""
        before = _value(say("quote", *_ARGV, "--command", "b"), "SESSION_LEFT_USD")
        times = {"created_at": NOW, "ended_at": NOW + 3000, "price_hour": 0.7, "worst_usd": 0.3}
        record = {"name": f"airig-{NOW + 5000}-abcdef", "provider": "modal", "state": state, "grant": granted, **times}
        ledger.write_json(ledger.closed_path(context.base, record["name"]), record)

        assert _value(say("quote", *_ARGV, "--command", "b"), "SESSION_LEFT_USD") == before

    def test_lost_note_about_approval_hides_no_removal(self, context: cli.Context) -> None:
        """A closed record whose grant cannot be read still proves its machine gone."""
        name = f"airig-{NOW + 5000}-abcdef"
        ledger.write_json(ledger.closed_path(context.base, name), {"name": name, "provider": "modal", "grant": 7})

        assert ledger.closed_record(context.base, name)["damaged"] == ["grant"]


class TestSeen:
    """The user can look at a session approval and end it."""

    def test_status_shows_total_and_left(self, context: cli.Context, say: Callable, granted: str) -> None:
        """One line for each that still stands."""
        shown = json.loads(_value(say("status"), "SESSION_APPROVAL"))

        assert (shown["provider"], shown["session"], shown["request"]) == ("modal", "s1", granted)
        assert shown["total_usd"] == 1
        assert 0 < shown["left_usd"] < 1
        assert shown["until"] == NOW + campaign.SESSION_S
        say("revoke", "--provider", "vast")
        assert any(line.startswith("SESSION_APPROVAL=") for line in say("status"))
        say("revoke", "--provider", "modal")
        assert not any(line.startswith("SESSION_APPROVAL=") for line in say("status"))

    def test_revoke_leaves_other_session_unless_all(self, context: cli.Context, say: Callable, granted: str) -> None:
        """Without --all only this session's approvals end; a shell of no session has to say --all."""
        context.environ = {"CLAUDE_CODE_SESSION_ID": "s2"}
        say("revoke")
        assert _value(say("status"), "SESSION_APPROVAL")
        context.environ = {}
        assert any(line.startswith("ERROR=no agent session id") for line in say("revoke"))
        assert _value(say("status"), "SESSION_APPROVAL")

        say("revoke", "--all")

        assert not any(line.startswith("SESSION_APPROVAL=") for line in say("status"))

    @mock.patch.object(cli, "_sweep_targets", autospec=True, return_value=[])
    def test_revocation_that_cannot_be_stored_is_named(
        self,
        sweep_targets: mock.Mock,
        context: cli.Context,
        say: Callable,
        granted: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The user must not take a full disk for the end of the approval."""

        def full(*_args: object) -> None:
            raise OSError("disk full")

        assert cli.run(["cleanup", "--all"], context) == 0
        monkeypatch.setattr(ledger, "mark_ended", full)

        assert any(line.startswith("WARN=the session approvals could not be ended") for line in say("revoke"))
        assert cli.run(["revoke"], context) == 3
        assert cli.run(["cleanup", "--all"], context) == 3

    def test_status_lists_only_what_stands(self, context: cli.Context, say: Callable) -> None:
        """An approval counts from the answer, before any launch, until the user says no; a mere quote is none."""
        request = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "a"), "REQUEST")
        quoted = say("status")
        _answer(context, request, "Approve agent session")
        given = say("status")
        _record(context, grant=7)
        unknown = say("status")
        _answer(context, request, "Decline")

        assert [any(line.startswith("SESSION_APPROVAL=") for line in lines) for lines in (quoted, given)] == [
            False,
            True,
        ]
        assert json.loads(_value(unknown, "SESSION_APPROVAL"))["left_usd"] is None
        assert not any(line.startswith("SESSION_APPROVAL=") for line in say("status"))

    def test_damaged_request_asks_and_is_named(self, context: cli.Context, say: Callable, granted: str) -> None:
        """It may hold newer terms, so no older approval is used past it."""
        (context.base / "requests" / "ab12.json").write_text("{", encoding="utf-8")

        assert "ab12" in _reason(say("quote", *_ARGV, "--command", "b"))
        assert any("ab12" in line and line.startswith("WARN=") for line in say("status"))

    def test_stored_request_alone_approves_nothing(self, context: cli.Context, say: Callable) -> None:
        """Everything on disk needs the user's answer in the transcript all the same."""
        say("quote", *_ARGV, "--session-usd", "1", "--command", "a")

        assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")


def test_codex_session_answer_covers_later_job(context: cli.Context, say: Callable) -> None:
    """A Codex thread gives and uses the approval by its own record, with the labels alone as options."""
    thread = "01912abc-56ab-7abc-8000-0123456789ab"
    context.environ = {"CODEX_THREAD_ID": thread}
    request = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "a"), "REQUEST")
    question = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    labels = [label for label, _ in approval.choices(True)]
    arguments = json.dumps({"questions": [{"title": question, "options": labels}]})
    tool = "request_user_input_async"
    call = {"type": "function_call", "name": tool, "call_id": "c1", "arguments": arguments}
    binding = json.dumps([tool, "c1", 0])
    reply = json.dumps([{"answer": "Approve agent session", "question": question, "questionItemId": binding}])
    tag = "send_user_message_question_reply"
    content = [{"type": "input_text", "text": f"<{tag}>{reply}</{tag}>"}]
    rows = [call, {"type": "message", "role": "user", "content": content}]
    rollout = context.home / ".codex" / "sessions" / f"rollout-{thread}.jsonl"
    rollout.parent.mkdir(parents=True)
    rollout.write_text(
        "".join(json.dumps({"type": "response_item", "payload": row}) + "\n" for row in rows), encoding="utf-8"
    )

    _end(context, say, _value(_launch(context, say, request), "JOB"))
    quoted = say("quote", *_ARGV, "--command", "b")

    assert {"APPROVAL=session", "NEXT=launch"} <= set(quoted)
    assert _value(say("status"), "SESSION_APPROVAL")
    launched = _launch(context, say, _value(quoted, "REQUEST"))
    assert "APPROVAL=session" in launched
    _end(context, say, _value(launched, "JOB"))
    # Codex asks without waiting: a job whose question is still open must not start on the session approval.
    waiting = _value(say("quote", *_ARGV, "--command", "c"), "REQUEST")
    text = (context.base / "requests" / f"{waiting}.question.txt").read_text(encoding="utf-8")
    pending = json.dumps({"questions": [{"title": text, "options": ["Approve", "Decline"]}]})
    with rollout.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps({"type": "response_item", "payload": {**call, "call_id": "c2", "arguments": pending}}) + "\n"
        )
    assert "APPROVAL=missing" in say("launch", waiting)
    assert "NEXT=launch" in say("quote", *_ARGV, "--command", "d")
    with rollout.open("a", encoding="utf-8") as handle:
        handle.write(f'{{"{tag}\n')
    assert "NEXT=ask" in say("quote", *_ARGV, "--command", "d")


def test_approval_revoked_during_hand_over_sends_nothing(
    context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user ends the session approval while the provider is asked where the machine runs."""
    warm_job = [*_ARGV[:5], "600", "--cap-usd", "1", "--keep-warm", "60", "--command", "a"]
    offer = _value(say("quote", *warm_job, "--session-usd", "1"), "REQUEST")
    _answer(context, offer, "Approve agent session")
    name = _value(say("launch", offer, "--wait-seconds", "0"), "JOB")
    context.run.output = f"{STARTED_LINE}AIRIG_EXIT=0 {name}.1\n"
    say("wait", name)
    lines = say("next", name, "--command", "b")
    real = warm._place

    def revoked(*args: object) -> str:
        grants.revoke(context.base, context.clock.now(), ["modal"], "s1")
        return real(*args)

    monkeypatch.setattr(warm, "_place", revoked)
    launched = say("launch", _value(lines, "REQUEST"), "--wait-seconds", "0")

    assert "NEXT=launch" in lines
    assert {"REFUSED=session-ended", "APPROVAL=kept"} <= set(launched)
    assert not ledger.load(context.base, name).get("handed")


_UNTRACKED = ["--upload", "src", "--include-untracked"]


def _project(context: cli.Context, data: str = "") -> Path:
    """Make a git project with one tracked file, and one git does not track when it has a content."""
    (context.checkout / "src").mkdir()
    (context.checkout / "src" / "a.py").write_text("a", encoding="utf-8")
    _git(context, "init", "-q")
    _git(context, "add", "src")
    found = context.checkout / "src" / "data.csv"
    if data:
        found.write_text(data, encoding="utf-8")
    return found


@pytest.mark.parametrize(("offer", "covers"), [((), False), (("--live-upload",), True)], ids=["frozen", "live"])
def test_live_upload_of_untracked_files_needs_live_approval(
    context: cli.Context, say: Callable, offer: tuple[str, ...], covers: bool
) -> None:
    """A file made after the quote would go at the launch, which only an approval for changing files allows."""
    _project(context)
    argv = [*_ARGV, "--session-usd", "1", *_UNTRACKED, *offer, "--command", "a"]
    _answer(context, _value(say("quote", *argv), "REQUEST"), "Approve agent session")

    lines = say("quote", *_ARGV, *_UNTRACKED, "--live-upload", "--command", "b")

    assert ("NEXT=launch" in lines) is covers


def test_earlier_version_of_untracked_file_asks_again(context: cli.Context, say: Callable, time_: FakeClock) -> None:
    """Version A was approved, then B: going back to A is a change since the last approval."""
    data = _project(context, "A")
    offer = _value(say("quote", *_ARGV, "--session-usd", "2", *_UNTRACKED, "--command", "a"), "REQUEST")
    _answer(context, offer, "Approve agent session")
    data.write_text("B", encoding="utf-8")
    second = _value(say("quote", *_ARGV, *_UNTRACKED, "--command", "b"), "REQUEST")
    _answer(context, second, "Approve", offers=False)
    _launch(context, say, second)
    time_.at += 5

    same = say("quote", *_ARGV, *_UNTRACKED, "--command", "c")
    data.write_text("A", encoding="utf-8")
    back = say("quote", *_ARGV, *_UNTRACKED, "--command", "c")

    assert ("NEXT=launch" in same, "NEXT=ask" in back) == (True, True)


@pytest.mark.parametrize("later", ["Decline", "Approve"])
def test_later_answer_to_older_offer_ends_approval(
    context: cli.Context, say: Callable, time_: FakeClock, later: str
) -> None:
    """Two offers stand open; the newer one is approved, and then the older one gets another answer."""
    first = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "a"), "REQUEST")
    time_.at += 5
    second = _value(say("quote", *_ARGV, "--session-usd", "2", "--command", "a"), "REQUEST")
    _answer(context, second, "Approve agent session")
    before = say("quote", *_ARGV, "--command", "b")
    _answer(context, first, later)

    assert "NEXT=launch" in before
    assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")


def test_approval_revoked_while_watchdog_starts_rents_nothing(
    context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watchdog may take a while, and the user can end the approval in that time."""
    _answer(
        context,
        _value(say("quote", *_ARGV, "--session-usd", "2", "--command", "a"), "REQUEST"),
        "Approve agent session",
    )
    request = _value(say("quote", *_ARGV, "--command", "b"), "REQUEST")
    real = cli._watch

    def revoked(*args: object) -> None:
        real(*args)
        grants.revoke(context.base, context.clock.now(), ["modal"], "s1")

    monkeypatch.setattr(cli, "_watch", revoked)

    launched = _launch(context, say, request)

    assert "REFUSED=session-ended" in launched
    assert not any(line.startswith("RUNTIME=") for line in launched)


def test_approval_revoked_before_second_sending_sends_nothing(
    context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first sending got no answer; once the approval has ended the experiment is not sent again."""
    warm_job = [*_ARGV[:5], "600", "--cap-usd", "1", "--keep-warm", "60", "--command", "a"]
    offer = _value(say("quote", *warm_job, "--session-usd", "1"), "REQUEST")
    _answer(context, offer, "Approve agent session")
    name = _value(say("launch", offer, "--wait-seconds", "0"), "JOB")
    context.run.output = f"{STARTED_LINE}AIRIG_EXIT=0 {name}.1\n"
    say("wait", name)
    request = _value(say("next", name, "--command", "b"), "REQUEST")
    context.run.status = 1
    say("launch", request, "--wait-seconds", "0")
    context.run.status, sent = 0, len(context.run.taken)
    real = warm._place

    def revoked(*args: object) -> str:
        grants.revoke(context.base, context.clock.now(), ["modal"], "s1")
        return real(*args)

    monkeypatch.setattr(warm, "_place", revoked)

    assert "APPROVAL=used" in say("launch", request, "--wait-seconds", "0")
    assert len(context.run.taken) == sent


@pytest.mark.parametrize("how", ["old", "revoked"])
def test_later_no_counts_whatever_became_of_its_question(
    context: cli.Context, say: Callable, time_: FakeClock, how: str
) -> None:
    """The older offer has run out or was revoked; the no given to it still came after the approval."""
    first = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "a"), "REQUEST")
    if how == "revoked":
        say("revoke")
    time_.at += 3600
    second = _value(say("quote", *_ARGV, "--session-usd", "2", "--command", "a"), "REQUEST")
    _answer(context, second, "Approve agent session")
    _answer(context, first, "Decline")
    if how == "old":
        time_.at += 23 * 3600 + 60

    assert "NEXT=ask" in say("quote", *_ARGV, "--command", "b")


@pytest.mark.parametrize("ends", ["revoked", "declined"])
def test_approval_ended_right_before_create_rents_nothing(
    context: cli.Context, say: Callable, time_: FakeClock, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    """The user ends the approval while the provider's scope is read, the last thing before the create."""
    older = _value(say("quote", *_ARGV, "--session-usd", "1", "--command", "z"), "REQUEST")
    time_.at += 5
    offer = _value(say("quote", *_ARGV, "--session-usd", "2", "--command", "a"), "REQUEST")
    _answer(context, offer, "Approve agent session")
    request = _value(say("quote", *_ARGV, "--command", "b"), "REQUEST")
    real, done = lifecycle.scoped, []

    def late(*args: object) -> object:
        if not done:
            done.append(1)
            if ends == "revoked":
                grants.revoke(context.base, context.clock.now(), ["modal"], "s1")
            else:
                _answer(context, older, "Decline")
        return real(*args)

    monkeypatch.setattr(lifecycle, "scoped", late)
    before = _rented(context)

    launched = _launch(context, say, request)

    assert done
    assert {"REFUSED=session-ended", "APPROVAL=kept"} <= set(launched)
    assert _rented(context) == before


def test_approval_ended_while_experiment_is_noted_sends_nothing(
    context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record is written between the last check and the sending, so the approval is asked once more after it."""
    warm_job = [*_ARGV[:5], "600", "--cap-usd", "1", "--keep-warm", "60", "--command", "a"]
    offer = _value(say("quote", *warm_job, "--session-usd", "1"), "REQUEST")
    _answer(context, offer, "Approve agent session")
    name = _value(say("launch", offer, "--wait-seconds", "0"), "JOB")
    context.run.output = f"{STARTED_LINE}AIRIG_EXIT=0 {name}.1\n"
    say("wait", name)
    request = _value(say("next", name, "--command", "b"), "REQUEST")
    real = ledger.save

    def late(base: Path, entry: dict) -> None:
        real(base, entry)
        if entry.get("handed"):
            grants.revoke(context.base, context.clock.now(), ["modal"], "s1")

    monkeypatch.setattr(ledger, "save", late)

    launched = say("launch", request, "--wait-seconds", "0")

    assert {"REFUSED=session-ended", "APPROVAL=kept"} <= set(launched)
    assert not ledger.load(context.base, name).get("handed")
    assert not context.run.taken


@pytest.mark.parametrize(
    ("more", "says", "not_said"),
    [
        pytest.param([], "new or changed tracked files", "new or changed files", id="tracked-only"),
        pytest.param(_UNTRACKED[2:], "untracked scripts and changes", "new or changed files", id="frozen"),
        pytest.param([*_UNTRACKED[2:], "--live-upload"], "new or changed files", "and changes", id="live"),
    ],
)
def test_question_says_which_later_files_go_unasked(
    context: cli.Context, say: Callable, more: list[str], says: str, not_said: str
) -> None:
    """What the user reads about later uploads is what the code then does."""
    _project(context, "A")
    argv = [*_ARGV, "--session-usd", "1", "--upload", "src", *more, "--command", "a"]
    request = _value(say("quote", *argv), "REQUEST")
    question = campaign.question_path(context.base, request).read_text(encoding="utf-8")

    assert says in question
    assert not_said not in question


@pytest.mark.parametrize(
    ("variable", "value", "file", "refused"),
    [
        pytest.param(
            "DATABASE_URL", "postgres://postgres:postgres@localhost/app", "postgres_setup.md", False, id="word"
        ),
        pytest.param("MAX_THINKING_TOKENS", "200000", "results_200000.json", False, id="number"),
        pytest.param("HF_TOKEN", "hf_madeup1value", "hf_madeup1value.txt", True, id="token"),
        pytest.param("HF_TOKEN", "hf_madeup1value", "hf_madeup1value.pem", True, id="token-in-refusal"),
    ],
)
def test_only_name_like_token_stops_upload(
    context: cli.Context, say: Callable, variable: str, value: str, file: str, refused: bool
) -> None:
    """An ordinary word in a file name gives nothing away; a token there is neither shown nor sent."""
    _project(context)
    (context.checkout / "src" / file).write_text("x", encoding="utf-8")
    _git(context, "add", "src")
    context.environ = {**context.environ, variable: value}

    lines = say("quote", *_ARGV, "--upload", "src", "--command", "a")

    assert ("REFUSED=secret-in-command" in lines) is refused
    assert refused is not any(line.startswith("REQUEST=") for line in lines)
    assert not (refused and any(value in line for line in lines))


def test_launch_is_given_back_while_another_one_reads_its_marker(
    context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows deletes no file another process holds open, and that takes only an instant."""
    request = _value(say("quote", *_ARGV, "--command", "a"), "REQUEST")
    stored, _ = campaign.load(context.base, request, context.checkout)
    number, _ = campaign.claim(context.base, stored)
    real, tries = Path.unlink, []

    def busy(path: Path, missing_ok: bool = False) -> None:
        if ".used-" in path.name and len(tries) < 3:
            tries.append(1)
            raise PermissionError(13, "in use")
        real(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", busy)

    assert campaign.release(context.base, stored, number)
    assert campaign.unused(context.base, stored) == 1
