"""Check the finding entries (``found:``, ``evidence:``, ``why:``) and the prior-ledger link of ledger schema 3.

Every fixture is a small synthetic ledger built inside the test: a schema-2 prior ledger with one open and one closed
signature, and schema-3 ledgers that either stand alone or link that prior ledger. The ledger helper is exercised
through its real command line wherever it can be, and in process for ``append_round``. The two challenge-resolve callers
that used to load a ledger without its prior (``chunk_diff.py`` and ``validate_evidence.py``) are driven through their
public planning command and their prior-lineage loader.
"""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from _modules import load_module

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
LEDGER_SCRIPT = PLUGIN_ROOT / "shared" / "adversarial_loop.py"
CHALLENGE_DIRECTORY = PLUGIN_ROOT / "skills" / "challenge-resolve"
CHUNKER = CHALLENGE_DIRECTORY / "chunk_diff.py"
EVIDENCE_VALIDATOR = CHALLENGE_DIRECTORY / "validate_evidence.py"

_SNAPSHOT = {"revision": "HEAD", "diff_digest": "a" * 64}
_PRIOR_RELATIVE = "../prior-run/loop-ledger.json"
_ENTRY_PREFIXES = ("found", "evidence", "why")
_MISSING_CODES = {name: f"finding-missing-{name}" for name in _ENTRY_PREFIXES}

#: Final occurrence of the open signature in the prior ledger.
PRIOR_OPEN = {
    "signature": "guard-missing",
    "tier": "high",
    "structural": False,
    "disposition": "open",
    "evidence": ["Guard still missing"],
}
#: Final occurrence of the closed signature in the prior ledger.
PRIOR_CLOSED = {
    "signature": "cache-stale",
    "tier": "medium",
    "structural": False,
    "disposition": "verified-fixed",
    "evidence": ["closure proof"],
}


def _entries(*names: str) -> list[str]:
    """Build the finding entries named in ``names`` with non-blank text."""
    return [f"{name}: {name} text for the finding" for name in names]


def _full_entries() -> list[str]:
    """Build all three finding entries."""
    return _entries(*_ENTRY_PREFIXES)


