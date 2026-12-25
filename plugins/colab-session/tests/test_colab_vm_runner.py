"""Tests for ``bin/colab_vm_runner.py`` — the runner the host helper uploads to a Colab VM.

Covers:
* End-to-end runs through ``main``: result written for passing and failing commands, one entry per repeat, no result
  after a runner crash or with a run's output missing, heartbeat lines, env-file values reaching the child and redacted
  from its published output, which a child outliving its run cannot change
* Process groups: a timed-out run's grandchild is killed, SIGTERM kills and reaps the running group, a surviving
  background child does not block the runner, and both kill branches (POSIX ``killpg``, Windows ``taskkill``) run on
  every host through fakes
* Spec validation: unknown schema, missing or unknown keys, bad values, mode and kind mismatch
* Env-file parsing without shell evaluation, and redaction of long values only over the union of all matches
* Job lock: a second runner is refused before it touches any file
* Environment fingerprint with and without ``nvidia-smi``, TPU type mapping, framework versions from metadata
* Result record schema and atomic write
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import platform
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest import mock

import colab_run
import pytest
from _colab import _path_executable

# Load by explicit path under a unique name, apart from the copy the helper tests import.
_SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "colab_vm_runner.py"
_MODULE_NAME = "colab_session_vm_runner"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _SCRIPT)
runner = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
sys.modules[_MODULE_NAME] = runner  # registered before exec so dataclasses can resolve string annotations
_spec.loader.exec_module(runner)  # type: ignore[union-attr]

#: Marker telling ``_spec_record`` to leave a key out of the spec.
_DROP = object()
#: Fingerprint keys the contract names, in its order.
_ENV_KEYS = ["compute", "accelerator", "GPU", "driver", "CUDA", "Python", "framework"]
#: ``nvidia-smi -L`` line and plain ``nvidia-smi`` header captured from a Colab T4 runtime.
_SMI_LIST = b"GPU 0: Tesla T4 (UUID: GPU-0f1e2d3c-0000-1111-2222-333344445555)\n"
_SMI_HEADER = b"| NVIDIA-SMI 580.82.07              Driver Version: 580.82.07      CUDA Version: 13.0     |\n"
# Child scripts are plain string constants: a triple-quoted literal inside a call gets rewrapped by docformatter.
#: Prints two env values to stdout and the long one to stderr, as raw bytes so Windows adds no CR.
_LEAK_SCRIPT = (
    "import os, sys\n"
    "sys.stdout.buffer.write(f\"LONG={os.environ['LONG']}|SHORT={os.environ['SHORT']}\".encode())\n"
    "sys.stderr.buffer.write(os.environ['LONG'].encode())\n"
)
#: Locks the file argv[2] with the runner in directory argv[3], writes one byte to the file argv[1], then holds on.
_HOLDER_SCRIPT = (
    "import sys, time\n"
    "from pathlib import Path\n"
    "sys.path.insert(0, sys.argv[3])\n"
    "from colab_vm_runner import JobLock\n"
    "with JobLock(Path(sys.argv[2])):\n"
    "    Path(sys.argv[1]).write_bytes(b'.')\n"
    "    time.sleep(300)\n"
)
#: Starts the script argv[1] with the arguments after it, then sleeps past any test limit.
_SPAWNER_SCRIPT = "import subprocess, sys, time\nsubprocess.Popen([sys.executable, *sys.argv[1:]])\ntime.sleep(300)\n"
#: Appends one byte to the file argv[1], then sleeps far longer than one heartbeat of the runner.
_STARTER_SCRIPT = "import sys, time\nwith open(sys.argv[1], 'ab') as handle:\n    handle.write(b'.')\ntime.sleep(60)\n"
#: Waits up to 60 s for the release file argv[1], then creates the done file argv[2].
_SURVIVOR_SCRIPT = (
    "import os, sys, time\n"
    "end = time.monotonic() + 60\n"
    "while not os.path.exists(sys.argv[1]) and time.monotonic() < end:\n"
    "    time.sleep(0.05)\n"
    "open(sys.argv[2], 'w').close()\n"
)
#: Starts the survivor script argv[1] with paths argv[2] and argv[3] in the background and exits at once.
_LEADER_SCRIPT = "import subprocess, sys\nsubprocess.Popen([sys.executable, sys.argv[1], sys.argv[2], sys.argv[3]])\n"
#: Waits up to 60 s for the release file argv[1], prints env value LONG to stdout, then creates the done file argv[2].
_LATE_WRITER_SCRIPT = (
    "import os, sys, time\n"
    "end = time.monotonic() + 60\n"
    "while not os.path.exists(sys.argv[1]) and time.monotonic() < end:\n"
    "    time.sleep(0.05)\n"
    "sys.stdout.buffer.write(os.environ['LONG'].encode())\n"
    "sys.stdout.buffer.flush()\n"
    "open(sys.argv[2], 'w').close()\n"
)
#: Starts the late writer argv[1] on paths argv[2] and argv[3] outside the run's process group, sharing its stdout.
_DETACHING_LEADER_SCRIPT = (
    "import subprocess, sys\n"
    "own = {'start_new_session': True}\n"
    "if sys.platform == 'win32':\n"
    "    own = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP}\n"
    "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2], sys.argv[3]], stdout=sys.stdout, **own)\n"
)
#: Counts its calls in the file argv[1]; on the second call removes every ``run1.*`` file under the directory argv[2].
_LOG_REMOVER_SCRIPT = (
    "import os, sys\n"
    "calls = os.path.getsize(sys.argv[1]) + 1 if os.path.exists(sys.argv[1]) else 1\n"
    "with open(sys.argv[1], 'ab') as counter:\n"
    "    counter.write(b'.')\n"
    "if calls == 2:\n"
    "    for folder, _dirs, files in os.walk(sys.argv[2]):\n"
    "        for name in files:\n"
    "            if name.startswith('run1.'):\n"
    "                os.remove(os.path.join(folder, name))\n"
)


def _spec_record(root: Path, **overrides: object) -> dict[str, object]:
    """Return a valid schema-1 spec rooted at ``root``, with overrides applied and ``_DROP`` keys removed."""
    job = root / "job"
    record: dict[str, object] = {
        "schema": 1,
        "job_id": "job-1",
        "kind": "metric",
        "snapshot": "snap-1",
        "runtime": "airig-run-1",
        "command": "unused",
        "repeats": 1,
        "timeout_s": 60,
        "workdir": str(root / "work"),
        "env_file": None,
        "logs_dir": str(job / "logs"),
        "result_path": str(job / "result.json"),
        "redact_min_len": 8,
        "heartbeat_s": 30,
    }
    record.update(overrides)
    return {key: value for key, value in record.items() if value is not _DROP}


def _command(script: Path, *args: Path) -> str:
    """Return a shell command running ``script`` with the test interpreter; the quoting works in sh and cmd.exe."""
    return " ".join(f'"{part}"' for part in (Path(sys.executable), script, *args))


def _wait_until_gone(lock: Path) -> None:
    """Take the lock a killed process held; only the end of that process frees it, so this proves the kill."""
    give_up = time.monotonic() + 60
    while True:
        try:
            with runner.JobLock(lock):
                return
        except runner.LockHeldError:
            assert time.monotonic() < give_up, "the process still holds its lock"
            time.sleep(0.05)


def _versions(installed: dict[str, str]) -> Callable[[str], str]:
    """Return an ``importlib.metadata.version`` fake that knows only the given distributions."""

    def _version(name: str) -> str:
        """Return the fake version or raise the real lookup's not-found error."""
        if name not in installed:
            raise importlib.metadata.PackageNotFoundError(name)
        return installed[name]

    return _version


