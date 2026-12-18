#!/usr/bin/env python
"""check_dead_fragments.py — report skill mode and template files that nothing in their skill refers to.

Replaces the inline Check 32a (dead mode files) and Check 32b (dead template files) loops of /foundry:audit. A fragment
is dead when its file name appears in no ``SKILL.md`` and no ``modes/*.md`` file of its own skill, so the skill can
never load it.

Match paths relative to the scanned tree. A wildcard crosses directory boundaries, but the skills directory must be
a literal segment. The report retains the supplied root prefix.

    --kind modes       regular files and symlinks (a symlinked mode counts, never followed) matching
                       ``*/skills/*/modes/*.md``; a FIFO, socket or device is no file and never a candidate
    --kind templates   regular files, never symlinks or FIFOs, matching ``*/skills/*/templates/*``, whatever their
                       extension (``find -type f``)

Candidates are never pruned by directory: ``tests/``, fixtures and worktree copies are scanned like everything else.
A ``--root`` that is itself a symlink is not followed (``find`` did not follow one either); the check reports it
skipped.

How a candidate is judged:

- Its skill directory is the grandparent of the file. Without ``<skill_dir>/SKILL.md`` the candidate is skipped, which
  also skips ``modes/sub/x.md`` (its grandparent is ``modes``).
- Consumers are every ``SKILL.md`` and every ``*/modes/*.md`` anywhere under the skill directory, the candidate itself
  excluded: dispatch can be multi-level, so a mode may be loaded from a sibling mode file and not only from
  ``SKILL.md``, and templates are routinely loaded from a mode file (``audit/modes/steps-4-5-7.md`` loads every
  ``checks-*.md``).
- A file's own ``<!-- file: -->`` header names it, so a self match is not a reference.
- A reference is a plain substring match of the candidate's base name in a consumer's bytes, never a path match. The
  name is compared as the file system's own bytes, so a POSIX name that is not valid UTF-8 still matches.
- A consumer is read only when it is a regular file, after following a symlink: a FIFO or device (``/dev/zero``) is no
  reference and is never opened, since the read could block or never end. A dangling symlink is no reference either.
  A consumer is read at most once, and never for the candidate it is itself.

Candidates are sorted in byte order. The report shows each path with the ``--root`` prefix it was found under.

A directory the scan cannot list, or a consumer it cannot read, leaves the check incomplete: each is named on a
``! Check 32x: … — scan incomplete`` line. The scan reports a dead candidate only when its
skill's consumer set is complete, every consumer listed and read: absence is established before a file is called dead,
so an unreadable ``SKILL.md`` never turns the fragment it loads into a deletion candidate. A ``--root`` whose own
inspection fails (other than "does not exist") is reported the same way instead of being taken for a missing root.

Usage:
    check_dead_fragments.py --kind {modes,templates} --root <dir>

Exit codes:
    0   every fragment is referenced (or the root does not exist or is a skipped symlink)
    1   a dead fragment was reported or the scan is incomplete; the inline blocks this replaced also ended non-zero
        when their final all-clear test was false
    2   usage error (argparse)
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

#: Pattern, against the whole POSIX path, for the files that may dispatch a fragment besides ``SKILL.md``.
MODE_CONSUMER_PATTERN = "*/modes/*.md"

#: File name of a skill's entrypoint, which always counts as a consumer.
SKILL_FILE = "SKILL.md"


@dataclass(frozen=True)
class KindSpec:
    """One fragment kind: its audit label and wording, which paths are candidates and which entries qualify."""

    label: str
    title: str
    pattern: str
    regular_files_only: bool
    all_referenced: str


#: Selectable kinds. Labels and sentences are the ones the audit severity table and report readers expect.
KINDS: dict[str, KindSpec] = {
    "modes": KindSpec(
        label="32a",
        title="Dead mode files",
        pattern="*/skills/*/modes/*.md",
        regular_files_only=False,
        all_referenced="all mode files referenced in SKILL.md or a sibling mode file",
    ),
    "templates": KindSpec(
        label="32b",
        title="Dead template files",
        pattern="*/skills/*/templates/*",
        regular_files_only=True,
        all_referenced="all template files referenced in SKILL.md or a mode file",
    ),
}


@dataclass
class _Scan:
    """Track incomplete directory and consumer inspections for one scan."""

    failures: list[tuple[str, str]] = field(default_factory=list)

    def walk_error(self, error: OSError) -> None:
        """Record a directory or entry that the inventory could not inspect."""
        self.failures.append((str(error.filename), error.strerror or type(error).__name__))

    def entries(self, root: Path) -> list[str]:
        """Return every non-directory entry below ``root`` as a POSIX path that starts with ``root``; links included."""
        found = []
        # Keep directory depth off the Python stack on versions with recursive os.walk.
        pending = [os.fspath(root)]
        while pending:
            try:
                directory = pending.pop()
                base = Path(directory).as_posix()
                with os.scandir(directory) as entries:
                    for entry in entries:
                        # walk classifies a link by its destination even when it never descends into it.
                        # Classify the entry itself so directory links stay in the inventory as leaves.
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(entry.path)
                        else:
                            found.append(f"{base}/{entry.name}")
            except OSError as error:
                self.walk_error(error)
        return found

    def regular(self, path: str) -> bool:
        """Follow a consumer link and distinguish absence from a failed inspection."""
        try:
            return stat.S_ISREG(os.stat(path).st_mode)
        except FileNotFoundError:
            return False
        except OSError as error:
            self.failures.append((path, error.strerror or type(error).__name__))
            return False

    def references(self, path: str, names: set[bytes]) -> set[bytes]:
        """Search once for the requested names, retaining just enough overlap for matches spanning chunks."""
        if not names or not self.regular(path):
            return set()
        overlap = max(map(len, names)) - 1
        found = set()
        tail = b""
        try:
            with Path(path).open("rb") as stream:
                while chunk := stream.read(65536):
                    data = tail + chunk
                    found.update(name for name in names - found if name in data)
                    if found == names:
                        break
                    tail = data[-overlap:] if overlap else b""
        except OSError as error:
            self.failures.append((path, error.strerror or type(error).__name__))
        return found


def _is_file_entry(path: str, scan: _Scan, *, links: bool) -> bool:
    """Report whether ``path`` itself is a regular file, or a symlink when ``links``; a failed check is recorded."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return False
    except OSError as error:
        scan.failures.append((path, error.strerror or type(error).__name__))
        return False
    return stat.S_ISREG(mode) or (links and stat.S_ISLNK(mode))


