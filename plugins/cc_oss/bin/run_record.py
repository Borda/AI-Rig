#!/usr/bin/env python
"""Keep a durable version 1 state record for each review or resolve run.

Purpose: Preserve the state needed to resume a run after compaction, restart, or a failed agent spawn.
Scope: Own the JSON document at ``<run-dir>/run-record.json`` with these fields.

- ``skill``, ``run_id`` and ``frozen_head`` — the run's identity, fixed by ``init`` and never changed afterwards.
- ``scope`` — what the run covers; an object whose keys ``set`` merges into the stored ones.
- ``roles_spawned`` and ``roles_returned`` — entries keyed by role id and dispatch attempt, holding status.
  Keep the latest attempt per role. Callers supply the attempt from the dispatch or watch row.
  Replaying a spawn leaves the record intact. A return must match the current spawn.
- ``decisions`` — ``name -> {"value", "at", "step"}``: what was decided, when, and by which step.
- ``publication`` — ``{"state", "report", "head"}``; ``head`` must equal ``frozen_head``, so a publication can never be
  bound to another commit. State is one of ``pending``, ``published``, ``refused``, ``rejected``.
- ``commit_receipt`` — ``{"sha", "branch", "items"}`` for the commit a resolve run landed.
- ``updated_at`` — UTC time of the last write.

Schema family ``run-record`` uses version 1 and stores the dispatch attempt on each role row.

Usage: Run a record command with ``--run-dir``.
  init   create the record; refuses when one already exists
  set    merge one section (``--section``) or record one decision (``--decision`` with ``--step``)
         provide JSON inline (``--value``), from a staged file (``--value-file``), or on stdin (``--value-stdin``)
  read   print the record, or one top-level field (``--section``), as JSON
  check  exit 0 for a valid version 1 record matching the supplied ``--skill`` and ``--head``, or 1 with one reason
  resume resolve resume gate: one process checks the record against the Step 4 head pin (``--pin-file``) and the
         recorded checkout head, then prints it as ``read`` does (whole, or each ``--section`` given, in order)

The resolve suite gate runs ``suite-tree`` from the checkout to print its candidate identity.
``qa-commit-policy`` prints the fix action or, with ``--report``, the policy for reporting and restoring the checkout.
``qa-scope`` records and prints the scope, base and docs-only status.

- Commit kind and candidate cleanliness: ``_qa_policy`` serves answer validation, QA commit actions, suite and push.
- Pending fixes and required answer: ``_qa_policy`` reads Git and the candidate snapshot's by-product exclusions for
  QA commit actions, suite launch, push and checkout-backed reporting. Selection-only reporting reads the record.
- Frozen base: ``_qa_policy`` serves ``qa-scope`` and suite skip. ``set_decision`` freezes it.
- Documentation scope: ``_qa_policy`` checks gitlink modes and configured doctests. ``_is_suite_doc`` applies the same
  named root allowlist and tree rules to Git and lint paths.
- QA verdict recovery: ``qa-verdict`` preserves the dispatch's merge base and derives the current route.
- Push materialization: ``_require_materialized_range`` checks sparse paths and delegates gitlink checkout validation
  to ``_require_gitlink_checkout``. ``_suite_hidden_changes`` checks index entries for hidden edits.
- Lint attribution: ``qa-lint-paths`` compares its baseline and excludes QA fixes selected for the same attempt.

Outputs: Strict JSON for record reads, a single identity line for ``suite-tree``. Record files, value files and stdin
are capped at 256 KiB. Suite-tree scratch objects and the index live outside the Git repository.

Initialization links a flushed file into place. Updates replace the previous file atomically.

Failure: Exit 1 with a named refusal on stderr, or 2 for an argument error.

Refusals leave the record untouched.

- Symlinked run directories, records and value files are refused.
- A version label other than integer 1 yields ``run-record-version-unsupported``.
- A malformed record, such as a role row without a dispatch attempt, yields ``run-record-unreadable``.

Used by: Review and resolve mode steps that record state or recover it on resume.

The parent session owns updates. Concurrent updates are last-write-wins.
"""

import argparse
import hashlib
import json
import math
import os
import posixpath
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Literal, TypedDict, cast

#: Sibling import: bin/ is not a package. Putting it on the path resolves the shared executable lookup whether this
#: file runs as a script, under ``python -I``, under the test conftest, or as a doctest module.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command, run_bounded  # noqa: E402

__all__ = [
    "FAMILY",
    "MAX_RECORD_BYTES",
    "RECORD_FILE",
    "VERSION",
    "CommitReceipt",
    "Decision",
    "Publication",
    "PublicationState",
    "Reason",
    "RoleEntry",
    "RunRecord",
    "RunRecordError",
    "Section",
    "Skill",
    "check_record",
    "init_record",
    "load_record",
    "main",
    "set_decision",
    "set_section",
]

#: Schema family stored in every record; a document naming another family is unreadable.
FAMILY = "run-record"
#: The only document version this helper reads and writes.
VERSION = 1
#: Record file name inside the run directory.
RECORD_FILE = "run-record.json"
#: Upper bound in bytes for the serialized record and for a staged value file.
MAX_RECORD_BYTES = 256 * 1024

#: Full commit id: SHA-1 (40 hex) or SHA-256 (64 hex), lowercase as git prints it.
_SHA_RE = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
#: Identifier for run ids, role ids (``docs+lint`` included), statuses, decision names, steps and items: no spaces,
#: quotes or shell syntax.
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,127}")
#: UTC timestamp written by this helper.
_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
#: Control characters refused in free text (report path, branch) and replaced in one-line error messages.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
#: Longest free-text value (report path, branch).
_TEXT_MAX = 4096
#: Read without following a symlink at the final component; ``O_BINARY`` keeps Windows from translating bytes.
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
#: Bytes read from a head pin file: one 64-character commit id plus its line ending, with room to spare.
_PIN_READ_MAX = 256


class Reason(str, Enum):
    """Name why an operation was refused; the value is the token printed first on stderr."""

    MISSING = "run-record-missing"
    UNREADABLE = "run-record-unreadable"
    VERSION_UNSUPPORTED = "run-record-version-unsupported"
    STALE_HEAD = "run-record-stale-head"
    WRONG_SKILL = "run-record-wrong-skill"
    EXISTS = "run-record-exists"
    INVALID = "run-record-invalid"
    ATTEMPT_MISMATCH = "run-record-attempt-mismatch"
    UNKNOWN_SECTION = "run-record-unknown-section"
    TOO_LARGE = "run-record-too-large"
    RUN_DIR_INVALID = "run-record-run-dir-invalid"
    WRITE_FAILED = "run-record-write-failed"


class Skill(str, Enum):
    """Skills that keep a run record."""

    RESOLVE = "resolve"
    REVIEW = "review"


class Section(str, Enum):
    """Sections ``set`` may change; the identity fields stay as ``init`` wrote them."""

    SCOPE = "scope"
    ROLES_SPAWNED = "roles_spawned"
    ROLES_RETURNED = "roles_returned"
    PUBLICATION = "publication"
    COMMIT_RECEIPT = "commit_receipt"


class PublicationState(str, Enum):
    """States a run's publication can be in."""

    PENDING = "pending"
    PUBLISHED = "published"
    REFUSED = "refused"
    REJECTED = "rejected"


class RoleEntry(TypedDict):
    """Record the status of an agent role at the dispatch attempt supplied by its caller."""

    role: str
    status: str
    attempt: int


class Decision(TypedDict):
    """One recorded decision: its JSON value, when it was made, and the step that made it."""

    value: Any
    at: str
    step: str


class Publication(TypedDict):
    """Publication state, the report it refers to (if any), and the head it is bound to."""

    state: str
    report: str | None
    head: str


class CommitReceipt(TypedDict):
    """Commit a resolve run landed, the branch it landed on, and the item ids it carries."""

    sha: str
    branch: str
    items: list[str]


class RunRecord(TypedDict):
    """Represent the current run-record document in memory and on write."""

    family: str
    version: int
    skill: str
    run_id: str
    frozen_head: str
    scope: dict[str, Any]
    roles_spawned: list[RoleEntry]
    roles_returned: list[RoleEntry]
    decisions: dict[str, Decision]
    publication: Publication | None
    commit_receipt: CommitReceipt | None
    updated_at: str


#: Every top-level key of a run-record document, no more and no fewer.
_DOCUMENT_KEYS = frozenset(RunRecord.__required_keys__)
_ROLE_KEYS = frozenset(RoleEntry.__required_keys__)
_DECISION_KEYS = frozenset(Decision.__required_keys__)
_PUBLICATION_KEYS = frozenset(Publication.__required_keys__)
_RECEIPT_KEYS = frozenset(CommitReceipt.__required_keys__)


class RunRecordError(Exception):
    """Refuse a run-record operation with one named reason and an actionable one-line detail."""

    def __init__(self, reason: Reason, detail: str) -> None:
        """Keep the reason for callers and render ``<reason>: <detail>`` on a single line."""
        self.reason = reason
        self.detail = _CONTROL_RE.sub(" ", detail)
        super().__init__(f"{reason.value}: {self.detail}")


class _ShapeError(ValueError):
    """Flag data that does not fit its field's shape; the caller maps it to a reason."""


def _token(value: object, field: str) -> str:
    """Return ``value`` when it is an identifier token, else raise a shape error naming ``field``."""
    if not isinstance(value, str) or not _TOKEN_RE.fullmatch(value):
        raise _ShapeError(f"{field} must be a token of letters, digits and . _ : / + - (at most 128 characters)")
    return value


def _sha(value: object, field: str) -> str:
    """Return ``value`` when it is a full lowercase commit SHA, else raise a shape error naming ``field``."""
    if not isinstance(value, str) or not _SHA_RE.fullmatch(value):
        raise _ShapeError(f"{field} must be a full 40- or 64-character lowercase commit SHA")
    return value


def _text(value: object, field: str) -> str:
    """Return ``value`` when it is non-empty one-line text within the length cap, else raise a shape error."""
    if not isinstance(value, str) or not value or len(value) > _TEXT_MAX or _CONTROL_RE.search(value):
        raise _ShapeError(f"{field} must be non-empty text without control characters, at most {_TEXT_MAX} long")
    return value


def _timestamp(value: object, field: str) -> str:
    """Return ``value`` when it is a ``YYYY-MM-DDTHH:MM:SSZ`` UTC timestamp, else raise a shape error."""
    if not isinstance(value, str) or not _TIMESTAMP_RE.fullmatch(value):
        raise _ShapeError(f"{field} must be a UTC timestamp like 2026-01-02T03:04:05Z")
    return value


def _exact_keys(value: object, keys: frozenset[str], field: str) -> dict[str, Any]:
    """Return ``value`` when it is an object with exactly ``keys``, else raise a shape error."""
    if not isinstance(value, dict) or set(value) != keys:
        raise _ShapeError(f"{field} must be an object with exactly the keys {', '.join(sorted(keys))}")
    return value


def _skill(value: object) -> str:
    """Return ``value`` when it names a known skill, else raise a shape error."""
    if not isinstance(value, str) or value not in {skill.value for skill in Skill}:
        raise _ShapeError(f"skill must be one of {', '.join(skill.value for skill in Skill)}")
    return value


def _scope(value: object, field: str) -> dict[str, Any]:
    """Return ``value`` when it is a JSON object with string keys, else raise a shape error."""
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise _ShapeError(f"{field} must be an object")
    return value


