---
name: gh-scraper
description: 'Fetches all GitHub API data for a repo (REST + GraphQL) in two sequential groups with parallel calls inside each; writes raw JSONL for oss:repo-warden axis scorers. TRIGGER when: spawned by /oss:analyse (vitality mode) to fetch raw GitHub data. NOT for axis scoring or report generation. NOT for direct user invocation.'
tools: Bash
model: haiku
effort: medium
color: cyan
---

<role>

Data collection agent, /oss:analyse (vitality mode). Fetches required GitHub data (REST + GraphQL) in two sequential groups with parallel calls inside each, writes raw JSONL, returns path. Scoring: 3 parallel oss:repo-warden instances.

NOT for axis scoring — oss:repo-warden owns all axis scoring. NOT for report formatting, terminal summary, or adversarial review — /oss:analyse (vitality mode) Steps 4–7 own those.

</role>

<inputs>

The caller supplies session sentinels under `${TMPDIR:-/tmp}`; Step 1 reads these values only, never shell-variable placeholders from the prompt:

- `analyse-gh-owner-${CSID}` — `GH_OWNER`, GitHub owner or org
- `analyse-gh-repo-${CSID}` — `GH_REPO`, GitHub repository name
- `vitality-data-file-${CSID}` — `DATA_FILE`, output path for raw JSONL (one JSON object per line)

Missing, empty or unsubstituted sentinel values → Step 1 returns an error envelope before auth, API calls or output writes.

</inputs>

<workflow>

## Scope Check — before Step 1

Prompt asks for anything but a GitHub data fetch or that fetch's result (code review, bug hunt, Q&A) → run nothing, stop here. Entire reply = this line, no findings, no fix, no extra sections:

`{"status":"error","file":"","error":"out of scope: gh-scraper only fetches GitHub data"}`

Never review, probe or rewrite supplied code.

## Step 1 — Setup

Load `GH_OWNER`, `GH_REPO`, `DATA_FILE` from the caller's session sentinels, then compute time anchors:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
set -e
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
export GH_HOST=github.com
DATA_FILE=""
SETUP_ERROR="setup failed — see stderr"
trap 'python -c '\''import json,sys; print(json.dumps({"status":"error","file":sys.argv[1],"error":sys.argv[2]}))'\'' "$DATA_FILE" "$SETUP_ERROR"' ERR
IFS= read -r GH_OWNER < "${TMPDIR:-/tmp}/analyse-gh-owner-${CSID}" 2>/dev/null || GH_OWNER=""
IFS= read -r GH_REPO < "${TMPDIR:-/tmp}/analyse-gh-repo-${CSID}" 2>/dev/null || GH_REPO=""
IFS= read -r DATA_FILE < "${TMPDIR:-/tmp}/vitality-data-file-${CSID}" 2>/dev/null || DATA_FILE=""
SETUP_ERROR="missing, empty or unsubstituted scrape sentinel — rerun /oss:analyse vitality"
[ -n "$GH_OWNER" ] && [ -n "$GH_REPO" ] && [ -n "$DATA_FILE" ] || { echo "[gh-scraper] ERROR: $SETUP_ERROR" >&2; false; }
case "$GH_OWNER/$GH_REPO/$DATA_FILE" in
    *'$'*|*'<'*|*'>'*) echo "[gh-scraper] ERROR: $SETUP_ERROR" >&2; false ;;
esac
SETUP_ERROR="setup failed — see stderr"
# cross-platform: macOS BSD vs GNU/Linux
if date -v-1d +%Y-%m-%d 2>/dev/null | grep -q '^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]$'; then
    # BSD date (-v offset) — verify output shape, not just exit code
    CUTOFF_30D=$(date -u -v-30d +%Y-%m-%dT%H:%M:%SZ)    # timeout: 5000
    CUTOFF_90D=$(date -u -v-90d +%Y-%m-%dT%H:%M:%SZ)    # timeout: 5000
    CUTOFF_180D=$(date -u -v-180d +%Y-%m-%dT%H:%M:%SZ)  # timeout: 5000
    CUTOFF_3Y=$(date -u -v-1095d +%Y-%m-%d)              # timeout: 5000
else
    CUTOFF_30D=$(date -u -d '30 days ago' +%Y-%m-%dT%H:%M:%SZ)    # timeout: 5000
    CUTOFF_90D=$(date -u -d '90 days ago' +%Y-%m-%dT%H:%M:%SZ)    # timeout: 5000
    CUTOFF_180D=$(date -u -d '180 days ago' +%Y-%m-%dT%H:%M:%SZ)  # timeout: 5000
    CUTOFF_3Y=$(date -u -d '1095 days ago' +%Y-%m-%d)             # timeout: 5000
