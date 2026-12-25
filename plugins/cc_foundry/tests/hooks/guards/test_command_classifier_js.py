"""The shared command classifier (``hooks/lib/command-classifier.js``) on the guard corpus.

One parser decides, for the push guard, the gh write guard and the approval writer alike, whether a git invocation
pushes, forces or only dry-runs, and which approval scope a gh invocation needs. The guards hold no copy of it: a test
here fails when either guard script defines its own push or gh scope parser again.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from _guard_corpus import (
    CLASSIFIER,
    COMMIT_GUARD,
    GH_SCOPES,
    GH_WRITE_GUARD,
    GIT_CLASSIFICATIONS,
    HOOKS_DIR,
    classify,
    run_hook,
)
from _limits import HANG_LIMIT

_requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is required")


@_requires_node
@pytest.mark.parametrize(
    ("args", "expected"), [pytest.param(*value, id=key) for key, value in GIT_CLASSIFICATIONS.items()]
)
def test_git_invocation_classification(args: list[str], expected: tuple[bool, bool, bool]) -> None:
    """The classifier reports whether read git arguments push, force, or only dry-run."""
    verdict = classify("classifyGit", args)
    assert (verdict["push"], verdict["force"], verdict["dryRun"]) == expected


@_requires_node
@pytest.mark.parametrize(("args", "expected"), [pytest.param(*value, id=key) for key, value in GH_SCOPES.items()])
def test_gh_invocation_scope(args: list[str], expected: str) -> None:
    """The classifier names the approval scope a gh invocation needs."""
    assert classify("ghScopeId", args) == expected


# V8 reports parsed definitions, including uncalled arrow functions. Imported functions retain their defining module.
LOCAL_PARSERS = """
const { Session } = require('node:inspector');
const { pathToFileURL } = require('node:url');
const [guard, classifier] = process.argv.slice(1);
const shared = Object.keys(require(classifier));
const session = new Session();
session.connect();
session.post('Profiler.enable');
session.post('Profiler.startPreciseCoverage', { detailed: true });
require(guard);
session.post('Profiler.takePreciseCoverage', {}, (error, { result }) => {
  if (error) throw error;
  const { functions } = result.find(({ url }) => url === pathToFileURL(require.resolve(guard)).href);
  process.stdout.write(JSON.stringify(functions.map(f => f.functionName).filter(name => shared.includes(name))));
});
"""


@_requires_node
@pytest.mark.parametrize("guard", [COMMIT_GUARD, GH_WRITE_GUARD, HOOKS_DIR / "lib" / "approval-grants.js"])
def test_guards_define_no_parser_of_their_own(guard: Path) -> None:
    """Guards import parser functions without defining shared names locally."""
    out = subprocess.check_output(
        ["node", "-e", LOCAL_PARSERS, str(guard), str(CLASSIFIER)], stdin=subprocess.DEVNULL, timeout=HANG_LIMIT
    )
    local_parsers = json.loads(out)
    assert local_parsers == []


@_requires_node
def test_push_guard_uses_shared_classification(tmp_path: Path) -> None:
    """The hook uses the shared classifier's force verdict even when the command looks like a dry run."""
    preload = tmp_path / "trace-classifier.js"
    preload.write_text(
        f"const classifier = require({json.dumps(str(CLASSIFIER))});\n"
        "const classifyGit = classifier.classifyGit;\n"
        "classifier.classifyGit = (args) => ({ ...classifyGit(args), force: true });\n",
        encoding="utf-8",
    )
    command = "git push --dry-run origin main"
    allowed = run_hook(COMMIT_GUARD, command, tmp_path)
    blocked = run_hook(COMMIT_GUARD, command, tmp_path, node_args=("--require", str(preload)))

    assert (allowed.returncode, allowed.stdout, allowed.stderr) == (0, "", "")
    assert blocked.returncode == 2, blocked.stderr
    assert "force-push is forbidden" in blocked.stderr.lower()


@_requires_node
def test_force_push_is_blocked_when_exact_inspection_throws(tmp_path: Path) -> None:
    """A lexer failure keeps the coarse force verdict and its blocking exit code."""
    preload = tmp_path / "fail-exact-lexer.js"
    lexer_path = HOOKS_DIR / "lib" / "shell-git.js"
    preload.write_text(
        f"const lexer = require({json.dumps(str(lexer_path))});\n"
        "lexer.gitSubcommandArgs = () => { throw new Error('injected lexer failure'); };\n",
        encoding="utf-8",
    )
    proc = run_hook(COMMIT_GUARD, "git push --force origin main", tmp_path, node_args=("--require", str(preload)))
    assert proc.returncode == 2, proc.stderr
    assert "force-push is forbidden" in proc.stderr.lower()
