"""Diagnose locally installed bridge command compatibility.

Purpose: Check that the installed Codex and Claude command help surfaces still contain every bridge flag required by the
portable supervisor and bind the doctor to one complete installed Bridge payload. Scope: The normal mode reads the
plugin's pinned baseline and manifests, hashes required runtime/setup files, invokes only ``--help``, and emits one JSON
object describing missing commands, flags, or payload members. The optional live mode is an explicit operator probe that
sends a minimal structured request through the shared bridge core; it is never enabled by default. Usage: Run
``bridge_diagnose.py --direction both --workspace .`` for the free static check or add ``--live`` after obtaining
authority for a paid authenticated request. Outputs: The command prints one JSON object and appends static or live
findings to the workspace-local health log only when a full bridge request is performed. Failure: Missing executables,
nonzero help commands, malformed baselines, and missing required tokens are reported as findings rather than raising
tracebacks. Used by: The bridge setup skill and maintainers debugging a host CLI upgrade. The module has no network side
effect itself unless the caller explicitly opts into live mode, and it uses standard-library subprocess handling
throughout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import uuid
from collections import deque
from pathlib import Path
from typing import IO, Any, TypedDict

# Keep sibling imports valid when repository-wide doctest collection imports this
# file without launching it as a script from its installed ``bin`` directory.
#: This script's own directory, put on sys.path so sibling modules import even when the file is not run directly.
_BIN_DIRECTORY = str(Path(__file__).resolve().parent)
if _BIN_DIRECTORY not in sys.path:
    sys.path.insert(0, _BIN_DIRECTORY)

from bridge_call import (  # noqa: E402
    DEFAULT_EFFORT,
    DEFAULT_MODEL,
    DEFAULT_TIMEOUTS,
    BridgePaths,
    Request,
    _is_link_or_reparse_point,
    _resolved_command,
    run_request,
)


class PayloadIdentity(TypedDict):
    """Identity and completeness of the installed Bridge runtime closure."""

    name: str
    version: str
    complete: bool
    fingerprint: str | None
    missing: list[str]


class _StaticResultBase(TypedDict):
    """Fields every static help-surface finding carries."""

    target: str
    mode: str
    ok: bool
    missing: list[str]


class StaticResult(_StaticResultBase, total=False):
    """One host's static help-surface finding.

    The two branches emit different shapes on purpose: a finished probe reports ``returncode`` and a probe that never
    ran reports ``error``. Neither key is padded into the other branch, because the omission is the evidence that the
    command did or did not run.
    """

    error: str
    returncode: int


class LiveResult(TypedDict):
    """One host's live probe finding, carrying the complete bridge envelope it produced."""

    target: str
    mode: str
    ok: bool
    status: str
    result: dict[str, Any]


class DiagnoseResult(TypedDict):
    """The single JSON object the doctor writes to stdout."""

    direction: str
    live: bool
    ok: bool
    findings: list[dict[str, Any]]
    payload: PayloadIdentity
    health: dict[str, Any]


def diagnose(direction: str, workspace: Path, live: bool) -> DiagnoseResult:
    """Run static help checks and optionally one bounded live request per host.

    Payload completeness is checked before the baseline loads: a truncated
    install may be missing the baseline file itself, and that case must still
    produce a structured result naming the missing payload members instead of
    a bare error object.
    """
    targets = ("codex", "claude") if direction == "both" else (direction,)
    payload = _installed_payload_identity()
    if not payload["complete"]:
        return {
            "direction": direction,
            "live": live,
            "ok": False,
            "findings": [],
            "payload": payload,
            "health": _health_summary(workspace),
        }
    baseline = _load_baseline()
    findings = [_static_result(target, baseline[target]) for target in targets]
    if live:
        findings.extend(_live_result(target, workspace) for target in targets)
    return {
        "direction": direction,
        "live": live,
        "ok": payload["complete"] and all(item["ok"] for item in findings),
        "findings": findings,
        "payload": payload,
        "health": _health_summary(workspace),
    }


