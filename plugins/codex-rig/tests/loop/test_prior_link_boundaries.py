"""Check how the ledger helper reads a ledger and follows its prior link, and when it lets a schema-2 loop record.

Every fixture is a small synthetic ledger written inside the test. The helper is exercised in process for its loader
functions and through its real command line for ``--append``. The reading rules covered here:

- the digest a caller checks and the findings it validates come from one read of the same bytes;
- an evidence origin naming another prior ledger is refused before anything past the header is read;
- the prior link is a relative path whose every component resolves the same way on POSIX and Windows hosts;
- a link target must be a bounded regular file, never a symlink, a directory or a FIFO, and link chains are bounded;
- a continuation links a prior that kept reviewing past a stop introduced later, carries an open resolver regression
  from it without stopping again, and still stops on a resolver regression the prior never held open;
- a round log with CRLF line ends loads, and the identity digest of every schema keeps its exact framing;
- the repeat count of a finding runs over every linked run, so a new run does not start it again;
- a new loop records at schema 3: the first round of a schema-2 header is refused, an existing schema-2 loop grows.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import ModuleType
from typing import Any

import pytest
from _final_handoff_support import load_shared_validator
from _modules import load_module
from _platform import DIRECTORY_SYMLINKS_AVAILABLE

_SCRIPT = Path(__file__).resolve().parents[2] / "shared" / "adversarial_loop.py"
_SNAPSHOT = {"revision": "HEAD", "diff_digest": "a" * 64}
_ENTRIES = ["found: guard absent", "evidence: fixture line 1", "why: defect stays reachable"]


def _symlinks_available() -> bool:
    """Probe whether this host lets an unprivileged process create a file symlink."""
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory) / "target"
        target.write_bytes(b"")
        try:
            (Path(directory) / "link").symlink_to(target)
        except (OSError, NotImplementedError):
            return False
    return True


#: Whether file symlinks can be created here; native Windows without developer mode cannot.
_SYMLINKS = _symlinks_available()


@pytest.fixture
def loop() -> ModuleType:
    """Load the canonical standalone helper by path."""
    return load_module("codex_rig_prior_link_boundaries", _SCRIPT)


def _finding(signature: str, *, entries: bool = True) -> dict[str, Any]:
    """Build one open high finding, with or without the three schema-3 entries."""
    return {
        "signature": signature,
        "tier": "high",
        "structural": False,
        "disposition": "open",
        "evidence": list(_ENTRIES) if entries else ["prior prose"],
    }


def _round(index: int, findings: list[dict[str, Any]]) -> dict[str, Any]:
    """Build one declared independent review round of the shared snapshot."""
    return {
        "index": index,
        "reviewer": {"identity": "independent-reviewer", "independent": True},
        "snapshot": dict(_SNAPSHOT),
        "report_path": f"review-{index}.json",
        "findings": findings,
    }


def _write(
    directory: Path, rounds: list[dict[str, Any]], *, schema: int = 3, link: tuple[str, str] | None = None
) -> Path:
    """Write a ledger header (with an optional prior link) and its round log; return the header path."""
    directory.mkdir(parents=True, exist_ok=True)
    header: dict[str, Any] = {
        "schema_version": schema,
        "implementation_author": "implementation-author",
        "current_snapshot": dict(_SNAPSHOT),
    }
    if link is not None:
        header["prior_ledger"], header["prior_ledger_digest"] = link
    path = directory / "loop-ledger.json"
    path.write_text(json.dumps(header, sort_keys=True), encoding="utf-8", newline="\n")
    if rounds:
        lines = "".join(json.dumps(record, sort_keys=True) + "\n" for record in rounds)
        (directory / "loop-rounds.jsonl").write_text(lines, encoding="utf-8", newline="\n")
    if link is not None:
        caller = Path(os.path.abspath(directory / link[0])).parent
        origin = {"kind": "continuation", "caller_run": caller.as_posix(), "prior_ledger_sha256": link[1]}
        path.with_name("loop-evidence.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")
    return path


def _prior(tmp_path: Path, *, schema: int = 3) -> Path:
    """Write a one-round prior ledger with the entries its schema requires."""
    return _write(tmp_path / "prior-run", [_round(1, [_finding("carried", entries=schema == 3)])], schema=schema)


def _linked(tmp_path: Path, loop: ModuleType, rounds: list[dict[str, Any]], *, prior_schema: int = 3) -> Path:
    """Write a schema-3 run ledger that links the prior ledger beside it."""
    prior = _prior(tmp_path, schema=prior_schema)
    return _write(tmp_path / "run", rounds, link=("../prior-run/loop-ledger.json", loop.ledger_digest(prior)))


def _cli(ledger: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    """Run the real helper command line on one ledger header."""
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--ledger", str(ledger), *flags], capture_output=True, text=True, check=False
    )


class TestOneReadPerLedger:
    """The bytes a digest covers are the bytes the caller validates."""

    def test_prior_findings_come_from_the_bytes_the_digest_verified(
        self, tmp_path: Path, loop: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A prior header swapped after its digest was taken never supplies the findings the caller receives.

        The swap is modelled by serving a different ledger from every later read of the prior header, so a loader that
        hashes on one read and parses on another returns the swapped findings.
        """
        ledger = _linked(tmp_path, loop, [])
        target = (tmp_path / "prior-run" / "loop-ledger.json").resolve()
        inline = [_round(1, [_finding("swapped", entries=False)])]
        swapped = json.dumps(
            {"schema_version": 1, "implementation_author": "x", "current_snapshot": _SNAPSHOT, "rounds": inline}
        )
        original = loop.read_bounded_file
        reads: dict[Path, int] = {}

        def read_bytes(path: Path, *, follow_symlink: bool = False, anchor: Path | None = None) -> bytes:
            """Serve the real header once, then the swapped one."""
            resolved = path.resolve()
            reads[resolved] = reads.get(resolved, 0) + 1
            if resolved == target and reads[resolved] > 1:
                return swapped.encode("utf-8")
            return original(path, follow_symlink=follow_symlink, anchor=anchor)

        monkeypatch.setattr(loop, "read_bounded_file", read_bytes)

        prior = loop.resolve_prior(ledger)

        assert prior is not None
        assert sorted(prior) == ["carried"]
        assert reads[target] == 1

    def test_read_ledger_returns_payload_prior_and_digest_of_one_read(self, tmp_path: Path, loop: ModuleType) -> None:
        """One call yields the assembled ledger, the linked prior and the digest of exactly those bytes."""
        ledger = _linked(tmp_path, loop, [_round(1, [_finding("carried")])])

        loaded = loop.read_ledger(ledger)

        assert loaded.digest == loop.ledger_digest(ledger)
        assert loaded.payload == loop.load_ledger(ledger)
        assert sorted(loaded.prior) == ["carried"]
        assert loop.validate_ledger(loaded.payload, loaded.prior) == []


class TestPinnedDigest:
    """A caller that pinned a ledger's digest gets that ledger or a named refusal before any link is followed."""

    def test_matching_pin_returns_the_ledger(self, tmp_path: Path, loop: ModuleType) -> None:
        """The pinned digest of the bytes on disk admits the read."""
        ledger = _linked(tmp_path, loop, [_round(1, [_finding("carried")])])

        loaded = loop.read_ledger(ledger, expected_digest=loop.ledger_digest(ledger))

        assert sorted(loaded.prior) == ["carried"]

    def test_stale_pin_is_refused_before_the_link_is_followed(self, tmp_path: Path, loop: ModuleType) -> None:
        """A ledger whose bytes no longer match its pin is refused as such, even when its link points nowhere."""
        ledger = _write(tmp_path / "run", [], link=("../missing/loop-ledger.json", "0" * 64))

        with pytest.raises(ValueError, match=r"^ledger-digest-mismatch$"):
            loop.read_ledger(ledger, expected_digest="f" * 64)


class TestOriginComparedFirst:
    """An evidence origin naming another prior ledger is the first refusal, whatever else is wrong."""

    def test_conflict_is_named_before_an_unreadable_round_log(self, tmp_path: Path, loop: ModuleType) -> None:
        """A conflicting origin is reported as a conflict even when the round log is not valid JSON."""
        ledger = _linked(tmp_path, loop, [])
        ledger.with_name("loop-rounds.jsonl").write_bytes(b"{not json\n")

        with pytest.raises(ValueError, match=r"^prior-ledger-digest-conflict$"):
            loop.resolve_prior(ledger, origin_digest="f" * 64)

    def test_conflict_is_named_before_the_link_is_followed(self, tmp_path: Path, loop: ModuleType) -> None:
        """A conflicting origin is reported as a conflict even when the linked prior is gone."""
        ledger = _write(tmp_path / "run", [], link=("../missing/loop-ledger.json", "0" * 64))

        with pytest.raises(ValueError, match=r"^prior-ledger-digest-conflict$"):
            loop.resolve_prior(ledger, origin_digest="f" * 64)


def _closed(finding: dict[str, Any]) -> dict[str, Any]:
    """Return the same finding recorded as verified-fixed."""
    return dict(finding, disposition="verified-fixed")


#: An open finding whose evidence says a resolver edit introduced it.
_REGRESSED = dict(_finding("regressed"), evidence=[*_ENTRIES, "origin: resolver-edit"])


