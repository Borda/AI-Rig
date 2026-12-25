"""Safety wording of both skill rosters: permissions, approval, leases and write scope.

Read from the on-disk ``SKILL.md`` files. Comparator helpers are exercised positively against the real skills and
negatively against synthetic fixtures; real plugin files are never mutated to prove the negative paths. Routing and
reporting prose is reviewed in the diff, not pinned here. Copy-sync facts (roster equality, the integration mode table,
NOT-for cross-references) belong to the repo-only ``check-codemap-skill-parity`` hook
(``scripts/check_codemap_skill_parity.py``).

Prose claims are checked on whitespace-collapsed text (``_flat`` lower-cases, ``_squash`` keeps case), so reflowing a
paragraph never breaks an assertion; code-shaped checks stay on single lines.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from fnmatch import fnmatchcase
from itertools import pairwise
from pathlib import Path

import pytest

_PLUGIN_ROOT = Path(__file__).resolve().parents[2]
_CLAUDE_SKILLS_DIR = _PLUGIN_ROOT / "claude-skills"
_CODEX_SKILLS_DIR = _PLUGIN_ROOT / "codex-skills"

_CLAUDE_QUERY_CURRENT_REPOSITORY_SNIPPETS = (
    "run every query from the caller's current repository",
    "codemap-py query --compact <subcommand> [arguments]",
    "do not `cd` into `$claude_plugin_root`",
)
_CLAUDE_QUERY_COMMAND_LITERAL = "codemap-py query --compact <subcommand> [arguments]"
_CLAUDE_QUERY_BASH_PATTERNS = (
    "codemap-py query:*",
    "*/bin/codemap-py* query:*",
)
_CLAUDE_QUERY_ALLOWED_TOOLS = "allowed-tools: Bash(codemap-py query:*), Bash(*/bin/codemap-py* query:*), Read, Write"


_RUNTIMES = [pytest.param(_CLAUDE_SKILLS_DIR, id="claude"), pytest.param(_CODEX_SKILLS_DIR, id="codex")]
_GATED_DISPATCH_SKILLS = ("scan-codebase", "query-code", "test-impact", "rename-refs")

# Executed forms of the ungated `scan-index`/`scan-query` compatibility aliases, which take
# no read/write lease and are removed no earlier than 1.0.0.  Prose *mentions* (a roster
# explaining why it avoids them) are deliberately not matched — only command positions are.
_UNGATED_ALIAS_INVOCATIONS = (
    re.compile(r'"\$(?:SQ|SCAN_BIN)"'),  # launcher held in a shell variable
    re.compile(r'bin/scan-(?:index|query)"?\s'),  # direct path execution
    re.compile(r"locate_scan_query\.py"),  # alias-locator helper
)


def _skill_path(runtime_dir: Path, skill_name: str) -> Path:
    """Return one roster skill's ``SKILL.md`` path."""
    return runtime_dir / skill_name / "SKILL.md"


def _skill_text(runtime_dir: Path, skill_name: str) -> str:
    """Return one roster skill's raw ``SKILL.md`` text."""
    return _skill_path(runtime_dir, skill_name).read_text(encoding="utf-8")


def _flat(text: str) -> str:
    """Lowercase and collapse whitespace for prose checks across line breaks.

    >>> _flat(" Read\\n  ONLY ")
    'read only'
    """
    return " ".join(text.lower().split())


def _squash(text: str) -> str:
    """Collapse whitespace but keep case, for code-shaped tokens that must match exactly.

    >>> _squash(" Read\\n  ONLY ")
    'Read ONLY'
    """
    return " ".join(text.split())


def _claude_query_current_repository_violations(skill_text: str) -> list[str]:
    """Return violations when the Claude query skill can leave the caller repository."""
    normalized = skill_text.lower()
    violations = [
        f"missing current-repository query contract: {snippet}"
        for snippet in _CLAUDE_QUERY_CURRENT_REPOSITORY_SNIPPETS
        if snippet.lower() not in normalized
    ]
    if re.search(r"(?m)^\s*cd\s+", skill_text):
        violations.append("forbidden current-directory change in query-code command")
    return violations


def _claude_query_frontmatter_violations(skill_text: str) -> list[str]:
    """Return violations when query-code can invoke arbitrary Bash instead of its read-only CLI surface.

    >>> _claude_query_frontmatter_violations("---\\nallowed-tools: Read\\n---")
    ['query-code must allow only the PATH or installed absolute `codemap-py query` launchers, Read, and Write']
    """
    frontmatter = skill_text.split("---", 2)[1]
    if _CLAUDE_QUERY_ALLOWED_TOOLS in frontmatter:
        return []
    return ["query-code must allow only the PATH or installed absolute `codemap-py query` launchers, Read, and Write"]


