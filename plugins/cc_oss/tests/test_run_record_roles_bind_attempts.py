"""Verify that the run record preserves the attempt bound to each role event."""

import json
from pathlib import Path

import pytest
import run_record as rr

_HEAD = "a" * 40
_STAMP = "2026-01-02T03:04:05Z"
_LATER = "2026-01-02T03:04:06Z"


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    """Create a fresh resolve record."""
    rr.init_record(tmp_path, skill="resolve", frozen_head=_HEAD, run_id="run-1", now=_STAMP)
    return tmp_path


@pytest.mark.parametrize("replayed_attempt", [1, 2])
def test_spawn_replay_preserves_settled_attempt_and_disk_bytes(run_dir: Path, replayed_attempt: int) -> None:
    """Replaying a spawn leaves the current settled attempt and write timestamp intact."""
    spawn = {"role": "impl", "status": "spawned", "attempt": 1}
    rr.set_section(run_dir, "roles_spawned", spawn, now=_STAMP)
    rr.set_section(run_dir, "roles_spawned", {**spawn, "attempt": 2}, now=_STAMP)
    settled = rr.set_section(run_dir, "roles_returned", {**spawn, "status": "returned", "attempt": 2}, now=_STAMP)
    path = run_dir / rr.RECORD_FILE
    before = path.read_bytes()

    replay = rr.set_section(run_dir, "roles_spawned", {**spawn, "attempt": replayed_attempt}, now=_LATER)

    assert replay == settled
    assert path.read_bytes() == before


@pytest.mark.parametrize("role", ["first-spawn", "next-spawn"])
def test_spawn_cannot_skip_attempts(run_dir: Path, role: str) -> None:
    """The first attempt must be 1 and the next new attempt must be consecutive."""
    rr.set_section(run_dir, "roles_spawned", {"role": "next-spawn", "status": "spawned", "attempt": 1})
    path = run_dir / rr.RECORD_FILE
    before = path.read_bytes()

    with pytest.raises(rr.RunRecordError, match=r"^run-record-attempt-mismatch:"):
        rr.set_section(run_dir, "roles_spawned", {"role": role, "status": "spawned", "attempt": 3})

    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("section", "status"),
    [pytest.param("roles_spawned", "spawned", id="spawn"), pytest.param("roles_returned", "done", id="return")],
)
def test_role_write_requires_an_explicit_attempt(run_dir: Path, section: str, status: str) -> None:
    """A new event without its caller-supplied attempt is refused."""
    rr.set_section(run_dir, "roles_spawned", {"role": "impl", "status": "spawned", "attempt": 1})
    with pytest.raises(rr.RunRecordError, match=r"^run-record-invalid:.*attempt"):
        rr.set_section(run_dir, section, {"role": "impl", "status": status})


@pytest.mark.parametrize("attempt", [1, 3])
def test_return_cannot_settle_a_different_attempt(run_dir: Path, attempt: int) -> None:
    """A stale or future return cannot settle the currently spawned attempt."""
    rr.set_section(run_dir, "roles_spawned", {"role": "impl", "status": "spawned", "attempt": 1})
    rr.set_section(run_dir, "roles_returned", {"role": "impl", "status": "timed_out", "attempt": 1})
    rr.set_section(run_dir, "roles_spawned", {"role": "impl", "status": "spawned", "attempt": 2})
    path = run_dir / rr.RECORD_FILE
    before = path.read_bytes()

    with pytest.raises(rr.RunRecordError, match=r"^run-record-attempt-mismatch:.*attempt 2"):
        rr.set_section(run_dir, "roles_returned", {"role": "impl", "status": "returned", "attempt": attempt})

    assert path.read_bytes() == before
    returned = {"role": "impl", "status": "returned", "attempt": 2}
    assert rr.set_section(run_dir, "roles_returned", returned)["roles_returned"] == [returned]


def test_return_cannot_create_a_spawn(run_dir: Path) -> None:
    """Only a dispatch event can start an attempt in a new record."""
    path = run_dir / rr.RECORD_FILE
    before = path.read_bytes()
    with pytest.raises(rr.RunRecordError, match=r"^run-record-attempt-mismatch:.*no spawn"):
        rr.set_section(run_dir, "roles_returned", {"role": "impl", "status": "returned", "attempt": 1})
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "spawned",
    [
        pytest.param([], id="missing-spawn"),
        pytest.param([{"role": "impl", "status": "spawned", "attempt": 2}], id="different-attempt"),
    ],
)
def test_read_refuses_return_without_matching_spawn(run_dir: Path, spawned: list[dict[str, str | int]]) -> None:
    """A stored return has to match its current spawn by role and attempt."""
    path = run_dir / rr.RECORD_FILE
    record = json.loads(path.read_bytes())
    record["roles_spawned"] = spawned
    record["roles_returned"] = [{"role": "impl", "status": "returned", "attempt": 1}]
    path.write_text(json.dumps(record), encoding="utf-8")

    with pytest.raises(rr.RunRecordError) as exc:
        rr.load_record(run_dir)

    assert exc.value.reason == rr.Reason.UNREADABLE
