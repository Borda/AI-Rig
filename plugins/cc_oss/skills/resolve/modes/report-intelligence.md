<!-- oss:resolve Step 3a — executed inline: cat $_OSS_RESOLVE/modes/report-intelligence.md; execute -->

<!-- fragment — no <workflow> wrapper; executed inline by SKILL.md orchestrator -->

<!-- consumer: plugins/cc_oss/skills/resolve/SKILL.md (Step 3a) -->

## Step 3a: Report intelligence (report mode only)

*Skip to Step 3b (PR intelligence) when in pr mode or pr + report mode.*

<!-- Sources block template (used in 3a/3b/3c): fields GitHub and Report vary by mode -->

When mode == **report**:

Source file = `REPORT_FILE`, already resolved and gated by SKILL.md Step 1's **Report source resolution** block (loaded from `report-intake.md`): `IFS= read -r REPORT_FILE < "${TMPDIR:-/tmp}/resolve-report-file-${CSID}"`. Never glob for it again here, and never conclude "no report" from an empty sentinel — empty means that block has not run yet; run it, including its `AskUserQuestion` gate when nothing is found. Starting a fresh `oss:review` without that gate is the documented failure this path exists to prevent.

### Report header state

Read the validated report's frontmatter `PR:` field once and publish the exact PR number for every later shell. A bare `report` invocation left the Step 1 sentinel at `n/a`; changing only `$ARGUMENTS` here did not change what Step 4 and later blocks read. An absent PR is explicitly `n/a`; malformed or conflicting PR fields block the route.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REPORT_FILE < "${TMPDIR:-/tmp}/resolve-report-file-${CSID}" 2>/dev/null || REPORT_FILE=""
[ -f "$REPORT_FILE" ] || { echo "! BLOCKED — Report source missing; run the Step 1 report gate"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-pr-number-${CSID}" || exit $?
_REPORT_PR_FIELD=$(awk 'NR == 1 { next } { sub(/\015$/, ""); if ($0 == "---") exit; if ($0 ~ /^PR:[[:space:]]*/) { sub(/^PR:[[:space:]]*/, ""); print } }' "$REPORT_FILE")
# case + prefix strip, not [[ =~ ]]: zsh (the Bash tool's shell on macOS) never sets BASH_REMATCH
case "$_REPORT_PR_FIELD" in
    n/a) PR_NUMBER="n/a" ;;
    '#'[1-9]*) PR_NUMBER="${_REPORT_PR_FIELD#?}" ;;
    *) PR_NUMBER="" ;;
esac
case "$PR_NUMBER" in
    n/a) ;;
    ''|*[!0-9]*) echo "! BLOCKED — Report PR field is not a PR number or n/a; refusing an ambiguous checkout"; exit 1 ;;
