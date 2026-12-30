"""Tests for calibrate_source_binding: local calibration binds a source file to its own checkout.

A local calibration hands a source agent or skill file to a ``general-purpose`` subagent as prompt text. These tests run
the shipped CLI in a fake ``borda-ai-rig`` checkout and check what the subagent would execute: own-plugin lookups yield
the verified source directories, the bootstrap token names the source plugin root, and any file the checkout does not
own is refused with nothing printed.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _hook_env import _bash_runs_posix_script, _symlinks_supported
from _limits import HANG_LIMIT
from render_plugin_root import render_calibration

_SCRIPT = Path(__file__).resolve().parents[3] / "bin" / "calibrate_source_binding.py"

#: The init block shape a shipped agent uses to resolve its own shared sidecars.
_INIT = (
    '_SHARED=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_shared_path.py" demo skills/_shared 2>/dev/null)'
    ' || _SHARED=""\n'
    'PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name demo) || exit $?\n'
    '_AGAIN="$(python -I "$PLUGIN_ROOT/bin/resolve_shared_path.py" demo skills/_shared 2>/dev/null)"\n'
)


def _checkout(base: Path, *, marketplace: str = "borda-ai-rig", manifest: str = "demo") -> Path:
    """Build a source checkout with one plugin and a shared sidecar directory."""
    root = base / "plugins" / f"cc_{manifest}"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": manifest}), encoding="utf-8")
    (root / "skills" / "_shared").mkdir(parents=True)
    (root / "skills" / "_shared" / "voice.md").write_text("voice\n", encoding="utf-8")
    (root / "agents").mkdir()
    (base / ".claude-plugin").mkdir(exist_ok=True)
    (base / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"name": marketplace}), encoding="utf-8")
    return base


def _agent(checkout: Path, body: bytes) -> Path:
    """Write ``agents/a.md`` of the demo plugin with ``body`` and return its path."""
    path = checkout / "plugins" / "cc_demo" / "agents" / "a.md"
    path.write_bytes(body)
    return path


def _bind(checkout: Path, document: str) -> subprocess.CompletedProcess[bytes]:
    """Run the CLI isolated from the working checkout, with the plugin root variable unset."""
    env = {key: value for key, value in os.environ.items() if key != "CLAUDE_PLUGIN_ROOT"}
    return subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), document], cwd=checkout, env=env, capture_output=True, timeout=HANG_LIMIT
    )


def _bound_lines(output: bytes) -> list[str]:
    """Return the bound file's lines: everything after the preamble's blank separator line."""
    text = output.decode("utf-8")
    return text.split("\n\n", 1)[1].splitlines()


def test_own_lookups_bind_to_source_directories(tmp_path: Path) -> None:
    """Own shared and root lookups become the verified source paths; the preamble names them."""
    checkout = _checkout(tmp_path)
    _agent(checkout, _INIT.encode())

    result = _bind(checkout, "plugins/cc_demo/agents/a.md")

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(b"Source binding (verified by the calibration caller)")
    bound = "\n".join(_bound_lines(result.stdout))
    assert "resolve_shared_path.py" not in bound
    assert "resolve_plugin_root.py" not in bound
    assert "${CLAUDE_PLUGIN_ROOT}" not in bound


@pytest.mark.skipif(not _bash_runs_posix_script(), reason="no POSIX bash on PATH")
def test_bound_init_block_assigns_source_sidecars_without_installed_lookup(tmp_path: Path) -> None:
    """Executing the bound block yields the checkout's own directories, whatever is installed."""
    checkout = _checkout(tmp_path)
    _agent(checkout, _INIT.encode())
    result = _bind(checkout, "plugins/cc_demo/agents/a.md")
    script = "\n".join(_bound_lines(result.stdout)) + '\nprintf "%s\\n%s\\n%s\\n" "$_SHARED" "$PLUGIN_ROOT" "$_AGAIN"\n'
    runner = tmp_path / "run.sh"
    runner.write_text(script, encoding="utf-8", newline="\n")

    proc = subprocess.run(["bash", str(runner)], capture_output=True, text=True, timeout=HANG_LIMIT, check=False)

    assert proc.returncode == 0, proc.stderr
    shared, root, again = proc.stdout.splitlines()
    assert Path(shared).samefile(checkout / "plugins" / "cc_demo" / "skills" / "_shared")
    assert Path(root).samefile(checkout / "plugins" / "cc_demo")
    assert Path(again).samefile(shared)


