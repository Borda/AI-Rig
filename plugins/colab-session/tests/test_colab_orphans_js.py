"""Session end names Colab runtimes still recorded in the registry, once per session, and never acts on them."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import colab_run
import pytest
from _colab import guidance
from _colab_env import _clean_env, _symlinks_supported

_PLUGIN = Path(__file__).resolve().parents[1]
_HOOK = _PLUGIN / "hooks" / "colab-orphans.js"
_HOOKS_JSON = _PLUGIN / "hooks" / "claude-hooks.json"
#: Shipped file both the helper and the hook read the CLI pin and the endpoint pattern from.
_PIN_FILE = _PLUGIN / "bin" / "_colab" / "cli-pin.json"
#: The helper's own command text: the hook must print exactly this, so a pin bump cannot leave the hook behind.
_CLI = colab_run.CLI_COMMAND
_STOP = f"{_CLI} stop -s"
#: Registry files one hook run reads at most; must match ``MAX_READ`` in the hook.
_READ_BUDGET = 1000
#: Scan budget of the Codex invocation in milliseconds; must match ``MAX_SCAN_MS`` for ``codex`` in the hook.
_CODEX_BUDGET_MS = 1500
#: A state-file path absolute on this system, as the helper records one (``/checkout/...``, or with a drive).
_STATE_FILE = os.path.abspath(os.path.join(os.sep, "checkout", ".temp", "colab", "run", "state.json"))


def _hook_env(**overrides: str) -> dict[str, str]:
    """Return the hook's environment with the default auth mode unless ``overrides`` sets ``COLAB_AUTH``.

    An ambient ``COLAB_AUTH=adc`` would change every printed command, so tests pin the mode they expect.
    """
    return _clean_env(**{"COLAB_AUTH": "", **overrides})


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("node") is None, reason="node executable not available"),
]


def _payload(project: Path | None, session: str | None = "s1", event: str = "SessionEnd") -> dict:
    """Build the hook payload; a ``None`` project or session leaves that field out."""
    payload: dict = {"hook_event_name": event, "reason": "other"}
    if project is not None:
        payload["cwd"] = str(project)
    if session is not None:
        payload["session_id"] = session
    return payload


def _start(payload: dict, cwd: Path, *args: str) -> subprocess.Popen:
    """Start one hook process on `payload` with the working directory the host would give it."""
    return subprocess.Popen(
        ["node", str(_HOOK), *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=_hook_env(),
        encoding="utf-8",
    )


def _finish(process: subprocess.Popen, payload: dict) -> str:
    """Feed the payload, wait for exit and return stdout; the hook must always exit 0 without stderr."""
    out, err = process.communicate(json.dumps(payload), timeout=10)
    assert process.returncode == 0, err
    assert err == ""
    return out


def _run(payload: dict, cwd: Path, *args: str) -> str:
    """Run the hook once and return its stdout; ``args`` follow the script, as ``codex`` does for Codex."""
    return _finish(_start(payload, cwd, *args), payload)


def _run_together(payload: dict, cwd: Path) -> list[str]:
    """Start two hooks, close both inputs before waiting on either, and return their outputs.

    The hook scans only once its input ends, so closing both first is what lets the two scans overlap.
    """
    processes = [_start(payload, cwd), _start(payload, cwd)]
    for process in processes:
        process.stdin.write(json.dumps(payload))
        process.stdin.close()
        process.stdin = None
    results = [(process.communicate(timeout=10), process.returncode) for process in processes]
    assert [(err, code) for (_, err), code in results] == [("", 0), ("", 0)]
    return [out for (out, _), _ in results]


def _warning(payload: dict, cwd: Path, *args: str) -> str:
    """Run the hook and return the ``systemMessage`` it printed, or an empty string when it stayed silent."""
    out = _run(payload, cwd, *args)
    return json.loads(out)["systemMessage"] if out else ""


def _registry(project: Path) -> Path:
    """Create and return the registry directory of `project`."""
    registry = project / ".temp" / "colab" / "registry"
    registry.mkdir(parents=True, exist_ok=True)
    return registry


def _record(name: str, **fields: object) -> dict:
    """Return a registry record shaped exactly as the helper writes one, with `fields` changed."""
    return {
        "schema": 1,
        "name": name,
        "state": "open",
        "baseline": [],
        "state_file": _STATE_FILE,
        "created_at": 1_800_000_000.0,
        "hw": "T4",
        "endpoint": None,
        "released_endpoint": None,
        "candidates": [],
        "refused": False,
        "allocated": False,
        "ended_at": None,
        **fields,
    }


def _candidate(endpoint: str, state: str = "open") -> dict:
    """Return one candidate shaped as the helper writes it."""
    return {"endpoint": endpoint, "state": state, "seen_at": 1_800_000_001.0}


def _entry(project: Path, name: str, **fields: object) -> Path:
    """Write one registry entry shaped as the helper writes it, holding `fields`, and return its path."""
    path = _registry(project) / f"{name}.json"
    path.write_text(json.dumps(_record(name, **fields)), encoding="utf-8")
    return path


def _archive(path: Path) -> None:
    """Move a fixture entry into the helper's archive."""
    closed = path.parent / "closed"
    closed.mkdir(exist_ok=True)
    path.replace(closed / path.name)


