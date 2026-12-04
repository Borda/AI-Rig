<!-- file: audit-checks.md — consumers: oss skills/release/modes/audit.md (Phase 2), oss skills/release SKILL.md (Write release draft phase pre-flight) -->

### Data gathering (Checks 1, 2, 3, 4a, 4b, 5, 6 + gh-auth preflight)

In `bin/run_audit_checks.py` — emits sectioned output (`--- check: <name> ---` banners): repo state (`git status`, unreleased commits), CI health (`gh run list`), open issues+PRs, files changed in range, version-declaration grep, release-blocking TODO/FIXME/HACK grep, pip-audit CVE scan of the shipped dependency set (never the host environment). Invokes `bin/parse_audit_json.py` to summarize pip-audit JSON. One fence: `TARGET`, `RANGE` and `$AUDIT_OUT` die at the fence boundary, so scope resolution, the scan and the pip-audit signal all run here:

```bash
# loads: run_audit_checks.py, parse_audit_json.py
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# Mode Detection's parse-skill-flags.py run (same flag list) left CLEAN_ARGS in its sentinel; no re-parse
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/release-clean-args-${CSID}" 2>/dev/null || CLEAN_ARGS=""
TARGET=$(echo "$CLEAN_ARGS" | awk '{print $2}')  # optional target version, positional — flags stripped first
# caller RANGE (branch-aware detection, Shared setup) from its sentinel; fallback: git describe, stable-tag-only filter — matches skill detection
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
if [ -z "$RANGE" ]; then
    LAST_TAG=$(git describe --tags --abbrev=0 --exclude='*rc*' --exclude='*dev*' --exclude='*alpha*' --exclude='*beta*' 2>/dev/null || git rev-list --max-parents=0 HEAD)
    RANGE="$LAST_TAG..HEAD"
fi
echo "audit scope: target=${TARGET:-none} range=$RANGE"
IFS= read -r SHIPPED_TAGS < "${TMPDIR:-/tmp}/release-setup-${CSID}/SHIPPED_ELSEWHERE_TAGS" 2>/dev/null || SHIPPED_TAGS=""
[ -z "$SHIPPED_TAGS" ] || echo "! off-branch tags already shipped: $SHIPPED_TAGS - unreleased-commit and changed-file sections below include their backports; read them against release-shipped-${CSID}"
# slug on its own line: gh text inside python args makes gh-write-guard ask
REPO_SLUG=$(gh repo view --json nameWithOwner --jq .nameWithOwner 2>/dev/null)
AUDIT_OUT=$(python -I "$PLUGIN_ROOT/bin/run_audit_checks.py" \
    --repo "$REPO_SLUG" \
    ${TARGET:+--tag "$TARGET"} \
    ${RANGE:+--range "$RANGE"})  # timeout: 300000
AUDIT_RC=$?
echo "$AUDIT_OUT"
echo "audit-rc: $AUDIT_RC"
printf '%s\n' "$AUDIT_OUT" | grep -q '^pip-audit-status: not-installed' && echo "PIP_AUDIT_MISSING=1" || echo "PIP_AUDIT_MISSING=0"
```

`audit-rc: 2` → verdict `BLOCKED`; skip the interpretive steps below. Name the cause from the printed line: `gh not authenticated` (stdout) is a login failure; `run_audit_checks: invalid tag` or `run_audit_checks: invalid --range` (stderr) is a rejected tag or range, never an auth failure. Inside the audit fan-out this is an early stop (`modes/audit.md` §Execution order): stop the Codex runner, spawn no Phases 5–6 agents, and print the verdict only after the join.

### Check 4a interpretation (after data is in `$AUDIT_OUT`)

Read `README.md`: install/usage match current API, version refs not stale, deprecated APIs have notes. `docs/` exists → read all changed public API sections.

Check `CHANGELOG.md`: `[Unreleased]` or `$TARGET` section covers `$RANGE` commits?

### Check 4b: Doc weight ratio (🚀 Added features)

For each 🚀 Added entry in CHANGELOG `$TARGET`/`[Unreleased]` naming a significant new entity (public skill, command, agent, submodule, mode): compute **doc weight** for it and 2–3 comparable existing features (same task type, mode category, conceptual peer) in relevant README/docs.

Doc weight = `header_score + coverage_score + example_score`:

- `header_score`: H2 = 3, H3 = 2, H4/deeper = 1, no heading = 0
- `coverage_score`: `min(non_blank_lines_in_section / 5, 5)` — non-blank lines from feature heading to next same-or-higher heading
- `example_score`: fenced code blocks in section, capped at 3

Weight ratio = `new_feature_weight / mean(comparable_weights)`. Flag **HIGH** (UNDERTREATED) if ratio < 0.5. Report: `- [UNDERTREATED] <feature>: weight N vs peers M1/M2 (ratio R)`. Add to findings table, `severity: high`.

### Check 5 interpretation

All version declarations in `version-consistency` section must match. `$TARGET` given → verify or flag needs bump.

### Check 6 interpretation: pip-audit gap (after data is in `$AUDIT_OUT`)

`run_audit_checks.py` stays non-interactive — if `pip-audit` missing, prints machine-readable line (`pip-audit-status: not-installed`) instead of prompting. The data-gathering block greps it in the same fence and prints `PIP_AUDIT_MISSING=0|1` — a separate fence would see an empty `$AUDIT_OUT` and never fire the gate.

`PIP_AUDIT_MISSING=1` → invoke `AskUserQuestion`: "pip-audit not installed — CVE dependency scan will be skipped. Install now (`pip install pip-audit`) and rerun the scan?" Options: (a) Skip CVE check for this run (b) Install and rerun — Recommended.

- **Install and rerun**: install, then re-run the data-gathering block above unchanged — never a bare `pip-audit`, which scans its own environment, not the shipped set. Only the new `## dependency CVE scan:` section matters; gh/git output repeats unchanged:
  ```bash
  pip install pip-audit  # timeout: 90000
  ```
  Fill Dependency CVEs row with real `N deps, M vulns` result, same as any successful scan.
- **Skip**: Dependency CVEs row stays `⚠ pip-audit not installed — CVE scan skipped` — informational soft gap, same convention as Phase 1a's "target version unknown" case (`modes/audit.md`): never added to Findings summary table as own finding, doesn't block `READY` alone.

### Check 6 scope: new versus pre-existing CVEs

**Only packages the release ships count — never the host environment.** With `uv.lock`, `run_audit_checks.py` exports the locked runtime set to `pylock.toml` and audits it with `pip-audit --locked`: `[project].dependencies`, optional-dependency groups not named `dev`/`test`/`tests`/`testing`/`doc`/`docs`/`lint`/`typing`/`bench`/`benchmark`, their transitive requirements, no project itself, no dev or `[tool.uv] default-groups` groups. The export uses `uv export --locked`, so a lock out of date with `pyproject.toml` is skipped rather than audited, and `pylock.toml` keeps packages gated by environment markers, so the result does not depend on the auditing machine's Python or OS. Without a lock, the `[project]` dependencies plus non-dev extras are written to a requirements file and resolved by pip-audit (unlocked: newest allowed versions, markers follow the scanning interpreter). `[dependency-groups]`, test, docs and other dev tooling never count. A project with no runtime dependencies scans an empty set and reads clean.

The output starts with `scan-target: <what was scanned>`; copy it into the row detail, and mark the row `⚠` when it says `unlocked`. `scan-skipped: <reason>` (no readable `[project]` table, dynamic dependencies without a lock, `uv.lock` present but `uv` missing, `uv export` failed or the lock is out of date, or a scan step timed out) means nothing was scanned: row `⚠ CVE scan skipped — <reason>`, an informational soft gap like the missing-pip-audit one, never a finding and never a scan of installed packages. A `| skipped: K [pkgs]` suffix on the scan line lists requirements pip-audit could not audit (URL or local paths); they are not in `N deps`: mark the row `⚠` and name them.

`bin/run_audit_checks.py` splits the scan by `$RANGE`: a vulnerable package whose requirement or lock entry was added or version-changed in the range's `pyproject.toml`, `uv.lock`, `poetry.lock`, `requirements*.txt` or `setup.cfg` diff is **new**; every other vulnerable package is **pre-existing**. The scan line reads `N deps, M vulns | new: K [pkgs] | pre-existing: P [pkgs]`.

