"""Local side of the two file channels: what a job uploads, and what comes back in its output.

An upload is built from the files git would list; ignored ones go only below a path named with ``--data``, and files
known to hold credentials never do. A result archive comes from a rented machine and is treated as untrusted: only plain
files inside the result folder are written.
"""

from __future__ import annotations

import base64
import contextlib
import errno
import filecmp
import gzip
import hashlib
import io
import os
import re
import secrets
import shutil
import stat
import subprocess
import tarfile
import unicodedata
import zlib
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, NoReturn

from ._path_executable import program_command, run_bounded
from .model import JobsError, plain, quote
from .remote.receiver import TRANSFER_FAILED
from .remote.supervisor import (
    NO_PYTHON,
    RESULT_BEGIN,
    RESULT_END,
    RESULT_FAILED,
    RESULT_LINK,
    RESULT_LINK_TO,
    RESULT_MISSING,
    RESULT_OLD,
    RESULT_SKIPPED,
    RESULT_WITHHELD,
    SUPERVISOR_FAILED,
    TIMED_OUT,
)

#: Largest total size of the files one job uploads through a provider's own client, and over SSH.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_LARGE_BYTES = 2 * 1024 * 1024 * 1024
#: Most files taken from the folders named with ``--data``.
MAX_DATA_FILES = 100_000
#: Largest total size a result archive may unpack to.
MAX_UNPACKED_BYTES = 64 * 1024 * 1024
#: File names that hold credentials; refused even when git tracks them.
_CREDENTIAL = re.compile(
    r"(?i)^(\.env(rc)?([._-](?!(example|sample|template|dist)$).*)?|(?!(example|sample|template|dist)\.env$).+\.env"
    r"|[._]netrc|\.pypirc|\.npmrc|\.?pgpass(\.conf)?|\.my\.cnf|\.mylogin\.cnf"
    r"|\.git-credentials|\.gitcookies|kaggle\.json|client_secret.*\.json|service[-_]?account.*\.json"
    r"|\.?(credentials?|secrets?)(([._-](prod(uction)?|pre-?prod|dev(elopment)?|stag(e|ing)|test(ing)?|uat|sandbox|qa|ci"
    r"|local|live|private))?"
    r"\.(json|ini|toml|ya?ml|env))?|credentials\.tfrc\.json|\.terraformrc|(credentials|rootkey|.+_accesskeys)\.csv"
    r"|(google|gcp|gcloud|aws|azure)[-_]credentials\.json|token\.pickle|\.cdsapirc"
    r"|(auth|tokens?)\.json|token|stored_tokens|access_token|terraform\.tfstate(\..*)?|([^/]*\.auto|terraform)\.tfvars"
    r"|(.+[._-])?kubeconfig([_-][^.]+)?(\.(?!(.*\.)?(py|pyi|ipynb|go|rs|js|jsx|ts|tsx|java|kt|rb|php|c|h|cc|cpp|cs|sh|bash|zsh"
    r"|fish|ps1|bat|tf|lua|md|mdx|rst|txt|adoc|html|css|svg|png|tpl|tmpl|j2|example|sample|template|dist)$).*)?|\.dockercfg|\.dockerconfigjson"
    r"|pip\.(conf|ini)|rclone\.conf|clearml\.conf|\.comet\.config|\.s3cfg|\.boto|\.databrickscfg"
    r"|\.vault-token|\.vault_pass(\.txt)?|wg[0-9]+\.conf|.+\.ovpn"
    r"|id_(rsa|dsa|ecdsa|ed25519)(_sk)?(\.(?!pub$).*)?"
    r"|(?!debug\.keystore$).*\.(pem|key|p12|pfx|jks|keystore|kdbx|ppk)|\.modal\.toml|\.?vast_api_key"
    r"|application_default_credentials\.json)$"
)
#: Folders and files of provider key stores, wherever in a checkout they sit.
_STORE = re.compile(
    r"(?i)(^|/)(\.runpod|\.ssh|\.aws|\.azure|\.kube|\.gnupg|\.kaggle|\.snowflake|\.mc|\.dbt/profiles\.yml|\.envs"
    r"|\.ngc|\.oci|\.bluemix|\.aliyun|\.fly|\.netlify|\.railway|\.supabase|\.lambda_cloud|\.paperspace|sops/age"
    r"|\.beaker/config\.yml|\.docker/config\.json"
    r"|\.config/(vastai|gcloud|colab-cli|gh|glab-cli|hub|scw|doctl|roboflow|ultralytics)|(pypoetry/auth\.toml|helm/registry/config\.json)"
    r"|\.dvc/config\.local)($|/)"
)
#: The opening line of a private key. Every file that starts with one stays here, also one that only shows it: nothing
#: that tries to tell the two apart covers all the ways a key is written into a program.
_KEY_TEXT = re.compile(
    rb"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY|---- BEGIN SSH2 ENCRYPTED[ ]PRIVATE KEY|PuTTY-User-Key[-]File-"
)
#: Files under a credential name that projects also use for something else; the user can let one go by naming it. Only
#: these: a translation or a design file in ordinary folders, and what a project keeps for a cloud in ``.aws`` or
#: ``.azure``. In any other hidden folder such a file is a tool's sign-in.
_SHARED_NAME = re.compile(
    r"(?i)^([^./][^/]*/)*((auth|tokens?)\.json|pip\.(conf|ini)|clearml\.conf|([^/]*\.auto|terraform)\.tfvars"
    r"|\.(aws|azure)/((?!(sso|cli|cache)/)[^./][^/]*/)*"
    r"(?!\.|config|[^/]*(credential|kubeconfig|access[-_]?token|service[-_]?principal|secret|token))"
    r"[^/]*(\.(ya?ml|bicep|bicepparam|tf|md|sh)|(task[-_]?def|policy|param|template|service)[^/]*\.json))$"
)
#: Most files and folders one result archive may hold, most its headers may take, and most one of them may.
MAX_MEMBERS = 10_000
MAX_HEADER_BYTES, MAX_HEADER = 64 * 1024 * 1024, 64 * 1024
#: Longest path of one entry; no usual file system takes a longer one.
MAX_PATH = 4096
#: Most folders in one name: the work on an entry grows with them.
MAX_DEPTH = 100
#: Most extended fields one entry may have; the machine writes only a few, such as a long name.
MAX_FIELDS = 32
#: Most characters kept of the name of an entry that is not written.
MAX_NAME = 1000
#: File and folder names an agent host or a tool loads as instructions or settings by itself, wherever they sit;
#: written folded.
_HOST_NAMES = frozenset(
    (
        *(
            "claude.md",
            "claude.local.md",
            "agents.md",
            "agents.override.md",
            "gemini.md",
            ".claude",
            ".codex",
            ".agents",
        ),
        # A tool acts on these as soon as somebody works in the folder.
        *(".git", ".envrc", ".mcp.json"),
    )
)
#: What git records for a plain file, without and with the executable bit; a link and a submodule have other modes.
_FILE_MODES = (0o100644, 0o100755)


