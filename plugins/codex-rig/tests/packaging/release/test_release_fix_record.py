"""Run the shipped release fix record the way the release skill does, with GitHub behind the guarded reader."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from _modules import load_module, load_module_scoped

SHARED = Path(__file__).resolve().parents[3] / "shared"
PR_URL = "https://github.com/acme/demo/pull/7"


def _git(root: Path, *args: str) -> str:
    """Run Git in a throwaway repository with a fixed identity."""
    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false")
    done = subprocess.run(
        ["git", *identity, "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", check=True
    )
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Provide a repository with one commit on ``main`` and a remote-tracking branch for it."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "--quiet", "--initial-branch=main")
    (root / "io.py").write_text("old\n", encoding="utf-8", newline="\n")
    _git(root, "add", "io.py")
    _git(root, "commit", "--quiet", "-m", "base")
    _git(root, "remote", "add", "origin", "https://github.com/acme/demo.git")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return root


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch) -> tuple[ModuleType, list[list[str]], dict[str, Any]]:
    """Load the script with a reader that answers from a dictionary, and return the commands the reader received."""
    module = load_module_scoped("codex_rig_release_fix_plan", SHARED / "release_fix_plan.py", monkeypatch)
    commands: list[list[str]] = []
    answers: dict[str, Any] = {}
    real = module._run

    def run(program: str, args: list[str], *rest: Any) -> tuple[int, str, str]:
        """Answer the guarded reader; let Git run and refuse a direct ``gh`` call."""
        assert program != "gh", "GitHub was read without the guarded reader"
        if program != sys.executable:
            return real(program, args, *rest)
        commands.append(args)
        out, command = Path(args[args.index("--out") + 1]), args[args.index("--") + 1 :]
        if command[1] not in answers:
            return 2, "", "github-read:network"
        out.write_text(json.dumps(answers[command[1]]), encoding="utf-8")
        return 0, "", ""

    monkeypatch.setattr(module, "_run", run)
    return module, commands, answers


def _documented(command: str, values: dict[str, str]) -> list[str]:
    """Return one command as the release skill documents it, with its placeholders filled in."""
    text = (SHARED.parent / "skills/release/release-findings.md").read_text(encoding="utf-8")
    form = next(line for line in text.splitlines() if line.startswith(f"| `{command} ")).split("`")[1].split(" [")[0]
    for name, value in values.items():
        form = form.replace(name, value)
    assert "<" not in form, form
    return shlex.split(form)


def test_documented_commands_let_a_review_finish(
    repo: Path, record: tuple[ModuleType, list[list[str]], dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    """The run commands of the skill record a baseline, so the next run reads only later commits."""
    module, _, _ = record
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "--quiet", "-b", "release")
    values = {
        "<audit or prepare>": "audit",
        "<version>": "1.1.0",
        "<run directory>": "run",
        "<step after the pin>": "04",
    }

    def run(*args: str) -> list[str]:
        """Run one record command on the release branch and return its lines."""
        assert module.main([*args, "--branch", "release", "--repo-root", str(repo)]) == 0
        return capsys.readouterr().out.splitlines()

    def pin(text: str) -> tuple[str, str]:
        """Commit a change, begin and pin a run, and return the head with its ``REVIEW=`` line."""
        (repo / "io.py").write_text(text, encoding="utf-8", newline="\n")
        _git(repo, "commit", "--quiet", "-a", "-m", "change")
        head = _git(repo, "rev-parse", "HEAD")
        run(*_documented("begin", values))
        lines = run(*_documented("pin", {**values, "<base>": base, "<head>": head}))
        return head, next(line for line in lines if line.startswith("REVIEW="))

    first, review = pin("one\n")
    assert review == f"REVIEW=full\t{base}..{first}"
    assert run("reviewed") == [f"REVIEWED={base}..{first}"]
    second, review = pin("two\n")
    assert review == f"REVIEW=delta\t{first}..{second}"


def test_repository_is_read_through_guarded_reader(
    repo: Path,
    record: tuple[ModuleType, list[list[str]], dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The pull-request targets come from a command that the shipped reader accepts as read-only."""
    module, commands, answers = record
    answers["repo"] = {
        "nameWithOwner": "acme/demo",
        "defaultBranchRef": {"name": "main"},
        "url": "https://github.com/acme/demo",
    }
    head = _git(repo, "rev-parse", "HEAD")

    assert module.main(["targets", "--branch", "main", "--end", head, "--repo-root", str(repo)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "REPO=acme/demo",
        "REMOTE=origin",
        f"TARGET=main\t{head}\t0\tdefault",
    ]
    reader = load_module("codex_rig_github_read", SHARED / "github_read.py")
    assert Path(commands[0][0]) == SHARED / "github_read.py"
    assert reader.is_read_only_gh_command(commands[0][commands[0].index("--") + 1 :])


def test_enterprise_host_offers_no_pull_request_route(
    repo: Path,
    record: tuple[ModuleType, list[list[str]], dict[str, Any]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The guarded reader cannot read pull requests there, so the route is refused before anybody opens one."""
    module, _, answers = record
    answers["repo"] = {
        "nameWithOwner": "acme/demo",
        "defaultBranchRef": {"name": "main"},
        "url": "https://git.example.com/acme/demo",
    }
    head = _git(repo, "rev-parse", "HEAD")

    assert module.main(["targets", "--branch", "main", "--end", head, "--repo-root", str(repo)]) == 1

    assert "github.com only, not on git.example.com; fix in place" in capsys.readouterr().out


def test_fix_from_pull_request_uses_codex_worktree_and_reader(
    repo: Path,
    record: tuple[ModuleType, list[list[str]], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A fix starts in the ignored Codex directory, and an unreadable pull request stays unknown instead of unmerged."""
    module, commands, answers = record
    head = _git(repo, "rev-parse", "HEAD")

    def run(command: str, *extra: str) -> list[str]:
        """Run one command for ``main`` and return its report lines."""
        assert module.main([command, "--branch", "main", "--repo-root", str(repo), *extra]) == 0
        return capsys.readouterr().out.splitlines()

    run("begin", "mode=audit")
    run("pin", "--end", head)
    rows = repo.parent / "rows.json"
    finding = {"class": "release", "severity": "high", "issue": "wrong text", "location": "io.py:1"}
    rows.write_text(json.dumps([finding]), encoding="utf-8")
    assert run("save", "--findings", str(rows)) == ["ID=R1\twrong text"]
    fixes = Path(run("add")[-1].removeprefix("SET="))
    plan = {
        "version": "v1.0.0",
        "route": "one-pr",
        "end": head,
        "target": "main",
        "remote": "origin",
        "selected": ["R1"],
        "lead": [],
        "packages": [{"slug": "io", "findings": ["R1"], "files": ["io.py"]}],
    }
    (fixes / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setattr(module, "_remote_names", lambda *_: set())  # the remote of this test does not exist
    _, branch, tree, _ = run("start", "--worktrees", ".reports/codex/release-worktrees")[0].split("\t")
    assert Path(tree).is_relative_to(repo.resolve() / ".reports" / "codex")

    (Path(tree) / "io.py").write_text("fixed\n", encoding="utf-8", newline="\n")
    _git(Path(tree), "commit", "--quiet", "-am", "fix io")
    tip = _git(Path(tree), "rev-parse", "HEAD")
    assert run("verify", "--slug", "io", "--commit", tip) == [f"VERIFIED=io\t{tip}"]
    (fixes / "prs.tsv").write_text(f"io\t{PR_URL}\n", encoding="utf-8")

    assert f"STATE=io\tunknown\t{PR_URL} could not be read: github-read:network" in run("show")
    answers["pr"] = {
        "state": "OPEN",
        "mergeCommit": None,
        "headRefName": branch,
        "baseRefName": "main",
        "headRefOid": tip,
        "commits": [{"oid": tip}],
    }
    assert f"STATE=io\twaiting\t{PR_URL} is not merged (state OPEN)" in run("show")
    reader = load_module("codex_rig_github_read", SHARED / "github_read.py")
    assert reader.is_read_only_gh_command(commands[-1][commands[-1].index("--") + 1 :])
