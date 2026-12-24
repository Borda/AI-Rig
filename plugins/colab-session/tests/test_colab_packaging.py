"""Both hosts can discover and install this plugin: manifests, skill surfaces, hooks and catalog entries."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_PLUGIN = Path(__file__).resolve().parents[1]
_REPOSITORY = _PLUGIN.parents[1]
_CODEX_HOOKS = _PLUGIN / "hooks" / "codex-hooks.json"
#: The one file the pinned CLI command is edited in; the helper and the session-end hook read it.
_PIN_FILE = _PLUGIN / "bin" / "_colab" / "cli-pin.json"
#: An inline code span naming a pinned build of the CLI, such as a sign-in command a user copies.
_PINNED_SPAN = re.compile(r"`([^`]*google-colab-cli==[^`]*)`")


def _json(path: Path) -> dict:
    """Read one JSON object."""
    return json.loads(path.read_text(encoding="utf-8"))


def _commands(hooks_file: Path) -> dict[str, list[dict]]:
    """Return every hook entry of a host hooks file by event name."""
    return {
        event: [hook for group in groups for hook in group["hooks"]]
        for event, groups in _json(hooks_file)["hooks"].items()
    }


def _script_operands(command: str, root_variable: str) -> list[str]:
    """Return each quoted ``<root>/<path>`` operand of a hook command, read to its closing quote.

    Examples:
        >>> _script_operands('exec "$n" "$PLUGIN_ROOT/hooks/colab-orphans.jsx" codex', r"\\$PLUGIN_ROOT")
        ['hooks/colab-orphans.jsx']
    """
    return re.findall('"' + root_variable + r'/([^"]+)"', command)


@pytest.mark.installed_plugin
@pytest.mark.parametrize(
    ("host", "skills"),
    [pytest.param("claude", "claude-skills", id="claude"), pytest.param("codex", "codex-skills", id="codex")],
)
def test_host_manifest_selects_only_own_skills(host: str, skills: str) -> None:
    """Each host names the plugin and discovers only its own skill directory.

    Version equality across the two manifests is enforced repo-wide by the ``check-plugin-version-sync`` pre-commit
    hook, so no version is pinned here.
    """
    manifest = _json(_PLUGIN / f".{host}-plugin" / "plugin.json")
    assert manifest["name"] == "colab-session"
    assert manifest["skills"] == f"./{skills}/"
    assert {path.parent.name for path in (_PLUGIN / skills).glob("*/SKILL.md")} == {"run", "setup", "status"}


@pytest.mark.installed_plugin
@pytest.mark.parametrize(
    ("host", "root_variable"),
    [
        pytest.param("claude", r"\$\{CLAUDE_PLUGIN_ROOT\}", id="claude"),
        pytest.param("codex", r"\$PLUGIN_ROOT", id="codex"),
    ],
)
def test_host_hooks_name_only_shipped_scripts(host: str, root_variable: str) -> None:
    """Every script operand a host's hook commands pass to Node is a shipped file, compared in full.

    Each operand is read to its closing quote, so ``colab-orphans.jsx`` can never pass as the shipped ``.js`` file.
    """
    hooks = _PLUGIN / _json(_PLUGIN / f".{host}-plugin" / "plugin.json")["hooks"]
    named = [
        operand
        for entries in _commands(hooks).values()
        for hook in entries
        for operand in _script_operands(hook["command"], root_variable)
    ]
    assert named
    assert [name for name in named if not (_PLUGIN / name).is_file()] == []


@pytest.mark.installed_plugin
@pytest.mark.parametrize("event", [pytest.param("SessionEnd", id="session-end"), pytest.param("Stop", id="turn-end")])
def test_codex_runtime_warning_hooks_fit_host_timeout(event: str) -> None:
    """Codex runs the runtime warning at session end and at each turn end, within its 3 second cap.

    Codex parses no output for ``SessionEnd``, so the turn-end ``Stop`` run is the channel it displays. Windows gets a
    no-op instead of the POSIX launcher.
    """
    (hook,) = _commands(_CODEX_HOOKS)[event]
    assert hook["timeout"] <= 3
    assert _script_operands(hook["command"], r"\$PLUGIN_ROOT") == ["hooks/colab-orphans.js"]
    assert hook["command"].endswith("codex; done; exit 0")
    assert hook["commandWindows"] == "exit 0"


@pytest.mark.installed_plugin
@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="POSIX hook launcher needs sh")
@pytest.mark.parametrize("event", [pytest.param("Stop", id="turn-end"), pytest.param("SessionEnd", id="session-end")])
def test_codex_runtime_warning_launcher_runs_hook_with_codex_argument(tmp_path: Path, event: str) -> None:
    """The packaged launcher reaches Node with the shipped hook script and ``codex``, and exits 0.

    A Node stand-in first on ``PATH`` records its arguments, so a launcher that exits before reaching Node, or passes
    another script or no ``codex``, fails here although its text would still look right.
    """
    (hook,) = _commands(_CODEX_HOOKS)[event]
    stand_in = tmp_path / "bin" / "node"
    stand_in.parent.mkdir()
    stand_in.write_text('#!/bin/sh\nprintf \'%s\\n\' "$@" > "$NODE_ARGV"\n', encoding="utf-8")
    stand_in.chmod(0o755)
    argv = tmp_path / "argv.txt"
    env = {
        **os.environ,
        "PATH": f"{stand_in.parent}{os.pathsep}{os.environ.get('PATH', '')}",
        "PLUGIN_ROOT": str(_PLUGIN),
        "NODE_ARGV": str(argv),
    }

    done = subprocess.run(
        ["sh", "-c", hook["command"]],
        input="{}",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )

    assert (done.returncode, done.stderr) == (0, "")
    assert argv.read_text(encoding="utf-8").splitlines() == [f"{_PLUGIN}/hooks/colab-orphans.js", "codex"]


def _session_start(node_found: bool) -> subprocess.CompletedProcess[str]:
    """Run the Codex start hook's command in ``sh``; without Node, ``command -v`` is shadowed to find nothing."""
    (hook,) = _commands(_CODEX_HOOKS)["SessionStart"]
    shadow = "" if node_found else "command() { return 1; }; "
    return subprocess.run(
        ["sh", "-c", shadow + hook["command"]],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


_NODE_FOUND = any(shutil.which(name) for name in ("node", "/opt/homebrew/bin/node", "/usr/local/bin/node"))


@pytest.mark.installed_plugin
@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None, reason="POSIX hook launcher needs sh")
def test_codex_start_reports_inactive_hooks_without_node() -> None:
    """Codex without Node learns at session start that no runtime warning will run, as a parsed ``systemMessage``."""
    missing = _session_start(node_found=False)
    (hook,) = _commands(_CODEX_HOOKS)["SessionStart"]

    assert (missing.returncode, missing.stderr) == (0, "")
    assert list(json.loads(missing.stdout)) == ["systemMessage"]
    assert "Node.js not found" in json.loads(missing.stdout)["systemMessage"]
    assert hook["timeout"] == 3
    assert re.search(r"-not \(Get-Command node\b.*systemMessage = '[^']*Node\.js not found", hook["commandWindows"])


