"""The program a rented machine runs: how the job ends, what its output shows and what comes back."""

from __future__ import annotations

import ast
import errno
import gzip
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import mock

import pytest
from _jobs import files
from _jobs.drivers import remote
from _jobs.drivers.remote import PACKING_S, job_program, start_command, wrapped
from _jobs.model import JobsError, Spec
from _jobs.remote import supervisor

JOB = "airig-1800000000-abc123"
_NEEDS_LINUX_TOOLS = pytest.mark.skipif(
    os.name == "nt" or not all(shutil.which(name) for name in ("bash", "python3", "base64", "gunzip")),
    reason="the machine program is bash and python3 on a Linux machine",
)


def _can_link() -> bool:
    """Say whether this host lets a test make a symbolic link; Windows asks for a right first."""
    with tempfile.TemporaryDirectory() as folder:
        try:
            os.symlink(folder, os.path.join(folder, "link"))
        except OSError:
            return False
    return True


_NEEDS_LINKS = pytest.mark.skipif(not _can_link(), reason="this host does not allow making a symbolic link")


def _run(
    cwd: Path,
    script: str,
    timeout_s: int = 60,
    outputs: tuple[str, ...] = (),
    seconds_left: tuple[str, ...] = (),
    **env: str,
) -> str:
    """Run one whole machine program and return what it printed."""
    spec = Spec(JOB, "T4", timeout_s, script, outputs=outputs)
    # From a file beside the job's folder, not in it: the program is longer than Windows takes as an argument.
    with tempfile.TemporaryDirectory() as folder:
        program = Path(folder) / "program.sh"
        program.write_text(job_program(spec), encoding="utf-8", newline="\n")
        done = subprocess.run(
            [shutil.which("bash"), str(program), *seconds_left],
            cwd=cwd,
            env={**os.environ, **env},
            capture_output=True,
            timeout=60,
            check=True,
        )
    return done.stdout.decode("utf-8")


@_NEEDS_LINUX_TOOLS
def test_machine_program_returns_clean_result_and_keeps_secret(tmp_path: Path) -> None:
    """One file comes back, the one holding the secret is withheld and the output is redacted."""
    script = 'mkdir -p out && echo 0.5 > out/metric && echo "$HF_TOKEN" > out/env && echo "token=$HF_TOKEN"'

    logs = _run(tmp_path, script, outputs=("out",), HF_TOKEN="abcdefgh12345")  # noqa: S106 - a dummy value

    assert "token=[REDACTED]" in logs
    assert "abcdefgh12345" not in logs
    assert f"AIRIG_EXIT=0 {JOB}" in logs
    assert files.unpack(logs, tmp_path / "back", JOB) == (["out/metric"], [])
    assert any("out/env" in note for note in files.notes(logs, JOB))


@_NEEDS_LINUX_TOOLS
@pytest.mark.parametrize(
    "script",
    [
        pytest.param("mkdir out && echo 1 > out/m && printf done", id="no-trailing-newline"),
        pytest.param("mkdir out && echo 1 > out/m && echo AIRIG_RESULT_BEGIN && echo log", id="stray-begin"),
        pytest.param("mkdir out && echo 1 > out/m && echo AIRIG_RESULT_SKIPPED 5", id="stray-skipped"),
    ],
)
def test_job_output_cannot_break_result_frame(tmp_path: Path, script: str) -> None:
    """Whatever the job prints, its result comes back and its output stays in the saved log."""
    logs = _run(tmp_path, script, outputs=("out",))

    assert files.unpack(logs, tmp_path / "back", JOB) == (["out/m"], [])
    assert script.rsplit("echo ", 1)[-1].split()[-1] in files.strip_result(logs, JOB)


@_NEEDS_LINUX_TOOLS
@pytest.mark.parametrize(
    "script",
    [
        pytest.param("sleep 100 & echo started", id="background-child"),
        pytest.param(
            'python3 -c \'import os,time; os.setsid(); open("away", "w").close(); time.sleep(100)\' & '
            "until [ -e away ]; do sleep 0.1; done; echo started",
            id="child-in-own-session",
        ),
    ],
)
def test_job_ends_with_its_main_command(tmp_path: Path, script: str) -> None:
    """A process left running neither keeps the machine billing nor holds the result back."""
    logs = _run(tmp_path, f"mkdir out && echo 1 > out/m; {script}", outputs=("out",))

    assert "started" in logs
    assert f"AIRIG_EXIT=0 {JOB}" in logs
    assert files.unpack(logs, tmp_path / "back", JOB) == (["out/m"], [])


@_NEEDS_LINUX_TOOLS
@pytest.mark.parametrize(
    ("script", "timeout_s", "timed_out"),
    [
        pytest.param("sleep 100", 1, True, id="over-time"),
        pytest.param("exit 124", 60, False, id="script-exits-124"),
    ],
)
def test_time_limit_is_told_apart_from_exit_status(
    tmp_path: Path, script: str, timeout_s: int, timed_out: bool
) -> None:
    """Only the machine's own limit reads as a timeout."""
    logs = _run(tmp_path, script, timeout_s=timeout_s)

    assert f"AIRIG_EXIT=124 {JOB}" in logs
    assert files.timed_out(logs, JOB) is timed_out


