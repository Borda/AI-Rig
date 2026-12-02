<!-- oss:release Mode: audit — executed via: cat "$SKILL_DIR/modes/audit.md"; execute -->

<!-- Variables available: $SKILL_DIR, $_OSS_SHARED, $LAST_TAG, $BRANCH, $DATE, $RANGE, $VERSION, $REPO_ROOT, $SOURCE_TAG_REF, $CHERRY_PICK_SUBJECTS -->

**Trigger**: `/oss:release audit [version]`

**Purpose**: Pre-release readiness check — surfaces outstanding work, alignment gaps, blockers before cutting release

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r LAST_TAG < "${TMPDIR:-/tmp}/release-setup-${CSID}/LAST_TAG" 2>/dev/null || LAST_TAG=""
IFS= read -r SOURCE_TAG_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/SOURCE_TAG_REF" 2>/dev/null || SOURCE_TAG_REF=""
IFS= read -r REST < "${TMPDIR:-/tmp}/release-rest-${CSID}" 2>/dev/null || REST=""
# audit mode: REST = optional version token (not range); RANGE defaults to LAST_TAG..HEAD
TARGET="${REST%% *}"; case "$TARGET" in --*) TARGET="";; esac
echo "$TARGET" > "${TMPDIR:-/tmp}/release-audit-target-${CSID}"
RANGE="${RANGE:-$LAST_TAG..HEAD}"
case "$RANGE" in ..*) echo "! BLOCKED — release range base unresolved (LAST_TAG empty)" >&2; exit 1;; esac
RELEASE_MODE="linear"; PENDING_CHERRY_PICKS=0
# subjects file is multi-line; a line-read keeps only the first
[ -n "$SOURCE_TAG_REF" ] && RELEASE_MODE="stable-branch" && PENDING_CHERRY_PICKS=$(grep -c . "${TMPDIR:-/tmp}/release-setup-${CSID}/CHERRY_PICK_SUBJECTS" 2>/dev/null || true)
echo "release mode: $RELEASE_MODE (source=$SOURCE_TAG_REF, pending=${PENDING_CHERRY_PICKS:-0}, target=${TARGET:-none})"
```

### Phase 0: Release-model guardrail

`$RELEASE_MODE=stable-branch` (i.e. `$SOURCE_TAG_REF` non-empty) → HEAD does not descend from develop/main's tip; commits merged there after `$LAST_TAG` are **expected** to be absent from this branch unless their subject matches `$CHERRY_PICK_SUBJECTS`. Never diff this branch against `develop`/`main`/any non-ancestor branch and report the gap as blocking "drift" — that comparison assumes a linear model this branch isn't using. A PR or commit missing from HEAD in this mode is normal, not evidence of an accidental cut, and must never by itself produce a `critical`/`BLOCKED` finding.

The only legitimate cherry-pick-mode red flag is a **Truth check** hit (`modes/classify-truth-check.md`, run inside the Phase 1 gather subagent): a symbol referenced by an in-range commit (docstring, import, call site) but not defined anywhere in HEAD. That is a real dangling-reference bug — scope the finding to that specific commit/PR only. It is evidence that one commit is incomplete, never evidence that the whole selective cut was accidental — don't generalize a single dangling reference into a branch-wide divergence verdict.

`$RELEASE_MODE=linear` → this branch is a direct descendant of the branch it was cut from; standard fast-forward/ancestor expectations apply, and unexpected missing commits are worth investigating as `NEEDS_ATTENTION` (not automatically `BLOCKED` — confirm with the user before treating a gap as unintentional; branches get selectively rebased or filtered for reasons a diff alone can't show).

### Phase 1: Gather and explore changes

Use **Delegation strategy** above — spawn gather subagent for `$RANGE`, run gather/explore/validate phases, write findings to `GATHER_FILE`. Read returned JSON envelope only. Audit agent (Phase 2) reads `GATHER_FILE` directly — don't pull into main context.

### Phase 1a: Deprecation-removal check

Verify all APIs scheduled for removal at `$TARGET` absent from HEAD. Runs after gather, before readiness checks.

**Step 1** — find all scheduled removals from two sources (run in parallel):

```bash
# Source A: pyDeprecate remove_in= markers (includes deprecated_class, deprecated_instance)
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
git -C "$REPO_ROOT" grep -n 'remove_in=' HEAD -- '*.py' 2>/dev/null | grep -v '^\s*#'  # timeout: 5000

