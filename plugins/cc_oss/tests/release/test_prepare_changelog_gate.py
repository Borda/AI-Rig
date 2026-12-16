"""Pin the release prepare scope gate to the changelog selected for stamping."""

from pathlib import Path

_MODES = Path(__file__).resolve().parents[2] / "skills/release/modes"


def test_prepare_rechecks_scope_on_changelog_selected_for_stamp() -> None:
    """Regather and either broken evidence link require scoped proposals before stamping the selected file."""
    lines = (_MODES / "prepare.md").read_text(encoding="utf-8").splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("**b. Audit changelog**"))
    end = next(index for index, line in enumerate(lines) if line.startswith("**c. Unreleased-leftover gate**"))
    phase = lines[start:end]
    reuse = next(line for line in phase if "Use Phase 1's work list only if" in line)
    assert "accepted `$GATHER_FILE`" in reuse
    assert "same target printed by the preflight" in reuse
    derive = next(line for line in phase if "After a regather or whenever either link is unestablished" in line)
    assert "the target changelog" in derive
    assert "Scope check" in derive
    assert "pinned `$RANGE`" in derive
    assert "against the preflight's `$CHANGELOG_FILE`" in derive

    gate = next(line for line in phase if "`critical` off-scope" in line)
    stamp = next(line for line in phase if "then stamp that section" in line)
    assert phase.index(derive) <= phase.index(gate) < phase.index(stamp)
    assert "stop before editing or stamping" in gate
    assert "Phase 1's BLOCKED instructions" in gate
    assert "Final HEAD check" in gate
    assert "`medium`" in gate
    assert "Release-scope gate" in gate
    assert "open release-scope findings" in gate
    assert "verified prior shipment" in gate

    audit = lines.index("### Audit")
    report = next(line for line in lines[audit:] if "If Phase 2b rebuilt the work list" in line)
    assert "fresh Scope check for the selected `$CHANGELOG_FILE`" in report
    assert "Print `BLOCKED` with the critical off-scope rows" in report


def test_scope_check_reads_resolved_changelog_history() -> None:
    """Scope classification uses the resolved file's released history to distinguish blockers from warnings."""
    lines = (_MODES / "changelog-audit-prompt.md").read_text(encoding="utf-8").splitlines()
    scope = next(line for line in lines if line.startswith("Scope check"))
    assert "verified prior shipment" in scope
    assert "Unreleased or an unverified version section" in scope
    assert 'flag `critical`, "off-scope:' in scope
    assert 'flag `medium`, "unreviewed branch merge:' in scope
