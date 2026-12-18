#!/usr/bin/env python3
"""Collect authoritative pull-request evidence and an optional verified local checkout.

## Purpose

Assemble the PR-specific metadata, review threads, patch, Git target/head evidence, and local checkout required before a
source review. The bundle makes the authoritative base repository and exact PR head explicit before any reviewer
inspects source.

## Scope

It orchestrates one PR evidence recipe and writes its artifact bundle; every GitHub read delegates to ``github_read.py``
and remote mutation is forbidden. With ``--checkout``, it additionally selects the matching local remote, fetches the
target/head evidence, and records checkout identity without using forced Git operations.
Remediation overlaps the supplemental GraphQL request with verified Git preparation and joins both before returning.
On an existing remediation bundle, --check-integration-target observes the live base at delivery, while
--refresh-integration-target can adopt a proven fast-forward before the first merge. Both print the verified target OID.

## Usage

Run ``python collect_pr.py --target <number-or-url> --out <directory> [--checkout] [--checkout-mode review|remediate]``
from code-review or code-remediate PR mode. Review creates or verifies a detached worktree at the exact fetched PR
commit, beside the report when ignored by Git or in a private temporary directory otherwise; it never changes the
invoking checkout. Remediation first requires GitHub's attached branch checkout. An occupied branch permits one
native retry with a local alias in an owned linked worktree. Direct Git recovery is limited to the original
same-repository branch. When it verifies local-only commits on the tracked fork branch and a compatible native
checkout outcome, the collector reports the branch collision and the file changes between the tips. Reusing an output
directory is supported because the collector removes its own prior evidence before starting a new attempt; a prior
report-adjacent review worktree is reused only when it remains clean and bound to the same repository and exact commit.
Each temporary fallback gets a fresh private parent; its path is retained in the checkout evidence. Freshly created
review worktrees receive a private ownership marker for terminal cleanup by ``review_worktree_cleanup.py``. Collection
failures and pre-existing worktrees remain available for inspection. An interrupted creation may leave an empty private
parent.

## Used by

The PR code-review/remediation workflows and collector acceptance tests use this module; it is not a general issue or
discussion reader. Its review-thread GraphQL query is intentionally limited to the PR identified by the fetched
``pr.json`` payload.

## Outputs

It writes PR metadata, threads, diff/stat files, routing, target/head checks, optional checkout evidence, and classified
terminal failure markers. A successful bundle includes files such as ``pr.json``, ``review-threads.json``,
``diff.patch``, ``pr-routing.json``, and checkout identity records when checkout was requested. Worktree preflight
records compare every local dirty path, including ignored files, with the incoming paths, but list only the overlapping
paths plus a bounded sample; the remaining paths are counted by class instead of listed. For isolated review, an
oversized invoking-worktree context scan is recorded as unavailable and does not replace or block verification of the
separate exact-commit review worktree. Attached remediation checkout still requires complete preservation checks.
A completed remediation checkout assessment also prints one JSON object with the next action and canonical PR URL. Its
``checkout-state.json`` keeps the observed local commit counts separate from the classified native failure.

## Failure

Missing tools, unsafe core GitHub reads, invalid PR identity, or checkout mismatch returns ``2`` and blocks source
review. Review-thread collection is supplemental: its failure is recorded and lowers downstream confidence without
blocking exact local source review. Each attempt clears prior collector artifacts before starting, then retains evidence
and diagnostics from the current attempt if a later core step fails.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlparse

# A source file cannot contain a bytecode cache directory.
# Only a test run names a cache directory; bytecode beside the source is never read either way.
sys.pycache_prefix = (not sys.flags.ignore_environment and os.environ.get("CODEX_RIG_PYCACHE_DIR")) or str(
    Path(__file__).resolve()
)

# Keep this executable helper importable when pytest discovers it as a module.
#: Directory containing this helper and its sibling modules, added to `sys.path` for file-path loading.
SHARED_DIRECTORY = Path(__file__).resolve().parent
if str(SHARED_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SHARED_DIRECTORY))

from _path_executable import find_on_path  # noqa: E402
from collect_diff import canonical_diff_arguments, canonical_diff_environment  # noqa: E402
from create_run import PROMOTED_RUN_ID, TIMESTAMP_RUN_ID  # noqa: E402
from github_read import (  # noqa: E402
    DEFAULT_RUN_COMMAND,
    GitHubReadError,
    read_with_fallback,
    run_bounded_command,
    run_gh_read,
)
from review_checkout_slot import _admission_lock  # noqa: E402
from review_workspace import _fetch_transport, workspace_namespace  # noqa: E402
from review_worktree_cleanup import filesystem_content_digest, record_creation, recorded_content_digest  # noqa: E402

#: Largest ordinary command stdout or stderr; complete local untracked inventories are exempt on stdout.
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
#: Pull-request states GitHub can report that this collector accepts.
VALID_PR_STATES = frozenset({"OPEN", "MERGED", "CLOSED"})
#: Accepted values for the checkout mode argument: review or remediate.
CHECKOUT_MODES = frozenset({"review", "remediate"})
#: Native failure reasons compatible with a separately verified fork branch history collision.
FORK_BRANCH_COLLISION_REASONS = frozenset(
    {
        "unclassified",
        "local-branch-exists",
        "local-branch-in-other-worktree",
        "local-fast-forward-unavailable",
        "local-fetch-non-fast-forward",
        "local-ref-lock-failed",
    }
)
#: Shape revision of worktree preflight records. Revision 1 lists only overlapping dirty paths plus a bounded sample and
#: counts the rest; unversioned historical records listed every dirty path, including whole ignored trees.
WORKTREE_PREFLIGHT_SCHEMA_VERSION = 1
#: Most non-overlapping dirty paths one preflight record lists; every other one is counted, never listed.
DIRTY_PATH_SAMPLE_LIMIT = 50
#: Keys of a preflight record's per-class dirty-path counts; classes may overlap, `total` counts distinct paths.
DIRTY_PATH_CLASSES = ("tracked", "staged", "untracked_unignored", "ignored", "total")
#: Only host whose repositories and pull-request URLs the collector will target.
GITHUB_HOST = "github.com"
#: Pattern for a valid pull-request number: decimal digits with no leading zero.
PR_NUMBER_PATTERN = re.compile(r"[1-9][0-9]*")
#: Pattern for a safe GitHub owner or repository name, which must start with a letter or digit.
GITHUB_PATH_COMPONENT_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
#: Pattern for a full 40-character hexadecimal git object id.
GIT_OBJECT_ID_PATTERN = re.compile(r"[0-9a-fA-F]{40}")
#: Git error-line patterns grouped by the failure reason they classify (rejected ref, transport, permission, and so on).
GIT_FAILURE_PATTERNS = (
    (
        "ref-update-rejected",
        (
            re.compile(r"! \[rejected\] .+ \(non-fast-forward\)$"),
            re.compile(r"(?:fatal|error): .*(?:cannot lock ref|fetch first|would clobber).*$"),
        ),
    ),
    (
        "remote-ref-not-found",
        (
            re.compile(r"fatal: couldn't find remote ref .+$"),
            re.compile(r"fatal: remote ref .+ not found$"),
        ),
    ),
    (
        "transport",
        (
            re.compile(
                r"fatal: unable to access 'https?://[^']+': (?:could not resolve host|failed to connect|connection timed out).*$"
            ),
            re.compile(r"ssh: could not resolve hostname .+: .*$"),
            re.compile(r"fatal: .*(?:network is unreachable|connection reset).*$"),
        ),
    ),
    (
        "permission",
        (
            re.compile(r"remote: permission to .+ denied to .+$"),
            re.compile(r"fatal: authentication failed for 'https?://[^']+'$"),
            re.compile(r"fatal: could not read username for 'https?://[^']+': .+$"),
        ),
    ),
    (
        "repository-unavailable",
        (
            re.compile(r"remote: repository not found\.$"),
            re.compile(r"fatal: repository '.+' not found$"),
        ),
    ),
)
#: Evidence kinds missing from the public-HTTPS fallback, recorded so reviewers know the data is limited.
FALLBACK_UNAVAILABLE_EVIDENCE = (
    "github_provided_file_list",
    "mergeability",
    "review_decision",
    "reviews",
    "top_level_comments",
)
#: Names of evidence files the collector writes, deleted up front so one output directory never mixes attempts.
COLLECTOR_EVIDENCE_ARTIFACTS = (
    "comments.json",
    "checkout-state.json",
    "diff.patch",
    "diffstat.txt",
    "files.txt",
    "local-checkout.json",
    "numstat.txt",
    "online-review-summary.json",
    "pr-head-fetch.json",
    "pr-routing.json",
    "pr.json",
    "remote-selection-error.txt",
    "remote-selection.json",
    "remote.txt",
    "review-threads.raw.json",
    "review-threads-command-failure.json",
    "review-threads-error.txt",
    "review-threads.json",
    "reviews.json",
    "source-worktree-context.json",
    "status.txt",
    "target-branch.json",
    "unresolved-review-threads.json",
    "untracked.txt",
    "worktree-preflight.json",
)
#: Comma-separated field list passed to `gh pr view --json` when fetching pull-request metadata.
PR_FIELDS = (
    "number,title,body,url,author,baseRefName,baseRefOid,headRefName,headRefOid,"
    "headRepository,headRepositoryOwner,isCrossRepository,state,isDraft,"
    "reviewDecision,mergeable,comments,reviews,files,statusCheckRollup"
)
#: GraphQL query that fetches a pull request's review threads and their comments.
GRAPHQL_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isResolved isOutdated path line startLine originalLine originalStartLine diffSide
          comments(first: 100) {
            pageInfo { hasNextPage endCursor }
            nodes { id author { login } body url path position originalPosition line originalLine diffHunk createdAt updatedAt }
          }
        }
      }
    }
  }
}
"""
RunCommand = Callable[..., subprocess.CompletedProcess[bytes]]


class PRTarget(NamedTuple):
    """Represent a validated GitHub pull-request identity."""

    owner: str
    repository: str
    number: int

    @property
    def url(self) -> str:
        """Return the canonical GitHub pull-request URL."""
        return f"https://{GITHUB_HOST}/{self.owner}/{self.repository}/pull/{self.number}"


class CollectionError(RuntimeError):
    """Carry one stable bounded collection failure code."""

    def __init__(self, code: str, *, diagnostics: dict[str, Any] | None = None) -> None:
        """Initialize a stable code with optional credential-opaque metadata."""
        super().__init__(code)
        self.diagnostics = diagnostics


class _RemediationCheckoutStopped(CollectionError):
    """Carry the next remediation action from a completed native checkout assessment."""

    def __init__(self, code: str, receipt_status: str, *, diagnostics: dict[str, Any] | None = None) -> None:
        """Preserve the checkout failure and its independently verified disposition."""
        super().__init__(code, diagnostics=diagnostics)
        self.receipt_status = receipt_status


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse collector options without allowing a saved approval target to be overridden."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--out", required=True, type=Path, help="Review run root for review checkout, <run>/pr for remediation"
    )
    parser.add_argument("--target", default="", help="PR number, canonical GitHub URL, or empty for current branch")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--checkout", action="store_true", help="Fetch and prepare verified local PR source")
    operation.add_argument(
        "--check-integration-target", action="store_true", help="Observe the live base for a retained PR"
    )
    operation.add_argument(
        "--refresh-integration-target",
        action="store_true",
        help="Adopt a verified base fast-forward before integration",
    )
    parser.add_argument(
        "--checkout-mode",
        choices=sorted(CHECKOUT_MODES),
        default="review",
        help="Use an isolated detached review worktree or GitHub-first remediation branch checkout",
    )
    parser.add_argument("--timeout-seconds", type=int, default=60, help="Per-command timeout")
    tokens = sys.argv[1:] if argv is None else argv
    # A later target must not override the PR identity in a runtime-approved command prefix.
    if sum(token == "--target" or token.startswith("--target=") for token in tokens) > 1:  # noqa: S105 - CLI argv token, not a credential
        parser.error("--target must be supplied at most once")
    arguments = parser.parse_args(tokens)
    if arguments.timeout_seconds < 1:
        parser.error("--timeout-seconds must be positive")
    return arguments


def _run(
    run: RunCommand,
    argv: list[str],
    timeout: int,
    label: str,
    *,
    input_bytes: bytes | None = None,
    full_local_inventory: bool = False,
    local_objects_only: bool = False,
    checkout_branches: tuple[str, ...] = (),
) -> bytes:
    """Run one argv-only command, retaining complete local inventories and bounding other output."""
    if argv and argv[0] == "gh":
        if input_bytes is not None:
            raise CollectionError(f"unsafe-gh-command:{label}")
        try:
            return run_gh_read(run, argv, timeout=timeout, label=label, checkout_branches=checkout_branches)
        except GitHubReadError as error:
            raise CollectionError(str(error), diagnostics=error.diagnostics) from error
    inventory = full_local_inventory or argv in (
        ["git", "ls-files", "--others", "-z"],
        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
    )
    environment = canonical_diff_environment() if argv[0] == "git" else None
    if local_objects_only and environment is not None:
        # Partial clones can otherwise fetch missing blobs while formatting optional tree statistics.
        environment.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    try:
        completed = (
            run_bounded_command(
                argv,
                timeout=timeout,
                max_output_bytes=MAX_OUTPUT_BYTES,
                input_bytes=input_bytes,
                env=environment,
                unbounded_stdout=inventory,
            )
            if run is DEFAULT_RUN_COMMAND
            else run(
                argv,
                input=input_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                shell=False,
                timeout=timeout,
                env=environment,
            )
        )
    except GitHubReadError as error:
        raise CollectionError(f"{error}:{label}") from error
    except subprocess.TimeoutExpired as error:
        raise CollectionError(f"command-timeout:{label}") from error
    except OSError as error:
        raise CollectionError(f"command-unavailable:{label}") from error
    # Injected runners still receive the same result checks as the bounded production transport.
    if (not inventory and len(completed.stdout) > MAX_OUTPUT_BYTES) or len(completed.stderr) > MAX_OUTPUT_BYTES:
        raise CollectionError(f"command-output-oversized:{label}")
    if completed.returncode != 0:
        failure_class = "command-failed"
        raise CollectionError(
            f"{failure_class}:{label}",
            diagnostics={
                "exit_code": completed.returncode,
                "failure_class": failure_class,
                "failure_reason": _git_failure_reason(completed.stderr),
                "label": label,
            },
        )
    return completed.stdout