def _age(path: Path, seconds: float) -> None:
    """Set the file's modification time `seconds` into the past; files written in one burst share an mtime."""
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


@pytest.fixture(name="project")
def _project(tmp_path: Path) -> Path:
    """Return an empty checkout root (a ``.git`` marker, no registry)."""
    root = tmp_path / "project"
    (root / ".git").mkdir(parents=True)
    return root


def test_no_registry_prints_nothing_and_creates_nothing(project: Path) -> None:
    """A project that never used Colab gets no output and no ``.temp`` directory."""
    assert _run(_payload(project), project) == ""
    assert not (project / ".temp").exists()


def test_assigned_endpoint_is_named_with_its_stop_command(project: Path) -> None:
    """An entry that still lists an endpoint is reported with the exact stop command and its allocation name."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-abc.123", candidates=[])
    message = _warning(_payload(project), project)
    assert f"{_STOP} ep-abc.123" in message
    assert "airig-run1-1" in message
    assert "nothing was stopped" in message


def test_archived_entry_is_not_reported(project: Path) -> None:
    """An archived entry is silent and claims no marker, even if its content looks live."""
    _archive(_entry(project, "airig-run1-1", state="active", endpoint="ep-abc"))
    assert _run(_payload(project), project) == ""
    assert not list((project / ".temp" / "colab").glob("orphans-warned-*"))


@pytest.mark.parametrize(
    "write",
    [
        pytest.param(
            lambda path: path.write_text('{"schema": 1, "state": "act', encoding="utf-8"), id="truncated-json"
        ),
        pytest.param(
            lambda path: path.write_text(
                json.dumps({"schema": 1, "state": "active", "endpoint": "ep-big", "pad": "x" * 70_000}),
                encoding="utf-8",
            ),
            id="over-entry-size",
        ),
    ],
)
def test_unreadable_entry_is_named_with_check_command(project: Path, write: Callable[[Path], object]) -> None:
    """Unreadable contents trigger a named holding and check command alongside readable siblings."""
    write(_registry(project) / "airig-run1-1.json")
    alone = _warning(_payload(project, "unreadable-only"), project)
    _entry(project, "airig-run1-2", state="active", endpoint="ep-good")
    beside = _warning(_payload(project, "unreadable-plus-good"), project)

    assert "Could not read registry entry: airig-run1-1.json." in alone
    assert f"    {_CLI} sessions" in alone.splitlines()
    assert f"{_STOP} ep-good" in beside
    assert "Could not read registry entry: airig-run1-1.json." in beside
    assert "ep-big" not in alone


def test_partial_record_displays_valid_endpoint_under_filename(project: Path) -> None:
    """Record fields can supply display details without changing the holding or its filename."""
    path = _registry(project) / "stray.json"
    path.write_text(
        json.dumps({"schema": 2, "name": "other", "state": "closed", "endpoint": "ep-live"}), encoding="utf-8"
    )
    message = _warning(_payload(project), project)
    assert "  stray:" in message.splitlines()
    assert f"    {_STOP} ep-live" in message.splitlines()
    assert "other" not in message


def test_allocation_with_attempt_token_is_named_with_stop_command(project: Path) -> None:
    """An allocation name that ends with the per-attempt token is reported like any other."""
    _entry(project, "airig-run1-1-x0a1b2c", state="active", endpoint="ep-token")
    message = _warning(_payload(project), project)
    assert "  airig-run1-1-x0a1b2c:" in message.splitlines()
    assert f"{_STOP} ep-token" in message
    assert "incomplete" not in message


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
@pytest.mark.parametrize("relative", [".temp", ".temp/colab", ".temp/colab/registry"])
def test_link_to_missing_target_in_registry_path_warns_incomplete(project: Path, relative: str) -> None:
    """A link on the registry path whose target is gone is no proof the registry is empty: the check is incomplete."""
    link = project / relative
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(project / "gone", target_is_directory=True)
    message = _warning(_payload(project), project)
    assert "Registry check incomplete: could not locate .temp/colab/registry" in message


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
def test_entry_link_to_missing_target_is_named(project: Path) -> None:
    """A dangling registry entry remains a holding whose contents cannot be read."""
    (_registry(project) / "airig-run1-1.json").symlink_to(project / "gone.json")
    message = _warning(_payload(project), project)
    assert "Could not read registry entry: airig-run1-1.json." in message
    assert f"    {_CLI} sessions" in message.splitlines()


def test_marker_stops_a_second_warning_for_the_same_session(project: Path) -> None:
    """A second hook run for one session id is silent, and another session id warns again."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-abc")
    assert _warning(_payload(project, "sess-1"), project) != ""
    assert (project / ".temp" / "colab" / "orphans-warned-sess-1").is_file()
    assert _run(_payload(project, "sess-1"), project) == ""
    assert _warning(_payload(project, "sess-2"), project) != ""


