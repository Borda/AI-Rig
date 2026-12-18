"""Run Codemap's captured commands through the shared executable and timeout policy.

Purpose:
    Keep the installed plugin's Git lookups and CLI queries independent of the checkout being scanned.
Scope:
    Resolve the executable before switching working directories. Decode both text streams only after the
    process has finished so a Windows pipe reader cannot hide a decoding failure.
Usage:
    Pass an argument sequence and a timeout to run_text. Use checked_output for byte-oriented Git records.
Outputs:
    Return a text CompletedProcess or the successful command's stdout bytes, respectively.
Failure:
    Propagate launch errors, timeouts and invalid UTF-8. Checked calls raise CalledProcessError on failure.
Used by:
    The scanner, query engine, CLI, installation probes, hooks and standalone skill helpers.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

_BIN = Path(__file__).resolve().parents[2] / "bin"
if str(_BIN) not in sys.path:
    sys.path.insert(0, str(_BIN))

from _path_executable import find_on_path, kill_tree, program_command, run_bounded  # noqa: E402

__all__ = ["checked_output", "find_on_path", "kill_tree", "program_command", "run_bounded", "run_text"]


def run_text(
    argv: Sequence[str],
    *,
    timeout: float,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_bytes: bytes | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Decode both pipes in the caller and preserve text diagnostics on checked failures."""
    command = program_command(argv[0], argv[1:])
    result = run_bounded(command, timeout=timeout, cwd=cwd, env=env, input=input_bytes)
    completed = subprocess.CompletedProcess(
        result.args, result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")
    )
    if check:
        completed.check_returncode()
    return completed


def checked_output(argv: Sequence[str], *, timeout: float, cwd: str | Path | None = None) -> bytes:
    """Keep filename records byte-exact and reject failed commands before interpreting their output."""
    result = run_bounded(program_command(argv[0], argv[1:]), timeout=timeout, cwd=cwd)
    result.check_returncode()
    return result.stdout