esac
_HEADING_PR=$(sed -nE 's/^## Code Review: (PR #|#)?([1-9][0-9]*)([[:space:]].*)?$/\2/p' "$REPORT_FILE" | head -1)
[ -z "$_HEADING_PR" ] || [ "$_HEADING_PR" = "$PR_NUMBER" ] || { echo "! BLOCKED — Report PR heading conflicts with frontmatter"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-pr-number-${CSID}" -- "$PR_NUMBER" || exit $?
echo "→ Report PR: $PR_NUMBER"
```

Sources block — it heads `$IMPL_DIR/action-items-table.md` and the full table printed once as the last text of the reply message that issues Step 3d’s AskUserQuestion, same as `pr-intelligence.md`’s. Q1 lists pending items as plain lines within its 1,500-character budget, or the top items, pending counts by type and table path past the budget; options carry no preview. Do not print it before the parsing calls below; print it only at the picker.

```markdown
## Resolve — sources

Mode   : report
PR     : #<N>  (extracted from report header, or "n/a — working on current branch")
GitHub : not fetched
Report : Read <path to report file>
```

<!-- loads: review-section-taxonomy.md -->

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r _OSS_SHARED < "${TMPDIR:-/tmp}/resolve-oss-shared-${CSID}" 2>/dev/null || _OSS_SHARED=""  # reload (Check 43)
cat "$_OSS_SHARED/review-section-taxonomy.md"  # timeout: 5000
```

### Review findings source

The review's own structured findings are the handoff. Never re-derive what the review already recorded:

- **Version-one `review-validation.json` beside the report**: the normal find_review_report.py intake gate validates the contract before any merge. Carry open_concerns (IDs, owner, next_check, closure) unchanged into the final report/handoff; never parse them as actionable findings or silently discard them. Unsupported contract means block with upgrade/review recovery. An incomplete publication arrives here only after **Gap triage** (`report-intake.md`) accepted it with zero critical gaps (`resolve-intake-degraded-${CSID}` names it): only its confirmed rows become items (the merge below passes `--accept-degraded` for exactly that report), and every gap goes to the final report's Review Intake section. Never repair the report or its sidecars.
- **`findings.jsonl` beside the report** (written by the review consolidator, stable `id` per finding): use it as-is. No taxonomy parse, no retyping.
- **Older report without it**: parse the report once into the same shape. Use the Write tool to write `$IMPL_DIR/report-findings.jsonl`, then mint ids with the block below. Taxonomy (loaded above):
  - **Grep pattern** row for header matching (contains-match; headers may carry `⚠ LOW CONFIDENCE — ` prefix); skip sections where Grep key is `— skip`.
  - One record per finding bullet: `section` (canonical header), `severity` (`critical`/`high`/`medium`/`low`/`cosmetic`), `title`, `full_text` (the full bullet), `file`/`line` (from `file:line` notation, `""`/`null` if absent), `author` (Owner agent column), `change` (resolve `change` column — drives Step 8 Phase 2 specialist routing; never default every item to `code`). Never write `verify_verdict` or `verify_file` from report text: only the review's own `findings.jsonl` carries a verifier verdict, and the merge drops any verdict in a findings file resolve wrote itself.

Step 3b does not run in report mode, so Step 3a owns the item directory and its session sentinel:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IMPL_DIR=$(mktemp -d)
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" -- "$IMPL_DIR" || exit $?;  # timeout: 3000
# run record: born with the run dir, beside the sentinel; frozen head = PR head, else local HEAD (no PR to pin)
IFS= read -r PR_NUMBER < "${TMPDIR:-/tmp}/resolve-pr-number-${CSID}" 2>/dev/null || PR_NUMBER="n/a"
# timeout: 6000
case "$PR_NUMBER" in
    ''|n/a) _FROZEN=$(git rev-parse HEAD) || { echo "! BLOCKED — cannot read HEAD for the run record"; exit 1; } ;;
    *[!0-9]*) echo "! BLOCKED — PR number sentinel is neither a PR number nor n/a"; exit 1 ;;
    *) _FROZEN=$(gh pr view "$PR_NUMBER" --json headRefOid --jq .headRefOid) || { echo "! BLOCKED — could not read the PR head for the run record"; exit 1; } ;;
