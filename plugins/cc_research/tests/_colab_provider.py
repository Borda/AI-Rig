"""Stand up the ``colab-session`` plugin inside a test's fake home, as an installed copy would sit in the cache."""

from __future__ import annotations

import shutil
from pathlib import Path

#: Source tree of the provider beside this plugin; present in the repository, absent from an installed payload.
PROVIDER_ROOT = Path(__file__).resolve().parents[2] / "colab-session"
#: The provider's helper, read by the tests that compare skill text with its constants.
PROVIDER_HELPER = PROVIDER_ROOT / "bin" / "colab_run.py"


def install_provider(home: Path) -> None:
    """Copy the provider's ``bin/`` into the plugin cache under ``home``."""
    target = home / ".claude" / "plugins" / "cache" / "borda-ai-rig" / "colab-session" / "0.1.0" / "bin"
    shutil.copytree(PROVIDER_ROOT / "bin", target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
