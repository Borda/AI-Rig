#!/usr/bin/env python3
"""parse_audit_json.py — summarize pip-audit JSON output as deps/vulns counts.

Usage:
    pip-audit --format=json | python "${CLAUDE_PLUGIN_ROOT}/bin/parse_audit_json.py"

Reads a pip-audit JSON document from stdin and prints a single-line summary of
the form ``N deps, M vulns``.  With ``--introduced a,b`` (dependency names whose
declaration or lock entry changed inside the release range) the line gains the
scope split ``| new: K [pkgs] | pre-existing: P [pkgs]``.  Dependencies pip-audit could not audit (URL or
local requirements) are left out of ``N`` and listed as ``| skipped: K [pkgs]``.

The module also reads the shipped dependency set from ``pyproject.toml`` for the release CVE scan
(:func:`shipped_extra_groups`, :func:`shipped_requirements`).

Extracted from run_audit_checks.sh inline ``python -c`` block (as noted in the security audit)
to satisfy the project Check 23e policy prohibiting inline ``python -c`` snippets.

Purpose:
    Translate audited dependency evidence into release readiness counts and resolve the shipped dependency scope.

Scope:
    Read pip-audit results and Python project manifests. All reads are local.

Outputs:
    A summary on stdout after the entire audit payload is validated.

Failure:
    0 — on success
    1 — stdin read error, malformed JSON or incomplete audit payload

Used by:
    ``run_audit_checks.py`` for the release dependency CVE row.
"""

from __future__ import annotations

import argparse
import json
import re
import stat
import sys
from pathlib import Path
from typing import Any


def _skipped(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the dependency entries pip-audit reported as not audited (they carry a ``skip_reason``)."""
    return [dep for dep in payload.get("dependencies", []) if dep.get("skip_reason")]


def _skipped_suffix(payload: dict[str, Any]) -> str:
    """Render ``| skipped: K [pkgs]`` for unaudited dependencies, or an empty string when none were skipped.

    Examples:
        >>> _skipped_suffix({"dependencies": [{"name": "local-pkg", "skip_reason": "not on PyPI"}]})
        ' | skipped: 1 [local-pkg]'
        >>> _skipped_suffix({"dependencies": [{"name": "a", "vulns": []}]})
        ''
    """
    skipped = _skipped(payload)
    if not skipped:
        return ""
    return f" | skipped: {len(skipped)} [{', '.join(str(dep.get('name', '?')) for dep in skipped)}]"


def _audited_dependencies(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate the complete payload and return only records with vulnerability results."""
    if not isinstance(payload, dict) or not isinstance(payload.get("dependencies"), list):
        raise ValueError("no dependencies list in payload")
    audited = []
    for index, dep in enumerate(payload["dependencies"], 1):
        if isinstance(dep, dict):
            if "skip_reason" in dep:
                reason = dep["skip_reason"]
                if isinstance(reason, str) and reason.strip():
                    continue
            elif isinstance(dep.get("vulns"), list):
                audited.append(dep)
                continue
        raise ValueError(f"dependency record {index} lacks vulnerability results or skip reason")
    return audited


def summarize(payload: dict[str, Any]) -> str:
    """Render a pip-audit JSON payload as a ``N deps, M vulns`` summary line.

    Args:
        payload: Parsed pip-audit JSON; expects a top-level ``dependencies``
            list, each entry containing a ``vulns`` list. Entries with a ``skip_reason`` were not audited and do
            not count as dependencies.

    Returns:
        Single-line summary string.

    Raises:
        ValueError: A dependency record or the dependency list is incomplete.

    Examples:
        >>> summarize({"dependencies": []})
        '0 deps, 0 vulns'
        >>> summarize({"dependencies": [{"vulns": []}, {"vulns": [{}, {}]}]})
        '2 deps, 2 vulns'
        >>> summarize({"dependencies": [{"vulns": [{}]}]})
        '1 deps, 1 vulns'
        >>> summarize({"dependencies": [{"vulns": []}, {"name": "x", "skip_reason": "not on PyPI"}]})
        '1 deps, 0 vulns'
    """
    deps = _audited_dependencies(payload)
    n_vulns = sum(len(dep["vulns"]) for dep in deps)
    return f"{len(deps)} deps, {n_vulns} vulns"


def _normalize(name: str) -> str:
    """Return the PEP 503 normalized form of a distribution name."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _toml_text(text: str) -> dict[str, Any] | None:
    """Parse TOML held in memory; ``None`` when it is invalid or no TOML reader is importable."""
    try:
        import tomllib
    except ModuleNotFoundError:
        try:
            import tomli as tomllib
        except ModuleNotFoundError:
            return None
    try:
        return tomllib.loads(text)
    except ValueError:
        return None


def _locked_entry(package: dict[str, Any]) -> str:
    """Return one ``uv.lock`` package as comparable text, without the version of the project's own packages."""
    source = package.get("source", {})
    fields = ["name", "source", "dependencies", "optional-dependencies"]
    if "editable" not in source and "virtual" not in source:
        fields.append("version")
    return json.dumps({field: package.get(field) for field in fields}, sort_keys=True)


_REQUIREMENT = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[([^\]]*)\])?\s*(.*)", re.DOTALL)


