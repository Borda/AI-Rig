<!-- file: ci-status.md — consumers: review/modes/preflight.md, review/modes/post-agent.md -->

# Observe CI on the reviewed PR head

Run this block once at the calling step. Step 0 keeps the initial observation for reviewers. Step 5 stores the final observation separately for the report. Continue the source review immediately after each observation. Only the user starts a rerun. Never wait for checks, poll, or ask the user to rerun them.

Every observation records a gate in a run-scoped state file (Step 0's flag parse deletes it). An unavailable refresh holds an earlier gate only when gate, status, head and observation path are present and the head matches the frozen snapshot. Preserve the earlier observation's head and path when holding its gate. An unavailable refresh names the reason in `CI_STATUS`, including an earlier same-head `BLOCK` when held. A record that cannot be written adds `gate record not written` to `CI_STATUS`; an unavailable observation in that state holds `BLOCK`. Only the initial observation starts without a record: the preflight snapshot grants it once, the observation consumes that grant, and the Step 5 block withdraws any grant left before its own observation. A missing, consumed or unconsumable grant marks a later observation, so a failed Step 5 destination switch cannot pass the final observation off as the initial one. A later observation without a complete same-head record holds `BLOCK` and names the missing evidence.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
IFS= read -r PR_TAG < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || PR_TAG=""
if ! [[ "$PR_TAG" =~ ^[0-9]+$ ]]; then printf 'CI_STATUS=not applicable\nCI_GATE=PASS\n'; exit 0; fi
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
IFS= read -r CI_DIR < "${TMPDIR:-/tmp}/oss-review-ci-dir-${CSID}" 2>/dev/null || CI_DIR=""
CI_GATE_FILE="${TMPDIR:-/tmp}/oss-review-ci-gate-${CSID}"
CI_GRANT_FILE="${TMPDIR:-/tmp}/oss-review-ci-initial-${CSID}"
HELD_GATE=""; HELD_STATUS=""; HELD_HEAD=""; HELD_OBSERVED=""
[ -f "$CI_GATE_FILE" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in CI_GATE) HELD_GATE=$_SV ;; CI_STATUS) HELD_STATUS=$_SV ;; CI_HEAD) HELD_HEAD=$_SV ;; CI_OBSERVED) HELD_OBSERVED=$_SV ;; esac; done < "$CI_GATE_FILE"
PR_HEAD_SHA=""
[ -z "$SNAP_DIR" ] || PR_HEAD_SHA=$(jq -ber '.headRefOid | select(test("^([0-9a-f]{40}|[0-9a-f]{64})$"))' "$SNAP_DIR/pr-meta.json" 2>/dev/null) || PR_HEAD_SHA=""
if [[ -z "$PR_HEAD_SHA" || "$HELD_HEAD" != "$PR_HEAD_SHA" || -z "$HELD_STATUS" || -z "$HELD_OBSERVED" ]]; then
    HELD_GATE=""; HELD_STATUS=""; HELD_HEAD=""; HELD_OBSERVED=""
fi
# initial = consumed preflight's grant; lost, used or unconsumable grant = later observation, so no failed write fakes it
IFS= read -r CI_GRANT < "$CI_GRANT_FILE" 2>/dev/null || CI_GRANT=""
[ "$CI_GRANT" = granted ] && python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CI_GRANT_FILE" consumed || CI_GRANT=""
# failed or partial write leaves no complete record; only the initial observation may lack one
if [ "$HELD_GATE" = BLOCK ]; then
    HELD_NOTE=" · gate held from earlier same-head observation: $HELD_STATUS"
elif [ "$HELD_GATE" = PASS ] || { [ ! -f "$CI_GATE_FILE" ] && [ "$CI_GRANT" = granted ]; }; then
    HELD_GATE=PASS; HELD_NOTE=""
else
    HELD_GATE=BLOCK; HELD_STATUS="no complete gate record from the earlier observation"; HELD_NOTE=" · gate held: $HELD_STATUS"
