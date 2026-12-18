"""Staleness resolution is git-root anchored, memoized, and honest when git fails.

Four independent defects are gated here, one class each:

* **Anchoring** — every git subprocess behind the staleness check runs with ``cwd``
  at the repository root. The index records paths relative to that root, so an
  unanchored call issued from a subdirectory got subdirectory-relative paths back:
  every stored path then read as "deleted" and every listed path as "added", making
  a query from any subdirectory report a permanently stale index, self-heal on every
  call, and answer ``query_complete: false`` forever.
* **Memoization** — the tracked-blob read is resolved once per invocation. Two
  consumers (the self-heal decision and the coverage block) asked the same question
  and spawned two identical ``git ls-files`` subprocesses per query.
* **Failure honesty** — a git failure *inside* a repository reports staleness as
  undetermined. Swallowed by a blanket ``except Exception``, it previously read as
  "no files changed", i.e. as positive evidence of a fresh index.
* **File-set parity** — the v2 timestamp fallback watches the same file set the
  index writer records, so a changed ``.pyi``/``.rst``/doc file cannot report "fresh".

The anchoring and file-set classes need a real git repo because both checks are
git-driven; the memoization and failure classes drive the resolver in-process so the
subprocess count and the failure taxonomy can be observed exactly.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from _scan_helpers import index_path_for, init_repo, run_git, run_scan
from codemap_py import query
from codemap_py.scanner import discovery


@mock.patch.object(query.index_io, "run_text", autospec=True, return_value=subprocess.CompletedProcess([], 0, "", ""))
def test_incremental_self_heal_propagates_refresh_provenance(
    mock_run: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The child scan receives self-heal facts while preserving unrelated runtime state.

    The incremental scan is spawned with a copy of the caller's environment; the codex runtime marker already present
    must survive next to the trigger, changed-count and stale-before facts the self-heal adds for the child's telemetry.
    """
    scan_bin = tmp_path / "scan-index"
    scan_bin.write_text("placeholder")
    monkeypatch.setenv("CODEMAP_RUNTIME", "codex")

    ran = query._run_incremental_scan(scan_bin, tmp_path, 3)

    env = mock_run.call_args.kwargs["env"]
    assert ran is True
    assert env["CODEMAP_RUNTIME"] == "codex"
    assert env["CODEMAP_REFRESH_TRIGGER"] == "query_self_heal"
    assert env["CODEMAP_REFRESH_CHANGED_COUNT"] == "3"
    assert env["CODEMAP_REFRESH_STALE_BEFORE"] == "true"


