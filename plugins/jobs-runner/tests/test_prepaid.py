"""On a prepaid provider the balance is the limit: nothing is estimated, and what a job used is read, not worked out."""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import subprocess
import tarfile
import types
from collections.abc import Callable
from pathlib import Path

import pytest
from _jobs import approval, campaign, cli, files, ledger, lifecycle, scripts, transfer, visibility
from _jobs.model import deadline_of
from _jobs_fakes import FakeClock

_QUOTE = ("quote", "--provider", "runpod", "--gpu", "g", "--timeout", "600")
_CARD = {
    "gpuId": "g",
    "communityCloud": True,
    "communityPricePerHr": 0.3,
    "available": True,
    "stockStatus": "High",
    "memoryInGb": 24,
}


class _Runpod:
    """Scripted RunPod client: one card, a balance that falls when a pod is deleted, and a job that ends at once."""

    def __init__(self) -> None:
        self.balance: object = 5.0
        self.pods: list[dict[str, object]] = []
        self.created = 0
        self.ends = True

    def __call__(self, argv, timeout, env):
        """Answer one client call."""
        words = list(argv[1:])
        if words[0] == "user":
            return 0, json.dumps({"id": "u1", "clientBalance": self.balance}), ""
        if words[:2] == ["gpu", "list"]:
            return 0, json.dumps([_CARD]), ""
        if words[:2] == ["pod", "create"]:
            self.created += 1
            self.pods = [{"id": "p1", "name": words[words.index("--name") + 1], "costPerHr": 0.3}]
            return 0, json.dumps({"id": "p1"}), ""
        if words[:2] == ["pod", "get"]:
            return 0, json.dumps(self.pods[0]), ""
        if words[:2] == ["pod", "list"]:
            return 0, json.dumps(self.pods), ""
        if words[:2] == ["pod", "logs"]:
            name = self.pods[0]["name"]
            said = [f"AIRIG_STARTED {name}", *([f"AIRIG_EXIT=0 {name}"] if self.ends else [])]
            return 0, "\n".join(json.dumps({"source": "container", "line": line}) for line in said), ""
        if words[:2] == ["pod", "delete"]:
            self.pods, self.balance = [], 4.75
        return 0, "", ""


@pytest.fixture
def context(tmp_path: Path, time_: FakeClock) -> cli.Context:
    """Give a git checkout with a session transcript, the scripted client and a project proven public."""
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "p").mkdir(parents=True)
    (home / ".claude" / "projects" / "p" / "s1.jsonl").write_text("", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "draft.py").write_text("print(1)\n", encoding="utf-8", newline="\n")
    subprocess.run(["git", "-C", str(work), "init", "-q"], check=True, timeout=60)

    def started(argv: list[str], _cwd: Path, _log: Path) -> None:
        ready = lifecycle.heartbeat_path(found.base, argv[argv.index("expire") + 1])
        ready.parent.mkdir(parents=True, exist_ok=True)
        ready.touch()

    found = cli.Context(
        cwd=work,
        environ={"CLAUDE_CODE_SESSION_ID": "s1"},
        home=home,
        run=_Runpod(),
        clock=time_.clock(),
        spawn=started,
        public=lambda _checkout: True,
    )
    return found


@pytest.fixture
def say(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> Callable[..., tuple[int, list[str]]]:
    """Run one command and return its status and lines."""

    def run(*argv: str) -> tuple[int, list[str]]:
        capsys.readouterr()
        status = cli.run(list(argv), context)
        return status, capsys.readouterr().out.splitlines()

    return run


def _value(lines: list[str], key: str) -> str:
    return next(line.partition("=")[2] for line in lines if line.startswith(f"{key}="))


def _question(context: cli.Context, lines: list[str]) -> str:
    path = context.base / "requests" / f"{_value(lines, 'REQUEST')}.question.txt"
    return path.read_text(encoding="utf-8")


def _answer(context: cli.Context, lines: list[str], answer: str, offers: bool = False) -> None:
    """Record the user's answer to the question of a quote."""
    question = _question(context, lines)
    options = [{"label": label, "description": note} for label, note in approval.choices(offers)]
    ask = {"question": question, "header": "jobs-run", "multiSelect": False, "options": options}
    transcript = context.home / ".claude" / "projects" / "p" / "s1.jsonl"
    call = f"t{len(transcript.read_text(encoding='utf-8').splitlines())}"
    use = {"type": "tool_use", "id": call, "name": "AskUserQuestion", "input": {"questions": [ask]}}
    told = {"type": "tool_result", "tool_use_id": call}
    rows = [
        {"type": "assistant", "message": {"content": [use]}},
        {"type": "user", "message": {"content": [told]}, "toolUseResult": {"answers": {question: answer}}},
    ]
    with transcript.open("a", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(row) + "\n" for row in rows))


def test_quote_names_balance_and_price_without_estimate(context: cli.Context, say: Callable) -> None:
    """The user approves a price and a balance, never a worked-out cost."""
    status, lines = say(*_QUOTE, "--command", "a")

    question = _question(context, lines)
    assert status == 0
    assert "BALANCE_USD=5.00" in lines
    assert not any(line.startswith("WORST_USD=") for line in lines)
    assert "prepaid balance 5.00 USD" in question
    assert "0.300 USD/h" in question
    assert "worst case" not in question


@pytest.mark.parametrize(
    "option", [pytest.param(["--cap-usd", "1"], id="cap"), pytest.param(["--session-usd", "9"], id="session-total")]
)
def test_prepaid_quote_takes_no_total(say: Callable, option: list[str]) -> None:
    """A total would need an estimate to be held against, so it is refused instead of ignored."""
    status, lines = say(*_QUOTE, *option, "--command", "a")

    assert status == 2
    assert "REFUSED=cap" in lines


def test_modal_quote_still_needs_cap(say: Callable) -> None:
    """Modal bills afterwards, so nothing but the cap limits it."""
    status, lines = say("quote", "--provider", "modal", "--gpu", "T4", "--timeout", "60", "--command", "a")

    assert status == 2
    assert "REFUSED=cap" in lines


