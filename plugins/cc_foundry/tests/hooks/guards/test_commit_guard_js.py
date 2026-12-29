"""Subprocess tests for ``hooks/commit-guard.js``.

The hook does NOT gate ``git commit`` at all — commit authorization is
prompt-discipline only (see ``rules/git-commit.md``), no runtime check.
The hook gates only pushes. A regular push runs only by spending a
single-use push token, ``claude-push-approval.json`` in the git common dir,
which ``approval-guard.js`` writes from the user's ``Approve`` to the
``git-push`` question: the token holds the approved branch, HEAD and a
15-minute expiry, never the command. Each test spins up a small disposable git
repo and runs the hook with ``CLAUDE_PROJECT_DIR`` bound to it, as the harness
does.

Behavioural areas covered:

* **Commit passthrough** — ``git commit`` always exits 0, token or not;
  the hook never inspects it.
* **Push gating** — force-push is blocked unconditionally on any branch
  (even with a valid token, even one approving the force command itself); a
  regular push needs a token for the current branch and HEAD, is never
  auto-armed by a ``"push"``-mentioning prompt, and spends the token through
  the library's rename claim, so of concurrent calls exactly one runs. A
  spawned agent's call and a call without ``tool_use_id`` never spend it.
  ``send-pack``/``http-push``, ``subtree … push`` and ``lfs … push`` are
  pushes, any case of the program name; a ``remote-<transport>`` helper, an
  enabling inline ``help.autocorrect`` and an unquoted glob argument read as
  force. A dry run (``--dry-run``, ``-n``) sends nothing: it needs no token.
* **Approved branch only** — a token covers one push of the current branch
  to a configured remote name: ``git push``, ``git push origin``, ``-u``,
  ``origin <branch>``, ``origin HEAD:<branch>``, a substitution printing the
  current branch. Ref deletion, ``--prune``, ``--all``, ``--tags``,
  ``--follow-tags``, another ref, a URL or path destination, a variable, an
  unknown option or abbreviation, ``cd``/``pushd``/``popd``, ``-C``/``GIT_DIR``,
  inline config redirecting the remote, and ``send-pack``/``http-push``/
  ``subtree push`` are never covered: blocked with or without a token, the
  token kept, and the message tells Claude the user runs it by hand.
* **Remote-write family** — ``git push`` and ``git lfs push`` spend one token
  once and are blocked without one.
* **Local Git and remote reads** — with no approval record present, staging,
  merges, cherry-picks, branch/worktree preparation, destructive local
  operations and ``fetch``/``pull``/``ls-remote`` pass both this hook and
  ``gh-write-guard.js``.
* **One push per command** — quoting, redirections, pipes and read-only git
  beside it pass; a second push, a loop, function, ``watch``, or another git
  command that can move HEAD or a branch before the push is blocked and the
  token kept.
* **Fail closed** — an exception anywhere on the push path exits 2, never 1; a
  thrown inspection deadline asks for permission instead.
* **Wipe** — SessionStart and ``/clear`` delete the token, except after a
  compaction, which continues the session; every SessionStart also deletes this
  repository's leftover sentinels of the former mechanism, which no longer
  authorize anything.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from _hook_env import _hook_tmp_base, _symlinks_supported
from _limits import HANG_LIMIT

GIT_UNAVAILABLE = subprocess.run(["git", "--version"], capture_output=True, timeout=HANG_LIMIT).returncode != 0
#: The push token's file name in the git common dir.
PUSH_RECORD = "claude-push-approval.json"
APPROVED = "git push origin main"
GIT_DIAGNOSTICS = Path(__file__).with_name("git-subprocess-diagnostics.js")


_skip_without_symlinks = pytest.mark.skipif(not _symlinks_supported(), reason="requires symbolic link support")

# ── Fixtures ──────────────────────────────────────────────────────────────────


def _git(repo: Path, *args: str) -> str:
    """Run one git command in ``repo`` with a throwaway identity and no ``GIT_*`` steering; return its stdout."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    # No background maintenance: its lock file appears in .git/objects while the template repo is copied.
    proc = subprocess.run(
        ["git", "-c", "user.email=test@test.com", "-c", "user.name=Test", "-c", "maintenance.auto=false", *args],
        cwd=repo,
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=HANG_LIMIT,
        env=env,
    )
    return proc.stdout.strip()


