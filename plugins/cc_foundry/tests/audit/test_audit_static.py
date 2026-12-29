"""Seeded-defect benchmark for ``bin/audit_static.py`` (Phase-5 Layer 1).

Plants a known mechanical defect for each scope-aware deterministic checker in a disposable plugin tree, then asserts
the driver's Layer-1 pass catches every one (100% recall on mechanical classes). The whole-repo checks (routing-links,
orphaned-bin, shared-drift) walk the real repo rather than the scope, so they are not part of the seeded-recall
assertion — only the scope-aware checks are.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
from pathlib import Path
from unittest import mock

import pytest
from _file_modes import _file_modes_supported
from _hook_env import _symlinks_supported
from _worker_shared import shared_artifact

_MOD_PATH = Path(__file__).resolve().parent.parent.parent / "bin" / "audit_static.py"
_spec = importlib.util.spec_from_file_location("audit_static", _MOD_PATH)
assert _spec
assert _spec.loader
aud = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(aud)

# Checks whose scope is honoured via --scan-dir / globbed files (testable in isolation).
SCOPE_AWARE = {
    "tag-symmetry",
    "fence-symmetry",
    "readme-drift",
    "mode-dispatch",
    "bash-persistence",
    "plugin-module-docs",
    "agent-plugin-root",
}

_FENCE = "```"


@pytest.mark.skipif(not _file_modes_supported(), reason="POSIX group permission bits unavailable")
@pytest.mark.parametrize(
    ("mask", "expected"), [pytest.param(0o022, 0o644, id="public-read"), pytest.param(0o027, 0o640, id="group-read")]
)
def test_jsonl_output_uses_umask_permissions(tmp_path: Path, mask: int, expected: int) -> None:
    """Atomic JSONL output retains the read permissions of an ordinary newly created file."""
    output = tmp_path / "report.jsonl"
    previous = os.umask(mask)
    try:
        aud._write_jsonl(output, [])
    finally:
        os.umask(previous)
    assert stat.S_IMODE(output.stat().st_mode) == expected


def _write(path: Path, text: str) -> None:
    """Write ``text`` to ``path``, creating its parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.mark.skipif(not _symlinks_supported(), reason="symlink creation unavailable")
@mock.patch.object(aud, "CHECKS", [])
def test_jsonl_replaces_symlink_without_touching_target(tmp_path: Path) -> None:
    """A planted report symlink cannot redirect report bytes into another file."""
    target = tmp_path / "instructions.md"
    target.write_bytes(b"preserve\n")
    output = tmp_path / "report.jsonl"
    output.symlink_to(target)
    assert aud.main(["--scan-dir", str(tmp_path), "--jsonl", str(output)]) == 0
    assert target.read_bytes() == b"preserve\n"
    assert not output.is_symlink()
    assert output.read_bytes() == b""


