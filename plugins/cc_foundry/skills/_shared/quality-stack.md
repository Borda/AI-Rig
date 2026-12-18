# Shared Quality Stack

Develop's feature, fix, and refactor skills load their propagated `foundry--quality-stack.md` with `dev_load_shared.py --qs-dir`. The loader renders the bootstrap tokens for the installed Develop plugin before returning the document.

> The loader saves the loading plugin's own `skills/_shared` directory in `${TMPDIR:-/tmp}/qs-shared-dir-${CSID}`. Each sibling-loading fence reads `$_SHARED` from that sentinel because each `Bash()` call starts a separate shell. `propagate_shared.py` keeps both copies of this document byte-identical.

Skip branch safety guard in `plan` mode — plan makes no code changes.

## Branch Safety Guard

```bash
CURRENT_BRANCH=$(git rev-parse --abbrev-ref HEAD)                                                         # timeout: 3000
DEFAULT_BRANCH=$(git symbolic-ref refs/remotes/origin/HEAD 2>/dev/null | sed 's@^refs/remotes/origin/@@') # timeout: 3000
if [ "$CURRENT_BRANCH" = "$DEFAULT_BRANCH" ] || [ "$CURRENT_BRANCH" = "main" ] || [ "$CURRENT_BRANCH" = "master" ]; then
    echo "⚠ On default branch ($CURRENT_BRANCH) — create a feature branch before running /develop"
    exit 1
fi
```

Guard fires: stop, report branch name, ask user create feature branch.

## Quality Stack

Run after all mode-specific steps complete.

**Tool detection** — run once, reuse throughout:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# project lockfile picks the env — uv present but no uv.lock (poetry/pip repo) must not run outside its env
if command -v uv >/dev/null 2>&1 && [ -f uv.lock ]; then RUNNER="uv run"
elif command -v poetry >/dev/null 2>&1 && [ -f poetry.lock ]; then RUNNER="poetry run"
else RUNNER="python -m"; fi
case "$RUNNER" in "uv run") R=(uv run);; "poetry run") R=(poetry run);; "python -m") R=(python -m);; *) echo "! BLOCKED — runner state missing or not one of: uv run, poetry run, python -m (re-run Tool detection)"; exit 1;; esac
# ruff pinned in pre-commit → run the pinned hooks, never bare ruff (version/config drift vs CI)
USE_PRECOMMIT=0
[ -f .pre-commit-config.yaml ] && grep -q "ruff" .pre-commit-config.yaml && command -v pre-commit >/dev/null 2>&1 && USE_PRECOMMIT=1

SKIP_RUFF=0
if ! "${R[@]}" ruff --version >/dev/null 2>&1; then
    echo "WARNING: ruff not available — skipping lint/format steps"
    SKIP_RUFF=1
fi

SKIP_MYPY=0
if ! "${R[@]}" mypy --version >/dev/null 2>&1; then
    echo "WARNING: mypy not available — skipping type check step"
    SKIP_MYPY=1
fi

