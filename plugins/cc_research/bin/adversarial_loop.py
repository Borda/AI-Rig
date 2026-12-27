#!/usr/bin/env python3
"""Validate deterministic evidence for a bounded adversarial review loop.

## Purpose

Keep the review-and-fix convergence rule executable so a lifecycle owner cannot relabel self-review as independent, lose
an open finding, or continue after a terminal convergence decision. The helper computes scores from recorded findings
rather than trusting a supplied total.

## Scope

Validate one scoped ledger. Convergence halves the weighted score or better. Consecutive slow decreases, consecutive
all-new batches after baseline, or an open resolver regression stop the loop even when the score falls. A regression the
previous round already held open does not stop it again; for a linked continuation's baseline that previous round is the
bound prior's final findings, so the continuation does not re-trip its prior's stop.
It checks record shape and consistency, but does not establish that a named reviewer, revision, digest, or report
really exists; those fields are traceability evidence for an external owner to inspect.

The current schema 3 splits the ledger in two files so completed rounds are only ever appended. ``loop-ledger.json`` is
a small header (``schema_version``, ``implementation_author``, ``current_snapshot``) that the owner rewrites as the
current snapshot moves. The sibling ``loop-rounds.jsonl`` holds one round object per line in index order. A header
named ``<prefix>ledger.json`` pairs with ``<prefix>rounds.jsonl``, so a copied ``prior-loop-ledger.json`` keeps its own
round log. An absent round log means no completed round.

Schema 3 adds two rules to that layout. Every finding's evidence list carries three entries beside its ``invariant:``
line: ``found:`` (what is wrong), ``evidence:`` (the file and line, output or counterexample that proves it) and
``why:`` (the consequence if left), each a prefix followed by text beyond Unicode whitespace and U+FEFF.
A continuation may link the ledger it carries findings from through the optional header pair ``prior_ledger``
(the prior header's path, relative to this
header's directory, with ``/`` separators) and ``prior_ledger_digest`` (that ledger's ``ledger_digest``). Only an
occurrence unchanged from the latest earlier occurrence of its signature on record (the linked prior ledger's final
occurrence, or this ledger's own earlier round once the signature appears in it) may omit the three entries. Tier,
structural flag, disposition, and evidence list must match. Every prior link requires a matching continuation origin.

Schema 2 is the same layout without either rule. Ledgers started under it keep loading, validating, digesting and
passing acceptance. A schema-2 ledger with entry-free completed rounds keeps appending without entries. A new loop and a
loop with schema-3 entries in its history must use a schema-3 header (``schema-v3-required``).
Historical schema 1 kept every round inline in one rewritten JSON file; those archives stay readable through the same
loader, but a current result requires schema 2 or 3.

## Usage

Run ``python <dir>/adversarial_loop.py --ledger path/to/loop-ledger.json``, where ``<dir>`` is the directory that
ships this file: ``shared/`` in Codex Rig, ``bin/`` in each Claude plugin. Import ``read_ledger`` to read a header and
its round log once and get the object ``validate_ledger`` checks, its linked prior findings and the digest of exactly
those bytes; ``load_ledger``, ``resolve_prior`` and ``ledger_digest`` return one of the three each. ``summarize_ledger``
gives the inferred status, reason, and open-finding scores. A caller that validates a linked ledger passes the loaded
prior as the ``prior`` argument of ``validate_ledger``, ``summarize_ledger`` and ``validate_actions``; without it,
every finding must carry its entries. A caller that holds the digest and the findings of one ledger takes both from one
``read_ledger`` call, so they always describe the same bytes.

Record each completed round by writing it as one JSON object to ``loop-rounds.jsonl.rec`` beside the header, then
running the CLI with ``--append``: the staged round is validated against the earlier rounds, appended as one line, and
the staged file is deleted. Earlier rounds are never re-emitted, so a dropped or reworded round cannot slip in.

Record each round's cost beside it the same way: write one object to ``loop-metrics.jsonl.rec`` and add
``--append-metrics`` to the same call. The record has eleven fields: ``schema_version`` (2), ``kind`` (``round``), a
completed ``round``, the review ``route``, ``brief`` (``full`` or ``lean``), and ``brief_bytes``, ``duration_s``,
``tokens_in``, ``tokens_out``, ``tokens_total``, ``attested_gaps``, each ``null`` when a route cannot report it.
``tokens_total`` is the single token total a route reports without an input/output split, such as a Claude background
agent's ``subagent_tokens``. ``duration_s`` is a nonnegative number of seconds; the other five are nonnegative
integers, and ``attested_gaps`` is ``null`` after round 1 or when no attestation was written. Schema 1 records, which
carry no ``tokens_total``, stay accepted.
It is advisory data for later cost analysis and never feeds scoring, recurrence, or clean acceptance: a rejected record
only prints ``warning: metrics-rejected:<codes>`` and keeps its staged file, so the round, the progress table and the
exit status are unaffected. A second record for the same round supersedes the first (last record per round wins). Its
``route`` is ``parent`` or ``agent:``, ``bridge:``, ``codex:``, ``other:`` plus a label; any other shape only draws a
warning. ``--append`` likewise warns, never refuses, when an open finding first reported after round 1 has no
``origin:`` entry naming ``original-change``, ``earlier-snapshot``, ``resolver-edit``, ``scope-added`` or ``undated``.
``--plateau-kind`` and ``--progress`` print ``stuck``, ``whack-a-mole``, ``mixed`` or ``none`` on stderr for the
latest review after successful validation and any requested progress reconciliation.
``--long-unresolved`` prints one JSON object on stderr naming each ``medium`` or higher finding open in the latest
completed round that was also open in at least two earlier ones, matched by signature or ``invariant:`` text across
the whole ``prior_ledger`` chain, with the rounds it was open in, its ``class@component`` as a grouping hint and the
oldest ledger the chain reaches. It reports on a stopped ledger too and changes no score, status or exit code.
``--brief-arm`` prints
``full`` or ``lean`` for the reviewer-brief pilot and exits. The choice is stable per run directory name and stays
``full`` while a ``brief-arm-pause`` file sits beside the run directory. It cannot be combined with another action.

``--early-stop``, ``--require-clean`` and ``--append`` exit 1 with ``prior-signature-unresolved:<signature>`` if a
linked finding is neither carried nor independently closed at its original tier and structural flag. After validation,
``--early-stop`` prints ``eligible`` or ``not-eligible`` with its reason on stderr. Eligibility requires an active
current-schema ledger reviewed against the current snapshot with only lower-than-medium findings open. The eligibility
label alone leaves the summary and exit status unchanged and does not establish a clean result.

Use ``--require-clean`` when an acceptance gate must reject every valid non-clean outcome. Add ``--progress`` after each
completed round to print its cumulative severity table on stderr, leaving machine-readable stdout unchanged. Add
``--actions path/to/loop-actions.json`` after parent triage to bind every open finding to a resolution action. The
current schema 3 names an ``invariant:`` on every action. Recurrence uses signature, invariant or class@component
and counts the rounds of every linked earlier run. A fix whose third occurrence only those rounds complete needs a
``user-decision:`` evidence line.
Generation two or higher rules out another fix. Missing generation remains readable for older ledgers.
Schema-1 and schema-2 action records stay readable under their own evidence rules.
Other exit-1 causes are a rejected round append, unreadable or invalid ledger, prior link or actions, inconsistent
progress totals, and schema 1 or a non-clean result with ``--require-clean``.

## Outputs

Successful validation and progress reconciliation yield one JSON summary on stdout. Append, read and validation
refusals yield ``status=invalid`` and error names on stderr with exit status one. ``--require-clean`` preserves the
summary but exits one unless its reason is ``clean`` and its schema is current. Progress cells split old and new open
findings, with security and critical in separate columns and their distinct weights; no table is printed before a
completed round. After the legend, reconciliation lines separate previous dispositions and current carried, repeat-route
and new counts for all tiers and security. Inconsistent sums exit one without a table or valid summary. Action
validation checks record consistency, not whether a claimed fix or cause is true. Only
``--append`` and ``--append-metrics`` modify files: each adds one line to its log (round log, cost log) and removes its
staged record; a rejected round is kept for inspection and nothing is appended, and a rejected cost record is kept the
same way.

## Failure

The CLI exits 1 in these cases:

- ``append-rejected`` for a missing or invalid staged round, ledger read or validation failure, unsupported recording
  schema, append after a stop, unresolved prior signature, oversized log or failed write.
- ``ledger-read-failed`` for file, JSON, round-log or prior resolution errors.
- ``invalid-ledger`` for ledger validation errors, unreadable actions (``actions-read-failed``), invalid actions or
  ``prior-signature-unresolved:<signature>`` under ``--early-stop`` or ``--require-clean``. An author-only closure
  cannot discharge an open finding, even in the direct prior.
- ``progress-reconciliation-invalid`` when the requested table does not balance.
- ``--require-clean`` on schema 1 (``require-clean-schema-not-current``) or any summary reason except ``clean``.

The contract blocks clean acceptance without current-snapshot independent coverage, stops plateau and nonconverging
loops, and rejects malformed records or history that loses a stable finding. Validation of every schema replays
strictly decreasing reviews recorded past a stop introduced after them (schema 3 shipped before the slow, whack-a-mole
and resolver-edit stops), so such an archive stays valid and linkable; the summary, ``--require-clean``,
``--early-stop`` and ``--append`` still end at today's stops. Loading a linked ledger refuses a prior
ledger whose files no longer match the recorded digest (``prior-ledger-digest-mismatch``), that cannot be read or has
a symlinked path component, a non-regular file or a file larger than the read cap (``prior-ledger-unreadable``), that
does not validate (``prior-ledger-invalid``), forms a cycle (``prior-ledger-cycle``) or exceeds the link-chain cap
(``prior-ledger-chain-too-deep``).
``read_ledger`` and ``resolve_prior`` also refuse an evidence origin that names another digest than the link
(``prior-ledger-digest-conflict``) before reading the round log. With origin binding, every outgoing link needs its own
run's valid continuation origin (``prior-link-without-continuation``, ``prior-link-origin-invalid`` or
``prior-ledger-caller-run-conflict``). Scope and authority checks
for structural or severe fixes remain with the parent workflow. A repeated fix without root-cause evidence is rejected
by the optional action validation.

## Used by

Review lifecycle owners and their tests use this small helper before deciding whether to fix, stop, or request a
separately scoped review run. It deliberately contains no resume override, dispatch mechanism, or provenance API.
"""

import argparse
import errno
import hashlib
import json
import math
import os
import re
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

#: Current schema revision of the loop ledger header: the split layout, finding entries, the prior-ledger link and a
#: declared review scope on every round.
SCHEMA_VERSION = 4
#: Last schema without a round scope: finding entries and the prior-ledger link, rounds compared with the previous one.
_SCOPE_FREE_LEDGER = 3
#: Schemas whose findings carry entries and whose header may link a prior ledger.
_ENTRY_SCHEMAS = (_SCOPE_FREE_LEDGER, SCHEMA_VERSION)
#: Review scopes a schema-4 round declares: the whole change under review, or only code changed since the last round.
_SCOPES = ("full", "delta")
#: Split layout without finding entries or a prior link; ledgers started under it still grow and pass acceptance.
_LAST_ENTRY_FREE_LEDGER = 2
#: Historical single-file schema with every round inline; readable archives, never a current result.
HISTORICAL_SCHEMA_VERSION = 1
#: Revisions keeping a small header beside an append-only round log; a tuple, so an unhashable version compares safely.
_SPLIT_SCHEMA_VERSIONS = (_LAST_ENTRY_FREE_LEDGER, *_ENTRY_SCHEMAS)
#: Revisions a loop may still append rounds and cost records to, and that early stop and ``--require-clean`` accept.
_RECORDING_SCHEMA_VERSIONS = _SPLIT_SCHEMA_VERSIONS
#: Optional schema-3 and schema-4 header pair linking the prior ledger a continuation carries findings from; both or
#: neither.
_PRIOR_LINK_KEYS = {"prior_ledger", "prior_ledger_digest"}
#: Largest ledger header or round log the helper reads, in bytes; a bigger file is refused rather than read whole.
_MAX_LEDGER_FILE_BYTES = 64 * 1024 * 1024
#: Most prior links one load follows; a longer chain is refused by name instead of exhausting the recursion limit.
_MAX_PRIOR_CHAIN = 32
#: Open rounds, the latest included, after which ``--long-unresolved`` names a finding.
_LONG_UNRESOLVED_ROUNDS = 3
#: Evidence prefixes every schema-3 finding carries: what is wrong, what proves it, and the consequence if left.
_FINDING_ENTRY_PREFIXES = ("found:", "evidence:", "why:")
#: Finding fields that must match the latest earlier occurrence for a carried finding to omit its entries.
_CARRIED_FIELDS = ("tier", "structural", "disposition", "evidence")
#: An on-disk read must distinguish an unread origin from an explicitly absent one in an evidence snapshot.
_UNREAD_ORIGIN = object()
#: An entry needs text beyond Unicode White_Space and the byte-order mark U+FEFF.
_ENTRY_TEXT = re.compile(r"[^\x09-\x0d\x20\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]")
#: Allowed values for a finding's disposition field.
_DISPOSITIONS = {"open", "fixed-pending-verification", "verified-fixed", "rejected"}
#: Severity tiers a finding may carry, mapped to the weight each adds to a round's weighted score.
_TIERS = {"security": 20, "critical": 10, "high": 6, "medium": 4, "low": 2, "nit": 1}
#: Dispositions that still count as open findings and contribute to the weighted score.
_OPEN_DISPOSITIONS = {"open", "fixed-pending-verification"}

#: Score readings that leave a loop active; every other reading ends it, ``clean`` included.
_CONTINUING_READINGS = frozenset({"baseline", "converging", "slow", "delta-unconfirmed"})