def _regression_prior(tmp_path: Path) -> list[dict[str, Any]]:
    """Write a prior ledger that stopped on the resolver regression ``regressed``; return its final findings."""
    first = _round(1, [_finding(name) for name in ("kept", "b", "c", "d")])
    second = _round(2, [_finding("kept"), *[_closed(_finding(name)) for name in "bcd"], _REGRESSED])
    prior = _write(tmp_path / "prior-run", [first, second])
    assert json.loads(_cli(prior).stdout)["reason"] == "resolver-edit"
    return second["findings"]


def _continuation(tmp_path: Path, loop: ModuleType, rounds: list[dict[str, Any]]) -> Path:
    """Write a continuation run ledger linked to the prior beside it, with the given rounds."""
    prior = tmp_path / "prior-run" / "loop-ledger.json"
    return _write(tmp_path / "run", rounds, link=("../prior-run/loop-ledger.json", loop.ledger_digest(prior)))


class TestContinuationOfStoppedPrior:
    """An approved continuation links the stopped prior it resumes and starts its own score series from there."""

    @pytest.mark.parametrize("flag", ["--require-clean", "--early-stop"])
    def test_direct_prior_self_closure_stays_unresolved(self, tmp_path: Path, loop: ModuleType, flag: str) -> None:
        """Closing one signature independently cannot hide another closed only by the prior author."""
        guard, other = _finding("guard"), _finding("other")
        terminal = _round(2, [_closed(guard), other])
        terminal["reviewer"] = {"identity": "implementation-author", "independent": False}
        _write(tmp_path / "prior-run", [_round(1, [guard, other]), terminal])
        ledger = _continuation(tmp_path, loop, [_round(1, [_closed(other)])])

        refused = _cli(ledger, flag)

        assert refused.returncode == 1, refused
        assert json.loads(refused.stderr)["errors"] == ["prior-signature-unresolved:guard"]
        assert not refused.stdout

    @pytest.mark.parametrize(
        ("disposition", "exit_code"),
        [pytest.param("verified-fixed", 0, id="unchanged"), pytest.param("rejected", 1, id="replaced")],
    )
    def test_direct_prior_preserves_only_unchanged_independent_closure(
        self, tmp_path: Path, loop: ModuleType, disposition: str, exit_code: int
    ) -> None:
        """A terminal self-review may repeat an independent verdict but cannot replace it."""
        guard, other = _finding("guard"), _finding("other")
        reviewed = [_closed(guard), other]
        terminal = _round(3, [dict(guard, disposition=disposition), other])
        terminal["reviewer"]["independent"] = False
        _write(tmp_path / "prior-run", [_round(1, [guard, other]), _round(2, reviewed), terminal])
        ledger = _continuation(tmp_path, loop, [_round(1, [_closed(other)])])

        result = _cli(ledger, "--require-clean")

        assert result.returncode == exit_code, result
        assert ("prior-signature-unresolved:guard" in result.stderr) == bool(exit_code)

    @pytest.mark.parametrize("flag", ["--require-clean", "--early-stop"])
    def test_missing_prior_regression_replays_but_cannot_pass_acceptance(
        self, tmp_path: Path, loop: ModuleType, flag: str
    ) -> None:
        """Replay a recorded omission while refusing to accept it as a new verdict."""
        _write(tmp_path / "prior-run", [_round(1, [_REGRESSED])])
        ledger = _continuation(tmp_path, loop, [_round(1, [])])

        replay = _cli(ledger)
        result = _cli(ledger, flag)

        assert replay.returncode == 0, replay.stderr
        assert json.loads(replay.stdout)["reason"] == "clean"
        assert result.returncode == 1, result
        assert json.loads(result.stderr)["errors"] == ["prior-signature-unresolved:regressed"]
        assert not result.stdout

    @pytest.mark.parametrize(
        "findings",
        [
            pytest.param([], id="omitted"),
            pytest.param([dict(_closed(_REGRESSED), tier="low")], id="downgraded-closure"),
            pytest.param([dict(_REGRESSED, structural=True)], id="changed-structure"),
        ],
    )
    def test_invalid_prior_carry_keeps_staged_record_and_log_intact(
        self, tmp_path: Path, loop: ModuleType, findings: list[dict[str, Any]]
    ) -> None:
        """Append refuses to drop or reclassify a pending prior finding before writing any bytes."""
        pending = dict(_REGRESSED, disposition="fixed-pending-verification")
        _write(tmp_path / "prior-run", [_round(1, [pending])])
        ledger = _continuation(tmp_path, loop, [])
        log = loop.rounds_path(ledger)
        staged = log.with_name(f"{log.name}.rec")
        record = json.dumps(_round(1, findings)).encode()
        staged.write_bytes(record)

        result = _cli(ledger, "--append")

        assert result.returncode == 1, result
        assert json.loads(result.stderr)["errors"] == ["prior-signature-unresolved:regressed"]
        assert staged.read_bytes() == record
        assert not log.exists()

    def test_prior_high_cannot_disappear_behind_eligible_low(self, tmp_path: Path, loop: ModuleType) -> None:
        """A low finding alone cannot justify early stop when the linked high finding is missing."""
        ledger = _linked(tmp_path, loop, [_round(1, [dict(_finding("minor"), tier="low")])], prior_schema=2)
        loaded = loop.read_ledger(ledger)

        assert loop.early_stop_eligibility(loaded.payload, loaded.prior) == (
            False,
            "prior-signature-unresolved:carried",
        )

    @pytest.mark.parametrize("disposition", ["verified-fixed", "rejected"])
    def test_prior_closure_requires_independent_verdict(
        self, tmp_path: Path, loop: ModuleType, disposition: str
    ) -> None:
        """Only an independent review can close the linked prior finding with evidence."""
        ledger = _linked(tmp_path, loop, [])
        closed = dict(_finding("carried"), disposition=disposition, evidence=[*_ENTRIES, "Guard verified at line 3"])
        record = _round(1, [closed])
        staged = ledger.with_name("loop-rounds.jsonl.rec")
        record["reviewer"]["independent"] = False
        staged.write_text(json.dumps(record), encoding="utf-8")
        refused = _cli(ledger, "--append")
        assert refused.returncode == 1, refused
        assert json.loads(refused.stderr)["errors"] == ["prior-signature-unresolved:carried"]

        record["reviewer"]["independent"] = True
        staged.write_text(json.dumps(record), encoding="utf-8")
        accepted = _cli(ledger, "--append", "--require-clean")
        assert accepted.returncode == 0, accepted.stderr
        assert json.loads(accepted.stdout)["reason"] == "clean"

    def test_parent_round_retains_independent_closure(self, tmp_path: Path, loop: ModuleType) -> None:
        """A terminal parent review can repeat an independent verdict without claiming independent coverage."""
        findings = [_closed(_finding("carried")), _finding("other")]
        ledger = _linked(tmp_path, loop, [_round(1, findings)])
        record = _round(2, findings)
        record["reviewer"] = {"identity": "implementation-author", "independent": False}
        ledger.with_name("loop-rounds.jsonl.rec").write_bytes(json.dumps(record).encode())

        appended = _cli(ledger, "--append")

        assert appended.returncode == 0, appended.stderr
        assert json.loads(appended.stdout)["reason"] == "independence-unavailable"
        assert loop.load_ledger(ledger)["rounds"][-1] == record

    def test_parent_cannot_replace_independent_closure(self, tmp_path: Path, loop: ModuleType) -> None:
        """A different verdict requires its own independent review."""
        closed = _closed(_finding("carried"))
        ledger = _linked(tmp_path, loop, [_round(1, [closed, _finding("other")])])
        record = _round(2, [dict(closed, disposition="rejected"), _finding("other")])
        record["reviewer"]["independent"] = False
        ledger.with_name("loop-rounds.jsonl.rec").write_bytes(json.dumps(record).encode())

        assert loop.append_round(ledger) == ["prior-signature-unresolved:carried"]

    @pytest.mark.parametrize(
        ("findings", "independent"),
        [
            pytest.param([], True, id="omitted"),
            pytest.param([dict(_closed(_finding("carried")), tier="low")], True, id="downgraded"),
            pytest.param([_closed(_finding("carried"))], False, id="self-closed"),
        ],
    )
    def test_ancestor_survives_invalid_intermediate_verdict(
        self, tmp_path: Path, loop: ModuleType, findings: list[dict[str, Any]], independent: bool
    ) -> None:
        """A replayable intermediate ledger cannot discharge a prior high finding without a matching review."""
        record = _round(1, findings)
        record["reviewer"]["independent"] = independent
        middle = _linked(tmp_path, loop, [record])
        link = ("../run/loop-ledger.json", loop.ledger_digest(middle))
        ledger = _write(tmp_path / "current", [], link=link)
        assert _cli(middle).returncode == 0
        ledger.with_name("loop-rounds.jsonl.rec").write_bytes(json.dumps(_round(1, [])).encode())
        assert loop.append_round(ledger) == ["prior-signature-unresolved:carried"]

        _write(ledger.parent, [_round(1, [])], link=link)
        refused = _cli(ledger, "--require-clean")
        assert refused.returncode == 1
        assert json.loads(refused.stderr)["errors"] == ["prior-signature-unresolved:carried"]

        _write(ledger.parent, [_round(1, [_closed(_finding("carried"))])], link=link)
        accepted = _cli(ledger, "--require-clean")
        assert accepted.returncode == 0, accepted.stderr

    def test_independent_intermediate_closure_releases_ancestor(self, tmp_path: Path, loop: ModuleType) -> None:
        """A later continuation need not close an ancestor twice."""
        middle = _linked(tmp_path, loop, [_round(1, [_closed(_finding("carried"))])])
        link = ("../run/loop-ledger.json", loop.ledger_digest(middle))
        ledger = _write(tmp_path / "current", [_round(1, [])], link=link)

        accepted = _cli(ledger, "--require-clean")
        assert accepted.returncode == 0, accepted.stderr

    @pytest.fixture
    def past_stop(self, tmp_path: Path) -> Path:
        """Write a current-schema prior that kept reviewing past a stop introduced later.

        The prior closes one of four medium findings per review and then all of them (16, 12, 8, 0); the second slow
        decrease stops a loop today, but the archive was valid when written, so its findings must stay reachable.
        """
        signatures = ["a", "b", "c", "d"]
        rounds = [
            _round(index, [dict(_finding(name), tier="medium") for name in signatures[:remaining]])
            for index, remaining in enumerate((4, 3, 2, 0), start=1)
        ]
        for record in rounds:
            open_names = {item["signature"] for item in record["findings"]}
            closed = [_closed(dict(_finding(name), tier="medium")) for name in signatures if name not in open_names]
            record["findings"].extend(closed)
        return _write(tmp_path / "prior-run", rounds)

    def test_links_prior_recorded_past_newer_stop(self, tmp_path: Path, loop: ModuleType, past_stop: Path) -> None:
        """Historical rounds remain linkable even when today's score stops earlier."""
        ledger = _write(tmp_path / "run", [], link=("../prior-run/loop-ledger.json", loop.ledger_digest(past_stop)))

        loaded = loop.read_ledger(ledger)
        archived = _cli(past_stop)

        assert sorted(loaded.prior) == ["a", "b", "c", "d"]
        assert archived.returncode == 0, archived.stderr
        assert json.loads(archived.stdout)["scores"] == [16, 12, 8]

    def test_archive_replays_clean_score_past_newer_stop(self, past_stop: Path) -> None:
        """Only an archive can use the exact four-round score recorded before the slow stop."""
        validator = load_shared_validator()
        review = sys.modules[validator._validate_adversarial_loop.__module__]
        loaded = review._read_adversarial_loop_ledger(past_stop, None)
        current = review.summarize_ledger(loaded.payload, loaded.prior)
        assert current["scores"] == [16, 12, 8]
        counts = dict.fromkeys(current["rounds"][0]["counts"], 0)
        final = {"index": 4, "score": 0, "counts": counts, "decision": "clean"}
        recorded = {**current, "reason": "clean", "scores": [16, 12, 8, 0], "rounds": [*current["rounds"], final]}

        assert review._verified_loop_summary(loaded, recorded, archived=True) == recorded
        with pytest.raises(SystemExit, match=r"^adversarial-loop-summary-mismatch$"):
            review._verified_loop_summary(loaded, recorded)
        with pytest.raises(SystemExit, match=r"^adversarial-loop-summary-mismatch$"):
            review._verified_loop_summary(loaded, {**recorded, "scores": [16, 8, 4, 0]}, archived=True)

    def test_carried_resolver_regression_leaves_continuation_active(self, tmp_path: Path, loop: ModuleType) -> None:
        """A continuation's baseline and next review keep a prior resolver regression without stopping again.

        The prior stopped because a resolver edit introduced ``regressed``. The continuation carries that finding
        unchanged into its baseline, and the next independent review still finds it open while closing the other one.
        """
        final = _regression_prior(tmp_path)
        ledger = _continuation(tmp_path, loop, [_round(1, final)])
        baseline = _cli(ledger)
        log = loop.rounds_path(ledger)
        verification = _round(2, [_closed(_finding("kept")), *[_closed(_finding(name)) for name in "bcd"], _REGRESSED])
        log.with_name(f"{log.name}.rec").write_text(json.dumps(verification), encoding="utf-8")

        appended = _cli(ledger, "--append", "--progress")
        assert "Round 4 recorded: " in appended.stderr

        assert baseline.returncode == 0, baseline.stderr
        assert (json.loads(baseline.stdout)["status"], json.loads(baseline.stdout)["reason"]) == ("active", "baseline")
        assert appended.returncode == 0, appended.stderr
        assert (json.loads(appended.stdout)["status"], json.loads(appended.stdout)["reason"]) == (
            "active",
            "converging",
        )
        own = [line for line in appended.stderr.splitlines() if line.startswith(("Shares round 3", "Shares round 4"))]
        assert len(own) == 2
        assert not any("resolver-edit regression" in line for line in own)

    @pytest.mark.parametrize(
        "change",
        [pytest.param({"tier": "low"}, id="lower-tier"), pytest.param({"structural": True}, id="structural-change")],
    )
    def test_reclassified_resolver_regression_stops_continuation(
        self, tmp_path: Path, loop: ModuleType, change: dict[str, Any]
    ) -> None:
        """A matching signature alone cannot exempt a reclassified regression at the linked baseline."""
        *others, regression = _regression_prior(tmp_path)
        ledger = _continuation(tmp_path, loop, [_round(1, [*others, {**regression, **change}])])

        result = _cli(ledger)

        assert result.returncode == 0, result.stderr
        summary = json.loads(result.stdout)
        assert (summary["status"], summary["reason"]) == ("stopped", "resolver-edit")

    @pytest.mark.parametrize("stop_round", [pytest.param(1, id="at-baseline"), pytest.param(2, id="after-baseline")])
    def test_new_resolver_regression_stops_continuation(
        self, tmp_path: Path, loop: ModuleType, stop_round: int
    ) -> None:
        """A resolver regression the prior never held open stops the continuation, at its baseline or later.

        Only the prior's own open regression is carried without a stop; ``fresh`` is a different finding with a
        resolver-edit origin, first reported in the continuation.
        """
        final = _regression_prior(tmp_path)
        fresh = dict(_finding("fresh"), tier="low", evidence=[*_ENTRIES, "origin: resolver-edit"])
        later = [_closed(_finding("kept")), *[_closed(_finding(name)) for name in "bcd"], _REGRESSED, fresh]
        rounds = [_round(1, [*final, fresh])] if stop_round == 1 else [_round(1, final), _round(2, later)]
        ledger = _continuation(tmp_path, loop, rounds)

        result = _cli(ledger)

        summary = json.loads(result.stdout)
        assert (summary["status"], summary["reason"]) == ("stopped", "resolver-edit")
        assert len(summary["scores"]) == stop_round