# each later block is its own Bash() call — bare $RUNNER/$SKIP_RUFF/$SKIP_MYPY would read empty there
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-runner-${CSID}" "$RUNNER" || exit $?
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-skip-ruff-${CSID}" "$SKIP_RUFF" || exit $?
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-skip-mypy-${CSID}" "$SKIP_MYPY" || exit $?
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-precommit-${CSID}" "$USE_PRECOMMIT" || exit $?
```

- `$RUNNER` (`"uv run"`, `"poetry run"`, `"python -m"`) is a two-token string — a bare `$RUNNER <cmd>` does not word-split under zsh (Claude Code's Bash tool login shell on macOS: no word-splitting on a bare `"$VAR"`, only on unquoted command substitution). Every fence therefore maps the saved string to the array `R` through a closed `case` and calls `"${R[@]}" <tool> …`; `"${R[@]}"` expands to separate words in bash and zsh alike.
- No shell re-parse of any string: a sentinel is a lookup key into the closed `case`, never a command. A value outside the three literals (stale, planted, or corrupted session file) prints `! BLOCKED` and exits 1 — nothing runs.
- `set -o pipefail` (bash/zsh/ksh extension, absent from POSIX `sh`/`dash` — present in both shells this Bash tool resolves to) replaces `${PIPESTATUS[0]}` — zsh has no bash-style `PIPESTATUS`, only a differently-indexed lowercase `$pipestatus`.
- Every fence below that uses `R`, `$SKIP_RUFF`, or `$SKIP_MYPY` re-reads its sentinel first — a fresh `Bash()` call never inherits this block's shell state.
- Optional multi-word arguments (`XDIST`, `_QS_DOCTEST_ARGS`, `RETRY`) are arrays too, expanded as `"${NAME[@]}"` (an empty array expands to nothing). Never enable `set -u` in these fences: bash 3.2 (macOS `/bin/bash`) aborts on `"${EMPTY[@]}"` under it.
- Data operands (a test id, module path, or other repo-derived value) are ordinary quoted arguments — `"$VAR"` — one argument each, no re-splitting, no globbing (a bare `[...]` in a pytest parametrized node-id aborts zsh with `NOMATCH` only when the word is unquoted).
- `<test_dir>`, `<target_module>`, `<changed_files>` and `<module>` are substitution tokens, never executable shell operands. Before running the fences below, resolve them from the mode's scope and use the Write tool to replace four session files:
  - `${TMPDIR:-/tmp}/quality-stack-test-dir-${CSID}` (one test-directory path)
  - `${TMPDIR:-/tmp}/quality-stack-target-modules-${CSID}` (one doctest module path per line)
  - `${TMPDIR:-/tmp}/quality-stack-changed-files-${CSID}` (one changed file path per line)
  - `${TMPDIR:-/tmp}/quality-stack-module-${CSID}` (one dotted module name for the optional codemap check)
- Write actual paths or names, without shell quoting, with a trailing newline and no empty entries. Missing, empty or unresolved targets halt with `! BLOCKED` before tool execution.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUNNER < "${TMPDIR:-/tmp}/quality-stack-runner-${CSID}" 2>/dev/null || RUNNER=""
case "$RUNNER" in "uv run") R=(uv run);; "poetry run") R=(poetry run);; "python -m") R=(python -m);; *) echo "! BLOCKED — runner state missing or not one of: uv run, poetry run, python -m (re-run Tool detection)"; exit 1;; esac
IFS= read -r SKIP_RUFF < "${TMPDIR:-/tmp}/quality-stack-skip-ruff-${CSID}" 2>/dev/null || SKIP_RUFF=0
IFS= read -r SKIP_MYPY < "${TMPDIR:-/tmp}/quality-stack-skip-mypy-${CSID}" 2>/dev/null || SKIP_MYPY=0
IFS= read -r USE_PRECOMMIT < "${TMPDIR:-/tmp}/quality-stack-precommit-${CSID}" 2>/dev/null || USE_PRECOMMIT=0
CHANGED_FILES=()
n=1
_path=""
while IFS= read -r _path || [ -n "$_path" ]; do
    case "$_path" in ""|*'<'*|*'>'*) echo "! BLOCKED — changed file target missing or unresolved"; exit 1;; esac
    CHANGED_FILES[n]=$_path; n=$((n+1))
done < "${TMPDIR:-/tmp}/quality-stack-changed-files-${CSID}"
[ "${#CHANGED_FILES[@]}" -gt 0 ] || { echo "! BLOCKED — changed files missing; resolve targets first"; exit 1; }
set -o pipefail
if [ "${USE_PRECOMMIT:-0}" -eq 1 ]; then pre-commit run --files "${CHANGED_FILES[@]}"  # timeout: 120000
else
    [ "${SKIP_RUFF:-0}" -ne 1 ] && "${R[@]}" ruff check "${CHANGED_FILES[@]}" --fix  # timeout: 30000
    [ "${SKIP_RUFF:-0}" -ne 1 ] && "${R[@]}" ruff format "${CHANGED_FILES[@]}"  # timeout: 30000
fi
MYPY_EXIT=skipped
_QS_MYPY_LOG="${TMPDIR:-/tmp}/quality-stack-mypy-${CSID}.log"
if [ "${SKIP_MYPY:-0}" -ne 1 ]; then
    _QS_RAW=$(mktemp "${TMPDIR:-/tmp}/quality-stack-${CSID}.XXXXXXXX") || exit $?
    "${R[@]}" mypy "${CHANGED_FILES[@]}" --no-error-summary > "$_QS_RAW" 2>&1;  # timeout: 30000
    MYPY_EXIT=$?
    python -I -c 'import os,sys; os.replace(sys.argv[1],sys.argv[2])' "$_QS_RAW" "$_QS_MYPY_LOG" || {
        _QS_RC=$?
        echo "! log retained at $_QS_RAW"
        exit "$_QS_RC"
    }
    head -30 "$_QS_MYPY_LOG"
fi
echo "MYPY_EXIT=$MYPY_EXIT"
```

- Pinned path: `pre-commit run` applies the project's own pinned hooks (ruff included) to the changed files — hook fixes rewrite files, same as `ruff --fix`/`format`. `pre-commit run` exits non-zero whenever a hook modified a file, even with nothing left to fix → on non-zero re-run the same line once; second run non-zero = hook findings left to fix.
- `MYPY_EXIT` is advisory, never a halt: non-zero = type errors in changed files → fix before the report (or spawn **foundry:linting-expert**, below); list any left unfixed in the report. `skipped` = mypy unavailable.

