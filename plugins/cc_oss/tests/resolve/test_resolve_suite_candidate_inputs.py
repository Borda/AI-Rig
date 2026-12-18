"""Bind the shipped suite launcher to the inputs present in each attempt."""

import os
from pathlib import Path

import pytest
import run_record as rr
from _fence_harness import PLUGIN, needs_shell_tools
from _process import requires_symlinks
from _suite_fences import SuiteFences


@needs_shell_tools
@pytest.mark.parametrize("cross_repo", ["false", "true"])
def test_suite_finishes_while_descendant_holds_stdout(tmp_path: Path, cross_repo: str) -> None:
    """The background child needs the suite result before closing stdout, so waiting for EOF would deadlock."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.harness.sentinel("resolve-is-cross-repo", cross_repo)
    case.harness.stub(
        "untrusted_code_guard.py",
        # Keep the guard's Windows lookup on every host. Bare bash can select the System32 WSL launcher.
        "import os, subprocess\n"
        f"sys.path.insert(0, {str(PLUGIN / 'bin')!r})\n"
        "from untrusted_code_guard import _resolve_program\n"
        "cmd = _resolve_program(sys.argv[sys.argv.index('--') + 1:], os.environ, windows=True)\n"
        "assert os.path.isabs(cmd[0]), cmd\n"
        "sys.exit(subprocess.call(cmd))\n",
    )
    case.script(
        'rc="$(dirname "$0")/full-suite.rc"\n'
        '( while [ ! -s "$rc" ]; do\n'
        '    if [ "$SECONDS" -ge 30 ]; then echo "blocked on stdout"; break; fi\n'
        "    sleep 0.1\n"
        "  done ) &\n"
        "echo started\nexit 7\n"
    )

    done = case.run("full-suite.log")

    assert done.returncode == 0, done.stderr
    assert (case.impl / "full-suite.rc").read_bytes() == b"7\n", done.stdout
    assert (case.impl / "full-suite.log").read_bytes() == b"started\n"


@needs_shell_tools
@requires_symlinks
def test_suite_replaces_link_before_streaming_output(tmp_path: Path) -> None:
    """The live log must show this attempt's output without touching the old link target."""
    case = SuiteFences(tmp_path)
    case.mode()
    previous = tmp_path / "previous"
    previous.write_bytes(b"old log\n")
    log = case.impl / "full-suite.log"
    log.symlink_to(previous)
    case.script('echo running >&2\ngrep -qx running "$(dirname "$0")/full-suite.log" || exit 9\necho finished\n')

    done = case.run("full-suite.log")

    assert done.returncode == 0, done.stderr
    assert previous.read_bytes() == b"old log\n"
    assert not log.is_symlink()
    assert log.read_bytes() == b"running\nfinished\n"
    assert (case.impl / "full-suite.rc").read_bytes() == b"0\n"


@needs_shell_tools
def test_comment_suite_runs_uncommitted_fix_but_committing_mode_refuses(tmp_path: Path) -> None:
    """Run and record the comment fix while refusing the same edit in a committing mode."""
    case = SuiteFences(tmp_path)
    rr.set_section(case.impl, "scope", {"entry": "comment"})
    case.put("mod.py", "old\n")
    case.git("add", "mod.py")
    case.git("commit", "-qm", "original")
    case.put("mod.py", "fix\n")
    case.script("grep -qx fix mod.py\n")

    started = case.run("full-suite.log")
    assert started.returncode == 0, started.stderr
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert case.receipt()["rc"] == 0
    push = case.run("WT_PUSH=", "push")
    assert push.returncode != 0
    assert "recorded commit mode" in push.stderr
    case.mode()
    refused = case.run("full-suite.log")
    assert refused.returncode != 0
    assert "uncommitted paths: 'mod.py'" in refused.stderr


