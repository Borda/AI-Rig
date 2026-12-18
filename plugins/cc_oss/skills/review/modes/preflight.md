<!-- file: preflight.md — consumers: SKILL.md -->

<!-- fragment — execute inline at the matching workflow step -->

<!-- consumer: /oss:review -->

## Step 0: Parse flags and content-type pre-classification

An explicit resume with a verified active review contract for the requested PR uses Step 5's “Restore report-dir sentinel and parent evidence” in `modes/post-agent.md` before any Step 0 reset. Otherwise, use the existing-report guard below to locate the pending report for that PR.

Parse `$ARGUMENTS` flags first (via `bin/parse-skill-flags.py`, C5) — this sets `CLEAN_ARGS`, the mode flags, and `DIRECT_PATH_MODE` **before** any step below references them (the pre-classification and Step 1 both read them):

| Flag | Variable | Present | Absent |
| -- | -- | -- | -- |
| `--reply` | `REPLY_MODE` | `true` | `false` |
| `--no-challenge` | `CHALLENGE_ENABLED` | `false` | `true` |
| `--no-codemap` | `CODEMAP_FORCE_OFF` | `true` | `false` |
| `--codemap` | — strict mode, consumed by `detect_codemap.py` | stop and report if codemap missing | auto-detect |
| `--worktree` | `WT_ENABLED` | `true` | `false` |
| `--full` | `FANOUT_CAP` | `0` — no cap, all preselected | `3` (`FANOUT_MAX`) |
| `--fill-gaps <report.md>` | `FILL_GAPS_MODE` + `oss-review-fill-report` sentinel | `true` — targeted rerun of that run (`modes/fill-gaps.md`) | `false` |
| `--roles "<role,…>"` | `oss-review-fill-roles` sentinel | role names to re-run | `""` |
| `--candidates "<id,…>"` | `oss-review-fill-candidates` sentinel | candidate ids to re-validate | `""` |
| `--keep "<items>"` | `oss-review-keep-items` sentinel | value string | `""` |

`CLEAN_ARGS`: `$ARGUMENTS` with matched flags removed (including `--keep "<items>"` and its quoted value), leading whitespace and `#` stripped, and digit-only PR numbers written without leading zeros.

Also resolves `_OSS_SHARED`/`REVIEW_SKILL_DIR` (Agent Resolution above) and direct-report fast-path mode (a review-report `.md` path passed instead of a PR number) in the same call — no decision point separates them from flag parsing:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# loads: oss-shared-resolver.md
# loads: review-section-taxonomy.md
# loads: compaction-contract.md
# cold-start fallback (sets $_OSS_SHARED)
_CR=$'\r'
_OSS_SHARED=$(python -I "$PLUGIN_ROOT/bin/resolve_shared_path.py" oss skills/_shared 2>/dev/null);  # timeout: 5000
# --reply needs $_OSS_SHARED (Step8 shepherd-reply-protocol.md); else degrades gracefully
if [ ! -d "$_OSS_SHARED" ]; then
    # Guard runs before the full flag parse below, so derive --reply the same way
    # rather than substring-testing the raw argument text.
    if python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py" --flags reply -- "$ARGUMENTS" | grep -qx 'FLAG_REPLY=true'; then  # timeout: 5000
        echo "! BLOCKED — _OSS_SHARED resolved to '$_OSS_SHARED' but dir absent; --reply requires oss plugin shared dir, verify oss plugin installed"
        exit 1
    else
        echo "⚠ _OSS_SHARED resolved to '$_OSS_SHARED' but dir absent — continuing with degraded functionality (oss skill-specific shared helpers unavailable; --reply mode will not work in this run)"
    fi
fi
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/review-oss-shared-${CSID}" -- "$_OSS_SHARED" || exit $?;  # cross-block (Check 41)
[ -d "$_OSS_SHARED" ] && cat "$_OSS_SHARED/agent-resolution.md"  # timeout: 5000

REVIEW_SKILL_DIR="$PLUGIN_ROOT/skills/review"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/review-skill-dir-${CSID}" -- "$REVIEW_SKILL_DIR" || exit $?;  # cross-block (Check 41)