**xdist capability probe** (wide run only — failure-reading retries below always stay serial). `cc_develop/skills/_shared/runner-detection.md` had its own copy of this probe; deleted — round-2 review (H2) found it write-only, its `XDIST_AVAILABLE`/`XDIST_ARGS` sentinel never consumed anywhere in `cc_develop`, and `plugins/CLAUDE.md` §Self-Contained `_shared` forbids this file reading `cc_develop`'s copy to wire the two together, so the dead code was deleted rather than force-wired:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUNNER < "${TMPDIR:-/tmp}/quality-stack-runner-${CSID}" 2>/dev/null || RUNNER=""
case "$RUNNER" in "uv run") R=(uv run);; "poetry run") R=(poetry run);; "python -m") R=(python -m);; *) echo "! BLOCKED — runner state missing or not one of: uv run, poetry run, python -m (re-run Tool detection)"; exit 1;; esac
XDIST_ARGS=""
"${R[@]}" pytest --help 2>/dev/null | grep -qi numprocesses && XDIST_ARGS="-n auto"
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-xdist-args-${CSID}" "$XDIST_ARGS" || exit $?
```

**Doctest-fold collection check** — run before merging, not after; a clean collection here is what makes the merge safe. `<target_module>` is the module(s) `--doctest-modules` would otherwise scan separately:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUNNER < "${TMPDIR:-/tmp}/quality-stack-runner-${CSID}" 2>/dev/null || RUNNER=""
case "$RUNNER" in "uv run") R=(uv run);; "poetry run") R=(poetry run);; "python -m") R=(python -m);; *) echo "! BLOCKED — runner state missing or not one of: uv run, poetry run, python -m (re-run Tool detection)"; exit 1;; esac
DOCTEST_MERGED=false
IFS= read -r TEST_DIR < "${TMPDIR:-/tmp}/quality-stack-test-dir-${CSID}" 2>/dev/null || TEST_DIR=""
case "$TEST_DIR" in ""|*'<'*|*'>'*) echo "! BLOCKED — test directory missing or unresolved"; exit 1;; esac
TARGET_MODULES=()
n=1
_path=""
while IFS= read -r _path || [ -n "$_path" ]; do
    case "$_path" in ""|*'<'*|*'>'*) echo "! BLOCKED — doctest module target missing or unresolved"; exit 1;; esac
    TARGET_MODULES[n]=$_path; n=$((n+1))
done < "${TMPDIR:-/tmp}/quality-stack-target-modules-${CSID}"
[ "${#TARGET_MODULES[@]}" -gt 0 ] || { echo "! BLOCKED — doctest modules missing; resolve targets first"; exit 1; }
_QS_COLLECT_LOG="${TMPDIR:-/tmp}/quality-stack-doctest-collect-${CSID}.log"
_QS_RAW=$(mktemp "${TMPDIR:-/tmp}/quality-stack-${CSID}.XXXXXXXX") || exit $?
"${R[@]}" pytest "$TEST_DIR" --doctest-modules "${TARGET_MODULES[@]}" --collect-only -q > "$_QS_RAW" 2>&1 && DOCTEST_MERGED=true
python -I -c 'import os,sys; os.replace(sys.argv[1],sys.argv[2])' "$_QS_RAW" "$_QS_COLLECT_LOG" || {
    _QS_RC=$?
    echo "! log retained at $_QS_RAW"
    exit "$_QS_RC"
}
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-doctest-merged-${CSID}" "$DOCTEST_MERGED" || exit $?
```

Notes on the doctest collection fence above:

- No `rm -f` in this fence — a fence containing `rm -f` is flagged `is_dangerous` by `blueprint-allow.js`, which declines the *whole* submitted block before any manifest lookup regardless of what else shares it (same defect class R2 fixed on the wide-run fence below). Cleanup for this log lives in the isolated cleanup fence below, alongside the wide-run log — same cost, already paid.
- Collection fails (exit non-zero — malformed `>>>` prompt, import error, etc.) → `DOCTEST_MERGED` stays `false`; the cause is on disk at `$_QS_COLLECT_LOG` either way now (previously kept only on the failure branch); doctests run as the separate pass below. This is a graceful degrade, not a halt — report status becomes `not-merged`, nothing more.
- `$RUNNER` here is a sentinel read-back from the detection fence (mapped to `R` by the closed `case`), not shell state — a `tox`/`make test` runner never reaches this block at all; those degrade via `runner-detection.md`'s own unwrapped-`PYTEST_CMD` fallback instead.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUNNER < "${TMPDIR:-/tmp}/quality-stack-runner-${CSID}" 2>/dev/null || RUNNER=""
case "$RUNNER" in "uv run") R=(uv run);; "poetry run") R=(poetry run);; "python -m") R=(python -m);; *) echo "! BLOCKED — runner state missing or not one of: uv run, poetry run, python -m (re-run Tool detection)"; exit 1;; esac
IFS= read -r XDIST_ARGS < "${TMPDIR:-/tmp}/quality-stack-xdist-args-${CSID}" 2>/dev/null || XDIST_ARGS=""
IFS= read -r DOCTEST_MERGED < "${TMPDIR:-/tmp}/quality-stack-doctest-merged-${CSID}" 2>/dev/null || DOCTEST_MERGED=false
IFS= read -r TEST_DIR < "${TMPDIR:-/tmp}/quality-stack-test-dir-${CSID}" 2>/dev/null || TEST_DIR=""
case "$TEST_DIR" in ""|*'<'*|*'>'*) echo "! BLOCKED — test directory missing or unresolved"; exit 1;; esac
TARGET_MODULES=()
n=1
_path=""
while IFS= read -r _path || [ -n "$_path" ]; do
    case "$_path" in ""|*'<'*|*'>'*) echo "! BLOCKED — doctest module target missing or unresolved"; exit 1;; esac
    TARGET_MODULES[n]=$_path; n=$((n+1))
done < "${TMPDIR:-/tmp}/quality-stack-target-modules-${CSID}"
[ "${#TARGET_MODULES[@]}" -gt 0 ] || { echo "! BLOCKED — doctest modules missing; resolve targets first"; exit 1; }
_QS_LOG="${TMPDIR:-/tmp}/quality-stack-run1-${CSID}.log"
_QS_DOCTEST_ARGS=()
if [ "$DOCTEST_MERGED" = "true" ]; then
    _QS_DOCTEST_ARGS[1]=--doctest-modules; n=2
    for _path in "${TARGET_MODULES[@]}"; do _QS_DOCTEST_ARGS[n]=$_path; n=$((n+1)); done
fi
XDIST=()
[ "$XDIST_ARGS" = "-n auto" ] && XDIST=(-n auto)
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-suite-exit-${CSID}" pending || exit $?
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-retry-a-exit-${CSID}" pending || exit $?
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-flaky-detected-${CSID}" false || exit $?
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-failed-ids-${CSID}" || exit $?
# Capture to a private regular file so inherited output descriptors cannot delay completion: pytest exit stays in $? (a failing writer can't mask a real exit-5 config error);
# log complete on disk before grep. Publish the private log by rename so parsing and display see the same raw bytes without buffering a copy.
_QS_RAW=$(mktemp "${TMPDIR:-/tmp}/quality-stack-${CSID}.XXXXXXXX") || exit $?
"${R[@]}" pytest "$TEST_DIR" "${_QS_DOCTEST_ARGS[@]}" -v --tb=short -rfE "${XDIST[@]}" > "$_QS_RAW" 2>&1;  # timeout: 600000
SUITE_EXIT=$?
echo "SUITE_EXIT=$SUITE_EXIT"
python -I -c 'import os,sys; os.replace(sys.argv[1],sys.argv[2])' "$_QS_RAW" "$_QS_LOG" || {
    _QS_RC=$?
    echo "! log retained at $_QS_RAW"
    exit "$_QS_RC"
}
tail -20 "$_QS_LOG"

if [ $SUITE_EXIT -eq 5 ]; then
    echo "✗ CONFIG ERROR: no tests collected (exit 5) — not a test failure; check test_dir/markers"
    echo "Quality stack halted — do not proceed further"
    exit 1
fi

