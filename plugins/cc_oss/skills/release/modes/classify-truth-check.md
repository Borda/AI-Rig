<!-- file: classify-truth-check.md — consumers: release/SKILL.md, release/modes/scope-validation.md (Classify each change + Truth check + Breaking-change classification phases; loaded once, all three phases read from that single load) -->

## Classify each change

**Net-state principle**: classify only HEAD state, not development journey. Feature added then removed within range = net effect zero — omit from DRAFT.md (Notable changes, Spotlights). Exception: a `REVERT_SET` pair (SKILL.md "Detect revert pairs") is recorded under CHANGELOG's 🔄 Reverted only ("Audit changelog"), never in DRAFT.md. The Net-state principle also covers added-then-renamed: a symbol/config-key/extra introduced and renamed within range never shipped under the old name — classify as 🚀 Added under the final name, never ⚠️ Breaking Changes for the rename. A squash-merge commit body narrating internal branch history (e.g. "rename X to Y") is not evidence the rename crossed a release boundary — check the baseline tag (Truth check, below) before trusting it.

**Cross-cycle extension** (`--append` only): the Net-state principle above applies within `$RANGE`; Gather changes' "Cross-cycle revert/pivot detection" extends it *across* append cycles — a revert or symbol pivot that supersedes a bullet a PRIOR cycle already wrote into `DRAFT.md`/`$CHANGELOG_FILE` nets to a removal of that stale entry, not an additive one. See Gather changes for the detection rule; classify each in-scope item against `CROSS_CYCLE_MATCH` before finalizing this table.

**PR accumulation**: list ALL contributing PR numbers for net-surviving entry. **Same category only** — two PRs merge under one bullet only when both classify into SAME section. Later PR fixing bug in same-range feature = own 🔧 Fixed entry. **Trivial-fix exception**: fix or doc tweak with no standalone user-visible effect folds into parent Added bullet. When in doubt: separate entries safer

**Mandatory evidence link**: every surviving category entry — DRAFT.md Notable changes and CHANGELOG sections alike — carries its source: DRAFT.md ends `(#N)`, CHANGELOG ends `([#N](url))` per `guidelines/writing-rules.md`, and either uses `(sha7)` (commit sha shortened to 7 chars) when no PR exists (direct commit to default branch) — never a bare bullet with no reference. The DRAFT.md Summary hook, win bullets and upgrade call carry no refs by design; verify each against the sourced entries it summarises instead. This is the evidence trail, not decoration: a bullet the audit can't trace back to a PR/commit is unverifiable and must be dropped or fixed before write, never shipped unsourced. One PR spanning multiple categories (e.g. fix + addition + behaviour change in the same PR) gets one entry per category, each carrying that PR's own `(#PR)` — never folded into a single cross-category bullet. Within ONE category, one PR still gets exactly one entry — the "Same category only" merge rule above governs multiple *different* PRs sharing a bullet, not a single PR's own output.

**Commit-label distrust**: `fix:`/`feat:`/etc. type prefix and subject line are self-reported by the author, not verified — a commit titled `fix: progress bar` can in fact reintroduce a feature, and a mislabeled subject slips through unnoticed more often than a mislabeled body trailer. Classify from the actual diff (files touched, symbols added/changed, net behavior at HEAD), never from the type prefix or subject text alone — treat both as a hint to check, not a verdict.

**SHA tracking (for provenance)**: alongside PR numbers, also retain the full commit ID(s) from Git without truncation contributing to each net-surviving entry — already visible in context from Gather changes' `git log $RANGE --no-merges --format="--- %H%n%B"` output. Needed downstream by the Provenance record step (`release-draft-template.md` "Post-write bookkeeping"), which derives each sha's content-stable `git patch-id --stable` for the actual store key — a bullet folding N squashed commits keeps all N shas, each mapped to that one bullet's final text once written.

Section order (fixed): 🚀 Added → ⚠️ Breaking Changes → 🌱 Changed → 🗑️ Deprecated → ❌ Removed → 🔧 Fixed → 🔒 Security → 🔄 Reverted

