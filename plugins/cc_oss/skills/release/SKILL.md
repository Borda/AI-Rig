---
name: release
description: "Prepare release communication and check readiness. Main mode: notes with optional flags --changelog, --summary, --migration, --append (incremental: reruns the full pipeline scoped to newly-landed commits, integrating results into existing DRAFT.md/CHANGELOG.md/SUMMARY.md/MIGRATION.md instead of full regenerate — non-destructive except revert/pivot and the re-folded DRAFT.md Summary); range as v1->v2. Other modes: prepare (full pipeline: audit → all artifacts), audit (pre-release readiness: blockers, docs alignment, version consistency, CVEs), demo (story-telling release notebook in jupytext # %% format). TRIGGER when: user requests release notes, CHANGELOG entry, migration guide, internal summary, release readiness audit, release demo, or an incremental update to an already-drafted release; phrases: 'draft release notes', 'prepare release', 'audit release readiness', 'generate CHANGELOG for v1->v2', 'release demo notebook', 'update release notes with the latest commits'. SKIP: actual git tagging or PyPI/registry upload (use git tag, gh release create, twine upload directly); release communication for a non-Python project where this skill's pytest-centric audit assumptions do not apply; PR-level review (use /oss:review); thread/issue analysis (use /oss:analyse)."
argument-hint: '[notes] [v1->v2] [--changelog] [--summary] [--migration] [--append] | prepare <version> | audit [version] | demo [range]'
allowed-tools: Read, Write, Edit, Bash, TaskList, TaskCreate, TaskUpdate, Agent, SendMessage, Skill, AskUserQuestion, WebFetch
effort: high
---

<objective>

Prepare release communication from changes. Output adapts to audience — user-facing notes, CHANGELOG entry, internal summary, migration guide.

**All outputs = documentation artifacts** (CHANGELOG.md, DRAFT.md, MIGRATION.md, SUMMARY.md, demo.py). Released product = code/package published separately via project tooling (`git tag`, `gh release create`, PyPI upload). Skill prepares communication; doesn't perform release. One exception: code or doc fixes for findings the user chose to resolve at the triage of `audit` or `prepare` (`modes/audit.md` §Triage), made on separate fix branches; only `prepare` lands them on the release branch.

NOT for ecosystem impact without release (use oss:analyse). NOT for contributor communication or post-release announcements (use oss:shepherd). NOT for retrospective analysis — historical review → oss:analyse. A request matching any NOT-for or SKIP case gets the redirect only: print `! UNSUPPORTED` naming the matching skill, then stop. Never do any part of that skill's work (thread summary, repro steps, duplicate check, or similar), before or after the redirect.

</objective>

<inputs>

Mode comes **first**; range or flags follow:

| Invocation | Arguments | Writes to disk |
| -- | -- | -- |
| `/oss:release [notes] [range]` | optional range (default: last-tag..HEAD); use `v1->v2` for explicit range | `DRAFT.md` |
| `/oss:release notes [range] --changelog` | optional range + flag | `DRAFT.md` + prepends `CHANGELOG.md` |
| `/oss:release notes [range] --summary` | optional range + flag | `DRAFT.md` + `.temp/output-release-summary-<branch>-<date>.md` |
| `/oss:release notes [range] --migration` | optional range + flag | `DRAFT.md` + `.temp/output-release-migration-<branch>-<date>.md` |
| `/oss:release notes [range] --changelog --summary --migration` | all flags | All four outputs |
| `/oss:release notes --append` | no range (derived from last-processed marker); compose with `--changelog`/`--summary`/`--migration` | Runs the full pipeline scoped to the incremental range, integrating results into every existing artifact **in place** (`DRAFT.md` always; `CHANGELOG.md`/`SUMMARY.md`/`MIGRATION.md` when their flag is set) instead of regenerating from scratch |
| `/oss:release prepare <version>` | version to stamp, e.g. `v1.3.0` | All artifacts in `releases/<version>/`: `DRAFT.md` + `CHANGELOG.md` + `SUMMARY.md` + `MIGRATION.md` + `demo.py` + `waived-changes.md` + `open-findings.md`; fixes only when the user resolves findings |
| `/oss:release audit [version]` | optional target version | Terminal readiness report; emits `verdict: READY \| NEEDS_ATTENTION \| BLOCKED` as final line for orchestrator consumption; a private record of its findings under `.plans/`; fix branches only when the user resolves findings at its triage |
| `/oss:release demo [range]` | optional range (default: last-tag..HEAD) | `releases/<version>/demo.py` or `.temp/release-demo-<branch>-<date>.py` (glob `.temp/release-demo-*.py`) |

Range notation: `v1->v2` (e.g. `v1.2->v2.0`) — converted internally to git range. No mode → defaults to `notes`. `prepare` = full pipeline — runs audit first, then all artifacts; use when cutting release, not drafting.

`--append`: assumes an earlier `notes` run already produced `DRAFT.md` (and, when their flags were used, `CHANGELOG.md`/`SUMMARY.md`/`MIGRATION.md`) and reruns the **full pipeline** — Gather changes through Draft executive summary, unchanged — scoped to only the commits landed since then, via a per-branch marker at `.temp/release-state-v2/<branch-key>/marker` (see `bin/release_append_marker.py`). No marker found (first use, or history rewritten by rebase/force-push) → falls back to the default `$LAST_TAG..HEAD` range and full-overwrite write, same as plain `notes` — establishing the baseline for the next `--append` run. Every successful `notes`-mode write (append or full) refreshes the marker to the completed range endpoint; an explicit plain-notes range ending before `HEAD` leaves later commits for a future append.