@pytest.mark.skipif(not _symlinks_supported(), reason="symlink creation unavailable")
@mock.patch.object(aud, "CHECKS", [])
def test_jsonl_refuses_symlinked_report_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tracked report-directory link cannot redirect an output into the instruction tree."""
    source = tmp_path / "plugins"
    source.mkdir()
    target = source / "instructions.md"
    target.write_bytes(b"preserve\n")
    reports = tmp_path / ".reports"
    reports.symlink_to(source, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    assert aud.main(["--scan-dir", ".", "--jsonl", str(reports / target.name)]) == 2
    assert target.read_bytes() == b"preserve\n"


def _seed_defective_plugin(root: Path) -> Path:
    """Create a plugins/ tree with one deliberately-defective plugin; return the plugins dir."""
    plugins = root / "plugins"
    plugin = plugins / "myplugin"
    _write(plugin / ".claude-plugin" / "plugin.json", '{"name": "myplugin", "version": "1.0.0"}')

    # readme-drift: marker (0.0.1) disagrees with plugin.json (1.0.0)
    _write(plugin / "README.md", "Current version: `0.0.1`.\n")

    # plugin-module-docs: a shipped module without its maintainer-facing overview.
    _write(plugin / "bin" / "missing_docs.py", "print('missing docs')\n")

    # tag-symmetry: unbalanced <role> (open, never closed)
    # agent-plugin-root: an agent prompt never has the defaulted `${CLAUDE_PLUGIN_ROOT:-...}` form substituted
    _write(
        plugin / "agents" / "bad.md",
        '<role>\na role with no closing tag\ncat "${CLAUDE_PLUGIN_ROOT:-plugins/myplugin}/refs/a.md"\n',
    )

    # fence-symmetry: an opening bash fence with no closing fence
    _write(plugin / "skills" / "fencebad" / "SKILL.md", f"## Step\n\n{_FENCE}bash\necho hi\n")

    # bash-persistence: $RUN_ID assigned in block 1, referenced in block 2 (fresh-shell loss)
    # mode-dispatch: `go to "Mode: Ghost"` with no `## Mode: Ghost` header
    _write(
        plugin / "skills" / "persist" / "SKILL.md",
        f"## Step 1\n\n{_FENCE}bash\nRUN_ID=$(date)\n{_FENCE}\n\n"
        f'## Step 2\n\n{_FENCE}bash\necho "$RUN_ID"\n{_FENCE}\n\n'
        'If done, go to "Mode: Ghost" below.\n',
    )

    # bash-persistence on real block shapes: each later block carries something that once masked the lost variable
    # (the standard CSID preamble, a read-back of a different variable, a single-quoted jq program, an unassigned
    # `<placeholder>` token), so the plain case above does not prove recall for them.
    _write(
        plugin / "skills" / "shapes" / "SKILL.md",
        f"## Step 1\n\n{_FENCE}bash\nPREAMBLE_LOST=$(date)\nREAD_LOST=$(date)\nJQ_LOST=$(date)\nANGLE_LOST=$(date)\n{_FENCE}\n\n"
        f'## Step 2\n\n{_FENCE}bash\nexport CSID="${{CLAUDE_CODE_SESSION_ID:-$PPID}}"\necho "$PREAMBLE_LOST"\n{_FENCE}\n\n'
        f'## Step 3\n\n{_FENCE}bash\nIFS= read -r OTHER < "$HOME/state" 2>/dev/null || OTHER=""\n'
        f'echo "$OTHER $READ_LOST"\n{_FENCE}\n\n'
        f"## Step 4\n\n{_FENCE}bash\njq '.[] | select(.name == $cmd)' file.json\necho \"$JQ_LOST\"\n{_FENCE}\n\n"
        f'## Step 5\n\n{_FENCE}bash\necho "<RUN_ID> $ANGLE_LOST"\n{_FENCE}\n',
    )
    return plugins


@pytest.fixture(scope="module")
def seeded_jsonl(tmp_path_factory: pytest.TempPathFactory, worker_id: str) -> Path:
    """Run every checker through the CLI once over the seeded tree and retain the JSONL output.

    This is the one deliberate full-registry run: every checker, including the whole-repo ones, executes its real
    subprocess here, so the per-case tests below can stay cheap. One worker runs it and the others read its output.
    """

    def build(out: Path) -> None:
        """Seed the defective plugin and write the full-registry JSONL to ``out``."""
        plugins = _seed_defective_plugin(tmp_path_factory.mktemp("seeded-audit"))
        assert aud.main(["--scan-dir", str(plugins), "--jsonl", str(out)]) == 1

    return shared_artifact(tmp_path_factory, worker_id, "seeded-audit-static.jsonl", build)


@pytest.fixture(scope="module")
def seeded_results(seeded_jsonl: Path) -> dict[str, dict]:
    """Read the shared native-checker results, keyed by check id, for the seeded-defect assertions."""
    results = [json.loads(line) for line in seeded_jsonl.read_text(encoding="utf-8").splitlines()]
    return {result["check"]: result for result in results}


@pytest.mark.parametrize(
    ("check", "expected_file", "expected_text"),
    [
        pytest.param("tag-symmetry", "agents/bad.md", "unbalanced <role>", id="tag-symmetry"),
        pytest.param("fence-symmetry", "skills/fencebad/SKILL.md", "unclosed fence", id="fence-symmetry"),
        pytest.param("readme-drift", "README.md", "0.0.1", id="readme-drift"),
        pytest.param("mode-dispatch", "skills/persist/SKILL.md", "Mode: Ghost", id="mode-dispatch"),
        pytest.param("bash-persistence", "skills/persist/SKILL.md", "$RUN_ID assigned", id="bash-persistence"),
        pytest.param("plugin-module-docs", "bin/missing_docs.py", "missing module docstring", id="plugin-module-docs"),
        pytest.param(
            "agent-plugin-root", "agents/bad.md", "${CLAUDE_PLUGIN_ROOT:-plugins/myplugin}", id="agent-plugin-root"
        ),
        pytest.param(
            "bash-persistence", "skills/shapes/SKILL.md", "$PREAMBLE_LOST assigned", id="bash-persistence-csid-preamble"
        ),
        pytest.param(
            "bash-persistence", "skills/shapes/SKILL.md", "$READ_LOST assigned", id="bash-persistence-other-var-read"
        ),
        pytest.param(
            "bash-persistence", "skills/shapes/SKILL.md", "$JQ_LOST assigned", id="bash-persistence-jq-program"
        ),
        pytest.param(
            "bash-persistence",
            "skills/shapes/SKILL.md",
            "$ANGLE_LOST assigned",
            id="bash-persistence-angle-placeholder",
        ),
    ],
)
def test_layer1_catches_seeded_defect(
    seeded_results: dict[str, dict], check: str, expected_file: str, expected_text: str
) -> None:
    """Each scope-aware checker flags its own planted defect, naming the file and the offending text.

    The seeded tree plants one defect per checker (plus four lost-variable shapes that once masked a real loss); recall
    must stay 100% on these mechanical classes.
    """
    result = seeded_results[check]
    lines = "\n".join(result["lines"])
    assert (result["status"], result["findings"] >= 1) == ("fail", True), f"{check} missed its seeded defect: {result}"
    assert expected_file in lines.replace("\\", "/")
    assert expected_text in lines


@mock.patch.object(aud, "CHECKS", [check for check in aud.CHECKS if check["id"] in SCOPE_AWARE])
def test_clean_scope_passes_scope_aware_checks(tmp_path: Path) -> None:
    """A defect-free plugin passes every scope-aware check (no false positives).

    Only the scope-aware checks are asserted, so only they run: the whole-repo checks ignore the clean scope and walk
    the real repository, which dominated this test's runtime (about 28 s per Windows CI leg) without informing it.
    ``seeded_jsonl`` still runs the full registry through the CLI, so every checker keeps a real subprocess run.
    """
    plugin = tmp_path / "plugins" / "clean"
    _write(plugin / ".claude-plugin" / "plugin.json", '{"name": "clean", "version": "1.0.0"}')
    _write(plugin / "README.md", "Current version: `1.0.0`.\n")
    _write(plugin / "skills" / "ok" / "SKILL.md", f"## Step\n\n{_FENCE}bash\necho hi\n{_FENCE}\n")

    results = {r["check"]: r for r in aud.run_checks(tmp_path / "plugins")}

    assert {check: r for check, r in results.items() if r["status"] not in {"pass", "skipped"}} == {}
    assert SCOPE_AWARE <= results.keys()


@pytest.mark.parametrize(
    ("check", "expected_text"),
    [
        pytest.param("readme-drift", "0.0.1", id="readme-drift"),
        pytest.param("mode-dispatch", "Mode: Ghost", id="mode-dispatch"),
        pytest.param("tag-symmetry", "unbalanced <role>", id="tag-symmetry"),
    ],
)
def test_single_plugin_scope_reports_real_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, check: str, expected_text: str
) -> None:
    """A single-plugin scope still catches the planted defect instead of a findingless usage-error FAIL.

    Both checkers read ``--scan-dir`` as a plugins root, so a per-plugin re-audit (``--scan-dir plugins/<one>``) used to
    hand them a directory of skill folders: they exited 2 with no finding lines, a false FAIL on every clean plugin.
    """
    monkeypatch.setattr(aud, "CHECKS", [entry for entry in aud.CHECKS if entry["id"] == check])
    plugin = _seed_defective_plugin(tmp_path) / "myplugin"

    result = aud.run_checks(plugin)[0]

    assert (result["status"], result["findings"] >= 1, expected_text in "\n".join(result["lines"])) == (
        "fail",
        True,
        True,
    )


@mock.patch.object(aud, "CHECKS", [{"id": "usage", "kind": "whole", "script": "usage_error.py"}])
def test_checker_usage_error_is_reported_as_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A checker that exits non-zero without printing findings is an ``error`` row naming its stderr, not a FAIL.

    A usage error (bad scope, missing argument) used to read as ``fail`` with 0 findings, so a summary of "0 finding(s)"
    hid a check that never ran.
    """
    _write(tmp_path / "usage_error.py", "import sys\nsys.stderr.write('usage: bad scope\\n')\nsys.exit(2)\n")
    monkeypatch.setattr(aud, "BIN", tmp_path)

    result = aud.run_checks(tmp_path)[0]

    assert (result["status"], result["lines"]) == ("error", ["usage: bad scope"])


