"""Exercise ``/oss:review --fill-gaps`` through its shipped recipes and the real plan/carry helper.

Every bash recipe here is extracted from the shipped ``SKILL.md`` or ``modes/fill-gaps.md`` and run against a prior run
shaped like the rejected PR 8 publication, so a recipe edit that breaks the contract fails here, not in a live review.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

import fill_gaps_scope as fgs
import find_review_report as frr
import mint_finding_ids as mfi
import pytest
from _oss_shell_plugin import render_shell
from _review_fixtures import assessment, concern, without
from _skill_source import read_skill_source
from _text_io import bash_path

_concern = functools.partial(concern, closure="assert")
_BASH = shutil.which("bash")
_PLUGIN = Path(__file__).resolve().parents[2]
_SKILL = _PLUGIN / "skills/review/SKILL.md"
_MODE = _PLUGIN / "skills/review/modes/fill-gaps.md"
_POST_AGENT = _MODE.with_name("post-agent.md")
_SESSION = "fill-gaps-test"
#: Full PR head the snapshot reports; the prior run recorded only its prefix, so the new run must keep the prefix.
_FULL_HEAD = "abcdef1234567890abcdef1234567890abcdef12"
_PRIOR_HEAD = _FULL_HEAD[:12]
_PRIOR_REPORT = ".reports/review/pr-8/run-001/review-report.md"
_skip_no_bash = pytest.mark.skipif(_BASH is None, reason="bash unavailable")
#: The allocation block now ends with the Step 2 prelude, which loads the handoff protocol and prompt templates from the
#: two directories Step 0 persists; without them its final ``cat`` fails and the block's status is no longer 0.
_PRELUDE_SENTINELS = {
    "review-oss-shared": (_PLUGIN / "skills/_shared").as_posix(),
    "review-skill-dir": (_PLUGIN / "skills/review").as_posix(),
}


def _block(path: Path, anchor: str) -> str:
    """Return the shipped bash block of ``path`` that contains ``anchor``."""
    blocks = re.findall(r"```bash\n(.*?)```", read_skill_source(path), re.DOTALL)
    return next(block for block in blocks if anchor in block)


def _run(block: str, cwd: Path, sentinels: dict[str, str], arguments: str = "") -> subprocess.CompletedProcess:
    """Seed session sentinels under ``cwd`` (also the TMPDIR) and run one recipe in a fresh shell.

    The recipe runs from a script file kept outside ``cwd``: Git Bash on Windows cuts a long ``-c`` argument, which
    truncates the largest recipes mid-statement.
    """
    for name, value in sentinels.items():
        (cwd / f"{name}-{_SESSION}").write_text(value + "\n", encoding="utf-8", newline="\n")
    env = {
        **os.environ,
        "CLAUDE_PLUGIN_ROOT": _PLUGIN.as_posix(),
        "CLAUDE_CODE_SESSION_ID": _SESSION,
        "TMPDIR": cwd.as_posix(),
        "ARGUMENTS": arguments,
    }
    with tempfile.TemporaryDirectory() as scripts:
        recipe = Path(scripts) / "recipe.sh"
        script = render_shell(block, Path(env.get("CLAUDE_PLUGIN_ROOT", str(_PLUGIN))), "oss")
        recipe.write_text(script, encoding="utf-8", newline="\n")
        return subprocess.run(
            [_BASH, bash_path(recipe)],
            cwd=cwd,
            env=env,
            encoding="utf-8",
            capture_output=True,
            check=False,
            timeout=30,
        )


def _sentinel(cwd: Path, name: str) -> str:
    """Read one session sentinel's first line."""
    return (cwd / f"{name}-{_SESSION}").read_text(encoding="utf-8").strip()


def _candidate(identifier: str, disposition: str | None) -> dict:
    """Describe one evidence-bound candidate on the prior run's recorded head."""
    return {
        "id": identifier,
        "claim": f"claim {identifier}",
        "revision": _PRIOR_HEAD,
        "contract": "values preserved",
        "trigger": "two values",
        "counterevidence": ["generic CI"],
        "limits": [],
        "checks": [
            {"method": "inspection", "result": "seen", "revision": _PRIOR_HEAD, "environment": "CPU", "limits": []}
        ],
        "disposition": disposition,
        "reason": "evidence",
        "feasible_checks_complete": disposition is not None,
        "missing_capability": "native backend",
    }


def _row(candidate_id: str) -> dict:
    """Publish one confirmed candidate as an actionable, merge-ready findings row."""
    return {
        "id": f"f-{candidate_id}",
        "candidate_id": candidate_id,
        "contract_version": 1,
        "validation_status": "CONFIRMED",
        "section": "Architecture & Quality",
        "severity": "medium",
        "title": f"finding {candidate_id}",
        "change": "code",
        "author": "Software engineer",
    }


def _write_run(run: Path, data: dict, rows: list[dict]) -> None:
    """Persist an envelope and its actionable rows into a run directory."""
    (run / "review-validation.json").write_text(json.dumps(data), encoding="utf-8", newline="\n")
    (run / "findings.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8", newline="\n")


def _digest(run: Path) -> dict[str, str]:
    """Hash every file in a run directory, to prove a later step never touched it."""
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(run.iterdir())}


@pytest.fixture(name="prior")
def _prior(tmp_path: Path) -> Path:
    """Publish a PR 8 shaped run-001: four blocked reviewers, three open concerns, V1b confirmed without its row."""
    run = tmp_path / ".reports/review/pr-8/run-001"
    run.mkdir(parents=True)
    (run / "review-report.md").write_text(
        "---\nTitle: Review\nPR: #8\nReview contract: 1\nRating scale: source-5-v2\nReadiness: complete\n"
        "Gate: REVIEW_V1_PASS\nOutcome: MAJOR_REVISION\nSummary: partial.\n---\n",
        encoding="utf-8",
        newline="\n",
    )
    (run / "head-sha.txt").write_text(_PRIOR_HEAD + "\n", encoding="utf-8", newline="\n")
    data = {
        "contract_version": 1,
        "rating_scale": "source-5-v2",
        "source_outcome": "MAJOR_REVISION",
        "source_rating": 3,
        "readiness": "complete",
        "readiness_reason": "checked",
        "assessments": [
            assessment("Software engineer", "blocked"),
            assessment("QA specialist", "blocked"),
            assessment("Performance engineer", "blocked"),
            assessment("Challenger", "blocked"),
        ],
        "candidates": [
            *(_candidate(cid, "UNVERIFIED") for cid in ("V13", "V20", "V21")),
            _candidate("V1b", "CONFIRMED"),
            _candidate("V2", "CONFIRMED"),
        ],
        "open_concerns": [_concern(cid) for cid in ("V13", "V20", "V21")],
    }
    _write_run(run, data, [_row("V2")])
    (run / "review-publication.published").touch()
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "pr-meta.json").write_text(json.dumps({"headRefOid": _FULL_HEAD}), encoding="utf-8", newline="\n")
    return run / "review-report.md"


def _gate_sentinels(tmp_path: Path, roles: str, candidates: str, pr: str = "8") -> dict[str, str]:
    """Sentinels Step 0 and the snapshot block leave for the fill-gaps gate."""
    return {
        "oss-review-pr-tag": pr,
        "oss-review-snap-dir": (tmp_path / "snap").as_posix(),
        "oss-review-fill-report": _PRIOR_REPORT,
        "oss-review-fill-roles": roles,
        "oss-review-fill-candidates": candidates,
    }


def _gate() -> str:
    """Return the shipped fill-gaps gate recipe."""
    return _block(_MODE, 'fill_gaps_scope.py" plan')


def _allocation() -> str:
    """Return the shipped Step 2 run-directory allocation recipe."""
    return _block(_SKILL, "next_run_dir.py")


def _read_envelope(run: Path) -> dict:
    """Load a run's ``review-validation.json`` envelope."""
    return json.loads((run / "review-validation.json").read_text(encoding="utf-8"))


def _read_rows(run: Path) -> list[dict]:
    """Load a run's ``findings.jsonl`` rows."""
    return [json.loads(line) for line in (run / "findings.jsonl").read_text(encoding="utf-8").splitlines()]


@_skip_no_bash
@pytest.mark.parametrize(
    ("roles", "candidates", "head", "pr", "expected"),
    [
        pytest.param("Security auditor", "", _FULL_HEAD, "8", "unknown role(s) 'Security auditor'", id="unknown-role"),
        pytest.param("", "V13,V99", _FULL_HEAD, "8", "unknown candidate(s) 'V99'", id="unknown-candidate"),
        pytest.param("QA specialist", "", "fedcba9876543210", "8", "run a full /oss:review 8", id="head-moved"),
        pytest.param("", "", _FULL_HEAD, "8", "needs --roles and/or --candidates", id="nothing-selected"),
        pytest.param("QA specialist", "", _FULL_HEAD, "9", "not a report under .reports/review/pr-9", id="other-pr"),
    ],
)
def test_invalid_selection_blocks_before_allocation(
    prior: Path, tmp_path: Path, roles: str, candidates: str, head: str, pr: str, expected: str
) -> None:
    """An unknown name, moved head, empty selection or foreign run stops the gate with a named reason.

    The gate runs before Step 2 allocates a run directory: an allocated but unpublished run would become the PR's
    newest report and block ``/oss:resolve``. So a refusal must leave no plan, no head sentinel and no new run dir.
    """
    (tmp_path / "snap/pr-meta.json").write_text(json.dumps({"headRefOid": head}), encoding="utf-8")
    before = _digest(prior.parent)
    result = _run(_gate(), tmp_path, _gate_sentinels(tmp_path, roles, candidates, pr))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "! BLOCKED" in result.stdout
    assert expected in result.stdout
    assert (_sentinel(tmp_path, "oss-review-fill-plan"), _sentinel(tmp_path, "oss-review-fill-head")) == ("", "")
    assert sorted(p.name for p in prior.parent.parent.iterdir()) == ["run-001"]
    assert _digest(prior.parent) == before


@_skip_no_bash
def test_valid_selection_plans_then_allocates_a_new_run(prior: Path, tmp_path: Path) -> None:
    """A known role and candidates at an unchanged head print the cost line and allocate run-002 beside run-001.

    The new run must keep the prior ``head-sha.txt`` string, not the snapshot's full SHA: the publication gate compares
    carried candidate revisions to it by exact equality. Run-001 stays byte-identical throughout.
    """
    before = _digest(prior.parent)
    gate = _run(_gate(), tmp_path, _gate_sentinels(tmp_path, "QA specialist", "V13,V1b"))
    assert gate.returncode == 0, gate.stdout + gate.stderr
    assert "re-run: QA specialist -> review-qa (foundry:qa-specialist)" in gate.stdout
    assert "cost: 2 agent spawn(s) x ~120,851 tok = ~241,702 tok" in gate.stdout
    plan = json.loads((tmp_path / f"oss-review-fill-plan-{_SESSION}").read_text(encoding="utf-8"))
    assert (plan["candidates"], plan["publish_rows"]) == (["V13"], ["V1b"])
    assert plan["prior_sha256"] == {
        name: hashlib.sha256(prior.with_name(name).read_bytes()).hexdigest()
        for name in ("review-validation.json", "findings.jsonl")
    }
    assert plan["carried"] == {
        "assessments": ["Software engineer", "Performance engineer", "Challenger"],
        "candidates": ["V20", "V21", "V1b", "V2"],
        "open_concerns": ["V20", "V21"],
        "findings": ["f-V2"],
    }
    allocation = _run(_allocation(), tmp_path, _PRELUDE_SENTINELS)
    assert allocation.returncode == 0, allocation.stdout + allocation.stderr
    new_run = Path(_sentinel(tmp_path, "oss-review-report-dir"))
    assert new_run == tmp_path / ".reports/review/pr-8/run-002"
    assert (new_run / "head-sha.txt").read_text(encoding="utf-8").strip() == _PRIOR_HEAD
    assert json.loads((new_run / "fill-gaps.json").read_text(encoding="utf-8")) == plan
    assert _digest(prior.parent) == before


