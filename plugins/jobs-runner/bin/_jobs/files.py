"""Local side of the two file channels: what a job uploads, and what comes back in its output.

An upload is built from the files git would list, so ignored files such as ``.env`` never leave this machine. A result
archive comes from a rented machine and is treated as untrusted: only plain files inside the result folder are written.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import gzip
import hashlib
import io
import os
import re
import secrets
import stat
import subprocess
import tarfile
import unicodedata
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ._path_executable import program_command, run_bounded
from .model import JobsError, plain, quote
from .remote.supervisor import (
    NO_PYTHON,
    RESULT_BEGIN,
    RESULT_END,
    RESULT_FAILED,
    RESULT_MISSING,
    RESULT_OLD,
    RESULT_SKIPPED,
    RESULT_WITHHELD,
    SUPERVISOR_FAILED,
    TIMED_OUT,
)

#: Largest total size of the files one job uploads.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
#: Largest total size a result archive may unpack to.
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
#: File names that hold credentials; refused even when git tracks them.
_CREDENTIAL = re.compile(
    r"(?i)^(\.env(rc|(\.(?!(example|sample|template|dist)$).*)?)|\.netrc|\.pypirc|\.npmrc|\.pgpass|\.git-credentials"
    r"|kaggle\.json|client_secret.*\.json|(credentials|secrets)(\.(json|ini|toml|ya?ml|env))?"
    r"|id_(rsa|dsa|ecdsa|ed25519)|.*\.(pem|key|p12)|\.modal\.toml|\.?vast_api_key"
    r"|application_default_credentials\.json)$"
)
#: Folders and files of provider key stores, wherever in a checkout they sit.
_STORE = re.compile(
    r"(?i)(^|/)(\.runpod|\.config/(vastai|gcloud|colab-cli)|\.huggingface/token|\.cache/huggingface/(token|stored_tokens))($|/)"
)
#: Most files one result archive may hold.
MAX_MEMBERS = 10_000
#: File and folder names an agent host loads as instructions or settings by itself, wherever they sit; written folded.
_HOST_NAMES = frozenset(
    ("claude.md", "claude.local.md", "agents.md", "agents.override.md", "gemini.md", ".claude", ".codex", ".agents")
)
#: What git records for a plain file, without and with the executable bit; a link and a submodule have other modes.
_FILE_MODES = (0o100644, 0o100755)


#: One line of a result archive, or the blank line before a closing line.
_ARCHIVE_LINE = re.compile(r"[A-Za-z0-9+/]*={0,2}\s*")


@dataclass(frozen=True)
class _Frame:
    """Where one result frame sits in a job's output."""

    start: int
    body: int
    body_end: int
    end: int
    #: The digest its closing line names; empty for a frame that is still arriving.
    sha: str = ""


def _frames(logs: str, job: str) -> list[_Frame]:
    """Find the result frames of the job ``job``; lines that do not name it are ordinary output.

    A frame ends at the first closing line after its start. Only the last one can be without a closing line, and it then
    reaches to the end of the output. Each line is matched once and on its own: a pattern that looked for the end of a
    frame from every start would let a job stall the removal of its own machine by printing starts.
    """
    edge = re.compile(rf"(?:{RESULT_BEGIN}|{RESULT_END} (?P<sha>[0-9a-f]{{64}})) {re.escape(job)}\s*")
    found: list[_Frame] = []
    opened: tuple[int, int] | None = None
    after = 0
    for line in logs.split("\n"):
        start, after = after, min(after + len(line) + 1, len(logs))
        match = edge.fullmatch(line)
        if match is None:
            continue
        if match["sha"] is None:
            # A start inside a frame is part of its body.
            opened = opened or (start, after)
        elif opened:
            found.append(_Frame(*opened, start, after, match["sha"]))
            opened = None
    if opened:
        found.append(_Frame(*opened, len(logs), len(logs)))
    return found


@dataclass(frozen=True)
class Upload:
    """A frozen upload archive and what the approval question says about it."""

    data: bytes
    names: tuple[str, ...]
    size: int
    #: Uploaded files git does not track yet, and whole-checkout entries that cannot go.
    untracked: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()