def _loader_checkout(base: Path, plugin: str) -> tuple[Path, Path]:
    """Stage the shipped loaders with the canonical resolver and a competing cached installation."""
    checkout = _checkout(base, manifest=plugin)
    root = checkout / "plugins" / f"cc_{plugin}"
    scripts = _SCRIPT.parents[2] / root.name / "bin"
    (root / "bin").mkdir()
    loaders = {
        "foundry": ("load_mode", "resolve_skill_subdir", "load_shared_doc", "resolve_shared_path"),
        "develop": ("dev_load_shared", "dev_run_dir", "dev_shared_resolve", "_sentinel_io"),
        "research": ("resolve_shared", "_sentinel_io"),
    }
    for name in loaders[plugin]:
        source = scripts / f"{name}.py"
        shutil.copyfile(source, root / "bin" / source.name)
    for name in ("resolve_plugin_root.py", "render_plugin_root.py"):
        shutil.copyfile(_SCRIPT.with_name(name), root / "bin" / name)
    installed = base / ".claude/plugins/cache/borda-ai-rig" / plugin / "1.0.0"
    shutil.copytree(root / ".claude-plugin", installed / ".claude-plugin")
    return root, installed


@pytest.mark.integration
@pytest.mark.skipif(not _bash_runs_posix_script(), reason="no POSIX bash on PATH")
@pytest.mark.parametrize(
    ("plugin", "command", "directory"),
    [
        pytest.param(
            "foundry", 'python -I "$PLUGIN_ROOT/bin/load_mode.py" audit modes voice.md', "audit/modes", id="mode"
        ),
        pytest.param(
            "foundry",
            'python -I "$PLUGIN_ROOT/bin/load_shared_doc.py" --optional foundry skills/_shared voice.md',
            "_shared",
            id="shared",
        ),
        pytest.param(
            "develop",
            'python -I "${CLAUDE_PLUGIN_ROOT}/bin/dev_shared_resolve.py" --init\n'
            'read -r shared < "$TMPDIR/dev-shared-bound"\n'
            'test "$shared" -ef "$PLUGIN_ROOT/skills/_shared"\n'
            'python -I "$PLUGIN_ROOT/bin/dev_load_shared.py" --qs-dir voice.md',
            "_shared",
            id="develop",
        ),
        pytest.param(
            "research",
            'python -I "$PLUGIN_ROOT/bin/resolve_shared.py" --persist research-shared --emit voice.md\n'
            'read -r shared < "$TMPDIR/research-shared-bound"\n'
            'test "$shared" -ef "$PLUGIN_ROOT/skills/_shared"',
            "_shared",
            id="research",
        ),
    ],
)
def test_bound_loader_reads_checkout_over_installed_document(
    tmp_path: Path, plugin: str, command: str, directory: str
) -> None:
    """Run bound instructions against different installed and source bodies, including bootstrap rendering."""
    root, installed = _loader_checkout(tmp_path, plugin)
    relative = Path("skills") / directory / "voice.md"
    (root / relative).parent.mkdir(parents=True, exist_ok=True)
    (root / relative).write_bytes(b'source "${CLAUDE_PLUGIN_ROOT}"\n')
    (installed / relative).parent.mkdir(parents=True)
    (installed / relative).write_bytes(b"installed\n")
    document = root / "agents/a.md"
    init = f'PLUGIN_ROOT=$(python -I "${{CLAUDE_PLUGIN_ROOT}}/bin/resolve_plugin_root.py" --plugin-name {plugin})\n'
    document.write_text(init + command, encoding="utf-8", newline="\n")
    result = _bind(tmp_path, str(document))
    assert result.returncode == 0, result.stderr
    runner = tmp_path / "run.sh"
    runner.write_bytes(result.stdout.split(b"\n\n", 1)[1])
    env = {
        **os.environ,
        "HOME": tmp_path.as_posix(),
        "USERPROFILE": str(tmp_path),
        "TMPDIR": tmp_path.as_posix(),
        "CSID": "bound",
        "CLAUDE_PLUGIN_ROOT": installed.as_posix(),
    }
    proc = subprocess.run(["bash", "-e", str(runner)], cwd=tmp_path, env=env, capture_output=True, timeout=HANG_LIMIT)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.decode("utf-8") == f'source "{root.resolve().as_posix()}"\n'


