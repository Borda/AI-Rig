"""The CLI seam, result lines and exit footer, failure classification, local probes, guidance and compute resolution."""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest import mock

import colab_run
import pytest
from _colab import app as colab_app
from _colab_env import _keeps_exec_bits, _symlinks_supported
from _colab_fakes import DEFAULT_COMMANDS, PROFILE_CMD, SETUP_CMD, Harness, deliver, make_harness, record_handlers

_HELPER = Path(__file__).resolve().parents[1] / "bin" / "colab_run.py"
_PROCESS_GROUPS = pytest.mark.skipif(not hasattr(os, "killpg"), reason="host has no process groups")
_LIVE = pytest.mark.skipif(
    os.environ.get("AIRIG_COLAB_LIVE") != "1", reason="set AIRIG_COLAB_LIVE=1 to call the real, signed-in Colab CLI"
)
#: Starts a child, publishes its pid in one step, then outlives every wait of these tests, as the child does.
_GROUP_PARENT = """import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
with open(sys.argv[1] + ".new", "w") as handle:
    handle.write(str(child.pid))
os.replace(sys.argv[1] + ".new", sys.argv[1])
time.sleep(300)
"""
_FAKE_UVX = """import json, os, sys
with open(os.environ["FAKE_UVX_LOG"], "w") as handle:
    json.dump({"argv": sys.argv[1:], "stdin": sys.stdin.read(), "browser": os.environ.get("BROWSER")}, handle)
print("Current balance: 5.00 compute units")
print("Usage rate: 0.00/hr")
print("Active assignments: 0")
"""


def _runs_shebang_scripts() -> bool:
    """Probe whether this host executes a script through its shebang line."""
    with tempfile.TemporaryDirectory() as folder:
        script = Path(folder) / "probe"
        script.write_text(f"#!{sys.executable}\nprint('ok')\n", encoding="utf-8")
        script.chmod(0o755)
        try:
            proc = subprocess.run([str(script)], capture_output=True, timeout=60, check=False)
        except OSError:
            return False
        return proc.stdout.strip() == b"ok"


_SHEBANG = pytest.mark.skipif(not _runs_shebang_scripts(), reason="host cannot run shebang scripts")
#: The deploy cell is Linux VM code; running it locally needs directory symlinks and executable bits.
_LINUX_LIKE_VM = pytest.mark.skipif(
    not (_symlinks_supported() and _keeps_exec_bits()), reason="host lacks symlinks or executable bits"
)


def _popen_waiting_for(started: Path, then: Callable[[], object] = lambda: None) -> type[subprocess.Popen]:
    """Return a ``Popen`` that begins to wait for its child only once ``started`` exists, then calls ``then``.

    A time limit or a signal counted from the launch would race the child's start-up on a loaded machine.
    """

    class WaitingPopen(subprocess.Popen):
        """Start for real, but hold back the first wait until the child is known to run."""

        def communicate(self, *args: object, **kwargs: object) -> tuple[bytes, bytes]:
            """Wait for the child's file, then wait for the child as asked."""
            give_up = time.monotonic() + 60
            while not started.exists():
                assert time.monotonic() < give_up, "the child never started"
                time.sleep(0.05)
            then()
            return super().communicate(*args, **kwargs)

    return WaitingPopen


@pytest.fixture
def _alarm_terminates() -> Iterator[None]:
    """Make SIGALRM raise ``Terminated`` as the helper's termination handler does; restore timer and handler."""

    def terminate(signum: int, _frame: object) -> None:
        """Stand in for the helper's termination handler."""
        raise colab_run.Terminated(signum)

    previous = signal.signal(signal.SIGALRM, terminate)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, previous)


def _process_gone(pid: int, wait_s: float = 60.0) -> bool:
    """Poll until a process no longer exists; the limit is far below the time the process would live by itself."""
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


