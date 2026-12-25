#!/usr/bin/env python
"""Read scheduled removal and upstream review evidence for the release audit.

Purpose:
    Supply exact declaration evidence for scheduled removals and verdict fields from local reviews.

Scope:
    Parse tracked regular Python blobs from the specified commit using their source encodings.
    Discover removal keywords at every scope and search for definitions at module and class scope.
    Resolve local review candidates from the repository's report layouts before reading their contents.

Usage:
    check_scheduled_removal.py --repo-root DIR --commit SHA (--discover | --symbol NAME)
    check_scheduled_removal.py --repo-root DIR --upstream-review --branch REF --pr NUMBER [--pr-url URL]

Outputs:
    Print scheduled-removal candidates or a lookup status, or the selected review path and its verdict fields.
    For a ``review-report.md`` review, also print one ``REVIEW_FINDING=`` row per published ``findings.jsonl`` finding
    (id, severity, location, title, tab-separated), or ``upstream-review-findings: unreadable (...)`` for a bad file.

Failure:
    Invalid lookup values or Git failures make the pinned scan inconclusive. An unparsable blob
    does likewise if it could contain the requested symbol or discovery keyword. Any confirmed
    evidence remains in the result. Unusable review paths are named and make the review lookup incomplete.

Used by:
    skills/release/modes/audit.md, scheduled-removal discovery and lookup, and upstream review lookup.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Iterator
from importlib.util import resolve_name
from io import BytesIO
from pathlib import Path, PurePosixPath
from tokenize import detect_encoding
from unicodedata import normalize

# Make trusted bin siblings available when the entry point runs under python -I.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _path_executable import find_on_path, program_command, run_bounded  # noqa: E402

_REMOVAL_KEYWORD = "remove_in"
_SOURCE_VERDICTS = {"APPROVE", "MINOR_EDITS", "MAJOR_REVISION", "INSUFFICIENT_BUT_PROMISING", "REJECT", "null"}
_REVIEW_VERDICTS = {
    "Outcome": _SOURCE_VERDICTS | {"NEEDS_WORK", "REQUEST_CHANGES"},
    "Recommendation": _SOURCE_VERDICTS
    | {"accept-as-is", "minor-changes", "needs-more-work", "insufficient-but-promising", "reject", "not-aligned"},
}
#: Severity words of a published ``findings.jsonl`` row, matching ``find_review_report.FINDING_SEVERITIES``.
_FINDING_SEVERITIES = ("critical", "high", "medium", "low", "cosmetic")
_MAX_FINDINGS_BYTES = 2_000_000
_MAX_TITLE_CHARS = 200
_REVIEW_PR_URL = re.compile(r"https?://[^/\s]+/[^/\s]+/[^/\s]+/pull/[1-9][0-9]*")


def _removal_keywords(node: ast.AST | None) -> Iterator[ast.keyword]:
    """Yield explicit removal keywords on a call."""
    if isinstance(node, ast.Call):
        yield from (keyword for keyword in node.keywords if keyword.arg == _REMOVAL_KEYWORD)


def _definitions(tree: ast.Module, *, qualified: bool = False) -> Iterator[tuple[str, int, str | None]]:
    r"""Yield declarations and, for qualified lookup, their potential re-export targets.

    An import target can be relative to the enclosing package. An empty target means the
    binding cannot be resolved statically; None identifies a recognized local declaration.

    >>> list(_definitions(ast.parse("class API:\n  async def old(self): pass")))
    [('API', 1, None), ('API.old', 2, None)]
    >>> list(_definitions(ast.parse("def outer():\n  def old(): pass")))
    [('outer', 1, None)]
    """
    pending: list[tuple[ast.AST, str]] = [(node, "") for node in reversed(tree.body)]
    while pending:
        node, scope = pending.pop()
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            yield scope + node.name, node.lineno, None
            if qualified and not scope and node.name == "__getattr__":
                yield "*", node.lineno, ""
            if isinstance(node, ast.ClassDef):
                scope += node.name + "."
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            func = node.value.func if isinstance(node.value, ast.Call) else None
            callee = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if qualified or callee == "deprecated_instance":
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        yield scope + target.id, node.lineno, None if callee == "deprecated_instance" else ""
        elif qualified and isinstance(node, ast.ImportFrom):
            source = "." * node.level + (node.module + "." if node.module else "")
            for alias in node.names:
                yield (
                    scope + (alias.asname or alias.name),
                    node.lineno,
                    "" if alias.name == "*" else source + alias.name,
                )
        elif qualified and isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.partition(".")[0]
                yield scope + name, node.lineno, alias.name if alias.asname else name
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend((child, scope) for child in reversed(list(ast.iter_child_nodes(node))))


def _could_mention(source: bytes, name: str) -> bool:
    """Check whether unparsable source could contain a name after decoding and normalization.

    If the encoding cannot be determined or the source cannot be decoded, the symbol cannot be ruled out.

    >>> _could_mention(b"def old(:", "old"), _could_mention(b"x =", "old")
    (True, False)
    """
    try:
        encoding, _ = detect_encoding(BytesIO(source).readline)
        text = source.decode(encoding)
    except (LookupError, SyntaxError, UnicodeError):
        return True
    return name in normalize("NFKC", text)


def _read_pinned_python(git: str, root: str, commit: str, name: str) -> Iterator[tuple[str, ast.Module | str]]:
    """Yield parsed regular Python blobs or uncertainty that could affect the audit."""
    command = ["--no-replace-objects", "-C", root]
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1"}
    listing = run_bounded(
        program_command(git, [*command, "ls-tree", "-rz", "--full-tree", f"{commit}^{{commit}}"]),
        env=env,
        timeout=30,
    )
    listing.check_returncode()
    candidates: list[tuple[bytes, bytes]] = []
    for entry in listing.stdout.split(b"\0")[:-1]:
        metadata, path = entry.split(b"\t", 1)
        mode, _, oid = metadata.split()
        if mode.startswith(b"100") and path.endswith(b".py"):
            candidates.append((oid, path))
    if not candidates:
        return

    # Batch by object ID to avoid spawning Git per file and to keep path and source encodings out of the protocol.
    batch = run_bounded(
        program_command(git, [*command, "cat-file", "--batch"]),
        env=env,
        input=b"".join(oid + b"\n" for oid, _ in candidates),
        timeout=30,
    )
    batch.check_returncode()
    with BytesIO(batch.stdout) as blobs:
        for oid, path in candidates:
            filename = path.decode("utf-8", errors="backslashreplace")
            header = blobs.readline().split()
            if header == [oid, b"missing"]:
                yield filename, f"could not read {filename!a} from pinned commit"
                continue
            if len(header) != 3 or header[:2] != [oid, b"blob"]:
                yield filename, f"invalid Git blob header for {filename!a}"
                break
            source = blobs.read(int(header[2]))
            if blobs.read(1) != b"\n":
                yield filename, f"truncated Git blob for {filename!a}"
                break
            try:
                tree = ast.parse(source)
            except (SyntaxError, ValueError, RecursionError) as exc:
                module = _module_name(filename)
                lookup_module = "." in name and (
                    filename == "src/__init__.py"
                    or name.startswith(module + ".")
                    or name.startswith(module.removeprefix("src.") + ".")
                )
                if lookup_module or _could_mention(source, name.rsplit(".", 1)[-1]):
                    yield filename, f"could not parse {filename!a}: {type(exc).__name__}"
                continue
            yield filename, tree


def _module_name(filename: str) -> str:
    """Convert a pinned Python path to its repository-relative module name."""
    parts = PurePosixPath(filename).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _pinned_bindings(
    sources: dict[str, dict[str, tuple[int, str | None]]], modules: set[str], *, src_layout: bool
) -> dict[str, tuple[str, str | None]]:
    """Map each dotted name to its first exposure site and the absolute name it re-exports, if any."""
    src_roots = {module.split(".", 2)[1] for module in modules if module.startswith("src.")} if src_layout else set()
    bindings: dict[str, tuple[str, str | None]] = {}
    for filename, definitions in sources.items():
        module = _module_name(filename)
        package = module if PurePosixPath(filename).name == "__init__.py" else module.rpartition(".")[0]
        for name, (line, target) in definitions.items():
            if target and target.startswith("."):
                try:
                    target = resolve_name(target, package)
                except ImportError:
                    target = ""
            elif target and filename.startswith("src/") and target.partition(".")[0] in src_roots:
                target = "src." + target
            qualified_name = f"{module}.{name}" if module else name
            bindings.setdefault(qualified_name, (ascii(f"{filename}:{line}"), target))
    return bindings


def _qualified_binding(
    sources: dict[str, dict[str, tuple[int, str | None]]], symbol: str, *, src_layout: bool
) -> tuple[str, str]:
    """Follow pinned imports and retain the exposure site or the first unresolved binding."""
    modules = {_module_name(filename) for filename in sources}
    bindings = _pinned_bindings(sources, modules, src_layout=src_layout)
    # Select a src-layout entry if needed, but keep import targets tied to their physical module paths.
    pending = [("src." + symbol, "")] if src_layout else []
    pending.append((symbol, ""))
    seen: set[str] = set()
    followed: set[str] = set()
    uncertain = ""
    while pending:
        name, exported_at = pending.pop()
        if exported_at and name in modules:
            return exported_at, ""
        if name in seen:
            continue
        seen.add(name)
        suffix = ""
        # A re-export can name the symbol itself or a module/class that contains it.
        while name:
            if name in bindings:
                location, target = bindings[name]
                if target is None and not suffix:
                    return exported_at or location, ""
                if target is not None:
                    uncertain = uncertain or exported_at or location
                    # A cyclic alias can append a suffix on every step, so bound traversal by binding as well as name.
                    if target and name not in followed:
                        followed.add(name)
                        pending.append((target + suffix, exported_at or location))
            name, _, member = name.rpartition(".")
            suffix = "." + member + suffix
            wildcard = f"{name}.*" if name else "*"
            if wildcard in bindings:
                uncertain = uncertain or exported_at or bindings[wildcard][0]
    return "", f"could not resolve re-export at {uncertain}" if uncertain else ""


def _status(blobs: Iterator[tuple[str, ast.Module | str]], symbol: str) -> str:
    """Give pinned lookup uncertainty precedence and retain a confirmed declaration."""
    found, issue = "", ""
    qualified = "." in symbol
    src_is_package = False
    sources: dict[str, dict[str, tuple[int, str | None]]] = {}
    for filename, tree in blobs:
        src_is_package |= filename == "src/__init__.py"
        if isinstance(tree, str):
            issue = issue or tree
            continue
        if qualified:
            if all(part.isidentifier() for part in PurePosixPath(filename).with_suffix("").parts):
                definitions: dict[str, tuple[int, str | None]] = {}
                for name, line, target in _definitions(tree, qualified=True):
                    definitions.setdefault(name, (line, target))
                sources[filename] = definitions
        elif not found:
            for name, line, _ in _definitions(tree):
                if name.rsplit(".", 1)[-1] == symbol:
                    found = ascii(f"{filename}:{line}")
                    break
    if qualified:
        found, binding_issue = _qualified_binding(sources, symbol, src_layout=not src_is_package)
        issue = issue or binding_issue
    if issue:
        location = f"; definition found at {found}" if found else ""
        return f"inconclusive ({issue}{location})"
    if found:
        return f"present ({found})"
    return "absent"


def _marker_symbols(node: ast.AST) -> dict[ast.AST, str]:
    """Associate the decorator or assigned expression with its declaration name."""
    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        return dict.fromkeys(node.decorator_list, node.name)
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
    elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
        target = node.target
    else:
        return {}
    if isinstance(target, ast.Name):
        return {node.value: target.id}
    if isinstance(target, ast.Attribute):
        return {node.value: target.attr}
    return {}


def _discover_markers(tree: ast.Module) -> Iterator[tuple[ast.keyword, str]]:
    """Visit every call once and name markers on decorator or assignment call chains."""
    pending: list[tuple[ast.AST, str, bool]] = [(tree, "", False)]
    while pending:
        node, symbol, assigned = pending.pop()
        yield from ((keyword, symbol) for keyword in _removal_keywords(node))
        names = _marker_symbols(node)
        for child in ast.iter_child_nodes(node):
            owner = ("", False)
            if child in names:
                owner = (names[child], isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)))
            # A decorator's arguments are separate from the decorator. An assigned call can
            # wrap the value it binds, so retain its name through directly nested calls.
            elif isinstance(node, ast.Call) and (assigned or child is node.func):
                owner = (symbol, assigned)
            elif isinstance(node, ast.keyword) and node.arg != _REMOVAL_KEYWORD:
                owner = (symbol, assigned)
            pending.append((child, *owner))


def _print_candidates(blobs: Iterator[tuple[str, ast.Module | str]]) -> None:
    """Print each pinned marker with its location, optional symbol and version state."""
    for filename, tree in blobs:
        if isinstance(tree, str):
            print(f"scheduled-removal-scan: inconclusive ({tree})")
            continue
        for keyword, symbol in sorted(_discover_markers(tree), key=lambda item: (item[0].lineno, item[0].col_offset)):
            value = keyword.value
            version = "unresolved"
            if isinstance(value, ast.Constant) and isinstance(value.value, str) and value.value:
                version = json.dumps(value.value)
            location = json.dumps(f"{filename}:{keyword.lineno}")
            name = f" {symbol}" if symbol else ""
            print(f"scheduled-removal-scan: candidate {location}{name} remove_in={version}")


def _review_link_target(root: Path, link: Path) -> Path:
    """Return the link target relative to the repository root."""
    target = link.readlink()
    # Windows readlink returns junctions and some symlinks in the extended path namespace.
    if os.name == "nt" and target.drive.startswith("\\\\?\\"):
        raw = str(target)
        target = Path("\\\\" + raw[8:] if raw[:8].upper() == "\\\\?\\UNC\\" else raw[4:])
    if not target.anchor:
        return link.parent.relative_to(root) / target
    if not target.is_absolute() or len(target.parts) < len(root.parts):
        raise ValueError("link leaves the repository")
    if target.is_relative_to(root):
        return target.relative_to(root)

    # A case-insensitive filesystem can spell the same directory differently from the saved root.
    # Compare each ancestor without following links so an external alias cannot lead back inside.
    for depth in range(1, len(root.parts) + 1):
        expected = Path(*root.parts[:depth])
        actual = Path(*target.parts[:depth])
        if actual != expected and not os.path.samestat(actual.lstat(), expected.lstat()):
            raise ValueError("link leaves the repository")
    return Path(*target.parts[len(root.parts) :])


def _resolve_review_path(root: Path, relative: Path, links: int = 0) -> tuple[Path, os.stat_result] | None:
    """Resolve in-repository aliases without traversing any external hop."""
    if links >= 40:
        raise ValueError("too many review path links")
    current, info = root, root.stat()
    for component in relative.parts:
        if not stat.S_ISDIR(info.st_mode):
            return None
        if component == "..":
            if current == root:
                raise ValueError("path leaves the repository")
            current = current.parent
            info = current.lstat()
            continue
        current /= component
        try:
            info = current.lstat()
        except FileNotFoundError:
            return None
        tag = getattr(info, "st_reparse_tag", 0)
        if stat.S_ISLNK(info.st_mode) or tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None):
            target_path = _review_link_target(root, current)
            resolved = _resolve_review_path(root, target_path, links + 1)
            if resolved is None:
                raise ValueError("link target is missing or inaccessible")
            if not os.path.samestat(current.stat(), resolved[1]):
                raise ValueError("link target changed during lookup")
            current, info = resolved
        elif getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("unsupported reparse point")
    return current, info


def _review_paths(
    root: Path, relative: Path, parts: tuple[str, ...], issues: dict[Path, str], *, wildcard: bool = False
) -> Iterator[tuple[Path, Path, os.stat_result]]:
    """List the supported layouts without globbing through unchecked directories."""
    try:
        resolved = _resolve_review_path(root, relative)
        if resolved is None:
            return
        path, info = resolved
        if not parts:
            yield relative, path, info
            return
        if not stat.S_ISDIR(info.st_mode):
            if not wildcard:
                issues.setdefault(relative, "expected a report directory")
            return
        next_part, *rest = parts
        expanding = next_part == "*"
        names = sorted(name for name in os.listdir(path) if not name.startswith(".")) if expanding else [next_part]
        for name in names:
            yield from _review_paths(root, relative / name, tuple(rest), issues, wildcard=expanding)
    except (OSError, ValueError) as exc:
        issues.setdefault(relative, str(exc))


def _open_review_file(root: Path, path: Path) -> int:
    """Open a resolved filename without following replacement links where dirfd is available."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    if os.open not in os.supports_dir_fd:
        return os.open(path, flags)

    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(root, dir_flags)
    try:
        for component in path.parent.relative_to(root).parts:
            child = os.open(component, dir_flags, dir_fd=parent)
            os.close(parent)
            parent = child
        return os.open(path.name, flags, dir_fd=parent)
    finally:
        os.close(parent)


