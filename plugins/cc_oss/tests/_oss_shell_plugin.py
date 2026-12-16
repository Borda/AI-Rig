"""Render host-loaded recipes while doubling root selection in downstream workflow tests."""

from __future__ import annotations

import re
import shlex
import shutil
import sys
from pathlib import Path

from render_plugin_root import render_document

_REAL_BIN = Path(__file__).resolve().parent.parent / "bin"


def install_sentinel_writer(bin_dir: Path) -> None:
    """Copy the shipped sentinel writer into a stand-in plugin ``bin`` so fenced state writes run the real code."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in ("write_sentinel.py", "_sentinel_io.py"):
        target = bin_dir / name
        if not target.exists():
            shutil.copy2(_REAL_BIN / name, target)


def render_shell(body: str, root: Path, plugin: str) -> str:
    """Run the guarded bootstrap against a strict fixture root-selection boundary."""
    if "write_sentinel.py" in body and (root / "bin").is_dir():
        install_sentinel_writer(root / "bin")
    selected = shlex.quote(root.as_posix())
    resolver = shlex.quote((root / "bin/resolve_plugin_root.py").as_posix())
    owner = shlex.quote(plugin)
    renderer = shlex.quote((root / "bin/render_plugin_root.py").as_posix())
    render_code = (
        "import sys; from pathlib import Path; "
        f"sys.path.insert(0, {(Path(__file__).resolve().parent.parent / 'bin').as_posix()!r}); "
        "from render_plugin_root import render_document; "
        "sys.stdout.reconfigure(encoding='utf-8', newline='\\n'); "
        "document = Path(sys.argv[2]).read_bytes().decode('utf-8'); "
        "sys.stdout.buffer.write(render_document(document, sys.argv[1]).encode('utf-8'))"
    )
    bootstrap = (
        'PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" '
        f"--plugin-name {plugin}) || exit $?; export PLUGIN_ROOT\n"
    )
    if "$PLUGIN_ROOT/bin/" in body and "PLUGIN_ROOT=$(" not in body:
        body = bootstrap + body
    body = re.sub(r"\bpython\s*\(\s*\)\s*\{", "workflow_python() {", body)
    boundary = (
        "python() {\n"
        f'  if [ "${{2:-}}" = {resolver} ]; then\n'
        f'    [ "$#" -eq 4 ] && [ "$1" = -I ] && [ "$3" = --plugin-name ] && [ "$4" = {owner} ] || return 2\n'
        f"    printf '%s\\n' {selected}\n"
        f'  elif [ "${{2:-}}" = {renderer} ]; then\n'
        '    [ "$#" -eq 3 ] && [ "$1" = -I ] || return 2\n'
        f'    {shlex.quote(Path(sys.executable).as_posix())} -I -c {shlex.quote(render_code)} {selected} "$3"\n'
        "  elif command -v workflow_python >/dev/null 2>&1; then\n"
        '    workflow_python "$@"\n'
        '  else\n    command python "$@"\n  fi\n}\n'
    )
    return boundary + render_document(body, root)