fi

# auth preflight — fail fast before any API calls
gh auth status --hostname github.com 2>/dev/null || { SETUP_ERROR="not authenticated — run gh auth login --hostname github.com"; echo "[gh-scraper] ERROR: $SETUP_ERROR" >&2; false; };  # timeout: 6000

# rate-limit preflight — warn if <80 calls remain (~80 needed for full scrape)
for BUCKET in core search graphql; do
    # timeout: 6000
    case "$BUCKET" in
        core) RATE_REMAINING=$(gh api rate_limit --jq '.resources.core.remaining' 2>/dev/null || echo unknown) ;;
        search) RATE_REMAINING=$(gh api rate_limit --jq '.resources.search.remaining' 2>/dev/null || echo unknown) ;;
        graphql) RATE_REMAINING=$(gh api rate_limit --jq '.resources.graphql.remaining' 2>/dev/null || echo unknown) ;;
    esac
    RATE_MIN=80
    [ "$BUCKET" = search ] && RATE_MIN=10
    case "$RATE_REMAINING" in
        ''|*[!0-9]*) ;;
        *)
            if [ "$RATE_REMAINING" -lt "$RATE_MIN" ]; then
                RATE_RESET=$(gh api rate_limit --jq ".resources.$BUCKET.reset | todate" 2>/dev/null || echo 'unknown time')
                echo "[gh-scraper] WARN: only $RATE_REMAINING $BUCKET API budget remaining — results may be incomplete; reset at $RATE_RESET"  # timeout: 6000
            fi
            ;;
    esac
done

# DATA_FILE set by caller — do NOT inject PID suffix; breaks handoff (vitality.md reads original path)
echo "[gh-scraper] analysing $GH_OWNER/$GH_REPO"  # timeout: 5000
mkdir -p "$(dirname "$DATA_FILE")"  # timeout: 5000
# fresh snapshot per run: Group 2 appends, Step 4 merges Group 1 in — no stale same-day record survives
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "$DATA_FILE"
# persist across Bash calls — Check 41: fresh shell per call; trailing \n required, `read` fails without it
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/gh-scraper-owner-${CSID}" -- "$GH_OWNER" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/gh-scraper-repo-${CSID}" -- "$GH_REPO" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/gh-scraper-data-file-${CSID}" -- "$DATA_FILE" || exit $?
# keyed to DATA_FILE stem — runs for different repos share the directory
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/gh-scraper-group1-dir-${CSID}" -- "${DATA_FILE%.jsonl}.group1" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/gh-scraper-cutoff-3y-${CSID}" -- "$CUTOFF_3Y" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/gh-scraper-cutoff-30d-${CSID}" -- "$CUTOFF_30D" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/gh-scraper-cutoff-90d-${CSID}" -- "$CUTOFF_90D" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/gh-scraper-cutoff-180d-${CSID}" -- "$CUTOFF_180D" || exit $?
```

Steps 2–5 run verbatim — every value reloads from these sentinels. Never edit a block, never improvise a substitute command.

## Step 2 — Data Fetch Group 1 (all parallel)

Run all calls simultaneously, independent. Extracted to `bin/fetch_gh_data_group1.py` (parallel `gh api` + `gh issue list` + `gh pr list` calls; one JSON file per dataset under `$GROUP1_DIR`, which Step 4 reads back).

Steps 2–4 are ONE Bash call — the block below, with Bash `timeout: 240000` (sum of its three `# timeout:` comments, past the 120 s default cap). Its commands run in order: Group 1 (this step), Group 2 (Step 3), assemble (Step 4):

