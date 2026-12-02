"""Check how the ledger helper reads a ledger and follows its prior link, and when it lets a schema-2 loop record.

Every fixture is a small synthetic ledger written inside the test. The helper is exercised in process for its loader
functions and through its real command line for ``--append``. The reading rules covered here:

- the digest a caller checks and the findings it validates come from one read of the same bytes;
- an evidence origin naming another prior ledger is refused before anything past the header is read;
- the prior link is a relative path whose every component resolves the same way on POSIX and Windows hosts;
- a link target must be a bounded regular file, never a symlink, a directory or a FIFO, and link chains are bounded;
- a round log with CRLF line ends loads, and the identity digest of every schema keeps its exact framing;
- a new loop records at schema 3: the first round of a schema-2 header is refused, an existing schema-2 loop grows.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import ModuleType
from typing import Any

import pytest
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
