"""Verify offline registration through the Claude emitter's append entrypoint."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

_EMITTER = Path(__file__).resolve().parents[2] / "bin" / "gap_emit.py"
_INVENTORY = {
    "resource_class": "cuda",
    "requested_count": 1,
    "found_count": 0,
    "probe_kind": "pci-listing",
    "cause_class": "physical-absence",
}


@pytest.fixture
def run(tmp_path: Path) -> Path:
    """Create a Claude review run with a frozen gap identity."""
    run = tmp_path / "run"
    run.mkdir()
    identity = {
        "subject": {"repo": "example/project", "pr": 4, "head": "a" * 40},
        "run": {
            "run_id": "run",
            "kind": "review",
            "harness": "claude",
            "plugin": "oss",
            "plugin_version": "1.0.0",
            "route": "direct",
        },
    }
    (run / "gap-identity.json").write_text(json.dumps(identity), encoding="utf-8")
    return run


def _stage_device_gap(
    run: Path,
    hardware_class: str,
    reason: str,
    summary: str = "Accelerator tests skipped.",
    *,
    absence: dict[str, str | int] | None = None,
    gap_id: str = "gpu-absent",
) -> None:
    """Stage a claim with display text and optional physical inventory."""
    record = {
        "id": gap_id,
        "class": "hardware-absent",
        "owner": "workflow",
        "hardware_class": hardware_class,
        "reason": reason,
        "summary": summary,
        "closable_by": "Rerun with the required accelerator.",
        "evidence": "review-report.md",
        "deduction": 0.05,
    }
    if absence is not None:
        record["absence"] = absence
    (run / "gaps.jsonl.rec").write_text(json.dumps(record) + "\n", encoding="utf-8")


def test_append_registers_observed_hardware_and_reports_it(run: Path) -> None:
    """Append normalizes staged hardware, registers it, and honors it on a later run."""
    limits = run.parent / ".notes" / "known-limits.json"
    _stage_device_gap(run, "cuda", "PCI inventory checked.", absence=_INVENTORY)
    args = [sys.executable, str(_EMITTER), "append", "--dir", str(run), "--known-limits", str(limits)]
    first = subprocess.run([*args, "--register-known-limits"], capture_output=True, text=True, check=True)
    ledger = run / "gaps.jsonl"
    initial = json.loads(ledger.read_text(encoding="utf-8"))
    assert "GAP_KNOWN_LIMIT_REGISTERED=cuda-absent" in first.stdout
    assert (initial["id"], initial["owner"], initial["deduction"]) == ("cuda-absent", "host", 0.05)
    assert initial["absence"] == _INVENTORY
    registered = json.loads(limits.read_text(encoding="utf-8"))
    assert registered["limits"][0]["host_class"] == initial["host_class"]
    _stage_device_gap(run, "cuda", "Accelerator test host unchanged.", absence=_INVENTORY)
    later = subprocess.run(args, capture_output=True, text=True, check=True)
    latest = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
    assert "GAP_KNOWN_LIMIT_REGISTERED" not in later.stdout
    assert latest["known_limit"] is True
    assert latest["deduction"] is None


def test_append_requires_opt_in_and_skips_retracted_observations(run: Path) -> None:
    """Only explicit opt-in with a latest open observation can seed the registry."""
    limits = run.parent / ".notes" / "known-limits.json"
    args = [sys.executable, str(_EMITTER), "append", "--dir", str(run), "--known-limits", str(limits)]
    stage = run / "gaps.jsonl.rec"
    _stage_device_gap(run, "cuda", "PCI inventory checked.", absence=_INVENTORY)
    observation = json.loads(stage.read_text(encoding="utf-8"))
    first = subprocess.run(args, capture_output=True, check=True)
    assert b"GAP_LEDGER=appended 1" in first.stdout
    assert not limits.exists()

    closed = {**observation, "status": "closed", "deduction": None}
    stage.write_text(json.dumps(observation) + "\n" + json.dumps(closed) + "\n", encoding="utf-8")
    retracted = subprocess.run([*args, "--register-known-limits"], capture_output=True, check=True)
    assert b"GAP_LEDGER=appended 2" in retracted.stdout
    assert not limits.exists()

    _stage_device_gap(run, "cuda", "PCI inventory checked.", absence=_INVENTORY)
    opted_in = subprocess.run([*args, "--register-known-limits"], capture_output=True, check=True)
    assert b"GAP_KNOWN_LIMIT_REGISTERED=cuda-absent" in opted_in.stdout


def test_opt_in_skips_carried_observations_and_unapproved_revocations_stay_revoked(run: Path) -> None:
    """Only a fresh observation with explicit opt-in can restore a removed registry entry."""
    limits = run.parent / ".notes" / "known-limits.json"
    args = [sys.executable, str(_EMITTER), "append", "--dir", str(run), "--known-limits", str(limits)]
    opt_in = [*args, "--register-known-limits"]
    _stage_device_gap(run, "cuda", "PCI inventory checked.", absence=_INVENTORY)
    first = subprocess.run(opt_in, capture_output=True, check=True)
    assert b"GAP_KNOWN_LIMIT_REGISTERED=cuda-absent" in first.stdout
    limits.unlink()

    _stage_device_gap(run, "cuda", "PCI inventory checked.", absence=_INVENTORY)
    unapproved = subprocess.run(args, capture_output=True, check=True)
    assert b"GAP_LEDGER=appended 1" in unapproved.stdout
    assert not limits.exists()

    stage = run / "gaps.jsonl.rec"
    _stage_device_gap(run, "cuda", "PCI inventory checked.", absence=_INVENTORY)
    fresh = json.loads(stage.read_text(encoding="utf-8"))
    stage.write_text(json.dumps({**fresh, "carried_from": "previous"}) + "\n", encoding="utf-8")
    carried = subprocess.run(opt_in, capture_output=True, check=True)
    assert b"GAP_LEDGER=appended 1" in carried.stdout
    assert not limits.exists()

    stage.write_text(json.dumps(fresh) + "\n", encoding="utf-8")
    restored = subprocess.run(opt_in, capture_output=True, check=True)
    assert b"GAP_KNOWN_LIMIT_REGISTERED=cuda-absent" in restored.stdout


@pytest.mark.parametrize(
    ("field", "probe"),
    [
        pytest.param("probe_command", "torch.cuda.device_count()", id="legacy-command"),
        pytest.param("probe_kind", "torch.cuda.device_count()", id="framework-runtime"),
        pytest.param("probe_kind", "amd-smi", id="wrong-vendor"),
    ],
)
def test_append_refuses_runtime_command_claiming_physical_absence(run: Path, field: str, probe: str) -> None:
    """A framework device count cannot substantiate a physical inventory claim."""
    runtime = {key: value for key, value in _INVENTORY.items() if not key.startswith("probe_")}
    runtime[field] = probe
    args = [sys.executable, str(_EMITTER), "append", "--dir", str(run)]
    _stage_device_gap(run, "cuda", "PCI inventory checked.", absence=runtime)
    refused = subprocess.run(args, capture_output=True, check=False)
    assert refused.returncode == 1
    assert b"probe_kind" in refused.stdout
    assert not (run / "gaps.jsonl").exists()

    _stage_device_gap(run, "cuda", "PCI inventory checked.", absence=_INVENTORY)
    accepted = subprocess.run(args, capture_output=True, check=True)
    assert b"GAP_LEDGER=appended 1" in accepted.stdout


def test_append_keeps_provisionable_observation_deducted_despite_opt_in(run: Path) -> None:
    """Valid inventory permits the observation, while the named software cause vetoes a waiver."""
    limits = run.parent / ".notes" / "known-limits.json"
    args = [sys.executable, str(_EMITTER), "append", "--dir", str(run), "--known-limits", str(limits)]
    reason = "PCI inventory checked."
    summary = "CUDA tests skipped: torch CPU-only wheel installed."
    _stage_device_gap(run, "cuda", reason, summary, absence=_INVENTORY)
    first = subprocess.run([*args, "--register-known-limits"], capture_output=True, check=True)
    assert b"GAP_LEDGER=appended 1" in first.stdout
    assert not limits.exists()

    _stage_device_gap(run, "cuda", reason, absence=_INVENTORY)
    registered = subprocess.run([*args, "--register-known-limits"], capture_output=True, check=True)
    assert b"GAP_KNOWN_LIMIT_REGISTERED=cuda-absent" in registered.stdout
    _stage_device_gap(run, "cuda", reason, summary, absence=_INVENTORY)
    subprocess.run(args, capture_output=True, check=True)
    last = json.loads((run / "gaps.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert last["deduction"] == 0.05
    assert "known_limit" not in last


@pytest.mark.parametrize(
    ("hardware_class", "observation"),
    [
        pytest.param(
            "cuda",
            {**_INVENTORY, "resource_class": "multi-gpu", "requested_count": 2, "found_count": 1},
            id="single-gpu-is-a-multi-gpu-limit",
        ),
        pytest.param("tpu", _INVENTORY, id="cuda-is-not-tpu"),
        pytest.param("mps", _INVENTORY, id="cuda-is-not-mps"),
        pytest.param("rocm", _INVENTORY, id="cuda-is-not-rocm"),
    ],
)
def test_append_refuses_evidence_of_a_different_device_class(
    run: Path, hardware_class: str, observation: dict[str, str | int]
) -> None:
    """An explicit mismatch cannot produce a hardware event or register a waiver."""
    limits = run.parent / ".notes" / "known-limits.json"
    _stage_device_gap(run, hardware_class, "Inventory checked.", absence=observation)
    args = [sys.executable, str(_EMITTER), "append", "--dir", str(run), "--known-limits", str(limits)]

    result = subprocess.run(args, capture_output=True, text=True, check=False)

    assert result.returncode == 1
    assert "GAP_LEDGER=refused" in result.stdout
    assert "absence.resource_class must match hardware_class" in result.stdout
    assert (run / "gaps.jsonl.rec").exists()
    assert not (run / "gaps.jsonl").exists()
    assert not limits.exists()


def test_generic_gpu_absence_does_not_register_a_vendor_waiver(run: Path) -> None:
    """A declared CUDA check can stay deducted when the observation identifies no vendor."""
    limits = run.parent / ".notes" / "known-limits.json"
    _stage_device_gap(run, "cuda", "No GPU on this host.")
    args = [sys.executable, str(_EMITTER), "append", "--dir", str(run), "--known-limits", str(limits)]

    result = subprocess.run(args, capture_output=True, text=True, check=True)

    record = json.loads((run / "gaps.jsonl").read_text(encoding="utf-8"))
    assert (record["id"], record["class"], record["deduction"]) == ("unproven-cuda-absent", "process", 0.05)
    assert "GAP_KNOWN_LIMIT_REGISTERED" not in result.stdout
    assert not limits.exists()


def test_append_refuses_a_conflicting_canonical_hardware_id(run: Path) -> None:
    """The report's named class cannot be silently replaced by evidence of a different resource."""
    _stage_device_gap(run, "cuda", "Inventory checked.", absence=_INVENTORY, gap_id="multi-gpu-absent")
    result = subprocess.run(
        [sys.executable, str(_EMITTER), "append", "--dir", str(run)], capture_output=True, check=False
    )
    assert result.returncode == 1
    assert b"hardware_class must match the canonical gap id" in result.stdout
    assert not (run / "gaps.jsonl").exists()


