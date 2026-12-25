"""Tests for ``bin/release_setup.py``.

Git subprocess calls are replaced by a sequential fake that returns pre-configured ``(returncode, stdout)`` pairs in
call order: the stable-branch path makes 3 git calls and the fallback path 8. Two scenarios stay real because the real
tool is their contract: a detached ``HEAD`` in a scratch repository, and the SKILL.md setup block run through Bash.

Output is written below ``${TMPDIR}/release-setup-<CSID>``; an autouse fixture redirects ``TMPDIR`` to ``tmp_path``. The
``conftest.py`` autouse fixture strips ``CLAUDE_CODE_SESSION_ID`` and ``CSID``, so ``<CSID>`` resolves to the literal
``"shared"`` fallback here.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import Any
from unittest import mock

import pytest
import release_setup as rs
import resolve_shared_path as rsp
from _oss_shell_plugin import render_shell
from _skill_source import read_skill_source

_PLUGIN = Path(__file__).resolve().parents[2]
_CYGPATH = r"C:\Program Files\Git\usr\bin\cygpath.EXE"
_SKILL = _PLUGIN / "skills/release/SKILL.md"
_SETUP_ANCHOR = "Extracted to `bin/release_setup.py`"
_STABLE_KEYS = ("SKILL_DIR", "REPO_ROOT", "BRANCH", "BRANCH_REF", "BRANCH_KEY", "DATE", "LAST_TAG")
_ALL_KEYS = (*_STABLE_KEYS, "CHERRY_PICK_SUBJECTS", "SOURCE_TAG_REF", "SHIPPED_ELSEWHERE_TAGS")
#: Git answers for the fallback path: no first-parent tag, so the last tag comes from the merge-base ancestor.
_FALLBACK_GIT = (
    (0, "/repo"),  # rev-parse --show-toplevel
    (0, "main"),  # branch --show-current
    (1, ""),  # describe --first-parent -> no branch tag
    (0, "v0.9.0"),  # describe -> source tag
    (0, "abc123"),  # rev-list -n1 refs/tags/v0.9.0
    (0, "def456"),  # merge-base
    (0, "v0.8.0"),  # describe def456 -> last tag
    (0, "cp1\ncp2"),  # git log v0.8.0..v0.9.0
)
_skip_without_symlinks = pytest.mark.skipif(
    sys.platform == "win32", reason="symlink and POSIX ownership semantics; Windows has no equivalent sentinel exposure"
)


@pytest.fixture(autouse=True)
def _isolated_tmpdir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point ``TMPDIR`` at ``tmp_path`` so no test writes sentinels into the machine's real temp directory."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))


@pytest.fixture(autouse=True)
def _stub_plugin_dir_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the install-registry subprocess out of the faked git call sequence.

    The real resolver shells out to the registry helper, which would consume entries of the sequential git fake and
    answer from the developer's real install. Resolver tests below swap the real function back in.
    """
    monkeypatch.setattr(rs, "resolve_plugin_dir", lambda *_args, **_kwargs: ("plugins/cc_oss/skills/release", 3))


@pytest.fixture
def out_dir(tmp_path: Path) -> Path:
    """Return the session-scoped directory ``release_setup`` publishes its key files into."""
    return tmp_path / "release-setup-shared"


@pytest.fixture
def git_sequence(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[list[str]]]:
    """Return a function that installs a sequential git fake and yields the recorded argv lists.

    Calls beyond the configured outcomes answer ``(0, "")`` so an extra git call surfaces as a wrong value, not a crash.
    """

    def install(*outcomes: tuple[int, str]) -> list[list[str]]:
        """Replace ``run_bounded`` and ``find_on_path`` inside ``release_setup`` with the sequential fake."""
        recorded: list[list[str]] = []
        real_run = rs.run_bounded

        def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
            """Return the next configured outcome for the recorded git command."""
            if Path(cmd[0]).stem == "cygpath":
                # Native Windows converts published paths through cygpath; only git answers come from the sequence.
                return real_run(cmd, **_kwargs)
            idx = len(recorded)
            recorded.append(list(cmd))
            returncode, stdout = outcomes[idx] if idx < len(outcomes) else (0, "")
            return subprocess.CompletedProcess(cmd, returncode, stdout=stdout.encode())

        monkeypatch.setattr(rs, "run_bounded", fake_run)
        monkeypatch.setattr(rs, "find_on_path", lambda _: "/fake/git")
        return recorded

    return install


