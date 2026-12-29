"""What a rented machine runs: the job under a time limit, redacted output, result files, and an exit marker.

One program serves every provider. A pod provider also wraps it in a watchdog, because a rented machine bills until it
is removed, also after its command ends: the command removes it from inside at an absolute deadline. An absolute time
survives a container restart, which would reset a plain ``sleep``.
"""

from __future__ import annotations

import base64
import gzip
import json
import shlex
from pathlib import Path

from ..model import Refused, Spec, inbox_of, transfer_folder
from ..remote.receiver import RESULT
from ..remote.supervisor import MAX_RESULT_BYTES, NO_PYTHON, RESULT_LINE, SUPERVISOR_FAILED

#: Largest script that fits a start command on every pod provider.
MAX_SCRIPT_BYTES = 8 * 1024
#: Largest whole start command. An 8 KiB script made one of about this size before commands were compressed, so files
#: use room that was asked for already.
MAX_COMMAND_BYTES = 29 * 1024
#: Seconds before a pod's deadline at which its job is ended, kept for ending it and for packing and printing what it
#: made.
PACKING_S = 30
#: Marks around the parts of the supervisor that only a machine kept warm runs, and only one whose results are copied.
_WARM_PART = ("# begin: only for a machine kept warm\n", "# end: only for a machine kept warm\n")
_COPIED_PART = ("# begin: only for results copied over SSH\n", "# end: only for results copied over SSH\n")
_SUPERVISOR = Path(__file__).resolve().parents[1] / "remote" / "supervisor.py"
_RECEIVER = _SUPERVISOR.with_name("receiver.py")


