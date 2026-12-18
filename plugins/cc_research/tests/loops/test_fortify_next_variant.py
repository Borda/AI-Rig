"""Tests for ``bin/fortify_next_variant.py`` — the fortify ablation loop's cursor step.

Covers:
* Cursor past the last variant → ``FORTIFY_LOOP_DONE=1``, exit 0
* Unreadable / null / malformed ``.variant_name`` → ``! BLOCKED``, exit 1
* Name normalisation, including an already-prefixed and an upper-case label
* Resume guard: terminal statuses skip and advance the cursor; a timeout status does not
* Variant-name sentinel and the occupied-worktree marker
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import pytest
from _research_text import load_module

_mod = load_module(
    Path(__file__).resolve().parents[2] / "bin" / "fortify_next_variant.py", "research_fortify_next_variant"
)

is_already_terminal = _mod.is_already_terminal
normalise_variant_name = _mod.normalise_variant_name
read_variant_name = _mod.read_variant_name
main = _mod.main

_FULL_DONE = '{"variant":"variant-full","status":"completed"}\n'


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """Return ``(sentinel_dir, fortify_dir)`` with a fixed session token."""
    sentinels = tmp_path / "sentinels"
    sentinels.mkdir()
    fortify = tmp_path / "run"
    fortify.mkdir()
    monkeypatch.setenv("TMPDIR", str(sentinels))
    monkeypatch.setenv("CSID", "testsess")
    monkeypatch.delenv("FORTIFY_WORKTREE", raising=False)
    return sentinels, fortify


def _write_variants(fortify: Path, names: list[str]) -> None:
    fortify.joinpath("variants.jsonl").write_text(
        "\n".join(json.dumps({"variant_name": n}) for n in names) + "\n", encoding="utf-8"
    )


def _after_full(sentinels: Path, fortify: Path, names: list[str], results: str = "") -> None:
    """Lay out a run whose ``full`` variant (line 1) already completed, with the cursor on line 2."""
    _write_variants(fortify, ["full", *names])
    fortify.joinpath("results.jsonl").write_text(_FULL_DONE + results, encoding="utf-8")
    (sentinels / "fortify-variant-idx-testsess").write_text("2\n", encoding="utf-8")


class TestNormaliseVariantName:
    """Variant labels are folded to a lower-case ``variant-<slug>`` directory name."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            pytest.param("No Augmentation", "variant-no-augmentation", id="spaces"),
            pytest.param("variant-Dropout", "variant-dropout", id="prefixed"),
            pytest.param("PLAIN", "variant-plain", id="upper"),
            pytest.param("variant-already-lower", "variant-already-lower", id="idempotent"),
        ],
    )
    def test_folds_label_to_prefixed_slug(self, raw: str, expected: str) -> None:
        """A label gains the ``variant-`` prefix once, is lower-cased and has its spaces dashed.

        The result names a worktree directory and a results key, so two spellings of one label must not diverge.
        """
        assert normalise_variant_name(raw) == expected


class TestReadVariantName:
    """The variant name at a 1-based ``variants.jsonl`` line."""

    @mock.patch.object(Path, "is_file", autospec=True, side_effect=OSError("metadata unavailable"))
    def test_variant_probe_failure_returns_no_name(self, probe: mock.Mock, tmp_path: Path) -> None:
        """A failed ledger probe must leave the cursor without a matching variant."""
        target = tmp_path / "variants.jsonl"
        target.write_bytes(b'{"variant_name":"full"}\n')
        assert read_variant_name(target, 1) == ""
        probe.assert_called_once_with(target)

    @pytest.mark.parametrize(
        ("line", "index", "expected"),
        [
            pytest.param('{"variant_name": "a"}', 1, "a", id="ok"),
            pytest.param('{"variant_name": null}', 1, "", id="null"),
            pytest.param("{}", 1, "", id="missing-key"),
            pytest.param("not json", 1, "", id="malformed"),
            pytest.param('{"variant_name": "a"}', 5, "", id="out-of-range"),
        ],
    )
    def test_returns_name_or_empty_string(self, tmp_path: Path, line: str, index: int, expected: str) -> None:
        """The name at a 1-based line index, or an empty string when unreadable, null, absent or out of range.

        A well-formed line yields its name. A null name, a missing key and malformed JSON all degrade to an empty
        string, and so does an index past the last line, which lets the caller report a blocked variant instead of
        crashing.
        """
        target = tmp_path / "variants.jsonl"
        target.write_text(line + "\n", encoding="utf-8")

        assert read_variant_name(target, index) == expected