def _role_list(value: object, field: str) -> list[RoleEntry]:
    """Validate role rows and their recorded dispatch attempts."""
    if not isinstance(value, list):
        raise _ShapeError(f"{field} must be a list of role entries")
    entries: dict[str, RoleEntry] = {}
    for index, item in enumerate(value):
        where = f"{field}[{index}]"
        entry = _exact_keys(item, _ROLE_KEYS, where)
        role = _token(entry["role"], f"{where}.role")
        status = _token(entry["status"], f"{where}.status")
        attempt = entry["attempt"]
        if type(attempt) is not int or attempt < 1:
            raise _ShapeError(f"{where}.attempt must be a positive integer")
        if role in entries:
            raise _ShapeError(f"{field} lists role {role!r} more than once")
        entries[role] = {"role": role, "status": status, "attempt": attempt}
    return list(entries.values())


def _decisions(value: object) -> dict[str, Decision]:
    """Return ``value`` when it maps token names to well-formed decisions, else raise a shape error."""
    if not isinstance(value, dict):
        raise _ShapeError("decisions must be an object")
    for name, decision in value.items():
        _token(name, "decision name")
        entry = _exact_keys(decision, _DECISION_KEYS, f"decisions.{name}")
        _timestamp(entry["at"], f"decisions.{name}.at")
        _token(entry["step"], f"decisions.{name}.step")
        if name == "qa-suite-base":
            _sha(entry["value"], "decisions.qa-suite-base.value")
    return value


def _publication(value: object) -> Publication | None:
    """Return ``value`` when it is null or a well-formed publication, else raise a shape error."""
    if value is None:
        return None
    entry = _exact_keys(value, _PUBLICATION_KEYS, "publication")
    states = [state.value for state in PublicationState]
    if not isinstance(entry["state"], str) or entry["state"] not in states:
        raise _ShapeError(f"publication.state must be one of {', '.join(states)}")
    if entry["state"] == PublicationState.PUBLISHED or entry["report"] is not None:
        _text(entry["report"], "publication.report")
    _sha(entry["head"], "publication.head")
    return cast(Publication, entry)


def _commit_receipt(value: object) -> CommitReceipt | None:
    """Return ``value`` when it is null or a well-formed commit receipt, else raise a shape error."""
    if value is None:
        return None
    entry = _exact_keys(value, _RECEIPT_KEYS, "commit_receipt")
    _sha(entry["sha"], "commit_receipt.sha")
    branch = _text(entry["branch"], "commit_receipt.branch")
    if branch.startswith("-") or any(char.isspace() for char in branch):
        raise _ShapeError("commit_receipt.branch must be a branch name without spaces or a leading '-'")
    if not isinstance(entry["items"], list):
        raise _ShapeError("commit_receipt.items must be a list of item ids")
    for index, item in enumerate(entry["items"]):
        _token(item, f"commit_receipt.items[{index}]")
    return cast(CommitReceipt, entry)


def _check_header(document: object) -> dict[str, Any]:
    """Accept version 1 run-record envelopes or raise a named refusal."""
    if not isinstance(document, dict) or document.get("family") != FAMILY or "version" not in document:
        raise RunRecordError(Reason.UNREADABLE, f"not a {FAMILY} document; start a new run directory")
    version = document["version"]
    # ``type`` rather than ``isinstance``: JSON ``true`` loads as a bool, which compares equal to 1.
    if type(version) is not int or version != VERSION:
        raise RunRecordError(
            Reason.VERSION_UNSUPPORTED,
            f"version {version!r} is not supported; this helper reads version {VERSION}",
        )
    return document


def _validate_body(document: dict[str, Any]) -> RunRecord:
    """Validate field shapes, matching role attempts, and publication binding to the frozen head."""
    if set(document) != _DOCUMENT_KEYS:
        raise _ShapeError(f"record must have exactly the keys {', '.join(sorted(_DOCUMENT_KEYS))}")
    _skill(document["skill"])
    _token(document["run_id"], "run_id")
    frozen_head = _sha(document["frozen_head"], "frozen_head")
    _scope(document["scope"], "scope")
    spawned = _role_list(document["roles_spawned"], Section.ROLES_SPAWNED.value)
    returned = _role_list(document["roles_returned"], Section.ROLES_RETURNED.value)
    attempts = {entry["role"]: entry["attempt"] for entry in spawned}
    for entry in returned:
        if attempts.get(entry["role"]) != entry["attempt"]:
            raise _ShapeError(f"returned role {entry['role']!r} attempt {entry['attempt']} has no matching spawn")
    _decisions(document["decisions"])
    publication = _publication(document["publication"])
    _commit_receipt(document["commit_receipt"])
    _timestamp(document["updated_at"], "updated_at")
    if publication is not None and publication["head"] != frozen_head:
        raise RunRecordError(
            Reason.STALE_HEAD,
            f"publication is bound to {publication['head']} but the run froze {frozen_head}; record a publication for "
            "the frozen head, or start a new run for the new head",
        )
    return cast(RunRecord, document)


def _linked_component_in_worktree(run_dir: Path) -> Path | None:
    """Find a symlinked ancestor of the run directory inside the caller's Git working tree.

    Outside a checkout, use the working directory as the boundary.
    """
    cwd = Path.cwd()
    root = next((path for path in (cwd, *cwd.parents) if (path / ".git").exists()), cwd)
    for ancestor in reversed((cwd / run_dir).parents):
        # Inspect the link before resolving its parent, which may enter the checkout through a `..` segment.
        if ancestor.is_symlink() and ancestor.parent.resolve().is_relative_to(root.resolve()):
            return ancestor
    return None


def _record_path(run_dir: Path, *, missing: Reason, invalid: Reason) -> Path:
    """Return the record path inside ``run_dir``, refusing a symlinked, absent or non-directory run directory.

    An empty argument (``Path("")`` is the current directory) is refused too: it comes from an unset shell variable, and
    the record would land in the working directory.
    """
    if not run_dir.parts:
        raise RunRecordError(invalid, "run directory is empty; pass the run directory the step allocated")
    try:
        linked, present, directory = run_dir.is_symlink(), run_dir.exists(), run_dir.is_dir()
        linked_ancestor = _linked_component_in_worktree(run_dir)
    except OSError as exc:  # e.g. EACCES on a parent: the probes re-raise everything but "not found"
        raise RunRecordError(invalid, f"run directory {run_dir} cannot be inspected ({exc})") from exc
    if linked:
        raise RunRecordError(invalid, f"run directory {run_dir} is a symlink; pass the real directory")
    if linked_ancestor is not None:
        raise RunRecordError(invalid, f"run directory {run_dir} is reached through symlink {linked_ancestor}")
    if not present:
        raise RunRecordError(missing, f"run directory {run_dir} does not exist")
    if not directory:
        raise RunRecordError(invalid, f"run directory {run_dir} is not a directory")
    return run_dir / RECORD_FILE


def _read_bounded(path: Path) -> bytes:
    """Read a regular, non-symlinked file of at most ``MAX_RECORD_BYTES`` bytes.

    Raises:
        FileNotFoundError: Nothing exists at ``path``.
        _ShapeError: ``path`` is a symlink, not a regular file, or larger than the cap.
        OSError: The file exists but cannot be opened or read.
    """
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        raise _ShapeError(f"{path.name} is a symlink; refusing to follow it")
    if not stat.S_ISREG(info.st_mode):
        raise _ShapeError(f"{path.name} is not a regular file")
    with os.fdopen(os.open(path, _READ_FLAGS), "rb") as handle:
        data = handle.read(MAX_RECORD_BYTES + 1)
    if len(data) > MAX_RECORD_BYTES:
        raise _ShapeError(f"{path.name} exceeds {MAX_RECORD_BYTES} bytes")
    return data


def _reject_constant(name: str) -> None:
    """Refuse ``NaN`` and ``Infinity``, which Python's JSON parser would otherwise accept."""
    raise ValueError(f"{name} is not valid JSON")


def _finite_float(number: str) -> float:
    """Decode a JSON number that fits in a finite Python float."""
    value = float(number)
    if not math.isfinite(value):
        raise ValueError("JSON number exceeds finite float range")
    return value


def _decode(raw: bytes) -> object:
    """Parse UTF-8 JSON bytes, raising a shape error for anything that is not strict JSON."""
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, RecursionError) as exc:  # JSONDecodeError and UnicodeDecodeError are ValueErrors
        raise _ShapeError(f"not valid UTF-8 JSON ({exc.__class__.__name__})") from exc


def _encode(document: RunRecord) -> bytes:
    """Serialize ``document`` as UTF-8 JSON, refusing non-JSON values and documents over the size cap."""
    try:
        text = json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        data = (text + "\n").encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise RunRecordError(Reason.INVALID, f"value is not plain JSON data ({exc.__class__.__name__})") from exc
    if len(data) > MAX_RECORD_BYTES:
        raise RunRecordError(
            Reason.TOO_LARGE,
            f"record would be {len(data)} bytes, over the {MAX_RECORD_BYTES}-byte cap; keep large evidence in its own "
            "file and record its path",
        )
    return data


def _write_atomic(path: Path, data: bytes, *, create: bool = False) -> None:
    """Publish a complete file, exclusively claiming the destination for init."""
    temporary: Path | None = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        temporary = Path(name)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if create:
            # mkstemp opens with O_EXCL. Publish the flushed file with a link that can never overwrite a winner.
            try:
                os.link(temporary, path)
            except FileExistsError as exc:
                raise RunRecordError(
                    Reason.EXISTS, f"{path} already exists; read it or start a new run directory"
                ) from exc
        else:
            os.replace(temporary, path)
    except OSError as exc:
        raise RunRecordError(Reason.WRITE_FAILED, f"could not write {path} ({exc})") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _shaped(document: dict[str, Any]) -> RunRecord:
    """Validate a document about to be written, reporting a shape problem as an invalid value."""
    try:
        return _validate_body(document)
    except _ShapeError as exc:
        raise RunRecordError(Reason.INVALID, str(exc)) from exc


def _load(run_dir: Path) -> tuple[Path, RunRecord]:
    """Read and validate the record in ``run_dir``, returning its path and content."""
    path = _record_path(run_dir, missing=Reason.MISSING, invalid=Reason.UNREADABLE)
    try:
        document = _decode(_read_bounded(path))
    except FileNotFoundError as exc:
        raise RunRecordError(Reason.MISSING, f"no {RECORD_FILE} in {run_dir}; run init first") from exc
    except (_ShapeError, OSError) as exc:
        raise RunRecordError(Reason.UNREADABLE, f"{path}: {exc}") from exc
    header = _check_header(document)
    try:
        return path, _validate_body(header)
    except _ShapeError as exc:
        raise RunRecordError(Reason.UNREADABLE, f"{path}: {exc}") from exc


