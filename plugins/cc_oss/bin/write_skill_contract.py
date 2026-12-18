#!/usr/bin/env python
"""Manage the compaction contract that the PreCompact hook appends verbatim.

Purpose: Keep the current compaction checkpoint readable from the session's checkout.
Scope: Only the skeleton is shared. `preserve` and `next` stay bespoke per boundary by design
(compaction.md §Verbatim-file principle) — this script parameterises the mkdir + write
around them, never the prose itself.

Argparse is deliberately not used: `preserve` and `next` routinely begin with a dash or
carry flag-like text, which argparse would read as options. `-h`/`--help` is handled
explicitly instead, so the bin/ help contract still holds.

Usage: python write_skill_contract.py [KEEP] <skill> <phase> <run-dir> <preserve> <next>
       python write_skill_contract.py [KEEP] <skill> <phase> <run-dir> <preserve> <next> <label> <items>
       python write_skill_contract.py --has-owned <skill> <run-dir>
       The ownership probe reads the current checkpoint without modifying it.
       python write_skill_contract.py --clear-if-owned <skill> <run-dir>
       Clear a matching checkpoint outside review snapshots.
       python write_skill_contract.py --clear
       End-of-skill clear, for any skill and run: remove the checkpoint and its owner stamp, in place of
       `rm -f .temp/state/skill-contract.md`. Kept, exit 0, when the stamp names another session or the
       working directory is in a review snapshot; an unstamped checkpoint is removed, as `rm -f` did. A
       `.temp/state` resolving outside the project's .temp/ or .reports/ exits 1 untouched.
       An unreadable, invalid or mismatched stamp keeps the checkpoint and exits 1 on --clear,
       --clear-if-owned and --preserve-other-owner.
       `--clear-owned` is a different, retired option and does nothing.
       python write_skill_contract.py --in-snapshot <path>
       The location probe returns success when the current directory is within the snapshot.
       Prefix a write with --preserve-other-owner to keep another session's digest-bound checkpoint intact.
       KEEP is `--keep-sentinel <name>` or `--keep-file <path>`, never both.
       Either form may end with -- calls_ahead=<N> drop=<text> interactive=false
  Metadata keys are optional, unique, and accepted only after a literal `--`; N is a non-negative integer.
  KEEP is accepted only as the leading option pair, so a `preserve` or `next` value that happens to look
  like a flag is never taken for one. Either option reads the first line of one keep file and, when that
  line is non-empty, appends `; user-keep: <line>` to `preserve` — the same text callers used to assemble in bash with
  `IFS= read -r _KEEP < …; [ -n "$_KEEP" ] && _PRESERVE="$_PRESERVE; user-keep: $_KEEP"`. A missing
  or unreadable file appends nothing, matching the `|| _KEEP=""` default of that idiom.
  `--keep-sentinel <name>` names the flat session sentinel `${TMPDIR}/<name>-${CSID}` (TMPDIR falls back
  to the platform temp dir, CSID to CLAUDE_CODE_SESSION_ID, then "shared"); `<name>` is a bare file-name
  stem (letters, digits, `.`, `_`, `-`), never a path.
  `--keep-file <path>` names a keep-items sentinel inside a per-session state
  directory (`${TMPDIR}/<skill>-state-${CSID}/keep-items`) a flat name cannot address; the caller's
  shell expands the path, a relative one resolves against the working directory.
  Callers keep their own sentinel reads: the `${_OUT}`-style values must expand in the
  caller's shell, while `<REFINE_ITER>`-style placeholders are literal fill-in tokens the
  orchestrator substitutes as prose. Both survive as-is through a double-quoted argument.
  The 7-argument form appends one labelled list — `<items>` is a newline-separated blob,
  each line indented under `- <label>:`. It carries the ledgers a `next:` string refers to
  ("skip any candidate marked refuted/ruled-out above"); without it, a post-compaction
  resume is told to consult a list that was never written, and re-probes what it ruled out.
  An empty `<items>` omits the block, so a caller need not branch.
  Every other positional value must be a single line: a line break inside `preserve` or `next` could
  forge a top-level `- next:` / `- run-dir:` line in the owner-stamped contract, so it exits 2.
Outputs: The contract and owner stamp. A managed review snapshot also records its stamp in Git's private worktree
admin directory for retirement eligibility.
Failure: Exit 1 for an unwritable or unverified contract, or 2 for invalid write arguments.
Used by: Skill boundary fences, compaction hooks and the managed-worktree sweep.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

#: Sibling imports: bin/ is not a package, and ``python -I`` leaves the script directory off the path.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

#: CWD-relative, exactly as the shell original: the contract belongs to the project the
#: skill is running in, which is the caller's working directory, not this script's location.
_CONTRACT = Path(".temp/state/skill-contract.md")
_OWNER = _CONTRACT.with_suffix(".owner")
_REVIEW_CHECKPOINT = "ai-rig-review-checkpoint"

#: Argument synopsis printed for -h or --help: the five-argument form and the seven-argument form with label and items.
_USAGE = (
    "usage: write_skill_contract.py [--preserve-other-owner] [--keep-sentinel <name> | --keep-file <path>]\n"
    "       <skill> <phase> <run-dir> <preserve> <next> [<label> <items>]\n"
    "       Either write form: [-- calls_ahead=<non-negative int> drop=<text> interactive=false]\n"
    "       write_skill_contract.py --has-owned <skill> <run-dir>\n"
    "       write_skill_contract.py --clear-if-owned <skill> <run-dir>\n"
    "       write_skill_contract.py --clear\n"
    "       write_skill_contract.py --in-snapshot <path>"
)

#: Leading option naming the flat session sentinel that holds the user's `--keep` items.
_KEEP_SENTINEL_FLAG = "--keep-sentinel"

#: Leading option naming the session state sentinel that holds the user's `--keep` items.
_KEEP_FILE_FLAG = "--keep-file"
_KEEP_FLAGS = (_KEEP_SENTINEL_FLAG, _KEEP_FILE_FLAG)

#: A sentinel name is a bare file-name stem; anything path-like could read outside the temp dir.
_SENTINEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def _session_id() -> str:
    """Return the session token, refusing path-shaped values before constructing a sentinel."""
    csid = os.environ.get("CSID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or "shared"
    if _SENTINEL_NAME.fullmatch(csid) is None:
        raise ValueError("session token must be a bare file-name stem")
    return csid


def _sentinel_path(name: str) -> Path:
    """Return the session-scoped sentinel file ``${TMPDIR}/<name>-${CSID}``.

    Callers export CSID before invoking this script, so the child process sees the same token the shell used to
    write the sentinel.

    Examples:
        >>> _sentinel_path("fix-keep-items").name.startswith("fix-keep-items-")
        True
    """
    # parse_kaggle_args publishes through write_private_text. The other keep producers still use
    # native os.replace with the raw temp directory, including the state directories for --keep-file.
    if name == "kaggle-keep-items":
        # Imported here: standalone contract installations without the Kaggle producer omit its sibling helper.
        from _sentinel_io import sentinel_dir

        root = sentinel_dir()
    else:
        fallback = tempfile.gettempdir() if os.name == "nt" else "/tmp"  # noqa: S108 - shell default
        root = Path(os.environ.get("TMPDIR") or fallback)
    return root.resolve() / f"{name}-{_session_id()}"


def _keep_file_path(raw: str) -> Path:
    """Confine an explicit keep file to the current session's temporary state sentinel."""
    path = Path(raw)
    suffix = f"-state-{_session_id()}"
    stem = path.parent.name.removesuffix(suffix)
    if (
        path.name != "keep-items"
        or not path.parent.name.endswith(suffix)
        or _SENTINEL_NAME.fullmatch(stem) is None
        or path.resolve() != _sentinel_path(f"{stem}-state") / "keep-items"
    ):
        raise ValueError("--keep-file must name TMPDIR/<skill>-state-<session>/keep-items")
    return path