class TestSpawn:
    """The default runner closes standard input and kills the whole process group at its time limit."""

    @mock.patch("subprocess.Popen", autospec=True)
    def test_spawn_binds_program_to_child_path(self, popen: mock.Mock, tmp_path: Path) -> None:
        """The process receives the absolute executable found in the child's search path."""
        tool = tmp_path / "probe.exe"
        tool.touch(mode=0o755)
        popen.return_value.communicate.return_value = (b"", b"")
        popen.return_value.returncode = 0
        result = colab_run.spawn(["probe.exe", "arg"], 30, {**os.environ, "PATH": str(tmp_path)})
        assert result.code == 0
        assert popen.call_args.args[0] == [str(tool), "arg"]
        popen.return_value.communicate.assert_called_once_with(timeout=30)

    @mock.patch("subprocess.Popen", autospec=True)
    def test_missing_program_returns_127_without_launch(self, popen: mock.Mock, tmp_path: Path) -> None:
        """Failed lookup reports the original program name and leaves no launch to the OS."""
        result = colab_run.spawn(["missing-tool"], 30, {**os.environ, "PATH": str(tmp_path)})
        assert result.code == 127
        assert result.stderr.startswith("cannot start missing-tool:")
        popen.assert_not_called()

    @_PROCESS_GROUPS
    def test_timeout_kills_whole_process_group(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A grandchild of a timed-out call dies with it, so no ``colab`` child of ``uvx`` outlives its call."""
        pid_file = tmp_path / "pid"
        monkeypatch.setattr(subprocess, "Popen", _popen_waiting_for(pid_file))
        result = colab_run.spawn([sys.executable, "-c", _GROUP_PARENT, str(pid_file)], 0.2, dict(os.environ))
        assert result.timed_out
        assert _process_gone(int(pid_file.read_text(encoding="utf-8")))

    def test_child_reads_closed_stdin(self) -> None:
        """A child reading standard input gets end of file at once, so a sign-in prompt can never wait for input."""
        result = colab_run.spawn(
            [sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"], 60, dict(os.environ)
        )
        assert result.stdout.strip() == "''"

    @_PROCESS_GROUPS
    @pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="host has no interval timer signal")
    @pytest.mark.usefixtures("_alarm_terminates")
    def test_termination_while_waiting_kills_whole_process_group(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A helper ended by a signal while a CLI call runs kills that call's whole group before it unwinds.

        Otherwise a ``colab`` child of ``uvx`` (an upload, a ``new``) would go on after the helper is gone.
        """
        pid_file = tmp_path / "pid"
        raise_soon = functools.partial(signal.setitimer, signal.ITIMER_REAL, 0.2)
        monkeypatch.setattr(subprocess, "Popen", _popen_waiting_for(pid_file, raise_soon))
        with pytest.raises(colab_run.Terminated):
            colab_run.spawn([sys.executable, "-c", _GROUP_PARENT, str(pid_file)], 200, dict(os.environ))
        assert _process_gone(int(pid_file.read_text(encoding="utf-8")))

    @pytest.mark.skipif(os.name == "nt", reason="raising SIGTERM ends the process on native Windows")
    def test_termination_signal_raised_inside_block_runs_cleanup(self) -> None:
        """SIGTERM inside the block raises ``Terminated``, so ``finally`` blocks release locks.

        The handlers in place before the block are back afterwards.
        """
        before = signal.getsignal(signal.SIGTERM)
        cleaned: list[str] = []

        def holder() -> None:
            """Hold a stand-in lock while a termination signal arrives."""
            with colab_run.termination_as_exception():
                if signal.getsignal(signal.SIGTERM) is before:
                    pytest.fail("no SIGTERM handler installed; raising the signal would end the test process")
                try:
                    signal.raise_signal(signal.SIGTERM)
                finally:
                    cleaned.append("lock dropped")

        with pytest.raises(colab_run.Terminated):
            holder()
        assert cleaned == ["lock dropped"]
        assert signal.getsignal(signal.SIGTERM) is before


class TestFakeUvx:
    """The real runner and argv reach an executable named ``uvx`` on PATH."""

    @_SHEBANG
    def test_available_calls_usage_through_uvx_on_path(self, tmp_path: Path) -> None:
        """``available`` runs ``uvx`` with the pinned argv, closed standard input and ``BROWSER=false``."""
        folder = tmp_path / "bin"
        folder.mkdir()
        uvx = folder / "uvx"
        uvx.write_text(f"#!{sys.executable}\n{_FAKE_UVX}", encoding="utf-8")
        uvx.chmod(0o755)
        (tmp_path / "home" / ".config" / "colab-cli").mkdir(parents=True)
        log = tmp_path / "uvx.json"
        # Own session and temporary folder: a failing run notes there that its help text was shown.
        developer = ("COLAB_AUTH", "COLAB_AUTO", "CSID", "CODEX_THREAD_ID")
        env = {name: value for name, value in os.environ.items() if name not in developer} | {
            "PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', '')}",
            "FAKE_UVX_LOG": str(log),
            "CLAUDE_CODE_SESSION_ID": "session-1",
            "TMPDIR": str(tmp_path),
        }
        out: list[str] = []
        host = dataclasses.replace(
            colab_run.default_host(),
            environ=env,
            home=tmp_path / "home",
            which=functools.partial(shutil.which, path=env["PATH"]),
            write=out.append,
        )
        code = colab_run.main(["available"], host)
        assert (code, out) == (0, ["AVAILABLE=1 hw=T4"])
        assert json.loads(log.read_text(encoding="utf-8")) == {
            "argv": [*colab_run.CLI_PREFIX[1:], "--logtostderr", "--auth", "oauth2", "usage"],
            "stdin": "",
            "browser": "false",
        }


class TestClassify:
    """Failures are ``auth`` only on an anchored credential signal not preceded by a refresh transport error."""

    @pytest.mark.parametrize(
        ("stderr", "expected"),
        [
            pytest.param(
                "\nTo authorize colab-cli, visit this URL in any browser:\nEOFError", "auth", id="sign-in-prompt"
            ),
            pytest.param(
                "2026-12-09 10:00:00,1 - colab_cli.client - DEBUG - Response: 401 Unauthorized", "auth", id="401"
            ),
            pytest.param(
                "2026-12-09 10:00:00,1 - colab_cli.client - DEBUG - Response: 403 Forbidden", "auth", id="403"
            ),
            pytest.param("No valid default credentials found. To authenticate, run:", "auth", id="adc-missing"),
            pytest.param(
                "WARNING - Failed to refresh token: HTTPSConnectionPool(host='oauth2.googleapis.com'): Max retries "
                "exceeded\nTo authorize colab-cli, visit this URL in any browser:",
                "transport",
                id="refresh-transport-first",
            ),
            pytest.param(
                "[colab] Session 'x' appears to be lost (404/401). Cleaning up.", "transport", id="lost-404-401"
            ),
            pytest.param("requests.exceptions.ConnectionError: Network is unreachable", "transport", id="network"),
        ],
    )
    def test_classifies_failure(self, stderr: str, expected: str) -> None:
        """Each CLI error text maps to its class; a bare 401 inside another message is not a credential signal."""
        assert colab_run.classify(colab_run.CliResult(1, "", stderr)).value == expected

    def test_timeout_is_transport(self) -> None:
        """A call killed at its local limit is a transport failure."""
        assert colab_run.classify(colab_run.CliResult(-9, "", "", timed_out=True)) is colab_run.Fail.TRANSPORT


class TestListing:
    """A listing counts only between two successful ``usage`` calls."""

    def test_listing_with_failed_closing_usage_does_not_count(self, harness: Harness) -> None:
        """``sessions`` succeeding is not enough when the closing ``usage`` fails, even after retries."""
        harness.fake.assign("airig-x-1")
        listing = colab_run.take_listing(dataclasses.replace(harness.host([]), run=_after_first_usage(harness)))
        assert (listing.counted, harness.fake.commands("sessions")) == (False, [["sessions"]])

    def test_counting_listing_ignores_status_lines(self, harness: Harness) -> None:
        """``[colab]`` status lines are never read as assignments."""
        listing = colab_run.take_listing(harness.host([]))
        assert (listing.counted, listing.assignments) == (True, ())


def _after_first_usage(harness: Harness) -> colab_run.Runner:
    """Return a runner whose first ``usage`` succeeds and every later ``usage`` fails."""
    state = {"usage": 0}

    def _run(argv, timeout, env):  # type: ignore[no-untyped-def]
        """Fail every ``usage`` after the first one; pass other calls to the fake."""
        if argv[-1] == "usage":
            state["usage"] += 1
            if state["usage"] > 1:
                return colab_run.CliResult(1, "", "[colab] Warning: failed to fetch compute-unit info: offline")
        return harness.fake(argv, timeout, env)

    return _run


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_hardware_lists_types_without_repository_state_or_cli(harness: Harness, platform: str, tmp_path: Path) -> None:
    """The hardware list is available without a checkout, run state, sign-in or supported Colab transport."""
    harness.platform = platform
    lines: list[str] = []
    code = colab_run.main(["--repo", str(tmp_path / "absent"), "hardware"], harness.host(lines))
    assert code == 0
    assert lines == [
        "HW_GPU=T4,L4,G4,H100,A100",
        "HW_TPU=v5e1,v6e1",
        "HW_CPU=cpu",
        "HW_HIGHRAM=cpu,T4,G4,H100,A100",
    ]
    assert harness.fake.calls == []


class TestHardwareToken:
    """One hardware token names the type and, with ``+highram``, the High-RAM shape."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            pytest.param("t4", "T4", id="gpu-lower"),
            pytest.param("V6E1", "v6e1", id="tpu-upper"),
            pytest.param("CPU", "cpu", id="cpu-upper"),
            pytest.param(" cpu ", "cpu", id="cpu-padded"),
            pytest.param("cpu+highram", "cpu+highram", id="cpu-highram"),
            pytest.param("Cpu+HighRAM", "cpu+highram", id="cpu-highram-mixed-case"),
            pytest.param("a100+HIGHRAM", "A100+highram", id="gpu-highram-upper"),
            pytest.param("G4+highram", "G4+highram", id="g4-highram"),
        ],
    )
    def test_accepted_spelling(self, raw: str, expected: str) -> None:
        """Matching ignores case and returns the accepted spelling."""
        assert colab_run.canonical_hw(raw) == expected

    @pytest.mark.parametrize("raw", ["L4+highram", "v5e1+HighRAM", "V6E1+highram"])
    def test_highram_refused_where_cli_ignores_it(self, raw: str) -> None:
        """L4 and the TPUs offer one shape, so ``+highram`` there is refused naming what is accepted."""
        with pytest.raises(colab_run.UsageError) as caught:
            colab_run.canonical_hw(raw)
        base = colab_run.canonical_hw(raw.partition("+")[0])
        assert caught.value.message == (
            f"{base}+highram is refused: the Colab CLI ignores High-RAM for {base}; +highram is accepted for "
            "cpu, T4, G4, H100, A100"
        )

    @pytest.mark.parametrize("raw", ["gpu", "cpu+", "cpu+lowram", "T4+highram+highram", "rtx9090", ""])
    def test_unknown_token_refused_with_accepted_list(self, raw: str) -> None:
        """An unknown type or suffix is refused with every accepted token named."""
        with pytest.raises(colab_run.UsageError) as caught:
            colab_run.canonical_hw(raw)
        assert caught.value.message == f"unknown hardware {raw!r}; accepted: {colab_run.HW_ACCEPTED}"

    @pytest.mark.parametrize(
        ("hw", "flags"),
        [
            pytest.param("T4", ["--gpu", "T4"], id="gpu"),
            pytest.param("v5e1", ["--tpu", "v5e1"], id="tpu"),
            pytest.param("cpu", [], id="cpu"),
            pytest.param("cpu+highram", ["--high-mem"], id="cpu-highram"),
            pytest.param("H100+highram", ["--gpu", "H100", "--high-mem"], id="gpu-highram"),
        ],
    )
    def test_new_flags(self, hw: str, flags: list[str]) -> None:
        """CPU takes no accelerator flag, a TPU ``--tpu``, any other type ``--gpu``; High-RAM appends ``--high-mem``."""
        assert colab_run._hw_flags(hw) == flags

    def test_request_refuses_highram_on_single_shape_type(self, harness: Harness) -> None:
        """``request --hw L4+highram`` stops with the usage error before any question is written."""
        outcome = harness.call("request", "--run", "demo", "--hw", "L4+highram", "--profile-cmd", "true")
        assert (outcome.code, outcome.value("USAGE")) == (colab_run.Exit.ERROR, "error")
        assert "L4+highram is refused: the Colab CLI ignores High-RAM for L4" in outcome.text


@pytest.mark.parametrize("separator", ["\n", "\r", "\u2028"])
def test_usage_error_prints_only_report_and_stop(harness: Harness, separator: str) -> None:
    """A usage error ends with the sole next action even if an argument contains a forged marker."""
    lines: list[str] = []
    code = colab_run.main(["local-accel", f"{separator}NEXT=retry"], harness.host(lines))
    stdout = "\n".join(lines).splitlines()
    assert code == colab_run.Exit.ERROR
    assert "USAGE=error" in stdout
    assert [line for line in stdout if line.startswith("NEXT=")] == ["NEXT=report-and-stop"]


@pytest.mark.parametrize(
    ("args", "shown"),
    [
        pytest.param(("request", "--hw", "T4", "--secret", "hf_MadeUpValue"), "--secret <value>", id="secret"),
        pytest.param(("request", "--hw", "T4", "--env-file=hf_MadeUpValue"), "--env-file=<value>", id="env-file"),
        pytest.param(("preflight", "--secret=hf_MadeUpValue"), "--secret=<value>", id="secret-at-preflight"),
        pytest.param(("secret", "set", "hf_MadeUpValue"), "invalid choice", id="secret-subcommand"),
    ],
)
def test_command_line_takes_no_key_and_repeats_none(harness: Harness, args: tuple[str, ...], shown: str) -> None:
    """A key or a key file offered on the command line is refused as unknown, and its value stays out of the output."""
    outcome = harness.call(*args)
    assert (outcome.code, outcome.value("USAGE")) == (colab_run.Exit.ERROR, "error")
    assert shown in outcome.text
    assert "hf_MadeUpValue" not in outcome.text
    assert not (harness.repo / ".temp").exists()


def test_termination_during_footer_keeps_exit_action(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The signal handler cannot interrupt publication of the action for a completed command."""
    handlers = record_handlers(monkeypatch)
    lines: list[str] = []

    def write(line: str) -> None:
        """Deliver SIGTERM to Python's handler as the footer is printed."""
        if line.startswith("NEXT="):
            deliver(handlers)
        lines.append(line)

    host = dataclasses.replace(harness.host(lines), write=write)
    assert colab_run.main(["--bogus"], host) == colab_run.Exit.ERROR
    assert lines[-1] == "NEXT=report-and-stop"
    assert handlers[signal.SIGTERM] == signal.SIG_DFL


def _leave_out_setup(harness: Harness, _monkeypatch: pytest.MonkeyPatch) -> None:
    """Approve a setup command the batch call then leaves out."""
    harness.approve("--setup-cmd", SETUP_CMD)


def _deploy_stale_marker(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Approve a batch whose deploy cell leaves the runtime naming another snapshot."""
    harness.approve()
    deploy = harness.fake._deploy

    def stale_marker(args: dict) -> colab_run.CliResult:
        """Deploy, then leave the runtime naming another snapshot."""
        result = deploy(args)
        harness.fake.remote[args["marker"]] = b"another-snapshot"
        return result

    monkeypatch.setattr(harness.fake, "_deploy", stale_marker)


class TestExitFooter:
    """Every non-zero exit prints one ``NEXT=`` action the caller can follow, whatever ends the call."""

    def test_signal_while_handlers_install_prints_next(self, harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
        """A signal that arrives before the work starts ends the call as terminated, with its action."""
        record_handlers(monkeypatch, deliver_on_install=True)
        outcome = harness.call("local-accel")
        assert (outcome.code, outcome.value("ERROR"), outcome.lines[-1]) == (
            colab_run.Exit.INFRA,
            "terminated",
            "NEXT=harvest-once",
        )

    def test_second_signal_while_diagnostics_print_keeps_next(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A second signal while the first one's diagnostics print waits, so the lines and the action still print."""
        handlers = record_handlers(monkeypatch)
        harness.cuda_lines = _CUDA
        lines: list[str] = []

        def probe(_argv: object, _timeout: float, _env: object) -> colab_run.CliResult:
            """Stand in for ``nvidia-smi`` while the first SIGTERM arrives."""
            deliver(handlers)
            raise AssertionError("the signal did not unwind the probe")

        def write(line: str) -> None:
            """Deliver the second SIGTERM as the failure class is printed."""
            if line.startswith("COLAB_FAIL="):
                deliver(handlers)
            lines.append(line)

        host = dataclasses.replace(harness.host(lines), local=probe, write=write)
        assert colab_run.main(["local-accel"], host) == colab_run.Exit.INFRA
        assert lines[:2] == ["COLAB_FAIL=transport", "ERROR=terminated"]
        assert lines[-1] == "NEXT=harvest-once"

    def test_host_that_cannot_be_built_prints_next(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A failure while the real host is built still reaches standard output with its action."""

        def no_home() -> colab_run.Host:
            """Fail the way ``Path.home`` does without a home directory."""
            raise RuntimeError("Could not determine home directory.")

        monkeypatch.setattr(colab_app, "default_host", no_home)
        assert colab_run.main(["hardware"]) == colab_run.Exit.ERROR
        assert capsys.readouterr().out.splitlines() == [
            "ERROR=internal",
            "RuntimeError: Could not determine home directory.",
            "NEXT=report-and-stop",
        ]

    def test_undecodable_argument_prints_next(self, harness: Harness) -> None:
        """An argument holding an undecodable byte is printed escaped, so strict UTF-8 output reaches ``NEXT=``."""
        lines: list[str] = []

        def write(line: str) -> None:
            """Encode each line as strictly as the entry point's standard output does."""
            lines.append(line.encode("utf-8").decode("utf-8"))

        host = dataclasses.replace(harness.host(lines), write=write)
        assert colab_run.main(["local-accel", "--x\udcff"], host) == colab_run.Exit.ERROR
        assert "USAGE=error" in lines
        assert "<value>" in lines[1]
        assert lines[-1] == "NEXT=report-and-stop"

    @pytest.mark.skipif(os.name == "nt", reason="native Windows passes arguments as UTF-16, never undecodable bytes")
    def test_entry_point_prints_next_for_undecodable_argument(self) -> None:
        """The real entry point prints the usage error and its action for an argument that is not UTF-8."""
        done = subprocess.run(
            [sys.executable, "-I", str(_HELPER), "local-accel", b"--x\xff"],
            capture_output=True,
            timeout=60,
            check=False,
        )
        stdout = done.stdout.decode("utf-8").splitlines()
        assert (done.returncode, stdout[0], stdout[-1]) == (1, "USAGE=error", "NEXT=report-and-stop"), done.stderr
        assert b"Traceback" not in done.stderr

    def test_help_shows_helper_contract(self) -> None:
        """Top-level ``--help`` keeps the helper's description: approval, output lines and exit codes."""
        lines = colab_run.build_parser().format_help().splitlines()
        assert (
            "Run work on a Google Colab GPU or TPU through the pinned ``google-colab-cli``, with approval and cleanup."
            in lines
        )
        assert any(line.startswith("Exit codes: 0 ok, 1 usage or internal error") for line in lines)
        assert any("Every non-zero exit prints one ``NEXT=`` action." in line for line in lines)

    @pytest.mark.parametrize(
        ("arrange", "marker", "release"),
        [
            pytest.param(_leave_out_setup, "SETUP=needed", "RELEASE=none-held", id="setup-needed"),
            pytest.param(_deploy_stale_marker, "SNAPSHOT_MISMATCH=", "RELEASE=verified", id="snapshot-mismatch"),
        ],
    )
    def test_batch_never_names_runtime_step(
        self,
        harness: Harness,
        monkeypatch: pytest.MonkeyPatch,
        arrange: Callable[[Harness, pytest.MonkeyPatch], None],
        marker: str,
        release: str,
    ) -> None:
        """A batch reports and stops instead of naming ``setup`` or ``sync``, whether or not it held a runtime.

        Either step runs as a standalone call on a runtime the batch released or never allocated, so it could only fail;
        a batch reruns them itself. A missing ``--setup-cmd`` is refused before allocation, so nothing is held.
        """
        arrange(harness, monkeypatch)
        outcome = harness.call("batch", "--command", PROFILE_CMD)
        assert any(line.startswith(marker) for line in outcome.lines), outcome.text
        assert (outcome.value("NEXT"), outcome.lines[-1]) == ("report-and-stop", release)
        assert not harness.fake.assignments


class TestResultLines:
    """Each printed result is one visible line, so no caller-supplied value can forge another result."""

    @pytest.mark.parametrize(
        ("args", "forged"),
        [
            pytest.param(("resolve-compute", "--template-default", "local\nHW=spoof"), "HW=spoof", id="compute"),
            pytest.param(("local-accel", "--x\rREFUSED=forged"), "REFUSED=", id="usage-error"),
            pytest.param(("resolve-compute", "--template-default", "a\u2029RELEASE=verified"), "RELEASE=", id="para"),
        ],
    )
    def test_caller_value_cannot_forge_result_line(self, harness: Harness, args: tuple[str, ...], forged: str) -> None:
        """A line break inside a flag value is printed escaped, inside the line that carries it."""
        outcome = harness.call(*args)
        physical = outcome.text.splitlines()
        assert len(physical) == len(outcome.lines), physical
        assert not any(line.startswith(forged) for line in physical), physical

    def test_question_path_cannot_forge_request_line(self, tmp_path: Path) -> None:
        """A checkout whose path holds a line separator prints one ``REQUEST=`` line and an escaped question path."""
        root = tmp_path.resolve() / "a\u2028REQUEST=999\u2028b"
        root.mkdir()
        harness = make_harness(root)
        outcome = harness.call("request", "--run", "demo", "--hw", "T4", *DEFAULT_COMMANDS)
        physical = outcome.text.splitlines()
        assert outcome.code == 0, outcome.text
        assert [line for line in physical if line.startswith("REQUEST=")] == ["REQUEST=1"]
        assert "a\\u2028REQUEST=999\\u2028b" in outcome.value("QUESTION")


class TestLocalAccel:
    """``local-accel`` counts CUDA devices ``nvidia-smi -L`` lists; anything else is none."""

    @pytest.mark.parametrize(
        ("lines", "expected"),
        [
            pytest.param("GPU 0: Tesla T4 (UUID: GPU-1)\nGPU 1: Tesla T4 (UUID: GPU-2)\n", "cuda:2", id="two-gpus"),
            pytest.param(None, "none", id="no-nvidia-smi"),
            pytest.param("fail", "none", id="nvidia-smi-fails"),
        ],
    )
    def test_reports_cuda_count(
        self, harness_factory: Callable[..., Harness], lines: str | None, expected: str
    ) -> None:
        """A machine with CUDA devices reports their count; without a working ``nvidia-smi`` it reports none."""
        harness = harness_factory(cuda_lines=lines)
        assert harness.call("local-accel").lines == [f"LOCAL_ACCEL={expected}"]


_REASON_SETUPS = [
    pytest.param(lambda h: setattr(h, "uvx", False), "no-uvx", id="no-uvx"),
    pytest.param(lambda h: setattr(h, "platform", "win32"), "windows", id="windows"),
    pytest.param(lambda h: h.environ.update(COLAB_AUTO="off"), "off", id="off"),
    pytest.param(lambda h: h.fake.usage_failures.append("To authorize colab-cli, visit this URL"), "auth", id="auth"),
    pytest.param(lambda h: h.fake.usage_failures.append("ConnectionError: offline"), "transport", id="transport"),
    pytest.param(
        lambda h: (
            h.environ.update(CODEX_SANDBOX_NETWORK_DISABLED="1"),
            h.fake.usage_failures.append("error: Operation not permitted (os error 1)"),
        ),
        "sandbox",
        id="codex-sandbox",
    ),
]


class TestAvailable:
    """``available`` reports whether Colab is installed and signed in, never starting a sign-in."""

    def test_signed_in_reports_default_hardware(self, harness: Harness) -> None:
        """A working ``usage`` call means available, with T4 as the GPU default and v5e1 for a TPU need."""
        assert harness.call("available").lines == ["AVAILABLE=1 hw=T4"]
        assert harness.call("available", "--need", "tpu").lines == ["AVAILABLE=1 hw=v5e1"]
        assert harness.call("available", "--need", "cpu").lines == ["AVAILABLE=1 hw=cpu"]

    def test_no_config_dir_makes_no_uvx_call(self, harness: Harness) -> None:
        """Without the CLI's config directory the machine never opted in, so nothing is fetched or run."""
        shutil.rmtree(harness.root / "home" / ".config" / "colab-cli")
        outcome = harness.call("available")
        assert outcome.lines[:2] == ["AVAILABLE=0 reason=not-signed-in", "GUIDANCE=not-signed-in"]
        assert harness.fake.calls == []

    @pytest.mark.parametrize(("setup", "reason"), _REASON_SETUPS)
    def test_reports_reason(self, harness: Harness, setup: Callable[[Harness], None], reason: str) -> None:
        """Each blocker is reported with its reason and its guidance."""
        setup(harness)
        outcome = harness.call("available")
        assert outcome.lines[:2] == [f"AVAILABLE=0 reason={reason}", f"GUIDANCE={reason}"]

    def test_unreachable_shows_cli_error_fenced(self, harness: Harness) -> None:
        """An unreachable Colab is reported with the CLI's own error, as untrusted text, so no cause is guessed."""
        harness.fake.usage_failures.append("ConnectionError: offline")
        lines = harness.call("available").lines
        start = next(index for index, line in enumerate(lines) if line.startswith("<!-- untrusted:"))
        assert lines[start + 1] == "  ConnectionError: offline"

    def test_guidance_shown_once_per_session_unless_full(self, harness: Harness) -> None:
        """The standalone probe prints its guidance once per session; ``--full`` (a stop) always prints it."""
        harness.uvx = False
        first = harness.call("available")
        second = harness.call("available")
        full = harness.call("available", "--full")
        assert "1. Install uv, for example `brew install uv` or `pip install uv`." in first.lines
        assert second.lines == ["AVAILABLE=0 reason=no-uvx", "GUIDANCE=no-uvx shown earlier in this session"]
        assert full.lines == first.lines

    def test_each_codex_thread_sees_its_first_guidance(self, harness: Harness) -> None:
        """Codex threads sharing one temporary directory never suppress each other's first guidance."""
        harness.uvx = False
        del harness.environ["CLAUDE_CODE_SESSION_ID"]

        def guidance_in(thread: str) -> str:
            """Return the guidance line one thread sees."""
            harness.environ["CODEX_THREAD_ID"] = thread
            return harness.call("available").lines[1]

        assert [guidance_in(thread) for thread in ("thread-a", "thread-b", "thread-a")] == [
            "GUIDANCE=no-uvx",
            "GUIDANCE=no-uvx",
            "GUIDANCE=no-uvx shown earlier in this session",
        ]

    @pytest.mark.parametrize(
        "args",
        [
            pytest.param(("available",), id="available"),
            pytest.param(("resolve-compute", "--accelerator", "gpu"), id="resolve-compute"),
        ],
    )
    def test_invalid_auth_mode_leaves_guidance_unshown(self, harness: Harness, args: tuple[str, ...]) -> None:
        """A call refused for an unknown ``COLAB_AUTH`` does not count as having shown the guidance."""
        harness.uvx = False
        harness.environ["COLAB_AUTH"] = "bogus"
        refused = harness.call(*args)
        harness.environ["COLAB_AUTH"] = "oauth2"
        shown = harness.call(*args)
        assert (refused.code, refused.value("USAGE")) == (colab_run.Exit.ERROR, "error")
        assert "GUIDANCE=no-uvx" in shown.lines
        assert "1. Install uv, for example `brew install uv` or `pip install uv`." in shown.lines


class TestGuidance:
    """Every reason has one guidance text with its steps and the approval note."""

    @pytest.mark.parametrize(
        ("reason", "step"),
        [
            pytest.param(colab_run.Reason.NO_UVX, "Install uv", id="no-uvx"),
            pytest.param(colab_run.Reason.NOT_SIGNED_IN, "complete the Google sign-in", id="not-signed-in"),
            pytest.param(colab_run.Reason.AUTH, "complete the Google sign-in", id="auth"),
            pytest.param(colab_run.Reason.TRANSPORT, "Check the network and retry.", id="transport"),
            pytest.param(colab_run.Reason.SANDBOX, "outside the sandbox", id="sandbox"),
            pytest.param(colab_run.Reason.WINDOWS, "WSL", id="windows"),
            pytest.param(colab_run.Reason.OFF, "`COLAB_AUTO=off`", id="off"),
            pytest.param(colab_run.Reason.QUOTA, "Ask for another type (`--colab=T4`).", id="quota"),
            pytest.param(colab_run.Reason.CAPACITY, "Try again later with the same type.", id="capacity"),
        ],
    )
    def test_prints_steps_and_approval_note(self, reason: colab_run.Reason, step: str) -> None:
        """The message names the need, the cause, numbered steps, what happens next and the approval note."""
        lines = colab_run.guidance(reason, "oauth2")
        assert lines[1] == "Needed: a CUDA GPU or TPU; none found locally, or the task asked for Colab."
        assert step in "\n".join(lines)
        assert lines[-2:] == [
            "Next: the task continues locally or stops, as the task itself dictates.",
            "Colab is used only after the question showing GPU, upload and cost is answered Approve.",
        ]

    def test_adc_sign_in_steps(self) -> None:
        """With ``COLAB_AUTH=adc`` the steps name the gcloud command and confirm with ``usage``."""
        text = "\n".join(colab_run.guidance(colab_run.Reason.AUTH, "adc"))
        assert "gcloud command" in text
        assert f"`{colab_run.CLI_COMMAND} --auth adc usage` to confirm" in text


_CUDA = "GPU 0: Tesla T4 (UUID: GPU-1)\n"


class TestResolveCompute:
    """One resolver: CLI flag, then a program compute other than the template default, then the accelerator rule."""

    @pytest.mark.parametrize(
        ("changes", "flags", "expected"),
        [
            pytest.param({}, ["--colab"], ("colab", "T4", "1", "0"), id="bare-colab-means-T4"),
            pytest.param({}, ["--colab=v5e1"], ("colab", "v5e1", "1", "0"), id="colab-tpu"),
            pytest.param(
                {}, ["--compute", "local", "--program-compute", "colab"], ("local", "none", "0", "0"), id="flag-wins"
            ),
            pytest.param({}, ["--program-compute", "docker"], ("docker", "none", "0", "0"), id="program-compute"),
            pytest.param({"cuda_lines": _CUDA}, ["--accelerator", "gpu"], ("local", "none", "0", "0"), id="local-cuda"),
            pytest.param({}, ["--accelerator", "gpu"], ("colab", "T4", "0", "1"), id="auto-gpu"),
            pytest.param(
                {"cuda_lines": _CUDA}, ["--accelerator", "tpu"], ("colab", "v5e1", "0", "1"), id="tpu-never-local"
            ),
            pytest.param({}, ["--accelerator", "L4"], ("colab", "L4", "0", "1"), id="named-hardware"),
            pytest.param({}, [], ("local", "none", "0", "0"), id="no-need"),
            pytest.param({}, ["--colab=cpu"], ("colab", "cpu", "1", "0"), id="colab-cpu"),
            pytest.param({}, ["--colab=CPU+highram"], ("colab", "cpu+highram", "1", "0"), id="colab-cpu-highram"),
            pytest.param({}, ["--colab=t4+highram"], ("colab", "T4+highram", "1", "0"), id="colab-gpu-highram"),
            pytest.param(
                {}, ["--compute", "colab", "--accelerator", "cpu"], ("colab", "cpu", "1", "0"), id="compute-colab-cpu"
            ),
            pytest.param(
                {},
                ["--program-compute", "colab", "--accelerator", "cpu+highram"],
                ("colab", "cpu+highram", "1", "0"),
                id="program-colab-cpu-highram",
            ),
            pytest.param(
                {},
                ["--compute", "colab", "--accelerator", "none"],
                ("colab", "T4", "1", "0"),
                id="colab-no-need-default",
            ),
            pytest.param(
                {}, ["--accelerator", "A100+highram"], ("colab", "A100+highram", "0", "1"), id="named-gpu-highram"
            ),
        ],
    )
    def test_precedence(
        self, harness_factory: Callable[..., Harness], changes: dict, flags: list, expected: tuple
    ) -> None:
        """Each input combination resolves to one compute, hardware, required and automatic flag."""
        outcome = harness_factory(**changes).call("resolve-compute", *flags)
        assert (
            outcome.value("COMPUTE"),
            outcome.value("HW"),
            outcome.value("REQUIRED"),
            outcome.value("AUTO"),
        ) == expected

    @pytest.mark.parametrize(
        ("changes", "flags"),
        [
            pytest.param({}, ["--colab-auto", "false"], id="colab-auto-false"),
            pytest.param({}, ["--declined"], id="declined"),
            pytest.param({"uvx": False}, [], id="unavailable"),
        ],
    )
    def test_falls_back_locally_with_one_warning(
        self, harness_factory: Callable[..., Harness], changes: dict, flags: list
    ) -> None:
        """Off, declined or unavailable runs locally with one warning naming both ways to silence it."""
        outcome = harness_factory(**changes).call("resolve-compute", "--accelerator", "gpu", *flags)
        warning = outcome.values("WARNING")
        assert outcome.value("COMPUTE") == "local"
        assert len(warning) == 1
        assert ("accelerator: none" in warning[0], "--compute=local" in warning[0]) == (True, True)

    @pytest.mark.parametrize(
        "flags",
        [
            pytest.param(["--accelerator", "cpu"], id="cpu"),
            pytest.param(["--accelerator", "CPU+highram"], id="cpu-highram"),
            pytest.param(["--accelerator", "cpu", "--colab-hw", "T4"], id="cpu-with-preferred-gpu"),
            pytest.param(["--accelerator", "none", "--colab-hw", "cpu"], id="preferred-cpu-without-need"),
        ],
    )
    def test_cpu_need_stays_local_without_availability_probe(self, harness: Harness, flags: list[str]) -> None:
        """A CPU need is never routed to Colab on its own: no warning, and no CLI call checks availability."""
        outcome = harness.call("resolve-compute", *flags)
        assert (outcome.code, outcome.value("COMPUTE"), outcome.value("HW"), outcome.value("AUTO")) == (
            0,
            "local",
            "none",
            "0",
        )
        assert outcome.values("WARNING") == []
        assert harness.fake.calls == []

    def test_preferred_cpu_never_fills_gpu_need(self, harness: Harness) -> None:
        """A preferred ``cpu`` (program ``colab_hw``) is ignored for a GPU need, which keeps its GPU default."""
        outcome = harness.call("resolve-compute", "--accelerator", "gpu", "--colab-hw", "cpu")
        assert (outcome.value("COMPUTE"), outcome.value("HW")) == ("colab", "T4")
        assert outcome.value("COLAB_HW_IGNORED") == "cpu accelerator=gpu"

    @pytest.mark.parametrize("flags", [["--colab=L4+highram"], ["--compute", "colab", "--accelerator", "v5e1+highram"]])
    def test_highram_on_single_shape_type_is_usage_error(self, harness: Harness, flags: list[str]) -> None:
        """High-RAM on L4 or a TPU stops resolution with the usage error instead of approving an ignored shape."""
        outcome = harness.call("resolve-compute", *flags)
        assert (outcome.code, outcome.value("USAGE"), outcome.value("COMPUTE")) == (colab_run.Exit.ERROR, "error", None)
        assert "is refused: the Colab CLI ignores High-RAM for" in outcome.text

    def test_explicit_colab_stops_when_unavailable(self, harness_factory: Callable[..., Harness]) -> None:
        """Only an explicit request makes Colab required; unavailable then stops with the full guidance."""
        outcome = harness_factory(uvx=False).call("resolve-compute", "--colab=T4")
        assert (outcome.code, outcome.value("AVAILABLE"), outcome.value("GUIDANCE")) == (
            colab_run.Exit.REFUSED,
            "0 reason=no-uvx",
            "no-uvx",
        )

    def test_explicit_colab_stops_when_declined(self, harness: Harness) -> None:
        """A declined approval with Colab required stops instead of running locally."""
        outcome = harness.call("resolve-compute", "--compute", "colab", "--declined")
        assert (outcome.code, outcome.value("REASON")) == (colab_run.Exit.REFUSED, "declined")

    @pytest.mark.parametrize("flags", [["--colab=T4"], ["--compute", "colab"]])
    def test_explicit_colab_ignores_auto_off(self, harness: Harness, flags: list[str]) -> None:
        """``COLAB_AUTO=off`` turns off only the automatic trigger; an explicit request still means Colab."""
        harness.environ["COLAB_AUTO"] = "off"
        outcome = harness.call("resolve-compute", *flags)
        assert (outcome.code, outcome.value("COMPUTE"), outcome.value("REQUIRED")) == (0, "colab", "1")

    def test_explicit_availability_check_ignores_auto_off(self, harness: Harness) -> None:
        """Setup and explicit requests learn whether Colab works even with the automatic trigger turned off."""
        harness.environ["COLAB_AUTO"] = "off"
        outcome = harness.call("available", "--explicit")
        assert (outcome.code, outcome.value("AVAILABLE")) == (0, "1 hw=T4")

    def test_program_compute_outside_known_routes_refused(self, harness: Harness) -> None:
        """A program ``compute`` value that is no known route is a usage error, never printed back as the route."""
        outcome = harness.call("resolve-compute", "--program-compute", "remote")
        assert (outcome.code, outcome.value("USAGE"), outcome.value("COMPUTE")) == (colab_run.Exit.ERROR, "error", None)

    @pytest.mark.parametrize(
        ("flags", "hw", "ignored"),
        [
            pytest.param(
                ["--accelerator", "tpu", "--colab-hw", "T4"], "v5e1", "T4 accelerator=tpu", id="tpu-keeps-tpu"
            ),
            pytest.param(
                ["--accelerator", "gpu", "--colab-hw", "v5e1"], "T4", "v5e1 accelerator=gpu", id="gpu-keeps-gpu"
            ),
            pytest.param(["--accelerator", "gpu", "--colab-hw", "L4"], "L4", None, id="same-family-applies"),
            pytest.param(["--accelerator", "A100", "--colab-hw", "L4"], "A100", None, id="named-type-wins"),
            pytest.param(["--compute", "colab", "--colab-hw", "v5e1"], "v5e1", None, id="colab-route-without-need"),
        ],
    )
    def test_preferred_hardware_never_crosses_declared_family(
        self, harness: Harness, flags: list[str], hw: str, ignored: str | None
    ) -> None:
        """A preferred type (program ``colab_hw``) fills a need of its own family only; it never turns TPU into GPU.

        Every consumer passes the program keys unchanged, so this one rule decides the hardware for all of them.
        """
        outcome = harness.call("resolve-compute", *flags)
        assert (outcome.code, outcome.value("COMPUTE"), outcome.value("HW")) == (0, "colab", hw)
        assert outcome.value("COLAB_HW_IGNORED") == ignored


class TestDeployCell:
    """The deploy cell verifies the archive, extracts it with its modes and swaps the fixed path atomically."""

    @_LINUX_LIKE_VM
    def test_redeploy_replaces_tree_and_keeps_modes(self, tmp_path: Path) -> None:
        """A second deploy replaces the fixed directory's content, leaves nothing else behind and keeps file modes."""
        vm = tmp_path / "vm"
        vm.mkdir()
        first = _deploy(tmp_path, vm, (colab_run.Member("run.sh", 0o755, b"echo 1\n"),))
        members = (colab_run.Member("run.sh", 0o755, b"echo 2\n"),)
        second = _deploy(tmp_path, vm, members)
        repo = vm / "repo"
        assert (first.returncode, second.returncode) == (0, 0)
        assert (repo.is_symlink(), (repo / "run.sh").read_bytes()) == (False, b"echo 2\n")
        assert os.stat(repo / "run.sh").st_mode & 0o777 == 0o755
        assert sorted(path.name for path in vm.iterdir()) == ["repo", "snapshot.txt"]
        snapshot = colab_run.Pack(members, "commit", None).snapshot_id(_RUNNER_SHA)
        assert (vm / "snapshot.txt").read_text(encoding="utf-8") == snapshot

    @_LINUX_LIKE_VM
    def test_removes_key_folder_of_earlier_version(self, tmp_path: Path) -> None:
        """A runtime kept across an update loses the values an earlier version stored there, and nothing beside them."""
        vm = tmp_path / "vm"
        vm.mkdir()
        left = _airig(tmp_path) / "secrets"
        left.mkdir()
        (left / "demo.env").write_bytes(b"TOKEN=made-up-value\n")

        result = _deploy(tmp_path, vm, (colab_run.Member("a.txt", 0o644, b"a"),))

        assert result.returncode == 0, result.stdout
        assert sorted(path.name for path in _airig(tmp_path).iterdir()) == ["colab_vm_runner.py", "incoming"]

    @_LINUX_LIKE_VM
    def test_run_named_like_key_folder_keeps_files(self, tmp_path: Path) -> None:
        """A run may be called ``secrets``; its folder is then its own and holds its jobs."""
        vm = _airig(tmp_path) / "secrets"
        (vm / "jobs").mkdir(parents=True)

        result = _deploy(tmp_path, vm, (colab_run.Member("a.txt", 0o644, b"a"),))

        assert result.returncode == 0, result.stdout
        assert sorted(path.name for path in vm.iterdir()) == ["jobs", "repo", "snapshot.txt"]

    @_LINUX_LIKE_VM
    def test_redeploy_replaces_linked_layout(self, tmp_path: Path) -> None:
        """A VM deployed by the earlier link layout gets a real directory and loses its old trees."""
        vm = tmp_path / "vm"
        (vm / "tree-old").mkdir(parents=True)
        (vm / "repo").symlink_to(vm / "tree-old")
        result = _deploy(tmp_path, vm, (colab_run.Member("a.txt", 0o644, b"a"),))
        assert result.returncode == 0, result.stdout
        assert ((vm / "repo").is_symlink(), (vm / "repo" / "a.txt").read_bytes()) == (False, b"a")
        assert _trees(vm) == []

    @_LINUX_LIKE_VM
    def test_redeploy_keeps_physical_working_directory(self, tmp_path: Path) -> None:
        """The physical directory a command ran in stays the deployed tree after the next deploy.

        A path recorded by an earlier step (an editable install records its working directory) then reads the new code.
        """
        vm = tmp_path / "vm"
        vm.mkdir()
        _deploy(tmp_path, vm, (colab_run.Member("pkg.py", 0o644, b"VERSION = 1\n"),))
        recorded = Path(os.path.realpath(vm / "repo"))
        second = _deploy(tmp_path, vm, (colab_run.Member("pkg.py", 0o644, b"VERSION = 2\n"),))
        assert second.returncode == 0, second.stdout
        assert (recorded / "pkg.py").read_bytes() == b"VERSION = 2\n"

    def test_refuses_archive_with_other_digest(self, tmp_path: Path) -> None:
        """An archive whose digest is not the one the helper computed is never extracted."""
        vm = tmp_path / "vm"
        vm.mkdir()
        result = _deploy(tmp_path, vm, (colab_run.Member("a.txt", 0o644, b"a"),), digest="0" * 64)
        assert result.returncode == 10
        assert not (vm / "repo").exists()

    def test_fetch_cell_bounds_every_copy_and_writes_manifest_last(self, tmp_path: Path) -> None:
        """The fetch cell copies small outputs whole and large ones as head and tail within the cap, run as written.

        The manifest says per path whether it exists and was cut; the helper downloads only these bounded copies.
        """
        tree = tmp_path / "repo"
        (tree / "sub").mkdir(parents=True)
        (tree / "sub" / "big.bin").write_bytes(b"H" * 600 + b"x" * 5000 + b"T" * 600)
        (tree / "small.txt").write_bytes(b"small")

        out, files = _fetch(tmp_path, tree, ["sub/big.bin", "small.txt", "gone.txt"], cap=2048)

        big = b"".join((out / f"0-{part}").read_bytes() for part in range(files[0]["parts"]))
        assert [(item["present"], item.get("cut")) for item in files] == [(True, True), (True, False), (False, None)]
        assert len(big) == files[0]["size"] <= 2048
        assert hashlib.sha256(big).hexdigest() == files[0]["sha256"]
        assert max(path.stat().st_size for path in out.glob("?-*")) <= 1000
        assert (big[:10], big[-10:]) == (b"H" * 10, b"T" * 10)
        assert b"bytes cut on the VM" in big
        assert (out / "1-0").read_bytes() == b"small"

    @pytest.mark.parametrize(
        ("size", "parts"),
        [pytest.param(0, 1, id="empty"), pytest.param(2000, 2, id="exact"), pytest.param(2001, 3, id="one-over")],
    )
    def test_fetch_cell_splits_whole_output(self, tmp_path: Path, size: int, parts: int) -> None:
        """The parts of an output within the cap join to exactly its bytes."""
        tree = tmp_path / "repo"
        tree.mkdir()
        data = bytes(number % 251 for number in range(size))
        (tree / "best.pt").write_bytes(data)

        out, files = _fetch(tmp_path, tree, ["best.pt"], cap=4096)

        assert (files[0]["parts"], files[0]["cut"]) == (parts, False)
        assert b"".join((out / f"0-{part}").read_bytes() for part in range(parts)) == data

    def test_fetch_cell_removes_what_an_earlier_fetch_left(self, tmp_path: Path) -> None:
        """Large files are on the runtime's disk once more, not once per call."""
        tree = tmp_path / "repo"
        tree.mkdir()
        (tree / "best.pt").write_bytes(b"x" * 1500)
        earlier = tmp_path / "outgoing" / "earlier"
        earlier.mkdir(parents=True)
        (earlier / "0-0").write_bytes(b"old")

        out, _files = _fetch(tmp_path, tree, ["best.pt"], cap=4096)

        assert [path.name for path in out.parent.iterdir()] == ["token"]

    @pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
    def test_fetch_cell_reports_link_leaving_tree_as_absent(self, tmp_path: Path) -> None:
        """A link in the tree that points at a file outside it is never copied, so no secret leaves by that name."""
        tree = tmp_path / "repo"
        tree.mkdir()
        (tmp_path / "secret.env").write_bytes(b"TOKEN=outside-the-tree\n")
        (tree / "leak.txt").symlink_to(tmp_path / "secret.env")

        out, files = _fetch(tmp_path, tree, ["leak.txt"], cap=2048)

        assert [item["present"] for item in files] == [False]
        assert sorted(path.name for path in out.iterdir()) == ["manifest.json"]

    def test_runner_digest_mismatch_exits_13_without_publishing(self, tmp_path: Path) -> None:
        """A runner upload whose digest differs is refused (exit 13); the previous runner, tree and marker stay."""
        vm = tmp_path / "vm"
        vm.mkdir()
        first = _deploy(tmp_path, vm, (colab_run.Member("a.txt", 0o644, b"a"),))
        marker = (vm / "snapshot.txt").read_bytes()
        second = _deploy(tmp_path, vm, (colab_run.Member("a.txt", 0o644, b"b"),), runner_digest="0" * 64)
        assert (first.returncode, second.returncode) == (0, 13)
        assert b"runner digest mismatch" in second.stdout
        assert ((vm / "repo" / "a.txt").read_bytes(), (vm / "snapshot.txt").read_bytes()) == (b"a", marker)
        assert (_airig(tmp_path) / "colab_vm_runner.py").read_bytes() == _RUNNER_BYTES


def _fetch(tmp_path: Path, tree: Path, paths: list[str], *, cap: int) -> tuple[Path, list[dict]]:
    """Run the real fetch cell locally; return its output folder and the files its manifest lists."""
    out = tmp_path / "outgoing" / "token"
    cell = tmp_path / "fetch.py"
    args = {"tree": str(tree), "paths": paths, "out": str(out), "cap": cap, "cut": cap, "part": 1000}
    cell.write_text(colab_run.fetch_cell(args), encoding="utf-8")
    result = subprocess.run([sys.executable, str(cell)], capture_output=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr
    return out, json.loads((out / "manifest.json").read_text(encoding="utf-8"))["files"]


def _trees(vm: Path) -> list[str]:
    """Return the deployed tree directories in a stand-in VM run directory."""
    return sorted(path.name for path in vm.iterdir() if path.name.startswith("tree-"))


#: Runner bytes the stand-in deploys upload; content is irrelevant, only its digest is checked.
_RUNNER_BYTES = b"# stand-in VM runner\n"
_RUNNER_SHA = hashlib.sha256(_RUNNER_BYTES).hexdigest()


def _airig(tmp_path: Path) -> Path:
    """Return the stand-in for the VM's helper root holding the runner and the incoming files."""
    root = tmp_path / "airig"
    (root / "incoming").mkdir(parents=True, exist_ok=True)
    return root


def _deploy(
    tmp_path: Path,
    vm: Path,
    members: tuple[colab_run.Member, ...],
    digest: str | None = None,
    *,
    runner_digest: str | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run the real deploy cell locally against a directory standing in for the VM run directory.

    The runner is staged where the helper uploads it, outside the run directory, as on the VM.
    """
    root = _airig(tmp_path)
    pack = colab_run.Pack(members, "commit", None)
    snapshot = pack.snapshot_id(_RUNNER_SHA)
    archive = vm / "incoming.tar.gz"
    archive.write_bytes(pack.archive)
    (root / "incoming" / "colab_vm_runner.py").write_bytes(_RUNNER_BYTES)
    args = {
        "archive": str(archive),
        "archive_sha": digest or hashlib.sha256(pack.archive).hexdigest(),
        "runner_incoming": str(root / "incoming" / "colab_vm_runner.py"),
        "runner_sha": runner_digest or _RUNNER_SHA,
        "runner": str(root / "colab_vm_runner.py"),
        "dest": str(vm / "repo"),
        "snapshot": snapshot,
        "marker": str(vm / "snapshot.txt"),
    }
    cell = tmp_path / f"deploy-{snapshot}.py"
    cell.write_text(colab_run.deploy_cell(args), encoding="utf-8")
    return subprocess.run([sys.executable, str(cell)], capture_output=True, timeout=60, check=False)


@pytest.mark.live
@pytest.mark.integration
@_LIVE
def test_live_availability_of_signed_in_machine() -> None:
    """On an opted-in machine the real CLI answers ``usage`` and ``available`` reports a definite state.

    Runs only with ``AIRIG_COLAB_LIVE=1``; it calls ``usage`` once and allocates nothing.
    """
    out: list[str] = []
    code = colab_run.main(["available", "--full"], dataclasses.replace(colab_run.default_host(), write=out.append))
    assert code == 0
    assert out[0].startswith("AVAILABLE=")


def test_sandbox_blocked_release_says_so(ready: Harness) -> None:
    """A release call blocked by the Codex sandbox is not reported as a plain network outage."""
    ready.environ.update(CODEX_SANDBOX_NETWORK_DISABLED="1")
    ready.fake.usage_failures.extend(["error: Operation not permitted (os error 1)"] * 8)
    done = ready.call("down")
    assert done.value("SANDBOX") == "1", done.text
    assert "outside the sandbox" in done.text
