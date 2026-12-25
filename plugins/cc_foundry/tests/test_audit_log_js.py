"""Tests for ``hooks/lib/audit-log.js``, the shared append-only audit record writer.

Three contracts are load-bearing and each is tested against something the library cannot influence:

* **Canonical form** — a JavaScript writer and a Python reader must produce identical bytes for the same record. The
  vectors come from a committed fixture built by an independent longhand implementation, so agreement here is
  cross-language agreement rather than a module reproducing itself.
* **Append-only** — nothing in the module may remove, rename, truncate or rewrite a file. Deletion lives solely in the
  explicitly invoked ``prune`` command, and a regression would be silent, so the export surface is asserted directly.
* **Identifier injectivity** — the log file name is a hash, not a sanitised id, because a ``[^a-zA-Z0-9_-] -> _``
  transform maps distinct sessions onto one file. Ill-formed UTF-16 is rejected before hashing for the same reason.

Everything runs through ``node`` against a throwaway home, so no test can touch the runner's real log directory.
"""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from _audit_harness import HOOKS_DIR, AuditEnv, install
from _hook_env import _symlinks_supported
from _limits import HANG_LIMIT

LIBRARY = HOOKS_DIR / "lib" / "audit-log.js"
VECTORS = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "audit" / "canonical_vectors.json").read_text(encoding="utf-8")
)

NODE_UNAVAILABLE = shutil.which("node") is None
_skip_node_unavailable = pytest.mark.skipif(NODE_UNAVAILABLE, reason="requires node to execute the library")
_APPEND = 'lib.appendRecord({"session_id": "s", "action_type": "tool.bash"})'


def _evaluate(audit_env: AuditEnv, expression: str, **env_extra: str) -> object:
    """Evaluate ``expression`` with the installed library bound to ``lib`` and return its JSON value."""
    script = (
        f"const lib = require({json.dumps(str(audit_env.root / 'hooks' / 'lib' / 'audit-log.js'))});"
        f"process.stdout.write(JSON.stringify({expression}) ?? 'undefined');"
    )
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        encoding="utf-8",
        env=audit_env.env(**env_extra),
        timeout=HANG_LIMIT,
        check=False,
    )
    assert proc.returncode == 0, f"node failed: {proc.stderr}"
    return None if proc.stdout == "undefined" else json.loads(proc.stdout)


def _canonicalize_outcome(record: str) -> str:
    """Return a JavaScript expression yielding ``accepted`` or ``rejected`` for ``lib.canonicalize(record)``."""
    return (
        f'(() => {{ try {{ lib.canonicalize({record}); return "accepted"; }} catch (e) {{ return "rejected"; }} }})()'
    )


@pytest.fixture(name="audit_env")
def _audit_env(tmp_path: Path) -> AuditEnv:
    """Return an isolated plugin root and home for the library under test."""
    return install(tmp_path)


@pytest.fixture(name="call_lib")
def _call_lib(audit_env: AuditEnv) -> Callable[..., object]:
    """Return a callable evaluating one JavaScript expression against the installed library."""

    def _call(expression: str, **env_extra: str) -> object:
        """Evaluate ``expression`` with the library bound to ``lib`` and return its JSON value."""
        return _evaluate(audit_env, expression, **env_extra)

    return _call


@pytest.fixture
def unwritable_audit_dir(audit_env: AuditEnv) -> Iterator[Path]:
    """Create the audit directory without write permission and restore it afterwards so tmp cleanup can remove it."""
    audit_env.audit_dir.mkdir(parents=True)
    audit_env.audit_dir.chmod(0o500)
    yield audit_env.audit_dir
    audit_env.audit_dir.chmod(0o700)


def _mode_bits_are_enforced() -> bool:
    """Probe whether the filesystem actually honours POSIX mode bits.

    A capability probe rather than a platform test: native Windows has no mode bits, but so does a POSIX filesystem
    mounted without them, and the interesting question is the capability either way.
    """
    with tempfile.TemporaryDirectory() as scratch:
        probe = Path(scratch) / "mode-probe"
        try:
            probe.mkdir()
            probe.chmod(0o700)
            regular_file = probe / "file"
            regular_file.write_bytes(b"")
            regular_file.chmod(0o600)
            return stat.S_IMODE(probe.stat().st_mode) == 0o700 and stat.S_IMODE(regular_file.stat().st_mode) == 0o600
        except OSError:
            return False


def _owner_can_be_denied() -> bool:
    """Probe whether clearing the write bit actually denies this process."""
    with tempfile.TemporaryDirectory() as scratch:
        probe = Path(scratch) / "deny-probe"
        probe.mkdir()
        try:
            probe.chmod(0o500)
        except OSError:
            return False
        try:
            (probe / "file").write_text("x", encoding="utf-8")
        except OSError:
            return True
        finally:
            probe.chmod(0o700)
        return False