def _matches(root: Path, path: str, pattern: str) -> bool:
    """Match only segments inside the scan, including a skills or modes directory directly below the root."""
    return fnmatchcase("/" + Path(path).relative_to(root).as_posix(), pattern)


def candidates(root: Path, spec: KindSpec, scan: _Scan | None = None) -> list[str]:
    """Return the sorted candidate paths of one kind below ``root``: regular files, and symlinks too for modes."""
    scan = _Scan() if scan is None else scan
    matching = [path for path in scan.entries(root) if _matches(root, path, spec.pattern)]
    links = not spec.regular_files_only
    return sorted((path for path in matching if _is_file_entry(path, scan, links=links)), key=os.fsencode)


def _consumers(skill_dir: str, scan: _Scan) -> tuple[list[str], bool]:
    """Return the paths of every ``SKILL.md`` and ``modes/*.md`` entry under ``skill_dir``, unread.

    Returns:
        The consumer paths, and whether the listing was complete (no directory below ``skill_dir`` failed to list).
    """
    failures_before = len(scan.failures)
    found = [
        path
        for path in scan.entries(Path(skill_dir))
        if PurePosixPath(path).name == SKILL_FILE or _matches(Path(skill_dir), path, MODE_CONSUMER_PATTERN)
    ]
    return found, len(scan.failures) == failures_before


def dead_fragments(root: Path, spec: KindSpec, scan: _Scan | None = None) -> list[tuple[str, str]]:
    """Return ``(candidate, skill_dir)`` for each candidate no consumer of its skill mentions, in candidate order."""
    scan = _Scan() if scan is None else scan
    by_skill: dict[str, list[str]] = {}
    for candidate in candidates(root, spec, scan):
        skill = PurePosixPath(candidate).parent.parent.as_posix()
        by_skill.setdefault(skill, []).append(candidate)
    dead = []
    for skill, paths in by_skill.items():
        if not scan.regular(os.path.join(skill, SKILL_FILE)):
            continue
        consumers, listed = _consumers(skill, scan)
        pending = {path: os.fsencode(PurePosixPath(path).name) for path in paths}
        before = len(scan.failures)
        for consumer in consumers:
            names = {name for path, name in pending.items() if path != consumer}
            found = scan.references(consumer, names)
            pending = {path: name for path, name in pending.items() if path == consumer or name not in found}
            if not pending:
                break
        if listed and len(scan.failures) == before:
            dead.extend((path, skill) for path in pending)
    return sorted(dead, key=lambda row: os.fsencode(row[0]))


def check(root: Path, kind: str) -> tuple[str, int]:
    """Build the check's report and exit code: a header, then findings, failures, or one success line."""
    spec = KINDS[kind]
    lines = [f"=== Check {spec.label}: {spec.title} ==="]
    scan = _Scan()
    try:
        root_mode: int | None = os.lstat(root).st_mode
    except (FileNotFoundError, NotADirectoryError):
        root_mode = None  # the root does not exist: nothing to scan
    except OSError as error:
        root_mode = None
        scan.failures.append((str(root), error.strerror or type(error).__name__))
    if root_mode is not None and stat.S_ISLNK(root_mode):
        reason = f"{root.as_posix()} is a symlink, which the scan does not follow"
        lines.append(f"✓: Check {spec.label} skipped — {reason}")
        return "\n".join(lines) + "\n", 0
    dead = dead_fragments(root, spec, scan) if root_mode is not None else []
    lines.extend(
        f"⚠ {spec.label}: {path} — not referenced in {skill_dir}/SKILL.md or any sibling modes/*.md"
        for path, skill_dir in dead
    )
    lines.extend(
        f"! Check {spec.label}: cannot read {Path(path).as_posix()}: {reason} — scan incomplete"
        for path, reason in scan.failures
    )
    if not dead and not scan.failures:
        lines.append(f"✓: Check {spec.label} — {spec.all_referenced}")
    return "\n".join(lines) + "\n", 1 if dead or scan.failures else 0


def render(root: Path, kind: str) -> str:
    """Return the check's report text without its exit code."""
    return check(root, kind)[0]


def main(argv: list[str] | None = None) -> int:
    """Print the dead-fragment report for ``--kind`` below ``--root`` and return its exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--kind", required=True, choices=sorted(KINDS), help="fragment kind to check")
    parser.add_argument("--root", required=True, type=Path, help="directory to scan, e.g. plugins or .claude")
    args = parser.parse_args(argv)
    report, code = check(args.root, args.kind)
    sys.stdout.write(report)
    return code


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            # a POSIX file name need not be UTF-8; escape it rather than abort the report
            stream.reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")
    sys.exit(main())
