"""Guard the overlapped release readiness audit: pinned range, reused gather evidence and a report-only audit."""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import run_audit_checks
from _oss_shell_plugin import render_shell
from _review_repo_builder import commit, git, init_repo
from _text_io import bash_blocks, bash_path

_PLUGIN = Path(__file__).resolve().parents[2]
_RELEASE = _PLUGIN / "skills/release"
_GATHER = ".temp/release-gather-main-2000-01-01-a1b2c3d4/gather.md"
_skip_shell_unavailable = pytest.mark.skipif(shutil.which("bash") is None, reason="Release instructions require Bash.")


def _text(relative: str) -> str:
    """Read one shipped release instruction file."""
    return (_RELEASE / relative).read_text(encoding="utf-8")


def _run(script: str, repo: Path, state: Path, *, expected_gather: str = _GATHER) -> subprocess.CompletedProcess[str]:
    """Execute a shipped shell block in ``repo`` with session state kept under ``state``."""
    env = {
        **os.environ,
        "TMPDIR": bash_path(state),
        "CLAUDE_CODE_SESSION_ID": "overlap",
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
        "EXPECTED_GATHER_FILE": expected_gather,
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")]),
    }
    for inherited in ("RANGE", "SKILL_DIR", "GATHER_FILE", "ARGUMENTS"):
        env.pop(inherited, None)
    return subprocess.run(
        [shutil.which("bash"), "-c", render_shell(script, _PLUGIN, "oss")],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )


def _sentinel(state: Path, name: str, value: str) -> None:
    """Write one session sentinel the way the release blocks do."""
    path = state / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value + "\n", encoding="utf-8", newline="\n")


def _released_repo(root: Path) -> tuple[Path, str, str]:
    """Build a repository with tag ``v1`` and one later commit; return it with both commit ids."""
    repo = init_repo(root / "repo")
    base = commit(repo, {"a.txt": "one\n"})
    git(repo, "tag", "v1")
    head = commit(repo, {"a.txt": "two\n"})
    return repo, base, head


def _advance_head(repo: Path, moved: bool) -> None:
    """Advance the temporary repository only for drift scenarios."""
    if moved:
        git(repo, "commit", "--quiet", "--allow-empty", "-m", "later")


@_skip_shell_unavailable
@pytest.mark.parametrize(
    "mode",
    [
        pytest.param("audit", id="audit"),
        pytest.param("prepare", id="prepare"),
    ],
)
def test_setup_pins_range_to_commit_ids(tmp_path: Path, mode: str) -> None:
    """The range every parallel reader shares names commits, so a moved branch or tag cannot split them."""
    repo, base, head = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/LAST_TAG", "v1")
    _sentinel(state, "release-rest-overlap", "v1.3.0")
    _sentinel(state, "release-range-overlap", "")

    completed = _run(bash_blocks(_text(f"modes/{mode}.md"))[0], repo, state)

    assert completed.returncode == 0, completed.stderr
    assert (state / "release-range-overlap").read_text(encoding="utf-8") == f"{base}..{head}\n"


@_skip_shell_unavailable
@pytest.mark.parametrize(
    "last_tag",
    [
        pytest.param("", id="no-base"),
        pytest.param("v9", id="unknown-tag"),
    ],
)
def test_audit_setup_stops_without_resolvable_range(tmp_path: Path, last_tag: str) -> None:
    """An audit with no resolvable base stops before any agent could review an arbitrary range."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/LAST_TAG", last_tag)

    completed = _run(bash_blocks(_text("modes/audit.md"))[0], repo, state)

    assert (completed.returncode, "BLOCKED" in completed.stderr) == (1, True), completed.stderr


_HEAD_WARNING = "HEAD is not the audited commit"
# audit finds its drift block by the helper it calls; the warning text now lives in that helper
_AUDIT_DRIFT_BLOCK = "release_head_drift.py"


def _block(relative: str, marker: str) -> str:
    """Return the one shell block of a release instruction file that contains ``marker``."""
    return next(block for block in bash_blocks(_text(relative)) if marker in block)


def _prepare_gathered_state(tmp_path: Path, gathered: bool, breaking: str = "2") -> tuple[Path, Path, str]:
    """Build a repository plus the session state ``prepare`` finds after its readiness audit gathered."""
    repo, base, head = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH", "main")
    _sentinel(state, "release-setup-overlap/DATE", "2000-01-01")
    _sentinel(state, "release-range-overlap", f"{base}..{head}")
    _sentinel(state, "release-gather-file-overlap", _GATHER)
    _sentinel(state, "release-envelope-overlap", json.dumps({"status": "done", "file": _GATHER}))
    _sentinel(state, "release-gather-breaking-overlap", breaking)
    _sentinel(state, "release-waived-overlap", "ledger")
    _sentinel(state, "release-unconfirmed-overlap", "0")
    (repo / "ledger").write_text("", encoding="utf-8")
    (repo / _GATHER).parent.mkdir(parents=True)
    if gathered:
        (repo / _GATHER).write_text("gathered\n", encoding="utf-8")
    return repo, state, head


def _head_warnings(stdout: str) -> list[str]:
    """Return the moved-HEAD warning lines a block printed."""
    return [line for line in stdout.splitlines() if _HEAD_WARNING in line]


def _reuse(stdout: str) -> str:
    """Return the ``GATHER_REUSE`` value the ``prepare`` reuse check printed."""
    return next(line for line in stdout.splitlines() if line.startswith("GATHER_REUSE="))


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("head_moved", "gathered", "breaking", "reuse"),
    [
        pytest.param(False, True, "2", 1, id="same-head"),
        pytest.param(True, True, "2", 1, id="head-moved-keeps-audited-range"),
        pytest.param(False, False, "2", 0, id="no-gather-file"),
        pytest.param(False, True, "", 0, id="no-validated-breaking-count"),
    ],
)
def test_prepare_reuses_pinned_gather_evidence(
    tmp_path: Path, head_moved: bool, gathered: bool, breaking: str, reuse: int
) -> None:
    """``prepare`` regathers only for missing evidence; a moved HEAD keeps the audited range and prints a warning."""
    repo, state, head = _prepare_gathered_state(tmp_path, gathered, breaking)
    _advance_head(repo, head_moved)

    completed = _run(_block("modes/prepare.md", "GATHER_REUSE=1"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert _reuse(completed.stdout).startswith(f"GATHER_REUSE={reuse} "), completed.stdout
    warnings = _head_warnings(completed.stdout)
    assert len(warnings) == int(head_moved), completed.stdout
    assert all(head in line and "has 1 commit(s) not audited" in line for line in warnings), warnings
    assert (state / "release-range-overlap").read_text(encoding="utf-8").endswith(f"..{head}\n")


@_skip_shell_unavailable
def test_prepare_reuse_reads_breaking_count_from_gather_validation(tmp_path: Path) -> None:
    """The reused gather keeps its validated breaking-change count, which gates the migration guide."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)

    completed = _run(_block("modes/prepare.md", "GATHER_REUSE=1"), repo, state)

    assert _reuse(completed.stdout).endswith(" BREAKING=2"), completed.stdout


@_skip_shell_unavailable
@pytest.mark.skipif(shutil.which("jq") is None, reason="Gather envelope validation parses the envelope with jq.")
def test_validated_gather_hands_prepare_breaking_count(tmp_path: Path) -> None:
    """The gather the readiness audit validated is what ``prepare`` reuses, with the envelope's breaking count."""
    repo, base, head = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH", "main")
    _sentinel(state, "release-setup-overlap/DATE", "2000-01-01")
    _sentinel(state, "release-range-overlap", f"{base}..{head}")
    created = _run(_block("modes/delegation.md", "WAIVED_FILE=$(mktemp"), repo, state)
    assert created.returncode == 0, created.stderr
    gather = (state / "release-gather-file-overlap").read_text(encoding="utf-8").strip()
    (repo / gather).write_text("gathered\n", encoding="utf-8")
    envelope = {"status": "done", "file": gather, "breaking": 3, "unconfirmed": 0, "unconfirmed_breaking": 0}
    _sentinel(state, "release-envelope-overlap", json.dumps(envelope))
    envelope_check = _run(_block("modes/delegation.md", "jq -er"), repo, state, expected_gather=gather)
    assert envelope_check.returncode == 0, envelope_check.stderr
    ledger_check = _run(_block("modes/delegation.md", "LEDGER_BREAKING="), repo, state)
    assert ledger_check.returncode == 0, ledger_check.stderr

    completed = _run(_block("modes/prepare.md", "GATHER_REUSE=1"), repo, state, expected_gather=gather)

    assert completed.returncode == 0, completed.stderr
    assert _reuse(completed.stdout) == f"GATHER_REUSE=1 GATHER_FILE={gather} BREAKING=3", completed.stdout


@_skip_shell_unavailable
def test_prepare_never_reuses_gather_file_another_invocation_wrote(tmp_path: Path) -> None:
    """A same-branch, same-day gather file from another session is not this run's evidence, so ``prepare`` regathers."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=False)
    (repo / ".temp/release-gather-main-2000-01-01.md").write_text("another session\n", encoding="utf-8")

    completed = _run(_block("modes/prepare.md", "GATHER_REUSE=1"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert _reuse(completed.stdout).startswith("GATHER_REUSE=0 "), completed.stdout


@_skip_shell_unavailable
def test_prepare_gather_reuse_rejects_replaced_session_pointer(tmp_path: Path) -> None:
    """The active session's sentinel cannot substitute another invocation's report at reuse time."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)
    other_gather = ".temp/previous-run/gather.md"
    (repo / other_gather).parent.mkdir()
    (repo / other_gather).write_text("previous gather\n", encoding="utf-8")
    _sentinel(state, "release-gather-file-overlap", other_gather)
    block = _block("modes/prepare.md", "GATHER_REUSE=1")

    completed = _run(block, repo, state)

    assert completed.returncode == 0, completed.stderr
    assert _reuse(completed.stdout).startswith("GATHER_REUSE=0 "), completed.stdout