class TestIsAlreadyTerminal:
    """The resume guard's per-variant results lookup."""

    @pytest.mark.parametrize(
        ("content", "name", "expected"),
        [
            pytest.param(
                '{"variant":"alpha","status":"completed"}\n', "alpha", True, id="matches-unprefixed-variant-field"
            ),
            pytest.param(
                '{"variant":"alpha","status":"running"}\n{"variant":"beta","status":"completed"}\n',
                "alpha",
                False,
                id="requires-same-line",
            ),
            pytest.param('{"variant":"axb","status":"completed"}\n', "a.b", False, id="treats-name-literally"),
            pytest.param('{"variant": "variant-alpha", "status": "completed"}\n', "alpha", True, id="spaced"),
            pytest.param('{"variant":"alpha","info":{"status":"completed"}}\n', "alpha", False, id="nested-status"),
        ],
    )
    def test_terminal_only_on_own_line_with_terminal_status(
        self, tmp_path: Path, content: str, name: str, expected: bool
    ) -> None:
        """A variant is terminal only on its own results line with a terminal status.

        The unprefixed ``variant`` field matches. A terminal status on a different variant's line does not count —
        status and name must share a line. ``re.escape`` keeps a metacharacter-carrying name (``a.b``) from matching a
        different variant (``axb``).
        """
        results = tmp_path / "results.jsonl"
        results.write_text(content, encoding="utf-8")

        assert is_already_terminal(results, name) is expected


class TestMainBlocked:
    """Inputs that make the cursor step print ``!

    BLOCKED`` and exit 1.
    """

    @pytest.mark.parametrize(
        "create_entry",
        [
            pytest.param(Path.mkdir, id="directory"),
            pytest.param(
                getattr(os, "mkfifo", None),
                id="fifo",
                marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires FIFO creation"),
            ),
        ],
    )
    def test_nonregular_variants_block_completion(
        self, env: tuple[Path, Path], create_entry: Callable[[Path], None]
    ) -> None:
        """A nonregular ledger must stop the loop without waiting for a writer or reporting exhaustion."""
        sentinels, fortify = env
        create_entry(fortify / "variants.jsonl")

        result = subprocess.run(
            [sys.executable, "-I", _mod.__file__, str(fortify)],
            cwd=fortify.parent,
            capture_output=True,
            timeout=30,
            check=False,
        )

        assert result.returncode == 1
        assert b"! BLOCKED" in result.stdout
        assert b"variants.jsonl" in result.stdout
        assert b"FORTIFY_LOOP_DONE" not in result.stdout
        assert not list(sentinels.iterdir())

    def test_unreadable_name(self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
        """A ``variants.jsonl`` line without a readable ``variant_name`` blocks the loop and names the line."""
        _sentinels, fortify = env
        fortify.joinpath("variants.jsonl").write_text("{}\n", encoding="utf-8")

        code = main(["--", str(fortify)])

        assert code == 1
        assert "! BLOCKED — variants.jsonl line 1 has no readable .variant_name" in capsys.readouterr().out

    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("../../outside", id="parent-traversal"),
            pytest.param("nested/dir", id="slash"),
            pytest.param("win\\dir", id="backslash"),
            pytest.param("a\nb", id="newline"),
        ],
    )
    def test_unsafe_name(self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str], name: str) -> None:
        """A variant name that would escape ``worktrees/`` or inject an accumulator line is blocked before any write.

        The name is scientist-authored and joined into ``<fortify_dir>/worktrees/<name>`` for ``git worktree add`` and
        ``remove --force``; a separator escapes that directory and a newline adds an arbitrary path to the cleanup
        sweep.
        """
        sentinels, fortify = env
        _write_variants(fortify, [name])

        code = main(["--", str(fortify)])

        assert code == 1
        assert "contains a path separator or control character" in capsys.readouterr().out
        assert not (sentinels / "fortify-variant-name-testsess").exists()

    def test_first_line_must_be_full(self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
        """An ablation on line 1 is refused: the baseline must be measured and reproduced before any ablation."""
        sentinels, fortify = env
        _write_variants(fortify, ["no-aug", "full"])

        code = main(["--", str(fortify)])

        assert code == 1
        assert "! BLOCKED — variants.jsonl line 1 is 'variant-no-aug', not the full variant" in capsys.readouterr().out
        assert not (sentinels / "fortify-variant-name-testsess").exists()

    @pytest.mark.parametrize(
        "results",
        [
            pytest.param('{"variant":"variant-full","status":"diverged"}\n', id="diverged"),
            pytest.param('{"variant":"variant-full","status":"metric-failed"}\n', id="metric-failed"),
            pytest.param("", id="not-recorded"),
        ],
    )
    def test_full_first_gate_halts_ablations(
        self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str], results: str
    ) -> None:
        """Past line 1, no ablation runs unless the full variant completed within the divergence tolerance.

        The full variant is recorded as diverged, metric-failed or not at all; each leaves the baseline unproven, so the
        accumulator must stay unwritten.
        """
        sentinels, fortify = env
        _write_variants(fortify, ["full", "alpha"])
        fortify.joinpath("results.jsonl").write_text(results, encoding="utf-8")
        (sentinels / "fortify-variant-idx-testsess").write_text("2\n", encoding="utf-8")

        code = main(["--", str(fortify)])

        assert code == 1
        assert "! BLOCKED — full-first gate: full variant" in capsys.readouterr().out
        assert not (fortify / "worktree-paths.txt").exists()