def _read_review(root: Path, relative: Path, path: Path, info: os.stat_result) -> str:
    """Read evidence from the checked descriptor.

    Path checks and reads cannot atomically prevent a concurrent move of the open file or its tree. Windows also lacks
    the directory-relative, no-follow open available on POSIX.
    """
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("expected a regular file")
    with os.fdopen(_open_review_file(root, path), "rb") as handle:
        opened = os.fstat(handle.fileno())
        current = _resolve_review_path(root, relative)
        if (
            not stat.S_ISREG(opened.st_mode)
            or not os.path.samestat(info, opened)
            or current is None
            or current[0] != path
            or not os.path.samestat(current[1], opened)
        ):
            raise ValueError("path changed before it could be read")
        return handle.read().decode("utf-8")


def _review_fields(report: str) -> tuple[dict[str, str], set[str], set[str], set[str]]:
    """Read inline fields and the Codex decision and PR snapshot sections."""
    # Only real line endings separate fields; other Unicode breaks stay inside their original line.
    lines = re.split(r"\r?\n", report)
    start = int(lines[0] == "---")
    if start:
        try:
            end = lines.index("---", 1)
        except ValueError:
            raise ValueError("unterminated review header") from None
    else:
        end = next((index for index, line in enumerate(lines) if not line.strip()), len(lines))
    fields: dict[str, str] = {}
    identities: dict[str, set[str]] = {"PR": set(), "Branch": set(), "Link": set()}
    for line in lines[start:end]:
        key, separator, value = line.partition(":")
        if separator:
            value = value.strip(" \t")
            if key in identities:
                identities[key].add(value)
            else:
                fields.setdefault(key, value)

    section = ""
    fence = ""
    for line in lines[end:]:
        marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        if marker:
            fence = marker[1]
            continue
        heading = re.fullmatch(r"#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*", line)
        if heading:
            section = heading[1]
        elif section == "Decision Summary":
            field = re.fullmatch(r"[ \t]*(?:-[ \t]+)?`?(Recommendation|Blocking findings)`?:[ \t]*(.*)", line)
            if field:
                value = field[2].strip(" \t")
                literal = re.fullmatch(r"`([^`]*)`", value)
                fields.setdefault(field[1], literal[1] if literal else value)
        elif section == "PR Snapshot":
            row = re.fullmatch(r"\|[ \t]*PR[ \t]*\|[ \t]*(.*?)[ \t]*\|[ \t]*", line)
            if row:
                link = re.fullmatch(r"\[(#[1-9][0-9]*)[ \t]+.+\]\(([^)\s]+)\)", row[1].strip("`"))
                identities["PR"].add(link[1] if link else "")
                if link:
                    identities["Link"].add(link[2])
    return fields, identities["PR"], identities["Branch"], identities["Link"]


