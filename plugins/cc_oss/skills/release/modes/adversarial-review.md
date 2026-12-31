<!-- oss:release adversarial review — executed via: cat "$SKILL_DIR/modes/adversarial-review.md"; execute -->

<!-- Variables available: $SKILL_DIR, $_OSS_SHARED, $BRANCH, $RANGE, $GATHER_FILE, assembled draft content -->

Challenge every factual claim in assembled draft against codebase, project docs. Runs before voice/tone polish — facts correct before prose refined.

**Scope**: applies to `notes` mode (DRAFT.md), `prepare` mode (releases/$VERSION/DRAFT.md), `--migration` flag output. Skip for `--summary` (internal audience), `--changelog` entries (structured format, not claim-heavy prose).

Bind the `BASELINE_FILE` literal printed by this invocation's Shared setup before running the block once from the repository root. Retain the printed `ADVERSARIAL_DIR` literal for this invocation's draft, migration guide and reviewer findings.

```bash
# expand to literal value before spawning
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
[ -n "$RANGE" ] || IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
[ -n "$RANGE" ] || { echo "Error: adversarial release range unresolved" >&2; exit 1; }
# this invocation's gather only (modes/delegation.md sentinel), never another run's branch-date file
[ -n "$GATHER_FILE" ] || IFS= read -r GATHER_FILE < "${TMPDIR:-/tmp}/release-gather-file-${CSID}" 2>/dev/null || GATHER_FILE=""
mkdir -p .temp || exit 1  # timeout: 5000
_REVIEW_BRANCH=$(git branch --show-current 2>/dev/null | tr '/' '-' || echo 'main')
ADVERSARIAL_DIR=$(mktemp -d ".temp/release-adversarial-${_REVIEW_BRANCH}-$(date +%Y-%m-%d)-XXXXXXXX") || exit 1  # timeout: 5000
if [ -n "$GATHER_FILE" ] && [ -f "$GATHER_FILE" ]; then
    GATHER_CONTEXT="Commit classification (for dimension 2 COMPLETENESS only): $GATHER_FILE — read it to find commits the draft should cover. Do NOT use this file to verify factual accuracy — use HEAD git grep for dimension 1."
else
    GATHER_CONTEXT="Use the git range $RANGE directly: git log $RANGE --no-merges --oneline to get the change list."
fi
IFS= read -r BASELINE_REF 2>/dev/null < "${BASELINE_FILE:-}" || BASELINE_REF=""
printf 'RANGE=%s\nADVERSARIAL_DIR=%s\nGATHER_CONTEXT=%s\nBASELINE_REF=%s\n' "$RANGE" "$ADVERSARIAL_DIR" "$GATHER_CONTEXT" "$BASELINE_REF"
```

Write full assembled draft content to `$ADVERSARIAL_DIR/draft-to-review.md` using Write tool. Run producing a standalone migration guide (`--migration` output, `--append` `MIGRATION.md`, prepare `releases/$VERSION/MIGRATION.md`) → also Write that guide's full content to `$ADVERSARIAL_DIR/migration-to-review.md` (Read it first when it already exists), so dimension 1 checks its fences too; no standalone guide → write nothing there.

For each review round (1–3), assign the unused findings path `$ADVERSARIAL_DIR/review-<round>.md` as `REVIEW_FINDINGS`. Spawn the adversarial reviewer using `foundry:sw-engineer` (Bash + Read):

> **Agent waits** — SKILL.md §Agent wait discipline (batch `adversarial`); never `ScheduleWakeup`, `ListAgents` or a `Monitor` loop.

```text
Agent(subagent_type="foundry:sw-engineer", name="adversarial-reviewer", description="Refute release draft claims", prompt="Adversarial review of a release draft against the project codebase and docs. Working directory: <REPO_ROOT>. Your job is to REFUTE claims, not confirm them — treat every stated fact as wrong until you prove it correct.

Read the release draft at: <$ADVERSARIAL_DIR/draft-to-review.md>
Standalone migration guide: <MIGRATION_REVIEW> — when this is a path, read it too; the MIGRATION FENCES check below covers every fence in both files.

Challenge across 4 dimensions:

1. FACTUAL ACCURACY — for every named symbol in the draft ('adds X', 'fixes Y', 'removes Z'), verify the symbol is actually DEFINED in the codebase at HEAD — not just mentioned in a comment, docstring, or leftover stub. Prefer codemap over grep (codemap finds definitions; grep hits leftovers): check `codemap-py query find-symbol '^<symbol>$'` first; if codemap unavailable (`codemap-py query list` returns empty), fall back to `git grep -wl 'def <symbol>\|class <symbol>' HEAD -- '*.py'` (definition pattern) then `git grep -wl '<symbol>' HEAD -- '*.ts' '*.js' '*.go' '*.rs'`. Quote the output and exit code. A codemap query that exits non-zero or prints an error is a failed lookup; fall back to `git grep`. `git grep` exit 1 with no output is no match; exit 2 or above, or any error text, is a failed lookup: list that claim under `## Incomplete` with the error, never as a finding. Zero output from a successful lookup for a claimed-added symbol = critical finding. Presence for a claimed-removed symbol = critical finding. Do not infer from GATHER_FILE — verify each symbol directly against HEAD. MIGRATION FENCES (Migration guide section, migration-guide output) — the one exception to HEAD-only: in every fenced code block, each identifier and keyword argument on a line under a '# Before (...)' comment (or the old column of an 'old → new' table row) must resolve at the published baseline <BASELINE_REF>, signature present in `git show <BASELINE_REF>:<path>`; each one on a line under '# After (...)' (or the new column) must resolve at HEAD, signature present at HEAD. Applies to Deprecated items too. Missing name or keyword, wrong ref, or an inverted or identical Before/After pair = critical finding; quote the fence line and the `git show` evidence.
2. COMPLETENESS — use GATHER_FILE (below) as the ground-truth commit list: significant commits (breaking changes, new public API) not mentioned in draft = high finding. Minor/internal commits absent is expected.
3. SEMVER CORRECTNESS — if draft says 'no breaking changes', run `git diff <RANGE> -- '*.py' '*.ts' '*.js' '*.go' '*.rs'` and scan for removed or renamed public API, changed function signatures, removed config keys; also run `git diff <RANGE> -- '*pyproject.toml' '*setup.cfg' '*setup.py' '*requirements*.txt'` and treat any raised runtime dependency or Python minimum as breaking. Flag contradictions.
4. DOCS ALIGNMENT — for each new API or behavior claimed in draft, confirm docs/ or README covers it. Missing doc = medium finding.