_skip_mode_bits_unavailable = pytest.mark.skipif(
    not _mode_bits_are_enforced(), reason="this filesystem does not enforce POSIX mode bits"
)
_skip_owner_write_denial_unavailable = pytest.mark.skipif(
    not _owner_can_be_denied(), reason="this filesystem does not deny the owner a write"
)
_skip_symlinks_unavailable = pytest.mark.skipif(
    not _symlinks_supported(), reason="this process may not create directory symlinks"
)


def _vector_params() -> list:
    """Return one ``pytest.param`` per canonical vector."""
    return [pytest.param(vector, id=vector["id"]) for vector in VECTORS["vectors"]]


@_skip_node_unavailable
class TestCanonicalForm:
    """The JavaScript canonical form must equal the Python one byte-for-byte."""

    @pytest.mark.parametrize("vector", _vector_params())
    def test_canonical_bytes_match(self, vector: dict, call_lib: Callable[..., object]) -> None:
        """Match the committed canonical serialization exactly.

        Divergence here is the one failure that cannot be caught downstream: two languages that disagree on key order
        or on how a character is escaped produce different hashes for the same record, and every integrity check then
        reports corruption that never happened.
        """
        assert call_lib(f"lib.canonicalize({json.dumps(vector['record'])})") == vector["canonical"]

    @pytest.mark.parametrize("vector", _vector_params())
    def test_record_hash_matches(self, vector: dict, call_lib: Callable[..., object]) -> None:
        """Match the committed SHA-256 of the canonical bytes.

        The hash is what the Python reader recomputes to verify a record, so the same bytes must hash to the same digest
        in both languages.
        """
        assert call_lib(f"lib.recordHash({json.dumps(vector['record'])})") == vector["sha256"]

    def test_record_hash_excludes_itself(self, call_lib: Callable[..., object]) -> None:
        """A record's own hash is computed over the record WITHOUT that hash, or verification could never succeed."""
        hashes = call_lib('[lib.recordHash({"a": 1, "record_hash": "whatever"}), lib.recordHash({"a": 1})]')
        assert hashes[0] == hashes[1]

    @pytest.mark.parametrize(
        "record",
        [
            # JavaScript and Python format floats differently, so the hash would diverge.
            pytest.param('{"a": 1.5}', id="float"),
            # A lone surrogate cannot be UTF-8 encoded by the Python reader, so the writer must refuse it.
            pytest.param('{"a": "x\\uD800"}', id="ill-formed-string"),
        ],
    )
    def test_unserializable_value_is_rejected(self, call_lib: Callable[..., object], record: str) -> None:
        """A value the Python reader would hash differently must be refused rather than serialized.

        No float may be serialized, and an ill-formed string (a lone surrogate) is refused, because either would make
        the two languages' hashes diverge.
        """
        assert call_lib(_canonicalize_outcome(record)) == "rejected"

    def test_proto_key_is_rejected(self, call_lib: Callable[..., object]) -> None:
        """``__proto__`` is rejected rather than silently dropped from the serialized record.

        Assigning that key into an ordinary object sets the prototype instead of creating an own property, so the key
        disappears from ``JSON.stringify`` while a Python reader keeps it — the same record, two hashes, and every
        such record reported as corrupt. The parse is done with ``JSON.parse`` because that is how such a key would
        realistically arrive: as data, not as a literal an author typed.
        """
        assert call_lib(_canonicalize_outcome('JSON.parse(\'{"__proto__":1,"a":2}\')')) == "rejected"

    def test_json_parse_keeps_proto_key_as_own_property(self, call_lib: Callable[..., object]) -> None:
        """``JSON.parse`` keeps ``__proto__`` as an own property, the premise the guard's rejection relies on.

        This exercises the JavaScript engine, not the library: with the guard removed the sorter must still not drop the
        key (``sortDeep`` uses a null-prototype accumulator), but that part is only covered if the key arrives as an own
        property in the first place.
        """
        assert call_lib('Object.keys(JSON.parse(\'{"__proto__":1,"a":2}\')).length') == 2

    # `__proto__` is absent here on purpose: this case builds a JS object LITERAL, where `__proto__:` sets the
    # prototype and never becomes a key, so the guard would have nothing to reject. Its real form — arriving through
    # `JSON.parse`, where it IS an own property — is covered by the dedicated test above.
    @pytest.mark.parametrize("key", ["9", "0", "42", "a-b", "a.b", "a b", "", "é", "constructor", "prototype"])
    def test_non_identifier_key_is_rejected(self, key: str, call_lib: Callable[..., object]) -> None:
        """Only ASCII identifiers may be keys, and a decimal one is the case that would silently corrupt.

        JavaScript treats a decimal key as an array index and emits such keys first, in numeric order, whatever the sort
        produced; Python's ``sort_keys`` orders them lexicographically. ``{"9":1,"10":2}`` therefore serializes
        differently in the two languages, so every record carrying one would read as corrupt on the Python side. The
        remaining cases are the same rule applied to keys that are merely not identifiers.
        """
        assert call_lib(_canonicalize_outcome(json.dumps({key: 1}))) == "rejected"

    def test_python_agrees_on_key_order_for_every_accepted_key(self, call_lib: Callable[..., object]) -> None:
        """Whatever the guard admits must serialize identically in both languages — that is the point of the guard.

        Keys mixing case, underscore and digits are the ones whose order a locale-aware or index-first sort would
        change, so Python's ``sort_keys`` output is the reference.
        """
        record = {"zed": 1, "Alpha": 2, "_under": 3, "m9": 4, "M": 5}
        expected = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        assert call_lib(f"lib.canonicalize({json.dumps(record)})") == expected

    @pytest.mark.parametrize(
        ("record", "canonical"),
        [
            pytest.param('{"a": null}', '{"a":null}', id="explicit-null-is-kept"),
            pytest.param("{}", "{}", id="absence-stays-absent"),
        ],
    )
    def test_null_is_explicit_and_absence_is_absence(
        self, call_lib: Callable[..., object], record: str, canonical: str
    ) -> None:
        """An explicit null and an absent key are different records with different canonical forms.

        Collapsing the two would let a record that omitted a field hash the same as one that recorded it as null.
        """
        assert call_lib(f"lib.canonicalize({record})") == canonical


