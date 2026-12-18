#!/usr/bin/env python
"""Select the next ablation variant and identify an occupied checkout path.

Purpose: Select the variant at the persistent loop cursor and skip completed variants on resume.
Scope: Read the run's variants and results and check whether the selected checkout path is occupied.
Used by: ``skills/fortify/SKILL.md`` steps 4a-init and 4g.

Usage:
    python "${CLAUDE_PLUGIN_ROOT}/bin/fortify_next_variant.py" -- "$FORTIFY_DIR"
    python "${CLAUDE_PLUGIN_ROOT}/bin/fortify_next_variant.py" --cursor check|advance -- "$FORTIFY_DIR"

Outputs: Writes fortify-variant-name-${CSID} and advances fortify-variant-idx-${CSID} on a resume skip.
         fortify-variant-run-${CSID} records the selected run's physical directory for both cursor operations.
         The cursor defaults to 1 when no sentinel exists.
         ``--cursor check`` (step 4g, before the append) verifies that the cursor still points at the variant named
         by fortify-variant-name-${CSID}; ``--cursor advance`` (after the append) repeats that check and moves the
         cursor one step. A cursor that moved while the variant ran is refused, never stepped past an unrun variant.

Stdout markers the skill branches on:
    ``FORTIFY_LOOP_DONE=1``     — cursor past the last variant; halt the loop
    ``FORTIFY_SKIP_VARIANT=1``  — cursor already advanced; go straight back to 4a-init
    ``FORTIFY_STALE_WORKTREE=1`` — the variant's worktree path is occupied; run the guarded teardown (4f) before 4a,
                                  or, printed after a skip, before going back to 4a-init
    ``! BLOCKED``               — unreadable variant name, line 1 not ``full``, or (past line 1) the ``full``
                                  record is not ``completed`` (full-first gate), or resume advancement failed; halt F4

Failure:
    0 — a variant is ready, the loop is done, or the variant was skipped
    1 — run outside allowed roots, unreadable ledger or name, failed full-first gate, cursor mismatch or sentinel
        write failure
    2 — argument error (argparse default)
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

#: Sibling import: bin/ is not a package. Putting it on the path resolves the private writer whether this file runs as
#: a script, under the test conftest, or as a doctest module.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from _sentinel_io import physical_path, sentinel_dir, write_private_text  # noqa: E402

#: Terminal non-timeout statuses — a timed-out variant is deliberately retried.
TERMINAL_STATUSES = ("completed", "revert-conflict", "revert-missing", "metric-failed", "diverged")
#: Normalised name of the sanity-check variant that must run first and complete before any ablation.
FULL_VARIANT = "variant-full"


def _iter_lines(path: Path) -> Iterator[str]:
    """Yield the lines of ``path`` without line endings, streamed; yield nothing unless it is a readable regular file.

    ``results.jsonl`` and ``variants.jsonl`` grow with every variant and are scanned on every loop step, so they are
    read line by line instead of loaded whole.
    """
    try:
        if not path.is_file():  # opening a named pipe would never return
            return
        handle = path.open(encoding="utf-8", newline=None)
    except OSError:
        return
    with handle:
        for raw in handle:
            yield raw.rstrip("\n")


def _nth_line(path: Path, number: int) -> str | None:
    """Return the 1-based ``number``-th line of ``path``, or ``None`` when the file is shorter or unreadable.

    Examples:
        >>> import tempfile, pathlib
        >>> ledger = pathlib.Path(tempfile.mkdtemp()) / "v.jsonl"
        >>> _ = ledger.write_text("a\\nb\\n", encoding="utf-8")
        >>> _nth_line(ledger, 2), _nth_line(ledger, 3)
        ('b', None)
    """
    lines = _iter_lines(path)
    try:
        return next(itertools.islice(lines, number - 1, None), None)
    finally:
        lines.close()


def normalise_variant_name(raw: str) -> str:
    """Turn a scientist-supplied variant label into the canonical ``variant-<slug>`` directory name.

    Args:
        raw: ``.variant_name`` value from ``variants.jsonl``.

    Returns:
        The normalised name, always carrying exactly one ``variant-`` prefix.

    Examples:
        >>> normalise_variant_name("No Augmentation")
        'variant-no-augmentation'
        >>> normalise_variant_name("variant-Dropout")
        'variant-dropout'
    """
    slug = raw.replace(" ", "-").lower()
    if slug.startswith("variant-"):
        slug = slug[len("variant-") :]
    return f"variant-{slug}"


def is_safe_variant_name(name: str) -> bool:
    """Report whether a normalised variant name is safe to use as one worktree directory component.

    The name comes from scientist-authored ``variants.jsonl`` and is joined into
    ``<fortify_dir>/worktrees/<name>``. A separator could escape ``worktrees/``, and a newline
    could split the name sentinel, whose reader takes line one only.

    Args:
        name: Output of :func:`normalise_variant_name`.

    Returns:
        False for an empty slug, a ``/`` or ``\\`` separator, or any control character.

    Examples:
        >>> is_safe_variant_name("variant-no-augmentation")
        True
        >>> is_safe_variant_name("variant-../../etc")
        False
        >>> is_safe_variant_name("variant-a\\nb")
        False
        >>> is_safe_variant_name("variant-")
        False
    """
    slug = name[len("variant-") :] if name.startswith("variant-") else name
    if not slug or "/" in slug or "\\" in slug:
        return False
    return not any(ord(char) < 32 or ord(char) == 127 for char in slug)


def read_variant_name(variants_file: Path, index: int) -> str:
    """Return ``.variant_name`` from the 1-based ``index`` line of ``variants.jsonl``.

    A malformed line, a missing key, or a JSON ``null`` all yield an empty string — the same
    collapse ``jq -r '.variant_name // empty' 2>/dev/null`` performed.

    Args:
        variants_file: Path to ``variants.jsonl``.
        index: 1-based line number.

    Returns:
        The variant name, or an empty string when it cannot be read.
    """
    if index < 1:
        return ""
    line = _nth_line(variants_file, index)
    if line is None:
        return ""
    try:
        record = json.loads(line)
    except (ValueError, TypeError):
        return ""
    value = record.get("variant_name") if isinstance(record, dict) else None
    return value if isinstance(value, str) else ""


def is_already_terminal(results_file: Path, bare_name: str) -> bool:
    """Report whether ``results.jsonl`` already records a terminal, non-timeout run of this variant.

    Args:
        results_file: Path to ``results.jsonl``.
        bare_name: Variant name without its ``variant-`` prefix.

    Returns:
        True when a single line names this variant and carries a terminal status.
    """
    if results_file.is_symlink():
        return False
    for line in _iter_lines(results_file):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("variant") not in (bare_name, f"variant-{bare_name}"):
            continue
        if row.get("status") in TERMINAL_STATUSES:
            return True
    return False


def full_variant_status(results_file: Path) -> str:
    """Return the last recorded ``status`` of the ``full`` variant in ``results.jsonl``.

    Args:
        results_file: Path to ``results.jsonl``.

    Returns:
        The status string, or an empty string when no ``full`` record exists.
    """
    if results_file.is_symlink():
        return ""
    status = ""
    for line in _iter_lines(results_file):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("variant") in ("full", FULL_VARIANT):
            status = str(record.get("status", ""))
    return status


def _full_first_gate(fortify_dir: str, index: int, variant_name: str) -> int | None:
    """Enforce that the ``full`` variant runs first and completes before any ablation runs.

    Line 1 must be ``full``: an ablation measured before the baseline is known to reproduce the source run is wasted
    compute. Past line 1 the ``full`` record must say ``completed`` — ``diverged`` (mean outside tolerance of
    ``best_metric``, decided by ``fortify_metric_stats.py``), ``metric-failed`` or a missing record all abort the loop.

    Returns:
        ``None`` when the variant may run, else ``1`` after printing the ``! BLOCKED`` line.
    """
    if index == 1:
        if variant_name == FULL_VARIANT:
            return None
        print(
            f"! BLOCKED — variants.jsonl line 1 is {variant_name!r}, not the full variant; F3 writes full first. Halting F4."
        )
        return 1
    status = full_variant_status(Path(fortify_dir) / "results.jsonl")
    if status == "completed":
        return None
    print(
        f"! BLOCKED — full-first gate: full variant {status or 'not recorded'} in results.jsonl; no ablation runs "
        "against an unreproduced baseline. Halting F4."
    )
    return 1


def _cursor_paths() -> tuple[str, Path, Path]:
    """Locate this session's cursor and selected name.

    ``os.getppid()`` would name the calling shell.
    """
    csid = os.environ.get("CSID") or os.environ.get("CLAUDE_CODE_SESSION_ID") or "shared"
    if not re.fullmatch(r"[A-Za-z0-9._-]+", csid) or ".." in csid:
        raise ValueError("invalid sentinel session identity")
    tmp = sentinel_dir()
    return csid, tmp / f"fortify-variant-idx-{csid}", tmp / f"fortify-variant-name-{csid}"


def _validate_fortify_dir(raw: str, *, cursor_session: str | None = None) -> Path | None:
    """Resolve ``raw`` and confirm it stays within an allowed root.

    Mirrors the containment check in read_state_field.py / retro_analyze.py /
    verify_patient_split.py. An empty value is a legitimate "no run directory yet" case
    (the CLI arg is optional) and is returned unchanged rather than rejected.

    Args:
        raw: Raw ``fortify_dir`` positional argument.
        cursor_session: Session whose variant checkout may still be current during result recording.

    Returns:
        The resolved path when ``raw`` is nonempty and inside an allowed root; ``None``
        when it resolves outside every allowed root.
    """
    if not raw:
        return Path(raw)
    resolved = Path(raw).expanduser().resolve()
    project_root = Path.cwd().resolve()
    # Recovery starts inside .experiments/<run>/worktrees/<variant>. Its run owns the cursor
    # even when a broader allowed root (such as the system temp directory) contains several runs.
    worktrees = project_root.parent
    if cursor_session and worktrees.name == "worktrees" and worktrees.parent.parent.name == ".experiments":
        tmp = sentinel_dir()
        origin = _read_sentinel(tmp / f"fortify-orig-dir-{cursor_session}")
        variant = _read_sentinel(tmp / f"fortify-variant-name-{cursor_session}")
        if resolved == worktrees.parent and Path(origin) == resolved.parent.parent and variant == project_root.name:
            return resolved
        return None
    allowed_roots = [
        project_root,
        (project_root / ".experiments").resolve(),
        (Path(os.path.expanduser("~")) / ".claude" / "projects").resolve(),
        Path(tempfile.gettempdir()).resolve(),
    ]
    for root in allowed_roots:
        try:
            resolved.relative_to(root)
        except ValueError:
            continue
        return resolved
    return None


def _read_sentinel(path: Path) -> str:
    """Return the first line of a sentinel file, or an empty string when it is absent."""
    line = _nth_line(path, 1)
    return line if line is not None else ""


def _count_lines(path: Path) -> int:
    """Count nonempty variant lines, treating only an absent ledger as zero without reading it."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0
    # Optional sentinels can degrade to empty. Here that would signal successful loop completion.
    if stat.S_ISLNK(info.st_mode):
        info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("expected a regular file")
    with path.open(encoding="utf-8", newline=None) as handle:
        return sum(1 for line in handle if line.rstrip("\n"))


def _worktree_path(fortify_dir: str, variant_name: str) -> str:
    """Return the variant's worktree path as step 4a builds it in the shell.

    Forward-slash join, not pathlib: step 4a rebuilds this same string in the shell, and a Windows backslash join here
    would not match what ``git worktree add`` is handed there.
    """
    return f"{Path(fortify_dir).as_posix()}/worktrees/{variant_name}"


def _report_occupied_worktree(fortify_dir: str, variant_name: str, next_step: str) -> None:
    """Print the stale-worktree marker when the variant's checkout path is occupied, naming the step that follows 4f."""
    worktree = Path(_worktree_path(fortify_dir, variant_name))
    if worktree.exists() or worktree.is_symlink():
        print(f"FORTIFY_STALE_WORKTREE=1 — occupied variant path: {worktree}; run 4f before {next_step}")


def _resolve_pending_variant(fortify_dir: str, index: int) -> tuple[str, int] | int:
    """Name the variant at ``index``, or return the exit code that ends this step.

    Returns ``(variant_name, total)`` when a variant is ready to run. Returns ``0`` once the cursor has passed the last
    variant (the loop is done), or ``1`` for an invalid ledger or an unreadable variant name.
    """
    variants = Path(fortify_dir) / "variants.jsonl"
    try:
        total = _count_lines(variants)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"! BLOCKED — cannot read variants.jsonl: {exc}")
        return 1
    if index > total:
        print(f"FORTIFY_LOOP_DONE=1 — all {total} variants processed; proceed to post-loop delta computation")
        return 0

    raw_name = read_variant_name(variants, index)
    if not raw_name or raw_name == "null":
        # No invented fallback — a synthesized name would collapse every iteration onto one worktree.
        print(f"! BLOCKED — variants.jsonl line {index} has no readable .variant_name; check F3 output. Halting F4.")
        return 1

    variant_name = normalise_variant_name(raw_name)
    if not is_safe_variant_name(variant_name):
        print(
            f"! BLOCKED — variants.jsonl line {index} .variant_name {raw_name!r} contains a path separator or "
            "control character (or is empty); rename it in F3 output. Halting F4."
        )
        return 1
    return variant_name, total


