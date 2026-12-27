"""Exercise readiness failure evidence through the audit helper entry point."""

import io
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

import parse_audit_json
import pytest
import run_audit_checks
from _review_repo_builder import commit, git, init_repo

_REAL_RUN = run_audit_checks.run_bounded
_GIT_TOOLS = {"git": "C:/tools/git.EXE", "gh": "C:/tools/gh.EXE"}


@pytest.mark.parametrize(
    ("command", "response", "banner", "reason"),
    [
        pytest.param(("gh", "run"), "exit", "ci-health", "exit 1", id="ci-exit"),
        pytest.param(("gh", "run"), "empty", "ci-health", "empty output", id="ci-empty"),
        pytest.param(("git", "status"), "timeout", "repo-state", "timed out", id="status-timeout"),
        pytest.param(("git", "diff"), "launch", "docs-alignment", "process failed", id="diff-launch"),
        pytest.param(("gh", "auth"), "timeout", "gh-auth", "timed out", id="auth-timeout"),
        pytest.param(("gh", "repo", "view"), "exit", "open-issues-prs", "gh.EXE repo view failed", id="trunk-exit"),
    ],
)
@mock.patch("run_audit_checks.find_on_path", new=_GIT_TOOLS.get)
def test_readiness_read_failure_retains_later_checks(
    workdir: Path,
    capsys: pytest.CaptureFixture[str],
    command: tuple[str, ...],
    response: str,
    banner: str,
    reason: str,
) -> None:
    """A broken read emits a diagnostic in its section, followed by subsequent checks and the end marker."""

    def run(cmd: list[str], *, timeout: int, **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Return controlled CLI data for every call and fail the selected read."""
        cmd = [Path(cmd[0]).stem, *cmd[1:]]
        if tuple(cmd[: len(command)]) == command:
            if response == "timeout":
                raise subprocess.TimeoutExpired(cmd, timeout)
            if response == "launch":
                raise OSError("read process unavailable")
            return subprocess.CompletedProcess(cmd, int(response == "exit"), stdout=b"", stderr=b"")
        if cmd[1:] == ["rev-parse", "--show-toplevel"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{workdir.as_posix()}\n".encode(), stderr=b"")
        outputs = {"auth": "", "log": "abc1234 Later read", "remote": "origin\n", "repo": "main", "rev-parse": "main"}
        stdout = outputs.get(cmd[1], "[]" if cmd[0] == "gh" else "")
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout.encode("utf-8"), stderr=b"")

    with mock.patch("run_audit_checks.run_bounded", side_effect=run, autospec=True):
        run_audit_checks.main(["--range", "v1.0.0..HEAD"])

    out = capsys.readouterr().out
    section = out.split(f"--- check: {banner} ---\n", 1)[1].split("--- check:", 1)[0]
    assert any(line.startswith("check-incomplete:") and reason in line for line in section.splitlines()), section
    assert section.count("[]") == int(banner == "open-issues-prs")
    assert "abc1234 Later read" in out
    assert "--- check: code-signals ---" in out
    assert out.splitlines()[-1] == "--- check: end ---"


@pytest.mark.parametrize(
    ("command", "stderr", "marker"),
    [
        pytest.param(
            ("gh", "issue"), "the 'o/r' repository has disabled issues", "[] (issues disabled", id="issues-off"
        ),
    ],
)
@mock.patch("run_audit_checks.find_on_path", new=_GIT_TOOLS.get)
def test_expected_repository_shape_leaves_checks_complete(
    workdir: Path,
    capsys: pytest.CaptureFixture[str],
    command: tuple[str, str],
    stderr: str,
    marker: str,
) -> None:
    """Issues switched off or a missing origin remote never marks a check incomplete."""

    def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Return controlled CLI data and reject the selected read with its usual message."""
        cmd = [Path(cmd[0]).stem, *cmd[1:]]
        if tuple(cmd[:2]) == command:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=stderr.encode("utf-8"))
        if cmd[1:] == ["rev-parse", "--show-toplevel"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{workdir.as_posix()}\n".encode(), stderr=b"")
        outputs = {"auth": "", "log": "abc1234 Later read", "remote": "origin\n", "repo": "main", "rev-parse": "main"}
        stdout = outputs.get(cmd[1], "[]" if cmd[0] == "gh" else "")
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout.encode("utf-8"), stderr=b"")

    with mock.patch("run_audit_checks.run_bounded", side_effect=run, autospec=True):
        run_audit_checks.main(["--range", "v1.0.0..HEAD"])

    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith(marker) for line in lines), lines
    assert not any(line.startswith("check-incomplete:") for line in lines), lines
    assert not any(line.startswith("check-not-applicable:") for line in lines), lines
    assert lines[-1] == "--- check: end ---"