class Unwritten(JobsError):
    """The results arrived whole, and this disk did not take them."""


class Unreadable(JobsError):
    """Results arrived that nobody can read."""


#: Why a machine that was to be sent files over SSH never ran its job, by the word it prints.
_NOT_RECEIVED = {
    "no-ssh": "the machine has no SSH server and could not install or start one",
    "late": "the files were not on the machine in the time allowed for sending them",
    "unpack": "the files could not be unpacked on the machine",
}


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


def _frames(logs: str, job: str, numbered: bool = False) -> list[_Frame]:
    """Find the result frames of the job ``job``; lines that do not name it are ordinary output.

    A frame ends at the first closing line after its start. Only the last one can be without a closing line, and it then
    reaches to the end of the output. Each line is matched once and on its own: a pattern that looked for the end of a
    frame from every start would let a job stall the removal of its own machine by printing starts. With ``numbered``
    the frames of a job's single experiments are found too, in the same pass.
    """
    owner = re.escape(job) + (r"(?:\.\d+)?" if numbered else "")
    edge = re.compile(rf"(?:{RESULT_BEGIN}|{RESULT_END} (?P<sha>[0-9a-f]{{64}})) (?P<owner>{owner})\s*")
    found: list[_Frame] = []
    opened: dict[str, tuple[int, int]] = {}
    after = 0
    for line in logs.split("\n"):
        start, after = after, min(after + len(line) + 1, len(logs))
        match = edge.fullmatch(line)
        if match is None:
            continue
        if match["sha"] is None:
            # A start inside a frame is part of its body.
            opened.setdefault(match["owner"], (start, after))
        elif match["owner"] in opened:
            found.append(_Frame(*opened.pop(match["owner"]), start, after, match["sha"]))
    found += [_Frame(*begun, len(logs), len(logs)) for begun in opened.values()]
    return found


@dataclass(frozen=True)
class Upload:
    """A frozen upload archive and what the approval question says about it."""

    #: The archive itself; empty when it was written to a file.
    data: bytes
    names: tuple[str, ...]
    size: int
    #: Uploaded files git does not track yet, and whole-checkout entries that cannot go.
    untracked: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    #: Digest and size of the archive, wherever it is.
    sha256: str = ""
    packed: int = 0
    #: The files in it that git does not track, ignored ones included, each with a digest of its bytes and mode.
    loose: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Command:
    """What one job runs: typed on the command line, or the text of a file of the checkout."""

    #: ``TYPED``, or the file's path from the checkout root.
    origin: str
    text: str
    #: Whether it comes from a file git does not track, which may hold what the user never meant to send.
    untracked: bool = False

    @property
    def file(self) -> str:
        """Return the path of its file, or "" for one that was typed."""
        return "" if self.origin == TYPED else self.origin


#: Where a typed command says it comes from. A file of that name at the top of a checkout reads ``./--command``.
TYPED = "--command"


def is_credential(name: str) -> bool:
    """Say whether a file name or relative path is one that holds credentials, whatever the file says.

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
    if any(part.endswith((".", " ")) for part in path.parts):
        # Windows drops that end, so the name would open another file than the one it was judged as.
        raise JobsError(f"no part of a path may end in a dot or a space: {raw!r}", "REFUSED=file-name")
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


def _git_env() -> dict[str, str]:
    """Return the environment of a git call, without what makes git answer for another repository than the one asked.

    Git sets such variables itself for the hooks it runs.
    """
    kept = ("GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_EXEC_PATH", "GIT_SSL_CAINFO")
    return {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_") or name in kept}


def _git(root: Path, argv: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Run one git command in ``root``; a git that does not answer is a refusal, never a traceback."""
    # A path names only itself: git would otherwise read brackets and stars in it as a pattern.
    command = program_command("git", ["--literal-pathspecs", "-C", str(root), *argv])
    try:
        return run_bounded(command, timeout=60, env=_git_env())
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


def may_be_allowed(name: str) -> bool:
    """Say whether a file under a credential name can go when the user names it: other files share the name.

    Examples:
        >>> may_be_allowed("locales/en/auth.json"), may_be_allowed(".aws/task-definition.json"), may_be_allowed(".env")
        (True, True, False)
        >>> may_be_allowed(".aws/credentials"), may_be_allowed(".kube/admin.yaml"), may_be_allowed(".codex/auth.json")
        (False, False, False)
    """
    if not _SHARED_NAME.match(name):
        return False
    # Below such a folder a file can still have a name that only a credential has.
    return not (_STORE.search(name) and _CREDENTIAL.match(PurePosixPath(name).name))