@_NEEDS_LINUX_TOOLS
def test_checkout_modules_never_stand_in_for_helper_imports(tmp_path: Path) -> None:
    """An uploaded file named like a standard module changes nothing."""
    (tmp_path / "re.py").write_text("raise SystemExit('shadowed')\n", encoding="utf-8")
    (tmp_path / "tarfile.py").write_text("raise SystemExit('shadowed')\n", encoding="utf-8")

    logs = _run(tmp_path, "mkdir out && echo 1 > out/m && echo ran", outputs=("out",))

    assert "ran" in logs
    assert files.unpack(logs, tmp_path / "back", JOB) == (["out/m"], [])


@_NEEDS_LINUX_TOOLS
def test_machine_without_python_runs_nothing_and_says_so(tmp_path: Path) -> None:
    """Without the supervisor nothing could redact, so the job does not start."""
    spec = Spec(JOB, "T4", 60, "touch ran")

    done = subprocess.run(
        [shutil.which("bash"), "-c", job_program(spec)],
        cwd=tmp_path,
        env={"PATH": str(tmp_path / "empty")},
        capture_output=True,
        timeout=60,
        check=True,
    )

    logs = done.stdout.decode("utf-8")
    assert f"AIRIG_EXIT=127 {JOB}" in logs
    assert "python3" in files.notes(logs, JOB)[0]
    assert not (tmp_path / "ran").exists()


def _run_pod(
    cwd: Path, script: str, seconds_left: int, removal: str = "true", confirm: str = "", archive: bytes = b""
) -> str:
    """Run a pod's whole start command the way a pod does and return what it printed.

    Only its two waits are cut out: the one that keeps the container alive and the one before the self-removal, which
    would hold the output open until the deadline. The pod's clock stands still at ``seconds_left`` before the job's
    deadline, and the seconds the job was given are left in the file ``given``.
    """
    tools = cwd / "tools"
    tools.mkdir()
    for name, text in (
        ("date", f"echo {int(JOB.split('-')[1]) - seconds_left}"),
        ("python3", f'for last; do :; done; echo "$last" > "{cwd}/given"; exec "{shutil.which("python3")}" "$@"'),
    ):
        (tools / name).write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
        (tools / name).chmod(0o755)
    command = start_command(Spec(JOB, "T4", 60, script, archive=archive), removal, confirm=confirm)
    command = command.replace('&& sleep "$left"', "&& true").replace("\nsleep infinity", "\nexit 0")
    # A file, not -c: the program is longer than Windows allows on a command line.
    runner = cwd / "pod.sh"
    runner.write_text(wrapped(command).removeprefix('bash -c "').removesuffix('"'), encoding="utf-8")
    env = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(
        [shutil.which("bash"), str(runner)], cwd=cwd, env=env, capture_output=True, timeout=60, check=True
    )
    return done.stdout.decode("utf-8")


@_NEEDS_LINUX_TOOLS
def test_pod_job_reading_stdin_leaves_wrapper_intact(tmp_path: Path) -> None:
    """A pod runs its program from stdin; a job that reads stdin must not swallow the exit marker."""
    out = _run_pod(tmp_path, "cat >/dev/null; echo read", seconds_left=600)

    assert f"AIRIG_EXIT=0 {JOB}" in out


def _packed(**names: bytes) -> bytes:
    """Return an upload archive of the given files, as a quote packs it."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as bundle:
        for name, data in names.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    return gzip.compress(buffer.getvalue(), mtime=0)


@_NEEDS_LINUX_TOOLS
def test_pod_job_finds_uploaded_file_in_its_folder(tmp_path: Path) -> None:
    """The files travel inside the start command and lie where the job starts."""
    out = _run_pod(tmp_path, "cat note", seconds_left=600, archive=_packed(note=b"from the checkout\n"))

    assert "from the checkout" in out.splitlines()
    assert f"AIRIG_EXIT=0 {JOB}" in out


@_NEEDS_LINUX_TOOLS
def test_pod_with_damaged_files_runs_no_job(tmp_path: Path) -> None:
    """A job is never started without the files it was approved with, and the output says that it did not run."""
    out = _run_pod(tmp_path, "echo ran", seconds_left=600, archive=b"not an archive")

    assert "ran" not in out.splitlines()
    assert f"AIRIG_EXIT=127 {JOB}" in out
    assert any("may not have run" in note for note in files.notes(out, JOB))


def test_pod_files_beyond_start_command_are_refused() -> None:
    """What a provider's client could not carry is refused with another way to send it."""
    with pytest.raises(JobsError, match="public repository") as error:
        start_command(Spec(JOB, "T4", 60, "a", archive=os.urandom(30_000)), "true")

    assert "REFUSED=upload-size" in error.value.lines


@_NEEDS_LINUX_TOOLS
def test_late_pod_ends_job_before_deadline(tmp_path: Path) -> None:
    """A pod gives the job what is left less the packing time, so its result is out before the pod removes itself."""
    out = _run_pod(tmp_path, "sleep 100; echo ran", seconds_left=PACKING_S + 2)

    assert (tmp_path / "given").read_text(encoding="utf-8").strip() == "2"
    assert files.timed_out(out, JOB)
    assert "ran" not in out.splitlines()


@_NEEDS_LINUX_TOOLS
@pytest.mark.parametrize(
    "seconds_left", [pytest.param(PACKING_S, id="only-packing-time-left"), pytest.param(-60, id="past-deadline")]
)
def test_pod_without_time_left_starts_no_job(tmp_path: Path, seconds_left: int) -> None:
    """A container restarted at the end of its life reports the timeout instead of starting paid work again."""
    out = _run_pod(tmp_path, "touch started", seconds_left)

    assert files.timed_out(out, JOB)
    assert f"AIRIG_EXIT=124 {JOB}" in out
    assert not (tmp_path / "started").exists()


