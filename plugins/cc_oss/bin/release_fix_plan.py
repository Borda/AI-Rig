#!/usr/bin/env python
"""Record the findings of a release and carry their fixes from the choice to the release branch, across sessions.

## Purpose

Hold the parts of the release fix step that must not depend on judgement or on one session: every finding keeps its
ID and its details, every chosen one has exactly one owner, two packages never share a file, release-preparation
files stay out of every fix, a pull request counts only when it belongs to this fix, a fix counts as landed only
when the release branch holds it, and every fix has exactly one next step.

## Scope

One record per release branch, ``.plans/active/release-fixes-<branch>-<hash>/`` in the primary checkout, ignored by
Git and found again by any later run. It holds ``findings.json`` and ``run.json`` (see ``_release_findings.py``),
``audited.txt``, the landing reports and one numbered directory per set of fixes with ``plan.json`` and, for pull
requests, ``prs.tsv`` (both written by the release run) and ``state.json``. A row of ``prs.tsv`` is
``<slug><TAB><pull request URL>``, or ``<slug><TAB>-`` while the user has the commands to open it and has not named its
address yet. A pull request is read only by that address. Private refs under ``refs/release-fixes/`` keep the verified
commits. The script never commits, pushes, merges or opens a pull request.

## Usage

``python release_fix_plan.py <command> --branch NAME [--repo-root DIR]`` with one of these commands:

- ``begin mode=prepare|audit KEY=VALUE ...``: begin a run, before anything is landed or pinned.
- ``pin KEY=VALUE ... --end SHA [--open-findings FILE]``: record the head this run audits, and the audit answers for
  everything the branch holds there. A waiver or deferral of an earlier run stays while it was given for the same
  release and the files its finding names are unchanged; every other one is taken back. ``next`` names the same release
  as the version a later run gives while the published baseline is the same.
- ``reviewed``: record that every reviewer finished on the pinned range, so the next run reviews only what came later.
- ``save --findings FILE``: add findings (a JSON list) or change the ones named by ``id``; prints every ID.
- ``note KEY=VALUE ...``: save what a resumed run must find again.
- ``show [--offline]``: everything recorded, how far the run came and the next step of each fix.
- ``table [--public] [--out FILE]``: the findings as Markdown, for a report or for the repository.
- ``checkout [--end SHA]``: whether the release checkout can take a landing now.
- ``targets --end SHA``: branches a fix pull request could go to.
- ``add``: create the directory for a new set of fixes.
- ``start [--worktrees DIR]``: create one worktree and branch per package that has none.
- ``verify --slug NAME --commit SHA``: accept the commit whose checks passed.
- ``answer --slug NAME[,NAME] here|later --reason TEXT [--commit SHA]``: what the user decided about fixes that did not
  land. ``here``: the content was brought in by hand, and the audit judges it. ``later``: this run goes on without it.
- ``drop --slug NAME [ID ...] --reason TEXT``: take a package or some of its findings out; they are open again.
- ``landed``: at the release gate, compare the release branch with the verified fixes.
- ``close [--reason TEXT]``: end the run. The record stays while a fix is out or a finding is unresolved, and then until
  a tag holds every fix; the next ``begin`` archives it. ``--reason`` gives the user's words that end it without a tag.

Only ``show`` and ``targets`` call ``gh``; ``start`` asks the Git remote which branch names are taken.

## Outputs

``KEY=value`` lines on standard output, columns separated by tabs. ``RUN=phase`` is ``begun``, ``pinned``,
``proved`` (the release gate is over) or ``closed``; it follows the commands. ``NEXT=<slug>`` is followed by the one
step that is due and its reason or Git command:

- ``start``, ``fix``, ``collect``, ``publish``, ``run`` (the printed command), ``here`` (``answer here`` with the
  printed commit) and ``drop`` are steps of the run.
- ``ask`` needs the user, ``prove`` needs ``landed``, ``leave`` waits for a later run, ``done`` needs nothing.

``GATE=`` sums them up as ``work``, ``ask``, ``prove`` or ``go on``. ``STATE=`` gives the state behind a step,
``BRINGS=`` a file a merge would bring in besides the fix. ``landed`` prints ``LANDED=``, ``NOT_LANDED=``,
``PARTIAL=``, ``UNAUDITED=`` for a file nobody audited, ``COMMIT=`` for every commit after the audited head and
``RERUN=`` when the release cannot be ready before another ``prepare``; any commit after the first proof leads to it
unless it changes nothing or only release files: a changelog, the documents and the demo in the directory of this
version under ``releases/``, the root ``DRAFT.md``. ``note changelog=<path>`` names a changelog without an extension.

A release is everything since the last published one, and it gets one round of finding and fixing. The round ends with
``note triage=<answer>``, in an ``audit`` only once a fix was started. From then on, in that run and in every later one
on this branch until the next publication, ``save`` defers a ``medium`` release finding it sees for the first time.
``save``, ``pin`` and ``show`` name it in a ``LATE=`` line; ``open`` together with the user's answer takes it back in.
``critical`` and ``high`` findings and a failed required gate (``"gate": true``) stay open. ``pin`` and ``show`` print
``ROUND=closing`` in a later run. A tag publishes, and so does ``close --reason``.

``pin`` and ``show`` print ``REVIEW=full`` or ``REVIEW=delta`` with the commits reviewers have to read, or
``REVIEW=none`` when all of them were read before; ``ANSWERED=`` for an earlier answer that still holds; and
``SETTLE=`` for a source file that two landed sets of fixes of this release already changed: the user decides before a
third one. A run tells its release from earlier ones by the start of its range: ``start=``, or the first end of
``range=``.

``pin`` prints ``LANDED=``, ``HANDED=`` for a fix that was brought in by hand, ``COMMIT=``, ``CHECK=`` for a resolved
finding that no tag holds yet and that was judged at another head, and ``OTHER_LIST=`` when the open-findings list was
not written here. A ``CHECK=`` finding keeps its state: the audit judges it again and saves it, and before that
``landed`` is refused. ``show`` repeats the ``CHECK=`` lines, the other list as ``RUN=other_list`` and the reports,
marked ``BEFORE_AUDIT`` for what this run landed before its audit and ``EARLIER_RUN`` while it has not pinned its head.

## Failure

Exit 1 with one ``! BLOCKED — <reason>`` line per problem on standard output; exit 2 for invalid arguments. A
package that did not land is a result of ``landed``, not a failure; exit 1 there means the check was not possible,
which the saved report then says too.

## Used by

OSS Rig ``skills/release/modes/{audit,prepare,resolve-findings}.md`` and Codex Rig ``skills/release``. Both plugins
ship the same bytes: ``propagate_shared.py`` copies the OSS Rig files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from enum import Enum
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any

# Isolated Python omits the directory containing the shipped sibling modules.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import program_command, run_bounded  # noqa: E402
from _release_findings import (  # noqa: E402
    ANSWERED,
    FINDING_ID,
    Finding,
    Findings,
    FixPlanError,
    RunHeader,
    needs_answer,
    read_json,
    repeats_answer,
    table,
    waits_for_next_release,
    write_text,
    written_by,
)

try:
    from worktree_alias import link_tree
except ImportError:  # only a plugin that places its trees under .claude/worktrees ships the alias helper
    link_tree = None  # type: ignore[assignment]

#: Seconds for one local Git call; creating a worktree of a large repository is the slowest of them.
_GIT_TIMEOUT = 120
#: Seconds for one GitHub read.
_GH_TIMEOUT = 60
#: Files GitHub lists for one pull request before it cuts the list.
_GH_FILES = 100
#: Paths one Git call receives as arguments.
_PATHS_PER_CALL = 100
#: Remote branches compared when looking for the one a release branch was cut from, newest first.
_BRANCH_SCAN = 200
#: Branches offered besides the default and the release branch; the question that lists them holds four options.
_MAX_CLOSER = 2
#: Equally close branches compared with each other to find the one the others were cut from.
_TIE_SCAN = 12
#: Start of every branch name this script creates.
_BRANCH_PREFIX = "release-fix-"
#: Approval questions stack at most four per call, so one call covers every push of a set.
MAX_PACKAGES = 4
#: Where fix worktrees go unless the caller names another directory of the primary checkout.
_WORKTREES = ".claude/worktrees"
#: Oldest Git that lists worktrees in a form every path survives.
_GIT_VERSION = (2, 36)
#: Landing report of the current run, and of the fixes it landed before it pinned its range.
_LANDING = "landing.txt"
#: Published baseline and the head up to which every reviewer finished.
_REVIEWED = "reviewed.txt"
#: Published baseline since which the release already had its one round of finding and fixing.
_ROUND = "round.txt"
#: What stands there while nothing is published yet.
_NO_BASELINE = "-"
_LANDING_BEFORE = "landing-before.txt"
#: Git files that exist only while an operation waits to be continued; a landing would stop on any of them.
_PENDING = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer")

_SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
#: The ``owner/name`` part of an HTTPS, SSH or scp-like Git address.
_REPO_PATH = re.compile(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$")
#: The host part of the same address; an SSH alias looks like a host.
_REMOTE_HOST = re.compile(r"(?:[a-z+]+://)?(?:[^@/]+@)?([^:/]+)")
_DOCUMENT = r"\.(md|mdx|markdown|rst|txt|adoc|asciidoc)"
#: A changelog document, one per version included, not a source file whose name merely starts with the word.
_CHANGELOG = re.compile(rf"changelog({_DOCUMENT})?|changelog[-_.]?v?\d[\w.-]*{_DOCUMENT}")
#: What the changelog lookup of a release accepts: the word in capitals, whatever follows it.
_CHANGELOG_NAME = re.compile(rf"CHANGELOG([^.]*|.*(?i:{_DOCUMENT}))")
#: A document by its extension.
_IS_DOCUMENT = re.compile(rf"(?i:{_DOCUMENT})$")
#: Files a run writes below ``releases/<version>`` that are no documents.
_DEMOS = ("demo.py", "demo.ipynb")
#: Repository paths inside the free text of a finding's location.
_CITED = re.compile(r"[\w.@+-]+(?:/[\w.@+-]+)*/?")
#: Version of a run that does not know its target yet.
_UNNAMED = "next"
#: Files whose repeated fixes say nothing about unstable code.
_NOT_SOURCE = re.compile(rf"(^|/)(tests?|docs?|examples)/|{_DOCUMENT}$|\.(lock|toml|cfg|ini|ya?ml|json|ipynb)$")
#: Landed sets of fixes to one source file after which another patch needs the user's decision.
_FIX_ROUNDS = 2
_PR_URL = re.compile(r"https://[^/\s]+/[^/\s]+/[^/\s]+/pull/[1-9][0-9]*")
_COMMANDS = (
    *("begin", "pin", "reviewed", "save", "note", "show", "table", "checkout", "targets"),
    *("add", "start", "verify", "answer", "drop", "landed", "close"),
)


class Route(str, Enum):
    """Where the fixes land."""

    IN_PLACE = "in-place"
    ONE_PR = "one-pr"
    FOCUSED_PRS = "focused-prs"


@dataclass(frozen=True)
class Package:
    """One worker's share of the findings and the only files it may change."""

    slug: str
    findings: tuple[str, ...]
    files: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    """The findings the user chose to resolve and how they are divided."""

    version: str
    route: Route
    end: str
    target: str
    remote: str
    selected: tuple[str, ...]
    lead: tuple[str, ...]
    packages: tuple[Package, ...]


@dataclass(frozen=True)
class Started:
    """The branch and worktree of one package and how far it came."""

    branch: str
    worktree: str
    base: str
    #: Last commit ``verify`` accepted; empty until then.
    tip: str = ""
    #: Release head that holds the fix as verified, or as the user brought it in; empty until then.
    landed: str = ""
    #: True once an audit covered that head; from then on the audit answers for the fix.
    settled: bool = False
    #: ``here`` or ``later`` once it was decided what this run does about the fix, with the words that go with it.
    answer: str = ""
    words: str = ""
    #: What the last read of its pull request left to settle, so that equal files alone do not count as landed.
    unsettled: str = ""
    #: When the worktree was recorded, in seconds.
    since: int = 0
    #: Published baseline of the run that found the fix landed; empty until a run that names one.
    start: str = ""


@dataclass
class FixSet:
    """The fixes one triage answer started: their plan and what has been recorded about them."""

    path: Path
    plan: Plan
    state: dict[str, Started] = field(default_factory=dict)

    def save(self) -> None:
        """Record every created worktree, its verified tip and its landing."""
        write_text(
            self.path / "state.json", json.dumps({slug: vars(item) for slug, item in self.state.items()}, indent=2)
        )


@dataclass(frozen=True)
class Item:
    """One package with the set it belongs to and its recorded worktree, if any."""

    owner: FixSet
    package: Package
    entry: Started | None


def _strings(value: Any, label: str) -> tuple[str, ...]:
    """Return a JSON list of strings as a tuple, or refuse it by name."""
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise FixPlanError(f"plan.json: {label} must be a list of non-empty strings")
    return tuple(value)


