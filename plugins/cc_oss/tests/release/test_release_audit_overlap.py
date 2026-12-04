"""Guard the overlapped release readiness audit: pinned range, reused gather evidence and a report-only audit."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import run_audit_checks
from _oss_shell_plugin import render_shell
from _review_repo_builder import commit, git, init_repo
from _text_io import bash_blocks, bash_path

_PLUGIN = Path(__file__).resolve().parents[2]
_RELEASE = _PLUGIN / "skills/release"
_skip_shell_unavailable = pytest.mark.skipif(shutil.which("bash") is None, reason="Release instructions require Bash.")


def _text(relative: str) -> str:
    """Read one shipped release instruction file."""
    return (_RELEASE / relative).read_text(encoding="utf-8")


def _run(script: str, repo: Path, state: Path) -> subprocess.CompletedProcess[str]:
    """Execute a shipped shell block in ``repo`` with session state kept under ``state``."""
    env = {
        **os.environ,
        "TMPDIR": bash_path(state),
        "CLAUDE_CODE_SESSION_ID": "overlap",
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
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


@_skip_shell_unavailable
@pytest.mark.parametrize(
    "mode",
    [
        pytest.param("audit", id="audit"),
        pytest.param("prepare", id="prepare"),
    ],
)
def test_setup_pins_the_range_to_commit_ids(tmp_path: Path, mode: str) -> None:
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
def test_audit_setup_stops_without_a_resolvable_range(tmp_path: Path, last_tag: str) -> None:
    """An audit with no resolvable base stops before any agent could review an arbitrary range."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/LAST_TAG", last_tag)

    completed = _run(bash_blocks(_text("modes/audit.md"))[0], repo, state)

    assert (completed.returncode, "BLOCKED" in completed.stderr) == (1, True), completed.stderr


_HEAD_WARNING = "HEAD is not the audited commit"


def _block(relative: str, marker: str) -> str:
    """Return the one shell block of a release instruction file that contains ``marker``."""
    return next(block for block in bash_blocks(_text(relative)) if marker in block)


#: Gather file of one invocation, inside the per-invocation directory delegation step 1 creates.
_GATHER = ".temp/release-gather-main-2000-01-01-a1b2c3d4/gather.md"


