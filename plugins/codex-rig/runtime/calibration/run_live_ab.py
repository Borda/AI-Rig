#!/usr/bin/env python3
"""Run explicitly authorized paired live-model calibration campaigns.

## Purpose

gather comparable live observations for supported model routes while recording inputs, usage, cost normalization, and
gate outcomes. Each campaign pairs baseline and candidate executions against the same task contract so route comparisons
remain attributable to the selected model and effort settings.

## Scope

performs the opt-in paid model execution and isolated workspace setup; static calibration remains in ``run.py``. It
snapshots the role instructions and calibration inputs used by the campaign, then delegates response execution without
changing plugin source files.

## Usage

invoke its documented CLI only after explicit authorization for a live campaign and inspect the emitted campaign
artifact. Provide the required case, task, route-policy, and output paths, and select routes or campaign counts only
within the acceptance policy.

## Used by

maintainers performing live route calibration; never by ordinary skill execution or package installation. The resulting
observations are later consumed by ``score_behavioral.py`` and the static calibration checks when live evidence is
available.

## Outputs

creates an isolated campaign directory with input snapshots, model observations, token/cost data, and gate results for
later scoring. Campaign files retain enough prompt, task-contract, pairing, latency, and usage metadata to reproduce
scoring without rerunning paid calls.

## Failure

missing explicit subscription authorization, invalid response shape, command timeout, or a failed gate stops that
campaign with preserved diagnostics. The runner refuses CI and API-key execution paths, and operational failures remain
recorded as campaign evidence rather than being converted into successful observations.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

# A source file cannot contain a bytecode cache directory.
# Only a test run names a cache directory; bytecode beside the source is never read either way.
sys.pycache_prefix = (not sys.flags.ignore_environment and os.environ.get("CODEX_RIG_PYCACHE_DIR")) or str(
    Path(__file__).resolve()
)


if str(Path(__file__).resolve().parents[2] / "shared") not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "shared"))
from _path_executable import program_command, run_bounded, system_program  # noqa: E402
from live_contract import (  # noqa: E402
    Layout,
    build_prompt,
    candidate_findings,
    prompt_sha256,
    role_context,
    task_contract_sha256,
)

#: Label of the normalized token-cost formula, recorded with each live record's estimated cost.
PRICING_REF = "normalized-token-v1:uncached+0.1*cached+4*output"
MAX_OUTPUT_BYTES = 4 * 1024 * 1024


class BoundedProcessResult(NamedTuple):
    """Captured output, exit status, and wall time of one bounded subprocess run.

    ``exit_code`` is ``124`` when the process exceeded its timeout and was terminated, matching the convention the
    campaign observations record for timed-out calls.
    """

    stdout: str
    stderr: str
    exit_code: int
    elapsed_ms: int


def _context_root(layout: str, project_root: Path) -> Path:
    """Return the root containing canonical role instructions for a layout."""
    if layout == "plugin":
        return Path(__file__).resolve().parents[2]
    return project_root.resolve()


def _read_json(path: Path) -> dict[str, Any]:
    """Read one JSON object from a file."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"expected JSON object: {path}")
    return payload


