"""Exercise the run-record helper: one durable, versioned state file per review or resolve run."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import run_record as rr

_SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "run_record.py"
_HEAD = "a" * 40
_OTHER_HEAD = "b" * 40
_STAMP = "2026-01-02T03:04:05Z"
#: The current document ``init`` writes for a review run in ``run-1`` frozen at ``_HEAD`` at ``_STAMP``.
_FRESH_DOCUMENT: dict[str, Any] = {
    "family": "run-record",
    "version": 1,
    "skill": "review",
    "run_id": "run-1",
    "frozen_head": _HEAD,
    "scope": {},
    "roles_spawned": [],
    "roles_returned": [],
    "decisions": {},
    "publication": None,
    "commit_receipt": None,
    "updated_at": _STAMP,
}


def _encoded(**changes: Any) -> bytes:
    """Return the fresh document with ``changes`` applied, serialized as JSON bytes."""
    return json.dumps({**_FRESH_DOCUMENT, **changes}).encode("utf-8")


def _without(field: str) -> bytes:
    """Return the fresh document without ``field``, serialized as JSON bytes."""
    return json.dumps({key: value for key, value in _FRESH_DOCUMENT.items() if key != field}).encode("utf-8")


def _absent_dir(tmp_path: Path) -> Path:
    """Return a run directory path that does not exist."""
    return tmp_path / "absent"


def _plain_file(tmp_path: Path) -> Path:
    """Return a path holding a regular file where the run directory should be."""
    path = tmp_path / "file"
    path.write_text("x", encoding="utf-8")
    return path


def _symlinks_supported() -> bool:
    """Return whether this OS lets the current user create a symlink (native Windows may refuse without privilege)."""
    with tempfile.TemporaryDirectory() as scratch:
        try:
            (Path(scratch) / "probe").symlink_to(scratch, target_is_directory=True)
        except (OSError, NotImplementedError):
            return False
    return True


#: Marks only the symlink cases; every other check in this file still runs where the OS refuses symlinks.
_needs_symlinks = pytest.mark.skipif(not _symlinks_supported(), reason="this OS refuses to create symlinks here")


def _linked_dir(tmp_path: Path) -> Path:
    """Return a symlink pointing at a real, empty directory."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    return link


def _cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run the helper script in a child Python process and capture its raw output."""
    return subprocess.run([sys.executable, str(_SCRIPT), *args], capture_output=True, check=False, timeout=60, cwd=cwd)


def test_module_documents_role_attempts() -> None:
    """The module overview explains how callers identify role entries."""
    role_line = next(line for line in (rr.__doc__ or "").splitlines() if line.startswith("- ``roles_spawned``"))
    assert "role id and dispatch attempt" in role_line


def test_module_documents_value_stdin() -> None:
    """The module overview lists standard input alongside the other JSON sources."""
    assert "--value-stdin" in (rr.__doc__ or "")


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    """Create an empty run directory named ``run-1``."""
    path = tmp_path / "run-1"
    path.mkdir()
    return path


@pytest.fixture
def review_run(run_dir: Path) -> Path:
    """Create a run directory holding a fresh review record frozen at ``_HEAD``."""
    rr.init_record(run_dir, skill="review", frozen_head=_HEAD, now=_STAMP)
    return run_dir


@pytest.fixture
def record_bytes(review_run: Path) -> Callable[[], bytes]:
    """Return a reader of the review record's current bytes on disk."""
    return (review_run / rr.RECORD_FILE).read_bytes


