<!-- file: preflight.md — consumers: SKILL.md -->

<!-- fragment — execute inline at the matching workflow step -->

<!-- consumer: /oss:resolve -->

## Step 1: Pre-flight

- Capture caller branch first — Step 11 restore needs it even when Step 4 (`gh pr checkout`) skipped or fails mid-checkout. Init here so Step 11 restore path always defined.
- Preflight in `bin/resolve_preflight.py` — checks codex availability, `gh` binary + auth, syncs remote. Caches positive results under `.temp/state/preflight/` (4 h TTL).
- Writes `CODEX_AVAILABLE` and `GH_OK` to `${TMPDIR:-/tmp}/resolve-preflight-*-<CSID>`; status to stderr; exits non-zero only on hard failure (`gh` missing/unauthenticated, `git fetch` failure) — `gh` missing/unauthenticated aborts whole block below, flag parsing never runs.
- Codemap auto-detects here too (auto-on if installed; `--no-codemap` off; `--codemap` strict — stop if missing); merged into this same call since nothing between agent resolution, preflight, and codemap detection depends on a decision made in between.

```bash
# timeout: 210000
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# loads: oss-shared-resolver.md
# loads: review-section-taxonomy.md
# loads: compaction-contract.md
_OSS_SHARED=$(python -I "$PLUGIN_ROOT/bin/resolve_shared_path.py" oss skills/_shared 2>/dev/null);  # timeout: 5000
_OSS_RESOLVE=$(python -I "$PLUGIN_ROOT/bin/resolve_shared_path.py" oss skills/resolve 2>/dev/null);  # timeout: 5000
[ -z "$_OSS_RESOLVE" ] && _OSS_RESOLVE="plugins/cc_oss/skills/resolve"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-oss-shared-${CSID}" -- "$_OSS_SHARED" || exit $?;  # cross-block (Check 43)
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-oss-resolve-${CSID}" -- "$_OSS_RESOLVE" || exit $?
cat "$_OSS_SHARED/agent-resolution.md"  # timeout: 5000

SAVED_BRANCH=$(git branch --show-current 2>/dev/null || echo "")
printf '%s\n' "$SAVED_BRANCH" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-saved-branch-${CSID}" - || exit $?
SAVED_SHA=$(git rev-parse HEAD 2>/dev/null || echo "")
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-saved-sha-${CSID}" -- "$SAVED_SHA" || exit $?
[ -n "$SAVED_BRANCH" ] || echo "⚠ Caller has detached HEAD at $SAVED_SHA — saved for recovery; Step 11 will report it instead of switching to an unnamed branch"
python -I "$PLUGIN_ROOT/bin/resolve_preflight.py"  # timeout: 90000
_PREFLIGHT_RC=$?
[ "$_PREFLIGHT_RC" -ne 0 ] && { echo "! BLOCKED — resolve_preflight.py failed (gh missing/unauthenticated or git fetch failure); cannot proceed"; exit 1; }
IFS= read -r CODEX_AVAILABLE < "${TMPDIR:-/tmp}/resolve-preflight-CODEX_AVAILABLE-${CSID}" 2>/dev/null || CODEX_AVAILABLE="false"
IFS= read -r GH_OK < "${TMPDIR:-/tmp}/resolve-preflight-GH_OK-${CSID}" 2>/dev/null || GH_OK="true"
# --worktree/--keep: worktree off HEAD pre-Step4 checkout (worktree-isolation.md §resolve)
# shared flag/--keep parser (C5; also analyse/review SKILL.md); --keep-state: no eval, writes resolve-{worktree,clean-args,keep-items}-${CSID} (compaction-contract.md §keep: semantics), owner-safe clear of a crashed run's stale contract (§Lifecycle)
python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py" --flags worktree --keep-state resolve -- "$ARGUMENTS" >/dev/null;  # timeout: 5000
IFS= read -r WT_ENABLED < "${TMPDIR:-/tmp}/resolve-worktree-${CSID}" 2>/dev/null || WT_ENABLED=false
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-resolve-worktree-${CSID}" -- "$WT_ENABLED" || exit $?

# codemap: auto-on if installed; --no-codemap off; --codemap strict (stop if missing)
# loads: detect_codemap.py — consumers: resolve/SKILL.md, review/SKILL.md
_DETECT_CODEMAP="$PLUGIN_ROOT/bin/detect_codemap.py"
# codemap flags parsed inside the script, before parse-resolve-args: one argv slot, shlex-tokenised
python -I "$_DETECT_CODEMAP" --prefix resolve --arguments "$ARGUMENTS" 2>&1;  # timeout: 60000
[ $? -ne 0 ] && { echo "! BLOCKED — codemap strict mode requested but codemap not installed or index missing"; exit 1; }
IFS= read -r CODEMAP_ENABLED < "${TMPDIR:-/tmp}/resolve-codemap-enabled-${CSID}" 2>/dev/null || CODEMAP_ENABLED="false"
IFS= read -r CODEMAP_CURRENCY < "${TMPDIR:-/tmp}/resolve-codemap-currency-${CSID}" 2>/dev/null || CODEMAP_CURRENCY="off"
IFS= read -r CODEMAP_FORCE_OFF < "${TMPDIR:-/tmp}/resolve-codemap-forced-off-${CSID}" 2>/dev/null || CODEMAP_FORCE_OFF="false"
[ "$CODEMAP_FORCE_OFF" = "false" ] && python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_SHARED/codemap-gates.md"  # timeout: 5000
```

