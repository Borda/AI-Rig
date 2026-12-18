#!/usr/bin/env python
"""codemap_batch.py — run oss:review's per-module codemap supplement queries in one ``codemap-py`` process.

consumers: review/modes/codemap-context.md

The review pre-flight appends two query families per changed module to the staged structural context:
``qa`` (``mock-rdeps`` + ``uncovered``) and ``docs`` (``xrefs --broken`` + ``undocumented``). Spawning
``codemap-py`` once per query paid process start-up and index load ``2 x modules`` times; this helper
builds one ``codemap-py query batch`` request and preserves the per-module answer order. A query that
still has no answer after retry gets an explicit ``unanswered: <query>`` line in the supplement.

Usage::

    ( set -o pipefail; python -I codemap_batch.py supplement qa --context CONTEXT_JSON \\
        --snapshot PR_META_JSON --stage STAGE | python -I write_sentinel.py --append STAGE - ) || exit $?

``supplement`` is the whole pre-flight step the review blocks run. It checks that the structural-context record belongs
to the reviewed head, queries only that record's index, and prints the text to append to the stage; it never writes the
stage itself. The caller serializes appends through ``write_sentinel.py``. The manual commands ``build`` and ``render``
carry none of its head, index or root checks: ``codemap-py`` answers them from the
index of the checkout they run in, so use them only where that checkout is the code you want described::

    python codemap_batch.py build qa MODULES_FILE \\
        | codemap-py query --timeout 20 --no-heal batch - 2>/dev/null \\
        | python codemap_batch.py render --fallback qa MODULES_FILE >> "$CODEMAP_CONTEXT_STAGE"

``MODULES_FILE`` holds one dotted module name per line. Both subcommands filter it through the same
:func:`load_modules`, so the batch item at position ``family_width * j + k`` always belongs to module ``j``.

``supplement`` reads ``CONTEXT_JSON`` (the ``codemap-py`` structural-context record) and ``PR_META_JSON`` (the frozen
pull-request metadata) and acts only when the record is usable for the reviewed head: its schema is
``codemap-py.structural-context``, its ``head`` and ``expected_head`` both equal the snapshot's ``headRefOid`` (a full
lowercase 40- or 64-digit hash), its ``status`` is ``available`` or ``degraded``, and it names a non-empty
``index.path``, a non-empty ``root`` and a ``diff_impact.changed_modules`` list, and none of ``index.path``, ``root``
and ``index.dir`` holds a NUL character. Anything else, including a missing or unreadable file, prints
:data:`UNAVAILABLE_LINE` unless ``STAGE`` already holds that exact line, and runs no query. Every input is read only
as a regular file (a symlink is followed to one; a FIFO or device is refused without waiting), JSON as strict JSON
(no ``NaN``, ``Infinity`` or number past the float range) with a leading UTF-8 byte-order mark ignored, as ``jq`` did.
A usable record whose ``changed_modules`` list holds an entry that is neither an object nor null is damaged: the helper
names it on stderr, prints nothing and exits 1, so the review never continues on the readable remainder.
Otherwise it takes the first ten changed modules that carry a name, drops names :func:`_valid_module`
refuses, and queries only the modules ``STAGE`` does not yet hold a complete section of this family for (heading,
one line per query, closing blank line), printing nothing when none remain. A resumed step retries interrupted
sections. One ``codemap-py query --index I --root R --no-heal
--timeout N batch -`` call
(``N`` = ten seconds per named module, refused names included) answers every query, with ``CODEMAP_INDEX_DIR`` set to
the record's ``index.dir`` or to an empty string, so an inherited value never redirects the query. A batch answer counts
only when its whole text is one JSON value. Each position that did not answer is retried as its own one-item batch under
``--timeout 5`` against the same index and root. The fallback of ``render`` is deliberately not
used here: its calls drop ``--index`` and ``--root``, which would query the invoking checkout's index instead of the
reviewed one. An answer whose ``index`` is stale, or marks ``root_mismatch`` (an index of another root), is staged as
``evidence unavailable: index stale`` or ``evidence unavailable: index root mismatch`` instead of its payload, for the
batch and for each retry alike; ``render`` keeps staging a root-mismatch payload as before.

Each result line is ``json.dumps`` of the batch item's ``result``, which is the same payload a single call prints.
Checked against the real tool: ``rdeps``/``mock-rdeps``/``xrefs`` lines and error payloads are byte-identical, while
``uncovered`` and ``undocumented`` carry the same object with ``module`` placed after ``count_semantics`` instead of
earlier (equal after parsing; key order inside one JSON object is not meaningful to the agents reading it).

For manual ``render``, a missing modules file yields no modules, and unparsable or short
batch output renders the module headers with the missing query lines left out (what the old loop printed
when every ``codemap-py`` call produced nothing).

``render --fallback`` first reruns every query the batch left unanswered as its own
``codemap-py query --timeout 5 --no-heal ...`` call, so one slow query costs only its own line
instead of blanking every section. A missing result is the failure signal: ``codemap-py query batch`` prints once, after
the last query, so its whole-process ``--timeout`` alarm (SIGALRM, exit 2), a failed start or an index error leaves
stdout empty, and a pipe hides the exit status anyway. Answered positions are never rerun, and an absent ``codemap-py``
leaves the headers-only text.

``codemap-py`` is looked up and started through ``_path_executable.py``: a file of that name in the current directory
is never run unless ``PATH`` names that directory, and a Windows batch launcher gets every argument quoted. An argument
such a launcher cannot take safely counts as a query that did not answer.

Exit codes:
    0 — success (including empty module list, unusable batch output and every ``supplement`` skip or unusable record)
    1 — damaged ``changed_modules`` list or invalid UTF-8 modules file; stdout stays empty
    2 — argument error (argparse)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypedDict

# Isolated Python omits the script directory; resolve the sibling shipped with this CLI.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path, launch_command, run_bounded  # noqa: E402

#: Query families: ``(subcommand, *fixed flags)`` per query, in the order the old per-module loop issued them.
#: Flags precede the module in each item, exactly as the loop's argv did.
QUERY_FAMILIES: dict[str, tuple[tuple[str, ...], ...]] = {
    "qa": (("mock-rdeps",), ("uncovered", "--top", "20")),
    "docs": (("xrefs", "--broken"), ("undocumented",)),
}

#: Heading prefix printed before each module's query lines.
HEADINGS: dict[str, str] = {"qa": "QA queries", "docs": "Docs queries"}

#: Per-query alarm (seconds) of the old per-module loops; the fallback runs each unanswered query alone under it.
QUERY_TIMEOUT = 5

#: Seconds past the alarm before the fallback kills a call itself; the alarm is Unix-only, so this bounds any hang.
_KILL_GRACE = 5

#: Whole-batch alarm per named module (seconds) for ``supplement``: the old per-module loop's two queries had 5 s each.
_BATCH_SECONDS_PER_MODULE = 10

#: Changed modules ``supplement`` queries per family; the structural context already covers the rest.
MODULE_CAP = 10

#: What ``supplement`` stages when the record does not belong to the reviewed head. Tests and prose quote it verbatim.
UNAVAILABLE_LINE = "QA/docs evidence unavailable: checkout not at reviewed head"

#: Opens an input file without waiting on a FIFO writer; ``O_BINARY`` keeps Windows from translating bytes.
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)

_CONTEXT_SCHEMA = "codemap-py.structural-context"
_USABLE_STATUSES = frozenset({"available", "degraded"})
_FULL_HEAD_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class DamagedRecordError(Exception):
    """A record of the reviewed head whose changed-module list cannot be read in full."""


class QueryItem(TypedDict):
    """One ``codemap-py query batch`` request item: the subcommand and its argv tail."""

    cmd: str
    args: list[str]


#: Mirrors ``codemap_cache._MODULE_RE``: real index names may start with ``.`` or contain ``-``.
_MODULE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _valid_module(name: str) -> bool:
    """Check a module name is a plain dotted token that cannot act as a flag or escape a path.

    Args:
        name: Candidate module name from the modules file.

    Returns:
        True when the name is non-empty, matches ``_MODULE_RE``, has no ``..`` and does not start with ``-``.

    Examples:
        >>> _valid_module("pkg.mod"), _valid_module(".github.scripts.x"), _valid_module("plugins.codemap-py.bin.foo")
        (True, True, True)
        >>> _valid_module("--flag"), _valid_module("a..b"), _valid_module("a b")
        (False, False, False)
    """
    return bool(_MODULE_RE.fullmatch(name)) and ".." not in name and not name.startswith("-")


def load_modules(path: Path) -> list[str]:
    """Read the modules file, keeping valid names in file order.

    Args:
        path: File with one dotted module name per line.

    Returns:
        Valid module names; empty when the file is missing or unreadable. Blank and invalid lines are skipped, and
        duplicates are kept so batch positions stay aligned with the file.

    Raises:
        UnicodeDecodeError: The modules file contains invalid UTF-8.

    Examples:
        >>> import tempfile
        >>> with tempfile.TemporaryDirectory() as tmp:
        ...     source = Path(tmp) / "mods"
        ...     _ = source.write_text("a.b\\n\\n--bad\\nc.d\\n", encoding="utf-8")
        ...     load_modules(source)
        ['a.b', 'c.d']
        >>> load_modules(Path("does-not-exist"))
        []
    """
    try:
        text = _read_regular_text(path)
    except OSError:
        return []
    return _valid_names(text.splitlines())


def _valid_names(lines: Iterable[str]) -> list[str]:
    """Strip each candidate and keep the ones :func:`_valid_module` accepts, in order.

    Args:
        lines: Candidate module names, one per item.

    Returns:
        Valid names; blank and invalid candidates are skipped and duplicates are kept.

    Examples:
        >>> _valid_names([" a.b ", "", "--bad", "c.d"])
        ['a.b', 'c.d']
    """
    stripped = (line.strip() for line in lines)
    return [name for name in stripped if name and _valid_module(name)]


def build_request(family: str, modules: list[str]) -> list[QueryItem]:
    """Assemble the ``codemap-py query batch`` request: every query of the family for every module.

    Args:
        family: Key of :data:`QUERY_FAMILIES`.
        modules: Valid module names, in output order.

    Returns:
        ``{"cmd": ..., "args": [...]}`` items, module-major then query order.

    Examples:
        >>> build_request("qa", ["pkg.mod"])
        [{'cmd': 'mock-rdeps', 'args': ['pkg.mod']}, {'cmd': 'uncovered', 'args': ['--top', '20', 'pkg.mod']}]
        >>> build_request("docs", ["a"])[0]
        {'cmd': 'xrefs', 'args': ['--broken', 'a']}
        >>> build_request("qa", [])
        []
    """
    return [{"cmd": cmd, "args": [*flags, module]} for module in modules for cmd, *flags in QUERY_FAMILIES[family]]


def _reject_constant(name: str) -> object:
    """Refuse ``NaN``, ``Infinity`` and ``-Infinity``, which Python's JSON parser accepts and JSON does not."""
    raise ValueError(f"{name} is not valid JSON")


