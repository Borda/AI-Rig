#!/usr/bin/env python3
"""Read GitHub data through one gh-first, credential-opaque transport boundary.

## Purpose

Centralize strict GitHub read-only command validation, safe failure classification, and a final unauthenticated public
REST fallback. A single boundary lets collectors share the same no-mutation and credential-opaque guarantees instead of
implementing separate command filters.

## Scope

Permit audited built-in views, REST GET, and GraphQL queries only; never inspect credentials, call ``gh auth``, or
permit remote mutation. The fallback is restricted to public
``https://api.github.com``
endpoints and is considered
only for classified authentication, network, or rate-limit failures on non-paginated requests.

## Usage

Invoke ``python github_read.py --out <file> -- gh <allowed-read-command>`` or import its validators from a
resource-specific collector. A caller may supply ``--fallback-url`` for a public REST GET, but the primary command
still has to pass read-only validation before execution. The browser-flag check fails closed when a single-dash
argument contains ``w`` before any ``=``; attached short-option values can therefore be rejected too. Use a separate
value argument or the corresponding long option form.

## Used by

PR collection, issue/release/repository research instructions, and GitHub-boundary regression tests use this boundary;
Discussions use an explicit GraphQL query. Resource-specific code receives response bytes and does not need to handle
credentials or transport fallback policy itself.

## Outputs

Write requested response bytes on success or emit a classified, credential-opaque failure with command label and exit
metadata. The CLI writes successful bytes exactly to ``--out``, except Actions job logs: those are UTF-8 text with
ANSI formatting removed, CRLF normalized, and remaining terminal controls escaped. A job-log GET rejected by gh's
escape-sequence guard retries once with its output compatibility flag, always through captured streams. On failure it
emits the stable code followed by
available safe JSON diagnostics, including ``unknown-json-field`` for unsupported gh JSON fields and a reason for
organization policies forbidding classic personal access tokens. It never includes tokens or raw command output.
Neither an unknown field nor a policy refusal can activate public fallback.

## Failure

Unsafe argv, mutation-like input, browser flag, auth/network/rate-limit error, private fallback request, or malformed
public URL fails closed. Read-command failures are surfaced as ``GitHubReadError`` classifications, and the CLI returns
``2`` so collectors can record terminal evidence rather than treating an unsafe request as an empty response.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import ssl
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, wait
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from typing import Any, BinaryIO
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlparse
from urllib.request import Request, urlopen

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from _path_executable import kill_tree, program_command

#: Largest response body or command output, in bytes, accepted from a GitHub read.
MAX_OUTPUT_BYTES = 16 * 1024 * 1024
#: Only host the unauthenticated public-HTTPS fallback is allowed to contact.
PUBLIC_GITHUB_API_HOST = "api.github.com"
#: `gh` subcommands whose `view` action is a read-only resource lookup and therefore allowed.
VIEW_RESOURCE_COMMANDS = frozenset({"gist", "issue", "pr", "project", "release", "repo", "ruleset", "run", "workflow"})
#: Job logs are text; workflow-run log endpoints instead return binary ZIP archives.
JOB_LOG_ENDPOINT = re.compile(r"/repos/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/actions/jobs/[1-9][0-9]*/logs")
# An unquoted field name can itself contain words used by transport classifiers.
UNKNOWN_JSON_FIELD = re.compile(rb"^Unknown JSON field:[ \t]*[^ \t\r\n]", re.IGNORECASE | re.MULTILINE)
# Git pads each fetch status column independently according to the displayed refs.
NON_FAST_FORWARD_LINE = r"^[ \t]*! \[rejected\][ \t]+\S+[ \t]+->[ \t]+(\S+)[ \t]+\(non-fast-forward\)\r?$"
# Keep the native destination distinct from other branch names, worktree paths and lock diagnostics.
BRANCH_EXISTS_LINE = r"^fatal: a branch named '(\S+)' already exists\r?$"
BRANCH_IN_WORKTREE_LINE = r"^fatal: '(\S+)' is already (?:checked out at|used by worktree at) '[^\n]+'\r?$"
REF_LOCK_LINE = r"^(?:fatal|error): cannot lock ref '([^:\n]+)':"
CHECKOUT_REF_ERRORS = {
    "local-branch-exists": BRANCH_EXISTS_LINE,
    "local-branch-in-other-worktree": BRANCH_IN_WORKTREE_LINE,
    "local-fetch-non-fast-forward": NON_FAST_FORWARD_LINE,
    "local-ref-lock-failed": REF_LOCK_LINE,
}
#: Lowercase URL query keys that signal credentials; a URL carrying one is ineligible for the public fallback.
SENSITIVE_QUERY_KEYS = frozenset({"access_token", "auth", "authorization", "client_secret", "password", "token"})
#: Well-known system CA bundle locations searched for TLS verification, in priority order.
SYSTEM_CA_FILE_CANDIDATES = (
    Path("/etc/ssl/cert.pem"),
    Path("/etc/ssl/certs/ca-certificates.crt"),
    Path("/etc/pki/tls/certs/ca-bundle.crt"),
)
RunCommand = Callable[..., subprocess.CompletedProcess[bytes]]
OpenUrl = Callable[..., Any]
FallbackUrl = str | Callable[[], str | None]
#: Default subprocess runner for `gh` calls; a caller passing exactly this object gets the dedicated gh runner.
DEFAULT_RUN_COMMAND = subprocess.run


class GitHubReadError(RuntimeError):
    """Carry a stable credential-opaque GitHub read failure."""

    def __init__(self, code: str, *, diagnostics: dict[str, object] | None = None) -> None:
        """Initialize a failure with safe classifier metadata only."""
        super().__init__(code)
        self.diagnostics = diagnostics


def _has_forbidden_view_flag(arguments: list[str]) -> bool:
    """Return whether a nominal view command would open a browser instead of reading data."""
    return any(
        argument == "--web"
        or argument.startswith("--web=")
        or (argument.startswith("-") and not argument.startswith("--") and "w" in argument.partition("=")[0])
        for argument in arguments
    )


#: A word gh reads as a URL: an ``http(s)`` scheme, or anything holding ``://``.
_URL_WORD = re.compile(r"^https?:|://", re.IGNORECASE)
#: The one host a URL or repository in a read may name.
_GITHUB_URL = re.compile(r"^https?://github\.com(?:/|$)", re.IGNORECASE)
_GITHUB_REPOSITORY = re.compile(r"^github\.com/[^/]+/[^/]+$", re.IGNORECASE)
#: A repository value naming its host: any ``scheme:`` URL, ``git@...``, or ``HOST/OWNER/REPO``.
_REPOSITORY_WITH_HOST = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:|^git@|/[^/]*/")


def _foreign_repository(value: str) -> bool:
    """Return whether a repository value names a host other than ``github.com``.

    ``OWNER/REPO`` and bare numbers or branch names carry no host; a scheme, ``git@``, or three ``/``-separated parts
    name one, and only ``github.com`` itself is accepted.

    Examples:
        >>> _foreign_repository("https://example.com/o/r"), _foreign_repository("example.com/o/r")
        (True, True)
        >>> _foreign_repository("git@example.com:o/r"), _foreign_repository("github.com/o/r/extra")
        (True, True)
        >>> _foreign_repository("https://github.com/o/r"), _foreign_repository("github.com/o/r")
        (False, False)
        >>> _foreign_repository("o/r"), _foreign_repository("17")
        (False, False)
    """
    return (
        _REPOSITORY_WITH_HOST.search(value) is not None
        and _GITHUB_URL.match(value) is None
        and _GITHUB_REPOSITORY.match(value) is None
    )


def _foreign_url(word: str) -> bool:
    """Return whether a URL-shaped word points at a host other than ``github.com``.

    Examples:
        >>> _foreign_url("https://example.com/o/r/pull/1"), _foreign_url("https://github.com/o/r/pull/1")
        (True, False)
        >>> _foreign_url("17"), _foreign_url("feature/a/b")
        (False, False)
    """
    return _URL_WORD.search(word) is not None and _GITHUB_URL.match(word) is None


def _repo_option_value(arguments: list[str], index: int) -> str | None:
    """Return the repository value a ``--repo``/``-R`` argument at ``index`` carries, or ``None`` for any other
    argument.

    Examples:
        >>> _repo_option_value(["--repo", "o/r"], 0), _repo_option_value(["--repo=o/r"], 0)
        ('o/r', 'o/r')
        >>> _repo_option_value(["-R", "o/r"], 0), _repo_option_value(["-Ro/r"], 0)
        ('o/r', 'o/r')
        >>> _repo_option_value(["-cR", "o/r"], 0)
        'o/r'
        >>> _repo_option_value(["--json", "title"], 0) is None
        True
    """
    argument = arguments[index]
    following = arguments[index + 1] if index + 1 < len(arguments) else ""
    if argument == "--repo":
        return following
    if argument.startswith("--repo="):
        return argument.partition("=")[2]
    if argument.startswith("-") and not argument.startswith("--"):
        _, marker, rest = argument[1:].partition("R")
        if marker:
            return rest.removeprefix("=") or following
    return None


def _names_foreign_host(arguments: list[str], *, repository_command: bool = False) -> bool:
    """Return whether a read command's repository option or URL word points away from ``github.com``.

    A ``gh repo view`` positional is a repository value, so every word of it is held to the repository rule; for the
    other resources only a URL-shaped word is, since a branch name may hold slashes.

    Examples:
        >>> _names_foreign_host(["-R", "git@example.com:o/r"]), _names_foreign_host(["https://example.com/o/r/pull/1"])
        (True, True)
        >>> _names_foreign_host(["example.com/o/r"]), _names_foreign_host(["example.com/o/r"], repository_command=True)
        (False, True)
    """
    for index, argument in enumerate(arguments):
        value = _repo_option_value(arguments, index)
        if value is not None and _foreign_repository(value):
            return True
        if _foreign_url(argument) or (repository_command and _foreign_repository(argument)):
            return True
    return False


def _is_read_only_graphql_query(arguments: list[str]) -> bool:
    """Return whether GraphQL arguments contain one explicit query and no mutation payload."""
    fields: dict[str, str] = {}
    index = 0
    while index < len(arguments):
        field_flag = arguments[index]
        if field_flag not in {"-f", "-F"} or index + 1 >= len(arguments):
            return False
        key, separator, value = arguments[index + 1].partition("=")
        if not separator or not key or key in fields or (field_flag == "-F" and value.startswith("@")):
            return False
        fields[key] = value
        index += 2
    query = fields.get("query", "").lstrip()
    return query.startswith("query") and "mutation" not in query.casefold()


def _is_read_only_rest_api(arguments: list[str]) -> bool:
    """Return whether REST API argv can only issue an HTTP GET request."""
    if not arguments or not arguments[0].startswith("/"):
        return False
    explicit_get = False
    has_fields = False
    index = 1
    while index < len(arguments):
        argument = arguments[index]
        if argument in {"--paginate", "--slurp", "--include"}:
            index += 1
            continue
        if argument == "--allow-escape-sequences" and JOB_LOG_ENDPOINT.fullmatch(arguments[0]):
            index += 1
            continue
        if argument in {"--method", "-X"}:
            if index + 1 >= len(arguments) or arguments[index + 1].upper() != "GET":
                return False
            explicit_get = True
            index += 2
            continue
        if argument in {"--cache", "--hostname"}:
            # A caller verifying a github.com identity can override gh's cwd- or GH_HOST-derived host.
            if index + 1 >= len(arguments) or (argument == "--hostname" and arguments[index + 1] != "github.com"):
                return False
            index += 2
            continue
        if argument in {"-f", "-F"}:
            field = arguments[index + 1] if index + 1 < len(arguments) else ""
            _, separator, value = field.partition("=")
            if not separator or (argument == "-F" and value.startswith("@")):
                return False
            has_fields = True
            index += 2
            continue
        return False
    return explicit_get or not has_fields


def is_read_only_gh_command(argv: list[str]) -> bool:
    """Return whether argv is an allowlisted GitHub read or local PR checkout command."""
    if len(argv) < 3 or argv[0] != "gh":
        return False
    if argv[1] in VIEW_RESOURCE_COMMANDS and argv[2] == "view":
        return not _has_forbidden_view_flag(argv[3:]) and not _names_foreign_host(
            argv[3:], repository_command=argv[1] == "repo"
        )
    if argv[:3] == ["gh", "pr", "diff"]:
        return len(argv) <= 4 and (len(argv) == 3 or not argv[3].startswith("-")) and not _names_foreign_host(argv[3:])
    if argv[:3] == ["gh", "pr", "checkout"]:
        return len(argv) == 4 and not argv[3].startswith("-") and not _names_foreign_host(argv[3:])
    if argv[:3] != ["gh", "api", "graphql"]:
        return _is_read_only_rest_api(argv[2:]) if argv[:2] == ["gh", "api"] else False
    return _is_read_only_graphql_query(argv[3:])


def require_read_only_gh_command(argv: list[str], label: str) -> None:
    """Reject every GitHub CLI command outside the read-only allowlist."""
    if is_read_only_gh_command(argv):
        return
    raise GitHubReadError(
        f"unsafe-gh-command:{label}",
        diagnostics={"failure_class": "unsafe-gh-command", "label": label},
    )


def _diagnostic_message_text(stderr: bytes) -> str:
    """Exclude Git object payloads from diagnostic category matching."""
    text = stderr.decode("utf-8", errors="replace").casefold()
    messages: list[str] = []
    in_file_list = False
    for line in text.splitlines():
        # Complete Git messages delimit payloads even when names contain apostrophes.
        if re.fullmatch(BRANCH_EXISTS_LINE, line) or re.fullmatch(BRANCH_IN_WORKTREE_LINE, line):
            in_file_list = False
            continue
        # Git prints overwrite paths as tab-indented data after these exact headers.
        if in_file_list and line.startswith("\t"):
            continue
        in_file_list = bool(
            re.fullmatch(
                r"error: (?:your local changes to the following files|the following untracked working tree files) "
                r"would be overwritten by (?:checkout|merge):",
                line,
            )
        )
        if re.fullmatch(NON_FAST_FORWARD_LINE, line):
            continue
        # A valid ref cannot contain a colon; retain the suffix explaining lock failure.
        line = re.sub(REF_LOCK_LINE, "", line, count=1)
        messages.append(re.sub(r"'[^'\n]*'|\"[^\"\n]*\"", "", line))
    return "\n".join(messages)


def github_failure_class(stderr: bytes) -> str:
    """Classify a GitHub CLI failure without persisting its output."""
    if UNKNOWN_JSON_FIELD.search(stderr):
        return "github-command-failed"
    text = _diagnostic_message_text(stderr)
    # An explicit policy refusal outranks words in the organization name, such as "tls".
    if "forbids access via a personal access token (classic)" in text:
        return "github-permission"
    # Git's HTTPS transport reports status codes in a different form after its quoted URL has been removed.
    git_http = re.search(r"^fatal: unable to access : the requested url returned error: (401|403)$", text, re.MULTILINE)
    if git_http:
        return "github-auth" if git_http[1] == "401" else "github-permission"
    if re.search(r"^remote: http basic: access denied\b", text, re.MULTILINE):
        return "github-auth"
    if "graphql:" in text and "could not resolve to a " in text:
        return "github-not-found"
    return _common_failure_class(text)


def _common_failure_class(text: str) -> str:
    """Classify transport and authorization messages using sanitized diagnostic text."""
    if any(
        token in text
        for token in (
            "could not resolve host",
            "dial tcp",
            "error connecting",
            "name resolution",
            "network is unreachable",
            "no such host",
            "connection refused",
            "connection reset",
            "deadline exceeded",
            "i/o timeout",
            "failed to connect",
            "client.timeout exceeded",
            "tls",
        )
    ):
        return "github-network"
    if "rate limit" in text or "http 429" in text:
        return "github-rate-limit"
    if any(
        token in text
        for token in (
            "bad credentials",
            "invalid token",
            "not logged",
            "authentication failed",
            "authentication required",
            "requires authentication",
            "gh auth login",
            "http 401",
            "token has expired",
            "oauth token has expired",
        )
    ):
        return "github-auth"
    if any(token in text for token in ("not found", "http 404")):
        return "github-not-found"
    if any(token in text for token in ("resource not accessible", "permission", "http 403")):
        return "github-permission"
    return "github-command-failed"


def _network_failure_reason(stderr: bytes) -> str:
    """Refine a network failure using only sanitized diagnostic text."""
    text = _diagnostic_message_text(stderr)
    if any(token in text for token in ("could not resolve host", "name resolution", "no such host")):
        return "dns"
    if "connection refused" in text:
        return "connection-refused"
    if "connection reset" in text:
        return "connection-reset"
    if any(token in text for token in ("deadline exceeded", "i/o timeout", "client.timeout exceeded")):
        return "timeout"
    return "tls" if "tls" in text else "network"


def github_failure_reason(stderr: bytes, failure_class: str) -> str:
    """Return a safe actionable subtype without retaining GitHub CLI stderr."""
    if UNKNOWN_JSON_FIELD.search(stderr):
        return "unknown-json-field"
    if failure_class == "github-network":
        return _network_failure_reason(stderr)
    if failure_class == "github-rate-limit":
        return "rate-limit"
    if failure_class == "github-auth":
        return "auth"
    if failure_class == "github-permission":
        if "forbids access via a personal access token (classic)" in _diagnostic_message_text(stderr):
            return "classic-token-forbidden"
        return "permission"
    if failure_class == "github-not-found":
        return "not-found"
    return _command_failure_reason(stderr) if failure_class == "github-command-failed" else "unclassified"


def _command_failure_reason(stderr: bytes) -> str:
    """Match CLI escape refusal or Git's local diagnostic grammar without retaining subjects."""
    text = stderr.decode("utf-8", errors="replace").casefold()
    if "the response contains terminal escape sequences" in text:
        return "terminal-escape-sequences-refused"
    local_reasons = {
        "local-changes-overwritten": (
            r"^error: your local changes to the following files would be overwritten by (?:checkout|merge):$"
        ),
        "local-untracked-files-overwritten": (
            r"^error: the following untracked working tree files would be overwritten by (?:checkout|merge):$"
        ),
        "local-fast-forward-unavailable": r"^fatal: not possible to fast-forward, aborting\.$",
        **CHECKOUT_REF_ERRORS,
    }
    for reason, pattern in local_reasons.items():
        if re.search(pattern, text, flags=re.MULTILINE):
            return reason
    return "unclassified"


