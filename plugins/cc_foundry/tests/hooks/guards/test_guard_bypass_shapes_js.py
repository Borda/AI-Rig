"""Bypass shapes the approval, push and gh write guards must refuse, driven through each hook's stdin payload.

Cases come from the shared guard corpus (``_guard_corpus``):

* **Self-grant guard** (``approval-guard.js``): an output redirection onto any approval record path is a write, whatever
  the exclusion-operand filter drops from the command's other words, and a glob that can reach a pending token's slot
  or spend-lock file is a write target like the primary record name.
* **Push guard** (``commit-guard.js``): the dry-run exemption holds only when git certainly does a dry run; a quoted
  word starting with ``#`` is an argument, not a comment, so a later option undoing the dry run is still read.
* **gh write guard** (``gh-write-guard.js``) and **gh read lane** (``github-read-allow.js``): a GraphQL force argument
  is banned even when ignored tokens (commas) separate its name and colon, and a query holding a ``$NAME`` expansion is
  assembled at run time, so it is never a read.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from _guard_corpus import (
    APPROVAL_GUARD,
    COMMIT_GUARD,
    EXCLUSION_OPTIONS,
    GH_READ_ALLOW,
    GH_WRITE_GUARD,
    GRANT_RECORD,
    GRAPHQL_FORCE_ARGUMENTS,
    QUOTED_HASH_PUSHES,
    RECORD_PATH_WRITES,
    REDIRECTION_RECORDS,
    REDIRECTION_SHAPES,
    RUNTIME_QUERIES,
    new_checkout,
    run_hook,
)

_requires_node_and_git = pytest.mark.skipif(
    shutil.which("node") is None or shutil.which("git") is None, reason="node and git are required"
)


def _params(cases: dict) -> list:
    """Return one ``pytest.param`` per corpus entry, named by its key."""
    return [pytest.param(value, id=key) for key, value in cases.items()]


@pytest.fixture(name="checkout")
def _checkout(tmp_path: Path) -> Path:
    """Return a fresh git checkout with one commit on ``main``."""
    return new_checkout(tmp_path)


@_requires_node_and_git
@pytest.mark.parametrize("option", EXCLUSION_OPTIONS)
@pytest.mark.parametrize("shape", _params(REDIRECTION_SHAPES))
@pytest.mark.parametrize("record", _params(REDIRECTION_RECORDS))
def test_redirection_onto_record_is_refused_past_exclusion_operands(
    checkout: Path, option: str, shape: str, record: str
) -> None:
    """An output redirection onto an approval record is a write whatever the exclusion-operand filter drops."""
    proc = run_hook(APPROVAL_GUARD, shape.format(option=option, record=record), checkout)
    assert proc.returncode == 2, proc.stderr


@_requires_node_and_git
@pytest.mark.parametrize("command", _params(RECORD_PATH_WRITES))
def test_every_record_path_is_a_protected_write_target(checkout: Path, command: str) -> None:
    """A write naming any approval record path, primary, slot or spend lock, literal or glob, is refused."""
    proc = run_hook(APPROVAL_GUARD, command, checkout)
    assert proc.returncode == 2, proc.stderr


@_requires_node_and_git
def test_reading_a_record_past_an_exclusion_operand_stays_allowed(checkout: Path) -> None:
    """A read of a record with an exclusion option and no redirection is not a write (control)."""
    proc = run_hook(APPROVAL_GUARD, f"grep --exclude x y {GRANT_RECORD}", checkout)
    assert proc.returncode == 0, proc.stderr


@_requires_node_and_git
@pytest.mark.parametrize("command", _params(QUOTED_HASH_PUSHES))
def test_quoted_hash_word_does_not_hide_a_dry_run_undo(checkout: Path, command: str) -> None:
    """A quoted ``#`` word is an argument, so a later option that undoes the dry run keeps the push guarded."""
    proc = run_hook(COMMIT_GUARD, command, checkout)
    assert proc.returncode == 2, proc.stderr


@_requires_node_and_git
def test_plain_dry_run_push_stays_exempt(checkout: Path) -> None:
    """A dry-run push with no undo option needs no approval (control)."""
    proc = run_hook(COMMIT_GUARD, "git push -n origin main", checkout)
    assert proc.returncode == 0, proc.stderr


@_requires_node_and_git
@pytest.mark.parametrize("argument", _params(GRAPHQL_FORCE_ARGUMENTS))
def test_graphql_force_argument_is_banned(checkout: Path, argument: str) -> None:
    """A GraphQL force argument stays banned whatever ignored tokens stand between its name and colon."""
    query = f'mutation {{ updateRef(input: {{refId: "R", oid: "O", {argument}}}) {{ clientMutationId }} }}'
    proc = run_hook(GH_WRITE_GUARD, f"gh api graphql -f query='{query}'", checkout)
    assert proc.returncode == 2
    assert "force" in proc.stderr.lower(), proc.stderr


@_requires_node_and_git
def test_graphql_mutation_without_force_is_no_force_refusal(checkout: Path) -> None:
    """The same mutation without a force argument is refused for want of approval, never as a force update (control)."""
    query = 'mutation { updateRef(input: {refId: "R", oid: "O"}) { clientMutationId } }'
    proc = run_hook(GH_WRITE_GUARD, f"gh api graphql -f query='{query}'", checkout)
    assert proc.returncode == 2
    assert "force" not in proc.stderr.lower(), proc.stderr


@_requires_node_and_git
@pytest.mark.parametrize("command", _params(RUNTIME_QUERIES))
def test_runtime_graphql_query_is_never_a_read(checkout: Path, command: str) -> None:
    """A query holding a ``$NAME`` expansion is assembled at run time: the read lane never allows it."""
    proc = run_hook(GH_READ_ALLOW, command, checkout)
    assert '"allow"' not in proc.stdout, proc.stdout
    guard = run_hook(GH_WRITE_GUARD, command, checkout)
    assert guard.returncode == 2, guard.stderr


@_requires_node_and_git
def test_visible_graphql_read_stays_allowed(checkout: Path) -> None:
    """A single-quoted query the command text shows in full is a read for both hooks (control)."""
    command = "gh api graphql -f query='query { viewer { login } }'"
    assert run_hook(GH_WRITE_GUARD, command, checkout).returncode == 0
    assert '"allow"' in run_hook(GH_READ_ALLOW, command, checkout).stdout