def _prepare_gathered_state(tmp_path: Path, gathered: bool, breaking: str = "2") -> tuple[Path, Path, str]:
    """Build a repository plus the session state ``prepare`` finds after its readiness audit gathered."""
    repo, base, head = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH", "main")
    _sentinel(state, "release-setup-overlap/DATE", "2000-01-01")
    _sentinel(state, "release-range-overlap", f"{base}..{head}")
    _sentinel(state, "release-gather-file-overlap", _GATHER)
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
def test_prepare_reuses_gather_evidence_of_the_pinned_range(
    tmp_path: Path, head_moved: bool, gathered: bool, breaking: str, reuse: int
) -> None:
    """``prepare`` regathers only for missing evidence; a moved HEAD keeps the audited range and prints a warning."""
    repo, state, head = _prepare_gathered_state(tmp_path, gathered, breaking)
    if head_moved:
        git(repo, "commit", "--quiet", "--allow-empty", "-m", "later")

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
def test_validated_gather_hands_prepare_its_breaking_count(tmp_path: Path) -> None:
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
    for marker in ("jq -er", "LEDGER_BREAKING="):
        validated = _run(_block("modes/delegation.md", marker), repo, state)
        assert validated.returncode == 0, validated.stderr

    completed = _run(_block("modes/prepare.md", "GATHER_REUSE=1"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert _reuse(completed.stdout) == f"GATHER_REUSE=1 GATHER_FILE={gather} BREAKING=3", completed.stdout


@_skip_shell_unavailable
def test_prepare_never_reuses_a_gather_file_another_invocation_wrote(tmp_path: Path) -> None:
    """A same-branch, same-day gather file from another session is not this run's evidence, so ``prepare`` regathers."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=False)
    (repo / ".temp/release-gather-main-2000-01-01.md").write_text("another session\n", encoding="utf-8")

    completed = _run(_block("modes/prepare.md", "GATHER_REUSE=1"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert _reuse(completed.stdout).startswith("GATHER_REUSE=0 "), completed.stdout


@_skip_shell_unavailable
def test_prepare_moved_head_warning_names_the_writes_that_read_the_checkout(tmp_path: Path) -> None:
    """On a moved HEAD ``prepare`` continues and its warning names the artifacts that can include unaudited commits."""
    repo, state, _ = _prepare_gathered_state(tmp_path, gathered=True)
    git(repo, "commit", "--quiet", "--allow-empty", "-m", "later")

    completed = _run(_block("modes/prepare.md", "GATHER_REUSE=1"), repo, state)

    assert completed.returncode == 0, completed.stderr
    (warning,) = _head_warnings(completed.stdout)
    assert "checkout" in warning, warning
    assert all(step in warning for step in ("changelog", "migration", "highlights", "demo")), warning


@_skip_shell_unavailable
@pytest.mark.parametrize(
    ("relative", "marker"),
    [
        pytest.param("modes/audit.md", _HEAD_WARNING, id="audit-join"),
        pytest.param("modes/prepare.md", "GATHER_REUSE=1", id="prepare-reuse"),
    ],
)
def test_pinned_head_check_warns_when_the_pinned_range_is_missing(tmp_path: Path, relative: str, marker: str) -> None:
    """A lost range sentinel prints a warning instead of passing the moved-HEAD check silently."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", "")

    completed = _run(_block(relative, marker), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert any("pinned range missing" in line for line in completed.stdout.splitlines()), completed.stdout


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

    gathers = []
    for _ in range(2):
        completed = _run(block, repo, state)
        assert completed.returncode == 0, completed.stderr
        gathers.append(Path((state / "release-gather-file-overlap").read_text(encoding="utf-8").strip()))

    assert gathers[0] != gathers[1], gathers
    assert all(path.parts[0] == ".temp" and (repo / path.parent).is_dir() for path in gathers), gathers
    assert not any((repo / path).exists() for path in gathers), "the gather agent creates the file with Write"
    assert (state / "release-gather-breaking-overlap").read_text(encoding="utf-8").strip() == ""


@_skip_shell_unavailable
@pytest.mark.parametrize("registered", [pytest.param(True, id="this-run"), pytest.param(False, id="no-gather")])
def test_changelog_audit_files_belong_to_this_invocations_gather(tmp_path: Path, registered: bool) -> None:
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
    if registered:
        handoffs = [
            Path((state / f"release-{name}-overlap").read_text(encoding="utf-8").strip())
            for name in ("changelog-audit", "contributors")
        ]
        assert {path.parent for path in handoffs} == {Path(_GATHER).parent}, handoffs
        assert all(path.as_posix() in completed.stdout for path in handoffs), completed.stdout


@_skip_shell_unavailable
@pytest.mark.parametrize("head_moved", [pytest.param(False, id="same-head"), pytest.param(True, id="head-moved")])
def test_audit_join_warns_when_head_is_not_the_audited_commit(tmp_path: Path, head_moved: bool) -> None:
    """The join names the audited commit and the unaudited commit count when HEAD moved, without stopping the run."""
    repo, base, head = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{base}..{head}")
    if head_moved:
        git(repo, "commit", "--quiet", "--allow-empty", "-m", "later")

    completed = _run(_block("modes/audit.md", _HEAD_WARNING), repo, state)

    assert completed.returncode == 0, completed.stderr
    warnings = _head_warnings(completed.stdout)
    assert len(warnings) == int(head_moved), completed.stdout
    assert all(head in line and "has 1 commit(s) not audited" in line for line in warnings), warnings


@_skip_shell_unavailable
def test_deprecation_scan_reads_the_pinned_end_commit(tmp_path: Path) -> None:
    """A removal marker present at the audited commit is found even after a later commit dropped it from HEAD."""
    repo = init_repo(tmp_path / "repo")
    base = commit(repo, {"CHANGELOG.md": "# Changelog\n"})
    end = commit(repo, {"legacy.py": '@deprecated(remove_in="2.0")\ndef old():\n    pass\n'})
    git(repo, "rm", "--quiet", "legacy.py")
    git(repo, "commit", "--quiet", "-m", "drop legacy")
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{base}..{end}")

    completed = _run(_block("modes/audit.md", "grep -n 'remove_in='"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert any("legacy.py" in line and "remove_in=" in line for line in completed.stdout.splitlines()), completed.stdout


@_skip_shell_unavailable
def test_deprecation_scan_reloads_the_repository_root_in_a_fresh_shell(tmp_path: Path) -> None:
    """The scan reads the release repository from its saved root, whatever directory the fresh shell starts in."""
    repo = init_repo(tmp_path / "repo")
    base = commit(repo, {"CHANGELOG.md": "# Changelog\n"})
    end = commit(repo, {"legacy.py": '@deprecated(remove_in="2.0")\ndef old():\n    pass\n'})
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", f"{base}..{end}")
    _sentinel(state, "release-setup-overlap/REPO_ROOT", bash_path(repo))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    completed = _run(_block("modes/audit.md", "grep -n 'remove_in='"), elsewhere, state)

    assert any("legacy.py" in line and "remove_in=" in line for line in completed.stdout.splitlines()), completed.stdout


@_skip_shell_unavailable
def test_deprecation_scan_reads_head_and_warns_without_the_pinned_range(tmp_path: Path) -> None:
    """Without the pinned range the scan reads ``HEAD`` and warns, so it never reads as no scheduled removals."""
    repo = init_repo(tmp_path / "repo")
    legacy = '@deprecated(remove_in="2.0")\ndef old():\n    pass\n'
    commit(repo, {"CHANGELOG.md": "# Changelog\n\n- Deprecated: old\n", "legacy.py": legacy})
    state = tmp_path / "state"
    _sentinel(state, "release-range-overlap", "")

    completed = _run(_block("modes/audit.md", "grep -n 'remove_in='"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert "reads HEAD" in completed.stderr, completed.stderr
    assert any("legacy.py" in line and "remove_in=" in line for line in completed.stdout.splitlines()), completed.stdout


@_skip_shell_unavailable
def test_codex_run_files_are_unique_per_invocation(tmp_path: Path) -> None:
    """Two audit runs on one branch and day get separate Codex files, so a leftover runner cannot touch the new ones."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/BRANCH", "main")
    _sentinel(state, "release-setup-overlap/DATE", "2000-01-01")
    block = _block("modes/audit.md", "PARTITION_FILE=")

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
def test_demo_codex_advice_honours_the_runs_provider_stop(tmp_path: Path, stopped: bool, expected: str) -> None:
    """After the audit's Codex pass hit a provider stop, the demo fallback makes no further bridge call that run."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    if stopped:
        recorded = _run(_block("modes/audit.md", "release-codex-stop-"), repo, state)
        assert recorded.returncode == 0, recorded.stderr

    completed = _run(_BRIDGE_AVAILABLE + _block("modes/demo.md", "check_bridge.py"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert expected in completed.stdout.splitlines(), completed.stdout


@_skip_shell_unavailable
def test_each_invocation_starts_without_an_earlier_provider_stop(tmp_path: Path) -> None:
    """A provider stop belongs to one run: the next invocation's mode detection clears it."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-codex-stop-overlap", "provider-stop")
    block = next(block for block in bash_blocks(_text("SKILL.md")) if "parse-skill-flags.py" in block)

    completed = _run(block.replace("$ARGUMENTS", "demo"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert (state / "release-codex-stop-overlap").read_text(encoding="utf-8").strip() == ""


@_skip_shell_unavailable
def test_readiness_checks_template_loads_in_a_fresh_shell(tmp_path: Path) -> None:
    """The block that loads the readiness checks reloads the skill directory, so it runs in its own shell."""
    repo, _, _ = _released_repo(tmp_path)
    state = tmp_path / "state"
    _sentinel(state, "release-setup-overlap/SKILL_DIR", bash_path(_RELEASE))

    completed = _run(_block("modes/audit.md", "templates/audit-checks.md"), repo, state)

    assert completed.returncode == 0, completed.stderr
    assert any(line.startswith("### Data gathering") for line in completed.stdout.splitlines()), completed.stdout[:400]


@pytest.mark.parametrize("width", [pytest.param(40, id="sha1"), pytest.param(64, id="sha256")])
def test_audit_helper_accepts_the_pinned_commit_ids(width: int, monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_readiness_changelog_audit_is_report_only() -> None:
    """The changelog agent runs before the verdict, so a ``BLOCKED`` release must leave the changelog untouched."""
    lines = _text("modes/changelog-audit-prompt.md").splitlines()

    assert any("Report only: never create, edit or delete the CHANGELOG" in line for line in lines)
    assert any('"added":0,' in line for line in lines)


@pytest.mark.parametrize(
    ("relative", "prefix", "expected"),
    [
        pytest.param("modes/audit.md", "2. **Fan-out, one response**", "Codex wave runner spawn", id="codex-fans-out"),
        pytest.param("modes/audit.md", "5. **Join before the verdict**", "no verdict line", id="join-before-verdict"),
        pytest.param("modes/audit.md", "5. **Join before the verdict**", "contributors agent", id="join-contributors"),
        pytest.param("modes/audit.md", "4. **Gather returned**", "Agent A envelope", id="changelog-rows-this-run"),
        pytest.param("modes/audit.md", "Agent(subagent_type=", "on every return", id="audit-file-before-return"),
        pytest.param("modes/audit.md", "Agent(subagent_type=", "never restart at wave 1", id="changed-partition-ends"),
        pytest.param("modes/audit.md", "Agent(subagent_type=", "telling you to stop", id="runner-stop-message"),
        pytest.param("modes/audit.md", "- The run stops early", "`SendMessage`", id="early-stop-messages"),
        pytest.param("modes/audit.md", "- The run stops early", "`audit-rc: 2`", id="data-block-failure-stops-early"),
        pytest.param("modes/audit.md", "- ⏱ `timed_out`", "`SendMessage`", id="timeout-stops-runner"),
        pytest.param("modes/audit.md", "- ⏱ `timed_out`", "<ADVERSARIAL_TIMEOUT_FILE>", id="timeout-own-file"),
        pytest.param("modes/audit.md", "- `done` →", "skipped", id="skipped-path-not-done"),
        pytest.param("modes/audit.md", "Agent(subagent_type=", "skipped-paths", id="runner-reports-skipped"),
        pytest.param("modes/audit.md", "- `not-completed`", "Dependency CVEs", id="skipped-lock-static-check"),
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