#: Fields the GitHub CLI accepts for each listing the audit reads, limited to those a release check could need.
_GH_FIELDS = {
    ("pr", "list"): {"number", "title", "isDraft", "reviewDecision", "labels", "state", "url", "headRefName", "author"},
    ("issue", "list"): {"number", "title", "labels", "state", "url", "author"},
    ("run", "list"): {"status", "conclusion", "name", "headSha", "event", "databaseId", "workflowName", "url"},
    ("repo", "view"): {"defaultBranchRef", "nameWithOwner", "url"},
}


@mock.patch("run_audit_checks.find_on_path", new=_GIT_TOOLS.get)
def test_audit_asks_github_only_for_known_fields(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The GitHub CLI rejects a whole listing for one unknown field, which would block every audit with a remote."""
    asked = set()

    def run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Reject an unknown field the way the real client does and answer everything else."""
        cmd = [Path(cmd[0]).stem, *cmd[1:]]
        if cmd[0] == "gh" and "--json" in cmd:
            asked.add(tuple(cmd[1:3]))
            unknown = set(cmd[cmd.index("--json") + 1].split(",")) - _GH_FIELDS[tuple(cmd[1:3])]
            if unknown:
                stderr = f'Unknown JSON field: "{min(unknown)}"'.encode()
                return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=stderr)
        if cmd[1:] == ["rev-parse", "--show-toplevel"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{workdir.as_posix()}\n".encode(), stderr=b"")
        outputs = {"auth": "", "log": "abc1234 Later read", "remote": "origin\n", "repo": "main", "rev-parse": "main"}
        stdout = outputs.get(cmd[1], "[]" if cmd[0] == "gh" else "")
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout.encode("utf-8"), stderr=b"")

    with mock.patch("run_audit_checks.run_bounded", side_effect=run, autospec=True):
        run_audit_checks.main(["--range", "v1.0.0..HEAD"])

    lines = capsys.readouterr().out.splitlines()
    assert not any(line.startswith("check-incomplete:") for line in lines), lines
    assert asked == set(_GH_FIELDS)


#: Real git, no other tool: the readiness check must finish without ``gh``.
_ONLY_GIT = {"git": shutil.which("git")}.get
_only_git_installed = mock.patch.multiple(run_audit_checks, find_on_path=_ONLY_GIT)


@pytest.mark.integration
@_only_git_installed
def test_repository_without_remotes_finishes_local_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A real repository without remotes completes its local audit even when gh is missing."""
    repo = init_repo(tmp_path / "repo")
    start = commit(repo, {"source.py": "old = 1\n"})
    end = commit(repo, {"source.py": "old = 2\n"}, message="local release change")
    monkeypatch.chdir(repo)

    code = run_audit_checks.main(["--range", f"{start}..{end}"])
    out = capsys.readouterr().out

    assert code == 0
    assert all(
        f"--- check: {section} ---\ncheck-not-applicable: no git remotes" in out
        for section in ("gh-auth", "ci-health", "open-issues-prs")
    )
    assert "check-incomplete:" not in out
    assert "local release change" in out
    assert "--- check: code-signals ---" in out
    assert out.splitlines()[-1] == "--- check: end ---"


@pytest.mark.integration
@_only_git_installed
def test_named_remote_keeps_github_auth_requirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A remote with a name other than origin still requires gh authentication."""
    repo = init_repo(tmp_path / "repo")
    git(repo, "remote", "add", "mirror", str(tmp_path / "mirror"))
    monkeypatch.chdir(repo)

    assert run_audit_checks.main(["--range", "HEAD..HEAD"]) == 2
    out = capsys.readouterr().out
    assert "gh not authenticated" in out
    assert "check-not-applicable:" not in out