def _origin(prior: Path, loop: ModuleType) -> dict[str, str]:
    """Make the run's continuation origin from the target ledger and its actual digest."""
    return {
        "kind": "continuation",
        "caller_run": prior.parent.resolve().as_posix(),
        "prior_ledger_sha256": loop.ledger_digest(prior),
    }


class TestOriginAtEveryHop:
    """A required origin must bind each source ledger's own outgoing link."""

    def test_validate_rejects_unbound_prior_findings(self, tmp_path: Path, loop: ModuleType) -> None:
        """A raw finding map cannot authorize a well-formed link in the in-memory validator."""
        finding = _finding("carried", entries=False)
        ledger = _linked(tmp_path, loop, [_round(1, [finding])], prior_schema=2)
        payload = json.loads(ledger.read_bytes()) | {"rounds": [_round(1, [finding])]}

        errors = loop.validate_ledger(payload, {"carried": finding})

        assert "prior-link-without-continuation" in errors
        assert "round-1-finding-missing-found:carried" in errors

    def test_standalone_read_refuses_link_without_continuation(self, tmp_path: Path, loop: ModuleType) -> None:
        """A standalone reader cannot obtain exemptions from a header link alone."""
        ledger = _linked(tmp_path, loop, [_round(1, [_finding("carried")])])
        ledger.with_name("loop-evidence.json").unlink()

        with pytest.raises(ValueError, match=r"^prior-link-without-continuation$"):
            loop.read_ledger(ledger)

    @pytest.mark.parametrize("entry_point", ["validate", "append"])
    def test_cli_refuses_link_without_continuation(self, tmp_path: Path, loop: ModuleType, entry_point: str) -> None:
        """Validation and append refuse a header link without authorization and preserve the log and staged record."""
        finding = _finding("carried")
        ledger = _linked(tmp_path, loop, [_round(1, [finding])])
        ledger.with_name("loop-evidence.json").unlink()
        log = loop.rounds_path(ledger)
        before = log.read_bytes()
        staged = log.with_name(f"{log.name}.rec")
        staged.write_text(json.dumps(_round(2, [finding])), encoding="utf-8")

        flags = {"validate": (), "append": ("--append",)}
        result = _cli(ledger, *flags[entry_point])

        assert result.returncode == 1, result.stdout
        assert "prior-link-without-continuation" in result.stderr
        assert log.read_bytes() == before
        assert staged.exists()

    @pytest.mark.skipif(not DIRECTORY_SYMLINKS_AVAILABLE, reason="this host cannot create directory symlinks")
    def test_reads_linked_ledger_through_symlinked_run_ancestor(self, tmp_path: Path, loop: ModuleType) -> None:
        """Resolve the run directory before reading its own origin and following its sibling ledger link."""
        root = tmp_path / "runs"
        ledger = _linked(root, loop, [])
        origin = _origin(root / "prior-run" / "loop-ledger.json", loop)
        ledger.with_name("loop-evidence.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")
        alias = tmp_path / "alias"
        alias.symlink_to(root, target_is_directory=True)

        loaded = loop.read_ledger(alias / "run" / ledger.name, origin["prior_ledger_sha256"])

        assert loaded.prior is not None
        assert sorted(loaded.prior) == ["carried"]

    def test_strict_read_requires_intermediate_origin(self, tmp_path: Path, loop: ModuleType) -> None:
        """A valid top origin cannot stand in for the origin of the next linked run."""
        middle = _linked(tmp_path, loop, [_round(1, [_finding("carried", entries=False)])], prior_schema=2)
        middle.with_name("loop-evidence.json").unlink()
        origin = _origin(middle, loop)
        current = _write(tmp_path / "current", [], link=("../run/loop-ledger.json", origin["prior_ledger_sha256"]))
        current.with_name("loop-evidence.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")

        with pytest.raises(ValueError, match=r"^prior-link-without-continuation$"):
            loop.read_ledger(current, origin["prior_ledger_sha256"])

        middle_origin = _origin(tmp_path / "prior-run" / "loop-ledger.json", loop)
        middle.with_name("loop-evidence.json").write_text(json.dumps({"origin": middle_origin}), encoding="utf-8")
        loaded = loop.read_ledger(current, origin=origin)
        assert sorted(loaded.prior) == ["carried"]

    def test_strict_read_rejects_malformed_origin(self, tmp_path: Path, loop: ModuleType) -> None:
        """A continuation with a relative caller run cannot authorize the target."""
        current = _linked(tmp_path, loop, [])
        origin = _origin(tmp_path / "prior-run" / "loop-ledger.json", loop)
        origin["caller_run"] = "prior-run"
        current.with_name("loop-evidence.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")

        with pytest.raises(ValueError, match=r"^prior-link-origin-invalid$"):
            loop.read_ledger(current, origin["prior_ledger_sha256"])

    def test_strict_read_rejects_parent_traversal_in_origin(self, tmp_path: Path, loop: ModuleType) -> None:
        """A declared caller path cannot hide traversed components behind lexical normalization."""
        current = _linked(tmp_path, loop, [])
        prior = tmp_path / "prior-run" / "loop-ledger.json"
        origin = _origin(prior, loop)
        origin["caller_run"] = (prior.parent / ".." / prior.parent.name).as_posix()

        with pytest.raises(ValueError, match=r"^prior-link-origin-invalid$"):
            loop.read_ledger(current, origin=origin)

    def test_strict_read_rejects_a_different_caller_run(self, tmp_path: Path, loop: ModuleType) -> None:
        """A digest that matches does not authorize a link to a different run."""
        current = _linked(tmp_path, loop, [])
        origin = _origin(tmp_path / "prior-run" / "loop-ledger.json", loop)
        origin["caller_run"] = (tmp_path / "elsewhere").as_posix()
        current.with_name("loop-evidence.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")

        with pytest.raises(ValueError, match=r"^prior-ledger-caller-run-conflict$"):
            loop.read_ledger(current, origin["prior_ledger_sha256"])