def _unsendable(root: Path, name: str, modes: dict[str, int], allowed: Collection[str] = ()) -> tuple[str, str] | None:
    """Return why a listed entry cannot be uploaded and the refusal key, or None when it can.

    ``modes`` holds what git records for the tracked entries: a host without links keeps one as a plain file holding the
    path it points to, which only git can tell from a file.
    """
    if not name.isprintable():
        return "has a name with control characters", "REFUSED=file-name"
    if "~" in name:
        # On Windows a short name such as ``KAGGLE~1.JSO`` opens the file under its long one. A link that leads
        # nowhere is refused below.
        with contextlib.suppress(OSError, RuntimeError, ValueError):
            long = (root / name).resolve().relative_to(root.resolve()).as_posix()
            if long != name and is_credential(long):
                return "stands for a credential file and is never uploaded", "REFUSED=credential"
    if is_credential(name) and name not in allowed:
        if may_be_allowed(name):
            return (
                "has the name of a credential file; --allow-file sends it if it holds no secret",
                "REFUSED=credential",
            )
        return "looks like a credential file and is never uploaded", "REFUSED=credential"
    path = root / name
    # Raises what cannot be looked at: since Python 3.14 the checks below only answer False for it.
    _on_disk(path)
    # A linked folder above the file would send another folder's bytes under this name.
    linked = path.is_symlink() or any(item.is_symlink() for item in path.parents if root in item.parents)
    recorded = modes.get(name, _FILE_MODES[0]) in _FILE_MODES
    if linked or not recorded or not path.is_file() or root.resolve() not in path.resolve().parents:
        return (
            "is not a plain file inside the checkout, on disk or as git records it; it cannot be uploaded",
            "REFUSED=file-type",
        )
    if holds_key(path):
        return "starts with a private key, or shows how one starts, and is never uploaded", "REFUSED=credential"
    return None


def script(root: Path, path: Path, limit: int) -> Command:
    """Read a job script, which leaves this machine like any other file and is judged like one.

    Raises:
        JobsError: It is no file of the checkout, is too large or can never be sent.
    """
    found = path.resolve()
    if root not in found.parents or not found.is_file() or found.stat().st_size > limit:
        raise JobsError(f"--script must be a file inside this checkout of at most {limit} bytes", "REFUSED=script")
    name = found.relative_to(root).as_posix()
    refused = _unsendable(root, name, {})
    if refused:
        # Such a file goes by another option, which a script does not have.
        named = is_credential(name) and may_be_allowed(name)
        why = "has the name of a credential file; give the script another name" if named else refused[0]
        raise JobsError(f"{_plain(name)} {why}", refused[1])
    if _in_bare(root, name):
        raise JobsError(f"{_plain(name)} lies in a git repository without a checkout", "REFUSED=file-path")
    text = found.read_text(encoding="utf-8")
    # Judged as it is stored and sent too: the launch looks at that text again.
    if shows_key(text.strip()):
        raise JobsError(f"{_plain(name)} shows how a private key starts, and is never uploaded", "REFUSED=credential")
    # Outside a repository nothing is tracked. A folder git tracks can have made place for a file of its name.
    untracked = True
    with contextlib.suppress(JobsError, OSError):
        untracked = _listed(root, [name], "--cached") != [name]
    return Command(f"./{name}" if name.startswith("-") else name, text, untracked)


def shows_key(text: str) -> bool:
    """Say whether a script shows how a private key starts."""
    return bool(_KEY_TEXT.search(text[:4096].encode("utf-8", "replace")))


def _covers(item: str, name: str) -> bool:
    """Say whether a listed file is, or lies below, an upload path asked for by name."""
    return name == item or name.startswith(f"{item}/")


def _unmatched(wanted: list[str], names: list[str]) -> str | None:
    """Return the first upload path asked for by name that no listed file belongs to, or None when each has one."""
    return next((item for item in wanted if item != "." and not any(_covers(item, name) for name in names)), None)


class _Digested:
    """Pass an archive on to where it is kept and add up its digest and size, so neither needs it in memory."""

    def __init__(self, stream: BinaryIO) -> None:
        self.stream, self.hash, self.size = stream, hashlib.sha256(), 0

    def write(self, data: bytes) -> int:
        self.hash.update(data)
        self.size += len(data)
        return self.stream.write(data)

    def flush(self) -> None:
        self.stream.flush()


class _Read:
    """Pass a file on and add its bytes to a digest."""

    def __init__(self, stream: BinaryIO, digest: Any) -> None:
        self.stream, self.digest = stream, digest

    def read(self, size: int = -1) -> bytes:
        """Return the next bytes."""
        data = self.stream.read(size)
        self.digest.update(data)
        return data


def _archive(
    root: Path, names: list[str], modes: dict[str, int], sink: _Digested, limit: int, allowed: Collection[str]
) -> tuple[int, dict[str, str]]:
    """Write a gzipped tar of the named files, each judged again as it is read.

    Returns:
        Their total size, and those git does not track with a digest of each.

    Raises:
        JobsError: One of them cannot be sent or changed while it was read, or the total is too large.
    """
    total, loose = 0, {}
    # A fixed gzip timestamp keeps the digest of the same files the same.
    with (
        gzip.GzipFile(filename="", fileobj=sink, mode="wb", compresslevel=6, mtime=0) as packed,  # type: ignore[arg-type]
        tarfile.open(fileobj=packed, mode="w") as bundle,
    ):
        for name in names:
            path = root / name
            refused = _unsendable(root, name, modes, allowed)
            if refused:
                raise JobsError(f"{_plain(name)} {refused[0]}", refused[1])
            # The size is read from the file system first, so a huge file is refused before it is opened.
            size = path.stat().st_size
            total += size
            if total > limit:
                raise JobsError(f"the upload is above {limit // 1024 // 1024} MiB", "REFUSED=upload-size")
            with path.open("rb") as handle:
                # The very bytes that are packed: an earlier look at the file may have failed.
                if _KEY_TEXT.search(handle.read(4096)):
                    raise JobsError(f"{_plain(name)} shows how a private key starts", "REFUSED=credential")
                handle.seek(0)
                info = tarfile.TarInfo(name)
                info.size = size
                # Git knows the executable bit on every host; an untracked file falls back to this host's mode.
                executable = (modes[name] & 0o111) if name in modes else (path.stat().st_mode & 0o111)
                info.mode = 0o755 if executable else 0o644
                try:
                    # Never more than the size just checked, whatever the file grows to meanwhile.
                    if name in modes:
                        bundle.addfile(info, handle)
                        continue
                    found = hashlib.sha256(f"{info.mode}:".encode("ascii"))
                    bundle.addfile(info, _Read(handle, found))  # type: ignore[arg-type]
                    loose[_plain(name)] = found.hexdigest()[:32]
                except OSError as error:
                    raise JobsError(
                        f"{_plain(name)} could not be read whole; try again", "REFUSED=file-read"
                    ) from error
    return total, loose