def _validate_path_component(value: str) -> None:
    """Require a portable single-component route, role, or workspace label."""
    if not isinstance(value, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value) is None:
        raise ValueError(f"invalid path component: {value!r}")


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write one stable, human-readable JSON snapshot."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _write_input_snapshot(
    out_dir: Path,
    cases_payload: dict[str, Any],
    tasks_payload: dict[str, Any],
    policy_payload: dict[str, Any],
    root: Path,
    roles: set[str],
    layout: str = "source",
) -> Path:
    """Persist the exact scoring inputs before a paid campaign begins.

    The returned root contains the global and registered role instructions used to build every prompt. Scoring against
    this snapshot remains reproducible even when the project files change during a long-running campaign.
    """
    for role in roles:
        _validate_path_component(role)
    inputs_dir = out_dir / "inputs"
    if inputs_dir.exists():
        raise FileExistsError(f"calibration input snapshot already exists: {inputs_dir}")

    snapshot_root = inputs_dir / "root"
    if layout == "plugin":
        for role in sorted(roles):
            source = root / "roles" / role / "ROLE.md"
            destination = snapshot_root / "roles" / role / "ROLE.md"
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        snapshot_codex = snapshot_root / ".codex"
        snapshot_agents = snapshot_codex / "agents"
        snapshot_agents.mkdir(parents=True)
        (snapshot_codex / "AGENTS.md").write_text(
            (root / ".codex" / "AGENTS.md").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        for role in sorted(roles):
            source = root / ".codex" / "agents" / f"{role}.toml"
            (snapshot_agents / source.name).write_text(source.read_text(encoding="utf-8"), encoding="utf-8")

    _write_json(inputs_dir / "behavioral-cases.json", cases_payload)
    _write_json(inputs_dir / "live-ab-tasks.json", tasks_payload)
    _write_json(inputs_dir / "live-route-policy.json", policy_payload)
    _write_json(
        inputs_dir / "manifest.json",
        {
            "schema_version": 1,
            "layout": layout,
            "roles": sorted(roles),
            "score_inputs": {
                "cases": "inputs/behavioral-cases.json",
                "root": "inputs/root",
                "route_policy": "inputs/live-route-policy.json",
                "tasks": "inputs/live-ab-tasks.json",
            },
        },
    )
    for role in roles:
        role_context(snapshot_root, role, layout)
    return snapshot_root


def _response_schema() -> dict[str, Any]:
    """Return the strict response schema used for every paired model call."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["reported_findings", "confidence"],
        "properties": {
            "reported_findings": {"type": "array", "items": {"type": "string"}},
            "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        },
    }


def _validate_response(response: dict[str, Any]) -> None:
    """Validate constraints unsupported by the API response-schema subset."""
    findings = response.get("reported_findings")
    confidence = response.get("confidence")
    if not isinstance(findings, list) or not all(isinstance(item, str) for item in findings):
        raise ValueError("live-response-findings-invalid")
    if len(findings) != len(set(findings)):
        raise ValueError("live-response-findings-duplicate")
    if not isinstance(confidence, int | float) or not 0.0 <= float(confidence) <= 1.0:
        raise ValueError("live-response-confidence-invalid")


def _prepare_workspace(out_dir: Path, label: str, fixture_files: dict[str, str]) -> Path:
    """Create one isolated fixture workspace without accepting path traversal."""
    _validate_path_component(label)
    workspace = (out_dir / "workspaces" / label).resolve()
    workspace_root = (out_dir / "workspaces").resolve()
    if workspace.exists():
        raise FileExistsError(f"calibration workspace already exists: {workspace}")
    workspace.mkdir(parents=True)
    for relative, content in fixture_files.items():
        if not isinstance(relative, str) or not isinstance(content, str):
            raise ValueError("fixture_files must map string paths to string contents")
        destination = (workspace / relative).resolve()
        if not destination.is_relative_to(workspace_root) or not destination.is_relative_to(workspace):
            raise ValueError(f"fixture path escapes workspace: {relative!r}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")
    return workspace


def _find_usage(value: Any) -> list[dict[str, int]]:
    """Recursively collect token-usage objects from Codex JSON events."""
    found: list[dict[str, int]] = []
    if isinstance(value, dict):
        if "input_tokens" in value and "output_tokens" in value:
            found.append(
                {
                    "input_tokens": int(value.get("input_tokens", 0)),
                    "cached_input_tokens": int(value.get("cached_input_tokens", 0)),
                    "output_tokens": int(value.get("output_tokens", 0)),
                }
            )
        for child in value.values():
            found.extend(_find_usage(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_find_usage(child))
    return found


def _usage_from_jsonl(stdout: str) -> dict[str, int]:
    """Extract the last cumulative token usage from Codex JSONL output."""
    usages: list[dict[str, int]] = []
    for line in stdout.splitlines():
        if line.strip():
            usages.extend(_find_usage(json.loads(line)))
    if not usages:
        raise ValueError("codex-exec-token-usage-missing")
    return max(usages, key=lambda item: item["input_tokens"] + item["output_tokens"])


def _cost_units(usage: dict[str, int]) -> float:
    """Compute the conservative normalized token-cost proxy."""
    uncached = max(usage["input_tokens"] - usage["cached_input_tokens"], 0)
    return round(uncached + 0.1 * usage["cached_input_tokens"] + 4.0 * usage["output_tokens"], 3)


def _require_local_subscription_run() -> None:
    """Fail unless paid execution is local and uses ChatGPT subscription auth."""
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        raise SystemExit("live-paid-run-disabled-in-ci")
    if os.environ.get("OPENAI_API_KEY") or os.environ.get("CODEX_API_KEY"):
        raise SystemExit("live-paid-run-api-key-auth-disallowed")
    try:
        status = run_bounded(program_command("codex", ["login", "status"]), timeout=10)
    except subprocess.TimeoutExpired as error:
        raise SystemExit("live-paid-run-login-status-timeout") from error
    output = (status.stdout + b"\n" + status.stderr).decode("utf-8", "replace")
    if status.returncode != 0 or "Logged in using ChatGPT" not in output:
        raise SystemExit("live-paid-run-requires-chatgpt-subscription-login")


def _signal_process_tree(process: subprocess.Popen[str], force: bool) -> str | None:
    """Signal the owned tree and return a diagnostic when descendant cleanup is unproven."""
    try:
        if sys.platform != "win32":
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
            return None
        if force:
            process.kill()
            return "process-tree cleanup unproven: forced parent-only fallback"
        taskkill = system_program("taskkill.exe")
        if not taskkill:
            return "process-tree cleanup unproven: taskkill unavailable"
        cleanup = run_bounded(program_command(taskkill, ["/PID", str(process.pid), "/T", "/F"]), timeout=30)
        if cleanup.returncode != 0:
            return f"process-tree cleanup unproven: taskkill exited {cleanup.returncode}"
    except ProcessLookupError:
        return None
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"process-tree cleanup unproven: {error}"
    return None


def _terminate_process_group(
    process: subprocess.Popen[str],
    timeout_seconds: int,
    initial_timeout: subprocess.TimeoutExpired,
    reason: str | None = None,
) -> tuple[str, str]:
    """Attempt bounded process-tree cleanup while preserving timeout output and cleanup failures.

    Windows uses taskkill's tree operation; POSIX sends SIGTERM then SIGKILL to the owned group. Two bounded drain
    attempts preserve cumulative output. If tree cleanup or pipe draining fails, stderr explicitly records the unproven
    cleanup instead of blocking indefinitely or implying descendants were terminated.
    """
    notes = [reason or f"timeout after {timeout_seconds} seconds"]
    stdout, stderr = initial_timeout.output, initial_timeout.stderr
    for force in (False, True):
        cleanup_note = _signal_process_tree(process, force)
        if cleanup_note:
            notes.append(cleanup_note)
        try:
            # launch-ok: bounded drain during tree cleanup, reader threads own the pipes.
            stdout, stderr = process.communicate(timeout=2)
            break
        except subprocess.TimeoutExpired as error:
            stdout = error.output if error.output is not None else stdout
            stderr = error.stderr if error.stderr is not None else stderr
    else:
        # Windows reader threads can hold pipe locks; closing those streams could defeat the drain timeout.
        notes.append("output drain incomplete; process-tree cleanup unproven")
    stdout = stdout.decode(errors="replace") if isinstance(stdout, bytes) else stdout
    stderr = stderr.decode(errors="replace") if isinstance(stderr, bytes) else stderr
    return stdout or "", f"{stderr or ''}\n" + "\n".join(notes) + "\n"


def _capture_output(stream: BinaryIO, name: str, captured: dict[str, str], exceeded: threading.Event) -> None:
    """Stream one pipe to a capped temporary file before decoding its bounded contents."""
    with tempfile.TemporaryFile() as output:
        try:
            with stream:
                while chunk := stream.read(65536):
                    remaining = MAX_OUTPUT_BYTES - output.tell()
                    output.write(chunk[:remaining])
                    if len(chunk) > remaining:
                        exceeded.set()
                        break
        except OSError as error:
            captured[f"{name}-error"] = f"output capture failed: {error}"
            exceeded.set()
        output.seek(0)
        captured[name] = output.read().decode("utf-8", errors="replace")


def _wait_for_process(
    process: subprocess.Popen, readers: list[threading.Thread], exceeded: threading.Event, deadline: float
) -> str | None:
    """Wait for the process and its pipes within the same output and wall-clock budgets."""
    while process.poll() is None or any(reader.is_alive() for reader in readers):
        if exceeded.wait(0.05):
            return "output limit exceeded"
        if time.monotonic() >= deadline:
            return "timeout"
    return "output limit exceeded" if exceeded.is_set() else None


def _finish_capture(process: subprocess.Popen, readers: list[threading.Thread]) -> str:
    """Bound pipe draining even when descendants retain handles after their parent exits."""
    for reader in readers:
        reader.join(timeout=2)
    notes: list[str] = []
    for force in (False, True):
        if not any(reader.is_alive() for reader in readers):
            return "\n".join(notes)
        note = _signal_process_tree(process, force)
        if note:
            notes.append(note)
        for reader in readers:
            reader.join(timeout=2)
    notes.append("output drain incomplete; process-tree cleanup unproven")
    return "\n".join(notes)


def _run_bounded_process(
    argv: list[str],
    cwd: Path | None,
    timeout_seconds: int,
    stdin: int | None = None,
    env: dict[str, str] | None = None,
) -> BoundedProcessResult:
    """Run one child process with a hard timeout and capped disk-backed output capture.

    The child starts in its own session. Timeout cleanup targets its POSIX process group or Windows process tree,
    with bounded escalation and pipe draining. A timed-out run reports exit code 124, preserves captured output,
    and records any unproven cleanup in ``stderr``. Exceeding four MiB on either output stream fails with exit 125;
    revisit this ceiling only when a real calibration response is truncated at that limit.

    Args:
        argv: Executable and arguments to run; never passed through a shell.
        cwd: Working directory for the child, or ``None`` to inherit the runner's own.
        timeout_seconds: Wall-clock budget before the escalating termination sequence starts.
        stdin: Standard-input disposition, e.g. ``subprocess.DEVNULL``; ``None`` inherits the runner's stdin.
        env: Explicit environment for untrusted gates; ``None`` inherits the model runner's authentication.
    """
    started = time.monotonic()
    # launch-ok: enforce the live output ceiling and terminate the process group on excess.
    process = subprocess.Popen(  # noqa: S603 - argv list, no shell
        program_command(argv[0], argv[1:]),
        cwd=cwd,
        stdin=stdin,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    captured: dict[str, str] = {}
    exceeded = threading.Event()
    readers = [
        threading.Thread(target=_capture_output, args=(stream, name, captured, exceeded), daemon=True)
        for stream, name in ((process.stdout, "stdout"), (process.stderr, "stderr"))
    ]
    for reader in readers:
        reader.start()
    # Reader threads own the pipes; communicate must only wait during process-tree cleanup.
    process.stdout = process.stderr = None
    reason = _wait_for_process(process, readers, exceeded, started + timeout_seconds)
    notes = ""
    if reason:
        _, notes = _terminate_process_group(
            process,
            timeout_seconds,
            subprocess.TimeoutExpired(argv, timeout_seconds),
            reason=None if reason == "timeout" else reason,
        )
    cleanup = _finish_capture(process, readers)
    exit_code = 124 if reason == "timeout" else 125 if exceeded.is_set() or cleanup else process.returncode
    if exceeded.is_set() and "output limit exceeded" not in notes:
        notes += "\noutput limit exceeded\n"
    stdout = captured.get("stdout", "")
    stderr = captured.get("stderr", "") + notes + cleanup
    stderr += "\n".join(value for key, value in captured.items() if key.endswith("-error"))
    elapsed_ms = round((time.monotonic() - started) * 1000)
    return BoundedProcessResult(stdout or "", stderr or "", exit_code, elapsed_ms)


class ModelCallRequest(NamedTuple):
    """Everything one paid model call needs, bundled so the campaign loop passes a single value.

    ``work_dir`` is the directory the model is pointed at through ``--cd``; the process itself keeps the runner's own
    working directory.
    """

    work_dir: Path
    out_dir: Path
    label: str
    timeout_seconds: int
    prompt: str
    model: str
    effort: str
    sandbox: str


def _run_model(request: ModelCallRequest) -> tuple[dict[str, Any], dict[str, int], int, int]:
    """Execute one isolated Codex call and return response, usage, latency, and exit code."""
    last_message = request.out_dir / f"{request.label}.response.json"
    events = request.out_dir / f"{request.label}.events.jsonl"
    stderr_path = request.out_dir / f"{request.label}.stderr.txt"
    schema_path = request.out_dir / "response-schema.json"
    call = _run_bounded_process(
        [
            "codex",
            "exec",
            "--ephemeral",
            "--json",
            "--skip-git-repo-check",
            "--sandbox",
            request.sandbox,
            "--cd",
            str(request.work_dir),
            "--model",
            request.model,
            "--config",
            f'model_reasoning_effort="{request.effort}"',
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(last_message),
            request.prompt,
        ],
        None,
        request.timeout_seconds,
        stdin=subprocess.DEVNULL,
    )
    stdout, stderr, exit_code, latency_ms = call
    events.write_text(stdout, encoding="utf-8")
    stderr_path.write_text(stderr, encoding="utf-8")
    response: dict[str, Any] = {}
    if exit_code == 0:
        try:
            response = _read_json(last_message) if last_message.exists() else {}
            _validate_response(response)
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            stderr_path.write_text(f"{stderr}\n{exc}\n", encoding="utf-8")
            exit_code = 1
            response = {}
    usage = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}
    if stdout.strip():
        try:
            usage = _usage_from_jsonl(stdout)
        except (ValueError, TypeError, RecursionError) as exc:
            stderr_path.write_text(f"{stderr}\n{exc}\n", encoding="utf-8")
            exit_code = exit_code or 1
    return response, usage, latency_ms, exit_code


class GateRunRequest(NamedTuple):
    """Everything one argv-only executable gate run needs, bundled as a single value."""

    work_dir: Path
    out_dir: Path
    label: str
    timeout_seconds: int
    command: str


def _run_gate(request: GateRunRequest) -> int:
    """Run one argv-only executable gate and persist its output."""
    argv = shlex.split(request.command)
    if not argv:
        raise ValueError("tool-use task needs a non-empty gate_command")
    with tempfile.TemporaryDirectory(prefix="calibration-gate-home-") as login_home:
        env = {
            key: os.environ[key]
            for key in ("PATH", "SystemRoot", "SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP")
            if key in os.environ
        }
        env.update(HOME=login_home, USERPROFILE=login_home, CODEX_HOME=login_home)
        gate = _run_bounded_process(argv, request.work_dir, request.timeout_seconds, stdin=subprocess.DEVNULL, env=env)
    (request.out_dir / f"{request.label}.gate.txt").write_text(
        f"command={argv!r}\nexit_code={gate.exit_code}\nelapsed_ms={gate.elapsed_ms}\n\n"
        f"stdout:\n{gate.stdout}\n\nstderr:\n{gate.stderr}",
        encoding="utf-8",
    )
    return gate.exit_code


def _observation(
    *,
    case: dict[str, Any],
    route_id: str,
    role: str,
    task_type: str,
    task_contract_sha: str,
    campaign_id: str,
    pair_id: str,
    pair_role: str,
    model: str,
    effort: str,
    prompt: str,
    response: dict[str, Any],
    usage: dict[str, int],
    latency_ms: int,
    exit_code: int,
    evidence_scope: str,
    gate_exit_code: int,
) -> dict[str, Any]:
    """Build one strict live observation row from execution evidence."""
    timed_out = exit_code == 124 or gate_exit_code == 124
    outcome = "pass" if exit_code == gate_exit_code == 0 else "timeout" if timed_out else "fail"
    return {
        "case_id": case["id"],
        "target": case["target"],
        "source": "live-codex-exec",
        "run_id": pair_id,
        "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "reported_findings": response.get("reported_findings", []),
        "confidence": response.get("confidence", 0.0),
        "pair_id": pair_id,
        "campaign_id": campaign_id,
        "pair_role": pair_role,
        "route_id": route_id,
        "role": role,
        "model": model,
        "reasoning_effort": effort,
        "prompt_sha256": prompt_sha256(prompt),
        "task_type": task_type,
        "task_contract_sha256": task_contract_sha,
        "evidence_scope": evidence_scope,
        **usage,
        "latency_ms": latency_ms,
        "outcome": outcome,
        "tool_failure_count": 0 if exit_code == 0 else 1,
        "check_failure_count": 0 if gate_exit_code == 0 else 1,
        "estimated_cost_units": _cost_units(usage),
        "pricing_ref": PRICING_REF,
    }


def main() -> int:
    """Plan or execute a paid paired calibration campaign."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", required=True, type=Path, help="Behavioral case-set JSON.")
    parser.add_argument("--tasks", required=True, type=Path, help="Live A/B task-contract JSON.")
    parser.add_argument("--route-policy", required=True, type=Path, help="Paired route acceptance policy JSON.")
    parser.add_argument("--out", required=True, type=Path, help="Output directory for plans and observations.")
    parser.add_argument(
        "--layout",
        choices=[layout.value for layout in Layout],
        default=Layout.PLUGIN.value,
        help="Instruction layout: source uses project .codex agents; plugin uses packaged role cards.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Project root containing source-layout role instructions; classification uses an empty workspace.",
    )
    parser.add_argument("--route", action="append", default=[], help="Route ID to run; repeat to select multiple.")
    parser.add_argument("--campaigns", type=int, help="Campaign count override; defaults to route policy.")
    parser.add_argument("--timeout-seconds", type=int, default=900, help="Timeout for each paid Codex call.")
    parser.add_argument(
        "--confirm-paid-run",
        choices=("chatgpt-subscription",),
        help="Execute locally with ChatGPT subscription auth; omitted means plan only.",
    )
    args = parser.parse_args()

    cases_payload = _read_json(args.cases)
    cases = {case["id"]: case for case in cases_payload["cases"]}
    tasks_payload = _read_json(args.tasks)
    policy_payload = _read_json(args.route_policy)
    tasks = tasks_payload["routes"]
    policy = policy_payload["routes"]
    selected_routes = args.route or sorted(policy)
    unknown_routes = sorted(set(selected_routes) - set(policy))
    if unknown_routes:
        raise ValueError(f"unknown routes: {unknown_routes}")
    # The host owns model availability; reject malformed identifiers before constructing its argv.
    for route_id in selected_routes:
        _validate_path_component(route_id)
        for field in ("baseline_model", "candidate_model"):
            model = policy[route_id].get(field)
            if (
                not isinstance(model, str)
                or not model
                or model.startswith("-")
                or any(char.isspace() or not char.isprintable() for char in model)
            ):
                raise ValueError(f"invalid live model identifier: {route_id}:{field}={model!r}")
    context_root = _context_root(args.layout, args.root)
    roles: set[str] = set()
    for route_id in selected_routes:
        if route_id not in tasks:
            raise ValueError(f"live tasks missing route: {route_id}")
        for index, task in enumerate(tasks[route_id], start=1):
            if task.get("case_id") not in cases:
                raise ValueError(f"live task case missing: {route_id}:{index}")
            role = task.get("role")
            if not isinstance(role, str) or not role:
                raise ValueError(f"live task role missing: {route_id}:{index}")
            _validate_path_component(role)
            role_context(context_root, role, args.layout)
            roles.add(role)
    required_campaigns = max(policy[route]["min_campaigns"] for route in selected_routes)
    campaigns = args.campaigns if args.campaigns is not None else required_campaigns
    if campaigns < 1:
        raise ValueError("campaigns must be a positive integer")
    call_count = campaigns * sum(2 * len(tasks[route]) for route in selected_routes)
    if not args.confirm_paid_run:
        scopes = {
            route: sorted({task.get("evidence_scope", "classification") for task in tasks[route]})
            for route in selected_routes
        }
        print(
            json.dumps(
                {
                    "status": "planned",
                    "routes": selected_routes,
                    "paid_model_calls": call_count,
                    "campaigns": campaigns,
                    "strict_acceptance_possible": all(
                        campaigns >= policy[route]["min_campaigns"] for route in selected_routes
                    ),
                    "evidence_scopes": scopes,
                    "paid_run_input_snapshot": "inputs/manifest.json",
                    "required_confirmation": "--confirm-paid-run=chatgpt-subscription",
                }
            )
        )
        return 0

    _require_local_subscription_run()
    args.out.mkdir(parents=True, exist_ok=True)
    snapshot_root = _write_input_snapshot(
        args.out,
        cases_payload,
        tasks_payload,
        policy_payload,
        context_root,
        roles,
        args.layout,
    )
    (args.out / "response-schema.json").write_text(json.dumps(_response_schema(), indent=2) + "\n", encoding="utf-8")
    observations = args.out / "observations.jsonl"
    rows: list[dict[str, Any]] = []
    campaign_prefix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for route_id in selected_routes:
        route = policy[route_id]
        for campaign_index in range(1, campaigns + 1):
            campaign_id = f"{campaign_prefix}:c{campaign_index}"
            for index, task in enumerate(tasks[route_id], start=1):
                case = cases[task["case_id"]]
                evidence_scope = task.get("evidence_scope", "classification")
                role = task["role"]
                prompt = build_prompt(
                    case,
                    candidate_findings(case["id"], cases),
                    task,
                    role_context(snapshot_root, role, args.layout),
                )
                pair_id = f"{campaign_id}:{route_id}:{index}"
                pair_roles = (
                    ("baseline", "candidate") if (campaign_index + index) % 2 == 0 else ("candidate", "baseline")
                )
                for pair_role in pair_roles:
                    model = route[f"{pair_role}_model"]
                    label = f"c{campaign_index}-{route_id}-{index}-{pair_role}"
                    if evidence_scope == "tool-use":
                        workspace = nullcontext(_prepare_workspace(args.out, label, task["fixture_files"]))
                        sandbox = "workspace-write"
                    else:
                        workspace = tempfile.TemporaryDirectory(prefix="calibration-classification-")
                        sandbox = "read-only"
                    with workspace as workspace_path:
                        work_dir = Path(workspace_path)
                        response, usage, latency_ms, exit_code = _run_model(
                            ModelCallRequest(
                                work_dir=work_dir,
                                out_dir=args.out,
                                label=label,
                                timeout_seconds=args.timeout_seconds,
                                prompt=prompt,
                                model=model,
                                effort=route["effort"],
                                sandbox=sandbox,
                            )
                        )
                    gate_exit_code = (
                        _run_gate(
                            GateRunRequest(
                                work_dir=work_dir,
                                out_dir=args.out,
                                label=label,
                                timeout_seconds=args.timeout_seconds,
                                command=task["gate_command"],
                            )
                        )
                        if evidence_scope == "tool-use" and exit_code == 0
                        else 0
                        if evidence_scope == "classification" and exit_code == 0
                        else 1
                    )
                    rows.append(
                        _observation(
                            case=case,
                            route_id=route_id,
                            role=role,
                            task_type=task["task_type"],
                            task_contract_sha=task_contract_sha256(task),
                            campaign_id=campaign_id,
                            pair_id=pair_id,
                            pair_role=pair_role,
                            model=model,
                            effort=route["effort"],
                            prompt=prompt,
                            response=response,
                            usage=usage,
                            latency_ms=latency_ms,
                            exit_code=exit_code,
                            evidence_scope=evidence_scope,
                            gate_exit_code=gate_exit_code,
                        )
                    )
                    observations.write_text(
                        "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows), encoding="utf-8"
                    )
                    if exit_code != 0:
                        raise SystemExit(f"live-call-failed:{label}:see {label}.stderr.txt and {label}.events.jsonl")
    print(observations)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
