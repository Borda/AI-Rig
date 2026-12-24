"""The diagnostics kept in the user's state folder: what a command was asked, printed, called and raised."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "bin"))

from _jobs import cli, journal, ledger
from _jobs.model import JobsError

PLANTED = "hunter2-value"


def context(tmp_path: Path, run=None, **environ: str) -> cli.Context:
    """Return a context whose home and checkout are private folders."""
    home, checkout = tmp_path / "home", tmp_path / "work"
    home.mkdir(exist_ok=True)
    checkout.mkdir(exist_ok=True)
    extra = {"run": run} if run else {}
    return cli.Context(cwd=checkout, environ=environ, home=home, **extra)


def events(base: Path) -> list[dict]:
    """Return every event the journal under ``base`` holds, in the order written."""
    paths = sorted((base / "journal").glob("*.jsonl"))
    return [json.loads(line) for path in paths for line in path.read_text(encoding="utf-8").splitlines()]


def of_kind(base: Path, event: str) -> list[dict]:
    """Return the events of one kind."""
    return [item for item in events(base) if item["event"] == event]


def state(tmp_path: Path) -> Path:
    """Return the state folder of the private home."""
    return ledger.state_root(tmp_path / "home", os.name)


def test_command_keeps_session_checkout_arguments_output_and_end(tmp_path: Path, capsys) -> None:
    """One run shows who asked for what and how it ended."""
    ctx = context(tmp_path, CLAUDE_CODE_SESSION_ID="s-77")

    code = cli.run(["status"], ctx)

    printed = capsys.readouterr().out.splitlines()
    start, end = of_kind(state(tmp_path), "start")[0], of_kind(state(tmp_path), "end")[0]
    assert (start["command"], start["host"], start["session"]) == ("status", "claude", "s-77")
    assert (start["checkout"], start["argv"]) == (str(ctx.cwd), ["status"])
    assert [item["text"] for item in of_kind(state(tmp_path), "line")] == printed
    assert end["exit"] == code
    assert end["seconds"] >= 0


def test_refused_arguments_are_kept(tmp_path: Path, capsys) -> None:
    """A command line the parser refuses still shows what the agent asked for."""
    with pytest.raises(SystemExit):
        cli.run(["launch", "--no-such-flag"], context(tmp_path, CODEX_THREAD_ID="t-1"))

    start, end = of_kind(state(tmp_path), "start")[0], of_kind(state(tmp_path), "end")[0]
    assert (start["host"], start["session"]) == ("codex", "t-1")
    assert start["argv"] == ["launch", "--no-such-flag"]
    assert end["exit"] == 2


def test_provider_call_and_its_error_lines_are_kept_without_keys(tmp_path: Path) -> None:
    """A failed client call leaves its status and error, never its reply or a key."""

    def refused(argv, timeout, env):
        return 1, f"ssh_key: {PLANTED}", f"GET /v0/x?api_key=abc123 401\nbad {PLANTED}"

    log = journal.Journal(tmp_path, "sweep", {"VAST_API_KEY": PLANTED})

    status, out, _ = log.recorded(refused)(["vastai", "show", "instances-v1"], 5.0, {})

    call = of_kind(tmp_path, "call")[0]
    errors = [item["text"] for item in of_kind(tmp_path, "stderr")]
    assert (status, out) == (1, f"ssh_key: {PLANTED}")
    assert (call["argv"], call["exit"]) == (["vastai", "show", "instances-v1"], 1)
    assert errors == ["GET /v0/x?api_key=[REDACTED] 401", "bad [REDACTED]"]
    assert PLANTED not in json.dumps(events(tmp_path))
    assert "ssh_key" not in json.dumps(events(tmp_path))


def test_client_that_cannot_run_is_kept_and_still_raises(tmp_path: Path) -> None:
    """The error reaches the caller as before, and the journal names it."""

    def missing(argv, timeout, env):
        raise JobsError("modal cannot run", "CAUSE=missing-cli")

    log = journal.Journal(tmp_path, "doctor")

    with pytest.raises(JobsError):
        log.recorded(missing)(["modal", "app", "list"], 5.0, {})

    call = of_kind(tmp_path, "call")[0]
    assert (call["argv"], call["error"], call["detail"]) == (["modal", "app", "list"], "JobsError", "modal cannot run")


def test_crash_leaves_traceback(tmp_path: Path, monkeypatch, capsys) -> None:
    """An error no branch expects keeps its whole trace and still propagates."""

    def broken(args, ctx):
        raise RuntimeError("boom")

    monkeypatch.setitem(cli._COMMANDS, "status", broken)

    with pytest.raises(RuntimeError):
        cli.run(["status"], context(tmp_path))

    assert "RuntimeError: boom" in of_kind(state(tmp_path), "trace")[0]["text"]
    assert of_kind(state(tmp_path), "end")[0]["error"] == "RuntimeError"


@pytest.mark.parametrize(
    "failure", [pytest.param(RuntimeError, id="propagated"), pytest.param(KeyError, id="answered")]
)
def test_crash_keeps_error_and_place_behind_long_word(failure, tmp_path: Path, monkeypatch) -> None:
    """A long start command quoted earlier in the trace hides neither the error nor where it was raised, and a
    credential in the error is masked."""

    def broken(args, ctx):
        try:
            raise TimeoutError("x" * 1001)
        except TimeoutError as slow:
            raise failure("missing-field planted-value-1234") from slow

    monkeypatch.setitem(cli._COMMANDS, "status", broken)
    with contextlib.suppress(RuntimeError):
        cli.run(["status"], context(tmp_path, **{"DEMO_TOKEN": "planted-value-1234"}))

    trace = of_kind(state(tmp_path), "trace")[0]
    assert "planted-value-1234" not in json.dumps(trace)
    assert "missing-field" not in trace["text"]
    assert trace["error"] == failure.__name__
    assert "missing-field" in trace["detail"]
    assert trace["where"].startswith("test_journal.py:")
    assert trace["where"].endswith(" broken")


def test_lines_of_job_output_are_left_to_saved_log(tmp_path: Path, capsys) -> None:
    """What the job printed is already kept under logs, so it is not copied again."""
    log = journal.Journal(tmp_path, "log")

    log.tee(sys.stdout).write("LOG=x\n| from the job\n")

    assert [item["text"] for item in of_kind(tmp_path, "line")] == ["LOG=x"]
    assert "from the job" in capsys.readouterr().out


def test_journal_that_cannot_be_written_never_ends_command(tmp_path: Path, capsys) -> None:
    """A full or odd state folder costs the diagnostics, not the command."""
    ctx = context(tmp_path)
    base = ledger.state_root(ctx.home, os.name)
    base.mkdir(parents=True)
    (base / "journal").write_text("in the way", encoding="utf-8")

    assert cli.run(["status"], ctx) == 0


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("Authorization: Bearer abcdefgh12345678", id="bearer"),
        pytest.param("url https://u:abcdefgh12345678@host/x", id="url-password"),
        pytest.param('{"api_key": "abcdefgh12345678"}', id="json-field"),
        pytest.param("key rpa_ABCDEFGH12345678 refused", id="prefixed-key"),
        pytest.param("saw abcdefgh12345678abcdefgh12345678abcdefgh", id="long-run"),
    ],
)
def test_key_shapes_never_reach_journal(text: str) -> None:
    """Whatever carries it, the key itself is masked."""
    assert "abcdefgh12345678" not in journal.mask(text, {}).lower()


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("Authorization: Basic dXNlcjpwYXNz", id="basic-authorization"),
        pytest.param("run --api-key dXNlcjpwYXNz now", id="key-as-next-word"),
        pytest.param('{\\"api_key\\": \\"dXNlcjpwYXNz\\"}', id="escaped-json"),
        pytest.param("token sk-proj-ab12-cd34_ef56-dXNlcjpwYXNz", id="key-in-short-parts"),
    ],
)
def test_more_key_forms_are_masked(text: str) -> None:
    """A key written with an authorization scheme, a space, escaped quotes or dashes never reaches the file."""
    assert "dXNlcjpwYXNz" not in journal.mask(text, {})


def test_value_after_key_option_word_is_masked(tmp_path: Path) -> None:
    """A command line keeps each word apart, and the word after a key option is the value."""
    journal.Journal(tmp_path, "quote", {}).add("start", argv=["quote", "--api-key", "dXNlcjpwYXNz", "--gpu", "T4"])

    assert events(tmp_path)[0]["argv"] == ["quote", "--api-key", "[REDACTED]", "--gpu", "T4"]


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("hf_" + "abcdefghijklmnopqrstuvwxyzABCDEFGH", id="token-without-digit"),
        pytest.param("token=planted-secret\\value", id="backslash-inside"),
        pytest.param("token=basic-planted-secret", id="starts-like-scheme"),
        pytest.param("--api_key planted-secret", id="underscore-option"),
        pytest.param("Authorization: Basic cGxhbnRlZC1zZWNyZXQ=", id="basic-header"),
        pytest.param("('Authorization', 'Basic cGxhbnRlZC1zZWNyZXQ=')", id="header-tuple"),
        pytest.param("(b'authorization', b'Basic cGxhbnRlZC1zZWNyZXQ=')", id="bytes-header-tuple"),
        pytest.param("Authorization-Header: Basic cGxhbnRlZC1zZWNyZXQ=", id="suffixed-label"),
        pytest.param("token: Basic cGxhbnRlZC1zZWNyZXQ=", id="other-key-label"),
        pytest.param("Authorization: Token cGxhbnRlZC1zZWNyZXQ=", id="token-scheme"),
        pytest.param("key hf_" + "abcdefghij1234567890_planted-secret refused", id="prefixed-key-with-tail"),
        pytest.param('Authorization: Basic "cGxhbnRlZC1zZWNyZXQ="', id="quoted-basic"),
        pytest.param("Authorization: Basic value", id="short-basic"),
        pytest.param("Authorization: Basic cGxhbnRl,ZC1value", id="comma-basic"),
        pytest.param("key ak-" + "abcdefghij1234567890_planted-secret refused", id="modal-key-with-tail"),
        pytest.param("key sk_" + "abcdefghij1234567890-planted-secret refused", id="underscore-prefix-with-tail"),
        pytest.param("auth: Basic cGxhbnRlZC1zZWNyZXQ=", id="unlisted-label"),
        pytest.param("sent Basic cGxhbnRlZC1zZWNyZXQ= upstream", id="scheme-without-label"),
        pytest.param("Authorization: Basic Bearer cGxhbnRlZC1zZWNyZXQ=", id="scheme-behind-scheme"),
        pytest.param("run --max-tokens [--api-key planted-secret] now", id="option-behind-option"),
        pytest.param("run --tokens my-key planted-secret now", id="value-named-like-option"),
        pytest.param("run --api_key x-key planted-secret now", id="underscore-option-behind-option"),
        pytest.param('{\\"token\\": secret: planted-secret', id="label-behind-label"),
    ],
)
def test_key_forms_are_masked(text: str) -> None:
    """Each way a key is written in an error text leaves none of it."""
    shown = journal.mask(text, {})

    assert "planted-secret" not in shown
    assert "abcdefghij" not in shown
    assert "cGxhbnRl" not in shown
    assert "value" not in shown


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("job airig-1797986960-45d1ad done in 12 s", id="job-name"),
        pytest.param("--gpu T4 --timeout 300", id="job-terms"),
        pytest.param("no such file: results/gpu.txt", id="path"),
    ],
)
def test_ordinary_text_stays_readable(text: str) -> None:
    """Words and settings that only look alike are kept for debugging."""
    assert journal.mask(text, {}) == text


def test_longest_read_word_stays() -> None:
    """A word at the documented 1,000 characters is read and kept when no shape matches it."""
    text = f"reply {'.' * 1000} end"

    assert journal.mask(text, {}) == text


@pytest.mark.parametrize(
    "unit",
    [
        pytest.param(".", id="plain-run"),
        pytest.param("token=", id="labels"),
        pytest.param("-key", id="options"),
    ],
)
def test_over_long_word_hides_rest(unit: str) -> None:
    """A word of 1,001 characters is never read: it and all that follows are hidden, what stands before stays."""
    word = (unit * 1001)[:1001]

    assert journal.mask(f"reply 7 {word} token: planted-secret", {}) == "reply 7 [REDACTED]"


def test_credential_value_is_hidden_before_word_limit() -> None:
    """A value with a blank in it that runs into an over-long word is hidden whole, its first word included."""
    text = f"reply planted secret{'.' * 1001}"

    assert journal.mask(text, {"DB_PASSWORD": "planted secret"}) == "reply [REDACTED]"


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(" ".join(["-key" * 250] * 40), id="option-names"),
        pytest.param(" ".join(["-" * 1000] * 400), id="dash-rules"),
        pytest.param("basic fake " * 160_000, id="many-places"),
    ],
)
def test_long_text_is_read_in_usable_time(text: str) -> None:
    """Text whose words all stay inside the limit takes a fraction of the bound, however much of it there is."""
    began = time.perf_counter()

    journal.mask(text, {})

    # Far above what a slow host needs; each case took more than twice as long before its cause was removed.
    assert time.perf_counter() - began < 5


def test_label_value_spelled_like_scheme_is_masked() -> None:
    """A password that is the scheme word itself is a password."""
    assert journal.mask("password=Basic rejected", {}) == "password=[REDACTED] [REDACTED]"


def test_long_trace_keeps_its_end(tmp_path: Path) -> None:
    """A trace over the line limit loses its start, since the last lines name the error."""
    journal.Journal(tmp_path, "status", {}).add("trace", text="first " + "word " * 1000 + "last")

    (kept,) = (tmp_path / "journal").glob("*.jsonl")
    text = json.loads(kept.read_text(encoding="utf-8"))["text"]
    assert text.endswith("last")
    assert "first" not in text
