"""Offline stand-ins for the Colab helper's seams: a simulated Colab server, a clock, transcripts and a harness.

``FakeColab`` answers the argv ``colab_run.py`` builds for the pinned CLI with the texts the 0.8.1 CLI prints (read from
its source and a real smoke run), keeps server-side assignments, stores uploaded files by VM path, runs the helper's
prepare and deploy cells in memory and plays the VM runner for job cells. Nothing here touches the network.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import hashlib
import io
import json
import os
import re
import signal
import subprocess
import tarfile
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from unittest import mock

import colab_run
from _colab import remote as colab_remote

#: Environment fingerprint a T4 runtime reports.
T4_ENV = {
    "compute": "colab",
    "accelerator": "T4",
    "GPU": "Tesla T4",
    "driver": "580.82.07",
    "CUDA": "13.0",
    "Python": "3.12.11",
    "framework": "torch 2.9.0",
}
#: Answer texts the real CLI prints for each ``new`` outcome.
NEW_TEXTS = {
    "entitlement": "[colab] Backend rejected accelerator 'T4'. You may not have quota or entitlement for this "
    "accelerator on your account.",
    "too-many": "[colab] Allocation refused (precondition failed). This can mean too many active sessions.",
    "capacity": "[colab] Backend returned HTTP 503 while allocating T4. Otherwise, capacity for this runtime may be "
    "temporarily unavailable; wait and retry.",
    "lost": "[colab] Allocation request for T4 timed out. Run `colab sessions` to check if an assignment succeeded.",
}
#: Exec outputs that prove the job cell ended (the runner's own error line) or carry a credential refusal.
_DEFINITE_EXEC_FAILURES = {
    "runner-failed": "ERROR=failed RunnerError: workdir /content/airig/demo/repo is not a directory\n",
    "auth": "2026-12-09 10:00:00,1 - colab_cli - DEBUG - Response: 401 Unauthorized\n",
}
_JOB_CELL = re.compile(
    r'sys\.executable, "(?P<runner>[^"]+)", (?P<mode>"[^"]*"), (?P<spec>"[^"]*"), "--budget-s", "(?P<budget>\d+)", "--min-run-s", "\d+"\]'
)
_ARGS_LINE = re.compile(r"^ARGS = json\.loads\((?P<literal>.*)\)$", re.MULTILINE)


class Killed(BaseException):
    """Stand in for the helper process dying in the middle of a call."""


class FakeClock:
    """Wall clock that moves only when the code under test sleeps or a test advances it."""

    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        """Return the current fake time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Advance the clock instead of sleeping and remember the delay."""
        self.sleeps.append(seconds)
        self.now += seconds


@dataclass
class FakeColab:
    """Simulated Colab server and CLI, called through the helper's single runner seam."""

    clock: FakeClock
    balance: str = "100.00"
    assignments: dict[str, tuple[str, str]] = field(default_factory=dict)
    remote: dict[str, bytes] = field(default_factory=dict)
    modes: dict[str, int] = field(default_factory=dict)
    calls: list[list[str]] = field(default_factory=list)
    envs: list[dict[str, str]] = field(default_factory=list)
    new_outcomes: list[str] = field(default_factory=list)
    usage_failures: list[str] = field(default_factory=list)
    #: Email ``whoami`` names; None makes the call fail.
    account: str | None = "owner@example.invalid"
    #: Runtimes ``usage`` counts but ``sessions`` does not name.
    unlisted_active: int = 0
    #: Runtime seconds each submitted job cell was given.
    budgets: list[int] = field(default_factory=list)
    stop_by_name_noop: bool = False
    stop_noop: bool = False
    job_mode: str = "ok"
    #: ``limit_s`` the result gives each run in turn, as the runner does for a run the budget cut.
    run_limits: list[int] = field(default_factory=list)
    run_exits: list[int] = field(default_factory=list)
    log_bytes: int = 0
    #: What the job prints beside its metric, and the files it leaves in its working directory.
    job_stdout: bytes = b""
    job_files: dict[str, bytes] = field(default_factory=dict)
    #: Endings of remote paths the file service answers as missing although the job wrote them.
    absent: set[str] = field(default_factory=set)
    #: How many more times a download of a file name fails before it gets through.
    flaky_downloads: dict[str, int] = field(default_factory=dict)
    #: Whether the runner of a job that still runs gives its regular sign of life.
    beating: bool = True
    #: Whether a finished job left its progress record.
    job_progress: bool = True
    #: Name of the file each part on the runtime was cut from: what a test says of a file holds for its parts too.
    origins: dict[str, str] = field(default_factory=dict)
    #: Seconds a download takes per file name; it is cut off like the CLI when the call has less left.
    slow_downloads: dict[str, float] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=lambda: dict(T4_ENV))
    pending_specs: list[dict] = field(default_factory=list)
    on_new: Callable[[str], None] | None = None
    on_exec: Callable[[str], None] | None = None
    #: Called after a ``sessions`` answer is built, so a change it makes is missing from the listing it ends.
    on_sessions: Callable[[], None] | None = None
    sessions_text: str | None = None
    hidden: set[str] = field(default_factory=set)
    fail_usage_from: int | None = None
    counter: int = 0
    deploy_exit: int | None = None
    deploy_exits: list[int] = field(default_factory=list)
    deploy_text: str = ""
    missing_logs: set[str] = field(default_factory=set)
    result_override: bytes | None = None
    failing_downloads: set[str] = field(default_factory=set)
    #: File names whose download the service refuses for want of a sign-in.
    refused_downloads: set[str] = field(default_factory=set)
    failing_uploads: set[str] = field(default_factory=set)
    call_seconds: dict[str, float] = field(default_factory=dict)
    on_upload: Callable[[str], None] | None = None
    transfers: list[tuple[str, int]] = field(default_factory=list)
    #: Machine shape ``sessions`` lists per endpoint; an endpoint not named here is ``Standard``.
    shapes: dict[str, str] = field(default_factory=dict)
    #: False plays an account without the High-RAM entitlement: ``new --high-mem`` still allocates a Standard shape.
    high_ram_granted: bool = True
    #: False plays a CLI build whose ``sessions`` rows carry no ``Shape:`` field.
    shape_listed: bool = True

    # ---- seam ----------------------------------------------------------------------------------------------
    def __call__(self, argv: Sequence[str], timeout: float, env: Mapping[str, str]) -> colab_run.CliResult:
        """Answer one CLI argv as the 0.8.1 CLI would."""
        prefix = [*colab_run.CLI_PREFIX, "--logtostderr", "--auth"]
        assert list(argv[: len(prefix)]) == prefix, argv
        args = list(argv[len(prefix) + 1 :])
        self.calls.append(args)
        self.envs.append(dict(env))
        spent = self.call_seconds.get(args[0], 0.0)
        if spent > timeout:
            # The real runner kills the call's process group at its time limit; nothing reaches the server.
            self.clock.now += timeout
            return colab_run.CliResult(-9, "", "", timed_out=True)
        self.clock.now += spent
        handler = getattr(self, f"_cmd_{args[0]}")
        return handler(args[1:], timeout)

    def commands(self, name: str) -> list[list[str]]:
        """Return the argument lists of every call of one CLI subcommand."""
        return [call for call in self.calls if call[0] == name]

    def argv_text(self) -> str:
        """Return every argument of every call as one space-joined text."""
        return " ".join(token for call in self.calls for token in call)

    # ---- account and listing -------------------------------------------------------------------------------
    def _cmd_whoami(self, _args: list[str], _timeout: float) -> colab_run.CliResult:
        if self.account is None:
            return colab_run.CliResult(1, "", "[colab] whoami: tokeninfo request failed\n")
        return colab_run.CliResult(0, f"Auth provider: oauth2\nEmail:         {self.account}\n")

    def _cmd_usage(self, _args: list[str], _timeout: float) -> colab_run.CliResult:
        if self.usage_failures:
            return colab_run.CliResult(1, "", self.usage_failures.pop(0))
        earlier = len(self.commands("usage")) - 1
        if self.fail_usage_from is not None and earlier >= self.fail_usage_from:
            return colab_run.CliResult(1, "", "[colab] Warning: failed to fetch compute-unit info: network\n")
        text = (
            f"Current balance: {self.balance} compute units\nUsage rate: 0.16/hr\n"
            f"Active assignments: {len(set(self.assignments) - self.hidden) + self.unlisted_active}\n"
        )
        return colab_run.CliResult(0, text)

    def _cmd_sessions(self, _args: list[str], _timeout: float) -> colab_run.CliResult:
        result = self._sessions_answer()
        if self.on_sessions is not None:
            self.on_sessions()
        return result

    def _sessions_answer(self) -> colab_run.CliResult:
        """Build the ``sessions`` answer from the assignments the server holds now."""
        if self.sessions_text is not None:
            return colab_run.CliResult(0, self.sessions_text)
        listed = {endpoint: owner for endpoint, owner in self.assignments.items() if endpoint not in self.hidden}
        if not listed:
            return colab_run.CliResult(0, "[colab] No active sessions found on server.\n")
        lines = []
        for endpoint, (name, hw) in listed.items():
            shape = f" | Shape: {self.shapes.get(endpoint, 'Standard')}" if self.shape_listed else ""
            variant = "DEFAULT" if hw.upper() == "CPU" else "GPU"
            lines.append(f"[{name}] {endpoint} | Hardware: {hw.upper()}{shape} | Variant: {variant}")
        return colab_run.CliResult(0, "\n".join(lines) + "\n")

    def assign(self, name: str, hw: str = "T4", shape: str = "Standard") -> str:
        """Create a server-side assignment of one hardware type and machine shape and return its endpoint."""
        self.counter += 1
        endpoint = f"gpu-{hw.lower()}-s-ep{self.counter}"
        self.assignments[endpoint] = (name, hw)
        self.shapes[endpoint] = shape
        return endpoint

    def endpoint_of(self, name: str) -> str | None:
        """Return the endpoint assigned under a local name."""
        return next((endpoint for endpoint, (owner, _hw) in self.assignments.items() if owner == name), None)

    # ---- allocation ----------------------------------------------------------------------------------------
    def _cmd_new(self, args: list[str], _timeout: float) -> colab_run.CliResult:
        name = args[args.index("-s") + 1]
        # Neither --gpu nor --tpu allocates a CPU runtime; --high-mem asks for the High-RAM shape.
        flag = next((flag for flag in ("--gpu", "--tpu") if flag in args), None)
        hw = args[args.index(flag) + 1] if flag is not None else "CPU"
        shape = "High-RAM" if "--high-mem" in args and self.high_ram_granted else "Standard"
        if self.on_new is not None:
            self.on_new(name)
        outcome = self.new_outcomes.pop(0) if self.new_outcomes else "ok"
        if outcome == "ok":
            self.assign(name, hw, shape)
            return colab_run.CliResult(0, f"[colab] Creating session '{name}'...\n[colab] Session READY.\n")
        if outcome.endswith("-leak"):
            self.assign("?", hw, shape)
            outcome = outcome.removesuffix("-leak")
        if outcome == "timeout-named":
            self.assign(name, hw, shape)
            return colab_run.CliResult(-9, "", "", timed_out=True)
        if outcome == "timeout":
            return colab_run.CliResult(-9, "", "", timed_out=True)
        return colab_run.CliResult(1, f"[colab] Creating session '{name}'...\n", NEW_TEXTS[outcome])

    def _cmd_stop(self, args: list[str], _timeout: float) -> colab_run.CliResult:
        target = args[args.index("-s") + 1]
        endpoint = self.endpoint_of(target)
        if endpoint is not None:
            if not self.stop_by_name_noop and not self.stop_noop:
                del self.assignments[endpoint]
            return colab_run.CliResult(0, "[colab] Session terminated.\n")
        if target in self.assignments:
            if not self.stop_noop:
                del self.assignments[target]
            return colab_run.CliResult(0, "[colab] Session terminated.\n")
        return colab_run.CliResult(1, "", f"[colab] Session '{target}' not found.\n")

    # ---- files ---------------------------------------------------------------------------------------------
    def _missing(self, name: str) -> colab_run.CliResult | None:
        if self.endpoint_of(name) is None:
            return colab_run.CliResult(1, f"[colab] Session '{name}' not found.\n")
        return None

    def _cmd_upload(self, args: list[str], _timeout: float) -> colab_run.CliResult:
        name, local, remote = args[1], args[2], args[3]
        missing = self._missing(name)
        if missing is not None:
            return missing
        if self.on_upload is not None:
            self.on_upload(remote)
        if PurePosixPath(remote).name in self.failing_uploads:
            return colab_run.CliResult(1, "", "[colab] Upload failed: 503 Server Error: Service Unavailable\n")
        self.remote["/" + remote] = Path(local).read_bytes()
        self.transfers.append((remote, len(self.remote["/" + remote])))
        return colab_run.CliResult(0, f"[colab] Uploaded '{local}' to '{remote}'\n")

    def _cmd_download(self, args: list[str], timeout: float) -> colab_run.CliResult:
        name, remote, local = args[1], args[2], args[3]
        names = (PurePosixPath(remote).name, self.origins.get("/" + remote, ""))
        takes = next((self.slow_downloads[named] for named in names if named in self.slow_downloads), 0)
        self.clock.now += min(takes, timeout)
        if takes > timeout:
            return colab_run.CliResult(-9, "", "", timed_out=True)
        missing = self._missing(name)
        if missing is not None:
            return missing
        if self.refused_downloads.intersection(names):
            return colab_run.CliResult(1, "", _DEFINITE_EXEC_FAILURES["auth"])
        flaky = next((named for named in names if self.flaky_downloads.get(named)), None)
        if flaky is not None:
            self.flaky_downloads[flaky] -= 1
        if flaky is not None or self.failing_downloads.intersection(names):
            return colab_run.CliResult(1, "", "[colab] Download failed: 503 Server Error: Service Unavailable\n")
        data = self.remote.get("/" + remote)
        homes = {str(PurePosixPath(spec["result_path"]).parent / "alive") for spec in self.pending_specs}
        if data is None and self.beating and "/" + remote in homes:
            data = f"{self.clock.now:<16.0f}".encode()
        if data is None or remote.endswith(tuple(self.absent)):
            return colab_run.CliResult(1, f"[colab] Download failed: File or directory not found: {remote}\n")
        Path(local).write_bytes(data)
        self.transfers.append((remote, len(data)))
        return colab_run.CliResult(0, f"[colab] Downloaded '{remote}' to '{local}'\n")

    # ---- cells ---------------------------------------------------------------------------------------------
    def _cmd_exec(self, args: list[str], timeout: float) -> colab_run.CliResult:
        name = args[1]
        assert args[2:3] == ["-f"], args
        assert args[4:] == ["--timeout", "0"], args
        missing = self._missing(name)
        if missing is not None:
            return missing
        source = Path(args[3]).read_text(encoding="utf-8")
        if self.on_exec is not None:
            self.on_exec(_cell_kind(source))
        if source.startswith("# airig-cell: prepare"):
            return colab_run.CliResult(0, "prepared\n")
        if source.startswith("# airig-cell: deploy"):
            return self._deploy(_cell_args(source))
        if source.startswith("# airig-cell: fetch"):
            return self._fetch(_cell_args(source))
        match = _JOB_CELL.search(source)
        assert match is not None, source
        assert json.loads(f'"{match["runner"]}"') == str(colab_run.VM_RUNNER)
        assert "/" + str(colab_run.VM_RUNNER).lstrip("/") in self.remote, "runner was not uploaded"
        self.budgets.append(int(match["budget"]))
        spec = json.loads(self.remote[json.loads(match["spec"])])
        return self._job(spec, timeout)

    def _deploy(self, args: dict) -> colab_run.CliResult:
        """Play the deploy cell: verify every upload, then publish runner, tree and marker together."""
        if self.deploy_exits:
            return colab_run.CliResult(self.deploy_exits.pop(0), self.deploy_text)
        if self.deploy_exit is not None:
            return colab_run.CliResult(self.deploy_exit, self.deploy_text)
        archive = self.remote.pop(args["archive"])
        if hashlib.sha256(archive).hexdigest() != args["archive_sha"]:
            return colab_run.CliResult(10, "archive digest mismatch\n")
        if hashlib.sha256(self.remote[args["runner_incoming"]]).hexdigest() != args["runner_sha"]:
            return colab_run.CliResult(13, "runner digest mismatch\n")
        tree = PurePosixPath(args["dest"])
        for path in [path for path in self.remote if path.startswith(f"{tree}/")]:
            del self.remote[path]
            self.modes.pop(path, None)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar.getmembers():
                path = str(tree / member.name)
                self.remote[path] = tar.extractfile(member).read()  # type: ignore[union-attr]
                self.modes[path] = member.mode
        self.remote[args["runner"]] = self.remote.pop(args["runner_incoming"])
        self.remote[args["marker"]] = args["snapshot"].encode()
        return colab_run.CliResult(0, f"deployed {args['snapshot']}\n")

    def _fetch(self, args: dict) -> colab_run.CliResult:
        """Play the fetch cell: copy each listed output in parts (head and tail past the cap) and write a manifest."""
        cap, step = args["cap"], args["part"]
        half = (args["cut"] - 256) // 2
        files: list[dict] = []
        for path in [path for path in self.remote if path.startswith(f"{PurePosixPath(args['out']).parent}/")]:
            del self.remote[path]
        for index, rel in enumerate(args["paths"]):
            data = self.remote.get(f"{args['tree']}/{rel}")
            if data is None or rel.endswith(tuple(self.absent)):
                files.append({"present": False})
                continue
            marker = f"\n[... {len(data) - 2 * half} bytes cut on the VM; head and tail kept ...]\n".encode()
            body = data if len(data) <= cap else data[:half] + marker + data[-half:]
            parts = [body[start : start + step] for start in range(0, len(body), step)] or [b""]
            pieces = {f"{args['out']}/{index}-{part}": piece for part, piece in enumerate(parts)}
            self.remote.update(pieces)
            self.origins.update(dict.fromkeys(pieces, PurePosixPath(rel).name))
            sha = hashlib.sha256(body).hexdigest()
            cut = len(data) > cap
            files.append({"present": True, "size": len(body), "cut": cut, "parts": len(parts), "sha256": sha})
        self.remote[f"{args['out']}/manifest.json"] = json.dumps({"files": files}).encode()
        return colab_run.CliResult(0, f"bounded {len(files)}\n")

    def _job(self, spec: dict, timeout: float) -> colab_run.CliResult:
        assert spec["schema"] == 1
        assert 0 < timeout <= spec["timeout_s"] * spec["repeats"] + colab_run.EXEC_MARGIN_S
        if self.job_mode in _DEFINITE_EXEC_FAILURES:
            return colab_run.CliResult(1, "", _DEFINITE_EXEC_FAILURES[self.job_mode])
        if self.job_mode == "vanish":
            self.hidden.add(self.endpoint_of(spec["runtime"]) or "")
            return colab_run.CliResult(1, "", "Traceback (most recent call last):\nConnectionError: connection reset\n")
        if self.job_mode == "lose":
            self.assignments.pop(self.endpoint_of(spec["runtime"]) or "", None)
            return colab_run.CliResult(1, "[colab] Session appears to be lost (404/401). Cleaning up.\n")
        if self.job_mode == "pending":
            self.pending_specs.append(spec)
            return colab_run.CliResult(-9, "", "", timed_out=True)
        if self.job_mode == "none":
            return colab_run.CliResult(1, "", "Traceback (most recent call last):\nRuntimeError: kernel died\n")
        self.write_result(spec)
        if self.job_mode == "result-then-error":
            return colab_run.CliResult(1, "", _DEFINITE_EXEC_FAILURES["runner-failed"])
        return colab_run.CliResult(-9, "", "", timed_out=True) if self.job_mode == "late" else colab_run.CliResult(0)

    def write_result(self, spec: dict) -> None:
        """Write the result and per-run logs the VM runner would leave for one spec."""
        exits = self.run_exits or [0] * spec["repeats"]
        runs = [{"exit": code, "timed_out": False} for code in exits[: spec["repeats"]]]
        for run, limit_s in zip(runs, self.run_limits):
            run["limit_s"] = limit_s
        result = {
            "schema": 1,
            "job_id": spec["job_id"],
            "snapshot": spec["snapshot"],
            "runtime": spec["runtime"],
            "env": self.env,
            "runs": runs,
        }
        self.remote[spec["result_path"]] = self.result_override or json.dumps(result).encode()
        for name, data in self.job_files.items():
            self.remote[f"{spec['workdir']}/{name}"] = data
        if self.job_files and self.job_progress:
            progress = PurePosixPath(spec["result_path"]).parent / "progress.json"
            self.remote[str(progress)] = json.dumps({"saved": list(self.job_files)}).encode()
        for index in range(1, spec["repeats"] + 1):
            metric = f"metric: {index}.5\n".encode()
            padding = b"x" * self.log_bytes
            stdout = b"stdout head\n" + padding + b"\n" + metric if padding else metric
            stdout += self.job_stdout
            stderr = b"stderr head\n" + padding + b"\nstderr tail\n" if padding else b""
            for name, data in ((f"run{index}.out", stdout), (f"run{index}.err", stderr)):
                if name not in self.missing_logs:
                    self.remote[f"{spec['logs_dir']}/{name}"] = data

    def finish_pending(self) -> None:
        """Let every job that was still running write its result."""
        for spec in self.pending_specs:
            self.write_result(spec)
        self.pending_specs.clear()


def _cell_kind(source: str) -> str:
    """Return ``prepare``, ``deploy``, ``fetch`` or ``job`` for one helper cell."""
    for kind in ("prepare", "deploy", "fetch"):
        if source.startswith(f"# airig-cell: {kind}"):
            return kind
    return "job"


def _cell_args(source: str) -> dict:
    """Read the JSON arguments embedded in a helper cell."""
    match = _ARGS_LINE.search(source)
    assert match is not None, source
    return json.loads(ast.literal_eval(match["literal"]))


@dataclass
class Outcome:
    """Exit code and printed lines of one helper call."""

    code: int
    lines: list[str]

    def value(self, key: str) -> str | None:
        """Return the value of the first ``KEY=value`` line, or None."""
        prefix = f"{key}="
        return next((line[len(prefix) :] for line in self.lines if line.startswith(prefix)), None)

    def values(self, key: str) -> list[str]:
        """Return the values of every ``KEY=value`` line with this key."""
        prefix = f"{key}="
        return [line[len(prefix) :] for line in self.lines if line.startswith(prefix)]

    @property
    def text(self) -> str:
        """Return every printed line joined."""
        return "\n".join(self.lines)


#: Detail lines that report a release; output holding one must end with the ``RELEASE=`` verdict line.
_RELEASE_DETAILS = ("RELEASED=", "FENCED=", "STOP_CMD=")