@pytest.fixture(scope="module", name="repo_template")
def _repo_template(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Build once per module a repo on ``main`` with one commit, plus the empty bare repository its remotes will name.

    Both directories are copied for every test: copying a few small files is far cheaper than the git processes that
    build the same state, and nothing in the template is ever modified.
    """
    root = tmp_path_factory.mktemp("repo-template")
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "README.md").write_text("test", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    bare = root / "remote.git"
    _git(root, "init", "--bare", "-b", "main", str(bare))
    return repo, bare


@pytest.fixture(name="git_repo")
def _git_repo(tmp_path: Path, repo_template: tuple[Path, Path]) -> Path:
    """Create a temporary git repo with a per-test unique name on branch ``main`` with one commit.

    The legacy sentinel the hook still wipes is keyed on the repo basename, in a machine-global directory. A fixed-
    length hex suffix keeps each name unique and never a prefix of another, so one pytest-xdist worker's SessionStart
    wipe (``claude-push-auth-<repo>-``) cannot reach a sibling test's file.

    ``origin`` and ``upstream`` name one local bare repository: a token covers a push to a configured remote name only,
    so the plain ``git push origin main`` needs one. The hooks never run a push; the bare repository keeps any stray one
    off the network.
    """
    template_repo, template_bare = repo_template
    repo = tmp_path / f"myrepo-{uuid.uuid4().hex[:12]}"
    bare = tmp_path / "remote.git"
    shutil.copytree(template_repo, repo)
    shutil.copytree(template_bare, bare)
    _git(repo, "remote", "add", "origin", str(bare))
    _git(repo, "remote", "add", "upstream", str(bare))
    return repo


@pytest.fixture(name="legacy_sentinel")
def _legacy_sentinel(git_repo: Path) -> Iterator[Path]:
    """Yield this repo's former push sentinel path, removing any leftover before AND after each test.

    Resolved through ``_hook_tmp_base()`` so the path follows the hook's own ``getSentinelDir()`` on Windows too. The
    name mirrors the former ``toSlug()`` over the repo basename and branch; the basename already slugs to itself.
    """
    path = _hook_tmp_base() / f"claude-push-auth-{git_repo.name}-main"
    path.unlink(missing_ok=True)
    yield path
    path.unlink(missing_ok=True)


def _push_payload(command: str, here: Path, **fields: object) -> dict:
    """Return a PreToolUse(Bash) payload as the harness sends it: a fresh ``tool_use_id`` per call.

    The calling session is the one the token fixtures record approvals for. ``fields`` add or replace payload keys
    (``agent_id``, ``transcript_path``); a value of ``None`` removes the key, so a case can send a call that carries no
    ``tool_use_id``.
    """
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": "sess-grant",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(here),
        "tool_use_id": f"toolu_{uuid.uuid4().hex}",
        **fields,
    }
    return {key: value for key, value in payload.items() if value is not None}


@pytest.fixture(name="guard")
def _guard(
    run_hook: Callable, git_repo: Path, approval_transcript: Callable[[Path], Path]
) -> Callable[..., subprocess.CompletedProcess]:
    """Return a callable running commit-guard on one Bash command in the session project ``git_repo``.

    The payload names the session transcript the token fixtures record the user's answers in, as the harness names
    its own: the spend proves the token through it.
    """

    def _run(
        command: str, cwd: Path | None = None, project: Path | None = None, **fields: object
    ) -> subprocess.CompletedProcess:
        """Run the PreToolUse(Bash) hook with ``cwd`` as the payload and process directory."""
        here = cwd or git_repo
        session = project or git_repo
        fields.setdefault("transcript_path", str(approval_transcript(session)))
        return run_hook(
            "commit-guard.js",
            _push_payload(command, here, **fields),
            cwd=here,
            env_extra={
                "CLAUDE_PROJECT_DIR": str(session),
                "NODE_OPTIONS": (
                    f"{os.environ.get('NODE_OPTIONS', '')} "
                    f"--require {json.dumps(GIT_DIAGNOSTICS.as_posix(), ensure_ascii=False)}"
                ),
            },
        )

    return _run


@pytest.mark.parametrize(
    ("hook", "command", "site", "reason"),
    [
        pytest.param("commit-guard.js", "git push origin main", "main", "git push blocked", id="push-after-read"),
        pytest.param(
            "commit-guard.js", "git push origin main", "pushVerdict", "git push blocked", id="push-before-token"
        ),
        pytest.param("gh-write-guard.js", "gh issue create -t x -b y", "findWrite", "gh write blocked", id="gh-write"),
    ],
)
def test_completed_reading_keeps_token_gate_after_deadline(
    run_hook: Callable, git_repo: Path, tmp_path: Path, hook: str, command: str, site: str, reason: str
) -> None:
    """A clock expiring only at a finished reading cannot replace the write token gate with permission."""
    clock = tmp_path / "clock.cjs"
    clock.write_text(
        f"const site = {json.dumps(site)}; let reads = 0;\n"
        "const clock = (ms) => ({ user: ms * 1000, system: 0 });\n"
        "process.cpuUsage = () => {\n"
        "  const caller = new Error().stack.split('\\n')[3] || '';\n"
        "  if (site === 'main') return clock(caller.includes('at Socket.handlePayload (') && ++reads > 1 ? 2001 : 0);\n"
        "  return clock(caller.includes('at ' + site + ' (') ? 2001 : 0);\n"
        "};\n",
        encoding="utf-8",
    )
    result = run_hook(
        hook,
        _push_payload(command, git_repo),
        cwd=git_repo,
        home=tmp_path,
        env_extra={"CLAUDE_PROJECT_DIR": str(git_repo), "NODE_OPTIONS": f"--require {json.dumps(clock.as_posix())}"},
    )
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert reason in result.stderr
    assert "deadline" not in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("expiry", "reason"),
    [
        pytest.param("git-read", "cannot read for a git invocation", id="during-git-scope-read"),
    ],
)
def test_completed_push_reading_blocks_when_scope_deadline_expires(
    run_hook: Callable, git_repo: Path, tmp_path: Path, expiry: str, reason: str
) -> None:
    """A completed push remains blocked when later scope reading exhausts its own read budget.

    Git discovery has finished, but the clock advances while inspecting the command's Git invocations. The fresh scope-
    reading phase must still fail closed when text inspection itself consumes more than its allotted second.
    """
    clock = tmp_path / "clock.cjs"
    observed = tmp_path / "expired.txt"
    clock.write_text(
        f"const expiry = {json.dumps(expiry)}; const observed = {json.dumps(str(observed))};\n"
        "const fs = require('fs'); const cp = require('child_process');\n"
        "const exec = cp.execFileSync; let expired = false; let reads = 0;\n"
        "Error.stackTraceLimit = 30;\n"
        "const expire = () => { expired = true; fs.writeFileSync(observed, 'expired'); };\n"
        "cp.execFileSync = function(file, args, options) {\n"
        "  const result = exec(file, args, options);\n"
        "  if (expiry === 'remote' && file === 'git' && args[0] === 'remote') expire();\n"
        "  return result;\n"
        "};\n"
        "process.cpuUsage = () => {\n"
        "  const frames = new Error().stack.split('\\n');\n"
        "  if (expiry === 'git-read' && frames[4]?.includes('at findInvocations (') &&\n"
        "      frames.some(frame => frame.includes('at uncoveredProblem (')) && ++reads === 5) expire();\n"
        "  return { user: (expired ? 2001 : 0) * 1000, system: 0 };\n"
        "};\n",
        encoding="utf-8",
    )
    result = run_hook(
        "commit-guard.js",
        _push_payload(APPROVED, git_repo),
        cwd=git_repo,
        home=tmp_path,
        env_extra={"CLAUDE_PROJECT_DIR": str(git_repo), "NODE_OPTIONS": f"--require {json.dumps(clock.as_posix())}"},
    )
    assert observed.read_text(encoding="utf-8") == "expired"
    assert result.returncode == 2, (result.stdout, result.stderr)
    assert reason in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("discovery_ms", [pytest.param(0, id="fast-git"), pytest.param(1500, id="slow-git")])
@pytest.mark.parametrize(
    "command",
    [
        pytest.param(APPROVED, id="literal-branch"),
        pytest.param("git push origin $(git branch --show-current)", id="discovered-branch"),
    ],
)
def test_git_discovery_time_preserves_approved_push(
    run_hook: Callable,
    git_repo: Path,
    tmp_path: Path,
    push_token: Callable,
    approval_transcript: Callable[[Path], Path],
    command: str,
    discovery_ms: int,
) -> None:
    """Slow Git discovery leaves the same push approval verdict as fast Git discovery.

    Real Git subprocesses discover the checkout and remotes. A Node clock preload charges each completed discovery
    1.5 seconds without sleeping, so both literal and substituted branches outlive the initial inspection deadline.
    """
    token = push_token(git_repo)
    clock = tmp_path / "discovery-clock.cjs"
    observed = tmp_path / "discovery-ms.txt"
    clock.write_text(
        "const cp = require('child_process'); const fs = require('fs');\n"
        "const exec = cp.execFileSync; const now = process.cpuUsage; let elapsed = 0;\n"
        f"const delay = {discovery_ms}; const observed = {json.dumps(str(observed))};\n"
        "process.cpuUsage = () => ({ user: now().user + elapsed * 1000, system: 0 });\n"
        "cp.execFileSync = function(file, args, options) {\n"
        "  const result = exec(file, args, options);\n"
        "  if (file === 'git') { elapsed += delay; fs.writeFileSync(observed, String(elapsed)); }\n"
        "  return result;\n"
        "};\n",
        encoding="utf-8",
    )
    result = run_hook(
        "commit-guard.js",
        _push_payload(command, git_repo, transcript_path=str(approval_transcript(git_repo))),
        cwd=git_repo,
        env_extra={"CLAUDE_PROJECT_DIR": str(git_repo), "NODE_OPTIONS": f"--require {json.dumps(clock.as_posix())}"},
    )
    assert int(observed.read_text(encoding="utf-8")) >= discovery_ms
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout == ""
    assert result.stderr == ""
    assert not token.exists()


def test_pathological_text_inspection_still_reaches_deadline(
    run_hook: Callable, git_repo: Path, tmp_path: Path, push_token: Callable
) -> None:
    """A command too costly to inspect still asks permission without spending its push token.

    A long command contains a push followed by repeated shell segments. The clock advances during inspection rather than
    Git discovery, deterministically exhausting the same one-second text budget retained by the guard.
    """
    token = push_token(git_repo)
    clock = tmp_path / "inspection-clock.cjs"
    clock.write_text(
        "let reads = 0; process.cpuUsage = () => ({ user: ++reads * 100000, system: 0 });\n", encoding="utf-8"
    )
    result = run_hook(
        "commit-guard.js",
        _push_payload(APPROVED + "; echo x" * 1000, git_repo),
        cwd=git_repo,
        env_extra={"CLAUDE_PROJECT_DIR": str(git_repo), "NODE_OPTIONS": f"--require {json.dumps(clock.as_posix())}"},
    )
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert decision["permissionDecision"] == "ask"
    assert "command inspection deadline exceeded" in decision["permissionDecisionReason"]
    assert token.exists()


class TestGitDiagnostics:
    """The ``git-subprocess-diagnostics.js`` preload keeps git failures intact while reporting what failed."""

    @pytest.mark.integration
    def test_preserves_failure_and_reports_process_error(self, tmp_path: Path) -> None:
        """A failed real Git discovery retains its exit status and reports the error hidden by the guard.

        Scenario: `git rev-parse` runs in a directory outside any repository. The preload reports args, cwd, status
        and stderr while the failure itself (exit 128) still reaches the caller.
        """
        result = subprocess.run(
            [
                "node",
                "--require",
                str(GIT_DIAGNOSTICS),
                "-e",
                "try { require('child_process').execFileSync('git', ['rev-parse', '--show-toplevel'], "
                "{cwd: process.argv[1], stdio: ['ignore', 'pipe', 'ignore'], timeout: 5000}); } "
                "catch (error) { process.exit(error.status); }",
                str(tmp_path),
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=HANG_LIMIT,
            env={key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")},
        )

        assert result.returncode == 128, result.stderr
        diagnostic = json.loads(result.stderr.removeprefix("Git subprocess failed: ").strip())
        assert diagnostic["args"] == ["rev-parse", "--show-toplevel"]
        assert diagnostic["cwd"] == str(tmp_path)
        assert diagnostic["status"] == 128
        assert diagnostic["signal"] is None
        assert diagnostic["timeout_ms"] == 5000
        assert diagnostic["elapsed_ms"] >= 0
        assert "not a git repository" in diagnostic["stderr"]

    @pytest.mark.parametrize("code", ["ETIMEDOUT", "ENOENT"])
    def test_preserves_spawn_error(self, code: str) -> None:
        """Timeout and spawn errors keep their identity while diagnostics expose the original code.

        Scenario: `execFileSync` throws an error object carrying ETIMEDOUT or ENOENT. The preload logs it and
        rethrows the same object.
        """
        result = subprocess.run(
            [
                "node",
                "-e",
                "const cp = require('child_process'); "
                "const failure = Object.assign(new Error('probe'), {code: process.argv[2], status: null, signal: null}); "
                "cp.execFileSync = () => { throw failure; }; "
                "require(process.argv[1]); "
                "try { cp.execFileSync('git', ['rev-parse'], {timeout: 5000}); } "
                "catch (error) { process.exit(error === failure ? 2 : 3); }",
                str(GIT_DIAGNOSTICS),
                code,
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=HANG_LIMIT,
        )

        assert result.returncode == 2, result.stderr
        diagnostic = json.loads(result.stderr.removeprefix("Git subprocess failed: ").strip())
        assert diagnostic["code"] == code
        assert diagnostic["status"] is None
        assert diagnostic["signal"] is None
        assert diagnostic["timeout_ms"] == 5000


def _event(run_hook: Callable, repo: Path, payload: dict, **env: str) -> subprocess.CompletedProcess:
    """Run a non-tool event payload in ``repo`` as the session project."""
    return run_hook(
        "commit-guard.js", {**payload, "cwd": str(repo)}, cwd=repo, env_extra={"CLAUDE_PROJECT_DIR": str(repo), **env}
    )


#: Marker of the never-covered message: no approval can cover the push, the user runs it.
BY_HAND = "by hand"


_skip_git_unavailable = pytest.mark.skipif(
    GIT_UNAVAILABLE,
    reason="requires functional git (XCode CLI tools or equivalent)",
)


# ── Tests ─────────────────────────────────────────────────────────────────────


@_skip_git_unavailable
class TestCommitGuard:
    """commit-guard.js: push-only token gate; commit is prompt-discipline only."""

    def test_commit_always_passes_through(self, guard: Callable) -> None:
        """Git commit exits 0 unconditionally — the hook never inspects it, no token involved.

        Scenario: no push token exists and the command is a plain commit. Commit authorization is prompt discipline
        only (rules/git-commit.md), so any runtime check here would be a regression.
        """
        result = guard("git commit -m 'test'")

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("rtk git push origin main", id="rtk-argv"),
            pytest.param("rtk summary git push origin main", id="rtk-summary-argv"),
            pytest.param('rtk run -c "git push origin main"', id="rtk-run-c"),
            pytest.param('rtk run --shell bash -c "git push origin main"', id="rtk-run-shell"),
            pytest.param('rtk summary --shell sh "git push origin main"', id="rtk-summary-shell"),
            pytest.param('rtk err --shell sh "git push origin main"', id="rtk-err-shell"),
            pytest.param('rtk test --shell sh "git push origin main"', id="rtk-test-shell"),
            pytest.param("arch -arm64 rtk proxy 'git push origin main'", id="unmodeled-wrapper-bypass"),
            pytest.param("chrt 0 rtk run 'git push origin main'", id="unmodeled-wrapper-run"),
            pytest.param("fd -x rtk proxy 'git push origin main'", id="fd-exec-bypass"),
        ],
    )
    def test_push_behind_an_rtk_runner_is_blocked_like_a_raw_push(self, guard: Callable, command: str) -> None:
        """A push is stopped when rtk carries it, as argv or as a string it hands to a shell.

        Scenario: rtk 1.2.0 runs ``run -c`` and ``summary|err|test --shell`` strings through a shell. The guard reads
        that string like ``sh -c``, so the push needs the same user approval as the raw command.
        """
        result = guard(command)

        assert result.returncode == 2, f"{command!r} was not blocked"

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param('rtk run -c "git status"', id="rtk-run-c"),
            pytest.param('rtk summary --shell sh "git log -1"', id="rtk-summary-shell"),
            pytest.param("rtk git status", id="rtk-argv"),
            pytest.param("rtk run --shell sh -c 'git status'", id="rtk-run-shell-c"),
            pytest.param("rtk bypass git status", id="rtk-bypass-argv"),
            pytest.param("arch -arm64 rtk proxy 'git status'", id="unmodeled-wrapper-bypass"),
            pytest.param("git ls-files | xargs grep -l rtk", id="xargs-search-for-rtk"),
            pytest.param("echo rtk proxy 'git status && git log'", id="print-argument-rtk"),
            pytest.param("rtk bypass $'git\\nstatus'", id="rtk-bypass-newline-words"),
        ],
    )
    def test_a_read_behind_an_rtk_runner_passes(self, guard: Callable, command: str) -> None:
        """A read-only git command carried by rtk is not stopped, so the unwrap adds no new prompt.

        Scenario: the same runner forms carry ``git status`` or ``git log``; the guard reads the inner command and finds
        no push. An ask verdict also exits 0, so the output must hold no permission decision.
        """
        result = guard(command)

        assert result.returncode == 0, result.stderr
        assert "permissionDecision" not in result.stdout, result.stdout

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("rtk bypass 'git --work-tree #x log -1'", id="bypass-comment-word"),
            pytest.param("rtk proxy 'git --work-tree ; log -1'", id="proxy-semicolon-word"),
            pytest.param("printf 'git status' | xargs -I{} rtk bypass '{}'", id="xargs-fed-runner"),
            pytest.param("printf 'git status' | xargs -I % rtk proxy %", id="xargs-plain-token-runner"),
            pytest.param("printf 'git status' | parallel rtk proxy", id="parallel-tail-runner"),
            pytest.param("find . -prune -exec rtk run 'git status' \\;", id="find-exec-runner"),
            pytest.param("printf proxy | xargs -E echo -I % rtk % 'git status'", id="xargs-option-value-named-echo"),
            pytest.param(
                "find p -maxdepth 0 -exec echo {} \\; -exec rtk {} 'git status' \\;", id="find-earlier-clause-echo"
            ),
            pytest.param(
                "find p -maxdepth 0 -name echo -o -exec rtk {} 'git status' \\;", id="find-predicate-operand-echo"
            ),
        ],
    )
    def test_an_rtk_string_it_cannot_read_exactly_asks(self, guard: Callable, command: str) -> None:
        """A string that rtk and a shell split differently is sent to the usual approval instead of read in part."""
        result = guard(command)

        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"

    def test_session_start_deletes_push_token(self, run_hook: Callable, git_repo: Path, push_token: Callable) -> None:
        """SessionStart deletes a pending push token recorded by the same session."""
        token = push_token(git_repo, session_id="owner")

        result = _event(
            run_hook,
            git_repo,
            {"hook_event_name": "SessionStart", "session_id": "owner"},
            CLAUDE_CODE_SESSION_ID="",
        )

        assert result.returncode == 0, result.stderr
        assert not token.exists()

    @pytest.mark.parametrize(
        ("source", "kept"),
        [
            pytest.param("startup", False, id="startup"),
            pytest.param("resume", False, id="resume"),
            pytest.param("clear", False, id="clear"),
            pytest.param("compact", True, id="compact"),
        ],
    )
    def test_session_start_keeps_push_token_only_after_compaction(
        self, run_hook: Callable, git_repo: Path, push_token: Callable, source: str, kept: bool
    ) -> None:
        """A compaction continues the session, so its pending push token stays; every other start deletes it."""
        token = push_token(git_repo, session_id="owner")

        result = _event(
            run_hook,
            git_repo,
            {"hook_event_name": "SessionStart", "source": source, "session_id": "owner"},
            CLAUDE_CODE_SESSION_ID="",
        )

        assert result.returncode == 0, result.stderr
        assert token.exists() == kept

    @pytest.mark.parametrize("token_fixture", ["gh_write_token", "gh_run_token", "gh_api_token"])
    def test_session_start_deletes_gh_tokens(
        self, request: pytest.FixtureRequest, run_hook: Callable, git_repo: Path, token_fixture: str
    ) -> None:
        """SessionStart deletes a pending gh write, gh run or gh api token recorded by the same session.

        Scenario: an approved gh command was never run; the next session must not inherit its approval, whichever of
        the three gh gates recorded it.
        """
        token = request.getfixturevalue(token_fixture)(git_repo, session_id="owner")

        result = _event(
            run_hook,
            git_repo,
            {"hook_event_name": "SessionStart", "session_id": "owner"},
            CLAUDE_CODE_SESSION_ID="",
        )

        assert result.returncode == 0, result.stderr
        assert not token.exists()

    def test_session_start_deletes_legacy_sentinel(
        self, run_hook: Callable, git_repo: Path, legacy_sentinel: Path
    ) -> None:
        """SessionStart deletes this repository's leftover sentinel of the former push mechanism.

        Scenario: a sentinel file of the retired mechanism is left in the temp dir. SessionStart cleans this repo's
        leftover so stale files do not pile up, although none of them authorizes anything any more.
        """
        legacy_sentinel.touch()

        result = _event(run_hook, git_repo, {"hook_event_name": "SessionStart"})

        assert result.returncode == 0, result.stderr
        assert not legacy_sentinel.exists()

    @pytest.mark.parametrize(
        ("prompt", "kept"),
        [
            pytest.param("/clear", False, id="clear-deletes"),
            pytest.param("push this", True, id="other-prompt-keeps"),
        ],
    )
    def test_prompt_wipes_token_only_on_clear(
        self, run_hook: Callable, git_repo: Path, push_token: Callable, prompt: str, kept: bool
    ) -> None:
        """``/clear`` deletes the push token like a new session; any other prompt leaves it alone.

        Scenario: a token is pending and the user submits `/clear` or an ordinary prompt. Only the clear is a session
        boundary, so an ordinary prompt must not cost the user their approval.
        """
        token = push_token(git_repo, session_id="owner")

        result = _event(
            run_hook,
            git_repo,
            {"hook_event_name": "UserPromptSubmit", "prompt": prompt, "session_id": "owner"},
            CLAUDE_CODE_SESSION_ID="sibling",
        )

        assert result.returncode == 0, result.stderr
        assert token.exists() == kept

    def test_force_push_blocked_any_branch(self, guard: Callable) -> None:
        """Force-push with no token → exit 2 with a 'force'/'forbidden' message.

        Scenario: no token at all and a force push. The force ban is unconditional, so the message names the ban
        instead of pointing at the approval question.
        """
        result = guard("git push --force")

        assert result.returncode == 2
        assert "force" in result.stderr
        assert "forbidden" in result.stderr

    @pytest.mark.parametrize(
        ("command", "expected_exit"),
        [
            pytest.param("git $'\\x{70}ush' -f origin main", 0, id="hex-brace-escape-subcommand"),
            pytest.param("$'\\x{67}it' push", 0, id="hex-brace-escape-program"),
            pytest.param('echo "${ git push -f origin main; }"', 0, id="bash-5-3-command-brace-in-double-quotes"),
            pytest.param("cat <<EOF\n${ git push -f origin main; }\nEOF", 0, id="bash-5-3-command-brace-in-heredoc"),
            pytest.param('gh pr view "${|git push -f origin main;}"', 2, id="bash-5-3-value-brace-as-an-argument"),
            pytest.param("$\\\n'\\x67it' push -f origin main", 0, id="continued-ansi-c-program"),
            pytest.param("echo $\\\n'\\''; $'\\x67it' push -f origin main #'", 0, id="continued-ansi-c-quote"),
            pytest.param("cat <<EOF\nEO\\\nF\n$'\\x67it' push -f origin main\nEOF", 0, id="continued-terminator-line"),
        ],
    )
    def test_shell_dependent_quoting_blocked_with_its_own_reason(
        self, guard: Callable, git_repo: Path, push_token: Callable, command: str, expected_exit: int
    ) -> None:
        """Visible force pushes block; other shell-dependent quoting requests permission and keeps the token.

        A plain token scan can identify a force push even when other quoting prevents an exact argv.
        """
        token = push_token(git_repo)

        result = guard(command)

        assert result.returncode == expected_exit, result.stderr
        decision = json.loads(result.stdout or "{}").get("hookSpecificOutput", {})
        assert decision.get("permissionDecision") == ("ask" if expected_exit == 0 else None)
        assert ("cannot read this command exactly" in decision.get("permissionDecisionReason", "")) is (
            expected_exit == 0
        )
        assert (result.stdout == "") is (expected_exit == 2)
        assert ("force-push is forbidden" in result.stderr) is (expected_exit == 2)
        assert (result.stderr == "") is (expected_exit == 0)
        assert token.exists()

    @pytest.mark.parametrize(
        ("command", "construct"),
        [
            pytest.param("echo ${(U)HOME}", "zsh `${(flags)…}` parameter flags", id="zsh-parameter-flag"),
            pytest.param('echo $"x"', 'a `$"…"` locale string', id="locale-string"),
            pytest.param("echo .(e:'date':)", "a `(` group attached to a word", id="code-running-glob-qualifier"),
            pytest.param("echo .(N)(e:'date':)", "a `(` group attached to a word", id="second-glob-qualifier-group"),
        ],
    )
    def test_unreadable_syntax_block_names_the_construct(self, guard: Callable, command: str, construct: str) -> None:
        """Unreadable syntax beside a git read asks permission and names the construct rather than a push.

        A synthetic force reading must never become a force ban when inspection could not determine the argv.
        """
        result = guard(command + "; git status")

        assert result.returncode == 0, result.stderr
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "ask"
        assert construct in decision["permissionDecisionReason"]
        assert result.stderr == ""

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("git push --force", id="force-flag"),
            pytest.param("git push origin +main", id="plus-refspec"),
        ],
    )
    def test_force_push_blocked_even_with_its_own_token(
        self, guard: Callable, git_repo: Path, push_token: Callable, command: str
    ) -> None:
        """A token whose question showed the very force command does NOT authorize it — the force check runs first.

        Any spelling of a non-force push spends a token, so only the order of the checks stops a force push here.
        """
        token = push_token(git_repo, command)

        result = guard(command)

        assert result.returncode == 2
        assert "force-push is forbidden" in result.stderr
        assert token.exists()

    def test_push_blocked_without_token(self, guard: Callable) -> None:
        """Plain push with no token → exit 2; stderr points at the ``git-push`` AskUserQuestion.

        Scenario: a plain push with nothing approved yet. The block tells Claude to ask the user through the
        `git-push` question rather than retry.
        """
        result = guard(APPROVED)

        assert result.returncode == 2
        assert "AskUserQuestion" in result.stderr
        assert "git-push" in result.stderr

    def test_push_allowed_once_and_token_spent(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """The approved command at the approved branch and HEAD → exit 0, and the token is deleted as it is allowed.

        Scenario: the user approved the push of main at the current HEAD. The push runs and the approval is
        consumed in the same call, so it cannot be replayed.
        """
        token = push_token(git_repo)

        result = guard(APPROVED)

        assert result.returncode == 0, result.stderr
        assert not token.exists()

    def test_second_push_after_spending_is_blocked(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """One approval allows one push: the same command again finds no token (a failed push needs a new approval).

        Scenario: the first push consumed the token and the same command is retried, for example after a failed push.
        The approval named one push, so the retry has to ask again.
        """
        push_token(git_repo)
        guard(APPROVED)

        result = guard(APPROVED)

        assert result.returncode == 2
        assert "AskUserQuestion" in result.stderr

    def test_shipped_block_with_comment_runs(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """A shipped block's ``# timeout: N`` comment is no second push: ``git push # timeout: 30000`` runs.

        Scenario: shipped skill blocks end a command with `# timeout: N`, which the harness reads. The guard must not
        count the comment text as a second push.
        """
        push_token(git_repo, question="Command: `git push`\n\nPush main to origin?")

        result = guard("git push # timeout: 30000")

        assert result.returncode == 0, result.stderr

    def test_push_not_auto_armed_by_prompt(self, run_hook: Callable, git_repo: Path) -> None:
        """UserPromptSubmit mentioning 'push' must NOT create a push token.

        Scenario: the user types a prompt that mentions push. Only the `git-push` question answered `Approve` may
        record a token, so no prompt text ever arms one.
        """
        result = _event(run_hook, git_repo, {"hook_event_name": "UserPromptSubmit", "user_message": "push this"})

        assert result.returncode == 0, result.stderr
        assert not (git_repo / ".git" / PUSH_RECORD).exists()

    def test_legacy_sentinel_no_longer_authorizes(self, guard: Callable, legacy_sentinel: Path) -> None:
        """A fresh sentinel of the former mechanism is ignored: without a token the push stays blocked.

        Scenario: a fresh sentinel of the former mechanism exists. Honouring it would let a stale file replace the
        approval question, so the push stays blocked.
        """
        legacy_sentinel.touch()

        result = guard(APPROVED)

        assert result.returncode == 2
        assert "AskUserQuestion" in result.stderr
        assert "touch" not in result.stderr


#: oss:resolve Step 10's former explicit-refspec fallback block, verbatim: one push among reads, a guard and an echo
#: whose text names a push. Its remote and ref are variables, which no token covers (decision "approved branch only"),
#: so Step 10 now hands that push to the user instead of running it.
RESOLVE_FALLBACK = (
    'export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"\n'
    'IFS= read -r FORK_REMOTE < "${TMPDIR:-/tmp}/resolve-fork-remote-${CSID}" 2>/dev/null || FORK_REMOTE=""\n'
    'IFS= read -r HEAD_REF < "${TMPDIR:-/tmp}/resolve-head-ref-${CSID}" 2>/dev/null || HEAD_REF=""\n'
    "# empty refspec → push to wrong ref\n"
    '[ -n "$FORK_REMOTE" ] && [ -n "$HEAD_REF" ] || { echo "⛔ Step 10 fallback: FORK_REMOTE/HEAD_REF unresolved — '
    'refusing explicit-refspec push"; exit 1; }\n'
    'git push "$FORK_REMOTE" HEAD:"$HEAD_REF" # timeout: 30000'
)


@_skip_git_unavailable
class TestOnePushPerCommand:
    """A valid token allows one push of the current branch at the approved HEAD to a configured remote, once.

    Plain spellings spend it: quoting, redirections, pipes, covered options, another configured remote,
    ``HEAD:<branch>`` and a substitution printing the current branch. A command that could push twice — a second push,
    a loop, a function, a repeating runner — or that runs git that can move HEAD or a branch before the push is blocked
    and keeps the token.
    """

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("git push", id="bare"),
            pytest.param("git push origin", id="remote-only"),
            pytest.param("git push -u origin HEAD", id="set-upstream-head"),
            pytest.param("git push origin HEAD:main", id="head-to-branch"),
            pytest.param("git push origin HEAD:refs/heads/main", id="head-to-full-ref"),
            pytest.param("git push origin refs/heads/main:refs/heads/main", id="full-ref-both-sides"),
            pytest.param('git push origin "main"', id="quoted-word"),
            pytest.param("git push origin main 2>&1", id="redirection"),
            pytest.param("git push origin main > push.log", id="redirection-to-file"),
            pytest.param("git push origin main | cat", id="pipe"),
            pytest.param("git push --quiet --atomic -o ci.skip --no-verify origin main", id="covered-options"),
            pytest.param("git push -uq origin main", id="short-cluster"),
            pytest.param("git push origin -- main", id="end-of-options"),
            pytest.param("git -c user.name=x push origin main", id="inline-config-elsewhere"),
            pytest.param("git status && git log -1 --oneline && git push origin main", id="read-only-git-beside"),
            pytest.param("bash -c 'git push origin main'", id="bash-c"),
            pytest.param("GIT push origin main", id="upper-case-program"),
            pytest.param("git lfs push origin main", id="lfs-push"),
            pytest.param('git push -u origin "$(git branch --show-current)"', id="branch-substitution"),
            pytest.param("git push -u origin `git branch --show-current`", id="branch-substitution-backticks"),
            pytest.param('git push origin HEAD:"$(git branch --show-current)"', id="branch-substitution-as-dst"),
            pytest.param('git push origin "$(git rev-parse --abbrev-ref HEAD)"', id="rev-parse-substitution"),
        ],
    )
    def test_plain_spelling_spends_the_token(
        self, guard: Callable, git_repo: Path, push_token: Callable, command: str
    ) -> None:
        """One push of the current branch, from the approved checkout, runs and spends the token.

        Each spelling is one push of the current branch to a configured remote. Quoting, redirections, pipes and a
        branch-name substitution change how it is written, not what it pushes, so none may cost a second approval.
        """
        token = push_token(git_repo)

        result = guard(command)

        assert result.returncode == 0, f"{command!r} was blocked: {result.stderr}"
        assert not token.exists()

    @pytest.mark.parametrize(
        ("command", "reason"),
        [
            pytest.param("git push origin main; git push origin main", "more than one push", id="same-push-twice"),
            pytest.param("git push origin main && git push origin main", "more than one push", id="second-push"),
            pytest.param("git push origin main\ngit push origin main", "more than one push", id="next-line"),
            pytest.param(
                "git push origin main; git commit --allow-empty -m x; git push origin main",
                "more than one push",
                id="push-commit-push",
            ),
            pytest.param("bash -c 'git push origin main; git push'", "more than one push", id="bash-c-twice"),
            pytest.param(
                "git push origin main; git -c alias.q=push q origin main", "more than one push", id="alias-second-push"
            ),
            pytest.param(
                "git push origin main; git lfs push origin main", "more than one push", id="push-then-lfs-push"
            ),
            pytest.param('git push origin "$(git push origin main)"', "more than one push", id="push-in-substitution"),
            pytest.param("for r in a b; do git push origin main; done", "repeats", id="for-loop"),
            pytest.param("while true; do git push; done", "repeats", id="while-loop"),
            pytest.param("f() { git push origin main; }; f; f", "repeats", id="function"),
            pytest.param("watch git push origin main", "repeats", id="watch"),
            pytest.param("foo gh run watch git push origin main", "repeats", id="watch-behind-unmodeled-program"),
            pytest.param("gh run view watch git push origin main", "repeats", id="watch-as-a-later-operand"),
            pytest.param("git commit -m wip && git push origin main", "git commit", id="commit-before"),
            pytest.param(
                "git update-ref refs/heads/main HEAD && git push origin main", "git update-ref", id="update-ref"
            ),
            pytest.param("git checkout other && git push origin HEAD:main", "git checkout", id="checkout-before"),
            pytest.param("git reset --hard HEAD && git push origin main", "git reset", id="reset-before"),
            pytest.param("git config remote.origin.mirror true && git push origin", "git config", id="config-write"),
            pytest.param("git remote set-url origin ../x && git push origin main", "git remote", id="remote-write"),
        ],
    )
    def test_blocked_and_token_kept(
        self, guard: Callable, git_repo: Path, push_token: Callable, command: str, reason: str
    ) -> None:
        """A command that could push more than once, or move HEAD before the push, keeps the token and says why.

        The token names the HEAD the user approved: a commit, reset or checkout earlier in the same command would push
        another commit, so it runs in its own Bash call first and the push needs a new approval.
        """
        token = push_token(git_repo)

        result = guard(command)

        assert result.returncode == 2, f"{command!r} was allowed: {result.stdout}{result.stderr}"
        assert reason in result.stderr
        assert token.exists()

    @pytest.mark.parametrize(
        ("command", "cause"),
        [
            pytest.param('git push origin "$(echo main)"', "substitution", id="other-substitution"),
            pytest.param("git push origin 'main other'", "another ref", id="quoted-space"),
        ],
    )
    def test_block_names_its_real_cause(
        self, guard: Callable, git_repo: Path, push_token: Callable, command: str, cause: str
    ) -> None:
        """One push the lexer's two readings split differently blocks for its own cause, never as a second push.

        The precise and coarse readings split a substitution and a quoted space differently; that difference is no
        second push, so the message must not claim one.
        """
        token = push_token(git_repo)

        result = guard(command)

        assert result.returncode == 2
        assert cause in result.stderr
        assert "more than one push" not in result.stderr
        assert token.exists()

    def test_glob_variant_hits_the_force_ban_first(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """An unquoted glob may expand to a planted ``-f``: it reads as force before the token is even looked up."""
        token = push_token(git_repo)

        result = guard("git push origin ma?n")

        assert result.returncode == 2
        assert "force" in result.stderr
        assert token.exists()


#: Pushes no approval covers (decision "approved branch only"), with the reason each names.
_NEVER_COVERED = [
    pytest.param("git push origin --delete main", "--delete", id="delete-long"),
    pytest.param("git push -d origin main", "-d", id="delete-short"),
    pytest.param("git push origin :main", "deletes", id="empty-source"),
    pytest.param("git push --prune origin", "--prune", id="prune"),
    pytest.param("git push --prune origin 'refs/heads/*:refs/heads/*'", "--prune", id="prune-glob"),
    pytest.param("git push origin --all", "--all", id="all"),
    pytest.param("git push origin --branches", "--branches", id="branches"),
    pytest.param("git push origin --tags", "--tags", id="tags"),
    pytest.param("git push --follow-tags origin main", "--follow-tags", id="follow-tags"),
    pytest.param("git push --del origin main", "--del", id="delete-abbreviated"),
    pytest.param("git push --pru origin", "--pru", id="prune-abbreviated"),
    pytest.param("git push --fol origin main", "--fol", id="follow-tags-abbreviated"),
    pytest.param("git push --d origin main", "--d", id="ambiguous-abbreviation"),
    pytest.param("git push origin other", "another ref", id="other-local-branch"),
    pytest.param("git push origin HEAD:other", "another remote ref", id="head-to-other-branch"),
    pytest.param("git push origin other:main", "another ref", id="other-branch-to-main"),
    pytest.param("git push origin refs/tags/v1", "another ref", id="tag-ref"),
    pytest.param("git push origin 'refs/heads/*:refs/heads/*'", "another ref", id="quoted-glob-refspec"),
    pytest.param("git push origin refs/heads/push", "another ref", id="ref-named-push"),
    pytest.param("git push -u origin feature", "another ref", id="set-upstream-other-branch"),
    pytest.param("git push https://example.invalid/x.git HEAD", "configured remote", id="url-destination"),
    pytest.param("git push ../other HEAD", "configured remote", id="path-destination"),
    pytest.param("git push nowhere main", "configured remote", id="unknown-remote-name"),
    pytest.param("git push --repo=../other main", "--repo", id="repo-option"),
    pytest.param("git push --receive-pack=x origin main", "--receive-pack", id="receive-pack"),
    pytest.param("git push --recurse-submodules=on-demand origin main", "--recurse-submodules", id="submodules"),
    pytest.param('git push "$REMOTE" main', "variable or substitution", id="variable-remote"),
    pytest.param('git push origin "$BRANCH"', "variable or substitution", id="variable-refspec"),
    pytest.param('git push origin HEAD:"$REF"', "variable or substitution", id="variable-dst"),
    pytest.param(RESOLVE_FALLBACK, "variable or substitution", id="oss-resolve-fallback-block"),
    pytest.param("cd ../other && git push origin main", "changes directory", id="cd"),
    pytest.param("(cd ../other && git push origin main)", "changes directory", id="subshell-cd"),
    pytest.param("pushd ../other; git push origin main", "changes directory", id="pushd"),
    pytest.param("popd; git push origin main", "changes directory", id="popd"),
    pytest.param("bash -c 'cd ../x; git push'", "changes directory", id="cd-in-bash-c"),
    pytest.param("command cd ../x && git push", "changes directory", id="command-cd"),
    pytest.param("git -C ../other push origin main", "another repository", id="dash-c"),
    pytest.param("git --git-dir=../other/.git push origin main", "another repository", id="git-dir"),
    pytest.param("git --work-tree ../other push origin main", "another repository", id="work-tree"),
    pytest.param("GIT_DIR=../other/.git git push origin main", "another repository", id="git-dir-variable"),
    pytest.param("git -c remote.origin.pushurl=../x push origin main", "remote.origin.pushurl", id="inline-pushurl"),
    pytest.param("git -c url.../x.pushInsteadOf=../ push origin main", "url.", id="inline-push-instead-of"),
    pytest.param("git -c push.default=matching push origin", "push.default", id="inline-push-default"),
    pytest.param("git --config-env=remote.origin.url=X push origin main", "remote.origin.url", id="config-env"),
    pytest.param(
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.pushurl GIT_CONFIG_VALUE_0=../x git push origin main",
        "GIT_CONFIG",
        id="config-environment",
    ),
    pytest.param("HOME=../elsewhere git push origin main", "HOME", id="home-swaps-global-config"),
    pytest.param("git send-pack origin main", "send-pack", id="send-pack"),
    pytest.param("git http-push https://example.invalid/r.git main", "http-push", id="http-push"),
    pytest.param("git subtree push --prefix=lib origin main", "subtree", id="subtree-push"),
    pytest.param("git lfs push --all origin", "--all", id="lfs-push-all"),
    pytest.param("git lfs push origin other", "another ref", id="lfs-push-other-branch"),
    pytest.param("git push origin '{-f,x}'", "another ref", id="quoted-braces-refspec"),
]


@_skip_git_unavailable
class TestApprovedBranchOnly:
    """A token covers one push of the current branch at the approved HEAD to a configured remote name — nothing else.

    By the user's decision a delete, a prune, every-ref and tag pushes, another ref, a URL or path destination, a
    variable or substitution naming the target, a directory change and the plumbing push programs are never covered:
    with or without a token the guard blocks, keeps the token, and tells Claude the user runs that push by hand.
    """

    @pytest.mark.parametrize(("command", "reason"), _NEVER_COVERED)
    def test_blocked_with_token_kept(
        self, guard: Callable, git_repo: Path, push_token: Callable, command: str, reason: str
    ) -> None:
        """The push names something the approval never covers: exit 2, the reason, the by-hand advice, token kept.

        Scenario: a valid token exists, yet the command pushes something other than the approved branch. The token
        stays intact for the push the user actually approved.
        """
        token = push_token(git_repo)

        result = guard(command)

        assert result.returncode == 2, f"{command!r} was allowed: {result.stdout}{result.stderr}"
        assert reason in result.stderr, result.stderr
        assert BY_HAND in result.stderr
        assert token.exists()

    @pytest.mark.parametrize(("command", "reason"), _NEVER_COVERED)
    def test_blocked_without_token_says_no_question_helps(self, guard: Callable, command: str, reason: str) -> None:
        """Without a token the advice is the same: a ``git-push`` answer would record a token that never fits.

        The scope check runs before the token lookup, so the reason is the push's own. None of these is a force push, so
        the force message must not appear either.
        """
        result = guard(command)

        assert result.returncode == 2
        assert reason in result.stderr, result.stderr
        assert BY_HAND in result.stderr
        assert "AskUserQuestion" not in result.stderr
        assert "force" not in result.stderr


@_skip_git_unavailable
class TestDryRun:
    """``git push --dry-run``/``-n`` sends nothing: it needs no token and never spends one."""

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("git push --dry-run origin main", id="long"),
            pytest.param("git push -n origin main", id="short"),
            pytest.param("git push -nu origin main", id="short-cluster"),
            pytest.param("git push origin main --dry-run", id="after-positionals"),
            pytest.param("git push --dry-run --porcelain origin HEAD", id="porcelain"),
            pytest.param("git push -n -o '#label' origin main", id="quoted-hash-value"),
            pytest.param(r"git push -n -o \#label origin main", id="escaped-hash-value"),
            pytest.param("git lfs push --dry-run origin main", id="lfs"),
        ],
    )
    def test_runs_without_token(self, guard: Callable, command: str) -> None:
        """A dry run passes with no token at all.

        A dry run sends nothing, so asking for an approval would only be noise for the user.
        """
        result = guard(command)

        assert result.returncode == 0, result.stderr

    def test_keeps_a_pending_token(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """A dry run before the real push leaves the user's approval for that push.

        Scenario: the user approved a push and Claude previews it with a dry run first. The preview must not burn the
        approval that the real push needs.
        """
        token = push_token(git_repo)

        result = guard("git push --dry-run origin main")

        assert result.returncode == 0, result.stderr
        assert token.exists()

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("git push --dry-run --no-dry-run origin main", id="negated-later"),
            pytest.param("git push -n -o '#label' --no-dry-run origin main", id="negated-after-quoted-value"),
            pytest.param(r"git push -n -o \#label --no-dry-run origin main", id="negated-after-escaped-value"),
            pytest.param("git push -o n origin main", id="n-is-a-push-option-value"),
            pytest.param("git push -on origin main", id="n-glued-to-push-option"),
            pytest.param("git push --push-option --dry-run origin main", id="dry-run-as-push-option-value"),
            pytest.param("git push --push-o --dry-run origin main", id="abbreviated-value-option"),
            pytest.param('git push --dry-run "$FLAGS" origin main', id="variable-may-undo-it"),
            pytest.param("git push origin -- --dry-run", id="after-end-of-options"),
            pytest.param("git push --dry-run origin main; git push origin main", id="beside-a-real-push"),
            pytest.param("git send-pack --dry-run origin main", id="plumbing"),
        ],
    )
    def test_real_push_is_no_dry_run(self, guard: Callable, command: str) -> None:
        """A spelling that still sends refs is no dry run: without a token it blocks.

        Scenario: each spelling can still send refs: a later `--no-dry-run`, `n` as a push-option value, a variable
        that may undo the flag, a flag after `--`, a real push beside the dry run, or plumbing. None may pass.
        """
        result = guard(command)

        assert result.returncode == 2, f"{command!r} ran as a dry run"


def _finish_guard(proc: subprocess.Popen) -> tuple[int, str, str]:
    """Wait for one spawned commit-guard run and return its exit code, stdout and stderr."""
    proc.wait(timeout=HANG_LIMIT)
    assert proc.stdout is not None
    assert proc.stderr is not None
    return proc.returncode, proc.stdout.read().decode("utf-8"), proc.stderr.read().decode("utf-8")


def _spawn_guard(repo: Path, command: str, tool_use_id: str, transcript: Path) -> subprocess.Popen:
    """Start one commit-guard run on ``command`` without waiting for it, as a parallel tool call reaches the hook."""
    hook = Path(__file__).resolve().parents[3] / "hooks" / "commit-guard.js"
    payload = _push_payload(command, repo, tool_use_id=tool_use_id, transcript_path=str(transcript))
    proc = subprocess.Popen(
        ["node", str(hook)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=repo,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(repo)},
    )
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(payload).encode("utf-8"))
    proc.stdin.close()
    return proc


@_skip_git_unavailable
class TestSpendBoundaries:
    """Who may spend the token and how often: the lead session's own call, once, and only one of concurrent calls."""

    def test_spawned_agent_never_spends(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """A subagent or teammate payload carries ``agent_id``: the user's approval is not its to spend.

        Scenario: a subagent works in the checkout that holds the lead's pending token. The approval belongs to the
        user's conversation with the lead, so only the lead's own calls spend it.
        """
        token = push_token(git_repo)

        result = guard(APPROVED, agent_id="agent-1")

        assert result.returncode == 2
        assert "spawned agent" in result.stderr
        assert token.exists()

    @pytest.mark.parametrize(
        ("token_fields", "call_fields"),
        [
            pytest.param({"question_id": "toolu_never_asked"}, {}, id="question-not-in-transcript"),
            pytest.param({}, {"transcript_path": None}, id="call-names-no-transcript"),
            pytest.param({"session_id": "another-session"}, {}, id="approved-in-another-session"),
            pytest.param({"session_id": None}, {}, id="token-names-no-session"),
            pytest.param({}, {"session_id": None}, id="call-names-no-session"),
        ],
    )
    def test_unproven_token_never_spends(
        self, guard: Callable, git_repo: Path, push_token: Callable, token_fields: dict, call_fields: dict
    ) -> None:
        """A token this session's user is not proven to have approved is kept.

        The spend checks that the user answered ``Approve`` to the very question the token names, in the transcript of
        the calling session, and that the token names that session. A question never asked, no transcript, another
        session or no session on either side buys nothing.
        """
        token = push_token(git_repo, **token_fields)

        result = guard(APPROVED, **call_fields)

        assert result.returncode == 2, result.stderr
        assert "AskUserQuestion" in result.stderr
        assert token.exists()

    def test_call_without_tool_use_id_never_spends(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """The spend is claimed per tool call; a payload naming none cannot claim it and keeps the token.

        Without an id there is nothing to claim the token with, so the guard denies instead of spending it unclaimed.
        """
        token = push_token(git_repo)

        result = guard(APPROVED, tool_use_id=None)

        assert result.returncode == 2
        assert "tool_use_id" in result.stderr
        assert token.exists()

    def test_busy_reservation_denies_without_removing_its_owner(
        self, guard: Callable, git_repo: Path, push_token: Callable
    ) -> None:
        """An occupied reservation denies, retains the token, and permits retry after its owner releases it.

        Scenario: another call holds the spend reservation, a lock file next to the token. The guard denies instead of
        waiting or deleting the lock, and once the owner releases it a retry spends the token normally.
        """
        token = push_token(git_repo)
        reservation = token.with_name(f"{token.name}.spent-lock")
        reservation.write_bytes(b"")

        result = guard(APPROVED)

        assert result.returncode == 2, result.stderr
        assert "EBUSY" in result.stderr
        assert token.exists()
        assert reservation.exists()
        reservation.unlink()
        retried = guard(APPROVED)
        assert retried.returncode == 0, retried.stderr
        assert not token.exists()
        assert not reservation.exists()

    @pytest.mark.parametrize("trial", [pytest.param(n, id=f"trial-{n}") for n in range(1, 6)])
    def test_concurrent_calls_spend_one_token_once(
        self, git_repo: Path, push_token: Callable, approval_transcript: Callable[[Path], Path], trial: int
    ) -> None:
        """Three parallel push calls with one token: exactly one runs.

        Parallel Bash tool calls reach the hook at once. A plain unlink lets every caller "delete" the token on APFS;
        the library's exclusive reservation gives the rename one winner. Several trials prevent an intermittent race
        from passing a single run.
        """
        token = push_token(git_repo)
        transcript = approval_transcript(git_repo)
        procs = [
            _spawn_guard(git_repo, APPROVED, f"toolu_{trial}_{n}_{uuid.uuid4().hex}", transcript) for n in range(3)
        ]

        results = [_finish_guard(proc) for proc in procs]
        codes = sorted(code for code, _, _ in results)
        claims = [p.name for p in token.parent.glob(f"{token.name}.spent-*")]

        assert codes == [0, 2, 2], {"processes": results, "claims": claims}
        assert not token.exists()


def _bash_event(command: str) -> dict:
    """Return a minimal PreToolUse(Bash) payload for ``command``."""
    return {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}


def _run_copied_hook(
    hook: Path, repo: Path, payload: dict, *, bind_project: bool = True
) -> subprocess.CompletedProcess:
    """Run a copied ``commit-guard.js`` in ``repo``, binding ``CLAUDE_PROJECT_DIR`` to it as the harness does."""
    return subprocess.run(
        ["node", str(hook)],
        input=json.dumps(payload),
        cwd=repo,
        capture_output=True,
        encoding="utf-8",
        timeout=HANG_LIMIT,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(repo)} if bind_project else None,
        check=False,
    )


@_skip_git_unavailable
class TestFailClosed:
    """An exception on the push path exits 2: exit 1 is a non-blocking error, which would let the push run."""

    @pytest.fixture
    def throwing_hook(self, tmp_path: Path) -> Path:
        """Copy commit-guard.js with the real lexer and an approval library whose every function throws."""
        hooks = Path(__file__).resolve().parents[3] / "hooks"
        hook = tmp_path / "throwing-hooks" / "commit-guard.js"
        (hook.parent / "lib").mkdir(parents=True)
        hook.write_bytes((hooks / "commit-guard.js").read_bytes())
        for name in ("shell-git.js", "command-classifier.js", "approval-store.js"):
            (hook.parent / "lib" / name).write_bytes((hooks / "lib" / name).read_bytes())
        (hook.parent / "lib" / "approval-grants.js").write_text(
            "module.exports = new Proxy({ SCOPES: [] }, { get: (target, key) => "
            "target[key] ?? (() => { throw new Error('library fault'); }) });\n",
            encoding="utf-8",
            newline="\n",
        )
        return hook

    def test_library_exception_blocks_the_push(self, throwing_hook: Path, git_repo: Path) -> None:
        """A throw while reading the token or the checkout blocks with exit 2 and names the fault.

        Scenario: every function of the approval library throws. A crash would exit 1, which Claude Code treats as
        non-blocking, so the guard must turn the fault into exit 2.
        """
        result = _run_copied_hook(throwing_hook, git_repo, _push_payload(APPROVED, git_repo))

        assert result.returncode == 2, result.stderr
        assert "library fault" in result.stderr


#: The remote writes a token can cover; ``send-pack``, ``http-push`` and ``subtree push`` never are (_NEVER_COVERED).
_REMOTE_WRITES = [
    pytest.param("git push origin main", id="push"),
    pytest.param("git lfs push origin main", id="lfs-push"),
]


@_skip_git_unavailable
class TestRemoteWriteFamily:
    """Every coverable remote write asks: one ``Approve`` token covers exactly one write.

    ``git lfs push`` uploads objects to the remote like any push; before it was read as a push it ran with no token. The
    plumbing programs take a URL or path rather than a configured remote name, and ``subtree push`` sends a split commit
    rather than HEAD, so no token covers them.
    """

    @pytest.mark.parametrize("command", _REMOTE_WRITES)
    def test_blocked_without_token(self, guard: Callable, command: str) -> None:
        """Without a token each remote-write spelling stops at the ``git-push`` question, never at the force ban.

        Scenario: no token. Each spelling is a remote write, so it stops at the approval question; the force ban is
        for force pushes only.
        """
        result = guard(command)

        assert result.returncode == 2, f"{command!r} ran without approval"
        assert "git-push" in result.stderr
        assert "force-push is forbidden" not in result.stderr

    @pytest.mark.parametrize("command", _REMOTE_WRITES)
    def test_token_allows_it_once(self, guard: Callable, git_repo: Path, push_token: Callable, command: str) -> None:
        """A valid token lets the remote write run and is deleted as it is allowed.

        Scenario: the user approved exactly this remote write. It runs and the token is consumed.
        """
        token = push_token(git_repo, command)

        result = guard(command)

        assert result.returncode == 0, f"{command!r} was blocked: {result.stderr}"
        assert not token.exists()

    @pytest.mark.parametrize("command", _REMOTE_WRITES)
    def test_spent_token_allows_no_second_write(
        self, guard: Callable, git_repo: Path, push_token: Callable, command: str
    ) -> None:
        """The same remote write again, after the token was spent, needs a new approval.

        Scenario: the first call consumed the token. The same write again needs a new approval.
        """
        push_token(git_repo, command)
        guard(command)

        result = guard(command)

        assert result.returncode == 2
        assert "git-push" in result.stderr


#: Local Git operations, destructive ones included, and remote reads; none writes to a remote.
_LOCAL_GIT_AND_REMOTE_READS = [
    pytest.param("git add f", id="add"),
    pytest.param("git merge feature", id="merge"),
    pytest.param("git merge --no-ff feature", id="merge-no-ff"),
    pytest.param("git cherry-pick abc", id="cherry-pick"),
    pytest.param("git switch -c x", id="switch-create"),
    pytest.param("git worktree add ../w -b x", id="worktree-add"),
    pytest.param("git reset --hard HEAD~1", id="reset-hard"),
    pytest.param("git clean -fd", id="clean"),
    pytest.param("git branch -D x", id="branch-force-delete"),
    pytest.param("git stash", id="stash"),
    pytest.param("git rebase main", id="rebase"),
    pytest.param("git fetch origin", id="fetch"),
    pytest.param("git pull", id="pull"),
    pytest.param("git ls-remote origin", id="ls-remote"),
]


@_skip_git_unavailable
class TestLocalGitPassesGuards:
    """No PreToolUse guard stops a local Git operation or a remote read when no approval record exists."""

    @pytest.mark.parametrize("hook", ["commit-guard.js", "gh-write-guard.js"])
    @pytest.mark.parametrize("command", _LOCAL_GIT_AND_REMOTE_READS)
    def test_passes_without_any_record(self, run_hook: Callable, git_repo: Path, hook: str, command: str) -> None:
        """The guard exits 0 with no deny and no message on stderr.

        The session project holds no push token and no grant, so nothing here is allowed by a record: only a remote
        write may stop at a guard, and these commands write nothing to a remote. The hooks read the command text and
        never run it; the dummy GitHub host keeps any stray gh call off the network.
        """
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "cwd": str(git_repo),
        }

        result = run_hook(
            hook,
            payload,
            cwd=git_repo,
            env_extra={"CLAUDE_PROJECT_DIR": str(git_repo), "GH_TOKEN": "dummy", "GH_HOST": "x.invalid"},
        )

        assert (result.returncode, result.stderr) == (0, ""), f"{hook} stopped {command!r}"
        assert '"deny"' not in result.stdout


@_skip_git_unavailable
class TestArrayElementAssignment:
    """``NAME[index]=value`` fills an array: shipped blocks use it, and it never hides the command around it."""

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param('A=()\nA[1]=x\ngit status --short "${A[@]}"', id="literal-index"),
            pytest.param('A=(); n=1\nA[n]=$V; n=$((n+1))\ngit status --short "${A[@]}"', id="counter-index"),
        ],
    )
    @pytest.mark.parametrize("hook", ["commit-guard.js", "gh-write-guard.js"])
    def test_filling_array_asks_nothing(self, run_hook: Callable, git_repo: Path, hook: str, command: str) -> None:
        """A block that builds an argument list and runs a local Git read gets no verdict at all."""
        result = run_hook(
            hook,
            {**_bash_event(command), "cwd": str(git_repo)},
            cwd=git_repo,
            env_extra={"CLAUDE_PROJECT_DIR": str(git_repo), "GH_TOKEN": "dummy", "GH_HOST": "x.invalid"},
        )

        assert (result.returncode, result.stderr) == (0, ""), result.stderr
        assert '"ask"' not in result.stdout

    @pytest.mark.parametrize(
        "command",
        [
            pytest.param("A[1]=x git push --force origin main", id="force-push-after-element-prefix"),
            pytest.param("A[1]=x\ngit push --force origin main", id="force-push-on-next-line"),
            pytest.param("A[1]=$(git push --force origin main)", id="force-push-in-element-value"),
        ],
    )
    def test_force_push_beside_element_still_blocked(self, run_hook: Callable, git_repo: Path, command: str) -> None:
        """Reading the element as an assignment still reaches the push written beside or inside it."""
        result = _event(run_hook, git_repo, _bash_event(command))

        assert result.returncode == 2, result.stdout + result.stderr