#: Tiers whose open findings block an early stop; only low and nit findings may remain.
_EARLY_STOP_BLOCKING_TIERS = ("security", "critical", "high", "medium")
#: Pattern for a lowercase 64-character hex SHA-256 digest, used to validate snapshot diff digests.
_DIGEST = re.compile(r"[0-9a-f]{64}")
#: Exact set of keys permitted at the top level of a loop ledger.
_ROOT_KEYS = {"schema_version", "implementation_author", "current_snapshot", "rounds"}
#: Exact set of keys permitted in each review round record before schema 4.
_ROUND_KEYS = {"index", "reviewer", "snapshot", "report_path", "findings"}
#: Exact set of keys permitted in each schema-4 round record: the older keys plus its review scope.
_SCOPED_ROUND_KEYS = _ROUND_KEYS | {"scope"}
#: Exact set of keys permitted in a round's reviewer record.
_REVIEWER_KEYS = {"identity", "independent"}
#: Exact set of keys permitted in a snapshot record (revision plus diff digest).
_SNAPSHOT_KEYS = {"revision", "diff_digest"}
#: Exact set of keys permitted in each finding record.
_FINDING_KEYS = {"signature", "tier", "structural", "disposition", "evidence"}
#: Schema revision of the per-round cost log; the log is advisory data, never an input to scoring or clean acceptance.
METRICS_SCHEMA_VERSION = 2
#: Cost-log revisions the appender still accepts; schema 1 predates ``tokens_total``.
_METRICS_SCHEMA_VERSIONS = (1, METRICS_SCHEMA_VERSION)
#: Exact set of keys permitted in each schema 1 per-round cost record.
_METRICS_KEYS_V1 = {
    "schema_version",
    "kind",
    "round",
    "route",
    "brief",
    "brief_bytes",
    "duration_s",
    "tokens_in",
    "tokens_out",
    "attested_gaps",
}
#: Exact set of keys permitted in each current per-round cost record.
_METRICS_KEYS = _METRICS_KEYS_V1 | {"tokens_total"}
#: Reviewer-brief wordings the cost log distinguishes; ``lean`` states each item once, ``full`` is the rule's brief.
_BRIEF_ARMS = ("full", "lean")
#: Cost fields that hold a nonnegative integer, or ``None`` when the route cannot report them.
_METRICS_COUNT_FIELDS = ("brief_bytes", "tokens_in", "tokens_out", "tokens_total", "attested_gaps")
#: Name of the file a parent drops beside the run directories to pause the lean brief arm for them.
_BRIEF_PAUSE_FILE = "brief-arm-pause"
#: Exact set of keys permitted at the top level of a round-actions record.
_ACTION_ROOT_KEYS = {"schema_version", "rounds"}
#: Exact set of keys permitted in each per-round entry of the actions record.
_ACTION_ROUND_KEYS = {"index", "actions"}
#: Exact set of keys permitted in a single action taken on a finding.
_ACTION_KEYS = {"signature", "decision", "evidence", "owner", "next_action", "root_cause"}
#: Keys every root-cause analysis attached to a fix action must provide.
_ROOT_CAUSE_KEYS = {"claim", "evidence", "falsification", "rejected_alternative"}
#: Allowed decisions for an action on a finding: fix it, escalate it, or defer it.
_ACTION_DECISIONS = {"fix", "escalate", "defer"}
#: Evidence prefix naming the invariant a finding violates; together with the signature it identifies a recurrence.
_INVARIANT_PREFIX = "invariant:"
#: Evidence prefix naming a first-reported finding's source origin (earlier snapshot, resolver edit, scope, undated).
_ORIGIN_PREFIX = "origin:"
#: The origin classes a later-round finding names after ``origin:``; anything else counts as missing.
_ORIGIN_CLASSES = ("original-change", "earlier-snapshot", "resolver-edit", "scope-added", "undated")
#: Shape of a cost-log route: ``parent``, or ``agent:``/``bridge:``/``codex:``/``other:`` plus a label.
_ROUTE_SHAPE = re.compile(r"parent|(?:agent|bridge|codex|other):\S+")
#: Evidence prefixes a fix action must cover, each naming one kind of proof such as an invariant or a sibling.
_FIX_EVIDENCE_PREFIXES = (_INVARIANT_PREFIX, "original:", "consumer:", "sibling:", "source-paths:")
#: Evidence prefix recording what the user decided about a finding that linked runs already reported twice.
_USER_DECISION_PREFIX = "user-decision:"


def _text(value: object) -> bool:
    """Return whether a value is a non-empty text field."""
    return isinstance(value, str) and bool(value.strip())


def rounds_path(ledger_path: Path) -> Path:
    """Return the append-only round log that belongs to one ledger header.

    Examples:
        >>> rounds_path(Path("run") / "loop-ledger.json").name
        'loop-rounds.jsonl'
        >>> rounds_path(Path("prior-loop-ledger.json")).name
        'prior-loop-rounds.jsonl'
    """
    name = ledger_path.name
    prefix = name[: -len("ledger.json")] if name.endswith("ledger.json") else f"{ledger_path.stem}-"
    return ledger_path.with_name(f"{prefix}rounds.jsonl")


class _BoundPrior(dict[str, dict[str, Any]]):
    """Prior findings from a ledger verified against a matching continuation link."""

    def __init__(self, link: tuple[str, str], payload: dict[str, Any], earlier: "_BoundPrior | None") -> None:
        """Keep acceptance obligations separate from the direct prior's replay and entry exemptions."""
        super().__init__(_final_occurrences(payload))
        self.link = link
        self.payload = payload
        self.earlier = earlier
        # A terminal self-review can hide an earlier open finding in the final occurrences.
        obligations = {
            finding["signature"]: (finding["tier"], finding["structural"])
            for record in payload["rounds"]
            for finding in record["findings"]
            if finding["disposition"] in _OPEN_DISPOSITIONS
        }
        if earlier is not None:
            # An archived omission or reclassification must not replace the original obligation.
            obligations.update(earlier.obligations)
        self.obligations = _unmet_obligations(payload, obligations, keep_open=True)


@dataclass(frozen=True)
class LoadedLedger:
    """One ledger read from disk once: what validation checks, its linked prior, and the identity of those bytes.

    Attributes:
        payload: The ledger object ``validate_ledger`` checks; a split header gains its ``rounds`` list.
        prior: The linked prior's final occurrences, or ``None`` when the link provides no entry exemptions.
        digest: The ``ledger_digest`` of exactly ``header_bytes`` and ``log_bytes``.
        header_bytes: The header file's bytes as read.
        log_bytes: The round log's bytes as read, or ``None`` when the header has no round log on disk.
    """

    payload: object
    prior: _BoundPrior | None
    digest: str
    header_bytes: bytes
    log_bytes: bytes | None


def _check_path_components(path: Path, anchor: Path) -> None:
    """Refuse symlinks and Windows junctions in the components added to a trusted directory."""
    current = anchor
    junction_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    # Walk before resolving: removing '..' or resolving an alias would hide components the OS traverses.
    for component in path.relative_to(anchor).parts:
        current /= component
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == junction_tag:
            raise OSError(errno.ELOOP, "ledger-file-symlink", str(current))


def read_bounded_file(path: Path, *, follow_symlink: bool = False, anchor: Path | None = None) -> bytes:
    """Read a regular ledger or evidence file up to the ledger file size limit.

    The file is opened without blocking and checked through its open descriptor, so a FIFO or directory is refused
    instead of read, and a file past ``_MAX_LEDGER_FILE_BYTES`` is refused instead of read whole into memory.

    Args:
        path: The file to read.
        follow_symlink: Allow symlinks in the path. Otherwise, check the components added below the trusted anchor.
        anchor: Already resolved trusted directory from which the path was built. When omitted, resolve the file's
            parent as the trusted directory and check only the filename.

    Returns:
        The file's exact bytes.

    Raises:
        FileNotFoundError: When the file does not exist.
        OSError: When it cannot be opened or read, is a refused symlink, is not a regular file, or is too large.
    """
    if not follow_symlink:
        if anchor is None:
            anchor = path.parent.resolve()
            path = anchor / path.name
        _check_path_components(path, anchor)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    if not follow_symlink:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError(errno.EINVAL, "ledger-file-not-regular", str(path))
        chunks: list[bytes] = []
        remaining = _MAX_LEDGER_FILE_BYTES + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(descriptor)
    data = b"".join(chunks)
    if len(data) > _MAX_LEDGER_FILE_BYTES:
        raise OSError(errno.EFBIG, "ledger-file-too-large", str(path))
    return data


def _read_log(header_path: Path, *, follow_symlink: bool, anchor: Path | None = None) -> bytes | None:
    """Read the round log beside a header, or ``None`` when it does not exist; anything else unreadable raises."""
    try:
        return read_bounded_file(rounds_path(header_path), follow_symlink=follow_symlink, anchor=anchor)
    except FileNotFoundError:
        return None


def _is_split(payload: object) -> bool:
    """Return whether a parsed header uses the split layout (schema 2 or 3) with a sibling round log."""
    return isinstance(payload, dict) and payload.get("schema_version") in _SPLIT_SCHEMA_VERSIONS


def _framed_digest(header: bytes, payload: object, log: bytes | None) -> str:
    """Digest one ledger's bytes: a split header framed by its length and followed by its log, anything else alone."""
    if not _is_split(payload):
        return hashlib.sha256(header).hexdigest()
    return hashlib.sha256(len(header).to_bytes(8, "big") + header + (log or b"")).hexdigest()


def _rounds_from_bytes(log: bytes | None) -> list[object]:
    """Parse one JSON value per line from round-log bytes; an absent or empty log has no completed round.

    Line ends are read as text mode reads them, so a log written with CRLF line ends parses like its LF form.

    Examples:
        >>> _rounds_from_bytes(b'{"index": 1}\\r\\n{"index": 2}\\r\\n')
        [{'index': 1}, {'index': 2}]
        >>> _rounds_from_bytes(None)
        []
    """
    text = (log or b"").decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if not text:
        return []
    rounds: list[object] = []
    for number, line in enumerate(text.removesuffix("\n").split("\n"), start=1):
        if not line.strip():
            raise ValueError(f"rounds-line-blank:{number}")
        try:
            rounds.append(json.loads(line))
        except (ValueError, RecursionError) as error:
            raise ValueError(f"rounds-line-invalid-json:{number}") from error
    return rounds


def _assemble(payload: object, log: bytes | None) -> object:
    """Join a parsed header and its round-log bytes into the object validation checks, without following a link.

    A split-layout header (schema 2 or 3) gains the ``rounds`` list parsed from its round log; a header that also
    carries inline rounds is rejected, because two copies of history could disagree. Any other JSON value, including a
    historical schema-1 file with inline rounds, is returned unchanged for validation to accept or reject.
    """
    if not _is_split(payload):
        return payload
    if "rounds" in payload:
        raise ValueError("ledger-header-inline-rounds-forbidden")
    return {**payload, "rounds": _rounds_from_bytes(log)}


def _declares_link(payload: dict[str, Any]) -> bool:
    """Return whether a ledger object is a schema-3 header naming either key of the prior-ledger link."""
    version = payload.get("schema_version")
    return type(version) is int and version in _ENTRY_SCHEMAS and bool(_PRIOR_LINK_KEYS & payload.keys())


def _relative_link(value: object) -> bool:
    """Return whether a prior-ledger link is a relative ``/``-separated path that resolves the same way on every host.

    A colon is refused anywhere: Windows reads ``D:`` in any component as a drive that joins onto another drive, and a
    colon after a name as an alternate data stream, while POSIX reads both as plain names.

    Examples:
        >>> [_relative_link(value) for value in ("../prior-run/loop-ledger.json", "prior/loop-ledger.json")]
        [True, True]
        >>> [_relative_link(value) for value in ("/abs/loop-ledger.json", "C:loop-ledger.json", "a\\\\b.json", " ", 3)]
        [False, False, False, False, False]
        >>> [_relative_link(value) for value in ("dir/D:/prior-ledger.json", "prior/loop-ledger.json:stream")]
        [False, False]
    """
    if not isinstance(value, str) or not _text(value) or any(mark in value for mark in ("\\", "\x00", ":")):
        return False
    windows = PureWindowsPath(value)
    return not (PurePosixPath(value).is_absolute() or windows.drive or windows.root)


def _link_errors(root: dict[str, Any]) -> list[str]:
    """Return value errors for the prior-ledger keys a header names; a missing partner key is reported elsewhere."""
    errors: list[str] = []
    if "prior_ledger" in root and not _relative_link(root["prior_ledger"]):
        errors.append("prior-ledger-path-invalid")
    digest = root.get("prior_ledger_digest")
    if "prior_ledger_digest" in root and (not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None):
        errors.append("prior-ledger-digest-invalid")
    return errors


def prior_link_errors(payload: object) -> list[str]:
    """Return what is wrong with a ledger header's prior link, so a caller can refuse it before validation runs.

    A link key on a header that is not schema 3, a missing partner key and a malformed value are each named with the
    code ``validate_ledger`` reports for them; a header that names no link key has nothing wrong.

    Examples:
        >>> prior_link_errors({"schema_version": 3, "prior_ledger": "../p/loop-ledger.json"})
        ['ledger-missing-fields:prior_ledger_digest']
        >>> prior_link_errors({"schema_version": 2, "prior_ledger_digest": "0" * 64})
        ['ledger-unexpected-fields:prior_ledger_digest']
        >>> prior_link_errors({"schema_version": 3})
        []
    """
    if not isinstance(payload, dict):
        return []
    named = sorted(_PRIOR_LINK_KEYS & payload.keys())
    if not named:
        return []
    if not _declares_link(payload):
        return [f"ledger-unexpected-fields:{','.join(named)}"]
    missing = sorted(_PRIOR_LINK_KEYS - payload.keys())
    errors = [f"ledger-missing-fields:{','.join(missing)}"] if missing else []
    return errors + _link_errors(payload)


def _well_formed_link(payload: object) -> tuple[str, str] | None:
    """Return a schema-3 header's ``(relative path, digest)`` link, or ``None`` when it names none or a malformed one.

    A malformed or incomplete link resolves nothing here: ``validate_ledger`` reports it and exempts no finding.

    Examples:
        >>> link = {"prior_ledger": "../prior-run/loop-ledger.json", "prior_ledger_digest": "0" * 64}
        >>> _well_formed_link({"schema_version": 3, **link})
        ('../prior-run/loop-ledger.json', '0000000000000000000000000000000000000000000000000000000000000000')
        >>> [_well_formed_link(value) for value in ({"schema_version": 2, **link}, {"schema_version": 3})]
        [None, None]
    """
    if not isinstance(payload, dict) or not _declares_link(payload) or not _PRIOR_LINK_KEYS <= payload.keys():
        return None
    if _link_errors(payload):
        return None
    return payload["prior_ledger"], payload["prior_ledger_digest"]