def _git_failure_reason(stderr: bytes) -> str:
    """Classify recognized Git diagnostics without retaining their sensitive text."""
    try:
        lines = [line.strip() for line in stderr.decode("utf-8", errors="strict").casefold().splitlines()]
    except UnicodeDecodeError:
        return "unknown"
    for reason, patterns in GIT_FAILURE_PATTERNS:
        if any(pattern.fullmatch(line) for pattern in patterns for line in lines):
            return reason
    return "unknown"


def _parse_pr_target(value: str) -> PRTarget | None:
    """Parse a positive PR number or exact canonical GitHub PR URL."""
    target = value.strip()
    if not target:
        return None
    if PR_NUMBER_PATTERN.fullmatch(target):
        return PRTarget("", "", int(target))
    if "%" in target:
        raise CollectionError("unsafe-pr-target")
    try:
        parsed = urlparse(target)
        port = parsed.port
    except ValueError as error:
        raise CollectionError("unsafe-pr-target") from error
    if (
        parsed.scheme != "https"
        or parsed.hostname != GITHUB_HOST
        or port is not None
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise CollectionError("unsafe-pr-target")
    parts = parsed.path.split("/")
    if (
        len(parts) != 5
        or parts[0]
        or parts[3] != "pull"
        or not GITHUB_PATH_COMPONENT_PATTERN.fullmatch(parts[1])
        or not GITHUB_PATH_COMPONENT_PATTERN.fullmatch(parts[2])
        or not PR_NUMBER_PATTERN.fullmatch(parts[4])
    ):
        raise CollectionError("unsafe-pr-target")
    return PRTarget(parts[1], parts[2], int(parts[4]))


def _github_remote_identity(
    url: str, *, component_pattern: re.Pattern[str] = GITHUB_PATH_COMPONENT_PATTERN
) -> tuple[str, str] | None:
    """Return GitHub fetch URL components that match the caller's repository-name grammar."""
    if not url.isprintable():
        return None
    # Match Git's supported spellings before extracting identity. URL parsing alone can discard controls,
    # empty authority fields or path parameters that are part of the actual transport.
    ssh_user = r"(?:[^@/:?#\s]+@)?"
    match = re.fullmatch(
        rf"(?:(?:https|git)://github\.com/|ssh://{ssh_user}github\.com/|{ssh_user}github\.com:)([^/]+)/([^/]+)/?",
        url,
        flags=re.IGNORECASE | re.ASCII,
    )
    if match is None:
        return None
    owner, repository = match.groups()
    repository = repository.removesuffix(".git")
    if any(part in {".", ".."} or not component_pattern.fullmatch(part) for part in (owner, repository)):
        return None
    return owner, repository


def _tracking_git_output(arguments: tuple[str, ...], output: bytes) -> str:
    """Decode Git output without stripping data from NUL-delimited settings or newline-delimited fetch URLs."""
    text = output.decode("utf-8")
    if "--null" in arguments[:3] or arguments[:2] in {("remote", "get-url"), ("ls-remote", "--get-url")}:
        return text
    return text.strip()


def _read_tracking_git(run: RunCommand, timeout: int, label: str, *arguments: str, optional: bool = False) -> str:
    """Read local Git source evidence, preserving a missing optional key and exact URL or config records."""
    try:
        output = _run(run, ["git", *arguments], timeout, label)
    except CollectionError as error:
        if optional and (error.diagnostics or {}).get("exit_code") == 1:
            return ""
        raise
    return _tracking_git_output(arguments, output)


def _tracking_remote_urls(git: Callable[..., str], remote: str) -> list[str]:
    """Read effective fetch URLs and verify their boundaries when Git reports multiple lines."""
    urls = git("remote", "get-url", "--all", "--", remote).removesuffix("\n").split("\n")
    if len(urls) > 1:
        # get-url applies insteadOf but cannot NUL-terminate. Cross-check counts to catch a newline inside one URL.
        configured = git("config", "--get-all", "--null", f"remote.{remote}.url", optional=True)
        if configured.count("\0") != len(urls):
            return []
    return urls


def _branch_tracking_value(git: Callable[..., str], branch: str, setting: str) -> str | None:
    """Read an exact tracking value and distinguish an absent key from empty or multiple records."""
    # Git treats remote as a scalar and merge as a list. NUL framing preserves empty entries and embedded newlines.
    action = "--get-all" if setting == "merge" else "--get"
    output = git("config", action, "--null", f"branch.{branch}.{setting}", optional=True)
    if not output:
        return None
    value, terminator, remainder = output.partition("\0")
    if not value or not terminator or remainder:
        field = "upstream" if setting == "merge" else "remote"
        raise ValueError(f"pr-{field}-mismatch:stop-without-changing-tracking")
    return value


def verify_pr_tracking(
    git: Callable[..., str],
    branch: str,
    head_ref: str,
    head_repository: str,
    pr_url: str,
    pr_number: int,
    *,
    allow_pull_ref: bool = False,
) -> None:
    """Verify branch or native fork pull-ref tracking identifies the recorded PR source."""
    expected = _github_remote_identity(f"https://github.com/{head_repository}.git")
    if (
        expected is None
        or not head_ref
        or type(pr_number) is not int
        or pr_number <= 0
        or not isinstance(pr_url, str)
        or not re.fullmatch(rf"(?i:https://github\.com)/[^/]+/[^/]+/pull/{pr_number}", pr_url)
    ):
        raise ValueError("invalid-pr-destination")
    # gh may prefix a fork's local branch to avoid collisions. Tracking identifies
    # the remote ref; the collector receipt separately binds the actual local name.
    git("check-ref-format", f"refs/heads/{head_ref}")
    merge = _branch_tracking_value(git, branch, "merge")
    remote = _branch_tracking_value(git, branch, "remote")
    base = _github_remote_identity(pr_url.rsplit("/pull/", 1)[0])
    # Native gh may track the base repository's pull ref when no contributor
    # remote is configured. Bind that ref to this fork PR, never to a push target.
    if (
        allow_pull_ref
        and base is not None
        and tuple(part.casefold() for part in base) != tuple(part.casefold() for part in expected)
        and merge == f"refs/pull/{pr_number}/head"
    ):
        expected = base
    elif merge != f"refs/heads/{head_ref}":
        raise ValueError("pr-upstream-mismatch:stop-without-changing-tracking")
    if not remote:
        raise ValueError("pr-upstream-mismatch:stop-without-changing-tracking")
    remotes = git("remote").splitlines()
    # gh can configure a fork URL directly instead of adding a named local remote.
    if remote in remotes:
        urls = _tracking_remote_urls(git, remote)
    else:
        # --get-url is local and expands insteadOf without contacting a server.
        effective = git("ls-remote", "--get-url", "--", remote).removesuffix("\n")
        urls = [remote, effective]
    if not urls or any(
        tuple(part.casefold() for part in (_github_remote_identity(url) or ()))
        != tuple(part.casefold() for part in expected)
        for url in urls
    ):
        raise ValueError("pr-remote-mismatch:stop-without-changing-tracking")


def _configured_github_repositories(run: RunCommand, timeout: int) -> dict[str, tuple[str, str]]:
    """Return distinct GitHub repository identities configured as local remotes."""
    repositories: dict[str, tuple[str, str]] = {}
    git = partial(_read_tracking_git, run, timeout, "github-remote-url")
    remote_names = (
        _run(run, ["git", "remote"], timeout, "github-remote-list").decode("utf-8", errors="strict").splitlines()
    )
    for remote_name in remote_names:
        if not remote_name:
            continue
        for url in _tracking_remote_urls(git, remote_name):
            identity = _github_remote_identity(url)
            if identity is not None:
                repositories.setdefault("/".join(part.casefold() for part in identity), identity)
    return repositories


def _fallback_target(target: PRTarget | None, run: RunCommand, timeout: int) -> PRTarget | None:
    """Bind a fallback target to configured GitHub remotes or decline fallback."""
    if target is None:
        return None
    repositories = _configured_github_repositories(run, timeout)
    if target.owner and target.repository:
        key = f"{target.owner.casefold()}/{target.repository.casefold()}"
        configured_identity = repositories.get(key)
        if configured_identity is None:
            raise CollectionError("missing-matching-git-remote-for-pr-base")
        return PRTarget(*configured_identity, target.number)
    if len(repositories) != 1:
        return None
    owner, repository = next(iter(repositories.values()))
    return PRTarget(owner, repository, target.number)


def _read_pr_metadata(
    run: RunCommand,
    target: PRTarget | None,
    timeout: int,
    *,
    checkout: bool,
) -> tuple[bytes, str]:
    """Read PR metadata through gh with a trusted public REST fallback."""
    pr_args = [target.url if target and target.owner else str(target.number)] if target else []

    def fallback_url() -> str | None:
        """Resolve trusted repository identity only after an eligible primary failure."""
        if not checkout:
            return None
        fallback_target = _fallback_target(target, run, timeout)
        if fallback_target is None:
            return None
        return (
            f"https://api.github.com/repos/{fallback_target.owner}/{fallback_target.repository}"
            f"/pulls/{fallback_target.number}"
        )

    try:
        return read_with_fallback(
            run,
            ["gh", "pr", "view", *pr_args, "--json", PR_FIELDS],
            timeout=timeout,
            label="gh-pr-view",
            fallback_url=fallback_url,
        )
    except GitHubReadError as error:
        raise CollectionError(str(error), diagnostics=error.diagnostics) from error


def _normalized_public_pr(payload: dict[str, Any], target: PRTarget) -> dict[str, Any]:
    """Map one validated public REST PR response to the collector metadata schema."""
    base = payload.get("base")
    head = payload.get("head")
    user = payload.get("user")
    if not isinstance(base, dict) or not isinstance(head, dict) or not isinstance(user, dict):
        raise CollectionError("invalid-json:public-pr-metadata")
    base_repo = base.get("repo")
    head_repo = head.get("repo")
    if not isinstance(base_repo, dict) or not isinstance(payload.get("number"), int):
        raise CollectionError("invalid-json:public-pr-metadata")
    expected_base = f"{target.owner}/{target.repository}"
    if payload["number"] != target.number or not isinstance(base_repo.get("full_name"), str):
        raise CollectionError("public-pr-identity-mismatch")
    if base_repo["full_name"].casefold() != expected_base.casefold():
        raise CollectionError("public-pr-base-repository-mismatch")
    html_url = payload.get("html_url")
    try:
        returned_target = _parse_pr_target(html_url) if isinstance(html_url, str) else None
    except CollectionError as error:
        raise CollectionError("public-pr-identity-mismatch") from error
    if (
        returned_target is None
        or returned_target.number != target.number
        or returned_target.owner.casefold() != target.owner.casefold()
        or returned_target.repository.casefold() != target.repository.casefold()
    ):
        raise CollectionError("public-pr-identity-mismatch")
    body = payload.get("body")
    if body is None:
        body = ""
    required_text = {
        "title": payload.get("title"),
        "author": user.get("login"),
        "base_ref": base.get("ref"),
        "base_oid": base.get("sha"),
        "head_ref": head.get("ref"),
        "head_oid": head.get("sha"),
    }
    if not isinstance(body, str) or not all(isinstance(value, str) and value for value in required_text.values()):
        raise CollectionError("invalid-json:public-pr-metadata")
    if not GIT_OBJECT_ID_PATTERN.fullmatch(required_text["base_oid"]) or not GIT_OBJECT_ID_PATTERN.fullmatch(
        required_text["head_oid"]
    ):
        raise CollectionError("invalid-json:public-pr-metadata")
    state = payload.get("state")
    if not isinstance(state, str) or state.upper() not in VALID_PR_STATES or not isinstance(payload.get("draft"), bool):
        raise CollectionError("invalid-json:public-pr-metadata")
    head_repository = head_repo.get("full_name") if isinstance(head_repo, dict) else ""
    if not isinstance(head_repository, str):
        raise CollectionError("invalid-json:public-pr-metadata")
    head_owner = head_repo.get("owner") if isinstance(head_repo, dict) else None
    head_repository_owner = head_owner.get("login") if isinstance(head_owner, dict) else ""
    if not isinstance(head_repository_owner, str):
        raise CollectionError("invalid-json:public-pr-metadata")
    return {
        "number": target.number,
        "title": required_text["title"],
        "body": body,
        "url": target.url,
        "author": {"login": required_text["author"]},
        "baseRefName": required_text["base_ref"],
        "baseRefOid": required_text["base_oid"],
        "headRefName": required_text["head_ref"],
        "headRefOid": required_text["head_oid"],
        "headRepository": {"nameWithOwner": head_repository},
        "headRepositoryOwner": {"login": head_repository_owner},
        "isCrossRepository": head_repository.casefold() != expected_base.casefold(),
        "state": state.upper(),
        "isDraft": payload["draft"],
        "reviewDecision": None,
        "mergeable": None,
        "comments": [],
        "reviews": [],
        "files": [],
        "statusCheckRollup": None,
    }


def _json(payload: bytes, label: str) -> dict[str, Any]:
    """Decode one bounded UTF-8 JSON object."""
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CollectionError(f"invalid-json:{label}") from error
    if not isinstance(value, dict):
        raise CollectionError(f"invalid-json:{label}")
    return value


def _write_json(path: Path, value: object) -> None:
    """Write one deterministic human-readable JSON artifact."""
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _git_path_list(payload: bytes) -> list[str]:
    """Decode and sort the NUL-delimited paths emitted by Git."""
    try:
        paths = [path for path in payload.decode("utf-8", errors="strict").split("\0") if path]
    except UnicodeDecodeError as error:
        raise CollectionError("invalid-utf8:git-path-list") from error
    return sorted(set(paths))


def _derived_diff_output(
    run: RunCommand,
    argv: list[str],
    timeout: int,
    label: str,
    diff: bytes,
) -> bytes:
    """Return derived diff output or record its non-applicable command failure."""
    try:
        return _run(run, argv, timeout, label, input_bytes=diff)
    except CollectionError as error:
        if str(error) != f"command-failed:{label}":
            raise
        return f"unavailable:{error}\n".encode()


def _optional_command_output(run: RunCommand, argv: list[str], timeout: int, label: str) -> bytes:
    """Return derived command output while keeping an unsupported statistic non-terminal."""
    try:
        return _run(run, argv, timeout, label)
    except CollectionError as error:
        if str(error) != f"command-failed:{label}":
            raise
        return f"unavailable:{error}\n".encode()


def _git_is_ancestor(run: RunCommand, timeout: int, ancestor: str, descendant: str) -> bool:
    """Return whether one verified Git commit is an ancestor of another."""
    argv = ["git", "merge-base", "--is-ancestor", ancestor, descendant]
    try:
        completed = run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            shell=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise CollectionError("command-timeout:target-branch-ancestry") from error
    except OSError as error:
        raise CollectionError("command-unavailable:target-branch-ancestry") from error
    if len(completed.stdout) > MAX_OUTPUT_BYTES or len(completed.stderr) > MAX_OUTPUT_BYTES:
        raise CollectionError("command-output-oversized:target-branch-ancestry")
    if completed.returncode in {0, 1}:
        return completed.returncode == 0
    raise CollectionError(
        "command-failed:target-branch-ancestry",
        diagnostics={
            "exit_code": completed.returncode,
            "failure_class": "command-failed",
            "label": "target-branch-ancestry",
        },
    )


def _git_optional_ref(run: RunCommand, timeout: int, reference: str, label: str) -> str | None:
    """Return one existing local ref's object ID without treating its absence as a command failure."""
    argv = ["git", "rev-parse", "--verify", "--quiet", f"{reference}^{{commit}}"]
    try:
        completed = run(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            shell=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise CollectionError(f"command-timeout:{label}") from error
    except OSError as error:
        raise CollectionError(f"command-unavailable:{label}") from error
    if len(completed.stdout) > MAX_OUTPUT_BYTES or len(completed.stderr) > MAX_OUTPUT_BYTES:
        raise CollectionError(f"command-output-oversized:{label}")
    if completed.returncode == 1:
        return None
    if completed.returncode != 0:
        raise CollectionError(
            f"command-failed:{label}",
            diagnostics={"exit_code": completed.returncode, "failure_class": "command-failed", "label": label},
        )
    object_id = completed.stdout.decode("utf-8", errors="strict").strip()
    if not GIT_OBJECT_ID_PATTERN.fullmatch(object_id):
        raise CollectionError(f"invalid-git-object-id:{label}")
    return object_id


def _head_repository(payload: dict[str, Any]) -> str:
    """Normalize GitHub's head-repository object variants."""
    value = payload.get("headRepository")
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return ""
    for key in ("nameWithOwner", "name_with_owner"):
        candidate = value.get(key)
        if isinstance(candidate, str) and "/" in candidate:
            return candidate
    name = value.get("name")
    owner: object = value.get("owner", payload.get("headRepositoryOwner"))
    if isinstance(owner, dict):
        owner = owner.get("login") or owner.get("name")
    return f"{owner}/{name}" if isinstance(owner, str) and isinstance(name, str) else ""


def _review_threads(thread_payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Return one complete normalized review-thread page."""
    if thread_payload.get("errors"):
        raise CollectionError("review-thread-graphql-incomplete")
    try:
        container = thread_payload["data"]["repository"]["pullRequest"]["reviewThreads"]
        threads = container.get("nodes")
        page_info = container.get("pageInfo") or {}
    except (AttributeError, KeyError, TypeError) as error:
        raise CollectionError("invalid-json:review-threads") from error
    if not isinstance(threads, list) or not isinstance(page_info, dict):
        raise CollectionError("invalid-json:review-threads")
    if page_info.get("hasNextPage") is not False:
        raise CollectionError("review-thread-pagination-incomplete")
    for thread in threads:
        if not isinstance(thread, dict):
            raise CollectionError("invalid-json:review-threads")
        comments = thread.get("comments")
        if (
            not isinstance(comments, dict)
            or not isinstance(comments.get("pageInfo"), dict)
            or not isinstance(comments.get("nodes"), list)
            or any(not isinstance(comment, dict) for comment in comments["nodes"])
        ):
            raise CollectionError("invalid-json:review-thread-comments")
        if comments["pageInfo"].get("hasNextPage") is not False:
            raise CollectionError("review-comment-pagination-incomplete")
    return threads


def _read_review_threads(run: RunCommand, timeout: int, target: PRTarget) -> bytes:
    """Read supplemental review threads for the already bound PR."""
    return _run(
        run,
        [
            "gh",
            "api",
            "graphql",
            "-f",
            f"owner={target.owner}",
            "-f",
            f"name={target.repository}",
            "-F",
            f"number={target.number}",
            "-f",
            f"query={GRAPHQL_QUERY}",
        ],
        timeout,
        "gh-review-threads",
    )


def _write_review_artifacts(
    payload: dict[str, Any],
    read_threads: Callable[[], bytes],
    output: Path,
    *,
    pr_metadata_transport: str,
) -> None:
    """Join supplemental evidence and record incomplete thread coverage separately."""
    threads: list[dict[str, Any]] = []
    thread_error = None
    try:
        raw_threads = read_threads()
        thread_payload = _json(raw_threads, "review-threads")
        (output / "review-threads.raw.json").write_bytes(raw_threads)
        threads = _review_threads(thread_payload)
    except CollectionError as error:
        thread_error = str(error)
        (output / "review-threads-error.txt").write_text(f"{thread_error}\n", encoding="utf-8")
        if error.diagnostics is not None:
            _write_json(output / "review-threads-command-failure.json", error.diagnostics)
    comments = payload.get("comments") or []
    reviews = payload.get("reviews") or []
    unresolved = [item for item in threads if isinstance(item, dict) and item.get("isResolved") is False]
    active = [item for item in unresolved if item.get("isOutdated") is not True]
    outdated = [item for item in unresolved if item.get("isOutdated") is True]
    summary = {
        "pr_metadata_transport": pr_metadata_transport,
        "limited_data": pr_metadata_transport == "public-https-fallback",
        "unavailable_evidence": list(FALLBACK_UNAVAILABLE_EVIDENCE)
        if pr_metadata_transport == "public-https-fallback"
        else [],
        "review_threads_status": "unavailable" if thread_error else "available",
        "review_threads_error": thread_error,
        "review_thread_count": len(threads),
        "unresolved_review_thread_count": len(unresolved),
        "active_unresolved_review_thread_count": len(active),
        "outdated_unresolved_review_thread_count": len(outdated),
        "top_level_comment_count": len(comments),
        "review_count": len(reviews),
    }
    _write_json(output / "comments.json", comments)
    _write_json(output / "reviews.json", reviews)
    _write_json(output / "review-threads.json", threads)
    _write_json(output / "unresolved-review-threads.json", unresolved)
    _write_json(output / "online-review-summary.json", summary)


def _pr_routing(payload: dict[str, Any], target: PRTarget, output: Path, pr_metadata_transport: str) -> dict[str, Any]:
    """Validate core PR metadata before any checkout or supplemental work."""
    if any(not isinstance(payload.get(field) or [], list) for field in ("comments", "reviews", "files")):
        raise CollectionError("invalid-json:pr-view")
    if not isinstance(payload.get("body"), str):
        raise CollectionError("missing-pr-description")
    pr_state = payload.get("state")
    if pr_state not in VALID_PR_STATES:
        raise CollectionError("unsupported-pr-state")
    base_repo = f"{target.owner}/{target.repository}"
    head_repo = _head_repository(payload)
    review_path = output.resolve().with_name(f"{output.name}-review-worktree")
    return {
        "base_repo": base_repo,
        "base_host": GITHUB_HOST,
        "base_identity_source": "pr_url",
        "pr_number": payload.get("number"),
        "pr_url": payload.get("url"),
        "pr_state": pr_state,
        "base_ref": payload.get("baseRefName"),
        "base_oid": payload.get("baseRefOid"),
        "head_ref": payload.get("headRefName"),
        "head_oid": payload.get("headRefOid"),
        "head_repo": head_repo,
        "is_cross_repository": payload.get("isCrossRepository") is not False,
        "same_repo": bool(head_repo and base_repo and head_repo.casefold() == base_repo.casefold()),
        "local_checkout_required": True,
        "local_checkout_command": f"git worktree add --detach {review_path} {payload.get('headRefOid')}",
        "force_policy": "never pass --force to git or gh automatically; stop and ask the user first",
        "source_policy": (
            "inspect the exact local checkout and derive its diff locally; use public REST metadata with unavailable "
            "review evidence marked explicitly"
            if pr_metadata_transport == "public-https-fallback"
            else "inspect the exact local checkout and derive its diff locally; use gh for PR metadata and supplemental review evidence"
        ),
        "pr_metadata_transport": pr_metadata_transport,
    }


def _advertised_oid(run: RunCommand, timeout: int, remote_name: str, source_ref: str, label: str) -> str:
    """Read the single advertised object for a specific remote ref."""
    remote_ref = source_ref if source_ref.startswith("refs/") else f"refs/heads/{source_ref}"
    advertised = (
        _run(run, ["git", "ls-remote", "--exit-code", "--refs", remote_name, remote_ref], timeout, f"{label}-resolve")
        .decode()
        .strip()
        .splitlines()
    )
    if len(advertised) != 1:
        raise CollectionError(f"invalid-remote-ref:{label}")
    fields = advertised[0].split()
    if len(fields) != 2 or re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", fields[0]) is None or fields[1] != remote_ref:
        raise CollectionError(f"invalid-remote-ref:{label}")
    return fields[0]


def _fetch_exact_ref(
    run: RunCommand, timeout: int, remote_name: str, source_ref: str, label: str, *, advertised_oid: str | None = None
) -> str:
    """Resolve and fetch one immutable remote commit without shared FETCH_HEAD state."""
    oid = advertised_oid or _advertised_oid(run, timeout, remote_name, source_ref, label)
    # FETCH_HEAD belongs to the shared repository. Resolve once, then fetch that immutable
    # advertised object so another collector cannot replace the identity between commands.
    _run(run, ["git", "fetch", "--no-tags", "--refmap=", "--no-write-fetch-head", remote_name, oid], timeout, label)
    captured = _run(run, ["git", "rev-parse", "--verify", f"{oid}^{{commit}}"], timeout, f"{label}-rev-parse")
    if captured.decode().strip() != oid:
        raise CollectionError(f"fetched-object-mismatch:{label}")
    return oid


def _filesystem_path_parts(path: str, root: Path, directories: dict[Path, dict[str, Path]]) -> tuple[str, ...]:
    """Match Git path components while preserving distinct links and directory collisions."""
    # Git collapses nested worktrees to directory records; the terminator is not a name.
    parts = path.rstrip("/").split("/")
    parent = root
    canonical: list[str] = []
    for index, component in enumerate(parts):
        try:
            if parent not in directories:
                try:
                    directories[parent] = {entry.name: entry for entry in parent.iterdir()}
                except NotADirectoryError:
                    return tuple(canonical + parts[index:])
            entries = directories[parent]
            # Exact names keep distinct links separate; missing suffixes stay literal for ancestor collisions.
            if component in entries:
                selected = entries[component]
            else:
                try:
                    requested = (parent / component).lstat()
                except (FileNotFoundError, NotADirectoryError):
                    return tuple(canonical + parts[index:])
                aliases = [entry for entry in entries.values() if os.path.samestat(requested, entry.lstat())]
                if len(aliases) != 1:
                    raise CollectionError("worktree-path-alias-ambiguous")
                selected = aliases[0]
        except OSError as error:
            raise CollectionError("worktree-path-preservation-unavailable") from error
        canonical.append(selected.name)
        parent = selected
    return tuple(canonical)


def _overlapping_dirty_paths(
    dirty_paths: list[str], changed_paths: list[str], root: Path | None, directories: dict[Path, dict[str, Path]]
) -> list[str]:
    """Find namespace collisions, retaining original Git strings in preservation evidence."""
    if not changed_paths:
        return []
    changed_parts = [
        _filesystem_path_parts(path, root, directories) if root is not None else tuple(path.rstrip("/").split("/"))
        for path in changed_paths
    ]
    overlaps = []
    for dirty in dirty_paths:
        dirty_parts = (
            _filesystem_path_parts(dirty, root, directories)
            if root is not None
            else tuple(dirty.rstrip("/").split("/"))
        )
        if any(
            dirty_parts[: len(changed)] == changed or changed[: len(dirty_parts)] == dirty_parts
            for changed in changed_parts
        ):
            overlaps.append(dirty)
    return sorted(overlaps)


def _dirty_path_record(
    classes: tuple[list[str], list[str], set[str], set[str]], overlapping: set[str]
) -> tuple[list[str], int, dict[str, int]]:
    """Return the dirty paths a preflight record lists, how many it omits, and per-class counts.

    Every overlapping path is listed because it is the evidence for a block. Non-overlapping paths are sampled up to
    ``DIRTY_PATH_SAMPLE_LIMIT``, user edits first, then unignored untracked files, then ignored files, so a local
    environment tree of tens of thousands of ignored files cannot crowd out the paths a reader needs. The overlap check
    itself always ran over every dirty path before this reduction.

    Example:
        >>> listed, omitted, counts = _dirty_path_record((["a.py"], [], {"n.txt"}, {".venv/x", ".venv/y"}), {"a.py"})
        >>> listed, omitted, counts["ignored"], counts["total"]
        (['.venv/x', '.venv/y', 'a.py', 'n.txt'], 0, 2, 4)
    """
    tracked, staged, unignored, ignored = classes
    every = set(tracked).union(staged, unignored, ignored)
    edits = sorted(set(tracked).union(staged) - overlapping)
    others = edits + sorted(unignored - overlapping - set(edits)) + sorted(ignored - overlapping - set(edits))
    sample = others[:DIRTY_PATH_SAMPLE_LIMIT]
    sizes = (len(set(tracked)), len(set(staged)), len(unignored), len(ignored), len(every))
    counts = dict(zip(DIRTY_PATH_CLASSES, sizes, strict=True))
    return sorted(overlapping.intersection(every).union(sample)), len(others) - len(sample), counts


def dirty_path_record_is_consistent(preflight: dict[str, Any]) -> bool:
    """Report whether a preflight record's listed dirty paths agree with its omitted count and class counts.

    Unversioned historical records listed every dirty path and carry no counts, so they are consistent by definition.
    A versioned record must account for every distinct dirty path exactly once, listed or omitted, and may omit paths
    only after listing a full sample.

    Example:
        >>> dirty_path_record_is_consistent({"dirty_paths": ["a.py"]})
        True
        >>> counts = {"tracked": 1, "staged": 0, "untracked_unignored": 0, "ignored": 1, "total": 2}
        >>> record = {"schema_version": 1, "dirty_paths": ["a.py", ".venv/x"], "dirty_paths_omitted": 0}
        >>> dirty_path_record_is_consistent({**record, "dirty_path_counts": counts})
        True
        >>> early = {**record, "dirty_paths_omitted": 3, "dirty_path_counts": {**counts, "total": 5}}
        >>> dirty_path_record_is_consistent(early)
        False
    """
    if "schema_version" not in preflight:
        return True
    counts = preflight.get("dirty_path_counts")
    omitted = preflight.get("dirty_paths_omitted")
    listed = preflight.get("dirty_paths")
    if not (
        preflight["schema_version"] == WORKTREE_PREFLIGHT_SCHEMA_VERSION
        and isinstance(counts, dict)
        and set(counts) == set(DIRTY_PATH_CLASSES)
        and all(type(value) is int and value >= 0 for value in counts.values())
        and type(omitted) is int
        and omitted >= 0
        and isinstance(listed, list)
    ):
        return False
    overlapping = set(preflight.get("overlapping_paths") or ()).union(preflight.get("overlapping_pr_paths") or ())
    sampled = len(set(listed) - overlapping)
    # Omitting any path is only legitimate once the sample is full; a duplicate would count one path twice.
    return (
        len(set(listed)) == len(listed)
        and counts["total"] == len(listed) + omitted
        and sampled <= DIRTY_PATH_SAMPLE_LIMIT
        and (omitted == 0 or sampled == DIRTY_PATH_SAMPLE_LIMIT)
    )


def _worktree_preflight(
    run: RunCommand,
    timeout: int,
    output: Path,
    *,
    phase: str,
    current_head: str,
    base_oid: str,
    head_oid: str,
    preserve_main: bool = False,
    artifact_name: str = "worktree-preflight.json",
) -> None:
    """Block only local state that can overwrite or misrepresent the reviewed PR source."""
    tracked_paths = _git_path_list(
        _run(run, ["git", "diff", "--name-only", "-z", "HEAD", "--"], timeout, f"{phase}-tracked-worktree-paths")
    )
    staged_paths = _git_path_list(
        _run(
            run,
            ["git", "diff", "--cached", "--name-only", "-z", "HEAD", "--"],
            timeout,
            f"{phase}-staged-index-paths",
        )
    )
    # Git checkout can overwrite ignored files, so exclusion rules cannot hide local user data.
    untracked_paths = _git_path_list(
        _run(
            run,
            ["git", "ls-files", "--others", "-z"],
            timeout,
            f"{phase}-untracked-worktree-paths",
        )
    )
    # Classification only: the overlap check below still compares every untracked path, ignored or not.
    unignored_paths = set(untracked_paths).intersection(
        _git_path_list(
            _run(
                run,
                ["git", "ls-files", "--others", "--exclude-standard", "-z"],
                timeout,
                f"{phase}-unignored-untracked-paths",
            )
        )
    )
    dirty_paths = sorted(set(tracked_paths).union(staged_paths, untracked_paths))
    unmerged_paths = _git_path_list(
        _run(
            run,
            ["git", "diff", "--name-only", "-z", "--diff-filter=U", "--"],
            timeout,
            f"{phase}-unmerged-paths",
        )
    )
    pr_paths = _git_path_list(
        _run(
            run,
            ["git", "diff", "--name-only", "-z", f"{base_oid}...{head_oid}", "--"],
            timeout,
            f"{phase}-pr-paths",
        )
    )
    checkout_paths: list[str] = []
    if phase == "before-checkout" and current_head != head_oid:
        checkout_paths = _git_path_list(
            _run(
                run,
                ["git", "diff", "--name-only", "-z", current_head, head_oid, "--"],
                timeout,
                "checkout-paths",
            )
        )
    root = None
    if dirty_paths and (checkout_paths or pr_paths) and not preserve_main:
        root = Path(
            _run(run, ["git", "rev-parse", "--show-toplevel"], timeout, "preservation-worktree-root").decode().strip()
        )
        if not root.is_absolute() or not root.is_dir():
            raise CollectionError("worktree-path-preservation-root-invalid")
    # The isolated review path never checks out the invoking main tree; attached checkout needs filesystem aliases.
    directories: dict[Path, dict[str, Path]] = {}
    overlapping_paths = _overlapping_dirty_paths(dirty_paths, checkout_paths, root, directories)
    overlapping_pr_paths = _overlapping_dirty_paths(dirty_paths, pr_paths, root, directories)
    status = "clean"
    if unmerged_paths:
        status = "blocked-unmerged-index"
    elif overlapping_pr_paths:
        status = "blocked-pr-dirty-paths"
    elif overlapping_paths:
        status = "blocked-overlapping-dirty-paths"
    elif dirty_paths:
        status = "safe-unrelated-dirty-paths"
    elif current_head == head_oid:
        status = "already-at-pr-head"
    listed_dirty_paths, omitted_dirty_paths, dirty_path_counts = _dirty_path_record(
        (tracked_paths, staged_paths, unignored_paths, set(untracked_paths) - unignored_paths),
        set(overlapping_paths).union(overlapping_pr_paths),
    )
    _write_json(
        output / artifact_name,
        {
            "schema_version": WORKTREE_PREFLIGHT_SCHEMA_VERSION,
            "phase": phase,
            "status": status,
            "current_head": current_head,
            "expected_head": head_oid,
            "dirty_paths": listed_dirty_paths,
            "dirty_paths_omitted": omitted_dirty_paths,
            "dirty_path_counts": dirty_path_counts,
            "unmerged_paths": unmerged_paths,
            "pr_paths": pr_paths,
            "checkout_paths": checkout_paths,
            "overlapping_paths": overlapping_paths,
            "overlapping_pr_paths": overlapping_pr_paths,
        },
    )
    if preserve_main:
        return
    error_phase = "before-pr-checkout" if phase == "before-checkout" else "after-pr-checkout"
    if unmerged_paths:
        raise CollectionError(f"unresolved-index-{error_phase}")
    if overlapping_pr_paths:
        raise CollectionError(f"dirty-pr-worktree-{error_phase}")
    if overlapping_paths:
        raise CollectionError("dirty-tracked-worktree-overlap-before-pr-checkout")


# Inspect the actual checkout rather than accepting cached filesystem observations.
_PR_INSPECTION_OPTIONS = ("--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false")


def pr_worktree_index_unmasked(worktree: Path, *, run: RunCommand = DEFAULT_RUN_COMMAND, timeout: int = 60) -> bool:
    """Check whether Git index flags could conceal local file changes."""
    flags = _run(
        run,
        ["git", "-C", str(worktree), *_PR_INSPECTION_OPTIONS, "ls-files", "-v", "-f", "-z"],
        timeout,
        "review-worktree-index-flags",
        full_local_inventory=True,
    )
    return all(not entry[:1].islower() and entry[:1] != b"S" for entry in flags.split(b"\0") if entry)


def pr_worktree_status(worktree: Path, *, run: RunCommand = DEFAULT_RUN_COMMAND, timeout: int = 60) -> bytes:
    """Return NUL-delimited porcelain status including ignored overlays, independently of Git's filesystem caches."""
    # Report an entirely ignored cache as its directory even when the ignore rule lives inside the cache.
    return _run(
        run,
        [
            "git",
            "-C",
            str(worktree),
            *_PR_INSPECTION_OPTIONS,
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=normal",
            "--ignored=traditional",
            "--ignore-submodules=none",
        ],
        timeout,
        "review-worktree-status",
    )


def pr_worktree_is_clean(worktree: Path, *, run: RunCommand = DEFAULT_RUN_COMMAND, timeout: int = 60) -> bool:
    """Check a PR checkout for changes, including ignored overlays and index-masked tracked files."""
    return not pr_worktree_status(worktree, run=run, timeout=timeout) and pr_worktree_index_unmasked(
        worktree, run=run, timeout=timeout
    )


def _checkout_source(run: RunCommand, timeout: int) -> tuple[Path, Path]:
    """Locate the invoking checkout and its shared Git storage before any PR fetch or checkout."""
    source = Path(
        _run(run, ["git", "rev-parse", "--show-toplevel"], timeout, "source-worktree").decode().strip()
    ).resolve()
    common = Path(
        _run(run, ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], timeout, "source-common-git-dir")
        .decode()
        .strip()
    )
    if not common.is_absolute():
        raise CollectionError("invalid-source-common-git-dir")
    try:
        retained = workspace_namespace(common) is not None or workspace_namespace(source) is not None
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise CollectionError("source-worktree-identity-invalid") from error
    if retained:
        raise CollectionError("retained-review-repository:use-original-checkout")
    return source, common.resolve()


def _review_worktree_checkout(
    run: RunCommand,
    timeout: int,
    output: Path,
    routing: dict[str, Any],
    *,
    base_oid: str,
    head_oid: str,
    prior_checkout: dict[str, Any],
    source_context: tuple[Path, Path] | None = None,
) -> dict[str, Any]:
    """Create or verify an isolated detached worktree at the fetched PR head."""
    source, main_common = source_context or _checkout_source(run, timeout)
    report = output.resolve()
    review = report.with_name(f"{output.name}-review-worktree")
    worktree_location = "report-adjacent"
    if source == review:
        raise CollectionError("review-worktree-path-is-source")
    use_temporary = review.is_relative_to(main_common)
    if not use_temporary and source in review.parents:
        relative = review.relative_to(source).as_posix()
        try:
            _run(run, ["git", "check-ignore", "-q", "--", relative], timeout, "review-worktree-ignore-check")
        except CollectionError as error:
            if str(error) != "command-failed:review-worktree-ignore-check" or error.diagnostics is None:
                raise
            if error.diagnostics.get("exit_code") != 1:
                raise
            use_temporary = True
    if use_temporary:
        temporary_root = Path(tempfile.gettempdir()).resolve()
        if any(temporary_root.is_relative_to(root) for root in (source, main_common)):
            raise CollectionError("review-worktree-temporary-path-not-isolated")
        review = Path(tempfile.mkdtemp(prefix="codex-pr-review-", dir=temporary_root)) / "review-worktree"
        worktree_location = "temporary-fallback"
    current_head = _run(run, ["git", "rev-parse", "HEAD"], timeout, "pre-checkout-head").decode().strip()
    try:
        _worktree_preflight(
            run,
            timeout,
            output,
            phase="source-worktree-context",
            current_head=current_head,
            base_oid=base_oid,
            head_oid=head_oid,
            preserve_main=True,
            artifact_name="source-worktree-context.json",
        )
    except CollectionError as error:
        if not str(error).startswith("command-output-oversized:source-worktree-context-"):
            raise
        # This tree is never checked out. Preserve the diagnostic gap rather than treating it as source failure;
        # the separate review tree must still pass repository, head, branch, and cleanliness checks below.
        _write_json(
            output / "source-worktree-context.json",
            {
                "phase": "source-worktree-context",
                "status": "unavailable",
                "current_head": current_head,
                "expected_head": head_oid,
                "reason": str(error),
            },
        )
    command = ["git", "worktree", "add", "--detach", str(review), head_oid]
    routing["checkout_mode"] = "review"
    routing["local_checkout_command"] = " ".join(command)
    routing["checkout_method"] = "git-detached-review-worktree"
    _write_json(output / "pr-routing.json", routing)
    if review.is_symlink():
        raise CollectionError("review-worktree-path-is-symlink")
    reused = review.exists()
    if reused and not review.is_dir():
        raise CollectionError("review-worktree-path-occupied")
    if not reused:
        _write_json(
            output / "checkout-state.json",
            {
                "status": "worktree-create-started",
                "local_state": "main-worktree-unchanged; new-worktree-unknown",
                "worktree": review.as_posix(),
            },
        )
        _run(run, command, timeout, "review-worktree-add")
        _write_json(
            output / "checkout-state.json",
            {
                "status": "worktree-create-succeeded-unverified",
                "local_state": "main-worktree-unchanged; new-worktree-unverified",
                "worktree": review.as_posix(),
            },
        )
    try:
        review_git_dir = (
            _run(run, ["git", "-C", str(review), "rev-parse", "--git-common-dir"], timeout, "review-common-git-dir")
            .decode()
            .strip()
        )
    except CollectionError as error:
        raise CollectionError("review-worktree-path-not-registered") from error
    review_common = (review / review_git_dir).resolve()
    if main_common != review_common:
        raise CollectionError("review-worktree-repository-mismatch")
    review_root = (
        _run(run, ["git", "-C", str(review), "rev-parse", "--show-toplevel"], timeout, "review-worktree-root")
        .decode()
        .strip()
    )
    if Path(review_root).resolve() != review:
        raise CollectionError("review-worktree-path-mismatch")
    local_head = (
        _run(run, ["git", "-C", str(review), "rev-parse", "HEAD"], timeout, "review-worktree-head").decode().strip()
    )
    if local_head != head_oid:
        raise CollectionError("local-checkout-head-mismatch")
    branch = (
        _run(run, ["git", "-C", str(review), "branch", "--show-current"], timeout, "review-worktree-branch")
        .decode()
        .strip()
    )
    if branch:
        raise CollectionError("review-worktree-not-detached")
    if not pr_worktree_is_clean(review, run=run, timeout=timeout):
        raise CollectionError("review-worktree-dirty")
    if reused:
        # Git can normalize differences in bytes and modes. Only a previous pristine collection can vouch for reuse.
        try:
            prior_digest = recorded_content_digest(prior_checkout)
            observed_digest = filesystem_content_digest(review) if prior_digest else None
        except (OSError, ValueError) as error:
            raise CollectionError("review-worktree-dirty") from error
        if (
            prior_checkout.get("worktree") != review.as_posix()
            or prior_checkout.get("local_head") != head_oid
            or not prior_digest
            or prior_digest != observed_digest
        ):
            raise CollectionError("review-worktree-dirty")
    _write_json(
        output / "worktree-preflight.json",
        {
            "schema_version": WORKTREE_PREFLIGHT_SCHEMA_VERSION,
            "phase": "after-checkout",
            "status": "already-at-pr-head",
            "worktree": review.as_posix(),
            "current_head": local_head,
            "expected_head": head_oid,
            "dirty_paths": [],
            "dirty_paths_omitted": 0,
            "dirty_path_counts": dict.fromkeys(DIRTY_PATH_CLASSES, 0),
            "unmerged_paths": [],
            "pr_paths": _git_path_list(
                _run(
                    run,
                    ["git", "-C", str(review), "diff", "--name-only", "-z", f"{base_oid}...{head_oid}", "--"],
                    timeout,
                    "review-pr-paths",
                )
            ),
            "checkout_paths": [],
            "overlapping_paths": [],
            "overlapping_pr_paths": [],
        },
    )
    # The detached review tree is authoritative. Other tasks may switch the invoking
    # checkout while we collect; record that observation without rejecting verified PR source.
    final_source_head = _run(run, ["git", "rev-parse", "HEAD"], timeout, "post-review-source-head").decode().strip()
    source_head_state = "unchanged" if final_source_head == current_head else "changed"
    checkout_evidence = {
        "status": "checked-out",
        "pr_number": routing.get("pr_number"),
        "pr_url": routing.get("pr_url"),
        "verified_same_repository": routing.get("same_repo") is True and routing.get("is_cross_repository") is False,
        "local_branch": "",
        "worktree": review.as_posix(),
        "collection_run_dir": output.resolve().as_posix(),
        "worktree_location": worktree_location,
        "source_worktree": source.as_posix(),
        "worktree_lifecycle": "preserved-for-review",
        "local_head": local_head,
        "expected_head": head_oid,
        "head_matches_pr": True,
        "checkout_mode": "review",
        "checkout_method": "git-detached-review-worktree",
        "command": "not-run: existing exact clean review worktree" if reused else " ".join(command),
        "gh_checkout_failure": None,
        "target_branch_artifact": "target-branch.json",
        "pr_head_fetch_artifact": "pr-head-fetch.json",
        "diff_source": "verified-local-checkout",
        "diff_base_oid": base_oid,
        "diff_head_oid": head_oid,
        "diff_command": " ".join(
            [
                "git",
                "-C",
                review.as_posix(),
                *canonical_diff_arguments(("diff", "--binary", f"{base_oid}...{head_oid}", "--")),
            ]
        ),
        "force_policy": "no --force was used; ask the user before any forced checkout",
        "source_policy": "isolated detached worktree is authoritative for read-only code inspection",
    }
    if worktree_location == "temporary-fallback":
        checkout_evidence["worktree_temporary_root"] = review.parent.parent.as_posix()
    if reused:
        checkout_evidence["worktree_contents_sha256"] = prior_digest
    else:
        # Collection remains valid on filesystems where a private removal claim cannot be established.
        # Cleanup requires this exact fresh receipt; reverified pre-existing trees never acquire a claim.
        try:
            checkout_evidence["created_worktree"] = record_creation(review, main_common, routing.get("pr_url"))
        except (OSError, ValueError) as error:
            checkout_evidence["cleanup_unavailable"] = str(error)
            try:
                checkout_evidence["worktree_contents_sha256"] = filesystem_content_digest(review)
            except (OSError, ValueError) as digest_error:
                raise CollectionError("review-worktree-digest-unavailable") from digest_error
        else:
            checkout_evidence["worktree_contents_sha256"] = checkout_evidence["created_worktree"]["contents_sha256"]
    _write_json(output / "local-checkout.json", checkout_evidence)
    _write_json(
        output / "checkout-state.json",
        {
            "status": "checkout-verified",
            "local_state": f"isolated-exact-pr-head; main-worktree-head-{source_head_state}",
            "source_observation_version": 1,
            "source_head_before": current_head,
            "source_head_after": final_source_head,
            "local_head": local_head,
            "worktree": review.as_posix(),
        },
    )
    return checkout_evidence


class _HeadFetchRequest(NamedTuple):
    """One PR-head fetch: which ref to pull, what it must equal, and how to label the record."""

    remote_name: str
    source_ref: str
    head_ref: str
    head_oid: str
    source_policy: str
    error_prefix: str


class _CheckoutResult(NamedTuple):
    """How the local PR checkout was performed and whether ``gh pr checkout`` had to be recovered."""

    command: str
    method: str
    gh_failure: dict[str, Any] | None


def _require_checkout_identity(routing: dict[str, Any], checkout_mode: str) -> None:
    """Confirm routing carries the identity fields this checkout mode needs before any fetch."""
    url = routing.get("pr_url")
    base_ref = routing.get("base_ref")
    base_oid = routing.get("base_oid")
    head_ref = routing.get("head_ref")
    head_oid = routing.get("head_oid")
    if not all(isinstance(value, str) and value for value in (url, base_ref, base_oid, head_oid)):
        raise CollectionError("missing-pr-checkout-identity")
    if checkout_mode == "remediate" and routing.get("pr_state") != "OPEN":
        raise CollectionError("remediation-requires-open-pr")
    if checkout_mode == "remediate" and (not isinstance(head_ref, str) or not head_ref or head_ref.startswith("-")):
        raise CollectionError("missing-remediation-head-branch")


def _resolve_checkout_remote(
    run: RunCommand,
    timeout: int,
    output: Path,
    selector: Path,
    url: Any,
    *,
    review: bool,
) -> tuple[str, str]:
    """Select the caller's matching remote and record the Git transport for this PR."""
    argv = [sys.executable, str(selector), "--expected-url", url]
    remote = _json(_run(run, argv, timeout, "select-git-remote"), "select-git-remote")
    remote_name = remote.get("remote")
    remote_url = remote.get("remote_url")
    if not isinstance(remote_name, str) or not isinstance(remote_url, str):
        raise CollectionError("missing-matching-git-remote-for-pr-base")
    if review:
        # The selector may return credentials in selected or unrelated URLs. Keep only the admitted transport.
        try:
            remote_url = _fetch_transport(remote_url, url)
        except ValueError as error:
            raise CollectionError("review-caller-fetch-transport-invalid") from error
        # A named remote can have multiple URLs. Fetch the selected one even when Git would default to another.
        remote_name = remote_url
        remote = {"expected": remote.get("expected"), "remote": remote_name, "remote_url": remote_url}
    _write_json(output / "remote-selection.json", remote)
    (output / "remote-selection-error.txt").write_bytes(b"")
    (output / "remote.txt").write_text(f"{remote_name} {remote_url}\n", encoding="utf-8")
    return remote_name, remote_url


def _verified_base_transport(run: RunCommand, timeout: int, remote_url: str, pr_url: str) -> str:
    """Resolve the matched base URL and reject Git rewrites that redirect the fetch to another repository."""
    # Address the base repository itself, even when the PR branch tracks a fork or a remote name was repointed.
    try:
        transport = _fetch_transport(remote_url, pr_url)
        actual = _read_tracking_git(run, timeout, "target-branch-route", "ls-remote", "--get-url", transport)
        _fetch_transport(actual.removesuffix("\n"), pr_url)
    except (ValueError, TypeError) as error:
        raise CollectionError("target-branch-transport-invalid") from error
    return transport


def _fetch_and_verify_target_branch(
    run: RunCommand,
    timeout: int,
    output: Path,
    routing: dict[str, Any],
    remote_name: str,
    remote_url: str,
) -> None:
    """Refresh the PR's target branch and reject a base that diverged from the PR metadata."""
    base_ref = routing.get("base_ref")
    base_oid = routing.get("base_oid")
    transport = _verified_base_transport(run, timeout, remote_url, routing["pr_url"])
    base_local = _fetch_exact_ref(run, timeout, transport, f"refs/heads/{base_ref}", "target-branch-fetch")
    base_matches = base_local == base_oid
    base_is_ancestor = base_matches or _git_is_ancestor(run, timeout, base_oid, base_local)
    base_relation = "matches-pr-metadata" if base_matches else "advanced" if base_is_ancestor else "diverged"
    target = {
        "status": "fetched",
        "remote": remote_name,
        "remote_url": remote_url,
        "base_ref": base_ref,
        "remote_ref": base_local,
        "local_head": base_local,
        "expected_base_oid": base_oid,
        "base_matches_pr_metadata": base_matches,
        "expected_base_is_ancestor": base_is_ancestor,
        "base_relation": base_relation,
        "command": f"git fetch --no-tags --refmap= --no-write-fetch-head {transport} {base_local}",
        "source_policy": "target branch is refreshed before review; advancement from the PR-recorded base is review context, while divergence fails an open-PR review",
    }
    _write_json(output / "target-branch.json", target)
    if routing.get("pr_state") == "OPEN" and not base_is_ancestor:
        raise CollectionError(f"target-branch-diverged:{base_local}:{base_oid}")


def _fetch_pr_head_ref(run: RunCommand, timeout: int, output: Path, request: _HeadFetchRequest) -> None:
    """Fetch one PR head ref, record the receipt, and reject an OID that disagrees with metadata."""
    head_local = _fetch_exact_ref(
        run, timeout, request.remote_name, request.source_ref, f"{request.error_prefix}-fetch"
    )
    head = {
        "status": "fetched",
        "remote": request.remote_name,
        "head_ref": request.head_ref,
        "remote_ref": head_local,
        "source_ref": request.source_ref,
        "local_head": head_local,
        "expected_head_oid": request.head_oid,
        "head_matches_pr_metadata": head_local == request.head_oid,
        "command": f"git fetch --no-tags --refmap= --no-write-fetch-head {request.remote_name} {head_local}",
        "source_policy": request.source_policy,
    }
    _write_json(output / "pr-head-fetch.json", head)
    if head_local != request.head_oid:
        raise CollectionError(f"{request.error_prefix}-oid-mismatch:{head_local}:{request.head_oid}")


def _select_and_fetch_pr_head(
    run: RunCommand,
    timeout: int,
    output: Path,
    routing: dict[str, Any],
    remote_name: str,
) -> None:
    """Pick the PR head source this transport allows, then fetch and verify it."""
    number = routing.get("pr_number")
    head_ref = routing.get("head_ref")
    head_oid = routing.get("head_oid")
    if routing.get("pr_metadata_transport") == "public-https-fallback" and isinstance(number, int):
        source_ref = f"refs/pull/{number}/head"
        request = _HeadFetchRequest(
            remote_name=remote_name,
            source_ref=source_ref,
            head_ref=source_ref,
            head_oid=head_oid,
            source_policy="public fallback verifies GitHub's pull ref against REST metadata before detached local checkout",
            error_prefix="public-pr-head",
        )
    elif (
        routing.get("same_repo") is True
        and routing.get("pr_state") == "OPEN"
        and isinstance(head_ref, str)
        and head_ref
    ):
        request = _HeadFetchRequest(
            remote_name=remote_name,
            source_ref=head_ref,
            head_ref=head_ref,
            head_oid=head_oid,
            source_policy="PR branch is refreshed before local checkout and conflict analysis",
            error_prefix="pr-head",
        )
    elif isinstance(number, int):
        # Fork commits may be absent locally; fetch before inspecting checkout overlap, not during checkout.
        source_ref = f"refs/pull/{number}/head"
        historical = routing.get("pr_state") != "OPEN"
        request = _HeadFetchRequest(
            remote_name=remote_name,
            source_ref=source_ref,
            head_ref=source_ref,
            head_oid=head_oid,
            source_policy="PR head is refreshed from GitHub's pull ref and verified against metadata before checkout preflight",
            error_prefix="historical-pr-head" if historical else "pr-head",
        )
    else:
        raise CollectionError("missing-pr-checkout-identity")
    _fetch_pr_head_ref(run, timeout, output, request)


def _remediation_tracking_branch_checkout(
    run: RunCommand,
    timeout: int,
    routing: dict[str, Any],
    remote_name: str,
    error: CollectionError,
) -> list[str]:
    """Point the remote-tracking ref at the PR head and return the branch-checkout command."""
    head_ref = routing.get("head_ref")
    head_oid = routing.get("head_oid")
    tracking_ref = f"refs/remotes/{remote_name}/{head_ref}"
    existing_tracking_head = _git_optional_ref(run, timeout, tracking_ref, "remediation-existing-tracking-branch")
    if existing_tracking_head is not None and not _git_is_ancestor(run, timeout, existing_tracking_head, head_oid):
        raise CollectionError("remediation-tracking-branch-diverged", diagnostics=error.diagnostics)
    _run(
        run,
        ["git", "update-ref", tracking_ref, head_oid, existing_tracking_head or "0" * 40],
        timeout,
        "remediation-head-tracking-ref",
    )
    tracking_head = (
        _run(run, ["git", "rev-parse", tracking_ref], timeout, "remediation-head-tracking-ref-verify").decode().strip()
    )
    if tracking_head != head_oid:
        raise CollectionError("remediation-head-tracking-ref-mismatch", diagnostics=error.diagnostics)
    return ["git", "checkout", "--track", "-b", head_ref, f"{remote_name}/{head_ref}"]


def _remediation_branch_fallback(
    run: RunCommand,
    timeout: int,
    routing: dict[str, Any],
    remote_name: str,
    error: CollectionError,
) -> list[str]:
    """Recover a same-repo remediation checkout onto the PR's own branch after ``gh`` failed."""
    head_ref = routing.get("head_ref")
    head_oid = routing.get("head_oid")
    branch_ref = f"refs/heads/{head_ref}"
    _run(run, ["git", "check-ref-format", branch_ref], timeout, "remediation-head-branch-format")
    local_branch_head = _git_optional_ref(run, timeout, branch_ref, "remediation-existing-branch")
    if local_branch_head is not None:
        if local_branch_head != head_oid:
            raise CollectionError("remediation-existing-branch-not-at-pr-head", diagnostics=error.diagnostics)
        return ["git", "checkout", "--no-guess", head_ref]
    return _remediation_tracking_branch_checkout(run, timeout, routing, remote_name, error)


def _compare_local_branch(run: RunCommand, timeout: int, head_ref: str, head_oid: str) -> dict[str, Any]:
    """Compare a named local branch with the fetched pull-request revision."""
    ref = f"refs/heads/{head_ref}"
    comparison: dict[str, Any] = {"relation": "unavailable", "pr_head_oid": head_oid}
    try:
        _run(run, ["git", "check-ref-format", ref], timeout, "pr-local-branch-format")
        comparison["ref"] = ref
        local_oid = _git_optional_ref(run, timeout, ref, "pr-local-branch")
        if local_oid is None:
            return {**comparison, "relation": "absent"}
        comparison["local_head_oid"] = local_oid
        if local_oid == head_oid:
            return {**comparison, "relation": "equal", "behind": 0, "ahead": 0}
        # Shallow roots may hide a common ancestor or an ancestry path between these exact tips.
        shallow = _run(run, ["git", "rev-parse", "--is-shallow-repository"], timeout, "pr-history-depth").strip()
        if shallow != b"false":
            return {**comparison, "reason": "shallow-history" if shallow == b"true" else "unknown-history-depth"}
        # Count immutable tips so a concurrent ref update cannot change the comparison halfway through.
        counts = _run(
            run,
            ["git", "rev-list", "--left-right", "--count", f"{head_oid}...{local_oid}"],
            timeout,
            "pr-local-branch-history",
        )
    except CollectionError as error:
        return {**comparison, "error": str(error)}
    match = re.fullmatch(rb"([0-9]{1,19})[ \t]+([0-9]{1,19})\s*", counts)
    if not match:
        return comparison
    behind, ahead = map(int, match.groups())
    if not (behind or ahead):
        return comparison
    relation = "diverged" if behind and ahead else "behind" if behind else "ahead"
    return {**comparison, "relation": relation, "behind": behind, "ahead": ahead}


def _fork_branch_names(routing: dict[str, Any]) -> tuple[str, str]:
    """Return the native head name and fork-owner alias for this PR."""
    head_ref = routing["head_ref"]
    return head_ref, f"{routing['head_repo'].split('/')[0]}/{head_ref}"


def _fork_branch_comparison(
    run: RunCommand,
    timeout: int,
    routing: dict[str, Any],
    *,
    target: str | None = None,
    require_unique_name: bool = False,
) -> dict[str, Any]:
    """Find a source-tracked native branch among the head name and its fork-owner alias."""
    head_ref, head_oid = routing["head_ref"], routing["head_oid"]
    names = _fork_branch_names(routing)
    unavailable = {"pr_head_oid": head_oid, "relation": "unavailable", "reason": "ambiguous-or-unverified-branch"}
    verified = []
    observed = 0

    read_git = partial(_read_tracking_git, run, timeout, "fork-branch-tracking")
    for name in names:
        if target is not None and name != target:
            continue
        comparison = _compare_local_branch(run, timeout, name, head_oid)
        if comparison["relation"] == "absent":
            continue
        observed += 1
        if "local_head_oid" not in comparison:
            return unavailable
        try:
            verify_pr_tracking(
                read_git,
                name,
                head_ref,
                routing["head_repo"],
                routing["pr_url"],
                routing["pr_number"],
                allow_pull_ref=True,
            )
        except CollectionError:
            return unavailable
        except ValueError:
            continue
        verified.append(comparison)
    if len(verified) == 1 and (not require_unique_name or observed == 1):
        return verified[0]
    if not observed and (target is None or target in names):
        return {"ref": f"refs/heads/{target or head_ref}", "pr_head_oid": head_oid, "relation": "absent"}
    return unavailable


def _record_checkout_stop(
    output: Path,
    head: str,
    comparison: dict[str, Any],
    gh_failure: dict[str, Any] | None,
    *,
    branch: str | None = None,
    collision_status: str | None = None,
) -> _RemediationCheckoutStopped:
    """Retain the native command outcome and the source-verified disposition for this attempt."""
    diagnostics = gh_failure["diagnostics"] if gh_failure else None
    status = collision_status or "remediation-fork-checkout-stopped"
    _write_json(
        output / "checkout-state.json",
        {
            "status": status,
            "native_checkout_status": "failed" if gh_failure else "succeeded",
            "local_state": "changed-or-unknown",
            "post_checkout_head": head,
            "post_checkout_branch": branch,
            "local_branch_comparison": comparison,
            "gh_checkout_failure": gh_failure,
        },
    )
    code = "remediation-gh-checkout-recovery-required" if gh_failure else "local-checkout-head-mismatch"
    return _RemediationCheckoutStopped(code, status, diagnostics=diagnostics)


def _assess_native_checkout(
    run: RunCommand,
    timeout: int,
    output: Path,
    routing: dict[str, Any],
    remote: str,
    local_head: str,
    *,
    branch: str | None = None,
    gh_failure: dict[str, Any] | None = None,
) -> CollectionError:
    """Distinguish preserved local commits from a PR that moved during either native checkout outcome."""
    head_oid = routing["head_oid"]
    diagnostics = (gh_failure or {}).get("diagnostics") or {}
    compatible = (
        diagnostics.get("failure_class") == "github-command-failed"
        and diagnostics.get("failure_reason") in FORK_BRANCH_COLLISION_REASONS
    )
    # A failed checkout may leave a different branch attached. An unnamed failure with two existing
    # candidates cannot identify the obstruction, even when only one candidate tracks the PR.
    target = diagnostics.get("checkout_branch") if gh_failure else branch
    same_repository = routing["same_repo"] is True
    kind = "same-repository" if same_repository else "fork"
    if same_repository:
        # A same-name branch can serve an unrelated remote. Bind it before offering branch cleanup.
        if not branch or branch != routing["head_ref"]:
            return CollectionError("local-checkout-head-mismatch")
        try:
            verify_pr_tracking(
                partial(_read_tracking_git, run, timeout, "pr-branch-tracking"),
                branch,
                routing["head_ref"],
                routing["head_repo"],
                routing["pr_url"],
                routing["pr_number"],
            )
        except (ValueError, CollectionError):
            return CollectionError("local-checkout-head-mismatch")
        comparison = _compare_local_branch(run, timeout, branch, head_oid)
    else:
        comparison = _fork_branch_comparison(run, timeout, routing, target=target, require_unique_name=compatible)
    local_commits = comparison["relation"] in {"ahead", "diverged"}
    if gh_failure:
        # A ref advertisement is necessary only to confirm a local-only collision. A terminal native failure
        # keeps its original diagnostic even if the remote is unavailable for any further read.
        if not local_commits or not compatible:
            return _record_checkout_stop(output, local_head, comparison, gh_failure)
    state = {
        "status": "gh-checkout-failed-recovery-assessment-started"
        if gh_failure
        else f"native-{kind}-checkout-head-mismatch",
        "native_checkout_status": "failed" if gh_failure else "succeeded",
        "post_checkout_branch": branch,
        "post_checkout_head": local_head,
        "expected_head": head_oid,
        "gh_checkout_failure": gh_failure,
    }
    if "reason" in comparison:
        state["local_branch_comparison"] = comparison
    # If remote verification fails, retain the observed checkout without declaring a local-only change.
    _write_json(output / "checkout-state.json", state)
    if not gh_failure and (not local_commits or comparison.get("local_head_oid") != local_head):
        return CollectionError("local-checkout-head-mismatch")
    source_ref = f"refs/heads/{routing['head_ref']}" if same_repository else f"refs/pull/{routing['pr_number']}/head"
    transport = _verified_base_transport(run, timeout, remote, routing["pr_url"]) if same_repository else remote
    current_pr = _advertised_oid(run, timeout, transport, source_ref, "post-checkout-pr-head")
    if current_pr != head_oid:
        _write_json(output / "checkout-state.json", {**state, "post_checkout_pr_head_oid": current_pr})
        return CollectionError(
            "pr-head-changed-during-checkout", diagnostics=gh_failure["diagnostics"] if gh_failure else None
        )
    if not gh_failure:
        _worktree_preflight(
            run,
            timeout,
            output,
            phase="after-checkout",
            current_head=local_head,
            base_oid=routing["base_oid"],
            head_oid=head_oid,
        )
    # Compare the complete tip trees so a diverged branch shows both sides' changes. The count limit
    # bounds path rows while Git's final totals still cover every file. Never run configured diff drivers.
    try:
        diffstat = _run(
            run,
            [
                "git",
                "--no-pager",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.quotePath=true",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--no-color",
                "--no-renames",
                "--no-relative",
                "--ignore-submodules=none",
                "--submodule=short",
                "--stat=100,60,12",
                head_oid,
                comparison["local_head_oid"],
                "--",
            ],
            timeout,
            "fork-branch-diffstat",
            local_objects_only=True,
        )
        comparison["diffstat"] = diffstat.decode("utf-8", errors="backslashreplace").rstrip("\n") or "0 files changed"
    except CollectionError as error:
        comparison["diffstat"] = f"unavailable:{error}"
    return _record_checkout_stop(
        output,
        local_head,
        comparison,
        gh_failure,
        branch=branch,
        collision_status=f"remediation-{kind}-checkout-branch-collision",
    )


def occupied_checkout_command(pr_dir: Path, checkout: dict[str, Any], url: str, heads: tuple[str, ...]) -> str | None:
    """Bind a native retry to its original occupancy diagnostic, local branch and linked destination."""
    failure = checkout.get("gh_checkout_failure")
    diagnostic = failure.get("diagnostics") if isinstance(failure, dict) else None
    branch = checkout.get("local_branch")
    if (
        not isinstance(diagnostic, dict)
        or diagnostic.get("failure_class") != "github-command-failed"
        or diagnostic.get("failure_reason") != "local-branch-in-other-worktree"
        or diagnostic.get("checkout_branch") not in heads
        or diagnostic.get("label") != "local-pr-checkout"
        or failure.get("command") != f"gh pr checkout {url}"
        or not isinstance(branch, str)
        or branch in heads
        or not re.fullmatch(rf"codex-remediate-{re.escape(url.split('/')[-1])}-[0-9a-f]{{32}}", branch)
    ):
        return None
    locator = pr_dir.parent / "remediation-worktree.json"
    try:
        record = json.loads(locator.read_bytes())
    except (OSError, ValueError):
        return None
    if (
        locator.is_symlink()
        or not isinstance(record, dict)
        or not record.get("worktree")
        or record["worktree"] != checkout.get("worktree")
    ):
        return None
    return f"gh pr checkout {url} --branch {branch}"


def _retry_occupied_checkout(
    run: RunCommand,
    timeout: int,
    output: Path,
    routing: dict[str, Any],
    argv: list[str],
    failure: dict[str, Any],
    head: str,
) -> _CheckoutResult:
    """Retry only in the pristine detached worktree allocated by this remediation run."""
    # Cleanup imports the finalizer and collector, so load its registration verifier only on this recovery path.
    import remediation_worktree_cleanup as cleanup

    git = partial(_read_tracking_git, run, timeout, "occupied-checkout-proof")
    try:
        allocation = cleanup._allocation(output.parent.resolve())
        cleanup._verify_registration(allocation)
        locator = json.loads((output.parent / "remediation-worktree.json").read_bytes())
        occupied = failure["diagnostics"]["checkout_branch"]
        registrations = git("worktree", "list", "--porcelain", "-z").split("\0")
        branch = f"codex-remediate-{routing['pr_number']}-{secrets.token_hex(16)}"
        if (
            Path(git("rev-parse", "--show-toplevel")).resolve() != allocation.checkout
            or head != locator["initial_head"]
            or git("branch", "--show-current")
            or registrations.count(f"branch refs/heads/{occupied}") != 1
            or not pr_worktree_is_clean(allocation.checkout, run=run, timeout=timeout)
            or any(
                (allocation.admin / name).exists()
                for name in (
                    "MERGE_HEAD",
                    "CHERRY_PICK_HEAD",
                    "REVERT_HEAD",
                    "rebase-merge",
                    "rebase-apply",
                    "sequencer",
                )
            )
            or branch in _fork_branch_names(routing)
            or git("for-each-ref", "--format=%(refname)", f"refs/heads/{branch}")
        ):
            raise ValueError("occupied-checkout-destination-changed")
        retry = [*argv, "--branch", branch]
        # A failed tracking check must not look like permission to start another retry on resume.
        _write_json(
            output / "checkout-state.json",
            {
                "status": "occupied-checkout-retry-started",
                "local_state": "changed-or-unknown",
                "command": " ".join(retry),
                "gh_checkout_failure": failure,
            },
        )
        _run(run, retry, timeout, "occupied-pr-checkout")
        if git("branch", "--show-current") != branch or git("rev-parse", "HEAD") != routing["head_oid"]:
            raise ValueError("occupied-checkout-branch-or-head-mismatch")
        verify_pr_tracking(
            git, branch, routing["head_ref"], routing["head_repo"], argv[3], routing["pr_number"], allow_pull_ref=True
        )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        cleanup.finalizer.DeriveError,
    ) as error:
        raise CollectionError("remediation-occupied-checkout-unverified") from error
    return _CheckoutResult(command=" ".join(retry), method="gh-pr-checkout", gh_failure=failure)


def _gh_checkout_with_fallback(
    run: RunCommand,
    timeout: int,
    output: Path,
    routing: dict[str, Any],
    repository_kind: str,
    remote_name: str,
    gh_checkout_argv: list[str],
) -> _CheckoutResult:
    """Run ``gh pr checkout`` and, for a same-repo PR, recover onto its branch when that fails."""
    base_oid = routing.get("base_oid")
    head_oid = routing.get("head_oid")
    # Checkout may alter the worktree before returning an error; retain conservative state first.
    _write_json(
        output / "checkout-state.json",
        {"status": "checkout-command-started", "local_state": "changed-or-unknown"},
    )
    gh_checkout_failure: dict[str, Any] | None = None
    try:
        _run(
            run,
            gh_checkout_argv,
            timeout,
            "local-pr-checkout",
            checkout_branches=_fork_branch_names(routing) if repository_kind == "fork" else (routing["head_ref"],),
        )
        checkout_command = " ".join(gh_checkout_argv)
        checkout_method = "gh-pr-checkout"
    except CollectionError as error:
        gh_checkout_failure = {
            "command": " ".join(gh_checkout_argv),
            "code": str(error),
            "diagnostics": error.diagnostics,
        }
        _write_json(
            output / "checkout-state.json",
            {
                "status": "gh-checkout-failed-recovery-assessment-started",
                "local_state": "changed-or-unknown",
                "gh_checkout_failure": gh_checkout_failure,
            },
        )
        post_gh_head = _run(run, ["git", "rev-parse", "HEAD"], timeout, "post-gh-checkout-head").decode().strip()
        _worktree_preflight(
            run,
            timeout,
            output,
            phase="after-checkout",
            current_head=post_gh_head,
            base_oid=base_oid,
            head_oid=head_oid,
        )
        diagnostic = error.diagnostics or {}
        if (
            repository_kind in {"fork", "same-repository"}
            and diagnostic.get("failure_class") == "github-command-failed"
            and diagnostic.get("failure_reason") == "local-branch-in-other-worktree"
            and diagnostic.get("checkout_branch")
            and (output.parent / "remediation-worktree-owner.json").is_file()
        ):
            return _retry_occupied_checkout(
                run, timeout, output, routing, gh_checkout_argv, gh_checkout_failure, post_gh_head
            )
        if repository_kind == "fork":
            raise _assess_native_checkout(
                run, timeout, output, routing, remote_name, post_gh_head, gh_failure=gh_checkout_failure
            ) from error
        if repository_kind != "same-repository":
            raise CollectionError("remediation-gh-checkout-recovery-required", diagnostics=error.diagnostics) from error
        fallback_argv = _remediation_branch_fallback(run, timeout, routing, remote_name, error)
        _run(run, fallback_argv, timeout, "remediation-original-branch-checkout")
        checkout_command = " ".join(fallback_argv)
        checkout_method = "git-original-branch-fallback"
    _write_json(
        output / "checkout-state.json",
        {
            "status": "checkout-command-succeeded-unverified",
            "local_state": "changed-or-unknown",
            "gh_checkout_failure": gh_checkout_failure,
        },
    )
    return _CheckoutResult(command=checkout_command, method=checkout_method, gh_failure=gh_checkout_failure)


def _finalize_checkout_evidence(
    run: RunCommand,
    timeout: int,
    output: Path,
    routing: dict[str, Any],
    checkout_mode: str,
    result: _CheckoutResult,
    assessment_remote: str | None,
) -> dict[str, Any]:
    """Read back the worktree state, verify it is at the PR head, and write checkout evidence."""
    base_oid = routing.get("base_oid")
    head_oid = routing.get("head_oid")
    routing["local_checkout_command"] = result.command
    routing["checkout_method"] = result.method
    _write_json(output / "pr-routing.json", routing)
    branch = _run(run, ["git", "branch", "--show-current"], timeout, "checkout-branch").decode().strip()
    worktree = _run(run, ["git", "rev-parse", "--show-toplevel"], timeout, "checkout-worktree").decode().strip()
    local_head = _run(run, ["git", "rev-parse", "HEAD"], timeout, "checkout-head").decode().strip()
    matches = local_head == head_oid
    checkout_evidence = {
        "status": "checked-out",
        "pr_number": routing.get("pr_number"),
        "pr_url": routing.get("pr_url"),
        "verified_same_repository": routing.get("same_repo") is True and routing.get("is_cross_repository") is False,
        "local_branch": branch,
        "worktree": Path(worktree).resolve().as_posix(),
        "local_head": local_head,
        "expected_head": head_oid,
        "head_matches_pr": matches,
        "checkout_mode": checkout_mode,
        "checkout_method": result.method,
        "command": result.command,
        "gh_checkout_failure": result.gh_failure,
        "target_branch_artifact": "target-branch.json",
        "pr_head_fetch_artifact": "pr-head-fetch.json",
        "diff_source": "verified-local-checkout",
        "diff_base_oid": base_oid,
        "diff_head_oid": head_oid,
        "diff_command": " ".join(
            ["git", *canonical_diff_arguments(("diff", "--binary", f"{base_oid}...{head_oid}", "--"))]
        ),
        "force_policy": "no --force was used; ask the user before any forced checkout",
        "source_policy": "local checkout is authoritative for code inspection and edits",
    }
    if not matches:
        if assessment_remote and result.method == "gh-pr-checkout":
            raise _assess_native_checkout(run, timeout, output, routing, assessment_remote, local_head, branch=branch)
        raise CollectionError("local-checkout-head-mismatch")
    if checkout_mode == "remediate" and not branch:
        raise CollectionError("remediation-checkout-detached")
    _worktree_preflight(
        run,
        timeout,
        output,
        phase="after-checkout",
        current_head=local_head,
        base_oid=base_oid,
        head_oid=head_oid,
    )
    _write_json(output / "local-checkout.json", checkout_evidence)
    _write_json(
        output / "checkout-state.json",
        {
            "status": "checkout-verified",
            "local_state": "exact-pr-head",
            "local_head": local_head,
            "gh_checkout_failure": result.gh_failure,
        },
    )
    return checkout_evidence


def _checkout(
    run: RunCommand,
    timeout: int,
    output: Path,
    payload: dict[str, Any],
    routing: dict[str, Any],
    selector: Path,
    *,
    checkout_mode: str,
    prior_checkout: dict[str, Any],
) -> dict[str, Any]:
    """Fetch verified target/head refs and prepare mode-specific local PR source."""
    _require_checkout_identity(routing, checkout_mode)
    url = routing.get("pr_url")
    base_oid = routing.get("base_oid")
    head_oid = routing.get("head_oid")
    source_context = _checkout_source(run, timeout)
    remote_name, remote_url = _resolve_checkout_remote(
        run, timeout, output, selector, url, review=checkout_mode == "review"
    )
    _fetch_and_verify_target_branch(run, timeout, output, routing, remote_name, remote_url)
    _select_and_fetch_pr_head(run, timeout, output, routing, remote_name)

    if checkout_mode == "review":
        return _review_worktree_checkout(
            run,
            timeout,
            output,
            routing,
            base_oid=base_oid,
            head_oid=head_oid,
            prior_checkout=prior_checkout,
            source_context=source_context,
        )

    current_head = _run(run, ["git", "rev-parse", "HEAD"], timeout, "pre-checkout-head").decode().strip()
    _worktree_preflight(
        run,
        timeout,
        output,
        phase="before-checkout",
        current_head=current_head,
        base_oid=base_oid,
        head_oid=head_oid,
    )
    gh_checkout_argv = ["gh", "pr", "checkout", url]
    routing["checkout_mode"] = checkout_mode
    routing["local_checkout_command"] = " ".join(gh_checkout_argv)
    _write_json(output / "pr-routing.json", routing)
    if (
        routing.get("same_repo") is False
        and payload.get("isCrossRepository") is True
        and _github_remote_identity(f"https://{GITHUB_HOST}/{routing['head_repo']}") is not None
    ):
        repository_kind = "fork"
    elif routing.get("same_repo") is True and payload.get("isCrossRepository") is False:
        repository_kind = "same-repository"
    else:
        repository_kind = "unknown"
    result = _gh_checkout_with_fallback(run, timeout, output, routing, repository_kind, remote_name, gh_checkout_argv)
    assessment_remote = {"fork": remote_name, "same-repository": remote_url}.get(repository_kind)
    return _finalize_checkout_evidence(run, timeout, output, routing, checkout_mode, result, assessment_remote)


def _clear_collector_artifacts(output: Path) -> None:
    """Remove this collector's prior evidence so one output directory never mixes attempts."""
    for filename in (*COLLECTOR_EVIDENCE_ARTIFACTS, "command-failure.json", "pr-error.txt", "pr-target.txt"):
        (output / filename).unlink(missing_ok=True)


def _enclosing_review_run(output: Path) -> Path | None:
    """Locate a strict ancestor in the allocation or promotion layout under the nearest report root."""
    for root in output.parents:
        if not (root.match(".reports/codex") or root.match("codex-rig/reports")):
            continue
        skill = root / "code-review"
        if not output.is_relative_to(skill):
            return None
        parts = output.relative_to(skill).parts
        if len(parts) >= 2 and TIMESTAMP_RUN_ID.fullmatch(parts[0]):
            return skill / parts[0]
        if len(parts) >= 3 and re.fullmatch(r"pr-[1-9]\d*", parts[0]) and PROMOTED_RUN_ID.fullmatch(parts[1]):
            return skill / parts[0] / parts[1]
        return None
    return None


def collect_pr(
    *,
    target: str,
    output: Path,
    checkout: bool,
    timeout_seconds: int,
    checkout_mode: str = "review",
    run: RunCommand | None = None,
) -> int:
    """Collect one PR context pack and optionally update its verified checkout."""
    # Promotion moves the run directory. The detached checkout must remain its sibling.
    if checkout and checkout_mode == "review":
        parent = _enclosing_review_run(output.resolve())
        if parent is not None and (parent / "review-entry.json").is_file():
            print(f"Review checkout requires the run root. Retry with --out set to {parent}", file=sys.stderr)
            return 2
    output.mkdir(parents=True, exist_ok=True)
    prior_checkout = {}
    receipt_path = output / "local-checkout.json"
    if checkout and checkout_mode == "review" and not receipt_path.is_symlink() and receipt_path.is_file():
        try:
            if receipt_path.stat().st_size <= MAX_OUTPUT_BYTES:
                parsed = json.loads(receipt_path.read_bytes())
                if isinstance(parsed, dict):
                    prior_checkout = parsed
        except (OSError, ValueError):
            pass  # An unreadable prior receipt cannot authorize reuse of an occupied path.
    _clear_collector_artifacts(output)
    command_runner = subprocess.run if run is None else run
    try:
        if checkout_mode not in CHECKOUT_MODES:
            raise CollectionError("invalid-checkout-mode")
        if checkout_mode == "remediate" and not checkout:
            raise CollectionError("remediation-requires-checkout")
        requested_target = _parse_pr_target(target)
        normalized_target = (
            requested_target.url
            if requested_target and requested_target.owner
            else (str(requested_target.number) if requested_target else "current-branch-pr")
        )
        (output / "pr-target.txt").write_text(f"{normalized_target}\n", encoding="utf-8")
        for command in ("git", "gh"):
            if find_on_path(command) is None:
                raise CollectionError(f"missing-command:{command}")
        status = _run(command_runner, ["git", "status", "--short"], timeout_seconds, "git-status")
        (output / "status.txt").write_bytes(status)
        selector = Path(__file__).resolve().with_name("select-git-remote.py")
        payload_bytes, pr_metadata_transport = _read_pr_metadata(
            command_runner,
            requested_target,
            timeout_seconds,
            checkout=checkout,
        )
        raw_payload = _json(payload_bytes, "pr-view")
        if pr_metadata_transport == "public-https-fallback":
            fallback_target = _fallback_target(requested_target, command_runner, timeout_seconds)
            if fallback_target is None:
                raise CollectionError("missing-trusted-pr-fallback-identity")
            if not checkout:
                raise CollectionError("public-pr-fallback-requires-checkout")
            payload = _normalized_public_pr(raw_payload, fallback_target)
            payload_bytes = json.dumps(payload, indent=2, sort_keys=True).encode() + b"\n"
        else:
            payload = raw_payload
        url = payload.get("url")
        number = payload.get("number")
        try:
            returned_target = _parse_pr_target(url) if isinstance(url, str) else None
        except CollectionError as error:
            raise CollectionError("missing-pr-identity") from error
        if returned_target is None or not isinstance(number, int) or returned_target.number != number:
            raise CollectionError("missing-pr-identity")
        if requested_target and requested_target.owner:
            requested_identity = (requested_target.owner.casefold(), requested_target.repository.casefold())
            returned_identity = (returned_target.owner.casefold(), returned_target.repository.casefold())
            if returned_target.number != requested_target.number or returned_identity != requested_identity:
                raise CollectionError("pr-identity-mismatch")
        (output / "pr.json").write_bytes(payload_bytes)
        routing = _pr_routing(payload, returned_target, output, pr_metadata_transport)
        _write_json(output / "pr-routing.json", routing)
        files = payload.get("files") or []
        file_names = sorted(
            item["path"] for item in files if isinstance(item, dict) and isinstance(item.get("path"), str)
        )
        (output / "files.txt").write_text("".join(f"{name}\n" for name in file_names), encoding="utf-8")
        (output / "untracked.txt").write_bytes(b"")

        read_threads = partial(_read_review_threads, command_runner, timeout_seconds, returned_target)
        if checkout_mode == "remediate":
            # Only the bounded supplemental read leaves the caller thread. Git and artifact writes
            # keep a single owner, and a failed checkout still retains the online evidence.
            write_artifacts = partial(
                _write_review_artifacts, output=output, pr_metadata_transport=pr_metadata_transport
            )
            with ThreadPoolExecutor(max_workers=1) as pool:
                threads = pool.submit(read_threads)
                try:
                    checkout_evidence = _checkout(
                        command_runner,
                        timeout_seconds,
                        output,
                        payload,
                        routing,
                        selector,
                        checkout_mode=checkout_mode,
                        prior_checkout=prior_checkout,
                    )
                except BaseException as checkout_failure:
                    # The checkout failure decides the result and its recovery code. A failed evidence
                    # write must not replace it: re-raising here keeps the write error as __context__
                    # while leaving any __cause__ from the checkout itself intact.
                    try:
                        write_artifacts(payload, threads.result)
                    except OSError:
                        raise checkout_failure
                    raise
                write_artifacts(payload, threads.result)
        else:
            _write_review_artifacts(payload, read_threads, output, pr_metadata_transport=pr_metadata_transport)
            if checkout:
                checkout_evidence = _checkout(
                    command_runner,
                    timeout_seconds,
                    output,
                    payload,
                    routing,
                    selector,
                    checkout_mode=checkout_mode,
                    prior_checkout=prior_checkout,
                )

        if checkout:
            revision_range = f"{checkout_evidence['diff_base_oid']}...{checkout_evidence['diff_head_oid']}"
            diff_prefix = ["git", "-C", checkout_evidence["worktree"]] if checkout_mode == "review" else ["git"]
            diff = _run(
                command_runner,
                [*diff_prefix, *canonical_diff_arguments(("diff", "--binary", revision_range, "--"))],
                timeout_seconds,
                "local-pr-diff",
            )
            (output / "diff.patch").write_bytes(diff)
            # The verified comparison is complete even when GitHub CLI truncates its file metadata.
            changed = _run(
                command_runner,
                [*diff_prefix, *canonical_diff_arguments(("diff", "--name-only", "-z", revision_range, "--"))],
                timeout_seconds,
                "local-pr-files",
            )
            names = _git_path_list(changed)
            (output / "files.txt").write_text("".join(f"{name}\n" for name in names), encoding="utf-8")
            (output / "diffstat.txt").write_bytes(
                _optional_command_output(
                    command_runner,
                    [*diff_prefix, *canonical_diff_arguments(("diff", "--stat", revision_range, "--"))],
                    timeout_seconds,
                    "diff-stat",
                )
            )
            (output / "numstat.txt").write_bytes(
                _optional_command_output(
                    command_runner,
                    [*diff_prefix, *canonical_diff_arguments(("diff", "--numstat", revision_range, "--"))],
                    timeout_seconds,
                    "diff-numstat",
                )
            )
        else:
            pr_args = [returned_target.url]
            diff = _run(command_runner, ["gh", "pr", "diff", *pr_args], timeout_seconds, "gh-pr-diff")
            (output / "diff.patch").write_bytes(diff)
            (output / "diffstat.txt").write_bytes(
                _derived_diff_output(
                    command_runner,
                    ["git", "apply", "--stat"],
                    timeout_seconds,
                    "diff-stat",
                    diff,
                )
            )
            (output / "numstat.txt").write_bytes(
                _derived_diff_output(
                    command_runner,
                    ["git", "apply", "--numstat"],
                    timeout_seconds,
                    "diff-numstat",
                    diff,
                )
            )
        return 0
    except CollectionError as error:
        # Prior-attempt evidence was cleared at entry; retain this attempt for recovery and diagnosis.
        if error.diagnostics is not None:
            _write_json(output / "command-failure.json", error.diagnostics)
        (output / "pr-error.txt").write_text(f"{error}\n", encoding="utf-8")
        if isinstance(error, _RemediationCheckoutStopped):
            print(json.dumps({"status": error.receipt_status, "pr_url": returned_target.url}))
        return 2


def integration_target(
    output: Path, target: str, timeout: int, *, refresh: bool, run: RunCommand = DEFAULT_RUN_COMMAND
) -> dict[str, Any]:
    """Observe the bound base branch and optionally adopt its fast-forward before remediation starts integrating."""
    requested = _parse_pr_target(target)
    if not requested or not requested.owner or output.is_symlink():
        raise CollectionError("integration-target-requires-canonical-pr")

    def receipt(name: str) -> bytes:
        """Read bounded regular evidence from the retained PR directory."""
        path = output / name
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_OUTPUT_BYTES:
            raise CollectionError(f"integration-target-receipt-invalid:{name}")
        return path.read_bytes()

    pr = _json(receipt("pr.json"), "pr")
    routing = _json(receipt("pr-routing.json"), "pr-routing")
    path = output / "target-branch.json"
    prior = receipt(path.name)
    captured = _json(prior, "target-branch")
    base, previous = routing.get("base_ref"), captured.get("remote_ref")
    expected = pr.get("baseRefOid")
    if (
        not isinstance(pr.get("url"), str)
        or requested.url.casefold() != pr["url"].casefold()
        or routing.get("pr_url") != pr["url"]
        or (pr.get("number"), routing.get("pr_number")) != (requested.number, requested.number)
        or routing.get("checkout_mode") != "remediate"
        or not isinstance(base, str)
        or not base
        or base != pr.get("baseRefName")
        or base != captured.get("base_ref")
        or not isinstance(expected, str)
        or not GIT_OBJECT_ID_PATTERN.fullmatch(expected)
        or expected != routing.get("base_oid")
        or expected != captured.get("expected_base_oid")
        or not isinstance(previous, str)
        or not GIT_OBJECT_ID_PATTERN.fullmatch(previous)
        or previous != captured.get("local_head")
        or captured.get("status") != "fetched"
        or captured.get("expected_base_is_ancestor") is not True
    ):
        raise CollectionError("integration-target-receipt-mismatch")
    ref = f"refs/heads/{base}"
    _run(run, ["git", "check-ref-format", ref], timeout, "integration-target-base-ref")
    transport = _verified_base_transport(run, timeout, captured.get("remote_url"), requested.url)
    label = "integration-target-fetch"
    oid = _advertised_oid(run, timeout, transport, ref, label)
    if oid != previous or _git_optional_ref(run, timeout, oid, "integration-target-object") != oid:
        _fetch_exact_ref(run, timeout, transport, ref, label, advertised_oid=oid)
        if not _git_is_ancestor(run, timeout, previous, oid):
            raise CollectionError(f"target-branch-diverged:{oid}:{previous}")
        latest = _advertised_oid(run, timeout, transport, ref, label)
        if latest != oid:
            raise CollectionError(f"integration-target-moved-during-fetch:{oid}:{latest}")
    observation = {
        "status": "unchanged" if previous == oid else "advanced",
        "pr_url": requested.url,
        "base_ref": base,
        "previous_target_oid": previous,
        "target_oid": oid,
    }
    if not refresh or previous == oid:
        return observation
    checkout = _json(receipt("local-checkout.json"), "local-checkout")
    source, common = _checkout_source(run, timeout)
    # Serialize competing refreshes only for the local compare-and-replace, after all network reads.
    with _admission_lock(common):
        # The first merge pins its target, even if the receipt is incomplete or the operation was interrupted.
        merge_head = _run(
            run,
            ["git", "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"],
            timeout,
            "integration-merge-head",
        )
        if (
            os.path.lexists(output / "merge-resolution.json")
            or os.path.lexists(output.parent / "result.json")
            or os.path.lexists(os.fsdecode(merge_head).strip())
        ):
            raise CollectionError(f"integration-target-pinned:{previous}:{oid}")
        if (
            checkout.get("checkout_mode") != "remediate"
            or checkout.get("pr_url") != pr["url"]
            or checkout.get("worktree") != source.as_posix()
            or not checkout.get("local_branch")
            or checkout.get("local_branch")
            != _run(run, ["git", "branch", "--show-current"], timeout, "integration-branch").decode().strip()
            or checkout.get("local_head") != pr.get("headRefOid")
            or checkout.get("local_head") != routing.get("head_oid")
            or routing.get("head_oid") != _git_optional_ref(run, timeout, "HEAD", "integration-head")
        ):
            raise CollectionError("integration-target-checkout-mismatch")
        if prior != receipt(path.name):
            raise CollectionError("integration-target-capture-changed")
        if expected != previous and not _git_is_ancestor(run, timeout, expected, previous):
            raise CollectionError("integration-target-receipt-mismatch")
        archive = output / f"target-branch.{previous}.json"
        with tempfile.TemporaryDirectory(dir=output) as staging:
            staged = Path(staging) / path.name
            if os.path.lexists(archive):
                if receipt(archive.name) != prior:
                    raise CollectionError("integration-target-archive-mismatch")
            else:
                staged.write_bytes(prior)
                staged.replace(archive)
            _write_json(
                staged,
                {
                    **captured,
                    "remote_ref": oid,
                    "local_head": oid,
                    "base_matches_pr_metadata": False,
                    "base_relation": "advanced",
                    "command": f"git fetch --no-tags --refmap= --no-write-fetch-head {transport} {oid}",
                },
            )
            staged.replace(path)
    return observation


def main(argv: list[str] | None = None) -> int:
    """Run the command-line collector."""
    arguments = parse_args(argv)
    if arguments.check_integration_target or arguments.refresh_integration_target:
        try:
            observed = integration_target(
                arguments.out, arguments.target, arguments.timeout_seconds, refresh=arguments.refresh_integration_target
            )
        except CollectionError as error:
            print(str(error), file=sys.stderr)
            return 2
        except (OSError, ValueError):
            print("integration-target-local-state-invalid", file=sys.stderr)
            return 2
        print(json.dumps(observed))
        return 0
    return collect_pr(
        target=arguments.target,
        output=arguments.out,
        checkout=arguments.checkout,
        checkout_mode=arguments.checkout_mode,
        timeout_seconds=arguments.timeout_seconds,
    )


if __name__ == "__main__":
    raise SystemExit(main())