def _fake_smi(listing: bytes, header: bytes, returncode: int = 0) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """Return a ``subprocess.run`` fake answering ``nvidia-smi -L`` and plain ``nvidia-smi`` with the given bytes."""

    def _run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Answer one probe the way the real tool would, as bytes."""
        stdout = listing if argv[1:] == ["-L"] else header
        return subprocess.CompletedProcess(argv, returncode, stdout=stdout, stderr=b"")

    return _run


def _raising(error: BaseException) -> Callable[..., object]:
    """Return a ``subprocess.run`` fake that raises ``error``."""

    def _run(*_args: object, **_kwargs: object) -> object:
        """Raise the configured error."""
        raise error

    return _run


class _StepClock:
    """A runner clock that only moves when a faked run takes its whole limit, so budgets are exact and instant."""

    #: Fixed wall time the clock starts at.
    wall = 1_800_000_000.0

    def __init__(self) -> None:
        """Start at zero monotonic seconds."""
        self.now = 0.0

    def stamp(self, spec: Path, *, age_s: float = 0.0) -> Path:
        """Date the spec ``age_s`` before the clock's start, as the runner reads it; return the spec."""
        os.utime(spec, (self.wall - age_s, self.wall - age_s))
        return spec

    def monotonic(self) -> float:
        """Return the faked monotonic time."""
        return self.now

    def time(self) -> float:
        """Return the fixed start time, moved on with the faked runs."""
        return self.wall + self.now

    def run_taking_whole_limit(self, limits: list[float]) -> Callable[..., object]:
        """Return a ``_run_once`` that records its limit, takes it all and leaves the empty logs a run leaves."""

        def run_once(spec: object, index: int, *_args: object, **_kwargs: object) -> object:
            """Stand for a command still running at its limit."""
            limits.append(spec.timeout_s)
            self.now += spec.timeout_s
            for path in spec.raw_log_paths(index):
                path.write_bytes(b"")
            return runner.RunOutcome(exit=-9, timed_out=True)

        return run_once


class _JumpClock:
    """Stand-in for the runner's ``time`` module whose clock jumps forward for every byte in a trigger file."""

    def __init__(self, trigger: Path, *, jump_s: float) -> None:
        """Store the file to watch and how far the clock jumps for each byte written to it."""
        self._trigger = trigger
        self._jump_s = jump_s

    def time(self) -> float:
        """Return the real wall time."""
        return time.time()

    def monotonic(self) -> float:
        """Return the real monotonic time plus the jumps so far (the trigger file only ever grows)."""
        started = self._trigger.stat().st_size if self._trigger.exists() else 0
        return time.monotonic() + self._jump_s * started


class _SignalClock:
    """Stand-in for the runner's ``time`` module that sends this process SIGTERM once a trigger file holds data.

    When the runner has installed no SIGTERM handler of its own, the clock jumps past the run's limit instead, so a
    missing handler fails the test rather than killing the test process.
    """

    def __init__(self, trigger: Path, outer: object) -> None:
        """Store the file to watch and the SIGTERM handler that was in place before the runner started."""
        self._trigger = trigger
        self._outer = outer
        self._sent = False

    def monotonic(self) -> float:
        """Return the real monotonic time; once the trigger has data, deliver SIGTERM through the runner's handler."""
        now = time.monotonic()
        if self._sent or not (self._trigger.exists() and self._trigger.stat().st_size > 0):
            return now
        handler = signal.getsignal(signal.SIGTERM)
        if handler is self._outer or not callable(handler):
            return now + 1000.0
        self._sent = True
        signal.raise_signal(signal.SIGTERM)
        return now


class _FakeProc:
    """Stand-in for a run's shell process that records whether it was killed."""

    def __init__(self, pid: int) -> None:
        """Store the pid the kill branches read."""
        self.pid = pid
        self.killed = False

    def kill(self) -> None:
        """Record the fallback kill."""
        self.killed = True


@pytest.fixture
def job(tmp_path: Path) -> Path:
    """Job directory holding the spec, lock, logs and result of one test job."""
    return tmp_path / "job"


@pytest.fixture
def write_spec(tmp_path: Path, job: Path) -> Callable[..., Path]:
    """Return a factory writing a spec with overrides to ``job/spec.json`` (the work directory is created)."""
    (tmp_path / "work").mkdir()

    def _write(**overrides: object) -> Path:
        """Write the spec and return its path."""
        job.mkdir(exist_ok=True)
        path = job / "spec.json"
        path.write_text(json.dumps(_spec_record(tmp_path, **overrides)), encoding="utf-8")
        return path

    return _write


@pytest.fixture
def write_script(tmp_path: Path) -> Callable[[str, str], Path]:
    """Return a factory writing a Python script under ``tmp_path/scripts`` and returning its path."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()

    def _write(name: str, body: str) -> Path:
        """Write one script."""
        path = scripts / f"{name}.py"
        path.write_text(body, encoding="utf-8")
        return path

    return _write


@pytest.fixture
def release_file(tmp_path: Path) -> Iterator[Path]:
    """Path a background test child waits for; created at teardown so the child always exits."""
    path = tmp_path / "release"
    yield path
    path.write_text("go", encoding="utf-8")


@pytest.fixture
def shells() -> Iterator[list[subprocess.Popen[bytes]]]:
    """List a test fills with the shells it starts; any still running at teardown is killed with its group."""
    kill_group = runner.kill_process_group
    started: list[subprocess.Popen[bytes]] = []
    yield started
    for child in started:
        if child.returncode is None:
            kill_group(child, windows=False)
            child.wait(timeout=60)


def _result(job: Path) -> dict[str, object]:
    """Read the job's result record."""
    return json.loads((job / "result.json").read_text(encoding="utf-8"))


