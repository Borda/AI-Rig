"""Keep every finding of a release branch in one private list and render it for reports and for the repository.

## Purpose

Give each finding one ID that is never used again, hold what a later run needs to judge it, and withhold the details of
an unpatched vulnerability from every text that can become public.

## Scope

``findings.json`` and ``run.json`` in the record directory that ``release_fix_plan.py`` owns. A row is never removed:
saving changes the named rows and leaves all others as they are.

## Usage

Imported by ``release_fix_plan.py``; not a command of its own.

## Outputs

The two JSON files, each replaced in one step, and Markdown table lines for the caller to print or write.

## Failure

Raises ``FixPlanError`` with one reason per problem. Unusable input changes nothing.

## Used by

``release_fix_plan.py`` in OSS Rig ``bin/`` and in Codex Rig ``shared/``. ``propagate_shared.py`` copies both files.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any

#: Finding classes with the letter their IDs start with.
CLASSES = {"release": "R", "pre-existing": "P"}
SEVERITIES = ("critical", "high", "medium", "low")
STATES = ("open", "resolved", "waived", "deferred")
#: States that rest on an answer of the user.
ANSWERED = ("waived", "deferred")
#: Why a finding of the release waits for the next one although nobody was asked about it.
LATE = "found after the fix round of this release; recorded for the next one"
#: What a public text says instead of the details of an unpatched vulnerability.
WITHHELD = "details withheld, report privately"

FINDING_ID = re.compile(r"[RP][1-9][0-9]*")
_ANY_ID = re.compile(r"\b([RP])([1-9][0-9]*)\b")
#: Last line of a public list: the record it was written from and a digest of the lines above.
_ORIGIN = re.compile(r"<!-- findings record ([0-9a-f]+) ([0-9a-f]+) -->")


class FixPlanError(Exception):
    """One or more reasons the release run must not continue with these fixes."""

    def __init__(self, *reasons: str) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def write_text(path: Path, text: str) -> None:
    """Replace one file in a single step, so an interrupted run never leaves half of it."""
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text + "\n")
        os.replace(name, path)
    except OSError:
        Path(name).unlink(missing_ok=True)
        raise


def read_json(path: Path, kind: type) -> Any:
    """Read one JSON file whose top level must be an object or a list."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise FixPlanError(f"{path.name} unreadable: {error}") from error
    if not isinstance(data, kind):
        raise FixPlanError(f"{path.name} must hold one JSON {'object' if kind is dict else 'list'}")
    return data


@dataclass(frozen=True)
class Finding:
    """One problem of the release, whoever reported it."""

    id: str
    #: ``release`` or ``pre-existing``; written as ``class`` in JSON.
    kind: str = ""
    severity: str = ""
    issue: str = ""
    location: str = ""
    evidence: str = ""
    sources: str = ""
    state: str = "open"
    #: Why the state is what it is: the closing evidence, or what keeps the finding open.
    reason: str = ""
    #: The user's literal answer that waived or deferred it.
    answer: str = ""
    #: True for an unpatched vulnerability, whose details stay out of public text.
    private: bool = False
    #: Release head it was found resolved at; a tag that holds this commit has released the fix.
    proved: str = ""
    #: Target version, release head and published baseline a waiver or deferral was given for, separated by spaces.
    asked: str = ""
    #: True when this release first saw it after its one round of finding and fixing, and the user did not pick it.
    late: bool = False
    #: True for a required gate that ran and failed: only a passing run closes it.
    gate: bool = False

    def problems(self) -> list[str]:
        """Name every field that would leave a later run unable to judge this finding."""
        checks = {
            f"class must be one of {', '.join(CLASSES)}": self.kind in CLASSES,
            f"severity must be one of {', '.join(SEVERITIES)}": self.severity in SEVERITIES,
            f"state must be one of {', '.join(STATES)}": self.state in STATES,
            "issue is missing": bool(self.issue.strip()),
            "location is missing": bool(self.location.strip()),
            "a waived finding needs the user's answer": self.state != "waived" or bool(self.answer.strip()),
            "a resolved finding needs its evidence as reason": self.state != "resolved" or bool(self.reason.strip()),
            "a failed required gate belongs to the release": not self.gate or self.kind == "release",
            "a failed required gate is never waived or deferred": not self.gate or self.state not in ANSWERED,
        }
        return [f"{self.id or 'new finding'}: {text}" for text, good in checks.items() if not good]


_FLAGS = {"private", "gate"}
_TEXT_FIELDS = {item.name for item in fields(Finding)} - _FLAGS - {"kind", "proved", "asked", "late"} | {"class"}