def _match_review_identity(
    prs: set[str], branches: set[str], links: set[str], branch: str, pr: str, pr_url: str
) -> bool | None:
    """Match declared identity, returning None when only the legacy fallback can apply."""
    pr_links = {link for link in links if _REVIEW_PR_URL.fullmatch(link)}
    if not (prs or branches or pr_links):
        return None
    if not pr:
        return bool(branch) and branches == {branch}
    if not prs:
        # GitHub owner and repository names ignore case, so the link compares casefolded like the PR path below.
        folded = {link.casefold() for link in pr_links}
        if not pr_url or pr_url.casefold() not in folded:
            return False
        if {link.casefold() for link in links - {""}} != {pr_url.casefold()}:
            raise ValueError("matching PR Link is accompanied by other links")
        return True
    if prs != {f"#{pr}"}:
        return False
    if not pr_url:
        return not branch or not branches or branches == {branch}
    if not pr_links or links - {""} != pr_links:
        raise ValueError("matching PR number lacks a valid repository-specific Link")
    return all(link.casefold() == pr_url.casefold() for link in pr_links)


def _latest_upstream_review(
    root: Path, branch: str, pr: str, pr_url: str, issues: dict[Path, str]
) -> tuple[int, Path, dict[str, str]] | None:
    """Select the newest readable declared review, else the newest readable branch-mention review."""
    layouts = (
        ("review", "*", "review-report.md"),
        ("review", "*", "*", "review-report.md"),
        ("codex", "review", "*", "review-notes.md"),
    )
    branch_mention = re.compile(rf"(?<![\w./-]){re.escape(branch)}(?![\w/-]|\.[\w./-])") if branch else None
    latest: dict[bool, tuple[int, Path, dict[str, str]]] = {}
    fallback_issues: dict[Path, str] = {}
    identity_matched = False
    for layout in layouts:
        for relative, path, info in _review_paths(root, Path(".reports"), layout, issues):
            try:
                report = _read_review(root, relative, path, info)
                fields, prs, branches, links = _review_fields(report)
                matched = _match_review_identity(prs, branches, links, branch, pr, pr_url)
            except (OSError, ValueError) as exc:
                issues.setdefault(relative, str(exc))
                continue
            if matched is False or (matched is None and (not branch_mention or not branch_mention.search(report))):
                continue
            declared = matched is True
            identity_matched |= declared

            verdict = "Outcome" if relative.name == "review-report.md" else "Recommendation"
            verdict_issues = issues if declared else fallback_issues
            value = fields.get(verdict, "")
            token = value.lstrip("✓⚠✗").lstrip(" \t") if verdict == "Outcome" else value
            if token not in _REVIEW_VERDICTS[verdict]:
                verdict_issues.setdefault(relative, f"matching report lacks a readable {verdict}")
                continue
            if verdict == "Recommendation" and value in {"MAJOR_REVISION", "needs-more-work"}:
                if not fields.get("Blocking findings"):
                    verdict_issues.setdefault(relative, "matching report lacks Blocking findings")
                    continue
            if declared not in latest or info.st_mtime_ns > latest[declared][0]:
                latest[declared] = info.st_mtime_ns, relative, fields
    if identity_matched:
        return latest.get(True)
    issues.update(fallback_issues)
    return latest.get(False)