class TestRelativeLinkOnEveryHost:
    """A prior link never names a drive or root in any component."""

    @pytest.mark.parametrize(
        "link",
        [
            pytest.param("dir/D:/prior-ledger.json", id="drive-component"),
            pytest.param("prior/C:foo/loop-ledger.json", id="drive-relative-component"),
            pytest.param("prior/loop-ledger.json:stream", id="alternate-stream"),
        ],
    )
    def test_component_drive_is_refused(self, loop: ModuleType, link: str) -> None:
        """A component Windows reads as a drive or stream is refused, though POSIX reads it as a plain name."""
        assert not PurePosixPath(link).is_absolute()

        assert loop._relative_link(link) is False

    def test_drive_component_leaves_the_header_directory_on_windows(self) -> None:
        """Why the component check exists: Windows joins a drive component onto another drive entirely."""
        joined = PureWindowsPath("C:/runs/current").joinpath(*PurePosixPath("dir/D:/prior-ledger.json").parts)

        assert joined == PureWindowsPath("D:prior-ledger.json")

    def test_drive_component_link_is_reported_by_validation(self, tmp_path: Path) -> None:
        """A header naming such a link is refused as an invalid link path."""
        ledger = _write(tmp_path / "run", [], link=("dir/D:/prior-ledger.json", "0" * 64))

        result = _cli(ledger)

        assert result.returncode == 1
        assert "prior-ledger-path-invalid" in result.stderr