def _checkout_error_branch(stderr: bytes, candidates: tuple[str, ...]) -> str:
    """Identify the one candidate all named native errors implicate without retaining unrelated subjects or paths."""
    mentioned: set[str] = set()
    text = stderr.decode("utf-8", errors="replace")
    for reason, pattern in CHECKOUT_REF_ERRORS.items():
        for match in re.finditer(pattern, text, flags=re.MULTILINE | re.IGNORECASE):
            subject = match[1]
            if reason == "local-ref-lock-failed" and not subject.startswith("refs/heads/"):
                return ""  # An unrelated namespace, including remote-tracking refs, cannot identify a local branch.
            if reason in {"local-ref-lock-failed", "local-fetch-non-fast-forward"}:
                subject = subject.removeprefix("refs/heads/")
            mentioned.add(subject)
    return next((name for name in candidates if mentioned == {name}), "")


def _safe_job_log(payload: bytes) -> bytes:
    """Make captured UTF-8 job logs readable without emitting terminal control sequences."""
    text = payload.decode("utf-8", errors="replace").replace("\r\n", "\n")
    # Strip complete CSI and OSC sequences, including hyperlinks and clipboard commands. Escape everything
    # else non-printable so malformed or unsupported sequences cannot regain terminal effects on display.
    text = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))", "", text)
    safe = "".join(char if char in "\n\t" or char.isprintable() else f"\\u{ord(char):04x}" for char in text)
    encoded = safe.encode("utf-8")
    if len(encoded) > MAX_OUTPUT_BYTES:
        raise GitHubReadError("command-output-oversized")
    return encoded