def _check_release_line(args: Sequence[str], out: Sequence[str]) -> None:
    """Assert the release-line contract on one helper call's output."""
    verdicts = [index for index, line in enumerate(out) if line.startswith("RELEASE=")]
    assert len(verdicts) <= 1, out
    assert verdicts in ([], [len(out) - 1]), out
    needed = "down" in args or any(line.startswith(_RELEASE_DETAILS) for line in out)
    assert not needed or verdicts, out
    assert not verdicts or out[-1] in ("RELEASE=verified", "RELEASE=none-held", "RELEASE=unverified"), out


def _check_held_back(code: int, out: Sequence[str]) -> None:
    """Assert the held-back contract: ``LOCKED=1``, ``HOLDER=``, ``CHECK_CMD=``, ``NEXT=retry`` in order, exit 3.

    A held-back call never prints ``RELEASE=``: nothing was stopped, and the call repeated later does the work.
    """
    if "LOCKED=1" not in out:
        return
    assert code == 3, out
    marks = ["LOCKED=1", "HOLDER=", "CHECK_CMD=", "NEXT=retry"]
    found = [next((index for index, line in enumerate(out) if line.startswith(mark)), -1) for mark in marks]
    assert -1 not in found, out
    assert found == sorted(found), out
    assert not any(line.startswith("RELEASE=") for line in out), out