def _is_git(name: str) -> bool:
    return name.casefold() == ".git"


def _is_bare(folder: str | Path) -> bool:
    """Say whether a folder is a git repository without a checkout: a ``.git`` folder under a name of its own."""
    place = os.fspath(folder)
    return os.path.isfile(os.path.join(place, "HEAD")) and all(
        os.path.isdir(os.path.join(place, name)) for name in ("objects", "refs")
    )


def _in_bare(root: Path, name: str) -> bool:
    """Say whether a file lies in a git repository without a checkout below ``root``."""
    return any(_is_bare(root / place) for place in PurePosixPath(name).parents if place.parts)


def repositories(root: Path, wanted: list[str]) -> list[str]:
    """Return the separate git repositories that scripts and ``--data`` paths lie in or hold, relative to ``root``.

    What is known of the checkout says nothing about them.

    Raises:
        JobsError: A folder cannot be read, so one could be missed.
    """
    found: set[Path] = set()
    for item in wanted:
        path = root / item
        found.update(
            place for place in (path, *path.parents) if root in place.parents and os.path.lexists(place / ".git")
        )
        if not os.path.isdir(path):
            # A path that is not there is refused when the files are packed.
            continue
        for folder, folders, names in os.walk(path, onerror=_unread):
            if Path(folder) != root and any(map(_is_git, (*folders, *names))):
                found.add(Path(folder))
            folders[:] = [name for name in folders if not _is_git(name)]
    return sorted(place.relative_to(root).as_posix() for place in found)


def holders(root: Path, paths: list[str]) -> list[str]:
    """Return the repositories of their own that hold files the project tracks below upload paths.

    Such a folder was replaced by another checkout, or became one: its files are then no longer the project's.

    Raises:
        JobsError: Git cannot list the files, so one could be missed.
    """
    wanted = [upload_path(item) for item in paths]
    # Git takes no path for all of them. Outside a checkout packing refuses the upload itself.
    if not wanted or not any(os.path.lexists(place / ".git") for place in (root, *root.parents)):
        return []
    names = _listed(root, wanted, "--cached")
    sent = (name for name in names if "." not in wanted or not name.startswith(RUNTIME_DIRS))
    # Git still lists a file that is gone from the disk, and that one is not sent.
    sent = (name for name in sent if os.path.lexists(root / name))
    places = {place for name in sent for place in PurePosixPath(name).parents if place.parts}
    return sorted(place.as_posix() for place in places if os.path.lexists(root / place / ".git"))


def holds_key(path: Path) -> bool:
    """Say whether a plain file starts with a private key; one that cannot be read is refused when it is packed."""
    try:
        # Opening a pipe, or a link to one, would wait for ever.
        if path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as handle:
            return bool(_KEY_TEXT.search(handle.read(4096)))
    except OSError:
        return False


def _unread(error: OSError, option: str = "--data") -> NoReturn:
    """Refuse what cannot be listed or looked at, so no part of an upload is missing unsaid."""
    raise JobsError(f"{_plain(str(error.filename))} cannot be read, so {option} is not whole", "REFUSED=file-read")


def _on_disk(path: Path) -> os.stat_result | None:
    """Return what is at ``path``, a link itself and not its target, or None when nothing is there.

    ``Path.exists`` and its kin answer False from Python 3.14 also for what may not be looked at, so a file in a folder
    that cannot be entered would be left out without a word.

    Raises:
        OSError: It cannot be looked at.
    """
    try:
        return os.lstat(path)
    except OSError as error:
        # What Python before 3.14 took for "not there"; the Windows codes: drive not ready, invalid name, unresolvable.
        absent = (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP)
        if error.errno in absent or getattr(error, "winerror", None) in (21, 123, 1921):
            return None
        raise


def _data_files(
    root: Path, wanted: list[str], modes: dict[str, int], allowed: Collection[str]
) -> tuple[list[str], list[str]]:
    """List the files below the paths named with ``--data``, ignored by git or not, and the ones that cannot go.

    A path named on its own that cannot be sent is refused later; inside a folder such an entry is left out and named.

    Raises:
        JobsError: A path is absent, is the checkout itself, cannot be read whole or holds too many files.
    """
    found: list[str] = []
    skipped: list[str] = []
    for item in wanted:
        path = root / item
        inside = [place for place in (path, *path.parents) if root in place.parents]
        if item == "." or any(map(_is_git, PurePosixPath(item).parts)) or any(map(_is_bare, inside)):
            raise JobsError(
                "--data names one file or folder inside the checkout, not all of it and no .git folder, whatever its name",
                "REFUSED=file-path",
            )
        there = _on_disk(path)
        if there is None:
            raise JobsError(f"{_plain(item)} does not exist, so it is not uploaded", "REFUSED=file-path")
        if not stat.S_ISDIR(there.st_mode):
            found.append(item)
            continue
        for folder, folders, files in os.walk(path, onerror=_unread):
            if _is_bare(folder):
                skipped.append(Path(folder).relative_to(root).as_posix())
                folders[:] = []
                continue
            links = [name for name in folders if os.path.islink(os.path.join(folder, name))]
            skipped += [(Path(folder) / name).relative_to(root).as_posix() for name in folders if _is_git(name)]
            folders[:] = sorted(name for name in folders if name not in links and not _is_git(name))
            for name in sorted([*files, *links]):
                entry = (Path(folder) / name).relative_to(root).as_posix()
                left = _is_git(name) or _unsendable(root, entry, modes, allowed)
                (skipped if left else found).append(entry)
            if len(found) + len(skipped) > MAX_DATA_FILES:
                raise JobsError(
                    f"--data holds more than {MAX_DATA_FILES} files; pack them first", "REFUSED=upload-size"
                )
    return found, skipped


