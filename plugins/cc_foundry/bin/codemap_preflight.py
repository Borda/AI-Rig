#!/usr/bin/env python
"""codemap_preflight.py — run one foundry agent's structural ``codemap-py`` pre-flight in a single call.

Six foundry agents (challenger, doc-scribe, perf-optimizer, qa-specialist, solution-architect, sw-engineer) each began
with the same hand-copied bash block: find the project's codemap index, then run the structural queries that agent
needs. The block differed between agents only in which queries it ran, so the six copies had to be kept in step by hand
and every agent spawn re-read all of it. This script keeps the one guard and one query table per agent in a single
place; each agent now carries a one-line call.

Usage:
    python -I "${CLAUDE_PLUGIN_ROOT}/bin/codemap_preflight.py" --profile NAME [--module M] [--fn F] [--fixture X]
        [--test-file T] [--skip Q,...]

    --profile NAME   Required. One of: challenger, doc-scribe, perf-optimizer, qa-specialist, solution-architect,
                     sw-engineer. Selects the query set (see PROFILES).
    --module M       Exact module name from the current index. Omit for an untargeted review: the queries then run
                     once per module behind the Python files the branch changed.
    --fn F           Reviewed function; used only together with ``--module``.
    --fixture X      Fixture name for ``fixture-rdeps``; honoured only by perf-optimizer and qa-specialist.
    --test-file T    Test file for ``fixture-graph``; honoured only by perf-optimizer and qa-specialist.
    --skip Q,...     Queries a supplied answer already settles under the agent's reuse gate, each named with the exact
                     target that answer was verified for: ``central`` (it has no target), else ``<query>=<target>``
                     (``rdeps=pkg.a``, ``fn-blast=pkg.a::f``, ``fixture-graph=tests/test_a.py``). Only that query for
                     that target is left out; the same query for any other module still runs. A bare per-target name, an
                     empty target or a name no profile runs is an argument error, never a wider skip. A target holding a
                     comma cannot be named; leave that query to run. Spaces within targets are literal.

A flag left empty falls back to the environment variable of the same role (``TARGET_MODULE``, ``TARGET_FN``,
``TARGET_FIXTURE``, ``TARGET_TEST_FILE``, ``SKIP_QUERIES``), as the bash blocks read them: ``TARGET_MODULE=x python …
--module "$TARGET_MODULE"`` expands the flag before the assignment applies, and without the fallback that call would
silently run untargeted. A non-empty flag that differs from that variable, when the variable is set (even to an empty
string), is an argument error: one of the two is a value left in the shell from an earlier call, and the helper cannot
tell which, so it never guesses a target or a skip list.

Output (stdout): stdout of every ``codemap-py query`` the profile runs, in table order, unlabelled and unmodified —
the agents read the raw JSON. A query that exits non-zero still contributes its stdout (``codemap-py`` prints its error
JSON there, so ``ok: false`` stays visible), and every query that exits non-zero, cannot start (status 127), overruns
its timeout (status 124) or is refused (status 126, below) gets one stderr line naming it; the remaining queries still
run. An untargeted run whose changed-module discovery fails (no comparison commit, a failed ``git diff``, a failed index
lookup) runs every other query, then reports the discovery on stderr as a failed step with status 1, so "the lookup
failed" never reads as "nothing changed". Nothing at all when ``codemap-py`` is not on PATH or the project has no index.

Exit status: that of the last step run, as the bash block's last command set it; 0 when no query runs. Argument errors
exit 2.

On native Windows ``codemap-py`` is a ``.cmd`` launcher, and ``cmd.exe`` reads ``&``, ``|``, ``%``, ``^``, quotes and
redirections in its arguments as command syntax. Batch queries allow ASCII letters, digits, spaces and
``_ . : / \\ @ + ~ -``. Fixture paths also allow non-modifier Unicode letters and decimal digits after checking Windows
code-page conversions. Unsafe arguments such as ``tests/R&D/test_api.py`` are refused before launch (status 126).

Executables (``codemap-py`` and ``git``) are looked up on ``PATH`` only. On native Windows ``shutil.which`` and a bare
program name both try the current directory first, so a reviewed checkout holding ``codemap-py.exe`` would run in place
of the installed provider; there the lookup walks ``PATH`` itself and a directory counts only when ``PATH`` names it.

Index lookup, byte-for-byte what the bash block did:

* The index directory anchors at the git root (``git rev-parse --show-toplevel``, else the working directory), never
  the working directory itself: a run from a subdirectory otherwise reports ``no_index`` while an index exists.
* The project name is the raw basename of that root, unsanitized. The scanner writes the index under the verbatim name,
  so a filter (``tr``, ``sed``) seeks a file that was never written, a permanent silent ``no_index`` for any directory
  holding a space, ``+`` or a non-ASCII character.
* ``CODEMAP_INDEX_DIR`` overrides ``<root>/.cache/codemap`` when set and non-empty.

Module names for the untargeted run come from ``codemap_changed_modules`` (the index's own ``name`` field), never from a
path transform: ``pkg/__init__.py`` is module ``pkg``, not ``pkg.__init__``, and an unindexed file resolves to nothing
rather than a guessed name.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# ``python -I`` drops the script directory, so the sibling import below needs it put back explicitly.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from codemap_changed_modules import (  # noqa: E402
    CleanupError,
    DiscoveryError,
    changed_modules,
    find_executable,
    launcher_accepts,
    run_capture,
)

#: One ``codemap-py query`` argument prefix; the module (or ``module::fn``) it targets is appended at run time.
Query = tuple[str, ...]

#: Upper bound for one child process, so a stuck query never holds an agent's pre-flight.
_QUERY_TIMEOUT_S = 60
_GIT_TIMEOUT_S = 30
_CODEMAP_EXECUTABLE = "codemap-py"
#: Blast-radius baseline run first by the profiles that want it.
_CENTRAL: Query = ("central", "--top", "5")
#: Status recorded for a child that could not start, and for one stopped at its timeout (the shell's conventions).
_STATUS_NOT_STARTED = 127
_STATUS_TIMED_OUT = 124
#: Status for a query not passed to a batch launcher because an argument could be read as ``cmd.exe`` syntax.
_STATUS_REFUSED = 126
#: Status for an untargeted run whose changed modules could not be determined.
_STATUS_DISCOVERY_FAILED = 1
#: Name of the pseudo-step reported when the changed-module discovery fails.
_DISCOVERY_STEP: tuple[str, ...] = ("changed-modules",)


@dataclass(frozen=True)
class Profile:
    """The queries one agent's pre-flight runs.

    Attributes:
        central: Run ``central --top 5`` first, whatever the target.
        module_queries: Prefixes run once per module: the explicit ``--module``, else every changed module.
        fn_queries: Prefixes run only with both ``--module`` and ``--fn``; ``module::fn`` is appended.
        fixture_queries: Run ``fixture-rdeps`` / ``fixture-graph`` for ``--fixture`` / ``--test-file`` after the
            module queries, whether or not a module is set.
    """

    central: bool
    module_queries: tuple[Query, ...]
    fn_queries: tuple[Query, ...] = ()
    fixture_queries: bool = False


@dataclass(frozen=True)
class QueryResult:
    """What one child process left behind.

    Attributes:
        query: The ``codemap-py query`` arguments, or the full command for another program.
        status: Exit status; 127 when it could not start, 124 when stopped at its timeout, 126 when refused.
        stdout: Its standard output, possibly empty.
        reason: Why the helper itself failed or refused the step; empty for a child's own exit status.
    """

    query: Query
    status: int
    stdout: str
    reason: str = ""


@dataclass(frozen=True)
class Target:
    """What the pre-flight is about; an empty string means "not given"."""

    module: str = ""
    fn: str = ""
    fixture: str = ""
    test_file: str = ""


#: Closed set of agents, each with its query table. A new agent needs a row here and a ``--profile`` line in its file.
PROFILES: dict[str, Profile] = {
    "challenger": Profile(central=True, module_queries=(("rdeps",),), fn_queries=(("fn-blast",),)),
    "doc-scribe": Profile(central=False, module_queries=(("undocumented",), ("xrefs", "--broken"))),
    "perf-optimizer": Profile(
        central=True,
        module_queries=(("subprocess-deps",),),
        fn_queries=(("fn-blast",),),
        fixture_queries=True,
    ),
    "qa-specialist": Profile(
        central=False,
        module_queries=(("uncovered", "--top", "20"), ("coverage-gap", "--threshold", "0.8")),
        fn_queries=(("mock-rdeps",),),
        fixture_queries=True,
    ),
    "solution-architect": Profile(
        central=True,
        module_queries=(("rdeps",), ("deps",)),
        fn_queries=(("xrefs",),),
    ),
    "sw-engineer": Profile(
        central=True,
        module_queries=(("rdeps",),),
        fn_queries=(("fn-rdeps",), ("fn-blast",), ("symbol",)),
    ),
}


#: Every query name a profile can run; ``--skip`` accepts exactly these.
QUERY_NAMES = frozenset(
    {_CENTRAL[0], "fixture-rdeps", "fixture-graph"}
    | {query[0] for profile in PROFILES.values() for query in (*profile.module_queries, *profile.fn_queries)}
)


def skip_key(query: Query) -> str:
    """Return the ``--skip`` entry naming exactly this query: ``central``, else ``<query name>=<its target>``.

    Examples:
        >>> skip_key(("central", "--top", "5"))
        'central'
        >>> skip_key(("xrefs", "--broken", "pkg.a"))
        'xrefs=pkg.a'
    """
    return _CENTRAL[0] if query == _CENTRAL else f"{query[0]}={query[-1]}"


def plan(
    profile: Profile, target: Target, changed: Callable[[], Sequence[str]], skip: frozenset[str] = frozenset()
) -> list[Query]:
    """Return the ``codemap-py query`` arguments *profile* runs for *target*, in run order.

    Args:
        profile: The agent's query table.
        target: Module, function, fixture and test file; empty fields are unset.
        changed: Supplies the changed modules; called only when ``target.module`` is empty.
        skip: :func:`skip_key` entries already settled by a supplied answer; only those exact queries are left out.

    Returns:
        Query argument tuples, without the ``codemap-py query`` prefix.

    Examples:
        >>> plan(PROFILES["challenger"], Target(module="pkg", fn="f"), lambda: [])
        [('central', '--top', '5'), ('rdeps', 'pkg'), ('fn-blast', 'pkg::f')]
        >>> plan(PROFILES["doc-scribe"], Target(), lambda: ["a", "b"])
        [('undocumented', 'a'), ('xrefs', '--broken', 'a'), ('undocumented', 'b'), ('xrefs', '--broken', 'b')]
        >>> plan(PROFILES["sw-engineer"], Target(fn="f"), lambda: [])  # --fn without --module is ignored
        [('central', '--top', '5')]
        >>> plan(PROFILES["sw-engineer"], Target(module="pkg"), lambda: [], frozenset({"central"}))
        [('rdeps', 'pkg')]
        >>> plan(PROFILES["sw-engineer"], Target(), lambda: ["a", "b"], frozenset({"rdeps=a"}))
        [('central', '--top', '5'), ('rdeps', 'b')]
    """
    queries: list[Query] = [_CENTRAL] if profile.central else []
    if target.module:
        queries += [(*prefix, target.module) for prefix in profile.module_queries]
        if target.fn:
            qualified = f"{target.module}::{target.fn}"
            queries += [(*prefix, qualified) for prefix in profile.fn_queries]
    else:
        for module in changed():
            queries += [(*prefix, module) for prefix in profile.module_queries]
    if profile.fixture_queries:
        if target.fixture:
            queries.append(("fixture-rdeps", target.fixture))
        if target.test_file:
            queries.append(("fixture-graph", target.test_file))
    return [query for query in queries if skip_key(query) not in skip]


def _run(argv: Sequence[str], timeout: float, cwd: Path | None = None) -> QueryResult:
    """Run a child and return its status and stdout whatever the status; 127 when it cannot start, 124 on timeout."""
    try:
        status, stdout = run_capture(argv, timeout, cwd)
    except subprocess.TimeoutExpired:
        return QueryResult(tuple(argv), _STATUS_TIMED_OUT, "")
    except OSError:
        return QueryResult(tuple(argv), _STATUS_NOT_STARTED, "")
    return QueryResult(tuple(argv), status, stdout)


def _run_query(codemap: str, query: Query) -> QueryResult:
    """Run one ``codemap-py query``; its stdout carries the error JSON of a failed query.

    A batch launcher (``.cmd``/``.bat``) receives the query only when every argument is plain data to ``cmd.exe``;
    otherwise nothing runs and the result is refused with status 126.
    """
    if not launcher_accepts(codemap, query, unicode_paths=query[0] == "fixture-graph"):
        reason = "an argument holds characters a batch launcher would read as command syntax; not run"
        return QueryResult(query, _STATUS_REFUSED, "", reason)
    result = _run([codemap, "query", *query], _QUERY_TIMEOUT_S)
    return QueryResult(query, result.status, result.stdout)


def project_root(cwd: Path) -> Path:
    """Return the git top-level directory containing *cwd*, else *cwd* itself.

    Args:
        cwd: Directory the pre-flight was started from.

    Returns:
        The directory the index lives under; *cwd* when git is absent or *cwd* is outside a repository.
    """
    git = find_executable("git")
    out = _run([git, "rev-parse", "--show-toplevel"], _GIT_TIMEOUT_S, cwd) if git else None
    top = out.stdout.removesuffix("\n") if out and out.status == 0 else ""
    if sys.platform == "win32":
        top = top.removesuffix("\r")
    return Path(top) if top else cwd


def index_file(cwd: Path, environ: Mapping[str, str]) -> Path:
    """Return the path the project's codemap index would have, anchored at the git root.

    Args:
        cwd: Directory the pre-flight was started from.
        environ: Environment; a non-empty ``CODEMAP_INDEX_DIR`` replaces ``<root>/.cache/codemap``.

    Returns:
        ``<index dir>/<raw root basename>.json``; the file may not exist.
    """
    root = project_root(cwd)
    index_dir = environ.get("CODEMAP_INDEX_DIR") or root / ".cache" / "codemap"
    return Path(index_dir) / f"{root.name}.json"


def run_preflight(
    profile: Profile, target: Target, environ: Mapping[str, str] | None = None, skip: frozenset[str] = frozenset()
) -> Iterator[QueryResult]:
    """Run each query *profile* needs; run nothing when codemap or its index is unavailable.

    Args:
        profile: The agent's query table.
        target: What to query about.
        environ: Environment for ``CODEMAP_INDEX_DIR``; defaults to ``os.environ``.
        skip: :func:`skip_key` entries already settled by a supplied answer.

    Yields:
        One result per query, in run order, failed ones included; for an untargeted run whose changed modules could
        not be determined, a final failed ``changed-modules`` step with the cause.

    Examples:
        No doctest — spawns git and codemap-py; covered by pytest against a temporary repository.
    """
    codemap = find_executable(_CODEMAP_EXECUTABLE)
    if codemap is None:
        return
    if not index_file(Path.cwd(), os.environ if environ is None else environ).is_file():
        return
    discovery_error = ""

    def _changed() -> Sequence[str]:
        nonlocal discovery_error
        try:
            return changed_modules()
        except DiscoveryError as error:
            discovery_error = str(error)
            return []

    # Discovery itself needs the index, with a shorter lock deadline than the baseline.
    if profile.central and skip_key(_CENTRAL) not in skip:
        yield _run_query(codemap, _CENTRAL)
        skip = skip | {skip_key(_CENTRAL)}
    for query in plan(profile, target, _changed, skip):
        yield _run_query(codemap, query)
    if discovery_error:
        yield QueryResult(_DISCOVERY_STEP, _STATUS_DISCOVERY_FAILED, "", f"discovery failed: {discovery_error}")


def _skip_entries(raw: str) -> frozenset[str]:
    """Parse comma-separated entries without splitting an exact target at whitespace.

    Raises:
        argparse.ArgumentTypeError: An entry names no query a profile runs, names a per-target query without its
            target, or gives ``central`` a target.
    """
    entries = frozenset(part.lstrip() for part in raw.split(",") if part.strip())
    bad = sorted(entry for entry in entries if not _valid_skip_entry(entry))
    if bad:
        raise argparse.ArgumentTypeError(
            f"unusable skip entry(s): {', '.join(bad)}; use central or <query>=<exact target of the supplied answer>"
        )
    return entries


def _valid_skip_entry(entry: str) -> bool:
    """Report whether ``entry`` names one query for one target, so it can never skip more than that."""
    if entry == _CENTRAL[0]:
        return True
    name, separator, target = entry.partition("=")
    return bool(separator and target) and name in QUERY_NAMES - {_CENTRAL[0]}


def _flag_or_environment(flag: str, name: str, environ: Mapping[str, str]) -> str:
    """Return the flag value, or the environment's when the flag is empty; refuse a flag the environment contradicts.

    Raises:
        argparse.ArgumentTypeError: Both are given and differ, so one is a stale value from an earlier call.
    """
    current = environ.get(name)
    if flag and current is not None and current != flag:
        raise argparse.ArgumentTypeError(
            f"flag value {flag!r} disagrees with {name}={current!r}; set the value once, as the flag or the variable"
        )
    return flag or current or ""


def _target_from(args: argparse.Namespace, environ: Mapping[str, str]) -> Target:
    """Build the target, letting an empty flag fall back to its ``TARGET_*`` environment variable.

    Raises:
        argparse.ArgumentTypeError: A flag and its environment variable disagree.
    """
    return Target(
        module=_flag_or_environment(args.module, "TARGET_MODULE", environ),
        fn=_flag_or_environment(args.fn, "TARGET_FN", environ),
        fixture=_flag_or_environment(args.fixture, "TARGET_FIXTURE", environ),
        test_file=_flag_or_environment(args.test_file, "TARGET_TEST_FILE", environ),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Print the profile's query results to stdout.

    Args:
        argv: Optional argument list (defaults to ``sys.argv[1:]``).

    Returns:
        The exit status of the last query run, 0 when none runs.

    Examples:
        No doctest — spawns git and codemap-py; covered by pytest against a temporary repository.
    """
    parser = argparse.ArgumentParser(prog="codemap_preflight.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", required=True, choices=sorted(PROFILES), help="Agent whose query set to run.")
    parser.add_argument("--module", default="", help="Exact indexed module name; omit to query the changed modules.")
    parser.add_argument("--fn", default="", help="Reviewed function; used only with --module.")
    parser.add_argument("--fixture", default="", help="Fixture name for fixture-rdeps (perf-optimizer, qa-specialist).")
    parser.add_argument("--test-file", default="", help="Test file for fixture-graph (perf-optimizer, qa-specialist).")
    parser.add_argument(
        "--skip", default="", help="Settled queries: central, or <query>=<target> per supplied answer, comma-separated."
    )
    args = parser.parse_args(argv)
    try:
        skip = _skip_entries(_flag_or_environment(args.skip, "SKIP_QUERIES", os.environ))
        target = _target_from(args, os.environ)
    except argparse.ArgumentTypeError as error:
        parser.error(str(error))
    status = 0
    try:
        for result in run_preflight(PROFILES[args.profile], target, skip=skip):
            sys.stdout.write(result.stdout)
            if result.status:
                detail = f": {result.reason}" if result.reason else ""
                step = " ".join(result.query)
                print(f"codemap_preflight: query {step} failed (status {result.status}){detail}", file=sys.stderr)
            status = result.status
    except CleanupError as error:
        print(f"codemap_preflight: {error}", file=sys.stderr)
        return _STATUS_TIMED_OUT
    return status


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