**Non-destructive except revert/pivot**: integration is purely additive — new bullets/blocks/paragraphs join existing artifacts without touching untouched content — except DRAFT.md's Summary, which every cycle re-folds (top-5 wins, re-derived upgrade call, one `New since last draft` pointer line), and *unless* this cycle's Classify/Truth-check phases detect that a new commit reverts or materially changes something a PRIOR cycle already wrote (see Gather changes' "Cross-cycle revert/pivot detection"); that stale entry is struck or superseded, never left stale alongside a contradicting new one.

- After merge, a **Post-merge re-validation** pass (see `modes/release-draft-template.md`) re-runs Truth check, Identify highlights re-ranking, Validate migration docs, and Validate docs against the FINAL merged content — catches prior-cycle content that went stale from THIS cycle's changes without being a clean detected revert/pivot (e.g. a Spotlight built on a commit a later cycle reverts).

</inputs>

<workflow>

**Task hygiene** — follow `agent-resolution.md` §Task hygiene (loaded above); keep this workflow's task names and timing below.

**Task tracking** — create ALL tasks upfront, execute sequentially; mark completed as each phase finishes. After mode detection, mark inapplicable tasks `deleted`. **Zero bookkeeping-only turns**: issue every `TaskCreate` in one response together with the first real tool call, every mode-detection `deleted` in one response together with the next real call, and each phase's `completed` plus the next phase's `in_progress` in the response that carries that next phase's first call — never a response of task calls alone, except a `completed` right before a long output block:

- `demo` mode: mark deleted — Classify each change, Classify breaking changes, Validate migration docs, Audit changelog, Extract contributors, Draft migration guide, Draft executive summary, Write release draft, Post-merge re-validation
- bug-fix-only release (no 🚀 Added items): mark deleted — Generate release demo
- not `--append`, or `--append` with no valid marker (`$MARKER_VALID` computed false during Write release draft — see release-draft-template.md): mark deleted — Post-merge re-validation

Tasks:

- Gather changes (git log + find common base tag)
- Explore codebase (changed files, impl detail)
- Validate docs alignment
- Classify each change
- Classify breaking changes (codemap-gated; skip without index)
- Validate migration docs (skip when no migration doc found)
- Audit changelog
- Extract contributors
- Identify highlights
- Draft migration guide
- Generate release demo (feature releases only)
- Draft executive summary
- Write release draft
- Post-merge re-validation (`--append` merge only — re-runs Truth check, Identify highlights, Validate migration docs, Validate docs, and the Summary shape/duplication check against the final merged DRAFT.md; see release-draft-template.md "Post-merge re-validation")

**Sequential enforcement**: never begin phase until prior marked `completed`. Two exceptions: the readiness audit's fan-out (`modes/audit.md` §Execution order) starts its listed work together and joins it before the verdict; `prepare`'s fix workers run beside its Phases 2–4a and join before the demo runs (`modes/prepare.md` Fix join); an `audit` on its own has nothing beside them and ends its turn. On failure (empty range, git error, demo fail), stop and report — no downstream phases.

**Agent wait discipline — no polling, per-agent deadlines.** Every spawn (gather, changelog audit, Codex audit waves, release fixes, adversarial review, shepherd) runs in the background: spawn, end the turn, resume on its completion notification. Never `ScheduleWakeup`, `ListAgents`, a `Monitor` loop, a `sleep` or a no-op call to wait. In each spawn response write `${TMPDIR:-/tmp}/release-setup-${CSID}/agent-watch-<batch>.tsv` with the Write tool (`<batch>` = `gather`, `changelog-audit`, `codex-audit`, `fix-<set number>`, `adversarial`, `shepherd`) — one row per agent, `<name><TAB><deliverable file, or - when it returns only an envelope><TAB>1800` (`codex-audit` rows use `7200`: one wave can take 570 s; `fix-…` rows use `3600`) — and at every wake-up run the check below once before reading agent output: `done` → consume; `timed_out`, or a notification that arrived without the deliverable → ⏱ `timed_out` now and follow that step's failure path. A ⏱ only informs; it never answers or skips a user question.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
python -I "$PLUGIN_ROOT/bin/agent_watch.py" --state-dir "${TMPDIR:-/tmp}/release-setup-${CSID}"  # timeout: 5000
```

**State checks — one call.** Ad-hoc repository state (branch, HEAD, upstream, status lists, remotes, worktrees, merge-base against a ref) is one `python -I "${CLAUDE_PLUGIN_ROOT}/bin/git_state_snapshot.py"` call, never a run of separate `git status` / `branch` / `log -1` / `remote` calls; tag listing and range logs keep their own commands.

## Release finding scope

<!-- policy-sibling: plugins/codex-rig/skills/release/SKILL.md (04: finding classes, 07: finding rows), plugins/opencode-rig/src/resources/skills/rig-release/SKILL.md (Rules, Output) -->

Every finding, whoever reports it (a readiness check, scanner, upstream review, Codex pass, draft reviewer), lands in exactly one class. Group, count and gate findings by class, never by the actor that found them:

- **Release scope** — a problem this release causes, shown by evidence its row names: a **regression** (worked at the published baseline, worse at the release head; proved by a run at both refs or by the range's own diff), new behaviour of this release that fails in its documented or ordinary use, a security exposure the range adds, or a defect in the state of the release itself (required gate, packaged files, version declarations that disagree, a removal that became due with this release, an already-released commit listed again, an open issue about a problem this release causes, working tree). What was equally true of the last release is pre-existing, except a failed required gate and a defect in the state of the release itself. Every comparison uses the **published baseline**, the commit in `BASELINE_FILE` (§Published baseline handoff; empty → the range start), written `<BASELINE_SHA>` in the modes: a maintenance branch can have shipped later tags than the range starts at.

- **Pre-existing** — every other defect: the same at the published baseline, or of unproven origin. Origin unclear → compare baseline and head once, by a run or by the cited code at both refs. Still unclear, or no comparison possible → pre-existing, its evidence opening with `unverified:`. Recorded at its own severity, never blocking. A reviewer's word on the origin is a lead, never the proof.

- **Shipped-dependency CVE** — release scope only as `new:`: the range changed what the release declares, and the vulnerable package is one it added or moved. Pre-existing: `pre-existing:` (range starts at a stable release tag, changes no dependency, with complete range attribution), `lock-only:` (only `uv.lock` changed, which an installation of the published package never reads) and `unclassified:` (origin unproven, evidence `unverified:`). Buckets: `templates/audit-checks.md` §Check 6 scope.

- **Exception, performance and optimisation** — an idea to make working code faster or lighter on resources counts as pre-existing, also on code the range changed, whoever reports it and without baseline proof: recorded as an optimisation, never blocking, deferred unless the user picks it for a fix. Not covered: behaviour that existed at the baseline and that the range makes slower or heavier, shown by a measurement or by the changed code (a regression, release scope), and a required gate failure.

- **Release text, corrected, never a finding** — a wrong, missing, unsourced or too broad statement in a text of this release: changelog section, release notes, highlights, migration guide, summary, and the README, docs pages and docstrings the range changed, or that an intended change of the range made outdated. Whoever reports it (check, reviewer, Codex, draft review), it gets no ID, severity or `save`, no question and no effect on the verdict.

  - In a file `prepare` writes → the step that writes it corrects it; the final reply gives one line, `Release texts corrected: <n>`. An entry without a source → `prepare` adds the PR number or commit when the range proves it.
  - Anywhere else → a preparation item with location and the wording to use.
  - A claim that is too broad → narrow the claim. The defect behind it is classed on its own by the rules above: a sentence never moves an old defect into release scope, and code is never changed to make a sentence true.
  - Not covered: a documented promise that code of the range breaks (the code is the finding; never rewrite the docs to match it), text that is wrong because a version or a commit of the range is (class the cause), a security exposure in a text, an already-released commit listed again.

- **Preparation item, not a finding** — work only this release needs, not done yet: the version bump to the target (all declarations agree with each other), missing changelog entries and the version heading, this release's section of the project's own migration or upgrade guide, docs that still call shipped work unreleased or name the last released version as the current one, and a feature the product docs do not explain. `prepare` writes the changelog and `releases/<version>/`; everything else is the user's, in the release commit. Whoever reports it (check, scanner, upstream review, Codex), it gets no ID, severity or `save`, never counts for the verdict, is never asked about and never enters a fix package, branch or PR: a PR would publish part of the release early. List it under `### Release preparation` with its location and who does it. A recorded finding that is one, or that is release text → `resolved`, reason `release preparation`.

  - Still a finding: version declarations that disagree with each other, an already-released commit in the changelog, and a required gate that fails because of the gap.

Rules:

- **Severity buckets** — every finding is counted as `critical`, `high`, `medium` or `low`; a nit counts as `low`.
- **Pure docs finding, at most `medium`** — a defect whose cause and fix sit only in text and that no rule above takes out, such as an old error in a docs page: pre-existing, saved as `medium` or `low` whatever grade a source, a check or an earlier run gave it. Not capped: a security exposure and a required gate failure.
- A `critical`, `high` or `medium` release-scope finding is resolved, covered by a finding waiver or deferred before the release is ready: by the user's `Next release` answer, or a `medium` one by **One round per release**. A `low` one, nits included, is saved `deferred` with the reason `low, not blocking`: never asked about, never in the verdict, fixed only when the user names it.
- **One round per release** — a release gets one search, one triage, one set of fixes and one check of what the fixes brought; then it finishes. A release is everything since the last published one, so another version number starts no second round. The round ends when the triage answer is noted (`note 'triage=…'`, `none` when nothing was asked; an `audit` ends it only when a fix was started) and stays over in every run on this branch until the next release is published, by a tag or by `close --reason`; `pin` marks those `ROUND=closing`. What is first found after it, by whatever source (a rerun, a review of a fix PR, the Fix join, the draft review):
  - `medium` → `save` defers it by itself (`LATE=<ID>`, which `pin` and `show` repeat): never asked about, never blocking, named in the final reply. The user picks it by ID → `save` it `open` with the literal answer, in this run or, once it is closed, in the next one between `begin` and the triage; from then on it counts like any other.
  - `critical` and `high`, and a required gate failure of any severity → open: asked about and blocking, like any other.
  - A defect in the state of the release itself (version declarations that disagree, wrong packaged files, an already-released commit listed again, a merge nobody reviewed that is no fix of this record, foreign changes in the release tree) → at least `high`, whenever it is found: the next release cannot take it over.
  - A finding of the round that is still open stays open; the rule never takes one out.
  - Never start another search, fix set or review because the last one found something.
- **Consolidation** — one finding per root cause across all sources (readiness check, scanner, upstream review, Codex, gather, draft review). Merge before listing: the row names every source, the highest severity wins, and the evidence, not the source, decides the class. The strictest obligation of any source wins too: `fix only` beats every approval and waiver, so such a row is still listed at triage although a `Proceed as breaking` answer covers part of it. A later phase that meets a listed cause updates that row, keeping its ID and its answer. A release-scope one of `medium` or above that got worse (higher severity, or pre-existing before) loses its answer: `save` opens it again; an ID merged away is never reused, and a recorded row merged away is saved `resolved` with the reason `merged into <ID>` and counted once. Lists sort by class (release scope first), then severity.
- **Finding ID** — each finding gets a stable ID when first listed, in discovery order across the whole run: `R1`, `R2`, … for release scope, `P1`, `P2`, … for pre-existing. Later phases continue the sequence and never renumber; a finding an earlier run recorded keeps its ID, also when its class changes. With a record, `save` gives the ID to every new finding of every phase, the draft steps included; nobody picks one by hand. Every waiver question names the IDs it covers, and the Findings summary `#` column carries them.
- **Finding waiver** — only the user's explicit answer in this run naming the finding(s), or an earlier run's answer that `show` still prints as `ANSWERED=<ID>`: it was given for the same release and the files the finding names are unchanged, the changelog apart, which every run rewrites. Quote the answer in that finding's row, state `user-waived` (with a record: `save` state `waived` with the literal answer, before anything acts on it). Never inferred from commit, changelog or PR text, or silence. A free-text answer waives only the IDs it names. A `Proceed as breaking` answer (`modes/prepare.md` breaking-change gate) counts as `user-waived` for that symbol's finding, with the answer quoted, unless a required gate failure shares that finding. Distinct from the waived-changes ledger (`$WAIVED_FILE`, `waived-changes.md`: excluded change claims) and from a false positive the user accepted after review, which counts as resolved.
- **Required gate failure — exception to waiver and pre-existing rules** — a failing `push`, `pull_request`, `pull_request_target` or `merge_group` run on the release head (`"gate":"required"` in the audit's CI evidence) is a required gate that ran and failed. Its row carries `"gate": true`, whatever its reason says: `save` then refuses every waiver and deferral. It stays an open release-scope finding until fixed: it blocks readiness, is never offered for a finding waiver and is never deferred as pre-existing, even when the failure predates the range. It adds no stop: `notes` and `prepare` still write their artifacts; the release is only not ready. Its finding names the workflow (display name plus ID, `gh run view <databaseId> --json workflowDatabaseId`: two files can share one name) and event of each failed run, and closes only when every workflow and event it names has a finished, passing run on the final release head; a landed fix alone, whoever made it, or another workflow passing, does not close it. The user may choose to resolve it at the triage. A run on the release head is one listed under `## release head` in the audit's CI evidence, or one whose `headSha` cannot be read. A failing head run of any other event (`"gate":"optional"`: scheduled, manual and the like) is an ordinary finding: release scope, fixed or waived, when it passed at the last release; pre-existing when its origin is unproven. No finished required run on the release head is a warning, never a block. A failing run on an older commit is an ordinary finding, classified like any other.
- A pre-existing finding never changes the verdict and never blocks, at any severity. It is saved `deferred`, reason `pre-existing, recorded`, unless the user picks it for a fix; `critical` and `high` ones are named first in the final reply, for an issue or PR of their own after the release. In the `Pre-existing` row, `deferred` means recorded for later; one chosen for a fix that is under way, failed, was declined or is not merged is `open`. List each deferred and open one, with ID, location and severity, under `### Deferred pre-existing findings` in the final reply, an open one with its reason; the report holds them in its findings table.
- A check that could not run or complete is a coverage gap, not a finding: it keeps its `⚠ Incomplete` / `BLOCKED` handling, and no finding waiver clears it. A release branch that holds content the audit did not cover, or whose landed fixes could not be proved (`RERUN=`, `UNPROVEN=`), is such a gap too: `prepare` finishes its artifacts, and the release is not ready until `prepare` runs again. With a record, release files (the changelog, the documents and the demo in `releases/<version>/`, the root `DRAFT.md`) never cause one. An incomplete or provider-stopped Codex pass still never changes the verdict; findings from its completed groups are classified like any other.
- **Two fix rounds, then a decision** — a source file `SETTLE=` names (two landed sets of fixes of this release changed it), or a defect a fix of this release caused: no further patch without the user's `release-settle` answer (`modes/audit.md` §Triage). Patches on patches are how a small release grows new defects. One that `save` deferred as `LATE=` is not asked about.
- **Rerun reads what is new** — `REVIEW=delta` or `REVIEW=none` from `pin`: reviewers read only the commits after the last complete review. A finding first seen now on code unchanged since then gets the mark `missed earlier` and falls under **One round per release**. One already open stays open.
- **Which gate asks when** — `audit` and `prepare` ask once, at the end of the audit and before any write of the release, about every open release-scope finding of `medium` or above known then that is not under way (`modes/audit.md` §Triage): resolve, or record; only `prepare` offers waivers. Pre-existing findings alone never raise a question. `prepare` asks its breaking-change question before that. Left out: preparation items and release texts, which are no findings, and symbols already approved as breaking, unless a `fix only` source shares the row. Afterwards `prepare` asks early only about what stops a step: a critical off-scope row, a fix only the user can move on (its Fix join), a `critical` finding no fix closed; the draft review asks about a false claim it could not correct, a breaking change it found and a raised dependency minimum in a patch release (`modes/adversarial-review.md`). Everything else waits for the closing gate, a `LATE=` finding never. No finding is asked about twice in one run, with two exceptions, both open and unanswered again: one chosen for a fix that failed or did not land, and one that got worse after its answer.
- **Closing release-scope gate** — `notes` (before its handover, `modes/release-draft-template.md` Human gate) and `prepare` (before its Final HEAD check, `modes/prepare.md` Output) each run it once, after their last artifact write. It covers every release-scope finding of `medium` or above from any phase that is still open, not yet answered by a waiver question this run, not a required gate failure and not a pending version bump (a preparation item: all declarations agree with each other): fresh Scope check rows and any other later finding. None → skip it. Otherwise invoke `AskUserQuestion`, header `release-scope`: question text gives the open count by severity, `→ <report or draft path>` and every open ID with a one-line summary, and asks last whether to waive them. Options: `Waive` (a finding waiver for every listed ID: quote the answer in each row, state `user-waived`), `Stop` (written artifacts stay; every listed finding stays open and the release is not ready). A free-text answer waives only the IDs it names; the rest stay open.
- Final reply of every mode that reports findings: one `Findings` table with exactly these two rows, after the readiness table when there is one:

| Scope | Findings (count by severity) | State | Next action |
| -- | -- | -- | -- |
| Release scope | `N` (`c` critical, `h` high, `m` medium, `l` low) | `r` resolved, `w` user-waived, `d` deferred (`low`, a `LATE=` one, or by the user's answer), `o` open; together `N` | fix each open one (one under way lands with `prepare`), or waive it when a `release-scope` question asks (`prepare`, `notes`); a required gate failure is fixed only; `none` when 0 open; deferred ones are named, not asked about |
| Pre-existing | `N` (same split), `u` unverified | `r` resolved, `d` deferred, `o` open | later session or report; an open one: its fix under way, or the next triage; never blocks |

### Release record

`audit` and `prepare` keep every finding, the user's answers and every fix in one private record per release branch, outside Git, in the primary checkout. It survives the session. `RECORD=<path>` is its directory, `RUN=<key> <value>` its run header, `FINDING=` one finding. `notes` and `demo` have none.

Every record command is one Bash call of this form, with literal values from the last printed `BRANCH_REF=`, `REPO_ROOT=`, `RECORD=` and `SET=` lines:

```text
python -I "${CLAUDE_PLUGIN_ROOT}/bin/release_fix_plan.py" <command> --branch '<BRANCH_REF>' --repo-root '<REPO_ROOT>'
```

Single quotes around every value (a `'` inside → `'\''`). A reason is one line in your own words without `'`; the user's words and finding text go only into `rows.json`. Timeout: `start` 600000; `pin`, `show` and `landed` 300000; every other 60000.

| Command | Use |
| -- | -- |
| `save --findings '<RECORD>/rows.json'` | Write the JSON list first, then run it. Prints `ID=<ID> <issue>` per row, and `LATE=<ID>` for one it deferred because the fix round is over. Exit 1 → nothing was saved: correct the named row. `R<n> already names this issue` → a known problem: send the change under that `id`, with `state` `open` when it was resolved and is back |
| `reviewed` | every reviewer of this run finished on the pinned range; the next run then reads only later commits |
| `note 'next_step=<phase or part>' '<key>=<value>'` | what a resumed run needs. `mode` and `phase` are the script's own: `begin`, `pin`, `landed` and `close` move the run on |
| `table`, `table --out '<file>'`, `table --public --out '<file>'` | findings as Markdown: private with sources and evidence, or the public list |
| `show`, `show --offline` | everything recorded, how far the run came (`RUN=phase`) and the next step of each fix; `--offline` reads no GitHub |
| `answer --slug '<slug>,<slug>' --reason '<choice>' here`, `… later` | what this run does about fixes that did not land as verified, all of one answer in one call; nothing asks about them again in this run |
| `close` | ends the run; Exit 1 → the branch moved after **Prove**: run that again. `KEPT=` is the expected answer: what the next run takes up, or, with nothing left, that no tag holds the fixes yet. The first `begin` after the tag moves the record to `.plans/closed/`. `close --reason '<the user's words>'` → only when the user says that this release gets no tag: `CLOSED=` |

```json
[{"class": "release", "severity": "high", "issue": "Reader hides I/O errors", "location": "src/io.py:12", "evidence": "except OSError: pass", "sources": "Codex, CI", "private": false}, {"id": "R2", "state": "waived", "answer": "<the user's literal answer>"}]
```

- A row without `id` is new; one with `id` holds only the fields to change, a `resolved` one its `state` too. `class`: `release` or `pre-existing`. `state`: `open`, `resolved` (`reason` = the evidence), `waived` or `deferred` (`answer` = the literal answer), each given in the same row as the state. `reason` also says what keeps an open one open. `private: true` marks an unpatched vulnerability: public text then withholds its details, and the public list shows every finding without answers, reasons, paths of fixes and commit titles until a tag holds the fix. The last column of its `FINDING=` line says `private`: look before you choose a public text for a finding. `gate: true` marks a required gate failure for good; one marked by mistake is `resolved` with the evidence.
- A `resolved` one holds for the head it was judged at. `CHECK=<ID> <commit> <evidence>` → that head is older and no tag holds the fix: judge it at the audited head and `save` it again, `resolved` with fresh evidence or `open`. **Prove** is refused before that.
- `save` a finding when it is found and a state when it changes, an answer before anything acts on it.
- `note 'next_step=…'` when the step changes, always before a question and before the turn ends.
- Finding tables come from `table`, never retyped.
- A run that began its record ends with `close`, an early stop included; otherwise the same command would resume it.

**No record** — `begin` or `pin` (`modes/audit.md`) refused: the audited head is not the tip of the release branch, Git is older than 2.36 or the record is unusable. Say so with the printed reason. `begin` had printed `RECORD=` → `note 'without_record=yes'`, then `close` that run now; one that cannot be read is left as it is. Offer and start no fix. Number new findings after the highest ID in every list this run read, `releases/<version>/open-findings.md` and a readable `findings.json` of the record included. What a step would `save` or render goes by hand into the audit report and the public list, with the columns and the withholding of `table`; every other record command and the Fix join are skipped. **One round per release** holds by hand and within this run only: a `medium` finding first seen after its triage answer is `deferred` and named, never asked about. Every readable one of those earlier lists is also a source for **Consolidate**, read as `modes/audit.md` says for `OTHER_LIST=`. A release head at the end that is not the pinned end, or that cannot be compared with it, makes the release not ready until `prepare` has run again.

**Fix procedure** — load it where a step names it; skip while it is still in context:

> loads: modes/resolve-findings.md

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/modes/resolve-findings.md"  # timeout: 5000
```

<!-- ../../assets/images/release-arch.svg diagrams the runs, gates and parallel fan-out. Documentation only, never loaded — update it in the same commit as any change to step order, gate placement, or agent fan-out. -->

## Delegation strategy

<!-- loads: modes/delegation-strategy.md -->

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
_OSS_RELEASE="$PLUGIN_ROOT/skills/release"
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_RELEASE/modes/delegation-strategy.md"  # timeout: 5000
```

Follow the loaded section in order, then continue below.

## Resume

`prepare` and `audit`, first step: a run already under way in this session (context lost, or the same command typed again) never starts over. What an earlier session left is no resume: `modes/audit.md` **Recorded fixes** takes it up in a new run.

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT=""
IFS= read -r BRANCH_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH_REF" 2>/dev/null || BRANCH_REF=""
IFS= read -r RANGE < "${TMPDIR:-/tmp}/release-range-${CSID}" 2>/dev/null || RANGE=""
IFS= read -r GATHER_FILE < "${TMPDIR:-/tmp}/release-gather-file-${CSID}" 2>/dev/null || GATHER_FILE=""
[ -n "$REPO_ROOT" ] && [ -n "$BRANCH_REF" ] || { echo "RECORD=none (no release run in this session)"; exit 0; }
printf 'SESSION=%s\nREPO_ROOT=%s\nBRANCH_REF=%s\nRANGE=%s\nGATHER_FILE=%s\n' "$CSID" "$REPO_ROOT" "$BRANCH_REF" "$RANGE" "$GATHER_FILE"
# from here, not from REPO_ROOT: the command can be typed in another checkout
python -I "$PLUGIN_ROOT/bin/release_fix_plan.py" show --branch "$BRANCH_REF"  # timeout: 300000
```

Resume when all of this holds and the user did not ask to start over:

- `RUN=session` equals `SESSION=`, `RUN=phase` is not `closed`, and `RUN=mode` is the mode under way or asked for.
- `RUN=version` is the version asked for, a leading `v` ignored (`audit` without one: `next`).
- `HERE=yes`: the run belongs to this checkout and branch. `RUN=gather_file`, when there, equals `GATHER_FILE`: another gather means that a later run replaced this run's evidence.

Otherwise: the user typed the command → a new run. Context lost in the middle of a run:

- `RUN=phase closed` with this `SESSION=` and without `RUN=without_record`, after `RECORD=none` too → this run has ended; only its final reply is due, from `RUN=report`.
- **No record**, `RUN=without_record yes` included → the answers stand in the audit report; go on at the phase that was under way, skipping the blocks named next.
- `HERE=no`, or no `HERE=` line (another repository) → name the printed checkout and branch and those of the run (`RUN=checkout`, `BRANCH_REF`), land nothing, and ask the user to go back.

Resuming skips Mode Detection's block and Shared setup. The rest follows `RUN=phase`:

- `begun` → this run has not pinned yet. Another command of the session may have replaced its values, so save them again as step 1 says, with `RUN=start`, two dots and the full commit id of the branch head as range, and `RUN=version` (an empty line for `next`) to `${TMPDIR:-/tmp}/release-rest-${CSID}`; in `prepare` run its setup block too. Then **Recorded fixes** of `modes/audit.md` and **Pin**. Step 4 below does not apply.
- `pinned`, `proved` → skip the setup, **Recorded fixes** and **Pin** blocks too: a second `pin` would clear `next_step`. `proved`: the Fix join is over and nothing lands any more.

1. The working range is `RUN=range`, its end replaced by a `HEAD_SHA=` line that carries no mark. The printed `RANGE` differs → another mode overwrote it: with the Write tool, save the working range to `${TMPDIR:-/tmp}/release-range-${CSID}` and the mode to `${TMPDIR:-/tmp}/release-mode-${CSID}`, each ending in a newline.
2. Bind `BASELINE_FILE` and the report path from `RUN=baseline_file` and `RUN=report`.
3. Load the mode with its block below; with a `PACKAGE=` line, or a `next_step` that names a part of it, also the **Fix procedure**.
4. Go on at `RUN=next_step`, the fixes by their `NEXT=` lines. An answer a `FINDING=` row, the header or a `NEXT=` reason (`decided for this run`) holds is not asked for again; never add a second set for the same answer or spawn a worker twice.

## Mode Detection

| First token | MODE | Routing |
| -- | -- | -- |
| `prepare` | prepare | **Resume** check above before the block below; new run → **Shared setup** first, then **Mode: prepare** |
| `audit` | audit | **Resume** check above before the block below; new run → **Shared setup** first, then **Mode: audit** |
| `demo` | demo | **Shared setup** first, then **Mode: demo** |
| `notes` | notes | Strip `notes` token; parse flags and range from remainder (block below), then **Shared setup** |
| *(bare range or flag)* | notes | Parse flags and range from full string (block below), then **Shared setup** |
| *(none)* | notes | Parse with `RANGE=""`, no flags (block below), then **Shared setup**; run all phases |

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# --keep-state: no eval, writes release-{changelog,summary,migration,append,clean-args}-${CSID}; --inlined: release keeps no compaction contract, so it clears none
python -I "$PLUGIN_ROOT/bin/parse-skill-flags.py" --flags changelog,summary,migration,append --keep-state release --inlined -- "$ARGUMENTS" >/dev/null;  # timeout: 5000
IFS= read -r DO_CHANGELOG < "${TMPDIR:-/tmp}/release-changelog-${CSID}" 2>/dev/null || DO_CHANGELOG=false
IFS= read -r DO_SUMMARY < "${TMPDIR:-/tmp}/release-summary-${CSID}" 2>/dev/null || DO_SUMMARY=false
IFS= read -r DO_MIGRATION < "${TMPDIR:-/tmp}/release-migration-${CSID}" 2>/dev/null || DO_MIGRATION=false
IFS= read -r DO_APPEND < "${TMPDIR:-/tmp}/release-append-${CSID}" 2>/dev/null || DO_APPEND=false
IFS= read -r CLEAN_ARGS < "${TMPDIR:-/tmp}/release-clean-args-${CSID}" 2>/dev/null || CLEAN_ARGS=""
FIRST=$(echo "$CLEAN_ARGS" | awk '{print $1}')
# REST keeps the parsed tail — flags remain available in their own sentinels for downstream readers
REST=""; case "$CLEAN_ARGS" in *" "*) REST="${CLEAN_ARGS#* }";; esac
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-rest-${CSID}" -- "${REST:-}" || exit $?
# strip mode token — else leaks into RANGE
_PARSE_INPUT="$CLEAN_ARGS"; case "$FIRST" in notes|prepare|audit|demo) case "$CLEAN_ARGS" in *" "*) _PARSE_INPUT="${CLEAN_ARGS#* }";; *) _PARSE_INPUT="";; esac;; esac
RANGE=$(echo "$_PARSE_INPUT" | grep -oE '[^ ]+([[:space:]]*->[[:space:]]*|\.\.)[^ ]+' | head -1 | tr -d '[:space:]')
for _a in $_PARSE_INPUT; do case "$_a" in --*) echo "⚠ unknown flag: $_a";; *) [ -z "$RANGE" ] && RANGE="$_a";; esac; done
RANGE="${RANGE/->/..}"
# persist (Check 41) — Gather-changes needs this for marker-based RANGE resolution
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-do-append-${CSID}" -- "${DO_APPEND}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-do-changelog-${CSID}" -- "${DO_CHANGELOG}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-do-summary-${CSID}" -- "${DO_SUMMARY}" || exit $?
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-do-migration-${CSID}" -- "${DO_MIGRATION}" || exit $?
# explicit range dies with this shell; only v1..v2 persists (lone token = prepare/audit version, not a range); always written so a prior run's range never leaks in
case "$RANGE" in *..*) _RANGE_SENTINEL=$RANGE;; *) _RANGE_SENTINEL="";; esac
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-range-${CSID}" -- "$_RANGE_SENTINEL" || exit $?
case "$FIRST" in prepare|audit|demo) RELEASE_MODE="$FIRST";; *) RELEASE_MODE="notes";; esac
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-mode-${CSID}" -- "$RELEASE_MODE" || exit $?
# Codex provider stop binds one run only (modes/audit-codex.md Provider stop record): the writer replaces whatever an earlier run left at the path, a link included
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-codex-stop-${CSID}" || exit $?
```

<!-- branch: unsupported-flags — isolated; ≤1 call; fires only when unknown flags present -->

**Unknown flags**: if any `⚠ unknown flag:` lines printed above, invoke `AskUserQuestion` naming those flags in its question text (tool output is not reply text the user reads) — (a) **Abort** (stop, re-invoke) · (b) **Continue ignoring**. On Abort: stop.

## Shared setup

Run this first. Extracted to `bin/release_setup.py` — resolves `SKILL_DIR`, `REPO_ROOT`, portable scratch `BRANCH`, raw `BRANCH_REF`, persistent `BRANCH_KEY`, `DATE`, `LAST_TAG`, `CHERRY_PICK_SUBJECTS`, `SOURCE_TAG_REF`, `SHIPPED_ELSEWHERE_TAGS`. It refuses detached HEAD before publishing branch state. Writes each var under `${TMPDIR:-/tmp}/release-setup-${CSID}/`; stable-branch banner and "no stable tag" warnings go to stderr. One block first runs the cold-start fallback (sets `$_OSS_SHARED`) and loads `agent-resolution.md`, then the setup script:

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
_OSS_SHARED=$(python -I "$PLUGIN_ROOT/bin/resolve_shared_path.py" oss skills/_shared 2>/dev/null)  # timeout: 5000
# persist (Check 41)
python -I "$PLUGIN_ROOT/bin/write_sentinel.py" "${TMPDIR:-/tmp}/release-oss-shared-${CSID}" -- "${_OSS_SHARED:-}" || exit $?
# loads: oss-shared-resolver.md
[ -d "$_OSS_SHARED" ] && cat "$_OSS_SHARED/agent-resolution.md"  # timeout: 5000
python -I "$PLUGIN_ROOT/bin/release_setup.py" || exit 1  # timeout: 600000
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
IFS= read -r REPO_ROOT < "${TMPDIR:-/tmp}/release-setup-${CSID}/REPO_ROOT" 2>/dev/null || REPO_ROOT=""
IFS= read -r BRANCH < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH" 2>/dev/null || BRANCH=""
IFS= read -r BRANCH_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH_REF" 2>/dev/null || BRANCH_REF=""
IFS= read -r BRANCH_KEY < "${TMPDIR:-/tmp}/release-setup-${CSID}/BRANCH_KEY" 2>/dev/null || BRANCH_KEY=""
IFS= read -r RELEASE_MODE < "${TMPDIR:-/tmp}/release-mode-${CSID}" 2>/dev/null || RELEASE_MODE=""
IFS= read -r DATE < "${TMPDIR:-/tmp}/release-setup-${CSID}/DATE" 2>/dev/null || DATE=""
IFS= read -r LAST_TAG < "${TMPDIR:-/tmp}/release-setup-${CSID}/LAST_TAG" 2>/dev/null || LAST_TAG=""
IFS= read -r CHERRY_PICK_SUBJECTS < "${TMPDIR:-/tmp}/release-setup-${CSID}/CHERRY_PICK_SUBJECTS" 2>/dev/null || CHERRY_PICK_SUBJECTS=""
IFS= read -r SOURCE_TAG_REF < "${TMPDIR:-/tmp}/release-setup-${CSID}/SOURCE_TAG_REF" 2>/dev/null || SOURCE_TAG_REF=""
[ -z "$REPO_ROOT" ] && { echo "Error: release_setup.py failed — REPO_ROOT empty; verify oss plugin installation"; exit 1; }
[ -n "$BRANCH_REF" ] && [ -n "$BRANCH_KEY" ] && [ -n "$RELEASE_MODE" ] || { echo "Error: release branch identity or mode missing" >&2; exit 1; }
if [ "$RELEASE_MODE" = notes ]; then
    IFS= read -r DO_APPEND < "${TMPDIR:-/tmp}/release-do-append-${CSID}" 2>/dev/null || DO_APPEND="false"
    if [ -f ".temp/release-state-v2/$BRANCH_KEY/journal.json" ]; then
        python -I "$PLUGIN_ROOT/bin/release_append_publish.py" recover --branch "$BRANCH" || exit 1  # timeout: 600000
        echo "Reconciled interrupted append publication; inspect marker and artifacts, then stop this invocation before gathering again."
        exit 0
    fi
    python -I "$PLUGIN_ROOT/bin/release_append_marker.py" guard --branch "$BRANCH_REF" || exit 1
fi
```

**Agent Resolution** — `agent-resolution.md` (loaded above): foundry check + fallback table. Foundry not installed → at every spawn substitute `foundry:X` with `general-purpose` + the table's role prefix and model. Agents this skill dispatches: `foundry:sw-engineer` (gather, size-guard gather, adversarial review), `foundry:doc-scribe` (changelog audit, contributors), `oss:shepherd` (public-facing voice review), `general-purpose` (Codex audit wave runner, `modes/audit-codex.md` Phase 2a); release fix workers (`modes/resolve-findings.md`): `foundry:sw-engineer`, `foundry:doc-scribe` for docs-only and `oss:cicd-steward` for workflow-only packages. The `foundry:humanizer` pass in `modes/release-draft-template.md` keeps its own availability rule. <!-- Inline fallback (if agent-resolution.md unreadable): foundry:sw-engineer → general-purpose, foundry:doc-scribe → general-purpose. -->

**Published baseline handoff** — `release_setup.py` prints `BASELINE_FILE=<path>` for this invocation. The file under the setup directory holds the full commit ID for the newest tag in `SHIPPED_ELSEWHERE_TAGS`, or `LAST_TAG` if that list is empty. It is empty when no published tag resolves. Keep the literal path from this setup output and bind it as `BASELINE_FILE` in every later shell that reads it, including after compaction or another release invocation in the same session.

<!-- branch: no-stable-tags — isolated; ≤1 call; fires only when repo has no stable git tags -->

When no stable tags exist, `LAST_TAG` resolves to initial commit — surface via `AskUserQuestion` ("No stable tags found. Range base is initial commit — proceed?"). Options: (a) Proceed with initial commit as base · (b) Abort — stop release process. On (b): stop, print "Release aborted — no stable tags found; create a tag first with `git tag v0.1.0`" and exit.

## Gather changes

<!-- loads: modes/gather-changes.md -->

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
_OSS_RELEASE="$PLUGIN_ROOT/skills/release"
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_RELEASE/modes/gather-changes.md"  # timeout: 5000
```

Follow the loaded section in order, then continue below.

## Explore codebase

<!-- loads: modes/scope-validation.md -->

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
_OSS_RELEASE="$PLUGIN_ROOT/skills/release"
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_RELEASE/modes/scope-validation.md"  # timeout: 5000
```

Follow the loaded section in order, then continue below.

## Audit changelog

<!-- loads: modes/changelog-contributors.md -->

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
_OSS_RELEASE="$PLUGIN_ROOT/skills/release"
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_RELEASE/modes/changelog-contributors.md"  # timeout: 5000
```

Follow the loaded section in order, then continue below.

## Identify highlights

Pick top 3–5 most significant changes from Classify. Ranking: breaking changes > new public API > major UX improvements > notable fixes. Give each one the evidence form that fits it, pulled from the explore-codebase diff. A new capability gets a short code example that demos it; a changed behaviour gets a before/after example that illustrates the change. Code examples exist only to demo a new capability or illustrate a change, never as filler. When the public API holds and the gain is a significant measured performance improvement, show a compact comparison table instead of code (columns: metric or workload, before, after, change), with the conditions under it. Take every figure from a measurement that exists (benchmark output, a CI result, or PR text that quotes measured output with its conditions), never from an estimate or an author's rough claim such as "about 2x faster"; with no measurement, describe the improvement without numbers and omit the table. Drives Summary pitch and Spotlights section.

## Draft migration guide

Always produce. No ⚠️ Breaking, 🗑️ Deprecated or ❌ Removed items → single line "No breaking changes, deprecations or removals in this release." (no snippet). Any such item → before→after snippet per **Snippet shape** below — deprecations or removals without breaking changes included. State in preamble: API deprecated in prior release and now removed → ❌ Removed (not Breaking).

**Split by what the reader must do.** Group the guide under these subheadings, in this order, and omit an empty one:

- `### ⚠️ Breaking changes` — only what worked before and now fails or behaves differently with no earlier deprecation warning or forwarding shim. Direct wording, one snippet per symbol.
- `### 📅 Scheduled changes` — removals or changes of something an earlier release already deprecated with a warning. Users should already be on the replacement, so each entry is a clarification and a final reminder in the **Tone for Scheduled changes** below, never a breaking change.
- `### 🗑️ New deprecations` — what this release deprecates and what to move to before the announced removal.

Evidence decides the group: a warning or forwarding shim for the symbol at the published baseline → Scheduled; none, or evidence that cannot be read → Breaking. A symbol is listed under exactly one subheading, and the upgrade call in the Summary names Breaking changes only; Scheduled changes may add a short reminder clause.

**Snippet shape** (canonical — DRAFT.md Migration guide, `MIGRATION.md`, append, prepare, strike, provenance and review paths reference this, never restate):

- Scope: one snippet per migration symbol — each ⚠️ Breaking / 🗑️ Deprecated / ❌ Removed symbol write-up and `### <symbol>` block. Never one per call site: `breaking_callers` call sites (`migration_lines`) are listed under their symbol's snippet as evidence lines (`` `caller` — `path` ``), no snippet each.
- Published baseline = the commit ID read as `BASELINE_REF` from this invocation's `BASELINE_FILE`. Use it for both classification and migration evidence, including `--append`. If the file has no published commit, leave the Before claim unverified.
- Evidence only: `Before` only from `git show <published baseline>:<path>`, `After` only from HEAD; identifiers verbatim, trimmed to the changed call (the symbol's call shape, or one caller line present at both refs). Diff lines (`-`/`+`, incremental `--append` ranges included) only locate the change, never source a snippet — an intermediate form never shipped.
- Removed symbol → `Before` from the published baseline, `After` = its replacement at HEAD; no replacement → no snippet plus a one-clause reason.
- No verifiable old/new code (config-only, behavior-only, form absent at either ref) → state the change in prose plus the setting's before and after, each on its own line (`` Before: `timeout: 30` `` then `` After: `timeout: 60` ``), when both values are verifiable; else omit the snippet and say why in one clause. Never fabricate code.
- Form: one minimal fenced block, a few lines; fence language matches the source file; `Before` first, then `After`, each label a code comment in that language on its own line above its code (`# Before (<previous version>)`, `# After (<this version>)`). Every before/after the skill writes — fence, setting, comment or behavior prose — puts Before and After on separate lines, never joined on one line (`X → Y`). A commented output or behavior inside a fence follows the same rule: one comment line for what Before gave, another for what After gives (`# Before: returns 3`, `# After: returns 4`), never `# was 3, now 4` on one line. Only grouped-table rows keep `old → new` in one row.
- Raised dependency minimum → the snippet is the requirement line at the published baseline and at HEAD; say that environments pinned below the new minimum must upgrade that package or stay on the previous release. Never describe it as deprecated or scheduled.
- Grouping: a run of more than 3 mechanical items sharing one transformation (pure renames, same-shape deprecations, moved imports) → one shared representative before/after snippet plus a compact `old → new` table with one row per symbol. Every symbol keeps its row, so migration-doc coverage (`[MISSING-MIGRATION]`) still matches names and a row counts as covered with an upgrade path. Signature or behavior changes keep an individual snippet. Each row obeys the evidence rule (old name at the published baseline, new name at HEAD).
- Unit: a migration item = heading + prose + fence (+ its call-site evidence lines) — record (provenance `anchor_text`), add and strike it as one unit, never leaving an orphaned fence. Grouped block: record, add and strike per table row; the struck row was the representative → re-derive the shared snippet from a surviving row; last row struck → strike the whole block as one unit.
- Rewrites (shepherd, humanizer) keep every fenced code block byte-identical; the orchestrator compares fences before and after each rewrite and restores the pre-review fences on any difference (`modes/release-draft-template.md`).
- Gate: adversarial review dimension 1 checks every fence line and grouped table row against its ref (`modes/adversarial-review.md`).

```python
# Before (<previous version>)
old_name(arg, flag=True)
# Before: returns a list
# After (<this version>)
new_name(arg, enabled=True)
# After: returns a tuple
```

**Tone for Scheduled changes** (deprecated earlier, removed or changed now as announced): calm, matter-of-fact, reassuring. Say it was deprecated since `<version>` with a warning, this removal is the planned follow-through, then give replacement and a short Before/After per **Snippet shape**. No alarm words (breaking, urgent, must, suddenly, dropped, no longer works), no ⚠️. Say users already on the replacement need no change. Unwarned breaking changes keep direct wording.

If `migration_gaps` non-empty (from Validate migration docs): for each `[MISSING-MIGRATION]` item, add that symbol's coverage per **Snippet shape** (its own section, or a row in a grouped block). For each `[SHALLOW]` item, expand existing coverage to add concrete upgrade instructions and its snippet when missing.

If `breaking_callers` non-empty (from Breaking-change classification): for each Breaking symbol, add a section with its one **Snippet shape** before→after and its external call sites (the `migration_lines`) listed under it as evidence lines, so downstream consumers see exactly which call sites must change. When that phase reported `query_complete:false`, prefix the section "Affected call sites (possibly-incomplete — codemap coverage partial)".

## Generate release demo

<!-- loads: modes/notes-draft.md -->

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
_OSS_RELEASE="$PLUGIN_ROOT/skills/release"
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$_OSS_RELEASE/modes/notes-draft.md"  # timeout: 5000
```

Follow the loaded section in order, then continue below.

## Mode: prepare

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload SKILL_DIR (Check 41)
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
[ -f "$SKILL_DIR/modes/prepare.md" ] || { echo "Error: modes/prepare.md not found at $SKILL_DIR/modes/prepare.md — verify oss plugin installation"; exit 1; }
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/modes/prepare.md"  # timeout: 5000
```

Follow above and execute.

> Confidence block — prepare mode: end response with `## Confidence` block per CLAUDE.md output standards after prepare.md completes.

## Mode: audit

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload SKILL_DIR (Check 41)
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
[ -f "$SKILL_DIR/modes/audit.md" ] || { echo "Error: modes/audit.md not found at $SKILL_DIR/modes/audit.md — verify oss plugin installation"; exit 1; }
# refuse to audit already-published release
IFS= read -r _REST_LINE < "${TMPDIR:-/tmp}/release-rest-${CSID}" 2>/dev/null || _REST_LINE=""; _AUDIT_VERSION=${_REST_LINE%% *}
if [ -n "$_AUDIT_VERSION" ] && { ! REMOTES=$(git remote 2>/dev/null) || [ -n "$REMOTES" ]; }; then
    if gh release view "$_AUDIT_VERSION" --json tagName --jq .tagName >/dev/null 2>&1; then  # timeout: 15000
        echo "! BLOCKED — $_AUDIT_VERSION is already a published release on GitHub. /oss:release audit checks FORWARD readiness only."
        echo "  For retrospective analysis use: /oss:analyse "
        exit 1
    fi
fi
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/modes/audit.md"  # timeout: 5000
```

Follow above and execute.

> Confidence block — audit mode: end response with `## Confidence` block per CLAUDE.md output standards after audit.md completes.

## Mode: demo

```bash
PLUGIN_ROOT=$(python -I "${CLAUDE_PLUGIN_ROOT}/bin/resolve_plugin_root.py" --plugin-name oss) || exit $?; export PLUGIN_ROOT
export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
# reload SKILL_DIR (Check 41)
IFS= read -r SKILL_DIR < "${TMPDIR:-/tmp}/release-setup-${CSID}/SKILL_DIR" 2>/dev/null || SKILL_DIR=""
[ -f "$SKILL_DIR/modes/demo.md" ] || { echo "Error: modes/demo.md not found at $SKILL_DIR/modes/demo.md — verify oss plugin installation"; exit 1; }
python -I "$PLUGIN_ROOT/bin/render_plugin_root.py" "$SKILL_DIR/modes/demo.md"  # timeout: 5000
```

Follow above and execute.

> Confidence block — demo mode: end response with `## Confidence` block per CLAUDE.md output standards after demo.md completes.

</workflow>

<notes>

- **Doc artifacts ≠ released product**: CHANGELOG.md, DRAFT.md, MIGRATION.md, SUMMARY.md, demo.py = communication artifacts; released product published separately via `git tag`, `gh release create`, PyPI upload.
- **Numbers reference**: numeric limits documented with rationale in `guidelines/numbers-reference.md`; update whenever limits change
- Filter noise (CI config, dep bumps, typos) unless user-impacting
- **Public-facing content policy**: user-visible changes only. Never include: internal staff names, internal maintenance, CI/tooling, internal dep bumps, housekeeping with no user impact.
- **Contributor email privacy**: `.temp/` must be in `.gitignore` — emails from `git log --format="%aN <%aE>"` must not leak into repo.
- Public-facing output co-authored with `oss:shepherd` — follow shepherd voice protocol:
  ```bash
  export CSID="${CLAUDE_CODE_SESSION_ID:-$PPID}"
  IFS= read -r _OSS_SHARED < "${TMPDIR:-/tmp}/release-oss-shared-${CSID}" 2>/dev/null || _OSS_SHARED=""
  cat "$_OSS_SHARED/shepherd-voice.md"  # timeout: 5000
  ```
- **Demo mode output**: jupytext percent format — convert with `jupytext --to notebook <file>.py`; replace placeholder URLs before publishing; Colab badge URL must point to actual notebook after upload

<!-- branch: demo-synthetic-fallback — only when real data unavailable; isolated deep in demo path -->

- **Demo real-world-only policy**: use actual project data/fixtures/API — synthetic requires explicit user approval; fallback: (1) document each failed attempt in `## Demo attempts`, (2) ask Codex if available, (3) ask user via `AskUserQuestion`, (4) synthetic only on explicit approval
- **Changelog audit preserves history**: add missing entries and flag unrelated or uncertain extras. Remove only the exact confirmed stale Unreleased claim for an unshipped revert/pivot; preserve historical entries and every unrelated item.
- **`--append` notes** (marker location, patch-id provenance store, integration scope, post-merge re-validation gate, collapse guard, Summary folding): `modes/append-cross-cycle.md` § Append notes, loaded with the cross-cycle procedure for an `--append` run.
- **Every completed `notes`-mode write refreshes the marker** — including plain (non-`--append`) runs. Marker refresh uses the completed range endpoint after the final truth gate; an explicit range ending before `HEAD` never certifies later commits. The workflow then records a receipt bound to branch, source `HEAD`, range endpoint, and exact nonempty draft bytes, and `write` refuses missing or stale receipts. This is a workflow gate against accidental direct writes, not an attestation against a local caller who forges workflow inputs. New side effect for users who've never used `--append`: a `.temp/release-state-v2/<branch-key>/marker` file now appears. It is gitignored and seeds the baseline for later `--append` adoption without changing `DRAFT.md`/`CHANGELOG.md` output.
- **Confidence scores classification accuracy, not artifact completeness** (`notes` and `prepare` classification output; `audit` and `demo` keep the generic quality-gates Confidence rule): base the score on the evidence classification used — commit bodies, `BREAKING CHANGE:` footers, revert trailers, PR descriptions. Skipped Truth check / baseline / codemap verification and unresolved URLs or handles are listed as `(-0.00)` Gaps only when no specific classification depends on them. Deduct for a skipped Truth check with any ❌ Removed / ⚠️ Breaking Changes item, or when a specific classification hinges on other repo state that went unverified: prior deprecation (❌ Removed vs ⚠️ Breaking Changes), a revert whose original may predate `$RANGE`, or a Truth-check removal or reclassification.
- Follow-up chains:
  - Readiness check → `/oss:release prepare <version>` runs built-in audit first; use standalone `/oss:release audit [version]` only for readiness check without cutting release
  - Breaking changes → `/oss:analyse` for ecosystem impact
  - Notes/changelog written → `gh release create` must be user-run via project tooling
  - `migration` content written → add to project docs, link from CHANGELOG entry

</notes>

<calibration>

Registered: `notes` mode — classification accuracy (change type, section assignment, noise filtering).

Future candidates (not yet registered): `prepare` (pipeline completeness), `audit` (verdict accuracy: READY/NEEDS_ATTENTION/BLOCKED), `demo` (headline feature selection, narrative quality, code cell correctness).

</calibration>