| Category | Section | What goes here |
| -- | -- | -- |
| New Features | 🚀 Added | User-visible additions |
| Breaking Changes | ⚠️ Breaking Changes | Behavior verified at `$BASELINE_REF` stops working without published deprecation evidence. |
| Improvements | 🚀 Added or 🌱 Changed | Enhancements to existing behavior |
| Performance | 🚀 Added / 🔧 Fixed / 🌱 Changed | Quantitative claims require benchmark evidence; else rewrite to "improved performance" without number. |
| Deprecations | 🗑️ Deprecated | Old API still works; scheduled removal; replacement exists |
| Removals | ❌ Removed | Public behavior disappeared after a caller-visible warning or deprecation notice verified at `$BASELINE_REF`. |
| Bug Fixes | 🔧 Fixed | Correctness fixes |
| Security | 🔒 Security | Security fixes + CVE dep updates. Security-intent keywords in body always classify here regardless of commit type. OMIT-INTERNAL does NOT apply. |
| Internal | *(omit)* | Refactors, CI/tooling, deps, housekeeping — omit unless user-impacting (a raised runtime minimum is never Internal) |
| Reverted | 🔄 Reverted (CHANGELOG only) | Introduced AND reverted within range (REVERT_SET) — net effect zero; omitted from DRAFT.md per Net-state principle |

**Raised dependency minimum**: a higher lower bound on a declared runtime requirement (required dependencies and optional-dependency extras, including a first lower bound on a previously unbounded one) is always ⚠️ Breaking Changes: users held below the new minimum cannot take the release. No deprecation can precede it, so never classify it as 🗑️ Deprecated, ❌ Removed (📅 Scheduled) or Internal, whatever the commit type, author (bot bumps included) or changed paths. Find it by comparing the manifest declarations at `$BASELINE_REF` and HEAD, not from codemap or commit text; one item per package. Lockfile-only updates and development, test, build or CI dependencies do not count. It needs a minor release or above: never ship it in a patch (bug-fix) release, and report a patch target version as wrong.

**Same-release feature+fix dedup**: Fold a fix to never-published behavior into 🚀 Added or omit it. If the fix also changes a different, already-published behavior, surface that part as ⚠️ Breaking Changes only after verifying the affected behavior at `$BASELINE_REF`. The commit body's claim of a caller-visible change is a lead for verification.

**Breaking vs Deprecated vs Removed**: If the old call still works, classify as Deprecated. Classify a removal as ❌ Removed only when `$BASELINE_REF` shows both the old public behavior and a caller-visible deprecation warning or published deprecation notice for it. A prior-deprecation claim in a commit body is a lead for checking that baseline. If the published behavior stops working and the baseline has no such warning or notice, classify as ⚠️ Breaking Changes. If baseline evidence is inconclusive, qualify the claim and resolve it in Truth check before assigning either category. When a bug fix changes behavior users relied on, use 🌱 Changed unless `$BASELINE_REF` proves the behavior was published and the correction causes widespread breakage.

**OMIT-INTERNAL body-signal override**: commit body contains "No code changes", "no user-facing changes", "internal only", "no public API changes", "internal buffer changes only", "internal restructure" OR all paths under `.github/`, `ci/`, `scripts/`, `Makefile`, `*.yml` under `.github/` → classify as Internal. **Exception**: investigate a BREAKING CHANGE footer and override the omission when user-visible breakage is verified against `$BASELINE_REF`.

**Cherry-pick annotation (stable-branch mode)**: when `$CHERRY_PICK_SUBJECTS` set, match subject against it. Match → append "(backported from $SOURCE_TAG_REF)". Subject-text matching is heuristic — verify manually for generic subjects.

**Self-correction discipline**: present only final corrected table — no intermediate classifications.

## Truth check

Gate — runs after Classify, before Audit changelog.

**Resolve the published baseline** before inline or delegated classification. Shared setup pins the commit for the newest tag in `SHIPPED_ELSEWHERE_TAGS`, or `LAST_TAG` when the list is empty. It prints `BASELINE_FILE` with a distinct path for this invocation. Pass that literal path as `BASELINE_FILE` to this block and every later block that reads it. Use the path printed by this invocation's setup even when another invocation in the same session has since run setup. An initial commit used as a range base supplies no publication evidence.

```bash
IFS= read -r BASELINE_REF 2>/dev/null < "${BASELINE_FILE:-}" || BASELINE_REF=""
printf 'BASELINE_REF=%s\n' "$BASELINE_REF"
```

Use the printed `BASELINE_REF` for every published-baseline comparison in this invocation, including promotion, the Draft migration guide's Snippet shape, and subsequent migration verification. Fresh shells read `BASELINE_REF` from the path printed by this invocation's Shared setup. A blank or missing value leaves the old side unverified and rules out a Before snippet. The start of `$RANGE` can be an append marker and supplies no publication evidence.