class TestRunJob:
    """``main job SPEC`` runs the command, keeps its output in per-run files and writes one result record."""

    def test_passing_command_writes_result_and_output_files(
        self, job: Path, write_spec: Callable[..., Path], write_script: Callable[[str, str], Path]
    ) -> None:
        """A command that exits 0 gives exit status 0, one run entry and its stdout and stderr in run1 files.

        This is the normal metric path: the host downloads the result and parses the metric from ``run1.out``.
        """
        script = write_script("ok", "import sys\nsys.stdout.write('hello')\nsys.stderr.write('warn')\n")
        spec = write_spec(command=_command(script))

        rc = runner.main(["job", str(spec)])

        assert rc == 0
        assert _result(job)["runs"] == [{"exit": 0, "timed_out": False}]
        assert (job / "logs" / "run1.out").read_bytes() == b"hello"
        assert (job / "logs" / "run1.err").read_bytes() == b"warn"

    def test_failing_command_still_writes_result(
        self, job: Path, write_spec: Callable[..., Path], write_script: Callable[[str, str], Path]
    ) -> None:
        """A command exiting 3 is recorded as ``exit: 3`` while the runner itself exits 0.

        The runner's exit status reports only whether a result exists; a failing experiment is an outcome the host reads
        from the result, not an infrastructure failure.
        """
        script = write_script("fail", "import sys\nsys.exit(3)\n")
        spec = write_spec(command=_command(script))

        rc = runner.main(["job", str(spec)])

        assert rc == 0
        assert _result(job)["runs"] == [{"exit": 3, "timed_out": False}]

    def test_repeats_give_one_entry_and_file_pair_per_run(
        self, job: Path, write_spec: Callable[..., Path], write_script: Callable[[str, str], Path]
    ) -> None:
        """Three repeats give three run entries and ``run1``..``run3`` output files.

        A metric block of repeated samples comes from one job, so every repeat must be present in the one record.
        """
        script = write_script("sample", "print('sample')\n")
        spec = write_spec(command=_command(script), repeats=3)

        runner.main(["job", str(spec)])

        assert _result(job)["runs"] == [{"exit": 0, "timed_out": False}] * 3
        assert sorted(path.name for path in (job / "logs").iterdir()) == [
            "run1.err",
            "run1.out",
            "run2.err",
            "run2.out",
            "run3.err",
            "run3.out",
        ]

    def test_runner_crash_leaves_no_result(
        self,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A failure after the runs exits 1 and leaves no result file, not even one left by an earlier runner.

        Results are all or nothing: a partial or stale block read as this job's result would mix samples from
        different runs into one comparison.
        """
        script = write_script("sample", "print('sample')\n")
        spec = write_spec(command=_command(script), repeats=2)
        (job / "result.json").write_text('{"stale": true}', encoding="utf-8")

        def _fail(**_kwargs: object) -> object:
            """Fail the way an unexpected runner bug would."""
            raise RuntimeError("fingerprint probe crashed")

        monkeypatch.setattr(runner, "collect_fingerprint", _fail)

        rc = runner.main(["job", str(spec)])

        assert rc == 1
        assert not (job / "result.json").exists()

    def test_env_values_reach_child_and_long_ones_are_redacted(
        self, tmp_path: Path, job: Path, write_spec: Callable[..., Path], write_script: Callable[[str, str], Path]
    ) -> None:
        """Env-file values reach the command; only those of 8 or more characters are replaced in its output files.

        The short value stays readable (it is listed in the approval question instead), and the empty value is never
        used as a pattern, which would otherwise insert a marker between every byte of the output.
        """
        env_file = tmp_path / "secrets.env"
        env_file.write_text("LONG=s3cr3t-value-123\nSHORT=short7x\nEMPTY=\n", encoding="utf-8")
        script = write_script("leak", _LEAK_SCRIPT)
        spec = write_spec(command=_command(script), env_file=str(env_file))

        runner.main(["job", str(spec)])

        assert (job / "logs" / "run1.out").read_bytes() == b"LONG=[REDACTED:LONG]|SHORT=short7x"
        assert (job / "logs" / "run1.err").read_bytes() == b"[REDACTED:LONG]"

    def test_child_outliving_run_cannot_write_secret_into_published_log(
        self,
        tmp_path: Path,
        job: Path,
        release_file: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
    ) -> None:
        """A child that left the run's process group and prints a secret after the runner returned changes no log.

        The child holds the run's stdout open and outlives the group sweep. The host downloads the logs only after the
        runner wrote its result, so a published log must be a file no child ever held, sanitized once all runs ended.
        """
        env_file = tmp_path / "secrets.env"
        env_file.write_text("LONG=s3cr3t-value-123\n", encoding="utf-8")
        done = tmp_path / "done"
        writer = write_script("late_writer", _LATE_WRITER_SCRIPT)
        leader = write_script("detaching_leader", _DETACHING_LEADER_SCRIPT)
        spec = write_spec(command=_command(leader, writer, release_file, done), env_file=str(env_file))

        rc = runner.main(["job", str(spec)])
        release_file.write_text("go", encoding="utf-8")
        end = time.monotonic() + 60
        while not done.exists() and time.monotonic() < end:
            time.sleep(0.05)

        assert rc == 0
        assert done.exists()
        assert b"s3cr3t-value-123" not in (job / "logs" / "run1.out").read_bytes()

    def test_result_never_written_when_run_log_is_missing(
        self,
        tmp_path: Path,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
    ) -> None:
        """A run whose output files vanished before publication leaves no result, and the runner exits 1.

        The host consumes a result together with one stdout and one stderr file per run; a result without them would be
        harvested with no metric text to parse.
        """
        script = write_script("log_remover", _LOG_REMOVER_SCRIPT)
        spec = write_spec(command=_command(script, tmp_path / "calls", job / "logs"), repeats=2)

        rc = runner.main(["job", str(spec)])

        assert rc == 1
        assert not (job / "result.json").exists()

    def test_heartbeat_printed_while_run_lasts(
        self,
        tmp_path: Path,
        release_file: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A run lasting longer than ``heartbeat_s`` prints at least one heartbeat line on stdout.

        Colab may drop a cell that stays silent; the heartbeat keeps the executing cell visibly alive. The command ends
        only after the first heartbeat, so it cannot finish before one is due.
        """
        say = runner._say

        def release_after_heartbeat(line: str) -> None:
            """Print the line, then let the command end once it is a heartbeat."""
            say(line)
            if line.startswith("HEARTBEAT "):
                release_file.write_text("go", encoding="utf-8")

        monkeypatch.setattr(runner, "_say", release_after_heartbeat)
        script = write_script("waiting", _SURVIVOR_SCRIPT)
        spec = write_spec(command=_command(script, release_file, tmp_path / "done"), heartbeat_s=0.1)

        runner.main(["job", str(spec)])

        assert "HEARTBEAT run=1 elapsed_s=" in capsys.readouterr().out

    def test_setup_mode_runs_setup_spec(
        self, job: Path, write_spec: Callable[..., Path], write_script: Callable[[str, str], Path]
    ) -> None:
        """``setup`` mode runs a spec of kind ``setup`` through the same path and writes the plain result record.

        Setup output is captured and redacted like a metric's, so it goes through the same runner. Setup runs after
        every sync, so its result carries no claim about the deployed tree.
        """
        script = write_script("setup", "open('ext.so', 'w').write('built')\n")
        spec = write_spec(command=_command(script), kind="setup")

        rc = runner.main(["setup", str(spec)])

        assert rc == 0
        assert _result(job)["runs"] == [{"exit": 0, "timed_out": False}]
        assert set(_result(job)) == {"schema", "job_id", "snapshot", "runtime", "env", "runs"}


class TestProcessGroups:
    """Each run is a process group: killed whole at its limit, never waited on beyond its shell."""

    def test_timeout_kills_child_and_grandchild(
        self,
        tmp_path: Path,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """At the limit the run is marked ``timed_out`` and a grandchild it spawned is gone.

        A grandchild left alive would keep the GPU busy and distort the next repeat; it holds a lock only its end frees.
        The runner's clock jumps past the limit once the grandchild has the lock, so the kill never races interpreter
        start-up.
        """
        started, lock = tmp_path / "started", tmp_path / "held.lock"
        grandchild = write_script("grandchild", _HOLDER_SCRIPT)
        child = write_script("child", _SPAWNER_SCRIPT)
        spec = write_spec(
            command=_command(child, grandchild, started, lock, _SCRIPT.parent), timeout_s=900, heartbeat_s=0.1
        )
        monkeypatch.setattr(runner, "time", _JumpClock(started, jump_s=1000.0))

        runner.main(["job", str(spec)])

        assert _result(job)["runs"][0]["timed_out"] is True
        assert started.exists()
        _wait_until_gone(lock)

    def test_budget_ends_runs_before_spec_limit(
        self,
        tmp_path: Path,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """All repeats share the submitted budget, so a run stops at it although its own limit is far longer.

        The clock jumps 6000 s as each run starts: past its share of the 10000 s budget, short of its 9000 s limit.
        """
        started = tmp_path / "started"
        script = write_script("starter", _STARTER_SCRIPT)
        spec = write_spec(command=_command(script, started), repeats=2, timeout_s=9000, heartbeat_s=0.1)
        monkeypatch.setattr(runner, "time", _JumpClock(started, jump_s=6000.0))

        rc = runner.main(["job", str(spec), "--budget-s", "10000"])

        assert rc == 0
        assert started.stat().st_size == 2
        assert [run["timed_out"] for run in _result(job)["runs"]] == [True, True]

    def test_spent_budget_starts_no_run(
        self,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With no budget left a repeat is recorded as timed out and its command is never started."""
        script = write_script("noop", "")
        spec = write_spec(command=_command(script), repeats=2, timeout_s=90)
        started: list[object] = []
        monkeypatch.setattr(runner, "_run_once", lambda *args, **_kwargs: started.append(args))

        rc = runner.main(["job", str(spec), "--budget-s", "0"])

        assert (rc, started) == (0, [])
        assert [run["timed_out"] for run in _result(job)["runs"]] == [True, True]

    @pytest.mark.parametrize(
        ("age_s", "expected"),
        [
            pytest.param(100, [], id="start-used-up-budget"),
            pytest.param(20, [40], id="start-used-part-of-budget"),
            pytest.param(-100, [60], id="clock-stepped-back"),
        ],
    )
    def test_budget_counts_from_when_spec_was_written(
        self,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
        age_s: int,
        expected: list[int],
    ) -> None:
        """A slow cell start is taken out of the budget, so it cannot push a job past the approved end."""
        clock = _StepClock()
        spec = clock.stamp(write_spec(command=_command(write_script("noop", "")), timeout_s=90), age_s=age_s)
        limits: list[float] = []
        monkeypatch.setattr(runner, "time", clock)
        monkeypatch.setattr(runner, "_run_once", clock.run_taking_whole_limit(limits))

        rc = runner.main(["job", str(spec), "--budget-s", "60"])

        assert (rc, [round(limit) for limit in limits]) == (0, expected)

    def test_cut_limit_is_never_reported_as_the_approved_limit(
        self,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A run cut by a fraction of a second still reports a limit under the one approved."""
        clock = _StepClock()
        spec = clock.stamp(write_spec(command=_command(write_script("noop", "")), timeout_s=90), age_s=0.4)
        monkeypatch.setattr(runner, "time", clock)
        monkeypatch.setattr(runner, "_run_once", clock.run_taking_whole_limit([]))

        assert runner.main(["job", str(spec), "--budget-s", "90"]) == 0
        [run] = _result(job)["runs"]
        assert (run["limit_s"], type(run["limit_s"])) == (89, int)

    def test_limit_shortened_by_the_host_is_named_in_result(
        self,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A run the budget did not cut further still reports a limit under the approved one."""
        clock = _StepClock()
        spec = clock.stamp(write_spec(command=_command(write_script("noop", "")), timeout_s=40, approved_s=90))
        monkeypatch.setattr(runner, "time", clock)
        monkeypatch.setattr(runner, "_run_once", clock.run_taking_whole_limit([]))

        assert runner.main(["job", str(spec), "--budget-s", "600"]) == 0
        [run] = _result(job)["runs"]
        assert run["limit_s"] == 40

    @pytest.mark.parametrize(
        ("budget_s", "repeats", "timeout_s", "expected"),
        [
            pytest.param(0, 2, 90, [0, 0], id="nothing-left"),
            pytest.param(50, 2, 90, [30, 0], id="floor-leaves-no-second-run"),
            pytest.param(57, 2, 90, [30, 0], id="share-under-floor-raised-to-it"),
            pytest.param(80, 2, 90, [40, 40], id="even-shares"),
            pytest.param(25, 2, 10, [10, 10], id="own-limit-under-floor"),
        ],
    )
    def test_run_starts_only_with_minimum_time_left(
        self,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
        budget_s: int,
        repeats: int,
        timeout_s: int,
        expected: list[int],
    ) -> None:
        """Every started run has the minimum time, a run without it is recorded as never started."""
        clock = _StepClock()
        command = _command(write_script("noop", ""))
        spec = clock.stamp(write_spec(command=command, repeats=repeats, timeout_s=timeout_s))
        limits: list[float] = []
        monkeypatch.setattr(runner, "time", clock)
        monkeypatch.setattr(runner, "_run_once", clock.run_taking_whole_limit(limits))

        rc = runner.main(["job", str(spec), "--budget-s", str(budget_s), "--min-run-s", "30"])

        runs = _result(job)["runs"]
        assert rc == 0
        assert [round(limit) for limit in limits] == [seconds for seconds in expected if seconds]
        assert [run.get("limit_s") for run in runs] == [None if s == timeout_s else s for s in expected]
        assert [run["timed_out"] for run in runs] == [True] * repeats

    def test_termination_signal_kills_run_and_leaves_no_result(
        self,
        tmp_path: Path,
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """SIGTERM during a run kills the run's whole group, reaps it, exits 1 without a result and restores the
        handler.

        The run lives in its own session, so a SIGTERM that stops the runner never reaches it; without the runner's
        handler its command would keep the GPU busy with nobody left to collect it. The signal is raised in this
        process, so the case runs the same way on every OS.
        """
        started, lock = tmp_path / "started", tmp_path / "held.lock"
        grandchild = write_script("grandchild", _HOLDER_SCRIPT)
        child = write_script("child", _SPAWNER_SCRIPT)
        spec = write_spec(
            command=_command(child, grandchild, started, lock, _SCRIPT.parent), timeout_s=900, heartbeat_s=0.1
        )
        outer = signal.getsignal(signal.SIGTERM)
        monkeypatch.setattr(runner, "time", _SignalClock(started, outer))

        rc = runner.main(["job", str(spec)])

        assert rc == 1
        assert not (job / "result.json").exists()
        assert started.exists()
        assert signal.getsignal(signal.SIGTERM) is outer
        _wait_until_gone(lock)

    @pytest.mark.skipif(not hasattr(signal, "pthread_sigmask"), reason="host cannot mask signals across fork and exec")
    @pytest.mark.parametrize("boundary", ["launch", "cleanup", "cleanup-after-error"])
    def test_sigterm_kills_and_reaps_shell_at_boundary(
        self,
        boundary: str,
        shells: list[subprocess.Popen[bytes]],
        job: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """SIGTERM during launch or at cleanup boundaries leaves no running shell or result."""
        waiting = write_script("waiting", "import time\ntime.sleep(60)\n")
        spec = write_spec(command=_command(waiting))
        popen = subprocess.Popen
        kill_group = runner.kill_process_group
        sigmask = signal.pthread_sigmask
        masking = 0

        def launch(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
            """Raise the first SIGTERM after starting the child, before handing it to the caller."""
            child = popen(*args, **kwargs)
            shells.append(child)
            if boundary == "launch":
                signal.raise_signal(signal.SIGTERM)
            return child

        def wait(*_args: object, **_kwargs: object) -> bool:
            """Raise the first SIGTERM after the caller has bound the child."""
            if boundary == "cleanup-after-error":
                raise OSError("wait failed")
            signal.raise_signal(signal.SIGTERM)
            return False

        def mask(how: int, signals: set[signal.Signals]) -> set[signal.Signals]:
            """Interrupt entry to cleanup with the first SIGTERM after an unrelated wait failure."""
            nonlocal masking
            if how == signal.SIG_BLOCK:
                masking += 1
                if boundary == "cleanup-after-error" and masking == 2:
                    signal.raise_signal(signal.SIGTERM)
            return sigmask(how, signals)

        def kill(child: subprocess.Popen[bytes], *, windows: bool) -> None:
            """Raise a second SIGTERM before cleanup reaches killpg."""
            if boundary == "cleanup":
                signal.raise_signal(signal.SIGTERM)
            kill_group(child, windows=windows)

        monkeypatch.setattr(runner.subprocess, "Popen", launch)
        monkeypatch.setattr(runner, "_wait_with_heartbeat", wait)
        monkeypatch.setattr(runner, "kill_process_group", kill)
        monkeypatch.setattr(signal, "pthread_sigmask", mask)
        assert runner.main(["job", str(spec)]) == 1
        assert [shell.returncode for shell in shells] == [-signal.SIGKILL]
        assert not (job / "result.json").exists()

    def test_surviving_background_child_does_not_block_runner(
        self,
        tmp_path: Path,
        job: Path,
        release_file: Path,
        write_spec: Callable[..., Path],
        write_script: Callable[[str, str], Path],
    ) -> None:
        """A command that exits while its background child lives on gets its result without waiting for the child.

        The child holds the run's output file open; with pipes the runner would wait for it to close. The child can only
        finish after the release file appears at teardown, so a missing ``done`` file proves the runner did not wait for
        it.
        """
        done = tmp_path / "done"
        survivor = write_script("survivor", _SURVIVOR_SCRIPT)
        leader = write_script("leader", _LEADER_SCRIPT)
        spec = write_spec(command=_command(leader, survivor, release_file, done))

        rc = runner.main(["job", str(spec)])

        assert rc == 0
        assert _result(job)["runs"] == [{"exit": 0, "timed_out": False}]
        assert not done.exists()


class TestKillProcessGroup:
    """Both platform branches of ``kill_process_group`` run on every host through fakes."""

    @mock.patch.object(runner.signal, "SIGKILL", 9, create=True)
    @mock.patch.object(runner.os, "killpg", new_callable=mock.Mock, create=True)
    def test_posix_branch_sends_sigkill_to_group(self, killpg: mock.Mock) -> None:
        """On POSIX the group whose id is the shell's pid receives ``SIGKILL``.

        The shell was started in a new session, so its pid is the group id that reaches every descendant.
        """
        runner.kill_process_group(_FakeProc(4321), windows=False)

        killpg.assert_called_once_with(4321, 9)

    @mock.patch.object(runner.signal, "SIGKILL", 9, create=True)
    @mock.patch.object(runner.os, "killpg", new_callable=mock.Mock, side_effect=ProcessLookupError, create=True)
    def test_posix_branch_ignores_vanished_group(self, killpg: mock.Mock) -> None:
        """A group that already ended raises nothing.

        The shell and every child may exit between the limit check and the kill; that race is not a runner failure.
        """
        proc = _FakeProc(4321)

        runner.kill_process_group(proc, windows=False)

        killpg.assert_called_once_with(4321, 9)
        assert proc.killed is False

    @pytest.fixture
    def taskkill(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """Supply a Windows system tool independently of the test host's PATH."""
        monkeypatch.setattr(_path_executable, "_WINDOWS", True)
        monkeypatch.setenv("SystemRoot", str(tmp_path))
        tool = tmp_path / "System32" / "taskkill.exe"
        tool.parent.mkdir()
        tool.touch()
        return tool

    def test_windows_branch_runs_taskkill_tree_then_kill(self, taskkill: Path) -> None:
        """On Windows ``taskkill /T /F`` kills the tree and ``Popen.kill`` follows for the shell.

        ``Popen.terminate`` alone would end only ``cmd.exe`` and leave the command's own processes running.
        """
        argvs: list[list[str]] = []
        proc = _FakeProc(4321)

        def _run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
            """Record the call and succeed."""
            argvs.append(argv)
            return subprocess.CompletedProcess(argv, 0)

        runner.kill_process_group(proc, windows=True, run=_run)

        assert argvs == [[str(taskkill), "/T", "/F", "/PID", "4321"]]
        assert proc.killed is True

    def test_missing_system_tool_kills_shell_without_searching_path(self, taskkill: Path) -> None:
        """A missing system utility must never trigger a bare taskkill launch."""
        taskkill.unlink()
        proc = _FakeProc(4321)
        runner.kill_process_group(proc, windows=True, run=lambda *a, **kw: pytest.fail("unexpected launch"))
        assert proc.killed is True

    @pytest.mark.usefixtures("taskkill")
    def test_standalone_windows_copy_still_kills_shell(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A copied runner without its plugin must fall back to killing the shell directly."""
        monkeypatch.setattr(runner, "__file__", str(tmp_path / "colab_vm_runner.py"))
        proc = _FakeProc(4321)
        runner.kill_process_group(proc, windows=True, run=lambda *a, **kw: pytest.fail("borrowed another plugin"))
        assert proc.killed is True

    @pytest.mark.parametrize(
        "run",
        [
            pytest.param(lambda argv, **_kwargs: subprocess.CompletedProcess(argv, 255), id="member-already-ended"),
            pytest.param(_raising(FileNotFoundError("taskkill")), id="taskkill-missing"),
            pytest.param(_raising(subprocess.TimeoutExpired("taskkill", 30)), id="taskkill-hung"),
        ],
    )
    @pytest.mark.usefixtures("taskkill")
    def test_windows_branch_falls_back_when_taskkill_fails(self, run: Callable[..., object]) -> None:
        """A failed, missing or hung ``taskkill`` still ends in ``Popen.kill``.

        ``taskkill`` exits 255 when a tree member ended mid-kill; the fallback keeps the shell from outliving it.
        """
        proc = _FakeProc(4321)

        runner.kill_process_group(proc, windows=True, run=run)

        assert proc.killed is True


class TestJobLock:
    """One runner per job directory; a second is refused before it touches anything."""

    def test_second_runner_refused_without_touching_files(
        self, job: Path, write_spec: Callable[..., Path], write_script: Callable[[str, str], Path]
    ) -> None:
        """While the lock is held, ``main`` exits 3 and the live job's output and result stay as they were.

        A second runner truncating ``run1.out`` or deleting the result would destroy the job the first runner is still
        measuring.
        """
        script = write_script("ok", "print('second')\n")
        spec = write_spec(command=_command(script))
        (job / "logs").mkdir()
        (job / "logs" / "run1.out").write_bytes(b"live output")
        (job / "result.json").write_text('{"live": true}', encoding="utf-8")

        with runner.JobLock(job / "runner.lock"):
            rc = runner.main(["job", str(spec)])

        assert rc == 3
        assert (job / "logs" / "run1.out").read_bytes() == b"live output"
        assert (job / "result.json").read_text(encoding="utf-8") == '{"live": true}'

    def test_lock_released_after_job(
        self, job: Path, write_spec: Callable[..., Path], write_script: Callable[[str, str], Path]
    ) -> None:
        """After a job finishes, the lock can be taken again.

        A lock kept after the runner returned would refuse the next job on the same runtime.
        """
        script = write_script("ok", "print('done')\n")
        spec = write_spec(command=_command(script))
        runner.main(["job", str(spec)])

        with runner.JobLock(job / "runner.lock") as lock:
            assert lock.path == job / "runner.lock"

    def test_invalid_spec_exits_one_before_lock(self, job: Path, write_spec: Callable[..., Path]) -> None:
        """A spec with an unknown schema exits 1 and leaves only the spec in the job directory.

        Validation runs before the lock and before any file is created, so a refused spec has no side effects.
        """
        spec = write_spec(schema=2)

        rc = runner.main(["job", str(spec)])

        assert rc == 1
        assert [path.name for path in job.iterdir()] == ["spec.json"]


class TestLoadSpec:
    """``load_spec`` accepts exactly the schema-1 spec and refuses everything else with ``SpecError``."""

    def test_valid_spec_parses_to_typed_fields(self, tmp_path: Path, write_spec: Callable[..., Path]) -> None:
        """A valid spec gives a ``JobSpec`` with an enum kind and path fields.

        The host's spec is parsed once at the boundary; everything after works with typed values.
        """
        spec = runner.load_spec(write_spec(repeats=2), runner.Mode.JOB)

        assert spec.kind is runner.Kind.METRIC
        assert spec.repeats == 2
        assert spec.result_path == tmp_path / "job" / "result.json"
        assert spec.lock_path == tmp_path / "job" / "runner.lock"

    @pytest.mark.parametrize(
        "schema",
        [
            2,
            pytest.param("1", id="string-one"),
            pytest.param(True, id="boolean-true"),
            pytest.param(_DROP, id="missing"),
        ],
    )
    def test_refuses_unsupported_schema(self, write_spec: Callable[..., Path], schema: object) -> None:
        """Only the integer 1 is a supported schema; ``True`` equals 1 in Python but is refused too.

        Records start with their schema so an older or newer writer is refused instead of misread.
        """
        with pytest.raises(runner.SpecError, match="schema"):
            runner.load_spec(write_spec(schema=schema), runner.Mode.JOB)

    @pytest.mark.parametrize(
        ("overrides", "message"),
        [
            pytest.param({"mode": "job"}, "unknown \\['mode'\\]", id="unknown-key"),
            pytest.param({"heartbeat_s": _DROP}, "missing \\['heartbeat_s'\\]", id="missing-key"),
        ],
    )
    def test_refuses_key_set_other_than_schema(
        self, write_spec: Callable[..., Path], overrides: dict[str, object], message: str
    ) -> None:
        """A spec with an extra or a missing key is refused and the key is named.

        A misspelt key such as ``timeout`` for ``timeout_s`` would otherwise be silently ignored.
        """
        with pytest.raises(runner.SpecError, match=message):
            runner.load_spec(write_spec(**overrides), runner.Mode.JOB)

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            pytest.param("repeats", 0, id="repeats-zero"),
            pytest.param("repeats", True, id="repeats-boolean"),
            pytest.param("timeout_s", 0, id="timeout-zero"),
            pytest.param("timeout_s", "60", id="timeout-string"),
            pytest.param("heartbeat_s", float("nan"), id="heartbeat-nan"),
            pytest.param("redact_min_len", 7, id="redact-min-below-8"),
            pytest.param("workdir", "relative/dir", id="workdir-relative"),
            pytest.param("env_file", "secrets.env", id="env-file-relative"),
            pytest.param("job_id", "../escape", id="job-id-path"),
            pytest.param("kind", "train", id="kind-unknown"),
            pytest.param("command", "", id="command-empty"),
        ],
    )
    def test_refuses_invalid_value(self, write_spec: Callable[..., Path], key: str, value: object) -> None:
        """A value of the wrong type, range or form is refused with the field named.

        The host writes every value, so an invalid one is a contract break that must stop the job before it runs.
        """
        with pytest.raises(runner.SpecError, match=key):
            runner.load_spec(write_spec(**{key: value}), runner.Mode.JOB)

    @pytest.mark.parametrize(
        ("mode", "kind"),
        [
            pytest.param(runner.Mode.JOB, "setup", id="job-mode-setup-kind"),
            pytest.param(runner.Mode.SETUP, "metric", id="setup-mode-metric-kind"),
        ],
    )
    def test_refuses_mode_kind_mismatch(self, write_spec: Callable[..., Path], mode: object, kind: str) -> None:
        """``setup`` mode runs only kind ``setup`` and ``job`` mode never does.

        The cell names the mode separately from the spec; a mismatch means the host sent the wrong spec.
        """
        with pytest.raises(runner.SpecError, match="cannot run"):
            runner.load_spec(write_spec(kind=kind), mode)

    @pytest.mark.parametrize(
        ("kind", "mode"),
        [
            pytest.param("guard", runner.Mode.JOB, id="guard"),
            pytest.param("setup", runner.Mode.SETUP, id="setup"),
        ],
    )
    def test_refuses_repeats_for_single_run_kinds(
        self, write_spec: Callable[..., Path], kind: str, mode: object
    ) -> None:
        """Guard and setup specs asking for two runs are refused.

        Only metric samples repeat; a repeated guard or setup would double its cost and blur its verdict.
        """
        with pytest.raises(runner.SpecError, match="exactly once"):
            runner.load_spec(write_spec(kind=kind, repeats=2), mode)


class TestParseEnvText:
    """Env files are ``KEY=VALUE`` lines read literally, never evaluated by a shell."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            pytest.param("# note\n\nA=1\n", {"A": "1"}, id="comment-and-blank-lines"),
            pytest.param('A="two words"', {"A": "two words"}, id="double-quotes-removed"),
            pytest.param("A='x=y'", {"A": "x=y"}, id="single-quotes-removed"),
            pytest.param("A=x=y", {"A": "x=y"}, id="equals-in-value-kept"),
            pytest.param("A=x #y", {"A": "x #y"}, id="hash-in-value-kept"),
            pytest.param("A=", {"A": ""}, id="empty-value"),
            pytest.param("A=1\r\nB=2\r\n", {"A": "1", "B": "2"}, id="crlf-line-ends"),
            pytest.param('A="unclosed', {"A": '"unclosed'}, id="unmatched-quote-kept"),
            pytest.param("A=$HOME", {"A": "$HOME"}, id="no-variable-expansion"),
        ],
    )
    def test_parses_valid_lines(self, text: str, expected: dict[str, str]) -> None:
        """Valid lines give their key and literal value, with one pair of matching quotes removed.

        No escape, expansion or inline comment is interpreted, so the child sees exactly what the file holds.
        """
        assert runner.parse_env_text(text) == expected

    @pytest.mark.parametrize(
        ("text", "line"),
        [
            pytest.param("TOKEN_s3cr3t", 1, id="missing-equals"),
            pytest.param("# ok\nBAD KEY=s3cr3t", 2, id="space-in-key"),
            pytest.param("KEY =s3cr3t", 1, id="space-before-equals"),
            pytest.param("1KEY=s3cr3t", 1, id="key-starts-with-digit"),
            pytest.param("A=s3cr3t\nA=s3cr3t2", 2, id="duplicate-key"),
            pytest.param("A=s3cr3t\x00", 1, id="nul-in-value"),
        ],
    )
    def test_refuses_malformed_line_without_quoting_it(self, text: str, line: int) -> None:
        """A malformed line is refused by line number, and the error never quotes the line's content.

        Runner output is logged on the host, so an error repeating a secret would leak it there.
        """
        with pytest.raises(runner.EnvFileError, match=f"line {line}:") as caught:
            runner.parse_env_text(text)

        assert "s3cr3t" not in str(caught.value)


class TestReadEnvFile:
    """``read_env_file`` decodes the uploaded file before parsing it."""

    def test_drops_utf8_byte_order_mark(self, tmp_path: Path) -> None:
        """A UTF-8 byte order mark at the start does not become part of the first key.

        Editors on Windows often save one; the first key would otherwise be refused as malformed.
        """
        path = tmp_path / "secrets.env"
        path.write_bytes(b"\xef\xbb\xbfKEY=value")

        assert runner.read_env_file(path) == {"KEY": "value"}

    def test_refuses_non_utf8_bytes(self, tmp_path: Path) -> None:
        """Bytes that are not UTF-8 are refused with an offset, not the undecodable content.

        Guessing an encoding could change a secret's bytes, so redaction would miss it in the output.
        """
        path = tmp_path / "secrets.env"
        path.write_bytes(b"KEY=\xff\xfe")

        with pytest.raises(runner.EnvFileError, match="not UTF-8"):
            runner.read_env_file(path)


class TestRedaction:
    """Only values of at least ``redact_min_len`` characters are replaced, longest first, as raw bytes."""

    def test_pairs_skip_empty_and_short_values(self) -> None:
        """Empty and 7-character values give no pair; 8 and more do, longest first.

        Short values would replace ordinary words in the output; their keys are listed in the approval question.
        """
        env = {"EMPTY": "", "SHORT": "1234567", "EXACT": "12345678", "LONG": "abcdefghijk"}

        pairs = runner.redaction_pairs(env, 8)

        assert [marker for _secret, marker in pairs] == [b"[REDACTED:LONG]", b"[REDACTED:EXACT]"]

    def test_empty_value_never_paired_even_with_zero_minimum(self) -> None:
        """An empty value gives no pair whatever the minimum length.

        Replacing an empty byte string inserts the marker between every byte of the file.
        """
        assert runner.redaction_pairs({"EMPTY": ""}, 0) == []

    @pytest.mark.parametrize(
        ("env", "data", "expected"),
        [
            pytest.param(
                {"A": "abcdefghij", "B": "ijklmnop"}, b"abcdefghijklmnop", b"[REDACTED:A]", id="values-overlap"
            ),
            pytest.param({"A": "aaaaaaaa"}, b"xaaaaaaaaay", b"x[REDACTED:A]y", id="value-overlaps-itself"),
            pytest.param(
                {"KEY_A_NAME": "abcdefgh", "B": "KEY_A_NAME"}, b"<abcdefgh>", b"<[REDACTED]>", id="marker-holds-value"
            ),
            pytest.param(
                {"SHORT": "abcdefgh", "LONG": "abcdefgh-ijkl"},
                b"x abcdefgh-ijkl y abcdefgh",
                b"x [REDACTED:LONG] y [REDACTED:SHORT]",
                id="value-starts-with-shorter-value",
            ),
            pytest.param(
                {"KEY": "s3cr3t-value"},
                b"\x00\xffs3cr3t-value\x80",
                b"\x00\xff[REDACTED:KEY]\x80",
                id="binary-neighbours",
            ),
        ],
    )
    def test_union_of_every_original_match_masked(self, env: dict[str, str], data: bytes, expected: bytes) -> None:
        """Every byte any secret covers in the original output is masked, and no marker spells another secret.

        Replacing one secret after another leaves the tail of an overlapping or longer secret readable, and a marker
        naming a key whose name is another secret's value would print that value. Output is never decoded, so bytes that
        are not text stay unchanged around a replaced secret.
        """
        redacted = runner.redact_bytes(data, runner.redaction_pairs(env, 8))

        assert redacted == expected
        assert not any(value.encode() in redacted for value in env.values())

    def test_published_log_over_cap_keeps_redacted_head_and_tail_within_cap(self, tmp_path: Path) -> None:
        """A raw file over the cap is published as head, marker and tail within the cap, with no secret fragment.

        Secrets sit every few bytes, so one straddles each cut point; cutting before redacting would leave part of it.
        """
        secret = b"s3cr3t-value"
        raw = tmp_path / "raw" / "run1.out"
        raw.parent.mkdir()
        raw.write_bytes(b"head" + (b"x" * 37 + secret) * 200 + b"tail" + secret)
        published = tmp_path / "run1.out"
        pairs = runner.redaction_pairs({"KEY": secret.decode()}, 8)

        runner.publish_log(raw, published, pairs, cap=1024)

        body = published.read_bytes()
        fragments = [secret[start : start + 3] for start in range(len(secret) - 2)]
        assert len(body) <= 1024
        assert body.startswith(b"head")
        assert body.endswith(b"tail[REDACTED:KEY]")
        assert b"bytes cut on the VM" in body
        assert [fragment for fragment in fragments if fragment in body] == []

    def test_published_log_over_host_cap_cut_on_vm(self, tmp_path: Path) -> None:
        """An output larger than the host's download cap is published within that cap, before any download.

        The transfer carries a whole file in one request, so an oversized log would fail every harvest; the host's own
        cut, applied only after a download, could never prevent that.
        """
        raw = tmp_path / "raw" / "run1.out"
        raw.parent.mkdir()
        with raw.open("wb") as handle:
            handle.write(b"first line\n")
            handle.truncate(colab_run.LOG_CAP + 4096)
        published = tmp_path / "run1.out"

        runner.publish_log(raw, published, [])

        assert published.stat().st_size <= colab_run.LOG_CAP
        assert published.read_bytes().startswith(b"first line\n")

    def test_published_log_is_new_file_while_raw_one_is_held(self, tmp_path: Path) -> None:
        """Publishing writes a redacted copy that later writes through a still-open raw handle cannot reach.

        A child that outlived its run may hold the raw file; on Linux the raw file is removed, on Windows the open
        handle blocks the removal and the raw file stays in the private directory.
        """
        raw = tmp_path / "raw" / "run1.out"
        raw.parent.mkdir()
        raw.write_bytes(b"token=s3cr3t-value\n")
        published = tmp_path / "run1.out"
        pairs = runner.redaction_pairs({"KEY": "s3cr3t-value"}, 8)

        with raw.open("ab") as held:
            runner.publish_log(raw, published, pairs)
            held.write(b"late s3cr3t-value\n")

        assert published.read_bytes() == b"token=[REDACTED:KEY]\n"
        if os.name != "nt":
            assert not raw.exists()


class TestFingerprint:
    """The environment fingerprint is read from ``nvidia-smi``, the TPU variable and package metadata."""

    def test_without_nvidia_smi_gpu_fields_are_none(self) -> None:
        """With no ``nvidia-smi``, no TPU variable and no framework, every unknown field is the string ``none``.

        Fingerprints compare field by field, so an absent value must be a fixed string rather than a missing key.
        """
        fingerprint = runner.collect_fingerprint(which=lambda _name: None, environ={}, version=_versions({}))

        assert fingerprint.to_record() == {
            "compute": "colab",
            "accelerator": "none",
            "GPU": "none",
            "driver": "none",
            "CUDA": "none",
            "Python": platform.python_version(),
            "framework": "none",
        }

    def test_nvidia_smi_output_parsed(self) -> None:
        """A T4 runtime's ``nvidia-smi -L`` line and header give its name, type, driver and CUDA version.

        The header sample is the one a real Colab T4 printed; the CUDA version appears only there.
        """
        fingerprint = runner.collect_fingerprint(
            which=lambda _name: "nvidia-smi", run=_fake_smi(_SMI_LIST, _SMI_HEADER), environ={}, version=_versions({})
        )

        assert (fingerprint.gpu, fingerprint.accelerator, fingerprint.driver, fingerprint.cuda) == (
            "Tesla T4",
            "T4",
            "580.82.07",
            "13.0",
        )

    def test_failed_nvidia_smi_probe_yields_none(self) -> None:
        """An ``nvidia-smi`` that exits non-zero leaves its fields ``none`` instead of failing the job.

        The fingerprint is collected after the runs; a broken probe must not discard their results.
        """
        fingerprint = runner.collect_fingerprint(
            which=lambda _name: "nvidia-smi",
            run=_fake_smi(_SMI_LIST, _SMI_HEADER, returncode=9),
            environ={},
            version=_versions({}),
        )

        assert (fingerprint.gpu, fingerprint.accelerator, fingerprint.driver, fingerprint.cuda) == ("none",) * 4

    def test_tpu_type_read_from_environment(self) -> None:
        """Without a GPU, the TPU type variable gives the accelerator in the helper's spelling.

        A TPU VM has no ``nvidia-smi``; its type is all the fingerprint can know about the device.
        """
        fingerprint = runner.collect_fingerprint(
            which=lambda _name: None, environ={"TPU_ACCELERATOR_TYPE": "v5litepod-1"}, version=_versions({})
        )

        assert (fingerprint.accelerator, fingerprint.gpu) == ("v5e1", "none")

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            pytest.param("Tesla T4", "T4", id="t4"),
            pytest.param("NVIDIA L4", "L4", id="l4"),
            pytest.param("NVIDIA A100-SXM4-40GB", "A100", id="a100"),
            pytest.param("NVIDIA H100 80GB HBM3", "H100", id="h100"),
            pytest.param("NVIDIA RTX PRO 6000 Blackwell Server Edition", "G4", id="g4"),
            pytest.param("NVIDIA L40S", "NVIDIA L40S", id="unknown-model-kept"),
        ],
    )
    def test_gpu_name_maps_to_colab_type(self, name: str, expected: str) -> None:
        """GPU model names map to the Colab type names the helper requests; an unknown model keeps its name.

        The helper compares the requested type with the baseline's accelerator before allocating, so the spellings must
        be the helper's.
        """
        assert runner.gpu_accelerator(name) == expected

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            pytest.param("v5litepod-1", "v5e1", id="v5-litepod"),
            pytest.param("v5e-1", "v5e1", id="v5e-hyphen"),
            pytest.param("v6e-1", "v6e1", id="v6e-hyphen"),
            pytest.param("V6E1", "v6e1", id="uppercase-compact"),
            pytest.param("v2-8", "v2-8", id="no-variant-kept"),
            pytest.param("", "none", id="unset"),
        ],
    )
    def test_tpu_type_maps_to_colab_spelling(self, raw: str, expected: str) -> None:
        """TPU type strings map to ``v5e1`` and ``v6e1``; one without a variant letter is kept, unset gives ``none``."""
        assert runner.tpu_accelerator(raw) == expected

    @pytest.mark.parametrize(
        ("installed", "expected"),
        [
            pytest.param({"torch": "2.8.0", "jax": "0.7.2"}, "torch==2.8.0,jax==0.7.2", id="both"),
            pytest.param({"jax": "0.7.2"}, "jax==0.7.2", id="jax-only"),
            pytest.param({}, "none", id="neither"),
        ],
    )
    def test_framework_versions_from_metadata(self, installed: dict[str, str], expected: str) -> None:
        """Installed framework versions are listed as ``name==version`` in fixed order, or ``none``.

        Colab images ship torch and jax together, so both are reported and a change in either counts as a change.
        """
        assert runner.framework_versions(_versions(installed)) == expected


