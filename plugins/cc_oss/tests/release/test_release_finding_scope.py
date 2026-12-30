"""Pin how the release skill classes, waives and reports findings by their relation to the release."""

from pathlib import Path

import pytest
from _fence_harness import BASH, SESSION, FenceHarness, fence_containing

_RELEASE = Path(__file__).resolve().parents[2] / "skills/release"
_needs_bash = pytest.mark.skipif(BASH is None, reason="Release instructions require Bash.")


def _lines(relative: str) -> list[str]:
    """Return one release instruction file as lines."""
    return (_RELEASE / relative).read_text(encoding="utf-8").splitlines()


def _line(relative: str, prefix: str) -> str:
    """Return the one line of a release instruction file that opens with the prefix."""
    matches = [line for line in _lines(relative) if line.lstrip().startswith(prefix)]
    assert len(matches) == 1, f"{relative}: {len(matches)} lines open with {prefix!r}"
    return matches[0]


def _cells(row: str) -> list[str]:
    """Split a Markdown table row into trimmed cells."""
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def test_findings_table_has_one_row_per_release_relation() -> None:
    """Findings are reported by relation to the release, in exactly two rows and never by actor."""
    lines = _lines("SKILL.md")
    header = next(index for index, line in enumerate(lines) if line.startswith("| Scope | Findings"))
    end = next(index for index in range(header, len(lines)) if not lines[index].startswith("|"))

    assert [_cells(row)[0] for row in lines[header + 2 : end]] == ["Release scope", "Pre-existing"]


@pytest.mark.parametrize(
    ("prefix", "obligations"),
    [
        pytest.param(
            "- **Release scope**",
            ("worked at the published baseline", "a run at both refs"),
            id="regression-needs-proof",
        ),
        pytest.param(
            "- **Pre-existing**",
            ("Still unclear, or no comparison possible → pre-existing", "`unverified:`", "never blocking"),
            id="unproven-origin-recorded",
        ),
        pytest.param(
            "- **Shipped-dependency CVE**",
            ("release scope only as `new:`", "`lock-only:`", "`unclassified:`", "with complete range attribution"),
            id="shipped-dependency-cve",
        ),
        pytest.param(
            "- **Release text, corrected, never a finding**",
            ("no ID, severity or `save`", "no effect on the verdict"),
            id="release-text",
        ),
        pytest.param(
            "- A `critical`, `high` or `medium` release-scope finding",
            ("resolved, covered by a finding waiver or deferred", "A `low` one, nits included, is saved `deferred`"),
            id="low-does-not-block",
        ),
        pytest.param(
            "- **Two fix rounds, then a decision**",
            ("no further patch without the user's `release-settle` answer",),
            id="patches-on-patches",
        ),
        pytest.param(
            "- **Finding waiver**",
            ("only the user's explicit answer in this run", "`ANSWERED=<ID>`"),
            id="explicit-waiver",
        ),
        pytest.param(
            "- **Required gate failure",
            ("never offered for a finding waiver", "never deferred as pre-existing", "adds no stop"),
            id="required-gate",
        ),
        pytest.param("- A pre-existing finding", ("never changes the verdict and never blocks",), id="pre-existing"),
        pytest.param(
            "- A check that could not run",
            ("coverage gap, not a finding", "no finding waiver clears it"),
            id="incomplete-check",
        ),
        pytest.param(
            "- **Closing release-scope gate**",
            ("after their last artifact write", "`Waive`", "`Stop`", "not a pending version bump"),
            id="closing-gate",
        ),
    ],
)
def test_finding_rule_keeps_its_obligations(prefix: str, obligations: tuple[str, ...]) -> None:
    """Each class and waiver rule keeps the condition that stops a release finding from slipping through."""
    rule = _line("SKILL.md", prefix)

    assert [phrase for phrase in obligations if phrase not in rule] == []


