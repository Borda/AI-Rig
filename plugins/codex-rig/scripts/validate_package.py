#!/usr/bin/env python3
"""Validate Codex Rig's packaged role-card contract and publication payload.

## Purpose

Ensure a generated manifest and shipped files form an installable, safe, internally consistent plugin release. It checks
both the declared roster and the publication payload so local validation catches omissions and accidental private
material before handoff.

## Scope

Checks local payload semantics and publication exclusions; it does not write a manifest, upload artifacts, or publish
remotely. Manifest generation remains the responsibility of ``build_package.py``; this script serves as a release gate
that only reads existing state.

## Usage

Run ``python scripts/validate_package.py`` after ``build_package.py --check`` and before a release handoff. A maintainer
should resolve the named local failure and rerun the gate before treating the package as deliverable.

## Used by

Release/implement gates and package validation acceptance tests invoke this validator. These callers rely on a nonzero
exit status to block a package whose generated or shipped contents do not match the public contract.

## Outputs

Prints a passed validation confirmation after manifest, role, skill, and publication-payload checks all agree. The
message identifies the validated package root, while the subprocess and semantic checks remain visible through their
exit status.

## Failure

Stale manifest, missing required asset, leaked private material, malformed version data, or invalid package semantics
exits non-zero with a local reason. Validation intentionally stops before publication when any one of these checks
cannot establish a safe package boundary.
"""

from __future__ import annotations

import argparse
import json
import re
import runpy
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

# Explicit source loading keeps unverified cached bytecode outside the package trust boundary.
_identity = runpy.run_path(str(Path(__file__).with_name("_package_identity.py")))
verify_package = _identity["verify_package"]

#: Root directory of the codex-rig plugin package, derived from this script's location.
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
#: Path of build_package.py, which is run with --check to confirm generated files are current.
BUILD_SCRIPT = PACKAGE_ROOT / "scripts" / "build_package.py"
#: Seconds the manifest check may run; it hashes every shipped file.
BUILD_CHECK_TIMEOUT_SECONDS = 300
#: Exact set of skill identifiers the package manifest must list.
EXPECTED_SKILLS = {
    "agent-shims",
    "challenge-resolve",
    "assess",
    "audit",
    "calibrate",
    "code-remediate",
    "code-review",
    "implement",
    "investigate",
    "kaggle",
    "manage",
    "optimize",
    "profile",
    "release",
    "research",
    "sync",
}
#: Exact set of role identifiers the package manifest must list.
EXPECTED_ROLES = {
    "challenger",
    "cicd-steward",
    "curator",
    "data-steward",
    "delegation-lead",
    "doc-scribe",
    "linting-expert",
    "oss-shepherd",
    "qa-specialist",
    "scientist",
    "security-auditor",
    "solution-architect",
    "squeezer",
    "sw-engineer",
    "web-explorer",
}
#: Pattern for a user home path (/Users, /home, or a Windows Users directory) that must not ship in the package.
PRIVATE_PATH_PATTERN = re.compile(
    rb"(?:/(?:Users|home)/[^/\\\s]+|(?i:[A-Z]:[\\/]+Users[\\/]+[^/\\\s]+))",
)
#: Byte string that begins a PEM private key block; its presence in a package file fails validation.
PRIVATE_KEY_MARKER = b"BEGIN " + b"PRIVATE KEY"
PRIVATE_KEY_PATTERN = re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----")
TOKEN_PATTERN = re.compile(
    rb"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,}"
    rb"|sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{32,}|AKIA[A-Z0-9]{16})(?![A-Za-z0-9_])"
)