def _read_command_output(stream: BinaryIO, limit: int | None, oversized: Event, stopped: Event) -> bytes:
    """Collect a bounded stream, killing the producer before retaining excess bytes."""
    captured = bytearray()
    while not stopped.is_set():
        chunk = stream.read(65536)
        if not chunk:
            break
        if limit is not None and len(captured) + len(chunk) > limit:
            oversized.set()
            return bytes(captured)
        captured.extend(chunk)
    return bytes(captured)


def _send_command_input(stream: BinaryIO, payload: bytes, stopped: Event) -> None:
    """Close the child's input after sending the patch, tolerating an already-exited consumer."""
    try:
        offset = 0
        while offset < len(payload) and not stopped.is_set():
            offset += stream.write(payload[offset:])
    except BrokenPipeError:
        pass
    except OSError as error:
        # Windows can report an exited consumer as EINVAL, matching subprocess's stdin writer.
        if error.errno != errno.EINVAL:
            raise
    try:
        stream.close()
    except BrokenPipeError:
        pass
    except OSError as error:
        if error.errno != errno.EINVAL:
            raise


def _start_command_io(operation: Callable[..., Any], *args: Any) -> Future[Any]:
    """Retain worker results without an executor's unbounded shutdown join."""
    result: Future[Any] = Future()

    def run_io() -> None:
        """Relay stream errors to the waiting command owner."""
        try:
            result.set_result(operation(*args))
        except Exception as error:
            result.set_exception(error)

    Thread(target=run_io, daemon=True).start()
    return result


