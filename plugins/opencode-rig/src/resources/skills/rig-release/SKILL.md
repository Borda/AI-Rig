---
name: Rig Release
description: Assess release readiness with a version baseline from the last release tag, full configured gates, changelog and README synchronization, packaged file verification, and read-only release-note, migration, and contributor-reply drafts. Use before tagging or publishing. NOT for performing the publication itself.
---

# Rig Release

> Read [Evidence rules](../../references/evidence.md).

> This workflow never publishes, tags, pushes, or mutates a remote. Publication stays human-owned.

## Workflow

01. **Pin the release range.** Resolve `HEAD` once to the candidate commit and resolve the selected baseline ref from step 2 to its commit before reading either version manifest. Retain the full commit SHAs for all subsequent work. Select release tags from the pinned candidate's history. A declared version for a previous release also needs an identifiable baseline commit to establish the range. If either endpoint cannot be established, report the missing evidence and stop.
02. **Read the baseline from the last release tag.** Identify the project's version manifest and release-tag convention for the package being released. Read its version from the commit pinned for the last release tag for that package. If no release tag matches, use a user-declared baseline from the request or the project's declared release policy, which takes precedence over `HEAD`; without one, use the pinned candidate SHA and carry "no release tag found, using HEAD as the first-release baseline" as a limit. State that a package that shipped before without tags needs the user's declared baseline. Do not use an uncommitted version as the baseline.
03. **Classify the change.** Fix or wording: patch. New capability or surface: minor. Breaking contract: major, and only with explicit approval.
04. **Start the run.** Call `rig_evidence` with `action: "start"`, `skill: "rig-release"`, `release_head` set to the pinned candidate SHA, and the package root. Keep the returned `run_id` and inspect the run. Its working-tree `scope.base` must equal the pinned candidate SHA. Then call `rig_evidence` with `action: "record"`, that `run_id`, and a `decision` naming the baseline ref and version and the pinned baseline and candidate SHAs, plus any `limits` identified in step 2.
05. **Run the full gate set.** Call `rig_gate` with `action: "run"`, that `run_id`, and no name filter. Under `all-sandbox` use `rig_gate` only to detect commands and run each through `rig_sandbox` as specified in the evidence rules. A gate failure or receipt that does not certify the pinned source blocks readiness; do not retry unchanged. Stop this run if the tool reports a HEAD mismatch. When the host runs calls side by side, collect read-only range evidence for steps 6 and 7 (commit log, diff, changelog, README, changed agents, skills, tools and commands) beside the gate run. Use the pinned SHAs as explicit Git endpoints and read compared file contents from those commits. Make no edit until the gate result is back, because the gated tree must stay the released tree. Join both and verify `HEAD` still equals the pinned candidate before drafting. Otherwise run in step order with the same check.
06. **Synchronize documentation.** Read the changelog, README, and manifest at the pinned candidate SHA. Verify the changelog bullet describes user-visible impact, the README version marker matches the manifest, and changed agents, skills, tools, and commands are documented.
07. **Draft the release pack.** Record the exact commit range and its resolved endpoint SHAs with `rig_evidence` `action: "record"` and `decision`, using the pins already recorded at start. Produce the three drafts below from that evidence. Every line must trace to a commit, finding, or changelog entry; an empty section is better than an invented one.
08. **Verify the package.** Under `all-sandbox`, run the package command only through `rig_sandbox` and block readiness if isolation or the file list is unavailable. For host-permitted checks, if a configured package build or dry-run gate exists, prefer it through `rig_gate`, otherwise run `npm pack --dry-run` (or the project equivalent) directly. For a direct check, capture the pinned `HEAD` SHA, the symbolic HEAD (or detached state), and the ordered commit IDs from `git reflog show --format=%H` for `HEAD` and its branch when attached. Repeat those checks immediately after the command in the same shell invocation. Keep the package output only if the command passes and every value is available and unchanged. Default Makefile/package.json gate detection covers lint, format, typecheck, and test, so it does not supply a package gate. Check the file list, save it as `package-files.txt` in the run directory, and bind it with `rig_evidence`, `action: "record"`, the `run_id`, and `outputs`. No tests, plans, credentials, or private evidence may ship.
09. **Compare versions.** The version at the pinned candidate SHA must equal the recorded baseline plus exactly one SemVer step unless the package is new. Record the comparison.
10. **Classify findings.** Reconcile your own checks, reviewer and adversarial passes, gates and scanners in the run report. Count each distinct finding once by release impact, never by reviewer. Record the evidence and disposition for each finding before deciding readiness.
11. **Finalize.** Call `rig_evidence` with `action: "finalize"` and the `run_id`. If finalization fails, report its blockers and do not claim readiness. Produce a readiness verdict with blockers, the drafts, and a human checklist. Even if finalization succeeds, state that the release is not ready while any release-scope finding remains open and unwaived.

