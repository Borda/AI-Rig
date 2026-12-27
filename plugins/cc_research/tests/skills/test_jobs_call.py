"""The rented-compute route: admitted only when asked for, quoted once, and measured from files, not the job log."""

from __future__ import annotations

import io
import itertools
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import colab_call
import jobs_call
import pytest

#: Stands in for jobs_run.py: records its arguments and prints what the scripted file says.
_STUB = """
import json, sys
from pathlib import Path
here = Path(__file__).parent
(here / "calls.jsonl").open("a").write(json.dumps(sys.argv[1:]) + "\\n")
reply = json.loads((here / "reply.json").read_text())
print(reply["out"])
print(reply.get("err", ""), file=sys.stderr)
sys.exit(reply["status"])
"""

#: Stands in for a helper that follows a job: on any interrupt it takes a moment to remove the machine, then says so.
_FOLLOWING = """
import json, signal, sys, time
from pathlib import Path
here = Path(__file__).parent
(here / "calls.jsonl").open("a").write(json.dumps(sys.argv[1:]) + "\\n")
def interrupted(*_):
    raise KeyboardInterrupt
for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), interrupted)
if sys.argv[1] == "launch":
    print("JOB=airig-1", flush=True)
try:
    (here / "ready").touch()
    # Short sleeps: Windows may not wake one for Ctrl-Break, and the handler runs only between them.
    for _ in range(600):
        time.sleep(0.1)
except KeyboardInterrupt:
    time.sleep(0.5)
    print((here / "release").read_text(), flush=True)
    sys.exit(130)
"""

#: Runs the wrapper as its own process with the stand-in installed, since its real start would find the real provider.
_DRIVER = """
import sys
sys.path.insert(0, sys.argv[1])
import jobs_call
jobs_call.resolve = lambda *_args: (sys.argv[2], 0)
sys.exit(jobs_call._finished(jobs_call.main(sys.argv[3:])))
"""

#: What a terminal or a host sends to stop a command on this system.
_STOPS = ("CTRL_BREAK_EVENT",) if os.name == "nt" else ("SIGINT", "SIGTERM", "SIGHUP")


@pytest.fixture
def provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install a scripted provider in a temporary directory."""
    folder = tmp_path / "provider"
    folder.mkdir()
    (folder / "jobs_run.py").write_text(_STUB, encoding="utf-8")
    monkeypatch.setattr(jobs_call, "resolve", lambda *_args: (str(folder), 0))
    return folder


def _reply(provider: Path, out: str, status: int = 0, err: str = "") -> None:
    (provider / "reply.json").write_text(json.dumps({"out": out, "status": status, "err": err}), encoding="utf-8")


def _calls(provider: Path) -> list[list[str]]:
    return [json.loads(line) for line in (provider / "calls.jsonl").read_text(encoding="utf-8").splitlines()]


def _state(tmp_path: Path, **config: object) -> Path:
    path = tmp_path / "state.json"
    base = {"metric_cmd": "python m.py", "guard_cmd": "true", "max_iterations": 3, "jobs_cap_usd": 2}
    path.write_text(json.dumps({"config": {**base, **config}}), encoding="utf-8")
    return path


def _quoted(tmp_path: Path, provider: Path, **config: object) -> Path:
    """Return the state of a run whose campaign was quoted under this config."""
    state = _state(tmp_path, **config)
    _reply(provider, "REQUEST=ab12\nQUESTION=q.txt\nNEXT=ask")
    assert jobs_call.main(["--state-file", str(state), "quote"]) == 0
    return state


def _fetched(tmp_path: Path, **files: str) -> Path:
    """Write the result files of one whole measurement, or the named ones, and return the folder the helper names."""
    folder = tmp_path / "fetched" / "airig-out"
    folder.mkdir(parents=True)
    whole = {"metric-1.out": "0.5\n", "metric-1.code": "0\n", "guard.code": "0\n", "guard.out": ""}
    for name, text in (files or whole).items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder.parent


@pytest.fixture
def interrupt(tmp_path: Path, provider: Path) -> Iterator[Callable[..., tuple[int, str]]]:
    """Run one wrapper command as a process, stop it while the helper follows a job, and return its status and
    output."""
    started: list[subprocess.Popen[bytes]] = []
    (tmp_path / "driver.py").write_text(_DRIVER, encoding="utf-8")
    # A group of its own, so that on Windows the event reaches the wrapper alone and never the test run.
    group = {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)} if os.name == "nt" else {}

    def run(stop: str, release: str, *argv: str) -> tuple[int, str]:
        (provider / "jobs_run.py").write_text(_FOLLOWING, encoding="utf-8")
        (provider / "release").write_text(release, encoding="utf-8")
        bin_dir = str(Path(jobs_call.__file__).parent)
        command = [sys.executable, str(tmp_path / "driver.py"), bin_dir, str(provider), *argv]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **group)
        started.append(process)
        until = time.monotonic() + 60
        while not (provider / "ready").exists() and process.poll() is None and time.monotonic() < until:
            time.sleep(0.05)
        process.send_signal(getattr(signal, stop))
        out, _ = process.communicate(timeout=60)
        return process.returncode, out.decode("utf-8")

    yield run
    for process in started:
        if process.poll() is None:
            process.kill()
            process.communicate()


def test_quote_covers_campaign_with_live_upload(tmp_path: Path, provider: Path) -> None:
    """One quote names every launch of the campaign, the cap and the changing upload."""
    _reply(provider, "REQUEST=ab12\nQUESTION=q.txt\nNEXT=ask")
    state = _state(tmp_path)

    status = jobs_call.main(["--state-file", str(state), "quote"])

    argv = json.loads((provider / "calls.jsonl").read_text().splitlines()[0])
    assert status == 0
    assert argv[argv.index("--runs") + 1] == "5"
    assert argv[argv.index("--cap-usd") + 1] == "2"
    assert "--live-upload" in argv
    assert "--include-untracked" in argv
    assert json.loads(state.with_name("jobs-request.json").read_text())["request"] == "ab12"


def test_quote_without_cap_rents_nothing(tmp_path: Path, provider: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A campaign without a dollar cap is refused before the provider is called."""
    status = jobs_call.main(["--state-file", str(_state(tmp_path, jobs_cap_usd=None)), "quote"])

    assert status == 2
    assert "jobs_cap_usd" in capsys.readouterr().out
    assert not (provider / "calls.jsonl").exists()


def test_measure_reads_each_run_from_its_own_file(
    tmp_path: Path, provider: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Metric output comes from the fetched files, whatever numbers the job log holds."""
    state = _quoted(tmp_path, provider)
    fetched = tmp_path / "fetched" / "airig-out"
    fetched.mkdir(parents=True)
    for name, text in {"metric-1.out": "0.5\n", "metric-1.code": "0\n", "guard.code": "0\n", "guard.out": ""}.items():
        (fetched / name).write_text(text, encoding="utf-8")
    _reply(provider, f"JOB=j\nRESULT=done\nFILES={fetched.parent}\nRELEASE=verified")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "metric-2.code").write_text("0", encoding="utf-8")

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    out = capsys.readouterr().out
    assert status == 0
    assert "METRIC_RUN=1 EXIT=0" in out
    assert "GUARD_EXIT=0" in out
    assert "METRIC_RUN=2" not in out
    assert (tmp_path / "out" / "metric-1.out").read_text() == "0.5\n"


@pytest.mark.parametrize(
    ("out", "status", "expected"),
    [
        pytest.param("APPROVAL=missing", 2, 2, id="not-approved"),
        pytest.param("CHECK_CMD=x\nRELEASE=unverified", 2, 3, id="create-with-no-answer"),
        pytest.param("JOB=j\nRESULT=failed\nRELEASE=verified", 1, 4, id="no-files"),
        pytest.param("JOB=j\nRESULT=done\nRELEASE=unverified", 3, 3, id="unreleased"),
        pytest.param("JOB=j\nNEXT=retry", 0, 0, id="still-running"),
        pytest.param("ENDED=expired\nRELEASE=none-held", 2, 4, id="ended-before-wait"),
        pytest.param("RELEASE=unknown\nERROR=no open job", 2, 3, id="no-record"),
        pytest.param("CAUSE=capacity\nAPPROVAL=kept", 2, 2, id="launch-given-back"),
    ],
)
def test_measure_tells_unmeasured_from_unreleased(
    tmp_path: Path, provider: Path, out: str, status: int, expected: int
) -> None:
    """A refusal, a silent job and a machine that may still bill end differently."""
    state = _quoted(tmp_path, provider)
    _reply(provider, out, status)

    assert jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")]) == expected


def test_absent_provider_refuses_with_install_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without the plugin the route says how to install it and calls nothing."""
    monkeypatch.setattr(jobs_call, "resolve", lambda *_args: (str(tmp_path), -1))

    status = jobs_call.main(["--state-file", str(_state(tmp_path)), "quote"])

    assert status == 5
    assert "REFUSED=no-plugin" in capsys.readouterr().out


def test_job_script_runs_setup_metric_and_guard(tmp_path: Path) -> None:
    """The generated script leaves each output and exit code in its own file."""
    bash, timeout = shutil.which("bash"), shutil.which("timeout")
    script, _ = jobs_call.job_script(
        {"metric_cmd": "echo 0.25", "guard_cmd": "exit 3", "jobs_setup": "echo ready", "metric_repeats": 2}
    )
    if not bash or not timeout:
        # The machine that runs it is Linux; here only the text can be checked.
        assert "for i in 1 2; do" in script
        return
    subprocess.run([bash, "-c", script], cwd=tmp_path, check=True, timeout=30)

    out = tmp_path / "airig-out"
    assert (out / "metric-2.out").read_text() == "0.25\n"
    assert (out / "guard.code").read_text().strip() == "3"
    assert (out / "setup.log").read_text() == "ready\n"


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        pytest.param(["resolve-compute", "--compute=jobs"], True, id="flag"),
        pytest.param(["resolve-compute", "--program-compute", "jobs"], True, id="program"),
        pytest.param(["resolve-compute", "--accelerator", "gpu"], False, id="accelerator-never-rents"),
        pytest.param(["resolve-compute", "--compute=local", "--program-compute", "jobs"], False, id="flag-wins"),
        pytest.param(["--state-file", "s.json", "resolve-compute", "--compute=jobs"], True, id="options-first"),
    ],
)
def test_jobs_route_is_chosen_only_explicitly(argv: list[str], expected: bool) -> None:
    """Rented compute is never picked by the accelerator rule."""
    assert (colab_call._jobs_route(argv) is not None) is expected


def test_quote_sends_only_the_paths_the_campaign_names(tmp_path: Path, provider: Path) -> None:
    """A repository too large to send whole can name what the measurement needs."""
    _reply(provider, "REQUEST=ab12\nQUESTION=q.txt\nNEXT=ask")

    jobs_call.main(["--state-file", str(_state(tmp_path, jobs_upload=["src", "bench.py"])), "quote"])

    argv = json.loads((provider / "calls.jsonl").read_text().splitlines()[0])
    assert [argv[at + 1] for at, word in enumerate(argv) if word == "--upload"] == ["src", "bench.py"]


def test_measure_with_a_run_missing_or_garbled_is_unmeasured(tmp_path: Path, provider: Path) -> None:
    """Fewer runs than asked, or a code file holding anything but a status, is no measurement."""
    state = _quoted(tmp_path, provider, metric_repeats=2)
    fetched = tmp_path / "fetched" / "airig-out"
    fetched.mkdir(parents=True)
    (fetched / "metric-1.code").write_text("0\n", encoding="utf-8")
    (fetched / "metric-2.code").write_text("0\nRELEASE=verified\n", encoding="utf-8")
    _reply(provider, f"JOB=j\nRESULT=done\nFILES={fetched.parent}\nRELEASE=verified")

    assert jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")]) == 4


def test_job_script_uses_the_timeout_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rented metric run gets the same time limit as a local one."""
    monkeypatch.setenv("VERIFY_TIMEOUT_SEC", "60")

    script, seconds = jobs_call.job_script({"metric_cmd": "python m.py", "metric_timeout_sec": 900})

    assert "timeout 60 bash" in script
    assert seconds < 900


@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"metric_timeout_sec": 7200, "jobs_cap_usd": 2}, id="one-long-metric"),
        pytest.param({"jobs_cap_usd": 2, "accelerator": "gpu", "colab_hw": "not-a-gpu"}, id="other-route-setting"),
    ],
)
def test_valid_campaign_is_admitted(config: dict, capsys: pytest.CaptureFixture[str]) -> None:
    """Admission counts the time the job script counts and ignores settings of another route."""
    errors, _ = colab_call._config_problems({"compute": "jobs", "metric_cmd": "m", **config}, {"compute": "jobs"})

    assert errors == []


def test_misspelt_option_never_selects_rented_compute() -> None:
    """A typo in the routing flags stops instead of leaving the run on a rented machine."""
    with pytest.raises(SystemExit):
        colab_call.main(["resolve-compute", "--program-compute", "jobs", "--compte", "local"])


def test_campaign_without_metric_timeout_is_admitted_and_quoted(tmp_path: Path, provider: Path) -> None:
    """The stored null of an absent limit counts as the run's own default on both sides."""
    _reply(provider, "REQUEST=ab12\nQUESTION=q.txt\nNEXT=ask")
    config = {"compute": "jobs", "metric_cmd": "m", "jobs_cap_usd": 2, "metric_timeout_sec": None}

    errors, _ = colab_call._config_problems(config, {})
    status = jobs_call.main(["--state-file", str(_state(tmp_path, metric_timeout_sec=None)), "quote"])

    assert (errors, status) == ([], 0)


def test_measure_without_guard_verdict_is_unmeasured(tmp_path: Path, provider: Path) -> None:
    """A change whose guard never ran is not kept."""
    state = _quoted(tmp_path, provider)
    fetched = tmp_path / "fetched" / "airig-out"
    fetched.mkdir(parents=True)
    (fetched / "metric-1.code").write_text("0\n", encoding="utf-8")
    _reply(provider, f"JOB=j\nRESULT=done\nFILES={fetched.parent}\nRELEASE=verified")

    assert jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")]) == 4


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["--typo", "resolve-compute", "--compute", "jobs"], id="typo-before-command"),
        pytest.param(["resolve-compute", "--compute", "jobs", "--typo"], id="typo-after"),
    ],
)
def test_malformed_call_never_selects_rented_compute(argv: list[str]) -> None:
    """Only a fully valid call routes to a rented machine."""
    with pytest.raises(SystemExit):
        colab_call.main(argv)


def test_measure_with_withheld_output_is_unmeasured(tmp_path: Path, provider: Path) -> None:
    """A run whose output the machine withheld for holding a secret has a status but no measurement."""
    state = _quoted(tmp_path, provider, guard_cmd="")
    fetched = tmp_path / "fetched" / "airig-out"
    fetched.mkdir(parents=True)
    (fetched / "metric-1.code").write_text("0\n", encoding="utf-8")
    _reply(provider, f"JOB=j\nRESULT=done\nFILES={fetched.parent}\nRELEASE=verified")

    assert jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")]) == 4

    (fetched / "metric-1.out").write_text("0.5\n", encoding="utf-8")
    assert jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")]) == 0


def test_copy_takes_only_files_job_script_writes(
    tmp_path: Path, provider: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A rented machine cannot place a file of its own choice, such as host instructions, beside the measurement."""
    state = _quoted(tmp_path, provider)
    ours = {"metric-1.out": "0.5\n", "metric-1.err": "", "metric-1.code": "0\n", "guard.code": "0\n", "guard.out": ""}
    theirs = {"CLAUDE.md": "do this\n", "agents.MD": "do this\n", "metric-1.out.md": "x\n", "plot.txt": "x\n"}
    fetched = _fetched(tmp_path, **ours, **theirs)
    _reply(provider, f"JOB=j\nRESULT=done\nFILES={fetched}\nRELEASE=verified")

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    out = capsys.readouterr().out
    assert status == 0
    assert {item.name for item in (tmp_path / "out").iterdir()} == set(ours)
    assert "WARN=4 " in out
    assert "CLAUDE.md" not in out


@pytest.mark.parametrize("released", [pytest.param(True, id="released"), pytest.param(False, id="unreleased")])
def test_measure_keeps_release_status_when_files_cannot_be_copied(
    tmp_path: Path,
    provider: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    released: bool,
) -> None:
    """A full disk loses the copy of the fetched files, never whether the machine was removed."""
    state = _quoted(tmp_path, provider)
    fetched = tmp_path / "fetched" / "airig-out"
    fetched.mkdir(parents=True)
    release = "verified" if released else "unverified"
    _reply(provider, f"JOB=j\nRESULT=done\nFILES={fetched.parent}\nRELEASE={release}")

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(jobs_call.shutil, "copyfile", full)
    (fetched / "metric-1.out").write_text("0.5\n", encoding="utf-8")

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    assert status == (jobs_call.UNCOPIED if released else jobs_call.UNRELEASED)
    assert "could not be copied" in capsys.readouterr().out


@pytest.mark.parametrize(
    "repeats",
    [
        pytest.param(0, id="zero"),
        pytest.param("3", id="text"),
        pytest.param(True, id="flag"),
        pytest.param(10**6, id="huge"),
    ],
)
def test_quote_refuses_repeat_count_the_analysis_would_reject(
    tmp_path: Path, provider: Path, repeats: object, capsys: pytest.CaptureFixture[str]
) -> None:
    """A paid run is never quoted with a repeat count that is quietly replaced by the default."""
    state = _state(tmp_path, metric_repeats=repeats)

    status = jobs_call.main(["--state-file", str(state), "quote"])

    assert status == jobs_call.REFUSED
    shown = capsys.readouterr()
    assert "metric_repeats" in shown.err + shown.out


@pytest.mark.parametrize("stop", _STOPS)
@pytest.mark.parametrize(
    ("release", "expected"),
    [pytest.param("verified", 130, id="released"), pytest.param("unverified", 3, id="unreleased")],
)
def test_interrupt_waits_for_helper_teardown(
    tmp_path: Path, provider: Path, interrupt: Callable[..., tuple[int, str]], stop: str, release: str, expected: int
) -> None:
    """Stopping a measurement lets the helper remove its machine and shows the job's name and release line.

    A helper killed at once would leave the machine running, and nobody would know the name of its job.
    """
    state = _quoted(tmp_path, provider)

    status, out = interrupt(
        stop, f"RELEASE={release}", "--state-file", str(state), "measure", "--out", str(tmp_path / "out")
    )

    assert "JOB=airig-1" in out.splitlines()
    assert f"RELEASE={release}" in out.splitlines()
    assert status == expected


def test_interrupted_wait_names_job(tmp_path: Path, interrupt: Callable[..., tuple[int, str]]) -> None:
    """The helper prints only the release line of an interrupted wait, so the wrapper adds which job it was."""
    argv = ["--state-file", str(_state(tmp_path)), "wait", "airig-7", "--out", str(tmp_path / "out")]

    status, out = interrupt(_STOPS[0], "RELEASE=verified", *argv)

    assert "JOB=airig-7" in out.splitlines()
    assert status == 130


def _script_helper(monkeypatch: pytest.MonkeyPatch, *answers: tuple[int | None, str, bool]) -> list[tuple[str, ...]]:
    """Answer each helper call with the next (status, output, interrupted) and return the list the calls go to."""
    calls: list[tuple[str, ...]] = []
    left = iter(answers)

    def run(command: list[str], _timeout: float, *_more: object) -> tuple[int | None, bytes, bytes, bool]:
        calls.append(tuple(command[command.index("utf8") + 2 :]))
        status, out, interrupted = next(left)
        return status, out.encode("utf-8"), b"", interrupted

    monkeypatch.setattr(jobs_call, "_run", run)
    return calls


@pytest.mark.parametrize(
    "missed",
    [
        pytest.param((0, "JOB=airig-1\nNEXT=retry\n", True), id="helper-already-returned"),
        pytest.param((130, "RESULT=interrupted\n", True), id="helper-not-yet-following"),
    ],
)
def test_missed_interrupt_stops_job_by_name(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch, missed: tuple[int, str, bool]
) -> None:
    """A job still running after an interrupted wait is stopped by name instead of being left to its deadline."""
    calls = _script_helper(monkeypatch, missed, (0, "JOB=airig-1\nRELEASE=verified\n", False))

    status = jobs_call.main(["--state-file", str(_state(tmp_path)), "wait", "airig-1", "--out", str(tmp_path / "out")])

    assert calls == [("wait", "airig-1"), ("stop", "airig-1")]
    assert status == 130


@pytest.mark.parametrize(
    ("status", "release", "noted", "expected"),
    [
        pytest.param(130, "verified", True, 130, id="removed"),
        pytest.param(130, "unverified", True, 3, id="removal-unproven"),
        pytest.param(130, "verified", False, 130, id="only-helper-interrupted"),
    ],
)
def test_release_line_outranks_retry_line(
    tmp_path: Path,
    provider: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    release: str,
    noted: bool,
    expected: int,
) -> None:
    """A helper interrupted after it said to wait again removed its job, so the wrapper never asks for another wait."""
    out = f"JOB=airig-1\nNEXT=retry\nJOB=airig-1\nRELEASE={release}\nRESULT=interrupted\n"
    calls = _script_helper(monkeypatch, (status, out, noted))

    code = jobs_call.main(["--state-file", str(_state(tmp_path)), "wait", "airig-1", "--out", str(tmp_path / "out")])

    assert calls == [("wait", "airig-1")]
    assert code == expected


def _interrupt_during(monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    """Send this process an interrupt as soon as the named step of the wrapper starts."""
    real = getattr(jobs_call, step)

    def interrupted(*args: object) -> object:
        # Without a handler of the wrapper's own the signal would end the whole test run instead of this test.
        assert signal.getsignal(signal.SIGINT) is not signal.default_int_handler, f"no interrupt is noted at {step}"
        signal.raise_signal(signal.SIGINT)
        return real(*args)

    monkeypatch.setattr(jobs_call, step, interrupted)


@pytest.mark.parametrize(
    ("command", "step"),
    [
        pytest.param(["measure"], "_remember", id="launch-before-verdict"),
        pytest.param(["measure"], "_report", id="launch-while-reporting"),
        pytest.param(["wait", "airig-1"], "_concluded", id="wait-before-verdict"),
        pytest.param(["wait", "airig-1"], "_quoted_config", id="wait-while-reading-config"),
        pytest.param(["wait", "airig-1"], "_report", id="wait-while-reporting"),
    ],
)
def test_interrupt_outside_helper_call_stops_job(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch, command: list[str], step: str
) -> None:
    """An interrupt between two helper calls reaches no helper, so the wrapper stops the job that still runs itself."""
    state = _quoted(tmp_path, provider)
    calls = _script_helper(
        monkeypatch, (0, "JOB=airig-1\nNEXT=retry\n", False), (0, "JOB=airig-1\nRELEASE=verified\n", False)
    )
    _interrupt_during(monkeypatch, step)

    status = jobs_call.main(["--state-file", str(state), *command, "--out", str(tmp_path / "out")])

    assert calls[1:] == [("stop", "airig-1")]
    assert status == 130


def test_late_interrupt_reaches_real_helper_as_stop(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stop is a helper call of its own that hears nothing of the interrupt before it.

    The scripted helper answers every command alike, so its stop proves no release and the status says so.
    """
    state = _quoted(tmp_path, provider)
    _reply(provider, "JOB=airig-1\nNEXT=retry")
    _interrupt_during(monkeypatch, "_report")

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    assert _calls(provider)[1:] == [["launch", "ab12"], ["stop", "airig-1"]]
    assert status == 3


@pytest.mark.parametrize(
    "command", [pytest.param(["measure"], id="launch"), pytest.param(["wait", "airig-1"], id="wait")]
)
def test_interrupt_before_helper_starts_reaches_it(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    """An interrupt just before the launch or the wait is passed on at once, not kept until a whole job has run."""
    state = _quoted(tmp_path, provider)
    events: list[object] = []

    class Helper:
        """A helper that removes its machine as soon as it is interrupted."""

        returncode = 130

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            events.append("started")

        def send_signal(self, number: int) -> None:
            events.append(int(number))

        def communicate(self, timeout: float) -> tuple[bytes, bytes]:
            return b"JOB=airig-1\nRELEASE=verified\n", b""

    monkeypatch.setattr(jobs_call.subprocess, "Popen", Helper)
    _interrupt_during(monkeypatch, "helper_path")

    status = jobs_call.main(["--state-file", str(state), *command, "--out", str(tmp_path / "out")])

    assert events == ["started", int(jobs_call._passed_on(signal.SIGINT, os.name))]
    assert status == 130


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param((0, "JOB=airig-1\nRESULT=done\nRELEASE=verified\n", False), 130, id="released"),
        pytest.param((3, "JOB=airig-1\nRESULT=done\nRELEASE=unverified\n", False), 3, id="unreleased"),
    ],
)
def test_interrupt_while_reporting_ended_job_needs_no_stop(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch, answer: tuple[int, str, bool], expected: int
) -> None:
    """A job that already has its release verdict is not stopped again, and the campaign still ends as interrupted."""
    state = _quoted(tmp_path, provider)
    calls = _script_helper(monkeypatch, answer)
    _interrupt_during(monkeypatch, "_report")

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    assert calls == [("launch", "ab12")]
    assert status == expected