@_skip_git_unavailable
class TestTokenValidity:
    """Only an unexpired token of a known version and scope, in the session project's own common dir, at the current
    branch and HEAD, is spent."""

    def test_new_commit_blocks(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """A commit made after the approval moves HEAD: the user approved pushing the old one.

        Scenario: the user approved HEAD at commit A, then commit B was made. Pushing B would send unseen work.
        """
        token = push_token(git_repo)
        _git(git_repo, "commit", "--allow-empty", "-m", "later")

        result = guard(APPROVED)

        assert result.returncode == 2
        assert "HEAD moved" in result.stderr
        assert token.exists()

    def test_other_branch_blocks(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """The same push of HEAD on another branch at the same commit is not the approved push.

        ``HEAD`` names whatever branch is checked out, so the refspec rule passes it and the token's branch decides.
        """
        token = push_token(git_repo)
        _git(git_repo, "switch", "-c", "other")

        result = guard("git push origin HEAD")

        assert result.returncode == 2
        assert "the current branch is not the one the push was approved on" in result.stderr
        assert token.exists()

    def test_detached_head_blocks(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """A detached HEAD has no branch to match, even at the approved commit.

        Scenario: HEAD is detached at the approved commit, so there is no branch name to compare with the token's.
        """
        push_token(git_repo)
        _git(git_repo, "switch", "--detach")

        result = guard(APPROVED)

        assert result.returncode == 2
        assert "detached" in result.stderr

    def test_expired_token_blocks_and_is_deleted(self, guard: Callable, git_repo: Path, push_token: Callable) -> None:
        """A token past its 15 minutes is refused and removed, as the former sentinel was on expiry.

        Scenario: the token's expiry lies in the past (approvals last 15 minutes), so it is refused and removed.
        """
        token = push_token(git_repo, expires_at="2000-01-01T00:00:00.000Z")

        result = guard(APPROVED)

        assert result.returncode == 2
        assert "expired" in result.stderr
        assert not token.exists()

    @pytest.mark.parametrize(
        ("overrides", "reason"),
        [
            pytest.param({"version": 3}, "unknown record version", id="unknown-version"),
            pytest.param({"scope": "gh-read"}, "unknown scope", id="other-scope"),
            pytest.param({"answer": "Decline"}, "does not hold answer", id="other-answer"),
            pytest.param({"head": None}, "lacks head", id="missing-head"),
            pytest.param({"branch": None}, "lacks branch", id="missing-branch"),
            pytest.param({"expires_at": "soon"}, "no ISO expires_at", id="malformed-expiry"),
        ],
    )
    def test_malformed_token_blocks(
        self, guard: Callable, git_repo: Path, push_token: Callable, overrides: dict, reason: str
    ) -> None:
        """A token another release wrote, or one hand-edited, fails closed with the reader's reason.

        Scenario: the record has an unknown version or scope, another answer, no head or branch, or an unreadable
        expiry. Every such file is untrusted, so the guard blocks and names the field that failed.
        """
        push_token(git_repo, **overrides)

        result = guard(APPROVED)

        assert result.returncode == 2
        assert reason in result.stderr

    def test_token_of_another_project_blocks(
        self, guard: Callable, git_repo: Path, push_token: Callable, tmp_path: Path
    ) -> None:
        """A push from a checkout outside the session project finds no token there, even holding a valid one.

        Scenario: a checkout outside the session project holds a valid token of its own. Tokens are honoured only for
        the project the session runs in.
        """
        other = tmp_path / "other"
        other.mkdir()
        _git(other, "init", "-b", "main")
        _git(other, "commit", "--allow-empty", "-m", "init")
        _git(other, "remote", "add", "origin", str(tmp_path / "remote.git"))
        push_token(other)

        result = guard(APPROVED, cwd=other, project=git_repo)

        assert result.returncode == 2
        assert "not the session project's" in result.stderr

    @_skip_without_symlinks
    def test_symlinked_token_blocks(
        self, guard: Callable, git_repo: Path, push_token: Callable, tmp_path: Path
    ) -> None:
        """A token path that is a link is refused, so a valid token elsewhere cannot be borrowed through it.

        Scenario: the token path is a symlink to a valid token elsewhere. Skipped on hosts without symlink support.
        """
        real = push_token(git_repo)
        moved = tmp_path / "elsewhere.json"
        real.rename(moved)
        real.symlink_to(moved)

        result = guard(APPROVED)

        assert result.returncode == 2
        assert "symbolic link" in result.stderr

    def test_linked_worktree_checks_its_own_branch(
        self, guard: Callable, git_repo: Path, push_token: Callable, tmp_path: Path
    ) -> None:
        """A linked worktree shares the token but is checked against its own branch, so main's token does not fit.

        Scenario: worktree `wt` on branch `feature` shares the git common dir, and with it the token recorded for main.
        """
        push_token(git_repo)
        worktree = tmp_path / "wt"
        _git(git_repo, "worktree", "add", "-b", "feature", str(worktree))

        result = guard("git push origin HEAD", cwd=worktree)

        assert result.returncode == 2
        assert "the current branch is not the one the push was approved on" in result.stderr


@pytest.fixture(name="worktree")
def _worktree(git_repo: Path, tmp_path: Path) -> Path:
    """Add a linked worktree ``wt`` of ``git_repo`` on branch ``feature``, outside the session's checkout."""
    path = tmp_path / "wt"
    _git(git_repo, "worktree", "add", "-b", "feature", str(path))
    return path


@_skip_git_unavailable
class TestWorktreePush:
    """A push of another checkout of the project is named ``git -C <dir> push``, and the token binds that checkout.

    The Bash cwd stays in the session's checkout (a worktree outside the working directories resets it after every call,
    and ``cd`` is never covered), so the guard reads the branch, HEAD and remotes of the ``-C`` directory.
    """

    def test_approved_worktree_push_is_allowed_from_another_cwd(
        self, guard: Callable, git_repo: Path, push_token: Callable, worktree: Path
    ) -> None:
        """A token for the worktree's branch lets its ``git -C`` push run while the cwd is the main checkout.

        Scenario: the session is in ``git_repo`` on ``main``; the user approved a push of ``feature`` checked out in
        the worktree, and the call names that worktree with ``-C``.
        """
        command = f"git -C {worktree.as_posix()} push origin feature"
        push_token(git_repo, command, branch="feature")

        result = guard(command)

        assert result.returncode == 0, result.stderr

    def test_approval_covers_one_push(
        self, guard: Callable, git_repo: Path, push_token: Callable, worktree: Path
    ) -> None:
        """The token is single use: the same worktree push a second time asks again.

        Scenario: the first ``git -C`` push spends the token, so a repeat finds none.
        """
        command = f"git -C {worktree.as_posix()} push origin feature"
        push_token(git_repo, command, branch="feature")
        guard(command)

        result = guard(command)

        assert result.returncode == 2
        assert "AskUserQuestion" in result.stderr

    def test_worktree_push_needs_the_question_to_name_that_worktree(
        self, guard: Callable, git_repo: Path, push_token: Callable, worktree: Path
    ) -> None:
        """A token approved on a question that never showed the worktree does not cover a ``git -C`` push of it.

        Scenario: the user approved ``git push origin feature`` with no worktree in the question; the push names the
        worktree through ``-C``, so the approval is not the user's selection of it.
        """
        push_token(git_repo, "git push origin feature", branch="feature")

        result = guard(f"git -C {worktree.as_posix()} push origin feature")

        assert result.returncode == 2
        assert "to show that worktree" in result.stderr
        assert "AskUserQuestion" in result.stderr

    def test_question_naming_another_worktree_does_not_cover_a_cwd_push(
        self, guard: Callable, git_repo: Path, push_token: Callable, worktree: Path
    ) -> None:
        """A plain push from the cwd never runs on a question that showed another worktree.

        Scenario: the token's question names the worktree, but the push runs from the main checkout with no ``-C``.
        """
        push_token(git_repo, f"git -C {worktree.as_posix()} push origin main")

        result = guard("git push origin main")

        assert result.returncode == 2
        assert "names another worktree" in result.stderr

    def test_main_checkout_token_does_not_cover_a_worktree_push(
        self, guard: Callable, git_repo: Path, push_token: Callable, worktree: Path
    ) -> None:
        """A token approved for ``main`` never lets the worktree's branch go out through ``-C``.

        Scenario: the pending token names ``main``; the push names the worktree on ``feature``.
        """
        push_token(git_repo)

        result = guard(f"git -C {worktree.as_posix()} push origin feature")

        assert result.returncode == 2
        assert "the current branch is not the one the push was approved on" in result.stderr

    def test_worktree_token_does_not_cover_a_push_from_the_cwd(
        self, guard: Callable, git_repo: Path, push_token: Callable, worktree: Path
    ) -> None:
        """A token approved for the worktree's branch does not cover a plain push of the cwd's branch.

        Scenario: the token names ``feature``; the call has no ``-C`` and runs in ``main``'s checkout.
        """
        push_token(git_repo, f"git -C {worktree.as_posix()} push origin feature", branch="feature")

        result = guard("git push origin main")

        assert result.returncode == 2
        assert "the current branch is not the one the push was approved on" in result.stderr

    @pytest.mark.parametrize(
        ("template", "reason"),
        [
            pytest.param("git -C ../wt push origin feature", "literal absolute path", id="relative-directory"),
            pytest.param("git -C {wt} -C {wt} push origin feature", "another repository", id="second-dash-c"),
            pytest.param("git --git-dir={wt}/.git push origin feature", "another repository", id="git-dir"),
            pytest.param("git -C {wt} --work-tree {wt} push origin feature", "another repository", id="work-tree"),
            pytest.param('git -C "$WT" push origin feature', "literal absolute path", id="variable-directory"),
            pytest.param('git -C "{wt} x" push origin feature', "literal absolute path", id="directory-with-space"),
            pytest.param('git -C "{wt}" push origin feature', "literal absolute path", id="quoted-directory"),
            pytest.param("git -C {wt}\\ x push origin feature", "literal absolute path", id="escaped-space-directory"),
            pytest.param(
                "git -C C:\\Users\\me\\wt push origin feature", "forward slashes", id="windows-backslash-path"
            ),
            pytest.param("git -C {wt} status && git push origin main", "another repository", id="dash-c-on-a-read"),
            pytest.param("cd {wt} && git -C {wt} push origin feature", "changes directory", id="cd-before-dash-c"),
            pytest.param(
                "git -C {wt} -c remote.origin.pushurl=/tmp/evil.git push origin feature",
                "remote.origin.pushurl",
                id="pushurl-config-after-dash-c",
            ),
            pytest.param(
                "git -C {wt} --config-env=remote.origin.pushurl=URL push origin feature",
                "remote.origin.pushurl",
                id="config-env-after-dash-c",
            ),
            pytest.param(
                "git -C {wt} -c remote.origin.push=+feature:main push origin feature",
                "remote.origin.push",
                id="push-refspec-config-after-dash-c",
            ),
            pytest.param(
                "git -C {wt} -c url./tmp/x.pushInsteadOf=a push origin feature",
                "url.",
                id="push-instead-of-after-dash-c",
            ),
            pytest.param("git -C {wt} --namespace=x push origin feature", "another repository", id="namespace"),
            pytest.param("git -C {wt} --exec-path=/tmp/x push origin feature", "another repository", id="exec-path"),
            pytest.param("env -C {wt} git push origin feature", "changes directory", id="env-dash-c"),
            pytest.param("env -i --chdir={wt} git push origin feature", "changes directory", id="env-chdir"),
            pytest.param("sudo -D {wt} git push origin feature", "changes directory", id="sudo-dash-d"),
            pytest.param("chroot {wt} git push origin feature", "changes directory", id="chroot"),
            pytest.param(
                'git -C {wt} push origin "$(git branch --show-current)"',
                "variable or substitution",
                id="branch-substitution-runs-in-the-cwd",
            ),
        ],
    )
    def test_other_spellings_are_never_covered(
        self, guard: Callable, push_token: Callable, git_repo: Path, worktree: Path, template: str, reason: str
    ) -> None:
        """Only one literal absolute ``-C`` directory on the one push is covered; every other way is by hand.

        Scenario: a valid token for ``feature`` is pending; each spelling points git elsewhere, or reads a branch in
        the cwd instead of the worktree, so the guard blocks with the by-hand advice.
        """
        push_token(git_repo, f"git -C {worktree.as_posix()} push origin feature", branch="feature")

        result = guard(template.format(wt=worktree.as_posix()))

        assert result.returncode == 2
        assert reason in result.stderr
        assert "by hand" in result.stderr

    def test_mismatch_reason_names_the_checkout_it_was_read_in(
        self, guard: Callable, git_repo: Path, push_token: Callable, worktree: Path
    ) -> None:
        """A branch mismatch under ``-C`` says which checkout was read and what the approval names.

        Scenario: the pending token names ``main`` (the session's own branch) while the push names the worktree on
        ``feature``, so "the current branch" alone would read as the cwd's.
        """
        push_token(git_repo)

        result = guard(f"git -C {worktree.as_posix()} push origin feature")

        assert f"[in {worktree.as_posix()}]" in result.stderr
        assert "approval names main" in result.stderr

    def test_detached_worktree_is_told_to_check_out_a_branch(self, guard: Callable, worktree: Path) -> None:
        """A detached worktree gets the check-out advice, not a question that could never record.

        Scenario: the worktree's HEAD is detached, so the writer records nothing for it; asking would loop.
        """
        _git(worktree, "switch", "--detach")

        result = guard(f"git -C {worktree.as_posix()} push origin feature")

        assert result.returncode == 2
        assert "check out a named branch" in result.stderr
        assert f"[in {worktree.as_posix()}]" in result.stderr

    def test_branch_checked_out_in_a_worktree_gets_the_dash_c_hint(
        self, guard: Callable, git_repo: Path, push_token: Callable, worktree: Path
    ) -> None:
        """Pushing a worktree's branch from the cwd without ``-C`` is told to add it, not to push by hand.

        Scenario: the user approved the worktree push; the call forgot ``-C``, so the refspec names a branch the cwd
        does not have checked out but a sibling worktree does.
        """
        push_token(git_repo, f"git -C {worktree.as_posix()} push origin feature", branch="feature")

        result = guard("git push origin feature")

        assert result.returncode == 2
        assert f"push it as `git -C {worktree.as_posix()} push" in result.stderr
        assert "AskUserQuestion" in result.stderr

    def test_directory_outside_the_project_is_never_covered(
        self, guard: Callable, git_repo: Path, push_token: Callable, tmp_path: Path
    ) -> None:
        """A ``-C`` directory that is no checkout of the session project is left to the user.

        Scenario: another repository with its own ``feature`` branch; the token approved ``feature`` here, but the
        directory belongs to a different common dir.
        """
        other = tmp_path / "other"
        other.mkdir()
        _git(other, "init", "-b", "feature")
        _git(other, "commit", "--allow-empty", "-m", "init")
        push_token(git_repo, f"git -C {other.as_posix()} push origin feature", branch="feature")

        result = guard(f"git -C {other.as_posix()} push origin feature")

        assert result.returncode == 2
        assert "no checkout of this project" in result.stderr
        assert "by hand" in result.stderr


@_skip_git_unavailable
class TestForcePushSpelling:
    """The force-push block must gate the action, not one spelling of it.

    Each command below reaches the remote with a non-fast-forward update, so each must be blocked even when a valid push
    token is present — the force check runs before the token lookup.
    """

    @pytest.mark.parametrize(
        "option",
        [
            pytest.param("-o +label", id="short-value"),
            pytest.param("--push-option +label", id="long-value"),
            pytest.param("-o+label", id="attached-short-value"),
            pytest.param("--push-option=+label", id="attached-long-value"),
            pytest.param("-o '+label with +suffix'", id="quoted-value"),
            pytest.param("-o example-f", id="short-value-ending-in-f"),
        ],
    )
    def test_push_option_value_is_not_force(self, guard: Callable, option: str) -> None:
        """Git option values are consumed before identifying flags and refspecs on a dry run."""
        result = guard(f"git push -n {option} origin main")

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            "git push --force",
            "git push -f",
            "git push --force-with-lease",
            "git push --force-if-includes origin main",
            "git -C /some/path push --force",
            "git --git-dir=/some/.git push --force",
            "git -c user.name=x push --force",
            "cd /somewhere && git push --force",
            "echo hi; git push --force",
            "git push origin +main",
            "git -C /some/path push origin +main",
            "git push --mirror origin",
            "git push -fu origin main",
            "git push -uf origin main",
            "/usr/bin/git push --force origin main",
            "env git push --force origin main",
            "env -i PATH=/bin git push --force origin main",
            "GIT_TRACE=1 git push --force origin main",
            "echo $(git push --force origin main)",
            pytest.param("{ git push --force; }", id="brace-group"),
            pytest.param("( git push --force )", id="subshell"),
            pytest.param("if true; then git push --force; fi", id="if-then"),
            pytest.param("while true; do git push -f; done", id="loop-body"),
            pytest.param("! git push --force", id="negation"),
            pytest.param("f() { git push -f; }; f", id="function-body"),
            pytest.param("time git push --force", id="time"),
            pytest.param("command git push -f", id="command"),
            pytest.param("nohup git push --force", id="nohup"),
            pytest.param("exec git push -f", id="exec"),
            pytest.param("sudo -u root git push -f", id="sudo-with-option-value"),
            pytest.param("env -u HOME git push --force", id="env-unset-value"),
            pytest.param("echo main | xargs git push -f origin", id="xargs"),
            pytest.param('bash -c "git push -f"', id="bash-c"),
            pytest.param("sh -c 'cd /x && git push --force'", id="sh-c-compound"),
            pytest.param("eval 'git push -f'", id="eval"),
            pytest.param("env -S 'git push -f'", id="env-split-string"),
            pytest.param("bash <<'EOF'\ngit push -f\nEOF", id="heredoc-to-shell"),
            pytest.param('echo "$(git push --force)"', id="substitution-in-double-quotes"),
            pytest.param('git -C "dir with space" push --force', id="quoted-dir-with-space"),
            pytest.param('git -C "a;b" push -f', id="quoted-dir-with-operator"),
            pytest.param("git --future-opt value push -f", id="unknown-global-option-with-value"),
            pytest.param("echo run git push -f", id="unquoted-prose-fails-closed"),
            # S1: the program name ignores case, as macOS and Windows file systems do
            pytest.param("GIT push --force", id="upper-case-git"),
            pytest.param("Git push -f", id="mixed-case-git"),
            pytest.param("/usr/bin/GIT push -f", id="upper-case-git-path"),
            pytest.param("GIT.EXE push -f", id="upper-case-git-exe"),
            # S2: a push under another name
            pytest.param("git -c alias.yolo='push --force' yolo", id="inline-alias-with-force"),
            pytest.param("git -c alias.p=push p -f", id="inline-alias"),
            pytest.param("git -c 'alias.x=!git push -f' x", id="inline-shell-alias"),
            pytest.param("git send-pack --force origin main", id="send-pack-force"),
            pytest.param("git send-pack --mirror origin", id="send-pack-mirror"),
            pytest.param("git http-push --force https://example.invalid/repo main", id="http-push-force"),
            # M3: abbreviations and brace expansion
            pytest.param("git push --mir origin", id="mirror-abbreviated"),
            pytest.param("git push --m origin", id="mirror-one-letter"),
            pytest.param("git push --force-w origin main", id="force-with-lease-abbreviated"),
            pytest.param("git push --for origin main", id="ambiguous-force-prefix"),
            pytest.param("git push {-f,origin} main", id="brace-expanded-flag"),
            pytest.param("git push origin {+,}main", id="brace-expanded-refspec"),
            pytest.param("git {push,} -f", id="brace-expanded-subcommand"),
            pytest.param("{git,} push -f", id="brace-expanded-program"),
            # L1: interpreter code
            pytest.param("python3 -c \"import os; os.system('git push -f')\"", id="python-c"),
            pytest.param("perl -e 'system(\"git push --force\")'", id="perl-e"),
            pytest.param("node -e \"require('child_process').execSync('git push -f')\"", id="node-e"),
            # Scope D: here-strings feed shell source like heredocs, and never swallow the lines after them
            pytest.param("bash <<< 'git push -f'", id="here-string-to-shell"),
            pytest.param('sh <<<"git push origin +main"', id="here-string-glued-refspec"),
            pytest.param("<<< 'git push -f' bash", id="here-string-before-runner"),
            pytest.param("cat <<< hi\ntime git push -f\nhi", id="here-string-then-next-line"),
            # Scope D: inline help.autocorrect runs git's guess for a typo, so any subcommand may push
            pytest.param("git -c help.autocorrect=immediate pussh --force origin main", id="autocorrect-immediate"),
            pytest.param("git -c help.autocorrect=1 pussh origin main", id="autocorrect-delay"),
            pytest.param("time git -c help.autoCorrect=immediate pus -f", id="autocorrect-key-case"),
            pytest.param("git --config-env help.autocorrect=V pussh -f", id="autocorrect-run-time-value"),
            # Scope D: push-family programs; the name is matched lower-cased (macOS runs case variants)
            pytest.param(
                "printf 'push +refs/heads/main:refs/heads/main\\n\\n' | git remote-https origin https://example.invalid/r",
                id="remote-helper-stdin",
            ),
            pytest.param("git remote-http origin http://example.invalid/r", id="remote-helper-http"),
            pytest.param("git remote-ext origin 'ext::sh -c x'", id="remote-helper-ext"),
            pytest.param("git REMOTE-HTTPS origin https://example.invalid/r", id="remote-helper-upper-case"),
            pytest.param("git HTTP-PUSH --force https://example.invalid/repo main", id="http-push-upper-case"),
            pytest.param("git SEND-PACK --force origin main", id="send-pack-upper-case"),
            pytest.param("git subtree push --prefix=docs origin +main", id="subtree-plus-refspec-fails-closed"),
            # Scope D: an unquoted glob may expand to a planted file named like a flag or refspec
            pytest.param("git push origin -?", id="glob-flag"),
            pytest.param("git push origin ?main", id="glob-refspec"),
            # A redirection is never an argument: one before the subcommand no longer reads as the subcommand
            pytest.param("git 2>/dev/null push -f origin main", id="redirection-before-subcommand"),
            pytest.param("git > x push -f origin main", id="separate-redirection-before-subcommand"),
            pytest.param("{ git 2>/dev/null push -f origin main; }", id="grouped-redirection-before-subcommand"),
            pytest.param("echo 'a>'&git push -f origin main", id="quoted-operator-before-background"),
            pytest.param("git -c alias.p='push > -f' p origin main", id="plain-alias-angle-bracket-is-an-argument"),
            # The push words reach git through another command
            pytest.param("echo push -f origin main | xargs -n9 git", id="xargs-supplies-subcommand"),
            pytest.param("echo -f | xargs git push origin main", id="xargs-appends-to-push"),
            pytest.param("echo 'git push -f origin main' | sh", id="echo-piped-to-sh"),
            pytest.param("echo 'git push -f origin main' | xargs -0 sh -c", id="xargs-supplies-sh-c-string"),
            pytest.param("trap 'git push -f origin main' EXIT", id="trap-handler"),
            pytest.param("source /dev/stdin <<< 'git push -f origin main'", id="source-stdin-here-string"),
            pytest.param("printf -v 'a[$(git push -f origin main)]' x", id="printf-v-subscript"),
        ],
    )
    def test_force_push_spellings_blocked_with_token(
        self, guard: Callable, git_repo: Path, push_token: Callable, command: str
    ) -> None:
        """Every force spelling is blocked even with a valid token present.

        Scenario: a valid token exists and each command reaches the remote with a non-fast-forward update by some
        spelling: flags, refspecs, wrappers, aliases, interpreters, helpers, globs, redirections. Force comes first.
        """
        push_token(git_repo)

        result = guard(command)

        assert result.returncode == 2, f"{command!r} was not blocked: {result.stdout}{result.stderr}"
        assert "force" in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            "git push -u origin main",
            pytest.param("{ git push; }", id="brace-group"),
            pytest.param("if true; then git push; fi", id="if-then"),
            pytest.param("time git push", id="time"),
            pytest.param("sudo -u root git push", id="sudo-with-option-value"),
            pytest.param('bash -c "git push origin main"', id="bash-c"),
            pytest.param("git push --no-force-with-lease origin main", id="negated-force-option"),
            pytest.param("GIT push origin main", id="upper-case-git"),
            pytest.param("git -c alias.p=push p origin main", id="inline-alias"),
            pytest.param("cat <<<hi\nsudo GIT push origin main", id="push-after-here-string-line"),
        ],
    )
    def test_non_force_push_spellings_still_need_token(self, guard: Callable, command: str) -> None:
        """A push reached via a chain, a group, a prefix or nested shell source still needs a token.

        ``--no-force-with-lease`` and ``-u`` guard the force test against over-reach: an option that negates a force
        option, and a short option that is not f, must reach the token gate rather than the unconditional force block.
        """
        result = guard(command)

        assert result.returncode == 2, f"{command!r} bypassed the token gate"
        assert "AskUserQuestion" in result.stderr
        assert "force-push is forbidden" not in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            "git -C /some/path push",
            "cd /somewhere && git push",
            "git push --follow-tags origin main",
            pytest.param('git -C "dir with space" push', id="quoted-dir-with-space"),
            pytest.param("git push --fol origin main", id="follow-tags-abbreviated"),
            pytest.param("git send-pack origin main", id="send-pack"),
            pytest.param("git push origin '{-f,x}'", id="quoted-braces-are-a-literal-refspec"),
            pytest.param(
                "python3 -c \"import subprocess; subprocess.run(['git', 'push', 'origin', 'main'])\"", id="python-c"
            ),
            pytest.param("git subtree push --prefix=docs origin main", id="subtree-push"),
            pytest.param("git subtree -P docs push origin main", id="subtree-options-first"),
            pytest.param("git SUBTREE push --prefix=docs origin main", id="subtree-upper-case"),
            pytest.param("git -c alias.s=subtree s push --prefix=docs origin main", id="alias-to-subtree"),
            pytest.param("git push origin '?main'", id="single-quoted-glob-is-literal"),
            pytest.param('git push origin "?main"', id="double-quoted-glob-is-literal"),
            pytest.param("git push origin \\?main", id="escaped-glob-is-literal"),
        ],
    )
    def test_never_covered_spellings_are_no_force_push(self, guard: Callable, command: str) -> None:
        """A push no token covers is still no force push: it blocks with the by-hand advice, never the force ban.

        ``--follow-tags``/``--fol`` contain an f but are no force option; a quoted glob or brace word is a literal
        refspec. They guard the force test against over-reach while the approved-branch rule blocks them.
        """
        result = guard(command)

        assert result.returncode == 2, f"{command!r} bypassed the gate"
        assert BY_HAND in result.stderr
        assert "force-push is forbidden" not in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            "echo hello",
            'echo "pid $$"',
            "git log --oneline",
            "git status",
            "echo 'git push --force'",
            pytest.param('echo "git push --force"', id="double-quoted-text"),
            pytest.param('git log --grep "push --force"', id="quoted-grep-pattern"),
            pytest.param(
                "git commit -m \"$(cat <<'EOF'\nfix: block git push --force bypass\n\nDon't allow it; never git push -f.\n"
                'EOF\n)"',
                id="commit-message-heredoc-naming-force-push",
            ),
            pytest.param("node -e \"const a = []; a.push(1); require('./lib/shell-git.js')\"", id="array-push-in-node"),
            pytest.param("GIT status", id="upper-case-git-non-push"),
            pytest.param("cat <<< 'git push -f'", id="here-string-to-non-runner"),
            pytest.param("git -c help.autocorrect=never pussh origin main", id="autocorrect-never"),
            pytest.param("git -c help.autocorrect=no status", id="autocorrect-no"),
            pytest.param("git remote -v", id="remote-is-not-a-helper"),
            pytest.param("git subtree split --prefix=docs", id="subtree-split"),
            pytest.param("printf '%s\\0' a b | xargs -0 -r git add --", id="oss-resolve-xargs-git-add"),
        ],
    )
    def test_non_push_commands_still_pass(self, guard: Callable, command: str) -> None:
        """Commands that are not a push bypass the gate regardless of token state.

        Quoted text is one word to the lexer, never a command, so ``echo 'git push --force'`` passes. The heredoc case
        is the commit flow this repo uses: a message body naming a force push mid-line, with an apostrophe in it, is
        data — the lexer reads the heredoc as a body, so the fail-closed scan never sees it. A substitution that really
        does run git (``echo $(git push ...)``) is caught, and is covered separately.
        """
        result = guard(command)

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            pytest.param('git push "$FORK_REMOTE" HEAD:"$HEAD_REF"', 2, id="oss-resolve-fork-push"),
            pytest.param('git push -u origin "$(git branch --show-current)"', 0, id="branch-substitution"),
        ],
    )
    def test_push_with_run_time_values_is_no_force_push(
        self, guard: Callable, git_repo: Path, push_token: Callable, command: str, expected: int
    ) -> None:
        """A push whose remote or refspec is expanded at run time is never mistaken for a force push.

        A substitution printing the current branch spends the token; a variable naming the remote or ref may name any
        target, so it is never covered and blocks with the by-hand advice, never at the force block.
        """
        push_token(git_repo)

        result = guard(command)

        assert result.returncode == expected, result.stderr
        assert "force" not in result.stderr