class TestLinkTargetReadsFailClosed:
    """A link target that is not a bounded regular file is unreadable, never silently empty or followed."""

    def test_directory_round_log_is_not_an_absent_log(self, tmp_path: Path, loop: ModuleType) -> None:
        """A prior whose round log path is a directory is refused instead of read as having no round."""
        prior = _write(tmp_path / "prior-run", [], schema=2)
        prior.with_name("loop-rounds.jsonl").mkdir()
        header = prior.read_bytes()
        digest = hashlib.sha256(len(header).to_bytes(8, "big") + header).hexdigest()
        ledger = _write(tmp_path / "run", [], link=("../prior-run/loop-ledger.json", digest))

        with pytest.raises(ValueError, match=r"^prior-ledger-unreadable$"):
            loop.resolve_prior(ledger)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs need a POSIX host")
    def test_fifo_round_log_is_not_an_absent_log(self, tmp_path: Path, loop: ModuleType) -> None:
        """A prior whose round log is a FIFO is refused without blocking on it."""
        prior = _write(tmp_path / "prior-run", [], schema=2)
        os.mkfifo(prior.with_name("loop-rounds.jsonl"))
        header = prior.read_bytes()
        digest = hashlib.sha256(len(header).to_bytes(8, "big") + header).hexdigest()
        ledger = _write(tmp_path / "run", [], link=("../prior-run/loop-ledger.json", digest))

        with pytest.raises(ValueError, match=r"^prior-ledger-unreadable$"):
            loop.resolve_prior(ledger)

    @pytest.mark.skipif(not _SYMLINKS, reason="this host cannot create file symlinks")
    def test_symlinked_prior_header_is_refused(self, tmp_path: Path, loop: ModuleType) -> None:
        """A link whose target header is a symlink is refused, so a link cannot redirect to another file."""
        real = _prior(tmp_path)
        alias = tmp_path / "alias-run"
        alias.mkdir()
        (alias / "loop-ledger.json").symlink_to(real)
        (alias / "loop-rounds.jsonl").write_bytes(real.with_name("loop-rounds.jsonl").read_bytes())
        ledger = _write(tmp_path / "run", [], link=("../alias-run/loop-ledger.json", loop.ledger_digest(real)))

        with pytest.raises(ValueError, match=r"^prior-ledger-unreadable$"):
            loop.resolve_prior(ledger)

    @pytest.mark.skipif(not DIRECTORY_SYMLINKS_AVAILABLE, reason="this host cannot create directory symlinks")
    @pytest.mark.parametrize("relative_alias", ["alias", "../alias"])
    def test_symlinked_prior_parent_is_refused(self, tmp_path: Path, loop: ModuleType, relative_alias: str) -> None:
        """A link may reach another directory but may never traverse an alias it adds."""
        real = _prior(tmp_path)
        ledger = _write(tmp_path / "run", [], link=(f"{relative_alias}/loop-ledger.json", loop.ledger_digest(real)))
        (ledger.parent / relative_alias).symlink_to(real.parent, target_is_directory=True)

        with pytest.raises(ValueError, match=r"^prior-ledger-unreadable$"):
            loop.read_ledger(ledger)

    def test_oversized_prior_is_refused(
        self, tmp_path: Path, loop: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A prior file past the size cap is refused instead of read whole into memory."""
        bulky = {**_finding("carried", entries=False), "evidence": ["x" * 4096]}
        prior = _write(tmp_path / "prior-run", [_round(1, [bulky])], schema=2)
        ledger = _write(tmp_path / "run", [], link=("../prior-run/loop-ledger.json", loop.ledger_digest(prior)))
        assert len(ledger.read_bytes()) < 1024 < len(prior.with_name("loop-rounds.jsonl").read_bytes())
        monkeypatch.setattr(loop, "_MAX_LEDGER_FILE_BYTES", 1024, raising=False)

        with pytest.raises(ValueError, match=r"^prior-ledger-unreadable$"):
            loop.resolve_prior(ledger)

    def test_link_chain_past_the_depth_cap_is_named(
        self, tmp_path: Path, loop: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A chain of linked ledgers deeper than the cap is refused with its own code, not as unreadable."""
        monkeypatch.setattr(loop, "_MAX_PRIOR_CHAIN", 2, raising=False)
        deepest = _write(tmp_path / "run-0", [], schema=2)
        for depth in range(1, 5):
            link = (f"../run-{depth - 1}/loop-ledger.json", loop.ledger_digest(deepest))
            deepest = _write(tmp_path / f"run-{depth}", [], link=link)

        with pytest.raises(ValueError, match=r"^prior-ledger-chain-too-deep$"):
            loop.resolve_prior(deepest)


class TestBytesKeepTheirIdentity:
    """Reading from raw bytes keeps line handling and every digest framing unchanged."""

    @pytest.mark.skipif(not _SYMLINKS, reason="this host cannot create file symlinks")
    @pytest.mark.parametrize("filename", ["loop-ledger.json", "loop-rounds.jsonl"])
    def test_digest_refuses_symlinked_ledger_file(self, tmp_path: Path, loop: ModuleType, filename: str) -> None:
        """Direct digesting refuses a planted symlink to otherwise valid bytes."""
        ledger = _prior(tmp_path)
        path = ledger.with_name(filename)
        target = path.rename(tmp_path / filename)
        path.symlink_to(target)

        with pytest.raises(OSError, match="ledger-file-symlink"):
            loop.ledger_digest(ledger)

    @pytest.mark.skipif(not _SYMLINKS, reason="this host cannot create file symlinks")
    def test_link_refuses_symlinked_origin_file(self, tmp_path: Path, loop: ModuleType) -> None:
        """A planted symlink cannot supply the origin that authorizes a prior ledger."""
        ledger = _linked(tmp_path, loop, [])
        origin = _origin(tmp_path / "prior-run" / "loop-ledger.json", loop)
        target = tmp_path / "other-evidence.json"
        target.write_text(json.dumps({"origin": origin}), encoding="utf-8")
        ledger.with_name("loop-evidence.json").unlink()
        ledger.with_name("loop-evidence.json").symlink_to(target)

        with pytest.raises(ValueError, match=r"^prior-link-origin-invalid$"):
            loop.read_ledger(ledger)

    def test_crlf_round_log_loads(self, tmp_path: Path, loop: ModuleType) -> None:
        """A round log written with CRLF line ends loads the same rounds as its LF form."""
        ledger = _write(tmp_path / "run", [_round(1, [_finding("a")]), _round(2, [_finding("a")])])
        log = ledger.with_name("loop-rounds.jsonl")
        expected = loop.load_ledger(ledger)
        log.write_bytes(log.read_bytes().replace(b"\n", b"\r\n"))

        assert loop.load_ledger(ledger) == expected

    def test_digest_framing_is_stable(self, tmp_path: Path, loop: ModuleType) -> None:
        """Schema 1 digests its bytes; a split ledger frames header then log; an absent log adds no bytes."""
        inline = tmp_path / "inline" / "loop-ledger.json"
        inline.parent.mkdir()
        inline.write_bytes(b'{"schema_version": 1, "rounds": []}')
        split = _write(tmp_path / "split", [_round(1, [_finding("a")])])
        bare = _write(tmp_path / "bare", [])
        header, log = split.read_bytes(), split.with_name("loop-rounds.jsonl").read_bytes()
        bare_header = bare.read_bytes()

        assert loop.ledger_digest(inline) == hashlib.sha256(inline.read_bytes()).hexdigest()
        assert loop.ledger_digest(split) == hashlib.sha256(len(header).to_bytes(8, "big") + header + log).hexdigest()
        assert loop.ledger_digest(bare) == hashlib.sha256(len(bare_header).to_bytes(8, "big") + bare_header).hexdigest()


class TestNewLoopsRecordSchemaThree:
    """A loop started now records at schema 3; a schema-2 loop already under way keeps growing."""

    def test_first_round_of_a_schema_two_header_is_refused(self, tmp_path: Path) -> None:
        """Appending the first round to a schema-2 header is refused by name and writes nothing."""
        ledger = _write(tmp_path / "run", [], schema=2)
        staged = ledger.with_name("loop-rounds.jsonl.rec")
        staged.write_text(json.dumps(_round(1, [_finding("a", entries=False)])), encoding="utf-8")

        result = _cli(ledger, "--append")

        assert result.returncode == 1
        assert "schema-v3-required" in result.stderr
        assert not ledger.with_name("loop-rounds.jsonl").exists()
        assert staged.exists()

    def test_existing_schema_two_loop_keeps_appending(self, tmp_path: Path) -> None:
        """A schema-2 ledger that already holds a round accepts the next one without entries."""
        ledger = _write(tmp_path / "run", [_round(1, [_finding("a", entries=False)])], schema=2)
        ledger.with_name("loop-rounds.jsonl.rec").write_text(
            json.dumps(_round(2, [_finding("a", entries=False)])), encoding="utf-8"
        )

        result = _cli(ledger, "--append")

        assert result.returncode == 0, result.stderr
        assert len(ledger.with_name("loop-rounds.jsonl").read_text(encoding="utf-8").splitlines()) == 2

    def test_first_round_of_a_schema_three_header_is_accepted(self, tmp_path: Path) -> None:
        """The control: a schema-3 header takes its first round when every finding carries its entries."""
        ledger = _write(tmp_path / "run", [])
        ledger.with_name("loop-rounds.jsonl.rec").write_text(json.dumps(_round(1, [_finding("a")])), encoding="utf-8")

        result = _cli(ledger, "--append")

        assert result.returncode == 0, result.stderr

    def test_entry_bearing_history_cannot_resume_under_schema_two(self, tmp_path: Path) -> None:
        """A header rewrite cannot disable entry enforcement for the next round."""
        ledger = _write(tmp_path / "run", [_round(1, [_finding("a")])])
        header = json.loads(ledger.read_bytes())
        header["schema_version"] = 2
        ledger.write_text(json.dumps(header), encoding="utf-8")
        staged = ledger.with_name("loop-rounds.jsonl.rec")
        staged.write_text(json.dumps(_round(2, [_finding("a", entries=False)])), encoding="utf-8")
        log = ledger.with_name("loop-rounds.jsonl")
        before = log.read_bytes()

        result = _cli(ledger, "--append")

        assert result.returncode == 1, result.stdout
        assert "schema-v3-required" in result.stderr
        assert log.read_bytes() == before
        assert staged.exists()

    @pytest.mark.parametrize("line_end", [pytest.param(b"", id="unterminated"), pytest.param(b"\r\n", id="crlf")])
    def test_append_counts_the_full_line_before_writing(
        self, tmp_path: Path, loop: ModuleType, monkeypatch: pytest.MonkeyPatch, line_end: bytes
    ) -> None:
        """Refuse one byte over the cap and accept the very same record at the exact limit."""
        ledger = _write(tmp_path / "run", [_round(1, [_finding("a")])])
        log = loop.rounds_path(ledger)
        before = log.read_bytes().removesuffix(b"\n") + line_end
        log.write_bytes(before)
        record = _round(2, [_finding("a")])
        staged = log.with_name(f"{log.name}.rec")
        staged.write_text(json.dumps(record), encoding="utf-8")
        expected = before + (b"" if line_end else b"\n") + json.dumps(record, sort_keys=True).encode() + b"\n"
        monkeypatch.setattr(loop, "_MAX_LEDGER_FILE_BYTES", len(expected) - 1)

        assert loop.append_round(ledger) == ["ledger-file-too-large"]
        assert log.read_bytes() == before
        assert staged.exists()

        monkeypatch.setattr(loop, "_MAX_LEDGER_FILE_BYTES", len(expected))
        assert loop.append_round(ledger) == []
        assert log.read_bytes() == expected
        assert len(loop.read_ledger(ledger).payload["rounds"]) == 2


def _recurring(signature: str, *, invariant: str = "guard holds", tier: str = "high") -> dict[str, Any]:
    """Build one open finding that names its invariant and class@component pair."""
    labels = [f"invariant: {invariant}", "class: leftover", "component: teardown"]
    return {**_finding(signature), "tier": tier, "evidence": [*_ENTRIES, *labels]}


def _chain(tmp_path: Path, loop: ModuleType, *runs: list[list[dict[str, Any]]]) -> Path:
    """Write one linked ledger per run, each holding one round per findings list; return the last header."""
    link: tuple[str, str] | None = None
    for number, rounds in enumerate(runs, start=1):
        records = [_round(index, findings) for index, findings in enumerate(rounds, start=1)]
        path = _write(tmp_path / f"run-{number}", records, link=link)
        link = (f"../run-{number}/loop-ledger.json", loop.ledger_digest(path))
    return path


def _long_unresolved(ledger: Path) -> dict[str, Any]:
    """Run the command line with the flag and return its report line."""
    result = _cli(ledger, "--long-unresolved")
    assert result.returncode == 0, result.stderr
    assert result.stdout == _cli(ledger).stdout
    return json.loads(result.stderr.strip().splitlines()[-1])


class TestLongUnresolvedAcrossLinkedRuns:
    """A finding's age is counted over every linked run, not only the ledger in hand."""

    def test_third_open_round_names_finding_and_rounds(self, tmp_path: Path, loop: ModuleType) -> None:
        """One open round in each of three linked runs is three rounds, oldest first."""
        ledger = _chain(tmp_path, loop, [[_recurring("leak")]], [[_recurring("leak")]], [[_recurring("leak")]])

        report = _long_unresolved(ledger)

        (item,) = report["long_unresolved"]
        assert (item["signature"], item["open_rounds"], item["group_hint"]) == ("leak", 3, "leftover@teardown")
        assert [entry["ledger"] for entry in item["rounds"]] == ["run-1", "run-2", "run-3"]
        assert report["chain"] == {"ledgers": 3, "rounds": 3, "oldest": "run-1"}

    def test_stopped_ledger_still_reports(self, tmp_path: Path, loop: ModuleType) -> None:
        """A run that stopped on a plateau still names what outlived it."""
        ledger = _chain(tmp_path, loop, [[_recurring("leak")]], [[_recurring("leak")], [_recurring("leak")]])
        assert json.loads(_cli(ledger).stdout)["status"] == "stopped"

        report = _long_unresolved(ledger)

        assert [item["open_rounds"] for item in report["long_unresolved"]] == [3]

    @pytest.mark.parametrize(
        ("latest", "expected"),
        [
            pytest.param(_recurring("reworded"), [("reworded", 4)], id="new-signature-same-invariant"),
            pytest.param(_recurring("other", invariant="scope holds"), [], id="same-pair-different-invariant"),
            pytest.param(_recurring("leak", tier="low"), [], id="low-now"),
            pytest.param({**_recurring("leak"), "disposition": "verified-fixed"}, [], id="closed-now"),
        ],
    )
    def test_latest_round_decides_what_counts(
        self, tmp_path: Path, loop: ModuleType, latest: dict[str, Any], expected: list[tuple[str, int]]
    ) -> None:
        """Signature or invariant carries the age; the latest tier and disposition decide whether it is named."""
        earlier = [[_recurring("leak")]]
        ledger = _chain(tmp_path, loop, earlier, earlier, earlier, [[latest]])

        report = _long_unresolved(ledger)

        assert [(item["signature"], item["open_rounds"]) for item in report["long_unresolved"]] == expected

    def test_closed_round_adds_no_age(self, tmp_path: Path, loop: ModuleType) -> None:
        """A round that verified the finding fixed is not one of its open rounds, even when it comes back."""
        closed = [[{**_recurring("leak"), "disposition": "verified-fixed"}]]
        ledger = _chain(tmp_path, loop, [[_recurring("leak")]], closed, [[_recurring("leak")]])

        report = _long_unresolved(ledger)

        assert report["long_unresolved"] == []
        assert report["chain"]["rounds"] == 3


_CAUSE = {
    "claim": "The guard is copied per route.",
    "evidence": "Two routes hold different copies.",
    "falsification": "One shared guard fails the same case.",
    "rejected_alternative": "Another copy.",
}
_DECISION = "user-decision: use one shared guard, 2026-01-02"


def _fix(signature: str, *extra: str, invariant: str = "guard holds", cause: bool = True) -> dict[str, Any]:
    """Build a complete schema-3 fix action; ``extra`` holds further evidence lines."""
    evidence = [
        f"invariant: {invariant}",
        "original: case one",
        "consumer: teardown",
        "sibling: case two",
        "source-paths: guard.py",
        *extra,
    ]
    return {
        "signature": signature,
        "decision": "fix",
        "evidence": evidence,
        "owner": "parent",
        "next_action": "Ask for an independent review.",
        "root_cause": _CAUSE if cause else None,
    }


def _action_errors(loop: ModuleType, ledger: Path, *rounds: dict[str, Any], **options: bool) -> list[str]:
    """Check one action per round of the latest run against its ledger and linked chain."""
    loaded = loop.read_ledger(ledger)
    records = [{"index": index, "actions": [action]} for index, action in enumerate(rounds, start=1)]
    return loop.validate_actions(loaded.payload, {"schema_version": 3, "rounds": records}, loaded.prior, **options)


class TestRepeatsAcrossLinkedRuns:
    """A new linked run does not start the count of repeated findings again."""

    _NEEDS_DECISION = "round-1-linked-third-occurrence-needs-user-decision:"

    @pytest.mark.parametrize(
        "earlier",
        [
            pytest.param([[[_recurring("leak")]], [[_recurring("leak")]]], id="one-round-in-each-of-two-runs"),
            pytest.param([[[_recurring("leak")], [_recurring("leak")]]], id="two-rounds-in-one-run"),
        ],
    )
    @pytest.mark.parametrize(
        ("extra", "refused"),
        [
            pytest.param([], True, id="plain-fix"),
            pytest.param(["user-decision:   "], True, id="blank-decision"),
            pytest.param([_DECISION], False, id="recorded-decision"),
        ],
    )
    def test_third_fix_needs_recorded_decision(
        self, tmp_path: Path, loop: ModuleType, earlier: list[Any], extra: list[str], refused: bool
    ) -> None:
        """Two earlier occurrences anywhere in the chain make the next plain fix a third one."""
        ledger = _chain(tmp_path, loop, *earlier, [[_recurring("leak")]])

        errors = _action_errors(loop, ledger, _fix("leak", *extra))

        assert errors == ([f"{self._NEEDS_DECISION}leak"] if refused else [])

    def test_reworded_route_keeps_the_count(self, tmp_path: Path, loop: ModuleType) -> None:
        """A new signature for the same invariant is still the third occurrence."""
        ledger = _chain(tmp_path, loop, [[_recurring("leak")]], [[_recurring("leak")]], [[_recurring("other-route")]])

        errors = _action_errors(loop, ledger, _fix("other-route"))

        assert errors == [f"{self._NEEDS_DECISION}other-route"]

    def test_reworded_finding_connects_two_runs(self, tmp_path: Path, loop: ModuleType) -> None:
        """A run that kept the signature but reworded the invariant links the old wording to the new one."""

        def named(signature: str, invariant: str) -> dict[str, Any]:
            return {**_finding(signature), "evidence": [*_ENTRIES, f"invariant: {invariant}"]}

        ledger = _chain(
            tmp_path,
            loop,
            [[named("leak", "guard holds")]],
            [[named("leak", "every route is guarded")]],
            [[named("other-route", "every route is guarded")]],
        )

        errors = _action_errors(loop, ledger, _fix("other-route", invariant="every route is guarded"))

        assert errors == [f"{self._NEEDS_DECISION}other-route"]

    @pytest.mark.parametrize(
        ("cause", "expected"),
        [
            pytest.param(True, [], id="with-root-cause"),
            pytest.param(False, ["round-1-repeat-root-cause-required:leak"], id="without-root-cause"),
        ],
    )
    def test_second_occurrence_only_needs_a_root_cause(
        self, tmp_path: Path, loop: ModuleType, cause: bool, expected: list[str]
    ) -> None:
        """One linked occurrence makes the next fix a repeat, not a third one."""
        ledger = _chain(tmp_path, loop, [[_recurring("leak")]], [[_recurring("leak")]])

        assert _action_errors(loop, ledger, _fix("leak", cause=cause)) == expected

    def test_unrelated_finding_is_not_a_repeat(self, tmp_path: Path, loop: ModuleType) -> None:
        """A finding that shares no signature, invariant or pair with the chain is fixed without extra records."""
        fresh = {**_finding("fresh"), "evidence": [*_ENTRIES, "invariant: scope holds"]}
        ledger = _chain(tmp_path, loop, [[_recurring("leak")], [_recurring("leak")]], [[fresh]])

        assert _action_errors(loop, ledger, _fix("fresh", invariant="scope holds", cause=False)) == []

    def test_decision_does_not_lift_the_stop_inside_one_run(self, tmp_path: Path, loop: ModuleType) -> None:
        """Two occurrences in the run itself still forbid the third fix, whatever decision is recorded."""
        falling = [[_recurring("leak", tier=tier)] for tier in ("high", "high", "high")]
        falling[0] += [_finding(name) for name in ("a", "b", "c", "d", "e", "f", "g")]
        closed = [{**_finding(name), "disposition": "verified-fixed"} for name in ("a", "b", "c", "d", "e", "f", "g")]
        falling[1] += [*closed[:5], *(_finding(name) for name in ("f", "g"))]
        falling[2] += closed
        ledger = _chain(tmp_path, loop, [[_recurring("leak")]], falling)
        loaded = loop.read_ledger(ledger)
        rounds = [
            {
                "index": record["index"],
                "actions": [
                    _fix(item["signature"], _DECISION)
                    if item["signature"] == "leak"
                    else {**_fix(item["signature"]), "decision": "escalate"}
                    for item in record["findings"]
                    if item["disposition"] == "open"
                ],
            }
            for record in loaded.payload["rounds"]
        ]

        errors = loop.validate_actions(loaded.payload, {"schema_version": 3, "rounds": rounds}, loaded.prior)

        assert [error for error in errors if "occurrence" in error] == ["round-3-third-occurrence-must-stop:leak"]

    def test_only_newest_round_counts_linked_runs(self, tmp_path: Path, loop: ModuleType) -> None:
        """A loop under way when the count was introduced keeps its recorded rounds and is held to it from now on."""
        falling = [[_recurring("leak"), _finding("a"), _finding("b"), _finding("c")]]
        closed = [{**_finding(name), "disposition": "verified-fixed"} for name in ("a", "b", "c")]
        ledger = _chain(
            tmp_path, loop, [[_recurring("leak")], [_recurring("leak")]], [*falling, [_recurring("leak"), *closed]]
        )
        loaded = loop.read_ledger(ledger)
        held = [{**_fix(name), "decision": "escalate"} for name in ("a", "b", "c")]
        rounds = [{"index": 1, "actions": [_fix("leak"), *held]}, {"index": 2, "actions": [_fix("leak")]}]

        errors = loop.validate_actions(loaded.payload, {"schema_version": 3, "rounds": rounds}, loaded.prior)

        assert [error for error in errors if "occurrence" in error] == [
            "round-2-linked-third-occurrence-needs-user-decision:leak"
        ]

    def test_archived_replay_keeps_the_single_run_count(self, tmp_path: Path, loop: ModuleType) -> None:
        """A result accepted before linked runs were counted stays readable, so a later run can continue from it."""
        ledger = _chain(tmp_path, loop, [[_recurring("leak")]], [[_recurring("leak")]], [[_recurring("leak")]])

        assert _action_errors(loop, ledger, _fix("leak", cause=False), linked_repeats=False) == []

    @pytest.mark.parametrize("archived", [pytest.param(True, id="archived"), pytest.param(False, id="new-result")])
    def test_result_check_counts_linked_runs_for_new_results_only(
        self, tmp_path: Path, loop: ModuleType, archived: bool
    ) -> None:
        """The result validator refuses the plain third fix in a new result and still reads an accepted older one."""
        ledger = _chain(tmp_path, loop, [[_recurring("leak")]], [[_recurring("leak")]], [[_recurring("leak")]])
        record = {"schema_version": 3, "rounds": [{"index": 1, "actions": [_fix("leak")]}]}
        ledger.with_name("loop-actions.json").write_text(json.dumps(record), encoding="utf-8")
        load_shared_validator()  # puts the validator's own import folders on the path
        validator = load_module("codex_rig_linked_repeat_result", _SCRIPT.with_name("review_evidence_validation.py"))
        loaded = validator.read_ledger(ledger)
        result = {"metadata": {"action_contract_version": 3}}

        if archived:
            validator._validate_loop_actions(result, ledger.parent, loaded, archived=True)
        else:
            with pytest.raises(SystemExit, match=f"{self._NEEDS_DECISION}leak"):
                validator._validate_loop_actions(result, ledger.parent, loaded)

    def test_command_line_refuses_the_plain_third_fix(self, tmp_path: Path, loop: ModuleType) -> None:
        """The ordinary ``--actions`` call follows the link by itself."""
        ledger = _chain(tmp_path, loop, [[_recurring("leak")]], [[_recurring("leak")]], [[_recurring("leak")]])
        actions = ledger.with_name("loop-actions.json")
        record = {"schema_version": 3, "rounds": [{"index": 1, "actions": [_fix("leak")]}]}
        actions.write_text(json.dumps(record), encoding="utf-8")

        result = _cli(ledger, "--actions", str(actions))

        assert result.returncode == 1
        assert f"{self._NEEDS_DECISION}leak" in result.stdout + result.stderr


class TestLoopEnd:
    """A loop that stopped improving ends, however many linked runs it is spread over."""

    @staticmethod
    def _runs(*scores: int) -> list[list[list[dict]]]:
        """Build one run per score, each with that many new low findings and the ones of the run before closed."""
        runs, before = [], []
        for number, score in enumerate(scores):
            fresh = [{**_finding(f"r{number}-{one}"), "tier": "low"} for one in range(score)]
            runs.append([[*(_closed(one) for one in before), *fresh]])
            before = [*(_closed(one) for one in before), *fresh]
        return runs

    @staticmethod
    def _chain_of_snapshots(
        tmp_path: Path, loop: ModuleType, runs: Sequence[list[list[dict]]], digests: Sequence[int] = range(9)
    ) -> Path:
        """Link the runs in order, each with a review of source that changed since the run before."""
        link, path = None, tmp_path
        for number, (findings,) in enumerate(runs):
            snapshot = {"revision": f"r{number}", "diff_digest": f"{digests[number]:064x}"}
            path = _write(tmp_path / f"run-{number}", [{**_round(1, findings), "snapshot": snapshot}], link=link)
            header = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps({**header, "current_snapshot": snapshot}), encoding="utf-8")
            link = (f"../run-{number}/loop-ledger.json", loop.ledger_digest(path))
        return path

    def test_second_look_at_the_same_source_ends_nothing(self, tmp_path: Path, loop: ModuleType) -> None:
        """Without a change in between, an equal score does not say that fixes fail, whatever the revision is called."""
        runs = [[_finding("a")]], [[_finding("a")]]
        path = self._chain_of_snapshots(tmp_path, loop, runs, digests=(7, 7))
        result = _cli(path, "--progress")
        assert (result.returncode, "Loop over: " in result.stderr) == (0, False), result.stderr

    def test_continuation_without_a_round_shows_that_the_loop_ended(self, tmp_path: Path, loop: ModuleType) -> None:
        """The end is visible before a review is paid for that the helper would refuse."""
        prior = self._chain_of_snapshots(tmp_path, loop, self._runs(8, 8))
        link = ("../" + prior.parent.name + "/loop-ledger.json", loop.ledger_digest(prior))
        result = _cli(_write(tmp_path / "next", [], schema=4, link=link), "--progress")
        assert "Loop over: round 2 is plateau (16 to 16)" in result.stderr

    def test_round_without_independent_review_ends_nothing(self, tmp_path: Path, loop: ModuleType) -> None:
        """Such a round completes nothing, so its score says nothing about the loop."""
        (first,), (second,) = self._runs(5, 6)
        rounds = [_round(1, first), {**_round(2, second), "reviewer": {"identity": "x", "independent": False}}]
        for number, record in enumerate(rounds):
            record["snapshot"] = {"revision": f"r{number}", "diff_digest": f"{number:064x}"}
        result = _cli(_write(tmp_path / "run", rounds), "--progress")
        assert ("| 1 | " in result.stderr, "Loop over: " in result.stderr) == (True, False), result.stderr

    def test_returned_finding_is_asked_for_its_origin_across_a_link(self, tmp_path: Path, loop: ModuleType) -> None:
        """The first round of a continuation has a round before it too."""
        first = [_finding("back"), _finding("stayed")]
        prior = _write(tmp_path / "prior-run", [_round(1, first), _round(2, [_closed(first[0]), first[1]])])
        ledger = _write(tmp_path / "run", [], link=("../prior-run/loop-ledger.json", loop.ledger_digest(prior)))
        ledger.with_name("loop-rounds.jsonl.rec").write_text(json.dumps(_round(1, first)), encoding="utf-8")
        warned = [line for line in _cli(ledger, "--append").stderr.splitlines() if "origin-missing" in line]
        assert warned == ["warning: round-1-finding-origin-missing:back"]

    @pytest.mark.parametrize(
        ("scores", "over"),
        [
            pytest.param((8, 5, 6), "round 3 is nonconverging (10 to 12)", id="rises"),
            pytest.param((8, 8), "round 2 is plateau (16 to 16)", id="stays"),
            pytest.param((8, 7, 6), "round 3 is plateau (14 to 12)", id="falls-too-slowly-twice"),
            pytest.param((8, 5, 2), "", id="converges"),
        ],
    )
    def test_no_full_review_follows_a_loop_that_ended(
        self, tmp_path: Path, loop: ModuleType, scores: tuple[int, ...], over: str
    ) -> None:
        """A new linked run does not start the comparison again, but a check of the last change stays possible."""
        *earlier, last = self._runs(*scores, 1)
        prior = self._chain_of_snapshots(tmp_path, loop, earlier)
        assert ("Loop over: " + over in _cli(prior, "--progress").stderr) is bool(over)
        link = ("../" + prior.parent.name + "/loop-ledger.json", loop.ledger_digest(prior))
        for scope, refused in (("full", bool(over)), ("delta", False)):
            ledger = _write(tmp_path / scope, [], schema=4, link=link)
            staged = json.dumps({**_round(1, last[0]), "scope": scope})
            ledger.with_name("loop-rounds.jsonl.rec").write_text(staged, encoding="utf-8")
            result = _cli(ledger, "--append")
            assert ("loop-over:" in result.stderr, result.returncode) == (refused, int(refused)), result.stderr