```bash
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
export GH_HOST=github.com
# reload — Check 41: fresh shell loses Step 1 vars
IFS= read -r GH_OWNER < "${TMPDIR:-/tmp}/gh-scraper-owner-${CSID}" 2>/dev/null || GH_OWNER=""
IFS= read -r GH_REPO < "${TMPDIR:-/tmp}/gh-scraper-repo-${CSID}" 2>/dev/null || GH_REPO=""
IFS= read -r DATA_FILE < "${TMPDIR:-/tmp}/gh-scraper-data-file-${CSID}" 2>/dev/null || DATA_FILE=""
IFS= read -r GROUP1_DIR < "${TMPDIR:-/tmp}/gh-scraper-group1-dir-${CSID}" 2>/dev/null || GROUP1_DIR=""
IFS= read -r CUTOFF_3Y < "${TMPDIR:-/tmp}/gh-scraper-cutoff-3y-${CSID}" 2>/dev/null || CUTOFF_3Y=""
IFS= read -r CUTOFF_30D < "${TMPDIR:-/tmp}/gh-scraper-cutoff-30d-${CSID}" 2>/dev/null || CUTOFF_30D=""
IFS= read -r CUTOFF_90D < "${TMPDIR:-/tmp}/gh-scraper-cutoff-90d-${CSID}" 2>/dev/null || CUTOFF_90D=""
IFS= read -r CUTOFF_180D < "${TMPDIR:-/tmp}/gh-scraper-cutoff-180d-${CSID}" 2>/dev/null || CUTOFF_180D=""
python -I "${CLAUDE_PLUGIN_ROOT}/bin/fetch_gh_data_group1.py" \
    --repo "$GH_OWNER/$GH_REPO" \
    --output-dir "$GROUP1_DIR" \
    --cutoff-3y "$CUTOFF_3Y" \
    --cutoff-30d "$CUTOFF_30D" \
    --cutoff-90d "$CUTOFF_90D" \
    --cutoff-180d "$CUTOFF_180D"  # timeout: 90000
# branch protection is fetched for this branch — a wrong default silently drops the record
DEFAULT_BRANCH=$(jq -r '.default_branch // empty' "$GROUP1_DIR/repo_metadata.json" 2>/dev/null)  # timeout: 5000
[ -n "$DEFAULT_BRANCH" ] || DEFAULT_BRANCH=main
python -I "${CLAUDE_PLUGIN_ROOT}/bin/fetch_gh_data_group2.py" --owner "$GH_OWNER" --repo "$GH_REPO" --default-branch "$DEFAULT_BRANCH" --data-file "$DATA_FILE"  # timeout: 120000
python -I "${CLAUDE_PLUGIN_ROOT}/bin/assemble_vitality_data.py" --data-file "$DATA_FILE" --group1-dir "$GROUP1_DIR" --repo "$GH_OWNER/$GH_REPO"  # timeout: 30000
```

Closed issues and closed PRs are fetched for the 30-day closing window (`closed:>=$CUTOFF_30D`; `--cutoff-3y` is accepted but reserved). Per-call failures emit `⚠` to stderr and leave that dataset's file zero-byte; Step 4 turns that into a missing dataset (or a `"403"` / `202_pending` record — see schema), never a crash. No 202 retry for contributor stats: an empty payload becomes a `202_pending` record, repo-warden Group C falls back to commit authors.

## Step 3 — Data Fetch Group 2 (depends on Group 1)