def test_parallel_copies_of_the_hook_warn_exactly_once(project: Path) -> None:
    """Two hook processes started together for one session produce a single warning between them."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-abc")
    payload = _payload(project, "race")
    outputs = _run_together(payload, project)
    assert sorted(bool(out) for out in outputs) == [False, True]


def test_payload_without_cwd_uses_the_process_working_directory(project: Path, tmp_path: Path) -> None:
    """The host runs the hook in the session directory, so a payload with no ``cwd`` falls back to it."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-abc")
    empty = tmp_path / "elsewhere"
    empty.mkdir()
    assert _run(_payload(None, "no-cwd-empty"), empty) == ""
    assert f"{_STOP} ep-abc" in _warning(_payload(None, "no-cwd-project"), project)


def test_payload_without_session_id_warns_without_a_marker(project: Path) -> None:
    """With no session id nothing can be deduplicated, so every run warns and no shared marker is written."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-abc")
    assert _warning(_payload(project, None), project) != ""
    assert _warning(_payload(project, None), project) != ""
    assert not list((project / ".temp" / "colab").glob("orphans-warned-*"))


def test_session_id_with_path_characters_never_escapes_the_marker_directory(project: Path, tmp_path: Path) -> None:
    """A hostile session id is hashed into a plain file name inside ``.temp/colab``."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-abc")
    assert _warning(_payload(project, "../../escape"), project) != ""
    markers = list((project / ".temp" / "colab").glob("orphans-warned-*"))
    assert len(markers) == 1
    assert not (tmp_path / "escape").exists()
    assert not (project / "escape").exists()


def test_candidates_are_named_unless_dismissed_or_gone(project: Path) -> None:
    """Open candidates are reported as unproven; dismissed and gone ones are not."""
    _entry(
        project,
        "airig-run1-1",
        state="open",
        endpoint=None,
        candidates=[
            _candidate("ep-open"),
            _candidate("ep-other"),
            _candidate("ep-dismissed", "dismissed"),
            _candidate("ep-gone", "gone"),
        ],
    )
    message = _warning(_payload(project), project)
    assert f"{_STOP} ep-open" in message
    assert f"{_STOP} ep-other" in message
    assert "ep-dismissed" not in message
    assert "ep-gone" not in message
    assert "ownership unproven" in message
    assert "Allocation with no endpoint" not in message


def test_unresolved_intent_without_endpoint_is_named_without_a_stop_command(project: Path) -> None:
    """An allocation whose runtime is not known yet is named and the user is pointed at the session listing."""
    _entry(project, "airig-run1-3", state="open", endpoint=None, candidates=[])
    message = _warning(_payload(project), project)
    assert "Allocation with no endpoint recorded yet: airig-run1-3" in message
    assert " stop -s " not in message
    assert "colab sessions" in message


