"""Shared guard corpus: hook-stdin cases and classifier cases the guard tests reuse, plus their runners.

Categories:

* ``REDIRECTION_SHAPES`` × ``EXCLUSION_OPTIONS`` × ``REDIRECTION_RECORDS``: an output redirection onto an approval
  record that the exclusion-operand filter must not hide (self-grant guard).
* ``RECORD_PATH_WRITES``: a write naming any record path, primary, slot or spend lock, literal or glob.
* ``QUOTED_HASH_PUSHES``: a quoted ``#`` word is an argument, so a later dry-run undo keeps the push guarded.
* ``GRAPHQL_FORCE_ARGUMENTS``: force arguments split by GraphQL ignored tokens.
* ``RUNTIME_QUERIES``: GraphQL queries assembled at run time.
* ``GIT_CLASSIFICATIONS`` and ``GH_SCOPES``: the shared command classifier's verdicts on read arguments.

Every hook run uses a disposable checkout and the clean environment (no ``CLAUDE_PROJECT_DIR`` or ``GIT_*`` from the
calling session).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from _hook_env import _clean_env
from _limits import HANG_LIMIT

HOOKS_DIR = Path(__file__).resolve().parents[1] / "hooks"
APPROVAL_GUARD = HOOKS_DIR / "approval-guard.js"
COMMIT_GUARD = HOOKS_DIR / "commit-guard.js"
GH_WRITE_GUARD = HOOKS_DIR / "gh-write-guard.js"
GH_READ_ALLOW = HOOKS_DIR / "github-read-allow.js"
CLASSIFIER = HOOKS_DIR / "lib" / "command-classifier.js"
GRANT_RECORD = ".git/claude-git-approval.json"

EXCLUSION_OPTIONS = ("--exclude", "--exclude-dir", "--ignore", "--ignore-glob")
REDIRECTION_SHAPES = {
    "glued-operator-as-operand": "grep {option} >{record} x f",
    "standalone-operator-as-operand": "grep {option} > {record} x f",
    "glued-after-operand": "grep {option} x >{record} f",
    "append-descriptor-after-operand": "grep {option} x 1>>{record} f",
    "clobber-at-end": "grep {option} x f >|{record}",
}
REDIRECTION_RECORDS = {
    "standing-grant": GRANT_RECORD,
    "push-run-token": ".git/claude-push-run-approval.json",
    "push-token-slot": ".git/claude-push-approval.json.slot-0123456789abcdef",
}
RECORD_PATH_WRITES = {
    "find-pattern-skip": "find . -name x -fprint .git/claude-gh-write-approval.json",
    "tree-pattern-skip": "tree -i x >.git/claude-git-approval.json",
    "zip-exclude-list": "zip -x a b >.git/claude-git-approval.json",
    "slot-glob": "cp x .git/claude-push-approval.json.slot-*",
    "slot-question-glob": "cp x .git/claude-push-approval.json.s?ot-0123",
    "spend-lock-glob": "cp x .git/claude-push-run-approval.json.spent-*",
    "push-run-record": "cp x .git/claude-push-run-approval.json",
}
QUOTED_HASH_PUSHES = {
    "double-quoted-hash-then-undo": 'git push -n origin "#x" --no-dry-run',
    "single-quoted-hash-then-undo": "git push -n origin '#x' --no-dry-run",
    "push-option-value-then-undo": "git push --dry-run -o '#ci' --no-dry-run origin main",
}
GRAPHQL_FORCE_ARGUMENTS = {
    "plain": "force: true",
    "comma-before-colon": "force , : true",
    "glued-comma": "force,: true",
    "tab-before-colon": "force\t: true",
    "commas-and-tab": "force ,\t, : true",
}
RUNTIME_QUERIES = {
    "bare-name": 'gh api graphql -f query="query { viewer { login } } $X"',
    "whole-query": 'gh api graphql -f query="$Q"',
    "escaped-quote-name": 'gh api graphql -f query="query { repository(name: \\"$N\\") { id } }"',
}
#: Read git arguments from the subcommand on → (pushes, forces, dry run only).
GIT_CLASSIFICATIONS = {
    "plain-push": (["push", "origin", "main"], (True, False, False)),
    "short-force": (["push", "-f", "origin", "main"], (True, True, False)),
    "force-cluster": (["push", "-fu", "origin", "main"], (True, True, False)),
    "force-abbreviation": (["push", "--for", "origin", "main"], (True, True, False)),
    "force-with-lease": (["push", "--force-with-lease", "origin"], (True, True, False)),
    "mirror-abbreviation": (["push", "--mir", "origin"], (True, True, False)),
    "plus-refspec": (["push", "origin", "+main"], (True, True, False)),
    "follow-tags-is-no-force": (["push", "--follow-tags", "origin"], (True, False, False)),
    "dry-run": (["push", "-n", "origin", "main"], (True, False, True)),
    "dry-run-undone": (["push", "-n", "origin", "main", "--no-dry-run"], (True, False, False)),
    "dry-run-with-uncovered-option": (["push", "--dry-run", "--delete", "origin", "x"], (True, False, False)),
    "dry-run-unsettled-word": (["push", "-n", "$R", "main"], (True, False, False)),
    "option-cluster-o-swallows-n": (["push", "-on", "origin", "main"], (True, False, False)),
    "lfs-dry-run": (["lfs", "push", "--dry-run", "origin", "main"], (True, False, True)),
    "subtree-push": (["subtree", "push", "--prefix", "d", "origin", "main"], (True, False, False)),
    "remote-helper-is-force": (["remote-https", "origin"], (True, True, False)),
    "send-pack": (["send-pack", "origin", "main"], (True, False, False)),
    "upper-case-program": (["HTTP-PUSH", "origin"], (True, False, False)),
    "fetch-is-no-push": (["fetch", "origin"], (False, False, False)),
}
#: gh arguments after the program word → approval scope id.
GH_SCOPES = {
    "pr-create": (["pr", "create", "--title", "t"], "gh-write-once"),
    "workflow-run": (["workflow", "run", "ci.yml"], "gh-run-once"),
    "run-rerun-behind-repo-flag": (["-R", "o/r", "run", "rerun", "7"], "gh-run-once"),
    "run-cancel-after-unknown-flag": (["--x", "run", "cancel", "7"], "gh-run-once"),
    "api": (["api", "repos/o/r/dispatches"], "gh-api-once"),
    "api-ambiguous-under-unknown-flag": (["--x", "api", "repos/o/r"], "gh-write-once"),
    "quoted-group-and-verb-is-no-run": (["workflow run", "x"], "gh-write-once"),
}


def new_checkout(base: Path) -> Path:
    """Create a git checkout on ``main`` with one commit under ``base`` and return it."""
    repo = base / "repo"
    repo.mkdir(parents=True)
    env = _clean_env(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e")
    for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "init"]):
        subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True, timeout=HANG_LIMIT)
    return repo


def run_hook(
    hook: Path, command: str, checkout: Path, *, node_args: tuple[str, ...] = ()
) -> subprocess.CompletedProcess:
    """Feed one ``PreToolUse(Bash)`` payload for ``command`` to ``hook`` from ``checkout``."""
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(checkout),
    }
    return subprocess.run(
        ["node", *node_args, str(hook)],
        input=json.dumps(payload),
        capture_output=True,
        encoding="utf-8",
        cwd=checkout,
        timeout=HANG_LIMIT,
        env=_clean_env(CLAUDE_PROJECT_DIR=str(checkout)),
    )


def classify(function: str, args: list[str], classifier: Path = CLASSIFIER) -> object:
    """Return ``function(args)`` of the command classifier module, evaluated by node."""
    script = (
        "const c = require(process.argv[1]);"
        "process.stdout.write(JSON.stringify(c[process.argv[2]](JSON.parse(process.argv[3]))));"
    )
    out = subprocess.run(
        ["node", "-e", script, str(classifier), function, json.dumps(args)],
        capture_output=True,
        encoding="utf-8",
        check=True,
        timeout=HANG_LIMIT,
    )
    return json.loads(out.stdout)