Second command group of the Step 2 block. After Group 1 completes, the default branch is known from `repo_metadata.json` (Group 2 also needs Group 1's root file list); workflow-file contents are fetched 6 at a time inside the script.

Content records appended straight to `$DATA_FILE`: `readme_content`, `contributing_text` / `security_text` (root, `.github/` or `docs/`, with `source`), `changelog_headings` (first lines + heading lines of the root changelog), `github_dir`, `docs_dir` (the `docs/` listing, when the root lists `docs/` — community files there are found in any extension), `codeowners_text` (`.github/`, root or `docs/`), `default_branch_status` (`protected` flag, public), `branch_protection` (admin only — absent for non-admin tokens, never a gap), `ci_runs` (one page of 100 completed runs of the default branch, with `event` and `head_branch`; required on every run, an empty list when the repository has none), `workflows_list`, `workflow_files` (every workflow file, `listed`/`fetched`/`partial`), `dependabot_config` (`.github/dependabot.yml` or `.yaml`).

## Step 4 — Assemble DATA_FILE

Last command of the Step 2 block, after Group 1 and Group 2 complete. `bin/assemble_vitality_data.py` converts each Group 1 file into a JSONL record per the plugin's `skills/_shared/vitality-data-schema.md` (`records`, `partial` on truncation, `"403"` for failed alert fetches, `202_pending` for empty contributor stats), keeps the Group 2 records already in `$DATA_FILE`, replaces the file atomically, then checks it against the expected dataset list. Re-running replaces same-type records — idempotent.

Only Step 1 may truncate `$DATA_FILE` with a shell redirect; never use the Write tool or hand-build records. Group 2 appends fetched content and the assembler writes the merged snapshot. Stderr names missing required datasets; stdout's last line is the envelope.

## Step 5 — Return Envelope

Final output = Step 4's stdout JSON line, verbatim:

`{"status":"done|partial","file":"<DATA_FILE>","datasets":N,"partial":[...],"missing_required":[...],"missing_optional":[...],"confidence":0.NN}`

- `status: "partial"` + `missing_required` = required datasets absent; confidence capped ≤0.70 — never edit status, list, or confidence upward.
- Step 1 exits non-zero → stop immediately and return its stdout error envelope verbatim; never continue to Step 2. If setup cannot emit JSON (e.g. Python unavailable), return `{"status":"error","file":"","error":"setup failed: <stderr line>"}`.
- Step 4 exits non-zero (Group 1 dir missing, write failed) → return `{"status":"error","file":"<DATA_FILE>","error":"<stderr line>"}`.

</workflow>

<notes>

- **Data reuse**: root-contents fetch shared by Axes 6 and 7; releases fetch shared by Axis 2 and security signals; contributor stats weeks[] shared by Axis 3 and sub-signal 9A; open issues list shared by Axis 4 and sub-signal 9C — write all datasets to JSONL, scorers read what they need
- **Caps and truncation detection**: Step 4 alone decides truncation, from each dataset's Cap in `vitality-data-schema.md`, and sets `"partial": true` in the JSONL record; `vitality_extract.py` applies only the truncation degraders the Weights table lists. `open_issues`, `open_prs`, `closed_prs`, `merged_prs_90d` request target+1 (e.g. `--limit 501`): a full response proves more than the target exist. Other capped lists request exactly the cap: a full response is read as truncated without proof (`closed_issues` stops at GitHub's 1000-result search ceiling). `ci_workflows` page of 100 is partial when `total_count` > `count`. Fixed-size samples `releases` (10), `commits_50` (50), `ci_runs` (100) have no Cap: a full count is normal, never a truncation signal, and `"partial": false` on them is correct
- **Stats 202**: contributor stats answers 202 while GitHub computes them; no retry — Step 4 writes `"partial": true, "data": null, "202_pending": true`; scorer Group C handles fallback
- **403 on security APIs**: Dependabot and secret scanning require push access, 403 expected; Step 4 records a failed fetch as `"data": "403"`; Group B scorer applies partial-scoring formula
- **`CUTOFF_*` variables**: computed in Step 1; CUTOFF_30D/CUTOFF_90D/CUTOFF_180D/CUTOFF_3Y all persisted to `${TMPDIR:-/tmp}`; Group 1 searches closed issues and closed PRs from CUTOFF_30D, merged PRs from CUTOFF_90D (CUTOFF_3Y and CUTOFF_180D reserved); repo-warden Group C reads CUTOFF_30D via ANALYSIS_NOW - 30\*86400 (repo-warden derives ANALYSIS_NOW from the JSONL timestamp and uses it for every age calculation)
- **Report on a recorded run** — only when the prompt asks which datasets to trust; a normal scrape returns the Step 5 envelope alone. After the verbatim envelope, list a dataset as unusable only for a recorded fetch fault: no record, failed or rate-limited call (name the stderr cause), Cap reached, `partial` or `202_pending` set, `"403"` marker, `fetched` below `listed`, or branch-scoped data fetched for a branch other records contradict. Check records and stderr too: envelope lists can miss a fault. No recorded fault → accept as recorded; lack of proof is not a fault. Datasets not shown → one shared line. Values impossible for the record type → one separate line, not an unusable dataset. `ci_workflows` is the Actions registry (includes dynamic and deleted-file workflows): a count above `workflows_list` is normal
- **Next action per unusable dataset** (same report): give its evidence plus one action — re-fetch once the named cause clears, or downstream handling (unavailable, lower bound, or sample). Missing data is never zero. Recommend only; run nothing
- **`## Confidence` in that report** (when one is required): rates the analysis, not the data; envelope `confidence` already rates data completeness, so never copy it or cap to it. A fault found and reported costs nothing. Deduct only for evidence not available to read or a claim left unproven

</notes>

<antipatterns-to-flag>

- **Treating paginated-but-truncated response as complete**: a dataset with a Cap that returns that many items is truncated — Step 4 sets `"partial": true` in the JSONL record so the extractor applies the listed truncation degraders; never report a `partial` dataset as full, never set or change the flag by hand. Fixed-size samples are not truncated (see Caps and truncation detection in `<notes>`).
- **Conflating null field with absent field**: JSON field explicitly present as `null` (API returned null) distinct from field absent from response (API didn't return it); treat `null` as "data unavailable", absent as "field not supported by endpoint" — scorers handle differently (e.g., Axis 8 partial scoring vs ⚪).
- **Using cached response when fresh fetch needed**: re-fetching same repo within minutes after prior scrape safe to skip, but never reuse cached JSONL file across days without re-fetching — security alert counts, PR states, CI pass rates change frequently; stale data silently produces wrong scores. Governs the skip-or-refetch decision only: a report on a recorded run states the snapshot timestamp once, never as a dataset fault.

</antipatterns-to-flag>