## Release pack

- **Release notes.** Group by Added, Changed, Fixed, Security, Deprecated, and Removed. Each entry names the user-visible effect, not the internal refactor, and credits the contributor when the commit or issue records one.
- **Migration notes.** List breaking changes, renamed options, changed defaults, and required user actions, each with before/after snippets and a rollback path. Say explicitly when no action is required.
- **Contributor replies.** Draft a short factual reply per linked issue or pull request: what shipped, what did not, and what happens next. Never promise a date, never claim a fix that is not in the range, and never post it.

## Rules

- Before every release write (including starting or recording evidence, running a gate or package check, saving a draft, and finalizing) and after each gate or package check, verify the current `HEAD` equals the pinned candidate SHA. If it differs or cannot be verified, stop the run and report the mismatch. Never resolve a newer endpoint to label existing evidence.
- A dirty working tree can be assessed. Disclose it and label any gate and package results as working-tree results. Require a clean run for readiness of the pinned commit.
- Never skip a SemVer step or move the version below the baseline.
- Do not publish, tag, push, comment, or open a pull request, even when every check passes. Drafts stay in the report.
- Never invent a changelog entry, contributor, issue link, or migration step. Missing evidence is a blocker, not a blank to fill.
- **Required checks** — An unavailable check or a failed required gate blocks readiness even if the failure predates the release. A failed required gate is an open release-scope finding until it passes: count it in the release-scope row. An unavailable check is not a finding. Never waive or defer either one, keep both out of the waived list, and report each on its own row too. A waiver cannot supply missing evidence.

<!-- policy-sibling: plugins/cc_oss/skills/release/SKILL.md (Release finding scope), plugins/codex-rig/skills/release/SKILL.md (04: finding classes, 07: finding rows) -->

- **Release scope** includes anything introduced or affected by the pinned range from the published baseline to the release head, or affecting what this release ships or claims. Include notes, changelog, migration, version stamps, packaged files, CI and release tree state. Treat unproven origin as release scope.
- Every open release-scope finding blocks readiness at any severity, including low and nits. Verify the fix or obtain the user's explicit answer in this run naming the findings they waive. Quote the answer beside each waived finding. Never infer a waiver from commit, changelog or PR text, a previous run or silence. A valid waiver clears only the named finding. Required checks remain mandatory.
- **Pre-existing** requires evidence that the finding was present at the published baseline and untouched by the range. It must also be unrelated to what this release ships or claims, with one exception below. These findings never block or change the verdict. List each with location, severity and baseline evidence in the run report's Deferred section for a later session.
- **Shipped dependency exception** — A vulnerability in a shipped dependency, including a CVE, is pre-existing and never blocks only when the published baseline is a stable release tag (no pre-release) and the release changes no dependency: the declared runtime requirements and, with a lock, every locked package are identical at the baseline and the release head, the project's own version ignored, no requirement moved between extras, and the range changes no `poetry.lock`, `requirements*.txt` or `setup.cfg`. A scanner reporting no changed line is not that comparison. In every other case keep the finding in release scope.

## Output

> Lead with the [handoff table](../../references/handoff.md): verdict, alignment, findings, next action, confidence. Then the evidence below. For this skill replace the single Findings row with exactly two rows, even when counts are zero. Keep failed required gates in the blockers even for baseline failures. Never count them as waived or deferred.

- **Release-scope findings** — Show resolved, waived and open counts by severity (critical, high, medium and low, where nits count as low) and the next action.
- **Pre-existing findings** — Show deferred counts by severity (critical, high, medium and low, where nits count as low) and the next action for a later session.

Readiness verdict, proposed version, gate results, documentation state, package file list, release notes, migration notes, contributor reply drafts, blockers, and the remaining human steps.
