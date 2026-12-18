"""Verify that release setup and classification bind baseline evidence to the same invocation."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest import mock

import pytest
import release_setup as rs
from _skill_source import read_skill_source
from _text_io import bash_blocks

_SIGNATURE = "published-baseline-bound-to-invocation"
_MODES = Path(rs.__file__).resolve().parents[1] / "skills" / "release" / "modes"


@pytest.mark.parametrize(
    ("next_commit", "expected"),
    [
        pytest.param("b" * 40, "b" * 40 + "\n", id="next-tag-resolves"),
        pytest.param(None, "\n", id="next-tag-disappears-before-pinning"),
    ],
)
@mock.patch.object(rs, "resolve_plugin_dir", autospec=True, return_value=(str(_MODES.parent), 3))
def test_same_session_setup_keeps_each_baseline_with_its_invocation(
    mock_resolve_plugin_dir: mock.Mock,
    tmp_sentinels: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    next_commit: str | None,
    expected: str,
) -> None:
    """Keep the first handle readable and never let it fill an unresolved second baseline."""
    root = tmp_sentinels
    git = str(root / "fake-git")
    branch = "stable"
    tag = "v1.0.0"
    first_commit = "a" * 40
    commit: str | None = first_commit

    def run_command(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[bytes]:
        """Return synthetic repository facts and round-trip native paths without external executables."""
        if Path(argv[0]).stem == "cygpath" and argv[1] == "-u":
            return subprocess.CompletedProcess(argv, 0, stdout=Path(argv[2]).as_posix().encode())
        assert argv[0] == git, _SIGNATURE
        args = tuple(argv[1:])
        if args[:2] == ("describe", "--tags"):
            return subprocess.CompletedProcess(argv, 0, stdout=tag.encode())
        outputs = {
            ("rev-parse", "--show-toplevel"): str(root),
            ("branch", "--show-current"): branch,
            ("tag", "--list", "--sort=-v:refname"): "",
            ("rev-parse", "--verify", "--quiet", "--end-of-options", f"refs/tags/{tag}^{{commit}}"): commit,
        }
        assert args in outputs, f"{_SIGNATURE}: unexpected command {args!r}"
        value = outputs[args]
        return subprocess.CompletedProcess(argv, int(value is None), stdout=(value or "").encode())

    monkeypatch.setattr(rs, "find_on_path", lambda _name: git)
    monkeypatch.setattr(rs, "run_bounded", run_command)

    assert rs.main([]) == 0, _SIGNATURE
    first_output = capsys.readouterr().out.strip()
    setup_dir = root / "release-setup-shared"
    legacy = setup_dir / "BASELINE_REF"
    legacy.write_text(first_commit + "\n", encoding="utf-8")

    branch, tag, commit = "main", "v2.0.0", next_commit
    assert rs.main([]) == 0, _SIGNATURE
    second_output = capsys.readouterr().out.strip()

    assert first_output.startswith("BASELINE_FILE="), _SIGNATURE
    assert second_output.startswith("BASELINE_FILE="), _SIGNATURE
    first = Path(first_output.removeprefix("BASELINE_FILE="))
    second = Path(second_output.removeprefix("BASELINE_FILE="))
    assert len({first, second, legacy}) == 3, _SIGNATURE
    assert first.parent == second.parent == setup_dir, _SIGNATURE
    assert first.is_file(), _SIGNATURE
    assert first.read_text(encoding="utf-8") == first_commit + "\n", _SIGNATURE
    assert second.is_file(), _SIGNATURE
    assert second.read_text(encoding="utf-8") == expected, _SIGNATURE


def test_classification_consumes_the_current_setup_handle() -> None:
    """Require the handoff before classification and make its resolver read the invocation's file."""
    scope = read_skill_source(_MODES / "scope-validation.md").splitlines()
    classify = scope.index("## Classify each change") if "## Classify each change" in scope else -1
    truth = scope.index("## Truth check") if "## Truth check" in scope else -1
    assert 0 <= classify < truth, _SIGNATURE
    assert any(
        line.startswith("Pass the `BASELINE_FILE` literal")
        and "this invocation's Shared setup" in line
        and "Execute the block before applying" in line
        for line in scope[classify + 1 : truth]
    ), _SIGNATURE

    mode = read_skill_source(_MODES / "classify-truth-check.md").splitlines()
    resolve = next(
        (i for i, line in enumerate(mode) if line.startswith("**Resolve the published baseline**")),
        -1,
    )
    assert resolve >= 0, _SIGNATURE
    blocks = bash_blocks("\n".join(mode[resolve + 1 :]))
    assert blocks, _SIGNATURE
    commands = [line.strip() for line in blocks[0].splitlines() if line.strip() and not line.lstrip().startswith("#")]
    assert len(commands) == 2, _SIGNATURE
    read, publish = commands
    assert read.startswith("IFS= read -r BASELINE_REF "), _SIGNATURE
    assert read.endswith('< "${BASELINE_FILE:-}" || BASELINE_REF=""'), _SIGNATURE
    assert publish == "printf 'BASELINE_REF=%s\\n' \"$BASELINE_REF\"", _SIGNATURE
