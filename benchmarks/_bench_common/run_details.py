"""State which model, tool and source versions produced a benchmark result."""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

#: Source trees whose uncommitted edits change what a run measures.
_MEASURED_SOURCES = ("plugins/codemap-py", "benchmarks")


def _git(root: Path, *arguments: str) -> bytes:
    """Return the output of one read-only Git command in ``root``."""
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, check=True, timeout=60).stdout  # noqa: S603, S607 - fixed argv, git resolved via PATH on purpose


def source_state(root: Path) -> dict[str, Any]:
    """Describe the measured source: commit, Codemap version and a hash of any uncommitted edits.

    ``uncommitted_diff_sha256`` is ``None`` for committed source. A value means the commit alone does not reproduce the
    run; the same diff has to be applied first.
    """
    diff = _git(root, "diff", "HEAD", "--", *_MEASURED_SOURCES)
    manifest = json.loads((root / "plugins/codemap-py/.claude-plugin/plugin.json").read_text(encoding="utf-8"))
    return {
        "harness_commit": _git(root, "rev-parse", "HEAD").decode("utf-8").strip(),
        "uncommitted_diff_sha256": hashlib.sha256(diff).hexdigest() if diff else None,
        "codemap_py_version": manifest["version"],
        "platform": platform.platform(),
        "python": platform.python_version(),
    }


def observed_identity(event_streams: Iterable[Sequence[Mapping[str, Any]]]) -> dict[str, list[str]]:
    """Return the model IDs and Claude Code versions the provider streams themselves reported.

    Examples:
        >>> init = {"type": "system", "subtype": "init", "model": "claude-x-1", "claude_code_version": "2.0.0"}
        >>> observed_identity([[init, {"type": "assistant"}]])
        {'observed_model_ids': ['claude-x-1'], 'claude_code_versions': ['2.0.0']}
    """
    models: set[str] = set()
    versions: set[str] = set()
    for events in event_streams:
        for event in events:
            if event.get("type") == "system" and event.get("subtype") == "init":
                models.add(str(event.get("model", "unknown")))
                versions.add(str(event.get("claude_code_version", "unknown")))
            elif event.get("type") == "result":
                models.update(event.get("modelUsage") or {})
    return {"observed_model_ids": sorted(models), "claude_code_versions": sorted(versions)}


def detail_lines(details: Mapping[str, Any]) -> list[str]:
    """Render run details as Markdown header lines for a report.

    Examples:
        >>> detail_lines({"requested_model_ids": {"opus": "claude-x-1"}, "repetitions": 1})
        ['**Requested model ids**: opus=claude-x-1  ', '**Repetitions**: 1  ']
    """
    lines = []
    for key, value in details.items():
        if isinstance(value, Mapping):
            value = ", ".join(f"{name}={item}" for name, item in value.items())
        elif isinstance(value, (list, tuple)):
            value = ", ".join(map(str, value)) or "none reported"
        elif value is None:
            value = "none"
        lines.append(f"**{key.replace('_', ' ').capitalize()}**: {value}  ")
    return lines