def load_plan(directory: Path) -> Plan:
    """Read ``plan.json`` and check its field types; :func:`plan_problems` checks what the fields say.

    Args:
        directory: Directory of one set of fixes.

    Returns:
        The typed plan.

    Raises:
        FixPlanError: A field is missing or has the wrong type.
    """
    data = read_json(directory / "plan.json", dict)
    try:
        route = Route(data.get("route"))
    except ValueError:
        raise FixPlanError(f"plan.json: route must be one of {', '.join(item.value for item in Route)}") from None
    raw_packages = data.get("packages")
    if not isinstance(raw_packages, list) or not all(isinstance(item, dict) for item in raw_packages):
        raise FixPlanError("plan.json: packages must be a list of objects")
    texts = {key: data.get(key, "") for key in ("version", "end", "target", "remote")}
    if not all(isinstance(value, str) for value in texts.values()):
        raise FixPlanError("plan.json: version, end, target and remote must be strings")
    packages = tuple(
        Package(
            slug=str(item.get("slug", "")),
            findings=_strings(item.get("findings"), "package findings"),
            files=_strings(item.get("files"), "package files"),
        )
        for item in raw_packages
    )
    return Plan(
        route=route,
        selected=_strings(data.get("selected"), "selected"),
        lead=_strings(data.get("lead", []), "lead"),
        packages=packages,
        **texts,
    )


def is_release_file(path: str) -> bool:
    """Tell whether a repository path belongs to release preparation, which no fix may change.

    Args:
        path: Repository path with forward slashes.

    Returns:
        True for anything under the root ``releases`` directory, any changelog document and the root ``DRAFT.md``.

    Examples:
        >>> [is_release_file(p) for p in ("releases/v1/DRAFT.md", "docs/changelog-2.x.rst", "DRAFT.md")]
        [True, True, True]
        >>> [is_release_file(p) for p in ("docs/CHANGELOG-en.md", "CHANGELOG_old.rst")]
        [True, True]
        >>> [is_release_file(p) for p in ("src/releases/io.py", "src/changelog_parser.py", "docs/changelog-guide.md")]
        [False, False, False]
    """
    parts = PurePosixPath(path.lower()).parts
    return bool(parts) and (
        parts[0] == "releases"
        or parts == ("draft.md",)
        or _CHANGELOG.fullmatch(parts[-1]) is not None
        or _CHANGELOG_NAME.fullmatch(PurePosixPath(path).name) is not None
    )


def _is_changelog(path: str) -> bool:
    """Tell whether a file is a changelog for certain: a document of that name, never a program called like it.

    Examples:
        >>> [_is_changelog(p) for p in ("docs/CHANGELOG.md", "CHANGELOG", "changelog-2.x.rst")]
        [True, True, True]
        >>> [_is_changelog(p) for p in ("bin/changelog", "src/CHANGELOG-hook", "releases/v1/DRAFT.md", "DRAFT.md")]
        [False, False, False, False]
    """
    name = PurePosixPath(path).name
    return name == "CHANGELOG" or (
        name.lower().startswith("changelog") and is_release_file(name) and _IS_DOCUMENT.search(name) is not None
    )


def _is_plain(path: str) -> bool:
    """Tell whether a text is a repository path as Git spells it."""
    pure = PurePosixPath(path)
    return not ("\\" in path or pure.is_absolute() or ".." in pure.parts or pure.as_posix() != path or ":" in path)


def _path_problem(path: str) -> str:
    """Name what makes an owned path unusable, or return an empty string."""
    if not _is_plain(path):
        return f"{path!r} is not a plain repository path"
    if is_release_file(path):
        return f"{path} belongs to release preparation; only the step that writes it can fix its finding"
    return ""


def _repeated(values: list[str]) -> list[str]:
    """Return the values that occur more than once, sorted."""
    return sorted(value for value, count in Counter(values).items() if count > 1)


def plan_problems(plan: Plan) -> list[str]:
    """List every reason a plan cannot be started.

    Args:
        plan: Typed plan.

    Returns:
        One sentence per problem; empty when the plan is usable.

    Examples:
        >>> package = Package("io", ("R1",), ("a.py",))
        >>> plan_problems(Plan("v1", Route.IN_PLACE, "a" * 40, "", "", ("R1", "R2"), ("R2",), (package,)))
        []
    """
    owned = [finding for package in plan.packages for finding in package.findings] + list(plan.lead)
    slugs = [package.slug for package in plan.packages]
    # Two spellings that differ only in case are one file on Windows and on a default macOS volume.
    files = [path for package in plan.packages for path in {name.casefold() for name in package.files}]
    limit = 1 if plan.route is Route.ONE_PR else MAX_PACKAGES
    problems = [f"{item!r} is not a finding ID" for item in plan.selected if not FINDING_ID.fullmatch(item)]
    problems += [f"finding {item} has no owner" for item in sorted(set(plan.selected) - set(owned))]
    problems += [f"finding {item} was not selected" for item in sorted(set(owned) - set(plan.selected))]
    problems += [f"finding {item} has more than one owner" for item in _repeated(owned)]
    problems += [f"package slug {slug!r} is invalid" for slug in slugs if not _SLUG.fullmatch(slug)]
    problems += [f"package slug {slug} is used twice" for slug in _repeated(slugs)]
    problems += [f"{path} is owned by more than one package" for path in _repeated(files)]
    problems += [
        f"package {item.slug} has no finding or no file"
        for item in plan.packages
        if not item.findings or not item.files
    ]
    problems += [issue for item in plan.packages for path in item.files if (issue := _path_problem(path))]
    if len(plan.packages) > limit:
        problems.append(f"{len(plan.packages)} packages; the {plan.route.value} route takes at most {limit}")
    if not plan.version:
        problems.append("the release version is missing")
    if not _COMMIT.fullmatch(plan.end):
        problems.append("end is not a full commit id")
    if plan.route is not Route.IN_PLACE and not (plan.target and plan.remote):
        problems.append("a pull-request route needs its target branch and remote")
    return problems


