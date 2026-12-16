"""Render host-loaded recipes while doubling root selection in downstream workflow tests."""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

from render_plugin_root import render_document

#: A run of backslashes that is not followed by a double quote, a further backslash or the end of the script.
_UNQUOTED_BACKSLASH_RUN = re.compile(r'\\+(?!["\\]|\Z)')


def msys_argv(script: str) -> str:
    """Model the backslash handling of Claude Code on Windows before 2.1.340.

    The native side quotes the argument with Microsoft rules, which keep a backslash run literal unless a double quote
    follows it. The MSYS runtime then rebuilds its arguments with Cygwin rules, which turn each backslash pair inside
    the quoted argument into one backslash. A run of ``n`` backslashes not followed by ``"`` therefore arrives as
    ``ceil(n / 2)`` backslashes; a run before ``"`` survives, because the Microsoft quoting doubled it first. Applying
    this on every OS exercises compatibility with that older launcher.
    """
    return _UNQUOTED_BACKSLASH_RUN.sub(lambda run: "\\" * ((len(run.group()) + 1) // 2), script)


def render_shell(body: str, root: Path, plugin: str) -> str:
    """Run the guarded bootstrap against a strict fixture root-selection boundary."""
    selected = shlex.quote(root.as_posix())
    resolver = shlex.quote((root / "bin/resolve_plugin_root.py").as_posix())
    owner = shlex.quote(plugin)
    renderer = shlex.quote((root / "bin/render_plugin_root.py").as_posix())
    # The shipped sentinel writer always runs for real: a test's own python() stub doubles the workflow's helpers,
    # never the state write the block depends on.
    writer = shlex.quote((root / "bin/write_sentinel.py").as_posix())
    real_python = shlex.quote(Path(sys.executable).as_posix())
    # This harness calls bash -c directly, so it can still halve backslash pairs like older Claude Code hosts.
    # Use forward slashes so Python never reads a Windows path segment like ``\a`` as an escape.
    render_code = (
        "import sys; from pathlib import Path; "
        f"sys.path.insert(0, {(Path(__file__).resolve().parent.parent / 'bin').as_posix()!r}); "
        "from render_plugin_root import render_document; "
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
        f'  if [ "${{1-}}" = -I ] && [ "${{2-}}" = {resolver} ]; then\n'
        "    shift\n"
        f'    [ "$#" -eq 3 ] && [ "$2" = --plugin-name ] && [ "$3" = {owner} ] || return 2\n'
        f"    printf '%s\\n' {selected}\n"
        f'  elif [ "${{1-}}" = -I ] && [ "${{2-}}" = {renderer} ]; then\n'
        "    shift\n"
        '    [ "$#" -eq 2 ] || return 2\n'
        f'    {shlex.quote(Path(sys.executable).as_posix())} -c {shlex.quote(render_code)} {selected} "$2"\n'
        f'  elif [ "${{1-}}" = -I ] && [ "${{2-}}" = {writer} ]; then\n'
        f'    {real_python} "$@"\n'
        "  elif command -v workflow_python >/dev/null 2>&1; then\n"
        '    if [ "${1-}" = -I ]; then shift; fi\n'
        '    workflow_python "$@"\n'
        '  else\n    command python "$@"\n  fi\n}\n'
    )
    return boundary + render_document(body, root)