class TestInit:
    """Creating the record for a new run."""

    def test_writes_current_document(self, run_dir: Path) -> None:
        """A new record has the version 1 shape with empty sections and the run directory name as run id.

        Every later step and every recovery reads this document, so its exact field set and defaults are the contract.
        """
        rr.init_record(run_dir, skill="review", frozen_head=_HEAD, now=_STAMP)
        assert json.loads((run_dir / rr.RECORD_FILE).read_text(encoding="utf-8")) == _FRESH_DOCUMENT

    def test_stores_head_lowercase(self, run_dir: Path) -> None:
        """An uppercase head is stored in git's lowercase form.

        Later binding checks compare exact strings, so the stored head must match what ``git rev-parse`` prints.
        """
        record = rr.init_record(run_dir, skill="resolve", frozen_head=_HEAD.upper(), now=_STAMP)
        assert record["frozen_head"] == _HEAD

    def test_refuses_existing_record(self, review_run: Path, record_bytes: Callable[[], bytes]) -> None:
        """A second init in the same run directory is refused and the first record stays as it was.

        A replayed init after compaction must never wipe the decisions a run already recorded.
        """
        before = record_bytes()
        with pytest.raises(rr.RunRecordError) as exc:
            rr.init_record(review_run, skill="review", frozen_head=_OTHER_HEAD)
        assert (exc.value.reason, record_bytes()) == (rr.Reason.EXISTS, before)

    def test_interrupted_init_leaves_record_name_free(self, run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """An interruption during the temp file flush leaves no partial record and permits retry."""
        path = run_dir / rr.RECORD_FILE

        def interrupt(_fd: int) -> None:
            """Interrupt before the staged document is published."""
            raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(rr.os, "fsync", interrupt)
            with pytest.raises(KeyboardInterrupt):
                rr.init_record(run_dir, skill="review", frozen_head=_HEAD)

        assert not path.exists()
        assert rr.init_record(run_dir, skill="review", frozen_head=_HEAD) == rr.load_record(run_dir)

    def test_init_does_not_replace_a_competing_record(self, run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A competing record published after staging starts wins the name and keeps its bytes."""
        path = run_dir / rr.RECORD_FILE
        winner = _encoded(frozen_head=_OTHER_HEAD)

        def publish_competitor(_fd: int) -> None:
            """Inject another initializer's completed record before this one is published."""
            path.write_bytes(winner)

        monkeypatch.setattr(rr.os, "fsync", publish_competitor)
        with pytest.raises(rr.RunRecordError) as exc:
            rr.init_record(run_dir, skill="review", frozen_head=_HEAD)
        assert (exc.value.reason, path.read_bytes(), list(run_dir.iterdir())) == (rr.Reason.EXISTS, winner, [path])

    @pytest.mark.parametrize(
        "make_run_dir",
        [
            pytest.param(_absent_dir, id="absent"),
            pytest.param(_plain_file, id="regular-file"),
            pytest.param(_linked_dir, id="symlink", marks=_needs_symlinks),
        ],
    )
    def test_refuses_unusable_run_dir(self, tmp_path: Path, make_run_dir: Callable[[Path], Path]) -> None:
        """An absent, non-directory or symlinked run directory is refused before anything is written.

        A symlinked run directory could redirect the record into another run or outside the artifact tree.
        """
        with pytest.raises(rr.RunRecordError) as exc:
            rr.init_record(make_run_dir(tmp_path), skill="review", frozen_head=_HEAD)
        assert exc.value.reason == rr.Reason.RUN_DIR_INVALID

    @pytest.mark.parametrize("given", [pytest.param("", id="empty"), pytest.param(".", id="current-directory")])
    def test_refuses_a_run_dir_naming_no_directory(self, tmp_path: Path, given: str) -> None:
        """An empty run-dir argument (an unset shell variable) is refused instead of writing into the cwd."""
        done = _cli("init", "--run-dir", given, "--skill", "resolve", "--head", _HEAD, cwd=tmp_path)
        assert (done.returncode, done.stderr.split(b":")[0], list(tmp_path.iterdir())) == (
            1,
            rr.Reason.RUN_DIR_INVALID.value.encode(),
            [],
        )

    @_needs_symlinks
    def test_refuses_a_symlinked_component_below_the_cwd(self, tmp_path: Path) -> None:
        """A run dir reached through a symlink inside the working tree is refused, absolute or relative.

        A checkout can commit ``.temp`` as a symlink; following it would write the record outside the run tree.
        """
        outside = tmp_path / "outside"
        (outside / "run").mkdir(parents=True)
        tree = tmp_path / "tree"
        tree.mkdir()
        (tree / ".git").mkdir()
        (tree / ".temp").symlink_to(outside, target_is_directory=True)
        for given in (".temp/run", str(tree / ".temp" / "run")):
            done = _cli("init", "--run-dir", given, "--skill", "review", "--head", _HEAD, cwd=tree)
            assert (done.returncode, done.stderr.split(b":")[0]) == (1, rr.Reason.RUN_DIR_INVALID.value.encode())
        assert list((outside / "run").iterdir()) == []

    @_needs_symlinks
    def test_accepts_a_symlinked_ancestor_outside_the_cwd(self, tmp_path: Path) -> None:
        """A run dir outside the working tree is taken as given, so a system temp path behind ``/var`` still works."""
        real = tmp_path / "real"
        (real / "run").mkdir(parents=True)
        (tmp_path / "alias").symlink_to(real, target_is_directory=True)
        work = tmp_path / "work"
        work.mkdir()
        done = _cli(
            "init", "--run-dir", str(tmp_path / "alias" / "run"), "--skill", "review", "--head", _HEAD, cwd=work
        )
        assert (done.returncode, (real / "run" / rr.RECORD_FILE).is_file()) == (0, True)

    @_needs_symlinks
    @pytest.mark.parametrize(
        "parts",
        [
            pytest.param(("tree", ".temp", "run"), id="direct"),
            pytest.param(("sibling", "..", "tree", ".temp", "run"), id="enter-through-parent"),
        ],
    )
    def test_subdirectory_cannot_bypass_repository_symlink_check(self, tmp_path: Path, parts: tuple[str, ...]) -> None:
        """Refuse paths through a symlink in the checkout, including paths that enter it through a parent segment."""
        outside = tmp_path / "outside" / "run"
        outside.mkdir(parents=True)
        tree = tmp_path / "tree"
        subdir = tree / "src"
        subdir.mkdir(parents=True)
        (tmp_path / "sibling").mkdir()
        (tree / ".git").write_text("gitdir: ../metadata\n", encoding="utf-8")
        alias = tree / ".temp"
        alias.symlink_to(outside.parent, target_is_directory=True)

        done = _cli(
            "init", "--run-dir", str(tmp_path.joinpath(*parts)), "--skill", "review", "--head", _HEAD, cwd=subdir
        )

        assert (done.returncode, done.stderr.split(b":")[0]) == (1, rr.Reason.RUN_DIR_INVALID.value.encode())
        assert not (outside / rr.RECORD_FILE).exists()

    def test_refuses_abbreviated_head(self, run_dir: Path) -> None:
        """A short commit id is refused, so the frozen head is always a full SHA.

        An abbreviated id can become ambiguous later and would make the stale-head check compare unlike values.
        """
        with pytest.raises(rr.RunRecordError) as exc:
            rr.init_record(run_dir, skill="review", frozen_head=_HEAD[:12])
        assert (exc.value.reason, list(run_dir.iterdir())) == (rr.Reason.INVALID, [])


class TestSetSection:
    """Merging one section into the stored record."""

    def test_scope_merges_keys(self, review_run: Path) -> None:
        """A second scope write adds its keys to the stored scope instead of replacing it.

        Scope is filled in by several steps; a later step must not drop what an earlier one recorded.
        """
        rr.set_section(review_run, "scope", {"pr": 7})
        rr.set_section(review_run, "scope", {"paths": ["a.py"]})
        assert rr.load_record(review_run)["scope"] == {"pr": 7, "paths": ["a.py"]}

    def test_next_spawn_preserves_other_roles_and_order(self, review_run: Path) -> None:
        """A new attempt replaces the role's current spawn in place and keeps its siblings in order.

        Replaying a spawn or return step after compaction must not duplicate the role or lose its siblings.
        """
        spawned = [
            {"role": "docs+lint", "status": "spawned", "attempt": 1},
            {"role": "perf+arch", "status": "spawned", "attempt": 1},
        ]
        rr.set_section(review_run, rr.Section.ROLES_SPAWNED, spawned)
        retry = {"role": "docs+lint", "status": "spawned", "attempt": 2}
        record = rr.set_section(review_run, rr.Section.ROLES_SPAWNED, retry)
        expected = [
            retry,
            {"role": "perf+arch", "status": "spawned", "attempt": 1},
        ]
        assert record["roles_spawned"] == expected

    def test_publication_binds_frozen_head(self, review_run: Path) -> None:
        """A publication bound to the frozen head is stored and read back unchanged.

        Report reuse and recovery read this section to decide whether the run already published.
        """
        publication = {"state": "published", "report": "review-report.md", "head": _HEAD}
        rr.set_section(review_run, "publication", publication)
        assert rr.load_record(review_run)["publication"] == publication

    def test_published_state_requires_report_on_write(
        self, review_run: Path, record_bytes: Callable[[], bytes]
    ) -> None:
        """A published state without a report cannot replace the stored state."""
        before = record_bytes()
        with pytest.raises(rr.RunRecordError) as exc:
            rr.set_section(review_run, "publication", {"state": "published", "report": None, "head": _HEAD})
        assert (exc.value.reason, record_bytes()) == (rr.Reason.INVALID, before)

    def test_publication_for_other_head_is_stale(self, review_run: Path, record_bytes: Callable[[], bytes]) -> None:
        """A publication naming another head than the frozen one is refused as stale and nothing is written.

        A report produced after the branch moved must never be recorded as this run's publication.
        """
        before = record_bytes()
        with pytest.raises(rr.RunRecordError) as exc:
            rr.set_section(review_run, "publication", {"state": "rejected", "report": None, "head": _OTHER_HEAD})
        assert (exc.value.reason, record_bytes()) == (rr.Reason.STALE_HEAD, before)

    def test_commit_receipt_replaced_whole(self, review_run: Path) -> None:
        """A commit receipt is stored as given and read back unchanged.

        Close-out and replay read the receipt instead of inferring the landed commit from branch state.
        """
        receipt = {"sha": _OTHER_HEAD, "branch": "fix/item-3", "items": ["3", "4"]}
        rr.set_section(review_run, "commit_receipt", receipt)
        assert rr.load_record(review_run)["commit_receipt"] == receipt

    @pytest.mark.parametrize("section", ["frozen_head", "decisions", "bogus"])
    def test_refuses_unknown_section(self, review_run: Path, section: str) -> None:
        """Identity fields, the decision map and unknown names are refused as sections.

        The frozen head must stay fixed for the whole run, and decisions go through their own call with a step.
        """
        with pytest.raises(rr.RunRecordError) as exc:
            rr.set_section(review_run, section, "x")
        assert exc.value.reason == rr.Reason.UNKNOWN_SECTION

    @pytest.mark.parametrize(
        ("section", "value"),
        [
            pytest.param("scope", ["not", "an", "object"], id="scope-not-object"),
            pytest.param("roles_spawned", {"role": "lint"}, id="role-without-status"),
            pytest.param(
                "roles_returned",
                [{"role": "lint", "status": "ok", "attempt": 1}, {"role": "lint", "status": "failed", "attempt": 1}],
                id="duplicate-role",
            ),
            pytest.param(
                "roles_spawned", {"role": "$(touch x)", "status": "spawned", "attempt": 1}, id="role-with-shell-syntax"
            ),
            pytest.param("publication", {"state": "done", "report": None, "head": _HEAD}, id="unknown-state"),
            pytest.param(
                "publication",
                {"state": "published", "report": "r.md", "head": _HEAD, "extra": 1},
                id="publication-extra-key",
            ),
            pytest.param("publication", {"state": "published", "report": "a\nb", "head": _HEAD}, id="multiline-path"),
            pytest.param("commit_receipt", {"sha": "abc1234", "branch": "main", "items": []}, id="short-receipt-sha"),
            pytest.param("commit_receipt", {"sha": _HEAD, "branch": "-f", "items": []}, id="option-shaped-branch"),
        ],
    )
    def test_refuses_wrong_shape(
        self, review_run: Path, record_bytes: Callable[[], bytes], section: str, value: Any
    ) -> None:
        """A value that does not fit its section's shape is refused and the record stays as it was.

        Later steps trust the stored shapes without re-checking them, so a bad value must never reach the file.
        """
        before = record_bytes()
        with pytest.raises(rr.RunRecordError) as exc:
            rr.set_section(review_run, section, value)
        assert (exc.value.reason, record_bytes()) == (rr.Reason.INVALID, before)

    def test_refuses_record_over_size_cap(self, review_run: Path, record_bytes: Callable[[], bytes]) -> None:
        """A write that would push the record past the size cap is refused and the record stays as it was.

        Large evidence belongs in its own file; the record keeps only its path.
        """
        before = record_bytes()
        with pytest.raises(rr.RunRecordError) as exc:
            rr.set_section(review_run, "scope", {"blob": "x" * rr.MAX_RECORD_BYTES})
        assert (exc.value.reason, record_bytes()) == (rr.Reason.TOO_LARGE, before)


class TestSetDecision:
    """Recording one named decision."""

    def test_records_value_step_and_time(self, review_run: Path) -> None:
        """A decision is stored with its value, the step that made it and the write time.

        Coverage and gate decisions must survive compaction together with who made them and when.
        """
        stamp = "2026-01-02T04:00:00Z"
        record = rr.set_decision(review_run, "coverage", {"lint": "skipped"}, step="post-agent", now=stamp)
        expected = {"coverage": {"value": {"lint": "skipped"}, "at": stamp, "step": "post-agent"}}
        assert (record["decisions"], record["updated_at"]) == (expected, stamp)

    @pytest.mark.parametrize(
        ("name", "value", "step"),
        [
            pytest.param("coverage", float("nan"), "post-agent", id="nan-value"),
            pytest.param("coverage", {1, 2}, "post-agent", id="python-set-value"),
            pytest.param("two words", "full", "post-agent", id="name-with-space"),
            pytest.param("coverage", "full", "step; rm -rf x", id="step-with-shell-syntax"),
        ],
    )
    def test_refuses_bad_decision(
        self, review_run: Path, record_bytes: Callable[[], bytes], name: str, value: Any, step: str
    ) -> None:
        """A non-JSON value or a name or step that is not a token is refused and the record stays as it was.

        Names and steps are identifiers that shell blocks may print; values must stay strict JSON for every reader.
        """
        before = record_bytes()
        with pytest.raises(rr.RunRecordError) as exc:
            rr.set_decision(review_run, name, value, step=step)
        assert (exc.value.reason, record_bytes()) == (rr.Reason.INVALID, before)


class TestLoadRefusals:
    """Reading a record that is absent, damaged or from another schema version."""

    def test_missing_record(self, run_dir: Path) -> None:
        """A run directory without a record is reported missing.

        Recovery must stop and say so instead of guessing state from report text.
        """
        with pytest.raises(rr.RunRecordError) as exc:
            rr.load_record(run_dir)
        assert exc.value.reason == rr.Reason.MISSING

    @pytest.mark.parametrize(
        ("make_run_dir", "reason"),
        [
            pytest.param(_absent_dir, rr.Reason.MISSING, id="absent"),
            pytest.param(_plain_file, rr.Reason.UNREADABLE, id="regular-file"),
            pytest.param(_linked_dir, rr.Reason.UNREADABLE, id="symlink", marks=_needs_symlinks),
        ],
    )
    def test_unusable_run_dir(self, tmp_path: Path, make_run_dir: Callable[[Path], Path], reason: rr.Reason) -> None:
        """An absent run directory reads as missing; a file or symlink in its place reads as unreadable.

        Only the five check reasons may come out of a read, so run-directory problems map onto them.
        """
        with pytest.raises(rr.RunRecordError) as exc:
            rr.load_record(make_run_dir(tmp_path))
        assert exc.value.reason == reason

    @pytest.mark.parametrize(
        "raw",
        [
            pytest.param(b"not json", id="not-json"),
            pytest.param(b"[]", id="not-an-object"),
            pytest.param(b"\xff\xfe{}", id="not-utf8"),
            pytest.param(_encoded(family="other-record"), id="other-family"),
            pytest.param(_without("version"), id="no-version"),
            pytest.param(_without("scope"), id="missing-field"),
            pytest.param(_encoded(extra=1), id="unknown-field"),
            pytest.param(_encoded(frozen_head=_HEAD[:12]), id="abbreviated-head"),
            pytest.param(_encoded(updated_at="yesterday"), id="bad-timestamp"),
            pytest.param(_encoded().replace(b'"scope": {}', b'"scope": NaN'), id="nan-constant"),
            pytest.param(_encoded(scope={"pad": "x" * rr.MAX_RECORD_BYTES}), id="valid-document-over-size-cap"),
        ],
    )
    def test_damaged_record_is_unreadable(self, run_dir: Path, raw: bytes) -> None:
        """A record that is not a well-formed run-record document is reported unreadable.

        A hand-edited, truncated or foreign file must never be trusted as run state.
        """
        (run_dir / rr.RECORD_FILE).write_bytes(raw)
        with pytest.raises(rr.RunRecordError) as exc:
            rr.load_record(run_dir)
        assert exc.value.reason == rr.Reason.UNREADABLE

    @pytest.mark.parametrize("version", [2, 3, "1", True, 1.0, 2.0])
    def test_other_version_is_unsupported(self, run_dir: Path, version: Any) -> None:
        """Accept only the integer version label 1.

        JSON booleans and floats compare equal to integers in Python and are still invalid version labels.
        """
        (run_dir / rr.RECORD_FILE).write_bytes(_encoded(version=version))
        with pytest.raises(rr.RunRecordError) as exc:
            rr.load_record(run_dir)
        assert exc.value.reason == rr.Reason.VERSION_UNSUPPORTED

    @pytest.mark.parametrize("literal", ["1e309", "-1e309", "NaN", "Infinity", "-Infinity"])
    def test_read_refuses_non_finite_json_without_printing_it(self, run_dir: Path, literal: str) -> None:
        """Read must fail before printing a document containing an unrepresentable JSON number."""
        raw = _encoded(version=1)
        (run_dir / rr.RECORD_FILE).write_bytes(raw.replace(b'"scope": {}', f'"scope": {{"x": {literal}}}'.encode()))
        done = _cli("read", "--run-dir", str(run_dir))
        assert (done.returncode, done.stderr.split(b":")[0], done.stdout) == (1, b"run-record-unreadable", b"")

    def test_published_state_requires_report_on_read(self, run_dir: Path) -> None:
        """A record cannot claim a report was published without naming it."""
        publication = {"state": "published", "report": None, "head": _HEAD}
        (run_dir / rr.RECORD_FILE).write_bytes(_encoded(version=1, publication=publication))
        with pytest.raises(rr.RunRecordError) as exc:
            rr.load_record(run_dir)
        assert exc.value.reason == rr.Reason.UNREADABLE

    @_needs_symlinks
    def test_valid_record_just_under_the_cap_loads(self, run_dir: Path) -> None:
        """Control for the size cap: a valid record close to the cap is still read."""
        rr.init_record(run_dir, skill="review", frozen_head=_HEAD, run_id="run-1", now=_STAMP)
        record = rr.set_section(run_dir, "scope", {"pad": "x" * (rr.MAX_RECORD_BYTES - 2048)}, now=_STAMP)
        assert rr.load_record(run_dir)["scope"] == record["scope"]

    def test_symlinked_record_is_unreadable(self, run_dir: Path, tmp_path: Path) -> None:
        """A record that is a symlink is refused even when its target is a valid document.

        A planted link could point the run at another run's state or at a file outside the run directory.
        """
        target = tmp_path / "elsewhere.json"
        target.write_bytes(_encoded())
        (run_dir / rr.RECORD_FILE).symlink_to(target)
        with pytest.raises(rr.RunRecordError) as exc:
            rr.load_record(run_dir)
        assert exc.value.reason == rr.Reason.UNREADABLE

    def test_publication_for_other_head_on_disk_is_stale(self, run_dir: Path) -> None:
        """A stored publication bound to another head than the frozen one is reported stale.

        A hand-edited record must not let a publication for a moved branch pass as this run's result.
        """
        publication = {"state": "published", "report": "r.md", "head": _OTHER_HEAD}
        (run_dir / rr.RECORD_FILE).write_bytes(_encoded(publication=publication))
        with pytest.raises(rr.RunRecordError) as exc:
            rr.load_record(run_dir)
        assert exc.value.reason == rr.Reason.STALE_HEAD


class TestCheck:
    """Binding a record to the expected skill and frozen head."""

    def test_accepts_matching_record(self, review_run: Path) -> None:
        """A record of the expected skill frozen at the expected head passes the check.

        Uppercase input is accepted because the comparison uses git's lowercase form.
        """
        assert rr.check_record(review_run, skill=rr.Skill.REVIEW, head=_HEAD.upper())["run_id"] == "run-1"

    @pytest.mark.parametrize(
        "head", [pytest.param(_OTHER_HEAD, id="other-head"), pytest.param(_HEAD[:12], id="prefix-of-frozen-head")]
    )
    def test_other_head_is_stale(self, review_run: Path, head: str) -> None:
        """A different head, including a prefix of the frozen one, is reported stale.

        The comparison is exact so that an abbreviated id can never stand in for the frozen head.
        """
        with pytest.raises(rr.RunRecordError) as exc:
            rr.check_record(review_run, head=head)
        assert exc.value.reason == rr.Reason.STALE_HEAD

    def test_other_skill_is_wrong_skill(self, review_run: Path) -> None:
        """A review record checked by a resolve step is reported as the wrong skill.

        A resolve run must never resume from a review run's state, even at the same head.
        """
        with pytest.raises(rr.RunRecordError) as exc:
            rr.check_record(review_run, skill="resolve", head=_HEAD)
        assert exc.value.reason == rr.Reason.WRONG_SKILL


_PIN_NAME = "pr-head-pin.txt"


@pytest.fixture
def resolve_run(run_dir: Path) -> Path:
    """Create a run directory holding a fresh resolve record frozen at ``_HEAD``."""
    rr.init_record(run_dir, skill="resolve", frozen_head=_HEAD, now=_STAMP)
    return run_dir


def _resume(run_dir: Path, *extra: str, pin: Path | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run ``resume`` for a resolve run, reading the pin from the run directory's ``pr-head-pin.txt`` by default."""
    pin_file = run_dir / _PIN_NAME if pin is None else pin
    return _cli("resume", "--run-dir", str(run_dir), "--skill", "resolve", "--pin-file", str(pin_file), *extra)


def _write_pin(run_dir: Path, content: bytes) -> Path:
    """Write the head pin bytes exactly as given (no newline translation) and return the file."""
    pin = run_dir / _PIN_NAME
    pin.write_bytes(content)
    return pin


def _refusal(result: subprocess.CompletedProcess[bytes]) -> tuple[int, bytes, str]:
    """Return ``(exit code, stdout, text of the one stderr line)`` of a refused command."""
    (line,) = result.stderr.decode("utf-8").splitlines()
    return result.returncode, result.stdout, line


class TestResume:
    """The resolve resume gate: pin, record and checkout head checked in one process, then the record printed."""

    def test_output_is_what_read_prints(self, resolve_run: Path) -> None:
        """Without ``--section`` the whole record comes out byte for byte as ``read`` prints it.

        Resume blocks pipe that text into ``jq``, so any difference from ``read`` would change what they project.
        """
        rr.set_section(resolve_run, "scope", {"pr": "7", "note": "café"})
        _write_pin(resolve_run, f"{_HEAD}\n".encode("ascii"))
        resumed = _resume(resolve_run)
        assert (resumed.returncode, resumed.stderr) == (0, b"")
        assert resumed.stdout == _cli("read", "--run-dir", str(resolve_run)).stdout

    def test_sections_print_in_the_order_given(self, resolve_run: Path) -> None:
        """Each ``--section`` prints as ``read --section`` does, one after another in command-line order."""
        rr.set_section(resolve_run, "scope", {"pr": "7"})
        rr.set_decision(resolve_run, "pr-ref", "refs/pull/7/head", step="checkout")
        expected = b"".join(
            _cli("read", "--run-dir", str(resolve_run), "--section", name).stdout for name in ("decisions", "scope")
        )
        resumed = _resume(
            resolve_run,
            "--section",
            "decisions",
            "--section",
            "scope",
            pin=_write_pin(resolve_run, f"{_HEAD}\n".encode("ascii")),
        )
        assert (resumed.returncode, resumed.stdout) == (0, expected)

    def test_unknown_section_refuses_before_printing(self, resolve_run: Path) -> None:
        """A bad section name anywhere in the list refuses the whole command with nothing on stdout."""
        result = _resume(resolve_run, "--section", "scope", "--section", "nope")
        code, out, line = _refusal(result)
        assert (code, out, line.split(":")[0]) == (1, b"", "run-record-unknown-section")

    def test_absent_pin_before_the_checkout_is_allowed(self, resolve_run: Path) -> None:
        """A run that has not reached its checkout has no pin and no checkout decision; the record still resumes."""
        assert _resume(resolve_run).returncode == 0

    @pytest.mark.parametrize("decision", ["checkout-head", "pr-ref"])
    def test_absent_pin_after_the_checkout_is_refused(self, resolve_run: Path, decision: str) -> None:
        """Once the run recorded its checkout, a missing pin is a stale head, never a pre-checkout resume."""
        rr.set_decision(resolve_run, decision, _HEAD if decision == "checkout-head" else "ref", step="checkout")
        code, out, line = _refusal(_resume(resolve_run))
        assert (code, out, line.split(":")[0]) == (1, b"", "run-record-stale-head")

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(f"{_HEAD}\n".encode("ascii"), id="lf"),
            pytest.param(f"{_HEAD}\nsecond line ignored\n".encode("ascii"), id="first-line-only"),
        ],
    )
    def test_pin_first_line_is_read(self, resolve_run: Path, content: bytes) -> None:
        """Only the first line counts and its line feed is dropped."""
        rr.set_decision(resolve_run, "checkout-head", _HEAD, step="checkout")
        _write_pin(resolve_run, content)
        assert _resume(resolve_run).returncode == 0

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(_HEAD.encode("ascii"), id="no-line-ending"),
            pytest.param(f"{_HEAD}\r\n".encode("ascii"), id="crlf"),
            pytest.param(b"", id="empty-file"),
            pytest.param(b"\n", id="empty-line"),
            pytest.param(b"abc1234\n", id="abbreviated-id"),
            pytest.param(b"z" * 40 + b"\n", id="not-hex"),
            pytest.param(b" " + _HEAD.encode("ascii") + b"\n", id="leading-space"),
            pytest.param(b"\xff\xfe\n", id="not-ascii"),
            pytest.param(b"a" * 300, id="longer-than-any-id"),
        ],
    )
    def test_unusable_pin_is_refused_as_unreadable(self, resolve_run: Path, content: bytes) -> None:
        """A pin that exists but is not one full, LF-terminated commit id never counts as an absent pin.

        An id without its line feed is an unfinished write, and a carriage return was never written by the LF-only
        writer: the shell gate refused both, so the helper does too.
        """
        _write_pin(resolve_run, content)
        code, out, line = _refusal(_resume(resolve_run))
        assert (code, out) == (1, b"")
        assert line == "run-record-stale-head: Step 4 head pin unreadable"

    def test_pin_directory_is_refused(self, resolve_run: Path) -> None:
        """A directory where the pin should be is unreadable, not absent."""
        (resolve_run / _PIN_NAME).mkdir()
        code, out, line = _refusal(_resume(resolve_run))
        assert (code, out, line) == (1, b"", "run-record-stale-head: Step 4 head pin unreadable")

    def test_pin_below_a_regular_file_is_refused(self, resolve_run: Path) -> None:
        """A pin path whose parent is a regular file cannot be read, so it is unreadable and never an absent pin."""
        blocker = resolve_run / "blocker"
        blocker.write_text("not a directory\n", encoding="utf-8")
        code, out, line = _refusal(_resume(resolve_run, pin=blocker / _PIN_NAME))
        assert (code, out, line) == (1, b"", "run-record-stale-head: Step 4 head pin unreadable")

    @pytest.mark.parametrize("depth", [pytest.param(1, id="direct-parent"), pytest.param(2, id="deeper-ancestor")])
    def test_pin_below_regular_file_reported_missing_is_refused(
        self, resolve_run: Path, monkeypatch: pytest.MonkeyPatch, depth: int
    ) -> None:
        """Native Windows reports a path through a regular file as missing, not ENOTDIR; the pin is still refused."""
        blocker = resolve_run / "blocker"
        blocker.write_text("not a directory\n", encoding="utf-8")
        pin = blocker.joinpath(*["sub"] * (depth - 1), _PIN_NAME)

        def windows_errno(real: Any) -> Any:
            """Wrap ``real`` to raise the ``FileNotFoundError`` native Windows gives for a path below a regular file."""

            def probe(path: object, *args: object, **kwargs: object) -> os.stat_result:
                """Refuse entries below ``blocker`` as missing; leave every other path to the real call."""
                if blocker in Path(str(path)).parents:
                    raise FileNotFoundError(2, "The system cannot find the path specified", str(path))
                return real(path, *args, **kwargs)

            return probe

        monkeypatch.setattr(os, "lstat", windows_errno(os.lstat))
        monkeypatch.setattr(os, "stat", windows_errno(os.stat))
        with pytest.raises(rr.RunRecordError) as exc:
            rr._read_head_pin(pin)
        assert (exc.value.reason, exc.value.detail) == (rr.Reason.STALE_HEAD, "Step 4 head pin unreadable")

    def test_pin_in_missing_directory_reads_as_absent(self, resolve_run: Path) -> None:
        """A pin whose directory does not exist yet was never written, so it reads as no pin rather than a refusal."""
        assert rr._read_head_pin(resolve_run / "not-created" / _PIN_NAME) == ""

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this OS has no named pipes")
    @pytest.mark.parametrize("linked", [False, pytest.param(True, marks=_needs_symlinks)])
    def test_pin_fifo_is_refused_without_waiting(self, resolve_run: Path, tmp_path: Path, linked: bool) -> None:
        """A named pipe with no writer, directly or behind a symlink, is refused at once instead of blocking resume."""
        fifo = tmp_path / "pipe" if linked else resolve_run / _PIN_NAME
        os.mkfifo(fifo)
        if linked:
            (resolve_run / _PIN_NAME).symlink_to(fifo)
        code, out, line = _refusal(_resume(resolve_run))
        assert (code, out, line) == (1, b"", "run-record-stale-head: Step 4 head pin unreadable")

    @_needs_symlinks
    def test_dangling_pin_symlink_is_refused(self, resolve_run: Path) -> None:
        """A symlink with no target exists as a name, so it is an unreadable pin rather than no pin."""
        (resolve_run / _PIN_NAME).symlink_to(resolve_run / "nowhere")
        code, out, line = _refusal(_resume(resolve_run))
        assert (code, out, line) == (1, b"", "run-record-stale-head: Step 4 head pin unreadable")

    @_needs_symlinks
    def test_pin_symlink_to_a_file_is_followed(self, resolve_run: Path, tmp_path: Path) -> None:
        """A linked pin reads through to its target, as the shell read it before this helper."""
        target = tmp_path / "elsewhere.txt"
        target.write_text(f"{_HEAD}\n", encoding="utf-8", newline="\n")
        (resolve_run / _PIN_NAME).symlink_to(target)
        assert _resume(resolve_run).returncode == 0

    def test_pin_for_another_head_is_stale(self, resolve_run: Path) -> None:
        """A pin that is not the record's frozen head is reported by the shared check as stale."""
        _write_pin(resolve_run, f"{_OTHER_HEAD}\n".encode("ascii"))
        code, out, line = _refusal(_resume(resolve_run))
        assert (code, out, line.split(":")[0]) == (1, b"", "run-record-stale-head")

    @pytest.mark.parametrize(
        ("value", "accepted"),
        [
            pytest.param(_HEAD, True, id="same-head"),
            pytest.param(_OTHER_HEAD, False, id="other-head"),
            pytest.param(None, True, id="null-falls-through"),
            pytest.param(False, True, id="false-falls-through"),
            pytest.param("", True, id="empty-string-counts-as-unset"),
            pytest.param(0, False, id="zero-is-a-value"),
            pytest.param({"sha": _HEAD}, False, id="object"),
        ],
    )
    def test_pin_must_equal_the_recorded_checkout_head(self, resolve_run: Path, value: Any, accepted: bool) -> None:
        """The pin and the ``checkout-head`` decision must agree; null and false mean no checkout was recorded."""
        rr.set_decision(resolve_run, "checkout-head", value, step="checkout")
        _write_pin(resolve_run, f"{_HEAD}\n".encode("ascii"))
        result = _resume(resolve_run)
        if accepted:
            assert result.returncode == 0
        else:
            code, out, line = _refusal(result)
            assert (code, out) == (1, b"")
            assert line == "run-record-stale-head: Step 4 head pin missing or inconsistent with the run record"

    def test_pr_ref_alone_binds_the_checkout_to_the_frozen_head(self, resolve_run: Path) -> None:
        """With a ``pr-ref`` decision and no ``checkout-head`` decision, the frozen head is the checkout head."""
        rr.set_decision(resolve_run, "pr-ref", "refs/pull/7/head", step="checkout")
        _write_pin(resolve_run, f"{_HEAD}\n".encode("ascii"))
        assert _resume(resolve_run).returncode == 0

    def test_pr_ref_stands_in_for_the_checkout_head_in_the_pin_comparison(self, resolve_run: Path) -> None:
        """Only the exact-case comparison reaches the ``pr-ref`` fallback: an uppercase pin passes the folded check.

        Without a ``checkout-head`` decision, a ``pr-ref`` decision makes the frozen head the checkout head, so a pin
        that differs from it by letter case is inconsistent, while the same pin with no ``pr-ref`` decision resumes.
        """
        pin = _write_pin(resolve_run, f"{_HEAD.upper()}\n".encode("ascii"))
        assert _resume(resolve_run, pin=pin).returncode == 0
        rr.set_decision(resolve_run, "pr-ref", "refs/pull/7/head", step="checkout")
        code, out, line = _refusal(_resume(resolve_run, pin=pin))
        assert (code, out) == (1, b"")
        assert line == "run-record-stale-head: Step 4 head pin missing or inconsistent with the run record"

    def test_pin_letter_case_is_kept_for_the_checkout_comparison(self, resolve_run: Path) -> None:
        """An uppercase pin passes the lowercase-folding record check but never equals git's lowercase checkout head."""
        pin = _write_pin(resolve_run, f"{_HEAD.upper()}\n".encode("ascii"))
        assert _resume(resolve_run, pin=pin).returncode == 0
        rr.set_decision(resolve_run, "checkout-head", _HEAD, step="checkout")
        code, _, line = _refusal(_resume(resolve_run, pin=pin))
        assert (code, line.split(":")[0]) == (1, "run-record-stale-head")

    def test_empty_run_dir_is_refused_as_missing(self) -> None:
        """An unset shell variable becomes an empty argument; it never resolves to the working directory."""
        result = _cli("resume", "--run-dir", "", "--skill", "resolve", "--pin-file", "unused")
        code, out, line = _refusal(result)
        assert (code, out, line.split(":")[0]) == (1, b"", "run-record-missing")

    @pytest.mark.parametrize(
        ("damage", "reason"),
        [
            pytest.param(lambda path: path.unlink(), "run-record-missing", id="missing"),
            pytest.param(lambda path: path.write_bytes(b"{not json"), "run-record-unreadable", id="unreadable"),
            pytest.param(
                lambda path: path.write_bytes(_encoded(skill="resolve", version=2)),
                "run-record-version-unsupported",
                id="version",
            ),
            pytest.param(
                lambda path: path.write_bytes(_encoded(skill="review")), "run-record-wrong-skill", id="wrong-skill"
            ),
        ],
    )
    def test_unusable_record_is_refused_with_its_reason(
        self, resolve_run: Path, damage: Callable[[Path], object], reason: str
    ) -> None:
        """Each record state the check refuses ends the resume with that reason on stderr and nothing on stdout."""
        damage(resolve_run / rr.RECORD_FILE)
        code, out, line = _refusal(_resume(resolve_run))
        assert (code, out, line.split(":")[0]) == (1, b"", reason)

    def test_refusal_leaves_the_record_untouched(self, resolve_run: Path) -> None:
        """A refused resume never rewrites the record."""
        before = (resolve_run / rr.RECORD_FILE).read_bytes()
        _write_pin(resolve_run, f"{_OTHER_HEAD}\n".encode("ascii"))
        assert _resume(resolve_run).returncode == 1
        assert (resolve_run / rr.RECORD_FILE).read_bytes() == before

    @pytest.mark.parametrize(
        "args",
        [
            pytest.param(["--run-dir", "d", "--skill", "resolve"], id="no-pin-file"),
            pytest.param(["--run-dir", "d", "--pin-file", "p"], id="no-skill"),
            pytest.param(["--skill", "resolve", "--pin-file", "p"], id="no-run-dir"),
            pytest.param(["--run-dir", "d", "--skill", "review", "--pin-file", "p"], id="review-not-supported"),
        ],
    )
    def test_incomplete_arguments_exit_two(self, args: list[str]) -> None:
        """No path drops the head pin check: a missing pin file argument is an argument error, not a pass."""
        result = _cli("resume", *args)
        assert (result.returncode, result.stdout) == (2, b"")

    def test_help_describes_the_gate(self) -> None:
        """The subcommand help names the pin file the gate reads."""
        result = _cli("resume", "--help")
        assert result.returncode == 0
        assert b"--pin-file" in result.stdout