def _negated_status_reads(shell_text: str) -> list[str]:
    """Return ``if !`` lines whose next non-blank line prints ``$?`` — the status of the negation, not the command."""
    code_lines = [line for line in shell_text.splitlines() if line.strip()]
    return [
        first
        for first, second in pairwise(code_lines)
        if re.search(r"if !\s", first) and re.search(r"^\s*printf.*\$\?", second)
    ]


def _claim_rows(
    claim: str, surfaces: dict[str, Path], required: tuple[str, ...], forbidden: tuple[str, ...] = ()
) -> list:
    """Build one ``(path, required, forbidden)`` case per surface, with id ``<claim>-<surface>``."""
    return [pytest.param(path, required, forbidden, id=f"{claim}-{label}") for label, path in surfaces.items()]


def _skill_surfaces(skill_name: str) -> dict[str, Path]:
    """Map ``claude`` and ``codex`` to the skill's ``SKILL.md``."""
    return {
        "claude": _skill_path(_CLAUDE_SKILLS_DIR, skill_name),
        "codex": _skill_path(_CODEX_SKILLS_DIR, skill_name),
    }


_RENAME = _skill_surfaces("rename-refs")
_REPORT_WRITERS = {
    f"{runtime}-{skill}": _skill_path(runtime_dir, skill)
    for runtime, runtime_dir in (("claude", _CLAUDE_SKILLS_DIR), ("codex", _CODEX_SKILLS_DIR))
    for skill in ("test-impact", "rename-refs")
}

# Prose claims: lower-cased, whitespace-collapsed text must contain every ``required`` and no ``forbidden`` snippet.
_PROSE_CLAIMS = [
    *_claim_rows(
        "rename-never-applies-partial-caller-migration",
        _RENAME,
        ("stop before any source edit", "resolve every known caller before any source edit"),
        ("edit first 50 only", "warn/skip a caller absent", "warn and skip this caller"),
    ),
    *_claim_rows(
        "rename-keeps-preflight-without-arbitrary-stops",
        _RENAME,
        ("resolve every known caller before any source edit", "preserve", "uncommitted", "untracked", "non-git"),
        (">50 callers", "caller count > 50", "commit or stash", "require add/commit/stash"),
    ),
    *_claim_rows("report-paths-branch-scoped-never-overwritten", _REPORT_WRITERS, ("branch", "never overwrite")),
    *_claim_rows(
        "debrief-reads-anonymized-telemetry",
        {"claude": _skill_path(_CLAUDE_SKILLS_DIR, "debrief-coding")},
        ("tools*-anon.jsonl",),
        ("never anonymized",),
    ),
]

# Token claims: whitespace-collapsed text, case kept — code-shaped literals the skills must (not) contain verbatim.
_TOKEN_CLAIMS = [
    *_claim_rows(
        "integration-approval-names-plan-artifact",
        _skill_surfaces("integration"),
        ("SHA-256", "plan artifact"),
    ),
    *_claim_rows(
        "test-impact-parses-arguments-through-shlex-helper",
        {"claude": _skill_path(_CLAUDE_SKILLS_DIR, "test-impact")},
        ('parse_test_impact_args.py" --output-prefix "codemap-${_CM_PROJ}" --arguments="$ARGUMENTS"',),
        ("awk '{print $1}'",),
    ),
]


# --------------------------------------------------------------------------------------
# Prose and token claims — one case per (claim, surface).
# --------------------------------------------------------------------------------------