def _advance_cursor(idx_sentinel: Path, index: int) -> bool:
    """Publish the next private cursor only after its complete contents are ready."""
    try:
        # The private writer unlinks its destination first. Stage beside the live index so a failed
        # allocation or write preserves the previous position and the final rename stays on one volume.
        # tempfile can collapse link/.. lexically after creating the directory at its physical location.
        parent = physical_path(idx_sentinel.parent)
        with tempfile.TemporaryDirectory(dir=parent, ignore_cleanup_errors=True) as staging:
            pending = Path(staging) / idx_sentinel.name
            write_private_text(pending, f"{index + 1}\n")
            pending.replace(parent / idx_sentinel.name)
    except OSError as exc:
        print(f"fortify_next_variant: cannot advance cursor: {exc}", file=sys.stderr)
        return False
    return True


def _advance_if_terminal(fortify_dir: str, bare_name: str, idx_sentinel: Path, index: int) -> int | None:
    """Skip a variant already recorded terminal, advancing the cursor past it.

    Returns ``None`` when the variant still needs running, ``0`` after skipping it on a resume, or ``1`` when the cursor
    could not be advanced.
    """
    if not is_already_terminal(Path(fortify_dir) / "results.jsonl", bare_name):
        return None
    if not _advance_cursor(idx_sentinel, index):
        print("! BLOCKED — terminal variant cursor not advanced; halting F4")
        return 1
    print(f"→ {bare_name} already terminal (non-timeout) in results.jsonl — skipping (resume)")
    print("FORTIFY_SKIP_VARIANT=1")
    return 0