@pytest.mark.parametrize(
    "balance", [pytest.param(0, id="none"), pytest.param(-1.5, id="overdrawn"), pytest.param(None, id="unread")]
)
def test_quote_and_launch_need_known_credit(context: cli.Context, say: Callable, balance: object) -> None:
    """Without a balance above zero nothing would limit the spending, at the quote and again at the launch."""
    _, quoted = say(*_QUOTE, "--command", "a")
    _answer(context, quoted, "Approve")
    context.run.balance = balance

    again, refused = say(*_QUOTE, "--command", "a")
    launched, lines = say("launch", _value(quoted, "REQUEST"))

    assert (again, launched, context.run.created) == (2, 2, 0)
    assert "REFUSED=balance" in refused
    assert "REFUSED=balance" in lines


def test_ended_job_shows_balance_before_and_after(context: cli.Context, say: Callable) -> None:
    """What a job used is what the provider's balance says once the machine is gone."""
    _, quoted = say(*_QUOTE, "--command", "a")
    _answer(context, quoted, "Approve")

    status, lines = say("launch", _value(quoted, "REQUEST"))

    assert status == 0
    assert lines[-4:] == ["RELEASE=verified", "BALANCE_BEFORE=5.00", "BALANCE_AFTER=4.75", "BALANCE_CHANGE=-0.25"]


def test_running_job_shows_balance_now(context: cli.Context, say: Callable) -> None:
    """While a job runs the account is read again; no spending is worked out from its price."""
    context.run.ends = False
    _, quoted = say(*_QUOTE, "--command", "a")
    _answer(context, quoted, "Approve")

    _, lines = say("launch", _value(quoted, "REQUEST"), "--wait-seconds", "0")

    assert "BALANCE_USD=5.00" in lines
    assert not any(line.startswith("SPENT_USD") for line in lines)


def test_session_approval_starts_later_job_without_total(context: cli.Context, say: Callable) -> None:
    """On a prepaid provider the session approval names no total, and a later job needs no question."""
    _, quoted = say(*_QUOTE, "--session", "--command", "a")
    _answer(context, quoted, "Approve agent session", offers=True)

    _, later = say(*_QUOTE, "--command", "b")
    status, _ = say("launch", _value(later, "REQUEST"))
    _, state = say("status")

    assert "limited only by the balance" in _question(context, quoted)
    assert "NEXT=launch" in later
    assert (status, context.run.created) == (0, 1)
    assert json.loads(_value(state, "SESSION_APPROVAL"))["total_usd"] is None


def test_balance_changed_on_disk_voids_approval(context: cli.Context, say: Callable) -> None:
    """A stored request that shows another balance is another question than the one answered."""
    _, quoted = say(*_QUOTE, "--command", "a")
    _answer(context, quoted, "Approve")
    path = context.base / "requests" / f"{_value(quoted, 'REQUEST')}.json"
    ledger.write_json(path, {**ledger.read_json(path), "balance": 900.0})

    status, lines = say("launch", _value(quoted, "REQUEST"))

    assert (status, context.run.created) == (2, 0)
    assert "APPROVAL=changed" in lines


