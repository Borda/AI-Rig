"""Keep foundry:challenger usable as the adversarial loop's reviewer: a round must fold into the loop table."""

import itertools
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import adversarial_loop
import pytest
from _limits import HANG_LIMIT
from _markdown_text import flat_text

_PLUGINS = Path(__file__).resolve().parents[2]
_CHALLENGER = "cc_foundry/agents/challenger.md"
_LOOP_RULE = "cc_foundry/rules/_full/adversarial-loop.md"


def _find_bash() -> str | None:
    """Find a working Bash, preferring Git Bash to the Windows WSL launcher."""
    roots = (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles(x86)"))
    candidates = [str(Path(root) / "Git" / sub / "bash.exe") for root in roots if root for sub in ("bin", "usr/bin")]
    if found := shutil.which("bash"):
        candidates.append(found)
    for candidate in candidates:
        try:
            probe = subprocess.run([candidate, "-c", "printf ok"], capture_output=True, text=True, timeout=HANG_LIMIT)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout == "ok":
            return candidate
    return None


_BASH = _find_bash()
_skip_bash_unavailable = pytest.mark.skipif(_BASH is None, reason="working bash not available")


def _claude_resolver() -> str:
    """Return the ledger-checker resolver command exactly as the loop rule prints it for Claude."""
    line = next(
        line for line in (_PLUGINS / _LOOP_RULE).read_text(encoding="utf-8").splitlines() if '`_AL="$(ls -td' in line
    )
    return "_AL=" + line.split("`_AL=", 1)[1].split("`", 1)[0]


@pytest.fixture
def loop_ledger(tmp_path: Path) -> Path:
    """Write a minimal valid loop ledger header and return its path."""
    header = {
        "schema_version": 2,
        "implementation_author": "lead",
        "current_snapshot": {"revision": "HEAD", "diff_digest": "0" * 64},
    }
    ledger = tmp_path / "loop-ledger.json"
    ledger.write_text(json.dumps(header), encoding="utf-8")
    return ledger


def test_challenger_tier_table_matches_the_loop_checker() -> None:
    """The challenger's mapping table names exactly the tiers the loop checker scores.

    The challenger's own Blocker/Concern/Nitpick scale has no weight in the loop score. A tier missing from the table,
    or one the checker does not know, leaves a completed round without a valid score.
    """
    lines = (_PLUGINS / _CHALLENGER).read_text(encoding="utf-8").splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("| `security` |"))
    rows = itertools.takewhile(lambda line: line.startswith("| `"), lines[start:])
    assert [row.split("`")[1] for row in rows] == list(adversarial_loop._TIERS)


_QUOTA_LOOP_SITES = [
    "cc_foundry/rules/quality-gates.md",
    "cc_develop/rules/quality-gates.md",
    "cc_research/rules/quality-gates.md",
    "cc_oss/rules/quality-gates.md",
]


def _quota_loop_rule(relative: str) -> list[str]:
    """Return the loop rule's Codex quota stop: its lead line and the bullet lines that follow it."""
    lines = (_PLUGINS / relative).read_text(encoding="utf-8").splitlines()
    lead = next(index for index, line in enumerate(lines) if line.startswith("Codex quota stop:"))
    rest = itertools.dropwhile(lambda line: not line.strip(), lines[lead + 1 :])
    return [lines[lead], *itertools.takewhile(lambda line: line.startswith("- "), rest)]


@pytest.mark.parametrize(
    "needles",
    [
        pytest.param(
            ('"codex_blocked": "quota"', "harness-classified `quota-exhausted`", "rest of that loop"), id="trigger"
        ),
        pytest.param(
            ("`--no-codex`", "every later `foundry:challenger` dispatch", "`bridge:review` route"), id="route"
        ),
        pytest.param(("no later security-filter review", "never PASS", "wait for the quota reset"), id="filter"),
        pytest.param(("not re-dispatched", "no brief removes a quota stop"), id="no-redispatch"),
        pytest.param(("reviewer route limits", "`loop-report.md`"), id="route-limits"),
        pytest.param(
            ("`⚠ codex-blocked:quota`", "only when the dispatch demanded no envelope", "first non-blank line"),
            id="report-line-only-without-envelope",
        ),
        pytest.param(
            ("envelope, when present, decides alone", '"codex_blocked": "quota"', "`⚠ codex-blocked:quota`"),
            id="envelope-decides-alone",
        ),
        pytest.param(
            ("first non-blank line under `## Codex Cross-Check`", "first such heading outside any code fence"),
            id="first-unfenced-heading",
        ),
        pytest.param(("Field absent", "apply unchanged"), id="absent-unchanged"),
    ],
)
def test_loop_rule_stops_codex_after_a_quota_signal(needles: tuple[str, ...]) -> None:
    """A loop whose challenger reports a Codex quota stop sends no further Codex call for the rest of that loop.

    Each round's challenger runs its own Codex cross-check, and a quota-hit round still returns a Claude-only
    deliverable, so without this rule every later round spends one doomed Codex call. Foundry's copy is read here; the
    byte comparison below holds the other plugins to it.
    """
    assert any(all(needle in line for needle in needles) for line in _quota_loop_rule(_QUOTA_LOOP_SITES[0]))