if [ $SUITE_EXIT -ne 0 ]; then
    # Full untruncated log, not tail-capped — safe to grep every FAILED/ERROR line. -rfE reports fixture/collection ERRORs too: ERROR-only exit must still retry, never hit empty-set halt below.
    # sed captures id by pytest node-id grammar (whitespace-free prefix + at most one [bracket] group holding at most one nested [..] level; params only part with spaces/dashes), never a " - " split — reason text may contain " - " and over-capture.
    # [^[:space:]] not \S — BSD sed (macOS) has no \S. No awk '{print $2}' — truncates at first whitespace, breaks on space inside bracket params.
    FAILED_IDS=$(export LC_ALL=C; grep -aE '^(FAILED|ERROR) ' "$_QS_LOG" | sed -E 's/^(FAILED|ERROR) ([^[:space:][]+(\[([^][]|\[[^]]*\])*\])?).*$/\2/' | sort -u)

    if [ -z "$FAILED_IDS" ]; then
        # Degenerate empty set — never invoke pytest with zero node-id args (widens scope to rootdir).
        echo "✗ GENUINE FAILURE: suite exit $SUITE_EXIT but no FAILED/ERROR node-ids parsed — inspect output above"
        echo "Quality stack halted — do not proceed further"
        exit 1
    fi

    # No mapfile (absent in zsh and bash 3.2) — ids go into an array with a while-read loop; each is one argument.

    # Doctest node-id file part matches neither default python_files pattern (test_*.py, *_test.py); custom python_files
    # degrades safely (worst case: real test misclassified as doctest, never the reverse).
    DOCTEST_FAILED_IDS=$(printf '%s\n' "$FAILED_IDS" | while IFS= read -r _id; do
        _base=$(basename "${_id%%::*}")
        case "$_base" in
            (test_*.py|*_test.py) ;;
            (*) printf '%s\n' "$_id" ;;
        esac
    done)

    if [ -n "$DOCTEST_FAILED_IDS" ]; then
        # Doctests deterministic, not flaky-eligible — mismatch = genuine failure on first read, never routed through
        # retry or FLAKY mark-and-ignore prompt (assumes a markable pytest test function).
        echo "✗ GENUINE FAILURE: doctest assertion failed:"
        printf '  %s\n' "$DOCTEST_FAILED_IDS"
        echo "Quality stack halted — do not proceed further"
        exit 1
    fi

    # Preserve bytes one-to-one so a non-UTF-8 node ID survives the sentinel. The writer copies stdin
    # verbatim, so neither this pipe nor Retry A needs a Latin-1 conversion or an external converter.
    set -o pipefail
    printf '%s\n' "$FAILED_IDS" | python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-failed-ids-${CSID}" - || exit $?
fi
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-suite-exit-${CSID}" "$SUITE_EXIT" || exit $?
```

Run the wide suite, Retry A and Retry B as separate `Bash()` calls, each with its own 600000 ms timeout. Continue only after the preceding call completes without a halt; the suite-exit sentinel stays `pending` on interruption, so an incomplete wide run cannot authorize retries. Failure IDs and exit states are session-scoped files, never inherited shell variables.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUNNER < "${TMPDIR:-/tmp}/quality-stack-runner-${CSID}" 2>/dev/null || RUNNER=""
case "$RUNNER" in "uv run") R=(uv run);; "poetry run") R=(poetry run);; "python -m") R=(python -m);; *) echo "! BLOCKED — runner state missing or not one of: uv run, poetry run, python -m (re-run Tool detection)"; exit 1;; esac
IFS= read -r SUITE_EXIT < "${TMPDIR:-/tmp}/quality-stack-suite-exit-${CSID}" 2>/dev/null || SUITE_EXIT=""
case "$SUITE_EXIT" in 0) exit 0;; 1|2|3|4) ;; *) echo "! BLOCKED — wide run incomplete or halted; inspect its output before retrying"; exit 1;; esac
IFS= read -r FAILED_IDS < "${TMPDIR:-/tmp}/quality-stack-failed-ids-${CSID}" 2>/dev/null || FAILED_IDS=""
if [ -z "$FAILED_IDS" ]; then
    echo "! BLOCKED — failing node-id state missing; inspect the wide run"
    exit 1
fi
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-retry-a-exit-${CSID}" pending || exit $?
# Retry A: exactly the failing node-ids, serial (never -n while reading a failure).
# Each id is one array element → one argument, never re-split or glob-eligible (zsh NOMATCH aborts on bare "[...]",
# which every parametrized id contains). File redirection, not a pipe: a piped loop runs in a subshell and loses the array;
# not a heredoc: heredoc breaks fence parsing in list-item context and drops whole fence from blueprint manifest.
RETRY=()
n=1
while IFS= read -r _id; do
    [ -n "$_id" ] && RETRY[n]=$_id && n=$((n+1))
done < "${TMPDIR:-/tmp}/quality-stack-failed-ids-${CSID}"
"${R[@]}" pytest --tb=short -v "${RETRY[@]}"  # timeout: 600000
RETRY_A_EXIT=$?
if [ $RETRY_A_EXIT -ne 0 ]; then
    echo "✗ GENUINE FAILURE: failing node-id(s) fail again on isolated re-run"
    echo "Quality stack halted — do not proceed further"
    exit 1
fi
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-retry-a-exit-${CSID}" "$RETRY_A_EXIT" || exit $?
```

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUNNER < "${TMPDIR:-/tmp}/quality-stack-runner-${CSID}" 2>/dev/null || RUNNER=""
case "$RUNNER" in "uv run") R=(uv run);; "poetry run") R=(poetry run);; "python -m") R=(python -m);; *) echo "! BLOCKED — runner state missing or not one of: uv run, poetry run, python -m (re-run Tool detection)"; exit 1;; esac
IFS= read -r SUITE_EXIT < "${TMPDIR:-/tmp}/quality-stack-suite-exit-${CSID}" 2>/dev/null || SUITE_EXIT=""
case "$SUITE_EXIT" in 0) exit 0;; 1|2|3|4) ;; *) echo "! BLOCKED — wide run incomplete or halted; inspect its output before retrying"; exit 1;; esac
IFS= read -r RETRY_A_EXIT < "${TMPDIR:-/tmp}/quality-stack-retry-a-exit-${CSID}" 2>/dev/null || RETRY_A_EXIT=""
[ "$RETRY_A_EXIT" = "0" ] || { echo "! BLOCKED — Retry A incomplete or failed; do not continue"; exit 1; }
IFS= read -r TEST_DIR < "${TMPDIR:-/tmp}/quality-stack-test-dir-${CSID}" 2>/dev/null || TEST_DIR=""
case "$TEST_DIR" in ""|*'<'*|*'>'*) echo "! BLOCKED — test directory missing or unresolved"; exit 1;; esac
IFS= read -r XDIST_ARGS < "${TMPDIR:-/tmp}/quality-stack-xdist-args-${CSID}" 2>/dev/null || XDIST_ARGS=""
# Retry B: full-dir, serial — rules out order-dependency without conflating it with xdist contention.
"${R[@]}" pytest "$TEST_DIR" -v --tb=short  # timeout: 600000
RETRY_B_EXIT=$?
if [ $RETRY_B_EXIT -ne 0 ]; then
    echo "✗ GENUINE FAILURE: order-dependent — passes isolated, fails in full-dir serial re-run"
    echo "Quality stack halted — do not proceed further"
    exit 1
