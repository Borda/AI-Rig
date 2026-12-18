"""Tests for bin/detect_codemap.py — codemap availability detection.

Covers: missing ``--prefix`` exit 2, ``--force-off``, codemap-py query present/absent, index present/absent,
``--strict`` mode errors, option overrides, env vars, and _resolve_proj() helper.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import unittest.mock as mock
from pathlib import Path

import detect_codemap  # type: ignore[import-not-found]
import pytest

_CODEMAP = str(Path("tools") / "codemap-py")
_PROBE = str(Path("tools") / "check-index-currency")


@pytest.fixture(autouse=True)
def _available_probe_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let test-only probe executable paths report current while keeping git subprocesses real."""
    original_run = detect_codemap.run_bounded

    def run(command: list[str], *args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Answer the provider boundary and delegate other commands to the real subprocess runner."""
        if command[:3] == [sys.executable, str(Path.cwd() / _PROBE), "--index-path"]:
            return subprocess.CompletedProcess(command, 0, stdout=b'{"status":"current","reason":"verified"}')
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(detect_codemap, "run_bounded", run)


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point ``TMPDIR`` at ``tmp_path`` and drop ``CODEMAP_INDEX_DIR`` so state files and index lookups stay private."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.delenv("CODEMAP_INDEX_DIR", raising=False)


def _enabled(tmp_path: Path) -> str:
    """Return the text the script wrote to its ``test-codemap-enabled`` state file."""
    return (tmp_path / "test-codemap-enabled-shared").read_text()


def _make_index_dir(tmp_path: Path, name: str = "idx", *index_files: str) -> Path:
    """Create ``tmp_path/<name>`` holding an empty-JSON index file for each of ``index_files``."""
    idx_dir = tmp_path / name
    idx_dir.mkdir()
    for index_file in index_files:
        (idx_dir / index_file).write_text("{}")
    return idx_dir


def _init_repo(path: Path) -> Path:
    """Create a git repository at *path* and return the root git itself reports."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True, capture_output=True)
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, check=True, capture_output=True)
    return Path(top.stdout.decode("utf-8").strip())


def _repo_with_index(path: Path) -> Path:
    """Create a git repo at *path* whose root-level ``.cache/codemap`` holds ``<repo name>.json``; return the root."""
    root = _init_repo(path)
    index_dir = root / ".cache" / "codemap"
    index_dir.mkdir(parents=True)
    (index_dir / f"{root.name}.json").write_text("{}")
    return root


#: The real lookup, captured before any test patches it.
_REAL_WHICH = shutil.which


def _which_with_currency_probe(name: str) -> str | None:
    """Expose both codemap-py and the currency probe executables; ``git`` stays the installed one."""
    if name == "git":
        return _REAL_WHICH(name)
    return {"codemap-py": _CODEMAP, "check-index-currency": _PROBE}.get(name)


def _which_without_currency_probe(name: str) -> str | None:
    """Expose codemap-py while making the optional currency probe absent; ``git`` stays the installed one."""
    return None if name == "check-index-currency" else _which_with_currency_probe(name)