# parses --reply/--no-challenge/--worktree/--full/--keep + --fill-gaps/--roles/--candidates values; codemap flags detected-only, re-derived independently below
# shared flag/--keep parser (C5; also resolve/analyse SKILL.md); --keep-state: no eval, one oss-review-<flag>-${CSID} sentinel per flag + clean-args + keep-items (compaction-contract.md §keep: semantics), owner-safe clear of a crashed run's stale contract (§Lifecycle)
python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py" --flags reply,no-challenge,no-codemap,codemap,worktree,full,sandbox --value-flags fill-gaps,roles,candidates --keep-state oss-review -- "$ARGUMENTS" >/dev/null;  # timeout: 5000
IFS= read -r FLAG_FULL < "${TMPDIR:-/tmp}/oss-review-full-${CSID}" 2>/dev/null || FLAG_FULL=false
IFS= read -r REPLY_MODE < "${TMPDIR:-/tmp}/oss-review-reply-${CSID}" 2>/dev/null || REPLY_MODE=false
IFS= read -r WT_ENABLED < "${TMPDIR:-/tmp}/oss-review-worktree-${CSID}" 2>/dev/null || WT_ENABLED=false
IFS= read -r FLAG_NO_CHALLENGE < "${TMPDIR:-/tmp}/oss-review-no-challenge-${CSID}" 2>/dev/null || FLAG_NO_CHALLENGE=false
IFS= read -r VALUE_FILL_GAPS < "${TMPDIR:-/tmp}/oss-review-fill-gaps-${CSID}" 2>/dev/null || VALUE_FILL_GAPS=""
IFS= read -r VALUE_ROLES < "${TMPDIR:-/tmp}/oss-review-roles-${CSID}" 2>/dev/null || VALUE_ROLES=""
IFS= read -r VALUE_CANDIDATES < "${TMPDIR:-/tmp}/oss-review-candidates-${CSID}" 2>/dev/null || VALUE_CANDIDATES=""
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-clean-args-${CSID}" 2>/dev/null || CLEAN_ARGS=""
if [[ "$CLEAN_ARGS" =~ ^[0-9]+$ ]]; then
    _ZEROS=${CLEAN_ARGS%%[!0]*}; CLEAN_ARGS=${CLEAN_ARGS#$_ZEROS}
    CLEAN_ARGS=${CLEAN_ARGS:-0}
fi
FANOUT_CAP=3; [ "$FLAG_FULL" = "true" ] && FANOUT_CAP=0  # 0 = no cap: all scope-preselected dimensions
[ "$FLAG_NO_CHALLENGE" = "true" ] && CHALLENGE_ENABLED=false || CHALLENGE_ENABLED=true
# fill-gaps values rewritten every run — a crashed fill-gaps run must never leak its plan into a plain review
printf '%s\n' "$VALUE_FILL_GAPS" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-fill-report-${CSID}" - || exit $?
printf '%s\n' "$VALUE_ROLES" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-fill-roles-${CSID}" - || exit $?
printf '%s\n' "$VALUE_CANDIDATES" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-fill-candidates-${CSID}" - || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-fill-plan-${CSID}" || exit $?; python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-fill-head-${CSID}" || exit $?
FILL_GAPS_MODE=false; [ -n "$VALUE_FILL_GAPS$VALUE_ROLES$VALUE_CANDIDATES" ] && FILL_GAPS_MODE=true
if [ "$FILL_GAPS_MODE" = "true" ]; then
    [ -n "$VALUE_FILL_GAPS" ] || { echo "! BLOCKED — --roles/--candidates need --fill-gaps <path/to/review-report.md>"; exit 1; }
    [ "$REPLY_MODE$FLAG_FULL" = "falsefalse" ] || { echo "! BLOCKED — --fill-gaps cannot combine with --reply or --full; drop one"; exit 1; }
fi
# stale contract already cleared by --keep-state above; the report-dir sentinel of a run
# that died between Step 2 and Step 5 makes enforce-review-header.js deny every AskUserQuestion (Gate A,
# the existing-report guard) for its 2h staleness window — this run has not reached Step 2, so it is stale.
# run-dir sentinel likewise: Agent 0's gather reads it, a stale one points at a previous review's run dir
# CI dir, held CI gate and initial-observation grant likewise: a previous review's failure must never block this run's report
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --remove "${TMPDIR:-/tmp}/oss-review-report-dir-${CSID}" "${TMPDIR:-/tmp}/oss-review-run-dir-${CSID}" "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" "${TMPDIR:-/tmp}/oss-review-ci-dir-${CSID}" "${TMPDIR:-/tmp}/oss-review-ci-gate-${CSID}" "${TMPDIR:-/tmp}/oss-review-ci-initial-${CSID}" || { echo "! BLOCKED — cannot clear the previous review state"; exit 1; }  # timeout: 5000
# A saved-report path skips Step 1, so it must not inherit another invocation's worktree routing.
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --remove "${TMPDIR:-/tmp}/oss-review-orig-root-${CSID}" "${TMPDIR:-/tmp}/oss-review-wt-${CSID}" || exit 1  # timeout: 5000

# flags sentinel; CHALLENGE_ENABLED kept in its own sentinel so the challenge-skip fence can rewrite it alone
printf '%s\n' "REPLY_MODE=$REPLY_MODE" "WT_ENABLED=$WT_ENABLED" "FILL_GAPS_MODE=$FILL_GAPS_MODE" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" - || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-challenge-enabled-${CSID}" -- "$CHALLENGE_ENABLED" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" -- "${CLEAN_ARGS%$_CR}" || exit $?
# results keyed by this PR number outlive a review (same session, newer head, or --no-codemap that skips the codemap block): reset them so Step 2 never copies an earlier head's evidence
case "${CLEAN_ARGS%$_CR}" in
    ''|*[!0-9]*) ;;
    *)
        python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-codemap-available-${CLEAN_ARGS%$_CR}-${CSID}" false || exit $?
        python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-impact-${CLEAN_ARGS%$_CR}-${CSID}" || exit $?
        python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-codemap-context-stage-${CLEAN_ARGS%$_CR}-${CSID}" || exit $?
        python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-codemap-structural-${CLEAN_ARGS%$_CR}-${CSID}.json" || exit $?
        ;;