class TestAtomicWrite:
    """Writes that fail part-way through."""

    @mock.patch.object(rr.os, "replace", autospec=True, side_effect=OSError("disk full"))
    def test_failed_replace_keeps_previous_record(
        self, replace: mock.Mock, review_run: Path, record_bytes: Callable[[], bytes]
    ) -> None:
        """A write whose final rename fails leaves the previous record and no temporary file behind.

        A crash or full disk mid-write must leave a record that the next step can still read.
        """
        before = record_bytes()
        with pytest.raises(rr.RunRecordError) as exc:
            rr.set_section(review_run, "scope", {"pr": 7})
        assert (exc.value.reason, record_bytes(), list(review_run.iterdir())) == (
            rr.Reason.WRITE_FAILED,
            before,
            [review_run / rr.RECORD_FILE],
        )

    @mock.patch.object(rr.os, "link", autospec=True, side_effect=OSError("disk full"))
    def test_failed_init_leaves_no_record(self, link: mock.Mock, run_dir: Path) -> None:
        """An init whose write fails leaves the run directory empty, so init can be retried.

        A half-created record would make every retry fail as existing and every read fail as unreadable.
        """
        with pytest.raises(rr.RunRecordError) as exc:
            rr.init_record(run_dir, skill="review", frozen_head=_HEAD)
        assert (exc.value.reason, list(run_dir.iterdir())) == (rr.Reason.WRITE_FAILED, [])