# Source B: CHANGELOG 🗑️ Deprecated entries — prior releases may name removal version in prose
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
CHANGELOG_FILE=$(python -I "$PLUGIN_ROOT/bin/resolve_changelog_file.py" --repo-root "${REPO_ROOT:-.}" --write-sentinel)  # timeout: 5000
[ -f "${REPO_ROOT:-.}/$CHANGELOG_FILE" ] && grep -n '🗑️\|Deprecated\|remove_in\|scheduled for removal\|will be removed' "${REPO_ROOT:-.}/$CHANGELOG_FILE" 2>/dev/null | head -60  # timeout: 3000
```

**Step 2** — for each `remove_in="V.W"` found, compare with `$TARGET`:

- Skip version comparison when `$TARGET` empty or `"next"` — report informational only
- OVERDUE = `remove_in ≤ $TARGET`:

```bash
# stdlib version parse — no packaging dep
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r TARGET < "${TMPDIR:-/tmp}/release-audit-target-${CSID}" 2>/dev/null || TARGET=""
python -I "$PLUGIN_ROOT/bin/compare_removal_version.py" "<remove_in_value>" "${TARGET:-0}"  # timeout: 5000
```

**Step 3** — for each OVERDUE item, check if old symbol still present in HEAD. Read 3-line context around `remove_in=` match to extract deprecated function or class name (typically decorated name 1–2 lines above), then:

```bash
# definition-level only — comments/docstrings may reference removed names
git -C "$REPO_ROOT" grep -n "^def <symbol>\|^class <symbol>\|    def <symbol>\|    class <symbol>" HEAD -- '*.py' 2>/dev/null  # timeout: 3000
```

**Outcomes per symbol**:

- Absent from HEAD → ✓ correctly removed
- Still present AND OVERDUE → ✗ **CRITICAL** — add to Phase 2 findings table as: `` | Scheduled removal overdue | ✗ `<symbol>` still present (remove_in="V.W") | <file:line> | critical | ``
- `$TARGET` not set → surface OVERDUE candidates as informational (`⚠ remove_in="V.W" scheduled but target version unknown`)

### Phase 1b: Upstream review verdict check

Verify no blocking `/oss:review` (or codex-lineage review) verdict already exists for the current branch before declaring readiness — closes the gap where `audit` re-derives blockers a prior review already found instead of surfacing them immediately as a pre-flight failure.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r BRANCH_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH_REF" 2>/dev/null || BRANCH_REF=""
PR_NUM=$(gh pr view --json number --jq .number 2>/dev/null || true)  # timeout: 15000
REVIEW_FILE=""
for F in .reports/review/*/review-report.md .reports/review/*/*/review-report.md .reports/codex/review/*/review-notes.md; do
    [ -f "$F" ] || continue
    # newest review that names this PR or branch — a newer review of another branch is no blocker here
    { [ -n "$PR_NUM" ] && grep -qE "^PR:[[:space:]]+#$PR_NUM[[:space:]]*$" "$F"; } || { [ -n "$BRANCH_REF" ] && grep -qF -- "$BRANCH_REF" "$F"; } || continue
    [ -z "$REVIEW_FILE" ] || [ "$F" -nt "$REVIEW_FILE" ] && REVIEW_FILE="$F"
done
echo "REVIEW_FILE=${REVIEW_FILE:-none}"
```

- `none` → skip this check (informational: no prior review on file for this PR/branch).
- Match under `.reports/review/pr-*/run-*/review-report.md` or the legacy pre-rename `.reports/review/*/review-report.md` (both oss lineage) → read its `Outcome:` YAML field (token alone, optional leading `✓`/`⚠`/`✗`). Token `MAJOR_REVISION` (or the archived name `NEEDS_WORK`) or `REJECT` → add to Phase 2 Findings summary: `| Upstream review blocking | ✗ <REVIEW_FILE> reports <Outcome value> | <path> | critical |`. `APPROVE`/`MINOR_EDITS`/`INSUFFICIENT_BUT_PROMISING`/`null` → no finding.
- Match under `.reports/codex/review/*/review-notes.md` (codex lineage) → grep `Recommendation:` / `Blocking findings:` lines. `MAJOR_REVISION` (or the archived `needs-more-work`) with non-empty `Blocking findings:` → same critical finding, quoting the blocking finding IDs.

### Phase 2: Readiness checks

Execute all checks from `templates/audit-checks.md`. Checks cover: version consistency across manifests, docs/CHANGELOG alignment, open blocking issues, dependency CVE scan, unreleased commits since last tag, changelog scope (commits landed via a non-PR branch merge inside `$RANGE` — catches an unrelated already-released commit re-appearing in this release's section by accident, see Audit changelog's Scope check in `SKILL.md`), changelog evidence (reuse the changelog audit's "unsourced entry" rows when that audit ran this session; otherwise Read the changelog's Unreleased section and count every bullet with no `#N` PR number and no parenthesised 7+ character hex commit sha).

Dependency CVE rows follow `templates/audit-checks.md` §Check 6 scope: a CVE new in `$RANGE` → `critical` finding (red flag, `BLOCKED`); a pre-existing CVE → `medium` warning only; a CVE in a package the distribution does not ship (test, docs, dev tooling) is never a finding.

Every `critical` row from the Scope check (already-released commit landed a second time) → add to the Findings summary table below, `severity: critical` — this is the check that must be visible to the reviewer before the PR merges, not something the audit file alone carries.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/templates/audit-checks.md"  # timeout: 5000
```

**Unreleased leftovers** — docs still calling shipped work unreleased (`unreleased`, `next release`, `coming soon`, `TBD` beside a version, `versionadded:: next`/newer-than-target, a changelog Unreleased section with entries once the target heading exists):

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r TARGET < "${TMPDIR:-/tmp}/release-audit-target-${CSID}" 2>/dev/null || TARGET=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
python -I "$PLUGIN_ROOT/bin/scan_unreleased_leftovers.py" --repo-root "$REPO_ROOT" ${TARGET:+--version "$TARGET"}; echo "leftovers-rc: $?"  # timeout: 60000
```

`leftovers-rc: 0` → `Unreleased leftovers` row ✓. `1` → row ✗ with the hit count; every printed `path:line: <marker>` row becomes its own Findings summary row, severity `high`, listed as a ✗ blocking item under `NEEDS_ATTENTION` (`BLOCKED` stays reserved for `critical`, so `prepare` continues past Phase 1 and its Phase 2c gate stops it after the changelog); never auto-edit the docs. `2` → row ⚠ with the scanner's error line. After hits are fixed or reviewed as false positives and the user accepts them, the row flips to ✓ with detail `N fixed; M reviewed false positives accepted` — never leave ⚠/✗ on a resolved row, and drop their Findings summary rows and `NEEDS_ATTENTION` items.

**Resolved rows flip to ✓ (every check row, not only leftovers)** — when a ⚠/✗ finding is fixed or reviewed and accepted during the run, re-render its row `✓` with detail naming the outcome (`N fixed; M accepted`), drop its Findings summary rows and `NEEDS_ATTENTION`/blocking items, and recompute the verdict. `⚠`/`✗` stay only for still-open findings. See `templates/audit-checks.md` §Resolved findings read ✓.

After readiness table, if issues found, append **Findings summary** table:

| # | Issue | Location | Severity |
| -- | -- | -- | -- |
| 1 | <what is wrong> | <section or file> | critical/high/medium/low |

Every finding needs explicit location, severity, action — matches structured output format of `notes` and `changelog` modes.

### Phase 2a: Codex adversarial audit (if available)