def _literal_cap(source: str, name: str) -> int:
    """Return the integer *name* is assigned to at module level in *source*.

    Read by AST rather than by importing: two of the three helpers are standalone
    executables (one has no ``.py`` suffix at all) and importing them for a constant
    would drag in their side effects.

    >>> _literal_cap("LIMIT = 7\\n", "LIMIT")
    7
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return int(eval(compile(ast.Expression(node.value), "<cap>", "eval")))  # noqa: S307
    raise AssertionError(f"{name} not assigned at module level")


def _query_from(scan_query: Path, cwd: Path, index_path: Path, *args: str, frozen: bool = False) -> dict:
    """Run scan-query from *cwd* against *index_path* and return the parsed JSON.

    Args:
        scan_query: path to the ``scan-query`` entry point.
        cwd: directory to launch the query from — the whole point of these tests.
        index_path: index to query.
        *args: subcommand and its arguments.
        frozen: set ``SCAN_NO_AUTOBUILD=1`` to suppress the inline self-heal, so a
            staleness verdict can be observed instead of being repaired before it is
            reported.
    """
    env = {**os.environ, "CODEMAP_LOGGING": "false"}
    if frozen:
        env["SCAN_NO_AUTOBUILD"] = "1"
    result = subprocess.run(
        [sys.executable, str(scan_query), "--index", str(index_path), *args],
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    return json.loads(result.stdout)


def _build_committed_repo(root: Path, scan_index: Path) -> tuple[Path, Path]:
    """Create a clean indexed repository with a nested package under *root*.

    Nesting matters: ``pkg/deep/`` is the subdirectory a query is issued from, and
    is deep enough that subdirectory-relative paths cannot coincide with the
    root-relative paths the index recorded.
    """
    (root / "pkg" / "deep").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "gamma.py").write_text('"""Leaf."""\n\n\ndef func_gamma(x):\n    return x + 1\n')
    (root / "pkg" / "alpha.py").write_text(
        '"""Imports gamma."""\n\nimport pkg.gamma as gamma\n\n\ndef func_alpha(x):\n    return gamma.func_gamma(x)\n'
    )
    (root / "pkg" / "deep" / "__init__.py").write_text("")
    (root / "pkg" / "deep" / "leaf.py").write_text('"""Deep leaf."""\n\n\ndef deep_fn():\n    return 1\n')
    init_repo(root)
    run_git(root, "add", "-A")
    run_git(root, "commit", "-q", "-m", "init")
    run_scan(scan_index, root)
    index_path = index_path_for(root)
    assert index_path.exists()
    return root, index_path


@pytest.fixture(name="committed_repo")
def _committed_repo(tmp_path: Path, scan_index: Path) -> tuple[Path, Path]:
    """Create a fresh clean indexed repository for tests that commit further changes to it."""
    return _build_committed_repo(tmp_path / "anchored", scan_index)


@pytest.fixture(name="pristine_committed_repo", scope="module")
def _pristine_committed_repo(tmp_path_factory: pytest.TempPathFactory, scan_index: Path) -> tuple[Path, Path]:
    """Create the clean indexed repository once per module for tests that only query it.

    The queries here are fully committed and never write under the root, so no self-heal rewrites the index and the
    shared tree stays pristine across tests.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("CODEMAP_LOGGING", "false")  # the autouse gate is function-scoped, so it is off during setup
        return _build_committed_repo(tmp_path_factory.mktemp("pristine") / "anchored", scan_index)


# Commit dates are pinned so a ``--since`` window can sit strictly between the two commits.
# With ambient timestamps both commits fall inside any window wide enough to catch the
# second, and a pathspec test then passes on the first commit's .py files no matter what
# the pathspec says.
_SOURCE_COMMIT_DATE = "2020-01-01T00:00:00+0000"
_STUB_COMMIT_DATE = "2021-01-01T00:00:00+0000"
_BETWEEN_COMMITS = "2020-06-01T00:00:00+00:00"
_AFTER_ALL_COMMITS = "2022-01-01T00:00:00+00:00"