@_skip_no_bash
def test_plain_review_allocation_ignores_a_reset_plan(tmp_path: Path) -> None:
    """Without a fill-gaps plan the allocation records the snapshot head and copies nothing.

    Step 0 empties the plan and head sentinels on every run; the allocation block must then behave exactly as before the
    fill-gaps mode existed.
    """
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "pr-meta.json").write_text(json.dumps({"headRefOid": _FULL_HEAD}), encoding="utf-8")
    sentinels = {
        "oss-review-pr-tag": "8",
        "oss-review-snap-dir": snap.as_posix(),
        "oss-review-fill-head": "",
        **_PRELUDE_SENTINELS,
    }
    result = _run(_allocation(), tmp_path, sentinels)
    assert result.returncode == 0, result.stdout + result.stderr
    new_run = Path(_sentinel(tmp_path, "oss-review-report-dir"))
    assert (new_run / "head-sha.txt").read_text(encoding="utf-8").strip() == _FULL_HEAD
    assert not (new_run / "fill-gaps.json").exists()


@_skip_no_bash
def test_fill_gaps_allocation_without_a_plan_refuses(prior: Path, tmp_path: Path) -> None:
    """A fill-gaps run whose gate never wrote the prior head allocates no report directory.

    Regression: with ``--fill-gaps`` set but the head sentinel empty (gate skipped or its output lost), the allocation
    fell through to a plain run at the current head with no ``fill-gaps.json``; that run became the PR's newest report
    and the carry check then burned the consolidator re-spawn on "not a fill-gaps run".
    """
    snap_dir = (tmp_path / "snap").as_posix()
    sentinels = {
        "oss-review-pr-tag": "8",
        "oss-review-snap-dir": snap_dir,
        "oss-review-fill-report": _PRIOR_REPORT,
        "oss-review-fill-head": "",
    }
    result = _run(_allocation(), tmp_path, sentinels)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "! BLOCKED — --fill-gaps has no plan (fill-gaps gate not passed); refusing to allocate a report dir" in (
        result.stdout
    )
    assert sorted(p.name for p in prior.parent.parent.iterdir()) == ["run-001"]
    assert not (tmp_path / f"oss-review-report-dir-{_SESSION}").exists()


def _step0() -> str:
    """Return the shipped Step 0 flag-parsing recipe."""
    return _block(_SKILL, "--value-flags fill-gaps,roles,candidates")


@_skip_no_bash
@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        pytest.param(
            f'8 --fill-gaps {_PRIOR_REPORT} --roles "Software engineer,QA specialist" --candidates V13',
            {"pr": "8", "roles": "Software engineer,QA specialist", "candidates": "V13", "mode": "true"},
            id="full-selection",
        ),
        pytest.param("8", {"pr": "8", "roles": "", "candidates": "", "mode": "false"}, id="plain-review-resets"),
    ],
)
def test_step0_parses_fill_gaps_values(tmp_path: Path, arguments: str, expected: dict) -> None:
    """Step 0 extracts the three value flags and keeps the PR number clean.

    Role names carry spaces, so they arrive quoted and must survive as one comma-separated value. A plain review in the
    same session must rewrite every fill-gaps sentinel, so a crashed fill-gaps run cannot leak its plan into it.
    """
    (tmp_path / f"oss-review-fill-plan-{_SESSION}").write_text("stale plan\n", encoding="utf-8")
    result = _run(_step0(), tmp_path, {}, arguments)
    # The block's last line is `[ DIRECT_PATH_MODE = true ] && echo …`, so its status is 1 on every PR run;
    # completion is proven by the DIRECT_PATH_MODE line it appends last.
    assert "! BLOCKED" not in result.stdout, result.stdout + result.stderr
    flag_lines = (tmp_path / f"oss-review-flags-{_SESSION}").read_text(encoding="utf-8").splitlines()
    flags = dict(line.split("=", 1) for line in flag_lines if "=" in line)
    assert flags["DIRECT_PATH_MODE"] == "false"
    observed = {
        "pr": _sentinel(tmp_path, "oss-review-pr-tag"),
        "roles": _sentinel(tmp_path, "oss-review-fill-roles"),
        "candidates": _sentinel(tmp_path, "oss-review-fill-candidates"),
        "mode": flags["FILL_GAPS_MODE"],
    }
    assert observed == expected
    assert _sentinel(tmp_path, "oss-review-fill-plan") == ""


@_skip_no_bash
@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        pytest.param("8 --roles QA", "need --fill-gaps", id="roles-without-fill-gaps"),
        pytest.param(f"8 --fill-gaps {_PRIOR_REPORT} --full", "cannot combine", id="fill-gaps-with-full"),
        pytest.param(f"8 --fill-gaps {_PRIOR_REPORT} --reply", "cannot combine", id="fill-gaps-with-reply"),
    ],
)
def test_step0_refuses_incoherent_fill_gaps_flags(tmp_path: Path, arguments: str, expected: str) -> None:
    """Scope flags without a run to fill, or fill-gaps mixed with a widening or reply mode, stop at Step 0.

    ``--full`` widens a fan-out that fill-gaps pins exactly, and ``--reply`` skips the review entirely; either pairing
    has no coherent meaning, so silently picking one would run something the caller did not ask for.
    """
    result = _run(_step0(), tmp_path, {}, arguments)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "! BLOCKED" in result.stdout
    assert expected in result.stdout


@_skip_no_bash
def test_existing_report_guard_yields_to_fill_gaps(tmp_path: Path) -> None:
    """Under fill-gaps the reuse question never arises and the gate's resolution-ledger sentinel survives.

    A prior report exists by construction in fill-gaps mode; the guard would otherwise ask reuse/re-run and overwrite
    the ledger path the fill-gaps gate already recorded from the selected run.
    """
    (tmp_path / f"oss-review-flags-{_SESSION}").write_text(
        "DIRECT_PATH_MODE=false\nFILL_GAPS_MODE=true\n", encoding="utf-8"
    )
    sentinels = {"oss-review-pr-tag": "8", "oss-review-prior-resolution": "kept/resolution.jsonl"}
    result = _run(_block(_SKILL, "oss-review-prior-report-${CSID}"), tmp_path, sentinels)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == ["PRIOR_REPORT=", "PENDING_RUN="]
    assert _sentinel(tmp_path, "oss-review-prior-resolution") == "kept/resolution.jsonl"


def _publish_fill_run(prior: Path, tmp_path: Path) -> Path:
    """Plan a QA + V13/V1b fill and publish its merged run-002 the way the consolidator contract asks.

    The merge is honest: the carried blocked reviewers and open candidates make the recomputed aggregate ``blocked``,
    under a full version-one header and the prior run's head string, so the publication gate can accept it too.
    """
    plan = fgs.build_plan(fgs.PlanRequest("8", prior, ["QA specialist"], ["V13", "V1b"], _FULL_HEAD))
    run = prior.parent.with_name("run-002")
    run.mkdir()
    (run / fgs.PLAN_NAME).write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8", newline="\n")
    (run / "review-report.md").write_text(
        "---\nTitle: Review\nPR: #8\nReview contract: 1\nRating scale: source-5-v2\nReadiness: blocked\n"
        "Gate: REVIEW_V1_BLOCK\nOutcome: MAJOR_REVISION\nSummary: fill-gaps run.\n---\n",
        encoding="utf-8",
        newline="\n",
    )
    (run / "head-sha.txt").write_text(_PRIOR_HEAD + "\n", encoding="utf-8", newline="\n")
    data = _read_envelope(prior.parent)
    data["readiness"] = "blocked"
    data["readiness_reason"] = "three reviewers blocked; V13, V20 and V21 stay open"
    data["assessments"][1] = assessment("QA specialist", "complete")
    # V13 is re-validated, a fresh record: it carries its capability kind; carried V20 and V21 stay verbatim without it
    data["candidates"][0].update(reason="re-validated: still needs native backend", missing_capability_kind="hardware")
    _write_run(run, data, [_row("V2"), _row("V1b")])
    return run / "review-report.md"