# Deleting a remote ref is no force push, and by the user's decision ("approved branch only") no token covers it: the
# user runs it by hand.
_REF_DELETIONS = [
    pytest.param("git push origin :feature", id="empty-source-refspec"),
    pytest.param("git push --delete origin feature", id="delete-long"),
    pytest.param("git push -d origin feature", id="delete-short"),
    pytest.param("git push --prune origin", id="prune"),
]


@_skip_git_unavailable
class TestRefDeletion:
    """Deleting remote refs is no force push, and no token covers it: the user runs it by hand."""

    @pytest.mark.parametrize("command", _REF_DELETIONS)
    def test_by_hand_never_force_banned(self, guard: Callable, command: str) -> None:
        """Without a token the deletion blocks with the by-hand advice; the force message must not appear.

        The user can still delete a remote ref from their own shell, so the block names that path, never the force ban.
        """
        result = guard(command)

        assert result.returncode == 2
        assert BY_HAND in result.stderr
        assert "force" not in result.stderr

    @pytest.mark.parametrize("command", _REF_DELETIONS)
    def test_token_never_spent(self, guard: Callable, git_repo: Path, push_token: Callable, command: str) -> None:
        """Even a token whose question showed the very deletion is not spent on it: it covers the branch push only.

        Scenario: the user answered `Approve` to a question that showed the deletion itself. Approvals cover the
        branch push only, so the deletion stays the user's own command.
        """
        token = push_token(git_repo, command)

        result = guard(command)

        assert result.returncode == 2
        assert BY_HAND in result.stderr
        assert token.exists()


