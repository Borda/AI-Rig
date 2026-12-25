"""A gh approval binds the content the gh command actually reads or publishes (``approval-store.js`` ``ghBinding``).

* A file operand is hashed where the operating system opens it: ``<symlink>/..`` resolves through the link target, not
  lexically, so the digest follows the file gh reads.
* A ``--source`` directory a ``gh repo create … --push`` publishes is bound to its Git content: a new commit there
  after the approval changes the binding (or the command is refused a binding at all).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from _guard_corpus import HOOKS_DIR, new_checkout
from _hook_env import _clean_env, _symlinks_supported
from _limits import HANG_LIMIT

STORE = HOOKS_DIR / "lib" / "approval-store.js"

_requires_node_and_git = pytest.mark.skipif(
    shutil.which("node") is None or shutil.which("git") is None, reason="node and git are required"
)


def _binding(command: str, cwd: Path) -> dict:
    """Return the store's binding of one gh command run from ``cwd``."""
    script = "const s = require(process.argv[1]); process.stdout.write(JSON.stringify(s.ghBinding(process.argv[2], process.argv[3])));"
    out = subprocess.run(
        ["node", "-e", script, str(STORE), command, str(cwd)],
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=HANG_LIMIT,
        env=_clean_env(),
    )
    return json.loads(out.stdout)


@_requires_node_and_git
@pytest.mark.skipif(not _symlinks_supported(), reason="symlinks need privileges on this host")
def test_digest_follows_the_file_a_symlinked_path_opens(tmp_path: Path) -> None:
    """``link/../body.md`` names the file beside the link target; changing that file changes the binding."""
    checkout = new_checkout(tmp_path)
    (checkout / "sub" / "inner").mkdir(parents=True)
    (checkout / "link").symlink_to(checkout / "sub" / "inner", target_is_directory=True)
    (checkout / "body.md").write_text("decoy\n", encoding="utf-8")
    opened = checkout / "sub" / "body.md"
    opened.write_text("approved\n", encoding="utf-8")
    command = "gh pr create --title t --body-file link/../body.md"
    before = _binding(command, checkout)
    opened.write_text("swapped after approval\n", encoding="utf-8")
    after = _binding(command, checkout)
    assert before["files_sha256"] is None or before["files_sha256"] != after["files_sha256"]


@_requires_node_and_git
def test_source_directory_binding_follows_its_commits(tmp_path: Path) -> None:
    """A ``--source`` directory's binding changes when a commit lands there after the approval."""
    checkout = new_checkout(tmp_path)
    command = "gh repo create o/new --private --source . --push"
    before = _binding(command, checkout)
    env = _clean_env(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-m", "after approval"],
        cwd=checkout,
        env=env,
        check=True,
        timeout=HANG_LIMIT,
    )
    after = _binding(command, checkout)
    assert before["files_sha256"] is None or before["files_sha256"] != after["files_sha256"]