def _run_sentinel(name_sentinel: Path) -> Path:
    """Keep the selected run beside the name, independent of the mutable loop input fortify-dir."""
    session = name_sentinel.name.removeprefix("fortify-variant-name-")
    return name_sentinel.with_name(f"fortify-variant-run-{session}")


def bind_cursor(fortify_dir: str, index: int, name_sentinel: Path, idx_sentinel: Path, *, advance: bool) -> int:
    """Require the cursor to point at the variant being recorded; on ``advance``, move it one step.

    Step 4a-init writes the variant name it selected at the cursor. Step 4g records that variant, so the cursor it
    advances must still select the same variant: a cursor moved meanwhile would otherwise step past a variant that
    never ran.

    Args:
        fortify_dir: Run directory holding ``variants.jsonl``.
        index: 1-based cursor value read from ``idx_sentinel``.
        name_sentinel: The ``fortify-variant-name`` sentinel 4a-init wrote.
        idx_sentinel: The ``fortify-variant-idx`` cursor sentinel.
        advance: Write ``index + 1`` after the check passes.

    Returns:
        ``0`` when the cursor names the recorded variant (and, on ``advance``, moved), else ``1``.

    Examples:
        >>> import tempfile, pathlib
        >>> run = pathlib.Path(tempfile.mkdtemp())
        >>> _ = (run / "variants.jsonl").write_text('{"variant_name": "full"}\\n', encoding="utf-8")
        >>> _ = (run / "name").write_text("variant-full\\n", encoding="utf-8")
        >>> _ = _run_sentinel(run / "name").write_text(run.resolve().as_posix() + "\\n", encoding="utf-8")
        >>> bind_cursor(str(run), 1, run / "name", run / "idx", advance=True), (run / "idx").read_text(encoding="utf-8")
        FORTIFY_CURSOR=2
        (0, '2\\n')
        >>> bind_cursor(str(run), 2, run / "name", run / "idx", advance=True)
        ! BLOCKED — variant cursor 2 selects no variant, not the recorded variant-full; cursor not advanced
        1
    """
    selected_run = _read_sentinel(_run_sentinel(name_sentinel))
    if not selected_run or Path(selected_run) != Path(fortify_dir).resolve():
        print("! BLOCKED — unauthorized result ledger outside the selected run; cursor not advanced")
        return 1
    recorded = _read_sentinel(name_sentinel)
    raw_name = read_variant_name(Path(fortify_dir) / "variants.jsonl", index)
    current = normalise_variant_name(raw_name) if raw_name else ""
    if not recorded or current != recorded:
        print(
            f"! BLOCKED — variant cursor {index} selects {current or 'no variant'}, not the recorded "
            f"{recorded or 'variant (name sentinel missing)'}; cursor not advanced"
        )
        return 1
    if advance:
        if not _advance_cursor(idx_sentinel, index):
            return 1
        print(f"FORTIFY_CURSOR={index + 1}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Advance the variant cursor and emit the marker the fortify loop branches on.

    Args:
        argv: Optional argv override (defaults to ``sys.argv[1:]``).

    Returns:
        ``0`` when a variant is ready, the loop is done, or the variant was skipped; ``1`` on a
        blocked variant or a failed write.
    """
    parser = argparse.ArgumentParser(
        prog="fortify_next_variant.py",
        description="Read the current ablation variant by cursor and pre-register its cleanup path.",
    )
    parser.add_argument("fortify_dir", nargs="?", default="", help="Run directory holding variants.jsonl.")
    parser.add_argument(
        "--cursor",
        choices=("check", "advance"),
        help="verify (and on advance, move) the cursor for the variant being recorded instead of selecting one",
    )
    args = parser.parse_args(argv)
    try:
        csid, idx_sentinel, name_sentinel = _cursor_paths()
    except ValueError as exc:
        print(f"fortify_next_variant: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"fortify_next_variant: cannot locate cursor directory: {exc}", file=sys.stderr)
        return 1
    try:
        index = int(_read_sentinel(idx_sentinel) or 1)
    except ValueError:
        index = 1

    resolved = _validate_fortify_dir(args.fortify_dir, cursor_session=csid if args.cursor else None)
    if resolved is None:
        print(
            f"! BLOCKED — fortify_dir outside allowed roots (project root, .experiments/, "
            f"~/.claude/projects, tempdir): {args.fortify_dir}"
        )
        return 1
    if (resolved / "results.jsonl").is_symlink():
        print("! BLOCKED — results.jsonl is a symbolic link; cursor not advanced")
        return 1
    fortify_dir = str(resolved)
    if args.cursor is not None:
        # Bind the recorded name to the ledger in the validated run before any cursor write.
        return bind_cursor(fortify_dir, index, name_sentinel, idx_sentinel, advance=args.cursor == "advance")
    return _select_variant(fortify_dir, index, idx_sentinel, name_sentinel)


def _select_variant(fortify_dir: str, index: int, idx_sentinel: Path, name_sentinel: Path) -> int:
    """Select the pending variant in a validated run and record its name for later cursor checks."""
    outcome = _resolve_pending_variant(fortify_dir, index)
    if isinstance(outcome, int):
        return outcome
    variant_name, total = outcome
    gate_code = _full_first_gate(fortify_dir, index, variant_name)
    if gate_code is not None:
        return gate_code

    bare_name = variant_name[len("variant-") :]
    try:
        write_private_text(_run_sentinel(name_sentinel), Path(fortify_dir).resolve().as_posix() + "\n")
        write_private_text(name_sentinel, variant_name + "\n")
    except OSError as exc:
        print(f"fortify_next_variant: cannot write variant selection: {exc}", file=sys.stderr)
        return 1

    skip_code = _advance_if_terminal(fortify_dir, bare_name, idx_sentinel, index)
    if skip_code is not None:
        # Recorded but interrupted before teardown: the cursor has moved on, so this is the last mention of its tree.
        if skip_code == 0:
            _report_occupied_worktree(fortify_dir, variant_name, "4a-init")
        return skip_code

    print(f"→ variant {index}/{total}: {variant_name}")
    _report_occupied_worktree(fortify_dir, variant_name, "4a")
    return 0


if __name__ == "__main__":
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors=_stream.errors, newline="\n")
    sys.exit(main())
