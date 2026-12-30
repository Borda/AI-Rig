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

**CI row**: the helper lists every run of the pinned end commit under `## release head <sha>:`, each marked `"gate":"required"` (`push`, `pull_request`, `pull_request_target` or `merge_group`, or an unreadable event) or `"gate":"optional"` (scheduled, manual and every other event), and the five newest branch runs under `## latest branch runs:`. A run is failing when its `conclusion` is `failure`, `timed_out` or `startup_failure`. A finding from failing required head runs names the workflow (`name` plus its ID from `gh run view <databaseId> --json workflowDatabaseId`) and `event` of each one, and closes only when every workflow and event it names has a finished, passing run on the final release head. `ci-head: no-runs`, or only unfinished required head runs → `⚠ No finished run on head`: judge the listed branch runs and optional head runs as usual and never block on the missing run. The head is listed once per required event and once unfiltered: a capped required listing prints `check-incomplete:`, while `scan-partial:` on the unfiltered one (optional runs may be missing) is a coverage gap like any other.

`check-not-applicable: no git remotes` follows a successful, empty Git remote listing. CI, Blocking issues and Open PRs each read `— Not applicable` with detail `No Git remotes`. Continue interpreting the local checks. A failed remote listing produces `check-incomplete:`.

The helper runs version and code-signal scans from the Git worktree root. It skips the root `.worktrees/` container regardless of case and nested checkouts marked by a `.git` file or directory. The Open PRs check reads the default branch through `gh repo view` in the same repository scope as the PR listing.

### Check 4a interpretation (after data is in `$AUDIT_OUT`)

Read `README.md`: install/usage match current API, deprecated APIs have notes. A ref to the last released version as the current one only waits for this release: a preparation item, listed with its `path:line`. A ref to any other outdated version → README row `⚠` and a preparation item. `docs/` exists → read all changed public API sections. A public function, class, command or option that `$RANGE` adds and neither the README nor `docs/` mentions → README row `⚠` and a preparation item.

Check `CHANGELOG.md`: `[Unreleased]` or `$TARGET` section covers `$RANGE` commits?

### Check 4b: Doc weight ratio (🚀 Added features)

For each 🚀 Added entry in CHANGELOG `$TARGET`/`[Unreleased]` naming a significant new entity (public skill, command, agent, submodule, mode): compute **doc weight** for it and 2–3 comparable existing features (same task type, mode category, conceptual peer) in relevant README/docs.

Doc weight = `header_score + coverage_score + example_score`:

- `header_score`: H2 = 3, H3 = 2, H4/deeper = 1, no heading = 0
- `coverage_score`: `min(non_blank_lines_in_section / 5, 5)` — non-blank lines from feature heading to next same-or-higher heading
- `example_score`: fenced code blocks in section, capped at 3

Weight ratio = `new_feature_weight / mean(comparable_weights)`. Flag **UNDERTREATED** if ratio < 0.5. Report: `- [UNDERTREATED] <feature>: weight N vs peers M1/M2 (ratio R)`. A preparation item, not a finding.

### Check 5 interpretation

All version declarations in `version-consistency` section must match. They disagree with each other → a finding, row `⚠ Mismatch`. They agree → never a finding: row `✓`, and when it is not `$TARGET` the pending version bump is a preparation item (`SKILL.md` §Release finding scope) with the detail `<agreed version> now, bump to $TARGET pending`; no target → `<agreed version>, last release <version>`. Naming both versions lets the user spot a wrong one.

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

`bin/run_audit_checks.py` splits the scan by `$RANGE`: a vulnerable package is **new** when `pyproject.toml` declares a requirement for it that no shipped group had at the tag, or when the range's `uv.lock`, `poetry.lock`, `requirements*.txt`, `requirements/*.txt` or `setup.cfg` diff adds a recognized requirement line or, while the declared requirements changed too, changes its lock entry. Declarations are compared by meaning: spacing, case, order, a comment or another group make nothing new. When they cannot be compared, added requirement lines of `pyproject.toml` count instead. Another vulnerable package is **pre-existing** only when the range start carries a stable release tag and the release changes no dependency: the declared runtime requirements (extras compared per group) and, with a `uv.lock`, every locked package are identical at that tag, at the pinned range end and in the checkout the scan reads, the project's own version ignored, and the range changes no `poetry.lock`, `requirements*.txt` or `setup.cfg`, a `setup.cfg` edit of any kind included. It is **lock-only** when the same comparison finds the declared requirements identical and only `uv.lock` added, changed or removed. Everything else is **unclassified**. The scan line reads `N deps, M vulns | new: K [pkgs] | pre-existing: P [pkgs]`, plus `| lock-only: L [pkgs]` and `| unclassified: U [pkgs]` when any.