def _commit_at(root: Path, when: str, message: str) -> None:
    """Commit staged changes with author and committer date both pinned to *when*.

    ``git log --since`` filters on committer date, which ``--date`` alone does not set.
    """
    env = {**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when}
    result = subprocess.run(
        ["git", "commit", "-q", "-m", message, "--date", when],
        cwd=str(root),
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture(name="dated_repo")
def _dated_repo(tmp_path: Path) -> Path:
    """Create a repository whose second commit changes only a type stub.

    Isolating the stub in its own commit is what makes the file-set question decidable:
    if the pathspec does not cover ``*.pyi`` there is nothing else in that commit for it
    to match on.
    """
    root = tmp_path / "dated"
    root.mkdir()
    (root / "mod.py").write_text("def f():\n    return 1\n")
    init_repo(root)
    run_git(root, "add", "-A")
    _commit_at(root, _SOURCE_COMMIT_DATE, "sources")
    (root / "mod.pyi").write_text("def f() -> int: ...\n")
    run_git(root, "add", "-A")
    _commit_at(root, _STUB_COMMIT_DATE, "stub only")
    return root


@pytest.fixture(name="reset_query_caches", autouse=True)
def _reset_query_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear the module-level git/staleness memos so each in-process test starts cold.

    ``query`` caches git root, exclusions, blob SHAs, and the coverage block for the lifetime of one CLI invocation;
    inside a single pytest process those would otherwise leak between tests.
    """
    monkeypatch.setattr(query.index_io, "_file_shas_cache", None)
    monkeypatch.setattr(query.index_io, "_fingerprint_root", None)
    monkeypatch.setattr(query.coverage, "_coverage_cache", None)
    monkeypatch.setattr(query.index_io, "_git_root_cache", None)
    monkeypatch.setattr(query.index_io, "_git_root_resolved", False)
    # An earlier in-process CLI run on the same xdist worker can leave this flag set, which swaps the veto reason.
    monkeypatch.setattr("codemap_py.query_state._root_mismatch", False)


class TestGitRootAnchoring:
    """A query answers identically from the repository root and from a subdirectory."""

    @pytest.mark.parametrize(
        "query_dir_parts",
        [
            pytest.param((), id="repository-root"),
            pytest.param(("pkg", "deep"), id="nested-subdirectory"),
        ],
    )
    def test_unchanged_repo_is_not_stale(self, pristine_committed_repo, scan_query, query_dir_parts) -> None:
        """A freshly scanned, fully committed repo is not stale from its root or from a nested subdirectory.

        The index stores root-relative paths; a query launched from ``pkg/deep`` must compare against them at the git
        root, otherwise every stored path reads as deleted and the index is stale forever.
        """
        root, index_path = pristine_committed_repo
        data = _query_from(scan_query, root.joinpath(*query_dir_parts), index_path, "deps", "pkg.alpha")
        assert data["index"]["stale"] is False

    def test_subdirectory_query_has_no_blind_spots(self, pristine_committed_repo, scan_query) -> None:
        """A subdirectory query claims completeness and lists no untracked-file blind spot.

        Fully committed tree queried from ``pkg/deep``: anchoring must not invent a phantom blind spot (untracked files
        that are really tracked) or withdraw ``query_complete``.
        """
        root, index_path = pristine_committed_repo
        data = _query_from(scan_query, root / "pkg" / "deep", index_path, "rdeps", "pkg.gamma")
        assert data["index"]["query_complete"] is True
        assert data["index"]["untracked_py"] == []

    def test_real_edit_is_detected_from_subdirectory(self, committed_repo, scan_query) -> None:
        """Anchoring must not blind the check: an actual committed edit still reads as stale.

        Run frozen, because the inline self-heal would otherwise repair the index and report ``stale: false`` truthfully
        — hiding whether the change was seen at all.
        """
        root, index_path = committed_repo
        (root / "pkg" / "gamma.py").write_text('"""Leaf."""\n\n\ndef func_gamma(x):\n    return x + 99\n')
        run_git(root, "add", "-A")
        run_git(root, "commit", "-q", "-m", "edit gamma")
        data = _query_from(scan_query, root / "pkg" / "deep", index_path, "deps", "pkg.alpha", frozen=True)
        assert data["index"]["stale"] is True


class TestNonAsciiPathParity:
    """A committed non-ASCII module reads as fresh, because reader and writer both take git paths NUL-separated.

    The scanner records ``file_shas`` from ``git ls-files -s -z``. The query side read the default listing, which
    C-quotes a non-ASCII path, so the recorded key never matched: the file read as deleted plus added, every query self-
    healed, and the index stayed stale on a clean tree however often it was rebuilt.
    """

    def test_clean_tree_with_non_ascii_module_is_not_stale(self, tmp_path: Path, scan_index: Path, scan_query: Path):
        """A fresh index over a committed ``pkg/modé.py`` reports ``stale: false`` with self-heal disabled.

        ``core.quotePath`` is forced on so git would C-quote the non-ASCII name in its default listing; the reader must
        still agree with the writer's NUL-separated paths.
        """
        root = tmp_path / "quoted"
        (root / "pkg").mkdir(parents=True)
        (root / "pkg" / "__init__.py").write_text("")
        (root / "pkg" / "modé.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
        init_repo(root)
        run_git(root, "config", "core.quotePath", "true")
        run_git(root, "add", "-A")
        run_git(root, "commit", "-q", "-m", "init")
        run_scan(scan_index, root)
        index_path = index_path_for(root)

        data = _query_from(scan_query, root, index_path, "deps", "pkg", frozen=True)

        assert data["index"]["stale"] is False


class TestFileShaMemoization:
    """The tracked-blob read costs one git subprocess per invocation, not one per consumer."""

    @mock.patch.object(discovery, "checked_output", autospec=True, return_value=b"sha1")
    def test_repeated_reads_spawn_one_subprocess(
        self, mock_check_output: mock.Mock, reset_query_caches, monkeypatch, tmp_path
    ) -> None:
        """Both staleness consumers share a single resolved result.

        The self-heal decision and the coverage block ask the same question in one invocation; three reads through the
        two entry points must reach git exactly once.
        """
        monkeypatch.setattr(query.index_io, "_get_git_root_cached", lambda: tmp_path)

        query._get_current_file_shas()
        query._get_current_file_shas()
        query._current_file_shas()

        assert mock_check_output.call_count == 1

    @mock.patch.object(discovery, "checked_output", autospec=True, return_value=b"sha1")
    def test_object_format_read_is_anchored_at_git_root(
        self, mock_check_output: mock.Mock, reset_query_caches, monkeypatch, tmp_path
    ) -> None:
        """The scanner reads the root's Git object format once, from the git root, before hashing source bytes.

        Anchoring the one memoized git call at the repository root is what keeps subdirectory queries from receiving
        subdirectory-relative answers.
        """
        monkeypatch.setattr(query.index_io, "_get_git_root_cached", lambda: tmp_path)

        query._get_current_file_shas()

        assert list(mock_check_output.call_args.args[0]) == ["git", "rev-parse", "--show-object-format"]
        assert mock_check_output.call_args.kwargs["cwd"] == str(tmp_path)


def _source_digest(content: bytes, algorithm: str) -> str:
    """Encode an independent legacy content digest or Git blob digest for a fixture."""
    source = content if algorithm == "md5" else f"blob {len(content)}\0".encode() + content
    return hashlib.new(algorithm, source, usedforsecurity=False).hexdigest()


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("md5", "md5", id="legacy"),
        pytest.param("sha1", "sha1", id="git-sha1"),
        pytest.param("sha256", "sha256", id="git-sha256"),
        pytest.param("sha1", "sha256", id="mixed"),
    ],
)
@pytest.mark.parametrize(
    ("contents", "changed"),
    [
        pytest.param(b"x = 1\n", [], id="unchanged"),
        pytest.param(b"x = 2\n", ["first.py"], id="edited"),
    ],
)
def test_freshness_reads_each_export_source_once(tmp_path, monkeypatch, first, second, contents, changed):
    """Check both physical source opens and bytes consumed when the local digest format differs."""
    (tmp_path / "first.py").write_bytes(contents)
    (tmp_path / "second.py").write_bytes(b"pass\n")
    recorded = {
        "first.py": _source_digest(b"x = 1\n", first),
        "second.py": _source_digest(b"pass\n", second),
        "__coverage_mtime__": "123",
    }
    monkeypatch.setattr(query.index_io, "_fingerprint_root", tmp_path)
    original = Path.open
    reads = []

    class MeteredReader(io.BufferedReader):
        """Observe actual reads from the source handle including repeated scans."""

        def read(self, size=-1):
            """Record consumed bytes, excluding EOF."""
            data = super().read(size)
            reads[-1] += len(data)
            return data

    def observe(path, mode="r", *args, **kwargs):
        """Leave unrelated opens alone and preserve the source file descriptor for fstat."""
        if path.parent == tmp_path and path.suffix == ".py" and mode == "rb":
            reads.append(0)
            return MeteredReader(original(path, mode, buffering=0))
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    assert query.index_io._changed_py_files({"file_shas": recorded}) == changed
    assert reads == [len(contents), len(b"pass\n")]


@pytest.mark.parametrize("algorithm", ["md5", "sha1", "sha256"])
def test_export_detects_last_file_deletion(tmp_path, monkeypatch, algorithm):
    """Empty discovery still invalidates an index for each recorded digest format."""
    monkeypatch.setattr(query.index_io, "_fingerprint_root", tmp_path)
    index = {"file_shas": {"gone.py": _source_digest(b"pass\n", algorithm)}}
    assert query.index_io._changed_py_files(index) == ["gone.py"]


def test_unreadable_export_marks_freshness_undetermined(tmp_path, monkeypatch, capsys):
    """A failed source read cannot turn into a deletion or a complete answer."""
    path = tmp_path / "source.py"
    path.write_bytes(b"pass\n")
    original = Path.open

    def denied(source, *args, **kwargs):
        """Refuse the source read without relying on host permissions."""
        if source == path:
            raise PermissionError("unreadable file")
        return original(source, *args, **kwargs)

    monkeypatch.setattr(query.index_io, "_fingerprint_root", tmp_path)
    monkeypatch.setattr(Path, "open", denied)
    index = {"modules": [], "file_shas": {path.name: _source_digest(b"pass\n", "sha1")}}
    assert query.index_io._changed_py_files(index) is None
    status = query._coverage(index)
    assert query._query_complete(status, command="central", module_status=None, module_name=None) == (
        False,
        "stale_undetermined",
    )
    assert "PermissionError" in capsys.readouterr().err


class TestGitFailureIsUndetermined:
    """A git failure inside a repository is reported, never read as a fresh index."""

    @pytest.fixture(name="fail_git")
    def _fail_git(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        """Return a callable making the tracked-blob git read raise while a repository root still resolves."""

        def _fail(exc: Exception) -> None:
            (tmp_path / ".git").mkdir()
            monkeypatch.setattr(query.index_io, "_get_git_root_cached", lambda: tmp_path)
            failing = mock.create_autospec(discovery.checked_output, side_effect=exc)
            monkeypatch.setattr(discovery, "checked_output", failing)

        return _fail

    @pytest.fixture(name="no_untracked_files")
    def _no_untracked_files(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Report no untracked sources so the coverage block depends on the staleness verdict alone."""
        monkeypatch.setattr(query.index_io, "_untracked_py_files", lambda: [])

    @pytest.mark.parametrize(
        "exc",
        [
            pytest.param(FileNotFoundError("git"), id="git-binary-missing"),
            pytest.param(subprocess.CalledProcessError(128, "git"), id="git-nonzero-exit"),
            pytest.param(subprocess.TimeoutExpired("git", 10), id="git-timeout"),
        ],
    )
    def test_failure_classifies_as_git_error(self, reset_query_caches, fail_git, exc) -> None:
        """Every git failure mode inside a repo resolves to the git_error status.

        Missing binary, non-zero exit and timeout all used to fall into a blanket ``except`` that read as "nothing
        changed"; each must now be classified as an error instead.
        """
        fail_git(exc)

        assert query._current_file_shas().status == query._SHAS_GIT_ERROR

    def test_failure_emits_a_diagnostic(self, reset_query_caches, fail_git, capsys) -> None:
        """The failure is surfaced on stderr rather than swallowed silently.

        A user who sees ``UNDETERMINED`` knows the freshness verdict is unavailable, not that the index is fresh.
        """
        fail_git(FileNotFoundError("git"))

        query._current_file_shas()

        assert "UNDETERMINED" in capsys.readouterr().err

    @mock.patch.object(query.index_io, "_get_git_root_cached", autospec=True, return_value=None)
    def test_absent_repository_is_not_an_error(self, mock_get_git_root_cached, reset_query_caches, capsys) -> None:
        """Outside a repository there is no git failure to report — the path stays quiet.

        A plain directory has no repository to be undetermined about, so it resolves to the no-repo status without any
        stderr noise.
        """
        resolved = query._current_file_shas()

        assert resolved.status == query._SHAS_NO_REPO
        assert capsys.readouterr().err == ""

    def test_coverage_marks_staleness_undetermined(self, reset_query_caches, fail_git, no_untracked_files) -> None:
        """The coverage block carries the undetermined flag instead of a bare stale=False.

        The coverage block is what the query response publishes, so the git failure has to reach it as an explicit flag.
        """
        fail_git(FileNotFoundError("git"))

        base = query._coverage({"modules": [], "file_shas": {"a.py": "deadbeef"}})

        assert base["stale_undetermined"] is True

    def test_undetermined_staleness_vetoes_completeness(self, reset_query_caches, fail_git, no_untracked_files) -> None:
        """An unmeasurable index cannot yield a complete answer.

        With freshness undetermined the query must withdraw ``query_complete`` and name ``stale_undetermined`` as the
        reason, so callers do not treat the answer as exhaustive.
        """
        fail_git(FileNotFoundError("git"))
        base = query._coverage({"modules": [], "file_shas": {"a.py": "deadbeef"}})

        verdict = query._query_complete(base, command="central", module_status=None, module_name=None)

        assert verdict == (False, "stale_undetermined")

    @mock.patch.object(query.index_io, "_get_git_root_cached", autospec=True, return_value=None)
    def test_absent_repository_keeps_the_legacy_block(
        self, mock_get_git_root_cached, reset_query_caches, no_untracked_files
    ) -> None:
        """Without a repository the coverage block gains no new key (non-git trees unchanged).

        The undetermined flag only exists for a git failure inside a repository; trees that were never repositories must
        keep returning the block they always did.
        """
        base = query._coverage({"modules": [], "file_shas": {"a.py": "deadbeef"}})

        assert "stale_undetermined" not in base


class TestWriterReaderFileSetParity:
    """Both staleness paths watch the file set the index writer actually records."""

    @pytest.mark.parametrize("pattern", ["*.py", "*.pyi", "*.rst", "docs/**/*.md"])
    def test_pathspec_covers_every_indexed_kind(self, pattern: str) -> None:
        """Every file kind scan-index records a SHA for is watched for staleness.

        If the reader's pathspec lacked a kind the writer records, a change to that kind (a stub, an ``.rst`` or a doc
        page) could never mark the index stale.
        """
        assert pattern in query._INDEXED_PATHSPEC

    def test_blob_reader_uses_scanner_discovery(self, reset_query_caches, monkeypatch, tmp_path) -> None:
        """Query freshness sees discovered untracked source and docs, and respects scanner exclusions.

        A bare repository holds an untracked module, stub, ``.rst`` and ``docs`` page plus a non-indexed README and a
        hidden directory; the reader must return exactly what the scanner's own discovery would record.
        """
        from codemap_py.scanner.discovery import get_file_hashes
        from codemap_py.scanner.exclusions import _load_exclusions

        run_git(tmp_path, "init", "-q")
        (tmp_path / "mod.py").write_bytes(b"value = 1\n")
        (tmp_path / "mod.pyi").write_bytes(b"value: int\n")
        (tmp_path / "guide.rst").write_bytes(b":func:`mod.value`\n")
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "api.md").write_bytes(b"[value][mod.value]\n")
        (tmp_path / "README.md").write_bytes(b"Not indexed\n")
        (tmp_path / ".hidden").mkdir()
        (tmp_path / ".hidden" / "skip.py").write_bytes(b"value = 2\n")
        monkeypatch.setattr(query.index_io, "_get_git_root_cached", lambda: tmp_path)
        actual = query._get_current_file_shas()
        assert set(actual) == {"mod.py", "mod.pyi", "guide.rst", "docs/api.md"}
        assert actual == get_file_hashes(tmp_path, _load_exclusions(tmp_path))

    @mock.patch(
        "codemap_py.query.index_io.run_text", autospec=True, return_value=subprocess.CompletedProcess([], 0, "", "")
    )
    @mock.patch.object(query.index_io, "_get_git_root_cached", autospec=True, side_effect=lambda: Path("/repo"))
    def test_timestamp_fallback_passes_the_shared_pathspec(
        self, mock_get_git_root_cached, mock_run: mock.Mock, reset_query_caches
    ) -> None:
        """The v2 fallback asks git for the same file set, not a narrower hand-written one.

        Only the argument vector handed to git matters here, so the subprocess is replaced; the real-git behaviour of
        the same fallback is covered by the stub-only-commit case below.
        """
        query.check_staleness("2020-01-01T00:00:00+00:00")

        command = list(mock_run.call_args.args[0])
        assert command[command.index("--") + 1 :] == list(query._INDEXED_PATHSPEC)

    @pytest.mark.parametrize(
        ("window_start", "expected_stale"),
        [
            pytest.param(_BETWEEN_COMMITS, True, id="window-spans-stub-only-commit"),
            pytest.param(_AFTER_ALL_COMMITS, False, id="window-after-every-commit"),
        ],
    )
    @mock.patch.object(query.index_io, "_git_root_resolved", True)
    def test_timestamp_fallback_sees_a_stub_only_commit(
        self, dated_repo, monkeypatch, window_start, expected_stale
    ) -> None:
        """A commit touching only a ``.pyi`` registers as a change, and a window past it reports fresh.

        The pre-fix pathspec watched ``*.py`` alone, so the stub-only commit read as "fresh" and a ``file_shas``-less
        index claimed currency it did not have. The after-every-commit case is the control: without it, the stale case
        could pass merely because the window also swept in the earlier ``.py`` commit.
        """
        monkeypatch.chdir(dated_repo)
        monkeypatch.setattr(query.index_io, "_git_root_cache", dated_repo)
        assert query.check_staleness(window_start) is expected_stale


