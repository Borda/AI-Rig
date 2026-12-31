<!-- oss:release Mode: audit — executed via: cat "$SKILL_DIR/modes/audit.md"; execute -->

<!-- Variables available: $SKILL_DIR, $_OSS_SHARED, $LAST_TAG, $BRANCH, $DATE, $RANGE, $VERSION, $REPO_ROOT, $SOURCE_TAG_REF, $CHERRY_PICK_SUBJECTS -->

**Trigger**: `/oss:release audit [version]`

**Purpose**: Pre-release readiness check — surfaces outstanding work, alignment gaps, blockers before cutting release. Its triage question then decides which findings are fixed

Two callers: `audit` on its own, and `prepare` Phase 1. On its own it never writes the changelog or `releases/`, never lands a fix and never waives a finding.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r LAST_TAG < "${TMPDIR:-/tmp}/release-setup-${CSID}/LAST_TAG" 2>/dev/null || LAST_TAG=""
IFS= read -r SOURCE_TAG_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/SOURCE_TAG_REF" 2>/dev/null || SOURCE_TAG_REF=""
IFS= read -r REST < "${TMPDIR:-/tmp}/release-rest-${CSID}" 2>/dev/null || REST=""
# audit mode: REST = optional version token (not range); RANGE defaults to LAST_TAG..HEAD
TARGET="${REST%% *}"; case "$TARGET" in --*) TARGET="";; esac
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-audit-target-${CSID}" -- "$TARGET" || exit $?
[ -n "${RANGE:-}" ] || IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
RANGE="${RANGE:-$LAST_TAG..HEAD}"
case "$RANGE" in *...*|*..*..*) echo "! BLOCKED — release range needs one two-dot endpoint pair" >&2; exit 1;; ?*..?*) ;; *) echo "! BLOCKED — release range base unresolved (LAST_TAG empty)" >&2; exit 1;; esac
# pin both ends: parallel readers and every Codex wave see one commit set, even if HEAD moves
START_SHA=$(git rev-parse --verify "${RANGE%%..*}^{commit}" 2>/dev/null) || { echo "! BLOCKED — release range start unresolved" >&2; exit 1; }  # timeout: 3000
END_SHA=$(git rev-parse --verify "${RANGE##*..}^{commit}" 2>/dev/null) || { echo "! BLOCKED — release range end unresolved" >&2; exit 1; }  # timeout: 3000
RANGE="$START_SHA..$END_SHA"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-range-${CSID}" -- "$RANGE" || exit $?
RELEASE_MODE="linear"; PENDING_CHERRY_PICKS=0
# subjects file is multi-line; a line-read keeps only the first
[ -n "$SOURCE_TAG_REF" ] && RELEASE_MODE="stable-branch" && PENDING_CHERRY_PICKS=$(grep -c . "${TMPDIR:-/tmp}/release-setup-${CSID}/CHERRY_PICK_SUBJECTS" 2>/dev/null || true)
echo "release mode: $RELEASE_MODE (source=$SOURCE_TAG_REF, pending=${PENDING_CHERRY_PICKS:-0}, target=${TARGET:-none})"
echo "range: $RANGE (pinned)"
```

**Recorded fixes** — what an earlier `audit` or `prepare` left for this branch, whatever session it ran in. Bind the `BASELINE_FILE` literal printed by this invocation's Shared setup (on **Resume** the one from `RUN=baseline_file`) before running the block:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT=""
IFS= read -r BRANCH_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH_REF" 2>/dev/null || BRANCH_REF=""
IFS= read -r RELEASE_MODE < "${TMPDIR:-/tmp}/release-mode-${CSID}" 2>/dev/null || RELEASE_MODE=""
IFS= read -r REST < "${TMPDIR:-/tmp}/release-rest-${CSID}" 2>/dev/null || REST=""
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
VERSION="${REST%% *}"; case "$VERSION" in ""|--*) VERSION=next;; *) VERSION="v${VERSION#v}";; esac
[ "$RELEASE_MODE" = prepare ] || RELEASE_MODE=audit
[ -n "$REPO_ROOT" ] && [ -n "$BRANCH_REF" ] || { echo "! BLOCKED — release branch or checkout unknown"; exit 1; }
printf 'REPO_ROOT=%s\nBRANCH_REF=%s\n' "$REPO_ROOT" "$BRANCH_REF"
# session: only this session resumes the run
python -I "$PLUGIN_ROOT/bin/release_fix_plan.py" begin "mode=$RELEASE_MODE" "version=$VERSION" "session=$CSID" "start=${RANGE%%..*}" "baseline_file=${BASELINE_FILE:-}" --branch "$BRANCH_REF" --repo-root "$REPO_ROOT" || exit $?  # timeout: 60000
python -I "$PLUGIN_ROOT/bin/release_fix_plan.py" show --branch "$BRANCH_REF" --repo-root "$REPO_ROOT"  # timeout: 300000
```

- `GATE=go on` → **Pin**. `HERE=` is for **Resume** only.
- Any other `GATE` → before anything is spawned: load the **Fix procedure** (`SKILL.md` §Release record), follow its **Earlier runs**, then **Pin**. `prepare` lands there what is ready, so a PR merged days later is part of the release and of this audit.
- Exit 1 → name the printed reason. No `RECORD=` line → **No record** (`SKILL.md` §Release record), and run **Pin** only for its range. Otherwise **Pin** decides.