def is_credential(name: str) -> bool:
    """Say whether a file name or relative path is one that holds credentials.

    Examples:
        >>> is_credential(".env"), is_credential(".env.example"), is_credential("credentials.py")
        (True, False, False)
    """
    return bool(_CREDENTIAL.match(PurePosixPath(name).name) or _STORE.search(name))


def relative_path(raw: str) -> str:
    """Return ``raw`` as a clean relative posix path, refusing anything that leaves the job's directory.

    Examples:
        >>> relative_path("out/./metrics.json")
        'out/metrics.json'
        >>> relative_path("../secret")
        Traceback (most recent call last):
            ...
        _jobs.model.JobsError: a path must be relative and stay inside the job's directory: '../secret'
    """
    path = PurePosixPath(raw.replace("\\", "/"))
    if (
        not path.parts
        or path.is_absolute()
        or ".." in path.parts
        # On Windows a drive letter in any part restarts the path there.
        or any(":" in part for part in path.parts)
        or path.parts[0].startswith("-")
    ):
        raise JobsError(f"a path must be relative and stay inside the job's directory: {raw!r}")
    return path.as_posix()


#: Left out when the whole checkout is uploaded: run records, reports and host settings.
RUNTIME_DIRS = (".temp/", ".experiments/", ".reports/", ".cache/", ".claude/", ".codex/")


def upload_path(raw: str) -> str:
    """Return one upload path, where ``.`` names the whole checkout.

    Examples:
        >>> upload_path("./"), upload_path(".\\\\"), upload_path("src/")
        ('.', '.', 'src')
    """
    # Every spelling of the current folder has no parts left; so has an empty value, which names nothing.
    return "." if raw and not PurePosixPath(raw.replace("\\", "/")).parts else relative_path(raw)