@pytest.fixture
def run_stable(git_sequence: Callable[..., list[list[str]]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Return a function running ``main`` on the 3-call stable path and yielding the output directory.

    ``branch`` and ``tag`` choose the faked git answers; ``root`` overrides the ``TMPDIR`` the sentinels land under.
    """

    def run(branch: str = "main", tag: str = "v1.0.0", root: Path = tmp_path) -> Path:
        """Run ``release_setup.main`` once and return ``release-setup-shared`` below ``root``."""
        monkeypatch.setenv("TMPDIR", str(root))
        git_sequence((0, "/repo"), (0, branch), (0, tag))
        assert rs.main([]) == 0
        return root / "release-setup-shared"

    return run


class TestGitBashPaths:
    """Native Windows Python and Git Bash must agree on where sentinel paths point."""

    @mock.patch("release_setup.run_bounded", autospec=True)
    @mock.patch("_path_executable.find_on_path", new={"cygpath": _CYGPATH}.get)
    @mock.patch.object(sys, "platform", "win32")
    def test_temp_dir_converts_posix_tmpdir(self, mock_run: mock.Mock, monkeypatch: pytest.MonkeyPatch) -> None:
        """A Git Bash ``TMPDIR`` is converted to a native drive path through ``cygpath -w``.

        On Windows the shell hands native Python a POSIX path such as ``/c/Users/...``; writing there would land the
        sentinels where Git Bash never reads them.
        """
        monkeypatch.setenv("TMPDIR", "/c/Users/test/AppData/Local/Temp")
        mock_run.return_value = subprocess.CompletedProcess([], 0, stdout=b"C:\\Users\\test\\AppData\\Local\\Temp\n")

        resolved = rs._native_temp_dir()

        assert str(resolved) == "C:\\Users\\test\\AppData\\Local\\Temp"
        mock_run.assert_called_once_with([_CYGPATH, "-w", "/c/Users/test/AppData/Local/Temp"], timeout=30)

    @mock.patch("release_setup.run_bounded", autospec=True)
    @mock.patch("_path_executable.find_on_path", new={"cygpath": _CYGPATH}.get)
    @mock.patch.object(sys, "platform", "win32")
    def test_shell_path_converts_drive_path(self, mock_run: mock.Mock) -> None:
        """A native drive path is emitted in Git Bash syntax through ``cygpath -u``.

        The setup output is read back by Bash, so a path written by native Python must be readable there.
        """
        mock_run.return_value = subprocess.CompletedProcess([], 0, stdout=b"/c/Users/test/plugin\n")

        converted = rs._shell_path("C:\\Users\\test\\plugin")

        assert converted == "/c/Users/test/plugin"
        mock_run.assert_called_once_with([_CYGPATH, "-u", "C:\\Users\\test\\plugin"], timeout=30)


class TestStableBranch:
    """The stable path (first-parent tag found) publishes one file per key below the session directory."""

    @pytest.mark.parametrize("key", _ALL_KEYS)
    def test_writes_each_key_file_with_trailing_newline(self, run_stable: Callable[..., Path], key: str) -> None:
        """Every key file exists and ends with a newline.

        Consumers read these files with ``IFS= read -r VAR < file || VAR=""``; a file with no trailing newline makes
        ``read`` return non-zero on EOF, which fires the ``||`` fallback and silently clobbers the just-read value back
        to empty.
        """
        out_dir = run_stable()

        assert (out_dir / key).read_text(encoding="utf-8").endswith("\n")

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            pytest.param("LAST_TAG", "v2.3.1\n", id="last-tag-from-first-parent-describe"),
            pytest.param("SOURCE_TAG_REF", "\n", id="source-tag-empty"),
            pytest.param("BRANCH", "main\n", id="branch-name"),
            pytest.param("REPO_ROOT", "/repo\n", id="repo-root-from-toplevel"),
        ],
    )
    def test_key_file_content(self, run_stable: Callable[..., Path], key: str, expected: str) -> None:
        """The stable path publishes the first-parent tag as ``LAST_TAG`` and leaves ``SOURCE_TAG_REF`` empty.

        Git answers ``/repo``, ``main`` and ``v2.3.1`` for the three calls; each value must land in its own key file.
        """
        out_dir = run_stable(tag="v2.3.1")

        assert (out_dir / key).read_text(encoding="utf-8") == expected


class TestShippedElsewhereTags:
    """Stable tags cut off HEAD's ancestry are published so Gather can subtract what they already shipped."""

    @pytest.mark.parametrize(
        ("all_tags", "unmerged", "ancestor_codes", "expected"),
        [
            pytest.param(
                "1.11.2\n1.11.1\n1.11.0\n1.10.0",
                "1.11.2\n1.11.1",
                (0, 0),
                "1.11.2 1.11.1\n",
                id="maintenance-branch-tags-newest-first",
            ),
            pytest.param("1.11.1\n1.11.0", "1.11.1", (1,), "\n", id="tag-not-descending-from-baseline-skipped"),
            pytest.param("1.12.0rc1\n1.11.0", "1.12.0rc1", (), "\n", id="prerelease-tag-skipped"),
            pytest.param("1.11.1\n1.11.0", "", (), "\n", id="tag-reachable-from-head-skipped"),
            pytest.param("2.0.0\n1.10.0", "2.0.0", (), "\n", id="baseline-not-a-tag-yields-nothing"),
        ],
    )
    def test_key_file_lists_qualifying_tags(
        self,
        git_sequence: Callable[..., list[list[str]]],
        out_dir: Path,
        all_tags: str,
        unmerged: str,
        ancestor_codes: tuple[int, ...],
        expected: str,
    ) -> None:
        """Only unmerged, stable, baseline-descending tags newer than the first-parent tag are listed.

        The first-parent tag is 1.11.0 here; 1.11.1 and 1.11.2 live on a release branch HEAD never merged.
        """
        git_sequence(
            (0, "/repo"),
            (0, "main"),
            (0, "1.11.0"),
            (0, all_tags),
            (0, unmerged),
            *((code, "") for code in ancestor_codes),
        )

        assert rs.main([]) == 0

        assert (out_dir / "SHIPPED_ELSEWHERE_TAGS").read_text(encoding="utf-8") == expected

    def test_stable_branch_fallback_leaves_key_empty(
        self, git_sequence: Callable[..., list[list[str]]], out_dir: Path
    ) -> None:
        """Without a first-parent tag the cherry-pick path owns the baseline and this key stays empty."""
        git_sequence(*_FALLBACK_GIT)

        assert rs.main([]) == 0

        assert (out_dir / "SHIPPED_ELSEWHERE_TAGS").read_text(encoding="utf-8") == "\n"


class TestBranchIdentity:
    """Branch names become artifact filenames, so they must stay distinct and portable."""

    @pytest.mark.parametrize(
        ("git_branch", "slug"),
        [
            pytest.param("feature/my-thing", "feature-my-thing", id="slash-to-hyphen"),
            pytest.param("feature+append", "feature+append", id="plus-preserved"),
            pytest.param("feature%append", "feature%25append", id="percent-encoded"),
            pytest.param("feature%25append", "feature%2525append", id="encoded-looking-name-distinct"),
            pytest.param("feature<append", "feature%3Cappend", id="windows-reserved-encoded"),
        ],
    )
    def test_slug_is_portable_and_raw_ref_is_kept(
        self, run_stable: Callable[..., Path], git_branch: str, slug: str
    ) -> None:
        """Git branch punctuation yields a distinct, Windows-safe slug while ``BRANCH_REF`` keeps the raw name.

        Slashes become hyphens and characters Windows forbids in filenames are percent-encoded, so a branch such as
        ``feature<append`` can still name a state file.
        """
        out_dir = run_stable(branch=git_branch)
        filename = f"release-last-processed-{slug}"

        assert (
            (out_dir / "BRANCH").read_text(encoding="utf-8"),
            (out_dir / "BRANCH_REF").read_text(encoding="utf-8"),
            PureWindowsPath(filename).name == filename,
            any(char in filename for char in '<>:"/\\|?*'),
        ) == (slug + "\n", git_branch + "\n", True, False)

    @pytest.mark.parametrize("raw_branch", ["feature/append", "feature-append", "Feature", "feature"])
    def test_branch_key_binds_raw_ref_hash(self, run_stable: Callable[..., Path], raw_branch: str) -> None:
        """``BRANCH_KEY`` ends with the SHA-256 of the raw ref and is short enough to be a portable filename.

        Binding the hash of the unmodified ref keeps persistent state files distinct even when the readable slug prefix
        collides.
        """
        key = (run_stable(branch=raw_branch) / "BRANCH_KEY").read_text(encoding="utf-8").strip()

        assert (key.endswith(hashlib.sha256(raw_branch.encode("utf-8")).hexdigest()), len(key) < 100) == (True, True)
        assert PureWindowsPath(key).name == key

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            pytest.param("feature/append", "feature-append", id="slash-versus-hyphen"),
            pytest.param("Feature", "feature", id="windows-case-only"),
        ],
    )
    def test_branch_key_distinguishes_legacy_collisions(
        self, run_stable: Callable[..., Path], tmp_path: Path, first: str, second: str
    ) -> None:
        """Persistent filenames bind the raw Git ref even when the legacy slugs of two branches collide.

        ``feature/append`` and ``feature-append`` share a slug, and ``Feature``/``feature`` collide on case-folding
        filesystems; the keys must still differ so one branch never reads the other's state.
        """
        first_key = (run_stable(branch=first, root=tmp_path / "a") / "BRANCH_KEY").read_text(encoding="utf-8")
        second_key = (run_stable(branch=second, root=tmp_path / "b") / "BRANCH_KEY").read_text(encoding="utf-8")

        assert first_key != second_key