@needs_shell_tools
def test_suite_exempts_untracked_session_state_but_names_other_inputs(tmp_path: Path) -> None:
    """Allow a compaction breadcrumb while naming an ordinary untracked input."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.put(".claude/state/x.md", "session context\n")
    case.script("exit 0\n")
    started = case.run("full-suite.log")
    assert started.returncode == 0, started.stderr
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert case.receipt()["rc"] == 0

    case.put("notes.txt", "local notes\n")
    refused = case.run("full-suite.log")
    assert refused.returncode != 0
    assert "uncommitted paths: 'notes.txt'" in refused.stderr


@needs_shell_tools
def test_suite_retry_requires_previous_attempt_fixture_in_commit(tmp_path: Path) -> None:
    """Refuse a retry and push until the failed run's expected data is committed and tested."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.script("if [ -f expected.yml ]; then exit 0; fi\necho expected > expected.yml\nexit 1\n")
    started = case.run("full-suite.log")
    assert started.returncode == 0, started.stderr
    assert "Full-suite by-products: 'expected.yml'" in started.stderr
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert case.receipt()["rc"] == 1
    assert case.run("WT_PUSH=", "push").returncode != 0

    refused = case.run("full-suite.log")
    assert refused.returncode != 0
    assert "untracked suite by-products: 'expected.yml'" in refused.stderr
    assert case.run("WT_PUSH=", "push").returncode != 0

    case.git("add", "expected.yml")
    case.git("commit", "-qm", "expected fixture")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert case.receipt()["rc"] == 0
    assert "PUSH_SCOPE_READY" in case.run("WT_PUSH=", "push").stdout


@needs_shell_tools
@pytest.mark.parametrize(
    ("name", "flag"),
    [
        pytest.param("mod.py", "--skip-worktree", id="skip-worktree"),
        pytest.param("mod.py", "--assume-unchanged", id="assume-unchanged"),
        pytest.param(".cache/tracked.py", "--assume-unchanged", id="tracked-artifact"),
    ],
)
def test_suite_refuses_hidden_tracked_edits(tmp_path: Path, name: str, flag: str) -> None:
    """Accept an unchanged flagged file and refuse edits hidden from ordinary Git diff."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.put(name, "committed\n")
    case.git("add", name)
    case.git("commit", "-qm", "tracked input")
    case.git("update-index", flag, name)
    case.script("exit 0\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0

    case.put(name, "modified\n")
    refused = case.run("full-suite.log")
    assert refused.returncode != 0
    assert f"uncommitted paths: '{name}'" in refused.stderr


@needs_shell_tools
@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_committing_mode_refuses_hidden_submodule_edits(tmp_path: Path, flag: str) -> None:
    """Accept unchanged flagged files in a submodule and refuse hidden edits at capture and push."""
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    source = SuiteFences(source_dir)
    source.put("mod.py", "committed\n")
    source.git("add", "mod.py")
    source.git("commit", "-qm", "tracked input")
    case = SuiteFences(tmp_path)
    case.git("-c", "protocol.file.allow=always", "submodule", "add", "--", source.repo.as_posix(), "vendor/dependency")
    case.git("commit", "-qm", "add dependency")
    case.git("-C", "vendor/dependency", "update-index", flag, "mod.py")
    case.mode()
    case.script("exit 0\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0
    assert "PUSH_SCOPE_READY" in case.run("WT_PUSH=", "push").stdout

    case.put("vendor/dependency/mod.py", "modified\n")
    assert case.git("status", "--porcelain", "--ignore-submodules=none") == ""
    push = case.run("WT_PUSH=", "push")
    capture = case.run("full-suite.log")
    assert capture.returncode != 0
    assert "uncommitted paths: 'vendor/dependency/mod.py'" in capture.stderr
    assert push.returncode != 0
    assert "uncommitted paths: 'vendor/dependency/mod.py'" in push.stderr


@needs_shell_tools
@pytest.mark.skipif(os.name == "nt", reason="native Windows Git does not track worktree executable bits")
def test_suite_refuses_mode_only_edit_with_filemode_disabled(tmp_path: Path) -> None:
    """Refuse a POSIX executable-bit change even when checkout configuration hides it."""
    case = SuiteFences(tmp_path)
    case.mode()
    case.put("run.sh", "exit 0\n")
    case.git("add", "run.sh")
    case.git("commit", "-qm", "tracked script")
    case.git("config", "core.fileMode", "false")
    case.script("exit 0\n")
    assert case.run("full-suite.log").returncode == 0
    assert case.run("the suite result cannot be recorded").returncode == 0

    (case.repo / "run.sh").chmod(0o755)
    refused = case.run("full-suite.log")
    assert refused.returncode != 0
    assert "uncommitted paths: 'run.sh'" in refused.stderr