@pytest.mark.integration
@pytest.mark.skipif(not _bash_runs_posix_script(), reason="no POSIX bash on PATH")
def test_bound_loader_refuses_installed_only_mode(tmp_path: Path) -> None:
    """A fragment with only a loader command cannot fall through to an installed mode directory."""
    root, installed = _loader_checkout(tmp_path, "foundry")
    modes = installed / "skills/audit/modes"
    modes.mkdir(parents=True)
    (modes / "voice.md").write_bytes(b"installed\n")
    document = root / "agents/a.md"
    document.write_bytes(b'python -I "$PLUGIN_ROOT/bin/load_mode.py" audit modes voice.md --local\n')
    result = _bind(tmp_path, str(document))
    assert result.returncode == 0, result.stderr
    runner = tmp_path / "run.sh"
    runner.write_bytes(result.stdout.split(b"\n\n", 1)[-1])
    env = {**os.environ, "PLUGIN_ROOT": root.as_posix(), "CLAUDE_PLUGIN_ROOT": installed.as_posix()}
    proc = subprocess.run(["bash", str(runner)], cwd=tmp_path, env=env, capture_output=True, timeout=HANG_LIMIT)
    assert proc.returncode == 1
    assert b"audit/modes not found" in proc.stdout


@pytest.mark.integration
@pytest.mark.skipif(not _bash_runs_posix_script(), reason="no POSIX bash on PATH")
def test_mode_emits_bound_shared_loader(tmp_path: Path) -> None:
    """Commands emitted by a loaded mode must still read source when run in a fresh shell."""
    root, installed = _loader_checkout(tmp_path, "foundry")
    modes = root / "skills/manage/modes"
    modes.mkdir(parents=True)
    (modes / "create.md").write_bytes(
        b'PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name foundry)\n'
        b'python -I "$PLUGIN_ROOT/bin/load_shared_doc.py" foundry skills/_shared voice.md\n'
    )
    (installed / "skills/_shared").mkdir(parents=True)
    (installed / "skills/_shared/voice.md").write_bytes(b"installed\n")
    shutil.copytree(root / "bin", installed / "bin")
    document = root / "agents/a.md"
    document.write_bytes(b'python -I "${CLAUDE_PLUGIN_ROOT}/bin/load_mode.py" manage modes create.md --local\n')
    result = _bind(tmp_path, str(document))
    assert result.returncode == 0, result.stderr
    env = {**os.environ, "HOME": tmp_path.as_posix(), "USERPROFILE": str(tmp_path)}
    runner = tmp_path / "run.sh"
    runner.write_bytes(result.stdout.split(b"\n\n", 1)[1])
    mode = subprocess.run(
        ["bash", str(runner)], cwd=tmp_path, env=env, capture_output=True, timeout=HANG_LIMIT, check=True
    )
    runner.write_bytes(mode.stdout)
    proc = subprocess.run(
        ["bash", str(runner)], cwd=tmp_path, env=env, capture_output=True, timeout=HANG_LIMIT, check=True
    )
    assert proc.stdout == b"voice\n"


def test_prose_mention_keeps_text_and_trailing_period(tmp_path: Path) -> None:
    """A sentence naming the lookup binds without refusing on its full stop and keeps its wording."""
    checkout = _checkout(tmp_path)
    _agent(checkout, b"Sidecars come from resolve_shared_path.py demo skills/_shared.\n")

    result = _bind(checkout, "plugins/cc_demo/agents/a.md")

    assert result.returncode == 0, result.stderr
    assert _bound_lines(result.stdout) == ["Sidecars come from resolve_shared_path.py demo skills/_shared."]


def test_file_without_owner_is_emitted_verbatim_when_nothing_binds(tmp_path: Path) -> None:
    """A file outside any plugin needs no owner when it carries neither the token nor a lookup."""
    checkout = _checkout(tmp_path)
    (checkout / "loose.md").write_bytes(b"plain text\r\n")

    result = _bind(checkout, "loose.md")

    assert (result.returncode, result.stdout) == (0, b"plain text\r\n")