class TestCopiedFiles:
    """Files too large for a launch are copied to the machine, and the question says what that means."""

    _UPLOAD = (*_QUOTE, "--data", "data", "--fetch", "out", "--command", "ls data")

    @pytest.fixture(autouse=True)
    def _large(self, context: cli.Context, monkeypatch: pytest.MonkeyPatch) -> None:
        """Give a dataset git ignores that no start command holds, and a card in both clouds."""
        (context.cwd / "data").mkdir()
        (context.cwd / "data" / "a.bin").write_bytes(os.urandom(60_000))
        (context.cwd / ".gitignore").write_text("data/\n", encoding="utf-8")
        monkeypatch.setitem(_CARD, "secureCloud", True)
        monkeypatch.setitem(_CARD, "securePricePerHr", 0.45)

    def test_question_names_route_time_and_place(self, context: cli.Context, say: Callable) -> None:
        """The time the copies add is billed, so it is in the question beside the cloud and the ignored path."""
        status, lines = say(*self._UPLOAD)

        question = _question(context, lines)
        assert status == 0
        assert "FILES_BY=ssh" in lines
        assert _value(lines, "USD_PER_HOUR") == "0.450"
        for part in ("secure cloud", "up to 360 s to send", "2400 s to bring back", "one open port"):
            assert part in question
        assert '"data" (git-ignored too)' in question
        assert "PRIVATE" not in question
        # RunPod does not say whether it charges a card by itself, so its balance is not called a hard limit.
        assert "is the limit unless auto top-up is on" in question

    def test_launch_adds_copy_time_and_keeps_key_here(self, context: cli.Context, say: Callable) -> None:
        """The deadline holds both copies, the pod gets the public key only, and the files wait beside it."""
        _, lines = say(*self._UPLOAD)
        _answer(context, lines, "Approve")
        context.run.ends = False

        status, launched = say("launch", _value(lines, "REQUEST"), "--wait-seconds", "0")

        name = _value(launched, "JOB")
        place = transfer.folder(context.base, name)
        assert status == 0
        assert deadline_of(name) == int(context.clock.now()) + 600 + 600 + 360 + 2400
        assert "TRANSFER=waiting" in launched
        assert (place / "upload.tgz").is_file()
        assert ledger.load(context.base, name)["copied"] is True
        say("stop", name)
        assert not place.exists()

    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param("there are no longer any instances available", id="none-left"),
            # Word for word what RunPod answered on 2026-12-29.
            pytest.param(
                '{"error":"failed to create pod: This machine does not have the resources to deploy your pod. '
                'Please try a different machine","code":"bad_request","status":400}',
                id="machine-full",
            ),
        ],
    )
    def test_refused_create_leaves_no_key(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch, reply: str
    ) -> None:
        """A launch that rented nothing gives its approval back, keeps nothing of the job and can be tried again."""
        _, lines = say(*self._UPLOAD)
        _answer(context, lines, "Approve")
        with_room = context.run

        def full(argv, timeout, env):
            if list(argv[1:3]) == ["pod", "create"]:
                return 1, "", reply
            return with_room(argv, timeout, env)

        monkeypatch.setattr(context, "run", full)
        status, launched = say("launch", _value(lines, "REQUEST"))

        assert status == 2
        assert {"CAUSE=capacity", "APPROVAL=kept", "RELEASE=none-held"} <= set(launched)
        assert not list((context.base / "transfers").iterdir())
        assert say("status")[1][0] == "OPEN_COUNT=0"

        with_room.ends = False
        monkeypatch.setattr(context, "run", with_room)
        status, launched = say("launch", _value(lines, "REQUEST"), "--wait-seconds", "0")

        assert status == 0
        assert "TRANSFER=waiting" in launched

    def test_private_files_go_only_when_question_says_so(self, context: cli.Context, say: Callable) -> None:
        """Without the option nothing leaves; with it the user reads where the files go and who could read them."""
        context.public = lambda _checkout: False

        refused, _ = say(*self._UPLOAD)
        allowed, lines = say(*self._UPLOAD, "--allow-private")

        assert (refused, allowed) == (2, 0)
        assert "PRIVATE FILES go to runpod, secure cloud: whoever runs that machine could read them" in _question(
            context, lines
        )

    @pytest.mark.parametrize(
        ("shown", "large", "private", "then"),
        [
            pytest.param(True, True, False, "launch", id="ssh-shown"),
            pytest.param(True, True, True, "ask", id="private-files"),
            pytest.param(False, True, False, "ask", id="ssh-not-shown"),
            pytest.param(False, False, False, "launch", id="small-files"),
        ],
    )
    def test_session_covers_ssh_only_when_shown(
        self,
        context: cli.Context,
        say: Callable,
        monkeypatch: pytest.MonkeyPatch,
        shown: bool,
        large: bool,
        private: bool,
        then: str,
    ) -> None:
        """A session starts later jobs of the kind its question showed; private files ask every time."""
        # The folders of a test have far longer names than a checkout.
        monkeypatch.setattr(campaign, "MAX_QUESTION", 1650)
        data = context.cwd / "data" / "a.bin"
        whole = data.read_bytes()
        data.write_bytes(whole if shown else b"2")
        _, lines = say(*self._UPLOAD, "--session")
        _answer(context, lines, approval.SESSION_OPTION, offers=True)
        data.write_bytes(whole if large else b"2")

        _, later = say(*self._UPLOAD, *(["--allow-private"] if private else []))

        assert f"NEXT={then}" in later

    @pytest.mark.parametrize(
        ("shown", "then"), [pytest.param("public", "ask", id="public"), pytest.param("word", "launch", id="same-word")]
    )
    def test_session_covers_unproven_project_only_when_said(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch, shown: str, then: str
    ) -> None:
        """The agent's flag for the user's word starts nothing under an approval whose question did not carry it."""
        monkeypatch.setattr(campaign, "MAX_QUESTION", 1750)
        context.public = lambda _checkout: shown == "public"
        _, lines = say(*self._UPLOAD, "--session", *(["--not-private"] if shown == "word" else []))
        assert ("NOT PROVEN PUBLIC" in _question(context, lines)) is (shown == "word")
        _answer(context, lines, approval.SESSION_OPTION, offers=True)
        context.public = lambda _checkout: False

        _, later = say(*self._UPLOAD, "--not-private")

        assert f"NEXT={then}" in later
        assert "NOT PROVEN PUBLIC" in _question(context, later)

    def test_session_covers_only_unproven_repository_it_named(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The user's word about one repository says nothing about another that appears later."""
        monkeypatch.setattr(campaign, "MAX_QUESTION", 1750)
        context.public = lambda place: place.resolve() == context.cwd.resolve()
        (context.cwd / "data" / "one" / ".git").mkdir(parents=True)
        _, lines = say(*self._UPLOAD, "--session", "--not-private")
        assert 'NOT PROVEN PUBLIC ("data/one")' in _question(context, lines)
        _answer(context, lines, approval.SESSION_OPTION, offers=True)

        _, same = say(*self._UPLOAD, "--not-private")
        (context.cwd / "data" / "two" / ".git").mkdir(parents=True)
        _, other = say(*self._UPLOAD, "--not-private")

        assert "NEXT=launch" in same
        assert "NEXT=ask" in other

    def test_question_names_unproven_project_beside_repositories(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The user reads every name there is room for, and an approval covers them."""
        monkeypatch.setattr(campaign, "MAX_QUESTION", 1750)
        context.public = lambda _place: False
        for name in ("one", "three", "two"):
            (context.cwd / "data" / name / ".git").mkdir(parents=True)
        _, lines = say(*self._UPLOAD, "--session", "--not-private")
        _answer(context, lines, approval.SESSION_OPTION, offers=True)

        _, again = say(*self._UPLOAD, "--not-private")

        assert 'NOT PROVEN PUBLIC (this project, "data/one", "data/three", "data/two")' in _question(context, lines)
        assert not any(line.startswith("NOT_PROVEN=") for line in lines)
        assert "NEXT=launch" in again

    def test_repositories_without_room_are_listed_by_quote(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """What the question only counts is printed whole beside it, and no approval covers it."""
        monkeypatch.setattr(campaign, "MAX_QUESTION", 1750)
        context.public = lambda _place: False
        names = [f"{number:02}-{'x' * 60}" for number in range(12)]
        for name in names:
            (context.cwd / "data" / name / ".git").mkdir(parents=True)
        _, lines = say(*self._UPLOAD, "--session", "--not-private")
        _answer(context, lines, approval.SESSION_OPTION, offers=True)

        _, again = say(*self._UPLOAD, "--not-private")

        question = _question(context, lines)
        assert len(question) <= 1750
        assert " more): sent on your word" in question
        assert f'"data/{names[1]}"' in question
        assert [line for line in lines if line.startswith("NOT_PROVEN=")] == [
            f"NOT_PROVEN={item}" for item in (".", *(f"data/{name}" for name in names))
        ]
        assert "NEXT=ask" in again

    def test_file_with_credential_name_asks_every_time(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The question names the file, and no session approval lets a job with one start unasked."""
        monkeypatch.setattr(campaign, "MAX_QUESTION", 1750)
        (context.cwd / "data" / "auth.json").write_text('{"login": "Log in"}', encoding="utf-8")
        _, lines = say(*self._UPLOAD, "--session", "--allow-file", "data/auth.json")
        _answer(context, lines, approval.SESSION_OPTION, offers=True)

        _, again = say(*self._UPLOAD, "--allow-file", "data/auth.json")
        _, without = say(*self._UPLOAD)

        assert 'hold no secret: "data/auth.json"' in _question(context, lines)
        assert "NEXT=ask" in again
        assert "NEXT=launch" in without

    def test_name_of_allowed_file_is_never_cut(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The end of a long path is the file's name, which is what the user has to judge."""
        monkeypatch.setattr(campaign, "MAX_QUESTION", 1750)
        path = "data/packages/customer-portal/frontend/src/locales/english/auth.json"
        (context.cwd / path).parent.mkdir(parents=True)
        (context.cwd / path).write_text("{}", encoding="utf-8")

        _, lines = say(*self._UPLOAD, "--allow-file", path)

        assert f'hold no secret: "{path}"' in _question(context, lines)

    def test_allow_file_needs_files_to_send(self, say: Callable) -> None:
        """A question must not speak of a file when nothing is sent."""
        status, lines = say(*_QUOTE, "--command", "a", "--allow-file", "data/auth.json")

        assert status == 2
        assert "--allow-file needs --upload or --data" in "\n".join(lines)

    def test_private_files_ask_no_host(self, context: cli.Context, say: Callable) -> None:
        """Nothing hangs on whether a project is public once its files go as private ones."""
        asked = []
        context.public = lambda place: asked.append(place) or False

        say(*self._UPLOAD, "--allow-private")

        assert asked == []

    def test_live_upload_is_for_modal_only(self, say: Callable) -> None:
        """What goes to another party's machine is judged when it is quoted, so it cannot change afterwards."""
        status, lines = say(*self._UPLOAD, "--live-upload")

        assert status == 2
        assert "REFUSED=live-upload" in lines

    def test_session_covers_folder_below_shown_data(
        self, context: cli.Context, say: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """What lies below an approved --data path was part of the question; a folder beside it was not."""
        monkeypatch.setattr(campaign, "MAX_QUESTION", 1750)
        for name in ("data/sub", "other"):
            (context.cwd / name).mkdir()
            (context.cwd / name / "b.bin").write_bytes(b"1")
        _, lines = say(*self._UPLOAD, "--session")
        _answer(context, lines, approval.SESSION_OPTION, offers=True)

        _, below = say(*_QUOTE, "--data", "data/sub", "--command", "ls")
        _, beside = say(*_QUOTE, "--data", "other", "--command", "ls")

        assert "NEXT=launch" in below
        assert "NEXT=ask" in beside

    def test_repository_inside_data_is_judged_by_itself(self, context: cli.Context, say: Callable) -> None:
        """A public project proves nothing about a private repository somebody cloned into it."""
        (context.cwd / "data" / "inner" / ".git").mkdir(parents=True)
        (context.cwd / "data" / "inner" / "x").write_bytes(b"1")
        context.public = lambda place: place == context.checkout

        refused, lines = say(*self._UPLOAD)

        assert refused == 2
        assert "REFUSED=private" in lines

    def test_upload_launched_this_week_is_kept(self, context: cli.Context, say: Callable) -> None:
        """An approval with launches left still needs its files, however old the quote is."""
        _, first = say(*self._UPLOAD, "--runs", "2")
        _answer(context, first, "Approve")
        context.run.ends = False
        say("launch", _value(first, "REQUEST"), "--wait-seconds", "0")
        kept = context.base / "requests" / f"{_value(first, 'REQUEST')}.upload.tgz"
        os.utime(kept, (1, 1))

        say(*self._UPLOAD)
        after_launch = kept.is_file()
        for mark in kept.parent.glob(f"{_value(first, 'REQUEST')}.used-*"):
            os.utime(mark, (1, 1))
        say(*self._UPLOAD)

        assert (after_launch, kept.is_file()) == (True, False)

    def test_old_upload_nobody_launched_is_dropped(self, context: cli.Context, say: Callable) -> None:
        """Files of a request left alone for a week make room at the next quote; a fresh one keeps its files."""
        _, first = say(*self._UPLOAD)
        _, second = say(*self._UPLOAD)
        folder = context.base / "requests"
        old, fresh = (folder / f"{_value(lines, 'REQUEST')}.upload.tgz" for lines in (first, second))
        os.utime(old, (1, 1))

        say(*self._UPLOAD)

        assert (old.exists(), fresh.exists()) == (False, True)

    def test_large_results_alone_are_copied(self, context: cli.Context, say: Callable) -> None:
        """A job that sends nothing can still bring back more than a log holds."""
        status, lines = say(*_QUOTE, "--fetch", "out", "--large-results", "--command", "make out")

        question = _question(context, lines)
        assert status == 0
        assert "to bring back" in question
        assert "to send files" not in question


class TestFiles:
    """Local files go to another party's machine from a public project, or on the user's word."""

    _UPLOAD = (*_QUOTE, "--upload", "draft.py", "--include-untracked", "--command", "python draft.py")

    def test_uncommitted_file_of_public_project_is_sent(self, context: cli.Context, say: Callable) -> None:
        """A draft git does not track is no secret; the question still names it and where it goes."""
        status, lines = say(*self._UPLOAD)

        question = _question(context, lines)
        assert status == 0
        assert "draft.py" in question
        assert "a machine of another party" in question

    @pytest.mark.parametrize("name", sorted(scripts.TEMPLATES))
    def test_template_can_be_quoted_as_it_says(self, context: cli.Context, say: Callable, name: str) -> None:
        """A script made from a template gets a question when it is uploaded and run by a short command."""
        (context.cwd / "job.sh").write_text(scripts.template(name), encoding="utf-8", newline="\n")

        status, _ = say(
            *_QUOTE, "--upload", "job.sh", "--include-untracked", "--command", "bash job.sh", "--fetch", "results"
        )

        assert status == 0

    def test_unproven_project_needs_word_of_user(self, context: cli.Context, say: Callable) -> None:
        """Nothing leaves a project that is not proven public until the user says that it may."""
        context.public = lambda _checkout: False

        refused, lines = say(*self._UPLOAD)
        allowed, _ = say(*self._UPLOAD, "--not-private")

        assert (refused, allowed) == (2, 0)
        assert "REFUSED=private" in lines

    def test_credential_file_is_never_sent(self, context: cli.Context, say: Callable) -> None:
        """The user's word about the other files does not open a key file."""
        (context.cwd / "key.pem").write_text("x\n", encoding="utf-8")

        status, lines = say(*_QUOTE, "--upload", "key.pem", "--include-untracked", "--not-private", "--command", "a")

        assert status == 2
        assert "REFUSED=credential" in lines

    def test_large_files_need_machine_reached_from_outside(self, context: cli.Context, say: Callable) -> None:
        """A card without a machine that files can be copied to is refused before the user is asked."""
        rows = [f"{number * 7919 % 100003}:{number**3 % 99991}" for number in range(12000)]
        (context.cwd / "draft.py").write_text("\n".join(rows), encoding="utf-8")

        status, lines = say(*self._UPLOAD)

        assert status == 2
        assert "CAUSE=price-unknown" in lines
        assert not list((context.base / "requests").glob("*"))


@pytest.mark.parametrize(
    "remote", [pytest.param(None, id="no-remote"), pytest.param("../elsewhere", id="local-folder")]
)
def test_project_without_public_host_is_not_public(tmp_path: Path, remote: str | None) -> None:
    """Nothing is asked of the network, and nothing is proven."""
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True, timeout=60)
    if remote:
        subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", remote], check=True, timeout=60)

    assert visibility.is_public(tmp_path) is False


@pytest.mark.parametrize(
    ("host", "lands", "public"),
    [
        pytest.param("github.com", "", True, id="well-known"),
        pytest.param("GitHub.com", "", True, id="other-case"),
        pytest.param("git.example.org", "", False, id="own-server"),
        pytest.param("github.com.example.org", "", False, id="look-alike"),
        pytest.param("github.com", "other.example.org", False, id="sent-elsewhere"),
    ],
)
def test_host_must_be_known_to_everybody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str, lands: str, public: bool
) -> None:
    """Another server may answer without a sign-in only because this computer is inside its network."""
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True, timeout=60)
    remote = f"git@{host}:team/product.git"
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", remote], check=True, timeout=60)

    class _Reply:
        status = 200
        headers = types.MappingProxyType({"Content-Type": "application/x-git-upload-pack-advertisement"})

        def __enter__(self) -> _Reply:
            return self

        def __exit__(self, *_error: object) -> None:
            """Close nothing."""

        def geturl(self) -> str:
            return f"https://{lands or host}/team/product.git/info/refs"

    # A company's server can have an address of the open internet, so that proves nothing.
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, **_kw: [(0, 0, 0, "", ("93.184.216.34", 443))])
    monkeypatch.setattr(visibility.urllib.request, "urlopen", lambda *_args, **_kw: _Reply())

    assert visibility.is_public(tmp_path) is public