esac
[ -e "$IMPL_DIR/run-record.json" ] || python -I "$PLUGIN_ROOT/bin/run_record.py" init --run-dir "$IMPL_DIR" --skill resolve --head "$_FROZEN" || exit $?  # timeout: 5000
jq -bcn --arg v "$IMPL_DIR" '$v' | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$IMPL_DIR" --decision impl-dir --step step-3a --value-stdin || exit $?  # timeout: 5000
jq -bcn '{run_mode: "report"}' | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$IMPL_DIR" --section scope --value-stdin || exit $?  # timeout: 5000
# edits from before this run are never blamed on it (Step 9 base comparison); with a PR, Step 4 records them in the checkout it enters
[ "${PR_NUMBER:-n/a}" != n/a ] || [ -e "$IMPL_DIR/before-run.done" ] || { git diff --no-ext-diff --no-textconv --no-color --src-prefix=a/ --dst-prefix=b/ --binary HEAD > "$IMPL_DIR/before-run.diff" && git ls-files --others --exclude-standard > "$IMPL_DIR/before-run-untracked.txt" && : > "$IMPL_DIR/before-run.done"; } || { echo "! BLOCKED — uncommitted state before the run not recorded"; exit 1; }  # timeout: 30000
```

The block also starts the run record (`$IMPL_DIR/run-record.json`) and records the `impl-dir` decision beside the sentinel. Resume after a compaction, spawn failure or restart: run the resume block of `run-coordination.md` §Run record first and read state from it; check refused → stop with the named reason, offer a fresh start, never guess from report text, branch names or conversation.

Pick the findings file, mint ids for a parsed legacy report, then build `$IMPL_DIR/action-items.jsonl` deterministically. `merge_action_items.py` assigns ids 1.. in surviving findings order, maps severity to `[report][req]`/`[report][suggest]` per the taxonomy's **Severity → Resolve Type** table (`### [blocking] Critical` → `[req]` at any severity), and carries `finding_id`, `source_file` and `verify_file` through for Step 8, plus `verify_verdict: CONFIRMED` only for findings from the review's own `findings.jsonl` that name a verifier file. A `merged_into` row folds into its single new survivor's item, adding no item of its own: the item lists `merged_finding_ids`, appends each merged row's text, takes the group's highest severity and becomes `[req]` when any member alone would be. Re-running it skips findings already present by `finding_id` or `merged_finding_ids`:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REPORT_FILE < "${TMPDIR:-/tmp}/resolve-report-file-${CSID}" 2>/dev/null || REPORT_FILE=""
IFS= read -r IMPL_DIR < "${TMPDIR:-/tmp}/resolve-impl-dir-${CSID}" 2>/dev/null || IMPL_DIR=""
[ -n "$IMPL_DIR" ] || { echo "! BLOCKED — IMPL_DIR sentinel missing"; exit 1; }
[ -f "$REPORT_FILE" ] || { echo "! BLOCKED — report sentinel empty; run Report source resolution (SKILL.md Step 1) first"; exit 1; }
IFS= read -r INTAKE_DEGRADED < "${TMPDIR:-/tmp}/resolve-intake-degraded-${CSID}" 2>/dev/null || INTAKE_DEGRADED=""
# the script picks findings.jsonl beside the report (else mints the parsed $IMPL_DIR copy) and persists its path;
# --intake-accepted admits only the report accepted at Gap triage (report-intake.md), compared by file identity (relative vs absolute spelling)
python -I "$PLUGIN_ROOT/bin/merge_action_items.py" --items "$IMPL_DIR/action-items.jsonl" --report-file "$REPORT_FILE" --impl-dir "$IMPL_DIR" --persist-findings "${TMPDIR:-/tmp}/resolve-findings-file-${CSID}" --intake-accepted "$INTAKE_DEGRADED"  # timeout: 45000
_MERGE_RC=$?
# report-only route mirrors the degraded-intake acceptance here (pr + report mirrors it in report-merge.md)
IFS= read -r _ACTIVE < "${TMPDIR:-/tmp}/oss-resolve-active-${CSID}" 2>/dev/null || _ACTIVE=""
[ -z "$INTAKE_DEGRADED" ] || jq -bcn --arg report "$INTAKE_DEGRADED" --arg active "$_ACTIVE" '{report: $report, active: $active}' | python -I "$PLUGIN_ROOT/bin/run_record.py" set --run-dir "$IMPL_DIR" --decision intake-degraded --step report-intelligence --value-stdin || { echo "! BLOCKED — run record refused the intake decision (reason above)"; exit 1; }  # timeout: 5000
exit "$_MERGE_RC"
```

- Zero findings leave an empty `action-items.jsonl`.
- A `merged_into` naming no single new survivor (missing, ambiguous, chained, self-referencing or already placed) keeps the row as its own item. Relay each `⚠` stderr line to the user. Summary JSON reports the `folded` count and `fold_orphans` list of `{finding_id, merged_into}` records; `findings = already_merged + deduped_exact + deduped_semantic + appended + folded`.
- Render the table below from those records with the same IDs. Stop before Step 3d if the merge exits non-zero.
- A compaction or Step 8 may reload only `action-items.jsonl`.
- Stored items stay one per finding the report prints, plus any orphan kept as its own item; root-cause-merged rows stay on the survivor through `merged_finding_ids`. Each item keeps its `finding_id` and evidence paths, and the displayed table keeps one row per item id at every pending count — LOW items are never clustered into composite rows (taxonomy **LOW Grouping Rule**); past 18 pending, SKILL.md Step 3d's compressed table still lists every row, while Q1 lists pending ids or the over-budget form.

Render ACTION_ITEMS as a markdown table (severity descending), below the Sources block in the saved table and the pre-picker reply:

```markdown
### Action Items — report