def _finite_float(number: str) -> float:
    """Decode a JSON number that fits a finite float; ``1e999`` would otherwise re-encode as ``Infinity``."""
    value = float(number)
    if not math.isfinite(value):
        raise ValueError(f"{number} exceeds the finite float range")
    return value


def _finite_int(number: str) -> int:
    """Apply the same range limit to integers without rounding their values."""
    value = int(number)
    if abs(value) > sys.float_info.max:
        raise ValueError(f"{number} exceeds the finite float range")
    return value


#: Both whole documents and leading batch values use the same numeric limits.
_STRICT_JSON = json.JSONDecoder(parse_constant=_reject_constant, parse_float=_finite_float, parse_int=_finite_int)


def _strict_loads(text: str) -> object:
    """Decode ``text`` as exactly one strict JSON value.

    Examples:
        >>> _strict_loads('{"count": 1.5}')
        {'count': 1.5}
        >>> _strict_loads('{"count": NaN}')
        Traceback (most recent call last):
            ...
        ValueError: NaN is not valid JSON
    """
    return _STRICT_JSON.decode(text)


def _batch_items(batch_text: str, *, whole: bool = False) -> list[object]:
    """Extract the ``batch`` item list from ``codemap-py query batch`` output.

    Args:
        batch_text: Raw stdout of the batch call.
        whole: Require the text to be one JSON value and nothing else. ``supplement`` sets it, so output damaged after
            a valid batch is retried instead of staged; ``render`` leaves it off and ignores trailing text.

    Returns:
        The decoded ``batch`` list; empty when the text is not a strict JSON object carrying one (``NaN``,
        ``Infinity`` and numbers past the float range are not JSON), or is nested too deeply to decode.

    Examples:
        >>> _batch_items('{"batch": [{"ok": true}], "count": 1} trailing')
        [{'ok': True}]
        >>> _batch_items('{"batch": [{"ok": true}], "count": 1} trailing', whole=True)
        []
        >>> _batch_items("not json")
        []
        >>> _batch_items('{"error": "x"}')
        []
        >>> _batch_items('{"batch": [{"result": {"count": NaN}}]}', whole=True)
        []
    """
    try:
        decoded = _strict_loads(batch_text) if whole else _STRICT_JSON.raw_decode(batch_text.lstrip())[0]
    except (ValueError, RecursionError):
        return []
    items = decoded.get("batch") if isinstance(decoded, dict) else None
    return items if isinstance(items, list) else []