def test_endpoint_text_outside_the_plain_class_is_never_printed(project: Path) -> None:
    """Registry text outside the endpoint pattern is never echoed and prompts a check command."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep; rm -rf ~", candidates=["$(id)"])
    message = _warning(_payload(project), project)
    assert "rm -rf" not in message
    assert "$(id)" not in message
    assert "1 endpoint(s) with unreadable text" in message
    assert f"    {_CLI} sessions" in message.splitlines()


def test_endpoint_outside_narrower_pin_is_counted_not_printed(project: Path, tmp_path: Path) -> None:
    """A recorded endpoint the CLI pin does not admit is counted with a check command, never put in a stop command."""
    pin = json.loads(_PIN_FILE.read_text(encoding="utf-8"))
    hook = _plugin_copy(tmp_path, {**pin, "endpoint": "gpu-[a-z0-9-]+"})
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live", candidates=[_candidate("gpu-t4-s-1")])

    message = json.loads(_run_hook(hook, _payload(project), project))["systemMessage"]

    assert f"{_STOP} gpu-t4-s-1" in message
    assert "ep-live" not in message
    assert "1 endpoint(s) with unreadable text" in message


@pytest.mark.parametrize(
    ("event", "args"),
    [
        pytest.param("SessionStart", (), id="session-start"),
        pytest.param("SessionStart", ("codex",), id="codex-session-start"),
        pytest.param("Stop", (), id="claude-turn-end"),
    ],
)
def test_other_events_are_ignored(project: Path, event: str, args: tuple[str, ...]) -> None:
    """Only SessionEnd, and on Codex the turn end, can warn; other events print nothing, whatever the registry holds."""
    _entry(project, "airig-run1-2", state="active", endpoint="ep-def")
    assert _run(_payload(project, "wrong-event", event=event), project, *args) == ""
    assert not list((project / ".temp" / "colab").glob("orphans-warned-*"))


@pytest.mark.parametrize(
    "endpoint",
    [
        pytest.param("=ls", id="zsh-equals-expansion"),
        pytest.param("-rf", id="option-like"),
        pytest.param("ep:1", id="outside-helper-class"),
    ],
)
def test_endpoint_outside_helper_pattern_is_never_put_in_a_command(project: Path, endpoint: str) -> None:
    """Only an endpoint the helper itself could record enters a printed stop command; anything else is counted.

    A leading ``=`` is rewritten by zsh (``=ls`` becomes ``/bin/ls``) and a leading ``-`` reads as an option, so the
    pasted line would run a different command than the one shown.
    """
    _entry(project, "airig-run1-1", state="active", endpoint=endpoint, candidates=[])
    message = _warning(_payload(project), project)
    assert endpoint not in message
    assert " stop -s " not in message
    assert "1 endpoint(s) with unreadable text" in message
    assert f"    {_CLI} sessions" in message.splitlines()


def test_shared_endpoint_reported_under_each_allocation(project: Path) -> None:
    """An assigned endpoint and the same open candidate are both reported under their allocation names."""
    _age(_entry(project, "airig-a-1", state="active", endpoint="gpu-e", candidates=[]), 3600)
    _entry(project, "airig-b-1", state="open", endpoint=None, candidates=[_candidate("gpu-e")])

    message = _warning(_payload(project), project)

    blocks = message.split("\n\n")
    assert f"  airig-b-1:\n    Candidate (ownership unproven):\n    {_STOP} gpu-e" in blocks
    assert f"  airig-a-1:\n    {_STOP} gpu-e" in blocks


@pytest.mark.parametrize(
    ("operation", "name", "reason"),
    [
        pytest.param("lstatSync", ".git", "could not locate", id="checkout-stat"),
        pytest.param("lstatSync", "colab", "could not locate", id="registry-parent-stat"),
        pytest.param("readdirSync", "registry", "could not list", id="registry-list"),
    ],
)
def test_registry_discovery_failure_warns(project: Path, operation: str, name: str, reason: str) -> None:
    """Discovery failures warn and let a later scan report the runtime in the same session."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live")
    preload = project / "deny-registry.cjs"
    preload.write_text(
        'const fs = require("fs");\n'
        'const { basename } = require("path");\n'
        f"const original = fs.{operation};\n"
        f"fs.{operation} = (dir, ...args) => {{\n"
        f'  if (basename(dir) === "{name}") throw Object.assign(new Error("denied"), {{code: "EACCES"}});\n'
        "  return original(dir, ...args);\n"
        "};\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["node", "--require", str(preload), str(_HOOK)],
        input=json.dumps(_payload(project)),
        capture_output=True,
        encoding="utf-8",
        cwd=project,
        env=_hook_env(),
        check=True,
        timeout=30,
    )
    assert result.stderr == ""
    assert result.stdout, "discovery failure yielded no warning"
    assert f"Registry check incomplete: {reason} .temp/colab/registry" in json.loads(result.stdout)["systemMessage"]
    assert f"{_STOP} ep-live" in _warning(_payload(project), project)


@pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks")
@pytest.mark.parametrize("relative", [".temp", ".temp/colab", ".temp/colab/registry"])
def test_symlink_in_registry_path_warns_without_following(project: Path, relative: str) -> None:
    """The hook warns for a symlink at any registry component without reading through it."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live")
    component = project / relative
    target = component.rename(project / "moved")
    component.symlink_to(target, target_is_directory=True)

    message = _warning(_payload(project), project)

    assert "Registry check incomplete" in message
    assert "ep-live" not in message
    assert not list(target.rglob("orphans-warned-*"))


def test_registry_is_found_from_a_subdirectory_of_the_checkout(project: Path) -> None:
    """A session whose working directory drifted into a subfolder still reaches the checkout's registry."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-abc")
    sub = project / "src" / "pkg"
    sub.mkdir(parents=True)
    assert f"{_STOP} ep-abc" in _warning(_payload(sub), sub)


def test_subdirectory_registry_cannot_hide_checkout_holdings(project: Path) -> None:
    """The checkout root determines which active registry the hook reads."""
    _entry(project, "airig-run1-1", endpoint="ep-root")
    sub = project / "src"
    _registry(sub)
    assert f"{_STOP} ep-root" in _warning(_payload(sub), sub)


def test_all_endpoints_reported_in_one_allocation_block(project: Path) -> None:
    """A registry entry lists every endpoint together, including those past the old ten-endpoint cap."""
    _entry(
        project,
        "airig-run1-1",
        state="active",
        endpoint="ep-0",
        candidates=[_candidate(f"ep-{n}") for n in range(1, 13)],
    )
    message = _warning(_payload(project), project)
    assert message.count("airig-run1-1:") == 1
    assert [line.strip() for line in message.splitlines() if _STOP in line] == [f"{_STOP} ep-{n}" for n in range(13)]


def test_archived_entries_do_not_consume_display_budget(project: Path) -> None:
    """Even a full budget's worth of archived entries leaves room to name the one active holding."""
    for number in range(_READ_BUDGET):
        _archive(_entry(project, f"airig-alpha-{number}", state="closed", endpoint=None))
    _age(_entry(project, "airig-beta-1", state="active", endpoint="gpu-t4-s-live", candidates=[]), 3600)

    message = _warning(_payload(project), project)

    assert f"{_STOP} gpu-t4-s-live" in message
    assert "airig-alpha-" not in message
    assert "incomplete" not in message


def test_display_cap_keeps_remaining_entries_unreleased(project: Path) -> None:
    """The hook explains that entries beyond the display budget still count as unreleased."""
    for number in range(_READ_BUDGET + 1):
        _entry(project, f"airig-old-{number:04d}", state="closed", endpoint=None, candidates=[])

    message = _warning(_payload(project), project)

    assert f"Registry check incomplete: showed {_READ_BUDGET} of {_READ_BUDGET + 1} entries" in message
    assert "the remaining entries still count as unreleased" in message


def test_all_pending_allocations_named_with_check_command(project: Path) -> None:
    """Each unresolved intent is named and gets a check command, including intents past the old ten-entry cap."""
    names = [f"airig-run1-{number:02d}" for number in range(12)]
    paths = [_entry(project, name, state="open", endpoint=None, candidates=[]) for name in names]

    message = _warning(_payload(project), project)

    assert all(f"{path.stem}. Check with:\n    {_CLI} sessions" in message for path in paths)


def test_every_command_line_is_command_alone(project: Path) -> None:
    """Each command the warning shows sits alone on its line, so pasting that line runs exactly the command.

    Notes such as the allocation name and unproven ownership go on the line above, never after the command.
    """
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live", candidates=[])
    _entry(
        project,
        "airig-run1-2",
        state="candidates",
        endpoint=None,
        candidates=[{"endpoint": "ep-maybe", "state": "open", "seen_at": 1.0}],
    )
    _entry(project, "airig-run1-3", state="open", endpoint=None, candidates=[])

    message = _warning(_payload(project), project)
    commands = sorted(line.strip() for line in message.splitlines() if _CLI in line)

    assert commands == sorted([f"{_STOP} ep-live", f"{_STOP} ep-maybe", f"{_CLI} sessions"])
    assert "airig-run1-2:\n    Candidate (ownership unproven):" in message


def test_hook_is_registered_on_session_end_only_with_its_own_timeout() -> None:
    """The hook runs at session end, nowhere else, and carries a 10 second timeout."""
    hooks = json.loads(_HOOKS_JSON.read_text(encoding="utf-8"))["hooks"]
    registered = [
        (event, hook["timeout"])
        for event, groups in hooks.items()
        for group in groups
        for hook in group["hooks"]
        if "/hooks/colab-orphans.js" in hook["command"]
    ]
    assert registered == [("SessionEnd", 10)]


def test_codex_argument_prints_same_stop_command(project: Path) -> None:
    """Codex runs the hook with ``codex``; the shorter scan budget still reports the held runtime."""
    _entry(project, "airig-r-1", state="active", endpoint="ep-codex")
    done = subprocess.run(
        ["node", str(_HOOK), "codex"],
        input=json.dumps(_payload(project)),
        capture_output=True,
        encoding="utf-8",
        cwd=project,
        env=_hook_env(),
        timeout=10,
        check=True,
    )
    assert f"{_STOP} ep-codex" in json.loads(done.stdout)["systemMessage"]


@pytest.mark.parametrize(
    ("mode", "option"),
    [
        pytest.param(" ADC ", " --auth adc", id="adc-any-case-and-space"),
        pytest.param("adc", " --auth adc", id="adc"),
        pytest.param("oauth2", "", id="oauth2"),
        pytest.param("", "", id="unset"),
        pytest.param("bogus", "", id="unknown-mode"),
    ],
)
def test_auth_mode_puts_auth_option_after_colab_in_every_command(project: Path, mode: str, option: str) -> None:
    """With ``COLAB_AUTH=adc`` every printed command carries ``--auth adc`` right after ``colab``.

    That is where the helper puts it in its own CLI calls, so a pasted command runs with the user's credentials; the
    default mode, set or unset, leaves every command unchanged, and so does a mode the CLI does not know, as in the
    helper's own printed commands.
    """
    shown = "adc" if option else "oauth2"
    assert guidance._cli_command(shown) == f"{_CLI}{option}"
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live", candidates=[_candidate("ep-maybe")])
    _entry(project, "airig-run1-2", state="open", endpoint=None)
    done = subprocess.run(
        ["node", str(_HOOK)],
        input=json.dumps(_payload(project)),
        capture_output=True,
        encoding="utf-8",
        cwd=project,
        env=_hook_env(COLAB_AUTH=mode),
        timeout=30,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")

    message = json.loads(done.stdout)["systemMessage"]

    commands = sorted(line.strip() for line in message.splitlines() if _CLI in line)
    assert commands == sorted(f"{_CLI}{option} {rest}" for rest in ("stop -s ep-live", "stop -s ep-maybe", "sessions"))


def _plugin_copy(tmp_path: Path, pin: dict | None) -> Path:
    """Copy the hook into a bare plugin tree with `pin` as its CLI pin file (none when ``None``); return the hook."""
    hook = tmp_path / "plugin" / "hooks" / "colab-orphans.js"
    hook.parent.mkdir(parents=True)
    shutil.copyfile(_HOOK, hook)
    if pin is not None:
        pin_file = tmp_path / "plugin" / "bin" / "_colab" / "cli-pin.json"
        pin_file.parent.mkdir(parents=True)
        pin_file.write_text(json.dumps(pin), encoding="utf-8")
    return hook


def _run_hook(hook: Path, payload: dict, cwd: Path, *args: str) -> str:
    """Run one copy of the hook and return its stdout; it must exit 0 without stderr."""
    done = subprocess.run(
        ["node", str(hook), *args],
        input=json.dumps(payload),
        capture_output=True,
        encoding="utf-8",
        cwd=cwd,
        env=_hook_env(),
        timeout=30,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    return done.stdout


def test_stop_command_follows_shared_cli_pin(project: Path, tmp_path: Path) -> None:
    """The hook prints the CLI from the shipped pin file the helper also reads, so a pin bump reaches both."""
    pin = json.loads(_PIN_FILE.read_text(encoding="utf-8"))
    bumped = [*pin["cli"][:-2], "google-colab-cli==9.9.9", pin["cli"][-1]]
    hook = _plugin_copy(tmp_path, {**pin, "cli": bumped})
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live")

    message = json.loads(_run_hook(hook, _payload(project), project))["systemMessage"]

    assert f"{' '.join(bumped)} stop -s ep-live" in [line.strip() for line in message.splitlines()]
    assert "0.8.1" not in message
    assert tuple(pin["cli"]) == colab_run.CLI_PREFIX


@pytest.mark.parametrize(
    "pin",
    [
        pytest.param(None, id="missing"),
        pytest.param({"cli": "uvx colab", "endpoint": "[a-z]+"}, id="cli-not-a-list"),
        pytest.param({"cli": ["uvx", "colab"], "endpoint": "("}, id="endpoint-not-a-pattern"),
    ],
)
def test_unusable_cli_pin_still_names_runtime_without_commands(project: Path, tmp_path: Path, pin: dict | None) -> None:
    """Without a usable pin the hook still names the allocation and says the check was incomplete, printing no command.

    A command rebuilt from a missing or broken pin could name a different CLI than the helper uses.
    """
    hook = _plugin_copy(tmp_path, pin)
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live")

    message = json.loads(_run_hook(hook, _payload(project), project))["systemMessage"]

    assert "airig-run1-1" in message
    assert "Registry check incomplete" in message
    assert " stop -s " not in message
    assert " sessions" not in message


def _clock_preload(tmp_path: Path, step_ms: int) -> tuple[Path, Path]:
    """Write a preload that advances ``Date.now`` by `step_ms` on every ``lstatSync`` and counts the calls.

    The count lands in the returned file at exit, so a test sees how much filesystem work ran after the budget.
    """
    count = tmp_path / "lstat-count"
    preload = tmp_path / "slow-clock.cjs"
    preload.write_text(
        'const fs = require("fs");\n'
        "const realNow = Date.now;\n"
        "let offset = 0;\n"
        "let calls = 0;\n"
        "Date.now = () => realNow() + offset;\n"
        "const lstat = fs.lstatSync;\n"
        "fs.lstatSync = (...args) => {\n"
        "  calls += 1;\n"
        f"  offset += {step_ms};\n"
        "  return lstat(...args);\n"
        "};\n"
        f"process.on('exit', () => fs.writeFileSync({json.dumps(str(count))}, String(calls)));\n",
        encoding="utf-8",
    )
    return preload, count


@pytest.mark.parametrize(
    "step_ms",
    [
        pytest.param(1000, id="slow-discovery"),
        pytest.param(100, id="slow-entry-listing"),
    ],
)
def test_slow_filesystem_ends_scan_at_time_budget_with_incomplete_notice(
    project: Path, tmp_path: Path, step_ms: int
) -> None:
    """A filesystem that eats the time budget ends the scan with an incomplete notice, never a hook killed silently.

    The budget runs from process start and is checked between file-status calls, both while locating the registry and
    while listing its entries, so no more than a few calls run after it is spent.
    """
    for number in range(200):
        _entry(project, f"airig-run1-{number:03d}", state="closed", endpoint=None, candidates=[])
    preload, count = _clock_preload(tmp_path, step_ms)

    done = subprocess.run(
        ["node", "--require", str(preload), str(_HOOK), "codex"],
        input=json.dumps(_payload(project)),
        capture_output=True,
        encoding="utf-8",
        cwd=project,
        env=_hook_env(),
        timeout=30,
        check=False,
    )

    assert (done.returncode, done.stderr) == (0, "")
    assert "Registry check incomplete" in json.loads(done.stdout)["systemMessage"]
    assert int(count.read_text(encoding="utf-8")) <= _CODEX_BUDGET_MS // step_ms + 6


def _turn_end(project: Path, session: str = "s1") -> dict:
    """Build the Codex turn-end payload: the fields its ``Stop`` schema requires that the hook reads."""
    return {
        **_payload(project, session, event="Stop"),
        "stop_hook_active": False,
        "last_assistant_message": None,
        "turn_id": "t1",
    }


def test_codex_turn_end_warns_once_per_session_while_runtime_held(project: Path) -> None:
    """Codex shows a turn-end ``systemMessage``, so the held runtime is named there once per session, never blocking.

    The output carries only ``systemMessage``: no ``decision`` or ``continue``, so the turn ends as it would anyway. The
    session-end warning keeps its own marker and still runs.
    """
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live")

    first = _run(_turn_end(project), project, "codex")
    second = _run(_turn_end(project), project, "codex")
    other_session = _run(_turn_end(project, "s2"), project, "codex")
    session_end = _warning(_payload(project), project, "codex")

    assert list(json.loads(first)) == ["systemMessage"]
    assert f"{_STOP} ep-live" in json.loads(first)["systemMessage"]
    assert second == ""
    assert other_session != ""
    assert f"{_STOP} ep-live" in session_end


@pytest.mark.parametrize(
    "registry",
    [
        pytest.param({}, id="no-registry"),
        pytest.param({"airig-run1-1": {"state": "closed", "endpoint": None}}, id="archived-only"),
    ],
)
def test_codex_turn_end_silent_without_unresolved_entry(project: Path, registry: dict) -> None:
    """A turn end with nothing unresolved prints nothing and writes nothing, so ordinary turns stay quiet."""
    for name, fields in registry.items():
        _archive(_entry(project, name, **fields))

    assert _run(_turn_end(project), project, "codex") == ""
    assert not list(project.rglob("orphans-warned-*"))
    assert (project / ".temp").exists() == bool(registry)


@pytest.fixture(name="system_temp")
def _system_temp(tmp_path: Path) -> Path:
    """Return an empty directory the hook sees as the system temp directory."""
    temp = tmp_path / "system-temp"
    temp.mkdir()
    return temp


def _turn_end_warning(project: Path, system_temp: Path, preload: Path | None = None) -> str:
    """Run the Codex turn-end hook with `system_temp` as its temp directory; return its ``systemMessage`` or ``""``."""
    node = ["node", *(["--require", str(preload)] if preload is not None else []), str(_HOOK), "codex"]
    done = subprocess.run(
        node,
        input=json.dumps(_turn_end(project)),
        capture_output=True,
        encoding="utf-8",
        cwd=project,
        env=_hook_env(TMPDIR=str(system_temp), TEMP=str(system_temp), TMP=str(system_temp)),
        timeout=30,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    return json.loads(done.stdout)["systemMessage"] if done.stdout else ""


def _unreadable_entry(project: Path) -> Path | None:
    """Leave an active entry with unreadable content."""
    (_registry(project) / "airig-run1-1.json").write_text('{"schema": 1, "state": "act', encoding="utf-8")
    return None


def _symlinked_temp(project: Path) -> Path | None:
    """Hold a live entry behind a symlinked ``.temp``, which the hook never follows; return the real directory."""
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live")
    target = (project / ".temp").rename(project / "moved")
    (project / ".temp").symlink_to(target, target_is_directory=True)
    return target


@pytest.mark.parametrize(
    ("layout", "notice"),
    [
        pytest.param(_unreadable_entry, "Could not read registry entry: airig-run1-1.json.", id="unreadable-entry"),
        pytest.param(
            _symlinked_temp,
            "Registry check incomplete: could not locate .temp/colab/registry",
            id="symlinked-temp",
            marks=pytest.mark.skipif(not _symlinks_supported(), reason="host cannot create symlinks"),
        ),
    ],
)
def test_codex_turn_end_reports_scan_gap_once(
    project: Path, system_temp: Path, layout: Callable[[Path], Path | None], notice: str
) -> None:
    """A registry the hook cannot fully check is reported at a Codex turn end, once, since Codex shows no SessionEnd.

    A registry reached through a symlink is never written to: its marker goes to the system temp directory instead.
    """
    moved = layout(project)

    first = _turn_end_warning(project, system_temp)
    second = _turn_end_warning(project, system_temp)

    assert notice in first
    assert second == ""
    if moved is not None:
        assert not list(moved.rglob("orphans-warned-*"))
        assert len(list(system_temp.glob("colab-session-*-orphans-warned-s1.stop-*"))) == 1


def test_codex_turn_end_warns_again_only_when_holdings_change(project: Path, system_temp: Path) -> None:
    """A runtime held after an earlier turn-end warning is named at the next turn end; unchanged holdings stay quiet.

    The first warning names allocation A; once A is released and B is held, B is named, and nothing repeats after.
    """
    _entry(project, "airig-run1-1", state="active", endpoint="ep-first")
    first = _turn_end_warning(project, system_temp)
    unchanged = _turn_end_warning(project, system_temp)
    _archive(_registry(project) / "airig-run1-1.json")
    _entry(project, "airig-run1-2", state="active", endpoint="ep-second")
    changed = _turn_end_warning(project, system_temp)
    settled = _turn_end_warning(project, system_temp)

    assert f"{_STOP} ep-first" in first
    assert unchanged == ""
    assert f"{_STOP} ep-second" in changed
    assert "ep-first" not in changed
    assert settled == ""


def test_codex_turn_end_warns_again_when_reported_endpoint_or_candidate_changes(
    project: Path, system_temp: Path
) -> None:
    """An attempt first reported with only a check command is named again once it records its endpoint.

    The same entry file keeps its name throughout, so only a digest of what the warning reports, not of the files, sees
    the change; a candidate dismissed later changes the report too, while an unchanged report stays quiet.
    """
    _entry(project, "airig-run1-1", state="open", endpoint=None)
    intent = _turn_end_warning(project, system_temp)
    _entry(project, "airig-run1-1", state="active", endpoint="ep-late", candidates=[_candidate("ep-maybe")])
    recorded = _turn_end_warning(project, system_temp)
    unchanged = _turn_end_warning(project, system_temp)
    settled = [_candidate("ep-maybe", "dismissed")]
    _entry(project, "airig-run1-1", state="active", endpoint="ep-late", candidates=settled)
    dismissed = _turn_end_warning(project, system_temp)

    assert f"{_CLI} sessions" in intent
    assert " stop -s " not in intent
    assert f"{_STOP} ep-late" in recorded
    assert f"{_STOP} ep-maybe" in recorded
    assert unchanged == ""
    assert f"{_STOP} ep-late" in dismissed
    assert "ep-maybe" not in dismissed


def _deny_marker_dirs(tmp_path: Path, *directories: Path) -> Path:
    """Write a preload that refuses (``EACCES``) to open any file directly inside `directories`."""
    preload = tmp_path / "deny-markers.cjs"
    preload.write_text(
        'const fs = require("fs");\n'
        'const path = require("path");\n'
        f"const denied = {json.dumps([str(directory) for directory in directories])};\n"
        "const open = fs.openSync;\n"
        "fs.openSync = (file, ...args) => {\n"
        '  const refused = Object.assign(new Error("denied"), {code: "EACCES"});\n'
        "  if (denied.includes(path.dirname(String(file)))) throw refused;\n"
        "  return open(file, ...args);\n"
        "};\n",
        encoding="utf-8",
    )
    return preload


@pytest.mark.parametrize(
    ("deny_temp", "warnings"),
    [
        pytest.param(False, 1, id="checkout-marker-unwritable"),
        pytest.param(True, 0, id="both-markers-unwritable"),
    ],
)
def test_codex_turn_end_unwritable_marker_never_repeats_warning(
    project: Path, system_temp: Path, tmp_path: Path, deny_temp: bool, warnings: int
) -> None:
    """An unwritable checkout marker falls back to the system temp directory, so the turn-end warning prints once.

    When neither marker can be written the turn end stays silent instead of warning at every turn.
    """
    _entry(project, "airig-run1-1", state="active", endpoint="ep-live")
    denied = [project / ".temp" / "colab", *([system_temp] if deny_temp else [])]
    preload = _deny_marker_dirs(tmp_path, *denied)

    turns = [_turn_end_warning(project, system_temp, preload) for _ in range(3)]

    assert [f"{_STOP} ep-live" in turn for turn in turns] == [True] * warnings + [False] * (3 - warnings)
    assert sum(bool(turn) for turn in turns) == warnings