def git(repo: Path, *args: str) -> str:
    """Run git in a test checkout with a fixed identity and no inherited repository variables."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    proc = subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        capture_output=True,
        env=env,
        timeout=60,
        check=True,
    )
    return proc.stdout.decode("utf-8")


def make_repo(root: Path) -> Path:
    """Create a small committed checkout with ignored ``.temp``, ``state`` and ``.env.colab`` paths."""
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "core.autocrlf", "false")
    (repo / ".gitignore").write_text(".temp/\n.env.colab\nstate/\n", encoding="utf-8", newline="\n")
    (repo / "train.py").write_text("print('metric: 1.0')\n", encoding="utf-8", newline="\n")
    (repo / "README.md").write_text("# demo\n", encoding="utf-8", newline="\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")
    return repo


@dataclass
class Harness:
    """A checkout, a state file, a fake Colab and a host wired together for one test."""

    root: Path
    repo: Path
    clock: FakeClock
    fake: FakeColab
    environ: dict[str, str]
    platform: str = "linux"
    uvx: bool = True
    cuda_lines: str | None = None
    local_calls: list[list[str]] = field(default_factory=list)
    #: Allocation-name tokens the host hands out, one per attempt; once spent it hands out ``""``, which leaves names
    #: as ``airig-<run>-<n>`` so the literal names of most tests stay valid.
    tokens: list[str] = field(default_factory=list)

    def _token(self) -> str:
        """Hand out the next allocation-name token, or none."""
        return self.tokens.pop(0) if self.tokens else ""

    @property
    def state_path(self) -> Path:
        """Return the state file the helper owns a block of."""
        return self.repo / "state" / "state.json"

    @property
    def config(self) -> Path:
        """Return the Claude config home the transcript lives under."""
        return Path(self.environ["CLAUDE_CONFIG_DIR"])

    @property
    def transcript(self) -> Path:
        """Return this session's transcript path."""
        return self.config / "projects" / "-repo" / f"{self.environ['CLAUDE_CODE_SESSION_ID']}.jsonl"

    def _which(self, name: str) -> str | None:
        if name == "uvx" and self.uvx:
            return "/fake/bin/uvx"
        if name == "nvidia-smi" and self.cuda_lines is not None:
            return "/fake/bin/nvidia-smi"
        return None

    def _local(self, argv: Sequence[str], _timeout: float, _env: Mapping[str, str]) -> colab_run.CliResult:
        self.local_calls.append(list(argv))
        if self.cuda_lines == "fail":
            return colab_run.CliResult(9, "", "NVIDIA-SMI has failed")
        return colab_run.CliResult(0, self.cuda_lines or "")

    def host(self, out: list[str]) -> colab_run.Host:
        """Build the host whose every seam points at this harness."""
        runner = self.root / "runner" / "colab_vm_runner.py"
        runner.parent.mkdir(exist_ok=True)
        if not os.path.lexists(runner):
            runner.write_text("# stand-in VM runner\n", encoding="utf-8")
        return colab_run.Host(
            run=self.fake,
            local=self._local,
            platform=self.platform,
            clock=self.clock,
            sleep=self.clock.sleep,
            environ=self.environ,
            home=self.root / "home",
            which=self._which,
            runner_script=runner,
            write=out.append,
            token=self._token,
        )

    def call(self, *args: str) -> Outcome:
        """Run one helper subcommand against this checkout and state file.

        Every call is checked against the release-line contract: at most one ``RELEASE=`` line and only as the last
        line; ``down`` always ends with one, and so does any output that reports a release (``RELEASED=``,
        ``FENCED=``, ``STOP_CMD=``). A failed call or a status report must print exactly one ``NEXT=`` line.
        """
        out: list[str] = []
        argv = ["--repo", str(self.repo), "--state-file", str(self.state_path), *args]
        code = colab_run.main(argv, self.host(out))
        _check_release_line(args, out)
        _check_held_back(code, out)
        self._check_verified_release(args, out)
        outcome = Outcome(code, out)
        assert len(outcome.values("NEXT")) == int(code != 0 or args[0] == "status"), outcome.text
        return outcome

    def _check_verified_release(self, args: Sequence[str], out: Sequence[str]) -> None:
        """Require an empty state runtime and no active entry named for the run, unnamed, or explicitly selected."""
        if "--state-file" in args or not out or out[-1] not in ("RELEASE=verified", "RELEASE=none-held"):
            return
        run = None
        if self.state_path.exists():
            block = json.loads(self.state_path.read_text(encoding="utf-8")).get("colab", {})
            assert block.get("runtime") is None, out
            run = block.get("run")
        named = args[args.index("--name") + 1] if "--name" in args else None
        folder = self.repo / ".temp" / "colab" / "registry"
        for path in folder.glob("*.json"):
            if path.name.startswith("."):
                continue
            match = re.fullmatch(r"airig-([A-Za-z0-9][A-Za-z0-9._-]{0,47})-[0-9]+(?:-x[0-9a-f]{6})?", path.stem)
            assert match, (path.name, out)
            assert run, (path.name, out)
            assert match[1] != run, (path.name, out)
            assert path.stem != named, (path.name, out)

    def call_watching(self, watch: Callable[[str], None], *args: str) -> Outcome:
        """Run one helper subcommand whose every printed line is first kept, then shown to ``watch``, which may act."""
        lines: list[str] = []

        def write(line: str) -> None:
            """Keep the line, then let the test act on it."""
            lines.append(line)
            watch(line)

        argv = ["--repo", str(self.repo), "--state-file", str(self.state_path), *args]
        code = colab_run.main(argv, dataclasses.replace(self.host(lines), write=write))
        return Outcome(code, lines)

    def call_dying_at(self, prefix: str, *args: str) -> list[str]:
        """Run one helper subcommand whose process dies while printing its first line that starts with a prefix.

        Returns the lines printed before it died.
        """
        out: list[str] = []

        def write(line: str) -> None:
            """Print a line, or die on the first one with the prefix."""
            if line.startswith(prefix):
                raise Killed(line)
            out.append(line)

        host = dataclasses.replace(self.host(out), write=write)
        argv = ["--repo", str(self.repo), "--state-file", str(self.state_path), *args]
        try:
            colab_run.main(argv, host)
        except Killed:
            return out
        raise AssertionError(f"the call never printed a line starting with {prefix}: {out}")

    @property
    def lock_path(self) -> Path:
        """Return the sole runtime lease file of the demo run."""
        return self.repo / ".temp" / "colab" / "demo" / "runtime.lock"

    def job_cells(self) -> int:
        """Return how many job cells (not prepare, deploy or fetch cells) the fake ran."""
        return sum(1 for call in self.fake.commands("exec") if Path(call[4]).name.startswith("job-"))

    def newest_question(self) -> str:
        """Return the text of the newest question file the helper wrote."""
        folder = self.repo / ".temp" / "colab" / "demo"
        newest = max(folder.glob("question-*.txt"), key=lambda path: int(path.stem.split("-")[1]))
        return newest.read_text(encoding="utf-8")

    def question_line(self, marker: str) -> str:
        """Return the first line of the newest question holding a marker text."""
        return next(line for line in self.newest_question().splitlines() if marker in line)

    def answer(
        self,
        question: str,
        answer: str = "Approve once",
        *,
        header: str = colab_run.QUESTION_HEADER,
        options: Sequence[str] = colab_run.QUESTION_OPTIONS,
        prefilled: bool = False,
        sidechain: bool = False,
        is_error: bool = False,
        answered: bool = True,
    ) -> None:
        """Append one AskUserQuestion call and its answer to the session transcript, shaped as Claude Code writes."""
        call_id = f"toolu_{uuid.uuid4().hex[:24]}"
        asked = {
            "question": question,
            "header": header,
            "options": [{"label": label, "description": f"{label} effect"} for label in options],
            "multiSelect": False,
        }
        model_input = {"questions": [asked], **({"answers": {question: answer}} if prefilled else {})}
        call = {
            "type": "assistant",
            "isSidechain": sidechain,
            "message": {
                "content": [{"type": "tool_use", "id": call_id, "name": "AskUserQuestion", "input": model_input}]
            },
            "wireToolInputs": {call_id: model_input},
        }
        block = {"type": "tool_result", "tool_use_id": call_id, "content": f'"{question}"="{answer}"'}
        result = {
            "type": "user",
            "isSidechain": sidechain,
            "message": {"content": [{**block, "is_error": True} if is_error else block]},
            "toolUseResult": {"questions": [asked], "answers": {question: answer}, "annotations": {}},
        }
        lines = [call, result] if answered else [call]
        self.transcript.parent.mkdir(parents=True, exist_ok=True)
        with self.transcript.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("".join(json.dumps(line) + "\n" for line in lines))

    def approve(self, *request_flags: str) -> Outcome:
        """Write a request with the default commands (``--hw T4`` unless the flags name one) and answer ``Approve
        once``."""
        hw = () if "--hw" in request_flags else ("--hw", "T4")
        outcome = self.call("request", "--run", "demo", *hw, *DEFAULT_COMMANDS, *request_flags)
        assert outcome.code == 0, outcome.text
        self.answer(self.newest_question())
        return outcome

    def ready(self, *request_flags: str) -> None:
        """Approve, allocate and sync, leaving a runtime with the approved snapshot deployed."""
        self.approve(*request_flags)
        sync = ("sync", "--worktree") if "--worktree" in request_flags else ("sync",)
        for step in (("up",), sync):
            outcome = self.call(*step)
            assert outcome.code == 0, outcome.text

    def block(self) -> dict:
        """Return the helper's block of the state file."""
        return json.loads(self.state_path.read_text(encoding="utf-8"))["colab"]

    def registry(self) -> list[dict]:
        """Return both active and archived registry records, ordered by allocation name."""
        folder = self.repo / ".temp" / "colab" / "registry"
        paths = [*folder.glob("*.json"), *(folder / "closed").glob("*.json")]
        return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(paths, key=lambda path: path.name)]