@_skip_node_unavailable
class TestIdentifiers:
    """Filesystem keys are hashes because sanitising them merges distinct sessions."""

    def test_distinct_ids_do_not_collide(self, call_lib: Callable[..., object]) -> None:
        """``a/b`` and ``a?b`` must land in different files — a character-class sanitiser maps both to ``a_b``."""
        keys = call_lib('[lib.fsKey("a/b"), lib.fsKey("a?b")]')
        assert keys[0] != keys[1]

    @pytest.mark.parametrize(
        "identifier",
        [
            pytest.param("\\uD800", id="lone-high-surrogate"),
            pytest.param("x\\uDC00", id="lone-low-surrogate"),
            pytest.param("\\uD800\\uD800", id="two-high-surrogates"),
        ],
    )
    def test_ill_formed_ids_are_rejected_not_hashed(self, identifier: str, call_lib: Callable[..., object]) -> None:
        """Reject ill-formed UTF-16 before hashing.

        UTF-8 encoding of ill-formed UTF-16 is not injective, so hashing first would map several distinct ids onto one
        key. Rejecting yields ``_no-session.jsonl`` and an explicit null, which is honest about what is not known.
        """
        assert call_lib(f'[lib.usableId("{identifier}"), lib.fsKey("{identifier}")]') == [None, None]

    def test_empty_id_is_unusable(self, call_lib: Callable[..., object]) -> None:
        """An empty string is not an identifier."""
        assert call_lib('lib.usableId("")') is None

    def test_no_session_goes_to_the_shared_stream(self, call_lib: Callable[..., object]) -> None:
        """Records with no usable session id share one file whose name cannot collide with a real key."""
        paths = call_lib('[lib.logPath(null), lib.logPath("real")]')
        assert (Path(str(paths[0])).name, Path(str(paths[1])).name.startswith("s-")) == ("_no-session.jsonl", True)


class TestAppendOnlySource:
    """The module's source may not contain any filesystem removal or rewrite API."""

    def test_library_source_has_no_removal_api(self) -> None:
        """No exported function may call a filesystem removal API.

        The invariant is the design: three earlier revisions each added a coordination mechanism that deleted or
        replaced a file, and each was found unsound. A regression would be silent at runtime, so it is asserted here.
        """
        source = LIBRARY.read_text(encoding="utf-8")
        forbidden = ("unlinkSync", "rmSync", "rmdirSync", "renameSync", "truncateSync", "writeFileSync", "ftruncate")
        assert [name for name in forbidden if name in source] == []