@_skip_shell_unavailable
def test_prepare_final_head_check_names_checkout_writes(tmp_path: Path) -> None:
    """On a moved HEAD ``prepare`` continues and its warning names the artifacts that can include unaudited commits."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)
    block = _block("modes/prepare.md", "GATHER_REUSE=1")
    initial = _run(block, repo, state)
    assert initial.returncode == 0, initial.stderr
    assert not _head_warnings(initial.stdout)

    _advance_head(repo, True)
    completed = _run(block, repo, state)

    assert completed.returncode == 0, completed.stderr
    (warning,) = _head_warnings(completed.stdout)
    assert "checkout" in warning, warning
    assert all(step in warning for step in ("changelog", "migration", "highlights", "demo")), warning


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("relative", "marker"),
    [
        pytest.param("modes/audit.md", _AUDIT_DRIFT_BLOCK, id="audit-join"),
        pytest.param("modes/prepare.md", "GATHER_REUSE=1", id="prepare-reuse"),
    ],
)
def test_pinned_head_check_warns_when_pinned_range_is_missing(tmp_path: Path, relative: str, marker: str) -> None:
    """A lost range sentinel prints a warning instead of passing the moved-HEAD check silently."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", "")

    completed = _run(_block(relative, marker), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert any("pinned range missing" in line for line in completed.stdout.splitlines()), completed.stdout


@_skip_shell_unavailable
def test_prepare_reuse_survives_failed_drift_helper(tmp_path: Path) -> None:
    """A drift helper that fails prints a warning but never hides the reuse verdict the later steps read."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)
    stub = 'python() { case "$*" in *release_head_drift.py*) return 3 ;; *) command python "$@" ;; esac; }\n'

    completed = _run(stub + _block("modes/prepare.md", "GATHER_REUSE=1"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert "⚠ HEAD drift check failed — HEAD not compared with the audited commit" in completed.stdout.splitlines()
    assert _reuse(completed.stdout) == f"GATHER_REUSE=1 GATHER_FILE={_GATHER} BREAKING=2"


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("relative", "marker"),
    [
        pytest.param("modes/delegation.md", "WAIVED_FILE=$(mktemp", id="delegated"),
        pytest.param("modes/delegation-strategy.md", "WAIVED_FILE=$(mktemp", id="inline"),
    ],
)
def test_gather_files_are_unique_per_invocation(tmp_path: Path, relative: str, marker: str) -> None:
    """Two runs on one branch and day get separate gather directories and a fresh breaking count."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH", "main")
    _sentinel(state, "release-setup-overlap/DATE", "2000-01-01")
    _sentinel(state, "release-gather-breaking-overlap", "5")
    block = _block(relative, marker)

    def create_gather() -> Path:
        """Read the gather path created by one invocation."""
        completed = _run(block, repo, state)
        assert completed.returncode == 0, completed.stderr
        return Path((state / "release-gather-file-overlap").read_text(encoding="utf-8").strip())

    gathers = [create_gather(), create_gather()]
    assert gathers[0] != gathers[1], gathers
    assert all(path.parts[0] == ".temp" and (repo / path.parent).is_dir() for path in gathers), gathers
    assert not any((repo / path).exists() for path in gathers), "the gather agent creates the file with Write"
    assert (state / "release-gather-breaking-overlap").read_text(encoding="utf-8").strip() == ""


@_skip_shell_unavailable
@pytest.mark.skipif(shutil.which("jq") is None, reason="Gather envelope validation requires jq.")
def test_gather_envelope_rejects_previous_invocation_report(tmp_path: Path) -> None:
    """An earlier gather cannot supply a breaking count for the current gather file."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)
    previous = Path(".temp/old-run/gather.md")
    (repo / previous).parent.mkdir()
    (repo / previous).write_text("old evidence\n", encoding="utf-8")
    envelope = {
        "status": "done",
        "file": previous.as_posix(),
        "breaking": 3,
        "unconfirmed": 0,
        "unconfirmed_breaking": 0,
    }
    _sentinel(state, "release-envelope-overlap", json.dumps(envelope))
    block = _block("modes/delegation.md", "release-envelope-${CSID}")

    completed = _run(block, repo, state)

    assert completed.returncode == 1, completed.stderr
    assert "gather delegation failed" in completed.stderr
    assert (state / "release-gather-breaking-overlap").read_text(encoding="utf-8").strip() == "2"


@_skip_shell_unavailable
@pytest.mark.parametrize("registered", [pytest.param(True, id="current-run"), pytest.param(False, id="no-gather")])
def test_changelog_audit_handoffs_use_current_gather_directory(tmp_path: Path, registered: bool) -> None:
    """Changelog-audit and contributors files sit beside this run's gather; a branch-date file never stands in."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH", "main")
    _sentinel(state, "release-setup-overlap/DATE", "2000-01-01")
    _sentinel(state, "release-setup-overlap/SKILL_DIR", bash_path(_RELEASE))
    (repo / _GATHER).parent.mkdir(parents=True)
    (repo / _GATHER).write_text("gathered\n", encoding="utf-8")
    (repo / ".temp/release-gather-main-2000-01-01.md").write_text("another session\n", encoding="utf-8")
    _sentinel(state, "release-gather-file-overlap", _GATHER if registered else "")

    completed = _run(_block("modes/delegation.md", "CHANGELOG_AUDIT_FILE="), repo, state)

    assert (completed.returncode == 0) is registered, completed.stderr
    handoffs = (Path(_GATHER).with_name("changelog-audit.md"), Path(_GATHER).with_name("contributors.md"))
    assert all(path.as_posix() in completed.stdout for path in handoffs) is registered, completed.stdout
    assert not (state / "release-changelog-audit-overlap").exists()
    assert not (state / "release-contributors-overlap").exists()


@_skip_shell_unavailable
@pytest.mark.parametrize("head_moved", [pytest.param(False, id="same-head"), pytest.param(True, id="head-moved")])
def test_audit_final_head_check_warns_after_drift(tmp_path: Path, head_moved: bool) -> None:
    """The join names the audited commit and the unaudited commit count when HEAD moved, without stopping the run."""
    repo, base, head = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{base}..{head}")
    block = _block("modes/audit.md", _AUDIT_DRIFT_BLOCK)
    initial = _run(block, repo, state)
    assert initial.returncode == 0, initial.stderr
    assert not _head_warnings(initial.stdout)

    _advance_head(repo, head_moved)
    completed = _run(block, repo, state)

    assert completed.returncode == 0, completed.stderr
    warnings = _head_warnings(completed.stdout)
    assert len(warnings) == int(head_moved), completed.stdout
    assert all(head in line and "has 1 commit(s) not audited" in line for line in warnings), warnings


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("mode", "marker"),
    [
        pytest.param("audit", _AUDIT_DRIFT_BLOCK, id="audit"),
        pytest.param("prepare", "GATHER_REUSE=1", id="prepare"),
    ],
)
def test_pinned_head_check_reports_rewind(tmp_path: Path, mode: str, marker: str) -> None:
    """A rewind names both commits and the direction without blocking either mode."""
    repo, state, head = _prepare_gathered_state(tmp_path, gathered=True)
    git(repo, "switch", "--quiet", "--detach", "HEAD^")
    current = git(repo, "rev-parse", "HEAD")

    completed = _run(_block(f"modes/{mode}.md", marker), repo, state)

    assert completed.returncode == 0, completed.stderr
    (warning,) = _head_warnings(completed.stdout)
    assert head in warning
    assert current in warning
    assert "is behind" in warning


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("mode", "marker"),
    [pytest.param("audit", _AUDIT_DRIFT_BLOCK, id="audit"), pytest.param("prepare", "GATHER_REUSE=1", id="prepare")],
)
def test_pinned_head_check_reports_both_sides_of_divergence(tmp_path: Path, mode: str, marker: str) -> None:
    """Diverged HEAD reports distinct live and pinned commit counts while continuing."""
    repo, state, pinned = _prepare_gathered_state(tmp_path, gathered=True)
    git(repo, "switch", "--quiet", "--detach", "HEAD^")
    commit(repo, {"current.txt": "one\n"})
    current = commit(repo, {"current.txt": "two\n"})

    completed = _run(_block(f"modes/{mode}.md", marker), repo, state)

    assert completed.returncode == 0, completed.stderr
    (warning,) = _head_warnings(completed.stdout)
    assert pinned in warning
    assert current in warning
    assert "has 2 commit(s) not audited" in warning
    assert "pinned endpoint has 1 commit(s) absent from HEAD" in warning


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("mode", "marker"),
    [pytest.param("audit", _AUDIT_DRIFT_BLOCK, id="audit"), pytest.param("prepare", "GATHER_REUSE=1", id="prepare")],
)
def test_head_warning_identifies_checkout_evidence(tmp_path: Path, mode: str, marker: str) -> None:
    """The drift warning identifies the CVE inputs and changelog schedule as checkout reads."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)
    _advance_head(repo, True)

    completed = _run(_block(f"modes/{mode}.md", marker), repo, state)

    assert completed.returncode == 0, completed.stderr
    (warning,) = _head_warnings(completed.stdout)
    assert "CVE manifests and lockfiles" in warning
    assert "changelog removal schedule" in warning
    assert "read from the checkout" in warning


def test_release_changelog_matches_audit_pinned_and_checkout_reads() -> None:
    """The release entry describes the pinned source reads and distinguishes live audit evidence."""
    lines = (_PLUGIN / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
    start = lines.index("## 0.74.0")
    stop = next(index for index in range(start + 1, len(lines)) if lines[index].startswith("## "))
    correction = next(line for line in lines[start:stop] if "Release notes correction" in line)
    audit = next(line for line in _text("modes/audit.md").splitlines() if line.startswith("**Pinned-head check**"))

    evidence = ("scheduled-symbol definitions", "Codex source reads", "removal schedule")
    assert all(term in correction and term in audit for term in evidence)
    assert "changelog removal schedule" in correction
    assert "only the deprecation marker scan" not in correction


def test_cve_documentation_separates_scan_inputs_from_range_attribution() -> None:
    """The CVE checklist scopes only its dependency-change attribution to the pinned range."""
    lines = _text("templates/audit-checks.md").splitlines()
    scope = lines[lines.index("### Check 6 scope: new versus pre-existing CVEs") :]

    assert any("scans dependency manifests and lockfiles from the checkout" in line for line in scope)
    assert any("pinned range supplies the dependency diff" in line for line in scope)


def test_cve_attribution_gap_blocks_even_with_verified_empty_runtime_set() -> None:
    """Zero scanned packages cannot overrule missing pinned dependency attribution."""
    lines = _text("templates/audit-checks.md").splitlines()
    scope = lines[lines.index("### Check 6 scope: new versus pre-existing CVEs") : lines.index("### Output")]
    clean = next(line for line in scope if line.startswith("- Every bucket zero"))
    no_split = next(line for line in scope if line.startswith("- Line has no"))

    assert "complete range attribution" in clean
    assert "even when the verified runtime set is empty" in no_split
    assert "`⚠ Incomplete`" in no_split
    assert "`BLOCKED`" in no_split
    assert not any("scans an empty set and reads clean" in line for line in scope)


@_skip_shell_unavailable
def test_waiver_write_failure_omits_success(tmp_path: Path) -> None:
    """An existing directory at the output path prevents the write and its success message."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)
    _sentinel(state, "release-prepare-version-overlap", "v2")
    target = repo / "releases/v2/waived-changes.md"
    target.mkdir(parents=True)

    completed = _run(_block("modes/prepare.md", "waived-changes.md"), repo, state)

    assert completed.returncode != 0
    assert "wrote" not in completed.stdout
    assert target.is_dir()