def needs_answer(row: Finding) -> bool:
    """Tell whether only the user can take a finding out of the way in its state: every waiver, and the deferral of a
    release finding above ``low``, or above ``medium`` once the fix round of the release is over."""
    free = ("medium", "low") if row.late else ("low",)
    return row.state == "waived" or (row.state == "deferred" and row.kind == "release" and row.severity not in free)


def waits_for_next_release(row: Finding) -> bool:
    """Tell whether a finding was put off by rule because it came after the fix round, not by an answer."""
    return (
        row.late and (row.kind, row.severity, row.state) == ("release", "medium", "deferred") and not row.answer.strip()
    )


def _is_picked(before: Finding, change: Mapping[str, Any]) -> bool:
    """Tell whether a save opens a finding in the words of the user, who then wants it settled in this release."""
    return bool(before.id) and change.get("state") == "open" and bool(change.get("answer", "").strip())


def _comes_too_late(row: Finding) -> bool:
    """Tell whether an open finding has to wait for the next release; a failed required gate never does."""
    return row.late and not row.gate and (row.kind, row.severity, row.state) == ("release", "medium", "open")


def _is_worse(before: Finding, after: Finding) -> bool:
    """Tell whether a finding weighs more than it did: a higher severity, or a cause that the release now owns."""
    (old_kind, old_rank), (kind, rank) = (
        (list(CLASSES).index(row.kind), SEVERITIES.index(row.severity)) for row in (before, after)
    )
    return kind < old_kind or rank < old_rank


def repeats_answer(before: Finding, after: Finding) -> bool:
    """Tell whether a saved row only repeats the state and the words of an answer the user gave earlier."""
    same = (before.state, before.answer.strip()) == (after.state, after.answer.strip())
    return same and needs_answer(before) and needs_answer(after)


def _outgrew_answer(before: Finding, after: Finding, change: dict[str, Any]) -> bool:
    """Tell whether a waived or deferred finding became a bigger problem of the release than the user answered about.

    Repeating the old state is no new answer, and neither is an empty one; other words of the user are one.
    """
    if before.state not in ANSWERED or after.kind != "release" or after.severity == "low":
        return False
    renewed = change.get("state") in ANSWERED and change.get("answer", "").strip() not in ("", before.answer.strip())
    return _is_worse(before, after) and change.get("state", before.state) in ANSWERED and not renewed


def _same_problem(row: Finding) -> tuple[str, str]:
    """Return what two rows share when they describe one problem, whatever the spacing and the case of the issue.

    The case of the location counts, because two files can differ in nothing else.
    """
    return " ".join(row.issue.casefold().split()), " ".join(row.location.split())


def _changes(raw: Any) -> dict[str, Any]:
    """Check the types of one incoming row and return its fields under their internal names."""
    if not isinstance(raw, Mapping):
        raise FixPlanError("findings must be a list of objects")
    label = raw.get("id") or raw.get("issue") or "finding"
    unknown = sorted(set(raw) - _TEXT_FIELDS - _FLAGS)
    if unknown:
        raise FixPlanError(f"{label}: unknown field {', '.join(unknown)}")
    wrong = [key for key, value in raw.items() if not isinstance(value, bool if key in _FLAGS else str)]
    if wrong:
        raise FixPlanError(f"{label}: wrong type for {', '.join(sorted(wrong))}")
    return {"kind" if key == "class" else key: value for key, value in raw.items()}


