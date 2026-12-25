"""Prove ``review_reject_gate.py`` admits only canonical reject grounds and real evidence files.

The Initial and Late route blocks of the acceptance gate hand the two reject files to this helper and pipe its value to
``run_record.py set``. The helper is the whole validation, so these tests pin every refusal and the exact value it
prints; the fence-level tests next door prove the blocks relay both the value and the refusals.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import review_reject_gate as gate

_PLUGIN = Path(__file__).resolve().parents[2]
_SCRIPT = _PLUGIN / "bin" / "review_reject_gate.py"
_GATE_MODE = _PLUGIN / "skills" / "review" / "modes" / "acceptance-gate.md"
_NO_GROUND = "! BLOCKED — reject-ground.txt holds no canonical ground code; write one of the eight and rerun"
_NO_EVIDENCE = "! BLOCKED — reject-evidence.md missing, empty or a symlink"
_NO_DIRECTORY = "! BLOCKED — original report directory unavailable"
_EVIDENCE_TEXT = "Contributor text with $(touch ran) and `$VALUE` stays data.\n"


def _symlinks_supported() -> bool:
    """Probe whether this account may create symbolic links; native Windows needs a privilege."""
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(Path(tmp) / "target", Path(tmp) / "link")
        except (OSError, NotImplementedError):
            return False
    return True


_needs_symlinks = pytest.mark.skipif(not _symlinks_supported(), reason="symbolic links need a privilege here")


def _report(tmp_path: Path, ground: bytes | None = b"REJECT_SCOPE\n", evidence: str | None = _EVIDENCE_TEXT) -> Path:
    """Create a report directory holding the reject files; ``None`` leaves that file out."""
    directory = tmp_path / "report"
    directory.mkdir()
    if ground is not None:
        (directory / "reject-ground.txt").write_bytes(ground)
    if evidence is not None:
        (directory / "reject-evidence.md").write_text(evidence, encoding="utf-8", newline="\n")
    return directory


def _run(*args: str) -> subprocess.CompletedProcess[bytes]:
    """Run the helper isolated, as the shipped blocks do, and capture raw bytes."""
    return subprocess.run([sys.executable, "-I", str(_SCRIPT), *args], capture_output=True, check=False, timeout=60)


def _prose_grounds() -> list[str]:
    """Read the eight ground codes from the gate's numbered list, in the order the prose gives them."""
    pattern = re.compile(r"^\d+\. \*\*(REJECT_[A-Z]+)\*\*")
    lines = _GATE_MODE.read_text(encoding="utf-8").splitlines()
    return [match[1] for match in (pattern.match(line) for line in lines) if match]


def test_ground_enum_matches_gate_prose_list() -> None:
    """The helper's eight codes equal the numbered list the orchestrator picks from, in the same order."""
    assert [ground.value for ground in gate.RejectGround] == _prose_grounds()
    assert len(_prose_grounds()) == 8


@pytest.mark.parametrize("ground", [pytest.param(ground.value, id=ground.value) for ground in gate.RejectGround])
@pytest.mark.parametrize("route", [pytest.param(route.value, id=route.value) for route in gate.Route])
def test_value_carries_ground_route_evidence_and_report_dir(tmp_path: Path, ground: str, route: str) -> None:
    """Every ground on both routes yields the five-key decision the resume rule reads back."""
    report = _report(tmp_path, ground=f"{ground}\n".encode())
    done = _run("value", "--route", route, "--report-dir", report.as_posix())
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(done.stdout) == {
        "state": "reject-prepared",
        "route": route,
        "ground": ground,
        "evidence": f"{report.as_posix()}/reject-evidence.md",
        "report_dir": report.as_posix(),
    }