**Codemap gates** — when `CODEMAP_FORCE_OFF=false`, follow `codemap-gates.md` loaded above, including preparation, explicit preferences, required-mode failure and optional fallback rules. Skip both gates when `CODEMAP_FORCE_OFF=true` (`--no-codemap`); never model-invoke the user-slash-only scan skill.

Codex missing: set `CODEX_AVAILABLE=false` — Steps 3–7 work without it. Step 8 degradation:

- Simple, single-file items → `foundry:sw-engineer`
- Complex/multi-file → skip with: `⚠ bridge@borda-ai-rig is absent, stale or disabled — skipping item #<id>. Install or enable the bridge and reload plugins.`

### Review-handoff auto-detect (when $ARGUMENTS is empty)

<!-- loads: handoff-detect.md -->

Load and execute only when `$ARGUMENTS` is empty; any other run skips it.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _OSS_RESOLVE < "${TMPDIR:-/tmp}/resolve-oss-resolve-${CSID}" 2>/dev/null || _OSS_RESOLVE=""  # reload (Check 43)
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_RESOLVE/modes/handoff-detect.md"  # timeout: 5000
```

Execute its blocks (loaded above).

Parse $ARGUMENTS:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
[ -n "$CLAUDE_PLUGIN_ROOT" ] || { echo "Error: CLAUDE_PLUGIN_ROOT is unset — verify oss plugin installation and that skill is invoked via Claude Code plugin system"; exit 1; }  # timeout: 5000
[ -f "${CLAUDE_PLUGIN_ROOT}/bin/parse-resolve-args.py" ] || { echo "Error: parse-resolve-args.py not found — verify oss plugin installation"; exit 1; }  # timeout: 5000
# parse-resolve-args.py anchors on "<PR#> [report]" alone — ANY surviving flag token routes to
# comment-dispatch and drops PR_NUMBER. Every supported flag must be stripped here, not just codemap/keep.
# --keep-state also writes resolve-no-challenge-${CSID}, read by Step 8 Phase 1, and resolve-sandbox-${CSID}, read by the Step 3d PR-code decision; no stale contract yet (first write: Step 3d), so the second clear is a no-op
python -I "${CLAUDE_PLUGIN_ROOT}/bin/parse-skill-flags.py" --flags no-codemap,codemap,worktree,no-challenge,sandbox --value-flags agent --preserve-whitespace --keep-state resolve -- "$ARGUMENTS" >/dev/null || exit 1  # timeout: 5000
ARGUMENTS=""
IFS= read -r -d '' ARGUMENTS < "${TMPDIR:-/tmp}/resolve-clean-args-${CSID}" 2>/dev/null || :
_NL=$'\n'
ARGUMENTS=${ARGUMENTS%$_NL}
IFS= read -r VALUE_AGENT < "${TMPDIR:-/tmp}/resolve-agent-${CSID}" 2>/dev/null || VALUE_AGENT=""
case "${VALUE_AGENT:-}" in
    '') ;;
    *:*) ;;
    *) VALUE_AGENT="foundry:$VALUE_AGENT" ;;
esac
# a leftover --token would route "42 --full" to comment dispatch (bridge:implement then gets that text as a review comment): strip it when the rest is a PR/report request; bare comment text keeps its dashes
_REST=$(printf '%s' "$ARGUMENTS" | sed -E 's/(^|[[:space:]])--[A-Za-z][A-Za-z-]*//g; s/^[[:space:]]+//; s/[[:space:]]+$//')  # timeout: 3000
if [ "$_REST" != "$ARGUMENTS" ] && [ -n "$_REST" ] && ! python -I "${CLAUDE_PLUGIN_ROOT}/bin/parse-resolve-args.py" "$_REST" | grep -qx 'MODE=comment-dispatch'; then
    echo "UNKNOWN_FLAGS=$(printf '%s\n' "$ARGUMENTS" | tr -s '[:space:]' '\n' | grep -E '^--[A-Za-z][A-Za-z-]*$' | tr '\n' ' ')"
    ARGUMENTS="$_REST"
fi
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-agent-override-${CSID}" -- "${VALUE_AGENT:-}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-post-pr-action-${CSID}" skip || exit $?;  # Step 3d push question overwrites; a run that never reaches it must not inherit last run's `open`
# `unset`, not `skip`/`push`: a run that never records a Step 3d push answer must neither push nor inherit last run's `push` — Step 10 asks instead
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-push-auth-${CSID}" unset || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-push-status-${CSID}" none || exit $?;  # Step 10 overwrites with what happened; `none` = Step 10 never ran (no PR#, skip-all)
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-pr-html-url-${CSID}" || exit $?;  # a run that skips checkout must not name a previous PR
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-pr-head-${CSID}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-local-head-${CSID}" || exit $?
# same reason: a run that never reaches Step 3d (zero pending with no closed items, bulk skip-all) must not inherit last run's `stage`/`grouped`.
# `unset`, not `each`: Step 8's merge fence aborts on it, so a skipped Step 3d block fails loud instead of landing per-item commits
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-commit-mode-${CSID}" unset || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-group-strategy-${CSID}" domain || exit $?
# Step 3d overwrites; `auto` (not `unset`) because a skipped Step 3d means no Phase 2 dispatch either — nothing to widen or serialize
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-dispatch-mode-${CSID}" auto || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" || exit $?;  # empty, not rm (danger filter): report mode skips Step 3b; a stale dir from the previous PR would feed its items into this run
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-intake-degraded-${CSID}" || exit $?;  # gap triage Proceed writes the accepted report path; empty = full intake, never inherited
# NUL-delimited data preserves multiline comments and quotes without evaluating parser output.
tmpenv=$(mktemp)  # timeout: 3000
trap 'python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --remove "$tmpenv"' EXIT INT TERM
python -I "${CLAUDE_PLUGIN_ROOT}/bin/parse-resolve-args.py" --null "$ARGUMENTS" >"$tmpenv" || exit 1;  # timeout: 5000
while IFS= read -r -d '' _K && IFS= read -r -d '' _V; do case "$_K" in PR_NUMBER) PR_NUMBER=$_V;; PR_URL) PR_URL=$_V;; MODE) MODE=$_V;; ARGUMENTS) ARGUMENTS=$_V;; *) echo "Error: parse-resolve-args.py emitted an unexpected key — refusing to load"; exit 1;; esac; done < "$tmpenv"
# sets: PR_NUMBER, PR_URL, MODE, ARGUMENTS ('#' stripped, comment-dispatch only)
# parser keeps a non-/pull/ GitHub URL as MODE=pr, empty PR_NUMBER (never comment dispatch); every PR step keys on PR_NUMBER
if [ "$MODE" = pr ] && [ -z "$PR_NUMBER" ]; then echo "! BLOCKED — not a pull-request URL: $PR_URL — /oss:resolve takes a PR number or a .../pull/N URL"; exit 1; fi
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-pr-number-${CSID}" -- "${PR_NUMBER:-n/a}" || exit $?;  # timeout: 3000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-parse-mode-${CSID}" -- "$MODE" || exit $?
# liveness sentinel for oss:review's Step 7 already-running check; write-only here, cleared at report/reject-gate stops below + Step 11/12 (review/SKILL.md)
# stale-tolerated like a crashed skill-contract.md, but no Step 0 rm: only overwritten when a later run reaches this line, so a stop before it
# (Step 3d skip-all, `! BLOCKED` sentinel-loss guard) suppresses oss:review's gate for that PR all session — accepted, not chased into every exit
# `report` value never numeric-matches a review's PR tag: a no-PR run must never suppress any review's gate
case "$PR_NUMBER" in ''|n/a|*[!0-9]*) _ACTIVE_TAG=report ;; *) _ACTIVE_TAG=$PR_NUMBER ;; esac
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-resolve-active-${CSID}" -- "$_ACTIVE_TAG" || exit $?;  # timeout: 3000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-base-ref-${CSID}" || exit $?;  # Step 4 or report mode must publish this run's base before Step 9
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-head-ref-${CSID}" || exit $?;  # empty = no PR branch; Step 9.0 would otherwise re-merge a prior PR's target into local work
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-remote-head-ref-${CSID}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-pr-ref-${CSID}" || exit $?;  # Step 4 or local report mode must publish this run's commit reference
# rest of Step 4's PR refs: report mode never publishes them, so a stale PR head would key its gap ledger and drift check
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-pr-head-oid-${CSID}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-remote-imports-${CSID}" || exit $?;  # Step 5 records the commits imported during this run
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-fork-remote-${CSID}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-is-cross-repo-${CSID}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-head-repo-owner-${CSID}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-head-repo-name-${CSID}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-local-sha-${CSID}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-change-scope-${CSID}" targeted || exit $?;  # Step 8 prelude overwrites; a run that skips Step 8 must not inherit last run's lint-only (it would skip QA)
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-run-dir-${CSID}" || exit $?;  # Step 9 mints this run's report dir; a stale one would let Step 11 overwrite the previous run's report
_STASH_BEFORE=$(git stash list --format=%H 2>/dev/null) || _STASH_BEFORE=unavailable; _NL=$'\n'
printf '%s' "${_STASH_BEFORE:+$_STASH_BEFORE$_NL}" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-stash-before-${CSID}" - || exit $?;  # Step 11 lists stashes that appeared during the run
```

