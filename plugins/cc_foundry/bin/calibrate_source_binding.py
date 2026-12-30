#!/usr/bin/env python
"""calibrate_source_binding.py — bind a source-tree agent or skill file to its own checkout for local calibration.

Purpose: ``/foundry:calibrate --local`` hands a source file (an agent definition, a ``SKILL.md``, a mode file or a
document it loads) to a ``general-purpose`` subagent as plain prompt text. The host substitutes
``${CLAUDE_PLUGIN_ROOT}`` only in installed agents and skills, so the raw text would run ``/bin/<helper>.py``.
Rendering that token is not enough either: the plugin's own lookups
(``resolve_shared_path.py <plugin> <subdir>``, ``resolve_plugin_root.py --plugin-name <plugin>``) prefer the installed
plugin over the source tree, so source instructions would be scored against installed sidecars.

Scope: This helper verifies the file belongs to a plugin of this checkout and binds it there.

* each own-plugin root or shared-path lookup of the form ``python [-I] "${CLAUDE_PLUGIN_ROOT}/bin/<resolver>.py" ...``
  (or with ``$PLUGIN_ROOT`` instead) becomes ``printf '%s\\n' '<verified source path>'``, bypassing installed lookups.
* own-plugin loader commands in the same form run the source script with a command-local
  ``FOUNDRY_CALIBRATION_ROOT``. The resolver verifies that root again and skips installed tiers, even when a source
  directory is missing. Loader arguments, including persistence and optional-document flags, pass through unchanged.
* every other ``${CLAUDE_PLUGIN_ROOT}`` renders to the plugin's source root, quoted for its shell context;
* a binding preamble names the verified paths, for any lookup written in another form.

This covers Foundry's ``load_mode.py``, ``resolve_skill_subdir.py`` and ``load_shared_doc.py``, Develop's
``dev_shared_resolve.py`` and ``dev_load_shared.py``, and Research's ``resolve_shared.py`` and
``load-agent-reference.py``, and every plugin's ``render_plugin_root.py``. Optional
provider lookups retain their normal resolution.

A file with neither the token nor a lookup runs the same from any root: it is emitted verbatim, unverified.
Otherwise every verification below is required (any miss is exit 1 with nothing on stdout):

* the working directory is the checkout: ``plugins/`` beneath it is a real directory, not a link;
* the file resolves to a plugin directory directly under that ``plugins/`` (a linked plugin directory or a linked file
  pointing elsewhere fails), whose ``.claude-plugin/plugin.json`` names the plugin;
* the plugin root is usable (manifest present, not orphaned, resolver contained) and the checkout's marketplace is
  ``borda-ai-rig``;
* every own-plugin shared directory the file looks up exists inside the plugin root.

Usage:
    PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" \\
        --plugin-name foundry) || exit $?; export PLUGIN_ROOT
    python -I "$PLUGIN_ROOT/bin/calibrate_source_binding.py" <source-file>

Outputs: The binding preamble and one blank line (only when the file carries the token or an own-plugin lookup), then
the bound file; every byte outside the replaced spans, line endings included, passes through.
Failure: Exit 1 with ``! local mode: source binding refused — <reason>`` on stderr; exit 2 for a usage error.
Used by: ``calibrate/templates/pipeline-prompt.md`` Phase 2 local-mode prompt assembly.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# Isolated Python omits the script directory; resolve siblings shipped with this CLI.
_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

from render_plugin_root import (  # noqa: E402
    _LOADER_COMMAND,
    _RENDER_COMMAND,
    _SUBDIR,
    BOOTSTRAP_ROOT,
    BindingError,
    _owner,
    _shared_dir,
    render_calibration,
    serialize_root,
)
from resolve_plugin_root import _source_marketplace, _usable_root  # noqa: E402

#: Marketplace a trusted source checkout must declare in ``.claude-plugin/marketplace.json``.
MARKETPLACE = "borda-ai-rig"

#: Any shared-directory lookup: ``resolve_shared_path.py <plugin> <subdir>``, after an optional closing quote.
_SHARED_LOOKUP = re.compile(rf"resolve_shared_path\.py[\"']?[ \t]+([A-Za-z0-9_-]+)[ \t]+({_SUBDIR})")

#: Any root lookup: ``resolve_plugin_root.py ... --plugin-name <plugin>`` on one line.
_ROOT_LOOKUP = re.compile(r"resolve_plugin_root\.py[\"']?[^\n]*?--plugin-name[ \t]+([A-Za-z0-9_-]+)")


@dataclass(frozen=True)
class SourceBinding:
    """A verified source plugin and the own-plugin lookups one file performs.

    Attributes:
        name: Plugin name from the owning manifest.
        root: Absolute source plugin root.
        shared: Each looked-up ``subdir`` mapped to its verified absolute directory, in first-use order.
        root_lookup: Whether the file runs ``resolve_plugin_root.py --plugin-name <name>``.
        token: Whether the file carries the ``${CLAUDE_PLUGIN_ROOT}`` bootstrap token.
        loaders: Own-plugin loaders used in the document.
    """

    name: str
    root: Path
    shared: dict[str, Path]
    root_lookup: bool
    token: bool
    loaders: tuple[str, ...] = ()


def _source_owner(document: Path, checkout: Path) -> tuple[Path, str]:
    """Return the verified plugin root and name owning ``document`` inside ``checkout``.

    Raises:
        BindingError: The file is not owned by a usable plugin of this ``borda-ai-rig`` checkout.
    """
    plugins = checkout / "plugins"
    if not plugins.is_dir() or plugins.resolve() != plugins:
        raise BindingError(f"{plugins} is not a real plugins directory of the working checkout")
    try:
        root, name = _owner(document)
        usable = _usable_root(root)
        marketplace = _source_marketplace(root)
    except (OSError, ValueError) as exc:
        raise BindingError(str(exc)) from exc
    if root.parent != plugins:
        raise BindingError(f"{document} does not belong to a plugin directory under {plugins}")
    if not usable:
        raise BindingError(f"{root} is not a usable plugin root")
    if marketplace != MARKETPLACE:
        raise BindingError(f"{checkout} is not a {MARKETPLACE} source checkout")
    return root, name


def bind(path: Path, checkout: Path) -> SourceBinding:
    """Verify ``path`` against ``checkout`` and collect the own-plugin lookups it performs.

    Args:
        path: Absolute source file to bind.
        checkout: Resolved working checkout holding ``plugins/``.

    Returns:
        The verified binding.

    Raises:
        BindingError: Any verification failed.
        OSError: The file cannot be read.

    Examples:
        >>> import json, tempfile
        >>> with tempfile.TemporaryDirectory() as d:
        ...     checkout = Path(d).resolve()
        ...     root = checkout / "plugins" / "cc_demo"
        ...     (root / ".claude-plugin").mkdir(parents=True)
        ...     _ = (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "demo"}))
        ...     (checkout / ".claude-plugin").mkdir()
        ...     _ = (checkout / ".claude-plugin" / "marketplace.json").write_text(json.dumps({"name": MARKETPLACE}))
        ...     (root / "skills" / "_shared").mkdir(parents=True)
        ...     (root / "agents").mkdir()
        ...     text = 'X=$(python "${CLAUDE_PLUGIN_ROOT}/bin/resolve_shared_path.py" demo skills/_shared)'
        ...     _ = (root / "agents" / "a.md").write_text(text)
        ...     found = bind(root / "agents" / "a.md", checkout)
        ...     (found.name, list(found.shared), found.token)
        ('demo', ['skills/_shared'], True)
    """
    root, name = _source_owner(path, checkout)
    text = path.read_text(encoding="utf-8")
    shared: dict[str, Path] = {}
    for plugin, subdir in _SHARED_LOOKUP.findall(text):
        if plugin == name and subdir not in shared:
            shared[subdir] = _shared_dir(root, subdir)
    root_lookup = name in _ROOT_LOOKUP.findall(text)
    loaders = tuple(dict.fromkeys(match[name] for match in _LOADER_COMMAND.finditer(text) if match.lastgroup == name))
    if _RENDER_COMMAND.search(text):
        loaders += ("render_plugin_root",)
    return SourceBinding(name, root, shared, root_lookup, BOOTSTRAP_ROOT in text, loaders)


def render(text: str, binding: SourceBinding) -> str:
    """Return ``text`` with own-plugin lookups replaced by their verified paths and the token rendered to the root.

    Examples:
        >>> root = Path.cwd().resolve()
        >>> found = SourceBinding("demo", root, {"skills/_shared": root / "shared"}, True, True)
        >>> own = 'S=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_shared_path.py" demo skills/_shared)'
        >>> render(own, found).startswith("S=$(printf ") and "resolve_shared_path" not in render(own, found)
        True
        >>> other = 'R=$(python "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name other)'
        >>> render(other, found) == other.replace("${CLAUDE_PLUGIN_ROOT}", serialize_root(root))
        True
    """

    return render_calibration(text, binding.root, binding.name, binding.shared)


def preamble(binding: SourceBinding) -> str:
    """Return the binding lines placed before the bound file, or ``""`` when nothing in the file needs binding.

    Examples:
        >>> preamble(SourceBinding("demo", Path.cwd().resolve(), {}, False, False))
        ''
        >>> "below is already this path" in preamble(SourceBinding("demo", Path.cwd().resolve(), {}, False, True))
        True
    """
    if not (binding.token or binding.shared or binding.root_lookup or binding.loaders):
        return ""
    root = serialize_root(binding.root)
    lines = [
        "Source binding (verified by the calibration caller): these instructions come from a source checkout. Every "
        "lookup of their own plugin resolves to that checkout, never to an installed plugin cache; commands below "
        "already carry the verified paths, and any other spelling of these lookups takes the same path.",
        f"- Plugin `{binding.name}` source root: `{root}`."
        + (f" `{BOOTSTRAP_ROOT}` below is already this path." if binding.token else ""),
    ]
    lines.extend(
        f"- `resolve_shared_path.py {binding.name} {subdir}` resolves to `{serialize_root(directory)}`."
        for subdir, directory in binding.shared.items()
    )
    if binding.root_lookup:
        lines.append(f"- `resolve_plugin_root.py --plugin-name {binding.name}` resolves to `{root}`.")
    if binding.loaders:
        names = ", ".join(f"`{name}.py`" for name in binding.loaders)
        lines.append(f"- Run {names} for this plugin with `FOUNDRY_CALIBRATION_ROOT` set to `{root}`.")
    return "\n".join(lines) + "\n\n"


def _needs_binding(text: str) -> bool:
    """Whether ``text`` carries the bootstrap token or any plugin lookup; without one it runs the same from any root.

    Examples:
        >>> _needs_binding("plain prose")
        False
        >>> _needs_binding('python "${CLAUDE_PLUGIN_ROOT}/bin/a.py"')
        True
    """
    return BOOTSTRAP_ROOT in text or bool(
        _SHARED_LOOKUP.search(text) or _ROOT_LOOKUP.search(text) or _LOADER_COMMAND.search(text)
    )


def main(argv: list[str] | None = None) -> int:
    """Print the binding preamble and the bound file, returning the exit status.

    Examples:
        >>> main(["no-such-calibration-target.md"])
        1
    """
    parser = argparse.ArgumentParser(
        prog="calibrate_source_binding",
        description="Bind a source-tree agent or skill file to its own checkout for local calibration.",
    )
    parser.add_argument("document", help="Source file, absolute or relative to the checkout (working directory).")
    args = parser.parse_args(argv)
    checkout = Path.cwd().resolve()
    path = Path(args.document) if Path(args.document).is_absolute() else checkout / args.document
    try:
        content = path.read_bytes()
        if not _needs_binding(content.decode("utf-8")):
            sys.stdout.buffer.write(content)  # nothing to bind, so no owner is needed
            sys.stdout.flush()
            return 0
        binding = bind(path, checkout)
        bound = render(content.decode("utf-8"), binding)
    except (BindingError, OSError, UnicodeDecodeError) as exc:
        sys.stderr.write(f"! local mode: source binding refused — {exc}\n")
        return 1
    sys.stdout.buffer.write((preamble(binding) + bound).encode("utf-8"))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