class TestFallbackPath:
    """Without a first-parent tag the script falls back to the stable-branch source tag and common ancestor."""

    def test_publishes_ancestor_tag_and_source_tag(
        self, git_sequence: Callable[..., list[list[str]]], out_dir: Path
    ) -> None:
        """``LAST_TAG`` comes from the common ancestor and ``SOURCE_TAG_REF`` names the tag it fell back to.

        The first-parent describe fails, so the run resolves the source tag ``v0.9.0``, its merge-base and the last tag
        before that commit.
        """
        git_sequence(*_FALLBACK_GIT)

        rc = rs.main([])

        assert rc == 0
        assert (
            (out_dir / "LAST_TAG").read_text(encoding="utf-8"),
            (out_dir / "SOURCE_TAG_REF").read_text(encoding="utf-8"),
        ) == ("v0.8.0\n", "v0.9.0\n")

    def test_prints_stable_branch_banner(
        self, git_sequence: Callable[..., list[list[str]]], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The fallback path announces ``Stable-branch mode`` on stderr.

        The banner tells the operator the range was derived from a source tag instead of the branch's own history.
        """
        git_sequence(*_FALLBACK_GIT)

        rs.main([])

        assert "Stable-branch mode" in capsys.readouterr().err

    def test_without_any_tag_reports_none_found_and_exits_zero(
        self, git_sequence: Callable[..., list[list[str]]], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A repository with no stable tags warns ``No stable tags found`` on stderr and still exits 0.

        Every describe fails, so the range falls back to the initial commit; a first release must remain possible.
        """
        git_sequence(
            (0, "/repo"),  # rev-parse
            (0, "main"),  # branch
            (1, ""),  # describe --first-parent -> empty
            (1, ""),  # describe -> no source tag
            (0, "abc0123"),  # rev-list --max-parents=0 -> first commit
            (1, ""),  # rev-list -n1 refs/tags/abc0123 -> fail
            (0, "def4567"),  # merge-base returns a usable abbreviated SHA
            (1, ""),  # describe def4567 -> no tag
            (0, ""),  # git log
        )

        rc = rs.main([])

        assert rc == 0
        assert "No stable tags found" in capsys.readouterr().err


@pytest.mark.parametrize("tag", ["--output=owned", "release-2024-05", "v1.2.3..HEAD"])
@pytest.mark.parametrize("position", ["branch", "source", "ancestor"])
def test_unsafe_baseline_is_refused_before_reuse(
    git_sequence: Callable[..., list[list[str]]],
    out_dir: Path,
    capsys: pytest.CaptureFixture[str],
    tag: str,
    position: str,
) -> None:
    """Untrusted describe output cannot reach another Git command or a published baseline."""
    outcomes = {
        "branch": ((0, "/repo"), (0, "main"), (0, tag)),
        "source": (*_FALLBACK_GIT[:3], (0, tag)),
        "ancestor": (*_FALLBACK_GIT[:6], (0, tag)),
    }[position]
    recorded = git_sequence(*outcomes)

    assert rs.main([]) == 1

    assert "invalid release baseline" in capsys.readouterr().err
    assert len(recorded) == len(outcomes)
    assert not out_dir.exists()


def test_release_baseline_accepts_sha256() -> None:
    """A full SHA-256 object ID passes: the validator returns instead of raising, unlike one character more."""
    rs._validate_baseline("f" * 64)


def test_release_baseline_rejects_oversized_sha() -> None:
    """Release setup rejects longer object IDs and reports the supported range."""
    with pytest.raises(ValueError, match="7-64 hex SHA"):
        rs._validate_baseline("f" * 65)


def test_overlapping_invocations_keep_their_published_baselines(
    git_sequence: Callable[..., list[list[str]]], capsys: pytest.CaptureFixture[str], out_dir: Path
) -> None:
    """Each setup returns a durable baseline handle that survives another setup in the same session."""
    git_sequence((0, "/repo"), (0, "stable"), (0, "v1.0.0"), (0, ""), (0, "a" * 40))
    assert rs.main([]) == 0
    first = capsys.readouterr().out.strip().removeprefix("BASELINE_FILE=")
    git_sequence((0, "/repo"), (0, "main"), (0, "v2.0.0"), (0, ""), (0, "b" * 40))
    assert rs.main([]) == 0
    second = capsys.readouterr().out.strip().removeprefix("BASELINE_FILE=")

    assert first
    assert second
    assert first != second
    assert (out_dir / Path(first).name).read_text(encoding="utf-8") == "a" * 40 + "\n"
    assert (out_dir / Path(second).name).read_text(encoding="utf-8") == "b" * 40 + "\n"


def test_disappearing_published_tag_leaves_baseline_unresolved(
    git_sequence: Callable[..., list[list[str]]], capsys: pytest.CaptureFixture[str], out_dir: Path
) -> None:
    """A tag that disappears between discovery and pinning supplies no published evidence."""
    git_sequence((0, "/repo"), (0, "main"), (0, "v1.0.0"), (0, ""), (1, ""))

    assert rs.main([]) == 0
    baseline = capsys.readouterr().out.strip().removeprefix("BASELINE_FILE=")
    assert (out_dir / Path(baseline).name).read_text(encoding="utf-8") == "\n"


def test_fallback_ranges_terminate_options_after_log_flags(
    git_sequence: Callable[..., list[list[str]]],
) -> None:
    """Git receives log flags before its option terminator and the complete range after it."""
    recorded = git_sequence(*_FALLBACK_GIT)

    assert rs.main([]) == 0

    assert recorded[7] == ["/fake/git", "log", "--no-merges", "--format=%s", "--end-of-options", "v0.8.0..v0.9.0"]
    assert recorded[8][-2:] == ["--end-of-options", "refs/tags/v0.8.0^{commit}"]
    assert recorded[4] == ["/fake/git", "rev-list", "-n1", "--end-of-options", "refs/tags/v0.9.0"]
    assert recorded[5] == ["/fake/git", "merge-base", "--end-of-options", "HEAD", "abc123"]
    assert recorded[6][-2:] == ["--end-of-options", "def456"]


@pytest.mark.integration
@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        pytest.param("v1.2.3", 0, id="semver-tag-accepted"),
        pytest.param("--output=owned", 1, id="option-shaped-tag-refused"),
        pytest.param("release-2024-05", 1, id="non-semver-tag-refused"),
    ],
)
def test_real_git_baseline_obeys_allow_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, out_dir: Path, tag: str, expected: int
) -> None:
    """Real Git describe output is validated before setup publishes any release state."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "initial")
    _git(tmp_path, "update-ref", f"refs/tags/{tag}", "HEAD")
    monkeypatch.chdir(tmp_path)

    assert rs.main([]) == expected

    assert out_dir.exists() is (expected == 0)
    assert not (tmp_path / "owned").exists()


@pytest.mark.integration
def test_real_git_stable_fallback_accepts_terminated_refs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real Git commands still resolve a valid source tag after option termination."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "initial")
    _git(tmp_path, "tag", "v1.2.3")
    monkeypatch.chdir(tmp_path)

    assert rs._resolve_stable_baseline(shutil.which("git")) == ("v1.2.3", "", "v1.2.3")


@pytest.mark.integration
def test_real_git_first_release_publishes_initial_sha(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, out_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A real repository without tags retains its initial commit as the release baseline."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "commit", "-q", "--allow-empty", "-m", "initial")
    monkeypatch.chdir(tmp_path)
    initial = subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    out_dir.mkdir(exist_ok=True)
    (out_dir / "BASELINE_REF").write_text("prior-invocation\n", encoding="utf-8")

    assert rs.main([]) == 0

    assert (out_dir / "LAST_TAG").read_text(encoding="utf-8") == initial + "\n"
    assert (out_dir / "SOURCE_TAG_REF").read_text(encoding="utf-8") == initial + "\n"
    assert not (out_dir / "BASELINE_REF").exists()
    baseline = capsys.readouterr().out.strip().removeprefix("BASELINE_FILE=")
    assert (out_dir / Path(baseline).name).read_text(encoding="utf-8") == "\n"


class TestEntryPoint:
    """Argument handling and the failure exits of ``main``."""

    @mock.patch("release_setup.find_on_path", autospec=True, return_value=None)
    def test_missing_git_raises(self, mock_which: mock.Mock) -> None:
        """A host without ``git`` on PATH raises ``FileNotFoundError`` naming git.

        The lookup is the first step, so nothing is written and no half-resolved range is left behind.
        """
        with pytest.raises(FileNotFoundError, match="git"):
            rs.main([])

        mock_which.assert_called_once_with("git")

    @mock.patch("release_setup.find_on_path", autospec=True)
    def test_help_exits_zero_before_resolving_git(
        self, mock_which: mock.Mock, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """``--help`` prints the usage line and exits 0 without looking up git.

        Usage must work on a machine that has no git at all, like every other ``bin/`` script.
        """
        with pytest.raises(SystemExit) as exc:
            rs.main(["--help"])

        assert exc.value.code == 0
        assert "usage: release_setup.py" in capsys.readouterr().out
        mock_which.assert_not_called()


def _git(repo: Path, *args: str) -> None:
    """Run one real git command in ``repo`` with a fixed identity."""
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
    subprocess.run(["git", "-C", str(repo), *identity, *args], check=True, capture_output=True)


@pytest.fixture
def detached_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a real scratch repository whose ``HEAD`` is detached and make it the current directory."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "start")
    _git(repo, "checkout", "-q", "--detach", "HEAD")
    monkeypatch.chdir(repo)
    return repo


def _shared_setup_block() -> str:
    """Return the bash block SKILL.md documents as the consumer of ``bin/release_setup.py``."""
    lines = read_skill_source(_SKILL).splitlines(keepends=True)
    anchor = next(i for i, line in enumerate(lines) if _SETUP_ANCHOR in line)
    start = next(i for i in range(anchor, len(lines)) if lines[i].strip() == "```bash") + 1
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == "```")
    return "".join(lines[start:end])


class TestDetachedHead:
    """A detached checkout has no branch identity, so setup must stop instead of inventing one (real git)."""

    def test_refuses_without_publishing_state(self, detached_repo: Path, out_dir: Path) -> None:
        """A detached checkout exits 1 and leaves earlier sentinels untouched.

        Publishing a synthetic ``main`` identity would let a later step append release notes to the wrong branch.
        """
        out_dir.mkdir()
        (out_dir / "BRANCH_REF").write_text("main\n", encoding="utf-8", newline="\n")

        rc = rs.main([])

        assert (rc, (out_dir / "BRANCH_REF").read_text(encoding="utf-8"), (out_dir / "BRANCH_KEY").exists()) == (
            1,
            "main\n",
            False,
        )

    def test_skill_setup_block_propagates_failure(
        self, detached_repo: Path, out_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The documented SKILL.md consumer exits 1 even when a previous run left valid-looking branch files.

        Stale ``BRANCH_KEY`` and ``REPO_ROOT`` sentinels in the session directory must not let the shell block carry on
        as if setup had succeeded.
        """
        out_dir.mkdir()
        (out_dir / "BRANCH_KEY").write_text("stale-key\n", encoding="utf-8", newline="\n")
        (out_dir / "REPO_ROOT").write_text(f"{detached_repo}\n", encoding="utf-8", newline="\n")
        (tmp_path / "release-mode-shared").write_text("notes\n", encoding="utf-8", newline="\n")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "shared")
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))

        completed = subprocess.run(
            [shutil.which("bash"), "-c", render_shell(_shared_setup_block(), _PLUGIN, "oss")],
            cwd=detached_repo,
            capture_output=True,
            text=True,
        )

        assert completed.returncode == 1
        assert "requires an attached Git branch" in completed.stderr