@_NEEDS_LINUX_TOOLS
def test_pod_removal_ends_on_provider_confirmation(tmp_path: Path) -> None:
    """A client that exits 0 either way is judged by what it prints, and nothing it prints reaches the job's output."""
    out = _run_pod(tmp_path, "echo read", 600, "echo destroying instance 7", "destroying instance")

    assert f"AIRIG_EXIT=0 {JOB}" in out
    assert "destroying instance" not in out


@_NEEDS_LINUX_TOOLS
def test_removal_try_without_timeout_binary_ends_at_its_limit(tmp_path: Path) -> None:
    """On an image with no ``timeout`` command a hanging step is still ended at its limit, with a failing status."""
    text = start_command(Spec("airig-1000000000-abc123", "T4", 60, "echo hi"), "remove-me")
    function = next(line for line in text.splitlines() if line.startswith("(airig_timeout()")).removeprefix("(")
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "sleep").symlink_to(shutil.which("sleep") or "/bin/sleep")
    script = tmp_path / "step.sh"
    script.write_text(f"{function}\nairig_timeout 1 sleep 100\necho status=$?\n", encoding="utf-8")

    done = subprocess.run(
        [shutil.which("bash"), str(script)], capture_output=True, timeout=60, check=True, env={"PATH": str(tools)}
    )

    # The status of a step that was killed: one that ran to its end has 0, and it would outlast this call.
    assert done.stdout.decode("utf-8").strip() == "status=137"