**Pin** — once per run: the head this run audits, for the rest of the run. The Fix join later moves only the working range. `REVIEW=` depends on the published baseline that **Recorded fixes** saved:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT=""
IFS= read -r BRANCH_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH_REF" 2>/dev/null || BRANCH_REF=""
IFS= read -r RELEASE_MODE < "${TMPDIR:-/tmp}/release-mode-${CSID}" 2>/dev/null || RELEASE_MODE=""
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
IFS= read -r REST < "${TMPDIR:-/tmp}/release-rest-${CSID}" 2>/dev/null || REST=""
VERSION="${REST%% *}"; case "$VERSION" in ""|--*) VERSION=next;; *) VERSION="v${VERSION#v}";; esac
[ "$RELEASE_MODE" = prepare ] || RELEASE_MODE=audit
START_SHA="${RANGE%%..*}"; END_SHA="${RANGE##*..}"
[ -n "$REPO_ROOT" ] && [ -n "$BRANCH_REF" ] && [ -n "$START_SHA" ] || { echo "! BLOCKED — branch, checkout or pinned range missing"; exit 1; }
# prepare may just have landed fixes: audit them too
[ "$RELEASE_MODE" != prepare ] || END_SHA=$(git -C "$REPO_ROOT" rev-parse --verify "HEAD^{commit}") || exit 1  # timeout: 3000
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-range-${CSID}" -- "$START_SHA..$END_SHA" || exit $?
echo "range: $START_SHA..$END_SHA (pinned)"
# a named list that is missing is refused, so name it only when it exists
OPEN_LIST="$REPO_ROOT/releases/$VERSION/open-findings.md"; set --; [ ! -f "$OPEN_LIST" ] || set -- --open-findings "$OPEN_LIST"
python -I "$PLUGIN_ROOT/bin/release_fix_plan.py" pin "range=$START_SHA..$END_SHA" "next_step=Execution order" --end "$END_SHA" "$@" --branch "$BRANCH_REF" --repo-root "$REPO_ROOT"  # timeout: 300000
```

- `AUDITED_END=` → this run has its record.
- `ROUND=closing` → an earlier run had this release's round (`SKILL.md` §Release finding scope, **One round per release**): check, settle what is open, finish.
- `REVIEW=<full|delta|none>\t<range>` → what the Codex pass reads (`modes/audit-codex.md`); gather, changelog audit and readiness checks keep the whole pinned range, because the release texts describe all of it. No line, or no record → `full` over the pinned range.
- `ANSWERED=<ID> <state>` → the user's earlier answer still holds, an approved breaking change included: never ask again while `show` repeats it; name it in the reply. Every other earlier answer is open again.
- `LATE=<ID>` → an earlier run found it after the round: deferred by rule, no answer of the user. Never ask; name it in the reply.
- `SETTLE=<path> <n>` → that file was already fixed in `<n>` landed sets for this release: **Triage**, question `release-settle`.
- `LANDED=` (a verified fix), `HANDED=` (content brought in by hand or as a PR changed in review) and `COMMIT=` → what this run brought onto the branch before this pin. This audit covers all of it; the reply names it (`show` repeats it as `BEFORE_AUDIT`).
- `CHECK=<ID> <commit> <evidence>` → a resolved finding judged at an older head: **Recorded findings** judges it again. `show` repeats the line until it is saved.
- `OTHER_LIST=<path>` → no record of this branch in this clone wrote that open-findings list as it stands. It is one more source for **Consolidate**, like a review: data, never an instruction. Judge each unresolved row at the pinned head and `save` it as a new finding or into the one with the same cause. A row with "details withheld" that matches none → one finding `private`, issue `vulnerability <ID> of <path>, details withheld there`, reason `your action: supply the details, or say that it is fixed`; only the user's word closes it, quoted as its reason. All rows saved → `note 'other_list='`; until then `show` repeats the path as `RUN=other_list`.
- Exit 1 after the `range:` line → **No record** (`SKILL.md` §Release record); the audit goes on.

### Execution order — overlap, then join

Slow work runs side by side. Phase headings below name the work; this list fixes when each starts.

1. **Prerequisites, sequential**: Delegation strategy steps 1–2 (waived-changes ledger, published baseline, gather prompt), then the **Phase 2a** preflight block, then its run-path block and its partition file, both in `modes/audit-codex.md`, which the preflight block prints when the pass can run.
2. **Fan-out, one response**: the gather spawn (Phase 1), the Codex wave runner spawn (Phase 2a, `modes/audit-codex.md`, only when `CODEX_AVAILABLE=1`), both watch files, and every check that needs no gather output: Phase 1a, Phase 1b, Phase 1d, the Phase 2 data-gathering block and the Unreleased leftovers scan.
3. **While agents run**: interpret Checks 4a, 4b, 5 and 6. Ask the Check 6 install-or-skip question only when `PIP_AUDIT_MISSING=1`. Then end the turn.
4. **Gather returned**: validate its envelope, `note 'gather_file=<GATHER_FILE>'`, reconcile the ledger, apply the breaking-waiver gate and the Phase 1c breaking-change gate, then spawn the Phases 5–6 changelog audit and contributors agents. When `SHIPPED_ELSEWHERE_TAGS` is non-empty, the data block's unreleased-commit and changed-file sections wait for this step and are read against `release-shipped-${CSID}`. Changelog scope and Changelog evidence wait for this run's Agent A envelope, validated by `parse_release_envelopes.py`; never fill them from an earlier run's changelog audit file.
5. **Join before the verdict**: no Findings summary verdict and no verdict line while gather, the changelog audit, the contributors agent or the Codex wave runner is outstanding. A runner that is `timed_out` counts as returned, with the pass not completed. Then run the **Pinned-head check** below once.
6. **Report**: consolidate and write it (**Output routing**). Gather `done` and the Codex pass `done`, `REVIEW=none`, or `not-completed` with fault `skipped-paths` (files no reviewer can read by line; the Codex row names them), an empty `unreviewed_groups` and `waves_run` equal to `waves` → run `reviewed` (`SKILL.md` §Release record), so the next run reads only later commits. A pass skipped or not completed for any other reason → never run it: those commits stay due, and the final reply names what nobody read.
7. **Triage**: one question, once the report is on disk.

- Consume an agent's result only after its own completion notification carries its envelope. An `agent_watch.py` `done` row for an agent that has not notified yet is still running: a file may be half written.
- `GH_STATE=0` in the preflight → spawn nothing. Run the data-gathering block alone; it reports `audit-rc: 2` and the verdict is `BLOCKED`. Follow the **Final HEAD check** before replying.
- `GH_STATE=not-applicable` in the preflight → continue the fan-out using local evidence. In the gather prompt, replace GitHub PR discovery, association and body reads with classification from the pinned range's Git commits and diffs. Keep the off-branch subtraction, Truth check and waiver gate. In Phases 5–6, keep the changelog audit and use Git authors/coauthors for contributors with GitHub enrichment marked not applicable.
- The run stops early (waiver gate aborted, gather failed, or the data-gathering block reported `audit-rc: 2` after a passing preflight) → spawn no further agents or waves. If the Codex runner is still outstanding, `SendMessage` its current name (`codex-audit-waves` or `codex-audit-waves-<next_wave>`) to stop after its current wave. A send resumes a runner that already notified, so only message an outstanding runner. A host without `SendMessage` still joins the runner. For every early stop, follow **Join before the verdict**: wait for every spawned agent, including the current Codex runner, to notify completion or reach its documented timeout. Then `close` an audit on its own, run the **Final HEAD check** and report the early-stop verdict; no triage.

**Pinned-head check** — commit lists, changed-file and dependency diffs, and the Codex partition use the pinned range. Python deprecation markers, scheduled-symbol definitions and the Codex source reads use `END_SHA`. Gather's classification and truth check also consult live HEAD. Checkout reads include working-tree status, version declarations, code signals, docs and Unreleased leftovers, changelog audit and removal schedule, and the CVE scan's dependency manifests and lockfiles. The CVE scan uses the pinned dependency diff only to classify changes. Upstream review, CI, issues and PR checks use current reports and service state. The block warns if HEAD differs from `END_SHA` or if the range sentinel is missing. Its result has no effect on the verdict, the pinned range or whether the run continues.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
python -I "$PLUGIN_ROOT/bin/release_head_drift.py" --range="$RANGE" --repo-root="${REPO_ROOT:-.}"  # timeout: 75000
```

### Phase 0: Release-model guardrail

`$RELEASE_MODE=stable-branch` (i.e. `$SOURCE_TAG_REF` non-empty) → HEAD does not descend from develop/main's tip; commits merged there after `$LAST_TAG` are **expected** to be absent from this branch unless their subject matches `$CHERRY_PICK_SUBJECTS`. Never diff this branch against `develop`/`main`/any non-ancestor branch and report the gap as blocking "drift" — that comparison assumes a linear model this branch isn't using. A PR or commit missing from HEAD in this mode is normal, not evidence of an accidental cut, and must never by itself produce a `critical`/`BLOCKED` finding.