class TestLinkedProgress:
    """What the progress output of a linked continuation tells about the whole chain."""

    def test_one_table_numbers_every_linked_round(self, tmp_path: Path, loop: ModuleType) -> None:
        """A continuation shows the rounds before it, and a finding carried over counts as old."""
        ledger = _linked(tmp_path, loop, [_round(1, [_finding("carried"), _finding("fresh")])])
        lines = _cli(ledger, "--progress").stderr.splitlines()
        rows = [line for line in lines if line.startswith("| ") and line[2].isdigit()]
        assert [row.split(" | ")[0] for row in rows] == ["| 1", "| 2"]
        assert rows[1].split(" | ")[3] == "1 + 1"
        assert sum(line.startswith("| Iteration ") for line in lines) == 1
        assert any("prior-run = 1, run = 2" in line for line in lines)

    def test_repeats_above_limit_name_components_due_for_redesign(self, tmp_path: Path, loop: ModuleType) -> None:
        """The first round of a continuation triggers the redesign too, with no earlier round of its own."""
        place = ["component: parser", "class: bounds"]
        before, after = _finding("first route"), _finding("second route")
        before["evidence"] += place
        after["evidence"] += place
        prior = _write(tmp_path / "prior-run", [_round(1, [before])])
        link = ("../prior-run/loop-ledger.json", loop.ledger_digest(prior))
        ledger = _write(tmp_path / "run", [_round(1, [_closed(before), after])], link=link)
        lines = _cli(ledger, "--progress").stderr.splitlines()
        assert any(line.startswith("Redesign due after round 2: ") for line in lines)
        assert "- parser: 1 open, weight 6 (bounds)" in lines

    def test_every_run_of_a_long_chain_is_shown(self, tmp_path: Path, loop: ModuleType) -> None:
        """The third run shows the rounds of the first one too, with the numbers of all ledgers."""
        names = ("a", "b", "c")
        first = [[_finding(name) for name in names], [_finding("a"), _finding("b"), _closed(_finding("c"))]]
        closed = [_closed(_finding(name)) for name in names[1:]]
        ledger = _chain(tmp_path, loop, first, [[_finding("a"), *closed]], [[_finding("a"), *closed, _finding("d")]])
        rows = [
            line for line in _cli(ledger, "--progress").stderr.splitlines() if line[:3] in ("| 1", "| 2", "| 3", "| 4")
        ]
        high = [row.split(" | ")[3] for row in rows]
        assert ([row.split(" | ")[0] for row in rows], high) == (
            ["| 1", "| 2", "| 3", "| 4"],
            ["0 + 3", "2 + 0", "1 + 0", "1 + 1"],
        )

    @pytest.mark.parametrize(
        ("repeats", "due"), [pytest.param(6, False, id="at-the-limit"), pytest.param(7, True, id="above-the-limit")]
    )
    def test_repeat_limit_holds_across_a_link(self, tmp_path: Path, loop: ModuleType, repeats: int, due: bool) -> None:
        """Six repeats of forty open findings are within 15%, seven are not."""
        names = [f"finding-{number}" for number in range(40)]
        after = [_finding(name) if number < repeats else _closed(_finding(name)) for number, name in enumerate(names)]
        ledger = _chain(tmp_path, loop, [[_finding(name) for name in names]], [after])
        result = _cli(ledger, "--progress")
        assert (result.returncode, "Redesign due after round 2: " in result.stderr) == (0, due)

    def test_first_repeat_after_a_clean_round_trips_no_limit(self, tmp_path: Path, loop: ModuleType) -> None:
        """Nothing was open before, so there is no share that could be too large."""
        ledger = _chain(tmp_path, loop, [[_finding("a")], [_closed(_finding("a"))]], [[_finding("a")]])
        result = _cli(ledger, "--progress")
        assert (result.returncode, "Redesign due" in result.stderr) == (0, False)
        assert "no ratio, the comparable round had no open findings" in result.stderr

    def test_component_without_class_names_its_group(self, tmp_path: Path, loop: ModuleType) -> None:
        """Two repeats of one component are one group, whatever else the findings leave out."""
        findings = [_finding("a"), _finding("b")]
        for finding in findings:
            finding["evidence"] = [*finding["evidence"], "component: Parser"]
        ledger = _chain(tmp_path, loop, [findings], [findings])
        lines = _cli(ledger, "--progress").stderr.splitlines()
        assert [line for line in lines if line.startswith("- ")] == ["- parser: 2 open, weight 12"]

    def test_every_repeating_component_is_named_heaviest_first(self, tmp_path: Path, loop: ModuleType) -> None:
        """An old problem of the original change is named with the others, although no share counts it."""
        findings = [_finding("a"), _finding("b"), _finding("c")]
        findings[1]["tier"] = findings[2]["tier"] = "low"
        for finding, place in zip(findings, ("parser", "writer", "writer"), strict=True):
            finding["evidence"] = [*finding["evidence"], f"component: {place}"]
        findings[1]["evidence"].append("origin: original-change (same text before)")
        ledger = _chain(tmp_path, loop, [findings], [findings])
        lines = _cli(ledger, "--progress").stderr.splitlines()
        named = [line for line in lines if line.startswith("- ")]
        assert named == ["- parser: 1 open, weight 6", "- writer: 2 open, weight 4"]

    def test_full_round_is_compared_with_the_last_full_one(self, tmp_path: Path, loop: ModuleType) -> None:
        """A small round over a part of the change in between does not become the base."""
        names = [f"finding-{number}" for number in range(20)]
        some = [_finding(name) if number < 2 else _closed(_finding(name)) for number, name in enumerate(names)]
        rounds = [_round(1, [_finding(name) for name in names]), _round(2, some), _round(3, some)]
        rounds = [{**one, "scope": scope} for one, scope in zip(rounds, ("full", "delta", "full"), strict=True)]
        result = _cli(_write(tmp_path / "run", rounds, schema=4), "--progress")
        assert result.returncode == 0, result.stderr
        assert "Shares round 3 (full, vs round 1): OLD 2/20 (10.0%)" in result.stderr
        assert "Redesign due" not in result.stderr

    def test_component_due_again_is_marked(self, tmp_path: Path, loop: ModuleType) -> None:
        """A component that is due again is not offered as if it were the first time."""
        finding = _finding("a")
        finding["evidence"] = [*finding["evidence"], "component: parser"]
        ledger = _chain(tmp_path, loop, [[finding]], [[finding]], [[finding]])
        lines = _cli(ledger, "--progress").stderr.splitlines()
        assert [line for line in lines if line.startswith("- ")] == [
            "- parser: 1 open, weight 6; named before in round 2: remove or accept as a limit, no further patch"
        ]

    def test_only_the_heaviest_components_are_due(self, tmp_path: Path, loop: ModuleType) -> None:
        """A list of every component would name no priority."""
        findings = [_finding(name) for name in "abcd"]
        for finding, tier in zip(findings, ("low", "high", "medium", "critical"), strict=True):
            finding |= {"tier": tier, "evidence": [*finding["evidence"], f"component: {tier}"]}
        lines = _cli(_chain(tmp_path, loop, [findings], [findings]), "--progress").stderr.splitlines()
        assert [line.split(":")[0] for line in lines if line.startswith("- ")] == ["- critical", "- high", "- medium"]

    def test_defect_of_a_fix_counts_although_the_problem_is_known(self, tmp_path: Path, loop: ModuleType) -> None:
        """A finding that a fix brought back is a repeat and a damage by a fix; one that stayed open is only a
        repeat."""
        origins = {
            "back": "resolver-edit",
            "back too": "resolver-edit",
            "older": "earlier-snapshot",
            "unexplained": None,
            "stayed": "resolver-edit",
        }
        first = [_finding(name) for name in origins]
        first[0]["evidence"] = [*first[0]["evidence"], "origin: original-change (proof)"]
        second = [*(_closed(one) for one in first[:-1]), first[-1]]
        third = [{**one, "evidence": [*one["evidence"]]} for one in first]
        for finding, origin in zip(third, origins.values(), strict=True):
            finding["evidence"] += [f"origin: {origin} (proof)"] if origin else []
        result = _cli(_chain(tmp_path, loop, [first, second], [third]), "--progress")
        assert "OLD 5/1 (500.0%), INDUCED 2/1 (200.0%), MISSED 2/1 (200.0%)" in result.stderr

    def test_older_round_no_longer_asks_for_a_redesign(self, tmp_path: Path, loop: ModuleType) -> None:
        """Only the newest round decides, and only its own append announces it."""
        ledger = _chain(tmp_path, loop, [[_finding("a")]], [[_finding("a")], [_closed(_finding("a"))]])
        result = _cli(ledger, "--progress")
        assert (result.returncode, "Redesign due" in result.stderr) == (0, False)
        assert " recorded: " not in result.stderr

    def test_run_without_scopes_is_compared_as_full(self, tmp_path: Path, loop: ModuleType) -> None:
        """A loop begun before review scopes existed still triggers the redesign when everything repeats."""
        prior = _write(tmp_path / "prior-run", [_round(1, [_finding("a")])], schema=3)
        link = ("../prior-run/loop-ledger.json", loop.ledger_digest(prior))
        ledger = _write(tmp_path / "run", [{**_round(1, [_finding("a")]), "scope": "full"}], schema=4, link=link)
        result = _cli(ledger, "--progress")
        assert result.returncode == 0, result.stderr
        assert "Redesign due after round 2: " in result.stderr

    def test_new_findings_alone_need_no_redesign(self, tmp_path: Path, loop: ModuleType) -> None:
        """A closed finding and an unrelated new one are no repeat."""
        ledger = _linked(tmp_path, loop, [_round(1, [_closed(_finding("carried")), _finding("fresh")])])
        result = _cli(ledger, "--progress")
        assert (result.returncode, "Redesign due" in result.stderr) == (0, False)

    def test_omitted_prior_finding_keeps_the_table(self, tmp_path: Path, loop: ModuleType) -> None:
        """A run that dropped a finding of the run before still gets its table, with the gap named."""
        ledger = _linked(tmp_path, loop, [_round(1, [_finding("fresh")])])
        result = _cli(ledger, "--progress")
        assert result.returncode == 0, result.stderr
        assert "| 1 | " in result.stderr
        assert "| 2 | " in result.stderr
        assert "Reconciliation round 2: not possible" in result.stderr