#: Relative paths whose presence and contents define the installed runtime closure hashed into the payload fingerprint.
PAYLOAD_FILES = (
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    ".codex-mcp.json",
    "bin/_path_executable.py",
    "bin/bridge_call.py",
    "bin/bridge_consent.py",
    "bin/bridge_diagnose.py",
    "bin/bridge_mcp.py",
    "bin/bridge_setup.py",
    "bin/bridge_split.py",
    "bin/bridge_task_path.py",
    "bin/bridge_usage.py",
    "bin/python",
    "bin/python.cmd",
    "bin/user_questions_mcp.py",
    "rules/cli-baseline.json",
    "rules/claude-transfer-policy.txt",
    "rules/claude-transfer-policy-v1.txt",
    "rules/provider-consent.md",
    "schemas/envelope.schema.json",
    "schemas/harness-envelope.schema.json",
    "schemas/mcp-tools.schema.json",
    "schemas/setup-result.schema.json",
)


def _installed_payload_identity() -> PayloadIdentity:
    """Return a sanitized identity and digest for the installed runtime closure."""
    root = Path(__file__).resolve().parents[1]
    missing = [relative for relative in PAYLOAD_FILES if not _regular_payload_file(root / relative)]
    if missing:
        return _incomplete_payload(missing)
    try:
        claude = json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        codex = json.loads((root / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return _incomplete_payload(["valid host manifests"])
    version = claude.get("version") if isinstance(claude, dict) else None
    if (
        not isinstance(codex, dict)
        or claude.get("name") != "bridge"
        or codex.get("name") != "bridge"
        or not isinstance(version, str)
        or codex.get("version") != version
    ):
        return _incomplete_payload(["matching host manifest identity"])
    digest = hashlib.sha256()
    for relative in PAYLOAD_FILES:
        normalized = Path(relative).as_posix().encode("utf-8")
        digest.update(len(normalized).to_bytes(4, "big"))
        digest.update(normalized)
        digest.update((root / relative).read_bytes())
    return {"name": "bridge", "version": version, "complete": True, "fingerprint": digest.hexdigest(), "missing": []}


def _incomplete_payload(missing: list[str]) -> PayloadIdentity:
    """Describe an installation that cannot be identified, naming what it lacks."""
    return {"name": "bridge", "version": "unknown", "complete": False, "fingerprint": None, "missing": missing}


def _regular_payload_file(path: Path) -> bool:
    """Accept only regular, non-symlink payload members."""
    return path.is_file() and not path.is_symlink()


#: Number of trailing health.jsonl lines read when summarizing faults, bounding work on an unrotated log.
MAX_HEALTH_LINES = 5_000


def _open_health_log(path: Path) -> IO[str] | None:
    """Open the workspace health log for reading only when it is a regular single-link file, else ``None``.

    The log's name is predictable, so the workspace can plant a symlink, hard link or FIFO there: following it would
    fold another file's content into the summary, and a FIFO would stall the diagnosis. The leaf is checked with
    ``lstat``, opened without following a final symlink where the platform has ``O_NOFOLLOW``, and the opened descriptor
    must still be a regular file with one link, the same shape the bridge accepts when appending to it. Undecodable
    bytes are replaced so a damaged line is skipped like any other unparsable record.
    """
    try:
        metadata = path.lstat()
    except OSError:
        return None
    if _is_link_or_reparse_point(metadata) or not stat.S_ISREG(metadata.st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        opened = os.fstat(descriptor)
        if stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1:
            return os.fdopen(descriptor, encoding="utf-8", errors="replace")
    except OSError:
        pass
    os.close(descriptor)
    return None


def _health_summary(workspace: Path) -> dict[str, Any]:
    """Summarize retained outcome counts, recent faults, and grouped reported cost.

    The log grows one line per bridge call and is never rotated by the bridge, so the summary reads a bounded tail
    rather than the complete history.
    """
    path = BridgePaths(workspace).root / "health.jsonl"
    fault_counts: dict[str, int] = {}
    latest_fault: dict[str, float] = {}
    cost_rollup: dict[str, float] = {}
    stream = _open_health_log(path)
    if stream is None:
        return {"fault_counts": fault_counts, "latest_fault": latest_fault, "cost_rollup": cost_rollup}
    with stream:
        lines = deque(stream, maxlen=MAX_HEALTH_LINES)
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        status = record.get("status")
        if status in {"blocked", "timeout", "refused"}:
            fault_counts[status] = fault_counts.get(status, 0) + 1
            timestamp = record.get("ts")
            if isinstance(timestamp, (int, float)):
                latest_fault[status] = max(latest_fault.get(status, float(timestamp)), float(timestamp))
        cost = record.get("cost")
        if isinstance(cost, (int, float)):
            key = "/".join(str(record.get(field, "unknown")) for field in ("direction", "verb", "model"))
            cost_rollup[key] = cost_rollup.get(key, 0.0) + float(cost)
    return {"fault_counts": fault_counts, "latest_fault": latest_fault, "cost_rollup": cost_rollup}


def _load_baseline() -> dict[str, dict[str, list[str]]]:
    """Load the installed plugin baseline without depending on the current directory."""
    path = Path(__file__).resolve().parents[1] / "rules" / "cli-baseline.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) != {"codex", "claude"}:
        raise ValueError("invalid CLI baseline")
    for target, entry in value.items():
        if not isinstance(entry, dict) or set(entry) != {"required"}:
            raise ValueError(f"invalid CLI baseline entry for {target}")
        required = entry["required"]
        if (
            not isinstance(required, list)
            or not required
            or not all(isinstance(token, str) and token for token in required)
        ):
            raise ValueError(f"invalid CLI baseline required tokens for {target}")
    return value


def _static_result(target: str, baseline: dict[str, list[str]]) -> StaticResult:
    """Check one host's required help tokens without starting an agent request."""
    executable = "codex" if target == "codex" else "claude"
    command = [executable, "exec", "--help"] if target == "codex" else [executable, "--help"]
    try:
        # launch-ok: the resolved host's static help probe has a 60-second limit.
        result = subprocess.run(  # noqa: S603 - argv list, no shell
            _resolved_command(command),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {
            "target": target,
            "mode": "static",
            "ok": False,
            "missing": list(baseline["required"]),
            "error": str(error),
        }
    text = result.stdout + "\n" + result.stderr
    missing = [token for token in baseline["required"] if not _token_present(token, text)]
    return {
        "target": target,
        "mode": "static",
        "ok": result.returncode == 0 and not missing,
        "missing": missing,
        "returncode": result.returncode,
    }


def _token_present(token: str, text: str) -> bool:
    """Match a required command or flag on a word boundary, not as a substring.

    A bare substring scan would keep reporting ``exec`` present inside ``execute`` long after the real subcommand
    disappeared from the help text.
    """
    return re.search(rf"(?<![\w-]){re.escape(token)}(?![\w-])", text) is not None


def _live_result(target: str, workspace: Path) -> LiveResult:
    """Run the smallest explicit paid probe only after the caller passed ``--live``."""
    direction = "claude_to_codex" if target == "codex" else "codex_to_claude"
    request = Request(
        "advise",
        "Return a JSON result that reports completion.",
        DEFAULT_MODEL,
        DEFAULT_EFFORT,
        DEFAULT_TIMEOUTS["advise"],
        0,
        f"diagnostic-{uuid.uuid4()}",
        workspace.resolve(),
        direction,
    )
    result = run_request(request, host=target)
    return {
        "target": target,
        "mode": "live",
        "ok": result["status"] in {"complete", "partial"},
        "status": result["status"],
        "result": result,
    }


def main(argv: list[str] | None = None) -> int:
    """Parse the stable diagnostics CLI and emit exactly one JSON object."""
    parser = argparse.ArgumentParser(description="Check bridge host command compatibility.")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--direction", choices=("codex", "claude", "both"), default="both")
    parser.add_argument("--workspace", default=".")
    args = parser.parse_args(argv)
    try:
        output = diagnose(args.direction, Path(args.workspace), args.live)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        output = {"ok": False, "error": str(error)}
    sys.stdout.write(json.dumps(output, sort_keys=True) + "\n")
    return 0 if output.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