@_skip_shell_unavailable
def test_waiver_append_reads_staged_record_as_data(tmp_path: Path) -> None:
    """A fresh shell appends the exact claim without expanding shell text in it."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)
    ledger = repo / ".temp/ledger"
    ledger.write_text("REMOVED: prior claim\n", encoding="utf-8", newline="\n")
    _sentinel(state, "release-waived-overlap", ".temp/ledger")
    record = 'POST_MERGE_REMOVE: `$HOME` and "$(touch marker)" — struck from DRAFT.md'
    staged = ledger.with_suffix(".rec")
    staged.write_text(record, encoding="utf-8")

    completed = _run(_block("modes/classify-truth-check.md", "/append_ledger.py"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert ledger.read_text(encoding="utf-8") == f"REMOVED: prior claim\n{record}\n"
    assert not staged.exists()
    assert not (repo / "marker").exists()


@pytest.mark.parametrize(
    ("mode", "terminal_path"),
    [
        pytest.param("prepare", "after the last artifact write", id="prepare-success"),
        pytest.param("prepare", "any early stop", id="prepare-stop"),
        pytest.param("prepare", "leftover gate", id="leftovers"),
        pytest.param("prepare", "demo Abort", id="demo-abort"),
        pytest.param("audit", "after writing the report", id="audit-success"),
        pytest.param("audit", "any early stop", id="audit-stop"),
    ],
)
def test_release_final_reply_rechecks_pinned_head(mode: str, terminal_path: str) -> None:
    """Each terminal path routes through a last comparison and preserves earlier warnings."""
    lines = _text(f"modes/{mode}.md").splitlines()
    completion = next((line for line in lines if line.startswith("**Final HEAD check**")), "")

    assert terminal_path in completion
    assert "Pinned-head check" in completion
    assert "earlier warnings" in completion


@_skip_shell_unavailable
def test_deprecation_scan_reads_pinned_end_commit(tmp_path: Path) -> None:
    """A removal marker present at the audited commit is found even after a later commit dropped it from HEAD."""
    repo = init_repo(tmp_path / "repo")
    base = commit(repo, {"CHANGELOG.md": "# Changelog\n"})
    end = commit(repo, {"legacy.py": '@deprecated(remove_in="2.0")\ndef old():\n    pass\n'})
    git(repo, "rm", "--quiet", "legacy.py")
    git(repo, "commit", "--quiet", "-m", "drop legacy")
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{base}..{end}")

    completed = _run(_block("modes/audit.md", "--discover"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert any("legacy.py" in line and "remove_in=" in line for line in completed.stdout.splitlines()), completed.stdout


@_skip_shell_unavailable
def test_deprecation_scan_discovers_spaced_keyword_on_async_definition(tmp_path: Path) -> None:
    """The scan identifies the overdue async symbol even when spaces surround the keyword's equals sign."""
    repo = init_repo(tmp_path / "repo")
    base = commit(repo, {"CHANGELOG.md": "# Changelog\n"})
    end = commit(repo, {"legacy.py": '@deprecated(remove_in = "2.0")\nasync def old():\n    pass\n'})
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{base}..{end}")
    _sentinel(state, "release-setup-overlap/REPO_ROOT", bash_path(repo))
    _sentinel(state, "release-audit-symbol-overlap", "old")

    scan = _run(_block("modes/audit.md", "Source A: pyDeprecate"), repo, state)
    lookup = _run(_block("modes/audit.md", "--symbol="), repo, state)

    assert scan.returncode == lookup.returncode == 0, (scan.stderr, lookup.stderr)
    assert 'scheduled-removal-scan: candidate "legacy.py:1" old remove_in="2.0"' in scan.stdout.splitlines()
    assert lookup.stdout.splitlines() == ["scheduled-removal: present ('legacy.py:2')"]