def _requirement_key(requirement: str) -> str:
    """Return one spelling for requirements that mean the same, whatever their spacing, case, quotes and order.

    Examples:
        >>> _requirement_key("Foo_X [b, A] >= 1, <2 ; python_version < '3.9'")
        'foo-x[a,b]<2,>=1;python_version<"3.9"'
        >>> _requirement_key("foo @ https://example.invalid/foo.whl ; extra == 'x'")
        'foo@https://example.invalid/foo.whl;extra=="x"'
    """
    match = _REQUIREMENT.fullmatch(requirement)
    if match is None:
        return " ".join(requirement.split())
    name, extras, rest = _normalize(match[1]), match[2] or "", match[3]
    if rest.startswith("@"):
        # A URL can hold a semicolon, so only one after a space starts the marker.
        url, _, marker = rest[1:].partition(" ;")
        wanted = f"@{url.strip()}"
    else:
        versions, _, marker = rest.partition(";")
        wanted = ",".join(sorted("".join(one.split()) for one in versions.strip(" ()").split(",") if one.strip()))
    marker = re.sub(r"\s*([<>=!~]+|[()])\s*", r"\1", " ".join(marker.replace("'", '"').split()))
    chosen = ",".join(sorted(_normalize(one.strip()) for one in extras.split(",") if one.strip()))
    return name + (f"[{chosen}]" if chosen else "") + wanted + (f";{marker}" if marker else "")


def dependency_set(
    lock_text: str | None, pyproject_text: str | None
) -> tuple[list[tuple[str, str]], list[str] | None] | None:
    """Return what one set of dependency files declares and locks, or ``None`` when that cannot be read.

    Two releases ship the same dependencies exactly when their results are equal. The project's own version is left
    out, so a version bump alone changes nothing.

    Args:
        lock_text: ``uv.lock`` content, or ``None`` when there is no lock.
        pyproject_text: ``pyproject.toml`` content, or ``None`` when there is no project file.

    Returns:
        Sorted ``(group, requirement)`` pairs that ship (core group ``""``), each requirement in one normalized
        spelling, and sorted lock entries or ``None`` without a lock.

    Examples:
        >>> dependency_set(None, '[project]\\ndependencies = ["foo >= 1"]\\n')
        ([('', 'foo>=1')], None)
        >>> dependency_set(None, None) is None
        True
    """
    try:
        project = _toml_text(pyproject_text)["project"]
        if {"dependencies", "optional-dependencies"}.intersection(project.get("dynamic", [])):
            return None
        groups = [("", project.get("dependencies", []))]
        groups += [
            (_normalize(group), reqs)
            for group, reqs in project.get("optional-dependencies", {}).items()
            if _normalize(group) not in DEV_EXTRAS
        ]
        declared = sorted((group, _requirement_key(req)) for group, reqs in groups for req in reqs)
        if lock_text is None:
            return declared, None
        return declared, sorted(_locked_entry(package) for package in _toml_text(lock_text)["package"])
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def _added_names(before: list[tuple[str, str]], head: list[tuple[str, str]]) -> set[str]:
    """Return the normalized names of the requirements that the head declares and no group of the baseline did.

    Args:
        before: ``(group, requirement)`` pairs of the published baseline, from :func:`dependency_set`.
        head: The same of the release head.

    Examples:
        >>> sorted(_added_names([("", "bar>=1"), ("gpu", "foo>=1")], [("", "bar>=2"), ("all", "foo>=1")]))
        ['bar']
    """
    known = {requirement for _, requirement in before}
    added = (_REQUIREMENT.fullmatch(requirement) for _, requirement in head if requirement not in known)
    return {_normalize(match[1]) for match in added if match}