@pytest.fixture
def real_resolver(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Run the real cache resolver against a throwaway home with the registry tier disabled."""
    monkeypatch.setattr(rs, "resolve_plugin_dir", rsp.resolve)
    monkeypatch.setattr(rsp, "_locate_helper", lambda *_args: None)
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    monkeypatch.setattr(rs.Path, "home", classmethod(lambda _cls: tmp_path))
    return tmp_path / ".claude" / "plugins" / "cache" / "borda-ai-rig" / "oss"


def _install_versions(cache_root: Path, *versions: str, orphaned: tuple[str, ...] = ()) -> None:
    """Create ``<version>/skills/release`` for each version and mark the ``orphaned`` ones with ``.orphaned_at``."""
    for version in versions:
        (cache_root / version / "skills" / "release").mkdir(parents=True)
    for version in orphaned:
        (cache_root / version / ".orphaned_at").write_text("1\n", encoding="utf-8", newline="\n")


class TestSkillDirResolution:
    """``_resolve_skill_dir`` finds the installed skill directory the host loads, else the source tree."""

    @pytest.mark.parametrize(
        ("versions", "orphaned", "expected"),
        [
            pytest.param(("0.38.4",), (), "0.38.4", id="versioned-cache-layout"),
            pytest.param(("0.50.0", "0.100.0", "0.200.0"), ("0.200.0",), "0.100.0", id="highest-numeric-skips-orphan"),
        ],
    )
    def test_picks_installed_version(
        self, real_resolver: Path, versions: tuple[str, ...], orphaned: tuple[str, ...], expected: str
    ) -> None:
        """The newest numeric, non-orphaned install wins, and the version dir sits between plugin id and ``skills``.

        Real layout is ``~/.claude/plugins/cache/<marketplace>/oss/<version>/skills/release``. ``0.100.0`` outranks
        ``0.50.0`` numerically and an orphaned newer install is ignored: the directory is later read and executed as
        instructions, so a lexically sorted or orphaned install must never win over the version Claude Code loads.
        """
        _install_versions(real_resolver, *versions, orphaned=orphaned)

        resolved = rs._resolve_skill_dir()

        assert resolved == str(real_resolver / expected / "skills" / "release")

    def test_falls_back_to_source_tree_when_not_installed(self, real_resolver: Path) -> None:
        """With no installed ``oss/<version>/skills/release`` anywhere the source-tree path is returned."""
        resolved = rs._resolve_skill_dir()

        assert resolved == "plugins/cc_oss/skills/release"


@_skip_without_symlinks
class TestSymlinkSafety:
    """A predictable sentinel name pre-planted as a symlink must never redirect writes."""

    def test_prepare_out_dir_refuses_symlinked_directory(self, tmp_path: Path) -> None:
        """A sentinel directory pre-planted as a symlink is refused, not written through.

        Another user who pre-creates the predictable ``release-setup-<token>`` name as a symlink could otherwise
        redirect the sentinels, including the ``SKILL_DIR`` later read and executed.
        """
        target = tmp_path / "elsewhere"
        target.mkdir()
        planted = tmp_path / "release-setup-shared"
        planted.symlink_to(target, target_is_directory=True)

        with pytest.raises(PermissionError):
            rs._prepare_out_dir(planted)

    def test_write_private_replaces_planted_symlink(self, tmp_path: Path) -> None:
        """A pre-planted sentinel symlink is replaced by a private file; its target stays untouched.

        Following the link would overwrite whatever file the attacker pointed it at.
        """
        victim = tmp_path / "victim.txt"
        victim.write_text("keep\n", encoding="utf-8", newline="\n")
        sentinel = tmp_path / "SKILL_DIR"
        sentinel.symlink_to(victim)

        rs._write_private(sentinel, "fresh\n")

        assert (victim.read_text(encoding="utf-8"), sentinel.is_symlink(), sentinel.read_text(encoding="utf-8")) == (
            "keep\n",
            False,
            "fresh\n",
        )

    def test_main_publishes_nothing_for_symlinked_directory(
        self, git_sequence: Callable[..., list[list[str]]], tmp_path: Path
    ) -> None:
        """``main`` exits 1 and publishes nothing when the sentinel directory is a planted symlink.

        The refusal must surface through the entry point, and the symlink target must stay empty.
        """
        target = tmp_path / "elsewhere"
        target.mkdir()
        (tmp_path / "release-setup-shared").symlink_to(target, target_is_directory=True)
        git_sequence((0, "/repo"), (0, "main"), (0, "v1.0.0"))

        rc = rs.main([])

        assert (rc, list(target.iterdir())) == (1, [])