class TestIndexSizeCapAgreement:
    """Every index-size ceiling in the plugin is the same number as the query engine's.

    This class replaces one that asserted the *opposite* — that the helpers deliberately capped lower. That divergence
    was never a second policy: at 50 MB the helpers refused real indexes, and this repository's own index measured 131
    MB, so `check-index-currency` answered ``no_index`` for it. ``no_index`` is what a project with no index at all
    reports, so the staleness gate silently stopped firing on exactly the large repositories it exists for. A helper
    ceiling below the engine's would recreate that blind spot.
    """

    #: Helper modules whose ceiling must match the engine's, with the constant's name.
    _HELPER_CAPS = (
        pytest.param("bin/check-index-currency", "MAX_INDEX_SIZE", id="check-index-currency"),
        pytest.param("bin/scan-stats.py", "MAX_INDEX_SIZE", id="scan-stats"),
        pytest.param("bin/smoke_test_index.py", "MAX_INDEX_SIZE", id="smoke-test-index"),
    )

    def test_engine_cap_is_the_documented_value(self) -> None:
        """The ceiling stays pinned at the documented 512 MiB rather than drifting.

        The helpers are compared against this constant, so the constant itself must not move unnoticed.
        """
        assert query._MAX_INDEX_SIZE_BYTES == 512 * 1024 * 1024

    @pytest.mark.parametrize(("rel", "const"), _HELPER_CAPS)
    def test_helper_cap_is_not_below_the_engine(self, rel: str, const: str) -> None:
        """No helper refuses an index the engine would serve.

        Each helper's ceiling is read from its source by AST; a value under the engine's recreates the ``no_index``
        blind spot on large repositories.
        """
        # parents[3]: query is a package, so __file__ is query/__init__.py.
        plugin_root = Path(query.__file__).resolve().parents[3]

        cap = _literal_cap((plugin_root / rel).read_text(encoding="utf-8"), const)

        assert cap >= query._MAX_INDEX_SIZE_BYTES, (
            f"{rel} caps at {cap}, below the engine's {query._MAX_INDEX_SIZE_BYTES}"
        )