def _index_flag(result: object, flag: str) -> bool:
    """Tell whether a result's ``index`` object carries ``flag`` set to a truthy value."""
    index = result.get("index") if isinstance(result, dict) else None
    return isinstance(index, dict) and bool(index.get(flag))


def _stale_result(result: object) -> bool:
    """Identify a result backed by a stale index."""
    return _index_flag(result, "stale")


_STALE_EVIDENCE = "evidence unavailable: index stale\n"
_ROOT_MISMATCH_EVIDENCE = "evidence unavailable: index root mismatch\n"


def _batch_texts(items: list[object], count: int, *, reject_root_mismatch: bool = False) -> list[str | None]:
    """Turn batch items into the staged line of each request position.

    Args:
        items: Decoded ``batch`` list, possibly shorter than the request or holding malformed entries.
        count: Number of items the request carried.
        reject_root_mismatch: Stage the root-mismatch line instead of a result whose ``index`` marks ``root_mismatch``
            (an answer from an index of another root). ``supplement`` sets it, since it queries a named index and root;
            ``render`` leaves it off, so its output is unchanged.

    Returns:
        One entry per request position: the ``result`` as a JSON line, or None where the batch has no result.

    Examples:
        >>> _batch_texts([{"result": {"a": 1}}, {"ok": False}], 3)
        ['{"a": 1}\\n', None, None]
        >>> mismatch = [{"result": {"index": {"root_mismatch": True}}}]
        >>> _batch_texts(mismatch, 1)
        ['{"index": {"root_mismatch": true}}\\n']
        >>> _batch_texts(mismatch, 1, reject_root_mismatch=True)
        ['evidence unavailable: index root mismatch\\n']
    """
    texts: list[str | None] = []
    for position in range(count):
        item = items[position] if position < len(items) else None
        result = item.get("result") if isinstance(item, dict) else None
        if _stale_result(result):
            texts.append(_STALE_EVIDENCE)
        elif reject_root_mismatch and _index_flag(result, "root_mismatch"):
            texts.append(_ROOT_MISMATCH_EVIDENCE)
        else:
            texts.append(None if result is None else _json_line(result))
    return texts


