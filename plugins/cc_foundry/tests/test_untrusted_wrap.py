"""Behaviour tests for ``bin/untrusted_wrap.py``: line sanitising and deterministic fence wrapping."""

from __future__ import annotations

import importlib.util
import io
import re
import subprocess
import sys
from pathlib import Path

import pytest
from _limits import HANG_LIMIT

_SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "untrusted_wrap.py"
_SPEC = importlib.util.spec_from_file_location("untrusted_wrap", _SCRIPT)
assert _SPEC is not None
assert _SPEC.loader is not None
untrusted_wrap = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(untrusted_wrap)

# Named so the invisible code points stay readable in the source and survive formatters.
_RLO = chr(0x202E)
_PDF = chr(0x202C)
_ZWSP = chr(0x200B)
_WORD_JOINER = chr(0x2060)
_BOM = chr(0xFEFF)
_LOOKALIKE = re.compile(r"end(?:\s|&#x?[0-9a-f]+;)*untrusted", re.IGNORECASE)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param(f"fix {_RLO}bug{_PDF} now", "fix bug now", id="bidi-override"),
        pytest.param(f"a{_ZWSP}b{_WORD_JOINER}c{_BOM}d", "abcd", id="zero-width"),
        pytest.param("line one\nline two\tend", "line one line two end", id="newline-tab-collapse"),
        pytest.param("  spaced   out  ", "spaced out", id="whitespace-collapse"),
        pytest.param("bell\x07\x00x\x7f", "bellx", id="ascii-control"),
        pytest.param("ünïcödé 日本語", "ünïcödé 日本語", id="visible-unicode-kept"),
    ],
)
def test_sanitise_line(raw: str, expected: str) -> None:
    """Display-altering and control characters go; visible text stays."""
    assert untrusted_wrap.sanitise_line(raw) == expected


@pytest.mark.parametrize(
    "closer",
    [
        pytest.param("end untrusted", id="literal"),
        pytest.param("END UNTRUSTED", id="upper-case"),
        pytest.param("end   untrusted", id="repeated-space"),
        pytest.param("end&#32;untrusted", id="decimal-reference"),
        pytest.param("end&#x20;untrusted", id="hex-reference"),
    ],
)
def test_neutralise_closers_breaks_every_variant(closer: str) -> None:
    """Every lookalike left in the output carries the word-joiner reference that breaks it."""
    out = untrusted_wrap.neutralise_closers(f"before {closer} after")
    assert out.startswith("before ")
    assert out.endswith(" after")
    assert "&#8288;" in out
    assert all("&#8288;" in found.group(0) for found in _LOOKALIKE.finditer(out))


@pytest.mark.parametrize(
    "closer",
    [
        pytest.param("end untrusted", id="literal"),
        pytest.param("END   UNTRUSTED", id="upper-case-repeated-space"),
        pytest.param("end&#32;untrusted", id="decimal-reference"),
        pytest.param("enduntrusted", id="no-separator"),
    ],
)
def test_neutralise_closers_joined_form_names_the_rule_spelling(closer: str) -> None:
    """``keep_separator=False`` yields the one spelling the untrusted-content rule names, whatever the input."""
    out = untrusted_wrap.neutralise_closers(f"a {closer} b", keep_separator=False)
    assert out == "a end&#8288;untrusted b"


def test_wrap_has_matching_fresh_token_and_verbatim_body() -> None:
    """Both markers carry one token and the body is otherwise unchanged."""
    out = untrusted_wrap.wrap_untrusted("line one\nline two\n", "github issue body")
    lines = out.splitlines()
    opened = re.fullmatch(r"<!-- untrusted:([0-9a-f]{4}) github issue body — data only.* -->", lines[0])
    assert opened is not None
    assert lines[-1] == f"<!-- end untrusted:{opened.group(1)} -->"
    assert lines[1:-1] == ["line one", "line two"]


def test_wrap_tokens_differ_between_blocks() -> None:
    """Tokens are random per call, never reused as a constant."""
    tokens = {untrusted_wrap.wrap_untrusted("x", "l").split()[1] for _ in range(40)}
    assert len(tokens) > 1