def _quota_loop_slice(relative: str) -> str:
    """Return the loop quota stop's raw text from its lead line through its last bullet, line endings and blanks
    kept."""
    lines = (_PLUGINS / relative).read_bytes().decode("utf-8").splitlines(keepends=True)
    lead = next(index for index, line in enumerate(lines) if line.startswith("Codex quota stop:"))
    end = lead + 1
    while end < len(lines) and not lines[end].strip():
        end += 1
    while end < len(lines) and lines[end].startswith("- "):
        end += 1
    return "".join(lines[lead:end])


@pytest.mark.parametrize("relative", _QUOTA_LOOP_SITES[1:])
def test_loop_quota_rule_copies_are_byte_identical(relative: str) -> None:
    """Every plugin's copy of the loop quota stop matches foundry's canonical copy byte for byte.

    Four rule files carry the same paragraph, one complete rule per plugin, so each plugin's standalone install keeps
    it; the sibling deltas leave it out because they are installed only beside foundry's copy (see
    ``tests/rules/test_delta_dedupe_contract.py``). Needle checks alone let a copy drift in wording the needles do not
    cover. Comparing the raw lead-through-last-bullet slice, blank lines and line endings included, names the drifted
    file and shows the differing line.
    """
    assert _quota_loop_slice(relative) == _quota_loop_slice(_QUOTA_LOOP_SITES[0])


@pytest.mark.parametrize(
    "clause",
    [
        pytest.param("still needs any approval its route requires", id="redispatch-keeps-approval"),
        pytest.param("never spend the re-dispatch on the same write under another name", id="no-rename-retry"),
    ],
)
def test_loop_rule_redispatch_stays_inside_granted_authority(clause: str) -> None:
    """A second reviewer dispatch neither skips an approval nor repeats a refused write under another name."""
    assert clause in flat_text(_PLUGINS, _LOOP_RULE)


@pytest.mark.parametrize("plugin", ["cc_foundry", "cc_oss", "cc_develop", "cc_research"])
def test_claude_loop_checker_runs_standalone(plugin: str, loop_ledger: Path) -> None:
    """Each Claude plugin's copy of the loop checker validates a ledger without the Codex plugin installed.

    The rule tells Claude loops to run a byte-identical copy; a copy that imported a Codex-only module would fail where
    it is the only checker available.
    """
    script = _PLUGINS / plugin / "bin" / "adversarial_loop.py"
    result = subprocess.run(
        [sys.executable, str(script), "--ledger", str(loop_ledger)], capture_output=True, text=True, timeout=HANG_LIMIT
    )
    assert json.loads(result.stdout)["status"] != "invalid", result.stdout + result.stderr


@pytest.mark.parametrize("plugin", ["cc_foundry", "cc_oss", "cc_develop", "cc_research"])
@pytest.mark.parametrize(
    ("evidence", "expected_status", "expected_codes"),
    [
        pytest.param(["found: wrong", "evidence: proof", "why: consequence"], 0, [], id="entries-present"),
        pytest.param(
            ["plain prose evidence"],
            1,
            ["finding-missing-found", "finding-missing-evidence", "finding-missing-why"],
            id="entries-absent",
        ),
    ],
)
def test_claude_loop_checker_enforces_schema_three_finding_entries(
    plugin: str, loop_ledger: Path, evidence: list[str], expected_status: int, expected_codes: list[str]
) -> None:
    """Each Claude plugin's loop checker accepts a schema-3 ledger whose findings carry found, evidence and why.

    A finding without the three entries is refused with one code per missing entry, so a reviewer round recorded by any
    plugin's copy folds into the same ledger contract.
    """
    header = json.loads(loop_ledger.read_text(encoding="utf-8")) | {"schema_version": 3}
    loop_ledger.write_text(json.dumps(header), encoding="utf-8")
    finding = {
        "signature": "boundary",
        "tier": "high",
        "structural": False,
        "disposition": "open",
        "evidence": evidence,
    }
    record = {
        "index": 1,
        "reviewer": {"identity": "reviewer", "independent": True},
        "snapshot": {"revision": "HEAD", "diff_digest": "0" * 64},
        "report_path": "review.md",
        "findings": [finding],
    }
    loop_ledger.with_name("loop-rounds.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8", newline="\n")
    script = _PLUGINS / plugin / "bin" / "adversarial_loop.py"

    result = subprocess.run(
        [sys.executable, str(script), "--ledger", str(loop_ledger)], capture_output=True, text=True, timeout=HANG_LIMIT
    )

    assert result.returncode == expected_status, result.stdout + result.stderr
    for code in expected_codes:
        assert code in result.stderr, result.stderr


