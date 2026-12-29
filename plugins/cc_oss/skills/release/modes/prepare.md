<!-- oss:release Mode: prepare — executed via: cat "$SKILL_DIR/modes/prepare.md"; execute -->

<!-- Variables available: $SKILL_DIR, $_OSS_SHARED, $LAST_TAG, $BRANCH, $DATE, $RANGE, $VERSION, $REPO_ROOT, $GATHER_FILE, $CHANGELOG_FILE -->

**Trigger**: `/oss:release prepare <version>` (e.g., `prepare v1.3.0` or `prepare 1.3.0`)

**Purpose**: Full release pipeline — audit first, generate all artifacts. Use when cutting release; individual modes for drafting.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# fresh shell loses vars; Mode Detection persists REST to tmpdir
IFS= read -r REST < "${TMPDIR:-/tmp}/release-rest-${CSID}" 2>/dev/null || REST=""
IFS= read -r LAST_TAG < "${TMPDIR:-/tmp}/release-setup-${CSID}/LAST_TAG" 2>/dev/null || LAST_TAG=""
VERSION="${REST%% *}"; VERSION="${VERSION#v}"
case "$VERSION" in ""|-*|*/*) echo "! BLOCKED — prepare needs a release version, e.g. /oss:release prepare v1.3.0" >&2; exit 1;; esac
VERSION="v$VERSION"
RANGE="${RANGE:-$LAST_TAG..HEAD}"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-prepare-version-${CSID}" -- "$VERSION" || exit $?;  # persist for later blocks (Check 41)
case "$RANGE" in *...*|*..*..*) echo "! BLOCKED — release range needs one two-dot endpoint pair" >&2; exit 1;; ?*..?*) ;; *) echo "! BLOCKED — release range base unresolved (LAST_TAG empty)" >&2; exit 1;; esac
# pin both ends: parallel readers and every Codex wave see one commit set, even if HEAD moves
START_SHA=$(git rev-parse --verify "${RANGE%%..*}^{commit}" 2>/dev/null) || { echo "! BLOCKED — release range start unresolved" >&2; exit 1; }  # timeout: 3000
END_SHA=$(git rev-parse --verify "${RANGE##*..}^{commit}" 2>/dev/null) || { echo "! BLOCKED — release range end unresolved" >&2; exit 1; }  # timeout: 3000
RANGE="$START_SHA..$END_SHA"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-range-${CSID}" -- "$RANGE" || exit $?
echo "range: $RANGE"
# BRANCH, DATE, REPO_ROOT, SKILL_DIR from Shared setup above
```

### Phase 1: Readiness audit

Load `modes/audit.md` with the block in `SKILL.md` §Mode: audit and run it with `$VERSION` as target: its setup, **Recorded fixes** and **Pin** first, which land fixes an earlier run left ready, pin the range again and open this run's record, then its **Execution order** — fan-out first, join before the verdict. Phase 1 changes no changelog and writes no release artifact. `| Check | Status | Detail |` readiness table must appear in prepare's final reply, after the last tool call — audit-checks.md requires this even in sub-phase context, and a copy printed before further tool calls can arrive as an empty progress update. If table absent from the final reply, re-execute terminal output step from audit-checks.md before ending.

**If verdict is BLOCKED by an incomplete check** (a coverage gap, never waivable — `SKILL.md` §Release finding scope): **BLOCKED stop** — follow the **Final HEAD check** below, then stop. List blockers and tell the user to resolve them before re-running `/oss:release prepare $VERSION`. Write no artifacts.

**Breaking-change gate** (audit Phase 1c): for each `high` row on a breaking change with no acceptable cause (not a bug, regression or wrong-behaviour fix), invoke `AskUserQuestion` before any write, header `release-breaking`, one question per symbol naming it and its commit or PR. Options: `Smooth it out through a deprecation` (stop prepare: keep the old behaviour with a warning, then re-run), `Proceed as breaking` (the user's explicit approval for that symbol: its finding is `waived` with the literal answer, but a `fix only` one stays open), `Stop`. Never ask about a raised dependency minimum: it is listed as breaking without approval or deprecation. Without a `Proceed as breaking` answer for every such symbol, follow the BLOCKED stop above; a feature never ships a breaking change unapproved.

**Triage gate** — next, `modes/audit.md` §Triage with the `prepare` options asks once, before any write, about every open finding of both classes at every severity, except those whose fix is already under way. No such finding → skip it. Its **PR targets** block, answer rules and **After the answer** apply.

**Release-scope stop question** — for open release-scope findings that stop a step: the `critical` ones the Triage gate left, those a refused Start opened again, whether or not other fixes go on, critical Scope check rows (Phase 2b), leftover findings (Phase 2c, again at the Fix join) and a `critical` finding open after the **Fix join**. It never lists a required gate failure, a pre-existing finding or a waived one, nor, before the Fix join, one out for a fix. Invoke `AskUserQuestion`, header `release-scope`: question text gives the open count by severity of the listed rows, `→ <report path>`, their IDs, and asks last whether to waive them and continue. Options: `Waive and continue` (a finding waiver for every listed ID: quote the answer in each row, state `user-waived`), `Stop` (the BLOCKED stop: resolve, then rerun). A free-text answer waives only the IDs it names; any other listed finding takes the `Stop` path. The draft review asks through `modes/adversarial-review.md`.

**While fixes are out** — this run's or an earlier one's (`modes/resolve-findings.md`):

- Run now: Phase 2, Phase 3 and writing the demo script (Phase 4a). Each unresolved `LEAD=` finding of the record is fixed by the step that writes its file (changelog ones in Phase 2b); no other finding is fixed without a resolve answer.
- At each step boundary after a worker notified: `show` and the procedure's **Steps**, so a checked fix is published while the documents are written.
- Wait for the **Fix join** (Phase 4a): running the demo, Phase 4b, Phase 5 with its truth review, Phase 6 and Output.
- Any stop before the join → run the procedure's **Early stop** part first.
- The procedure left context (a compaction) → `SKILL.md` §Resume. Never run Start twice.

**If verdict is READY or NEEDS_ATTENTION, or every open `critical` release-scope finding is user-waived, out for a fix, on the `LEAD=` list or a required gate failure**, with every breaking change either acceptable or approved: surface warnings and the deferred pre-existing findings, continue to Phase 2. A required gate failure adds no stop: it stays open in the final `Release scope` row and the release is not ready.

### Phase 2: Gather, classify, and changelog

**a. Reuse Phase 1's gather** — Phase 1 already gathered and classified this pinned range. While its evidence is usable, do not spawn a second gather, re-run delegation step 1 (it creates a new waived-changes ledger and breaks Phase 6's count check) or repeat the waiver questions. Run the **Pinned-head check and gather reuse** block now and keep any warning for the final reply.

**Pinned-head check and gather reuse**. In Phase 2a, bind `EXPECTED_GATHER_FILE` to the literal path assigned to Phase 1's accepted gather. At the final HEAD check, leave it empty because only the warning is used.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
# this invocation's gather and its validated breaking count (modes/delegation.md), never a branch-date guess
IFS= read -r GATHER_FILE < "${TMPDIR:-/tmp}/release-gather-file-${CSID}" 2>/dev/null || GATHER_FILE=""
IFS= read -r BREAKING < "${TMPDIR:-/tmp}/release-gather-breaking-${CSID}" 2>/dev/null || BREAKING=""
IFS= read -r WAIVED_FILE < "${TMPDIR:-/tmp}/release-waived-${CSID}" 2>/dev/null || WAIVED_FILE=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
END_SHA="${RANGE##*..}"
GATHER_REUSE=1
[ -n "${EXPECTED_GATHER_FILE:-}" ] && [ "$GATHER_FILE" = "$EXPECTED_GATHER_FILE" ] && [ -s "$GATHER_FILE" ] && [ -f "$WAIVED_FILE" ] && [ -f "${TMPDIR:-/tmp}/release-unconfirmed-${CSID}" ] && [ -n "$END_SHA" ] || GATHER_REUSE=0
case "$BREAKING" in ''|*[!0-9]*) GATHER_REUSE=0; BREAKING=0 ;; esac
if [ "$GATHER_REUSE" = 1 ]; then
    ENVELOPE=""; IFS= read -r ENVELOPE < "${TMPDIR:-/tmp}/release-envelope-${CSID}" 2>/dev/null || [ -n "$ENVELOPE" ] || ENVELOPE=""
    [ "$GATHER_REUSE" = 1 ] && python -I "$PLUGIN_ROOT/bin/parse_release_envelopes.py" --gather-file "$EXPECTED_GATHER_FILE" --envelope-gather "$ENVELOPE" || GATHER_REUSE=0  # timeout: 5000
fi
# moved HEAD: warn and continue, never stop or re-pin; Phase 2b on reads the checkout
python -I "$PLUGIN_ROOT/bin/release_head_drift.py" --range="$RANGE" --repo-root="${REPO_ROOT:-.}" --checkout-scope=prepare || echo "⚠ HEAD drift check failed — HEAD not compared with the audited commit"  # timeout: 75000
echo "GATHER_REUSE=$GATHER_REUSE GATHER_FILE=$GATHER_FILE BREAKING=$BREAKING"
```

`GATHER_REUSE=1` → pass `$GATHER_FILE` downstream without reading it into main context; note `breaking` count from the printed `BREAKING` — gates Phase 3b (migration guide). `GATHER_REUSE=0` (evidence missing) → regather once over the same pinned range: run **Delegation strategy** from step 1 through its ledger reconcile and breaking-waiver gate, including envelope validation and the item-evidence review gate when `unconfirmed_breaking > 0`, before 2b. The regather's validation records its own ledger count; `note` the new `gather_file=`. Phase 2b uses the replacement gather and derives its changelog proposals inline. Never re-run this mode's setup block: it would re-pin to live HEAD. A moved HEAD never stops `prepare`, regathers or re-pins; the one sanctioned re-pin is the **Fix join** (Phase 4a). The audit's **Pinned-head check** names its pinned reads and live inputs, including the checkout's CVE manifests and lockfiles and changelog removal schedule. Prepare additionally uses the checkout for the changelog edit and `$VERSION` stamp, the Unreleased-leftover gate, migration After snippets, highlight examples and the demo run. As a result, `HIGHLIGHTS.md`, `MIGRATION.md`, `demo.py`, `SUMMARY.md` and `DRAFT.md` can reflect changes outside the audited commit. The block's `⚠ HEAD is not the audited commit` line (or `⚠ pinned range missing`) goes into the final reply. Either way, keep qualified ⚠️ Breaking Changes and ❌ Removed rows with unresolved baselines in the classified table; their "(not baseline-verified)" status follows the item into downstream artifacts and review, never treated as verified or moved to the waived ledger.

**b. Audit changelog** — Agent A must preflight its selected changelog path before its first read or write, as specified in `modes/changelog-audit-prompt.md`. Recheck the resolved `$CHANGELOG_FILE` and every existing release artifact path before this inline edit; a failure stops this phase without further artifact writes:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r VERSION < "${TMPDIR:-/tmp}/release-prepare-version-${CSID}" 2>/dev/null || VERSION=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
CHANGELOG_FILE=$(python -I "$PLUGIN_ROOT/bin/resolve_changelog_file.py" --repo-root "${REPO_ROOT:-.}") || exit 1  # timeout: 5000
[ -n "$VERSION" ] && [ -n "$CHANGELOG_FILE" ] || { echo "Error: release version or changelog path missing" >&2; exit 1; }
python -I "$PLUGIN_ROOT/bin/setup_release_dir.py" --validate-only "releases/$VERSION" "$CHANGELOG_FILE" || exit 1
printf 'CHANGELOG_FILE=%s\n' "$CHANGELOG_FILE"
```

Then apply **Audit changelog** logic inline. Use Phase 1's work list only if it was validated for the accepted `$GATHER_FILE` and its accepted `changelog_file` resolves to the same target printed by the preflight. Use the literal work-list path assigned to Agent A. After a regather or whenever either link is unestablished, discard the earlier work list and derive fresh proposals from the accepted `$GATHER_FILE` and the target changelog using Agent A's Scope check, cross-check, revert and source-evidence rules in `modes/changelog-audit-prompt.md`. Run the Scope check over the pinned `$RANGE` against the preflight's `$CHANGELOG_FILE` that this phase will stamp.

If the fresh Scope check produces any `critical` off-scope row with verified prior shipment, stop before editing or stamping the changelog unless the user waives it or this phase fixes it as a `LEAD=` finding: run Phase 1's **Release-scope stop question** for the other rows, and on `Stop` follow Phase 1's BLOCKED instructions, including the **Final HEAD check**, reporting each critical off-scope row as a blocker. Carry `medium` Scope check rows forward as open release-scope findings (a row waived in Phase 1 stays waived) and continue when every critical off-scope row is waived or fixed here, or none exists; each new row is saved as a finding and goes to the closing release-scope gate in **Output**, staying open in the final `Release scope` row unless waived there.

Use the resulting list for missing, reverted and flagged rows. Add missing entries to the target section (declared Unreleased; none declared and the top section a released version, tagged or named by `$LAST_TAG` → a new `## [Unreleased]` above it, never the top released section or an older one; the top section already stamped `$VERSION` by an earlier `prepare`, with no such tag → that section), then stamp that section as `## [$VERSION] — $DATE`. Apply the `LEAD=` findings that this changelog fixes in the same edit and `save` each as `resolved`, except a `fix only` one, which stays open until its gate passes; one still unsettled is open again (`critical` → **Release-scope stop question**). Report: "N items added, M flagged."

**Changelog row re-check** — after the stamp, re-check the missing entries of the list used here and the Phase 1 `Changelog evidence ⚠` findings against the stamped section: each one the edit settled is done or resolved. An entry still missing becomes a release-scope finding and is saved; a bullet still without a PR number or commit sha stays open under its Phase 1 ID. Both go to the closing release-scope gate in **Output**.

Persist the resolved `$CHANGELOG_FILE` through the Audit changelog path sentinel in `SKILL.md` before the next shell; do not assume the path remains in memory.

**c. Unreleased-leftover gate** — runs once the changelog is finalized (version heading stamped), so a still-filled Unreleased section now counts:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r VERSION < "${TMPDIR:-/tmp}/release-prepare-version-${CSID}" 2>/dev/null || VERSION=""
IFS= read -r CHANGELOG_FILE < "${TMPDIR:-/tmp}/release-changelog-file-${CSID}" 2>/dev/null || CHANGELOG_FILE=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
[ -n "$VERSION" ] || { echo "! BLOCKED — release version missing; cannot run the unreleased-leftover gate" >&2; exit 3; }
_CHANGELOG_ARG=(); [ -z "$CHANGELOG_FILE" ] || { _CHANGELOG_ARG[1]=--changelog; _CHANGELOG_ARG[2]=$CHANGELOG_FILE; }
python -I "$PLUGIN_ROOT/bin/scan_unreleased_leftovers.py" --repo-root "$REPO_ROOT" --version "$VERSION" "${_CHANGELOG_ARG[@]}"  # timeout: 60000
```

Exit 0 → continue. Exit 1 with at least one printed `path:line: <marker>` row → class each row as the audit does (`modes/audit.md`, the three cases under `leftovers-rc`), except that an entry still under the changelog's Unreleased section is always a finding here: preparation items are listed and false positives named, and neither asks nor stops. Each other row is a `medium` release-scope finding, and the rest of this rule is about those; a row with the same file, marker and line text (read the cited line) as an earlier one is that finding: it keeps ID and answer (a waived or accepted-false-positive row keeps its state), and a moved line only updates its location. Equal lines are counted: more rows with one text in a file than findings with it → each one beyond that number is new. Any other row is a new finding. Before the Fix join, a row assigned to a fix package that is still out neither asks nor stops; the **Fix join** scans again, and there every row the scan still prints is asked about, its fix out or not. Run Phase 1's **Release-scope stop question** for the rest before Phase 3 (at the Fix join: before the demo runs), never auto-editing the docs. All rows resolved, waived or, before the Fix join, out for a fix → continue. Otherwise follow the **Final HEAD check** and stop before Phase 3: print each open row as a blocker, write no further artifacts, never mark the release ready; tell the user to fix the docs and rerun `/oss:release prepare $VERSION`. Exit 1 with no such row, exit 2, exit 3 (a prerequisite missing, so the scan never ran) or any other exit → the scan is incomplete, a coverage gap no waiver clears: follow the same final check and stop with the printed error line.

### Phase 3: Highlights and migration

Set up release directory, back up existing artifacts:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r VERSION < "${TMPDIR:-/tmp}/release-prepare-version-${CSID}" 2>/dev/null || VERSION=""  # reload (Check 41)
IFS= read -r CHANGELOG_FILE < "${TMPDIR:-/tmp}/release-changelog-file-${CSID}" 2>/dev/null || CHANGELOG_FILE=""  # written by Phase 2b's changelog-audit envelope
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
[ -n "$CHANGELOG_FILE" ] || CHANGELOG_FILE=$(python -I "$PLUGIN_ROOT/bin/resolve_changelog_file.py" --repo-root "$REPO_ROOT")  # same resolver as notes and audit
RELEASE_DIR="releases/$VERSION"
# Hard-fail: this script's .bak backup loop is the only thing standing between a re-run and silent
# loss of hand-edited HIGHLIGHTS/MIGRATION/SUMMARY/DRAFT, which Phases 3a-5 overwrite unconditionally.
# The helper refuses release-directory symlink traversal before unlinking or backing up files.
python -I "$PLUGIN_ROOT/bin/setup_release_dir.py" "$RELEASE_DIR" "$CHANGELOG_FILE" \
    || { echo "! BLOCKED — setup_release_dir failed (RELEASE_DIR='$RELEASE_DIR' CHANGELOG_FILE='$CHANGELOG_FILE'); artifact backups did not run — refusing to continue into the overwriting Write phases"; exit 1; }  # timeout: 5000
```

**a. Identify highlights** — apply **Identify highlights** logic using classified changes from `$GATHER_FILE`: rank top 3–5 most significant changes (breaking > new public API > major UX > notable fixes), pull one concrete code example per highlight from diff. Write to `releases/$VERSION/HIGHLIGHTS.md`. Source of truth for demo, executive summary, release draft spotlights

**b. Draft migration guide** — apply **Draft migration guide** logic using Breaking/Deprecated/Removed changes from `$GATHER_FILE` and the stored `$BASELINE_REF` from the delegated Truth check for Before evidence. When the baseline is unresolved, omit any unsupported Before snippet and state why. No matching changes → `No breaking changes, deprecations or removals in this release.` Shepherd voice review preserves fenced code blocks byte-identically (Snippet shape). Write to `releases/$VERSION/MIGRATION.md`.

### Phase 4: Demo and summary

**a. Demo notebook** — reuse `$GATHER_FILE` and `releases/$VERSION/HIGHLIGHTS.md` from Phase 3. Apply demo generation logic from **Mode: demo**, Phase 2 (Generate demo script). Output path:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r VERSION < "${TMPDIR:-/tmp}/release-prepare-version-${CSID}" 2>/dev/null || VERSION="";  # reload (Check 41)
DEMO_OUT="releases/$VERSION/demo.py"
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-prepare-demo-out-${CSID}" -- "$DEMO_OUT" || exit $?;  # persist for next block (Check 41)
```

Write generated script to `$DEMO_OUT` using Write tool.

**Fix join** — the release gate, once in every run with a record, before the demo runs (no demo in this release → before 4b). Every step from here reads the final code, so load the **Fix procedure** (`SKILL.md` §Release record) and follow its **Join**, also when no fix was chosen: it then only proves that the release branch still holds what was audited. It waits for every worker, collects, publishes and lands the fixes, asks about the ones only the user can move on, moves the working range, re-checks each fixed finding and refreshes the artifacts the fixes touched. A finding whose fix did not land is open; none is omitted.

**Execution gate** — run:

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r DEMO_OUT < "${TMPDIR:-/tmp}/release-prepare-demo-out-${CSID}" 2>/dev/null || DEMO_OUT=""  # reload (Check 41)
python "$DEMO_OUT"  # timeout: 600000
```

<!-- policy-sibling: plugins/cc_oss/skills/release/SKILL.md §Generate release demo (demo retry bound) -->

Fix and re-run until exits 0 with expected output — **max 3 attempts total**. Don't proceed to 4b until gate passes. Still failing after the 3rd attempt: stop retrying, invoke `AskUserQuestion` ("Demo still failing after 3 attempts. Exclude from release and continue, or abort?") — (a) **Exclude and continue**: mark demo excluded, drop the `demo.py` bullet from the Written list and the `jupytext` item from Next steps, note the exclusion + last failure reason in the output, and run 4b from `HIGHLIGHTS.md` alone · (b) **Abort**: follow the **Final HEAD check**, report the 3 failed attempts, and write no further artifacts.

**b. Executive summary** — apply **Draft executive summary** logic using `releases/$VERSION/HIGHLIGHTS.md` and demo output (demo excluded → HIGHLIGHTS.md alone). Write to `releases/$VERSION/SUMMARY.md`.

### Phase 5: Write release draft

`releases/$VERSION/DRAFT.md` — final assembly. Source: `releases/$VERSION/HIGHLIGHTS.md` (spotlights), `releases/$VERSION/MIGRATION.md`, `releases/$VERSION/SUMMARY.md`. Apply **Write release draft** logic (release-draft.md format). `SUMMARY.md` is the fact source for DRAFT.md's Summary only: render the pitch shape from `templates/release-draft.md`, never paste its paragraphs. For adversarial review, bind `$GATHER_FILE` to the literal accepted in Phase 2a, including the replacement path if recovery regathered. Shepherd voice review applies.

### Phase 6: Consolidate waived changes

Every ⚠️ Breaking/❌ Removed/rename claim that Truth check, Gather changes' cross-cycle detection, or Post-merge re-validation excluded during this run lives in this invocation's `$WAIVED_FILE` (`.temp/release-waived-$BRANCH-$DATE-<unique suffix>` — see `modes/classify-truth-check.md` "Waived changes ledger"), never in a public artifact. Consolidate it into the version directory so the audit trail survives past `.temp/` cleanup:

Bind the `BASELINE_FILE` literal printed by this invocation's Shared setup before running the block.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r VERSION < "${TMPDIR:-/tmp}/release-prepare-version-${CSID}" 2>/dev/null || VERSION=""  # reload (Check 41)
IFS= read -r WAIVED_FILE < "${TMPDIR:-/tmp}/release-waived-${CSID}" 2>/dev/null || WAIVED_FILE=""
IFS= read -r UNCONFIRMED < "${TMPDIR:-/tmp}/release-unconfirmed-${CSID}" 2>/dev/null || UNCONFIRMED=""
IFS= read -r BASELINE_REF 2>/dev/null < "${BASELINE_FILE:-}" || BASELINE_REF=""
OUT="releases/$VERSION/waived-changes.md"
[ -n "$VERSION" ] && [ -n "$WAIVED_FILE" ] && [ -f "$WAIVED_FILE" ] || { echo "Error: waiver ledger or release version missing — cannot claim no waived changes" >&2; exit 1; }
case "$UNCONFIRMED" in ''|*[!0-9]*) echo "Error: verified gather waiver count missing" >&2; exit 1;; esac
LEDGER_UNCONFIRMED=$(grep -Ec '^(REMOVED|NET-STATE-ADD):' "$WAIVED_FILE" || true)
[ "$LEDGER_UNCONFIRMED" -eq "$UNCONFIRMED" ] || { echo "Error: waiver ledger changed after gather validation" >&2; exit 1; }
{
  printf '%s\n\n' "# Waived changes — $VERSION" \
    "Changes excluded during release prep. Published baseline: ${BASELINE_REF:-unresolved}. Reasons include names that never shipped, pre-release reverts, and changes superseded across append cycles. This file is the internal audit trail." &&
  if [ -s "$WAIVED_FILE" ]; then
    sed 's/^/- /' "$WAIVED_FILE"
  else
    echo "No changes were waived in this release."
  fi
} > "$OUT" || { printf '%s\n' "Error: could not write $OUT" >&2; exit 1; }  # timeout: 5000
echo "→ wrote $OUT"
```

**Lead re-check** — whenever the record has unresolved `LEAD=` findings, whatever the Fix join did: check each against the final file. Gone → `resolved`, but a `fix only` one stays open until its gate passes; still there → `open` with the reason, for the closing gate.

**Audited range** — `RUN=range`, never the re-pinned end. Apart from it stands what the last landing report (`show --offline`) lists after it: landed fixes (`LANDED=`), parts of a fix (`PARTIAL=`), `UNAUDITED=` paths and every later commit (`COMMIT=`). `RERUN=` → `prepare` must run again; `UNPROVEN=` → so it must, and fixes may already be on the branch, unaudited. No record → the pinned range.

**Open findings record** — `.reports/` is swept, so `save` every finding a draft step listed and did not save, then run `table --public --out 'releases/<version>/open-findings.md'`. It holds the audited range, what reached the branch after it and every waived, open and deferred finding. While the record holds an unpatched vulnerability, the file shows only safe fields: no answer, reason, path of a fix or commit title. The rest stays in the record. The file is committed and may be public: never edit it by hand, and never describe such a finding further in the changelog, the draft or any other release document. No record → write the same by hand: the version and each part of the range on its own line, then `| # | Class | Severity | Issue | Location | State |`, a withheld row with "details withheld, report privately" as Issue, `—` as Location. With such a row, every State cell holds the state alone and every commit its id alone.

### Output

**Closing release-scope gate** — once Phase 6 completes, run the closing gate from `SKILL.md` §Release finding scope once, before the Final HEAD check; an early stop skips it. It lists every release-scope finding still open from any phase and not yet answered this run: findings the Triage gate left unanswered or whose fix failed or did not land, fresh Scope check rows, re-checked changelog rows, doc-alignment gaps, semantic-scan flags. A required gate failure is never listed. `Stop` keeps every written artifact and leaves the listed findings open; the release is not ready. `save` a waiver with its answer; `Stop` changes no row. Then render `releases/$VERSION/open-findings.md` and the audit's findings table again, still before **Record**.

**Record** — last step of every run with a record, an early stop included, right before the Final HEAD check:

1. `show --offline` once more for the reply, because `close` can move the record. `RUN=phase proved` with `GATE=prove` → the branch moved after the Fix join: load the **Fix procedure**, run its **Prove** block once more, render `releases/$VERSION/open-findings.md` again and `show`. It adds what came later and a `RERUN=` line: the audit and the release files describe an older head, so the release is not ready until `prepare` has run again, whatever moved the branch. From the first landing on, every reply names what landed or was handed over, before the audit (`BEFORE_AUDIT` lines) and after it, with `PARTIAL=`, `UNAUDITED=` and `COMMIT=`, and what is still out with its state, branch, worktree and PR. Stopped before the audit completed → nobody audited any of the landed content: say so. After it completed, the `COMMIT=` lines marked `BEFORE_AUDIT` are covered: leave them out.
2. `close`. Exit 1, the branch moved → item 1 again. `KEPT=` → the record stays; the reply says that the next `prepare` lands the fixes that are out, a PR once it is merged, and asks again about every finding left. Only `no tag holds the fixes yet` → nothing is left to do; the record guards the public list and the fixes until the release is tagged.

**Final HEAD check** — after the last artifact write or any early stop after the range was pinned (with a record, right after **Record**), run **Pinned-head check and gather reuse** again as the final tool call. This covers a blocked audit or failed regather, changelog preflight, any failing exit of the leftover gate, backup failure, demo Abort, draft review stop and waiver write failure. At this checkpoint use only the warning lines. Keep earlier warnings from the audit and Phase 2a even if HEAD has since moved back, and copy every distinct warning into the final reply, including a stop reply. HEAD drift never changes the existing continue or stop decision; whether the release branch holds unaudited content is the verdict of the last **Prove** (`RERUN=`), which **Record** repeats when the branch moved.

```markdown
## Release prepare: $VERSION

### Audit
Reproduce the full Phase-1 readiness table, each row with the last status a step of this run gave it — the `| Check | Status | Detail |` markdown table from audit-checks.md with ALL check rows (Working tree, CI, Blocking issues, Open PRs, README aligned, CHANGELOG entry, Version consistent, Unreleased leftovers, Dependency CVEs, Scheduled removals, Doc proportionality) and their Status glyphs (`✓`/`⚠`/`✗`). "Condensed" applies to the Detail column only (trim verbose detail) — never to row count. Do NOT replace this table with a finding-bullet digest, and do NOT substitute a different table (e.g. a `File | Status` artifacts box).
[If Phase 2b rebuilt the work list, report the fresh Scope check for the selected `$CHANGELOG_FILE` below the Phase 1 table. Print `BLOCKED` with the critical off-scope rows when this check stopped prepare.]
[The two-row `Findings` table from SKILL.md §Release finding scope, counted after the closing release-scope gate, never frozen at Phase 1: it adds findings first seen later (fresh Scope check, leftover findings, doc-alignment gaps, draft review) with their IDs and resolved, user-waived or open state. Every user-waived finding lists its quoted answer; a required gate failure reads open, fix only, with its workflow and event. Then `### Deferred pre-existing findings`, then `### Release preparation`: what is left for the user's release commit; `None.` when empty.]
[With a fix in the record: one line per package with its finding IDs, `landed` with commit or PR URL, or its state with the reason; for a `PARTIAL=` one the part that ships; a PR the user still has to open with its commands; then every fix worktree path and branch still on disk.]
[Always: **Audited range** as Phase 6 defines it, its parts named separately; a `RERUN=` or `UNPROVEN=` line, or a Fix join that left with the landing not proved → release not ready whatever the findings say: rerun `prepare`.]
[any warnings carried forward, always including a printed `⚠ HEAD is not the audited commit` or `⚠ pinned range missing` line]

### Written (documentation artifacts — complementary to the release, not the release itself)
List only artifacts whose writes succeeded, as the markdown bullets below.
- `$CHANGELOG_FILE` — $VERSION entry stamped (Phase 2b); `releases/$VERSION/CHANGELOG.md` symlinks here
- `releases/$VERSION/HIGHLIGHTS.md` — top 3–5 spotlights with code examples (Phase 3a)
- `releases/$VERSION/MIGRATION.md` — migration guide (N migration items, or "No breaking changes, deprecations or removals") (Phase 3b)
- `releases/$VERSION/demo.py` — story-telling jupytext notebook (Phase 4a; omit if demo excluded)
- `releases/$VERSION/SUMMARY.md` — internal executive summary (Phase 4b)
- `releases/$VERSION/DRAFT.md` — user-facing release notes, final assembly (Phase 5)
- `releases/$VERSION/waived-changes.md` — excluded Breaking/Removed/rename claims and the published baseline used (N waived, or "No changes were waived") (Phase 6)
- `releases/$VERSION/open-findings.md` — every waived, open and deferred finding (N rows, or "No open findings") (Phase 6)

### Next steps
1. Review all written files
2. Make one release commit: the files listed under **Written**, the version bump when still pending, every item under `### Release preparation`, and, when `MIGRATION.md` lists changes and the project keeps its own migration or upgrade guide, this release's section there, copied from it. Nothing else goes in, and none of it into a separate PR before the release. That commit needs no second `prepare`; never tag before it
3. Fix every other release-scope finding still open in the `Findings` table after the closing gate, commit, then rerun `/oss:release prepare $VERSION` (its Triage gate offers to record or resolve them); skip when none is open. The release is not ready until then. Fix PRs not merged yet: merge them first; the rerun lands them before its audit, or asks about one that changed in review
4. Push, open PR. Fixes landed in this run: wait for the required CI runs on the new head
5. On merge: publish the release — `gh release create $VERSION --notes-file releases/$VERSION/DRAFT.md` (user-run; DRAFT.md is source for release notes, not the release itself)
6. Upload package to PyPI (or relevant registry) — separate step after GitHub release
7. Convert demo: `jupytext --to notebook releases/$VERSION/demo.py` (skip if demo excluded)
8. Remove each listed fix worktree once its work landed: `git worktree remove '<path>'`; skip when no fix ran
```

End terminal response (not written artifacts) with `## Confidence` block per CLAUDE.md output standards: `**Score**: 0.0–1.0 — [label]`; omit Refinements if 0 passes.