class TestResultRecord:
    """The result record carries exactly the contract's fields and appears atomically."""

    def test_result_has_contract_fields(
        self, job: Path, write_spec: Callable[..., Path], write_script: Callable[[str, str], Path]
    ) -> None:
        """The record holds schema 1, the spec's identifiers, a seven-field string ``env`` and the runs.

        The host refuses records it does not recognise, so the key set is part of the contract.
        """
        script = write_script("ok", "print('ok')\n")
        spec = write_spec(command=_command(script), job_id="job-42", snapshot="snap-9", runtime="airig-r1-1")

        runner.main(["job", str(spec)])
        result = _result(job)

        assert list(result) == ["schema", "job_id", "snapshot", "runtime", "env", "runs"]
        assert (result["schema"], result["job_id"], result["snapshot"], result["runtime"]) == (
            1,
            "job-42",
            "snap-9",
            "airig-r1-1",
        )
        assert list(result["env"]) == _ENV_KEYS
        assert all(isinstance(value, str) for value in result["env"].values())

    def test_failed_replace_leaves_no_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """When the final move fails, neither the result nor the temporary file is left behind.

        A reader must see the complete record or nothing; a half-written temporary file must not linger either.
        """

        def _refuse(_src: object, _dst: object) -> None:
            """Fail the way a full disk or a permission error would."""
            raise OSError("replace refused")

        monkeypatch.setattr(runner.os, "replace", _refuse)

        with pytest.raises(OSError, match="replace refused"):
            runner.write_result_atomic(tmp_path / "result.json", {"schema": 1})

        assert list(tmp_path.iterdir()) == []