- `new: K` with K > 0 → **red flag**: Dependency CVEs row `✗ K new vulns`, finding `severity: critical` (release verdict `BLOCKED`), detail names the packages found vulnerable in the checkout and the range commits that changed their dependency entries. Fix or pin before release.
- `new: 0`, `pre-existing: P` with P > 0 (shipped packages only) → **warning**: row `⚠ P pre-existing vulns`, detail names the packages. With complete range attribution (no `scan-partial:` attribution diagnostic), add each as a pre-existing finding, `severity: medium` (`SKILL.md` §Release finding scope). Never blocks; the user may ship and track the upgrade separately. Any attribution gap → the same, evidence `unverified:`.
- Every bucket zero (`new`, `pre-existing` and `unclassified`) → `✓ Clean` only with a complete locked scan, complete range attribution (`| new:` and `| pre-existing:`), and no skipped packages or partial-scan diagnostic. An empty dependency report supports a clean result only when the helper verified an empty runtime set. Keep the unlocked warning for unlocked scans. `new` and `pre-existing` both non-zero → report the red flag first, then the warning on its own line.
- `scan-partial: pip-audit returned no record for …` → note the missing locked packages as a coverage gap, and apply the new and pre-existing vulnerability rules to the results that were returned.
- `| lock-only: L [pkgs]` with L > 0 → the release declares the same requirements as the last one and only `uv.lock` moved, which `pip install` of the published package never reads: row `⚠ L lock-only vulns`, one `medium` pre-existing finding per package. Refresh the lock on its own after the release.
- `| unclassified: U [pkgs]` with U > 0 → row `⚠ U unclassified vulns` unless `✗ new` applies; each is a `medium` pre-existing finding, evidence `unverified:` (origin unproven), never blocking. `scan-partial: baseline dependency set unavailable` says no comparison was possible: the range does not start at a stable release tag, dependencies or extras are dynamic, or a dependency file could not be read or parsed at the tag, the range end or the checkout. Without that line the release or the scanned checkout changed a dependency or a dependency manifest.
- `scan-partial: resolver options changed in requirements files` or `scan-partial: changed dependency line exceeds …` → a global option such as `--find-links` or `-r` changed, or a changed dependency line exceeded the parser's limit after trimming whitespace and comments. Report the attribution gap as a warning. Each `| unclassified: U [pkgs]` vulnerability has an unproven origin, so it is recorded as pre-existing, `unverified:` (`SKILL.md` §Release finding scope). Apply the critical rule to any `new:` vulnerabilities already attributed.
- Line has no `| new:` split (the range diff could not be read) → Dependency CVEs row `⚠ Incomplete` and verdict `BLOCKED`, even when the verified runtime set is empty. Retain any reported vulnerabilities as unclassified and name the missing range attribution. In a partial clone this happens when the changed manifest files are not local, because this diff never fetches them: fetch the missing files, for example with one manual `git diff` over the range, then rerun.
- `pip-audit ran but JSON parsing failed (…)` → nothing was summarised: row `⚠ CVE scan skipped — <reason>`, never `✓ Clean`.
- Limit: outside `pyproject.toml`, and there too when the declarations cannot be compared, `new:` attribution uses changed lines. It can miss source-only edits in tool settings or lock metadata and edits limited to an option's continuation lines. A missed change never defers a vulnerability through `new:`, because `pre-existing:` rests on comparing the whole dependency set. The release tag is read from the local repository; whether it was pushed is not checked. Tool settings that change resolution without changing a requirement or a lock entry are not compared. Without a lock, an unchanged requirement can resolve to a version published later; the published release resolves it the same way. Any `scan-partial:` attribution diagnostic or missing `| new:` split makes that scan's attribution incomplete, so its `pre-existing:` packages are recorded with evidence `unverified:`.

### Finding class per readiness row