def _split_keep_option(args: list[str]) -> tuple[list[str], Path | None]:
    """Take a leading ``--keep-sentinel <name>`` or ``--keep-file <path>`` pair off the argument list.

    Only the very first position is inspected: ``<skill>`` never starts with a dash, while
    ``preserve`` and ``next`` legitimately may, so scanning further would misread them. For the same
    reason a second keep option right after the first is an error, never a skill name.

    Examples:
        >>> path = _sentinel_path("example-state") / "keep-items"
        >>> rest, keep_path = _split_keep_option(["--keep-file", str(path), "develop:fix"])
        >>> rest, keep_path.name
        (['develop:fix'], 'keep-items')
        >>> _split_keep_option(["develop:fix", "--keep-file", "x"])
        (['develop:fix', '--keep-file', 'x'], None)
    """
    if not args or args[0] not in _KEEP_FLAGS:
        return args, None
    flag = args[0]
    if len(args) < 2:
        raise ValueError(f"{flag} requires a value")
    if flag == _KEEP_SENTINEL_FLAG:
        if _SENTINEL_NAME.fullmatch(args[1]) is None:
            raise ValueError(f"{flag} requires a bare sentinel name (letters, digits, '.', '_', '-')")
        keep_path = _sentinel_path(args[1])
    else:
        if not args[1]:
            raise ValueError(f"{flag} requires a non-empty path")
        keep_path = _keep_file_path(args[1])
    rest = args[2:]
    if rest and rest[0] in _KEEP_FLAGS:
        raise ValueError(f"{_KEEP_SENTINEL_FLAG} and {_KEEP_FILE_FLAG} are alternatives; pass one")
    return rest, keep_path