fi

if [ -n "$XDIST_ARGS" ]; then
    echo "⚠ PARALLEL_FAIL_SERIAL_PASS: failed only under $XDIST_ARGS, passes fully serial"
    echo "Quality stack halted — passes serially and fails only under -n: a real test-isolation defect, never an xdist artifact. Investigate before proceeding."
    exit 1
fi
FLAKY_DETECTED=true
python -I "${CLAUDE_PLUGIN_ROOT}/bin/write_sentinel.py" "${TMPDIR:-/tmp}/quality-stack-flaky-detected-${CSID}" "$FLAKY_DETECTED" || exit $?
```

Log cleanup lives in its own fence, not inline above — `rm -f` flags a fence `is_dangerous`, and `blueprint-allow.js` re-runs that check on the whole submitted block before any manifest lookup, so a `rm -f` inside the 47-command wide-run fence cost the *entire* fence its manifest coverage (prompts every call, R2). Isolated here, the two display logs are unlinked after success. Runs only when the fence above did not halt — every failure path `exit 1`s first, which leaves the log on disk for debugging; intentional, not a regression:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
unlink "${TMPDIR:-/tmp}/quality-stack-run1-${CSID}.log" || exit $?
unlink "${TMPDIR:-/tmp}/quality-stack-doctest-collect-${CSID}.log" || exit $?
```

Deviation from the plan's stated `--junitxml` mechanism, noted explicitly: `--junitxml` was proposed to fix `run_pytest_short.py`'s lossy `tail -20` wrapper capture — that lossiness doesn't apply here, since this block calls `"${R[@]}" pytest ...` directly and captures full untruncated output to a session-scoped log file. `-rfE`'s `FAILED <node-id>`/`ERROR <node-id>` lines are already valid pytest node-id syntax, needing no `classname`/`name` → node-id reconstruction that XML parsing would require. Simpler, same non-lossy guarantee.

`FLAKY_DETECTED` is reachable only when run 1 was serial — a genuinely flaky test under `-n auto` takes the `PARALLEL_FAIL_SERIAL_PASS` branch above and halts as a suspected isolation bug instead, per the plan's stated design; no serial-re-run offer before that halt in this revision.

Read `${TMPDIR:-/tmp}/quality-stack-flaky-detected-${CSID}` after Retry B; only `true` authorizes the flaky prompt below. Missing or `false` never means flaky. To name the failing tests, read the original node IDs directly from `${TMPDIR:-/tmp}/quality-stack-failed-ids-${CSID}`, one per line as in Retry A. A failed or interrupted call halts the sequence; never proceed to cleanup or reporting from an incomplete call.

`FLAKY_DETECTED=true` (failed run 1, passed isolated re-run, passed full-dir serial re-run, run 1 was already serial — not `-n` — and no doctest id was among the failures):

- **Do NOT fall through** — invoke `AskUserQuestion` with question text `⚠ FLAKY: test(s) failed initial run, passed both isolated and full-dir serial re-runs` naming the tests (not printed as reply text before the call — text written before a tool call can arrive as an empty progress update):
  - (a) **Mark and continue** — add `@pytest.mark.flaky(reruns=3)` marker and `# TODO: flaky — investigate <date>` comment to failing test(s); then continue quality stack
  - (b) **Fix now** — stop quality stack here; investigate and fix flaky test before proceeding
  - (c) **Abort** — cancel skill run