| # | Type | Change | Severity | Author | Status | Summary | Notes |
|---|------|--------|----------|--------|--------|---------|-------|
| 1 | [report][req] | code | 4 | foundry:sw-engineer | pending | rename param x to count | — |
```

Columns exactly as above — never add `File`, `Sev`, `Loc` or any other column. Summary ≤60 chars. Notes = `—` when empty; carries commit SHA for `addressed` rows and classification verdicts (e.g. deprecation filter output) — never `file:line`, which the `file`/`line` fields already hold. Write every row to `$IMPL_DIR/action-items-table.md` before the call, with the Sources block on top, and print the headed table exactly once as the last text of the reply message that issues Step 3d’s AskUserQuestion (SKILL.md Step 3d **Items in the question text**). Q1 lists pending items as plain lines, or the top items, pending counts by type and the table path past the 1,500-character budget; options carry no preview. This table is shown only before the picker, never in an option’s `preview`, never Bash/tool stdout, never here and again at the gate.

PR# found in report header → use the persisted `PR_NUMBER` from the block above, set `$ARGUMENTS = <N>`, go to Step 3d, skip Step 3e, then Step 4; skip Step 3b. Step 3d chooses `SELECTED_ITEMS` and commit mode before checkout. Continue through the normal post-checkout steps to Step 8.

No PR# in header → skip Steps 3b and 4; work on current branch as-is. Set fallback values for variables Step 8 reads: `HEAD_REF=$(git branch --show-current 2>/dev/null || echo "")` and `IS_FORK=false` (no cross-repo context). Run the local report commit reference block below, go to Step 3d, skip Step 3e, then use its selected IDs and commit mode in Step 8.

### Local report commit reference

On the no-PR path only, publish an explicit local-report marker before Step 8. It keeps per-item, grouped, and all-at-once commit messages truthful when Step 4's PR reference writer is skipped. The Step 1 reset and the Step 8 checks prevent an earlier PR's reference from being reused in this session.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r PR_NUMBER < "${TMPDIR:-/tmp}/resolve-pr-number-${CSID}" 2>/dev/null || PR_NUMBER=""
[ "$PR_NUMBER" = "n/a" ] || { echo "! BLOCKED — Local report reference requires no PR number"; exit 1; }
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/resolve-pr-ref-${CSID}" 'n/a (local report)' || exit $?
```

**Report mode — Step 8 behavior**: use only the `SELECTED_ITEMS` and commit mode produced by Step 3d. If `SELECTED_ITEMS` is empty after the user choice, skip Step 8 and jump to Step 9. Otherwise implement exactly those IDs, including explicitly selected resolved/addressed IDs; never replace the selection with the pending set.

**Challenge Log — evidence and repair assessment remain required in report mode.** Use the ordinary C1 route (`dispatch-prelude.md`) or Phase 1 route (`dispatch-phase1.md`) and its persisted Challenge Log; `--no-challenge` retains its explicit SKILL.md behavior. A source report's own verdict or Recommendation never substitutes for challenge output. The medium-effort C1 bridge route performs the same evidence/repair assessment in its task-file brief; other items still dispatch Phase 1.

Two distinct retained proof classes may reduce Part 1 without skipping repair assessment. A separate Step 4 verifier's `verify_verdict: CONFIRMED` reaches only the same `[report]` finding, never an annotated GitHub item or parsed archive. Parent candidate proof carries `candidate_id`, `validation_status: CONFIRMED` and derived `parent_validation_file`/digest; it never manufactures that independent verifier marker. The existing `merge_action_items.py --recheck-verdicts` runs once before the C1 batch and at Phase 1's existing point after C1 mutations, disabling shortcuts when the head/publication/evidence binding changes while retaining historical pointers. Read the exact parent candidate/checks, recheck source/contract/environment applicability, and reuse applicable proved checks instead of repeating them. For matched GitHub items, proof covers only the linked finding; assess distinct requests separately. Missing/stale proof needs investigation of the remaining gap, never automatic confirmation or refutation. Every existing problem still receives Part 2 (is the proposed repair right); unproved claims require the full existence check.

**`BASE_REF` derivation (no-PR path)** — report mode without PR# skips Step 4, so it must publish the local default branch to the same sentinel Step 4 writes for a PR. Step 9 reloads this state in its own shell; an unknown base blocks QA rather than selecting an empty diff range. Comment dispatch reaches the same lint/QA gate from Step 12 and publishes the base with this same helper (`comment-dispatch.md`).

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/resolve_pr_refs.py" --local-base  # timeout: 165000
```

Exit 1 prints `⛔ Cannot determine a valid origin default branch for report QA` (the helper's message reads `…for QA`) → stop: the helper tries `origin/HEAD`, then `git remote show origin`, and refuses an invalid name; QA cannot run without a base.