def _read_keep_items(path: Path) -> str:
    """Return the first line of the keep file, or an empty string when it is absent.

    Mirrors the shell read-back ``IFS= read -r _KEEP < "<file>" || _KEEP=""``: the first newline-terminated
    line of at most 8192 bytes including its newline, surrounding whitespace kept. A missing, unreadable,
    oversized or newline-less file is no keep items, as there
    (``read`` exits non-zero at end of file without a newline and the idiom's default empties the value);
    ``extract-keep-flag.py`` always writes the trailing newline. Two deliberate differences, both for the
    contract rather than for fidelity:

    - One trailing CR is dropped, so a file written with CRLF line endings on Windows does not carry a stray
      carriage return into the contract.
    - The line is cut at its first ``str.splitlines()`` separator (bare CR, VT, FF, FS, GS, RS, NEL, U+2028,
      U+2029), where ``read -r`` would keep them. ``_multiline_field`` treats each of those as a line break, and
      this value joins ``preserve`` after that check, so an uncut separator could forge a top-level ``- next:``
      line in the owner-stamped contract.
    """
    try:
        # bytes, not read_text: text mode translates a bare CR to a newline and would hide the no-newline case
        if not stat.S_ISREG(path.lstat().st_mode):
            return ""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return ""
            raw = handle.readline(8193)
            if len(raw) > 8192:
                return ""
            text = raw.decode("utf-8", errors="replace")
    except OSError:
        return ""
    line, newline, _ = text.partition("\n")
    if not newline:
        return ""
    lines = line.removesuffix("\r").splitlines()
    return lines[0] if lines else ""


def _multiline_field(fields: dict[str, str]) -> str | None:
    """Name the first field holding a line break, or ``None`` when every field is a single line.

    Any ``str.splitlines()`` separator counts (incl. U+2028, U+0085), as for metadata values: a break inside
    ``preserve`` or ``next`` could forge a top-level ``- next:`` or ``- run-dir:`` line in the owner-stamped,
    authoritative contract.

    Examples:
        >>> _multiline_field({"next": "go\\n- run-dir: /elsewhere"})
        'next'
        >>> _multiline_field({"next": "go", "phase": ""}) is None
        True
    """
    return next((name for name, value in fields.items() if "".join(value.splitlines()) != value), None)


def _parse_metadata(args: list[str]) -> tuple[list[str], str]:
    """Separate positional arguments from a strictly validated optional metadata tail.

    Examples:
        >>> _parse_metadata(["skill", "--", "calls_ahead=0", "drop=notes"])
        (['skill'], '- gate-metadata:\\n    - calls_ahead: 0\\n    - drop: notes\\n')
    """
    if "--" not in args:
        return args, ""
    boundary = args.index("--")
    tail = args[boundary + 1 :]
    if not tail:
        raise ValueError("-- requires metadata")
    metadata: dict[str, str] = {}
    for arg in tail:
        key, separator, value = arg.partition("=")
        if not separator or key not in ("calls_ahead", "drop", "interactive") or key in metadata:
            raise ValueError("unknown or duplicate metadata key")
        if "".join(value.splitlines()) != value:
            # Any str.splitlines() separator (incl. U+2028, U+0085) could forge another metadata line for the gate.
            raise ValueError("metadata values must be single-line")
        if key == "calls_ahead":
            # Six digits bound every real phase estimate and keep the gate's arithmetic and rendering finite.
            if re.fullmatch(r"[0-9]{1,6}", value) is None:
                raise ValueError("calls_ahead must be a non-negative integer of at most six digits")
            value = str(int(value))
        if key == "interactive" and value != "false":
            raise ValueError("interactive must be false")
        metadata[key] = value
    return args[:boundary], "- gate-metadata:\n" + "".join(f"    - {key}: {value}\n" for key, value in metadata.items())


