"""Throwaway source checkout for audit snippets that begin by resolving ``PLUGIN_ROOT``.

An audit block that calls a shipped helper starts by resolving ``PLUGIN_ROOT`` through the foundry resolver, addressed
as ``${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py``. Run raw, such a block has no plugin root, and pointing it at
the real plugin tree would let the resolver prefer an installed copy that may lack the helper under test. The fix is a
checkout of its own: a temporary ``plugins/cc_foundry`` holding the real resolver and exactly the helpers a test names,
a marketplace manifest beside it, and a redirected home so no installed plugin can win. The resolver then selects that
checkout as its source tree, provided the snippet runs with the checkout as its working directory.

A uniquely named module rather than ``conftest`` for the reason ``_audit_harness`` gives.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_BIN = Path(__file__).resolve().parents[1] / "bin"

#: Resolver every audit snippet calls first; always copied into the checkout.
RESOLVER = "resolve_plugin_root.py"
#: Sentinel writer and the module it imports; snippets write their session state through it, so always copied too.
WRITER = ("write_sentinel.py", "_sentinel_io.py")


def install_checkout(root: Path, *helpers: str) -> Path:
    """Create ``<root>/plugins/cc_foundry`` with the resolver and the named ``bin/`` helpers; return that plugin root.

    Args:
        root: Directory that becomes the checkout root; run the snippet with this as its working directory.
        *helpers: ``bin/`` file names to copy from the shipped plugin next to the resolver.

    Returns:
        The plugin root, the value to substitute for ``${CLAUDE_PLUGIN_ROOT}``.
    """
    plugin = root / "plugins" / "cc_foundry"
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin" / "marketplace.json").write_text('{"name":"borda-ai-rig"}', encoding="utf-8")
    (plugin / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text('{"name":"foundry"}', encoding="utf-8")
    (plugin / "bin").mkdir(exist_ok=True)
    for name in (RESOLVER, *WRITER, *helpers):
        (plugin / "bin" / name).write_text((_BIN / name).read_text(encoding="utf-8"), encoding="utf-8")
    return plugin


def bind_plugin_root(script: str, plugin: Path) -> str:
    """Return ``script`` with its ``${CLAUDE_PLUGIN_ROOT}`` token replaced by the checkout's plugin root."""
    return script.replace("${CLAUDE_PLUGIN_ROOT}", plugin.as_posix())


def isolated_env(root: Path, session: str, **extra: str) -> dict[str, str]:
    """Return the host environment with a home inside ``root`` and per-session audit state beside the checkout.

    The home redirect keeps the resolver away from the runner's install registry and plugin cache, dropping
    ``CLAUDE_PLUGIN_ROOT`` stops an outer value from reaching a snippet that expects the substituted token, and the test
    interpreter's directory leads ``PATH`` so the snippet's bare ``python`` is the interpreter running the suite.
    """
    home = root / "home"
    home.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "TMPDIR": str(root),
        "CLAUDE_CODE_SESSION_ID": session,
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")]),
        **extra,
    }
    env.pop("CLAUDE_PLUGIN_ROOT", None)
    return env
