# 🤖 Codex Rig — Native Codex Workflows and Specialist Roles

Codex Rig is the OpenAI Codex product in [Borda's AI-Rig](https://github.com/Borda/AI-Rig). It makes everyday Codex work (investigate, implement, review, release) leave evidence you can check.

It packages 15 reusable workflow skills, one lifecycle-manager skill, 15 canonical specialist role cards, shared quality gates, calibration, and optional health hook as one Apache-2.0-licensed plugin.

| At a glance   |                                                                                                                  |
| ------------- | ---------------------------------------------------------------------------------------------------------------- |
| What it does  | Evidence-backed workflows and bounded specialist role cards for Codex, with auditable artifacts                  |
| Runs in       | [![Codex](https://img.shields.io/badge/Codex-plugins-10A37F)](https://developers.openai.com/codex/cli/reference) |
| Who it is for | Codex users who want verifiable investigate, implement, review, remediate, release and audit workflows           |
| Requires      | Codex CLI with plugin support and Python 3.10+; see [Requirements](#-requirements)                               |
| Install       | Two `codex plugin` commands below; details in [Install from GitHub](#-install-from-github)                       |

```bash
codex plugin marketplace add Borda/AI-Rig --sparse .agents/plugins --sparse plugins/codex-rig --sparse plugins/codemap-py --sparse plugins/bridge_cc-codex
codex plugin add codex-rig@borda-ai-rig
```

Quick start:

1. Start a fresh Codex session and run `$codex-rig:agent-shims doctor` to verify the install.
2. Invoke a skill, for example `$codex-rig:investigate find the root cause of this Windows-only CI failure`.
3. For PR work, use `$codex-rig:code-review #123`, then `$codex-rig:code-remediate #123`; see [Quick start](#-quick-start).

> [!IMPORTANT]
>
> **Default delivery: bounded tasks, depth-first completion.** Validate each task; split it only when it is not yet a coherent, verifiable unit. Follow **plan → challenge → approve within existing authority → delegate or execute → consolidate**.
>
> Finish and verify the active piece before dependent work. Delegate ready independent pieces with focused context; keep the overall map compact. This keeps far-ahead implementation details out of the active context and makes ownership and closure explicit. [Workflow rules](shared/native-skill-contract.md#proportional-execution).

> The version lives in `.codex-plugin/plugin.json`. Codex Rig is peer product to foundry, oss, develop, research, and codemap-py—not copy of repository's `.codex/` configuration.

All skills check the original requested outcome at entry, after recovery or a nested skill, and before delivery.

- Feasible authorized work continues without a generic continue/resume prompt; genuine missing decisions, denied capabilities and exhausted budgets keep their boundaries.
- Recovery preserves required scope, checks, artifacts, format and destination.
- A completed review with failed checks or a nonapproval recommendation is distinct from an incomplete report; permitted parent fallback can finish the report before remediation resumes.

> Value at a glance: one plugin you can verify on its own gives you evidence-backed workflows, bounded specialist role cards, portable fallbacks, and auditable artifacts, and it doesn't pretend Codex has native persistent-agent selection.

> [!WARNING]
>
> Current limits at a glance:
>
> - Named-agent shim installation remains platform-blocked.
> - This checkout defines a project-local opt-in `github-read` profile; other projects need explicit installation of the Codex-home profile.
> - Other networked paths retain their runtime approval requirements.
> - Codex CLI, Python 3.10+, and optional `gh`/Kaggle authentication are needed for their respective paths.
> - Shim mutation is unsupported on Windows and network/distributed filesystems.

Contributing or want internals? See [DEVELOPMENT.md](DEVELOPMENT.md).

**📋 Contents**: [What Codex Rig adds](#-what-codex-rig-adds) · [Requirements](#-requirements) · [Install from GitHub](#-install-from-github) · [Quick start](#-quick-start) · [Skills](#-skills) · [Specialist role cards](#-specialist-role-cards) · [Documentation](#-documentation) · [Git approval and commit handoffs](#-git-approval-and-commit-handoffs) · [Uninstall](#-uninstall) · [Related articles](#-related-articles) · [License](#-license)

<a id="-what-codex-rig-adds"></a>

## 🎯 What Codex Rig adds

A typical session runs `$codex-rig:investigate find the root cause of the failing test`, then `$codex-rig:implement apply the verified fix`, then `$codex-rig:code-review review the current diff` (all in [Quick start](#-quick-start)). Each ends with a report in a fixed frame: Outcome, Results, Verification, Remaining, Confidence, Artifact, Recommendations / next steps.

- **A complete development loop:** investigate, assess, implement, review, remediate, optimize, release, and audit with measurable gates.
- **Delivery principles in every session:** the installed global instructions state consistent simple delivery, root cause not symptom, automatic correction and recovery, and honest stops with real handoffs, so they govern every change even in a session that loads no workflow skill.
- **Specialist depth without permanent agent install:** exact packaged role cards can guide independent blank agents or inline passes.
- **Bounded context:** each specialist receives narrow context pack instead of whole parent thread.
- **Evidence-backed completion:** workflows write reports under `.reports/codex/<skill>/…`, validate the final response after gates, and disclose failed gates and confidence limits.
- **Readable reports:** each ends with Recommendations / next steps naming an owner for every open item, and every proposed or created commit records its changes, verification and limits.
- **PR review and remediation:** reviews of different PRs run concurrently in linked worktrees, and remediation reassesses review concerns against current code. Execution details: [capability details](docs/reference.md#-capability-details).
- **Scoped network access:** shell networking stays blocked by default outside an active profile; see [Network access and GitHub reads](docs/approvals-and-network.md#network-access-and-github-reads).
- **Calibration:** fixed and behavioral checks measure recall, precision and confidence accuracy across skills and roles.
- **Optional codemap-py structural context:** selected workflows probe the public codemap-py CLI for structural facts and fall back to bounded file inspection when Codemap is absent; see [Optional codemap-py structural context](docs/roles-and-routing.md#-optional-codemap-py-structural-context).

Work stays focused on the user's goal. Necessary root-cause investigation remains part of the task; separate incidental concerns are surfaced before expanding scope.

<a id="-requirements"></a>

## ✅ Requirements

- Codex CLI with plugin support and Python 3.10+
- On Python 3.10, `tomli` in the same interpreter used for profile setup or `sync_codex.py`; Python 3.11+ uses `tomllib`
- GitHub CLI (`gh`) installed and authenticated for complete PR review, checkout, and private evidence; public metadata fallback remains limited
- Kaggle CLI installed and authenticated for grounded Kaggle workflows; when it is missing, Codex Rig only explains user-owned setup and never installs it
- Public GitHub access for Git marketplace install or refresh
- Windows, macOS, or Linux for workflows, package verification, sync, and read-only diagnostics; a POSIX local filesystem only for authenticated legacy agent-shim cleanup

> [!NOTE]
>
> No official marketplace is assumed. Local, unpushed changes are not installable from GitHub.

- `make sync-codex` uses a filtered sparse Git checkout of the catalog and all five managed plugins (Codex Rig, Codemap-py, bridge_CC-Codex, colab-session and jobs-runner), and migrates older full checkouts before reinstalling plugins. The native question provider requires Python 3.10 or newer available as `python` on the executable search path inherited by Codex. Codex Rig sync validates this prerequisite and does not install a global interpreter shim.
- If the host cannot start the provider, keep the required decision unresolved and use another permitted input route only when available.

<a id="-install-from-github"></a>

## 📦 Install from GitHub

```bash
codex plugin marketplace add Borda/AI-Rig --sparse .agents/plugins --sparse plugins/codex-rig --sparse plugins/codemap-py --sparse plugins/bridge_cc-codex
# Optional reproducible release pin (replace <release-tag> as described below):
# codex plugin marketplace add Borda/AI-Rig --ref <release-tag> --sparse .agents/plugins --sparse plugins/codex-rig --sparse plugins/codemap-py --sparse plugins/bridge_cc-codex
codex plugin add codex-rig@borda-ai-rig
```

- The primary command follows GitHub repository's default branch. The commented form pins immutable release bytes.

> [!WARNING]
>
> Pick `<release-tag>` from the published `codex-rig-v*` tags of the repository, and use only a tag whose `plugins/codex-rig/scripts/install_github_read_rules.py` exists. Older tags such as `codex-rig-v0.4.0` predate that helper and cannot complete the current profile setup or sync workflow. Without a verified tag, use the primary command.

For reply guidance after a direct install, start a fresh Codex session with hooks enabled and review the hook when Codex asks. Once trusted, the session-start hook supplies the reply style for ordinary conversations, even before you invoke a skill.

- Explanations and refusals lead with the outcome, use bullets or comparison tables where helpful, and use long paragraphs when you ask for them.
- A blocked reply recommends a concrete next step, identifies who can take it and explains how to check whether it worked. If no feasible way forward exists, the reply explains why the goal remains unmet. Completed work needs no invented follow-up.

Verify install in fresh session:

```text
$codex-rig:agent-shims doctor
$codex-rig:audit
```

- `doctor` verifies active package, manifest, helpers, role cards, and legacy shim state without writing.
- The audit workflow checks consuming repository and reports concrete gaps, tracing producer/consumer guarantees through the next ordinary user action. Skill/all audits also emit prompt-efficiency evidence; `axis=value-per-token` accepts a candidate only with matched native/tokenizer evidence, no hard-guard regression, and declared material cost reduction.
- Audit finalization derives copied gate, confidence, and digest fields from retained evidence while preserving authored findings and the same validation requirements. Implement and Manage load their portable-only instructions after that route is selected; Profile reads the shared contract sections relevant to its work.
- `$codex-rig:audit` with `axis=consolidate` and a target is advisory:
  - It discovers overlapping instruction intent in configuration, skills and roles.
  - It recommends `keep`, local `sharpen` or scope-preserving `merge-prune`.
  - It edits no sources and opens no fix-selection gate. See [Advisory Consolidation](skills/audit/references/consolidate.md).

Audit, Management, Research and Profile details:

- Audit accepts `mode=upgrade|adversarial` and reports ranked findings, concrete remediation proposals, gates and coverage limits without a fix-selection checkpoint.
- Management scans require ripgrep (`rg`) on PATH.
- Research dispatches its planned specialist wave after optional codebase mapping, including when mapping is inapplicable.
- Profile reads rows up to 8 MiB and labels selected sessions `session-1`, `session-2`, and so on without exposing input basenames.

The global-instruction installer:

- supports a read-only `--check` for managed/unmanaged overlap and stale blocks;
- refuses overlapping policy on ordinary installation; a separately reviewed `--migrate-legacy-prefix-sha256` removes only the exact digest-selected old prefix, saves a full backup, and preserves custom suffix bytes;
- never deletes user skills automatically;
- states the four delivery principles next to the Root cause rule, so every session applies them even when no workflow skill loads;
- writes the absolute installed Codex Rig root into the block's `PLUGIN_ROOT` line so every packaged `shared/<file>` pointer resolves from sessions in any project.

Repository-specific setup and synchronization are documented in the [managed global instructions guide](../../.codex/README.md#managed-global-instructions).

<a id="-quick-start"></a>

## ⚡ Quick start

Skills can be invoked explicitly with `$codex-rig:<skill>` or selected implicitly when request matches their description.

```text
$codex-rig:investigate find the root cause of this Windows-only CI failure
$codex-rig:implement apply the verified fix and run relevant gates
$codex-rig:code-review review the current diff with no prior assumptions
$codex-rig:code-remediate close the high-severity findings
$codex-rig:release assess release readiness for the current package
```

For PR work:

```text
$codex-rig:code-review #123
$codex-rig:code-remediate #123
$codex-rig:code-remediate #123 +review
```

- A bare PR number, `#number`, PR URL, or natural-language PR target refreshes current online PR items and verified local checkout directly, so it does not require assessed review artifact.
- Add `+review` to join review with remediation. A known interrupted standalone review of the same PR prompts for **New review**, **Resume last one**, or **Stop**, even if the earlier review was interrupted before creating a run. With no matching history, Code Remediate starts a fresh review immediately. It admits the completed report or reuses eligible evidence, then reconciles it with current online feedback before selecting fixes. If admission identifies a newer unfinished review owned by the joined invocation, Code Remediate resumes it at its first unmet checkpoint and reconciles its validated findings before finalizing. If you request to proceed with available findings before review completes, Codex binds your affirmative choice to that run, PR revision and admission failure.
- `+report`, report aliases and explicit paths request existing evidence only.
- [Queue several PRs](docs/pr-review.md#queue-several-prs) with `--batch N` on either skill. Standalone review can draft inline feedback. Remediation can select all findings, group verified fixes by topic and queue separate push approvals.
- For an existing report, each finding is checked against the current source. The report retains its original revision and verification limits.

To remediate latest assessed review created in current session without refreshing PR evidence or online comments:

```text
$codex-rig:code-remediate review
```

When same invocations are passed from shell, quote them so `$` is not expanded:

```bash
codex '$codex-rig:code-review #123'
codex '$codex-rig:code-remediate #123'
codex '$codex-rig:code-remediate #123 +review'
codex '$codex-rig:code-remediate review'
```

<a id="-skills"></a>

## 🔧 Skills

> Skill frontmatter uses compact routing descriptions to conserve Codex skills catalog; each `SKILL.md` body remains complete workflow contract. Workflow instructions live in `skills/<name>/SKILL.md`; shared executable contracts live in `shared/`.

Codex Rig installs 16 skills: 15 workflows plus legacy shim manager.

| Skill                                                    | Purpose                                                                                                                                                                         |
| -------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [`assess`](skills/assess/SKILL.md)                       | Inspect issue, PR, module, or problem before implementation; emit ranked findings and gates, with a self-critical gate before the result decision.                              |
| [`challenge-resolve`](skills/challenge-resolve/SKILL.md) | Independently review and fix a bounded task through convergence rounds, retaining evidence and explicit stop reasons.                                                           |
| [`audit`](skills/audit/SKILL.md)                         | Detect configuration, workflow, routing, documentation, prompt-efficiency, and quality-gate drift; optionally propose advisory instruction consolidation.                       |
| [`calibrate`](skills/calibrate/SKILL.md)                 | Run fixed and behavioral checks across packaged skills and roles; score recall, precision, and confidence accuracy.                                                             |
| [`code-remediate`](skills/code-remediate/SKILL.md)       | Triage review findings, select valid work, assign owners/verifiers, apply fixes, and prove closure.                                                                             |
| [`code-review`](skills/code-review/SKILL.md)             | Review local diffs or open PRs: assess desired package behavior first, then correctness and risk; read-only. Feature-shaped changes get a pre-diff blind blueprint.             |
| [`implement`](skills/implement/SKILL.md)                 | Run proportionate plan-build-verify work with bounded native implementation owners after independent plan challenges, or the separate promoted read-only route.                 |
| [`investigate`](skills/investigate/SKILL.md)             | Debug code and narrow unknown failures to evidence-backed root cause before implementation.                                                                                     |
| [`kaggle`](skills/kaggle/SKILL.md)                       | Create or extend grounded Jupytext Kaggle notebooks per `shared/notebook-style.md`, grounding schema via authenticated `kaggle` CLI.                                            |
| [`manage`](skills/manage/SKILL.md)                       | Safely create, update, or remove Codex skills and agent configuration with optional disjoint read-only inventory support; mutations remain parent-serial.                       |
| [`optimize`](skills/optimize/SKILL.md)                   | Measure first, reject regressions, resume numeric campaigns, run isolated ablations, and inspect retrospectives; iteration records are staged, then the ledger is created once. |
| [`profile`](skills/profile/SKILL.md)                     | Explain selected native session/agent counters, inclusive tool time and optional supplied-rate cost estimates, with explicit missing coverage.                                  |
| [`release`](skills/release/SKILL.md)                     | Draft traced release notes, complete contributor credits, preserved changelogs, migration and summaries; report readiness in a check/evidence/action table.                     |
| [`research`](skills/research/SKILL.md)                   | Collect current primary evidence, dispatch one specialist wave after the codemap artifact, and map findings to concrete implementation choices.                                 |
| [`sync`](skills/sync/SKILL.md)                           | Inspect active plugin-cache drift or refresh public-GitHub Codex Rig installation without cache edits.                                                                          |
| [`agent-shims`](skills/agent-shims/SKILL.md)             | Diagnose and remove authenticated thin shims from pre-release development; install only reports the platform block.                                                             |

### Execution model

Implementation validates its result candidate before the completion-commit decision; a commit requires passing project-relevant gates and confidence policy with no critical findings.

- It records the actual commit disposition, revalidates changed result or handoff evidence, then promotes only a validated candidate.

> [!IMPORTANT]
>
> Explicit no-commit instructions take precedence.

- **Verification scope:**
  - Whitespace checks cover owned paths or the exact reviewed range; audits report subject whitespace as findings.
  - A passing implementation result requires executed tests or a retained, digest-bound user skip decision; terminal closed reviews retain their review checks.
  - Source inspection disables Git fsmonitor and rejects active executable filters instead of silently changing their semantics.
- **Bounded helpers:** review chunk planning supports at most 10,000 files. Shared diff collection and calibration helper subprocesses have 60-second deadlines; source inspections have 30-second deadlines and the live calibration login probe has a 10-second deadline. Timeouts remain explicit failures.
- **Lightweight path:** small understood reversible local implementation and management tasks get a concise plan, a brief self-challenge, bounded owners or indivisible parent execution, then one bounded independent result challenge and relevant verification. Broad work and requested structured reviews retain the detailed workflow.
- **Plugin maintenance:** Select [Manage](skills/manage/SKILL.md) for role, skill, rule, configuration, setup and agent-harness edits in a verified source checkout.
  - Manage retains parent-owned edits and verification and uses [curator](roles/curator/ROLE.md) for its bounded result review of material instruction or routing changes.
  - Recover interrupted work from its first unmet acceptance check and retain complete gate logs where the workflow provides them.
  - Installed plugin payloads remain immutable.
- **Medium/large work** follows the [proportional execution sequence](shared/native-skill-contract.md#proportional-execution): define and independently challenge one scoped plan, approve it within existing authority, delegate useful bounded disjoint execution or retain indivisible parent execution, implement, then consolidate and verify against every accepted criterion.
- **Authorized execution:** shipped helpers, local preparation, selected edits, and configured checks use current effective grants per [Authorized Workflow Execution](shared/native-skill-contract.md#authorized-workflow-execution). Missing prerequisites are reported as unavailable checks rather than code failures. These contracts neither bypass a runtime denial nor authorize arbitrary unsandboxed interpreters or gate runners.
- **Independence gaps:** if independent coverage is unavailable, permitted work continues and the gap is disclosed without claiming an independent clean review.
- **Final handoff:** every workflow ends with a compact outcome-coupled frame — Outcome, Results, Verification, Remaining, Confidence, Artifact, Recommendations / next steps — defined by `shared/quality-gates.md` and validated by `shared/final-handoff-contract.md`. Replies name the topic or question they answer before giving the outcome. `agent-shims` is the explicit exception: it has no canonical run/result artifact.

**Implement execution architecture** — animated diagram of the lightweight and detailed paths, plan challenges, owner dispatch and gates.

![$codex-rig:implement execution architecture: paths, owners and gates (animated)](assets/images/implement-arch.svg)

### Skill notes

- **`challenge-resolve`:** use `$codex-rig:challenge-resolve` with a bounded task, selected source, and acceptance criteria.

  - Progress tables come only from the ledger helper and include reconciliation of previous dispositions and current carried, repeat-route and new findings for all tiers and security. Old means a known invariant, including closed history, rather than only previous-row carryover. Reviews run before a ledger are disclosed as pre-ledger prose, never invented table rows.
  - Code Remediate enters convergence only if the user explicitly requests the loop. Selecting all findings or adding `+review` keeps remediation single-pass.
  - Outside Code Remediate, repeated review/fix requests, a second independent review of the same change, or a repeated skill review/fix cycle activate the full loop before the next reviewer dispatch, with its stop rules and round budget (a default of 4 review rounds after the baseline when none is stated, none for a request to repeat until clean or resolve all findings).
  - A fresh independent challenger reviews each current-source round and returns structured findings; the parent records signatures in `loop-ledger.json` (schema 4) and shows the validated weighted table in the reply that ends the turn. Each new, reopened or re-tiered open finding carries `found`, `evidence` and `why` entries beside its invariant, and a continuation ledger may link its predecessor by `prior_ledger` and digest; schema 2 and 1 ledgers stay readable.
  - There is no arbitrary three-review cap; recurrence, authority, evidence, stricter caller budgets and the default 4-round budget (not applied to an until-clean or resolve-all request) remain binding.
  - After each round, findings of `medium` or above still open for a third round, counted across linked runs, are grouped by shared cause and their history goes to one read-only advisory pass that weighs a redesign against more patches; the user decides. When the repeats of earlier findings exceed 15% of the findings that were open in the last earlier round of the same scope, the three components with the heaviest repeats go there at once and are not patched before that decision. A redesign has to remove logic; when a later round names the component again, only removal or a documented limit is left. The loop ends when a full review of changed code no longer improves the score enough: when it rises or stays, or falls by less than half twice in a row, counted over all linked runs. Another full review is refused then; you choose between removing the failing part, going back, or accepting the rest as limits, and one last check follows. Each batch of fixes is checked by a fresh reviewer on its own first.
  - Missing provenance, a stale snapshot, a failed ledger/action gate, or an unexpected reviewer response stops the affected route with findings visible, one recommended action, alternatives, and a user decision.
  - After each validated round the cumulative table, with the rounds of every linked run numbered through, is shown with columns `Iteration | Security | Critical | High | Medium | Low | Nits | Weighted score`; each numeric cell is `old + new`, and score weights are `20/10/6/4/2/1`.
  - Large scopes are split into whole-file chunks by `skills/challenge-resolve/chunk_diff.py`; complete child and interaction coverage lets the coordinator pass, and partial coverage stops with a failed review gate. Chunking never turns partial review into full-scope evidence.
  - The fresh challenger receives frozen source, criteria, and original counterexamples, never resolver handoffs or implementation explanations.

- **`profile`:** `$codex-rig:profile` reports a retained view over selected native session JSONL (or the current session when the host supplies an exact thread identity). See [profile workflow](skills/profile/SKILL.md).

  - Native `/status` answers quick session-token questions and `/usage` shows account usage; profile adds no collector.
  - Cost estimates use optional local rate sheets and are hypothetical rather than subscription billing.
  - Missing coverage stays unavailable.

- **`release`:** `notes [base..head] [--changelog] [--summary] [--migration] [--append]`, `prepare <version>`, `audit [version]`, or `demo [range]`; `base->head` is also accepted.

  | Mode      | Behavior                                                                                                             |
  | --------- | -------------------------------------------------------------------------------------------------------------------- |
  | `notes`   | Writes a structured draft.                                                                                           |
  | `prepare` | Writes draft, changelog excerpt, executive summary and migration guide while preserving canonical changelog history. |
  | `audit`   | Reports readiness and can start fixes on their own branches; the release branch and its documents stay unchanged.    |
  | `demo`    | Must execute before completion.                                                                                      |

  - Credits include human noreply authors, coauthors, and docs/test contributors; bot authors stay in a separate classification inventory with one aggregate credit.
  - Incremental runs preserve hand edits and advance the checkpoint only after validation.
  - Publication and installation propagation remain human-owned.
  - Release-draft templates use short square-bracket fields; finished notes replace every field and omit template instructions.
  - The readiness table separates release-scope findings from deferred pre-existing findings.
  - Release scope covers problems the release causes, each with its proof: regressions against the last release, new behaviour that fails in its documented use, added security exposure and defects in the release state. Everything else, a finding of unproven origin included, is recorded as pre-existing and never blocks. Performance and optimisation ideas never block either, unless the release itself causes the slowdown.
  - Wrong or too broad statements in the changelog, notes and migration guide are corrected, not reported.
  - A release gets one round of finding and fixing. A medium problem first found after it is recorded for the next release and blocks nothing; critical and high ones still block. A fix pull request you adapted during review needs one more `prepare`, which reads only the later commits and asks only about what is still open and about answers whose files changed or that name no file.
  - A rerun gives reviewers only the commits after the last complete review and keeps your earlier waivers while the release and the files they name are unchanged. After two rounds of fixes to one source file you decide between reverting, stating the limit, postponing or one more fix.
  - A pending version bump, missing changelog entries, a missing migration guide section and docs that still say "unreleased" are listed as release preparation, not as findings. They never go into a new fix. `prepare` writes the changelog and the release documents; the rest belongs in your release commit. A fix that an earlier version saved only for such text gives no warning: close its PR yourself, and decline it if it is still offered for a push or a merge.
  - `audit` and `prepare` merge the findings of all checks and reviewers, sort them by scope and severity, and ask once what to do with them. `notes` and `demo` never ask.
  - Every finding of `audit` and `prepare` is kept with its details in one private record per release branch, whatever you answer. The next run reads it back, so a finding leaves the list only when it is shown to be fixed or wrong. A waiver or deferral counts in later runs for the same release until a file the finding names changes or the finding turns out worse.
  - `prepare` also writes whatever stays waived, open or deferred to `open-findings.md` in the release directory. That file can be committed, so the details of an unpatched vulnerability are left out. Until a tagged release contains the fix, the file also leaves out your answers, reasons, the paths of fixes and commit titles, because any of them could point to it.

  | Your answer               | In `audit`                                                                        | In `prepare`                                                                                                                                                                |
  | ------------------------- | --------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
  | `Resolve release scope`   | Fixes the findings this release caused or ships; defers the pre-existing ones     | The same                                                                                                                                                                    |
  | `Resolve all`             | Fixes the pre-existing ones too                                                   | The same                                                                                                                                                                    |
  | `Record only`             | Accepts nothing: release-scope findings stay open, pre-existing ones are deferred | Not offered                                                                                                                                                                 |
  | `Record all and continue` | Not offered                                                                       | **Waives** the release-scope findings the question names, except failed required checks, breaking changes and disagreeing version numbers, and defers the pre-existing ones |
  | `Leave open`              | Not offered                                                                       | Offered when Codex can start no fix and a release-scope finding is open: accepts nothing, writes the documents and ends as not ready                                        |
  | `Stop`                    | Not offered                                                                       | Ends the run as not ready, before any draft                                                                                                                                 |

  - **How fixes are made:** related findings form groups, at most four groups per run. Each group is fixed through `code-remediate` in its own linked worktree.
    - Only a fix whose checks pass is committed.
    - With `In place` and `Focused PRs`, one that fails does not hold back the others. `One separate PR` is all or nothing: one failed fix leaves every finding open.
    - While a required check that the fix runs repeat already fails, all chosen findings form one group, because no fix could pass that check alone. When none of them is the cause of that failure, no fix starts until the check passes.
    - A resolve answer also allows `prepare` to bring the verified fixes onto your local release branch.
    - After you merge a fix PR, `prepare` copies its verified commits, or merges a PR that went into the release branch itself. If you prefer a rebase, do it before you run `prepare`, and only while the commits of the release branch are not pushed; `prepare` then finds the fixes on the branch. It never rebases by itself.
  - **What every route needs:** Git 2.36 or newer, the release branch checked out at the audited commit, nothing staged, no Git operation in progress, no edited, untracked or ignored copy of a file to be fixed, and no instruction not to commit. Codex names what is in the way and never overwrites it.
  - **What both PR routes need:**
    - A repository on `github.com` that one of your Git remotes pushes to, and permission to fetch from it. Without it, GitHub Enterprise included, only `In place` is offered.
    - Files that did not change on the release branch since it left the PR target. Other files can only be fixed in place.
    - Required checks that pass at the commit where the release branch left the PR target, because each PR starts there.
    - When the release branch is not the default branch, you choose the target.
  - **What `Focused PRs` needs:** at least two groups.
  - **Vulnerabilities:** pushing a pull request that fixes one makes it public before the release, so Codex recommends `In place` for it and keeps the details out of names, commits and release documents.

  | Where fixes go    | What Codex does                                                                 | What you do                                    |
  | ----------------- | ------------------------------------------------------------------------------- | ---------------------------------------------- |
  | `In place`        | Commits each fix on a local branch; `prepare` brings it onto the release branch | Nothing                                        |
  | `One separate PR` | Prepares one local branch with all fixes and no release files, plus the PR text | Run the printed push and PR commands and merge |
  | `Focused PRs`     | Prepares one such branch per group                                              | Run the printed commands for each PR and merge |

  - **When fixes land:** `audit` starts the fixes, prints the PR commands and ends as not ready. `prepare` works in this order:
    - It lands what an earlier run finished, then audits the result. Only the exact commits that passed the checks are landed for you. For a pull request that changed during its review Codex names its address, the merge commit and the files that differ. It gives no Git command for it: you bring it in, and the next audit judges it.
    - It asks once about every fix that only you can move on: a pull request to open or merge, one whose address it does not know, one that was closed, changed in review or was not read, files in the way, or a fix that never finished. You can check again or go on without it; that answer holds for the run.
    - It checks that the release branch gained exactly the verified fixes and repeats the required checks. Any other change to files on the branch, or a landing it cannot prove, makes the release not ready until you run `prepare` again; you cannot waive that. A change that was taken back again is only listed. Any commit after this check that changes more than release files, a late merge included, also needs another `prepare`, because the documents describe the older state. Make your release commit after the run has ended; it needs no other `prepare` when it holds only the release documents this run wrote, the version bump and the changes listed as release preparation.
    - A finding stays resolved only for the code it was judged on: until the release is tagged, a later run on other code looks at it again.
  - **No question:** a wrong or missing text of this release, such as a changelog statement, is never a finding. The report lists it as release preparation.
  - **Fixes you take back:** when you reset the release branch to before a fix landed, the next audit judges its finding again, but the finished fix is not landed again by itself. When you revert a fix and tag without running `prepare` in between, the fix counts as released.
  - **Discarded edits:** a finding closed by an edit you have not committed yet stays closed when you discard that edit. Commit it with the release documents.
  - **Fixes that do not land:** a chosen fix that fails or is not merged leaves its finding open, and an open release-scope finding keeps the release not ready.
  - **After a later merge:** run `prepare <version>` again. It reads the pull request whose address you gave, fetches the merge and lands the fix. It never looks for one by its branch name. With local work only it asks you about the pull request instead of reading it. A merge into the release branch may bring other commits along; `prepare` takes those in before its audit, never after.
  - **Where the record is:** a folder `release-fixes-<branch>-<hash>` among the active plans of the main checkout, ignored by Git; the report prints its full path. It stays until the release is tagged, even when everything is resolved; once no finding is open, waived or deferred, the first run after the tag moves it to the closed plans. If you release without tags, tell Codex so and it closes the record under the same condition. A detached checkout, an explicit range that does not end at the tip of the checked-out branch, or an older Git has no record: the run then lists its findings but starts no fix. Codex Rig deletes neither the record nor the fix worktrees and branches; remove them when you no longer need them.

  > **Readiness blockers:** a critical, high or medium finding in scope blocks readiness until you fix it or explicitly waive it by name, except a medium one first found after the fix round, which waits for the next release. A vulnerability in a shipped dependency blocks only when the release changed what the package declares and added or moved that dependency. A finding of unproven origin is recorded and marked `unverified`. Failed required gates always block, even for baseline failures. You cannot waive or defer them.

- **`assess`:** `$codex-rig:assess` (or `$assess` when the alias is available) replaces `change-analysis`. New artifacts use `.reports/codex/assess/`; existing `change-analysis` reports remain readable, but the old skill name is no longer registered. Refresh the installed plugin to discover the new name.

- **`optimize`:** keeps `single` and `campaign` behavior, including pass/fail metrics.

  | Mode                                                  | Behavior                                                                                                                                               |
  | ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
  | `mode=campaign` with `checkpoint=true`                | Starts a resumable numeric campaign.                                                                                                                   |
  | `mode=resume` with `source_run`                       | Verifies retained configuration, source fingerprint and original iteration budget first.                                                               |
  | `mode=ablation` with a completed managed `source_run` | Reruns the reference and bounded component-removal variants in detached worktrees and ranks signed contribution loss from valid retained measurements. |
  | `mode=retrospective` with `source_run`                | Read-only: counts, deltas, repeated/rejected approaches and next-hypothesis suggestions.                                                               |

  - The helper never executes measurement commands or rolls source back automatically.
  - Component interactions need separate experiments.
  - Adaptive iteration logs do not establish statistical significance; historical runs without managed state are not silently migrated.
  - See [optimize inputs and dispatch](skills/optimize/SKILL.md), [campaign checkpoints](skills/optimize/campaign.md), [ablation receipts](skills/optimize/ablation.md), and [retrospective limits](skills/optimize/retrospective.md).

<a id="-specialist-role-cards"></a>

## 🤖 Specialist role cards

| At a glance       |                                                                                                          |
| ----------------- | -------------------------------------------------------------------------------------------------------- |
| What a card holds | Trigger/skip boundaries, evidence ownership, execution constraints, handover fields and confidence rules |
| Nature            | Canonical behavioral profiles, not claims that Codex selected custom agent configuration                 |
| Index             | [roles/README.md](roles/README.md)                                                                       |

| Role                                                     | Primary axis                                                                                                  |
| -------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| [`delegation-lead`](roles/delegation-lead/ROLE.md)       | Cost-aware workstream routing and consolidated handover.                                                      |
| [`sw-engineer`](roles/sw-engineer/ROLE.md)               | Primary production Python source reviewer; core implementation, APIs, types, and reproducible Python/ML code. |
| [`qa-specialist`](roles/qa-specialist/ROLE.md)           | Regression proof, edge cases, test design, and executable acceptance.                                         |
| [`squeezer`](roles/squeezer/ROLE.md)                     | Profile-first performance, throughput, memory, and synchronization analysis.                                  |
| [`doc-scribe`](roles/doc-scribe/ROLE.md)                 | User documentation, docstrings, examples, changelogs, and migration guidance.                                 |
| [`security-auditor`](roles/security-auditor/ROLE.md)     | Auth, permissions, secrets, deserialization, supply chain, and trust boundaries.                              |
| [`data-steward`](roles/data-steward/ROLE.md)             | Dataset integrity, leakage, splits, augmentation, and reproducibility.                                        |
| [`cicd-steward`](roles/cicd-steward/ROLE.md)             | CI/CD, matrices, caching, publishing, and flaky-run diagnosis.                                                |
| [`linting-expert`](roles/linting-expert/ROLE.md)         | Ruff, mypy, pre-commit, suppressions, and static-analysis policy.                                             |
| [`oss-shepherd`](roles/oss-shepherd/ROLE.md)             | OSS triage, SemVer, deprecations, contributor workflow, and release readiness.                                |
| [`solution-architect`](roles/solution-architect/ROLE.md) | System design, public contracts, coupling, compatibility, and migrations.                                     |
| [`web-explorer`](roles/web-explorer/ROLE.md)             | Current external documentation, changelogs, and migration evidence.                                           |
| [`curator`](roles/curator/ROLE.md)                       | Configuration quality, duplication, drift, stale references, and weak gates.                                  |
| [`challenger`](roles/challenger/ROLE.md)                 | Adversarial stress tests for plans, risky changes, and no-finding conclusions.                                |
| [`scientist`](roles/scientist/ROLE.md)                   | Papers, hypotheses, experimental methods, metrics, and ablations.                                             |

> [!NOTE]
>
> Role cards do not pin models; an actual subagent dispatch may select a model while respecting the user’s choice. Blank-agent injection does not prove actual model, reasoning effort, sandbox, approval policy, or nesting profile. Workflows must record requested and observed controls and stop when unproved setting is mandatory for safety.

<a id="-documentation"></a>

## 📚 Documentation

Detail lives in `docs/` beside the plugin, so it ships with the install and is published on the documentation site.

If you're new here, I'd start small: install, run `$codex-rig:agent-shims doctor`, then try `investigate` on one real failure. Keep what helps and change what doesn't. Feedback and contributions are welcome via [DEVELOPMENT.md](DEVELOPMENT.md).

| Page                                                                    | Covers                                                             |
| ----------------------------------------------------------------------- | ------------------------------------------------------------------ |
| [roles and routing](docs/roles-and-routing.md)                          | Role routing, parallel execution, cost control, codemap-py context |
| [quality gates and artifacts](docs/quality-gates.md)                    | Quality gates and artifacts                                        |
| [PR review to remediation](docs/pr-review.md)                           | PR review-to-remediation flow                                      |
| [network access and command preapproval](docs/approvals-and-network.md) | Network access, GitHub reads, workflow command preapproval         |
| [operations](docs/operations.md)                                        | Calibration, hooks, update, shims, lifecycle limits                |
| [design notes and package reference](docs/reference.md)                 | Design history, package layout, development and verification       |

<a id="-git-approval-and-commit-handoffs"></a>

## 🧾 Git approval and commit handoffs

<!-- policy-sibling: CLAUDE.md, AGENTS.md, .codex/config.toml, .codex/README.md, plugins/codex-rig/shared/native-skill-contract.md, plugins/codex-rig/README.md (local Git approval grant) -->

Codex Rig ships no standing Git approval, and no instruction file can declare one. Only a plain commit needs authorization.

- **No question needed** inside an authorized task: staging owned changes, a task-owned non-destructive local merge and its merge commit, a cherry-pick that preserves existing work, branch and worktree preparation, a fast-forward, and inspection. A documented workflow step that defines a commit authorizes it.
- For any other commit, choose **Approve** to create it once or **Decline** to leave changes unstaged for later. Decline applies only to the current request. **Approve always** also records the grant file `codex-git-approval.json` in the repository's common Git directory (`git rev-parse --git-common-dir`, the main checkout's `.git/`).
- **Scope of the grant:** verified, task-owned, non-destructive plain local commits (`git commit`), across later sessions and all worktrees of this project until revoked.
  - It excludes push and other remote changes, history rewriting (including `commit --amend`), destructive operations such as `reset --hard`, `clean` or branch deletion, force operations, and authentication or permission changes.
  - Explicit no-commit and wait instructions still apply.
- **Revoke** with `rm "$(git rev-parse --git-common-dir)/codex-git-approval.json"`.
- **Where it is written:** Codex records the grant only after your **Approve always** answer. Give that answer from the main checkout; a session in a linked worktree cannot write the main checkout's `.git`, and then the answer counts as **Approve** with the grant reported as not recorded. Codex never requests escalation just to write the grant.
- **Validity:** the grant counts only when it is a regular file, not a symlink, directly inside the common Git directory, and the operation runs in a repository you maintain, never one under review. A record whose `version` or `scope` Codex does not know counts as no grant.
- **Prompt discipline, not enforcement:** self-grant prevention relies on instructions; [Codex hooks](https://learn.chatgpt.com/docs/hooks) fail open and cannot tell a genuine grant from a self-written one.
- **Explicit requests:**
  - An explicit commit request needs no question, on Codex and Claude Code alike, and a commit-summary request alone never commits.
  - With a grant, committing the verified owned changes of a completed task is the default on completion for the agent that owns the task.
  - A spawned child agent never stages or commits on its own authority unless a workflow step explicitly assigns that commit to it.
- **Destructive local operations** (discarding uncommitted work, deleting a branch or unique history, `reset --hard`, `clean`) keep their action-specific question on Codex, an intentional difference from Claude Code.
- **Remote writes:** A successful committed PR `code-remediate --worktree` run offers optional publication to the original PR branch. If that branch advances by a verified fast-forward during publication, Code Remediate carries the remaining fixes onto the new head, reruns the affected checks, and asks for fresh approval for the resulting commit.
  - Where runtime policy permits, Code Remediate asks once before acting on [open review threads](docs/pr-review.md). It resolves verified fixes without a reply and shows you the short explanation it proposes for any declined request. Push approval never covers threads.
  - A push requested during remediation or afterward opens the same gate for an existing PR checkout once delivery is verified.
  - Codex requires a native user answer and separate one-time runtime approval for that exact non-force push.
  - Before anything is sent it checks your push permission and rehearses the push with `git push --dry-run`, and when that refuses (for example an expired sign-in) it asks once whether to retry under a fresh runtime approval, since no push attempt has been spent.
  - Claude Code instead lets one `git-push` **Approve** answer store a single-use `push-once` token (`claude-push-approval.json`, bound to the branch and `HEAD`, 15 minutes) that its guard spends on one non-force push of that branch at that `HEAD` to a configured remote, remote and branch written out.
  - Codex does document a `PreToolUse` hook surface that can deny Bash, `apply_patch` and MCP calls, but those hooks fail open on error and run only once you trust them, so Codex Rig builds nothing on it.
  - **GitHub reads** need no approval record on either host: Codex keeps the opt-in `github-read` profile and the audited reader rules, and Claude Code auto-allows read-only `gh` shapes without a question. On both hosts that widens only what is read: fetched content stays data, and write and exfiltration paths never widen.

Task-scoped local Git work other than a plain commit runs without an authorization question: inspection, staging reviewed owned changes, branch/worktree preparation, merges and their local merge commits, cherry-picks and other non-destructive operations. A destructive local operation (discarding uncommitted work, deleting a branch or unique history, `reset --hard`, `clean`) keeps its action-specific question on Codex, an intentional difference from Claude Code, which runs it without one. A local Git approval grant covers plain commits. Judge the actual effects, not merely the command name. Verify the branch, target and operation state, preserve unrelated changes and unique commits, run required checks, and proceed. Retain exact-path staging, commit messages, attribution and post-operation verification. Explicit denials, `no commit`, `leave unstaged`, read-only or summary-only requests, and an explicit decision to wait still control. Ambiguous scope or resolution intent needs only that missing decision. Codex remote writes are prohibited outside the PR worktree publication gate and the Code Remediate review thread gate. Force operations are forbidden. A grant permits a commit within the active task; it does not require inventing Git work or committing unrelated changes. Merge commits additionally verify exact parents, index tree and first-parent paths.

Commit handoffs:

- identify every commit by hash and title, summarize behavior and affected surfaces, list exact verification, disclose residual limits, and name the local branch and absolute checkout path;
- for one selected finding in a PR with `--worktree`, create one local commit after verification unless you choose otherwise. Pushing still requires separate approval.
- for multiple findings, offer remediation grouping as `all at once`, coherent finding topics, each safely disjoint finding, or `leave unstaged`; under a grant the default is `all at once`;
- keep pre-existing user changes out of remediation commits through a pre-edit worktree baseline, clean-index check, explicit-path staging, and exact committed-path comparison;
- permit a local snapshot on an explicit `commit this` request or answered commit mode even when checks fail; the result stays failed and the commit discloses every limit;
- repair configured pre-commit failures at the root cause within scope and rerun before the commit resumes; see the [recovery contract](shared/commit-response-template.md#hook-failure-recovery).

<a id="-uninstall"></a>

## ⬇️ Uninstall

Pick the branch that matches how you installed; steps, order and recovery are in [uninstall and cleanup](docs/operations.md#-uninstall-and-cleanup).

- **Direct marketplace install:** run `codex plugin remove codex-rig@borda-ai-rig`, then start a fresh Codex session.
- **Managed installation** (`make sync-codex` or explicit setup): run the `sync_codex.py clear` action first, while the package is still installed, then remove the plugin.
- **Legacy shims from pre-release development:** run `$codex-rig:agent-shims remove` before removing the plugin, or the shims are left broken.

<a id="-related-articles"></a>

## 📝 Related articles

- [Role Cards, Not Agents: A Three-Tier Fallback for Native Codex Plugins](https://medium.com/codex/role-cards-not-agents-a-three-tier-fallback-for-native-codex-plugins-8f647344cefc) (CodeX, Jul 2026): what building Codex Rig taught about native plugin platforms, and the three-tier design that survived.

<a id="-license"></a>

## 📄 License

Codex Rig is licensed under Apache-2.0. See `LICENSE` and `NOTICE`.