- On (b) or (c): stop quality stack execution immediately
- On (a): apply marker + comment, then continue

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUNNER < "${TMPDIR:-/tmp}/quality-stack-runner-${CSID}" 2>/dev/null || RUNNER=""
case "$RUNNER" in "uv run") R=(uv run);; "poetry run") R=(poetry run);; "python -m") R=(python -m);; *) echo "! BLOCKED — runner state missing or not one of: uv run, poetry run, python -m (re-run Tool detection)"; exit 1;; esac
IFS= read -r DOCTEST_MERGED < "${TMPDIR:-/tmp}/quality-stack-doctest-merged-${CSID}" 2>/dev/null || DOCTEST_MERGED=false
TARGET_MODULES=()
n=1
_path=""
while IFS= read -r _path || [ -n "$_path" ]; do
    case "$_path" in ""|*'<'*|*'>'*) echo "! BLOCKED — doctest module target missing or unresolved"; exit 1;; esac
    TARGET_MODULES[n]=$_path; n=$((n+1))
done < "${TMPDIR:-/tmp}/quality-stack-target-modules-${CSID}"
[ "${#TARGET_MODULES[@]}" -gt 0 ] || { echo "! BLOCKED — doctest modules missing; resolve targets first"; exit 1; }
set -o pipefail
if [ "$DOCTEST_MERGED" != "true" ]; then
    "${R[@]}" pytest --doctest-modules "${TARGET_MODULES[@]}" -v 2>&1 | tail -20  # timeout: 600000
    DOCTEST_EXIT=$?  # pipefail: pytest's exit, not tail's
    # 5 = no doctests in module, not a failure; doctests deterministic → never retried
    case $DOCTEST_EXIT in
        0|5) ;;
        1)
            echo "✗ GENUINE FAILURE: doctest assertion failed in separate doctest pass"
            echo "Quality stack halted — do not proceed further"
            exit 1
            ;;
        *)
            echo "✗ CONFIG ERROR: separate doctest pass exit $DOCTEST_EXIT — pytest interrupted, internal or usage error"
            echo "Quality stack halted — do not proceed further"
            exit 1
            ;;
    esac
fi
```

**Doctest report status** (3-state, replaces the old pass/fail derivation — `report-templates.md:30` reads this): `not-merged` when `DOCTEST_MERGED=false` and the separate pass above exited `0` or `5` (degraded path, nothing failed); else `pass` when `SUITE_EXIT=0` or the merged run's only failures were non-doctest (already resolved by retry above); else `fail` — a doctest id was present in `DOCTEST_FAILED_IDS`, or the separate pass exited non-zero other than `5`, and the run already halted before reaching this line.

Spawn **foundry:linting-expert** agent if mypy or ruff issues need non-trivial fixes.

**Post-change blast radius** (if codemap installed — soft check):

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_ROOT=$(git rev-parse --show-toplevel 2>/dev/null); [ -n "$_ROOT" ] || _ROOT="$PWD"
PROJ=$(basename "$_ROOT")
_IDX="${CODEMAP_INDEX_DIR:-$_ROOT/.cache/codemap}"
if command -v codemap-py >/dev/null 2>&1 && [ -f "${_IDX}/${PROJ}.json" ]; then
    IFS= read -r MODULE < "${TMPDIR:-/tmp}/quality-stack-module-${CSID}" 2>/dev/null || MODULE=""
    case "$MODULE" in ""|*'<'*|*'>'*) echo "! BLOCKED — module name missing or unresolved"; exit 1;; esac
    codemap-py query rdeps "$MODULE" 2>/dev/null | head -20
    echo "^ review rdeps — changes here may affect callers"
fi
```

## Recovery

Stack fails (tests, lint, type check) — pick rollback depth by scope:

1. **Targeted revert** — single file broke: `git checkout HEAD -- <file>` then re-run stack on remaining files — **confirm with user before running**; discards all uncommitted changes in that file (destructive)
2. **Partial revert** — feature branch has mixed good/bad commits: `git revert <bad-commit>` (preserves history)
3. **Full revert** — nothing salvageable: `git reset --hard <last-clean-sha>` — **confirm with user before running**; destructive

Document option used in Final Report, "Recovery" subsection.

## Codex Quota Stop

Applies to every `bridge:*` result in this develop run: the Codex pre-pass review and each Codex Mechanical Delegation call. A peer out of credits fails every later call, and the bridge never retries one.