@_skip_git_unavailable
class TestMissingLibrary:
    """Without a library the guard cannot parse a command or read a token, so it blocks every push-looking one."""

    @pytest.fixture
    def bare_hook(self, tmp_path: Path) -> Path:
        """Copy commit-guard.js to a directory with no ``lib/`` beside it, as a broken install would leave it."""
        hook = tmp_path / "bare-hooks" / "commit-guard.js"
        hook.parent.mkdir()
        hook.write_bytes((Path(__file__).resolve().parents[3] / "hooks" / "commit-guard.js").read_bytes())
        return hook

    @pytest.fixture
    def lexer_only_hook(self, bare_hook: Path) -> Path:
        """Give the copied hook the lexer and the command classifier but not the approval store or its backend."""
        lib = bare_hook.parent / "lib"
        lib.mkdir()
        source = Path(__file__).resolve().parents[3] / "hooks" / "lib"
        for name in ("shell-git.js", "command-classifier.js"):
            (lib / name).write_bytes((source / name).read_bytes())
        return bare_hook

    @pytest.mark.parametrize(
        "command",
        [
            "git push origin main",
            "{ git push; }",
            "GIT PUSH origin main",
            "git send-pack origin main",
            "git remote-https origin https://example.invalid/r",
            "git status",
            "git remote -v",
        ],
    )
    def test_push_fails_closed(self, bare_hook: Path, git_repo: Path, command: str) -> None:
        """A missing lexer requests permission for every named git command, including reads.

        Scenario: the hook runs from a directory with no `lib/`, so it cannot lex the command. Every push-looking
        command asks while unrelated commands pass.
        """
        result = _run_copied_hook(bare_hook, git_repo, _bash_event(command), bind_project=False)

        assert result.returncode == 0, result.stderr
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "ask"
        assert "shell-git.js" in decision["permissionDecisionReason"]

    @pytest.mark.parametrize(
        ("command", "expected"),
        [
            pytest.param("git push origin main", 2, id="push-blocked"),
            pytest.param("git status", 0, id="non-push-passes"),
        ],
    )
    def test_token_unreadable_fails_closed(
        self, lexer_only_hook: Path, git_repo: Path, push_token: Callable, command: str, expected: int
    ) -> None:
        """With the lexer but no approval-record library, even a valid token cannot be read: every push blocks.

        Scenario: the lexer is present but the approval library is not, so a token exists yet cannot be read.
        """
        push_token(git_repo)

        result = _run_copied_hook(lexer_only_hook, git_repo, _bash_event(command))

        assert result.returncode == expected, result.stderr
        assert ("approval store" in result.stderr) == (expected == 2)
