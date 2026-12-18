"""Check launch diagnostics, local exemptions and command-line reports on sample plugin sources."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from check_program_launch import main


def _source(root: Path, text: str, relative: str = "demo/bin/tool.py") -> Path:
    """Write a sample in the same directory layout as a plugin."""
    path = root / "plugins" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "source",
    [
        "subprocess.run(['git', 'status'])",
        "subprocess.check_output(('git',))",
        "subprocess.check_call(args='git')",
        "subprocess.call('git')",
        "subprocess.getoutput('git status')",
        "os.system('git status')",
        "os.execvp('git', args)",
        "os.spawnv(os.P_WAIT, 'git', args)",
        "import subprocess as sp\nsp.run('git')",
        "from subprocess import run as start\nstart('git')",
        "cmd: list[str] = ['git']\nsubprocess.run(cmd)",
        "cmd = ('git',)\nsubprocess.run(cmd)",
        "name = 'git'\nos.system(name)",
        "name = 'git'\nsubprocess.run([name])",
        "cmd = 'git'\nif wrap:\n    cmd = program_command(cmd, [])\nsubprocess.run(cmd)",
        "cmd = 'git'\nclass Runner:\n    cmd = build()\n    def run(self):\n        subprocess.run(cmd)",
        "os.spawnv(mode=os.P_WAIT, args=arguments, file='git')",
    ],
)
def test_literal_program_is_reported_at_call(tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str) -> None:
    """Report the launch line even when the literal or function alias is defined earlier."""
    path = _source(tmp_path, source)
    assert main([str(path)]) == 1
    assert f"{path.as_posix()}:{len(source.splitlines())}: bare-program: " in capsys.readouterr().out


@pytest.mark.parametrize(
    "source",
    [
        "subprocess.run(command, timeout=1)",
        "subprocess.check_output(command, timeout=1)",
        "subprocess.check_call(command, timeout=1)",
        "subprocess.call(command, timeout=1)",
        "subprocess.Popen(command)",
        "from subprocess import Popen\nPopen(command)",
        "child.wait(timeout=2)",
        "child.communicate(data, timeout=3)",
    ],
)
def test_unbounded_timeout_includes_manual_process_handling(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], source: str
) -> None:
    """Constructing a process or imposing a direct deadline requires an explicit justification."""
    assert main([str(_source(tmp_path, source))]) == 1
    assert ": unbounded-timeout: " in capsys.readouterr().out


def test_safe_launches_and_reassignments_do_not_inherit_literal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Keep local assignments in scope and ignore the interpreter, command builders and ordinary waits."""
    path = _source(
        tmp_path,
        """\
def unrelated():
    cmd = ["git"]

def launch(cmd):
    subprocess.run(cmd)
    cmd = 'git'
    cmd = program_command(cmd, [])
    subprocess.check_output(cmd)
    subprocess.run([sys.executable, "-V"])
    subprocess.run([launch_command(tool, args)])
    subprocess.run(program_command("git", args))
    os.spawnv(mode=os.P_WAIT, args=["display"], file=resolved)
    run_bounded(command, timeout=1)
    child.wait()
    child.communicate()
""",
    )
    assert main([str(path)]) == 0
    assert "silenced" in capsys.readouterr().out


def test_launch_comment_silences_one_site_only(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Consume each reason once even for a site with two rules, ignoring blank reasons and strings."""
    path = _source(
        tmp_path,
        """\
import shutil as sh
subprocess.run(["tool"], timeout=3)  # launch-ok: fixture process
sh.which("tool")
# launch-ok: host lookup
shutil.which("other"); shutil.which("next")
shutil.which("blank")  # launch-ok:
note = "# launch-ok: string"
os.system("tool")
""",
    )
    assert main(["--json", str(path)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["silenced"] == 2
    assert [(item["line"], item["rule"]) for item in report["findings"]] == [
        (3, "which-lookup"),
        (5, "which-lookup"),
        (6, "which-lookup"),
        (8, "bare-program"),
    ]


def test_list_groups_default_scan_by_plugin_and_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Default discovery includes nested production scripts and excludes tests, private helper copies and docs."""
    monkeypatch.chdir(tmp_path)
    _source(tmp_path, "subprocess.Popen(['tool'])")
    _source(tmp_path, "shutil.which('tool')", "demo/shared/sub/helper.py")
    _source(tmp_path, "os.system('tool')", "next/hooks/hook.py")
    _source(tmp_path, "shutil.which('tool')", "next/scripts/tool.py")
    excluded = _source(tmp_path, "shutil.which('tool')", "demo/bin/_path_executable.py")
    test = _source(tmp_path, "os.system('tool')", "next/hooks/tests/test_tool.py")
    _source(tmp_path, "os.system('tool')", "demo/docs/sample.py")
    assert main(["--list"]) == 1
    output = capsys.readouterr().out
    assert output.index("demo / bare-program") < output.index("demo / unbounded-timeout")
    assert output.index("demo / which-lookup") < output.index("next / bare-program")
    assert "next / which-lookup" in output
    assert output.count(".py:1: ") == 5
    assert main([str(excluded), str(test)]) == 0


def test_invalid_source_does_not_hide_later_findings(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Include parse failures in machine output and keep scanning remaining paths."""
    broken = _source(tmp_path, "def broken(", "demo/bin/broken.py")
    valid = _source(tmp_path, "shutil.which('tool')")
    assert main(["--json", str(broken), str(valid)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert [(issue["path"], issue["rule"]) for issue in report["findings"]] == [
        (broken.as_posix(), "parse-error"),
        (valid.as_posix(), "which-lookup"),
    ]
