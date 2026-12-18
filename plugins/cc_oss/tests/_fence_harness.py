"""Run one shipped ``bash`` fence of a mode file against the real ``run_record.py`` and a stub plugin root.

Mode-file contract tests that only match command text stay green when an ``exit`` or a ``--head`` is dropped. These
helpers execute the fence instead: they extract it from the shipped Markdown, run it under ``bash`` with sentinels in a
private ``TMPDIR``, a ``python`` on PATH that is this interpreter, an optional ``jq`` that behaves like native-Windows
``jq`` (CR line endings unless ``-b``), and a plugin root carrying the real ``run_record.py`` beside stub helpers.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from _process import run_shell_script

PLUGIN = Path(__file__).resolve().parent.parent
RECORD_SCRIPT = PLUGIN / "bin" / "run_record.py"
RESOLVE_MODES = PLUGIN / "skills" / "resolve" / "modes"
REVIEW_MODES = PLUGIN / "skills" / "review" / "modes"
HEAD = "a" * 40
OTHER_HEAD = "b" * 40
SESSION = "fence-session"


def _find_bash() -> str | None:
    """Return a POSIX bash; on native Windows prefer Git Bash over the WSL launcher in System32."""
    found = shutil.which("bash")
    if os.name != "nt":
        return found
    git = shutil.which("git")
    if git:
        for candidate in (Path(git).parents[1] / "bin" / "bash.exe", Path(git).parents[1] / "usr" / "bin" / "bash.exe"):
            if candidate.is_file():
                return str(candidate)
    return None if found is None or "system32" in found.lower() else found


BASH = _find_bash()
JQ = shutil.which("jq")
#: Skip only when the fence's own tools are missing; every other check in a module still runs.
needs_shell_tools = pytest.mark.skipif(BASH is None or JQ is None, reason="the fences need bash and jq on PATH")

_CRLF_JQ = """#!/usr/bin/env bash
is_binary() {{
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --) break ;;
            --arg|--argjson|--rawfile|--slurpfile|--argfile) shift 2 || break ;;
            --indent|--from-file|--library-path|-f|-L) shift || break ;;
            --binary) return 0 ;;
            --*|-L*) ;;
            -*b*) return 0 ;;
        esac
        shift
    done
    return 1
}}
if is_binary "$@"; then exec {jq} "$@"; fi
{jq} -b "$@" | awk '{{ printf "%s\\r\\n", $0 }}'
exit "${{PIPESTATUS[0]}}"
"""
_RESOLVER = "import sys\nfrom pathlib import Path\nprint(Path(__file__).resolve().parent.parent.as_posix())\n"


def bash_fences(path: Path) -> list[str]:
    """Return every Bash fence from a Markdown file in source order."""
    fences: list[str] = []
    body: list[str] | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        if body is None and line.strip() == "```bash":
            body = []
        elif body is not None and line.strip() == "```":
            fences.append("\n".join(body) + "\n")
            body = None
        elif body is not None:
            body.append(line)
    return fences


def fence_containing(path: Path, needle: str) -> str:
    """Return the one Bash fence in the file whose body contains the marker."""
    matches = [fence for fence in bash_fences(path) if needle in fence]
    assert len(matches) == 1, f"{path.name}: {len(matches)} fences contain {needle!r}"
    return matches[0]


# Pin the inventory independently of the text matching check/read. A missing command must drop a test.
RESUME_FENCES = {
    "resolve-comment-dispatch-1",
    "resolve-conflict-resolution-7",
    "resolve-dispatch-closeout-0",
    "resolve-dispatch-phase1-0",
    "resolve-dispatch-phase2-1",
    "resolve-dispatch-phase3-0",
    "resolve-dispatch-prelude-0",
    "resolve-exec-approval-7",
    "resolve-final-report-1",
    "resolve-item-selection-2",
    "resolve-lint-qa-gate-8",
    "resolve-push-0",
    "resolve-report-intake-2",
    "resolve-report-merge-2",
    "resolve-run-coordination-3",
    "review-agent-launch-5",
    "review-blind-solve-0",
    "review-ci-status-2",
    "review-claim-repro-8",
    "review-codemap-context-4",
    "review-post-agent-10",
    "review-provision-env-2",
    "review-reply-1",
    "review-reply-4",
}


def resume_fences(*, requires_read: bool) -> dict[str, tuple[str, str]]:
    """Find resume fences separately from the expected inventory.

    A fence resumes through ``resume`` (check and read in one process) or through ``check`` followed by ``read``.
    """
    cases = {}
    for path in sorted([*RESOLVE_MODES.glob("*.md"), *REVIEW_MODES.glob("*.md")]):
        skill = path.parent.parent.name
        for index, fence in enumerate(bash_fences(path)):
            resumes = 'run_record.py" resume --run-dir' in fence
            if not resumes and 'run_record.py" check --run-dir' not in fence:
                continue
            if path.stem == "checkout" or "_RR_CHECK=$(" in fence:
                continue  # These checks bind or initialize a run, rather than resume it.
            if requires_read and not resumes and 'run_record.py" read --run-dir' not in fence:
                continue
            cases[f"{skill}-{path.stem}-{index}"] = (skill, fence)
    return cases


def _shim(path: Path, text: str) -> None:
    """Write an executable shell stand-in."""
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(0o755)


class FenceHarness:
    """A stub plugin root, a TMPDIR for sentinels and a PATH whose ``python`` (and optionally ``jq``) is controlled."""

    def __init__(self, tmp_path: Path, *, crlf_jq: bool = False) -> None:
        self.root = tmp_path / "plugin"
        (self.root / "bin").mkdir(parents=True)
        shutil.copy2(RECORD_SCRIPT, self.root / "bin" / "run_record.py")
        for shipped in ("write_sentinel.py", "_sentinel_io.py", "resolve_branch_mutex.py", "_path_executable.py"):
            shutil.copy2(RECORD_SCRIPT.parent / shipped, self.root / "bin" / shipped)
        (self.root / "bin" / "resolve_plugin_root.py").write_text(_RESOLVER, encoding="utf-8", newline="\n")
        self.tmpdir = tmp_path / "tmpdir"
        self.tmpdir.mkdir()
        shims = tmp_path / "shims"
        shims.mkdir()
        _shim(shims / "python", f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" "$@"\n')
        if crlf_jq:
            _shim(shims / "jq", _CRLF_JQ.format(jq=f'"{Path(str(JQ)).as_posix()}"'))
        self.env = {
            **os.environ,
            "PATH": f"{shims}{os.pathsep}{os.environ.get('PATH', '')}",
            "CLAUDE_PLUGIN_ROOT": self.root.as_posix(),
            "CLAUDE_CODE_SESSION_ID": SESSION,
            "TMPDIR": self.tmpdir.as_posix(),
        }

    def stub(self, name: str, code: str) -> None:
        """Place a Python stand-in for ``bin/<name>`` in the stub plugin root.

        The stand-in prints LF on every OS, as the shipped helpers do, so a fence reading its first line never keeps a
        carriage return on Windows.
        """
        preamble = "import sys\nsys.stdout.reconfigure(newline='\\n')\n"
        lines = code.splitlines(keepends=True)
        # Future imports must stay first, so the preamble goes after the last one.
        after = max((n + 1 for n, line in enumerate(lines) if line.startswith("from __future__ import")), default=0)
        stand_in = "".join(lines[:after]) + preamble + "".join(lines[after:])
        (self.root / "bin" / name).write_text(stand_in, encoding="utf-8", newline="\n")

    def watch_rows(self, rows: list[dict[str, str]]) -> None:
        """Make the stub ``agent_watch.py`` print ``rows`` as its agent list."""
        self.stub("agent_watch.py", f"print({json.dumps({'agents': rows})!r})\n")

    def sentinel(self, name: str, value: Path | str) -> None:
        """Write one session sentinel the fence reads with ``IFS= read -r``."""
        text = value.as_posix() if isinstance(value, Path) else value
        (self.tmpdir / f"{name}-{SESSION}").write_text(text + "\n", encoding="utf-8", newline="\n")

    def run(self, fence: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        """Run ``fence`` under bash with this harness's environment, in ``cwd`` when given."""
        return run_shell_script(
            str(BASH),
            fence,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self.env,
            check=False,
            timeout=60,
        )


def init_record(run_dir: Path, skill: str, head: str = HEAD) -> None:
    """Create a fresh run record in ``run_dir`` with the real helper."""
    run_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [sys.executable, str(RECORD_SCRIPT), "init", "--run-dir", str(run_dir), "--skill", skill, "--head", head],
        check=True,
        capture_output=True,
    )


def record(run_dir: Path) -> dict[str, Any]:
    """Return the stored run record."""
    return json.loads((run_dir / "run-record.json").read_text(encoding="utf-8"))


def roles(stored: dict[str, Any], section: str) -> dict[str, str]:
    """Map role id to status for one role section."""
    return {entry["role"]: entry["status"] for entry in stored[section]}