def test_value_is_one_lf_terminated_compact_line(tmp_path: Path) -> None:
    """The output is one LF-only JSON line with no spaces, byte-stable on every OS."""
    report = _report(tmp_path)
    done = _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert done.returncode == 0
    assert done.stdout.endswith(b"}\n")
    assert done.stdout.count(b"\n") == 1
    assert b"\r" not in done.stdout
    assert b'", "' not in done.stdout
    assert done.stderr == b""


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(b"REJECT_SCOPE\n", id="lf"),
        pytest.param(b"REJECT_SCOPE\r\n", id="crlf"),
        pytest.param(b"REJECT_SCOPE", id="no-newline"),
        pytest.param(b"REJECT_SCOPE\r", id="carriage-return-only"),
        pytest.param(b"REJECT_SCOPE\nsecond line is ignored\n", id="extra-lines"),
    ],
)
def test_ground_line_endings_are_accepted(tmp_path: Path, line: bytes) -> None:
    """A Write-tool file may end in LF, CRLF, nothing or a lone CR; only the first line counts."""
    report = _report(tmp_path, ground=line)
    done = _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert done.returncode == 0, done.stdout
    assert json.loads(done.stdout)["ground"] == "REJECT_SCOPE"


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"", id="empty-file"),
        pytest.param(b"\n", id="blank-line"),
        pytest.param(b"\nREJECT_SCOPE\n", id="ground-on-second-line"),
        pytest.param(b"REJECT_OTHER\n", id="unknown-code"),
        pytest.param(b"reject_scope\n", id="lower-case"),
        pytest.param(b" REJECT_SCOPE\n", id="leading-space"),
        pytest.param(b"REJECT_SCOPE \n", id="trailing-space"),
        pytest.param(b"REJECT_SCOPE\r\r\n", id="two-carriage-returns"),
        pytest.param(b'REJECT_SCOPE $(touch "$TMPDIR/ran")\n', id="shell-text"),
        pytest.param(b"REJECT_SCOPE" + b"x" * 200 + b"\n", id="overlong-line"),
        pytest.param(b"\xff\xfeREJECT_SCOPE\n", id="invalid-utf8-prefix"),
    ],
)
def test_unusable_ground_is_refused(tmp_path: Path, content: bytes) -> None:
    """Anything but exactly one canonical code on line one refuses, with the fixed reason and no file content."""
    report = _report(tmp_path, ground=content)
    done = _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert (done.returncode, done.stdout.decode("utf-8")) == (1, f"{_NO_GROUND}\n")
    assert not (tmp_path / "ran").exists()


def test_missing_ground_file_is_refused(tmp_path: Path) -> None:
    """A report directory with no ground file refuses like an empty one."""
    report = _report(tmp_path, ground=None)
    done = _run("value", "--route", "late", "--report-dir", report.as_posix())
    assert (done.returncode, done.stdout.decode("utf-8")) == (1, f"{_NO_GROUND}\n")


def test_ground_path_that_is_a_directory_is_refused(tmp_path: Path) -> None:
    """A directory named like the ground file is unreadable as a file and refuses, never a traceback."""
    report = _report(tmp_path, ground=None)
    (report / "reject-ground.txt").mkdir()
    done = _run("value", "--route", "late", "--report-dir", report.as_posix())
    assert (done.returncode, done.stdout.decode("utf-8"), done.stderr) == (1, f"{_NO_GROUND}\n", b"")


@pytest.mark.parametrize(
    "evidence",
    [
        pytest.param(None, id="missing"),
        pytest.param("", id="empty"),
    ],
)
def test_missing_or_empty_evidence_is_refused(tmp_path: Path, evidence: str | None) -> None:
    """An absent or zero-byte evidence file refuses; a valid ground does not rescue it."""
    report = _report(tmp_path, evidence=evidence)
    done = _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert (done.returncode, done.stdout.decode("utf-8")) == (1, f"{_NO_EVIDENCE}\n")


def test_evidence_directory_is_refused(tmp_path: Path) -> None:
    """A directory named like the evidence file is not a regular file."""
    report = _report(tmp_path, evidence=None)
    (report / "reject-evidence.md").mkdir()
    done = _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert (done.returncode, done.stdout.decode("utf-8")) == (1, f"{_NO_EVIDENCE}\n")


@_needs_symlinks
def test_evidence_symlink_is_refused_even_with_content_behind_it(tmp_path: Path) -> None:
    """A link passes `-f`-style tests through its target; the gate refuses the link itself."""
    report = _report(tmp_path, evidence=None)
    target = tmp_path / "elsewhere.md"
    target.write_text(_EVIDENCE_TEXT, encoding="utf-8", newline="\n")
    os.symlink(target, report / "reject-evidence.md")
    done = _run("value", "--route", "late", "--report-dir", report.as_posix())
    assert (done.returncode, done.stdout.decode("utf-8")) == (1, f"{_NO_EVIDENCE}\n")


