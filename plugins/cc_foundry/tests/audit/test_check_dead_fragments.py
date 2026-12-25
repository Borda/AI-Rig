"""Tests for ``bin/check_dead_fragments.py`` — audit Checks 32a (dead mode files) and 32b (dead template files)."""

from __future__ import annotations

import os
import subprocess
import sys
import traceback
from pathlib import Path
from unittest import mock

import check_dead_fragments as cdf
import pytest
from _hook_env import _symlinks_supported
from _refused_paths import uninspectable_root

_SCRIPT = Path(cdf.__file__).resolve()
_MODES_OK = "✓: Check 32a — all mode files referenced in SKILL.md or a sibling mode file\n"
_TEMPLATES_OK = "✓: Check 32b — all template files referenced in SKILL.md or a mode file\n"
_MODES_HEADER = "=== Check 32a: Dead mode files ===\n"
_TEMPLATES_HEADER = "=== Check 32b: Dead template files ===\n"
_requires_symlink = pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
_requires_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="host cannot create a FIFO")


def _run_script(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the script under ``python -I`` the way the audit templates call it, bounded so a blocked read fails."""
    return subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), *args], capture_output=True, encoding="utf-8", check=False, timeout=30
    )


def _write(root: Path, relative: str, text: str = "x\n") -> Path:
    """Write one file below ``root``, creating its directories."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _dead(prefix: str, label: str, file: str, skill: str) -> str:
    """Return the finding line for ``file`` of ``skill`` as the audit prints it."""
    return f"⚠ {label}: {prefix}/{file} — not referenced in {prefix}/{skill}/SKILL.md or any sibling modes/*.md\n"


class TestReferences:
    """A fragment is live when its file name appears in SKILL.md or a modes/*.md of its own skill."""

    def test_referenced_modes_pass_with_byte_exact_success_line(self, tmp_path: Path) -> None:
        """References from SKILL.md and from a sibling mode both count; nothing else is printed."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "Load modes/first.md first.\n")
        _write(tmp_path, "plugins/x/skills/a/modes/first.md", "then load second.md\n")
        _write(tmp_path, "plugins/x/skills/a/modes/second.md")
        assert cdf.check(tmp_path / "plugins", "modes")[0] == _MODES_HEADER + _MODES_OK

    def test_unreferenced_mode_is_reported_with_exact_wording(self, tmp_path: Path) -> None:
        """A mode named nowhere is a finding in the audit's wording, and the success line is withheld."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "no mode references\n")
        _write(tmp_path, "plugins/x/skills/a/modes/lonely.md")
        report = cdf.check(tmp_path / "plugins", "modes")[0]
        assert report == _MODES_HEADER + _dead(
            f"{tmp_path.as_posix()}/plugins", "32a", "x/skills/a/modes/lonely.md", "x/skills/a"
        )

    def test_own_header_is_not_a_reference(self, tmp_path: Path) -> None:
        """A file that only names itself, as every shared file's ``<!-- file: -->`` header does, stays dead."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, "plugins/x/skills/a/modes/self.md", "<!-- file: self.md — consumers: none -->\n")
        assert "32a: " in cdf.check(tmp_path / "plugins", "modes")[0]

    def test_reference_is_a_substring_of_the_base_name_not_a_path(self, tmp_path: Path) -> None:
        """Any mention of the base name counts, even without its directory, as the grep it replaced did."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "see run.md\n")
        _write(tmp_path, "plugins/x/skills/a/modes/run.md")
        assert cdf.check(tmp_path / "plugins", "modes")[0].endswith(_MODES_OK)

    def test_template_of_any_extension_counts(self, tmp_path: Path) -> None:
        """Templates are not limited to Markdown: an unreferenced ``.json`` is dead, a referenced ``.txt`` is not."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "uses used.txt\n")
        _write(tmp_path, "plugins/x/skills/a/templates/used.txt")
        _write(tmp_path, "plugins/x/skills/a/templates/unused.json")
        report = cdf.check(tmp_path / "plugins", "templates")[0]
        assert report.splitlines()[1:] == [
            _dead(f"{tmp_path.as_posix()}/plugins", "32b", "x/skills/a/templates/unused.json", "x/skills/a").rstrip(
                "\n"
            )
        ]

    def test_template_loaded_from_a_mode_file_is_live(self, tmp_path: Path) -> None:
        """A template named only in a mode file counts, since modes routinely load their templates."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, "plugins/x/skills/a/modes/load.md", "loads: prompt.md\n")
        _write(tmp_path, "plugins/x/skills/a/templates/prompt.md")
        assert cdf.check(tmp_path / "plugins", "templates")[0] == _TEMPLATES_HEADER + _TEMPLATES_OK

    def test_reference_from_a_non_mode_sibling_does_not_count(self, tmp_path: Path) -> None:
        """Only SKILL.md and modes/*.md are consumers: a mention in another template does not keep a file alive."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, "plugins/x/skills/a/templates/one.md", "see two.md\n")
        _write(tmp_path, "plugins/x/skills/a/templates/two.md")
        dead = cdf.dead_fragments(tmp_path / "plugins", cdf.KINDS["templates"])
        assert [Path(path).name for path, _ in dead] == ["one.md", "two.md"]


class TestCandidateSet:
    """Which paths are judged at all, and which are skipped without a finding."""

    def test_inventory_deeper_than_recursion_budget(self, tmp_path: Path) -> None:
        """A deep skill still reports dead modes even on interpreters with recursive os.walk."""
        skill = "d/" * 48 + "skills/demo"
        _write(tmp_path, f"{skill}/SKILL.md")
        mode = _write(tmp_path, f"{skill}/modes/dead.md")
        # Reduce the available stack so the tree fits even on hosts with short path limits.
        limit = sys.getrecursionlimit()
        try:
            sys.setrecursionlimit(len(traceback.extract_stack()) + 40)
            report, code = cdf.check(tmp_path, "modes")
        finally:
            sys.setrecursionlimit(limit)
        assert code == 1
        assert f"⚠ 32a: {mode.as_posix()} " in report

    def test_skill_dir_without_skill_md_is_skipped(self, tmp_path: Path) -> None:
        """A fragment whose grandparent holds no SKILL.md is never reported."""
        _write(tmp_path, "plugins/x/skills/a/modes/headless.md")
        assert cdf.check(tmp_path / "plugins", "modes")[0].endswith(_MODES_OK)

    def test_nested_mode_uses_the_grandparent_rule(self, tmp_path: Path) -> None:
        """``modes/sub/x.md`` has ``modes`` as its skill directory, which has no SKILL.md, so it is skipped."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, "plugins/x/skills/a/modes/sub/deep.md")
        assert cdf.check(tmp_path / "plugins", "modes")[0].endswith(_MODES_OK)

    @pytest.mark.parametrize("skills_dir", ["claude-skills", "codex-skills"])
    def test_other_skill_trees_are_not_scanned(self, tmp_path: Path, skills_dir: str) -> None:
        """``/skills/`` is a literal path segment, so ``claude-skills`` and ``codex-skills`` stay unscanned."""
        _write(tmp_path, f"plugins/x/{skills_dir}/a/SKILL.md", "nothing\n")
        _write(tmp_path, f"plugins/x/{skills_dir}/a/modes/unused.md")
        _write(tmp_path, f"plugins/x/{skills_dir}/a/templates/unused.md")
        assert cdf.check(tmp_path / "plugins", "modes")[0].endswith(_MODES_OK)
        assert cdf.check(tmp_path / "plugins", "templates")[0].endswith(_TEMPLATES_OK)

    @pytest.mark.parametrize("excluded", ["tests", "worktrees"])
    def test_test_and_worktree_trees_are_scanned_like_any_other(self, tmp_path: Path, excluded: str) -> None:
        """No directory is pruned: a skill copy under ``tests/`` or ``worktrees/`` is judged on its own contents."""
        _write(tmp_path, f"plugins/x/{excluded}/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, f"plugins/x/{excluded}/skills/a/modes/copy.md")
        report = cdf.check(tmp_path / "plugins", "modes")[0]
        assert f"plugins/x/{excluded}/skills/a/modes/copy.md" in report

    def test_installed_layout_is_scanned_under_its_own_root(self, tmp_path: Path) -> None:
        """The installed ``.claude`` layout is judged the same way, and paths keep the root prefix as given."""
        _write(tmp_path, ".claude/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, ".claude/skills/a/modes/unused.md")
        report = cdf.check(tmp_path / ".claude", "modes")[0]
        assert report.splitlines()[1] == (
            f"⚠ 32a: {tmp_path.as_posix()}/.claude/skills/a/modes/unused.md — not referenced in "
            f"{tmp_path.as_posix()}/.claude/skills/a/SKILL.md or any sibling modes/*.md"
        )

    def test_missing_root_reports_success(self, tmp_path: Path) -> None:
        """A root that does not exist has no fragments, so the check reports success rather than failing."""
        assert cdf.check(tmp_path / "absent", "templates")[0] == _TEMPLATES_HEADER + _TEMPLATES_OK

    @_requires_symlink
    def test_symlinked_directory_is_not_followed(self, tmp_path: Path) -> None:
        """A directory symlink inside a skill adds no candidates, so its target is judged once, not twice."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, "plugins/x/skills/a/modes/unused.md")
        (tmp_path / "plugins/x/skills/alias").symlink_to(tmp_path / "plugins/x/skills/a", target_is_directory=True)
        findings = cdf.dead_fragments(tmp_path / "plugins", cdf.KINDS["modes"])
        assert [Path(path).relative_to(tmp_path).as_posix() for path, _ in findings] == [
            "plugins/x/skills/a/modes/unused.md"
        ]

    @_requires_symlink
    def test_symlinked_template_is_never_a_candidate_but_symlinked_mode_is(self, tmp_path: Path) -> None:
        """Templates are regular files only; a mode symlink is still a candidate, as ``find`` listed it."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "refers to real-mode.md and real-tpl.md\n")
        _write(tmp_path, "plugins/x/skills/a/modes/real-mode.md")
        _write(tmp_path, "plugins/x/skills/a/templates/real-tpl.md")
        (tmp_path / "plugins/x/skills/a/modes/link-mode.md").symlink_to("real-mode.md")
        (tmp_path / "plugins/x/skills/a/templates/link-tpl.md").symlink_to("real-tpl.md")
        modes = cdf.dead_fragments(tmp_path / "plugins", cdf.KINDS["modes"])
        assert [Path(path).name for path, _ in modes] == ["link-mode.md"]
        assert cdf.dead_fragments(tmp_path / "plugins", cdf.KINDS["templates"]) == []

    @_requires_symlink
    def test_unreadable_consumer_is_no_reference(self, tmp_path: Path) -> None:
        """A dangling symlink among the consumers is skipped; it can neither match nor abort the scan."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, "plugins/x/skills/a/modes/unused.md")
        (tmp_path / "plugins/x/skills/a/modes/dangling.md").symlink_to("missing-target.md")
        names = [Path(path).name for path, _ in cdf.dead_fragments(tmp_path / "plugins", cdf.KINDS["modes"])]
        assert names == ["dangling.md", "unused.md"]


class TestBoundaries:
    """Inputs the scan must neither follow, open nor choke on."""

    @_requires_fifo
    def test_fifo_mode_is_never_opened(self, tmp_path: Path) -> None:
        """A writer-less FIFO named like a mode is no candidate and never read, so the check still ends.

        Candidates are regular files and symlinks only, and a consumer is opened only when it is a regular file.
        """
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, "plugins/x/skills/a/modes/other.md")
        os.mkfifo(tmp_path / "plugins/x/skills/a/modes/blocked.md")
        result = _run_script("--kind", "modes", "--root", str(tmp_path / "plugins"))
        assert result.returncode == 1
        assert [line.split(": ", 1)[1].split(" — ")[0] for line in result.stdout.splitlines()[1:]] == [
            f"{tmp_path.as_posix()}/plugins/x/skills/a/modes/other.md"
        ]

    @pytest.mark.skipif(not _symlinks_supported() or not os.path.exists("/dev/zero"), reason="needs /dev/zero link")
    def test_mode_linked_to_endless_device_is_never_read(self, tmp_path: Path) -> None:
        """A mode symlinked to ``/dev/zero`` is no regular consumer, so no unbounded read starts."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "loads loop.md\n")
        (tmp_path / "plugins/x/skills/a/modes").mkdir()
        (tmp_path / "plugins/x/skills/a/modes/loop.md").symlink_to("/dev/zero")
        result = _run_script("--kind", "modes", "--root", str(tmp_path / "plugins"))
        assert (result.returncode, result.stdout.splitlines()[-1]) == (0, _MODES_OK.rstrip("\n"))

    @_requires_fifo
    def test_fifo_template_is_no_candidate(self, tmp_path: Path) -> None:
        """A FIFO under templates is no regular file, so it is never reported as a dead template."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "nothing\n")
        (tmp_path / "plugins/x/skills/a/templates").mkdir()
        os.mkfifo(tmp_path / "plugins/x/skills/a/templates/pipe.md")
        assert cdf.check(tmp_path / "plugins", "templates")[0] == _TEMPLATES_HEADER + _TEMPLATES_OK

    @_requires_symlink
    def test_symlinked_root_is_reported_skipped(self, tmp_path: Path) -> None:
        """A root that is a symlink is not followed, so fragments outside the project are neither judged nor cleared."""
        _write(tmp_path, "outside/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, "outside/skills/a/modes/unused.md")
        (tmp_path / ".claude").symlink_to(tmp_path / "outside", target_is_directory=True)
        assert cdf.check(tmp_path / ".claude", "modes") == (
            f"{_MODES_HEADER}✓: Check 32a skipped — {tmp_path.as_posix()}/.claude is a symlink, which the scan does"
            " not follow\n",
            0,
        )

    def test_unlistable_directory_withholds_success(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A modes directory that cannot be listed makes the check incomplete instead of all-referenced.

        The listing failure is simulated: a permission bit does not stop a privileged test user or Windows.
        """
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "nothing\n")
        _write(tmp_path, "plugins/x/skills/a/modes/hidden.md")
        real_scandir = os.scandir

        def _deny(path: object = ".") -> object:
            if Path(os.fsdecode(path)).name == "modes":
                raise PermissionError(13, "Permission denied", os.fsdecode(path))
            return real_scandir(path)

        monkeypatch.setattr(cdf.os, "scandir", _deny)
        report, code = cdf.check(tmp_path / "plugins", "modes")
        assert code == 1
        assert report.splitlines()[1:] == [
            f"! Check 32a: cannot read {tmp_path.as_posix()}/plugins/x/skills/a/modes: Permission denied — scan"
            " incomplete"
        ]

    @pytest.mark.skipif(os.fsencode("\udcff") != b"\xff", reason="file names are not raw bytes on this host")
    @mock.patch.object(cdf, "_is_file_entry", autospec=True, return_value=True)
    def test_non_utf8_file_name_is_matched_as_bytes(
        self, is_file_entry: mock.MagicMock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A POSIX name holding byte 0xff is matched by its bytes instead of aborting the check.

        The file names are supplied through a stand-in walk, since some file systems refuse such a name.
        """
        skill = tmp_path / "skills" / "a"
        _write(tmp_path, "skills/a/SKILL.md", "")
        (skill / "SKILL.md").write_bytes(b"loads \xff.md\n")
        listing = [(skill / name).as_posix() for name in ("SKILL.md", "modes/\udcff.md", "modes/plain.md")]
        monkeypatch.setattr(cdf._Scan, "entries", lambda self, root: listing)
        dead = cdf.dead_fragments(tmp_path, cdf.KINDS["modes"])
        assert [Path(path).name for path, _ in dead] == ["plain.md"]


class TestOrder:
    """Findings are sorted by path in byte order."""

    def test_findings_follow_path_order(self, tmp_path: Path) -> None:
        """Candidates from several skills print in path order, whatever order the files were created in."""
        for skill in ("b", "a"):
            _write(tmp_path, f"plugins/x/skills/{skill}/SKILL.md", "nothing\n")
            _write(tmp_path, f"plugins/x/skills/{skill}/modes/z-last.md")
            _write(tmp_path, f"plugins/x/skills/{skill}/modes/a-first.md")
        names = [
            Path(path).relative_to(tmp_path).as_posix() for path, _ in cdf.dead_fragments(tmp_path, cdf.KINDS["modes"])
        ]
        assert names == sorted(names)
        assert len(names) == 4


class TestCommandLine:
    """The script as the audit runs it: isolated interpreter, report on stdout, always exit 0 on a valid call."""

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run the script under ``python -I`` the way the audit templates call it."""
        return _run_script(*args)

    @pytest.mark.parametrize(
        ("referenced", "code"), [pytest.param(True, 0, id="clean"), pytest.param(False, 1, id="dead")]
    )
    def test_dead_fragment_exits_one(self, tmp_path: Path, referenced: bool, code: int) -> None:
        """A dead fragment ends the run with status 1, as the inline block's failed all-clear test did."""
        _write(tmp_path, "plugins/x/skills/a/SKILL.md", "uses unused.md\n" if referenced else "nothing\n")
        _write(tmp_path, "plugins/x/skills/a/templates/unused.md")
        result = self._run("--kind", "templates", "--root", str(tmp_path / "plugins"))
        assert (result.returncode, result.stderr) == (code, "")
        assert ("⚠ 32b: " in result.stdout) is not referenced

    @pytest.mark.parametrize(
        "args",
        [
            pytest.param(["--root", "plugins"], id="kind-missing"),
            pytest.param(["--kind", "modes"], id="root-missing"),
            pytest.param(["--kind", "rules", "--root", "plugins"], id="unknown-kind"),
        ],
    )
    def test_usage_error_exits_two(self, args: list[str]) -> None:
        """A missing or unknown argument is argparse's exit 2, never a silent success line."""
        result = self._run(*args)
        assert (result.returncode, result.stdout) == (2, "")
        assert "usage:" in result.stderr


class TestEstablishedAbsence:
    """A fragment is called dead only after every consumer of its skill was listed and read."""

    @pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="POSIX non-root file permissions")
    def test_unreadable_sole_consumer_leaves_fragment_undecided(self, tmp_path: Path) -> None:
        """An unreadable ``SKILL.md`` that loads ``live.md`` makes the scan incomplete, never ``live.md`` dead."""
        skill = _write(tmp_path, "plugins/x/skills/a/SKILL.md", "Load modes/live.md.\n")
        _write(tmp_path, "plugins/x/skills/a/modes/live.md")
        skill.chmod(0)
        try:
            report, code = cdf.check(tmp_path / "plugins", "modes")
        finally:
            skill.chmod(0o644)
        assert code == 1
        assert "scan incomplete" in report
        assert "⚠ 32a" not in report

    def test_dot_root_finds_same_candidates_as_absolute_root(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``--root .`` inside a plugin finds the same dead mode as that plugin's absolute path."""
        plugin = tmp_path / "cc_demo"
        _write(plugin, "skills/a/SKILL.md", "no references\n")
        _write(plugin, "skills/a/modes/lonely.md")
        monkeypatch.chdir(plugin)
        relative_report, relative_code = cdf.check(Path("."), "modes")
        absolute_report, absolute_code = cdf.check(plugin, "modes")
        assert (relative_code, absolute_code) == (1, 1)
        assert relative_report.count("⚠ 32a") == absolute_report.count("⚠ 32a") == 1

    def test_root_that_cannot_be_inspected_is_incomplete_scan(self, tmp_path: Path) -> None:
        """A root the OS refuses to inspect is an incomplete scan, never a missing root with everything referenced."""
        report, code = cdf.check(uninspectable_root(tmp_path, "plugins"), "templates")
        assert code == 1, report
        assert "scan incomplete" in report
        assert _TEMPLATES_OK not in report


def test_checkout_ancestors_cannot_supply_fragment_patterns(tmp_path):
    """Only paths inside the scan can make skills or mode consumers eligible."""
    root = tmp_path / "skills" / "modes" / "repo"
    _write(root, "codex-skills/demo/SKILL.md")
    _write(root, "codex-skills/demo/modes/unused.md")
    _write(root, "skills/demo/SKILL.md", "one.md")
    _write(root, "skills/demo/templates/one.md", "two.md")
    _write(root, "skills/demo/templates/two.md")
    assert cdf.check(root, "templates")[1] == 1
    assert cdf.check(root, "modes")[1] == 0


def test_owner_inspection_denial_marks_scan_incomplete(tmp_path, monkeypatch):
    """Permission errors checking the entry point cannot hide an entire skill."""
    owner = _write(tmp_path, "skills/demo/SKILL.md", "live.md")
    _write(tmp_path, "skills/demo/modes/live.md")
    inspect = os.stat

    def denied(path, *args, **kwargs):
        """Refuse the owner lookup as an inaccessible symlink target would."""
        if not isinstance(path, int) and Path(path) == owner:
            raise PermissionError(13, "denied")
        return inspect(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", denied)
    report, code = cdf.check(tmp_path, "modes")
    assert code == 1
    assert "SKILL.md: denied" in report
    assert "scan incomplete" in report


@pytest.mark.parametrize("prefix_length", [0, 65534])
def test_consumer_search_stops_after_reference(tmp_path, monkeypatch, prefix_length):
    """An early match in a large consumer must not load the rest of the file."""
    owner = _write(tmp_path, "skills/demo/SKILL.md", "x" * prefix_length + "live.md\n" + "x" * 1000000)
    _write(tmp_path, "skills/demo/modes/live.md")
    open_file = Path.open
    reads = []

    class Reader:
        """Track bytes read before the scan closes the consumer."""

        def __enter__(self):
            """Expose the real file."""
            self.stream = open_file(owner, "rb")
            return self.stream

        def __exit__(self, *args):
            """Record the amount consumed."""
            reads.append(self.stream.tell())
            self.stream.close()

    monkeypatch.setattr(Path, "open", lambda path, *a, **kw: Reader() if path == owner else open_file(path, *a, **kw))
    assert cdf.check(tmp_path, "modes")[1] == 0
    assert len(reads) == 1
    assert 0 < reads[0] < owner.stat().st_size


@_requires_symlink
def test_directory_link_counts_as_mode_without_descent(tmp_path):
    """A mode symlink is a candidate even when its destination is a directory."""
    owner = _write(tmp_path, "skills/demo/SKILL.md")
    link = owner.parent / "modes/orphan.md"
    link.parent.mkdir()
    link.symlink_to(owner.parent, target_is_directory=True)
    assert cdf.dead_fragments(tmp_path, cdf.KINDS["modes"]) == [(link.as_posix(), owner.parent.as_posix())]


@pytest.mark.skipif(os.name == "nt", reason="raw POSIX filename bytes")
@mock.patch.object(cdf, "_is_file_entry", autospec=True, return_value=True)
def test_dead_modes_sort_by_filesystem_bytes(is_file_entry, tmp_path, monkeypatch):
    """A raw byte below the UTF-8 lead byte sorts first even after surrogate decoding."""
    skill = _write(tmp_path, "skills/demo/SKILL.md").parent.as_posix()
    raw = skill + "/modes/" + os.fsdecode(b"\x80.md")
    accented = skill + "/modes/é.md"
    scan = cdf._Scan()
    monkeypatch.setattr(scan, "entries", lambda root: [accented, raw])
    assert cdf.candidates(tmp_path, cdf.KINDS["modes"], scan) == [raw, accented]
    assert cdf.dead_fragments(tmp_path, cdf.KINDS["modes"], scan) == [(raw, skill), (accented, skill)]