def _printable(value: object) -> str:
    """Return one printable line of text: whitespace collapsed, anything unprintable escaped."""
    text = " ".join(str(value).split())
    return text if text.isprintable() else ascii(text)


def _review_findings(root: Path, relative: Path) -> list[str]:
    """Return one tab-separated row per finding of the published ``findings.jsonl`` beside a review report.

    Raises:
        ValueError: The file is unreadable, too large or holds a row the audit cannot classify.
    """
    sibling = relative.with_name("findings.jsonl")
    resolved = _resolve_review_path(root, sibling)
    if resolved is None:
        return []
    if resolved[1].st_size > _MAX_FINDINGS_BYTES:
        raise ValueError("file is too large")
    rows: list[str] = []
    seen: set[str] = set()
    for number, line in enumerate(_read_review(root, sibling, *resolved).splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            raise ValueError(f"line {number} is not JSON") from None
        if not isinstance(record, dict):
            raise ValueError(f"line {number} is not an object")
        identifier = _printable(record["id"]) if isinstance(record.get("id"), str) else ""
        severity = str(record.get("severity", "")).strip().lower()
        title = _printable(record["title"]) if isinstance(record.get("title"), str) else ""
        for label, value in (("an id", identifier), ("a title", title)):
            if not value:
                raise ValueError(f"line {number} lacks {label}")
        if severity not in _FINDING_SEVERITIES:
            raise ValueError(f"line {number} has an unknown severity")
        if identifier in seen:
            raise ValueError(f"line {number} repeats the id {identifier!r}")
        seen.add(identifier)
        location = _printable(record["file"]) if isinstance(record.get("file"), str) else ""
        if location and isinstance(record.get("line"), int) and not isinstance(record["line"], bool):
            location = f"{location}:{record['line']}"
        rows.append(f"REVIEW_FINDING={identifier}\t{severity}\t{location or '-'}\t{title[:_MAX_TITLE_CHARS]}")
    return rows


def _print_upstream_review(repo_root: Path, branch: str, pr: str, pr_url: str) -> None:
    """Print the selected review's fields and diagnostics for incomplete evidence."""
    try:
        root = repo_root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("expected a repository directory")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"upstream-review: incomplete ({repo_root.as_posix()!r}: {str(exc)!r})")
        print("REVIEW_FILE=none")
        return

    issues: dict[Path, str] = {}
    selected = _latest_upstream_review(root, branch, pr, pr_url, issues)
    for relative, issue in issues.items():
        print(f"upstream-review: incomplete ({relative.as_posix()!r}: {issue!r})")
    if selected is None:
        print("REVIEW_FILE=none")
        return
    _, relative, values = selected
    path_text = relative.as_posix()
    print(f"REVIEW_FILE={path_text if path_text.isprintable() else ascii(path_text)}")
    fields = (
        {"Outcome": "REVIEW_OUTCOME"}
        if relative.name == "review-report.md"
        else {"Recommendation": "REVIEW_RECOMMENDATION", "Blocking findings": "REVIEW_BLOCKING_FINDINGS"}
    )
    for field, key in fields.items():
        value = values.get(field, "")
        print(f"{key}={value if not value or value.isprintable() else ascii(value)}")
    if relative.name != "review-report.md":
        return
    # An unreadable findings file keeps the verdict row alone and adds no incomplete-evidence stop.
    try:
        rows = _review_findings(root, relative)
    except (OSError, ValueError) as exc:
        print(f"upstream-review-findings: unreadable ({_printable(exc)})")
        return
    print(*rows, sep="\n", end="\n" if rows else "")