@pytest.mark.parametrize(
    "report_dir",
    [
        pytest.param("", id="empty-string"),
        pytest.param("does/not/exist", id="missing-directory"),
        pytest.param("x" * 300 + "/report", id="component-longer-than-file-system-allows"),
    ],
)
def test_unavailable_report_dir_is_refused(report_dir: str) -> None:
    """An empty or non-existent report directory refuses before any file is read; an empty path is not the cwd."""
    done = _run("value", "--route", "initial", "--report-dir", report_dir)
    assert (done.returncode, done.stdout.decode("utf-8")) == (1, f"{_NO_DIRECTORY}\n")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this OS has no named pipes")
def test_ground_fifo_is_refused_without_waiting(tmp_path: Path) -> None:
    """A named pipe with no writer in place of the ground file refuses at once instead of blocking the gate."""
    report = _report(tmp_path, ground=None)
    os.mkfifo(report / "reject-ground.txt")
    done = _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert (done.returncode, done.stdout.decode("utf-8")) == (1, f"{_NO_GROUND}\n")


def test_report_dir_that_is_a_file_is_refused(tmp_path: Path) -> None:
    """A regular file in place of the directory refuses as unavailable."""
    path = tmp_path / "report"
    path.write_text("x", encoding="utf-8")
    done = _run("value", "--route", "initial", "--report-dir", path.as_posix())
    assert (done.returncode, done.stdout.decode("utf-8")) == (1, f"{_NO_DIRECTORY}\n")


def test_checks_run_directory_then_ground_then_evidence(tmp_path: Path) -> None:
    """With every check failing, the first in the shell block's old order names the refusal."""
    report = _report(tmp_path, ground=b"nonsense\n", evidence=None)
    ground_first = _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert ground_first.stdout.decode("utf-8") == f"{_NO_GROUND}\n"
    (report / "reject-ground.txt").write_bytes(b"REJECT_GOAL\n")
    evidence_next = _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert evidence_next.stdout.decode("utf-8") == f"{_NO_EVIDENCE}\n"


def test_evidence_path_is_plain_concatenation(tmp_path: Path) -> None:
    """A trailing slash on the report directory is kept, because the consumer compares the exact string it wrote."""
    report = _report(tmp_path)
    given = f"{report.as_posix()}/"
    done = _run("value", "--route", "initial", "--report-dir", given)
    value = json.loads(done.stdout)
    assert (value["evidence"], value["report_dir"]) == (f"{given}/reject-evidence.md", given)


def test_evidence_content_never_reaches_output(tmp_path: Path) -> None:
    """The helper stats the evidence file and never opens it, so contributor text cannot appear on stdout or stderr."""
    marker = "CONTRIBUTOR-MARKER-7f3a"
    report = _report(tmp_path, evidence=f"{marker} $(touch ran)\n")
    done = _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert done.returncode == 0
    assert marker.encode() not in done.stdout + done.stderr


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([], id="no-subcommand"),
        pytest.param(["value"], id="no-options"),
        pytest.param(["value", "--route", "middle", "--report-dir", "x"], id="unknown-route"),
        pytest.param(["value", "--route", "initial"], id="no-report-dir"),
        pytest.param(["record", "--route", "initial", "--report-dir", "x"], id="unknown-subcommand"),
    ],
)
def test_argument_errors_exit_two(args: list[str]) -> None:
    """A malformed command line is argparse's exit 2, distinct from a refusal's exit 1."""
    done = _run(*args)
    assert done.returncode == 2
    assert done.stdout == b""


def test_help_lists_both_routes() -> None:
    """``--help`` documents the closed route set the blocks pass."""
    done = _run("value", "--help")
    assert done.returncode == 0
    assert b"{initial,late}" in done.stdout


def test_refusal_leaves_the_report_directory_untouched(tmp_path: Path) -> None:
    """The helper writes nothing: a refusal and a success both leave the directory listing unchanged."""
    report = _report(tmp_path, evidence=None)
    before = {path.name for path in report.iterdir()}
    _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert {path.name for path in report.iterdir()} == before
    (report / "reject-evidence.md").write_text(_EVIDENCE_TEXT, encoding="utf-8", newline="\n")
    _run("value", "--route", "initial", "--report-dir", report.as_posix())
    assert {path.name for path in report.iterdir()} == {*before, "reject-evidence.md"}