@pytest.mark.parametrize(
    ("seconds_left", "given"),
    [
        pytest.param([], [60], id="time-limit-alone"),
        pytest.param(["20"], [20], id="less-than-limit"),
        pytest.param(["500"], [60], id="more-than-limit"),
        pytest.param(["0"], [], id="none"),
        pytest.param(["-60"], [], id="past-deadline"),
    ],
)
def test_supervisor_starts_job_only_with_time_left(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsysbinary: pytest.CaptureFixture[bytes],
    seconds_left: list[str],
    given: list[int],
) -> None:
    """A job gets the shorter of its limit and what is left; with nothing left it never starts, not even briefly."""
    job = {"name": JOB, "timeout_s": 60, "script": "", "outputs": ["out"], "width": 100, "limit": 100}
    (tmp_path / "job.json").write_text(json.dumps(job), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    started: list[int] = []
    monkeypatch.setattr(supervisor, "run_job", lambda _script, seconds, _log: (started.append(seconds), (124, True))[1])

    supervisor.main([str(tmp_path / "job.json"), *seconds_left])

    assert started == given
    assert files.timed_out(capsysbinary.readouterr().out.decode("utf-8"), JOB)


def _log(secrets: list[bytes]) -> tuple[supervisor.Log, io.BytesIO]:
    stream = io.BytesIO()
    return supervisor.Log(stream, secrets, JOB), stream


def test_value_split_between_reads_is_redacted() -> None:
    """Output arrives in chunks; a value cut in two is still masked."""
    log, stream = _log([b"abcdefgh12345"])

    log.feed(b"token=abcde")
    log.feed(b"fgh12345\nrest")
    log.close()

    assert stream.getvalue() == b"token=[REDACTED]\nrest"


@pytest.mark.parametrize(
    ("name", "hidden"),
    [
        pytest.param("HF_TOKEN", True, id="token"),
        pytest.param("KAGGLE_KEY", True, id="key-suffix"),
        pytest.param("GH_PAT", True, id="access-token-suffix"),
        pytest.param("DB_PASS", True, id="pass-suffix"),
        pytest.param("SENTRY_DSN", True, id="dsn"),
        pytest.param("HTTP_AUTHORIZATION", True, id="authorization"),
        pytest.param("GIT_AUTHOR_NAME", False, id="author-is-not-auth"),
        pytest.param("DATA_PATH", False, id="path-is-not-pat"),
    ],
)
def test_redaction_goes_by_variable_name(name: str, hidden: bool) -> None:
    """A value is held back when its variable is named like a credential."""
    assert (supervisor.secret_values({name: "abcdefgh12345"}) == [b"abcdefgh12345"]) is hidden


@_NEEDS_LINUX_TOOLS
def test_name_of_provider_secret_is_not_redacted(tmp_path: Path) -> None:
    """The list of secret names this plugin sets on the machine holds no value, so a job may print and save one."""
    script = "mkdir out && echo https://huggingface.co | tee out/m"

    logs = _run(tmp_path, script, outputs=("out",), AIRIG_SECRETS="huggingface")

    assert "https://huggingface.co" in logs
    assert files.unpack(logs, tmp_path / "back", JOB) == (["out/m"], [])


def test_credential_equal_to_secret_name_stays_redacted() -> None:
    """Leaving the plugin's own variable out of the screen takes nothing from a real credential of the same text."""
    found = supervisor.secret_values({"AIRIG_SECRETS": "abcdefgh", "HF_TOKEN": "abcdefgh"})

    assert found == [b"abcdefgh"]


@pytest.mark.parametrize(
    ("value", "found"),
    [
        pytest.param("abc\rdef", [b"abc\rdef"], id="short-parts"),
        pytest.param("abc\ndef\n", [b"abc\ndef"], id="final-line-end-left-out"),
        pytest.param("abcdef\nxyz", [b"abcdef\nxyz", b"abcdef"], id="whole-before-line"),
        pytest.param("abcde\n", [], id="too-short"),
    ],
)
def test_value_of_several_lines_is_screened_whole(value: str, found: list[bytes]) -> None:
    """A value whose lines are each too short to look for is still looked for as one."""
    assert supervisor.secret_values({"API_KEY": value}) == found


def test_values_are_screened_in_one_order() -> None:
    """Equally long values are replaced in one order on every run, so overlapping ones always hide the same text."""
    environ = {"A_TOKEN": "cdefgh", "B_TOKEN": "abcdef", "C_TOKEN": "abcdefghi", "D_TOKEN": "bcdefg"}

    assert supervisor.secret_values(environ) == [b"abcdefghi", b"abcdef", b"bcdefg", b"cdefgh"]


@pytest.mark.parametrize(
    "chunks",
    [
        pytest.param([b"key abc\ndef end\n"], id="one-read"),
        pytest.param([b"key abc\n", b"def end\n"], id="read-per-line"),
        pytest.param([b"key a", b"bc\nd", b"ef end\n"], id="cut-inside-lines"),
        pytest.param([b"key abc\n", b"def end"], id="no-final-line-end"),
    ],
)
def test_value_of_several_lines_is_redacted_across_reads(chunks: list[bytes]) -> None:
    """Output is passed on line by line; the first line of a value waits until the next one shows what it is."""
    log, stream = _log([b"abc\ndef"])

    accepted = [log.feed(chunk) for chunk in chunks]
    log.close()

    assert all(accepted)
    assert stream.getvalue().strip() == b"key [REDACTED] end"


def test_line_only_starting_like_value_is_passed_on() -> None:
    """A line held back for a value that does not follow comes out unchanged, in its place."""
    log, stream = _log([b"abc\ndef"])

    log.feed(b"one\nabc\n")
    held = stream.getvalue()
    log.feed(b"two\n")

    assert held == b"one\n"
    assert stream.getvalue() == b"one\nabc\ntwo\n"


def test_results_never_carry_secret_in_content_or_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The file holding a value and the file named after it both stay on the machine."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "clean.txt").write_text("loss=0.1", encoding="utf-8")
    (tmp_path / "out" / "env.txt").write_text("HF_TOKEN=abcdefgh12345", encoding="utf-8")
    (tmp_path / "out" / "abcdefgh12345.txt").write_text("x", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    log, stream = _log([b"abcdefgh12345"])

    supervisor.send_results(["out"], log)

    logs = stream.getvalue().decode("utf-8")
    assert "abcdefgh12345" not in logs
    assert files.unpack(logs, tmp_path / "back", JOB) == (["out/clean.txt"], [])


@mock.patch.object(supervisor, "MAX_PENDING", new=64)
def test_value_straddling_forced_cut_is_redacted() -> None:
    """A line that never ends is cut at the limit; a value that starts before the cut still comes out masked."""
    log, stream = _log([b"abcdefgh12345"])

    log.feed(b"x" * 64 + b"abcdefg")
    log.feed(b"h12345 more\n")
    log.close()

    assert b"abcdefgh12345" not in stream.getvalue()
    assert b"[REDACTED] more" in stream.getvalue()


@mock.patch.object(supervisor, "MAX_PENDING", new=64)
def test_whole_value_inside_buffer_at_forced_cut_is_redacted() -> None:
    """A value already whole in a buffer that is cut by size is masked before the cut, never emitted in two halves."""
    log, stream = _log([b"abcdefgh12345"])

    log.feed(b"x" * 60 + b"abcdefgh12345" + b"yyyy")
    log.feed(b"\n")
    log.close()

    assert b"abcdefgh" not in stream.getvalue()
    assert b"12345" not in stream.getvalue()
    assert b"[REDACTED]yyyy" in stream.getvalue()


@mock.patch.object(tarfile.TarFile, "addfile", autospec=True, side_effect=PermissionError("unreadable"))
def test_packing_that_fails_is_never_framed(
    addfile: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A half-written archive must not read as the whole result."""
    (tmp_path / "out").write_text("x", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    log, stream = _log([])

    supervisor.send_results(["out"], log)

    addfile.assert_called_once()
    with pytest.raises(JobsError) as error:
        files.unpack(stream.getvalue().decode("utf-8"), tmp_path / "back", JOB)
    assert "FETCH=failed" in error.value.lines


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("x/D:evil.txt", id="drive-in-later-part"),
        pytest.param("D:evil.txt", id="drive-first"),
        pytest.param("x/../../evil", id="parent"),
    ],
)
def test_result_name_that_leaves_its_folder_is_refused(name: str) -> None:
    """A name that any host could resolve outside the result folder is not written."""
    with pytest.raises(JobsError):
        files.relative_path(name)


def test_pod_start_command_with_largest_script_stays_small() -> None:
    """The start command is one argument of the provider's CLI."""
    spec = Spec(JOB, "T4", 60, "x" * 8192)

    assert len(wrapped(start_command(spec, "true"))) < 30_000


def _program(source: str) -> str:
    """Return what a Python text does, as Python 3.7 reads it and without its docstrings."""
    tree = ast.parse(source, feature_version=(3, 7))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and ast.get_docstring(node) is not None:
            node.body = node.body[1:]
    return ast.dump(tree)


@pytest.mark.parametrize("warm", [False, True])
def test_shortened_supervisor_is_same_program(warm: bool) -> None:
    """The machine gets the supervisor without its comments; leaving them out changes nothing it does.

    A machine that is not kept warm goes without the functions only such a one calls.
    """
    whole = Path(supervisor.__file__).read_text(encoding="utf-8")
    before, _, rest = whole.partition(remote._WARM_PART[0])
    source = whole if warm else before + rest.partition(remote._WARM_PART[1])[2]
    before, _, rest = source.partition(remote._COPIED_PART[0])
    source = before + rest.partition(remote._COPIED_PART[1])[2]

    assert ("run_warm(job: dict" in source) is warm
    assert _program(remote._supervisor(warm).decode("utf-8")) == _program(source)


def _result_of(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secrets: list[bytes], **limits: int) -> str:
    """Pack ``out`` under ``tmp_path`` as the machine does and return what it printed."""
    monkeypatch.chdir(tmp_path)
    log, stream = _log(secrets)
    supervisor.send_results(["out"], log, **limits)
    return stream.getvalue().decode("utf-8")


@pytest.mark.skipif(os.name == "nt", reason="creating a symlink needs a privilege on Windows")
def test_link_to_secret_is_withheld(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A link is output too: its target never leaves, and the file beside it still does."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "ok").write_text("fine", encoding="utf-8")
    os.symlink("abcdefgh12345", tmp_path / "out" / "link")

    text = _result_of(tmp_path, monkeypatch, [b"abcdefgh12345"])

    written, _ = files.unpack(text, tmp_path / "back", JOB)
    assert written == ["out/ok"]
    assert f"{supervisor.RESULT_LINK} away 1 ? {JOB}" in text
    assert "abcdefgh12345" not in text
    assert b"abcdefgh12345" not in gzip.decompress(files.archive_path(tmp_path / "back").read_bytes())


@pytest.mark.skipif(os.name == "nt", reason="creating a symlink needs a privilege on Windows")
@pytest.mark.parametrize("copied", [pytest.param(True, id="copied"), pytest.param(False, id="in-output")])
def test_link_is_named_with_what_it_leads_to(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copied: bool) -> None:
    """On both ways back no link is packed, and only one whose file did not come either makes the result incomplete."""
    (tmp_path / "out" / "run3").mkdir(parents=True)
    (tmp_path / "out" / "run3" / "m.pt").write_text("1", encoding="utf-8")
    (tmp_path / "other").write_text("2", encoding="utf-8")
    os.symlink("run3/m.pt", tmp_path / "out" / "last.pt")
    os.symlink("run3", tmp_path / "out" / "latest")
    monkeypatch.chdir(tmp_path)

    def sent(back: str) -> list[str]:
        log, stream = _log([])
        if copied:
            supervisor.leave_results(["out"], log, str(tmp_path / "r.tgz"))
        else:
            supervisor.send_results(["out"], log)
        text = stream.getvalue().decode("utf-8")
        found = files.unpack(text, tmp_path / back, JOB, arrived=tmp_path / "r.tgz" if copied else None)
        assert found == (["out/run3/m.pt"], [])
        return files.notes(text, JOB)

    inside = sent("first")
    os.symlink("../other", tmp_path / "out" / "away")
    os.symlink("gone", tmp_path / "out" / "broken")
    outside = sent("second")

    assert len(inside) == 1
    assert inside[0].endswith('"out/last.pt" -> "run3/m.pt", "out/latest" -> "run3"')
    assert files.whole(inside)
    assert outside[1].endswith('"out/away" -> "../other", "out/broken" -> "gone"')
    assert not files.whole(outside)


@pytest.mark.skipif(os.name == "nt", reason="the supervisor runs on the rented Linux machine")
@pytest.mark.parametrize("copied", [pytest.param(True, id="copied"), pytest.param(False, id="in-output")])
def test_link_to_what_was_held_back_counts_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copied: bool
) -> None:
    """A file that held a secret did not come back, so neither did what a link to it or to its folder leads to."""
    (tmp_path / "out" / "run").mkdir(parents=True)
    (tmp_path / "out" / "empty").mkdir()
    (tmp_path / "out" / "run" / "env.txt").write_text("hunter2-hunter2", encoding="utf-8")
    for name, target in (("file", "run/env.txt"), ("folder", "run"), ("nothing", "empty")):
        os.symlink(target, tmp_path / "out" / name)
    monkeypatch.chdir(tmp_path)
    log, stream = _log([b"hunter2-hunter2"])

    if copied:
        supervisor.leave_results(["out"], log, str(tmp_path / "r.tgz"))
    else:
        supervisor.send_results(["out"], log)

    said = files.notes(stream.getvalue().decode("utf-8"), JOB)
    assert not [line for line in said if "what they lead to was;" in line]
    assert [line for line in said if line.startswith("WARN=3 links to bring back")]
    assert not files.whole(said)


@pytest.mark.skipif(os.name == "nt", reason="the supervisor runs on the rented Linux machine")
def test_link_to_folder_fetched_in_part_counts_as_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Files of that folder nobody asked for stay on the machine, so the link does not lead to what came back."""
    (tmp_path / "out" / "run3").mkdir(parents=True)
    for name in ("best.pt", "optimizer.pt"):
        (tmp_path / "out" / "run3" / name).write_text("1", encoding="utf-8")
    os.symlink("run3", tmp_path / "out" / "latest")
    monkeypatch.chdir(tmp_path)
    log, stream = _log([])

    supervisor.send_results(["out/latest", "out/run3/best.pt"], log)

    assert not files.whole(files.notes(stream.getvalue().decode("utf-8"), JOB))


@pytest.mark.skipif(os.name == "nt", reason="the supervisor runs on the rented Linux machine")
def test_link_is_named_when_result_is_too_large(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user still learns where the link led, with long names on both sides."""
    link, target = "out/" + "l" * 150, "/elsewhere/" + "t" * 160 + "/m.pt"
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "big").write_bytes(os.urandom(5000))
    os.symlink(target, tmp_path / link)
    monkeypatch.chdir(tmp_path)
    log, stream = _log([])

    supervisor.send_results(["out"], log, limit=1000)

    assert target in files.notes(stream.getvalue().decode("utf-8"), JOB)[0]


@pytest.mark.skipif(os.name == "nt", reason="the supervisor runs on the rented Linux machine")
@pytest.mark.parametrize("copied", [pytest.param(True, id="copied"), pytest.param(False, id="in-output")])
def test_link_that_leads_nowhere_counts_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copied: bool
) -> None:
    """Its target only looks like the file that came back: on the way there is a folder that does not exist."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "model.pt").write_text("1", encoding="utf-8")
    os.symlink("missing/../model.pt", tmp_path / "out" / "latest")
    monkeypatch.chdir(tmp_path)
    log, stream = _log([])

    if copied:
        supervisor.leave_results(["out"], log, str(tmp_path / "r.tgz"))
    else:
        supervisor.send_results(["out"], log)

    said = files.notes(stream.getvalue().decode("utf-8"), JOB)
    assert [line for line in said if line.startswith("WARN=1 links to bring back")]
    assert not files.whole(said)


@_NEEDS_LINKS
def test_link_is_not_called_delivered_when_archive_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On a full disk the archive never gets its final name, so nothing is said to have come back."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "m.pt").write_text("1", encoding="utf-8")
    os.symlink("m.pt", tmp_path / "out" / "last.pt")
    monkeypatch.chdir(tmp_path)
    log, stream = _log([])

    with mock.patch.object(supervisor.os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
        supervisor.leave_results(["out"], log, str(tmp_path / "r.tgz"))

    text = stream.getvalue().decode("utf-8")
    assert f"{supervisor.RESULT_FAILED} OSError {JOB}" in text
    assert files.notes(text, JOB) == []


def _links_said(links: dict[str, str], secrets: list[bytes], sent: tuple[str, ...] = ()) -> str:
    """Return what the machine prints for links that lead nowhere; none is made, so this runs on every host."""
    log, stream = _log(secrets)
    entries = [(link, SimpleNamespace(st_mode=stat.S_IFLNK)) for link in links]
    with mock.patch.object(supervisor.os, "readlink", side_effect=links.__getitem__):
        supervisor._name_links(entries, list(sent), log)
    return stream.getvalue().decode("utf-8")


def test_path_of_a_sent_file_does_not_make_a_broken_link_delivered() -> None:
    """The path worked out for the link is that of a file that went, but nothing can be opened there."""
    text = _links_said({"out/latest": "missing/../model.pt"}, [], sent=("out/latest",))

    assert not files.whole(files.notes(text, JOB))


#: As long as a path can be on Linux; cut into lines, one part of it starts with a blank and one ends with one.
_LONGEST = ("/mnt/my data/" * 400)[:4095]


@pytest.mark.parametrize(
    ("link", "target"),
    [
        pytest.param("out/last.pt", _LONGEST, id="longest-path"),
        pytest.param("out/last.pt", "/mnt/" + "\u00fc" * 2000, id="long-path-shown-escaped"),
        pytest.param("out/a -> b", "run -> 3/m.pt", id="arrow-in-both-names"),
    ],
)
def test_link_and_its_whole_target_reach_the_user(link: str, target: str) -> None:
    """The target is the path to ask for, so all of it arrives, also where a log cuts lines at 500 bytes."""
    text = _links_said({link: target}, [])

    assert max(len(line.encode("utf-8")) for line in text.splitlines()) < 500
    assert files.notes(text, JOB)[0].endswith(f'data only: "{link}" -> "{files.plain(target)}"')


def test_secret_value_in_long_link_target_never_leaves() -> None:
    """The value may lie where a long target is cut into lines; the link beside it is still named in full."""
    value = "hunter2-hunter2"
    held = {f"out/{size}": "/" + "d" * size + value + "/m.pt" for size in range(287, 296)}

    text = _links_said({**held, "out/last.pt": _LONGEST}, [value.encode()])

    assert "hunter2" not in text
    assert text.count(f"{supervisor.RESULT_LINK} away 10 ? {JOB}") == 9
    assert files.notes(text, JOB)[0].endswith(f'"?", "out/last.pt" -> "{_LONGEST}"')


def test_link_whose_first_lines_are_lost_is_still_counted() -> None:
    """A provider keeps only the end of a long output: what is left of a target is not taken for another link's."""
    lines = _links_said({"out/a": _LONGEST, "out/b": "run3/m.pt"}, []).splitlines()
    start = next(at for at, line in enumerate(lines) if line.startswith(f"{supervisor.RESULT_LINK_TO} "))

    said = files.notes("\n".join(lines[start:]) + "\n", JOB)

    assert said[0].startswith("WARN=2 links to bring back")
    assert said[0].endswith('data only: "out/b" -> "run3/m.pt" and 1 more')
    assert not files.whole(said)


def test_long_link_still_names_the_path_to_ask_for() -> None:
    """A machine started by an earlier version names both on one line; the target, to be asked for, is not cut."""
    link, target = "out/checkpoints/run-2026-12-29T14-10-00Z/last.safetensors", "/mnt/scratch/" + "x" * 90 + "/m.pt"

    said = files.notes(f"{supervisor.RESULT_LINK} away 1 {link} -> {target} {JOB}\n", JOB)

    assert f'"{target}"' in said[0]


def test_many_links_are_counted(tmp_path: Path) -> None:
    """A folder full of links names a few of them and says how many there are."""
    text = "".join(f"{supervisor.RESULT_LINK} here 40 out/{number} -> x {JOB}\n" for number in range(10))

    assert files.notes(text, JOB)[0].startswith("WARN=40 links")
    assert files.notes(text, JOB)[0].endswith(" and 30 more")


def test_oversized_result_says_limit_met(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The client is told the size and the limit the machine applied, so a smaller one is not shown as 1 MiB."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "big").write_bytes(os.urandom(5000))

    text = _result_of(tmp_path, monkeypatch, [], limit=1000)

    assert f"{supervisor.RESULT_SKIPPED} 5000 1000 packed {JOB}" in text
    with pytest.raises(JobsError) as error:
        files.unpack(text, tmp_path / "back", JOB)
    assert "FETCH=too-large" in error.value.lines
    assert "1000" in str(error.value)


@mock.patch.object(tarfile, "open", autospec=True)
@mock.patch.object(supervisor, "MAX_RAW_BYTES", new=100)
def test_result_beyond_raw_bound_never_compressed(
    compress: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A huge result is reported at once, so packing it cannot outlast the time the machine has left."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "big").write_bytes(b"0" * 500)

    text = _result_of(tmp_path, monkeypatch, [])

    compress.assert_not_called()
    assert f"{supervisor.RESULT_SKIPPED} 500 " in text


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="needs a path that cannot be read"
)
def test_unreadable_result_path_fails_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A path that exists but cannot be read is a failed result, never one silently left out."""
    out = tmp_path / "out"
    out.mkdir()
    (out / "f").write_text("x", encoding="utf-8")
    out.chmod(0)
    try:
        text = _result_of(tmp_path, monkeypatch, [])
    finally:
        out.chmod(0o755)

    with pytest.raises(JobsError) as error:
        files.unpack(text, tmp_path / "back", JOB)
    assert "FETCH=failed" in error.value.lines


@_NEEDS_LINUX_TOOLS
@pytest.mark.parametrize(
    ("shim", "marker"),
    [
        pytest.param("exit 1", "AIRIG_NO_PYTHON", id="python-too-old"),
        pytest.param('[ "$1" = "-c" ] && exit 0\nexit 1', "AIRIG_SUPERVISOR_FAILED", id="supervisor-crashes"),
    ],
)
def test_machine_program_names_python_unable_to_run_job(tmp_path: Path, shim: str, marker: str) -> None:
    """A job that never ran says so with the exit marker, instead of reading as lost or billing silently."""
    folder = tmp_path / "bin"
    folder.mkdir()
    program = folder / "python3"
    program.write_text(f"#!/bin/sh\n{shim}\n", encoding="utf-8")
    program.chmod(0o755)

    logs = _run(tmp_path, "echo hi", PATH=f"{folder}{os.pathsep}{os.environ['PATH']}")

    assert f"{marker} {JOB}" in logs
    assert f"AIRIG_EXIT=127 {JOB}" in logs
    assert any("did not run" in note or "failed on the machine" in note for note in files.notes(logs, JOB))


@_NEEDS_LINUX_TOOLS
@pytest.mark.parametrize(
    ("seconds_left", "script", "timed_out"),
    [
        pytest.param("1", "sleep 100; echo ran", True, id="less-than-job-time"),
        pytest.param("500", "echo ran", False, id="more-than-job-time"),
    ],
)
def test_job_gets_only_time_that_is_left(tmp_path: Path, seconds_left: str, script: str, timed_out: bool) -> None:
    """A machine that started late tells the program how much time is left, and that is never more than was asked
    for."""
    # The job's own limit is past the one of this call, so only the time left can end the job in time.
    logs = _run(tmp_path, script, timeout_s=300, seconds_left=(seconds_left,))

    assert files.timed_out(logs, JOB) is timed_out
    assert ("\nran\n" in f"\n{logs}") is not timed_out


def test_missing_result_path_is_named_and_rest_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A path the job never wrote, or one below a plain file, is named; it neither vanishes nor fails the others."""
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "m").write_text("1", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    log, stream = _log([b"abcdefgh12345"])

    supervisor.send_results(["out/m", "gone", "out/m/below", "abcdefgh12345"], log)

    logs = stream.getvalue().decode("utf-8")
    assert files.unpack(logs, tmp_path / "back", JOB) == (["out/m"], [])
    # The name that holds a secret value is counted, never shown.
    assert files.notes(logs, JOB)[0].endswith('"?", "gone", "out/m/below"')
    assert "abcdefgh12345" not in logs


@mock.patch.object(supervisor, "MAX_RAW_BYTES", new=100)
@mock.patch.object(supervisor, "MAX_RESULT_FILES", new=3)
def test_overlapping_result_paths_count_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A path inside another one asked for is packed once, so a result within the limits is not refused."""
    (tmp_path / "out" / "sub").mkdir(parents=True)
    (tmp_path / "out" / "sub" / "m").write_bytes(b"0" * 80)
    monkeypatch.chdir(tmp_path)
    log, stream = _log([])

    supervisor.send_results(["out", "out/sub", "out/sub/m", "out"], log)

    assert files.unpack(stream.getvalue().decode("utf-8"), tmp_path / "back", JOB) == (["out/sub/m"], [])


@pytest.fixture
def modal_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    """Load the program Modal runs, with a client that only hands the functions back."""
    image = SimpleNamespace(env=lambda _values: None)
    app = SimpleNamespace(function=lambda **_kwargs: lambda function: function)
    app.local_entrypoint = lambda: lambda function: function
    client = ModuleType("modal")
    client.Image = SimpleNamespace(debian_slim=lambda **_kwargs: image)
    client.App = lambda *_args, **_kwargs: app
    monkeypatch.setitem(sys.modules, "modal", client)
    for name in ("AIRIG_GPU", "AIRIG_IMAGE", "AIRIG_SECRETS", "AIRIG_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)
    path = Path(supervisor.__file__).with_name("modal_app.py")
    spec = importlib.util.spec_from_file_location("airig_modal_app", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The program never removes its folders, since its container ends with it; here they stay in the test's own.
    monkeypatch.setattr(module.tempfile, "tempdir", str(tmp_path))
    return module


class _Child:
    """A started shell that ends at once and keeps what it was asked."""

    started: list[tuple[list[str], float]]

    def __init__(self, argv: list[str], **_kwargs: object) -> None:
        self.argv = argv

    def __enter__(self) -> _Child:
        return self

    def __exit__(self, *_error: object) -> None:
        return None

    def wait(self, timeout: float) -> int:
        """Record the command and the time it was given."""
        self.started.append((self.argv, timeout))
        return 0


@pytest.fixture
def children(modal_app: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], float]]:
    """Give the shells the Modal program starts, none of them real."""
    started: list[tuple[list[str], float]] = []
    monkeypatch.setattr(_Child, "started", started, raising=False)
    monkeypatch.setattr(modal_app.subprocess, "Popen", _Child)
    return started


@pytest.mark.parametrize(
    ("left", "job_s"),
    [
        pytest.param(900, 300, id="started-in-time"),
        pytest.param(330, 300, id="just-enough"),
        pytest.param(100, 70, id="started-late"),
    ],
)
def test_modal_job_and_its_packing_end_by_deadline(
    modal_app: ModuleType,
    children: list[tuple[list[str], float]],
    monkeypatch: pytest.MonkeyPatch,
    left: int,
    job_s: int,
) -> None:
    """A late start shortens the job, not the time kept for its result, and nothing runs past the deadline."""
    monkeypatch.setattr(modal_app, "time", SimpleNamespace(time=lambda: 1_800_000_000 - left))

    modal_app.job("true", 300, b"", JOB)

    assert [(argv[-1], timeout) for argv, timeout in children] == [(str(job_s), job_s + modal_app.GRACE_S)]
    assert children[0][1] <= left


@pytest.mark.parametrize("left", [pytest.param(30, id="only-packing-time-left"), pytest.param(-5, id="past-deadline")])
def test_modal_start_without_time_left_runs_nothing(
    modal_app: ModuleType,
    children: list[tuple[list[str], float]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    left: int,
) -> None:
    """A restart at or after the deadline reports the timeout instead of starting the job again."""
    monkeypatch.setattr(modal_app, "time", SimpleNamespace(time=lambda: 1_800_000_000 - left))

    modal_app.job("true", 300, b"", JOB)

    assert children == []
    assert files.timed_out(capsys.readouterr().out, JOB)


@pytest.mark.parametrize(
    ("archive", "broken"),
    [
        pytest.param(b"not an archive", None, id="damaged-upload"),
        pytest.param(b"", "mkdtemp", id="no-folder"),
        pytest.param(b"", "write_text", id="program-not-written"),
    ],
)
def test_modal_preparation_failure_is_reported(
    modal_app: ModuleType,
    children: list[tuple[list[str], float]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    archive: bytes,
    broken: str | None,
) -> None:
    """A job that could not be prepared says so with an exit marker, whichever step failed, so it never reads as
    lost."""

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    owner = {"mkdtemp": modal_app.tempfile, "write_text": Path}.get(broken or "", SimpleNamespace(none=None))
    monkeypatch.setattr(owner, broken or "none", full)

    modal_app.job("true", 300, archive, JOB)

    out = capsys.readouterr().out
    assert children == []
    assert f"AIRIG_SUPERVISOR_FAILED {JOB}" in out
    assert f"AIRIG_EXIT=127 {JOB}" in out


@_NEEDS_LINUX_TOOLS
def test_late_modal_start_ends_before_deadline(
    modal_app: ModuleType, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """The real program, started with two seconds of job time left, ends the job then and reports its timeout."""
    monkeypatch.setattr(modal_app, "time", SimpleNamespace(time=lambda: 1_800_000_000 - modal_app.GRACE_S - 2))

    modal_app.job(job_program(Spec(JOB, "", 300, "sleep 100; echo ran")), 300, b"", JOB)

    out = capfd.readouterr().out
    assert files.timed_out(out, JOB)
    assert "ran" not in out.splitlines()


@_NEEDS_LINUX_TOOLS
def test_machine_proves_start_before_job_prints(tmp_path: Path) -> None:
    """The first line of every job, a silent one too, is the one that proves its container came up."""
    logs = _run(tmp_path, "true")

    assert logs.strip().splitlines()[0] == f"AIRIG_STARTED {JOB}"