def run_bounded_command(
    argv: list[str],
    *,
    timeout: float,
    max_output_bytes: int,
    input_bytes: bytes | None = None,
    env: dict[str, str] | None = None,
    unbounded_stdout: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    """Drain both child streams concurrently and stop the child as soon as a stream exceeds its bound.

    Complete local preservation inventories may opt out of the stdout bound; stderr is always bounded. Input is sent
    concurrently with output reads so a patch consumer cannot deadlock on full pipes. One deadline covers the process
    and inherited output handles. On Windows, failed commands hand pipe closing to daemon workers so the caller never
    waits for a blocked reader's descriptor lock while a descendant retains inherited handles.
    """
    oversized = Event()
    stopped = Event()
    deadline = monotonic() + timeout
    # launch-ok: enforce live stream caps before buffering, with kill_tree on error.
    process = subprocess.Popen(  # noqa: S603 - validated argv, no shell
        program_command(argv[0], argv[1:]),
        start_new_session=os.name != "nt",
        stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        shell=False,
        env=env,
    )
    try:
        stdout = _start_command_io(
            _read_command_output,
            process.stdout,
            None if unbounded_stdout else max_output_bytes,
            oversized,
            stopped,
        )
        stderr = _start_command_io(_read_command_output, process.stderr, max_output_bytes, oversized, stopped)
        pending = {stdout, stderr}
        if input_bytes is not None:
            pending.add(_start_command_io(_send_command_input, process.stdin, input_bytes, stopped))
        try:
            while pending:
                # launch-ok: futures for capped pipe readers share the process deadline.
                done, pending = wait(pending, timeout=max(0, deadline - monotonic()), return_when=FIRST_COMPLETED)
                if not done:
                    raise subprocess.TimeoutExpired(argv, timeout)
                if oversized.is_set():
                    raise GitHubReadError("command-output-oversized")
                for result in done:
                    result.result()
            # launch-ok: kill_tree on deadline expiry below.
            process.wait(timeout=max(0, deadline - monotonic()))
            return subprocess.CompletedProcess(argv, process.returncode, stdout.result(), stderr.result())
        except BaseException:
            stopped.set()
            if sys.platform == "win32":
                # Windows close can wait for a blocked read or write.
                # Detach first so only daemon workers wait for descendants to release their inherited handles.
                for name in ("stdout", "stderr", "stdin"):
                    stream = getattr(process, name)
                    if stream is not None:
                        setattr(process, name, None)
                        _start_command_io(stream.close)
            kill_tree(process)
            raise
    finally:
        stopped.set()
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()


def _run_default_gh_command(argv: list[str], timeout: int) -> subprocess.CompletedProcess[bytes]:
    """Run the production GitHub CLI path with live output limits."""
    return run_bounded_command(argv, timeout=timeout, max_output_bytes=MAX_OUTPUT_BYTES)


def run_gh_read(
    run: RunCommand, argv: list[str], *, timeout: int, label: str, checkout_branches: tuple[str, ...] = ()
) -> bytes:
    """Run one validated GitHub CLI read without exposing credential diagnostics."""
    # Only the collector may request a fresh linked branch. Keep the general CLI allowlist unchanged.
    if not (
        label == "occupied-pr-checkout"
        and len(argv) == 6
        and argv[:3] == ["gh", "pr", "checkout"]
        and re.fullmatch(r"https://github[.]com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*", argv[3])
        and argv[4] == "--branch"
        and re.fullmatch(rf"codex-remediate-{argv[3].split('/')[-1]}-[0-9a-f]{{32}}", argv[5])
    ):
        require_read_only_gh_command(argv, label)
    try:
        completed = (
            _run_default_gh_command(argv, timeout)
            if run is DEFAULT_RUN_COMMAND
            else run(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                shell=False,
                timeout=timeout,
            )
        )
    except subprocess.TimeoutExpired as error:
        raise GitHubReadError(
            f"command-timeout:{label}",
            diagnostics={"failure_class": "command-timeout", "failure_reason": "timeout", "label": label},
        ) from error
    except OSError as error:
        raise GitHubReadError(
            f"command-unavailable:{label}",
            diagnostics={"failure_class": "command-unavailable", "failure_reason": "unavailable", "label": label},
        ) from error
    except GitHubReadError as error:
        if str(error) == "command-output-oversized":
            raise GitHubReadError(f"command-output-oversized:{label}") from error
        raise
    if len(completed.stdout) > MAX_OUTPUT_BYTES or len(completed.stderr) > MAX_OUTPUT_BYTES:
        raise GitHubReadError(f"command-output-oversized:{label}")
    job_log = argv[:2] == ["gh", "api"] and JOB_LOG_ENDPOINT.fullmatch(argv[2]) is not None
    if completed.returncode != 0:
        failure_class = github_failure_class(completed.stderr)
        failure_reason = github_failure_reason(completed.stderr, failure_class)
        if job_log and failure_reason == "terminal-escape-sequences-refused" and "--allow-escape-sequences" not in argv:
            return run_gh_read(run, [*argv, "--allow-escape-sequences"], timeout=timeout, label=label)
        diagnostics: dict[str, object] = {
            "exit_code": completed.returncode,
            "failure_class": failure_class,
            "failure_reason": failure_reason,
            "label": label,
        }
        if checkout_branches and failure_reason in CHECKOUT_REF_ERRORS:
            diagnostics["checkout_branch"] = _checkout_error_branch(completed.stderr, checkout_branches)
        raise GitHubReadError(f"{failure_class}:{label}", diagnostics=diagnostics)
    if job_log:
        try:
            return _safe_job_log(completed.stdout)
        except GitHubReadError as error:
            raise GitHubReadError(f"command-output-oversized:{label}") from error
    return completed.stdout


def _is_public_github_api_url(url: str) -> bool:
    """Return whether url is a safe unauthenticated GitHub REST endpoint."""
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname == PUBLIC_GITHUB_API_HOST
        and port is None
        and not parsed.username
        and not parsed.password
        and not parsed.fragment
        and parsed.path.startswith("/repos/")
        and not any(
            key.casefold() in SENSITIVE_QUERY_KEYS for key, _ in parse_qsl(parsed.query, keep_blank_values=True)
        )
    )


