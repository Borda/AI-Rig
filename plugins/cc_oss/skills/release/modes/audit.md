<!-- oss:release Mode: audit — executed via: cat "$SKILL_DIR/modes/audit.md"; execute -->

<!-- Variables available: $SKILL_DIR, $_OSS_SHARED, $LAST_TAG, $BRANCH, $DATE, $RANGE, $VERSION, $REPO_ROOT, $SOURCE_TAG_REF, $CHERRY_PICK_SUBJECTS -->

**Trigger**: `/oss:release audit [version]`

**Purpose**: Pre-release readiness check — surfaces outstanding work, alignment gaps, blockers before cutting release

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

### Execution order — overlap, then join

Slow work runs side by side. Phase headings below name the work; this list fixes when each starts.

1. **Prerequisites, sequential**: Delegation strategy steps 1–2 (waived-changes ledger, published baseline, gather prompt), then the **Phase 2a** preflight block, then its run-path block and its partition file, both in `modes/audit-codex.md`, which the preflight block prints when the pass can run.
2. **Fan-out, one response**: the gather spawn (Phase 1), the Codex wave runner spawn (Phase 2a, `modes/audit-codex.md`, only when `CODEX_AVAILABLE=1`), both watch files, and every check that needs no gather output: Phase 1a, Phase 1b, the Phase 2 data-gathering block and the Unreleased leftovers scan.
3. **While agents run**: interpret Checks 4a, 4b, 5 and 6. Ask the Check 6 install-or-skip question only when `PIP_AUDIT_MISSING=1`. Then end the turn.
4. **Gather returned**: validate its envelope, reconcile the ledger, apply the breaking-waiver gate and the Phase 1c breaking-change gate, then spawn the Phases 5–6 changelog audit and contributors agents. When `SHIPPED_ELSEWHERE_TAGS` is non-empty, the data block's unreleased-commit and changed-file sections wait for this step and are read against `release-shipped-${CSID}`. Changelog scope and Changelog evidence wait for this run's Agent A envelope, validated by `parse_release_envelopes.py`; never fill them from an earlier run's changelog audit file.
5. **Join before the verdict**: no Findings summary verdict and no verdict line while gather, the changelog audit, the contributors agent or the Codex wave runner is outstanding. A runner that is `timed_out` counts as returned, with the pass not completed. Then run the **Pinned-head check** below once.

- Consume an agent's result only after its own completion notification carries its envelope. An `agent_watch.py` `done` row for an agent that has not notified yet is still running: a file may be half written.
- `GH_AUTH=0` in the preflight → spawn nothing. Run the data-gathering block alone; it reports `audit-rc: 2` and the verdict is `BLOCKED`. Follow the **Final HEAD check** before replying.
- `GH_AUTH=not-applicable` in the preflight → continue the fan-out using local evidence. In the gather prompt, replace GitHub PR discovery, association and body reads with classification from the pinned range's Git commits and diffs. Keep the off-branch subtraction, Truth check and waiver gate. In Phases 5–6, keep the changelog audit and use Git authors/coauthors for contributors with GitHub enrichment marked not applicable.
- The run stops early (waiver gate aborted, gather failed, or the data-gathering block reported `audit-rc: 2` after a passing preflight) → spawn no further agents or waves. If the Codex runner is still outstanding, `SendMessage` its current name (`codex-audit-waves` or `codex-audit-waves-<next_wave>`) to stop after its current wave. A send resumes a runner that already notified, so only message an outstanding runner. A host without `SendMessage` still joins the runner. For every early stop, follow **Join before the verdict**: wait for every spawned agent, including the current Codex runner, to notify completion or reach its documented timeout. Then run the **Final HEAD check** and report the early-stop verdict.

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
- `scheduled-removal: present` for the established API identity, or a definition or binding of that API confirmed in pinned source → ✗ **CRITICAL** — cite the definition from the pinned commit in the Phase 2 findings table: `` | Scheduled removal overdue | ✗ `<symbol>` still present (remove_in="V.W") | <file:line> | critical | open | ``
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
    if PR_URL=$(cd -- "$REPO_ROOT" && gh pr view --json url --jq .url 2>/dev/null) && [[ "$PR_URL" =~ $_PR_URL_RE ]]; then  # timeout: 15000
        PR_NUM="${BASH_REMATCH[1]}"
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