class Findings:
    """The list of one record directory."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "findings.json"
        self.rows: dict[str, Finding] = {}
        self.used = dict.fromkeys(CLASSES.values(), 0)
        self.record = uuid.uuid4().hex[:12]
        if self.path.exists():
            data = read_json(self.path, dict)
            try:
                self.rows = {row["id"]: Finding(**row) for row in data["rows"]}
                self.used = {letter: int(data["used"][letter]) for letter in self.used}
                self.record = str(data["record"])
            except (KeyError, TypeError, ValueError) as error:
                raise FixPlanError(f"findings.json is damaged: {error!r}") from error

    def reserve(self, text: str) -> None:
        """Keep every finding ID mentioned in a text from being given to a new finding."""
        for letter, number in _ANY_ID.findall(text):
            self.used[letter] = max(self.used[letter], int(number))

    def signed(self, lines: list[str]) -> list[str]:
        """Return a public list with the line that lets a later run recognise it as unchanged."""
        return [*lines, "", f"<!-- findings record {self.record} {_digest(chr(10).join(lines))} -->"]

    def save(self, incoming: Iterable[Any], head: str = "", asked: str = "", *, late: bool = False) -> list[str]:
        """Add rows without an ID, change the named ones and leave every other row alone.

        Args:
            incoming: Decoded JSON objects; a row that names a known ID may hold only the fields to change.
            head: Release head the states were judged at.
            asked: Version, head and baseline that a waiver or deferral in these rows is given for.
            late: The release had its fix round: a ``medium`` finding it sees for the first time is deferred.

        Returns:
            The ID of each row, in the given order.

        Raises:
            FixPlanError: A row is unusable. Nothing is saved then.
        """
        rows, used, ids, problems = dict(self.rows), dict(self.used), [], []
        for raw in incoming:
            change = _changes(raw)
            one = change.pop("id", "")
            is_new = not one
            if one and not FINDING_ID.fullmatch(one):
                raise FixPlanError(f"{one!r} is not a finding ID")
            if one and one not in self.rows:
                raise FixPlanError(f"{one} is not in this record; leave out the id of a new finding")
            if one in ids:
                raise FixPlanError(f"{one} is changed twice in one call")
            if not one:
                letter = CLASSES.get(change.get("kind", ""), "R")
                used[letter] += 1
                one = f"{letter}{used[letter]}"
            before = rows.get(one, Finding(one))
            if change.get("state", before.state) not in (before.state, "resolved"):
                # An old reason would explain the new state wrongly; a resolved row has to bring its own, see below.
                before = replace(before, reason="")
            if "state" in change:
                change["proved"] = head if change["state"] == "resolved" else ""
                change["asked"] = asked if change["state"] in ANSWERED else ""
            if change.get("gate") and not before.gate and before.state in ANSWERED:
                # An answer or a rule about the problem never covered the gate it now turns out to fail.
                change = {"state": "open", "answer": "", "asked": "", **change}
                if change["state"] == "open":
                    change.setdefault("reason", "a required gate failed")
            row = replace(before, **change)
            if before.asked and repeats_answer(before, row):
                row = replace(row, asked=before.asked)
            problems += row.problems()
            if before.gate and not row.gate:
                problems.append(f"{one} failed a required gate; resolve it with the evidence that it did not")
            if before.state == "resolved" and "state" not in change:
                problems.append(f"{one} is resolved; give state open when it is back, or resolved with its reason")
            if not problems and _outgrew_answer(before, row, change):
                reason = change.get("reason") or f"worse than when it was {before.state}"
                row = replace(row, state="open", reason=reason, answer="", asked="")
            if is_new or _is_picked(before, change):
                row = replace(row, late=late and is_new)
            if _comes_too_late(row):
                row = replace(row, state="deferred", reason=LATE, answer="", asked=asked)
            if is_new:
                twin = next((old.id for old in rows.values() if _same_problem(old) == _same_problem(row)), "")
                if twin:
                    problems.append(
                        f"{twin} already names this issue at this location; save the change under that id, "
                        "with state open when it was resolved and is back"
                    )
            # The text that kept a finding open is no evidence that it is gone.
            due = "reason" if row.state == "resolved" else "answer" if needs_answer(row) else ""
            if due and due not in change and (before.state != row.state or change.get("state") == "resolved"):
                problems.append(f"{one}: give the {due} together with the state {row.state}")
            elif row.state == "deferred" and needs_answer(row) and not row.answer.strip():
                problems.append(f"{one}: only the user defers a release finding of {row.severity}; give the answer")
            rows[one] = row
            used[one[0]] = max(used[one[0]], int(one[1:]))
            ids.append(one)
        if problems:
            raise FixPlanError(*problems)
        self.rows, self.used = rows, used
        self.store()
        return ids

    def reopen(self, names: Iterable[str], reason: str) -> None:
        """Return findings to open because their fix did not make it."""
        self.save([{"id": one, "state": "open", "reason": reason, "answer": ""} for one in names if one in self.rows])

    def pick(self, names: Iterable[str]) -> None:
        """Count findings the user chose to fix like any other, whenever they were found."""
        for one in names:
            row = self.rows.get(one)
            if row and waits_for_next_release(row):
                self.rows[one] = replace(row, late=False, state="open", reason="chosen for a fix", asked="")
            elif row:
                self.rows[one] = replace(row, late=False)

    def new_run(self, kept: Iterable[str] = (), *, first: bool = False) -> None:
        """Ask again about every answered finding except the named ones, whose answer still fits the code.

        Args:
            kept: IDs whose answer still holds.
            first: The release has not had its fix round, so nothing recorded earlier came too late for it.
        """
        still = set(kept)
        for one, row in self.rows.items():
            if first and row.late:
                self.rows[one] = row = replace(row, late=False)
            if row.state in ANSWERED and one not in still:
                earlier = f"{row.state} in an earlier run" + (f": {row.answer}" if row.answer else "")
                row = replace(row, state="open", reason=earlier, answer="", asked="")
                self.rows[one] = replace(row, state="deferred", reason=LATE) if _comes_too_late(row) else row

    def store(self) -> None:
        """Write the list."""
        data = {"record": self.record, "used": self.used, "rows": [asdict(row) for row in self.sorted()]}
        write_text(self.path, json.dumps(data, indent=1, ensure_ascii=False))

    def sorted(self) -> list[Finding]:
        """Return the rows by class, severity and number."""

        def key(row: Finding) -> tuple[int, int, str, int]:
            return list(CLASSES).index(row.kind), SEVERITIES.index(row.severity), row.id[0], int(row.id[1:])

        return sorted(self.rows.values(), key=key)

    def unresolved(self) -> list[Finding]:
        """Return the rows a later run still has to judge."""
        return [row for row in self.sorted() if row.state != "resolved"]


def _digest(text: str) -> str:
    """Return a digest that a formatter or another line ending does not change, but any other edit does."""
    return hashlib.sha256(re.sub(r"[\s-]+", "", _ORIGIN.sub("", text)).encode()).hexdigest()[:16]


def written_by(text: str, records: Iterable[str]) -> bool:
    """Tell whether a public list is exactly what one of the given records wrote.

    Examples:
        >>> written_by("| R1 | release |", ["abc"])
        False
    """
    known, digest = set(records), _digest(text)
    return any(record in known and signed == digest for record, signed in _ORIGIN.findall(text))


def _cell(text: str) -> str:
    """Return a text that stays inside one table cell."""
    return " ".join(text.replace("|", "\\|").split()) or "—"


def _state(row: Finding, fix: str, *, brief: bool) -> str:
    """Describe the state of one finding, with its reason, answer or running fix unless only the state is wanted."""
    word = "user-waived" if row.state == "waived" else row.state
    if fix and row.state == "open":
        return "open, fix under way" if brief else "; ".join(filter(None, (f"open, fix under way: {fix}", row.reason)))
    if brief:
        return word
    text = f'"{row.answer}"' if row.state == "waived" else row.reason
    return f"{word}: {text}" if text else word


def table(rows: Iterable[Finding], fixes: Mapping[str, str], *, public: bool, guarded: bool = False) -> list[str]:
    """Render findings as a Markdown table.

    Args:
        rows: Findings in the order to show them.
        fixes: Running fix per finding ID, as ``slug (state)``.
        public: Leave out sources and evidence, and the issue and location of an unpatched vulnerability.
        guarded: Leave out every reason, answer and fix name, because one of them could describe a vulnerability.

    Returns:
        The table lines.

    Examples:
        >>> row = Finding("R3", "release", "high", "token logged", "a.py", state="waived", answer="ok", private=True)
        >>> print(table([row], {}, public=True, guarded=True)[2])
        | R3 | release | high | details withheld, report privately | — | user-waived |
    """
    extra = [] if public else ["Sources", "Evidence"]
    head = ["#", "Class", "Severity", "Issue", "Location", *extra, "State"]
    lines = [f"| {' | '.join(head)} |", f"|{' -- |' * len(head)}"]
    for row in rows:
        details = [WITHHELD, ""] if public and row.private else [row.issue, row.location]
        cells = [row.id, row.kind, row.severity, *details]
        cells += [] if public else [row.sources, row.evidence]
        cells.append(_state(row, fixes.get(row.id, ""), brief=public and guarded))
        lines.append(f"| {' | '.join(map(_cell, cells))} |")
    return lines


#: Header keys that say where the run is.
_OWN_KEYS = ("mode", "phase", "began_at", "pinned_at", "checkout", "answered", "round")


class RunHeader:
    """What a run has to find again after its context was lost."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "run.json"
        self.values: dict[str, str] = {}
        if self.path.exists():
            self.values = {str(key): str(value) for key, value in read_json(self.path, dict).items()}

    def note(self, pairs: Iterable[str]) -> None:
        """Save ``key=value`` pairs beside the ones already there."""
        values = {}
        for pair in pairs:
            key, mark, value = pair.partition("=")
            if not mark or not re.fullmatch(r"[a-z][a-z0-9_]*", key) or "\n" in value:
                raise FixPlanError(f"{pair!r} is not a one-line key=value pair")
            if key in _OWN_KEYS:
                raise FixPlanError(f"{key} is kept by the script; begin, pin, landed and close change it")
            values[key] = value
        self.set(**values)

    def set(self, **values: str) -> None:
        """Save values, also the ones only the script may change."""
        self.values |= values
        write_text(self.path, json.dumps(self.values, indent=1, ensure_ascii=False))