<gather context>
<GATHER_CONTEXT>
</gather context>

For each finding: severity (critical=claim directly contradicts HEAD state, or a migration fence line contradicts its ref | high=significant missing change or SemVer misclassification | medium=overstated claim or minor missing item | low=style/wording inaccuracy). For critical and high findings: quote exact draft text AND quote git grep output or codebase evidence.

Write full findings report to <REVIEW_FINDINGS> using the Write tool.
Return ONLY on your final line: {\"status\":\"done\",\"file\":\"<REVIEW_FINDINGS>\",\"critical\":N,\"high\":N,\"medium\":N,\"low\":N,\"incomplete\":N,\"confidence\":0.N}")
```

Expand `<REPO_ROOT>`, `<RANGE>`, `<GATHER_CONTEXT>`, `<$ADVERSARIAL_DIR>`, `<BASELINE_REF>`, `<MIGRATION_REVIEW>`, and `<REVIEW_FINDINGS>` to literal values before spawning. Use the printed gather-context text and the printed `BASELINE_REF` from Truth check verbatim. A blank baseline leaves Before evidence unverified, so flag any fence or grouped row that claims a Before state. Use `$ADVERSARIAL_DIR/migration-to-review.md` for `<MIGRATION_REVIEW>` when this run wrote it, otherwise use `none`. Track the current round's findings path in its watch record.

**Pre-handover truth check loop** — no output reaches user with a `critical` or `high` false claim that is neither corrected nor user-waived. Every reviewer finding concerns a release text (`SKILL.md` §Release finding scope): it is corrected here and counted in `Release texts corrected: <n>`, never saved as a finding. Two kinds are more than text. A code defect the reviewer meets on the way goes to **Consolidate**'s class rules, and in `prepare` to `save`, which defers a `medium` one: the draft review is no second search for defects. A breaking change the draft did not name is added to the draft and judged by `modes/audit.md` Phase 1c. A symbol or behaviour without an acceptable cause is a finding (`save` it with a record): `prepare` asks its **Breaking-change gate** question for it now; `notes` leaves it to the closing gate. A raised dependency minimum is never asked about there: in a patch release it is a `critical` finding, and `prepare` asks the **Release-scope stop question** for it now. An `ANSWERED=` approval of that symbol still counts.

1. Wait for the spawned reviewer's completion notification. Require its successful result to name the current round's exact `REVIEW_FINDINGS` path and read that file. A missing, failed or mismatched result, or an `## Incomplete` lookup (codemap or `git grep`) still failing after one retry of that lookup, leaves the truth check incomplete and stops draft handover; no finding waiver clears it.
2. **Critical or high findings present**: fix every claim in draft contradicted by HEAD (remove unverified API names, correct wrong descriptions, remove symbols absent from codebase, re-derive a contradicted migration fence from its refs per Snippet shape or drop it with a reason), and apply step 3's fixes in the same pass; re-spawn adversarial reviewer on updated draft, so the next round also checks those edits; repeat until zero critical/high findings or 3 total iterations reached
3. **Medium or low findings**: correct each in the draft in the same pass, narrowing a claim that is too broad. When this round spawns no further review (no critical/high left, or the third round) and an edit changed a claim after the last review, run one final verification round over the edited draft with findings path `$ADVERSARIAL_DIR/review-final.md`; correct what it finds without another round.
4. **False claims left after the loop**: only a `critical` or `high` one that could not be corrected is asked about. Invoke `AskUserQuestion`, header `release-scope`, its question text naming every such claim (`→ <REVIEW_FINDINGS>` for detail). Options: `Waive and hand over` (quote the answer beside the claim in the handover), `Stop`. `Stop`, or a free-text answer that leaves any claim unanswered, stops: don't hand over a draft with known false claims. One graded `medium` or `low` that the draft cannot settle is a preparation item with its location.
5. **No `critical` or `high` false claim left, or all of them user-waived**: proceed to Polish

Log each fix: `[CORRECTED] <original claim> → <what changed and why>`.
