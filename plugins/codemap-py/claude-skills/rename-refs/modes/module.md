> Loaded by `rename-refs` Step 5 when `SUBCOMMAND=module`. Step references (Step 2, 3, 6, 7) point at `SKILL.md`.

**5a — File rename**:

`check` finds the old module's file (index path first, so `src/` layouts hold), refuses non-git, untracked, missing and package `__init__.py` sources, saves `old-file-path` and prints the file's `git status --porcelain` line. Any `!` or `⚠` line stops before edits.

```bash
# timeout: 130000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CM_PROJ=$(git rev-parse --show-toplevel 2>/dev/null | xargs basename 2>/dev/null || echo "cm")
python -I "$PLUGIN_ROOT/bin/rename_move.py" check --output-prefix "codemap-${_CM_PROJ}" || exit $?
```

- Output prefix `??` (untracked source): stop before edits and report that tracked-file module moves require Git tracking. Never add, commit, or stash automatically.
- Unmerged/conflicted paths: stop before edits; report the conflict.
- Otherwise, preserve uncommitted user edits and proceed with the tracked source. `git mv` retains its current bytes; a dirty status alone is not a stop condition.

`move` derives the new path (index entry, else the old import root plus the new name), refuses a hidden, unchanged, non-`.py`, already present or parentless target, runs `git mv`, and prints `MOVED_FROM` and `MOVED_TO`: substitute those in the journal blocks.

```bash
# timeout: 130000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CM_PROJ=$(git rev-parse --show-toplevel 2>/dev/null | xargs basename 2>/dev/null || echo "cm")
python -I "$PLUGIN_ROOT/bin/rename_move.py" move --output-prefix "codemap-${_CM_PROJ}" || exit $?
```

**5b — Direct imports**:

```bash
# timeout: 5000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CM_PROJ=$(git rev-parse --show-toplevel 2>/dev/null | xargs basename 2>/dev/null || echo "cm")
IFS= read -r OLD_MODULE_PATH < "${TMPDIR:-/tmp}/codemap-${_CM_PROJ}-rename-OLD_MODULE_PATH-${CSID}" 2>/dev/null || OLD_MODULE_PATH=""
python -I "$PLUGIN_ROOT/bin/find_module_refs.py" --kind import --module "$OLD_MODULE_PATH"
# attribute uses after a parent import (`import mypackage` then `mypackage.old_name.func()`) carry no import line naming the module
python -I "$PLUGIN_ROOT/bin/find_module_refs.py" --kind attribute --module "$OLD_MODULE_PATH"
```

Edit each `import mypackage.old_name` → `import mypackage.new_name`, indented ones inside functions, `try` or `if TYPE_CHECKING:` blocks included, and each attribute use `mypackage.old_name.<attr>` → `mypackage.new_name.<attr>`. Cross-check that every Step 2 `imported_by` importer has at least one hit here or in 5c; an importer with none needs a whole-file read before you move on.

**5c — From-imports**:

```bash
# timeout: 5000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CM_PROJ=$(git rev-parse --show-toplevel 2>/dev/null | xargs basename 2>/dev/null || echo "cm")
IFS= read -r OLD_MODULE_PATH < "${TMPDIR:-/tmp}/codemap-${_CM_PROJ}-rename-OLD_MODULE_PATH-${CSID}" 2>/dev/null || OLD_MODULE_PATH=""
python -I "$PLUGIN_ROOT/bin/find_module_refs.py" --kind from-import --module "$OLD_MODULE_PATH"
# forms that reach the module through its package or a relative path: `from mypackage import old_name`, `from . import old_name`, `from .old_name import x`
python -I "$PLUGIN_ROOT/bin/find_module_refs.py" --kind package-import --module "$OLD_MODULE_PATH"
```

Edit each `from mypackage.old_name import` → `from mypackage.new_name import`, indented ones included. For each `from mypackage import old_name` or `from . import old_name`, change the imported name; without `as`, rename every use of that name in the same file too (`old_name.func()` → `new_name.func()`), with `as X` uses stay. Edit `from .old_name import x` → `from .new_name import x`. Stderr names a file it could not parse: read that file's imports yourself.

**5d — `__init__.py` relative re-exports**:

```bash
# timeout: 5000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CM_PROJ=$(git rev-parse --show-toplevel 2>/dev/null | xargs basename 2>/dev/null || echo "cm")
IFS= read -r OLD_MODULE_PATH < "${TMPDIR:-/tmp}/codemap-${_CM_PROJ}-rename-OLD_MODULE_PATH-${CSID}" 2>/dev/null || OLD_MODULE_PATH=""
IFS= read -r old_file_path < "${TMPDIR:-/tmp}/codemap-${_CM_PROJ}-old-file-path-${CSID}" 2>/dev/null || old_file_path=""
# restrict to the real pkg dir from 5a's old_file_path — helper's dotted default misses src/ layouts
case "$old_file_path" in */*) _PKG_SCOPE="${old_file_path%/*}" ;; *) _PKG_SCOPE="." ;; esac
python -I "$PLUGIN_ROOT/bin/find_module_refs.py" --kind relative --module "$OLD_MODULE_PATH" --scope "$_PKG_SCOPE"
```

Edit each `from .old_name import` → `from .new_name import`, only in expected package directory; skip unrelated packages.

**5e — pyproject.toml / setup.cfg**:

```bash
# timeout: 3000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CM_PROJ=$(git rev-parse --show-toplevel 2>/dev/null | xargs basename 2>/dev/null || echo "cm")
IFS= read -r OLD_MODULE_PATH < "${TMPDIR:-/tmp}/codemap-${_CM_PROJ}-rename-OLD_MODULE_PATH-${CSID}" 2>/dev/null || OLD_MODULE_PATH=""
# full path, not OLD_BASENAME — avoids false positives on names like 'utils'
python -I "$PLUGIN_ROOT/bin/find_module_refs.py" --kind config --module "$OLD_MODULE_PATH"
```

Edit matching old-module-path `packages` / `install_requires`. Never grep bare `OLD_BASENAME`; too broad.

**5f — Sphinx docstring `:mod:` refs**:

```bash
# timeout: 5000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name codemap-py) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CM_PROJ=$(git rev-parse --show-toplevel 2>/dev/null | xargs basename 2>/dev/null || echo "cm")
IFS= read -r OLD_MODULE_PATH < "${TMPDIR:-/tmp}/codemap-${_CM_PROJ}-rename-OLD_MODULE_PATH-${CSID}" 2>/dev/null || OLD_MODULE_PATH=""
# full path first to narrow scope, fallback to basename if no match (helper says so on stderr)
python -I "$PLUGIN_ROOT/bin/find_module_refs.py" --kind sphinx-mod --module "$OLD_MODULE_PATH"
```

Edit each `:mod:` ref to new module path. Basename-only matches require surrounding expected-package context.