class TestCommandLine:
    """The helper run as a script, the way skill steps call it."""

    def test_help_exits_zero(self) -> None:
        """The script prints usage and exits 0 for --help.

        Skill authors read the commands from --help; it must work without any run directory.
        """
        result = _cli("--help")
        assert (result.returncode, "usage:" in result.stdout.decode("utf-8")) == (0, True)

    def test_check_help_names_version_one(self) -> None:
        """Explain which record version and run identity the check accepts."""
        result = _cli("check", "--help")
        assert result.returncode == 0
        assert b"version 1" in result.stdout

    @pytest.mark.parametrize(
        ("spawn_attempt", "section"),
        [
            pytest.param({}, "roles_spawned", id="older-layout"),
            pytest.param({"attempt": 1}, "roles_returned", id="attempt-missing-from-return"),
        ],
    )
    def test_check_refuses_role_rows_without_attempt_without_rewriting(
        self, run_dir: Path, spawn_attempt: dict[str, int], section: str
    ) -> None:
        """Refuse a version 1 role row missing its dispatch attempt and preserve the file."""
        raw = _encoded(
            roles_spawned=[{"role": "lint", "status": "spawned", **spawn_attempt}],
            roles_returned=[{"role": "lint", "status": "returned"}],
        )
        path = run_dir / rr.RECORD_FILE
        path.write_bytes(raw)
        mtime = path.stat().st_mtime_ns

        result = _cli("check", "--run-dir", str(run_dir), "--skill", "review", "--head", _HEAD)

        assert (result.returncode, result.stdout) == (1, b"")
        (reason,) = result.stderr.splitlines()
        assert reason.startswith(b"run-record-unreadable:")
        assert f"{section}[0]".encode("ascii") in reason
        assert b"attempt" in reason
        assert path.read_bytes() == raw
        assert path.stat().st_mtime_ns == mtime

    def test_round_trip_through_value_file(self, run_dir: Path, tmp_path: Path) -> None:
        """A record created, set from a staged file, read back and checked from the command line keeps the value.

        The parent stages a value with the Write tool and passes only its path, so the command text never carries it.
        """
        value_file = tmp_path / "scope.json"
        value_file.write_text('{"pr": 7}', encoding="utf-8")
        _cli("init", "--run-dir", str(run_dir), "--skill", "review", "--head", _HEAD)
        _cli("set", "--run-dir", str(run_dir), "--section", "scope", "--value-file", str(value_file))
        read = _cli("read", "--run-dir", str(run_dir), "--section", "scope")
        check = _cli("check", "--run-dir", str(run_dir), "--skill", "review", "--head", _HEAD)
        assert (read.returncode, json.loads(read.stdout.decode("utf-8")), check.returncode, check.stderr) == (
            0,
            {"pr": 7},
            0,
            b"",
        )

    def test_missing_record_exit_code(self, run_dir: Path) -> None:
        """A check of a run directory without a record exits 1 with the missing reason as its first stderr token.

        Shell steps branch on the first token of that line.
        """
        result = _cli("check", "--run-dir", str(run_dir))
        assert (result.returncode, result.stderr.decode("utf-8").splitlines()[0].split(":")[0]) == (
            1,
            "run-record-missing",
        )

    @pytest.mark.parametrize(
        ("args", "reason"),
        [
            pytest.param(["check", "--head", _OTHER_HEAD], "run-record-stale-head", id="stale-head"),
            pytest.param(["check", "--skill", "resolve"], "run-record-wrong-skill", id="wrong-skill"),
            pytest.param(["init", "--skill", "review", "--head", _HEAD], "run-record-exists", id="init-twice"),
            pytest.param(
                ["set", "--section", "frozen_head", "--value", '"x"'], "run-record-unknown-section", id="identity-field"
            ),
            pytest.param(["set", "--decision", "coverage", "--value", "1"], "run-record-invalid", id="no-step"),
            pytest.param(["set", "--section", "scope", "--value", "{bad"], "run-record-invalid", id="malformed-json"),
        ],
    )
    def test_refusal_prints_one_reason(self, review_run: Path, args: list[str], reason: str) -> None:
        """A refused command exits 1 and prints exactly one stderr line starting with its reason token.

        Callers route on that token, so a second line or another prefix would break their branching.
        """
        result = _cli(args[0], "--run-dir", str(review_run), *args[1:])
        lines = result.stderr.decode("utf-8").splitlines()
        assert (result.returncode, len(lines), lines[0].split(":")[0]) == (1, 1, reason)

    def test_bad_head_argument_exits_two(self, review_run: Path) -> None:
        """A head that is not a full commit SHA is an argument error with exit code 2.

        An empty or short head from a failed git call must not look like a stale-head refusal.
        """
        assert _cli("check", "--run-dir", str(review_run), "--head", "abc1234").returncode == 2

    def test_shell_syntax_in_value_stays_data(self, review_run: Path, tmp_path: Path) -> None:
        """Shell syntax inside a decision value is stored and printed verbatim and never run.

        Review evidence can quote untrusted text; the command substitutions below must not create their marker file.
        """
        marker = tmp_path / "pwned"
        text = f"$(touch {marker}) `touch {marker}`"
        value_file = tmp_path / "decision.json"
        value_file.write_text(json.dumps(text), encoding="utf-8")
        decision = ["--decision", "reject-evidence", "--step", "acceptance-gate", "--value-file", str(value_file)]
        _cli("set", "--run-dir", str(review_run), *decision, cwd=tmp_path)
        read = _cli("read", "--run-dir", str(review_run), "--section", "decisions", cwd=tmp_path)
        assert (json.loads(read.stdout.decode("utf-8"))["reject-evidence"]["value"], marker.exists()) == (text, False)

    @_needs_symlinks
    def test_symlinked_value_file_is_refused(self, review_run: Path, tmp_path: Path) -> None:
        """A value file that is a symlink is refused as invalid input.

        A planted link could feed another file's content into the record as if the parent had staged it.
        """
        target = tmp_path / "target.json"
        target.write_text('{"pr": 7}', encoding="utf-8")
        link = tmp_path / "value.json"
        link.symlink_to(target)
        result = _cli("set", "--run-dir", str(review_run), "--section", "scope", "--value-file", str(link))
        assert (result.returncode, result.stderr.decode("utf-8").split(":")[0]) == (1, "run-record-invalid")