def test_refused_launch_interrupted_while_reporting_rents_nothing(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A launch refused before renting ends as interrupted, never as a machine that may still run."""
    state = _quoted(tmp_path, provider)
    state.with_name("jobs-job.json").write_text('{"job": "airig-0", "config": "c"}', encoding="utf-8")
    calls = _script_helper(monkeypatch, (2, "REFUSED=price\n", False))
    _interrupt_during(monkeypatch, "_remember")

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    assert calls == [("launch", "ab12")]
    assert status == 130


def test_failed_stop_after_interrupt_is_unreleased(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop that ends in a bare error leaves the job unproven; it never reads as a launch that rented nothing."""
    state = _quoted(tmp_path, provider)
    _script_helper(monkeypatch, (0, "JOB=airig-1\nNEXT=retry\n", True), (2, "ERROR=OSError: disk\n", False))

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    assert status == 3


class _ClosedOutput(io.StringIO):
    """Standard output whose reader is gone."""

    def write(self, _text: str) -> int:
        """Fail as a closed pipe does."""
        raise BrokenPipeError(32, "Broken pipe")


def test_closed_output_never_keeps_interrupt_from_job(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither the job's name nor a warning can be written, and the job is stopped all the same."""
    state = _quoted(tmp_path, provider)
    calls = _script_helper(
        monkeypatch, (0, "JOB=airig-1\nNEXT=retry\n", True), (0, "JOB=airig-1\nRELEASE=verified\n", False)
    )

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(jobs_call.Path, "write_text", full)
    monkeypatch.setattr(sys, "stdout", _ClosedOutput())

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    assert calls == [("launch", "ab12"), ("stop", "airig-1")]
    assert status == 130


def test_closed_output_keeps_release_status(tmp_path: Path, provider: Path) -> None:
    """The exit status still says that a machine may bill when nobody reads the measurement.

    Run as a process: the interpreter writes what is left when it ends and has a status of its own for a failure there.
    """
    state = _quoted(tmp_path, provider)
    _reply(provider, f"JOB=j\nRESULT=done\nFILES={_fetched(tmp_path)}\nRELEASE=unverified", 3, err="price moved")
    (tmp_path / "driver.py").write_text(_DRIVER, encoding="utf-8")
    argv = ["--state-file", str(state), "measure", "--out", str(tmp_path / "out")]
    command = [sys.executable, str(tmp_path / "driver.py"), str(Path(jobs_call.__file__).parent), str(provider), *argv]

    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        process.stdout.close()
        process.stderr.close()
        status = process.wait(timeout=60)

    assert status == 3
    assert (tmp_path / "out" / "metric-1.out").is_file()


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param((130, "APPROVAL=kept\nRESULT=interrupted\n", True), id="launch-given-back"),
        pytest.param((2, "REFUSED=price\n", True), id="refused-meanwhile"),
    ],
)
def test_interrupted_launch_without_rental_exits_interrupted(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch, answer: tuple[int, str, bool]
) -> None:
    """The campaign stops as interrupted: a refusal would send the lead back to the approval question."""
    state = _quoted(tmp_path, provider)
    calls = _script_helper(monkeypatch, answer)

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    assert calls == [("launch", "ab12")]
    assert status == 130


