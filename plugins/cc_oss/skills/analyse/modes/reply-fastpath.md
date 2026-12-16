<!-- file: reply-fastpath.md — consumers: oss skills/analyse/SKILL.md (Step 2) -->

Skip when `REPLY_MODE=false` and `DIRECT_PATH_MODE=false`.

**Direct report path** (`DIRECT_PATH_MODE=true` — checked first). The error branches below execute as explicit bash `exit 1` blocks — `stop` is not prose advice; the workflow must terminate hard before any downstream step can fire a misleading `Item .md not found on GitHub` error:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload vars (Check 41)
_FLAG_FILE="${TMPDIR:-/tmp}/analyse-reply-mode-${CSID}"
[ -f "$_FLAG_FILE" ] && [ ! -L "$_FLAG_FILE" ] && IFS= read -r REPLY_MODE < "$_FLAG_FILE" && printf '%s\n' "$REPLY_MODE" | cmp -s - "$_FLAG_FILE" || REPLY_MODE=""
_FLAG_FILE="${TMPDIR:-/tmp}/analyse-direct-path-mode-${CSID}"
[ -f "$_FLAG_FILE" ] && [ ! -L "$_FLAG_FILE" ] && IFS= read -r DIRECT_PATH_MODE < "$_FLAG_FILE" && printf '%s\n' "$DIRECT_PATH_MODE" | cmp -s - "$_FLAG_FILE" || DIRECT_PATH_MODE=""
IFS= read -r REPORT_FILE < "${TMPDIR:-/tmp}/analyse-report-file-${CSID}" 2>/dev/null || REPORT_FILE=""
# Every rejection clears delivery state so the Stop hook cannot demand an undelivered report.
reject_report() {
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/analyse-report-file-${CSID}" || exit $?
    exit 1
}
# closed set: a truncated or foreign value would match neither branch below and let a report path without --reply through
case "$REPLY_MODE" in true|false) ;; *) echo "! BLOCKED — analyse reply-mode state is malformed ('$REPLY_MODE'); rerun /oss:analyse"; reject_report ;; esac
case "$DIRECT_PATH_MODE" in true|false) ;; *) echo "! BLOCKED — analyse direct-path-mode state is malformed ('$DIRECT_PATH_MODE'); rerun /oss:analyse"; reject_report ;; esac
# both aborts clear the sentinel — leftover path to a never-written report would make enforce-analyse-header.js's Stop check wait for a report that never lands
if [ "$DIRECT_PATH_MODE" = "true" ] && [ "$REPLY_MODE" = "false" ]; then
    echo "! Error: report path '$REPORT_FILE' passed without --reply."
    echo "  Re-run as: /oss:analyse $REPORT_FILE --reply"
    echo "  Or use:    /oss:analyse <N> | vitality | ecosystem"
    reject_report
fi
if [ "$DIRECT_PATH_MODE" = "true" ] && [ "$REPLY_MODE" = "true" ] && [ ! -f "$REPORT_FILE" ]; then
    echo "! Error: report not found at $REPORT_FILE"
    reject_report
fi
if [ "$DIRECT_PATH_MODE" = "true" ] && [ "$REPLY_MODE" = "true" ] && [ -f "$REPORT_FILE" ]; then
    echo "[direct] using $REPORT_FILE"
    # Skip to Step 7 — orchestrator branches on DIRECT_PATH_MODE=true && REPLY_MODE=true
fi
```

After the block above: `DIRECT_PATH_MODE=true && REPLY_MODE=true && file exists` → skip to Step 7 (don't run auto-detection fast-path below).

Remaining fast-path logic (TODAY, REPORT_FILE auto-construction, drift check) only runs when `DIRECT_PATH_MODE=false`.

When `REPLY_MODE=true`, check if fresh report already exists before any API calls:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload vars (Check 41)
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/analyse-clean-args-${CSID}" 2>/dev/null || CLEAN_ARGS=""
IFS= read -r TODAY < "${TMPDIR:-/tmp}/analyse-today-${CSID}" 2>/dev/null || TODAY=$(date +%Y-%m-%d)
# Numeric mode only — vitality/ecosystem set REPORT_FILE in their mode files; DIRECT_PATH_MODE already set above.
python -I "$PLUGIN_ROOT/bin/build_analyse_paths.py" --clean-args "$CLEAN_ARGS" --today "$TODAY"  # timeout: 10000
```

- `FAST_PATH_TENTATIVE=true` → continue to Steps 3–4 for type detection and type-aware drift check. If no new activity confirmed (issues/discussions only): `FAST_PATH=true` → print `[resume] reusing existing report for #$CLEAN_ARGS` → jump to Step 7.
- `FAST_PATH_TENTATIVE=false` (report missing) → continue to Step 3.