@pytest.mark.integration
@_only_git_installed
def test_whitespace_remote_name_keeps_github_auth_requirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Git's listing of a configured whitespace-only remote still requires GitHub authentication."""
    repo = init_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "remote. .url")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "unused")

    assert run_audit_checks.main(["--range", "HEAD..HEAD"]) == 2
    out = capsys.readouterr().out
    assert "gh not authenticated" in out
    assert "check-not-applicable:" not in out


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        pytest.param(7, [("manifest", 7), ("export", 4), ("lock", 1)], id="lock-read-expires"),
        pytest.param(
            16,
            [("manifest", 16), ("export", 13), ("lock", 10), ("--locked", 7), ("diff", 4), ("parser", 1)],
            id="parser-expires",
        ),
    ],
)
def test_dependency_scan_shares_deadline_and_retains_readiness_output(
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    seconds: int,
    expected: list[tuple[str, float]],
) -> None:
    """Time spent reading manifests, exporting, scanning and diffing reduces the shared deadline."""
    (workdir / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "1"\n', encoding="utf-8")
    (workdir / "uv.lock").touch()
    installed = {**_GIT_TOOLS, "uv": "C:/tools/uv.EXE", "pip-audit": "C:/tools/pip-audit.EXE"}.get
    monkeypatch.setattr(run_audit_checks, "find_on_path", installed)
    elapsed = 0.0
    deadlines: list[tuple[str, float]] = []
    monkeypatch.setattr(run_audit_checks, "monotonic", lambda: elapsed)
    monkeypatch.setattr(run_audit_checks, "_DEPENDENCY_SCAN_SECONDS", seconds)

    def run(cmd: list[str], *, timeout: float, **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Model successful three-second calls unless the remaining budget cuts one short."""
        nonlocal elapsed
        name = cmd[0] if cmd[0] == sys.executable else Path(cmd[0]).stem
        cmd = [name, *cmd[1:]]
        stdout = b""
        if name == "uv":
            Path(cmd[-1]).write_text('[[packages]]\nname = "requests"\nversion = "2.19.0"\n', encoding="utf-8")
        elif cmd[:2] == ["git", "remote"]:
            stdout = b"origin\n"
        elif cmd[1:] == ["rev-parse", "--show-toplevel"]:
            stdout = f"{workdir.as_posix()}\n".encode()
        elif cmd[:2] == ["git", "rev-parse"]:
            stdout = b"main\n"
        elif cmd[:2] == ["git", "log"]:
            stdout = b"abc1234 Retained release evidence\n"
        elif cmd[:3] == ["gh", "repo", "view"]:
            stdout = b"main\n"
        elif name == "gh":
            stdout = b"[]\n"
        elif cmd[-1] == "--scan-input":
            stdout = b'{"extras": []}'
        elif "--exported-lock" in cmd:
            stdout = b'[["requests", "2.19.0"]]\n'

        if name in {"uv", "pip-audit", sys.executable} or cmd[1:3] == ["diff", "-U2"]:
            stage = cmd[1]
            if name == sys.executable:
                option = cmd[2] if len(cmd) > 2 else ""
                stage = {"--scan-input": "manifest", "--exported-lock": "lock"}.get(option, "parser")
            deadlines.append((stage, timeout))
            elapsed += min(timeout, 3)
            if timeout < 3:
                raise subprocess.TimeoutExpired(cmd, timeout)
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=b"")

    with mock.patch("run_audit_checks.run_bounded", side_effect=run, autospec=True):
        code = run_audit_checks.main(["--range", "v1.0.0..HEAD"])

    out = capsys.readouterr().out
    assert code == 0
    assert deadlines == expected
    assert "abc1234 Retained release evidence" in out
    assert "scan-skipped: dependency scan deadline exceeded" in out
    assert "check-incomplete:" not in out
    assert out.splitlines()[-1] == "--- check: end ---"


@mock.patch("run_audit_checks._MAX_SCAN_FILES", 1)
def test_capped_file_scan_reads_partial(workdir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A scan stopped by its file cap says so in the report output without blocking."""
    (workdir / "a.py").write_text("x = 1\n", encoding="utf-8")
    (workdir / "b.py").write_text("x = 2\n", encoding="utf-8")

    run_audit_checks._grep_code_signals()

    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"scan-partial: {run_audit_checks.SCAN_TRUNCATED_SIGNAL}"]


@mock.patch.object(run_audit_checks, "find_on_path", {"git": "/fake/git", "pip-audit": "/fake/pip-audit"}.get)
@mock.patch.object(run_audit_checks, "_DEPENDENCY_SCAN_SECONDS", 0.3)
@mock.patch.object(run_audit_checks, "monotonic", autospec=True, return_value=0.0)
def test_stalled_manifest_read_preserves_readiness_output(
    clock: mock.Mock, workdir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The dependency deadline stops a stalled manifest reader and still emits the audit end marker.

    The clock stands still, so the reader always starts with the whole section budget as its limit. It would block for
    two minutes, so only that limit can end it.
    """
    (workdir / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    limits = []

    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Replace the manifest reader with a stalled child while supplying local Git evidence."""
        if cmd[-1] == "--scan-input":
            limits.append(kwargs["timeout"])
            return _REAL_RUN([sys.executable, "-c", "import time; time.sleep(120)"], **kwargs)
        if cmd[1:] == ["rev-parse", "--show-toplevel"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{workdir.as_posix()}\n".encode(), stderr=b"")
        stdout = b"abc1234 Retained release evidence\n" if cmd[1] == "log" else b""
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr=b"")

    with mock.patch("run_audit_checks.run_bounded", side_effect=run, autospec=True):
        assert run_audit_checks.main(["--range", "HEAD..HEAD"]) == 0

    out = capsys.readouterr().out
    assert limits == [0.3]
    assert "abc1234 Retained release evidence" in out
    assert "scan-skipped: dependency scan deadline exceeded" in out
    assert out.splitlines()[-1] == "--- check: end ---"


@mock.patch(
    "run_audit_checks._run_pip_audit", return_value=(None, "pip-audit timed out after 120s", None), autospec=True
)
@mock.patch("run_audit_checks.find_on_path", new={"pip-audit": "/fake/pip-audit"}.get)
def test_unrun_dependency_scan_stays_informational(
    scan: mock.MagicMock,
    workdir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A dependency scan that could not run is reported skipped, not as an incomplete readiness read."""
    done = subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")

    with mock.patch("run_audit_checks.run_bounded", return_value=done, autospec=True):
        run_audit_checks._check_code_signals("git", "v1.0.0..HEAD")

    lines = capsys.readouterr().out.splitlines()
    assert "scan-skipped: pip-audit timed out after 120s" in lines
    assert not any(line.startswith("check-incomplete:") for line in lines), lines


@pytest.mark.parametrize("payload", [pytest.param("{}", id="empty-object"), pytest.param("[]", id="bare-list")])
def test_payload_without_dependency_list_is_rejected(
    payload: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A payload naming no dependency list never summarises as a clean scan."""
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))

    assert parse_audit_json.main([]) == 1
    assert capsys.readouterr().out == ""