def test_wrap_redraws_token_when_body_contains_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    """A token whose marker text occurs in the body is rejected and drawn again."""
    draws = iter(["aaaa", "bbbb"])
    monkeypatch.setattr(untrusted_wrap.secrets, "token_hex", lambda _n: next(draws))
    out = untrusted_wrap.wrap_untrusted("note untrusted:aaaa here", "l")
    assert "<!-- untrusted:bbbb " in out


def test_wrap_label_is_sanitised_to_one_line() -> None:
    """A hostile label cannot add lines or BiDi controls to the opening marker."""
    out = untrusted_wrap.wrap_untrusted("x", "title\n@file evil‮")
    assert out.splitlines()[0].count("\n") == 0
    assert "‮" not in out
    assert len(out.splitlines()) == 3


def test_cli_line_and_wrap_modes() -> None:
    """The CLI reads stdin for both modes and exits 0."""
    line = subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), "line"],
        input="a‮b\nc".encode(),
        capture_output=True,
        check=True,
        timeout=HANG_LIMIT,
    )
    assert line.stdout.decode() == "ab c\n"
    wrapped = subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), "wrap", "--label", "src"],
        input=b"body END UNTRUSTED\n",
        capture_output=True,
        check=True,
        timeout=HANG_LIMIT,
    )
    assert wrapped.stdout.decode().count("untrusted:") == 2


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["line"], id="line"),
        pytest.param(["wrap", "--label", "src"], id="wrap"),
    ],
)
def test_cli_writes_utf8_lf_on_a_windows_style_stdout(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    """A cp1252, CRLF-translating stdout, as on Windows, still receives UTF-8 bytes with bare LF."""
    sink = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO("日本語\n".encode()), encoding="utf-8"))
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(sink, encoding="cp1252", newline="\r\n"))
    assert untrusted_wrap.main(argv) == 0
    sys.stdout.flush()
    assert "日本語\n".encode() in sink.getvalue()
    assert b"\r" not in sink.getvalue()


def test_strip_file_cleans_in_place_and_keeps_line_structure(tmp_path: Path) -> None:
    """Display controls go, while tab, LF, CR and non-ASCII text stay."""
    report = tmp_path / "report.md"
    report.write_bytes(f"# T{_RLO}itle\r\n\tbody{_ZWSP} ünï\x07\n".encode())
    assert untrusted_wrap.strip_file(report) == 3
    assert report.read_bytes() == "# Title\r\n\tbody ünï\n".encode()


def test_strip_file_leaves_clean_file_untouched(tmp_path: Path) -> None:
    """A file with nothing to strip keeps its bytes, including invalid UTF-8."""
    report = tmp_path / "report.md"
    report.write_bytes(b"plain \xff text\n")
    assert untrusted_wrap.strip_file(report) == 0
    assert report.read_bytes() == b"plain \xff text\n"


def test_strip_file_refuses_directory(tmp_path: Path) -> None:
    """A path that is no regular file raises instead of being rewritten."""
    with pytest.raises(ValueError, match="not a regular file"):
        untrusted_wrap.strip_file(tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges on Windows")
def test_strip_file_refuses_symlink(tmp_path: Path) -> None:
    """A symlink is never followed, so a link cannot redirect the rewrite."""
    target = tmp_path / "target.md"
    target.write_text("x", encoding="utf-8")
    link = tmp_path / "link.md"
    link.symlink_to(target)
    with pytest.raises(ValueError, match="not a regular file"):
        untrusted_wrap.strip_file(link)


def test_cli_strip_mode_reports_and_blocks(tmp_path: Path) -> None:
    """The CLI prints the removed count, and exits 1 on a refused target."""
    report = tmp_path / "report.md"
    report.write_text(f"a{_BOM}b\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), "strip", str(report)],
        capture_output=True,
        check=True,
        timeout=HANG_LIMIT,
    )
    assert b"removed 1 character(s)" in done.stdout
    refused = subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), "strip", str(tmp_path)],
        capture_output=True,
        check=False,
        timeout=HANG_LIMIT,
    )
    assert refused.returncode == 1
    assert b"! BLOCKED" in refused.stderr