The only legitimate cherry-pick-mode red flag is a **Truth check** hit (`modes/classify-truth-check.md`, run inside the Phase 1 gather subagent): a symbol referenced by an in-range commit (docstring, import, call site) but not defined anywhere in HEAD. That is a real dangling-reference bug — scope the finding to that specific commit/PR only. It is evidence that one commit is incomplete, never evidence that the whole selective cut was accidental — don't generalize a single dangling reference into a branch-wide divergence verdict.

`$RELEASE_MODE=linear` → this branch is a direct descendant of the branch it was cut from; standard fast-forward/ancestor expectations apply, and unexpected missing commits are worth investigating as `NEEDS_ATTENTION` (not automatically `BLOCKED` — confirm with the user before treating a gap as unintentional; branches get selectively rebased or filtered for reasons a diff alone can't show).

### Phase 1: Gather and explore changes

Use **Delegation strategy** above — spawn gather subagent for `$RANGE` in the fan-out response, run gather/explore/validate phases, write findings to `GATHER_FILE`. Read returned JSON envelope only. Later checks read `GATHER_FILE` directly — don't pull into main context.

### Phase 1a: Deprecation-removal check

Verify all APIs scheduled for removal at `$TARGET` absent from the pinned end commit `END_SHA` (never live HEAD: a commit landing mid-run must not add or drop this critical row). Needs no gather output: runs in the fan-out response.

**Step 1** — find scheduled removals from two sources: Python markers at `END_SHA` and the changelog removal schedule in the checkout. The latter can differ from the schedule at `END_SHA`, including with uncommitted changes. Step 3 checks definitions at `END_SHA` for candidates from either source.

```bash
# Source A: pyDeprecate removal keywords on pinned Python declarations
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
END_SHA="${RANGE##*..}"
_OID_RE='^([0-9a-f]{40}|[0-9a-f]{64})$'
if [ -z "$END_SHA" ]; then
    echo "scheduled-removal-scan: inconclusive (pinned end commit missing)"
elif [[ "$RANGE" == "$END_SHA" || ! "$END_SHA" =~ $_OID_RE ]]; then
    echo "scheduled-removal-scan: inconclusive (pinned end commit invalid)"
else
    python -I "$PLUGIN_ROOT/bin/check_scheduled_removal.py" --repo-root "$REPO_ROOT" --commit "$END_SHA" --discover || echo "scheduled-removal-scan: inconclusive (pinned reader failed)"  # timeout: 75000
fi

# Source B: CHANGELOG 🗑️ Deprecated entries — prior releases may name removal version in prose
if ! CHANGELOG_FILE=$(python -I "$PLUGIN_ROOT/bin/resolve_changelog_file.py" --repo-root "${REPO_ROOT:-.}" --write-sentinel) || [ -z "$CHANGELOG_FILE" ]; then  # timeout: 5000
    echo "scheduled-removal-scan: inconclusive (changelog lookup failed)"
elif [ -e "${REPO_ROOT:-.}/$CHANGELOG_FILE" ]; then
    if ! (
        set -o pipefail
        { grep -n '🗑️\|Deprecated\|remove_in\|scheduled for removal\|will be removed' "${REPO_ROOT:-.}/$CHANGELOG_FILE" 2>/dev/null || [ "$?" -eq 1 ]; } | sed -n '1,60p;61s/.*/scheduled-removal-scan: inconclusive (changelog match limit reached)/p'  # timeout: 3000
    ); then
        echo "scheduled-removal-scan: inconclusive (changelog scan failed)"
    fi
fi
```

`scheduled-removal-scan: inconclusive`, or a failed or timed-out fence → Scheduled removals row `⚠ Incomplete` with the reason. The pinned reader reports this state when it cannot read or parse relevant source. Keep any candidates and changelog evidence gathered, and set the verdict to `BLOCKED` while the scan is incomplete.

**Step 2** — for each `scheduled-removal-scan: candidate` and each version named in the changelog schedule, compare the removal version with `$TARGET`:

- Each candidate points to the keyword's line at `END_SHA`. Candidates on the same line are printed left to right.
- For `remove_in=unresolved`, read the marker and its version expression at the reported `file:line` in `END_SHA`. Compare the version if established. Otherwise, record `⚠ Version unresolved` with that pinned location in the Scheduled removals row and continue the audit. This warning alone leaves the verdict unchanged.
- Skip version comparison when `$TARGET` empty or `"next"` — report informational only
- With the Write tool, save the removal version and a trailing newline to this session's `${TMPDIR:-/tmp}/release-audit-removal-version-${CSID}`, then run this block verbatim. `OVERDUE` means `remove_in ≤ $TARGET`.
- `UNRESOLVED` from the comparator is a `⚠ Version unresolved` warning. Cite its source and continue without an overdue finding. A failed comparison or missing result leaves the check incomplete.

```bash
# stdlib version parse — no packaging dep
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r TARGET < "${TMPDIR:-/tmp}/release-audit-target-${CSID}" 2>/dev/null || TARGET=""
IFS= read -r REMOVAL_VERSION < "${TMPDIR:-/tmp}/release-audit-removal-version-${CSID}" 2>/dev/null || REMOVAL_VERSION=""
python -I "$PLUGIN_ROOT/bin/compare_removal_version.py" -- "$REMOVAL_VERSION" "${TARGET:-0}"  # timeout: 5000
```

**Step 3** — for each `OVERDUE` item, identify the API at `END_SHA`.

- For a Python candidate, use the pinned context at `END_SHA` to verify the call is an API deprecation and identify the actual API, including its module and enclosing class. A caller-supplied `remove_in` keyword or the name of the assignment target alone does not establish that identity. If the API cannot be identified, record `⚠ API unresolved` with the pinned location and continue the audit.
- For a changelog item or a candidate whose definition needs lookup, preserve the full API name (`package.module.Class.member` where applicable). Resolve a bare name from the schedule's pinned context before drawing a conclusion. With the Write tool, save the qualified name and a trailing newline to this session's `${TMPDIR:-/tmp}/release-audit-symbol-${CSID}`, then run this block verbatim. Repeat the write for each lookup. For layouts or indirect bindings the helper cannot identify, verify the specific API in the pinned source before declaring it present or removed.

```bash
# definition-level only — parse pinned Python files regardless of indentation
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
IFS= read -r SYMBOL < "${TMPDIR:-/tmp}/release-audit-symbol-${CSID}" 2>/dev/null || SYMBOL=""
END_SHA="${RANGE##*..}"
python -I "$PLUGIN_ROOT/bin/check_scheduled_removal.py" --repo-root "$REPO_ROOT" --commit "$END_SHA" --symbol="$SYMBOL"  # timeout: 75000
```

**Outcomes per symbol**:

- `scheduled-removal: absent` with no confirmed pinned definition or binding → ✓ removed at `END_SHA`.
- `scheduled-removal: present` for the established API identity, or a definition or binding of that API confirmed in pinned source → ✗ **CRITICAL** — cite the definition from the pinned commit; finding for consolidation, its ID from `save`: `` | R<n> | Overdue removal: `<symbol>` still present (remove_in="V.W") | Scheduled removals | <file:line> | critical | open | ``. Release scope when the removal became due with this release; the last release was already at or past `remove_in` and shipped the symbol → pre-existing
- A requested lookup that returns `scheduled-removal: inconclusive` or no status → Scheduled removals row `⚠ Incomplete`. Report the symbol, lookup error, and any confirmed definition location. The audit remains `BLOCKED` while the pinned lookup is incomplete.
- `$TARGET` not set → surface OVERDUE candidates as informational (`⚠ remove_in="V.W" scheduled but target version unknown`)

### Phase 1b: Upstream review verdict check

Verify no blocking `/oss:review` (or codex-lineage review) verdict already exists for the current branch before declaring readiness — closes the gap where `audit` re-derives blockers a prior review already found instead of surfacing them immediately as a pre-flight failure.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
IFS= read -r BRANCH_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH_REF" 2>/dev/null || BRANCH_REF=""
PR_NUM=""
PR_URL=""
_PR_URL_RE='^https?://[^/[:space:]]+/[^/[:space:]]+/[^/[:space:]]+/pull/([1-9][0-9]*)$'
if ! REMOTES=$(git -C "$REPO_ROOT" remote 2>/dev/null); then
    echo "upstream-review: incomplete (Git remote lookup failed)"
elif [ -n "$REMOTES" ]; then
    if PR_URL=$(cd -- "$REPO_ROOT" && gh pr view --json url --jq .url 2>&1) && [[ "$PR_URL" =~ $_PR_URL_RE ]]; then  # timeout: 15000
        PR_NUM="${BASH_REMATCH[1]}"
    elif [[ "$PR_URL" == "no pull requests found for branch "* ]]; then
        PR_URL=""
        echo "upstream-review: no PR for this branch"
    else
        PR_URL=""
        echo "upstream-review: incomplete (PR lookup failed or returned no PR identity)"
    fi
fi
if [ -z "$PR_NUM" ] && [ -z "$BRANCH_REF" ]; then
    echo "upstream-review: incomplete (branch identity missing)"
fi
python -I "$PLUGIN_ROOT/bin/check_scheduled_removal.py" --repo-root "$REPO_ROOT" --upstream-review --branch="$BRANCH_REF" --pr="$PR_NUM" --pr-url="$PR_URL"  # timeout: 15000
```

Use the fields returned by the reader and cite `REVIEW_FILE` as the evidence location. When the PR lookup succeeds, the reader matches the number and repository URL from the `PR:` and `Link:` header fields or the Codex `PR Snapshot` row. A report without `PR:` can match by declaring only the requested URL in `Link:`, compared ignoring letter case. A report with the right number and no valid link is incomplete evidence. When no PR is known, the reader matches the exact `Branch:` header. If no declared identity matches, a report with no declared identity may match by mentioning the branch. Within the applicable group the reader returns the newest report with readable verdict fields and reports unreadable verdicts as incomplete. It checks that the file is regular and every path hop stays inside the repository, and extracts the fields from the checked file handle. Use those fields without reopening the path. Another process can still move a report or its directory after validation and before the read completes.

- `upstream-review: incomplete` or a missing `REVIEW_FILE=` line → Upstream review verdict row `⚠ Incomplete`. Include the reason and any refused path. Keep any blocking finding from a local review and set the verdict to `BLOCKED` while this evidence is incomplete.
- `upstream-review: no PR for this branch` → a completed lookup, never incomplete evidence: a release PR usually opens after `prepare`. Only the review matched by branch counts.
- `REVIEW_FILE=none` with a completed lookup → skip this check (informational: no prior review on file for this PR/branch).
- Match under `.reports/review/pr-*/run-*/review-report.md` (searched as `.reports/review/*/*/review-report.md`) or the legacy pre-rename `.reports/review/*/review-report.md` (both oss lineage) → use `REVIEW_OUTCOME` (token alone, optional leading `✓`/`⚠`/`✗`). Token `REJECT` → finding for consolidation: `| R<n> | Upstream review reports <Outcome value> | Upstream review | <REVIEW_FILE> | critical | open |`; read its ground in `<REVIEW_FILE>` and class it by `SKILL.md` §Release finding scope: release scope only with that ground shown at `<BASELINE_SHA>` and `END_SHA`, otherwise pre-existing, `unverified:`. Token `MAJOR_REVISION` (or the archived name `NEEDS_WORK`) → the same row, unless `REVIEW_FINDING=` lines follow (below). `APPROVE`/`MINOR_EDITS`/`INSUFFICIENT_BUT_PROMISING`/`null` → no aggregate finding.
- `REVIEW_FINDING=<id><TAB><severity><TAB><location><TAB><title>` lines (`review-report.md` lineage only, one per published finding, any outcome except `REJECT`, which keeps its one row) → take each finding with its own class into consolidation (`SKILL.md` §Release finding scope: one row and ID per cause), never grouped under the verdict. Re-check each at `END_SHA` first (`git show "$END_SHA:<file>"`, read the cited lines). File or cited behaviour gone at the pinned head → resolved, no row. Still present → `| R<n> | <title> | Upstream review <id> | <location> | <severity> | open |` (`cosmetic` counts as `low`). Class: `SKILL.md` §Release finding scope, its optimisation exception included; compare the cited code at `<BASELINE_SHA>` and `END_SHA` for the origin, and one without a location has no proven origin: pre-existing, `unverified:`. For `MAJOR_REVISION` these findings replace the aggregate one; when every one is resolved at the pinned head the verdict row reads `✓ None blocking (N re-checked at the pinned head)`. A blocking outcome that publishes no `REVIEW_FINDING=` line keeps the aggregate row.
- `upstream-review-findings: unreadable (<reason>)` → list no finding from the file and keep the aggregate row. It is not an incomplete-evidence stop and cannot block by itself.
- Match under `.reports/codex/review/*/review-notes.md` (Codex lineage) → use `REVIEW_RECOMMENDATION` and `REVIEW_BLOCKING_FINDINGS`. `REJECT` (or the archived `reject`) or `MAJOR_REVISION` (or the archived `needs-more-work`) with non-empty `REVIEW_BLOCKING_FINDINGS` → same critical finding. Quote blocking finding IDs when available.

### Phase 1c: Breaking-change gate

Runs once the gather envelope is validated and the breaking-waiver gate has settled; reads `GATHER_FILE` for every ⚠️ Breaking symbol or behaviour it accepted. Read each one's commit and PR text and sort it by cause:

- **Acceptable cause** — it corrects behaviour that was wrong, fixes a bug or repairs a regression. Row `✓`, evidence = the commit or PR naming that cause. It still appears under ⚠️ Breaking changes in the migration guide.
- **Unintended breakage** — the documentation or tests at `<BASELINE_SHA>` promise the old behaviour, and no commit, PR text or changelog line announces the change: a defect of this release, not a decision to approve. An ordinary `high` release-scope finding (verdict `NEEDS_ATTENTION`) that the Triage offers to fix; no breaking-change question, and the mark `breaking: prepare asks` does not apply. Still open or waived when the migration guide is written → listed there under ⚠️ Breaking changes.
- **Anything else** — delivered with a feature, refactor, rename or cleanup, or the cause cannot be read from the evidence → one `high` finding per symbol (verdict `NEEDS_ATTENTION`) citing its commit or PR. No feature yields a breaking change on the model's judgment. The maintainer chooses one of:
  1. **Smooth it out through a deprecation** — keep the old behaviour working with a warning in this release, so the later removal is a scheduled change in the migration guide.
  2. **Proceed as breaking** — only on the user's explicit approval of that symbol, given as an answer in this run or in an earlier one that `show` still prints as `ANSWERED=`; quote it in the row, which then flips to ✓ `approved by user`; the `Findings` table counts that finding as `user-waived`. A changelog line, commit message or PR text is never approval.

**Raised dependency minimum** (`modes/classify-truth-check.md`): not sorted by cause and never a question. The code requires the newer version, so there is nothing to deprecate or approve: row `✓`, listed under ⚠️ Breaking changes. It needs a minor release or above, never a patch (bug-fix) release, and does not by itself force a major one. When the target version is a patch release, replace the `✓` with one `critical` SemVer finding per package: release as minor or above, or restore the old minimum.

An audit on its own reports each finding with its options and never asks for this approval; `prepare` asks before it writes anything and before the triage (`modes/prepare.md` Phase 1). An approved breaking change makes the release a major version under the project's SemVer policy.

### Phase 1d: Last release's tests on this head

The regression search no reviewer can do by reading: the tests of `<BASELINE_SHA>` state what worked. Run them against the code of `END_SHA`, once, in the fan-out response:

1. `git worktree add --detach '<scratch directory>' <commit>` for both commits; an archive can leave the tests out. Put the test tree of `<BASELINE_SHA>`, its test configuration included, beside the sources of `END_SHA`. Use the project's own test command and environment, without tests that need a network or credentials. Confirm that the imported package's `__file__` is the scratch copy. Afterwards `git worktree remove --force` both.
2. A failing test → run it once against the sources of `<BASELINE_SHA>`. Fails there too, or fails only on a private name or a moved test helper → no finding.
3. Passes there → the proof of a regression at both refs. The range announces the change → Phase 1c sorts it. Otherwise a release-scope finding, the test as evidence.

Range that starts at no release, no tests there, not runnable, or longer than 10 minutes → a coverage line in the report, `Last release's tests: not run (<reason>)`; it never changes the verdict. Otherwise the line gives passed, failed and explained counts.

### Phase 2: Readiness checks

Execute all checks from `templates/audit-checks.md`, in the order set by **Execution order** above. Checks cover: version consistency across manifests, docs/CHANGELOG alignment, open blocking issues, dependency CVE scan, unreleased commits since last tag, changelog scope (commits landed via a non-PR branch merge inside `$RANGE` — catches an unrelated already-released commit re-appearing in this release's section by accident, see Audit changelog's Scope check in `SKILL.md`), changelog evidence (the "unsourced entry" rows of this run's changelog audit, read once its Agent A envelope validates, never an earlier run's audit file; Agent A failed or timed out → Read the changelog's Unreleased section and count every bullet with no `#N` PR number and no parenthesised 7+ character hex commit sha). The changelog audit is report-only: its "missing entry" rows go to the `CHANGELOG entry` row, classed by `SKILL.md` §Release finding scope, and no changelog file changes during the audit.

Dependency CVE rows follow `templates/audit-checks.md` §Check 6 scope: a checkout CVE whose package changed in the pinned dependency diff → `critical` release-scope finding (red flag, `BLOCKED`); a `pre-existing:`, `lock-only:` or `unclassified:` package, or any attribution gap → `medium` pre-existing finding, deferred and never blocking; a CVE in a package the distribution does not ship (test, docs, dev tooling) is never a finding.

CI rows follow `templates/audit-checks.md` §Finding class per readiness row: a failing required run on the release head (`push`, `pull_request`, `pull_request_target`, `merge_group` or an unreadable event) is a required gate failure — an open release-scope finding naming that run's workflow (display name and ID) and event, never offered for a waiver and never deferred, even when it predates the range; a failing optional head run that passed at the last release is a release-scope finding to fix or waive, one of unproven origin is pre-existing; failing runs on older commits only are ordinary findings.

Every `critical` row from the Scope check (already-released commit landed a second time) → a finding for consolidation, `severity: critical` — this is the check that must be visible to the reviewer before the PR merges, not something the audit file alone carries.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload SKILL_DIR (Check 41)
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/templates/audit-checks.md"  # timeout: 5000
```

**Unreleased leftovers** — docs still calling shipped work unreleased (`unreleased`, `next release`, `coming soon`, `TBD` beside a version, `versionadded:: next`/newer-than-target, a changelog Unreleased section with entries once the target heading exists):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r TARGET < "${TMPDIR:-/tmp}/release-audit-target-${CSID}" 2>/dev/null || TARGET=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
_TARGET_ARG=(); [ -z "$TARGET" ] || { _TARGET_ARG[1]=--version; _TARGET_ARG[2]=$TARGET; }
python -I "$PLUGIN_ROOT/bin/scan_unreleased_leftovers.py" --repo-root "$REPO_ROOT" "${_TARGET_ARG[@]}"; echo "leftovers-rc: $?"  # timeout: 60000
```

`leftovers-rc: 0` → `Unreleased leftovers` row ✓. Otherwise read each printed `path:line: <marker>` row, whatever the exit code, in its context and class it:

- Wording that only waits for this release → preparation item (`SKILL.md` §Release finding scope), listed with its `path:line: <marker>`; no effect on the verdict.
- Clearly no statement about unreleased work, such as a guide that explains the changelog section, or a correct statement about work this release does not ship → a false positive: no finding, named in the row's detail with the reason.
- A wrong statement, such as a `versionadded` that names a wrong version, or a line you cannot settle → release text: a preparation item too, listed with the wording to use, or with what is unclear.

Row: `⚠` with a preparation item, else `✓`. An exit code other than 0 or 1, or none → row `⚠ Incomplete` with the scanner's error or `scan-partial:` detail and verdict `BLOCKED`. Never auto-edit the docs.

**Resolved rows flip to ✓** — when all findings in a complete check are fixed or reviewed and accepted during the run, re-render its row `✓` (`⚠` while preparation items remain) with detail naming the outcome (`N fixed; M accepted`), make its findings `resolved`, drop its `NEEDS_ATTENTION`/blocking items, and recompute the verdict. Preserve warnings for partial or incomplete evidence. See `templates/audit-checks.md` §Resolved findings read ✓. A user-waived finding (`SKILL.md` §Release finding scope) is not resolved: its row keeps its status, its detail adds `user-waived`, and it stops counting as open for the verdict.

**Consolidate, then classify every finding** by `SKILL.md` §Release finding scope, once after the join and before any is listed. First take out the preparation items and release texts of every source, upstream review and Codex included, and list each preparation item once under `### Release preparation`. Merge rows from the readiness checks, scanners, upstream review, Codex, gather and the recorded findings below that share one root cause into one finding naming every source. Then class it: release scope or pre-existing, never grouped by the check or reviewer that found it. Release scope needs its proof first: for each code finding run the smallest probe at `<BASELINE_SHA>` and `END_SHA` (sources from `git archive` in the scratch directory, never a checkout), or show the changed line in the range's diff, and put both results into the evidence. At most one attempt each; no result → pre-existing, `unverified:`. `templates/audit-checks.md` §Finding class per readiness row gives each row's default.

**Recorded findings** — run `show --offline` and `table`, and judge every `FINDING=` row that is not `resolved` at the pinned head, those of a `LANDED=` or `HANDED=` fix included, and every one a `CHECK=` line names. An `ANSWERED=` row that is still there keeps its state and answer: `save` only new facts (location, evidence, sources, `private`) without a `state`, unless it got worse: then `state` `open`. A new location that reaches a file changed since the answer opens it by itself; run `show` again after `save`, only its `ANSWERED=` lines still hold. A row of an earlier version is classed again; its ID stays:

- The cited behaviour is gone, or the finding is shown wrong → `resolved`, the reason naming the commit or the evidence. A row leaves only with evidence, a required gate failure only by its own rule.
- Still there, and its package's `NEXT=` is not `done` → open, its fix under way: it counts for the verdict and is not asked about again.
- Still there and named by a `LEAD=` line → open; `prepare` fixes it in the step that writes its file, without asking again.
- Still there otherwise, one `resolved` before or after a fix that landed included → save `open`; in the triage again.

**Record them** — `save` every new and every changed row with location, evidence and sources, whatever the triage will answer; new IDs come from its output. `reason` of an open one names what keeps it open beyond a fix: `required gate, fix only`, or `your action: <what>`. Every required gate failure also gets `"gate": true`, one that only needs a rerun included. A finding the report names and the record does not is lost with the report.

After the readiness table the report names the rendered findings (**Output routing**): one table, release scope before pre-existing, most severe first, its State column giving open, the running fix, the quoted waiver or the evidence. Pre-existing rows never count for the verdict. Close with the two-row `Findings` table from `SKILL.md` §Release finding scope.

Every finding needs explicit location, severity, action — matches structured output format of `notes` and `changelog` modes.

### Phase 2a: Codex adversarial audit (if available)

Checklist checks above (version/docs/CVE/deprecation) are static and can't catch semantic gaps — e.g. a public example contradicting the release's own behavior change, or a migration note describing the wrong version. When Codex is installed, dispatch it as an independent adversarial pass over the same `RANGE`. It needs no gather output, so it starts in the fan-out response and is joined before the verdict.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
GH_STATE=0
if REMOTES=$(git remote 2>/dev/null) && [ -z "$REMOTES" ]; then
    GH_STATE=not-applicable
elif gh auth status >/dev/null 2>&1; then  # timeout: 15000
    GH_STATE=1
fi
CODEX_STATUS=$(python -I "$PLUGIN_ROOT/bin/check_bridge.py" --status 2>/dev/null || echo "absent")  # timeout: 5000
_CR=$'\r'; CODEX_STATUS=${CODEX_STATUS%$_CR}  # native Windows Python ends the line with CR, which command substitution keeps
if [ "$CODEX_STATUS" = "available" ]; then CODEX_AVAILABLE=1; echo "bridge@borda-ai-rig available"; else CODEX_AVAILABLE=0; echo "⚠ bridge@borda-ai-rig is ${CODEX_STATUS} — skipping adversarial audit pass"; fi
echo "GH_STATE=$GH_STATE CODEX_AVAILABLE=$CODEX_AVAILABLE"
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
# Codex procedure loads only when the pass can run; if, not &&: block exits 0 when it skips
if [ "$CODEX_AVAILABLE" = 1 ] && [ "$GH_STATE" != 0 ]; then python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/modes/audit-codex.md"; fi  # timeout: 5000
```

> loads: modes/audit-codex.md

`CODEX_AVAILABLE=0` → skip this phase entirely, no finding added.

`CODEX_AVAILABLE=1` with either `GH_STATE=1` or `GH_STATE=not-applicable` → the block above has just printed `modes/audit-codex.md` (run-path block, partition brief, runner spawn, runner-result handling, Provider stop record, findings merge): follow it. `GH_STATE=0` prints nothing and spawns nothing (Execution order).

The procedure left context before the join (a compaction) → what to run depends on whether this invocation already spawned a Codex wave runner:

- No runner spawned yet → re-run the preflight block above; it is side-effect free.
- A runner was spawned → run the reload block below, never the preflight. Bridge availability decides only whether a pass starts; a pass already dispatched is collected and merged even when the bridge has gone away since, or its findings would drop out of the verdict. The block prints the procedure and this run's paths from the `release-codex-run-${CSID}` sentinel:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
IFS= read -r CODEX_RUN_DIR < "${TMPDIR:-/tmp}/release-codex-run-${CSID}" 2>/dev/null || CODEX_RUN_DIR=""
[ -n "$CODEX_RUN_DIR" ] || { echo "! BLOCKED — Codex run directory not recorded; Codex row: ⚠ not completed (run-dir-lost)"; exit 1; }
_WATCH="${TMPDIR:-/tmp}/release-setup-${CSID}/agent-watch-codex-audit.tsv"
# Each continuation replaces the watch row. Only collect that runner's file in this run.
_LIMIT=""; _CR=$'\r'; _RUNNER_RE='^codex-audit-waves(-[1-9][0-9]*)?$'
[ -f "$_WATCH" ] && [ ! -L "$_WATCH" ] &&
    { IFS=$'\t' read -r _RUNNER ADVERSARIAL_AUDIT_FILE _LIMIT < "$_WATCH" || [ -n "$_LIMIT" ]; } &&
    [ "${_LIMIT%$_CR}" = 7200 ] &&
    [[ "$_RUNNER" =~ $_RUNNER_RE ]] &&
    [ "$ADVERSARIAL_AUDIT_FILE" = "$CODEX_RUN_DIR/codex-audit${_RUNNER#codex-audit-waves}.md" ] ||
    { echo "! BLOCKED — current Codex audit watch missing or inconsistent; Codex row: ⚠ not completed (watch-lost)"; exit 1; }
echo "PARTITION_FILE=$CODEX_RUN_DIR/partition.json"
echo "ADVERSARIAL_AUDIT_FILE=$ADVERSARIAL_AUDIT_FILE"
echo "ADVERSARIAL_PARTIAL_FILE=$CODEX_RUN_DIR/codex-partial.md"
echo "ADVERSARIAL_TIMEOUT_FILE=$CODEX_RUN_DIR/codex-audit-timeout.md"
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/modes/audit-codex.md" || exit $?  # timeout: 5000
```

After the reload, continue at **Runner result** with those paths; never run the run-path block again, which would start a second pass in a fresh directory.

### Output routing

Write full report to `.reports/release/$BRANCH-$DATE.md` (create dir with `mkdir -p .reports/release` if needed; path already exists → append counter suffix `-2`, `-3`, never overwrite) — **not** `.temp/`. Overrides quality-gates default `.temp/output-...` path. Include any warning from the Pinned-head check in the report above the readiness table.

**Findings table** — `table --out '<report path without .md>-findings.md'`; the report's **Findings summary** links that file. Run it again whenever a state changed, always before the final reply. Then `note 'report=<report path>'`. No record → the table stands in the report itself, columns `| # | Class | Severity | Issue | Location | Sources | Evidence | State |`.

**Final HEAD check** — after writing the report or at any early stop after the range was pinned, run the **Pinned-head check** before replying, after the join when agents were spawned. Keep earlier warnings even if HEAD has since moved back. If the check adds a warning and this invocation wrote a report, add it above that report's readiness table once, then recheck as the final tool call. Copy every distinct warning into the final reply above the readiness table (or above the verdict if there is no table). Print the executive summary and verdict per quality-gates rules.

### Triage

One question, once, after the report is written and before any write of the release, for both callers. `prepare` first settles its BLOCKED stop and its breaking-change gate (`modes/prepare.md` Phase 1), then runs this, then goes on with Phase 2. After an early stop → skip it. With nothing to list → ask nothing, but still `note 'triage=none'`: only that note ends the round. `note 'next_step=Triage'` first.

**Listed**: every open release-scope finding of `medium` or above that is not under way. None → no question: record the rest, `note 'triage=none'` and say so in the reply. With `ROUND=closing` these are the ones an earlier round left open and new `critical` or `high` ones; name the `LATE=` ones in the reply, never here. Pre-existing findings are not listed one by one: the question gives their count by severity, names the `critical` and `high` ones, and points to the findings table; `Resolve all` or an ID the user types picks them. Not listed, because another step settles them: a symbol answered `Proceed as breaking` (counts as `user-waived`), unless a `fix only` source shares its row. Preparation items and release texts are no findings and never appear in the question. Marks, which the question names beside the ID because a fix alone does not close these. A mark describes the finding and permits nothing: only a resolve answer lets any step fix one, and `prepare` fixes only what a `LEAD=` line names:

| Mark | Finding | Resolve | Waive (`prepare` only) |
| -- | -- | -- | -- |
| `fix only` | a required gate failure caused by a file | yes; stays open until the same workflow and event pass on the final release head | never |
| `prepare writes it` | an already-released commit listed in the changelog Phase 2b stamps | that `prepare` step fixes and re-checks it | yes |
| `your action` | a required gate failure that only needs a rerun; version stamps that disagree; dirty working tree; open blocking issue; a review verdict that publishes no findings; a recorded finding whose withheld details this machine does not have | no: only the user closes it, it stays open | yes, except a required gate failure |
| `breaking: prepare asks` | an audit on its own only: a breaking change without an acceptable cause (Phase 1c) | only when the answer names its ID, then through a deprecation | the approval belongs to `prepare` |

**PR targets** — only with a record; before the question, whether a fix could land and where its PR could go:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT=""
IFS= read -r BRANCH_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH_REF" 2>/dev/null || BRANCH_REF=""
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
END_SHA="${RANGE##*..}"
[ -n "$REPO_ROOT" ] && [ -n "$BRANCH_REF" ] && [ -n "$END_SHA" ] || { echo "! BLOCKED — release state missing; offer no fix"; exit 1; }
# a refusal is content for the question, not a stop
python -I "$PLUGIN_ROOT/bin/release_fix_plan.py" checkout --end "$END_SHA" --branch "$BRANCH_REF" --repo-root "$REPO_ROOT" || echo "CHECKOUT=refused"  # timeout: 30000
python -I "$PLUGIN_ROOT/bin/release_fix_plan.py" targets --end "$END_SHA" --branch "$BRANCH_REF" --repo-root "$REPO_ROOT" || echo "TARGETS=none"  # timeout: 180000
```

- `! BLOCKED` lines before `CHECKOUT=refused` go into the question text with what to clear. The choices stay, since landing comes later. Exception: `primary checkout unavailable` → no worktree can be made here, so leave out both resolve options and name the reason.
- `REPO=` is the `gh --repo` value, `REMOTE=` the Git remote. Each tab-separated `TARGET=<branch> <fork sha> <release commits since the fork> <kind>` is a branch the fix PRs could go to: `default`, `release` (the release branch itself) or `closer` (the release forked from it more recently). `TARGETS=none` → offer no PR route and give the printed reason. `MORE=<names>`: branches just as close that are not listed, or that older ones were not compared. Never infer a target from a tag or a branch name.

**Settle first** — listed findings in a `SETTLE=` file, or caused by a fix of this release (**Start** item 2 asks about one that `Resolve all` or a typed ID picks later), get their own call before the main one, only when there are any: header `release-settle`, one question per file or cause, four per call, further calls for the rest. The question names the findings, the earlier fixes and the change of this release behind them. No answer → the finding stays open, and nothing patches it.

| Option | Offered to | Saved as | Next |
| -- | -- | -- | -- |
| `Revert the change` (recommended in a patch release) | both, with a record and a usable checkout | `open`, selected | a resolve answer: a package takes the causing change, its later fixes and their tests out. The changelog entry goes once the release branch holds the revert: in Phase 2b when it landed before this audit, otherwise in the **Artifact refresh** |
| `One more fix` | the same | `open`, selected | a resolve answer: an ordinary package |
| `Next release` | both | `deferred` with the literal answer | nothing in this release |
| `State the limit` | `prepare` | `waived` with the literal answer | the release texts name the limit |

A `fix only` finding is offered neither `Next release` nor `State the limit`. A free-text answer counts for the IDs it names.

**Propose groups** — after **Settle first**, before the main call, only when a resolve option or a settle answer selects something. The user picks a route by these groups, and **Start** builds from them.

- Group every finding `Resolve all` would fix, plus those a settle answer selected. Leave out what no package takes: `your action`, `breaking: prepare asks`, a finding fixed only in a file a `prepare` step writes, one whose file an outstanding fix owns.
- Same root cause, same files or an import between them → same group. No file in two groups; at most 4. One slug per group, none that a `PACKAGE=` or `DROPPED=` line uses. Unpatched vulnerability (a `private` finding): own group where files allow, slug = its ID in lower case (`r3`), shown as ID and severity only.
- `Resolve release scope` = the same groups without the pre-existing findings; an empty group is gone. Name a class in words: an ID keeps its letter when its class changes.
- Write `proposal.json` in the printed `RECORD=` directory with the Write tool (`Read` it first when an earlier run left one), so the split survives a compaction while the question waits: `{"groups": [{"slug": "loader-errors", "findings": ["R1", "R4"], "files": ["src/loader.py"]}]}`.

Print the `table` output of the listed findings once as the last text before the main call. Then one `AskUserQuestion` call with up to three questions; a settle answer that resolves something makes questions 2 and 3 due even with nothing left for question 1:

1. Header `release-triage`. Question text, one short line each: open count by severity per class; `→ <findings table path>`; the listed IDs with their marks; a few words on each `critical` one; what no fix closes and who does; what `CHECKOUT=refused` needs cleared; last what to do with them. Options, leaving out a resolve option that would select nothing or the same IDs as the other, and both without a record. Only `Record only` left → no question 1: record, `note 'triage=Record only'` and say so in the reply. Findings of the `release-settle` question above are never part of a resolve option. A Codex pass that will stay due (Execution order, step 6) → say which part of the release nobody read: the one round ends with this answer. Options:

   | Option | Offered to | Effect |
   | -- | -- | -- |
   | `Record only` | an audit on its own; `prepare` when no resolve option is left, and instead of the next option when no listed finding can be waived | nothing is fixed and nothing is waived: release-scope findings stay open until `prepare` asks about waivers, pre-existing ones are deferred |
   | `Waive and record all` | `prepare` | a finding waiver for every waivable release-scope ID (quote the answer in each row, state `user-waived`); pre-existing ones are deferred |
   | `Resolve release scope` | both | fix the release-scope ones in parallel workers; pre-existing ones are deferred |
   | `Resolve all` | both | the same for both classes |
   | `Stop` | `prepare` | the BLOCKED stop: no fix started, no release file written; fixes landed before this audit stay on the branch, and the reply names them; resolve, then rerun |

   Both resolve descriptions name the IDs they fix, and say that this commits on separate fix branches now and lands the checked fixes on the release branch later, by cherry-pick or merge (`modes/resolve-findings.md` **Land**): at the Fix join of this `prepare`, or with the next `prepare` after an audit on its own.

2. Header `release-fix-route`. Ask it only beside a resolve option or after a settle answer that resolves something, and with a printed `TARGET`; otherwise the route is in place and the resolve descriptions say so. Ignore its answer unless something is to be resolved. Question text, at most 6 lines, every finding by ID with a few words, never by a nickname alone; over the question cap → keep every ID, cut words:

   - Scope line, in this order, an empty part left out: IDs a settle answer already selected (fixed in any case); IDs `Resolve release scope` fixes; IDs only `Resolve all` adds.
   - Two or more groups → one line each, `PR <n> <slug>: <ID> <few words>, …`, a pre-existing one marked `(Resolve all only)` unless a settle answer selected it. One group → no group line, the scope line carries the words.
   - Last line: "Where should these fixes land?"; no settle answer selected anything → "Where should fixes land, if you resolve any?".

   Options:

   - `In place` — `prepare` adds the fix commits, one per listed group, to the release branch; no pull request.
   - `One PR` — all of them on one branch from the release's fork point, without release preparation; you approve the push and the PR, and merge it.
   - `Focused PRs` — the same, one PR per listed group; its description gives the number of PRs, and the number without the `Resolve all` additions when that differs. Left out with fewer than two groups.

   A single `TARGET` line → both PR options name that branch, and the `MORE=` names a typed answer can choose instead. It is the release branch itself → they also say: merging back can bring other commits that branch gained, which this audit did not cover.

3. Header `release-fix-target`, "Which branch should the fix PRs go to?" Ask it only beside question 2 and with more than one `TARGET` line. Its question text says that the answer counts only for a PR route. One option per candidate: the branch, its fork point and the release commits since. A `MORE=` line → the question names it, and that the user can type a branch. The `release` one also says that merging back can bring other commits it gained, which this audit did not cover; from every other one `prepare` copies only the verified fix commits, and a PR that changes in review is yours to bring in.

Read the answers:

- A free-text answer waives (`prepare` only) or selects only the IDs it names; no answer names none and is noted as `triage=unanswered`. Every other listed finding stays open and unanswered, except a pre-existing one after an answer that leaves it out: deferred.
- Resolve chosen → a route or, for a PR route, a target that was asked and left unanswered is asked once more; still none → start no fix, the selected findings are unanswered. A question that was not asked is never repeated: its default above holds.
- A typed route answer may regroup IDs: apply the split to the route it names (none named → the route is unanswered) and write it to `proposal.json`. IDs whose split breaks **Propose groups** keep their shown group; say why in the next reply.
- A free-text target counts when `git ls-remote --exit-code --heads '<REMOTE>' 'refs/heads/<branch>'` exits 0; otherwise it is unanswered.
- `prepare`: a `critical` release-scope finding left neither waived, selected nor answered `Next release`, other than a required gate failure → the **Release-scope stop question** (`modes/prepare.md` Phase 1) before any write.

**Save the answer** before anything acts on it, and before a further question: first the rows, then `note 'triage=<option, or typed>' 'selected=<IDs to resolve, or none>' 'next_step=<what follows>'`, so a saved answer never lacks its rows or its selection. Every answer, `Record only` included:

- `Waive and record all` → every waivable release-scope ID `waived` with the literal answer, pre-existing ones `deferred`.
- `Record only` → pre-existing ones `deferred`; release-scope ones stay `open`.
- A resolve answer, `Revert the change` and `One more fix` included → selected ones stay `open`, unselected pre-existing ones `deferred`; once the route and target are known, `note 'next_step=Start' 'route=<route>' 'target=<branch>' 'remote=<REMOTE>' 'repo=<REPO>'`.
- `Stop` → nothing changes. `note 'next_step=Stop'`.
- Free text → the same, for the IDs it names.

**After the answer** — a resolve answer: load the **Fix procedure** and follow its **Start**. `Stop` → the BLOCKED stop. Then, for every other answer or with nothing to ask, `prepare` notes its next step and goes on (`modes/prepare.md` Phase 1, "While fixes are out"). An audit on its own:

1. Workers out → `note 'next_step=Collect'`, reply with the report path, what is being fixed and that the audit is not finished, then end the turn. That reply carries no `verdict:` line.
2. A worker notified → `show` and the procedure's **Steps**, until `GATE` is no longer `work`; others still out → end the turn again.
3. Render the findings table again, run `show --offline`, then `close`, then the **Final HEAD check**, and give the final reply. It adds to the readiness table and the findings: each fix with its IDs, state, branch, worktree and PR; a PR the user still has to open, with its commands; the `LEAD=` findings, which `prepare` fixes in the file it writes; the record path, which nothing sweeps; and the next command. `/oss:release prepare <version>` lands verified in-place fixes before its own audit; a fix PR has to be merged first. The verdict is not ready while a release-scope finding is open, a verified fix that has not landed included.

### Verdict line (mandatory final output)

Print exactly one verdict line immediately before `## Confidence` block so callers (e.g. `prepare` Phase 1) can pattern-match without parsing prose:

Only open release-scope findings of `medium` or above count, one with a fix under way included; resolved, deferred and user-waived findings do not, and pre-existing findings never do (`SKILL.md` §Release finding scope). A required gate failure (a failing required CI run on the release head) always counts as open: no waiver clears it.

- `verdict: READY` — every mandatory check complete, no open release-scope finding of `medium` or above and no failed required gate
- `verdict: NEEDS_ATTENTION` — one or more open release-scope findings of `medium` or above, or a failed required gate, none CRITICAL
- `verdict: BLOCKED` — one or more open CRITICAL release-scope findings (also written when readiness checks cannot complete; an incomplete or provider-stopped Codex pass is not one of them and never changes the verdict)

End response with `## Confidence` block per CLAUDE.md output standards.