def entry_record(name: str, state_file: Path, created_at: float, **changes: object) -> dict:
    """Return a registry record with every field the helper writes, as ``up`` leaves an open intent, then changed."""
    return {
        "name": name,
        "state": "open",
        "baseline": [],
        "state_file": str(state_file),
        "created_at": created_at,
        "hw": "T4",
        "endpoint": None,
        "released_endpoint": None,
        "candidates": [],
        "refused": False,
        "allocated": False,
        "ended_at": None,
        "schema": 1,
        **changes,
    }


def write_entry(harness: Harness, record: dict) -> Path:
    """Write one registry record under its own name in the test checkout's registry and return its path."""
    folder = harness.repo / ".temp" / "colab" / "registry"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{record['name']}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def own_sibling(harness: Harness, name: str = "airig-demo-2") -> str:
    """Record another allocation of the run, assigned and recorded by this state file, and return its endpoint."""
    endpoint = harness.fake.assign(name)
    record = entry_record(name, harness.state_path, harness.clock.now, state="active", endpoint=endpoint)
    write_entry(harness, {**record, "allocated": True})
    return endpoint


def set_baseline(harness: Harness, **changes: str) -> None:
    """Store the fake's T4 environment, with some fields changed, as the run's baseline fingerprint."""
    result = harness.root / "baseline.json"
    result.write_text(json.dumps({"schema": 1, "env": {**T4_ENV, **changes}}), encoding="utf-8")
    stored = harness.call("state", "fingerprint", "set", "--from-result", str(result))
    assert stored.code == 0, stored.text