class TestMain:
    """Verify the command-line entry-point behavior."""

    def test_missing_index_with_legacy_output_encoding(self, tmp_path: Path) -> None:
        """The real CLI writes disabled state even when the output codec cannot encode its warning or project name.

        A console limited to cp1252 meets a project name written in Japanese; the script must escape it instead of
        crashing, still write both state files, and exit 0. Runs the script as a real subprocess because the output
        codec is a process-level property.
        """
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        executable = bin_dir / ("codemap-py.cmd" if os.name == "nt" else "codemap-py")
        executable.write_text("", encoding="utf-8")
        executable.chmod(0o700)
        env = {
            **os.environ,
            "PATH": str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
            "TMPDIR": str(tmp_path),
            "CSID": "legacy-encoding",
            "PYTHONIOENCODING": "cp1252:strict",
        }
        script = Path(detect_codemap.__file__)
        result = subprocess.run(
            [sys.executable, str(script), "--prefix", "test", "--proj", "日本", "--idx-dir", str(tmp_path)],
            env=env,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr.decode("cp1252")
        assert b"no index for project" in result.stdout
        assert b"\\u65e5\\u672c" in result.stdout
        assert (tmp_path / "test-codemap-enabled-legacy-encoding").read_text(encoding="utf-8") == "false\n"
        assert (tmp_path / "test-codemap-currency-legacy-encoding").read_text(encoding="utf-8") == "no_index\n"

    def test_missing_prefix_exits_2(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Running without ``--prefix`` exits 2 and prints a usage message on stderr.

        The prefix names the state files, so without it there is nowhere to write the verdict.
        """
        rc = detect_codemap.main([])
        assert rc == 2
        assert "Usage" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "proj",
        [
            pytest.param("../../etc", id="parent-traversal"),
            pytest.param("a/b", id="forward-slash"),
            pytest.param("a\\b", id="backslash"),
            pytest.param(".", id="dot"),
            pytest.param("..", id="dotdot"),
        ],
    )
    def test_proj_with_path_separator_exits_2(self, proj: str, capsys: pytest.CaptureFixture[str]) -> None:
        """An unsafe ``--proj`` value is rejected outright, never sanitized.

        Regression guard for the reject-not-sanitize choice: ``_resolve_proj`` must keep passing the raw basename
        through untouched (stripping characters would seek a filename the scanner never wrote), so the CLI boundary
        rejects a path-shaped ``--proj`` before it ever reaches that function.
        """
        rc = detect_codemap.main(["--prefix", "test", "--proj", proj])
        assert rc == 2
        assert "--proj" in capsys.readouterr().err

    @mock.patch("_path_executable.shutil.which", autospec=True)
    @pytest.mark.parametrize(
        ("codemap", "flags", "index_dir", "index_files", "proj", "expected"),
        [
            pytest.param(_CODEMAP, [], "idx", ["myproj.json"], "myproj", "true\n", id="bare-project-name"),
            pytest.param(_CODEMAP, [], "idx", ["custom-proj.json"], "custom-proj", "true\n", id="proj-override-slug"),
            pytest.param(_CODEMAP, [], "custom-index", ["proj.json"], "proj", "true\n", id="idx-dir-override"),
            pytest.param(_CODEMAP, [], "idx", [], "myproj", "false\n", id="index-file-absent"),
            pytest.param(None, [], "idx", ["myproj.json"], "myproj", "false\n", id="codemap-absent"),
            pytest.param(_CODEMAP, ["--force-off"], "idx", ["myproj.json"], "myproj", "false\n", id="force-off"),
        ],
    )
    def test_writes_enabled_flag(
        self,
        which: mock.Mock,
        tmp_path: Path,
        codemap: str | None,
        flags: list[str],
        index_dir: str,
        index_files: list[str],
        proj: str,
        expected: str,
    ) -> None:
        """Codemap is enabled only when codemap-py is on PATH and ``<proj>.json`` exists, unless ``--force-off``.

        ``--proj`` overrides the git-derived slug, so the index is looked up as ``<proj>.json``; ``--idx-dir`` overrides
        the default ``.cache/codemap`` location; ``--force-off`` writes ``false`` regardless of codemap state. Every
        case exits 0 and records the verdict in ``<prefix>-codemap-enabled-<csid>``.
        """
        which.side_effect = {"codemap-py": codemap, "check-index-currency": _PROBE}.get
        idx_dir = _make_index_dir(tmp_path, index_dir, *index_files)
        rc = detect_codemap.main(["--prefix", "test", "--proj", proj, "--idx-dir", str(idx_dir), *flags])
        assert rc == 0
        assert _enabled(tmp_path) == expected

    @mock.patch("_path_executable.shutil.which", autospec=True)
    @pytest.mark.parametrize(
        ("codemap", "index_files", "hint"),
        [
            pytest.param(None, [], "claude plugin install codemap-py@borda-ai-rig", id="codemap-absent-install-hint"),
            pytest.param(_CODEMAP, [], "/codemap-py:scan-codebase", id="index-absent-build-hint"),
        ],
    )
    def test_strict_exits_1_with_hint(
        self,
        which: mock.Mock,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        codemap: str | None,
        index_files: list[str],
        hint: str,
    ) -> None:
        """``--strict`` turns a missing codemap-py or a missing index into exit 1 with an actionable hint on stderr.

        Without codemap-py the hint is the plugin install command; with codemap-py but no index file it points at the
        scan command that builds one.
        """
        which.side_effect = {"codemap-py": codemap}.get
        idx_dir = _make_index_dir(tmp_path, "idx", *index_files)
        rc = detect_codemap.main(["--prefix", "test", "--proj", "proj", "--idx-dir", str(idx_dir), "--strict"])
        assert rc == 1
        assert hint in capsys.readouterr().err

    @mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_with_currency_probe)
    def test_codemap_index_dir_env_var(self, which: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """``CODEMAP_INDEX_DIR`` sets the index directory when ``--idx-dir`` is absent."""
        idx_dir = _make_index_dir(tmp_path, "env-idx", "envproj.json")
        monkeypatch.setenv("CODEMAP_INDEX_DIR", str(idx_dir))
        rc = detect_codemap.main(["--prefix", "test", "--proj", "envproj"])
        assert rc == 0
        assert _enabled(tmp_path) == "true\n"

    @mock.patch("_path_executable.shutil.which", autospec=True, return_value=None)
    def test_tmpdir_env_var_controls_output_path(
        self, which: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``TMPDIR`` controls the directory the state file is written to, named by the given prefix."""
        out_dir = tmp_path / "mytmp"
        out_dir.mkdir()
        monkeypatch.setenv("TMPDIR", str(out_dir))
        rc = detect_codemap.main(["--prefix", "myprefix", "--proj", "proj", "--idx-dir", str(tmp_path)])
        assert rc == 0
        assert (out_dir / "myprefix-codemap-enabled-shared").exists()


class TestProjectRoot:
    """Anchor project discovery at the Git top-level directory."""

    @mock.patch(
        "detect_codemap.run_bounded",
        autospec=True,
        return_value=mock.Mock(returncode=0, stdout=b"/home/user/my-project\n"),
    )
    def test_git_success_returns_toplevel(self, run: mock.Mock) -> None:
        """A successful ``git rev-parse --show-toplevel`` yields the reported toplevel path, not the CWD."""
        assert detect_codemap._project_root() == Path("/home/user/my-project")

    @mock.patch("detect_codemap.run_bounded", autospec=True)
    @pytest.mark.parametrize(
        "outcome",
        [
            pytest.param(mock.Mock(returncode=128, stdout=b""), id="nonzero-exit"),
            pytest.param(subprocess.TimeoutExpired("git", 5), id="timeout"),
            pytest.param(OSError("no git"), id="missing-binary"),
        ],
    )
    def test_git_failure_falls_back_to_cwd(self, run: mock.Mock, outcome: object) -> None:
        """A non-zero git exit, a timeout, or an absent binary (OSError) falls back to the CWD, never an exception.

        The non-zero exit matches the provider's own fallback to the CWD.
        """
        run.side_effect = [outcome]
        assert detect_codemap._project_root() == Path.cwd()


class TestResolveProj:
    """Match provider naming through the raw project basename."""

    @pytest.mark.parametrize(
        ("proj", "root", "expected"),
        [
            pytest.param(None, Path("/home/user/my-project"), "my-project", id="basename-used-verbatim"),
            pytest.param("explicit-proj", Path("/home/user/other"), "explicit-proj", id="proj-override-wins"),
        ],
    )
    def test_project_name_is_override_or_root_basename(self, proj: str | None, root: Path, expected: str) -> None:
        """A plain basename is returned as-is; ``--proj`` bypasses the root-derived name entirely."""
        assert detect_codemap._resolve_proj(proj, root) == expected

    @pytest.mark.parametrize("name", ["my repo with spaces", "café", "a+b", "proj(1)"])
    def test_special_chars_are_not_stripped(self, name: str) -> None:
        """Space, ``+`` and non-ASCII characters survive because the scanner writes the RAW basename.

        Regression: the old unicode-``isalnum`` filter turned ``a+b`` into ``ab`` and ``my repo`` into ``myrepo``, so
        the consumer sought a filename the scanner never wrote: a permanent, silent false ``no_index``.
        """
        assert detect_codemap._resolve_proj(None, Path("/tmp") / name) == name


class TestIndexAnchoring:
    """End-to-end index location, anchored at the git root and not the CWD."""

    @mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_with_currency_probe)
    def test_subdir_invocation_finds_root_anchored_index(
        self, which: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Invoked from a repo subdirectory, the root's index still counts.

        The old default was the cwd-relative string ``.cache/codemap``, so running any skill from ``<repo>/pkg/sub``
        probed ``<repo>/pkg/sub/.cache/codemap`` and reported ``no_index`` while the index sat at the repo root. Uses a
        real ``git init`` because resolving the root through git is the behavior under test.
        """
        root = _repo_with_index(tmp_path / "my-repo")
        subdir = root / "pkg" / "sub"
        subdir.mkdir(parents=True)
        monkeypatch.chdir(subdir)
        rc = detect_codemap.main(["--prefix", "test"])
        assert rc == 0
        assert _enabled(tmp_path) == "true\n"
        assert not (subdir / ".cache").exists(), "must not have probed a cwd-relative index dir"

    @mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_with_currency_probe)
    def test_non_ascii_repo_name_index_found(
        self, which: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A repo directory named ``café`` resolves to ``café.json``.

        The project name is the raw directory basename, so a non-ASCII repo name must find the index the scanner wrote
        under that same name.
        """
        root = _repo_with_index(tmp_path / "café")
        monkeypatch.chdir(root)
        rc = detect_codemap.main(["--prefix", "test"])
        assert rc == 0
        assert _enabled(tmp_path) == "true\n"

    @mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_with_currency_probe)
    def test_directory_named_like_index_does_not_pass_gate(self, which: mock.Mock, tmp_path: Path) -> None:
        """A *directory* called ``<proj>.json`` is not an index.

        Only a regular file counts, so the gate stays disabled and the currency state reads ``no_index``.
        """
        idx_dir = tmp_path / "idx"
        (idx_dir / "proj.json").mkdir(parents=True)
        rc = detect_codemap.main(["--prefix", "test", "--proj", "proj", "--idx-dir", str(idx_dir)])
        assert rc == 0
        assert _enabled(tmp_path) == "false\n"
        assert (tmp_path / "test-codemap-currency-shared").read_text() == "no_index\n"


class TestCurrency:
    """Currency probe failures disable unverified index use."""

    @mock.patch("_path_executable._WINDOWS", new=True)
    @mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_with_currency_probe)
    def test_windows_lookup_anchors_probe_before_launch(
        self, which: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A relative tool directory on Windows PATH yields an absolute probe command and a verified index."""
        monkeypatch.chdir(tmp_path)
        with mock.patch.object(detect_codemap, "run_bounded", wraps=detect_codemap.run_bounded) as run:
            assert detect_codemap._check_currency(tmp_path / "proj.json") == ("current", "verified")
        assert run.call_args.args[0][1] == str(Path.cwd() / "tools" / "check-index-currency")

    @mock.patch("detect_codemap.run_bounded", autospec=True, return_value=mock.Mock(returncode=0, stdout=b"not json"))
    @mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_with_currency_probe)
    def test_probe_failure_disables_unverified_index(
        self, which: mock.Mock, run: mock.Mock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Unparsable probe output writes unknown currency and disables the index with a warning."""
        idx_dir = _make_index_dir(tmp_path, "idx", "proj.json")
        rc = detect_codemap.main(["--prefix", "test", "--proj", "proj", "--idx-dir", str(idx_dir)])
        assert rc == 0
        assert (tmp_path / "test-codemap-currency-shared").read_text() == "unknown\n"
        assert _enabled(tmp_path) == "false\n"
        assert "staleness was NOT verified" in capsys.readouterr().err

    @mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_without_currency_probe)
    def test_probe_absent_disables_index(
        self, which: mock.Mock, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An absent probe leaves currency unknown and prevents index use."""
        idx_dir = _make_index_dir(tmp_path, "idx", "proj.json")
        rc = detect_codemap.main(["--prefix", "test", "--proj", "proj", "--idx-dir", str(idx_dir)])
        assert rc == 0
        assert (tmp_path / "test-codemap-currency-shared").read_text() == "unknown\n"
        assert _enabled(tmp_path) == "false\n"
        assert "staleness was NOT verified" in capsys.readouterr().err


@pytest.mark.parametrize("prefix", ["../escape", "a/b", "a\\b", "name\n", ".", ".."])
def test_prefix_rejects_unsafe_names(prefix: str, tmp_path: Path) -> None:
    """Unsafe sentinel prefixes fail before writing any session state."""
    assert detect_codemap.main(["--prefix", prefix, "--force-off"]) == 2
    assert list(tmp_path.iterdir()) == []


@mock.patch("detect_codemap.run_bounded", autospec=True)
@mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_with_currency_probe)
@pytest.mark.parametrize(
    ("code", "payload"),
    [
        pytest.param(1, '{"status":"current"}', id="nonzero-current"),
        pytest.param(0, '{"status":"stale"}', id="zero-stale"),
        pytest.param(0, '{"status":"no_index"}', id="zero-no-index"),
        pytest.param(3, '{"status":"stale"}', id="unexpected-exit"),
        pytest.param(2, '{"status":"stale"}', id="mismatched-nonzero"),
        pytest.param(0, "null", id="null-response"),
        pytest.param(0, '{"status":"invented"}', id="unknown-status"),
        pytest.param(0, "{}", id="absent-status"),
        pytest.param(0, '{"status":null}', id="null-status"),
        pytest.param(0, '{"status":[]}', id="list-status"),
    ],
)
def test_unusable_probe_fails_closed(which: mock.Mock, run: mock.Mock, tmp_path: Path, code: int, payload: str) -> None:
    """Only a successful probe with a recognized status can verify currency."""
    run.return_value = subprocess.CompletedProcess([], code, stdout=payload.encode())
    assert detect_codemap._check_currency(tmp_path / "index.json")[0] == "unknown"


@mock.patch("detect_codemap.run_bounded", autospec=True, side_effect=subprocess.TimeoutExpired("probe", 15))
@mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_with_currency_probe)
def test_strict_probe_failure_writes_disabled_before_exit(which: mock.Mock, run: mock.Mock, tmp_path: Path) -> None:
    """A strict failure overwrites previously enabled state before returning an error."""
    idx_dir = _make_index_dir(tmp_path, "idx", "proj.json")
    (tmp_path / "test-codemap-enabled-shared").write_text("true\n")
    assert detect_codemap.main(["--prefix", "test", "--proj", "proj", "--idx-dir", str(idx_dir), "--strict"]) == 1
    assert _enabled(tmp_path) == "false\n"


@mock.patch("detect_codemap.run_bounded", autospec=True)
@mock.patch("_path_executable.shutil.which", autospec=True, side_effect=_which_with_currency_probe)
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        pytest.param("current", "true\n", id="current-enabled"),
        pytest.param("stale", "true\n", id="stale-retains-refresh-gate"),
        pytest.param("no_index", "false\n", id="provider-rejects-index"),
    ],
)
def test_verified_provider_status_controls_enabled_state(
    which: mock.Mock, run: mock.Mock, tmp_path: Path, status: str, expected: str
) -> None:
    """Stale indexes reach the refresh gate, while a provider-rejected index stays disabled."""
    code = {"current": 0, "stale": 1, "no_index": 2}[status]
    run.return_value = subprocess.CompletedProcess([], code, stdout=f'{{"status":"{status}"}}'.encode())
    idx_dir = _make_index_dir(tmp_path, "idx", "proj.json")
    assert detect_codemap.main(["--prefix", "test", "--proj", "proj", "--idx-dir", str(idx_dir)]) == 0
    assert _enabled(tmp_path) == expected
    assert (tmp_path / "test-codemap-currency-shared").read_text() == status + "\n"


@pytest.mark.integration
def test_real_probe_accepts_stale_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The shipped provider's stale exit code keeps the index eligible for refresh."""
    probe = Path(__file__).resolve().parents[3] / "codemap-py" / "bin" / "check-index-currency"
    monkeypatch.setattr(shutil, "which", lambda name: str(probe) if name == probe.name else _CODEMAP)
    monkeypatch.chdir(tmp_path)
    index = tmp_path / "index.json"
    index.write_text("{}", encoding="utf-8")
    assert detect_codemap._check_currency(index) == ("stale", "no file_shas in index — rebuild required")


@mock.patch("detect_codemap.run_bounded", autospec=True)
def test_extensionless_probe_beside_pathext_launcher(
    run: mock.Mock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PATHEXT-only lookup still finds the provider's extensionless sibling probe."""
    launcher = tmp_path / "codemap-py.cmd"
    launcher.write_text("", encoding="utf-8")
    probe = tmp_path / "check-index-currency"
    probe.write_text("", encoding="utf-8")
    monkeypatch.setattr(shutil, "which", lambda name: str(launcher) if name == "codemap-py" else None)
    run.return_value = subprocess.CompletedProcess([], 0, stdout=b'{"status":"current"}')
    index = tmp_path / "index.json"
    assert detect_codemap._check_currency(index) == ("current", "")
    assert run.call_args.args[0] == [sys.executable, str(probe), "--index-path", str(index)]