def pack(
    root: Path,
    paths: list[str],
    include_untracked: bool = False,
    data: list[str] | None = None,
    into: Path | None = None,
    limit: int = MAX_UPLOAD_BYTES,
    allow: list[str] | None = None,
) -> Upload:
    """Archive the files git tracks under ``paths``, as they are on disk now.

    With ``include_untracked`` the files git does not track and does not ignore go too. Either way ``untracked`` names
    them, so the approval question can say what was sent or left behind.

    Args:
        root: The checkout.
        paths: Files and folders of it, or ``.`` for all of it.
        include_untracked: Also send files git does not track yet.
        data: Files and folders sent whether or not git ignores them; credential files never are.
        into: File the archive is written to; None keeps it in memory.
        limit: Largest total size of the files.
        allow: Files sent although they have a credential name, on the user's word that they hold none.

    Raises:
        JobsError: Nothing is listed, a named file cannot be sent, or the total is too large. In a whole-checkout
            upload an entry that cannot be sent is left out and named instead.
    """
    allowed = _allowed(allow or [])
    names, modes, untracked, skipped = _tracked(root, paths, include_untracked, allowed) if paths else ([], {}, (), [])
    if data:
        wanted = [upload_path(item) for item in data]
        # Outside a git checkout nothing is tracked. Inside one git alone tells a recorded link from a text file.
        with contextlib.suppress(JobsError):
            modes = {**modes, **_modes(root, wanted)}
        try:
            extra, left = _data_files(root, wanted, modes, allowed)
        except OSError as error:
            _unread(error)
        names = sorted({*names, *extra})
        skipped = sorted({*skipped, *left} - set(names))
        named_too = set(map(_plain, extra))
        untracked = tuple(name for name in untracked if name not in named_too)
    if not names and skipped and not untracked:
        secret = any(is_credential(name) or holds_key(root / name) for name in skipped)
        raise JobsError(
            f"nothing is left to send: {named([_plain(name) for name in skipped], 3)} cannot go",
            f"REFUSED={'credential' if secret else 'file-type'}",
        )
    if not names:
        hint = "; files not added to git need --include-untracked" if untracked else ""
        raise JobsError(f"--upload matched no file to send; ignored files are only sent when --data names them{hint}")
    absent = sorted(allowed - set(names))
    if absent:
        raise _not_sent(root, absent[0], untracked)
    with contextlib.ExitStack() as stack:
        stream = io.BytesIO() if into is None else stack.enter_context(into.open("wb"))
        sink = _Digested(stream)
        total, loose = _archive(root, names, modes, sink, limit, allowed)
        kept = stream.getvalue() if isinstance(stream, io.BytesIO) else b""
    shown = tuple(_plain(name) for name in skipped)
    sent = tuple(_plain(name) for name in names)
    return Upload(kept, sent, total, untracked, shown, sink.hash.hexdigest(), sink.size, loose)


def _not_sent(root: Path, name: str, untracked: Collection[str]) -> JobsError:
    """Say why a file named with ``--allow-file`` is not among those that go."""
    shown = f"--allow-file {_plain(name)}"
    if holds_key(root / name):
        return JobsError(f"{shown} starts with a private key and is never sent", "REFUSED=credential")
    if _plain(name) in untracked:
        return JobsError(f"{shown} is not in git yet; add it or use --include-untracked", "REFUSED=file-path")
    return JobsError(f"{shown} is not among the files to send", "REFUSED=file-path")


def _allowed(paths: list[str]) -> frozenset[str]:
    """Return the files named with ``--allow-file``, refusing one whose name only a credential has.

    Raises:
        JobsError: One of them can never be sent, or needs no such word.
    """
    names = [relative_path(item) for item in paths]
    for name in names:
        if not may_be_allowed(name):
            why = "has the name of a sign-in and is never sent" if is_credential(name) else "needs no --allow-file"
            raise JobsError(f"{_plain(name)} {why}", "REFUSED=credential")
    return frozenset(names)


