"""Keep foundry:challenger usable as the adversarial loop's reviewer: a round must fold into the loop table."""

import functools
import itertools
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _markdown_text import flat_text

_PLUGINS = Path(__file__).resolve().parents[2]
_CHALLENGER = "cc_foundry/agents/challenger.md"
_LOOP_RULE = "cc_foundry/rules/_full/adversarial-loop.md"


_flat = functools.partial(flat_text, _PLUGINS)


def _find_bash() -> str | None:
    """Find a working Bash, preferring Git Bash to the Windows WSL launcher."""
    roots = (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles(x86)"))
    candidates = [str(Path(root) / "Git" / sub / "bash.exe") for root in roots if root for sub in ("bin", "usr/bin")]
    if found := shutil.which("bash"):
        candidates.append(found)
    for candidate in candidates:
        try:
            probe = subprocess.run([candidate, "-c", "printf ok"], capture_output=True, text=True, timeout=30)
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


@pytest.mark.parametrize(
    "clause",
    [
        pytest.param("never `run_in_background`", id="foreground-only"),
        pytest.param("Final reply = deliverable", id="inline-delivery"),
        pytest.param("Never send the report or envelope through SendMessage", id="no-sendmessage-envelope"),
        pytest.param("never author candidate bypass strings", id="generator-not-author"),
        pytest.param('"status": "blocked"', id="blocked-envelope"),
        pytest.param("Never report PASS for a search that did not run", id="no-false-pass"),
        pytest.param("the open-ended search runs in Codex, never in your own reply", id="codex-runs-filter-search"),
        pytest.param("A filter review needs Codex: ignore `--no-codex` for it", id="filter-review-keeps-codex"),
        pytest.param("tagged `source: codex` or `source: generator`", id="codex-candidates-counted"),
        pytest.param('"reason": "codex-unavailable"', id="codex-unavailable-blocks"),
        pytest.param("a skipped or failed cross-check is stated, never omitted", id="codex-section-always"),
        pytest.param("tools: Read, Write, Grep, Glob, Bash, Skill", id="skill-tool-for-bridge"),
        pytest.param("One bounded call, never the whole target", id="codex-call-scoped"),
        pytest.param('args="--effort medium --timeout-seconds 230 --task-file <that path>"', id="codex-call-budgeted"),
        pytest.param("never inline, because a hook can block inline text", id="codex-task-through-file"),
        pytest.param("Codex authors them, never you", id="filter-call-codex-authors"),
        pytest.param(
            "A reply with no candidate (a refusal, or `partial` with an empty list)", id="filter-no-candidate-blocked"
        ),
        pytest.param("is completed with a gap", id="codex-partial-is-a-gap"),
        pytest.param("never re-send the same or a wider scope", id="codex-gap-not-resent"),
        pytest.param('args="--split-file <that path> --effort medium --timeout-seconds 230"', id="codex-call-split"),
        pytest.param("never to several serial calls", id="codex-split-no-serial-fallback"),
        pytest.param("rejects the unknown `--split-file` flag with a usage error", id="codex-split-old-bridge-trigger"),
        pytest.param(
            "top-level `incident` that names the quota-exhausted scope's record", id="codex-split-quota-signal"
        ),
        pytest.param(
            "Remove the scratch task or plan file you wrote once the call returns", id="codex-scratch-cleanup"
        ),
    ],
)
def test_challenger_states_delivery_rule(clause: str) -> None:
    """Each rule that kept a challenger round from reaching the loop table stays in the agent definition.

    A challenger round failed once per missing rule: a background test run nothing resumed, a refused report-file write,
    an envelope sent as a SendMessage object, and a classifier stop while authoring bypass strings. Later rounds fed a
    generator file were still stopped once the agent searched on its own, and none reached Codex: a definition without
    the ``Skill`` tool cannot call ``bridge:review``, and the skip went unreported.
    """
    assert clause in _flat(_CHALLENGER)


@pytest.mark.parametrize(
    "clause",
    [
        pytest.param("`--codex-full` → `CODEX_MODE=full`", id="full-mode-flag"),
        pytest.param("it wins over `--codex-full`", id="no-codex-wins"),
        pytest.param("Codex reviews the whole scope the brief assigns, not a sample", id="codex-reviews-whole-scope"),
        pytest.param('args="--partition-file <that path> --wave 1 --effort high', id="codex-partition-call"),
        pytest.param("`--expect-digest <partition_digest of wave 1>`", id="codex-later-waves-keep-digest"),
        pytest.param("Do not open `CODEX_OUTPUT` before your own findings are final", id="engines-do-not-anchor"),
        pytest.param("Merge by violated invariant, never by file:line", id="merge-by-invariant"),
        pytest.param("Every Codex-only finding gets the Step 5 refutation", id="codex-only-is-reproduced"),
        pytest.param("Codex silence is not a refutation", id="opus-only-stays"),
        pytest.param('"engines": {"both": N, "opus_only": N, "codex_only": N, "codex_refuted": N}', id="engine-counts"),
    ],
)
def test_challenger_dual_engine_mode_runs_both_engines_over_the_whole_scope(clause: str) -> None:
    """``--codex-full`` makes a challenger round the reproduced union of Opus and Codex, each over the whole scope.

    The bounded cross-check sent Codex one call over at most five files, so a round was Opus plus a sample; the full
    mode partitions the scope, keeps the engines independent until both are final, and merges by invariant.
    """
    assert clause in _flat(_CHALLENGER)


@pytest.mark.parametrize("relative", [_LOOP_RULE, "codex-rig/shared/adversarial-loop.md"])
@pytest.mark.parametrize(
    "clause",
    [
        pytest.param("`foundry:challenger` dispatched with `--codex-full`", id="dual-engine-route"),
        pytest.param("Do not swap to one engine alone mid-loop", id="no-single-engine-swap"),
        pytest.param("That ask carries a redesign recommendation for the section", id="third-occurrence-redesign"),
        pytest.param("never offers a fourth instance fix as the only option", id="no-fourth-instance-fix"),
        pytest.param("A finding in code the change did not author is fixed like any other", id="preexisting-is-fixed"),
    ],
)
def test_loop_rule_requires_dual_engine_review_and_redesign_after_three_rounds(relative: str, clause: str) -> None:
    """The loop rule names the combined reviewer, fixes pre-existing findings and asks for a redesign at a third
    repeat."""
    assert clause in _flat(relative)


@pytest.mark.parametrize("tier", ["security", "critical", "high", "medium", "low", "nit"])
def test_challenger_maps_findings_to_loop_tier(tier: str) -> None:
    """Every adversarial-loop tier has a row in the challenger's mapping, so its counts fold into the progress table.

    The challenger's own Blocker/Concern/Nitpick scale has no weight in the loop score; without the mapping a completed
    round still cannot be scored.
    """
    assert f"| `{tier}` |" in _flat(_CHALLENGER)


@pytest.mark.parametrize(
    "clause",
    [
        pytest.param("Coverage table: from the filtered language's authoritative grammar", id="coverage-table-step"),
        pytest.param("Every `unmodeled` cell is a finding", id="unmodeled-is-finding"),
        pytest.param("an incomplete table forbids a clean verdict", id="no-clean-without-table"),
        pytest.param("signature names the invariant it violates", id="invariant-signature"),
        pytest.param("`maps_to: <signature>`", id="maps-to-known"),
    ],
)
def test_challenger_filter_review_covers_grammar(clause: str) -> None:
    """A challenger security-filter review fills a grammar coverage table and names findings by invariant.

    Probe search alone found a few bypasses per round and named each after its route, hiding that every one broke an
    invariant an earlier round had already reported.
    """
    assert clause in _flat(_CHALLENGER)


@pytest.mark.parametrize(
    "relative",
    [
        "cc_foundry/rules/_full/quality-gates.md",
        "cc_develop/rules/quality-gates.md",
        "cc_develop/rules/quality-gates-delta.md",
        "cc_oss/rules/quality-gates.md",
        "cc_oss/rules/quality-gates-delta.md",
        "cc_research/rules/quality-gates.md",
        "cc_research/rules/quality-gates-delta.md",
    ],
)
def test_dispatch_site_records_challenger_failure(relative: str) -> None:
    """Every rule that dispatches the challenger in a loop treats a round without a deliverable as an agent failure.

    A silent ``not-run`` row hides why the primary reviewer produced nothing; the rule asks for the cause and one
    corrected re-dispatch, and keeps Codex enabled so the challenger's own cross-check runs the bypass search. A reply
    cut off before its closing block is listed as a cause too, or it reads as a complete round with fewer findings.
    """
    clauses = [
        "agent failure",
        "reply truncated before its required closing block",
        "probe generator",
        "no `--no-codex`",
    ]
    text = _flat(relative)
    assert [clause for clause in clauses if clause not in text] == []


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


@pytest.mark.parametrize("relative", _QUOTA_LOOP_SITES)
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
def test_loop_rule_stops_codex_after_a_challenger_quota_signal(relative: str, needles: tuple[str, ...]) -> None:
    """A loop whose challenger reports a Codex quota stop sends no further Codex call for the rest of that loop.

    Each round's challenger runs its own Codex cross-check, and a quota-hit round still returns a Claude-only
    deliverable, so without this rule every later round spent one doomed Codex call. A security-filter review ignores
    ``--no-codex`` by design, so the loop must not dispatch one at all, nor re-dispatch a blocked one, after the stop.
    """
    assert any(all(needle in line for needle in needles) for line in _quota_loop_rule(relative))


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


def _quota_loop_marker(relative: str) -> str:
    """Return the first non-blank line after the loop quota stop's last bullet, where its sibling marker sits."""
    lines = (_PLUGINS / relative).read_text(encoding="utf-8").splitlines()
    lead = next(index for index, line in enumerate(lines) if line.startswith("Codex quota stop:"))
    after = lead + len(_quota_loop_rule(relative)) + 1
    return next(line for line in lines[after:] if line.strip())


@pytest.mark.parametrize("relative", _QUOTA_LOOP_SITES)
def test_loop_quota_rule_marker_lists_every_copy(relative: str) -> None:
    """Each copy's policy-sibling marker names all four rule copies and the installer's anchors copies.

    The sibling delta files do not carry the paragraph, so a marker that listed them would send an author to a file with
    nothing to change. The installer's ``VARIANTS`` anchors repeat the block line for line in three byte-identical
    ``sync_rules.py`` copies, so an edit to the block must lead its author there too.
    """
    marker = _quota_loop_marker(relative)
    listed = marker.removeprefix("<!-- policy-sibling: ").split(" — ", 1)[0]
    paths = sorted(path.removesuffix(" (canonical)").removesuffix(" (anchors)") for path in listed.split(", "))
    anchors_copies = [f"plugins/cc_{plugin}/bin/sync_rules.py" for plugin in ("develop", "oss", "research")]
    assert marker.startswith("<!-- policy-sibling: ")
    assert paths == sorted([f"plugins/{site}" for site in _QUOTA_LOOP_SITES] + anchors_copies)


@pytest.mark.parametrize(
    "clause",
    [
        pytest.param("is an agent failure, never a silent `not-run`", id="failure-not-silent"),
        pytest.param("never append it to `loop-rounds.jsonl`", id="failure-never-a-round"),
        pytest.param(
            "Re-dispatch that reviewer once with a brief that removes the cause;", id="unconditional-redispatch"
        ),
        pytest.param("not a retry of the same one", id="redispatch-not-retry"),
        pytest.param("still needs any approval its route requires", id="redispatch-keeps-approval"),
        pytest.param("for a refused write, require the findings inline in the final reply", id="refused-write-inline"),
        pytest.param("never spend the re-dispatch on the same write under another name", id="no-rename-retry"),
        pytest.param("treat the route as failed without a re-dispatch", id="no-attempt-left-fails-route"),
        pytest.param("switch to another permitted independent route when one exists", id="second-failure-switches"),
        pytest.param("stop as `independence-unavailable` only when none remains", id="stop-only-without-route"),
        pytest.param("a reply truncated in transit", id="truncated-reply-is-failure"),
        pytest.param(
            "A truncated reply never counts as a complete round with fewer findings", id="truncated-not-short-round"
        ),
        pytest.param("keep asking while each reply adds new content", id="truncated-tail-recovery"),
        pytest.param("A reply that adds nothing new", id="truncated-tail-stalls"),
    ],
)
def test_loop_rule_records_reviewer_round_failure(clause: str) -> None:
    """The shipped loop rule treats any reviewer round without a deliverable as a recorded agent failure.

    The quality-gates files cover the challenger; the loop rule itself must say the same for every reviewer, or a caller
    reading only ``_full/adversarial-loop.md`` records the round as ``not-run`` and loses its cause.
    """
    assert clause in _flat(_LOOP_RULE)


def test_loop_rule_redispatch_is_not_gated_on_retry_contract() -> None:
    """The corrected re-dispatch is an obligation, not an option a workflow's retry contract can veto.

    Codex Rig's specialist retry policy allows only timeout, transport and rate-limit retries; a qualifier tying the re-
    dispatch to that contract silently removed it there while every rule and changelog promised it.
    """
    assert "Where the owning workflow's retry contract permits that class, re-dispatch" not in _flat(_LOOP_RULE)


@pytest.mark.parametrize(
    "clause",
    [
        pytest.param("Name the signature after the violated invariant", id="invariant-signature"),
        pytest.param("a new route to a known invariant is a repeat, never a new finding", id="route-is-repeat"),
        pytest.param("An `unmodeled` cell is a finding, never a coverage note", id="unmodeled-is-finding"),
        pytest.param("Every review round re-fills the whole table", id="full-table-every-round"),
        pytest.param("a search that finds no bypass proves only its own inputs", id="probe-not-coverage"),
        pytest.param("changing the deciding reader's default to refuse", id="fix-reader-default"),
        pytest.param("a check that refuses only inputs found in a hand-written set", id="hand-set-is-finding"),
        pytest.param(
            "so reuse the same invariant wording for every route of one invariant", id="recurrence-by-invariant"
        ),
        pytest.param("a later bypass inside a cell an earlier round marked `refused`", id="refused-cell-reopens"),
        pytest.param(
            "write the ledger header and retain a snapshot with its digest before the first reviewer dispatch",
            id="ledger-before-dispatch",
        ),
    ],
)
def test_loop_rule_closes_route_by_route_drift(clause: str) -> None:
    """The loop rule keys findings to invariants, demands grammar coverage for filters and a ledger on Claude too.

    A danger-gate loop ran eight rounds with new security findings every round: each was named after its route, so
    the repeat root-cause and third-occurrence rules never fired; each review searched by probe, so gaps surfaced one
    per round; each fix closed the cited route; and no Claude-side checker existed, so the run kept no ledger.
    """
    assert clause in _flat(_LOOP_RULE)


def test_eager_foundry_rule_points_at_challenger_rounds() -> None:
    """The always-loaded foundry rule sends every challenger dispatch to the full Challenger Rounds section.

    The procedure lives in ``_full/quality-gates.md`` to keep the eager rule set small; without this pointer a caller
    would brief the challenger before ever reading it.
    """
    assert "`_full/quality-gates.md` §Challenger Rounds" in _flat("cc_foundry/rules/quality-gates.md")


@pytest.mark.parametrize("plugin", ["cc_foundry", "cc_oss", "cc_develop", "cc_research"])
def test_claude_loop_checker_runs_standalone(plugin: str, loop_ledger: Path) -> None:
    """Each Claude plugin's copy of the loop checker validates a ledger without the Codex plugin installed.

    The rule tells Claude loops to run a byte-identical copy; a copy that imported a Codex-only module would fail where
    it is the only checker available.
    """
    script = _PLUGINS / plugin / "bin" / "adversarial_loop.py"
    result = subprocess.run(
        [sys.executable, str(script), "--ledger", str(loop_ledger)], capture_output=True, text=True, timeout=60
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
        [sys.executable, str(script), "--ledger", str(loop_ledger)], capture_output=True, text=True, timeout=60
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
        timeout=60,
    )

    assert script.read_bytes() == (_PLUGINS / "codex-rig/shared/adversarial_loop.py").read_bytes()
    assert result.returncode == 0, result.stderr
    assert "Reconciliation round 2: all tiers: previous open 1 -> verified-fixed 1" in result.stderr
    assert result.stderr.count("carried 0 + repeat route 0 + new 0 = open now 0") == 2


@pytest.mark.parametrize(
    "relative",
    [
        "cc_foundry/rules/quality-gates.md",
        "cc_foundry/rules/_full/quality-gates.md",
        "cc_develop/rules/quality-gates.md",
        "cc_develop/skills/fix/SKILL.md",
        "cc_develop/skills/feature/SKILL.md",
        "cc_develop/skills/refactor/SKILL.md",
        "cc_oss/rules/quality-gates.md",
        "cc_research/rules/quality-gates.md",
        "codex-rig/assets/AGENTS.md",
        "codex-rig/shared/native-skill-contract.md",
        "codex-rig/shared/global-baseline-details.md",
        "codex-rig/shared/adversarial-loop.md",
    ],
)
def test_loop_scope_starts_on_repeated_independent_review(relative: str) -> None:
    """Scope stubs activate the full ledger procedure even when a user does not name a loop."""
    lines = (_PLUGINS / relative).read_text(encoding="utf-8").splitlines()
    assert any(
        "A request to repeat review and fix until a reviewer reports no findings or no security findings, "
        "or to resolve all findings; a second independent review round about to be dispatched for the same change; "
        "or a skill workflow repeating its review then fix cycle counts as an explicitly invoked loop from that moment"
        in line
        and "before the next reviewer dispatch" in line
        and "ledger" in line
        and "adversarial-loop.md" in line
        for line in lines
    )


@pytest.mark.parametrize("plugin", ["codex-rig", "cc_foundry", "cc_oss", "cc_develop", "cc_research"])
@pytest.mark.parametrize(
    "clause",
    [
        "A table typed or rebuilt by hand is invalid and must not be shown",
        "write the ledger header and retain a snapshot with its digest before the first reviewer dispatch",
        "pre-ledger: finding-level data was not retained",
        "carried + repeat route + new = open now",
    ],
)
def test_loop_rule_requires_ledger_and_reconciliation(plugin: str, clause: str) -> None:
    """Every independently installed rule prevents invented history and unexplained old counts."""
    relative = "shared/adversarial-loop.md" if plugin == "codex-rig" else "rules/_full/adversarial-loop.md"
    lines = (_PLUGINS / plugin / relative).read_text(encoding="utf-8").splitlines()
    assert any(clause in line for line in lines)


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
        [_BASH, "-c", script], cwd=_PLUGINS.parent, env=env, capture_output=True, text=True, timeout=60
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
        timeout=60,
    )

    assert result.stdout.endswith("/oss/0.53.0/bin/adversarial_loop.py"), result.stdout + result.stderr