def _json_line(result: object) -> str | None:
    """Encode one result as a JSON line, or None when it is nested too deeply to encode."""
    try:
        return f"{json.dumps(result)}\n"
    except RecursionError:
        return None


def _single_query(executable: str, item: QueryItem) -> str | None:
    """Run one request item as its own ``codemap-py query`` call, with the argv of the old per-module loops.

    Args:
        executable: Resolved path of ``codemap-py``.
        item: Request item from :func:`build_request`.

    Returns:
        Raw stdout of the call, or None when it printed nothing, timed out or could not start safely. The exit status is
        not read: a failing query prints its error payload on stdout and the old loops staged that payload. Stderr is
        discarded, like the loops' ``2>/dev/null``.

    No doctest — spawns a process; covered by pytest.
    """
    command = launch_command(
        executable, ["query", "--timeout", str(QUERY_TIMEOUT), "--no-heal", item["cmd"], *item["args"]]
    )
    if command is None:
        return None
    try:
        # Bounded for the whole process tree: a .cmd launcher's grandchild may keep stdout open after the kill.
        completed = run_bounded(command, timeout=QUERY_TIMEOUT + _KILL_GRACE)
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = completed.stdout.decode("utf-8-sig", errors="replace")
    try:
        # Inspect only freshness here. A nonstandard number elsewhere must not hide a stale flag.
        result = json.loads(text, parse_int=float)
    except (ValueError, RecursionError):
        return text or None
    return _STALE_EVIDENCE if _stale_result(result) else text


