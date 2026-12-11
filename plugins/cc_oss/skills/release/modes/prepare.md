<!-- oss:release Mode: prepare — executed via: cat "$SKILL_DIR/modes/prepare.md"; execute -->

<!-- Variables available: $SKILL_DIR, $_OSS_SHARED, $LAST_TAG, $BRANCH, $DATE, $RANGE, $VERSION, $REPO_ROOT, $GATHER_FILE, $CHANGELOG_FILE -->

**Trigger**: `/oss:release prepare <version>` (e.g., `prepare v1.3.0` or `prepare 1.3.0`)

**Purpose**: Full release pipeline — audit first, generate all artifacts. Use when cutting release; individual modes for drafting.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# fresh shell loses vars; Mode Detection persists REST to tmpdir
IFS= read -r REST < "${TMPDIR:-/tmp}/release-rest-${CSID}" 2>/dev/null || REST=""
IFS= read -r LAST_TAG < "${TMPDIR:-/tmp}/release-setup-${CSID}/LAST_TAG" 2>/dev/null || LAST_TAG=""
VERSION="${REST%% *}"; VERSION="${VERSION#v}"
case "$VERSION" in ""|-*|*/*) echo "! BLOCKED — prepare needs a release version, e.g. /oss:release prepare v1.3.0" >&2; exit 1;; esac
VERSION="v$VERSION"
RANGE="${RANGE:-$LAST_TAG..HEAD}"
printf '%s\n' "$VERSION" > "${TMPDIR:-/tmp}/release-prepare-version-${CSID}";  # persist for later blocks (Check 41)
case "$RANGE" in *...*|*..*..*) echo "! BLOCKED — release range needs one two-dot endpoint pair" >&2; exit 1;; ?*..?*) ;; *) echo "! BLOCKED — release range base unresolved (LAST_TAG empty)" >&2; exit 1;; esac
# pin both ends: parallel readers and every Codex wave see one commit set, even if HEAD moves
START_SHA=$(git rev-parse --verify "${RANGE%%..*}^{commit}" 2>/dev/null) || { echo "! BLOCKED — release range start unresolved" >&2; exit 1; }  # timeout: 3000
END_SHA=$(git rev-parse --verify "${RANGE##*..}^{commit}" 2>/dev/null) || { echo "! BLOCKED — release range end unresolved" >&2; exit 1; }  # timeout: 3000
RANGE="$START_SHA..$END_SHA"
printf '%s\n' "$RANGE" > "${TMPDIR:-/tmp}/release-range-${CSID}"
echo "range: $RANGE"
# BRANCH, DATE, REPO_ROOT, SKILL_DIR from Shared setup above
```

### Phase 1: Readiness audit

Run all checks from **Mode: audit** with `$VERSION` as target, in its **Execution order**: fan-out first, join before the verdict. Phase 1 changes no changelog and writes no release artifact. `| Check | Status | Detail |` readiness table must appear in prepare's final reply, after the last tool call — audit-checks.md requires this even in sub-phase context, and a copy printed before further tool calls can arrive as an empty progress update. If table absent from the final reply, re-execute terminal output step from audit-checks.md before ending.

**If verdict is BLOCKED**: follow the **Final HEAD check** below, then stop. List blockers and tell the user to resolve them before re-running `/oss:release prepare $VERSION`. Write no artifacts.

**Breaking-change gate** (audit Phase 1c): for each `high` row on a breaking change with no acceptable cause (not a bug, regression or wrong-behaviour fix), invoke `AskUserQuestion` before any write, header `release-breaking`, one question per symbol naming it and its commit or PR. Options: `Smooth it out through a deprecation` (stop prepare: keep the old behaviour with a warning, then re-run), `Proceed as breaking` (the user's explicit approval for that symbol, recorded in the report row), `Stop`. Without a `Proceed as breaking` answer for every such symbol, follow the BLOCKED stop below; a feature never ships a breaking change unapproved.

**If verdict is READY or NEEDS_ATTENTION** with every breaking change either acceptable or approved: surface warnings, continue to Phase 2.

### Phase 2: Gather, classify, and changelog

**a. Reuse Phase 1's gather** — Phase 1 already gathered and classified this pinned range. While its evidence is usable, do not spawn a second gather, re-run delegation step 1 (it creates a new waived-changes ledger and breaks Phase 6's count check) or repeat the waiver questions. Run the **Pinned-head check and gather reuse** block now and keep any warning for the final reply.

**Pinned-head check and gather reuse**. In Phase 2a, bind `EXPECTED_GATHER_FILE` to the literal path assigned to Phase 1's accepted gather. At the final HEAD check, leave it empty because only the warning is used.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
# this invocation's gather and its validated breaking count (modes/delegation.md), never a branch-date guess
IFS= read -r GATHER_FILE < "${TMPDIR:-/tmp}/release-gather-file-${CSID}" 2>/dev/null || GATHER_FILE=""
IFS= read -r BREAKING < "${TMPDIR:-/tmp}/release-gather-breaking-${CSID}" 2>/dev/null || BREAKING=""
IFS= read -r WAIVED_FILE < "${TMPDIR:-/tmp}/release-waived-${CSID}" 2>/dev/null || WAIVED_FILE=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
HEAD_SHA=$(git -C "${REPO_ROOT:-.}" rev-parse --verify 'HEAD^{commit}' 2>/dev/null) || HEAD_SHA=""  # timeout: 3000
END_SHA="${RANGE##*..}"
GATHER_REUSE=1
[ -n "${EXPECTED_GATHER_FILE:-}" ] && [ "$GATHER_FILE" = "$EXPECTED_GATHER_FILE" ] && [ -s "$GATHER_FILE" ] && [ -f "$WAIVED_FILE" ] && [ -f "${TMPDIR:-/tmp}/release-unconfirmed-${CSID}" ] && [ -n "$END_SHA" ] || GATHER_REUSE=0
case "$BREAKING" in ''|*[!0-9]*) GATHER_REUSE=0; BREAKING=0 ;; esac
if [ "$GATHER_REUSE" = 1 ]; then
    PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
    ENVELOPE=""; IFS= read -r ENVELOPE < "${TMPDIR:-/tmp}/release-envelope-${CSID}" 2>/dev/null || [ -n "$ENVELOPE" ] || ENVELOPE=""
    [ "$GATHER_REUSE" = 1 ] && python -I "$PLUGIN_ROOT/bin/parse_release_envelopes.py" --gather-file "$EXPECTED_GATHER_FILE" --envelope-gather "$ENVELOPE" || GATHER_REUSE=0  # timeout: 5000
fi
# moved HEAD: warn and continue, never stop or re-pin; Phase 2b on reads the checkout
if [ -z "$END_SHA" ]; then
    echo "⚠ pinned range missing — HEAD not compared with the audited commit"
elif [ "$HEAD_SHA" != "$END_SHA" ]; then
    if [ -z "$HEAD_SHA" ]; then
        DRIFT="HEAD unavailable; drift could not be measured"
    elif DRIFT_COUNTS=$(git -C "${REPO_ROOT:-.}" rev-list --left-right --count "$END_SHA...$HEAD_SHA" 2>/dev/null); then  # timeout: 3000
        IFS=$' \t' read -r PINNED_ONLY HEAD_ONLY <<< "$DRIFT_COUNTS"
        if [ "$HEAD_ONLY" = 0 ]; then
            DRIFT="HEAD $HEAD_SHA is behind the audited commit; pinned endpoint has $PINNED_ONLY commit(s) absent from HEAD"
        elif [ "$PINNED_ONLY" = 0 ]; then
            DRIFT="HEAD $HEAD_SHA is ahead and has $HEAD_ONLY commit(s) not audited"
        else
            DRIFT="HEAD $HEAD_SHA diverged and has $HEAD_ONLY commit(s) not audited; pinned endpoint has $PINNED_ONLY commit(s) absent from HEAD"
        fi
    else
        DRIFT="HEAD $HEAD_SHA differs; drift could not be measured"
    fi
    echo "⚠ HEAD is not the audited commit: pinned range $RANGE ends at $END_SHA; $DRIFT. The CVE manifests and lockfiles, changelog removal schedule and other working-tree inputs are read from the checkout. The changelog, migration, highlights and demo also use checkout content."
fi
echo "GATHER_REUSE=$GATHER_REUSE GATHER_FILE=$GATHER_FILE BREAKING=$BREAKING"
```

`GATHER_REUSE=1` → pass `$GATHER_FILE` downstream without reading it into main context; note `breaking` count from the printed `BREAKING` — gates Phase 3b (migration guide). `GATHER_REUSE=0` (evidence missing) → regather once over the same pinned range: run **Delegation strategy** from step 1 through its ledger reconcile and breaking-waiver gate, including envelope validation and the item-evidence review gate when `unconfirmed_breaking > 0`, before 2b. The regather's validation records its own ledger count. Phase 2b uses the replacement gather and derives its changelog proposals inline. Never re-run this mode's setup block: it would re-pin to live HEAD. A moved HEAD never stops `prepare`, regathers or re-pins. The audit's **Pinned-head check** names its pinned reads and live inputs, including the checkout's CVE manifests and lockfiles and changelog removal schedule. Prepare additionally uses the checkout for the changelog edit and `$VERSION` stamp, the Unreleased-leftover gate, migration After snippets, highlight examples and the demo run. As a result, `HIGHLIGHTS.md`, `MIGRATION.md`, `demo.py`, `SUMMARY.md` and `DRAFT.md` can reflect changes outside the audited commit. The block's `⚠ HEAD is not the audited commit` line (or `⚠ pinned range missing`) goes into the final reply. Either way, keep qualified ⚠️ Breaking Changes and ❌ Removed rows with unresolved baselines in the classified table; their "(not baseline-verified)" status follows the item into downstream artifacts and review, never treated as verified or moved to the waived ledger.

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

If the fresh Scope check produces any `critical` off-scope row with verified prior shipment, stop before editing or stamping the changelog. Follow Phase 1's BLOCKED instructions, including the **Final HEAD check**, and report each critical off-scope row as a blocker. Carry `medium` Scope check rows forward as warnings and continue when there is no critical off-scope row.

Use the resulting list for missing, reverted and flagged rows. Add missing entries to the target section (declared Unreleased; none declared and the top section a released version, tagged or named by `$LAST_TAG` → a new `## [Unreleased]` above it, never the top released section or an older one), then stamp that section as `## [$VERSION] — $DATE`. Report: "N items added, M flagged."

Persist the resolved `$CHANGELOG_FILE` through the Audit changelog path sentinel in `SKILL.md` before the next shell; do not assume the path remains in memory.

**c. Unreleased-leftover gate** — runs once the changelog is finalized (version heading stamped), so a still-filled Unreleased section now counts:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r VERSION < "${TMPDIR:-/tmp}/release-prepare-version-${CSID}" 2>/dev/null || VERSION=""
IFS= read -r CHANGELOG_FILE < "${TMPDIR:-/tmp}/release-changelog-file-${CSID}" 2>/dev/null || CHANGELOG_FILE=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT="."
[ -n "$VERSION" ] || { echo "! BLOCKED — release version missing; cannot run the unreleased-leftover gate" >&2; exit 1; }
_CHANGELOG_ARG=(); [ -z "$CHANGELOG_FILE" ] || { _CHANGELOG_ARG[1]=--changelog; _CHANGELOG_ARG[2]=$CHANGELOG_FILE; }
python -I "$PLUGIN_ROOT/bin/scan_unreleased_leftovers.py" --repo-root "$REPO_ROOT" --version "$VERSION" "${_CHANGELOG_ARG[@]}"  # timeout: 60000
```

Exit 0 → continue. Exit 1 → follow the **Final HEAD check** and stop before Phase 3: print each `path:line: <marker>` row as a `high` blocker, write no further artifacts, never mark the release ready, never auto-edit the docs; tell the user to fix the docs and rerun `/oss:release prepare $VERSION`. Exit 2 → follow the same final check and stop with the scanner's error line.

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
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r VERSION < "${TMPDIR:-/tmp}/release-prepare-version-${CSID}" 2>/dev/null || VERSION="";  # reload (Check 41)
DEMO_OUT="releases/$VERSION/demo.py"
printf '%s\n' "$DEMO_OUT" > "${TMPDIR:-/tmp}/release-prepare-demo-out-${CSID}";  # persist for next block (Check 41)
```

Write generated script to `$DEMO_OUT` using Write tool. **Execution gate** — run:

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

### Output

**Final HEAD check** — after the last artifact write or any early stop after the range was pinned, run **Pinned-head check and gather reuse** again as the final tool call. This covers a blocked audit or failed regather, changelog preflight, either failing exit of the leftover gate, backup failure, demo Abort, draft review stop and waiver write failure. At this checkpoint use only the warning lines. Keep earlier warnings from the audit and Phase 2a even if HEAD has since moved back, and copy every distinct warning into the final reply, including a stop reply. HEAD drift never changes the existing continue or stop decision.

```markdown
## Release prepare: $VERSION

### Audit
Reproduce the full Phase-1 readiness table verbatim — the `| Check | Status | Detail |` markdown table from audit-checks.md with ALL check rows (Working tree, CI, Blocking issues, Open PRs, README aligned, CHANGELOG entry, Version consistent, Unreleased leftovers, Dependency CVEs, Scheduled removals, Doc proportionality) and their Status glyphs (`✓`/`⚠`/`✗`). "Condensed" applies to the Detail column only (trim verbose detail) — never to row count. Do NOT replace this table with a finding-bullet digest, and do NOT substitute a different table (e.g. a `File | Status` artifacts box).
[If Phase 2b rebuilt the work list, report the fresh Scope check for the selected `$CHANGELOG_FILE` below the Phase 1 table. Print `BLOCKED` with the critical off-scope rows when this check stopped prepare.]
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

### Next steps
1. Review all written files
2. Bump version in the project manifest
3. Commit, push, open PR
4. On merge: publish the release — `gh release create $VERSION --notes-file releases/$VERSION/DRAFT.md` (user-run; DRAFT.md is source for release notes, not the release itself)
5. Upload package to PyPI (or relevant registry) — separate step after GitHub release
6. Convert demo: `jupytext --to notebook releases/$VERSION/demo.py` (skip if demo excluded)
```

End terminal response (not written artifacts) with `## Confidence` block per CLAUDE.md output standards: `**Score**: 0.0–1.0 — [label]`; omit Refinements if 0 passes.