@contextlib.contextmanager
def deploy_end_unseen(harness: Harness) -> Iterator[None]:
    """Let every deploy cell replace the tree for real while its client times out before it sees the cell end."""
    deploy = harness.fake._deploy

    def deploy_then_time_out(args: dict) -> colab_run.CliResult:
        """Deploy, then answer as a call killed at its time limit."""
        deploy(args)
        return colab_run.CliResult(-9, "", "", timed_out=True)

    with mock.patch.object(harness.fake, "_deploy", deploy_then_time_out):
        yield


def busy_kernel(harness: Harness, monkeypatch: object) -> list[bool]:
    """Make every barrier (prepare) cell time out, as while the kernel still runs an earlier cell; return the switch.

    Set the returned list's only item to False to let the kernel go idle again.
    """
    busy = [True]
    run_cell = harness.fake._cmd_exec

    def run_unless_busy(args: list[str], timeout: float) -> colab_run.CliResult:
        """Time out a prepare cell while the switch is on; run every other cell."""
        if busy[0] and _cell_kind(Path(args[3]).read_text(encoding="utf-8")) == "prepare":
            return colab_run.CliResult(-9, "", "", timed_out=True)
        return run_cell(args, timeout)

    monkeypatch.setattr(harness.fake, "_cmd_exec", run_unless_busy)  # type: ignore[attr-defined]
    return busy