**Run record at Step 1.** The resets above are the session sentinels' start values (`push-auth` `unset`, `commit-mode` `unset`, `group-strategy` `domain`, `dispatch-mode` `auto`, `push-status` `none`). No run record exists yet, so no `run_record.py set` runs here: `init` needs `$IMPL_DIR` and the PR head, which later steps produce, and `set` before `init` refuses with `run-record-missing`. A new record holds none of these decisions; one absent from it means the start value above. Each answer is recorded where it is given, beside its sentinel (Step 3d, `exec-approval.md`, Step 10, Phase 1); the sentinel stays the compatibility copy that hooks and prompt templates read.

<!-- branch: unsupported-flags — isolated; ≤1 call; fires only when unknown flags present -->

**Unsupported flag check** — the parse block above prints `UNKNOWN_FLAGS=<tokens>` when a PR/report request carried a `--<token>` outside `{--no-challenge, --agent, --codemap, --no-codemap, --worktree}`, and has already removed those tokens from `$ARGUMENTS` (the parser anchors on `<PR#> [report]` alone: a surviving token would reroute the run to comment dispatch and drop `PR_NUMBER`). Printed → invoke `AskUserQuestion` — (a) **Abort** (stop, re-invoke with correct flags) · (b) **Continue ignoring** (the tokens are already stripped; proceed). Bare comment text is never scanned: its dashes are text. Supported: `--no-challenge`, `--agent <name>`, `--codemap`, `--no-codemap`, `--worktree`, `--keep "<items>"`.