class TestSkillClaims:
    """Both rosters keep their approval, permission, write-scope and argument-handling rules."""

    @pytest.mark.parametrize(("path", "required", "forbidden"), _PROSE_CLAIMS)
    def test_prose_states_claim(self, path: Path, required: tuple[str, ...], forbidden: tuple[str, ...]) -> None:
        """The document states every required phrase and none of the forbidden ones, however the prose is wrapped.

        Each case is one safety claim on one runtime ``SKILL.md``, compared on lower-cased whitespace-collapsed text; a
        failure lists exactly which phrases are missing or present.
        """
        text = _flat(path.read_text(encoding="utf-8"))

        assert [snippet for snippet in required if snippet not in text] == []
        assert [snippet for snippet in forbidden if snippet in text] == []

    @pytest.mark.parametrize(("path", "required", "forbidden"), _TOKEN_CLAIMS)
    def test_text_contains_exact_tokens(
        self, path: Path, required: tuple[str, ...], forbidden: tuple[str, ...]
    ) -> None:
        """The skill contains every required code-shaped token and none of the forbidden ones, case-sensitively.

        Shell fragments and approval terms must match exactly; only whitespace is collapsed, so a reflow never matters
        but a changed spelling does.
        """
        text = _squash(path.read_text(encoding="utf-8"))

        assert [token for token in required if token not in text] == []
        assert [token for token in forbidden if token in text] == []

    @pytest.mark.parametrize("runtime_dir", _RUNTIMES)
    @pytest.mark.parametrize("skill_name", _GATED_DISPATCH_SKILLS)
    def test_gated_dispatch_drives_codemap_py_cli(self, runtime_dir: Path, skill_name: str) -> None:
        """Keep index/query work on the leased ``codemap-py`` CLI in both rosters, never the ungated aliases."""
        text = _skill_text(runtime_dir, skill_name)

        assert [p.pattern for p in _UNGATED_ALIAS_INVOCATIONS if p.search(text)] == []
        assert "codemap-py query" in text or "codemap-py index" in text

    @pytest.mark.parametrize(
        ("skill_name", "violations"),
        [
            # The command status is captured before branching, so a negated condition never reports its own ``$?``.
            pytest.param("scan-codebase", _negated_status_reads, id="scan-status-captured-before-branching"),
            # Installed-plugin execution never redirects structural queries into the plugin checkout.
            pytest.param(
                "query-code", _claude_query_current_repository_violations, id="query-runs-from-callers-repository"
            ),
            # query-code cannot rebuild indexes or use unrelated shell recovery commands.
            pytest.param("query-code", _claude_query_frontmatter_violations, id="query-bash-limited-to-query-cli"),
        ],
    )
    def test_claude_skill_passes_comparator(self, skill_name: str, violations: Callable[[str], list[str]]) -> None:
        """The shipped Claude skill trips none of the comparators that catch a past regression."""
        assert violations(_skill_text(_CLAUDE_SKILLS_DIR, skill_name)) == []

    def test_claude_query_permission_pattern_matches_the_literal_path_launcher(self) -> None:
        """Ensure the restricted Bash pattern admits the non-expanding primary command, and only query subcommands."""
        command_pattern = f"{_CLAUDE_QUERY_BASH_PATTERNS[0].removesuffix(':*')}*"

        assert fnmatchcase(_CLAUDE_QUERY_COMMAND_LITERAL, command_pattern)
        assert not fnmatchcase(_CLAUDE_QUERY_COMMAND_LITERAL.replace(" query ", " index "), command_pattern)


class TestComparatorsRejectRegressions:
    """Each claim comparator fails on the exact historical regression it exists to catch."""

    def test_current_repository_contract_rejects_plugin_root_directory_change(self) -> None:
        """Prove the launcher stays safe only while the caller repository remains the working directory."""
        stale = (
            'cd "$CLAUDE_PLUGIN_ROOT"\n"${CLAUDE_PLUGIN_ROOT:-plugins/codemap-py}/bin/codemap-py" query --compact rdeps '
            "package.module"
        )

        violations = _claude_query_current_repository_violations(stale)

        assert any("forbidden current-directory change" in violation for violation in violations)

    def test_frontmatter_rejects_unrestricted_bash(self) -> None:
        """Prove the frontmatter contract rejects the historical unrestricted Bash allowance."""
        stale = "---\nallowed-tools: Bash, Read, Write\n---\n"

        assert _claude_query_frontmatter_violations(stale) == [
            "query-code must allow only the PATH or installed absolute `codemap-py query` launchers, Read, and Write"
        ]

    def test_gated_dispatch_rejects_ungated_alias_call(self) -> None:
        """The dispatcher comparator rejects a launcher-variable call into the ungated alias."""
        stale = 'SQ=$(python3 bin/locate_scan_query.py)\n"$SQ" --timeout 20 find-symbol foo\n'

        assert [p.pattern for p in _UNGATED_ALIAS_INVOCATIONS if p.search(stale)] != []

    def test_negated_status_comparator_flags_status_of_the_test(self) -> None:
        """The negated-status comparator flags a printf of ``$?`` right after an ``if !`` line."""
        stale = 'if ! "$SCAN" --run; then\n  printf "rc=%s\\n" "$?"\nfi\n'

        assert _negated_status_reads(stale) == ['if ! "$SCAN" --run; then']
