## Project Detection — Test Runner

Detect test runner once at skill start:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
if [ -f "uv.lock" ] || grep -q '\[tool\.uv\]' pyproject.toml 2>/dev/null; then TEST_CMD="uv run pytest"
elif [ -f "poetry.lock" ] || grep -q '\[tool\.poetry\]' pyproject.toml 2>/dev/null; then TEST_CMD="poetry run pytest"
elif [ -f "tox.ini" ]; then TEST_CMD="tox -q"  # avoids hard-coded py3 env name
elif [ -f "Makefile" ] && grep -q '^test:' Makefile 2>/dev/null; then TEST_CMD="make test"
else TEST_CMD="python -m pytest"; fi
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-test-cmd-${CSID}" "$TEST_CMD" || exit $?
```

Use `$TEST_CMD` for full suite runs.

```bash
# tox/make reject --tb and ::node selectors — derive unwrapped PYTEST_CMD
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name develop) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r TEST_CMD < "${TMPDIR:-/tmp}/dev-test-cmd-${CSID}" 2>/dev/null || TEST_CMD="python -m pytest"
case "$TEST_CMD" in
    tox*|"make test")
        PYTEST_CMD="python -m pytest" ;;
    *) PYTEST_CMD="$TEST_CMD" ;;
esac
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/dev-pytest-cmd-${CSID}" "$PYTEST_CMD" || exit $?
echo "TEST_CMD=$TEST_CMD PYTEST_CMD=$PYTEST_CMD"
```

Use `$PYTEST_CMD` for single test file/node with pytest-specific flags (`--tb`, `::test_name`); `$TEST_CMD` for full suite.

**Both values are persisted, every later block must re-read them** — bash state lost between Bash() calls, so a bare `$PYTEST_CMD` in a later block expands to empty and the command silently becomes `--tb=... -v` → `command not found` → exit 127, which downstream exit-code checks misread as a genuine test failure. Read back with:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r PYTEST_CMD < "${TMPDIR:-/tmp}/dev-pytest-cmd-${CSID}" 2>/dev/null || PYTEST_CMD=""
IFS= read -r TEST_CMD   < "${TMPDIR:-/tmp}/dev-test-cmd-${CSID}"   2>/dev/null || TEST_CMD=""
```

Guard on emptiness before running — never let unresolved command reach shell.

## Language preflight gate

> Applied by `feature` and `fix` only — the skills that hard-require pytest and abort on a non-Python repo. Other loaders of this file skip this section: `debug` runs its own language check (`LANG_HINT`, which also recognizes `Pipfile`), and `refactor` has no language gate — its NOT-for line is the only non-Python guard.

```bash
# timeout: 5000
if [ ! -f "pyproject.toml" ] && [ ! -f "setup.py" ] && [ ! -f "setup.cfg" ]; then
    NON_PY=$(ls package.json Cargo.toml go.mod 2>/dev/null | head -1)
fi
```

`NON_PY` non-empty → invoke `AskUserQuestion` — "Non-Python project detected (`$NON_PY` present, no pyproject.toml/setup.py). This toolchain assumes pytest. How to proceed?" · (a) **Abort** — use language-native toolchain · (b) **Continue** — I know what I'm doing (project has Python). On Abort: stop.