@_skip_shell_unavailable
def test_deprecation_scan_reports_marker_locations_and_declaration_names(tmp_path: Path) -> None:
    """Report each keyword in pinned source, including nested calls and unnamed expressions."""
    repo = init_repo(tmp_path / "repo")
    pinned = commit(
        repo,
        {
            "api.py": (
                '@deprecated(remove_in = "2.0")\n'
                "def spaced(): pass\n"
                'wrapped = deprecated(remove_in="2.0")(spaced)\n'
                'deprecated(remove_in="2.1")(spaced)\n'
                "def factory():\n"
                '    @deprecated(remove_in="2.2")\n'
                "    def inner(): pass\n"
                "    return inner\n"
                "class Box:\n"
                '    value = property(deprecated(remove_in="2.3")(spaced))\n'
                'use(deprecated(remove_in="2.4"), deprecated(remove_in="2.4"))\n'
                'registry = {"value": deprecated(remove_in="2.5")(spaced)}\n'
                '@register(deprecated(remove_in="2.6")(spaced))\n'
                "def registered(): pass\n"
            )
        },
    )
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{pinned}..{pinned}")

    completed = _run(_block("modes/audit.md", "--discover"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        'scheduled-removal-scan: candidate "api.py:1" spaced remove_in="2.0"',
        'scheduled-removal-scan: candidate "api.py:3" wrapped remove_in="2.0"',
        'scheduled-removal-scan: candidate "api.py:4" remove_in="2.1"',
        'scheduled-removal-scan: candidate "api.py:6" inner remove_in="2.2"',
        'scheduled-removal-scan: candidate "api.py:10" value remove_in="2.3"',
        'scheduled-removal-scan: candidate "api.py:11" remove_in="2.4"',
        'scheduled-removal-scan: candidate "api.py:11" remove_in="2.4"',
        'scheduled-removal-scan: candidate "api.py:12" remove_in="2.5"',
        'scheduled-removal-scan: candidate "api.py:13" remove_in="2.6"',
    ]


@_skip_shell_unavailable
def test_deprecation_scan_keeps_unresolved_versions_as_candidates(tmp_path: Path) -> None:
    """Keep dynamic and empty removal versions available for pinned source review."""
    repo = init_repo(tmp_path / "repo")
    pinned = commit(
        repo,
        {
            "api.py": (
                "@deprecated(remove_in=VERSION)\n"
                "def named_constant(): pass\n"
                "deprecated(remove_in=None)(named_constant)\n"
                'alias = deprecated(remove_in="")(named_constant)\n'
            )
        },
    )
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{pinned}..{pinned}")

    completed = _run(_block("modes/audit.md", "--discover"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        'scheduled-removal-scan: candidate "api.py:1" named_constant remove_in=unresolved',
        'scheduled-removal-scan: candidate "api.py:3" remove_in=unresolved',
        'scheduled-removal-scan: candidate "api.py:4" alias remove_in=unresolved',
    ]


@_skip_shell_unavailable
def test_deprecation_scan_marks_unparsable_keyword_inconclusive(tmp_path: Path) -> None:
    """A pinned blob that could contain a removal marker keeps discovery incomplete."""
    repo = init_repo(tmp_path / "repo")
    base = commit(repo, {"CHANGELOG.md": "# Changelog\n"})
    end = commit(
        repo,
        {
            "legacy.py": '@deprecated(remove_in = "2.0"\n',
            "dynamic.py": "@deprecated(remove_in=NEXT_MAJOR)\ndef old(): pass\n",
            "unrelated.py": "x =\n",
        },
    )
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{base}..{end}")

    completed = _run(_block("modes/audit.md", "Source A: pyDeprecate"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        'scheduled-removal-scan: candidate "dynamic.py:1" old remove_in=unresolved',
        "scheduled-removal-scan: inconclusive (could not parse 'legacy.py': SyntaxError)",
    ]


@_skip_shell_unavailable
def test_deprecation_scan_distinguishes_keywords_from_text(tmp_path: Path) -> None:
    """Discover multiline keyword arguments and skip comments and string lookalikes."""
    repo = init_repo(tmp_path / "repo")
    base = commit(repo, {"CHANGELOG.md": "# Changelog\n"})
    (repo / "legacy.py").write_bytes(
        b"# coding: latin-1\n"
        b"# @deprecated(remove_in='1.0')\n"
        b'text = "remove_in=1.0 \xe9"\n'
        b'@tool.deprecated_class(\n    remove_in\n    = ("2." "4"),\n)\n'
        b"class Legacy: pass\n"
        b"old = deprecated_instance(new, remove_in = '3.0')\n"
    )
    end = commit(repo, {})
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{base}..{end}")
    _sentinel(state, "release-audit-symbol-overlap", "old")

    scan = _run(_block("modes/audit.md", "--discover"), repo, state)
    lookup = _run(_block("modes/audit.md", "--symbol="), repo, state)

    assert scan.returncode == lookup.returncode == 0, (scan.stderr, lookup.stderr)
    assert scan.stdout.splitlines() == [
        'scheduled-removal-scan: candidate "legacy.py:5" Legacy remove_in="2.4"',
        'scheduled-removal-scan: candidate "legacy.py:9" old remove_in="3.0"',
    ]
    assert lookup.stdout.splitlines() == ["scheduled-removal: present ('legacy.py:9')"]


@_skip_shell_unavailable
def test_deprecation_comparison_reads_candidate_version_from_session(tmp_path: Path) -> None:
    """The unchanged comparison fence can consume successive candidate versions via session state."""
    state = tmp_path / "state"
    _sentinel(state, "release-audit-target-overlap", "2.5")
    _sentinel(state, "release-audit-removal-version-overlap", "2.4")
    block = _block("modes/audit.md", "compare_removal_version.py")

    overdue = _run(block, tmp_path, state)
    _sentinel(state, "release-audit-removal-version-overlap", "3.0")
    future = _run(block, tmp_path, state)

    assert (overdue.returncode, overdue.stdout.strip()) == (0, "OVERDUE")
    assert (future.returncode, future.stdout.strip()) == (0, "FUTURE")


@_skip_shell_unavailable
def test_deprecation_scan_reloads_repository_root_in_fresh_shell(tmp_path: Path) -> None:
    """The scan reads the release repository from its saved root, whatever directory the fresh shell starts in."""
    repo = init_repo(tmp_path / "repo")
    base = commit(repo, {"CHANGELOG.md": "# Changelog\n"})
    end = commit(repo, {"legacy.py": '@deprecated(remove_in="2.0")\ndef old():\n    pass\n'})
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{base}..{end}")
    _sentinel(state, "release-setup-overlap/REPO_ROOT", bash_path(repo))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    completed = _run(_block("modes/audit.md", "--discover"), elsewhere, state)

    assert any("legacy.py" in line and "remove_in=" in line for line in completed.stdout.splitlines()), completed.stdout


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("source", "symbol", "status"),
    [
        pytest.param("async def old():\n    pass\n", "old", "present", id="module-async"),
        pytest.param("class Legacy:\n  async def old(self):\n    pass\n", "old", "present", id="two-space-async"),
        pytest.param(
            "class Outer:\n    class Inner:\n        def old(self): pass\n", "old", "present", id="nested-class"
        ),
        pytest.param(
            "if True:\n    try:\n        with ctx:\n            class old: pass\n    except Exception: pass\n",
            "old",
            "present",
            id="compound-statements",
        ),
        pytest.param("def outer():\n    def old(): pass\n", "old", "absent", id="function-local"),
        pytest.param("def old_api(): pass\n", "old", "absent", id="prefix-only"),
        pytest.param("def old(:\n", "old", "inconclusive", id="syntax-error"),
        pytest.param(
            b"# -*- coding: raw_unicode_escape -*-\ndef \\u006fld_api(): pass\n",
            "old_api",
            "present",
            id="raw-unicode-escape-definition",
        ),
        pytest.param(
            b"# -*- coding: utf-7 -*-\ndef +AG8-ld_api(): pass\n", "old_api", "present", id="utf-7-definition"
        ),
        pytest.param(
            b"# -*- coding: utf-7 -*-\ndef +AG8-ld_api(:\n", "old_api", "inconclusive", id="utf-7-syntax-error"
        ),
        pytest.param(b"# coding: unknown-codec\npass\n", "old", "inconclusive", id="unknown-source-encoding"),
        pytest.param(b"# coding: utf-7\n# +x-\npass\n", "old", "inconclusive", id="undecodable-source"),
        pytest.param(None, "old", "inconclusive", id="git-error"),
    ],
)
def test_scheduled_removal_lookup_reports_pinned_status(
    tmp_path: Path, source: str | bytes | None, symbol: str, status: str
) -> None:
    """The shipped fence distinguishes pinned definitions, absent symbols and lookup errors."""
    repo = init_repo(tmp_path / "repo")
    relative = "subdir/legacy name.py"
    target = repo / relative
    target.parent.mkdir()
    target.write_bytes(source if isinstance(source, bytes) else (source or "pass\n").encode("utf-8"))
    pinned = commit(repo, {})
    head = commit(repo, {relative: None})
    state = tmp_path / "state"
    end = "f" * len(pinned) if source is None else pinned
    _sentinel(state, "release-range-overlap", f"{head}..{end}")
    _sentinel(state, "release-setup-overlap/REPO_ROOT", bash_path(repo))
    _sentinel(state, "release-audit-symbol-overlap", symbol)

    block = _block("modes/audit.md", "--symbol=")
    completed = _run(block, tmp_path, state)

    assert completed.returncode == 0, completed.stderr
    assert [line.partition(" (")[0] for line in completed.stdout.splitlines()] == [f"scheduled-removal: {status}"]


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("files", "status"),
    [
        pytest.param({"broken.py": "def other(:\n", "legacy.py": "x = 1\n"}, "absent", id="unrelated-unparsable-file"),
        pytest.param(
            {"latin.py": b"# -*- coding: latin-1 -*-\nname = '\xe9'\ndef old(): pass\n"},
            "present",
            id="declared-encoding",
        ),
    ],
)
def test_scheduled_removal_lookup_uses_source_encoding_and_ignores_unrelated_parse_errors(
    tmp_path: Path, files: dict[str, str | bytes], status: str
) -> None:
    """Use declared source encodings and keep a definite result around unrelated syntax errors."""
    repo = init_repo(tmp_path / "repo")
    for name, content in files.items():
        if isinstance(content, bytes):
            (repo / name).write_bytes(content)
    pinned = commit(repo, {name: text for name, text in files.items() if isinstance(text, str)})
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{pinned}..{pinned}")
    _sentinel(state, "release-setup-overlap/REPO_ROOT", bash_path(repo))
    _sentinel(state, "release-audit-symbol-overlap", "old")

    completed = _run(_block("modes/audit.md", "--symbol="), tmp_path, state)

    assert completed.returncode == 0, completed.stderr
    assert [line.partition(" (")[0] for line in completed.stdout.splitlines()] == [f"scheduled-removal: {status}"]


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("files", "symbol", "expected"),
    [
        pytest.param(
            {"vendor.py": 'old = config(remove_in="99.0")\n', "pkg/__init__.py": "pass\n"},
            "pkg.old",
            "absent",
            id="unrelated-module-assignment",
        ),
        pytest.param(
            {"pkg.py": "class Elsewhere:\n    def old(self): pass\n"},
            "pkg.old",
            "absent",
            id="unrelated-class-method",
        ),
        pytest.param(
            {"src/pkg/__init__.py": "class API:\n    def old(self): pass\n"},
            "pkg.API.old",
            "present ('src/pkg/__init__.py:2')",
            id="src-package-class-method",
        ),
        pytest.param(
            {"pkg/__init__.py": "from .impl import old\n", "pkg/impl.py": "def old(): pass\n"},
            "pkg.old",
            "present ('pkg/__init__.py:1')",
            id="relative-reexport",
        ),
        pytest.param(
            {
                "src/pkg/__init__.py": "from pkg.compat import renamed as old\n",
                "src/pkg/compat.py": "from .impl import original as renamed\n",
                "src/pkg/impl.py": "async def original(): pass\n",
            },
            "pkg.old",
            "present ('src/pkg/__init__.py:1')",
            id="src-absolute-and-relative-alias-chain",
        ),
        pytest.param(
            {"pkg/__init__.py": "from .impl import *\n", "pkg/impl.py": "def old(): pass\n"},
            "pkg.old",
            "inconclusive (could not resolve re-export at 'pkg/__init__.py:1')",
            id="star-reexport",
        ),
        pytest.param(
            {"pkg/__init__.py": "from .missing import old\n", "unrelated.py": "def old(): pass\n"},
            "pkg.old",
            "inconclusive (could not resolve re-export at 'pkg/__init__.py:1')",
            id="missing-reexport-target-with-unrelated-definition",
        ),
        pytest.param(
            {
                "src/pkg/__init__.py": "from .impl import old\n",
                "src/pkg/impl.py": "pass\n",
                "pkg/impl.py": "def old(): pass\n",
            },
            "pkg.old",
            "inconclusive (could not resolve re-export at 'src/pkg/__init__.py:1')",
            id="relative-reexport-stays-in-source-layout",
        ),
        pytest.param(
            {"pkg.py": "old = getattr(implementation, 'old')\n"},
            "pkg.old",
            "inconclusive (could not resolve re-export at 'pkg.py:1')",
            id="dynamic-binding",
        ),
        pytest.param(
            {"pkg/__init__.py": "from .impl import old\n", "pkg/impl.py": "from pkg import old\n"},
            "pkg.old",
            "inconclusive (could not resolve re-export at 'pkg/__init__.py:1')",
            id="circular-reexport",
        ),
        pytest.param(
            {"src/__init__.py": "def old(): pass\n"},
            "src.old",
            "present ('src/__init__.py:1')",
            id="src-is-package",
        ),
        pytest.param(
            {"src/__init__.py": "", "src/pkg.py": "def old(): pass\n"},
            "pkg.old",
            "absent",
            id="src-package-cannot-stand-in-for-root-module",
        ),
        pytest.param(
            {"pkg.py": "old = deprecated_instance(new, remove_in='2.0')\n"},
            "pkg.old",
            "present ('pkg.py:1')",
            id="deprecated-instance-binding",
        ),
        pytest.param(
            {"vendor.py": 'old = config(remove_in="99.0")\n'},
            "old",
            "absent",
            id="unrelated-marker-call",
        ),
    ],
)
def test_scheduled_removal_lookup_preserves_api_identity(
    tmp_path: Path, files: dict[str, str], symbol: str, expected: str
) -> None:
    """Only a binding of the requested module and class can establish API presence."""
    repo = init_repo(tmp_path / "repo")
    pinned = commit(repo, files)
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{pinned}..{pinned}")
    _sentinel(state, "release-setup-overlap/REPO_ROOT", bash_path(repo))
    _sentinel(state, "release-audit-symbol-overlap", symbol)

    completed = _run(_block("modes/audit.md", "--symbol="), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [f"scheduled-removal: {expected}"]


@_skip_shell_unavailable
@pytest.mark.parametrize("broken", ["a.py", "z.py"])
def test_unparsable_removal_candidate_takes_precedence_and_retains_definition(tmp_path: Path, broken: str) -> None:
    """An unparsable candidate keeps the lookup inconclusive on either side of the known definition."""
    repo = init_repo(tmp_path / "repo")
    pinned = commit(repo, {broken: "def old(:\n", "legacy.py": "\ndef old(): pass\n"})
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{pinned}..{pinned}")
    _sentinel(state, "release-setup-overlap/REPO_ROOT", bash_path(repo))
    _sentinel(state, "release-audit-symbol-overlap", "old")

    completed = _run(_block("modes/audit.md", "--symbol="), tmp_path, state)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith("scheduled-removal: inconclusive (")
    assert f"could not parse '{broken}'" in completed.stdout
    assert "legacy.py:2" in completed.stdout


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("relative", "fence", "marker"),
    [
        pytest.param("SKILL.md", "already-published release", "Mode: audit", id="published-release"),
        pytest.param("modes/audit.md", "GH_AUTH=0\n", "GH_AUTH=not-applicable", id="auth-preflight"),
    ],
)
def test_audit_preflight_bypasses_gh_without_remotes(tmp_path: Path, relative: str, fence: str, marker: str) -> None:
    """The audit can start for a target version without consulting GitHub when Git has no remotes."""
    repo = init_repo(tmp_path / "repo")
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/SKILL_DIR", bash_path(_RELEASE))
    _sentinel(state, "release-rest-overlap", "v1.2.0")
    block = 'gh() { : > "$TMPDIR/gh-called"; return 0; }\n' + _block(relative, fence)

    completed = _run(block, repo, state)

    assert completed.returncode == 0, completed.stderr
    assert marker in completed.stdout
    assert not (state / "gh-called").exists()