def _encoded(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _packed(data: bytes) -> str:
    """Gzip and encode, with a fixed timestamp so the same input gives the same program."""
    return base64.b64encode(gzip.compress(data, mtime=0)).decode("ascii")


def _program(path: Path, *without: tuple[str, str]) -> bytes:
    """Return a program of the machine without its comments and blank lines, which only cost room in a start command.

    The parts between the marks in ``without`` are left out as well.

    Raises:
        Refused: It cannot be read here, so no provider was asked for anything yet.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise Refused(
            f"the machine's program cannot be read on this machine ({type(error).__name__}), nothing was launched"
        ) from error
    for begin, end in without:
        before, _, rest = text.partition(begin)
        text = before + rest.partition(end)[2]
    lines = text.splitlines()
    return "".join(f"{line}\n" for line in lines if line.strip() and not line.lstrip().startswith("#")).encode("utf-8")


def _supervisor(warm: bool, copied: bool = False) -> bytes:
    """Return the supervisor with only the parts this job runs: for a machine kept warm, for results copied over SSH."""
    return _program(_SUPERVISOR, *([] if warm else [_WARM_PART]), *([] if copied else [_COPIED_PART]))


def job_program(spec: Spec, width: int = RESULT_LINE, limit: int = MAX_RESULT_BYTES) -> str:
    """Build the bash program that hands the job to the supervisor.

    The supervisor needs ``python3`` 3.7 or newer; a machine without it runs nothing and says so, and a supervisor that
    fails says so too, so a job that never ran is not read as lost. ``width`` and ``limit`` fit the result archive to
    the provider's log: the longest line it keeps and the largest archive its tail still holds. The program takes one
    optional argument, the seconds left for the job when that can be less than its time limit; with none left the job
    does not start.

    Examples:
        >>> text = job_program(Spec("airig-1800000000-abc123", "T4", 60, "echo hi", outputs=("out",)))
        >>> "supervisor.py" in text, "AIRIG_NO_PYTHON airig-1800000000-abc123" in text
        (True, True)
    """
    job = {"name": spec.name, "timeout_s": spec.timeout_s, "script": _encoded(spec.script), "outputs": spec.outputs}
    job.update(width=width, limit=limit)
    if spec.transfer:
        job.update(result_file=f"{transfer_folder(spec.name)}/{RESULT}")
    if spec.keep_warm_s:
        job.update(warm_s=spec.keep_warm_s, inbox=inbox_of(spec.name))
    refused = f'printf "\\n%s\\n" "{NO_PYTHON} {spec.name}" "AIRIG_EXIT=127 {spec.name}"'
    failed = f'printf "\\n%s\\n" "{SUPERVISOR_FAILED} {spec.name}" "AIRIG_EXIT=127 {spec.name}"'
    return "\n".join(
        (
            "if command -v python3 >/dev/null && python3 -c 'import sys; sys.exit(sys.version_info < (3, 7))'; then",
            "airig_dir=$(mktemp -d)",
            f'echo {_packed(_supervisor(bool(spec.keep_warm_s), bool(spec.transfer)))} | base64 -d | gunzip > "$airig_dir/supervisor.py" &&',
            f'echo {_encoded(json.dumps(job))} | base64 -d > "$airig_dir/job.json" &&',
            'python3 -I "$airig_dir/supervisor.py" "$airig_dir/job.json" "$@" ||',
            failed,
            "else",
            refused,
            "fi",
        )
    )


def start_command(
    spec: Spec,
    self_destroy: str,
    prepare: str = ":",
    width: int = RESULT_LINE,
    limit: int = MAX_RESULT_BYTES,
    confirm: str = "",
) -> str:
    """Build the bash program a pod runs.

    A pod that started late, or whose container was restarted, gives the job what is left before the deadline, less the
    time its result needs, since the pod removes itself then.

    Args:
        spec: The job; its deadline is read from its name.
        self_destroy: Shell command that removes this machine, run with the machine's own scoped key.
        prepare: Shell command that makes ``self_destroy`` available, run before the watchdog waits.
        confirm: Text the removal prints when the provider accepted it, for a client that exits 0 either way; without it
            the exit status decides.

    Raises:
        JobsError: The script or the files are larger than a start command can carry, or the job needs a secret, which
            it never carries.

    Examples:
        >>> spec = Spec("airig-1800000000-abc123", "T4", 60, "echo hi")
        >>> text = start_command(spec, "remove-me")
        >>> "until airig_timeout 60 remove-me" in text, "1800000000" in text, "supervisor.py" in text
        (True, True, True)
    """
    if spec.secrets:
        raise Refused("a pod start command carries no secret")
    size = len(spec.script.encode("utf-8"))
    if size > MAX_SCRIPT_BYTES:
        raise Refused(f"the script is {size} bytes; a pod start command carries at most {MAX_SCRIPT_BYTES}")
    # A client that exits 0 on a refused delete is judged by what it says; no removal output reaches the job's own.
    removal = (
        f"airig_timeout 60 {self_destroy} </dev/null 2>&1 | grep -q {shlex.quote(confirm)}"
        if confirm
        else f"airig_timeout 60 {self_destroy} </dev/null >/dev/null 2>&1"
    )
    again = f"airig_timeout 120 bash -c {shlex.quote(prepare)} </dev/null >/dev/null 2>&1"
    program = "\n".join(
        (
            # Preparation is tried three times and never past the deadline; the time left is read after it, so a slow
            # install does not move the deadline. No step writes to the job's output, where it could land inside the
            # result frame. Without a timeout command a step is ended by a killer started beside it, so no attempt can
            # hang; a removal that fails prepares again before its next try.
            '(airig_timeout() { if command -v timeout >/dev/null && timeout -k 1 5 true 2>/dev/null; then timeout -k 10 "$@"; else airig_n=$1; shift; '
            '"$@" & airig_p=$!; (sleep "$airig_n"; kill -9 $airig_p 2>/dev/null) & airig_k=$!; '
            "wait $airig_p; airig_r=$?; kill $airig_k 2>/dev/null; return $airig_r; fi; }",
            "for _ in 1 2 3; do",
            f"left=$(( {spec.deadline} - $(date +%s) ))",
            '[ "$left" -gt 0 ] || break',
            f'airig_timeout "$(( left < 300 ? left : 300 ))" bash -c {shlex.quote(prepare)} </dev/null >/dev/null 2>&1 && break',
            "done",
            f"left=$(( {spec.deadline} - $(date +%s) ))",
            '[ "$left" -gt 0 ] && sleep "$left"',
            f"until {removal}; do {again}; sleep 15; done) &",
            # The program is read from standard input, so it gets its argument this way.
            *(_over_ssh if spec.transfer else _with_files)(spec, job_program(spec, width, limit)),
            "sleep infinity",
        )
    )
    whole = len(piped(program))
    if whole > MAX_COMMAND_BYTES:
        raise Refused(
            f"the script and the files make a start command of {whole} bytes, above the {MAX_COMMAND_BYTES} one carries; "
            "send fewer or smaller files, clone them from a public repository inside the script, or use modal",
            "REFUSED=upload-size",
        )
    return program


def _with_files(spec: Spec, program: str) -> tuple[str, ...]:
    """Return the lines that unpack the job's files into a new folder and run the job there, or the job alone.

    A machine that cannot unpack them runs nothing and says so, so a job without its files is never read as one that
    failed by itself.
    """
    left = f'set -- "$(( {spec.deadline - PACKING_S} - $(date +%s) ))"'
    if not spec.archive:
        return (left, program)
    failed = f'printf "\\n%s\\n" "{SUPERVISOR_FAILED} {spec.name}" "AIRIG_EXIT=127 {spec.name}"'
    packed = base64.b64encode(spec.archive).decode("ascii")
    return (
        left,
        # An image may export the name.
        "airig_unpacked=",
        'airig_files=$(mktemp -d) && cd "$airig_files" &&',
        # Every step must succeed: an empty stream from a failed one is an empty archive to some versions of tar.
        f"(set -o pipefail; echo {packed} | base64 -d | gunzip | tar -xf - --no-same-owner) && airig_unpacked=1",
        'if [ "${airig_unpacked:-}" = 1 ]; then',
        program,
        "else",
        failed,
        "fi",
    )


def _over_ssh(spec: Spec, program: str) -> tuple[str, ...]:
    """Return the lines that take the job's files over SSH and then run the job among them.

    Nothing runs before the archive is whole and has the approved digest. The files may arrive as late as the job can
    still have its full time before the time kept for its results.
    """
    way = spec.transfer
    ends = spec.deadline - way.result_s - PACKING_S
    job = {"name": spec.name, "client_key": way.client_key, "size": way.size, "sha256": way.sha256}
    job["until"] = ends - spec.timeout_s
    folder = transfer_folder(spec.name)
    return (
        "airig_unpacked=",
        f'mkdir -p -m 700 {folder} && airig_files=$(mktemp -d) && cd "$airig_files" &&',
        f"echo {_packed(_program(_RECEIVER))} | base64 -d | gunzip > {folder}/receiver.py &&",
        f"echo {_encoded(json.dumps(job))} | base64 -d > {folder}/transfer.json &&",
        f'python3 -I {folder}/receiver.py receive {folder} "$airig_files" && airig_unpacked=1',
        'if [ "${airig_unpacked:-}" = 1 ]; then',
        # Read only now: the copy took its part of the time.
        f'set -- "$(( {ends} - $(date +%s) ))"',
        program,
        "else",
        f'printf "\\n%s\\n" "{SUPERVISOR_FAILED} {spec.name}" "AIRIG_EXIT=127 {spec.name}"',
        "fi",
    )


def piped(command: str) -> str:
    """Compress a whole program into one shell line that unpacks and runs it, free of quotes."""
    return f"echo {_packed(command.encode('utf-8'))} | base64 -d | gunzip | bash"


def wrapped(command: str) -> str:
    """Encode a whole program into one quoting-safe ``bash`` argument string."""
    return f'bash -c "{piped(command)}"'