def _public_github_ssl_context() -> ssl.SSLContext:
    """Build an HTTPS context that recovers an omitted system CA bundle."""
    context = ssl.create_default_context()
    if (
        context.cert_store_stats().get("x509_ca", 0)
        or os.environ.get("SSL_CERT_FILE")
        or os.environ.get("SSL_CERT_DIR")
    ):
        return context
    # Python framework installs may omit their OpenSSL CA symlink even when the OS bundle exists.
    for ca_file in SYSTEM_CA_FILE_CANDIDATES:
        if ca_file.is_file():
            context.load_verify_locations(cafile=str(ca_file))
            break
    return context


def public_github_get(url: str, *, timeout: int, label: str, open_url: OpenUrl = urlopen) -> bytes:
    """Read one public GitHub REST resource through unauthenticated HTTPS GET."""
    if not _is_public_github_api_url(url):
        raise GitHubReadError(f"unsafe-github-fallback-url:{label}")
    request = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "codex-rig-read"})  # noqa: S310 - URL validated as public GitHub API HTTPS above
    try:
        with open_url(request, timeout=timeout, context=_public_github_ssl_context()) as response:
            payload = response.read(MAX_OUTPUT_BYTES + 1)
    except HTTPError as error:
        if error.code == 404:
            failure_class = "github-not-found"
        elif error.code == 403:
            failure_class = "github-permission"
        elif error.code == 429:
            failure_class = "github-rate-limit"
        else:
            failure_class = "github-http-failed"
        raise GitHubReadError(f"{failure_class}:{label}") from error
    except URLError as error:
        raise GitHubReadError(f"github-network:{label}") from error
    except OSError as error:
        raise GitHubReadError(f"github-network:{label}") from error
    if len(payload) > MAX_OUTPUT_BYTES:
        raise GitHubReadError(f"command-output-oversized:{label}")
    return payload


