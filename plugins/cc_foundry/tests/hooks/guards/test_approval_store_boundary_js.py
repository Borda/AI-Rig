"""Every hook reaches approval records only through the approval store (``hooks/lib/approval-store.js``).

The store owns the record format, scope binding, reservation, spend and revoke; its record backend
(``hooks/lib/approval-grants.js``) is loaded by the store alone. Two checks hold the boundary:

Real hook invocations trace the resolved backend module and accesses to approval record paths. The trace must show the
store loading the backend and each record access coming from the store or its backend.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from _hook_env import _clean_env
from _limits import HANG_LIMIT

PLUGINS_DIR = Path(__file__).resolve().parents[4]
HOOKS_DIR = PLUGINS_DIR / "cc_foundry" / "hooks"
STORE = "approval-store.js"
BACKEND = "approval-grants.js"
#: Guard runs that each consult the store: a push, a gh write, the grant check and a self-grant attempt.
GUARD_RUNS = (
    ("commit-guard.js", "git push origin main", 2),
    ("gh-write-guard.js", "gh issue close 1", 2),
    ("approval-guard.js", "cp x .git/claude-git-approval.json", 2),
    ("github-read-allow.js", "gh pr view 1", 0),
    ("commit-guard.js", None, 1),
)
#: Preload recording the calling script of every ``fs`` call whose first argument names an approval record.
PRELOAD = r"""
const fs = require("fs");
const Module = require("module");
const log = process.env.RECORD_ACCESS_LOG;
const backend = require.resolve(process.env.RECORD_BACKEND);
const load = Module._load;
Module._load = function (request, parent, ...args) {
  const resolved = Module._resolveFilename(request, parent);
  if (resolved === backend) {
    fs.appendFileSync(log, JSON.stringify({ call: "require", caller: parent.filename }) + "\n");
  }
  return load.call(this, request, parent, ...args);
};
const skip = (file) => !file || file === __filename || file.startsWith("node:");
for (const name of Object.keys(fs)) {
  const original = fs[name];
  if (typeof original !== "function" || !/Sync$/.test(name) || name === "appendFileSync") continue;
  const wrapper = function (...args) {
    const target = typeof args[0] === "string" ? args[0] : "";
    if (/-approval\.json(?:$|\.)/.test(target)) {
      const frames = String(new Error().stack).split("\n").slice(1);
      const caller = frames
        .map((line) => (/\(?((?:[A-Za-z]:)?[^():]+\.js):\d+:\d+\)?$/.exec(line.trim()) || [])[1])
        .find((file) => !skip(file));
      fs.appendFileSync(log, JSON.stringify({ call: name, target, caller: caller || "" }) + "\n");
    }
    return original.apply(this, args);
  };
  // Keep attached variants such as `realpathSync.native`.
  fs[name] = Object.assign(wrapper, original);
}
"""

_requires_node_and_git = pytest.mark.skipif(
    shutil.which("node") is None or shutil.which("git") is None, reason="node and git are required"
)


def record_access_callers(hooks_dir: Path, checkout: Path, tmp_path: Path) -> list[list[dict]]:
    """Run the guards on real payloads and collect backend loads and record accesses."""
    preload = tmp_path / "record-access-preload.js"
    preload.write_text(PRELOAD, encoding="utf-8")
    log = tmp_path / "record-access.log"
    env = _clean_env(
        CLAUDE_PROJECT_DIR=str(checkout), RECORD_ACCESS_LOG=str(log), RECORD_BACKEND=str(hooks_dir / "lib" / BACKEND)
    )
    traces = []
    for hook, command, status in GUARD_RUNS:
        log.write_text("", encoding="utf-8")
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_use_id": "toolu_01StoreBoundary",
            "transcript_path": str(tmp_path / "transcript.jsonl"),
            "cwd": str(checkout),
        }
        args = ["node", "--require", str(preload), str(hooks_dir / hook)]
        if command is None:
            args.append("--check-grant")
        result = subprocess.run(
            args,
            input=json.dumps(payload).encode(),
            capture_output=True,
            cwd=checkout,
            timeout=HANG_LIMIT,
            env=env,
        )
        assert result.returncode == status, (hook, command, result.stderr)
        traces.append([json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()])
    return traces


@pytest.fixture(name="record_checkout")
def _record_checkout(tmp_path: Path) -> Path:
    """Return a checkout on ``main`` with an ``origin`` remote for the guards to inspect."""
    repo = tmp_path / "repo"
    repo.mkdir()
    env = _clean_env(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")
    for args in (
        ["init", "-q", "-b", "main"],
        ["commit", "-q", "--allow-empty", "-m", "init"],
        ["remote", "add", "origin", str(tmp_path / "remote.git")],
    ):
        subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, timeout=HANG_LIMIT)
    return repo


@_requires_node_and_git
def test_guards_open_approval_records_only_through_the_store(record_checkout: Path, tmp_path: Path) -> None:
    """Only the store loads the backend, and only the two modules access record paths."""
    traces = record_access_callers(HOOKS_DIR, record_checkout, tmp_path)
    store = (HOOKS_DIR / "lib" / STORE).resolve()
    backend = (HOOKS_DIR / "lib" / BACKEND).resolve()
    for (hook, _, _), trace in zip(GUARD_RUNS, traces, strict=True):
        loaders = {Path(item["caller"]).resolve() for item in trace if item["call"] == "require"}
        accesses = {Path(item["caller"]).resolve() for item in trace if item["call"] != "require"}
        assert loaders == (set() if hook == "github-read-allow.js" else {store}), hook
        assert accesses <= {store, backend}, hook
        if hook in {"commit-guard.js", "gh-write-guard.js"}:
            assert accesses, hook