def _tracked(
    root: Path, paths: list[str], include_untracked: bool, allowed: Collection[str]
) -> tuple[list[str], dict[str, int], tuple[str, ...], list[str]]:
    """Return what git lists under ``paths``: the names to send, their modes, the untracked and the unsendable ones."""
    wanted = [upload_path(item) for item in paths]
    listed = _listed(root, wanted)
    try:
        names = [name for name in listed if _on_disk(root / name)]
    except OSError as error:
        _unread(error, "--upload")
    modes = _modes(root, wanted)
    skipped: list[str] = []
    if "." in wanted:
        names = [name for name in names if not name.startswith(RUNTIME_DIRS)]
        # One link, submodule or credential file must not refuse the whole checkout; a path asked for by name does.
        named = [item for item in wanted if item != "."]
        skipped = [
            name
            for name in names
            if _unsendable(root, name, modes, allowed) and not any(_covers(item, name) for item in named)
        ]
        names = [name for name in names if name not in skipped]
    # A path asked for by name that nothing matches would run the job without a file the user named.
    absent = _unmatched(wanted, names)
    if absent is not None:
        raise JobsError(
            f"{_plain(absent)} matches no file git tracks or lists; it is ignored, absent or in a runtime folder, "
            "so it is not uploaded; --data sends a path that git ignores",
            "REFUSED=file-path",
        )
    # Inside a folder such a file is left out and named, as one page with an example key must not refuse a project.
    left = [name for name in names if _in_bare(root, name) or (name not in wanted and holds_key(root / name))]
    if left:
        skipped, names = [*skipped, *left], [name for name in names if name not in set(left)]
    fresh = set(_listed(root, wanted, "--others"))
    untracked = tuple(_plain(name) for name in names if name in fresh)
    if not include_untracked:
        names = [name for name in names if name not in fresh]
        # A path named on its own that holds only files git does not track would otherwise vanish from the upload.
        absent = _unmatched(wanted, [*names, *left])
        if absent is not None:
            raise JobsError(
                f"{_plain(absent)} holds only files git does not track; add them to git or use --include-untracked",
                "REFUSED=file-path",
            )
    return names, modes, untracked, skipped


def named(shown: list[str], limit: int = 10) -> str:
    """List names that came from a job, each quoted and cut short, as many as ``limit`` and the count of the rest.

    Examples:
        >>> named(["a", "b"], limit=1)
        '"a" and 1 more'
    """
    names = [_quoted(item, 60) for item in shown[:limit]]
    more = len(shown) - len(names)
    return ", ".join(names) + (f" and {more} more" if more else "")


def _quoted(item: str, width: int) -> str:
    """Quote a name, cut to ``width`` characters with a mark when it was longer."""
    short = _cut(item, width)
    return quote(short) + ("…" if len(short) < len(item) else "")


@dataclass
class _Link:
    """A link the machine did not send, as its lines name it."""

    #: Whether what it leads to was sent (``here``) or not (``away``), and how many links that holds for.
    kind: str
    count: int
    name: str
    #: What it leads to; empty when the machine does not say.
    target: str = ""

    def shown(self) -> str:
        """Name the link and what it leads to, the target whole: it is the path the user has to ask for.

        Examples:
            >>> _Link("away", 1, "out/last.pt", "run3/m.pt").shown()
            '"out/last.pt" -> "run3/m.pt"'
        """
        link = _quoted(_plain(self.name), 60)
        return f"{link} -> {quote(_plain(self.target[:MAX_PATH]))}" if self.target else link


def _links(logs: str, owner: str) -> list[_Link]:
    """Read the links a machine named; ``owner`` is the job's name as a pattern.

    What a link leads to comes in parts, on the lines after its name. A machine that an earlier version started prints
    both on one line, with an arrow between them.

    Examples:
        >>> text = "AIRIG_RESULT_LINK away 1 a -> b j\\nAIRIG_RESULT_LINK_TO /mnt/ j\\nAIRIG_RESULT_LINK_TO m.pt j\\n"
        >>> [(link.name, link.target) for link in _links(text, "j")]
        [('a -> b', '/mnt/m.pt')]
        >>> [(link.name, link.target) for link in _links("AIRIG_RESULT_LINK away 1 a -> b j\\n", "j")]
        [('a', 'b')]
    """
    links: list[_Link] = []
    line = rf"^(?:{RESULT_LINK} (here|away) (\d{{1,6}}) (.+?)|{RESULT_LINK_TO} (.+?)) {owner}\s*$"
    for kind, count, name, part in re.findall(line, logs, re.M):
        if kind:
            links.append(_Link(kind, int(count), name))
        elif links:
            links[-1].target += part
    for link in links:
        if not link.target:
            link.name, _, link.target = link.name.partition(" -> ")
    return links


def _link_notes(logs: str, owner: str) -> list[str]:
    """Say which links were not sent, by whether what they lead to was."""
    found, links = [], _links(logs, owner)
    for kind, says in (
        ("here", "links in the results were not sent, what they lead to was"),
        ("away", "links to bring back were not sent, nor was what they lead to: ask for that path itself"),
    ):
        told = [link for link in links if link.kind == kind]
        if told:
            more = told[0].count - len(told)
            found.append(
                f"WARN={told[0].count} {says}; the names are data only: {', '.join(link.shown() for link in told)}"
                + (f" and {more} more" if more > 0 else "")
            )
    return found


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
    """Say what the machine held back or could not do; whatever its lines hold, nothing beside them is lost."""
    try:
        return _notes(logs, job)
    except Exception:
        return ["WARN=what the machine said about its results could not be read"]


def _notes(logs: str, job: str) -> list[str]:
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
    found += _link_notes(logs, owner)
    old = re.findall(rf"^{RESULT_OLD} (\d{{1,6}}|\?) (.+?) {owner}\s*$", logs, re.M)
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
    stopped = re.search(rf"^{TRANSFER_FAILED} ([a-z-]+) {owner}\s*$", logs, re.M)
    if stopped:
        why = _NOT_RECEIVED.get(stopped[1], "the machine could not take the files")
        found.append(f"WARN={why}, so the job did not run")
    elif re.search(rf"^{SUPERVISOR_FAILED} {owner}\s*$", logs, re.M):
        found.append("WARN=the program that runs the job failed on the machine; read the log, the job may not have run")
    return found


def whole(lines: list[str]) -> bool:
    """Say whether a report names no result file that was asked for and is not here.

    Examples:
        >>> whole(["RESULT=done", "EXIT=0", "FILES=/r"]), whole(["EXIT=0", "FETCH=missing"])
        (True, False)
    """
    lost = r"FETCH=|WARN=\d+ (?:paths to bring back|result entries holding|links to bring back)"
    return not any(re.match(lost, line) for line in lines)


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
    kept, at = [], _cut_archive(logs, job)
    if at:
        kept.append("[result files]\n")
    # A machine kept warm sends one archive per experiment, each under the job's name and a number.
    for frame in sorted(_frames(logs, job, numbered=True), key=lambda frame: frame.start):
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