- `MODE="pr+report"` or `MODE="report"` → resolve the report source with the **Report source resolution** block below (executable, not prose), then branch on its printed `REPORT_STATUS`.
  - `MODE="report"` additionally: extract PR# from the report header if present; no PR# in header → execute the **Local branch safety guard** below before Step 8, then reject tracked local edits: `[ -z "$(git status --porcelain -uno)" ] || { echo "! BLOCKED — uncommitted edits: report mode without PR# commits on this branch as-is; commit or stash them first"; exit 1; }`
- `MODE="pr"` → continue Step 2; only when the reject gate printed `incomplete-review-report`, run **Report source resolution** first for its gap triage
- `MODE="comment-dispatch"` → execute the **Local branch safety guard** below before Step 12; then `export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"; IFS= read -r WT_ENABLED < "${TMPDIR:-/tmp}/oss-resolve-worktree-${CSID}" 2>/dev/null; [ "$WT_ENABLED" = "true" ] || WT_ENABLED=false; [ "$WT_ENABLED" = "true" ] && echo "⚠ --worktree has no effect in comment-dispatch mode"` → jump to Step 12

### Local branch safety guard

Execute only at the mode-specific point above: before Step 8 for a report without a PR#, or before Step 12 for comment dispatch. Both routes must refuse the default branch and an unknown default:

```bash
CURRENT=$(git branch --show-current)
DEFAULT=$(git symbolic-ref refs/remotes/origin/HEAD 2>/dev/null | sed 's|refs/remotes/origin/||')
[ -z "$DEFAULT" ] && DEFAULT=$(git remote show origin 2>/dev/null | grep 'HEAD branch' | awk '{print $NF}')
[ -z "$DEFAULT" ] && { printf "! BLOCKED — cannot determine default branch; refusing to proceed\n"; exit 1; }
if [ "$CURRENT" = "$DEFAULT" ]; then echo "! BLOCKED — on default branch '$CURRENT': local report/comment dispatch must use a feature branch"; exit 1; fi
```

### Reject-gate check (every mode — run the block even without a `PR_NUMBER`)

A rejection is lifted only when the report and its allocated directory identify the requested PR and the recorded full commit ID differs from the full current PR head. Before handing a versioned report to resolve, intake checks its findings against the merge rules. A failed check goes through gap triage with a critical gap.

`/oss:review`'s acceptance gate can reject a PR at the premise level — `Gate: REVIEW_V1_REJECT_<GROUND> @<sha>`, one of `GOAL`/`CONDUCT`/`SCOPE`/`LICENSE`/`DUPLICATE`/`REVERTED`/`SPAM`/`PHILOSOPHY` (see `/oss:review` `modes/acceptance-gate.md` Stage 1 for what each means). Premise problem, not fixable by `/oss:resolve` editing code — never start the fix pipeline on a PR still in that state, regardless of which of the 8 grounds fired. Legacy unprefixed reports still parse. Only complete `REVIEW_V1_PASS` or `REVIEW_V1_BLOCK` reports are actionable fix queues, plus an incomplete report the user accepts at **Gap triage** with zero critical gaps. Missing, malformed, or ambiguous decision headers block the workflow; a newer unfinished run cannot replace an earlier decision. No prior report still permits PR-comments-only mode. Report-only mode also validates the selected report; it cannot clear a rejection by bypassing PR-aware intake.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r PR_NUMBER 2>/dev/null < "${TMPDIR:-/tmp}/resolve-pr-number-${CSID}" || PR_NUMBER=""
IFS= read -r MODE 2>/dev/null < "${TMPDIR:-/tmp}/resolve-parse-mode-${CSID}" || MODE=""
# --path-out: this lookup is PR-scoped; Steps 3a/3c reuse it instead of a second newest-of-any-PR glob
python -I "$PLUGIN_ROOT/bin/find_review_report.py" --mode "$MODE" --pr="$PR_NUMBER" \
    --path-out "${TMPDIR:-/tmp}/resolve-report-file-${CSID}"  # timeout: 6000
```

The gate's `--path-out` sentinel (`${TMPDIR:-/tmp}/resolve-report-file-${CSID}`) is the **PR-scoped** answer to "does a review report for this PR already exist". Steps 3a and 3c reuse it; PR-scoped misses never glob another PR — never re-derive it from the gate's printed line, and never let the printed `Gate: …` verdict be the only thing parsed out of this block. A path-publication failure stops the workflow. An exit 1 that printed `⛔ BLOCKED — incomplete-review-report` is not yet a stop, in any mode: run **Report source resolution** next, which grades the gaps and asks (**Gap triage**). Any nonzero exit other than the `incomplete-review-report` exit 1 stops here. PR modes stop if the parsed mode or PR number is unavailable. Report-only and comment-dispatch modes skip the PR lookup and clear any report path carried over from an earlier run.

### Report source resolution (`report` and `pr + report` modes; `pr` mode only after an incomplete-report gate)

<!-- loads: report-intake.md -->

Single lookup for both modes, the **only** sanctioned way to conclude that no report exists, and the intake triage for an incomplete report (**Gap triage**, **Intake proceed**). Load and execute it when `MODE` is `report` or `pr + report`, or `pr` after the reject gate printed `incomplete-review-report`; `pr` mode otherwise and `comment-dispatch` skip it.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _OSS_RESOLVE < "${TMPDIR:-/tmp}/resolve-oss-resolve-${CSID}" 2>/dev/null || _OSS_RESOLVE=""  # reload (Check 43)
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_RESOLVE/modes/report-intake.md"  # timeout: 5000
```