def _finding(base: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """Return a copy of a recorded finding with some fields replaced."""
    return {**copy.deepcopy(base), **changes}


def _round(index: int, findings: list[dict[str, Any]]) -> dict[str, Any]:
    """Build one declared independent review of the shared snapshot."""
    return {
        "index": index,
        "reviewer": {"identity": "independent-reviewer", "independent": True},
        "snapshot": dict(_SNAPSHOT),
        "report_path": f"reports/review-{index}.json",
        "findings": findings,
    }


def _write_run(
    directory: Path,
    rounds: list[dict[str, Any]],
    *,
    schema: int,
    link: tuple[str, str] | None = None,
) -> Path:
    """Write a ledger header (with an optional prior link) and its round log, and return the header path."""
    directory.mkdir(parents=True, exist_ok=True)
    header: dict[str, Any] = {
        "schema_version": schema,
        "implementation_author": "implementation-author",
        "current_snapshot": dict(_SNAPSHOT),
    }
    if link is not None:
        header["prior_ledger"], header["prior_ledger_digest"] = link
    ledger = directory / "loop-ledger.json"
    ledger.write_text(json.dumps(header, sort_keys=True), encoding="utf-8", newline="\n")
    lines = "".join(json.dumps(record, sort_keys=True) + "\n" for record in rounds)
    directory.joinpath("loop-rounds.jsonl").write_text(lines, encoding="utf-8", newline="\n")
    return ledger


def _prior_run(tmp_path: Path, *, schema: int = 2) -> Path:
    """Write a prior ledger with one open signature and one that closes in its final round."""
    first = [_finding(PRIOR_OPEN), _finding(PRIOR_CLOSED, disposition="open", evidence=[])]
    second = [_finding(PRIOR_OPEN), _finding(PRIOR_CLOSED)]
    if schema == 3:
        first = [_with_entries(finding) for finding in first]
        second = [_with_entries(finding) for finding in second]
    return _write_run(tmp_path / "prior-run", [_round(1, first), _round(2, second)], schema=schema)


def _new_run(tmp_path: Path, findings: list[dict[str, Any]], *, digest: str | None = None) -> Path:
    """Write a schema-3 ledger of one round that links the prior ledger, and return its header path."""
    prior = _prior_run(tmp_path)
    link = (_PRIOR_RELATIVE, digest or _digest(prior))
    return _write_run(tmp_path / "run", [_round(1, findings)], schema=3, link=link)


def _unlinked_run(tmp_path: Path, findings: list[dict[str, Any]]) -> Path:
    """Write a schema-3 ledger of one round that has no prior link."""
    return _write_run(tmp_path / "run", [_round(1, findings)], schema=3)


def _digest(ledger: Path) -> str:
    """Return the identity digest the helper records for a ledger on disk."""
    return _loop().ledger_digest(ledger)


def _loop() -> ModuleType:
    """Load the standalone helper without installation."""
    return load_module("codex_rig_finding_entries_loop", LEDGER_SCRIPT)


def _carried() -> list[dict[str, Any]]:
    """Return both prior signatures exactly as the prior ledger's final round records them."""
    return [_finding(PRIOR_OPEN), _finding(PRIOR_CLOSED)]


def _cli(ledger: Path, *flags: str) -> subprocess.CompletedProcess[str]:
    """Run the real helper command line on one ledger header."""
    return subprocess.run(
        [sys.executable, str(LEDGER_SCRIPT), "--ledger", str(ledger), *flags],
        capture_output=True,
        text=True,
        check=False,
    )


def _error_texts(result: subprocess.CompletedProcess[str]) -> list[str]:
    """Return the error strings the helper reported on stderr, or the raw stderr when it printed none."""
    errors: list[str] = []
    for line in result.stderr.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and isinstance(record.get("errors"), list):
            errors.extend(str(item) for item in record["errors"])
    return errors or [result.stderr]


def _assert_accepted(result: subprocess.CompletedProcess[str]) -> None:
    """Assert the helper validated the ledger and printed its summary."""
    assert result.returncode == 0, f"expected the ledger to validate, got stderr: {result.stderr}"
    assert json.loads(result.stdout)["status"] != "invalid", result.stdout


def _assert_refused(
    result: subprocess.CompletedProcess[str], present: tuple[str, ...], absent: tuple[str, ...] = ()
) -> None:
    """Assert the helper refused the ledger and named every code in ``present`` and none in ``absent``."""
    errors = _error_texts(result)
    joined = "\n".join(errors)
    assert result.returncode == 1, f"expected a refusal naming {present}, got exit {result.returncode}: {result.stdout}"
    for code in present:
        assert code in joined, f"expected error code {code!r} among {errors}"
    for code in absent:
        assert code not in joined, f"unexpected error code {code!r} among {errors}"


def _stage(ledger: Path, record: dict[str, Any]) -> Path:
    """Stage one round beside the header the way the lifecycle owner does, and return the staged path."""
    staged = ledger.with_name("loop-rounds.jsonl.rec")
    staged.write_text(json.dumps(record, indent=2), encoding="utf-8", newline="\n")
    return staged


def _append_header(tmp_path: Path, *, digest: str | None = None) -> Path:
    """Write a linked schema-3 header with no completed round, ready for a staged first round."""
    prior = _prior_run(tmp_path, schema=3)
    origin = _origin(prior)
    if digest is not None:
        origin["prior_ledger_sha256"] = digest
    ledger = _write_run(tmp_path / "run", [], schema=3, link=(_PRIOR_RELATIVE, origin["prior_ledger_sha256"]))
    ledger.with_name("loop-evidence.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")
    return ledger


# A changed occurrence against the prior ledger: its replacement findings and the sibling left unchanged.
_CHANGED_VARIANTS = [
    pytest.param(
        _finding(PRIOR_OPEN, evidence=[*PRIOR_OPEN["evidence"], "Seen again in the new snapshot"]),
        PRIOR_CLOSED["signature"],
        id="changed-evidence",
    ),
    pytest.param(
        _finding(PRIOR_CLOSED, disposition="open", evidence=["Regression observed"]),
        PRIOR_OPEN["signature"],
        id="reopened-new-evidence",
    ),
    pytest.param(
        _finding(PRIOR_CLOSED, disposition="open"),
        PRIOR_OPEN["signature"],
        id="reopened-same-evidence",
    ),
]


def _with_replacement(replacement: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the carried findings with the one named like ``replacement`` swapped for it."""
    return [replacement if item["signature"] == replacement["signature"] else item for item in _carried()]


def _with_entries(finding: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a finding whose evidence also carries all three entries."""
    return _finding(finding, evidence=[*finding["evidence"], *_full_entries()])


def _bound_errors(ledger: Path) -> list[str]:
    """Validate a schema-3 ledger whose supplied origin authorizes its legacy prior."""
    origin = _origin(ledger.parent.parent / "prior-run" / "loop-ledger.json")
    loop = _loop()
    loaded = loop.read_ledger(ledger, origin=origin)
    return loop.validate_ledger(loaded.payload, loaded.prior)


class TestSchemaThreeControl:
    """A schema-3 ledger without a prior link validates only when every finding carries its three entries."""

    def test_complete_entries_validate(self, tmp_path: Path) -> None:
        """A standalone schema-3 ledger whose open and closed findings carry all three entries is valid.

        This is the control for every refusal below: the same ledger shape, with the entries intact, must be accepted.
        """
        findings = [
            _finding(PRIOR_OPEN, evidence=[*PRIOR_OPEN["evidence"], *_full_entries()]),
            _finding(PRIOR_CLOSED, evidence=[*PRIOR_CLOSED["evidence"], *_full_entries()]),
        ]

        _assert_accepted(_cli(_unlinked_run(tmp_path, findings)))

    @pytest.mark.parametrize("missing", _ENTRY_PREFIXES)
    def test_absent_entry_is_named(self, tmp_path: Path, missing: str) -> None:
        """A finding with two of the three entries is refused with the code of the one it lacks, and only that one."""
        present = tuple(name for name in _ENTRY_PREFIXES if name != missing)
        findings = [_finding(PRIOR_OPEN, evidence=_entries(*present))]

        result = _cli(_unlinked_run(tmp_path, findings))

        others = tuple(code for name, code in _MISSING_CODES.items() if name != missing)
        _assert_refused(result, (_MISSING_CODES[missing],), absent=others)

    @pytest.mark.parametrize("blank", _ENTRY_PREFIXES)
    def test_blank_entry_counts_as_absent(self, tmp_path: Path, blank: str) -> None:
        """An entry whose text is blank is no entry: ``invariant:`` evidence is held to the same non-blank rule."""
        entries = [f"{name}:   " if name == blank else f"{name}: text" for name in _ENTRY_PREFIXES]
        findings = [_finding(PRIOR_OPEN, evidence=entries)]

        result = _cli(_unlinked_run(tmp_path, findings))

        _assert_refused(result, (_MISSING_CODES[blank],))

    @pytest.mark.parametrize("blank", ["\ufeff", "\u0085", "\ufeff\u0085 \ufeff"])
    def test_unicode_blank_entry_counts_as_absent(self, tmp_path: Path, blank: str) -> None:
        """A finding entry consisting only of Unicode whitespace and BOMs is absent."""
        findings = [_finding(PRIOR_OPEN, evidence=[f"found:{blank}", *_entries("evidence", "why")])]

        result = _cli(_unlinked_run(tmp_path, findings))

        _assert_refused(result, (_MISSING_CODES["found"],))

    def test_finding_without_any_entry_names_all_three(self, tmp_path: Path) -> None:
        """A finding with plain evidence prose and no entry is refused for each of the three missing entries."""
        findings = [_finding(PRIOR_OPEN, evidence=["Free prose evidence only"])]

        result = _cli(_unlinked_run(tmp_path, findings))

        _assert_refused(result, tuple(_MISSING_CODES.values()))

    def test_unlinked_ledger_exempts_nothing(self, tmp_path: Path) -> None:
        """Without a prior link, findings that look carried still need entries: there is no prior to compare with."""
        result = _cli(_unlinked_run(tmp_path, _carried()))

        _assert_refused(result, tuple(_MISSING_CODES.values()))


class TestLinkedOccurrences:
    """With a bound prior link, only an unchanged repeat of the latest earlier occurrence may omit entries."""

    def test_unchanged_open_and_closed_occurrences_need_no_entries(self, tmp_path: Path) -> None:
        """Both prior signatures carried exactly as the prior ledger's final round recorded them are accepted."""
        assert _bound_errors(_new_run(tmp_path, _carried())) == []

    @pytest.mark.parametrize("closed", ["verified-fixed", "rejected"])
    def test_closing_an_entry_free_occurrence_requires_entries(self, tmp_path: Path, closed: str) -> None:
        """A linked open finding cannot close with the previous entry-free evidence."""
        ledger = _new_run(tmp_path, _with_replacement(_finding(PRIOR_OPEN, disposition=closed)))
        assert _bound_errors(ledger) == [
            f"round-1-{code}:{PRIOR_OPEN['signature']}" for code in _MISSING_CODES.values()
        ]

    @pytest.mark.parametrize("schema", [1, 2])
    def test_originless_reads_and_cli_never_inherit_legacy_exemptions(self, tmp_path: Path, schema: int) -> None:
        """The standalone loader and both CLI modes refuse links to legacy history without a declared continuation."""
        prior = _prior_run(tmp_path)
        if schema == 1:
            data = _loop().load_ledger(prior)
            prior.write_text(json.dumps({**data, "schema_version": 1}), encoding="utf-8")
        link = (_PRIOR_RELATIVE, _digest(prior))
        record = _round(1, _carried())
        ledger = _write_run(tmp_path / "run", [record], schema=3, link=link)
        log = ledger.with_name("loop-rounds.jsonl")
        loop = _loop()
        with pytest.raises(ValueError, match=r"^prior-link-without-continuation$"):
            loop.read_ledger(ledger)
        _assert_refused(_cli(ledger, "--require-clean"), ("prior-link-without-continuation",))
        log.unlink()
        staged = _stage(ledger, record)
        _assert_refused(_cli(ledger, "--append"), ("prior-link-without-continuation",))
        assert not log.exists()
        assert staged.exists()

    @pytest.mark.parametrize(("replacement", "unchanged"), _CHANGED_VARIANTS)
    def test_changed_occurrence_without_entries_is_refused(
        self, tmp_path: Path, replacement: dict[str, Any], unchanged: str
    ) -> None:
        """A changed or reopened occurrence is refused for all three entries, and its unchanged sibling stays exempt."""
        errors = _bound_errors(_new_run(tmp_path, _with_replacement(replacement)))

        assert errors == [f"round-1-{code}:{replacement['signature']}" for code in _MISSING_CODES.values()]
        assert not any(unchanged in error for error in errors)

    def test_new_signature_without_entries_is_refused(self, tmp_path: Path) -> None:
        """A signature the prior ledger never recorded is new, so it carries the entries like any first report."""
        newcomer = {"signature": "queue-unbounded", "tier": "medium", "structural": False, "disposition": "open"}
        findings = [*_carried(), {**newcomer, "evidence": []}]

        errors = _bound_errors(_new_run(tmp_path, findings))

        assert errors == [f"round-1-{code}:{newcomer['signature']}" for code in _MISSING_CODES.values()]

    def test_reopen_after_an_in_ledger_close_is_refused(self, tmp_path: Path) -> None:
        """A signature this ledger closed in an earlier round is new evidence when it comes back open."""
        link = (_PRIOR_RELATIVE, _digest(_prior_run(tmp_path)))
        reopened = _finding(PRIOR_OPEN)
        closed = _with_entries(_finding(PRIOR_OPEN, disposition="verified-fixed"))
        sibling = _finding(PRIOR_CLOSED)
        rounds = [_round(1, [reopened, sibling]), _round(2, [closed, sibling]), _round(3, [reopened, sibling])]

        errors = _bound_errors(_write_run(tmp_path / "run", rounds, schema=3, link=link))

        assert errors == [f"round-3-{code}:{reopened['signature']}" for code in _MISSING_CODES.values()]

    @pytest.mark.parametrize(("replacement", "unchanged"), _CHANGED_VARIANTS)
    def test_changed_occurrence_with_entries_is_accepted(
        self, tmp_path: Path, replacement: dict[str, Any], unchanged: str
    ) -> None:
        """The same changed or reopened occurrences validate once they carry found, evidence and why."""
        assert unchanged  # the sibling is left exactly as the prior ledger recorded it
        findings = _with_replacement(_with_entries(replacement))

        assert _bound_errors(_new_run(tmp_path, findings)) == []

    def test_new_signature_with_entries_is_accepted(self, tmp_path: Path) -> None:
        """A new signature that carries all three entries validates beside the unchanged carried ones."""
        newcomer = {"signature": "queue-unbounded", "tier": "medium", "structural": False, "disposition": "open"}
        findings = [*_carried(), {**newcomer, "evidence": _full_entries()}]

        assert _bound_errors(_new_run(tmp_path, findings)) == []


class TestPriorLinkDigest:
    """The link binds the exact prior ledger: a digest that does not match its current files is refused."""

    def test_wrong_digest_is_refused(self, tmp_path: Path) -> None:
        """A header whose recorded digest is not the prior ledger's digest fails as ``prior-ledger-digest-mismatch``."""
        wrong_digest = "0" * 64
        ledger = _new_run(tmp_path, _carried(), digest=wrong_digest)
        origin = _origin(tmp_path / "prior-run" / "loop-ledger.json") | {"prior_ledger_sha256": wrong_digest}
        ledger.with_name("loop-evidence.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")

        result = _cli(ledger)

        _assert_refused(result, ("prior-ledger-digest-mismatch",))

    def test_prior_changed_after_linking_is_refused(self, tmp_path: Path) -> None:
        """Re-serializing the prior round log after the link was recorded changes its digest and is refused.

        The prior ledger's findings are identical; only whitespace in its round log differs, which the identity digest
        covers byte for byte.
        """
        ledger = _new_run(tmp_path, _carried())
        _declare_continuation(ledger, tmp_path / "prior-run" / "loop-ledger.json")
        prior_log = tmp_path / "prior-run" / "loop-rounds.jsonl"
        records = [json.loads(line) for line in prior_log.read_text(encoding="utf-8").splitlines()]
        prior_log.write_text(
            "".join(json.dumps(record, separators=(",", ":")) + "\n" for record in records),
            encoding="utf-8",
            newline="\n",
        )

        _assert_refused(_cli(ledger), ("prior-ledger-digest-mismatch",))

    def test_append_refuses_a_wrong_digest_and_writes_nothing(self, tmp_path: Path) -> None:
        """Staging a round against a mismatched link is refused by ``--append`` and leaves the round log empty."""
        ledger = _append_header(tmp_path, digest="0" * 64)
        _stage(ledger, _round(1, _carried()))

        result = _cli(ledger, "--append")

        _assert_refused(result, ("prior-ledger-digest-mismatch",))
        assert ledger.with_name("loop-rounds.jsonl").read_bytes() == b""


class TestAppendLinkedFindings:
    """``append_round`` and ``--append`` apply the unchanged-occurrence rule against the linked prior ledger."""

    def test_append_round_accepts_unchanged_carried_findings(self, tmp_path: Path) -> None:
        """Appending a first round that carries both prior signatures unchanged succeeds and records one round line."""
        ledger = _append_header(tmp_path)
        staged = _stage(ledger, _round(1, [_with_entries(finding) for finding in _carried()]))

        errors = _loop().append_round(ledger)

        assert errors == [], f"expected the carried round to append, got {errors}"
        assert len(ledger.with_name("loop-rounds.jsonl").read_text(encoding="utf-8").splitlines()) == 1
        assert not staged.exists()

    def test_append_cli_refuses_a_changed_occurrence_without_entries(self, tmp_path: Path) -> None:
        """A staged round that reopens the closed signature with no entries is refused and nothing is appended."""
        ledger = _append_header(tmp_path)
        reopened = _finding(PRIOR_CLOSED, disposition="open", evidence=["Regression observed"])
        _stage(ledger, _round(1, [_with_entries(PRIOR_OPEN), reopened]))

        result = _cli(ledger, "--append")

        _assert_refused(result, tuple(_MISSING_CODES.values()))
        assert ledger.with_name("loop-rounds.jsonl").read_bytes() == b""

    def test_append_cli_accepts_a_changed_occurrence_with_entries(self, tmp_path: Path) -> None:
        """The same reopened signature appends once it carries found, evidence and why."""
        ledger = _append_header(tmp_path)
        reopened = _finding(PRIOR_CLOSED, disposition="open", evidence=["Regression observed", *_full_entries()])
        _stage(ledger, _round(1, [_with_entries(PRIOR_OPEN), reopened]))

        result = _cli(ledger, "--append")

        assert result.returncode == 0, result.stderr
        assert len(ledger.with_name("loop-rounds.jsonl").read_text(encoding="utf-8").splitlines()) == 1


class TestEarlierSchemasStayReadable:
    """Schemas 2 and 1 keep loading, validating and digesting, and they never require the new entries."""

    def test_schema_two_findings_need_no_entries(self, tmp_path: Path) -> None:
        """A schema-2 ledger whose findings carry no ``found:``, ``evidence:`` or ``why:`` entries still validates."""
        ledger = _write_run(tmp_path / "run", [_round(1, _carried())], schema=2)

        _assert_accepted(_cli(ledger))

    def test_schema_two_digest_frames_header_and_round_log(self, tmp_path: Path) -> None:
        """The schema-2 identity digest stays the hash of the length-framed header bytes followed by the round log."""
        ledger = _write_run(tmp_path / "run", [_round(1, _carried())], schema=2)
        header = ledger.read_bytes()
        expected = hashlib.sha256(
            len(header).to_bytes(8, "big") + header + ledger.with_name("loop-rounds.jsonl").read_bytes()
        ).hexdigest()

        assert _digest(ledger) == expected

    def test_schema_one_inline_ledger_loads_validates_and_digests_its_bytes(self, tmp_path: Path) -> None:
        """A historical inline schema-1 ledger loads unchanged, validates, and digests its exact file bytes."""
        inline = {
            "schema_version": 1,
            "implementation_author": "implementation-author",
            "current_snapshot": dict(_SNAPSHOT),
            "rounds": [_round(1, _carried())],
        }
        path = tmp_path / "loop-ledger.json"
        path.write_text(json.dumps(inline), encoding="utf-8", newline="\n")
        loop = _loop()

        assert loop.validate_ledger(loop.load_ledger(path)) == []
        assert loop.ledger_digest(path) == hashlib.sha256(path.read_bytes()).hexdigest()


def _unwritten_run(tmp_path: Path, name: str, findings: list[dict[str, Any]]) -> Path:
    """Write a one-round schema-2 ledger in its own directory and return its header path."""
    return _write_run(tmp_path / name, [_round(1, findings)], schema=2)


@pytest.fixture
def evidence_validator() -> ModuleType:
    """Load the challenge-resolve evidence validator by path, the way a skill invokes it."""
    return load_module("codex_rig_finding_entries_validate_evidence", EVIDENCE_VALIDATOR)


def _origin(caller_header: Path) -> dict[str, Any]:
    """Build the continuation origin an evidence record carries for a caller run's ledger."""
    return {
        "kind": "continuation",
        "caller_run": caller_header.parent.resolve().as_posix(),
        "prior_ledger_sha256": _digest(caller_header),
    }


def _declare_continuation(run_header: Path, prior_header: Path) -> None:
    """Write the run's own evidence origin, declaring it a continuation of ``prior_header``'s ledger."""
    evidence = {"origin": _origin(prior_header)}
    run_header.with_name("loop-evidence.json").write_text(json.dumps(evidence), encoding="utf-8", newline="\n")


def _linked_caller(tmp_path: Path) -> Path:
    """Write a caller run whose ledger links the prior ledger and whose evidence declares that continuation."""
    caller = _new_run(tmp_path, _carried())
    _declare_continuation(caller, tmp_path / "prior-run" / "loop-ledger.json")
    return caller


class TestEvidenceCallers:
    """The challenge-resolve callers resolve the same prior link as the helper instead of loading a payload alone."""

    @pytest.mark.parametrize(
        "invalid_fields",
        [
            pytest.param({"caller_run": None}, id="missing-caller"),
            pytest.param({"caller_run": "relative/run"}, id="relative-caller"),
            pytest.param({"prior_ledger_sha256": "z" * 64}, id="nonhex-digest"),
            pytest.param({"kind": "unknown"}, id="wrong-kind"),
        ],
    )
    def test_continuation_digest_rejects_malformed_origins(
        self, tmp_path: Path, evidence_validator: ModuleType, invalid_fields: dict[str, Any]
    ) -> None:
        """Require a complete continuation origin before accepting its expected prior digest."""
        origin = _origin(_prior_run(tmp_path)) | invalid_fields

        with pytest.raises(ValueError, match=r"^loop-evidence-origin-invalid$"):
            evidence_validator.continuation_origin_digest(origin)

    def test_caller_evidence_obeys_the_file_size_limit(
        self, tmp_path: Path, evidence_validator: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Refuse an otherwise valid origin from evidence over the ledger file limit."""
        caller = _linked_caller(tmp_path)
        path = caller.with_name("loop-evidence.json")
        monkeypatch.setattr(sys.modules["adversarial_loop"], "_MAX_LEDGER_FILE_BYTES", path.stat().st_size - 1)

        with pytest.raises(ValueError, match=r"^loop-evidence-origin-invalid$") as refusal:
            evidence_validator.run_continuation_digest(caller.parent)
        assert isinstance(refusal.value.__cause__, OSError)
        assert refusal.value.__cause__.strerror == "ledger-file-too-large"

    def test_current_ledger_retains_the_helper_refusal_code(
        self, tmp_path: Path, evidence_validator: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Tell the caller which ledger limit a depth refusal reached."""
        prior = _prior_run(tmp_path)
        current = _new_run(tmp_path, _carried())
        _declare_continuation(current, prior)
        monkeypatch.setattr(sys.modules["adversarial_loop"], "_MAX_PRIOR_CHAIN", 0)

        with pytest.raises(ValueError, match=r"^loop-evidence-ledger-invalid:prior-ledger-chain-too-deep$"):
            evidence_validator._prior_findings_for_origin(_origin(prior), current.parent)

    def test_review_result_checks_the_declared_origin_before_the_round_log(self, tmp_path: Path) -> None:
        """Report the ledger's origin conflict from the in-process gate before reading its rounds."""
        prior = _prior_run(tmp_path)
        current = _new_run(tmp_path, _carried())
        run = current.parent
        origin = _origin(prior) | {"prior_ledger_sha256": "f" * 64}
        (run / "loop-evidence.json").write_text(json.dumps({"origin": origin}), encoding="utf-8")
        (run / "final-handoff.json").write_text('{"tables": []}', encoding="utf-8")
        current.with_name("loop-rounds.jsonl").write_text("invalid json", encoding="utf-8")
        review = load_module("codex_rig_loop_review_result", PLUGIN_ROOT / "shared" / "review_evidence_validation.py")
        result = {"schema_version": 2, "metadata": {"challenge_table_contract_version": 1}}

        with pytest.raises(SystemExit, match=r"loop-evidence-ledger-invalid:prior-ledger-digest-conflict"):
            review._validate_adversarial_loop(result, run, {}, candidate=False)

    def test_continuation_accepts_a_caller_ledger_that_carries_unchanged_findings(
        self, tmp_path: Path, evidence_validator: ModuleType
    ) -> None:
        """A caller run whose own ledger links its prior and carries unchanged findings is a valid continuation base.

        The continuation loader returns the caller's final-round findings keyed by signature; before the link was
        resolved, those unchanged findings were judged without their prior and the caller ledger was refused.
        """
        caller = _linked_caller(tmp_path)
        current = tmp_path / "current-run"
        current.mkdir()

        findings = evidence_validator._prior_findings_for_origin(_origin(caller), current.resolve())

        assert sorted(findings) == sorted([PRIOR_OPEN["signature"], PRIOR_CLOSED["signature"]])

    def test_caller_link_without_a_declared_continuation_is_refused(
        self, tmp_path: Path, evidence_validator: ModuleType
    ) -> None:
        """A caller ledger may use its link to exempt findings only when its own run declares that continuation."""
        caller = _new_run(tmp_path, _carried())
        current = tmp_path / "current-run"
        current.mkdir()

        with pytest.raises(ValueError, match=r"^loop-evidence-ledger-invalid:prior-link-without-continuation$"):
            evidence_validator._prior_findings_for_origin(_origin(caller), current.resolve())

    def test_first_run_with_a_header_link_is_refused(self, tmp_path: Path, evidence_validator: ModuleType) -> None:
        """A run that declares itself a first run may not link a prior ledger, so it cannot exempt any finding."""
        prior = _prior_run(tmp_path)
        link = (f"../{prior.parent.name}/loop-ledger.json", _digest(prior))
        current = _write_run(tmp_path / "current-run", [_round(1, _carried())], schema=3, link=link)
        first_run = {"kind": "first-run", "caller_run": None, "prior_ledger_sha256": None}

        with pytest.raises(ValueError, match=r"^loop-evidence-ledger-invalid:prior-link-without-continuation$"):
            evidence_validator._prior_findings_for_origin(first_run, current.parent.resolve())

    def test_prior_result_check_requires_the_validated_prior(self, tmp_path: Path) -> None:
        """Checking prior results without the prior ``check`` validated is refused, never loaded from elsewhere."""
        chunker = load_module("codex_rig_finding_entries_chunk_diff", CHUNKER)
        results = tmp_path / "results.json"
        results.write_text(json.dumps({"chunks": [], "interactions": [], "groups": []}), encoding="utf-8")
        manifest = {"prior_findings": {"ledger_path": "prior-loop-ledger.json", "coverage": []}}

        with pytest.raises(ValueError, match=r"^prior-ledger-invalid$"):
            chunker._check_prior_results(tmp_path, manifest, results, None)

    def test_preflight_refuses_a_half_link(self, tmp_path: Path, evidence_validator: ModuleType) -> None:
        """A header naming a prior path without its digest is refused before review, not read as having no link."""
        prior = _prior_run(tmp_path)
        current = _write_run(tmp_path / "current-run", [], schema=3)
        header = json.loads(current.read_text(encoding="utf-8"))
        header["prior_ledger"] = f"../{prior.parent.name}/loop-ledger.json"
        current.write_text(json.dumps(header), encoding="utf-8", newline="\n")

        with pytest.raises(
            ValueError, match=r"^loop-evidence-ledger-invalid:ledger-missing-fields:prior_ledger_digest$"
        ):
            evidence_validator._require_matching_link(current, _origin(prior))

    def test_matching_origin_and_header_link_are_accepted(self, tmp_path: Path, evidence_validator: ModuleType) -> None:
        """An evidence origin and a current-run header link that name the same prior ledger do not conflict."""
        prior = _prior_run(tmp_path)
        link = (f"../{prior.parent.name}/loop-ledger.json", _digest(prior))
        current = _write_run(tmp_path / "current-run", [_round(1, _carried())], schema=3, link=link)
        _declare_continuation(current, prior)

        findings = evidence_validator._prior_findings_for_origin(_origin(prior), current.parent.resolve())

        assert PRIOR_OPEN["signature"] in findings

    def test_prior_request_uses_the_linked_prior_already_read(
        self, tmp_path: Path, evidence_validator: ModuleType
    ) -> None:
        """A continuation request reuses the linked prior snapshot even after its files change."""
        prior = _prior_run(tmp_path)
        current = _new_run(tmp_path, _carried())
        origin = _origin(prior)
        loaded = evidence_validator._read_run_ledger(current, origin)
        prior.write_bytes(b"not JSON")
        current.write_bytes(b"not JSON")

        findings = evidence_validator._prior_findings_for_origin(origin, current.parent.resolve(), loaded)

        assert findings == {item["signature"]: item for item in _carried()}

    def test_origin_and_header_link_naming_different_ledgers_conflict(
        self, tmp_path: Path, evidence_validator: ModuleType
    ) -> None:
        """An origin naming one prior ledger while the current header links another is refused as a digest conflict."""
        prior = _prior_run(tmp_path)
        other = _unwritten_run(tmp_path, "other-prior-run", [_finding(PRIOR_OPEN)])
        link = ("../other-prior-run/loop-ledger.json", _digest(other))
        current = _write_run(tmp_path / "current-run", [_round(1, [_finding(PRIOR_OPEN)])], schema=3, link=link)

        with pytest.raises(ValueError, match="prior-ledger-digest-conflict"):
            evidence_validator._prior_findings_for_origin(_origin(prior), current.parent.resolve())

    @pytest.mark.packaging
    @pytest.mark.parametrize("declared", [pytest.param(True, id="declared"), pytest.param(False, id="undeclared")])
    def test_chunk_plan_honours_a_caller_link_only_for_a_declared_continuation(
        self, tmp_path: Path, declared: bool
    ) -> None:
        """Planning over a linked caller ledger accepts it when the caller run declares that continuation, else refuses.

        A caller ledger that carries findings unchanged from its prior is a valid continuation base; without its own
        continuation origin the same link would exempt those findings on the caller's word alone.
        """
        repository = tmp_path / "repository"
        repository.mkdir()
        (repository / "alpha.py").write_text("VALUE = 'alpha'\n", encoding="utf-8", newline="\n")
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "maintenance.auto=false")
        for arguments in (("init", "-q"), ("add", "."), (*identity, "commit", "-qm", "initial")):
            subprocess.run(["git", *arguments], cwd=repository, check=True, capture_output=True)
        (repository / "alpha.py").write_text("VALUE = 'changed alpha'\n", encoding="utf-8", newline="\n")
        caller = _linked_caller(tmp_path) if declared else _new_run(tmp_path, _carried())
        coverage = tmp_path / "coverage.json"
        records = [
            {
                "signature": item["signature"],
                "source_paths": ["alpha.py"],
                "review_kind": "chunk",
                "chunk_ids": ["chunk-001"],
            }
            for item in sorted(_carried(), key=lambda item: item["signature"])
        ]
        coverage.write_text(json.dumps(records), encoding="utf-8", newline="\n")

        planned = subprocess.run(
            [
                sys.executable,
                str(CHUNKER),
                "plan",
                "--repository",
                str(repository),
                "--out",
                str(tmp_path / "review"),
                "--budget-bytes",
                "100000",
                "--goal",
                "Review changed files",
                "--specification",
                "Fixture contract",
                "--done-when",
                "Clean review",
                "--prior-ledger",
                str(caller),
                "--prior-coverage",
                str(coverage),
                "--caller-run",
                str(caller.parent),
            ],
            cwd=repository,
            capture_output=True,
            text=True,
            check=False,
        )

        if declared:
            assert planned.returncode == 0, planned.stderr
        else:
            assert planned.returncode != 0
            assert "prior-link-without-continuation" in planned.stderr, planned.stderr