def _utc_now() -> str:
    """Return the current UTC time in the record's timestamp format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _enum_value(value: Enum | str) -> str:
    """Return the plain string behind an enum member, or the string itself."""
    return str(value.value) if isinstance(value, Enum) else value


def init_record(
    run_dir: Path, *, skill: Skill | str, frozen_head: str, run_id: str | None = None, now: str | None = None
) -> RunRecord:
    """Create the run record for a new run, refusing when the run directory already holds one.

    Args:
        run_dir: Existing run directory; the record is written to ``run_dir / RECORD_FILE``.
        skill: Skill that owns the run.
        frozen_head: Full commit SHA the run froze; stored lowercase.
        run_id: Run identifier; defaults to the run directory's name.
        now: Timestamp for ``updated_at``; defaults to the current UTC time.

    Returns:
        The document written to disk.

    Raises:
        RunRecordError: ``run-record-run-dir-invalid`` for an absent, symlinked or non-directory run directory,
            ``run-record-exists`` when a record (or any entry at its name) exists, ``run-record-invalid`` for a bad
            skill, head or run id, ``run-record-write-failed`` when the file cannot be written.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     record = init_record(Path(tmp), skill="review", frozen_head="a" * 40, run_id="run-1")
        ...     (record["skill"], record["version"], record["publication"])
        ('review', 1, None)
    """
    path = _record_path(run_dir, missing=Reason.RUN_DIR_INVALID, invalid=Reason.RUN_DIR_INVALID)
    draft = {
        "family": FAMILY,
        "version": VERSION,
        "skill": _enum_value(skill),
        "run_id": run_id if run_id is not None else run_dir.resolve().name,
        "frozen_head": frozen_head.lower() if isinstance(frozen_head, str) else frozen_head,
        "scope": {},
        "roles_spawned": [],
        "roles_returned": [],
        "decisions": {},
        "publication": None,
        "commit_receipt": None,
        "updated_at": now if now is not None else _utc_now(),
    }
    document = _shaped(draft)
    _write_atomic(path, _encode(document), create=True)
    return document


def load_record(run_dir: Path) -> RunRecord:
    """Read and validate the run record in ``run_dir``.

    Args:
        run_dir: Run directory holding the record.

    Returns:
        The validated version 1 document.

    Raises:
        RunRecordError: ``run-record-missing``, ``run-record-unreadable``, ``run-record-version-unsupported``, or
            ``run-record-stale-head`` when the stored publication is bound to another head than the frozen one.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     _ = init_record(Path(tmp), skill="review", frozen_head="a" * 40, run_id="run-1")
        ...     load_record(Path(tmp))["frozen_head"] == "a" * 40
        True
    """
    return _load(run_dir)[1]


def check_record(run_dir: Path, *, skill: Skill | str | None = None, head: str | None = None) -> RunRecord:
    """Confirm the version 1 record is readable and matches the expected skill and head.

    Args:
        run_dir: Run directory holding the record.
        skill: Expected skill; not checked when ``None``.
        head: Expected full commit SHA, or an empty string for a resolve run before its checkout is pinned.
            When ``None``, the caller requests no head check.

    Returns:
        The validated version 1 document.

    Raises:
        RunRecordError: One of ``run-record-missing``, ``run-record-unreadable``, ``run-record-version-unsupported``,
            ``run-record-wrong-skill`` or ``run-record-stale-head``, checked in that order.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     _ = init_record(Path(tmp), skill="review", frozen_head="a" * 40, run_id="run-1")
        ...     try:
        ...         check_record(Path(tmp), skill="review", head="b" * 40)
        ...     except RunRecordError as exc:
        ...         exc.reason.value
        'run-record-stale-head'
    """
    return _verified(load_record(run_dir), skill=skill, head=head)


def _verified(record: RunRecord, *, skill: Skill | str | None, head: str | None) -> RunRecord:
    """Confirm an already loaded ``record`` matches the expected skill and head, as ``check_record`` does.

    Split out so ``resume`` checks the one snapshot it loaded instead of reading the record a second time.
    """
    expected_skill = None if skill is None else _enum_value(skill)
    if expected_skill is not None and record["skill"] != expected_skill:
        raise RunRecordError(Reason.WRONG_SKILL, f"record belongs to a {record['skill']} run, not {expected_skill}")
    if head == "" and expected_skill == "resolve" and not {"checkout-head", "pr-ref"} & record["decisions"].keys():
        return record
    if head is not None and record["frozen_head"] != head.lower():
        raise RunRecordError(
            Reason.STALE_HEAD,
            f"record froze {record['frozen_head']} but the expected head is {head}; start a new run for the new head",
        )
    return record


def _section(raw: Section | str) -> Section:
    """Return the settable section named by ``raw``, refusing identity fields and unknown names."""
    try:
        return Section(raw)
    except ValueError as exc:
        settable = ", ".join(section.value for section in Section)
        raise RunRecordError(
            Reason.UNKNOWN_SECTION, f"{raw!r} is not a settable section; use one of {settable}, or --decision"
        ) from exc


def _merged(record: RunRecord, section: Section, value: Any) -> Any:
    """Return the new content of ``section`` after applying ``value`` to the stored one."""
    if section == Section.SCOPE:
        return {**record["scope"], **_scope(value, section.value)}
    return value  # publication and commit_receipt are replaced whole; the document check validates them


def _role_changes(record: RunRecord, section: Section, value: Any) -> dict[str, list[RoleEntry]]:
    """Apply caller-supplied attempt events while keeping each role's current spawn and matching return."""
    incoming = _role_list(value if isinstance(value, list) else [value], section.value)
    spawned = {entry["role"]: entry for entry in record["roles_spawned"]}
    returned = {entry["role"]: entry for entry in record["roles_returned"]}
    for entry in incoming:
        role, attempt = entry["role"], entry["attempt"]
        current = spawned.get(role)
        current_attempt = current["attempt"] if current is not None else 0
        if section == Section.ROLES_SPAWNED:
            if attempt <= current_attempt:
                continue  # attempts are consecutive, so any earlier spawn is also a replay
            if attempt != current_attempt + 1:
                raise RunRecordError(
                    Reason.ATTEMPT_MISMATCH, f"spawn of {role!r} must be attempt {current_attempt + 1}, got {attempt}"
                )
            spawned[role] = entry
            returned.pop(role, None)
            continue
        if attempt != current_attempt:
            expected = f"current spawn is attempt {current_attempt}" if current is not None else "no spawn recorded"
            raise RunRecordError(Reason.ATTEMPT_MISMATCH, f"return of {role!r} attempt {attempt}: {expected}")
        returned[role] = entry
    return {
        "roles_spawned": list(spawned.values()),
        "roles_returned": list(returned.values()),
    }


def _store(path: Path, document: dict[str, Any]) -> RunRecord:
    """Validate ``document`` and write it over the record at ``path``."""
    record = _shaped(document)
    _write_atomic(path, _encode(record))
    return record


def set_section(run_dir: Path, section: Section | str, value: Any, *, now: str | None = None) -> RunRecord:
    """Apply ``value`` to one section of the run record and write the result.

    ``scope`` merges the given keys into the stored object.
    Role sections take one entry or a list of distinct roles, each with a caller-supplied attempt.
    Spawns start at attempt 1 and advance one at a time, dropping the previous return.
    Replaying a spawn leaves the record intact. A return must match its role's current spawn.
    ``publication`` and ``commit_receipt`` are replaced whole. Publications must bind the frozen head.

    Args:
        run_dir: Run directory holding the record.
        section: Section to change.
        value: JSON value for the section.
        now: Timestamp for ``updated_at``; defaults to the current UTC time.

    Returns:
        The current document. Replaying a spawn keeps the previous write timestamp.

    Raises:
        RunRecordError: ``run-record-unknown-section`` for a name that is not a settable section,
            ``run-record-invalid`` for a value of the wrong shape, ``run-record-attempt-mismatch`` for an invalid
            spawn sequence or a return without a matching spawn, ``run-record-stale-head`` for a publication bound to
            another head, ``run-record-too-large`` past the size cap, or any refusal of :func:`load_record`.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     _ = init_record(Path(tmp), skill="review", frozen_head="a" * 40, run_id="run-1")
        ...     spawn = {"role": "lint", "status": "spawned", "attempt": 1}
        ...     set_section(Path(tmp), "roles_spawned", spawn)["roles_spawned"]
        [{'role': 'lint', 'status': 'spawned', 'attempt': 1}]
    """
    name = _section(section)
    path, record = _load(run_dir)
    try:
        if name in (Section.ROLES_SPAWNED, Section.ROLES_RETURNED):
            changes: dict[str, Any] = dict(_role_changes(record, name, value))
            if name == Section.ROLES_SPAWNED and changes["roles_spawned"] == record["roles_spawned"]:
                return record
        else:
            changes = {name.value: _merged(record, name, value)}
    except _ShapeError as exc:
        raise RunRecordError(Reason.INVALID, str(exc)) from exc
    return _store(path, {**record, **changes, "updated_at": now if now is not None else _utc_now()})


def set_decision(run_dir: Path, name: str, value: Any, *, step: str, now: str | None = None) -> RunRecord:
    """Record one named decision with the step that made it, keeping the original QA base fixed.

    Args:
        run_dir: Run directory holding the record.
        name: Decision name, an identifier token.
        value: JSON value of the decision.
        step: Step that made the decision, an identifier token.
        now: Timestamp for the decision and ``updated_at``; defaults to the current UTC time.

    Returns:
        The document written to disk.

    Raises:
        RunRecordError: ``run-record-invalid`` for a bad name, step or non-JSON value, ``run-record-too-large`` past
            the size cap, or any refusal of :func:`load_record`.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     _ = init_record(Path(tmp), skill="review", frozen_head="a" * 40, run_id="run-1")
        ...     set_decision(Path(tmp), "coverage", "full", step="post-agent", now="2026-01-02T04:00:00Z")["decisions"]
        {'coverage': {'value': 'full', 'at': '2026-01-02T04:00:00Z', 'step': 'post-agent'}}
    """
    path, record = _load(run_dir)
    if name == "qa-suite-base" and name in record["decisions"]:
        if record["decisions"][name]["value"] == value:
            return record
        raise RunRecordError(Reason.INVALID, "QA suite base already recorded")
    if name == "full-suite-result" and isinstance(value, dict):
        _validate_suite_result(record, value)
    stamp = now if now is not None else _utc_now()
    decisions = {**record["decisions"], name: {"value": value, "at": stamp, "step": step}}
    updated = {**record, "decisions": decisions, "updated_at": stamp}
    if name == "step-3d-answers" and step == "lint-qa-gate":
        _validate_qa_answer(record, updated)
    return _store(path, updated)


def _sha_argument(raw: str) -> str:
    """Parse a command-line commit SHA, accepting only a full 40- or 64-character id."""
    value = raw.lower()
    if not _SHA_RE.fullmatch(value):
        raise argparse.ArgumentTypeError("expected a full 40- or 64-character commit SHA")
    return value


def _parse_value(inline: str | None, value_file: Path | None, from_stdin: bool = False) -> Any:
    """Return the JSON value given inline, in a staged file or on standard input, refusing unsafe or malformed input.

    Standard input lets a fence pipe ``jq -cn --arg …`` straight in: no shell-written staging file exists that a planted
    symlink could redirect, and no value is spliced into the command line.
    """
    if from_stdin:
        raw = sys.stdin.buffer.read(MAX_RECORD_BYTES + 1)
        if len(raw) > MAX_RECORD_BYTES:
            raise RunRecordError(Reason.INVALID, f"value on standard input exceeds {MAX_RECORD_BYTES} bytes")
    elif value_file is not None:
        try:
            raw = _read_bounded(value_file)
        except FileNotFoundError as exc:
            raise RunRecordError(Reason.INVALID, f"value file {value_file} does not exist") from exc
        except (_ShapeError, OSError) as exc:
            raise RunRecordError(Reason.INVALID, f"value file refused: {exc}") from exc
    else:
        raw = (inline or "").encode("utf-8", "surrogateescape")
    try:
        return _decode(raw)
    except _ShapeError as exc:
        raise RunRecordError(Reason.INVALID, f"value is {exc}") from exc


def _run_init(args: argparse.Namespace) -> int:
    """Handle ``init``."""
    init_record(args.run_dir, skill=args.skill, frozen_head=args.head, run_id=args.run_id)
    return 0


def _run_set(args: argparse.Namespace) -> int:
    """Handle ``set`` for either one section or one decision."""
    if args.decision is None:
        section = _section(args.section)
        if args.step is not None:
            raise RunRecordError(Reason.INVALID, "--step applies only to --decision")
        set_section(args.run_dir, section, _parse_value(args.value, args.value_file, args.value_stdin))
    else:
        if args.step is None:
            raise RunRecordError(Reason.INVALID, "--decision needs --step naming the step that made it")
        set_decision(
            args.run_dir, args.decision, _parse_value(args.value, args.value_file, args.value_stdin), step=args.step
        )
    return 0