def test_other_plugin_lookup_keeps_its_resolver(tmp_path: Path) -> None:
    """An optional provider's lookup still runs its resolver, from the rendered source root."""
    checkout = _checkout(tmp_path)
    _agent(
        checkout,
        b'C=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_shared_path.py" codemap-py claude-skills/_shared)\n',
    )

    result = _bind(checkout, "plugins/cc_demo/agents/a.md")

    assert result.returncode == 0, result.stderr
    (line,) = _bound_lines(result.stdout)
    assert line.endswith('/bin/resolve_shared_path.py" codemap-py claude-skills/_shared)')
    assert "${CLAUDE_PLUGIN_ROOT}" not in line


def test_crlf_and_untouched_bytes_pass_through(tmp_path: Path) -> None:
    """Only the bound spans change: CRLF line endings and other text keep their bytes."""
    checkout = _checkout(tmp_path)
    _agent(checkout, b'echo "${CLAUDE_PLUGIN_ROOT}/bin/a.py"\r\nplain line\r\n')

    result = _bind(checkout, "plugins/cc_demo/agents/a.md")

    assert result.returncode == 0, result.stderr
    body = result.stdout.split(b"\n\n", 1)[1]
    assert body.endswith(b'/plugins/cc_demo/bin/a.py"\r\nplain line\r\n')


def test_file_without_token_or_lookup_is_emitted_verbatim(tmp_path: Path) -> None:
    """Nothing to bind means no preamble and the file's exact bytes."""
    checkout = _checkout(tmp_path)
    _agent(checkout, b"plain agent text\n")

    result = _bind(checkout, "plugins/cc_demo/agents/a.md")

    assert (result.returncode, result.stdout) == (0, b"plain agent text\n")


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        pytest.param("missing-sidecar", b"source sidecar directory missing", id="missing-sidecar"),
        pytest.param("other-marketplace", b"is not a borda-ai-rig source checkout", id="other-marketplace"),
        pytest.param("outside-plugins", b"no owning plugin manifest", id="outside-plugins"),
        pytest.param("missing-file", b"source binding refused", id="missing-file"),
    ],
)
def test_unverified_source_is_refused_with_empty_stdout(tmp_path: Path, change: str, reason: bytes) -> None:
    """Any failed verification exits 1, prints the reason on stderr and nothing on stdout."""
    checkout = _checkout(tmp_path, marketplace="other" if change == "other-marketplace" else "borda-ai-rig")
    _agent(checkout, _INIT.encode())
    document = "plugins/cc_demo/agents/a.md"
    if change == "missing-sidecar":
        (checkout / "plugins" / "cc_demo" / "skills" / "_shared" / "voice.md").unlink()
        (checkout / "plugins" / "cc_demo" / "skills" / "_shared").rmdir()
    elif change == "outside-plugins":
        document = "loose.md"
        (checkout / document).write_text(_INIT, encoding="utf-8")
    elif change == "missing-file":
        document = "plugins/cc_demo/agents/absent.md"

    result = _bind(checkout, document)

    assert result.returncode == 1
    assert result.stdout == b""
    assert reason in result.stderr


@pytest.mark.skipif(not _symlinks_supported(), reason="symlink creation unavailable on this host")
def test_linked_plugin_directory_is_refused(tmp_path: Path) -> None:
    """A plugin directory linked from elsewhere is not this checkout's source."""
    elsewhere = _checkout(tmp_path / "elsewhere")
    _agent(elsewhere, _INIT.encode())
    checkout = tmp_path / "work"
    (checkout / "plugins").mkdir(parents=True)
    (checkout / ".claude-plugin").mkdir()
    (checkout / ".claude-plugin" / "marketplace.json").write_text('{"name": "borda-ai-rig"}', encoding="utf-8")
    (checkout / "plugins" / "cc_demo").symlink_to(elsewhere / "plugins" / "cc_demo", target_is_directory=True)

    result = _bind(checkout, "plugins/cc_demo/agents/a.md")

    assert result.returncode == 1
    assert result.stdout == b""
    assert b"does not belong to a plugin directory under" in result.stderr