#: First line of the moved Codex procedure; printed only when the preflight block renders ``modes/audit-codex.md``.
_CODEX_PROCEDURE = "Runner result:"


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("bridge", "remote", "gh_status", "expected_auth", "rendered"),
    [
        pytest.param("absent", False, 0, "not-applicable", False, id="no-bridge"),
        pytest.param("available", False, 0, "not-applicable", True, id="bridge-without-remote"),
        pytest.param("available", True, 0, "1", True, id="bridge-with-gh-auth"),
        pytest.param("available", True, 1, "0", False, id="bridge-without-gh-auth"),
    ],
)
def test_codex_procedure_renders_only_when_pass_can_run(
    tmp_path: Path, bridge: str, remote: bool, gh_status: int, expected_auth: str, rendered: bool
) -> None:
    """The preflight block prints the Codex procedure only for an available bridge with usable GitHub state."""
    repo = init_repo(tmp_path / "repo")
    if remote:
        git(repo, "remote", "add", "origin", "https://example.invalid/repo.git")
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/SKILL_DIR", bash_path(_RELEASE))
    stubs = (
        f'python() {{ case "$*" in *check_bridge.py*) echo {bridge} ;; *) command python "$@" ;; esac; }}\n'
        f"gh() {{ return {gh_status}; }}\n"
    )

    completed = _run(stubs + _block("modes/audit.md", "GH_AUTH=0\n"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert f"GH_AUTH={expected_auth} CODEX_AVAILABLE={int(bridge == 'available')}" in completed.stdout.splitlines()
    assert (_CODEX_PROCEDURE in completed.stdout) is rendered, completed.stdout


def test_audit_mode_file_holds_no_codex_procedure() -> None:
    """The always-loaded audit file keeps only the preflight and a pointer, never the runner or its result handling."""
    lines = _text("modes/audit.md").splitlines()

    assert not any(line.startswith(("Agent(subagent_type=", _CODEX_PROCEDURE)) for line in lines)
    assert any(line == "> loads: modes/audit-codex.md" for line in lines)
    assert any(line.startswith(_CODEX_PROCEDURE) for line in _text("modes/audit-codex.md").splitlines())


@_skip_shell_unavailable
def test_unreadable_end_commit_marks_removal_scan_inconclusive(tmp_path: Path) -> None:
    """A Git error while listing scheduled removals never reads as an empty list."""
    repo = init_repo(tmp_path / "repo")
    head = commit(repo, {"legacy.py": "x = 1\n"})
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{head}..invalid-audit-ref")
    _sentinel(state, "release-setup-overlap/REPO_ROOT", bash_path(repo))

    completed = _run(_block("modes/audit.md", "Source A: pyDeprecate"), repo, state)

    assert any(line.startswith("scheduled-removal-scan: inconclusive") for line in completed.stdout.splitlines()), (
        completed.stdout,
        completed.stderr,
    )


@_skip_shell_unavailable
def test_missing_pinned_range_keeps_deprecation_scan_inconclusive(tmp_path: Path) -> None:
    """The scan keeps changelog evidence when the pinned Python source cannot be identified."""
    repo = init_repo(tmp_path / "repo")
    legacy = '@deprecated(remove_in="2.0")\ndef old():\n    pass\n'
    commit(repo, {"CHANGELOG.md": "# Changelog\n\n- Deprecated: old\n", "legacy.py": legacy})
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", "")

    completed = _run(_block("modes/audit.md", "--discover"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert "scheduled-removal-scan: inconclusive (pinned end commit missing)" in completed.stdout
    assert "legacy.py" not in completed.stdout
    assert "Deprecated: old" in completed.stdout


@_skip_shell_unavailable
def test_failed_pr_lookup_retains_local_review_without_clean_result(tmp_path: Path) -> None:
    """A failed PR lookup leaves the branch report visible and marks upstream evidence incomplete."""
    repo = init_repo(tmp_path / "repo")
    git(repo, "remote", "add", "mirror", str(tmp_path / "mirror"))
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH_REF", "release-branch")
    report = repo / ".reports" / "review" / "branch" / "review-report.md"
    report.parent.mkdir(parents=True)
    report.write_text("Branch: release-branch\nOutcome: APPROVE\n", encoding="utf-8")
    block = "gh() { return 1; }\n" + _block("modes/audit.md", "PR_NUM=")

    completed = _run(block, repo, state)

    assert completed.returncode == 0, completed.stderr
    assert "upstream-review: incomplete (PR lookup failed or returned no PR identity)" in completed.stdout
    assert "REVIEW_FILE=.reports/review/branch/review-report.md" in completed.stdout
    assert "REVIEW_OUTCOME=APPROVE" in completed.stdout.splitlines()


@_skip_shell_unavailable
def test_upstream_review_keeps_pr_number_scoped_to_github_repository(tmp_path: Path) -> None:
    """Same-number PRs in another repository cannot displace the requested verdict."""
    repo = init_repo(tmp_path / "repo")
    git(repo, "remote", "add", "origin", "https://github.com/acme/widget.git")
    path = repo / ".reports/review"
    requested = path / "requested/review-report.md"
    requested.parent.mkdir(parents=True)
    requested.write_text("PR: #7\nLink: https://github.com/acme/widget/pull/7\nOutcome: REJECT\n", encoding="utf-8")
    foreign = path / "foreign/review-report.md"
    foreign.parent.mkdir()
    foreign.write_text("PR: #7\nLink: https://github.com/fork/widget/pull/7\nOutcome: APPROVE\n", encoding="utf-8")
    os.utime(requested, ns=(1_000_000_000, 1_000_000_000))
    gh = "gh() { printf '%s\\n' https://github.com/acme/widget/pull/7; }\n"

    completed = _run(gh + _block("modes/audit.md", "PR_NUM="), repo, tmp_path)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        "REVIEW_FILE=.reports/review/requested/review-report.md",
        "REVIEW_OUTCOME=REJECT",
    ]


@pytest.mark.parametrize(
    "pr_header", [pytest.param(b"PR: #7\r\n", id="number-and-link"), pytest.param(b"", id="link-only")]
)
def test_upstream_review_keeps_pr_verdict_after_branch_rename(tmp_path: Path, pr_header: bytes) -> None:
    """The exact PR identity survives a stale branch header and outranks a newer legacy report."""
    reports = tmp_path / ".reports/review"
    canonical = reports / "requested/review-report.md"
    canonical.parent.mkdir(parents=True)
    canonical.write_bytes(
        pr_header + b"Link: https://github.com/acme/widget/pull/7\r\nBranch: old-name\r\nOutcome: REJECT\r\n"
    )
    os.utime(canonical, ns=(1_000_000_000, 1_000_000_000))
    legacy = reports / "legacy/review-report.md"
    legacy.parent.mkdir()
    legacy.write_text("Outcome: APPROVE\n\nAnother PR mentions new-name in its notes.\n", encoding="utf-8")

    completed = subprocess.run(
        [
            sys.executable,
            str(_PLUGIN / "bin/check_scheduled_removal.py"),
            "--repo-root",
            str(tmp_path),
            "--upstream-review",
            "--branch=new-name",
            "--pr=7",
            "--pr-url=https://github.com/acme/widget/pull/7",
        ],
        capture_output=True,
        timeout=60,
        check=True,
    )

    assert completed.stdout.decode("utf-8").splitlines() == [
        "REVIEW_FILE=.reports/review/requested/review-report.md",
        "REVIEW_OUTCOME=REJECT",
    ]


def _upstream_review(repo: Path) -> list[str]:
    """Return the reader's output lines for the one review report under ``repo``."""
    completed = subprocess.run(
        [
            sys.executable,
            str(_PLUGIN / "bin/check_scheduled_removal.py"),
            "--repo-root",
            str(repo),
            "--upstream-review",
            "--branch=feature",
        ],
        capture_output=True,
        timeout=60,
        check=True,
    )
    return completed.stdout.decode("utf-8").splitlines()


def _write_review(repo: Path, findings: str | None) -> None:
    """Write a published report with an optional ``findings.jsonl`` beside it."""
    run_dir = repo / ".reports/review/pr-7/run-001"
    run_dir.mkdir(parents=True)
    (run_dir / "review-report.md").write_text("Branch: feature\nOutcome: MINOR_EDITS\n", encoding="utf-8")
    if findings is not None:
        (run_dir / "findings.jsonl").write_text(findings, encoding="utf-8")


def test_upstream_review_lists_each_finding_with_severity_and_location(tmp_path: Path) -> None:
    """A non-blocking review still hands every published finding to the audit with its own severity."""
    rows = [
        {"id": "arch-1", "severity": "Medium", "title": "backend drops value", "file": "src/a.py", "line": 12},
        {"id": "qa-2", "severity": "low", "title": "missing\ttest  case", "file": "src/b.py"},
        {"id": "doc-3", "severity": "cosmetic", "title": "typo"},
    ]
    _write_review(tmp_path, "".join(json.dumps(row) + "\n" for row in rows) + "\n")

    assert _upstream_review(tmp_path) == [
        "REVIEW_FILE=.reports/review/pr-7/run-001/review-report.md",
        "REVIEW_OUTCOME=MINOR_EDITS",
        "REVIEW_FINDING=arch-1\tmedium\tsrc/a.py:12\tbackend drops value",
        "REVIEW_FINDING=qa-2\tlow\tsrc/b.py\tmissing test case",
        "REVIEW_FINDING=doc-3\tcosmetic\t-\ttypo",
    ]


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        pytest.param('{"id": "a", "severity": "high", "title": "t"}\nnot json\n', "line 2 is not JSON", id="bad-json"),
        pytest.param(
            '{"id": "a", "severity": "urgent", "title": "t"}\n', "line 1 has an unknown severity", id="severity"
        ),
        pytest.param('{"id": "", "severity": "high", "title": "t"}\n', "line 1 lacks an id", id="no-id"),
        pytest.param('{"id": "a", "severity": "high"}\n', "line 1 lacks a title", id="no-title"),
        pytest.param(
            '{"id": "a", "severity": "high", "title": "t"}\n{"id": "a", "severity": "low", "title": "u"}\n',
            "line 2 repeats the id 'a'",
            id="duplicate-id",
        ),
    ],
)
def test_upstream_review_unreadable_findings_keep_only_the_verdict(tmp_path: Path, content: str, reason: str) -> None:
    """An unreadable findings file lists no finding and adds no incomplete-evidence stop."""
    _write_review(tmp_path, content)

    assert _upstream_review(tmp_path) == [
        "REVIEW_FILE=.reports/review/pr-7/run-001/review-report.md",
        "REVIEW_OUTCOME=MINOR_EDITS",
        f"upstream-review-findings: unreadable ({reason})",
    ]


def test_upstream_review_without_findings_file_prints_only_the_verdict(tmp_path: Path) -> None:
    """A report with no findings file keeps the verdict-only output."""
    _write_review(tmp_path, None)

    assert _upstream_review(tmp_path) == [
        "REVIEW_FILE=.reports/review/pr-7/run-001/review-report.md",
        "REVIEW_OUTCOME=MINOR_EDITS",
    ]


@pytest.mark.parametrize(
    "link",
    [
        pytest.param("https://github.com/acme/widget/pull/8", id="foreign-pr"),
        pytest.param("https://github.com/fork/widget/pull/7", id="foreign-repository"),
    ],
)
def test_upstream_review_excludes_nonmatching_links_from_branch_fallback(tmp_path: Path, link: str) -> None:
    """A report with a different PR link cannot match from a branch mention alone."""
    report = tmp_path / ".reports/review/saved/review-report.md"
    report.parent.mkdir(parents=True)
    report.write_text(
        f"Link: {link}\nOutcome: APPROVE\n\nMentions release-branch.\n",
        encoding="utf-8",
    )

    completed = subprocess.run(
        [
            sys.executable,
            str(_PLUGIN / "bin/check_scheduled_removal.py"),
            "--repo-root",
            str(tmp_path),
            "--upstream-review",
            "--branch=release-branch",
            "--pr=7",
            "--pr-url=https://github.com/acme/widget/pull/7",
        ],
        capture_output=True,
        timeout=60,
        check=True,
    )

    assert completed.stdout.decode("utf-8").splitlines() == ["REVIEW_FILE=none"]


@pytest.mark.parametrize(
    ("links", "expected"),
    [
        pytest.param(
            "Link: https://github.com/Acme/Widget/pull/7\n",
            [
                "REVIEW_FILE=.reports/review/saved/review-report.md",
                "REVIEW_OUTCOME=REJECT",
            ],
            id="owner-case-variant",
        ),
        pytest.param(
            "Link: https://github.com/acme/widget/pull/7\nLink: https://github.com/acme/widget/pull/8\n",
            [
                "upstream-review: incomplete ('.reports/review/saved/review-report.md': "
                "'matching PR Link is accompanied by other links')",
            ],
            id="extra-link",
        ),
    ],
)
def test_link_only_report_for_the_requested_pull_request_is_read(
    tmp_path: Path, links: str, expected: list[str]
) -> None:
    """A report with no PR header matches by Link ignoring case, and an extra link leaves the check incomplete."""
    report = tmp_path / ".reports/review/saved/review-report.md"
    report.parent.mkdir(parents=True)
    report.write_text(f"{links}Outcome: REJECT\n", encoding="utf-8")

    completed = subprocess.run(
        [
            sys.executable,
            str(_PLUGIN / "bin/check_scheduled_removal.py"),
            "--repo-root",
            str(tmp_path),
            "--upstream-review",
            "--branch=release-branch",
            "--pr=7",
            "--pr-url=https://github.com/acme/widget/pull/7",
        ],
        capture_output=True,
        timeout=60,
        check=True,
    )

    assert completed.stdout.decode("utf-8").splitlines()[: len(expected)] == expected


@pytest.mark.parametrize(
    ("newer_verdict", "expected"),
    [
        pytest.param("APPROVE", "APPROVE", id="newer-approval-supersedes"),
        pytest.param("REJECT", "REJECT", id="same-verdict"),
    ],
)
def test_upstream_review_takes_the_newest_branch_mention(tmp_path: Path, newer_verdict: str, expected: str) -> None:
    """Without a declared identity the newest report that mentions the branch decides, as after a re-review."""
    reports = tmp_path / ".reports/review"
    older = reports / "older/review-report.md"
    newer = reports / "newer/review-report.md"
    older.parent.mkdir(parents=True)
    newer.parent.mkdir()
    older.write_text("Outcome: ✗ REJECT\n\nReview of release-branch.\n", encoding="utf-8")
    newer.write_text(f"Outcome: {newer_verdict}\n\nAnother review mentions release-branch.\n", encoding="utf-8")
    os.utime(older, ns=(1_000_000_000, 1_000_000_000))

    completed = subprocess.run(
        [
            sys.executable,
            str(_PLUGIN / "bin/check_scheduled_removal.py"),
            "--repo-root",
            str(tmp_path),
            "--upstream-review",
            "--branch=release-branch",
            "--pr=7",
            "--pr-url=https://github.com/acme/widget/pull/7",
        ],
        capture_output=True,
        timeout=60,
        check=True,
    )

    assert completed.stdout.decode("utf-8").splitlines() == [
        "REVIEW_FILE=.reports/review/newer/review-report.md",
        f"REVIEW_OUTCOME={expected}",
    ]


@pytest.mark.parametrize(
    "damaged",
    [
        b"---\nPR: #7\nOutcome: APPROVE\n",
        b"---\nPR: #7\n---\n",
        b"PR: #7\nOutcome: APPROVE\n\xff",
    ],
)
def test_incomplete_upstream_review_keeps_earlier_blocking_evidence(tmp_path: Path, damaged: bytes) -> None:
    """Unreadable or truncated evidence reports incomplete without masking a recorded reject."""
    earlier = tmp_path / ".reports/review/earlier/review-report.md"
    earlier.parent.mkdir(parents=True)
    earlier.write_text("PR: #7\nOutcome: REJECT\n", encoding="utf-8")
    os.utime(earlier, ns=(1_000_000_000, 1_000_000_000))
    newer = tmp_path / ".reports/review/newer/review-report.md"
    newer.parent.mkdir()
    newer.write_bytes(damaged)
    helper = Path(run_audit_checks.__file__).with_name("check_scheduled_removal.py")

    completed = subprocess.run(
        [sys.executable, str(helper), "--repo-root", str(tmp_path), "--upstream-review", "--pr=7"],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )

    lines = completed.stdout.splitlines()
    assert lines[0].startswith("upstream-review: incomplete (")
    assert lines[1:] == ["REVIEW_FILE=.reports/review/earlier/review-report.md", "REVIEW_OUTCOME=REJECT"]


def _can_create_symlink(*, directory: bool) -> bool:
    """Probe link creation for the specific target type before collecting link cases."""
    with tempfile.TemporaryDirectory() as work:
        target = Path(work) / "target"
        if directory:
            target.mkdir()
        else:
            target.touch()
        try:
            (target.parent / "link").symlink_to(target, target_is_directory=directory)
        except OSError:
            return False
    return True


_requires_file_symlink = pytest.mark.skipif(
    not _can_create_symlink(directory=False), reason="file symlinks unavailable"
)
_requires_dir_symlink = pytest.mark.skipif(
    not _can_create_symlink(directory=True), reason="directory symlinks unavailable"
)


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("linked", "outside_target", "directory"),
    [
        pytest.param(
            ".reports/review/branch/review-report.md",
            "review-report.md",
            False,
            id="report-file",
            marks=_requires_file_symlink,
        ),
        pytest.param(
            ".reports/review/branch",
            ".",
            True,
            id="report-directory",
            marks=_requires_dir_symlink,
        ),
        pytest.param(".reports", ".", True, id="report-tree", marks=_requires_dir_symlink),
    ],
)
def test_upstream_review_reports_external_links_as_incomplete(
    tmp_path: Path, linked: str, outside_target: str, directory: bool
) -> None:
    """A report or containing directory linked outside the repository is unusable review evidence."""
    repo = init_repo(tmp_path / "repo")
    outside = tmp_path / "outside"
    outside.mkdir()
    report = outside / ("review/branch/review-report.md" if linked == ".reports" else "review-report.md")
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("Branch: release-branch\nOutcome: REJECT\n", encoding="utf-8")
    link = repo / linked
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside / outside_target, target_is_directory=directory)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH_REF", "release-branch")

    completed = _run(_block("modes/audit.md", "PR_NUM="), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert any(
        line.startswith("upstream-review: incomplete") and linked in line for line in completed.stdout.splitlines()
    )
    assert "REVIEW_FILE=none" in completed.stdout.splitlines()
    assert "REJECT" not in completed.stdout


@_skip_shell_unavailable
@_requires_file_symlink
def test_upstream_review_refuses_link_chain_returning_to_repository(tmp_path: Path) -> None:
    """An escape followed by a link back cannot qualify a report or hide validated blocking evidence."""
    repo = init_repo(tmp_path / "repo")
    review = repo / ".reports/review"
    linked = review / "link/review-report.md"
    retained = review / "real/review-report.md"
    retained.parent.mkdir(parents=True)
    retained.write_text("Branch: release-branch\nOutcome: MAJOR_REVISION\n", encoding="utf-8")
    linked.parent.mkdir()
    outside = tmp_path / "back-to-repo"
    outside.symlink_to(retained)
    linked.symlink_to(outside)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH_REF", "release-branch")

    completed = _run(_block("modes/audit.md", "PR_NUM="), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert f"upstream-review: incomplete ('{linked.relative_to(repo).as_posix()}':" in completed.stdout
    assert "REVIEW_FILE=.reports/review/real/review-report.md" in completed.stdout.splitlines()
    assert "REVIEW_OUTCOME=MAJOR_REVISION" in completed.stdout.splitlines()


@_skip_shell_unavailable
@_requires_file_symlink
def test_upstream_review_accepts_alias_inside_repository(tmp_path: Path) -> None:
    """An in-repository alias can supply validated verdict fields for the matching branch."""
    repo = init_repo(tmp_path / "repo")
    review = repo / ".reports/review"
    linked = review / "link/review-report.md"
    linked.parent.mkdir(parents=True)
    (review / "stored.md").write_text("Branch: release-branch\nOutcome: REJECT\n", encoding="utf-8")
    linked.symlink_to(Path("..", "stored.md"))  # Windows cannot follow a forward-slash link target
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH_REF", "release-branch")

    completed = _run(_block("modes/audit.md", "PR_NUM="), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        "REVIEW_FILE=.reports/review/link/review-report.md",
        "REVIEW_OUTCOME=REJECT",
    ]


@_requires_file_symlink
@pytest.mark.skipif(
    not Path(__file__).with_name(Path(__file__).name.upper()).exists(),
    reason="checkout filesystem is case-sensitive",
)
def test_upstream_review_accepts_absolute_alias_with_equivalent_root_case(tmp_path: Path) -> None:
    """The actual filesystem can recognize an in-repository target with different casing."""
    repo = (tmp_path / "Repo").resolve()
    report = repo / ".reports/review/link/review-report.md"
    report.parent.mkdir(parents=True)
    target = repo / "stored.md"
    target.write_text("PR: #7\nOutcome: REJECT\n", encoding="utf-8")
    report.symlink_to(repo.with_name("repo") / target.name)
    helper = Path(run_audit_checks.__file__).with_name("check_scheduled_removal.py")

    completed = subprocess.run(
        [sys.executable, str(helper), "--repo-root", str(repo), "--upstream-review", "--pr=7"],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )

    assert completed.stdout.splitlines() == [
        "REVIEW_FILE=.reports/review/link/review-report.md",
        "REVIEW_OUTCOME=REJECT",
    ]


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("report", "create", "issue"),
    [
        pytest.param(".reports", Path.touch, "expected a report directory", id="file-in-directory-slot"),
        pytest.param(
            ".reports/codex/review/run/review-notes.md",
            Path.mkdir,
            "expected a regular file",
            id="directory-in-file-slot",
        ),
    ],
)
def test_upstream_review_reports_invalid_path_type_as_incomplete(
    tmp_path: Path, report: str, create, issue: str
) -> None:
    """An evidence path with the wrong filesystem type keeps the lookup incomplete."""
    repo = init_repo(tmp_path / "repo")
    location = repo / report
    location.parent.mkdir(parents=True, exist_ok=True)
    create(location)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH_REF", "release-branch")

    completed = _run(_block("modes/audit.md", "PR_NUM="), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        f"upstream-review: incomplete ('{report}': '{issue}')",
        "REVIEW_FILE=none",
    ]


@_skip_shell_unavailable
def test_upstream_review_returns_matching_codex_fields_from_saved_root(tmp_path: Path) -> None:
    """The saved root is used in a fresh shell and newer reports from other branches are excluded."""
    repo = init_repo(tmp_path / "repo")
    report = repo / ".reports/codex/review/run/review-notes.md"
    report.parent.mkdir(parents=True)
    report.write_text(
        "Branch: release-branch\nRecommendation: MAJOR_REVISION\nBlocking findings: F1, F2\n", encoding="utf-8"
    )
    other = repo / ".reports/review/pr-1/run-1/review-report.md"
    other.parent.mkdir(parents=True)
    other.write_text("Branch: different-branch\nOutcome: APPROVE\n", encoding="utf-8")
    os.utime(report, ns=(1_000_000_000, 1_000_000_000))
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/REPO_ROOT", bash_path(repo))
    _sentinel(state, "release-setup-overlap/BRANCH_REF", "release-branch")

    completed = _run(_block("modes/audit.md", "PR_NUM="), tmp_path, state)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [
        "REVIEW_FILE=.reports/codex/review/run/review-notes.md",
        "REVIEW_RECOMMENDATION=MAJOR_REVISION",
        "REVIEW_BLOCKING_FINDINGS=F1, F2",
    ]


@pytest.mark.parametrize(
    ("decision", "snapshot", "competitor", "expected"),
    [
        pytest.param(
            "- `Recommendation`: REJECT\n- `Blocking findings`: F1\n",
            "| PR | [#7 — Requested](https://github.com/acme/widget/pull/7) |\n",
            "",
            ["REVIEW_RECOMMENDATION=REJECT", "REVIEW_BLOCKING_FINDINGS=F1"],
            id="codex-pr-snapshot-and-bulleted-decision",
        ),
        pytest.param(
            "Recommendation: MAJOR_REVISION\nBlocking findings: F2\n",
            "",
            "| PR | [#7 — Foreign](https://github.com/other/widget/pull/7) |\n",
            ["REVIEW_RECOMMENDATION=MAJOR_REVISION", "REVIEW_BLOCKING_FINDINGS=F2"],
            id="branch-fallback-excludes-foreign-snapshot",
        ),
        pytest.param(
            "Recommendation: REJECT\nBlocking findings: F3\n",
            "| PR | [#7 — Requested](https://github.com/acme/widget/pull/7) |\n",
            "\n",
            ["REVIEW_RECOMMENDATION=REJECT", "REVIEW_BLOCKING_FINDINGS=F3"],
            id="matched-snapshot-outranks-newer-fallback",
        ),
    ],
)
def test_upstream_review_recalls_codex_notes(
    tmp_path: Path, decision: str, snapshot: str, competitor: str, expected: list[str]
) -> None:
    """Use canonical Codex sections and prioritize declared identity over branch mentions."""
    base = tmp_path / ".reports/codex/review"
    report = base / "requested/review-notes.md"
    report.parent.mkdir(parents=True)
    report.write_text(
        f"# Review\n\n## Scope\n\nBranch `release-branch`.\n\n## Decision Summary\n\n{decision}"
        f"\n## PR Snapshot\n\n| Field | Value |\n| -- | -- |\n{snapshot}",
        encoding="utf-8",
    )
    newer = base / "newer/review-notes.md"
    newer.parent.mkdir()
    newer.write_text(
        "# Review\n\n## Scope\n\nBranch `release-branch`.\n\n"
        f"## Decision Summary\n\n- `Recommendation`: APPROVE\n\n## PR Snapshot\n\n{competitor}",
        encoding="utf-8",
    )
    os.utime(report, ns=(1_000_000_000, 1_000_000_000))

    completed = subprocess.run(
        [
            sys.executable,
            str(_PLUGIN / "bin/check_scheduled_removal.py"),
            "--repo-root",
            str(tmp_path),
            "--upstream-review",
            "--branch=release-branch",
            "--pr=7",
            "--pr-url=https://github.com/acme/widget/pull/7",
        ],
        capture_output=True,
        timeout=60,
        check=True,
    )

    assert completed.stdout.decode("utf-8").splitlines() == [
        "REVIEW_FILE=.reports/codex/review/requested/review-notes.md",
        *expected,
    ]


@pytest.mark.parametrize(
    ("identity", "decision"),
    [
        pytest.param("", "", id="fallback-missing-recommendation"),
        pytest.param(
            "| PR | [#7 — Requested](https://github.com/acme/widget/pull/7) |\n",
            "",
            id="matched-missing-recommendation",
        ),
        pytest.param("", "Recommendation: REJ\n", id="fallback-truncated-recommendation"),
    ],
)
def test_upstream_review_reports_unreadable_codex_verdict(tmp_path: Path, identity: str, decision: str) -> None:
    """A selected Codex report with no recommendation keeps upstream evidence incomplete."""
    report = tmp_path / ".reports/codex/review/requested/review-notes.md"
    report.parent.mkdir(parents=True)
    report.write_text(
        f"# Review\n\n## Scope\n\nBranch `release-branch`.\n\n## Decision Summary\n\n{decision}"
        f"\n## PR Snapshot\n\n{identity}",
        encoding="utf-8",
    )

    completed = subprocess.run(
        [
            sys.executable,
            str(_PLUGIN / "bin/check_scheduled_removal.py"),
            "--repo-root",
            str(tmp_path),
            "--upstream-review",
            "--branch=release-branch",
            "--pr=7",
        ],
        capture_output=True,
        timeout=60,
        check=True,
    )

    lines = completed.stdout.decode("utf-8").splitlines()
    assert lines[0].startswith("upstream-review: incomplete ('.reports/codex/review/requested/review-notes.md':")
    assert "Recommendation" in lines[0]


@pytest.mark.parametrize(
    "newer_report",
    [
        "PR: #8\nOutcome: APPROVE\nnote ends\u2028PR: #7\n",
        "PR: #8\nBranch: release-branch\nOutcome: APPROVE\n",
        "PR: #7\nBranch: other-branch\nOutcome: APPROVE\n",
        "Branch: release-branch\nOutcome: APPROVE\n",
        "PR: #8\nOutcome: APPROVE\n\nPR: #7\n",
    ],
)
def test_upstream_review_reads_headers_only_at_real_line_ends(tmp_path: Path, newer_report: str) -> None:
    """A Unicode separator inside body text cannot make another request's report match this one."""
    repo = tmp_path / "repo"
    older = repo / ".reports/review/older/review-report.md"
    newer = repo / ".reports/review/newer/review-report.md"
    older.parent.mkdir(parents=True)
    newer.parent.mkdir(parents=True)
    older.write_bytes(b"PR: #7\r\nOutcome: REJECT\r\n")
    newer.write_text(newer_report, encoding="utf-8")
    os.utime(older, ns=(1_000_000_000, 1_000_000_000))
    helper = Path(run_audit_checks.__file__).with_name("check_scheduled_removal.py")

    completed = subprocess.run(
        [
            sys.executable,
            str(helper),
            "--repo-root",
            str(repo),
            "--upstream-review",
            "--branch=release-branch",
            "--pr=7",
        ],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    assert completed.stdout.splitlines() == [
        "REVIEW_FILE=.reports/review/older/review-report.md",
        "REVIEW_OUTCOME=REJECT",
    ]


@_skip_shell_unavailable
def test_codex_run_files_are_unique_per_invocation(tmp_path: Path) -> None:
    """Two audit runs on one branch and day get separate Codex files, so a leftover runner cannot touch the new ones."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH", "main")
    _sentinel(state, "release-setup-overlap/DATE", "2000-01-01")
    block = _block("modes/audit-codex.md", "PARTITION_FILE=")

    runs = [_run(block, repo, state) for _ in range(2)]

    assert [run.returncode for run in runs] == [0, 0], [run.stderr for run in runs]
    paths = [dict(line.split("=", 1) for line in run.stdout.splitlines() if "=" in line) for run in runs]
    run_dirs = [Path(found["ADVERSARIAL_AUDIT_FILE"]).parent for found in paths]
    assert run_dirs[0] != run_dirs[1], paths
    assert all(Path(found["PARTITION_FILE"]).parent == Path(found["ADVERSARIAL_AUDIT_FILE"]).parent for found in paths)
    assert all((repo / run_dir).is_dir() and run_dir.parts[0] == ".temp" for run_dir in run_dirs), run_dirs
    assert (state / "release-codex-run-overlap").read_text(encoding="utf-8") == f"{run_dirs[1].as_posix()}\n"
    timeouts = [Path(found["ADVERSARIAL_TIMEOUT_FILE"]) for found in paths]
    assert [path.parent for path in timeouts] == run_dirs, "the parent's timeout file stays in this run's directory"
    assert all(path.name != "codex-audit.md" for path in timeouts), "a still-live runner may still write its own file"


@_skip_shell_unavailable
def test_codex_run_path_refuses_unsaved_run_directory(tmp_path: Path) -> None:
    """A run directory the session sentinel cannot hold prints no path, so no runner starts without a reload target."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH", "main")
    _sentinel(state, "release-setup-overlap/DATE", "2000-01-01")
    (state / "release-codex-run-overlap").mkdir()

    completed = _run(_block("modes/audit-codex.md", "PARTITION_FILE="), repo, state)

    assert completed.returncode == 1
    assert completed.stdout.startswith("! BLOCKED — Codex run directory not saved"), completed.stdout
    assert "PARTITION_FILE=" not in completed.stdout


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("suffix", "ending"),
    [
        pytest.param("", "\n", id="initial"),
        pytest.param("-11", "\r\n", id="continuation-crlf"),
        pytest.param("-21", "", id="continuation-eof"),
    ],
)
def test_dispatched_codex_pass_reloads_without_bridge(tmp_path: Path, suffix: str, ending: str) -> None:
    """After a compaction the reload block prints the procedure and this run's paths even with the bridge gone."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/SKILL_DIR", bash_path(_RELEASE))
    _sentinel(state, "release-codex-run-overlap", ".temp/release-codex-main-run")
    audit = f".temp/release-codex-main-run/codex-audit{suffix}.md"
    watch = state / "release-setup-overlap/agent-watch-codex-audit.tsv"
    watch.write_bytes(f"codex-audit-waves{suffix}\t{audit}\t7200{ending}".encode())
    bridge_gone = 'python() { case "$*" in *check_bridge.py*) echo absent ;; *) command python "$@" ;; esac; }\n'

    completed = _run(bridge_gone + _block("modes/audit.md", "run-dir-lost"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert _CODEX_PROCEDURE in completed.stdout
    assert f"ADVERSARIAL_AUDIT_FILE={audit}" in completed.stdout.splitlines()


@_skip_shell_unavailable
def test_reloaded_continuation_names_next_runner_from_run_directory(tmp_path: Path) -> None:
    """A second continuation follows the reloaded filename template and survives another compaction."""
    state = tmp_path / "state"
    run = ".temp/release-codex-main-run"
    _sentinel(state, "release-setup-overlap/SKILL_DIR", bash_path(_RELEASE))
    _sentinel(state, "release-codex-run-overlap", run)
    watch = "release-setup-overlap/agent-watch-codex-audit.tsv"
    _sentinel(state, watch, f"codex-audit-waves-11\t{run}/codex-audit-11.md\t7200")
    reload_block = _block("modes/audit.md", "run-dir-lost")
    first = _run(reload_block, tmp_path, state)
    assert first.returncode == 0, first.stderr
    instruction = next(line for line in first.stdout.splitlines() if line.startswith("- `more-waves`"))
    assert "`codex-audit-<next_wave>.md`" in instruction
    assert "`<PARTITION_FILE>`" in instruction
    template = next(part for part in instruction.split("`") if part.endswith(".md"))
    partition = next(line.split("=", 1)[1] for line in first.stdout.splitlines() if line.startswith("PARTITION_FILE="))
    audit = Path(partition).with_name(template.replace("<next_wave>", "21")).as_posix()
    _sentinel(state, watch, f"codex-audit-waves-21\t{audit}\t7200")
    second = _run(reload_block, tmp_path, state)
    assert second.returncode == 0, second.stdout
    assert f"ADVERSARIAL_AUDIT_FILE={run}/codex-audit-21.md" in second.stdout.splitlines()


#: Test boundary: the bridge reports itself installed, so only the run's provider-stop record can skip the call.
_BRIDGE_AVAILABLE = 'python() { case "$*" in *check_bridge.py*) echo available ;; *) command python "$@" ;; esac; }\n'


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("stopped", "expected"),
    [
        pytest.param(False, "CODEX_OK=available", id="no-stop"),
        pytest.param(True, "CODEX_OK=no", id="provider-stop"),
    ],
)
def test_demo_codex_advice_respects_provider_stop(tmp_path: Path, stopped: bool, expected: str) -> None:
    """After the audit's Codex pass hit a provider stop, the demo fallback makes no further bridge call that run."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    record_stop = _block("modes/audit-codex.md", "release-codex-stop-") if stopped else ":"
    recorded = _run(record_stop, repo, state)
    assert recorded.returncode == 0, recorded.stderr

    completed = _run(_BRIDGE_AVAILABLE + _block("modes/demo.md", "check_bridge.py"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert expected in completed.stdout.splitlines(), completed.stdout


@_skip_shell_unavailable
def test_each_invocation_starts_without_earlier_provider_stop(tmp_path: Path) -> None:
    """A provider stop belongs to one run: the next invocation's mode detection clears it."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-codex-stop-overlap", "provider-stop")
    block = next(block for block in bash_blocks(_text("SKILL.md")) if "parse-skill-flags.py" in block)

    completed = _run(block.replace("$ARGUMENTS", "demo"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert (state / "release-codex-stop-overlap").read_text(encoding="utf-8").strip() == ""


@_skip_shell_unavailable
def test_readiness_checks_template_loads_in_fresh_shell(tmp_path: Path) -> None:
    """The block that loads the readiness checks reloads the skill directory, so it runs in its own shell."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/SKILL_DIR", bash_path(_RELEASE))

    completed = _run(_block("modes/audit.md", "templates/audit-checks.md"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert any(line.startswith("### Data gathering") for line in completed.stdout.splitlines()), completed.stdout[:400]


@pytest.mark.parametrize("width", [pytest.param(40, id="sha1"), pytest.param(64, id="sha256")])
def test_audit_helper_accepts_pinned_commit_ids(width: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """The readiness data helper accepts the full commit ids the pin writes, in SHA-1 and SHA-256 repositories."""
    pinned = f"{'a' * width}..{'b' * width}"
    monkeypatch.setenv("LAST_TAG", "c" * width)
    git_binary = shutil.which("git") or "git"

    assert run_audit_checks._derive_range(git_binary, pinned) == (pinned, 0)
    assert run_audit_checks._derive_range(git_binary, "") == (f"{'c' * width}..HEAD", 0)


def _diagram_texts() -> list[str]:
    """Return the text of every ``<text>`` element in the release diagram, tags stripped."""
    svg = (_PLUGIN / "assets/images/release-arch.svg").read_text(encoding="utf-8")
    return [re.sub(r"<[^>]+>", "", match) for match in re.findall(r"<text[^>]*>(.*?)</text>", svg, flags=re.S)]


@pytest.mark.parametrize(
    "pill",
    [
        pytest.param("gh auth fails", id="auth-stop"),
        pytest.param("more-waves", id="continuation-runner"),
        pytest.param("stop message", id="runner-stop"),
    ],
)
def test_release_diagram_labels_every_audit_transition(pill: str) -> None:
    """Every conditional audit path the skill takes has a labelled transition in the release diagram."""
    assert any(pill in text for text in _diagram_texts())


@pytest.mark.parametrize("transition", ["gh auth fails", "BLOCKED", "leftover gate fails", "early stop after pin"])
def test_release_diagram_labels_head_recheck_on_stop_paths(transition: str) -> None:
    """Stop labels identify the final HEAD recheck before the terminal response."""
    assert any(transition in text and "recheck HEAD" in text for text in _diagram_texts())


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("object_format", "width"), [pytest.param("sha1", 40, id="sha1"), pytest.param("sha256", 64, id="sha256")]
)
def test_provenance_records_full_commit_ids(tmp_path: Path, object_format: str, width: int) -> None:
    """The provenance steps use Git's unabridged commit and patch IDs in either object format."""
    git(tmp_path, "init", "--quiet", f"--object-format={object_format}")
    commit_id = commit(tmp_path, {"example.py": "value = 1\n"})
    classification = next(
        line for line in _text("modes/classify-truth-check.md").splitlines() if "SHA tracking" in line
    )
    template = _text("modes/release-draft-template.md")
    record = next(line for line in template.splitlines() if '"patch_id":' in line and '"sha":' in line)
    script = _block("modes/release-draft-template.md", "PATCH_ID=$(git show")
    result = _run(script.replace("<full-commit-id>", commit_id) + '\nprintf "%s\\n" "$PATCH_ID"', tmp_path, tmp_path)

    assert len(commit_id) == width
    assert "%H" in classification
    assert "without truncation" in classification
    assert '"sha": "<full commit ID' in record
    assert '"patch_id": "<full patch ID' in record
    assert result.returncode == 0, result.stderr
    assert not result.stderr
    assert re.fullmatch(rf"[0-9a-f]{{{width}}}", result.stdout.strip())


@_skip_shell_unavailable
@pytest.mark.parametrize("object_format", ["sha1", "sha256"])
def test_cross_cycle_revert_extracts_full_commit_id(tmp_path: Path, object_format: str) -> None:
    """The shipped revert lookup retains the complete object name printed by Git."""
    git(tmp_path, "init", "--quiet", f"--object-format={object_format}")
    commit(tmp_path, {"example.py": "value = 1\n"})
    original = commit(tmp_path, {"example.py": "value = 2\n"})
    git(tmp_path, "revert", "--no-edit", original)
    revert = git(tmp_path, "rev-parse", "HEAD")
    block = _block("modes/append-cross-cycle.md", "ORIGINAL_SHA=")

    completed = _run(
        block.replace("<revert-commit-sha>", revert) + '\nprintf "%s\\n" "$ORIGINAL_SHA"', tmp_path, tmp_path
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines() == [original]


def test_readiness_changelog_audit_is_report_only() -> None:
    """The changelog agent runs before the verdict, so a ``BLOCKED`` release must leave the changelog untouched."""
    lines = _text("modes/changelog-audit-prompt.md").splitlines()

    assert any("Report only: never create, edit or delete the CHANGELOG" in line for line in lines)
    assert any('"added":0,' in line for line in lines)


def test_prepare_derives_changelog_proposals_from_replacement_gather() -> None:
    """Recovery derives a fresh work list from the accepted gather before applying any proposals."""
    lines = _text("modes/prepare.md").splitlines()
    apply = next(line for line in lines if line.startswith("Then apply **Audit changelog** logic inline"))

    assert "only if it was validated for the accepted `$GATHER_FILE`" in apply
    assert "derive fresh proposals from the accepted `$GATHER_FILE`" in apply
    assert "discard the earlier work list" in apply


@_skip_shell_unavailable
def test_prepare_resolves_changelog_without_delegate_path(tmp_path: Path) -> None:
    """The inline audit can preflight the checkout changelog after a missing optional envelope path."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)
    _sentinel(state, "release-prepare-version-overlap", "v2.0.0")
    changelog = repo / "docs/CHANGELOG.md"
    changelog.parent.mkdir()
    changelog.write_text("# Changelog\n", encoding="utf-8")

    completed = _run(_block("modes/prepare.md", "--validate-only"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert "CHANGELOG_FILE=docs/CHANGELOG.md" in completed.stdout


@pytest.mark.parametrize(
    ("relative", "prefix", "expected"),
    [
        pytest.param("modes/audit.md", "2. **Fan-out, one response**", "Codex wave runner spawn", id="codex-fans-out"),
        pytest.param("modes/audit.md", "5. **Join before the verdict**", "no verdict line", id="join-before-verdict"),
        pytest.param("modes/audit.md", "5. **Join before the verdict**", "contributors agent", id="join-contributors"),
        pytest.param("modes/audit.md", "4. **Gather returned**", "Agent A envelope", id="current-changelog-rows"),
        pytest.param("modes/audit-codex.md", "Agent(subagent_type=", "on every return", id="audit-file-before-return"),
        pytest.param(
            "modes/audit-codex.md", "Agent(subagent_type=", "never restart at wave 1", id="changed-partition-ends"
        ),
        pytest.param("modes/audit-codex.md", "Agent(subagent_type=", "telling you to stop", id="runner-stop-message"),
        pytest.param("modes/audit.md", "- The run stops early", "`SendMessage`", id="early-stop-messages"),
        pytest.param("modes/audit.md", "- The run stops early", "`audit-rc: 2`", id="data-block-failure-stops-early"),
        pytest.param(
            "modes/audit.md", "- The run stops early", "follow **Join before the verdict**", id="early-stop-joins"
        ),
        pytest.param(
            "modes/audit.md",
            "- The run stops early",
            "wait for every spawned agent, including the current Codex runner",
            id="data-block-failure-waits-for-runner",
        ),
        pytest.param("modes/audit-codex.md", "- ⏱ `timed_out`", "`SendMessage`", id="timeout-stops-runner"),
        pytest.param("modes/audit-codex.md", "- ⏱ `timed_out`", "<ADVERSARIAL_TIMEOUT_FILE>", id="timeout-own-file"),
        pytest.param("modes/audit-codex.md", "- `done` →", "skipped", id="skipped-path-not-done"),
        pytest.param("modes/audit-codex.md", "Agent(subagent_type=", "skipped-paths", id="runner-reports-skipped"),
        pytest.param("modes/audit-codex.md", "- `not-completed`", "Dependency CVEs", id="skipped-lock-static-check"),
        pytest.param("templates/audit-checks.md", "`audit-rc: 2`", "early stop", id="rc2-routes-through-join"),
        pytest.param("templates/audit-checks.md", "`audit-rc: 2`", "invalid --range", id="rc2-names-range-cause"),
        pytest.param("modes/prepare.md", "`GATHER_REUSE=1`", "the checkout", id="prepare-names-checkout-writes"),
        pytest.param(
            "modes/prepare.md",
            "[any warnings carried forward",
            "HEAD is not the audited commit",
            id="prepare-reply-keeps-head-warning",
        ),
        pytest.param("modes/audit.md", "- `verdict: BLOCKED`", "never changes the verdict", id="codex-stop-no-block"),
        pytest.param("SKILL.md", "allowed-tools:", "SendMessage", id="stop-message-tool-allowed"),
        pytest.param("SKILL.md", "**Agent wait discipline", "`codex-audit` rows use `7200`", id="runner-deadline"),
        pytest.param(
            "templates/audit-checks.md",
            "| Codex adversarial audit |",
            "⚠ not completed (<fault>)",
            id="codex-row-not-completed",
        ),
    ],
)
def test_overlap_contract_lines(relative: str, prefix: str, expected: str) -> None:
    """Each rule that keeps the overlap safe stays on the line that dispatches or joins the work."""
    matches = [line for line in _text(relative).splitlines() if line.startswith(prefix)]

    assert any(expected in line for line in matches), matches


@_skip_shell_unavailable
@pytest.mark.integration
@pytest.mark.parametrize(
    ("scan", "missing"),
    [
        pytest.param("pip-audit-status: not-installed\ninstall details", 1, id="absent"),
        pytest.param("scan-target: locked\n1 deps, 0 vulns", 0, id="installed"),
        pytest.param("scan-skipped: timeout", 0, id="failed"),
        pytest.param("pip-audit-status: not-installed.md", 0, id="similar-filename"),
    ],
)
def test_audit_prompt_uses_only_the_dependency_section(tmp_path: Path, scan: str, missing: int) -> None:
    """A marker in earlier repository output cannot override the final dependency scan."""
    block = _block("templates/audit-checks.md", "PIP_AUDIT_MISSING")
    signal = next(line for line in block.splitlines() if "PIP_AUDIT_MISSING" in line)
    output = f"pip-audit-status: not-installed\n## dependency CVE scan:\n{scan}\n--- check: end ---"
    result = _run(f"AUDIT_OUT='{output}'\n{signal}", tmp_path, tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"PIP_AUDIT_MISSING={missing}"