fi
CI_GATE=$HELD_GATE
CI_OK=false
_WRITE_RC=0
if [ -n "$PR_HEAD_SHA" ] && [ -n "$CI_DIR" ] &&
   PR_URL=$(jq -ber '.url' "$SNAP_DIR/pr-meta.json") &&
   mkdir -p "$CI_DIR"; then
    CI_STATUS="unavailable (check data unavailable for reviewed head)"
    # The PR endpoint follows the branch. Discard checks if the head changed across the reads.
    CI_HEAD=$(gh pr view "$PR_URL" --json headRefOid --jq .headRefOid) || CI_HEAD=""
    CI_HEAD=${CI_HEAD%$_CR}  # Windows gh may end the line with CR
    if [ "$CI_HEAD" = "$PR_HEAD_SHA" ]; then
        CI_OK=true
        for _CHECK_SET in checks checks-required; do
            _CHECK_FLAGS=(); [ "$_CHECK_SET" != "checks-required" ] || _CHECK_FLAGS=(--required)
            _CHECK_RC=0
            # gh can return usable results on 1 or 8. Reserve 1 for a failed publication, even if gh also failed.
            ( set -o pipefail
              ( gh pr checks "$PR_URL" "${_CHECK_FLAGS[@]}" --json name,bucket 2> "$CI_DIR/$_CHECK_SET.err" || case $? in 1|8) : ;; *) exit 2 ;; esac ) |
                  ( python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CI_DIR/$_CHECK_SET.json" - || exit 1 )
            ) || _CHECK_RC=$?  # timeout: 15000
            case "$_CHECK_RC" in
                1) echo "! BLOCKED — cannot publish $_CHECK_SET.json"; _WRITE_RC=1; CI_OK=false; break ;;
                0)
                    if [ ! -s "$CI_DIR/$_CHECK_SET.json" ] && grep -qE '^no (required )?checks reported on ' "$CI_DIR/$_CHECK_SET.err"; then
                        python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CI_DIR/$_CHECK_SET.json" '[]' || { _WRITE_RC=$?; echo "! BLOCKED — cannot publish empty $_CHECK_SET.json"; CI_OK=false; break; }
                    fi
                    jq -se 'length == 1 and (.[0] | type == "array" and all(.[]; (.name | type == "string") and (.bucket | IN("pass","fail","pending","skipping","cancel"))))' "$CI_DIR/$_CHECK_SET.json" >/dev/null || CI_OK=false ;;
                *) CI_OK=false ;;
            esac
        done
        CI_HEAD=$(gh pr view "$PR_URL" --json headRefOid --jq .headRefOid) || CI_HEAD=""
        CI_HEAD=${CI_HEAD%$_CR}
    fi
    # A rerun between the all-checks and required-checks responses can change a result on the same SHA.
    if [ "$CI_OK" = true ] && [ "$CI_HEAD" = "$PR_HEAD_SHA" ] && jq -se '(.[1] - .[0]) | length == 0' "$CI_DIR/checks.json" "$CI_DIR/checks-required.json" >/dev/null; then
        # A required failure blocks merge. Projects without required checks use the full set.
        CI_GATE=$(jq -bsr 'if (.[1] | length) > 0 then .[1] else .[0] end | if any(.[]; .bucket == "fail") then "BLOCK" else "PASS" end' "$CI_DIR/checks.json" "$CI_DIR/checks-required.json")
        CI_STATUS=$(jq -br 'if length == 0 then "no checks reported" elif all(.[]; .bucket == "pass") then "passing (\(length)/\(length))" else [group_by(.bucket)[] | ({"fail":"failing","pending":"pending","cancel":"cancelled","skipping":"skipped","pass":"passing"}[.[0].bucket]) + " — " + (map(.name | gsub("[[:cntrl:]]"; " ")) | join(", "))] | join(" · ") end' "$CI_DIR/checks.json")
    else
        CI_OK=false
        # A stale or partial pass must never be credited by the QA reviewer.
        for _CHECK_SET in checks checks-required; do
            python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CI_DIR/$_CHECK_SET.json" null || { _WRITE_RC=$?; echo "! BLOCKED — cannot invalidate $_CHECK_SET.json"; }
        done
        if [ -n "$CI_HEAD" ] && [ "$CI_HEAD" != "$PR_HEAD_SHA" ]; then CI_STATUS="unavailable (PR head changed)"; fi
    fi
else
    CI_STATUS="unavailable (check snapshot unavailable)"
fi
if [ "$_WRITE_RC" -ne 0 ]; then
    # A failed publication must replace even a complete earlier PASS with a same-head block.
    CI_GATE=BLOCK
    if [ "$HELD_GATE" != BLOCK ] || [ -z "$HELD_OBSERVED" ]; then
        HELD_GATE=BLOCK
        HELD_STATUS="$CI_STATUS · observation not written"
        HELD_HEAD=$PR_HEAD_SHA
        HELD_OBSERVED=$CI_DIR
    fi
    HELD_NOTE="$HELD_NOTE · observation not written"
fi
if [ "$CI_OK" = true ]; then
    printf 'CI_GATE=%s\nCI_STATUS=%s\nCI_HEAD=%s\nCI_OBSERVED=%s\n' "$CI_GATE" "$CI_STATUS" "$CI_HEAD" "$CI_DIR" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CI_GATE_FILE" - || { _WRITE_RC=$?; CI_STATUS="$CI_STATUS · gate record not written"; }
else
    # unwritable record may also have lost an earlier failure: an unavailable observation then blocks
    printf 'CI_GATE=%s\nCI_STATUS=%s\nCI_HEAD=%s\nCI_OBSERVED=%s\n' "$HELD_GATE" "$HELD_STATUS" "$HELD_HEAD" "$HELD_OBSERVED" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$CI_GATE_FILE" - || { _WRITE_RC=$?; CI_GATE=BLOCK; HELD_NOTE="$HELD_NOTE · gate record not written"; }
    CI_STATUS="$CI_STATUS$HELD_NOTE"