def render(family: str, modules: list[str], batch_text: str, *, fallback: bool = False) -> str:
    """Rebuild the text the per-module loops printed from one batch result.

    Each module gets a ``### <heading>: <module>`` line, one JSON line per query that produced a result, then a blank
    line. Items are matched by position (module-major, query order), never by payload, and failed items are rendered
    too: a failing single query printed its error payload on stdout, and the batch ``result`` carries that same payload.

    Args:
        family: Key of :data:`QUERY_FAMILIES`.
        modules: The module list the request was built from.
        batch_text: Raw stdout of ``codemap-py query batch``; unusable text renders headers only.
        fallback: Rerun each query the batch left unanswered as a single ``codemap-py`` call and stage its raw stdout
            at that position. Does nothing when the batch answered everything or ``codemap-py`` is not on ``PATH``.

    Returns:
        The staged text, ending in a newline, or an empty string when there are no modules.

    Examples:
        >>> out = '{"batch": [{"result": {"a": 1}}, {"result": {"b": 2}}], "count": 2}'
        >>> print(render("qa", ["m"], out), end="")
        ### QA queries: m
        {"a": 1}
        {"b": 2}
        <BLANKLINE>
        >>> print(render("qa", ["m"], out, fallback=True), end="")  # complete batch: nothing to rerun
        ### QA queries: m
        {"a": 1}
        {"b": 2}
        <BLANKLINE>
        >>> print(render("docs", ["m"], ""), end="")
        ### Docs queries: m
        <BLANKLINE>
        >>> render("qa", [], out)
        ''
    """
    request = build_request(family, modules)
    texts = _batch_texts(_batch_items(batch_text), len(request))
    executable = find_on_path("codemap-py") if fallback and None in texts else None
    if executable is not None:
        texts = [text if text is not None else _single_query(executable, item) for text, item in zip(texts, request)]
    return _render_texts(family, modules, texts)


def _render_texts(family: str, modules: list[str], texts: Sequence[str | None]) -> str:
    """Lay the per-position query lines out under one heading per module.

    Args:
        family: Key of :data:`QUERY_FAMILIES`.
        modules: Modules in request order.
        texts: One staged line (or None) per request position, module-major.

    Returns:
        ``### <heading>: <module>``, the module's present lines, then a blank line, for every module.

    Examples:
        >>> print(_render_texts("qa", ["m"], ['{"a": 1}\\n', None]), end="")
        ### QA queries: m
        {"a": 1}
        <BLANKLINE>
    """
    width = len(QUERY_FAMILIES[family])
    parts: list[str] = []
    for index, module in enumerate(modules):
        parts.append(f"### {HEADINGS[family]}: {module}\n")
        parts.extend(text for text in texts[index * width : (index + 1) * width] if text)
        parts.append("\n")
    return "".join(parts)


@dataclass(frozen=True)
class ReviewedRecord:
    """The reviewed head's structural-context record, reduced to what the supplement queries need."""

    index_path: str
    #: Value for ``CODEMAP_INDEX_DIR``; empty when the record names no index directory.
    index_dir: str
    root: str
    #: Valid module names to query, capped at :data:`MODULE_CAP` candidates, in record order.
    modules: tuple[str, ...]
    #: Named candidates within the cap, names the validity filter refused included; the batch alarm counts these.
    named: int


def _read_regular(path: Path) -> bytes:
    """Read the bytes of a regular file; every input of this helper is read this way.

    A symlink is followed to the file it names, as before; a FIFO, device or directory at the end of it is refused
    before it is opened, and the open never waits for a FIFO writer that takes its place in between.

    Raises:
        OSError: Nothing usable is at ``path``: missing, unreadable, or not a regular file.

    No doctest — reads the filesystem; covered by pytest.
    """
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise OSError(f"{path} is not a regular file")
    descriptor = os.open(path, _READ_FLAGS)
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{path} is not a regular file")
        return handle.read()


def _read_regular_text(path: Path) -> str:
    """Read a regular file as UTF-8 text, dropping a leading byte-order mark as the former ``jq`` reader did.

    Raises:
        OSError: Nothing usable is at ``path`` (see :func:`_read_regular`).
        UnicodeDecodeError: The bytes are not UTF-8.

    No doctest — reads the filesystem; covered by pytest.
    """
    return _read_regular(path).decode("utf-8-sig")


def _read_json(path: Path) -> object:
    """Decode a JSON file, or None when it is missing, unreadable, not a regular file or not strict JSON.

    Args:
        path: File to decode; a leading UTF-8 byte-order mark is ignored.

    Returns:
        The decoded value; None also stands for a file holding a literal ``null``.

    No doctest — reads the filesystem; covered by pytest.
    """
    try:
        return _strict_loads(_read_regular_text(path))
    except (OSError, ValueError, RecursionError):
        return None