def _cli_stdin(data: bytes, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run the helper with ``data`` on standard input."""
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args], input=data, capture_output=True, check=False, timeout=60
    )


class TestValueFromStdin:
    """``--value-stdin`` takes the value from a pipe, so no shell-written staging file can be redirected first."""

    def test_piped_value_is_stored(self, review_run: Path) -> None:
        """A JSON object piped in is merged into the section like an inline value."""
        done = _cli_stdin(
            b'{"pr": "7", "path": "a \\"quoted\\" dir"}\r\n',
            "set",
            "--run-dir",
            str(review_run),
            "--section",
            "scope",
            "--value-stdin",
        )
        assert done.returncode == 0, done.stderr
        assert rr.load_record(review_run)["scope"] == {"pr": "7", "path": 'a "quoted" dir'}

    @pytest.mark.parametrize(
        "data",
        [
            pytest.param(b"", id="empty-pipe-from-a-failed-producer"),
            pytest.param(b"{" + b" " * rr.MAX_RECORD_BYTES + b"}", id="over-size-cap"),
            pytest.param(b"not json", id="not-json"),
        ],
    )
    def test_unusable_pipe_is_refused(self, review_run: Path, data: bytes) -> None:
        """An empty, oversized or malformed pipe is refused as invalid and changes nothing."""
        before = (review_run / rr.RECORD_FILE).read_bytes()
        done = _cli_stdin(data, "set", "--run-dir", str(review_run), "--decision", "d", "--step", "s", "--value-stdin")
        assert (done.returncode, done.stderr.split(b":")[0]) == (1, b"run-record-invalid")
        assert (review_run / rr.RECORD_FILE).read_bytes() == before
