"""Check that each executable release fence has its own shell inputs."""

import re
from pathlib import Path

import pytest
from _text_io import bash_blocks

_RELEASE = Path(__file__).resolve().parents[2] / "skills/release"
_HOST = {"ARGUMENTS", "BASH_REMATCH", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PLUGIN_ROOT", "PPID", "TMPDIR"}
# These inputs are explicitly bound in the instructions next to their consumers.
_PLACEHOLDERS = {
    "modes/adversarial-review.md": {"BASELINE_FILE"},
    "modes/audit.md": {"BASELINE_FILE"},
    "modes/classify-truth-check.md": {"BASELINE_FILE", "REF", "SYMBOL", "PUBLIC_PATH"},
    "modes/delegation.md": {"BASELINE_FILE", "EXPECTED_GATHER_FILE"},
    "modes/prepare.md": {"BASELINE_FILE", "EXPECTED_GATHER_FILE"},
    "templates/gather-prompt.md": {"REF", "SYMBOL", "PUBLIC_PATH"},
}
_NAME = r"[a-zA-Z_][a-zA-Z_0-9]*"
_REFERENCE = re.compile(rf"(?<!\\)\$(?:\{{[!#]?)?({_NAME})")
_QUOTED_OR_COMMENT = re.compile(r"""\\.|"[^"\\]*(?:\\.[^"\\]*)*"|'[^']*'|(?<!\S)#[^\n]*""")
_ASSIGNMENT = re.compile(rf"(?:^|[\s;(&|])({_NAME})\+?=(?!=)")
_LOOP = re.compile(rf"\bfor\s+({_NAME})\s+in\b")
_READ = re.compile(rf"\bread(?: +-[a-zA-Z]+)*((?: +{_NAME})+)")
_CONDITIONAL_BIND = re.compile(rf'\[ -n "\$(?:\{{)?({_NAME})(?::-\}})?" \] \|\| (?:IFS= read -r \1\b|\1=)')


def _unbound(block: str, inputs: set[str]) -> set[str]:
    """Find named expansions without a local assignment, read, loop binding or declared input."""
    expansions = _QUOTED_OR_COMMENT.sub(
        lambda match: match[0] if match[0].startswith('"') else " " * len(match[0]), block
    )
    commands = _QUOTED_OR_COMMENT.sub(lambda match: " " * len(match[0]), block)
    bindings: dict[str, int] = {}
    for pattern in (_ASSIGNMENT, _LOOP, _READ):
        for match in pattern.finditer(commands):
            for name in match[1].split():
                bindings[name] = min(bindings.get(name, len(block)), match.start(1))
    # A presence test can immediately fall back to reading or assigning the same variable.
    for match in _CONDITIONAL_BIND.finditer(expansions):
        bindings[match[1]] = min(bindings.get(match[1], len(block)), match.start())
    return {
        match[1]
        for match in _REFERENCE.finditer(expansions)
        if match[1] not in inputs and match.start() < bindings.get(match[1], len(block))
    }


@pytest.mark.parametrize(
    "path",
    [pytest.param(path, id=path.relative_to(_RELEASE).as_posix()) for path in sorted(_RELEASE.rglob("*.md"))],
)
def test_release_fences_bind_every_shell_input(path: Path) -> None:
    """Each executable Bash fence must bind its own variables before relying on them."""
    inputs = _HOST | _PLACEHOLDERS.get(path.relative_to(_RELEASE).as_posix(), set())
    blocks = bash_blocks(path.read_text(encoding="utf-8"))
    missing = {number: names for number, block in enumerate(blocks, 1) if (names := _unbound(block, inputs))}

    assert not missing, f"{path.name} has unbound shell inputs by fence number: {missing}"


def test_shell_input_guard_rejects_late_binding() -> None:
    """A later assignment cannot satisfy a read in an earlier command."""
    block = 'printf "%s\\n" "$LATE"\nLATE=value\n'

    assert _unbound(block, set()) == {"LATE"}
