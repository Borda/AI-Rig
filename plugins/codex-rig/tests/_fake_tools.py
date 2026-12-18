"""Portable fake ``uv`` and ``pre-commit`` executables for gate-environment provisioning tests.

Each fake logs its arguments and environment to ``calls.jsonl`` beside it. ``uv venv`` builds a real virtual
environment, ``pre-commit`` keeps a copy of the configuration file it was given as ``hook-config-seen.yaml``, and every
other call prints the configured diagnostic and exits with the configured status. A ``uv ... --show-settings`` query
answers with the index-locations block real uv prints for the command's ``--default-index`` and is not logged, so the
log holds only the steps a plan runs. The launchers are a POSIX shell script or a native Windows ``.cmd`` file, so
``shutil.which`` finds them on every supported OS.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

#: Body shared by every fake executable; its file stem names the tool it plays.
_FAKE_TOOL = """\
import json, os, subprocess, sys
from pathlib import Path
here = Path(__file__).resolve().parent
name = Path(__file__).stem
args = sys.argv[1:]
config = json.loads((here / "config.json").read_text(encoding="utf-8"))
if name == "uv" and "--show-settings" in args:
    index = args[args.index("--default-index") + 1] if "--default-index" in args else ""
    entry = f'                Index {{\\n                    given: Some(\\n                        "{index}",\\n' if index else ""
    entry += "                    ),\\n                },\\n" if index else ""
    sys.stdout.write("        index_locations: IndexLocations {\\n            indexes: [\\n" + entry
                     + "            ],\\n            flat_index: [],\\n            no_index: false,\\n        },\\n")
    raise SystemExit(0)
with (here / "calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps({"tool": name, "argv": args, "env": dict(os.environ)}) + "\\n")
if name == "uv" and args[:1] == ["venv"]:
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", args[-1]], check=True)
    raise SystemExit(0)
if name == "pre-commit":
    (here / "hook-config-seen.yaml").write_bytes(Path(args[args.index("--config") + 1]).read_bytes())
sys.stderr.write(config.get("output", ""))
raise SystemExit(config.get("exit", 0))
"""


def fake_bin(directory: Path, *tools: str, output: str = "", exit_code: int = 0) -> Path:
    """Create fake executables named ``tools`` in ``directory`` and return the directory.

    Args:
        directory: Directory to create and fill. Select it with ``use_fake_installers`` for gate plans.
        tools: Executable names, such as ``uv`` and ``pre-commit``.
        output: Diagnostic every call other than ``uv venv`` writes to standard error.
        exit_code: Status every call other than ``uv venv`` exits with.

    Returns:
        ``directory``.
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.json").write_text(json.dumps({"output": output, "exit": exit_code}), encoding="utf-8")
    for name in tools:
        script = directory / f"{name}.py"
        script.write_text(_FAKE_TOOL, encoding="utf-8")
        if os.name == "nt":
            (directory / f"{name}.cmd").write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
        else:
            launcher = directory / name
            launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
            launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR)
    return directory


def use_fake_installers(monkeypatch: pytest.MonkeyPatch, directory: Path) -> None:
    """Use only the fixture installers while keeping Git available for source reads."""
    # Windows prefers a native executable anywhere on PATH over a .cmd shim, even one in the first directory.
    which = shutil.which
    git = which("git")
    assert git
    monkeypatch.setenv("PATH", str(directory))
    monkeypatch.setattr(shutil, "which", lambda name, **kwargs: git if name == "git" else which(name, **kwargs))


def tool_calls(directory: Path) -> list[dict]:
    """Return the logged calls of the fake executables in ``directory``, oldest first."""
    log = directory / "calls.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []
