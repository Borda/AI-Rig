<!-- Consumer: plugins/cc_oss/skills/review/SKILL.md (Step 8); fragment executed inline. -->

## Step 8: Contributor reply as one GitHub review (only when --reply)

Draft → payload with inline comments → one approval → post. The Part 2 table is the draft format only, never posted: each row becomes a GitHub inline comment on its diff line, or a list item in the review body when GitHub cannot place it.

After a detached review, enter this step from the invoking checkout after writing the delivery contract in Step 7. A direct reply from a saved report enters here without the worktree exit checkpoint.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _OSS_SHARED < "${TMPDIR:-/tmp}/review-oss-shared-${CSID}" 2>/dev/null || _OSS_SHARED=""  # reload (Check 41)
cat "$_OSS_SHARED/shepherd-reply-protocol.md"  # timeout: 5000
```

`shepherd-reply-protocol.md` (loaded above) — apply invocation pattern and terminal summary format.

**Resume — run record.** After a compaction, spawn failure or restart in Step 8, run this block first. No run dir → reuse the frozen path from the sentinel if present and check its saved-report watch directory as described in **Reply attempt output**. Pass → reuse `reply.out` as the frozen handoff path. With a run record, use `agent_watch.py` and the return recorder in `modes/agent-launch.md` for the latest `shepherd-reply` attempt's exact watch batch, including a watch registered before its spawn reached the run record. A recorded attempt missing its watch blocks recovery. A `done` return goes to the Part 2 gate. An in-flight attempt remains open and is never re-spawned. On resume, re-spawn an unfinished role only once after its current attempt is `timed_out`, using the next attempt number and its own output. An attempt above 1 is that one re-spawn, also when it delivered nothing: never start another. If neither a watch row nor a spawn exists, continue to the first spawn. Fail → stop with the named reason and offer a fresh start.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
IFS= read -r _FROZEN_OUT < "${TMPDIR:-/tmp}/oss-review-reply-out-${CSID}" 2>/dev/null || _FROZEN_OUT=""
printf 'FROZEN_REPLY_PATH=%s\n' "${_FROZEN_OUT%$_CR}"
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
[ -n "$RUN_DIR" ] || { echo "no run record: this reply reuses a saved report, no run dir allocated"; exit 0; }
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
[ -n "$SNAP_DIR" ] && _HEAD=$(jq -ber '.headRefOid' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — frozen PR head unavailable; run record cannot be checked"; exit 1; }
python -I "$PLUGIN_ROOT/bin/run_record.py" check --run-dir "$RUN_DIR" --skill review --head "$_HEAD" || { echo "! BLOCKED — run record unusable (reason above); offer a fresh start, never guess state"; exit 1; }
_RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$RUN_DIR") || { echo "! BLOCKED — run record unreadable after its check (reason above); offer a fresh start, never guess state"; exit 1; }  # timeout: 5000
printf '%s\n' "$_RECORD" | jq -bc '.roles_spawned | map(select(.role == "shepherd-reply"))'
printf '%s\n' "$_RECORD" | jq -bc '.roles_returned | map(select(.role == "shepherd-reply"))'
printf '%s\n' "$_RECORD" | jq -bc '{reply: (.decisions.reply.value // null)}'  # timeout: 5000
```

Spawn with:

- Report path: `REVIEW_FILE` from the flags sentinel (`"${TMPDIR:-/tmp}/oss-review-flags-${CSID}"`, read as `KEY=value` lines, never sourced) when set — the direct-report fast path and Step 0's existing-report redirect both store it there; unset → the review output file from Step 5
- PR number and contributor handle: from Step 1 `gh pr view` output
- Draft notes, appended to the shared prompt: `"Omit the Part 1 closing sentence (c). Part 2 rows are posted as separate GitHub inline comments; every finding with a known file gets its own row. File = repo-relative path only, Line = one new-side line or one range such as 42-45, or a single dash (-) when the report names no line, never an invented one, Comment = text that stands alone at that line, any pipe written as \|. The file holds only the two parts, one table, nothing after it: no title, no Confidence block. Append notes for the maintainer to your return line as | notes: <text>."`
- Output path: `<REPLY_ATTEMPT_OUT>` from **Reply attempt output** below. Substitute this literal for `<OUTPUT_PATH>` in the shared shepherd prompt and use it in the watch row.

