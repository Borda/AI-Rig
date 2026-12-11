"""Keep resolve QA state queries and decisions behind the Python commands."""

import re

import pytest
from _fence_harness import RESOLVE_MODES, bash_fences, fence_containing

_POLICY_FENCES = (
    ("lint-qa-gate.md", "BASE_REF_MERGE=$(git merge-base", "qa-scope"),
    ("lint-qa-gate.md", "qa-lint-result-$_ATTEMPT.json", "qa-commit-policy"),
    ("lint-qa-gate.md", 'qa-commit-message.txt" --files', "qa-commit-policy"),
    ("lint-qa-gate.md", '"$IMPL_DIR/full-suite.log"', 'suite-tree --run-dir "$IMPL_DIR" --phase capture'),
    ("lint-qa-gate.md", "the suite result cannot be recorded", 'suite-tree --run-dir "$IMPL_DIR" --phase record'),
    ("lint-qa-gate.md", "reusable_suite_pass:", 'suite-tree --run-dir "$IMPL_DIR" --phase resume'),
    ("lint-qa-gate.md", 'status: "skipped"', 'suite-tree --run-dir "$IMPL_DIR" --phase skip'),
    ("push.md", "WT_PUSH=", 'suite-tree --run-dir "$_IMPL_DIR" --phase push'),
    ("push.md", "candidate changed after push scope", 'suite-tree --run-dir "$IMPL_DIR" --phase push'),
    ("final-report.md", "final report being written", "qa-commit-policy"),
    ("final-report.md", "Caller had detached HEAD", "qa-commit-policy"),
)

_STEP_3D_GUARDS = {"dispatch-prelude.md", "dispatch-phase3.md", "dispatch-closeout.md"}
_SELECTION_GUARD = 'case "$COMMIT_MODE" in each|grouped|all|stage)'
_MODE_DATA_FENCES = (
    ("lint-qa-gate.md", "qa-commit-mode-answer.txt"),
    ("final-report.md", "append_resolution.py"),
)
_GIT_OPERATION = re.compile(r"\bgit (?=[\w-])")
_LINT_GIT_LINES = {
    '[ -n "$BASE_REF" ] && git check-ref-format --branch "$BASE_REF" >/dev/null 2>&1 '
    '|| { echo "! BLOCKED — BASE_REF sentinel missing or invalid; refusing vacuous QA range"; exit 1; }',
    'BASE_REF_MERGE=$(git merge-base HEAD "origin/$BASE_REF" 2>/dev/null)',
    "{ ! { IFS= read -r -d '' _TRACKED; } < <(git --literal-pathspecs ls-files -z -- \"$_FILE\") "
    '|| [ "$_TRACKED" != "${_FILE#./}" ]; }; }; then',
    # Step 9 binds its PR-code approval to the commit it is about to test
    'git rev-parse HEAD > "$IMPL_DIR/pr-code-rebind-head.txt" || { echo "! BLOCKED — could not read HEAD"; exit 1; }  '
    "# an answer block binds this commit",
    # a stale refusal is counted per commit, so Step 9 stops after the second
    'git rev-parse HEAD >> "$IMPL_DIR/final-gate-stale-heads.txt" '
    '|| { echo "! BLOCKED — could not record the stale refusal"; exit 1; }',
}
_RECORD_CALL = '"$PLUGIN_ROOT/bin/run_record.py" '


@pytest.mark.parametrize(
    ("mode", "marker", "command"),
    [
        pytest.param(mode, marker, command, id=f"{mode.removesuffix('.md')}-{marker}")
        for mode, marker, command in _POLICY_FENCES
    ],
)
def test_qa_decision_fence_calls_its_record_command(mode: str, marker: str, command: str) -> None:
    """Require the Python command at each scope, fix, suite, push and report decision site.

    Args:
        mode: Resolve mode containing the decision site.
        marker: Text identifying the shipped Bash fence.
        command: Record command that owns the decision.
    """
    fence = fence_containing(RESOLVE_MODES / mode, marker)
    assert _RECORD_CALL + command in fence
    assert "resolve-commit-mode-" not in fence
    assert ".commit_mode" not in fence


def test_lint_qa_fences_use_only_prompt_and_reviewed_path_git_queries() -> None:
    """Reserve direct Git calls for the prompt range and validation of a reviewed path."""
    source = bash_fences(RESOLVE_MODES / "lint-qa-gate.md")
    assert {line.strip() for fence in source for line in fence.splitlines() if _GIT_OPERATION.search(line)} == (
        _LINT_GIT_LINES
    )
    scope = fence_containing(RESOLVE_MODES / "lint-qa-gate.md", "BASE_REF_MERGE=$(git merge-base")
    assert "qa-suite-base" not in scope
    assert "qa-suite-scope" not in scope
    assert [line for line in scope.splitlines() if line.startswith("DOCS_ONLY=")] == [
        "DOCS_ONLY=$(jq -ber '.docs_only | tostring' <<< \"$_QA_SCOPE\") || exit $?"
    ]


def test_shell_mode_lists_are_step_3d_answer_guards() -> None:
    """Allow the selection guards in prelude, Phase 3 and closeout to check whether the user answered."""
    files = (path for path in RESOLVE_MODES.parent.rglob("*.md") if path.is_file())
    assert {path.name for path in files for fence in bash_fences(path) if _SELECTION_GUARD in fence} == _STEP_3D_GUARDS


def test_qa_fences_keep_the_raw_mode_only_for_answer_recording_and_attribution() -> None:
    """Keep raw mode data in the answer writer and resolution ledger outside the QA action cases."""
    paths = [RESOLVE_MODES / mode for mode in ("lint-qa-gate.md", "push.md", "final-report.md")]
    allowed = {fence_containing(RESOLVE_MODES / mode, marker) for mode, marker in _MODE_DATA_FENCES}
    assert {
        fence
        for path in paths
        for fence in bash_fences(path)
        if "resolve-commit-mode-" in fence or ".commit_mode" in fence or "$COMMIT_MODE" in fence
    } == allowed
    commit_sites = [
        fence_containing(RESOLVE_MODES / mode, marker)
        for mode, marker, command in _POLICY_FENCES
        if mode == "lint-qa-gate.md" and command == "qa-commit-policy"
    ]
    assert all(
        'case "$_POLICY" in\n    clean|stage) exit 0 ;;\n    commit) ;;\n    *)' in fence for fence in commit_sites
    )