@pytest.mark.parametrize(
    ("reason", "summary"),
    [
        pytest.param("No accessible NVIDIA GPU.", "Accelerator tests skipped.", id="access-reason"),
        pytest.param("NVIDIA GPU not installed.", "Accelerator tests skipped.", id="installation-reason"),
        pytest.param(
            "This host has no NVIDIA GPU.",
            "CUDA tests skipped: the container was started without --gpus.",
            id="container-configuration-summary",
        ),
        pytest.param(
            "This host has no NVIDIA GPU.",
            "The container cannot see the host's NVIDIA GPU.",
            id="container-visibility-summary",
        ),
    ],
)
def test_append_keeps_deduction_for_access_and_setup_gaps(run: Path, reason: str, summary: str) -> None:
    """Append keeps deductions and refuses registration or a waiver for software-qualified observations."""
    limits = run.parent / ".notes" / "known-limits.json"
    args = [sys.executable, str(_EMITTER), "append", "--dir", str(run), "--known-limits", str(limits)]

    _stage_device_gap(run, "cuda", reason, summary)
    first = subprocess.run(args, capture_output=True, text=True, check=True)
    ledger = run / "gaps.jsonl"
    assert json.loads(ledger.read_text(encoding="utf-8"))["deduction"] == 0.05
    assert "GAP_KNOWN_LIMIT_REGISTERED" not in first.stdout
    assert not limits.exists()

    _stage_device_gap(run, "cuda", "This host has no NVIDIA GPU.", absence=_INVENTORY)
    seeded = subprocess.run([*args, "--register-known-limits"], capture_output=True, text=True, check=True)
    assert "GAP_KNOWN_LIMIT_REGISTERED=cuda-absent" in seeded.stdout
    _stage_device_gap(run, "cuda", reason, summary)
    subprocess.run(args, capture_output=True, text=True, check=True)
    latest = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
    assert (latest["id"], latest["summary"], latest["deduction"]) == ("unproven-cuda-absent", summary, 0.05)
    assert "known_limit" not in latest