def _git(root: Path, argv: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Run one git command in ``root``; a git that does not answer is a refusal, never a traceback."""
    # A path names only itself: git would otherwise read brackets and stars in it as a pattern.
    command = program_command("git", ["--literal-pathspecs", "-C", str(root), *argv])
    try:
        return run_bounded(command, timeout=60)
    except subprocess.TimeoutExpired as error:
        raise JobsError("git did not answer within 60 s while listing the files to upload", "REFUSED=git") from error


def _git_said(done: subprocess.CompletedProcess[bytes]) -> str:
    """Return the start of what a failed git command said, as one escaped line."""
    return _plain(done.stderr.decode("utf-8", "replace").strip()[:200])


def _listed(root: Path, paths: list[str], *which: str) -> list[str]:
    argv = ["ls-files", "-z", *(which or ("--cached", "--others")), "--exclude-standard", "--", *paths]
    done = _git(root, argv)
    if done.returncode != 0:
        raise JobsError(f"--upload needs a git checkout: {_git_said(done)}")
    return sorted({name for name in done.stdout.decode("utf-8", "surrogateescape").split("\0") if name})


def _plain(text: str) -> str:
    """Make text from a checkout or a rented machine safe to show on one line."""
    return plain(text)


def _modes(root: Path, paths: list[str]) -> dict[str, int]:
    """Return the file mode git records for each tracked file, so the executable bit does not depend on the host.

    Raises:
        JobsError: Git cannot list the modes; this host's own could drop an executable bit without a word.
    """
    argv = ["ls-files", "-s", "-z", "--", *paths]
    done = _git(root, argv)
    if done.returncode != 0:
        raise JobsError(f"git cannot list the file modes of the upload: {_git_said(done)}", "REFUSED=git")
    found: dict[str, int] = {}
    for record in done.stdout.decode("utf-8", "surrogateescape").split("\0"):
        meta, _, name = record.partition("\t")
        fields = meta.split()
        if name and fields and fields[0].isdigit():
            found[name] = int(fields[0], 8)
    return found


def _unsendable(root: Path, name: str, modes: dict[str, int]) -> tuple[str, str] | None:
    """Return why a listed entry cannot be uploaded and the refusal key, or None when it can.

    ``modes`` holds what git records for the tracked entries: a host without links keeps one as a plain file holding the
    path it points to, which only git can tell from a file.
    """
    if not name.isprintable():
        return "has a name with control characters", "REFUSED=file-name"
    if is_credential(name):
        return "looks like a credential file and is never uploaded", "REFUSED=credential"
    path = root / name
    # A linked folder above the file would send another folder's bytes under this name.
    linked = path.is_symlink() or any(item.is_symlink() for item in path.parents if root in item.parents)
    recorded = modes.get(name, _FILE_MODES[0]) in _FILE_MODES
    if linked or not recorded or not path.is_file() or root.resolve() not in path.resolve().parents:
        return (
            "is not a plain file inside the checkout, on disk or as git records it; it cannot be uploaded",
            "REFUSED=file-type",
        )
    return None


def _covers(item: str, name: str) -> bool:
    """Say whether a listed file is, or lies below, an upload path asked for by name."""
    return name == item or name.startswith(f"{item}/")


def _unmatched(wanted: list[str], names: list[str]) -> str | None:
    """Return the first upload path asked for by name that no listed file belongs to, or None when each has one."""
    return next((item for item in wanted if item != "." and not any(_covers(item, name) for name in names)), None)


def _archive(root: Path, names: list[str], modes: dict[str, int]) -> tuple[bytes, int]:
    """Return a tar of the named files, each judged again as it is read, and their total size.

    Raises:
        JobsError: One of them cannot be sent, or the total is too large.
    """
    buffer = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=buffer, mode="w") as bundle:
        for name in names:
            path = root / name
            refused = _unsendable(root, name, modes)
            if refused:
                raise JobsError(f"{_plain(name)} {refused[0]}", refused[1])
            # The size is read from the file system first, so a huge file is refused before it is in memory.
            size = path.stat().st_size
            total += size
            if total > MAX_UPLOAD_BYTES:
                raise JobsError(f"the upload is above {MAX_UPLOAD_BYTES // 1024 // 1024} MiB", "REFUSED=upload-size")
            # Never more than the size just checked, whatever the file grows to meanwhile.
            with path.open("rb") as handle:
                data = handle.read(size)
            info = tarfile.TarInfo(name)
            info.size = len(data)
            # Git knows the executable bit on every host; an untracked file falls back to this host's mode.
            executable = (modes[name] & 0o111) if name in modes else (path.stat().st_mode & 0o111)
            info.mode = 0o755 if executable else 0o644
            bundle.addfile(info, io.BytesIO(data))
    return buffer.getvalue(), total


def pack(root: Path, paths: list[str], include_untracked: bool = False) -> Upload:
    """Archive the files git tracks under ``paths``, as they are on disk now.

    With ``include_untracked`` the files git does not track and does not ignore go too. Either way ``untracked`` names
    them, so the approval question can say what was sent or left behind.

    Raises:
        JobsError: Nothing is listed, a named file cannot be sent, or the total is too large. In a whole-checkout
            upload an entry that cannot be sent is left out and named instead.
    """
    wanted = [upload_path(item) for item in paths]
    names = [name for name in _listed(root, wanted) if (root / name).exists() or (root / name).is_symlink()]
    modes = _modes(root, wanted)
    skipped: list[str] = []
    if "." in wanted:
        names = [name for name in names if not name.startswith(RUNTIME_DIRS)]
        # One link, submodule or credential file must not refuse the whole checkout; a path asked for by name does.
        named = [item for item in wanted if item != "."]
        skipped = [
            name for name in names if _unsendable(root, name, modes) and not any(_covers(item, name) for item in named)
        ]
        names = [name for name in names if name not in skipped]
    # A path asked for by name that nothing matches would run the job without a file the user named.
    absent = _unmatched(wanted, names)
    if absent is not None:
        raise JobsError(
            f"{_plain(absent)} matches no file git tracks or lists; it is ignored, absent or in a runtime folder, "
            "so it is not uploaded",
            "REFUSED=file-path",
        )
    fresh = set(_listed(root, wanted, "--others"))
    untracked = tuple(_plain(name) for name in names if name in fresh)
    if not include_untracked:
        names = [name for name in names if name not in fresh]
        # A path named on its own that holds only files git does not track would otherwise vanish from the upload.
        absent = _unmatched(wanted, names)
        if absent is not None:
            raise JobsError(
                f"{_plain(absent)} holds only files git does not track; add them to git or use --include-untracked",
                "REFUSED=file-path",
            )
    if not names:
        hint = "; files not added to git need --include-untracked" if untracked else ""
        raise JobsError(f"--upload matched no file to send; ignored files are never uploaded{hint}")
    data, total = _archive(root, names, modes)
    # A fixed gzip timestamp keeps the digest of the same files the same.
    shown = tuple(_plain(name) for name in skipped)
    sent = tuple(_plain(name) for name in names)
    return Upload(gzip.compress(data, mtime=0), sent, total, untracked, shown)


def named(shown: list[str], limit: int = 10) -> str:
    """List names that came from a job, each quoted and cut short, as many as ``limit`` and the count of the rest.

    Examples:
        >>> named(["a", "b"], limit=1)
        '"a" and 1 more'
    """
    names = [quote(_cut(item, 60)) + ("…" if len(_cut(item, 60)) < len(item) else "") for item in shown[:limit]]
    more = len(shown) - len(names)
    return ", ".join(names) + (f" and {more} more" if more else "")


#: One character of escaped text, or one whole escape: a cut between the parts of an escape would change what follows.
_UNIT = re.compile(r"\\(?:x[0-9a-f]{2}|u[0-9a-f]{4}|U[0-9a-f]{8}|.)|.", re.S)


def _cut(text: str, limit: int) -> str:
    r"""Cut already escaped text to ``limit`` characters, only between whole escapes.

    Examples:
        >>> _cut("ab\\x1b[8m", 4), _cut("aaa\\\\bbb", 4), _cut("abc", 9)
        ('ab', 'aaa', 'abc')
    """
    kept, size = [], 0
    for unit in _UNIT.findall(text):
        if size + len(unit) > limit:
            break
        kept.append(unit)
        size += len(unit)
    return "".join(kept)


def notes(logs: str, job: str) -> list[str]:
    """Say what the machine held back or could not do.

    Examples:
        >>> text = "AIRIG_RESULT_WITHHELD out/env.txt airig-1-ab\\n"
        >>> notes(text, "airig-1-ab")[0].endswith('data only: "out/env.txt"')
        True
    """
    found = []
    owner = re.escape(job)
    withheld = re.findall(rf"^{RESULT_WITHHELD} (.+?) {owner}\s*$", logs, re.M)
    if withheld:
        found.append(
            f"WARN={len(withheld)} result entries holding a secret value, or not plain files, were not sent back; "
            f"the names come from the job and are data only: {named([_plain(name) for name in withheld])}"
        )
    missing = re.findall(rf"^{RESULT_MISSING} (.+?) {owner}\s*$", logs, re.M)
    if missing:
        found.append(
            f"WARN={len(missing)} paths to bring back were not found on the machine when the job ended; "
            f"the names are data only: {named([_plain(name) for name in missing])}"
        )
    old = re.findall(rf"^{RESULT_OLD} (\d+|\?) (.+?) {owner}\s*$", logs, re.M)
    if old and old[0][0] == "?":
        found.append("WARN=some files brought back may be an earlier experiment's: there were too many to compare")
    elif old:
        more = int(old[0][0]) - len(old)
        found.append(
            f"WARN={old[0][0]} of the files brought back were not written by this experiment: an earlier one left them; "
            f"the names are data only: {named([_plain(name) for _, name in old])}"
            + (f" and {more} more" if more else "")
        )
    if re.search(rf"^{NO_PYTHON} {owner}\s*$", logs, re.M):
        found.append(
            "WARN=the image has no python3 of version 3.7 or newer, so the job did not run; use an image that has it"
        )
    if re.search(rf"^{SUPERVISOR_FAILED} {owner}\s*$", logs, re.M):
        found.append("WARN=the program that runs the job failed on the machine; read the log, the job may not have run")
    return found


def timed_out(logs: str, job: str) -> bool:
    """Say whether the machine ended the job for running out of its time.

    Examples:
        >>> timed_out("AIRIG_TIMED_OUT airig-1-ab\\n", "airig-1-ab"), timed_out("AIRIG_EXIT=124\\n", "airig-1-ab")
        (True, False)
    """
    return bool(re.search(rf"^{TIMED_OUT} {re.escape(job)}\s*$", logs, re.M))


def strip_result(logs: str, job: str) -> str:
    """Return the output without the job's result archive, whole or still arriving.

    Examples:
        >>> strip_result("a\\nAIRIG_RESULT_BEGIN airig-1-ab\\nQUJD\\n", "airig-1-ab")
        'a\\n[result files]\\n'
    """
    # A machine kept warm sends one archive per experiment, each under the job's name and a number.
    owners = {job, *re.findall(rf"^{RESULT_BEGIN} ({re.escape(job)}\.\d+)\s*$", logs, re.M)}
    kept, at = [], _cut_archive(logs, job)
    if at:
        kept.append("[result files]\n")
    for frame in sorted((frame for owner in owners for frame in _frames(logs, owner)), key=lambda frame: frame.start):
        if frame.start >= at:
            kept += [logs[at : frame.start], "[result files]\n"]
            at = frame.end
    return "".join([*kept, logs[at:]])


def _cut_archive(logs: str, job: str) -> int:
    r"""Return where a result archive ends whose first lines the provider no longer keeps, or 0 when there is none.

    Only archive lines from the very start of the output up to a closing line are taken for one.

    Examples:
        >>> _cut_archive("QUJD\nQQ==\n\nAIRIG_RESULT_END " + "0" * 64 + " airig-1-ab.2\nnext\n", "airig-1-ab")
        106
        >>> _cut_archive("a step\nAIRIG_RESULT_END " + "0" * 64 + " airig-1-ab\n", "airig-1-ab")
        0
    """
    closing = re.compile(rf"{RESULT_END} [0-9a-f]{{64}} {re.escape(job)}(?:\.\d+)?\s*")
    after = 0
    for line in logs.split("\n"):
        after = min(after + len(line) + 1, len(logs))
        if closing.fullmatch(line):
            return after
        if not _ARCHIVE_LINE.fullmatch(line):
            return 0
    return 0


def _members(payload: bytes) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Return the archive's plain files and the names of entries that are anything else."""
    found: list[tuple[str, bytes]] = []
    other: list[str] = []
    total = 0
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as bundle:
        for member in bundle:
            if member.isdir():
                continue
            if not member.isfile():
                other.append(member.name)
                continue
            total += member.size
            if total > MAX_UNPACKED_BYTES or len(found) >= MAX_MEMBERS:
                raise JobsError("the result unpacks to more than the limit", "FETCH=damaged")
            found.append((member.name, bundle.extractfile(member).read()))  # type: ignore[union-attr]
    return found, other


def _member_path(raw: str, os_name: str) -> str | None:
    """Return where one result file goes below the result folder, or None when it cannot go there.

    Examples:
        >>> _member_path("out/run-10:00.log", "posix"), _member_path("out/run-10:00.log", "nt")
        ('out/run-10:00.log', None)
        >>> _member_path("../x", "posix")
    """
    # Only Windows reads a backslash as a separator and a colon as a drive letter.
    path = PurePosixPath(raw.replace("\\", "/") if os_name == "nt" else raw)
    if not path.parts or path.is_absolute() or ".." in path.parts:
        return None
    if os_name == "nt" and any(":" in part for part in path.parts):
        return None
    return path.as_posix()


def _host_loads(name: str) -> bool:
    """Say whether a result file has a name, or sits in a folder, that an agent host loads as instructions by itself.

    Names are compared as the loosest file system reads them: without case, without marks that show nothing, and without
    the dots and spaces that Windows drops from the end.

    Examples:
        >>> _host_loads("out/Claude.md"), _host_loads(".codex/config.toml"), _host_loads("out/claude.md.txt")
        (True, True, False)
    """
    for part in PurePosixPath(name).parts:
        shown = "".join(char for char in part if unicodedata.category(char) != "Cf")
        if unicodedata.normalize("NFKC", shown).casefold().rstrip(" .") in _HOST_NAMES:
            return True
    return False


def _requested(name: str, wanted: list[str] | None) -> bool:
    """Say whether a result file is, or lies below, one of the paths the user asked to bring back.

    Examples:
        >>> _requested("out/a", ["./out/"]), _requested("out2/a", ["out"]), _requested("a", None)
        (True, False, True)
    """
    if wanted is None:
        return True
    path = PurePosixPath(name)
    for raw in wanted:
        # A path that could not have been asked for matches nothing; the files are then named as left in the archive.
        with contextlib.suppress(JobsError):
            root = PurePosixPath(relative_path(raw))
            if path == root or root in path.parents:
                return True
    return False


def _write(folder: Path, name: str, data: bytes, placed: set[tuple[int, int]]) -> bool:
    """Write one result file; a name this file system cannot take fails that file alone.

    The file gets its name only when it is whole, so an unpacking that is cut short leaves no half of one among the
    results: until then it lies beside the result folder under a name nobody else has. ``placed`` holds the files this
    unpacking wrote or found: a second name for one of them is not a file of its own.
    """
    target = folder.joinpath(*PurePosixPath(name).parts)
    part = folder.with_name(f".{folder.name}.{secrets.token_hex(8)}.part")
    try:
        if not target.resolve().is_relative_to(folder.resolve()):
            return False
        if os.path.lexists(target):
            # Someone else's file is left alone; the same content is what an unpacking that was cut short wrote.
            found = target.lstat()
            if not (stat.S_ISREG(found.st_mode) and target.read_bytes() == data):
                return False
            own = (found.st_dev, found.st_ino) not in placed
            placed.add((found.st_dev, found.st_ino))
            return own
        target.parent.mkdir(parents=True, exist_ok=True)
        with part.open("xb") as handle:
            handle.write(data)
        os.replace(part, target)
        found = target.lstat()
        placed.add((found.st_dev, found.st_ino))
    except (OSError, ValueError):
        return False
    finally:
        with contextlib.suppress(OSError, ValueError):
            part.unlink(missing_ok=True)
    return True


def archive_path(folder: Path) -> Path:
    """Return where the result archive of a result folder is kept."""
    return folder.with_name(f"{folder.name}.tgz")


def unpack(
    logs: str, folder: Path, job: str, os_name: str = os.name, wanted: list[str] | None = None
) -> tuple[list[str], list[str]]:
    """Write the result files carried by ``logs`` under ``folder``.

    The archive is kept beside the folder first, so a file that cannot be written here is not lost with the machine. The
    names come from a rented machine: a file outside the paths that were asked for, or one an agent host would load as
    instructions, is left in the archive.

    Args:
        logs: The job's whole output.
        folder: Where the files go.
        job: The job's name, which its result frame carries.
        os_name: The system whose file name rules apply.
        wanted: The paths the user asked to bring back; None when they are not known, which allows every path. A host
            instruction name is held back even when it was asked for.

    Returns:
        The names written and the names left in the archive.

    Raises:
        JobsError: With ``FETCH=missing|too-large|damaged`` when the files did not arrive whole.
    """
    whole = [frame for frame in _frames(logs, job) if frame.sha]
    if not whole:
        if re.search(rf"^{RESULT_FAILED} \S+ {re.escape(job)}\s*$", logs, re.M):
            raise JobsError("the machine could not pack the result", "FETCH=failed")
        skipped = re.search(rf"^{RESULT_SKIPPED} (\d+) (\d+) (count|raw|packed) {re.escape(job)}\s*$", logs, re.M)
        if skipped:
            total, limit, why = skipped.groups()
            says = {
                # The machine stops looking one entry past its limit, so its number is no count.
                "count": f"the result holds more than {limit} files and folders, the most this machine packs",
                "raw": f"the result files total {total} bytes, above the {limit} bytes this machine reads",
                "packed": f"the result files total {total} bytes; this machine sends back at most {limit} bytes compressed",
            }
            raise JobsError(says[why], "FETCH=too-large")
        raise JobsError("the output carries no whole result archive", "FETCH=missing")
    try:
        payload = base64.b64decode("".join(logs[whole[-1].body : whole[-1].body_end].split()), validate=True)
        if hashlib.sha256(payload).hexdigest() != whole[-1].sha:
            raise JobsError("the result archive does not match its digest", "FETCH=damaged")
        folder.parent.mkdir(parents=True, exist_ok=True)
        archive_path(folder).write_bytes(payload)
        members, refused = _members(payload)
    except (binascii.Error, tarfile.TarError, zlib.error, OSError, EOFError, ValueError) as error:
        raise JobsError(f"the result archive is unreadable: {error}", "FETCH=damaged") from error
    written: list[str] = []
    placed: set[tuple[int, int]] = set()
    for raw, data in members:
        name = _member_path(raw, os_name)
        if name is None or name in written or not _requested(name, wanted) or _host_loads(name):
            refused.append(raw)
        elif _write(folder, name, data, placed):
            written.append(name)
        else:
            refused.append(raw)
    return written, [_plain(name) for name in refused]
