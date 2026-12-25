"""Protect brainstorm decisions, saved artifacts and viewer scope against ambiguous instructions."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from _hook_env import _bash_runs_posix_script, _symlinks_supported
from _planted_links import LinkPlanter, each_link_kind
from _plugin_payload import install_foundry

_SKILLS = Path(__file__).resolve().parents[2] / "skills"
_requires_bash = pytest.mark.skipif(not _bash_runs_posix_script(), reason="requires Bash executing POSIX scripts")


def _section(relative: str, start: str, end: str) -> str:
    """Read one instruction region without depending on paragraph wrapping."""
    lines = (_SKILLS / relative).read_text(encoding="utf-8").splitlines()
    first = next(index for index, line in enumerate(lines) if line.startswith(start))
    last = next(index for index in range(first + 1, len(lines)) if lines[index].startswith(end))
    return "\n".join(lines[first:last])


@_requires_bash
@pytest.mark.parametrize("project_name", ["plain", "space and 'quote"])
def test_viewer_setup_exposes_only_copied_viewer_and_live_state(tmp_path: Path, project_name: str) -> None:
    """Run the setup recipe and keep unrelated home files outside its document root."""
    tmp_path = tmp_path / project_name
    tmp_path.mkdir()
    section = _section("brainstorm/SKILL.md", "On **(a)**:", "Later blocks re-read")
    script = section.split("```bash\n", 1)[1].split("```", 1)[0]
    plugin = install_foundry(tmp_path)
    scripts = plugin / "skills" / "brainstorm" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "tree-viewer.html").write_text("viewer", encoding="utf-8")
    (tmp_path / "private-key").write_text("secret", encoding="utf-8")
    report = ".reports/brainstorm/2026-11-11T10-00-00Z"
    (tmp_path / "brainstorm-state-report-dir-viewer-test").write_text(f"{report}\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", "-eu", "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": tmp_path.as_posix(),
            "CLAUDE_PLUGIN_ROOT": plugin.as_posix(),
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "CSID": "viewer-test",
            "CLAUDE_CODE_SESSION_ID": "viewer-test",
        },
        capture_output=True,
        text=True,
        check=True,
    )
    sidecar = Path((tmp_path / "brainstorm-state-sidecar-viewer-test").read_text(encoding="utf-8").strip())
    assert sidecar == tmp_path / ".temp/brainstorm/2026-11-11T10-00-00Z/viewer/tree.json"
    assert sidecar.parent != tmp_path
    assert (sidecar.parent / "tree-viewer.html").read_text(encoding="utf-8") == "viewer"
    assert not (sidecar.parent / "tree-viewer.html").is_symlink()
    assert not (sidecar.parent / "private-key").exists()
    launch = (_SKILLS / "brainstorm/modes/viewer.md").read_text(encoding="utf-8").split("Print launch note:", 1)[1]
    assert "```text" in launch
    assert "```bash" not in launch
    assert "export CSID" not in launch
    assert "exit 1" not in launch
    assert "separate terminal" in launch
    assert "stop the server when finished" in launch
    assert "?state=tree.json" in launch
    assert "$HOME" not in launch
    command = next(line for line in result.stdout.splitlines() if line.startswith("python -m http.server"))
    assert "8080 --bind 127.0.0.1 --directory" in command
    parsed = subprocess.run(
        ["bash", "-eu", "-c", "set -- " + command + '; printf "%s\\n" "$@"'],
        cwd=tmp_path,
        env={key: value for key, value in os.environ.items() if key != "CLAUDE_CODE_SESSION_ID"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert parsed.stdout.splitlines() == [
        "python",
        "-m",
        "http.server",
        "8080",
        "--bind",
        "127.0.0.1",
        "--directory",
        sidecar.parent.as_posix(),
    ]
    assert set(path.name for path in sidecar.parent.iterdir()) == {"tree-viewer.html"}
    sidecar.write_text('{"session_status":"active"}\n', encoding="utf-8")
    (scripts / "tree-viewer.html").write_text("replacement", encoding="utf-8")
    collision = subprocess.run(
        ["bash", "-eu", "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": tmp_path.as_posix(),
            "CLAUDE_CODE_SESSION_ID": "viewer-test",
            "CLAUDE_PLUGIN_ROOT": plugin.as_posix(),
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
        },
        capture_output=True,
        text=True,
    )
    assert collision.returncode != 0
    assert (sidecar.parent / "tree-viewer.html").read_text(encoding="utf-8") == "viewer"
    assert set(path.name for path in sidecar.parent.iterdir()) == {"tree-viewer.html", "tree.json"}
    assert sidecar.read_text(encoding="utf-8") == '{"session_status":"active"}\n'
    assert not (tmp_path / ".plans/blueprint").exists()


@_requires_bash
def test_viewer_opt_out_clears_sidecar_in_a_fresh_shell(tmp_path: Path) -> None:
    """Step 0 clears an earlier viewer path, so the opt-out branch needs no shell call of its own."""
    setup = _section("brainstorm/SKILL.md", "## Step 0", "## Step 1").split("```bash\n", 1)[1].split("```", 1)[0]
    line = next(row for row in setup.splitlines() if "brainstorm-state-sidecar-" in row)
    script = 'python() { "$TEST_PYTHON" "$@"; }\nexport CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"\n' + line
    assert "On **(b)**: no shell call" in _section("brainstorm/SKILL.md", "On **(b)**:", "On **(a)**:")
    sentinel = tmp_path / "brainstorm-state-sidecar-opt-out"
    sentinel.write_text("old-viewer/tree.json\n", encoding="utf-8")
    subprocess.run(
        ["bash", "-eu", "-c", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": tmp_path.as_posix(),
            "CLAUDE_CODE_SESSION_ID": "opt-out",
            "PLUGIN_ROOT": _SKILLS.parent.as_posix(),
            "TEST_PYTHON": sys.executable,
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert sentinel.read_text(encoding="utf-8") == ""


def _run_setup(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """Run the Step 0 block with the root resolver and flag parser stubbed; the sentinel writer stays real."""
    setup = _section("brainstorm/SKILL.md", "## Step 0", "## Step 1").split("```bash\n", 1)[1].split("```", 1)[0]
    stub = (
        'python() { case "$*" in *resolve_plugin_root.py*) printf "%s\\n" "$PLUGIN_DIR";; *parse-skill-flags.py*) ;; '
        '*) "$TEST_PYTHON" "$@";; esac; }\n'
    )
    return subprocess.run(
        ["bash", "-c", stub + setup],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": tmp_path.as_posix(),
            "CLAUDE_CODE_SESSION_ID": "setup",
            "ARGUMENTS": "idea",
            "PLUGIN_DIR": _SKILLS.parent.as_posix(),
            "TEST_PYTHON": sys.executable,
        },
        capture_output=True,
        text=True,
        check=False,
    )


@_requires_bash
@pytest.mark.parametrize("sentinel", ["brainstorm-state-sidecar-setup", "brainstorm-state-report-dir-setup"])
def test_setup_fails_when_sentinel_cannot_be_reset(tmp_path: Path, sentinel: str) -> None:
    """A state file that keeps an earlier run's value stops Step 0, so a later step never reads it.

    A directory at the sentinel name stands for any file this run cannot rewrite.
    """
    (tmp_path / sentinel).mkdir()
    result = _run_setup(tmp_path)
    assert result.returncode != 0
    assert "! BLOCKED" in result.stdout
    assert "report dir:" not in result.stdout


@_requires_bash
@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
@each_link_kind
@pytest.mark.parametrize("sentinel", ["brainstorm-state-sidecar-setup", "brainstorm-state-report-dir-setup"])
def test_setup_replaces_linked_sentinel(tmp_path: Path, sentinel: str, plant_link: LinkPlanter) -> None:
    """A link planted at a state file name is replaced by a private file; the linked file keeps its text."""
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    plant_link(victim, tmp_path / sentinel)
    result = _run_setup(tmp_path)
    assert result.returncode == 0, result.stderr
    assert victim.read_text(encoding="utf-8") == "keep"
    assert not (tmp_path / sentinel).is_symlink()
    assert not os.path.samefile(tmp_path / sentinel, victim)


def test_readme_viewer_recipe_uses_an_isolated_loopback_document_root() -> None:
    """Following the public viewer instructions must not expose the project to the network."""
    lines = (_SKILLS.parent / "docs" / "skills-workflow.md").read_text(encoding="utf-8").splitlines()
    recipe = next(line for line in lines if line.startswith("6. Live tree viewer"))
    assert "only `tree-viewer.html` and `tree.json`" in recipe
    assert "python -m http.server 8080 --bind 127.0.0.1 --directory <dir>" in recipe
    assert "http://127.0.0.1:8080/tree-viewer.html?state=tree.json" in recipe
    assert "never the project root" in recipe


@pytest.mark.parametrize("name", ["Deepen", "Reject", "Accept", "Merge", "Add", "Reopen", "Idea stacking", "Ready"])
def test_operations_are_keyed_by_name(name: str) -> None:
    """Operation details cannot override the letters of the two-level category menu."""
    section = _section("brainstorm/SKILL.md", "**Operations**:", "### Tree summary format")
    assert any(line.startswith(f"- **{name}**:") for line in section.splitlines())


@_requires_bash
def test_boundary_contract_records_persisted_report_directory(tmp_path: Path) -> None:
    """Execute both recipes with fresh shells and preserve the original report identity."""
    setup = _section("brainstorm/SKILL.md", "## Step 0", "## Step 1").split("```bash\n", 1)[1].split("```", 1)[0]
    save = _section("brainstorm/SKILL.md", "## Step 4", "## Step 5").split("```bash\n", 1)[1].split("```", 1)[0]
    tree = tmp_path / "tree.md"
    tree.write_text("# Direction\n", encoding="utf-8")
    env = {
        **os.environ,
        "TMPDIR": tmp_path.as_posix(),
        "CLAUDE_PLUGIN_ROOT": _SKILLS.parent.as_posix(),
        "CLAUDE_CODE_SESSION_ID": "contract-test",
        "ARGUMENTS": "a direction",
    }
    setup = setup.replace('python "', f'"{Path(sys.executable).as_posix()}" "')
    save = save.replace('python "', f'"{Path(sys.executable).as_posix()}" "')
    subprocess.run(["bash", "-eu", "-c", setup], cwd=tmp_path, env=env, capture_output=True, text=True, check=True)
    subprocess.run(
        ["bash", "-eu", "-c", save.replace("<tree-file-path>", tree.as_posix())],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    report = (tmp_path / "brainstorm-state-report-dir-contract-test").read_text(encoding="utf-8").strip()
    contract = (tmp_path / ".temp/state/skill-contract.md").read_text(encoding="utf-8")
    assert f"- run-dir: {report}" in contract
    assert f"report-dir={report}" in contract
    assert f"tree-file={tree.as_posix()}" in contract


@_requires_bash
def test_failed_contract_write_stops_the_boundary_block(tmp_path: Path) -> None:
    """A checkpoint that cannot be written stops the block, so Step 5 never starts without its refreshed contract."""
    save = _section("brainstorm/SKILL.md", "## Step 4", "## Step 5").split("```bash\n", 1)[1].split("```", 1)[0]
    save = save.replace('python "', f'"{Path(sys.executable).as_posix()}" "')
    tree = tmp_path / "tree.md"
    tree.write_text("# Direction\n", encoding="utf-8")
    (tmp_path / "brainstorm-state-report-dir-contract-fail").write_text(".reports/brainstorm/x\n", encoding="utf-8")
    (tmp_path / ".temp").write_text("a file where the state directory belongs", encoding="utf-8")
    result = subprocess.run(
        ["bash", "-c", save.replace("<tree-file-path>", tree.as_posix())],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": tmp_path.as_posix(),
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "CLAUDE_CODE_SESSION_ID": "contract-fail",
            "CLAUDE_PLUGIN_ROOT": install_foundry(tmp_path).as_posix(),
        },
        capture_output=True,
        text=True,
    )
    assert "BLOCKED" not in result.stdout, result.stderr
    assert result.returncode != 0
    assert "TS=" not in result.stdout


@_requires_bash
@pytest.mark.parametrize("matches", [0, 1, 2])
@pytest.mark.parametrize("sentinel_state", ["missing", "empty"])
def test_boundary_recovers_only_an_unambiguous_report_identity(
    tmp_path: Path, matches: int, sentinel_state: str
) -> None:
    """Recover one matching branch artifact, and block absent or ambiguous run identities."""
    save = _section("brainstorm/SKILL.md", "## Step 4", "## Step 5").split("```bash\n", 1)[1].split("```", 1)[0]
    save = save.replace('python "', f'"{Path(sys.executable).as_posix()}" "')
    tree = tmp_path / "tree.md"
    tree.write_text("# Direction\n", encoding="utf-8")
    sentinel = tmp_path / "brainstorm-state-report-dir-missing-report"
    _prepare_recovery_artifacts(tmp_path, matches, sentinel_state, sentinel)
    result = subprocess.run(
        ["bash", "-eu", "-c", save.replace("<tree-file-path>", tree.as_posix()).replace("<run-slug>", "direction")],
        cwd=tmp_path,
        env={
            **os.environ,
            "TMPDIR": tmp_path.as_posix(),
            "CLAUDE_CODE_SESSION_ID": "missing-report",
            "CLAUDE_PLUGIN_ROOT": _SKILLS.parent.as_posix(),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == (0 if matches == 1 else 1)
    _assert_report_recovery(tmp_path, sentinel, matches, result.stdout)


def _prepare_recovery_artifacts(root: Path, matches: int, sentinel_state: str, sentinel: Path) -> None:
    """Arrange branch summaries from matching runs and an unrelated run as a negative control."""
    for index in range(matches):
        report = root / ".reports/brainstorm" / f"2026-11-11T10-00-0{index}Z"
        report.mkdir(parents=True)
        (report / "direction-branches.md").write_text("# Direction\n", encoding="utf-8")
    unrelated = root / ".reports/brainstorm/2026-11-11T11-00-00Z"
    unrelated.mkdir(parents=True)
    (unrelated / "other-branches.md").write_text("# Other\n", encoding="utf-8")
    if sentinel_state == "empty":
        sentinel.write_text("\n", encoding="utf-8")


def _assert_report_recovery(root: Path, sentinel: Path, matches: int, output: str) -> None:
    """Check the persisted contract after recovery or the preserved stop boundary on ambiguity."""
    contract = root / ".temp/state/skill-contract.md"
    if matches == 1:
        expected = ".reports/brainstorm/2026-11-11T10-00-00Z"
        assert sentinel.read_text(encoding="utf-8").strip() == expected
        assert f"- run-dir: {expected}" in contract.read_text(encoding="utf-8")
        assert f"report-dir={expected}" in contract.read_text(encoding="utf-8")
    else:
        assert "report directory sentinel missing or empty" in output
        assert "exactly one" in output
        assert not contract.exists()


def test_spec_always_uses_suffix_and_preserves_existing_files() -> None:
    """Approved specs cannot replace their input tree or an earlier spec."""
    section = _section("brainstorm/modes/breakdown.md", "After all sections approved:", "#### Step D4")
    assert "YYYY-MM-DD-<slug>-spec.md" in section
    assert "never overwrite" in section
    assert "-spec-2.md" in section


def test_shell_execution_requires_exact_command_and_never_recommends_install_or_network() -> None:
    """A spec cannot turn an installation into the recommended immediate action."""
    section = _section("brainstorm/modes/breakdown.md", "#### Step B3", "End with")
    assert "Never recommend executing install or network commands" in section
    assert "exact shell command" in section
    assert "explicit selection of (a)" in section
    assert "command exceeds the question-text cap" in section
    assert "complete question would exceed" in section
    assert "omit the full invocation from the question" in section
    assert "`Copy plan`" in section