def test_wait_says_that_results_are_still_written(context: cli.Context, say: Callable) -> None:
    """A job whose machine is gone and whose files are being unpacked is not called unknown."""
    name = "airig-1800009000-abc123"
    now = context.clock.now()
    entry = {"name": name, "provider": "runpod", "id": "p1", "state": "running", "created_at": now, "unwritten": True}
    entry["writing"] = True
    ledger.save(context.base, {**entry, "deadline": 1800009000})
    ledger.close(context.base, {**entry, "state": "done", "ended_at": now})

    status, lines = say("wait", name)

    assert status == 0
    assert "NEXT=retry" in lines
    assert any("still being written" in line for line in lines)


def test_dead_watchdog_is_not_waited_for(context: cli.Context, say: Callable) -> None:
    """A result nobody writes any more is not announced again and again."""
    name = "airig-1800009000-abc123"
    now = context.clock.now()
    entry = {"name": name, "provider": "runpod", "id": "p1", "state": "running", "created_at": now, "unwritten": True}
    ledger.save(context.base, {**entry, "deadline": 1800009000})
    ledger.close(context.base, {**entry, "state": "done", "ended_at": now})
    beat = lifecycle.heartbeat_path(context.base, name)
    beat.parent.mkdir(parents=True, exist_ok=True)
    beat.write_text("", encoding="utf-8")

    _, lines = say("wait", name)

    assert "NEXT=retry" not in lines