@pytest.mark.installed_plugin
@pytest.mark.skipif(os.name == "nt" or not _NODE_FOUND, reason="needs sh and a Node.js the launcher can find")
def test_codex_start_is_silent_with_node() -> None:
    """With Node present the start hook prints nothing, so an ordinary session start shows no extra message."""
    done = _session_start(node_found=True)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


@pytest.mark.installed_plugin
def test_codex_catalog_card_has_display_metadata() -> None:
    """The Codex plugin list shows a name and a description instead of a bare identifier."""
    interface = _json(_PLUGIN / ".codex-plugin" / "plugin.json")["interface"]
    assert interface["displayName"] == "colab-session"
    assert interface["category"] == "Productivity"
    assert interface["shortDescription"]
    assert interface["longDescription"]


@pytest.mark.packaging
@pytest.mark.skipif(
    not (_REPOSITORY / ".agents" / "plugins" / "marketplace.json").is_file(),
    reason="repository catalogs are not part of the installed plugin",
)
@pytest.mark.parametrize(
    ("catalog", "source"),
    [
        pytest.param(".claude-plugin/marketplace.json", "./plugins/colab-session", id="claude"),
        pytest.param(
            ".agents/plugins/marketplace.json", {"path": "./plugins/colab-session", "source": "local"}, id="codex"
        ),
    ],
)
def test_repository_catalog_lists_plugin(catalog: str, source: object) -> None:
    """Each host's catalog lists the plugin, so a complete package cannot become undiscoverable."""
    plugins = _json(_REPOSITORY / catalog)["plugins"]
    assert next(entry for entry in plugins if entry["name"] == "colab-session")["source"] == source


def test_readme_sign_in_command_follows_cli_pin() -> None:
    """The README uses the pinned CLI for OAuth and both ADC commands.

    The pin file is the only place the CLI build is edited, so a bump must reach the sign-in step users copy; a stale
    one signs users in with another build than the helper runs.
    """
    cli = " ".join(_json(_PIN_FILE)["cli"])
    lines = (_PLUGIN / "README.md").read_text(encoding="utf-8").splitlines()
    shown = [span for line in lines for span in _PINNED_SPAN.findall(line)]
    assert shown, "the README shows no sign-in command"
    assert set(shown) == {f"{cli} sessions", f"{cli} --auth adc sessions", f"{cli} --auth adc usage"}


def test_readme_oauth_sign_in_step_is_for_oauth_only() -> None:
    """The plain ``sessions`` sign-in is labelled as the OAuth path, so an ADC user is not sent through it.

    With ``COLAB_AUTH=adc`` the helper never uses the OAuth sign-in; the README's ADC step gives the commands it needs.
    """
    cli = " ".join(_json(_PIN_FILE)["cli"])
    lines = (_PLUGIN / "README.md").read_text(encoding="utf-8").splitlines()
    oauth = next(line for line in lines if f"`{cli} sessions`" in line)
    assert oauth.startswith("2. For OAuth sign-in, run ")
    assert not any(line.startswith("2. Sign in once") for line in lines)