- `new: K` with K > 0 → **red flag**: Dependency CVEs row `✗ K new vulns`, Findings summary `severity: critical` (release verdict `BLOCKED`), detail names the packages and the range commits that introduced them. The release shipped the vulnerability; fix or pin before release.
- `new: 0`, `pre-existing: P` with P > 0 (shipped packages only) → **warning**: row `⚠ P pre-existing vulns`, detail names the packages, add a Findings row `severity: medium` only. Never blocks alone; the user may ship and track the upgrade separately.
- Both zero → `✓ Clean`. Both non-zero → report the red flag first, then the warning on its own line.
- Line has no `| new:` split (pip-audit JSON parse failed, or script run outside a git range) → treat every vuln as unclassified `⚠`, never as new, and say the scope could not be determined.
- Limit: a vulnerable transitive dependency pulled in by a new direct dependency counts as new only when the lock file diff shows it; without a lock file in the repo it reads pre-existing.

### Output

Print readiness report:

> Template notes, not part of the report:
>
> - Release mode detail gives the pending cherry-pick subject count, or “—” for a linear release; this detail is informational and never blocks release by itself.
> - Changelog scope detail names the commit SHA and non-PR merge SHA, or says “already released in” followed by the section name.
> - Changelog evidence lists Unreleased bullets with no PR number and no commit sha in any form (`(#N)`, `([#N](url))`, `(sha7)`), taken from the changelog audit's "unsourced entry" rows.
> - Doc proportionality names features lacking a dedicated section or example, or having thin coverage.
> - Upstream review detail includes the report path and outcome from Phase 1b; Codex audit detail summarizes Phase 2a findings.
> - Next steps gives concrete ordered actions, such as resolving open PRs, rerunning the audit, and preparing the release.

```markdown
---
repo: [repo-name]
date: [YYYY-MM-DD]
version: [version or "next"]
range: [range]
mode: [linear | stable-branch (cherry-pick)]
commits: [N non-merge commits]
verdict: [READY | NEEDS_ATTENTION | BLOCKED]
---

## Release Readiness — [repo] [version or "next release"]
Date: [date] | Range: [last-tag]..HEAD ([N] commits)

| Check            | Status | Detail |
|------------------|--------|--------|
| Release mode     | Linear / Stable-branch (cherry-pick) | [pending subject count or —] |
| Working tree     | ✓ Clean / ⚠ N files | [filenames if dirty] |
| CI (last 5 runs) | ✓ Passing / ✗ N failing | [failing job names] |
| Blocking issues  | ✓ None / ✗ N open | [#N title] |
| Open PRs (main)  | ✓ None / ⚠ N open | [PR titles] |
| README aligned   | ✓ / ⚠ Review needed | [reason if flagged] |
| CHANGELOG entry  | ✓ Present / ✗ Missing | [section name or "add [Unreleased]"] |
| Changelog scope  | ✓ Clean / ✗ N flagged | [scope evidence] |
| Changelog evidence | ✓ All sourced / ⚠ N unsourced | [unsourced bullets] |
| Unreleased leftovers | ✓ None / ✗ N hits | [`path:line: marker` rows from `scan_unreleased_leftovers.py`] |
| Version consistent  | ✓ / ⚠ Mismatch | [files and values] |
| Dependency CVEs     | ✓ Clean / ⚠ N pre-existing vulns / ✗ N new vulns | [package names, new first] |
| Scheduled removals  | ✓ All removed / ✗ N still present | [symbol names with `remove_in` version] |
| Doc proportionality | ✓ / ⚠ N features undertreated | [undertreated features] |
| Upstream review verdict | ✓ None blocking / ✗ Blocking | [review result] |
| Codex adversarial audit | ✓ Clean / ⚠ N findings / ⚠ not completed (<fault>) / — skipped (codex unavailable) | [audit findings; not completed: unreviewed groups and skipped paths, never verdict-blocking] |

### Verdict
**READY** — no blockers. Run `/release prepare <version>` to write artifacts.
— or —
**NEEDS_ATTENTION** — N items before release:
- ✗ [blocking item]
- ⚠ [recommended item]

### Next steps
[next actions]
```

**Resolved findings read ✓** — a row whose findings are all resolved this run (fixed, or reviewed as false positive and accepted by the user) shows `✓`, never `⚠`/`✗`. Detail states the outcome, e.g. `2 fixed; 9 reviewed false positives accepted`. `⚠`/`✗` stay only for findings still open; never keep `⚠` on a row because it once had hits or an override was needed.

**Terminal output** — after writing report file, print readiness check table (`| Check | Status | Detail |` rows only, no YAML header, no verdict prose) directly to terminal, inline in Claude response. Mandatory even when audit runs as sub-phase of `/release prepare` — never treat table as intermediate pipeline output or route only to report file; must appear in terminal before prepare proceeds to Phase 2.