def _checkout_text(name: str) -> str | None:
    """Return a checkout file the scan reads: ``None`` when absent, empty text when it cannot be read."""
    try:
        return Path(name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        return ""


def summarize_scoped(
    payload: dict[str, Any],
    introduced: set[str],
    *,
    options_changed: bool = False,
    unchanged: bool = False,
    lock_only: bool = False,
) -> str:
    """Render the summary line plus a new-versus-pre-existing vulnerability split.

    A vulnerable package is ``new`` when its normalized name is in ``introduced`` (added or changed inside the
    release range). Unmatched vulnerabilities are pre-existing only when the release changes no dependency, and
    unclassified otherwise or when resolver options changed.

    Args:
        payload: Parsed pip-audit JSON, same shape as for :func:`summarize`.
        introduced: Normalized names of dependencies touched inside the release range.
        options_changed: Whether a changed resolver option leaves unmatched packages unclassified.
        unchanged: Whether the release is proven to change no dependency since its published baseline.
        lock_only: Whether the release is proven to change only ``uv.lock``, which an installation of the published
            package never reads. Every vulnerable package is reported apart then, none as new.

    Returns:
        ``N deps, M vulns | new: K [pkgs] | pre-existing: P [pkgs]``, followed by ``| skipped: K [pkgs]`` when
        pip-audit could not audit some dependencies.

    Raises:
        ValueError: A dependency record or the dependency list is incomplete.

    Examples:
        >>> payload = {"dependencies": [{"name": "Foo_Bar", "vulns": [{}]}, {"name": "baz", "vulns": [{}, {}]}]}
        >>> summarize_scoped(payload, {"foo-bar"}, unchanged=True)
        '2 deps, 3 vulns | new: 1 [Foo_Bar] | pre-existing: 2 [baz]'
        >>> summarize_scoped(payload, {"foo-bar"})
        '2 deps, 3 vulns | new: 1 [Foo_Bar] | pre-existing: 0 [] | unclassified: 2 [baz]'
        >>> summarize_scoped({"dependencies": []}, set())
        '0 deps, 0 vulns | new: 0 [] | pre-existing: 0 []'
        >>> summarize_scoped(payload, {"foo-bar"}, lock_only=True)
        '2 deps, 3 vulns | new: 0 [] | pre-existing: 0 [] | lock-only: 3 [Foo_Bar, baz]'
    """
    summary = summarize(payload)
    new: dict[str, int] = {}
    unmatched: dict[str, int] = {}
    unproven: dict[str, int] = {}
    locked: dict[str, int] = {}
    for dep in payload["dependencies"]:
        if "skip_reason" in dep:
            continue
        count = len(dep["vulns"])
        if not count:
            continue
        name = str(dep.get("name", "?"))
        key = _normalize(name)
        if lock_only and not options_changed:
            locked[name] = count
        elif key in introduced:
            new[name] = count
        elif unchanged and not options_changed:
            unmatched[name] = count
        else:
            unproven[name] = count
    attribution = f"pre-existing: {sum(unmatched.values())} [{', '.join(unmatched)}]"
    if locked:
        attribution += f" | lock-only: {sum(locked.values())} [{', '.join(locked)}]"
    if unproven or options_changed:
        attribution += f" | unclassified: {sum(unproven.values())} [{', '.join(unproven)}]"
    return f"{summary} | new: {sum(new.values())} [{', '.join(new)}] | {attribution}{_skipped_suffix(payload)}"


#: Optional-dependency group names that hold tooling, never shipped behaviour.
DEV_EXTRAS = frozenset({"dev", "test", "tests", "testing", "doc", "docs", "lint", "typing", "bench", "benchmark"})


def _load_toml(path: Path) -> dict[str, Any] | None:
    """Parse a TOML file with ``tomllib`` or the ``tomli`` backport; ``None`` when neither is importable."""
    try:
        import tomllib
    except ModuleNotFoundError:
        try:
            import tomli as tomllib
        except ModuleNotFoundError:
            return None
    with path.open("rb") as fh:
        return tomllib.load(fh)


def _project_table(pyproject: Path) -> dict[str, Any] | None:
    """Return the ``[project]`` table of a ``pyproject.toml``, or ``None`` when it is missing, empty or unreadable."""
    try:
        data = _load_toml(pyproject)
    except (OSError, ValueError):
        return None
    return (data or {}).get("project") or None


def shipped_extra_groups(pyproject: Path) -> list[str] | None:
    """Return the optional-dependency groups the distribution ships, or ``None`` without a readable ``[project]``.

    Groups named in :data:`DEV_EXTRAS` are development tooling and are left out. Callers use ``None`` to decide that
    no shipped dependency set exists to scan.

    Args:
        pyproject: Path to the repository ``pyproject.toml``.

    Returns:
        Sorted group names exactly as spelled in the file, or ``None`` when the file is missing, unparsable, or has no
        ``[project]`` table.

    Examples:
        >>> shipped_extra_groups(Path("/nonexistent/pyproject.toml")) is None
        True
    """
    project = _project_table(pyproject)
    if project is None:
        return None
    return sorted(g for g in project.get("optional-dependencies", {}) if _normalize(g) not in DEV_EXTRAS)


def shipped_requirements(pyproject: Path) -> list[str] | None:
    """Return the requirements the distribution declares to ship, or ``None`` when they cannot be read statically.

    The list holds ``[project].dependencies`` plus the requirements of every optional-dependency group not named in
    :data:`DEV_EXTRAS`. ``None`` means the shipped set is unknowable from the file: no readable ``[project]`` table,
    or ``dependencies`` listed as dynamic (filled in by the build backend). Dynamic extras leave the static core
    available for scanning and are reported separately as a coverage gap.

    Args:
        pyproject: Path to the repository ``pyproject.toml``.

    Returns:
        Requirement strings in file order, or ``None`` when the set cannot be established.

    Examples:
        >>> shipped_requirements(Path("/nonexistent/pyproject.toml")) is None
        True
    """
    project = _project_table(pyproject)
    if project is None or "dependencies" in project.get("dynamic", []):
        return None
    return _declared_requirements(project)


def _declared_requirements(project: dict[str, Any]) -> list[str]:
    """List the core requirements plus those of every optional group that ships."""
    reqs = list(project.get("dependencies", []))
    for group, group_reqs in project.get("optional-dependencies", {}).items():
        if _normalize(group) not in DEV_EXTRAS:
            reqs.extend(group_reqs)
    return reqs


def _read_scan_input() -> dict[str, list[str]]:
    """Resolve shipped extras or requirements from the current repository inside the timed child."""
    pyproject = Path("pyproject.toml")
    try:
        lock = Path("uv.lock").stat()
    except FileNotFoundError:
        requirements = shipped_requirements(pyproject)
        if requirements is None:
            raise ValueError("pyproject.toml dependencies are dynamic or unreadable, so no shipped dependency set")
        return {"requirements": requirements}
    if not stat.S_ISREG(lock.st_mode):
        raise ValueError("uv.lock is not a regular file")
    extras = shipped_extra_groups(pyproject)
    if extras is None:
        raise ValueError("no readable [project] table in pyproject.toml, so no shipped dependency set")
    return {"extras": extras}


def _read_exported_lock(path: Path) -> list[tuple[str, str | None]]:
    """Return the normalized package identities that the exported runtime lock expects."""
    data = _load_toml(path)
    packages = data.get("packages") if data is not None else None
    if not isinstance(packages, list):
        raise ValueError("exported lock has no readable packages list")
    identities: list[tuple[str, str | None]] = []
    for package in packages:
        name, version = package.get("name"), package.get("version")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise ValueError("exported lock contains an invalid package name")
        if version is not None and (not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9.+!_-]+", version)):
            raise ValueError("exported lock contains an invalid package version")
        identities.append((_normalize(name), version))
    return identities


def _missing_locked_packages(payload: dict[str, Any], locked: list[list[str | None]]) -> list[str]:
    """Find exported pins without a matching result or a named skip in the validated payload."""
    audited = set()
    skipped = set()
    for dep in payload["dependencies"]:
        name = dep.get("name")
        if not isinstance(name, str):
            continue
        name = _normalize(name)
        if "skip_reason" in dep:
            skipped.add(name)
        elif isinstance(dep.get("version"), str):
            audited.add((name, dep["version"]))
    return sorted(
        {
            f"{name}=={version}" if version is not None else str(name)
            for name, version in locked
            if name not in skipped and (name, version) not in audited
        }
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point — read JSON from stdin, print summary.

    Args:
        argv: Optional argv override. Ignored except for an explicit ``-h``/``--help``
            (preserves the legacy stdin-only, argv-ignored contract). pip-audit
            JSON arrives via stdin.

    Returns:
        Exit code: 0 on success, 1 on parse error; argparse exits 0 after printing ``-h``/``--help``.

    Examples:
        No doctest — requires stdin; covered by pytest with monkeypatch.
    """
    effective_argv = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(
        prog="parse_audit_json.py",
        description="Summarize pip-audit JSON output (read from stdin) as deps/vulns counts.",
    )
    parser.add_argument(
        "--introduced",
        default=None,
        help="Comma-separated dependency names changed in the release range; adds the new/pre-existing split.",
    )
    internal = parser.add_mutually_exclusive_group()
    internal.add_argument("--scan-input", action="store_true", help=argparse.SUPPRESS)
    internal.add_argument("--exported-lock", type=Path, help=argparse.SUPPRESS)
    internal.add_argument("--report-context", action="store_true", help=argparse.SUPPRESS)
    # Unknown argv stays ignored (legacy stdin-only contract); only the known options are honoured.
    args, _ = parser.parse_known_args(effective_argv)
    if args.scan_input or args.exported_lock is not None:
        try:
            if args.scan_input:
                print(json.dumps(_read_scan_input()))
            else:
                print(json.dumps(_read_exported_lock(args.exported_lock)))
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            print(f"parse_audit_json: {exc}", file=sys.stderr)
            return 1
        return 0
    try:
        context = json.loads(sys.stdin.readline()) if args.report_context else {}
        payload = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        print(f"parse_audit_json: invalid JSON on stdin: {e}", file=sys.stderr)
        return 1
    except (OSError, UnicodeError) as e:
        print(f"parse_audit_json: stdin read error: {e}", file=sys.stderr)
        return 1

    try:
        names = args.introduced.split(",") if args.introduced is not None else context.get("introduced")
        options_changed = context.get("resolver_options_changed", False)
        baseline = context.get("baseline")
        head = context.get("release_head")
        before = dependency_set(baseline.get("lock"), baseline.get("pyproject")) if baseline else None
        after = dependency_set(_checkout_text("uv.lock"), _checkout_text("pyproject.toml")) if before else None
        # Coverage still matters when there is no baseline or no vulnerability to classify.
        checkout = _project_table(Path("pyproject.toml")) if args.report_context and after is None else None
        dynamic = checkout.get("dynamic") if isinstance(checkout, dict) else None
        pinned = dependency_set(head.get("lock"), head.get("pyproject")) if before and head else None
        compared = before is not None and after is not None and pinned is not None
        # The scan reads the checkout, the release ships the pinned head: both must match the published baseline.
        same_files = compared and context.get("other_manifests_changed") is False
        unchanged = same_files and before == after == pinned
        # An unreadable lock leaves no set to compare, so a lock that differs here was added, changed or removed.
        lock_only = same_files and before[0] == after[0] == pinned[0] and not unchanged
        uncompared = False
        if names is not None:
            declared: set[str] = set()
            if before is not None and pinned is not None:
                # Both declarations are known, so changed lines count only for the files they do not cover.
                declared = _added_names(before[0], pinned[0])
                names = context.get("introduced_elsewhere", names)
            introduced = declared | {_normalize(name) for name in names if name.strip()}
            summary = summarize_scoped(
                payload, introduced, options_changed=options_changed, unchanged=unchanged, lock_only=lock_only
            )
            uncompared = not compared and any(
                dep.get("vulns") and _normalize(str(dep.get("name", "?"))) not in introduced
                for dep in payload["dependencies"]
            )
        else:
            summary = summarize(payload) + _skipped_suffix(payload)
        if context.get("require_dependencies") and not payload["dependencies"]:
            raise ValueError("pip-audit returned no dependency records for the selected requirements")
        missing = _missing_locked_packages(payload, context.get("locked") or [])
    except (AttributeError, TypeError, ValueError) as exc:
        print(f"parse_audit_json: {exc}", file=sys.stderr)
        return 1
    if options_changed:
        print("scan-partial: resolver options changed in requirements files")
    if isinstance(dynamic, list) and "optional-dependencies" in dynamic:
        print("scan-partial: dynamic extras (optional-dependencies) not scanned")
    if args.report_context and uncompared:
        print("scan-partial: baseline dependency set unavailable")
    if missing:
        sample = ", ".join(missing[:10])
        extra = f" and {len(missing) - 10} more" if len(missing) > 10 else ""
        print(f"scan-partial: pip-audit returned no record for {sample}{extra}")
    print(summary)
    return 0


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8", errors="strict")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.exit(main())