**Scope**: 🚀 Added, ⚠️ Breaking Changes, 🌱 Changed, ❌ Removed naming a symbol. Skip: 🔧 Fixed, 🔒 Security, 🗑️ Deprecated, 🔄 Reverted. Migration fences of 🗑️ Deprecated items are still checked despite this skip — by adversarial review dimension 1 (`modes/adversarial-review.md`). A ❌ Removed claim needs the opposite HEAD result from Added/Changed: the old name must be gone.

**File set**: not source extensions alone — a public surface can be a `pyproject.toml`/`setup.cfg` extra or config key, invisible to symbol-only tooling (codemap's `fn-rdeps` included). Check code definitions in source (`*.py *.ts *.js *.go *.rs`) and exact key/extra declarations in manifest/config files (`pyproject.toml setup.cfg *.toml`) separately. A mention in a docstring, comment, or reference is not a definition.

For each in-scope change, check the final name at HEAD for 🚀 Added/🌱 Changed and the old name at the published baseline for ⚠️ Breaking Changes/❌ Removed/renames. Use the **same claim-specific declaration predicate at both refs**. For Python, set `PUBLIC_PATH` to the repository-relative `.py` path of the actual public module named by the claim.

- Unknown path or class-method coordinate → inconclusive and manual inspection; never scan unrelated files for a bare name.
- The AST probe below proves only a module-level binding candidate in that exact file, including direct definitions, assignments, imports, and literal module-level `add_argument` flags. Exit 0 = candidate binding present; 2 = inconclusive, including every unmatched, unsupported, or parse/command failure.
- Confirm the candidate's public export or entry point at `$BASELINE_REF` and HEAD (for example package `__init__.py` or `__all__`) before marking the claim truth-checked.
- Set `REF` to `$BASELINE_REF` and `SYMBOL` to the old name, then set `REF` to `HEAD` and `SYMBOL` to the category-appropriate name. Use the corresponding `PUBLIC_PATH` at each ref. Codemap's HEAD index can locate current candidates.
- Establish absence through explicit source review of the relevant public surface; if it remains uncertain, keep the claim qualified.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
python -I "$PLUGIN_ROOT/bin/symbol_exists_at_ref.py" "$REF" "$SYMBOL" "$PUBLIC_PATH"  # timeout: 45000
```

If the baseline is unresolved, keep the claim qualified as not baseline-verified. For TypeScript/JavaScript/Go/Rust, inspect a declaration at each ref in `git show <ref>:<path>`. A raw `git grep -w` hit only locates a candidate. For a manifest/config claim, use `git grep -nF '<name>' <ref> -- 'pyproject.toml' 'setup.cfg' '*.toml'` to locate candidates at both refs, then confirm the exact key/extra declaration and relevant section. A command or parse failure leaves presence inconclusive.

**Category-specific outcomes**: 🚀 Added/🌱 Changed final name present at HEAD → keep (note "truth-checked"); absent → remove from the classified table and append `REMOVED: <item> — symbol not found in HEAD` using **Waived changes ledger** below. This prefix matches the delegated gather's records.

Cannot determine current state → keep with "(not HEAD-verified)" qualifier.

For ❌ Removed, old name **present at the published baseline and absent at `HEAD`** → **keep the ❌ Removed claim** only with published deprecation evidence at `$BASELINE_REF`. If the baseline had no applicable warning or notice, reclassify under ⚠️ Breaking Changes after verifying that the old public behavior shipped and no longer works. Old name still present at HEAD → remove the removal claim and append `REMOVED: <item> — old name still present in HEAD` to `$WAIVED_FILE`. Correct its category only when the diff proves another user-visible change. If the old name is absent at the published baseline, omit the removal claim and append `REMOVED: <item> — old name absent at <BASELINE_REF>, never shipped` to `$WAIVED_FILE`. Add a replacement entry only when its final name exists at HEAD. An unresolved baseline or inconclusive deprecation evidence keeps the qualified claim.

For ⚠️ Breaking Changes / rename claims, unresolved `$BASELINE_REF` → keep the claim with "(not baseline-verified)". Old name absent at `$BASELINE_REF` and a final name exists at HEAD → reclassify as 🚀 Added (final name only) and append `NET-STATE-ADD: ⚠️ Breaking Changes: <item> — <old_name> absent at <BASELINE_REF>, reclassified as Added` using **Waived changes ledger** below. This started life as a ⚠️ Breaking Changes claim: in delegated (`prepare`/`audit`) mode it must still count into the returned envelope's `unconfirmed_breaking` and pass the Delegation strategy's item-evidence `AskUserQuestion` gate. Inline modes apply that same gate after Truth check. If no final name exists, omit the unsupported claim and record `REMOVED: ⚠️ Breaking Changes: <item> — no final name exists in HEAD` instead.

Gate loop (max 3 iterations): truth-check → remove unverified → re-run on updated set → after 3 iterations record remaining unverified claims for the run's final reply and proceed (text written before a tool call can arrive as an empty progress update).

Runs before Identify highlights — highlights and demo must never reference unverified items.

## Waived changes ledger

Every exclusion made against a baseline/HEAD check — `REMOVED:`, `NET-STATE-ADD:` here; `CROSS_CYCLE_MATCH:` (Gather changes) and `POST_MERGE_REMOVE:` (`release-draft-template.md`) elsewhere in this skill — is a claim that a real commit made it into range but did not survive into the release the reader sees. Dropping it silently loses that audit trail; it goes to a dedicated ledger instead, never `$GATHER_FILE` (subagent-owned, retried independently — an orchestrator-side append would mix writers and vanish on a gather retry).

`$WAIVED_FILE` (`.temp/release-waived-$BRANCH-$DATE-<unique suffix>`) is created atomically once per invocation, alongside `$GATHER_FILE`, before Gather changes runs (`SKILL.md`'s Delegation strategy step 1, `modes/delegation.md`, for `prepare`/`audit`; the `notes`/`demo` inline setup block otherwise). The sentinel identifies this invocation's ledger across fresh shells. For a model-written waiver, read the ledger path from that sentinel, then use the Write tool to stage the complete record in `$WAIVED_FILE.rec`, one record per line. Only after the staging write succeeds, run this fixed block to append the staged records:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r WAIVED_FILE < "${TMPDIR:-/tmp}/release-waived-${CSID}" 2>/dev/null || WAIVED_FILE=""
[ -n "$WAIVED_FILE" ] && [ -f "$WAIVED_FILE" ] && [ -s "$WAIVED_FILE.rec" ] || { echo "Error: waiver ledger or staged record missing" >&2; exit 1; }
python -I "$PLUGIN_ROOT/bin/append_ledger.py" "$WAIVED_FILE"  # timeout: 3000
```

`notes`/`demo`/plain `--append` modes: this file **is** the deliverable — no further copy. `prepare` mode: consolidated into `releases/$VERSION/waived-changes.md` at the end of the pipeline (see `modes/prepare.md` Phase 6).

## Breaking-change classification

Gate — runs after Truth check, before Audit changelog. Labels each diff-derived public symbol **Breaking** (external caller) or **internal** (same-package caller only), and drafts migration evidence lines.

**Codemap-gated** — `fn-rdeps` needs a v3 index. No index → skip; keep the human Classify labels as-is.

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# Reload RANGE (Check 41: fresh shell)
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
CODEMAP_OK=$(codemap-py query list 2>/dev/null | wc -l)  # timeout: 5000
# 0 = no index → skip this phase entirely (human Classify labels stand)
```

When `CODEMAP_OK` non-zero:

1. Extract changed public symbols (`__init__.py` surface) by comparing the published baseline to the release range endpoint. Bind this invocation's `BASELINE_FILE` literal before running the block.
   ```bash
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
   export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
   IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
   [ -n "$RANGE" ] || { echo "! BLOCKED — release-range sentinel missing; Breaking classification not run (human Classify labels stand, report as unverified)"; exit 1; }
   IFS= read -r BASELINE_REF 2>/dev/null < "${BASELINE_FILE:-}" || BASELINE_REF=""
   [ -n "$BASELINE_REF" ] || { echo "Published baseline unresolved; skipping Breaking promotion (keep qualified classifications)"; exit 0; }
   CHANGED_SYMBOLS=$(python -I "$PLUGIN_ROOT/bin/extract_changed_symbols.py" "$BASELINE_REF..${RANGE##*..}") || exit $?  # timeout: 75000
   [ -n "$CHANGED_SYMBOLS" ] || { echo "No changed public symbols — skipping Breaking classification"; exit 0; }
   printf '%s\n' "$CHANGED_SYMBOLS"
   ```
2. Resolve each printed bare name to a `module::symbol` qname (skip test modules) and build one `fn-rdeps --exclude-tests` batch query per resolved qname. Removed public name (no `find-symbol` match) → still add its `<pkg>::<name>` qname so `fn-rdeps` errors and the helper labels it Breaking-removed. Write the query array with the Write tool to `$QUERIES_FILE` = `.temp/release-breaking-queries-$BRANCH-$DATE.json` (`BRANCH`/`DATE` from `${TMPDIR:-/tmp}/release-setup-${CSID}/`):
   ```json
   [{"cmd": "fn-rdeps", "args": ["<module>::<symbol>", "--exclude-tests"]}]
   ```
3. Classify in one batched pass (one process, one coverage block) — pipe batch output through the classifier:
   ```bash
   PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
   export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
   IFS= read -r BRANCH < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH" 2>/dev/null || BRANCH=""
   IFS= read -r DATE < "${TMPDIR:-/tmp}/release-setup-${CSID}/DATE" 2>/dev/null || DATE=""
   QUERIES_FILE=".temp/release-breaking-queries-$BRANCH-$DATE.json"
   BREAKING_FILE=".temp/release-breaking-$BRANCH-$DATE.json"
   [ -s "$QUERIES_FILE" ] || { echo "! BLOCKED — $QUERIES_FILE missing or empty; write the step-2 query array first"; exit 1; }
   mkdir -p .temp  # timeout: 5000
   # A removed name's fn-rdeps error is usable input. Hold stdout until the classifier accepts the batch.
   CLASSIFY_RC=0
   CLASSIFICATION=$({ codemap-py query batch "$QUERIES_FILE" 2>/dev/null || true; } \
     | python -I "$PLUGIN_ROOT/bin/classify_breaking.py") || CLASSIFY_RC=$?  # timeout: 15000
   [ "$CLASSIFY_RC" -eq 0 ] || { echo "! classify_breaking.py rc=$CLASSIFY_RC — Breaking classification failed; human Classify labels stand, report as unverified"; exit 1; }
   printf '%s\n' "$CLASSIFICATION" | python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$BREAKING_FILE" - || { echo "! BLOCKED — cannot publish $BREAKING_FILE — human Classify labels stand, report as unverified"; exit 1; }
   python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-breaking-file-${CSID}" -- "${BREAKING_FILE:-}" || exit $?
   ```

`classify_breaking.py` output: `{breaking:[{symbol,package,external_callers|reason}], internal:[...], query_complete, migration_lines}`. "External caller" = caller whose top-level package differs from the symbol's own package.

**Apply**:

- Every `breaking` symbol not already under ⚠️ Breaking Changes → treat as a proposed promotion, citing its external callers as evidence. Do not move it or draft migration output until the gate below accepts it.
- `migration_lines` = the affected call-site draft — carry into **Draft migration guide** (`breaking_callers` findings) only for an approved Breaking classification; each external call site is listed as an evidence line under its symbol's one before→after snippet, never a snippet of its own (Snippet shape, Draft migration guide).
- `internal` symbols → leave under their human Classify label (🚀 Added / 🌱 Changed); a same-package-only caller is not a downstream break.
- `query_complete:false` → label the evidence "possibly-incomplete (codemap coverage partial)" rather than dropping it; do not silently trust it as exhaustive.

**Post-promotion baseline and item-approval gate** — runs after codemap classification, before Audit changelog and every release artifact. For each proposed Added/Changed → ⚠️ Breaking Changes promotion, re-run the category-specific Truth check on the old public behavior/name at the stored `$BASELINE_REF` and on the relevant HEAD surface. The promotion needs its own Breaking evidence.

- Show the exact item, baseline and HEAD evidence or uncertainty, external caller evidence, and proposed final category through `AskUserQuestion`.
- If the old behavior did not ship at `$BASELINE_REF`, retain Added/Changed and omit its Breaking migration line. Inconclusive baseline or HEAD evidence leaves the proposed Breaking classification unverified.
- Proceed only after explicit approval of the final category for **each** proposed promotion; ambiguous or absent response aborts before artifact writes.
- Record the decision and evidence in the gather findings used by downstream phases so highlights, changelog, and migration use the same accepted category.
- This gate also applies if a delegated classifier proposes a promotion during `prepare`/`audit`; complete it before Phase 2b writes the changelog.

This phase can block on a promoted claim with missing evidence or approval; internal-only results remain under their original category.