class Repo:
    """Git and GitHub calls for one checkout and one release branch."""

    def __init__(self, root: Path, branch: str) -> None:
        self.root = root
        self.branch = branch
        self._paths: dict[tuple[str, ...], tuple[frozenset[str], frozenset[str]]] = {}
        self._changes: dict[tuple[str, str], frozenset[str]] = {}
        version = re.search(r"(\d+)\.(\d+)", self.git("version"))
        if version is None or tuple(map(int, version.groups())) < _GIT_VERSION:
            needed = ".".join(map(str, _GIT_VERSION))
            raise FixPlanError(f"release fixes need Git {needed} or newer, found {version[0] if version else 'none'}")
        # Git reads path arguments relative to the directory it runs in; every path here starts at the top.
        self.root = Path(self.git("rev-parse", "--show-toplevel").rstrip("\r\n"))

    def call(self, *args: str, cwd: Path | None = None) -> tuple[int, str, str]:
        """Run Git and return its exit code, output and error text."""
        return _run("git", ["-C", str(cwd or self.root), *args], _GIT_TIMEOUT)

    def git(self, *args: str, cwd: Path | None = None) -> str:
        """Run Git and return its output, or refuse with Git's own reason."""
        code, out, err = self.call(*args, cwd=cwd)
        if code:
            raise FixPlanError(f"git {args[0]} failed: {err.strip() or f'exit {code}'}")
        return out

    def commit(self, name: str) -> str:
        """Return the commit a name stands for, or an empty string."""
        code, out, _ = self.call("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
        return "" if code else out.strip()

    @cached_property
    def release(self) -> str:
        """Return the head of the release branch itself, whatever is checked out; one command judges one head."""
        found = self.commit(f"refs/heads/{self.branch}")
        if not found:
            raise FixPlanError(f"this repository has no local branch {self.branch}")
        return found

    def ancestor(self, old: str, new: str) -> bool:
        """Tell whether one commit is in the history of another."""
        return self.call("merge-base", "--is-ancestor", old, new)[0] == 0

    def names(self, *args: str) -> list[str]:
        """Return the paths a NUL-separated Git listing prints, reading every path argument literally."""
        return [name for name in self.git("--literal-pathspecs", *args).split("\0") if name]

    def changed(self, old: str, new: str, *paths: str) -> list[str]:
        """Return the files that differ between two commits, a rename counting as both of its names."""
        options = ("--name-only", "-z", "--no-renames", "--ignore-submodules=none")
        return self.names("diff", *options, old, new, "--", *paths)

    def all_changed(self, old: str, new: str) -> frozenset[str]:
        """Return every file that differs between two commits, asking Git once per pair."""
        if (old, new) not in self._changes:
            self._changes[old, new] = frozenset(self.changed(old, new))
        return self._changes[old, new]

    def paths(self, *commits: str) -> tuple[frozenset[str], frozenset[str]]:
        """Return every tracked path of some commits and every file ending among them, asking Git once."""
        if commits not in self._paths:
            tracked = {path for one in commits for path in self.names("ls-tree", "-r", "-z", "--name-only", one)}
            endings = {PurePosixPath(path).suffix for path in tracked} - {""}
            self._paths[commits] = frozenset(tracked), frozenset(endings)
        return self._paths[commits]

    def touched(self, span: str) -> list[str]:
        """Return every file a commit of a range changed, also one that a later commit changed back."""
        listing = self.git("log", "--no-show-signature", "--format=", "--name-only", "-z", "--no-renames", span)
        # Git puts one line break before the first name of a commit; any other one belongs to the name.
        return sorted({name.removeprefix("\n") for name in listing.split("\0")} - {""})

    def content(self, commit: str, paths: Iterable[str]) -> dict[str, str]:
        """Return the mode, type and object of each path at a commit; a path that does not exist there is left out."""
        # In parts: a merge can bring in more paths than one Windows command line holds.
        known = list(paths)
        parts = [known[index : index + _PATHS_PER_CALL] for index in range(0, len(known), _PATHS_PER_CALL)]
        rows = [row for part in parts for row in self.names("ls-tree", "-z", "--full-tree", commit, "--", *part)]
        return {path: entry for entry, path in (row.split("\t", 1) for row in rows)}

    def differing(self, old: str, new: str, paths: list[str]) -> list[str]:
        """Return the paths that are not byte-identical, mode included, at two commits."""
        left, right = self.content(old, paths), self.content(new, paths)
        return [path for path in paths if left.get(path) != right.get(path)]


def _run(program: str, args: list[str], timeout: int, cwd: Path | None = None) -> tuple[int, str, str]:
    """Run one program found on ``PATH`` and decode its output."""
    try:
        done = run_bounded(program_command(program, args), timeout=timeout, cwd=cwd)
    except (OSError, ValueError, OverflowError, subprocess.SubprocessError) as error:
        raise FixPlanError(f"{program} could not run: {error}") from error
    return done.returncode, done.stdout.decode("utf-8", "surrogateescape"), done.stderr.decode("utf-8", "replace")


def _primary_root(repo: Repo) -> Path:
    """Return the primary checkout, where worktrees are placed even when the release runs in a linked one."""
    entry = repo.git("worktree", "list", "--porcelain", "-z").split("\0", 1)[0]
    root = Path(entry.removeprefix("worktree "))
    common = repo.git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    code, own, _ = repo.call("rev-parse", "--path-format=absolute", "--git-dir", cwd=root)
    if code or not Path(own.strip()).samefile(common):
        raise FixPlanError("primary checkout unavailable (bare repository, separate git dir or core.worktree)")
    if repo.call("rev-parse", "--is-inside-work-tree", cwd=root)[1].strip() != "true":
        raise FixPlanError("primary checkout unavailable (its first entry is no work tree)")
    return root


def _reader() -> Path | None:
    """Return the guarded GitHub reader when the plugin ships one beside this script."""
    path = Path(__file__).resolve().with_name("github_read.py")
    return path if path.is_file() else None


def _gh(repo: Repo, *args: str) -> tuple[dict[str, Any], str]:
    """Read one GitHub object as JSON; an empty object comes with the reason."""
    reader = _reader()
    if reader:
        with tempfile.TemporaryDirectory() as scratch:
            out = Path(scratch, "answer.json")
            command = [str(reader), "--out", str(out), "--", "gh", *args]
            code, _, err = _run(sys.executable, command, _GH_TIMEOUT, repo.root)
            text = out.read_text(encoding="utf-8") if code == 0 and out.is_file() else ""
    else:
        code, text, err = _run("gh", list(args), _GH_TIMEOUT, repo.root)
    try:
        data = json.loads(text) if code == 0 else None
    except ValueError:
        data = None
    return (data, "") if isinstance(data, dict) else ({}, " ".join(err.split()) or "no usable answer")


def _github_repository(repo: Repo) -> tuple[str, str, str]:
    """Return the ``gh --repo`` value, the remote that pushes to it and its default branch."""
    data, reason = _gh(repo, "repo", "view", "--json", "nameWithOwner,defaultBranchRef,url")
    try:
        slug, default, host = data["nameWithOwner"], data["defaultBranchRef"]["name"], data["url"].split("/")[2]
    except (KeyError, TypeError, AttributeError, IndexError):
        raise FixPlanError(f"GitHub repository unreadable: {reason or 'incomplete answer'}") from None
    if host != "github.com" and _reader():
        raise FixPlanError(f"this plugin reads pull requests on github.com only, not on {host}; fix in place")
    hosts = {}
    for remote in repo.git("remote").split():
        urls = repo.git("remote", "get-url", "--push", "--all", remote).split()
        paths = [path.group(1).casefold() if (path := _REPO_PATH.search(url)) else "" for url in urls]
        names = {where.group(1).casefold() if (where := _REMOTE_HOST.match(url)) else "" for url in urls}
        # One push goes to every address, so all of them count. An SSH alias can hide the host; a web address cannot.
        mirror = names != {host.casefold()} and any(url.startswith(("http:", "https:")) for url in urls)
        # An alias is one word or keeps the host in its name; another full host name is another server.
        elsewhere = [name for name in names if "." in name and host.casefold() not in name]
        if set(paths) == {slug.casefold()} and len(names) == 1 and not mirror and not elsewhere:
            hosts[remote] = names.pop()
    fitting = [remote for remote, name in hosts.items() if name == host.casefold()] or list(hosts)
    if not fitting:
        raise FixPlanError(f"no Git remote pushes to {slug}")
    if len({hosts[remote] for remote in fitting}) > 1:
        raise FixPlanError(f"several remotes could be {host}/{slug}: {', '.join(fitting)}; fix in place")
    chosen = "origin" if "origin" in fitting else fitting[0]
    return (slug if host == "github.com" else f"{host}/{slug}"), chosen, default


@dataclass(frozen=True)
class Target:
    """One branch a fix pull request could go to."""

    name: str
    fork: str
    #: Release commits since the fork point.
    distance: int
    kind: str


def _closest(repo: Repo, prefix: str, rows: list[Target]) -> list[Target]:
    """Order branches by distance; of equally close ones, the one the others were cut from comes first."""

    def rank(row: Target) -> tuple[int, int, int]:
        """Prefer the branch that has the most in common with its equally close neighbours and the least of its own."""
        total = 0
        for other in rows:
            if other is not row and other.fork == row.fork:
                meeting = repo.git("merge-base", prefix + row.name, prefix + other.name).strip()
                total += int(repo.git("rev-list", "--count", f"{row.fork}..{meeting}"))
        return row.distance, -total, int(repo.git("rev-list", "--count", f"{row.fork}..{prefix}{row.name}"))

    ordered = sorted(rows, key=lambda row: row.distance)
    rows, rest = ordered[:_TIE_SCAN], ordered[_TIE_SCAN:]
    return [*(rows if len(rows) <= _MAX_CLOSER else sorted(rows, key=rank)), *rest]


def targets(repo: Repo, end: str) -> list[str]:
    """List the branches the fix pull requests of a release could go to; choosing one is left to the user.

    Args:
        repo: Release checkout.
        end: Pinned release head.

    Returns:
        The GitHub repository and remote, then one line per candidate with its fork point and the release commits since
        that fork. A branch that shares no history with the release is left out. ``MORE=`` names the branches that are
        no farther away than a listed one but did not fit, and says when old branches were not compared.
    """
    slug, remote, default = _github_repository(repo)
    prefix = f"refs/remotes/{remote}/"

    def candidate(name: str, kind: str) -> list[Target]:
        code, fork, _ = repo.call("merge-base", end, prefix + name)
        if code:
            return []
        return [Target(name, fork.strip(), int(repo.git("rev-list", "--count", f"{fork.strip()}..{end}")), kind)]

    rows, more = candidate(default, "default"), []
    if repo.branch != default:
        listing = ("for-each-ref", "--sort=-committerdate", f"--count={_BRANCH_SCAN}", "--format=%(refname)", prefix)
        names = [ref.removeprefix(prefix) for ref in repo.git(*listing).splitlines()]
        limit = rows[0].distance if rows else None
        rows += candidate(repo.branch, "release")
        others = [name for name in names if name not in (default, repo.branch, "HEAD") and _BRANCH_PREFIX not in name]
        found = [row for name in others for row in candidate(name, "closer")]
        closer = _closest(repo, prefix, [row for row in found if limit is None or row.distance < limit])
        rows += closer[:_MAX_CLOSER]
        more = [row.name for row in closer[_MAX_CLOSER:] if row.distance <= closer[_MAX_CLOSER - 1].distance]
        more += [row.name for row in found if row.distance == limit]
        more = more[:_TIE_SCAN] + ([f"and {len(more) - _TIE_SCAN} more"] if len(more) > _TIE_SCAN else [])
        more += ["older branches, not compared"] if len(names) == _BRANCH_SCAN else []
    if not rows:
        raise FixPlanError(f"no branch on {remote} shares history with the release; fetch it, or fix in place")
    lines = ["TARGET=" + "\t".join((row.name, row.fork, str(row.distance), row.kind)) for row in rows]
    return [f"REPO={slug}", f"REMOTE={remote}", *lines, *([f"MORE={', '.join(more)}"] if more else [])]


class Record:
    """The findings of one release branch and every fix started for them."""

    def __init__(self, repo: Repo) -> None:
        self.repo = repo
        try:
            home = _primary_root(repo)
        except FixPlanError:
            home = repo.root  # without a usable primary checkout only this checkout can find the record again
        readable = re.sub(r"[^A-Za-z0-9.-]+", "-", repo.branch).strip(".-")[:40]
        # The hash keeps ``release/1.3`` and ``release-1.3`` apart.
        digest = hashlib.sha256(repo.branch.encode("utf-8", "surrogateescape")).hexdigest()[:8]
        self.path = home / ".plans" / "active" / f"release-fixes-{readable}-{digest}"
        self.refs = f"refs/release-fixes/{digest}/"
        self.sets: list[FixSet] = []
        self.findings = Findings(self.path)
        self.header = RunHeader(self.path)

    @property
    def closed(self) -> list[Path]:
        """Return the archived records of this branch, oldest first."""
        found = [
            item
            for item in (self.path.parents[1] / "closed").glob(f"{self.path.name}-*")
            if item.name.rpartition("-")[2].isdigit()
        ]
        return sorted(found, key=lambda item: int(item.name.rpartition("-")[2]))

    def under_way(self) -> None:
        """Refuse to write into a record that no run has begun with."""
        if self.header.values.get("phase") not in ("begun", "pinned", "proved"):
            raise FixPlanError("no run is under way on this record; run begin first")

    def load(self) -> Record:
        """Read every set of fixes and refuse a plan that could lose a finding or mix up two fixes."""
        for directory in self.directories():
            if (directory / "plan.json").exists():
                self.sets.append(FixSet(directory, load_plan(directory), _load_state(directory)))
        problems = [f"set {item.path.name}: {text}" for item in self.sets for text in plan_problems(item.plan)]
        chosen = {one for item in self.sets for one in item.plan.selected}
        problems += [f"finding {one} is not saved in this record" for one in sorted(chosen - set(self.findings.rows))]
        problems += self._shared()
        if problems:
            raise FixPlanError(*problems)
        self.findings.pick(chosen)
        return self

    def exists(self) -> bool:
        """Tell whether anything is recorded for this branch."""
        return self.path.is_dir()

    def directories(self) -> list[Path]:
        """Return the numbered set directories in the order they were added."""
        found = [item for item in self.path.glob("[0-9]*") if item.name.isdigit()] if self.exists() else []
        return sorted(found, key=lambda item: int(item.name))

    def items(self) -> list[Item]:
        """Return every package of every set."""
        return [Item(owner, one, owner.state.get(one.slug)) for owner in self.sets for one in owner.plan.packages]

    def item(self, slug: str) -> Item:
        """Return the package with the given name."""
        for item in self.items():
            if item.package.slug == slug:
                return item
        raise FixPlanError(f"no package {slug} in this record")

    def _shared(self) -> list[str]:
        """Name what two sets both claim while neither of them is finished."""
        slugs = [item.package.slug for item in self.items()]
        open_ = [item for item in self.items() if not (item.entry and item.entry.landed)]
        files = [path for item in open_ for path in {name.casefold() for name in item.package.files}]
        owned = [finding for item in open_ for finding in item.package.findings]
        problems = [f"package slug {slug} is used in two sets" for slug in _repeated(slugs)]
        problems += [f"{path} already belongs to an open fix" for path in _repeated(files)]
        return problems + [f"finding {one} already belongs to an open fix" for one in _repeated(owned)]

    def audited(self) -> str:
        """Return the head the current run audited."""
        if self.header.values.get("phase") not in ("pinned", "proved"):
            raise FixPlanError("this run has no audited head; run pin first")
        path = self.path / "audited.txt"
        if not path.exists():
            raise FixPlanError("no audited head recorded; run pin first")
        return path.read_text(encoding="utf-8").strip()

    def audited_ancestor(self) -> str:
        """Return the audited head for a comparison with the branch, which has to grow from it."""
        end = self.audited()
        if not self.repo.ancestor(end, self.repo.release):
            raise FixPlanError("the audited release head is no longer on the release branch")
        return end

    def released(self, commit: str) -> bool:
        """Tell whether some tag holds a commit."""
        return bool(commit) and bool(self.repo.call("tag", "--contains", commit)[1].strip())

    @property
    def guarded(self) -> bool:
        """Tell whether a public text could point to a vulnerability that no tagged release has fixed yet."""
        return any(row.private and not self.released(row.proved) for row in self.findings.rows.values())

    @property
    def untagged(self) -> list[str]:
        """Return the resolved findings whose fix is in no tagged release yet."""
        return [row.id for row in self.findings.sorted() if row.state == "resolved" and not self.released(row.proved)]

    def judged(self) -> str:
        """Return the head a verdict given now belongs to: the audited one, or the one the release gate proved.

        Empty when the gate asked for another audit or the branch moved since: it holds content nobody audited, so the
        verdict belongs to no head and the next audit judges the finding again.
        """
        phase = self.header.values.get("phase")
        if phase == "begun":
            return self.repo.release
        if phase != "proved":
            return self.audited()
        report, head = (self.path / _LANDING).read_text(encoding="utf-8"), _proved_head(self)
        return "" if "\nRERUN=" in f"\n{report}" or head != self.repo.release else head

    def second_look(self) -> list[str]:
        """Name every resolved finding the audit has to judge again, because it was judged at another head.

        A finding is left out once a tag holds its fix, or when the judged commit is still on the branch and the content
        is the same. Its state stays as it is. After the release gate nothing is due: the gate let no such finding
        pass.

        Returns:
            One ``CHECK=`` line per finding with the commit it was judged at and the evidence given there.
        """
        end, lines = self.audited(), []
        for one in self.untagged if self.header.values["phase"] != "proved" else []:
            row = self.findings.rows[one]
            known = all(map(self.repo.commit, (row.proved, end)))
            # A rebase leaves the judged commit outside the branch, where no release tag would ever hold it.
            if known and self.repo.ancestor(row.proved, end) and not self.repo.changed(row.proved, end):
                continue
            lines.append(f"CHECK={one}\t{row.proved[:12] or '-'}\t{_shown(row.reason)}")
        return lines

    @property
    def baseline(self) -> str:
        """Return the published baseline of the run as a commit, or an empty string when it named none."""
        values = self.header.values
        return self.repo.commit(values.get("start") or values.get("range", "").partition("..")[0] or "-")

    @property
    def asked(self) -> str:
        """Return what an answer given now is about: version, head and published baseline."""
        # A head nobody audited has no verdict, but an answer is still about the code the audit read.
        version, head = self.header.values.get("version", ""), self.judged() or self.audited()
        return f"{version} {head} {self.compared_with}".rstrip() if version and head else ""

    @property
    def compared_with(self) -> str:
        """Return the published release this run compares with, which can be newer than the start of its range."""
        return self.header.values.get("published", "") or self.baseline

    def _same_release(self, version: str, unpublished: bool) -> bool:
        """Tell whether an earlier version names the release this run prepares.

        A run without a version names no release at all, so two of them match only through the published baseline.

        Args:
            version: Version the earlier answer or set of fixes was recorded for.
            unpublished: True when both start from the same published baseline.
        """
        now = self.header.values.get("version", "")
        return unpublished if _UNNAMED in (version, now) else version.removeprefix("v") == now.removeprefix("v")

    def _still_answered(self, row: Finding, end: str) -> bool:
        """Tell whether an answer was given for this release and for the code the audited head still holds."""
        version, commit, baseline = (*row.asked.split(" "), "", "", "")[:3]
        same = self._same_release(version, unpublished=bool(baseline) and baseline == self.compared_with)
        if waits_for_next_release(row):
            return self.round_over  # no answer about code: whatever changes, it waits for the next release
        if row.state not in ANSWERED or not same or not self.repo.commit(commit or "-"):
            return False
        if needs_answer(row) and not row.answer.strip():
            return False
        files = self._cited(row.location, commit, end)
        # Every run rewrites the changelog, so a change there says nothing about the answer.
        return bool(files) and all(self.is_changelog(one) for one in files & self.repo.all_changed(commit, end))

    def is_changelog(self, path: str) -> bool:
        """Tell whether a file is a changelog, also under the unusual name this run noted for its own."""
        return path == self.header.values.get("changelog", "") or _is_changelog(path)

    def writes(self, path: str) -> bool:
        """Tell whether this run writes a file itself, so that no audit has to read a change of it.

        That is the changelog, the root ``DRAFT.md`` and the documents and the demo below ``releases/<version>``.
        Everything else ships unread unless an audit covers it, whatever its name.
        """
        if self.is_changelog(path) or path == "DRAFT.md":
            return True
        top, _, rest = path.partition("/")
        directory, _, name = rest.removesuffix(".bak").partition("/")  # a run backs up what it rewrites
        version = self.header.values.get("version", "").removeprefix("v")
        ours = top == "releases" and bool(version) and directory.removeprefix("v") == version
        return ours and (name in _DEMOS or _IS_DOCUMENT.search(name) is not None)

    def _cited(self, location: str, *commits: str) -> set[str]:
        """Return every file a location names at one of the commits, or nothing when it cannot be trusted.

        A name counts for the file itself and every file below it, otherwise for every path that ends with it or holds
        it as a directory. A path that looks like a file but is none there leaves open which code the finding is about.
        A plain name of that kind can be a symbol, such as ``Config.json``, and names nothing.
        """
        tracked, endings = self.repo.paths(*commits)
        # Names with characters that end a word below, such as brackets, are looked up as they are.
        odd = [path for path in tracked if not _CITED.fullmatch(path)]
        found, rest = set(), location
        for path in sorted(odd, key=len, reverse=True):
            if path in rest:
                found.add(path)
                rest = rest.replace(path, " ")
        # A full path names one file; only a name that stands alone can mean any file that ends with it.
        found |= {path for path in odd if not _CITED.fullmatch(name := path.rpartition("/")[2]) and name in rest}
        for part in set(_CITED.findall(location)):
            name, is_path = part.removeprefix("./").rstrip("./"), "/" in part
            if not name:
                continue
            hits = {path for path in tracked if path == name or path.startswith(f"{name}/")}
            hits = hits or {path for path in tracked if path.endswith(f"/{name}") or (is_path and f"/{name}/" in path)}
            # A location is split at spaces, so this can be the end of a file name that holds one.
            hits |= {path for path in tracked if path.endswith(f" {name}")}
            if is_path and not hits and PurePosixPath(name).suffix in endings:
                return set()
            found |= hits
        return found

    def still_answered(self, end: str) -> list[str]:
        """Return the findings whose waiver or deferral still holds at a release head."""
        return [row.id for row in self.findings.sorted() if self._still_answered(row, end)]

    def held_answers(self) -> list[str]:
        """Return the findings whose answer this run took over from an earlier one and that still have it."""
        named = self.header.values.get("answered", "").split(",")
        return [one for one in named if one in self.findings.rows and self.findings.rows[one].state in ANSWERED]

    def forget_answers(self, renewed: Iterable[str]) -> None:
        """Keep only answers of earlier runs in the header, not those of findings this run gave a state."""
        now = set(renewed)
        self.header.set(answered=",".join(one for one in self.held_answers() if one not in now))

    def end_outgrown_answers(self, moved: Iterable[str]) -> None:
        """Open findings whose answer an earlier run gave and whose new location names code it did not cover.

        Args:
            moved: IDs of the findings that were just saved with a location.
        """
        held = set(self.held_answers()).intersection(moved)
        kept = self.still_answered(self.judged() or self.audited()) if held else []
        gone = sorted(held.difference(kept))
        if gone:
            self.findings.reopen(gone, "reaches code the earlier answer did not cover")

    @property
    def round_ended(self) -> bool:
        """Tell whether this run had the fix round of its release.

        Its triage answer ends the round. An ``audit`` that started no fix is a look at the state of the branch: it
        leaves the round to the run that fixes or releases. Words that end the record publish the release.
        """
        values = self.header.values
        if not values.get("triage") or values.get("ended"):
            return False
        path = self.path / "audited.txt"
        end = path.read_text(encoding="utf-8").strip() if path.exists() else ""
        began = (item for one in self.sets if one.plan.end == end for item in one.state.values())
        return values.get("mode") != "audit" or any(map(_has_tree, began))

    @property
    def round_over(self) -> bool:
        """Tell whether the release had its fix round, in this run or an earlier one."""
        return self.header.values.get("round") == "closing" or self.round_ended

    def keep_round(self) -> None:
        """Remember beyond this run that its release had its round of finding and fixing."""
        if self.round_ended:
            write_text(self.path / _ROUND, self.compared_with or _NO_BASELINE)

    def note_round(self) -> None:
        """Note what this run is compared with and whether an earlier one already had the round of the release.

        A release is everything since the last published one, so another version number starts no second round, and
        publishing does.
        """
        self.header.set(published=_published(self))
        path = self.path / _ROUND
        known = path.read_text(encoding="utf-8").strip() if path.exists() else ""
        now = self.compared_with or _NO_BASELINE
        # Before the pin a first release may not have named the start of its range yet; the pin decides then.
        open_ = now == _NO_BASELINE and self.header.values.get("phase") == "begun"
        self.header.set(round="closing" if known and (known == now or open_) else "first")

    def to_review(self) -> list[str]:
        """Say which commits the reviewers of this run have to read.

        Earlier reviews count only for the same range start and the same published release, which can be newer than that
        start, and while the branch still grows from the head they read; after a rebase everything is read again.

        Returns:
            One ``REVIEW=`` line, or nothing for a run that recorded no baseline.
        """
        start, end = self.baseline, self.audited()
        if not start:
            return []
        path = self.path / _REVIEWED
        text = path.read_text(encoding="utf-8").strip() if path.exists() else ""
        reviewed_range, _, published = text.partition(" ")
        base, _, head = reviewed_range.partition("..")
        same = (base, published) == (start, self.header.values.get("published", ""))
        if not same or not (self.repo.commit(head) and self.repo.ancestor(head, end)):
            return [f"REVIEW=full\t{start}..{end}"]
        return [f"REVIEW=none\t{head}"] if head == end else [f"REVIEW=delta\t{head}..{end}"]

    def to_settle(self) -> list[str]:
        """Name the source files that enough landed sets of fixes changed since the published baseline."""
        landed: dict[str, list[Started]] = {}
        for owner in self.sets:
            if not self.baseline and not self._same_release(owner.plan.version, unpublished=False):
                continue
            for one in owner.plan.packages:
                entry = owner.state.get(one.slug)
                for path in self._changed_by(one, entry) if entry and entry.landed else ():
                    landed.setdefault(path, []).append(entry)
        rounds = {
            path: self._unpublished(path, fixes)
            for path, fixes in sorted(landed.items())
            if len(fixes) >= _FIX_ROUNDS and not _NOT_SOURCE.search(path.casefold())
        }
        return [f"SETTLE={_shown(path)}\t{count}" for path, count in rounds.items() if count >= _FIX_ROUNDS]

    def _unpublished(self, path: str, fixes: list[Started]) -> int:
        """Count the fixes of a file, oldest first, that came after the last one the published baseline holds.

        Without a baseline nothing is known to be published.
        """
        if self.baseline:
            for number, entry in reversed(list(enumerate(fixes, start=1))):
                if self._is_published(path, entry):
                    return len(fixes) - number
        return len(fixes)

    def _is_published(self, path: str, entry: Started) -> bool:
        """Tell whether the published baseline holds a landed fix of a file.

        The history decides where it can. After a squash or a tag on another branch it cannot: then the fix is published
        when it landed for another baseline and the file changed between the two, or when the baseline has the file as
        the fix left it.
        """
        if self.repo.ancestor(entry.landed, self.baseline):
            return True
        if self.repo.ancestor(self.baseline, entry.landed):
            return False
        start = self.repo.commit(entry.start) if entry.start else ""  # Git may have dropped it with its tag
        if start and self.repo.differing(start, self.baseline, [path]):
            return True
        known = [one for one in (entry.tip, entry.landed) if one and self.repo.commit(one)]
        return any(not self.repo.differing(one, self.baseline, [path]) for one in known)

    def _changed_by(self, package: Package, entry: Started) -> Iterable[str]:
        """Return the files a landed fix changed; without its commits every file it owned."""
        if self.repo.commit(entry.base or "-") and self.repo.commit(entry.tip or "-"):
            return self.repo.changed(entry.base, entry.tip)
        return package.files

    def is_private(self, package: Package) -> bool:
        """Tell whether a package fixes an unpatched vulnerability."""
        return any(self.findings.rows[one].private for one in package.findings if one in self.findings.rows)


def _load_state(directory: Path) -> dict[str, Started]:
    """Return the worktrees recorded by an earlier ``start``, or nothing before the first one."""
    path = directory / "state.json"
    if not path.exists():
        return {}
    try:
        return {slug: Started(**entry) for slug, entry in read_json(path, dict).items()}
    except TypeError as error:
        raise FixPlanError(f"state.json is damaged: {error}") from error


def _proved_head(record: Record) -> str:
    """Return the head the landing report describes, or an empty string without one."""
    path = record.path / _LANDING
    rows = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return next((row.removeprefix("HEAD_SHA=") for row in rows if row.startswith("HEAD_SHA=")), "")


def _now() -> int:
    """Return the current time in whole seconds."""
    return int(time.time())


def begin(record: Record, notes: list[str]) -> list[str]:
    """Begin a run: from here on the record says which run is under way and how far it came.

    Args:
        record: Loaded record; a missing one is created.
        notes: ``mode=audit`` or ``mode=prepare`` and any other ``key=value`` pairs of the run. The same ones again
            before the head is pinned continue that run.

    Returns:
        The record directory.
    """
    modes = [note.partition("=")[2] for note in notes if note.startswith("mode=")]
    if len(modes) != 1 or modes[0] not in ("audit", "prepare"):
        raise FixPlanError("begin needs mode=audit or mode=prepare")
    known = record.header.values
    if known.get("phase") == "begun" and all(
        known.get(note.partition("=")[0]) == note.partition("=")[2] for note in notes
    ):
        return [f"RECORD={record.path.as_posix()}"]  # the same run again; what it landed so far stays its own
    if record.exists():
        record.keep_round()
    if record.exists() and not (_left(record) or record.untagged):
        # Everything it holds was released since its last run, so this run starts a new one.
        _archive(record)
        record = Record(record.repo)
    if not record.exists():
        for old in record.closed:
            # An ID in an old changelog or pull request must not come to name something else.
            used = Findings(old).used
            record.findings.used = {
                letter: max(number, used[letter]) for letter, number in record.findings.used.items()
            }
        record.path.mkdir(parents=True)
        write_text(record.path / ".gitignore", "*")
        for old in record.closed[-1:]:
            # A clean run leaves nothing but its review and its fix round, and those still count.
            for name in (_REVIEWED, _ROUND):
                if (old / name).exists():
                    write_text(record.path / name, (old / name).read_text(encoding="utf-8").strip())
        record.findings.store()
    record.header.values = {}
    record.header.note(note for note in notes if not note.startswith("mode="))
    for owner in record.sets:
        # What was decided about a fix held for that run only.
        owner.state = {slug: replace(item, answer="", words="") for slug, item in owner.state.items()}
        owner.save()
    where = Path(os.path.abspath(record.repo.root)).as_posix()
    record.header.set(mode=modes[0], phase="begun", began_at=record.repo.release, checkout=where)
    record.note_round()
    return [f"RECORD={record.path.as_posix()}"]


def _fixed_range(repo: Repo, note: str) -> str:
    """Return a ``range=`` note with commit IDs in place of names that move; any other text stays as it is."""
    key, _, value = note.partition("=")
    ends = value.split("..")
    if key != "range" or len(ends) != 2 or not all(ends):
        return note
    return f"range={'..'.join(repo.commit(one) or one for one in ends)}"


def pin(record: Record, end: str, notes: list[str], earlier: Path | None) -> list[str]:
    """Record the head a run audits; the audit answers for every fix the branch holds there.

    An answer of an earlier run is taken back unless it was given for this release and for unchanged code.

    Args:
        record: Record a run has begun with.
        end: Pinned release head.
        notes: ``key=value`` pairs of the run, such as its version.
        earlier: Open-findings list of the release, or None. Its IDs stay reserved.

    Returns:
        The audited head, what the branch received since ``begin``, the resolved findings to judge again, the commits to
        review, the answers that still hold, the files to settle, and the list when it was not written by a record of
        this branch: the audit reads it then.
    """
    record.under_way()
    phase, repo, earlier_answers = record.header.values["phase"], record.repo, record.held_answers()
    if phase == "proved":
        raise FixPlanError("the release gate of this run is over; begin a new run to audit another head")
    if repo.release != end:
        raise FixPlanError(f"{repo.branch} is at {repo.release}, not at the pinned head; pin the range again")
    text = earlier.read_text(encoding="utf-8") if earlier is not None else ""
    record.findings.reserve(text)
    known = [record.findings.record, *(Findings(old).record for old in record.closed)]
    other = [f"OTHER_LIST={earlier}"] if text.strip() and not written_by(text, known) else []
    before = record.path / _LANDING_BEFORE
    kept = before.read_text(encoding="utf-8").splitlines() if phase == "pinned" and before.exists() else []
    report = _before_report(record)
    for owner in record.sets:
        # From here on the audit answers for these fixes, whatever happens to the commits that brought them.
        owner.state = {slug: replace(item, settled=bool(item.landed)) for slug, item in owner.state.items()}
        owner.save()
    if kept or report:
        write_text(before, "\n".join(dict.fromkeys([*kept, *report])))
    else:
        before.unlink(missing_ok=True)
    (record.path / _LANDING).unlink(missing_ok=True)
    write_text(record.path / "audited.txt", end)
    # The step noted before the pin is over; the list is named until the run notes that it was read.
    record.header.set(next_step="", other_list=str(earlier) if other else "")
    record.header.note([_fixed_range(repo, note) for note in notes])
    # After the notes: a round and an answer hold only for the release this run names.
    record.note_round()
    for owner in record.sets:
        # After the notes as well: a run may name its baseline only here.
        owner.state = {
            slug: replace(item, start=record.baseline) if item.landed and not item.start else item
            for slug, item in owner.state.items()
        }
        owner.save()
    answered = record.still_answered(end)
    record.findings.new_run(answered, first=not record.round_over)
    record.findings.store()
    if phase == "pinned":
        # A second pin of one run: what the user answered in between is no answer of an earlier run.
        answered = [one for one in answered if one in earlier_answers]
    record.header.set(phase="pinned", pinned_at=str(_now()), answered=",".join(answered))
    return [f"AUDITED_END={end}", *report, *record.second_look(), *_rerun_lines(record), *other]


def _published(record: Record) -> str:
    """Return the published release this run compares with, from the file its ``baseline_file`` note names."""
    name = record.header.values.get("baseline_file", "")
    try:
        text = Path(name).read_text(encoding="utf-8").strip() if name else ""
    except (OSError, ValueError):
        text = ""
    # The file can be a temporary one that is gone when the run goes on days later.
    return (record.repo.commit(text) if text else "") or record.header.values.get("published", "")


def _rerun_lines(record: Record) -> list[str]:
    """Say what is settled already: the fix round, commits that were read, findings that wait for the next release,
    answers that hold, files the user decides about."""
    closing = ["ROUND=closing"] if record.header.values.get("round") == "closing" else []
    late = [row.id for row in record.findings.sorted() if waits_for_next_release(row)]
    held = [f"ANSWERED={one}\t{record.findings.rows[one].state}" for one in record.held_answers() if one not in late]
    return [*closing, *record.to_review(), *held, *(f"LATE={one}" for one in late), *record.to_settle()]


def reviewed(record: Record) -> list[str]:
    """Record that every reviewer finished on the pinned range; the next run reviews only what came later.

    Args:
        record: Record whose run has pinned its head.

    Returns:
        The range that counts as reviewed.
    """
    record.under_way()
    start, end = record.baseline, record.audited()
    if not start:
        raise FixPlanError("this run recorded no baseline; note start=<commit of the last release>")
    write_text(record.path / _REVIEWED, f"{start}..{end} {record.header.values.get('published', '')}".rstrip())
    return [f"REVIEWED={start}..{end}"]


def add(record: Record) -> list[str]:
    """Create the directory for a new set of fixes, reusing one that never got a plan.

    Args:
        record: Record of the release branch.

    Returns:
        The new set directory.
    """
    record.audited()
    empty = [item for item in record.directories() if not (item / "plan.json").exists()]
    number = max((int(item.name) for item in record.directories()), default=0) + 1
    directory = empty[-1] if empty else record.path / str(number)
    directory.mkdir(parents=True, exist_ok=True)
    return [f"SET={directory.as_posix()}"]


def _base_commit(repo: Repo, plan: Plan) -> str:
    """Return the commit the fixes start from: the pinned head in place, else the fork point from the target."""
    if plan.route is Route.IN_PLACE:
        return plan.end
    # Only the remote-tracking ref: on a default-branch release the local branch is the release head itself, so its
    # unpushed preparation commits would become part of every pull request.
    ref = f"refs/remotes/{plan.remote}/{plan.target}"
    if not repo.commit(ref):
        raise FixPlanError(f"{plan.remote}/{plan.target} not found; fetch it first")
    code, fork, _ = repo.call("merge-base", plan.end, ref)
    if code:
        raise FixPlanError(f"no common history with {plan.remote}/{plan.target}; fix it in place")
    return fork.strip()


def _release_only(repo: Repo, plan: Plan, package: Package, base: str) -> str:
    """Name the files of a package that changed between the fork point and the release head.

    A branch cut at the fork point would patch an older version of such a file, or one that does not exist there.
    """
    names = [] if plan.route is Route.IN_PLACE else repo.changed(base, plan.end, *package.files)
    return f"{_listed(names)} changed on the release branch only; fix it in place" if names else ""


def _checkout_problems(repo: Repo, end: str = "") -> list[str]:
    """Name what keeps the release checkout from taking a landing now."""
    problems = []
    current = repo.git("branch", "--show-current").strip()
    if current != repo.branch:
        problems.append(f"the release checkout is on {current or 'a detached HEAD'}, not on {repo.branch}")
    elif end and repo.release != end:
        problems.append("the release branch moved past the pinned head")
    if repo.call("diff", "--cached", "--quiet")[0]:
        problems.append("the release checkout has staged changes; commit or unstage them first")
    paths = {name: Path(repo.git("rev-parse", "--git-path", name).rstrip("\r\n")) for name in _PENDING}
    pending = [name for name, path in paths.items() if (repo.root / path).exists()]
    if pending:
        problems.append(
            f"a Git operation is unfinished in the release checkout ({', '.join(pending)}); finish it first"
        )
    return problems


def checkout(repo: Repo, end: str) -> list[str]:
    """Check that a fix could land in the release checkout now.

    Args:
        repo: Release checkout.
        end: Head the branch must be at, or an empty string for any.

    Returns:
        One line saying so.

    Raises:
        FixPlanError: Another branch or commit is checked out, changes are staged, a Git operation is unfinished or
            the repository has no primary checkout for the worktrees.
    """
    _primary_root(repo)
    problems = _checkout_problems(repo, end)
    if problems:
        raise FixPlanError(*problems)
    return ["CHECKOUT=ready"]


def _in_the_way(repo: Repo, files: Iterable[str]) -> list[str]:
    """Return the files a landing would overwrite although Git has no copy of them.

    Git overwrites an ignored file without a word, so every incoming path that is not tracked yet must be free.
    """
    wanted = set(files)
    if not wanted:
        return []
    listing = ("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--ignore-submodules=none")
    found = {row[3:] for row in repo.names(*listing)} & wanted
    parents = {one.as_posix() for path in wanted for one in PurePosixPath(path).parents if one.name}
    tracked = repo.content("HEAD", sorted(wanted | parents))
    for path in wanted - set(tracked):
        above = [one.as_posix() for one in PurePosixPath(path).parents if one.name]
        # A link to a directory is replaced like a file, although it looks like a directory.
        blocked = [one for one in above if one not in tracked and _is_leaf(repo.root / one)]
        if blocked or (os.path.lexists(repo.root / path) and not _is_replaced(repo, path)):
            found.update(blocked or [path])
    return sorted(found)


def _is_replaced(repo: Repo, path: str) -> bool:
    """Tell whether what stands at an untracked path is tracked content under another name.

    That is a directory that becomes a file, or on some systems a file whose name changes only in case.
    """
    full = repo.root / path
    if full.is_dir() and not full.is_symlink():
        return not repo.names("ls-files", "--others", "-z", "--", path)
    parent = PurePosixPath(path).parent.as_posix()
    names = repo.names("ls-files", "-z", "--", *([] if parent == "." else [parent]))
    return any(
        name.casefold() == path.casefold() and (repo.root / name).exists() and full.samefile(repo.root / name)
        for name in names
    )


def _is_leaf(path: Path) -> bool:
    """Tell whether something other than a real directory exists at a path."""
    return os.path.lexists(path) and (path.is_symlink() or not path.is_dir())


def _remote_names(repo: Repo, plan: Plan) -> set[str]:
    """Return the fix branches the remote already holds, so a push of a new one is never rejected."""
    if plan.route is Route.IN_PLACE:
        return set()
    listing = repo.git("ls-remote", "--heads", plan.remote, f"refs/heads/{_BRANCH_PREFIX}*")
    return {row.split("\t", 1)[1].removeprefix("refs/heads/") for row in listing.splitlines()}


def _free_name(repo: Repo, container: Path, name: str, base: str, taken: set[str]) -> Started:
    """Choose a branch and directory nobody uses, numbering a name that is already taken."""
    branch, suffix = name, 2
    while (
        branch in taken
        or (container / f"oss-{branch}").exists()
        or not repo.call("show-ref", "--verify", "--quiet", f"refs/heads/{branch}")[0]
    ):
        branch, suffix = f"{name}-{suffix}", suffix + 1
    return Started(branch=branch, worktree=(container / f"oss-{branch}").as_posix(), base=base, since=_now())


def _create_worktree(repo: Repo, entry: Started) -> None:
    """Create the recorded branch and worktree, picking up a branch an interrupted run left without its tree."""
    tree = Path(entry.worktree)
    known = repo.call("show-ref", "--verify", "--quiet", f"refs/heads/{entry.branch}")[0] == 0
    # Git still lists a tree whose directory somebody deleted, and creates it again only when forced.
    old = [*([] if tree.exists() else ["--force"]), str(tree), entry.branch]
    repo.git("worktree", "add", *(old if known else ["-b", entry.branch, str(tree), entry.base]))
    if link_tree is None:
        return
    # The worktree cleanup helper touches only trees that carry this marker.
    Path(repo.git("rev-parse", "--absolute-git-dir", cwd=tree).strip(), "ai-rig-managed").touch()
    try:
        link_tree(tree)
    except (OSError, ValueError, RuntimeError):
        pass  # the alias only helps other agents find the tree


def _start_problems(repo: Repo, record: Record, owner: FixSet, base: str, fresh: bool) -> list[str]:
    """List what keeps packages of one set from being fixed and landed later; ``fresh`` ones have no branch yet."""
    plan = owner.plan
    if plan.end != record.audited():
        return [f"set {owner.path.name}: end is not the head this run audited"]
    problems = []
    if fresh and plan.route is Route.IN_PLACE and repo.release != plan.end:
        problems.append("the release branch moved past the pinned head before the fixes started")
    if repo.call("diff", "--cached", "--quiet")[0]:
        problems.append("the release checkout has staged changes; commit or unstage them first")
    waiting = _in_the_way(repo, [path for package in plan.packages for path in package.files])
    if waiting:
        text = "the release checkout has uncommitted or ignored copies of files to fix"
        problems.append(f"{text}: {', '.join(waiting)}; commit them or move them away first")
    older = [(package.slug, _release_only(repo, plan, package, base)) for package in plan.packages]
    return problems + [f"package {slug}: {text}" for slug, text in older if text]


def start(record: Record, worktrees: str) -> list[str]:
    """Create the missing worktrees of every set and record them.

    Args:
        record: Loaded record.
        worktrees: Directory of the primary checkout that receives the worktrees.

    Returns:
        One ``WORKTREE=`` line per package that has not landed.
    """
    lines = []
    for owner in record.sets:
        missing = [one.slug for one in owner.plan.packages if not _has_tree(owner.state.get(one.slug))]
        if missing:
            _start_set(record, owner, missing, worktrees)
        for package in owner.plan.packages:
            entry = owner.state[package.slug]
            if not entry.landed:
                lines.append(f"WORKTREE={package.slug}\t{entry.branch}\t{entry.worktree}\t{entry.base}")
    return lines


def _has_tree(entry: Started | None) -> bool:
    """Tell whether a package needs no new worktree: it has one, or its work was already verified."""
    return entry is not None and (bool(entry.tip) or Path(entry.worktree, ".git").exists())


def _start_set(record: Record, owner: FixSet, missing: list[str], worktrees: str) -> None:
    """Create the missing worktrees of one set from its own base."""
    repo, plan = record.repo, owner.plan
    base = _base_commit(repo, plan)
    if any(entry.base != base for entry in owner.state.values()):
        # Reusing such a tree could carry release commits into a pull request, or fix an older release head.
        raise FixPlanError(f"set {owner.path.name} was started from another base; add a new set")
    problems = _start_problems(repo, record, owner, base, any(slug not in owner.state for slug in missing))
    if problems:
        raise FixPlanError(*problems)
    container = _primary_root(repo) / worktrees
    container.mkdir(parents=True, exist_ok=True)
    ignore = container / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8", newline="\n")
    version = re.sub(r"[^A-Za-z0-9.-]+", "-", plan.version).strip(".-")
    taken = _remote_names(repo, plan)
    for slug in missing:
        if slug not in owner.state:
            owner.state[slug] = _free_name(repo, container, f"{_BRANCH_PREFIX}{version}-{slug}", base, taken)
            # Saved before the tree exists, so an interrupted run never loses track of a branch or directory.
            owner.save()
        _create_worktree(repo, owner.state[slug])


def _work_problems(repo: Repo, item: Item, entry: Started, commit: str) -> tuple[list[str], list[str]]:
    """List what keeps one commit from being accepted, and the files its run left behind."""
    package, problems = item.package, []
    tip = repo.commit(f"refs/heads/{entry.branch}")
    if tip != commit:
        return [f"branch {entry.branch} is at {tip or 'no commit'}, not at the checked commit {commit}"], []
    if not repo.ancestor(entry.base, commit) or not repo.changed(entry.base, commit):
        return ["no committed change on top of the commit the fix started from"], []
    rows = repo.git("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", cwd=Path(entry.worktree))
    left = [(row[:2], row[3:]) for row in rows.split("\0") if row]
    unsaved = [path for code, path in left if code != "??" or path in package.files]
    # An ignored file shows up nowhere in the status, but the checks ran with it.
    known = {one.casefold() for one in [*repo.content(commit, package.files), *unsaved]}
    unsaved += [one for one in package.files if one.casefold() not in known and _is_leaf(Path(entry.worktree, one))]
    if unsaved:
        problems.append(f"uncommitted changes in {entry.worktree}: {_listed(unsaved)}")
    if repo.git("rev-list", "--merges", f"{entry.base}..{commit}").strip():
        # A merge lists no files of its own, so whatever it brings in would escape the ownership check.
        problems.append("contains a merge commit")
    # Per commit, not end to end: a stray edit that a later commit reverts would still reach the branch history.
    foreign = sorted(set(repo.touched(f"{entry.base}..{commit}")) - set(package.files))
    if foreign:
        problems.append(f"changed files it does not own: {_listed(foreign)}")
    older = _release_only(repo, item.owner.plan, package, entry.base)
    return problems + ([older] if older else []), [path for _, path in left if path not in unsaved]


def verify(record: Record, slug: str, commit: str) -> list[str]:
    """Accept one commit as the checked fix of a package.

    Args:
        record: Loaded record.
        slug: Package the commit belongs to.
        commit: Commit whose checks passed; it must be the head of the package's branch.

    Returns:
        The accepted commit, then the files the work left behind untracked, which are never part of the fix.
    """
    item = record.item(slug)
    if item.entry is None:
        raise FixPlanError(f"package {slug}: no worktree recorded; run start first")
    problems, left = _work_problems(record.repo, item, item.entry, commit)
    if problems:
        raise FixPlanError(*(f"package {slug}: {problem}" for problem in problems))
    if record.repo.commit(f"{record.refs}_{slug}") == commit:
        raise FixPlanError(f"package {slug}: {commit} still holds the fix for a dropped finding; commit it without")
    # A private ref keeps the commit when the user deletes the branch after a merge.
    record.repo.git("update-ref", f"{record.refs}{slug}", commit)
    item.owner.state[slug] = replace(item.entry, tip=commit)
    item.owner.save()
    return [f"VERIFIED={slug}\t{commit}", *([f"RESIDUE={slug}\t{_listed(left)}"] if left else [])]


def drop(record: Record, slug: str, names: list[str], reason: str) -> list[str]:
    """Take a package, or some of its findings, out of the plan and open the findings again.

    Args:
        record: Loaded record.
        slug: Package to drop.
        names: Findings to take out, or an empty list for the whole package.
        reason: Why they are open again.

    Returns:
        One ``OPEN=`` line per finding that is open again; one that was resolved meanwhile stays resolved. Branch and
        worktree stay on disk. A package that keeps other findings needs a new commit without that fix, unless it is on
        the release branch already.
    """
    item = record.item(slug)
    if item.entry and item.entry.landed:
        raise FixPlanError(f"package {slug} has landed")
    if set(names) - set(item.package.findings):
        raise FixPlanError(f"package {slug} does not fix {', '.join(sorted(set(names) - set(item.package.findings)))}")
    if not reason.strip():
        raise FixPlanError("a dropped finding needs its reason")
    gone = set(names or item.package.findings)
    path = item.owner.path / "plan.json"
    data = read_json(path, dict)
    data["selected"] = [one for one in data["selected"] if one not in gone]
    for package in data["packages"]:
        package["findings"] = [one for one in package["findings"] if one not in gone]
    data["packages"] = [package for package in data["packages"] if package["findings"]]
    if item.entry and item.entry.tip and gone < set(item.package.findings) and not _holds(record.repo, item.entry):
        # The checked commit still holds the change for the dropped finding: it never lands and is never accepted again.
        record.repo.git("update-ref", f"{record.refs}_{slug}", item.entry.tip)
        item.owner.state[slug] = replace(item.entry, tip="")
        item.owner.save()
    again = sorted(one for one in gone if record.findings.rows[one].state != "resolved")
    record.findings.reopen(again, reason)
    write_text(path, json.dumps(data, indent=2, ensure_ascii=False))
    return [f"OPEN={one}\t{reason}" for one in again]


def answer(record: Record, slug: str, word: str, words: str, commit: str) -> list[str]:
    """Save what was decided about a fix that did not land as verified; nothing asks about it again in this run.

    Args:
        record: Record of a run under way.
        slug: Package the answer is about, or several with commas between them.
        word: ``here`` when its content was brought onto the release branch by hand, ``later`` to go on without it.
        words: The user's words, or what shows that the content is there.
        commit: Commit that brought it in; needed once the head is pinned, because only an audited commit counts.

    Returns:
        The saved answer of each package. When one of them cannot take it, none is saved.
    """
    record.under_way()
    phase, items = record.header.values["phase"], [record.item(one) for one in slug.split(",")]
    if word not in ("here", "later"):
        raise FixPlanError("answer needs here or later")
    if phase == "proved":
        raise FixPlanError("the release gate of this run is over")
    problems = [
        f"package {item.package.slug} {'has landed' if item.entry else 'was never started'}"
        for item in items
        if item.entry is None or item.entry.landed
    ]
    if problems:
        raise FixPlanError(*problems)
    changes = {"answer": word, "words": " ".join(words.split())}
    if word == "here":
        end = record.repo.release if phase == "begun" else record.audited()
        if phase != "begun" and not commit:
            raise FixPlanError("this audit does not cover what was brought in after the pin; answer later")
        if commit and not record.repo.ancestor(commit, end):
            raise FixPlanError(f"{commit} is not on the {'release branch' if phase == 'begun' else 'audited head'}")
        changes |= {"landed": end, "settled": phase != "begun"}
    for item in items:
        item.owner.state[item.package.slug] = replace(item.entry, **changes)
        item.owner.save()
    return [f"ANSWER={item.package.slug}\t{word}\t{_shown(changes['words'])}" for item in items]


def _pull_requests(directory: Path) -> dict[str, str]:
    """Read the pull request recorded for each package of one set; ``-`` marks one the user still has to open."""
    path = directory / "prs.tsv"
    if not path.exists():
        return {}
    try:
        rows = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise FixPlanError(f"prs.tsv unreadable: {error}") from error
    pairs = [row.split("\t") for row in rows if row.strip()]
    if not all(len(pair) == 2 and (pair[1].strip() == "-" or _PR_URL.fullmatch(pair[1].strip())) for pair in pairs):
        raise FixPlanError("prs.tsv needs one '<slug><TAB><pull request URL, or ->' row per package")
    return {slug.strip(): url.strip() for slug, url in pairs}


@dataclass(frozen=True)
class Position:
    """How far one package came."""

    state: str
    detail: str = ""
    #: Git command that takes the package one step further.
    command: str = ""
    #: Commit that brings a merged pull request into its target.
    merge: str = ""
    #: What keeps the command from running now.
    problem: str = ""
    #: The pull request as GitHub describes it.
    pull: dict[str, Any] = field(default_factory=dict)


def _home(repo: Repo, plan: Plan) -> str:
    """Return the ``owner/name`` the fix branches of a plan are pushed to."""
    found = _REPO_PATH.search(repo.call("remote", "get-url", "--push", plan.remote)[1].strip())
    return found.group(1) if found else ""


def _pull(repo: Repo, item: Item, entry: Started, *, offline: bool) -> Position:
    """Read the recorded pull request; ``merged`` comes with the merge commit, every other state with its reason.

    ``unclear`` is what only the user can clear up: no address yet, the address of something else, or a pull request
    that was closed without a merge.
    """
    plan, url = item.owner.plan, _pull_requests(item.owner.path).get(item.package.slug, "")
    home = _home(repo, plan)
    if not url:
        return Position("unpublished", "no pull request recorded")
    if url == "-":
        return Position(
            "unclear", f"the address of the pull request from {entry.branch} into {plan.target} is not known"
        )
    if home and home.casefold() != "/".join(url.split("/")[3:5]).casefold():
        return Position("unclear", f"{url} is not a pull request of {home}")
    if offline:
        return Position("offline", f"{url} was not read")
    fields = "state,mergeCommit,headRefName,baseRefName,headRefOid,commits,files"
    data, reason = _gh(repo, "pr", "view", url, "--json", fields)
    if not data:
        return Position("unknown", f"{url} could not be read: {reason}")
    if (data.get("headRefName"), data.get("baseRefName")) != (entry.branch, plan.target):
        found = f"{data.get('headRefName')} into {data.get('baseRefName')}"
        return Position("unclear", f"{url} goes from {found}, not from {entry.branch} into {plan.target}")
    state = data.get("state")
    merge = (data.get("mergeCommit") or {}).get("oid", "") if state == "MERGED" else ""
    if merge:
        return Position("merged", url, merge=merge, pull=data)
    text = f"{url} is not merged (state {state})"
    if entry.tip not in _commits(data):
        text += f"; it does not hold the verified commit {entry.tip}"
    return Position("unclear" if state == "CLOSED" else "waiting", text)


def _commits(data: dict[str, Any]) -> set[str]:
    """Return the commits GitHub lists for a pull request, its head included."""
    return {str(one.get("oid")) for one in data.get("commits") or [] if isinstance(one, dict)} | {
        str(data.get("headRefOid"))
    }


def _shown(path: str) -> str:
    """Return a path for a report line, escaped when it holds a character that would break the line."""
    return path if path.isprintable() else json.dumps(path)


def _listed(paths: Iterable[str]) -> str:
    """Return several paths for one column of a report line."""
    return ", ".join(map(_shown, paths))


def _holds(repo: Repo, entry: Started) -> bool:
    """Tell whether the release branch has every file of a verified fix exactly as it was verified."""
    known = bool(entry.tip) and bool(repo.commit(entry.tip))
    return known and not repo.differing(entry.tip, repo.release, repo.changed(entry.base, entry.tip))


def _position(record: Record, item: Item, *, offline: bool = False) -> Position:
    """Return how far one package came, judged from the release branch as it is now."""
    repo, entry = record.repo, item.entry
    if entry and entry.landed:
        return Position("landed", entry.landed)
    if entry is None or not _has_tree(entry):
        return Position("not-started")
    if not entry.tip:
        older = _release_only(repo, item.owner.plan, item.package, entry.base)
        done = (item.owner.path / f"result-{item.package.slug}.md").is_file()
        return Position("refused", older) if older else Position("finished" if done else "in-work", entry.worktree)
    if not repo.commit(entry.tip):
        return Position("refused", f"the verified commit {entry.tip} no longer exists")
    present = Position("present", "the release branch holds the verified version")
    if item.owner.plan.route is Route.IN_PLACE:
        return present if _holds(repo, entry) else _copy_step(repo, entry)
    pull = _pull(repo, item, entry, offline=offline)
    if pull.state != "merged":
        # Without a new read, what an earlier one left to settle still stands.
        unread = entry.unsettled and pull.state in ("offline", "unknown")
        return present if _holds(repo, entry) and not unread else pull
    if not repo.commit(pull.merge):
        command = f"git fetch {shlex.quote(item.owner.plan.remote)} {pull.merge}"
        return Position("unfetched", f"{pull.detail} is merged", command)
    return _merged_step(repo, item.owner.plan, entry, pull)


def _blocked(repo: Repo, incoming: Iterable[str]) -> str:
    """Name what keeps a landing from starting now, or return an empty string."""
    waiting = _in_the_way(repo, incoming)
    problems = _checkout_problems(repo)
    return "; ".join(
        problems + ([f"commit these files or move them away first: {_listed(waiting)}"] if waiting else [])
    )


def _copy_step(repo: Repo, entry: Started) -> Position:
    """Judge a fix whose verified commits are copied onto the release branch."""
    moved = repo.changed(entry.base, repo.release, *repo.changed(entry.base, entry.tip))
    if moved:
        return Position("refused", f"changed on the release branch since the fix started: {_listed(moved)}")
    span = f"{entry.base}..{entry.tip}"
    return Position("ready", "", f"git cherry-pick {span}", problem=_blocked(repo, repo.touched(span)))


def _as_checked(repo: Repo, plan: Plan, entry: Started, pull: Position) -> bool:
    """Tell whether a pull request was merged with nothing but the verified fix.

    Its branch then ends with the verified commit, or only took over its target since. A merge into the release branch
    itself lands as it is, so there the files have to be the verified ones as well.
    """
    files = repo.changed(entry.base, entry.tip)
    same = not repo.differing(entry.tip, pull.merge, files)
    if pull.pull.get("headRefOid") == entry.tip:
        return same or plan.target != repo.branch
    listed = [str(one.get("path")) for one in pull.pull.get("files") or []]
    return same and entry.tip in _commits(pull.pull) and 0 < len(listed) < _GH_FILES and set(listed) <= set(files)


def _merged_step(repo: Repo, plan: Plan, entry: Started, pull: Position) -> Position:
    """Judge a fix whose pull request was merged; only the verified version gets a command."""
    text, own = f"{pull.detail} was merged as {pull.merge}", repo.changed(entry.base, entry.tip)
    if repo.ancestor(pull.merge, repo.release):
        if _holds(repo, entry):
            return Position("present", "the release branch holds the verified version")
        if entry.tip in _commits(pull.pull):
            return Position("brought", f"{text}, which is on the release branch", merge=pull.merge)
        text += ", which is on the release branch, but the verified commit was never part of it"
        return Position("brought", text, merge=pull.merge)
    if not _as_checked(repo, plan, entry, pull):
        added = [str(one.get("path")) for one in pull.pull.get("files") or [] if str(one.get("path")) not in own]
        names = _listed([*repo.differing(entry.tip, pull.merge, own), *added])
        text += " in another version than the checked one" + (f": {names}" if names else "")
        return Position("changed", text, merge=pull.merge)
    if _holds(repo, entry):
        return Position("present", "the release branch holds the verified version")
    moved = repo.changed(entry.base, repo.release, *own)
    if moved:
        return Position("changed", f"{text}, and the release branch changed {_listed(moved)} too", merge=pull.merge)
    if plan.target != repo.branch:
        return _copy_step(repo, entry)
    problem = _blocked(repo, repo.changed(repo.git("merge-base", repo.release, pull.merge).strip(), pull.merge))
    return Position("ready", "", f"git merge --no-autostash --no-edit {pull.merge}", pull.merge, problem)


def _company(repo: Repo, entry: Started, merge: str) -> list[str]:
    """Name the files a merge brings in besides one verified fix."""
    own = repo.changed(entry.base, entry.tip)
    brought = repo.changed(repo.git("merge-base", repo.release, merge).strip(), merge)
    return [*map(_shown, repo.differing(merge, repo.release, [path for path in brought if path not in own]))]


class Phase(str, Enum):
    """The part of a run, which decides what may happen to a fix."""

    #: ``prepare`` before it pins its range: the audit that follows covers whatever lands.
    NEW_PREPARE = "new-prepare"
    #: An audit on its own before it pins its range.
    NEW_AUDIT = "new-audit"
    #: An audit on its own, which never lands anything.
    AUDIT = "audit"
    #: ``prepare`` after its audit, up to and including its release gate.
    GATE = "gate"
    #: After the release gate, or with no run under way: nothing moves any more.
    OVER = "over"


#: The one next step per state, in the order of :class:`Phase`; :func:`_next_step` names the few exceptions.
_NEXT = {
    "not-started": ("drop", "drop", "start", "start", "leave"),
    "in-work": ("ask", "ask", "fix", "fix", "leave"),
    "finished": ("collect", "collect", "collect", "collect", "leave"),
    "unpublished": ("publish", "publish", "publish", "publish", "leave"),
    "waiting": ("leave", "leave", "leave", "ask", "leave"),
    "unclear": ("ask", "leave", "leave", "ask", "leave"),
    "unknown": ("ask", "leave", "leave", "ask", "leave"),
    "offline": ("ask", "leave", "leave", "ask", "leave"),
    "unfetched": ("run", "leave", "leave", "run", "leave"),
    "blocked": ("ask", "leave", "leave", "ask", "leave"),
    "ready": ("run", "leave", "leave", "run", "leave"),
    "changed": ("ask", "leave", "leave", "ask", "leave"),
    "brought": ("here", "here", "leave", "prove", "leave"),
    "present": ("leave", "leave", "leave", "prove", "leave"),
    "refused": ("drop", "drop", "drop", "drop", "leave"),
    "landed": ("done", "done", "done", "done", "done"),
}
#: Steps the run takes itself before it asks the user or proves the result.
_OWN_STEPS = ("drop", "start", "fix", "collect", "publish", "run", "here")
#: Why a chosen fix without any work leaves the plan of a later run.
_NEVER_STARTED = "an earlier run chose this fix but never started it"
#: Why a step has to wait for the next ``prepare``.
_LATER = {
    "ready": "verified; the next prepare lands it before its audit",
    "changed": "the next prepare asks how it gets into the release",
    "unfetched": "merged; the next prepare fetches and lands it",
}


def _phase(record: Record) -> Phase:
    """Return the part of the run from its recorded mode and phase."""
    mode, phase = (record.header.values.get(key, "") for key in ("mode", "phase"))
    if phase == "begun":
        return Phase(f"new-{mode}")
    if phase == "pinned":
        return Phase.AUDIT if mode == "audit" else Phase.GATE
    return Phase.OVER


def _next_step(record: Record, item: Item, position: Position, phase: Phase, brings: bool) -> tuple[str, str]:
    """Return what to do with one package now and why."""
    step, why, entry = _NEXT[position.state][list(Phase).index(phase)], position.detail, item.entry
    if entry and entry.answer == "later" and phase is not Phase.OVER:
        return "leave", f"decided for this run: {entry.words}"
    solved = all(record.findings.rows[one].state == "resolved" for one in item.package.findings)
    if solved and phase is not Phase.OVER and position.state not in ("present", "landed", "brought"):
        return "drop", "its findings are resolved without it"
    pinned = int(record.header.values.get("pinned_at", "0"))
    if position.state == "in-work" and entry and (step == "ask" or (step == "fix" and entry.since < pinned)):
        age = (_now() - entry.since) // 60
        why = f"started {age} min ago in an earlier run, no result yet; only the user knows whether it still runs"
        return ("leave" if phase is Phase.AUDIT else "ask"), why
    if position.state == "not-started" and step == "start" and item.owner.plan.end != record.audited():
        return "drop", _NEVER_STARTED
    if position.state == "brought" and phase in (Phase.AUDIT, Phase.GATE):
        covered = record.repo.ancestor(position.merge, record.audited())
        step, why = ("here", why) if covered else (step, f"{why}, but this audit did not cover it")
    if position.state == "ready" and phase is Phase.GATE and brings:
        return (
            "ask",
            "its merge also brings what this audit did not cover; the next prepare can land it before its audit",
        )
    if step == "run":
        return step, position.command
    if step == "here":
        return step, f"{position.merge}\t{why}"
    if step == "leave" and position.state in _LATER:
        return step, f"{_LATER[position.state]}{f' ({why})' if why else ''}"
    return step, why or (_NEVER_STARTED if step == "drop" else "")


def _gate(record: Record, phase: Phase, steps: list[str]) -> str:
    """Return what the whole run does next: its own steps, the question, the proof, or go on."""
    if any(step in _OWN_STEPS for step in steps):
        return "work"
    if "ask" in steps:
        return "ask"
    if phase is Phase.GATE:
        return "prove"
    if phase is Phase.OVER and record.header.values.get("phase") == "proved":
        return "go on" if _proved_head(record) == record.repo.release else "prove"
    return "go on"


def _package_lines(record: Record, item: Item, phase: Phase, offline: bool) -> tuple[list[str], str]:
    """Return the report lines of one package and its next step."""
    slug, entry = item.package.slug, item.entry
    lines = [f"PACKAGE={slug}\t{','.join(item.package.findings)}\t{len(item.package.files)}"]
    if entry:
        lines.append(f"WORKTREE={slug}\t{entry.branch}\t{entry.worktree}\t{entry.base}\t{entry.tip or '-'}")
        head = record.repo.commit(f"refs/heads/{entry.branch}") if entry.tip and not entry.landed else ""
        if head not in ("", entry.tip):
            lines.append(f"MOVED={slug}\t{head}\tnot checked; only the verified commit counts")
    url = _pull_requests(item.owner.path).get(slug)
    lines += [f"PR={slug}\t{url}"] if url else []
    position = _position(record, item, offline=offline)
    if entry and not entry.landed and position.state not in ("offline", "unknown"):
        # ``pin`` reads no pull request, so what this read found has to be on disk by then.
        unsettled = position.detail if position.state in ("changed", "unfetched") else ""
        if unsettled != entry.unsettled:
            item.owner.state[slug] = replace(entry, unsettled=unsettled)
            item.owner.save()
    brings = (
        _company(record.repo, entry, position.merge) if entry and position.state == "ready" and position.merge else []
    )
    # A merge that has to wait for the next run gains nothing from files moved out of its way now.
    if position.problem and (phase is Phase.NEW_PREPARE or not brings):
        position = Position("blocked", position.problem)
    step, why = _next_step(record, item, position, phase, bool(brings))
    lines.append(f"STATE={slug}\t{position.state}\t{position.detail}".rstrip("\t"))
    lines += [f"BRINGS={slug}\t{row}" for row in brings]
    return [*lines, f"NEXT={slug}\t{step}\t{why}".rstrip("\t")], step


def _here(record: Record) -> str:
    """Say whether the command was given in the checkout and on the branch the run belongs to."""
    repo, home = record.repo, Path(record.header.values.get("checkout", ""))
    branch = repo.git("branch", "--show-current").strip() or "a detached HEAD"
    same = home.exists() and home.samefile(repo.root) and branch == repo.branch
    return f"HERE={'yes' if same else 'no'}\t{repo.root.as_posix()}\t{branch}"


def show(record: Record, phase: Phase, *, offline: bool) -> list[str]:
    """Repeat everything recorded and say what comes next, so that no run needs the memory of another.

    Args:
        record: Loaded record.
        phase: Part of the run.
        offline: Do not read GitHub.

    Returns:
        Record, checkout, run, finding, set and package lines, the landing reports, then the ``GATE=`` line.
    """
    if not record.exists():
        # The run that archived the record is still recognised by its header.
        last = record.closed[-1:]
        lines = [f"RUN={key}\t{value}" for one in last for key, value in RunHeader(one).values.items()]
        return ["RECORD=none", *(f"CLOSED={one.as_posix()}" for one in last), *lines]
    lines = [f"RECORD={record.path.as_posix()}", _here(record)]
    lines += [f"RUN={key}\t{value}" for key, value in record.header.values.items() if value]
    if record.header.values.get("phase") in ("pinned", "proved"):
        lines += [*record.second_look(), *_rerun_lines(record)]
    out = {one: item.package.slug for item in record.items() for one in item.package.findings}
    for row in record.findings.sorted():
        cells = (row.id, row.kind, row.severity, row.state, out.get(row.id, "-"), row.issue, row.location)
        cells += (",".join(mark for mark in ("private", "gate") if getattr(row, mark)) or "-",)
        lines.append("FINDING=" + "\t".join(map(_shown, cells)))
    steps = []
    for owner in record.sets:
        plan = owner.plan
        lines.append("\t".join((f"SET={owner.path.as_posix()}", plan.version, plan.route.value, plan.target or "-")))
        lines += [f"LEAD={finding}" for finding in plan.lead]
    for item in record.items():
        rows, step = _package_lines(record, item, phase, offline)
        lines += rows
        steps.append(step)
    for owner in record.sets:
        planned = {package.slug for package in owner.plan.packages}
        left = [(slug, entry) for slug, entry in owner.state.items() if slug not in planned]
        lines += [f"DROPPED={slug}\t{one.branch}\t{one.worktree}" for slug, one in left if Path(one.worktree).exists()]
    for name in (_LANDING_BEFORE, _LANDING):
        path = record.path / name
        rows = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        mark = "BEFORE_AUDIT\t" if name == _LANDING_BEFORE else ""
        mark = "EARLIER_RUN\t" if record.header.values.get("phase") == "begun" else mark
        lines += [f"{mark}{row}" for row in rows]
    return [*lines, f"GATE={_gate(record, phase, steps)}"]


def _landing(record: Record, item: Item, end: str) -> tuple[list[str], set[str]]:
    """Compare one package with the release branch; return its report lines and the files that landed as verified.

    Content decides, never a commit or a pull request: only equal bytes prove that the release carries what was
    verified.
    """
    repo, entry, slug = record.repo, item.entry, item.package.slug
    if entry is None or not entry.tip or not repo.commit(entry.tip):
        return [f"NOT_LANDED={slug}\tno verified commit"], set()
    if entry.answer == "later":
        return [f"NOT_LANDED={slug}\tdecided for this run: {_shown(entry.words)}"], set()
    files = repo.changed(entry.base, entry.tip)
    wrong = repo.differing(entry.tip, repo.release, files)
    if not wrong:
        item.owner.state[slug] = replace(
            entry, landed=entry.landed or repo.release, start=entry.start or record.baseline
        )
        return [f"LANDED={slug}"], set(files)
    since = repo.names("log", "--full-history", "-z", "--format=%h", f"{end}..{repo.release}", "--", *wrong)
    text = f"{_listed(wrong)} on the release branch is not the verified version"
    text += f"; commits on it: {', '.join(since)}" if since else ""
    right = [path for path in files if path not in wrong]
    log = repo.names("log", "--full-history", "-z", "--format=%h", f"{end}..{repo.release}", "--", *right)
    part = [f"PARTIAL={slug}\t{_listed(right)}\t{', '.join(log) or '-'}"] if right else []
    return [f"NOT_LANDED={slug}\t{text}", *part], set()


def _since(repo: Repo, old: str) -> list[str]:
    """Return one line per commit the release branch has gained since a head, the ones of a fix included."""
    log = repo.git("log", "--no-show-signature", "--format=%H %s", f"{old}..{repo.release}")
    return [f"COMMIT={_shown(row)}" for row in log.split("\n") if row]


def _before_report(record: Record) -> list[str]:
    """Report which fixes this run brought onto the release branch before its audit, which covers all of it."""
    lines = []
    for item in record.items():
        slug, entry = item.package.slug, item.entry
        if entry is None or entry.landed:
            lines += [f"HANDED={slug}\t{entry.words}"] if entry and entry.answer == "here" and not entry.settled else []
        elif entry.answer != "later" and not entry.unsettled and _holds(record.repo, entry):
            item.owner.state[slug] = replace(entry, landed=record.repo.release)
            lines.append(f"LANDED={slug}")
    return [*lines, *_since(record.repo, record.header.values["began_at"])]


def landed(record: Record) -> list[str]:
    """Report at the release gate which fixes the release branch holds and what else reached it since the audited end.

    There is one proof per run. When the branch content moves after it, the audit, the gates and the release documents
    describe an older head, so a repeated call only adds that another ``prepare`` is needed. Release files are left
    out: the run that writes them checks them itself.

    Args:
        record: Record whose run has pinned its head.

    Returns:
        The report lines, also saved in the record. ``RERUN=`` says that the release cannot be ready before another
        ``prepare`` has audited its head. From here on the run lands nothing more.

    Raises:
        FixPlanError: A resolved finding still waits for its second look, or the landing could not be judged. In the
            latter case the record says so as well.
    """
    record.under_way()
    path = record.path / _LANDING
    if record.header.values["phase"] == "begun" or record.header.values["mode"] != "prepare":
        raise FixPlanError("only prepare proves a landing, after it pinned its head")
    if record.header.values["phase"] == "proved":
        return _after_proof(record)
    waiting = [line.split("\t")[0].removeprefix("CHECK=") for line in record.second_look()]
    if waiting:
        raise FixPlanError(
            f"{', '.join(waiting)}: resolved at an older head; judge again at the audited one and save it"
        )
    try:
        lines = _landing_report(record)
    except FixPlanError as error:
        text = "the landing could not be proved, so fixes may be on the release branch that nobody audited"
        write_text(path, f"UNPROVEN={'; '.join(error.reasons)}\nRERUN={text}")
        raise
    for owner in record.sets:
        owner.save()
    write_text(path, "\n".join(lines))
    record.header.set(phase="proved")
    return lines


def _after_proof(record: Record) -> list[str]:
    """Return the landing report, with everything the release branch gained after it."""
    repo, path, old = record.repo, record.path / _LANDING, _proved_head(record)
    lines = path.read_text(encoding="utf-8").splitlines()
    if old == repo.release:
        return lines
    kept = [line for line in lines if not line.startswith(("RERUN=", "HEAD_SHA="))]
    grown = repo.ancestor(old, repo.release)
    new = [f"UNAUDITED={_shown(name)}" for name in _needs_audit(record, old)] if repo.commit(old) else []
    rerun = [line for line in lines if line.startswith("RERUN=")]
    if new or not grown:
        text = "the release branch moved after its landing was proved"
        rerun = [f"RERUN={text}{'' if grown else ', and its history was rewritten'}"]
    new += _since(repo, old) if grown else []
    lines = [*dict.fromkeys([*kept, *new]), *rerun, f"HEAD_SHA={repo.release}"]
    write_text(path, "\n".join(lines))
    return lines


def _needs_audit(record: Record, old: str) -> list[str]:
    """Return what the release branch changed since a head, without the release files that the run writes itself."""
    return [path for path in record.repo.changed(old, record.repo.release) if not record.writes(path)]


def _landing_report(record: Record) -> list[str]:
    """Collect the lines of a landing report."""
    repo, end = record.repo, record.audited_ancestor()
    lines, verified = [], set()
    for item in record.items():
        if item.entry and item.entry.settled:
            continue
        report, files = _landing(record, item, end)
        lines += report
        verified |= files
    paths = [_shown(path) for path in _needs_audit(record, end) if path not in verified]
    lines += [f"UNAUDITED={path}" for path in paths] + _since(repo, end)
    if paths:
        lines.append("RERUN=the release branch holds content that this audit did not cover")
    return [*lines, f"AUDITED_END={end}", f"HEAD_SHA={repo.release}"]


def _fixes(record: Record) -> dict[str, str]:
    """Return the package of each finding whose fix is not on the release branch yet."""
    out = [item.package for item in record.items() if not (item.entry and item.entry.landed)]
    return {one: package.slug for package in out for one in package.findings}


def _range_lines(record: Record) -> list[str]:
    """Say in public words what was audited and what reached the release branch afterwards.

    While an unpatched vulnerability is recorded only counts, finding IDs and commit IDs are given: a path, a commit
    title or the name of a fix could point to it.
    """
    path = record.path / _LANDING
    rows = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    names = {
        "LANDED": "Landed after the audit",
        "PARTIAL": "Landed only in part",
        "UNAUDITED": "Not audited",
        "COMMIT": "Commit after the audit",
        "RERUN": "Not ready",
        "UNPROVEN": "Landing not proved",
    }
    lines = [f"- Audited range: `{record.header.values.get('range') or 'not recorded'}`"]
    guarded = record.guarded
    fixes = {item.package.slug: f"fix of {', '.join(item.package.findings)}" for item in record.items()}
    files = 0
    for row in rows:
        key, _, rest = row.partition("=")
        if key not in names:
            continue
        if not guarded or key == "RERUN":
            lines.append(f"- {names[key]}: {rest.replace(chr(9), ': ')}")
        elif key == "UNAUDITED":
            files += 1
        elif key == "UNPROVEN":
            lines.append(f"- {names[key]}: details withheld")
        elif key in ("LANDED", "PARTIAL"):
            lines.append(f"- {names[key]}: {fixes.get(rest.split(chr(9))[0], 'one fix')}")
        else:
            lines.append(f"- {names[key]}: {rest.split()[0]}")
    return [*lines, *([f"- Not audited: {files} file{'s' * (files > 1)}"] if files else [])]


def report(record: Record, *, public: bool, out: Path | None) -> list[str]:
    """Render the findings of the record.

    Args:
        record: Loaded record.
        public: Render the list that ships with the release: unresolved findings only, with what was audited, and
            without anything that could describe an unpatched vulnerability.
        out: File to write, or None to return the text.

    Returns:
        The text, or the path it was written to.
    """
    rows = record.findings.unresolved() if public else record.findings.sorted()
    lines = table(rows, _fixes(record), public=public, guarded=record.guarded) if rows else ["No open findings."]
    if public:
        version = record.header.values.get("version", "")
        head = [f"# Open findings {version}".rstrip(), "", *_range_lines(record), ""]
        lines = record.findings.signed([*head, *lines])
    if out is None:
        return lines
    write_text(out, "\n".join(lines))
    return [f"WROTE={out.as_posix()}"]


def _left(record: Record) -> list[str]:
    """Name what a later run still has to finish."""
    out = [item.package.slug for item in record.items() if not (item.entry and item.entry.landed)]
    rows = [row.id for row in record.findings.unresolved()]
    left = [f"fixes out: {', '.join(out)}"] if out else []
    return left + ([f"findings unresolved: {', '.join(rows)}"] if rows else [])


def _archive(record: Record) -> Path:
    """Move a finished record out of the way and let go of the commits it kept."""
    closed = record.path.parents[1] / "closed"
    closed.mkdir(parents=True, exist_ok=True)
    number = max((int(one.name.rpartition("-")[2]) for one in record.closed), default=0) + 1
    goal = closed / f"{record.path.name}-{number}"
    record.path.rename(goal)
    for ref in record.repo.git("for-each-ref", "--format=%(refname)", record.refs).splitlines():
        record.repo.git("update-ref", "-d", ref)
    return goal


def close(record: Record, words: str) -> list[str]:
    """End a run; archive the record once nothing is left for a later run.

    A record stays while a fix is out, a finding is unresolved or the release branch needs another audit. After that it
    stays until a tag holds every fix: a fix can still be taken back, and a vulnerability is still unreleased.

    Args:
        record: Loaded record.
        words: The user's words that end the record although no tag holds its fixes, or an empty string.

    Returns:
        Where the record is now and, while it stays, what it still holds.

    Raises:
        FixPlanError: The branch moved after the landing was proved, so that proof no longer describes it.
    """
    if not record.exists():
        if words and record.closed:
            (record.closed[-1] / _ROUND).unlink(missing_ok=True)  # put away before the user said that it is published
        return ["RECORD=none"]
    path = record.path / _LANDING
    rows = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if record.header.values.get("phase") == "proved" and _proved_head(record) != record.repo.release:
        raise FixPlanError(f"{record.repo.branch} moved after its landing was proved; run landed again")
    record.header.set(phase="closed", next_step="done", **({"ended": " ".join(words.split())} if words else {}))
    record.keep_round()
    if words:
        # Published without a tag: the next run starts a new release and asks again about what was put off for it.
        (record.path / _ROUND).unlink(missing_ok=True)
        record.findings.new_run(first=True)
        record.findings.store()
    left = _left(record)
    left += [
        f"another prepare has to audit the branch: {row.removeprefix('RERUN=')}"
        for row in rows
        if row.startswith("RERUN=")
    ]
    if not left and record.untagged and not words:
        left = [f"no tag holds the fixes yet: {', '.join(record.untagged)}"]
    if left:
        return [f"RECORD={record.path.as_posix()}", f"KEPT={'; '.join(left)}"]
    return [f"CLOSED={_archive(record).as_posix()}"]


def _report(args: argparse.Namespace) -> list[str]:
    """Run the requested command and return its report lines."""
    repo = Repo(args.repo_root, args.branch)
    if args.command == "targets":
        return targets(repo, args.end)
    if args.command == "checkout":
        return checkout(repo, args.end)
    record = Record(repo).load()
    simple = {
        "begin": lambda: begin(record, args.notes),
        "pin": lambda: pin(record, args.end, args.notes, args.open_findings),
        "reviewed": lambda: reviewed(record),
        "add": lambda: add(record),
        "start": lambda: start(record, args.worktrees),
        "verify": lambda: verify(record, args.slug, args.commit),
        "answer": lambda: answer(record, args.slug, " ".join(args.notes), args.reason, args.commit),
        "drop": lambda: drop(record, args.slug, args.notes, args.reason),
        "show": lambda: show(record, _phase(record), offline=args.offline),
        "landed": lambda: landed(record),
        "table": lambda: report(record, public=args.public, out=args.out),
        "close": lambda: close(record, args.reason),
    }
    if args.command in simple:
        return simple[args.command]()
    record.under_way()
    if args.command == "note":
        record.header.note(args.notes)
        return [f"RUN={key}\t{value}" for key, value in record.header.values.items()]
    rows = read_json(args.findings, list)
    known = dict(record.findings.rows)
    ids = record.findings.save(rows, record.judged(), record.asked, late=record.round_over)
    given = [one for one, row in zip(ids, rows) if "state" in row]
    record.forget_answers(
        one for one in given if one not in known or not repeats_answer(known[one], record.findings.rows[one])
    )
    record.end_outgrown_answers(one for one, row in zip(ids, rows) if "location" in row)
    later = [f"LATE={one}" for one in ids if waits_for_next_release(record.findings.rows[one])]
    return [*(f"ID={one}\t{_shown(record.findings.rows[one].issue)}" for one in ids), *later]


def _parser() -> argparse.ArgumentParser:
    """Describe the command line."""
    parser = argparse.ArgumentParser(description="Record the findings of a release and account for their fixes.")
    parser.add_argument("command", choices=_COMMANDS, help="Step to run.")
    parser.add_argument(
        "notes", nargs="*", help="key=value pairs (begin, pin, note), here or later (answer), finding IDs (drop)."
    )
    parser.add_argument("--branch", required=True, help="Release branch the record belongs to.")
    parser.add_argument("--repo-root", type=Path, default=Path(), help="Release checkout (default: .).")
    parser.add_argument("--end", default="", help="Pinned release head (pin, targets, checkout).")
    parser.add_argument("--open-findings", type=Path, help="Open-findings list of the release (pin).")
    parser.add_argument("--findings", type=Path, help="JSON list of findings to add or change (save).")
    parser.add_argument("--offline", action="store_true", help="Do not read GitHub (show).")
    parser.add_argument("--slug", default="", help="Package (verify, answer, drop); answer takes several, with commas.")
    parser.add_argument(
        "--commit", default="", help="Checked commit (verify), or the one that brought a fix in (answer)."
    )
    parser.add_argument(
        "--reason", default="", help="Why the findings are open again (drop), or the user's words (answer, close)."
    )
    parser.add_argument("--worktrees", default=_WORKTREES, help="Directory for new worktrees (start).")
    parser.add_argument("--public", action="store_true", help="Render the list that ships with the release (table).")
    parser.add_argument("--out", type=Path, help="File to write (table).")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one command.

    Args:
        argv: Command-line arguments, or None to read the process arguments.

    Returns:
        Zero when the step may continue, one when it is blocked.
    """
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")  # type: ignore[union-attr]
    parser = _parser()
    args = parser.parse_intermixed_args(argv)
    commits = {"pin": ("end",), "targets": ("end",), "verify": ("commit",)}.get(args.command, ())
    commits += tuple(name for name in ("end", "commit") if getattr(args, name))
    needed = {"verify": ("slug",), "drop": ("slug", "reason"), "answer": ("slug", "reason"), "save": ("findings",)}.get(
        args.command, ()
    )
    missing = [f"--{name} with a full commit id" for name in commits if not _COMMIT.fullmatch(getattr(args, name))]
    missing += [f"--{name}" for name in ("branch", *needed) if not getattr(args, name)]
    if missing:
        parser.error(f"{args.command} needs {', '.join(dict.fromkeys(missing))}")
    if args.notes and args.command not in ("begin", "pin", "note", "answer", "drop"):
        parser.error(f"{args.command} takes no further values: {' '.join(args.notes)}")
    if args.offline and args.command != "show":
        parser.error(f"{args.command} never reads a pull request; --offline belongs to show")
    try:
        lines = _report(args)
    except FixPlanError as error:
        lines = [f"! BLOCKED — {reason}" for reason in error.reasons]
        print("\n".join(lines))
        return 1
    except (OSError, UnicodeError) as error:
        print(f"! BLOCKED — {error}")
        return 1
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