def fail_local_file(monkeypatch: object, prefix: str) -> None:
    """Make preparing any local CLI file whose name starts with ``prefix`` fail as a full disk does."""
    cli_file = colab_remote._cli_file

    def fail_matching(root: Path, name: str) -> contextlib.AbstractContextManager:
        """Refuse a matching file; prepare every other one."""
        if name.startswith(prefix):
            raise OSError(28, "No space left on device")
        return cli_file(root, name)

    monkeypatch.setattr(colab_remote, "_cli_file", fail_matching)  # type: ignore[attr-defined]


def break_fetch_cell(
    harness: Harness, monkeypatch: object, *, times: int = 10**6, hang: bool = False, takes: float = 0
) -> None:
    """Let the cell that copies files on the runtime fail after ``takes`` seconds, or never end, ``times`` times."""
    real, left = harness.fake._cmd_exec, [times]

    def execute(args: list[str], timeout: float) -> colab_run.CliResult:
        """Break a fetch cell while any break is left; run every other cell."""
        if not left[0] or _cell_kind(Path(args[3]).read_text(encoding="utf-8")) != "fetch":
            return real(args, timeout)
        left[0] -= 1
        harness.clock.now += timeout if hang else takes
        if hang:
            return colab_run.CliResult(-9, "", "", timed_out=True)
        return colab_run.CliResult(1, "", "Traceback (most recent call last):\nRuntimeError: kernel died\n")

    monkeypatch.setattr(harness.fake, "_cmd_exec", execute)  # type: ignore[attr-defined]