def _object(value: object) -> dict[str, object]:
    """Return ``value`` when it is a JSON object and an empty mapping otherwise.

    Examples:
        >>> _object({"a": 1}), _object([1]), _object(None)
        ({'a': 1}, {}, {})
    """
    return value if isinstance(value, dict) else {}


def _nonempty(value: object) -> str | None:
    """Return ``value`` when it is a non-empty string, else None.

    Examples:
        >>> _nonempty("x"), _nonempty(""), _nonempty(3)
        ('x', None, None)
    """
    return value if isinstance(value, str) and value else None


def _named_candidates(changed: list[object]) -> list[str]:
    """Pick the candidate module names from a record's ``diff_impact.changed_modules``.

    Args:
        changed: The record's list. A null entry, or an object whose ``module`` is not a non-empty string, carries no
            name.

    Returns:
        The first :data:`MODULE_CAP` names, not yet filtered for validity: the cap comes first, as the shell's ``[:10]``
        did.

    Raises:
        DamagedRecordError: When an entry is neither an object nor null. Skipping it would let the review continue on
            whatever part of the list is still readable.

    Examples:
        >>> _named_candidates([{"module": "a.b"}, None, {"module": ""}, {"module": "--bad"}, {"module": 3}])
        ['a.b', '--bad']
        >>> len(_named_candidates([{"module": f"m{n}"} for n in range(12)]))
        10
        >>> _named_candidates([{"module": "a.b"}, "x"])  # doctest: +IGNORE_EXCEPTION_DETAIL
        Traceback (most recent call last):
            ...
        DamagedRecordError: changed_modules entry 1 is not an object
    """
    for position, entry in enumerate(changed):
        if entry is not None and not isinstance(entry, dict):
            raise DamagedRecordError(f"changed_modules entry {position} is not an object")
    names = (_object(entry).get("module") for entry in changed)
    return [name for name in names if isinstance(name, str) and name][:MODULE_CAP]


def load_reviewed_record(context: Path, snapshot: Path) -> ReviewedRecord | None:
    """Accept the structural-context record only when it was built for the reviewed head and can be queried.

    Args:
        context: The ``codemap-py`` structural-context JSON of this review.
        snapshot: The frozen pull-request metadata JSON; its ``headRefOid`` is the reviewed head.

    Returns:
        The reduced record, or None when the schema, either head, the status, the index path, the root or the changed
        module list fails the checks listed in the module docstring, when ``index.path``, ``root`` or ``index.dir``
        holds a NUL character (no process can take it as an argument or environment value), or when a file is missing
        or unreadable.

    Raises:
        DamagedRecordError: When the record passes every check but its changed-module list holds a malformed entry.

    No doctest — reads the filesystem; covered by pytest.
    """
    snapshot_head = _object(_read_json(snapshot)).get("headRefOid")
    head = snapshot_head if isinstance(snapshot_head, str) else ""
    record = _object(_read_json(context))
    status = record.get("status")
    index = _object(record.get("index"))
    changed = _object(record.get("diff_impact")).get("changed_modules")
    index_path, root = _nonempty(index.get("path")), _nonempty(record.get("root"))
    reviewed = (
        record.get("schema") == _CONTEXT_SCHEMA
        and _FULL_HEAD_RE.fullmatch(head) is not None
        and record.get("head") == head
        and record.get("expected_head") == head
        and isinstance(status, str)
        and status in _USABLE_STATUSES
        and isinstance(changed, list)
    )
    if not reviewed or index_path is None or root is None:
        return None
    recorded_dir = index.get("dir")
    index_dir = recorded_dir if isinstance(recorded_dir, str) else ""
    if any("\0" in text for text in (index_path, root, index_dir)):
        return None
    candidates = _named_candidates(changed)
    return ReviewedRecord(index_path, index_dir, root, tuple(_valid_names(candidates)), len(candidates))


