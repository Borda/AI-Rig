"""Pinned values and limits every other module reads."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from enum import Enum, IntEnum
from pathlib import Path, PurePosixPath

#: Shipped file holding the CLI pin and the endpoint pattern. The ``SessionEnd`` hook (``hooks/colab-orphans.js``)
#: reads the same file, so the helper and the hook can never print different commands.
CLI_PIN_FILE = Path(__file__).resolve().with_name("cli-pin.json")


def _load_cli_pin(path: Path) -> tuple[tuple[str, ...], str]:
    """Read the CLI argv and the endpoint pattern from the shipped pin file.

    Args:
        path: The pin file, a JSON object with ``cli`` (list of non-empty strings) and ``endpoint`` (a regex).

    Returns:
        The argv prefix and the unanchored endpoint pattern.

    Raises:
        RuntimeError: When the file is missing or malformed; the plugin install is broken and nothing may run.

    Examples:
        >>> _load_cli_pin(CLI_PIN_FILE)[0][-1]
        'colab'
    """
    try:
        pin = json.loads(path.read_text(encoding="utf-8"))
        cli, endpoint = pin["cli"], pin["endpoint"]
        if not (isinstance(cli, list) and cli and all(isinstance(part, str) and part for part in cli)):
            raise ValueError("cli must be a non-empty list of non-empty strings")
        if not isinstance(endpoint, str):
            raise ValueError("endpoint must be a string")
        re.compile(endpoint)
    except (OSError, ValueError, KeyError, TypeError, re.error) as error:
        raise RuntimeError(f"colab-session install is broken: unreadable CLI pin {path}: {error}; reinstall") from error
    return tuple(cli), endpoint


#: Fixed invocation of the Colab CLI; the date and version pins keep every machine on the same build.
CLI_PREFIX, ENDPOINT_PATTERN = _load_cli_pin(CLI_PIN_FILE)


#: The same invocation as one shell command, printed in guidance and stop commands.
CLI_COMMAND = " ".join(CLI_PREFIX)


#: An endpoint as the CLI lists it; only text matching it in full (``fullmatch``) may enter a printed command.
ENDPOINT = re.compile(ENDPOINT_PATTERN)


#: Version of every record this helper writes or reads, except the request file.
SCHEMA = 1
#: Version of the request file, which holds the command text and upload mode the question shows.
REQUEST_SCHEMA = 3


#: Accelerators the CLI accepts with ``--gpu``; policy-sibling copies live in the skills that name hardware and in
#: the research plugin's ``bin/colab_call.py`` (``_HARDWARE``), whose test compares it with these two lists.
GPU_TYPES = ("T4", "L4", "G4", "H100", "A100")


#: Accelerators the CLI accepts with ``--tpu``.
TPU_TYPES = ("v5e1", "v6e1")


#: The machine ``new`` allocates with neither ``--gpu`` nor ``--tpu``; ``sessions`` lists it as ``Hardware: CPU``.
CPU_TYPE = "cpu"


#: Token suffix that asks for the High-RAM machine shape (``new --high-mem``, which needs Colab Pro or Pro+).
HIGHRAM_SUFFIX = "+highram"


#: Types that take ``+highram``; the CLI ignores ``--high-mem`` for L4 and the TPUs, which offer one shape only.
HIGHRAM_TYPES = ("cpu", "T4", "G4", "H100", "A100")


#: Shape ``sessions`` lists for a High-RAM runtime (the other one is ``Standard``).
HIGHRAM_SHAPE = "High-RAM"


#: Every accepted hardware token, as help and refusal texts name them.
HW_ACCEPTED = (
    f"{', '.join((*GPU_TYPES, *TPU_TYPES, CPU_TYPE))}, or {', '.join(HIGHRAM_TYPES)} followed by {HIGHRAM_SUFFIX}"
)


#: Hardware used when a need names no type.
DEFAULT_HW = {"gpu": "T4", "tpu": "v5e1", "cpu": CPU_TYPE}


#: Every compute route a flag or a program's ``compute`` key may name.
COMPUTE_ROUTES = ("local", "docker", "colab")


#: Header and options of the approval question; the lead asks exactly these.
QUESTION_HEADER = "colab-run"


#: Claude Code options: one request, every later request of this session that fits the grant, or none.
QUESTION_OPTIONS = ("Approve once", "Approve agent session", "Decline")


#: Codex has no session grant, so its question keeps two options.
CODEX_QUESTION_OPTIONS = ("Approve", "Decline")


#: The answers that approve the request they answer; only the second also covers later requests.
ANSWER_ONCE, ANSWER_SESSION = QUESTION_OPTIONS[:2]


def in_codex(environ: Mapping[str, str]) -> bool:
    """Return whether this call runs in a Codex thread; a Claude session id wins when both hosts left one.

    Examples:
        >>> in_codex({"CODEX_THREAD_ID": "t"}), in_codex({"CODEX_THREAD_ID": "t", "CLAUDE_CODE_SESSION_ID": "s"})
        (True, False)
    """
    return bool(environ.get("CODEX_THREAD_ID")) and not environ.get("CLAUDE_CODE_SESSION_ID")


def question_options(codex: bool) -> tuple[str, ...]:
    """Return the approval options of the asking host.

    Examples:
        >>> question_options(False)[1], question_options(True)
        ('Approve agent session', ('Approve', 'Decline'))
    """
    return CODEX_QUESTION_OPTIONS if codex else QUESTION_OPTIONS


QUESTION_CAP = 1500


LIST_SHOWN = 5


NAME_SHOWN = 40


#: Largest archive proven to upload through the CLI (bytes); 100 MB failed with HTTP 500.
SIZE_CAP = 20 * 1024 * 1024


#: Raw bytes one pack may read in total (commit, working tree and includes together) before the archive is built;
#: protects memory on very large or highly compressible inputs.
RAW_GUARD = 8 * SIZE_CAP


#: Exit status of the deploy cell when the uploaded VM runner does not match the helper's copy.
RUNNER_MISMATCH_EXIT = 13


#: Longest single remote step and longest block of repeated metric runs (seconds). A notebook job is not held to it:
#: it runs until done, within the approved runtime minutes.
STEP_CAP_S = 480


#: Folder of the deployed tree the runner writes executed notebooks to; the runner holds the same name.
NOTEBOOK_OUT_DIR = "colab-executed"
#: Seconds between two looks at a running notebook within one call, and the time a call keeps for a last look.
NOTEBOOK_POLL_S, NOTEBOOK_ROOM_S = 30, 120
#: Largest executed notebook taken from the runtime. The runner keeps every copy a little below it, so none is ever cut.
NOTEBOOK_CAP = 100 * 1024 * 1024
#: Seconds of the approved runtime kept back after a notebook, so its copy and the ``--fetch`` files still come back
#: when it ran up to its limit; never more than a quarter of the approval.
NOTEBOOK_RESERVE_S = 600
#: Seconds without a new beat of the VM runner after which a notebook job counts as ended; it beats every 30 s.
NOTEBOOK_SILENT_S = 180


#: Owner written before ``new`` and replaced once it has answered, so a start cut short or a later write that fails
#: leaves no account that could read the runtime as gone.
UNRECORDED_OWNER = "unrecorded"
#: Owner recorded for an allocation whose sign-in changed while it was made.
UNKNOWN_OWNER = "unknown"
#: Owners no listing speaks for until one names the allocation. Account hashes are hexadecimal, so none equals them.
UNOWNED = (UNRECORDED_OWNER, UNKNOWN_OWNER)

#: Fewest seconds of approved runtime worth submitting a run for.
MIN_RUN_S = 30
#: Seconds of approved runtime kept back as a margin for staging a job and ending its runs.
STAGING_RESERVE_S = 20


#: Largest downloaded log kept whole (bytes); a larger one keeps head and tail.
LOG_CAP = 10 * 1024 * 1024
#: Largest listed output that comes back whole, such as trained weights; a larger one arrives as a log does.
FETCH_CAP = 2 * 1024 * 1024 * 1024
#: Size of the parts an output travels in: the CLI holds a whole transfer in memory and restarts a broken one, and
#: moving 20 MB at once is proven. A part that arrived is kept, so a later call goes on after it.
FETCH_PART = 16 * 1024 * 1024
#: Longest the cell that copies outputs and executed notebooks on the runtime may take; it handles each file once.
FETCH_CELL_S = 480


SHORT_TIMEOUT_S = 60


TRANSFER_TIMEOUT_S = 300


EXEC_MARGIN_S = 60


CELL_LIMIT_S = 120


LOCAL_PROBE_TIMEOUT_S = 30


GIT_TIMEOUT_S = 120


#: Environment for ``new``: no CLI-side retry, and a request timeout below the 300 s local limit.
NEW_ENV = {"COLAB_CLI_ASSIGN_RETRIES": "0", "COLAB_CLI_REQUEST_TIMEOUT": "240"}


RETRY_DELAYS_S = (5, 10, 20)


WAIT_STEPS_S = (30, 60, 120)


#: Seconds one helper call may run (the Bash call hosting it is killed at 600 s): an ``up`` wait ends with exit 3 and
#: saved state around this point, and every Colab CLI call has a local time limit within it.
CALL_BUDGET_S = 540


#: Time a call must still have when ``new`` starts: ``new``'s own limit plus the listing that has to follow it.
NEW_RESERVE_S = TRANSFER_TIMEOUT_S + SHORT_TIMEOUT_S


#: Shortest time limit a bounded CLI call is started with; with less time left in the call it is not started at all.
CALL_FLOOR_S = 5


#: A counting listing needs usage, sessions and usage. Keep room for it after a stop attempt.
LISTING_FLOOR_S = 3 * CALL_FLOOR_S


#: An unresolved allocation intent closes only after a counting listing this long after it shows nothing.
INTENT_SETTLE_S = 600


#: Deadline of a deploy cell's lease (seconds from its start): past it, with no barrier cell settling it, the hung rule.
SYNC_BUDGET_S = 600


#: Pause between two tries to save a finished job's result whose logs are not all there yet, before an owed stop.
SAVE_POLL_S = 15


HEARTBEAT_S = 30


CONSUMED_KEPT = 200


VM_ROOT = PurePosixPath("/content/airig")


VM_RUNNER = VM_ROOT / "colab_vm_runner.py"


GRANTED_SCOPES = "cloud-platform and drive.file"


HISTORY_DIR = "~/.config/colab-cli/history/"


_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}")

#: Folder names under ``.temp/colab/`` the helper keeps for itself (case-folded): a run directory of that name would put
#: the run's files among the allocation records, where every file reads as an unreleased allocation.
RESERVED_RUN_IDS = frozenset({"registry"})


_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")


_SECRET_NAMES = (".env*", "*.pem", "*credential*", "*secret*")


_LFS_POINTER = b"version https://git-lfs.github.com/spec/v1"


_GIT_STEER = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_COMMON_DIR", "GIT_NAMESPACE"}
)


#: Bidirectional marks, embeddings, overrides and isolates (named by code point so the source holds none).
_BIDI = frozenset(
    chr(code)
    for code in (0x061C, 0x200E, 0x200F, 0x202A, 0x202B, 0x202C, 0x202D, 0x202E, 0x2066, 0x2067, 0x2068, 0x2069)
)


_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs", "Zl", "Zp"})


_SESSION_LINE = re.compile(
    rf"^\[(?P<name>[^\r\n]*?)\] (?P<endpoint>{ENDPOINT_PATTERN}) \| Hardware: (?P<hw>[A-Za-z0-9]+)"
    r"(?: \| Shape: (?P<shape>[A-Za-z0-9][A-Za-z0-9._ -]*))?"
    r"(?: \| Variant: (?P<variant>[A-Za-z0-9][A-Za-z0-9._ -]*))?$"
)


#: What ``sessions`` prints when the server lists no assignment.
_NO_SESSIONS = "[colab] No active sessions found on server."


_BALANCE = re.compile(r"^Current balance: (-?\d+(?:\.\d+)?) compute units\s*$", re.MULTILINE)


_ACTIVE = re.compile(r"^Active assignments: (\d+)\s*$", re.MULTILINE)


_EMAIL = re.compile(r"^Email:\s+(\S+@\S+)\s*$", re.MULTILINE)


_RATE = re.compile(r"^Usage rate: (-?\d+(?:\.\d+)?)/hr\s*$", re.MULTILINE)


_AUTH_SIGNAL = re.compile(
    r"^(?:To authorize colab-cli, visit this URL|No valid default credentials found)"
    r"|\bResponse: (?:401|403)\b"
    r"|Failed to issue request \S+ \S+: (?:Unauthorized|Forbidden)\b",
    re.MULTILINE,
)


_REFRESH_TRANSPORT = re.compile(
    r"Failed to refresh token: .*(?:Connection|Max retries exceeded|timed out|Temporary failure|"
    r"Name or service not known|NameResolution|RemoteDisconnected|SSLError|TransportError|Network is unreachable)",
    re.MULTILINE,
)


_LOG_LINE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d+ - \S+ - (?:DEBUG|INFO) - ")


_SECRET_PATTERNS = (
    (re.compile(r"(colab-runtime-proxy-token['\"]?\s*[=:]\s*['\"]?)[^&\s'\",}]+"), r"\1<redacted>"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1<redacted>"),
    (re.compile(r"((?:access|refresh|id)_token['\"]?\s*[=:]\s*['\"]?)[^&\s'\",}]+"), r"\1<redacted>"),
    (re.compile(r"ya29\.[A-Za-z0-9._-]+"), "<redacted>"),
)


_REQUEST_FILE = re.compile(r"request-(\d+)\.json")


_ABSENT = "Download failed: File or directory not found"
#: What the pinned CLI prints instead when a folder is there.
_IS_FOLDER = "Download failed: Cannot download a directory"


#: Files this helper and its ``SessionEnd`` orphan hook write under ``.temp/colab/`` (records, their atomic-write
#: temporaries, the runtime leases, the run lock and its holder name, the logs, fetch, cells and staging trees of a run,
#: and the hook's session-end and Codex turn-end warning markers). These are local-only and exempt from the
#: untracked-file refusal.
_HELPER_ARTIFACT = re.compile(
    r"\.temp/colab/(?:registry(?:/.*)?|orphans-warned-[^/]+"
    rf"|{_RUN_ID.pattern}/(?:(?:logs|fetch|cells|staging)(?:/.*)?"
    r"|env-key|\.?(?:owner\.json|request-\d+(?:-lists)?\.json|question-\d+\.txt"
    r"|runtime\.lock|call\.(?:lock|holder))"
    r"(?:\.[0-9a-f]{32}\.tmp)?))",
    re.IGNORECASE | re.ASCII | re.DOTALL,
)


#: Whether ``os.open`` takes ``dir_fd`` here (POSIX), so each path component is opened relative to its parent.
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


_O_BINARY = getattr(os, "O_BINARY", 0)


_OPEN_BENEATH = (
    bool(_O_DIRECTORY and _O_NOFOLLOW) and {os.open, os.mkdir, os.rename, os.stat, os.unlink} <= os.supports_dir_fd
)


#: Flags of an intermediate directory and of the final file in a component-by-component open; ``O_NONBLOCK`` keeps a
#: FIFO planted at a packed path from blocking the open (it is then refused as not a regular file).
_DIR_FLAGS = os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW


_FILE_FLAGS = os.O_RDONLY | _O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | _O_BINARY


class Exit(IntEnum):
    """Process exit codes every caller branches on."""

    OK = 0
    ERROR = 1
    RUNNING = 3
    INFRA = 4
    REFUSED = 5


class Fail(str, Enum):
    """Infrastructure failure classes, printed as ``COLAB_FAIL=<value>``."""

    AUTH = "auth"
    QUOTA = "quota"
    CAPACITY = "capacity"
    TRANSPORT = "transport"
    RUNTIME_LOST = "runtime-lost"
    HUNG = "hung"
    SETUP = "setup"
    LIMIT = "limit"


class Reason(str, Enum):
    """Why Colab is not usable; each reason has one guidance text."""

    NO_UVX = "no-uvx"
    NOT_SIGNED_IN = "not-signed-in"
    AUTH = "auth"
    TRANSPORT = "transport"
    SANDBOX = "sandbox"
    WINDOWS = "windows"
    OFF = "off"
    QUOTA = "quota"
    CAPACITY = "capacity"


class Kind(str, Enum):
    """Kinds of remote job the VM runner executes."""

    METRIC = "metric"
    GUARD = "guard"
    SETUP = "setup"
    PROFILE = "profile"
    NOTEBOOK = "notebook"


class EntryState(str, Enum):
    """Life of one registry entry, as the orphan hook reads it."""

    OPEN = "open"
    ACTIVE = "active"
    CANDIDATES = "candidates"
    CLOSED = "closed"


class NewForm(Enum):
    """How one ``new`` call ended, read from its anchored output."""

    OK = "ok"
    ENTITLEMENT = "entitlement"
    TOO_MANY = "too-many"
    CAPACITY = "capacity"
    LOST = "lost"
    AUTH = "auth"
    OTHER = "other"


#: Holder of the fence a runtime gets when its release could not be verified.
UNRELEASED = "unreleased"


FINGERPRINT_FIELDS = ("compute", "accelerator", "GPU", "driver", "CUDA", "Python", "framework")


#: Longest fingerprint or remote marker value printed, in characters.
FIELD_SHOWN = 120
