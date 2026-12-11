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
AUDIT_RC=0
_AUDIT_ARGS=(); _AUDIT_N=1
[ -z "$TARGET" ] || { _AUDIT_ARGS[_AUDIT_N]=--tag; _AUDIT_N=$((_AUDIT_N+1)); _AUDIT_ARGS[_AUDIT_N]=$TARGET; _AUDIT_N=$((_AUDIT_N+1)); }
[ -z "$RANGE" ] || { _AUDIT_ARGS[_AUDIT_N]=--range; _AUDIT_N=$((_AUDIT_N+1)); _AUDIT_ARGS[_AUDIT_N]=$RANGE; _AUDIT_N=$((_AUDIT_N+1)); }
AUDIT_OUT=$(python -I "$PLUGIN_ROOT/bin/run_audit_checks.py" "${_AUDIT_ARGS[@]}") || AUDIT_RC=$?  # timeout: 300000
echo "$AUDIT_OUT"
echo "audit-rc: $AUDIT_RC"
printf '%s\n' "$AUDIT_OUT" | awk '/^## dependency CVE scan:$/ { section = NR; missing = 0 } section && NR == section + 1 && $0 == "pip-audit-status: not-installed" { missing = 1 } END { print "PIP_AUDIT_MISSING=" (missing ? 1 : 0) }'
```

`audit-rc: 2` → verdict `BLOCKED`; skip the interpretive steps below. Name the cause from the printed line: `gh not authenticated` (stdout) is a login failure; `run_audit_checks: invalid tag` or `run_audit_checks: invalid --range` (stderr) is a rejected tag or range, never an auth failure. Inside the audit fan-out this is an early stop (`modes/audit.md` §Execution order): stop the Codex runner, spawn no Phases 5–6 agents, and print the verdict only after the join.

After the exit-2 rule, require both `audit-rc: 0` and the final `--- check: end ---` line in the helper output. Any other or missing exit code or a missing end marker → add a `Readiness data` row with `⚠ Incomplete`, give the reason and set the verdict to `BLOCKED`. With both signals present, each `check-incomplete:` line marks the affected check or subsection `⚠ Incomplete`. Record its reason and set the verdict to `BLOCKED` while any such row remains. Each `scan-partial:` line means a scan covered only part of its input: mark that row `⚠` with the reason, never `✓`; it blocks nothing on its own. Use completed sections as evidence for their own rows.

`check-not-applicable: no git remotes` follows a successful, empty Git remote listing. CI, Blocking issues and Open PRs each read `— Not applicable` with detail `No Git remotes`. Continue interpreting the local checks. A failed remote listing produces `check-incomplete:`.

The helper runs version and code-signal scans from the Git worktree root. It skips the root `.worktrees/` container regardless of case and nested checkouts marked by a `.git` file or directory. The Open PRs check reads the default branch through `gh repo view` in the same repository scope as the PR listing.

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

`run_audit_checks.py` runs an installed scanner automatically. The data-gathering block checks the first line of the final dependency CVE section in the same fence as `$AUDIT_OUT`. Only the exact `pip-audit-status: not-installed` signal there indicates a missing tool. With `PIP_AUDIT_MISSING=0`, do not ask about installation or skipping. Report the scan result or failure below. A missing result is incomplete evidence.

`PIP_AUDIT_MISSING=1` → invoke `AskUserQuestion`: "pip-audit not installed — CVE dependency scan will be skipped. Install now (`pip install pip-audit`) and rerun the scan?" Options: (a) Skip CVE check for this run (b) Install and rerun — Recommended.

- **Install and rerun**: install, then re-run the data-gathering block above unchanged — never a bare `pip-audit`, which scans its own environment, not the shipped set. Only the new `## dependency CVE scan:` section matters; gh/git output repeats unchanged:
  ```bash
  pip install pip-audit  # timeout: 90000
  ```
  Fill Dependency CVEs row with real `N deps, M vulns` result, same as any successful scan.
- **Skip**: Dependency CVEs row stays `⚠ pip-audit not installed — CVE scan skipped` — informational soft gap, same convention as Phase 1a's "target version unknown" case (`modes/audit.md`): never added to Findings summary table as own finding, doesn't block `READY` alone.

### Check 6 scope: new versus pre-existing CVEs

`run_audit_checks.py` scans dependency manifests and lockfiles from the checkout. The pinned range supplies the dependency diff used to classify scan results. A moved HEAD or local manifest changes can make the scanned dependency set differ from the pinned end commit's set. In that case, report the CVE result as checkout evidence with pinned range attribution.

**Only packages the release ships count — never the host environment.** With `uv.lock`, `run_audit_checks.py` exports the locked runtime set to `pylock.toml` and audits it with `pip-audit --locked`: `[project].dependencies`, optional-dependency groups not named `dev`/`test`/`tests`/`testing`/`doc`/`docs`/`lint`/`typing`/`bench`/`benchmark`, their transitive requirements, no project itself, no dev or `[tool.uv] default-groups` groups. The export uses `uv export --locked`, so a lock out of date with `pyproject.toml` is skipped rather than audited, and `pylock.toml` keeps packages gated by environment markers, so the result does not depend on the auditing machine's Python or OS. Without a lock, the `[project]` dependencies plus non-dev extras are written to a requirements file and resolved by pip-audit (unlocked: newest allowed versions, markers follow the scanning interpreter). `[dependency-groups]`, test, docs and other dev tooling never count. A verified empty runtime set establishes zero scanned packages; apply the same completion rules below.