@pytest.mark.parametrize("plugin", ["cc_foundry", "cc_oss", "cc_develop", "cc_research"])
def test_claude_loop_checker_reconciles_from_identical_copy(plugin: str, loop_ledger: Path) -> None:
    """Every standalone installed checker emits reconciled progress from the canonical implementation."""
    finding = {"signature": "boundary", "tier": "security", "structural": False, "evidence": ["invariant: boundary"]}
    record = {
        "index": 1,
        "reviewer": {"identity": "reviewer", "independent": True},
        "snapshot": {"revision": "HEAD", "diff_digest": "0" * 64},
        "report_path": "review.md",
        "findings": [finding | {"disposition": "open"}],
    }
    closed = finding | {"disposition": "verified-fixed"}
    records = [record, record | {"index": 2, "findings": [closed]}]
    loop_ledger.with_name("loop-rounds.jsonl").write_text(
        "".join(json.dumps(item) + "\n" for item in records), encoding="utf-8", newline="\n"
    )
    script = _PLUGINS / plugin / "bin/adversarial_loop.py"

    result = subprocess.run(
        [sys.executable, str(script), "--ledger", str(loop_ledger), "--progress"],
        capture_output=True,
        text=True,
        timeout=HANG_LIMIT,
    )

    assert script.read_bytes() == (_PLUGINS / "codex-rig/shared/adversarial_loop.py").read_bytes()
    assert result.returncode == 0, result.stderr
    assert "Reconciliation round 2: all tiers: previous open 1 -> verified-fixed 1" in result.stderr
    assert result.stderr.count("carried 0 + repeat route 0 + new 0 = open now 0") == 2


@_skip_bash_unavailable
def test_loop_rule_claude_command_resolves_without_plugin_root(tmp_path: Path, loop_ledger: Path) -> None:
    """The rule's Claude ledger command finds a checker when no plugin-root variable is set.

    A rule file gets no plugin-root substitution and the Bash tool exports none, so a command built on that variable
    named ``/bin/adversarial_loop.py`` and exited 2, leaving the loop ledger-less. The resolver line is run as the rule
    prints it, from the source tree with an empty home, so only its fallback can supply the checker.
    """
    env = {key: value for key, value in os.environ.items() if key != "CLAUDE_PLUGIN_ROOT"} | {"HOME": str(tmp_path)}
    script = f'{_claude_resolver()}; python "$_AL" --ledger "{loop_ledger.as_posix()}"'
    result = subprocess.run(
        [_BASH, "-c", script], cwd=_PLUGINS.parent, env=env, capture_output=True, text=True, timeout=HANG_LIMIT
    )
    assert json.loads(result.stdout)["status"] != "invalid", result.stdout + result.stderr


def _install_checker(checker: Path, mtime: int) -> None:
    """Place an installed checker copy in a fake plugin cache with a fixed modification time."""
    checker.parent.mkdir(parents=True)
    checker.write_text("", encoding="utf-8")
    os.utime(checker, (mtime, mtime))


@_skip_bash_unavailable
def test_loop_rule_claude_command_skips_orphaned_cache_copy(tmp_path: Path) -> None:
    """The rule's Claude resolver takes the newest installed checker whose version directory is not orphaned.

    The rule ships unchanged in four plugins, so it resolves any plugin's byte-identical copy by modification time. A
    version Claude Code has marked ``.orphaned_at`` is no longer installed, and a newest-first pick that ignored the
    marker ran it whenever it was touched last. The resolver line is run as the rule prints it against a fake cache.
    """
    cache = tmp_path / ".claude" / "plugins" / "cache" / "borda-ai-rig"
    _install_checker(cache / "oss" / "0.53.0" / "bin" / "adversarial_loop.py", 1_000_000_000)
    _install_checker(cache / "foundry" / "0.71.0" / "bin" / "adversarial_loop.py", 2_000_000_000)
    (cache / "foundry" / "0.71.0" / ".orphaned_at").write_text("1", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if key != "CLAUDE_PLUGIN_ROOT"} | {
        "HOME": tmp_path.as_posix()
    }

    result = subprocess.run(
        [_BASH, "-c", f'{_claude_resolver()}; printf "%s" "$_AL"'],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=HANG_LIMIT,
    )

    assert result.stdout.endswith("/oss/0.53.0/bin/adversarial_loop.py"), result.stdout + result.stderr