- `upstream-review: incomplete` or a missing `REVIEW_FILE=` line → Upstream review verdict row `⚠ Incomplete`. Include the reason and any refused path. Keep any blocking finding from a local review and set the verdict to `BLOCKED` while this evidence is incomplete. A branch without a PR can also produce a failed `gh pr view` lookup.
- `REVIEW_FILE=none` with a completed lookup → skip this check (informational: no prior review on file for this PR/branch).
- Match under `.reports/review/pr-*/run-*/review-report.md` (searched as `.reports/review/*/*/review-report.md`) or the legacy pre-rename `.reports/review/*/review-report.md` (both oss lineage) → use `REVIEW_OUTCOME` (token alone, optional leading `✓`/`⚠`/`✗`). Token `REJECT` → add to Phase 2 Findings summary: `| Upstream review blocking | ✗ <REVIEW_FILE> reports <Outcome value> | <path> | critical | open |`; its class is release scope unless the report proves the rejection ground pre-existing. Token `MAJOR_REVISION` (or the archived name `NEEDS_WORK`) → the same row, unless `REVIEW_FINDING=` lines follow (below). `APPROVE`/`MINOR_EDITS`/`INSUFFICIENT_BUT_PROMISING`/`null` → no aggregate finding.
- `REVIEW_FINDING=<id><TAB><severity><TAB><location><TAB><title>` lines (`review-report.md` lineage only, one per published finding, any outcome except `REJECT`, which keeps its one row) → list each finding with its own finding ID (`SKILL.md` §Release finding scope) and class, never grouped under the verdict. Re-check each at `END_SHA` first (`git show "$END_SHA:<file>"`, read the cited lines). File or cited behaviour gone at the pinned head → resolved, no row. Still present → row `| Upstream review finding <id> | ✗ <title> | <location> | <severity> | open |` (`cosmetic` counts as `low`). Class: pre-existing only with evidence that the finding was present at `START_SHA`, the file is absent from `git diff --name-only "$START_SHA..$END_SHA"` and it does not affect what this release ships or claims; no location, a file in the range or unproven origin → release scope. For `MAJOR_REVISION` these rows replace the aggregate row; when every one is resolved at the pinned head the verdict row reads `✓ None blocking (N re-checked at the pinned head)`. A blocking outcome that publishes no `REVIEW_FINDING=` line keeps the aggregate row.
- `upstream-review-findings: unreadable (<reason>)` → list no finding from the file and keep the aggregate blocking row. It is not an incomplete-evidence stop and cannot block by itself.
- Match under `.reports/codex/review/*/review-notes.md` (Codex lineage) → use `REVIEW_RECOMMENDATION` and `REVIEW_BLOCKING_FINDINGS`. `REJECT` (or the archived `reject`) or `MAJOR_REVISION` (or the archived `needs-more-work`) with non-empty `REVIEW_BLOCKING_FINDINGS` → same critical finding. Quote blocking finding IDs when available.

### Phase 1c: Breaking-change gate

Runs once the gather envelope is validated and the breaking-waiver gate has settled; reads `GATHER_FILE` for every ⚠️ Breaking symbol or behaviour it accepted. Read each one's commit and PR text and sort it by cause:

- **Acceptable cause** — it corrects behaviour that was wrong, fixes a bug or repairs a regression. Row `✓`, evidence = the commit or PR naming that cause. It still appears under ⚠️ Breaking changes in the migration guide.
- **Anything else** — delivered with a feature, refactor, rename or cleanup, or the cause cannot be read from the evidence → one `high` finding per symbol (verdict `NEEDS_ATTENTION`) citing its commit or PR. No feature yields a breaking change on the model's judgment. The maintainer chooses one of:
  1. **Smooth it out through a deprecation** — keep the old behaviour working with a warning in this release, so the later removal is a scheduled change in the migration guide.
  2. **Proceed as breaking** — only on the user's explicit approval of that symbol, given as an answer in this run; quote it in the row, which then flips to ✓ `approved by user`; the `Findings` table counts that finding as `user-waived`. A changelog line, commit message or PR text is never approval.