Execute its blocks (loaded above), then branch on the printed `REPORT_STATUS`.

### Create all workflow tasks upfront

After `PR_NUMBER` and `MODE` resolved above, create all major-step tasks now — every `TaskCreate` in **one response**, riding with the next real tool call (the Step 3a or 3b `cat` block). Store each returned `task_id` for step-level `TaskUpdate` calls. Conditional tasks: include condition in subject brackets; cancel via `TaskUpdate(status="deleted")` at skip point — never leave conditional tasks pending. All seven creates ride in that one response:

```text
TASK_GATHER   = TaskCreate(subject="Step 2: Gather action items — PR #<N>",              activeForm="Gathering action items for PR #<N>")
TASK_SELECT   = TaskCreate(subject="Step 3: Select action items — PR #<N>",               activeForm="Selecting action items")
TASK_CHECKOUT = TaskCreate(subject="Step 4: Checkout PR branch [if pr mode]",             activeForm="Checking out PR branch")
TASK_CONFLICT = TaskCreate(subject="Steps 5–7: Conflict resolution [if pr mode]",         activeForm="Resolving conflicts")
TASK_IMPL     = TaskCreate(subject="Step 8: Implement selected items [if items selected]", activeForm="Implementing action items")
TASK_LINT     = TaskCreate(subject="Step 9: Lint and QA gate",                             activeForm="Running lint and QA")
TASK_CLOSE    = TaskCreate(subject="Steps 10–11: Push and final report [if pr mode]",      activeForm="Pushing to fork and reporting")
```

**Zero bookkeeping-only turns.** Step-level progress stays visible — every task above moves `pending` → `in_progress` → `completed` (or `deleted` when skipped) exactly as before — but no response may consist only of `TaskCreate`/`TaskUpdate`/`TaskList` calls, per-item and per-conflict tasks included. Each update rides in the response that carries the named real tool call; the only standalone one is `TASK_CLOSE` → `completed` immediately before the long Step 11 report, using `TaskUpdate(completed)` (`rules/task-lifecycle.md` §TaskUpdate before long output):

| Step | Updates | Rides with |
| -- | -- | -- |
| 2 | `TASK_GATHER` → `in_progress` | the Step 3a/3b `cat` block |
| 4 | `TASK_CHECKOUT` → `in_progress` (or `TASK_CHECKOUT`, `TASK_CONFLICT` → `deleted` when skipped) | the Step 4 checkout block; when skipped, the next real call |
| 4 end | `TASK_CHECKOUT` → `completed` | the same Step 4 checkout block |
| 5 | `TASK_CONFLICT` → `in_progress` | the `conflict-resolution.md` load |
| 3d | `TASK_GATHER` → `completed`, `TASK_SELECT` → `in_progress` | the boundary-0 contract block, before the selection prompt |
| Run 2 fan | `TASK_SELECT` → `completed` | the fan's first tool call (Step 3e creates) |
| 7b join | `TASK_CONFLICT` → `completed` | the merge commit call (zero conflicts: the fan's first tool call) |
| 8 | `TASK_IMPL` → `in_progress` (or `deleted` when no items) | the codemap index block, or Step 9's first call |
| 8 end | `TASK_IMPL` → `completed` | Step 9's boundary-2 block, with `TASK_LINT` → `in_progress` |
| 9 end | `TASK_LINT` → `completed`, `TASK_CLOSE` → `in_progress` (or `deleted` when Step 10 is skipped) | Step 10's first block; when Step 10 is skipped, Step 11's first call |
| 11 | `TASK_CLOSE` → `completed` | standalone, right before the report |

Per-item tasks (Step 3e) and per-conflict tasks (Step 5a): create each set in one response, and close each item's task in the response that already carries the next real call.