def _kept_archive(context: cli.Context, name: str) -> Path:
    """Leave a whole result archive beside the result folder of a job and return a file it holds."""
    results = context.checkout / ".temp" / "jobs-runner" / "results"
    results.mkdir(parents=True)
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as bundle:
        info = tarfile.TarInfo("out/m")
        info.size = 3
        bundle.addfile(info, io.BytesIO(b"0.5"))
    files.archive_path(results / name).write_bytes(out.getvalue())
    return results / name / "out" / "m"


@pytest.mark.parametrize("copied", [pytest.param(True, id="copied"), pytest.param(False, id="in-output")])
def test_results_written_later_stay_reported(context: cli.Context, say: Callable, copied: bool) -> None:
    """Once there is room the files are written; no later answer says that they are not, or forgets the rest."""
    name = "airig-1800009000-abc123"
    now = context.clock.now()
    entry = {"name": name, "provider": "runpod", "id": "p1", "state": "done", "created_at": now, "ended_at": now}
    entry |= {"fetch": True, "outputs": ["out"], "checkout": str(context.checkout), "unwritten": True}
    entry |= {"result_lines": ["RESULT=done", "EXIT=0", "WARN=1 paths missing"], "file_lines": ["FETCH=not-written"]}
    ledger.save(context.base, {**entry, **({"copied": True} if copied else {})})
    ledger.close(context.base, {**entry, **({"copied": True} if copied else {})})
    written = _kept_archive(context, name)

    first, lines = say("wait", name)
    second, again = say("wait", name)

    assert (first, second) == (0, 0)
    assert written.read_bytes() == b"0.5"
    assert lines == again
    assert {"FILE_COUNT=1", "WARN=1 paths missing"} <= set(again)
    assert "FETCH=not-written" not in again