@_skip_node_unavailable
class TestAppendOnly:
    """The module may only ever append."""

    @_skip_mode_bits_unavailable
    def test_append_creates_the_directory_private(self, audit_env: AuditEnv, call_lib: Callable[..., object]) -> None:
        """The log directory is 0700 and the file 0600 — nothing here is meant to be shared.

        Audit records name sessions and actions, so a world-readable directory or file would leak them to other users of
        the machine.
        """
        call_lib(_APPEND)
        assert stat.S_IMODE(audit_env.audit_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(audit_env.log_files()[0].stat().st_mode) == 0o600

    def test_second_append_does_not_rewrite_the_first(
        self, audit_env: AuditEnv, call_lib: Callable[..., object]
    ) -> None:
        """Appending leaves earlier bytes untouched, which is what lets several processes write one file at once."""
        call_lib('lib.appendRecord({"session_id": "s", "action_type": "tool.bash", "record_id": "first"})')
        first_bytes = audit_env.log_files()[0].read_bytes()
        call_lib('lib.appendRecord({"session_id": "s", "action_type": "tool.bash", "record_id": "second"})')
        assert audit_env.log_files()[0].read_bytes().startswith(first_bytes)


@_skip_node_unavailable
class TestFailureIsReturnedNeverRaised:
    """Callers are hooks whose decision must not depend on whether logging worked."""

    def test_disabled_writes_nothing(self, audit_env: AuditEnv, call_lib: Callable[..., object]) -> None:
        """``RIG_AUDIT=0`` writes no file at all and reports why."""
        result = call_lib(_APPEND, RIG_AUDIT="0")
        assert (result["_unwritten"], result["reason"], audit_env.audit_dir.exists()) == (True, "disabled", False)

    @_skip_owner_write_denial_unavailable
    def test_unwritable_directory_returns_instead_of_throwing(
        self, unwritable_audit_dir: Path, call_lib: Callable[..., object]
    ) -> None:
        """An unusable log directory degrades to no-audit; it never raises into the hook that called it."""
        result = call_lib(_APPEND)
        assert result["_unwritten"] is True
        assert "append-failed" in result["reason"]

    @_skip_symlinks_unavailable
    def test_symlinked_log_directory_degrades(self, audit_env: AuditEnv, call_lib: Callable[..., object]) -> None:
        """A symlinked log directory is refused rather than followed."""
        elsewhere = audit_env.home / "elsewhere"
        elsewhere.mkdir(parents=True)
        (audit_env.home / ".claude" / "logs").mkdir(parents=True)
        (audit_env.home / ".claude" / "logs" / "audit").symlink_to(elsewhere, target_is_directory=True)
        result = call_lib(_APPEND)
        assert (result["_unwritten"], result["reason"], list(elsewhere.iterdir())) == (True, "log-dir-symlink", [])

    def test_unserializable_record_returns_instead_of_throwing(self, call_lib: Callable[..., object]) -> None:
        """A record the canonical form forbids is reported, not raised."""
        result = call_lib('lib.appendRecord({"session_id": "s", "action_type": "tool.bash", "n": 1.5})')
        assert result["_unwritten"] is True
        assert result["reason"].startswith("unserializable")


@_skip_node_unavailable
class TestNoSessionCutoff:
    """The shared stream has a soft cutoff, never a rewrite."""

    def test_refuses_at_the_cutoff_and_leaves_the_file_unchanged(
        self, audit_env: AuditEnv, call_lib: Callable[..., object]
    ) -> None:
        """At the cutoff the writer stops appending; it never truncates, rotates or compacts what is already there."""
        call_lib('lib.appendRecord({"session_id": null, "action_type": "tool.bash"})')
        target = audit_env.audit_dir / "_no-session.jsonl"
        before = target.read_bytes()
        result = call_lib(
            'lib.appendRecord({"session_id": null, "action_type": "tool.bash"})', RIG_AUDIT_NOSESSION_MAX_BYTES="1"
        )
        assert (result["_unwritten"], result["reason"], target.read_bytes()) == (True, "no-session-cutoff", before)


@_skip_node_unavailable
class TestIdentityAndRedaction:
    """Plugin identity comes from ``plugin.json``; command text never enters a record."""

    def test_identity_comes_from_the_manifest_not_the_directory(self, tmp_path: Path) -> None:
        """The installed cache nests plugins under a VERSION directory, so the basename is not a name."""
        env = install(tmp_path / "case", name="oss", version="1.2.3")
        assert _evaluate(env, "[lib.logicalPlugin(), lib.pluginVersion()]") == ["cc_oss", "1.2.3"]

    def test_unreadable_manifest_yields_unknown_identity(self, tmp_path: Path) -> None:
        """An unreadable ``plugin.json`` gives ``unknown`` and a null version, never an invented one."""
        env = install(tmp_path / "case")
        (env.root / ".claude-plugin" / "plugin.json").unlink()
        assert _evaluate(env, "[lib.logicalPlugin(), lib.pluginVersion()]") == ["unknown", None]

    def test_redact_returns_a_digest_and_never_the_text(self, call_lib: Callable[..., object]) -> None:
        """Command text must never leave this function."""
        result = call_lib('lib.redact("echo secret-token")')
        assert set(result) == {"digest"}
        assert "secret" not in json.dumps(result)