def main(argv: list[str] | None = None) -> int:
    """Select the read-only evidence operation and print its result."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo-root", required=True)
    parser.add_argument("--commit", default="")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--symbol")
    mode.add_argument("--discover", action="store_true")
    mode.add_argument("--upstream-review", action="store_true")
    parser.add_argument("--branch", default="")
    parser.add_argument("--pr", default="")
    parser.add_argument("--pr-url", default="")
    args = parser.parse_args(argv)
    if args.upstream_review:
        _print_upstream_review(Path(args.repo_root), args.branch, args.pr, args.pr_url)
        return 0

    prefix = "scheduled-removal-scan" if args.discover else "scheduled-removal"
    git = find_on_path("git")
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", args.commit):
        status = "inconclusive (pinned end commit missing or invalid)"
    elif not args.discover and not all(part.isidentifier() for part in args.symbol.split(".")):
        status = "inconclusive (symbol missing or invalid)"
    elif git is None:
        status = "inconclusive (git not found)"
    else:
        try:
            name = _REMOVAL_KEYWORD if args.discover else normalize("NFKC", args.symbol)
            blobs = _read_pinned_python(git, args.repo_root, args.commit, name)
            if args.discover:
                _print_candidates(blobs)
                return 0
            status = _status(blobs, name)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            # A batch launcher receives one quoted command line, not an indexable argument list.
            operation = "git" if isinstance(exc.cmd, str) else f"git {exc.cmd[4]}"
            reason = "timed out" if isinstance(exc, subprocess.TimeoutExpired) else f"exit {exc.returncode}"
            status = f"inconclusive ({operation} {reason})"
        except (OSError, ValueError) as exc:
            status = f"inconclusive (lookup failed: {str(exc)!a})"
    print(f"{prefix}: {status}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")
    sys.exit(main())
