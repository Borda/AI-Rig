"""Pin the ask, decision context and approval scope of the approval questions (git, push, gh-write, gh-run, gh-api).

The Claude rules (``git-commit.md``, ``public-github.md`` and ``communication.md``, each in its stub and ``_full/``
form) and the Codex native skill contract all describe the same approval questions. Each test reads the Markdown line by
line, so reflowing a paragraph never breaks an assertion.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _markdown_text import found, missing

_PLUGINS = Path(__file__).resolve().parents[3]
_RULES = _PLUGINS / "cc_foundry" / "rules"

#: Fragments every approval question's instruction paragraph must carry.
_INSTRUCTION_FRAGMENTS = (
    "multi-line plain text",
    "at most 1,500 characters",
    "exempt from the 6-line target",
    "no table, no fence",
    "one blank line before the last line, which states the ask",
    "Option descriptions carry what each answer does, one line each",
)
#: What the ``gh-run`` paragraph says about a file-backed input before the user approves it.
_FILE_INPUT_DISCLOSURE = [
    "`-F key=@file`",
    "has its full text shown without a fence as the last reply text before the question",
]
#: How the communication rule leaves approval questions their full scope and their own wording.
_QUESTION_EXEMPTION = [
    "`git-approve`, `git-push`, `gh-write`, `gh-run`, `gh-api` are exempt from the 6-line target and carry their scope",
    "`git-commit.md` / `public-github.md`",
]
_VARIANTS = pytest.mark.parametrize("variant", ["", "_full/"])
_QUESTION_CASES = [
    pytest.param(
        "git-commit.md",
        "git-approve",
        [
            "Subject: {subject}",
            "Diff: {file count}, {insertions} insertions, {deletions} deletions; files: {file names}",
            "Scope: one plain local commit; never push.",
            "Commit these changes to {branch}?",
        ],
        [
            "`Approve` = this commit only",
            "`Approve always` = the grant description required above, which must name "
            "`claude-git-approval.json` and its revocation command",
            "`Decline` = skip this commit.",
        ],
        id="local-commit",
    ),
    pytest.param(
        "git-commit.md",
        "git-push",
        [
            "HEAD: {HEAD}",
            "Commits: {count}; subjects (up to 5): {subjects}",
            "Command: {exact command}",
            "Not covered: force, delete, tags, other refs, other remotes, URLs.",
            "Push {branch} to {configured remote name}?",
        ],
        [
            "the current branch must appear verbatim in it",
            "`Approve` = one push of this branch at this HEAD to this remote; token valid 15 minutes",
            "`Decline` = skip this push",
        ],
        id="push",
    ),
    pytest.param(
        "public-github.md",
        "gh-write",
        [
            "Writes: {action, such as create, comment, edit or close; target}",
            "Body summary: {one-line summary}",
            "Command: `gh {exact arguments}`",
            "Run this write on {owner/repo}?",
        ],
        [
            "with no second command span",
            "`Approve` = run exactly this command once; token valid 15 minutes; read files re-hashed",
            "up to eight pending approvals per scope",
            "`Decline` = skip this write and cancel only a pending approval for this same question in this session.",
        ],
        id="github-write",
    ),
    pytest.param(
        "public-github.md",
        "gh-run",
        [
            "Runs: {action: dispatch, rerun or cancel; workflow or run id; target}",
            "Inputs: {ref and every -f/-F input, or none}",
            "Command: `gh {exact arguments}`",
            "Run this action on {owner/repo}?",
        ],
        [
            "with no second command span",
            "`Approve` = run exactly this command once; token valid 15 minutes; read files re-hashed; "
            "up to eight pending approvals per scope",
            "`Decline` = skip this run action and cancel only a pending approval for this same question in this session.",
        ],
        id="github-run",
    ),
    pytest.param(
        "public-github.md",
        "gh-api",
        [
            "Writes: {method and endpoint, or the GraphQL mutation; target}",
            "Body summary: {one-line summary of every field or the request body}",
            "Command: `gh {exact arguments}`",
            "Run this API call on {owner/repo}?",
        ],
        [
            "with no second command span",
            "`Approve` = run exactly this command once; token valid 15 minutes; read files re-hashed; "
            "up to eight pending approvals per scope",
            "`Decline` = skip this API call and cancel only a pending approval for this same question in this session.",
        ],
        id="github-api",
    ),
]


def _question(variant: str, rule: str, header: str) -> tuple[str, list[str]]:
    """Return the instruction paragraph after a rule's question marker, and the question's lines.

    The question block is the bullet list that follows the instruction paragraph; its bullet markers are removed.
    """
    text = (_RULES / f"{variant}{rule}").read_text(encoding="utf-8")
    marker = f"**{header} question text**"
    assert marker in text
    instructions, _, following = text.split(marker, 1)[1].partition("\n\n")
    block = following.split("\n\n", 1)[0].splitlines()
    assert all(line.startswith("- ") for line in block)
    return instructions, [line.removeprefix("- ") for line in block]


@_VARIANTS
@pytest.mark.parametrize(("rule", "header", "expected", "descriptions"), _QUESTION_CASES)
def test_approval_question_ends_with_ask_and_carries_scope(
    variant: str, rule: str, header: str, expected: list[str], descriptions: list[str]
) -> None:
    """Both rule variants end with the ask, keep scope in option descriptions and preserve rendering limits.

    The question reads as short fact lines followed by one sentence stating the ask, so the decision is the last thing
    read; what each answer does lives in the one-line option descriptions instead of repeating in the question body. The
    exact lines also pin the one command span of a GitHub question and the branch named in the push ask.
    """
    instructions, lines = _question(variant, rule, header)
    question = "\n".join(lines)
    assert missing(instructions, [*_INSTRUCTION_FRAGMENTS, *descriptions]) == []
    assert lines == expected
    assert lines[-1].endswith("?")
    assert not any(line.endswith("?") for line in lines[:-1])
    assert len(question) <= 1500
    assert "|" not in question
    assert "```" not in question


@_VARIANTS
def test_gh_write_batches_fit_the_host_and_drain_before_next_call(variant: str) -> None:
    """Every batch stacks at most four questions and releases its tokens before asking the next batch."""
    text = " ".join((_RULES / variant / "public-github.md").read_text(encoding="utf-8").split())
    fragments = [
        "at most four per call",
        "Spend or revoke the approved tokens from that call before asking the next batch",
    ]
    assert missing(text, fragments) == []
    assert found(text, ["back to back", "asked one at a time: ask, run it on `Approve`"]) == []


@pytest.mark.parametrize(
    ("relative", "opening", "fragments"),
    [
        pytest.param("public-github.md", "**gh-run approval**", _FILE_INPUT_DISCLOSURE, id="gh-run-input-stub"),
        pytest.param(
            "_full/public-github.md", "**CI run actions — `gh-run`.**", _FILE_INPUT_DISCLOSURE, id="gh-run-input-full"
        ),
        pytest.param(
            "public-github.md",
            "**gh-write approval**",
            [
                "every file-backed request body's full text",
                "`--body-file`",
                "`--input`",
                "`-F key=@file`",
                "no invisible or control characters",
            ],
            id="gh-write-file-backed-body",
        ),
        pytest.param(
            "_full/git-commit.md",
            "- **Self-grant block",
            ["`claude-push-run-approval.json`", "`<record>.slot-<hash>`", "`<record>.spent-lock`"],
            id="push-run-record-files",
        ),
        pytest.param(
            "_full/git-commit.md",
            "**git-push question text**",
            ["up to eight pending approvals per scope", "cancel only a pending approval for this same question"],
            id="push-token-bounds",
        ),
    ],
)
def test_approval_paragraph_states_its_safeguard(relative: str, opening: str, fragments: list[str]) -> None:
    """The paragraph that owns an approval duty states it: file content shown first, record files, token bounds.

    The token digests every file the command names, so the user must see that content before approving it.
    """
    lines = (_RULES / relative).read_text(encoding="utf-8").splitlines()
    assert missing(next(line for line in lines if line.startswith(opening)), fragments) == []


@pytest.mark.parametrize(
    ("relative", "fragments"),
    [
        pytest.param("communication.md", _QUESTION_EXEMPTION, id="scope-exemption-stub"),
        pytest.param("_full/communication.md", _QUESTION_EXEMPTION, id="scope-exemption-full"),
        pytest.param(
            "_full/communication.md",
            ["A command the user must approve stays in the question text as an inline code span"],
            id="command-stays-in-question",
        ),
        pytest.param("_full/public-github.md", ["no invisible or control characters"], id="visible-command-text"),
    ],
)
def test_rule_keeps_approval_scope_visible(relative: str, fragments: list[str]) -> None:
    """Short-question guidance cannot shorten approval scope, hide the command or take ownership of the wording."""
    assert missing((_RULES / relative).read_text(encoding="utf-8"), fragments) == []


@pytest.mark.parametrize(
    ("scope", "header", "options"),
    [
        pytest.param("local-git-non-destructive", "git-approve", "Approve, Approve always, Decline", id="local-git"),
        pytest.param("push-once", "git-push", "Approve, Decline", id="push"),
        pytest.param("push-run", "git-push-run", "Approve, Decline", id="push-run"),
        pytest.param("gh-write-once", "gh-write", "Approve, Decline", id="gh-write"),
        pytest.param("gh-run-once", "gh-run", "Approve, Decline", id="gh-run"),
        pytest.param("gh-api-once", "gh-api", "Approve, Decline", id="gh-api"),
    ],
)
def test_codex_scope_table_has_one_row_per_scope(scope: str, header: str, options: str) -> None:
    """Every Claude approval scope has a row in the Codex mirror with its question header and options.

    The mirror says it follows the scope table, so a scope missing from it, or a row naming other options, leaves Codex
    readers with a contract that differs from what the Claude hooks enforce.
    """
    text = (_PLUGINS / "codex-rig" / "shared" / "native-skill-contract.md").read_text(encoding="utf-8")
    rows = [line for line in text.splitlines() if line.startswith("| ") and f"(`{scope}`)" in line]
    assert len(rows) == 1, f"expected one row for {scope}, found {len(rows)}"
    cells = [cell.strip() for cell in rows[0].split(" | ")]
    assert cells[1] == f"`{header}`: {options}"


def test_codex_local_commit_question_keeps_host_specific_grant() -> None:
    """Codex opens with the same ask but keeps scope lines in the body because its disclosure precedes choices.

    The Codex contract differs on purpose from the Claude rules: scope sits in the question body and the grant file is
    ``codex-git-approval.json``, revocable with a shell command.
    """
    text = (_PLUGINS / "codex-rig" / "shared" / "native-skill-contract.md").read_text(encoding="utf-8")
    section = text.split("### Local Git approval grant\n", 1)[1].split("\n### ", 1)[0]
    assert (
        missing(
            section,
            [
                "**Local-commit question text**",
                "- Commit these changes to {branch}?",
                "one blank line before the last line, which states the ask",
                "Subject: {subject}",
                "Diff: {file count}, {insertions} insertions, {deletions} deletions; files: {file names}",
                "Scope: one plain local commit; never push.",
                "Approve = this commit only.",
                "every worktree of this project and in later sessions",
                'revoke with rm "$(git rev-parse --git-common-dir)/codex-git-approval.json".',
                "Decline = skip this commit and leave its changes unstaged. Future commits follow the usual approval rules.",
                "at most 1,500 characters",
            ],
        )
        == []
    )