- After a `blocked` or `timeout` result, Read the incident file its `incident` field names and decide only from that file's `fault`: `quota-exhausted` → stage the line `codex-blocked:quota` to the calling skill's `$DEV_DIR/checkpoint.md.rec` (Write tool) and append it with `append_ledger.py`, then continue this run in-house.
- A null `incident`, an unreadable incident file, or any other `fault` (`rate-limited`, `capacity`, `blocked`, …) keeps today's path. Never decide from verdict or blockers text: a model-authored `blocked` result can carry the same words with a null `incident`.
- A `foundry:challenger` reply in this run signals the same fault when its own Codex cross-check met it. An envelope, when present, decides alone through its top-level `"codex_blocked": "quota"` key; without a demanded envelope, only a `⚠ codex-blocked:quota` line counts, and only as the first non-blank line under the reply's first `## Codex Cross-Check` heading outside any code fence. Record the same line the same way; other report text never counts.
- Once `$DEV_DIR/checkpoint.md` holds `codex-blocked:quota`, no `bridge:*` call runs for the rest of the run, and every later `foundry:challenger` prompt carries `--no-codex`.
- Report the skipped Codex work as `codex-blocked:quota`, never as a no-op, a failure or an absent bridge. No question is added.

## Codex Pre-pass

Use this pre-pass only when explicitly requested, or as the one bounded independent implementation challenge selected by the caller. Degrades gracefully if Codex unavailable; an unavailable required challenge remains an open coverage gap.

Load `codex-prepass.md` via `cat` (not the Read tool — `Bash(cat:*)` grant is version-proof) and run Codex pre-pass on changes.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _SHARED < "${TMPDIR:-/tmp}/qs-shared-dir-${CSID}" 2>/dev/null || _SHARED=""
[ -n "$_SHARED" ] || { echo "! BLOCKED — qs-shared-dir sentinel missing; consumer must persist its own _shared dir before loading this file"; exit 1; }
cat "$_SHARED/codex-prepass.md"  # timeout: 5000
```

### Codex pre-pass: additional inline steps (step 1 is in the shared file)

2. **Collect findings**: build `CODEX_FINDINGS` — bullet list of every flagged issue from `bridge:review` output. Nothing found or step skipped → set `CODEX_FINDINGS=""`. Review read-only, no working-tree changes.
3. **Actor context**: note whether Codex involved (found real issues acted on). Pass as context when committing — `git-commit.md` decides trailers.
4. **Quota stop**: apply §Codex Quota Stop to the `bridge:review` result before anything else reads it.

Include `### Codex Pre-pass` section in final report:

- Available + findings: list what Codex flagged (become `CODEX_FINDINGS` seed)
- Available + no issues: "Codex pre-pass: no issues found"
- Quota stop: "Codex pre-pass: codex-blocked:quota — peer out of credits, rest of run in-house"
- Skipped (unavailable): "bridge@borda-ai-rig absent, stale or disabled — pre-pass skipped"

## Progressive Review Loop

Run only when the user explicitly requests iterative review-and-fix convergence; otherwise skip it and do not load it. Load `progressive-review-loop.md` through `render_plugin_root.py`, not `cat` (its fences call this plugin's `session_store.py`, and only the renderer resolves that bootstrap token), then follow it.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _SHARED < "${TMPDIR:-/tmp}/qs-shared-dir-${CSID}" 2>/dev/null || _SHARED=""
[ -n "$_SHARED" ] || { echo "! BLOCKED — qs-shared-dir sentinel missing; consumer must persist its own _shared dir before loading this file"; exit 1; }
python -I "${CLAUDE_PLUGIN_ROOT}/bin/render_plugin_root.py" "$_SHARED/progressive-review-loop.md"  # timeout: 5000
```

## Codex Mechanical Delegation

Load `codex-delegation.md` via `cat` (not the Read tool — `Bash(cat:*)` grant is version-proof) and apply delegation criteria. Delegate mechanical follow-up tasks to Codex when accurate specific brief writable.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _SHARED < "${TMPDIR:-/tmp}/qs-shared-dir-${CSID}" 2>/dev/null || _SHARED=""
[ -n "$_SHARED" ] || { echo "! BLOCKED — qs-shared-dir sentinel missing; consumer must persist its own _shared dir before loading this file"; exit 1; }
cat "$_SHARED/codex-delegation.md"  # timeout: 5000
```

Distinct from Codex pre-pass — pre-pass checks implementation diff for correctness; mechanical delegation outsources low-level follow-up (scaffolding, boilerplate, migration scripts) after review loop closes.

Before each `bridge:implement` dispatch, check `$DEV_DIR/checkpoint.md` for a `codex-blocked:quota` line; present → keep that task in-house and never dispatch it. Apply §Codex Quota Stop to each result, so one quota fault keeps every remaining task in-house.

Include `### Codex Delegation` section in final report only when tasks were delegated or kept in-house by a quota stop (listed as `codex-blocked:quota`) — omit entirely otherwise.