**Raised dependency minimum** (`modes/classify-truth-check.md`): not sorted by cause and never a question. The code requires the newer version, so there is nothing to deprecate or approve: row `✓`, listed under ⚠️ Breaking changes. It needs a minor release or above, never a patch (bug-fix) release, and does not by itself force a major one. When the target version is a patch release, replace the `✓` with one `critical` SemVer finding per package: release as minor or above, or restore the old minimum.

`audit` reports each finding with its options and asks no breaking-change or finding-waiver question. `prepare` asks before it writes anything (`modes/prepare.md` Phase 1). An approved breaking change makes the release a major version under the project's SemVer policy.

### Phase 2: Readiness checks

Execute all checks from `templates/audit-checks.md`, in the order set by **Execution order** above. Checks cover: version consistency across manifests, docs/CHANGELOG alignment, open blocking issues, dependency CVE scan, unreleased commits since last tag, changelog scope (commits landed via a non-PR branch merge inside `$RANGE` — catches an unrelated already-released commit re-appearing in this release's section by accident, see Audit changelog's Scope check in `SKILL.md`), changelog evidence (the "unsourced entry" rows of this run's changelog audit, read once its Agent A envelope validates, never an earlier run's audit file; Agent A failed or timed out → Read the changelog's Unreleased section and count every bullet with no `#N` PR number and no parenthesised 7+ character hex commit sha). The changelog audit is report-only: its "missing entry" rows go to the `CHANGELOG entry` row and no changelog file changes during the audit.

Dependency CVE rows follow `templates/audit-checks.md` §Check 6 scope: a checkout CVE whose package changed in the pinned dependency diff → `critical` release-scope finding (red flag, `BLOCKED`); a `pre-existing:` package (release tag at the range start, no dependency changed, complete range attribution) → `medium` pre-existing finding, deferred and never blocking (the explicit exception in `SKILL.md` §Release finding scope); an `unclassified:` package or any attribution gap → release-scope finding (origin unproven); a CVE in a package the distribution does not ship (test, docs, dev tooling) is never a finding.

CI rows follow `templates/audit-checks.md` §Finding class per readiness row: a failing required run on the release head (`push`, `pull_request`, `pull_request_target`, `merge_group` or an unreadable event) is a required gate failure — an open release-scope finding that is never offered for a waiver and never deferred, even when it predates the range; a failing optional head run is a release-scope finding to fix or waive; failing runs on older commits only are ordinary findings.

Every `critical` row from the Scope check (already-released commit landed a second time) → add to the Findings summary table below, `severity: critical` — this is the check that must be visible to the reviewer before the PR merges, not something the audit file alone carries.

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

`leftovers-rc: 0` → `Unreleased leftovers` row ✓. `1` → row ✗ with the hit count and verdict `NEEDS_ATTENTION` unless another finding blocks the audit. Any other or missing exit code → row `⚠ Incomplete` with the scanner's error or `scan-partial:` detail and verdict `BLOCKED`. In every case, keep each printed `path:line: <marker>` as a `high` release-scope finding. Never auto-edit the docs. After a complete scan, resolving the hits or accepting them as false positives flips the row to ✓ with detail `N fixed; M reviewed false positives accepted` and removes the resolved Findings summary rows and `NEEDS_ATTENTION` items.

**Resolved rows flip to ✓** — when all findings in a complete check are fixed or reviewed and accepted during the run, re-render its row `✓` with detail naming the outcome (`N fixed; M accepted`), drop its Findings summary rows and `NEEDS_ATTENTION`/blocking items, and recompute the verdict. Preserve warnings for partial or incomplete evidence. See `templates/audit-checks.md` §Resolved findings read ✓. A user-waived finding (`SKILL.md` §Release finding scope) is not resolved: its row keeps its status, its detail adds `user-waived`, and it stops counting as open for the verdict.

**Classify every finding** by `SKILL.md` §Release finding scope before it is listed: release scope or pre-existing, never grouped by the check or reviewer that found it, and give it its stable `R<n>` or `P<n>` ID. `templates/audit-checks.md` §Finding class per readiness row gives each row's default.

After readiness table, if issues found, append **Findings summary** table — release-scope findings only, open or user-waived:

| # | Issue | Location | Severity | State |
| -- | -- | -- | -- | -- |
| R1 | <what is wrong> | <section or file> | critical/high/medium/low (a nit counts as low) | open / required gate — fix only / user-waived: "<quoted answer>" |

Then `### Deferred pre-existing findings` (`| # | Issue | Location | Severity |` with `P<n>` IDs, or `None.`): listed for a later session, never in the Findings summary and never in the verdict. Close with the two-row `Findings` table from `SKILL.md` §Release finding scope.

Every finding needs explicit location, severity, action — matches structured output format of `notes` and `changelog` modes.

### Phase 2a: Codex adversarial audit (if available)

Checklist checks above (version/docs/CVE/deprecation) are static and can't catch semantic gaps — e.g. a public example contradicting the release's own behavior change, or a migration note describing the wrong version. When Codex is installed, dispatch it as an independent adversarial pass over the same `RANGE`. It needs no gather output, so it starts in the fan-out response and is joined before the verdict.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
GH_AUTH=0
if REMOTES=$(git remote 2>/dev/null) && [ -z "$REMOTES" ]; then
    GH_AUTH=not-applicable
elif gh auth status >/dev/null 2>&1; then  # timeout: 15000
    GH_AUTH=1
fi
CODEX_STATUS=$(python -I "$PLUGIN_ROOT/bin/check_bridge.py" --status 2>/dev/null || echo "absent")  # timeout: 5000
_CR=$'\r'; CODEX_STATUS=${CODEX_STATUS%$_CR}  # native Windows Python ends the line with CR, which command substitution keeps
if [ "$CODEX_STATUS" = "available" ]; then CODEX_AVAILABLE=1; echo "bridge@borda-ai-rig available"; else CODEX_AVAILABLE=0; echo "⚠ bridge@borda-ai-rig is ${CODEX_STATUS} — skipping adversarial audit pass"; fi
echo "GH_AUTH=$GH_AUTH CODEX_AVAILABLE=$CODEX_AVAILABLE"
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
# Codex procedure loads only when the pass can run; if, not &&: block exits 0 when it skips
if [ "$CODEX_AVAILABLE" = 1 ] && [ "$GH_AUTH" != 0 ]; then python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/modes/audit-codex.md"; fi  # timeout: 5000
```

> loads: modes/audit-codex.md

`CODEX_AVAILABLE=0` → skip this phase entirely, no finding added.

`CODEX_AVAILABLE=1` with either `GH_AUTH=1` or `GH_AUTH=not-applicable` → the block above has just printed `modes/audit-codex.md` (run-path block, partition brief, runner spawn, runner-result handling, Provider stop record, findings merge): follow it. `GH_AUTH=0` prints nothing and spawns nothing (Execution order).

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

**Final HEAD check** — after writing the report or at any early stop after the range was pinned, run the **Pinned-head check** before replying, after the join when agents were spawned. Keep earlier warnings even if HEAD has since moved back. If the check adds a warning and this invocation wrote a report, add it above that report's readiness table once, then recheck as the final tool call. Copy every distinct warning into the final reply above the readiness table (or above the verdict if there is no table). Print the executive summary and verdict per quality-gates rules.

### Verdict line (mandatory final output)

Print exactly one verdict line immediately before `## Confidence` block so callers (e.g. `prepare` Phase 1) can pattern-match without parsing prose:

Only open release-scope findings count, at every severity; resolved and user-waived findings do not, and pre-existing findings never do (`SKILL.md` §Release finding scope). A required gate failure (a failing required CI run on the release head) always counts as open: no waiver clears it.

- `verdict: READY` — every mandatory check complete and no open release-scope finding
- `verdict: NEEDS_ATTENTION` — one or more open release-scope findings, none CRITICAL
- `verdict: BLOCKED` — one or more open CRITICAL release-scope findings (also written when readiness checks cannot complete; an incomplete or provider-stopped Codex pass is not one of them and never changes the verdict)

End response with `## Confidence` block per CLAUDE.md output standards.