def _review_snapshot(root: Path) -> bool:
    """Recognize the checkout location allocated by the detached review workflow."""
    # A placement alias loses its directory spelling once the shell enters it, so the ownership marker also counts.
    # ``.worktrees`` still holds snapshots made before placement moved under ``.claude/worktrees``.
    placed = root.parent.name == ".worktrees" or root.parent.parts[-2:] == (".claude", "worktrees")
    return root.name.startswith("oss-review-") and (placed or _review_admin_dir(root) is not None)


def _in_snapshot(raw: str) -> bool:
    """Detect the snapshot or a descendant before a delivery command can replace its checkpoint."""
    current = Path.cwd().resolve()
    ancestors = (current, *current.parents)
    if any(_review_snapshot(parent) for parent in ancestors):
        return True
    if not raw:
        return False
    try:
        snapshot = Path(raw).resolve(strict=True)
        return any(parent.samefile(snapshot) for parent in ancestors)
    except (OSError, RuntimeError, ValueError):
        return False


def _state_dir_problem() -> str:
    """Return why the state directory cannot be trusted, or an empty string.

    ``.temp`` and ``.temp/state`` may resolve only inside the project's .temp or .reports directories: the contract is
    replaced there by name, so neither external targets nor instruction sources are allowed. A review snapshot keeps its
    checkpoint at the literal path that the worktree sweep can verify.
    """
    root = Path.cwd().resolve()
    if _review_snapshot(root):
        for parent in (_CONTRACT.parent.parent, _CONTRACT.parent):
            try:
                info = parent.lstat()
            except FileNotFoundError:
                break
            if (
                not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                return f"unsafe parent {parent}: expected a real directory"
    state = (root / ".temp" / "state").resolve()
    allowed = any(state.is_relative_to(root / top) for top in (".temp", ".reports"))
    if allowed:
        return ""
    location = "inside the tree but outside .temp/ and .reports/" if state.is_relative_to(root) else "outside the tree"
    return f".temp/state resolves to {state}, {location}"


def _read_artifact(path: Path, limit: int) -> bytes:
    """Read only a small, regular contract artifact without following a leaf symlink."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"{path} is not a regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            raise ValueError(f"{path} changed before it could be read")
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"{path} exceeds the contract size limit")
    return raw


def _owned_action(args: list[str], *, clear: bool) -> int:
    """Probe or clear the named run, keeping an unverifiable stamp distinct from a foreign checkpoint."""
    try:
        if clear and _in_snapshot(""):
            return 0
        owned = _has_owned_contract(args)
        if not clear:
            return int(not owned)
        if owned:
            _CONTRACT.unlink(missing_ok=True)
            _OWNER.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"write_skill_contract: cannot verify or clear {_CONTRACT}: {exc}", file=sys.stderr)
        return 1
    return 0


def _has_owned_contract(args: list[str]) -> bool:
    """Verify the checkpoint's skill, run, byte digest and session before preserving it."""
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if len(args) != 2 or not all(args):
        return False
    skill, run_dir = args
    if _multiline_field({"skill": skill, "run-dir": run_dir}) or _state_dir_problem():
        return False
    stamped = _read_stamped_contract()
    if stamped is None:
        return False
    raw, owner_session = stamped
    return (
        owner_session == session_id
        and raw.startswith(f"## Active Skill Contract\n- skill: {skill} · phase: ".encode())
        and raw.split(b"\n", 3)[2:3] == [f"- run-dir: {run_dir}".encode()]
    )


def _read_stamped_contract() -> tuple[bytes, str] | None:
    """Return None only for an absent stamp, refusing an unreadable or unverifiable pair."""
    try:
        stamp = _read_artifact(_OWNER, 4 * 1024)
    except FileNotFoundError:
        return None
    owner = json.loads(stamp)
    session_id = owner.get("session_id") if isinstance(owner, dict) else None
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError(f"{_OWNER} lacks a valid session ID")
    raw = _read_artifact(_CONTRACT, 256 * 1024)
    if owner.get("sha256") != hashlib.sha256(raw).hexdigest():
        raise ValueError(f"{_OWNER} does not verify {_CONTRACT}")
    return raw, session_id


def _clear(args: list[str]) -> int:
    """Clear the checkpoint at the end of a skill, whatever skill or run wrote it, and return the exit status.

    Replaces ``rm -f .temp/state/skill-contract.md``, keeping that command's reach: an unstamped checkpoint, or one
    stamped by this session, goes with its owner stamp. Unreadable or invalid stamps block clearing. A checkpoint
    another session stamped is kept, since that session may still be running in this checkout (an unset
    ``CLAUDE_CODE_SESSION_ID`` cannot tell, and clears as before). A review snapshot keeps its checkpoint for the
    worktree sweep. A ``.temp/state`` resolving outside the project's ``.temp`` or ``.reports`` exits 1 untouched, so a
    link there never turns the clear into deleting a same-named file elsewhere.
    """
    if args:
        print(f"write_skill_contract: --clear takes no arguments\n{_USAGE}", file=sys.stderr)
        return 2
    if _in_snapshot(""):
        return 0
    if problem := _state_dir_problem():
        print(f"write_skill_contract: cannot clear {_CONTRACT}: {problem}", file=sys.stderr)
        return 1
    try:
        stamped = _read_stamped_contract()
        current = os.environ.get("CLAUDE_CODE_SESSION_ID")
        if stamped is not None and current and stamped[1] != current:
            print("write_skill_contract: kept another session's checkpoint")
            return 0
        _CONTRACT.unlink(missing_ok=True)
        _OWNER.unlink(missing_ok=True)
    except (OSError, ValueError) as exc:
        print(f"write_skill_contract: cannot clear {_CONTRACT}: {exc}", file=sys.stderr)
        return 1
    return 0


def _review_admin_dir(root: Path) -> Path | None:
    """Find the private Git directory of a marked snapshot using Git's reciprocal paths."""
    try:
        marker = root / ".git"
        text = _read_artifact(marker, 4096).decode().rstrip("\r\n")
        if not text.startswith("gitdir: "):
            return None
        admin = (root / text.removeprefix("gitdir: ")).resolve(strict=True)
        if admin.parent.name != "worktrees" or admin.is_relative_to(root):
            return None
        backlink = _read_artifact(admin / "gitdir", 4096).decode().rstrip("\r\n")
        if (admin / backlink).resolve(strict=True) != marker:
            return None
        return admin if (admin / "ai-rig-managed").is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


def _atomic_write(path: Path, raw: bytes) -> None:
    """Replace one artifact with complete bytes and remove temporary files on failure."""
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(raw)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def _write_contract(contract: str, *, review: bool = False) -> int:
    """Atomically write LF bytes, then stamp the intended bytes for this session."""
    if problem := _state_dir_problem():
        print(f"write_skill_contract: cannot write {_CONTRACT}: {problem}", file=sys.stderr)
        return 1
    try:
        _CONTRACT.parent.mkdir(parents=True, exist_ok=True)
        raw = contract.encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        # A failed publication must leave the previous pair intact. Readers reject a stale digest between renames.
        _atomic_write(_CONTRACT, raw)
        session_id = os.environ.get("CLAUDE_CODE_SESSION_ID")
        if session_id:
            owner = {
                "session_id": session_id,
                "sha256": digest,
                "written_at": datetime.now(timezone.utc).isoformat(),
            }
            stamp = (json.dumps(owner) + "\n").encode("utf-8")
            _atomic_write(_OWNER, stamp)
            root = Path.cwd().resolve()
            if review and root.name.startswith("oss-review-") and (admin := _review_admin_dir(root)) is not None:
                # The sweep gets provenance outside the PR checkout. A failed receipt only keeps the tree in place.
                try:
                    _atomic_write(admin / _REVIEW_CHECKPOINT, stamp)
                except OSError as exc:
                    print(
                        f"write_skill_contract: could not record review checkpoint for retirement: {exc}",
                        file=sys.stderr,
                    )
        else:
            _OWNER.unlink(missing_ok=True)
    except (OSError, UnicodeError) as exc:
        print(f"write_skill_contract: cannot write {_CONTRACT}: {exc}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """Handle a standalone option or publish the next checkpoint."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["-h"], ["--help"]):
        print(_USAGE)
        print()
        print("Write .temp/state/skill-contract.md for the current compaction boundary.")
        sys.exit(0)
    option = args[0] if args else ""
    if option == "--clear-owned":
        # Older review instructions may still call this on exit. Never unlink from a snapshot.
        return 0
    if option in ("--has-owned", "--clear-if-owned"):
        return _owned_action(args[1:], clear=option == "--clear-if-owned")
    if option == "--clear":
        return _clear(args[1:])
    if option == "--in-snapshot":
        return 0 if len(args) == 2 and _in_snapshot(args[1]) else 1
    return _write_boundary(args)


def _write_boundary(args: list[str]) -> int:
    """Guard the existing checkpoint before processing a boundary write."""
    preserve_other_owner = args[:1] == ["--preserve-other-owner"]
    if preserve_other_owner:
        args = args[1:]
    if problem := _state_dir_problem():
        print(f"write_skill_contract: cannot write {_CONTRACT}: {problem}", file=sys.stderr)
        return 1
    try:
        if (
            preserve_other_owner
            and (stamped := _read_stamped_contract()) is not None
            and stamped[1] != os.environ.get("CLAUDE_CODE_SESSION_ID")
        ):
            print("write_skill_contract: kept another session's checkpoint")
            return 0
    except (OSError, ValueError) as exc:
        print(f"write_skill_contract: cannot write {_CONTRACT}: {exc}", file=sys.stderr)
        return 1
    return _write_fields(args)


def _write_fields(args: list[str]) -> int:
    """Validate positional fields and render the checkpoint with optional metadata."""
    try:
        args, keep_path = _split_keep_option(args)
        args, metadata = _parse_metadata(args)
        if any(line.strip() == "- gate-metadata:" for arg in args for line in arg.splitlines()):
            raise ValueError("gate-metadata is a reserved line")
    except (OSError, ValueError) as exc:
        print(f"write_skill_contract: {exc}\n{_USAGE}", file=sys.stderr)
        return 2

    if len(args) not in (5, 7):
        print(
            f"write_skill_contract: expected 5 args (skill phase run-dir preserve next) "
            f"or 7 (… label items), got {len(args)}",
            file=sys.stderr,
        )
        return 2

    skill, phase, run_dir, preserve, next_step = args[:5]
    label, items = args[5:] if len(args) == 7 else ("", "")
    if not skill:
        print("write_skill_contract: <skill> must not be empty", file=sys.stderr)
        return 2
    # <items> is the one multi-line argument; each of its lines is rendered indented under `- <label>:`.
    offender = _multiline_field(
        {"skill": skill, "phase": phase, "run-dir": run_dir, "preserve": preserve, "next": next_step, "label": label}
    )
    if offender:
        print(f"write_skill_contract: <{offender}> must be a single line", file=sys.stderr)
        return 2
    keep_items = _read_keep_items(keep_path) if keep_path else ""
    if keep_items:
        preserve = f"{preserve}; user-keep: {keep_items}"

    contract = (
        "## Active Skill Contract\n"
        f"- skill: {skill} · phase: {phase}\n"
        f"- run-dir: {run_dir}\n"
        f"- preserve: {preserve}\n"
        f"- next: {next_step}\n"
    )
    listed = [line for line in items.splitlines() if line.strip()]
    if listed:
        contract += f"- {label}:\n" + "".join(f"    - {line.strip()}\n" for line in listed)
    if any(line.strip() == "- gate-metadata:" for line in contract.splitlines()):
        print("write_skill_contract: gate-metadata is a reserved line", file=sys.stderr)
        return 2
    return _write_contract(contract + metadata, review=skill == "oss:review")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors=stream.errors, newline="\n")
    sys.exit(main())