Step 0 clears the previous invocation's reply sentinel. On fresh entry to Step 8, run the freeze block before the first spawn. Freeze `REPLY_OUT` in a new directory under `.temp` with the PR number and UTC date in its basename. Use the frozen path for every attempt in this invocation. The Part 2 gate publishes to `.temp/output-reply-<PR#>-<UTC date>.md`. On resume, a recorded `reply.out` takes precedence. If the record says `reply: null` and `FROZEN_REPLY_PATH` is present, run only the mirror block before spawning. In saved-report mode, a present `FROZEN_REPLY_PATH` needs no mirror. Freeze a path on resume only if neither source has one.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
IFS= read -r PR_NUM < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || PR_NUM=""
PR_NUM=${PR_NUM%$_CR}
[ -f "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in REVIEW_FILE) REVIEW_FILE=$_SV ;; esac; done < "${TMPDIR:-/tmp}/oss-review-flags-${CSID}"
# Direct-report mode stores a report path in the PR tag; derive its PR number from the report instead.
[[ "$PR_NUM" =~ ^[0-9]+$ ]] || PR_NUM=$(python -I "$PLUGIN_ROOT/bin/extract_review_pr.py" "$REVIEW_FILE")  # timeout: 5000
[[ "$PR_NUM" =~ ^[0-9]+$ ]] || { echo "! BLOCKED — reply PR number unavailable"; exit 1; }
_REPLY_ROOT=$PWD
if [ -s "${TMPDIR:-/tmp}/oss-review-wt-${CSID}" ]; then
    IFS= read -r _REPLY_ROOT < "${TMPDIR:-/tmp}/oss-review-orig-root-${CSID}" && [ -n "$_REPLY_ROOT" ] || exit 1
fi
mkdir -p "$_REPLY_ROOT/.temp" || exit $?
REPLY_DATE=$(date -u +%Y-%m-%d) || exit $?
REPLY_DIR=$(mktemp -d "$_REPLY_ROOT/.temp/reply-run-XXXXXX") || exit $?
REPLY_OUT="$REPLY_DIR/output-reply-${PR_NUM}-${REPLY_DATE}.md"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-reply-out-${CSID}" -- "$REPLY_OUT" || exit $?
```

Mirror the frozen path into the run record (`bin/run_record.py`) beside that sentinel, never instead of it; run this block before the shepherd spawn. A reply that reuses a saved report has no run dir and records nothing.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
IFS= read -r _FROZEN_OUT < "${TMPDIR:-/tmp}/oss-review-reply-out-${CSID}" 2>/dev/null || _FROZEN_OUT=""
_FROZEN_OUT=${_FROZEN_OUT%$_CR}
[ -n "$_FROZEN_OUT" ] || { echo "! BLOCKED — reply output path not frozen; run the freeze block first"; exit 1; }
[ -n "$RUN_DIR" ] || { echo "no run record: this reply reuses a saved report, no run dir allocated"; exit 0; }
jq -bcn --arg out "$_FROZEN_OUT" '{out: $out}' | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$RUN_DIR" --decision reply --step reply --value-stdin || { echo "! BLOCKED — run record refused the write (reason above); the oss-review-reply-out sentinel stays the live state; a resume check stops on it"; exit 1; }  # timeout: 5000
```

**Part 2 compliance gate.** After the current reply watch settles `done`, verify and promote its output. For a true LGTM where no finding names a file, set `REPLY_NEEDS_PART2=false`. For a saved-report reply, pass `ROLE_ATTEMPT` from the latest reply watch. The gate checks that attempt and its exact output path against the invocation's watch.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
IFS= read -r RUN_DIR < "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" 2>/dev/null || RUN_DIR=""
if [ -n "$RUN_DIR" ]; then
    IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
    [ -n "$SNAP_DIR" ] && _HEAD=$(jq -ber '.headRefOid' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — frozen PR head unavailable; run record cannot be checked"; exit 1; }
    python -I "$PLUGIN_ROOT/bin/run_record.py" check --run-dir "$RUN_DIR" --skill review --head "$_HEAD" || exit $?
    _RECORD=$(python -I "$PLUGIN_ROOT/bin/run_record.py" read --run-dir "$RUN_DIR") || exit $?  # timeout: 5000
    REPLY_OUT=$(jq -ber '.decisions.reply.value.out | select(type == "string" and length > 0)' <<< "$_RECORD") ||
        { echo "! BLOCKED — reply output path missing from the run record"; exit 1; }
    ROLE_ATTEMPT=$(jq -ber '.roles_spawned[] | select(.role == "shepherd-reply") | .attempt' <<< "$_RECORD") || exit $?
    jq -be --argjson attempt "$ROLE_ATTEMPT" 'any(.roles_returned[]; .role == "shepherd-reply" and .attempt == $attempt and .status == "done")' <<< "$_RECORD" >/dev/null ||
        { echo "! BLOCKED — current shepherd attempt has not returned its output"; exit 1; }
else
    IFS= read -r REPLY_OUT < "${TMPDIR:-/tmp}/oss-review-reply-out-${CSID}" 2>/dev/null || REPLY_OUT=""  # timeout: 5000
    REPLY_OUT=${REPLY_OUT%$_CR}
fi
[ -n "$REPLY_OUT" ] || { echo "! BLOCKED — shepherd handoff path missing"; exit 1; }
if [ -z "$RUN_DIR" ]; then
    _WATCH=$(python -I "$PLUGIN_ROOT/bin/agent_watch.py" --state-dir "$REPLY_OUT.watch") ||
        { printf '! BLOCKED — saved-report reply watch unavailable: %s\n' "$_WATCH"; exit 1; }  # timeout: 5000
    # The watcher omits blank batches, which can hide a newer attempt.
    for _WATCH_FILE in "$REPLY_OUT.watch"/agent-watch-*.tsv; do
        grep -q '[^[:space:]]' "$_WATCH_FILE" || { echo "! BLOCKED — saved-report reply watch batch has no row"; exit 1; }
    done
    _WATCHED_REPLY_OUT=$(jq -ber --arg attempt "${ROLE_ATTEMPT:-}" '
        [.agents[] | .attempt = (if .batch == "reply" then 1 else
            (.batch | capture("^reply-attempt-(?<n>[1-9][0-9]*)$") // error("invalid reply watch batch") | .n | tonumber) end)]
        | group_by(.attempt) | last | select(length == 1) | .[0]
        | select(.name == "shepherd-reply" and .status == "done" and (.attempt | tostring) == $attempt)
        | .deliverable | select(type == "string" and length > 0)' <<< "$_WATCH") || { echo "! BLOCKED — expected the current done shepherd attempt from the saved-report watch"; exit 1; }
fi
REPLY_ATTEMPT_OUT=$(python -I "$PLUGIN_ROOT/bin/run_record.py" role-output path --canonical "$REPLY_OUT" --attempt "${ROLE_ATTEMPT:-}") || exit $?
[ -n "$RUN_DIR" ] || [ "$_WATCHED_REPLY_OUT" = "$REPLY_ATTEMPT_OUT" ] ||
    { echo "! BLOCKED — saved-report watch path does not match the current shepherd attempt"; exit 1; }
[ -s "$REPLY_ATTEMPT_OUT" ] && [ ! -L "$REPLY_ATTEMPT_OUT" ] || { echo "! BLOCKED — shepherd reply missing at current attempt path"; exit 1; }
if [ "${REPLY_NEEDS_PART2:-true}" != false ] && ! grep -qiE '^ *\|?[ *]*Importance[ *]*\|[ *]*Confidence[ *]*\|[ *]*File[ *]*\|[ *]*Line' "$REPLY_ATTEMPT_OUT"; then
    echo "PART2_PRESENT=false"
    exit 0
fi
# Promotion writes the supplied handoff path and uses the normal Bash permission flow.
python -I "$PLUGIN_ROOT/bin/run_record.py" role-output promote --canonical "$REPLY_OUT" --attempt "$ROLE_ATTEMPT" || exit $?
REPLY_FINAL=$REPLY_OUT
_REPLY_DIR=${REPLY_OUT%/*}
case "$_REPLY_DIR" in
    */.temp/reply-run-*)
        REPLY_FINAL="${_REPLY_DIR%/*}/${REPLY_OUT##*/}"
        [ ! -L "$REPLY_FINAL" ] && [ ! -d "$REPLY_FINAL" ] || { echo "! BLOCKED — reply destination must be a regular file path"; exit 1; }
        python -I -c 'from pathlib import Path; import sys; Path(sys.argv[1]).replace(sys.argv[2])' "$REPLY_OUT" "$REPLY_FINAL" || exit $?
        ;;
esac
printf 'REPLY_FINAL=%s\n' "$REPLY_FINAL"
echo "PART2_PRESENT=true"
```

After `PART2_PRESENT=true`, use the printed `REPLY_FINAL` as the reply path in the terminal summary. Print the `notes` of the shepherd's return line there too: they appear nowhere else.

`PART2_PRESENT=false` with `ROLE_ATTEMPT` 1 → re-spawn `oss:shepherd` once with the same inputs, a fresh `<REPLY_ATTEMPT_OUT>` and the instruction `"Part 2 table is MANDATORY — every finding from the report with a known file must be its own row in the | Importance | Confidence | File | Line | Comment | table; do not fold such findings into Part 1 prose."` Check the new watch and attempt output. If still absent, or `ROLE_ATTEMPT` was already above 1, surface `⚠ Part 2 table missing — findings remain in prose` and the unpromoted attempt path in the terminal summary.

**Review payload.** After `PART2_PRESENT=true`, build the review from the promoted draft. `bin/build_review_payload.py` checks every location against the live diff, because GitHub rejects the whole review when one comment points outside it. The diff is fetched before the head, so a push in between turns inline comments off instead of misplacing them. After the Part 2 re-spawn also failed → skip this section, nothing is posted.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# timeout: 60000
_CR=$'\r'
IFS= read -r REPLY_OUT < "${TMPDIR:-/tmp}/oss-review-reply-out-${CSID}" 2>/dev/null || REPLY_OUT=""
REPLY_OUT=${REPLY_OUT%$_CR}
REPLY_NAME=${REPLY_OUT##*/}
_REPLY_LAYOUT='^output-reply-([0-9]+)-[0-9-]+\.md$'
[[ "$REPLY_NAME" =~ $_REPLY_LAYOUT ]] || { echo "! BLOCKED — frozen reply path missing or not a reply draft"; exit 1; }
# prefix strip, not BASH_REMATCH: zsh never sets it
PR_NUM=${REPLY_NAME#output-reply-}
PR_NUM=${PR_NUM%%-*}
[ -s ".temp/$REPLY_NAME" ] || { echo "! BLOCKED — promoted reply missing at .temp/$REPLY_NAME; run from the invoking checkout"; exit 1; }
# every run of the day publishes to this name: build only what this run's shepherd wrote
_OWN_DRAFT=false
for _ATTEMPT in "${REPLY_OUT%/*}"/attempt-*--"$REPLY_NAME"; do cmp -s "$_ATTEMPT" ".temp/$REPLY_NAME" && _OWN_DRAFT=true; done
[ "$_OWN_DRAFT" = true ] || { echo "! BLOCKED — .temp/$REPLY_NAME is not the draft of this run; nothing is posted"; exit 1; }
REVIEW_FILE=""
[ -f "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in REVIEW_FILE) REVIEW_FILE=${_SV%$_CR} ;; esac; done < "${TMPDIR:-/tmp}/oss-review-flags-${CSID}"
if [ -z "$REVIEW_FILE" ]; then
    IFS= read -r REPORT_DIR < "${TMPDIR:-/tmp}/oss-review-report-dir-${CSID}" 2>/dev/null || REPORT_DIR=""
    REVIEW_FILE="${REPORT_DIR%$_CR}/review-report.md"
fi
PAYLOAD=".temp/${REPLY_NAME%.md}.review.json"
PR_DIFF="${REPLY_OUT%/*}/pr.diff"
gh pr diff "$PR_NUM" > "$PR_DIFF" || { echo "⚠ PR diff unavailable — findings go into the review body"; : > "$PR_DIFF"; }
PR_META=$(gh pr view "$PR_NUM" --json headRefOid,url) || { echo "! BLOCKED — PR head unavailable; the draft stays at .temp/$REPLY_NAME"; exit 1; }
HEAD_SHA=$(jq -ber '.headRefOid' <<< "$PR_META") || exit 1
python -I "$PLUGIN_ROOT/bin/build_review_payload.py" --reply ".temp/$REPLY_NAME" --diff "$PR_DIFF" --head "$HEAD_SHA" --report "$REVIEW_FILE" --out "$PAYLOAD" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-reply-draft-${CSID}" -- ".temp/$REPLY_NAME" || exit $?
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/_shared/reply-review-posting.md" || exit $?
jq -br '.url' <<< "$PR_META"
printf 'PAYLOAD=%s\n' "$PAYLOAD"
cat "$PAYLOAD"
```

`! BLOCKED — review payload not built: <reason>` → the draft would lose findings, nothing is posted. Re-spawn as for `PART2_PRESENT=false`, adding the reason, unless `ROLE_ATTEMPT` is above 1, so that one re-spawn already ran; then stop with the reason and the draft path in the terminal summary.

`PAYLOAD=<path>` printed → follow the posting rules printed above it: one approval, one post, recovery of a refused post.

> loads: reply-review-posting.md

When the user also wants replies to existing threads or thread resolutions posted, collect all of them (all threads, all PRs of the request) into one `gh api graphql -f query='mutation { … }'` command, split into the fewest commands only when a batch passes the 1,500-character cap, and stack its `gh-api` question beside the review's (`public-github.md` §One approval per request); never a question per thread or PR.

End with `## Confidence` block per CLAUDE.md. Always last thing, regardless of `--reply`.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/write_skill_contract.py" --clear || exit $?  # keep review snapshots and known foreign checkpoints, fail closed on unreadable or invalid stamps (compaction-contract.md §Lifecycle)  # timeout: 5000
```

**Reply attempt output.** Before each spawn, pass `ROLE_CANONICAL` as the frozen handoff path and `ROLE_ATTEMPT` as the next dispatch number (1 for the first spawn). Substitute the printed path for `<REPLY_ATTEMPT_OUT>` and copy the printed watch row into the reply watch for that attempt. On a saved-report reply, keep `agent-watch-reply.tsv` and any `agent-watch-reply-attempt-<N>.tsv` beside the frozen handoff in its own `<REPLY_OUT>.watch` directory. Run `agent_watch.py --state-dir` there on wake-up. Use the highest dispatch attempt number, including when that row is pending or timed out. A notification from an earlier attempt leaves the current watch open.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
REPLY_ATTEMPT_OUT=$(python -I "$PLUGIN_ROOT/bin/run_record.py" role-output path --canonical "${ROLE_CANONICAL:?}" --attempt "${ROLE_ATTEMPT:?}") || exit $?
[ ! -e "$REPLY_ATTEMPT_OUT" ] && [ ! -L "$REPLY_ATTEMPT_OUT" ] || { echo "! BLOCKED — recover the existing shepherd attempt"; exit 1; }
printf 'REPLY_ATTEMPT_OUT=%s\n' "$REPLY_ATTEMPT_OUT"
printf 'WATCH_ROW=shepherd-reply\t%s\t1800\n' "$REPLY_ATTEMPT_OUT"
```