Default class per row state (`SKILL.md` §Release finding scope). Per-finding evidence moves a finding into release scope only when it proves a cause named there; without that proof it is pre-existing. A finding without a stated severity takes the auditor's grade, counted in the `critical`/`high`/`medium`/`low` buckets (a nit counts as `low`).

| Row state | Kind | Default class |
| -- | -- | -- |
| Release mode (any); Open PRs `⚠ N open`; `— Not applicable` | informational | none |
| Any `⚠ Incomplete`, `scan-partial:`, `⚠ CVE scan skipped`, pip-audit skipped, unlocked scan, `⚠ Version unresolved`, `⚠ API unresolved`, target version unknown | coverage gap, not a finding | none — keeps its own `BLOCKED` or warning rule |
| CI `✗` with a failing required run on the release head (`"gate":"required"` under `## release head`, or no readable `headSha`) | required gate failure | release scope, open until fixed: never offered for a finding waiver, never deferred, even when the failure predates the range; adds no stop |
| CI `✗` with a failing optional run on the release head (`"gate":"optional"`) | finding | per finding: passed at the last release → release scope, fixed or waived; unproven origin → pre-existing |
| CI `✗` from failing runs on older commits only | finding | per finding; unproven origin → pre-existing |
| CI `⚠` no required run, or only unfinished ones, on the release head | informational | none — never blocks |
| Working tree `⚠`; Changelog scope `✗`; Version `⚠ Mismatch`; Dependency CVEs `✗ N new` | finding | release scope |
| Scheduled removals `✗` | finding | release scope when the removal became due with this release; the last release was already due and shipped the symbol → pre-existing |
| Blocking issues `✗` | finding | release scope for an issue about a problem this release causes; any other → pre-existing |
| README `⚠`; Doc proportionality `⚠`; CHANGELOG entry `⚠ For prepare`; Changelog evidence `⚠`; Unreleased leftovers `⚠ N to update`; docs that name the last released version as the current one; pending version bump | preparation item or release text, not a finding | none — corrected by `prepare` or listed under `### Release preparation` |
| Dependency CVEs `⚠ P pre-existing` or `⚠ L lock-only` | finding | pre-existing |
| Dependency CVEs `unclassified:` vulnerabilities (any scan state) | finding | pre-existing, `unverified:` |
| Upstream review `✗ Blocking`, `REVIEW_FINDING=` lines and Codex findings; gather Truth check and Phase 1c rows | finding | per finding; unproven origin → pre-existing |

### Output

Print readiness report:

> Template notes, not part of the report:
>
> - Release mode detail gives the pending cherry-pick subject count, or “—” for a linear release; this detail is informational and never blocks release by itself.
> - Working tree: the changelog that `prepare` stamps and files under `releases/<version>/` which an earlier `prepare` left uncommitted are its own output, to be committed with the release. Name them in the detail with `✓`; only other files make the row `⚠` and a finding.
> - Changelog scope detail names the commit SHA and non-PR merge SHA, or says “already released in” followed by the section name.
> - Changelog evidence lists Unreleased bullets with no PR number and no commit sha in any form (`(#N)`, `([#N](url))`, `(sha7)`), taken from the changelog audit's "unsourced entry" rows.
> - Doc proportionality names features lacking a dedicated section or example, or having thin coverage.
> - Upstream review detail includes the report path and outcome from Phase 1b, and the count of published findings re-checked at the pinned head (each open one is input to consolidation, one row per cause); Codex audit detail states Phase 2a coverage only. Both rows are coverage rows: their findings stand by class in the findings table and are counted in the `Findings` table.
> - The findings table holds one row per root cause, release scope first, then by severity; Sources names every check or reviewer that found it (`SKILL.md` §Release finding scope, Consolidation). The record's `table` command renders it into its own file (`modes/audit.md` **Findings table**); never retype it into the report. No record → write it here.
> - Next steps gives concrete ordered actions, such as resolving open PRs, rerunning the audit, and preparing the release. With a fix out or any open or deferred finding in `audit` mode, name `/oss:release prepare <version>`: it lands verified fixes, a fix PR once it is merged, and asks about the rest, waivers included.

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
| CI (release head + last 5 branch runs) | ✓ Passing / ⚠ No finished run on head / ✗ N failing / — Not applicable | [failing workflow and event names, each marked release head required, release head optional or older commit; or No Git remotes] |
| Blocking issues  | ✓ None / ✗ N open / — Not applicable | [#N title or No Git remotes] |
| Open PRs (default branch) | ✓ None / ⚠ N open / ⚠ Incomplete / — Not applicable | [PR titles, read error or No Git remotes] |
| README aligned   | ✓ / ⚠ Review needed | [reason if flagged] |
| CHANGELOG entry  | ✓ Present / ⚠ For prepare | [section name, or the entries `prepare` adds] |
| Changelog scope  | ✓ Clean / ✗ N flagged | [scope evidence] |
| Changelog evidence | ✓ All sourced / ⚠ N unsourced | [unsourced bullets] |
| Unreleased leftovers | ✓ None / ⚠ N to update / ⚠ Incomplete | [`path:line: marker` rows, false positives with the reason, and any coverage gap from `scan_unreleased_leftovers.py`] |
| Version consistent  | ✓ / ⚠ Mismatch | [files and values, or bump to the target pending] |
| Dependency CVEs     | ✓ Clean / ⚠ N pre-existing vulns / ⚠ N lock-only vulns / ⚠ N unclassified vulns / ✗ N new vulns | [package names, new first] |
| Scheduled removals  | ✓ All removed / ✗ N still present / ⚠ Version unresolved / ⚠ API unresolved / ⚠ Incomplete | [symbols and `remove_in` versions, pinned locations for unresolved warnings, and any discovery or lookup error] |
| Doc proportionality | ✓ / ⚠ N features undertreated | [undertreated features] |
| Upstream review verdict | ✓ None blocking / ✗ Blocking / ⚠ Incomplete | [validated review fields, lookup error or refused report path] |
| Codex adversarial audit | ✓ Completed / ✓ Covered by an earlier run / ⚠ not completed (<fault>) / — skipped (codex unavailable) | [groups reviewed; not completed: unreviewed groups and skipped paths, never verdict-blocking] |

### Findings summary
[N findings, release scope and pre-existing → <findings table file>; no record: the table itself, `| # | Class | Severity | Issue | Location | Sources | Evidence | State |`; none: `None.`]

### Findings
| Scope | Findings (count by severity) | State | Next action |
|-------|------------------------------|-------|-------------|
| Release scope | [N (c critical, h high, m medium, l low)] | [r resolved, w user-waived, d deferred, o open] | [fix each open one (one under way lands with `prepare`), or waive it when a `release-scope` question asks (`prepare`, `notes`); a required gate failure is fixed only; none when 0 open] |
| Pre-existing | [N (same split)] | [r resolved, d deferred, o open] | [later session or report; an open one: its fix under way, or the next triage; never blocks] |

### Release preparation
[Not findings: one line per preparation item with location and who does it: `prepare` for the changelog, your release commit for the rest, never a separate PR. None: `None.`]

### Verdict
**READY** — every mandatory check complete (no `⚠ Incomplete` row), no open release-scope finding of `medium` or above and no failed required gate. Run `/release prepare <version>` to write artifacts.
— or —
**NEEDS_ATTENTION** / **BLOCKED** — N open release-scope findings of `medium` or above before release:
- ✗ [critical item]
- ⚠ [other open item]
— or —
**BLOCKED** — incomplete check(s): [rows]; a coverage gap, not waivable. Rerun once each check can complete.

### Next steps
[next actions]
```

**Resolved findings read ✓** — a complete check whose findings are all resolved this run (fixed, or reviewed as false positive and accepted by the user) shows `✓`, or `⚠` while preparation items remain. A user-waived finding is not resolved: the row keeps its status and adds `user-waived` to its detail. Detail states the outcome, e.g. `2 fixed; 9 reviewed false positives accepted`. Preserve any incomplete or partial status until the missing coverage is established.

**Terminal output** — after writing report file, print readiness check table (`| Check | Status | Detail |` rows only, no YAML header, no verdict prose), then the two-row `Findings` table, then `### Deferred pre-existing findings` (ID, location and severity of each deferred or open one, an open one with its reason, or `None.`), then `### Release preparation`, directly to terminal, inline in Claude response. Mandatory even when audit runs as sub-phase of `/release prepare` — never treat table as intermediate pipeline output or route only to report file; must appear in terminal before prepare proceeds to Phase 2.