def _too_large() -> JobsError:
    return JobsError("the result unpacks to more than the limit", "FETCH=damaged")


#: More digits in a row than any size, time or usual file name has.
_DIGITS = re.compile(rb"[0-9]{256}")


class _Headers:
    """The unpacked bytes of an archive for a reader that only wants its headers, which a hostile one can make huge.

    ``tarfile`` takes an extended header into memory in one read, before it returns any entry.
    """

    def __init__(self, stream: BinaryIO) -> None:
        self.stream, self.read_bytes = stream, 0
        #: Bytes read since the last entry was returned: several headers can stand before one.
        self.entry = 0
        self.seek, self.tell, self.close = stream.seek, stream.tell, stream.close

    def read(self, size: int = -1) -> bytes:
        """Return the next bytes, refusing one header or a sum of them that no real archive has."""
        self.read_bytes += max(size, 0)
        self.entry += max(size, 0)
        if not 0 <= size <= MAX_HEADER or self.entry > 2 * MAX_HEADER or self.read_bytes > MAX_HEADER_BYTES:
            raise _too_large()
        data = self.stream.read(size)
        # An older Python searches a header in a time that grows with the square of such a run, holding every thread.
        if _DIGITS.search(data):
            raise _too_large()
        return data


def _entries(bundle: tarfile.TarFile, limit: int, headers: _Headers | None = None) -> Iterator[tarfile.TarInfo]:
    """Yield the entries of an archive, refusing one that no machine of this plugin writes.

    ``tarfile`` keeps every entry, and gives each a copy of all fields of the archive's global headers: a small archive
    could fill the memory with them. A sparse entry names a size of its own choice, a negative one too.
    """
    count = total = at = 0
    while (member := bundle.next()) is not None:
        bundle.members.clear()
        if headers is not None:
            headers.entry = 0
        count += 1
        total += member.size if member.isfile() else 0
        odd = bundle.pax_headers or len(member.pax_headers) > MAX_FIELDS or member.issparse() or member.size < 0
        odd = odd or len(member.name) > MAX_PATH or len(re.findall(r"[/\\]", member.name)) > MAX_DEPTH
        # Looked at before the next header is sought, which unpacks everything up to it.
        if odd or total > limit or not at < bundle.offset <= limit + MAX_HEADER_BYTES or count > MAX_MEMBERS:
            raise _too_large()
        at = bundle.offset
        yield member


def _measured(opened: Callable[[], BinaryIO], limit: int) -> list[str]:
    """Read an archive through once, so nothing is written of one that is damaged or too large.

    Memory and time stay bounded whatever the archive holds: it comes from a machine of somebody else.

    Returns:
        The names of entries that are neither a plain file nor a folder.
    """
    with opened() as stream:
        headers = _Headers(stream)
        with tarfile.open(fileobj=headers, mode="r:") as bundle:  # type: ignore[call-overload]
            return [
                member.name[:MAX_NAME]
                for member in _entries(bundle, limit, headers)
                if not member.isdir() and not member.isfile()
            ]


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
        >>> _host_loads("out/HEAD"), _host_loads("out/head/weights.pt")
        (True, False)
    """
    shown = ""
    for part in PurePosixPath(name).parts:
        shown = "".join(char for char in part if unicodedata.category(char) != "Cf")
        shown = unicodedata.normalize("NFKC", shown).casefold().rstrip(" .")
        if shown in _HOST_NAMES:
            return True
    # Git takes any folder for a repository, and runs what its settings name, only when it holds a file of this name.
    return shown == "head"


def _requested(name: str, wanted: list[str] | None) -> bool:
    """Say whether a result file is, or lies below, one of the paths the user asked to bring back.

    Examples:
        >>> _requested("out/a", ["./out/"]), _requested("out2/a", ["out"]), _requested("a", None)
        (True, False, True)
    """
    if wanted is None:
        return True
    parts = PurePosixPath(name).parts
    for raw in wanted:
        # A path that could not have been asked for matches nothing; the files are then named as left in the archive.
        with contextlib.suppress(JobsError):
            root = PurePosixPath(relative_path(raw)).parts
            if parts[: len(root)] == root:
                return True
    return False


#: What a full disk or a used-up quota answers.
_NO_ROOM = tuple(getattr(errno, name) for name in ("ENOSPC", "EDQUOT") if hasattr(errno, name))


def _write(folder: Path, name: str, data: BinaryIO, placed: set[tuple[int, int]]) -> bool:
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
        target.parent.mkdir(parents=True, exist_ok=True)
        with part.open("xb") as handle:
            shutil.copyfileobj(data, handle, 1024 * 1024)
        if os.path.lexists(target):
            # Someone else's file is left alone; the same content is what an unpacking that was cut short wrote.
            found = target.lstat()
            if not (stat.S_ISREG(found.st_mode) and filecmp.cmp(target, part, shallow=False)):
                return False
            own = (found.st_dev, found.st_ino) not in placed
            placed.add((found.st_dev, found.st_ino))
            return own
        os.replace(part, target)
        found = target.lstat()
        placed.add((found.st_dev, found.st_ino))
    except (OSError, ValueError) as error:
        # No room is no fault of this file: the others would be lost one by one with it.
        if getattr(error, "errno", None) in _NO_ROOM:
            raise
        return False
    finally:
        with contextlib.suppress(OSError, ValueError):
            part.unlink(missing_ok=True)
    return True


def archive_path(folder: Path) -> Path:
    """Return where the result archive of a result folder is kept."""
    return folder.with_name(f"{folder.name}.tgz")


def _extracted(
    opened: Callable[[], BinaryIO], folder: Path, os_name: str, wanted: list[str] | None, limit: int
) -> tuple[list[str], list[str]]:
    """Write an archive's plain files under ``folder`` one by one and return the names written and left out."""
    refused = _measured(opened, limit)
    written: list[str] = []
    placed: set[tuple[int, int]] = set()
    with opened() as stream, tarfile.open(fileobj=stream, mode="r:") as bundle:
        for member in _entries(bundle, limit):
            if not member.isfile():
                continue
            name = _member_path(member.name, os_name)
            if name is None or name in written or not _requested(name, wanted) or _host_loads(name):
                refused.append(member.name[:MAX_NAME])
            elif _write(folder, name, bundle.extractfile(member), placed):  # type: ignore[arg-type]
                written.append(name)
            else:
                refused.append(member.name[:MAX_NAME])
    return written, [_plain(name) for name in refused]