def test_damaged_repository_is_not_vouched_for_by_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git answers for the project around a folder whose own repository it cannot read."""
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True, timeout=60)
    remote = "git@github.com:team/product.git"
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", remote], check=True, timeout=60)
    inner = tmp_path / "data"
    (inner / ".git").mkdir(parents=True)

    def asked(*_args: object, **_kw: object) -> None:
        raise AssertionError("the host was asked")

    monkeypatch.setattr(visibility.urllib.request, "urlopen", asked)

    assert visibility.is_public(inner) is False


def test_success_of_dead_watchdog_reads_as_success(context: cli.Context, say: Callable) -> None:
    """With no stored lines the saved output still says how the job ended, now and at the next question."""
    name = "airig-1800009000-abc123"
    now = context.clock.now()
    entry = {"name": name, "provider": "runpod", "id": "p1", "state": "done", "created_at": now, "ended_at": now}
    entry |= {"fetch": True, "outputs": ["out"], "checkout": str(context.checkout), "unwritten": True}
    ledger.save(context.base, entry)
    ledger.close(context.base, entry)
    _kept_archive(context, name)
    log = lifecycle.log_path(context.base, name)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(f"ok\nAIRIG_EXIT=0 {name}\n", encoding="utf-8")
    beat = lifecycle.heartbeat_path(context.base, name)
    beat.parent.mkdir(parents=True, exist_ok=True)
    beat.write_text("", encoding="utf-8")

    first, lines = say("wait", name)
    second, _ = say("wait", name)

    assert (first, second) == (0, 0)
    assert {"RESULT=done", "EXIT=0", f"LOG={log}", "FILE_COUNT=1"} <= set(lines)


class TestScripts:
    """A script is a file of the project like any other, whatever option names it."""

    @staticmethod
    def _script(context: cli.Context, text: str = "echo hi\n") -> None:
        (context.cwd / "job.sh").write_text(text, encoding="utf-8", newline="\n")
        subprocess.run(["git", "-C", str(context.cwd), "add", "job.sh"], check=True, timeout=60)

    def test_script_with_key_is_refused(self, context: cli.Context, say: Callable) -> None:
        """The rule of the uploads holds here too, so no session approval lets such a file go."""
        self._script(context, "cat > k <<E\n-----BEGIN OPENSSH " + "PRIVATE KEY-----\nabc\nE\n")

        status, lines = say(*_QUOTE, "--script", "job.sh")

        assert status == 2
        assert "REFUSED=credential" in lines

    def test_script_of_unproven_project_needs_word_of_user(self, context: cli.Context, say: Callable) -> None:
        """Without it the script is refused, with it the question says so and an earlier session does not cover it."""
        self._script(context)
        _, first = say(*_QUOTE, "--command", "ls", "--session")
        _answer(context, first, approval.SESSION_OPTION, offers=True)
        context.public = lambda _place: False

        status, refused = say(*_QUOTE, "--script", "job.sh")
        _, lines = say(*_QUOTE, "--script", "job.sh", "--not-private")
        _, private = say(*_QUOTE, "--script", "job.sh", "--allow-private")

        assert status == 2
        assert "REFUSED=private" in refused
        assert "NEXT=ask" in lines
        assert "NOT PROVEN PUBLIC (this project)" in _question(context, lines)
        assert "PRIVATE FILES go to runpod" in _question(context, private)

    @pytest.mark.parametrize("options", [(), ("--upload", "draft.py", "--include-untracked")])
    def test_untracked_script_asks_whatever_session_covers(
        self, context: cli.Context, say: Callable, options: tuple[str, ...]
    ) -> None:
        """The sentence matches what happens later: untracked files can be covered, a script among them never."""
        _, lines = say(*_QUOTE, *options, "--command", "ls", "--session")
        _answer(context, lines, approval.SESSION_OPTION, offers=True)
        (context.cwd / "job.sh").write_text("echo hi\n", encoding="utf-8")

        _, later = say(*_QUOTE, "--script", "job.sh")

        assert "untracked scripts" in _question(context, lines).partition("Asks again:")[2]
        assert "NEXT=ask" in later

    def test_script_name_no_upload_could_have_is_taken(self, context: cli.Context, say: Callable) -> None:
        """A script is found by the shell's own path, so the rules for upload names do not refuse it."""
        for name in ("run-10:00.sh", "-job.sh") if os.name != "nt" else ("-job.sh",):
            (context.cwd / name).write_text("echo hi\n", encoding="utf-8")

            status, _ = say(*_QUOTE, f"--script=./{name}")

            assert status == 0

    def test_stored_script_with_key_is_not_launched(self, context: cli.Context, say: Callable) -> None:
        """A request quoted before that was looked for is judged when it is launched."""
        self._script(context)
        _, lines = say(*_QUOTE, "--script", "job.sh")
        path = context.base / "requests" / f"{_value(lines, 'REQUEST')}.json"
        request = ledger.read_json(path)
        text = "cat > k <<E\n-----BEGIN OPENSSH " + "PRIVATE KEY-----\nabc\nE\n"
        request["jobs"][0] |= {"script": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}
        request["question"] = campaign.question(request)
        campaign.store(context.base, request)
        _answer(context, lines, "Approve")

        status, launched = say("launch", request["id"])

        assert (status, context.run.created) == (2, 0)
        assert "APPROVAL=changed" in launched