The output starts with `scan-target: <what was scanned>`; copy it into the row detail, and mark the row `⚠` when it says `unlocked`. `scan-skipped: <reason>` means there is no completed CVE result: row `⚠ CVE scan skipped — <reason>`, an informational soft gap. The shared dependency deadline covers manifest and exported lock reads, export, the audit command, and result classification. Keep evidence from completed readiness sections when this deadline expires. A `| skipped: K [pkgs]` suffix lists requirements pip-audit could not audit (URL or local paths). Leave them out of `N deps`, mark the row `⚠` and name them.

`bin/run_audit_checks.py` splits the scan by `$RANGE`: a vulnerable package with a recognized added requirement line or changed lock entry in the range's `pyproject.toml`, `uv.lock`, `poetry.lock`, `requirements*.txt`, `requirements/*.txt` or `setup.cfg` diff is **new**. Other vulnerable packages normally read as **pre-existing**. The scan line reads `N deps, M vulns | new: K [pkgs] | pre-existing: P [pkgs]`.

- `new: K` with K > 0 → **red flag**: Dependency CVEs row `✗ K new vulns`, Findings summary `severity: critical` (release verdict `BLOCKED`), detail names the packages found vulnerable in the checkout and the range commits that changed their dependency entries. Fix or pin before release.
- `new: 0`, `pre-existing: P` with P > 0 (shipped packages only) → **warning**: row `⚠ P pre-existing vulns`, detail names the packages, add a Findings row `severity: medium` only. Never blocks alone; the user may ship and track the upgrade separately.
- Both zero → `✓ Clean` only with a complete locked scan, complete range attribution (`| new:` and `| pre-existing:`), and no skipped packages or partial-scan diagnostic. An empty dependency report supports a clean result only when the helper verified an empty runtime set. Keep the unlocked warning for unlocked scans. Both non-zero → report the red flag first, then the warning on its own line.
- `scan-partial: pip-audit returned no record for …` → note the missing locked packages as a coverage gap, and apply the new and pre-existing vulnerability rules to the results that were returned.
- `scan-partial: resolver options changed in requirements files` or `scan-partial: changed dependency line exceeds …` → a global option such as `--find-links` or `-r` changed, or a changed dependency line exceeded the parser's limit after trimming whitespace and comments. Report the attribution gap and any `| unclassified: U [pkgs]` results as a warning. Apply the critical rule to any `new:` vulnerabilities already attributed.
- Line has no `| new:` split (the range diff could not be read) → Dependency CVEs row `⚠ Incomplete` and verdict `BLOCKED`, even when the verified runtime set is empty. Retain any reported vulnerabilities as unclassified and name the missing range attribution. In a partial clone this happens when the changed manifest files are not local, because this diff never fetches them: fetch the missing files, for example with one manual `git diff` over the range, then rerun.
- `pip-audit ran but JSON parsing failed (…)` → nothing was summarised: row `⚠ CVE scan skipped — <reason>`, never `✓ Clean`.
- Limit: attribution uses changed lines. It can miss source-only edits in tool settings or lock metadata and edits limited to an option's continuation lines. A vulnerable transitive dependency counts as new when the diff shows a recognized change for its own package.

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
| CI (last 5 runs) | ✓ Passing / ✗ N failing / — Not applicable | [failing job names or No Git remotes] |
| Blocking issues  | ✓ None / ✗ N open / — Not applicable | [#N title or No Git remotes] |
| Open PRs (default branch) | ✓ None / ⚠ N open / ⚠ Incomplete / — Not applicable | [PR titles, read error or No Git remotes] |
| README aligned   | ✓ / ⚠ Review needed | [reason if flagged] |
| CHANGELOG entry  | ✓ Present / ✗ Missing | [section name or "add [Unreleased]"] |
| Changelog scope  | ✓ Clean / ✗ N flagged | [scope evidence] |
| Changelog evidence | ✓ All sourced / ⚠ N unsourced | [unsourced bullets] |
| Unreleased leftovers | ✓ None / ✗ N hits / ⚠ Incomplete | [`path:line: marker` rows and any coverage gap from `scan_unreleased_leftovers.py`] |
| Version consistent  | ✓ / ⚠ Mismatch | [files and values] |
| Dependency CVEs     | ✓ Clean / ⚠ N pre-existing vulns / ✗ N new vulns | [package names, new first] |
| Scheduled removals  | ✓ All removed / ✗ N still present / ⚠ Version unresolved / ⚠ API unresolved / ⚠ Incomplete | [symbols and `remove_in` versions, pinned locations for unresolved warnings, and any discovery or lookup error] |
| Doc proportionality | ✓ / ⚠ N features undertreated | [undertreated features] |
| Upstream review verdict | ✓ None blocking / ✗ Blocking / ⚠ Incomplete | [validated review fields, lookup error or refused report path] |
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

**Resolved findings read ✓** — a complete check whose findings are all resolved this run (fixed, or reviewed as false positive and accepted by the user) shows `✓`. Detail states the outcome, e.g. `2 fixed; 9 reviewed false positives accepted`. Preserve any incomplete or partial status until the missing coverage is established.

**Terminal output** — after writing report file, print readiness check table (`| Check | Status | Detail |` rows only, no YAML header, no verdict prose) directly to terminal, inline in Claude response. Mandatory even when audit runs as sub-phase of `/release prepare` — never treat table as intermediate pipeline output or route only to report file; must appear in terminal before prepare proceeds to Phase 2.