@pytest.mark.parametrize(
    ("prefix", "kind", "treatment"),
    [
        pytest.param(
            "| CI `✗` with a failing required run on the release head",
            "required gate failure",
            "never offered for a finding waiver",
            id="ci-failing-on-release-head",
        ),
        pytest.param(
            "| CI `✗` with a failing optional run on the release head",
            "finding",
            "fixed or waived",
            id="ci-failing-optional-run-on-release-head",
        ),
        pytest.param(
            "| CI `✗` from failing runs on older commits", "finding", "→ pre-existing", id="ci-failing-on-older-commit"
        ),
        pytest.param("| Dependency CVEs `unclassified:`", "finding", "pre-existing", id="cve-with-unproven-origin"),
        pytest.param("| Dependency CVEs `⚠ P pre-existing`", "finding", "pre-existing", id="cve-predating-release"),
    ],
)
def test_audit_row_maps_to_finding_class(prefix: str, kind: str, treatment: str) -> None:
    """Audit readiness rows reach the class that decides whether they block."""
    _, row_kind, row_class = _cells(_line("templates/audit-checks.md", prefix))

    assert row_kind == kind
    assert treatment in row_class


@pytest.mark.parametrize(
    ("relative", "prefix", "placement"),
    [
        pytest.param("modes/prepare.md", "**Closing release-scope gate**", "before the Final HEAD check", id="prepare"),
        pytest.param("modes/release-draft-template.md", "**Human gate**", "closing release-scope gate", id="notes"),
    ],
)
def test_writing_mode_runs_closing_gate(relative: str, prefix: str, placement: str) -> None:
    """Findings first seen after the opening gate still get asked about before handover."""
    assert placement in _line(relative, prefix)


def _detect_migration_doc(tmp_path: Path, files: tuple[str, ...]) -> str:
    """Run the shipped migration-doc lookup over a repository holding the files and return the picked name."""
    repo = tmp_path / "repo"
    for name in files:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("notes\n", encoding="utf-8")
    harness = FenceHarness(tmp_path)
    setup = harness.tmpdir / f"release-setup-{SESSION}"
    setup.mkdir()
    (setup / "REPO_ROOT").write_text(repo.as_posix() + "\n", encoding="utf-8", newline="\n")

    completed = harness.run(fence_containing(_RELEASE / "modes/scope-validation.md", "MIGRATION_DOC=$(find"))

    assert completed.returncode == 0, completed.stderr
    picked = (harness.tmpdir / f"release-migration-doc-{SESSION}").read_text(encoding="utf-8").strip()
    return Path(picked).name if picked else ""


@_needs_bash
@pytest.mark.parametrize(
    ("files", "picked"),
    [
        pytest.param(("changelog/12.feature.md",), "", id="fragment-directory-only"),
        pytest.param(("changelog/12.feature.md", "MIGRATION.md"), "MIGRATION.md", id="fragment-directory-beside-doc"),
        pytest.param(("CHANGELOG.md",), "CHANGELOG.md", id="changelog-file"),
    ],
)
def test_migration_lookup_picks_files_only(tmp_path: Path, files: tuple[str, ...], picked: str) -> None:
    """A changelog fragment directory is never taken for a migration doc that cannot be searched."""
    assert _detect_migration_doc(tmp_path, files) == picked


@_needs_bash
def test_leftover_gate_without_version_exits_apart_from_hit_code(tmp_path: Path) -> None:
    """A scan that never ran exits 3, so it is not read as the scanner's exit 1 for found leftovers."""
    harness = FenceHarness(tmp_path)

    completed = harness.run(
        fence_containing(_RELEASE / "modes/prepare.md", "scan_unreleased_leftovers.py"), cwd=tmp_path
    )

    assert completed.returncode == 3, completed.stderr
    assert "BLOCKED" in completed.stderr


@pytest.mark.parametrize(
    ("relative", "prefix", "phrases"),
    [
        pytest.param(
            "modes/prepare.md",
            "**Triage gate**",
            ("before any write", "every open release-scope finding of `medium` or above"),
            id="before-first-write",
        ),
        pytest.param(
            "modes/prepare.md",
            "**Release-scope stop question**",
            ("the `critical` ones the Triage gate left", "It never lists a required gate failure"),
            id="later-stop",
        ),
        pytest.param(
            "modes/adversarial-review.md",
            "4. **False claims left after the loop**",
            ("only a `critical` or `high` one that could not be corrected is asked about",),
            id="draft-review",
        ),
    ],
)
def test_question_before_closing_gate_keeps_scope(relative: str, prefix: str, phrases: tuple[str, ...]) -> None:
    """Triage covers every finding known before the first write; later questions cover only what stops a step."""
    rule = _line(relative, prefix)

    assert [phrase for phrase in phrases if phrase not in rule] == []