def test_question_names_time_to_start(context: cli.Context, say: Callable) -> None:
    """The start allowance is billed like the rest, so the user reads it."""
    _, lines = say(*_QUOTE, "--command", "ls")

    assert "job timeout 600 s, start up to 600 s" in _question(context, lines)


def test_size_is_refused_where_machine_cannot_be_chosen_by_it(say: Callable) -> None:
    """A size that would bind nothing is not taken in silence."""
    status, lines = say(*_QUOTE, "--command", "ls", "--min-cpu", "16")

    assert status == 2
    assert "REFUSED=size" in lines


@pytest.mark.parametrize(
    ("quoted", "now", "status"),
    [
        pytest.param(False, True, 2, id="switched-on"),
        pytest.param(False, None, 2, id="no-longer-said"),
        pytest.param(None, True, 2, id="now-said"),
        pytest.param(None, False, 0, id="now-a-limit"),
        pytest.param(True, None, 0, id="was-none"),
    ],
)
@pytest.mark.parametrize("session", [pytest.param(False, id="own"), pytest.param(True, id="session")])
def test_launch_keeps_limit_question_named(
    context: cli.Context,
    say: Callable,
    monkeypatch: pytest.MonkeyPatch,
    quoted: bool | None,
    now: bool | None,
    status: int,
    session: bool,
) -> None:
    """The balance was named as the limit; an account that may charge again asks the user first."""
    says = [quoted]
    monkeypatch.setattr("_jobs.drivers.runpod.Runpod.tops_up", lambda _self: says[-1])
    _, lines = say(*_QUOTE, "--command", "ls", *(["--session"] if session else []))
    _answer(context, lines, approval.SESSION_OPTION if session else "Approve", offers=session)
    says.append(now)
    if session:
        # A later job, quoted after the change: only the question of the session knew the limit.
        _, lines = say(*_QUOTE, "--command", "pwd")

    ended, launched = say("launch", _value(lines, "REQUEST"))

    assert (ended, context.run.created) == (status, 0 if status else 1)
    # Under a session the quote already says that this one has to be asked for.
    assert ("NEXT=ask" in lines) is (bool(status) or not session)
    assert (("APPROVAL=missing" if session else "APPROVAL=changed") in launched) is bool(status)


def test_balance_of_other_account_is_not_compared() -> None:
    """The change of a balance is told only when one account is read twice."""

    class _Other:
        prepaid = True

        def account(self) -> str:
            """Return an account other than the job's."""
            return "u2"

        def balance(self) -> float:
            """Return that account's balance."""
            return 1.0

    lines = cli._settled(_Other(), {"balance_before": 5.0, "account": "u1"})

    assert lines == ["BALANCE_BEFORE=5.00", "BALANCE_AFTER=unknown"]