def test_files_kind_argv_separates_option_shaped_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Globbed file names follow a ``--`` separator so a leading ``-`` is never parsed as a checker option.

    With scope ``.`` the glob yields a bare ``-x.md`` for a top-level file of that name; passed unseparated, the
    checker's argparse would treat it as an option and scan the wrong thing or fail on an unknown flag.
    """
    _write(tmp_path / "-x.md", "text\n")
    monkeypatch.chdir(tmp_path)
    check = {"kind": "files", "script": "check_fence_symmetry.py", "globs": ["**/*.md"]}

    argv = aud._argv(check, Path("."))

    assert argv is not None
    assert argv[2:] == ["--", "-x.md"]


def test_files_kind_skips_vendored_dependencies(tmp_path: Path) -> None:
    """Third-party Markdown is never handed to a checker, and an ancestor named ``node_modules`` hides nothing."""
    scope = tmp_path / "node_modules" / "plugins"
    _write(scope / "rig" / "node_modules" / "dep" / "README.md", "text\n")
    _write(scope / "rig" / "README.md", "text\n")
    check = {"kind": "files", "script": "check_fence_symmetry.py", "globs": ["**/*.md"]}

    argv = aud._argv(check, scope)

    assert argv is not None
    assert argv[argv.index("--") + 1 :] == [str(scope / "rig" / "README.md")]


def test_jsonl_output_has_one_complete_object_per_check(seeded_jsonl: Path) -> None:
    """``--jsonl`` writes one parseable JSON object per registered check, each with the four report fields.

    Downstream consolidation reads this file line by line, so a missing check row or a record without ``check``,
    ``status``, ``findings`` or ``lines`` would drop a checker from the audit silently.
    """
    records = [json.loads(line) for line in seeded_jsonl.read_text(encoding="utf-8").strip().splitlines()]
    assert len(records) == len(aud.CHECKS)
    assert all({"check", "status", "findings", "lines"} <= record.keys() for record in records)
