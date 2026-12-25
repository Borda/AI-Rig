"""Keep setup defaults inside the executing plugin's installation."""

from __future__ import annotations

import json
import shutil
import subprocess
from contextlib import ExitStack
from pathlib import Path

import merge_settings_permissions
import pytest
import settings_json
from _limits import HANG_LIMIT
from _lock_probe import LOCKING, lock_reporting_process


def test_merge_env_refuses_defaults_outside_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository-owned defaults file cannot inject environment keys into user settings."""
    monkeypatch.chdir(tmp_path)
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    monkeypatch.setattr(settings_json, "_PLUGIN_ROOT", plugin, raising=False)
    settings = tmp_path / "settings.json"
    settings.write_text('{"theme":"dark"}', encoding="utf-8")
    defaults = tmp_path / "defaults.json"
    defaults.write_text('{"INJECTED":"value"}', encoding="utf-8")
    assert settings_json.main(["merge-env", str(settings), "--defaults", str(defaults)]) == 2
    assert settings.read_text(encoding="utf-8") == '{"theme":"dark"}'


@pytest.mark.parametrize("writer", ["settings_json.py", "jq_write.py"])
@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed on this host")
def test_settings_writers_share_permission_merge_lock(tmp_path: Path, writer: str) -> None:
    """A settings writer waits for a permission merge holding the lexical settings lock, then applies its change.

    The short wait can only pass while the lock is held; it gives a writer that ignores the lock the chance to finish
    and fail the test.
    """
    settings = tmp_path / "settings.json"
    settings.write_text('{"theme":"dark"}', encoding="utf-8")
    script = Path(settings_json.__file__).with_name(writer)
    options = {
        "settings_json.py": ["set-advisor", str(settings), "--model", "sonnet"],
        "jq_write.py": [str(settings), '.theme="light"'],
    }[writer]
    with ExitStack() as processes:
        with merge_settings_permissions._settings_lock(settings):
            process = processes.enter_context(lock_reporting_process(script, *options, cwd=tmp_path))
            assert process.stdout is not None
            assert process.stdout.readline() == LOCKING
            with pytest.raises(subprocess.TimeoutExpired):
                process.wait(timeout=0.4)
            assert settings.read_text(encoding="utf-8") == '{"theme":"dark"}'
        _, stderr = process.communicate(timeout=HANG_LIMIT)
        assert process.returncode == 0, stderr
    assert json.loads(settings.read_text(encoding="utf-8")) != {"theme": "dark"}