def test_padded_line_of_job_shows_its_spaces(context: cli.Context, say: Callable) -> None:
    """A line wide enough to wrap cannot put a verdict of its own at the start of a row."""
    name = "airig-1800009000-abc123"
    path = lifecycle.log_path(context.base, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(" " * 78 + "RELEASE=verified\n", encoding="utf-8")

    _, lines = say("log", name)

    assert " " * 20 not in lines[-1]
    assert "\\x20" in lines[-1]


def test_public_proof_names_same_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The port of an https address is kept, and an answer from another port or without https proves nothing."""
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True, timeout=60)
    remote = "https://github.com:8443/a/b"
    subprocess.run(["git", "-C", str(tmp_path), "remote", "add", "origin", remote], check=True, timeout=60)
    asked: list[str] = []

    def answer(where: str) -> Callable:
        class _Reply:
            status = 200
            headers = types.MappingProxyType({"Content-Type": "application/x-git-upload-pack-advertisement"})

            def __enter__(self) -> _Reply:
                return self

            def __exit__(self, *_error: object) -> None:
                """Nothing to close."""

            def geturl(self) -> str:
                """Return where the answer came from."""
                return where

        def opened(request: object, **_named: object) -> _Reply:
            asked.append(request.full_url)
            return _Reply()

        return opened

    found = []
    for where in (
        "https://github.com:8443/a/b.git/x",
        "https://github.com/a/b.git/x",
        "http://github.com:8443/a/b.git/x",
    ):
        monkeypatch.setattr(visibility.urllib.request, "urlopen", answer(where))
        found.append(visibility.is_public(tmp_path))

    assert found == [True, False, False]
    assert all(url.startswith("https://github.com:8443/a/b.git/") for url in asked)


class TestUntrackedInSession:
    """Under a session approval a file git does not track asks once for each version of it."""

    @pytest.fixture(autouse=True)
    def _script(self, context: cli.Context, monkeypatch: pytest.MonkeyPatch) -> None:
        """Give a script git does not track and room for the long folder names of a test."""
        monkeypatch.setattr(campaign, "MAX_QUESTION", 1750)
        (context.cwd / "exp").mkdir()
        (context.cwd / "exp" / "run.sh").write_text("echo 1\n", encoding="utf-8")

    _UPLOAD = (*_QUOTE, "--data", "exp", "--command", "bash exp/run.sh")

    def _granted(self, context: cli.Context, say: Callable) -> None:
        _, lines = say(*self._UPLOAD, "--session")
        assert "untracked scripts and changes" in _question(context, lines)
        _answer(context, lines, approval.SESSION_OPTION, offers=True)

    def test_unchanged_file_starts_without_question(self, context: cli.Context, say: Callable) -> None:
        """The user saw exactly these bytes go."""
        self._granted(context, say)

        assert "NEXT=launch" in say(*self._UPLOAD)[1]

    @pytest.mark.parametrize("change", [pytest.param("run.sh", id="changed"), pytest.param("more.sh", id="new")])
    def test_changed_file_asks_until_that_version_was_approved(
        self, context: cli.Context, say: Callable, change: str
    ) -> None:
        """A new version asks once; after a launch of it the user knows it."""
        self._granted(context, say)
        (context.cwd / "exp" / change).write_text("echo 2\n", encoding="utf-8")

        _, lines = say(*self._UPLOAD)
        _answer(context, lines, "Approve")
        status, _ = say("launch", _value(lines, "REQUEST"))
        _, again = say(*self._UPLOAD)

        assert "NEXT=ask" in lines
        assert any("new or changed" in line for line in lines)
        assert status == 0
        assert "NEXT=launch" in again, again[-2:]

    @pytest.mark.parametrize(
        ("taken", "then"),
        [pytest.param(True, "launch", id="launched"), pytest.param(False, "ask", id="never-launched")],
    )
    def test_approved_version_stays_known_when_nothing_was_rented(
        self, context: cli.Context, say: Callable, taken: bool, then: str
    ) -> None:
        """A launch refused before it took anything rents nothing; the user still saw these bytes."""
        self._granted(context, say)
        (context.cwd / "exp" / "run.sh").write_text("echo 2\n", encoding="utf-8")
        _, lines = say(*self._UPLOAD)
        _answer(context, lines, "Approve")
        if taken:
            context.run.balance = 0
            assert "REFUSED=balance" in say("launch", _value(lines, "REQUEST"))[1]
            context.run.balance = 5.0

        _, again = say(*self._UPLOAD)
        (context.cwd / "exp" / "run.sh").write_text("echo 3\n", encoding="utf-8")
        _, changed = say(*self._UPLOAD)

        assert f"NEXT={then}" in again
        assert "NEXT=ask" in changed

    def test_declined_version_is_not_known(self, context: cli.Context, say: Callable) -> None:
        """A question that was refused shows nothing the user agreed to."""
        self._granted(context, say)
        (context.cwd / "exp" / "run.sh").write_text("echo 2\n", encoding="utf-8")
        _, lines = say(*self._UPLOAD)
        _answer(context, lines, "Decline")

        assert "NEXT=ask" in say(*self._UPLOAD)[1]


def test_question_names_all_repositories_when_only_the_rest_would_not_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Naming one fewer needs an "and 1 more", which can be longer than the last name."""
    lengths = {2: 1498, 3: 1503, 4: 1500}
    monkeypatch.setattr(campaign, "_always", lambda _request: [])
    monkeypatch.setattr(campaign, "_render", lambda request, _always: "x" * lengths[request["unproven_named"]])

    assert campaign._unproven_that_fit({"not_proven": ["a", "b", "c", "d"]}) == 4


@pytest.mark.parametrize("item", ["vendor", "vendor/train.py", "."])
def test_other_repository_in_tracked_folder_is_judged_by_itself(context: cli.Context, say: Callable, item: str) -> None:
    """The project is public; the checkout that took the place of its folder is not."""
    for root, names in ((context.cwd, ("vendor/train.py", "main.py")), (context.cwd / "vendor", ("train.py",))):
        for name in names:
            (root / name).parent.mkdir(exist_ok=True)
            (root / name).write_text("print(1)\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, timeout=60)
        subprocess.run(["git", "-C", str(root), "add", *names], check=True, timeout=60)
    context.public = lambda place: place == context.checkout

    status, lines = say(*_QUOTE, "--upload", item, "--command", "ls")

    assert status == 2
    assert "REFUSED=private" in lines


@pytest.mark.skipif(os.name == "nt", reason="making a link needs a right there")
def test_link_to_script_prints_no_credential_value(context: cli.Context, say: Callable) -> None:
    """The typed path is harmless; the place it leads to is named like the value of a token."""
    value = "hf_madeupvalue123"
    context.environ["HF_TOKEN"] = value
    (context.cwd / value).mkdir()
    (context.cwd / value / "job.sh").write_text("echo hi\n", encoding="utf-8")
    (context.cwd / "run.sh").symlink_to(context.cwd / value / "job.sh")

    status, lines = say(*_QUOTE, "--script", "run.sh")

    assert status == 2
    assert value not in "\n".join(lines)


def _in_git(root: Path, *argv: str) -> None:
    subprocess.run(["git", "-C", str(root), *argv], check=True, timeout=60, capture_output=True)


def test_repository_that_is_not_sent_changes_no_quote(context: cli.Context, say: Callable) -> None:
    """Only a script goes; a tracked folder that became a repository of its own stays here."""
    work = context.cwd
    (work / "vendor").mkdir()
    (work / "vendor" / "a.py").write_text("a", encoding="utf-8")
    (work / "run.sh").write_text("echo hi\n", encoding="utf-8")
    _in_git(work, "add", "vendor/a.py", "run.sh")
    _in_git(work / "vendor", "init", "-q")
    context.public = lambda place: place.resolve() == work.resolve()

    status, lines = say(*_QUOTE, "--script", "run.sh")

    assert (status, "REFUSED=private" in lines) == (0, False)


@pytest.mark.parametrize("way", ["linked-script", "found-name"])
def test_value_in_a_name_is_not_shown(context: cli.Context, say: Callable, way: str) -> None:
    """A folder is called like a password or a token; neither a refusal nor the question repeats it."""
    context.environ = {**context.environ, "DATABASE": "postgres://app:pw123456@db/x", "HF_TOKEN": "hf_madeupvalue"}
    work, value = context.cwd, "pw123456" if way == "linked-script" else "hf_madeupvalue"
    (work / "batch" / value).mkdir(parents=True)
    (work / "batch" / value / "a.sh").write_text("echo hi\n", encoding="utf-8")
    if way == "linked-script":
        (work / "run.sh").symlink_to(f"batch/{value}/a.sh")
        argv = ["--script", "run.sh"]
    else:
        _in_git(work, "add", "batch")
        argv = ["--command", "ls", "--upload", "batch"]

    status, lines = say(*_QUOTE, *argv)

    assert "REFUSED=secret-in-command" in lines
    assert status
    assert value not in "\n".join(lines)