class TestCommandLine:
    """``main`` argument handling and the script run as its own process."""

    def test_script_run_as_cell_does_exits_zero_with_result(
        self, job: Path, write_spec: Callable[..., Path], write_script: Callable[[str, str], Path]
    ) -> None:
        """Run as ``[python, script, "job", SPEC]``, the way the Colab cell starts it, the process exits 0.

        The cell passes the runner's exit status on as its own, so the ``__main__`` block must turn ``main``'s result
        into the process exit code and leave a result file behind.
        """
        script = write_script("ok", "print('ok')\n")
        spec = write_spec(command=_command(script))

        completed = subprocess.run(
            [sys.executable, str(_SCRIPT), "job", str(spec)], capture_output=True, timeout=120, check=False
        )

        assert completed.returncode == 0
        assert b"RESULT=" in completed.stdout
        assert _result(job)["runs"] == [{"exit": 0, "timed_out": False}]

    def test_unknown_mode_is_usage_error(self, write_spec: Callable[..., Path]) -> None:
        """A mode other than ``job`` or ``setup`` exits 2 through argparse.

        The cell passes the mode literally, so a typo there must fail loudly rather than pick a default.
        """
        with pytest.raises(SystemExit) as caught:
            runner.main(["train", str(write_spec())])

        assert caught.value.code == 2