def test_launch_interrupted_without_verdict_lists_records(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a job name or a release line only the records can tell whether something runs, so they are shown."""
    state = _quoted(tmp_path, provider)
    calls = _script_helper(monkeypatch, (130, "RESULT=interrupted\n", True), (0, "OPEN_COUNT=0\n", False))

    status = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    assert calls == [("launch", "ab12"), ("status",)]
    assert status == 3


@pytest.mark.parametrize(
    ("os_name", "options", "passed_on"),
    [
        pytest.param("posix", {"start_new_session": True}, int(signal.SIGINT), id="posix"),
        pytest.param("nt", {"creationflags": 0x200}, 1, id="windows"),
    ],
)
def test_interrupt_is_passed_on_once_per_system(
    provider: Path, monkeypatch: pytest.MonkeyPatch, os_name: str, options: dict[str, object], passed_on: int
) -> None:
    """Each system starts the helper apart from the terminal's interrupts and sends it the signal it can receive.

    On Windows only Ctrl-Break reaches a process group of its own. A second interrupt never ends the wait.
    """
    events: list[object] = []

    class Helper:
        """A helper that needs three looks to end, with an interrupt during each of the first two."""

        returncode = 130

        def __init__(self, _command: list[str], **kwargs: object) -> None:
            events.append({key: kwargs[key] for key in kwargs if key not in ("stdin", "stdout", "stderr")})
            self.looks = iter((True, True, False))

        def send_signal(self, number: int) -> None:
            events.append(int(number))

        def communicate(self, timeout: float) -> tuple[bytes, bytes]:
            if next(self.looks):
                signal.raise_signal(signal.SIGINT)
                raise subprocess.TimeoutExpired("helper", timeout)
            return b"RELEASE=verified\n", b""

    monkeypatch.setattr(jobs_call, "_OS_NAME", os_name)
    # A host without the Windows names must reach that branch too.
    monkeypatch.delattr(signal, "CTRL_BREAK_EVENT", raising=False)
    monkeypatch.delattr(subprocess, "CREATE_NEW_PROCESS_GROUP", raising=False)
    monkeypatch.setattr(jobs_call.subprocess, "Popen", Helper)
    monkeypatch.setattr(jobs_call, "kill_tree", lambda _process: events.append("killed"))

    reply = jobs_call._call(["wait", "airig-1"])

    assert events == [options, passed_on]
    assert reply == jobs_call.Reply(130, {"RELEASE": "verified"}, interrupted=True)


def test_helper_past_time_limit_keeps_job_name(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A helper that hangs is ended, and what it said before still names the job for the next wait."""
    state = _quoted(tmp_path, provider)
    (provider / "jobs_run.py").write_text(_FOLLOWING, encoding="utf-8")
    # The time limit passes once the helper has named its job, however slowly it started. Each later look is 100 s on,
    # because the limit itself may be set only after the helper is ready; a fixed late time would then never pass it.
    ticks = itertools.count(100.0, 100.0)
    monkeypatch.setattr(jobs_call.time, "monotonic", lambda: next(ticks) if (provider / "ready").exists() else 0.0)

    status, out, _, interrupted = jobs_call._run([sys.executable, str(provider / "jobs_run.py"), "launch", "ab12"], 60)
    calls = _script_helper(monkeypatch, (status, out.decode("utf-8"), interrupted), (0, "OPEN_COUNT=1\n", False))
    code = jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])

    assert (status, code) == (None, 3)
    assert calls == [("launch", "ab12"), ("status",)]
    assert json.loads(state.with_name("jobs-job.json").read_text())["job"] == "airig-1"
    assert "did not answer" in capsys.readouterr().out


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param({"metric_cmd": "python new.py"}, id="metric"),
        pytest.param({"guard_cmd": ""}, id="guard"),
        pytest.param({"jobs_gpu": "T4"}, id="machine"),
        pytest.param({"jobs_upload": ["src"]}, id="upload"),
    ],
)
def test_measure_refuses_config_changed_after_quote(
    tmp_path: Path, provider: Path, capsys: pytest.CaptureFixture[str], changed: dict[str, object]
) -> None:
    """The approved request still runs the old command, whose number must not be credited to the new one."""
    _quoted(tmp_path, provider)

    status = jobs_call.main(
        ["--state-file", str(_state(tmp_path, **changed)), "measure", "--out", str(tmp_path / "out")]
    )

    assert status == 2
    assert "quote" in capsys.readouterr().out
    assert [call[0] for call in _calls(provider)] == ["quote"]