def _none_sent(logs: str, job: str, copied: bool) -> JobsError:
    """Return why a job's output announces no result archive."""
    if re.search(rf"^{RESULT_FAILED} \S+ {re.escape(job)}\s*$", logs, re.M):
        return JobsError("the machine could not pack the result", "FETCH=failed")
    skipped = re.search(
        rf"^{RESULT_SKIPPED} (\d{{1,20}}) (\d{{1,20}}) (count|raw|packed) {re.escape(job)}\s*$", logs, re.M
    )
    if skipped:
        total, limit, why = skipped.groups()
        says = {
            # The machine stops looking one entry past its limit, so its number is no count.
            "count": f"the result holds more than {limit} files and folders, the most this machine packs",
            "raw": f"the result files total {total} bytes, above the {limit} bytes this machine reads",
            "packed": f"the result files total {total} bytes; this machine sends back at most {limit} bytes compressed",
        }
        return JobsError(says[why], "FETCH=too-large")
    lost = "the result files were not copied back before the machine was removed"
    return JobsError(lost if copied else "the output carries no whole result archive", "FETCH=missing")


def _sent(logs: str, job: str) -> bytes | None:
    """Return the archive a job printed whole, or None."""
    whole = [frame for frame in _frames(logs, job) if frame.sha]
    if not whole:
        return None
    payload = base64.b64decode("".join(logs[whole[-1].body : whole[-1].body_end].split()), validate=True)
    if hashlib.sha256(payload).hexdigest() != whole[-1].sha:
        raise ValueError("it does not match its digest")
    return payload


def unpack(
    logs: str,
    folder: Path,
    job: str,
    os_name: str = os.name,
    wanted: list[str] | None = None,
    arrived: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Write the result files of a job under ``folder``; doing it again goes on where it was cut short.

    The archive is kept beside the folder first, so a file that cannot be written here is not lost with the machine. The
    names come from a rented machine: a file outside the paths that were asked for, or one an agent host would load as
    instructions, is left in the archive.

    Args:
        logs: The job's whole output, which carries the archive unless it was copied.
        folder: Where the files go.
        job: The job's name, which its result frame carries.
        os_name: The system whose file name rules apply.
        wanted: The paths the user asked to bring back; None when they are not known, which allows every path. A host
            instruction name is held back even when it was asked for.
        arrived: Where a copied archive lies, its digest checked, or lay before it was moved beside the folder.

    Returns:
        The names written and the names left in the archive.

    Raises:
        Unwritten: The archive is whole, and this disk did not take it or its files.
        Unreadable: It is damaged.
        JobsError: None came, with ``FETCH=missing|too-large|failed``.
    """
    kept = archive_path(folder)
    try:
        payload = None if arrived else _sent(logs, job)
        folder.parent.mkdir(parents=True, exist_ok=True)
        # Another reader of the same job may have moved it already; the files it wrote are found again below.
        if arrived is not None and arrived.is_file():
            set_beside(arrived, kept)
        elif payload is not None:
            set_beside(payload, kept)
        elif not kept.is_file():
            raise _none_sent(logs, job, copied=arrived is not None)
        limit = MAX_UNPACKED_BYTES if arrived is None else MAX_LARGE_BYTES
        return _extracted(lambda: gzip.open(kept), folder, os_name, wanted, limit)
    except (tarfile.TarError, zlib.error, gzip.BadGzipFile, EOFError, ValueError, RecursionError) as error:
        raise Unreadable(f"the result archive is unreadable: {error}", "FETCH=damaged") from error
    except OSError as error:
        whole = next((place for place in (arrived, kept) if place is not None and os.path.isfile(place)), None)
        raise unwritten(error, whole, kept=whole == kept) from error


def unwritten(error: Exception, whole: Path | None, kept: bool) -> Unwritten:
    """Return the report of results that arrived whole and that this disk did not take.

    ``whole`` is where their archive lies, and ``kept`` says whether that is a place that keeps it.
    """
    then = "; mend that, such as a full disk, then run `jobs-runner wait` for this job again" if whole else ""
    # The state folder keeps nothing for long.
    then += " within a week" if whole and not kept else ""
    lines = ("FETCH=not-written", *([f"ARCHIVE={whole}"] if whole else []))
    return Unwritten(f"the results arrived whole but could not be written here ({error}){then}", *lines)


def set_beside(archive: Path | bytes, kept: Path) -> None:
    """Put an archive beside the result folder, where it only ever stands whole.

    Another reader of the same job may do the same at the same time; whoever comes second uses what is there.
    """
    part = kept.with_name(f".{kept.name}.{secrets.token_hex(8)}.part")
    try:
        if isinstance(archive, bytes):
            part.write_bytes(archive)
            os.replace(part, kept)
            return
        try:
            os.replace(archive, kept)
        except OSError:
            # The state folder can lie on another disk than the project.
            shutil.copyfile(archive, part)
            os.replace(part, kept)
            with contextlib.suppress(OSError):
                archive.unlink(missing_ok=True)
    except OSError:
        if not kept.is_file():
            raise
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
