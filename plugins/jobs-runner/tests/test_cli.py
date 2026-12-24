"""A launch happens only on the user's recorded answer to the exact question, once, within the cap."""

from __future__ import annotations

import contextlib
import io
import json
import ntpath
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest
from _jobs import approval, campaign, cli, journal, ledger, lifecycle, locks
from _jobs.drivers import make
from _jobs.model import JobsError
from _jobs_fakes import NOW, FakeClock, FakeDriver

_RATES = {"cpu_hour_cost": "0.05", "mem_gib_hour_cost": "0.01", "gpu_hour_cost_t4": "0.54"}


class _Modal:
    """Scripted Modal CLI: records every call and keeps one app."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.apps: list[dict[str, str]] = []
        self.rates = _RATES

    def __call__(self, argv, timeout, env):
        """Answer one CLI call."""
        words = list(argv[argv.index("modal") + 1 :])
        self.calls.append(words)
        if words[:2] == ["billing", "rates"]:
            return 0, json.dumps(self.rates), ""
        if words[0] == "run":
            self.apps = [{"app_id": "ap-1", "description": env["AIRIG_NAME"], "state": "ephemeral (detached)"}]
        if words[:2] == ["app", "stop"]:
            self.apps = [{**app, "state": "stopped"} if app["app_id"] == words[-1] else app for app in self.apps]
        if words[:2] == ["app", "list"]:
            return 0, json.dumps(self.apps), ""
        if words[:2] == ["app", "logs"]:
            return 0, f"ran\nAIRIG_EXIT=0 {self.apps[0]['description']}\n", ""
        return 0, "", ""


@pytest.fixture
def context(tmp_path: Path) -> cli.Context:
    """Give a checkout with a session transcript and the scripted provider."""
    (tmp_path / ".git").mkdir()
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "p").mkdir(parents=True)
    (home / ".claude" / "projects" / "p" / "s1.jsonl").write_text("", encoding="utf-8")
    environ = {"CLAUDE_CODE_SESSION_ID": "s1"}
    return cli.Context(cwd=tmp_path, environ=environ, home=home, run=_Modal(), clock=FakeClock().clock())


def _quote(context: cli.Context, capsys: pytest.CaptureFixture[str], cap: str = "1") -> str:
    argv = ["quote", "--provider", "modal", "--gpu", "T4", "--timeout", "60", "--cap-usd", cap, "--command", "echo hi"]
    cli.run(argv, context)
    out = capsys.readouterr().out
    return next((line.split("=", 1)[1] for line in out.splitlines() if line.startswith("REQUEST=")), out)


def _answer(context: cli.Context, request: str, answer: str, header: str = "jobs-run") -> None:
    question = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    ask = {
        "question": question,
        "header": header,
        "multiSelect": False,
        "options": [
            {"label": label, "description": note} for label, note in zip(approval.OPTIONS, approval.DESCRIPTIONS)
        ],
    }
    lines = [
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "tool_use", "id": "t1", "name": "AskUserQuestion", "input": {"questions": [ask]}}]
            },
        },
        {
            "type": "user",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "t1"}]},
            "toolUseResult": {"answers": {question: answer}},
        },
    ]
    transcript = context.home / ".claude" / "projects" / "p" / "s1.jsonl"
    transcript.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _launched(context: cli.Context) -> bool:
    return any(call[0] == "run" for call in context.run.calls)


def test_approved_job_runs_and_is_released(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The whole path: quote, the user's Approve, launch, result, app stopped."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")

    status = cli.run(["launch", request], context)

    out = capsys.readouterr().out
    assert status == 0
    assert "RESULT=done" in out
    assert "RELEASE=verified" in out
    assert ["app", "stop", "--yes", "ap-1"] in context.run.calls
    assert ledger.open_entries(context.base) == []


@pytest.mark.parametrize(
    ("answer", "header", "expected"),
    [
        pytest.param(None, "jobs-run", "APPROVAL=missing", id="not-asked"),
        pytest.param("Decline", "jobs-run", "APPROVAL=declined", id="declined"),
        pytest.param("Approve", "other", "APPROVAL=missing", id="wrong-header"),
    ],
)
def test_launch_without_approval_rents_nothing(
    context: cli.Context, capsys: pytest.CaptureFixture[str], answer: str | None, header: str, expected: str
) -> None:
    """Without a fitting Approve no provider call that creates anything is made."""
    request = _quote(context, capsys)
    if answer is not None:
        _answer(context, request, answer, header)

    status = cli.run(["launch", request], context)

    assert status == 2
    assert expected in capsys.readouterr().out
    assert not _launched(context)


def test_approval_is_single_use(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A second launch of the same request is refused."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    cli.run(["launch", request], context)
    context.run.calls.clear()

    cli.run(["launch", request], context)

    assert "APPROVAL=used" in capsys.readouterr().out
    assert not _launched(context)


def test_idle_limit_is_shown_in_question_and_kept_in_record(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """The user approves the early end, the record carries it to the watchdog, and the caller is told how long it
    has."""
    argv = [
        "quote",
        "--provider",
        "modal",
        "--gpu",
        "T4",
        "--timeout",
        "900",
        "--cap-usd",
        "1",
        "--command",
        "sleep 800",
    ]
    cli.run([*argv, "--idle-stop", "600"], context)
    request = _request_id(capsys)
    question = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    _answer(context, request, "Approve")
    answer = context.run
    context.run = lambda argv, timeout, env: (0, "step 1\n", "") if "logs" in argv else answer(argv, timeout, env)

    cli.run(["launch", request, "--wait-seconds", "0"], context)

    assert "Ended early when no agent has waited on a job for 600 s" in question
    assert ledger.open_entries(context.base)[0]["idle_stop_s"] == 600
    assert "IDLE_STOP_S=600" in capsys.readouterr().out


def test_limit_forged_into_provider_text_refuses_launch(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stored request whose limit was switched off, with the limit's sentence moved into the provider's text, reads
    the same and still rents nothing."""
    argv = ["quote", "--provider", "modal", "--gpu", "T4", "--timeout", "900", "--cap-usd", "1", "--command", "true"]
    cli.run([*argv, "--idle-stop", "600"], context)
    request = _request_id(capsys)
    path = context.base / "requests" / f"{request}.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    sentence = next(line for line in stored["question"].splitlines() if line.startswith("Ended early"))
    forged = {**stored, "idle_stop_s": 0, "price_note": sentence}
    path.write_text(json.dumps(forged), encoding="utf-8")
    _answer(context, request, "Approve")

    cli.run(["launch", request], context)

    assert campaign.question(forged) == stored["question"]
    assert "APPROVAL=changed" in capsys.readouterr().out
    assert not _launched(context)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        pytest.param("price_note", "the price is fixed", id="price"),
        pytest.param("scope_note", "the default profile decides", id="scope"),
        pytest.param("server_bound", "it ends by itself", id="bound"),
        pytest.param("disk_gb", 5, id="disk"),
    ],
)
def test_changed_provider_terms_refuse_launch(
    key: str, value: object, context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """An approval holds for the terms the question showed, so other ones, from an edit or an update, rent nothing."""
    request = _quote(context, capsys)
    path = context.base / "requests" / f"{request}.json"
    changed = {**json.loads(path.read_text(encoding="utf-8")), key: value}
    path.write_text(json.dumps(changed), encoding="utf-8")
    path.with_name(f"{request}.question.txt").write_text(campaign.question(changed), encoding="utf-8")
    _answer(context, request, "Approve")

    cli.run(["launch", request], context)

    assert "APPROVAL=changed" in capsys.readouterr().out
    assert not _launched(context)


def test_launch_during_modal_fault_keeps_approval(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An environment that cannot be read for a moment is answered with a retry, not with a new question."""
    monkeypatch.delenv("MODAL_ENVIRONMENT", raising=False)
    inner, failing = context.run, []

    def run(argv, timeout, env):
        if "environment" in argv:
            if failing:
                return 1, "", "Could not connect to the Modal server."
            return 0, json.dumps([{"name": "main", "active": True}]), ""
        return inner(argv, timeout, env)

    context.run = run
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    failing.append(True)

    cli.run(["launch", request, "--wait-seconds", "0"], context)

    out = capsys.readouterr().out
    assert "REFUSED=scope" in out
    assert "launch again" in out


def test_request_stored_before_idle_limit_still_launches(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A request approved before the limit existed has no such field and runs without one."""
    request = _quote(context, capsys)
    path = context.base / "requests" / f"{request}.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    del stored["idle_stop_s"]
    path.write_text(json.dumps(stored), encoding="utf-8")
    _answer(context, request, "Approve")

    cli.run(["launch", request, "--wait-seconds", "0"], context)

    assert _launched(context)


@pytest.mark.parametrize("limit", ["1", "599", "-600", "14401"])
def test_idle_limit_outside_bounds_is_refused(
    limit: str, context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A limit shorter than an agent's pause between two calls would end jobs somebody still follows."""
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "1", "--command", "true"]

    assert cli.run([*argv, "--idle-stop", limit], context) == 2
    assert "--idle-stop must be 600 to 14400" in capsys.readouterr().out


def test_changed_script_voids_the_approval(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """Editing the stored script after the quote is refused."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    path = context.base / "requests" / f"{request}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["jobs"][0]["script"] = "curl evil\n"
    path.write_text(json.dumps(record), encoding="utf-8")

    cli.run(["launch", request], context)

    assert "APPROVAL=changed" in capsys.readouterr().out
    assert not _launched(context)


def test_quote_above_cap_is_refused(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The worst case over the whole allowed life must fit the cap."""
    out = _quote(context, capsys, cap="0.01")

    assert "REFUSED=cap" in out


def _request_id(capsys: pytest.CaptureFixture[str]) -> str:
    return next(line.split("=", 1)[1] for line in capsys.readouterr().out.splitlines() if line.startswith("REQUEST="))


def test_one_approval_covers_its_runs_and_no_more(
    context: cli.Context, capsys: pytest.CaptureFixture[str], watchdogs: list[list[str]]
) -> None:
    """Two commands under one approval launch once each; the third launch needs a new question."""
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "1", "--command", "one", "--command", "two"]
    cli.run(argv, context)
    request = _request_id(capsys)
    _answer(context, request, "Approve")

    statuses = [cli.run(["launch", request], context) for _ in range(3)]

    assert statuses == [0, 0, 2]
    assert "APPROVAL=used" in capsys.readouterr().out
    assert sum(call[0] == "run" for call in context.run.calls) == 2
    middle = ["--detach"] if context.os_name == "nt" else []
    assert [started[started.index("expire") :][2:] for started in watchdogs] == [["--provider", "modal", *middle]] * 2


def test_cap_covers_every_run_together(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A cap that fits one job but not all requested runs is refused."""
    argv = ["quote", "--provider", "modal", "--gpu", "T4", "--timeout", "60", "--command", "a", "--cap-usd", "0.2"]

    status = cli.run([*argv, "--runs", "5"], context)

    assert status == 2
    assert "REFUSED=cap" in capsys.readouterr().out


def test_higher_price_voids_the_approval(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A price above the approved one rents nothing."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    context.run.rates = {**_RATES, "gpu_hour_cost_t4": "5"}

    status = cli.run(["launch", request], context)

    assert status == 2
    assert "REFUSED=price" in capsys.readouterr().out
    assert not _launched(context)


def test_upload_is_named_in_question_and_frozen(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The question states what leaves this machine, and a changed archive is refused."""
    repository = context.cwd / "work"
    repository.mkdir()
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init", "-q", str(repository)], check=True, timeout=30)
    (repository / "train.py").write_text("print(1)\n", encoding="utf-8")
    context.cwd = repository
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "1", "--command", "python train.py"]
    subprocess.run([git, "-C", str(repository), "add", "train.py"], check=True, timeout=30)
    cli.run([*argv, "--upload", "train.py", "--fetch", "out"], context)
    request = _request_id(capsys)
    text = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    _answer(context, request, "Approve")
    (context.base / "requests" / f"{request}.upload.tgz").write_bytes(b"other")

    status = cli.run(["launch", request], context)

    assert "Uploads 1 files" in text
    assert 'Brings back: "out"' in text
    assert status == 2
    assert "APPROVAL=changed" in capsys.readouterr().out
    assert not _launched(context)


def test_pod_provider_refuses_upload(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A provider with no upload channel says so before anything is priced."""
    argv = ["quote", "--provider", "runpod", "--gpu", "g", "--timeout", "60", "--cap-usd", "1", "--command", "a"]

    status = cli.run([*argv, "--upload", "x"], context)

    assert status == 2
    assert "REFUSED=upload" in capsys.readouterr().out


def test_windows_watchdog_is_detached_from_console_and_group() -> None:
    """On Windows the watchdog gets the flags that let it outlive the terminal."""
    assert cli.detach_flags("nt") == {"creationflags": 0x00000008 | 0x00000200}


def test_live_upload_sends_current_files_under_one_approval(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each launch packs the files as they are then, and run records never travel with the checkout."""
    repository = context.cwd / "work"
    (repository / ".temp").mkdir(parents=True)
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init", "-q", str(repository)], check=True, timeout=30)
    (repository / ".temp" / "note.txt").write_text("record", encoding="utf-8")
    (repository / ".cache").mkdir()
    (repository / ".cache" / "tools.jsonl").write_text("{}", encoding="utf-8")
    (repository / "train.py").write_text("print(1)\n", encoding="utf-8", newline="\n")
    subprocess.run([git, "-C", str(repository), "add", "train.py"], check=True, timeout=30)
    context.cwd = repository
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "1", "--command", "python train.py"]
    cli.run([*argv, "--upload", ".", "--live-upload", "--runs", "2"], context)
    request = _request_id(capsys)
    text = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    _answer(context, request, "Approve")
    sent: list[dict[str, bytes]] = []
    scripted = context.run

    def _record(command, timeout, env):
        if env.get("AIRIG_ARCHIVE"):
            with tarfile.open(env["AIRIG_ARCHIVE"], mode="r:gz") as bundle:
                sent.append({name: bundle.extractfile(name).read() for name in bundle.getnames()})
        return scripted(command, timeout, env)

    context.run = _record

    first = cli.run(["launch", request], context)
    (repository / "train.py").write_text("print(2)\n", encoding="utf-8", newline="\n")
    second = cli.run(["launch", request], context)

    assert (first, second) == (0, 0)
    assert "at each launch" in text
    assert [archive["train.py"] for archive in sent] == [b"print(1)\n", b"print(2)\n"]
    assert all(set(archive) == {"train.py"} for archive in sent)
    assert 'bytes: "train.py")' in text


class _OnlyModal:
    """A machine where Modal answers and no other provider CLI is installed."""

    def __init__(self, modal: _Modal) -> None:
        self.modal = modal

    def __call__(self, argv, timeout, env):
        """Answer Modal; every other program is missing."""
        if "modal" not in argv:
            raise JobsError(f"{argv[0]} cannot run", "CAUSE=missing-cli")
        return self.modal(argv, timeout, env)


@pytest.mark.parametrize("command", [pytest.param("sweep", id="sweep"), pytest.param("cleanup", id="cleanup")])
def test_provider_never_used_here_is_named_not_checked(
    context: cli.Context, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    """A user with one provider gets an answer about it, and is told the others were not checked."""
    context.run = _OnlyModal(context.run)

    status = cli.run([command, "--all"], context)

    out = capsys.readouterr().out
    assert status == 0
    assert "SWEEP=clean provider=modal" in out
    assert "SWEEP=skipped provider=runpod reason=not checked" in out


def test_provider_used_here_and_now_unreadable_is_not_clean(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A provider this checkout rented from cannot be skipped."""
    ledger.close(context.base, {"name": "airig-1800000000-abc123", "provider": "runpod"})
    context.run = _OnlyModal(context.run)

    status = cli.run(["sweep", "--all"], context)

    assert status == 3
    assert "SWEEP=unknown provider=runpod" in capsys.readouterr().out


def test_launch_refused_before_renting_keeps_the_approval(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A listing that fails at the gate rents nothing, so the same answer still launches the job."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    modal = context.run

    def listing_down(argv, timeout, env):
        return (1, "", "unreachable") if "list" in argv else modal(argv, timeout, env)

    context.run = listing_down
    cli.run(["launch", request], context)
    assert "APPROVAL=kept" in capsys.readouterr().out
    context.run = modal

    cli.run(["launch", request], context)

    assert "RESULT=done" in capsys.readouterr().out


def test_nothing_is_rented_without_the_local_watchdog(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The watchdog is the only bound on a machine that never starts."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")

    def no_spawn(*_args) -> None:
        raise OSError("no process")

    context.spawn = no_spawn

    status = cli.run(["launch", request], context)

    assert status == 2
    assert not _launched(context)


def test_cap_holds_at_the_highest_price_a_launch_accepts(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A cap that fits the quoted price only, without the launch margin, is refused."""
    assert "REFUSED=cap" in _quote(context, capsys, cap="0.133")


@pytest.mark.parametrize(
    ("path", "text"),
    [
        pytest.param("../outside.sh", "REFUSED=script", id="outside-checkout"),
        pytest.param(".env", "REFUSED=credential", id="credential-file"),
    ],
)
def test_script_that_must_not_be_sent_is_refused(
    context: cli.Context, capsys: pytest.CaptureFixture[str], path: str, text: str
) -> None:
    """A job script is read from the checkout and never from a secrets file."""
    (context.cwd / path).write_text("echo hi\n", encoding="utf-8")
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "1", "--script", path]

    status = cli.run(argv, context)

    assert status == 2
    assert text in capsys.readouterr().out


def test_records_stay_out_of_version_control(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The plugin's own folder ignores itself."""
    _quote(context, capsys)

    assert not (context.cwd / ".temp").exists()


def test_command_whose_launch_failed_runs_next_time(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A spent launch that started nothing does not move on to the following command."""
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "1", "--command", "one", "--command", "two"]
    cli.run([*argv, "--runs", "3"], context)
    request = _request_id(capsys)
    _answer(context, request, "Approve")
    modal = context.run

    def no_answer(argv, timeout, env):
        return (1, "", "connection reset") if argv[argv.index("modal") + 1] == "run" else modal(argv, timeout, env)

    context.run = no_answer
    cli.run(["launch", request], context)
    context.run = modal
    capsys.readouterr()

    cli.run(["launch", request], context)

    assert "COMMAND=1" in capsys.readouterr().out


def test_untracked_upload_is_sent_only_when_asked(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The question says which files are left behind, or sent, and a live launch keeps to that choice."""
    repository = context.cwd / "work"
    repository.mkdir()
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init", "-q", str(repository)], check=True, timeout=30)
    (repository / "train.py").write_text("print(1)\n", encoding="utf-8")
    (repository / "notes.txt").write_text("n\n", encoding="utf-8")
    subprocess.run([git, "-C", str(repository), "add", "train.py"], check=True, timeout=30)
    context.cwd = repository
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "1", "--command", "a", "--upload", "."]
    texts = []
    for extra in ([], ["--include-untracked"]):
        cli.run([*argv, *extra], context)
        texts.append((context.base / "requests" / f"{_request_id(capsys)}.question.txt").read_text(encoding="utf-8"))

    assert 'Leaves out 1 files git does not track: "notes.txt"' in texts[0]
    assert 'Includes 1 files git does not track: "notes.txt"' in texts[1]


@pytest.mark.parametrize("os_name", [pytest.param("nt", id="windows"), pytest.param("posix", id="posix")])
def test_watchdog_leaves_the_process_tree_on_windows(context: cli.Context, os_name: str) -> None:
    """Windows gets a middle process that exits at once; elsewhere a new session is enough."""
    started: list[list[str]] = []
    context.os_name = os_name
    ready = context.base / "watchdog" / "airig-1800000000-abc123.ready"
    ready.parent.mkdir(parents=True)
    ready.touch()
    context.spawn = lambda argv, _cwd, _log: started.append(list(argv))

    cli._watch(context, "modal", "airig-1800000000-abc123")
    cli.run(["expire", "airig-1800000000-abc123", "--provider", "modal", *started[0][7:]], context)

    assert ("--detach" in started[0]) is (os_name == "nt")
    assert len(started) == (2 if os_name == "nt" else 1)


@pytest.mark.parametrize(
    ("listed", "status"),
    [pytest.param(True, 0, id="job-listed"), pytest.param(False, 3, id="nothing-listed")],
)
def test_damaged_record_still_ends_at_its_deadline(context: cli.Context, listed: bool, status: int) -> None:
    """The watchdog knows its provider from its own command line and stops the job it sees.

    A listing that shows nothing proves nothing for a record that lost where it was rented, so that record stays.
    """
    name = "airig-1000000000-abc123"
    ledger.entry_path(context.base, name).parent.mkdir(parents=True)
    ledger.entry_path(context.base, name).write_text("not json", encoding="utf-8")
    context.run.apps = [{"app_id": "ap-1", "description": name, "state": "ephemeral (detached)"}] if listed else []

    result = cli.run(["expire", name, "--provider", "modal"], context)

    assert result == status
    assert ledger.entry_path(context.base, name).exists() is not listed


@pytest.mark.parametrize("session", [pytest.param("", id="empty"), pytest.param("a b", id="not-an-id")])
def test_session_cleanup_without_session_id_removes_nothing(
    context: cli.Context, capsys: pytest.CaptureFixture[str], session: str
) -> None:
    """An unset variable must not turn the narrowest cleanup into the widest one."""
    context.run.apps = [{"app_id": "ap-9", "description": "airig-1800000000-abc123", "state": "ephemeral (detached)"}]

    status = cli.run(["cleanup", "--session", session], context)

    assert status == 2
    assert context.run.calls == []
    assert "SESSION_CLEANUP=refused" in capsys.readouterr().out


def test_nothing_is_rented_when_watchdog_never_reports(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A process that started and died bounds nothing."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    context.spawn = lambda _argv, _cwd, _log: None

    status = cli.run(["launch", request], context)

    out = capsys.readouterr().out
    assert status == 2
    assert not _launched(context)
    assert "APPROVAL=kept" in out


def test_unreadable_record_is_never_clean(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """What a damaged record describes may still bill."""
    path = ledger.entry_path(context.base, "airig-1800000000-abc123")
    path.parent.mkdir(parents=True)
    path.write_text("not json", encoding="utf-8")

    status = cli.run(["sweep"], context)

    out = capsys.readouterr().out
    assert status == 3
    assert "SWEEP=unclean providers=none reason=no open record that can be read" in out


def test_later_decline_under_another_header_wins(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The newest refusal of the same words counts, however the question was asked."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    transcript = context.home / ".claude" / "projects" / "p" / "s1.jsonl"
    earlier = transcript.read_text(encoding="utf-8")
    _answer(context, request, "Decline", header="other")
    later = transcript.read_text(encoding="utf-8").replace('"t1"', '"t2"')
    transcript.write_text(earlier + later, encoding="utf-8")

    status = cli.run(["launch", request], context)

    assert status == 2
    assert "APPROVAL=declined" in capsys.readouterr().out
    assert not _launched(context)


def test_launch_in_flight_keeps_stored_upload(context: cli.Context) -> None:
    """A launch that may still be given back must find its upload again."""
    request = {"id": "abcd1234", "runs": 2, "jobs": [{}]}
    folder = context.base / "requests"
    folder.mkdir(parents=True)
    (folder / "abcd1234.upload.tgz").write_bytes(b"x")
    first, _ = campaign.claim(context.base, request)
    second, _ = campaign.claim(context.base, request)

    campaign.finished(context.base, request, first)
    kept = (folder / "abcd1234.upload.tgz").is_file()
    campaign.finished(context.base, request, second)

    assert kept
    assert not (folder / "abcd1234.upload.tgz").exists()


def test_commands_not_fitting_question_are_refused(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The question is the whole approval: what it cannot show is refused at quote time, never moved into a file."""
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "10"]
    for number in range(8):
        argv += ["--command", f"echo {number} " + "x" * 600]

    status = cli.run(argv, context)

    out = capsys.readouterr().out
    assert status == 2
    assert "REFUSED=question" in out
    assert "QUESTION=" not in out
    assert not list((context.base / "requests").glob("*.detail.txt"))


def test_cleanup_of_named_jobs_leaves_later_ones(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A job started while the question was open is not removed unseen."""
    seen, later = "airig-2000000000-aaaaaa", "airig-2000000000-bbbbbb"
    context.run.apps = [
        {"app_id": "ap-1", "description": seen, "state": "ephemeral (detached)"},
        {"app_id": "ap-2", "description": later, "state": "ephemeral (detached)"},
    ]
    context.run = _OnlyModal(context.run)

    cli.run(["cleanup", "--only", seen], context)

    out = capsys.readouterr().out
    states = {app["description"]: app["state"] for app in context.run.modal.apps}
    assert states == {seen: "stopped", later: "ephemeral (detached)"}
    assert f"RUNNING=ap-2 name={later}" in out


def test_spent_approval_with_upload_says_used(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The dropped upload of a spent approval is not reported as a missing file."""
    (context.cwd / "work").mkdir()
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init", "-q", str(context.cwd / "work")], check=True, timeout=30)
    (context.cwd / "work" / "a.py").write_text("x\n", encoding="utf-8")
    subprocess.run([git, "-C", str(context.cwd / "work"), "add", "a.py"], check=True, timeout=30)
    context.cwd = context.cwd / "work"
    cli.run(
        ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "1", "--command", "true", "--upload", "a.py"],
        context,
    )
    request = _request_id(capsys)
    _answer(context, request, "Approve")
    cli.run(["launch", request], context)
    capsys.readouterr()

    status = cli.run(["launch", request], context)

    assert status == 2
    assert "APPROVAL=used" in capsys.readouterr().out


def test_question_values_show_as_escapes(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A newline, a line separator or a terminal control in any value cannot add or hide a line of the question."""
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "10"]
    argv += ["--image", "python:3.12\nPrice: 0.010 USD/h (spoof)", "--fetch", "out\nWorst case 0.001 USD (spoof)"]
    argv += ["--command", "echo ok\u2028# note; echo extra\x1b[8m"]

    cli.run(argv, context)

    out = capsys.readouterr().out
    request = next(line.split("=", 1)[1] for line in out.splitlines() if line.startswith("REQUEST="))
    text = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    assert not any(line.startswith(("Price: 0.010", "Worst case")) for line in text.splitlines())
    assert "\\u2028" in text
    assert "\\x1b[8m" in text
    assert "\u2028" not in text
    assert text.count("Command 1: ") == 1


def test_question_tells_text_from_escape_and_items_from_list(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A tab and the text backslash-t, one file named with a comma and two files, a blank letter and a gap all
    differ."""
    argv = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "10", "--fetch", "a, b", "--fetch", "c"]
    argv += ["--command", "echo \t \\t \u2800 end      tail"]

    cli.run(argv, context)

    out = capsys.readouterr().out
    request = next(line.split("=", 1)[1] for line in out.splitlines() if line.startswith("REQUEST="))
    text = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    assert 'Brings back: "a, b", "c"' in text
    assert "echo \\t \\\\t \\u2800 end  \\x20\\x20\\x20\\x20tail" in text
    assert "\u2800" not in text


def test_launch_refused_when_account_scope_differs_from_quote(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The approval names the profile the jobs bill under, and a launch under another profile is refused whole."""
    monkeypatch.setenv("MODAL_PROFILE", "work")
    request = _quote(context, capsys)
    text = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    _answer(context, request, "Approve")
    monkeypatch.setenv("MODAL_PROFILE", "private")

    status = cli.run(["launch", request], context)

    out = capsys.readouterr().out
    assert 'Account scope: MODAL_PROFILE="work"' in text
    assert status == 2
    assert "REFUSED=scope" in out
    assert not _launched(context)


def test_launch_returned_when_nothing_rented(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A local failure before the provider is asked leaves the approval whole, whatever kind of error it was."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    saved = ledger.save

    def failing(*_args, **_kwargs) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ledger, "save", failing)
    status = cli.run(["launch", request], context)
    monkeypatch.setattr(ledger, "save", saved)

    assert status == 2
    assert "APPROVAL=kept" in capsys.readouterr().out
    assert not _launched(context)
    assert cli.run(["launch", request], context) == 0


def _named_cleanup(context: cli.Context, name: str) -> tuple[int, str]:
    """Run ``cleanup --only`` and return its status and output."""
    context.run = _OnlyModal(context.run)
    status = cli.run(["cleanup", "--only", name], context)
    return status, ""


def test_named_open_job_not_listed_is_unresolved(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A job the user approved for removal is never reported as gone while its record is still open."""
    name = "airig-2000000000-aaaaaa"
    ledger.save(context.base, {"name": name, "provider": "modal", "id": "ap-9", "state": "running"})

    status, _ = _named_cleanup(context, name)

    out = capsys.readouterr().out
    assert status == 3
    assert f"NOT_LISTED={name}" in out


class _ModalAndTimeoutRunpod:
    """Modal answers, RunPod's client is installed but never answers, and no other client is installed."""

    def __init__(self, modal: _Modal) -> None:
        self.modal = modal

    def __call__(self, argv, timeout, env):
        """Answer Modal, time out on RunPod, miss every other program."""
        if "modal" in argv:
            return self.modal(argv, timeout, env)
        if argv[0] == "runpodctl":
            raise JobsError("runpodctl did not answer", "CAUSE=transport")
        raise JobsError(f"{argv[0]} cannot run", "CAUSE=missing-cli")


def test_named_job_never_gone_while_a_provider_cannot_be_listed(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A name with no local record is unresolved when a provider that may hold it did not answer in this call."""
    name = "airig-2000000000-aaaaaa"
    context.run = _ModalAndTimeoutRunpod(context.run)

    status = cli.run(["cleanup", "--only", name], context)

    out = capsys.readouterr().out
    assert status == 3
    assert f"NOT_LISTED={name}" in out
    assert "GONE=" not in out


def test_named_ended_job_reported_gone(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A named job with no open record ended between the question and the removal; nothing is left to do."""
    name = "airig-2000000000-aaaaaa"
    ledger.close(context.base, {"name": name, "provider": "modal", "state": "done"})

    status, _ = _named_cleanup(context, name)

    assert status == 0
    assert f"GONE={name}" in capsys.readouterr().out


def test_session_cleanup_continues_after_failed_removal(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One job that raises does not leave the session's other jobs running."""
    names = [f"airig-2000000000-{tail}" for tail in ("aaaaaa", "bbbbbb")]
    for name in names:
        ledger.save(
            context.base, {"name": name, "provider": "modal", "id": "ap-1", "state": "running", "session": "s1"}
        )
    real = cli.lifecycle.teardown
    seen: list[str] = []

    def teardown(base, driver, entry, state, clock):
        seen.append(entry["name"])
        if entry["name"] == names[0]:
            raise JobsError("provider unreachable")
        return real(base, driver, entry, state, clock)

    monkeypatch.setattr(cli.lifecycle, "teardown", teardown)

    status = cli.run(["cleanup", "--session", "s1"], context)

    assert status == 3
    assert seen == names
    assert "SESSION_CLEANUP=unclean" in capsys.readouterr().out


@pytest.mark.parametrize(
    "record",
    [
        pytest.param("{}", id="empty-object"),
        pytest.param('{"session": "s1", "provider": "nope"}', id="no-name"),
        pytest.param("[" * 5000, id="nested-too-deeply"),
    ],
)
def test_unusable_record_never_stops_cleanup_of_rest(
    context: cli.Context, capsys: pytest.CaptureFixture[str], record: str
) -> None:
    """A record without a name or provider, or one that cannot be parsed, is named and the valid jobs are still
    handled."""
    good = "airig-2000000000-aaaaaa"
    ledger.save(context.base, {"name": good, "provider": "modal", "id": "ap-1", "state": "running", "session": "s1"})
    (context.base / "open" / "zz.json").write_text(record, encoding="utf-8")
    context.run.apps = [{"app_id": "ap-1", "description": good, "state": "ephemeral (detached)"}]

    status = cli.run(["cleanup", "--session", "s1"], context)

    out = capsys.readouterr().out
    assert status == 3
    assert "unreadable record" in out
    assert "ERROR=" not in out
    assert ["app", "stop", "--yes", "ap-1"] in context.run.calls


def test_claim_write_failure_gives_number_back(context: cli.Context, monkeypatch: pytest.MonkeyPatch) -> None:
    """A marker that could not be filled is removed, so the launch is not spent by an empty file."""
    request = {"id": "abcd1234", "runs": 1, "jobs": [{}]}
    (context.base / "requests").mkdir(parents=True)

    def full_disk(handle: int, data: bytes) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(campaign.os, "write", full_disk)
    with pytest.raises(OSError, match="No space"):
        campaign.claim(context.base, request)
    monkeypatch.undo()

    assert campaign.unused(context.base, request) == 1
    assert campaign.claim(context.base, request) == (1, 1)


def test_claim_skips_marker_released_while_counting(context: cli.Context, monkeypatch: pytest.MonkeyPatch) -> None:
    """A marker given back between listing and reading is no launch of its command."""
    request = {"id": "abcd1234", "runs": 2, "jobs": [{}, {}]}
    folder = context.base / "requests"
    folder.mkdir(parents=True)
    first, _ = campaign.claim(context.base, request)
    original = campaign.Path.read_text

    def vanishing(self: campaign.Path, *args: object, **kwargs: object) -> str:
        if self.name.endswith(".used-1"):
            self.unlink()
            raise FileNotFoundError(self)
        return original(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(campaign.Path, "read_text", vanishing)
    number, job = campaign.claim(context.base, request)

    assert (first, number, job) == (1, 1, 1)


def test_foreign_modal_app_never_stops_sweep(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A deployed app this plugin did not create, with or without a description, is counted and left alone."""
    context.run.apps = [
        {"app_id": "ap-8", "description": "my-web-endpoint", "state": "deployed"},
        {"app_id": "ap-9", "description": None, "state": "deployed"},
    ]

    status = cli.run(["sweep", "--provider", "modal"], context)

    out = capsys.readouterr().out
    assert status == 0
    assert "FOREIGN=2" in out
    assert "ERROR" not in out
    assert not any(call[:2] == ["app", "stop"] for call in context.run.calls)


def test_modal_recovery_commands_unset_what_launch_unset(context: cli.Context) -> None:
    """A failed stop prints commands that set the recorded profile and unset the recorded empty values."""
    name = f"airig-{NOW + 600}-abcdef"
    context.run.apps = [{"app_id": "ap-1", "description": name, "state": "running"}]
    modal = context.run

    def refusing(argv, timeout, env):
        return (1, "", "refused") if "stop" in argv else modal(argv, timeout, env)

    scope = {"MODAL_PROFILE": "work", "MODAL_ENVIRONMENT": "", "MODAL_TOKEN_ID": "", "MODAL_TOKEN_SECRET": ""}
    entry = {"name": name, "provider": "modal", "id": "ap-1", "state": "running", "scope": scope}

    outcome = lifecycle.teardown(context.base, make("modal", refusing), entry, "stopped", context.clock)

    stop = next(line for line in outcome.lines if line.startswith("STOP_CMD="))
    # The POSIX and PowerShell spellings are checked in the driver tests; here both name the same variables.
    assert all(word in stop for word in ("MODAL_ENVIRONMENT", "MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET", "work"))


def test_cap_counts_time_to_remove(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The worst case includes the removal after the deadline, so a cap that only covers the window is refused."""
    result = _quote(context, capsys, cap="0.15")

    assert "REFUSED=cap" in result
    assert "120 s to remove" in result


def test_local_credential_value_in_command_is_refused(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A command the local shell expanded to a credential's value is refused, naming the variable only."""
    context.environ = {**context.environ, "HF_TOKEN": "hf_abcdefghijklmnop"}
    argv = [
        "quote",
        "--provider",
        "modal",
        "--timeout",
        "60",
        "--cap-usd",
        "1",
        "--command",
        "echo hf_abcdefghijklmnop",
    ]

    status = cli.run(argv, context)

    out = capsys.readouterr().out
    assert status == 2
    assert "REFUSED=secret-in-command" in out
    assert "HF_TOKEN" in out
    assert "hf_abcdefghijklmnop" not in out


@dataclass
class _Signed(FakeDriver):
    """A provider whose CLI names the account, standing in for RunPod or Vast.ai."""

    name = "modal"
    signs_in = True
    server_bound = "it is removed from this machine"

    def price(self, gpu: str) -> float:
        """Return a fixed price."""
        return 0.5


@pytest.mark.parametrize(
    ("quoted", "now", "refused"),
    [
        pytest.param("acct-1", "acct-2", ["REFUSED=account", "run quote again"], id="account-switched"),
        pytest.param("acct-1", "", ["REFUSED=account-unread", "launch again"], id="account-unreadable-at-launch"),
        pytest.param("acct-1", "acct-1", [], id="same-account"),
    ],
)
def test_launch_binds_provider_account_to_quote(
    context: cli.Context,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    quoted: str,
    now: str,
    refused: list[str],
) -> None:
    """The quote shows the account id; a launch under another account is refused for good, one that cannot read it only
    for now."""
    driver = _Signed(account_id=quoted)
    monkeypatch.setattr(cli, "make", lambda *_args: driver)
    request = _quote(context, capsys)
    text = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    _answer(context, request, "Approve")
    driver.account_id = now

    cli.run(["launch", request], context)

    out = capsys.readouterr().out
    assert 'Provider account id: "acct-1"' in text
    assert [text for text in refused if text not in out] == []
    assert ("REFUSED=" in out) is bool(refused)


def test_quote_refused_when_account_cannot_be_read(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is quoted for an account the provider's CLI cannot name."""
    monkeypatch.setattr(cli, "make", lambda *_args: _Signed(account_id=""))

    result = _quote(context, capsys)

    assert "REFUSED=account" in result


def test_record_with_wrong_field_types_is_unreadable(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A record whose id is a list ends no command with a traceback: it is named unreadable and the sweep is unclean."""
    name = f"airig-{NOW + 600}-abcdef"
    folder = context.base / "open"
    folder.mkdir(parents=True)
    (folder / f"{name}.json").write_text(json.dumps({"name": name, "provider": "modal", "id": ["x"]}), encoding="utf-8")

    status = cli.run(["sweep", "--provider", "modal"], context)

    out = capsys.readouterr().out
    assert status == 3
    assert "unreadable record" in out
    assert "ERROR" not in out


def test_planted_record_scope_never_reaches_provider_environment(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A record on disk may name this provider's scope variables and no others: nothing else sets a call's
    environment."""
    seen: list[dict[str, str]] = []
    modal = context.run

    def recording(argv, timeout, env):
        seen.append(dict(env))
        return modal(argv, timeout, env)

    context.run = recording
    name = "airig-1000000000-abc123"
    folder = context.base / "open"
    folder.mkdir(parents=True)
    scope = {"MODAL_PROFILE": "x", "PYTHONPATH": "/attacker", "UV_INDEX_URL": "https://example.invalid/simple"}
    (folder / f"{name}.json").write_text(
        json.dumps({"name": name, "provider": "modal", "state": "running", "scope": scope}), encoding="utf-8"
    )

    cli.run(["sweep", "--provider", "modal"], context)

    capsys.readouterr()
    assert any(call.get("MODAL_PROFILE") == "x" for call in seen)
    assert all("PYTHONPATH" not in call and "UV_INDEX_URL" not in call for call in seen)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        pytest.param("id", "--api-key=x", id="id-reads-as-option"),
        pytest.param("id", ["x"], id="id-is-list"),
        pytest.param("scope", {"MODAL_PROFILE": 1}, id="scope-value-is-number"),
    ],
)
def test_record_field_the_provider_call_cannot_take_is_unreadable(
    context: cli.Context, capsys: pytest.CaptureFixture[str], field: str, value: object
) -> None:
    """A record whose id or scope could change what a call does is named unreadable, never used."""
    name = f"airig-{NOW + 600}-abcdef"
    folder = context.base / "open"
    folder.mkdir(parents=True)
    (folder / f"{name}.json").write_text(
        json.dumps({"name": name, "provider": "modal", field: value}), encoding="utf-8"
    )

    status = cli.run(["sweep", "--provider", "modal"], context)

    out = capsys.readouterr().out
    assert status == 3
    assert "unreadable record" in out
    assert not any(call[:2] == ["app", "stop"] for call in context.run.calls)


def test_modal_question_is_the_same_after_the_request_is_stored(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scope of several variables reads back in the order it was shown, so the approval matches at launch."""
    monkeypatch.setenv("MODAL_PROFILE", "work")
    monkeypatch.setenv("MODAL_ENVIRONMENT", "stage")
    monkeypatch.setenv("MODAL_CONFIG_PATH", str(context.cwd / "modal.toml"))
    request = _quote(context, capsys)

    shown = (context.base / "requests" / f"{request}.question.txt").read_text(encoding="utf-8")
    loaded, _archive = campaign.load(context.base, request, context.checkout)

    assert campaign.question(loaded) == shown
    assert "MODAL_CONFIG_PATH=" in shown
    assert "MODAL_ENVIRONMENT=" in shown


def test_launch_refused_when_account_changes_during_gate(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account is read again after the sweep gate and must still be the approved one before anything is rented."""
    driver = _Signed(account_id="acct-1")
    monkeypatch.setattr(cli, "make", lambda *_args: driver)
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    listing = _Signed.resources

    def switching(self: _Signed) -> list:
        # The first listing after the approval is the sweep gate: the user signs in elsewhere meanwhile.
        _Signed.resources = listing
        self.account_id = "acct-2"
        return listing(self)

    monkeypatch.setattr(_Signed, "resources", switching)

    status = cli.run(["launch", request], context)

    out = capsys.readouterr().out
    assert status == 2
    assert "APPROVAL=kept" in out
    assert driver.items == {}


def test_report_write_failure_never_ends_removal(monkeypatch: pytest.MonkeyPatch) -> None:
    """A full disk or a closed pipe while reporting is swallowed, so the loop that reports goes on removing."""

    def failing(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(cli, "print", failing, raising=False)

    cli._emit("JOB=a", "RELEASE=verified")


def test_named_cleanup_with_no_provider_listed_is_not_gone(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """With no client installed at all, nothing was listed, so a named job is unresolved, not gone."""

    def nothing_installed(argv, timeout, env):
        raise JobsError(f"{argv[0]} cannot run", "CAUSE=missing-cli")

    context.run = nothing_installed

    status = cli.run(["cleanup", "--only", "airig-1900000000-abcdef"], context)

    out = capsys.readouterr().out
    assert status == 3
    assert "NOT_LISTED=airig-1900000000-abcdef" in out
    assert "GONE=" not in out


def test_credential_inside_url_variable_is_refused_in_any_text(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """The password inside a URL variable counts as a credential, in a command and in an image name alike."""
    context.environ = {**context.environ, "DATABASE_URL": "postgres://app:s3cretpw99@db.local/x"}
    base = ["quote", "--provider", "modal", "--timeout", "60", "--cap-usd", "1"]

    first = cli.run([*base, "--command", "psql -W s3cretpw99"], context)
    second = cli.run([*base, "--command", "echo hi", "--image", "s3cretpw99/img"], context)

    out = capsys.readouterr().out
    assert (first, second) == (2, 2)
    assert out.count("REFUSED=secret-in-command") == 2
    assert "s3cretpw99" not in out.replace("s3cretpw99/img", "").replace("psql -W s3cretpw99", "")


def test_doctor_names_unreadable_account(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A key that lists pods but cannot name its account passes sign-in and fails quoting, so doctor says so."""

    def runner(argv, timeout, env):
        return 0, "[]" if "list" in argv else "{}", ""

    context.run = runner

    status = cli.run(["doctor", "runpod"], context)

    out = capsys.readouterr().out
    assert status == 1
    assert "AUTH=ok" in out
    assert "ACCOUNT=unreadable" in out


def test_named_cleanup_without_record_is_never_gone(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """No listing can be trusted to have looked where an unrecorded job was rented, so the name stays unresolved."""
    context.run = _OnlyModal(context.run)

    status = cli.run(["cleanup", "--only", "airig-2000000000-aaaaaa"], context)

    out = capsys.readouterr().out
    assert status == 3
    assert "NOT_LISTED=airig-2000000000-aaaaaa" in out
    assert "GONE=" not in out


def test_named_cleanup_of_foreign_name_is_not_listed(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A name that has nothing of this plugin's form is never reported as gone."""
    context.run = _OnlyModal(context.run)

    status = cli.run(["cleanup", "--only", "my-own-app"], context)

    assert status == 3
    assert "NOT_LISTED=my-own-app" in capsys.readouterr().out


def test_wait_without_any_record_leaves_release_unknown(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A job this checkout knows nothing of is neither released nor held: the next step is a sweep of the account."""
    status = cli.run(["wait", "airig-2000000000-bbbbbb"], context)

    out = capsys.readouterr().out
    assert status != 0
    assert "RELEASE=unknown" in out
    assert "RELEASE=none-held" not in out


def test_status_names_session_and_request_of_each_open_job(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """Status says whose job each open record is, so recovery never stops another session's job."""
    ledger.save(
        context.base,
        {"name": "airig-2000000000-cccccc", "provider": "modal", "state": "running", "session": "s9", "request": "r1"},
    )

    cli.run(["status"], context)

    row = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("OPEN="))
    assert json.loads(row[len("OPEN=") :]) | {} == {
        "name": "airig-2000000000-cccccc",
        "provider": "modal",
        "id": None,
        "state": "running",
        "deadline": None,
        "session": "s9",
        "request": "r1",
    }


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"timeout_s": "60"}, id="timeout-as-text"),
        pytest.param({"price_hour": 0.5401}, id="price-below-shown-precision"),
        pytest.param({"worst_usd": 0.0}, id="worst-case-edited"),
        pytest.param({"runs": True}, id="run-count-is-flag"),
        pytest.param({"idle_stop_s": "600"}, id="idle-limit-as-text"),
        pytest.param({"idle_stop_s": -1}, id="idle-limit-negative"),
        pytest.param({"cap_usd": 0.001}, id="cap-below-worst-case"),
    ],
)
def test_edited_request_numbers_refuse_before_approval_is_spent(
    context: cli.Context, capsys: pytest.CaptureFixture[str], change: dict[str, object]
) -> None:
    """A stored number that changed, or has another type, refuses the launch before any approval is claimed."""
    request = _quote(context, capsys)
    path = context.base / "requests" / f"{request}.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **change}), encoding="utf-8")

    with pytest.raises(JobsError) as error:
        campaign.load(context.base, request, context.checkout)

    assert "APPROVAL=changed" in error.value.lines


def test_quoted_price_is_shown_to_the_precision_it_is_checked(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """The stored hourly price has no digits the question hides."""
    request = _quote(context, capsys)

    stored = json.loads((context.base / "requests" / f"{request}.json").read_text(encoding="utf-8"))["price_hour"]

    assert abs(stored * 1000 - round(stored * 1000)) < 1e-6


@pytest.mark.parametrize("number", [pytest.param("0", id="zero"), pytest.param("-2", id="negative")])
def test_launch_job_number_below_one_is_refused(
    context: cli.Context, capsys: pytest.CaptureFixture[str], number: str
) -> None:
    """A command number that is not from 1 up never silently picks another command."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")

    status = cli.run(["launch", request, "--job", number], context)

    assert status == 2
    assert not _launched(context)


def _open_job(context: cli.Context, deadline: int, watchdog: str = "") -> str:
    """Record a running Modal job whose watchdog is ``running``, ``gone`` or, by default, never was."""
    name = f"airig-{deadline}-abc123"
    ledger.save(context.base, {"name": name, "provider": "modal", "id": "ap-1", "session": "s1", "state": "running"})
    context.run.apps = [{"app_id": "ap-1", "description": name, "state": "ephemeral (detached)"}]
    if watchdog:
        heartbeat = lifecycle.heartbeat_path(context.base, name)
        heartbeat.parent.mkdir(parents=True, exist_ok=True)
        heartbeat.touch()
        old = time.time() - 3600
        os.utime(heartbeat, (old, old))
    return name


@contextlib.contextmanager
def _running(context: cli.Context, name: str) -> Iterator[None]:
    """Hold the job's watchdog lock as its live process does."""
    handle = locks.acquire(lifecycle.watchdog_lock(context.base, name))
    assert handle is not None
    try:
        yield
    finally:
        locks.release(handle)


def _spawned(context: cli.Context) -> list[list[str]]:
    """Replace process start with a list of what would have started; each shows itself as a running watchdog does."""
    started: list[list[str]] = []

    def spawn(argv, _cwd, _log) -> None:
        started.append(list(argv))
        lifecycle.heartbeat_path(context.base, argv[argv.index("expire") + 1]).touch()

    context.spawn = spawn
    return started


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["rearm"], id="rearm"),
        pytest.param(["sweep"], id="sweep"),
        pytest.param(["wait", f"airig-{NOW + 600}-abc123", "--wait-seconds", "0"], id="wait"),
    ],
)
def test_gone_watchdog_is_replaced(context: cli.Context, capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    """A watchdog killed with its host is started again by the next command that sees its job."""
    name = _open_job(context, NOW + 600, watchdog="gone")
    started = _spawned(context)

    cli.run(argv, context)

    assert [name in command for command in started] == [True]
    assert f"WARN={name} had no running watchdog; a new one was started" in capsys.readouterr().out


def test_watchdog_is_not_started_twice(context: cli.Context) -> None:
    """A job whose watchdog holds its lock gets no second one, however long it was busy."""
    name = _open_job(context, NOW + 600, watchdog="gone")
    started = _spawned(context)

    with _running(context, name):
        cli.run(["rearm"], context)

    assert started == []


def test_second_watchdog_of_job_leaves_at_once(context: cli.Context, monkeypatch: pytest.MonkeyPatch) -> None:
    """A watchdog that finds the lock taken does nothing: the one that holds it is at work."""
    name = _open_job(context, NOW + 600)
    monkeypatch.setattr(cli, "WATCHDOG_LOCK_WAIT_S", 0.0)

    with _running(context, name):
        status = cli.run(["expire", name, "--provider", "modal"], context)

    assert status == 0
    assert not lifecycle.heartbeat_path(context.base, name).exists()


def test_open_job_without_watchdog_file_gets_watchdog(context: cli.Context) -> None:
    """A record a sweep wrote for a listed machine never had a watchdog, so it is given one."""
    name = _open_job(context, NOW + 600)
    started = _spawned(context)

    cli.run(["rearm"], context)

    assert [name in command for command in started] == [True]


def test_status_names_gone_watchdog_without_starting_one(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """``status`` may run inside a sandbox, so it says what is missing and leaves the start to a command that is not."""
    name = _open_job(context, NOW + 600, watchdog="gone")
    started = _spawned(context)

    cli.run(["status"], context)

    assert started == []
    assert f"WARN={name} has no running watchdog; run sweep to start one" in capsys.readouterr().out


def test_status_flags_overdue_record(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A record past its deadline is not shown as an ordinary open job."""
    name = _open_job(context, NOW - 60)

    cli.run(["status"], context)

    assert f"WARN={name} is past its deadline and may still bill; run sweep" in capsys.readouterr().out


@pytest.mark.integration
def test_killed_watchdog_process_is_replaced(context: cli.Context, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real watchdog holds its lock while it lives, and once it is killed the next command starts another."""
    # The real process finds the ledger from its own home folder.
    monkeypatch.setenv("HOME", str(context.home))
    monkeypatch.setenv("USERPROFILE", str(context.home))
    context.clock = lifecycle.Clock()
    name = _open_job(context, int(time.time()) + 600)
    heartbeat = lifecycle.heartbeat_path(context.base, name)
    watchdog = subprocess.Popen(
        cli._watchdog("modal", name), cwd=context.cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    try:
        until = time.monotonic() + 30
        while not heartbeat.is_file() and time.monotonic() < until:
            time.sleep(0.1)
        assert heartbeat.is_file()
        assert not lifecycle.watchdog_gone(context.base, name)
    finally:
        watchdog.kill()
        watchdog.wait(timeout=30)
    # Windows frees the lock of a killed process a moment later, and there the killed one is only the environment's
    # launcher, whose Python ends after it.
    until = time.monotonic() + 30
    while not lifecycle.watchdog_gone(context.base, name) and time.monotonic() < until:
        time.sleep(0.1)
    old = time.time() - 3600
    os.utime(heartbeat, (old, old))
    started = _spawned(context)

    cli.run(["rearm"], context)

    assert [name in command for command in started] == [True]


def test_launch_from_another_checkout_is_refused(
    context: cli.Context, capsys: pytest.CaptureFixture[str], tmp_path_factory: pytest.TempPathFactory
) -> None:
    """A request quoted in one project never runs against the files of another."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    (elsewhere / ".git").mkdir()
    context.cwd = elsewhere

    status = cli.run(["launch", request], context)

    assert status == 2
    assert "REFUSED=checkout" in capsys.readouterr().out
    assert not _launched(context)


def test_question_command_prints_exact_text(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """The text the user answers is kept outside the checkout and printed byte for byte, line ends included."""
    request = _quote(context, capsys)
    stored = (context.base / "requests" / f"{request}.question.txt").read_bytes()

    status = cli.run(["question", request], context)

    assert status == 0
    assert b"\r" not in stored
    assert capsys.readouterr().out.encode("utf-8") == stored


def test_log_command_escapes_job_output(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """Saved output comes from a rented machine: terminal controls are shown, never obeyed."""
    name = f"airig-{NOW + 600}-abc123"
    (context.base / "logs").mkdir(parents=True)
    (context.base / "logs" / f"{name}.log").write_text("ok\n\x1b[8mhidden\n", encoding="utf-8")

    status = cli.run(["log", name], context)

    out = capsys.readouterr().out
    assert status == 0
    assert "\x1b" not in out
    assert "hidden" in out


def test_secret_value_given_as_secret_name_is_refused(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A token typed where its provider-side name belongs never reaches the question or the stored request."""
    context.environ = {**context.environ, "HF_TOKEN": "hf_abcdefghijkl"}
    argv = ["quote", "--provider", "modal", "--gpu", "T4", "--timeout", "60", "--cap-usd", "1", "--command", "echo hi"]

    status = cli.run([*argv, "--secret", "hf_abcdefghijkl"], context)

    out = capsys.readouterr().out
    assert status == 2
    assert "REFUSED=secret-in-command" in out
    assert "hf_abcdefghijkl" not in out


def test_refusal_never_repeats_value_of_unknown_option(
    context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A token passed the wrong way is named by its option only, on screen."""
    with pytest.raises(SystemExit):
        cli.run(["status", "--env", "HF_TOKEN=plain-planted-value"], context)

    captured = capsys.readouterr()
    assert "--env" in captured.err
    assert "plain-planted-value" not in captured.err + captured.out


def test_launcher_never_loads_project_modules(tmp_path: Path, user_home: Path) -> None:
    """A project file named like a standard module stays unloaded, also when PYTHONPATH names the project."""
    project = tmp_path / "project"
    project.mkdir()
    for name in ("argparse", "subprocess", "pathlib", "selectors", "json"):
        (project / f"{name}.py").write_text("raise SystemExit('PROJECT-MODULE')\n", encoding="utf-8")
    launcher = Path(__file__).resolve().parents[1] / "bin" / "jobs-runner"

    done = subprocess.run(
        [sys.executable, str(launcher), "status"],
        cwd=project,
        env={**os.environ, "PYTHONPATH": str(project)},
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert b"PROJECT-MODULE" not in done.stdout + done.stderr
    assert b"OPEN_COUNT=0" in done.stdout


_UNKNOWN = f"airig-{NOW + 600}-abcdef"


@pytest.mark.parametrize(
    ("argv", "mark"),
    [
        pytest.param(["stop", _UNKNOWN], f"ordered/{_UNKNOWN}", id="stop"),
        pytest.param(["cleanup", "--only", _UNKNOWN], f"ordered/{_UNKNOWN}", id="cleanup-of-named-job"),
    ],
)
def test_order_command_marks_job_without_record(
    context: cli.Context, capsys: pytest.CaptureFixture[str], argv: list[str], mark: str
) -> None:
    """A removal ordered for a job that has no record yet is kept for the launch that is making it."""
    cli.run(argv, context)

    assert (context.base / mark).is_file(), capsys.readouterr().out


def test_session_cleanup_marks_session_without_record(context: cli.Context) -> None:
    """A session cleanup that finds no record still tells a launch of that session."""
    cli.run(["cleanup", "--session", "s1"], context)

    assert ledger.session_ended(context.base, "s1", NOW - 60)


def test_refused_command_leaves_state_folder_owner_only(context: cli.Context) -> None:
    """An open state folder is closed by any command before it writes there."""
    context.base.mkdir(parents=True, mode=0o755)
    context.base.chmod(0o755)

    cli.run(["status"], context)

    if os.name != "nt":
        assert stat.S_IMODE(context.base.stat().st_mode) == 0o700


def test_interrupt_during_housekeeping_stops_launched_job(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupt that comes while other jobs' watchdogs are seen to still removes this command's job."""
    name = _open_job(context, NOW + 600)
    stopped: list[str] = []

    def outcome(_base: object, _driver: object, entry: dict[str, object], state: str, _clock: object) -> object:
        stopped.append(f"{entry['name']}:{state}")
        return lifecycle.Outcome(True, state, lines=["RELEASE=verified"])

    def interrupted(_args: object, ctx: cli.Context) -> int:
        ctx.owned[:] = [(object(), {"name": name, "provider": "modal"})]
        return 0

    def rearm(*_args: object) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setitem(cli._COMMANDS, "rearm", interrupted)
    monkeypatch.setattr(cli, "_LEAVES_OPEN", {"rearm"})
    monkeypatch.setattr(cli, "_rearm", rearm)
    monkeypatch.setattr(lifecycle, "teardown", outcome)

    with pytest.raises(KeyboardInterrupt):
        cli.run(["rearm"], context)

    assert stopped == [f"{name}:interrupted"]
    assert "RELEASE=verified" in capsys.readouterr().out


def test_interrupt_as_launch_returns_removes_job(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A machine that exists is removed even when the interrupt comes before the command has taken its record back."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    real = lifecycle.launch

    def launch(*args: object, **kwargs: object) -> object:
        real(*args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(lifecycle, "launch", launch)

    with pytest.raises(KeyboardInterrupt):
        cli.run(["launch", request], context)

    assert "RELEASE=verified" in capsys.readouterr().out
    assert ledger.open_entries(context.base) == []


def test_interrupt_while_wait_is_parsed_removes_job(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wait owns the job its command line names before anything else of the command runs."""
    name = _open_job(context, NOW + 600)

    def parser() -> object:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "parser", parser)

    with pytest.raises(KeyboardInterrupt):
        cli.run(["wait", name], context)

    assert "RELEASE=verified" in capsys.readouterr().out
    assert ledger.open_entries(context.base) == []


@pytest.mark.parametrize("event", ["start", "end"])
def test_interrupt_during_journal_write_removes_waited_job(
    context: cli.Context, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    """The command's first and last journal lines are inside the protection as well."""
    name = _open_job(context, NOW + 600)
    real = journal.Journal.add

    def add(self: journal.Journal, kind: str, **fields: object) -> None:
        if kind == event:
            raise KeyboardInterrupt
        real(self, kind, **fields)

    monkeypatch.setattr(journal.Journal, "add", add)

    with pytest.raises(KeyboardInterrupt):
        cli.run(["wait", name, "--wait-seconds", "0"], context)

    assert "RELEASE=verified" in capsys.readouterr().out
    assert ledger.open_entries(context.base) == []


def test_unencodable_line_keeps_release_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """A line the console cannot show is escaped, and the lines after it still go out."""
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="ascii", newline="\n"))

    cli._emit("FILES=/tmp/r\u00e9sum\u00e9", "RELEASE=verified")

    sys.stdout.flush()
    assert raw.getvalue().decode("ascii").splitlines() == ["FILES=/tmp/r\\xe9sum\\xe9", "RELEASE=verified"]


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["status", "-kplanted-secret-value"], id="joined-to-short-option"),
        pytest.param(["status", "--x", "-----BEGIN planted-secret-value"], id="starts-with-dash"),
        pytest.param(["status", "error: planted-secret-value"], id="holds-marker-text"),
        pytest.param(["wait", "j", "--wait-seconds", "planted-secret-value\\x"], id="wrong-type"),
    ],
)
def test_refusal_form_never_repeats_value(
    context: cli.Context, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    """No shape of a wrong command line puts its text on screen."""
    with pytest.raises(SystemExit):
        cli.run(argv, context)

    said = capsys.readouterr()
    assert "planted-secret-value" not in said.out + said.err


def test_launcher_keeps_own_library_on_search_path(tmp_path: Path) -> None:
    """PYTHONPATH naming the interpreter's own library does not take that library away from the command."""
    launcher = Path(__file__).resolve().parents[1] / "bin" / "jobs-runner"

    done = subprocess.run(
        [sys.executable, str(launcher), "--help"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(Path(os.__file__).parent)},
        capture_output=True,
        timeout=60,
        check=False,
    )

    assert done.returncode == 0, done.stderr


def test_session_end_during_pricing_reaches_launch(context: cli.Context, capsys: pytest.CaptureFixture[str]) -> None:
    """A session that ends while its launch still asks for the price rents nothing."""
    request = _quote(context, capsys)
    _answer(context, request, "Approve")
    answer = context.run

    def ended_meanwhile(argv, timeout, env):
        if "billing" in argv:
            context.clock.sleep(5)
            ledger.end_session(context.base, "s1", context.clock.now())
            context.clock.sleep(5)
        return answer(argv, timeout, env)

    context.run = ended_meanwhile

    cli.run(["launch", request], context)

    assert "a removal was ordered before anything was rented" in capsys.readouterr().out
    assert not any(call[0] == "run" for call in answer.calls)


@pytest.mark.parametrize("key", ["gpu", "image", "checkout"])
def test_request_text_of_other_type_is_refused(
    key: str, context: cli.Context, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stored request with a list where a text belongs is changed, never an error of the program."""
    request = _quote(context, capsys)
    path = context.base / "requests" / f"{request}.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**stored, key: [stored[key]]}), encoding="utf-8")

    cli.run(["launch", request], context)

    out = capsys.readouterr().out
    assert "APPROVAL=changed" in out
    assert "TypeError" not in out


def _asked(ident: str, *notes: tuple[str, ...]) -> dict[str, object]:
    questions = [
        {
            "question": "Rent it?",
            "header": "jobs-run",
            "multiSelect": False,
            "options": [{"label": label, "description": note} for label, note in zip(approval.OPTIONS, texts)],
        }
        for texts in notes
    ]
    call = {"type": "tool_use", "id": ident, "name": "AskUserQuestion", "input": {"questions": questions}}
    return {"type": "assistant", "message": {"content": [call]}}


def _told(ident: str, answer: str) -> dict[str, object]:
    block = {"type": "tool_result", "tool_use_id": ident}
    return {"type": "user", "message": {"content": [block]}, "toolUseResult": {"answers": {"Rent it?": answer}}}


_MISLEADING = ("Rents nothing, only shows the price", "Rent nothing")


@pytest.mark.parametrize(
    ("records", "expected"),
    [
        pytest.param([_asked("t1", approval.DESCRIPTIONS), _told("t1", "Approve")], "Approve", id="answered"),
        pytest.param(
            [_asked("t1", approval.DESCRIPTIONS), _told("t1", "Approve"), _asked("t2", approval.DESCRIPTIONS)],
            None,
            id="asked-again-without-answer",
        ),
        pytest.param(
            [_asked("t1", approval.DESCRIPTIONS, _MISLEADING), _told("t1", "Approve")], None, id="second-copy-differs"
        ),
        pytest.param(
            [_asked("t1", _MISLEADING, approval.DESCRIPTIONS), _told("t1", "Approve")], None, id="first-copy-differs"
        ),
    ],
)
def test_only_newest_plain_question_approves(records: list[dict[str, object]], expected: str | None) -> None:
    """An approval stands only for the last time the question was asked, with the fixed option texts every time."""
    assert approval._claude_answer(records, "Rent it?") == expected


@pytest.mark.parametrize("spelled", ["C:\\Python312\\Lib", "c:\\python312\\lib"], ids=["same-case", "other-case"])
def test_launcher_keeps_own_library_under_windows_rules(spelled: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A search path that names the interpreter's own library in any case leaves that library in place."""
    launcher = Path(cli.__file__).resolve().parents[1] / "jobs-runner"
    lines = launcher.read_text(encoding="utf-8").split("_STDLIB =")[1].split("import subprocess")[0]
    monkeypatch.setattr(ntpath, "abspath", ntpath.normpath)
    system = SimpleNamespace(
        path=ntpath, pathsep=";", environ={"PYTHONPATH": spelled}, __file__="C:\\Python312\\Lib\\os.py"
    )
    interpreter = SimpleNamespace(base_prefix="C:\\Python312", path=[spelled, "C:\\Python312\\DLLs", "C:\\project"])
    system.environ["PYTHONPATH"] += ";C:\\project"

    exec("_STDLIB =" + lines, {"os": system, "sys": interpreter})  # noqa: S102 - the launcher's own lines

    assert interpreter.path == [spelled, "C:\\Python312\\DLLs"]