def _run_reviewed_batch(executable: str, record: ReviewedRecord, items: list[QueryItem], seconds: int) -> str:
    """Send ``items`` as one ``codemap-py query batch`` against the reviewed index, never healing it.

    Args:
        executable: Resolved path of ``codemap-py``.
        record: The reviewed record that names the index, its directory and the root.
        items: Request items from :func:`build_request`.
        seconds: The call's own ``--timeout`` alarm; the process is killed :data:`_KILL_GRACE` seconds after it.

    Returns:
        Raw stdout, or an empty string when the call could not start safely or had to be killed. The exit status is not
        read: a dead alarm leaves stdout empty, which :func:`_batch_items` already treats as no answers. Stderr is
        discarded. The environment is inherited (a frozen ``SCAN_NO_AUTOBUILD`` stays set) except
        ``CODEMAP_INDEX_DIR``, which is always the record's value so an inherited one cannot redirect the query.

    No doctest — spawns a process; covered by pytest.
    """
    arguments = [
        "query",
        "--index",
        record.index_path,
        "--root",
        record.root,
        "--no-heal",
        "--timeout",
        str(seconds),
        "batch",
        "-",
    ]
    command = launch_command(executable, arguments)
    try:
        if command is None:
            # A checkout name containing ! or % cannot travel through cmd.exe. Drop the shared
            # directory prefix without changing cwd or relaxing the launcher's quoting checks.
            for position in (2, 4):  # --index and --root
                path = arguments[position]
                if Path(path).is_absolute() and ("!" in path or "%" in path):
                    arguments[position] = Path(os.path.relpath(path)).as_posix()
            command = launch_command(executable, arguments)
            if command is None:
                return ""
        completed = run_bounded(
            command,
            input=json.dumps(items).encode("utf-8"),
            env={**os.environ, "CODEMAP_INDEX_DIR": record.index_dir},
            timeout=seconds + _KILL_GRACE,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        # ValueError covers a path or environment value the platform cannot encode (a lone surrogate).
        return ""
    return completed.stdout.decode("utf-8-sig", errors="replace")


def _supplement_texts(family: str, record: ReviewedRecord) -> list[str]:
    """Answer every query of the family for the record's modules, retrying each unanswered one alone.

    Args:
        family: Key of :data:`QUERY_FAMILIES`.
        record: The accepted reviewed record; its modules must not be empty.

    Returns:
        One staged line per request position. A stale answer becomes the stale-evidence line and an answer
        from an index of another root (``index.root_mismatch``) the root-mismatch line, for the batch and for each
        retry alike. Missing answers name the query so a completed attempt is distinct from an interrupted append.

    No doctest — spawns processes; covered by pytest.
    """
    request = build_request(family, list(record.modules))
    executable = find_on_path("codemap-py")
    if executable is None:
        return [f"unanswered: {item['cmd']}\n" for item in request]
    batch = _run_reviewed_batch(executable, record, request, record.named * _BATCH_SECONDS_PER_MODULE)
    texts = _batch_texts(_batch_items(batch, whole=True), len(request), reject_root_mismatch=True)
    for position, item in enumerate(request):
        if texts[position] is None:
            retry = _run_reviewed_batch(executable, record, [item], QUERY_TIMEOUT)
            texts[position] = _batch_texts(_batch_items(retry, whole=True), 1, reject_root_mismatch=True)[0]
    return [text if text is not None else f"unanswered: {item['cmd']}\n" for text, item in zip(texts, request)]


def supplement(family: str, context: Path, snapshot: Path, stage: Path) -> str:
    """Produce the text one supplement family appends to the staged structural context.

    Args:
        family: Key of :data:`QUERY_FAMILIES`.
        context: The review's structural-context record.
        snapshot: The frozen pull-request metadata that names the reviewed head.
        stage: The staged context file; only read, so a second run sees what the first one appended.

    Returns:
        :data:`UNAVAILABLE_LINE` (once per stage) when the record is not usable for the reviewed head; an empty string
        when no module is left to query or every module already has a complete section of this family in the stage;
        otherwise the rendered text of the modules still missing one. A module counts as staged only when its section
        is complete (see :func:`_module_staged`), so a resume after an append that was cut short queries and appends
        exactly the modules it lost. When the stage does not end in a line feed (a cut mid-line), the text starts with
        one, so it never continues the broken line.

    Raises:
        DamagedRecordError: When the reviewed record's changed-module list holds a malformed entry.

    No doctest — reads files and spawns processes; covered by pytest.
    """
    try:
        staged_text = _read_regular(stage).decode("utf-8", errors="replace").replace("\r\n", "\n")
    except OSError:
        staged_text = ""
    staged = staged_text.split("\n")
    if staged_text.endswith("\n"):
        staged.pop()  # the piece after the final line feed is no line
    separator = "\n" if staged_text and not staged_text.endswith("\n") else ""
    record = load_reviewed_record(context, snapshot)
    if record is None:
        return "" if UNAVAILABLE_LINE in staged else f"{separator}{UNAVAILABLE_LINE}\n"
    pending = [module for module in record.modules if not _module_staged(family, module, staged)]
    if not pending:
        return ""
    texts = _supplement_texts(family, replace(record, modules=tuple(pending)))
    return separator + _render_texts(family, pending, texts)


def _module_staged(family: str, module: str, staged: list[str]) -> bool:
    """Tell whether the stage holds a complete section of ``family`` for ``module``.

    Require one line per query and the closing blank line. Explicit unanswered lines count as completed attempts.

    Args:
        family: Key of :data:`QUERY_FAMILIES`.
        module: Module name.
        staged: Lines of the stage, without line feeds.

    Returns:
        True when at least one complete section of the module is staged.

    Examples:
        >>> _module_staged("qa", "m", ["### QA queries: m", '{"a": 1}', '{"b": 2}', ""])
        True
        >>> _module_staged("qa", "m", ["### QA queries: m", '{"a": 1}', ""])
        False
        >>> _module_staged("qa", "n", ["### QA queries: m", '{"a": 1}', '{"b": 2}', ""])
        False
    """
    heading = f"### {HEADINGS[family]}: {module}"
    width = len(QUERY_FAMILIES[family])
    for position, line in enumerate(staged):
        if line != heading:
            continue
        body = staged[position + 1 : position + 2 + width]
        if len(body) != width + 1 or body[-1]:
            continue
        if all(text.strip() and not text.startswith("### ") for text in body[:-1]):
            return True
    return False


def _parser() -> argparse.ArgumentParser:
    """Build the command line: ``build``, ``render`` and ``supplement``."""
    parser = argparse.ArgumentParser(
        prog="codemap_batch.py",
        description="Build, render or run the batched per-module codemap-py supplement queries of oss:review.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("build", "Print the codemap-py query batch request JSON for the family."),
        ("render", "Read the batch result from stdin and print the staged per-module text."),
    ):
        command = sub.add_parser(name, help=text, description=text)
        if name == "render":
            command.add_argument(
                "--fallback",
                action="store_true",
                help="Rerun each query the batch left unanswered as a single 'codemap-py query --timeout 5' call.",
            )
        command.add_argument("family", choices=sorted(QUERY_FAMILIES), help="Query family.")
        command.add_argument("modules_file", type=Path, help="File with one dotted module name per line.")
    text = "Check the reviewed record, query its index and print the text to append to the staged context."
    command = sub.add_parser("supplement", help=text, description=text)
    command.add_argument("family", choices=sorted(QUERY_FAMILIES), help="Query family.")
    command.add_argument("--context", type=Path, required=True, help="Structural-context JSON of this review.")
    command.add_argument(
        "--snapshot",
        type=Path,
        required=True,
        help="Frozen pull-request metadata JSON naming the reviewed head (pr-meta.json).",
    )
    command.add_argument(
        "--stage", type=Path, required=True, help="Staged context file; read to stay idempotent, never written."
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the ``build``, ``render`` or ``supplement`` subcommand.

    Args:
        argv: Optional argv override (defaults to ``sys.argv[1:]``).

    Returns:
        Zero on success, one with a diagnostic and empty stdout for damaged module lists or invalid module
        encoding. Argument errors exit with status two.

    No doctest — reads stdin and writes raw bytes; covered by pytest.
    """
    args = _parser().parse_args(argv)
    if args.command == "supplement":
        try:
            output = supplement(args.family, args.context, args.snapshot, args.stage)
        except DamagedRecordError as exc:
            print(f"codemap_batch: {args.context}: {exc}; nothing staged", file=sys.stderr)
            return 1
    else:
        try:
            modules = load_modules(args.modules_file)
        except UnicodeDecodeError as exc:
            print(f"codemap_batch: {args.modules_file}: invalid UTF-8 at byte {exc.start}", file=sys.stderr)
            return 1
        if args.command == "build":
            output = json.dumps(build_request(args.family, modules))
        else:
            batch_text = sys.stdin.buffer.read().decode("utf-8-sig", errors="replace")
            output = render(args.family, modules, batch_text, fallback=args.fallback)
    # Bytes, not text mode: Windows text mode would turn the staged file's newlines into CRLF.
    sys.stdout.buffer.write(output.encode("utf-8"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    raise SystemExit(main())