def _payloads(record: RunRecord, sections: list[str] | None) -> list[Any]:
    """Return the record, or each named top-level field in order, refusing an unknown name before anything prints."""
    if not sections:
        return [record]
    for name in sections:
        if name not in record:
            raise RunRecordError(
                Reason.UNKNOWN_SECTION, f"{name!r} is not a record field; use one of {', '.join(sorted(record))}"
            )
    return [record[name] for name in sections]


def _print_payloads(payloads: list[Any]) -> None:
    """Print each payload as strict, ASCII-escaped, LF-ended JSON."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(newline="\n")  # LF on Windows too; ASCII-escaped output needs no encoding change
    for payload in payloads:
        sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n")


def _run_read(args: argparse.Namespace) -> int:
    """Handle ``read``: print the whole record or one top-level field as JSON."""
    _print_payloads(_payloads(load_record(args.run_dir), None if args.section is None else [args.section]))
    return 0


def _run_check(args: argparse.Namespace) -> int:
    """Handle ``check``; success prints nothing."""
    check_record(args.run_dir, skill=args.skill, head=args.head)
    return 0


def _read_head_pin(pin_file: Path) -> str:
    """Return the first line of the Step 4 head pin, or an empty string when no pin was written yet.

    A pin that exists but cannot be used is refused, never read as absent: a symlink to anything but a regular file (a
    link to one is followed, as the shell read it), a directory, FIFO or device, an unreadable or non-ASCII file, a
    first line without its line feed (an unfinished write, which the shell's ``read`` refused), a carriage return, an
    empty line, or anything but a full 40- or 64-character commit id. A FIFO or device is refused before it is opened
    for reading, and the open itself never waits for a writer. A path running through a regular file is refused too,
    never read as a pin not written yet. Letter case is kept, so the caller compares the pin to the checkout head
    exactly.
    """
    try:
        os.lstat(pin_file)
    except FileNotFoundError as exc:
        if _below_non_directory(pin_file):
            raise RunRecordError(Reason.STALE_HEAD, "Step 4 head pin unreadable") from exc
        return ""
    except OSError as exc:  # ENOTDIR (pin below a regular file), EACCES (directory not searchable): not "absent"
        raise RunRecordError(Reason.STALE_HEAD, "Step 4 head pin unreadable") from exc
    try:
        line = _read_pin_line(pin_file).decode("ascii")
    except (OSError, UnicodeDecodeError) as exc:
        raise RunRecordError(Reason.STALE_HEAD, "Step 4 head pin unreadable") from exc
    pin = line.removesuffix("\n")
    if not line.endswith("\n") or not _SHA_RE.fullmatch(pin.lower()):
        raise RunRecordError(Reason.STALE_HEAD, "Step 4 head pin unreadable")
    return pin


def _below_non_directory(path: Path) -> bool:
    """Tell whether the nearest existing ancestor of a missing ``path`` is something other than a directory.

    POSIX refuses a path that runs through a regular file with ``ENOTDIR``. Native Windows reports the same path as
    missing (``ERROR_PATH_NOT_FOUND``), so a missing entry counts as not written yet only when the closest ancestor that
    exists is a directory. An ancestor that cannot be inspected also counts, so the caller refuses rather than guesses.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     blocker = Path(d) / "blocker"
        ...     _ = blocker.write_text("file", encoding="utf-8")
        ...     (_below_non_directory(blocker / "a" / "pin"), _below_non_directory(Path(d) / "missing" / "pin"))
        (True, False)
    """
    for ancestor in path.parents:
        try:
            info = os.stat(ancestor)
        except FileNotFoundError:
            continue
        except OSError:  # ENOTDIR on POSIX, EACCES: the path cannot lead to a pin
            return True
        return not stat.S_ISDIR(info.st_mode)
    return False


def _read_pin_line(pin_file: Path) -> bytes:
    """Read the first line of a regular pin file, following a symlink to one, never blocking on a FIFO or device.

    Raises:
        OSError: The entry, or what a symlink points to, is missing, not a regular file, or unreadable.
    """
    if not stat.S_ISREG(os.stat(pin_file).st_mode):
        raise OSError(f"{pin_file.name} is not a regular file")
    # non-blocking open: a FIFO swapped in after the check above still never waits for a writer
    descriptor = os.open(pin_file, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{pin_file.name} is not a regular file")
        return handle.readline(_PIN_READ_MAX)


def _checkout_head(record: RunRecord) -> str:
    """Return the head the checkout recorded, or an empty string when the run has not reached its checkout.

    Mirrors the jq expression the resume blocks used: a ``checkout-head`` decision whose value is neither null nor
    false wins; otherwise the frozen head counts when the run recorded a ``pr-ref`` decision.
    """
    decisions = record["decisions"]
    value = decisions["checkout-head"]["value"] if "checkout-head" in decisions else None
    if value is None or value is False:  # jq's ``//`` falls through on exactly these two, never on 0 or ""
        return record["frozen_head"] if "pr-ref" in decisions else ""
    return value if isinstance(value, str) else json.dumps(value)


def _run_resume(args: argparse.Namespace) -> int:
    """Handle ``resume``: check the record against the Step 4 head pin and print it, in one process and one snapshot."""
    if not args.run_dir:
        raise RunRecordError(Reason.MISSING, "no run directory recorded for this session")
    pin = _read_head_pin(args.pin_file)
    record = _verified(load_record(Path(args.run_dir)), skill=args.skill, head=pin)
    checkout = _checkout_head(record)
    if checkout and checkout != pin:
        raise RunRecordError(Reason.STALE_HEAD, "Step 4 head pin missing or inconsistent with the run record")
    _print_payloads(_payloads(record, args.section))
    return 0


def _suite_git(root: Path, *args: str, data: bytes | None = None, env: dict[str, str] | None = None) -> bytes:
    """Run Git without filesystem monitoring or shared index writes."""
    # Callers choose fixed Git plumbing arguments. Candidate filenames are passed as NUL-delimited data.
    # git found on PATH alone, never in the checkout under scan.
    proc = run_bounded(
        program_command(
            "git", ["--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.splitIndex=false", *args]
        ),
        cwd=root,
        env=env,
        input=data,
        timeout=30,
    )
    proc.check_returncode()
    return proc.stdout


_SUITE_UNTRACKED_EXCLUSIONS = (
    ":(top,exclude).reports",
    ":(top,exclude).temp",
    ":(top,exclude).cache",
    ":(top,exclude).claude/state",
)
_DOC_BASENAME = r"(?!(?:test|conftest|conf|claude|agent|gemini|skill))[^/]+"
_DOC_TREE = (
    r"(?:(?!(?:skills|agents|rules|prompts|hooks|commands|\.claude|\.codex|\.github)/)[^/]+/)*"
    rf"{_DOC_BASENAME}\.(?:md|rst|png|jpe?g|gif|svg)"
)
_SUITE_DOC_PATHS = {
    "": re.compile(
        r"(?:README|CHANGELOG|CONTRIBUTING|LICENSE|NOTICE|SECURITY|CODE_OF_CONDUCT)(?:\.(?:md|rst))?",
        re.IGNORECASE,
    ),
    **dict.fromkeys(("doc", "docs"), re.compile(_DOC_TREE, re.IGNORECASE)),
    ".github": re.compile(
        r"(?!copilot-instructions\.md$)"
        r"(?:(?:ISSUE_TEMPLATE|PULL_REQUEST_TEMPLATE[^/]*|DISCUSSION_TEMPLATE)/(?:[^/]+/)*)?"
        rf"{_DOC_BASENAME}\.md",
        re.IGNORECASE,
    ),
}
_SUITE_SNAPSHOT = "full-suite.candidate.json"
_QA_CHANGE_SCOPES = ("lint-only", "targeted", "full")
_PYTEST_CONFIG_SECTIONS = {
    "pyproject.toml": {"tool.pytest.ini_options"},
    "pytest.ini": {"pytest"},
    "tox.ini": {"pytest"},
    "setup.cfg": {"tool:pytest", "pytest"},
}
_PYTEST_SECTION = re.compile(r"(?m)^[ \t]*\[([^\[\]\n]+)\][ \t]*(?:[#;][^\n]*)?$")
_PYTEST_SETTING = re.compile(r"(?m)^[ \t]*([a-zA-Z_][\w.-]*)[ \t]*[:=]")
_PYTEST_DOCTEST_FLAG = re.compile(r"""(?:^|[\s"'\[,])--doctest-(?:glob|modules)(?=$|[=\s"'\],])""")


def _suite_untracked(root: Path, *, nested: bool = False) -> list[bytes]:
    """List Git-visible untracked inputs using the suite's checkout exclusions."""
    exclusions = () if nested else _SUITE_UNTRACKED_EXCLUSIONS
    return _suite_git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", *exclusions).split(b"\0")[:-1]


def _suite_submodules(root: Path, index: list[bytes], *, flag_prefix: int = 0) -> list[tuple[str, Path]]:
    """Find initialized submodules from NUL-delimited Git index entries."""
    result = []
    for row in index:
        if row[flag_prefix:].startswith(b"160000 "):
            name = os.fsdecode(row.split(b"\t", 1)[1])
            nested = root / name
            if nested.resolve() == nested and (nested / ".git").exists():
                result.append((name, nested))
    return result


def _qa_untracked_paths(root: Path, *, nested: bool = False) -> set[str]:
    """Find candidate inputs without hashing the worktree outside the suite gate."""
    paths = {os.fsdecode(name.rstrip(b"/")) for name in _suite_untracked(root, nested=nested)}
    index = _suite_git(root, "ls-files", "--stage", "-z").split(b"\0")[:-1]
    for name, submodule in _suite_submodules(root, index):
        paths.update(f"{name}/{path}" for path in _qa_untracked_paths(submodule, nested=True))
    return paths


def _suite_input_modes(
    root: Path,
    visible: dict[str, bool],
    *,
    prior: dict[str, bool] | None,
    finish: bool,
    prefix: str,
) -> dict[bytes, bytes]:
    """Collect index modes and account for untracked suite inputs and by-products."""
    modes = {}
    for row in _suite_git(root, "ls-files", "--stage", "-z").split(b"\0")[:-1]:
        metadata, name = row.split(b"\t", 1)
        mode, _, stage = metadata.split()
        if stage != b"0":
            raise ValueError(f"unmerged candidate path: {os.fsdecode(name)}")
        modes[name] = mode
    for name in _suite_untracked(root, nested=bool(prefix)):
        name = name.rstrip(b"/")
        full_name = prefix + os.fsdecode(name)
        visible[full_name] = finish if prior is None else prior.get(full_name, finish)
        if not visible[full_name]:
            modes.setdefault(name, b"100644")
    return modes


def _suite_tree(
    root: Path,
    visible: dict[str, bool],
    *,
    prior: dict[str, bool] | None = None,
    finish: bool = False,
    prefix: str = "",
) -> tuple[bytes, dict[str, str]]:
    """Write a temporary Git tree of working-tree bytes and visible untracked files."""
    object_format = _suite_git(root, "rev-parse", "--show-object-format").strip()
    # Older Git echoes the unknown option and only supports SHA-1 repositories.
    algorithm = "sha1" if object_format == b"--show-object-format" else object_format.decode("ascii")
    modes = _suite_input_modes(root, visible, prior=prior, finish=finish, prefix=prefix)
    entries = []
    parent_is_local: dict[Path, bool] = {}
    for name, mode in sorted(modes.items()):
        path = root / os.fsdecode(name)
        if path.parent not in parent_is_local:
            parent_is_local[path.parent] = path.parent.resolve() == path.parent
        if not parent_is_local[path.parent]:
            continue  # The symlink itself, rather than files beyond it, belongs to the candidate.
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue  # The working tree may delete a path that still appears in the index.
        if stat.S_ISDIR(info.st_mode):
            if path.resolve() == path and (path / ".git").exists():
                # Bind initialized submodules and embedded repositories to their checked-out content too.
                nested, _ = _suite_tree(
                    path, visible, prior=prior, finish=finish, prefix=prefix + os.fsdecode(name) + "/"
                )
                oid = hashlib.new(algorithm, b"suite-subtree\0" + nested).hexdigest()
                entries.append(b"160000 " + oid.encode("ascii") + b"\t" + name + b"\0")
            continue
        digest = hashlib.new(algorithm)
        if stat.S_ISLNK(info.st_mode):
            mode = b"120000"
            content = os.fsencode(os.readlink(path))
            digest.update(f"blob {len(content)}\0".encode("ascii") + content)
        elif stat.S_ISREG(info.st_mode):
            executable = mode == b"100755" if os.name == "nt" else info.st_mode & stat.S_IXUSR
            mode = b"100755" if executable else b"100644"
            # Hash the bytes the tests see. Git clean filters could normalize them or run code here.
            digest.update(f"blob {info.st_size}\0".encode("ascii"))
            with path.open("rb") as candidate:
                for chunk in iter(lambda: candidate.read(1024 * 1024), b""):
                    digest.update(chunk)
        else:
            raise ValueError(f"unsupported candidate path: {os.fsdecode(name)}")
        entries.append(mode + b" " + digest.hexdigest().encode("ascii") + b"\t" + name + b"\0")

    with tempfile.TemporaryDirectory(prefix="resolve-suite-") as temporary:
        scratch = Path(temporary)
        objects = scratch / "objects"
        objects.mkdir()
        env = {**os.environ, "GIT_INDEX_FILE": str(scratch / "index"), "GIT_OBJECT_DIRECTORY": str(objects)}
        _suite_git(root, "update-index", "-z", "--index-info", data=b"".join(entries), env=env)
        tree = _suite_git(root, "write-tree", "--missing-ok", env=env).strip()
    fingerprints = {}
    for entry in entries:
        fingerprint, name = entry[:-1].split(b"\t", 1)
        fingerprints[os.fsdecode(name)] = fingerprint.decode("ascii")
    return tree, fingerprints


def _git_bool(root: Path, name: str) -> bool:
    """Read a Git boolean with the disabled default."""
    return _suite_git(root, "config", "--type=bool", "--default=false", "--get", name).strip() == b"true"


def _sparse_paths(root: Path, names: set[bytes]) -> set[bytes]:
    """Return absent flagged paths the configured sparse rules deliberately omit."""
    if not names or not _git_bool(root, "core.sparseCheckout"):
        return set()
    data = b"\0".join(sorted(names)) + b"\0"
    try:
        included = _suite_git(root, "sparse-checkout", "check-rules", "-z", data=data)
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 129:
            raise
        included = _legacy_sparse_matches(root, data)
    return names - set(included.split(b"\0"))


def _legacy_sparse_matches(root: Path, data: bytes) -> bytes:
    """Ask older Git to apply its sparse rules to empty files in an isolated checkout."""
    location = _suite_git(root, "rev-parse", "--git-path", "info/sparse-checkout").rstrip(b"\r\n")
    rules = (root / os.fsdecode(location)).read_bytes()
    cone = _git_bool(root, "core.sparseCheckoutCone")
    ignore_case = str(_git_bool(root, "core.ignoreCase")).lower()
    with tempfile.TemporaryDirectory(prefix="resolve-sparse-rules-") as directory:
        scratch = Path(directory).resolve()
        env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
        env.update(GIT_DIR=str(scratch / ".git"), GIT_WORK_TREE=str(scratch), GIT_ATTR_NOSYSTEM="1")
        _suite_git(scratch, "init", "--quiet", "--template=", env=env)
        patterns = scratch / ".git" / "info" / "sparse-checkout"
        patterns.parent.mkdir(exist_ok=True)
        names = data.split(b"\0")[:-1]
        # Older read-tree can reject an empty sparse worktree. Include an unrelated root file in the probe.
        sentinel = scratch.name.encode("ascii")
        roots = {name.partition(b"/")[0].lower() for name in names}
        while sentinel in roots:
            sentinel += b"_"
        patterns.write_bytes(rules if cone else rules + b"\n/" + sentinel + b"\n")
        empty_blob = _suite_git(scratch, "hash-object", "-w", "--stdin", data=b"", env=env).strip()
        entries = b"".join(b"100644 " + empty_blob + b"\t" + name + b"\0" for name in [*names, sentinel])
        tree_env = {**env, "GIT_INDEX_FILE": str(scratch / ".git" / "synthetic-index")}
        _suite_git(scratch, "update-index", "-z", "--index-info", data=entries, env=tree_env)
        tree = _suite_git(scratch, "write-tree", env=tree_env).strip().decode("ascii")
        _suite_git(
            scratch,
            "-c",
            "core.sparseCheckout=true",
            "-c",
            f"core.sparseCheckoutCone={str(cone).lower()}",
            "-c",
            f"core.ignoreCase={ignore_case}",
            "-c",
            f"core.attributesFile={patterns.parent / 'empty-attributes'}",
            "read-tree",
            "-m",
            "-u",
            tree,
            env=env,
        )
        index = _suite_git(scratch, "ls-files", "-t", "-z", env=env)
        return b"\0".join(row[2:] for row in index.split(b"\0") if row.startswith(b"H "))


def _suite_hidden_changes(root: Path, diff: tuple[str, ...], *, submodules: bool) -> set[str]:
    """Find worktree changes Git hides behind index flags, optionally in initialized submodules."""
    index = _suite_git(root, "ls-files", "-v", "--stage", "-z").split(b"\0")[:-1]
    hidden = []
    absent = {}
    for row in index:
        flag, entry = row[:1], row[2:]
        if flag.upper() == b"S":
            name = entry.split(b"\t", 1)[1]
            if not os.path.lexists(root / os.fsdecode(name)):
                absent[name] = entry
                continue
        elif not flag.islower():
            continue
        hidden.append(entry)
    sparse = _sparse_paths(root, set(absent))
    hidden.extend(entry for name, entry in absent.items() if name not in sparse)
    changed = set()
    if hidden:
        # A fresh index has neither flag nor cached stat data. Git can compare these paths using its normal
        # checkout rules (such as CRLF conversion) while leaving the checkout's actual index alone.
        with tempfile.TemporaryDirectory(prefix="resolve-suite-index-") as temporary:
            env = {**os.environ, "GIT_INDEX_FILE": str(Path(temporary) / "index")}
            _suite_git(root, "update-index", "-z", "--index-info", data=b"\0".join(hidden) + b"\0", env=env)
            changed.update(os.fsdecode(name) for name in _suite_git(root, *diff, "--", env=env).split(b"\0")[:-1])
    if submodules:
        # A parent diff can miss flagged edits because each initialized submodule has its own index.
        for name, nested in _suite_submodules(root, index, flag_prefix=2):
            changed.update(f"{name}/{path}" for path in _suite_hidden_changes(nested, diff, submodules=True))
    return changed


def _suite_tracked_changes(root: Path, base: str, *, submodules: bool = False) -> set[str]:
    """Find tracked changes against a commit, including entries Git normally trusts."""
    filemode = ("-c", "core.fileMode=true") if os.name != "nt" else ()
    diff = (*filemode, "diff", "--no-ext-diff", "--ignore-submodules=untracked", "--name-only", "--no-renames", "-z")
    changed = {os.fsdecode(name) for name in _suite_git(root, *diff, base, "--").split(b"\0")[:-1]}
    return changed | _suite_hidden_changes(root, diff, submodules=submodules)


def _require_no_suite_attempt(record: RunRecord) -> None:
    """Keep running or completed suite attempts from being overwritten by a skip."""
    receipt = record["decisions"].get("full-suite-result", {}).get("value")
    if isinstance(receipt, dict) and receipt.get("status") in ("pending", "finished"):
        raise ValueError(f"cannot skip over a {receipt['status']} full-suite attempt")


def _is_suite_doc(path: str) -> bool:
    """Match a normalized Git path against the documentation allowlist."""
    first, separator, relative = posixpath.normpath(path).partition("/")
    if not separator:
        first, relative = "", first
    pattern = _SUITE_DOC_PATHS.get(first)
    return bool(pattern and pattern.fullmatch(relative))


@dataclass(frozen=True)
class QaPolicy:
    """Hold the QA decisions for a recorded selection and current checkout."""

    kind: str
    committing: bool
    requires_clean_candidate: bool
    base: str | None
    pending_paths: frozenset[str] = frozenset()
    byproduct_paths: frozenset[str] = frozenset()
    untracked_paths: frozenset[str] = frozenset()
    answer_required: bool = False
    fix_action: str = "clean"
    base_is_ancestor: bool = False
    docs_only: bool = False
    configured_doctests: bool = False
    range_nondocs: frozenset[str] = frozenset()
    lint_nondocs: frozenset[str] = frozenset()
    lint_error: str | None = None

    @property
    def pending(self) -> bool:
        """Return whether Git found pending input paths."""
        return bool(self.pending_paths)


def _qa_lint_evidence(record: RunRecord) -> tuple[set[str], str | None]:
    """Read observed lint paths and retain missing-proof errors for the skip gate."""
    decisions = record["decisions"]
    lint = next((role for role in record["roles_spawned"] if role["role"] == "linting-expert"), None)
    returned = next((role for role in record["roles_returned"] if role["role"] == "linting-expert"), None)
    if lint is None or returned is None or returned["status"] != "returned" or returned["attempt"] != lint["attempt"]:
        return set(), "suite skip requires a completed lint dispatch"
    observed = set()
    for attempt in range(1, lint["attempt"] + 1):
        result = decisions.get(f"qa-lint-result-{attempt}", {}).get("value", {})
        fixed = result.get("fixed") if isinstance(result, dict) else None
        paths = decisions.get(f"qa-lint-paths-{attempt}", {}).get("value")
        if (
            type(fixed) is not int
            or fixed < 0
            or not isinstance(paths, list)
            or not all(isinstance(p, str) for p in paths)
        ):
            return set(), f"suite skip requires Git-observed paths for lint attempt {attempt}"
        observed.update(paths)
    return observed, None


def _qa_range(root: Path, base: str | None) -> tuple[set[str], set[str]] | None:
    """Read tracked candidate changes over the frozen base when it bounds HEAD."""
    if base is None:
        return None
    try:
        _suite_git(root, "merge-base", "--is-ancestor", base, "HEAD")
    except subprocess.CalledProcessError as exc:
        if exc.returncode in (1, 128):
            return None
        raise
    gitlinks = {name for name, old, mode, *_ in _raw_range(root, base) if b"160000" in (old, mode)}
    return _suite_tracked_changes(root, base, submodules=True) | gitlinks, gitlinks


def _pytest_config_uses_doctests(root: Path) -> bool:
    """Look for doctest switches in root pytest configuration without loading checkout code."""
    for name, sections in _PYTEST_CONFIG_SECTIONS.items():
        try:
            path = root / name
            if path.is_symlink() or not path.is_file():
                continue
            content = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            continue
        parts = _PYTEST_SECTION.split(content)
        if any(
            section.strip() in sections and _has_doctest_setting(body)
            for section, body in zip(parts[1::2], parts[2::2])
        ):
            return True
    return False


def _has_doctest_setting(section: str) -> bool:
    """Check pytest option values, including indented or TOML array continuations."""
    section = re.sub(r"(?m)^[ \t]*[#;].*|[ \t]+#[^\n]*", "", section)
    parts = _PYTEST_SETTING.split(section)
    return any(
        (key == "addopts" or key.startswith("doctest_")) and _PYTEST_DOCTEST_FLAG.search(value)
        for key, value in zip(parts[1::2], parts[2::2])
    )


def _qa_selection(record: RunRecord) -> QaPolicy:
    """Resolve the recorded commit mode and the original QA base without inspecting Git."""
    decisions = record["decisions"]
    answers = decisions.get("step-3d-answers", {}).get("value", {})
    if not isinstance(answers, dict):
        raise ValueError("invalid recorded QA answers")
    mode = answers.get("commit_mode")
    kinds = {
        "each": "commit",
        "grouped": "commit",
        "all": "commit",
        "stage": "stage",
        "unset": "unset",
        None: "missing",
        "": "missing",
    }
    kind = kinds.get(mode) if mode is None or isinstance(mode, str) else None
    if kind is None:
        raise ValueError("invalid recorded commit mode")
    committing = kind == "commit"
    # A clean merge-only run can publish its merge before the user has chosen how to handle fixes.
    requires_clean_candidate = committing or kind == "unset"
    base = decisions.get("qa-suite-base", {}).get("value")
    if base is None and "checkout-head" in decisions:
        # A clean target merge can finish before dispatch and must still be in the QA range.
        base = _sha(decisions["checkout-head"]["value"], "decisions.checkout-head.value")
    if base is None and (record["scope"].get("entry") == "comment" or record["scope"].get("pr") == "n/a"):
        base = record["frozen_head"]
    return QaPolicy(kind, committing, requires_clean_candidate, base)


def _qa_policy(
    record: RunRecord, run_dir: Path | None, *, root: Path | None = None, untracked: dict[str, bool] | None = None
) -> QaPolicy:
    """Add Git-observed fixes and documentation scope to the recorded selection."""
    selection = _qa_selection(record)
    if root is None:
        return selection
    if untracked is None:
        if run_dir is None:
            raise ValueError("QA checkout policy requires a run directory")
        prior = _read_suite_snapshot(run_dir / _SUITE_SNAPSHOT).get("untracked", {})
        untracked = {name: prior.get(name, False) for name in _qa_untracked_paths(root)}
    byproducts = frozenset(name for name, excluded in untracked.items() if excluded is True)
    inputs = untracked.keys() - byproducts
    cached = _suite_git(root, "diff", "--cached", "--no-ext-diff", "--name-only", "--no-renames", "-z", "HEAD", "--")
    staged = {os.fsdecode(path) for path in cached.split(b"\0")[:-1]}
    tracked = staged | _suite_tracked_changes(root, "HEAD", submodules=True)
    pending = frozenset(inputs | tracked)
    answer_required = selection.kind == "unset" and bool(pending)
    fix_action = "clean" if not pending else "commit" if selection.committing else "stage"

    tracked_range = _qa_range(root, selection.base)
    range_paths, gitlinks = (set(), set()) if tracked_range is None else (tracked_range[0] | inputs, tracked_range[1])
    lint_paths, lint_error = _qa_lint_evidence(record)
    # Git can report an embedded repository as one untracked path, even if it is named like a document.
    nondocs = frozenset(
        path
        for path in range_paths | lint_paths
        if path in gitlinks or not _is_suite_doc(path) or (path in inputs and (root / path).is_dir())
    )
    range_nondocs = nondocs & range_paths
    configured_doctests = bool(range_paths) and not range_nondocs and _pytest_config_uses_doctests(root)
    return replace(
        selection,
        pending_paths=pending,
        byproduct_paths=byproducts,
        untracked_paths=frozenset(inputs),
        answer_required=answer_required,
        fix_action=fix_action,
        base_is_ancestor=tracked_range is not None,
        docs_only=bool(range_paths) and not range_nondocs and not configured_doctests,
        configured_doctests=configured_doctests,
        range_nondocs=range_nondocs,
        lint_nondocs=nondocs & lint_paths,
        lint_error=lint_error,
    )


def _validate_qa_answer(before: RunRecord, after: RunRecord) -> None:
    """Accept only the missing concrete answer while preserving all other selections."""
    try:
        if _qa_policy(before, None).kind != "unset":
            raise ValueError("Commit mode answer already recorded or unavailable")
        previous = before["decisions"]["step-3d-answers"]["value"]
        proposed = after["decisions"]["step-3d-answers"]["value"]
        if _qa_policy(after, None).kind not in {"commit", "stage"} or proposed != {
            **previous,
            "commit_mode": proposed["commit_mode"],
        }:
            raise ValueError("expected one commit-mode answer and the original selection")
    except ValueError as exc:
        raise RunRecordError(Reason.INVALID, str(exc)) from exc


def _require_qa_answer(policy: QaPolicy, *, reviewed_fixes: bool = False, lint_paths: set[str] | None = None) -> None:
    """Ask for a commit mode and identify untracked inputs outside reviewed QA fixes."""
    external = policy.untracked_paths - lint_paths if lint_paths is not None else policy.untracked_paths
    untracked_only = policy.pending_paths == policy.untracked_paths
    if policy.answer_required and external and (lint_paths is not None or (untracked_only and not reviewed_fixes)):
        paths = ", ".join(map(ascii, sorted(external)))
        raise ValueError(
            f"untracked inputs not written by the suite: {paths} "
            "(commit them if they are test inputs, otherwise remove them)"
        )
    if policy.answer_required:
        raise ValueError("qa-commit-mode-required: record the commit-mode answer for the pending fixes")


def _observed_lint_paths(record: RunRecord, attempt: int) -> set[str]:
    """Read the recorded attribution for the returned lint attempt."""
    paths = record["decisions"].get(f"qa-lint-paths-{attempt}", {}).get("value")
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        raise ValueError(f"missing Git-observed paths for lint attempt {attempt}")
    return set(paths)


def _run_qa_commit_policy(args: argparse.Namespace) -> int:
    """Print the Git-observed QA fix action for the current checkout."""
    try:
        root = None if args.report == "selection" else _suite_root()
        record = load_record(args.run_dir)
        policy = _qa_policy(record, args.run_dir, root=root)
        lint_paths = _observed_lint_paths(record, args.lint) if args.lint is not None else None
        _require_qa_answer(policy, reviewed_fixes=not args.report, lint_paths=lint_paths)
        # A stage selection still governs the report when there are no pending fixes at closeout.
        action = "stage" if args.report and policy.kind == "stage" else policy.fix_action
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(exc, file=sys.stderr)
        return 1
    sys.stdout.buffer.write(f"{action}\n".encode("ascii"))
    return 0


def _require_qa_base(policy: QaPolicy) -> str:
    """Require the originally recorded base to bound the current checkout."""
    if policy.base is None:
        raise ValueError("requires a recorded implementation base")
    if not policy.base_is_ancestor:
        raise ValueError("requires an implementation base ancestral to HEAD")
    return policy.base


def _run_qa_scope(args: argparse.Namespace) -> int:
    """Record the Git-backed QA scope before emitting the same value as JSON."""
    try:
        policy = _qa_policy(load_record(args.run_dir), args.run_dir, root=_suite_root())
        payload = {"scope": args.change_scope, "base": _require_qa_base(policy), "docs_only": policy.docs_only}
        set_decision(args.run_dir, "qa-suite-scope", payload, step="lint-qa-gate")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"qa-scope-unavailable: {exc}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write((json.dumps(payload) + "\n").encode("ascii"))
    return 0


def _require_suite_skip(record: RunRecord, policy: QaPolicy) -> None:
    """Check that the recorded evidence and current policy allow a suite skip."""
    qa = record["decisions"].get("qa-suite-scope", {}).get("value", {})
    if not isinstance(qa, dict) or qa.get("scope") not in _QA_CHANGE_SCOPES:
        raise ValueError("suite skip requires recorded QA scope")
    if policy.lint_error:
        raise ValueError(policy.lint_error)
    if policy.lint_nondocs:
        paths = ", ".join(map(ascii, sorted(policy.lint_nondocs)))
        raise ValueError(f"suite skip refused: lint changed non-documentation paths {paths}")
    if policy.base != qa.get("base"):
        raise ValueError("suite skip requires a recorded implementation base")
    try:
        _require_qa_base(policy)
    except ValueError as exc:
        raise ValueError(f"suite skip {exc}") from exc
    if policy.range_nondocs:
        raise ValueError(
            "suite skip requires a documentation-only final range; "
            f"found {', '.join(map(ascii, sorted(policy.range_nondocs)))}"
        )
    if policy.configured_doctests:
        raise ValueError("suite skip refused: pytest is configured to collect doctests")
    if not policy.docs_only:
        raise ValueError("suite skip requires a nonempty documentation-only final range")


def _validate_suite_result(record: RunRecord, value: dict[str, Any]) -> None:
    """Keep a deliberate skip or a completed result tied to its originating state."""
    try:
        if value.get("status") == "skipped":
            _require_no_suite_attempt(record)
        if value.get("status") == "finished" and "attempt" in value:
            pending = record["decisions"].get("full-suite-result", {}).get("value")
            _require_pending_suite_attempt(pending, value["attempt"])
    except ValueError as exc:
        raise RunRecordError(Reason.INVALID, str(exc)) from exc


def _require_pending_suite_attempt(receipt: object, attempt: object) -> None:
    """Require the attempt ID to identify the pending suite run."""
    result = receipt if isinstance(receipt, dict) else {}
    if not isinstance(attempt, str) or not re.fullmatch(r"[a-f0-9]{32}", attempt):
        raise ValueError("invalid suite attempt ID")
    if result.get("status") != "pending" or result.get("attempt") != attempt:
        raise ValueError("suite result does not belong to the pending attempt")


def _bound_suite_tree(root: Path, run_dir: Path, phase: str, attempt: str | None = None) -> str:
    """Capture or verify candidate bytes and distinguish new suite outputs from candidate inputs."""
    record = load_record(run_dir)
    receipt = record["decisions"].get("full-suite-result", {}).get("value")
    if phase == "push":
        selection = _qa_policy(record, None)
        if selection.kind == "stage":
            return ""
        if not selection.requires_clean_candidate:
            raise ValueError("push requires a recorded commit mode")
        if receipt is None:
            _require_qa_answer(_qa_policy(record, run_dir, root=root))
            raise ValueError("no completed full-suite result or deliberate skip for this candidate")
    if phase == "resume" and receipt is None:
        return ""
    if phase == "skip":
        _require_no_suite_attempt(record)

    snapshot = run_dir / _SUITE_SNAPSHOT
    identity, entries, visible, before = _capture_suite_candidate(root, snapshot, phase)
    _check_suite_attempt(phase, receipt, attempt, before)
    status = receipt.get("status") if isinstance(receipt, dict) else None
    if phase != "finish":
        skip = phase == "skip" or (phase in {"push", "resume"} and status == "skipped")
        policy = _qa_policy(record, run_dir, root=root, untracked=visible)
        if phase == "push" and policy.base_is_ancestor:
            _require_materialized_range(root, _require_qa_base(policy), entries)
        _require_suite_policy(policy, phase, record, skip=skip)
    _bind_suite_candidate(snapshot, phase, identity, entries, visible, before, attempt)
    if phase == "skip":
        set_decision(run_dir, "full-suite-result", {"status": "skipped", "tree": identity}, step="lint-qa-gate")
    _check_suite_receipt(phase, receipt, identity, before.get("attempt"))
    return identity


def _raw_range(root: Path, base: str, *end: str) -> Iterable[tuple[str, bytes, bytes, bytes, bytes, bytes]]:
    """Read NUL-delimited range paths, modes, object IDs and statuses."""
    raw = _suite_git(
        root,
        "diff",
        "--no-ext-diff",
        "--raw",
        "--no-abbrev",
        "--no-renames",
        "--ignore-submodules=none",
        "-z",
        base,
        *end,
        "--",
    )
    rows = raw.split(b"\0")[:-1]
    for metadata, name in zip(rows[::2], rows[1::2]):
        old_mode, mode, old_oid, oid, status = metadata[1:].split()
        yield os.fsdecode(name), old_mode, mode, old_oid, oid, status


def _require_materialized_range(
    root: Path, base: str, materialized: Iterable[str] | None = None, *, prefix: str = ""
) -> None:
    """Require checked-out gitlink revisions and visible paths in sparse checkouts."""
    changed = set()
    deleted = set()
    sparse = _git_bool(root, "core.sparseCheckout")
    for name, old_mode, mode, old_oid, oid, status in _raw_range(root, base, "HEAD"):
        if mode == b"160000":
            previous = old_oid.decode("ascii") if old_mode == b"160000" else None
            _require_gitlink_checkout(root, name, oid.decode("ascii"), previous=previous, prefix=prefix)
        elif sparse and status != b"D":
            changed.add(name)
        elif sparse and old_mode != b"160000":
            deleted.add(os.fsencode(name))
    if not sparse:
        return
    if materialized is None:
        _, materialized = _suite_tree(root, {}, prefix=prefix)
    missing = changed.difference(materialized) | {os.fsdecode(name) for name in _sparse_paths(root, deleted)}
    if missing:
        paths = ", ".join(ascii(prefix + name) for name in sorted(missing))
        location = f" -C {shlex.quote(prefix.rstrip('/'))}" if prefix else ""
        raise ValueError(
            f"suite candidate is missing paths in the push range: {paths}. "
            f"Materialize them (git{location} sparse-checkout disable) and rerun the suite gate"
        )


def _require_gitlink_checkout(root: Path, name: str, expected: str, *, previous: str | None, prefix: str) -> None:
    """Verify the checked-out gitlink revision and its sparse paths."""
    path = root / name
    display = prefix + name
    if path.resolve() != path or not (path / ".git").exists():
        operand = shlex.quote(f"./{name}" if name.startswith("-") else name)
        location = f" -C {shlex.quote(prefix.rstrip('/'))}" if prefix else ""
        raise ValueError(f"uninitialized submodule {display!r}. Run git{location} submodule update --init {operand}")
    actual = _suite_git(path, "rev-parse", "--verify", "HEAD").strip().decode("ascii")
    if actual != expected:
        raise ValueError(
            f"submodule {display!r} has HEAD {actual}, expected gitlink {expected}. Update it and rerun the suite gate"
        )
    _require_materialized_range(path, _submodule_range_base(path, previous), prefix=display + "/")


def _submodule_range_base(root: Path, previous: str | None) -> str:
    """Use the empty tree when an added or shallow submodule has no old revision."""
    if previous is not None:
        try:
            _suite_git(root, "cat-file", "-e", f"{previous}^{{tree}}")
        except subprocess.CalledProcessError:
            pass
        else:
            return previous
    return _suite_git(root, "hash-object", "-t", "tree", "--stdin", data=b"").strip().decode("ascii")


def _require_suite_policy(policy: QaPolicy, phase: str, record: RunRecord, *, skip: bool) -> None:
    """Apply the QA policy to the inputs for this suite attempt."""
    if phase in {"capture", "skip"} and policy.byproduct_paths:
        paths = ", ".join(map(ascii, sorted(policy.byproduct_paths)))
        raise ValueError(
            f"untracked suite by-products: {paths}; "
            "commit only test-input fixtures and remove other by-products before relaunch"
        )
    _require_qa_answer(policy)
    if policy.requires_clean_candidate and policy.pending:
        paths = ", ".join(map(ascii, sorted(policy.pending_paths)))
        raise ValueError(f"suite candidate has uncommitted paths: {paths}")
    if skip:
        _require_suite_skip(record, policy)


def _read_suite_snapshot(snapshot: Path, *, required: bool = False) -> dict[str, Any]:
    """Load prior candidate evidence without following a symbolic link."""
    if snapshot.is_symlink():
        raise ValueError(f"suite snapshot is a symbolic link: {snapshot}")
    try:
        payload = json.loads(snapshot.read_bytes())
    except FileNotFoundError:
        if required:
            raise
        return {}
    untracked = payload.get("untracked", {}) if isinstance(payload, dict) else None
    if not isinstance(untracked, dict) or any(type(excluded) is not bool for excluded in untracked.values()):
        raise ValueError(f"invalid suite snapshot exclusions: {snapshot}")
    return payload


def _capture_suite_candidate(
    root: Path, snapshot: Path, phase: str
) -> tuple[str, dict[str, str], dict[str, bool], dict[str, Any]]:
    """Capture tree bytes and carry forward the exclusions for a suite attempt."""
    before = _read_suite_snapshot(snapshot, required=phase not in {"capture", "skip"})
    prior = before.get("untracked", {})
    visible: dict[str, bool] = {}
    tree, entries = _suite_tree(root, visible, prior=prior, finish=phase == "finish")
    identity = f"candidate:{tree.decode('ascii')}"
    return identity, entries, visible, before


def _check_suite_attempt(phase: str, receipt: object, attempt: str | None, before: dict[str, Any]) -> None:
    """Keep candidate capture, finish and record phases on the same pending attempt."""
    if phase in {"capture", "finish", "record"} and attempt is not None:
        _require_pending_suite_attempt(receipt, attempt)
    if phase in {"finish", "record"} and attempt != before.get("attempt"):
        raise ValueError("suite attempt does not match the candidate snapshot")


def _bind_suite_candidate(
    snapshot: Path,
    phase: str,
    identity: str,
    entries: dict[str, str],
    visible: dict[str, bool],
    before: dict[str, Any],
    attempt: str | None,
) -> None:
    """Write a new snapshot or verify that the previous snapshot still describes the candidate."""
    if phase == "finish":
        new_outputs = visible.keys() - before.get("untracked", {}).keys()
        if new_outputs:
            print(f"Full-suite by-products: {', '.join(map(ascii, sorted(new_outputs)))}", file=sys.stderr)
        before["untracked"] = visible
        _write_atomic(snapshot, json.dumps(before).encode("ascii"))
    if phase in {"capture", "skip"}:
        _write_atomic(
            snapshot,
            json.dumps({"tree": identity, "entries": entries, "untracked": visible, "attempt": attempt}).encode(
                "ascii"
            ),
        )
    elif identity != before["tree"]:
        old = before["entries"]
        changed = sorted(name for name in entries.keys() | old.keys() if entries.get(name) != old.get(name))
        raise ValueError(f"suite candidate changed paths: {', '.join(map(ascii, changed))}")


def _check_suite_receipt(phase: str, receipt: object, identity: str, attempt: object) -> None:
    """Require a successful or deliberately skipped candidate where the workflow consumes it."""
    if phase not in {"push", "resume"}:
        return
    result = receipt if isinstance(receipt, dict) else {}
    status = result.get("status")
    passed = status == "finished" and type(result.get("rc")) is int and result["rc"] == 0
    if not passed and status != "skipped":
        raise ValueError("full suite has no completed pass for this candidate")
    if identity != result.get("tree"):
        raise ValueError("suite receipt identity does not match the candidate snapshot")
    if passed and (not attempt or attempt != result.get("attempt") or result.get("outcome") != "passed"):
        raise ValueError("suite pass does not match the recorded candidate attempt")


def _suite_root() -> Path:
    """Locate the checkout, removing Git's platform-specific line terminator."""
    location = _suite_git(Path.cwd(), "rev-parse", "--show-toplevel").removesuffix(b"\n")
    return Path(os.fsdecode(location.removesuffix(b"\r") if os.name == "nt" else location)).resolve()


def _qa_attempt_role(
    record: RunRecord, section: Literal["roles_spawned", "roles_returned"], role: str
) -> RoleEntry | None:
    """Find the record's latest row for a QA-gate role."""
    return next((entry for entry in record[section] if entry["role"] == role), None)


def _qa_role_in_flight(record: RunRecord, role: str) -> bool:
    """Check whether the latest dispatch lacks a matching return."""
    spawned = _qa_attempt_role(record, "roles_spawned", role)
    returned = _qa_attempt_role(record, "roles_returned", role)
    return spawned is not None and (returned is None or returned["attempt"] != spawned["attempt"])


def _qa_merge_base(base_ref: str) -> str:
    """Resolve the current merge base with the target tracking branch."""
    if not base_ref:
        raise ValueError("missing target branch for QA")
    base = _suite_git(_suite_root(), "merge-base", "HEAD", f"refs/remotes/origin/{base_ref}").strip().decode("ascii")
    return _sha(base, "QA merge base")


def _qa_resume_verdict(record: RunRecord, base_ref: str) -> dict[str, Any]:
    """Use a settled verdict only when its reviewed merge base is current."""
    result: dict[str, Any] = {
        "qa_route": "dispatch",
        "qa_blocking": None,
        "lint_in_flight": _qa_role_in_flight(record, "linting-expert"),
        "qa_refresh_lint": False,
    }
    if _qa_role_in_flight(record, "qa-specialist"):
        return {**result, "qa_route": "await"}
    returned = _qa_attempt_role(record, "roles_returned", "qa-specialist")
    if returned is None or returned["status"] != "returned":
        return result
    decision = record["decisions"].get(f"qa-verdict-{returned['attempt']}", {})
    verdict = decision.get("value")
    if decision.get("step") != "step9-qa" or not isinstance(verdict, dict):
        return result
    blocking = verdict.get("blocking")
    if type(blocking) is not int or blocking < 0:
        return result
    try:
        base_matches = verdict.get("base") == _qa_merge_base(base_ref)
    except (OSError, ValueError, subprocess.SubprocessError):
        base_matches = False
    if not base_matches:
        return {**result, "qa_refresh_lint": True}
    return {**result, "qa_route": "fix" if blocking else "suite", "qa_blocking": blocking}


def _qa_record_verdict(run_dir: Path, record: RunRecord, envelope: Path) -> None:
    """Record the blocking count with the base captured before this dispatch."""
    returned = _qa_attempt_role(record, "roles_returned", "qa-specialist")
    if returned is None or returned["status"] != "returned" or _qa_role_in_flight(record, "qa-specialist"):
        raise ValueError("QA dispatch has no current return")
    attempt = returned["attempt"]
    if envelope.name != f"qa-verdict-{attempt}.json":
        raise ValueError("QA verdict does not match the current dispatch attempt")
    reply = json.loads(_read_bounded(envelope))
    blocking = reply.get("blocking") if isinstance(reply, dict) else None
    if type(blocking) is not int or blocking < 0:
        raise ValueError("QA verdict requires a nonnegative integer blocking count")
    base = record["decisions"].get(f"qa-review-base-{attempt}", {}).get("value")
    set_decision(run_dir, f"qa-verdict-{attempt}", {"blocking": blocking, "base": base}, step="step9-qa")


def _qa_capture_verdict_base(run_dir: Path, record: RunRecord, attempt: int | None, base_ref: str) -> str:
    """Capture a base before dispatch and preserve it once the attempt is spawned."""
    if attempt is None or attempt < 1:
        raise ValueError("expected a positive QA attempt")
    spawned = _qa_attempt_role(record, "roles_spawned", "qa-specialist")
    if spawned is not None and attempt <= spawned["attempt"]:
        raise ValueError("cannot recapture the base of an already dispatched QA attempt")
    base = _qa_merge_base(base_ref)
    set_decision(run_dir, f"qa-review-base-{attempt}", base, step="step9-qa")
    return base


def _run_qa_verdict(args: argparse.Namespace) -> int:
    """Capture a QA dispatch base, store a returned verdict or print a resume route."""
    try:
        record = check_record(args.run_dir, skill="resolve")
        if args.phase == "capture":
            base = _qa_capture_verdict_base(args.run_dir, record, args.attempt, args.base_ref)
            sys.stdout.buffer.write(f"{base}\n".encode("ascii"))
        elif args.phase == "record":
            if args.value_file is None:
                raise ValueError("missing QA verdict envelope")
            _qa_record_verdict(args.run_dir, record, args.value_file)
        else:
            route = json.dumps(_qa_resume_verdict(record, args.base_ref), separators=(",", ":"))
            sys.stdout.buffer.write(f"{route}\n".encode("ascii"))
    except (OSError, ValueError, RunRecordError, subprocess.SubprocessError) as exc:
        print(f"qa-verdict-unavailable: {exc}", file=sys.stderr)
        return 1
    return 0


def _qa_reviewed_fix_paths(run_dir: Path, attempt: int) -> set[str]:
    """Read the separately reviewed QA fix paths for the current lint attempt."""
    try:
        raw = _read_bounded(run_dir / f"qa-commit-files-{attempt}.txt").decode("utf-8")
    except FileNotFoundError:
        if attempt != 1:
            return set()
        try:
            # Only the first attempt can safely adopt a pre-upgrade list with no recorded owner.
            raw = _read_bounded(run_dir / "qa-commit-files.txt").decode("utf-8")
        except FileNotFoundError:
            return set()
    return {posixpath.normpath(path.removesuffix("\r")) for path in raw.split("\n") if path}


def _run_qa_lint_paths(args: argparse.Namespace) -> int:
    """Capture pre-lint candidate entries and record the paths actually changed."""
    try:
        if args.attempt < 1:
            raise ValueError("expected a positive lint attempt")
        record = load_record(args.run_dir)
        snapshot = args.run_dir / f"qa-lint-baseline-{args.attempt}.json"
        decision = f"qa-lint-paths-{args.attempt}"
        if snapshot.is_symlink():
            raise ValueError("lint baseline is a symbolic link")
        if args.phase == "capture":
            _, entries = _suite_tree(_suite_root(), {})
            _write_atomic(snapshot, json.dumps(entries).encode("ascii"))
            return 0
        paths = record["decisions"].get(decision, {}).get("value")
        if paths is None:
            before = json.loads(snapshot.read_bytes())
            _, after = _suite_tree(_suite_root(), {})
            changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
            paths = sorted(changed - _qa_reviewed_fix_paths(args.run_dir, args.attempt))
            set_decision(args.run_dir, decision, paths, step="lint-qa-gate")
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError) as exc:
        print(f"qa-lint-paths-unavailable: {exc}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write((json.dumps(paths) + "\n").encode("ascii"))
    return 0


def _check_project_role_output_parents(canonical: Path, root: Path) -> None:
    """Refuse links in the original ancestor chain inside the project."""
    # Inspect the original components too: resolution alone hides links, including Windows junctions.
    for ancestor in canonical.parents:
        preceding = ancestor.parent.resolve()
        if preceding.is_relative_to(root) and (
            ancestor.is_symlink() or (ancestor.name != ".." and ancestor.resolve() != preceding / ancestor.name)
        ):
            raise ValueError(f"canonical deliverable has a linked parent: {ancestor}")


def _role_output_destination(canonical: Path) -> Path:
    """Resolve a handoff inside the project run trees or an initialized run directory."""
    if canonical.name in {"", ".."}:
        raise ValueError("canonical deliverable must have a file name")
    canonical = canonical.absolute()
    run_dir = canonical.parent
    parent = run_dir.resolve()
    try:
        root = _suite_root()
    except (FileNotFoundError, subprocess.CalledProcessError):
        root = None
    if root is not None and any(parent.is_relative_to(root / tree) for tree in (".temp", ".reports")):
        _check_project_role_output_parents(canonical, root)
    else:
        # A system temp path can be an alias above the run directory, but its own entry must be real.
        if run_dir.is_symlink() or parent != run_dir.parent.resolve() / run_dir.name:
            raise ValueError(f"canonical deliverable has a linked parent: {run_dir}")
        check_record(parent)
    return parent / canonical.name


def _run_role_output(args: argparse.Namespace) -> int:
    """Derive an isolated delivery path or copy a validated attempt to its handoff path."""
    try:
        if args.attempt < 1:
            raise ValueError("expected a positive dispatch attempt")
        canonical = _role_output_destination(args.canonical)
        output = canonical.with_name(f"attempt-{args.attempt}--{canonical.name}")
        if output.is_symlink() or canonical.is_symlink() or canonical.resolve() != canonical:
            raise ValueError("canonical and attempt deliverables must not be links")
        if args.phase == "path":
            sys.stdout.buffer.write(f"{output.as_posix()}\n".encode())
            return 0
        if not output.is_file():
            raise ValueError("expected a regular deliverable at the current attempt path")
        body = output.read_bytes()
        if not body.strip():
            raise ValueError("current attempt delivered an empty file")
        _write_atomic(canonical, body)
    except (OSError, RuntimeError, ValueError, RunRecordError, subprocess.SubprocessError) as exc:
        print(f"role-output-unavailable: {exc}", file=sys.stderr)
        return 1
    return 0


def _run_suite_tree(args: argparse.Namespace) -> int:
    """Print a suite snapshot identity or fail with the snapshot error."""
    try:
        root = _suite_root()
        if args.phase is None:
            tree, _ = _suite_tree(root, {})
            identity = f"candidate:{tree.decode('ascii')}"
        else:
            if args.run_dir is None:
                raise ValueError("--phase requires --run-dir")
            identity = _bound_suite_tree(root, args.run_dir, args.phase, args.attempt)
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError) as exc:
        print(f"suite-tree-unavailable: {exc}", file=sys.stderr)
        return 1
    # Prefix distinguishes this snapshot from older receipts for HEAD's committed tree.
    if identity:
        sys.stdout.buffer.write(f"{identity}\n".encode("ascii"))
    return 0


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser with one subcommand per operation."""
    parser = argparse.ArgumentParser(
        prog="run_record.py",
        description=f"Keep one durable version {VERSION} state record (run-record.json) per review or resolve run.",
        epilog="Exit codes: 0 = done, 1 = refused (one stderr line starting with the reason token), 2 = argument error",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--run-dir", type=Path, required=True, help="run directory holding run-record.json")
    skills = [skill.value for skill in Skill]

    init = commands.add_parser("init", parents=[common], help="create the record; refuses an existing one")
    init.add_argument("--skill", choices=skills, required=True, help="skill that owns the run")
    init.add_argument("--head", type=_sha_argument, required=True, help="full commit SHA the run froze")
    init.add_argument("--run-id", help="run identifier (default: the run directory name)")
    init.set_defaults(handler=_run_init)

    change = commands.add_parser("set", parents=[common], help="merge one section or record one decision")
    target = change.add_mutually_exclusive_group(required=True)
    target.add_argument("--section", help=f"section to change: {', '.join(section.value for section in Section)}")
    target.add_argument("--decision", metavar="NAME", help="decision to record; needs --step")
    change.add_argument("--step", help="step that made the decision")
    source = change.add_mutually_exclusive_group(required=True)
    source.add_argument("--value", help="JSON value given inline")
    source.add_argument("--value-file", type=Path, help="file holding the JSON value, staged with the Write tool")
    source.add_argument("--value-stdin", action="store_true", help="read the JSON value from standard input (jq -cn)")
    change.set_defaults(handler=_run_set)

    read = commands.add_parser("read", parents=[common], help="print the record, or one field, as JSON")
    read.add_argument("--section", help="top-level field to print instead of the whole record")
    read.set_defaults(handler=_run_read)

    check = commands.add_parser(
        "check",
        parents=[common],
        help=f"validate a version {VERSION} record and its expected skill and head",
        description=(
            f"Exit 0 for a valid version {VERSION} record matching the supplied --skill and --head. "
            "Exit 1 with one reason on stderr for a refused record."
        ),
    )
    check.add_argument("--skill", choices=skills, help="skill the record must belong to")
    check.add_argument(
        "--head",
        type=lambda head: _sha_argument(head) if head else head,
        help="full frozen commit SHA, or empty before the resolve checkout is pinned",
    )
    check.set_defaults(handler=_run_check)

    resume = commands.add_parser(
        "resume",
        help="check a resolve record against the Step 4 head pin, then print it",
        description=(
            "Resolve resume gate in one process: refuse an empty run directory, an unusable head pin, an unusable "
            f"record (not a version {VERSION} resolve record frozen at the pin) or a pin that differs from the recorded "
            "checkout head. Otherwise print the record exactly as read does, or each --section given, in order. "
            "A refusal prints nothing on stdout."
        ),
    )
    resume.add_argument("--run-dir", required=True, help="run directory holding run-record.json; empty is refused")
    resume.add_argument("--skill", choices=[Skill.RESOLVE.value], required=True, help="skill the record must belong to")
    resume.add_argument(
        "--pin-file", type=Path, required=True, help="Step 4 head pin file; an absent file means no pin yet"
    )
    resume.add_argument(
        "--section", action="append", help="top-level field to print instead of the whole record; repeat to print more"
    )
    resume.set_defaults(handler=_run_resume)

    suite_tree = commands.add_parser("suite-tree", help="print the content identity of the resolve suite checkout")
    suite_tree.add_argument("--run-dir", type=Path, help="run directory holding the suite snapshot")
    suite_tree.add_argument("--phase", choices=("capture", "finish", "record", "resume", "push", "skip"))
    suite_tree.add_argument("--attempt", help="pending full-suite attempt ID")
    suite_tree.set_defaults(handler=_run_suite_tree)

    commit_policy = commands.add_parser(
        "qa-commit-policy", parents=[common], help="print clean, commit or stage for QA"
    )
    commit_policy.add_argument(
        "--report",
        nargs="?",
        const="checkout",
        choices=("checkout", "selection"),
        help="honor a stage selection even when clean, or read only that selection without checking the checkout",
    )
    commit_policy.add_argument(
        "--lint", type=int, metavar="ATTEMPT", help="identify untracked inputs separately from the observed lint edits"
    )
    commit_policy.set_defaults(handler=_run_qa_commit_policy)

    qa_scope = commands.add_parser("qa-scope", parents=[common], help="record and print the checkout's QA scope")
    qa_scope.add_argument("--change-scope", choices=_QA_CHANGE_SCOPES, required=True)
    qa_scope.set_defaults(handler=_run_qa_scope)

    qa_verdict = commands.add_parser(
        "qa-verdict", parents=[common], help="bind a QA verdict to its reviewed merge base"
    )
    qa_verdict.add_argument("--phase", choices=("capture", "record", "resume"), required=True)
    qa_verdict.add_argument("--attempt", type=int)
    qa_verdict.add_argument("--base-ref", default="")
    qa_verdict.add_argument("--value-file", type=Path)
    qa_verdict.set_defaults(handler=_run_qa_verdict)

    lint_paths = commands.add_parser("qa-lint-paths", parents=[common], help="capture or record observed lint edits")
    lint_paths.add_argument("--attempt", type=int, required=True)
    lint_paths.add_argument("--phase", choices=("capture", "record"), required=True)
    lint_paths.set_defaults(handler=_run_qa_lint_paths)

    role_output = commands.add_parser("role-output", help="bind a role handoff to its dispatch attempt")
    role_output.add_argument("phase", choices=("path", "promote"))
    role_output.add_argument("--canonical", type=Path, required=True)
    role_output.add_argument("--attempt", type=int, required=True)
    role_output.set_defaults(handler=_run_role_output)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one run-record command and return its exit code.

    Args:
        argv: Command-line arguments without the program name; defaults to ``sys.argv[1:]``.

    Returns:
        0 when the command succeeded, 1 when it was refused (the reason is printed to stderr). Argument errors exit 2
        through argparse.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     main(["init", "--run-dir", tmp, "--skill", "resolve", "--head", "a" * 40, "--run-id", "run-1"])
        0
    """
    args = _build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except RunRecordError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