esac

DIRECT_PATH_MODE=false
if [[ "$CLEAN_ARGS" == *.md ]]; then
    # reject plan files — no replies drafted from plan content
    if [[ "$CLEAN_ARGS" == .plans/* ]] || [[ "$CLEAN_ARGS" == *todo_*.md ]]; then
        echo "Error: plan files cannot be used as review report input. Pass a review report from .reports/review/pr-<N>/run-<NNN>/review-report.md or a PR number."
        exit 1
    fi
    # timeout: 5000
    if [ -f "$CLEAN_ARGS" ] && grep -qE '^(Outcome: *(APPROVE|MINOR_EDITS|MAJOR_REVISION|NEEDS_WORK|INSUFFICIENT_BUT_PROMISING|REJECT|REQUEST_CHANGES)|Gate: *(REVIEW_V1_)?(PASS|BLOCK|REJECT_[A-Z]+))([[:space:]]|$)' "$CLEAN_ARGS" 2>/dev/null; then
        # Intake returns nonzero for REJECT even when the report is valid. Drafting can use that publication.
        _INTAKE_PATH="${TMPDIR:-/tmp}/oss-review-direct-intake-${CSID}"
        python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_INTAKE_PATH" || exit $?
        python -I "$PLUGIN_ROOT/bin/find_review_report.py" --report "$CLEAN_ARGS" --path-out "$_INTAKE_PATH"  # timeout: 5000
        IFS= read -r _VALIDATED_REPORT < "$_INTAKE_PATH" || exit 1
        [ -n "$_VALIDATED_REPORT" ] || exit 1
        DIRECT_PATH_MODE=true
        REVIEW_FILE="$_VALIDATED_REPORT"
    else
        echo "⚠ $CLEAN_ARGS is a .md file but lacks an Outcome: or Gate: review header — refusing direct-path fast-path; continuing with normal review path which expects a PR number."
    fi
fi
{
    printf '%s\n' "DIRECT_PATH_MODE=$DIRECT_PATH_MODE"
    [ "$DIRECT_PATH_MODE" != "true" ] || printf '%s\n' "REVIEW_FILE=$REVIEW_FILE"
} | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --append "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" - || exit $?
```

**State mirror.** `review-oss-shared`, `review-skill-dir` and the `oss-review-fill-report` / `-roles` / `-candidates` sentinels are compatibility copies. Step 0 runs before Step 2 allocates the run, so no run record exists yet; Step 2's `run_record.py init` mirrors them into `scope.oss_shared`, `scope.skill_dir` and `scope.fill_report` (roles and candidates stay in the plan copy `fill-gaps.json`), and the `oss-review-reply` sentinel (`REPLY_MODE`) into `scope.reply_mode`, which a Step 8 resume reads. A compaction before Step 2 restarts at Step 0.

**Content-type pre-classification (PR mode only)** — skip when `DIRECT_PATH_MODE=true`.

For an explicit request to show a saved PR review or resume a pending one, go directly to the existing-report guard below after flag parsing. The saved report or the original run's frozen snapshot supplies the evidence for those routes.

Classify PR from changed file patterns. Default `PR_TYPE=CODE`; override only when unambiguous.

**PR snapshot.** All later steps reuse the frozen metadata, diff and files. Check runs can change on the same commit, so Step 5 refreshes CI before consolidation.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || CLEAN_ARGS=""
[ -f "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in REPLY_MODE) REPLY_MODE=$_SV ;; WT_ENABLED) WT_ENABLED=$_SV ;; FILL_GAPS_MODE) FILL_GAPS_MODE=$_SV ;; DIRECT_PATH_MODE) DIRECT_PATH_MODE=$_SV ;; REVIEW_FILE) REVIEW_FILE=$_SV ;; esac; done < "${TMPDIR:-/tmp}/oss-review-flags-${CSID}"
if [ "$DIRECT_PATH_MODE" = "false" ] && [[ "$CLEAN_ARGS" =~ ^[0-9]+$ ]]; then
    SNAP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/oss-review-snap-${CLEAN_ARGS}-${CSID}-XXXXXX") || exit 1
    ( set -o pipefail; gh pr view "$CLEAN_ARGS" --json number,title,body,url,labels,milestone,reviews,headRefOid,baseRefName,baseRefOid,isCrossRepository | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SNAP_DIR/pr-meta.json" - ) || { echo "! BLOCKED — gh pr view failed for PR #$CLEAN_ARGS; check network/auth, PR number, cwd repository and gh repo set-default"; exit 1; }  # timeout: 6000
    ( set -o pipefail; gh pr view "$CLEAN_ARGS" --json comments 2>/dev/null | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SNAP_DIR/pr-comments.json" - ) || { python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SNAP_DIR/pr-comments.json" '{"comments": []}' || { echo "! BLOCKED — cannot publish the empty comment snapshot"; exit 1; }; echo "⚠ PR comments not saved — claims are read from the body only"; }  # timeout: 6000 — a failed read leaves a valid empty list, never a partial file the extractor refuses
    PR_HEAD_SHA=$(jq -ber '.headRefOid | select(test("^([0-9a-f]{40}|[0-9a-f]{64})$"))' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — snapshot has no full PR head SHA"; exit 1; }
    _PR_URL=$(jq -er '.url' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — PR repository URL unavailable"; exit 1; }
    _PR_REPO_URL="${_PR_URL%/pull/*}.git"
    _PR_REPO_PATH="${_PR_URL#*://}"; _PR_REPO_PATH="${_PR_REPO_PATH#*/}"; _PR_REPO_PATH="${_PR_REPO_PATH%/pull/*}"
    _PR_SOURCE="$_PR_REPO_URL"
    while IFS= read -r _REMOTE; do
        _FETCH_URL=$(git remote get-url "$_REMOTE") || continue
        case "$_FETCH_URL" in *[:/]"$_PR_REPO_PATH"|*[:/]"$_PR_REPO_PATH.git") _PR_SOURCE="$_REMOTE"; break ;; esac
    done < <(git remote)
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SNAP_DIR/repo-source.txt" -- "$_PR_SOURCE" || exit $?
    git fetch --no-tags "$_PR_SOURCE" "refs/pull/$CLEAN_ARGS/head" || { echo "! BLOCKED — PR head fetch failed for $_PR_REPO_URL"; exit 1; }  # timeout: 120000
    FETCHED_HEAD=$(git rev-parse 'FETCH_HEAD^{commit}') || { echo "! BLOCKED — fetched PR commit unavailable"; exit 1; }
    [ "$FETCHED_HEAD" = "$PR_HEAD_SHA" ] || { echo "! BLOCKED — PR head moved during snapshot; restart Step 0"; exit 1; }
    if ( set -o pipefail; gh pr diff "$CLEAN_ARGS" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SNAP_DIR/pr.diff" - ); then  # timeout: 15000
        ( set -o pipefail; gh pr diff "$CLEAN_ARGS" --name-only | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SNAP_DIR/files.txt" - ) || { echo "! BLOCKED — changed-file read failed"; exit 1; }  # timeout: 6000
    else
        BASE_SHA=$(jq -ber '.baseRefOid' "$SNAP_DIR/pr-meta.json") || { echo "! BLOCKED — snapshot base SHA unavailable"; exit 1; }
        git fetch --no-tags "$_PR_SOURCE" "$BASE_SHA" || { echo "! BLOCKED — base commit fetch failed for $_PR_REPO_URL"; exit 1; }  # timeout: 120000
        ( set -o pipefail; git diff "$BASE_SHA...$PR_HEAD_SHA" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SNAP_DIR/pr.diff" - && git diff --name-only "$BASE_SHA...$PR_HEAD_SHA" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SNAP_DIR/files.txt" - ) || { echo "! BLOCKED — local PR diff fallback failed"; exit 1; }
        echo "⚠ PR diff via local git (gh diff unavailable)"
    fi
    [ -s "$SNAP_DIR/pr.diff" ] && [ -s "$SNAP_DIR/files.txt" ] || { echo "! BLOCKED — PR diff or changed-file snapshot empty"; exit 1; }
    _REMOTE_HEAD=$(git ls-remote "$_PR_SOURCE" "refs/pull/$CLEAN_ARGS/head") || { echo "! BLOCKED — PR head recheck failed for $_PR_REPO_URL"; exit 1; }  # timeout: 15000
    [ "${_REMOTE_HEAD%%[[:space:]]*}" = "$PR_HEAD_SHA" ] || { echo "! BLOCKED — PR head moved while collecting diff and files; restart Step 0"; exit 1; }
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" -- "$SNAP_DIR" || exit $?
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-ci-dir-${CSID}" -- "$SNAP_DIR" || exit $?
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-ci-initial-${CSID}" granted || exit $?
fi
```

In PR mode, load and execute `modes/ci-status.md` once for the initial check observation. Continue immediately with the frozen source, including when CI is pending, failing, or unavailable.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$PLUGIN_ROOT/skills/review/modes/ci-status.md"  # timeout: 5000
```

### Fill-gaps gate — `--fill-gaps` only, before the existing-report guard

<!-- loads: modes/fill-gaps.md -->

`FILL_GAPS_MODE=true` → load and follow `modes/fill-gaps.md`: its gate validates the selection against the prior run before any run-dir allocation or spawn, and it lists every later step that narrows. Any other run skips this section.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
[ -f "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in REPLY_MODE) REPLY_MODE=$_SV ;; WT_ENABLED) WT_ENABLED=$_SV ;; FILL_GAPS_MODE) FILL_GAPS_MODE=$_SV ;; DIRECT_PATH_MODE) DIRECT_PATH_MODE=$_SV ;; REVIEW_FILE) REVIEW_FILE=$_SV ;; esac; done < "${TMPDIR:-/tmp}/oss-review-flags-${CSID}"
[ "${FILL_GAPS_MODE:-false}" = "true" ] || exit 0
IFS= read -r REVIEW_SKILL_DIR < "${TMPDIR:-/tmp}/review-skill-dir-${CSID}" 2>/dev/null || REVIEW_SKILL_DIR=""
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$REVIEW_SKILL_DIR/modes/fill-gaps.md"  # timeout: 5000
```

### Existing-report guard — before Step 1, before any worktree

A full review is a multi-agent fan-out; re-running one over an unchanged PR head spends that cost for a report already on disk. Nothing else in this skill checks — a real session re-reviewed a PR minutes after reviewing it, because the prior run had been compacted out of context. Check disk, not memory, and do it here: codemap gates, worktree entry and review agents have yet to run, so reuse needs only the snapshot and initial CI observation above.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# timeout: 15000
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || CLEAN_ARGS=""
[ -f "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in REPLY_MODE) REPLY_MODE=$_SV ;; WT_ENABLED) WT_ENABLED=$_SV ;; FILL_GAPS_MODE) FILL_GAPS_MODE=$_SV ;; DIRECT_PATH_MODE) DIRECT_PATH_MODE=$_SV ;; REVIEW_FILE) REVIEW_FILE=$_SV ;; esac; done < "${TMPDIR:-/tmp}/oss-review-flags-${CSID}"
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
# fill-gaps names its prior run explicitly; its gate already wrote the prior-resolution sentinel — never overwrite it
[ "${FILL_GAPS_MODE:-false}" = "false" ] || { printf 'PRIOR_REPORT=\nPENDING_RUN=\n'; exit 0; }
_PRIOR=""
if [ "$DIRECT_PATH_MODE" = "false" ] && [[ "$CLEAN_ARGS" =~ ^[0-9]+$ ]]; then
    python -I "$PLUGIN_ROOT/bin/find_review_report.py" --pr "$CLEAN_ARGS" --reuse \
        --path-out "${TMPDIR:-/tmp}/oss-review-prior-report-${CSID}" || exit $?
    IFS= read -r _PRIOR < "${TMPDIR:-/tmp}/oss-review-prior-report-${CSID}" 2>/dev/null || _PRIOR=""
else
    printf 'PRIOR_REPORT=\nPENDING_RUN=\n'
fi
if [ -n "$_PRIOR" ]; then
    # head-sha.txt sidecar is written by the run-dir allocation fence (Step 2, also run on the Stage 1 reject path);
    # an archived run may have only a Commit SHA header or an abbreviated Gate: revision
    IFS= read -r _PRIOR_SHA < "$(dirname "$_PRIOR")/head-sha.txt" 2>/dev/null || _PRIOR_SHA=""
    [ -n "$_PRIOR_SHA" ] || _PRIOR_SHA=$(sed -nE '1d; /^---$/q; s/^Commit SHA:[[:space:]]*([0-9a-f]{40}|[0-9a-f]{64})[[:space:]]*$/\1/p' "$_PRIOR")
    [ -n "$_PRIOR_SHA" ] || _PRIOR_SHA=$(grep -m1 '^Gate:' "$_PRIOR" 2>/dev/null | grep -oE '@[0-9a-f]{7,40}' | tr -d @)
    _HEAD_SHA=""
    [ -z "$SNAP_DIR" ] || _HEAD_SHA=$(jq -r '.headRefOid // empty' "$SNAP_DIR/pr-meta.json" 2>/dev/null)
    echo "PRIOR_DATE=$(grep -m1 '^Date:' "$_PRIOR" 2>/dev/null | cut -d: -f2- | tr -d ' ')"
    echo "PRIOR_SHA=${_PRIOR_SHA:-unknown} HEAD_SHA=${_HEAD_SHA:-unknown}"
    # a Gate: line may carry a short SHA, and a 64-hex id reads as its 40-hex prefix — prefix match, never string equality
    case "${_HEAD_SHA:-x}" in "${_PRIOR_SHA:-y}"*) echo "SHA_MATCH=true" ;; *) echo "SHA_MATCH=false" ;; esac
fi
# /oss:resolve appends what it fixed/rejected to resolution.jsonl beside the report it consumed; a re-run carries it forward
_PRIOR_RES=""
[ -n "$_PRIOR" ] && [ -s "$(dirname "$_PRIOR")/resolution.jsonl" ] && _PRIOR_RES="$(dirname "$_PRIOR")/resolution.jsonl"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-prior-resolution-${CSID}" -- "$_PRIOR_RES" || exit $?
[ -z "$_PRIOR_RES" ] || echo "PRIOR_RESOLUTION=$_PRIOR_RES ($(grep -c . "$_PRIOR_RES") records)"
```

- An explicit request for a fresh full review or for an updated review covering new comments selects (a) directly, including on an unchanged head.
- An explicit request to show the last completed report selects (b) using `PRIOR_REPORT`, even when `PENDING_RUN` names a newer unpublished run. If `PRIOR_REPORT` is empty, report that no usable publication exists and stop. When `PENDING_RUN` is non-empty, identify it separately as unpublished.
- An explicit request to resume uses `PENDING_RUN` when non-empty. Load `modes/post-agent.md` and follow its pending-run recovery under the compaction contract, starting with its run-record resume check: pass → `read` the record's sections; fail → stop with the printed reason (`run-record-missing`, `-unreadable`, `-version-unsupported`, `-stale-head`, `-wrong-skill`) and a fresh `/oss:review <N>`, never guess from report text. If `PENDING_RUN` is empty, use (b) only to finish delivery of the matching published run. If neither matches the requested resume, report that no resumable run was located and stop.

Otherwise, empty `PRIOR_REPORT` → use the fresh full review route below without a question. Non-empty → invoke `AskUserQuestion` (actual tool call) before anything else runs:

<!-- branch: prior-report — fires only when a report for this PR already exists on disk -->

```text
"Review report for PR #<N> already exists (<PRIOR_DATE>). Re-run the full fan-out?"
  (a) Re-run full review — PR head moved, or the prior report is stale
  (b) Reuse it — show the saved review and findings without another fan-out
  (c) Reply-draft from the existing report — jumps to Step 8 with --reply
```

`SHA_MATCH=true` (prior SHA equals, or is a prefix of, the current head) identifies matching source only. State this in the question text; comments, CI and other review inputs can change on the same commit. Unknown on either side (no reviewed SHA in the sidecar or report header, or `gh` returned no `headRefOid`) → state that instead of guessing, and let the user decide.

A fresh full PR review with no usable prior report or after selecting (a) runs the same conversation collection block below before Step 1. Skip this block on reuse, reply-only or fill-gaps routes.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# timeout: 30000
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" || exit 1
[ -d "$SNAP_DIR" ] || { echo "! BLOCKED — no PR snapshot for conversation collection"; exit 1; }
_PR_URL=$(jq -er '.url' "$SNAP_DIR/pr-meta.json") || exit 1
_PR_LAYOUT='^https?://([^/]+)/([^/]+/[^/]+)/pull/([0-9]+)$'
[[ "$_PR_URL" =~ $_PR_LAYOUT ]] || { echo "! BLOCKED — snapshot PR URL cannot identify the conversation endpoints"; exit 1; }
_HOST="${BASH_REMATCH[1]}" _REPO="${BASH_REMATCH[2]}" _PR="${BASH_REMATCH[3]}"
_COVERAGE="$SNAP_DIR/conversation-coverage.txt"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_COVERAGE" || exit $?
_CONVERSATION_RC=0
for _SOURCE in review-bodies inline-comments general-comments; do
    case "$_SOURCE" in
        review-bodies) _ENDPOINT="pulls/$_PR/reviews" ;;
        inline-comments) _ENDPOINT="pulls/$_PR/comments" ;;
        general-comments) _ENDPOINT="issues/$_PR/comments" ;;
    esac
    _DEST="$SNAP_DIR/conversation-$_SOURCE.json"
    if ( set -o pipefail; gh api --hostname "$_HOST" "repos/$_REPO/$_ENDPOINT" --paginate | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_DEST.pages" - &&
        jq -es 'select(length > 0 and all(.[]; type == "array")) | add' "$_DEST.pages" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_DEST" - ); then
        continue
    fi
    printf '%s unavailable: paginated fetch failed or returned invalid data\n' "$_SOURCE" >> "$_COVERAGE" || exit 1
    python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$_DEST" || { _CONVERSATION_RC=$?; break; }
done
if [ "$_CONVERSATION_RC" -eq 0 ] && [ -s "$SNAP_DIR/conversation-general-comments.json" ]; then
    ( set -o pipefail; jq '{comments: map(. + {author: {login: .user.login}})}' "$SNAP_DIR/conversation-general-comments.json" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$SNAP_DIR/pr-comments.json" - ) || _CONVERSATION_RC=$?
fi
cat "$PLUGIN_ROOT/skills/_shared/github-review-parsing.md" 2>/dev/null ||
    printf '%s\n' "github-review-parsing.md unavailable: review parsing rules could not be loaded" >> "$_COVERAGE"
cat "$_COVERAGE" || exit $?
[ "$_CONVERSATION_RC" -eq 0 ] || exit "$_CONVERSATION_RC"
```

An empty conversation file is unavailable, while a JSON array `[]` is a completed empty fetch. If paginated general comments are unavailable, `pr-comments.json` remains the initial, potentially incomplete claim-extraction input. Step 2 binds the conversation record for reviewers and Step 5 binds it for the consolidator from the frozen snapshot.

Selected (b) → bind the selected report below. Skip new review work and close only its tasks, retaining or creating the Step 5b delivery task. Load `modes/post-agent.md` and follow Step 5b's no-question final delivery and the Step 7b confidence block directly. Read the selected report and use its recorded findings, verdict, CI, reviewer ratings, confidence and limits. Leave the saved run intact.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_CR=$'\r'
IFS= read -r REVIEW_FILE < "${TMPDIR:-/tmp}/oss-review-prior-report-${CSID}" || exit 1
[ -s "$REVIEW_FILE" ] || { echo "! BLOCKED — selected review report unavailable: $REVIEW_FILE"; exit 1; }
python -I "$PLUGIN_ROOT/bin/find_review_report.py" --report "$REVIEW_FILE" --publication-state || exit $?  # timeout: 5000
# A separate request to show the same report in this session needs a fresh delivery check.
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --remove "${TMPDIR:-/tmp}/report-delivered-oss-review-report-dir-${CSID}" || exit 1
REPORT_DIR="${REVIEW_FILE%/*}"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-report-dir-${CSID}" -- "${REPORT_DIR%$_CR}" || exit $?
echo "REPORT_DIR=$REPORT_DIR"  # timeout: 3000
```

After the table, identify the reviewed `PRIOR_SHA` when known. If the head moved, also give `HEAD_SHA` as the unreviewed current head. After compaction, recover the reviewed identity from the selected run and the observed head from the Step 0 snapshot’s `pr-meta.json`. If either identity is unavailable, say which one is unknown. Keep the original review judgments bound to the saved revision. Reuse opens no new review run or compaction contract, so omit Step 7b's contract cleanup.

Selected (c) → `TaskUpdate(status="deleted")` for any Step 2–5b tasks already created, persist the redirect so Step 8 and a post-compaction resume both see it, then skip to Step 8:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REVIEW_FILE < "${TMPDIR:-/tmp}/oss-review-prior-report-${CSID}" 2>/dev/null || exit 1
[ -s "$REVIEW_FILE" ] || { echo "! BLOCKED — selected review report unavailable: $REVIEW_FILE"; exit 1; }
python -I "$PLUGIN_ROOT/bin/find_review_report.py" --report "$REVIEW_FILE" --publication-state || exit $?  # timeout: 5000
# later lines win when the sentinel is read back — the Step 0 REPLY_MODE=false line stays, this overrides it
{
    echo "REPLY_MODE=true"
    printf '%s\n' "REVIEW_FILE=$REVIEW_FILE"
} | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" --append "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" - || exit $?
echo "REVIEW_FILE=$REVIEW_FILE"  # timeout: 3000
```

Step 8 reads `REVIEW_FILE` from the flags sentinel whenever it is set there — this redirect and the direct-report fast path share that source; only an unset value falls back to Step 5's output file.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/oss-review-pr-tag-${CSID}" 2>/dev/null || CLEAN_ARGS=""
[ -f "${TMPDIR:-/tmp}/oss-review-flags-${CSID}" ] && while IFS='=' read -r _SK _SV; do case "$_SK" in REPLY_MODE) REPLY_MODE=$_SV ;; WT_ENABLED) WT_ENABLED=$_SV ;; FILL_GAPS_MODE) FILL_GAPS_MODE=$_SV ;; DIRECT_PATH_MODE) DIRECT_PATH_MODE=$_SV ;; REVIEW_FILE) REVIEW_FILE=$_SV ;; esac; done < "${TMPDIR:-/tmp}/oss-review-flags-${CSID}"
IFS= read -r SNAP_DIR < "${TMPDIR:-/tmp}/oss-review-snap-dir-${CSID}" 2>/dev/null || SNAP_DIR=""
PR_TYPE="CODE"
DOCS_TYPING_MODE=false; TESTS_CI_MODE=false
if [ "$DIRECT_PATH_MODE" = "false" ] && [[ "$CLEAN_ARGS" =~ ^[0-9]+$ ]]; then
    _CHANGED=$(cat "$SNAP_DIR/files.txt" 2>/dev/null)
    # no `|| echo 0`: grep -c already prints 0 & exits 1 — fallback would double it to "0\n0", breaking `-eq 0` tests below
    # test patterns anchored to a path segment: unanchored `test_` made latest_version.py a test file
    _PY_LOGIC_COUNT=$(printf '%s\n' "$_CHANGED" | grep -E '\.py$' | grep -cvE '((^|/)test_[^/]*|_test|(^|/)conftest)\.py$|(^|/)tests?/' 2>/dev/null)
    _ALL_COUNT=$(printf '%s\n' "$_CHANGED" | grep -c . 2>/dev/null)
    # docs = md|rst only: .txt (requirements manifests) and .ipynb (executable) stay CODE → qa/OWASP path
    _DOC_PATTERN='\.(md|rst|pyi)$'
    _DOC_COUNT=$(printf '%s\n' "$_CHANGED" | grep -cE "$_DOC_PATTERN" 2>/dev/null)
    # no .github/ or YAML: Actions changes route via scope detection to oss:cicd-steward, with CI status, acceptance gate and challenger
    _TEST_CI_PATTERN='((^|/)test_[^/]*|_test|(^|/)conftest)\.py$|(^|/)tests?/|(^|/)(tox\.ini|Makefile)$'
    _DOC_OR_TEST_COUNT=$(printf '%s\n' "$_CHANGED" | grep -vE '(^|/)\.github/' | grep -cE "$_DOC_PATTERN|$_TEST_CI_PATTERN" 2>/dev/null)
    _GITHUB_COUNT=$(printf '%s\n' "$_CHANGED" | grep -cE '(^|/)\.github/' 2>/dev/null)

    if [ "${_PY_LOGIC_COUNT:-0}" -eq 0 ] && [ "${_ALL_COUNT:-0}" -gt 0 ] && [ "$_GITHUB_COUNT" -eq 0 ]; then
        if [ "$_DOC_COUNT" -eq "$_ALL_COUNT" ]; then
            PR_TYPE="DOCS_TYPING"; DOCS_TYPING_MODE=true
        elif [ "$_DOC_OR_TEST_COUNT" -eq "$_ALL_COUNT" ]; then
            PR_TYPE="TESTS_CI"; TESTS_CI_MODE=true
        fi
    fi
    echo "→ PR_TYPE=$PR_TYPE (_py_logic=$_PY_LOGIC_COUNT, _all=$_ALL_COUNT)"
fi
# persist PR_TYPE/mode flags (Check 41) — reloaded by Steps 2/5
printf '%s\n' "PR_TYPE=$PR_TYPE" "DOCS_TYPING_MODE=$DOCS_TYPING_MODE" "TESTS_CI_MODE=$TESTS_CI_MODE" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-mode-flags-${CLEAN_ARGS}-${CSID}" - || exit $?
# challenge skip — challenger adds no value for non-logic PRs
IFS= read -r CHALLENGE_ENABLED < "${TMPDIR:-/tmp}/oss-review-challenge-enabled-${CSID}" 2>/dev/null; [ "$CHALLENGE_ENABLED" = "false" ] || CHALLENGE_ENABLED=true
if [ "$PR_TYPE" = "DOCS_TYPING" ] || [ "$PR_TYPE" = "TESTS_CI" ]; then
    CHALLENGE_ENABLED=false
fi
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/oss-review-challenge-enabled-${CSID}" -- "$CHALLENGE_ENABLED" || exit $?
```

Agent lineup — `PR_TYPE != CODE` overrides scope-based rules in Step 1:

| `PR_TYPE` | Agents | Challenger | Consolidator |
| -- | -- | -- | -- |
| `DOCS_TYPING` | `foundry:doc-scribe` only | skip | `foundry:doc-scribe` |
| `TESTS_CI` | `foundry:qa-specialist` + `foundry:linting-expert` | skip | `foundry:qa-specialist` |
| `CODE` | full scope-based lineup | per `--no-challenge` | `foundry:sw-engineer` |

When `DOCS_TYPING_MODE=true` or `TESTS_CI_MODE=true`: skip Step 1's File scope detection, Scope pre-check, SCOPE classification and codemap sections; every other Step 1 section still runs — notably the CI STATUS note on the Step 0 observation and the acceptance gate; Step 5 observes CI again before consolidation. Then proceed to Step 2 agent launch.