Checklist checks above (version/docs/CVE/deprecation) are static and can't catch semantic gaps — e.g. a public example contradicting the release's own behavior change, or a migration note describing the wrong version. When Codex is installed, dispatch it as an independent adversarial pass over the same `RANGE` before declaring a verdict.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
CODEX_STATUS=$(python -I "$PLUGIN_ROOT/bin/check_bridge.py" --status 2>/dev/null || echo "absent")  # timeout: 5000
if [ "$CODEX_STATUS" = "available" ]; then CODEX_AVAILABLE=1; echo "bridge@borda-ai-rig available"; else CODEX_AVAILABLE=0; echo "⚠ bridge@borda-ai-rig is ${CODEX_STATUS} — skipping adversarial audit pass"; fi
```

`CODEX_AVAILABLE=0` → skip this phase entirely, no finding added.

`CODEX_AVAILABLE=1` → the bridge partitions the range by changed lines, so the range is reviewed in bounded parts, however many it needs. Write `<PARTITION_FILE>` (`.temp/release-codex-partition-$BRANCH-$DATE.json`, expanded to a literal path) with the Write tool: one JSON object whose `range` is the literal `<RANGE>` (an `A..B` range; both ends must be plain revisions) and whose `task` is the brief below, with `<REPO_ROOT>` and `<TARGET>` expanded to literal values:

```text
Read-only adversarial release-readiness audit of one part of a release range. Working directory: <REPO_ROOT>. Target version: <TARGET or 'next'>. Treat every user-facing claim as wrong until proven correct by reading the actual source at HEAD.

Check specifically: (1) do public docs/examples touched or implied by this part still match current default behavior — not just changed files, but examples elsewhere in docs/ that call the same code path; (2) does the migration guide (if any) place new behavior under the correct version step, not backported into an earlier historical entry; (3) does the changelog/PR narrative account for every commit in range that touches this part's files, including ones bundled into another PR; (4) any new or changed optional dependency reaching a platform without a recorded review/disposition.

You are read-only and must not create files: return every finding in your result with its severity (critical, high, medium, low) and exact file:line evidence, plus your confidence.
```

```text
Skill(skill="bridge:review", args="--partition-file <PARTITION_FILE> --wave 1 --effort high --timeout-seconds 230")
```

The first envelope's `waves` is the number of calls the audit takes. Run `--wave 2` through `--wave <waves>` as separate calls one after another, never together, with the same file and options plus `--expect-digest <partition_digest of wave 1>`. A call refused for a changed partition means the range moved: start again at wave 1 once; a second refusal ends the pass as not completed, with the unreviewed groups named. A wave before the last reports `partial` by design; judge every wave by its own group rows.

`bridge:review` cannot write files, so the orchestrator persists the results: Write the returned findings of every wave (envelope findings, or the transcript at the bridge-reported artifact path), each with its group number, and the envelope's `skipped` paths as not line-reviewed (binary or `-diff` files such as lock files: check dependency changes in them with the static checklist), to `<ADVERSARIAL_AUDIT_FILE>` (`.temp/release-codex-audit-$BRANCH-$DATE.md`, expanded to a literal path) with the Write tool. The pass is complete only when every wave ran and every group of every wave has status `complete`. Any other outcome — a wave not run, a group that timed out, was blocked (including an output limit on an oversized file) or errored, or a `status=error` from the partition — → Write that status, its fault and the unreviewed groups (or the error text) there, keep the findings of groups that did complete, and report the pass as not completed, never as clean.

From the returned findings: every `critical`/`high` finding → add a row to the Findings summary table above (`severity: critical` or `high`), quoting the finding text. `medium`/`low` → append as `> ⚠ Codex audit notes: <summary>` below the table, non-blocking.

### Output routing

Write full report to `.reports/release/$BRANCH-$DATE.md` (create dir with `mkdir -p .reports/release` if needed; path already exists → append counter suffix `-2`, `-3`, never overwrite) — **not** `.temp/`. Overrides quality-gates default `.temp/output-...` path. Print verdict line and executive summary to terminal per quality-gates rules.

### Verdict line (mandatory final output)

Print exactly one verdict line immediately before `## Confidence` block so callers (e.g. `prepare` Phase 1) can pattern-match without parsing prose:

- `verdict: READY` — no CRITICAL or HIGH findings
- `verdict: NEEDS_ATTENTION` — one or more HIGH findings, no CRITICAL
- `verdict: BLOCKED` — one or more CRITICAL findings (also written when readiness checks cannot complete)

End response with `## Confidence` block per CLAUDE.md output standards.