def _final_occurrences(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map every signature a validated ledger recorded to its last occurrence, whatever its disposition.

    Examples:
        >>> first, last = {"signature": "a", "tier": "low"}, {"signature": "a", "tier": "nit"}
        >>> _final_occurrences({"rounds": [{"findings": [first]}, {"findings": [last]}]})
        {'a': {'signature': 'a', 'tier': 'nit'}}
    """
    return {finding["signature"]: finding for record in payload["rounds"] for finding in record["findings"]}


def _read_link_origin(path: Path) -> object:
    """Read the outgoing link's bounded evidence file beside a ledger in a resolved run directory."""
    try:
        evidence = json.loads(read_bounded_file(path.with_name("loop-evidence.json"), anchor=path.parent))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError("prior-link-origin-invalid") from error
    if not isinstance(evidence, dict):
        raise ValueError("prior-link-origin-invalid")
    return evidence.get("origin")


def _require_link_origin(path: Path, link: tuple[str, str], origin: object) -> None:
    """Require the run's continuation origin to name the linked ledger's path and digest."""
    if origin is None or origin == {"kind": "first-run", "caller_run": None, "prior_ledger_sha256": None}:
        raise ValueError("prior-link-without-continuation")
    if not isinstance(origin, Mapping) or set(origin) != {"kind", "caller_run", "prior_ledger_sha256"}:
        raise ValueError("prior-link-origin-invalid")
    caller, digest = origin["caller_run"], origin["prior_ledger_sha256"]
    if (
        origin["kind"] != "continuation"
        or not isinstance(caller, str)
        or "\x00" in caller
        or not Path(caller).is_absolute()
        or ".." in Path(caller).parts
        or not isinstance(digest, str)
        or not _DIGEST.fullmatch(digest)
    ):
        raise ValueError("prior-link-origin-invalid")
    if digest != link[1]:
        raise ValueError("prior-ledger-digest-conflict")
    target = path.parent / link[0]
    if Path(os.path.abspath(target)) != Path(caller) / "loop-ledger.json":
        raise ValueError("prior-ledger-caller-run-conflict")


def _resolve_link(path: Path, link: tuple[str, str], chain: frozenset[Path]) -> _BoundPrior:
    """Verify a schema-3 header's prior link and return the bound prior findings and payload.

    The prior's header and round log are read once, as bounded regular files without symlinks in the components added to
    the resolved directory of the linking header. The digest is compared on those bytes before parsing the rounds or
    following another link. The findings returned are the ones the digest covered. The prior ledger must itself validate
    against its own link. Any failure to parse the prior's own files is ``prior-ledger-invalid``, while a refusal of the
    prior's own link keeps its code. ``chain`` holds the prior ledgers already being resolved, so a link loop is refused
    rather than followed, and a chain longer than ``_MAX_PRIOR_CHAIN`` is refused by name. Every nested link must match
    its own run's origin.
    """
    if len(chain) >= _MAX_PRIOR_CHAIN:
        raise ValueError("prior-ledger-chain-too-deep")
    relative, recorded = link
    anchor = path.parent
    target = anchor.joinpath(*PurePosixPath(relative).parts)
    parse_error: Exception | None = None
    try:
        header = read_bounded_file(target, anchor=anchor)
        identity = target.resolve()
        try:
            payload: object = json.loads(header)
        except (ValueError, RecursionError) as error:  # bad bytes, bad JSON, an oversized integer, absurd nesting
            payload, parse_error = None, error
        log = _read_log(target, follow_symlink=False, anchor=anchor) if _is_split(payload) else None
    except (OSError, RuntimeError) as error:
        raise ValueError("prior-ledger-unreadable") from error
    if _framed_digest(header, payload, log) != recorded:
        raise ValueError("prior-ledger-digest-mismatch")
    if identity in chain:
        raise ValueError("prior-ledger-cycle")
    if parse_error is not None:
        raise ValueError("prior-ledger-invalid") from parse_error
    try:
        prior = _assemble(payload, log)
    except (ValueError, RecursionError) as error:
        raise ValueError("prior-ledger-invalid") from error
    next_link = _well_formed_link(prior)
    earlier = None
    if next_link is not None:
        _require_link_origin(identity, next_link, _read_link_origin(identity))
        earlier = _resolve_link(identity, next_link, chain | {identity})
    if not isinstance(prior, dict) or validate_ledger(prior, earlier):
        raise ValueError("prior-ledger-invalid")
    return _BoundPrior(link, prior, earlier)


def read_ledger(
    path: Path,
    origin_digest: str | None = None,
    *,
    origin: object = _UNREAD_ORIGIN,
    expected_digest: str | None = None,
    strict: bool = False,
) -> LoadedLedger:
    """Read one ledger header and its round log once, and return what validation checks with the digest of those bytes.

    The header is read and parsed first. When ``origin_digest`` is given and the header's prior link names another
    digest, the conflict is refused before the round log is read or the link followed, so a lineage conflict is never
    reported as a defect of the files behind it. The round log is read next, the digest is taken over exactly the bytes
    that were parsed (and compared with ``expected_digest`` when given), and the prior link is followed last.

    Args:
        path: The ledger header; its round log sits beside it.
        origin_digest: Optional digest to compare before reading the log. It does not by itself authorize a link.
        origin: This run's evidence origin, or ``None`` when a loaded evidence snapshot has no origin. Every link
            must match its run's origin. Read the bounded sibling ``loop-evidence.json`` when this argument is omitted
            and for each nested link.
        expected_digest: Digest the caller pinned for this ledger, or ``None``; a mismatch is refused as
            ``ledger-digest-mismatch`` before the prior link is followed.
        strict: Refuse symlinked header and round log files below the trusted run directory. Prior links always
            refuse symlinks in their added path components, regardless of how the top-level files are read.

    Returns:
        The assembled ledger, eligible linked prior findings, and the digest and bytes read.

    Raises:
        OSError: When the header or round log cannot be read, or is not a bounded regular file.
        ValueError: When either file is not valid JSON, the header duplicates its round log,
            ``prior-ledger-digest-conflict`` when ``origin_digest`` and the link name different ledgers,
            ``prior-link-without-continuation`` when a required origin is missing, ``prior-link-origin-invalid``
            when it is malformed or unreadable, ``prior-ledger-caller-run-conflict`` when it names another path,
            ``ledger-digest-mismatch`` when the bytes read differ from ``expected_digest``, or the link
            does not name a readable, matching and valid ledger (``prior-ledger-digest-mismatch``,
            ``prior-ledger-unreadable``, ``prior-ledger-invalid``, ``prior-ledger-cycle``,
            ``prior-ledger-chain-too-deep``).

    Examples:
        >>> import tempfile
        >>> header = {"schema_version": 3, "implementation_author": "a", "current_snapshot": {}}
        >>> with tempfile.TemporaryDirectory() as run:
        ...     path = Path(run) / "loop-ledger.json"
        ...     _ = path.write_text(json.dumps(header), encoding="utf-8")
        ...     loaded = read_ledger(path)
        ...     (loaded.payload["rounds"], loaded.prior, loaded.digest == ledger_digest(path))
        ([], None, True)
    """
    anchor = None
    if strict:
        anchor = path.parent.resolve()
        path = anchor / path.name
    header = read_bounded_file(path, follow_symlink=not strict, anchor=anchor)
    payload = json.loads(header)
    link = _well_formed_link(payload)
    if link is not None and origin_digest is not None and link[1] != origin_digest:
        raise ValueError("prior-ledger-digest-conflict")
    if link is not None:
        path = path.parent.resolve() / path.name
        _require_link_origin(path, link, _read_link_origin(path) if origin is _UNREAD_ORIGIN else origin)
    log = _read_log(path, follow_symlink=not strict, anchor=anchor) if _is_split(payload) else None
    digest = _framed_digest(header, payload, log)
    if expected_digest is not None and digest != expected_digest:
        raise ValueError("ledger-digest-mismatch")
    assembled = _assemble(payload, log)
    if link is None:
        return LoadedLedger(assembled, None, digest, header, log)
    prior = _resolve_link(path, link, frozenset())
    return LoadedLedger(assembled, prior, digest, header, log)


def load_ledger(path: Path) -> object:
    """Assemble the ledger object that validation checks from its on-disk files.

    A split-layout header (schema 2 or 3) gains the ``rounds`` list read from its sibling round log; a header that also
    carries inline rounds is rejected, because two copies of history could disagree. Any other JSON value, including a
    historical schema-1 file with inline rounds, is returned unchanged for validation to accept or reject. A schema-3
    header's prior link is verified while loading, but its findings never enter the returned object: ``read_ledger``
    returns them as its ``prior`` for the separate ``prior`` argument of ``validate_ledger``.

    Raises:
        OSError: When the header or round log cannot be read.
        ValueError: Every refusal ``read_ledger`` raises for the retained ledger and origin.
    """
    return read_ledger(path).payload


def resolve_prior(ledger_path: Path, origin_digest: str | None = None) -> dict[str, dict[str, Any]] | None:
    """Return the linked prior ledger's final occurrence of every signature, the ``prior`` that validation compares.

    A caller that also needs the ledger itself or its digest takes all three from one ``read_ledger`` call instead, so
    they describe the same bytes or needs origin binding. A header without an eligible prior returns ``None``,
    which exempts nothing.

    Args:
        ledger_path: Header of the ledger whose prior link is followed.
        origin_digest: Prior-ledger digest an evidence origin recorded for the same continuation, or ``None``.

    Returns:
        The prior findings keyed by signature, or ``None`` when the header has no link.

    Raises:
        OSError: When the header or round log cannot be read.
        ValueError: Every refusal ``read_ledger`` raises, ``prior-ledger-digest-conflict`` included.

    Examples:
        >>> import tempfile
        >>> header = {"schema_version": 3, "implementation_author": "a", "current_snapshot": {}}
        >>> with tempfile.TemporaryDirectory() as run:
        ...     path = Path(run) / "loop-ledger.json"
        ...     _ = path.write_text(json.dumps(header), encoding="utf-8")
        ...     resolve_prior(path, origin_digest="0" * 64) is None
        True
    """
    return read_ledger(ledger_path, origin_digest).prior


def ledger_digest(path: Path, *, anchor: Path | None = None) -> str:
    """Return the identity digest a continuation records for one ledger on disk.

    A historical single-file ledger keeps the digest of its exact bytes, so archived continuation records still verify.
    A split-layout ledger (schema 2 or 3) digests the length-framed header bytes followed by its round-log bytes, so any
    change to either file, including whitespace or the prior link, changes the identity. An absent round log contributes
    no bytes. A header that is not valid JSON is digested as its bytes. The digest follows neither the ledger's prior
    link nor filesystem symlinks below the trusted run directory, which defaults to the resolved parent of ``path``.
    """
    header = read_bounded_file(path, anchor=anchor)
    try:
        payload: object = json.loads(header)
    except (ValueError, RecursionError):
        payload = None
    log = _read_log(path, follow_symlink=False, anchor=anchor) if _is_split(payload) else None
    return _framed_digest(header, payload, log)


def _one_line(text: str) -> str:
    """Escape control characters so a warning built from record text stays one stderr line.

    Examples:
        >>> _one_line("sig\\nsecond-line")
        'sig\\\\nsecond-line'
        >>> _one_line("plain-code:x")
        'plain-code:x'
    """
    return ascii(text)[1:-1]


def _append_line(log: Path, record: dict[str, Any], *, max_bytes: int | None = None) -> None:
    """Append one JSON line, counting a needed separator toward the optional file limit."""
    line = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
    size, separator = 0, b""
    try:
        with log.open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            if size:
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    separator = b"\n"
    except FileNotFoundError:
        pass
    except OSError:
        # Metrics are advisory and historically allow appending to a write-only log.
        if max_bytes is not None:
            raise
    if max_bytes is not None and size + len(separator) + len(line) > max_bytes:
        raise ValueError("ledger-file-too-large")
    with log.open("ab") as handle:
        handle.write(separator + line)


def _staged_round(path: Path) -> dict[str, Any]:
    """Read a staged round object and report malformed or missing input by code."""
    try:
        record = json.loads(path.read_bytes())
    except OSError as error:
        raise ValueError(f"append-record-missing:{path.name}") from error
    except (ValueError, RecursionError) as error:
        raise ValueError("append-record-invalid-json") from error
    if not isinstance(record, dict):
        raise ValueError("append-record-object-required")
    return record


def _has_finding_entries(rounds: list[object]) -> bool:
    """Recognize schema-3 entry triples in an existing log even if the header now says schema 2."""
    for record in rounds:
        if not isinstance(record, dict) or not isinstance(record.get("findings"), list):
            continue
        for finding in record["findings"]:
            evidence = finding.get("evidence") if isinstance(finding, dict) else None
            if isinstance(evidence, list) and all(isinstance(item, str) for item in evidence):
                if not _missing_finding_prefixes(evidence):
                    return True
    return False


def _round_append_errors(loaded: LoadedLedger, record: dict[str, Any]) -> list[str]:
    """Check that the header may record rounds and that appending this round preserves ledger validity."""
    ledger = loaded.payload
    if not isinstance(ledger, dict) or ledger.get("schema_version") not in _RECORDING_SCHEMA_VERSIONS:
        return ["append-requires-current-schema"]
    rounds = ledger["rounds"]
    if ledger["schema_version"] == _LAST_ENTRY_FREE_LEDGER and (not rounds or _has_finding_entries(rounds)):
        return ["schema-v3-required"]
    extended = {**ledger, "rounds": [*rounds, record]}
    errors = validate_ledger(extended, loaded.prior)
    # Validation replays history past a stop introduced after it was recorded, on every schema. A fresh append never
    # may: judge the recorded rounds by today's stops. An empty log summarizes as unavailable, never as a stop.
    if not errors and rounds and _summary_from_valid(ledger, prior=loaded.prior)["status"] == "stopped":
        return ["round-after-stop"]
    if not errors and record.get("scope") != "delta" and isinstance(loaded.prior, _BoundPrior):
        over = _loop_over(_chain_rounds(ledger, len(rounds), _linked_runs(ledger, loaded.prior, ""))[0])
        if over:
            return [f"loop-over:{over}; {_LEFT}"]
    return errors or _prior_acceptance_errors(extended, loaded.prior)


def append_round(ledger_path: Path) -> list[str]:
    """Append the staged round record to the ledger's round log after validating the extended ledger.

    The owner writes one round object to ``<round log>.rec``; this action re-serializes it as one line, appends it, and
    deletes the staged file. Validation covers the whole extended ledger, so a non-contiguous index, a dropped earlier
    signature, or a round after a terminal stop is refused and nothing is appended. A schema-3 header's prior link is
    resolved first, and the staged round is judged against the linked prior findings, so only an occurrence unchanged
    from the latest earlier occurrence on record may omit its finding entries. A new loop records at schema 3: the first
    round of a schema-2 header and appends to a schema-2 header above entry-bearing history are refused
    (``schema-v3-required``). The resulting log must fit the read cap (``ledger-file-too-large``).
    """
    log = rounds_path(ledger_path)
    staged = log.with_name(f"{log.name}.rec")
    try:
        record = _staged_round(staged)
    except ValueError as error:
        return [str(error)]
    try:
        loaded = read_ledger(ledger_path)
    except (OSError, ValueError, RecursionError) as error:
        return [f"ledger-read-failed:{error}"]
    errors = _round_append_errors(loaded, record)
    if errors:
        return errors
    before = _linked_prior_round(loaded.payload, loaded.prior)
    warnings = _missing_origin_warnings(loaded.payload["rounds"] or ([before] if before else []), record)
    try:
        _append_line(log, record, max_bytes=_MAX_LEDGER_FILE_BYTES)
    except ValueError as error:
        return [str(error)]
    except OSError as error:
        return [f"append-round-write-failed:{type(error).__name__}"]
    try:
        staged.unlink()
    except OSError as error:
        print(f"warning: round-staged-record-not-removed:{type(error).__name__}", file=sys.stderr)
    for warning in warnings:
        print(f"warning: {_one_line(warning)}", file=sys.stderr)
    return []


def _missing_origin_warnings(earlier_rounds: list[dict[str, Any]], record: dict[str, Any]) -> list[str]:
    """Name open findings first reported after the baseline that carry no ``origin:`` evidence entry.

    The loop rule already requires the origin class of a later-round finding; only a handful of past reports recorded
    it, so the append action nudges without refusing. A baseline record never warns.

    Examples:
        >>> _missing_origin_warnings([], {"findings": []})
        []
    """
    if not earlier_rounds:
        return []
    still = _open_signatures(earlier_rounds[-1])
    return [
        f"round-{record['index']}-finding-origin-missing:{finding['signature']}"
        for finding in record["findings"]
        if finding["disposition"] in _OPEN_DISPOSITIONS
        and finding["signature"] not in still
        and not _origins(finding["evidence"])
    ]


def _open_signatures(record: dict[str, Any]) -> set[str]:
    """Name the findings that a round left open.

    Examples:
        >>> _open_signatures({"findings": [{"signature": "a", "disposition": "open"}]})
        {'a'}
    """
    return {finding["signature"] for finding in record["findings"] if finding["disposition"] in _OPEN_DISPOSITIONS}


def _origins(evidence: list[str]) -> set[str]:
    """Read recognized origin labels, allowing trailing evidence without masking a resolver edit.

    Examples:
        >>> _origins(["origin: Resolver-Edit (diff)", "origin:", "origin: banana"])
        {'resolver-edit'}
    """
    labels = set()
    for item in evidence:
        if item.startswith(_ORIGIN_PREFIX):
            words = item[len(_ORIGIN_PREFIX) :].split()
            if words:
                labels.add(words[0].rstrip(".,;:").casefold())
    return labels.intersection(_ORIGIN_CLASSES)


def metrics_path(ledger_path: Path) -> Path:
    """Return the append-only per-round cost log that belongs to one ledger header.

    Examples:
        >>> metrics_path(Path("run") / "loop-ledger.json").name
        'loop-metrics.jsonl'
        >>> metrics_path(Path("prior-loop-ledger.json")).name
        'prior-loop-metrics.jsonl'
    """
    rounds_name = rounds_path(ledger_path).name
    return ledger_path.with_name(f"{rounds_name[: -len('rounds.jsonl')]}metrics.jsonl")


def brief_arm(ledger_path: Path) -> str:
    """Assign the reviewer-brief wording for one run: ``lean`` or ``full``, balanced across runs and stable per run.

    The arm hashes the run directory's name, so the same run always gets the same arm and no counter file is needed. It
    only assigns wording for a pilot comparison; the parent records the brief it actually sent.

    Examples:
        >>> brief_arm(Path("2026-10-25T09-32-53Z") / "loop-ledger.json") in {"full", "lean"}
        True
        >>> brief_arm(Path("run-a") / "loop-ledger.json") == brief_arm(Path("elsewhere") / "run-a" / "loop-ledger.json")
        True
    """
    try:
        run = ledger_path.resolve().parent
        paused = (run.parent / _BRIEF_PAUSE_FILE).exists()
    except (OSError, ValueError, RuntimeError):
        # Every OS call is best-effort enrichment. Whatever it refuses (deleted working directory, symlink loop,
        # unsearchable parent, NUL byte), the arm falls back to the name as written and never raises.
        run = ledger_path.parent
        paused = False
    if paused:
        return "full"
    digest = hashlib.sha256(run.name.encode("utf-8", "surrogatepass")).hexdigest()
    return _BRIEF_ARMS[int(digest[0], 16) % 2]


def _count_or_unknown(value: object) -> bool:
    """Return whether a metric is a nonnegative integer or an honest unknown (``None``)."""
    return value is None or (type(value) is int and value >= 0)


def _seconds_or_unknown(value: object) -> bool:
    """Return whether a duration is a finite nonnegative number of seconds or an honest unknown (``None``)."""
    if type(value) is int:
        return value >= 0
    return value is None or (type(value) is float and math.isfinite(value) and value >= 0)


def _validate_metrics(record: object, completed_rounds: int) -> list[str]:
    """Check one staged metrics record: exact fields, supported version, a completed round, honest unknowns."""
    errors: list[str] = []
    stated = record.get("schema_version") if isinstance(record, dict) else None
    legacy = type(stated) is int and stated == 1
    metrics = _exact_keys(record, _METRICS_KEYS_V1 if legacy else _METRICS_KEYS, "metrics", errors)
    if metrics is None or errors:
        return errors
    if type(metrics["schema_version"]) is not int or metrics["schema_version"] not in _METRICS_SCHEMA_VERSIONS:
        errors.append("metrics-schema-version-unsupported")
    if metrics["kind"] != "round":
        errors.append("metrics-kind-invalid")
    index = metrics["round"]
    if not isinstance(index, int) or isinstance(index, bool) or not 1 <= index <= completed_rounds:
        errors.append("metrics-round-must-be-a-completed-round")
    if not _text(metrics["route"]):
        errors.append("metrics-route-required")
    if metrics["brief"] not in _BRIEF_ARMS:
        errors.append("metrics-brief-invalid")
    errors.extend(
        f"metrics-{field}-must-be-nonnegative-integer-or-null"
        for field in _METRICS_COUNT_FIELDS
        if field in metrics and not _count_or_unknown(metrics[field])
    )
    if not _seconds_or_unknown(metrics["duration_s"]):
        errors.append("metrics-duration_s-must-be-nonnegative-number-or-null")
    if index != 1 and metrics["attested_gaps"] is not None:
        errors.append("metrics-attested_gaps-only-on-round-1")
    return errors


def append_metrics(ledger_path: Path) -> list[str]:
    """Append the staged per-round cost record to the ledger's metrics log after validating it.

    The owner writes one metrics object to ``<metrics log>.rec``; this action validates it against the completed rounds
    of a valid current ledger, appends it as one line, and deletes the staged file. The log never feeds scoring,
    recurrence, or clean acceptance, so a rejected record leaves the ledger and round log untouched. A second record
    for one round supersedes the first: readers take the last record per round.
    """
    log = metrics_path(ledger_path)
    staged = log.with_name(f"{log.name}.rec")
    try:
        record = json.loads(staged.read_bytes())
    except OSError:
        return [f"append-metrics-record-missing:{staged.name}"]
    except (ValueError, RecursionError):  # bad bytes, bad JSON, an integer past the digit limit, absurd nesting
        return ["append-metrics-record-invalid-json"]
    try:
        loaded = read_ledger(ledger_path)
    except (OSError, ValueError, RecursionError) as error:
        return [f"ledger-read-failed:{error}"]
    ledger, prior = loaded.payload, loaded.prior
    if not isinstance(ledger, dict) or ledger.get("schema_version") not in _RECORDING_SCHEMA_VERSIONS:
        return ["append-metrics-requires-current-schema"]
    errors = validate_ledger(ledger, prior) or _validate_metrics(record, len(ledger["rounds"]))
    if errors:
        return errors
    record["route"] = record["route"].strip()
    try:
        _append_line(log, record)
    except OSError as error:
        return [f"append-metrics-write-failed:{type(error).__name__}"]
    try:
        staged.unlink()
    except OSError as error:
        print(f"warning: metrics-staged-record-not-removed:{type(error).__name__}", file=sys.stderr)
    if _ROUTE_SHAPE.fullmatch(record["route"]) is None:
        print(f"warning: metrics-route-not-in-vocabulary:{record['route']!a}", file=sys.stderr)
    return []


def _exact_keys(value: object, expected: set[str], name: str, errors: list[str]) -> dict[str, Any] | None:
    """Validate an object has exactly the documented JSON fields."""
    if not isinstance(value, dict):
        errors.append(f"{name}-object-required")
        return None
    missing = expected - value.keys()
    unexpected = value.keys() - expected
    if missing:
        errors.append(f"{name}-missing-fields:{','.join(sorted(str(key) for key in missing))}")
    if unexpected:
        errors.append(f"{name}-unexpected-fields:{','.join(sorted(str(key) for key in unexpected))}")
    return value


def _validate_snapshot(value: object, name: str, errors: list[str]) -> dict[str, Any] | None:
    """Validate one named immutable snapshot coordinate."""
    snapshot = _exact_keys(value, _SNAPSHOT_KEYS, name, errors)
    if snapshot is None:
        return None
    if not _text(snapshot.get("revision")):
        errors.append(f"{name}-revision-required")
    digest = snapshot.get("diff_digest")
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        errors.append(f"{name}-diff-digest-invalid")
    return snapshot


def _missing_prefixes(evidence: list[str], required: tuple[str, ...]) -> list[str]:
    """Return the required prefixes that no evidence entry begins with exactly, followed by nonblank text.

    Examples:
        >>> _missing_prefixes(["found: guard absent", "why:   "], ("found:", "evidence:", "why:"))
        ['evidence:', 'why:']
        >>> _missing_prefixes(["Found: capitalised", "found:"], ("found:",))
        ['found:']
    """
    return [
        prefix
        for prefix in required
        if not any(item.startswith(prefix) and item[len(prefix) :].strip() for item in evidence)
    ]


def _missing_finding_prefixes(evidence: list[str]) -> list[str]:
    """Return schema-3 finding prefixes without a suffix beyond Unicode whitespace and U+FEFF."""
    return [
        prefix
        for prefix in _FINDING_ENTRY_PREFIXES
        if not any(item.startswith(prefix) and _ENTRY_TEXT.search(item, len(prefix)) for item in evidence)
    ]


def _carried_unchanged(finding: dict[str, Any], carried: Mapping[str, dict[str, Any]] | None) -> bool:
    """Return whether an occurrence repeats the latest earlier occurrence of its signature on record unchanged.

    ``carried`` holds that latest occurrence: the linked prior ledger's final one, replaced by this ledger's own earlier
    round once the signature appears in it.

    Tier, structural flag, disposition, and the whole evidence list must match.

    Examples:
        >>> closed = {"signature": "s", "tier": "low", "structural": False, "disposition": "verified-fixed"}
        >>> closed["evidence"] = ["closure proof"]
        >>> [_carried_unchanged(closed, {"s": closed}), _carried_unchanged(closed, None)]
        [True, False]
        >>> _carried_unchanged({**closed, "disposition": "open"}, {"s": closed})
        False
    """
    earlier = carried.get(finding["signature"]) if carried is not None else None
    return earlier is not None and all(finding.get(field) == earlier.get(field) for field in _CARRIED_FIELDS)


def _finding_entry_errors(
    finding: dict[str, Any], round_index: int, carried: Mapping[str, dict[str, Any]] | None
) -> list[str]:
    """Name each of ``found:``, ``evidence:`` and ``why:`` a schema-3 finding lacks, unless it is carried unchanged.

    The caller has already checked the signature and that the evidence is a list of nonblank strings.
    """
    if _carried_unchanged(finding, carried):
        return []
    return [
        f"round-{round_index}-finding-missing-{prefix.removesuffix(':')}:{finding['signature']}"
        for prefix in _missing_finding_prefixes(finding["evidence"])
    ]


def _validate_finding(
    value: object,
    round_index: int,
    errors: list[str],
    schema_version: int = _LAST_ENTRY_FREE_LEDGER,
    carried: Mapping[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Validate one stable finding record without asserting provenance of its evidence.

    Under schema 3 the evidence must also carry ``found:``, ``evidence:`` and ``why:`` entries, unless the occurrence is
    unchanged from ``carried``, the latest earlier occurrence of each signature on record (the linked prior ledger's
    final one, or this ledger's own earlier round once the signature appears in it). Schemas 1 and 2 need no entries;
    the default keeps that schema-2 shape check for callers that validate a lone finding.
    """
    finding = _exact_keys(value, _FINDING_KEYS, f"round-{round_index}-finding", errors)
    if finding is None:
        return None
    if not _text(finding.get("signature")):
        errors.append(f"round-{round_index}-finding-signature-required")
    tier = finding.get("tier")
    if not isinstance(tier, str) or tier not in _TIERS:
        errors.append(f"round-{round_index}-finding-tier-invalid")
    if not isinstance(finding.get("structural"), bool):
        errors.append(f"round-{round_index}-finding-structural-boolean-required")
    disposition = finding.get("disposition")
    if not isinstance(disposition, str) or disposition not in _DISPOSITIONS:
        errors.append(f"round-{round_index}-finding-disposition-invalid")
    evidence = finding.get("evidence")
    if not isinstance(evidence, list) or any(not _text(item) for item in evidence):
        errors.append(f"round-{round_index}-finding-evidence-list-required")
        return finding
    if isinstance(disposition, str) and disposition in {"rejected", "verified-fixed"} and not evidence:
        errors.append(f"round-{round_index}-{disposition}-finding-evidence-required")
    if schema_version in _ENTRY_SCHEMAS and _text(finding.get("signature")):
        errors.extend(_finding_entry_errors(finding, round_index, carried))
    return finding


def _validate_rounds(
    payload: dict[str, Any], errors: list[str], carried: Mapping[str, dict[str, Any]] | None
) -> list[dict[str, Any]]:
    """Validate review-round shape, independence claims, and retained finding history.

    ``carried`` is the linked prior ledger's final occurrence of each signature, or ``None`` when nothing is exempt from
    the schema-3 finding entries.
    """
    version = payload.get("schema_version")
    schema_version = version if type(version) is int else _LAST_ENTRY_FREE_LEDGER
    value = payload.get("rounds")
    if not isinstance(value, list):
        errors.append("rounds-list-required")
        return []
    author = payload.get("implementation_author")
    author_identity = author.strip().casefold() if isinstance(author, str) else None
    prior_findings: dict[str, dict[str, Any]] = {}
    # A linked ledger exempts a carried occurrence only against the latest occurrence on record: this ledger's own
    # earlier round once the signature appeared in it, so a close recorded here makes a later open a reopen.
    carried = dict(carried) if carried is not None else None
    rounds: list[dict[str, Any]] = []
    for expected_index, value_round in enumerate(value, start=1):
        round_record = _exact_keys(
            value_round,
            _SCOPED_ROUND_KEYS if schema_version == SCHEMA_VERSION else _ROUND_KEYS,
            f"round-{expected_index}",
            errors,
        )
        if round_record is None:
            continue
        rounds.append(round_record)
        if schema_version == SCHEMA_VERSION and round_record.get("scope") not in _SCOPES:
            errors.append(f"round-{expected_index}-scope-invalid")
        index = round_record.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index != expected_index:
            errors.append("round-index-must-be-contiguous-integer")
        reviewer = _exact_keys(round_record.get("reviewer"), _REVIEWER_KEYS, f"round-{expected_index}-reviewer", errors)
        if reviewer is not None:
            identity = reviewer.get("identity")
            if not _text(identity):
                errors.append(f"round-{expected_index}-reviewer-identity-required")
            if not isinstance(reviewer.get("independent"), bool):
                errors.append(f"round-{expected_index}-reviewer-independent-boolean-required")
            elif (
                reviewer["independent"] and isinstance(identity, str) and identity.strip().casefold() == author_identity
            ):
                errors.append(f"round-{expected_index}-self-review-forbidden")
        _validate_snapshot(round_record.get("snapshot"), f"round-{expected_index}-snapshot", errors)
        if not _text(round_record.get("report_path")):
            errors.append(f"round-{expected_index}-report-path-required")
        findings_value = round_record.get("findings")
        if not isinstance(findings_value, list):
            errors.append(f"round-{expected_index}-findings-list-required")
            continue
        current_findings: dict[str, dict[str, Any]] = {}
        for value_finding in findings_value:
            finding = _validate_finding(value_finding, expected_index, errors, schema_version, carried)
            if finding is None or not _text(finding.get("signature")):
                continue
            signature = finding["signature"]
            if signature in current_findings:
                errors.append(f"round-{expected_index}-finding-signature-duplicate:{signature}")
            current_findings[signature] = finding
        for signature, prior in prior_findings.items():
            current = current_findings.get(signature)
            if current is None:
                errors.append(f"round-{expected_index}-finding-dropped:{signature}")
            elif current.get("tier") != prior.get("tier"):
                errors.append(f"round-{expected_index}-finding-tier-changed:{signature}")
            elif current.get("structural") != prior.get("structural"):
                errors.append(f"round-{expected_index}-finding-structural-changed:{signature}")
        prior_findings = current_findings
        if carried is not None:
            carried.update(current_findings)
    return rounds


def _carried_for_link(
    payload: dict[str, Any], prior: Mapping[str, dict[str, Any]] | None, errors: list[str]
) -> _BoundPrior | None:
    """Check that any entry exemption comes from a prior resolved for the ledger's header link."""
    link = _well_formed_link(payload)
    if link is None:
        return None
    if not isinstance(prior, _BoundPrior) or prior.link != link:
        errors.append("prior-link-without-continuation")
        return None
    return prior


def validate_ledger(payload: object, prior: Mapping[str, dict[str, Any]] | None = None) -> list[str]:
    """Return deterministic contract errors for one adversarial-review ledger.

    Args:
        payload: Ledger object as ``load_ledger`` assembles it; prior findings never travel inside it.
        prior: The bound prior findings from ``read_ledger`` or ``resolve_prior``. A well-formed schema-3 link
            requires the bound result for that link, and only then may unchanged occurrences omit finding entries.

    Examples:
        >>> snapshot = {"revision": "HEAD", "diff_digest": "a" * 64}
        >>> header = {"implementation_author": "author", "current_snapshot": snapshot, "rounds": []}
        >>> [validate_ledger({"schema_version": version, **header}) for version in (1, 2, 3)]
        [[], [], []]
        >>> validate_ledger({"schema_version": 2, "prior_ledger": "../p/loop-ledger.json", **header})
        ['ledger-unexpected-fields:prior_ledger']
    """
    errors: list[str] = []
    linked = isinstance(payload, dict) and _declares_link(payload)
    root = _exact_keys(payload, (_ROOT_KEYS | _PRIOR_LINK_KEYS) if linked else _ROOT_KEYS, "ledger", errors)
    if root is None:
        return errors
    version = root.get("schema_version")
    if (
        not isinstance(version, int)
        or isinstance(version, bool)
        or version not in {*_ENTRY_SCHEMAS, _LAST_ENTRY_FREE_LEDGER, HISTORICAL_SCHEMA_VERSION}
    ):
        errors.append("unsupported-schema-version")
    if not _text(root.get("implementation_author")):
        errors.append("implementation-author-required")
    _validate_snapshot(root.get("current_snapshot"), "current-snapshot", errors)
    if linked:
        errors.extend(_link_errors(root))
    rounds = _validate_rounds(root, errors, _carried_for_link(root, prior, errors))
    if not errors:
        # A ledger of any schema can hold further strictly decreasing reviews recorded before a later stop existed:
        # schema 3 shipped before the slow, whack-a-mole and resolver-edit stops. Replay them under the score stops
        # alone so the archive stays valid and linkable, while summary, acceptance and append enforce today's stops.
        summary = _summary_from_valid(root, historical=True)
        reviewed_rounds = summary["rounds"]
        if not isinstance(reviewed_rounds, list):
            raise TypeError(f"reviewed_rounds must be list, got {type(reviewed_rounds).__name__}")
        terminal_round = len(reviewed_rounds)
        if summary["reason"] == "independence-unavailable":
            author = root["implementation_author"]
            if not isinstance(author, str):
                raise TypeError(f"author must be str, got {type(author).__name__}")
            terminal_round = next(
                (
                    index
                    for index, round_record in enumerate(rounds, start=1)
                    if not _is_independent_round(round_record, author)
                ),
                0,
            )
        if summary["status"] == "stopped" and len(rounds) > terminal_round:
            errors.append("round-after-stop")
    return errors


def _is_independent_round(round_record: dict[str, Any], author: str) -> bool:
    """Return whether a structurally valid record declares non-self independent coverage."""
    reviewer = round_record.get("reviewer")
    return (
        isinstance(reviewer, dict)
        and reviewer.get("independent") is True
        and _text(reviewer.get("identity"))
        and reviewer["identity"].strip().casefold() != author.strip().casefold()
    )


def _score(round_record: dict[str, Any]) -> int:
    """Compute the weighted total of open and pending-verification findings."""
    findings = round_record["findings"]
    return sum(_TIERS[finding["tier"]] for finding in findings if finding["disposition"] in _OPEN_DISPOSITIONS)


def _reading(score: int, base: int | None, current: bool, scope: str | None = None) -> str:
    """Compare a round's score exactly with its comparable base, including the halving boundary.

    ``base`` is the score of the latest earlier round of the same review scope, or ``None`` when the round is the
    first of its scope. A delta review with nothing open is never clean: only a full review confirms the change. It
    also never turns terminal when the snapshot moves, because the full review that must follow it is a later round.

    Examples:
        >>> [_reading(score, 100, True) for score in (50, 51)]
        ['converging', 'slow']
        >>> [_reading(0, 100, True, scope) for scope in ("full", "delta")]
        ['clean', 'delta-unconfirmed']
        >>> [_reading(0, 100, False, scope) for scope in ("full", "delta")]
        ['stale-review', 'delta-unconfirmed']
    """
    if not score:
        if scope == "delta":
            return "delta-unconfirmed"
        return "clean" if current else "stale-review"
    if base is None:
        return "baseline"
    if score > base:
        return "nonconverging"
    elif score == base:
        return "plateau"
    return "slow" if 2 * score > base else "converging"


def _loop_over(rounds: list[dict[str, Any]]) -> str:
    """Name the first full review that shows a loop no longer improving, or return "" while it does.

    The rounds of all linked runs count as one series, so a continuation never starts the comparison again. The loop is
    over when a score rises, stays, or falls by less than half twice in a row. Only reviews after the latest clean one
    count. A second look at the same bytes shows no effect of a fix, so it only replaces the score to compare with.

    Examples:
        >>> def review(index, count):
        ...     found = [{"tier": "low", "disposition": "open"}] * count
        ...     return {"index": index, "snapshot": {"diff_digest": index}, "findings": found}
        >>> _loop_over([review(1, 8), review(2, 5), review(3, 6)])
        'round 3 is nonconverging (10 to 12)'
        >>> _loop_over([review(1, 8), review(2, 5), review(3, 2)])
        ''

        A review of a fix alone is not compared, and a clean review starts a new series.

        >>> _loop_over([review(1, 8), {**review(2, 1), "scope": "delta"}, review(3, 2)])
        ''
        >>> _loop_over([review(1, 8), review(2, 7), {**review(3, 1), "scope": "delta"}, review(4, 6)])
        'round 4 is plateau (14 to 12)'
        >>> _loop_over([review(1, 5), review(2, 6), review(3, 0), review(4, 9)])
        ''
    """
    full = [record for record in rounds if record.get("scope") != "delta"]
    clean = max((number for number, record in enumerate(full, 1) if not _score(record)), default=0)
    base, before, digest = None, "", None
    for record in full[clean:]:
        score = _score(record)
        if digest == record["snapshot"]["diff_digest"]:
            base = score
            continue
        digest = record["snapshot"]["diff_digest"]
        reading = _reading(score, base, True)
        if reading == before == "slow":
            reading = "plateau"
        if reading in ("nonconverging", "plateau"):
            return f"round {record['index']} is {reading} ({base} to {score})"
        base, before = score, reading
    return ""


def _linked_prior_round(payload: dict[str, Any], prior: Mapping[str, dict[str, Any]] | None) -> dict[str, Any] | None:
    """Return the bound prior's final findings as the round before a linked continuation's baseline.

    Only a prior bound to this header's own well-formed link qualifies, so an unlinked ledger, or a caller passing an
    unbound mapping, gets no earlier round and its baseline is judged on its own.

    Examples:
        >>> _linked_prior_round({"schema_version": SCHEMA_VERSION}, {"carried": {}}) is None
        True
    """
    link = _well_formed_link(payload)
    if link is None or not isinstance(prior, _BoundPrior) or prior.link != link:
        return None
    return {"findings": list(prior.values())}


def _unmet_obligations(
    payload: dict[str, Any], obligations: dict[str, tuple[str, bool]], *, keep_open: bool
) -> dict[str, tuple[str, bool]]:
    """Keep carried findings for the next ledger, but accept them as accounted for in the current one."""
    rounds = payload["rounds"]
    if not rounds or not obligations:
        return obligations
    latest = rounds[-1]
    independent = _is_independent_round(latest, payload["implementation_author"])
    # A non-independent round is terminal in a valid ledger. Any preceding verdict was independent,
    # so repeating it unchanged preserves the original review without authorizing a new closure.
    previous = {}
    if not independent and len(rounds) > 1:
        previous = {item["signature"]: item for item in rounds[-2]["findings"]}
    unmet = obligations.copy()
    for finding in latest["findings"]:
        signature = finding["signature"]
        if unmet.get(signature) != (finding["tier"], finding["structural"]):
            continue
        if finding["disposition"] in _OPEN_DISPOSITIONS:
            accounted = not keep_open
        else:
            accounted = independent or _carried_unchanged(finding, previous)
        if accounted:
            del unmet[signature]
    return unmet


def _prior_acceptance_errors(payload: dict[str, Any], prior: Mapping[str, dict[str, Any]] | None) -> list[str]:
    """Check the latest verdict against the bound chain only at continuation acceptance."""
    if not isinstance(prior, _BoundPrior) or prior.link != _well_formed_link(payload) or not payload["rounds"]:
        return []
    unmet = _unmet_obligations(payload, prior.obligations, keep_open=False)
    return [f"prior-signature-unresolved:{signature}" for signature in unmet]


def _summary_from_valid(
    payload: dict[str, Any], *, historical: bool = False, prior: Mapping[str, dict[str, Any]] | None = None
) -> dict[str, object]:
    """Infer a status from a structurally valid ledger without rerunning validation.

    A clean decision trusts the declared reviewer identity, independence, report path and recorded findings. It does not
    authenticate a reviewer or read and bind a report's contents; the accepting workflow must verify that evidence.
    ``prior`` is the bound prior of a linked continuation: its final findings stand in for the round before the
    baseline, so a resolver regression the prior already held open does not stop the continuation again.
    """
    rounds = payload["rounds"]
    if not isinstance(rounds, list):
        raise TypeError(f"rounds must be list, got {type(rounds).__name__}")
    if not rounds:
        return {"status": "stopped", "reason": "independence-unavailable", "scores": [], "rounds": []}

    author = payload["implementation_author"]
    if not isinstance(author, str):
        raise TypeError(f"author must be str, got {type(author).__name__}")
    scores: list[int] = []
    round_summaries: list[dict[str, object]] = []
    seen: set[str] = set()
    previous_kind = None
    # Per review scope: the latest score and reading, so a round meets only a comparable one. Rounds that declare no
    # scope (schemas before 4) share the one ``None`` scope and keep meeting the previous round.
    base_scores: dict[str | None, int] = {}
    base_readings: dict[str | None, str] = {}
    before_baseline = _linked_prior_round(payload, prior)
    for position, round_record in enumerate(rounds, start=1):
        if not isinstance(round_record, dict):
            raise TypeError(f"round_record must be dict, got {type(round_record).__name__}")
        if not _is_independent_round(round_record, author):
            return {
                "status": "stopped",
                "reason": "independence-unavailable",
                "scores": scores,
                "rounds": round_summaries,
            }
        findings = round_record["findings"]
        if not isinstance(findings, list):
            raise TypeError(f"findings must be list, got {type(findings).__name__}")
        counts = {tier: 0 for tier in _TIERS}
        for finding in findings:
            if finding["disposition"] in _OPEN_DISPOSITIONS:
                counts[finding["tier"]] += 1
        score = _score(round_record)
        scores.append(score)
        scope = round_record.get("scope")
        decision = _reading(
            score, base_scores.get(scope), round_record["snapshot"] == payload["current_snapshot"], scope
        )
        base_scores[scope] = score
        round_summaries.append({"index": position, "score": score, "counts": counts, "decision": decision})
        if historical and decision in _CONTINUING_READINGS:
            continue
        mix = _open_mix(round_record, seen, rounds[position - 2] if position > 1 else before_baseline)
        stop = mix.stop_reason(decision, base_readings.get(scope), previous_kind)
        if stop:
            return {"status": "stopped", "reason": stop, "scores": scores, "rounds": round_summaries}
        previous_kind, base_readings[scope] = mix.kind, decision
        for keys in _history_keys(round_record):
            seen |= keys
    return {"status": "active", "reason": round_summaries[-1]["decision"], "scores": scores, "rounds": round_summaries}


def summarize_ledger(payload: object, prior: Mapping[str, dict[str, Any]] | None = None) -> dict[str, object]:
    """Summarize a valid ledger or raise ValueError with its validation errors.

    ``prior`` is the linked prior ledger's final occurrence of each signature (``resolve_prior``), passed on to
    ``validate_ledger``. For a linked continuation it also stands in for the round before the baseline, so a resolver
    regression the prior already held open does not stop the continuation's baseline again; it never changes the summary
    of an unlinked ledger.
    """
    errors = validate_ledger(payload, prior)
    if errors:
        raise ValueError(";".join(errors))
    if not isinstance(payload, dict):
        raise TypeError(f"payload must be dict, got {type(payload).__name__}")
    return _summary_from_valid(payload, prior=prior)


def early_stop_eligibility(
    payload: dict[str, Any], prior: Mapping[str, dict[str, Any]] | None = None
) -> tuple[bool, str]:
    """Say whether the latest completed round allows stopping reviews before a clean result.

    Eligible means the ledger uses a split-layout schema (2, 3 or 4), the loop is still active, the latest round was
    independent and reviewed the current snapshot, and no security, critical, high or medium finding is open or pending
    verification. Any stop the summary already reports (clean, plateau, nonconverging, stale review, unavailable
    independence) is returned as that reason, never eligible, and the historical schema 1 is refused as
    ``--require-clean`` refuses it. The caller must pass a ledger that already passed ``validate_ledger``.

    Args:
        payload: Validated ledger with its rounds merged in.
        prior: The bound prior of a linked continuation, read the way ``summarize_ledger`` reads it.

    Returns:
        ``(eligible, reason)``; the reason is ``no-medium-or-higher`` when eligible.

    Examples:
        >>> early_stop_eligibility({"schema_version": SCHEMA_VERSION, "rounds": []})
        (False, 'independence-unavailable')
    """
    if payload["schema_version"] not in _RECORDING_SCHEMA_VERSIONS:
        return False, "schema-not-current"
    if errors := _prior_acceptance_errors(payload, prior):
        return False, errors[0]
    summary = _summary_from_valid(payload, prior=prior)
    if summary["status"] == "stopped":
        return False, str(summary["reason"])
    latest = payload["rounds"][-1]
    if latest["snapshot"] != payload["current_snapshot"]:
        return False, "stale-review"
    if latest.get("scope") == "delta":
        return False, "delta-scope"
    blocking = {
        finding["tier"]
        for finding in latest["findings"]
        if finding["disposition"] in _OPEN_DISPOSITIONS and finding["tier"] in _EARLY_STOP_BLOCKING_TIERS
    }
    if blocking:
        return False, "open-" + "+".join(tier for tier in _EARLY_STOP_BLOCKING_TIERS if tier in blocking)
    return True, "no-medium-or-higher"


def validate_actions(
    ledger: object,
    payload: object,
    prior: Mapping[str, dict[str, Any]] | None = None,
    *,
    linked_repeats: bool = True,
) -> list[str]:
    """Bind parent triage and resolution evidence to each open reviewed finding.

    Actions schema 3 counts recurrence per invariant: an action's identity is its signature plus every ``invariant:``
    evidence text in its matching ledger finding; every action invariant must also appear there after normalization.
    Identity includes keys connected transitively through earlier findings, regardless of disposition. A reworded
    invariant under a known signature and a new route-named signature under a known invariant are therefore both
    repeats. All dispositions enter history; findings sharing a key inside one round count once.
    Actions schemas 1 and 2 count signatures only, requiring root cause for a fix repeated from the previous round and
    stopping a fix after two earlier open occurrences.

    ``prior`` is the linked prior ledger's final occurrence of each signature (``resolve_prior``). It validates the
    ledger, and under actions schema 3 every round of the whole linked chain counts as an earlier round of the newest
    one: a new run does not start the count again, and rounds recorded before stay as they were accepted. A third
    occurrence reached only by counting linked rounds may still be fixed when the action records the user's decision as
    ``user-decision:`` evidence, because a continuation is where a decided redesign lands. ``linked_repeats=False``
    replays an archived result under the single-run count it was accepted by.
    """
    errors = validate_ledger(ledger, prior)
    if errors:
        return errors
    if not isinstance(ledger, dict):
        raise TypeError(f"ledger must be dict, got {type(ledger).__name__}")
    root = _exact_keys(payload, _ACTION_ROOT_KEYS, "actions", errors)
    if root is None:
        return errors
    action_version = root.get("schema_version")
    # Schema 3 is current; schemas 1 and 2 stay readable as historical records under their own evidence rules.
    if not isinstance(action_version, int) or isinstance(action_version, bool) or action_version not in {1, 2, 3}:
        errors.append("actions-schema-version-invalid")
    rounds = root.get("rounds")
    if not isinstance(rounds, list) or len(rounds) != len(ledger["rounds"]):
        errors.append("actions-rounds-mismatch")
        return errors
    # Publish each finding's key connections only after checking its whole round. Recurrence can follow historical
    # chains without treating an action's same-round sibling as an earlier occurrence.
    rounds_by_key: dict[str, set[int]] = {}
    related_keys: dict[str, set[str]] = {}
    prior_open: set[str] = set()
    for index, (review, action_value) in enumerate(zip(ledger["rounds"], rounds, strict=True), start=1):
        if index == len(rounds) and action_version == 3 and linked_repeats and isinstance(prior, _BoundPrior):
            _count_linked_rounds(ledger, prior, rounds_by_key, related_keys)
        action_keys = _validate_action_round(
            review, action_value, index, action_version, rounds_by_key, related_keys, prior_open, errors
        )
        if action_version == 3:
            action_keys = _history_keys(review)
        for keys in action_keys:
            for key in keys:
                rounds_by_key.setdefault(key, set()).add(index)
                if action_version == 3:
                    related_keys.setdefault(key, set()).update(keys)
    return errors


def _count_linked_rounds(
    ledger: dict[str, Any],
    prior: _BoundPrior,
    rounds_by_key: dict[str, set[int]],
    related_keys: dict[str, set[str]],
) -> None:
    """Enter every round of the linked earlier runs into the history, numbered 0, -1, -2 and so on, newest first."""
    earlier = [record for _, run in _linked_runs(ledger, prior, "")[:-1] for record in run["rounds"]]
    for number, record in enumerate(reversed(earlier)):
        for keys in _history_keys(record):
            for key in keys:
                rounds_by_key.setdefault(key, set()).add(-number)
                related_keys.setdefault(key, set()).update(keys)


def _validate_action_round(
    review: dict[str, Any],
    action_value: object,
    index: int,
    action_version: object,
    rounds_by_key: dict[str, set[int]],
    related_keys: dict[str, set[str]],
    prior_open: set[str],
    errors: list[str],
) -> list[set[str]]:
    """Check one round's actions against its open findings and return each action's connected identity keys."""
    action_keys: list[set[str]] = []
    action_round = _exact_keys(action_value, _ACTION_ROUND_KEYS, f"round-{index}-actions", errors)
    if action_round is None:
        return action_keys
    if action_round.get("index") != index or isinstance(action_round.get("index"), bool):
        errors.append(f"round-{index}-actions-index-invalid")
    items = action_round.get("actions")
    if not isinstance(items, list):
        errors.append(f"round-{index}-actions-list-required")
        return action_keys
    open_findings = {
        finding["signature"]: finding for finding in review["findings"] if finding["disposition"] in _OPEN_DISPOSITIONS
    }
    observed: set[str] = set()
    for value in items:
        action = _exact_keys(value, _ACTION_KEYS, f"round-{index}-action", errors)
        if action is None:
            continue
        signature = action.get("signature")
        if not _text(signature):
            errors.append(f"round-{index}-action-signature-required")
            continue
        if signature in observed:
            errors.append(f"round-{index}-action-duplicate:{signature}")
        observed.add(signature)
        finding = open_findings.get(signature)
        if finding is None:
            errors.append(f"round-{index}-action-not-open:{signature}")
            continue
        _validate_action_record(action, finding, index, action_version, errors)
        keys = _identity_keys(signature, action.get("evidence"))
        if action_version == 3:
            # Ledger evidence defines identity for both recurrence and progress; actions cannot add unseen keys.
            finding_keys = _identity_keys(signature, finding["evidence"])
            if not keys <= finding_keys:
                errors.append(f"round-{index}-action-invariant-not-in-finding:{signature}")
            keys = finding_keys
            errors.extend(_recurrence_errors(action, keys, index, rounds_by_key, related_keys))
        else:
            errors.extend(_legacy_recurrence_errors(action, index, prior_open, rounds_by_key))
        action_keys.append(keys)
    for signature in open_findings.keys() - observed:
        errors.append(f"round-{index}-action-missing:{signature}")
        action_keys.append({f"signature:{signature}"})
    prior_open.clear()
    prior_open.update(open_findings)
    return action_keys


def _validate_action_record(
    action: dict[str, Any], finding: dict[str, Any], index: int, action_version: object, errors: list[str]
) -> None:
    """Check one action's decision, evidence, ownership and root cause against the open finding it answers."""
    signature = action["signature"]
    decision = action.get("decision")
    # Read the leading number without converting unbounded evidence text to an integer.
    limited = any(
        match[1].lstrip("0") not in {"", "1"}
        for line in finding["evidence"]
        if (match := re.match(r"generation:\s*([0-9]+)\b", line, re.IGNORECASE))
    )
    if limited and decision not in ("escalate", "reject"):
        errors.append(f"round-{index}-generation-limit:{signature}")
    elif not limited and (not isinstance(decision, str) or decision not in _ACTION_DECISIONS):
        errors.append(f"round-{index}-action-decision-invalid:{signature}")
    if finding["tier"] in {"security", "critical", "high"} and decision == "defer":
        errors.append(f"round-{index}-severe-finding-must-fix-or-escalate:{signature}")
    evidence = action.get("evidence")
    if not isinstance(evidence, list) or not evidence or any(not _text(item) for item in evidence):
        errors.append(f"round-{index}-action-evidence-required:{signature}")
    else:
        kind = "fix" if decision == "fix" else "action"
        errors.extend(
            f"round-{index}-{kind}-evidence-missing:{prefix}{signature}"
            for prefix in _missing_evidence_prefixes(evidence, decision, action_version)
        )
    for field in ("owner", "next_action"):
        if not _text(action.get(field)):
            errors.append(f"round-{index}-action-{field}-required:{signature}")
    root_cause = action.get("root_cause")
    if root_cause is not None:
        cause = _exact_keys(root_cause, _ROOT_CAUSE_KEYS, f"round-{index}-root-cause", errors)
        if cause is not None:
            for field in _ROOT_CAUSE_KEYS:
                if not _text(cause.get(field)):
                    errors.append(f"round-{index}-root-cause-{field}-required:{signature}")


def _missing_evidence_prefixes(evidence: list[str], decision: object, action_version: object) -> list[str]:
    """Return the evidence prefixes an action's schema requires but its evidence lacks or leaves empty.

    Schema 3 requires an ``invariant:`` entry on every decision, so an escalated or deferred finding still has the
    identity its recurrence is counted under. A ``fix`` in schema 2 or 3 also names its original case, consumer check,
    sibling route and source paths. Schema 1 required no prefix.

    Examples:
        >>> _missing_evidence_prefixes(["original: retained case"], "escalate", 3)
        ['invariant:']
        >>> _missing_evidence_prefixes(["original: retained case"], "escalate", 2)
        []
        >>> _missing_evidence_prefixes(["invariant: arms judged", "sibling: none"], "fix", 3)
        ['original:', 'consumer:', 'source-paths:']
    """
    required: tuple[str, ...] = ()
    if decision == "fix" and action_version in {2, 3}:
        required = _FIX_EVIDENCE_PREFIXES
    elif action_version == 3:
        required = (_INVARIANT_PREFIX,)
    return _missing_prefixes(evidence, required)


def _legacy_recurrence_errors(
    action: dict[str, Any], index: int, prior_open: set[str], rounds_by_key: dict[str, set[int]]
) -> list[str]:
    """Apply the signature-only repeat and occurrence rules of actions schemas 1 and 2."""
    if action.get("decision") != "fix":
        return []
    signature = action["signature"]
    errors: list[str] = []
    if signature in prior_open and action.get("root_cause") is None:
        errors.append(f"round-{index}-repeat-root-cause-required:{signature}")
    if len(rounds_by_key.get(f"signature:{signature}", set())) >= 2:
        errors.append(f"round-{index}-third-occurrence-must-stop:{signature}")
    return errors


def _recurrence_errors(
    action: dict[str, Any],
    keys: set[str],
    index: int,
    rounds_by_key: dict[str, set[int]],
    related_keys: dict[str, set[str]],
) -> list[str]:
    """Return the repeat and third-occurrence errors for one action against every earlier round.

    The earlier occurrences are the rounds holding any key transitively connected to the action's keys by findings of
    earlier rounds. A ``fix`` of a repeat needs root-cause evidence; a ``fix`` once two earlier rounds of this run
    recorded the invariant is its third occurrence and must stop instead. When only the linked earlier runs (rounds
    numbered 0 and below) complete the count, the fix needs the user's recorded decision. Other decisions already stop
    or defer the fix.
    """
    if action.get("decision") != "fix":
        return []
    signature = action["signature"]
    connected = _connected_keys(keys, related_keys)
    earlier_rounds = set().union(*(rounds_by_key.get(key, set()) for key in connected))
    errors: list[str] = []
    if earlier_rounds and action.get("root_cause") is None:
        errors.append(f"round-{index}-repeat-root-cause-required:{signature}")
    if sum(number > 0 for number in earlier_rounds) >= 2:
        errors.append(f"round-{index}-third-occurrence-must-stop:{signature}")
    elif len(earlier_rounds) >= 2 and _missing_user_decision(action.get("evidence")):
        errors.append(f"round-{index}-linked-third-occurrence-needs-user-decision:{signature}")
    return errors


def _missing_user_decision(evidence: object) -> bool:
    """Return whether an action lacks a nonempty ``user-decision:`` line.

    Examples:
        >>> _missing_user_decision(["user-decision: redesign the reader, 2026-01-02"])
        False
        >>> _missing_user_decision(["user-decision:  "]), _missing_user_decision(None)
        (True, True)
    """
    lines = [line for line in evidence if isinstance(line, str)] if isinstance(evidence, list) else []
    return bool(_missing_prefixes(lines, (_USER_DECISION_PREFIX,)))


def _connected_keys(keys: set[str], related_keys: Mapping[str, set[str]]) -> set[str]:
    """Return the keys plus every key that findings linked to them, directly or through other keys.

    Examples:
        >>> sorted(_connected_keys({"a"}, {"a": {"b"}, "b": {"c"}, "d": {"a"}}))
        ['a', 'b', 'c']
    """
    connected = set(keys)
    pending = list(keys)
    while pending:
        neighbors = related_keys.get(pending.pop(), set()) - connected
        connected.update(neighbors)
        pending.extend(neighbors)
    return connected


def _labelled(evidence: object) -> list[tuple[str, str]]:
    """Return the ``name: value`` entries of an evidence list that have a value, blanks collapsed and case folded."""
    pairs = [item.partition(":") for item in evidence if isinstance(item, str)] if isinstance(evidence, list) else []
    return [(name.casefold(), text) for name, _, value in pairs if (text := " ".join(value.split()).casefold())]


def _place_labels(evidence: object) -> dict[str, str]:
    """Return the class and the component a finding names, either of them without the other too.

    Examples:
        >>> _place_labels(["component: Parser", "why: it fails"])
        {'component': 'parser'}
    """
    return {name: text for name, text in _labelled(evidence) if name in {"class", "component"}}


def _identity_keys(signature: str, evidence: object) -> set[str]:
    """Identify a finding by signature, each invariant and the optional class and component pair.

    The invariant text is compared with blanks collapsed and case folded, so the parent reusing the same invariant
    wording for a sibling route makes the two one recurring invariant, while the signature key still catches a reworded
    invariant on a known signature.

    Examples:
        >>> sorted(_identity_keys("route-a", ["invariant: Every  arm judged", "original: x"]))
        ['invariant:every arm judged', 'signature:route-a']
        >>> sorted(_identity_keys("route-a", ["Changed parser boundary."]))
        ['signature:route-a']
    """
    keys = {f"signature:{signature}"}
    for name, text in _labelled(evidence):
        if name == "invariant":
            keys.add(f"{_INVARIANT_PREFIX}{text}")
    labels = _place_labels(evidence)
    if "class" in labels and "component" in labels:
        keys.add(f"pair:{labels['class']}@{labels['component']}")
    return keys


def _history_keys(round_record: dict[str, Any]) -> list[set[str]]:
    """Retain every finding's identity in history, including verified-fixed and rejected findings."""
    return [_identity_keys(finding["signature"], finding["evidence"]) for finding in round_record["findings"]]


def _recurring_keys(finding: dict[str, Any]) -> set[str]:
    """Return the keys that make two findings one defect: signature and invariant, never the class@component pair."""
    keys = _identity_keys(finding["signature"], finding["evidence"])
    return {key for key in keys if not key.startswith("pair:")}


def _linked_runs(payload: dict[str, Any], prior: _BoundPrior | None, name: str) -> list[tuple[str, dict[str, Any]]]:
    """Return ``(run name, ledger)`` for every run of the linked chain, oldest first and this run last."""
    runs = [(name, payload)]
    while prior is not None:
        runs.append((PurePosixPath(prior.link[0]).parent.name or prior.link[0], prior.payload))
        prior = prior.earlier
    return runs[::-1]


def _open_rounds(history: list[tuple[str, dict[str, Any]]], keys: set[str]) -> list[dict[str, object]]:
    """Return one entry for each round that held an open finding with any of these keys, with its heaviest tier."""
    rounds: list[dict[str, object]] = []
    for run, record in history:
        matches = [
            item
            for item in record["findings"]
            if item["disposition"] in _OPEN_DISPOSITIONS and _recurring_keys(item) & keys
        ]
        if matches:
            item = max(matches, key=lambda found: _TIERS[found["tier"]])
            entry = {"ledger": run, "index": record["index"], "tier": item["tier"], "disposition": item["disposition"]}
            rounds.append(entry)
    return rounds


def long_unresolved(payload: dict[str, Any], prior: _BoundPrior | None, name: str) -> dict[str, object]:
    """List the medium or heavier findings, open now, that stayed open across several review rounds.

    Rounds are counted over this ledger and every ledger it links through ``prior_ledger``, because a continuation
    starts with one round of its own. The latest independent round of that history is the current one.

    Args:
        payload: A validated ledger.
        prior: Its bound linked prior, or ``None`` when it links none.
        name: Run name of this ledger, used to label its rounds.

    Returns:
        ``long_unresolved``, heaviest history first, and ``chain`` naming how far back the linked history reaches.

    Examples:
        >>> finding = {"signature": "s", "tier": "medium", "disposition": "open", "evidence": []}
        >>> rounds = [
        ...     {"index": n, "reviewer": {"identity": "r", "independent": True}, "findings": [finding]}
        ...     for n in (1, 2, 3)
        ... ]
        >>> report = long_unresolved({"implementation_author": "a", "rounds": rounds}, None, "run")
        >>> [(item["signature"], item["open_rounds"]) for item in report["long_unresolved"]]
        [('s', 3)]
    """
    runs = _linked_runs(payload, prior, name)
    history = [
        (run, record)
        for run, ledger in runs
        for record in ledger["rounds"]
        if _is_independent_round(record, ledger["implementation_author"])
    ]
    related: dict[str, set[str]] = {}
    for _, record in history:
        for finding in record["findings"]:
            keys = _recurring_keys(finding)
            for key in keys:
                related.setdefault(key, set()).update(keys)
    found: list[dict[str, Any]] = []
    for finding in history[-1][1]["findings"] if history else []:
        if finding["disposition"] not in _OPEN_DISPOSITIONS or _TIERS[finding["tier"]] < _TIERS["medium"]:
            continue
        rounds = _open_rounds(history, _connected_keys(_recurring_keys(finding), related))
        if len(rounds) < _LONG_UNRESOLVED_ROUNDS:
            continue
        pairs = sorted(key for key in _identity_keys(finding["signature"], finding["evidence"]) if key[:5] == "pair:")
        found.append(
            {
                "signature": finding["signature"],
                "tier": finding["tier"],
                "open_rounds": len(rounds),
                "rounds": rounds,
                "group_hint": pairs[0][5:] if pairs else None,
            }
        )
    found.sort(key=lambda item: (-item["open_rounds"], -_TIERS[item["tier"]], item["signature"]))
    return {"long_unresolved": found, "chain": {"ledgers": len(runs), "rounds": len(history), "oldest": runs[0][0]}}


#: Percent of the findings open before that may repeat before a redesign is due.
_OLD_LIMIT = 15
#: Components a redesign line names at most; more than that is no priority.
_DUE_COMPONENTS = 3
#: What is left to do once a loop is over.
_LEFT = (
    "no further full review of this design. Left: remove the logic that keeps failing, revert to the best reviewed "
    "state, or accept the open findings as documented limits. One independent check of that work is the last one"
)
_RUN_RULE = (
    "The JSON summary and plateau kind use the last run only; "
    "the end of the loop, repeats and third occurrences count across all runs."
)


@dataclass(frozen=True)
class _OpenMix:
    """Keep the regression trigger independent of the share counts.

    ``old`` counts repeats of a known problem. ``induced`` and ``missed`` count why a finding is open that was not open
    in the round before, so a repeat that came back counts there as well.
    """

    kind: str | None
    regression: bool
    old: int
    induced: int
    missed: int
    unknown: int
    excluded: int

    def stop_reason(self, reading: str, previous: str | None, previous_kind: str | None) -> str | None:
        """Preserve score stops and catch structural failures even while the score falls.

        Examples:
            >>> _OpenMix("mixed", False, 1, 0, 1, 0, 0).stop_reason("slow", "slow", "mixed")
            'plateau'
        """
        if reading not in _CONTINUING_READINGS:
            return reading
        if reading == previous == "slow":
            return "plateau"
        if self.regression:
            return "resolver-edit"
        if self.kind == previous_kind == "whack-a-mole":
            return "whack-a-mole"
        return None

    def render(self, previous: int) -> str:
        """Report exact fractions alongside rounded percentages and flag incomplete attribution.

        Examples:
            >>> _OpenMix("mixed", False, 1, 0, 1, 0, 0).render(4)
            'OLD 1/4 (25.0%), INDUCED 0/4 (0.0%), MISSED 1/4 (25.0%), above limit: OLD, MISSED'
        """
        shares = {"OLD": self.old, "INDUCED": self.induced, "MISSED": self.missed}
        parts = [f"{name} {count}/{previous} ({count / previous:.1%})" for name, count in shares.items()]
        limits = {"OLD": _OLD_LIMIT, "INDUCED": 20, "MISSED": 15}
        tripped = [name for name, count in shares.items() if count * 100 > limits[name] * previous]
        if tripped:
            parts.append("above limit: " + ", ".join(tripped))
        if self.regression:
            parts.append("resolver-edit regression")
        if self.unknown:
            parts.append(f"origin-unknown {self.unknown} included in MISSED")
        if self.excluded:
            parts.append(f"original-change {self.excluded} excluded")
        return ", ".join(parts)


def _held_regressions(previous: dict[str, Any] | None) -> set[tuple[str, str, bool]]:
    """Identify open resolver regressions by signature, tier and structural flag.

    Examples:
        >>> _held_regressions(None)
        set()
        >>> held = dict(signature="a", tier="high", structural=False, disposition="open",
        ...             evidence=["origin: resolver-edit"])
        >>> closed = dict(held, signature="b", disposition="verified-fixed")
        >>> _held_regressions({"findings": [held, closed]})
        {('a', 'high', False)}
    """
    if previous is None:
        return set()
    return {
        (finding["signature"], finding["tier"], finding["structural"])
        for finding in previous["findings"]
        if finding["disposition"] in _OPEN_DISPOSITIONS and "resolver-edit" in _origins(finding["evidence"])
    }


def _open_mix(record: dict[str, Any], seen: set[str], previous: dict[str, Any] | None) -> _OpenMix:
    """Classify open findings against earlier identities regardless of score direction.

    The regression trigger fires for an open finding with a resolver-edit origin unless the ``previous`` round already
    held an open finding with that origin and the same signature, tier and structural flag. A carried regression
    follows the recurrence rules for stuck findings. For a linked continuation's baseline, ``previous`` contains the
    bound prior's final findings. A fresh loop's baseline has no previous round and fires on any such finding. A new
    route, a closed finding that reopens, or an open one newly attributed to a resolver edit fires it in every round.

    Examples:
        >>> _open_mix({"index": 1, "findings": []}, set(), None).kind is None
        True
    """
    held = _held_regressions(previous)
    still = _open_signatures(previous) if previous else set()
    repeated = set()
    regression = False
    old = induced = missed = unknown = excluded = 0
    for finding in record["findings"]:
        if finding["disposition"] not in _OPEN_DISPOSITIONS:
            continue
        evidence = finding["evidence"]
        known = not seen.isdisjoint(_identity_keys(finding["signature"], evidence))
        repeated.add(known)
        origins = _origins(evidence)
        if "resolver-edit" in origins:
            regression |= (finding["signature"], finding["tier"], finding["structural"]) not in held
            induced += finding["signature"] not in still
        elif "original-change" in origins:
            excluded += 1
            continue
        elif finding["signature"] not in still:
            missed += 1
            unknown += origins != {"earlier-snapshot"}
        old += known
    kind = None
    if record["index"] > 1 and repeated:
        kind = "stuck" if True in repeated else "whack-a-mole"
        if len(repeated) == 2:
            kind = "mixed"
    return _OpenMix(kind, regression, old, induced, missed, unknown, excluded)


def plateau_kind(payload: dict[str, Any]) -> str | None:
    """Classify the latest comparison even if the score fell.

    ``stuck`` means every open finding repeats an invariant seen in any earlier round, including closed findings and
    new routes to known invariants. ``whack-a-mole`` means every open finding is new, so the fix closed its target
    but the touched area still hides siblings. ``mixed`` is both. Baseline and clean rounds have no kind.

    Examples:
        >>> plateau_kind({"rounds": []}) is None
        True
    """
    rounds = payload["rounds"]
    if len(rounds) < 2:
        return None
    seen: set[str] = set()
    for round_record in rounds[:-1]:
        for keys in _history_keys(round_record):
            seen |= keys
    return _open_mix(rounds[-1], seen, rounds[-2]).kind


@dataclass(frozen=True)
class _ProgressReconciliation:
    """Account for previous dispositions and partition current findings without conflating routes with survivors."""

    previous_open: int
    verified_fixed: int
    rejected: int
    still_open: int
    carried: int
    repeat_route: int
    new: int
    open_now: int

    def render(self, old: int, new: int) -> str:
        """Reject inconsistent arithmetic before describing either side of the transition."""
        if (
            self.previous_open != self.verified_fixed + self.rejected + self.still_open
            or self.carried + self.repeat_route + self.new != self.open_now
            or self.carried + self.repeat_route != old
            or self.new != new
        ):
            raise ValueError(
                "progress-reconciliation-invalid: previous dispositions or carried + repeat route + new sum"
            )
        return (
            f"previous open {self.previous_open} -> verified-fixed {self.verified_fixed}, rejected {self.rejected}, "
            f"still open {self.still_open}; carried {self.carried} + repeat route {self.repeat_route} + new {self.new} "
            f"= open now {self.open_now}"
        )


def _omitted_signatures(previous: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Name the findings open in one round that the next one does not mention.

    Examples:
        >>> held = {"findings": [{"signature": "a", "disposition": "open"}]}
        >>> _omitted_signatures(held, {"findings": []})
        ['a']
    """
    named = {finding["signature"] for finding in current["findings"]}
    return [
        finding["signature"]
        for finding in previous["findings"]
        if finding["disposition"] in _OPEN_DISPOSITIONS and finding["signature"] not in named
    ]


def _reconciliation_counts(
    previous: dict[str, Any], current: dict[str, Any], seen: set[str], tier: str | None = None
) -> _ProgressReconciliation:
    """Count surviving signatures separately from current routes matching previous open identity keys."""
    previous_open = [finding for finding in previous["findings"] if finding["disposition"] in _OPEN_DISPOSITIONS]
    previous_keys = set().union(*(_identity_keys(item["signature"], item["evidence"]) for item in previous_open))
    current_by_signature = {finding["signature"]: finding for finding in current["findings"]}
    prior = [finding for finding in previous_open if tier is None or finding["tier"] == tier]
    current_open = [
        finding
        for finding in current["findings"]
        if finding["disposition"] in _OPEN_DISPOSITIONS and (tier is None or finding["tier"] == tier)
    ]
    dispositions = [current_by_signature[item["signature"]]["disposition"] for item in prior]
    carried = repeat_route = new = 0
    for finding in current_open:
        keys = _identity_keys(finding["signature"], finding["evidence"])
        if keys & previous_keys:
            carried += 1
        elif keys & seen:
            repeat_route += 1
        else:
            new += 1
    return _ProgressReconciliation(
        previous_open=len(prior),
        verified_fixed=dispositions.count("verified-fixed"),
        rejected=dispositions.count("rejected"),
        still_open=sum(disposition in _OPEN_DISPOSITIONS for disposition in dispositions),
        carried=carried,
        repeat_route=repeat_route,
        new=new,
        open_now=len(current_open),
    )


def _comparable_round(rounds: list[dict[str, Any]], position: int) -> int | None:
    """Return the position of the latest earlier round of the same review scope.

    Examples:
        >>> _comparable_round([{"scope": "full"}, {"scope": "delta"}, {"scope": "full"}], 2)
        0
    """
    scope = rounds[position].get("scope")
    return next((index for index in range(position - 1, -1, -1) if rounds[index].get("scope") == scope), None)


def _redesign_due(
    rounds: list[dict[str, Any]], position: int, seen: set[str], mix: _OpenMix, named: dict[str, list[int]]
) -> str:
    """Name the groups that need a redesign decision, or return "" while repeats stay within their limit.

    Findings that repeat above the limit show that instance fixes do not reach the cause, whatever the score does.
    The groups are the open repeats by component, the heaviest three only; one without a component stands alone. Repeats
    of the original change are named too, although the shares leave them out: patching them one by one is the same
    mistake. ``named`` collects the rounds that named a group, so one that is named again is marked.

    Examples:
        >>> evidence = ["component: parser", "class: bounds"]
        >>> finding = {"signature": "s", "tier": "high", "disposition": "open", "evidence": evidence}
        >>> rounds = [{"index": 1, "findings": [finding]}, {"index": 2, "findings": [finding]}]
        >>> mix = _OpenMix(None, False, 1, 0, 0, 0, 0)
        >>> _redesign_due(rounds, 1, {"pair:bounds@parser"}, mix, {}).splitlines()[-1]
        '- parser: 1 open, weight 6 (bounds)'
    """
    base = _comparable_round(rounds, position)
    if base is None:
        return ""
    before = sum(finding["disposition"] in _OPEN_DISPOSITIONS for finding in rounds[base]["findings"])
    # Without an open finding before there is no share, so no limit is exceeded either.
    if not before or mix.old * 100 <= _OLD_LIMIT * before:
        return ""
    groups: dict[str, list[tuple[int, str]]] = {}
    for finding in rounds[position]["findings"]:
        keys = _identity_keys(finding["signature"], finding["evidence"])
        if finding["disposition"] not in _OPEN_DISPOSITIONS or not keys & seen:
            continue
        labels = _place_labels(finding["evidence"])
        entry = (_TIERS[finding["tier"]], labels.get("class", ""))
        groups.setdefault(labels.get("component") or f"{finding['signature']} (no component)", []).append(entry)
    lines = []
    weights = {name: sum(entry[0] for entry in entries) for name, entries in groups.items()}
    for name in sorted(weights, key=lambda name: (-weights[name], name))[:_DUE_COMPONENTS]:
        entries = groups[name]
        kinds = ", ".join(sorted({entry[1] for entry in entries} - {""}))
        text = f"- {name}: {len(entries)} open, weight {weights[name]}" + (f" ({kinds})" if kinds else "")
        if name in named:
            rounds_before = ", ".join(map(str, named[name]))
            text += f"; named before in round {rounds_before}: remove or accept as a limit, no further patch"
        named.setdefault(name, []).append(rounds[position]["index"])
        lines.append(text)
    return "\n".join(
        [
            f"Redesign due after round {rounds[position]['index']}: {mix.old} open repeats against {before} findings "
            f"open before is above {_OLD_LIMIT}%; repeats of the original change are listed, not counted. "
            "No further instance fix in these groups before the redesign consultation and the user's decision:",
            *lines,
        ]
    )


def _shares_line(rounds: list[dict[str, Any]], position: int, mix: _OpenMix) -> str:
    """Print a round's shares against the latest earlier round of its own review scope.

    A round without a declared scope (schemas before 4) meets the previous round, so its line keeps the old shape. The
    first round of a scope has nothing comparable and prints no ratio.

    Examples:
        >>> mix = _OpenMix(None, False, 0, 0, 0, 0, 0)
        >>> _shares_line([{"index": 1, "findings": []}, {"index": 2, "findings": []}], 1, mix)
        'Shares round 2: no ratio, the comparable round had no open findings'
    """
    current = rounds[position]
    scope = current.get("scope")
    base = _comparable_round(rounds, position)
    label = f"Shares round {current['index']}"
    if scope is not None:
        label += f" ({scope}, vs round {rounds[base]['index']})" if base is not None else f" ({scope})"
    if base is None:
        return f"{label}: baseline for this scope, no ratio"
    open_count = sum(finding["disposition"] in _OPEN_DISPOSITIONS for finding in rounds[base]["findings"])
    if not open_count:
        return f"{label}: no ratio, the comparable round had no open findings"
    return f"{label}: {mix.render(open_count)}"


def _completed_rounds(ledger: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the rounds of an earlier run up to the first one without an independent review, which completes nothing.

    Examples:
        >>> rounds = [{"reviewer": {"independent": True}}, {"reviewer": {"independent": False}}]
        >>> len(_completed_rounds({"rounds": rounds}))
        1
    """
    rounds = ledger["rounds"]
    ends = (index for index, record in enumerate(rounds) if not record.get("reviewer", {}).get("independent", True))
    return rounds[: next(ends, len(rounds))]


def _chain_rounds(
    payload: dict[str, Any], completed_rounds: int, runs: list[tuple[str, dict[str, Any]]]
) -> tuple[list[dict[str, Any]], str]:
    """Join the completed rounds of every linked run, numbered through, and name which run holds which rounds.

    A round recorded before scopes existed reviewed the whole change, so beside rounds with a scope it is ``full``.

    Examples:
        >>> first = {"rounds": [{"index": 1, "findings": []}, {"index": 2, "findings": []}]}
        >>> current = {"rounds": [{"index": 1, "findings": []}]}
        >>> rounds, line = _chain_rounds(current, 1, [("a", first), ("b", current)])
        >>> [record["index"] for record in rounds]
        [1, 2, 3]
        >>> line.partition('. ')[0]
        'Linked runs, one table: a = 1-2, b = 3'
    """
    rounds: list[dict[str, Any]] = []
    names = []
    for name, ledger in [*runs[:-1], (runs[-1][0] if runs else "", payload)]:
        own = ledger["rounds"][:completed_rounds] if ledger is payload else _completed_rounds(ledger)
        if own:
            first, last = len(rounds) + 1, len(rounds) + len(own)
            names.append(f"{name} = {first}" + (f"-{last}" if last > first else ""))
            rounds += [{**record, "index": number} for number, record in enumerate(own, first)]
    if any(record.get("scope") for record in rounds):
        rounds = [{**record, "scope": record.get("scope") or "full"} for record in rounds]
    if len(names) < 2:
        return rounds, ""
    return rounds, f"Linked runs, one table: {', '.join(names)}. {_RUN_RULE}"


def _render_progress(
    payload: dict[str, Any], completed_rounds: int, runs: list[tuple[str, dict[str, Any]]] | None = None
) -> str:
    """Render validated completed history, that of linked earlier runs included, with old and new open totals."""
    if not completed_rounds:
        return ""
    rounds, linked = _chain_rounds(payload, completed_rounds, runs or [])
    lines = [
        "| Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    seen: set[str] = set()
    reconciliation: list[str] = []
    due, named = "", {}
    for position, round_record in enumerate(rounds):
        counts = {tier: [0, 0] for tier in ("security", "critical", "high", "medium", "low", "nit")}
        weighted = [0, 0]
        for finding in round_record["findings"]:
            if finding["disposition"] not in _OPEN_DISPOSITIONS:
                continue
            bucket = 0 if _identity_keys(finding["signature"], finding["evidence"]) & seen else 1
            tier = finding["tier"]
            counts[tier][bucket] += 1
            weighted[bucket] += _TIERS[tier]
        cells = [str(round_record["index"]), *(f"{old} + {new}" for old, new in [*counts.values(), weighted])]
        lines.append("| " + " | ".join(cells) + " |")
        left = _omitted_signatures(rounds[position - 1], round_record) if position else []
        if position:
            mix = _open_mix(round_record, seen, rounds[position - 1])
            reconciliation.append(_shares_line(rounds, position, mix))
            due = _redesign_due(rounds, position, seen, mix, named)
        if left:
            # Only an older linked run can do this: within one ledger validation refuses an omitted signature.
            reconciliation.append(
                f"Reconciliation round {round_record['index']}: not possible, the run started without "
                f"{len(left)} finding(s) its predecessor left open."
            )
        elif position:
            total = [sum(split[bucket] for split in counts.values()) for bucket in (0, 1)]
            counts_all = _reconciliation_counts(rounds[position - 1], round_record, seen)
            all_tiers = counts_all.render(*total)
            security = _reconciliation_counts(rounds[position - 1], round_record, seen, "security").render(
                *counts["security"]
            )
            reconciliation.append(
                f"Reconciliation round {round_record['index']}: all tiers: {all_tiers}; security: {security}. "
                "old = repeat of a known invariant, not necessarily carried from the previous row; "
                "carried + repeat route + new = open now."
            )
        for keys in _history_keys(round_record):
            seen |= keys
    lines.append("")
    lines.append(
        "Cells: old + new open findings (including pending verification); old = repeat of a known invariant "
        "(signature, `invariant:` or class@component seen in any prior completed round, including closed findings), "
        "not necessarily carried from the previous row. Security and Critical count their own tiers; "
        "weights: security 20, critical 10, "
        "high 6, medium 4, low 2, nit 1. Weighted score: old weighted + new weighted."
    )
    lines.append(
        "Shares use previous open count; a schema-4 round uses the latest earlier round of its own scope instead. "
        "OLD repeats (15%), INDUCED resolver edits (20%), MISSED coverage gaps (15%). "
        "INDUCED and MISSED also count repeats that were not open in the round before. "
        "Limits trip only when exceeded. Baseline has no ratio."
    )
    lines.extend([linked] if linked else [])
    lines.extend(reconciliation)
    lines.extend([due] if due else [])
    return "\n".join(lines)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse ledger actions and enforce the standalone brief selection mode."""
    parser = argparse.ArgumentParser(description="Validate an adversarial-review convergence ledger.")
    parser.add_argument("--ledger", required=True, type=Path, help="Ledger header JSON path; rounds sit beside it.")
    parser.add_argument(
        "--require-clean", action="store_true", help="Require current schema, prior coverage and a clean summary."
    )
    parser.add_argument("--progress", action="store_true", help="Repeat the cumulative progress table on stderr.")
    parser.add_argument("--actions", type=Path, help="Validate per-finding parent actions against the ledger.")
    parser.add_argument(
        "--append",
        action="store_true",
        help="First append the staged round from <round log>.rec, refusing it unless the extended ledger is valid.",
    )
    parser.add_argument(
        "--append-metrics",
        action="store_true",
        help="After any --append, append the staged cost record from <metrics log>.rec for a completed round.",
    )
    parser.add_argument(
        "--plateau-kind",
        action="store_true",
        help="Print stuck, whack-a-mole, mixed or none on stderr for the latest round; informational only.",
    )
    parser.add_argument(
        "--long-unresolved",
        action="store_true",
        help="Print on stderr the medium or higher findings open across several rounds of the linked runs.",
    )
    parser.add_argument(
        "--early-stop",
        action="store_true",
        help="Exit 1 for unresolved prior signatures. Otherwise print eligibility and its reason on stderr.",
    )
    parser.add_argument(
        "--brief-arm",
        action="store_true",
        help="Print the pilot reviewer-brief wording (full or lean) for this run and exit; the ledger need not exist.",
    )
    args = parser.parse_args(argv)
    if args.brief_arm:
        if (
            args.append
            or args.append_metrics
            or args.require_clean
            or args.progress
            or args.plateau_kind
            or args.long_unresolved
            or args.early_stop
            or args.actions
        ):
            parser.error("--brief-arm cannot be combined with another action")
    return args


def main(argv: list[str] | None = None) -> int:
    """Emit JSON validation and optionally a cumulative human-readable progress table.

    Args:
        argv: Command-line arguments; ``None`` reads ``sys.argv``. Claude plugins' ``bin/`` contract tests pass them.
    """
    args = _parse_args(argv)
    if args.brief_arm:
        print(brief_arm(args.ledger))
        return 0
    if args.append:
        append_errors = append_round(args.ledger)
        if append_errors:
            print(
                json.dumps({"status": "invalid", "reason": "append-rejected", "errors": append_errors}, sort_keys=True),
                file=sys.stderr,
            )
            return 1
    if args.append_metrics:
        # Advisory data: a rejected cost record must not hide the committed round's summary or progress table.
        try:
            metrics_errors = append_metrics(args.ledger)
        except Exception as error:
            metrics_errors = [f"append-metrics-failed:{type(error).__name__}"]
        if metrics_errors:
            print(f"warning: metrics-rejected:{_one_line(','.join(metrics_errors))}", file=sys.stderr)
    try:
        loaded = read_ledger(args.ledger)
        payload, prior = loaded.payload, loaded.prior
    except (OSError, ValueError, RecursionError) as error:
        print(
            json.dumps({"status": "invalid", "reason": "ledger-read-failed", "errors": [str(error)]}, sort_keys=True),
            file=sys.stderr,
        )
        return 1
    errors = _cli_validation_errors(args, loaded)
    if errors:
        print(
            json.dumps({"status": "invalid", "reason": "invalid-ledger", "errors": errors}, sort_keys=True),
            file=sys.stderr,
        )
        return 1
    return _report_ledger(args, payload, prior)


def _cli_validation_errors(args: argparse.Namespace, loaded: LoadedLedger) -> list[str]:
    """Keep replay separate from acceptance and verify any requested action record before reporting."""
    payload, prior = loaded.payload, loaded.prior
    errors = validate_ledger(payload, prior)
    if not errors and (args.require_clean or args.early_stop):
        errors = _prior_acceptance_errors(payload, prior)
    if errors or args.actions is None:
        return errors
    try:
        with args.actions.open(encoding="utf-8") as handle:
            actions = json.load(handle)
    except (OSError, ValueError, RecursionError) as error:
        return [f"actions-read-failed:{error}"]
    return validate_actions(payload, actions, prior)


def _report_ledger(args: argparse.Namespace, payload: dict[str, Any], prior: _BoundPrior | None) -> int:
    """Report a validated ledger and apply the requested clean exit status."""
    summary = summarize_ledger(payload, prior)
    if args.progress:
        try:
            runs = _linked_runs(payload, prior, args.ledger.resolve().parent.name)
            progress = _render_progress(payload, len(summary["rounds"]), runs)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 1
        if progress:
            print(progress, file=sys.stderr)
        over = _loop_over(_chain_rounds(payload, len(_completed_rounds(payload)), runs)[0])
        if over:
            print(f"Loop over: {over}; {_LEFT}.", file=sys.stderr)
        if args.append and len(summary["rounds"]) == len(payload["rounds"]):
            number = len(_chain_rounds(payload, len(summary["rounds"]), runs)[0])
            print(
                f"Round {number} recorded: show this whole table, every round included, "
                "in the reply that ends the turn.",
                file=sys.stderr,
            )
    if args.plateau_kind or (args.progress and summary["rounds"]):
        completed = payload["rounds"][: len(summary["rounds"])]
        print(f"plateau-kind: {plateau_kind({'rounds': completed}) or 'none'}", file=sys.stderr)
    if args.early_stop:
        eligible, early_reason = early_stop_eligibility(payload, prior)
        print(f"early-stop: {'eligible' if eligible else 'not-eligible'} ({early_reason})", file=sys.stderr)
    if args.long_unresolved:
        report = long_unresolved(payload, prior, args.ledger.resolve().parent.name)
        print(json.dumps(report, sort_keys=True), file=sys.stderr)
    print(json.dumps(summary, sort_keys=True))
    if args.require_clean and payload["schema_version"] not in _RECORDING_SCHEMA_VERSIONS:
        print("require-clean-schema-not-current", file=sys.stderr)
        return 1
    return 0 if not args.require_clean or summary["reason"] == "clean" else 1


if __name__ == "__main__":
    raise SystemExit(main())