def test_honest_fill_gaps_merge_passes_carry_check_and_publication_gate(
    prior: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A verbatim merge with recomputed aggregate labels passes both the carry check and the producer publication gate.

    The carry check alone proves nothing about publishability: a merge that keeps every carried record can still be
    refused by the gate (wrong header, ``complete`` readiness over blocked reviewers, a carried row resolve cannot
    merge). ``oss:review`` holds its fresh fill-gaps run to the producer gate, so both gates on one merge prove the
    fill-gaps contract is satisfiable end to end.
    """
    report = _publish_fill_run(prior, tmp_path)
    assert fgs.main(["verify", "--report", str(report)]) == 0
    assert frr.publication_verdict(report, producer=True, fill_gaps=True) == ("Gate: BLOCK", "")
    # Without --fill-gaps it reads as a fresh run: keyless carried candidates and the missing lineup are not exempt.
    assert frr.publication_verdict(report, producer=True)[0] == ""
    marker = report.with_name("review-publication.pending")
    marker.touch()
    _bind_parent(tmp_path, report, monkeypatch)
    assert frr.main(["--report", str(report)]) == 1
    assert frr.main(["--report", str(report), "--producer", "--publish", "--fill-gaps"]) == 0
    assert not marker.exists()
    assert report.with_name("review-publication.published").is_file()
    assert frr.main(["--report", str(report)]) == 0
    parked = report.with_name("review-report.refused.md")
    parked.write_bytes(report.read_bytes())
    assert frr.main(["--report", str(parked)]) == 1
    assert frr.main(["--report", str(parked), "--assess"]) == 2


def _alter_carried_candidate(run: Path) -> None:
    """Reword a carried candidate's claim."""
    data = _read_envelope(run)
    data["candidates"][1]["claim"] = "reworded"
    _write_run(run, data, _read_rows(run))


def _drop_rerun_role(run: Path) -> None:
    """Lose the re-run QA assessment entirely."""
    data = _read_envelope(run)
    data["assessments"] = [a for a in data["assessments"] if a["role"] != "QA specialist"]
    _write_run(run, data, _read_rows(run))


def _drop_carried_row(run: Path) -> None:
    """Lose the carried V2 findings row."""
    (run / "findings.jsonl").write_text(json.dumps(_row("V1b")) + "\n", encoding="utf-8", newline="\n")


def _drop_carried_open_concern(run: Path) -> None:
    """Omit one prior open concern still assigned to the new publication."""
    data = _read_envelope(run)
    data["open_concerns"] = [concern for concern in data["open_concerns"] if concern["candidate_id"] != "V20"]
    _write_run(run, data, _read_rows(run))


def _drop_published_row(run: Path) -> None:
    """Carry V1b again without publishing the findings row the fill-gaps run exists to add."""
    (run / "findings.jsonl").write_text(json.dumps(_row("V2")) + "\n", encoding="utf-8", newline="\n")


def _drop_revalidated_candidate(run: Path) -> None:
    """Lose re-validated V13 instead of recording its new disposition."""
    data = _read_envelope(run)
    data["candidates"] = [c for c in data["candidates"] if c["id"] != "V13"]
    _write_run(run, data, _read_rows(run))


def _parent_records(tmp_path: Path, report: Path) -> dict[str, str]:
    """Seal the original head, report directory and optional fill plan as the allocation block does."""
    parent = tmp_path / "launch records"
    parent.mkdir(exist_ok=True)
    (parent / "report-dir.txt").write_text(report.parent.as_posix() + "\n", encoding="utf-8", newline="\n")
    (parent / "head-sha.txt").write_bytes(report.with_name("head-sha.txt").read_bytes())
    plan = report.with_name("fill-gaps.json")
    mode = "fill-gaps" if plan.exists() else "fresh"
    (parent / "review-mode.txt").write_text(mode + "\n", encoding="utf-8", newline="\n")
    if plan.exists():
        (parent / plan.name).write_bytes(plan.read_bytes())
    return {"oss-review-run-dir": parent.as_posix(), "oss-review-report-dir": report.parent.as_posix()}


def _bind_parent(tmp_path: Path, report: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Bind the CLI directly to the same session allocation records as the shell recipe."""
    sentinels = _parent_records(tmp_path, report)
    for name, value in sentinels.items():
        (tmp_path / f"{name}-{_SESSION}").write_text(value + "\n", encoding="utf-8")
    monkeypatch.setenv("CSID", _SESSION)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    return sentinels


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        pytest.param("current", "incomplete-review-report", id="consolidator-repairs-altered-records"),
        pytest.param("prior", "[gate] parent evidence: prior ", id="parent-reports-unusable-prior-evidence"),
        pytest.param("plan", "[gate] parent evidence: fill-gaps.json", id="parent-restores-plan-copy"),
        pytest.param("mode", "[gate] parent evidence: review-mode.txt", id="caller-cannot-omit-fill-gaps-flag"),
    ],
)
def test_publish_routes_carry_refusal_to_its_evidence_owner(
    prior: Path,
    tmp_path: Path,
    damage: str,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A release-time carry refusal keeps the run pending and identifies the appropriate recovery route."""
    report = _publish_fill_run(prior, tmp_path)
    _bind_parent(tmp_path, report, monkeypatch)
    marker = report.with_name("review-publication.pending")
    marker.touch()
    if damage == "current":
        _alter_carried_candidate(report.parent)
    elif damage == "prior":
        prior.with_name("findings.jsonl").unlink()
    elif damage == "plan":
        report.with_name("fill-gaps.json").unlink()
    flags = [] if damage == "mode" else ["--fill-gaps"]

    assert frr.main(["--report", str(report), "--producer", "--publish", *flags]) == 1
    assert message in capsys.readouterr().out
    assert marker.is_file()


@_skip_no_bash
@pytest.mark.parametrize(
    ("mutate", "returncode", "expected"),
    [
        pytest.param(None, 0, "[carry] intact", id="carried-verbatim-plus-additions"),
        pytest.param(
            _alter_carried_candidate, 1, "[carry] carried candidate 'V20' altered or dropped", id="altered-carry"
        ),
        pytest.param(_drop_rerun_role, 1, "[carry] re-run role 'QA specialist' has no assessment", id="dropped-role"),
        pytest.param(_drop_carried_row, 1, "[carry] carried finding row 'f-V2' altered or dropped", id="dropped-row"),
        pytest.param(
            _drop_carried_open_concern,
            1,
            "[carry] carried open concern for 'V20' altered or dropped",
            id="dropped-concern",
        ),
        pytest.param(
            _drop_revalidated_candidate, 1, "[carry] re-validated candidate 'V13' dropped", id="dropped-candidate"
        ),
        pytest.param(
            _drop_published_row, 1, "[carry] finding-missing candidate 'V1b' still has no", id="row-not-published"
        ),
    ],
)
def test_carry_check_proves_untouched_records(prior: Path, tmp_path: Path, mutate, returncode: int, expected: str):
    """The shipped carry check passes a verbatim merge with additions and names every altered or dropped record.

    The consolidator merges carried prior records by instruction only; this deterministic check is what keeps a later
    run from silently rewriting evidence it was told to leave alone. V1b gaining its missing row is an addition and must
    pass.
    """
    report = _publish_fill_run(prior, tmp_path)
    (mutate or (lambda _run: None))(report.parent)
    sentinels = _parent_records(tmp_path, report)
    result = _run(_block(_MODE, 'fill_gaps_scope.py" verify'), tmp_path, sentinels)
    assert result.returncode == returncode, result.stdout + result.stderr
    assert expected in result.stdout


@_skip_no_bash
def test_carry_check_routes_changed_plan_to_parent_then_accepts_original(prior: Path, tmp_path: Path) -> None:
    """A damaged report plan must reach the parent and pass after its authoritative copy is restored."""
    report = _publish_fill_run(prior, tmp_path)
    plan_path = report.with_name("fill-gaps.json")
    sentinels = _parent_records(tmp_path, report)
    block = _block(_MODE, 'fill_gaps_scope.py" verify')
    plan_path.write_bytes(b"\xff")
    refused = _run(block, tmp_path, sentinels)
    assert refused.returncode == 1
    assert refused.stdout.strip() == "[gate] parent evidence: fill-gaps.json"
    recovery = _run(_block(_POST_AGENT, "_REPORT_LAYOUT="), tmp_path, {})
    assert recovery.returncode == 0, recovery.stdout + recovery.stderr
    restored = _run(block, tmp_path, sentinels)
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert restored.stdout.strip() == "[carry] intact"


@_skip_no_bash
def test_missing_report_dir_blocks_carry_check_until_parent_restores_it(prior: Path, tmp_path: Path) -> None:
    """A lost report directory pointer blocks publication and leaves the consolidator retry available."""
    report = _publish_fill_run(prior, tmp_path)
    sentinels = _parent_records(tmp_path, report)
    recorded = _run(_block(_POST_AGENT, "_ORIGINAL_DIR"), tmp_path, sentinels)
    assert recorded.returncode == 0, recorded.stdout + recorded.stderr

    block = _block(_MODE, 'fill_gaps_scope.py" verify')
    (tmp_path / f"oss-review-report-dir-{_SESSION}").unlink()
    refused = _run(block, tmp_path, {})
    assert refused.returncode == 1
    assert refused.stdout.strip() == "! BLOCKED — report-dir sentinel missing; cannot check fill-gaps carry-over"

    lines = read_skill_source(_MODE).splitlines()
    routes = lines[lines.index("### Carry check") + 1 :]
    fallback = next((line for line in routes if line.startswith("- Any other nonzero result")), "")
    assert "truncation block" in fallback
    assert "stop with `! BLOCKED — carry check could not run` and its diagnostic" in fallback
    post_agent = read_skill_source(_POST_AGENT).splitlines()
    recovery = next(
        line for line in post_agent if line.startswith("**Restore report-dir sentinel and parent evidence**")
    )
    assert "only the exact `REPORT_DIR` allocated for this run in Step 2" in recovery
    assert "the check stays blocked" in recovery

    restored = _run(_block(_POST_AGENT, "_REPORT_LAYOUT="), tmp_path, {})
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert _sentinel(tmp_path, "oss-review-report-dir") == report.parent.as_posix()
    assert _sentinel(tmp_path, "oss-review-flags").splitlines()[-1] == "FILL_GAPS_MODE=true"
    accepted = _run(block, tmp_path, {})
    assert accepted.returncode == 0, accepted.stdout + accepted.stderr
    assert accepted.stdout.strip() == "[carry] intact"


@_skip_no_bash
@pytest.mark.parametrize(
    ("path", "head", "diagnostic"),
    [
        pytest.param(None, None, "original report-dir record unavailable", id="missing-pointer"),
        pytest.param("outside/pr-8/run-001", _PRIOR_HEAD, "outside the review run layout", id="outside-layout"),
        pytest.param(
            "other/../.reports/review/pr-8/run-001", _PRIOR_HEAD, "outside the review run layout", id="parent-traversal"
        ),
        pytest.param(".reports/review/pr-X/run-001", _PRIOR_HEAD, "outside the review run layout", id="non-numeric-pr"),
        pytest.param(".reports/review/pr-8/run-1", _PRIOR_HEAD, "outside the review run layout", id="short-run-index"),
        pytest.param(".reports/review/pr-8/run-001", None, "no safe original head-sha.txt evidence", id="missing-head"),
        pytest.param(".reports/review/pr-8/run-001", "", "no safe original head-sha.txt evidence", id="empty-head"),
    ],
)
def test_report_dir_restore_refuses_unproven_paths(tmp_path: Path, path: str | None, head: str | None, diagnostic: str):
    """The parent cannot rewrite its report sentinel from a missing or unsuitable run record."""
    run = tmp_path / "launch"
    run.mkdir()
    (tmp_path / "other").mkdir()
    _seed_report_record(tmp_path, run, path, head)
    restored = _run(
        _block(_POST_AGENT, "_REPORT_LAYOUT="),
        tmp_path,
        {"oss-review-run-dir": run.as_posix(), "oss-review-report-dir": ""},
    )
    assert restored.returncode == 1, restored.stdout + restored.stderr
    assert restored.stdout.startswith("! BLOCKED")
    assert diagnostic in restored.stdout
    assert _sentinel(tmp_path, "oss-review-report-dir") == ""


def _seed_report_record(tmp_path: Path, run: Path, path: str | None, head: str | None) -> None:
    """Set up an original report-dir record and optional head sidecar for the restore block."""
    if path is None:
        return
    report_dir = tmp_path / path
    report_dir.resolve().mkdir(parents=True)
    (run / "report-dir.txt").write_text(report_dir.as_posix() + "\n", encoding="utf-8", newline="\n")
    if head is not None:
        (run / "head-sha.txt").write_text(head + "\n", encoding="utf-8", newline="\n")


def test_carry_check_reserves_consolidator_recovery_for_verified_violations() -> None:
    """Both retry and exhausted retry routes require output from the carry verifier."""
    lines = read_skill_source(_MODE).splitlines()
    routes = lines[lines.index("### Carry check") + 1 :]
    failure_routes = [line for line in routes if line.startswith("- Exit 1")]
    assert len(failure_routes) == 1
    failure = failure_routes[0]
    assert "line beginning with `[carry] `" in failure
    start = routes.index(failure)
    retry, exhausted = routes[start + 1 : start + 3]
    assert retry.startswith("  - ")
    assert "re-spawn the consolidator" in retry
    assert exhausted.startswith("  - ")
    assert "fill-gaps run altered carried prior records" in exhausted

    parent = next(line for line in routes if line.startswith("- `[gate] parent evidence: prior "))
    assert routes.index(parent) < start
    assert "truncation block" in parent
    assert "stop before Step 5b" in parent
    assert "Direct the user to run a full `/oss:review <N>`." in parent
    assert "Before any retry" not in parent
    assert "re-spawn budget stays available" in parent
    template = read_skill_source(_MODE.parent.parent / "templates/consolidator-prompt.md").splitlines()
    boundary = next(line for line in template if "Never write or repair" in line)
    assert "The directory containing the plan's `prior_report` is read-only, including all files under it." in boundary


def _new_sidecar_is_a_list(run: Path) -> None:
    """Publish a new review-validation.json that is a JSON list, not an envelope."""
    (run / "review-validation.json").write_text("[]\n", encoding="utf-8", newline="\n")


def _plan_is_a_list(run: Path) -> None:
    """Replace fill-gaps.json with a JSON list."""
    (run / fgs.PLAN_NAME).write_text("[]\n", encoding="utf-8", newline="\n")


def _plan_has_malformed_names(run: Path) -> None:
    """Make the carry plan's name selection ambiguous."""
    path = run / fgs.PLAN_NAME
    plan = json.loads(path.read_text(encoding="utf-8"))
    plan["carried"]["assessments"] = 17
    path.write_text(json.dumps(plan), encoding="utf-8", newline="\n")


def _plan_points_prior_findings_elsewhere(run: Path) -> None:
    """Redirect the plan's prior findings path to a file that is not a findings ledger."""
    plan = json.loads((run / fgs.PLAN_NAME).read_text(encoding="utf-8"))
    plan["prior_findings"] = str(run / "review-report.md")
    (run / fgs.PLAN_NAME).write_text(json.dumps(plan), encoding="utf-8", newline="\n")


def _plan_points_prior_validation_elsewhere(run: Path) -> None:
    """Redirect the plan's prior validation path to a file that is not a validation sidecar."""
    plan = json.loads((run / fgs.PLAN_NAME).read_text(encoding="utf-8"))
    plan["prior_validation"] = str(run / "findings.jsonl")
    (run / fgs.PLAN_NAME).write_text(json.dumps(plan), encoding="utf-8", newline="\n")


def _new_assessments_not_a_list(run: Path) -> None:
    """Publish the new assessments as a mapping and add a non-object findings row."""
    data = _read_envelope(run)
    data["assessments"] = {"QA specialist": data["assessments"][1]}
    _write_run(run, data, [*(json.loads(line) for line in (run / "findings.jsonl").read_text().splitlines()), 7])


@pytest.mark.parametrize(
    ("mutate", "prefix", "expected"),
    [
        pytest.param(
            _new_sidecar_is_a_list, "[carry] new review-validation.json", "not a JSON object", id="sidecar-list"
        ),
        pytest.param(
            _plan_is_a_list, "[gate] parent evidence: prior fill-gaps.json", "not a JSON object", id="plan-list"
        ),
        pytest.param(
            _plan_has_malformed_names,
            "[gate] parent evidence: prior fill-gaps.json",
            "assessments is not a list of nonempty strings",
            id="malformed-carried-names",
        ),
        pytest.param(
            _plan_points_prior_findings_elsewhere,
            "[gate] parent evidence: prior fill-gaps.json",
            "plan prior_findings must name findings.jsonl",
            id="prior-findings-not-a-ledger",
        ),
        pytest.param(
            _plan_points_prior_validation_elsewhere,
            "[gate] parent evidence: prior fill-gaps.json",
            "plan prior_validation must name review-validation.json",
            id="prior-validation-not-a-sidecar",
        ),
        pytest.param(
            _new_assessments_not_a_list, "[carry] ", "carried assessment 'Software engineer' altered", id="records-map"
        ),
    ],
)
def test_carry_check_reports_malformed_sidecars_without_raising(
    prior: Path, tmp_path: Path, mutate, prefix: str, expected: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Malformed plan and new sidecar diagnostics retain the owner of the failed input."""
    report = _publish_fill_run(prior, tmp_path)
    mutate(report.parent)
    assert fgs.main(["verify", "--report", str(report)]) == 1
    output = capsys.readouterr().out
    assert output.startswith(prefix)
    assert expected in output


@pytest.mark.parametrize(
    ("sidecar", "content", "diagnostic"),
    [
        pytest.param("review-validation.json", None, "FileNotFoundError", id="missing-prior-validation"),
        pytest.param("findings.jsonl", None, "FileNotFoundError", id="missing-prior-findings"),
        pytest.param("review-validation.json", "{", "JSONDecodeError", id="unreadable-prior-validation"),
        pytest.param("findings.jsonl", "{", "JSONDecodeError", id="unreadable-prior-findings"),
        pytest.param("review-validation.json", "[]", "not a JSON object", id="non-object-prior-validation"),
        pytest.param(
            "review-validation.json", "{}", "prior assessments is not a list", id="missing-prior-record-lists"
        ),
        pytest.param("findings.jsonl", "7\n", "malformed or duplicate prior records", id="malformed-prior-finding"),
        pytest.param("findings.jsonl", "", "do not match the planned carried records", id="dropped-prior-finding"),
    ],
)
def test_carry_check_prior_sidecar_refusal_blocks_publication(
    prior: Path, tmp_path: Path, sidecar: str, content: str | None, diagnostic: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Losing authoritative sidecar evidence after planning cannot use the new publication's recovery route."""
    report = _publish_fill_run(prior, tmp_path)
    path = prior.with_name(sidecar)
    _replace_sidecar(path, content)
    assert fgs.main(["verify", "--report", str(report)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(f"[gate] parent evidence: prior {sidecar} ")
    assert diagnostic in lines[0]


def _rewrite_carried_finding(run: Path) -> bytes:
    """Rewrite a carried finding in the new run and return its replacement prior ledger."""
    path = run / "findings.jsonl"
    carried_row, published_row = path.read_bytes().splitlines()
    row = json.loads(carried_row)
    row["title"] = "A changed carried finding"
    replacement = json.dumps(row).encode("utf-8") + b"\n"
    path.write_bytes(replacement + published_row + b"\n")
    return replacement


def _rewrite_carried_validation(run: Path) -> bytes:
    """Rewrite a carried candidate in the new run and return its replacement prior envelope."""
    _alter_carried_candidate(run)
    return (run / "review-validation.json").read_bytes()


@pytest.mark.parametrize(
    ("sidecar", "rewrite"),
    [
        pytest.param("review-validation.json", _rewrite_carried_validation, id="validation"),
        pytest.param("findings.jsonl", _rewrite_carried_finding, id="findings"),
    ],
)
def test_carry_check_refuses_a_prior_sidecar_rewritten_to_match(
    prior: Path, tmp_path: Path, sidecar: str, rewrite, capsys: pytest.CaptureFixture[str]
) -> None:
    """A replacement agreeing with the new run cannot change which prior bytes the plan trusts."""
    report = _publish_fill_run(prior, tmp_path)
    prior.with_name(sidecar).write_bytes(rewrite(report.parent))

    assert fgs.main(["verify", "--report", str(report)]) == 1
    assert capsys.readouterr().out.strip() == f"[gate] parent evidence: prior {sidecar} changed since the plan"


@_skip_no_bash
@pytest.mark.parametrize(
    ("sidecar", "rewrite"),
    [
        pytest.param("review-validation.json", _rewrite_carried_validation, id="validation"),
        pytest.param("findings.jsonl", _rewrite_carried_finding, id="findings"),
    ],
)
def test_refused_carry_stays_out_of_intake(
    prior: Path,
    tmp_path: Path,
    sidecar: str,
    rewrite,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The parent keeps a canonically named report out of explicit and PR-based intake after carry refusal."""
    report = _publish_fill_run(prior, tmp_path)
    sentinels = _parent_records(tmp_path, report)
    prepare = _run(_block(_POST_AGENT, "_ORIGINAL_DIR"), tmp_path, sentinels)
    assert prepare.returncode == 0, prepare.stdout + prepare.stderr
    prior.with_name(sidecar).write_bytes(rewrite(report.parent))

    assert fgs.main(["verify", "--report", str(report)]) == 1
    assert frr.main(["--report", str(report), "--producer", "--publish", "--fill-gaps"]) == 1
    assert frr.main(["--report", str(report)]) == 1
    assert frr.main(["--report", str(report), "--assess"]) == 2
    assert not frr.gate_line(report)
    monkeypatch.chdir(tmp_path)
    path_out = tmp_path / "intake-path"
    assert frr.main(["--pr", "8", "--path-out", str(path_out)]) == 1
    assert not path_out.read_bytes()
    with pytest.raises(fgs.FillGapsBlocked, match="has not passed"):
        fgs.build_plan(fgs.PlanRequest("8", report, ["QA specialist"], [], _FULL_HEAD))
    assert "publication" in capsys.readouterr().out


@_skip_no_bash
@pytest.mark.parametrize("has_original", [True, False])
def test_parent_restores_only_the_original_lineup(tmp_path: Path, has_original: bool) -> None:
    """Recovery copies the launch decision with unslotted roles, or refuses without that record."""
    report_dir = tmp_path / ".reports/review/pr-8/run-001"
    report_dir.mkdir(parents=True)
    (report_dir / "head-sha.txt").write_text(_PRIOR_HEAD + "\n", encoding="utf-8", newline="\n")
    original = b"qa | spawned\ndocs+lint | promoted-unslotted: migration | roles: Documentation reviewer\n"
    lineup = report_dir / "lineup.md"
    spawned_only = b"qa | spawned\n"
    lineup.write_bytes(spawned_only)

    sentinels = _parent_records(tmp_path, report_dir / "review-report.md")
    if has_original:
        (Path(sentinels["oss-review-run-dir"]) / "lineup.launch.md").write_bytes(original)
    result = _run(_block(_POST_AGENT, "--restore-lineup"), tmp_path, sentinels)

    assert result.returncode == (0 if has_original else 1), result.stdout + result.stderr
    assert lineup.read_bytes() == (original if has_original else spawned_only)


@_skip_no_bash
@pytest.mark.parametrize("defect", ["stale-head", "altered-carry", "missing-plan", "same-head-other-run", "intact"])
def test_terminal_release_requires_the_frozen_run_and_carried_evidence(
    prior: Path, tmp_path: Path, defect: str
) -> None:
    """Exercise release against intact and damaged fill-gaps publications with retained blocked evidence."""
    report = _publish_fill_run(prior, tmp_path)
    sentinels = _parent_records(tmp_path, report)
    marker = report.with_name("review-publication.pending")
    marker.touch()
    head = "b" * 40 if defect == "stale-head" else _PRIOR_HEAD
    header = report.read_text().replace("Gate: REVIEW_V1_BLOCK", f"Gate: REVIEW_V1_REJECT_SCOPE @{head}")
    report.write_text(header.replace("Outcome: MAJOR_REVISION", "Outcome: REJECT"), encoding="utf-8")
    data = _read_envelope(report.parent)
    data.update(source_outcome="REJECT", source_rating=5)
    _write_run(report.parent, data, _read_rows(report.parent))
    _damage_terminal_inputs(report, sentinels, defect)
    release = _run(_block(_POST_AGENT, "--publish-rejection"), tmp_path, sentinels)
    assert release.returncode == (0 if defect == "intact" else 1), release.stdout + release.stderr
    assert marker.exists() == (defect != "intact")


@pytest.mark.parametrize("defect", ["stale-head", "altered-carry", "missing-plan", "same-head-other-run", "intact"])
def test_terminal_helper_enforces_evidence_without_the_shell_recipe(
    prior: Path, tmp_path: Path, defect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct rejection release binds the frozen head, allocated run and fill-gaps carry state."""
    report = _publish_fill_run(prior, tmp_path)
    sentinels = _bind_parent(tmp_path, report, monkeypatch)
    marker = report.with_name("review-publication.pending")
    marker.touch()
    head = "b" * 40 if defect == "stale-head" else _PRIOR_HEAD
    header = report.read_text().replace("Gate: REVIEW_V1_BLOCK", f"Gate: REVIEW_V1_REJECT_SCOPE @{head}")
    report.write_text(header.replace("Outcome: MAJOR_REVISION", "Outcome: REJECT"), encoding="utf-8")
    data = _read_envelope(report.parent)
    data.update(source_outcome="REJECT", source_rating=5)
    _write_run(report.parent, data, _read_rows(report.parent))
    _damage_terminal_inputs(report, sentinels, defect)

    assert frr.main(["--report", str(report), "--publish-rejection"]) == (0 if defect == "intact" else 1)
    assert marker.exists() == (defect != "intact")


def _damage_terminal_inputs(report: Path, sentinels: dict[str, str], defect: str) -> None:
    """Introduce one boundary failure without changing the other publication records."""
    parent = Path(sentinels["oss-review-run-dir"])
    if defect == "altered-carry":
        _alter_carried_candidate(report.parent)
    elif defect == "missing-plan":
        (parent / "fill-gaps.json").unlink()
        report.with_name("fill-gaps.json").unlink()
    elif defect == "same-head-other-run":
        (parent / "report-dir.txt").write_text(report.parent.with_name("run-003").as_posix() + "\n", encoding="utf-8")


@pytest.mark.parametrize("sidecar", ["review-validation.json", "findings.jsonl"])
def test_carry_check_refuses_byte_changes_with_identical_records(
    prior: Path, tmp_path: Path, sidecar: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The plan commits to the sidecar bytes, including formatting discarded by the parsers."""
    report = _publish_fill_run(prior, tmp_path)
    path = prior.with_name(sidecar)
    path.write_bytes(path.read_bytes() + b"\n")

    assert fgs.main(["verify", "--report", str(report)]) == 1
    assert capsys.readouterr().out.strip() == f"[gate] parent evidence: prior {sidecar} changed since the plan"


@pytest.mark.parametrize(
    "plan_fields",
    [
        pytest.param({}, id="missing-both-digests"),
        pytest.param({"prior_sha256": {"review-validation.json": "a" * 64}}, id="missing-findings-digest"),
        pytest.param(
            {"prior_sha256": {"review-validation.json": "g" * 64, "findings.jsonl": "a" * 64}},
            id="nonhex-validation-digest",
        ),
    ],
)
def test_carry_check_requires_both_prior_sidecar_digests(
    prior: Path, tmp_path: Path, plan_fields: dict, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unversioned plan needs two valid digests before carry verification can run."""
    report = _publish_fill_run(prior, tmp_path)
    plan_path = report.with_name(fgs.PLAN_NAME)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    plan.pop("prior_sha256", None)
    plan.update(plan_fields)
    plan_path.write_text(json.dumps(plan), encoding="utf-8")

    assert fgs.main(["verify", "--report", str(report)]) == 1
    assert capsys.readouterr().out.strip() == (
        "[gate] parent evidence: prior fill-gaps.json lacks valid SHA-256 digests for both sidecars"
    )


def _replace_sidecar(path: Path, content: str | None) -> None:
    """Make evidence missing or replace it with the exact malformed input of a case."""
    if content is None:
        path.unlink()
    else:
        path.write_text(content, encoding="utf-8", newline="\n")


def test_minting_refuses_a_ledger_over_the_size_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A findings file larger than the cap is refused with a BLOCKED line instead of being read whole.

    The cap is lowered for the test so the fixture stays a few bytes; the real limit is 10 MB.
    """
    ledger = tmp_path / "findings.jsonl"
    ledger.write_text(json.dumps(_row("V1")) + "\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(mfi, "_MAX_JSONL_BYTES", 8)
    assert mfi.main([str(ledger)]) == 1
    assert "over the 8-byte cap" in capsys.readouterr().err


def test_minting_with_carry_from_keeps_carried_row_ids(prior: Path, tmp_path: Path) -> None:
    """A published row colliding with a carried row is minted around it, so the carry check still passes.

    Both rows share section, file and title; the published one's text outranks the carried one's, which used to push the
    carried row to the ``-2`` suffix and fail the carry check that its row stay verbatim.
    """
    row = {**_row("V2"), "file": "src/a.py", "full_text": "alpha"}
    prior_rows = prior.parent / "findings.jsonl"
    _write_run(prior.parent, json.loads((prior.parent / "review-validation.json").read_text()), [row])
    assert mfi.main([str(prior_rows)]) == 0
    report = _publish_fill_run(prior, tmp_path)
    carried = mfi.read_jsonl(prior_rows)[0]
    _write_run(report.parent, json.loads(report.with_name("review-validation.json").read_text()), [carried])
    with report.with_name("findings.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({**row, "candidate_id": "V1b", "full_text": "beta"}) + "\n")
    assert mfi.main([str(report.with_name("findings.jsonl")), "--carry-from", str(prior_rows)]) == 0
    assert fgs.verify_carry(report) == []


@_skip_no_bash
def test_finding_missing_candidate_only_publishes_its_row(prior: Path, tmp_path: Path) -> None:
    """Naming a CONFIRMED candidate that lost its findings row carries it and schedules only the row, no re-validation.

    PR 8's V1b was confirmed by the parent on the reviewed head, but its actionable row never reached findings.jsonl —
    the validator's critical ``finding-missing`` gap. The proof is intact, so the run spends no verifier and no
    dimension agent: one consolidator spawn publishes the row while the candidate record stays verbatim.
    """
    gate = _run(_gate(), tmp_path, _gate_sentinels(tmp_path, "", "V1b"))
    assert gate.returncode == 0, gate.stdout + gate.stderr
    assert "re-validate: none" in gate.stdout
    assert "publish missing findings row (CONFIRMED, no re-validation): V1b" in gate.stdout
    assert "cost: 1 agent spawn(s)" in gate.stdout
    plan = json.loads((tmp_path / f"oss-review-fill-plan-{_SESSION}").read_text(encoding="utf-8"))
    assert (plan["candidates"], plan["publish_rows"], plan["units"]) == ([], ["V1b"], [])
    assert "V1b" in plan["carried"]["candidates"]


def test_stale_confirmed_candidate_is_revalidated_not_published(prior: Path) -> None:
    """A CONFIRMED candidate lacking its row but bound to another revision needs fresh proof, not just its row.

    Publishing a row on stale evidence would turn an outdated confirmation into an action item; only a confirmation on
    the reviewed head may skip re-validation.
    """
    data = _read_envelope(prior.parent)
    data["candidates"][3]["revision"] = "0123456789ab"
    (prior.parent / "review-validation.json").write_text(json.dumps(data), encoding="utf-8")
    plan = fgs.build_plan(fgs.PlanRequest("8", prior, [], ["V1b"], _FULL_HEAD))
    assert (plan["candidates"], plan["publish_rows"]) == (["V1b"], [])


def test_stale_carried_candidate_blocks_unless_selected(prior: Path) -> None:
    """A carried candidate bound to another revision cannot be carried; naming it for re-validation is the way out.

    The publication gate compares every candidate revision to the new run's head exactly, so carrying stale evidence
    would publish a run the gate rejects — the plan refuses it up front instead.
    """
    data = _read_envelope(prior.parent)
    data["candidates"][1]["revision"] = "0123456789ab"
    (prior.parent / "review-validation.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(fgs.FillGapsBlocked, match="V20"):
        fgs.build_plan(fgs.PlanRequest("8", prior, ["QA specialist"], [], _FULL_HEAD))
    # V1b is named too: carried without its findings row it would itself break the publication gate.
    plan = fgs.build_plan(fgs.PlanRequest("8", prior, [], ["V20", "V1b"], _FULL_HEAD))
    assert (plan["candidates"], plan["publish_rows"]) == (["V20"], ["V1b"])


def _mutate_prior(prior: Path, mutate) -> None:
    """Rewrite the prior run's envelope through one damaging mutation."""
    sidecar = prior.parent / "review-validation.json"
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    mutate(data)
    sidecar.write_text(json.dumps(data), encoding="utf-8", newline="\n")


def _check_without_environment(data: dict) -> None:
    """Strip the environment from carried V2's only check, as in the probe that published a doomed run."""
    data["candidates"][4]["checks"][0].pop("environment")


def _unbacked_software_engineer(data: dict) -> None:
    """Leave the Software engineer assessment without evidence."""
    data["assessments"][0]["evidence"] = []


def _v20_without_capability(data: dict) -> None:
    """Drop the missing-capability note from open V20, a record field the validator grades only as a label slip."""
    data["candidates"][1]["missing_capability"] = ""


def _v20_concern_without_owner(data: dict) -> None:
    """Leave open V20's concern without an owner, which the validator grades only as bookkeeping."""
    data["open_concerns"][1]["owner"] = ""


def _concern_for_confirmed_v2(data: dict) -> None:
    """File an open concern against CONFIRMED V2, which the gate rejects as not matching the open candidates."""
    data["open_concerns"].append({**data["open_concerns"][0], "candidate_id": "V2"})


def _concern_for_unknown_candidate(data: dict) -> None:
    """File an open concern against an id that is no candidate of the run."""
    data["open_concerns"].append({**data["open_concerns"][0], "candidate_id": "V99"})


def _duplicate_v20_concern(data: dict) -> None:
    """File a second, differently owned concern for open V20; the validator grades it only as bookkeeping."""
    data["open_concerns"].append({**_concern("V20"), "owner": "performance"})


def _null_aggregate_missing_engineer(data: dict) -> None:
    """Leave a null aggregate whose only completed reviewer is undecidable while the Software engineer never returned.

    The missing reviewer makes the aggregate ``incomplete``, which outranks the ``blocked`` label a null aggregate
    otherwise needs, so both assessments publish verbatim under ``readiness: incomplete`` without any re-run reviewer.
    """
    data.update(source_outcome=None, source_rating=None, readiness="blocked")
    data["assessments"] = [
        {**assessment("Performance engineer", "blocked"), "source_outcome": None, "source_rating": None},
        {
            **assessment("Software engineer", "incomplete"),
            "presence": "missing",
            "source_outcome": None,
            "source_rating": None,
            "rationale": "",
            "evidence": [],
        },
    ]
    data["candidates"] = [record for record in data["candidates"] if record["id"] in {"V1b", "V2"}]
    data["open_concerns"] = []


def _null_aggregate_all_reviewers_missing(data: dict) -> None:
    """Leave a null aggregate whose two reviewers both never returned, so no carried assessment supports any outcome.

    A null aggregate needs a completed undecidable reviewer and a judged one needs a reviewer that judged; a missing
    reviewer is neither, so only a re-run reviewer, either one, can supply the aggregate outcome.
    """
    data.update(source_outcome=None, source_rating=None, readiness="incomplete")
    missing = {"presence": "missing", "source_outcome": None, "source_rating": None, "rationale": "", "evidence": []}
    data["assessments"] = [
        {**assessment("Performance engineer", "incomplete"), **missing},
        {**assessment("Software engineer", "incomplete"), **missing},
    ]
    data["candidates"] = [record for record in data["candidates"] if record["id"] in {"V1b", "V2"}]
    data["open_concerns"] = []


def _null_aggregate_over_judged_reviewers(data: dict) -> None:
    """Label the aggregate outcome null although every reviewer judged MAJOR_REVISION: an aggregate label slip only.

    The new consolidator recomputes the aggregate outcome over the merged assessments, so the carried judgments let it
    write a judged outcome without re-running any reviewer.
    """
    data.update(source_outcome=None, source_rating=None, readiness="blocked")


def _v1b_check_without_environment(data: dict) -> None:
    """Break the only check of rowless CONFIRMED V1b, so its record cannot be carried verbatim."""
    data["candidates"][3]["checks"][0].pop("environment")


def _concern_for_confirmed_v1b(data: dict) -> None:
    """File an open concern against rowless CONFIRMED V1b, which a carried copy could never drop."""
    data["open_concerns"].append(_concern("V1b"))


@pytest.mark.parametrize(
    ("mutate", "roles", "candidates", "expected"),
    [
        pytest.param(
            _check_without_environment,
            ["QA specialist"],
            ["V13", "V1b"],
            "carried record(s) V2 fail candidate 'V2' has an incomplete check",
            id="carried-invalid-candidate",
        ),
        pytest.param(
            None,
            ["QA specialist"],
            ["V13"],
            "carried record(s) V1b fail CONFIRMED candidate(s) without findings.jsonl row: V1b",
            id="carried-rowless-confirmed",
        ),
        pytest.param(
            _unbacked_software_engineer,
            ["QA specialist"],
            ["V1b"],
            "carried record(s) Software engineer fail completed assessment 'Software engineer' lacks coverage",
            id="carried-unbacked-assessment",
        ),
        pytest.param(
            _v20_without_capability,
            ["QA specialist"],
            ["V13", "V1b"],
            "carried record(s) V20 fail UNVERIFIED candidate 'V20' lacks missing_capability",
            id="carried-unverified-without-capability",
        ),
        pytest.param(
            _v20_concern_without_owner,
            ["QA specialist"],
            ["V13", "V1b"],
            "carried record(s) V20 fail open concern lacks candidate_id, owner, next_check or closure",
            id="carried-incomplete-concern",
        ),
        pytest.param(
            _concern_for_confirmed_v2,
            ["QA specialist"],
            ["V13", "V1b"],
            "carried record(s) V2 fail open_concerns ['V2', 'V20', 'V21'] must match open candidates",
            id="carried-concern-on-confirmed",
        ),
        pytest.param(
            _concern_for_unknown_candidate,
            ["QA specialist"],
            ["V13", "V1b"],
            "carried records cannot pass the publication gate (concern-unknown-candidate V99); run a full",
            id="concern-for-unknown-candidate",
        ),
        pytest.param(
            _duplicate_v20_concern,
            ["QA specialist"],
            ["V13", "V1b"],
            "carried record(s) V20 fail open_concerns ['V20', 'V20', 'V21'] must match open candidates",
            id="carried-duplicate-concern",
        ),
        pytest.param(
            _null_aggregate_all_reviewers_missing,
            [],
            ["V1b"],
            "carried record(s) Software engineer fail no carried assessment supports an aggregate outcome",
            id="no-reviewer-supports-an-aggregate-outcome",
        ),
    ],
)
def test_carried_record_the_gate_rejects_blocks_the_plan(
    prior: Path, mutate, roles: list[str], candidates: list[str], expected: str
) -> None:
    """A record the plan would copy verbatim but the publication gate rejects refuses the plan before any spawn.

    Otherwise the consolidator copies it, the publication gate refuses the new run, the re-spawn is told both to keep it
    verbatim and to correct it, and the dead run becomes the PR's newest report. The refusal names the carried record
    whose addition to the request repairs it, with the publication gate's own reason; a concern naming no candidate of
    the run is repaired by no addition, so it sends the caller to a full review instead.
    """
    _mutate_prior(prior, mutate or (lambda _data: None))
    with pytest.raises(fgs.FillGapsBlocked, match=re.escape(expected)):
        fgs.build_plan(fgs.PlanRequest("8", prior, roles, candidates, _FULL_HEAD))


@pytest.mark.parametrize(
    ("mutate", "roles", "candidates"),
    [
        pytest.param(None, ["QA specialist"], ["V13", "V1b"], id="pr8-shape-coverage-and-labels-only"),
        pytest.param(_check_without_environment, ["QA specialist"], ["V1b", "V2"], id="invalid-candidate-revalidated"),
        pytest.param(_unbacked_software_engineer, ["Software engineer"], ["V1b"], id="unbacked-assessment-rerun"),
        pytest.param(
            _v20_without_capability, ["QA specialist"], ["V1b", "V20"], id="unverified-without-capability-rerun"
        ),
        pytest.param(
            _v20_concern_without_owner, ["QA specialist"], ["V1b", "V20"], id="incomplete-concern-revalidated"
        ),
        pytest.param(_concern_for_confirmed_v2, ["QA specialist"], ["V1b", "V2"], id="extra-concern-revalidated"),
        pytest.param(
            _null_aggregate_missing_engineer,
            ["Software engineer"],
            ["V1b"],
            id="missing-reviewer-rerun-supplies-judgment",
        ),
        pytest.param(_null_aggregate_missing_engineer, [], ["V1b"], id="null-aggregate-missing-reviewer-incomplete"),
        pytest.param(_null_aggregate_over_judged_reviewers, [], ["V1b"], id="null-aggregate-label-slip-recomputed"),
    ],
)
def test_named_or_recomputed_gaps_still_plan(prior: Path, mutate, roles: list[str], candidates: list[str]) -> None:
    """Gaps the new run repairs never refuse: named records, coverage, readiness labels and concern bookkeeping.

    The PR 8 shape keeps blocked reviewers (critical for QA), open candidates under a wrong ``complete`` label and a
    rowless confirmed candidate; naming QA and V1b, or the broken record itself, is exactly what fill-gaps is for. A
    null aggregate over a missing reviewer plans with or without that reviewer re-run: a missing reviewer makes the
    aggregate ``incomplete``, which outranks ``blocked``. A null aggregate over reviewers who all judged is a label the
    new consolidator recomputes from the carried judgments, so it needs no re-run reviewer either.
    """
    _mutate_prior(prior, mutate or (lambda _data: None))
    plan = fgs.build_plan(fgs.PlanRequest("8", prior, roles, candidates, _FULL_HEAD))
    assert plan["roles"] == roles


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(_v1b_check_without_environment, id="record-breaks-a-rule"),
        pytest.param(_concern_for_confirmed_v1b, id="record-has-an-open-concern"),
    ],
)
def test_rowless_record_unfit_to_carry_is_revalidated(prior: Path, mutate) -> None:
    """A named rowless CONFIRMED candidate whose record cannot be carried verbatim is re-validated, not row-published.

    Publishing only its row would carry the broken record or its stray concern unchanged, and the plan would then refuse
    the very candidate the caller already named; re-validation replaces the record instead.
    """
    _mutate_prior(prior, mutate)
    plan = fgs.build_plan(fgs.PlanRequest("8", prior, ["QA specialist"], ["V13", "V1b"], _FULL_HEAD))
    assert (plan["candidates"], plan["publish_rows"]) == (["V13", "V1b"], [])


def _write_rows(prior: Path, rows: list) -> None:
    """Replace the prior run's findings rows."""
    (prior.parent / "findings.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


@pytest.mark.parametrize(
    ("rows", "candidates", "expected"),
    [
        pytest.param(
            [without(_row("V2"), "change", "author")],
            ["V13", "V1b"],
            "carried record(s) V2 fail findings.jsonl finding 1 missing change, author (candidate 'V2'; resolve's merge",
            id="pre-producer-row",
        ),
        pytest.param(
            [without(_row("V2"), "id")],
            ["V13", "V1b"],
            "carried record(s) V2 fail findings.jsonl finding 1 missing id (candidate 'V2'; resolve's merge",
            id="id-less-row-mint-would-re-mint",
        ),
        pytest.param(
            [{**_row("V2"), "id": 7}],
            ["V13", "V1b"],
            "carried record(s) V2 fail findings.jsonl finding 1 field id is int, not text (candidate 'V2';",
            id="non-string-id",
        ),
        pytest.param(
            [{**_row("V2"), "severity": "major"}],
            ["V13", "V1b"],
            "carried record(s) V2 fail findings.jsonl finding 1 has unknown severity 'major' (candidate 'V2';",
            id="unknown-severity",
        ),
        pytest.param(
            [_row("V2"), {**_row("V1b"), "id": "f-V2"}],
            ["V13"],
            "carried record(s) V2 fail findings.jsonl findings 1 and 2 share id 'f-V2' (candidate 'V2', 'V1b';",
            id="shared-id",
        ),
    ],
)
def test_carried_row_the_producer_gate_rejects_blocks_until_its_candidate_is_named(
    prior: Path, rows: list, candidates: list[str], expected: str
) -> None:
    """A carried row resolve's merge cannot use refuses the plan, naming the candidate whose re-validation replaces it.

    The fill-gaps run must carry the row verbatim, and ``oss:review``'s producer gate refuses a run publishing a row the
    merge cannot use: a repaired row fails the carry check, a verbatim one the producer gate, and an id-less one is
    re-minted by ``mint_finding_ids.py --carry-from``. The intake gate never looks at these fields, so only the planner
    stops the dead run before any spawn; naming the candidate re-validates it and replaces its rows.
    """
    _write_rows(prior, rows)
    with pytest.raises(fgs.FillGapsBlocked, match=re.escape(expected)):
        fgs.build_plan(fgs.PlanRequest("8", prior, ["QA specialist"], candidates, _FULL_HEAD))
    plan = fgs.build_plan(fgs.PlanRequest("8", prior, ["QA specialist"], [*candidates, "V2"], _FULL_HEAD))
    assert "V2" in plan["candidates"]


def test_carry_no_addition_repairs_sends_to_full_review(prior: Path) -> None:
    """A carried row no request can name or replace refuses with the gate's reason and a full-review pointer.

    The junk line belongs to no candidate, so adding every carried role and candidate still publishes it.
    """
    with (prior.parent / "findings.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write('"junk"\n')
    expected = "carried records cannot pass the publication gate (findings.jsonl row is not contract_version=1"
    with pytest.raises(fgs.FillGapsBlocked, match=re.escape(expected)):
        fgs.build_plan(fgs.PlanRequest("8", prior, ["QA specialist"], ["V13", "V1b"], _FULL_HEAD))


def _triage_header_reject(report: Path) -> Path:
    """Record a terminal rejection in the prior run's header."""
    text = report.read_text(encoding="utf-8").replace("Gate: REVIEW_V1_PASS", "Gate: REVIEW_V1_REJECT_SCOPE @abcdef1")
    report.write_text(text, encoding="utf-8", newline="\n")
    return report


def _triage_pending_row(report: Path) -> None:
    """Publish an extra V2 row that is not CONFIRMED, graded as an unattributed ``finding-invalid``."""
    with report.with_name("findings.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({**_row("V2"), "id": "f-x", "validation_status": "PENDING"}) + "\n")


def _triage_duplicate_row(report: Path) -> None:
    """Publish V2's row twice, graded as ``finding-duplicate`` naming V2."""
    with report.with_name("findings.jsonl").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(_row("V2")) + "\n")


def _triage_unmergeable_row(report: Path) -> None:
    """Rewrite V2's row without the change and author fields resolve's merge needs, a row no gap grades."""
    _write_rows(report, [without(_row("V2"), "change", "author")])


def _triage_pending_row_only_gap(report: Path) -> None:
    """Leave the header disagreement and the unattributed V2 row as the only gaps, neither naming a subject."""
    _triage_header_only_gap(report)
    _triage_pending_row(report)


def _triage_no_head(report: Path) -> Path:
    """Remove the recorded head, so an unchanged PR head cannot be proven."""
    report.with_name("head-sha.txt").unlink()
    return report


def _triage_non_hex_head(report: Path) -> Path:
    """Record a head that is no commit id, so it cannot prove the PR head unchanged."""
    report.with_name("head-sha.txt").write_text("not-a-sha\n", encoding="utf-8", newline="\n")
    return report


def _triage_unreadable_sidecar(report: Path) -> Path:
    """Corrupt the prior envelope, so no record of the run can be carried."""
    report.with_name("review-validation.json").write_text("{not json", encoding="utf-8", newline="\n")
    return report


def _triage_legacy_layout(report: Path) -> Path:
    """Move the run to a pre-run-directory flat layout, which no fill-gaps run completes."""
    legacy = report.parents[2] / "2026-10-01T00-00-00Z"
    report.parent.rename(legacy)
    return legacy / report.name


def _triage_no_pr(report: Path) -> Path:
    """Drop the header's ``PR:`` field, so with no ``--pr`` the verdict knows no PR number."""
    report.write_text(report.read_text(encoding="utf-8").replace("PR: #8\n", ""), encoding="utf-8", newline="\n")
    return report


@pytest.mark.parametrize(
    ("damage", "pr", "cause", "pointer"),
    [
        pytest.param(_triage_header_reject, "8", "prior run is a terminal REJECT", "8", id="reject-run"),
        pytest.param(_triage_no_head, "8", "prior run has no head-sha.txt", "8", id="no-recorded-head"),
        pytest.param(
            _triage_non_hex_head, "8", "prior head-sha.txt is not a 7-40 or 64 hex commit id", "8", id="non-hex-head"
        ),
        pytest.param(
            _triage_unreadable_sidecar, "8", "prior run has no readable review-validation.json", "8", id="bad-sidecar"
        ),
        pytest.param(
            _triage_legacy_layout, "8", "is not a report under .reports/review/pr-8/", "8", id="legacy-layout"
        ),
        pytest.param(_triage_no_pr, "", "no PR number is known", "<PR>", id="no-pr"),
    ],
)
def test_triage_refusal_points_to_a_full_review(prior: Path, damage, pr: str, cause: str, pointer: str) -> None:
    """A run ``plan`` would refuse outright gets a not-admissible verdict whose reason ends with a full-review pointer.

    Each shape used to get a targeted rerun offered by resolve's prose rules while ``plan`` refused it, then its reason
    came back bare: resolve puts the reason in the question summary as the way forward, and its menu offers no targeted
    rerun, so the reason must never ask for an addition and must always name the full review.
    """
    report = damage(prior)
    verdict = fgs.triage(report, pr, lambda _pr: False)
    assert (verdict.admissible, verdict.required_roles, verdict.required_candidates, verdict.roles) == (
        False,
        [],
        [],
        [],
    )
    assert verdict.reason.startswith("targeted rerun not possible (")
    assert cause in verdict.reason
    assert verdict.reason.endswith(f"); run a full /oss:review {pointer}")
    assert "--roles/--candidates" not in verdict.reason


def _triage_header_only_gap(report: Path) -> None:
    """Leave only a header/sidecar disagreement, a gap that names no role or candidate."""
    _mutate_prior(
        report,
        lambda data: data.update(
            readiness="blocked",
            assessments=[assessment("Software engineer", "complete")],
            candidates=[record for record in data["candidates"] if record["id"] == "V2"],
            open_concerns=[],
        ),
    )


def _triage_outcome_slip_only_gap(report: Path) -> None:
    """Label the aggregate outcome null over a reviewer who judged, in an envelope the header agrees with."""
    _triage_header_only_gap(report)
    _mutate_prior(report, lambda data: data.update(source_outcome=None, source_rating=None))
    text = report.read_text(encoding="utf-8").replace("Readiness: complete", "Readiness: blocked")
    report.write_text(text.replace("Outcome: MAJOR_REVISION", "Outcome: null"), encoding="utf-8", newline="\n")


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(_triage_header_only_gap, id="header-disagreement"),
        pytest.param(_triage_outcome_slip_only_gap, id="aggregate-outcome-slip"),
    ],
)
def test_triage_offers_every_plannable_subject_when_nothing_is_required(prior: Path, damage) -> None:
    """A gap outside every record still admits a rerun: nothing is required and every plannable subject is optional.

    No gap names a role or candidate, yet any rerun publishes a fresh header and recomputes the aggregate labels, so the
    request naming any one recorded subject plans. Triage used to refuse these as needing a full review while ``plan``
    accepted ``--roles "Software engineer"`` and ``--candidates V2``.
    """
    damage(prior)
    verdict = fgs.triage(prior, "8", lambda _pr: False)
    assert verdict == fgs.TriageVerdict(admissible=True, roles=["Software engineer"], candidates=["V2"], pr="8")
    plan = fgs.build_plan(fgs.PlanRequest("8", prior, verdict.roles, verdict.candidates, _FULL_HEAD))
    assert (plan["roles"], plan["candidates"]) == (["Software engineer"], ["V2"])


@pytest.mark.parametrize(
    ("damage", "required_roles", "required_candidates"),
    [
        pytest.param(_triage_pending_row, ["QA specialist"], ["V2", "V1b"], id="unattributed-invalid-row"),
        pytest.param(_triage_duplicate_row, ["QA specialist"], ["V2", "V1b"], id="duplicated-row"),
        pytest.param(_triage_pending_row_only_gap, [], ["V2"], id="unattributed-row-is-the-only-gap"),
        pytest.param(_triage_unmergeable_row, ["QA specialist"], ["V2", "V1b"], id="row-resolve-cannot-merge"),
    ],
)
def test_triage_requires_the_record_whose_rows_need_replacing(
    prior: Path, damage, required_roles: list[str], required_candidates: list[str]
) -> None:
    """A rerun that plans is offered even when the record it must replace is one no gap names.

    A stray non-CONFIRMED row names V2, but the grader attributes it to nobody; a duplicated row names V2 directly. Both
    used to make triage refuse while ``plan`` accepted ``--candidates V2``, so resolve offered only a full rerun. A V2
    row lacking the fields resolve's merge needs passes the intake gate, so no gap names it, yet carrying it would fail
    the producer gate; triage used to offer the rerun without V2 and ``plan`` then refused it. Re-validating V2 replaces
    every one of its rows, so V2 is required, and the required set alone plans.
    """
    damage(prior)
    verdict = fgs.triage(prior, "8", lambda _pr: False)
    assert (verdict.admissible, verdict.required_roles, verdict.required_candidates) == (
        True,
        required_roles,
        required_candidates,
    )
    request = fgs.PlanRequest("8", prior, verdict.required_roles, verdict.required_candidates, _FULL_HEAD)
    assert "V2" in fgs.build_plan(request)["candidates"]


def test_triage_lists_required_and_optional_subjects(prior: Path) -> None:
    """The PR 8 shape is admissible: V1b and the QA specialist are required, every other gap subject is optional.

    Carrying V1b without its row can never pass the gate. The blocked reviewers and mislabelled open candidates carry
    under a ``blocked`` aggregate, so re-running them is optional, except the QA specialist: its per-PR security scan is
    mandatory, so a gap naming it is never left to the caller's choice.
    """
    assert fgs.triage(prior, "8", lambda _pr: None) == fgs.TriageVerdict(
        admissible=True,
        reason="",
        required_roles=["QA specialist"],
        required_candidates=["V1b"],
        roles=["Software engineer", "Performance engineer", "Challenger"],
        candidates=["V13", "V20", "V21"],
        pr="8",
    )


def test_triage_requires_a_candidate_whose_concern_cannot_carry(prior: Path) -> None:
    """An open concern missing its owner can only be rebuilt by re-validating its candidate, so V13 becomes required.

    A selection holding only the blocked reviewer used to pass triage and then fail the planner on V13's concern.
    """
    _mutate_prior(prior, lambda data: data["open_concerns"][0].update(owner=""))
    verdict = fgs.triage(prior, "8", lambda _pr: False)
    assert (verdict.admissible, verdict.required_candidates) == (True, ["V13", "V1b"])


@pytest.mark.parametrize(
    ("role", "bridge"),
    [
        pytest.param("QA, security", "available", id="name-holds-a-comma"),
        pytest.param("Codex security", "absent", id="bridge-role-not-runnable"),
    ],
)
@mock.patch("fill_gaps_scope.bridge_status", autospec=True)
def test_triage_refuses_when_a_gap_names_a_qa_role_no_request_can_include(
    bridge_status: mock.Mock, prior: Path, role: str, bridge: str
) -> None:
    """A blocked QA or security reviewer that ``--roles`` cannot name or ``plan`` cannot re-run makes the rerun refuse.

    Its per-PR security scan is mandatory, so a gap naming it is never optional. Triage used to drop such a role from
    the selectable subjects silently and admit a rerun that would publish without the security scan.
    """
    bridge_status.return_value = bridge
    _mutate_prior(prior, lambda data: data["assessments"].append(assessment(role, "blocked")))
    verdict = fgs.triage(prior, "8", lambda _pr: False)
    assert (verdict.admissible, verdict.required_roles, verdict.roles, verdict.candidates) == (False, [], [], [])
    assert f"QA/security role(s) {role!r} named by a gap cannot be named in --roles or re-run" in verdict.reason
    assert verdict.reason.endswith("; run a full /oss:review 8")


def test_triage_required_subjects_always_plan(prior: Path) -> None:
    """Any request holding the required subjects plans, even when the required reviewer has an interchangeable twin.

    Either reviewer re-run here can supply the aggregate outcome, so neither is needed on its own; triage still names
    one as required, because a request naming only V1b would be refused.
    """
    _mutate_prior(prior, _null_aggregate_all_reviewers_missing)
    verdict = fgs.triage(prior, "8", lambda _pr: False)
    assert (verdict.required_roles, verdict.required_candidates, verdict.roles) == (
        ["Software engineer"],
        ["V1b"],
        ["Performance engineer"],
    )
    request = fgs.PlanRequest("8", prior, verdict.required_roles, verdict.required_candidates, _FULL_HEAD)
    assert fgs.build_plan(request)["publish_rows"] == ["V1b"]
    with pytest.raises(fgs.FillGapsBlocked, match="carried record"):
        fgs.build_plan(fgs.PlanRequest("8", prior, [], ["V1b"], _FULL_HEAD))


@mock.patch("find_review_report.current_head_sha", autospec=True, return_value="f" * 40)
def test_triage_cli_drops_the_rerun_when_the_head_moved(
    current_head: mock.Mock, prior: Path, capsys: pytest.CaptureFixture
) -> None:
    """A moved PR head makes the targeted rerun inadmissible, checked with gh through the validator's own helper.

    ``plan`` refuses a moved head; triage used to keep offering the rerun for a critical report anyway.
    """
    assert fgs.main(["triage", "--report", str(prior), "--pr", "8"]) == 0
    verdict = json.loads(capsys.readouterr().out)
    assert (verdict["admissible"], [call.args[0] for call in current_head.call_args_list]) == (False, ["8"])
    assert verdict["reason"].startswith(f"PR head moved since the run reviewed {_PRIOR_HEAD}")


@pytest.mark.parametrize(
    ("head_moved", "pr", "admissible"),
    [
        pytest.param(None, "n/a", True, id="unknown-head-report-mode"),
        pytest.param(False, "", True, id="unchanged-head-empty-pr"),
        pytest.param(True, "8", False, id="moved-head"),
        pytest.param(False, "#8", True, id="non-digit-pr"),
    ],
)
@mock.patch("find_review_report.current_head_sha", autospec=True, return_value="f" * 40)
def test_triage_cli_reuses_the_assessment_line(
    current_head: mock.Mock,
    prior: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture,
    head_moved: bool | None,
    pr: str,
    admissible: bool,
) -> None:
    """``--assessment`` takes the report and ``head_moved`` from resolve's saved ``--assess`` line, never asking gh.

    Resolve's intake has emptied a critical report's path sentinel by then, so the saved line is its only handle on the
    report. An empty, ``n/a`` or non-digit ``--pr`` falls back to the header's ``PR: #8``, which the verdict carries as
    ``pr`` so resolve's rerun options need no second header read; only ``head_moved: true`` blocks.
    """
    gaps = tmp_path / "gaps.json"
    gaps.write_text(json.dumps({"report": prior.as_posix(), "head_moved": head_moved}) + "\n", encoding="utf-8")
    assert fgs.main(["triage", f"--assessment={gaps}", f"--pr={pr}"]) == 0
    verdict = json.loads(capsys.readouterr().out)
    assert (verdict["admissible"], verdict["pr"]) == (admissible, "8")
    current_head.assert_not_called()


@pytest.mark.parametrize(
    ("name", "content"),
    [
        pytest.param("absent.json", "{}\n", id="missing-file"),
        pytest.param("gaps.json", "not json\n", id="not-json"),
        pytest.param("gaps.json", "[]\n", id="not-an-object"),
        pytest.param("gaps.json", '{"head_moved": false}\n', id="no-report-path"),
        pytest.param("gaps.json", '{"report": "r.md", "head_moved": "yes"}\n', id="head-moved-not-bool"),
    ],
)
def test_triage_cli_answers_an_unusable_assessment_with_a_verdict(
    tmp_path: Path, capsys: pytest.CaptureFixture, name: str, content: str
) -> None:
    """An unreadable or malformed assessment file prints a not-admissible verdict and exits 0, never a traceback.

    Resolve stores whatever triage prints as the rerun verdict; a well-formed refusal keeps its question honest, and
    like every not-admissible reason it ends by pointing to a full review. The content always lands in ``gaps.json``, so
    ``absent.json`` names a file that does not exist.
    """
    (tmp_path / "gaps.json").write_text(content, encoding="utf-8")
    gaps = tmp_path / name
    assert fgs.main(["triage", f"--assessment={gaps}", "--pr=8"]) == 0
    verdict = json.loads(capsys.readouterr().out)
    assert (verdict["admissible"], verdict["required_roles"], verdict["candidates"], verdict["pr"]) == (
        False,
        [],
        [],
        "8",
    )
    assert verdict["reason"].startswith(f"targeted rerun not possible (gap assessment {gaps} unreadable or malformed")
    assert verdict["reason"].endswith("); run a full /oss:review 8")


def test_triage_cli_without_a_source_is_a_usage_error(capsys: pytest.CaptureFixture) -> None:
    """Neither ``--report`` nor ``--assessment`` stops with a blocked line and exit 1, not argparse's exit 2.

    Resolve and review read the exit code and the leading ``! BLOCKED`` marker; argparse's default usage error would
    surface as a bare exit 2 with no marker, so triage converts it.
    """
    with pytest.raises(SystemExit) as stop:
        fgs.main(["triage", "--pr", "8"])
    output = capsys.readouterr().out
    assert (stop.value.code, output.startswith("! BLOCKED — ")) == (1, True)
    assert "one of the arguments --report --assessment is required" in output


def test_prior_head_reads_a_full_sha256_commit_id(prior: Path) -> None:
    """A run reviewed in a SHA-256 repository records its full 64-hex head, which fill-gaps reads back unchanged."""
    (prior.parent / "head-sha.txt").write_text("c" * 64 + "\n", encoding="utf-8", newline="\n")
    assert fgs._read_prior(prior, "8").head == "c" * 64


@pytest.mark.parametrize("head", ["abc", "not-a-commit-id", "ABCDEF1234567", "c" * 41, "c" * 65])
def test_prior_head_must_be_a_commit_id(prior: Path, head: str) -> None:
    """A head-sha.txt that is not a 7-40 or 64 hex commit id cannot prove the PR head unchanged.

    The head check is a prefix match, so a one-character or empty-ish stray string would match almost any PR head.
    """
    (prior.parent / "head-sha.txt").write_text(head + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(fgs.FillGapsBlocked, match=re.escape("prior head-sha.txt is not a 7-40 or 64 hex commit id")):
        fgs.build_plan(fgs.PlanRequest("8", prior, ["QA specialist"], ["V1b"], _FULL_HEAD))


@pytest.mark.parametrize(
    ("role", "unit", "file"),
    [
        pytest.param("Software engineer", "review-arch", "foundry--sw-engineer.md", id="software-engineer"),
        pytest.param("QA specialist", "review-qa", "foundry--qa-specialist.md", id="qa-not-ci"),
        pytest.param(
            "Performance engineer", "review-perf-api", "foundry--perf-optimizer.md", id="perf-before-engineer"
        ),
        pytest.param("Solution architect", "review-perf-api", "foundry--solution-architect.md", id="architect"),
        pytest.param("Documentation reviewer", "review-docs-lint", "foundry--doc-scribe.md", id="docs"),
        pytest.param("Linting expert", "review-docs-lint", "foundry--linting-expert.md", id="lint"),
        pytest.param("CI/CD steward", "review-cicd", "oss--cicd-steward.md", id="cicd"),
        pytest.param("Challenger", "review-challenge", "foundry--challenger.md", id="challenger"),
        pytest.param("Codex", "codex", "foundry--codex.md", id="codex-bridge"),
        pytest.param("Security auditor", "review-qa", "foundry--qa-specialist.md", id="security-is-qa"),
        pytest.param("Test engineer", "review-qa", "foundry--qa-specialist.md", id="test-is-qa"),
    ],
)
def test_role_maps_to_its_spawn_unit(role: str, unit: str, file: str) -> None:
    """Free-text role names reach the dimension agent and output file that re-assesses them.

    Reports name reviewers in prose (``Security auditor``, ``Test engineer``); the map must send each to the same spawn
    unit and file the full review uses, with security and test roles riding the QA unit.
    """
    dimension = fgs.map_role(role)
    assert (dimension.unit, dimension.file) == (unit, file)


@pytest.mark.parametrize(
    ("role", "agent"),
    [
        pytest.param("Linked issue analysis", "foundry:sw-engineer", id="issue-root-cause-is-sw-engineer"),
        pytest.param("Documentation reviewer", "foundry:linting-expert", id="docs-rides-linting-led-unit"),
        pytest.param("Linting expert", "foundry:linting-expert", id="lint-leads-merged-unit"),
    ],
)
def test_rerun_spawns_the_same_agent_as_the_full_review(role: str, agent: str) -> None:
    """A fill-gaps rerun uses the agent the full review spawns for that unit, not a stale doc-scribe mapping.

    The linked-issue agent produces root-cause hypotheses, which is sw-engineer work, and the merged docs+lint unit is
    led by linting-expert; a rerun that spawned doc-scribe for either would re-assess the role with the wrong
    specialist.
    """
    assert fgs.map_role(role).agent == agent


def test_qa_unit_and_security_grading_share_one_pattern() -> None:
    """The role fill-gaps re-runs as QA is, by construction, the role the validator grades as the security reviewer.

    Two hand-kept patterns drifted: the validator matched only ``qa`` while fill-gaps also routed security and test
    roles to the QA unit, so a blocked "Security auditor" graded degraded.
    """
    qa_pattern = next(pattern for pattern, dimension in fgs._DIMENSIONS if dimension.unit == "review-qa")
    assert qa_pattern is frr.QA_ROLE_RE


def test_unmappable_role_blocks_and_merged_dimensions_share_a_spawn() -> None:
    """A role no dimension covers is refused, while perf and architecture roles collapse into one spawn.

    Guessing an agent for an unknown role would publish a coverage claim nobody made; merging paired dimensions keeps
    the fixed spawn overhead the normal lineup already avoids.
    """
    with pytest.raises(fgs.FillGapsBlocked, match="maps to no review dimension"):
        fgs.map_role("Mystery reviewer")
    units = fgs._units(["Performance engineer", "Solution architect"])
    assert [(u["unit"], u["files"]) for u in units] == [
        ("review-perf-api", ["foundry--perf-optimizer.md", "foundry--solution-architect.md"])
    ]


def test_a_prior_on_the_archived_scale_cannot_be_completed_piecemeal(prior: Path) -> None:
    """A prior labelled ``source-5-v1`` is refused, so carried assessments never keep archived level names."""
    sidecar = prior.parent / "review-validation.json"
    sidecar.write_text(sidecar.read_text(encoding="utf-8").replace("source-5-v2", "source-5-v1"), encoding="utf-8")
    with pytest.raises(fgs.FillGapsBlocked, match="archived scale"):
        fgs._read_prior(prior, "8")