def load_json(path: Path) -> dict[str, Any]:
    """Load one JSON object for semantic validation."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"expected object: {path.relative_to(PACKAGE_ROOT)}")
    return payload


def validate_semantics() -> None:
    """Validate feature boundaries and exact public rosters."""
    manifest = load_json(PACKAGE_ROOT / "package-manifest.json")
    plugin = load_json(PACKAGE_ROOT / ".codex-plugin" / "plugin.json")
    if manifest.get("schema") != 2:
        raise ValueError("package manifest schema mismatch")
    skill_ids = {item["id"] for item in manifest.get("skills", [])}
    role_ids = {item["id"] for item in manifest.get("roles", [])}
    if skill_ids != EXPECTED_SKILLS or role_ids != EXPECTED_ROLES:
        raise ValueError("public roster mismatch")
    if manifest.get("version") != plugin.get("version") or manifest.get("release_profile") != "role-card-injected":
        raise ValueError("plugin identity mismatch")
    if manifest.get("features") != {"manager": True, "hooks": True, "mcp": True, "generated_shims": False}:
        raise ValueError("role-card-injected feature boundary mismatch")
    if plugin.get("mcpServers") != "./.codex-mcp.json":
        raise ValueError("native question provider declaration missing")
    question_config = load_json(PACKAGE_ROOT / ".codex-mcp.json")
    expected_question_config = {
        "mcpServers": {
            "codex-rig-input": {
                "command": "python",
                "cwd": ".",
                "args": ["shared/user_questions_mcp.py", "--stdio"],
                "tool_timeout_sec": 3600,
            }
        }
    }
    if question_config != expected_question_config or not (PACKAGE_ROOT / "shared" / "user_questions_mcp.py").is_file():
        raise ValueError("native question provider payload invalid")
    if (
        not (PACKAGE_ROOT / "hooks" / "hooks.json").is_file()
        or not (PACKAGE_ROOT / "hooks" / "session_start.py").is_file()
    ):
        raise ValueError("declared hook payload is incomplete")
    if (PACKAGE_ROOT / ".mcp.json").exists():
        raise ValueError("undeclared MCP payload present")
    if any((PACKAGE_ROOT / "skills" / name).exists() for name in ("review", "resolve")):
        raise ValueError("retired skill present")


def validate_publication_payload() -> None:
    """Reject machine-local paths and credentials in exact manifest-declared payload files."""
    records = load_json(PACKAGE_ROOT / "package-manifest.json").get("files")
    if not isinstance(records, list):
        raise ValueError("publication manifest files invalid")
    for record in records:
        relative_value = record.get("path") if isinstance(record, dict) else None
        relative = PurePosixPath(relative_value) if isinstance(relative_value, str) else PurePosixPath(".")
        if not relative_value or relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            raise ValueError("publication manifest path invalid")
        path = PACKAGE_ROOT.joinpath(*relative.parts)
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"publication payload missing: {relative.as_posix()}")
        payload = path.read_bytes()
        if (
            PRIVATE_PATH_PATTERN.search(payload)
            or PRIVATE_KEY_MARKER in payload
            or PRIVATE_KEY_PATTERN.search(payload)
            or TOKEN_PATTERN.search(payload)
        ):
            raise ValueError(f"private material in payload: {relative.as_posix()}")


def parse_args() -> argparse.Namespace:
    """Parse package validation arguments."""
    return argparse.ArgumentParser(description=__doc__).parse_args()


def main() -> None:
    """Run deterministic and semantic package validation."""
    parse_args()
    try:
        # launch-ok: the manifest check starts no program of its own, so stopping it leaves nothing behind.
        generated = subprocess.run(  # noqa: S603 - argv list, no shell
            [sys.executable, str(BUILD_SCRIPT), "--check"], check=False, timeout=BUILD_CHECK_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as error:
        print("package-validation-error: build_package.py --check timed out", file=sys.stderr)
        raise SystemExit(2) from error
    if generated.returncode != 0:
        raise SystemExit(generated.returncode)
    try:
        verify_package(PACKAGE_ROOT)
        validate_semantics()
        validate_publication_payload()
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        print(f"package-validation-error: {error}", file=sys.stderr)
        raise SystemExit(2) from error
    print(f"Package validation passed: {PACKAGE_ROOT}")


if __name__ == "__main__":
    main()