_CHECKOUT = Path(__file__).resolve().parents[5]


@pytest.mark.skipif(
    not (_CHECKOUT / "plugins/cc_research/agents/data-steward.md").is_file(),
    reason="needs the repository's research plugin",
)
def test_shipped_research_agent_loads_a_reference_that_names_its_plugin_root(tmp_path: Path) -> None:
    """A source-bound research agent reads its checkout's reference file even when no install or another one exists."""
    checkout = _CHECKOUT
    agent = checkout / "plugins/cc_research/agents/data-steward.md"
    env = {k: v for k, v in os.environ.items() if k not in {"CLAUDE_PLUGIN_ROOT", "FOUNDRY_CALIBRATION_ROOT"}}
    env |= {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    bound = subprocess.run(
        [sys.executable, "-I", "plugins/cc_foundry/bin/calibrate_source_binding.py", str(agent)],
        cwd=checkout,
        env=env,
        capture_output=True,
        timeout=HANG_LIMIT,
    )
    assert bound.returncode == 0, bound.stderr
    root = (checkout / "plugins/cc_research").as_posix()
    call = f'FOUNDRY_CALIBRATION_ROOT="{root}" python -I "{root}/bin/load-agent-reference.py" data-steward '
    assert call + "ml-pipeline-patterns.md" in bound.stdout.decode("utf-8")
    loaded = subprocess.run(
        [sys.executable, "-I", f"{root}/bin/load-agent-reference.py", "data-steward", "ml-pipeline-patterns.md", "x"],
        cwd=checkout,
        env=env | {"FOUNDRY_CALIBRATION_ROOT": root},
        capture_output=True,
        timeout=HANG_LIMIT,
    )
    assert loaded.returncode == 0, loaded.stderr
    assert b"ML Pipeline Patterns" in loaded.stdout


@pytest.mark.skipif(
    not (_CHECKOUT / "plugins/cc_oss/skills/resolve/SKILL.md").is_file(), reason="needs the repository's oss plugin"
)
def test_bound_skill_renders_mode_file_from_checkout(tmp_path: Path) -> None:
    """A source-bound skill's own render command prints its checkout's mode file with no plugin installed.

    The document that a provider plugin owns keeps its normal lookup, so only the skill's own files are redirected.
    """
    env = {k: v for k, v in os.environ.items() if k not in {"CLAUDE_PLUGIN_ROOT", "FOUNDRY_CALIBRATION_ROOT"}}
    env |= {"HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    root = (_CHECKOUT / "plugins/cc_oss").as_posix()
    bound = subprocess.run(
        [sys.executable, "-I", "plugins/cc_foundry/bin/calibrate_source_binding.py", f"{root}/skills/resolve/SKILL.md"],
        cwd=_CHECKOUT,
        env=env,
        capture_output=True,
        timeout=HANG_LIMIT,
    )
    assert bound.returncode == 0, bound.stderr
    prefix = f'FOUNDRY_CALIBRATION_ROOT="{root}" python -I "{root}/bin/render_plugin_root.py"'
    assert prefix in bound.stdout.decode("utf-8")

    rendered = subprocess.run(
        [sys.executable, "-I", f"{root}/bin/render_plugin_root.py", f"{root}/skills/resolve/modes/preflight.md"],
        cwd=_CHECKOUT,
        env=env | {"FOUNDRY_CALIBRATION_ROOT": root},
        capture_output=True,
        timeout=HANG_LIMIT,
    )

    assert rendered.returncode == 0, rendered.stderr
    assert root.encode("utf-8") in rendered.stdout


@pytest.mark.parametrize(
    ("command", "bound"),
    [
        pytest.param('python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$S/a.md"', True, id="own-document"),
        pytest.param(
            'python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$S/a.md" --plugin-name codemap-py',
            False,
            id="provider-document",
        ),
    ],
)
def test_render_binding_leaves_provider_documents_alone(tmp_path: Path, command: str, bound: bool) -> None:
    """Only a render of the plugin's own document is pinned to the checkout."""
    text = render_calibration(command, tmp_path.resolve(), "demo")

    assert text.startswith("FOUNDRY_CALIBRATION_ROOT=") is bound