fi
printf 'CI_STATUS=%s\nCI_GATE=%s\n' "$CI_STATUS" "$CI_GATE"
[ "$_WRITE_RC" -eq 0 ] || exit "$_WRITE_RC"
```

### Run record

Run this block after a successful observation. A failed gate-file write stops the observation and leaves the checkpoint alone. The `ci-gate` decision mirrors the gate file's observation, gate, status and head. The `ci-initial-grant` decision records the grant sentinel's state. Step 0 precedes the run-record allocation, so the mirror skips there and a compaction before Step 2 restarts at Step 0. Step 5 records the final observation.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
IFS= read -r CI_DIR < "${TMPDIR:-/tmp}/oss-review-ci-dir-${CSID}" 2>/dev/null || CI_DIR=""
IFS= read -r CI_GRANT < "${TMPDIR:-/tmp}/oss-review-ci-initial-${CSID}" 2>/dev/null || CI_GRANT=""
CI_GATE=""; CI_STATUS=""; CI_HEAD=""; CI_OBSERVED=""
[ -f "${TMPDIR:-/tmp}/oss-review-ci-gate-${CSID}" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in CI_GATE) CI_GATE=$_SV ;; CI_STATUS) CI_STATUS=$_SV ;; CI_HEAD) CI_HEAD=$_SV ;; CI_OBSERVED) CI_OBSERVED=$_SV ;; esac; done < "${TMPDIR:-/tmp}/oss-review-ci-gate-${CSID}"
[ -n "$CI_GATE" ] || { echo "ci record skipped: no gate record (direct report or no PR observation)"; exit 0; }
# the label comes from the observation that wrote the gate file, never from the current CI-dir sentinel
case "$CI_OBSERVED" in */ci-final) CI_OBSERVATION=final ;; *) CI_OBSERVATION=initial ;; esac
[ -n "$RUN_DIR" ] || { echo "ci record skipped: no run dir yet (the Step 0 observation precedes Step 2's run-record init)"; exit 0; }
jq -bcn --arg observation "$CI_OBSERVATION" --arg gate "$CI_GATE" --arg status "$CI_STATUS" --arg head "$CI_HEAD" '{observation: $observation, gate: $gate, status: ($status | .[0:500]), head: $head}' |
    python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$RUN_DIR" --decision ci-gate --step ci-status --value-stdin || { echo "! BLOCKED — run record refused the write (reason above); the oss-review-ci-gate sentinel stays the live state; a resume check stops on it"; exit 1; }  # timeout: 5000
[ -z "$CI_GRANT" ] || jq -bcn --arg grant "$CI_GRANT" '$grant' | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$RUN_DIR" --decision ci-initial-grant --step ci-status --value-stdin || { echo "! BLOCKED — run record refused the write (reason above); the oss-review-ci-initial sentinel stays the live state; a resume check stops on it"; exit 1; }  # timeout: 5000
```

**Resume — run record.** After a compaction, spawn failure or restart at Step 5, run this block before re-reading CI text or re-observing; never infer the gate from report text, branch names, fences or conversation. Pass → it prints the `ci-gate` decision (`observation`, `gate`, `status`, or `null`): `final` is the Step 5 observation, bind it as `CI_STATUS` / `CI_GATE`; `initial` or `null` → run the observation. Fail → stop with the named reason (`run-record-missing`, `run-record-unreadable`, `run-record-version-unsupported`, `run-record-wrong-skill`, `run-record-stale-head`) and offer a fresh start, never guess. The recorded gate counts only for the head it observed: a `ci-gate` value whose `head` is not the frozen PR head prints `null`, so CI is observed again.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "! BLOCKED — run-record-missing: no run directory recorded for this session; start a fresh /oss:review run"; exit 1; }
PR_HEAD_SHA=$(jq -ber '.headRefOid | select(test("^([0-9a-f]{40}|[0-9a-f]{64})$"))' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — snapshot head unavailable; the run record cannot be bound to a head"; exit 1; }
python -I "$PLUGIN_ROOT/bin/run_record.py" check --run-dir "$RUN_DIR" --skill review --head "$PR_HEAD_SHA" || { echo "! BLOCKED — run record unusable (reason above); offer a fresh start, never guess state"; exit 1; }
_RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$RUN_DIR") || { echo "! BLOCKED — run record unreadable after its check (reason above); offer a fresh start, never guess state"; exit 1; }  # timeout: 5000
printf '%s\n' "$_RECORD" | jq -bS --arg s decisions '.[$s]' | jq -bc --arg head "$PR_HEAD_SHA" '(.["ci-gate"].value // null | select(.head == $head)) // null'  # timeout: 5000
```
