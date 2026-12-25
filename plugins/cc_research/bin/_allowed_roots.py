"""Containment rule shared by the research helpers that open a path named on their command line.

Purpose: Keep one list of directories a run ledger, state file or fortify run may live in, so the helpers cannot drift
apart. Scope: A pure path comparison; the caller resolves the path first and reports a refusal in its own words. Used
by: read_state_field.py, retro_analyze.py and fortify_next_variant.py. fence_untrusted.py keeps its own check, which
refuses instead of continuing when no home directory can be determined.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def is_within_allowed_roots(resolved: Path) -> bool:
    """Report whether an already resolved path lies in a directory these helpers may read.

    Permitted roots (any one is sufficient):
      * The current working directory (treated as the project root)
      * The project's ``.experiments`` directory, which may itself be a link to another disk
      * ``~/.claude/projects`` (per-project session data; narrower than the full ``~/.claude`` tree)
      * The OS temporary directory

    Args:
        resolved: Path with every link and ``..`` already resolved; an unresolved one would be compared as text.

    Returns:
        ``True`` when the path equals or descends from one of the roots.

    Examples:
        >>> is_within_allowed_roots(Path.cwd().resolve() / "state.json")
        True
        >>> is_within_allowed_roots(Path(Path.cwd().anchor))
        False
    """
    project_root = Path.cwd().resolve()
    allowed_roots = (
        project_root,
        (project_root / ".experiments").resolve(),
        (Path(os.path.expanduser("~")) / ".claude" / "projects").resolve(),
        Path(tempfile.gettempdir()).resolve(),
    )
    return any(resolved.is_relative_to(root) for root in allowed_roots)