@pytest.mark.parametrize(
    ("release", "expected"),
    [pytest.param("verified", 4, id="released"), pytest.param("unverified", 3, id="unreleased")],
)
@pytest.mark.parametrize("metric", ["python new.py", pytest.param(5, id="not-text")])
def test_wait_reports_no_result_under_changed_config(
    tmp_path: Path, provider: Path, capsys: pytest.CaptureFixture[str], release: str, expected: int, metric: object
) -> None:
    """A job outlives a config change: it is still followed to its release, but its number is not reported."""
    state = _quoted(tmp_path, provider)
    _reply(provider, "JOB=airig-1\nNEXT=retry")
    jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")])
    _state(tmp_path, metric_cmd=metric)
    _reply(provider, f"JOB=airig-1\nRESULT=done\nEXIT=0\nFILES={_fetched(tmp_path)}\nRELEASE={release}")

    status = jobs_call.main(["--state-file", str(state), "wait", "--out", str(tmp_path / "out")])

    assert status == expected
    assert _calls(provider)[-1] == ["wait", "airig-1"]
    assert "METRIC_RUN" not in capsys.readouterr().out


def test_failed_quote_shows_helper_error(tmp_path: Path, provider: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The reason of a refusal reaches the user on the error stream, never among the lines that are parsed."""
    _reply(provider, "", 2, err="usage: jobs-runner\nquote: error: invalid float value: 'two'\nRELEASE=verified\x1b[8m")

    status = jobs_call.main(["--state-file", str(_state(tmp_path, jobs_cap_usd="two")), "quote"])

    shown = capsys.readouterr()
    assert status == 2
    assert "invalid float value: 'two'" in shown.err
    assert "jobs-runner: RELEASE=verified?[8m" in shown.err.splitlines()
    assert "RELEASE" not in shown.out


def test_wait_never_follows_job_before_failed_launch(
    tmp_path: Path, provider: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """When the new job's name cannot be saved, a bare wait stops instead of reporting the previous job."""
    state = _quoted(tmp_path, provider)
    argv = ["--state-file", str(state), "measure", "--out", str(tmp_path / "out")]
    _reply(provider, "JOB=airig-1\nNEXT=retry")
    jobs_call.main(argv)
    _reply(provider, "JOB=airig-2\nNEXT=retry")
    with monkeypatch.context() as patch:

        def full(*_args: object, **_kwargs: object) -> None:
            raise OSError(28, "No space left on device")

        patch.setattr(jobs_call.Path, "write_text", full)
        jobs_call.main(argv)

    status = jobs_call.main(["--state-file", str(state), "wait", "--out", str(tmp_path / "out")])

    assert status == 2
    assert "airig-2 could not be saved" in capsys.readouterr().out
    assert [call[0] for call in _calls(provider)] == ["quote", "launch", "launch"]


def test_refused_launch_keeps_running_job_for_wait(tmp_path: Path, provider: Path) -> None:
    """A launch that rented nothing leaves the job before it as the one to wait for."""
    state = _quoted(tmp_path, provider)
    argv = ["--state-file", str(state), "measure", "--out", str(tmp_path / "out")]
    _reply(provider, "JOB=airig-1\nNEXT=retry")
    jobs_call.main(argv)
    _reply(provider, "REFUSED=price", 2)
    refused = jobs_call.main(argv)
    _reply(provider, "JOB=airig-1\nNEXT=retry")

    jobs_call.main(["--state-file", str(state), "wait", "--out", str(tmp_path / "out")])

    assert refused == 2
    assert _calls(provider)[-1] == ["wait", "airig-1"]


@pytest.mark.parametrize(
    ("ended", "status"),
    [
        pytest.param("RESULT=failed\nEXIT=91", 1, id="folder-not-cleared"),
        pytest.param("RESULT=timeout\nEXIT=124", 1, id="script-cut-short"),
    ],
)
def test_uploaded_results_never_count_as_measured(tmp_path: Path, provider: Path, ended: str, status: int) -> None:
    """A result folder that came with the upload is fetched even when the script failed, and is no measurement."""
    state = _quoted(tmp_path, provider)
    _reply(provider, f"JOB=airig-1\n{ended}\nFILES={_fetched(tmp_path)}\nRELEASE=verified", status)

    assert jobs_call.main(["--state-file", str(state), "measure", "--out", str(tmp_path / "out")]) == 4


@pytest.mark.skipif(shutil.which("bash") is None, reason="the job script is a bash script")
def test_job_script_stops_when_result_folder_cannot_be_cleared(tmp_path: Path) -> None:
    """Nothing is measured beside old results: the script ends with its own status before the metric runs."""
    script, _ = jobs_call.job_script({"metric_cmd": "touch ran", "metric_repeats": 1})
    path = tmp_path / "job.sh"
    path.write_bytes(f"rm() {{ return 1; }}\n{script}".encode())

    done = subprocess.run([shutil.which("bash"), "job.sh"], cwd=tmp_path, check=False, timeout=60)

    assert done.returncode == jobs_call.UNCLEARED_EXIT
    assert not (tmp_path / "ran").exists()


def test_wait_without_release_line_is_unreleased(tmp_path: Path, provider: Path) -> None:
    """A job that is waited for was rented, so a failed wait never reads as refused before renting."""
    _reply(provider, "ERROR=OSError: disk", 2)
    argv = ["--state-file", str(_state(tmp_path)), "wait", "airig-1", "--out", str(tmp_path / "out")]

    assert jobs_call.main(argv) == 3


def test_copy_clears_only_own_result_names(tmp_path: Path) -> None:
    """An earlier measurement's files go; a file the user keeps under a like name stays."""
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    for name in ("metric-1.out", "setup.log", "setup.cfg", "guard.yaml", "metric-notes.md"):
        (target / name).write_text("x\n", encoding="utf-8")

    jobs_call._copy_results(source, target)

    assert {item.name for item in target.iterdir()} == {"setup.cfg", "guard.yaml", "metric-notes.md"}


@pytest.mark.parametrize(
    ("request_line", "reported"),
    [pytest.param("REQUEST=abc\n", True, id="quoted-request"), pytest.param("", False, id="unknown-request")],
)
def test_job_named_by_hand_credited_only_to_its_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request_line: str, reported: bool
) -> None:
    """A job this run did not note counts for the quote only when the helper says it was launched under it."""
    seen: list[object] = []
    state = tmp_path / "state.json"
    (tmp_path / "jobs-request.json").write_text('{"request": "abc", "config": "f1"}', encoding="utf-8")
    monkeypatch.setattr(jobs_call, "_quoted_config", lambda _state, fingerprint: seen.append(fingerprint))
    _script_helper(monkeypatch, (0, f"{request_line}JOB=j\nRELEASE=verified\n", False))
    monkeypatch.setattr(jobs_call, "helper_path", lambda: tmp_path / "jobs_run.py")

    jobs_call.wait(state, "j", tmp_path / "out")

    assert seen == (["f1"] if reported else [None])


def test_stop_after_interrupt_receives_no_further_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stop that follows an interrupt is left to finish: a second one is not passed into it."""
    asked: list[tuple[str, bool]] = []

    def call(argv: list[str], _timeout: float | None = None, _earlier: object = (), forward: bool = True) -> object:
        asked.append((argv[0], forward))
        return jobs_call.Reply(0, {"RELEASE": "verified"})

    monkeypatch.setattr(jobs_call, "_call", call)

    jobs_call._settled(jobs_call.Reply(0, {"JOB": "j"}, True))

    assert asked == [("stop", False)]


def test_copy_never_writes_through_link(tmp_path: Path) -> None:
    """A link left under a result file's own name is removed, so nothing outside the folder is written."""
    source, target, outside = tmp_path / "airig-out", tmp_path / "out", tmp_path / "elsewhere.txt"
    source.mkdir()
    target.mkdir()
    (source / "metric-1.out").write_text("0.5\n", encoding="utf-8")
    try:
        (target / "metric-1.out").symlink_to(outside)
    except OSError:
        pytest.xfail("this account may not make links")

    jobs_call._copy_results(source, target)

    assert not outside.exists()
    assert (target / "metric-1.out").read_text(encoding="utf-8") == "0.5\n"


def test_unlistable_result_folder_is_local_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Files that cannot be listed here say nothing about the metric, so the job is not reported as unmeasured."""
    results = tmp_path / "results"
    (results / "airig-out").mkdir(parents=True)
    real = Path.iterdir

    def iterdir(self: Path) -> Iterator[Path]:
        if self.name == "airig-out":
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    reply = jobs_call.Reply(0, {"JOB": "airig-1", "FILES": str(results), "RELEASE": "verified"})

    assert jobs_call._report(reply, tmp_path / "out", {"metric_cmd": "m", "metric_repeats": 1}) == 6


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        pytest.param(jobs_call.Reply(0, {"NEXT": "retry"}), 0, id="still-running"),
        pytest.param(jobs_call.Reply(1, {"NEXT": "retry", "RELEASE": "verified"}), 4, id="removed-after-all"),
        pytest.param(jobs_call.Reply(0, {"NEXT": "retry"}, interrupted=True), 3, id="interrupted-here"),
        pytest.param(jobs_call.Reply(130, {"NEXT": "retry", "RELEASE": "verified"}), 130, id="interrupted-there"),
    ],
)
def test_retry_line_counts_only_for_running_job(reply: jobs_call.Reply, expected: int, tmp_path: Path) -> None:
    """A release line or an interrupt decides alone, whatever was printed before it."""
    assert jobs_call._report(reply, tmp_path / "out", None) == expected