def rewrite_notebooks(harness: Harness, monkeypatch: object) -> None:
    """Let the CLI write every notebook it downloads in other bytes, as the pinned client does."""
    real = harness.fake._cmd_download

    def download(args: list[str], timeout: float) -> colab_run.CliResult:
        """Download, then add a line break to a notebook."""
        result = real(args, timeout)
        if result.code == 0 and args[2].endswith(".ipynb"):
            Path(args[3]).write_bytes(Path(args[3]).read_bytes() + b"\n")
        return result

    monkeypatch.setattr(harness.fake, "_cmd_download", download)  # type: ignore[attr-defined]


#: A signal handler as ``signal.signal`` takes and returns it.
SignalHandler = Callable[[int, object], None] | int


def record_handlers(monkeypatch: object, *, deliver_on_install: bool = False) -> dict[int, SignalHandler]:
    """Record the signal handlers the helper installs instead of installing them, so a test delivers signals itself.

    With ``deliver_on_install`` a SIGTERM arrives the moment its Python handler is installed, before the work starts.
    """
    handlers: dict[int, SignalHandler] = {}

    def install(signum: int, handler: SignalHandler) -> SignalHandler:
        """Save the handler without sending an OS signal to the test process."""
        previous = handlers.get(signum, signal.SIG_DFL)
        handlers[signum] = handler
        if deliver_on_install and signum == signal.SIGTERM and callable(handler):
            handler(signum, None)
        return previous

    monkeypatch.setattr(signal, "signal", install)  # type: ignore[attr-defined]
    return handlers


def deliver(handlers: dict[int, SignalHandler]) -> None:
    """Deliver SIGTERM to the handler the helper installed."""
    handler = handlers[signal.SIGTERM]
    assert callable(handler)
    handler(signal.SIGTERM, None)


@contextlib.contextmanager
def other_live_call(harness: Harness, command: str) -> Iterator[None]:
    """Hold the demo run's lock in this process, as another live helper call running ``command`` holds it."""
    run_dir = harness.repo / ".temp" / "colab" / "demo"
    with colab_run._run_lock(run_dir, command, colab_run.UsageError):
        yield


def second_checkout(harness: Harness, root: Path) -> Harness:
    """Return another checkout on the same machine: its own repository, state file and transcript, the same Colab.

    The CLI keeps one name store per machine, so both checkouts reach the same server assignments and names.
    """
    other = make_harness(root)
    other.clock, other.fake = harness.clock, harness.fake
    return other


#: Commands the default request approves.
METRIC_CMD = "python train.py"
GUARD_CMD = "python -c 'print(1)'"
SETUP_CMD = "pip install -e ."
PROFILE_CMD = "python -m cProfile train.py"
DEFAULT_COMMANDS = (
    "--metric-cmd",
    METRIC_CMD,
    "--guard-cmd",
    GUARD_CMD,
    "--profile-cmd",
    PROFILE_CMD,
)


def make_harness(root: Path, **changes: object) -> Harness:
    """Create a checkout, a signed-in home and a fake Colab for one test."""
    clock = FakeClock()
    environ = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "COLAB_", "CODEX_"))}
    environ.pop("CSID", None)
    (root / "tmp").mkdir()
    (root / "home" / ".config" / "colab-cli").mkdir(parents=True)
    environ.update(
        {
            "CLAUDE_CONFIG_DIR": str(root / "config"),
            "CLAUDE_CODE_SESSION_ID": "session-1",
            "TMPDIR": str(root / "tmp"),
        }
    )
    harness = Harness(root, make_repo(root), clock, FakeColab(clock), environ)
    for key, value in changes.items():
        setattr(harness, key, value)
    return harness