class TestMainCursor:
    """Cursor position and variant selection."""

    def test_missing_variants_file_is_loop_done(
        self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A run directory with no ``variants.jsonl`` reports zero variants processed and exits 0."""
        _sentinels, fortify = env

        code = main(["--", str(fortify)])

        assert code == 0
        assert "FORTIFY_LOOP_DONE=1 — all 0 variants processed" in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("names", "cursor", "expected_out"),
        [
            pytest.param(
                ["one", "two"], "3\n", "FORTIFY_LOOP_DONE=1 — all 2 variants processed", id="cursor-past-last-is-done"
            ),
            pytest.param(["full"], "not-a-number\n", "→ variant 1/1: variant-full", id="corrupt-cursor-falls-back"),
        ],
    )
    def test_cursor_sentinel_drives_loop_position(
        self,
        env: tuple[Path, Path],
        capsys: pytest.CaptureFixture[str],
        names: list[str],
        cursor: str,
        expected_out: str,
    ) -> None:
        """The cursor sentinel decides where the loop resumes.

        A cursor past the last variant ends the loop (``FORTIFY_LOOP_DONE=1``); an unparsable cursor falls back to the
        first variant.
        """
        sentinels, fortify = env
        _write_variants(fortify, names)
        (sentinels / "fortify-variant-idx-testsess").write_text(cursor, encoding="utf-8")

        code = main(["--", str(fortify)])

        assert code == 0
        assert expected_out in capsys.readouterr().out

    def test_blank_lines_do_not_count_toward_total(
        self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Blank lines are not variants: the total counts only lines holding at least one character (``grep -c .``)."""
        sentinels, fortify = env
        fortify.joinpath("variants.jsonl").write_text('{"variant_name": "alpha"}\n\n', encoding="utf-8")
        (sentinels / "fortify-variant-idx-testsess").write_text("2\n", encoding="utf-8")

        code = main(["--", str(fortify)])

        assert code == 0
        assert "all 1 variants processed" in capsys.readouterr().out


class TestMainResumeGuard:
    """Resume behaviour driven by ``results.jsonl``."""

    @pytest.mark.parametrize("status", ["completed", "revert-conflict", "revert-missing", "metric-failed", "diverged"])
    def test_skips_terminal_variant(
        self, env: tuple[Path, Path], status: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A variant already recorded with a terminal status is skipped on resume and the cursor moves past it.

        Re-running a finished ablation would waste a worktree and overwrite its recorded result.
        """
        sentinels, fortify = env
        _after_full(sentinels, fortify, ["alpha", "beta"], f'{{"variant":"variant-alpha","status":"{status}"}}\n')

        code = main(["--", str(fortify)])

        out = capsys.readouterr().out
        assert code == 0
        assert "→ alpha already terminal (non-timeout) in results.jsonl — skipping (resume)" in out
        assert "FORTIFY_SKIP_VARIANT=1" in out
        assert (sentinels / "fortify-variant-idx-testsess").read_text(encoding="utf-8") == "3\n"

    @pytest.mark.parametrize("operation", ["advance", "resume"])
    def test_cursor_survives_storage_exhaustion(
        self, env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, operation: str
    ) -> None:
        """Failure preparing the next cursor after a terminal record leaves the old index readable."""
        sentinels, fortify = env
        _after_full(sentinels, fortify, ["alpha", "beta"], '{"variant":"beta","status":"completed"}\n')
        cursor = sentinels / "fortify-variant-idx-testsess"
        cursor.write_bytes(b"3\n")
        (sentinels / "fortify-variant-name-testsess").write_bytes(b"variant-beta\n")
        (sentinels / "fortify-variant-run-testsess").write_bytes(f"{fortify.resolve().as_posix()}\n".encode())
        real_open = os.open

        def reserve_file(path: str, flags: int, *args: object, **kwargs: object) -> int:
            """Refuse creating the cursor's staging file beside it, as a full disk would."""
            if flags & os.O_CREAT and Path(path).name.startswith(f".{cursor.name}."):
                raise OSError(errno.ENOSPC, "disk full")
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", reserve_file)
        flags = ["--cursor", "advance"] if operation == "advance" else []
        assert main([*flags, "--", str(fortify)]) == 1
        assert cursor.read_bytes() == b"3\n"

    def test_failed_resume_never_requests_worktree_teardown(
        self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A terminal result with a blocked cursor must halt before issuing any teardown or retry marker."""
        sentinels, fortify = env
        _write_variants(fortify, ["full"])
        (fortify / "results.jsonl").write_bytes(_FULL_DONE.encode("utf-8"))
        (fortify / "worktrees" / "variant-full").mkdir(parents=True)
        (sentinels / "fortify-variant-idx-testsess").mkdir()

        assert main([str(fortify)]) == 1
        output = capsys.readouterr()
        assert "cannot advance cursor" in output.err
        assert "! BLOCKED" in output.out
        assert "FORTIFY_SKIP_VARIANT" not in output.out
        assert "FORTIFY_STALE_WORKTREE" not in output.out

    def test_skipped_variant_with_occupied_worktree_asks_for_teardown(
        self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A run interrupted between recording a variant and cleaning it up still names its checkout for teardown.

        The skip moves the cursor on, so no later step would mention the abandoned tree.
        """
        sentinels, fortify = env
        _after_full(sentinels, fortify, ["alpha", "beta"], '{"variant":"alpha","status":"revert-missing"}\n')
        fortify.joinpath("worktrees", "variant-alpha").mkdir(parents=True)

        code = main(["--", str(fortify)])

        out = capsys.readouterr().out
        assert code == 0
        assert "FORTIFY_SKIP_VARIANT=1" in out
        assert "FORTIFY_STALE_WORKTREE=1" in out
        assert (sentinels / "fortify-variant-name-testsess").read_text(encoding="utf-8") == "variant-alpha\n"

    def test_retries_timeout_status(self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
        """A timed-out variant is deliberately retried, unlike the terminal statuses."""
        sentinels, fortify = env
        _after_full(sentinels, fortify, ["alpha"], '{"variant":"variant-alpha","status":"timeout"}\n')

        code = main(["--", str(fortify)])

        assert code == 0
        assert "FORTIFY_SKIP_VARIANT=1" not in capsys.readouterr().out


class TestMainWorktreeSelection:
    """Variant selection and occupied worktree detection."""

    def test_writes_variant_name(self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str]) -> None:
        """The next variant's canonical name lands in the sentinel read by creation."""
        sentinels, fortify = env
        _after_full(sentinels, fortify, ["No Augmentation"])

        code = main(["--", str(fortify)])

        assert code == 0
        assert (sentinels / "fortify-variant-name-testsess").read_text(encoding="utf-8") == "variant-no-augmentation\n"
        assert "→ variant 2/2: variant-no-augmentation" in capsys.readouterr().out

    @pytest.mark.parametrize(
        ("existing_dir", "flagged"),
        [
            pytest.param(("worktrees", "variant-alpha"), True, id="stale-directory-flagged"),
            pytest.param(("worktrees",), False, id="fresh-directory-not-flagged"),
        ],
    )
    def test_stale_worktree_marker(
        self, env: tuple[Path, Path], capsys: pytest.CaptureFixture[str], existing_dir: tuple[str, ...], flagged: bool
    ) -> None:
        """An occupied variant path is reported before the skill attempts creation.

        Only the variant's own directory counts: an existing but empty ``worktrees/`` parent must not set the marker.
        """
        sentinels, fortify = env
        _after_full(sentinels, fortify, ["alpha"])
        fortify.joinpath(*existing_dir).mkdir(parents=True)

        code = main(["--", str(fortify)])

        assert code == 0
        assert ("FORTIFY_STALE_WORKTREE=1" in capsys.readouterr().out) is flagged