def _may_use_public_fallback(error: GitHubReadError) -> bool:
    """Return whether gh is unavailable to obtain public data through its primary route."""
    return str(error).split(":", maxsplit=1)[0] in {
        "command-timeout",
        "github-auth",
        "github-network",
        "github-rate-limit",
    }


def read_with_fallback(
    run: RunCommand,
    argv: list[str],
    *,
    timeout: int,
    label: str,
    fallback_url: FallbackUrl | None = None,
    open_url: OpenUrl = urlopen,
) -> tuple[bytes, str]:
    """Prefer authenticated gh and use public fallback only when a single response can satisfy the read."""
    try:
        return run_gh_read(run, argv, timeout=timeout, label=label), "gh"
    except GitHubReadError as error:
        # The public transport makes one GET and cannot recover a failed all-pages read.
        if "--paginate" in argv or not _may_use_public_fallback(error):
            raise
        resolved_fallback_url = fallback_url() if callable(fallback_url) else fallback_url
        if resolved_fallback_url is None:
            raise
        try:
            return (
                public_github_get(resolved_fallback_url, timeout=timeout, label=label, open_url=open_url),
                "public-https-fallback",
            )
        except GitHubReadError as fallback_error:
            # Keep the classified CLI reason without masking a different fallback outcome.
            if str(fallback_error) == str(error) and error.diagnostics:
                raise error from fallback_error
            raise


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse one generic GitHub read command and optional public fallback URL."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="File receiving successful response bytes")
    parser.add_argument("--fallback-url", help="Optional public https://api.github.com/repos/... GET endpoint")
    parser.add_argument("--timeout-seconds", default=60, type=int, help="Per-transport timeout")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="Read-only gh argv, after --")
    arguments = parser.parse_args(argv)
    if arguments.timeout_seconds < 1:
        parser.error("--timeout-seconds must be positive")
    if arguments.command[:1] == ["--"]:
        arguments.command = arguments.command[1:]
    if not arguments.command:
        parser.error("a gh command after -- is required")
    return arguments


def main(argv: list[str] | None = None) -> int:
    """Write one safe GitHub read response and report only stable failure codes."""
    arguments = parse_args(argv)
    try:
        payload, _transport = read_with_fallback(
            subprocess.run,
            arguments.command,
            timeout=arguments.timeout_seconds,
            label="github-read",
            fallback_url=arguments.fallback_url,
        )
    except GitHubReadError as error:
        print(error, file=sys.stderr)
        if error.diagnostics:
            print(json.dumps(error.diagnostics, sort_keys=True), file=sys.stderr)
        return 2
    arguments.out.parent.mkdir(parents=True, exist_ok=True)
    arguments.out.write_bytes(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
